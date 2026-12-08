"""Concurrent Fetch / Pull engine with live `git --progress` parsing."""

from __future__ import annotations

import re
import shlex
import subprocess
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable, Iterable, Sequence

from core import (
    AuthStatus,
    discover_repos,
    git_env,
    inspect_basic_repo,
    read_stream_chunks,
    run_quick,
)


class FetchMode(str, Enum):
    PULL = "pull"
    FF_ONLY = "ff-only"
    FETCH = "fetch"

    def next_mode(self) -> "FetchMode":
        order = (FetchMode.PULL, FetchMode.FF_ONLY, FetchMode.FETCH)
        return order[(order.index(self) + 1) % len(order)]

    @property
    def label(self) -> str:
        return self.value


class FetchStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    SYNCED = "synced"
    UPDATED = "updated"
    WARN = "warn"
    FAILED = "failed"


FETCH_SORT_ORDER = {
    FetchStatus.FAILED: 0,
    FetchStatus.WARN: 1,
    FetchStatus.RUNNING: 2,
    FetchStatus.QUEUED: 3,
    FetchStatus.UPDATED: 4,
    FetchStatus.SYNCED: 5,
}


@dataclass
class FetchRepoState:
    index: int
    rel_path: str
    abs_path: str
    branch: str = "..."
    upstream: str = ""
    remote_name: str = ""
    remote_url: str = ""
    is_github: bool = False
    is_owned: bool = False
    dirty_count: int = 0
    is_detached: bool = False

    status: FetchStatus = FetchStatus.QUEUED
    progress: float = 0.0
    stage: str = "queued"
    delta_commits: int = 0
    delta_kind: str = ""
    elapsed: float = 0.0
    old_head: str = ""
    new_head: str = ""
    command_str: str = ""
    summary_note: str = ""
    commits_log: list[str] = field(default_factory=list)
    output_lines: list[str] = field(default_factory=list)

    @property
    def repo_name(self) -> str:
        return self.rel_path.rsplit("/", 1)[1] if "/" in self.rel_path else self.rel_path


_RE_ENUM = re.compile(r"Enumerating objects:\s*(\d+)", re.I)
_RE_COUNT = re.compile(r"Counting objects:\s*(\d+)%", re.I)
_RE_COMPRESS = re.compile(r"Compressing objects:\s*(\d+)%", re.I)
_RE_RECEIVE = re.compile(r"Receiving objects:\s*(\d+)%", re.I)
_RE_RESOLVE = re.compile(r"Resolving deltas:\s*(\d+)%", re.I)
_RE_UPDATE_FILES = re.compile(r"Updating files:\s*(\d+)%", re.I)


def parse_fetch_progress(line: str, current: float) -> tuple[float, str | None]:
    s = line.strip()
    if not s:
        return current, None
    if m := _RE_UPDATE_FILES.search(s):
        pct = int(m.group(1))
        return max(current, 0.90 + 0.08 * (pct / 100.0)), f"updating {pct}%"
    if m := _RE_RESOLVE.search(s):
        pct = int(m.group(1))
        return max(current, 0.78 + 0.12 * (pct / 100.0)), f"deltas {pct}%"
    if m := _RE_RECEIVE.search(s):
        pct = int(m.group(1))
        return max(current, 0.45 + 0.33 * (pct / 100.0)), f"receiving {pct}%"
    if m := _RE_COMPRESS.search(s):
        pct = int(m.group(1))
        return max(current, 0.32 + 0.13 * (pct / 100.0)), f"compressing {pct}%"
    if m := _RE_COUNT.search(s):
        pct = int(m.group(1))
        return max(current, 0.20 + 0.12 * (pct / 100.0)), f"counting {pct}%"
    if _RE_ENUM.search(s):
        return max(current, 0.20), "enumerating"
    if s.startswith(("From ", "Fetching ")):
        return max(current, 0.28), "fetching"
    if s.startswith(("Updating ", "Fast-forward")):
        return max(current, 0.92), "merging"
    if "Already up to date" in s or "Already up-to-date" in s:
        return max(current, 0.98), "up to date"
    return current, None


def extract_fetch_error(lines: Sequence[str], returncode: int) -> str:
    joined = "\n".join(lines).lower()
    if "not possible to fast-forward" in joined or "diverging branches" in joined:
        return "diverged (cannot fast-forward)"
    if "local changes to the following files would be overwritten" in joined:
        return "local uncommitted changes conflict"
    if "untracked working tree files would be overwritten" in joined:
        return "untracked files would be overwritten"
    if "could not resolve host" in joined or "unable to access" in joined:
        return "network / remote unreachable"
    if "authentication failed" in joined or "permission denied" in joined or "terminal prompts disabled" in joined:
        return "authentication required / denied"
    if "no tracking information" in joined:
        return "no upstream tracking branch"
    if "conflict" in joined or "automatic merge failed" in joined:
        return "merge conflict"
    if "timed out" in joined:
        return "timed out"
    for line in reversed(lines):
        clean = line.strip()
        if clean.startswith(("fatal:", "error:", "ERROR:")):
            return clean[:72]
    for line in reversed(lines):
        clean = line.strip()
        if clean:
            return clean[:72]
    return f"exit code {returncode}"


class FetchEngine:
    """Thread-safe concurrent pull/fetch runner."""

    def __init__(
        self,
        root: str,
        jobs: int = 8,
        mode: FetchMode = FetchMode.PULL,
        extra_pull_args: Sequence[str] = (),
        github_only: bool = False,
        timeout: float = 120.0,
        max_depth: int | None = None,
        on_change: Callable[[], None] | None = None,
    ) -> None:
        self.root = root
        self.jobs = max(1, jobs)
        self.mode = mode
        self.extra_pull_args = list(extra_pull_args)
        self.github_only = github_only
        self.timeout = timeout
        self.max_depth = max_depth
        self._on_change = on_change

        self.lock = threading.RLock()
        self.auth: AuthStatus = AuthStatus()
        self.repos: list[FetchRepoState] = []
        self.running: bool = False
        self.has_started_once: bool = False
        self.run_started_at: float = 0.0
        self.run_finished_at: float = 0.0

        self._cancel_event = threading.Event()
        self._active_procs: set[subprocess.Popen] = set()
        self._run_generation = 0
        self._coordinator: threading.Thread | None = None

    def _notify(self) -> None:
        if self._on_change is not None:
            self._on_change()

    def load_scanned(self, auth: AuthStatus, scanned_items: list[tuple[str, str, dict]]) -> None:
        """Populate repository list from a shared workspace scan."""
        states: list[FetchRepoState] = []
        for rel, absp, info in scanned_items:
            if self.github_only and not info["is_github"]:
                continue
            states.append(
                FetchRepoState(
                    index=len(states),
                    rel_path=rel,
                    abs_path=absp,
                    branch=info["branch"],
                    upstream=info["upstream"],
                    remote_name=info["remote_name"],
                    remote_url=info["remote_url"],
                    is_github=info["is_github"],
                    is_owned=info["is_owned"],
                    dirty_count=info["dirty_count"],
                    is_detached=info["is_detached"],
                    old_head=info["head_oid"],
                )
            )
        with self.lock:
            self.auth = auth
            self.repos = states
        self._notify()

    def scan_standalone(self, auth: AuthStatus | None = None) -> list[FetchRepoState]:
        """Discover and inspect repos directly (used in tests or standalone calls)."""
        raw = discover_repos(self.root, max_depth=self.max_depth)
        auth_obj = auth or self.auth
        items: list[tuple[str, str, dict]] = []
        if raw:
            workers = min(len(raw), max(4, self.jobs * 2))
            with ThreadPoolExecutor(max_workers=workers) as pool:
                infos = list(pool.map(lambda item: inspect_basic_repo(item[1], auth_obj.username), raw))
            for (rel, absp), info in zip(raw, infos):
                items.append((rel, absp, info))
        self.load_scanned(auth_obj, items)
        return self.repos

    def cancel(self) -> None:
        self._cancel_event.set()
        with self.lock:
            procs = list(self._active_procs)
        for p in procs:
            try:
                p.terminate()
            except OSError:
                pass
        for p in procs:
            try:
                p.wait(timeout=0.5)
            except (subprocess.TimeoutExpired, OSError):
                try:
                    p.kill()
                except OSError:
                    pass

    def start_sync(
        self,
        repo_indices: Iterable[int] | None = None,
        mode_override: FetchMode | None = None,
    ) -> bool:
        with self.lock:
            if self.running or not self.repos:
                return False
            mode = mode_override or self.mode
            if repo_indices is None:
                targets = list(self.repos)
            else:
                idx_set = set(repo_indices)
                targets = [r for r in self.repos if r.index in idx_set]
            if not targets:
                return False

            self._cancel_event.clear()
            self._run_generation += 1
            gen = self._run_generation
            self.running = True
            self.has_started_once = True
            self.run_started_at = time.monotonic()
            self.run_finished_at = 0.0

            for r in targets:
                r.status = FetchStatus.QUEUED
                r.progress = 0.0
                r.stage = "queued"
                r.delta_commits = 0
                r.delta_kind = ""
                r.elapsed = 0.0
                r.summary_note = ""
                r.commits_log = []
                r.output_lines = []

        self._notify()
        t = threading.Thread(target=self._run_batch, args=(targets, mode, gen), daemon=True)
        self._coordinator = t
        t.start()
        return True

    def wait(self) -> None:
        if self._coordinator is not None:
            self._coordinator.join()

    def _run_batch(self, targets: list[FetchRepoState], mode: FetchMode, gen: int) -> None:
        workers = min(len(targets), self.jobs)
        try:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures: list[Future] = [pool.submit(self._sync_one, r, mode) for r in targets]
                for fut in futures:
                    try:
                        fut.result()
                    except Exception:
                        pass
        finally:
            with self.lock:
                if self._run_generation == gen:
                    self.running = False
                    self.run_finished_at = time.monotonic()
            self._notify()

    def _build_git_cmd(self, repo: FetchRepoState, mode: FetchMode) -> tuple[list[str], str]:
        if mode == FetchMode.FETCH:
            sub = ["fetch", "--all", "--prune", "--progress"]
        elif mode == FetchMode.FF_ONLY:
            extra = [a for a in self.extra_pull_args if a != "--ff-only"]
            sub = ["pull", "--ff-only", "--progress", *extra]
        else:
            extra = list(self.extra_pull_args)
            if "--progress" not in extra:
                extra.append("--progress")
            sub = ["pull", *extra]

        cmd = ["git", "-C", repo.abs_path]
        if (
            self.auth.method == "gh"
            and self.auth.gh_bin
            and repo.is_github
            and repo.remote_url.lower().startswith(("http://", "https://"))
        ):
            gh_helper = f"!{shlex.quote(self.auth.gh_bin)} auth git-credential"
            if repo.is_owned:
                cmd.extend(["-c", "credential.helper=", "-c", f"credential.helper={gh_helper}"])
            else:
                cmd.extend(["-c", f"credential.helper={gh_helper}"])
        cmd.extend(sub)
        return cmd, "git " + " ".join(sub)

    def _sync_one(self, repo: FetchRepoState, mode: FetchMode) -> None:
        if self._cancel_event.is_set():
            return

        t0 = time.monotonic()
        with self.lock:
            repo.status = FetchStatus.RUNNING
            repo.progress = 0.08
            repo.stage = "checking"
        self._notify()

        info = inspect_basic_repo(repo.abs_path, self.auth.username)
        with self.lock:
            repo.branch = info["branch"]
            repo.is_detached = info["is_detached"]
            repo.upstream = info["upstream"]
            repo.old_head = info["head_oid"]
            repo.remote_name = info["remote_name"]
            repo.remote_url = info["remote_url"]
            repo.is_github = info["is_github"]
            repo.dirty_count = info["dirty_count"]

        if not repo.remote_name:
            with self.lock:
                repo.status = FetchStatus.WARN
                repo.progress = 1.0
                repo.stage = "no remote"
                repo.delta_kind = "skip"
                repo.summary_note = "no remote configured (local repository)"
                repo.output_lines = ["Skipped: no git remote configured for this repository."]
                repo.elapsed = time.monotonic() - t0
            self._notify()
            return

        effective_mode = mode
        detached_note = False
        if repo.is_detached and mode in (FetchMode.PULL, FetchMode.FF_ONLY):
            effective_mode = FetchMode.FETCH
            detached_note = True

        cmd, display_cmd = self._build_git_cmd(repo, effective_mode)
        with self.lock:
            repo.command_str = display_cmd
            repo.progress = 0.14
            repo.stage = "connecting"
        self._notify()

        raw_lines: list[str] = []
        returncode = 1
        timed_out = False

        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                env=git_env(),
            )
        except OSError as exc:
            with self.lock:
                repo.status = FetchStatus.FAILED
                repo.progress = 0.30
                repo.stage = "error"
                repo.delta_kind = "err"
                repo.summary_note = str(exc)
                repo.output_lines = [str(exc)]
                repo.elapsed = time.monotonic() - t0
            self._notify()
            return

        with self.lock:
            self._active_procs.add(proc)

        timer = threading.Timer(self.timeout, lambda: self._kill_proc(proc))
        timer.daemon = True
        timer.start()

        def handle_line(text: str) -> None:
            cleaned = text.rstrip()
            if not cleaned:
                return
            with self.lock:
                is_prog = bool(
                    _RE_COUNT.search(cleaned)
                    or _RE_COMPRESS.search(cleaned)
                    or _RE_RECEIVE.search(cleaned)
                    or _RE_RESOLVE.search(cleaned)
                    or _RE_UPDATE_FILES.search(cleaned)
                )
                if not is_prog or not raw_lines or not raw_lines[-1].startswith(cleaned[:14]):
                    raw_lines.append(cleaned)
                else:
                    raw_lines[-1] = cleaned

                new_p, new_stage = parse_fetch_progress(cleaned, repo.progress)
                repo.progress = new_p
                if new_stage:
                    repo.stage = new_stage
                repo.elapsed = time.monotonic() - t0
            self._notify()

        try:
            assert proc.stdout is not None
            read_stream_chunks(proc.stdout, handle_line)
            returncode = proc.wait()
            if not timer.is_alive() and returncode != 0 and not self._cancel_event.is_set():
                timed_out = True
        finally:
            timer.cancel()
            if proc.stdout is not None:
                try:
                    proc.stdout.close()
                except OSError:
                    pass
            with self.lock:
                self._active_procs.discard(proc)

        elapsed = time.monotonic() - t0

        if self._cancel_event.is_set():
            with self.lock:
                repo.status = FetchStatus.WARN
                repo.stage = "cancelled"
                repo.delta_kind = "skip"
                repo.summary_note = "cancelled by user"
                repo.output_lines = raw_lines or ["Cancelled by user."]
                repo.elapsed = elapsed
            self._notify()
            return

        if timed_out:
            raw_lines.append(f"fatal: git operation timed out after {self.timeout:.0f}s")
            returncode = 124

        if returncode != 0:
            err_msg = extract_fetch_error(raw_lines, returncode)
            with self.lock:
                repo.status = FetchStatus.FAILED
                repo.progress = max(0.35, min(repo.progress, 0.85))
                repo.stage = "failed"
                repo.delta_kind = "err"
                repo.summary_note = err_msg
                repo.output_lines = raw_lines or [f"Command failed with exit code {returncode}"]
                repo.elapsed = elapsed
            self._notify()
            return

        _, new_head, _ = run_quick(["git", "-C", repo.abs_path, "rev-parse", "HEAD"])
        commits_log: list[str] = []
        delta = 0
        delta_kind = "none"
        final_status = FetchStatus.SYNCED
        note = "already up to date"

        if effective_mode == FetchMode.FETCH:
            if repo.upstream:
                rc_b, behind_s, _ = run_quick(
                    ["git", "-C", repo.abs_path, "rev-list", "--count", f"HEAD..{repo.upstream}"]
                )
                if rc_b == 0 and behind_s.isdigit():
                    delta = int(behind_s)
                if delta > 0:
                    delta_kind = "behind"
                    final_status = FetchStatus.WARN if detached_note else FetchStatus.UPDATED
                    note = f"{delta} new commit(s) fetched from {repo.upstream}"
                    _, log_out, _ = run_quick(
                        ["git", "-C", repo.abs_path, "log", "--oneline", "--no-decorate", "-n", "25", f"HEAD..{repo.upstream}"]
                    )
                    if log_out:
                        commits_log = log_out.splitlines()
                else:
                    note = "fetched; already up to date"
            else:
                note = "fetched remotes (no upstream tracking branch)"

            if detached_note:
                final_status = FetchStatus.WARN
                note = "detached HEAD: fetched remote only"
        else:
            if repo.old_head and new_head and repo.old_head != new_head:
                rc_c, cnt_s, _ = run_quick(
                    ["git", "-C", repo.abs_path, "rev-list", "--count", f"{repo.old_head}..{new_head}"]
                )
                delta = int(cnt_s) if (rc_c == 0 and cnt_s.isdigit()) else 1
                delta_kind = "pulled"
                final_status = FetchStatus.UPDATED
                note = f"updated +{delta} commit(s) ({repo.old_head[:7]}..{new_head[:7]})"
                _, log_out, _ = run_quick(
                    ["git", "-C", repo.abs_path, "log", "--oneline", "--no-decorate", "-n", "25", f"{repo.old_head}..{new_head}"]
                )
                if log_out:
                    commits_log = log_out.splitlines()

        with self.lock:
            repo.new_head = new_head
            repo.status = final_status
            repo.progress = 1.0
            repo.stage = final_status.value
            repo.delta_commits = delta
            repo.delta_kind = delta_kind
            repo.summary_note = note
            repo.commits_log = commits_log
            repo.output_lines = raw_lines or ["Already up to date."]
            repo.elapsed = elapsed
        self._notify()

    @staticmethod
    def _kill_proc(proc: subprocess.Popen) -> None:
        try:
            proc.terminate()
        except OSError:
            pass

    def snapshot_stats(self, is_scanning: bool = False) -> dict:
        with self.lock:
            total = len(self.repos)
            synced = sum(1 for r in self.repos if r.status == FetchStatus.SYNCED)
            updated = sum(1 for r in self.repos if r.status == FetchStatus.UPDATED)
            warn = sum(1 for r in self.repos if r.status == FetchStatus.WARN)
            failed = sum(1 for r in self.repos if r.status == FetchStatus.FAILED)
            running = sum(1 for r in self.repos if r.status == FetchStatus.RUNNING)
            queued = sum(1 for r in self.repos if r.status == FetchStatus.QUEUED)
            dirty = sum(1 for r in self.repos if r.dirty_count > 0)
            done = synced + updated + warn + failed
            ok = synced + updated
            total_commits = sum(r.delta_commits for r in self.repos if r.delta_commits > 0)

            if total == 0:
                overall_progress = 1.0
                health_ratio = 1.0
            else:
                if self.running or queued > 0 or running > 0:
                    overall_progress = sum(r.progress for r in self.repos) / total
                else:
                    overall_progress = (ok + warn * 0.5) / total
                health_ratio = (total - failed) / total

            if self.running and self.run_started_at > 0:
                elapsed = time.monotonic() - self.run_started_at
            elif self.run_finished_at > 0 and self.run_started_at > 0:
                elapsed = self.run_finished_at - self.run_started_at
            else:
                elapsed = 0.0

            return {
                "total": total,
                "done": done,
                "ok": ok,
                "synced": synced,
                "updated": updated,
                "warn": warn,
                "failed": failed,
                "running": running,
                "queued": queued,
                "dirty": dirty,
                "total_commits": total_commits,
                "overall_progress": overall_progress,
                "health_ratio": health_ratio,
                "elapsed": elapsed,
                "is_running": self.running,
                "is_scanning": is_scanning,
                "auth": self.auth,
            }
