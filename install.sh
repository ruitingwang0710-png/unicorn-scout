#!/usr/bin/env bash
# Register Unicorn Scout as a skill for Claude Code and/or Codex.
# It only creates one symlink (or one copy) per host; it installs no scheduler and edits no settings.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
NAME="unicorn-scout"
MARKER=".installed-by-unicorn-scout"
MODE="link"
ACTION="install"
TARGETS=()

usage() {
  cat <<USAGE
Usage: ./install.sh [--claude] [--codex] [--copy] [--uninstall]

  --claude      install into ~/.claude/skills
  --codex       install into \${CODEX_HOME:-~/.codex}/skills
  --copy        copy the files instead of symlinking (private/ data is never copied)
  --uninstall   remove what this script installed
  (no host flag: every host whose config folder already exists)
USAGE
}

for arg in "$@"; do
  case "$arg" in
    --claude) TARGETS+=("$HOME/.claude/skills") ;;
    --codex) TARGETS+=("${CODEX_HOME:-$HOME/.codex}/skills") ;;
    --copy) MODE="copy" ;;
    --uninstall) ACTION="uninstall" ;;
    -h|--help) usage; exit 0 ;;
    *) echo "unknown option: $arg" >&2; usage >&2; exit 2 ;;
  esac
done

if [ "${#TARGETS[@]}" -eq 0 ]; then
  [ -d "$HOME/.claude" ] && TARGETS+=("$HOME/.claude/skills")
  [ -d "${CODEX_HOME:-$HOME/.codex}" ] && TARGETS+=("${CODEX_HOME:-$HOME/.codex}/skills")
fi
if [ "${#TARGETS[@]}" -eq 0 ]; then
  echo "Neither ~/.claude nor ~/.codex exists. Pass --claude or --codex to choose a host." >&2
  exit 1
fi

for dir in "${TARGETS[@]}"; do
  dest="$dir/$NAME"
  if [ "$ACTION" = "uninstall" ]; then
    if [ -L "$dest" ]; then
      rm "$dest" && echo "removed link  $dest"
    elif [ -f "$dest/$MARKER" ]; then
      if [ -e "$dest/private/scout.db" ] || [ -e "$dest/private/config.json" ]; then
        echo "kept          $dest  (it holds private data in $dest/private - move it, then delete the folder yourself)"
      else
        rm -rf "$dest" && echo "removed copy  $dest"
      fi
    else
      echo "skipped       $dest  (not installed by this script)"
    fi
    continue
  fi

  if [ -L "$dest" ] && [ "$(cd "$dest" 2>/dev/null && pwd -P)" = "$(cd "$ROOT" && pwd -P)" ]; then
    echo "already there $dest"
    continue
  fi
  if [ -e "$dest" ] || [ -L "$dest" ]; then
    echo "refusing to overwrite $dest - remove it first (./install.sh --uninstall, or by hand)" >&2
    exit 1
  fi
  mkdir -p "$dir"
  if [ "$MODE" = "link" ]; then
    ln -s "$ROOT" "$dest"
    echo "linked        $dest -> $ROOT"
  else
    mkdir "$dest"
    (cd "$ROOT" && tar cf - --exclude ./private --exclude ./.git --exclude '__pycache__' --exclude '.DS_Store' .) \
      | (cd "$dest" && tar xf -)
    mkdir -p "$dest/private"
    cp "$ROOT/private/README.md" "$ROOT/private/.gitignore" "$dest/private/"
    : > "$dest/$MARKER"
    echo "copied        $dest"
  fi
done

if [ "$ACTION" = "install" ]; then
  if ! python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' 2>/dev/null; then
    echo "note: python3 >= 3.9 was not found on PATH; the scripts need it." >&2
  fi
  cat <<NEXT

Next:
  1. (recommended) keep your data outside the repo:   export UNICORN_SCOUT_HOME="\$HOME/.unicorn-scout"
  2. python3 "$ROOT/scripts/scout.py" init --pretty
  3. In Claude Code:  /unicorn-scout      In Codex:  \$unicorn-scout
  Try the offline walkthrough first:   python3 "$ROOT/scripts/demo.py"
NEXT
fi
