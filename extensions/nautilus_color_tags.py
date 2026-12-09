# Nautilus Color Tags — tag colorati stile macOS Finder salvati nei metadati GVFS
# (`MenuProvider`, `ColumnProvider`, `InfoProvider` + visibilità dinamica della colonna
# «Tag» nella vista Elenco solo nelle cartelle che contengono almeno un elemento taggato).
#
# Funzionalità:
# - assegna uno o più tag colorati (🔴 Rosso, 🟠 Arancione, 🟡 Giallo, 🟢 Verde, 🔵 Blu,
#   🟣 Viola, ⚪ Grigio) a file e cartelle dal menu contestuale «Tag colorati»;
# - i tag sono salvati nel metadato GVFS `metadata::color-tags` (locale in
#   `~/.local/share/gvfs-metadata/`, sopravvive a spostamenti e rinomine in Nautilus);
# - espone la colonna «Tag» nella vista Elenco con pallini colorati + nomi localizzati,
#   mostrata dinamicamente per singola scheda / pannello Split View solo quando almeno
#   un elemento visibile ha un tag (compare/scompare in tempo reale aggiungendo o
#   rimuovendo tag);
# - supporta selezione singola e multipla (spunta `✓` se tutti gli elementi hanno il tag,
#   `–` se solo alcuni, clic per aggiungere o rimuovere) e «Rimuovi tutti i tag»;
# - nomi dei tag personalizzabili opzionalmente in `~/.config/nautilus-color-tags/config.json`
#   (es. `{"labels": {"red": "Urgente", "green": "Fatto"}}`).

import json
import os
import re
import sys
import time

import gi

gi.require_version("GObject", "2.0")
gi.require_version("Gio", "2.0")
gi.require_version("Nautilus", "4.1")

from gi.repository import Gio, GLib, GObject, Nautilus  # type: ignore  # noqa: E402

try:
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gtk  # type: ignore  # noqa: E402

    HAS_GTK = True
except (ValueError, ImportError):
    Adw = None  # type: ignore
    Gtk = None  # type: ignore
    HAS_GTK = False

DEBUG = bool(os.environ.get("NCT_DEBUG"))

METADATA_KEY = "metadata::color-tags"
COLUMN_NAME = "NautilusColorTags::tags"
COLUMN_ATTR = "color_tags"
COLUMN_IDS = (COLUMN_NAME, COLUMN_ATTR)
FOLDER_VISIBLE_COLS_KEY = "metadata::nautilus-list-view-visible-columns"
WINDOW_TYPE = "NautilusWindow"
SLOT_TYPE = "NautilusWindowSlot"
FUSE_TTL = 30.0
REMOTE_FS_PREFIXES = ("fuse", "autofs", "nfs", "cifs", "smb", "sshfs", "davfs", "9p")

CONFIG_DIR = os.path.join(
    os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"),
    "nautilus-color-tags",
)
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")

# Ordine canonico stile macOS Finder: (id, pallino Unicode)
COLOR_DEFS = (
    ("red", "🔴"),
    ("orange", "🟠"),
    ("yellow", "🟡"),
    ("green", "🟢"),
    ("blue", "🔵"),
    ("purple", "🟣"),
    ("gray", "⚪"),
)
COLOR_ORDER = {cid: idx for idx, (cid, _dot) in enumerate(COLOR_DEFS)}
COLOR_DOTS = {cid: dot for cid, dot in COLOR_DEFS}

TRANSLATIONS = {
    "en": {
        "col_label": "Tags",
        "col_desc": "Color tags assigned to files and folders",
        "menu_tags": "Color Tags",
        "menu_tags_tip": "Assign or remove color tags",
        "menu_clear": "Clear All Tags",
        "menu_clear_tip": "Remove all color tags from selected items",
        "tag_red": "Red",
        "tag_orange": "Orange",
        "tag_yellow": "Yellow",
        "tag_green": "Green",
        "tag_blue": "Blue",
        "tag_purple": "Purple",
        "tag_gray": "Gray",
    },
    "it": {
        "col_label": "Tag",
        "col_desc": "Tag colorati assegnati a file e cartelle",
        "menu_tags": "Tag colorati",
        "menu_tags_tip": "Assegna o rimuove tag colorati",
        "menu_clear": "Rimuovi tutti i tag",
        "menu_clear_tip": "Rimuove tutti i tag colorati dagli elementi selezionati",
        "tag_red": "Rosso",
        "tag_orange": "Arancione",
        "tag_yellow": "Giallo",
        "tag_green": "Verde",
        "tag_blue": "Blu",
        "tag_purple": "Viola",
        "tag_gray": "Grigio",
    },
    "fr": {
        "col_label": "Étiquettes",
        "col_desc": "Étiquettes de couleur attribuées aux fichiers et dossiers",
        "menu_tags": "Étiquettes de couleur",
        "menu_tags_tip": "Attribuer ou retirer des étiquettes de couleur",
        "menu_clear": "Effacer toutes les étiquettes",
        "menu_clear_tip": "Retirer toutes les étiquettes de couleur des éléments sélectionnés",
        "tag_red": "Rouge",
        "tag_orange": "Orange",
        "tag_yellow": "Jaune",
        "tag_green": "Vert",
        "tag_blue": "Bleu",
        "tag_purple": "Violet",
        "tag_gray": "Gris",
    },
    "de": {
        "col_label": "Tags",
        "col_desc": "Farb-Tags für Dateien und Ordner",
        "menu_tags": "Farb-Tags",
        "menu_tags_tip": "Farb-Tags zuweisen oder entfernen",
        "menu_clear": "Alle Tags entfernen",
        "menu_clear_tip": "Alle Farb-Tags von den ausgewählten Objekten entfernen",
        "tag_red": "Rot",
        "tag_orange": "Orange",
        "tag_yellow": "Gelb",
        "tag_green": "Grün",
        "tag_blue": "Blau",
        "tag_purple": "Lila",
        "tag_gray": "Grau",
    },
    "es": {
        "col_label": "Etiquetas",
        "col_desc": "Etiquetas de color asignadas a archivos y carpetas",
        "menu_tags": "Etiquetas de color",
        "menu_tags_tip": "Asignar o quitar etiquetas de color",
        "menu_clear": "Quitar todas las etiquetas",
        "menu_clear_tip": "Quitar todas las etiquetas de color de los elementos seleccionados",
        "tag_red": "Rojo",
        "tag_orange": "Naranja",
        "tag_yellow": "Amarillo",
        "tag_green": "Verde",
        "tag_blue": "Azul",
        "tag_purple": "Morado",
        "tag_gray": "Gris",
    },
}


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


def log(*args):
    if DEBUG:
        print("[color-tags]", *args, file=sys.stderr, flush=True)


# --- logica pura (testabile senza Nautilus) -------------------------------------------


_LABELS_CACHE = {"path": None, "mtime_ns": None, "labels": {}}


def load_custom_labels(path=CONFIG_PATH):
    """Legge eventuali etichette personalizzate da `config.json` (`{"labels": {"red": "Urgent"}}`),
    con cache invalidata automaticamente via `st_mtime_ns`."""
    try:
        mtime_ns = os.stat(path).st_mtime_ns
    except OSError:
        if _LABELS_CACHE["path"] == path and _LABELS_CACHE["mtime_ns"] is None:
            return _LABELS_CACHE["labels"]
        _LABELS_CACHE.update({"path": path, "mtime_ns": None, "labels": {}})
        return {}

    if _LABELS_CACHE["path"] == path and _LABELS_CACHE["mtime_ns"] == mtime_ns:
        return _LABELS_CACHE["labels"]

    labels = {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, dict) and isinstance(raw.get("labels"), dict):
            for cid, text in raw["labels"].items():
                if cid in COLOR_ORDER and isinstance(text, str) and text.strip():
                    labels[cid] = text.strip()
    except (OSError, ValueError):
        pass
    _LABELS_CACHE.update({"path": path, "mtime_ns": mtime_ns, "labels": labels})
    return labels


def tag_label(color_id, custom_labels=None, lang=None):
    if custom_labels and color_id in custom_labels:
        return custom_labels[color_id]
    return _(f"tag_{color_id}", lang=lang)


def parse_tags(raw):
    """Converte la stringa GVFS (es. `'blue,red'`) nella lista canonica deduplicata
    e ordinata secondo `COLOR_DEFS`."""
    if not raw or not isinstance(raw, str):
        return []
    seen = set()
    for part in raw.split(","):
        cid = part.strip().lower()
        if cid in COLOR_ORDER:
            seen.add(cid)
    return sorted(seen, key=lambda c: COLOR_ORDER[c])


def serialize_tags(tags):
    """Serializza una sequenza di tag in stringa canonica (`'red,blue'`) o `''`."""
    cleaned = sorted({c for c in tags if c in COLOR_ORDER}, key=lambda c: COLOR_ORDER[c])
    return ",".join(cleaned)


def toggle_tag_for_selection(tag_lists, color_id):
    """Calcola la nuova lista di tag per ciascun file selezionato:
    - se TUTTI gli elementi hanno già `color_id`, lo rimuove da tutti;
    - altrimenti lo aggiunge a tutti."""
    if color_id not in COLOR_ORDER:
        return [list(t) for t in tag_lists]
    all_have = bool(tag_lists) and all(color_id in t for t in tag_lists)
    result = []
    for t in tag_lists:
        s = set(t)
        if all_have:
            s.discard(color_id)
        else:
            s.add(color_id)
        result.append(sorted(s, key=lambda c: COLOR_ORDER[c]))
    return result


def format_tags_column(tags, custom_labels=None, lang=None):
    """Formatta i tag per la colonna «Tag» della vista Elenco."""
    ordered = sorted({c for c in tags if c in COLOR_ORDER}, key=lambda c: COLOR_ORDER[c])
    if not ordered:
        return ""
    dots = "".join(COLOR_DOTS[c] for c in ordered)
    names = ", ".join(tag_label(c, custom_labels=custom_labels, lang=lang) for c in ordered)
    return f"{dots} {names}"


def format_menu_item_label(color_id, state, custom_labels=None, lang=None):
    """Formatta la voce del sottomenu (`state`: `'all' | 'some' | 'none'`)."""
    dot = COLOR_DOTS[color_id]
    name = tag_label(color_id, custom_labels=custom_labels, lang=lang)
    if state == "all":
        return f"✓ {dot} {name}"
    if state == "some":
        return f"– {dot} {name}"
    return f"{dot} {name}"


# --- lettura/scrittura metadati GVFS --------------------------------------------------


def read_file_tags(gfile):
    if gfile is None:
        return []
    try:
        info = gfile.query_info(METADATA_KEY, Gio.FileQueryInfoFlags.NONE, None)
        if info.has_attribute(METADATA_KEY):
            return parse_tags(info.get_attribute_string(METADATA_KEY))
    except Exception:
        pass
    return []


def write_file_tags(gfile, tags):
    if gfile is None:
        return False
    raw = serialize_tags(tags)
    try:
        if raw:
            gfile.set_attribute_string(METADATA_KEY, raw, Gio.FileQueryInfoFlags.NONE, None)
        else:
            gfile.set_attribute(
                METADATA_KEY, Gio.FileAttributeType.INVALID, None, Gio.FileQueryInfoFlags.NONE, None
            )
        return True
    except Exception as e:
        log("errore scrittura metadato:", repr(e))
        return False


def unescape_mount(path):
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), path)


def read_remote_mounts(mounts_file="/proc/self/mounts"):
    """Restituisce i mount point FUSE, autofs o di rete da non enumerare."""
    mounts = []
    try:
        with open(mounts_file, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                fields = line.split()
                if len(fields) >= 3:
                    fstype = fields[2].lower()
                    if any(fstype.startswith(p) for p in REMOTE_FS_PREFIXES):
                        mounts.append(unescape_mount(fields[1]))
    except OSError:
        pass
    return mounts


def path_on_mounts(path, mounts):
    if not path or not mounts:
        return False
    for m in mounts:
        if m and (path == m or (m != "/" and path.startswith(m.rstrip("/") + "/"))):
            return True
    return False


def folder_has_tags(folder_path, is_remote_fn=None):
    """True se almeno un figlio diretto di `folder_path` ha `metadata::color-tags`."""
    if not folder_path:
        return False
    if is_remote_fn is not None and is_remote_fn(folder_path):
        return False
    if not os.path.isdir(folder_path):
        return False
    try:
        gdir = Gio.File.new_for_path(folder_path)
        enum = gdir.enumerate_children(
            f"standard::name,{METADATA_KEY}",
            Gio.FileQueryInfoFlags.NOFOLLOW_SYMLINKS,
            None,
        )
    except Exception:
        return False
    try:
        while True:
            info = enum.next_file(None)
            if info is None:
                return False
            if info.has_attribute(METADATA_KEY) and parse_tags(info.get_attribute_string(METADATA_KEY)):
                return True
    except Exception:
        return False
    finally:
        try:
            enum.close(None)
        except Exception:
            pass


# --- accesso difensivo ai widget interni di Nautilus per la colonna dinamica ----------


def _type_name(obj):
    return GObject.type_name(obj.__gtype__) if obj is not None else ""


def window_slots_of(window):
    """Tutti i NautilusWindowSlot di una finestra (schede di AdwTabView + pannelli
    affiancati come Split View), senza scendere dentro gli slot."""
    if not HAS_GTK or window is None:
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
    if not HAS_GTK or window is None:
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
    if not HAS_GTK or slot is None:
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


def find_column_by_id(column_view, col_ids=COLUMN_IDS):
    if column_view is None:
        return None
    cols = column_view.get_columns()
    if cols is None:
        return None
    for i in range(cols.get_n_items()):
        col = cols.get_item(i)
        if col is not None and col.get_id() in col_ids:
            return col
    return None


def folder_column_override(folder_path, col_name=COLUMN_NAME, is_remote_fn=None):
    """Restituisce True/False se la cartella ha un override esplicito in
    `metadata::nautilus-list-view-visible-columns`, oppure None se usa il default globale."""
    if not folder_path:
        return None
    if is_remote_fn is not None and is_remote_fn(folder_path):
        return None
    try:
        info = Gio.File.new_for_path(folder_path).query_info(
            FOLDER_VISIBLE_COLS_KEY, Gio.FileQueryInfoFlags.NONE, None
        )
        if info.has_attribute(FOLDER_VISIBLE_COLS_KEY):
            return col_name in info.get_attribute_stringv(FOLDER_VISIBLE_COLS_KEY)
    except Exception:
        pass
    return None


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


# --- estensione Nautilus --------------------------------------------------------------


class ColorTagsExtension(
    GObject.GObject,
    Nautilus.ColumnProvider,
    Nautilus.InfoProvider,
    Nautilus.MenuProvider,
):
    def __init__(self):
        super().__init__()
        self._enabled = True
        self._remote_mounts = []
        self._mounts_checked = 0.0
        self._windows = set()
        self._tab_views = set()
        self._scan_idles = {}
        # hash(slot) -> {"folder": Optional[str], "desired": bool, "tree_tagged": bool}
        self._slots = {}
        self._hidden_slots = set()
        self._col_to_slot = {}
        self._applying_col = 0
        self._sync_idle = 0
        self._sync_recheck = False
        self._prefs_settings = None
        self._list_settings = None
        self._app = None
        self._init_list_settings()
        if HAS_GTK:
            GLib.idle_add(self._attach_to_app)

    def _init_list_settings(self):
        if self._list_settings is not None:
            return
        try:
            self._list_settings = Gio.Settings.new("org.gnome.nautilus.list-view")
            cols = self._list_settings.get_strv("default-visible-columns")
            self._enabled = COLUMN_NAME in cols
            self._list_settings.connect(
                "changed::default-visible-columns", self._on_default_columns_changed
            )
        except Exception:
            self._list_settings = None

    def _on_default_columns_changed(self, *_args):
        if self._list_settings is None:
            return
        try:
            cols = self._list_settings.get_strv("default-visible-columns")
            enabled = COLUMN_NAME in cols
        except Exception:
            return
        changed = enabled != self._enabled
        self._enabled = enabled
        if HAS_GTK:
            self._schedule_sync_all(recheck=True, reset_tree=not enabled)
        if changed:
            GLib.idle_add(self._invalidate_open_locations)

    def _invalidate_open_locations(self):
        try:
            seen_dirs = set()
            for slot in self._all_slots():
                folder_path = slot_local_path(slot)
                if (
                    not folder_path
                    or folder_path in seen_dirs
                    or self._on_remote_mount(folder_path)
                    or not os.path.isdir(folder_path)
                ):
                    continue
                seen_dirs.add(folder_path)
                try:
                    with os.scandir(folder_path) as it:
                        for entry in it:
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
        if now - self._mounts_checked > FUSE_TTL:
            self._remote_mounts = read_remote_mounts()
            self._mounts_checked = now
        return path_on_mounts(path, self._remote_mounts)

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
        self._init_list_settings()

    def _attach_window(self, win):
        if not HAS_GTK or _type_name(win) != WINDOW_TYPE:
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
        if slot is None:
            return
        self._attach_slot(slot)
        self._sync_slot(slot, recheck=False)

    def _attach_slot(self, slot):
        if slot is None or _type_name(slot) != SLOT_TYPE:
            return
        key = hash(slot)
        if key in self._slots:
            return
        self._slots[key] = {"folder": None, "desired": False, "tree_tagged": False}
        slot.connect("notify::location", self._on_slot_location_changed)
        try:
            slot.connect("notify::loading", self._on_slot_loading_changed)
        except TypeError:
            pass
        slot.weak_ref(self._forget_slot, key)
        self._sync_slot(slot, recheck=True)

    def _forget_slot(self, key):
        self._slots.pop(key, None)
        self._hidden_slots.discard(key)

    def _on_slot_location_changed(self, slot, _pspec):
        self._sync_slot(slot, recheck=True)

    def _on_slot_loading_changed(self, slot, _pspec):
        self._sync_slot(slot, recheck=False)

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

    def _set_column_visible(self, col, visible):
        if col is None or col.get_visible() == visible:
            return
        self._applying_col += 1
        try:
            col.set_visible(visible)
        finally:
            self._applying_col -= 1

    def _is_enabled_for_folder(self, folder_path):
        override = folder_column_override(folder_path, COLUMN_NAME, self._on_remote_mount)
        if override is not None:
            return override
        return self._enabled

    def _on_column_visible_changed(self, col, _pspec):
        if self._applying_col:
            return
        slot_key = self._col_to_slot.get(hash(col))
        rec = self._slots.get(slot_key) if slot_key is not None else None
        if rec is None:
            return
        override = folder_column_override(rec["folder"], COLUMN_NAME, self._on_remote_mount)
        if override is False:
            rec["desired"] = False
            self._hidden_slots.discard(slot_key)
            if col.get_visible():
                self._set_column_visible(col, False)
            return
        desired = rec["desired"]
        if col.get_visible() != desired:
            self._set_column_visible(col, desired)

    def _forget_col(self, col_key):
        self._col_to_slot.pop(col_key, None)

    def _watch_column(self, col, slot_key):
        col_key = hash(col)
        if col_key in self._col_to_slot:
            self._col_to_slot[col_key] = slot_key
            return
        self._col_to_slot[col_key] = slot_key
        col.connect("notify::visible", self._on_column_visible_changed)
        col.weak_ref(self._forget_col, col_key)

    def _sync_slot(self, slot, recheck=True, reset_tree=False):
        try:
            key = hash(slot)
            rec = self._slots.get(key)
            if rec is None:
                return
            folder = slot_local_path(slot)
            if folder != rec["folder"]:
                rec["folder"] = folder
                rec["tree_tagged"] = False
                recheck = True
            elif reset_tree:
                rec["tree_tagged"] = False
            enabled_here = self._is_enabled_for_folder(folder)
            if not enabled_here:
                desired = False
            elif recheck:
                desired = bool(rec["tree_tagged"]) or folder_has_tags(folder, self._on_remote_mount)
            else:
                desired = rec["desired"]
            rec["desired"] = desired
            if enabled_here and folder and not desired:
                self._hidden_slots.add(key)
            else:
                self._hidden_slots.discard(key)

            cv = find_column_view(slot)
            col = find_column_by_id(cv)
            if col is not None:
                self._watch_column(col, key)
                self._set_column_visible(col, desired)
        except Exception as e:
            log("errore _sync_slot:", repr(e))

    def _schedule_sync_all(self, recheck=False, reset_tree=False):
        self._sync_recheck = self._sync_recheck or recheck
        if reset_tree:
            for rec in self._slots.values():
                rec["tree_tagged"] = False
        if self._sync_idle:
            return

        def _run():
            self._sync_idle = 0
            do_recheck = self._sync_recheck
            self._sync_recheck = False
            for slot in self._all_slots():
                self._attach_slot(slot)
                self._sync_slot(slot, recheck=do_recheck)
            return False

        self._sync_idle = GLib.idle_add(_run)

    def _note_tagged_path(self, path):
        """Se un elemento con tag (anche in una sottocartella espansa in vista ad albero)
        appartiene a uno slot con colonna nascosta, mostra subito la colonna Tag."""
        if not path or not self._hidden_slots or not self._enabled:
            return
        matched = False
        for key in list(self._hidden_slots):
            rec = self._slots.get(key)
            if rec is None:
                self._hidden_slots.discard(key)
                continue
            folder = rec["folder"]
            if folder and (path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)):
                rec["tree_tagged"] = True
                rec["desired"] = True
                self._hidden_slots.discard(key)
                matched = True
        if matched:
            self._schedule_sync_all(recheck=False)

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

    def update_file_info(self, file_info):
        try:
            if not self._enabled:
                file_info.add_string_attribute(COLUMN_ATTR, "")
                return
            if file_info.get_uri_scheme() != "file":
                file_info.add_string_attribute(COLUMN_ATTR, "")
                return
            gfile = file_info.get_location()
            tags = read_file_tags(gfile)
            if tags:
                custom = load_custom_labels()
                file_info.add_string_attribute(
                    COLUMN_ATTR, format_tags_column(tags, custom_labels=custom)
                )
                self._note_tagged_path(gfile.get_path())
            else:
                file_info.add_string_attribute(COLUMN_ATTR, "")
        except Exception as e:
            log("errore update_file_info:", repr(e))

    # MenuProvider

    def get_file_items(self, files):
        try:
            if not self._enabled or not files:
                return []
            valid = []
            for f in files:
                if f.get_uri_scheme() != "file":
                    return []
                gfile = f.get_location()
                if gfile is None or not gfile.get_path():
                    return []
                valid.append((f, gfile))

            custom = load_custom_labels()
            tag_lists = [read_file_tags(gf) for _f, gf in valid]
            any_tagged = any(bool(tl) for tl in tag_lists)

            top_item = Nautilus.MenuItem(
                name="NautilusColorTags::Menu",
                label=_("menu_tags"),
                tip=_("menu_tags_tip"),
            )
            submenu = Nautilus.Menu()
            top_item.set_submenu(submenu)

            for cid, _dot in COLOR_DEFS:
                count_with = sum(1 for tl in tag_lists if cid in tl)
                if count_with == len(tag_lists):
                    state = "all"
                elif count_with > 0:
                    state = "some"
                else:
                    state = "none"

                mi = Nautilus.MenuItem(
                    name=f"NautilusColorTags::Toggle::{cid}",
                    label=format_menu_item_label(cid, state, custom_labels=custom),
                )
                mi.connect(
                    "activate",
                    lambda *_, targets=valid, color=cid: self._on_toggle_color(targets, color),
                )
                submenu.append_item(mi)

            if any_tagged:
                clear_mi = Nautilus.MenuItem(
                    name="NautilusColorTags::ClearAll",
                    label=_("menu_clear"),
                    tip=_("menu_clear_tip"),
                )
                clear_mi.connect(
                    "activate",
                    lambda *_, targets=valid: self._on_clear_all(targets),
                )
                submenu.append_item(clear_mi)

            return [top_item]
        except Exception as e:
            log("errore get_file_items:", repr(e))
            return []

    def get_background_items(self, _current_folder):
        return []

    def _on_toggle_color(self, targets, color_id):
        current = [read_file_tags(gf) for _f, gf in targets]
        updated = toggle_tag_for_selection(current, color_id)
        any_removed = False
        added_paths = []
        for (finfo, gfile), old_tags, new_tags in zip(targets, current, updated):
            if write_file_tags(gfile, new_tags):
                finfo.invalidate_extension_info()
                if new_tags:
                    p = gfile.get_path()
                    if p:
                        added_paths.append(p)
                elif old_tags:
                    any_removed = True
        if HAS_GTK:
            if any_removed:
                self._schedule_sync_all(recheck=True, reset_tree=True)
            else:
                for p in added_paths:
                    self._note_tagged_path(p)
                self._schedule_sync_all(recheck=True)

    def _on_clear_all(self, targets):
        changed = False
        for finfo, gfile in targets:
            if write_file_tags(gfile, []):
                finfo.invalidate_extension_info()
                changed = True
        if HAS_GTK and changed:
            self._schedule_sync_all(recheck=True, reset_tree=True)
