#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC_DIR="$SCRIPT_DIR/extensions"
DEST_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/nautilus-python/extensions"

# Format: id|filename|group(core/optional)|description
EXTENSION_SPECS=(
  "split-view|nautilus_split_view.py|core|Dolphin-style per-tab dual-pane split view (F3, F6 to switch panes)"
  "terminal|nautilus_terminal.py|core|Dolphin-style bottom VTE terminal panel (F4, Shift+F4, Ctrl+Shift+T/F)"
  "preview-panel|nautilus_preview_panel.py|core|Right-side live preview & metadata panel (F11)"
  "statusbar|nautilus_statusbar.py|core|Bottom status bar with selection info, disk space & zoom slider"
  "filter-bar|nautilus_filter_bar.py|core|Dolphin-style instant filter bar for current folder (Ctrl+I)"
  "bulk-rename|nautilus_bulk_rename.py|core|Advanced GTK4/Adwaita bulk rename dialog (regex, counters, EXIF)"
  "checksums|nautilus_checksums.py|core|Compute & verify file checksums (SHA-256, SHA-512, SHA-1, MD5, BLAKE2b)"
  "compare|nautilus_compare.py|core|Compare files/folders via Meld or VS Code (\"Select for Compare\")"
  "color-tags|nautilus_color_tags.py|core|macOS Finder-style color tags (GVFS metadata + Tags column)"
  "context-menu|nautilus_context_menu.py|core|Reorder context menu items & hide advanced items behind Shift+Right-click"
  "custom-actions|nautilus_custom_actions.py|core|Create custom context menu shell commands via a GTK4/Adwaita editor"
  "folder-size|nautilus_folder_size.py|core|Inline folder size inside the native Size column + \"Calculate Exact Size\" dialog"
  "folder-view|nautilus_folder_view.py|core|Per-folder view mode (grid/list) and icon size memory"
  "git-column|nautilus_git_column.py|optional|Dynamic \"Git\" column & diff actions (controlled via Visible Columns)"
  "symlink|nautilus_symlink.py|optional|Paste copied files/folders as absolute or relative symbolic links"
)

CORE_EXTENSIONS=()
ALL_EXTENSIONS=()
declare -A EXT_FILE=()
declare -A EXT_GROUP=()
declare -A EXT_DESC=()

for spec in "${EXTENSION_SPECS[@]}"; do
  IFS='|' read -r _id _file _group _desc <<< "$spec"
  ALL_EXTENSIONS+=("$_id")
  EXT_FILE["$_id"]="$_file"
  EXT_GROUP["$_id"]="$_group"
  EXT_DESC["$_id"]="$_desc"
  if [[ "$_group" == "core" ]]; then
    CORE_EXTENSIONS+=("$_id")
  fi
done

file_for_ext() {
  if [[ -n "${EXT_FILE[$1]+x}" ]]; then
    echo "${EXT_FILE[$1]}"
    return 0
  fi
  return 1
}

ext_status() {
  local target="$DEST_DIR/${EXT_FILE[$1]}"
  if [[ -L "$target" ]]; then
    echo "symlink"
  elif [[ -f "$target" ]]; then
    echo "copy"
  else
    echo "none"
  fi
}

ext_is_outdated() {
  local fname="${EXT_FILE[$1]}"
  local src="$SRC_DIR/$fname"
  local target="$DEST_DIR/$fname"
  if [[ -L "$target" ]]; then
    [[ "$(readlink "$target")" != "$src" ]]
    return $?
  elif [[ -f "$target" ]]; then
    ! cmp -s "$src" "$target"
    return $?
  fi
  return 1
}

usage() {
  cat <<EOF
Usage: ./install.sh [OPTIONS] [EXTENSIONS...]

Install or uninstall extensions into:
  $DEST_DIR

Running \`./install.sh\` with no arguments in a terminal opens an interactive
checklist showing installed extensions so you can toggle them on or off.

Extensions:
EOF
  for ext in "${ALL_EXTENSIONS[@]}"; do
    printf "  %-15s %s\n" "$ext" "${EXT_DESC[$ext]}"
  done
  cat <<EOF

Options:
  -i, --interactive  Open the interactive installer menu (default when run with no args in a TTY)
  --core             Install the ${#CORE_EXTENSIONS[@]} core extensions non-interactively
  --all              Install all ${#ALL_EXTENSIONS[@]} extensions (including optional ones) non-interactively
  --update           Update all currently installed extensions in place (preserves symlink/copy mode)
  --copy             Copy files instead of creating symlinks
  --uninstall        Remove selected extensions (or all if none specified)
  --restart          Restart Nautilus after applying changes (runs \`nautilus -q\`)
  --list             Show installation status of each extension
  -h, --help         Show this help message

Examples:
  ./install.sh                            # Open interactive menu (or install core if non-TTY)
  ./install.sh --core --restart           # Install the ${#CORE_EXTENSIONS[@]} core extensions (symlink)
  ./install.sh --all --restart            # Install all ${#ALL_EXTENSIONS[@]} extensions (including optional ones)
  ./install.sh --update --restart         # Update already-installed extensions after git pull
  ./install.sh terminal preview-panel     # Install only specific extensions
  ./install.sh --uninstall git-column     # Remove a single extension
  ./install.sh --uninstall                # Remove all extensions from this pack
EOF
}

MODE="auto"
USE_COPY=0
SELECT_ALL=0
SELECT_CORE=0
DO_RESTART=0
SELECTED=()

while [[ $# -gt 0 ]]; do
  case "$1" in
    -i|--interactive) MODE="interactive" ;;
    --core)           SELECT_CORE=1; MODE="install" ;;
    --all)            SELECT_ALL=1; MODE="install" ;;
    --copy)           USE_COPY=1 ;;
    --uninstall)      MODE="uninstall" ;;
    --update)         MODE="update" ;;
    --restart)        DO_RESTART=1 ;;
    --list)           MODE="list" ;;
    -h|--help)        usage; exit 0 ;;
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
      if [[ "$MODE" == "auto" ]]; then
        MODE="install"
      fi
      ;;
  esac
  shift
done

if [[ "$MODE" == "auto" ]]; then
  if [[ -t 0 && -t 1 ]] && command -v python3 >/dev/null 2>&1; then
    MODE="interactive"
  else
    MODE="install"
    SELECT_CORE=1
  fi
fi

if [[ "$MODE" == "list" ]]; then
  for ext in "${ALL_EXTENSIONS[@]}"; do
    fname="$(file_for_ext "$ext")"
    target="$DEST_DIR/$fname"
    if [[ -L "$target" ]]; then
      printf "  %-15s installed (symlink -> %s)\n" "$ext" "$(readlink "$target")"
    elif [[ -f "$target" ]]; then
      if ext_is_outdated "$ext"; then
        printf "  %-15s installed (copy, outdated)\n" "$ext"
      else
        printf "  %-15s installed (copy)\n" "$ext"
      fi
    else
      printf "  %-15s not installed\n" "$ext"
    fi
  done
  exit 0
fi

check_deps() {
  local check_list=("$@")
  if [[ ${#check_list[@]} -eq 0 ]]; then
    return 0
  fi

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
  for ext in "${check_list[@]}"; do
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

install_one() {
  local ext="$1"
  local use_copy="$2"
  local fname="${EXT_FILE[$ext]}"
  local src="$SRC_DIR/$fname"
  local dst="$DEST_DIR/$fname"
  rm -f "$dst"
  if [[ "$use_copy" -eq 1 ]]; then
    cp "$src" "$dst"
    echo "Installed $ext (copy -> $dst)"
  else
    ln -s "$src" "$dst"
    echo "Installed $ext (symlink -> $src)"
  fi
}

remove_one() {
  local ext="$1"
  local fname="${EXT_FILE[$ext]}"
  local dst="$DEST_DIR/$fname"
  if [[ -e "$dst" || -L "$dst" ]]; then
    rm -f "$dst"
    echo "Removed $ext ($dst)"
    return 0
  fi
  return 1
}

run_interactive() {
  if [[ ! -t 0 || ! -t 1 ]]; then
    echo "Error: --interactive requires a terminal (TTY)." >&2
    exit 1
  fi
  if ! command -v python3 >/dev/null 2>&1; then
    echo "Error: python3 is required for the interactive menu." >&2
    exit 1
  fi

  local tmp_in tmp_out
  tmp_in="$(mktemp)"
  tmp_out="$(mktemp)"
  trap 'rm -f "${tmp_in:-}" "${tmp_out:-}"' EXIT

  for spec in "${EXTENSION_SPECS[@]}"; do
    IFS='|' read -r _id _file _group _desc <<< "$spec"
    local _outdated=0
    if ext_is_outdated "$_id"; then
      _outdated=1
    fi
    printf '%s|%s|%s|%s|%s|%s\n' "$_id" "$_file" "$_group" "$(ext_status "$_id")" "$_outdated" "$_desc" >> "$tmp_in"
  done

  local rc=0
  TUI_INPUT="$tmp_in" \
  TUI_OUTPUT="$tmp_out" \
  TUI_DEST_DIR="$DEST_DIR" \
  TUI_USE_COPY="$USE_COPY" \
  python3 /dev/fd/3 3<<'PYEOF' || rc=$?
import json
import os
import select
import shutil
import signal
import sys
import termios
import tty

RESET = "\033[0m"
BOLD = "\033[1m"
DIM = "\033[2m"
REVERSE = "\033[7m"
RED = "\033[31m"
GREEN = "\033[32m"
YELLOW = "\033[33m"
CYAN = "\033[36m"

ALT_ON = "\033[?1049h"
ALT_OFF = "\033[?1049l"
CURSOR_HIDE = "\033[?25l"
CURSOR_SHOW = "\033[?25h"
HOME_CLEAR = "\033[H\033[J"


def load_items(path):
    items = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.rstrip("\n")
            if not line:
                continue
            ext_id, fname, group, status, outdated, desc = line.split("|", 5)
            items.append({
                "id": ext_id,
                "file": fname,
                "group": group,
                "status": status,  # "symlink" | "copy" | "none"
                "outdated": outdated == "1",
                "desc": desc,
            })
    return items


def read_key(fd):
    b = os.read(fd, 1)
    if not b:
        return "EOF"
    ch = b.decode("utf-8", errors="ignore")
    if ch == "\x1b":
        # Check if an escape sequence follows within 25ms
        r, _, _ = select.select([fd], [], [], 0.025)
        if not r:
            return "ESC"
        seq = os.read(fd, 1).decode("utf-8", errors="ignore")
        if seq in ("[", "O"):
            r2, _, _ = select.select([fd], [], [], 0.025)
            if not r2:
                return "ESC"
            code = os.read(fd, 1).decode("utf-8", errors="ignore")
            if code in ("1", "2", "3", "4", "5", "6", "7", "8"):
                # consume trailing ~ if present
                r3, _, _ = select.select([fd], [], [], 0.025)
                if r3:
                    os.read(fd, 1)
                if code in ("1", "7"):
                    return "HOME"
                if code in ("4", "8"):
                    return "END"
                if code == "5":
                    return "PGUP"
                if code == "6":
                    return "PGDN"
                return ""
            return {
                "A": "UP",
                "B": "DOWN",
                "H": "HOME",
                "F": "END",
            }.get(code, "")
        return "ESC"
    if ch in ("\r", "\n"):
        return "ENTER"
    if ch == "\x03":
        return "CTRL_C"
    if ch == " ":
        return "SPACE"
    return ch


def clip(text, width):
    if width <= 0:
        return ""
    if len(text) <= width:
        return text
    if width == 1:
        return "…"
    return text[: width - 1] + "…"


def compute_changes(items, selected, use_copy):
    target_mode = "copy" if use_copy else "symlink"
    to_install = []
    to_remove = []
    to_switch = []
    to_update = []
    for it in items:
        eid = it["id"]
        was_installed = it["status"] != "none"
        want = eid in selected
        if want and not was_installed:
            to_install.append(eid)
        elif not want and was_installed:
            to_remove.append(eid)
        elif want and was_installed and it["status"] != target_mode:
            to_switch.append(eid)
        elif want and was_installed and it["outdated"]:
            to_update.append(eid)
    return to_install, to_remove, to_switch, to_update


def render(items, selected, cursor, scroll_top, use_copy, dest_dir):
    size = shutil.get_terminal_size((90, 28))
    cols = max(40, size.columns)
    rows = max(12, size.lines)

    to_install, to_remove, to_switch, to_update = compute_changes(items, selected, use_copy)
    mode_label = "copy" if use_copy else "symlink"

    # Header (4 lines) + Footer (4 lines) = 8 reserved lines
    list_height = max(3, rows - 8)
    if cursor < scroll_top:
        scroll_top = cursor
    elif cursor >= scroll_top + list_height:
        scroll_top = cursor - list_height + 1
    scroll_top = max(0, min(scroll_top, max(0, len(items) - list_height)))

    out = [HOME_CLEAR]
    title = "Nautilus Extensions Pack — Interactive Installer"
    out.append(f"{BOLD}{CYAN}{clip(title, cols)}{RESET}\r\n")
    meta = f"Target: {dest_dir}   Mode: {mode_label} (press 'm' to switch)"
    out.append(f"{DIM}{clip(meta, cols)}{RESET}\r\n")
    out.append(f"{DIM}{'─' * min(cols, 100)}{RESET}\r\n")

    visible_slice = items[scroll_top : scroll_top + list_height]
    target_mode = "copy" if use_copy else "symlink"

    for offset, it in enumerate(visible_slice):
        idx = scroll_top + offset
        is_cur = idx == cursor
        eid = it["id"]
        want = eid in selected
        was_installed = it["status"] != "none"

        mark = "✓" if want else " "
        if want and not was_installed:
            badge_plain = "+ install"
            badge_col = f"{BOLD}{GREEN}{badge_plain}{RESET}"
        elif not want and was_installed:
            badge_plain = "- remove"
            badge_col = f"{BOLD}{RED}{badge_plain}{RESET}"
        elif want and was_installed and it["status"] != target_mode:
            badge_plain = f"~ -> {target_mode}"
            badge_col = f"{YELLOW}{badge_plain}{RESET}"
        elif want and was_installed and it["outdated"]:
            badge_plain = "~ update"
            badge_col = f"{BOLD}{YELLOW}{badge_plain}{RESET}"
        elif was_installed:
            badge_plain = f"installed ({it['status']})"
            badge_col = f"{GREEN}{badge_plain}{RESET}"
        else:
            badge_plain = "not installed"
            badge_col = f"{DIM}{badge_plain}{RESET}"

        prefix = "▸ " if is_cur else "  "
        name_col = f"{eid:<15}"
        badge_width = 20
        badge_pad = " " * max(0, badge_width - len(badge_plain))

        # Fixed columns: prefix(2) + "[✓] "(4) + name(15) + " "(1) + badge(20) + " "(1) = 43
        desc_space = cols - 43
        desc_text = it["desc"]
        if it["group"] == "optional" and "(optional)" not in desc_text.lower():
            desc_text = f"{desc_text} [optional]"

        if desc_space >= 12:
            desc_clipped = clip(desc_text, desc_space)
            if is_cur:
                line = (
                    f"{REVERSE}{prefix}[{mark}] {name_col} "
                    f"{badge_plain}{badge_pad} {desc_clipped}"
                    f"{' ' * max(0, desc_space - len(desc_clipped))}{RESET}"
                )
            else:
                box_col = f"{GREEN}[{mark}]{RESET}" if want else f"{DIM}[{mark}]{RESET}"
                name_fmt = f"{BOLD}{name_col}{RESET}" if want else name_col
                line = f"{prefix}{box_col} {name_fmt} {badge_col}{badge_pad} {DIM}{desc_clipped}{RESET}"
        else:
            plain = clip(f"{prefix}[{mark}] {name_col} {badge_plain}", cols)
            line = f"{REVERSE}{plain}{RESET}" if is_cur else plain

        out.append(line + "\r\n")

    # Pad unused list lines so footer stays anchored cleanly
    for _ in range(list_height - len(visible_slice)):
        out.append("\r\n")

    # Scroll indicator + detail line for highlighted item
    cur_item = items[cursor]
    out.append(f"{DIM}{'─' * min(cols, 100)}{RESET}\r\n")
    detail = f" {cur_item['id']}: {cur_item['desc']}"
    out.append(f"{clip(detail, cols)}\r\n")

    # Summary line
    parts = []
    if to_install:
        parts.append(f"{GREEN}+{len(to_install)} install{RESET}")
    if to_remove:
        parts.append(f"{RED}-{len(to_remove)} remove{RESET}")
    if to_switch:
        parts.append(f"{YELLOW}~{len(to_switch)} switch mode{RESET}")
    if to_update:
        parts.append(f"{YELLOW}~{len(to_update)} update{RESET}")
    change_str = ", ".join(parts) if parts else f"{DIM}no changes{RESET}"
    scroll_hint = ""
    if len(items) > list_height:
        scroll_hint = f"   ({cursor + 1}/{len(items)})"
    out.append(
        f" {BOLD}Selected:{RESET} {len(selected)}/{len(items)}{scroll_hint}"
        f"   {BOLD}Pending:{RESET} {change_str}\r\n"
    )

    keys = " ↑↓/jk Move  Space Toggle  a All  c Core  n None  r Reset  m Mode  Enter Apply  q Quit"
    out.append(f"{DIM}{clip(keys, cols)}{RESET}")

    sys.stdout.write("".join(out))
    sys.stdout.flush()
    return scroll_top


def main():
    items = load_items(os.environ["TUI_INPUT"])
    dest_dir = os.environ["TUI_DEST_DIR"]
    use_copy = os.environ.get("TUI_USE_COPY", "0") == "1"
    out_path = os.environ["TUI_OUTPUT"]

    initial_selected = {it["id"] for it in items if it["status"] != "none"}
    selected = set(initial_selected)
    cursor = 0
    scroll_top = 0

    fd = sys.stdin.fileno()
    old_attrs = termios.tcgetattr(fd)
    needs_redraw = [True]

    def on_winch(_sig, _frame):
        needs_redraw[0] = True

    old_winch = signal.signal(signal.SIGWINCH, on_winch)
    result = {"action": "cancel", "copy": use_copy, "selected": []}

    try:
        tty.setraw(fd)
        sys.stdout.write(ALT_ON + CURSOR_HIDE)
        sys.stdout.flush()

        while True:
            if needs_redraw[0]:
                scroll_top = render(items, selected, cursor, scroll_top, use_copy, dest_dir)
                needs_redraw[0] = False

            r, _, _ = select.select([fd], [], [], 0.2)
            if not r:
                continue

            key = read_key(fd)
            if not key:
                continue

            if key in ("UP", "k", "K"):
                cursor = (cursor - 1) % len(items)
                needs_redraw[0] = True
            elif key in ("DOWN", "j", "J"):
                cursor = (cursor + 1) % len(items)
                needs_redraw[0] = True
            elif key == "HOME":
                cursor = 0
                needs_redraw[0] = True
            elif key == "END":
                cursor = len(items) - 1
                needs_redraw[0] = True
            elif key == "PGUP":
                cursor = max(0, cursor - 5)
                needs_redraw[0] = True
            elif key == "PGDN":
                cursor = min(len(items) - 1, cursor + 5)
                needs_redraw[0] = True
            elif key == "SPACE":
                eid = items[cursor]["id"]
                if eid in selected:
                    selected.remove(eid)
                else:
                    selected.add(eid)
                needs_redraw[0] = True
            elif key in ("a", "A"):
                selected = {it["id"] for it in items}
                needs_redraw[0] = True
            elif key in ("c", "C"):
                selected = {it["id"] for it in items if it["group"] == "core"}
                needs_redraw[0] = True
            elif key in ("n", "N"):
                selected = set()
                needs_redraw[0] = True
            elif key in ("r", "R"):
                selected = set(initial_selected)
                needs_redraw[0] = True
            elif key in ("m", "M"):
                use_copy = not use_copy
                needs_redraw[0] = True
            elif key == "ENTER":
                result = {
                    "action": "apply",
                    "copy": use_copy,
                    "selected": [it["id"] for it in items if it["id"] in selected],
                }
                break
            elif key in ("q", "Q", "ESC", "CTRL_C", "EOF"):
                break
    finally:
        signal.signal(signal.SIGWINCH, old_winch)
        termios.tcsetattr(fd, termios.TCSADRAIN, old_attrs)
        sys.stdout.write(CURSOR_SHOW + ALT_OFF)
        sys.stdout.flush()

    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(result, f)


if __name__ == "__main__":
    main()
PYEOF

  if [[ "$rc" -ne 0 || ! -s "$tmp_out" ]]; then
    echo "Cancelled. No changes made."
    exit 0
  fi

  local action=""
  local new_copy=0
  local chosen=()
  while IFS= read -r line; do
    case "$line" in
      ACTION=*) action="${line#ACTION=}" ;;
      COPY=*)   new_copy="${line#COPY=}" ;;
      EXT=*)    chosen+=("${line#EXT=}") ;;
    esac
  done < <(python3 -c '
import json, sys
data = json.load(open(sys.argv[1], "r", encoding="utf-8"))
print("ACTION=" + str(data.get("action", "cancel")))
print("COPY=" + ("1" if data.get("copy") else "0"))
for e in data.get("selected", []):
    print("EXT=" + str(e))
' "$tmp_out")

  if [[ "$action" != "apply" ]]; then
    echo "Cancelled. No changes made."
    exit 0
  fi

  USE_COPY="$new_copy"
  local target_mode="symlink"
  [[ "$USE_COPY" -eq 1 ]] && target_mode="copy"

  declare -A WANT=()
  for ext in "${chosen[@]}"; do
    WANT["$ext"]=1
  done

  mkdir -p "$DEST_DIR"
  local changed=0
  for ext in "${ALL_EXTENSIONS[@]}"; do
    local st
    st="$(ext_status "$ext")"
    if [[ -n "${WANT[$ext]+x}" ]]; then
      if [[ "$st" != "$target_mode" ]] || ext_is_outdated "$ext"; then
        install_one "$ext" "$USE_COPY"
        changed=$((changed + 1))
      fi
    else
      if [[ "$st" != "none" ]]; then
        if remove_one "$ext"; then
          changed=$((changed + 1))
        fi
      fi
    fi
  done

  if [[ "$changed" -eq 0 ]]; then
    echo "No changes made."
    exit 0
  fi

  if [[ ${#chosen[@]} -gt 0 ]]; then
    check_deps "${chosen[@]}"
  fi

  if [[ "$DO_RESTART" -eq 1 ]]; then
    echo "Restarting Nautilus..."
    nautilus -q 2>/dev/null || true
  else
    echo ""
    local reply=""
    read -r -p "Restart GNOME Files now to apply changes? [Y/n] " reply || true
    case "${reply:-y}" in
      [Yy]|[Yy][Ee][Ss]|"")
        echo "Restarting Nautilus..."
        nautilus -q 2>/dev/null || true
        ;;
      *)
        echo "Run \`nautilus -q\` later to reload GNOME Files."
        ;;
    esac
  fi
}

if [[ "$MODE" == "interactive" ]]; then
  run_interactive
  exit 0
fi

if [[ "$MODE" == "update" ]]; then
  mkdir -p "$DEST_DIR"
  updated=0
  installed_list=()
  targets=("${SELECTED[@]}")
  if [[ ${#targets[@]} -eq 0 ]]; then
    targets=("${ALL_EXTENSIONS[@]}")
  fi
  for ext in "${targets[@]}"; do
    st="$(ext_status "$ext")"
    if [[ "$st" == "none" ]]; then
      continue
    fi
    installed_list+=("$ext")
    ext_copy=0
    [[ "$st" == "copy" ]] && ext_copy=1
    if [[ "$USE_COPY" -eq 1 ]]; then
      ext_copy=1
    fi
    if [[ "$st" != "$( [[ "$ext_copy" -eq 1 ]] && echo copy || echo symlink )" ]] || ext_is_outdated "$ext"; then
      install_one "$ext" "$ext_copy"
      updated=$((updated + 1))
    fi
  done
  if [[ ${#installed_list[@]} -eq 0 ]]; then
    echo "No extensions currently installed."
  elif [[ "$updated" -eq 0 ]]; then
    echo "All ${#installed_list[@]} installed extensions are already up to date."
  else
    check_deps "${installed_list[@]}"
  fi
  if [[ "$DO_RESTART" -eq 1 && "$updated" -gt 0 ]]; then
    echo "Restarting Nautilus..."
    nautilus -q 2>/dev/null || true
  elif [[ "$updated" -gt 0 ]]; then
    echo ""
    echo "Run \`nautilus -q\` to reload GNOME Files."
  fi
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
  if [[ "$MODE" == "uninstall" ]]; then
    if ! remove_one "$ext"; then
      echo "Skipped $ext (not installed)"
    fi
  else
    install_one "$ext" "$USE_COPY"
  fi
done

if [[ "$MODE" == "install" ]]; then
  check_deps "${SELECTED[@]}"
fi

if [[ "$DO_RESTART" -eq 1 ]]; then
  echo "Restarting Nautilus..."
  nautilus -q 2>/dev/null || true
else
  echo ""
  echo "Run \`nautilus -q\` to reload GNOME Files."
fi
