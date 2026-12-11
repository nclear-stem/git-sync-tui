"""Shared core primitives for git-sync-tui: palette, TrueColor Grid, repo discovery, and auth detection."""

from __future__ import annotations

import os
import re
import select
import shutil
import subprocess
import unicodedata
from dataclasses import dataclass, field
from typing import Callable, Sequence


# GitHub Dark 10-color palette (tuned for crisp legibility over translucent/frosted-glass terminals)
PALETTE: dict[str, tuple[int, int, int]] = {
    "0": (230, 237, 243),  # #e6edf3 bright foreground
    "1": (149, 158, 168),  # #959ea8 muted gray
    "2": (126, 231, 135),  # #7ee787 green (synced / pushed / ok / ✓)
    "3": (121, 192, 255),  # #79c0ff blue (running / sort ▲ / cursor / accent)
    "4": (255, 166, 87),   # #ffa657 orange (dirty / warn / skip)
    "5": (255, 123, 114),  # #ff7b72 red (failed / ! / ✗)
    "6": (210, 168, 255),  # #d2a8ff purple (owned / push→main / non-main branch)
    "7": (101, 112, 125),  # #65707d border / dim path prefix / key hints (glass-legible)
    "8": (70, 80, 92),     # #46505c divider ─ / bar track ░ (glass-legible)
    "9": (242, 204, 96),   # #f2cc60 yellow (updated +N / ahead ↑N)
}

# Optional opaque background fills (only emitted when `--solid-bg` is enabled;
# default transparent mode emits NO 48;2 background codes so terminal frosted-glass blur shines through!)
BG_PALETTE: dict[str, tuple[int, int, int]] = {
    "s": (31, 36, 44),     # #1f242c selected row / card highlight
    "d": (13, 17, 23),     # #0d1117 modal backdrop
    "h": (22, 27, 34),     # #161b22 subtle card highlight
}

SKIP_DIRS = frozenset(
    {
        "node_modules",
        ".venv",
        "venv",
        "target",
        ".build",
        ".build-out",
        "dist",
        "build",
        "__pycache__",
        ".next",
        ".nuxt",
        ".cache",
        "Pods",
        "DerivedData",
        ".artifacts",
        ".tox",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".gradle",
        "vendor",
    }
)


@dataclass
class AuthStatus:
    ok: bool = False
    checked: bool = False
    method: str = "none"       # "gh" | "git-credential" | "git-ssh" | "none"
    username: str = ""
    protocol: str = ""         # "https" | "ssh" | ""
    git_name: str = ""
    git_email: str = ""
    gh_bin: str = ""
    detail: str = "checking auth..."
    error: str = ""
    raw_lines: list[str] = field(default_factory=list)


# ── Character width & 2D TrueColor Grid ──────────────────────────────────────

def char_width(ch: str) -> int:
    if not ch:
        return 0
    if ord(ch) < 32 or ord(ch) == 127:
        return 0
    cat = unicodedata.category(ch)
    if cat in ("Mn", "Me", "Cf"):
        return 0
    eaw = unicodedata.east_asian_width(ch)
    return 2 if eaw in ("W", "F") else 1


def display_width(text: str) -> int:
    return sum(char_width(ch) for ch in text)


def truncate_right(text: str, max_width: int) -> str:
    if max_width <= 0:
        return ""
    if display_width(text) <= max_width:
        return text
    if max_width == 1:
        return "…"
    out: list[str] = []
    w = 0
    limit = max_width - 1
    for ch in text:
        cw = char_width(ch)
        if w + cw > limit:
            break
        out.append(ch)
        w += cw
    out.append("…")
    return "".join(out)


def truncate_left(text: str, max_width: int) -> str:
    if max_width <= 0:
        return ""
    if display_width(text) <= max_width:
        return text
    if max_width == 1:
        return "…"
    out: list[str] = []
    w = 0
    limit = max_width - 1
    for ch in reversed(text):
        cw = char_width(ch)
        if w + cw > limit:
            break
        out.append(ch)
        w += cw
    out.reverse()
    return "…" + "".join(out)


class Grid:
    """2D character/color canvas modeled after ASCII Magic's kit.Grid."""

    __slots__ = ("cols", "rows", "ch", "fg", "bg", "bold")

    def __init__(self, cols: int, rows: int) -> None:
        self.cols = max(1, cols)
        self.rows = max(1, rows)
        n = self.cols * self.rows
        self.ch: list[str] = [" "] * n
        self.fg: list[str] = [""] * n
        self.bg: list[str] = [""] * n
        self.bold: list[bool] = [False] * n

    def set_cell(
        self,
        x: int,
        y: int,
        ch: str,
        fg: str = "",
        bg: str | None = None,
        bold: bool = False,
    ) -> None:
        if x < 0 or y < 0 or x >= self.cols or y >= self.rows:
            return
        idx = x + y * self.cols
        self.ch[idx] = ch
        self.fg[idx] = fg
        if bg is not None:
            self.bg[idx] = bg
        self.bold[idx] = bold

    def text(
        self,
        x: int,
        y: int,
        s: str,
        fg: str = "0",
        bg: str | None = None,
        bold: bool = False,
        max_x: int | None = None,
    ) -> int:
        if y < 0 or y >= self.rows:
            return x
        limit = self.cols if max_x is None else min(self.cols, max_x)
        cx = x
        for ch in s:
            cw = char_width(ch)
            if cw == 0:
                continue
            if cx + cw > limit:
                break
            if cx >= 0:
                idx = cx + y * self.cols
                self.ch[idx] = ch
                self.fg[idx] = fg
                if bg is not None:
                    self.bg[idx] = bg
                self.bold[idx] = bold
                if cw == 2 and cx + 1 < limit:
                    idx2 = (cx + 1) + y * self.cols
                    self.ch[idx2] = ""
                    self.fg[idx2] = fg
                    if bg is not None:
                        self.bg[idx2] = bg
                    self.bold[idx2] = bold
            cx += cw
        return cx

    def fill_row_bg(self, x0: int, x1: int, y: int, bg: str) -> None:
        if y < 0 or y >= self.rows:
            return
        row_off = y * self.cols
        for x in range(max(0, x0), min(self.cols - 1, x1) + 1):
            self.bg[row_off + x] = bg

    def fill(
        self,
        x: int,
        y: int,
        w: int,
        h: int,
        ch: str = " ",
        fg: str = "",
        bg: str | None = None,
    ) -> None:
        for j in range(max(0, y), min(self.rows, y + h)):
            row_off = j * self.cols
            for i in range(max(0, x), min(self.cols, x + w)):
                idx = row_off + i
                self.ch[idx] = ch
                self.fg[idx] = fg
                if bg is not None:
                    self.bg[idx] = bg
                self.bold[idx] = False

    def hline(
        self,
        x0: int,
        x1: int,
        y: int,
        ch: str = "─",
        fg: str = "8",
        bg: str | None = None,
    ) -> None:
        if y < 0 or y >= self.rows:
            return
        for x in range(max(0, x0), min(self.cols - 1, x1) + 1):
            self.set_cell(x, y, ch, fg, bg)

    def vline(
        self,
        x: int,
        y0: int,
        y1: int,
        ch: str = "│",
        fg: str = "7",
        bg: str | None = None,
    ) -> None:
        if x < 0 or x >= self.cols:
            return
        for y in range(max(0, y0), min(self.rows - 1, y1) + 1):
            self.set_cell(x, y, ch, fg, bg)

    def box(
        self,
        x: int,
        y: int,
        w: int,
        h: int,
        fg: str = "7",
        bg: str | None = None,
    ) -> None:
        if w < 2 or h < 2:
            return
        if bg is not None:
            self.fill(x, y, w, h, " ", "", bg)
        self.hline(x + 1, x + w - 2, y, "─", fg, bg)
        self.hline(x + 1, x + w - 2, y + h - 1, "─", fg, bg)
        self.vline(x, y + 1, y + h - 2, "│", fg, bg)
        self.vline(x + w - 1, y + 1, y + h - 2, "│", fg, bg)
        self.set_cell(x, y, "╭", fg, bg)
        self.set_cell(x + w - 1, y, "╮", fg, bg)
        self.set_cell(x, y + h - 1, "╰", fg, bg)
        self.set_cell(x + w - 1, y + h - 1, "╯", fg, bg)

    def draw_bar(
        self,
        x: int,
        y: int,
        width: int,
        ratio: float,
        color: str,
        bg: str | None = None,
        cells: int = 10,
    ) -> None:
        """Draw a discrete 10-cell segmented progress bar (10 cells + 9 spaces = 19 cols)."""
        clamped = max(0.0, min(1.0, ratio))
        exact = clamped * cells
        full = int(exact)
        frac = exact - full
        # Promote near-complete cell (>=0.85) to full; show active partial cell `▒` for fractional progress
        if frac >= 0.85 and full < cells:
            full += 1
            has_partial = False
        else:
            has_partial = (full < cells) and (frac >= 0.25 or (full == 0 and clamped > 0.01))

        cx = x
        for i in range(cells):
            if cx >= x + width:
                break
            if i < full:
                cell_fg = color
                self.set_cell(cx, y, "█", cell_fg, bg)
            elif i == full and has_partial:
                cell_fg = color
                self.set_cell(cx, y, "▒", cell_fg, bg)
            else:
                cell_fg = "8"
                self.set_cell(cx, y, "░", cell_fg, bg)
            cx += 1
            if i < cells - 1 and cx < x + width:
                # Keep same fg on invisible space separator to avoid redundant SGR transitions
                self.set_cell(cx, y, " ", cell_fg, bg)
                cx += 1

    def to_ansi(
        self,
        no_color: bool = False,
        line_sep: str = "\n",
        transparent: bool = True,
    ) -> str:
        if no_color:
            lines = []
            for y in range(self.rows):
                off = y * self.cols
                lines.append("".join(self.ch[off : off + self.cols]))
            return line_sep.join(lines)

        out_lines: list[str] = []
        for y in range(self.rows):
            off = y * self.cols
            parts: list[str] = []
            cur_fg = ""
            cur_bg = ""
            cur_bold = False

            for x in range(self.cols):
                idx = off + x
                c = self.ch[idx]
                if c == "":
                    continue
                fg = self.fg[idx]
                bg = "" if transparent else self.bg[idx]
                bd = self.bold[idx]

                if fg != cur_fg or bg != cur_bg or bd != cur_bold:
                    codes: list[str] = []
                    if cur_bold and not bd:
                        codes.append("22")
                    elif bd and not cur_bold:
                        codes.append("1")

                    if fg != cur_fg:
                        if fg and fg in PALETTE:
                            r, g, b = PALETTE[fg]
                            codes.append(f"38;2;{r};{g};{b}")
                        else:
                            codes.append("39")

                    if bg != cur_bg:
                        if bg and bg in BG_PALETTE:
                            r, g, b = BG_PALETTE[bg]
                            codes.append(f"48;2;{r};{g};{b}")
                        else:
                            codes.append("49")

                    if codes:
                        parts.append(f"\x1b[{';'.join(codes)}m")
                    cur_fg, cur_bg, cur_bold = fg, bg, bd

                parts.append(c)

            if cur_fg or cur_bg or cur_bold:
                parts.append("\x1b[0m")
            out_lines.append("".join(parts))

        return line_sep.join(out_lines)


# ── Fast Fuzzy / Multi-Token Repository Search ───────────────────────────────

_WORD_SEPS = frozenset("/-_ .")


def _subsequence_match(token: str, target: str) -> tuple[bool, int, list[int]]:
    """Find best-scoring fuzzy subsequence of `token` in lowercase `target`."""
    tlen = len(token)
    if tlen == 0:
        return True, 0, []
    pos: list[int] = []
    start = 0
    score = 0
    prev = -2
    for ch in token:
        idx = target.find(ch, start)
        if idx == -1:
            return False, 0, []
        pos.append(idx)
        if idx == prev + 1:
            score += 24  # consecutive run bonus
        elif idx == 0 or target[idx - 1] in _WORD_SEPS:
            score += 18  # word boundary bonus
        else:
            score += 6
        prev = idx
        start = idx + 1
    # Compactness bonus: prefer tighter spans
    span = pos[-1] - pos[0] + 1
    score += max(0, 60 - (span - tlen) * 3)
    return True, score, pos


def fuzzy_match_repo(
    query: str,
    rel_path: str,
    meta_text: str = "",
) -> tuple[bool, int, set[int]]:
    """Match multi-token / fuzzy query against repo path and metadata.

    Returns (matched, score, highlight_indices_in_rel_path).
    Higher scores indicate closer matches (exact leaf > prefix > substring > fuzzy > metadata).
    """
    raw = query.strip().lower()
    if not raw:
        return True, 0, set()

    tokens = raw.split()
    path_low = rel_path.lower()
    meta_low = meta_text.lower()
    slash_idx = path_low.rfind("/")
    leaf_start = slash_idx + 1
    leaf_low = path_low[leaf_start:]

    total_score = 0
    highlights: set[int] = set()

    for tok in tokens:
        # 1. Exact repo leaf name match
        if tok == leaf_low:
            total_score += 1200
            highlights.update(range(leaf_start, len(path_low)))
            continue

        # 2. Substring inside repo leaf name (strongest practical match)
        leaf_pos = leaf_low.find(tok)
        if leaf_pos != -1:
            abs_idx = leaf_start + leaf_pos
            if leaf_pos == 0:
                total_score += 750
            elif leaf_low[leaf_pos - 1] in _WORD_SEPS:
                total_score += 580
            else:
                total_score += 420
            # Shorter leaf names rank slightly higher for the same match
            total_score += max(0, 40 - len(leaf_low))
            highlights.update(range(abs_idx, abs_idx + len(tok)))
            continue

        # 3. Substring anywhere in full rel_path
        full_pos = path_low.find(tok)
        if full_pos != -1:
            if full_pos == 0 or path_low[full_pos - 1] in _WORD_SEPS:
                total_score += 480
            else:
                total_score += 320
            highlights.update(range(full_pos, full_pos + len(tok)))
            continue

        # 4. Fuzzy subsequence in repo leaf name first, then full path
        ok_leaf, sc_leaf, pos_leaf = _subsequence_match(tok, leaf_low)
        if ok_leaf:
            total_score += 240 + sc_leaf
            highlights.update(leaf_start + p for p in pos_leaf)
            continue

        ok_full, sc_full, pos_full = _subsequence_match(tok, path_low)
        if ok_full:
            total_score += 150 + sc_full
            highlights.update(pos_full)
            continue

        # 5. Fallback substring match on branch / owner / status / note
        if tok in meta_low:
            total_score += 80
            continue

        return False, 0, set()

    return True, total_score, highlights


# ── Git / GitHub helpers & Auth Detection ────────────────────────────────────

def git_env() -> dict[str, str]:
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["LC_ALL"] = "C"
    if "GIT_SSH_COMMAND" not in env:
        env["GIT_SSH_COMMAND"] = "ssh -o BatchMode=yes"
    return env


def run_quick(
    cmd: Sequence[str],
    timeout: float = 5.0,
    stdin_text: str | None = None,
) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            list(cmd),
            input=stdin_text,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=git_env(),
        )
        return proc.returncode, proc.stdout.strip(), proc.stderr.strip()
    except (subprocess.SubprocessError, OSError) as exc:
        return 1, "", str(exc)


def read_stream_chunks(stream, on_line: Callable[[str], None]) -> None:
    """Read raw bytes from subprocess output splitting on both \\r and \\n."""
    buf = bytearray()
    while True:
        chunk = stream.read(256)
        if not chunk:
            break
        for b in chunk:
            if b in (10, 13):
                if buf:
                    on_line(buf.decode("utf-8", errors="replace"))
                    buf.clear()
            else:
                buf.append(b)
    if buf:
        on_line(buf.decode("utf-8", errors="replace"))


_RE_GH_ACCOUNT = re.compile(r"Logged in to [^\s]+ (?:account|as)\s+([^\s(]+)", re.I)
_RE_GH_PROTO = re.compile(r"Git operations protocol:\s*(\S+)", re.I)
_RE_GITHUB_URL = re.compile(
    r"(?:https?://(?:[^@]+@)?github\.com/|git@github\.com:|ssh://git@github\.com/)"
    r"([^/\s]+)/([^/\s]+?)(?:\.git)?/?$",
    re.I,
)


def parse_gh_auth_output(text: str) -> tuple[str, str]:
    user = ""
    proto = ""
    if m := _RE_GH_ACCOUNT.search(text):
        user = m.group(1).strip()
    if m := _RE_GH_PROTO.search(text):
        proto = m.group(1).strip().lower()
    return user, proto


def parse_github_remote(url: str) -> tuple[bool, str, str]:
    m = _RE_GITHUB_URL.match(url.strip())
    if not m:
        return False, "", ""
    return True, m.group(1), m.group(2)


def detect_auth() -> AuthStatus:
    """Detect whether local machine is authenticated via `gh` or `git` credentials."""
    status = AuthStatus(checked=True)

    _, git_name, _ = run_quick(["git", "config", "--get", "user.name"])
    _, git_email, _ = run_quick(["git", "config", "--get", "user.email"])
    status.git_name = git_name
    status.git_email = git_email

    # 1. Preferred: GitHub CLI (`gh auth status`)
    gh_bin = shutil.which("gh") or ""
    if gh_bin:
        rc, out, err = run_quick([gh_bin, "auth", "status"], timeout=6.0)
        combined = "\n".join(x for x in (out, err) if x)
        if combined:
            status.raw_lines.extend(combined.splitlines())
        if rc == 0:
            user, proto = parse_gh_auth_output(combined)
            status.ok = True
            status.method = "gh"
            status.gh_bin = gh_bin
            status.username = user or git_name or "github"
            status.protocol = proto or "https"
            status.detail = f"gh@{status.username} ({status.protocol})"
            return status

    # 2. Fallback: Git HTTPS credential helper (non-interactive fill for github.com)
    rc_cred, cred_out, _ = run_quick(
        ["git", "credential", "fill"],
        timeout=4.0,
        stdin_text="protocol=https\nhost=github.com\n\n",
    )
    if rc_cred == 0 and "password=" in cred_out:
        cred_user = ""
        for line in cred_out.splitlines():
            if line.startswith("username="):
                cred_user = line.split("=", 1)[1].strip()
        status.ok = True
        status.method = "git-credential"
        status.username = cred_user or git_name or "git"
        status.protocol = "https"
        status.detail = f"git@{status.username} (https)"
        return status

    # 3. Fallback: SSH agent / local SSH keys + git identity
    rc_ssh, ssh_out, _ = run_quick(["ssh-add", "-l"], timeout=3.0)
    ssh_dir = os.path.expanduser("~/.ssh")
    has_ssh_key = (rc_ssh == 0 and bool(ssh_out)) or any(
        os.path.isfile(os.path.join(ssh_dir, k))
        for k in ("id_ed25519", "id_rsa", "id_ecdsa")
    )
    if has_ssh_key and (git_name or git_email):
        status.ok = True
        status.method = "git-ssh"
        status.username = git_name or "ssh"
        status.protocol = "ssh"
        status.detail = f"git@{status.username} (ssh)"
        return status

    # 4. Fallback: git credential.helper configured + user identity
    rc_h, helper, _ = run_quick(["git", "config", "--get-all", "credential.helper"])
    if rc_h == 0 and helper and (git_name or git_email):
        status.ok = True
        status.method = "git-credential"
        status.username = git_name or "git"
        status.protocol = "https"
        status.detail = f"git@{status.username} ({helper.splitlines()[0].strip()})"
        return status

    status.ok = False
    status.method = "none"
    status.detail = "not logged in"
    status.error = "No gh or git credentials detected — run `gh auth login` or configure git credentials."
    return status


def is_valid_git_dir(repo_path: str) -> bool:
    dot_git = os.path.join(repo_path, ".git")
    if os.path.isdir(dot_git):
        return os.path.isfile(os.path.join(dot_git, "HEAD"))
    if os.path.isfile(dot_git):
        try:
            with open(dot_git, "r", encoding="utf-8", errors="ignore") as f:
                first_line = f.readline().strip()
            if first_line.startswith("gitdir:"):
                target = first_line[len("gitdir:") :].strip()
                if not os.path.isabs(target):
                    target = os.path.normpath(os.path.join(repo_path, target))
                return os.path.isdir(target) and os.path.isfile(os.path.join(target, "HEAD"))
        except OSError:
            return False
    return False


def discover_repos(root: str, max_depth: int | None = None) -> list[tuple[str, str]]:
    """Recursively discover valid git repositories under root."""
    root_abs = os.path.abspath(root)
    found: list[tuple[str, str]] = []

    for dirpath, dirnames, filenames in os.walk(root_abs, followlinks=False):
        rel = os.path.relpath(dirpath, root_abs)
        depth = 0 if rel == "." else rel.count(os.sep) + 1

        has_git = ".git" in dirnames or ".git" in filenames
        if has_git and is_valid_git_dir(dirpath):
            display_rel = os.path.basename(root_abs) if rel == "." else rel.replace(os.sep, "/")
            found.append((display_rel, dirpath))

        if max_depth is not None and depth >= max_depth:
            dirnames[:] = []
        else:
            dirnames[:] = sorted(
                d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")
            )

    found.sort(key=lambda item: item[0].lower())
    return found


def format_porcelain_v2_entry(line: str) -> str:
    if line.startswith("? "):
        return f"?? {line[2:]}"
    if line.startswith("1 "):
        parts = line.split(" ", 8)
        if len(parts) >= 9:
            return f"{parts[1]} {parts[8]}"
    if line.startswith("2 "):
        parts = line.split(" ", 9)
        if len(parts) >= 10:
            return f"{parts[1]} {parts[9]}"
    if line.startswith("u "):
        parts = line.split(" ", 10)
        if len(parts) >= 11:
            return f"{parts[1]} {parts[10]}"
    return line


def inspect_basic_repo(path: str, auth_user: str = "") -> dict:
    """Fast unified metadata scan (porcelain v2 + remote URL + ahead/behind vs main)."""
    rc_s, st_out, _ = run_quick(
        ["git", "-C", path, "status", "--porcelain=v2", "--branch", "--ignore-submodules=dirty"],
        timeout=8.0,
    )
    branch = "unknown"
    upstream = ""
    head_oid = ""
    ahead = 0
    behind = 0
    dirty_lines: list[str] = []

    if rc_s == 0:
        for line in st_out.splitlines():
            if line.startswith("# branch.oid "):
                oid = line[len("# branch.oid ") :].strip()
                head_oid = "" if oid == "(initial)" else oid
            elif line.startswith("# branch.head "):
                branch = line[len("# branch.head ") :].strip()
            elif line.startswith("# branch.upstream "):
                upstream = line[len("# branch.upstream ") :].strip()
            elif line.startswith("# branch.ab "):
                ab_parts = line[len("# branch.ab ") :].strip().split()
                if len(ab_parts) == 2:
                    try:
                        ahead = int(ab_parts[0].lstrip("+"))
                        behind = abs(int(ab_parts[1]))
                    except ValueError:
                        pass
            elif line and not line.startswith("# "):
                dirty_lines.append(format_porcelain_v2_entry(line))

    is_detached = branch in ("(detached)", "HEAD")
    clean_branch = "HEAD" if is_detached else branch

    rc_u, url, _ = run_quick(["git", "-C", path, "remote", "get-url", "origin"])
    if rc_u == 0 and url:
        remote_name = "origin"
        remote_url = url
    else:
        rc_r, rem_out, _ = run_quick(["git", "-C", path, "remote"])
        remotes = [r.strip() for r in rem_out.splitlines() if r.strip()] if rc_r == 0 else []
        if remotes:
            remote_name = remotes[0]
            rc_u2, url2, _ = run_quick(["git", "-C", path, "remote", "get-url", remote_name])
            remote_url = url2 if rc_u2 == 0 else ""
        else:
            remote_name = ""
            remote_url = ""

    is_github, owner, gh_repo = parse_github_remote(remote_url) if remote_url else (False, "", "")
    is_owned = bool(auth_user and owner and owner.lower() == auth_user.lower())

    main_ref = f"{remote_name}/main" if remote_name else ""
    ref_target = upstream
    if main_ref and upstream != main_ref:
        rc_ref, _, _ = run_quick(["git", "-C", path, "rev-parse", "--verify", "--quiet", main_ref])
        if rc_ref == 0:
            ref_target = main_ref
            rc_ab, ab_out, _ = run_quick(
                ["git", "-C", path, "rev-list", "--left-right", "--count", f"HEAD...{main_ref}"]
            )
            if rc_ab == 0 and ab_out:
                parts = ab_out.split()
                if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
                    ahead = int(parts[0])
                    behind = int(parts[1])

    unpushed_commits: list[str] = []
    if ref_target and ahead > 0:
        rc_log, log_out, _ = run_quick(
            ["git", "-C", path, "log", "--oneline", "--no-decorate", "-n", "25", f"{ref_target}..HEAD"]
        )
        if rc_log == 0 and log_out:
            unpushed_commits = log_out.splitlines()

    return {
        "branch": clean_branch,
        "is_detached": is_detached,
        "upstream": upstream,
        "head_oid": head_oid,
        "remote_name": remote_name,
        "remote_url": remote_url,
        "is_github": is_github,
        "github_owner": owner,
        "github_repo": gh_repo,
        "is_owned": is_owned,
        "ahead_count": ahead,
        "behind_count": behind,
        "dirty_count": len(dirty_lines),
        "status_lines": dirty_lines[:60],
        "unpushed_commits": unpushed_commits,
    }


_KEY_PUSHBACK: list[bytes] = []


def _read_byte(fd: int, timeout: float) -> bytes | None:
    if _KEY_PUSHBACK:
        return _KEY_PUSHBACK.pop(0)
    rlist, _, _ = select.select([fd], [], [], max(0.0, timeout))
    if not rlist:
        return None
    try:
        ch = os.read(fd, 1)
    except OSError:
        return None
    return ch or None


def read_key(fd: int, timeout: float) -> str | None:
    """Read a single logical keypress (CSI/SS3 arrows & UTF-8) without eating fast Esc+key."""
    ch = _read_byte(fd, timeout)
    if not ch:
        return None

    if ch == b"\x1b":
        nxt = _read_byte(fd, 0.025)
        if not nxt:
            return "\x1b"
        if nxt not in (b"[", b"O"):
            # Standalone Esc followed quickly by another key — push back the next byte!
            _KEY_PUSHBACK.insert(0, nxt)
            return "\x1b"

        seq = bytearray(ch)
        seq.extend(nxt)
        while len(seq) < 8:
            b = _read_byte(fd, 0.025)
            if not b:
                break
            seq.extend(b)
            if 0x40 <= seq[-1] <= 0x7E:
                break
        return seq.decode("latin-1", errors="ignore")

    b0 = ch[0]
    if b0 >= 0xC0:
        need = 1 if b0 < 0xE0 else (2 if b0 < 0xF0 else 3)
        buf = bytearray(ch)
        for _ in range(need):
            b = _read_byte(fd, 0.01)
            if not b:
                break
            buf.extend(b)
        return buf.decode("utf-8", errors="ignore")

    return ch.decode("latin-1", errors="ignore")
