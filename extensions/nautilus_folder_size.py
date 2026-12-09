# Nautilus Folder Size — integra la dimensione delle cartelle locali direttamente
# nella colonna nativa «Dimensione» (Size) di Nautilus 51 (es. «98,8 MB (13)») e
# aggiunge la finestra di riepilogo «Calcola dimensione esatta».
#
# Funzionalità:
# - aggancia la `GtkSignalListItemFactory` della colonna nativa `size` su ogni
#   scheda e su entrambi i pannelli della Split View (nessuna seconda colonna);
# - scansiona solo le cartelle visibili sullo schermo in ordine visivo, in modo
#   asincrono a passi brevi (`GLib.idle_add`) senza mai bloccare l'interfaccia, e
#   con zero lavoro se la colonna `Size` è nascosta o in vista Griglia;
# - evita mount FUSE/autofs/remoti, altri filesystem (`st_dev`) e hardlink duplicati
#   (`st_ino`), applicando un budget rapido (50.000 voci / 2 s -> `> X GB (N)`);
# - cache in memoria con controllo mtime + TTL per evitare ricalcoli inutili;
# - voce nel menu contestuale su una cartella: «Calcola dimensione esatta» con
#   riepilogo, top 5 elementi più pesanti e aggiornamento live della cella `Size`.

import datetime
import locale
import os
import re
import sys
import time

import gi

gi.require_version("GObject", "2.0")
gi.require_version("Gio", "2.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Pango", "1.0")
gi.require_version("Nautilus", "4.1")

from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk, Nautilus, Pango  # type: ignore  # noqa: E402

DEBUG = bool(os.environ.get("NFS_DEBUG"))

SIZE_COLUMN_ID = "size"
WINDOW_TYPE = "NautilusWindow"
SLOT_TYPE = "NautilusWindowSlot"

DEFAULT_MAX_ENTRIES = 50_000
DEFAULT_MAX_SECONDS = 2.0
CHUNK_ENTRIES = 500
MAX_TICK_SECONDS = 0.008  # max 8ms per idle tick -> fluida e rapida su cartelle grandi
CACHE_TTL_SEC = 90.0
CACHE_MAX_ITEMS = 2048
MOUNT_CACHE_TTL = 30.0
SORT_RESORT_DEBOUNCE_MS = 250
REMOTE_FS_PREFIXES = ("fuse", "autofs", "nfs", "cifs", "smb", "sshfs", "davfs", "9p")
_SIZE_UNIT_TOKENS = {"b", "kb", "mb", "gb", "tb", "pb", "kib", "mib", "gib", "tib", "pib", "byte", "bytes"}
_ITEM_COUNT_RE = re.compile(r"^\s*([0-9][0-9.,\u00a0\u202f']*)\s+(\S+)")


def unescape_mount_path(path):
    """Decodifica gli escape ottali di /proc/self/mounts (es. '\\040' -> spazio)."""
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), path)


def read_remote_mounts(mounts_file="/proc/self/mounts"):
    """Restituisce l'elenco dei mount point FUSE o di rete da non scansionare in background."""
    mounts = []
    try:
        with open(mounts_file, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                fields = line.split()
                if len(fields) >= 3:
                    fstype = fields[2].lower()
                    if any(fstype.startswith(p) for p in REMOTE_FS_PREFIXES):
                        mounts.append(unescape_mount_path(fields[1]))
    except OSError:
        pass
    return mounts


def path_on_mounts(path, mounts):
    """True se `path` coincide o si trova dentro uno dei mount point elencati."""
    if not path or not mounts:
        return False
    for m in mounts:
        if not m:
            continue
        if path == m or (m != "/" and path.startswith(m.rstrip("/") + "/")):
            return True
    return False


def _type_name(obj):
    return GObject.type_name(obj.__gtype__) if obj is not None else ""


def window_slots_of(window):
    """Tutti i NautilusWindowSlot di una finestra (schede di AdwTabView + pannelli
    affiancati come Split View), senza scendere dentro gli slot."""
    if window is None:
        return
    stack = [window]
    seen = set()
    while stack:
        w = stack.pop()
        if _type_name(w) == SLOT_TYPE:
            key = hash(w)
            if key not in seen:
                seen.add(key)
                yield w
            continue
        if isinstance(w, Adw.TabView):
            for i in range(w.get_n_pages()):
                child = w.get_nth_page(i).get_child()
                if child is not None and _type_name(child) == SLOT_TYPE:
                    key = hash(child)
                    if key not in seen:
                        seen.add(key)
                        yield child
            continue
        child = w.get_first_child()
        while child is not None:
            stack.append(child)
            child = child.get_next_sibling()


def tab_views_of(window):
    if window is None:
        return
    stack = [window]
    while stack:
        w = stack.pop()
        if isinstance(w, Adw.TabView):
            yield w
            continue
        child = w.get_first_child()
        while child is not None:
            stack.append(child)
            child = child.get_next_sibling()


def find_column_view(slot):
    """Trova il Gtk.ColumnView dentro uno slot senza scendere nelle righe/celle."""
    if slot is None:
        return None
    stack = [slot]
    while stack:
        w = stack.pop()
        if isinstance(w, Gtk.ColumnView):
            return w
        if isinstance(w, (Gtk.GridView, Gtk.ListView)):
            continue
        child = w.get_first_child()
        while child is not None:
            stack.append(child)
            child = child.get_next_sibling()
    return None


def find_size_column(column_view):
    """Restituisce `(column, visible_index)` per la colonna nativa `size`, o `(None, -1)`."""
    if column_view is None:
        return (None, -1)
    cols = column_view.get_columns()
    if cols is None:
        return (None, -1)
    vis_idx = 0
    for i in range(cols.get_n_items()):
        col = cols.get_item(i)
        if col is None:
            continue
        is_vis = col.get_visible()
        if col.get_id() == SIZE_COLUMN_ID:
            return (col, vis_idx if is_vis else -1)
        if is_vis:
            vis_idx += 1
    return (None, -1)


def find_first_label(widget):
    if widget is None:
        return None
    stack = [widget]
    while stack:
        w = stack.pop()
        if isinstance(w, Gtk.Label):
            return w
        child = w.get_first_child()
        while child is not None:
            stack.append(child)
            child = child.get_next_sibling()
    return None


def unwrap_view_item(raw_item):
    if raw_item is None:
        return None
    if isinstance(raw_item, Gtk.TreeListRow):
        return raw_item.get_item()
    return raw_item


def extract_item_info(view_item):
    """Estrae `(path, is_dir)` per un `NautilusViewItem` locale `file://`, o `(None, False)`."""
    if view_item is None:
        return (None, False)
    try:
        nfile = view_item.get_property("file")
    except TypeError:
        nfile = view_item
    if nfile is None:
        return (None, False)
    try:
        if hasattr(nfile, "get_uri_scheme") and nfile.get_uri_scheme() != "file":
            return (None, False)
        gfile = nfile.get_location() if hasattr(nfile, "get_location") else None
        if gfile is None or gfile.get_uri_scheme() != "file":
            return (None, False)
        path = gfile.get_path()
        if not path:
            return (None, False)
        is_dir = bool(nfile.is_directory()) if hasattr(nfile, "is_directory") else os.path.isdir(path)
        return (path, is_dir)
    except Exception:
        return (None, False)


def extract_local_dir_path(view_item):
    """Estrae il percorso locale se `view_item` (`NautilusViewItem`) è una directory `file://`."""
    path, is_dir = extract_item_info(view_item)
    if not path or not is_dir or os.path.islink(path) or not os.path.isdir(path):
        return None
    return path


def slot_local_path(slot):
    if slot is None:
        return None
    try:
        gfile = slot.get_property("location")
    except TypeError:
        return None
    if gfile is None or gfile.get_uri_scheme() != "file":
        return None
    return gfile.get_path()


def extract_item_count(native_text):
    """Estrae il conteggio elementi dal testo nativo della colonna Size
    (es. '13 items' -> '13', '1 elemento' -> '1', '1.234 elementi' -> '1.234')."""
    if not native_text:
        return None
    s = native_text.strip()
    if not s or s.startswith(">"):
        return None
    m = _ITEM_COUNT_RE.match(s)
    if not m:
        return None
    unit = m.group(2).rstrip(".,;:()").lower()
    if unit in _SIZE_UNIT_TOKENS:
        return None
    return m.group(1).strip()


def format_inline_folder_size(size_text, native_text=""):
    """Formatta la dimensione della cartella integrata nella colonna Size:
    '98,8 MB (13)' se il conteggio nativo è noto, altrimenti '98,8 MB'."""
    if not size_text:
        return native_text or ""
    count = extract_item_count(native_text)
    if count is not None:
        return f"{size_text} ({count})"
    return size_text


class IncrementalDirScanner:
    """Scanner iterativo a passi brevi per `GLib.idle_add` (niente thread Python,
    nessun blocco del GIL in `nautilus-python` e UI sempre fluida)."""

    def __init__(self, root_path, max_entries=DEFAULT_MAX_ENTRIES, max_seconds=DEFAULT_MAX_SECONDS, same_dev=True):
        self.root_path = root_path
        self.max_entries = max_entries
        self.max_seconds = max_seconds
        self.same_dev = same_dev
        # Avviato al primo step(): i job in coda non consumano il timeout mentre aspettano.
        self.start = None
        try:
            self.root_dev = os.lstat(root_path).st_dev
        except OSError:
            self.root_dev = None
        self.seen_inodes = set()
        self.total_bytes = 0
        self.file_count = 0
        self.dir_count = 0
        self.entries_seen = 0
        self.truncated = False
        self.done = self.root_dev is None
        self.stack = [] if self.done else [root_path]
        self.current_iter = None

    def step(self, budget=CHUNK_ENTRIES, max_tick_seconds=MAX_TICK_SECONDS):
        """Avanza fino a `budget` voci o `max_tick_seconds` secondi. Restituisce True quando ha finito."""
        if self.done:
            return True
        tick_start = time.monotonic()
        if self.start is None:
            self.start = tick_start
        processed = 0
        while processed < budget:
            now = time.monotonic()
            if self.max_seconds is not None and (now - self.start) >= self.max_seconds:
                self.truncated = True
                self.close()
                return True
            if max_tick_seconds is not None and processed > 0 and (now - tick_start) >= max_tick_seconds:
                return False
            if self.current_iter is None:
                if not self.stack:
                    self.close()
                    return True
                cur = self.stack.pop()
                try:
                    self.current_iter = os.scandir(cur)
                except OSError:
                    continue
            try:
                entry = next(self.current_iter)
            except StopIteration:
                self.current_iter.close()
                self.current_iter = None
                continue
            except OSError:
                self.current_iter.close()
                self.current_iter = None
                continue

            processed += 1
            self.entries_seen += 1
            if self.max_entries is not None and self.entries_seen > self.max_entries:
                self.truncated = True
                self.close()
                return True
            try:
                st = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            if entry.is_dir(follow_symlinks=False):
                if self.same_dev and self.root_dev is not None and st.st_dev != self.root_dev:
                    continue
                self.dir_count += 1
                self.stack.append(entry.path)
            else:
                if st.st_nlink > 1:
                    key = (st.st_dev, st.st_ino)
                    if key in self.seen_inodes:
                        continue
                    self.seen_inodes.add(key)
                self.file_count += 1
                self.total_bytes += st.st_size
        return False

    def close(self):
        if self.current_iter is not None:
            try:
                self.current_iter.close()
            except Exception:
                pass
            self.current_iter = None
        self.done = True

    def result(self):
        return {
            "bytes": self.total_bytes,
            "files": self.file_count,
            "dirs": self.dir_count,
            "truncated": self.truncated,
            "cancelled": False,
        }


TRANSLATIONS = {
    "en": {
        "menu_exact": "Calculate Exact Size",
        "menu_exact_tip": "Calculate full folder size and show largest items",
        "folder_subtitle": "Folder",
        "meta_size": "Size",
        "meta_modified": "Modified",
        "size_items": "{size}, {items} items",
        "size_one_item": "{size}, 1 item",
        "calculating": "Calculating…",
        "largest_header": "Largest items",
        "open_tooltip": "Open folder",
        "fullscreen_tooltip": "Toggle Fullscreen",
    },
    "it": {
        "menu_exact": "Calcola dimensione esatta",
        "menu_exact_tip": "Calcola la dimensione completa della cartella e mostra gli elementi più pesanti",
        "folder_subtitle": "Cartella",
        "meta_size": "Dimensione",
        "meta_modified": "Modificato",
        "size_items": "{size}, {items} elementi",
        "size_one_item": "{size}, 1 elemento",
        "calculating": "Calcolo…",
        "largest_header": "Elementi più pesanti",
        "open_tooltip": "Apri cartella",
        "fullscreen_tooltip": "Schermo intero",
    },
    "fr": {
        "menu_exact": "Calculer la taille exacte",
        "menu_exact_tip": "Calculer la taille complète du dossier et afficher les éléments les plus volumineux",
        "folder_subtitle": "Dossier",
        "meta_size": "Taille",
        "meta_modified": "Modifié",
        "size_items": "{size}, {items} éléments",
        "size_one_item": "{size}, 1 élément",
        "calculating": "Calcul…",
        "largest_header": "Éléments les plus volumineux",
        "open_tooltip": "Ouvrir le dossier",
        "fullscreen_tooltip": "Basculer en plein écran",
    },
    "de": {
        "menu_exact": "Genaue Größe berechnen",
        "menu_exact_tip": "Vollständige Ordnergröße berechnen und größte Einträge anzeigen",
        "folder_subtitle": "Ordner",
        "meta_size": "Größe",
        "meta_modified": "Geändert",
        "size_items": "{size}, {items} Objekte",
        "size_one_item": "{size}, 1 Objekt",
        "calculating": "Berechne…",
        "largest_header": "Größte Einträge",
        "open_tooltip": "Ordner öffnen",
        "fullscreen_tooltip": "Vollbild umschalten",
    },
    "es": {
        "menu_exact": "Calcular tamaño exacto",
        "menu_exact_tip": "Calcular el tamaño completo de la carpeta y mostrar los elementos más grandes",
        "folder_subtitle": "Carpeta",
        "meta_size": "Tamaño",
        "meta_modified": "Modificado",
        "size_items": "{size}, {items} elementos",
        "size_one_item": "{size}, 1 elemento",
        "calculating": "Calculando…",
        "largest_header": "Elementos más grandes",
        "open_tooltip": "Abrir carpeta",
        "fullscreen_tooltip": "Alternar pantalla completa",
    },
}

DIALOG_CSS = """
.nfs-dialog-meta-key {
    opacity: 0.62;
}
.nfs-top-list {
    margin-top: 4px;
}
.nfs-top-size {
    font-feature-settings: "tnum";
    opacity: 0.78;
}
"""


def detect_language(env=None):
    src = os.environ if env is None else env
    for key in ("LC_ALL", "LC_MESSAGES", "LANGUAGE", "LANG"):
        val = src.get(key, "")
        if not val:
            continue
        for item in val.split(":"):
            code = item.split(".", 1)[0].split("@", 1)[0].split("_", 1)[0].lower()
            if not code:
                continue
            if code in ("c", "posix"):
                return "en"
            if code in TRANSLATIONS:
                return code
        return "en"
    return "en"


LANG = detect_language()


def _(key, lang=None, **kwargs):
    table = TRANSLATIONS.get(lang or LANG, TRANSLATIONS["en"])
    text = table.get(key, TRANSLATIONS["en"].get(key, key))
    return text.format(**kwargs) if kwargs else text


def _decimal_point():
    try:
        return locale.localeconv().get("decimal_point") or "."
    except Exception:
        return "."


def log(*args):
    if DEBUG:
        print("[folder-size]", *args, file=sys.stderr, flush=True)


# --- logica pura (testabile senza Nautilus) -------------------------------------------


def format_size(num_bytes, truncated=False, decimal_point=None):
    """Formatta i byte in unità SI (come GNOME Files)."""
    prefix = "> " if truncated else ""
    if num_bytes < 0:
        return ""
    if num_bytes < 1000:
        return f"{prefix}{num_bytes} B"
    dec = _decimal_point() if decimal_point is None else decimal_point
    units = ("kB", "MB", "GB", "TB", "PB")
    val = float(num_bytes)
    for unit in units:
        val /= 1000.0
        if val < 1000.0 or unit == units[-1]:
            if val >= 100.0:
                return f"{prefix}{val:.0f} {unit}"
            return f"{prefix}{val:.1f} {unit}".replace(".", dec)
    return f"{prefix}{num_bytes} B"


def scan_directory_size(
    root_path,
    max_entries=DEFAULT_MAX_ENTRIES,
    max_seconds=DEFAULT_MAX_SECONDS,
    cancel_event=None,
    same_dev=True,
):
    """Scansione iterativa veloce (os.scandir) di una cartella locale.
    Restituisce un dict: {bytes, files, dirs, truncated, cancelled}."""
    start = time.monotonic()
    try:
        root_stat = os.lstat(root_path)
    except OSError:
        return {"bytes": 0, "files": 0, "dirs": 0, "truncated": False, "cancelled": False}

    root_dev = root_stat.st_dev
    seen_inodes = set()
    total_bytes = 0
    file_count = 0
    dir_count = 0
    entries_seen = 0
    truncated = False
    cancelled = False

    stack = [root_path]
    while stack:
        if cancel_event is not None and cancel_event.is_set():
            cancelled = True
            break
        if max_seconds is not None and (time.monotonic() - start) >= max_seconds:
            truncated = True
            break

        current = stack.pop()
        try:
            it = os.scandir(current)
        except OSError:
            continue

        with it:
            for entry in it:
                entries_seen += 1
                if max_entries is not None and entries_seen > max_entries:
                    truncated = True
                    break
                if (entries_seen & 255) == 0:
                    if cancel_event is not None and cancel_event.is_set():
                        cancelled = True
                        break
                    if max_seconds is not None and (time.monotonic() - start) >= max_seconds:
                        truncated = True
                        break
                try:
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    continue

                if entry.is_dir(follow_symlinks=False):
                    if same_dev and st.st_dev != root_dev:
                        continue
                    dir_count += 1
                    stack.append(entry.path)
                else:
                    if st.st_nlink > 1:
                        ino_key = (st.st_dev, st.st_ino)
                        if ino_key in seen_inodes:
                            continue
                        seen_inodes.add(ino_key)
                    file_count += 1
                    total_bytes += st.st_size

            if truncated or cancelled:
                break

    return {
        "bytes": total_bytes,
        "files": file_count,
        "dirs": dir_count,
        "truncated": truncated,
        "cancelled": cancelled,
    }


def scan_top_children(root_path, top_n=5, cancel_event=None):
    """Calcola la dimensione esatta della cartella e dei primi `top_n` figli diretti più pesanti."""
    items = []
    total_bytes = 0
    total_files = 0
    total_dirs = 0

    try:
        entries = list(os.scandir(root_path))
    except OSError:
        return {"bytes": 0, "files": 0, "dirs": 0, "top": [], "cancelled": False}

    for entry in entries:
        if cancel_event is not None and cancel_event.is_set():
            return {"bytes": total_bytes, "files": total_files, "dirs": total_dirs, "top": [], "cancelled": True}
        try:
            st = entry.stat(follow_symlinks=False)
        except OSError:
            continue
        if entry.is_dir(follow_symlinks=False):
            sub = scan_directory_size(
                entry.path,
                max_entries=None,
                max_seconds=None,
                cancel_event=cancel_event,
            )
            if sub["cancelled"]:
                return {"bytes": total_bytes, "files": total_files, "dirs": total_dirs, "top": [], "cancelled": True}
            size = sub["bytes"]
            total_bytes += size
            total_files += sub["files"]
            total_dirs += 1 + sub["dirs"]
            items.append((size, entry.name + "/"))
        else:
            size = st.st_size
            total_bytes += size
            total_files += 1
            items.append((size, entry.name))

    items.sort(key=lambda x: x[0], reverse=True)
    return {
        "bytes": total_bytes,
        "files": total_files,
        "dirs": total_dirs,
        "top": items[:top_n],
        "cancelled": False,
    }


class SizeCache:
    """Cache in memoria con TTL e invalidazione su mtime."""

    def __init__(self, ttl=CACHE_TTL_SEC, max_items=CACHE_MAX_ITEMS):
        self.ttl = ttl
        self.max_items = max_items
        self._data = {}  # path -> (ts, mtime_ns, result_dict)

    def get(self, path, mtime_ns):
        now = time.monotonic()
        entry = self._data.get(path)
        if entry is None:
            return None
        ts, cached_mtime, res = entry
        if cached_mtime != mtime_ns or (now - ts) > self.ttl:
            self._data.pop(path, None)
            return None
        return res

    def get_bytes(self, path):
        """Accesso O(1) senza I/O ai byte in cache per il comparatore di ordinamento."""
        entry = self._data.get(path)
        if entry is None:
            return None
        return entry[2]["bytes"]

    def put(self, path, mtime_ns, res):
        now = time.monotonic()
        if len(self._data) >= self.max_items:
            oldest = sorted(self._data.items(), key=lambda kv: kv[1][0])[: max(1, self.max_items // 5)]
            for k, _ in oldest:
                self._data.pop(k, None)
        self._data[path] = (now, mtime_ns, res)


# --- estensione Nautilus --------------------------------------------------------------


class FolderSizeExtension(
    GObject.GObject,
    Nautilus.MenuProvider,
):
    def __init__(self):
        super().__init__()
        self.cache = SizeCache()
        # Coda di scansione incrementale deduplicata per percorso: [dict(path, mtime_ns, scanner)]
        self.pending = []
        self._pending_paths = set()
        self.idle_source = 0
        self.css_installed = False
        self._remote_mounts = []
        self._mounts_checked = 0.0

        # Tracciamento finestre, slot, factory `size` e label attualmente legate a cartelle
        self._app = None
        self._windows = set()
        self._tab_views = set()
        self._slots = set()
        self._scan_idles = {}
        self._sync_idle = 0
        self._hooked_factories = set()
        self._hooked_sorters = set()
        self._watched_labels = set()
        # hash(label) -> {"label": Gtk.Label, "path": str, "native_text": str, "last_applied": Optional[str]}
        # Ripulito sempre su `unbind` / `teardown` della factory (e su chiusura finestra).
        self._bound_labels = {}
        self._applying_label = 0
        self._sort_folders = set()  # cartelle padre attualmente ordinate per Size
        self._resort_timer = 0
        self._file_size_cache = {}
        self._sort_dirs_first = True
        self._fc_settings = None
        self._prefs_settings = None
        self._list_settings = None
        GLib.idle_add(self._attach_to_app)

    def _on_remote_mount(self, path):
        now = time.monotonic()
        if (now - self._mounts_checked) > MOUNT_CACHE_TTL:
            self._remote_mounts = read_remote_mounts()
            self._mounts_checked = now
        return path_on_mounts(path, self._remote_mounts)

    # --- aggancio finestre, slot e factory della colonna nativa Size ------------------

    def _attach_to_app(self):
        try:
            app = Gio.Application.get_default()
            if app is None:
                return True
            self._app = app
            self._connect_view_settings()
            app.connect("window-added", lambda _a, win: self._attach_window(win))
            for win in app.get_windows():
                self._attach_window(win)
        except Exception as e:
            log("errore _attach_to_app:", repr(e))
        return False

    def _connect_view_settings(self):
        if self._prefs_settings is None:
            try:
                self._prefs_settings = Gio.Settings.new("org.gnome.nautilus.preferences")
                self._prefs_settings.connect(
                    "changed::default-folder-viewer", lambda *_: self._schedule_sync_all()
                )
            except Exception:
                pass
        if self._list_settings is None:
            try:
                self._list_settings = Gio.Settings.new("org.gnome.nautilus.list-view")
                self._list_settings.connect(
                    "changed::default-visible-columns", lambda *_: self._schedule_sync_all()
                )
            except Exception:
                pass
        if self._fc_settings is None:
            try:
                self._fc_settings = Gio.Settings.new("org.gtk.gtk4.Settings.FileChooser")
                self._sort_dirs_first = bool(self._fc_settings.get_boolean("sort-directories-first"))
                self._fc_settings.connect(
                    "changed::sort-directories-first", self._on_sort_dirs_first_changed
                )
            except Exception:
                pass

    def _on_sort_dirs_first_changed(self, *_args):
        if self._fc_settings is None:
            return
        try:
            self._sort_dirs_first = bool(self._fc_settings.get_boolean("sort-directories-first"))
            self._notify_active_size_sorters()
        except Exception:
            pass

    def _attach_window(self, win):
        if _type_name(win) != WINDOW_TYPE:
            return
        win_key = hash(win)
        if win_key not in self._windows:
            self._windows.add(win_key)
            try:
                win.connect("notify::active-slot", self._on_active_slot_changed)
            except TypeError:
                pass
            win.weak_ref(self._forget_window, win_key)
        for tv in tab_views_of(win):
            key = hash(tv)
            if key in self._tab_views:
                continue
            self._tab_views.add(key)
            tv.connect("page-attached", lambda _tv, page, _pos: self._attach_slot(page.get_child()))
            tv.connect("notify::parent", self._on_tab_view_changed)
            tv.connect("notify::root", self._on_tab_view_changed)
            tv.weak_ref(self._tab_views.discard, key)
        self._scan_window_slots(win)

    def _forget_window(self, key):
        self._windows.discard(key)
        sid = self._scan_idles.pop(key, 0)
        if sid:
            GLib.source_remove(sid)

    def _on_tab_view_changed(self, tv, _pspec):
        root = tv.get_root()
        if root is not None and _type_name(root) == WINDOW_TYPE:
            self._schedule_scan_window(root)

    def _schedule_scan_window(self, win):
        key = hash(win)
        if key in self._scan_idles:
            return

        def _run():
            self._scan_idles.pop(key, None)
            self._scan_window_slots(win)
            return False

        self._scan_idles[key] = GLib.idle_add(_run)

    def _scan_window_slots(self, win):
        for slot in window_slots_of(win):
            self._attach_slot(slot)
        try:
            active = win.get_property("active-slot")
        except TypeError:
            active = None
        if active is not None:
            self._attach_slot(active)

    def _on_active_slot_changed(self, win, _pspec):
        try:
            slot = win.get_property("active-slot")
        except TypeError:
            return
        if slot is not None:
            self._attach_slot(slot)
            self._hook_slot_column_view(slot)

    def _attach_slot(self, slot):
        if slot is None or _type_name(slot) != SLOT_TYPE:
            return
        key = hash(slot)
        if key in self._slots:
            return
        self._slots.add(key)
        slot.connect("notify::location", self._on_slot_location_changed)
        try:
            slot.connect("notify::loading", lambda s, *_: self._hook_slot_column_view(s))
        except TypeError:
            pass
        slot.weak_ref(self._slots.discard, key)
        self._hook_slot_column_view(slot)

    def _on_slot_location_changed(self, slot, _pspec):
        self._hook_slot_column_view(slot)
        self._refresh_sort_folders_and_enqueue(force_folder=slot_local_path(slot))

    def _all_slots(self):
        if self._app is None:
            return []
        found = []
        seen = set()
        for win in self._app.get_windows():
            if _type_name(win) != WINDOW_TYPE:
                continue
            for slot in window_slots_of(win):
                key = hash(slot)
                if key not in seen:
                    seen.add(key)
                    found.append(slot)
            try:
                active = win.get_property("active-slot")
            except TypeError:
                active = None
            if active is not None and _type_name(active) == SLOT_TYPE:
                key = hash(active)
                if key not in seen:
                    seen.add(key)
                    found.append(active)
        return found

    def _schedule_sync_all(self):
        if self._sync_idle:
            return

        def _run():
            self._sync_idle = 0
            for slot in self._all_slots():
                self._attach_slot(slot)
                self._hook_slot_column_view(slot)
            return False

        self._sync_idle = GLib.idle_add(_run)

    def _hook_slot_column_view(self, slot):
        try:
            cv = find_column_view(slot)
            if cv is None:
                return
            size_col, vis_idx = find_size_column(cv)
            if size_col is None:
                return
            factory = size_col.get_factory()
            if factory is None or not isinstance(factory, Gtk.SignalListItemFactory):
                return
            fkey = hash(factory)
            newly_hooked = fkey not in self._hooked_factories
            if newly_hooked:
                self._hooked_factories.add(fkey)
                factory.connect_after("bind", self._on_size_cell_bind)
                factory.connect("unbind", self._on_size_cell_unbind)
                factory.connect("teardown", self._on_size_cell_unbind)
                factory.weak_ref(self._hooked_factories.discard, fkey)
                size_col.connect("notify::visible", lambda *_: self._schedule_sync_all())
            if size_col.get_visible() and vis_idx >= 0:
                self._scan_existing_size_cells(cv, vis_idx)
            self._hook_size_sorter(slot, cv, size_col)
        except Exception as e:
            log("errore _hook_slot_column_view:", repr(e))

    # --- ordinamento personalizzato per byte reali sulla colonna Size -----------------

    def _file_byte_size(self, path):
        cached = self._file_size_cache.get(path)
        if cached is not None:
            return cached
        try:
            sz = os.lstat(path).st_size
        except OSError:
            sz = 0
        if len(self._file_size_cache) > 4096:
            self._file_size_cache.clear()
        self._file_size_cache[path] = sz
        return sz

    def _compare_items_by_bytes(self, item_a, item_b, orig_sorter):
        va = unwrap_view_item(item_a)
        vb = unwrap_view_item(item_b)
        path_a, is_dir_a = extract_item_info(va)
        path_b, is_dir_b = extract_item_info(vb)

        if is_dir_a and is_dir_b:
            ba = self.cache.get_bytes(path_a) if path_a else None
            bb = self.cache.get_bytes(path_b) if path_b else None
            if ba is not None and bb is not None:
                if ba < bb:
                    return -1
                if ba > bb:
                    return 1
            elif ba is not None:
                return 1
            elif bb is not None:
                return -1
        elif is_dir_a != is_dir_b and not self._sort_dirs_first:
            ba = (
                self.cache.get_bytes(path_a)
                if is_dir_a
                else (self._file_byte_size(path_a) if path_a else None)
            )
            bb = (
                self.cache.get_bytes(path_b)
                if is_dir_b
                else (self._file_byte_size(path_b) if path_b else None)
            )
            if ba is not None and bb is not None:
                if ba < bb:
                    return -1
                if ba > bb:
                    return 1

        if orig_sorter is not None:
            try:
                return int(orig_sorter.compare(item_a, item_b))
            except Exception:
                pass
        na = os.path.basename(path_a).lower() if path_a else ""
        nb = os.path.basename(path_b).lower() if path_b else ""
        return -1 if na < nb else (1 if na > nb else 0)

    def _hook_size_sorter(self, slot, cv, size_col):
        cv_key = hash(cv)
        if cv_key in self._hooked_sorters:
            return
        self._hooked_sorters.add(cv_key)
        orig_sorter = size_col.get_sorter()
        custom_sorter = Gtk.CustomSorter.new(
            lambda a, b, _data=None, orig=orig_sorter: self._compare_items_by_bytes(a, b, orig)
        )
        size_col.set_sorter(custom_sorter)
        cv.weak_ref(self._hooked_sorters.discard, cv_key)
        cv_sorter = cv.get_sorter()
        if cv_sorter is not None:
            cv_sorter.connect("changed", lambda *_: self._refresh_sort_folders_and_enqueue())
        self._refresh_sort_folders_and_enqueue()

    def _iter_size_sorted_slots(self):
        for slot in self._all_slots():
            cv = find_column_view(slot)
            if cv is None:
                continue
            size_col, _ = find_size_column(cv)
            if size_col is None or not size_col.get_visible():
                continue
            cv_sorter = cv.get_sorter()
            if cv_sorter is None:
                continue
            try:
                if cv_sorter.get_primary_sort_column() is size_col:
                    yield (slot, size_col)
            except Exception:
                continue

    def _refresh_sort_folders_and_enqueue(self, force_folder=None):
        active_folders = set()
        for slot, _size_col in self._iter_size_sorted_slots():
            folder = slot_local_path(slot)
            if folder and not self._on_remote_mount(folder) and os.path.isdir(folder):
                active_folders.add(folder)
        newly_sorted = active_folders - self._sort_folders
        if force_folder and force_folder in active_folders:
            newly_sorted.add(force_folder)
        self._sort_folders = active_folders
        for folder in newly_sorted:
            self._enqueue_folder_children(folder)

    def _enqueue_folder_children(self, folder_path):
        """Accoda tutte le sottocartelle dirette locali non in cache quando la vista è
        ordinata per Size, così anche le cartelle fuori schermo vengono ordinate per byte."""
        try:
            with os.scandir(folder_path) as it:
                for entry in it:
                    try:
                        if not entry.is_dir(follow_symlinks=False):
                            continue
                    except OSError:
                        continue
                    sub_path = entry.path
                    if self._on_remote_mount(sub_path):
                        continue
                    try:
                        mtime_ns = entry.stat(follow_symlinks=False).st_mtime_ns
                    except OSError:
                        continue
                    if self.cache.get(sub_path, mtime_ns) is not None:
                        continue
                    self._enqueue_scan(sub_path, mtime_ns)
        except OSError:
            pass

    def _schedule_resort(self, immediate=False):
        if not self._sort_folders:
            return
        if immediate:
            if self._resort_timer:
                GLib.source_remove(self._resort_timer)
                self._resort_timer = 0
            self._notify_active_size_sorters()
            return
        if self._resort_timer:
            return
        self._resort_timer = GLib.timeout_add(
            SORT_RESORT_DEBOUNCE_MS, self._on_resort_timeout
        )

    def _on_resort_timeout(self):
        self._resort_timer = 0
        self._notify_active_size_sorters()
        return False

    def _notify_active_size_sorters(self):
        for _slot, size_col in self._iter_size_sorted_slots():
            sorter = size_col.get_sorter()
            if sorter is not None:
                try:
                    sorter.changed(Gtk.SorterChange.DIFFERENT)
                except Exception:
                    pass

    def _scan_existing_size_cells(self, column_view, vis_idx):
        """Aggancia le celle della colonna `size` già legate prima che la factory fosse
        connessa (es. prima cartella aperta all'avvio di Nautilus)."""
        child = column_view.get_first_child()
        listview = None
        while child is not None:
            if _type_name(child) == "GtkColumnListView":
                listview = child
                break
            child = child.get_next_sibling()
        if listview is None:
            return
        row = listview.get_first_child()
        while row is not None:
            cell_wrap = row.get_first_child()
            idx = 0
            while cell_wrap is not None and idx < vis_idx:
                cell_wrap = cell_wrap.get_next_sibling()
                idx += 1
            if cell_wrap is not None:
                cell = cell_wrap.get_first_child()
                label = find_first_label(cell)
                if cell is not None and label is not None and hash(label) not in self._bound_labels:
                    try:
                        view_item = unwrap_view_item(cell.get_property("item"))
                    except TypeError:
                        view_item = None
                    self._bind_label_for_item(label, view_item)
            row = row.get_next_sibling()

    # --- binding celle Size e aggiornamento live --------------------------------------

    def _on_size_cell_bind(self, _factory, list_item):
        try:
            label = find_first_label(list_item.get_child())
            if label is None:
                return
            view_item = unwrap_view_item(list_item.get_item())
            self._bind_label_for_item(label, view_item)
        except Exception as e:
            log("errore _on_size_cell_bind:", repr(e))

    def _on_size_cell_unbind(self, _factory, list_item):
        try:
            label = find_first_label(list_item.get_child())
            if label is None:
                return
            self._unbind_label(hash(label))
        except Exception as e:
            log("errore _on_size_cell_unbind:", repr(e))

    def _unbind_label(self, lkey):
        rec = self._bound_labels.pop(lkey, None)
        if rec is None:
            return
        path = rec["path"]
        # Non annullare se la cartella padre è attualmente ordinata per Size (serve la
        # dimensione anche delle cartelle fuori schermo per posizionarle correttamente).
        if os.path.dirname(path) in self._sort_folders:
            return
        # Se nessuna cella visibile mostra più `path`, annulla l'eventuale scansione in coda.
        if path in self._pending_paths and not any(
            r["path"] == path for r in self._bound_labels.values()
        ):
            self._cancel_pending_path(path)

    def _forget_label(self, lkey):
        self._watched_labels.discard(lkey)
        self._unbind_label(lkey)

    def _watch_label(self, label):
        lkey = hash(label)
        if lkey in self._watched_labels:
            return
        self._watched_labels.add(lkey)
        label.connect("notify::label", self._on_label_text_changed)
        label.weak_ref(self._forget_label, lkey)

    def _set_label_text(self, label, text, rec):
        if label.get_text() == text:
            rec["last_applied"] = text
            return
        self._applying_label += 1
        try:
            rec["last_applied"] = text
            label.set_text(text)
        finally:
            self._applying_label -= 1

    def _on_label_text_changed(self, label, _pspec):
        if self._applying_label:
            return
        rec = self._bound_labels.get(hash(label))
        if rec is None:
            return
        new_text = label.get_text()
        if new_text == rec["last_applied"]:
            return
        # Nautilus ha aggiornato il testo nativo (es. '…' -> '13 items' o conteggio cambiato)
        rec["native_text"] = new_text
        rec["last_applied"] = None
        self._apply_or_enqueue(label, rec)

    def _bind_label_for_item(self, label, view_item):
        lkey = hash(label)
        path = extract_local_dir_path(view_item)
        if not path or self._on_remote_mount(path):
            self._unbind_label(lkey)
            return
        self._watch_label(label)
        prev = self._bound_labels.get(lkey)
        current_text = label.get_text()
        if prev is not None and prev["path"] == path and current_text == prev["last_applied"]:
            native_text = prev["native_text"]
        else:
            native_text = current_text
        rec = {
            "label": label,
            "path": path,
            "native_text": native_text,
            "last_applied": None,
        }
        self._bound_labels[lkey] = rec
        self._apply_or_enqueue(label, rec)

    def _apply_or_enqueue(self, label, rec):
        path = rec["path"]
        try:
            mtime_ns = os.lstat(path).st_mtime_ns
        except OSError:
            return
        cached = self.cache.get(path, mtime_ns)
        if cached is not None:
            size_str = format_size(cached["bytes"], truncated=cached["truncated"])
            formatted = format_inline_folder_size(size_str, rec["native_text"])
            self._set_label_text(label, formatted, rec)
            return
        self._enqueue_scan(path, mtime_ns)

    def _enqueue_scan(self, path, mtime_ns):
        if path not in self._pending_paths:
            self._pending_paths.add(path)
            self.pending.append({
                "path": path,
                "mtime_ns": mtime_ns,
                "scanner": IncrementalDirScanner(path),
            })
            if not self.idle_source:
                self.idle_source = GLib.idle_add(
                    self._process_pending, priority=GLib.PRIORITY_LOW
                )

    def _cancel_pending_path(self, path):
        self._pending_paths.discard(path)
        kept = []
        for job in self.pending:
            if job["path"] == path:
                job["scanner"].close()
            else:
                kept.append(job)
        self.pending = kept

    def _refresh_bound_labels(self, path, res):
        size_str = format_size(res["bytes"], truncated=res["truncated"])
        dead = []
        for lkey, rec in list(self._bound_labels.items()):
            if rec["path"] != path:
                continue
            label = rec["label"]
            if label.get_parent() is None:
                dead.append(lkey)
                continue
            formatted = format_inline_folder_size(size_str, rec["native_text"])
            self._set_label_text(label, formatted, rec)
        for lkey in dead:
            self._bound_labels.pop(lkey, None)

    def _process_pending(self):
        if not self.pending:
            self.idle_source = 0
            return False
        job = self.pending[0]
        try:
            done = job["scanner"].step(CHUNK_ENTRIES)
        except Exception as e:
            log("errore scanner:", repr(e))
            job["scanner"].close()
            done = True

        if done:
            self.pending.pop(0)
            self._pending_paths.discard(job["path"])
            res = job["scanner"].result()
            self.cache.put(job["path"], job["mtime_ns"], res)
            try:
                self._refresh_bound_labels(job["path"], res)
            except Exception as e:
                log("errore _refresh_bound_labels:", repr(e))
            if os.path.dirname(job["path"]) in self._sort_folders:
                self._schedule_resort(immediate=not self.pending)

        if not self.pending:
            self.idle_source = 0
            return False
        return True

    def _ensure_css(self):
        if self.css_installed:
            return
        display = Gdk.Display.get_default()
        if display is None:
            return
        provider = Gtk.CssProvider()
        provider.load_from_string(DIALOG_CSS)
        Gtk.StyleContext.add_provider_for_display(
            display,
            provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )
        self.css_installed = True

    # MenuProvider

    def get_file_items(self, files):
        if len(files) != 1:
            return []
        f = files[0]
        if not f.is_directory() or f.get_uri_scheme() != "file":
            return []
        gfile = f.get_location()
        path = gfile.get_path() if gfile is not None else None
        if not path:
            return []

        item = Nautilus.MenuItem(
            name="NautilusFolderSize::ExactSize",
            label=_("menu_exact"),
            tip=_("menu_exact_tip"),
        )
        item.connect("activate", lambda *_: self.show_exact_size_dialog(f, path))
        return [item]

    def get_background_items(self, _current_folder):
        return []

    def show_exact_size_dialog(self, file_info, path):
        self._ensure_css()
        app = Gio.Application.get_default()
        parent = app.get_active_window() if app is not None else None
        gfile = Gio.File.new_for_path(path)
        folder_name = os.path.basename(path) or path

        # Icona reale (incluse icone personalizzate `metadata::custom-icon` .svg/.png come Crest)
        gicon = None
        modified_str = ""
        try:
            qinfo = gfile.query_info(
                "standard::icon,standard::display-name,metadata::custom-icon,metadata::custom-icon-name",
                Gio.FileQueryInfoFlags.NONE,
                None,
            )
            gicon = qinfo.get_icon()
            if qinfo.get_display_name():
                folder_name = qinfo.get_display_name()
            if qinfo.has_attribute("metadata::custom-icon"):
                ci = qinfo.get_attribute_string("metadata::custom-icon")
                if ci:
                    ci_file = Gio.File.new_for_uri(ci) if "://" in ci else Gio.File.new_for_path(ci)
                    p = ci_file.get_path()
                    if p and os.path.isfile(p):
                        gicon = Gio.FileIcon.new(ci_file)
            elif qinfo.has_attribute("metadata::custom-icon-name"):
                cin = qinfo.get_attribute_string("metadata::custom-icon-name")
                if cin:
                    gicon = Gio.ThemedIcon.new(cin)
        except GLib.Error:
            pass
        try:
            st = os.lstat(path)
            modified_str = datetime.datetime.fromtimestamp(st.st_mtime).strftime("%d/%m/%Y %H:%M:%S")
        except OSError:
            pass

        state = {
            "cancelled": False,
            "top_items": [],
            "entries": [],
            "scanner": None,
            "current_name": None,
            "total_bytes": 0,
            "total_files": 0,
            "total_dirs": 0,
            "last_ui": time.monotonic(),
        }
        try:
            state["entries"] = list(os.scandir(path))
        except OSError:
            state["entries"] = []

        # Finestra compatta in stile anteprima nativa (Sushi)
        win = Adw.Window()
        win.set_title(folder_name)
        win.set_default_size(400, 420)
        win.set_resizable(True)
        if parent is not None:
            win.set_transient_for(parent)
            win.set_modal(False)

        toolbar_view = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.add_css_class("flat")

        # Come Sushi: solo il pulsante di chiusura nei controlli finestra
        settings = Gtk.Settings.get_default()
        deco = settings.get_property("gtk-decoration-layout") if settings is not None else ":close"
        groups = (deco or ":close").split(":", 1)
        if "close" in groups[0].split(","):
            header.set_decoration_layout("close:")
        else:
            header.set_decoration_layout(":close")

        fs_btn = Gtk.Button.new_from_icon_name("view-fullscreen-symbolic")
        fs_btn.add_css_class("flat")
        fs_btn.set_tooltip_text(_("fullscreen_tooltip"))

        def toggle_fullscreen(*_):
            if win.is_fullscreen():
                win.unfullscreen()
            else:
                win.fullscreen()

        def sync_fullscreen_icon(*_):
            fs_btn.set_icon_name(
                "view-restore-symbolic" if win.is_fullscreen() else "view-fullscreen-symbolic"
            )

        fs_btn.connect("clicked", toggle_fullscreen)
        win.connect("notify::fullscreened", sync_fullscreen_icon)
        header.pack_start(fs_btn)

        open_btn = Gtk.Button.new_from_icon_name("external-link-symbolic")
        open_btn.add_css_class("flat")
        open_btn.set_tooltip_text(_("open_tooltip"))
        open_btn.connect(
            "clicked",
            lambda *_: Gio.AppInfo.launch_default_for_uri(gfile.get_uri(), None),
        )
        header.pack_end(open_btn)
        toolbar_view.add_top_bar(header)

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        outer.set_valign(Gtk.Align.CENTER)
        outer.set_halign(Gtk.Align.CENTER)
        outer.set_margin_top(12)
        outer.set_margin_bottom(24)
        outer.set_margin_start(28)
        outer.set_margin_end(28)

        # Icona grande centrata (96px) — `Gio.FileIcon` gestisce nativamente .svg, .png e HiDPI
        icon_img = Gtk.Image()
        icon_img.set_pixel_size(96)
        if gicon is not None:
            icon_img.set_from_gicon(gicon)
        else:
            icon_img.set_from_icon_name("folder")
        icon_img.set_margin_bottom(14)
        outer.append(icon_img)

        # Nome cartella + sottotitolo
        name_lbl = Gtk.Label(label=folder_name)
        name_lbl.add_css_class("title-2")
        name_lbl.set_wrap(True)
        name_lbl.set_justify(Gtk.Justification.CENTER)
        name_lbl.set_max_width_chars(32)
        name_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        outer.append(name_lbl)

        sub_lbl = Gtk.Label(label=_("folder_subtitle"))
        sub_lbl.add_css_class("dim-label")
        sub_lbl.set_margin_top(2)
        sub_lbl.set_margin_bottom(18)
        outer.append(sub_lbl)

        # Griglia metadati compatta stile Sushi (Size + spinner inline, Modified)
        meta_grid = Gtk.Grid()
        meta_grid.set_halign(Gtk.Align.CENTER)
        meta_grid.set_column_spacing(14)
        meta_grid.set_row_spacing(6)

        size_key = Gtk.Label(label=_("meta_size"))
        size_key.set_xalign(0.0)
        size_key.add_css_class("nfs-dialog-meta-key")

        size_val_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        spinner = Adw.Spinner() if hasattr(Adw, "Spinner") else Gtk.Spinner(spinning=True)
        size_val_lbl = Gtk.Label(label=_("calculating"))
        size_val_lbl.set_xalign(0.0)
        size_val_box.append(spinner)
        size_val_box.append(size_val_lbl)

        meta_grid.attach(size_key, 0, 0, 1, 1)
        meta_grid.attach(size_val_box, 1, 0, 1, 1)

        if modified_str:
            mod_key = Gtk.Label(label=_("meta_modified"))
            mod_key.set_xalign(0.0)
            mod_key.add_css_class("nfs-dialog-meta-key")
            mod_val = Gtk.Label(label=modified_str)
            mod_val.set_xalign(0.0)
            meta_grid.attach(mod_key, 0, 1, 1, 1)
            meta_grid.attach(mod_val, 1, 1, 1, 1)

        outer.append(meta_grid)

        # Sezione top 5 elementi più pesanti (compare pulita a fine calcolo)
        top_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        top_box.set_margin_top(18)
        top_box.set_visible(False)

        sep = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
        sep.set_margin_bottom(6)
        top_box.append(sep)

        top_title = Gtk.Label(label=_("largest_header"))
        top_title.set_xalign(0.0)
        top_title.add_css_class("dim-label")
        top_title.add_css_class("caption-heading")
        top_box.append(top_title)

        top_grid = Gtk.Grid()
        top_grid.set_column_spacing(12)
        top_grid.set_row_spacing(4)
        top_grid.add_css_class("nfs-top-list")
        top_box.append(top_grid)
        outer.append(top_box)

        toolbar_view.set_content(outer)
        win.set_content(toolbar_view)

        # Escape / Space chiudono la finestra, F / F11 attivano lo schermo intero (come Sushi)
        key_ctrl = Gtk.EventControllerKey()

        def on_key_pressed(_c, keyval, *_):
            if keyval in (Gdk.KEY_Escape, Gdk.KEY_space):
                win.close()
                return True
            if keyval in (Gdk.KEY_f, Gdk.KEY_F, Gdk.KEY_F11):
                toggle_fullscreen()
                return True
            return False

        key_ctrl.connect("key-pressed", on_key_pressed)
        win.add_controller(key_ctrl)

        def on_close(*_):
            state["cancelled"] = True
            if state["scanner"] is not None:
                state["scanner"].close()
            return False

        win.connect("close-request", on_close)
        win.present()

        def format_size_line(num_bytes, n_items):
            sz = format_size(num_bytes)
            if n_items == 1:
                return _("size_one_item", size=sz)
            return _("size_items", size=sz, items=n_items)

        def update_live_progress():
            sc = state["scanner"]
            cur_bytes = state["total_bytes"] + (sc.total_bytes if sc is not None else 0)
            cur_items = (
                state["total_files"]
                + state["total_dirs"]
                + ((sc.file_count + sc.dir_count) if sc is not None else 0)
            )
            size_val_lbl.set_text(format_size_line(cur_bytes, cur_items))

        def step_dialog():
            if state["cancelled"]:
                return False
            if state["scanner"] is not None:
                if state["scanner"].step(CHUNK_ENTRIES * 2):
                    res = state["scanner"].result()
                    state["total_bytes"] += res["bytes"]
                    state["total_files"] += res["files"]
                    state["total_dirs"] += 1 + res["dirs"]
                    state["top_items"].append((res["bytes"], state["current_name"] + "/"))
                    state["scanner"] = None
                now = time.monotonic()
                if (now - state["last_ui"]) >= 0.08:
                    state["last_ui"] = now
                    update_live_progress()
                return True

            if not state["entries"]:
                finish_dialog()
                return False

            entry = state["entries"].pop(0)
            try:
                st = entry.stat(follow_symlinks=False)
                if entry.is_dir(follow_symlinks=False):
                    state["current_name"] = entry.name
                    state["scanner"] = IncrementalDirScanner(entry.path, max_entries=None, max_seconds=None)
                else:
                    state["total_bytes"] += st.st_size
                    state["total_files"] += 1
                    state["top_items"].append((st.st_size, entry.name))
            except OSError:
                pass
            now = time.monotonic()
            if (now - state["last_ui"]) >= 0.08:
                state["last_ui"] = now
                update_live_progress()
            return True

        def finish_dialog():
            spinner.set_visible(False)
            total_items = state["total_files"] + state["total_dirs"]
            size_txt = format_size(state["total_bytes"])
            size_val_lbl.set_text(format_size_line(state["total_bytes"], total_items))

            state["top_items"].sort(key=lambda x: x[0], reverse=True)
            if state["top_items"]:
                for idx, (sz, name) in enumerate(state["top_items"][:5]):
                    sz_lbl = Gtk.Label(label=format_size(sz))
                    sz_lbl.set_xalign(1.0)
                    sz_lbl.add_css_class("nfs-top-size")
                    nm_lbl = Gtk.Label(label=name)
                    nm_lbl.set_xalign(0.0)
                    nm_lbl.set_hexpand(True)
                    nm_lbl.set_ellipsize(Pango.EllipsizeMode.END)
                    nm_lbl.set_max_width_chars(30)
                    top_grid.attach(sz_lbl, 0, idx, 1, 1)
                    top_grid.attach(nm_lbl, 1, idx, 1, 1)
                top_box.set_visible(True)

            try:
                mtime_ns = os.lstat(path).st_mtime_ns
                exact_res = {
                    "bytes": state["total_bytes"],
                    "files": state["total_files"],
                    "dirs": state["total_dirs"],
                    "truncated": False,
                    "cancelled": False,
                }
                self.cache.put(path, mtime_ns, exact_res)
                self._refresh_bound_labels(path, exact_res)
                if os.path.dirname(path) in self._sort_folders:
                    self._schedule_resort(immediate=True)
            except Exception:
                pass

        GLib.idle_add(step_dialog)
