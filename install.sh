#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC_DIR="$SCRIPT_DIR/extensions"
DEST_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/nautilus-python/extensions"

CORE_EXTENSIONS=(
  terminal
  preview-panel
  statusbar
  folder-size
  folder-view
)

ALL_EXTENSIONS=(
  "${CORE_EXTENSIONS[@]}"
  git-column
)

file_for_ext() {
  case "$1" in
    terminal)       echo "nautilus_terminal.py" ;;
    preview-panel)  echo "nautilus_preview_panel.py" ;;
    statusbar)      echo "nautilus_statusbar.py" ;;
    folder-size)    echo "nautilus_folder_size.py" ;;
    folder-view)    echo "nautilus_folder_view.py" ;;
    git-column)     echo "nautilus_git_column.py" ;;
    *)              return 1 ;;
  esac
}

usage() {
  cat <<EOF
Usage: ./install.sh [OPTIONS] [EXTENSIONS...]

Install or uninstall extensions into:
  $DEST_DIR

Extensions:
  terminal        Dolphin-style bottom VTE terminal panel (F4)
  preview-panel   Right-side live preview & metadata panel (F11)
  statusbar       Bottom status bar with selection info, disk space & zoom slider
  folder-size     "Folder Size" column & Sushi-style "Calculate Exact Size" dialog
  folder-view     Per-folder view mode (grid/list) and icon size memory
  git-column      Optional "Git" column & diff actions (toggleable from View Options)

Options:
  --all           Select all 6 extensions (including git-column)
  --copy          Copy files instead of creating symlinks
  --uninstall     Remove selected extensions (or all if none specified)
  --restart       Restart Nautilus after installing/uninstalling (runs \`nautilus -q\`)
  --list          Show installation status of each extension
  -h, --help      Show this help message

Examples:
  ./install.sh                            # Install the 5 core extensions (symlink)
  ./install.sh --all                      # Install all 6 extensions (including git-column)
  ./install.sh terminal preview-panel     # Install only specific extensions
  ./install.sh --uninstall git-column     # Remove a single extension
  ./install.sh --uninstall                # Remove all extensions from this pack
EOF
}

MODE="install"
USE_COPY=0
SELECT_ALL=0
DO_RESTART=0
SELECTED=()

while [[ $# -gt 0 ]]; do
  case "$1" in
    --all)       SELECT_ALL=1 ;;
    --copy)      USE_COPY=1 ;;
    --uninstall) MODE="uninstall" ;;
    --restart)   DO_RESTART=1 ;;
    --list)      MODE="list" ;;
    -h|--help)   usage; exit 0 ;;
    -*)
      echo "Unknown option: $1" >&2
      usage >&2
      exit 1
      ;;
    *)
      if ! file_for_ext "$1" >/dev/null; then
        echo "Unknown extension: $1" >&2
        echo "Valid names: ${ALL_EXTENSIONS[*]}" >&2
        exit 1
      fi
      SELECTED+=("$1")
      ;;
  esac
  shift
done

if [[ "$MODE" == "list" ]]; then
  for ext in "${ALL_EXTENSIONS[@]}"; do
    fname="$(file_for_ext "$ext")"
    target="$DEST_DIR/$fname"
    if [[ -L "$target" ]]; then
      printf "  %-15s installed (symlink -> %s)\n" "$ext" "$(readlink "$target")"
    elif [[ -f "$target" ]]; then
      printf "  %-15s installed (copy)\n" "$ext"
    else
      printf "  %-15s not installed\n" "$ext"
    fi
  done
  exit 0
fi

if [[ ${#SELECTED[@]} -eq 0 ]]; then
  if [[ "$MODE" == "uninstall" || "$SELECT_ALL" -eq 1 ]]; then
    SELECTED=("${ALL_EXTENSIONS[@]}")
  else
    SELECTED=("${CORE_EXTENSIONS[@]}")
  fi
fi

mkdir -p "$DEST_DIR"

for ext in "${SELECTED[@]}"; do
  fname="$(file_for_ext "$ext")"
  src="$SRC_DIR/$fname"
  dst="$DEST_DIR/$fname"
  if [[ "$MODE" == "uninstall" ]]; then
    if [[ -e "$dst" || -L "$dst" ]]; then
      rm -f "$dst"
      echo "Removed $ext ($dst)"
    else
      echo "Skipped $ext (not installed)"
    fi
  else
    rm -f "$dst"
    if [[ "$USE_COPY" -eq 1 ]]; then
      cp "$src" "$dst"
      echo "Installed $ext (copy -> $dst)"
    else
      ln -s "$src" "$dst"
      echo "Installed $ext (symlink -> $src)"
    fi
  fi
done

if [[ "$DO_RESTART" -eq 1 ]]; then
  echo "Restarting Nautilus..."
  nautilus -q 2>/dev/null || true
else
  echo ""
  echo "Run \`nautilus -q\` to reload GNOME Files."
fi
