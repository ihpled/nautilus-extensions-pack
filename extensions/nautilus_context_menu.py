# Nautilus Context Menu Organizer — riordina il menu contestuale di Nautilus 50–51
# e nasconde le voci «Avanzate» dietro Shift + Tasto destro (stile Windows Explorer).
#
# Funzionalità:
# - Modalità A (Shift + Tasto destro): le voci segnate come «Solo con Shift» (o Alt/Ctrl)
#   spariscono dal menu contestuale standard e compaiono solo tenendo premuto il modificatore
#   al clic destro (direttamente nella loro posizione oppure in un sottomenu «Avanzate»);
# - Riordinamento personalizzato di tutte le voci (estensioni di questo pack, estensioni
#   di terze parti e, volendo, voci native di Nautilus) e possibilità di nasconderle sempre;
# - Auto-scoperta automatica di tutte le voci viste aprendo qualsiasi menu contestuale;
# - Finestra GTK4/Adwaita dedicata (apribile da Opzioni vista ▾ -> Menu contestuale…) con
#   pulsanti Su/Giù e selettore di visibilità live, salvata in
#   `~/.config/nautilus-context-menu/config.json`.
#
# ATTENZIONE: intercetta i `Gtk.PopoverMenu` figli diretti di `NautilusFilesView` tramite
# emission hook GTK4 (`Gtk.Widget::show`) e ricostruisce al volo una copia del `Gio.Menu`
# senza alterare il modello interno di Nautilus. Ogni accesso è difensivo.

import json
import os
import re
import sys
import time
import urllib.parse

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

DEBUG = bool(os.environ.get("NCM_DEBUG"))

CONFIG_DIR = os.path.join(
    os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"),
    "nautilus-context-menu",
)
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")

VALID_MODIFIERS = ("shift", "alt", "ctrl")
VALID_DISPLAY_MODES = ("inline", "submenu")
VALID_VISIBILITIES = ("normal", "advanced", "hidden")
VALID_PLACEMENTS = ("open",)

MODIFIER_MASKS = {
    "shift": Gdk.ModifierType.SHIFT_MASK,
    "alt": Gdk.ModifierType.ALT_MASK,
    "ctrl": Gdk.ModifierType.CONTROL_MASK,
}

# Finestra temporale entro cui uno stato modificatore catturato su clic destro vale per il popover
CLICK_MOD_WINDOW_SEC = 0.75

_EXT_ACTION_RE = re.compile(r"^view\.extension_[^_]+_\d+_(.+)$")

PREFS_CSS = """
.ncm-page {
    padding: 12px 16px 20px 16px;
}
.ncm-empty {
    padding: 24px 16px;
}
.ncm-row-btn {
    min-width: 28px;
    min-height: 28px;
    padding: 2px;
}
.ncm-open-btn {
    min-height: 28px;
    padding: 2px 10px;
    font-size: 12px;
}
.ncm-sep-row {
    opacity: 0.85;
}
.ncm-drag-handle {
    opacity: 0.55;
}
.ncm-dragging {
    opacity: 0.35;
}
.ncm-drop-before {
    box-shadow: inset 0 2px 0 0 var(--accent-color, #3584e4);
}
.ncm-drop-after {
    box-shadow: inset 0 -2px 0 0 var(--accent-color, #3584e4);
}
"""

TRANSLATIONS = {
    "en": {
        "menu_configure": "Context Menu…",
        "advanced_submenu": "Advanced",
        "open_submenu": "Open",
        "open_toggle_label": "Open ›",
        "open_toggle_tip": "Move this item into the “Open” submenu",
        "win_title": "Context Menu",
        "win_subtitle": "Order items and hide advanced actions behind a modifier key",
        "btn_reset": "Reset",
        "btn_close": "Close",
        "group_behavior": "Modifier & Display",
        "mod_row": "Modifier key for advanced items",
        "mod_shift": "Shift + Right-click",
        "mod_alt": "Alt + Right-click",
        "mod_ctrl": "Ctrl + Right-click",
        "display_row": "When modifier is held, show advanced items",
        "display_inline": "Inline (in configured order)",
        "display_submenu": "In “Advanced” submenu",
        "group_items": "Menu Items",
        "group_items_desc": "Right-click any file or folder in Files to inspect and arrange its exact menu.",
        "scope_last": "Last menu",
        "scope_all": "All discovered",
        "show_native_btn": "Native",
        "show_native_tip": "Also show built-in GNOME Files menu items",
        "add_sep_btn": "Separator",
        "add_sep_tip": "Insert a horizontal separator (automatically hidden if empty)",
        "sep_label": "— Separator —",
        "sep_sub": "Splits menu into sections (auto-hidden when adjacent items are absent)",
        "remove_sep_tip": "Remove separator",
        "last_menu_hint": "Showing items from last right-click: {target}",
        "last_menu_none": "Right-click a file or folder first to capture its menu",
        "ctx_file": "File",
        "ctx_folder": "Folder",
        "ctx_multi": "Multi",
        "ctx_background": "Background",
        "vis_normal": "Always",
        "vis_advanced_shift": "Shift only",
        "vis_advanced_alt": "Alt only",
        "vis_advanced_ctrl": "Ctrl only",
        "vis_hidden": "Hidden",
        "kind_ext": "Extension",
        "kind_native": "Native",
        "kind_submenu": "Submenu",
        "move_up_tip": "Move up",
        "move_down_tip": "Move down",
        "empty_title": "No items discovered yet",
        "empty_desc": "Right-click a file or folder in GNOME Files once and reopen or keep this window open to populate the list.",
        "reset_confirm_title": "Reset Context Menu settings?",
        "reset_confirm_body": "This restores default order, removes custom separators, and shows all items normally.",
        "btn_cancel": "Cancel",
    },
    "it": {
        "menu_configure": "Menu contestuale…",
        "advanced_submenu": "Avanzate",
        "open_submenu": "Apri",
        "open_toggle_label": "Apri ›",
        "open_toggle_tip": "Sposta questa voce nel sottomenu «Apri»",
        "win_title": "Menu contestuale",
        "win_subtitle": "Riordina le voci e nascondi quelle avanzate dietro un tasto modificatore",
        "btn_reset": "Ripristina",
        "btn_close": "Chiudi",
        "group_behavior": "Modificatore e visualizzazione",
        "mod_row": "Tasto per mostrare le voci avanzate",
        "mod_shift": "Shift + Tasto destro",
        "mod_alt": "Alt + Tasto destro",
        "mod_ctrl": "Ctrl + Tasto destro",
        "display_row": "Con modificatore premuto, mostra le voci avanzate",
        "display_inline": "Nel menu (nell'ordine scelto)",
        "display_submenu": "Nel sottomenu «Avanzate»",
        "group_items": "Voci del menu",
        "group_items_desc": "Fai clic destro su file o cartelle in File per ispezionare e ordinare esattamente quel menu.",
        "scope_last": "Ultimo menu",
        "scope_all": "Tutte rilevate",
        "show_native_btn": "Native",
        "show_native_tip": "Mostra anche le voci native di GNOME Files",
        "add_sep_btn": "Separatore",
        "add_sep_tip": "Inserisci un separatore orizzontale (nascosto automaticamente se vuoto)",
        "sep_label": "— Separatore —",
        "sep_sub": "Divide le voci in sezioni (sparito automaticamente se adiacente a gruppi vuoti)",
        "remove_sep_tip": "Rimuovi separatore",
        "last_menu_hint": "Voci dell'ultimo clic destro: {target}",
        "last_menu_none": "Fai prima clic destro su un file o una cartella per catturarne il menu",
        "ctx_file": "File",
        "ctx_folder": "Cartella",
        "ctx_multi": "Multi",
        "ctx_background": "Sfondo",
        "vis_normal": "Sempre",
        "vis_advanced_shift": "Solo con Shift",
        "vis_advanced_alt": "Solo con Alt",
        "vis_advanced_ctrl": "Solo con Ctrl",
        "vis_hidden": "Nascosta",
        "kind_ext": "Estensione",
        "kind_native": "Nativa",
        "kind_submenu": "Sottomenu",
        "move_up_tip": "Sposta su",
        "move_down_tip": "Sposta giù",
        "empty_title": "Nessuna voce ancora rilevata",
        "empty_desc": "Fai clic destro almeno una volta su un file o una cartella in File (anche tenendo aperta questa finestra) per popolare la lista.",
        "reset_confirm_title": "Ripristinare le impostazioni del menu contestuale?",
        "reset_confirm_body": "Verrà ripristinato l'ordine predefinito, rimossi i separatori e tutte le voci torneranno visibili normalmente.",
        "btn_cancel": "Annulla",
    },
    "fr": {
        "menu_configure": "Menu contextuel…",
        "advanced_submenu": "Avancé",
        "open_submenu": "Ouvrir",
        "open_toggle_label": "Ouvrir ›",
        "open_toggle_tip": "Déplacer cet élément dans le sous-menu « Ouvrir »",
        "win_title": "Menu contextuel",
        "win_subtitle": "Réorganiser les éléments et masquer les actions avancées derrière une touche",
        "btn_reset": "Réinitialiser",
        "btn_close": "Fermer",
        "group_behavior": "Modificateur et affichage",
        "mod_row": "Touche pour afficher les éléments avancés",
        "mod_shift": "Maj + Clic droit",
        "mod_alt": "Alt + Clic droit",
        "mod_ctrl": "Ctrl + Clic droit",
        "display_row": "Avec la touche maintenue, afficher les éléments avancés",
        "display_inline": "Dans le menu (dans l’ordre choisi)",
        "display_submenu": "Dans le sous-menu « Avancé »",
        "group_items": "Éléments du menu",
        "group_items_desc": "Faites un clic droit sur un fichier ou dossier dans Fichiers pour organiser exactement ce menu.",
        "scope_last": "Dernier menu",
        "scope_all": "Tous détectés",
        "show_native_btn": "Natives",
        "show_native_tip": "Afficher aussi les actions natives de Fichiers",
        "add_sep_btn": "Séparateur",
        "add_sep_tip": "Insérer un séparateur horizontal (masqué automatiquement s’il est vide)",
        "sep_label": "— Séparateur —",
        "sep_sub": "Divise le menu en sections (masqué si les groupes voisins sont vides)",
        "remove_sep_tip": "Supprimer le séparateur",
        "last_menu_hint": "Éléments du dernier clic droit : {target}",
        "last_menu_none": "Faites d’abord un clic droit sur un fichier ou dossier pour capturer son menu",
        "ctx_file": "Fichier",
        "ctx_folder": "Dossier",
        "ctx_multi": "Multi",
        "ctx_background": "Arrière-plan",
        "vis_normal": "Toujours",
        "vis_advanced_shift": "Avec Maj uniquement",
        "vis_advanced_alt": "Avec Alt uniquement",
        "vis_advanced_ctrl": "Avec Ctrl uniquement",
        "vis_hidden": "Masquée",
        "kind_ext": "Extension",
        "kind_native": "Native",
        "kind_submenu": "Sous-menu",
        "move_up_tip": "Monter",
        "move_down_tip": "Descendre",
        "empty_title": "Aucun élément détecté pour l’instant",
        "empty_desc": "Faites un clic droit sur un fichier ou dossier dans Fichiers pour remplir automatiquement cette liste.",
        "reset_confirm_title": "Réinitialiser le menu contextuel ?",
        "reset_confirm_body": "L’ordre par défaut sera restauré, les séparateurs supprimés et tous les éléments redeviendront visibles.",
        "btn_cancel": "Annuler",
    },
    "de": {
        "menu_configure": "Kontextmenü…",
        "advanced_submenu": "Erweitert",
        "open_submenu": "Öffnen",
        "open_toggle_label": "Öffnen ›",
        "open_toggle_tip": "Diesen Eintrag in das Untermenü „Öffnen“ verschieben",
        "win_title": "Kontextmenü",
        "win_subtitle": "Einträge sortieren und erweiterte Aktionen hinter einer Modifikatortaste verbergen",
        "btn_reset": "Zurücksetzen",
        "btn_close": "Schließen",
        "group_behavior": "Modifikator & Anzeige",
        "mod_row": "Taste für erweiterte Einträge",
        "mod_shift": "Umschalt + Rechtsklick",
        "mod_alt": "Alt + Rechtsklick",
        "mod_ctrl": "Strg + Rechtsklick",
        "display_row": "Bei gedrückter Taste erweiterte Einträge anzeigen",
        "display_inline": "Direkt im Menü (in gewählter Reihenfolge)",
        "display_submenu": "Im Untermenü „Erweitert“",
        "group_items": "Menüeinträge",
        "group_items_desc": "Klicken Sie in Dateien mit rechts auf Dateien oder Ordner, um genau dieses Menü anzupassen.",
        "scope_last": "Letztes Menü",
        "scope_all": "Alle erkannten",
        "show_native_btn": "Nativ",
        "show_native_tip": "Auch eingebaute Einträge von GNOME Dateien anzeigen",
        "add_sep_btn": "Trennlinie",
        "add_sep_tip": "Horizontale Trennlinie einfügen (wird ausgeblendet, wenn leer)",
        "sep_label": "— Trennlinie —",
        "sep_sub": "Teilt das Menü in Abschnitte (automatisch ausgeblendet, wenn leer)",
        "remove_sep_tip": "Trennlinie entfernen",
        "last_menu_hint": "Einträge vom letzten Rechtsklick: {target}",
        "last_menu_none": "Zuerst auf eine Datei oder einen Ordner rechtsklicken",
        "ctx_file": "Datei",
        "ctx_folder": "Ordner",
        "ctx_multi": "Mehrfach",
        "ctx_background": "Hintergrund",
        "vis_normal": "Immer",
        "vis_advanced_shift": "Nur mit Umschalt",
        "vis_advanced_alt": "Nur mit Alt",
        "vis_advanced_ctrl": "Nur mit Strg",
        "vis_hidden": "Ausgeblendet",
        "kind_ext": "Erweiterung",
        "kind_native": "Nativ",
        "kind_submenu": "Untermenü",
        "move_up_tip": "Nach oben",
        "move_down_tip": "Nach unten",
        "empty_title": "Noch keine Einträge erkannt",
        "empty_desc": "Klicken Sie einmal mit rechts auf eine Datei oder einen Ordner in Dateien, um die Liste zu füllen.",
        "reset_confirm_title": "Kontextmenü-Einstellungen zurücksetzen?",
        "reset_confirm_body": "Die Standardreihenfolge wird wiederhergestellt, Trennlinien entfernt und alle Einträge wieder angezeigt.",
        "btn_cancel": "Abbrechen",
    },
    "es": {
        "menu_configure": "Menú contextual…",
        "advanced_submenu": "Avanzadas",
        "open_submenu": "Abrir",
        "open_toggle_label": "Abrir ›",
        "open_toggle_tip": "Mover este elemento al submenú «Abrir»",
        "win_title": "Menú contextual",
        "win_subtitle": "Ordena elementos y oculta acciones avanzadas tras una tecla modificadora",
        "btn_reset": "Restablecer",
        "btn_close": "Cerrar",
        "group_behavior": "Modificador y visualización",
        "mod_row": "Tecla para mostrar elementos avanzados",
        "mod_shift": "Mayús + Clic derecho",
        "mod_alt": "Alt + Clic derecho",
        "mod_ctrl": "Ctrl + Clic derecho",
        "display_row": "Con modificador pulsado, mostrar elementos avanzados",
        "display_inline": "En el menú (en el orden elegido)",
        "display_submenu": "En el submenú «Avanzadas»",
        "group_items": "Elementos del menú",
        "group_items_desc": "Haz clic derecho en archivos o carpetas en Archivos para ordenar exactamente ese menú.",
        "scope_last": "Último menú",
        "scope_all": "Todos",
        "show_native_btn": "Nativas",
        "show_native_tip": "Mostrar también los elementos nativos de Archivos",
        "add_sep_btn": "Separador",
        "add_sep_tip": "Insertar un separador horizontal (se oculta automáticamente si queda vacío)",
        "sep_label": "— Separador —",
        "sep_sub": "Divide el menú en secciones (oculto si los grupos contiguos están vacíos)",
        "remove_sep_tip": "Quitar separador",
        "last_menu_hint": "Elementos del último clic derecho: {target}",
        "last_menu_none": "Haz clic derecho primero en un archivo o carpeta para capturar su menú",
        "ctx_file": "Archivo",
        "ctx_folder": "Carpeta",
        "ctx_multi": "Múltiple",
        "ctx_background": "Fondo",
        "vis_normal": "Siempre",
        "vis_advanced_shift": "Solo con Mayús",
        "vis_advanced_alt": "Solo con Alt",
        "vis_advanced_ctrl": "Solo con Ctrl",
        "vis_hidden": "Oculta",
        "kind_ext": "Extensión",
        "kind_native": "Nativa",
        "kind_submenu": "Submenú",
        "move_up_tip": "Subir",
        "move_down_tip": "Bajar",
        "empty_title": "Aún no se han detectado elementos",
        "empty_desc": "Haz clic derecho una vez en un archivo o carpeta en Archivos para rellenar esta lista automáticamente.",
        "reset_confirm_title": "¿Restablecer la configuración del menú contextual?",
        "reset_confirm_body": "Se restaurará el orden predeterminado, se quitarán los separadores y todos los elementos volverán a mostrarse.",
        "btn_cancel": "Cancelar",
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
        print("[context-menu]", *args, file=sys.stderr, flush=True)


# --- logica pura (testabile senza Nautilus) -------------------------------------------


def default_config():
    return {
        "modifier": "shift",  # "shift" | "alt" | "ctrl"
        "advanced_display": "inline",  # "inline" | "submenu"
        "order": [],  # lista di canonical_id nell'ordine desiderato
        "visibility": {},  # canonical_id -> "normal" | "advanced" | "hidden"
        "placement": {},  # canonical_id -> "open" (sottomenu Open)
        "known_items": {},  # canonical_id -> {"label": str, "kind": "extension"|"native"|"submenu"}
    }


VALID_CONTEXTS = ("file", "folder", "multi", "background")


def is_separator_id(cid):
    return isinstance(cid, str) and cid.startswith("sep:")


def next_separator_id(order):
    used = {x for x in order if is_separator_id(x)}
    i = 1
    while f"sep:{i}" in used:
        i += 1
    return f"sep:{i}"


def add_separator_to_order(order, visible_ids):
    """Inserisce un nuovo separatore nell'ordine subito dopo il primo elemento visibile
    (o in cima se la lista ha <= 1 elemento) e restituisce `(new_order, sep_id)`."""
    full = list(order)
    seen = set(full)
    for vid in visible_ids:
        if vid not in seen:
            full.append(vid)
            seen.add(vid)
    sep_id = next_separator_id(full)
    if visible_ids:
        insert_after = visible_ids[0]
        pos = full.index(insert_after) + 1
        full.insert(pos, sep_id)
    else:
        full.append(sep_id)
    return (full, sep_id)


def remove_separator_from_order(order, sep_id):
    return [x for x in order if x != sep_id]


def load_config(path=CONFIG_PATH):
    cfg = default_config()
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if not isinstance(raw, dict):
            return cfg
        if raw.get("modifier") in VALID_MODIFIERS:
            cfg["modifier"] = raw["modifier"]
        if raw.get("advanced_display") in VALID_DISPLAY_MODES:
            cfg["advanced_display"] = raw["advanced_display"]
        if isinstance(raw.get("order"), list):
            seen = set()
            order = []
            for x in raw["order"]:
                if isinstance(x, str) and x and x not in seen:
                    seen.add(x)
                    order.append(x)
            cfg["order"] = order
        if isinstance(raw.get("visibility"), dict):
            for k, v in raw["visibility"].items():
                if isinstance(k, str) and v in VALID_VISIBILITIES:
                    cfg["visibility"][k] = v
        if isinstance(raw.get("placement"), dict):
            for k, v in raw["placement"].items():
                if isinstance(k, str) and v in VALID_PLACEMENTS:
                    cfg["placement"][k] = v
        if isinstance(raw.get("known_items"), dict):
            for k, meta in raw["known_items"].items():
                if isinstance(k, str) and isinstance(meta, dict):
                    lbl = meta.get("label")
                    kind = meta.get("kind")
                    if isinstance(lbl, str) and lbl and kind in ("extension", "native", "submenu"):
                        ctxs = []
                        if isinstance(meta.get("contexts"), list):
                            ctxs = [c for c in VALID_CONTEXTS if c in meta["contexts"]]
                        entry = {"label": lbl, "kind": kind}
                        if ctxs:
                            entry["contexts"] = ctxs
                        cfg["known_items"][k] = entry
    except (OSError, ValueError):
        pass
    return cfg


def save_config(cfg, path=CONFIG_PATH):
    try:
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        payload = {
            "modifier": cfg.get("modifier", "shift"),
            "advanced_display": cfg.get("advanced_display", "inline"),
            "order": list(cfg.get("order", [])),
            "visibility": {
                k: v
                for k, v in cfg.get("visibility", {}).items()
                if v in ("advanced", "hidden")
            },
            "placement": {
                k: v
                for k, v in cfg.get("placement", {}).items()
                if v in VALID_PLACEMENTS
            },
            "known_items": dict(cfg.get("known_items", {})),
        }
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2, ensure_ascii=False)
            f.write("\n")
        os.replace(tmp, path)
    except OSError as e:
        log("impossibile salvare config:", repr(e))


def clean_mnemonic_label(label):
    """Rimuove gli underscore mnemonici GTK (`_Rename` -> `Rename`, `__a` -> `_a`)."""
    if not label:
        return ""
    out = []
    i = 0
    n = len(label)
    while i < n:
        if label[i] == "_":
            if i + 1 < n and label[i + 1] == "_":
                out.append("_")
                i += 2
            else:
                i += 1
        else:
            out.append(label[i])
            i += 1
    return "".join(out).strip()


def canonical_item_id(action, label=None, has_submenu=False):
    """Produce un ID stabile e indipendente dalla lingua/posizione per una voce `Gio.Menu`:
    - `view.extension_extensions_2_NautilusBulkRename%3A%3AOpen` ->
      `("ext:NautilusBulkRename::Open", "extension")`
    - `view.compress` -> `("native:view.compress", "native")`
    - sottomenu nativo senza action -> `("submenu:<label>", "submenu")`."""
    if action and isinstance(action, str):
        m = _EXT_ACTION_RE.match(action)
        if m:
            raw_name = urllib.parse.unquote(m.group(1))
            if raw_name.startswith("CustomActions::") and raw_name.endswith("::bg"):
                raw_name = raw_name[:-4]
            return (f"ext:{raw_name}", "extension")
        return (f"native:{action}", "native")
    clean = clean_mnemonic_label(label or "")
    if clean and has_submenu:
        return (f"submenu:{clean}", "submenu")
    if clean:
        return (f"label:{clean}", "native")
    return (None, None)


def item_visibility(cfg, cid):
    if not cid:
        return "normal"
    v = cfg.get("visibility", {}).get(cid, "normal")
    return v if v in VALID_VISIBILITIES else "normal"


def item_in_open(cfg, cid):
    if not cid:
        return False
    return cfg.get("placement", {}).get(cid) == "open"


def move_item_in_order(order, visible_ids, cid, delta):
    """Sposta `cid` su (`delta=-1`) o giù (`delta=+1`) rispetto agli elementi attualmente
    visibili (`visible_ids`), restituendo la nuova lista `order` completa."""
    if cid not in visible_ids:
        return list(order)
    full = list(order)
    seen = set(full)
    for vid in visible_ids:
        if vid not in seen:
            full.append(vid)
            seen.add(vid)

    vis_pos = visible_ids.index(cid)
    target_vis_pos = vis_pos + delta
    if target_vis_pos < 0 or target_vis_pos >= len(visible_ids):
        return full

    neighbor = visible_ids[target_vis_pos]
    idx_a = full.index(cid)
    idx_b = full.index(neighbor)
    full[idx_a], full[idx_b] = full[idx_b], full[idx_a]
    return full


def reorder_item_by_drop(order, visible_ids, src_cid, target_cid, place_after=False):
    """Sposta `src_cid` prima o dopo `target_cid` (drag & drop) preservando tutti
    gli elementi non visibili in `order`."""
    if not src_cid or not target_cid or src_cid == target_cid:
        return list(order)
    if src_cid not in visible_ids or target_cid not in visible_ids:
        return list(order)

    full = list(order)
    seen = set(full)
    for vid in visible_ids:
        if vid not in seen:
            full.append(vid)
            seen.add(vid)

    full.remove(src_cid)
    dst_idx = full.index(target_cid)
    if place_after:
        dst_idx += 1
    full.insert(dst_idx, src_cid)
    return full


def record_discovered_items(cfg, discovered, context_tag=None):
    """Aggiorna `cfg["known_items"]` con `discovered` (`[(cid, label, kind), ...]`)
    e registra il contesto in cui ogni voce è comparsa (`file`, `folder`, `multi`, `background`).
    Restituisce True se almeno un elemento è nuovo o aggiornato."""
    known = cfg.setdefault("known_items", {})
    changed = False
    for cid, label, kind in discovered:
        if not cid or not label or is_separator_id(cid):
            continue
        prev = known.get(cid)
        prev_ctxs = list(prev.get("contexts", [])) if isinstance(prev, dict) else []
        new_ctxs = list(prev_ctxs)
        if context_tag in VALID_CONTEXTS and context_tag not in new_ctxs:
            new_ctxs.append(context_tag)
            new_ctxs = [c for c in VALID_CONTEXTS if c in new_ctxs]
        new_entry = {"label": label, "kind": kind}
        if new_ctxs:
            new_entry["contexts"] = new_ctxs
        if prev != new_entry:
            known[cid] = new_entry
            changed = True
    return changed


def _compute_order_layout(order):
    """Mappa ogni `cid` in `order` a `(chunk_idx, rank)` incrementando `chunk_idx`
    a ogni separatore `sep:*`."""
    pos_map = {}
    chunk = 0
    for rank, entry in enumerate(order):
        if is_separator_id(entry):
            chunk += 1
        else:
            pos_map[entry] = (chunk, rank)
    return (pos_map, chunk, len(order))


def _append_ordered_with_separators(target_menu, items, pos_map, fallback_chunk, fallback_rank):
    """Ordina `items` (`[(cid, orig_idx, Gio.MenuItem), ...]`) e li inserisce in `target_menu`,
    spezzandoli in sotto-sezioni a ogni separatore attivo e scartando automaticamente
    i blocchi vuoti (zero separatori doppi o pendenti)."""
    if not items:
        return
    buckets = {}
    for cid, orig_idx, mi in items:
        ch, rk = pos_map.get(cid, (fallback_chunk, fallback_rank))
        buckets.setdefault(ch, []).append((rk, orig_idx, mi))

    non_empty = []
    for ch in sorted(buckets.keys()):
        group = buckets[ch]
        group.sort(key=lambda t: (t[0], t[1]))
        non_empty.append([mi for _rk, _oi, mi in group])

    if len(non_empty) == 1:
        for mi in non_empty[0]:
            target_menu.append_item(mi)
    else:
        for group_items in non_empty:
            sec = Gio.Menu()
            for mi in group_items:
                sec.append_item(mi)
            target_menu.append_section(None, sec)


# --- trasformazione Gio.Menu ----------------------------------------------------------


def _str_attr(model, idx, name):
    v = model.get_item_attribute_value(idx, name, None)
    if v is not None and v.is_of_type(GLib.VariantType.new("s")):
        return v.get_string()
    return None


def _clone_menu_item(model, idx):
    new_it = Gio.MenuItem.new(None, None)
    ait = model.iterate_item_attributes(idx)
    while ait.next():
        new_it.set_attribute_value(ait.get_name(), ait.get_value())
    lit = model.iterate_item_links(idx)
    while lit.next():
        new_it.set_link(lit.get_name(), lit.get_value())
    return new_it


def _clone_menu_model(src_model):
    """Copia profonda di un `Gio.MenuModel` in un nuovo `Gio.Menu` senza mutare l'originale."""
    out = Gio.Menu()
    n = src_model.get_n_items()
    for i in range(n):
        new_it = Gio.MenuItem.new(None, None)
        ait = src_model.iterate_item_attributes(i)
        while ait.next():
            new_it.set_attribute_value(ait.get_name(), ait.get_value())
        lit = src_model.iterate_item_links(i)
        while lit.next():
            lname = lit.get_name()
            lval = lit.get_value()
            if lval is not None:
                new_it.set_link(lname, _clone_menu_model(lval))
        out.append_item(new_it)
    return out


def _menu_contains_any_action(model, action_set):
    if model is None:
        return False
    for i in range(model.get_n_items()):
        sec = model.get_item_link(i, Gio.MENU_LINK_SECTION)
        if sec is not None and _menu_contains_any_action(sec, action_set):
            return True
        act = _str_attr(model, i, "action")
        if act in action_set:
            return True
    return False


_NATIVE_OPEN_SUBMENU_ACTIONS = frozenset(
    {
        "view.open-with-default-application",
        "view.open-item-new-tab",
        "view.open-item-new-window",
    }
)


def _is_hidden_native_open_submenu(model, idx, sub_link):
    """True se è l'item nativo `open_in_view_submenu` nascosto da Nautilus (es. sui file singoli)."""
    if sub_link is None:
        return False
    if _str_attr(model, idx, "nautilus-menu-item") != "open_in_view_submenu":
        return False
    return _str_attr(model, idx, "action") == "doesnt-exist" or bool(_str_attr(model, idx, "hidden-when"))


def _is_native_open_submenu(model, idx, sub_link):
    if sub_link is None:
        return False
    # Sui file singoli Nautilus nasconde il sottomenu nativo Open impostando
    # `hidden-when` ("action-missing" / "action-disabled") o `action="doesnt-exist"`.
    if _str_attr(model, idx, "action") == "doesnt-exist":
        return False
    if _str_attr(model, idx, "hidden-when"):
        return False
    if _str_attr(model, idx, "nautilus-menu-item") == "open_in_view_submenu":
        return True
    return _menu_contains_any_action(sub_link, _NATIVE_OPEN_SUBMENU_ACTIONS)


def _model_has_native_open_submenu(model):
    if model is None:
        return False
    for i in range(model.get_n_items()):
        sec = model.get_item_link(i, Gio.MENU_LINK_SECTION)
        if sec is not None and _model_has_native_open_submenu(sec):
            return True
        sub = model.get_item_link(i, Gio.MENU_LINK_SUBMENU)
        if _is_native_open_submenu(model, i, sub):
            return True
    return False


def _populate_open_submenu(target_menu, items, pos_map, fallback_chunk, fallback_rank, *, as_appended_section):
    """Popola `target_menu` con `items` ordinati e con eventuali separatori interni."""
    tmp = Gio.Menu()
    _append_ordered_with_separators(tmp, items, pos_map, fallback_chunk, fallback_rank)
    n_sub = tmp.get_n_items()
    if n_sub == 0:
        return
    all_sub_sections = all(
        tmp.get_item_link(j, Gio.MENU_LINK_SECTION) is not None for j in range(n_sub)
    )
    if all_sub_sections:
        for j in range(n_sub):
            target_menu.append_item(_clone_menu_item(tmp, j))
    elif as_appended_section:
        target_menu.append_section(None, tmp)
    else:
        for j in range(n_sub):
            target_menu.append_item(_clone_menu_item(tmp, j))


def transform_menu_model(model, cfg, modifier_held=False, lang=None):
    """Ricostruisce un `Gio.Menu` a partire da `model` applicando visibilità (Modalità A),
    spostamento nel sottomenu «Open», ordine personalizzato e separatori autopulenti.
    Non muta `model`. Restituisce `(new_menu, discovered_list)` dove `discovered_list`
    contiene `(cid, clean_label, kind)` per tutte le voci trovate."""
    order = cfg.get("order", [])
    pos_map, fallback_chunk, fallback_rank = _compute_order_layout(order)
    adv_display = cfg.get("advanced_display", "inline")

    discovered = []
    advanced_collected = []  # solo se modifier_held e adv_display == "submenu"
    open_collected = []  # voci marcate placement="open"
    open_submenu_target = None
    # Posizione nella prima sezione dove inserire il sottomenu Open su file / sfondo:
    # `(Gio.Menu, insert_pos_or_None)`
    open_insert_slot = None
    first_nonempty_section = None

    def _process_container(src_model):
        nonlocal open_submenu_target, open_insert_slot, first_nonempty_section
        out = Gio.Menu()
        n = src_model.get_n_items()
        pending_items = []
        open_after_count = None

        def _flush_pending():
            nonlocal open_insert_slot, open_after_count
            if not pending_items:
                return
            base_before = out.get_n_items()
            _append_ordered_with_separators(
                out, pending_items, pos_map, fallback_chunk, fallback_rank
            )
            if open_after_count is not None and open_insert_slot is None:
                # Inserisce nel punto esatto di `open_in_view_submenu` (file) o subito dopo
                # `Open With…` (`view.open-current-directory-with-other-application`, sfondo/3-dots)
                pos = min(out.get_n_items(), base_before + open_after_count)
                open_insert_slot = (out, pos)
            open_after_count = None
            pending_items.clear()

        for i in range(n):
            sec_link = src_model.get_item_link(i, Gio.MENU_LINK_SECTION)
            if sec_link is not None:
                _flush_pending()
                new_sec = _process_container(sec_link)
                n_sub = new_sec.get_n_items()
                if n_sub > 0:
                    # In GTK4 (GtkPopoverMenu), i separatori visivi compaiono solo tra sezioni
                    # sorelle di livello 1: se `new_sec` è stata spezzata dai separatori utente
                    # in sotto-sezioni, promuoviamole direttamente in `out`.
                    all_sub_sections = all(
                        new_sec.get_item_link(j, Gio.MENU_LINK_SECTION) is not None
                        for j in range(n_sub)
                    )
                    if all_sub_sections:
                        for j in range(n_sub):
                            cloned_s = _clone_menu_item(new_sec, j)
                            out.append_item(cloned_s)
                    else:
                        if first_nonempty_section is None:
                            first_nonempty_section = new_sec
                        sec_item = Gio.MenuItem.new_section(None, new_sec)
                        ait = src_model.iterate_item_attributes(i)
                        while ait.next():
                            sec_item.set_attribute_value(ait.get_name(), ait.get_value())
                        out.append_item(sec_item)
                continue

            sub_link = src_model.get_item_link(i, Gio.MENU_LINK_SUBMENU)
            action = _str_attr(src_model, i, "action")
            label = _str_attr(src_model, i, "label")
            clean_lbl = clean_mnemonic_label(label)
            cid, kind = canonical_item_id(action, label=label, has_submenu=(sub_link is not None))
            is_open_sub = _is_native_open_submenu(src_model, i, sub_link)
            is_hidden_open = _is_hidden_native_open_submenu(src_model, i, sub_link)

            if cid and clean_lbl and kind:
                discovered.append((cid, clean_lbl, kind))

            vis = item_visibility(cfg, cid)
            if vis == "hidden":
                continue

            if is_open_sub:
                cloned = _clone_menu_item(src_model, i)
                cloned_sub = _clone_menu_model(sub_link)
                cloned.set_submenu(cloned_sub)
                if open_submenu_target is None:
                    open_submenu_target = cloned_sub
                pending_items.append((cid, i, cloned))
                continue

            if is_hidden_open and open_after_count is None:
                # Ricorda la posizione esatta del sottomenu Open nella prima sezione (file singoli)
                open_after_count = len(pending_items)

            if item_in_open(cfg, cid):
                if vis == "advanced" and not modifier_held:
                    continue
                cloned = _clone_menu_item(src_model, i)
                open_collected.append((cid, len(open_collected), cloned))
                continue

            if vis == "advanced":
                if not modifier_held:
                    continue
                cloned = _clone_menu_item(src_model, i)
                if adv_display == "submenu":
                    advanced_collected.append((cid, len(advanced_collected), cloned))
                else:
                    pending_items.append((cid, i, cloned))
                continue

            pending_items.append((cid, i, _clone_menu_item(src_model, i)))
            if action == "view.open-current-directory-with-other-application" and open_after_count is None:
                # Sfondo / 3-dots menu: inserisce Open › subito dopo "Open With…"
                open_after_count = len(pending_items)

        _flush_pending()
        return out

    result = _process_container(model)

    if open_collected:
        if open_submenu_target is not None:
            _populate_open_submenu(
                open_submenu_target,
                open_collected,
                pos_map,
                fallback_chunk,
                fallback_rank,
                as_appended_section=True,
            )
        else:
            new_open_sub = Gio.Menu()
            _populate_open_submenu(
                new_open_sub,
                open_collected,
                pos_map,
                fallback_chunk,
                fallback_rank,
                as_appended_section=False,
            )
            sub_item = Gio.MenuItem.new_submenu(_("open_submenu", lang=lang), new_open_sub)
            if open_insert_slot is not None:
                target_sec, pos = open_insert_slot
                target_sec.insert_item(pos, sub_item)
            elif first_nonempty_section is not None:
                first_nonempty_section.append_item(sub_item)
            else:
                open_sec = Gio.Menu()
                open_sec.append_item(sub_item)
                result.prepend_section(None, open_sec)

    if modifier_held and adv_display == "submenu" and advanced_collected:
        adv_menu = Gio.Menu()
        _append_ordered_with_separators(
            adv_menu, advanced_collected, pos_map, fallback_chunk, fallback_rank
        )
        adv_section = Gio.Menu()
        adv_section.append_submenu(_("advanced_submenu", lang=lang), adv_menu)
        result.append_section(None, adv_section)

    return (result, discovered)


# --- helper widget interni di Nautilus ------------------------------------------------


def type_name(obj):
    return obj.__gtype__.name


def walk(widget):
    yield widget
    child = widget.get_first_child()
    while child is not None:
        yield from walk(child)
        child = child.get_next_sibling()


_FOLDER_MENU_ACTIONS = frozenset(
    {
        "view.new-folder",
        "view.current-directory-properties",
        "view.paste",
        "view.select-all",
        "view.current-directory-console",
        "view.copy-current-location",
        "slot.bookmark-current-directory",
    }
)


def _menu_looks_like_folder_context_menu(model):
    """Restituisce True se `model` contiene azioni tipiche del menu contestuale cartella/sfondo."""
    if model is None:
        return False
    n = model.get_n_items()
    for i in range(n):
        sec = model.get_item_link(i, Gio.MENU_LINK_SECTION)
        if sec is not None and _menu_looks_like_folder_context_menu(sec):
            return True
        action = _str_attr(model, i, "action")
        if action and (action in _FOLDER_MENU_ACTIONS or action.startswith("view.extension_")):
            return True
    return False


def _find_context_menu_host(popover):
    """Restituisce `(host_widget, is_pathbar)` se `popover` è il menu contestuale di
    `NautilusFilesView` oppure il menu ellipsis della cartella aperta in `NautilusPathBar`,
    altrimenti `(None, False)`."""
    parent = popover.get_parent()
    if parent is None:
        return (None, False)
    if type_name(parent) == "NautilusFilesView":
        return (parent, False)

    # Menu ellipsis (⋮) della cartella corrente nella pathbar / toolbar
    cur = parent
    for _ in range(10):
        if cur is None:
            break
        tname = type_name(cur)
        if tname == "NautilusViewControls":
            return (None, False)
        if tname in ("NautilusPathBar", "NautilusToolbar"):
            return (cur, True)
        cur = cur.get_parent()
    return (None, False)


def detect_menu_context(files_view, discovered_ids, is_pathbar=False):
    """Deduce `(context_tag, target_label)` per il menu appena aperto."""
    if is_pathbar:
        return ("background", _("ctx_background"))
    id_set = set(discovered_ids)
    if "native:view.new-folder" in id_set and "native:view.rename" not in id_set:
        return ("background", _("ctx_background"))

    try:
        model = None
        for w in walk(files_view):
            if isinstance(w, (Gtk.GridView, Gtk.ListView)):
                model = w.get_model()
                if model is not None:
                    break
        if model is not None:
            bitset = model.get_selection()
            n_sel = bitset.get_size() if bitset is not None else 0
            if n_sel >= 2:
                return ("multi", f"{n_sel} ({_('ctx_multi')})")
            if n_sel == 1:
                ok, _it, pos = Gtk.BitsetIter.init_first(bitset)
                if ok:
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
                        name = nfile.get_name() or ""
                        if nfile.is_directory():
                            return ("folder", f"{name}/" if name else _("ctx_folder"))
                        return ("file", name or _("ctx_file"))
    except Exception:
        pass
    return ("file", _("ctx_file"))


def inject_view_menu_action(window, action_name, label):
    """Aggiunge la voce «Menu contestuale…» nella sezione condivisa del menu View Options
    (`NautilusViewControls`), senza toccare il menu contestuale dei file."""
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
                    section.append_item(Gio.MenuItem.new(label, full_action))
            continue
        child = w.get_first_child()
        while child is not None:
            stack.append(child)
            child = child.get_next_sibling()


# --- finestra GTK4 / Adwaita di configurazione ----------------------------------------


def compute_autoscroll_step(y, height, zone=64.0, max_step=16.0):
    """Calcola il passo verticale (px/frame) per l'autoscroll durante un drag & drop
    vicino al bordo superiore o inferiore di una `Gtk.ScrolledWindow`."""
    if height <= 0:
        return 0.0
    eff_zone = min(zone, height / 3.0)
    if eff_zone <= 0:
        return 0.0
    if y < eff_zone:
        ratio = (eff_zone - max(0.0, y)) / eff_zone
        return -max(2.0, max_step * ratio)
    if y > (height - eff_zone):
        ratio = (min(height, y) - (height - eff_zone)) / eff_zone
        return max(2.0, max_step * ratio)
    return 0.0


class ContextMenuPrefsWindow(Adw.Window):
    def __init__(self, manager, parent=None):
        super().__init__(
            transient_for=parent,
            modal=False,
            default_width=680,
            default_height=700,
        )
        self.set_size_request(540, 480)
        self.manager = manager
        self.scope_mode = "last" if getattr(manager, "last_menu_ids", None) else "all"
        self.show_native = False
        self.syncing = False
        self.closed = False
        self.item_rows = []
        self._autoscroll_step = 0.0
        self._autoscroll_source = 0

        self._build_ui()
        self._connect_shortcuts()
        self.connect("close-request", self._on_close)
        self.refresh_list()

    def _esc(self, key):
        return GLib.markup_escape_text(_(key))

    def _build_ui(self):
        toolbar = Adw.ToolbarView()
        self.set_content(toolbar)

        header = Adw.HeaderBar()
        reset_btn = Gtk.Button(label=_("btn_reset"))
        reset_btn.connect("clicked", lambda *_: self._confirm_reset())
        header.pack_start(reset_btn)

        title = Adw.WindowTitle(title=_("win_title"), subtitle=_("win_subtitle"))
        header.set_title_widget(title)
        toolbar.add_top_bar(header)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.scroll = scroll
        self._install_dnd_autoscroll(scroll)

        clamp = Adw.Clamp()
        clamp.set_maximum_size(640)
        clamp.set_tightening_threshold(480)

        page_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        page_box.add_css_class("ncm-page")
        clamp.set_child(page_box)
        scroll.set_child(clamp)
        toolbar.set_content(scroll)

        # Gruppo 1: Modificatore e visualizzazione
        beh_group = Adw.PreferencesGroup(title=self._esc("group_behavior"))

        self.mod_row = Adw.ComboRow(title=self._esc("mod_row"))
        if hasattr(self.mod_row, "set_use_subtitle"):
            self.mod_row.set_use_subtitle(True)
        self.mod_row.set_model(
            Gtk.StringList.new([_("mod_shift"), _("mod_alt"), _("mod_ctrl")])
        )
        self.mod_row.set_selected(VALID_MODIFIERS.index(self.manager.config["modifier"]))
        self.mod_row.connect("notify::selected", self._on_modifier_changed)
        beh_group.add(self.mod_row)

        self.display_row = Adw.ComboRow(title=self._esc("display_row"))
        if hasattr(self.display_row, "set_use_subtitle"):
            self.display_row.set_use_subtitle(True)
        self.display_row.set_model(
            Gtk.StringList.new([_("display_inline"), _("display_submenu")])
        )
        self.display_row.set_selected(
            VALID_DISPLAY_MODES.index(self.manager.config["advanced_display"])
        )
        self.display_row.connect("notify::selected", self._on_display_changed)
        beh_group.add(self.display_row)

        page_box.append(beh_group)

        # Gruppo 2: Lista voci ordinate, filtro Ultimo menu / Tutte, Native e + Separatore
        self.items_group = Adw.PreferencesGroup(
            title=self._esc("group_items"),
            description=self._esc("group_items_desc"),
        )

        controls_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        controls_box.set_valign(Gtk.Align.CENTER)

        scope_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        scope_box.add_css_class("linked")
        self.scope_btns = {}
        first_btn = None
        for skey, lkey in (("last", "scope_last"), ("all", "scope_all")):
            btn = Gtk.ToggleButton(label=_(lkey))
            if first_btn is None:
                first_btn = btn
            else:
                btn.set_group(first_btn)
            btn.set_active(skey == self.scope_mode)
            btn.connect("toggled", self._on_scope_toggled, skey)
            scope_box.append(btn)
            self.scope_btns[skey] = btn
        controls_box.append(scope_box)

        self.native_btn = Gtk.ToggleButton(label=_("show_native_btn"))
        self.native_btn.set_active(self.show_native)
        self.native_btn.set_tooltip_text(_("show_native_tip"))
        self.native_btn.connect("toggled", self._on_native_toggled)
        controls_box.append(self.native_btn)

        self.add_sep_btn = Gtk.Button()
        sep_btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        sep_btn_box.append(Gtk.Image.new_from_icon_name("list-add-symbolic"))
        sep_btn_box.append(Gtk.Label(label=_("add_sep_btn")))
        self.add_sep_btn.set_child(sep_btn_box)
        self.add_sep_btn.set_tooltip_text(_("add_sep_tip"))
        self.add_sep_btn.connect("clicked", self._on_add_separator)
        controls_box.append(self.add_sep_btn)

        self.items_group.set_header_suffix(controls_box)

        self.empty_status = Adw.StatusPage()
        self.empty_status.set_icon_name("open-menu-symbolic")
        self.empty_status.set_title(_("empty_title"))
        self.empty_status.set_description(_("empty_desc"))
        self.empty_status.add_css_class("compact")
        self.empty_status.add_css_class("ncm-empty")
        self.items_group.add(self.empty_status)

        page_box.append(self.items_group)

    def _connect_shortcuts(self):
        ctrl = Gtk.ShortcutController()
        ctrl.set_scope(Gtk.ShortcutScope.LOCAL)
        ctrl.add_shortcut(
            Gtk.Shortcut.new(
                Gtk.ShortcutTrigger.parse_string("Escape"),
                Gtk.CallbackAction.new(lambda *_: (self.close(), True)[1]),
            )
        )
        self.add_controller(ctrl)

    def _on_close(self, *_args):
        self._stop_autoscroll()
        self.closed = True
        self.manager.on_prefs_closed(self)
        return False

    def _install_dnd_autoscroll(self, scroll):
        motion = Gtk.DropControllerMotion.new()
        motion.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        motion.connect("enter", self._on_dnd_scroll_motion)
        motion.connect("motion", self._on_dnd_scroll_motion)
        motion.connect("leave", lambda *_a: self._stop_autoscroll())
        scroll.add_controller(motion)

    def _on_dnd_scroll_motion(self, _ctrl, _x, y):
        h = self.scroll.get_height()
        step = compute_autoscroll_step(y, h)
        self._autoscroll_step = step
        if step != 0.0 and not self._autoscroll_source:
            self._autoscroll_source = GLib.timeout_add(16, self._tick_autoscroll)
        elif step == 0.0:
            self._stop_autoscroll()

    def _tick_autoscroll(self):
        if self.closed or self._autoscroll_step == 0.0:
            self._autoscroll_source = 0
            return False
        vadj = self.scroll.get_vadjustment()
        if vadj is not None:
            lower = vadj.get_lower()
            upper = max(lower, vadj.get_upper() - vadj.get_page_size())
            cur = vadj.get_value()
            nxt = max(lower, min(upper, cur + self._autoscroll_step))
            if nxt != cur:
                vadj.set_value(nxt)
        return True

    def _stop_autoscroll(self):
        self._autoscroll_step = 0.0
        if self._autoscroll_source:
            GLib.source_remove(self._autoscroll_source)
            self._autoscroll_source = 0

    def _on_modifier_changed(self, row, _pspec):
        if self.syncing or self.closed:
            return
        self.manager.config["modifier"] = VALID_MODIFIERS[row.get_selected()]
        self.manager.save()
        self.refresh_list()

    def _on_display_changed(self, row, _pspec):
        if self.syncing or self.closed:
            return
        self.manager.config["advanced_display"] = VALID_DISPLAY_MODES[row.get_selected()]
        self.manager.save()

    def _on_scope_toggled(self, btn, scope_key):
        if btn.get_active() and self.scope_mode != scope_key:
            self.scope_mode = scope_key
            self.refresh_list()

    def _on_native_toggled(self, btn):
        self.show_native = btn.get_active()
        self.refresh_list()

    def _on_add_separator(self, _btn):
        ids = self._visible_ordered_ids()
        new_order, _sep_id = add_separator_to_order(self.manager.config.get("order", []), ids)
        self.manager.config["order"] = new_order
        self.manager.save()
        self.refresh_list()

    def _on_remove_separator(self, _btn, sep_id):
        self.manager.config["order"] = remove_separator_from_order(
            self.manager.config.get("order", []), sep_id
        )
        self.manager.save()
        self.refresh_list()

    def _visible_ordered_ids(self):
        cfg = self.manager.config
        known = cfg.get("known_items", {})
        order = cfg.get("order", [])
        order_rank = {cid: i for i, cid in enumerate(order)}
        fallback = len(order)

        last_list = list(getattr(self.manager, "last_menu_ids", None) or ())
        last_rank = {cid: i for i, cid in enumerate(last_list)}
        known_rank = {cid: i for i, cid in enumerate(known.keys())}
        if self.scope_mode == "last":
            candidate_ids = [cid for cid in last_list if cid in known]
        else:
            candidate_ids = list(known.keys())

        ids = []
        seen = set()
        for cid in candidate_ids:
            if cid in seen:
                continue
            k = known[cid].get("kind", "native")
            if not self.show_native and k != "extension":
                continue
            ids.append(cid)
            seen.add(cid)

        # Includi i separatori utente se c'è almeno una voce nella lista
        if ids:
            for entry in order:
                if is_separator_id(entry) and entry not in seen:
                    ids.append(entry)
                    seen.add(entry)

        ids.sort(
            key=lambda c: (
                order_rank.get(c, fallback),
                last_rank.get(c, len(last_list)),
                known_rank.get(c, len(known)),
            )
        )
        return ids

    def _vis_labels(self):
        mod = self.manager.config.get("modifier", "shift")
        return [
            _("vis_normal"),
            _(f"vis_advanced_{mod}"),
            _("vis_hidden"),
        ]

    def _format_context_badges(self, meta):
        ctxs = meta.get("contexts") or []
        if not ctxs:
            return ""
        return ", ".join(_(f"ctx_{c}") for c in ctxs if c in VALID_CONTEXTS)

    def _attach_row_dnd(self, row, cid):
        """Aggiunge maniglia drag & drop (`list-drag-handle-symbolic`), `Gtk.DragSource`
        e `Gtk.DropTarget` con linea indicatrice sopra/sotto la riga."""
        handle = Gtk.Image.new_from_icon_name("list-drag-handle-symbolic")
        handle.add_css_class("ncm-drag-handle")
        handle.set_margin_end(4)
        handle.set_valign(Gtk.Align.CENTER)
        row.add_prefix(handle)

        drag_src = Gtk.DragSource.new()
        drag_src.set_actions(Gdk.DragAction.MOVE)
        drag_src.connect(
            "prepare",
            lambda _src, _x, _y, c=cid: Gdk.ContentProvider.new_for_value(
                GObject.Value(GObject.TYPE_STRING, c)
            ),
        )

        def _on_drag_begin(src, _drag):
            row.add_css_class("ncm-dragging")
            try:
                paintable = Gtk.WidgetPaintable.new(row)
                src.set_icon(paintable, 24, max(12, row.get_height() // 2))
            except Exception:
                pass

        drag_src.connect("drag-begin", _on_drag_begin)
        drag_src.connect("drag-end", lambda *_a: (row.remove_css_class("ncm-dragging"), self._stop_autoscroll()))
        drag_src.connect("drag-cancel", lambda *_a: (row.remove_css_class("ncm-dragging"), self._stop_autoscroll(), False)[2])
        row.add_controller(drag_src)

        drop_tgt = Gtk.DropTarget.new(GObject.TYPE_STRING, Gdk.DragAction.MOVE)

        def _clear_indicator():
            row.remove_css_class("ncm-drop-before")
            row.remove_css_class("ncm-drop-after")

        def _update_indicator(_tgt, _x, y):
            h = row.get_height() or 1
            if y < h / 2.0:
                row.add_css_class("ncm-drop-before")
                row.remove_css_class("ncm-drop-after")
            else:
                row.add_css_class("ncm-drop-after")
                row.remove_css_class("ncm-drop-before")
            return Gdk.DragAction.MOVE

        def _on_drop(_tgt, value, _x, y):
            _clear_indicator()
            self._stop_autoscroll()
            if not isinstance(value, str) or value == cid:
                return False
            h = row.get_height() or 1
            place_after = y >= (h / 2.0)
            self._on_drop_reorder(value, cid, place_after)
            return True

        drop_tgt.connect("enter", _update_indicator)
        drop_tgt.connect("motion", _update_indicator)
        drop_tgt.connect("leave", lambda *_a: _clear_indicator())
        drop_tgt.connect("drop", _on_drop)
        row.add_controller(drop_tgt)

    def _on_drop_reorder(self, src_cid, target_cid, place_after):
        ids = self._visible_ordered_ids()
        new_order = reorder_item_by_drop(
            self.manager.config.get("order", []), ids, src_cid, target_cid, place_after=place_after
        )
        self.manager.config["order"] = new_order
        self.manager.save()
        # Rimanda il rebuild delle righe al ciclo idle per non distruggere il DropTarget durante il segnale
        GLib.idle_add(self._refresh_list_idle)

    def _refresh_list_idle(self):
        if not self.closed:
            self.refresh_list()
        return False

    def refresh_list(self):
        if self.closed:
            return
        for row in self.item_rows:
            self.items_group.remove(row)
        self.item_rows.clear()

        last_target = getattr(self.manager, "last_menu_label", None)
        if self.scope_mode == "last":
            if last_target:
                self.items_group.set_description(
                    GLib.markup_escape_text(_("last_menu_hint", target=last_target))
                )
            else:
                self.items_group.set_description(self._esc("last_menu_none"))
        else:
            self.items_group.set_description(self._esc("group_items_desc"))

        ids = self._visible_ordered_ids()
        self.empty_status.set_visible(len(ids) == 0)
        self.add_sep_btn.set_sensitive(len(ids) > 0)
        if not ids:
            return

        cfg = self.manager.config
        known = cfg["known_items"]
        vis_labels = self._vis_labels()

        for cid in ids:
            if is_separator_id(cid):
                row = Adw.ActionRow(
                    title=self._esc("sep_label"),
                    subtitle=self._esc("sep_sub"),
                )
                row.add_css_class("ncm-sep-row")
                self._attach_row_dnd(row, cid)
                del_btn = Gtk.Button.new_from_icon_name("window-close-symbolic")
                del_btn.add_css_class("flat")
                del_btn.add_css_class("ncm-row-btn")
                del_btn.set_valign(Gtk.Align.CENTER)
                del_btn.set_tooltip_text(_("remove_sep_tip"))
                del_btn.connect("clicked", self._on_remove_separator, cid)
                row.add_suffix(del_btn)
                self.items_group.add(row)
                self.item_rows.append(row)
                continue

            meta = known[cid]
            label = meta.get("label") or cid
            kind = meta.get("kind", "native")
            kind_lbl = _(
                "kind_ext" if kind == "extension" else ("kind_submenu" if kind == "submenu" else "kind_native")
            )
            short_id = cid.split(":", 1)[1] if ":" in cid else cid
            ctx_txt = self._format_context_badges(meta)
            sub_parts = [kind_lbl]
            if ctx_txt:
                sub_parts.append(ctx_txt)
            sub_parts.append(short_id)

            row = Adw.ActionRow(
                title=GLib.markup_escape_text(label),
                subtitle=GLib.markup_escape_text(" · ".join(sub_parts)),
            )
            self._attach_row_dnd(row, cid)

            if cid != "submenu:Open" and cid != f"submenu:{_('open_submenu')}":
                open_btn = Gtk.ToggleButton(label=_("open_toggle_label"))
                open_btn.add_css_class("ncm-open-btn")
                open_btn.set_valign(Gtk.Align.CENTER)
                open_btn.set_tooltip_text(_("open_toggle_tip"))
                open_btn.set_active(item_in_open(cfg, cid))
                open_btn.connect("toggled", self._on_open_toggled, cid)
                row.add_suffix(open_btn)

            dd = Gtk.DropDown.new_from_strings(vis_labels)
            dd.set_valign(Gtk.Align.CENTER)
            cur_vis = item_visibility(cfg, cid)
            dd.set_selected(VALID_VISIBILITIES.index(cur_vis))
            dd.connect("notify::selected", self._on_vis_changed, cid)

            row.add_suffix(dd)
            self.items_group.add(row)
            self.item_rows.append(row)

    def _on_open_toggled(self, btn, cid):
        if self.closed:
            return
        placement = self.manager.config.setdefault("placement", {})
        if btn.get_active():
            placement[cid] = "open"
        else:
            placement.pop(cid, None)
        self.manager.save()

    def _on_move_clicked(self, _btn, cid, delta):
        ids = self._visible_ordered_ids()
        self.manager.config["order"] = move_item_in_order(
            self.manager.config.get("order", []), ids, cid, delta
        )
        self.manager.save()
        self.refresh_list()

    def _on_vis_changed(self, dd, _pspec, cid):
        if self.closed:
            return
        vis = VALID_VISIBILITIES[dd.get_selected()]
        if vis == "normal":
            self.manager.config["visibility"].pop(cid, None)
        else:
            self.manager.config["visibility"][cid] = vis
        self.manager.save()

    def _confirm_reset(self):
        dlg = Adw.AlertDialog.new(_("reset_confirm_title"), _("reset_confirm_body"))
        dlg.add_response("cancel", _("btn_cancel"))
        dlg.add_response("reset", _("btn_reset"))
        dlg.set_response_appearance("reset", Adw.ResponseAppearance.DESTRUCTIVE)
        dlg.set_default_response("cancel")
        dlg.connect("response", self._on_reset_response)
        dlg.present(self)

    def _on_reset_response(self, _dlg, response):
        if response != "reset":
            return
        known = dict(self.manager.config.get("known_items", {}))
        self.manager.config = default_config()
        self.manager.config["known_items"] = known
        self.manager.save()
        self.syncing = True
        try:
            self.mod_row.set_selected(0)
            self.display_row.set_selected(0)
        finally:
            self.syncing = False
        self.refresh_list()


# --- gestore globale ------------------------------------------------------------------


class ContextMenuManager:
    def __init__(self):
        self.config = load_config()
        self.app = None
        self.windows = {}
        self.prefs_window = None
        self.css_installed = False
        self.hook_id = 0
        self.last_click_mods = Gdk.ModifierType(0)
        self.last_click_ts = 0.0
        self.last_menu_ids = []
        self.last_menu_context = None
        self.last_menu_label = None
        self.save_source = 0
        GLib.idle_add(self.attach_to_app)

    def install_css(self):
        if self.css_installed:
            return
        display = Gdk.Display.get_default()
        if display is None:
            return
        provider = Gtk.CssProvider()
        provider.load_from_string(PREFS_CSS)
        Gtk.StyleContext.add_provider_for_display(
            display,
            provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )
        self.css_installed = True

    def install_popover_hook(self):
        if self.hook_id:
            return
        try:
            # Assicura la registrazione del GType di Gtk.Widget / Gtk.PopoverMenu
            _tmp = Gtk.PopoverMenu.new_from_model(None)
            del _tmp
            self.hook_id = GObject.add_emission_hook(Gtk.Widget, "show", self._on_widget_show)
            log("emission hook Gtk.Widget::show installato:", self.hook_id)
        except Exception as e:
            log("impossibile installare emission hook:", repr(e))

    def attach_to_app(self):
        app = Gio.Application.get_default()
        if app is None:
            return True
        self.app = app
        self.install_css()
        self.install_popover_hook()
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
            self.windows[key] = win

            # Cattura lo stato dei modificatori su clic sinistro e destro (fase CAPTURE):
            # - tasto destro (3) per il menu contestuale su file/cartelle/sfondo
            # - tasto sinistro (1) per il pulsante ellipsis (⋮) della cartella aperta nella pathbar
            click = Gtk.GestureClick.new()
            click.set_button(0)
            click.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
            click.connect("pressed", self._on_click_pressed)
            win.add_controller(click)

            # Azione win.ncm-configure nel menu View Options (▾)
            act = Gio.SimpleAction.new("ncm-configure", None)
            act.connect("activate", lambda *_, w=win: self.open_prefs(w))
            if hasattr(win, "add_action"):
                win.add_action(act)
            inject_view_menu_action(win, "ncm-configure", _("menu_configure"))
            log("agganciato a NautilusWindow", id(win))
        except Exception as e:
            log("errore attach_window:", repr(e))

    def on_window_removed(self, _app, win):
        self.windows.pop(hash(win), None)

    def _on_click_pressed(self, gesture, _n_press, _x, _y):
        try:
            btn = gesture.get_current_button()
            if btn in (1, 3):
                self.last_click_mods = gesture.get_current_event_state()
                self.last_click_ts = time.monotonic()
        except Exception:
            pass

    def is_modifier_active(self):
        mask = MODIFIER_MASKS.get(self.config.get("modifier", "shift"), Gdk.ModifierType.SHIFT_MASK)
        recent = (time.monotonic() - self.last_click_ts) <= CLICK_MOD_WINDOW_SEC
        click_mod = bool(self.last_click_mods & mask) if recent else False
        kbd_mod = False
        try:
            display = Gdk.Display.get_default()
            seat = display.get_default_seat() if display is not None else None
            kbd = seat.get_keyboard() if seat is not None else None
            if kbd is not None:
                kbd_mod = bool(kbd.get_modifier_state() & mask)
        except Exception:
            pass
        return click_mod or kbd_mod

    def _on_widget_show(self, widget):
        try:
            if not isinstance(widget, Gtk.PopoverMenu):
                return True
            if getattr(widget, "_ncm_in_show", False):
                return True
            host, is_pathbar = _find_context_menu_host(widget)
            if host is None:
                return True

            cur_model = widget.get_menu_model()
            if cur_model is None:
                return True

            # I popover riutilizzati (es. pulsante ellipsis nella pathbar) mantengono il modello
            # trasformato alla riapertura: ripartiamo sempre dal modello originale salvato.
            if cur_model is getattr(widget, "_ncm_out_model", None):
                orig_model = getattr(widget, "_ncm_orig_model", None)
                if orig_model is None:
                    return True
            else:
                if is_pathbar and not _menu_looks_like_folder_context_menu(cur_model):
                    return True
                orig_model = cur_model
                widget._ncm_orig_model = orig_model

            widget._ncm_in_show = True
            try:
                mod_held = self.is_modifier_active()
                new_menu, discovered = transform_menu_model(
                    orig_model, self.config, modifier_held=mod_held
                )
                discovered_ids = [cid for cid, _lbl, _kind in discovered]
                ctx_tag, ctx_label = detect_menu_context(
                    host, discovered_ids, is_pathbar=is_pathbar
                )
                self.last_menu_ids = discovered_ids
                self.last_menu_context = ctx_tag
                self.last_menu_label = ctx_label

                if discovered and record_discovered_items(
                    self.config, discovered, context_tag=ctx_tag
                ):
                    self.schedule_save()
                if self.prefs_window is not None and not self.prefs_window.closed:
                    GLib.idle_add(self.prefs_window.refresh_list)

                # Sostituisce il modello del popover solo se esistono regole, ordine o spostamenti configurati
                if (
                    self.config.get("visibility")
                    or self.config.get("order")
                    or self.config.get("placement")
                ):
                    widget._ncm_out_model = new_menu
                    widget.set_menu_model(new_menu)
                else:
                    widget._ncm_out_model = None
                    if cur_model is not orig_model:
                        widget.set_menu_model(orig_model)
            finally:
                widget._ncm_in_show = False
        except Exception as e:
            log("errore _on_widget_show:", repr(e))
        return True

    def save(self):
        if self.save_source:
            GLib.source_remove(self.save_source)
            self.save_source = 0
        save_config(self.config)

    def schedule_save(self):
        if self.save_source:
            return
        self.save_source = GLib.timeout_add(300, self._flush_save)

    def _flush_save(self):
        self.save_source = 0
        save_config(self.config)
        return False

    def open_prefs(self, parent=None):
        if self.prefs_window is not None and not self.prefs_window.closed:
            self.prefs_window.refresh_list()
            self.prefs_window.present()
            return
        self.prefs_window = ContextMenuPrefsWindow(self, parent=parent)
        self.prefs_window.present()

    def on_prefs_closed(self, win):
        if self.prefs_window is win:
            self.prefs_window = None


_manager = None


def manager():
    global _manager
    if _manager is None:
        _manager = ContextMenuManager()
    return _manager


class NautilusContextMenuExtension(GObject.GObject, Nautilus.MenuProvider):
    def __init__(self):
        super().__init__()
        manager()

    def get_background_items(self, _current_folder):
        return []

    def get_file_items(self, _files):
        return []
