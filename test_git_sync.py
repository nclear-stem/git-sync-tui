"""Automated tests for unified git-sync-tui (Menu + Fetch + Push)."""

from __future__ import annotations

import re
import subprocess
import tempfile
import unittest
from pathlib import Path

from core import (
    AuthStatus,
    discover_repos,
    inspect_basic_repo,
    parse_gh_auth_output,
    parse_github_remote,
)
from fetch_engine import FetchEngine, FetchMode, FetchStatus
from push_engine import PushEngine, PushStatus
from renderer import (
    AppScreen,
    FetchFilterMode,
    FetchSortKey,
    PushFilterMode,
    PushSortKey,
    UnifiedViewState,
    display_width,
    render_fetch_frame,
    render_fetch_static,
    render_menu_frame,
    render_push_frame,
    render_push_static,
)
from tui import filter_and_sort_fetch, filter_and_sort_push, parse_args


ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def _strip_ansi(s: str) -> str:
    return ANSI_RE.sub("", s)


def _git(cwd: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", "-C", str(cwd), *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return res.stdout.strip()


class TestUnifiedEndToEnd(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.remotes = self.base / "remotes"
        self.work = self.base / "workspace"
        self.remotes.mkdir()
        self.work.mkdir()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _make_repo(self, name: str, rel: str | None = None) -> tuple[Path, Path, Path]:
        bare = self.remotes / f"{name}.git"
        subprocess.run(["git", "init", "--bare", "-b", "main", str(bare)], check=True, capture_output=True)

        seed = self.base / f"seed_{name}"
        seed.mkdir()
        _git(seed, "init", "-b", "main")
        _git(seed, "config", "user.email", "test@example.com")
        _git(seed, "config", "user.name", "Test")
        (seed / "README.md").write_text("v1\n", encoding="utf-8")
        _git(seed, "add", "README.md")
        _git(seed, "commit", "-m", "initial")
        _git(seed, "remote", "add", "origin", str(bare))
        _git(seed, "push", "-u", "origin", "main")

        dest = self.work / (rel or name)
        dest.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "clone", str(bare), str(dest)], check=True, capture_output=True)
        _git(dest, "config", "user.email", "test@example.com")
        _git(dest, "config", "user.name", "Test")
        return dest, seed, bare

    def test_fetch_then_push_unified_workflow(self) -> None:
        # Repo A receives upstream commit -> FETCH pulls it
        repo_a, seed_a, _ = self._make_repo("repo-a", "team/repo-a")
        (seed_a / "README.md").write_text("v2 from remote\n", encoding="utf-8")
        _git(seed_a, "commit", "-am", "remote update")
        _git(seed_a, "push", "origin", "main")

        # Repo B has local commit -> PUSH pushes it to main
        repo_b, _, bare_b = self._make_repo("repo-b")
        (repo_b / "local.txt").write_text("my feature\n", encoding="utf-8")
        _git(repo_b, "add", ".")
        _git(repo_b, "commit", "-m", "local feature")

        auth = AuthStatus(ok=True, checked=True, method="git-credential", username="doraemon4u", protocol="https", detail="gh@doraemon4u (https)")
        raw = discover_repos(str(self.work))
        items = [(rel, absp, inspect_basic_repo(absp, auth.username)) for rel, absp in raw]

        f_eng = FetchEngine(str(self.work), jobs=4, mode=FetchMode.FF_ONLY)
        p_eng = PushEngine(str(self.work), jobs=4, target_branch="main")
        f_eng.load_scanned(auth, items)
        p_eng.load_scanned(auth, items)

        # 1. Run Fetch
        f_eng.start_sync()
        f_eng.wait()
        f_by = {r.rel_path: r for r in f_eng.repos}
        self.assertEqual(f_by["team/repo-a"].status, FetchStatus.UPDATED)
        self.assertEqual(f_by["team/repo-a"].delta_commits, 1)
        self.assertEqual(f_by["repo-b"].status, FetchStatus.SYNCED)

        # 2. Run selective Push ONLY on repo-b
        p_by = {r.rel_path: r for r in p_eng.repos}
        self.assertEqual(p_by["repo-b"].ahead_count, 1)
        p_eng.start_push([p_by["repo-b"].index])
        p_eng.wait()
        self.assertEqual(p_by["repo-b"].status, PushStatus.PUSHED)
        self.assertEqual(p_by["repo-b"].pushed_commits, 1)
        self.assertEqual(_git(bare_b, "rev-parse", "refs/heads/main"), _git(repo_b, "rev-parse", "HEAD"))
        self.assertEqual(p_by["team/repo-a"].status, PushStatus.IDLE)

        # 3. Verify rendering geometry across Menu, Fetch, and Push screens
        view = UnifiedViewState(root_name="workspace", root_path=str(self.work))
        f_stats = f_eng.snapshot_stats()
        p_stats = p_eng.snapshot_stats(selected_count=1)
        vis_f = filter_and_sort_fetch(f_eng.repos, FetchSortKey.STATUS, FetchFilterMode.ALL, "")
        vis_p = filter_and_sort_push(p_eng.repos, PushSortKey.READY, PushFilterMode.ALL, "")

        for w, h in ((84, 25), (104, 30), (74, 20)):
            m_lines = _strip_ansi(render_menu_frame(view, f_stats, p_stats, vis_p, w, h)).split("\n")
            self.assertEqual(len(m_lines), h)
            for line in m_lines:
                self.assertEqual(display_width(line), w, f"Menu width mismatch at {w}x{h}: {line!r}")

            f_lines = _strip_ansi(render_fetch_frame(vis_f, f_stats, view, w, h)).split("\n")
            self.assertEqual(len(f_lines), h)
            for line in f_lines:
                self.assertEqual(display_width(line), w, f"Fetch width mismatch at {w}x{h}: {line!r}")

            view.push.confirm_open = True
            view.push.confirm_targets = [vis_p[0]]
            p_lines = _strip_ansi(render_push_frame(vis_p, p_stats, view, w, h)).split("\n")
            self.assertEqual(len(p_lines), h)
            for line in p_lines:
                self.assertEqual(display_width(line), w, f"Push width mismatch at {w}x{h}: {line!r}")
            view.push.confirm_open = False

        # Static reports
        sf = render_fetch_static(vis_f, f_stats, view, width=92, no_color=True).split("\n")
        self.assertEqual(len(sf), 3 + len(vis_f) + 6)
        for line in sf:
            self.assertEqual(display_width(line), 92)

        sp = render_push_static(vis_p, p_stats, view, width=92, no_color=True).split("\n")
        self.assertEqual(len(sp), 3 + len(vis_p) + 6)
        for line in sp:
            self.assertEqual(display_width(line), 92)


class TestParsersAndCLI(unittest.TestCase):
    def test_auth_and_remote_parsers(self) -> None:
        u, proto = parse_gh_auth_output("✓ Logged in to github.com account doraemon4u (keyring)\n- Git operations protocol: https")
        self.assertEqual((u, proto), ("doraemon4u", "https"))
        self.assertEqual(
            parse_github_remote("https://github.com/doraemon4u/dsh-singinglab-macOS.git"),
            (True, "doraemon4u", "dsh-singinglab-macOS"),
        )

    def test_cli_flags(self) -> None:
        args, extra = parse_args(["--fetch", "--github-only", "-j", "6"])
        self.assertTrue(args.fetch)
        self.assertTrue(args.github_only)
        self.assertEqual(args.jobs, 6)
        self.assertEqual(extra, [])

        args2, _ = parse_args(["--push", "--mine", "-b", "main"])
        self.assertTrue(args2.push)
        self.assertTrue(args2.mine)
        self.assertEqual(args2.branch, "main")


if __name__ == "__main__":
    unittest.main()
