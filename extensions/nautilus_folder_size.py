# Nautilus Folder Size — colonna «Dimensione cartella» e riepilogo spazio
# per Nautilus 51 (100% API ufficiale Nautilus 4.1).
#
# Funzionalità:
# - aggiunge la colonna opzionale «Dimensione cartella» nella vista Elenco;
# - calcola ricorsivamente la dimensione delle sottocartelle locali in background
#   (asincrono con `InfoProvider.update_file_info_full`, cancellabile al cambio
#   cartella, senza mai bloccare l'interfaccia);
# - evita di attraversare altri filesystem (st_dev) e di contare due volte gli
#   hardlink (st_ino); applica un budget rapido (50.000 voci / 2 s) mostrando
#   `> X GB` sulle cartelle enormi;
# - cache in memoria con controllo mtime + TTL per evitare ricalcoli inutili;
# - voce nel menu contestuale su una cartella: «Calcola dimensione esatta» con
#   riepilogo e top 5 elementi più pesanti.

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

COLUMN_NAME = "NautilusFolderSize::folder_size"
COLUMN_ATTR = "folder_size"

DEFAULT_MAX_ENTRIES = 50_000
DEFAULT_MAX_SECONDS = 2.0
CHUNK_ENTRIES = 350
MAX_TICK_SECONDS = 0.004  # max 4ms per idle tick -> GTK stays 60/120fps smooth
CACHE_TTL_SEC = 90.0
CACHE_MAX_ITEMS = 2048
MOUNT_CACHE_TTL = 30.0
COL_CHECK_TTL = 1.5
REMOTE_FS_PREFIXES = ("fuse", "autofs", "nfs", "cifs", "smb", "sshfs", "davfs", "9p")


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


class IncrementalDirScanner:
    """Scanner iterativo a passi brevi per `GLib.idle_add` (niente thread Python,
    nessun blocco del GIL in `nautilus-python` e UI sempre fluida)."""

    def __init__(self, root_path, max_entries=DEFAULT_MAX_ENTRIES, max_seconds=DEFAULT_MAX_SECONDS, same_dev=True):
        self.root_path = root_path
        self.max_entries = max_entries
        self.max_seconds = max_seconds
        self.same_dev = same_dev
        self.start = time.monotonic()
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
        "col_label": "Folder Size",
        "col_desc": "Total size of local folder contents",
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
        "col_label": "Dimensione cartella",
        "col_desc": "Dimensione totale del contenuto delle cartelle locali",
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
        "col_label": "Taille du dossier",
        "col_desc": "Taille totale du contenu des dossiers locaux",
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
        "col_label": "Ordnergröße",
        "col_desc": "Gesamtgröße des Inhalts lokaler Ordner",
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
        "col_label": "Tamaño de carpeta",
        "col_desc": "Tamaño total del contenido de las carpetas locales",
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
    Nautilus.ColumnProvider,
    Nautilus.InfoProvider,
    Nautilus.MenuProvider,
):
    def __init__(self):
        super().__init__()
        self.cache = SizeCache()
        # Lista di job attivi sul main loop (confronto diretto su `handle`, non `id(handle)`!)
        self.pending = []
        self.idle_source = 0
        self.css_installed = False
        self._remote_mounts = []
        self._mounts_checked = 0.0
        self._col_visible_cache = {}  # parent_dir -> (ts, bool)
        self._list_settings = None
        try:
            self._list_settings = Gio.Settings.new("org.gnome.nautilus.list-view")
            self._list_settings.connect(
                "changed::default-visible-columns", lambda *_: self._on_default_columns_changed()
            )
        except Exception:
            pass

    def _on_default_columns_changed(self):
        self._col_visible_cache.clear()
        try:
            cols = self._list_settings.get_strv("default-visible-columns")
            if COLUMN_NAME in cols:
                GLib.idle_add(self._invalidate_open_locations)
        except Exception:
            pass

    def _invalidate_open_locations(self):
        try:
            app = Gio.Application.get_default()
            if app is None:
                return False
            for win in app.get_windows():
                try:
                    slot = win.get_property("active-slot")
                    gfile = slot.get_property("location") if slot is not None else None
                except TypeError:
                    continue
                folder_path = gfile.get_path() if gfile is not None else None
                if not folder_path or self._on_remote_mount(folder_path) or not os.path.isdir(folder_path):
                    continue
                try:
                    with os.scandir(folder_path) as it:
                        for entry in it:
                            if entry.is_dir(follow_symlinks=False):
                                info = Nautilus.FileInfo.lookup(Gio.File.new_for_path(entry.path))
                                if info is not None:
                                    info.invalidate_extension_info()
                except OSError:
                    pass
        except Exception:
            pass
        return False

    def _on_remote_mount(self, path):
        now = time.monotonic()
        if (now - self._mounts_checked) > MOUNT_CACHE_TTL:
            self._remote_mounts = read_remote_mounts()
            self._mounts_checked = now
        return path_on_mounts(path, self._remote_mounts)

    def _is_column_enabled_for_parent(self, parent_dir):
        now = time.monotonic()
        cached = self._col_visible_cache.get(parent_dir)
        if cached is not None and (now - cached[0]) < COL_CHECK_TTL:
            return cached[1]

        enabled = False
        try:
            gparent = Gio.File.new_for_path(parent_dir)
            qinfo = gparent.query_info(
                "metadata::nautilus-list-view-columns",
                Gio.FileQueryInfoFlags.NONE,
                None,
            )
            if qinfo.has_attribute("metadata::nautilus-list-view-columns"):
                cols = qinfo.get_attribute_stringv("metadata::nautilus-list-view-columns")
                enabled = COLUMN_NAME in cols
            elif self._list_settings is not None:
                cols = self._list_settings.get_strv("default-visible-columns")
                enabled = COLUMN_NAME in cols
        except Exception:
            if self._list_settings is not None:
                try:
                    enabled = COLUMN_NAME in self._list_settings.get_strv("default-visible-columns")
                except Exception:
                    enabled = False

        if len(self._col_visible_cache) > 128:
            self._col_visible_cache.clear()
        self._col_visible_cache[parent_dir] = (now, enabled)
        return enabled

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

    # ColumnProvider

    def get_columns(self):
        return [
            Nautilus.Column(
                name=COLUMN_NAME,
                attribute=COLUMN_ATTR,
                label=_("col_label"),
                description=_("col_desc"),
            )
        ]

    # InfoProvider

    def update_file_info_full(self, provider, handle, closure, file_info):
        try:
            if not file_info.is_directory() or file_info.get_uri_scheme() != "file":
                file_info.add_string_attribute(COLUMN_ATTR, "")
                return Nautilus.OperationResult.COMPLETE

            gfile = file_info.get_location()
            path = gfile.get_path() if gfile is not None else None
            if not path or self._on_remote_mount(path):
                file_info.add_string_attribute(COLUMN_ATTR, "")
                return Nautilus.OperationResult.COMPLETE

            parent_dir = os.path.dirname(path)
            if parent_dir and not self._is_column_enabled_for_parent(parent_dir):
                file_info.add_string_attribute(COLUMN_ATTR, "")
                return Nautilus.OperationResult.COMPLETE

            if not os.path.isdir(path):
                file_info.add_string_attribute(COLUMN_ATTR, "")
                return Nautilus.OperationResult.COMPLETE

            try:
                mtime_ns = os.lstat(path).st_mtime_ns
            except OSError:
                file_info.add_string_attribute(COLUMN_ATTR, "")
                return Nautilus.OperationResult.COMPLETE

            cached = self.cache.get(path, mtime_ns)
            if cached is not None:
                file_info.add_string_attribute(
                    COLUMN_ATTR,
                    format_size(cached["bytes"], truncated=cached["truncated"]),
                )
                return Nautilus.OperationResult.COMPLETE

            scanner = IncrementalDirScanner(path)
            self.pending.append({
                "provider": provider,
                "handle": handle,
                "closure": closure,
                "file_info": file_info,
                "path": path,
                "mtime_ns": mtime_ns,
                "scanner": scanner,
            })
            if not self.idle_source:
                self.idle_source = GLib.idle_add(
                    self._process_pending, priority=GLib.PRIORITY_LOW
                )
            return Nautilus.OperationResult.IN_PROGRESS
        except Exception as e:
            log("errore update_file_info_full:", repr(e))
            return Nautilus.OperationResult.COMPLETE

    def cancel_update(self, _provider, handle):
        kept = []
        for job in self.pending:
            if job["handle"] == handle:
                job["scanner"].close()
            else:
                kept.append(job)
        self.pending = kept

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
            res = job["scanner"].result()
            self.cache.put(job["path"], job["mtime_ns"], res)
            text = format_size(res["bytes"], truncated=res["truncated"])
            try:
                job["file_info"].add_string_attribute(COLUMN_ATTR, text)
                Nautilus.info_provider_update_complete_invoke(
                    job["closure"],
                    job["provider"],
                    job["handle"],
                    Nautilus.OperationResult.COMPLETE,
                )
            except Exception as e:
                log("errore complete_invoke:", repr(e))

        if not self.pending:
            self.idle_source = 0
            return False
        return True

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
                self.cache.put(
                    path,
                    mtime_ns,
                    {
                        "bytes": state["total_bytes"],
                        "files": state["total_files"],
                        "dirs": state["total_dirs"],
                        "truncated": False,
                        "cancelled": False,
                    },
                )
                file_info.add_string_attribute(COLUMN_ATTR, size_txt)
                file_info.invalidate_extension_info()
            except Exception:
                pass

        GLib.idle_add(step_dialog)
