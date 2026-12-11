# Nautilus Split View — vista a doppio pannello affiancato/impilato (F3)
# per Nautilus 51 (stile Dolphin).
#
# Funzionalità:
# - toggle rapido per scheda con F3 o da View Options (`▾`) -> «Vista divisa»: ogni
#   scheda ha il proprio stato di vista divisa indipendente (stile Dolphin), con un
#   `Gtk.Stack` nel pannello secondario che preserva posizione, cronologia, scroll,
#   selezione e pannello attivo al cambio scheda;
# - affianca un `NautilusWindowSlot` vivo per ogni scheda divisa accanto ad `AdwTabView`
#   dentro un `Gtk.Paned` ridimensionabile, coesistendo con `nautilus-preview-panel`,
#   `nautilus-terminal`, `nautilus-statusbar` e `nautilus-filter-bar`;
# - cambio pannello attivo con clic (sinistro/destro/centrale), focus tastiera o `F6`;
#   il pannello attivo sincronizza automaticamente `NautilusWindow:active-slot`, quindi
#   toolbar, pathbar, barra di ricerca, sidebar, terminale, anteprima, barra di stato
#   e barra filtro seguono il pannello attivo;
# - isolamento degli shortcut `GTK_SHORTCUT_SCOPE_MANAGED` tra i due pannelli (e tra le
#   schede divise in background) così `Alt+Su`, `F5`, `Ctrl+1/2`, `Ctrl+H`, `Ctrl+F`,
#   zoom ecc. agiscono sempre e solo sul pannello attivo della scheda corrente;
# - drag & drop nativo bidirezionale tra i due pannelli (anche verso il pannello
#   inattivo) e tra sottocartelle;
# - intestazione compatta sopra ciascun pannello con breadcrumb cliccabili, indicatore
#   visivo del pannello attivo, sincronizzazione cartella nell'altro pannello, scambio
#   sinistra↔destra, confronto visivo dei due pannelli, orientamento orizzontale/verticale
#   salvato e pulsante di chiusura;
# - azioni contestuali: «Apri in vista divisa» / «Apri nell'altro pannello»,
#   «Copia nell'altro pannello», «Sposta nell'altro pannello» e «Confronta i pannelli».
#
# ATTENZIONE: accede a widget/proprietà/azioni interni di Nautilus 51.1
# (`NautilusWindow`, `NautilusWindowSlot`, `NautilusFilesView`, `AdwTabView`,
# `AdwTabBar`, `AdwTabOverview`, `active-slot`, `slot.open-location`). Ogni accesso è
# difensivo così eventuali cambi in Nautilus 52+ degradano senza crash.

import json
import os
import shutil
import subprocess
import sys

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

DEBUG = bool(os.environ.get("NSV_DEBUG"))

CONFIG_DIR = os.path.join(
    os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"),
    "nautilus-split-view",
)
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")

COMPARE_CONFIG_PATH = os.path.join(
    os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"),
    "nautilus-compare",
    "config.json",
)

# Strumenti di diff con supporto cartelle (coerenti con nautilus_compare.py)
FOLDER_DIFF_TOOLS = {
    "meld": ("meld", []),
    "kdiff3": ("kdiff3", []),
    "bcompare": ("bcompare", []),
    "kompare": ("kompare", []),
}
FOLDER_DIFF_ORDER = ("meld", "kdiff3", "bcompare", "kompare")

ORIENTATION_HORIZONTAL = "horizontal"
ORIENTATION_VERTICAL = "vertical"
VALID_ORIENTATIONS = (ORIENTATION_HORIZONTAL, ORIENTATION_VERTICAL)

DEFAULT_RATIO = 0.5
MIN_RATIO = 0.2
MAX_RATIO = 0.8
MIN_PANE_SIZE = 180
MAX_BREADCRUMB_SEGMENTS = 5

MIN_SIDEBAR_WIDTH = 150
MAX_SIDEBAR_WIDTH = 380
SIDEBAR_EDGE_HIT_PX = 5
SPLIT_AUTO_MIN_SIDEBAR_WIDTH = 150
SPLIT_AUTO_MAX_SIDEBAR_WIDTH = 185
SPLIT_AUTO_SIDEBAR_FRACTION = 0.14

PANEL_CSS = """
.nsv-pane-header {
    padding: 2px 6px 2px 8px;
    min-height: 30px;
    border-bottom: 1px solid alpha(currentColor, 0.12);
    transition: background-color 140ms ease, border-color 140ms ease;
}
.nsv-pane-header.nsv-active {
    background-color: alpha(@accent_bg_color, 0.11);
    border-bottom: 2px solid @accent_bg_color;
}
.nsv-pane-header.nsv-inactive {
    background-color: alpha(currentColor, 0.02);
    opacity: 0.72;
}
.nsv-pane-header button {
    min-height: 22px;
    min-width: 22px;
    padding: 1px 4px;
}
.nsv-crumb-btn {
    min-height: 22px;
    min-width: 0;
    padding: 1px 5px;
    font-size: 0.86em;
    font-weight: 500;
}
.nsv-crumb-current {
    font-weight: 700;
}
.nsv-crumb-sep {
    opacity: 0.45;
}
.nsv-pane-secondary.nsv-horizontal {
    border-left: 1px solid alpha(currentColor, 0.14);
}
.nsv-pane-secondary.nsv-vertical {
    border-top: 1px solid alpha(currentColor, 0.14);
}
"""

TRANSLATIONS = {
    "en": {
        "menu_toggle": "Split View",
        "open_in_split": "Open in Split View",
        "open_in_split_tip": "Open this folder in a split pane (F3)",
        "open_in_other_pane": "Open in Other Pane",
        "open_in_other_pane_tip": "Open this folder in the opposite split pane",
        "sync_to_other_tip": "Open this folder in the other pane",
        "swap_panes_tip": "Swap panes",
        "stack_vertical_tip": "Switch to vertical split (top / bottom)",
        "split_horizontal_tip": "Switch to horizontal split (left / right)",
        "close_split_tip": "Close split view (F3)",
        "switch_pane_tip": "Switch active pane (F6)",
        "home": "Home",
        "copy_to_other_pane": "Copy to Other Pane",
        "copy_to_other_pane_tip": "Copy selected items to “{folder}”",
        "move_to_other_pane": "Move to Other Pane",
        "move_to_other_pane_tip": "Move selected items to “{folder}”",
        "compare_panes": "Compare Panes",
        "compare_panes_tip": "Compare both panes in a visual diff tool",
        "compare_panes_same_tip": "Open two different local folders to compare panes",
        "err_no_dir_tool": "No folder diff tool found (install Meld or KDiff3).",
        "err_transfer_title": "Split View",
        "err_transfer_failed": "Could not transfer {count} item(s): {detail}",
        "err_transfer_into_self": "Cannot copy or move a folder into itself.",
        "err_transfer_not_writable": "The destination folder is not writable.",
    },
    "it": {
        "menu_toggle": "Vista divisa",
        "open_in_split": "Apri in vista divisa",
        "open_in_split_tip": "Apri questa cartella in un secondo pannello (F3)",
        "open_in_other_pane": "Apri nell’altro pannello",
        "open_in_other_pane_tip": "Apri questa cartella nel pannello opposto",
        "sync_to_other_tip": "Apri questa cartella nell’altro pannello",
        "swap_panes_tip": "Scambia i pannelli",
        "stack_vertical_tip": "Passa a divisione verticale (sopra / sotto)",
        "split_horizontal_tip": "Passa a divisione orizzontale (sinistra / destra)",
        "close_split_tip": "Chiudi vista divisa (F3)",
        "switch_pane_tip": "Passa all’altro pannello (F6)",
        "home": "Home",
        "copy_to_other_pane": "Copia nell’altro pannello",
        "copy_to_other_pane_tip": "Copia gli elementi selezionati in «{folder}»",
        "move_to_other_pane": "Sposta nell’altro pannello",
        "move_to_other_pane_tip": "Sposta gli elementi selezionati in «{folder}»",
        "compare_panes": "Confronta i pannelli",
        "compare_panes_tip": "Confronta le cartelle dei due pannelli con uno strumento di diff",
        "compare_panes_same_tip": "Apri due cartelle locali diverse per confrontare i pannelli",
        "err_no_dir_tool": "Nessuno strumento di confronto cartelle trovato (installa Meld o KDiff3).",
        "err_transfer_title": "Vista divisa",
        "err_transfer_failed": "Impossibile trasferire {count} elemento/i: {detail}",
        "err_transfer_into_self": "Impossibile copiare o spostare una cartella dentro sé stessa.",
        "err_transfer_not_writable": "La cartella di destinazione non è scrivibile.",
    },
    "fr": {
        "menu_toggle": "Vue scindée",
        "open_in_split": "Ouvrir en vue scindée",
        "open_in_split_tip": "Ouvrir ce dossier dans un panneau scindé (F3)",
        "open_in_other_pane": "Ouvrir dans l’autre panneau",
        "open_in_other_pane_tip": "Ouvrir ce dossier dans le panneau opposé",
        "sync_to_other_tip": "Ouvrir ce dossier dans l’autre panneau",
        "swap_panes_tip": "Échanger les panneaux",
        "stack_vertical_tip": "Passer en division verticale (haut / bas)",
        "split_horizontal_tip": "Passer en division horizontale (gauche / droite)",
        "close_split_tip": "Fermer la vue scindée (F3)",
        "switch_pane_tip": "Basculer vers l’autre panneau (F6)",
        "home": "Dossier personnel",
        "copy_to_other_pane": "Copier dans l’autre panneau",
        "copy_to_other_pane_tip": "Copier les éléments sélectionnés dans « {folder} »",
        "move_to_other_pane": "Déplacer dans l’autre panneau",
        "move_to_other_pane_tip": "Déplacer les éléments sélectionnés dans « {folder} »",
        "compare_panes": "Comparer les panneaux",
        "compare_panes_tip": "Comparer les dossiers des deux panneaux avec un outil de diff",
        "compare_panes_same_tip": "Ouvrez deux dossiers locaux différents pour comparer les panneaux",
        "err_no_dir_tool": "Aucun outil de comparaison de dossiers trouvé (installez Meld ou KDiff3).",
        "err_transfer_title": "Vue scindée",
        "err_transfer_failed": "Impossible de transférer {count} élément(s) : {detail}",
        "err_transfer_into_self": "Impossible de copier ou déplacer un dossier dans lui-même.",
        "err_transfer_not_writable": "Le dossier de destination n’est pas accessible en écriture.",
    },
    "de": {
        "menu_toggle": "Geteilte Ansicht",
        "open_in_split": "In geteilter Ansicht öffnen",
        "open_in_split_tip": "Diesen Ordner in einer zweiten Ansicht öffnen (F3)",
        "open_in_other_pane": "Im anderen Bereich öffnen",
        "open_in_other_pane_tip": "Diesen Ordner im gegenüberliegenden Bereich öffnen",
        "sync_to_other_tip": "Diesen Ordner im anderen Bereich öffnen",
        "swap_panes_tip": "Bereiche tauschen",
        "stack_vertical_tip": "Zu vertikaler Teilung wechseln (oben / unten)",
        "split_horizontal_tip": "Zu horizontaler Teilung wechseln (links / rechts)",
        "close_split_tip": "Geteilte Ansicht schließen (F3)",
        "switch_pane_tip": "Aktiven Bereich wechseln (F6)",
        "home": "Persönlicher Ordner",
        "copy_to_other_pane": "In anderen Bereich kopieren",
        "copy_to_other_pane_tip": "Ausgewählte Objekte nach „{folder}“ kopieren",
        "move_to_other_pane": "In anderen Bereich verschieben",
        "move_to_other_pane_tip": "Ausgewählte Objekte nach „{folder}“ verschieben",
        "compare_panes": "Bereiche vergleichen",
        "compare_panes_tip": "Ordner beider Bereiche mit einem Vergleichswerkzeug vergleichen",
        "compare_panes_same_tip": "Zwei verschiedene lokale Ordner öffnen, um Bereiche zu vergleichen",
        "err_no_dir_tool": "Kein Ordnervergleichswerkzeug gefunden (Meld oder KDiff3 installieren).",
        "err_transfer_title": "Geteilte Ansicht",
        "err_transfer_failed": "{count} Objekt(e) konnten nicht übertragen werden: {detail}",
        "err_transfer_into_self": "Ein Ordner kann nicht in sich selbst kopiert oder verschoben werden.",
        "err_transfer_not_writable": "Der Zielordner ist nicht beschreibbar.",
    },
    "es": {
        "menu_toggle": "Vista dividida",
        "open_in_split": "Abrir en vista dividida",
        "open_in_split_tip": "Abrir esta carpeta en un panel dividido (F3)",
        "open_in_other_pane": "Abrir en el otro panel",
        "open_in_other_pane_tip": "Abrir esta carpeta en el panel opuesto",
        "sync_to_other_tip": "Abrir esta carpeta en el otro panel",
        "swap_panes_tip": "Intercambiar paneles",
        "stack_vertical_tip": "Cambiar a división vertical (arriba / abajo)",
        "split_horizontal_tip": "Cambiar a división horizontal (izquierda / derecha)",
        "close_split_tip": "Cerrar vista dividida (F3)",
        "switch_pane_tip": "Cambiar al otro panel (F6)",
        "home": "Carpeta personal",
        "copy_to_other_pane": "Copiar al otro panel",
        "copy_to_other_pane_tip": "Copiar los elementos seleccionados a «{folder}»",
        "move_to_other_pane": "Mover al otro panel",
        "move_to_other_pane_tip": "Mover los elementos seleccionados a «{folder}»",
        "compare_panes": "Comparar paneles",
        "compare_panes_tip": "Comparar las carpetas de ambos paneles con una herramienta de diff",
        "compare_panes_same_tip": "Abre dos carpetas locales distintas para comparar los paneles",
        "err_no_dir_tool": "No se encontró herramienta para comparar carpetas (instala Meld o KDiff3).",
        "err_transfer_title": "Vista dividida",
        "err_transfer_failed": "No se pudieron transferir {count} elemento(s): {detail}",
        "err_transfer_into_self": "No se puede copiar o mover una carpeta dentro de sí misma.",
        "err_transfer_not_writable": "La carpeta de destino no tiene permisos de escritura.",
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
        print("[nautilus-split-view]", *args, file=sys.stderr, flush=True)


# --- logica pura (testabile senza Nautilus) -------------------------------------------


def clamp_ratio(value):
    """Limita il rapporto di divisione a [MIN_RATIO, MAX_RATIO]."""
    try:
        r = float(value)
    except (TypeError, ValueError):
        return DEFAULT_RATIO
    if r != r:  # NaN
        return DEFAULT_RATIO
    return max(MIN_RATIO, min(MAX_RATIO, r))


def compute_paned_position(total_size, ratio, min_pane=MIN_PANE_SIZE):
    """Calcola la posizione in pixel del divisore rispettando le dimensioni minime."""
    if total_size <= 0:
        return 0
    eff_min = min(int(min_pane), max(1, total_size // 3))
    desired = int(round(total_size * clamp_ratio(ratio)))
    return max(eff_min, min(total_size - eff_min, desired))


def clamp_sidebar_width(width, total_width=0):
    """Limita la larghezza della sidebar in pixel a un intervallo sicuro."""
    try:
        w = int(round(float(width)))
    except (TypeError, ValueError):
        return None
    max_w = MAX_SIDEBAR_WIDTH
    if total_width and total_width > 0:
        max_w = max(MIN_SIDEBAR_WIDTH, min(MAX_SIDEBAR_WIDTH, int(total_width * 0.40)))
    return max(MIN_SIDEBAR_WIDTH, min(max_w, w))


def resolve_sidebar_layout(is_horizontal_split, sidebar_width, split_sidebar_width, total_width=0):
    """Restituisce la politica di larghezza della sidebar:
    - `("fixed", px)` per larghezza personalizzata scelta dall'utente;
    - `("split_auto", (min_w, max_w, fraction))` in vista divisa orizzontale automatica;
    - `("default", None)` per il comportamento nativo di Nautilus."""
    if is_horizontal_split:
        if split_sidebar_width is not None:
            w = clamp_sidebar_width(split_sidebar_width, total_width)
            if w is not None:
                return ("fixed", w)
        if sidebar_width is not None:
            w = clamp_sidebar_width(sidebar_width, total_width)
            if w is not None and w <= SPLIT_AUTO_MAX_SIDEBAR_WIDTH:
                return ("fixed", w)
        return (
            "split_auto",
            (SPLIT_AUTO_MIN_SIDEBAR_WIDTH, SPLIT_AUTO_MAX_SIDEBAR_WIDTH, SPLIT_AUTO_SIDEBAR_FRACTION),
        )
    if sidebar_width is not None:
        w = clamp_sidebar_width(sidebar_width, total_width)
        if w is not None:
            return ("fixed", w)
    return ("default", None)


def load_config(path=CONFIG_PATH):
    cfg = {
        "orientation": ORIENTATION_HORIZONTAL,
        "ratio": DEFAULT_RATIO,
        "sidebar_width": None,
        "split_sidebar_width": None,
    }
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            if data.get("orientation") in VALID_ORIENTATIONS:
                cfg["orientation"] = data["orientation"]
            if "ratio" in data:
                cfg["ratio"] = clamp_ratio(data["ratio"])
            if data.get("sidebar_width") is not None:
                cfg["sidebar_width"] = clamp_sidebar_width(data["sidebar_width"])
            if data.get("split_sidebar_width") is not None:
                cfg["split_sidebar_width"] = clamp_sidebar_width(data["split_sidebar_width"])
    except (OSError, ValueError, TypeError):
        pass
    return cfg


def save_config(cfg, path=CONFIG_PATH):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.tmp"
        sw = cfg.get("sidebar_width")
        ssw = cfg.get("split_sidebar_width")
        payload = {
            "orientation": (
                cfg.get("orientation")
                if cfg.get("orientation") in VALID_ORIENTATIONS
                else ORIENTATION_HORIZONTAL
            ),
            "ratio": round(clamp_ratio(cfg.get("ratio", DEFAULT_RATIO)), 4),
            "sidebar_width": clamp_sidebar_width(sw) if sw is not None else None,
            "split_sidebar_width": clamp_sidebar_width(ssw) if ssw is not None else None,
        }
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)
        os.replace(tmp, path)
    except OSError as e:
        log("errore salvataggio config:", e)


def resolve_open_uri(slot_uri, home_dir=None):
    """Determina la URI iniziale del pannello secondario a partire da quella attiva.
    Evita URI virtuali di ricerca (`x-nautilus-search://`) ricadendo sulla Home."""
    if slot_uri and isinstance(slot_uri, str):
        if not slot_uri.startswith("x-nautilus-search://"):
            return slot_uri
    home = home_dir if home_dir is not None else os.path.expanduser("~")
    if not home:
        home = "/"
    return Gio.File.new_for_path(home).get_uri()


def build_breadcrumbs(path, home=None, max_segments=MAX_BREADCRUMB_SEGMENTS, lang=None):
    """Trasforma un percorso locale in una lista di segmenti cliccabili:
    `[(label, full_path, is_home), ...]`.
    Se il percorso è più profondo di `max_segments`, mantiene la radice (Home o `/`),
    inserisce un segnaposto `("…", None, False)` e mostra gli ultimi segmenti."""
    if not path:
        return []
    norm = os.path.normpath(path)
    if home is None:
        home = os.path.expanduser("~")
    norm_home = os.path.normpath(home) if home else ""

    segments = []
    if norm_home and norm_home != "/" and (
        norm == norm_home or norm.startswith(norm_home + os.sep)
    ):
        segments.append((_("home", lang=lang), norm_home, True))
        rel = norm[len(norm_home):].lstrip(os.sep)
        cur = norm_home
        if rel:
            for part in rel.split(os.sep):
                if not part:
                    continue
                cur = os.path.join(cur, part)
                segments.append((part, cur, False))
    else:
        segments.append(("/", "/", False))
        rel = norm.lstrip(os.sep)
        cur = "/"
        if rel:
            for part in rel.split(os.sep):
                if not part:
                    continue
                cur = os.path.join(cur, part)
                segments.append((part, cur, False))

    limit = max(2, int(max_segments))
    if len(segments) > limit:
        tail_count = limit - 1
        segments = [segments[0], ("…", None, False)] + segments[-tail_count:]
    return segments


def notify_error(title, message):
    try:
        subprocess.Popen(["notify-send", "-u", "critical", title, message])
    except OSError:
        log("notify-send non disponibile:", title, message)


def load_compare_preferred_tool(path=COMPARE_CONFIG_PATH):
    """Legge lo strumento di diff preferito da `~/.config/nautilus-compare/config.json`."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            tool = raw.get("tool")
            if isinstance(tool, str) and tool in FOLDER_DIFF_TOOLS:
                return tool
    except (OSError, ValueError):
        pass
    return "auto"


def can_compare_panes(left_path, right_path):
    """Restituisce True se entrambi i pannelli puntano a due cartelle locali distinte."""
    if not left_path or not right_path:
        return False
    if not isinstance(left_path, str) or not isinstance(right_path, str):
        return False
    if not os.path.isdir(left_path) or not os.path.isdir(right_path):
        return False
    return os.path.realpath(left_path) != os.path.realpath(right_path)


def resolve_folder_diff_command(
    left_path, right_path, preferred="auto", which_fn=None
):
    """Restituisce `[exe, ...flags, left_path, right_path]` per confrontare due
    cartelle con uno strumento visuale supportato, oppure `None`."""
    if not left_path or not right_path:
        return None
    if which_fn is None:
        which_fn = shutil.which
    order = list(FOLDER_DIFF_ORDER)
    if preferred in FOLDER_DIFF_TOOLS:
        order.remove(preferred)
        order.insert(0, preferred)
    for key in order:
        exe, flags = FOLDER_DIFF_TOOLS[key]
        resolved = which_fn(exe)
        if resolved:
            return [resolved, *flags, left_path, right_path]
    return None


def unique_dest_path(dst_dir, name, is_dir=False):
    """Restituisce un percorso di destinazione non esistente in `dst_dir`
    evitando sovrascritture silenziose (es. `file (1).txt`, `cartella (1)`)."""
    candidate = os.path.join(dst_dir, name)
    if not os.path.lexists(candidate):
        return candidate
    if is_dir or (name.startswith(".") and "." not in name[1:]):
        stem, ext = name, ""
    else:
        stem, ext = os.path.splitext(name)
    counter = 1
    while True:
        candidate = os.path.join(dst_dir, f"{stem} ({counter}){ext}")
        if not os.path.lexists(candidate):
            return candidate
        counter += 1


def validate_pane_transfer(src_paths, dst_dir):
    """Valida un trasferimento (copia/spostamento) di `src_paths` verso `dst_dir`.
    Restituisce `(True, None)` oppure `(False, reason_code)`."""
    if not src_paths:
        return (False, "empty")
    if not dst_dir or not isinstance(dst_dir, str) or not os.path.isdir(dst_dir):
        return (False, "invalid_dest")
    if not os.access(dst_dir, os.W_OK | os.X_OK):
        return (False, "not_writable")

    norm_dst = os.path.normpath(os.path.abspath(dst_dir))
    real_dst = os.path.realpath(norm_dst)

    for src in src_paths:
        if not src or not isinstance(src, str) or not os.path.lexists(src):
            return (False, "missing_source")
        norm_src = os.path.normpath(os.path.abspath(src))
        parent_norm = os.path.dirname(norm_src)
        parent_real = os.path.realpath(parent_norm)
        if parent_norm == norm_dst or parent_real == real_dst:
            return (False, "same_dir")
        if os.path.isdir(norm_src) and not os.path.islink(norm_src):
            real_src = os.path.realpath(norm_src)
            if (
                norm_dst == norm_src
                or norm_dst.startswith(norm_src + os.sep)
                or real_dst == real_src
                or real_dst.startswith(real_src + os.sep)
                or norm_src == os.sep
                or real_src == os.sep
            ):
                return (False, "into_self")
    return (True, None)


def _gio_copy_recursive(src_gf, dst_gf, cancellable=None):
    """Copia ricorsivamente una directory tramite `Gio.File` senza sovrascrivere."""
    dst_gf.make_directory(cancellable)
    enum = src_gf.enumerate_children(
        "standard::name,standard::type",
        Gio.FileQueryInfoFlags.NOFOLLOW_SYMLINKS,
        cancellable,
    )
    try:
        while True:
            info = enum.next_file(cancellable)
            if info is None:
                break
            child_name = info.get_name()
            child_src = src_gf.get_child(child_name)
            child_dst = dst_gf.get_child(child_name)
            if info.get_file_type() == Gio.FileType.DIRECTORY:
                _gio_copy_recursive(child_src, child_dst, cancellable=cancellable)
            else:
                child_src.copy(
                    child_dst,
                    Gio.FileCopyFlags.NOFOLLOW_SYMLINKS,
                    cancellable,
                    None,
                )
    finally:
        try:
            enum.close(cancellable)
        except Exception:
            pass
    src_path = src_gf.get_path()
    dst_path = dst_gf.get_path()
    if src_path and dst_path:
        try:
            shutil.copystat(src_path, dst_path, follow_symlinks=False)
        except OSError:
            pass


def _gio_delete_recursive(gfile, cancellable=None):
    """Elimina ricorsivamente file, symlink o directory tramite `Gio.File`."""
    info = gfile.query_info(
        "standard::type",
        Gio.FileQueryInfoFlags.NOFOLLOW_SYMLINKS,
        cancellable,
    )
    if info.get_file_type() == Gio.FileType.DIRECTORY:
        enum = gfile.enumerate_children(
            "standard::name,standard::type",
            Gio.FileQueryInfoFlags.NOFOLLOW_SYMLINKS,
            cancellable,
        )
        try:
            while True:
                child_info = enum.next_file(cancellable)
                if child_info is None:
                    break
                child = gfile.get_child(child_info.get_name())
                if child_info.get_file_type() == Gio.FileType.DIRECTORY:
                    _gio_delete_recursive(child, cancellable=cancellable)
                else:
                    child.delete(cancellable)
        finally:
            try:
                enum.close(cancellable)
            except Exception:
                pass
    gfile.delete(cancellable)


def transfer_items(src_paths, dst_dir, move=False, cancellable=None):
    """Copia o sposta `src_paths` in `dst_dir` usando `Gio.File` senza mai
    sovrascrivere elementi esistenti. Restituisce `(transferred, errors)`."""
    ok, reason = validate_pane_transfer(src_paths, dst_dir)
    if not ok:
        return ([], [(None, reason)])

    transferred = []
    errors = []
    for src in src_paths:
        norm_src = os.path.normpath(os.path.abspath(src))
        name = os.path.basename(norm_src)
        is_dir = os.path.isdir(norm_src) and not os.path.islink(norm_src)
        dst = unique_dest_path(dst_dir, name, is_dir=is_dir)
        src_gf = Gio.File.new_for_path(norm_src)
        dst_gf = Gio.File.new_for_path(dst)
        try:
            if move:
                try:
                    src_gf.move(
                        dst_gf,
                        Gio.FileCopyFlags.NOFOLLOW_SYMLINKS,
                        cancellable,
                        None,
                    )
                except GLib.Error as e:
                    if is_dir and e.matches(
                        Gio.io_error_quark(), Gio.IOErrorEnum.WOULD_RECURSE
                    ):
                        _gio_copy_recursive(src_gf, dst_gf, cancellable=cancellable)
                        _gio_delete_recursive(src_gf, cancellable=cancellable)
                    else:
                        raise
            else:
                if is_dir:
                    _gio_copy_recursive(src_gf, dst_gf, cancellable=cancellable)
                else:
                    src_gf.copy(
                        dst_gf,
                        Gio.FileCopyFlags.NOFOLLOW_SYMLINKS,
                        cancellable,
                        None,
                    )
            transferred.append((norm_src, dst))
        except Exception as e:
            errors.append((norm_src, str(e)))
    return (transferred, errors)


def extract_local_paths(files):
    """Restituisce i percorsi locali di `files` se tutti sono locali (`file://`),
    altrimenti `[]`."""
    if not files:
        return []
    out = []
    for f in files:
        try:
            if f.get_uri_scheme() != "file":
                return []
            gfile = f.get_location()
            path = gfile.get_path() if gfile is not None else None
        except Exception:
            return []
        if not path:
            return []
        out.append(path)
    return out


# --- accesso ai widget interni di Nautilus --------------------------------------------


def type_name(obj):
    return obj.__gtype__.name


def walk(widget):
    yield widget
    child = widget.get_first_child()
    while child is not None:
        yield from walk(child)
        child = child.get_next_sibling()


def find_split_anchors(window):
    """Trova `(tab_overview, overlay_split_view, tab_bar, tab_view)` in `NautilusWindow`
    senza scendere dentro le viste file."""
    tab_overview = None
    overlay_split_view = None
    tab_bar = None
    tab_view = None
    stack = [window]
    while stack:
        w = stack.pop()
        if isinstance(w, Adw.TabOverview) and tab_overview is None:
            tab_overview = w
        elif isinstance(w, Adw.OverlaySplitView) and overlay_split_view is None:
            overlay_split_view = w
        elif isinstance(w, Adw.TabBar) and tab_bar is None:
            tab_bar = w
        elif isinstance(w, Adw.TabView) and tab_view is None:
            tab_view = w
            continue  # non scendere dentro le viste file
        child = w.get_first_child()
        while child is not None:
            stack.append(child)
            child = child.get_next_sibling()

    if tab_view is None or tab_view.get_parent() is None:
        return None
    return (tab_overview, overlay_split_view, tab_bar, tab_view)


def replace_child_in_parent(old_widget, new_widget):
    """Sostituisce `old_widget` con `new_widget` nel suo genitore diretto
    (supporta `Adw.ToolbarView`, `Adw.TabOverview` e `Gtk.Paned`)."""
    parent = old_widget.get_parent()
    if parent is None:
        return False
    if isinstance(parent, Adw.ToolbarView) and parent.get_content() is old_widget:
        parent.set_content(None)
        parent.set_content(new_widget)
        return True
    if isinstance(parent, Adw.TabOverview) and parent.get_child() is old_widget:
        parent.set_child(None)
        parent.set_child(new_widget)
        return True
    if isinstance(parent, Gtk.Paned):
        if parent.get_start_child() is old_widget:
            parent.set_start_child(None)
            parent.set_start_child(new_widget)
            return True
        if parent.get_end_child() is old_widget:
            parent.set_end_child(None)
            parent.set_end_child(new_widget)
            return True
    return False


def inject_view_menu_toggle(window, action_name, label, accel=None):
    """Aggiunge una voce checkable nella sezione condivisa del menu View Options
    (`NautilusViewControls`)."""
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
    if win is None:
        return None
    try:
        return win.get_property("active-slot")
    except TypeError:
        return None


def selected_tab_slot(tab_view):
    if tab_view is None:
        return None
    try:
        page = tab_view.get_selected_page()
        return page.get_child() if page is not None else None
    except Exception:
        return None


def slot_location(slot):
    if slot is None:
        return None
    try:
        return slot.get_property("location")
    except TypeError:
        return None


def slot_title(slot):
    if slot is None:
        return ""
    try:
        return slot.get_property("title") or ""
    except TypeError:
        return ""


def create_nautilus_slot():
    """Istanzia un `NautilusWindowSlot` nativo in modalità browse."""
    gtype = GObject.type_from_name("NautilusWindowSlot")
    if gtype == GObject.TYPE_INVALID:
        return None
    slot = GObject.new(gtype)
    slot.set_hexpand(True)
    slot.set_vexpand(True)
    return slot


def open_uri_in_slot(slot, uri):
    if slot is None or not uri:
        return False
    try:
        return bool(slot.activate_action("slot.open-location", GLib.Variant("s", uri)))
    except Exception as e:
        log("errore open-location:", repr(e))
        return False


def collect_managed_shortcut_controllers(slot):
    """Restituisce i `Gtk.ShortcutController` su `slot` e sul suo `NautilusFilesView`
    che usano scope MANAGED."""
    out = []
    if slot is None:
        return out
    for w in walk(slot):
        tname = type_name(w)
        if tname not in ("NautilusWindowSlot", "NautilusFilesView"):
            continue
        try:
            ctrls = w.observe_controllers()
        except Exception:
            continue
        for i in range(ctrls.get_n_items()):
            ctrl = ctrls.get_item(i)
            if isinstance(ctrl, Gtk.ShortcutController):
                out.append(ctrl)
    return out


# --- intestazione compatta di ciascun pannello ----------------------------------------


class PaneHeader:
    """Barra compatta con breadcrumb cliccabili e pulsanti rapidi sopra un pannello."""

    def __init__(
        self,
        side,
        on_activate,
        on_navigate,
        on_sync,
        on_swap,
        on_orientation,
        on_close,
        on_compare=None,
    ):
        self.side = side  # "left" | "right"
        self.on_activate = on_activate
        self.on_navigate = on_navigate
        self.destroyed = False

        self.box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.box.add_css_class("nsv-pane-header")
        self.box.add_css_class("nsv-inactive")

        # Breadcrumb scrollabile orizzontalmente (non allarga mai il pannello)
        self.scroll = Gtk.ScrolledWindow()
        self.scroll.set_policy(Gtk.PolicyType.EXTERNAL, Gtk.PolicyType.NEVER)
        self.scroll.set_hexpand(True)
        self.scroll.set_vexpand(False)

        self.crumbs_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=1)
        self.crumbs_box.set_valign(Gtk.Align.CENTER)
        self.scroll.set_child(self.crumbs_box)
        self.box.append(self.scroll)

        # Pulsanti di azione compatti
        self.sync_btn = Gtk.Button()
        self.sync_btn.add_css_class("flat")
        self.sync_btn.set_focusable(False)
        self.sync_btn.set_tooltip_text(_("sync_to_other_tip"))
        self.sync_btn.connect("clicked", lambda *_: on_sync(self.side))
        self.box.append(self.sync_btn)

        self.swap_btn = None
        self.compare_btn = None
        self.orient_btn = None
        self.close_btn = None

        if side == "left":
            self.swap_btn = Gtk.Button()
            self.swap_btn.add_css_class("flat")
            self.swap_btn.set_focusable(False)
            self.swap_btn.set_tooltip_text(_("swap_panes_tip"))
            self.swap_btn.connect("clicked", lambda *_: on_swap())
            self.box.append(self.swap_btn)

            self.compare_btn = Gtk.Button.new_from_icon_name("edit-find-replace-symbolic")
            self.compare_btn.add_css_class("flat")
            self.compare_btn.set_focusable(False)
            self.compare_btn.set_tooltip_text(_("compare_panes_tip"))
            self.compare_btn.set_sensitive(False)
            if on_compare is not None:
                self.compare_btn.connect("clicked", lambda *_: on_compare())
            self.box.append(self.compare_btn)
        else:
            self.orient_btn = Gtk.Button()
            self.orient_btn.add_css_class("flat")
            self.orient_btn.set_focusable(False)
            self.orient_btn.connect("clicked", lambda *_: on_orientation())
            self.box.append(self.orient_btn)

            self.close_btn = Gtk.Button.new_from_icon_name("window-close-symbolic")
            self.close_btn.add_css_class("flat")
            self.close_btn.set_focusable(False)
            self.close_btn.set_tooltip_text(_("close_split_tip"))
            self.close_btn.connect("clicked", lambda *_: on_close())
            self.box.append(self.close_btn)

        self.set_orientation_ui(ORIENTATION_HORIZONTAL)

    def set_compare_state(self, enabled, tooltip=None):
        if self.destroyed or self.compare_btn is None:
            return
        self.compare_btn.set_sensitive(bool(enabled))
        self.compare_btn.set_tooltip_text(tooltip or _("compare_panes_tip"))

    def set_active(self, active):
        if self.destroyed:
            return
        if active:
            self.box.remove_css_class("nsv-inactive")
            self.box.add_css_class("nsv-active")
        else:
            self.box.remove_css_class("nsv-active")
            self.box.add_css_class("nsv-inactive")

    def set_orientation_ui(self, orientation):
        if self.destroyed:
            return
        is_horiz = orientation == ORIENTATION_HORIZONTAL
        if self.side == "left":
            self.sync_btn.set_icon_name("go-next-symbolic" if is_horiz else "go-down-symbolic")
            if self.swap_btn is not None:
                self.swap_btn.set_icon_name(
                    "object-flip-horizontal-symbolic" if is_horiz else "object-flip-vertical-symbolic"
                )
        else:
            self.sync_btn.set_icon_name("go-previous-symbolic" if is_horiz else "go-up-symbolic")
            if self.orient_btn is not None:
                if is_horiz:
                    self.orient_btn.set_icon_name("view-continuous-symbolic")
                    self.orient_btn.set_tooltip_text(_("stack_vertical_tip"))
                else:
                    self.orient_btn.set_icon_name("view-dual-symbolic")
                    self.orient_btn.set_tooltip_text(_("split_horizontal_tip"))

    def update_from_slot(self, slot):
        if self.destroyed:
            return
        # Pulisci breadcrumb esistenti
        child = self.crumbs_box.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self.crumbs_box.remove(child)
            child = nxt

        gfile = slot_location(slot)
        local_path = None
        if gfile is not None:
            try:
                local_path = gfile.get_path()
            except Exception:
                local_path = None

        if local_path:
            crumbs = build_breadcrumbs(local_path)
            for idx, (label, full_path, is_home) in enumerate(crumbs):
                if idx > 0:
                    sep = Gtk.Image.new_from_icon_name("pan-end-symbolic")
                    sep.set_pixel_size(12)
                    sep.add_css_class("nsv-crumb-sep")
                    self.crumbs_box.append(sep)
                if full_path is None:
                    dots = Gtk.Label(label="…")
                    dots.add_css_class("dim-label")
                    dots.set_margin_start(2)
                    dots.set_margin_end(2)
                    self.crumbs_box.append(dots)
                    continue
                btn = Gtk.Button()
                btn.add_css_class("flat")
                btn.add_css_class("nsv-crumb-btn")
                btn.set_focusable(False)
                btn.set_tooltip_text(full_path)
                is_last = idx == len(crumbs) - 1
                if is_last:
                    btn.add_css_class("nsv-crumb-current")
                if is_home and not is_last:
                    icon = Gtk.Image.new_from_icon_name("go-home-symbolic")
                    icon.set_pixel_size(14)
                    btn.set_child(icon)
                elif is_home:
                    inner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
                    icon = Gtk.Image.new_from_icon_name("go-home-symbolic")
                    icon.set_pixel_size(14)
                    inner.append(icon)
                    lbl = Gtk.Label(label=label)
                    inner.append(lbl)
                    btn.set_child(inner)
                else:
                    lbl = Gtk.Label(label=label)
                    lbl.set_ellipsize(Pango.EllipsizeMode.END)
                    lbl.set_max_width_chars(24)
                    btn.set_child(lbl)
                target_uri = Gio.File.new_for_path(full_path).get_uri()
                btn.connect("clicked", self._on_crumb_clicked, target_uri)
                self.crumbs_box.append(btn)
        else:
            title = slot_title(slot)
            if not title and gfile is not None:
                try:
                    title = gfile.get_parse_name() or gfile.get_uri()
                except Exception:
                    title = ""
            btn = Gtk.Button()
            btn.add_css_class("flat")
            btn.add_css_class("nsv-crumb-btn")
            btn.add_css_class("nsv-crumb-current")
            btn.set_focusable(False)
            lbl = Gtk.Label(label=title or "—")
            lbl.set_ellipsize(Pango.EllipsizeMode.END)
            btn.set_child(lbl)
            btn.connect("clicked", lambda *_: self.on_activate(self.side, True))
            self.crumbs_box.append(btn)

        GLib.idle_add(self._scroll_to_end)

    def _on_crumb_clicked(self, _btn, uri):
        self.on_navigate(self.side, uri)

    def _scroll_to_end(self):
        if self.destroyed:
            return False
        adj = self.scroll.get_hadjustment()
        if adj is not None:
            adj.set_value(adj.get_upper())
        return False


# --- ridimensionamento interattivo e responsive della sidebar -------------------------


class SidebarResizeController:
    """Aggiunge un handle di resize (trascinamento + doppio clic per reset) sul bordo
    della sidebar di `Adw.OverlaySplitView` e gestisce la compattazione automatica
    quando la vista divisa orizzontale è aperta, senza alcun reparenting."""

    def __init__(self, split_view_ctrl, overlay_split_view):
        self.owner = split_view_ctrl
        self.sv = overlay_split_view
        self.destroyed = False

        # Salva i default nativi di Nautilus per il ripristino esatto
        self.orig_min = float(self.sv.get_min_sidebar_width())
        self.orig_max = float(self.sv.get_max_sidebar_width())
        self.orig_frac = float(self.sv.get_sidebar_width_fraction())
        self.orig_unit = self.sv.get_sidebar_width_unit()

        self.dragging = False
        self.drag_moved = False
        self.drag_start_width = 0
        self.drag_last_width = None
        self.cursor_active = False

        self.motion_ctrl = Gtk.EventControllerMotion()
        self.motion_ctrl.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        self.motion_ctrl.connect("motion", self._on_motion)
        self.motion_ctrl.connect("leave", self._on_leave)
        self.sv.add_controller(self.motion_ctrl)

        self.drag_ctrl = Gtk.GestureDrag()
        self.drag_ctrl.set_button(1)
        self.drag_ctrl.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        self.drag_ctrl.connect("drag-begin", self._on_drag_begin)
        self.drag_ctrl.connect("drag-update", self._on_drag_update)
        self.drag_ctrl.connect("drag-end", self._on_drag_end)
        self.sv.add_controller(self.drag_ctrl)

        self.click_ctrl = Gtk.GestureClick()
        self.click_ctrl.set_button(1)
        self.click_ctrl.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        self.click_ctrl.connect("pressed", self._on_click_pressed)
        self.sv.add_controller(self.click_ctrl)

        self.collapsed_handler = self.sv.connect("notify::collapsed", self._on_collapsed_changed)

    def _is_horizontal_split(self):
        return bool(self.owner.is_open and self.owner.orientation == ORIENTATION_HORIZONTAL)

    def _is_sidebar_on_right(self):
        pos = self.sv.get_sidebar_position()
        is_rtl = self.sv.get_direction() == Gtk.TextDirection.RTL
        return (pos == Gtk.PackType.END) != is_rtl

    def _sidebar_edge_x(self):
        if not self.sv.get_show_sidebar() or self.sv.get_collapsed():
            return None
        sb = self.sv.get_sidebar()
        if sb is None:
            return None
        sb_w = sb.get_width()
        if sb_w <= 0:
            return None
        if self._is_sidebar_on_right():
            total = self.sv.get_width()
            return (total - sb_w) if total > 0 else None
        return sb_w

    def _is_on_edge(self, x):
        edge = self._sidebar_edge_x()
        if edge is None:
            return False
        return abs(x - edge) <= SIDEBAR_EDGE_HIT_PX

    def _set_resize_cursor(self, enabled):
        if self.cursor_active == enabled:
            return
        self.cursor_active = enabled
        try:
            if enabled:
                self.sv.set_cursor_from_name("col-resize")
            else:
                self.sv.set_cursor(None)
        except Exception:
            pass

    def _apply_bounds(self, min_w, max_w, frac, unit):
        """Aggiorna min/max/fraction/unit rispettando sempre l'invariante min <= max."""
        if self.sv.get_collapsed():
            return
        self.sv.set_sidebar_width_unit(unit)
        cur_max = float(self.sv.get_max_sidebar_width())
        if float(min_w) > cur_max:
            self.sv.set_max_sidebar_width(float(max_w))
            self.sv.set_min_sidebar_width(float(min_w))
        else:
            self.sv.set_min_sidebar_width(float(min_w))
            self.sv.set_max_sidebar_width(float(max_w))
        self.sv.set_sidebar_width_fraction(float(frac))

    def apply_width(self):
        if self.destroyed or self.sv.get_collapsed():
            return
        cfg = self.owner.manager.config
        total_w = self.sv.get_width()
        kind, val = resolve_sidebar_layout(
            self._is_horizontal_split(),
            cfg.get("sidebar_width"),
            cfg.get("split_sidebar_width"),
            total_width=total_w,
        )
        if kind == "fixed":
            frac = min(0.40, max(0.10, val / float(total_w))) if total_w > 0 else 0.20
            self._apply_bounds(val, val, frac, Adw.LengthUnit.PX)
        elif kind == "split_auto":
            min_w, max_w, frac = val
            self._apply_bounds(min_w, max_w, frac, Adw.LengthUnit.PX)
        else:
            self._apply_bounds(self.orig_min, self.orig_max, self.orig_frac, self.orig_unit)

    def _on_collapsed_changed(self, _sv, _pspec):
        if self.destroyed:
            return
        if self.sv.get_collapsed():
            self.dragging = False
            self._set_resize_cursor(False)
        else:
            self.apply_width()

    def _on_motion(self, _ctrl, x, _y):
        if self.destroyed:
            return
        self._set_resize_cursor(self.dragging or self._is_on_edge(x))

    def _on_leave(self, _ctrl):
        if not self.dragging:
            self._set_resize_cursor(False)

    def _on_click_pressed(self, gesture, n_press, x, _y):
        if self.destroyed or n_press != 2 or not self._is_on_edge(x):
            return
        # Doppio clic sul bordo: ripristina la larghezza automatica
        self.dragging = False
        self.drag_moved = False
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        self.owner.manager.set_sidebar_width(None, for_split=self._is_horizontal_split())
        if self.owner.is_open:
            self.owner.apply_saved_ratio()

    def _on_drag_begin(self, gesture, start_x, _start_y):
        if self.destroyed or not self._is_on_edge(start_x):
            gesture.set_state(Gtk.EventSequenceState.DENIED)
            return
        sb = self.sv.get_sidebar()
        if sb is None:
            gesture.set_state(Gtk.EventSequenceState.DENIED)
            return
        self.dragging = True
        self.drag_moved = False
        self.drag_start_width = sb.get_width()
        self.drag_last_width = self.drag_start_width
        self._set_resize_cursor(True)
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)

    def _on_drag_update(self, _gesture, offset_x, _offset_y):
        if not self.dragging or self.destroyed:
            return
        if abs(offset_x) >= 2:
            self.drag_moved = True
        delta = -offset_x if self._is_sidebar_on_right() else offset_x
        total_w = self.sv.get_width()
        new_w = clamp_sidebar_width(self.drag_start_width + delta, total_w)
        if new_w is None or new_w == self.drag_last_width:
            return
        self.drag_last_width = new_w
        frac = min(0.40, max(0.10, new_w / float(total_w))) if total_w > 0 else 0.20
        self._apply_bounds(new_w, new_w, frac, Adw.LengthUnit.PX)

    def _on_drag_end(self, _gesture, _offset_x, _offset_y):
        if not self.dragging:
            return
        self.dragging = False
        self._set_resize_cursor(False)
        if self.drag_moved and self.drag_last_width is not None:
            self.owner.manager.set_sidebar_width(
                self.drag_last_width,
                for_split=self._is_horizontal_split(),
            )
            if self.owner.is_open:
                self.owner.apply_saved_ratio()
        self.drag_moved = False

    def cleanup(self):
        if self.destroyed:
            return
        self.destroyed = True
        self._set_resize_cursor(False)
        if self.sv is not None:
            if self.collapsed_handler:
                try:
                    self.sv.disconnect(self.collapsed_handler)
                except Exception:
                    pass
                self.collapsed_handler = 0
            for ctrl in (self.motion_ctrl, self.drag_ctrl, self.click_ctrl):
                try:
                    self.sv.remove_controller(ctrl)
                except Exception:
                    pass
            try:
                if not self.sv.get_collapsed():
                    self._apply_bounds(self.orig_min, self.orig_max, self.orig_frac, self.orig_unit)
            except Exception:
                pass
        self.sv = None
        self.owner = None


# --- controller per singola finestra --------------------------------------------------


class TabSplitState:
    """Stato della vista divisa associato a una singola `Adw.TabPage`."""

    def __init__(self, page, right_slot):
        self.page = page
        self.right_slot = right_slot
        self.active_pane = "left"  # "left" | "right"
        self.right_slot_handlers = []


class WindowSplitView:
    """Gestisce la vista divisa per-scheda (F3, stile Dolphin) per una `NautilusWindow`."""

    def __init__(self, manager, win, anchors):
        self.manager = manager
        self.win = win
        self.tab_overview, self.overlay_split_view, self.tab_bar, self.tab_view = anchors
        self.destroyed = False

        # Stato della scheda attualmente selezionata
        self.is_open = False
        self.active_pane = "left"  # "left" | "right"
        self.orientation = self.manager.config.get("orientation", ORIENTATION_HORIZONTAL)

        # Stato per-scheda: hash(Adw.TabPage) -> TabSplitState
        self.tab_splits = {}
        self.current_page = self.tab_view.get_selected_page() if self.tab_view is not None else None
        self._syncing_page = False

        self.split_paned = None
        self.paned_pos_handler = 0
        self.applying_position = False

        self.left_pane_box = None
        self.right_pane_box = None
        self.right_stack = None
        self.left_header = None
        self.right_header = None
        self.right_slot = None  # slot destro della scheda selezionata (o None)

        # Gestione segnali sullo slot sinistro della scheda corrente
        self.left_slot_bound = None
        self.left_slot_handlers = []

        # Shortcut controller originariamente MANAGED che isoliamo per pannello
        # hash(ctrl) -> (ctrl, owner_slot)
        self._managed_ctrls = {}
        self._sync_scopes_idle = 0

        self.sidebar_resizer = (
            SidebarResizeController(self, self.overlay_split_view)
            if self.overlay_split_view is not None
            else None
        )

        self.setup_shortcuts()
        self.setup_view_menu()
        self.connect_window_signals()
        self.apply_sidebar_width()
        log("split view per-scheda pronta sulla finestra", id(win))

    # setup scorciatoie, menu e segnali finestra

    def setup_view_menu(self):
        self.toggle_action = Gio.SimpleAction.new_stateful(
            "nsv-toggle", None, GLib.Variant("b", False)
        )
        self.toggle_action.connect("activate", lambda *_: self.toggle())
        if hasattr(self.win, "add_action"):
            self.win.add_action(self.toggle_action)
        inject_view_menu_toggle(self.win, "nsv-toggle", _("menu_toggle"), accel="F3")

    def setup_shortcuts(self):
        ctrl = Gtk.ShortcutController()
        ctrl.set_scope(Gtk.ShortcutScope.MANAGED)
        ctrl.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        ctrl.add_shortcut(
            Gtk.Shortcut.new(
                Gtk.ShortcutTrigger.parse_string("F3"),
                Gtk.CallbackAction.new(self.on_f3_shortcut),
            )
        )
        ctrl.add_shortcut(
            Gtk.Shortcut.new(
                Gtk.ShortcutTrigger.parse_string("F6"),
                Gtk.CallbackAction.new(self.on_f6_shortcut),
            )
        )
        ctrl.add_shortcut(
            Gtk.Shortcut.new(
                Gtk.ShortcutTrigger.parse_string("<Control>w"),
                Gtk.CallbackAction.new(self.on_ctrl_w_shortcut),
            )
        )
        self.win.add_controller(ctrl)

    def connect_window_signals(self):
        self.win_active_slot_handler = self.win.connect(
            "notify::active-slot", self.on_window_active_slot_changed
        )
        self.win_close_handler = self.win.connect(
            "close-request", self.on_window_close_request
        )
        self.win_destroy_handler = self.win.connect(
            "destroy", self.on_window_destroy
        )
        self.tab_selected_handler = 0
        self.tab_detached_handler = 0
        if self.tab_view is not None:
            self.tab_selected_handler = self.tab_view.connect(
                "notify::selected-page", self.on_tab_selected_page_changed
            )
            self.tab_detached_handler = self.tab_view.connect(
                "page-detached", self.on_tab_page_detached
            )

    def _current_tab_state(self):
        if self.tab_view is None:
            return None
        page = self.tab_view.get_selected_page()
        if page is None:
            return None
        return self.tab_splits.get(hash(page))

    def _clear_focus_if_inside(self, widget):
        """Sposta il focus fuori da `widget` prima di nasconderlo o rimuoverlo."""
        if self.win is None or widget is None:
            return
        try:
            focus = self.win.get_focus()
            if focus is not None and (focus is widget or focus.is_ancestor(widget)):
                self.win.set_focus(None)
        except Exception:
            pass

    # scorciatoie tastiera

    def on_f3_shortcut(self, _widget, _args):
        try:
            if self.tab_overview is not None and self.tab_overview.get_open():
                return False
            self.toggle()
            return True
        except Exception as e:
            log("errore su F3:", repr(e))
            return False

    def on_f6_shortcut(self, _widget, _args):
        try:
            if not self.is_open:
                return False
            if self.tab_overview is not None and self.tab_overview.get_open():
                return False
            other = "right" if self.active_pane == "left" else "left"
            self.activate_pane(other, grab_focus=True)
            return True
        except Exception as e:
            log("errore su F6:", repr(e))
            return False

    def on_ctrl_w_shortcut(self, _widget, _args):
        """Se il pannello secondario è attivo, Ctrl+W chiude il pannello secondario
        della scheda corrente invece di chiudere la scheda o l'intera finestra."""
        try:
            if not self.is_open or self.active_pane != "right":
                return False
            if self.tab_overview is not None and self.tab_overview.get_open():
                return False
            self.close_split()
            return True
        except Exception as e:
            log("errore su Ctrl+W:", repr(e))
            return False

    # montaggio / smontaggio contenitore split_paned condiviso dalla finestra

    def _ensure_split_container(self):
        if self.split_paned is not None:
            return True
        if self.tab_view is None:
            return False

        self.orientation = self.manager.config.get("orientation", ORIENTATION_HORIZONTAL)
        gtk_orient = (
            Gtk.Orientation.HORIZONTAL
            if self.orientation == ORIENTATION_HORIZONTAL
            else Gtk.Orientation.VERTICAL
        )

        split_paned = Gtk.Paned.new(gtk_orient)
        split_paned.set_resize_start_child(True)
        split_paned.set_resize_end_child(True)
        split_paned.set_shrink_start_child(False)
        split_paned.set_shrink_end_child(False)
        split_paned.set_wide_handle(False)
        split_paned.set_hexpand(True)
        split_paned.set_vexpand(True)

        self.left_header = PaneHeader(
            side="left",
            on_activate=self.activate_pane,
            on_navigate=self.navigate_pane,
            on_sync=self.sync_to_other_pane,
            on_swap=self.swap_panes,
            on_orientation=self.toggle_orientation,
            on_close=self.close_split,
            on_compare=self.compare_panes,
        )
        self.right_header = PaneHeader(
            side="right",
            on_activate=self.activate_pane,
            on_navigate=self.navigate_pane,
            on_sync=self.sync_to_other_pane,
            on_swap=self.swap_panes,
            on_orientation=self.toggle_orientation,
            on_close=self.close_split,
        )
        self.left_header.set_orientation_ui(self.orientation)
        self.right_header.set_orientation_ui(self.orientation)

        left_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        left_box.set_hexpand(True)
        left_box.set_vexpand(True)
        left_box.set_size_request(MIN_PANE_SIZE, MIN_PANE_SIZE)
        left_box.append(self.left_header.box)

        right_stack = Gtk.Stack()
        right_stack.set_hexpand(True)
        right_stack.set_vexpand(True)
        right_stack.set_hhomogeneous(False)
        right_stack.set_vhomogeneous(False)
        right_stack.set_transition_type(Gtk.StackTransitionType.NONE)

        right_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        right_box.set_hexpand(True)
        right_box.set_vexpand(True)
        right_box.set_size_request(MIN_PANE_SIZE, MIN_PANE_SIZE)
        right_box.add_css_class("nsv-pane-secondary")
        right_box.add_css_class(
            "nsv-horizontal" if self.orientation == ORIENTATION_HORIZONTAL else "nsv-vertical"
        )
        right_box.append(self.right_header.box)
        right_box.append(right_stack)

        # Sostituisci tab_view nel suo genitore diretto (compatibile con Preview/Terminal)
        tab_view = self.tab_view
        initial_total = (
            tab_view.get_width()
            if self.orientation == ORIENTATION_HORIZONTAL
            else tab_view.get_height()
        )
        if not replace_child_in_parent(tab_view, split_paned):
            log("impossibile avvolgere tab_view in split_paned")
            self.left_header.destroyed = True
            self.right_header.destroyed = True
            self.left_header = None
            self.right_header = None
            return False

        left_box.append(tab_view)
        split_paned.set_start_child(left_box)
        split_paned.set_end_child(right_box)
        if initial_total > 0:
            self.applying_position = True
            try:
                split_paned.set_position(
                    compute_paned_position(
                        initial_total,
                        self.manager.config.get("ratio", DEFAULT_RATIO),
                    )
                )
            finally:
                self.applying_position = False

        self.split_paned = split_paned
        self.left_pane_box = left_box
        self.right_pane_box = right_box
        self.right_stack = right_stack

        self._attach_pane_controllers(left_box, "left")
        self._attach_pane_controllers(right_box, "right")
        self.paned_pos_handler = split_paned.connect("notify::position", self.on_paned_position)
        return True

    def _unmount_split_container(self):
        if self.split_paned is None:
            return

        if self.paned_pos_handler:
            try:
                self.split_paned.disconnect(self.paned_pos_handler)
            except Exception:
                pass
            self.paned_pos_handler = 0

        # Sposta il focus fuori dai pannelli prima di smontare il Gtk.Paned
        # (evita il warning GTK "gtk_paned_set_focus_child ... not child")
        if self.win is not None:
            try:
                self.win.set_focus(None)
            except Exception:
                pass

        split_paned = self.split_paned
        left_box = self.left_pane_box
        right_box = self.right_pane_box
        right_stack = self.right_stack
        tab_view = self.tab_view

        if self.left_header is not None:
            self.left_header.destroyed = True
        if self.right_header is not None:
            self.right_header.destroyed = True

        if left_box is not None and tab_view is not None and tab_view.get_parent() is left_box:
            left_box.remove(tab_view)
        if right_box is not None and right_stack is not None and right_stack.get_parent() is right_box:
            right_box.remove(right_stack)
        split_paned.set_start_child(None)
        split_paned.set_end_child(None)
        if tab_view is not None:
            replace_child_in_parent(split_paned, tab_view)

        self.split_paned = None
        self.left_pane_box = None
        self.right_pane_box = None
        self.right_stack = None
        self.left_header = None
        self.right_header = None

    def _destroy_tab_state(self, state):
        if state is None:
            return
        self._unbind_right_slot(state)
        self._release_slot_shortcut_scopes(state.right_slot)
        self._clear_focus_if_inside(state.right_slot)
        if (
            self.right_stack is not None
            and state.right_slot is not None
            and state.right_slot.get_parent() is self.right_stack
        ):
            self.right_stack.remove(state.right_slot)

    # apertura / chiusura split view (per scheda)

    def toggle(self):
        if self.is_open:
            self.close_split()
        else:
            self.open_split()

    def open_split(self, target_uri=None, activate_secondary=False):
        if self.destroyed or self.tab_view is None:
            return False

        page = self.tab_view.get_selected_page()
        if page is None:
            log("nessuna scheda selezionata")
            return False

        existing = self.tab_splits.get(hash(page))
        if existing is not None:
            if not self.is_open:
                self._sync_for_selected_page()
            if target_uri and existing.right_slot is not None:
                open_uri_in_slot(existing.right_slot, target_uri)
                if activate_secondary:
                    self.activate_pane("right", grab_focus=True)
            return True

        left_slot = page.get_child() or active_slot_of(self.win)
        if left_slot is None:
            log("nessuno slot sinistro trovato")
            return False

        right_slot = create_nautilus_slot()
        if right_slot is None:
            log("impossibile istanziare NautilusWindowSlot")
            return False

        left_loc = slot_location(left_slot)
        left_uri = left_loc.get_uri() if left_loc is not None else None
        initial_uri = target_uri or resolve_open_uri(left_uri)

        if not self._ensure_split_container():
            return False

        state = TabSplitState(page, right_slot)
        self.tab_splits[hash(page)] = state
        self.right_stack.add_child(right_slot)
        self._bind_right_slot(state)

        self.current_page = page
        self.is_open = True
        self.right_slot = right_slot
        self.right_stack.set_visible_child(right_slot)
        if self.left_header is not None:
            self.left_header.box.set_visible(True)
        if self.right_pane_box is not None:
            self.right_pane_box.set_visible(True)

        self._bind_left_slot(left_slot)
        self.apply_sidebar_width()
        self.apply_saved_ratio()

        # Apri la cartella nel pannello destro
        open_uri_in_slot(right_slot, initial_uri)

        self.toggle_action.set_state(GLib.Variant("b", True))

        # Attiva il pannello desiderato e sincronizza UI / shortcut
        target_side = "right" if activate_secondary else "left"
        self.activate_pane(target_side, grab_focus=activate_secondary)
        self.left_header.update_from_slot(left_slot)
        self.right_header.update_from_slot(right_slot)
        self._update_compare_state()
        self._schedule_scope_sync()
        GLib.timeout_add(120, self._reapply_ratio_and_scopes)

        log("vista divisa aperta sulla scheda:", initial_uri, "orient=", self.orientation)
        return True

    def close_split(self, page=None):
        if self.tab_view is None:
            return
        target_page = page if page is not None else self.tab_view.get_selected_page()
        if target_page is None:
            return
        state = self.tab_splits.pop(hash(target_page), None)
        if state is None:
            return

        is_current = target_page is self.tab_view.get_selected_page()
        left_slot = target_page.get_child()

        # Ripristina lo slot sinistro come active-slot prima di rimuovere il destro
        if left_slot is not None and active_slot_of(self.win) is state.right_slot:
            try:
                self.win.set_property("active-slot", left_slot)
            except Exception as e:
                log("errore ripristino active-slot:", repr(e))

        self._destroy_tab_state(state)

        if is_current:
            self.is_open = False
            self.right_slot = None
            self.active_pane = "left"
            self._unbind_left_slot()

        if not self.tab_splits:
            # Nessuna scheda divisa rimasta: smonta completamente il Gtk.Paned
            self._restore_all_shortcut_scopes()
            if self._sync_scopes_idle:
                GLib.source_remove(self._sync_scopes_idle)
                self._sync_scopes_idle = 0
            self._unmount_split_container()
        elif is_current:
            # Altre schede restano divise: nascondi solo il pannello destro per la scheda corrente
            self._clear_focus_if_inside(self.right_pane_box)
            if self.left_header is not None:
                self.left_header.box.set_visible(False)
            if self.right_pane_box is not None:
                self.right_pane_box.set_visible(False)
            self._sync_shortcut_scopes()

        if is_current and not self.destroyed:
            self.toggle_action.set_state(GLib.Variant("b", False))
            self.apply_sidebar_width()
            if left_slot is not None:
                GLib.idle_add(self._focus_slot_idle, left_slot)
        log("vista divisa chiusa sulla scheda")

    def close_all_splits(self):
        """Chiude tutte le viste divise aperte nella finestra e smonta `split_paned`."""
        if not self.tab_splits and self.split_paned is None:
            return

        selected_left = selected_tab_slot(self.tab_view)
        cur_active = active_slot_of(self.win)
        if selected_left is not None and any(
            cur_active is st.right_slot for st in self.tab_splits.values()
        ):
            try:
                self.win.set_property("active-slot", selected_left)
            except Exception as e:
                log("errore ripristino active-slot:", repr(e))

        self.is_open = False
        self.right_slot = None
        self.active_pane = "left"

        self._restore_all_shortcut_scopes()
        if self._sync_scopes_idle:
            GLib.source_remove(self._sync_scopes_idle)
            self._sync_scopes_idle = 0

        self._unbind_left_slot()
        for state in list(self.tab_splits.values()):
            self._destroy_tab_state(state)
        self.tab_splits.clear()

        self._unmount_split_container()

        if not self.destroyed:
            self.toggle_action.set_state(GLib.Variant("b", False))
            self.apply_sidebar_width()
        log("tutte le viste divise chiuse")

    def open_in_other_pane(self, uri):
        """Apre `uri` nel pannello opposto a quello attivo nella scheda corrente
        (aprendo la vista divisa su questa scheda se era chiusa)."""
        if not uri:
            return
        if not self.is_open:
            self.open_split(target_uri=uri, activate_secondary=True)
            return
        other = "right" if self.active_pane == "left" else "left"
        slot = self._slot_for_side(other)
        if slot is not None:
            open_uri_in_slot(slot, uri)

    # sincronizzazione al cambio / chiusura scheda (Adw.TabView)

    def on_tab_selected_page_changed(self, _tab_view, _pspec):
        if self.destroyed:
            return
        self._sync_for_selected_page()

    def on_tab_page_detached(self, _tab_view, page, _position):
        if self.destroyed:
            return
        state = self.tab_splits.pop(hash(page), None)
        if state is None:
            if page is self.current_page:
                self.current_page = None
                self._sync_for_selected_page()
            return

        selected_left = selected_tab_slot(self.tab_view)
        if selected_left is not None and active_slot_of(self.win) is state.right_slot:
            try:
                self.win.set_property("active-slot", selected_left)
            except Exception as e:
                log("errore ripristino active-slot su page-detached:", repr(e))

        self._destroy_tab_state(state)

        if page is self.current_page:
            self.current_page = None
            self.is_open = False
            self.right_slot = None
            self.active_pane = "left"
            self._unbind_left_slot()

        if not self.tab_splits:
            self._restore_all_shortcut_scopes()
            if self._sync_scopes_idle:
                GLib.source_remove(self._sync_scopes_idle)
                self._sync_scopes_idle = 0
            self._unmount_split_container()

        self._sync_for_selected_page()

    def _sync_for_selected_page(self):
        if self.destroyed or self._syncing_page or self.tab_view is None:
            return
        page = self.tab_view.get_selected_page()
        if not self.tab_splits and not self.is_open:
            self.current_page = page
            return

        self._syncing_page = True
        try:
            self.current_page = page
            state = self.tab_splits.get(hash(page)) if page is not None else None
            if state is None:
                # Scheda non divisa: nascondi l'UI split mantenendo in vita le altre schede divise
                self.is_open = False
                self.right_slot = None
                self.active_pane = "left"
                self._unbind_left_slot()

                if self.split_paned is not None:
                    self._clear_focus_if_inside(self.right_pane_box)
                    if self.left_header is not None:
                        self.left_header.box.set_visible(False)
                    if self.right_pane_box is not None:
                        self.right_pane_box.set_visible(False)

                left_slot = page.get_child() if page is not None else None
                cur_active = active_slot_of(self.win)
                if left_slot is not None and any(
                    cur_active is st.right_slot for st in self.tab_splits.values()
                ):
                    try:
                        self.win.set_property("active-slot", left_slot)
                    except Exception as e:
                        log("errore ripristino active-slot su cambio tab:", repr(e))

                self.toggle_action.set_state(GLib.Variant("b", False))
                self.apply_sidebar_width()
                self._sync_shortcut_scopes()
                return

            # Scheda divisa: mostra il suo pannello destro dallo stack e ripristina il pannello attivo
            left_slot = page.get_child()
            self.is_open = True
            self.right_slot = state.right_slot

            if self.right_stack is not None:
                self.right_stack.set_visible_child(state.right_slot)
            if self.left_header is not None:
                self.left_header.box.set_visible(True)
            if self.right_pane_box is not None:
                self.right_pane_box.set_visible(True)

            if left_slot is not None and left_slot is not self.left_slot_bound:
                self._bind_left_slot(left_slot)

            if self.left_header is not None and left_slot is not None:
                self.left_header.update_from_slot(left_slot)
            if self.right_header is not None:
                self.right_header.update_from_slot(state.right_slot)
            self._update_compare_state()

            self.toggle_action.set_state(GLib.Variant("b", True))
            self.apply_sidebar_width()
            self.apply_saved_ratio()

            self.activate_pane(state.active_pane, grab_focus=True)
            self._schedule_scope_sync()
        finally:
            self._syncing_page = False

    # gestione pannello attivo, focus e isolamento shortcut

    def _attach_pane_controllers(self, pane_box, side):
        click = Gtk.GestureClick()
        click.set_button(0)  # qualsiasi tasto mouse (sinistro, destro, centrale)
        click.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        click.connect("pressed", self._on_pane_pressed, side)
        pane_box.add_controller(click)

        focus = Gtk.EventControllerFocus()
        focus.connect("enter", self._on_pane_focus_enter, side)
        pane_box.add_controller(focus)

    def _on_pane_pressed(self, _gesture, _n_press, _x, _y, side):
        if self.is_open and self.active_pane != side:
            self.activate_pane(side, grab_focus=False)

    def _on_pane_focus_enter(self, _ctrl, side):
        if self.is_open and self.active_pane != side:
            self.activate_pane(side, grab_focus=False)

    def _slot_for_side(self, side):
        if side == "right":
            return self.right_slot
        return selected_tab_slot(self.tab_view)

    def activate_pane(self, side, grab_focus=False):
        if not self.is_open or self.destroyed:
            return
        if side not in ("left", "right"):
            return
        target_slot = self._slot_for_side(side)
        if target_slot is None:
            return

        self.active_pane = side
        state = self._current_tab_state()
        if state is not None:
            state.active_pane = side

        if active_slot_of(self.win) is not target_slot:
            try:
                self.win.set_property("active-slot", target_slot)
            except Exception as e:
                log("errore set active-slot:", repr(e))

        self._update_active_visuals()
        self._sync_shortcut_scopes()

        if grab_focus:
            GLib.idle_add(self._focus_slot_idle, target_slot)

    def _focus_slot_idle(self, slot):
        if self.destroyed or slot is None:
            return False
        try:
            if slot.get_root() is self.win and slot.is_visible():
                slot.grab_focus()
        except Exception:
            pass
        return False

    def _update_active_visuals(self):
        if self.left_header is not None:
            self.left_header.set_active(self.active_pane == "left")
        if self.right_header is not None:
            self.right_header.set_active(self.active_pane == "right")

    def on_window_active_slot_changed(self, _win, _pspec):
        if self.destroyed or self._syncing_page:
            return
        selected_page = self.tab_view.get_selected_page() if self.tab_view is not None else None
        if selected_page is not self.current_page:
            # Cambio tab in corso: Nautilus ha aggiornato active-slot prima del nostro
            # handler `notify::selected-page`. Non sovrascrivere state.active_pane qui.
            return
        if not self.is_open:
            return
        cur = active_slot_of(self.win)
        if cur is None:
            return
        state = self._current_tab_state()
        if cur is self.right_slot:
            self.active_pane = "right"
            if state is not None:
                state.active_pane = "right"
        elif selected_page is not None and cur is selected_page.get_child():
            self.active_pane = "left"
            if state is not None:
                state.active_pane = "left"
            if cur is not self.left_slot_bound:
                self._bind_left_slot(cur)
                if self.left_header is not None:
                    self.left_header.update_from_slot(cur)
        else:
            return
        self._update_active_visuals()
        self._sync_shortcut_scopes()

    # isolamento dei GtkShortcutController con scope MANAGED

    def _register_slot_controllers(self, slot):
        if slot is None:
            return
        for ctrl in collect_managed_shortcut_controllers(slot):
            key = hash(ctrl)
            if key not in self._managed_ctrls and ctrl.get_scope() == Gtk.ShortcutScope.MANAGED:
                self._managed_ctrls[key] = (ctrl, slot)

    def _release_slot_shortcut_scopes(self, slot):
        if slot is None:
            return
        for key, (ctrl, owner) in list(self._managed_ctrls.items()):
            if owner is slot:
                try:
                    if ctrl.get_widget() is not None:
                        ctrl.set_scope(Gtk.ShortcutScope.MANAGED)
                except Exception:
                    pass
                self._managed_ctrls.pop(key, None)

    def _sync_shortcut_scopes(self):
        if self.destroyed or not self.tab_splits:
            return
        left_slot = selected_tab_slot(self.tab_view)
        self._register_slot_controllers(left_slot)
        for state in self.tab_splits.values():
            self._register_slot_controllers(state.right_slot)

        if self.is_open and self.active_pane == "right" and self.right_slot is not None:
            active_slot = self.right_slot
        else:
            active_slot = left_slot

        dead = []
        for key, (ctrl, owner_slot) in self._managed_ctrls.items():
            try:
                widget = ctrl.get_widget()
                if widget is None or widget.get_root() is not self.win:
                    dead.append(key)
                    continue
                want = (
                    Gtk.ShortcutScope.MANAGED
                    if owner_slot is active_slot
                    else Gtk.ShortcutScope.LOCAL
                )
                if ctrl.get_scope() != want:
                    ctrl.set_scope(want)
            except Exception:
                dead.append(key)
        for key in dead:
            self._managed_ctrls.pop(key, None)

    def _restore_all_shortcut_scopes(self):
        for _key, (ctrl, _owner) in list(self._managed_ctrls.items()):
            try:
                if ctrl.get_widget() is not None:
                    ctrl.set_scope(Gtk.ShortcutScope.MANAGED)
            except Exception:
                pass
        self._managed_ctrls.clear()

    def _schedule_scope_sync(self):
        if self._sync_scopes_idle:
            return
        self._sync_scopes_idle = GLib.idle_add(self._run_scope_sync_idle)

    def _run_scope_sync_idle(self):
        self._sync_scopes_idle = 0
        self._sync_shortcut_scopes()
        return False

    # binding segnali slot sinistro e destro

    def _bind_left_slot(self, slot):
        self._unbind_left_slot()
        if slot is None:
            return
        self.left_slot_bound = slot
        handlers = []
        for sig, cb in (
            ("notify::location", self._on_left_slot_updated),
            ("notify::title", self._on_left_slot_updated),
            ("notify::loading", self._on_slot_loading_changed),
        ):
            try:
                handlers.append(slot.connect(sig, cb))
            except TypeError:
                pass
        self.left_slot_handlers = handlers

    def _unbind_left_slot(self):
        if self.left_slot_bound is not None:
            for hid in self.left_slot_handlers:
                try:
                    self.left_slot_bound.disconnect(hid)
                except Exception:
                    pass
            # Ripristina a MANAGED i controller della tab che stiamo lasciando
            self._release_slot_shortcut_scopes(self.left_slot_bound)
        self.left_slot_bound = None
        self.left_slot_handlers = []

    def _bind_right_slot(self, state):
        self._unbind_right_slot(state)
        if state is None or state.right_slot is None:
            return
        handlers = []
        for sig, cb in (
            ("notify::location", self._on_right_slot_updated),
            ("notify::title", self._on_right_slot_updated),
            ("notify::loading", self._on_slot_loading_changed),
        ):
            try:
                handlers.append(state.right_slot.connect(sig, cb))
            except TypeError:
                pass
        state.right_slot_handlers = handlers

    def _unbind_right_slot(self, state):
        if state is not None and state.right_slot is not None:
            for hid in state.right_slot_handlers:
                try:
                    state.right_slot.disconnect(hid)
                except Exception:
                    pass
            state.right_slot_handlers = []

    def _on_left_slot_updated(self, slot, _pspec):
        if self.is_open and self.left_header is not None and slot is self.left_slot_bound:
            self.left_header.update_from_slot(slot)
            self._update_compare_state()
            self._schedule_scope_sync()

    def _on_right_slot_updated(self, slot, _pspec):
        if self.is_open and self.right_header is not None and slot is self.right_slot:
            self.right_header.update_from_slot(slot)
            self._update_compare_state()
        if self.tab_splits:
            self._schedule_scope_sync()

    def _on_slot_loading_changed(self, _slot, _pspec):
        if self.tab_splits:
            self._schedule_scope_sync()

    # azioni dell'intestazione pannello

    def navigate_pane(self, side, uri):
        if not self.is_open or not uri:
            return
        self.activate_pane(side, grab_focus=True)
        slot = self._slot_for_side(side)
        if slot is not None:
            open_uri_in_slot(slot, uri)

    def sync_to_other_pane(self, from_side):
        if not self.is_open:
            return
        src_slot = self._slot_for_side(from_side)
        dst_side = "right" if from_side == "left" else "left"
        dst_slot = self._slot_for_side(dst_side)
        if src_slot is None or dst_slot is None:
            return
        loc = slot_location(src_slot)
        if loc is None:
            return
        uri = loc.get_uri()
        if uri and not uri.startswith("x-nautilus-search://"):
            open_uri_in_slot(dst_slot, uri)

    def swap_panes(self):
        if not self.is_open:
            return
        left_slot = self._slot_for_side("left")
        right_slot = self._slot_for_side("right")
        if left_slot is None or right_slot is None:
            return
        left_loc = slot_location(left_slot)
        right_loc = slot_location(right_slot)
        if left_loc is None or right_loc is None:
            return
        left_uri = left_loc.get_uri()
        right_uri = right_loc.get_uri()
        if not left_uri or not right_uri or left_uri == right_uri:
            return
        if left_uri.startswith("x-nautilus-search://") or right_uri.startswith("x-nautilus-search://"):
            return
        open_uri_in_slot(left_slot, right_uri)
        open_uri_in_slot(right_slot, left_uri)

    # trasferimento file tra pannelli e confronto cartelle

    def pane_local_path(self, side):
        """Restituisce il percorso locale della cartella aperta sul pannello `side`
        (`"left"` o `"right"`), oppure `None` se remoto/non valido."""
        slot = self._slot_for_side(side)
        loc = slot_location(slot)
        if loc is None:
            return None
        try:
            if loc.get_uri_scheme() != "file":
                return None
            path = loc.get_path()
        except Exception:
            return None
        if not path or not os.path.isdir(path):
            return None
        return path

    def opposite_pane_path(self, source_paths=None):
        """Restituisce la directory locale del pannello opposto rispetto ai file
        selezionati (o al pannello attivo)."""
        if not self.is_open:
            return None
        active_side = self.active_pane if self.active_pane in ("left", "right") else "left"
        other_side = "right" if active_side == "left" else "left"
        active_path = self.pane_local_path(active_side)
        other_path = self.pane_local_path(other_side)
        if source_paths and other_path and active_path:
            parents = {
                os.path.realpath(os.path.dirname(os.path.normpath(os.path.abspath(p))))
                for p in source_paths
            }
            real_other = os.path.realpath(other_path)
            real_active = os.path.realpath(active_path)
            if (
                len(parents) == 1
                and next(iter(parents)) == real_other
                and real_active != real_other
            ):
                return active_path
        return other_path

    def compare_panes_command(
        self, which_fn=None, config_path=COMPARE_CONFIG_PATH
    ):
        """Restituisce il comando di diff tra i due pannelli se confrontabili e
        uno strumento compatibile è disponibile, altrimenti `None`."""
        if not self.is_open:
            return None
        left_path = self.pane_local_path("left")
        right_path = self.pane_local_path("right")
        if not can_compare_panes(left_path, right_path):
            return None
        preferred = load_compare_preferred_tool(config_path)
        return resolve_folder_diff_command(
            left_path, right_path, preferred=preferred, which_fn=which_fn
        )

    def _update_compare_state(self):
        if self.destroyed or self.left_header is None:
            return
        if not self.is_open:
            self.left_header.set_compare_state(False, _("compare_panes_same_tip"))
            return
        left_path = self.pane_local_path("left")
        right_path = self.pane_local_path("right")
        if not can_compare_panes(left_path, right_path):
            self.left_header.set_compare_state(False, _("compare_panes_same_tip"))
            return
        preferred = load_compare_preferred_tool()
        cmd = resolve_folder_diff_command(left_path, right_path, preferred=preferred)
        if cmd is None:
            self.left_header.set_compare_state(False, _("err_no_dir_tool"))
            return
        self.left_header.set_compare_state(True, _("compare_panes_tip"))

    def compare_panes(
        self,
        which_fn=None,
        popen_fn=None,
        config_path=COMPARE_CONFIG_PATH,
    ):
        """Apre uno strumento di diff visuale confrontando le cartelle dei due pannelli."""
        if not self.is_open:
            return False
        left_path = self.pane_local_path("left")
        right_path = self.pane_local_path("right")
        if not can_compare_panes(left_path, right_path):
            return False
        preferred = load_compare_preferred_tool(config_path)
        cmd = resolve_folder_diff_command(
            left_path, right_path, preferred=preferred, which_fn=which_fn
        )
        if cmd is None:
            notify_error(_("compare_panes"), _("err_no_dir_tool"))
            return False
        if popen_fn is None:
            popen_fn = subprocess.Popen
        try:
            log("confronta pannelli:", cmd)
            popen_fn(cmd)
            return True
        except OSError as e:
            notify_error(_("compare_panes"), str(e))
            return False

    def transfer_to_other_pane(self, src_paths, dst_dir=None, move=False, on_done=None):
        """Copia o sposta `src_paths` nel pannello opposto in modo cooperativo via
        `GLib.idle_add` (niente `threading.Thread` per evitare GIL starvation in
        `nautilus-python`)."""
        if not self.is_open:
            return False
        target_dir = dst_dir if dst_dir is not None else self.opposite_pane_path(src_paths)
        ok, reason = validate_pane_transfer(src_paths, target_dir)
        if not ok:
            msg_map = {
                "into_self": _("err_transfer_into_self"),
                "not_writable": _("err_transfer_not_writable"),
            }
            if reason in msg_map:
                notify_error(_("err_transfer_title"), msg_map[reason])
            if on_done is not None:
                GLib.idle_add(self._finish_transfer_cb, on_done, [], [(None, reason)])
            return False

        pending = list(src_paths)
        all_transferred = []
        all_errors = []

        def _step():
            if not pending:
                self._on_transfer_finished(all_transferred, all_errors, on_done)
                return False
            src = pending.pop(0)
            t, e = transfer_items([src], target_dir, move=move)
            all_transferred.extend(t)
            all_errors.extend(e)
            if pending:
                return True
            self._on_transfer_finished(all_transferred, all_errors, on_done)
            return False

        GLib.idle_add(_step)
        return True

    def _finish_transfer_cb(self, on_done, transferred, errors):
        try:
            on_done(transferred, errors)
        except Exception as e:
            log("errore callback trasferimento:", repr(e))
        return False

    def _on_transfer_finished(self, transferred, errors, on_done):
        if errors:
            detail = errors[0][1]
            if detail == "into_self":
                detail = _("err_transfer_into_self")
            elif detail == "not_writable":
                detail = _("err_transfer_not_writable")
            notify_error(
                _("err_transfer_title"),
                _("err_transfer_failed", count=len(errors), detail=detail),
            )
        if on_done is not None:
            self._finish_transfer_cb(on_done, transferred, errors)
        return False

    def toggle_orientation(self):
        new_orient = (
            ORIENTATION_VERTICAL
            if self.orientation == ORIENTATION_HORIZONTAL
            else ORIENTATION_HORIZONTAL
        )
        self.manager.set_orientation(new_orient)

    def apply_orientation(self, orientation):
        self.orientation = orientation
        if self.split_paned is None:
            return
        is_horiz = orientation == ORIENTATION_HORIZONTAL
        self.split_paned.set_orientation(
            Gtk.Orientation.HORIZONTAL if is_horiz else Gtk.Orientation.VERTICAL
        )
        if self.right_pane_box is not None:
            self.right_pane_box.remove_css_class("nsv-horizontal")
            self.right_pane_box.remove_css_class("nsv-vertical")
            self.right_pane_box.add_css_class("nsv-horizontal" if is_horiz else "nsv-vertical")
        if self.left_header is not None:
            self.left_header.set_orientation_ui(orientation)
        if self.right_header is not None:
            self.right_header.set_orientation_ui(orientation)
        self.apply_sidebar_width()
        if self.is_open:
            self.apply_saved_ratio()

    def apply_sidebar_width(self):
        if self.sidebar_resizer is not None and not self.destroyed:
            self.sidebar_resizer.apply_width()

    # proporzione divisore

    def _paned_total_size(self):
        if self.split_paned is None:
            return 0
        return (
            self.split_paned.get_width()
            if self.orientation == ORIENTATION_HORIZONTAL
            else self.split_paned.get_height()
        )

    def apply_saved_ratio(self):
        if not self.is_open or self.split_paned is None:
            return

        def _apply():
            if self.destroyed or not self.is_open or self.split_paned is None:
                return False
            total = self._paned_total_size()
            if total <= 0:
                return False
            pos = compute_paned_position(total, self.manager.config.get("ratio", DEFAULT_RATIO))
            self.applying_position = True
            try:
                self.split_paned.set_position(pos)
            finally:
                self.applying_position = False
            return False

        _apply()
        GLib.idle_add(_apply)

    def _reapply_ratio_and_scopes(self):
        if not self.destroyed:
            if self.is_open:
                self.apply_saved_ratio()
            if self.tab_splits:
                self._sync_shortcut_scopes()
        return False

    def on_paned_position(self, paned, _pspec):
        if self.applying_position or not self.is_open:
            return
        total = self._paned_total_size()
        if total <= MIN_PANE_SIZE * 2:
            return
        pos = paned.get_position()
        if pos <= 0 or pos >= total:
            return
        self.manager.schedule_ratio_save(pos / float(total))

    # cleanup

    def on_window_close_request(self, _win):
        """Prima che Nautilus chiuda la finestra, riporta active-slot su una scheda
        di tab_view e smonta tutte le viste divise per una chiusura pulita."""
        if self.tab_splits or self.split_paned is not None:
            self.close_all_splits()
        return False

    def on_window_destroy(self, _win):
        self.cleanup()

    def cleanup(self):
        if self.destroyed:
            return
        self.destroyed = True
        if self.tab_splits or self.split_paned is not None:
            self.close_all_splits()
        if self.sidebar_resizer is not None:
            self.sidebar_resizer.cleanup()
            self.sidebar_resizer = None
        win = self.win
        for attr in ("win_active_slot_handler", "win_close_handler", "win_destroy_handler"):
            hid = getattr(self, attr, 0)
            if win is not None and hid:
                try:
                    win.disconnect(hid)
                except Exception:
                    pass
                setattr(self, attr, 0)
        tv = self.tab_view
        for attr in ("tab_selected_handler", "tab_detached_handler"):
            hid = getattr(self, attr, 0)
            if tv is not None and hid:
                try:
                    tv.disconnect(hid)
                except Exception:
                    pass
                setattr(self, attr, 0)
        self.current_page = None
        self.win = None
        self.tab_overview = None
        self.overlay_split_view = None
        self.tab_bar = None
        self.tab_view = None
        if win is not None:
            self.manager.forget_window(win)


# --- gestore globale ------------------------------------------------------------------


class SplitViewManager:
    def __init__(self):
        self.config = load_config()
        self.windows = {}  # hash(win) -> WindowSplitView
        self.app = None
        self.css_installed = False
        self.save_ratio_source = 0
        GLib.idle_add(self.attach_to_app)

    def install_css(self):
        if self.css_installed:
            return
        display = Gdk.Display.get_default()
        if display is None:
            return
        provider = Gtk.CssProvider()
        provider.load_from_string(PANEL_CSS)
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
            anchors = find_split_anchors(win)
            if anchors is None:
                log("ancoraggi non trovati nella finestra", id(win))
                return
            self.windows[key] = WindowSplitView(self, win, anchors)
        except Exception as e:
            log("errore in attach_window:", repr(e))

    def on_window_removed(self, _app, win):
        ws = self.windows.get(hash(win))
        if ws is not None:
            ws.cleanup()

    def forget_window(self, win):
        self.windows.pop(hash(win), None)

    def active_window_split(self):
        if self.app is None:
            return None
        win = self.app.get_active_window()
        if win is None:
            return None
        return self.windows.get(hash(win))

    def set_orientation(self, orientation):
        if orientation not in VALID_ORIENTATIONS:
            return
        self.config["orientation"] = orientation
        save_config(self.config)
        for ws in list(self.windows.values()):
            try:
                ws.apply_orientation(orientation)
            except Exception as e:
                log("errore cambio orientamento:", repr(e))

    def set_sidebar_width(self, width, for_split=False):
        key = "split_sidebar_width" if for_split else "sidebar_width"
        val = clamp_sidebar_width(width) if width is not None else None
        self.config[key] = val
        save_config(self.config)
        for ws in list(self.windows.values()):
            try:
                ws.apply_sidebar_width()
            except Exception as e:
                log("errore larghezza sidebar:", repr(e))

    def schedule_ratio_save(self, ratio):
        self.config["ratio"] = clamp_ratio(ratio)
        if self.save_ratio_source:
            GLib.source_remove(self.save_ratio_source)
        self.save_ratio_source = GLib.timeout_add(400, self._flush_ratio_save)

    def _flush_ratio_save(self):
        self.save_ratio_source = 0
        save_config(self.config)
        return False


_manager = None


def manager():
    global _manager
    if _manager is None:
        _manager = SplitViewManager()
    return _manager


class NautilusSplitViewExtension(GObject.GObject, Nautilus.MenuProvider):
    """Registra la vista divisa (F3) e le azioni contestuali tra pannelli."""

    def __init__(self):
        super().__init__()
        manager()

    def get_file_items(self, files):
        if not files:
            return []
        items = []
        ws = manager().active_window_split()
        is_open = ws is not None and ws.is_open

        # 1. Azione singola cartella: Apri in vista divisa / Apri nell'altro pannello
        if len(files) == 1 and files[0].is_directory():
            uri = files[0].get_uri()
            if uri:
                if is_open:
                    open_item = Nautilus.MenuItem(
                        name="NautilusSplitView::OpenInOtherPane",
                        label=_("open_in_other_pane"),
                        tip=_("open_in_other_pane_tip"),
                        icon="view-dual-symbolic",
                    )
                else:
                    open_item = Nautilus.MenuItem(
                        name="NautilusSplitView::OpenInSplit",
                        label=_("open_in_split"),
                        tip=_("open_in_split_tip"),
                        icon="view-dual-symbolic",
                    )
                open_item.connect("activate", self._on_open_folder_activate, uri)
                items.append(open_item)

        # 2. Copia / Sposta nell'altro pannello quando Split View è aperta
        if is_open:
            src_paths = extract_local_paths(files)
            if src_paths:
                dst_dir = ws.opposite_pane_path(src_paths)
                ok, _reason = validate_pane_transfer(src_paths, dst_dir)
                if ok:
                    folder_label = os.path.basename(os.path.normpath(dst_dir)) or dst_dir
                    copy_item = Nautilus.MenuItem(
                        name="NautilusSplitView::CopyToOtherPane",
                        label=_("copy_to_other_pane"),
                        tip=_("copy_to_other_pane_tip", folder=folder_label),
                        icon="edit-copy-symbolic",
                    )
                    copy_item.connect(
                        "activate",
                        self._on_transfer_activate,
                        src_paths,
                        dst_dir,
                        False,
                    )
                    items.append(copy_item)

                    move_item = Nautilus.MenuItem(
                        name="NautilusSplitView::MoveToOtherPane",
                        label=_("move_to_other_pane"),
                        tip=_("move_to_other_pane_tip", folder=folder_label),
                        icon="send-to-symbolic",
                    )
                    move_item.connect(
                        "activate",
                        self._on_transfer_activate,
                        src_paths,
                        dst_dir,
                        True,
                    )
                    items.append(move_item)

        return items

    def get_background_items(self, _current_folder):
        ws = manager().active_window_split()
        if ws is None or not ws.is_open:
            return []
        if ws.compare_panes_command() is None:
            return []
        item = Nautilus.MenuItem(
            name="NautilusSplitView::ComparePanes",
            label=_("compare_panes"),
            tip=_("compare_panes_tip"),
            icon="edit-find-replace-symbolic",
        )
        item.connect("activate", self._on_compare_panes_activate)
        return [item]

    def _on_open_folder_activate(self, _item, uri):
        ws = manager().active_window_split()
        if ws is not None:
            ws.open_in_other_pane(uri)

    def _on_transfer_activate(self, _item, src_paths, dst_dir, move):
        ws = manager().active_window_split()
        if ws is not None:
            ws.transfer_to_other_pane(src_paths, dst_dir=dst_dir, move=move)

    def _on_compare_panes_activate(self, _item):
        ws = manager().active_window_split()
        if ws is not None:
            ws.compare_panes()
