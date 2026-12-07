# Nautilus Extensions Pack

A collection of 6 independent `nautilus-python` extensions that bring Dolphin- and Finder-style productivity features to **GNOME Files (Nautilus 50–51, GTK4 / libadwaita)**:

- **Terminal Panel (`F4`)** — embedded bottom VTE terminal with bidirectional folder sync
- **Preview Panel (`F11`)** — right-side live preview & metadata pane (images, PDFs, syntax-highlighted code, media, folders)
- **Status Bar** — fixed bottom bar with selection summary, disk free space meter, hidden files toggle, and zoom slider
- **Folder Size** — optional *Folder Size* column in List View + Sushi-styled *Calculate Exact Size* dialog
- **Folder View Memory** — per-folder view mode (grid/list) and icon size memory
- **Git Column** *(optional)* — *Git* status column in List View + *Show Git Changes* diff action, toggleable on/off from the View Options menu

All extensions are self-contained single-file Python scripts, coexist cleanly in the same window, integrate their toggles natively into Nautilus's **View Options (`▾`)** menu, and follow system language (**English, Italian, French, German, Spanish**) and locale formatting automatically.

![Workspace overview with Preview Panel, Terminal Panel, and Status Bar](assets/workspace-panels.png)

## Extensions Overview

| Extension | File | Trigger / Location | API |
|---|---|---|---|
| **Terminal Panel** | [`nautilus_terminal.py`](extensions/nautilus_terminal.py) | `F4` or View Options → *Terminal Panel* | GTK4 internal hooks |
| **Preview Panel** | [`nautilus_preview_panel.py`](extensions/nautilus_preview_panel.py) | `F11` or View Options → *Preview Panel* | GTK4 internal hooks |
| **Status Bar** | [`nautilus_statusbar.py`](extensions/nautilus_statusbar.py) | View Options → *Status Bar* | GTK4 internal hooks |
| **Folder Size** | [`nautilus_folder_size.py`](extensions/nautilus_folder_size.py) | List View column + folder context menu | 100% official `Nautilus 4.1` |
| **Folder View** | [`nautilus_folder_view.py`](extensions/nautilus_folder_view.py) | Folder background context menu | GTK4 internal hooks |
| **Git Column** | [`nautilus_git_column.py`](extensions/nautilus_git_column.py) | List View column + View Options → *Git Status* | `Nautilus 4.1` + View Options toggle |

---

## Feature Highlights

### 1. Terminal Panel (`terminal`)
- Starts closed by default (zero startup overhead; shell spawns lazily on open) and remembers its visibility, height, and layout across sessions in `~/.config/nautilus-terminal/config.json`.
- **Per-folder auto-open pin (📌)** in the panel header: pin a folder (e.g. `~/Development`) so the terminal automatically opens whenever you enter it or any of its subfolders, and auto-hides when you leave (without killing the running shell).
- **Bidirectional sync**: navigating in Nautilus runs `cd` in the terminal only when the shell is idle (via `tcgetpgrp`, never interrupting `vim`, `ssh`, or builds); running `cd` in the terminal navigates the active Nautilus tab via VTE OSC 7 (remote SSH hosts are ignored).
- **Live-switchable layout**: dock under the file area only (default) or full-width like Dolphin, without closing the running shell.
- Supports drag & drop of files/folders (inserts shell-quoted paths), system dark/light theme & monospace font, and remembers height/layout in `~/.config/nautilus-terminal/config.json`.

### 2. Preview Panel (`preview-panel`)
- Embedded inside the file area next to `AdwTabView` (leaves window controls, headerbar dragging, and sidebar untouched).
- **Live asynchronous previews**:
  - **Images** (PNG, JPEG, WebP, SVG, AVIF, HEIC, GIF…) via Glycin / `Gdk.Texture` with pixel dimensions;
  - **PDF** rendering with inline `‹ Page X / N ›` navigation (`Poppler`);
  - **Code & text** with syntax highlighting (`GtkSourceView 5`, automatic `Adwaita` / `Adwaita-dark` scheme);
  - **Audio & video** with GNOME thumbnails + duration, resolution, and codecs (`GstPbutils`);
  - **Folders** with live incrementing size & item count, preview of first 8 entries, custom folder icons (`metadata::custom-icon` `.svg`/`.png`), and an inline **Calculate exact size / Stop** button for large folders;
- Includes metadata (size, type, modified/created dates, permissions, symlink target), remembers visibility and width in `~/.config/nautilus-preview-panel/config.json`, **per-folder auto-open pin (📌)** (with subfolder inheritance, e.g. `~/Pictures`), plus **Open** and **Copy Path** actions.

### 3. Status Bar (`statusbar`)
- Mounted natively via `AdwToolbarView.add_bottom_bar()` (no widget reparenting).
- Live item/selection count and total size, volume free space with color-coded usage bar (warning ≥ 85%, critical ≥ 95%), hidden files toggle, and bidirectional zoom slider (5 steps in Grid View, 3 steps in List View).

### 4. Folder Size (`folder-size`)
- **100% official `Nautilus 4.1` API** (`ColumnProvider`, `InfoProvider`, `MenuProvider`).
- Optional **Folder Size** column with cooperative non-blocking incremental scanning (`GLib.idle_add` + chunked `os.scandir`), same-filesystem boundary (`st_dev`), hardlink deduplication (`st_ino`), fast budget cap (`> X GB` on huge trees), and `mtime` + TTL cache.
- Right-click **Calculate Exact Size** opens a compact window styled after GNOME Sushi with live incrementing size/items, custom folder icons, top 5 largest entries, fullscreen toggle (`F` / `F11`), and quick close (`Esc` / `Space`).

<p align="center">
  <img src="assets/exact-size-dialog.png" alt="Calculate Exact Size dialog" width="380">
</p>

### 5. Folder View Memory (`folder-view`)
- Remembers **view mode (grid/list) and icon size** per folder using GVFS metadata (`metadata::folder-view`).
- Right-click background → **Remember View for This Folder** / **Forget View for This Folder**.
- Keeps global Nautilus defaults untouched so unremembered folders keep their normal default view.

### 6. Git Column (`git-column`, optional)
- Optional **Git** column in List View showing repository branch, ahead/behind arrows, change count on repo roots, and file status (`Modified`, `Staged`, `Added`, `Deleted`, `Renamed`, `Untracked`, `Conflict`, `Changes`).
- Async `git status --porcelain=v1 -z --branch` with `.git` directory monitoring and FUSE mount skip.
- Context menu **Show Git Changes** opens a diff against `HEAD` (VS Code `code --diff` with `meld` fallback for files; `git difftool --dir-diff --tool=meld` for folders).
- **Toggleable from View Options → *Git Status***: disabling it cancels monitors/caches immediately and incurs zero overhead.

---

## Requirements

Tested on **Fedora 45** (**GNOME Files / Nautilus 51.1**) and **Ubuntu 26.04** (**GNOME Files / Nautilus 50.2**) with **`nautilus-python` 4.1.0**.

### Fedora
Core packages:
```bash
sudo dnf install nautilus-python python3-gobject gtk4 libadwaita
```

Optional packages depending on which extensions you enable:
- **Terminal Panel**: `vte291-gtk4` (`Vte 3.91`), VTE shell integration (`/etc/profile.d/vte.sh`, preinstalled on Fedora)
- **Preview Panel**: `poppler-glib`, `gtksourceview5`, `glycin-libs`, `glycin-gtk4-libs`, `gnome-desktop4`, `gstreamer1-plugins-base`
- **Git Column**: `git`, and optionally `meld` or VS Code (`code`) for *Show Git Changes*

### Ubuntu / Debian
Core packages (plus VTE for Terminal Panel):
```bash
sudo apt install python3-nautilus python3-gi gir1.2-vte-3.91
```

Optional packages for **Preview Panel** & **Git Column**:
```bash
sudo apt install python3-gi-cairo gir1.2-poppler-0.18 gir1.2-gtksource-5 gir1.2-gnomedesktop-4.0 gir1.2-gst-plugins-base-1.0 git meld
```

> **Note (Terminal → Nautilus sync on Ubuntu/Debian):** if running `cd` in the embedded terminal does not navigate Nautilus automatically, make sure VTE shell integration is sourced in `~/.bashrc` (e.g. `source /etc/profile.d/vte-2.91.sh`).

---

## Installation

Clone the repository and run `./install.sh`:

```bash
git clone https://github.com/ihpled/nautilus-extensions-pack.git
cd nautilus-extensions-pack

# Install the 5 core extensions (symlinks into ~/.local/share/nautilus-python/extensions/)
./install.sh --restart

# Or install all 6 extensions, including git-column
./install.sh --all --restart

# Or install only specific extensions
./install.sh terminal preview-panel statusbar --restart
```

Useful installer options:
- `./install.sh --list` — show which extensions are installed
- `./install.sh --copy` — copy files instead of symlinking
- `./install.sh --uninstall [names...]` — remove selected extensions (or all from this pack)

Debug logging is available per extension via environment variables (`NT_DEBUG=1`, `NPP_DEBUG=1`, `NSB_DEBUG=1`, `NFS_DEBUG=1`, `NFV_DEBUG=1`).

---

## Running Tests

```bash
python3 -m unittest discover -v -s tests
```

---

## Compatibility & Maintenance

- **Nautilus internals**: `folder-size` uses only the official `Nautilus 4.1` extension API. The other UI extensions hook into internal GTK4/libadwaita widget types, properties, and actions of **Nautilus 50–51** (since `nautilus-python` does not expose public APIs for panels, status bars, or per-folder view switching). Every internal call is guarded so an incompatible future Nautilus release degrades safely without crashing Files.
- **Maintenance status**: This is a personal collection of extensions built for my own Fedora / GNOME setup and shared **as-is**. Updates happen on a best-effort basis when I need them (for example on Fedora/Nautilus upgrades), not on a fixed schedule. Forks and adaptations for other Nautilus versions or distributions are welcome.

## License

[GNU General Public License v3.0](LICENSE)
