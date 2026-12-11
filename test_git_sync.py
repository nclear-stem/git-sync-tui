"""Automated tests for unified git-sync-tui (Menu + non-blocking single/multi Fetch & Push)."""

from __future__ import annotations

import re
import subprocess
import tempfile
import unittest
from pathlib import Path

from core import (
    AuthStatus,
    Grid,
    discover_repos,
    fuzzy_match_repo,
    inspect_basic_repo,
    parse_gh_auth_output,
    parse_github_remote,
)
from fetch_engine import FetchEngine, FetchMode, FetchStatus
from push_engine import PushEngine, PushStatus
from renderer import (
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
from tui import _resolve_root, filter_and_sort_fetch, filter_and_sort_push, parse_args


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

    def test_single_select_and_non_blocking_fetch_and_push(self) -> None:
        # Repo A receives upstream commit -> single-select FETCH pulls ONLY Repo A
        repo_a, seed_a, _ = self._make_repo("repo-a", "team/repo-a")
        (seed_a / "README.md").write_text("v2 from remote\n", encoding="utf-8")
        _git(seed_a, "commit", "-am", "remote update A")
        _git(seed_a, "push", "origin", "main")

        # Repo B has local commit -> single-select PUSH pushes ONLY Repo B
        repo_b, _, bare_b = self._make_repo("repo-b")
        (repo_b / "local.txt").write_text("my feature B\n", encoding="utf-8")
        _git(repo_b, "add", ".")
        _git(repo_b, "commit", "-m", "local feature B")

        # Repo C also has local commit -> submitted concurrently without waiting for B
        repo_c, _, bare_c = self._make_repo("repo-c")
        (repo_c / "local_c.txt").write_text("my feature C\n", encoding="utf-8")
        _git(repo_c, "add", ".")
        _git(repo_c, "commit", "-m", "local feature C")

        auth = AuthStatus(
            ok=True,
            checked=True,
            method="git-credential",
            username="nclear-stem",
            protocol="https",
            detail="gh@nclear-stem (https)",
        )
        raw = discover_repos(str(self.work))
        items = [(rel, absp, inspect_basic_repo(absp, auth.username)) for rel, absp in raw]

        f_eng = FetchEngine(str(self.work), jobs=4, mode=FetchMode.FF_ONLY)
        p_eng = PushEngine(str(self.work), jobs=4, target_branch="main")
        f_eng.load_scanned(auth, items)
        p_eng.load_scanned(auth, items)

        try:
            # Initially all repos in FETCH are IDLE (no forced global fetch!)
            f_by = {r.rel_path: r for r in f_eng.repos}
            self.assertTrue(all(r.status == FetchStatus.IDLE for r in f_eng.repos))

            # 1. Single-select fetch ONLY repo-a; repo-b and repo-c stay IDLE!
            queued_a = f_eng.start_sync([f_by["team/repo-a"].index])
            self.assertEqual(queued_a, 1)
            f_eng.wait()

            self.assertEqual(f_by["team/repo-a"].status, FetchStatus.UPDATED)
            self.assertEqual(f_by["team/repo-a"].delta_commits, 1)
            self.assertEqual(f_by["repo-b"].status, FetchStatus.IDLE)
            self.assertEqual(f_by["repo-c"].status, FetchStatus.IDLE)
            stats_after_one = f_eng.snapshot_stats()
            self.assertEqual(stats_after_one["batch_count"], 1)
            self.assertEqual(stats_after_one["overall_progress"], 1.0)

            # 2. Non-blocking concurrent single-repo fetch submissions (repo-b then repo-c immediately)
            q_b = f_eng.start_sync([f_by["repo-b"].index])
            q_c = f_eng.start_sync([f_by["repo-c"].index])
            self.assertEqual(q_b, 1)
            self.assertEqual(q_c, 1)
            f_eng.wait()
            self.assertEqual(f_by["repo-b"].status, FetchStatus.SYNCED)
            self.assertEqual(f_by["repo-c"].status, FetchStatus.SYNCED)

            # 3. Non-blocking concurrent single-repo push submissions (repo-b then repo-c immediately; repo-a stays IDLE)
            p_by = {r.rel_path: r for r in p_eng.repos}
            self.assertEqual(p_by["repo-b"].ahead_count, 1)
            self.assertEqual(p_by["repo-c"].ahead_count, 1)
            pb = p_eng.start_push([p_by["repo-b"].index])
            pc = p_eng.start_push([p_by["repo-c"].index])
            self.assertEqual(pb, 1)
            self.assertEqual(pc, 1)
            p_eng.wait()

            self.assertEqual(p_by["repo-b"].status, PushStatus.PUSHED)
            self.assertEqual(p_by["repo-c"].status, PushStatus.PUSHED)
            self.assertEqual(p_by["team/repo-a"].status, PushStatus.IDLE)
            self.assertEqual(_git(bare_b, "rev-parse", "refs/heads/main"), _git(repo_b, "rev-parse", "HEAD"))
            self.assertEqual(_git(bare_c, "rev-parse", "refs/heads/main"), _git(repo_c, "rev-parse", "HEAD"))

            # 4. Verify rendering dimensions across Menu, Fetch (with checkboxes & IDLE rows), and Push
            view = UnifiedViewState(root_name="workspace", root_path=str(self.work))
            view.fetch.marked_indices = {f_by["repo-b"].index}
            f_stats = f_eng.snapshot_stats(selected_count=1)
            p_stats = p_eng.snapshot_stats(selected_count=1)
            vis_f = filter_and_sort_fetch(f_eng.repos, FetchSortKey.STATUS, FetchFilterMode.ALL, "")
            vis_p = filter_and_sort_push(p_eng.repos, PushSortKey.READY, PushFilterMode.ALL, "")

            for w, h in ((84, 25), (104, 30), (74, 20)):
                m_raw = render_menu_frame(view, f_stats, p_stats, vis_p, w, h)
                self.assertNotIn("\x1b[48;", m_raw, "Default transparent menu must not emit opaque bg")
                m_lines = _strip_ansi(m_raw).split("\n")
                self.assertEqual(len(m_lines), h)
                for line in m_lines:
                    self.assertEqual(display_width(line), w, f"Menu width mismatch at {w}x{h}: {line!r}")

                f_raw = render_fetch_frame(vis_f, f_stats, view, w, h)
                self.assertNotIn("\x1b[48;", f_raw, "Default transparent fetch must not emit opaque bg")
                f_lines = _strip_ansi(f_raw).split("\n")
                self.assertEqual(len(f_lines), h)
                for line in f_lines:
                    self.assertEqual(display_width(line), w, f"Fetch width mismatch at {w}x{h}: {line!r}")

                # Also verify active quick-search bar + fuzzy highlight rendering
                view.fetch.search_active = True
                view.fetch.search_query = "rep"
                fs_raw = render_fetch_frame(vis_f, f_stats, view, w, h)
                self.assertNotIn("\x1b[48;", fs_raw)
                for line in _strip_ansi(fs_raw).split("\n"):
                    self.assertEqual(display_width(line), w)
                view.fetch.search_active = False
                view.fetch.search_query = ""

                view.fetch.log_open = True
                self.assertNotIn("\x1b[48;", render_fetch_frame(vis_f, f_stats, view, w, h))
                view.fetch.log_open = False

                view.push.confirm_open = True
                view.push.confirm_targets = [vis_p[0]]
                p_raw = render_push_frame(vis_p, p_stats, view, w, h)
                self.assertNotIn("\x1b[48;", p_raw, "Default transparent push modal must not emit opaque bg")
                p_lines = _strip_ansi(p_raw).split("\n")
                self.assertEqual(len(p_lines), h)
                for line in p_lines:
                    self.assertEqual(display_width(line), w, f"Push width mismatch at {w}x{h}: {line!r}")
                view.push.confirm_open = False

                view.push.log_open = True
                self.assertNotIn("\x1b[48;", render_push_frame(vis_p, p_stats, view, w, h))
                view.push.log_open = False

            sf = render_fetch_static(vis_f, f_stats, view, width=92, no_color=True).split("\n")
            self.assertEqual(len(sf), 3 + len(vis_f) + 6)
            for line in sf:
                self.assertEqual(display_width(line), 92)

            sp = render_push_static(vis_p, p_stats, view, width=92, no_color=True).split("\n")
            self.assertEqual(len(sp), 3 + len(vis_p) + 6)
            for line in sp:
                self.assertEqual(display_width(line), 92)
        finally:
            f_eng.cancel()
            p_eng.cancel()


class TestParsersAndCLI(unittest.TestCase):
    def test_auth_and_remote_parsers(self) -> None:
        u, proto = parse_gh_auth_output(
            "✓ Logged in to github.com account doraemon4u (keyring)\n- Git operations protocol: https"
        )
        self.assertEqual((u, proto), ("doraemon4u", "https"))
        self.assertEqual(
            parse_github_remote("https://github.com/doraemon4u/dsh-singinglab-macOS.git"),
            (True, "doraemon4u", "dsh-singinglab-macOS"),
        )

    def test_cli_flags(self) -> None:
        args, extra = parse_args(["--fetch", "--all", "--github-only", "-j", "6"])
        self.assertTrue(args.fetch)
        self.assertTrue(args.auto_fetch_all)
        self.assertTrue(args.github_only)
        self.assertEqual(args.jobs, 6)
        self.assertEqual(extra, [])

        args2, _ = parse_args(["--push", "--mine", "-b", "main"])
        self.assertTrue(args2.push)
        self.assertTrue(args2.mine)
        self.assertEqual(args2.branch, "main")

    def test_resolve_root_steps_up_when_run_inside_self_repo(self) -> None:
        import os

        tool_dir = os.path.dirname(os.path.abspath(__file__))
        parent_dir = os.path.dirname(tool_dir)
        old_cwd = os.getcwd()
        try:
            os.chdir(tool_dir)
            # Explicit "." stays strictly on tool_dir
            self.assertEqual(os.path.realpath(_resolve_root(".")), os.path.realpath(tool_dir))
            # Implicit None steps up to parent when sibling repos exist in parent
            siblings = [
                p for _, p in discover_repos(parent_dir, max_depth=2)
                if os.path.realpath(p) != os.path.realpath(tool_dir)
            ]
            if siblings:
                self.assertEqual(os.path.realpath(_resolve_root(None)), os.path.realpath(parent_dir))
        finally:
            os.chdir(old_cwd)

    def test_fuzzy_search_ranking_and_highlights(self) -> None:
        # Exact leaf > prefix > fuzzy subsequence
        ok1, s1, h1 = fuzzy_match_repo("git-sync-tui", "tools/git-sync-tui")
        ok2, s2, h2 = fuzzy_match_repo("git", "tools/git-sync-tui")
        ok3, s3, h3 = fuzzy_match_repo("gstui", "tools/git-sync-tui")
        ok4, s4, _ = fuzzy_match_repo("dsh mac", "dsh/dsh-singinglab-macos")
        ok5, _, _ = fuzzy_match_repo("zzz", "tools/git-sync-tui")
        ok6, s6, _ = fuzzy_match_repo("dev", "libs/runtime", "dev origin/dev")

        self.assertTrue(ok1 and ok2 and ok3 and ok4 and ok6)
        self.assertFalse(ok5)
        self.assertGreater(s1, s2)
        self.assertGreater(s2, s3)
        self.assertGreater(s4, s6)
        self.assertEqual(len(h3), 5)  # g, s, t, u, i highlighted
        self.assertIn(6, h1)  # leaf start highlighted

    def test_ten_cell_segmented_progress_bar(self) -> None:
        for ratio, expected_filled_or_partial in ((0.0, 0), (0.08, 1), (0.5, 5), (0.68, 7), (1.0, 10)):
            g = Grid(19, 1)
            g.draw_bar(0, 0, 19, ratio, "2")
            row = "".join(g.ch)
            # Must be 10 discrete cells separated by single spaces (len 19)
            self.assertEqual(len(row), 19)
            cells = [row[i] for i in range(0, 19, 2)]
            gaps = [row[i] for i in range(1, 19, 2)]
            self.assertEqual(len(cells), 10)
            self.assertTrue(all(ch == " " for ch in gaps), f"Expected space separators in {row!r}")
            self.assertTrue(all(ch in ("█", "▒", "░") for ch in cells))
            lit = sum(1 for ch in cells if ch in ("█", "▒"))
            self.assertEqual(lit, expected_filled_or_partial, f"ratio={ratio} row={row!r}")


if __name__ == "__main__":
    unittest.main()
