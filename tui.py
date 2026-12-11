#!/usr/bin/env python3
"""Unified interactive TUI merging Fetch/Pull and Push with a Mode Selector menu."""

from __future__ import annotations

import argparse
import os
import shutil
import signal
import sys
import termios
import threading
import time
import tty
from concurrent.futures import ThreadPoolExecutor
from typing import Sequence

from core import (
    AuthStatus,
    detect_auth,
    discover_repos,
    fuzzy_match_repo,
    inspect_basic_repo,
    read_key,
)
from fetch_engine import (
    FETCH_SORT_ORDER,
    FetchEngine,
    FetchMode,
    FetchRepoState,
    FetchStatus,
)
from push_engine import (
    PushEngine,
    PushRepoState,
    PushStatus,
    push_readiness_rank,
)
from renderer import (
    AppScreen,
    FetchFilterMode,
    FetchSortKey,
    PushFilterMode,
    PushSortKey,
    UnifiedViewState,
    render_fetch_frame,
    render_fetch_static,
    render_menu_frame,
    render_push_frame,
    render_push_static,
)


def filter_and_sort_fetch(
    repos: Sequence[FetchRepoState],
    sort_key: FetchSortKey,
    filter_mode: FetchFilterMode,
    search_query: str,
) -> list[FetchRepoState]:
    q = search_query.strip()
    scored: list[tuple[int, FetchRepoState]] = []
    for r in repos:
        if filter_mode == FetchFilterMode.UPDATED and r.status != FetchStatus.UPDATED:
            continue
        elif filter_mode == FetchFilterMode.FAILED and r.status != FetchStatus.FAILED:
            continue
        elif filter_mode == FetchFilterMode.WARN and r.status != FetchStatus.WARN:
            continue
        elif filter_mode == FetchFilterMode.DIRTY and r.dirty_count == 0:
            continue
        meta = f"{r.branch} {r.summary_note} {r.status.value}"
        ok, score, _ = fuzzy_match_repo(q, r.rel_path, meta)
        if not ok:
            continue
        scored.append((score, r))

    def base_key(r: FetchRepoState):
        if sort_key == FetchSortKey.STATUS:
            return (
                FETCH_SORT_ORDER.get(r.status, 99),
                -r.behind_count if r.status == FetchStatus.IDLE else -r.delta_commits,
                r.rel_path.lower(),
            )
        if sort_key == FetchSortKey.NAME:
            return r.rel_path.lower()
        if sort_key == FetchSortKey.DELTA:
            return (0 if r.status == FetchStatus.FAILED else 1, -r.delta_commits, r.rel_path.lower())
        return (-r.elapsed, r.rel_path.lower())

    if q:
        scored.sort(key=lambda item: (-item[0], base_key(item[1])))
    else:
        scored.sort(key=lambda item: base_key(item[1]))
    return [r for _, r in scored]


def filter_and_sort_push(
    repos: Sequence[PushRepoState],
    sort_key: PushSortKey,
    filter_mode: PushFilterMode,
    search_query: str,
) -> list[PushRepoState]:
    q = search_query.strip()
    scored: list[tuple[int, PushRepoState]] = []
    for r in repos:
        if filter_mode == PushFilterMode.MINE and not r.is_owned:
            continue
        elif filter_mode == PushFilterMode.READY and not (
            r.ahead_count > 0 or r.dirty_count > 0 or r.is_owned or r.status == PushStatus.FAILED
        ):
            continue
        elif filter_mode == PushFilterMode.AHEAD and r.ahead_count == 0:
            continue
        elif filter_mode == PushFilterMode.DIRTY and r.dirty_count == 0:
            continue
        meta = f"{r.branch} {r.github_owner} {r.summary_note} {r.status.value}"
        ok, score, _ = fuzzy_match_repo(q, r.rel_path, meta)
        if not ok:
            continue
        scored.append((score, r))

    def base_key(r: PushRepoState):
        if sort_key == PushSortKey.READY:
            return (push_readiness_rank(r), -r.ahead_count, -r.dirty_count, r.rel_path.lower())
        if sort_key == PushSortKey.NAME:
            return r.rel_path.lower()
        if sort_key == PushSortKey.AHEAD:
            return (-r.ahead_count, -r.dirty_count, r.rel_path.lower())
        return (-r.dirty_count, -r.ahead_count, r.rel_path.lower())

    if q:
        scored.sort(key=lambda item: (-item[0], base_key(item[1])))
    else:
        scored.sort(key=lambda item: base_key(item[1]))
    return [r for _, r in scored]


class GitSyncTUI:
    """Unified full-screen state machine: MENU <-> FETCH <-> PUSH."""

    def __init__(
        self,
        root: str,
        initial_screen: AppScreen = AppScreen.MENU,
        fetch_mode: FetchMode = FetchMode.PULL,
        target_branch: str = "main",
        jobs: int = 8,
        extra_pull_args: Sequence[str] = (),
        github_only: bool = False,
        mine_only: bool = False,
        auto_fetch_all: bool = False,
        timeout: float = 120.0,
        max_depth: int | None = None,
        no_color: bool = False,
        transparent: bool = True,
    ) -> None:
        self.root = os.path.abspath(root)
        self.root_name = os.path.basename(self.root) or self.root
        self.jobs = max(1, jobs)
        self.github_only = github_only
        self.auto_fetch_all = auto_fetch_all
        self.max_depth = max_depth
        self.no_color = no_color
        self.transparent = transparent

        self._dirty = threading.Event()
        self._dirty.set()
        self._stop = False
        self._toast_until = 0.0
        self._scan_lock = threading.Lock()
        self._scanning = False
        self._scanned_once = False
        self._fetch_pinned: int | None = None
        self._push_pinned: int | None = None
        self._needs_push_refresh = False

        self.fetch_engine = FetchEngine(
            root=self.root,
            jobs=self.jobs,
            mode=fetch_mode,
            extra_pull_args=extra_pull_args,
            github_only=github_only,
            timeout=timeout,
            max_depth=max_depth,
            on_change=self._mark_dirty,
        )
        self.push_engine = PushEngine(
            root=self.root,
            jobs=min(self.jobs, 4),
            target_branch=target_branch,
            github_only=github_only,
            timeout=timeout,
            max_depth=max_depth,
            on_change=self._mark_dirty,
        )

        self.view = UnifiedViewState(
            root_name=self.root_name,
            root_path=self.root,
            github_only=github_only,
            screen=initial_screen,
            menu_idx=1 if initial_screen == AppScreen.PUSH else 0,
        )
        self.view.fetch.mode = fetch_mode
        self.view.fetch.jobs = self.jobs
        self.view.push.target_branch = target_branch
        self.view.push.jobs = min(self.jobs, 4)
        if mine_only:
            self.view.push.filter_mode = PushFilterMode.MINE

    def _mark_dirty(self) -> None:
        self._dirty.set()

    def _set_toast(self, msg: str, duration: float = 2.6) -> None:
        self.view.status_toast = msg
        self._toast_until = time.monotonic() + duration
        self._dirty.set()

    def _scan_workspace_async(self, auto_sync_if_fetch: bool = False) -> None:
        def worker() -> None:
            with self._scan_lock:
                if self._scanning:
                    return
                self._scanning = True
            self._dirty.set()

            try:
                auth = detect_auth()
                with self.fetch_engine.lock:
                    self.fetch_engine.auth = auth
                with self.push_engine.lock:
                    self.push_engine.auth = auth
                self._dirty.set()

                raw = discover_repos(self.root, max_depth=self.max_depth)
                items: list[tuple[str, str, dict]] = []
                if raw:
                    w = min(len(raw), max(4, self.jobs * 2))
                    with ThreadPoolExecutor(max_workers=w) as pool:
                        infos = list(pool.map(lambda it: inspect_basic_repo(it[1], auth.username), raw))
                    for (rel, absp), info in zip(raw, infos):
                        items.append((rel, absp, info))

                if not self.fetch_engine.running:
                    self.fetch_engine.load_scanned(auth, items)
                if not self.push_engine.running:
                    self.push_engine.load_scanned(auth, items)
                self._needs_push_refresh = False
            finally:
                with self._scan_lock:
                    self._scanning = False
                    self._scanned_once = True
                self._dirty.set()

            if (
                self.auto_fetch_all
                and self.view.screen == AppScreen.FETCH
                and not self._stop
                and not self.fetch_engine.has_started_once
                and not self.fetch_engine.running
            ):
                if self.fetch_engine.start_sync(mode_override=self.view.fetch.mode) > 0:
                    self._needs_push_refresh = True

        threading.Thread(target=worker, daemon=True).start()

    def _enter_fetch(self) -> None:
        self.view.screen = AppScreen.FETCH
        self.view.menu_idx = 0
        self._dirty.set()
        # Only auto-fetch ALL if explicitly requested via --all; default is ready for single/multi select!
        if (
            self.auto_fetch_all
            and self._scanned_once
            and not self._scanning
            and not self.fetch_engine.has_started_once
            and not self.fetch_engine.running
        ):
            if self.fetch_engine.start_sync(mode_override=self.view.fetch.mode) > 0:
                self._needs_push_refresh = True

    def _enter_push(self) -> None:
        self.view.screen = AppScreen.PUSH
        self.view.menu_idx = 1
        self._dirty.set()
        # Refresh push metadata if fetch updated repos earlier in this session
        if self._needs_push_refresh and not self._scanning and not self.push_engine.running:
            self._set_toast("refreshing ahead/dirty status...")
            self._scan_workspace_async(auto_sync_if_fetch=False)

    def _return_to_menu(self) -> None:
        self.view.screen = AppScreen.MENU
        self._dirty.set()

    # ── Key handlers per screen ──────────────────────────────────────────────

    def _handle_menu_key(self, key: str) -> None:
        if key == "q":
            self._stop = True
        elif key in ("j", "k", "\x1b[B", "\x1b[A", "\x1bOB", "\x1bOA", "\x1b[C", "\x1b[D", "\t"):
            self.view.menu_idx = 1 - self.view.menu_idx
        elif key in ("1", "f"):
            self._enter_fetch()
        elif key in ("2", "p"):
            self._enter_push()
        elif key in ("\r", "\n", " "):
            if self.view.menu_idx == 0:
                self._enter_fetch()
            else:
                self._enter_push()
        elif key == "r":
            if self._scanning:
                self._set_toast("already scanning...")
            else:
                self._set_toast("rescanning workspace...")
                self._scan_workspace_async(auto_sync_if_fetch=False)

    def _handle_fetch_key(self, key: str, visible: list[FetchRepoState], term_h: int) -> None:
        fv = self.view.fetch
        if fv.search_active:
            if key in ("\r", "\n"):
                fv.search_active = False
            elif key == "\x1b":
                fv.search_active = False
                fv.search_query = ""
                self._fetch_pinned = None
                fv.selected_idx = 0
                fv.scroll_offset = 0
            elif key == "\x15":  # Ctrl+U clears input text
                fv.search_query = ""
                self._fetch_pinned = None
                fv.selected_idx = 0
                fv.scroll_offset = 0
            elif key in ("\x1b[B", "\x1bOB", "\x0e"):  # Down / Ctrl+N while searching
                if visible:
                    fv.selected_idx = min(len(visible) - 1, fv.selected_idx + 1)
                    self._fetch_pinned = visible[fv.selected_idx].index
            elif key in ("\x1b[A", "\x1bOA", "\x10"):  # Up / Ctrl+P while searching
                if visible:
                    fv.selected_idx = max(0, fv.selected_idx - 1)
                    self._fetch_pinned = None if fv.selected_idx == 0 else visible[fv.selected_idx].index
            elif key == "\t":  # Tab toggles mark directly while searching
                if visible:
                    r = visible[fv.selected_idx]
                    if r.index in fv.marked_indices:
                        fv.marked_indices.remove(r.index)
                    else:
                        fv.marked_indices.add(r.index)
            elif key in ("\x7f", "\x08"):
                fv.search_query = fv.search_query[:-1]
                self._fetch_pinned = None
                fv.selected_idx = 0
                fv.scroll_offset = 0
            elif len(key) == 1 and ord(key) >= 32:
                fv.search_query += key
                self._fetch_pinned = None
                fv.selected_idx = 0
                fv.scroll_offset = 0
            return

        if fv.log_open:
            if key in ("\x1b", "q", "l"):
                fv.log_open = False
                fv.log_scroll = 0
            elif key in ("j", "\x1b[B", "\x1bOB"):
                fv.log_scroll += 1
            elif key in ("k", "\x1b[A", "\x1bOA"):
                fv.log_scroll = max(0, fv.log_scroll - 1)
            elif key in ("\x1b[6~", "\x04"):
                fv.log_scroll += max(4, term_h // 3)
            elif key in ("\x1b[5~", "\x15"):
                fv.log_scroll = max(0, fv.log_scroll - max(4, term_h // 3))
            elif key in ("\r", "\n", "r") and visible:
                repo = visible[fv.selected_idx]
                queued = self.fetch_engine.start_sync([repo.index], mode_override=fv.mode)
                if queued > 0:
                    self._needs_push_refresh = True
                    self._set_toast(f"fetching {repo.repo_name} ({fv.mode.label})...")
                else:
                    self._set_toast(f"{repo.repo_name} already running")
            elif key == "f" and visible:
                repo = visible[fv.selected_idx]
                queued = self.fetch_engine.start_sync([repo.index], mode_override=FetchMode.FETCH)
                if queued > 0:
                    self._needs_push_refresh = True
                    self._set_toast(f"fetch-only {repo.repo_name}...")
                else:
                    self._set_toast(f"{repo.repo_name} already running")
            return

        step = max(5, (term_h - 10) // 2)
        if key == "q":
            self._stop = True
        elif key == "b":
            self._return_to_menu()
        elif key == "\x1b":
            if fv.search_query or fv.filter_mode != FetchFilterMode.ALL:
                fv.search_query = ""
                fv.filter_mode = FetchFilterMode.ALL
                self._fetch_pinned = None
                fv.selected_idx = 0
                self._set_toast("filters cleared")
            elif fv.marked_indices:
                fv.marked_indices.clear()
                self._set_toast("marks cleared")
            else:
                self._return_to_menu()
        elif key in ("j", "\x1b[B", "\x1bOB"):
            if visible:
                fv.selected_idx = min(len(visible) - 1, fv.selected_idx + 1)
                self._fetch_pinned = visible[fv.selected_idx].index
        elif key in ("k", "\x1b[A", "\x1bOA"):
            if visible:
                fv.selected_idx = max(0, fv.selected_idx - 1)
                self._fetch_pinned = None if fv.selected_idx == 0 else visible[fv.selected_idx].index
        elif key in ("\x1b[6~", "\x04"):
            if visible:
                fv.selected_idx = min(len(visible) - 1, fv.selected_idx + step)
                self._fetch_pinned = visible[fv.selected_idx].index
        elif key in ("\x1b[5~", "\x15"):
            if visible:
                fv.selected_idx = max(0, fv.selected_idx - step)
                self._fetch_pinned = None if fv.selected_idx == 0 else visible[fv.selected_idx].index
        elif key in ("g", "\x1b[H", "\x1bOH", "\x1b[1~"):
            fv.selected_idx = 0
            fv.scroll_offset = 0
            self._fetch_pinned = None
        elif key in ("G", "\x1b[F", "\x1bOF", "\x1b[4~"):
            if visible:
                fv.selected_idx = len(visible) - 1
                self._fetch_pinned = visible[fv.selected_idx].index
        elif key == " ":
            if visible:
                r = visible[fv.selected_idx]
                if r.index in fv.marked_indices:
                    fv.marked_indices.remove(r.index)
                else:
                    fv.marked_indices.add(r.index)
                self._set_toast(f"{len(fv.marked_indices)} marked")
        elif key == "x":
            fv.marked_indices.clear()
            self._set_toast("cleared marks")
        elif key in ("\r", "\n"):
            # Single-select (highlighted row) or multi-select (marked rows), non-blocking!
            if fv.marked_indices:
                indices = list(fv.marked_indices)
                fv.marked_indices.clear()
                queued = self.fetch_engine.start_sync(indices, mode_override=fv.mode)
                if queued > 0:
                    self._needs_push_refresh = True
                    self._set_toast(f"{fv.mode.label} {queued} selected repo(s)...")
                else:
                    self._set_toast("selected repo(s) already running")
            elif visible:
                repo = visible[fv.selected_idx]
                queued = self.fetch_engine.start_sync([repo.index], mode_override=fv.mode)
                if queued > 0:
                    self._needs_push_refresh = True
                    self._set_toast(f"{fv.mode.label} {repo.repo_name}...")
                else:
                    self._set_toast(f"{repo.repo_name} already running")
        elif key == "f":
            # Fetch-only for marked or highlighted single repo (non-blocking)
            if fv.marked_indices:
                indices = list(fv.marked_indices)
                fv.marked_indices.clear()
                queued = self.fetch_engine.start_sync(indices, mode_override=FetchMode.FETCH)
                if queued > 0:
                    self._needs_push_refresh = True
                    self._set_toast(f"fetch-only {queued} selected repo(s)...")
            elif visible:
                repo = visible[fv.selected_idx]
                queued = self.fetch_engine.start_sync([repo.index], mode_override=FetchMode.FETCH)
                if queued > 0:
                    self._needs_push_refresh = True
                    self._set_toast(f"fetch-only {repo.repo_name}...")
                else:
                    self._set_toast(f"{repo.repo_name} already running")
        elif key == "a":
            # Optional batch: fetch/pull ALL visible repos
            if visible:
                fv.marked_indices.clear()
                queued = self.fetch_engine.start_sync([r.index for r in visible], mode_override=fv.mode)
                if queued > 0:
                    self._needs_push_refresh = True
                    self._set_toast(f"{fv.mode.label} all ({queued} repos)...")
                else:
                    self._set_toast("all visible repos already running")
        elif key == "l":
            if visible:
                fv.log_open = True
                fv.log_scroll = 0
        elif key == "s":
            fv.sort_key = fv.sort_key.next_key()
            self._set_toast(fv.sort_key.description)
        elif key == "\t":
            fv.filter_mode = fv.filter_mode.next_filter()
            fv.selected_idx = 0
            fv.scroll_offset = 0
            self._fetch_pinned = None
            self._set_toast(f"filter → {fv.filter_mode.value}")
        elif key in ("1", "2", "3", "4", "5"):
            fv.filter_mode = {
                "1": FetchFilterMode.ALL,
                "2": FetchFilterMode.UPDATED,
                "3": FetchFilterMode.FAILED,
                "4": FetchFilterMode.WARN,
                "5": FetchFilterMode.DIRTY,
            }[key]
            fv.selected_idx = 0
            fv.scroll_offset = 0
            self._fetch_pinned = None
            self._set_toast(f"filter → {fv.filter_mode.value}")
        elif key in ("/", "\x06"):  # '/' or Ctrl+F opens Quick Search
            fv.search_active = True
        elif key == "m":
            fv.mode = fv.mode.next_mode()
            self.fetch_engine.mode = fv.mode
            self._set_toast(f"mode → {fv.mode.label} (press Enter on any repo)")
        elif key == "r":
            if self._scanning or self.fetch_engine.running:
                self._set_toast("busy — wait before full rescan")
            else:
                self._set_toast("refreshing repo status...")
                self._scan_workspace_async(auto_sync_if_fetch=False)
        elif key == "R":
            with self.fetch_engine.lock:
                failed_ids = [r.index for r in self.fetch_engine.repos if r.status == FetchStatus.FAILED]
            if not failed_ids:
                self._set_toast("no failed repos to retry")
            else:
                queued = self.fetch_engine.start_sync(failed_ids, mode_override=fv.mode)
                if queued > 0:
                    self._needs_push_refresh = True
                    self._set_toast(f"retrying {queued} failed repo(s)...")

    def _open_push_confirm(self, targets: list[PushRepoState]) -> None:
        if not targets:
            return
        with self.push_engine.lock:
            ready_targets = [r for r in targets if r.index not in self.push_engine._in_flight]
        if not ready_targets:
            self._set_toast("selected repo(s) already pushing")
            return
        pv = self.view.push
        pv.log_open = False
        pv.confirm_open = True
        pv.confirm_targets = ready_targets
        pv.commit_prompt_active = False

    def _execute_push_confirm(self, dry_run: bool = False, commit_msg: str | None = None) -> None:
        pv = self.view.push
        targets = list(pv.confirm_targets)
        auth = self.push_engine.auth
        if not auth.ok:
            self._set_toast("login required: run gh auth login or configure git")
            return
        pushable = [r for r in targets if r.remote_name]
        if not pushable:
            self._set_toast("no remote configured on selected repository")
            return
        indices = [r.index for r in pushable]
        pv.confirm_open = False
        pv.confirm_targets = []
        pv.commit_prompt_active = False
        pv.marked_indices.clear()

        queued = self.push_engine.start_push(indices, dry_run=dry_run, commit_message=commit_msg)
        if queued > 0:
            act = "dry-run" if dry_run else ("commit & push" if commit_msg else "pushing")
            lbl = pushable[0].repo_name if queued == 1 else f"{queued} repos"
            self._set_toast(f"{act} {lbl} → {pv.target_branch}...")
        else:
            self._set_toast("selected repo(s) already pushing")

    def _handle_push_key(self, key: str, visible: list[PushRepoState], term_h: int) -> None:
        pv = self.view.push
        if pv.confirm_open:
            if pv.commit_prompt_active:
                if key in ("\r", "\n"):
                    msg = pv.commit_message.strip() or "chore: sync updates"
                    self._execute_push_confirm(dry_run=False, commit_msg=msg)
                elif key == "\x1b":
                    pv.commit_prompt_active = False
                elif key in ("\x7f", "\x08"):
                    pv.commit_message = pv.commit_message[:-1]
                elif len(key) == 1 and ord(key) >= 32:
                    pv.commit_message += key
                return
            if key in ("\x1b", "n", "q"):
                pv.confirm_open = False
                pv.confirm_targets = []
            elif key in ("\r", "\n", "y"):
                self._execute_push_confirm(dry_run=False, commit_msg=None)
            elif key == "d":
                self._execute_push_confirm(dry_run=True, commit_msg=None)
            elif key == "c":
                if any(r.dirty_count > 0 for r in pv.confirm_targets) and self.push_engine.auth.ok:
                    pv.commit_prompt_active = True
                else:
                    self._set_toast("working tree is clean — press Enter to push")
            return

        if pv.search_active:
            if key in ("\r", "\n"):
                pv.search_active = False
            elif key == "\x1b":
                pv.search_active = False
                pv.search_query = ""
                self._push_pinned = None
                pv.selected_idx = 0
                pv.scroll_offset = 0
            elif key == "\x15":  # Ctrl+U clears input text
                pv.search_query = ""
                self._push_pinned = None
                pv.selected_idx = 0
                pv.scroll_offset = 0
            elif key in ("\x1b[B", "\x1bOB", "\x0e"):  # Down / Ctrl+N while searching
                if visible:
                    pv.selected_idx = min(len(visible) - 1, pv.selected_idx + 1)
                    self._push_pinned = visible[pv.selected_idx].index
            elif key in ("\x1b[A", "\x1bOA", "\x10"):  # Up / Ctrl+P while searching
                if visible:
                    pv.selected_idx = max(0, pv.selected_idx - 1)
                    self._push_pinned = None if pv.selected_idx == 0 else visible[pv.selected_idx].index
            elif key == "\t":  # Tab toggles mark directly while searching
                if visible:
                    r = visible[pv.selected_idx]
                    if r.index in pv.marked_indices:
                        pv.marked_indices.remove(r.index)
                    else:
                        pv.marked_indices.add(r.index)
            elif key in ("\x7f", "\x08"):
                pv.search_query = pv.search_query[:-1]
                self._push_pinned = None
                pv.selected_idx = 0
                pv.scroll_offset = 0
            elif len(key) == 1 and ord(key) >= 32:
                pv.search_query += key
                self._push_pinned = None
                pv.selected_idx = 0
                pv.scroll_offset = 0
            return

        if pv.log_open:
            if key in ("\x1b", "l", "q"):
                pv.log_open = False
                pv.log_scroll = 0
            elif key in ("\r", "\n") and visible:
                self._open_push_confirm([visible[pv.selected_idx]])
            elif key in ("j", "\x1b[B", "\x1bOB"):
                pv.log_scroll += 1
            elif key in ("k", "\x1b[A", "\x1bOA"):
                pv.log_scroll = max(0, pv.log_scroll - 1)
            elif key in ("\x1b[6~", "\x04"):
                pv.log_scroll += max(4, term_h // 3)
            elif key in ("\x1b[5~", "\x15"):
                pv.log_scroll = max(0, pv.log_scroll - max(4, term_h // 3))
            return

        step = max(5, (term_h - 10) // 2)
        if key == "q":
            self._stop = True
        elif key == "b":
            self._return_to_menu()
        elif key == "\x1b":
            if pv.search_query or pv.filter_mode != PushFilterMode.ALL:
                pv.search_query = ""
                pv.filter_mode = PushFilterMode.ALL
                self._push_pinned = None
                pv.selected_idx = 0
                self._set_toast("filters cleared")
            elif pv.marked_indices:
                pv.marked_indices.clear()
                self._set_toast("selection cleared")
            else:
                self._return_to_menu()
        elif key in ("j", "\x1b[B", "\x1bOB"):
            if visible:
                pv.selected_idx = min(len(visible) - 1, pv.selected_idx + 1)
                self._push_pinned = visible[pv.selected_idx].index
        elif key in ("k", "\x1b[A", "\x1bOA"):
            if visible:
                pv.selected_idx = max(0, pv.selected_idx - 1)
                self._push_pinned = None if pv.selected_idx == 0 else visible[pv.selected_idx].index
        elif key in ("\x1b[6~", "\x04"):
            if visible:
                pv.selected_idx = min(len(visible) - 1, pv.selected_idx + step)
                self._push_pinned = visible[pv.selected_idx].index
        elif key in ("\x1b[5~", "\x15"):
            if visible:
                pv.selected_idx = max(0, pv.selected_idx - step)
                self._push_pinned = None if pv.selected_idx == 0 else visible[pv.selected_idx].index
        elif key in ("g", "\x1b[H", "\x1bOH", "\x1b[1~"):
            pv.selected_idx = 0
            pv.scroll_offset = 0
            self._push_pinned = None
        elif key in ("G", "\x1b[F", "\x1bOF", "\x1b[4~"):
            if visible:
                pv.selected_idx = len(visible) - 1
                self._push_pinned = visible[pv.selected_idx].index
        elif key == " ":
            if visible:
                r = visible[pv.selected_idx]
                if r.index in pv.marked_indices:
                    pv.marked_indices.remove(r.index)
                else:
                    pv.marked_indices.add(r.index)
                self._set_toast(f"{len(pv.marked_indices)} marked")
        elif key in ("x", "a"):
            pv.marked_indices.clear()
            self._set_toast("cleared marks")
        elif key == "R":
            with self.push_engine.lock:
                failed = [r for r in self.push_engine.repos if r.status == PushStatus.FAILED]
            if not failed:
                self._set_toast("no failed repos to retry")
            else:
                self._open_push_confirm(failed)
        elif key in ("\r", "\n"):
            if pv.marked_indices:
                with self.push_engine.lock:
                    targets = [r for r in self.push_engine.repos if r.index in pv.marked_indices]
                self._open_push_confirm(targets)
            elif visible:
                self._open_push_confirm([visible[pv.selected_idx]])
        elif key == "l":
            if visible:
                pv.log_open = True
                pv.log_scroll = 0
        elif key == "s":
            pv.sort_key = pv.sort_key.next_key()
            self._set_toast(pv.sort_key.description)
        elif key == "\t":
            pv.filter_mode = pv.filter_mode.next_filter()
            pv.selected_idx = 0
            pv.scroll_offset = 0
            self._push_pinned = None
            self._set_toast(f"filter → {pv.filter_mode.value}")
        elif key in ("1", "2", "3", "4", "5"):
            pv.filter_mode = {
                "1": PushFilterMode.ALL,
                "2": PushFilterMode.MINE,
                "3": PushFilterMode.READY,
                "4": PushFilterMode.AHEAD,
                "5": PushFilterMode.DIRTY,
            }[key]
            pv.selected_idx = 0
            pv.scroll_offset = 0
            self._push_pinned = None
            self._set_toast(f"filter → {pv.filter_mode.value}")
        elif key in ("/", "\x06"):  # '/' or Ctrl+F opens Quick Search
            pv.search_active = True
        elif key == "r":
            if self._scanning or self.push_engine.running:
                self._set_toast("busy — wait for current operation")
            else:
                self._set_toast("refreshing auth & repos...")
                self._scan_workspace_async(auto_sync_if_fetch=False)

    # ── Main loop ────────────────────────────────────────────────────────────

    def _visible_fetch(self) -> list[FetchRepoState]:
        with self.fetch_engine.lock:
            snap = list(self.fetch_engine.repos)
        vis = filter_and_sort_fetch(snap, self.view.fetch.sort_key, self.view.fetch.filter_mode, self.view.fetch.search_query)
        if vis and self._fetch_pinned is not None:
            for i, r in enumerate(vis):
                if r.index == self._fetch_pinned:
                    self.view.fetch.selected_idx = i
                    break
        return vis

    def _visible_push(self) -> list[PushRepoState]:
        with self.push_engine.lock:
            snap = list(self.push_engine.repos)
        vis = filter_and_sort_push(snap, self.view.push.sort_key, self.view.push.filter_mode, self.view.push.search_query)
        if vis and self._push_pinned is not None:
            for i, r in enumerate(vis):
                if r.index == self._push_pinned:
                    self.view.push.selected_idx = i
                    break
        return vis

    def run(self) -> int:
        stdin_fd = sys.stdin.fileno()
        stdout_fd = sys.stdout.fileno()
        old_termios = termios.tcgetattr(stdin_fd)

        def on_winch(_signum, _frame) -> None:
            self._dirty.set()

        prev_winch = signal.signal(signal.SIGWINCH, on_winch)

        # Single background auth check + repo scan shared by Menu, Fetch, and Push
        self._scan_workspace_async(auto_sync_if_fetch=(self.view.screen == AppScreen.FETCH))

        try:
            tty.setraw(stdin_fd)
            # Enter alt-screen and reset SGR/default bg BEFORE clearing so frosted-glass vibrancy stays intact
            os.write(stdout_fd, b"\x1b[?1049h\x1b[0m\x1b[49m\x1b[?25l\x1b[?7l\x1b[2J")

            last_render = 0.0
            while not self._stop:
                now = time.monotonic()
                if self.view.status_toast and now >= self._toast_until:
                    self.view.status_toast = ""
                    self._dirty.set()

                is_active = self._scanning or self.fetch_engine.running or self.push_engine.running
                if is_active and (now - last_render) >= 0.08:
                    self._dirty.set()

                if self._dirty.is_set():
                    self._dirty.clear()
                    tsize = shutil.get_terminal_size((94, 28))
                    if self.view.screen == AppScreen.MENU:
                        f_stats = self.fetch_engine.snapshot_stats(selected_count=len(self.view.fetch.marked_indices), is_scanning=self._scanning)
                        p_stats = self.push_engine.snapshot_stats(selected_count=len(self.view.push.marked_indices), is_scanning=self._scanning)
                        with self.push_engine.lock:
                            highlights = filter_and_sort_push(list(self.push_engine.repos), PushSortKey.READY, PushFilterMode.READY, "")
                        frame = render_menu_frame(
                            self.view, f_stats, p_stats, highlights, tsize.columns, tsize.lines,
                            no_color=self.no_color, transparent=self.transparent,
                        )
                    elif self.view.screen == AppScreen.FETCH:
                        vis_f = self._visible_fetch()
                        f_stats = self.fetch_engine.snapshot_stats(selected_count=len(self.view.fetch.marked_indices), is_scanning=self._scanning)
                        frame = render_fetch_frame(
                            vis_f, f_stats, self.view, tsize.columns, tsize.lines,
                            no_color=self.no_color, transparent=self.transparent,
                        )
                    else:
                        vis_p = self._visible_push()
                        p_stats = self.push_engine.snapshot_stats(selected_count=len(self.view.push.marked_indices), is_scanning=self._scanning)
                        frame = render_push_frame(
                            vis_p, p_stats, self.view, tsize.columns, tsize.lines,
                            no_color=self.no_color, transparent=self.transparent,
                        )

                    payload = "\x1b[H" + frame.replace("\n", "\r\n")
                    os.write(stdout_fd, payload.encode("utf-8", errors="replace"))
                    last_render = now

                key = read_key(stdin_fd, 0.05 if is_active else 0.15)
                if key is not None:
                    if key == "\x03":
                        self._stop = True
                    else:
                        tsize = shutil.get_terminal_size((94, 28))
                        if self.view.screen == AppScreen.MENU:
                            self._handle_menu_key(key)
                        elif self.view.screen == AppScreen.FETCH:
                            self._handle_fetch_key(key, self._visible_fetch(), tsize.lines)
                        else:
                            self._handle_push_key(key, self._visible_push(), tsize.lines)
                    self._dirty.set()
        finally:
            self.fetch_engine.cancel()
            self.push_engine.cancel()
            os.write(stdout_fd, b"\x1b[0m\x1b[?7h\x1b[?25h\x1b[?1049l")
            termios.tcsetattr(stdin_fd, termios.TCSADRAIN, old_termios)
            signal.signal(signal.SIGWINCH, prev_winch)

        f_fail = self.fetch_engine.snapshot_stats()["failed"]
        p_fail = self.push_engine.snapshot_stats()["failed"]
        return 1 if (f_fail > 0 or p_fail > 0) else 0


def _resolve_root(explicit_root: str | None) -> str:
    if explicit_root is not None:
        return os.path.abspath(explicit_root)

    cwd = os.path.abspath(os.getcwd())
    cwd_real = os.path.realpath(cwd)
    script_dir = os.path.realpath(os.path.dirname(os.path.abspath(__file__)))

    # When launched with no directory arg from inside git-sync-tui itself (which is also
    # a git repo once cloned/initialized), automatically step up to the parent directory
    # if sibling repositories exist there. Pass `.` explicitly to target only git-sync-tui.
    if cwd_real == script_dir:
        own_repos = discover_repos(cwd, max_depth=2)
        only_self = (not own_repos) or (
            len(own_repos) == 1 and os.path.realpath(own_repos[0][1]) == script_dir
        )
        if only_self:
            parent = os.path.dirname(cwd)
            if parent and parent != cwd:
                parent_repos = discover_repos(parent, max_depth=2)
                if any(os.path.realpath(p) != script_dir for _, p in parent_repos):
                    return parent
    return cwd


def parse_args(argv: Sequence[str]) -> tuple[argparse.Namespace, list[str]]:
    default_jobs = int(os.environ.get("JOBS", "0") or 0)
    if default_jobs <= 0:
        default_jobs = min(12, max(4, os.cpu_count() or 4))
    default_timeout = float(os.environ.get("TIMEOUT", "120") or 120)

    parser = argparse.ArgumentParser(
        prog="git-sync-tui",
        description="Unified coverage-report style TUI with selectable FETCH (pull/fetch) and PUSH (→ main) modes.",
    )
    parser.add_argument("root", nargs="?", default=None, help="Root directory or single git repo (default: cwd).")
    mode_grp = parser.add_mutually_exclusive_group()
    mode_grp.add_argument("--fetch", action="store_true", help="Jump directly into FETCH view (pull/fetch).")
    mode_grp.add_argument("--pull", action="store_true", help="Jump directly into FETCH view in pull mode.")
    mode_grp.add_argument("--ff-only", action="store_true", help="Jump directly into FETCH view in pull --ff-only mode.")
    mode_grp.add_argument("--fetch-only", action="store_true", help="Jump directly into FETCH view in fetch-only mode.")
    mode_grp.add_argument("--push", action="store_true", help="Jump directly into PUSH view (select & push → main).")

    parser.add_argument("-b", "--branch", default="main", help="Target branch for PUSH mode (default: main).")
    parser.add_argument("-j", "--jobs", type=int, default=default_jobs, help=f"Concurrent workers (default: {default_jobs}).")
    parser.add_argument("--mine", action="store_true", help="In PUSH view, start filtered to your own GitHub repos.")
    parser.add_argument("--github-only", action="store_true", help="Only include repos with github.com remotes.")
    parser.add_argument("--all", dest="auto_fetch_all", action="store_true", help="Auto-sync ALL repos immediately on entering FETCH view (default: wait for single/multi selection).")
    parser.add_argument("--scan-only", action="store_true", help="In --static mode, inspect repos without syncing.")
    parser.add_argument("--dry-run", action="store_true", help="With --static --push, run git push --dry-run.")
    parser.add_argument("-c", "--commit-msg", default=None, help="With --static --push, commit dirty changes before pushing.")
    parser.add_argument("--static", "--no-tui", dest="static", action="store_true", help="Print static report to stdout.")
    parser.add_argument("--timeout", type=float, default=default_timeout, help=f"Per-repo timeout seconds (default: {int(default_timeout)}).")
    parser.add_argument("--max-depth", type=int, default=None, help="Max directory scan depth.")
    parser.add_argument("--width", type=int, default=None, help="Fixed column width for --static output.")
    parser.add_argument("--no-color", action="store_true", help="Disable ANSI truecolor sequences.")
    parser.add_argument(
        "--solid-bg",
        action="store_true",
        help="Use opaque dark background fills for highlights/modals (default: transparent frosted-glass friendly).",
    )

    args, extra = parser.parse_known_args(argv)
    if extra and extra[0] == "--":
        extra = extra[1:]
    if args.root is not None and not os.path.isdir(args.root):
        if args.root.startswith("-"):
            extra = [args.root, *extra]
            args.root = None
        else:
            parser.error(f"Directory does not exist: {args.root}")
    return args, extra


def run_static(args: argparse.Namespace, extra_pull_args: list[str], root: str, no_color: bool) -> int:
    auth = detect_auth()
    raw = discover_repos(root, max_depth=args.max_depth)
    items: list[tuple[str, str, dict]] = []
    if raw:
        w = min(len(raw), max(4, args.jobs * 2))
        with ThreadPoolExecutor(max_workers=w) as pool:
            infos = list(pool.map(lambda it: inspect_basic_repo(it[1], auth.username), raw))
        for (rel, absp), info in zip(raw, infos):
            items.append((rel, absp, info))

    root_name = os.path.basename(root) or root
    term_w = args.width or shutil.get_terminal_size((94, 28)).columns
    report_w = min(120, max(84, term_w))

    view = UnifiedViewState(root_name=root_name, root_path=root, github_only=args.github_only)

    if args.push or args.dry_run:
        p_eng = PushEngine(root=root, jobs=min(args.jobs, 4), target_branch=args.branch, github_only=args.github_only, timeout=args.timeout)
        p_eng.load_scanned(auth, items)
        p_filter = PushFilterMode.MINE if args.mine else PushFilterMode.ALL
        view.push.target_branch = args.branch
        view.push.filter_mode = p_filter

        targets = filter_and_sort_push(p_eng.repos, PushSortKey.READY, p_filter, "")
        if (args.push or args.dry_run) and targets and not args.scan_only:
            if not auth.ok:
                print(f"Error: {auth.error}", file=sys.stderr)
                return 1
            if args.push and not args.dry_run and len(targets) > 1:
                print(
                    f"Refusing non-interactive bulk push of {len(targets)} repos; "
                    "pass a single repo directory or use interactive TUI.",
                    file=sys.stderr,
                )
                return 1
            p_eng.start_push([r.index for r in targets], dry_run=args.dry_run, commit_message=args.commit_msg)
            p_eng.wait()

        ordered = filter_and_sort_push(p_eng.repos, PushSortKey.READY, p_filter, "")
        stats = p_eng.snapshot_stats(selected_count=0)
        print(render_push_static(ordered, stats, view, width=report_w, no_color=no_color))
        for r in ordered:
            if r.status == PushStatus.FAILED:
                print(f"  ! {r.rel_path} ({r.branch}): {r.summary_note}")
        return 1 if (not auth.ok or stats["failed"] > 0) else 0

    # Default static: fetch mode (or menu summary if neither --fetch nor --push)
    f_mode = FetchMode.FETCH if args.fetch_only else (FetchMode.FF_ONLY if args.ff_only else FetchMode.PULL)
    f_eng = FetchEngine(root=root, jobs=args.jobs, mode=f_mode, extra_pull_args=extra_pull_args, github_only=args.github_only, timeout=args.timeout)
    f_eng.load_scanned(auth, items)
    view.fetch.mode = f_mode
    view.fetch.jobs = args.jobs

    if (args.fetch or args.pull or args.ff_only or args.fetch_only) and not args.scan_only and f_eng.repos:
        f_eng.start_sync(mode_override=f_mode)
        f_eng.wait()

    ordered_f = filter_and_sort_fetch(f_eng.repos, FetchSortKey.STATUS, FetchFilterMode.ALL, "")
    stats_f = f_eng.snapshot_stats()
    print(render_fetch_static(ordered_f, stats_f, view, width=report_w, no_color=no_color))
    for r in ordered_f:
        if r.status == FetchStatus.FAILED:
            print(f"  ! {r.rel_path} ({r.branch}): {r.summary_note}")
    return 1 if stats_f["failed"] > 0 else 0


def main(argv: Sequence[str] | None = None) -> int:
    args, extra_pull_args = parse_args(sys.argv[1:] if argv is None else argv)
    root = _resolve_root(args.root)
    no_color = args.no_color or bool(os.environ.get("NO_COLOR"))

    is_tty = sys.stdin.isatty() and sys.stdout.isatty()
    if args.static or not is_tty:
        return run_static(args, extra_pull_args, root, no_color)

    if args.push:
        initial = AppScreen.PUSH
    elif args.fetch or args.pull or args.ff_only or args.fetch_only:
        initial = AppScreen.FETCH
    else:
        initial = AppScreen.MENU

    if args.fetch_only:
        f_mode = FetchMode.FETCH
    elif args.ff_only:
        f_mode = FetchMode.FF_ONLY
    else:
        f_mode = FetchMode.PULL

    app = GitSyncTUI(
        root=root,
        initial_screen=initial,
        fetch_mode=f_mode,
        target_branch=args.branch,
        jobs=max(1, args.jobs),
        extra_pull_args=extra_pull_args,
        github_only=args.github_only,
        mine_only=args.mine,
        auto_fetch_all=args.auto_fetch_all and not args.scan_only,
        timeout=max(5.0, args.timeout),
        max_depth=args.max_depth,
        no_color=no_color,
        transparent=not args.solid_bg,
    )
    return app.run()


if __name__ == "__main__":
    raise SystemExit(main())
