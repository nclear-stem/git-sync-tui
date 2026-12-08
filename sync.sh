#!/usr/bin/env bash
# =============================================================================
# git-sync-tui / sync.sh — Unified FETCH & PUSH TUI (coverage-report style)
# =============================================================================
# Usage:
#   ./git-sync-tui/sync.sh                  # Launch mode selector: choose [1] FETCH or [2] PUSH
#   ./git-sync-tui/sync.sh --fetch          # Enter FETCH view (single/multi-select with Enter, 'a' for all)
#   ./git-sync-tui/sync.sh --fetch --all    # Enter FETCH view and immediately sync all repos
#   ./git-sync-tui/sync.sh --ff-only        # Enter FETCH in --ff-only mode
#   ./git-sync-tui/sync.sh --fetch-only     # Enter FETCH in fetch-only mode
#   ./git-sync-tui/sync.sh --push           # Enter PUSH view (single/multi-select & push → main)
#   ./git-sync-tui/sync.sh --push --mine    # PUSH view filtered to your own GitHub repos
#   ./git-sync-tui/sync.sh <repo_dir>       # Target a specific directory or repository
# =============================================================================

set -euo pipefail

# Resolve symlinks portably on both macOS (BSD) and Linux (GNU)
SOURCE="${BASH_SOURCE[0]}"
while [ -L "$SOURCE" ]; do
  DIR="$(cd -P "$(dirname "$SOURCE")" && pwd)"
  TARGET="$(readlink "$SOURCE")"
  case "$TARGET" in
    /*) SOURCE="$TARGET" ;;
    *)  SOURCE="$DIR/$TARGET" ;;
  esac
done
SCRIPT_DIR="$(cd -P "$(dirname "$SOURCE")" && pwd)"

if ! command -v python3 >/dev/null 2>&1; then
  echo "Error: python3 is required to run git-sync-tui." >&2
  exit 1
fi

# -B prevents creating __pycache__ / .pyc bytecode cache files
exec python3 -B "$SCRIPT_DIR/tui.py" "$@"
