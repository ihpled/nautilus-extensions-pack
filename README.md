# Nautilus Extensions Pack

A collection of 15 independent `nautilus-python` extensions that bring Dolphin- and Finder-style productivity features to **GNOME Files (Nautilus 50–51, GTK4 / libadwaita)**:

- **Split View (`F3`)** — Dolphin-style per-tab dual-pane split view (horizontal or vertical) with clickable per-pane breadcrumbs, `F6` pane switching, swap/sync/compare panes, copy/move to other pane, and native drag & drop
- **Terminal Panel (`F4` / `Shift+F4`)** — embedded multi-tab bottom VTE terminal with silent in-place folder sync, maximize, scrollback search (`Ctrl+Shift+F`), clickable URLs (`Ctrl+Click`), and live session handoff to Ghostty or another external terminal
- **Preview Panel (`F11`)** — right-side live preview & metadata pane (images, embedded Papers PDF viewer, hybrid Office documents, native rendered Markdown, syntax-highlighted code, formatted JSON/CSV, `.zip`/`.7z`/`.rar`/`.tar.*` archives, media, folders, plus configurable async remote/FUSE previews)
- **Status Bar** — fixed bottom bar with selection summary, disk free space meter, hidden files toggle, and zoom slider
- **Filter Bar (`Ctrl+I`)** — Dolphin-style instant bottom filter bar for the current folder (substring, glob `*.pdf`, regex, keep folders, sticky lock)
- **Bulk Rename** — dedicated GTK4/Adwaita batch rename window with regex, counters, case transforms, EXIF/created/modified dates, and live Before/After preview
- **Checksums** — Dolphin-style single-pass asynchronous hash calculator (`SHA-256`, `SHA-512`, `SHA-1`, `MD5`, `BLAKE2b`) with one-click copy and live paste-to-verify matching
- **Compare** — visual diff for files and folders (*Select for Compare* → *Compare with…*, or direct 2-/3-way diff in Meld / VS Code)
- **Color Tags** — macOS Finder-style colored tags (🔴🟠🟡🟢🔵🟣⚪) stored in GVFS metadata with a *Tags* column in List View
- **Context Menu Organizer** — reorder context menu items (including third-party extensions) and hide advanced entries behind `Shift + Right-click`, configured via a dedicated GTK4/Adwaita window
- **Custom Actions** — define custom context menu commands (inspired by `actions-for-nautilus`) with placeholders (`%f`, `%F`, `%d`, `%b`, …), MIME/extension/pattern rules, nested submenus, terminal execution, and a native GTK4/Adwaita editor
- **Folder Size** — inline folder size directly inside the native *Size* column (`98.8 MB (13)`) + Sushi-styled *Calculate Exact Size* dialog
- **Folder View Memory** — per-folder view mode (grid/list) and icon size memory
- **Git Column** *(optional)* — dynamic *Git* status column in List View + *Show Git Changes* diff action, controlled via Nautilus's *Visible Columns*
- **Paste as Symlink** *(optional)* — paste copied files/folders (`Ctrl+C`) into any folder as absolute or relative symbolic links keeping their original name

All extensions are self-contained single-file Python scripts, coexist cleanly in the same window, integrate their toggles and settings natively into Nautilus's **View Options (`▾`)** menu, and follow system language (**English, Italian, French, German, Spanish**) and locale formatting automatically.

![Workspace overview with Split View, Preview Panel, Terminal Panel, Status Bar, Filter Bar, inline Folder Size, Git, and Color Tags](assets/workspace-panels.png)

## Extensions Overview

| Extension | File | Trigger / Location | API |
|---|---|---|---|
| **Split View** | [`nautilus_split_view.py`](extensions/nautilus_split_view.py) | `F3`, `F6`, View Options → *Split View*, folder context menu | GTK4 internal hooks |
| **Terminal Panel** | [`nautilus_terminal.py`](extensions/nautilus_terminal.py) | `F4` or View Options → *Terminal Panel* | GTK4 internal hooks |
| **Preview Panel** | [`nautilus_preview_panel.py`](extensions/nautilus_preview_panel.py) | `F11` or View Options → *Preview Panel* | GTK4 internal hooks |
| **Status Bar** | [`nautilus_statusbar.py`](extensions/nautilus_statusbar.py) | View Options → *Status Bar* | GTK4 internal hooks |
| **Filter Bar** | [`nautilus_filter_bar.py`](extensions/nautilus_filter_bar.py) | `Ctrl+I` or View Options → *Filter Bar* | GTK4 internal hooks |
| **Bulk Rename** | [`nautilus_bulk_rename.py`](extensions/nautilus_bulk_rename.py) | Context menu on 2+ selected items | 100% official `Nautilus 4.1` |
| **Checksums** | [`nautilus_checksums.py`](extensions/nautilus_checksums.py) | Context menu on a local file | 100% official `Nautilus 4.1` |
| **Compare** | [`nautilus_compare.py`](extensions/nautilus_compare.py) | Context menu on 1–3 files/folders | 100% official `Nautilus 4.1` |
| **Color Tags** | [`nautilus_color_tags.py`](extensions/nautilus_color_tags.py) | Context menu + dynamic List View *Tags* column | `Nautilus 4.1` + GTK4 column hook |
| **Context Menu** | [`nautilus_context_menu.py`](extensions/nautilus_context_menu.py) | `Shift + Right-click` & View Options → *Context Menu…* | GTK4 internal hooks |
| **Custom Actions** | [`nautilus_custom_actions.py`](extensions/nautilus_custom_actions.py) | Context menu & View Options → *Custom Actions…* | `Nautilus 4.1` + View Options link |
| **Folder Size** | [`nautilus_folder_size.py`](extensions/nautilus_folder_size.py) | Inline in List View *Size* column + folder context menu | `Nautilus 4.1` + GTK4 column hook |
| **Folder View** | [`nautilus_folder_view.py`](extensions/nautilus_folder_view.py) | Folder background context menu | GTK4 internal hooks |
| **Git Column** | [`nautilus_git_column.py`](extensions/nautilus_git_column.py) | Dynamic List View *Git* column + context menu | `Nautilus 4.1` + GTK4 column hook |
| **Paste as Symlink** | [`nautilus_symlink.py`](extensions/nautilus_symlink.py) | Folder background context menu (after `Ctrl+C`) | 100% official `Nautilus 4.1` |

---

## Feature Highlights

### 1. Split View (`split-view`)
- Press **`F3`** (or toggle **View Options (`▾`) → *Split View***) to split the **current tab** into two live, independent `NautilusWindowSlot` panes — horizontal side-by-side or vertical top/bottom (live-switchable, orientation and split ratio persisted in `~/.config/nautilus-split-view/config.json`).
- **Dolphin-style per-tab integration**: each tab keeps its own independent split state (folder, history, scroll position, selection, and active pane preserved in a `Gtk.Stack` as you switch tabs); switching to a non-split tab hides the split pane and restores normal sidebar width automatically, and closing or detaching a tab cleans up its secondary pane cleanly.
- **Seamless active-pane sync**: click anywhere in a pane or press **`F6`** to switch focus; Nautilus's top toolbar, pathbar, `Ctrl+L` location entry, `Ctrl+F` search, sidebar, and all other pack extensions (Terminal Panel, Preview Panel, Status Bar, Filter Bar) automatically follow the active pane, while managed shortcuts (`Alt+Up`, `F5`, `Ctrl+1/2`, `Ctrl+H`, zoom…) are isolated so they always target only the active pane of the active tab.
- **Per-pane compact header**: clear accent highlight on the active pane, clickable breadcrumb trail, **Sync folder to other pane** (`→`/`←`), **Swap panes** (`⇄`), **Compare both panes** (launches Meld / KDiff3 / Kompare / Beyond Compare), **Horizontal/Vertical split** toggle, and **Close** (`×`, or `Ctrl+W` when the secondary pane is active).
- **Native drag & drop & pane transfer actions**: drag files/folders directly between panes (including into subfolders), or right-click any selection → **Copy to Other Pane** / **Move to Other Pane** (async with safe collision auto-rename), plus **Open in Split View** / **Open in Other Pane** on folders and **Compare Panes** on folder background.
- **Resizable & responsive sidebar**: drag the right edge of Nautilus's sidebar (`col-resize` handle, double-click to reset) to customize its width (saved separately for normal view and horizontal Split View); in horizontal Split View the sidebar also narrows automatically to give both panes more breathing room.

### 2. Terminal Panel (`terminal`)
- Starts closed by default (zero startup overhead; shell spawns lazily on open) and remembers its visibility, height, and layout across sessions in `~/.config/nautilus-terminal/config.json`.
- **Per-folder auto-open pin (📌)** in the panel header: pin a folder (e.g. `~/Development`) so the terminal automatically opens whenever you enter it or any of its subfolders, and auto-hides when you leave (without killing the running shell).
- **Bidirectional sync**: navigating in Nautilus updates the terminal working directory only when the shell is idle (via `tcgetpgrp`, never interrupting `vim`, `ssh`, or builds) — **silently in-place** on Bash, Zsh, and Fish (no `cd` spam, no history pollution, preserves previous output and half-typed commands, with an optional **Hide automatic `cd` commands** toggle in the terminal right-click menu to fall back to classic `cd`); running `cd` in the terminal navigates the active Nautilus tab via VTE OSC 7 (remote SSH hosts are ignored).
- **Multiple terminal tabs (`Ctrl+Shift+T`)**: open additional terminal tabs via `Ctrl+Shift+T`, the `+` header button, or the right-click menu — compact inline tab pills appear in the terminal header with zero extra vertical height, switchable with `Ctrl+PgUp` / `Ctrl+PgDn` and closable with `Ctrl+Shift+W`, middle-click, or `exit`; only the active terminal tab syncs with Nautilus so background processes stay undisturbed.
- **Maximize (`Shift+F4`) & live-switchable layout**: press **`Shift+F4`** (also opens directly maximized when closed) or click the header **Maximize (`↑`/`↓`)** button to expand the terminal over the entire file area while keeping the headerbar, tabs, and sidebar visible (auto-restores on tab switch, Split View, or Preview Panel while staying maximized on sidebar/pathbar navigation); switch live between docking under the file area (default) or full-width like Dolphin from the right-click menu without closing running shells.
- **Scrollback search (`Ctrl+Shift+F`) & clickable URLs (`Ctrl+Click`)**: compact inline search bar with match case (`Aa`), regex (`.*`), and `Enter`/`Shift+Enter` navigation across VTE scrollback; `Ctrl+Click` (or right-click → *Open Link* / *Copy Link*) on `http(s)://`, `ftp://`, `file://`, and OSC 8 hyperlinks.
- **Detach live session to Ghostty (or external terminal)**: click the header detach button (or right-click → *Detach to Ghostty*) to hand off the **running session** — including previous commands, colored scrollback output, working directory, environment variables, and active processes — to Ghostty (auto-detected first, or configurable via `"external_terminal"` in `~/.config/nautilus-terminal/config.json`: `"auto"`, `"ghostty"`, `"ptyxis"`, `"kgx"`, `"kitty"`, `"wezterm"`, `"alacritty"`, `"konsole"`, …) via a lightweight zero-dependency PTY proxy, then closes the Nautilus panel automatically.
- Supports drag & drop of files/folders (inserts shell-quoted paths), optional **Copy/Paste with `Ctrl+C` / `Ctrl+V`** (from the terminal right-click menu; `Ctrl+C` copies when text is selected and sends `SIGINT` otherwise), and system dark/light theme & monospace font.

### 3. Preview Panel (`preview-panel`)
- Embedded inside the file area next to `AdwTabView` (leaves window controls, headerbar dragging, and sidebar untouched).
- **Live asynchronous previews**:
  - **Images** (PNG, JPEG, WebP, SVG, AVIF, HEIC, GIF…) via Glycin / `Gdk.Texture` with pixel dimensions;
  - **PDFs** in Papers' embedded GTK viewer (selectable text, clickable links, centered `− Fit ▾ +` zoom dropdown with *Fit to width* and `50%`–`200%` presets at 96 DPI, and `‹ Page X / N ›` navigation), with Poppler/Cairo fallback for local files;
  - **Office documents** (`.docx`, `.xlsx`, `.pptx`, `.odt`, `.ods`, `.odp`, `.doc`, `.xls`, `.ppt`, `.rtf`) — hybrid preview: instant pure-Python metadata (pages/slides/sheets/words, title, author), embedded thumbnail, and text/table fallback, upgraded asynchronously to full PDF rendering via LibreOffice (`soffice`) with an LRU disk cache in `~/.cache/nautilus-preview-panel/office/` (toggleable via `⚙` → *Office PDF previews* / `office_pdf_previews`);
  - **Markdown** (`.md`, `.markdown`, `.mdown`, `.mkd`) — native zero-dependency GTK4 rich-text preview (headings, bold/italic/strikethrough, inline & fenced code blocks, blockquotes & GitHub alerts, checklists, aligned tables, clickable links, local inline images, and YAML frontmatter metadata) with a live **Preview | Source** toggle to switch to syntax-highlighted source;
  - **Code, JSON, CSV & text** with syntax highlighting (`GtkSourceView 5`, automatic `Adwaita` / `Adwaita-dark` scheme), automatic pretty-printing for minified `.json` files, and aligned column tables for `.csv`/`.tsv`;
  - **Archives** (`.zip`, `.7z`, `.rar`, `.tar`, `.tar.gz`/`.tgz`, `.tar.bz2`, `.tar.xz`, `.tar.zst`) — inspects entries, item counts, uncompressed size, and compression ratio without extracting (pure Python for `.zip`/`.tar.*`, `libarchive` for `.7z`/`.rar`, and fast bounded streaming for compressed tarballs > 100 MB);
  - **Audio & video** with GNOME thumbnails + duration, resolution, and codecs (`GstPbutils`);
  - **Folders** with live incrementing size & item count, preview of first 8 entries, custom folder icons (`metadata::custom-icon` `.svg`/`.png`), and an inline **Calculate exact size / Stop** button for large folders;
  - **Configurable remote/FUSE previews** (gear menu `⚙` in the panel header or `~/.config/nautilus-preview-panel/config.json`): toggle remote previews on/off and set a max file size (`2 / 5 / 10 / 25 / 50 MB`, default `10 MB`) for async cancellable GIO/Papers loading of remote PDFs, Office documents, images, text/code/JSON/CSV, and archives (files above the limit or when disabled remain thumbnail-only);
- Includes metadata (size, type, modified/created dates, permissions, symlink target), remembers visibility, width, auto-open folders, remote preview limits (`remote_previews`, `remote_preview_max_mb`), and Office PDF rendering (`office_pdf_previews`) in `~/.config/nautilus-preview-panel/config.json`, **per-folder auto-open pin (📌)** (with subfolder inheritance, e.g. `~/Pictures`), plus **Open** and **Copy Path** actions.

### 4. Status Bar (`statusbar`)
- Mounted natively via `AdwToolbarView.add_bottom_bar()` (no widget reparenting) and remembers visibility in `~/.config/nautilus-statusbar/config.json`.
- Live item/selection count and total size, volume free space with color-coded usage bar (warning ≥ 85%, critical ≥ 95%), hidden files toggle, and bidirectional zoom slider (5 steps in Grid View, 3 steps in List View).
- Automatically hides Nautilus's duplicate bottom-right floating status pill while active (keeping loading spinners and stop buttons visible) and mirrors folder item counts into the Status Bar.

### 5. Filter Bar (`filter-bar`)
- Press **`Ctrl+I`** (or toggle **View Options → *Filter Bar***) to filter items in the **current folder only** in-place without switching views or launching recursive search (`Ctrl+F`).
- Supports plain substring matching, wildcards (`*.pdf`, `*.jpg; *.png`, `img_??.png`), and regular expressions (`.*`), plus match case (`Aa`), **Always show folders**, **Lock filter across folders**, and a live match counter.
- **Optional Color Tags integration**: if `color-tags` is also installed, a color tag filter button automatically appears in the bar (combinable with text/glob/regex filters and works in both Grid View and List View); if `color-tags` is not installed, the button stays hidden with zero overhead.
- Uses Nautilus's native `NautilusWindowSlot:filter` (`GtkFilterListModel`) property — zero overhead when closed or empty, independent state per tab / Split View pane, remembers toggle options in `~/.config/nautilus-filter-bar/config.json`, and automatically clears when entering recursive search (`Ctrl+F`) or changing folders (unless locked).

### 6. Bulk Rename (`bulk-rename`)
- **100% official `Nautilus 4.1` API** (`MenuProvider`) — right-click 2 or more local files/folders → **Bulk Rename…**.
- Dedicated GTK4/Adwaita window with composable rules and live virtualized **Before / After** preview:
  - **Find & Replace** with regex (`.*` + capture groups `\1`), case sensitivity (`Aa`), first-match-only, and scope selection (Name only / Extension only / Full filename);
  - **Prefix, Suffix & Numbering** (append, prepend, or replace name with start, step, zero-padding, separator) plus dynamic template tokens (`{n}`, `{n:03d}`, `{name}`, `{ext}`, `{parent}`, `{created}`, `{mtime}`, `{exif}`);
  - **EXIF / Created / Modified Date** insertion (EXIF via `GExiv2` → `Pillow` → built-in pure-Python JPEG/EXIF parser loaded asynchronously in the background; real file creation time via GLib/Linux `statx` `time::created` with `mtime` fallback);
  - **Case & Cleanup** (`lowercase`, `UPPERCASE`, `Title Case`, `Sentence case`, `snake_case`, `kebab-case`, extension case, trim & collapse spaces);
  - Natural sorting (`img2` before `img10`), per-item include/exclude checkboxes, live conflict detection, and safe **two-phase rename** (handles cycles like `a → b, b → a` and case-only renames) with automatic rollback on error.

### 7. Checksums (`checksums`)
- **100% official `Nautilus 4.1` API** (`MenuProvider`) with zero external dependencies (uses Python stdlib `hashlib`).
- Right-click any local file → **Checksums…** to open a compact GTK4/Adwaita window computing **SHA-256, SHA-512, SHA-1, MD5, and BLAKE2b** in a **single streaming pass** with live progress bar and cancellation for large ISOs.
- One-click **Copy** button per algorithm with toast feedback, plus a live **Verify** entry (paste a raw hex digest, GNU `sha256sum` line, or BSD tag line — auto-detects the algorithm by length and highlights matches in green or mismatches in red).

### 8. Compare (`compare`)
- **100% official `Nautilus 4.1` API** (`MenuProvider`).
- Right-click 2 or 3 files (or 2–3 folders) → **Compare** / **Compare (3-way)**, or right-click 1 item → **Select for Compare** and then right-click another item of the same kind → **Compare with “name”**.
- Automatically selects the best installed visual diff tool (Meld, VS Code `code --diff`, VSCodium, KDiff3, Diffuse, Beyond Compare, Kompare); optional preferred tool in `~/.config/nautilus-compare/config.json` (`{"tool": "code"}`).

### 9. Color Tags (`color-tags`)
- Uses `Nautilus 4.1` (`MenuProvider`, `ColumnProvider`, `InfoProvider`) + a GTK4 column visibility hook for dynamic per-pane display.
- macOS Finder-style multi-tag submenu (**Color Tags**) with 7 colors (🔴 Red, 🟠 Orange, 🟡 Yellow, 🟢 Green, 🔵 Blue, 🟣 Purple, ⚪ Gray) and **Clear All Tags**, supporting single and batch selection.
- Stored locally in GVFS metadata (`metadata::color-tags`) and displayed in a dynamic **Tags** column in List View that automatically appears per tab / Split View pane only when at least one visible item has a tag (and updates live as tags are added or removed); unchecking **Tags** in Nautilus's *Visible Columns* disables the extension with zero overhead; custom tag names can be set in `~/.config/nautilus-color-tags/config.json` (`{"labels": {"red": "Urgent"}}`).

### 10. Context Menu Organizer (`context-menu`)
- Keeps the default right-click menu (and the pathbar ellipsis menu `⋮`) lean by hiding advanced actions behind **`Shift + Right-click`** / **`Shift + Click`** (or `Alt` / `Ctrl`), while letting you choose the exact **order** of extension items (including third-party extensions) and optionally native Nautilus items.
- Open **View Options (`▾`) → *Context Menu…*** for a dedicated GTK4/Adwaita configuration window: inspect the exact **Last menu** you just opened (or **All discovered** with File/Folder/Multi/Background badges), drag & drop items to reorder (with automatic edge scrolling), insert self-cleaning **Separators**, route selected items directly into Nautilus's native **`Open ›`** submenu (or an automatic `Open ›` submenu on folder backgrounds), mark each item as **Always**, **Shift only**, or **Hidden**, and choose whether `Shift + Right-click` reveals advanced items **inline** or inside an **Advanced** submenu.
- Automatically discovers every installed menu item the first time you right-click a file or folder and stores preferences in `~/.config/nautilus-context-menu/config.json`.

### 11. Custom Actions (`custom-actions`)
- Create your own right-click menu commands for files, folders, and folder background — inspired by `actions-for-nautilus`, built natively in GTK4/libadwaita and using the official `Nautilus 4.1` `MenuProvider` API.
- Open **View Options (`▾`) → *Custom Actions…*** (or run `python3 extensions/nautilus_custom_actions.py` standalone) to add, edit, duplicate, enable/disable, drag & drop reorder, and import/export JSON actions, or start from ready-made templates; includes a built-in multi-line **GtkSourceView 5** script editor (syntax highlighting, line numbers, auto-indent, `Tab`/`Shift+Tab` block indent, Adwaita light/dark theme) plus an **Open in Editor…** button with live reload on save.
- Supports safe POSIX-quoted placeholders (`%f`, `%F`, `%n`, `%N`, `%b`, `%e`, `%d`, `%u`, `%U`, `%c`), `#!/usr/bin/env bash` shebang detection, direct argv mode (no shell), per-item execution (`for_each`), system terminal execution with *Keep open after exit*, nested submenus (`Tools / Images`), and visibility filters by context, selection count, MIME type (wildcards & `!` negation), extension (including exact filenames like `=Makefile`), filename glob/regex (`re:...`), local-only, and read-only items.
- Stored in `~/.config/nautilus-custom-actions/config.json` (auto-reloaded on change); integrates seamlessly with `context-menu` so custom actions can also be reordered or placed behind `Shift + Right-click`.

### 12. Folder Size (`folder-size`)
- **Inline inside the native *Size* column**: displays local folder sizes directly alongside item counts (e.g. `98.8 MB (13)`) without taking up an extra column — ideal for Split View — and sorts folders by real byte size when sorting by *Size* (respecting *Sort Folders Before Files*).
- Scans only visible rows on demand with cooperative non-blocking incremental scanning (`GLib.idle_add` + chunked `os.scandir`), zero work when *Size* is hidden or in Grid View, same-filesystem boundary (`st_dev`), hardlink deduplication (`st_ino`), fast budget cap (`> X GB (N)` on huge trees), FUSE/autofs/network skip, and `mtime` + TTL cache.
- Right-click **Calculate Exact Size** opens a compact window styled after GNOME Sushi with live incrementing size/items, custom folder icons, top 5 largest entries, fullscreen toggle (`F` / `F11`), quick close (`Esc` / `Space`), and live update of the *Size* cell upon completion.

<p align="center">
  <img src="assets/exact-size-dialog.png" alt="Calculate Exact Size dialog" width="380">
</p>

### 13. Folder View Memory (`folder-view`)
- Remembers **view mode (grid/list) and icon size** per folder using GVFS metadata (`metadata::folder-view`), including independent tracking for both panes in **Split View**.
- Right-click background → **Remember View for This Folder** / **Forget View for This Folder**; once remembered, any subsequent view or zoom change in that folder is saved automatically.
- Keeps global Nautilus defaults untouched so unremembered folders keep their normal default view.

### 14. Git Column (`git-column`, optional)
- Dynamic, compact **Git** column in List View showing repository branch, ahead/behind arrows, and change count on repo roots (`main ✓`, `main ↑7 *8`), plus VS Code-style file status badges (`M`, `A`, `D`, `R`, `S`, `?`, `!`, and `•` on dirty subfolders) — automatically shown per tab / Split View pane only inside a repository or in folders containing at least one Git repository (including expanded tree-view folders).
- Async `git status --porcelain=v1 -z --branch` with `.git` directory monitoring and FUSE mount skip.
- Context menu **Show Git Changes** opens a diff against `HEAD` (VS Code `code --diff` with `meld` fallback for files; `git difftool --dir-diff --tool=meld` for folders).
- **Controlled via *Visible Columns***: unchecking **Git** cancels monitors/caches immediately and incurs zero overhead.

### 15. Paste as Symlink (`symlink`, optional)
- **100% official `Nautilus 4.1` API** (`MenuProvider`).
- Copy one or more local files/folders normally with **`Ctrl+C`**, navigate to any destination folder, and right-click the background → **Paste as Symlink → Absolute Symlink / Relative Symlink**.
- Preserves the original filename (no `"Link to …"` prefix), supports both absolute and relative targets (ideal for Git repos and external drives), and avoids overwriting existing items with automatic collision suffixing.

---

## Requirements

Tested on **Fedora 45** (**GNOME Files / Nautilus 51.2**) and **Ubuntu 26.04** (**GNOME Files / Nautilus 50.2**) with **`nautilus-python` 4.1.0**.

### Fedora
Core packages:
```bash
sudo dnf install nautilus-python python3-gobject gtk4 libadwaita
```

Optional packages depending on which extensions you enable:
- **Terminal Panel**: `vte291-gtk4` (`Vte 3.91`), VTE shell integration (`/etc/profile.d/vte.sh`, preinstalled on Fedora)
- **Preview Panel**: `papers-libs` (`PapersDocument` / `PapersView` 4.0, preinstalled on Fedora 45), `poppler-glib`, `gtksourceview5`, `glycin-libs`, `glycin-gtk4-libs`, `gnome-desktop4`, `gstreamer1-plugins-base`, and optionally `libreoffice-core` *(for full Office-to-PDF rendering; pure-Python text/table/metadata preview works without LibreOffice)*
- **Custom Actions**: `gtksourceview5` *(optional — enables syntax highlighting & line numbers in the script editor; falls back to plain `Gtk.TextView`)*
- **Bulk Rename**: `gexiv2` (preinstalled on Fedora; optional for RAW/WebP/HEIC EXIF dates — JPEG EXIF also works with zero extra dependencies)
- **Compare**: `meld` (recommended for files, 3-way, and folders) or VS Code (`code`)
- **Git Column**: `git`, and optionally `meld` or VS Code (`code`) for *Show Git Changes*

### Ubuntu / Debian
Core packages (plus VTE for Terminal Panel):
```bash
sudo apt install python3-nautilus python3-gi gir1.2-vte-3.91
```

Optional packages for **Preview Panel**, **Custom Actions** (syntax-highlighted editor), & **Git Column**:
```bash
sudo apt install python3-gi-cairo gir1.2-papers-4.0 gir1.2-poppler-0.18 gir1.2-gtksource-5 gir1.2-gnomedesktop-4.0 gir1.2-gst-plugins-base-1.0 git meld
```
*(Optional: install `libreoffice` for full Office-to-PDF previews in Preview Panel; pure-Python text/table/metadata previews work without it.)*

> **Note (Terminal → Nautilus sync on Ubuntu/Debian):** if running `cd` in the embedded terminal does not navigate Nautilus automatically, make sure VTE shell integration is sourced in `~/.bashrc` (e.g. `source /etc/profile.d/vte-2.91.sh`).

---

## Installation

Clone the repository and run `./install.sh`:

```bash
git clone https://github.com/ihpled/nautilus-extensions-pack.git
cd nautilus-extensions-pack

# Open the interactive checklist menu (shows installed status, Space to toggle, Enter to apply)
./install.sh

# Non-interactive: install the 13 core extensions (symlinks into ~/.local/share/nautilus-python/extensions/)
./install.sh --core --restart

# Non-interactive: install all 15 extensions, including optional ones (git-column, symlink)
./install.sh --all --restart

# Or install only specific extensions
./install.sh split-view terminal preview-panel --restart
```

In the interactive menu you can move with `↑`/`↓` (or `j`/`k`), toggle with `Space`, select presets (`a` All, `c` Core, `n` None, `r` Reset), switch between symlink and copy (`m`), and press `Enter` to apply only the pending additions/removals (with a prompt to restart GNOME Files).

Useful installer options:
- `./install.sh -i` / `--interactive` — open the interactive menu explicitly (combinable with `--copy` / `--restart`; detects and updates outdated copies)
- `./install.sh --update [--restart]` — update all currently installed extensions in place after `git pull` (preserves symlink/copy mode)
- `./install.sh --list` — show which extensions are installed (flags outdated copies)
- `./install.sh --copy` — copy files instead of symlinking
- `./install.sh --uninstall [names...]` — remove selected extensions (or all from this pack)

Debug logging is available per extension via environment variables (`NSV_DEBUG=1`, `NT_DEBUG=1`, `NPP_DEBUG=1`, `NSB_DEBUG=1`, `NFB_DEBUG=1`, `NBR_DEBUG=1`, `NCHK_DEBUG=1`, `NCMP_DEBUG=1`, `NCT_DEBUG=1`, `NCM_DEBUG=1`, `NCA_DEBUG=1`, `NFS_DEBUG=1`, `NFV_DEBUG=1`, `NSYM_DEBUG=1`).

---

## Running Tests

```bash
python3 -m unittest discover -v -s tests
```

---

## Compatibility & Maintenance

- **Nautilus internals**: `bulk-rename`, `checksums`, `compare`, and `symlink` use only the official `Nautilus 4.1` extension API (and `custom-actions` uses the official `MenuProvider` API for its menu items, only hooking View Options for its settings shortcut). The other UI extensions hook into internal GTK4/libadwaita widget types, properties, and actions of **Nautilus 50–51** (since `nautilus-python` does not expose public APIs for panels, status bars, instant filtering, dynamic/inline column hooks, or per-folder view switching). Every internal call is guarded so an incompatible future Nautilus release degrades safely without crashing Files.
- **Maintenance status**: This is a personal collection of extensions built for my own Fedora / GNOME setup and shared **as-is**. Updates happen on a best-effort basis when I need them (for example on Fedora/Nautilus upgrades), not on a fixed schedule. Forks and adaptations for other Nautilus versions or distributions are welcome.

## License

[GNU General Public License v3.0](LICENSE)
