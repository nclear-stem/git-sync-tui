"""Selective Push engine supporting non-blocking single-repo and batch pushes to GitHub main."""

from __future__ import annotations

import re
import shlex
import subprocess
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor, wait as wait_futures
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


class PushStatus(str, Enum):
    IDLE = "idle"
    QUEUED = "queued"
    RUNNING = "running"
    PUSHED = "pushed"
    UP2DATE = "up2date"
    DRYRUN = "dryrun"
    WARN = "warn"
    FAILED = "failed"


@dataclass
class PushRepoState:
    index: int
    rel_path: str
    abs_path: str
    branch: str = "..."
    upstream: str = ""
    remote_name: str = ""
    remote_url: str = ""
    github_owner: str = ""
    github_repo: str = ""
    is_github: bool = False
    is_owned: bool = False
    is_detached: bool = False

    ahead_count: int = 0
    behind_count: int = 0
    dirty_count: int = 0
    status_lines: list[str] = field(default_factory=list)
    unpushed_commits: list[str] = field(default_factory=list)

    status: PushStatus = PushStatus.IDLE
    progress: float = 0.0
    stage: str = "idle"
    pushed_commits: int = 0
    elapsed: float = 0.0
    command_str: str = ""
    summary_note: str = ""
    output_lines: list[str] = field(default_factory=list)

    @property
    def repo_name(self) -> str:
        return self.rel_path.rsplit("/", 1)[1] if "/" in self.rel_path else self.rel_path

    @property
    def target_ref_label(self) -> str:
        return f"{self.remote_name or 'origin'}/main"

    @property
    def push_refspec(self) -> str:
        return "main" if self.branch == "main" else "HEAD:refs/heads/main"


_RE_ENUM = re.compile(r"Enumerating objects:\s*(\d+)", re.I)
_RE_COUNT = re.compile(r"Counting objects:\s*(\d+)%", re.I)
_RE_COMPRESS = re.compile(r"Compressing objects:\s*(\d+)%", re.I)
_RE_WRITE = re.compile(r"Writing objects:\s*(\d+)%", re.I)
_RE_REMOTE_RESOLVE = re.compile(r"remote:\s*Resolving deltas:\s*(\d+)%", re.I)


def parse_push_progress(line: str, current: float) -> tuple[float, str | None]:
    s = line.strip()
    if not s:
        return current, None
    if m := _RE_REMOTE_RESOLVE.search(s):
        pct = int(m.group(1))
        return max(current, 0.85 + 0.13 * (pct / 100.0)), f"remote deltas {pct}%"
    if m := _RE_WRITE.search(s):
        pct = int(m.group(1))
        return max(current, 0.45 + 0.40 * (pct / 100.0)), f"writing {pct}%"
    if m := _RE_COMPRESS.search(s):
        pct = int(m.group(1))
        return max(current, 0.30 + 0.15 * (pct / 100.0)), f"compressing {pct}%"
    if m := _RE_COUNT.search(s):
        pct = int(m.group(1))
        return max(current, 0.18 + 0.12 * (pct / 100.0)), f"counting {pct}%"
    if _RE_ENUM.search(s):
        return max(current, 0.18), "enumerating"
    if s.startswith("To ") or "Everything up-to-date" in s:
        return max(current, 0.96), "finalizing"
    return current, None


def extract_push_error(lines: Sequence[str], returncode: int) -> str:
    joined = "\n".join(lines).lower()
    if "non-fast-forward" in joined or "fetch first" in joined or "updates were rejected" in joined:
        return "rejected (remote ahead / non-fast-forward — fetch/pull first)"
    if "permission to " in joined and "denied" in joined:
        return "permission denied on remote repository"
    if "authentication failed" in joined or "could not read username" in joined or "terminal prompts disabled" in joined:
        return "authentication failed (check gh / git login)"
    if "protected branch" in joined:
        return "rejected by protected branch rule"
    if "could not resolve host" in joined or "unable to access" in joined:
        return "network / GitHub unreachable"
    if "repository not found" in joined:
        return "remote repository not found"
    if "timed out" in joined:
        return "push timed out"
    for line in reversed(lines):
        clean = line.strip()
        if clean.startswith(("fatal:", "error:", "remote: error:", "!")):
            return clean[:74]
    for line in reversed(lines):
        clean = line.strip()
        if clean:
            return clean[:74]
    return f"exit code {returncode}"


def push_readiness_rank(repo: PushRepoState) -> int:
    if repo.status == PushStatus.FAILED:
        return 0
    if repo.status == PushStatus.RUNNING:
        return 1
    if repo.status == PushStatus.QUEUED:
        return 2
    if repo.status == PushStatus.PUSHED:
        return 3
    if repo.status in (PushStatus.UP2DATE, PushStatus.DRYRUN):
        return 4
    if repo.ahead_count > 0:
        return 5 if repo.is_owned else 6
    if repo.dirty_count > 0:
        return 7 if repo.is_owned else 8
    if repo.is_owned:
        return 9
    if not repo.remote_name:
        return 11
    return 10


class PushEngine:
    """Thread-safe non-blocking manual selective push orchestrator."""

    def __init__(
        self,
        root: str,
        jobs: int = 4,
        target_branch: str = "main",
        github_only: bool = False,
        timeout: float = 120.0,
        max_depth: int | None = None,
        on_change: Callable[[], None] | None = None,
    ) -> None:
        self.root = root
        self.jobs = max(1, jobs)
        self.target_branch = target_branch
        self.github_only = github_only
        self.timeout = timeout
        self.max_depth = max_depth
        self._on_change = on_change

        self.lock = threading.RLock()
        self.auth: AuthStatus = AuthStatus()
        self.repos: list[PushRepoState] = []
        self.run_started_at: float = 0.0
        self.run_finished_at: float = 0.0

        self._cancel_event = threading.Event()
        self._active_procs: set[subprocess.Popen] = set()
        self._in_flight: set[int] = set()
        self._futures: set[Future] = set()
        self._pool: ThreadPoolExecutor | None = None

    @property
    def running(self) -> bool:
        with self.lock:
            return bool(self._in_flight)

    def _notify(self) -> None:
        if self._on_change is not None:
            self._on_change()

    def _ensure_pool(self) -> ThreadPoolExecutor:
        if self._pool is None:
            self._pool = ThreadPoolExecutor(max_workers=self.jobs)
        return self._pool

    def _apply_info(self, repo: PushRepoState, info: dict) -> None:
        repo.branch = info["branch"]
        repo.is_detached = info["is_detached"]
        repo.upstream = info["upstream"]
        repo.remote_name = info["remote_name"]
        repo.remote_url = info["remote_url"]
        repo.is_github = info["is_github"]
        repo.github_owner = info["github_owner"]
        repo.github_repo = info["github_repo"]
        repo.is_owned = info["is_owned"]
        repo.ahead_count = info["ahead_count"]
        repo.behind_count = info["behind_count"]
        repo.dirty_count = info["dirty_count"]
        repo.status_lines = list(info["status_lines"])
        repo.unpushed_commits = list(info["unpushed_commits"])

    def load_scanned(self, auth: AuthStatus, scanned_items: list[tuple[str, str, dict]]) -> None:
        states: list[PushRepoState] = []
        for rel, absp, info in scanned_items:
            if self.github_only and not info["is_github"]:
                continue
            r = PushRepoState(index=len(states), rel_path=rel, abs_path=absp)
            self._apply_info(r, info)
            states.append(r)
        with self.lock:
            self.auth = auth
            self.repos = states
        self._notify()

    def scan_standalone(self, auth: AuthStatus | None = None) -> list[PushRepoState]:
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
            for fut in list(self._futures):
                fut.cancel()
            procs = list(self._active_procs)
            pool = self._pool
            self._pool = None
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
        if pool is not None:
            pool.shutdown(wait=False, cancel_futures=True)

    def start_push(
        self,
        repo_indices: Iterable[int],
        dry_run: bool = False,
        commit_message: str | None = None,
    ) -> int:
        """Enqueue one or more selected repos non-blockingly for push to GitHub main.

        Returns the number of newly queued repositories.
        """
        with self.lock:
            idx_set = set(repo_indices)
            candidates = [r for r in self.repos if r.index in idx_set]
            targets = [r for r in candidates if r.index not in self._in_flight]
            if not targets:
                return 0

            self._cancel_event.clear()
            if not self._in_flight:
                self.run_started_at = time.monotonic()
                self.run_finished_at = 0.0

            pool = self._ensure_pool()
            for r in targets:
                r.status = PushStatus.QUEUED
                r.progress = 0.0
                r.stage = "queued"
                r.pushed_commits = 0
                r.elapsed = 0.0
                r.summary_note = ""
                r.output_lines = []
                self._in_flight.add(r.index)
                fut = pool.submit(self._run_one_tracked, r, dry_run, commit_message)
                self._futures.add(fut)

        self._notify()
        return len(targets)

    def wait(self) -> None:
        while True:
            with self.lock:
                pending = list(self._futures)
            if not pending:
                break
            wait_futures(pending)
            with self.lock:
                self._futures = {f for f in self._futures if not f.done()}

    def _run_one_tracked(
        self,
        repo: PushRepoState,
        dry_run: bool,
        commit_message: str | None,
    ) -> None:
        try:
            self._push_one(repo, dry_run, commit_message)
        finally:
            with self.lock:
                self._in_flight.discard(repo.index)
                self._futures = {f for f in self._futures if not f.done()}
                if not self._in_flight:
                    self.run_finished_at = time.monotonic()
            self._notify()

    def _push_one(
        self,
        repo: PushRepoState,
        dry_run: bool,
        commit_message: str | None,
    ) -> None:
        if self._cancel_event.is_set():
            return

        t0 = time.monotonic()
        with self.lock:
            repo.status = PushStatus.RUNNING
            repo.progress = 0.08
            repo.stage = "checking"
        self._notify()

        info = inspect_basic_repo(repo.abs_path, self.auth.username)
        with self.lock:
            self._apply_info(repo, info)

        if not repo.remote_name:
            with self.lock:
                repo.status = PushStatus.WARN
                repo.progress = 1.0
                repo.stage = "no remote"
                repo.summary_note = "no remote configured (cannot push)"
                repo.output_lines = ["Skipped: no git remote configured for this repository."]
                repo.elapsed = time.monotonic() - t0
            self._notify()
            return

        raw_lines: list[str] = []

        if commit_message and repo.dirty_count > 0 and not dry_run:
            with self.lock:
                repo.stage = "committing"
                repo.progress = 0.12
            self._notify()

            rc_add, out_add, err_add = run_quick(["git", "-C", repo.abs_path, "add", "-A"], timeout=30.0)
            if rc_add != 0:
                msg = err_add or out_add or f"git add failed ({rc_add})"
                with self.lock:
                    repo.status = PushStatus.FAILED
                    repo.progress = 0.35
                    repo.stage = "add failed"
                    repo.summary_note = msg[:74]
                    repo.output_lines = [msg]
                    repo.elapsed = time.monotonic() - t0
                self._notify()
                return

            rc_ci, out_ci, err_ci = run_quick(
                ["git", "-C", repo.abs_path, "commit", "-m", commit_message],
                timeout=30.0,
            )
            if out_ci:
                raw_lines.extend(out_ci.splitlines())
            if err_ci:
                raw_lines.extend(err_ci.splitlines())
            if rc_ci != 0 and "nothing to commit" not in (out_ci + err_ci).lower():
                err_msg = extract_push_error(raw_lines, rc_ci)
                with self.lock:
                    repo.status = PushStatus.FAILED
                    repo.progress = 0.35
                    repo.stage = "commit failed"
                    repo.summary_note = err_msg
                    repo.output_lines = raw_lines or [f"git commit failed ({rc_ci})"]
                    repo.elapsed = time.monotonic() - t0
                self._notify()
                return

            info2 = inspect_basic_repo(repo.abs_path, self.auth.username)
            with self.lock:
                self._apply_info(repo, info2)

        commits_before = repo.ahead_count
        refspec = (
            self.target_branch
            if repo.branch == self.target_branch
            else f"HEAD:refs/heads/{self.target_branch}"
        )

        push_args = ["push", "--progress"]
        if dry_run:
            push_args.append("--dry-run")
        if not dry_run and repo.branch == self.target_branch and not repo.upstream:
            push_args.append("-u")
        push_args.extend([repo.remote_name, refspec])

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
        cmd.extend(push_args)

        with self.lock:
            repo.command_str = "git " + " ".join(push_args)
            repo.progress = 0.16
            repo.stage = "dry-run" if dry_run else "pushing"
        self._notify()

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
                repo.status = PushStatus.FAILED
                repo.progress = 0.35
                repo.stage = "error"
                repo.summary_note = str(exc)
                repo.output_lines = [*raw_lines, str(exc)]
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
                    or _RE_WRITE.search(cleaned)
                    or _RE_REMOTE_RESOLVE.search(cleaned)
                )
                if not is_prog or not raw_lines or not raw_lines[-1].startswith(cleaned[:14]):
                    raw_lines.append(cleaned)
                else:
                    raw_lines[-1] = cleaned

                new_p, new_stage = parse_push_progress(cleaned, repo.progress)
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
                repo.status = PushStatus.WARN
                repo.stage = "cancelled"
                repo.summary_note = "cancelled by user"
                repo.output_lines = raw_lines or ["Cancelled by user."]
                repo.elapsed = elapsed
            self._notify()
            return

        if timed_out:
            raw_lines.append(f"fatal: git push timed out after {self.timeout:.0f}s")
            returncode = 124

        if returncode != 0:
            err_msg = extract_push_error(raw_lines, returncode)
            with self.lock:
                repo.status = PushStatus.FAILED
                repo.progress = max(0.35, min(repo.progress, 0.85))
                repo.stage = "failed"
                repo.summary_note = err_msg
                repo.output_lines = raw_lines or [f"git push failed with exit code {returncode}"]
                repo.elapsed = elapsed
            self._notify()
            return

        joined = "\n".join(raw_lines)
        already_up_to_date = "Everything up-to-date" in joined

        if not dry_run:
            refreshed = inspect_basic_repo(repo.abs_path, self.auth.username)
            with self.lock:
                self._apply_info(repo, refreshed)

        with self.lock:
            repo.progress = 1.0
            repo.elapsed = elapsed
            repo.output_lines = raw_lines or ["Everything up-to-date"]
            if dry_run:
                repo.status = PushStatus.DRYRUN
                repo.stage = "dry-run ok"
                repo.pushed_commits = 0 if already_up_to_date else max(1, commits_before)
                repo.summary_note = (
                    f"dry-run ok: everything up-to-date ({repo.remote_name}/{self.target_branch})"
                    if already_up_to_date
                    else f"dry-run ok: would push {repo.pushed_commits} commit(s) → {repo.remote_name}/{self.target_branch}"
                )
            elif already_up_to_date:
                repo.status = PushStatus.UP2DATE
                repo.stage = "up-to-date"
                repo.pushed_commits = 0
                repo.summary_note = f"everything up-to-date on {repo.remote_name}/{self.target_branch}"
            else:
                repo.status = PushStatus.PUSHED
                repo.stage = "pushed"
                repo.pushed_commits = max(1, commits_before)
                repo.summary_note = f"pushed ↑{repo.pushed_commits} commit(s) → {repo.remote_name}/{self.target_branch}"
        self._notify()

    @staticmethod
    def _kill_proc(proc: subprocess.Popen) -> None:
        try:
            proc.terminate()
        except OSError:
            pass

    def snapshot_stats(self, selected_count: int = 0, is_scanning: bool = False) -> dict:
        with self.lock:
            total = len(self.repos)
            mine = sum(1 for r in self.repos if r.is_owned)
            ahead_repos = sum(1 for r in self.repos if r.ahead_count > 0)
            ahead_commits = sum(r.ahead_count for r in self.repos)
            dirty_repos = sum(1 for r in self.repos if r.dirty_count > 0)
            pushed = sum(1 for r in self.repos if r.status == PushStatus.PUSHED)
            up2date = sum(1 for r in self.repos if r.status == PushStatus.UP2DATE)
            dryrun = sum(1 for r in self.repos if r.status == PushStatus.DRYRUN)
            failed = sum(1 for r in self.repos if r.status == PushStatus.FAILED)
            running = sum(1 for r in self.repos if r.status == PushStatus.RUNNING)
            queued = sum(1 for r in self.repos if r.status == PushStatus.QUEUED)
            pushed_commits = sum(r.pushed_commits for r in self.repos)

            active_batch = [r for r in self.repos if r.status != PushStatus.IDLE]
            batch_count = len(active_batch)
            is_running = bool(self._in_flight)

            if batch_count > 0:
                batch_progress = sum(r.progress for r in active_batch) / batch_count
            else:
                batch_progress = (ahead_repos / total) if total > 0 else 0.0

            if is_running and self.run_started_at > 0:
                elapsed = time.monotonic() - self.run_started_at
            elif self.run_finished_at > 0 and self.run_started_at > 0:
                elapsed = self.run_finished_at - self.run_started_at
            else:
                elapsed = 0.0

            return {
                "total": total,
                "mine": mine,
                "selected": selected_count,
                "ahead_repos": ahead_repos,
                "ahead_commits": ahead_commits,
                "dirty_repos": dirty_repos,
                "pushed": pushed,
                "up2date": up2date,
                "dryrun": dryrun,
                "failed": failed,
                "running": running,
                "queued": queued,
                "pushed_commits": pushed_commits,
                "batch_count": batch_count,
                "batch_progress": batch_progress,
                "elapsed": elapsed,
                "is_running": is_running,
                "is_scanning": is_scanning,
                "auth": self.auth,
            }
