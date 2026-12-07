# Nautilus Folder View — fa ricordare a Nautilus 51 vista (griglia/elenco) e dimensione
# delle icone per ogni cartella.
#
# Come funziona (dettagli e limiti nel README):
# - la scelta di una cartella è salvata nel metadato gvfs `metadata::folder-view`
#   (valori tipo "grid:large", "list:small");
# - il menu del tasto destro sullo sfondo offre «Ricorda la vista di questa cartella» /
#   «Dimentica la vista di questa cartella»; una cartella già ricordata segue poi da sola
#   le modifiche fatte con i pulsanti o con Ctrl+1/Ctrl+2/Ctrl+più/meno;
# - a ogni cambio di cartella di una scheda (segnale `notify::location` di
#   NautilusWindowSlot) l'estensione applica la vista salvata, o la vista predefinita per
#   le cartelle senza memoria, attivando le azioni interne `slot.files-view-mode` e
#   `view.zoom-in`/`view.zoom-out`;
# - Nautilus salva ogni cambio di vista/zoom anche nelle impostazioni globali: l'estensione
#   le rimette subito al valore predefinito, così le cartelle senza memoria e le finestre
#   nuove non ereditano la vista dell'ultima cartella ricordata.
#
# ATTENZIONE: tipi (NautilusWindowSlot, NautilusFilesView, NautilusGridView…), proprietà
# (`location`, `active-slot`, `icon-size`) e azioni (`slot.files-view-mode`, `view.zoom-*`)
# sono interni a Nautilus, non API pubblica: verificati su Nautilus 51.1 e possono cambiare
# con un aggiornamento. Se qualcosa non si trova, l'estensione non fa nulla (niente crash).

import os
import sys

import gi

gi.require_version("GObject", "2.0")
gi.require_version("Nautilus", "4.1")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, GObject, Gtk, Nautilus  # type: ignore  # noqa: E402

DEBUG = bool(os.environ.get("NFV_DEBUG"))

METADATA_KEY = "metadata::folder-view"

# Livelli di zoom nell'ordine delle azioni zoom-in/zoom-out, con la dimensione in pixel
# delle icone (proprietà `icon-size` di NautilusListBase, vedi nautilus-enums.h).
LEVELS = {
    "grid": ["small", "small-plus", "medium", "large", "extra-large"],
    "list": ["small", "medium", "large"],
}
ICON_SIZES = {
    "grid": [48, 64, 96, 168, 256],
    "list": [16, 32, 64],
}
# Parametro di `slot.files-view-mode` (NAUTILUS_VIEW_LIST_ID / NAUTILUS_VIEW_GRID_ID).
VIEW_IDS = {"list": 1, "grid": 2}
# Valori di org.gnome.nautilus.preferences default-folder-viewer.
VIEWER_NICKS = {"list": "list-view", "grid": "icon-view"}
NICK_TO_VIEW = {v: k for k, v in VIEWER_NICKS.items()}
VIEW_TYPES = {"NautilusGridView": "grid", "NautilusListView": "list"}

TRANSLATIONS = {
    "en": {
        "view_grid": "grid",
        "view_list": "list",
        "lvl_small": "small",
        "lvl_small-plus": "medium-small",
        "lvl_medium": "medium",
        "lvl_large": "large",
        "lvl_extra-large": "extra large",
        "describe": "{view}, {level} icons",
        "remember": "Remember View for This Folder",
        "forget": "Forget View for This Folder ({desc})",
    },
    "it": {
        "view_grid": "griglia",
        "view_list": "elenco",
        "lvl_small": "piccole",
        "lvl_small-plus": "medio-piccole",
        "lvl_medium": "medie",
        "lvl_large": "grandi",
        "lvl_extra-large": "molto grandi",
        "describe": "{view}, icone {level}",
        "remember": "Ricorda la vista di questa cartella",
        "forget": "Dimentica la vista di questa cartella ({desc})",
    },
    "fr": {
        "view_grid": "grille",
        "view_list": "liste",
        "lvl_small": "petites",
        "lvl_small-plus": "moyennes-petites",
        "lvl_medium": "moyennes",
        "lvl_large": "grandes",
        "lvl_extra-large": "très grandes",
        "describe": "{view}, icônes {level}",
        "remember": "Mémoriser la vue de ce dossier",
        "forget": "Oublier la vue de ce dossier ({desc})",
    },
    "de": {
        "view_grid": "Raster",
        "view_list": "Liste",
        "lvl_small": "kleine",
        "lvl_small-plus": "mittelkleine",
        "lvl_medium": "mittlere",
        "lvl_large": "große",
        "lvl_extra-large": "sehr große",
        "describe": "{view}, {level} Symbole",
        "remember": "Ansicht für diesen Ordner merken",
        "forget": "Ansicht für diesen Ordner vergessen ({desc})",
    },
    "es": {
        "view_grid": "cuadrícula",
        "view_list": "lista",
        "lvl_small": "pequeños",
        "lvl_small-plus": "medianos-pequeños",
        "lvl_medium": "medianos",
        "lvl_large": "grandes",
        "lvl_extra-large": "muy grandes",
        "describe": "{view}, iconos {level}",
        "remember": "Recordar la vista de esta carpeta",
        "forget": "Olvidar la vista de esta carpeta ({desc})",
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
        print("[folder-view]", *args, file=sys.stderr, flush=True)


# --- logica pura (testabile senza Nautilus) -------------------------------------------


def parse_value(value):
    """'grid:large' -> ('grid', 'large'); None se il valore non è valido."""
    if not value or ":" not in value:
        return None
    view, level = value.strip().split(":", 1)
    if view in LEVELS and level in LEVELS[view]:
        return (view, level)
    return None


def format_value(state):
    return f"{state[0]}:{state[1]}"


def level_for_icon_size(view, size):
    """Livello di zoom con la dimensione icona più vicina a `size`."""
    sizes = ICON_SIZES[view]
    best = min(range(len(sizes)), key=lambda i: abs(sizes[i] - size))
    return LEVELS[view][best]


def zoom_steps(view, current, target):
    """Passi di zoom (positivi = zoom-in) per andare da `current` a `target`."""
    levels = LEVELS[view]
    return levels.index(target) - levels.index(current)


def describe(state, lang=None):
    return _(
        "describe",
        lang=lang,
        view=_(f"view_{state[0]}", lang=lang),
        level=_(f"lvl_{state[1]}", lang=lang),
    )


# --- metadati -------------------------------------------------------------------------


def read_saved(gfile):
    try:
        info = gfile.query_info(METADATA_KEY, Gio.FileQueryInfoFlags.NONE, None)
    except GLib.Error:
        return None
    return parse_value(info.get_attribute_string(METADATA_KEY))


def write_saved(gfile, state):
    if state is None:
        # Tipo INVALID = rimuovi il metadato.
        gfile.set_attribute(METADATA_KEY, Gio.FileAttributeType.INVALID, None,
                            Gio.FileQueryInfoFlags.NONE, None)
    else:
        gfile.set_attribute_string(METADATA_KEY, format_value(state),
                                   Gio.FileQueryInfoFlags.NONE, None)


def supports_memory(gfile):
    # Solo cartelle locali: ricerca, recenti, cestino, rete ecc. restano come Nautilus vuole.
    return gfile is not None and gfile.get_uri_scheme() == "file"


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


def tab_views_of(window):
    """Gli AdwTabView di una finestra, senza scendere dentro le schede (dove ci sono
    migliaia di widget per le icone)."""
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


def files_view_of(slot):
    return find_by_type(slot, "NautilusFilesView")


def read_state(files_view):
    """(vista, livello) correnti della vista di una scheda, o None."""
    for w in walk(files_view):
        view = VIEW_TYPES.get(type_name(w))
        if view is not None:
            return (view, level_for_icon_size(view, w.get_property("icon-size")))
    return None


def slot_location(slot):
    try:
        return slot.get_property("location")
    except TypeError:
        return None


# --- il gestore -----------------------------------------------------------------------


class FolderViewManager:
    def __init__(self):
        self.prefs = Gio.Settings.new("org.gnome.nautilus.preferences")
        self.zoom_settings = {
            "grid": Gio.Settings.new("org.gnome.nautilus.icon-view"),
            "list": Gio.Settings.new("org.gnome.nautilus.list-view"),
        }
        self.default = self.read_settings()  # vista predefinita per le cartelle senza memoria
        self.applying = 0
        # hash(slot) (= indirizzo del GObject) -> dict(entry_default, last_state).
        # Niente riferimenti forti alle schede, altrimenti non verrebbero mai liberate.
        self.slots = {}
        self.tab_views = set()
        self.change_idle = 0
        self.app = None

        self.prefs.connect("changed::default-folder-viewer", self.on_settings_changed)
        for s in self.zoom_settings.values():
            s.connect("changed::default-zoom-level", self.on_settings_changed)

        GLib.idle_add(self.attach_to_app)

    # impostazioni globali

    def read_settings(self):
        return {
            "view": NICK_TO_VIEW.get(self.prefs.get_string("default-folder-viewer"), "list"),
            "grid": self.zoom_settings["grid"].get_string("default-zoom-level"),
            "list": self.zoom_settings["list"].get_string("default-zoom-level"),
        }

    def write_settings(self, d):
        self.applying += 1
        try:
            if self.prefs.get_string("default-folder-viewer") != VIEWER_NICKS[d["view"]]:
                self.prefs.set_string("default-folder-viewer", VIEWER_NICKS[d["view"]])
            for view in ("grid", "list"):
                s = self.zoom_settings[view]
                if s.get_string("default-zoom-level") != d[view]:
                    s.set_string("default-zoom-level", d[view])
        finally:
            self.applying -= 1

    def default_state(self):
        view = self.default["view"]
        return (view, self.default[view])

    # finestre e schede

    def attach_to_app(self):
        app = Gio.Application.get_default()
        if app is None:
            return True  # riprova al prossimo idle
        self.app = app
        app.connect("window-added", lambda _a, win: self.attach_window(win))
        for win in app.get_windows():
            self.attach_window(win)
        log("collegato all'applicazione", app.get_application_id())
        return False

    def attach_window(self, win):
        if type_name(win) != "NautilusWindow":
            return
        for tv in tab_views_of(win):
            key = hash(tv)
            if key in self.tab_views:
                continue
            self.tab_views.add(key)
            tv.connect("page-attached", lambda _tv, page, _pos: self.attach_slot(page.get_child()))
            tv.weak_ref(self.tab_views.discard, key)
            if DEBUG:
                self.watch_frames(win)
            for i in range(tv.get_n_pages()):
                self.attach_slot(tv.get_nth_page(i).get_child())

    def attach_slot(self, slot):
        if slot is None or type_name(slot) != "NautilusWindowSlot":
            return
        key = hash(slot)
        if key in self.slots:
            return
        self.slots[key] = {"entry_default": dict(self.default), "last_state": None}
        slot.connect("notify::location", self.on_location_changed)
        slot.weak_ref(self.forget_slot, key)
        log("nuova scheda", key)
        if slot_location(slot) is not None:
            self.on_location_changed(slot, None)

    def watch_frames(self, win):
        """Solo debug: a ogni frame disegnato registra cartella e vista della scheda
        attiva. Se dopo un cambio di cartella il primo frame mostra già la vista giusta,
        non c'è sfarfallio."""
        last = {"uri": None}

        def after_paint(_clock):
            try:
                # La `location` della scheda vale già la cartella in caricamento;
                # quella davvero mostrata è la `location` di NautilusFilesView.
                slot = win.get_property("active-slot")
                fv = files_view_of(slot) if slot is not None else None
                loc = fv.get_property("location") if fv is not None else None
                uri = loc.get_uri() if loc is not None else None
                if uri != last["uri"]:
                    last["uri"] = uri
                    state = read_state(fv) if fv is not None else None
                    log("primo frame:", uri, format_value(state) if state else None)
            except Exception as e:
                log("watch_frames:", repr(e))

        def on_realize(w):
            w.get_frame_clock().connect("after-paint", after_paint)

        if win.get_realized():
            on_realize(win)
        else:
            win.connect("realize", on_realize)

    def forget_slot(self, key):
        self.slots.pop(key, None)  # deve restituire None (callback di weak notify)

    def all_slots(self):
        if self.app is None:
            return []
        found = []
        for win in self.app.get_windows():
            if type_name(win) != "NautilusWindow":
                continue
            for tv in tab_views_of(win):
                for i in range(tv.get_n_pages()):
                    child = tv.get_nth_page(i).get_child()
                    if child is not None and type_name(child) == "NautilusWindowSlot":
                        found.append(child)
        return found

    def active_slot(self):
        if self.app is None:
            return None
        win = self.app.get_active_window()
        if win is None or type_name(win) != "NautilusWindow":
            return None
        try:
            return win.get_property("active-slot")
        except TypeError:
            return None

    # applicazione della vista

    def on_location_changed(self, slot, _pspec):
        try:
            rec = self.slots.get(hash(slot))
            if rec is None:
                return
            rec["entry_default"] = dict(self.default)
            location = slot_location(slot)
            if not supports_memory(location):
                rec["last_state"] = None
                return
            target = read_saved(location) or self.default_state()
            log("apro", location.get_uri(), "->", format_value(target))
            self.apply(slot, target)
            fv = files_view_of(slot)
            rec["last_state"] = read_state(fv) if fv else None
        except Exception as e:  # mai far cadere Nautilus per colpa dell'estensione
            log("errore in on_location_changed:", repr(e))

    def apply(self, slot, target):
        fv = files_view_of(slot)
        if fv is None:
            return
        current = read_state(fv)
        if current is None or current == target:
            return
        view, level = target
        self.applying += 1
        try:
            if current[0] != view:
                # La nuova vista nasce con lo zoom scritto nelle impostazioni: lo
                # preimpostiamo per evitare un passaggio di zoom visibile.
                self.zoom_settings[view].set_string("default-zoom-level", level)
                slot.activate_action("slot.files-view-mode", GLib.Variant("u", VIEW_IDS[view]))
                current = read_state(fv)
            if current is not None and current[0] == view and current[1] != level:
                steps = zoom_steps(view, current[1], level)
                action = "view.zoom-in" if steps > 0 else "view.zoom-out"
                for _ in range(abs(steps)):
                    fv.activate_action(action, None)
        finally:
            self.write_settings(self.default)
            self.applying -= 1

    # modifiche fatte dall'utente con i controlli di Nautilus

    def on_settings_changed(self, _settings, _key):
        if self.applying or self.change_idle:
            return
        self.change_idle = GLib.idle_add(self.handle_user_change)

    def handle_user_change(self):
        self.change_idle = 0
        try:
            current_settings = self.read_settings()
            if current_settings == self.default:
                return False
            slot = self.active_slot()
            rec = self.slots.get(hash(slot)) if slot is not None else None
            location = slot_location(slot) if slot is not None else None
            fv = files_view_of(slot) if slot is not None else None
            state = read_state(fv) if fv is not None else None
            if (rec is not None and state is not None and state != rec["last_state"]
                    and supports_memory(location) and read_saved(location) is not None):
                # Cartella ricordata: la modifica vale solo per lei.
                write_saved(location, state)
                rec["last_state"] = state
                self.write_settings(self.default)
                log("aggiornata", location.get_uri(), "->", format_value(state))
            else:
                # Cartella senza memoria (o modifica esterna): nuova vista predefinita.
                self.default = current_settings
                if rec is not None:
                    rec["last_state"] = state
                log("nuova predefinita", self.default)
        except Exception as e:
            log("errore in handle_user_change:", repr(e))
        return False

    # comandi del menu

    def slots_showing(self, gfile):
        return [s for s in self.all_slots()
                if (loc := slot_location(s)) is not None and loc.equal(gfile)]

    def remember(self, gfile):
        slot = self.active_slot()
        if slot is None or not (slot_location(slot) and slot_location(slot).equal(gfile)):
            candidates = self.slots_showing(gfile)
            slot = candidates[0] if candidates else None
        fv = files_view_of(slot) if slot is not None else None
        state = read_state(fv) if fv is not None else None
        if state is None:
            log("ricorda: stato non leggibile per", gfile.get_uri())
            return
        write_saved(gfile, state)
        rec = self.slots.get(hash(slot))
        if rec is not None:
            # Le modifiche fatte in questa cartella prima di «Ricorda» erano per lei:
            # la predefinita torna quella che c'era quando ci si è entrati.
            self.default = dict(rec["entry_default"])
            rec["last_state"] = state
        self.write_settings(self.default)
        for other in self.slots_showing(gfile):
            if other is not slot:
                self.apply(other, state)
        log("ricordata", gfile.get_uri(), "->", format_value(state))

    def forget(self, gfile):
        write_saved(gfile, None)
        target = self.default_state()
        for slot in self.slots_showing(gfile):
            self.apply(slot, target)
            rec = self.slots.get(hash(slot))
            fv = files_view_of(slot)
            if rec is not None and fv is not None:
                rec["last_state"] = read_state(fv)
        log("dimenticata", gfile.get_uri())


_manager = None


def manager():
    global _manager
    if _manager is None:
        _manager = FolderViewManager()
    return _manager


class FolderViewExtension(GObject.GObject, Nautilus.MenuProvider):
    def __init__(self):
        super().__init__()
        manager()  # si collega a finestre e schede appena parte il ciclo principale

    def get_background_items(self, current_folder):
        gfile = current_folder.get_location()
        if not supports_memory(gfile):
            return []
        saved = read_saved(gfile)
        if saved is None:
            item = Nautilus.MenuItem(
                name="FolderViewExtension::Remember",
                label=_("remember"),
            )
            item.connect("activate", lambda *_: self.run(manager().remember, gfile))
        else:
            item = Nautilus.MenuItem(
                name="FolderViewExtension::Forget",
                label=_("forget", desc=describe(saved)),
            )
            item.connect("activate", lambda *_: self.run(manager().forget, gfile))
        return [item]

    def get_file_items(self, files):
        return []

    def run(self, func, gfile):
        try:
            func(gfile)
        except Exception as e:
            log("errore:", repr(e))
        self.emit_items_updated_signal()
