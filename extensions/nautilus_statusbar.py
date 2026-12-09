# Nautilus Statusbar — barra di stato in basso per Nautilus 51 (stile Dolphin / Nemo).
#
# Funzionalità:
# - conteggio elementi nella cartella corrente e riepilogo della selezione con
#   dimensione totale dei file selezionati;
# - spazio libero su disco del volume corrente con mini barra di utilizzo (avviso
#   arancione >85%, rosso >95%) e tooltip dettagliato;
# - slider dello zoom sincronizzato bidirezionalmente con la vista Griglia (5 step)
#   e la vista Elenco (3 step);
# - pulsante rapido per mostrare/nascondere i file nascosti;
# - inserita tramite `AdwToolbarView.add_bottom_bar()` (zero reparenting: coesiste
#   con `nautilus-terminal`, `nautilus-preview-panel` e `nautilus-folder-view`).
#
# ATTENZIONE: accede a widget/proprietà/azioni interni di Nautilus 51.1
# (`NautilusWindow`, `NautilusWindowSlot`, `NautilusFilesView`, `NautilusGridView`,
# `NautilusListView`, `icon-size`, `view.zoom-in/out`, `view.show-hidden-files`).
# Ogni accesso è difensivo così eventuali cambi in Nautilus 52+ non causano crash.

import json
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

from gi.repository import (  # type: ignore  # noqa: E402
    Adw,
    Gdk,
    Gio,
    GLib,
    GObject,
    Gtk,
    Nautilus,
    Pango,
)

DEBUG = bool(os.environ.get("NSB_DEBUG"))

CONFIG_DIR = os.path.join(
    os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"),
    "nautilus-statusbar",
)
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")

# Dimensioni icona di Nautilus 51 (come in nautilus-enums.h)
ICON_SIZES = {
    "grid": [48, 64, 96, 168, 256],
    "list": [16, 32, 64],
}
VIEW_TYPES = {"NautilusGridView": "grid", "NautilusListView": "list"}

MAX_STAT_ITEMS = 500
MAX_REMOTE_STAT_ITEMS = 50
DISK_CACHE_TTL = 5.0
MOUNT_CACHE_TTL = 30.0
REMOTE_FS_PREFIXES = ("fuse", "autofs", "nfs", "cifs", "smb", "sshfs", "davfs", "9p")


def read_remote_mounts(mounts_file="/proc/self/mounts"):
    mounts = []
    try:
        with open(mounts_file, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                fields = line.split()
                if len(fields) >= 3:
                    fstype = fields[2].lower()
                    if any(fstype.startswith(p) for p in REMOTE_FS_PREFIXES):
                        mp = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), fields[1])
                        mounts.append(mp)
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

STATUSBAR_CSS = """
.nsb-bar {
    padding: 2px 10px;
    min-height: 28px;
    border-top: 1px solid alpha(currentColor, 0.12);
    font-size: 0.85em;
}
.nsb-bar button {
    min-height: 22px;
    min-width: 22px;
    padding: 2px 5px;
}
.nsb-zoom-scale {
    min-width: 96px;
    margin: 0 2px;
}
.nsb-disk-bar {
    min-width: 60px;
}
.nsb-disk-bar trough {
    min-height: 6px;
    border-radius: 3px;
}
.nsb-disk-bar progress {
    min-height: 6px;
    border-radius: 3px;
}
.nsb-disk-warn progress {
    background-color: #e5a50a;
}
.nsb-disk-crit progress {
    background-color: #e01b24;
}
"""


TRANSLATIONS = {
    "en": {
        "empty_folder": "Empty folder",
        "one_item": "1 item",
        "n_items": "{n} items",
        "single_folder": "“{name}” (folder)",
        "single_file_size": "“{name}” — {size}",
        "single_name": "“{name}”",
        "n_files_selected": "{n} files selected ({size})",
        "n_folders_selected": "{n} folders selected",
        "one_folder": "1 folder",
        "n_folders": "{n} folders",
        "one_file": "1 file",
        "n_files": "{n} files",
        "mixed_selected": "{n} selected ({dirs}, {files} — {size})",
        "free_space": "{free} free",
        "disk_tooltip": "Used: {used} / {total} ({pct}%) · Free: {free}",
        "show_hidden_tooltip": "Show hidden files (Ctrl+H)",
        "icon_size_tooltip": "Icon size",
        "menu_show": "Status Bar",
        "menu_hide": "Status Bar",
        "menu_tip": "Show or hide the bottom status bar",
    },
    "it": {
        "empty_folder": "Cartella vuota",
        "one_item": "1 elemento",
        "n_items": "{n} elementi",
        "single_folder": "«{name}» (cartella)",
        "single_file_size": "«{name}» — {size}",
        "single_name": "«{name}»",
        "n_files_selected": "{n} file selezionati ({size})",
        "n_folders_selected": "{n} cartelle selezionate",
        "one_folder": "1 cartella",
        "n_folders": "{n} cartelle",
        "one_file": "1 file",
        "n_files": "{n} file",
        "mixed_selected": "{n} selezionati ({dirs}, {files} — {size})",
        "free_space": "{free} liberi",
        "disk_tooltip": "Usati: {used} / {total} ({pct}%) · Liberi: {free}",
        "show_hidden_tooltip": "Mostra file nascosti (Ctrl+H)",
        "icon_size_tooltip": "Dimensione icone",
        "menu_show": "Barra di stato",
        "menu_hide": "Barra di stato",
        "menu_tip": "Mostra o nasconde la barra di stato in basso",
    },
    "fr": {
        "empty_folder": "Dossier vide",
        "one_item": "1 élément",
        "n_items": "{n} éléments",
        "single_folder": "« {name} » (dossier)",
        "single_file_size": "« {name} » — {size}",
        "single_name": "« {name} »",
        "n_files_selected": "{n} fichiers sélectionnés ({size})",
        "n_folders_selected": "{n} dossiers sélectionnés",
        "one_folder": "1 dossier",
        "n_folders": "{n} dossiers",
        "one_file": "1 fichier",
        "n_files": "{n} fichiers",
        "mixed_selected": "{n} sélectionnés ({dirs}, {files} — {size})",
        "free_space": "{free} libres",
        "disk_tooltip": "Utilisés : {used} / {total} ({pct} %) · Libres : {free}",
        "show_hidden_tooltip": "Afficher les fichiers cachés (Ctrl+H)",
        "icon_size_tooltip": "Taille des icônes",
        "menu_show": "Barre d’état",
        "menu_hide": "Barre d’état",
        "menu_tip": "Afficher ou masquer la barre d’état en bas",
    },
    "de": {
        "empty_folder": "Leerer Ordner",
        "one_item": "1 Objekt",
        "n_items": "{n} Objekte",
        "single_folder": "„{name}“ (Ordner)",
        "single_file_size": "„{name}“ — {size}",
        "single_name": "„{name}“",
        "n_files_selected": "{n} Dateien ausgewählt ({size})",
        "n_folders_selected": "{n} Ordner ausgewählt",
        "one_folder": "1 Ordner",
        "n_folders": "{n} Ordner",
        "one_file": "1 Datei",
        "n_files": "{n} Dateien",
        "mixed_selected": "{n} ausgewählt ({dirs}, {files} — {size})",
        "free_space": "{free} frei",
        "disk_tooltip": "Belegt: {used} / {total} ({pct} %) · Frei: {free}",
        "show_hidden_tooltip": "Verborgene Dateien anzeigen (Strg+H)",
        "icon_size_tooltip": "Symbolgröße",
        "menu_show": "Statusleiste",
        "menu_hide": "Statusleiste",
        "menu_tip": "Untere Statusleiste anzeigen oder ausblenden",
    },
    "es": {
        "empty_folder": "Carpeta vacía",
        "one_item": "1 elemento",
        "n_items": "{n} elementos",
        "single_folder": "«{name}» (carpeta)",
        "single_file_size": "«{name}» — {size}",
        "single_name": "«{name}»",
        "n_files_selected": "{n} archivos seleccionados ({size})",
        "n_folders_selected": "{n} carpetas seleccionadas",
        "one_folder": "1 carpeta",
        "n_folders": "{n} carpetas",
        "one_file": "1 archivo",
        "n_files": "{n} archivos",
        "mixed_selected": "{n} seleccionados ({dirs}, {files} — {size})",
        "free_space": "{free} libres",
        "disk_tooltip": "Usado: {used} / {total} ({pct} %) · Libre: {free}",
        "show_hidden_tooltip": "Mostrar archivos ocultos (Ctrl+H)",
        "icon_size_tooltip": "Tamaño de iconos",
        "menu_show": "Barra de estado",
        "menu_hide": "Barra de estado",
        "menu_tip": "Mostrar u ocultar la barra de estado inferior",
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


def _decimal_point():
    try:
        return locale.localeconv().get("decimal_point") or "."
    except Exception:
        return "."


def log(*args):
    if DEBUG:
        print("[statusbar]", *args, file=sys.stderr, flush=True)


# --- logica pura (testabile senza Nautilus) -------------------------------------------


def format_size(num_bytes, decimal_point=None):
    if num_bytes < 0:
        return "0 B"
    if num_bytes < 1000:
        return f"{num_bytes} B"
    dec = _decimal_point() if decimal_point is None else decimal_point
    units = ("kB", "MB", "GB", "TB", "PB")
    val = float(num_bytes)
    for unit in units:
        val /= 1000.0
        if val < 1000.0 or unit == units[-1]:
            if val >= 100.0:
                return f"{val:.0f} {unit}"
            return f"{val:.1f} {unit}".replace(".", dec)
    return f"{num_bytes} B"


def format_selection_summary(total_items, selected_items, approx_size=False, lang=None, folder_details=None):
    """Genera il testo compatto a sinistra della barra di stato.
    `selected_items`: lista di tuple `(name, is_dir, size_or_none)`.
    `folder_details`: testo tra parentesi opzionale letto da `NautilusFloatingBar:details-label`
    (es. `(containing 5 items)`, `(containing a total of 12 items)`)."""
    details = (folder_details or "").strip()
    n_sel = len(selected_items)
    if n_sel == 0:
        if total_items == 0:
            return _("empty_folder", lang=lang)
        if total_items == 1:
            return _("one_item", lang=lang)
        return _("n_items", lang=lang, n=total_items)

    if n_sel == 1:
        name, is_dir, size = selected_items[0]
        if is_dir:
            if details:
                return f"{_('single_name', lang=lang, name=name)} {details}"
            return _("single_folder", lang=lang, name=name)
        if size is not None:
            return _("single_file_size", lang=lang, name=name, size=format_size(size))
        if details:
            return f"{_('single_name', lang=lang, name=name)} {details}"
        return _("single_name", lang=lang, name=name)

    n_dirs = sum(1 for _, is_dir, _ in selected_items if is_dir)
    n_files = n_sel - n_dirs
    total_size = sum(sz for _, is_dir, sz in selected_items if not is_dir and sz is not None)
    size_str = ("> " if approx_size else "") + format_size(total_size)

    if n_dirs == 0:
        return _("n_files_selected", lang=lang, n=n_files, size=size_str)
    if n_files == 0:
        base = _("n_folders_selected", lang=lang, n=n_dirs)
        return f"{base} {details}" if details else base
    dir_lbl = _("one_folder", lang=lang) if n_dirs == 1 else _("n_folders", lang=lang, n=n_dirs)
    file_lbl = _("one_file", lang=lang) if n_files == 1 else _("n_files", lang=lang, n=n_files)
    return _("mixed_selected", lang=lang, n=n_sel, dirs=dir_lbl, files=file_lbl, size=size_str)


def disk_usage_for_path(path):
    """Restituisce dict {total, free, used, fraction} per il volume di `path`, o None."""
    if not path or not os.path.exists(path):
        return None
    try:
        st = os.statvfs(path)
    except OSError:
        return None
    total = st.f_blocks * st.f_frsize
    if total <= 0:
        return None
    free = st.f_bavail * st.f_frsize
    used = max(0, total - st.f_bfree * st.f_frsize)
    fraction = min(1.0, max(0.0, used / total))
    return {"total": total, "free": free, "used": used, "fraction": fraction}


def disk_usage_from_fs_info(info):
    """Converte un `Gio.FileInfo` di `query_filesystem_info` in {total, free, used, fraction}."""
    if info is None or not info.has_attribute("filesystem::size"):
        return None
    total = info.get_attribute_uint64("filesystem::size")
    if total <= 0:
        return None
    free = info.get_attribute_uint64("filesystem::free") if info.has_attribute("filesystem::free") else 0
    if info.has_attribute("filesystem::used"):
        used = info.get_attribute_uint64("filesystem::used")
    else:
        used = max(0, total - free)
    fraction = min(1.0, max(0.0, used / total))
    return {"total": total, "free": free, "used": used, "fraction": fraction}


def zoom_index_for_icon_size(view, icon_size):
    sizes = ICON_SIZES[view]
    return min(range(len(sizes)), key=lambda i: abs(sizes[i] - icon_size))


def load_config(path=CONFIG_PATH):
    cfg = {"visible": True}
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, dict) and isinstance(raw.get("visible"), bool):
            cfg["visible"] = raw["visible"]
    except (OSError, ValueError):
        pass
    return cfg


def save_config(cfg, path=CONFIG_PATH):
    try:
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"visible": bool(cfg.get("visible", True))}, f, indent=2)
            f.write("\n")
        os.replace(tmp, path)
    except OSError as e:
        log("impossibile salvare config:", repr(e))


# --- accesso ai widget interni di Nautilus --------------------------------------------


def type_name(obj):
    return obj.__gtype__.name


def walk(widget):
    yield widget
    child = widget.get_first_child()
    while child is not None:
        yield from walk(child)
        child = child.get_next_sibling()


def find_by_type(widget, name):
    for w in walk(widget):
        if type_name(w) == name:
            return w
    return None


def find_content_toolbar_and_tab_view(window):
    """Trova (content_toolbar_view, tab_view) di `NautilusWindow` senza scendere
    nelle viste file. Funziona anche se `nautilus-terminal` o `nautilus-preview-panel`
    hanno già avvolto i contenitori."""
    tab_view = None
    stack = [window]
    while stack:
        w = stack.pop()
        if isinstance(w, Adw.TabView):
            tab_view = w
            break
        child = w.get_first_child()
        while child is not None:
            stack.append(child)
            child = child.get_next_sibling()

    if tab_view is None:
        return None

    parent = tab_view.get_parent()
    while parent is not None and parent is not window:
        if isinstance(parent, Adw.ToolbarView):
            return (parent, tab_view)
        parent = parent.get_parent()
    return None


def inject_view_menu_toggle(window, action_name, label, accel=None):
    """Aggiunge una voce checkable nella sezione condivisa del menu View Options
    (`NautilusViewControls`), senza toccare il menu contestuale dello sfondo."""
    stack = [window]
    seen_menus = set()
    while stack:
        w = stack.pop()
        if isinstance(w, Adw.TabView):
            continue
        if type_name(w) == "NautilusViewControls":
            split_btn = w.get_child()
            popover = split_btn.get_popover() if isinstance(split_btn, Adw.SplitButton) else None
            menu = popover.get_menu_model() if isinstance(popover, Gtk.PopoverMenu) else None
            if isinstance(menu, Gio.Menu) and hash(menu) not in seen_menus:
                seen_menus.add(hash(menu))
                section = None
                for i in range(menu.get_n_items()):
                    v = menu.get_item_attribute_value(i, "x-panels-section", None)
                    if v is not None and v.get_boolean():
                        section = menu.get_item_link(i, Gio.MENU_LINK_SECTION)
                        break
                if section is None:
                    section = Gio.Menu()
                    sec_item = Gio.MenuItem.new_section(None, section)
                    sec_item.set_attribute_value("x-panels-section", GLib.Variant("b", True))
                    menu.append_item(sec_item)
                full_action = f"win.{action_name}"
                already = any(
                    (a := section.get_item_attribute_value(i, "action", None)) is not None
                    and a.get_string() == full_action
                    for i in range(section.get_n_items())
                )
                if not already:
                    it = Gio.MenuItem.new(label, full_action)
                    if accel:
                        it.set_attribute_value("accel", GLib.Variant("s", accel))
                    section.append_item(it)
            continue
        child = w.get_first_child()
        while child is not None:
            stack.append(child)
            child = child.get_next_sibling()


def active_slot_of(win):
    try:
        return win.get_property("active-slot")
    except TypeError:
        return None


def slot_location(slot):
    try:
        return slot.get_property("location")
    except TypeError:
        return None


def find_view_and_model(slot):
    """Restituisce (files_view, list_base_widget, view_kind, gtk_selection_model)."""
    if slot is None:
        return (None, None, None, None)
    fv = find_by_type(slot, "NautilusFilesView")
    if fv is None:
        return (None, None, None, None)

    list_base = None
    view_kind = None
    model = None
    for w in walk(fv):
        tname = type_name(w)
        if list_base is None and tname in VIEW_TYPES:
            list_base = w
            view_kind = VIEW_TYPES[tname]
        if model is None and isinstance(w, (Gtk.GridView, Gtk.ListView)):
            m = w.get_model()
            if m is not None:
                model = m
        if list_base is not None and model is not None:
            break
    return (fv, list_base, view_kind, model)


def extract_selected_from_model(model, max_stat_items=MAX_STAT_ITEMS):
    """Legge la selezione corrente dal `Gtk.SelectionModel` di Nautilus.
    Restituisce (total_items, selected_list, approx_flag)."""
    if model is None:
        return (0, [], False)
    total = model.get_n_items()
    bitset = model.get_selection()
    if bitset is None:
        return (total, [], False)
    n_sel = bitset.get_size()
    if n_sel == 0:
        return (total, [], False)

    selected = []
    approx = n_sel > max_stat_items
    ok, it, pos = Gtk.BitsetIter.init_first(bitset)
    count = 0
    while ok and count < max_stat_items:
        raw = model.get_item(pos)
        if isinstance(raw, Gtk.TreeListRow):
            raw = raw.get_item()
        nfile = None
        if raw is not None:
            try:
                nfile = raw.get_property("file")
            except TypeError:
                nfile = raw if isinstance(raw, Nautilus.FileInfo) else None

        if nfile is not None:
            try:
                name = nfile.get_name()
                is_dir = nfile.is_directory()
                size = None
                if not is_dir:
                    gfile = nfile.get_location()
                    path = gfile.get_path() if gfile is not None else None
                    if path:
                        try:
                            size = os.lstat(path).st_size
                        except OSError:
                            size = None
                selected.append((name, is_dir, size))
            except Exception:
                pass
        count += 1
        ok, pos = it.next()

    return (total, selected, approx)


# --- barra di stato per singola finestra ----------------------------------------------


class WindowStatusbar:
    def __init__(self, manager, win, content_toolbar_view, tab_view):
        self.manager = manager
        self.win = win
        self.toolbar_view = content_toolbar_view
        self.tab_view = tab_view
        self.destroyed = False

        self.attached_slots = set()
        self.bound_model = None
        self.model_handlers = []
        self.bound_list_base = None
        self.zoom_handler = 0
        self.floating_bars = {}
        self.bound_floating_bar = None
        self._floating_details = ""
        self._floating_stale = True
        self.current_view_kind = None
        self.updating_zoom = False
        self.updating_hidden = False
        self.refresh_idle = 0
        self.refresh_disk_needed = True
        self.disk_cancellable = None
        self.disk_cache = {}
        self.last_disk_uri = None
        self._remote_mounts = []
        self._mounts_checked = 0.0

        self.build_bar()
        self.toolbar_view.add_bottom_bar(self.bar)
        self.setup_view_menu()
        self.set_visible(self.manager.config["visible"])
        self.connect_signals()
        self.schedule_refresh()
        log("barra di stato agganciata alla finestra", id(win))

    def setup_view_menu(self):
        self.toggle_action = Gio.SimpleAction.new_stateful(
            "nsb-toggle", None, GLib.Variant("b", bool(self.manager.config["visible"]))
        )
        self.toggle_action.connect("activate", lambda *_: self.manager.toggle_visible())
        if hasattr(self.win, "add_action"):
            self.win.add_action(self.toggle_action)
        inject_view_menu_toggle(self.win, "nsb-toggle", _("menu_show"))

    def build_bar(self):
        self.bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.bar.add_css_class("nsb-bar")

        # Sinistra: riepilogo cartella / selezione
        self.info_label = Gtk.Label(label="")
        self.info_label.set_xalign(0.0)
        self.info_label.set_hexpand(True)
        self.info_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.info_label.add_css_class("dim-label")
        self.bar.append(self.info_label)

        # Centro-destra: spazio libero su disco
        self.disk_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.disk_box.set_valign(Gtk.Align.CENTER)

        self.disk_label = Gtk.Label(label="")
        self.disk_label.add_css_class("dim-label")
        self.disk_box.append(self.disk_label)

        self.disk_progress = Gtk.ProgressBar()
        self.disk_progress.set_valign(Gtk.Align.CENTER)
        self.disk_progress.add_css_class("nsb-disk-bar")
        self.disk_box.append(self.disk_progress)
        self.bar.append(self.disk_box)

        sep1 = Gtk.Separator(orientation=Gtk.Orientation.VERTICAL)
        sep1.set_margin_top(4)
        sep1.set_margin_bottom(4)
        self.bar.append(sep1)

        # Toggle file nascosti
        self.hidden_btn = Gtk.ToggleButton()
        self.hidden_btn.set_icon_name("view-reveal-symbolic")
        self.hidden_btn.add_css_class("flat")
        self.hidden_btn.set_focusable(False)
        self.hidden_btn.set_tooltip_text(_("show_hidden_tooltip"))
        self.hidden_btn.connect("toggled", self.on_hidden_toggled)
        self.bar.append(self.hidden_btn)

        # Slider dello zoom
        self.zoom_adj = Gtk.Adjustment(value=2, lower=0, upper=4, step_increment=1, page_increment=1)
        self.zoom_scale = Gtk.Scale(
            orientation=Gtk.Orientation.HORIZONTAL,
            adjustment=self.zoom_adj,
        )
        self.zoom_scale.set_draw_value(False)
        self.zoom_scale.set_round_digits(0)
        self.zoom_scale.set_digits(0)
        self.zoom_scale.set_focusable(False)
        self.zoom_scale.set_size_request(96, -1)
        self.zoom_scale.set_tooltip_text(_("icon_size_tooltip"))
        self.zoom_scale.add_css_class("nsb-zoom-scale")
        self.zoom_scale.connect("value-changed", self.on_zoom_slider_changed)
        self.bar.append(self.zoom_scale)

    def set_visible(self, visible):
        self.bar.set_visible(visible)
        if hasattr(self, "toggle_action"):
            self.toggle_action.set_state(GLib.Variant("b", bool(visible)))
        self._sync_all_floating_bars()
        if visible:
            self.schedule_refresh(refresh_disk=True)

    def is_visible(self):
        return self.bar.get_visible()

    def connect_signals(self):
        self.win.connect("notify::active-slot", lambda *_: self.on_slot_switch())
        self.tab_view.connect(
            "page-attached",
            lambda _tv, page, _pos: self.attach_slot(page.get_child()),
        )
        for i in range(self.tab_view.get_n_pages()):
            self.attach_slot(self.tab_view.get_nth_page(i).get_child())
        self.sync_hidden_button()

    def attach_slot(self, slot):
        if slot is None or type_name(slot) != "NautilusWindowSlot":
            return
        key = hash(slot)
        if key in self.attached_slots:
            return
        self.attached_slots.add(key)
        slot.connect("notify::location", lambda s, *_: self.on_slot_updated(s))
        slot.connect("notify::loading", lambda s, *_: self.on_slot_updated(s))
        slot.weak_ref(self._forget_slot, key)

    def _forget_slot(self, key):
        self.attached_slots.discard(key)

    def on_slot_switch(self):
        slot = active_slot_of(self.win)
        if slot is not None:
            self.attach_slot(slot)
        self._floating_stale = True
        self._floating_details = ""
        self.schedule_refresh(refresh_disk=True)

    def on_slot_updated(self, slot):
        if slot is active_slot_of(self.win):
            self._floating_stale = True
            self._floating_details = ""
            self.schedule_refresh(refresh_disk=True)

    def _iter_floating_descendants(self, fb):
        def _children(parent):
            out = []
            c = parent.get_first_child()
            while c is not None:
                out.append(c)
                c = c.get_next_sibling()
            return out

        stack = list(reversed(_children(fb)))
        while stack:
            w = stack.pop()
            yield w
            if isinstance(w, Gtk.Button):
                continue
            for c in reversed(_children(w)):
                stack.append(c)

    def _floating_bar_labels_widgets(self, fb):
        """Restituisce i `Gtk.Label` di `NautilusFloatingBar` (`[primary, details]`) escludendo
        eventuali etichette dentro `Gtk.Button`. Le proprietà GObject di Nautilus sono write-only."""
        return [w for w in self._iter_floating_descendants(fb) if isinstance(w, Gtk.Label)]

    def _floating_bar_is_busy(self, fb):
        for w in self._iter_floating_descendants(fb):
            if isinstance(w, Gtk.Button) or "Spinner" in type_name(w):
                try:
                    if w.get_visible():
                        return True
                except Exception:
                    pass
        return False

    def _sync_floating_bar_visibility(self, fb):
        if fb is None:
            return
        try:
            if not self.is_visible() or self.destroyed:
                fb.set_child_visible(True)
                return
            # Nasconde la floating bar nativa per le info di selezione (doppione della statusbar),
            # lasciandola visibile solo durante loading/ricerca (spinner o pulsante Stop).
            fb.set_child_visible(self._floating_bar_is_busy(fb))
        except Exception:
            pass

    def _sync_all_floating_bars(self):
        for fb, _conns in list(self.floating_bars.values()):
            self._sync_floating_bar_visibility(fb)

    def _read_floating_labels(self, fb):
        if fb is None or self._floating_bar_is_busy(fb):
            return ("", "")
        labels = self._floating_bar_labels_widgets(fb)
        primary = ""
        details = ""
        if len(labels) >= 1 and labels[0].get_visible():
            primary = (labels[0].get_text() or "").strip()
        if len(labels) >= 2 and labels[1].get_visible():
            details = (labels[1].get_text() or "").strip()
        return (primary, details)

    def _on_floating_bar_updated(self, fb):
        self._sync_floating_bar_visibility(fb)
        if self.destroyed or fb is not self.bound_floating_bar:
            return
        primary, details = self._read_floating_labels(fb)
        if primary and details:
            self._floating_details = details
            self._floating_stale = False
            self.schedule_refresh(refresh_disk=False)
        elif not primary:
            if self._floating_details:
                self._floating_details = ""
                self.schedule_refresh(refresh_disk=False)

    def _attach_floating_bar(self, fb):
        if fb is None:
            return
        key = hash(fb)
        if key not in self.floating_bars:
            conns = []
            try:
                conns.append((fb, fb.connect("notify::visible", lambda b, *_: self._on_floating_bar_updated(b))))
            except TypeError:
                pass
            for w in self._iter_floating_descendants(fb):
                if isinstance(w, Gtk.Label):
                    for sig in ("notify::label", "notify::visible"):
                        try:
                            conns.append((w, w.connect(sig, lambda *_a, b=fb: self._on_floating_bar_updated(b))))
                        except TypeError:
                            pass
                elif isinstance(w, Gtk.Button) or "Spinner" in type_name(w):
                    try:
                        conns.append((w, w.connect("notify::visible", lambda *_a, b=fb: self._sync_floating_bar_visibility(b))))
                    except TypeError:
                        pass
            self.floating_bars[key] = (fb, conns)
            fb.weak_ref(self._forget_floating_bar, key)
        self._sync_floating_bar_visibility(fb)

    def _forget_floating_bar(self, key):
        entry = self.floating_bars.pop(key, None)
        if entry is not None and entry[0] is self.bound_floating_bar:
            self.bound_floating_bar = None

    def _on_selection_changed(self):
        self._floating_stale = True
        self._floating_details = ""
        self.schedule_refresh(refresh_disk=False)

    def _unbind_model(self):
        if self.bound_model is not None:
            for hid in self.model_handlers:
                try:
                    self.bound_model.disconnect(hid)
                except Exception:
                    pass
            self.bound_model = None
            self.model_handlers = []

    def _unbind_list_base(self):
        if self.bound_list_base is not None and self.zoom_handler:
            try:
                self.bound_list_base.disconnect(self.zoom_handler)
            except Exception:
                pass
            self.zoom_handler = 0
            self.bound_list_base = None

    def _bind_active_view(self):
        slot = active_slot_of(self.win)
        fv, list_base, view_kind, model = find_view_and_model(slot)

        if model is not self.bound_model:
            self._unbind_model()
            if model is not None:
                self.bound_model = model
                self.model_handlers = [
                    model.connect("selection-changed", lambda *_: self._on_selection_changed()),
                    model.connect("items-changed", lambda *_: self.schedule_refresh(refresh_disk=True)),
                ]

        fb = find_by_type(fv, "NautilusFloatingBar") if fv is not None else None
        if fb is not None:
            self._attach_floating_bar(fb)
        self.bound_floating_bar = fb

        if list_base is not self.bound_list_base:
            self._unbind_list_base()
            if list_base is not None:
                self.bound_list_base = list_base
                try:
                    self.zoom_handler = list_base.connect(
                        "notify::icon-size",
                        lambda *_: self.sync_zoom_slider(),
                    )
                except TypeError:
                    self.zoom_handler = 0

        self.current_view_kind = view_kind
        return (slot, fv, list_base, view_kind, model)

    def _on_remote_mount(self, path):
        now = time.monotonic()
        if (now - self._mounts_checked) > MOUNT_CACHE_TTL:
            self._remote_mounts = read_remote_mounts()
            self._mounts_checked = now
        return path_on_mounts(path, self._remote_mounts)

    def schedule_refresh(self, refresh_disk=True):
        if self.destroyed:
            return
        if refresh_disk:
            self.refresh_disk_needed = True
        if self.refresh_idle:
            return
        self.refresh_idle = GLib.idle_add(self._do_refresh)

    def _do_refresh(self):
        self.refresh_idle = 0
        refresh_disk = self.refresh_disk_needed
        self.refresh_disk_needed = False
        if self.destroyed or not self.bar.get_visible():
            return False
        try:
            slot, _fv, list_base, view_kind, model = self._bind_active_view()
            loc = slot_location(slot) if slot is not None else None
            loc_path = loc.get_path() if loc is not None else None
            max_stats = MAX_REMOTE_STAT_ITEMS if (loc_path and self._on_remote_mount(loc_path)) else MAX_STAT_ITEMS
            total, selected, approx = extract_selected_from_model(model, max_stat_items=max_stats)
            folder_details = self._resolve_folder_details(selected)
            self.info_label.set_label(
                format_selection_summary(total, selected, approx, folder_details=folder_details)
            )
            if refresh_disk:
                self.update_disk_space(slot)
            self.sync_zoom_slider(list_base, view_kind)
            self.sync_hidden_button()
        except Exception as e:
            log("errore _do_refresh:", repr(e))
        return False

    def _resolve_folder_details(self, selected):
        if not selected:
            return ""
        if not self._floating_stale and self._floating_details:
            return self._floating_details
        fb = self.bound_floating_bar
        if fb is None:
            return ""
        primary, details = self._read_floating_labels(fb)
        if not primary or not details:
            return ""
        # Verifica che `primary-label` della floating bar corrisponda alla selezione attuale
        if len(selected) == 1:
            if selected[0][0] and selected[0][0] in primary:
                self._floating_details = details
                self._floating_stale = False
                return details
        elif str(len(selected)) in primary:
            self._floating_details = details
            self._floating_stale = False
            return details
        return ""

    def _apply_disk_usage(self, usage):
        if self.destroyed:
            return
        if usage is None:
            self.disk_box.set_visible(False)
            return

        self.disk_box.set_visible(True)
        free_txt = format_size(usage["free"])
        used_txt = format_size(usage["used"])
        total_txt = format_size(usage["total"])
        pct = int(round(usage["fraction"] * 100))
        self.disk_label.set_label(_("free_space", free=free_txt))
        self.disk_progress.set_fraction(usage["fraction"])
        self.disk_box.set_tooltip_text(
            _("disk_tooltip", used=used_txt, total=total_txt, pct=pct, free=free_txt)
        )
        self.disk_progress.remove_css_class("nsb-disk-warn")
        self.disk_progress.remove_css_class("nsb-disk-crit")
        if usage["fraction"] >= 0.95:
            self.disk_progress.add_css_class("nsb-disk-crit")
        elif usage["fraction"] >= 0.85:
            self.disk_progress.add_css_class("nsb-disk-warn")

    def _cancel_disk_query(self):
        if self.disk_cancellable is not None:
            try:
                self.disk_cancellable.cancel()
            except Exception:
                pass
            self.disk_cancellable = None

    def update_disk_space(self, slot):
        loc = slot_location(slot) if slot is not None else None
        path = loc.get_path() if loc is not None else None
        if loc is None or not path:
            self._cancel_disk_query()
            self.last_disk_uri = None
            self._apply_disk_usage(None)
            return

        uri = loc.get_uri()
        now = time.monotonic()
        cached = self.disk_cache.get(uri)
        if cached is not None and (now - cached[0]) < DISK_CACHE_TTL:
            self.last_disk_uri = uri
            self._apply_disk_usage(cached[1])
            return

        if uri == self.last_disk_uri and self.disk_cancellable is not None:
            return

        self._cancel_disk_query()
        self.last_disk_uri = uri
        cancellable = Gio.Cancellable()
        self.disk_cancellable = cancellable
        try:
            loc.query_filesystem_info_async(
                "filesystem::size,filesystem::free,filesystem::used",
                GLib.PRIORITY_LOW,
                cancellable,
                self._on_disk_info_ready,
                uri,
            )
        except Exception as e:
            log("errore query_filesystem_info_async:", repr(e))
            self.disk_cancellable = None

    def _on_disk_info_ready(self, gfile, res, uri):
        try:
            info = gfile.query_filesystem_info_finish(res)
            usage = disk_usage_from_fs_info(info)
        except GLib.Error as e:
            if e.matches(Gio.io_error_quark(), Gio.IOErrorEnum.CANCELLED):
                return
            usage = None
        except Exception:
            usage = None

        if len(self.disk_cache) > 64:
            self.disk_cache.clear()
        self.disk_cache[uri] = (time.monotonic(), usage)
        if uri == self.last_disk_uri:
            self.disk_cancellable = None
            self._apply_disk_usage(usage)

    def sync_zoom_slider(self, list_base=None, view_kind=None):
        if list_base is None:
            list_base = self.bound_list_base
        if view_kind is None:
            view_kind = self.current_view_kind
        if list_base is None or view_kind not in ICON_SIZES:
            self.zoom_scale.set_visible(False)
            return

        self.zoom_scale.set_visible(True)
        try:
            icon_size = list_base.get_property("icon-size")
        except TypeError:
            return
        max_idx = len(ICON_SIZES[view_kind]) - 1
        idx = zoom_index_for_icon_size(view_kind, icon_size)

        self.updating_zoom = True
        try:
            if self.zoom_adj.get_upper() != max_idx:
                self.zoom_adj.set_upper(max_idx)
            if int(round(self.zoom_adj.get_value())) != idx:
                self.zoom_adj.set_value(idx)
        finally:
            self.updating_zoom = False

    def on_zoom_slider_changed(self, scale):
        if self.updating_zoom or self.destroyed:
            return
        try:
            slot = active_slot_of(self.win)
            fv, list_base, view_kind, _model = find_view_and_model(slot)
            if fv is None or list_base is None or view_kind not in ICON_SIZES:
                return
            current_idx = zoom_index_for_icon_size(view_kind, list_base.get_property("icon-size"))
            target_idx = int(round(scale.get_value()))
            steps = target_idx - current_idx
            if steps == 0:
                return
            action = "view.zoom-in" if steps > 0 else "view.zoom-out"
            for _ in range(abs(steps)):
                fv.activate_action(action, None)
        except Exception as e:
            log("errore zoom slider:", repr(e))

    def sync_hidden_button(self):
        val = self.manager.get_show_hidden()
        if val is None:
            return
        self.updating_hidden = True
        try:
            if self.hidden_btn.get_active() != val:
                self.hidden_btn.set_active(val)
        finally:
            self.updating_hidden = False

    def on_hidden_toggled(self, btn):
        if self.updating_hidden or self.destroyed:
            return
        try:
            slot = active_slot_of(self.win)
            fv = find_by_type(slot, "NautilusFilesView") if slot is not None else None
            if fv is not None:
                fv.activate_action("view.show-hidden-files", None)
            else:
                self.manager.set_show_hidden(btn.get_active())
        except Exception as e:
            log("errore toggle hidden:", repr(e))

    def cleanup(self):
        if self.destroyed:
            return
        self.destroyed = True
        self._cancel_disk_query()
        if self.refresh_idle:
            GLib.source_remove(self.refresh_idle)
            self.refresh_idle = 0
        self._unbind_model()
        self._unbind_list_base()
        for fb, conns in list(self.floating_bars.values()):
            for obj, hid in conns:
                try:
                    obj.disconnect(hid)
                except Exception:
                    pass
            try:
                fb.set_child_visible(True)
            except Exception:
                pass
        self.floating_bars.clear()
        self.bound_floating_bar = None
        win = self.win
        self.win = None
        self.toolbar_view = None
        self.tab_view = None
        if win is not None:
            self.manager.forget_window(win)


# --- gestore globale ------------------------------------------------------------------


class StatusbarManager:
    def __init__(self):
        self.config = load_config()
        self.windows = {}
        self.app = None
        self.css_installed = False

        self.fc_settings = None
        try:
            self.fc_settings = Gio.Settings.new("org.gtk.gtk4.Settings.FileChooser")
            self.fc_settings.connect("changed::show-hidden", lambda *_: self.on_hidden_setting_changed())
        except Exception as e:
            log("impossibile leggere FileChooser settings:", repr(e))

        GLib.idle_add(self.attach_to_app)

    def get_show_hidden(self):
        if self.fc_settings is None:
            return None
        try:
            return self.fc_settings.get_boolean("show-hidden")
        except Exception:
            return None

    def set_show_hidden(self, value):
        if self.fc_settings is not None:
            try:
                self.fc_settings.set_boolean("show-hidden", bool(value))
            except Exception:
                pass

    def on_hidden_setting_changed(self):
        for ws in list(self.windows.values()):
            try:
                ws.sync_hidden_button()
                ws.schedule_refresh()
            except Exception:
                pass

    def install_css(self):
        if self.css_installed:
            return
        display = Gdk.Display.get_default()
        if display is None:
            return
        provider = Gtk.CssProvider()
        provider.load_from_string(STATUSBAR_CSS)
        Gtk.StyleContext.add_provider_for_display(
            display,
            provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )
        self.css_installed = True

    def attach_to_app(self):
        app = Gio.Application.get_default()
        if app is None:
            return True
        self.app = app
        self.install_css()
        app.connect("window-added", lambda _a, win: self.attach_window(win))
        app.connect("window-removed", self.on_window_removed)
        for win in app.get_windows():
            self.attach_window(win)
        log("collegato all'applicazione", app.get_application_id())
        return False

    def attach_window(self, win):
        try:
            if type_name(win) != "NautilusWindow":
                return
            key = hash(win)
            if key in self.windows:
                return
            found = find_content_toolbar_and_tab_view(win)
            if found is None:
                return
            toolbar_view, tab_view = found
            self.windows[key] = WindowStatusbar(self, win, toolbar_view, tab_view)
        except Exception as e:
            log("errore attach_window:", repr(e))

    def on_window_removed(self, _app, win):
        ws = self.windows.get(hash(win))
        if ws is not None:
            ws.cleanup()

    def forget_window(self, win):
        self.windows.pop(hash(win), None)

    def toggle_visible(self):
        new_vis = not self.config["visible"]
        self.config["visible"] = new_vis
        save_config(self.config)
        for ws in list(self.windows.values()):
            try:
                ws.set_visible(new_vis)
            except Exception:
                pass


_manager = None


def manager():
    global _manager
    if _manager is None:
        _manager = StatusbarManager()
    return _manager


class NautilusStatusbarExtension(GObject.GObject, Nautilus.MenuProvider):
    def __init__(self):
        super().__init__()
        manager()

    def get_background_items(self, _current_folder):
        return []

    def get_file_items(self, _files):
        return []
