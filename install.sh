#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC_DIR="$SCRIPT_DIR/extensions"
DEST_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/nautilus-python/extensions"

CORE_EXTENSIONS=(
  split-view
  terminal
  preview-panel
  statusbar
  filter-bar
  bulk-rename
  compare
  color-tags
  context-menu
  custom-actions
  folder-size
  folder-view
)

ALL_EXTENSIONS=(
  "${CORE_EXTENSIONS[@]}"
  git-column
)

file_for_ext() {
  case "$1" in
    split-view)     echo "nautilus_split_view.py" ;;
    terminal)       echo "nautilus_terminal.py" ;;
    preview-panel)  echo "nautilus_preview_panel.py" ;;
    statusbar)      echo "nautilus_statusbar.py" ;;
    filter-bar)     echo "nautilus_filter_bar.py" ;;
    bulk-rename)    echo "nautilus_bulk_rename.py" ;;
    compare)        echo "nautilus_compare.py" ;;
    color-tags)     echo "nautilus_color_tags.py" ;;
    context-menu)   echo "nautilus_context_menu.py" ;;
    custom-actions) echo "nautilus_custom_actions.py" ;;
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
  split-view      Dolphin/Nemo-style dual-pane split view (F3, F6 to switch panes)
  terminal        Dolphin-style bottom VTE terminal panel (F4)
  preview-panel   Right-side live preview & metadata panel (F11)
  statusbar       Bottom status bar with selection info, disk space & zoom slider
  filter-bar      Dolphin-style instant filter bar for current folder (Ctrl+I)
  bulk-rename     Advanced GTK4/Adwaita bulk rename dialog (regex, counters, EXIF)
  compare         Compare files/folders via Meld or VS Code ("Select for Compare")
  color-tags      macOS Finder-style color tags (GVFS metadata + Tags column)
  context-menu    Reorder context menu items & hide advanced items behind Shift+Right-click
  custom-actions  Create custom context menu shell commands via a GTK4/Adwaita editor
  folder-size     "Folder Size" column & Sushi-style "Calculate Exact Size" dialog
  folder-view     Per-folder view mode (grid/list) and icon size memory
  git-column      Optional "Git" column & diff actions (toggleable from View Options)

Options:
  --all           Select all 13 extensions (including git-column)
  --copy          Copy files instead of creating symlinks
  --uninstall     Remove selected extensions (or all if none specified)
  --restart       Restart Nautilus after installing/uninstalling (runs \`nautilus -q\`)
  --list          Show installation status of each extension
  -h, --help      Show this help message

Examples:
  ./install.sh                            # Install the 12 core extensions (symlink)
  ./install.sh --all                      # Install all 13 extensions (including git-column)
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

check_deps() {
  local has_nautilus_python=0
  for candidate in \
    /usr/lib*/nautilus/extensions-4/libnautilus-python.so \
    /usr/lib/*/nautilus/extensions-4/libnautilus-python.so \
    /usr/local/lib*/nautilus/extensions-4/libnautilus-python.so; do
    if [[ -e "$candidate" ]]; then
      has_nautilus_python=1
      break
    fi
  done

  local need_vte=0
  for ext in "${SELECTED[@]}"; do
    if [[ "$ext" == "terminal" ]]; then
      need_vte=1
      break
    fi
  done

  local has_vte=1
  if [[ "$need_vte" -eq 1 ]]; then
    if ! python3 -c 'import gi; gi.require_version("Vte", "3.91"); from gi.repository import Vte' 2>/dev/null; then
      has_vte=0
    fi
  fi

  if [[ "$has_nautilus_python" -eq 0 || "$has_vte" -eq 0 ]]; then
    echo "" >&2
    if [[ "$has_nautilus_python" -eq 0 ]]; then
      echo "WARNING: nautilus-python (libnautilus-python.so) was not found." >&2
      echo "         GNOME Files will not load any Python extensions until it is installed." >&2
    fi
    if [[ "$has_vte" -eq 0 ]]; then
      echo "WARNING: VTE 3.91 (GTK4) GI bindings were not found (required by Terminal Panel)." >&2
    fi
    if command -v apt >/dev/null 2>&1; then
      echo "  Install on Ubuntu/Debian: sudo apt install python3-nautilus python3-gi gir1.2-vte-3.91" >&2
    elif command -v dnf >/dev/null 2>&1; then
      echo "  Install on Fedora:        sudo dnf install nautilus-python python3-gobject vte291-gtk4" >&2
    else
      echo "  Install nautilus-python and VTE 3.91 (GTK4) from your distribution's package manager." >&2
    fi
  fi
}

if [[ "$MODE" == "install" ]]; then
  check_deps
fi

if [[ "$DO_RESTART" -eq 1 ]]; then
  echo "Restarting Nautilus..."
  nautilus -q 2>/dev/null || true
else
  echo ""
  echo "Run \`nautilus -q\` to reload GNOME Files."
fi
