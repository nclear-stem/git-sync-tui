"""Unified coverage-report style renderer for git-sync-tui (Menu + Fetch + Push)."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Sequence

from core import (
    AuthStatus,
    Grid,
    char_width,
    display_width,
    fuzzy_match_repo,
    truncate_left,
    truncate_right,
)
from fetch_engine import FetchMode, FetchRepoState, FetchStatus
from push_engine import PushRepoState, PushStatus


class AppScreen(str, Enum):
    MENU = "menu"
    FETCH = "fetch"
    PUSH = "push"


class FetchSortKey(str, Enum):
    STATUS = "status"
    NAME = "name"
    DELTA = "delta"
    TIME = "time"

    def next_key(self) -> "FetchSortKey":
        order = (FetchSortKey.STATUS, FetchSortKey.NAME, FetchSortKey.DELTA, FetchSortKey.TIME)
        return order[(order.index(self) + 1) % len(order)]

    @property
    def description(self) -> str:
        return {
            FetchSortKey.STATUS: "sorted by status, issues first",
            FetchSortKey.NAME: "sorted by name, ascending",
            FetchSortKey.DELTA: "sorted by delta, descending",
            FetchSortKey.TIME: "sorted by time, descending",
        }[self]


class FetchFilterMode(str, Enum):
    ALL = "all"
    UPDATED = "updated"
    FAILED = "failed"
    WARN = "warn"
    DIRTY = "dirty"

    def next_filter(self) -> "FetchFilterMode":
        order = (
            FetchFilterMode.ALL,
            FetchFilterMode.UPDATED,
            FetchFilterMode.FAILED,
            FetchFilterMode.WARN,
            FetchFilterMode.DIRTY,
        )
        return order[(order.index(self) + 1) % len(order)]


class PushSortKey(str, Enum):
    READY = "ready"
    NAME = "name"
    AHEAD = "ahead"
    DIRTY = "dirty"

    def next_key(self) -> "PushSortKey":
        order = (PushSortKey.READY, PushSortKey.NAME, PushSortKey.AHEAD, PushSortKey.DIRTY)
        return order[(order.index(self) + 1) % len(order)]

    @property
    def description(self) -> str:
        return {
            PushSortKey.READY: "sorted by push readiness",
            PushSortKey.NAME: "sorted by name, ascending",
            PushSortKey.AHEAD: "sorted by unpushed, descending",
            PushSortKey.DIRTY: "sorted by dirty, descending",
        }[self]


class PushFilterMode(str, Enum):
    ALL = "all"
    MINE = "mine"
    READY = "ready"
    AHEAD = "ahead"
    DIRTY = "dirty"

    def next_filter(self) -> "PushFilterMode":
        order = (
            PushFilterMode.ALL,
            PushFilterMode.MINE,
            PushFilterMode.READY,
            PushFilterMode.AHEAD,
            PushFilterMode.DIRTY,
        )
        return order[(order.index(self) + 1) % len(order)]


@dataclass
class FetchViewState:
    mode: FetchMode = FetchMode.PULL
    jobs: int = 8
    sort_key: FetchSortKey = FetchSortKey.STATUS
    filter_mode: FetchFilterMode = FetchFilterMode.ALL
    search_query: str = ""
    search_active: bool = False
    selected_idx: int = 0
    scroll_offset: int = 0
    marked_indices: set[int] = field(default_factory=set)
    log_open: bool = False
    log_scroll: int = 0


@dataclass
class PushViewState:
    target_branch: str = "main"
    jobs: int = 4
    sort_key: PushSortKey = PushSortKey.READY
    filter_mode: PushFilterMode = PushFilterMode.ALL
    search_query: str = ""
    search_active: bool = False
    selected_idx: int = 0
    scroll_offset: int = 0
    marked_indices: set[int] = field(default_factory=set)
    confirm_open: bool = False
    confirm_targets: list[PushRepoState] = field(default_factory=list)
    commit_prompt_active: bool = False
    commit_message: str = "chore: sync updates"
    log_open: bool = False
    log_scroll: int = 0


@dataclass
class UnifiedViewState:
    root_name: str
    root_path: str
    github_only: bool = False
    screen: AppScreen = AppScreen.MENU
    menu_idx: int = 0  # 0 = FETCH, 1 = PUSH
    status_toast: str = ""
    fetch: FetchViewState = field(default_factory=FetchViewState)
    push: PushViewState = field(default_factory=PushViewState)


# ══════════════════════════════════════════════════════════════════════════════
# 1. MODE LAUNCHER SCREEN (FETCH vs PUSH)
# ══════════════════════════════════════════════════════════════════════════════

def render_menu_frame(
    view: UnifiedViewState,
    fetch_stats: dict,
    push_stats: dict,
    highlight_repos: Sequence[PushRepoState],
    width: int,
    height: int,
    no_color: bool = False,
    transparent: bool = True,
) -> str:
    """Render coverage-report styled mode selector screen (FETCH vs PUSH)."""
    W = max(72, width)
    H = max(18, height)
    g = Grid(W, H)

    auth: AuthStatus = push_stats["auth"]
    scanning: bool = push_stats["is_scanning"]
    total: int = push_stats["total"]
    mine: int = push_stats["mine"]
    ahead_repos: int = push_stats["ahead_repos"]
    ahead_commits: int = push_stats["ahead_commits"]
    dirty_repos: int = push_stats["dirty_repos"]

    # Outer rounded frame
    g.box(0, 0, W, H, fg="7")
    title = f" git-sync · {truncate_right(view.root_name, max(12, W - 40))} "
    g.text(2, 0, title, "1")

    if not auth.checked:
        auth_txt, auth_col = "checking auth...", "3"
    elif auth.ok:
        auth_txt, auth_col = f"{auth.detail} ✓", "2"
    else:
        auth_txt, auth_col = "auth missing ✗", "5"
    badge = f" menu · {auth_txt} "
    bx = W - 2 - display_width(badge)
    if bx > 2 + display_width(title) + 1:
        cx = g.text(bx, 0, " menu", "3")
        cx = g.text(cx, 0, " · ", "7")
        g.text(cx, 0, auth_txt + " ", auth_col)

    # Header columns
    x_cursor = 4 if transparent else 2
    x_mode = 6 if transparent else 4
    x_act = 18 if transparent else 17
    x_right_col = max(x_act + 24, W - (21 if transparent else 24))
    g.text(x_mode, 1, "Mode", "0", bold=True)
    g.text(x_act, 1, "Operation", "0", bold=True)
    g.text(x_right_col, 1, "Direction", "0", bold=True)
    g.hline(1, W - 2, 2, "─", "8")

    footer_rows = 7
    y_div = H - footer_rows
    bar_w = 19  # 10 discrete cells + 9 spaces
    card_right_pad = 5 if transparent else 3

    # Option 1: FETCH card
    sel_fetch = view.menu_idx == 0
    bg_f = ("s" if (sel_fetch and not transparent) else None)
    y_f = 4
    if sel_fetch:
        if transparent and y_f + 3 < y_div:
            g.box(2, y_f - 1, W - 4, 5, fg="2")
        elif bg_f:
            for ry in range(y_f, min(y_div, y_f + 3)):
                g.fill_row_bg(1, W - 2, ry, bg_f)

    g.text(x_cursor, y_f, "▸" if sel_fetch else " ", "2" if sel_fetch else "1", bg_f, bold=True)
    g.text(x_mode, y_f, "[1] FETCH", "2" if sel_fetch else "0", bg_f, bold=True)
    g.text(
        x_act,
        y_f,
        truncate_right(f"Pull / Fetch cloud → local  ({view.fetch.mode.label})", x_right_col - x_act - 2),
        "0",
        bg_f,
        bold=sel_fetch,
    )
    g.text(x_right_col, y_f, truncate_right("origin → local", W - x_right_col - card_right_pad), "2", bg_f)

    if y_f + 1 < y_div:
        desc_f = f"单选/多选拉取更新，或按 a 全量同步（pull / ff-only / fetch · j:{view.fetch.jobs}）"
        g.text(x_act, y_f + 1, truncate_right(desc_f, W - x_act - card_right_pad), "1", bg_f)

    if y_f + 2 < y_div:
        fetch_ratio = (
            fetch_stats["overall_progress"]
            if fetch_stats["batch_count"] > 0
            else (0.0 if scanning else (1.0 if total > 0 else 0.0))
        )
        fetch_col = "3" if scanning else ("2" if fetch_stats["failed"] == 0 else "5")
        g.draw_bar(x_act, y_f + 2, bar_w, fetch_ratio, fetch_col, bg_f)
        if scanning:
            meta_f = "scanning workspace..."
        elif fetch_stats["batch_count"] > 0:
            meta_f = f"{fetch_stats['ok']}/{fetch_stats['batch_count']} synced · +{fetch_stats['total_commits']} commits"
        else:
            meta_f = f"{total} repos ready · {dirty_repos} dirty"
        g.text(x_act + bar_w + 2, y_f + 2, truncate_right(meta_f, W - (x_act + bar_w + card_right_pad + 1)), "1", bg_f)

    # Option 2: PUSH card
    sel_push = view.menu_idx == 1
    bg_p = ("s" if (sel_push and not transparent) else None)
    y_p = 9 if transparent else 8
    if y_p < y_div:
        if sel_push:
            if transparent and y_p + 3 < y_div:
                g.box(2, y_p - 1, W - 4, 5, fg="6")
            elif bg_p:
                for ry in range(y_p, min(y_div, y_p + 3)):
                    g.fill_row_bg(1, W - 2, ry, bg_p)

        g.text(x_cursor, y_p, "▸" if sel_push else " ", "6" if sel_push else "1", bg_p, bold=True)
        g.text(x_mode, y_p, "[2] PUSH ", "6" if sel_push else "0", bg_p, bold=True)
        g.text(
            x_act,
            y_p,
            truncate_right(f"Select & Push local → {view.push.target_branch}", x_right_col - x_act - 2),
            "0",
            bg_p,
            bold=sel_push,
        )
        g.text(x_right_col, y_p, truncate_right(f"local → {view.push.target_branch}", W - x_right_col - card_right_pad), "6", bg_p)

    if y_p + 1 < y_div:
        desc_p = "单选/多选并 Enter 确认推送到 GitHub main（非阻塞 · commit + dry-run）"
        g.text(x_act, y_p + 1, truncate_right(desc_p, W - x_act - card_right_pad), "1", bg_p)

    if y_p + 2 < y_div:
        if scanning:
            p_ratio, p_col, meta_p = 0.0, "3", "checking gh/git auth & ahead commits..."
        elif not auth.ok:
            p_ratio, p_col, meta_p = 0.25, "5", "auth required (run gh auth login)"
        else:
            ready_cnt = max(ahead_repos, mine)
            p_ratio = (ready_cnt / total) if total > 0 else 0.0
            p_col = "9" if ahead_repos > 0 else ("6" if mine > 0 else "2")
            meta_p = f"{mine} mine · ↑{ahead_commits} ahead · {dirty_repos} dirty"
        g.draw_bar(x_act, y_p + 2, bar_w, p_ratio, p_col, bg_p)
        g.text(x_act + bar_w + 2, y_p + 2, truncate_right(meta_p, W - (x_act + bar_w + card_right_pad + 1)), "1", bg_p)

    # Optional compact live workspace highlights when screen has breathing room
    y_prev = 13 if transparent else 12
    if y_div - y_prev >= 3 and highlight_repos and not scanning:
        g.hline(1, W - 2, y_prev, "─", "8")
        g.text(2, y_prev, " highlights ", "7")
        max_items = y_div - (y_prev + 1)
        for i, repo in enumerate(highlight_repos[:max_items]):
            ry = y_prev + 1 + i
            fitted = truncate_left(repo.rel_path, max(18, W - 44))
            if "/" in fitted:
                sp = fitted.rfind("/") + 1
                cx = g.text(x_mode, ry, fitted[:sp], "7")
                g.text(cx, ry, fitted[sp:], "6" if repo.is_owned else "0")
            else:
                g.text(x_mode, ry, fitted, "6" if repo.is_owned else "0")

            tag_x = max(x_mode + 24, W - 36)
            tags: list[tuple[str, str]] = []
            if repo.is_owned:
                tags.append(("mine", "6"))
            if repo.ahead_count > 0:
                tags.append((f"↑{repo.ahead_count}", "9"))
            if repo.dirty_count > 0:
                tags.append((f"dirty:{repo.dirty_count}", "4"))
            if not tags:
                tags.append(("clean", "1"))
            tx = tag_x
            for lbl, col in tags:
                if tx + len(lbl) >= W - 2:
                    break
                tx = g.text(tx, ry, lbl, col) + 2

    # Footer (exact coverage-report cadence)
    g.hline(1, W - 2, y_div, "─", "8")
    y_tot = y_div + 1
    g.text(2, y_tot, "WORKSPACE", "0", bold=True)
    ws_path = truncate_left(view.root_path, max(16, W - 46))
    g.text(13, y_tot, ws_path, "1")
    tot_summary = f"{total} repos ({mine} mine)" if mine else f"{total} repos"
    sx_tot = W - 2 - display_width(tot_summary)
    if sx_tot > 15 + display_width(ws_path):
        g.text(sx_tot, y_tot, tot_summary, "0", bold=True)

    y_verdict = y_div + 3
    if scanning:
        g.text(2, y_verdict, "◌", "3", bold=True)
        g.text(4, y_verdict, truncate_right("scanning local git repositories & checking auth...", W - 6), "3")
    elif not auth.ok:
        g.text(2, y_verdict, "!", "4", bold=True)
        g.text(
            4,
            y_verdict,
            truncate_right("no gh/git login detected (FETCH works for public repos; PUSH needs auth)", W - 6),
            "4",
        )
    else:
        chosen = "FETCH (pull/fetch)" if sel_fetch else f"PUSH (select → {view.push.target_branch})"
        msg = f"auth: {auth.detail} · ready — press Enter to open {chosen}"
        g.text(2, y_verdict, "✓", "2", bold=True)
        g.text(4, y_verdict, truncate_right(msg, W - 6), "2")

    y_leg = y_div + 4
    cx = g.text(2, y_leg, "legend:", "1") + 1
    for lbl, ck in (("fetch", "2"), ("push", "6"), ("ahead", "9"), ("dirty", "4")):
        if cx + len(lbl) + 4 >= W - 2:
            break
        cx = g.text(cx, y_leg, "■", ck) + 1
        cx = g.text(cx, y_leg, lbl, "1") + 2
    right_note = view.status_toast or "choose mode: fetch or push"
    rx = W - 2 - display_width(right_note)
    if rx > cx + 1:
        g.text(rx, y_leg, right_note, "9" if view.status_toast else "3")

    y_keys = y_div + 5
    keys = "↑↓/jk/Tab switch · 1/f fetch · 2/p push · Enter open · r rescan · q quit"
    g.text(2, y_keys, truncate_right(keys, W - 4), "7")

    return g.to_ansi(no_color=no_color, transparent=transparent)


def _draw_search_bar(
    g: Grid,
    y: int,
    width: int,
    query: str,
    active: bool,
    matched_count: int,
    total_count: int,
    action_word: str,
) -> None:
    """Render prominent top Quick-Search bar (always visible in FETCH & PUSH)."""
    W = width
    if active:
        right_hint = f"{matched_count}/{total_count} · ↑↓ pick · Tab mark · Enter ok"
        rx = W - 2 - display_width(right_hint)
        cx = g.text(2, y, "[/]", "3", bold=True) + 1
        cx = g.text(cx, y, "Search:", "3", bold=True) + 1
        max_q = max(8, rx - cx - 3)
        q_disp = truncate_left(query, max_q)
        cx = g.text(cx, y, q_disp, "0", bold=True)
        g.text(cx, y, "▏", "3", bold=True)
        if rx > cx + 2:
            # Color count in yellow if matches exist, red if 0
            cnt_str = f"{matched_count}/{total_count}"
            cx_r = g.text(rx, y, cnt_str, "9" if matched_count > 0 else "5", bold=True)
            g.text(cx_r, y, right_hint[len(cnt_str) :], "7")
    elif query:
        right_hint = f"/ edit · Esc clear · Enter {action_word}"
        rx = W - 2 - display_width(right_hint)
        cx = g.text(2, y, "[/]", "9", bold=True) + 1
        cx = g.text(cx, y, "Filter:", "9", bold=True) + 1
        tag_cnt = f" ({matched_count}/{total_count})"
        max_q = max(6, rx - cx - display_width(tag_cnt) - 4)
        cx = g.text(cx, y, f'"{truncate_right(query, max_q)}"', "0", bold=True)
        g.text(cx, y, tag_cnt, "9" if matched_count > 0 else "5")
        if rx > cx + display_width(tag_cnt) + 2:
            g.text(rx, y, right_hint, "7")
    else:
        right_cnt = f"{matched_count} / {total_count} repos"
        rx = W - 2 - display_width(right_cnt)
        cx = g.text(2, y, "[/]", "3") + 1
        prompt = "Quick search: press / or Ctrl+F to find any repo (fuzzy)..."
        g.text(cx, y, truncate_right(prompt, max(10, rx - cx - 2)), "7")
        if rx > cx + 10:
            g.text(rx, y, right_cnt, "1")


def _draw_repo_path(
    g: Grid,
    x: int,
    y: int,
    rel_path: str,
    max_w: int,
    leaf_col: str,
    selected: bool,
    search_query: str,
    bg: str | None,
) -> None:
    """Draw repository path with dim dir prefix and bold yellow fuzzy-match highlights."""
    fitted = truncate_left(rel_path, max_w)
    slash_pos = fitted.rfind("/")

    hl_fitted: set[int] = set()
    if search_query.strip():
        _, _, raw_hl = fuzzy_match_repo(search_query, rel_path)
        if raw_hl:
            if fitted == rel_path:
                hl_fitted = raw_hl
            else:
                # truncate_left prepends '…' and keeps the suffix of rel_path
                suffix_len = len(fitted) - 1
                dropped = len(rel_path) - suffix_len
                hl_fitted = {1 + (idx - dropped) for idx in raw_hl if idx >= dropped}

    if not hl_fitted:
        if slash_pos != -1:
            cx = g.text(x, y, fitted[: slash_pos + 1], "7", bg)
            g.text(cx, y, fitted[slash_pos + 1 :], leaf_col, bg, bold=selected)
        else:
            g.text(x, y, fitted, leaf_col, bg, bold=selected)
        return

    cx = x
    limit = x + max_w
    for idx, ch in enumerate(fitted):
        cw = char_width(ch)
        if cw == 0:
            continue
        if cx + cw > limit:
            break
        if idx in hl_fitted:
            fg = "9"
            bd = True
        elif slash_pos != -1 and idx <= slash_pos:
            fg = "7"
            bd = False
        else:
            fg = leaf_col
            bd = selected
        cx = g.text(cx, y, ch, fg, bg, bold=bd, max_x=limit)


# ══════════════════════════════════════════════════════════════════════════════
# 2. FETCH / PULL SCREEN
# ══════════════════════════════════════════════════════════════════════════════

@dataclass
class _FetchCols:
    width: int
    x_cursor: int
    x_check: int
    x_repo: int
    w_repo: int
    x_branch: int
    w_branch: int
    x_delta: int
    x_time: int
    show_time: bool
    x_state: int
    x_bar: int
    w_bar: int
    x_mark: int


def _fetch_cols(width: int, interactive: bool) -> _FetchCols:
    w = max(72, width)
    x_cursor = 2
    x_check = 3
    x_repo = 7 if interactive else 2
    x_mark = w - 3
    show_time = w >= 80
    w_bar = 19  # 10 discrete cells separated by spaces (`█ ░ ...`)
    x_bar = x_mark - 1 - w_bar
    x_state = x_bar - 2 - 6
    if show_time:
        x_time = x_state - 2 - 5
        x_delta = x_time - 1 - 5
    else:
        x_time = x_state
        x_delta = x_state - 2 - 5
    w_branch = 12 if w >= 108 else (10 if w >= 94 else 8)
    x_branch = x_delta - 1 - w_branch
    w_repo = max(14, x_branch - x_repo - 1)
    return _FetchCols(w, x_cursor, x_check, x_repo, w_repo, x_branch, w_branch, x_delta, x_time, show_time, x_state, x_bar, w_bar, x_mark)


def _fetch_status_color(st: FetchStatus) -> str:
    return {
        FetchStatus.IDLE: "1",
        FetchStatus.SYNCED: "2",
        FetchStatus.UPDATED: "9",
        FetchStatus.WARN: "4",
        FetchStatus.FAILED: "5",
        FetchStatus.RUNNING: "3",
        FetchStatus.QUEUED: "3",
    }[st]


def _format_elapsed(seconds: float, active: bool = False) -> str:
    if seconds <= 0.0 and not active:
        return "   --"
    if seconds < 100.0:
        return f"{seconds:4.1f}s"
    return f"{int(seconds):4d}s"


def _draw_fetch_row(
    g: Grid,
    y: int,
    repo: FetchRepoState,
    cols: _FetchCols,
    selected: bool,
    marked: bool,
    interactive: bool,
    transparent: bool = True,
    search_query: str = "",
) -> None:
    bg = "s" if (selected and interactive and not transparent) else None
    if bg:
        g.fill_row_bg(1, cols.width - 2, y, bg)
    if interactive:
        g.text(cols.x_cursor, y, "▸" if selected else " ", "3" if selected else "1", bg, bold=selected)
        g.text(cols.x_check, y, "[✓]" if marked else "[ ]", "2" if marked else "7", bg, bold=marked)

    leaf_col = "3" if (selected and transparent) else "0"
    _draw_repo_path(g, cols.x_repo, y, repo.rel_path, cols.w_repo, leaf_col, selected, search_query, bg)

    dirty_s = "*" if repo.dirty_count > 0 else ""
    br_disp = truncate_right(repo.branch, max(1, cols.w_branch - len(dirty_s)))
    br_col = "4" if repo.is_detached else ("1" if repo.branch in ("main", "master") else "6")
    cx_b = g.text(cols.x_branch, y, br_disp, br_col, bg)
    if dirty_s:
        g.text(cx_b, y, "*", "4", bg)

    # Delta
    if repo.status == FetchStatus.IDLE:
        if not repo.remote_name:
            d_txt, d_col = "   --", "4"
        elif repo.behind_count > 0:
            d_txt, d_col = f"↓{repo.behind_count}".rjust(5), "9"
        else:
            d_txt, d_col = "    ·", "7"
    elif repo.status in (FetchStatus.QUEUED, FetchStatus.RUNNING):
        d_txt, d_col = "  ...", "3"
    elif repo.status == FetchStatus.FAILED:
        d_txt, d_col = "  err", "5"
    elif repo.status == FetchStatus.WARN:
        d_txt, d_col = (f"↓{repo.delta_commits}".rjust(5), "4") if (repo.delta_kind == "behind" and repo.delta_commits > 0) else ("   --", "4")
    elif repo.delta_kind == "pulled" and repo.delta_commits > 0:
        d_txt, d_col = f"+{repo.delta_commits}".rjust(5), "9"
    elif repo.delta_kind == "behind" and repo.delta_commits > 0:
        d_txt, d_col = f"↓{repo.delta_commits}".rjust(5), "9"
    else:
        d_txt, d_col = "   =0", "1"
    g.text(cols.x_delta, y, d_txt, d_col, bg)

    if cols.show_time:
        t_txt = _format_elapsed(repo.elapsed, active=(repo.status == FetchStatus.RUNNING))
        t_col = "3" if repo.status == FetchStatus.RUNNING else ("4" if repo.elapsed >= 5.0 else "1")
        g.text(cols.x_time, y, t_txt, t_col, bg)

    bar_ratio = repo.progress
    bar_col = _fetch_status_color(repo.status)

    if repo.status == FetchStatus.IDLE:
        if not repo.remote_name:
            st_txt, st_col, bar_ratio, bar_col = "  SKIP", "4", 0.0, "4"
        elif repo.behind_count > 0:
            st_txt, st_col = "BEHIND", "9"
            bar_ratio, bar_col = min(0.80, 0.35 + 0.08 * repo.behind_count), "9"
        else:
            st_txt, st_col, bar_ratio, bar_col = " READY", "1", 0.0, "8"
    elif repo.status == FetchStatus.QUEUED:
        st_txt, st_col, bar_ratio, bar_col = "  WAIT", "3", 0.08, "3"
    elif repo.status == FetchStatus.FAILED:
        st_txt, st_col = "  FAIL", "5"
    elif repo.status == FetchStatus.WARN:
        st_txt, st_col = ("  SKIP" if repo.delta_kind == "skip" else "  WARN"), "4"
    else:
        st_txt, st_col = f"{max(0.0, min(100.0, repo.progress * 100.0)):5.1f}%", _fetch_status_color(repo.status)

    g.text(cols.x_state, y, st_txt, st_col, bg)
    g.draw_bar(cols.x_bar, y, cols.w_bar, bar_ratio, bar_col, bg)

    if repo.status == FetchStatus.FAILED:
        g.text(cols.x_mark, y, "!", "5", bg, bold=True)
    elif repo.status == FetchStatus.WARN or (repo.status == FetchStatus.IDLE and not repo.remote_name):
        g.text(cols.x_mark, y, "~", "4", bg)
    elif repo.status == FetchStatus.UPDATED:
        g.text(cols.x_mark, y, "+", "9", bg)
    elif repo.status == FetchStatus.IDLE and repo.behind_count > 0:
        g.text(cols.x_mark, y, "↓", "9", bg)
    elif repo.status == FetchStatus.RUNNING:
        g.text(cols.x_mark, y, "◌", "3", bg)


def _draw_fetch_log_drawer(
    g: Grid,
    repo: FetchRepoState,
    fv: FetchViewState,
    width: int,
    height: int,
    transparent: bool = True,
) -> None:
    mx = 3 if width >= 88 else 1
    my = 2 if height >= 22 else 1
    bw = max(44, width - mx * 2)
    bh = max(12, height - my * 2)
    mbg = "" if transparent else "d"
    if transparent:
        g.fill(1, 1, width - 2, height - 2, " ", "", "")
    g.box(mx, my, bw, bh, fg="3", bg=mbg)
    title = f" log · {repo.rel_path} · {repo.branch} · {repo.status.value.upper()} "
    g.text(mx + 2, my, truncate_right(title, bw - 4), _fetch_status_color(repo.status), mbg, bold=True)

    x0 = mx + 2
    max_w = bw - 4
    y = my + 1
    for lbl, val in (
        ("remote", repo.remote_url or "(none — local repository)"),
        ("path  ", repo.abs_path),
        ("cmd   ", repo.command_str or "(not run yet)"),
        ("status", f"{repo.summary_note or repo.stage}  ·  dirty:{repo.dirty_count}  ·  elapsed:{repo.elapsed:.2f}s"),
    ):
        if y >= my + bh - 4:
            break
        cx = g.text(x0, y, f"{lbl}: ", "1", mbg)
        g.text(cx, y, truncate_right(val, max_w - 8), _fetch_status_color(repo.status) if lbl == "status" else "0", mbg)
        y += 1

    g.hline(mx + 1, mx + bw - 2, y, "─", "8", mbg)
    y += 1

    content: list[tuple[str, str]] = []
    if repo.commits_log:
        content.append((f"── new commits ({len(repo.commits_log)}) ──", "9"))
        for cl in repo.commits_log:
            content.append(("  " + cl, "0"))
        content.append(("", "1"))
    content.append(("── git output ──", "1"))
    for line in (repo.output_lines or ["(no output captured yet)"]):
        low = line.lower()
        c = "5" if low.startswith(("fatal:", "error:")) else ("4" if low.startswith(("hint:", "warning:")) else ("2" if low.startswith(("updating ", "fast-forward", "already up")) else "0"))
        content.append((line, c))

    y_fdiv = my + bh - 3
    body_h = max(1, y_fdiv - y)
    scroll = max(0, min(fv.log_scroll, max(0, len(content) - body_h)))
    fv.log_scroll = scroll
    for i in range(body_h):
        if scroll + i >= len(content):
            break
        txt, col = content[scroll + i]
        g.text(x0, y + i, truncate_right(txt, max_w), col, mbg)

    g.hline(mx + 1, mx + bw - 2, y_fdiv, "─", "8", mbg)
    g.text(x0, my + bh - 2, truncate_right("↑↓/jk scroll · Enter/r resync repo · f fetch repo · Esc/l close", max_w), "7", mbg)


def render_fetch_frame(
    repos: Sequence[FetchRepoState],
    stats: dict,
    view: UnifiedViewState,
    width: int,
    height: int,
    no_color: bool = False,
    transparent: bool = True,
) -> str:
    W = max(70, width)
    H = max(15, height)
    fv = view.fetch
    g = Grid(W, H)
    cols = _fetch_cols(W, interactive=True)

    g.box(0, 0, W, H, fg="7")
    title = f" fetch · {truncate_right(view.root_name, max(12, W - 34))} "
    g.text(2, 0, title, "2")
    badge = f" {fv.mode.label} · jobs:{fv.jobs} · {stats['total']} repos "
    bx = W - 2 - display_width(badge)
    if bx > 2 + display_width(title) + 1:
        cx = g.text(bx, 0, " ", "1")
        cx = g.text(cx, 0, fv.mode.label, "6")
        g.text(cx, 0, f" · jobs:{fv.jobs} · {stats['total']} repos ", "1")

    n = len(repos)
    _draw_search_bar(g, 1, W, fv.search_query, fv.search_active, n, stats["total"], "fetch")
    g.hline(1, W - 2, 2, "─", "8")

    y_hdr = 3
    sk = fv.sort_key
    g.text(cols.x_repo, y_hdr, "Repository ▲" if sk == FetchSortKey.NAME else "Repository", "3" if sk == FetchSortKey.NAME else "0", bold=True)
    g.text(cols.x_branch, y_hdr, "Branch", "0", bold=True)
    g.text(cols.x_delta, y_hdr, "  Δ ▼" if sk == FetchSortKey.DELTA else "    Δ", "3" if sk == FetchSortKey.DELTA else "0", bold=True)
    if cols.show_time:
        g.text(cols.x_time, y_hdr, "Time▼" if sk == FetchSortKey.TIME else " Time", "3" if sk == FetchSortKey.TIME else "0", bold=True)
    g.text(cols.x_state, y_hdr, "Sync ▲" if sk == FetchSortKey.STATUS else "  Sync", "3" if sk == FetchSortKey.STATUS else "0", bold=True)
    bar_hdr = f"Progress [{fv.filter_mode.value}]" if fv.filter_mode != FetchFilterMode.ALL else "Progress"
    g.text(cols.x_bar, y_hdr, truncate_right(bar_hdr, cols.w_bar + 2), "0", bold=True)
    g.hline(1, W - 2, 4, "─", "8")

    footer_rows = 7
    y_div = H - footer_rows
    y_body = 5
    vp = max(1, y_div - y_body)
    if n == 0:
        fv.selected_idx = 0
        fv.scroll_offset = 0
        msg = "no repositories match search/filter — press Esc to clear" if stats["total"] > 0 else ("scanning..." if stats["is_scanning"] else "no git repositories found")
        g.text(cols.x_repo, y_body, truncate_right(msg, W - 6), "1")
    else:
        fv.selected_idx = max(0, min(fv.selected_idx, n - 1))
        if fv.selected_idx < fv.scroll_offset:
            fv.scroll_offset = fv.selected_idx
        elif fv.selected_idx >= fv.scroll_offset + vp:
            fv.scroll_offset = fv.selected_idx - vp + 1
        fv.scroll_offset = max(0, min(fv.scroll_offset, max(0, n - vp)))
        for row_i in range(vp):
            idx = fv.scroll_offset + row_i
            if idx >= n:
                break
            r = repos[idx]
            _draw_fetch_row(
                g,
                y_body + row_i,
                r,
                cols,
                selected=(idx == fv.selected_idx),
                marked=(r.index in fv.marked_indices),
                interactive=True,
                transparent=transparent,
                search_query=fv.search_query,
            )

    g.hline(1, W - 2, y_div, "─", "8")
    if n > vp:
        stag = f" {fv.scroll_offset + 1}-{min(n, fv.scroll_offset + vp)} / {n} "
        g.text(W - 2 - display_width(stag), y_div, stag, "1")

    y_tot = y_div + 1
    g.text(cols.x_repo, y_tot, "TOTAL", "0", bold=True)
    if cols.w_repo >= 16:
        mid_lbl = (
            f"{stats['done']}/{stats['batch_count']} ran"
            if stats["batch_count"] > 0
            else f"{stats['total']} repos"
        )
        g.text(cols.x_repo + 7, y_tot, truncate_right(mid_lbl, cols.w_repo - 7), "1")
    br_tot = f"{stats['selected']} marked" if stats["selected"] > 0 else f"{stats['ok']} ok"
    g.text(cols.x_branch, y_tot, truncate_right(br_tot, cols.w_branch), "2" if (stats["selected"] > 0 or stats["failed"] == 0) else "0")
    tot_d = f"+{stats['total_commits']}" if stats["total_commits"] > 0 else "=0"
    g.text(cols.x_delta, y_tot, tot_d.rjust(5), "9" if stats["total_commits"] > 0 else "1")
    if cols.show_time:
        g.text(cols.x_time, y_tot, _format_elapsed(stats["elapsed"], active=stats["is_running"]), "0")

    if stats["batch_count"] > 0:
        tot_col = "3" if (stats["is_running"] or stats["is_scanning"]) else ("5" if stats["failed"] > 0 else ("9" if stats["warn"] > 0 else "2"))
        g.text(cols.x_state, y_tot, f"{stats['overall_progress'] * 100.0:5.1f}%", tot_col, bold=True)
        g.draw_bar(cols.x_bar, y_tot, cols.w_bar, stats["overall_progress"], tot_col)
    else:
        g.text(cols.x_state, y_tot, " READY", "2", bold=True)
        g.draw_bar(cols.x_bar, y_tot, cols.w_bar, 0.0, "8")

    y_v = y_div + 3
    if stats["is_scanning"]:
        g.text(2, y_v, "◌", "3", bold=True)
        g.text(4, y_v, truncate_right(f"scanning {view.root_path}...", W - 6), "3")
    elif stats["is_running"]:
        msg = (
            f"syncing {stats['done']}/{stats['batch_count']} ({stats['running']} active) "
            f"· {stats['updated']} updated · {stats['failed']} failed · Enter to queue more"
        )
        g.text(2, y_v, "◌", "3", bold=True)
        g.text(4, y_v, truncate_right(msg, W - 6), "3")
    elif stats["batch_count"] == 0:
        msg = f"ready · {stats['total']} repos ({stats['dirty']} dirty) — Enter fetch selected · Space mark · a fetch all"
        g.text(2, y_v, "○", "2")
        g.text(4, y_v, truncate_right(msg, W - 6), "1")
    elif stats["failed"] == 0:
        scope = "all" if stats["batch_count"] == stats["total"] else f"{stats['batch_count']} selected"
        msg = f"synced {scope}: {stats['ok']}/{stats['batch_count']} ok, {stats['updated']} updated (+{stats['total_commits']}) in {stats['elapsed']:.1f}s"
        g.text(2, y_v, "✓", "2", bold=True)
        g.text(4, y_v, truncate_right(msg, W - 6), "2")
    else:
        msg = f"finished with {stats['failed']} failure(s), {stats['ok']}/{stats['batch_count']} ok ({stats['health_ratio'] * 100.0:.1f}%) · l log · R retry"
        g.text(2, y_v, "✗", "5", bold=True)
        g.text(4, y_v, truncate_right(msg, W - 6), "5")

    y_leg = y_div + 4
    cx = g.text(2, y_leg, "legend:", "1") + 1
    for lbl, ck in (("synced", "2"), ("updated", "9"), ("warn", "4"), ("failed", "5")):
        if cx + len(lbl) + 4 >= W - 2:
            break
        cx = g.text(cx, y_leg, "■", ck) + 1
        cx = g.text(cx, y_leg, lbl, "1") + 2
    rnote = view.status_toast or fv.sort_key.description
    rx = W - 2 - display_width(rnote)
    if rx > cx + 1:
        g.text(rx, y_leg, rnote, "9" if view.status_toast else "3")

    y_k = y_div + 5
    if fv.search_active:
        g.text(2, y_k, truncate_right("type to fuzzy-search · ↑↓ pick · Tab mark · Ctrl+U clear · Enter apply · Esc exit", W - 4), "3")
    else:
        g.text(2, y_k, truncate_right("↑↓/jk · / search · Space mark · Enter fetch · a all · l log · m mode · s sort · b menu · q", W - 4), "7")

    if fv.log_open and n > 0:
        _draw_fetch_log_drawer(g, repos[fv.selected_idx], fv, W, H, transparent=transparent)

    return g.to_ansi(no_color=no_color, transparent=transparent)


def render_fetch_static(
    repos: Sequence[FetchRepoState],
    stats: dict,
    view: UnifiedViewState,
    width: int = 94,
    no_color: bool = False,
) -> str:
    W = max(72, width)
    body = max(1, len(repos))
    H = 3 + body + 6
    fv = view.fetch
    g = Grid(W, H)
    cols = _fetch_cols(W, interactive=False)
    g.box(0, 0, W, H, fg="7")
    g.text(2, 0, f" fetch · {truncate_right(view.root_name, max(12, W - 34))} ", "2")
    badge = f" {fv.mode.label} · jobs:{fv.jobs} · {stats['total']} repos "
    g.text(W - 2 - display_width(badge), 0, badge, "1")
    g.text(cols.x_repo, 1, "Repository", "0", bold=True)
    g.text(cols.x_branch, 1, "Branch", "0", bold=True)
    g.text(cols.x_delta, 1, "    Δ", "0", bold=True)
    if cols.show_time:
        g.text(cols.x_time, 1, " Time", "0", bold=True)
    g.text(cols.x_state, 1, "Sync ▲", "3", bold=True)
    g.text(cols.x_bar, 1, "Progress", "0", bold=True)
    g.hline(1, W - 2, 2, "─", "8")

    if not repos:
        g.text(cols.x_repo, 3, "no git repositories found", "1")
    else:
        for i, r in enumerate(repos):
            _draw_fetch_row(g, 3 + i, r, cols, selected=False, marked=False, interactive=False)

    y_div = 3 + body
    g.hline(1, W - 2, y_div, "─", "8")
    y_tot = y_div + 1
    g.text(cols.x_repo, y_tot, "TOTAL", "0", bold=True)
    g.text(cols.x_branch, y_tot, truncate_right(f"{stats['ok']} ok", cols.w_branch), "2" if stats["failed"] == 0 else "0")
    tot_d = f"+{stats['total_commits']}" if stats["total_commits"] > 0 else "=0"
    g.text(cols.x_delta, y_tot, tot_d.rjust(5), "9" if stats["total_commits"] > 0 else "1")
    if cols.show_time:
        g.text(cols.x_time, y_tot, _format_elapsed(stats["elapsed"]), "0")
    if stats["batch_count"] > 0:
        tot_col = "5" if stats["failed"] > 0 else ("9" if stats["warn"] > 0 else "2")
        g.text(cols.x_state, y_tot, f"{stats['overall_progress'] * 100.0:5.1f}%", tot_col, bold=True)
        g.draw_bar(cols.x_bar, y_tot, cols.w_bar, stats["overall_progress"], tot_col)
    else:
        g.text(cols.x_state, y_tot, " READY", "2", bold=True)
        g.draw_bar(cols.x_bar, y_tot, cols.w_bar, 0.0, "8")

    y_v = y_div + 3
    if stats["batch_count"] == 0:
        g.text(2, y_v, "○", "1")
        g.text(4, y_v, truncate_right(f"ready · {stats['total']} repositories ({stats['dirty']} dirty)", W - 6), "1")
    elif stats["failed"] == 0:
        g.text(2, y_v, "✓", "2", bold=True)
        g.text(4, y_v, truncate_right(f"synced {stats['ok']}/{stats['batch_count']} ok (+{stats['total_commits']}) in {stats['elapsed']:.1f}s", W - 6), "2")
    else:
        g.text(2, y_v, "✗", "5", bold=True)
        g.text(4, y_v, truncate_right(f"sync finished with {stats['failed']} failure(s), {stats['ok']}/{stats['batch_count']} ok", W - 6), "5")

    y_leg = y_div + 4
    cx = g.text(2, y_leg, "legend:", "1") + 1
    for lbl, ck in (("synced", "2"), ("updated", "9"), ("warn", "4"), ("failed", "5")):
        cx = g.text(cx, y_leg, "■", ck) + 1
        cx = g.text(cx, y_leg, lbl, "1") + 2
    g.text(W - 2 - display_width(fv.sort_key.description), y_leg, fv.sort_key.description, "3")
    return g.to_ansi(no_color=no_color)


# ══════════════════════════════════════════════════════════════════════════════
# 3. PUSH SCREEN
# ══════════════════════════════════════════════════════════════════════════════

@dataclass
class _PushCols:
    width: int
    x_cursor: int
    x_check: int
    x_repo: int
    w_repo: int
    x_branch: int
    w_branch: int
    x_ahead: int
    x_dirty: int
    show_dirty: bool
    x_state: int
    x_bar: int
    w_bar: int
    x_edge: int


def _push_cols(width: int, interactive: bool) -> _PushCols:
    w = max(72, width)
    x_cursor = 2
    x_check = 3
    x_repo = 7 if interactive else 2
    x_edge = w - 3
    show_dirty = w >= 80
    w_bar = 19  # 10 discrete cells separated by spaces (`█ ░ ...`)
    x_bar = x_edge - 1 - w_bar
    x_state = x_bar - 2 - 6
    if show_dirty:
        x_dirty = x_state - 2 - 5
        x_ahead = x_dirty - 1 - 5
    else:
        x_dirty = x_state
        x_ahead = x_state - 2 - 5
    w_branch = 12 if w >= 108 else (10 if w >= 94 else 8)
    x_branch = x_ahead - 1 - w_branch
    w_repo = max(14, x_branch - x_repo - 1)
    return _PushCols(w, x_cursor, x_check, x_repo, w_repo, x_branch, w_branch, x_ahead, x_dirty, show_dirty, x_state, x_bar, w_bar, x_edge)


def _push_visual_state(repo: PushRepoState) -> tuple[str, str, float, str, str]:
    if repo.status == PushStatus.RUNNING:
        pct = max(0.0, min(100.0, repo.progress * 100.0))
        return f"{pct:5.1f}%", "3", repo.progress, "◌", "3"
    if repo.status == PushStatus.QUEUED:
        return "  WAIT", "3", 0.08, " ", "1"
    if repo.status == PushStatus.PUSHED:
        return "100.0%", "2", 1.0, "+", "2"
    if repo.status == PushStatus.UP2DATE:
        return "100.0%", "2", 1.0, "✓", "2"
    if repo.status == PushStatus.DRYRUN:
        return "DRYRUN", "3", 1.0, "✓", "3"
    if repo.status == PushStatus.FAILED:
        return "  FAIL", "5", max(0.35, repo.progress), "!", "5"
    if repo.status == PushStatus.WARN:
        return "  SKIP", "4", 0.25, "~", "4"
    if not repo.remote_name:
        return "  SKIP", "4", 0.0, "~", "4"
    if repo.ahead_count > 0:
        return " AHEAD", "9", min(0.85, 0.40 + 0.08 * repo.ahead_count), "+", "9"
    if repo.dirty_count > 0:
        return " DIRTY", "4", min(0.65, 0.22 + 0.03 * repo.dirty_count), "~", "4"
    if repo.is_owned:
        return " READY", "6", 0.0, "·", "6"
    return " CLEAN", "1", 0.0, " ", "1"


def _draw_push_row(
    g: Grid,
    y: int,
    repo: PushRepoState,
    cols: _PushCols,
    selected: bool,
    marked: bool,
    interactive: bool,
    transparent: bool = True,
    search_query: str = "",
) -> None:
    bg = "s" if (selected and interactive and not transparent) else None
    if bg:
        g.fill_row_bg(1, cols.width - 2, y, bg)
    if interactive:
        g.text(cols.x_cursor, y, "▸" if selected else " ", "3" if selected else "1", bg, bold=selected)
        g.text(cols.x_check, y, "[✓]" if marked else "[ ]", "2" if marked else "7", bg, bold=marked)

    leaf_col = "3" if (selected and transparent) else ("6" if (repo.is_owned and not selected) else "0")
    _draw_repo_path(g, cols.x_repo, y, repo.rel_path, cols.w_repo, leaf_col, selected, search_query, bg)

    dirty_s = "*" if repo.dirty_count > 0 else ""
    br_disp = truncate_right(repo.branch, max(1, cols.w_branch - len(dirty_s)))
    br_col = "4" if repo.is_detached else ("1" if repo.branch == "main" else "6")
    cx_b = g.text(cols.x_branch, y, br_disp, br_col, bg)
    if dirty_s:
        g.text(cx_b, y, "*", "4", bg)

    if repo.status == PushStatus.RUNNING:
        ah_t, ah_c = "  ...", "3"
    elif repo.status == PushStatus.FAILED:
        ah_t, ah_c = "  err", "5"
    elif repo.status == PushStatus.PUSHED:
        ah_t, ah_c = f"↑{repo.pushed_commits}".rjust(5), "2"
    elif repo.status == PushStatus.UP2DATE:
        ah_t, ah_c = "   =0", "2"
    elif repo.status == PushStatus.DRYRUN:
        ah_t, ah_c = (f"↑{repo.pushed_commits}".rjust(5), "3") if repo.pushed_commits else ("   =0", "3")
    elif not repo.remote_name:
        ah_t, ah_c = "   --", "4"
    elif repo.ahead_count > 0:
        ah_t, ah_c = f"↑{repo.ahead_count}".rjust(5), "9"
    else:
        ah_t, ah_c = "   =0", "1"
    g.text(cols.x_ahead, y, ah_t, ah_c, bg)

    if cols.show_dirty:
        g.text(cols.x_dirty, y, str(repo.dirty_count).rjust(5), "4" if repo.dirty_count > 0 else "7", bg)

    st_lbl, st_col, ratio, edge_ch, edge_col = _push_visual_state(repo)
    g.text(cols.x_state, y, st_lbl, st_col, bg)
    g.draw_bar(cols.x_bar, y, cols.w_bar, ratio, st_col, bg)
    if edge_ch.strip():
        g.text(cols.x_edge, y, edge_ch, edge_col, bg, bold=(edge_ch == "!"))


def _draw_push_confirm_modal(
    g: Grid,
    pv: PushViewState,
    auth: AuthStatus,
    width: int,
    height: int,
    transparent: bool = True,
) -> None:
    targets = pv.confirm_targets
    if not targets:
        return
    mx = 4 if width >= 92 else 2
    my = 2 if height >= 22 else 1
    bw = max(56, width - mx * 2)
    bh = max(14, height - my * 2)

    has_dirty = any(r.dirty_count > 0 for r in targets)
    has_no_remote = all(not r.remote_name for r in targets)
    has_non_owned = bool(auth.method == "gh" and auth.username and any(r.is_github and r.github_owner and not r.is_owned for r in targets))
    has_non_main = any(r.branch != pv.target_branch for r in targets)

    bcol = "5" if (not auth.ok or has_no_remote) else ("4" if (has_non_owned or has_non_main) else "3")
    mbg = "" if transparent else "d"
    if transparent:
        g.fill(1, 1, width - 2, height - 2, " ", "", "")
    g.box(mx, my, bw, bh, fg=bcol, bg=mbg)
    label = targets[0].rel_path if len(targets) == 1 else f"{len(targets)} selected repositories"
    g.text(mx + 2, my, truncate_right(f" confirm push → {pv.target_branch} · {label} ", bw - 4), bcol, mbg, bold=True)

    x0 = mx + 2
    max_w = bw - 4
    y = my + 1
    y_fdiv = my + bh - 3

    cx = g.text(x0, y, "auth  : ", "1", mbg)
    g.text(cx, y, truncate_right(f"{auth.detail} {'✓' if auth.ok else '✗'}", max_w - 8), "2" if auth.ok else "5", mbg, bold=True)
    y += 1

    if len(targets) == 1:
        r = targets[0]
        refspec = pv.target_branch if r.branch == pv.target_branch else f"HEAD:refs/heads/{pv.target_branch}"
        for lbl, val, col in (
            ("repo  ", r.rel_path, "0"),
            ("remote", r.remote_url or "(none — local repository)", "6" if r.is_owned else ("5" if not r.remote_name else "0")),
            ("branch", f"{r.branch} → {r.remote_name or 'origin'}/{pv.target_branch}  (ahead:↑{r.ahead_count}, dirty:{r.dirty_count})", "9" if r.ahead_count > 0 else "0"),
            ("cmd   ", f"git push {r.remote_name or 'origin'} {refspec}", "3"),
        ):
            if y >= y_fdiv - 1:
                break
            cx = g.text(x0, y, f"{lbl}: ", "1", mbg)
            g.text(cx, y, truncate_right(val, max_w - 8), col, mbg)
            y += 1
    else:
        cx = g.text(x0, y, "batch : ", "1", mbg)
        g.text(cx, y, f"{len(targets)} repositories → <remote>/{pv.target_branch}", "3", mbg)
        y += 1

    g.hline(mx + 1, mx + bw - 2, y, "─", "8", mbg)
    y += 1

    if not auth.ok and y < y_fdiv:
        g.text(x0, y, truncate_right(f"✗ {auth.error}", max_w), "5", mbg, bold=True)
        y += 1
    if has_no_remote and y < y_fdiv:
        g.text(x0, y, "✗ Selected repository has no remote configured.", "5", mbg, bold=True)
        y += 1
    if has_non_owned and y < y_fdiv:
        owners = sorted({r.github_owner for r in targets if r.github_owner and not r.is_owned})
        g.text(x0, y, truncate_right(f"⚠ remote owner ({', '.join(owners)}) differs from gh user '{auth.username}'", max_w), "4", mbg)
        y += 1
    if has_non_main and y < y_fdiv:
        g.text(x0, y, truncate_right(f"⚠ non-{pv.target_branch} branch — will push HEAD:refs/heads/{pv.target_branch}", max_w), "4", mbg)
        y += 1
    if has_dirty and y < y_fdiv:
        g.text(x0, y, truncate_right("⚠ dirty files exist — [c] commit & push, or [Enter] push commits as-is", max_w), "4", mbg)
        y += 1

    if pv.commit_prompt_active and y + 1 < y_fdiv:
        cx = g.text(x0, y, "commit msg: ", "9", mbg, bold=True)
        msg_vis = truncate_left(pv.commit_message, max_w - 14)
        cx2 = g.text(cx, y, msg_vis, "0", mbg)
        g.text(min(mx + bw - 3, cx2), y, "▏", "3", mbg)
        y += 1

    if len(targets) == 1 and y < y_fdiv:
        r = targets[0]
        if r.unpushed_commits:
            g.text(x0, y, f"── unpushed commits ({len(r.unpushed_commits)}) ──", "9", mbg)
            y += 1
            for cl in r.unpushed_commits:
                if y >= y_fdiv:
                    break
                g.text(x0, y, truncate_right("  " + cl, max_w), "0", mbg)
                y += 1
        elif r.dirty_count > 0 and r.status_lines:
            g.text(x0, y, f"── uncommitted files ({r.dirty_count}) ──", "4", mbg)
            y += 1
            for sl in r.status_lines:
                if y >= y_fdiv:
                    break
                g.text(x0, y, truncate_right("  " + sl, max_w), "1", mbg)
                y += 1
        elif r.remote_name and auth.ok:
            g.text(x0, y, "  0 commits ahead of origin/main (push will verify up-to-date).", "1", mbg)
    elif len(targets) > 1 and y < y_fdiv:
        g.text(x0, y, "── targets ──", "1", mbg)
        y += 1
        for r in targets:
            if y >= y_fdiv:
                break
            g.text(x0, y, truncate_right(f"  • {r.rel_path} ({r.branch} → {r.target_ref_label}, ↑{r.ahead_count}, dirty:{r.dirty_count})", max_w), "0" if r.remote_name else "4", mbg)
            y += 1

    g.hline(mx + 1, mx + bw - 2, y_fdiv, "─", "8", mbg)
    if pv.commit_prompt_active:
        foot = "Type commit msg · [Enter] add+commit+push · [Esc] cancel commit"
    elif not auth.ok or has_no_remote:
        foot = "[Esc] back"
    elif has_dirty:
        foot = "[Enter] push commits · [c] commit & push · [d] dry-run · [Esc] cancel"
    else:
        foot = f"[Enter] confirm push → {pv.target_branch} · [d] dry-run · [Esc] cancel"
    g.text(x0, my + bh - 2, truncate_right(foot, max_w), "2" if (auth.ok and not has_no_remote) else "5", mbg, bold=True)


def _draw_push_log_drawer(
    g: Grid,
    repo: PushRepoState,
    pv: PushViewState,
    width: int,
    height: int,
    transparent: bool = True,
) -> None:
    mx = 3 if width >= 88 else 1
    my = 2 if height >= 22 else 1
    bw = max(44, width - mx * 2)
    bh = max(12, height - my * 2)
    _, st_col, _, _, _ = _push_visual_state(repo)
    mbg = "" if transparent else "d"
    if transparent:
        g.fill(1, 1, width - 2, height - 2, " ", "", "")
    g.box(mx, my, bw, bh, fg="3", bg=mbg)
    g.text(mx + 2, my, truncate_right(f" inspect · {repo.rel_path} · {repo.branch} → {repo.target_ref_label} ", bw - 4), st_col, mbg, bold=True)

    x0 = mx + 2
    max_w = bw - 4
    y = my + 1
    for lbl, val in (
        ("remote", repo.remote_url or "(none)"),
        ("path  ", repo.abs_path),
        ("cmd   ", repo.command_str or f"git push {repo.remote_name or 'origin'} {repo.push_refspec}"),
        ("state ", f"{repo.summary_note or repo.stage} · ahead:↑{repo.ahead_count} · behind:↓{repo.behind_count} · dirty:{repo.dirty_count}"),
    ):
        if y >= my + bh - 4:
            break
        cx = g.text(x0, y, f"{lbl}: ", "1", mbg)
        g.text(cx, y, truncate_right(val, max_w - 8), st_col if lbl == "state " else "0", mbg)
        y += 1

    g.hline(mx + 1, mx + bw - 2, y, "─", "8", mbg)
    y += 1

    content: list[tuple[str, str]] = []
    if repo.unpushed_commits:
        content.append((f"── unpushed commits ({len(repo.unpushed_commits)}) ──", "9"))
        for cl in repo.unpushed_commits:
            content.append(("  " + cl, "0"))
        content.append(("", "1"))
    if repo.status_lines:
        content.append((f"── working tree changes ({repo.dirty_count}) ──", "4"))
        for sl in repo.status_lines:
            content.append(("  " + sl, "4"))
        content.append(("", "1"))
    content.append(("── push output ──", "1"))
    for line in (repo.output_lines or ["(not pushed yet — press Enter to open push confirm)"]):
        low = line.lower()
        c = "5" if low.startswith(("fatal:", "error:", "remote: error:", "!")) else ("2" if ("everything up-to-date" in low or line.startswith("To ")) else "0")
        content.append((line, c))

    y_fdiv = my + bh - 3
    body_h = max(1, y_fdiv - y)
    scroll = max(0, min(pv.log_scroll, max(0, len(content) - body_h)))
    pv.log_scroll = scroll
    for i in range(body_h):
        if scroll + i >= len(content):
            break
        txt, col = content[scroll + i]
        g.text(x0, y + i, truncate_right(txt, max_w), col, mbg)

    g.hline(mx + 1, mx + bw - 2, y_fdiv, "─", "8", mbg)
    g.text(x0, my + bh - 2, truncate_right("↑↓/jk scroll · Enter push this repo · Esc/l close", max_w), "7", mbg)


def render_push_frame(
    repos: Sequence[PushRepoState],
    stats: dict,
    view: UnifiedViewState,
    width: int,
    height: int,
    no_color: bool = False,
    transparent: bool = True,
) -> str:
    W = max(72, width)
    H = max(15, height)
    pv = view.push
    auth: AuthStatus = stats["auth"]
    g = Grid(W, H)
    cols = _push_cols(W, interactive=True)

    g.box(0, 0, W, H, fg="7")
    title = f" push · {truncate_right(view.root_name, max(12, W - 38))} "
    g.text(2, 0, title, "6")
    auth_s = f"{auth.detail} ✓" if auth.ok else "auth missing ✗"
    badge = f" → {pv.target_branch} · {auth_s} "
    bx = W - 2 - display_width(badge)
    if bx > 2 + display_width(title) + 1:
        cx = g.text(bx, 0, f" → {pv.target_branch}", "6")
        cx = g.text(cx, 0, " · ", "7")
        g.text(cx, 0, auth_s + " ", "2" if auth.ok else "5")

    n = len(repos)
    _draw_search_bar(g, 1, W, pv.search_query, pv.search_active, n, stats["total"], "push")
    g.hline(1, W - 2, 2, "─", "8")

    y_hdr = 3
    sk = pv.sort_key
    g.text(cols.x_repo, y_hdr, "Repository ▲" if sk == PushSortKey.NAME else "Repository", "3" if sk == PushSortKey.NAME else "0", bold=True)
    g.text(cols.x_branch, y_hdr, "Branch", "0", bold=True)
    g.text(cols.x_ahead, y_hdr, "  ↑ ▼" if sk == PushSortKey.AHEAD else "    ↑", "3" if sk == PushSortKey.AHEAD else "0", bold=True)
    if cols.show_dirty:
        g.text(cols.x_dirty, y_hdr, "Dirt▼" if sk == PushSortKey.DIRTY else "Dirty", "3" if sk == PushSortKey.DIRTY else "0", bold=True)
    g.text(cols.x_state, y_hdr, "Push ▲" if sk == PushSortKey.READY else "  Push", "3" if sk == PushSortKey.READY else "0", bold=True)
    bar_hdr = f"Progress [{pv.filter_mode.value}]" if pv.filter_mode != PushFilterMode.ALL else "Progress"
    g.text(cols.x_bar, y_hdr, truncate_right(bar_hdr, cols.w_bar + 2), "0", bold=True)
    g.hline(1, W - 2, 4, "─", "8")

    footer_rows = 7
    y_div = H - footer_rows
    y_body = 5
    vp = max(1, y_div - y_body)
    if n == 0:
        pv.selected_idx = 0
        pv.scroll_offset = 0
        msg = "no repositories match search/filter — press Esc to clear" if stats["total"] > 0 else ("scanning..." if stats["is_scanning"] else "no git repositories found")
        g.text(cols.x_repo, y_body, truncate_right(msg, W - 8), "1")
    else:
        pv.selected_idx = max(0, min(pv.selected_idx, n - 1))
        if pv.selected_idx < pv.scroll_offset:
            pv.scroll_offset = pv.selected_idx
        elif pv.selected_idx >= pv.scroll_offset + vp:
            pv.scroll_offset = pv.selected_idx - vp + 1
        pv.scroll_offset = max(0, min(pv.scroll_offset, max(0, n - vp)))
        for row_i in range(vp):
            idx = pv.scroll_offset + row_i
            if idx >= n:
                break
            r = repos[idx]
            _draw_push_row(
                g,
                y_body + row_i,
                r,
                cols,
                selected=(idx == pv.selected_idx),
                marked=(r.index in pv.marked_indices),
                interactive=True,
                transparent=transparent,
                search_query=pv.search_query,
            )

    g.hline(1, W - 2, y_div, "─", "8")
    if n > vp:
        stag = f" {pv.scroll_offset + 1}-{min(n, pv.scroll_offset + vp)} / {n} "
        g.text(W - 2 - display_width(stag), y_div, stag, "1")

    y_tot = y_div + 1
    g.text(cols.x_repo, y_tot, "TOTAL", "0", bold=True)
    if cols.w_repo >= 16:
        mine_info = f"{stats['total']} repos ({stats['mine']} mine)" if stats["mine"] else f"{stats['total']} repos"
        g.text(cols.x_repo + 7, y_tot, truncate_right(mine_info, cols.w_repo - 7), "1")
    sel_lbl = f"{stats['selected']} marked" if stats["selected"] > 0 else f"{stats['ahead_repos']} ahead"
    g.text(cols.x_branch, y_tot, truncate_right(sel_lbl, cols.w_branch), "2" if stats["selected"] > 0 else ("9" if stats["ahead_repos"] > 0 else "1"))
    tot_up = f"↑{stats['ahead_commits']}" if stats["ahead_commits"] > 0 else (f"+{stats['pushed_commits']}" if stats["pushed_commits"] > 0 else "=0")
    g.text(cols.x_ahead, y_tot, tot_up.rjust(5), "9" if stats["ahead_commits"] > 0 else ("2" if stats["pushed_commits"] > 0 else "1"))
    if cols.show_dirty:
        g.text(cols.x_dirty, y_tot, str(stats["dirty_repos"]).rjust(5), "4" if stats["dirty_repos"] > 0 else "1")

    if stats["batch_count"] > 0:
        tcol = "3" if stats["is_running"] else ("5" if stats["failed"] > 0 else "2")
        g.text(cols.x_state, y_tot, f"{stats['batch_progress'] * 100.0:5.1f}%", tcol, bold=True)
        g.draw_bar(cols.x_bar, y_tot, cols.w_bar, stats["batch_progress"], tcol)
    else:
        g.text(cols.x_state, y_tot, " READY" if auth.ok else "NOAUTH", "2" if auth.ok else "5", bold=True)
        g.draw_bar(cols.x_bar, y_tot, cols.w_bar, stats["batch_progress"], "9" if stats["ahead_repos"] > 0 else "8")

    y_v = y_div + 3
    if stats["is_scanning"]:
        g.text(2, y_v, "◌", "3", bold=True)
        g.text(4, y_v, truncate_right(f"detecting auth & scanning {view.root_path}...", W - 6), "3")
    elif not auth.ok:
        g.text(2, y_v, "✗", "5", bold=True)
        g.text(4, y_v, truncate_right(auth.error or "not logged in to gh or git", W - 6), "5")
    elif stats["is_running"]:
        g.text(2, y_v, "◌", "3", bold=True)
        g.text(4, y_v, truncate_right(f"pushing to origin/{pv.target_branch} ({stats['running']} active) · {stats['elapsed']:.1f}s · Enter to queue more", W - 6), "3")
    elif stats["failed"] > 0:
        g.text(2, y_v, "✗", "5", bold=True)
        g.text(4, y_v, truncate_right(f"push finished with {stats['failed']} failure(s) · {stats['pushed'] + stats['up2date']} succeeded (press l for log)", W - 6), "5")
    elif stats["pushed"] > 0 or stats["up2date"] > 0 or stats["dryrun"] > 0:
        parts = []
        if stats["pushed"]:
            parts.append(f"{stats['pushed']} pushed (↑{stats['pushed_commits']})")
        if stats["up2date"]:
            parts.append(f"{stats['up2date']} up-to-date")
        if stats["dryrun"]:
            parts.append(f"{stats['dryrun']} dry-run ok")
        g.text(2, y_v, "✓", "2", bold=True)
        g.text(4, y_v, truncate_right(f"push completed: {', '.join(parts)} → {pv.target_branch} in {stats['elapsed']:.1f}s", W - 6), "2")
    else:
        g.text(2, y_v, "✓", "2", bold=True)
        g.text(4, y_v, truncate_right(f"auth: {auth.detail} · select repo(s) & press Enter to push → {pv.target_branch}", W - 6), "2")

    y_leg = y_div + 4
    cx = g.text(2, y_leg, "legend:", "1") + 1
    for lbl, ck in (("pushed", "2"), ("ahead", "9"), ("dirty", "4"), ("failed", "5"), ("mine", "6")):
        if cx + len(lbl) + 4 >= W - 2:
            break
        cx = g.text(cx, y_leg, "■", ck) + 1
        cx = g.text(cx, y_leg, lbl, "1") + 2
    rnote = view.status_toast or pv.sort_key.description
    rx = W - 2 - display_width(rnote)
    if rx > cx + 1:
        g.text(rx, y_leg, rnote, "9" if view.status_toast else "3")

    y_k = y_div + 5
    if pv.search_active:
        g.text(2, y_k, truncate_right("type to fuzzy-search · ↑↓ pick · Tab mark · Ctrl+U clear · Enter apply · Esc exit", W - 4), "3")
    else:
        g.text(2, y_k, truncate_right("↑↓/jk · / search · Space mark · Enter push · l log · s sort · Tab filter · r · b menu · q", W - 4), "7")

    if pv.confirm_open and pv.confirm_targets:
        _draw_push_confirm_modal(g, pv, auth, W, H, transparent=transparent)
    elif pv.log_open and n > 0:
        _draw_push_log_drawer(g, repos[pv.selected_idx], pv, W, H, transparent=transparent)

    return g.to_ansi(no_color=no_color, transparent=transparent)


def render_push_static(
    repos: Sequence[PushRepoState],
    stats: dict,
    view: UnifiedViewState,
    width: int = 94,
    no_color: bool = False,
) -> str:
    W = max(76, width)
    body = max(1, len(repos))
    H = 3 + body + 6
    pv = view.push
    auth: AuthStatus = stats["auth"]
    g = Grid(W, H)
    cols = _push_cols(W, interactive=False)
    g.box(0, 0, W, H, fg="7")
    g.text(2, 0, f" push · {truncate_right(view.root_name, max(12, W - 38))} ", "6")
    auth_s = f"{auth.detail} ✓" if auth.ok else "auth missing ✗"
    badge = f" → {pv.target_branch} · {auth_s} "
    g.text(W - 2 - display_width(badge), 0, badge, "2" if auth.ok else "5")
    g.text(cols.x_repo, 1, "Repository", "0", bold=True)
    g.text(cols.x_branch, 1, "Branch", "0", bold=True)
    g.text(cols.x_ahead, 1, "    ↑", "0", bold=True)
    if cols.show_dirty:
        g.text(cols.x_dirty, 1, "Dirty", "0", bold=True)
    g.text(cols.x_state, 1, "Push ▲", "3", bold=True)
    g.text(cols.x_bar, 1, "Progress", "0", bold=True)
    g.hline(1, W - 2, 2, "─", "8")

    if not repos:
        g.text(cols.x_repo, 3, "no git repositories found", "1")
    else:
        for i, r in enumerate(repos):
            _draw_push_row(g, 3 + i, r, cols, selected=False, marked=False, interactive=False)

    y_div = 3 + body
    g.hline(1, W - 2, y_div, "─", "8")
    y_tot = y_div + 1
    g.text(cols.x_repo, y_tot, "TOTAL", "0", bold=True)
    if cols.w_repo >= 16:
        mine_info = f"{stats['total']} repos ({stats['mine']} mine)" if stats["mine"] else f"{stats['total']} repos"
        g.text(cols.x_repo + 7, y_tot, truncate_right(mine_info, cols.w_repo - 7), "1")
    g.text(cols.x_branch, y_tot, truncate_right(f"{stats['ahead_repos']} ahead", cols.w_branch), "9" if stats["ahead_repos"] > 0 else "1")
    tot_up = f"↑{stats['ahead_commits']}" if stats["ahead_commits"] > 0 else (f"+{stats['pushed_commits']}" if stats["pushed_commits"] > 0 else "=0")
    g.text(cols.x_ahead, y_tot, tot_up.rjust(5), "9" if stats["ahead_commits"] > 0 else ("2" if stats["pushed_commits"] > 0 else "1"))
    if cols.show_dirty:
        g.text(cols.x_dirty, y_tot, str(stats["dirty_repos"]).rjust(5), "4" if stats["dirty_repos"] > 0 else "1")

    if stats["batch_count"] > 0:
        tcol = "5" if stats["failed"] > 0 else "2"
        g.text(cols.x_state, y_tot, f"{stats['batch_progress'] * 100.0:5.1f}%", tcol, bold=True)
        g.draw_bar(cols.x_bar, y_tot, cols.w_bar, stats["batch_progress"], tcol)
    else:
        g.text(cols.x_state, y_tot, " READY" if auth.ok else "NOAUTH", "2" if auth.ok else "5", bold=True)
        g.draw_bar(cols.x_bar, y_tot, cols.w_bar, stats["batch_progress"], "9" if stats["ahead_repos"] > 0 else "8")

    y_v = y_div + 3
    if not auth.ok:
        g.text(2, y_v, "✗", "5", bold=True)
        g.text(4, y_v, truncate_right(auth.error or "not logged in", W - 6), "5")
    elif stats["failed"] > 0:
        g.text(2, y_v, "✗", "5", bold=True)
        g.text(4, y_v, truncate_right(f"push finished with {stats['failed']} failure(s) · {stats['pushed'] + stats['up2date']} succeeded", W - 6), "5")
    elif stats["pushed"] > 0 or stats["up2date"] > 0 or stats["dryrun"] > 0:
        parts = []
        if stats["pushed"]:
            parts.append(f"{stats['pushed']} pushed (↑{stats['pushed_commits']})")
        if stats["up2date"]:
            parts.append(f"{stats['up2date']} up-to-date")
        if stats["dryrun"]:
            parts.append(f"{stats['dryrun']} dry-run ok")
        g.text(2, y_v, "✓", "2", bold=True)
        g.text(4, y_v, truncate_right(f"push completed: {', '.join(parts)} → {pv.target_branch} in {stats['elapsed']:.1f}s", W - 6), "2")
    else:
        g.text(2, y_v, "✓", "2", bold=True)
        g.text(4, y_v, truncate_right(f"auth: {auth.detail} · {stats['total']} repositories inspected", W - 6), "2")

    y_leg = y_div + 4
    cx = g.text(2, y_leg, "legend:", "1") + 1
    for lbl, ck in (("pushed", "2"), ("ahead", "9"), ("dirty", "4"), ("failed", "5"), ("mine", "6")):
        cx = g.text(cx, y_leg, "■", ck) + 1
        cx = g.text(cx, y_leg, lbl, "1") + 2
    g.text(W - 2 - display_width(pv.sort_key.description), y_leg, pv.sort_key.description, "3")
    return g.to_ansi(no_color=no_color)
