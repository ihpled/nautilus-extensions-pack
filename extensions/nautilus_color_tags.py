# Nautilus Color Tags — tag colorati stile macOS Finder salvati nei metadati GVFS
# (100% API ufficiale Nautilus 4.1: `MenuProvider`, `ColumnProvider`, `InfoProvider`).
#
# Funzionalità:
# - assegna uno o più tag colorati (🔴 Rosso, 🟠 Arancione, 🟡 Giallo, 🟢 Verde, 🔵 Blu,
#   🟣 Viola, ⚪ Grigio) a file e cartelle dal menu contestuale «Tag colorati»;
# - i tag sono salvati nel metadato GVFS `metadata::color-tags` (locale in
#   `~/.local/share/gvfs-metadata/`, sopravvive a spostamenti e rinomine in Nautilus);
# - espone la colonna «Tag» nella vista Elenco con pallini colorati + nomi localizzati;
# - supporta selezione singola e multipla (spunta `✓` se tutti gli elementi hanno il tag,
#   `–` se solo alcuni, clic per aggiungere o rimuovere) e «Rimuovi tutti i tag»;
# - nomi dei tag personalizzabili opzionalmente in `~/.config/nautilus-color-tags/config.json`
#   (es. `{"labels": {"red": "Urgente", "green": "Fatto"}}`).

import json
import os
import sys

import gi

gi.require_version("GObject", "2.0")
gi.require_version("Gio", "2.0")
gi.require_version("Nautilus", "4.1")

from gi.repository import Gio, GObject, Nautilus  # type: ignore  # noqa: E402

DEBUG = bool(os.environ.get("NCT_DEBUG"))

METADATA_KEY = "metadata::color-tags"
COLUMN_NAME = "NautilusColorTags::tags"
COLUMN_ATTR = "color_tags"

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


# --- estensione Nautilus (100% API ufficiale) -----------------------------------------


class ColorTagsExtension(
    GObject.GObject,
    Nautilus.ColumnProvider,
    Nautilus.InfoProvider,
    Nautilus.MenuProvider,
):
    def __init__(self):
        super().__init__()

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
            else:
                file_info.add_string_attribute(COLUMN_ATTR, "")
        except Exception as e:
            log("errore update_file_info:", repr(e))

    # MenuProvider

    def get_file_items(self, files):
        try:
            if not files:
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
        for (finfo, gfile), new_tags in zip(targets, updated):
            if write_file_tags(gfile, new_tags):
                finfo.invalidate_extension_info()

    def _on_clear_all(self, targets):
        for finfo, gfile in targets:
            if write_file_tags(gfile, []):
                finfo.invalidate_extension_info()
