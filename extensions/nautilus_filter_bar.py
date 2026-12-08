# Nautilus Filter Bar — barra filtro istantanea sulla cartella corrente (stile Dolphin Ctrl+I).
#
# Funzionalità:
# - apre con `Ctrl+I` (o dal menu Opzioni vista -> Barra filtro) una barretta compatta
#   in basso sopra la barra di stato che filtra al volo i file della cartella corrente
#   senza cambiare vista e senza avviare una ricerca ricorsiva;
# - supporta testo semplice (substring), wildcard glob (`*.pdf`, `*.jpg;*.png`, `img_??.png`)
#   ed espressioni regolari (`.*`), oltre a maiuscole/minuscole (`Aa`), opzione per mantenere
#   sempre visibili le cartelle e blocco filtro tra cartelle (lucchetto);
# - stato indipendente per ogni scheda (`NautilusWindowSlot`), azzeramento automatico al
#   cambio cartella (se non bloccato) e all'avvio della ricerca `Ctrl+F`;
# - usa la proprietà nativa `filter` (`Gtk.Filter`) di `NautilusWindowSlot` /
#   `NautilusViewModel`, quindi zero overhead quando chiusa o vuota e piena coesistenza
#   con `nautilus-statusbar`, `nautilus-terminal` e `nautilus-preview-panel`.
#
# ATTENZIONE: accede a widget/proprietà interni di Nautilus 50–51 (`NautilusWindow`,
# `NautilusWindowSlot`, `NautilusFilesView`, `NautilusViewModel`, proprietà `filter` e
# `search-visible`). Ogni accesso è difensivo così eventuali cambi in versioni future
# degradano in modo sicuro senza crash.

import fnmatch
import json
import os
import re
import sys

import gi

gi.require_version("GObject", "2.0")
gi.require_version("Gio", "2.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Nautilus", "4.1")

from gi.repository import (  # type: ignore  # noqa: E402
    Adw,
    Gdk,
    Gio,
    GLib,
    GObject,
    Gtk,
    Nautilus,
)

DEBUG = bool(os.environ.get("NFB_DEBUG"))

CONFIG_DIR = os.path.join(
    os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"),
    "nautilus-filter-bar",
)
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")

FILTER_DEBOUNCE_MS = 35
GLOB_CHARS = ("*", "?")
COLOR_TAGS_METADATA_KEY = "metadata::color-tags"
TAG_COLOR_DEFS = (
    ("red", "🔴"),
    ("orange", "🟠"),
    ("yellow", "🟡"),
    ("green", "🟢"),
    ("blue", "🔵"),
    ("purple", "🟣"),
    ("gray", "⚪"),
)
TAG_COLOR_ORDER = {cid: idx for idx, (cid, _dot) in enumerate(TAG_COLOR_DEFS)}
TAG_COLOR_DOTS = {cid: dot for cid, dot in TAG_COLOR_DEFS}

FILTERBAR_CSS = """
.nfb-bar {
    padding: 4px 8px;
    min-height: 34px;
    border-top: 1px solid alpha(currentColor, 0.12);
}
.nfb-entry {
    min-height: 26px;
}
.nfb-bar button,
.nfb-bar togglebutton {
    min-height: 26px;
    min-width: 26px;
    padding: 2px 6px;
}
.nfb-toggle-text {
    font-size: 0.85em;
    font-weight: 600;
    font-family: monospace;
}
.nfb-count {
    font-size: 0.85em;
    min-width: 48px;
}
.nfb-count-zero {
    color: var(--warning-color, #e5a50a);
    font-weight: 600;
}
.nfb-count-err {
    color: var(--error-color, #e01b24);
    font-weight: 600;
}
.nfb-tags-popover {
    padding: 6px;
}
.nfb-tags-active {
    background-color: alpha(var(--accent-bg-color, #3584e4), 0.18);
}
"""

TRANSLATIONS = {
    "en": {
        "placeholder": "Filter current folder (e.g. *.pdf, report)…",
        "placeholder_regex": "Filter with regular expression…",
        "case_tooltip": "Match case",
        "regex_tooltip": "Regular expression",
        "keep_folders_tooltip": "Always show folders",
        "sticky_tooltip": "Keep filter when changing folders",
        "close_tooltip": "Close filter bar (Esc)",
        "matches_of": "{shown} / {total}",
        "matches_n": "{shown} shown",
        "invalid_regex": "Invalid regex",
        "invalid_regex_tip": "Invalid regular expression: {error}",
        "menu_show": "Filter Bar",
        "menu_tip": "Filter items in the current folder (Ctrl+I)",
        "tags_tooltip": "Filter by color tags",
        "tags_clear": "Clear tag filter",
        "tag_red": "Red",
        "tag_orange": "Orange",
        "tag_yellow": "Yellow",
        "tag_green": "Green",
        "tag_blue": "Blue",
        "tag_purple": "Purple",
        "tag_gray": "Gray",
    },
    "it": {
        "placeholder": "Filtra nella cartella corrente (es. *.pdf, report)…",
        "placeholder_regex": "Filtra con espressione regolare…",
        "case_tooltip": "Distingui maiuscole/minuscole",
        "regex_tooltip": "Espressione regolare (regex)",
        "keep_folders_tooltip": "Mostra sempre le cartelle",
        "sticky_tooltip": "Mantieni il filtro cambiando cartella",
        "close_tooltip": "Chiudi barra filtro (Esc)",
        "matches_of": "{shown} / {total}",
        "matches_n": "{shown} visibili",
        "invalid_regex": "Regex non valida",
        "invalid_regex_tip": "Espressione regolare non valida: {error}",
        "menu_show": "Barra filtro",
        "menu_tip": "Filtra i file nella cartella corrente (Ctrl+I)",
        "tags_tooltip": "Filtra per tag colorati",
        "tags_clear": "Rimuovi filtro tag",
        "tag_red": "Rosso",
        "tag_orange": "Arancione",
        "tag_yellow": "Giallo",
        "tag_green": "Verde",
        "tag_blue": "Blu",
        "tag_purple": "Viola",
        "tag_gray": "Grigio",
    },
    "fr": {
        "placeholder": "Filtrer le dossier actuel (ex. *.pdf, rapport)…",
        "placeholder_regex": "Filtrer avec une expression régulière…",
        "case_tooltip": "Respecter la casse",
        "regex_tooltip": "Expression régulière",
        "keep_folders_tooltip": "Toujours afficher les dossiers",
        "sticky_tooltip": "Conserver le filtre lors du changement de dossier",
        "close_tooltip": "Fermer la barre de filtre (Échap)",
        "matches_of": "{shown} / {total}",
        "matches_n": "{shown} affichés",
        "invalid_regex": "Regex invalide",
        "invalid_regex_tip": "Expression régulière invalide : {error}",
        "menu_show": "Barre de filtre",
        "menu_tip": "Filtrer les éléments du dossier actuel (Ctrl+I)",
        "tags_tooltip": "Filtrer par étiquettes de couleur",
        "tags_clear": "Effacer le filtre d’étiquettes",
        "tag_red": "Rouge",
        "tag_orange": "Orange",
        "tag_yellow": "Jaune",
        "tag_green": "Vert",
        "tag_blue": "Bleu",
        "tag_purple": "Violet",
        "tag_gray": "Gris",
    },
    "de": {
        "placeholder": "Aktuellen Ordner filtern (z. B. *.pdf, Bericht)…",
        "placeholder_regex": "Mit regulärem Ausdruck filtern…",
        "case_tooltip": "Groß-/Kleinschreibung beachten",
        "regex_tooltip": "Regulärer Ausdruck",
        "keep_folders_tooltip": "Ordner immer anzeigen",
        "sticky_tooltip": "Filter beim Ordnerwechsel beibehalten",
        "close_tooltip": "Filterleiste schließen (Esc)",
        "matches_of": "{shown} / {total}",
        "matches_n": "{shown} angezeigt",
        "invalid_regex": "Ungültiger Regex",
        "invalid_regex_tip": "Ungültiger regulärer Ausdruck: {error}",
        "menu_show": "Filterleiste",
        "menu_tip": "Elemente im aktuellen Ordner filtern (Strg+I)",
        "tags_tooltip": "Nach Farb-Tags filtern",
        "tags_clear": "Tag-Filter leeren",
        "tag_red": "Rot",
        "tag_orange": "Orange",
        "tag_yellow": "Gelb",
        "tag_green": "Grün",
        "tag_blue": "Blau",
        "tag_purple": "Lila",
        "tag_gray": "Grau",
    },
    "es": {
        "placeholder": "Filtrar carpeta actual (ej. *.pdf, informe)…",
        "placeholder_regex": "Filtrar con expresión regular…",
        "case_tooltip": "Distinguir mayúsculas y minúsculas",
        "regex_tooltip": "Expresión regular",
        "keep_folders_tooltip": "Mostrar siempre las carpetas",
        "sticky_tooltip": "Mantener el filtro al cambiar de carpeta",
        "close_tooltip": "Cerrar barra de filtro (Esc)",
        "matches_of": "{shown} / {total}",
        "matches_n": "{shown} visibles",
        "invalid_regex": "Regex no válida",
        "invalid_regex_tip": "Expresión regular no válida: {error}",
        "menu_show": "Barra de filtro",
        "menu_tip": "Filtrar elementos en la carpeta actual (Ctrl+I)",
        "tags_tooltip": "Filtrar por etiquetas de color",
        "tags_clear": "Limpiar filtro de etiquetas",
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
        print("[filter-bar]", *args, file=sys.stderr, flush=True)


# --- logica pura (testabile senza Nautilus) -------------------------------------------


def is_glob_pattern(pattern):
    """Restituisce True se `pattern` contiene metacaratteri wildcard (`*`, `?`, `[...]`)."""
    if not pattern:
        return False
    if any(ch in pattern for ch in GLOB_CHARS):
        return True
    lbr = pattern.find("[")
    return lbr != -1 and pattern.find("]", lbr + 1) != -1


def parse_color_tags(raw):
    if not raw or not isinstance(raw, str):
        return set()
    return {p.strip().lower() for p in raw.split(",") if p.strip().lower() in TAG_COLOR_ORDER}


def is_color_tags_extension_loaded():
    """Rileva senza dipendenze hard se `nautilus_color_tags` è caricata in Nautilus."""
    return "nautilus_color_tags" in sys.modules


def color_tag_custom_labels():
    mod = sys.modules.get("nautilus_color_tags")
    if mod is not None and hasattr(mod, "load_custom_labels"):
        try:
            return mod.load_custom_labels() or {}
        except Exception:
            return {}
    return {}


def compile_filter(
    pattern, case_sensitive=False, regex=False, keep_folders=False, required_tags=None
):
    """Compila un filtro su `(name, is_dir, tags=()) -> bool`.
    Restituisce `(matcher_fn, error_str_or_none)`:
    - Se `pattern == ""` e nessun tag è richiesto restituisce `(None, None)`.
    - Se `regex=True` e il pattern è invalido restituisce `(None, str(err))`.
    """
    req_tags = frozenset(t for t in (required_tags or ()) if t in TAG_COLOR_ORDER)
    if not pattern and not req_tags:
        return (None, None)

    name_fn = None
    if pattern:
        flags = 0 if case_sensitive else re.IGNORECASE
        if regex:
            try:
                rx = re.compile(pattern, flags)
            except re.error as e:
                return (None, str(e))
            name_fn = lambda name, _rx=rx: name is not None and _rx.search(name) is not None
        elif is_glob_pattern(pattern):
            if ";" in pattern:
                parts = [p.strip() for p in pattern.split(";") if p.strip()]
            else:
                parts = [pattern]
            compiled = [re.compile(fnmatch.translate(p), flags) for p in parts]
            name_fn = lambda name, _c=compiled: name is not None and any(
                rx.match(name) is not None for rx in _c
            )
        else:
            needle = pattern if case_sensitive else pattern.casefold()
            if case_sensitive:
                name_fn = lambda name, _n=needle: name is not None and _n in name
            else:
                name_fn = lambda name, _n=needle: name is not None and _n in name.casefold()

    def _match(name, is_dir, tags=()):
        if keep_folders and is_dir:
            return True
        if req_tags and not req_tags.issubset(tags):
            return False
        if name_fn is not None and not name_fn(name):
            return False
        return True

    return (_match, None)


def format_match_counter(shown, total=None, lang=None):
    """Formatta il contatore compatto nella barra filtro."""
    if total is not None and total >= shown:
        return _("matches_of", lang=lang, shown=shown, total=total)
    return _("matches_n", lang=lang, shown=shown)


def load_config(path=CONFIG_PATH):
    cfg = {
        "case_sensitive": False,
        "regex": False,
        "keep_folders": False,
        "sticky": False,
    }
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            for key in cfg:
                if isinstance(raw.get(key), bool):
                    cfg[key] = raw[key]
    except (OSError, ValueError):
        pass
    return cfg


def save_config(cfg, path=CONFIG_PATH):
    try:
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        payload = {
            "case_sensitive": bool(cfg.get("case_sensitive", False)),
            "regex": bool(cfg.get("regex", False)),
            "keep_folders": bool(cfg.get("keep_folders", False)),
            "sticky": bool(cfg.get("sticky", False)),
        }
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)
            f.write("\n")
        os.replace(tmp, path)
    except OSError as e:
        log("impossibile salvare config:", repr(e))


# --- accesso ai widget e modelli interni di Nautilus ----------------------------------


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
    """Trova (content_toolbar_view, tab_view, tab_overview) di `NautilusWindow`."""
    tab_view = None
    tab_overview = None
    stack = [window]
    while stack:
        w = stack.pop()
        if tab_overview is None and isinstance(w, Adw.TabOverview):
            tab_overview = w
        if tab_view is None and isinstance(w, Adw.TabView):
            tab_view = w
            continue
        child = w.get_first_child()
        while child is not None:
            stack.append(child)
            child = child.get_next_sibling()

    if tab_view is None:
        return None

    parent = tab_view.get_parent()
    while parent is not None and parent is not window:
        if isinstance(parent, Adw.ToolbarView):
            return (parent, tab_view, tab_overview)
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


def slot_location_uri(slot):
    try:
        loc = slot.get_property("location")
        return loc.get_uri() if loc is not None else None
    except TypeError:
        return None


def slot_is_searching(slot):
    try:
        return bool(slot.get_property("search-visible"))
    except TypeError:
        return False


def find_view_widget_and_model(slot):
    """Restituisce `(list_or_grid_widget, model)` per lo slot corrente."""
    if slot is None:
        return (None, None)
    fv = find_by_type(slot, "NautilusFilesView")
    if fv is None:
        return (None, None)
    for w in walk(fv):
        if isinstance(w, (Gtk.GridView, Gtk.ListView)):
            m = w.get_model()
            if m is not None:
                return (w, m)
    return (None, None)


def extract_view_item_info(item, include_tags=False):
    """Estrae `(name, is_dir, tags)` da un `NautilusViewItem` (o `Nautilus.FileInfo`).
    Legge `metadata::color-tags` solo quando `include_tags=True` (zero overhead altrimenti)."""
    if item is None:
        return (None, False, ())
    nfile = None
    try:
        nfile = item.get_property("file")
    except TypeError:
        nfile = item if isinstance(item, Nautilus.FileInfo) else None
    if nfile is None:
        return (None, False, ())
    try:
        name = nfile.get_name()
        is_dir = bool(nfile.is_directory())
    except Exception:
        return (None, False, ())

    tags = ()
    if include_tags:
        try:
            gfile = nfile.get_location()
            if gfile is not None:
                qinfo = gfile.query_info(
                    COLOR_TAGS_METADATA_KEY, Gio.FileQueryInfoFlags.NONE, None
                )
                if qinfo.has_attribute(COLOR_TAGS_METADATA_KEY):
                    tags = parse_color_tags(qinfo.get_attribute_string(COLOR_TAGS_METADATA_KEY))
        except Exception:
            tags = ()
    return (name, is_dir, tags)


def set_slot_filter(slot, gtk_filter):
    """Imposta `filter` su `NautilusWindowSlot` (o fallback su `NautilusViewModel`).
    Restituisce True se l'operazione è riuscita."""
    if slot is None:
        return False
    try:
        slot.set_property("filter", gtk_filter)
        return True
    except TypeError:
        pass
    _view_w, model = find_view_widget_and_model(slot)
    if model is not None:
        try:
            model.set_property("filter", gtk_filter)
            return True
        except TypeError:
            pass
    return False


def get_slot_filter(slot):
    if slot is None:
        return None
    try:
        return slot.get_property("filter")
    except TypeError:
        pass
    _view_w, model = find_view_widget_and_model(slot)
    if model is not None:
        try:
            return model.get_property("filter")
        except TypeError:
            pass
    return None


# --- barra filtro per singola finestra ------------------------------------------------


class WindowFilterBar:
    def __init__(self, manager, win, content_toolbar_view, tab_view, tab_overview):
        self.manager = manager
        self.win = win
        self.toolbar_view = content_toolbar_view
        self.tab_view = tab_view
        self.tab_overview = tab_overview
        self.destroyed = False

        self.attached_slots = set()
        self.slot_states = {}  # hash(slot) -> state dict
        self.bound_model = None
        self.bound_model_handler = 0
        self.syncing_ui = False
        self.debounce_source = 0
        self.counter_idle = 0

        self.build_bar()
        self.toolbar_view.add_bottom_bar(self.bar)
        self.bar.set_visible(False)

        self.setup_view_menu()
        self.setup_shortcuts()
        self.connect_signals()
        log("barra filtro agganciata alla finestra", id(win))

    def _new_slot_state(self, slot):
        cfg = self.manager.config
        return {
            "visible": False,
            "text": "",
            "tags": set(),
            "case_sensitive": cfg["case_sensitive"],
            "regex": cfg["regex"],
            "keep_folders": cfg["keep_folders"],
            "sticky": cfg["sticky"],
            "orig_filter": None,
            "custom_filter": None,
            "applied_filter": None,
            "matcher": None,
            "error": None,
            "last_uri": slot_location_uri(slot),
            "unfiltered_total": None,
        }

    def _state_for_slot(self, slot):
        if slot is None:
            return None
        key = hash(slot)
        state = self.slot_states.get(key)
        if state is None:
            state = self._new_slot_state(slot)
            self.slot_states[key] = state
        return state

    def build_bar(self):
        self.bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.bar.add_css_class("nfb-bar")

        self.entry = Gtk.SearchEntry()
        self.entry.set_hexpand(True)
        self.entry.set_placeholder_text(_("placeholder"))
        self.entry.add_css_class("nfb-entry")
        self.entry.connect("search-changed", self.on_search_changed)
        self.entry.connect("activate", self.on_entry_activate)
        self.entry.connect("stop-search", self.on_entry_stop)

        entry_keys = Gtk.EventControllerKey()
        entry_keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        entry_keys.connect("key-pressed", self.on_entry_key_pressed)
        self.entry.add_controller(entry_keys)
        self.bar.append(self.entry)

        # Contatore corrispondenze
        self.count_label = Gtk.Label(label="")
        self.count_label.add_css_class("dim-label")
        self.count_label.add_css_class("nfb-count")
        self.count_label.set_xalign(1.0)
        self.count_label.set_visible(False)
        self.bar.append(self.count_label)

        sep = Gtk.Separator(orientation=Gtk.Orientation.VERTICAL)
        sep.set_margin_top(4)
        sep.set_margin_bottom(4)
        self.bar.append(sep)

        # Toggle Aa (case sensitive)
        self.case_btn = Gtk.ToggleButton()
        case_lbl = Gtk.Label(label="Aa")
        case_lbl.add_css_class("nfb-toggle-text")
        self.case_btn.set_child(case_lbl)
        self.case_btn.add_css_class("flat")
        self.case_btn.set_tooltip_text(_("case_tooltip"))
        self.case_btn.connect("toggled", self.on_option_toggled)
        self.bar.append(self.case_btn)

        # Toggle .* (regex)
        self.regex_btn = Gtk.ToggleButton()
        regex_lbl = Gtk.Label(label=".*")
        regex_lbl.add_css_class("nfb-toggle-text")
        self.regex_btn.set_child(regex_lbl)
        self.regex_btn.add_css_class("flat")
        self.regex_btn.set_tooltip_text(_("regex_tooltip"))
        self.regex_btn.connect("toggled", self.on_option_toggled)
        self.bar.append(self.regex_btn)

        # Toggle cartelle sempre visibili
        self.folders_btn = Gtk.ToggleButton()
        self.folders_btn.set_icon_name("folder-symbolic")
        self.folders_btn.add_css_class("flat")
        self.folders_btn.set_tooltip_text(_("keep_folders_tooltip"))
        self.folders_btn.connect("toggled", self.on_option_toggled)
        self.bar.append(self.folders_btn)

        # Toggle lucchetto (mantieni filtro tra cartelle)
        self.sticky_btn = Gtk.ToggleButton()
        self.sticky_btn.set_icon_name("changes-allow-symbolic")
        self.sticky_btn.add_css_class("flat")
        self.sticky_btn.set_tooltip_text(_("sticky_tooltip"))
        self.sticky_btn.connect("toggled", self.on_option_toggled)
        self.bar.append(self.sticky_btn)

        # Filtro per tag colorati (visibile solo se `nautilus_color_tags` è installata)
        self.tags_btn = Gtk.MenuButton()
        self.tags_btn.add_css_class("flat")
        self.tags_btn.set_tooltip_text(_("tags_tooltip"))
        self.tags_btn_icon = Gtk.Image.new_from_icon_name("color-select-symbolic")
        self.tags_btn.set_child(self.tags_btn_icon)

        self.tags_popover = Gtk.Popover()
        self.tags_popover.connect("notify::visible", self._on_tags_popover_visible)
        pop_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        pop_box.add_css_class("nfb-tags-popover")
        self.tag_checks = {}
        for cid, dot in TAG_COLOR_DEFS:
            chk = Gtk.CheckButton(label=f"{dot} {_(f'tag_{cid}')}")
            chk.connect("toggled", self.on_tag_filter_toggled, cid)
            pop_box.append(chk)
            self.tag_checks[cid] = chk
        self.tags_clear_btn = Gtk.Button(label=_("tags_clear"))
        self.tags_clear_btn.add_css_class("flat")
        self.tags_clear_btn.set_visible(False)
        self.tags_clear_btn.connect("clicked", self.on_clear_tag_filter)
        pop_box.append(self.tags_clear_btn)
        self.tags_popover.set_child(pop_box)
        self.tags_btn.set_popover(self.tags_popover)
        self.tags_btn.set_visible(self.manager.has_color_tags())
        self.bar.append(self.tags_btn)

        # Pulsante chiudi
        self.close_btn = Gtk.Button.new_from_icon_name("window-close-symbolic")
        self.close_btn.add_css_class("flat")
        self.close_btn.set_tooltip_text(_("close_tooltip"))
        self.close_btn.connect("clicked", lambda *_: self.close_bar())
        self.bar.append(self.close_btn)

    def setup_view_menu(self):
        self.toggle_action = Gio.SimpleAction.new_stateful(
            "nfb-toggle", None, GLib.Variant("b", False)
        )
        self.toggle_action.connect("activate", lambda *_: self.toggle_bar())
        if hasattr(self.win, "add_action"):
            self.win.add_action(self.toggle_action)
        inject_view_menu_toggle(self.win, "nfb-toggle", _("menu_show"), accel="<Control>i")

    def setup_shortcuts(self):
        ctrl = Gtk.ShortcutController()
        ctrl.set_scope(Gtk.ShortcutScope.MANAGED)
        ctrl.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        ctrl.add_shortcut(
            Gtk.Shortcut.new(
                Gtk.ShortcutTrigger.parse_string("<Control>i"),
                Gtk.CallbackAction.new(self.on_ctrl_i),
            )
        )
        self.win.add_controller(ctrl)

    def connect_signals(self):
        self.win.connect("notify::active-slot", lambda *_: self.on_slot_switch())
        self.tab_view.connect(
            "page-attached",
            lambda _tv, page, _pos: self.attach_slot(page.get_child()),
        )
        for i in range(self.tab_view.get_n_pages()):
            self.attach_slot(self.tab_view.get_nth_page(i).get_child())
        slot = active_slot_of(self.win)
        if slot is not None:
            self.attach_slot(slot)

    def attach_slot(self, slot):
        if slot is None or type_name(slot) != "NautilusWindowSlot":
            return
        key = hash(slot)
        if key in self.attached_slots:
            return
        self.attached_slots.add(key)
        slot.connect("notify::location", lambda s, *_: self.on_slot_location_changed(s))
        slot.connect("notify::loading", lambda s, *_: self.on_slot_loading_changed(s))
        try:
            slot.connect("notify::search-visible", lambda s, *_: self.on_slot_search_changed(s))
        except TypeError:
            pass
        slot.weak_ref(self._forget_slot, key)

    def _forget_slot(self, key):
        self.attached_slots.discard(key)
        self.slot_states.pop(key, None)

    # --- gestione shortcut e focus ----------------------------------------------------

    def on_ctrl_i(self, _widget, _args):
        try:
            if self.destroyed:
                return False
            if self.tab_overview is not None and self.tab_overview.get_open():
                return False
            if not self.bar.get_visible():
                self.open_bar()
            elif self._entry_has_focus():
                self.close_bar()
            else:
                self._focus_entry()
            return True
        except Exception as e:
            log("errore Ctrl+I:", repr(e))
            return False

    def _entry_has_focus(self):
        focus = self.win.get_focus() if self.win is not None else None
        while focus is not None:
            if focus is self.entry:
                return True
            focus = focus.get_parent()
        return False

    def _focus_entry(self):
        self.entry.grab_focus()
        if self.entry.get_text():
            self.entry.select_region(0, -1)

    def on_entry_key_pressed(self, _ctrl, keyval, _keycode, _state):
        if keyval == Gdk.KEY_Escape:
            self.close_bar()
            return True
        if keyval in (Gdk.KEY_Down, Gdk.KEY_KP_Down):
            self.focus_file_view(select_first=True)
            return True
        return False

    def on_entry_stop(self, _entry):
        self.close_bar()

    def on_entry_activate(self, _entry):
        self.focus_file_view(select_first=True)

    def focus_file_view(self, select_first=False):
        slot = active_slot_of(self.win)
        view_w, model = find_view_widget_and_model(slot)
        if select_first and model is not None:
            try:
                if model.get_n_items() > 0:
                    bitset = model.get_selection()
                    if bitset is None or bitset.get_size() == 0:
                        model.select_item(0, True)
            except Exception:
                pass
        if view_w is not None:
            view_w.grab_focus()
        elif slot is not None:
            slot.grab_focus()

    # --- apertura / chiusura barra ----------------------------------------------------

    def toggle_bar(self):
        if self.bar.get_visible():
            self.close_bar()
        else:
            self.open_bar()

    def open_bar(self):
        if self.destroyed:
            return
        slot = active_slot_of(self.win)
        if slot is None:
            return
        self.attach_slot(slot)
        state = self._state_for_slot(slot)
        state["visible"] = True
        state["last_uri"] = slot_location_uri(slot)
        if state["applied_filter"] is None:
            _vw, model = find_view_widget_and_model(slot)
            if model is not None:
                state["unfiltered_total"] = model.get_n_items()
        self._sync_ui_from_state(state)
        self.bar.set_visible(True)
        self.toggle_action.set_state(GLib.Variant("b", True))
        self._bind_active_model()
        self._update_counter()
        GLib.idle_add(self._focus_entry_idle)

    def _focus_entry_idle(self):
        if not self.destroyed and self.bar.get_visible():
            self._focus_entry()
        return False

    def close_bar(self):
        if self.destroyed:
            return
        self._cancel_debounce()
        slot = active_slot_of(self.win)
        if slot is not None:
            state = self._state_for_slot(slot)
            state["visible"] = False
            state["text"] = ""
            state["tags"].clear()
            state["matcher"] = None
            state["error"] = None
            self._remove_filter_from_slot(slot, state)
        self.bar.set_visible(False)
        self.toggle_action.set_state(GLib.Variant("b", False))
        self._unbind_model()
        self.focus_file_view(select_first=False)

    # --- sincronizzazione UI <-> stato slot -------------------------------------------

    def _refresh_tag_labels(self):
        custom = color_tag_custom_labels()
        for cid, dot in TAG_COLOR_DEFS:
            lbl = custom.get(cid) or _(f"tag_{cid}")
            self.tag_checks[cid].set_label(f"{dot} {lbl}")

    def _on_tags_popover_visible(self, popover, _pspec):
        if popover.get_visible():
            self._refresh_tag_labels()

    def _update_tags_button_ui(self, active_tags):
        has_ext = self.manager.has_color_tags()
        self.tags_btn.set_visible(has_ext)
        if not has_ext:
            return
        ordered = sorted(active_tags, key=lambda c: TAG_COLOR_ORDER[c])
        if ordered:
            dots = "".join(TAG_COLOR_DOTS[c] for c in ordered)
            lbl = Gtk.Label(label=dots)
            self.tags_btn.set_child(lbl)
            self.tags_btn.add_css_class("nfb-tags-active")
            self.tags_clear_btn.set_visible(True)
        else:
            self.tags_btn.set_child(self.tags_btn_icon)
            self.tags_btn.remove_css_class("nfb-tags-active")
            self.tags_clear_btn.set_visible(False)

    def on_tag_filter_toggled(self, chk, cid):
        if self.syncing_ui or self.destroyed:
            return
        slot = active_slot_of(self.win)
        if slot is None:
            return
        state = self._state_for_slot(slot)
        if chk.get_active():
            state["tags"].add(cid)
        else:
            state["tags"].discard(cid)
        self._update_tags_button_ui(state["tags"])
        self._cancel_debounce()
        self._apply_current_filter()

    def on_clear_tag_filter(self, _btn):
        if self.destroyed:
            return
        slot = active_slot_of(self.win)
        if slot is None:
            return
        state = self._state_for_slot(slot)
        state["tags"].clear()
        self.syncing_ui = True
        try:
            for chk in self.tag_checks.values():
                chk.set_active(False)
        finally:
            self.syncing_ui = False
        self._update_tags_button_ui(state["tags"])
        self.tags_popover.popdown()
        self._cancel_debounce()
        self._apply_current_filter()

    def _sync_ui_from_state(self, state):
        self.syncing_ui = True
        try:
            if self.entry.get_text() != state["text"]:
                self.entry.set_text(state["text"])
            self.case_btn.set_active(state["case_sensitive"])
            self.regex_btn.set_active(state["regex"])
            self.folders_btn.set_active(state["keep_folders"])
            self.sticky_btn.set_active(state["sticky"])
            self._update_sticky_icon(state["sticky"])
            for cid, chk in self.tag_checks.items():
                chk.set_active(cid in state["tags"])
            self._update_tags_button_ui(state["tags"])
            self.entry.set_placeholder_text(
                _("placeholder_regex") if state["regex"] else _("placeholder")
            )
            self._apply_error_style(state["error"])
        finally:
            self.syncing_ui = False

    def _update_sticky_icon(self, sticky):
        self.sticky_btn.set_icon_name(
            "changes-prevent-symbolic" if sticky else "changes-allow-symbolic"
        )

    def _apply_error_style(self, error):
        if error:
            self.entry.add_css_class("error")
            self.entry.set_tooltip_text(_("invalid_regex_tip", error=error))
        else:
            self.entry.remove_css_class("error")
            self.entry.set_tooltip_text(None)

    def on_search_changed(self, _entry):
        if self.syncing_ui or self.destroyed:
            return
        self._cancel_debounce()
        self.debounce_source = GLib.timeout_add(FILTER_DEBOUNCE_MS, self._apply_debounced)

    def on_option_toggled(self, _btn):
        if self.syncing_ui or self.destroyed:
            return
        slot = active_slot_of(self.win)
        if slot is None:
            return
        state = self._state_for_slot(slot)
        state["case_sensitive"] = self.case_btn.get_active()
        state["regex"] = self.regex_btn.get_active()
        state["keep_folders"] = self.folders_btn.get_active()
        state["sticky"] = self.sticky_btn.get_active()
        self._update_sticky_icon(state["sticky"])
        self.entry.set_placeholder_text(
            _("placeholder_regex") if state["regex"] else _("placeholder")
        )
        # Persiste le preferenze per i nuovi tab/sessioni
        self.manager.update_preferences(
            case_sensitive=state["case_sensitive"],
            regex=state["regex"],
            keep_folders=state["keep_folders"],
            sticky=state["sticky"],
        )
        self._cancel_debounce()
        self._apply_current_filter()

    def _cancel_debounce(self):
        if self.debounce_source:
            GLib.source_remove(self.debounce_source)
            self.debounce_source = 0

    def _apply_debounced(self):
        self.debounce_source = 0
        self._apply_current_filter()
        return False

    def _apply_current_filter(self):
        if self.destroyed:
            return
        slot = active_slot_of(self.win)
        if slot is None:
            return
        state = self._state_for_slot(slot)
        state["text"] = self.entry.get_text()
        self._apply_state_to_slot(slot, state)
        self._apply_error_style(state["error"])
        self._schedule_counter_update()

    def _apply_state_to_slot(self, slot, state):
        pattern = state["text"]
        matcher, err = compile_filter(
            pattern,
            case_sensitive=state["case_sensitive"],
            regex=state["regex"],
            keep_folders=state["keep_folders"],
            required_tags=state["tags"],
        )
        state["matcher"] = matcher
        state["error"] = err

        if matcher is None:
            self._remove_filter_from_slot(slot, state)
            return

        # Salva il conteggio non filtrato prima di applicare il filtro per la prima volta
        if state["applied_filter"] is None:
            _vw, model = find_view_widget_and_model(slot)
            if model is not None:
                state["unfiltered_total"] = model.get_n_items()

            existing = get_slot_filter(slot)
            if existing is not None and existing is not state["applied_filter"]:
                state["orig_filter"] = existing
            else:
                state["orig_filter"] = None

            custom = Gtk.CustomFilter.new(self._make_filter_func(state))
            state["custom_filter"] = custom

            if state["orig_filter"] is not None:
                every = Gtk.EveryFilter.new()
                every.append(state["orig_filter"])
                every.append(custom)
                effective = every
            else:
                effective = custom

            if set_slot_filter(slot, effective):
                state["applied_filter"] = effective
        else:
            # Aggiorna il filtro già montato senza ricrearlo
            if state["custom_filter"] is not None:
                state["custom_filter"].changed(Gtk.FilterChange.DIFFERENT)
            # Riaggancia se Nautilus avesse sostituito il filtro internamente
            if get_slot_filter(slot) is not state["applied_filter"]:
                set_slot_filter(slot, state["applied_filter"])

    def _make_filter_func(self, state):
        def _match(item):
            matcher = state.get("matcher")
            if matcher is None:
                return True
            need_tags = bool(state.get("tags"))
            name, is_dir, tags = extract_view_item_info(item, include_tags=need_tags)
            return matcher(name, is_dir, tags)

        return _match

    def _remove_filter_from_slot(self, slot, state):
        if state["applied_filter"] is not None:
            if get_slot_filter(slot) is state["applied_filter"]:
                set_slot_filter(slot, state["orig_filter"])
            state["applied_filter"] = None
            state["custom_filter"] = None
            state["orig_filter"] = None

    # --- eventi slot / tab / modello --------------------------------------------------

    def on_slot_switch(self):
        if self.destroyed:
            return
        self._cancel_debounce()
        slot = active_slot_of(self.win)
        if slot is None:
            self.bar.set_visible(False)
            self.toggle_action.set_state(GLib.Variant("b", False))
            self._unbind_model()
            return
        self.attach_slot(slot)
        state = self._state_for_slot(slot)
        self._sync_ui_from_state(state)
        self.bar.set_visible(state["visible"])
        self.toggle_action.set_state(GLib.Variant("b", bool(state["visible"])))
        if state["visible"]:
            self._bind_active_model()
            self._schedule_counter_update()
        else:
            self._unbind_model()

    def on_slot_location_changed(self, slot):
        if self.destroyed:
            return
        state = self._state_for_slot(slot)
        new_uri = slot_location_uri(slot)
        if new_uri == state["last_uri"]:
            return
        state["last_uri"] = new_uri
        state["unfiltered_total"] = None

        if not state["sticky"] and (state["visible"] or state["applied_filter"] is not None):
            state["visible"] = False
            state["text"] = ""
            state["tags"].clear()
            state["matcher"] = None
            state["error"] = None
            self._remove_filter_from_slot(slot, state)
            if slot is active_slot_of(self.win):
                self._sync_ui_from_state(state)
                self.bar.set_visible(False)
                self.toggle_action.set_state(GLib.Variant("b", False))
                self._unbind_model()
        elif slot is active_slot_of(self.win) and state["visible"]:
            self._bind_active_model()
            self._schedule_counter_update()

    def on_slot_loading_changed(self, slot):
        if self.destroyed or slot is not active_slot_of(self.win):
            return
        state = self._state_for_slot(slot)
        if state["visible"]:
            self._bind_active_model()
            self._schedule_counter_update()

    def on_slot_search_changed(self, slot):
        if self.destroyed:
            return
        if slot_is_searching(slot):
            state = self._state_for_slot(slot)
            if state["visible"] or state["applied_filter"] is not None:
                state["visible"] = False
                state["text"] = ""
                state["tags"].clear()
                state["matcher"] = None
                state["error"] = None
                self._remove_filter_from_slot(slot, state)
                if slot is active_slot_of(self.win):
                    self._sync_ui_from_state(state)
                    self.bar.set_visible(False)
                    self.toggle_action.set_state(GLib.Variant("b", False))
                    self._unbind_model()

    def _unbind_model(self):
        if self.bound_model is not None and self.bound_model_handler:
            try:
                self.bound_model.disconnect(self.bound_model_handler)
            except Exception:
                pass
        self.bound_model = None
        self.bound_model_handler = 0

    def _bind_active_model(self):
        slot = active_slot_of(self.win)
        _vw, model = find_view_widget_and_model(slot)
        if model is self.bound_model:
            return
        self._unbind_model()
        if model is not None:
            self.bound_model = model
            self.bound_model_handler = model.connect(
                "items-changed", lambda *_: self._schedule_counter_update()
            )

    def _schedule_counter_update(self):
        if self.destroyed or self.counter_idle:
            return
        self.counter_idle = GLib.idle_add(self._update_counter)

    def _update_counter(self):
        self.counter_idle = 0
        if self.destroyed or not self.bar.get_visible():
            return False
        slot = active_slot_of(self.win)
        if slot is None:
            self.count_label.set_visible(False)
            return False
        state = self._state_for_slot(slot)
        self.count_label.remove_css_class("nfb-count-zero")
        self.count_label.remove_css_class("nfb-count-err")

        if state["error"]:
            self.count_label.set_label(_("invalid_regex"))
            self.count_label.add_css_class("nfb-count-err")
            self.count_label.set_visible(True)
            return False

        if not state["text"] and not state["tags"]:
            self.count_label.set_visible(False)
            return False

        self._bind_active_model()
        if self.bound_model is None:
            self.count_label.set_visible(False)
            return False

        shown = self.bound_model.get_n_items()
        total = state["unfiltered_total"]
        self.count_label.set_label(format_match_counter(shown, total))
        if shown == 0:
            self.count_label.add_css_class("nfb-count-zero")
        self.count_label.set_visible(True)
        return False

    def cleanup(self):
        if self.destroyed:
            return
        self.destroyed = True
        self._cancel_debounce()
        if self.counter_idle:
            GLib.source_remove(self.counter_idle)
            self.counter_idle = 0
        self._unbind_model()
        self.slot_states.clear()
        win = self.win
        self.win = None
        self.toolbar_view = None
        self.tab_view = None
        self.tab_overview = None
        if win is not None:
            self.manager.forget_window(win)


# --- gestore globale ------------------------------------------------------------------


class FilterBarManager:
    def __init__(self):
        self.config = load_config()
        self.windows = {}
        self.app = None
        self.css_installed = False
        GLib.idle_add(self.attach_to_app)

    def has_color_tags(self):
        return is_color_tags_extension_loaded()

    def update_preferences(self, **kwargs):
        changed = False
        for k, v in kwargs.items():
            if k in self.config and self.config[k] != bool(v):
                self.config[k] = bool(v)
                changed = True
        if changed:
            save_config(self.config)

    def install_css(self):
        if self.css_installed:
            return
        display = Gdk.Display.get_default()
        if display is None:
            return
        provider = Gtk.CssProvider()
        provider.load_from_string(FILTERBAR_CSS)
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
            toolbar_view, tab_view, tab_overview = found
            self.windows[key] = WindowFilterBar(self, win, toolbar_view, tab_view, tab_overview)
        except Exception as e:
            log("errore attach_window:", repr(e))

    def on_window_removed(self, _app, win):
        wb = self.windows.get(hash(win))
        if wb is not None:
            wb.cleanup()

    def forget_window(self, win):
        self.windows.pop(hash(win), None)


_manager = None


def manager():
    global _manager
    if _manager is None:
        _manager = FilterBarManager()
    return _manager


class NautilusFilterBarExtension(GObject.GObject, Nautilus.MenuProvider):
    def __init__(self):
        super().__init__()
        manager()

    def get_background_items(self, _current_folder):
        return []

    def get_file_items(self, _files):
        return []
