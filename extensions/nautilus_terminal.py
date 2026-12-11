# Nautilus Terminal — pannello terminale integrato in basso per Nautilus 51,
# sincronizzato bidirezionalmente con la cartella corrente (stile Dolphin).
#
# Come funziona (dettagli e limiti nel README):
# - si aggancia a ogni `NautilusWindow` via `Gio.Application.get_default()`;
# - inserisce un `Gtk.Paned` verticale con un `Vte.Terminal` (GTK4 / Vte 3.91):
#   - modalità "content": solo sotto l'area file (a destra della sidebar);
#   - modalità "full": a tutta larghezza sotto anche alla sidebar (stile Dolphin);
#   la modalità si cambia al volo dal pulsante nella barra del terminale o dal menu
#   contestuale del terminale, senza chiudere la shell attiva;
# - parte sempre chiuso (la shell viene avviata solo alla prima apertura con F4 o
#   dal menu contestuale sullo sfondo);
# - sincronizzazione bidirezionale:
#   - Nautilus -> Terminale: segue `active-slot` e `notify::location` di ogni
#     `NautilusWindowSlot`, inviando `cd` solo se la shell è idle (`tcgetpgrp`);
#   - Terminale -> Nautilus: ascolta `termprop-changed::vte.cwd` (OSC 7) e aggiorna
#     la scheda attiva con l'azione interna `slot.open-location`.
#
# ATTENZIONE: tipi (`NautilusWindow`, `NautilusWindowSlot`, `NautilusFilesView`),
# proprietà (`location`, `active-slot`), azioni (`slot.open-location`) e gerarchia
# dei widget (`AdwTabOverview` -> `AdwOverlaySplitView` -> `AdwToolbarView` ->
# `AdwTabView`) sono interni a Nautilus 51.1, non API pubblica. Ogni accesso è
# difensivo così eventuali cambi in Nautilus 52+ non causano crash.

import json
import os
import re
import shlex
import shutil
import signal
import socket
import sys
import tempfile
import time

import gi

gi.require_version("GObject", "2.0")
gi.require_version("Gio", "2.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Pango", "1.0")
gi.require_version("Vte", "3.91")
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
    Vte,
)

DEBUG = bool(os.environ.get("NT_DEBUG"))

CONFIG_DIR = os.path.join(
    os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"),
    "nautilus-terminal",
)
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")

LAYOUT_CONTENT = "content"  # solo sotto l'area file
LAYOUT_FULL = "full"  # a tutta larghezza (anche sotto la sidebar)
VALID_LAYOUTS = (LAYOUT_CONTENT, LAYOUT_FULL)

DEFAULT_HEIGHT = 240
MIN_PANEL_HEIGHT = 100
MIN_FILES_HEIGHT = 140
SCROLLBACK_LINES = 10000
PUSH_ECHO_WINDOW_SEC = 1.5
SILENT_CD_TRIGGER = b"\x1b[24;8~"  # Ctrl+Alt+Shift+F12 (sequenza privata di sincronizzazione)
SILENT_CD_SUPPORTED_SHELLS = ("bash", "zsh", "fish")

# Flag PCRE2 per Vte.Regex (VTE 3.91)
PCRE2_CASELESS = 0x00000008
PCRE2_MULTILINE = 0x00000400
VTE_REGEX_FLAGS_BASE = getattr(Vte, "REGEX_FLAGS_DEFAULT", 0x40180000) | PCRE2_MULTILINE

# Regex URL per Vte.Regex.new_for_match (O(N), supporta parentesi bilanciate ed esclude punteggiatura finale)
URL_MATCH_PATTERN = (
    r"\b(?:https?|ftp|file)://"
    r"(?:[^\s<>\"'`()\[\]{}\x00-\x1f]+|(?=[(\[{]))"
    r"(?:(?:\([^\s<>\"'`()\x00-\x1f]*\)|\[[^\s<>\"'`\[\]\x00-\x1f]*\]|\{[^\s<>\"'`{}\x00-\x1f]*\})"
    r"[^\s<>\"'`()\[\]{}\x00-\x1f]*)*"
    r"(?<![.,;:!?'\"`>])"
)
_URL_TRAILING_ALWAYS = ".,;:!?'\"`>"
_URL_CLOSING_PAIRS = {")": "(", "]": "[", "}": "{"}

# Palette Adwaita / GNOME Console (dark e light)
PALETTE_DARK = (
    "#1e1e1e",  # background
    "#ffffff",  # foreground
    [
        "#241f31", "#c01c28", "#2ec27e", "#f5c211",
        "#1e78e4", "#9841bb", "#0ab9dc", "#c0bfbc",
        "#5e5c64", "#ed333b", "#57e389", "#f8e45c",
        "#51a1ff", "#c061cb", "#4fd2fd", "#f6f5f4",
    ],
)
PALETTE_LIGHT = (
    "#ffffff",  # background
    "#1e1e1e",  # foreground
    [
        "#241f31", "#c01c28", "#26a269", "#a2734c",
        "#12488b", "#a347ba", "#2aa1b3", "#5e5c64",
        "#77767b", "#e01b24", "#2ec27e", "#e5a50a",
        "#3584e4", "#c061cb", "#33c7de", "#9a9996",
    ],
)

PANEL_CSS = """
.nt-panel {
    border-top: 1px solid alpha(currentColor, 0.14);
}
.nt-header {
    padding: 2px 6px 2px 10px;
    min-height: 28px;
    border-bottom: 1px solid alpha(currentColor, 0.08);
}
.nt-header button {
    min-height: 24px;
    min-width: 24px;
    padding: 2px 4px;
}
.nt-path-label {
    font-size: 0.85em;
}
.nt-terminal-wrap {
    padding: 4px 0 0 6px;
}
.nt-tab {
    border-radius: 6px;
    padding: 0 2px;
    background-color: alpha(currentColor, 0.05);
}
.nt-tab.nt-tab-active {
    background-color: alpha(@accent_bg_color, 0.18);
}
.nt-tab-btn {
    min-height: 22px;
    min-width: 0;
    padding: 1px 6px;
    font-size: 0.84em;
}
.nt-tab.nt-tab-active .nt-tab-btn {
    font-weight: 600;
}
.nt-tab-close {
    min-height: 18px;
    min-width: 18px;
    padding: 0 2px;
    opacity: 0.65;
}
.nt-tab-close:hover {
    opacity: 1.0;
}
.nt-search-bar {
    padding: 3px 6px 3px 10px;
    border-bottom: 1px solid alpha(currentColor, 0.08);
}
.nt-search-bar entry {
    min-height: 26px;
    font-size: 0.9em;
}
.nt-search-bar button,
.nt-search-bar togglebutton {
    min-height: 24px;
    min-width: 24px;
    padding: 1px 6px;
    font-size: 0.85em;
}
"""


TRANSLATIONS = {
    "en": {
        "terminal": "Terminal",
        "close_tooltip": "Close terminal (F4)",
        "copy": "Copy",
        "paste": "Paste",
        "select_all": "Select All",
        "clear": "Clear",
        "limit_content": "Restrict under file view",
        "expand_full": "Expand to full width",
        "close_terminal": "Close Terminal",
        "menu_show": "Terminal Panel",
        "menu_hide": "Terminal Panel",
        "menu_tip": "Show or hide the embedded terminal panel (F4)",
        "pin_folder_tip": "Always show in this folder and subfolders",
        "unpin_folder_tip": "Auto-open enabled for “{name}” (click to disable)",
        "smart_copy_paste": "Copy/Paste with Ctrl+C / Ctrl+V",
        "silent_cd": "Hide automatic cd commands",
        "maximize": "Maximize terminal",
        "maximize_tip": "Maximize terminal (Shift+F4)",
        "restore_size": "Restore terminal size",
        "restore_size_tip": "Restore terminal size (Shift+F4)",
        "new_tab": "New Terminal Tab",
        "new_tab_tip": "New terminal tab (Ctrl+Shift+T)",
        "close_tab": "Close Terminal Tab",
        "find": "Find…",
        "search_placeholder": "Find in terminal…",
        "search_match_case": "Match case",
        "search_regex": "Regular expression",
        "search_prev": "Previous match (Enter)",
        "search_next": "Next match (Shift+Enter)",
        "search_close": "Close search (Esc)",
        "open_link": "Open Link",
        "copy_link": "Copy Link",
    },
    "it": {
        "terminal": "Terminale",
        "close_tooltip": "Chiudi terminale (F4)",
        "copy": "Copia",
        "paste": "Incolla",
        "select_all": "Seleziona tutto",
        "clear": "Pulisci",
        "limit_content": "Limita sotto l'area file",
        "expand_full": "Espandi a tutta larghezza",
        "close_terminal": "Chiudi terminale",
        "menu_show": "Pannello terminale",
        "menu_hide": "Pannello terminale",
        "menu_tip": "Apri o chiudi il terminale integrato (F4)",
        "pin_folder_tip": "Mostra sempre in questa cartella e sottocartelle",
        "unpin_folder_tip": "Apertura automatica attiva per «{name}» (clic per disattivare)",
        "smart_copy_paste": "Copia/Incolla con Ctrl+C / Ctrl+V",
        "silent_cd": "Nascondi i comandi cd automatici",
        "maximize": "Massimizza terminale",
        "maximize_tip": "Massimizza terminale (Shift+F4)",
        "restore_size": "Ripristina dimensione terminale",
        "restore_size_tip": "Ripristina dimensione terminale (Shift+F4)",
        "new_tab": "Nuova scheda terminale",
        "new_tab_tip": "Nuova scheda terminale (Ctrl+Shift+T)",
        "close_tab": "Chiudi scheda terminale",
        "find": "Trova…",
        "search_placeholder": "Cerca nel terminale…",
        "search_match_case": "Distingui maiuscole/minuscole",
        "search_regex": "Espressione regolare",
        "search_prev": "Occorrenza precedente (Invio)",
        "search_next": "Occorrenza successiva (Shift+Invio)",
        "search_close": "Chiudi ricerca (Esc)",
        "open_link": "Apri collegamento",
        "copy_link": "Copia collegamento",
    },
    "fr": {
        "terminal": "Terminal",
        "close_tooltip": "Fermer le terminal (F4)",
        "copy": "Copier",
        "paste": "Coller",
        "select_all": "Tout sélectionner",
        "clear": "Effacer",
        "limit_content": "Limiter sous la zone de fichiers",
        "expand_full": "Étendre sur toute la largeur",
        "close_terminal": "Fermer le terminal",
        "menu_show": "Panneau terminal",
        "menu_hide": "Panneau terminal",
        "menu_tip": "Afficher ou masquer le panneau terminal intégré (F4)",
        "pin_folder_tip": "Toujours afficher dans ce dossier et ses sous-dossiers",
        "unpin_folder_tip": "Ouverture automatique activée pour « {name} » (cliquer pour désactiver)",
        "smart_copy_paste": "Copier/Coller avec Ctrl+C / Ctrl+V",
        "silent_cd": "Masquer les commandes cd automatiques",
        "maximize": "Agrandir le terminal",
        "maximize_tip": "Agrandir le terminal (Maj+F4)",
        "restore_size": "Restaurer la taille du terminal",
        "restore_size_tip": "Restaurer la taille du terminal (Maj+F4)",
        "new_tab": "Nouvel onglet de terminal",
        "new_tab_tip": "Nouvel onglet de terminal (Ctrl+Maj+T)",
        "close_tab": "Fermer l’onglet de terminal",
        "find": "Rechercher…",
        "search_placeholder": "Rechercher dans le terminal…",
        "search_match_case": "Respecter la casse",
        "search_regex": "Expression régulière",
        "search_prev": "Occurrence précédente (Entrée)",
        "search_next": "Occurrence suivante (Maj+Entrée)",
        "search_close": "Fermer la recherche (Échap)",
        "open_link": "Ouvrir le lien",
        "copy_link": "Copier le lien",
    },
    "de": {
        "terminal": "Terminal",
        "close_tooltip": "Terminal schließen (F4)",
        "copy": "Kopieren",
        "paste": "Einfügen",
        "select_all": "Alles auswählen",
        "clear": "Leeren",
        "limit_content": "Auf Dateibereich beschränken",
        "expand_full": "Auf volle Breite erweitern",
        "close_terminal": "Terminal schließen",
        "menu_show": "Terminal-Leiste",
        "menu_hide": "Terminal-Leiste",
        "menu_tip": "Integriertes Terminal anzeigen oder ausblenden (F4)",
        "pin_folder_tip": "In diesem Ordner und Unterordnern immer anzeigen",
        "unpin_folder_tip": "Automatisch geöffnet für „{name}“ (Klick zum Deaktivieren)",
        "smart_copy_paste": "Kopieren/Einfügen mit Strg+C / Strg+V",
        "silent_cd": "Automatische cd-Befehle ausblenden",
        "maximize": "Terminal maximieren",
        "maximize_tip": "Terminal maximieren (Umschalt+F4)",
        "restore_size": "Terminalgröße wiederherstellen",
        "restore_size_tip": "Terminalgröße wiederherstellen (Umschalt+F4)",
        "new_tab": "Neuer Terminal-Tab",
        "new_tab_tip": "Neuer Terminal-Tab (Strg+Umschalt+T)",
        "close_tab": "Terminal-Tab schließen",
        "find": "Suchen…",
        "search_placeholder": "Im Terminal suchen…",
        "search_match_case": "Groß-/Kleinschreibung beachten",
        "search_regex": "Regulärer Ausdruck",
        "search_prev": "Vorheriger Treffer (Eingabe)",
        "search_next": "Nächster Treffer (Umschalt+Eingabe)",
        "search_close": "Suche schließen (Esc)",
        "open_link": "Link öffnen",
        "copy_link": "Link kopieren",
    },
    "es": {
        "terminal": "Terminal",
        "close_tooltip": "Cerrar terminal (F4)",
        "copy": "Copiar",
        "paste": "Pegar",
        "select_all": "Seleccionar todo",
        "clear": "Limpiar",
        "limit_content": "Limitar bajo el área de archivos",
        "expand_full": "Expandir a todo el ancho",
        "close_terminal": "Cerrar terminal",
        "menu_show": "Panel de terminal",
        "menu_hide": "Panel de terminal",
        "menu_tip": "Mostrar u ocultar el panel de terminal integrado (F4)",
        "pin_folder_tip": "Mostrar siempre en esta carpeta y subcarpetas",
        "unpin_folder_tip": "Apertura automática activa para «{name}» (clic para desactivar)",
        "smart_copy_paste": "Copiar/Pegar con Ctrl+C / Ctrl+V",
        "silent_cd": "Ocultar comandos cd automáticos",
        "maximize": "Maximizar terminal",
        "maximize_tip": "Maximizar terminal (Mayús+F4)",
        "restore_size": "Restaurar tamaño del terminal",
        "restore_size_tip": "Restaurar tamaño del terminal (Mayús+F4)",
        "new_tab": "Nueva pestaña de terminal",
        "new_tab_tip": "Nueva pestaña de terminal (Ctrl+Mayús+T)",
        "close_tab": "Cerrar pestaña de terminal",
        "find": "Buscar…",
        "search_placeholder": "Buscar en el terminal…",
        "search_match_case": "Coincidir mayúsculas y minúsculas",
        "search_regex": "Expresión regular",
        "search_prev": "Coincidencia anterior (Intro)",
        "search_next": "Coincidencia siguiente (Mayús+Intro)",
        "search_close": "Cerrar búsqueda (Esc)",
        "open_link": "Abrir enlace",
        "copy_link": "Copiar enlace",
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
        print("[nautilus-terminal]", *args, file=sys.stderr, flush=True)


# --- logica pura (testabile senza Nautilus) -------------------------------------------


def local_hostnames():
    """Insieme di nomi host che indicano la macchina locale nelle URI OSC 7."""
    hosts = {None, "", "localhost"}
    try:
        hn = socket.gethostname()
        if hn:
            hosts.add(hn)
            hosts.add(hn.split(".", 1)[0])
    except OSError:
        pass
    try:
        fqdn = socket.getfqdn()
        if fqdn:
            hosts.add(fqdn)
            hosts.add(fqdn.split(".", 1)[0])
    except OSError:
        pass
    return hosts


def norm_path(path):
    """Normalizza un percorso locale per confronti affidabili (risolvendo symlink)."""
    if not path:
        return None
    try:
        return os.path.realpath(path)
    except OSError:
        return os.path.normpath(path)


def local_path_from_term_uri(uri, allowed_hosts=None):
    """Estrae un percorso locale da una URI `file://...` emessa dal terminale (OSC 7).
    Restituisce None se la URI è remota (es. sessione SSH) o non valida."""
    if not uri or not uri.startswith("file://"):
        return None
    try:
        path, host = GLib.filename_from_uri(uri)
    except GLib.Error:
        return None
    if allowed_hosts is None:
        allowed_hosts = local_hostnames()
    if host not in allowed_hosts:
        return None
    return path


def gfile_to_local_path(gfile):
    """Restituisce il percorso locale di un `Gio.File` (inclusi mount GVFS),
    oppure None per posizioni virtuali (cestino, recenti, ricerca…)."""
    if gfile is None:
        return None
    try:
        path = gfile.get_path()
    except Exception:
        return None
    if not path or not os.path.isdir(path):
        return None
    return path


def build_cd_command(path):
    """Comando inviato alla shell per cambiare directory:
    - Ctrl+E + Ctrl+U pulisce silenziosamente eventuale testo non inviato;
    - lo spazio iniziale evita di sporcare la cronologia se HISTCONTROL=ignorespace/ignoreboth;
    - `--` + `shlex.quote` gestisce spazi, virgolette e nomi che iniziano con `-`."""
    return f"\x05\x15 cd -- {shlex.quote(path)}\n".encode("utf-8")


def build_search_pattern(query, use_regex=False):
    """Costruisce il pattern PCRE2 per la ricerca nello scrollback.
    Escapa il testo letterale quando `use_regex=False`; restituisce None se vuoto."""
    if not query:
        return None
    if use_regex:
        return query
    return re.escape(query)


def clean_matched_url(url):
    """Rimuove punteggiatura finale e parentesi non bilanciate da un URL trovato nel terminale."""
    if not url:
        return url
    cleaned = url.strip()
    while cleaned:
        last = cleaned[-1]
        if last in _URL_TRAILING_ALWAYS:
            cleaned = cleaned[:-1]
        elif last in _URL_CLOSING_PAIRS:
            opener = _URL_CLOSING_PAIRS[last]
            if cleaned.count(last) > cleaned.count(opener):
                cleaned = cleaned[:-1]
            else:
                break
        else:
            break
    return cleaned


def compile_vte_search_regex(query, match_case=False, use_regex=False):
    """Compila un `Vte.Regex` per la ricerca. Restituisce `(regex, is_error)`."""
    pattern = build_search_pattern(query, use_regex=use_regex)
    if pattern is None:
        return None, False
    flags = VTE_REGEX_FLAGS_BASE
    if not match_case:
        flags |= PCRE2_CASELESS
    try:
        return Vte.Regex.new_for_search(pattern, -1, flags), False
    except GLib.Error:
        return None, True


def open_url(url):
    """Apre un URL con l'applicazione predefinita del sistema."""
    if not url:
        return False
    try:
        Gio.AppInfo.launch_default_for_uri(url, None)
        return True
    except Exception as e:
        log("impossibile aprire URL:", url, repr(e))
        return False


def format_display_path(path, home=None, lang=None):
    """Formatta un percorso per l'intestazione del pannello sostituendo $HOME con `~`."""
    if not path:
        return _("terminal", lang=lang)
    if home is None:
        home = os.path.expanduser("~")
    if home and (path == home or path.startswith(home + os.sep)):
        return "~" + path[len(home):]
    return path


def format_tab_label(path, home=None, lang=None):
    """Etichetta breve per una linguetta del terminale (nome cartella, `~` o `/`)."""
    if not path:
        return _("terminal", lang=lang)
    if home is None:
        home = os.path.expanduser("~")
    norm = os.path.normpath(path)
    norm_home = os.path.normpath(home) if home else ""
    if norm_home and norm == norm_home:
        return "~"
    if norm == os.sep:
        return "/"
    return os.path.basename(norm) or norm


def clamp_panel_height(desired, total_height):
    """Limita l'altezza del pannello a un intervallo sensato rispetto alla finestra."""
    if total_height <= 0:
        return max(MIN_PANEL_HEIGHT, int(desired))
    max_height = max(MIN_PANEL_HEIGHT, total_height - MIN_FILES_HEIGHT)
    return max(MIN_PANEL_HEIGHT, min(int(desired), max_height))


def match_auto_folder(path, auto_folders):
    """Restituisce il percorso più specifico in `auto_folders` che contiene `path`
    (incluso se coincide), oppure None."""
    target = norm_path(path)
    if not target or not auto_folders:
        return None
    best = None
    for folder in auto_folders:
        nf = norm_path(folder)
        if not nf:
            continue
        if target == nf or nf == os.sep or target.startswith(nf.rstrip(os.sep) + os.sep):
            if best is None or len(nf) > len(best):
                best = nf
    return best


def load_config(path=CONFIG_PATH):
    """Legge la configurazione salvata, con fallback sicuri."""
    cfg = {
        "layout": LAYOUT_CONTENT,
        "height": DEFAULT_HEIGHT,
        "visible": False,
        "auto_folders": [],
        "smart_copy_paste": False,
        "silent_cd": True,
    }
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            if raw.get("layout") in VALID_LAYOUTS:
                cfg["layout"] = raw["layout"]
            height = raw.get("height")
            if isinstance(height, (int, float)) and height >= MIN_PANEL_HEIGHT:
                cfg["height"] = int(height)
            if isinstance(raw.get("visible"), bool):
                cfg["visible"] = raw["visible"]
            if isinstance(raw.get("smart_copy_paste"), bool):
                cfg["smart_copy_paste"] = raw["smart_copy_paste"]
            if isinstance(raw.get("silent_cd"), bool):
                cfg["silent_cd"] = raw["silent_cd"]
            raw_folders = raw.get("auto_folders")
            if isinstance(raw_folders, list):
                seen = set()
                folders = []
                for item in raw_folders:
                    if isinstance(item, str) and item.strip():
                        nf = norm_path(item.strip())
                        if nf and nf not in seen:
                            seen.add(nf)
                            folders.append(nf)
                cfg["auto_folders"] = folders
    except (OSError, ValueError):
        pass
    return cfg


def save_config(cfg, path=CONFIG_PATH):
    """Salva la configurazione in modo atomico."""
    try:
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "layout": cfg.get("layout", LAYOUT_CONTENT),
                    "height": int(cfg.get("height", DEFAULT_HEIGHT)),
                    "visible": bool(cfg.get("visible", False)),
                    "auto_folders": list(cfg.get("auto_folders") or []),
                    "smart_copy_paste": bool(cfg.get("smart_copy_paste", False)),
                    "silent_cd": bool(cfg.get("silent_cd", True)),
                },
                f,
                indent=2,
            )
            f.write("\n")
        os.replace(tmp, path)
    except OSError as e:
        log("impossibile salvare config:", repr(e))


def detect_shell():
    """Shell dell'utente con fallback sicuro."""
    shell = os.environ.get("SHELL")
    if shell and os.path.isfile(shell) and os.access(shell, os.X_OK):
        return shell
    for candidate in ("/bin/bash", "/usr/bin/bash", "/bin/sh"):
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return "/bin/sh"


# --- hook silenzioso per `cd` senza echo in bash / zsh / fish -------------------------

BASH_SILENT_RC = r"""
[ -r /etc/bash.bashrc ] && . /etc/bash.bashrc
[ -r "$HOME/.bashrc" ] && . "$HOME/.bashrc"

if [ "${NAUTILUS_TERMINAL_ORIG_XDG_DATA_DIRS+x}" = "x" ]; then
    if [ -n "$NAUTILUS_TERMINAL_ORIG_XDG_DATA_DIRS" ]; then
        export XDG_DATA_DIRS="$NAUTILUS_TERMINAL_ORIG_XDG_DATA_DIRS"
    else
        unset XDG_DATA_DIRS
    fi
    unset NAUTILUS_TERMINAL_ORIG_XDG_DATA_DIRS
fi

case "$-" in
    *i*)
        __nt_saved_line=""
        __nt_saved_point=0
        __nt_pending_restore=0

        __nt_sync_cd() {
            local __nt_dir=""
            __nt_saved_line="$READLINE_LINE"
            __nt_saved_point="$READLINE_POINT"
            __nt_pending_restore=1
            READLINE_LINE=""
            READLINE_POINT=0
            if [ -r "$NAUTILUS_TERMINAL_CD_FILE" ]; then
                IFS= read -r __nt_dir < "$NAUTILUS_TERMINAL_CD_FILE" || true
                if [ -n "$__nt_dir" ]; then
                    builtin cd -- "$__nt_dir" 2>/dev/null || true
                fi
            fi
        }

        __nt_restore_line() {
            if [ "$__nt_pending_restore" = "1" ]; then
                __nt_pending_restore=0
                READLINE_LINE="$__nt_saved_line"
                READLINE_POINT="$__nt_saved_point"
                __nt_saved_line=""
            fi
        }

        __nt_prompt_fixup() {
            local __nt_rc=$?
            if [ "$__nt_pending_restore" = "1" ]; then
                printf '\033[1A\033[2K\r'
            fi
            return "$__nt_rc"
        }

        if [[ "$(declare -p PROMPT_COMMAND 2>/dev/null)" == "declare -a"* ]]; then
            PROMPT_COMMAND+=(__nt_prompt_fixup)
        elif [ -n "${PROMPT_COMMAND:-}" ]; then
            PROMPT_COMMAND="${PROMPT_COMMAND}; __nt_prompt_fixup"
        else
            PROMPT_COMMAND="__nt_prompt_fixup"
        fi

        for __nt_km in emacs vi-insert vi-command; do
            bind -m "$__nt_km" -x '"\030\036":__nt_sync_cd' 2>/dev/null || true
            bind -m "$__nt_km" -x '"\030\037":__nt_restore_line' 2>/dev/null || true
            bind -m "$__nt_km" '"\e[24;8~":"\030\036\r\030\037"' 2>/dev/null || true
        done
        unset __nt_km

        if [ -n "${NAUTILUS_TERMINAL_READY_FILE:-}" ]; then
            printf 'bash\n' > "$NAUTILUS_TERMINAL_READY_FILE"
        fi
        ;;
esac
"""

FISH_SILENT_CONF = r"""
if set -q NAUTILUS_TERMINAL_ORIG_XDG_DATA_DIRS
    if test -n "$NAUTILUS_TERMINAL_ORIG_XDG_DATA_DIRS"
        set -gx XDG_DATA_DIRS "$NAUTILUS_TERMINAL_ORIG_XDG_DATA_DIRS"
    else
        set -e XDG_DATA_DIRS
    end
    set -e NAUTILUS_TERMINAL_ORIG_XDG_DATA_DIRS
end

status is-interactive; or return

if set -q NAUTILUS_TERMINAL_CD_FILE
    function __nt_sync_cd
        if test -r "$NAUTILUS_TERMINAL_CD_FILE"
            set -l __nt_dir (string collect < "$NAUTILUS_TERMINAL_CD_FILE")
            set __nt_dir (string trim --right --chars=\n -- "$__nt_dir")
            if test -n "$__nt_dir"
                builtin cd -- "$__nt_dir" 2>/dev/null
                if functions -q __vte_osc7
                    __vte_osc7
                else
                    set -l __nt_host (hostname 2>/dev/null)
                    set -l __nt_enc (string escape --style=url -- "$PWD")
                    printf "\e]7;file://%s%s\a" "$__nt_host" "$__nt_enc"
                end
            end
        end
        commandline -f repaint
    end

    function __nt_install_bindings --on-event fish_prompt
        # Fish 4 usa 'ctrl-alt-shift-f12', Fish 3 usa '\e\[24\;8~'
        bind ctrl-alt-shift-f12 __nt_sync_cd 2>/dev/null
        bind \e\[24\;8~ __nt_sync_cd 2>/dev/null
        for __nt_m in default insert visual
            bind -M $__nt_m ctrl-alt-shift-f12 __nt_sync_cd 2>/dev/null
            bind -M $__nt_m \e\[24\;8~ __nt_sync_cd 2>/dev/null
        end
        if set -q NAUTILUS_TERMINAL_READY_FILE
            echo fish > "$NAUTILUS_TERMINAL_READY_FILE"
        end
        functions -e __nt_install_bindings
    end
end
"""

ZSH_SILENT_ENV = r"""
if [[ -r "${NAUTILUS_TERMINAL_ORIG_ZDOTDIR:-$HOME}/.zshenv" ]]; then
    source "${NAUTILUS_TERMINAL_ORIG_ZDOTDIR:-$HOME}/.zshenv"
fi
"""

ZSH_SILENT_RC = r"""
if [[ -n "${NAUTILUS_TERMINAL_ORIG_ZDOTDIR+x}" ]]; then
    if [[ -n "$NAUTILUS_TERMINAL_ORIG_ZDOTDIR" ]]; then
        export ZDOTDIR="$NAUTILUS_TERMINAL_ORIG_ZDOTDIR"
    else
        unset ZDOTDIR
    fi
    unset NAUTILUS_TERMINAL_ORIG_ZDOTDIR
fi
if [[ -n "${NAUTILUS_TERMINAL_ORIG_XDG_DATA_DIRS+x}" ]]; then
    if [[ -n "$NAUTILUS_TERMINAL_ORIG_XDG_DATA_DIRS" ]]; then
        export XDG_DATA_DIRS="$NAUTILUS_TERMINAL_ORIG_XDG_DATA_DIRS"
    else
        unset XDG_DATA_DIRS
    fi
    unset NAUTILUS_TERMINAL_ORIG_XDG_DATA_DIRS
fi
if [[ -r "${ZDOTDIR:-$HOME}/.zshrc" ]]; then
    source "${ZDOTDIR:-$HOME}/.zshrc"
fi
if [[ -o interactive ]] && [[ -n "${NAUTILUS_TERMINAL_CD_FILE:-}" ]]; then
    __nt_sync_cd() {
        local __nt_dir=""
        if [[ -r "$NAUTILUS_TERMINAL_CD_FILE" ]]; then
            IFS= read -r __nt_dir < "$NAUTILUS_TERMINAL_CD_FILE" || true
            if [[ -n "$__nt_dir" ]]; then
                builtin cd -q -- "$__nt_dir" 2>/dev/null || true
                local __nt_fn
                for __nt_fn in "${precmd_functions[@]}"; do
                    "$__nt_fn" 2>/dev/null || true
                done
                if (( ! ${+functions[__vte_osc7]} )); then
                    printf '\033]7;file://%s%s\007' "${HOST:-}" "$PWD"
                fi
            fi
        fi
        zle reset-prompt
    }
    zle -N __nt_sync_cd
    bindkey -M emacs '\e[24;8~' __nt_sync_cd 2>/dev/null || true
    bindkey -M viins '\e[24;8~' __nt_sync_cd 2>/dev/null || true
    bindkey -M vicmd '\e[24;8~' __nt_sync_cd 2>/dev/null || true
    if [[ -n "${NAUTILUS_TERMINAL_READY_FILE:-}" ]]; then
        print -r -- zsh > "$NAUTILUS_TERMINAL_READY_FILE"
    fi
fi
"""


def _runtime_tmp_base():
    rt = os.environ.get("XDG_RUNTIME_DIR")
    if rt and os.path.isdir(rt) and os.access(rt, os.W_OK):
        return rt
    return tempfile.gettempdir()


def prepare_silent_shell_launch(shell, base_env=None, runtime_base=None):
    """Prepara argv, envv e directory temporanea per la sincronizzazione `cd` silenziosa
    senza modificare i file di configurazione dell'utente.
    Restituisce `(argv, envv, state_dict)` oppure `([shell], None, None)` se la shell
    non è supportata o la creazione dei file fallisce."""
    shell_name = os.path.basename(shell or "")
    if shell_name not in SILENT_CD_SUPPORTED_SHELLS:
        return ([shell], None, None)

    try:
        base = runtime_base or _runtime_tmp_base()
        tmp_dir = tempfile.mkdtemp(prefix="nautilus-terminal-", dir=base)
        os.chmod(tmp_dir, 0o700)
        cd_file = os.path.join(tmp_dir, "target")
        ready_file = os.path.join(tmp_dir, "ready")

        # Installa sempre anche il conf.d di fish (via XDG_DATA_DIRS) così funziona
        # sia se SHELL=fish sia se ~/.bashrc lancia `exec fish`.
        fish_dir = os.path.join(tmp_dir, "fish", "vendor_conf.d")
        os.makedirs(fish_dir, exist_ok=True)
        with open(os.path.join(fish_dir, "nautilus_terminal.fish"), "w", encoding="utf-8") as f:
            f.write(FISH_SILENT_CONF)

        env_map = dict(os.environ if base_env is None else base_env)
        if env_map.get("TERM") in ("", "dumb"):
            env_map.pop("TERM", None)

        orig_xdg_data = env_map.get("XDG_DATA_DIRS", "")
        base_xdg_data = orig_xdg_data or "/usr/local/share:/usr/share"
        env_map["XDG_DATA_DIRS"] = f"{tmp_dir}:{base_xdg_data}"
        env_map["NAUTILUS_TERMINAL_ORIG_XDG_DATA_DIRS"] = orig_xdg_data
        env_map["NAUTILUS_TERMINAL_CD_FILE"] = cd_file
        env_map["NAUTILUS_TERMINAL_READY_FILE"] = ready_file

        if shell_name == "bash":
            rc_path = os.path.join(tmp_dir, "rc.bash")
            with open(rc_path, "w", encoding="utf-8") as f:
                f.write(BASH_SILENT_RC)
            argv = [shell, "--rcfile", rc_path]
        elif shell_name == "zsh":
            zsh_dir = os.path.join(tmp_dir, "zsh")
            os.makedirs(zsh_dir, exist_ok=True)
            with open(os.path.join(zsh_dir, ".zshenv"), "w", encoding="utf-8") as f:
                f.write(ZSH_SILENT_ENV)
            with open(os.path.join(zsh_dir, ".zshrc"), "w", encoding="utf-8") as f:
                f.write(ZSH_SILENT_RC)
            env_map["NAUTILUS_TERMINAL_ORIG_ZDOTDIR"] = env_map.get("ZDOTDIR", "")
            env_map["ZDOTDIR"] = zsh_dir
            argv = [shell]
        else:  # fish
            argv = [shell]

        envv = [f"{k}={v}" for k, v in env_map.items()]
        return (
            argv,
            envv,
            {"dir": tmp_dir, "cd_file": cd_file, "ready_file": ready_file},
        )
    except OSError as e:
        log("impossibile preparare hook silent_cd:", repr(e))
        return ([shell], None, None)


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


def find_layout_anchors(window):
    """Trova i contenitori interni di `NautilusWindow` senza scendere dentro le schede.
    Restituisce (tab_overview, split_view, content_toolbar_view, tab_view) o None."""
    tab_overview = None
    split_view = None
    tab_view = None

    stack = [window]
    while stack:
        w = stack.pop()
        if isinstance(w, Adw.TabOverview) and tab_overview is None:
            tab_overview = w
        elif isinstance(w, Adw.OverlaySplitView) and split_view is None:
            split_view = w
        elif isinstance(w, Adw.TabView) and tab_view is None:
            tab_view = w
            continue  # non scendere dentro le viste file
        child = w.get_first_child()
        while child is not None:
            stack.append(child)
            child = child.get_next_sibling()

    if tab_view is None:
        return None

    content_toolbar_view = None
    parent = tab_view.get_parent()
    while parent is not None and parent is not window:
        if isinstance(parent, Adw.ToolbarView):
            content_toolbar_view = parent
            break
        parent = parent.get_parent()

    if content_toolbar_view is None:
        return None

    return (tab_overview, split_view, content_toolbar_view, tab_view)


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


def slot_location(slot):
    if slot is None:
        return None
    try:
        return slot.get_property("location")
    except TypeError:
        return None


def active_slot_of(win):
    try:
        return win.get_property("active-slot")
    except TypeError:
        return None


def rgba(hex_color):
    c = Gdk.RGBA()
    c.parse(hex_color)
    return c


# --- sessione singolo tab del terminale -----------------------------------------------


class TerminalSession:
    """Singola scheda terminale (`Vte.Terminal` + ciclo di vita shell) dentro `WindowTerminal`."""

    def __init__(self, owner):
        self.owner = owner
        self.shell_pid = None
        self.spawning = False
        self.silent_state = None
        self.current_term_dir = None
        self.pending_dir = None
        self.recent_pushed_dirs = {}  # norm_path -> monotonic ts
        self.url_match_tag = -1
        self.context_url = None
        self.destroyed = False

        self.terminal = Vte.Terminal()
        self.terminal.set_scrollback_lines(SCROLLBACK_LINES)
        self.terminal.set_scroll_on_output(False)
        self.terminal.set_scroll_on_keystroke(True)
        self.terminal.set_mouse_autohide(True)
        self.terminal.set_hexpand(True)
        self.terminal.set_vexpand(True)
        if hasattr(self.terminal, "set_allow_hyperlink"):
            self.terminal.set_allow_hyperlink(True)
        if hasattr(self.terminal, "search_set_wrap_around"):
            self.terminal.search_set_wrap_around(True)
        self._setup_url_matching()
        self.terminal.connect("child-exited", self._on_child_exited)

        # Ctrl+Click sinistro apre URL (OSC 8 o regex); clic destro aggiorna voce Apri/Copia link
        left_click = Gtk.GestureClick()
        left_click.set_button(1)
        left_click.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        left_click.connect("pressed", self._on_left_click)
        self.terminal.add_controller(left_click)

        right_click = Gtk.GestureClick()
        right_click.set_button(3)
        right_click.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        right_click.connect("pressed", self._on_right_click)
        self.terminal.add_controller(right_click)

        # Drag & drop di file/cartelle da Nautilus nel terminale (inserisce i percorsi quotati)
        drop_target = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)
        drop_target.connect("drop", self._on_drop)
        self.terminal.add_controller(drop_target)

        # Segnale directory corrente: termprop moderno su Vte 0.78+, fallback legacy
        if hasattr(Vte, "TERMPROP_CURRENT_DIRECTORY_URI"):
            self.terminal.connect(
                f"termprop-changed::{Vte.TERMPROP_CURRENT_DIRECTORY_URI}",
                self._on_dir_changed,
            )
        else:
            self.terminal.connect(
                "current-directory-uri-changed",
                self._on_dir_changed,
            )

        # Scorciatoie standard del terminale (Copia/Incolla/Zoom/Tab)
        key_ctrl = Gtk.EventControllerKey()
        key_ctrl.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        key_ctrl.connect("key-pressed", self._on_key_pressed)
        self.terminal.add_controller(key_ctrl)

        self._setup_actions()

        self.scrolled = Gtk.ScrolledWindow()
        self.scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.scrolled.set_hexpand(True)
        self.scrolled.set_vexpand(True)
        self.scrolled.set_child(self.terminal)

    def _setup_url_matching(self):
        try:
            regex = Vte.Regex.new_for_match(
                URL_MATCH_PATTERN,
                -1,
                VTE_REGEX_FLAGS_BASE | PCRE2_CASELESS,
            )
            self.url_match_tag = self.terminal.match_add_regex(regex, 0)
            if self.url_match_tag >= 0 and hasattr(self.terminal, "match_set_cursor_name"):
                self.terminal.match_set_cursor_name(self.url_match_tag, "pointer")
        except Exception as e:
            self.url_match_tag = -1
            log("impossibile registrare regex URL:", repr(e))

    def url_at(self, x, y):
        """Restituisce l'URL sotto le coordinate (x, y) del widget (OSC 8 o regex), oppure None."""
        if self.destroyed:
            return None
        try:
            if hasattr(self.terminal, "check_hyperlink_at"):
                hyperlink = self.terminal.check_hyperlink_at(float(x), float(y))
                if hyperlink:
                    cleaned_hl = hyperlink.strip()
                    if cleaned_hl:
                        return cleaned_hl
        except Exception as e:
            log("errore check_hyperlink_at:", repr(e))
        try:
            if hasattr(self.terminal, "check_match_at"):
                res = self.terminal.check_match_at(float(x), float(y))
                match_str = res[0] if isinstance(res, tuple) else res
                if match_str:
                    cleaned = clean_matched_url(match_str)
                    if cleaned:
                        return cleaned
        except Exception as e:
            log("errore check_match_at:", repr(e))
        return None

    def handle_ctrl_click(self, x, y, state):
        """Apre l'URL sotto (x, y) se Ctrl è premuto. Restituisce True se gestito."""
        mods = state & Gtk.accelerator_get_default_mod_mask()
        if mods != Gdk.ModifierType.CONTROL_MASK:
            return False
        url = self.url_at(x, y)
        if not url:
            return False
        open_url(url)
        return True

    def _on_left_click(self, gesture, n_press, x, y):
        if n_press != 1:
            return
        event = gesture.get_current_event()
        state = event.get_modifier_state() if event is not None else Gdk.ModifierType(0)
        if self.handle_ctrl_click(x, y, state):
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)

    def _on_right_click(self, _gesture, _n_press, x, y):
        url = self.url_at(x, y)
        if url != self.context_url:
            self.context_url = url
            self.rebuild_context_menu()

    def open_context_link(self):
        if self.context_url:
            open_url(self.context_url)

    def copy_context_link(self):
        if self.context_url:
            try:
                self.terminal.get_clipboard().set(self.context_url)
            except Exception as e:
                log("impossibile copiare link:", repr(e))

    def _setup_actions(self):
        group = Gio.SimpleActionGroup()

        open_link_action = Gio.SimpleAction.new("open-link", None)
        open_link_action.connect("activate", lambda *_: self.open_context_link())
        group.add_action(open_link_action)

        copy_link_action = Gio.SimpleAction.new("copy-link", None)
        copy_link_action.connect("activate", lambda *_: self.copy_context_link())
        group.add_action(copy_link_action)

        self.copy_action = Gio.SimpleAction.new("copy", None)
        self.copy_action.set_enabled(False)
        self.copy_action.connect("activate", lambda *_: self.copy_selection())
        group.add_action(self.copy_action)

        paste_action = Gio.SimpleAction.new("paste", None)
        paste_action.connect("activate", lambda *_: self.terminal.paste_clipboard())
        group.add_action(paste_action)

        select_all_action = Gio.SimpleAction.new("select-all", None)
        select_all_action.connect("activate", lambda *_: self.terminal.select_all())
        group.add_action(select_all_action)

        find_action = Gio.SimpleAction.new("find", None)
        find_action.connect("activate", lambda *_: self.owner.open_search())
        group.add_action(find_action)

        clear_action = Gio.SimpleAction.new("clear", None)
        clear_action.connect("activate", lambda *_: self.clear_terminal())
        group.add_action(clear_action)

        new_tab_action = Gio.SimpleAction.new("new-tab", None)
        new_tab_action.connect("activate", lambda *_: self.owner.new_tab())
        group.add_action(new_tab_action)

        close_tab_action = Gio.SimpleAction.new("close-tab", None)
        close_tab_action.connect("activate", lambda *_: self.owner.close_tab(self))
        group.add_action(close_tab_action)

        maximize_action = Gio.SimpleAction.new("toggle-maximize", None)
        maximize_action.connect("activate", lambda *_: self.owner.toggle_maximize())
        group.add_action(maximize_action)

        layout_action = Gio.SimpleAction.new("toggle-layout", None)
        layout_action.connect("activate", lambda *_: self.owner.manager.toggle_layout())
        group.add_action(layout_action)

        self.silent_cd_action = Gio.SimpleAction.new_stateful(
            "silent-cd",
            None,
            GLib.Variant("b", bool(self.owner.manager.config.get("silent_cd", True))),
        )
        self.silent_cd_action.connect("activate", lambda *_: self.owner.manager.toggle_silent_cd())
        group.add_action(self.silent_cd_action)

        self.smart_cp_action = Gio.SimpleAction.new_stateful(
            "smart-copy-paste",
            None,
            GLib.Variant("b", bool(self.owner.manager.config.get("smart_copy_paste", False))),
        )
        self.smart_cp_action.connect(
            "activate", lambda *_: self.owner.manager.toggle_smart_copy_paste()
        )
        group.add_action(self.smart_cp_action)

        close_action = Gio.SimpleAction.new("close", None)
        close_action.connect("activate", lambda *_: self.owner.hide())
        group.add_action(close_action)

        self.terminal.insert_action_group("nt", group)
        self.terminal.connect(
            "selection-changed",
            lambda term: self.copy_action.set_enabled(term.get_has_selection()),
        )

    def rebuild_context_menu(self):
        if self.destroyed:
            return
        menu = Gio.Menu()

        if self.context_url:
            sec_link = Gio.Menu()
            sec_link.append(_("open_link"), "nt.open-link")
            sec_link.append(_("copy_link"), "nt.copy-link")
            menu.append_section(None, sec_link)

        sec_clip = Gio.Menu()
        sec_clip.append(_("copy"), "nt.copy")
        sec_clip.append(_("paste"), "nt.paste")
        sec_clip.append(_("select_all"), "nt.select-all")
        sec_clip.append(_("find"), "nt.find")
        menu.append_section(None, sec_clip)

        sec_tabs = Gio.Menu()
        sec_tabs.append(_("new_tab"), "nt.new-tab")
        if len(self.owner.sessions) > 1:
            sec_tabs.append(_("close_tab"), "nt.close-tab")
        menu.append_section(None, sec_tabs)

        sec_view = Gio.Menu()
        sec_view.append(_("clear"), "nt.clear")
        sec_view.append(_("silent_cd"), "nt.silent-cd")
        sec_view.append(_("smart_copy_paste"), "nt.smart-copy-paste")
        max_label = _("restore_size") if self.owner.maximized else _("maximize")
        sec_view.append(max_label, "nt.toggle-maximize")
        cfg_layout = self.owner.manager.config.get("layout", self.owner.layout or LAYOUT_CONTENT)
        layout_label = (
            _("limit_content")
            if cfg_layout == LAYOUT_FULL
            else _("expand_full")
        )
        sec_view.append(layout_label, "nt.toggle-layout")
        sec_view.append(_("close_terminal"), "nt.close")
        menu.append_section(None, sec_view)

        self.terminal.set_context_menu_model(menu)

    def _on_key_pressed(self, ctrl, keyval, keycode, state):
        return self.owner.on_terminal_key_pressed(self, ctrl, keyval, keycode, state)

    def _on_drop(self, target, value, x, y):
        return self.owner.on_terminal_drop(self, target, value, x, y)

    def _on_dir_changed(self, *_args):
        self.owner.on_session_dir_changed(self)

    def _on_child_exited(self, _term, status):
        self.owner.on_session_exited(self, status)

    def copy_selection(self):
        if self.terminal.get_has_selection():
            self.terminal.copy_clipboard_format(Vte.Format.TEXT)

    def clear_terminal(self):
        self.terminal.reset(True, True)
        if self.shell_pid is not None and self.is_shell_idle():
            self.terminal.feed_child(b"\x0c")

    def apply_theme(self, fg_rgba, bg_rgba, pal_rgba):
        if not self.destroyed:
            self.terminal.set_colors(fg_rgba, bg_rgba, pal_rgba)

    def apply_font(self, font_desc):
        if not self.destroyed and font_desc is not None:
            self.terminal.set_font(font_desc)

    def cleanup_silent_state(self):
        state = self.silent_state
        self.silent_state = None
        if state and state.get("dir"):
            shutil.rmtree(state["dir"], ignore_errors=True)

    def is_silent_cd_ready(self):
        if not self.silent_state:
            return False
        ready_file = self.silent_state.get("ready_file")
        return bool(ready_file and os.path.isfile(ready_file))

    def send_silent_cd(self, path):
        if not self.silent_state or "\n" in path or "\r" in path:
            return False
        cd_file = self.silent_state.get("cd_file")
        if not cd_file:
            return False
        try:
            with open(cd_file, "w", encoding="utf-8") as f:
                f.write(path)
        except OSError as e:
            log("errore scrittura silent_cd:", repr(e))
            return False
        self.terminal.feed_child(SILENT_CD_TRIGGER)
        return True

    def record_pushed_dir(self, path):
        normed = norm_path(path)
        if normed:
            self.recent_pushed_dirs[normed] = time.monotonic()

    def consume_pushed_dir(self, normed):
        now = time.monotonic()
        expired = [
            k for k, ts in self.recent_pushed_dirs.items()
            if (now - ts) >= PUSH_ECHO_WINDOW_SEC
        ]
        for k in expired:
            self.recent_pushed_dirs.pop(k, None)
        if normed in self.recent_pushed_dirs:
            self.recent_pushed_dirs.pop(normed, None)
            return True
        return False

    def read_dir_uri(self):
        if hasattr(Vte, "TERMPROP_CURRENT_DIRECTORY_URI") and hasattr(
            self.terminal, "ref_termprop_uri"
        ):
            uri_obj = self.terminal.ref_termprop_uri(Vte.TERMPROP_CURRENT_DIRECTORY_URI)
            return uri_obj.to_string() if uri_obj is not None else None
        return self.terminal.get_current_directory_uri()

    def is_shell_idle(self):
        """True se la shell è il gruppo di processi in foreground sul PTY."""
        if self.shell_pid is None:
            return False
        pty = self.terminal.get_pty()
        if pty is None:
            return False
        try:
            fd = pty.get_fd()
            if fd < 0:
                return False
            fg_pgrp = os.tcgetpgrp(fd)
            shell_pgrp = os.getpgid(self.shell_pid)
            return fg_pgrp == shell_pgrp
        except OSError:
            return False

    def kill_shell(self):
        pid = self.shell_pid
        self.shell_pid = None
        if pid is None:
            return
        try:
            pgid = os.getpgid(pid)
            os.killpg(pgid, signal.SIGHUP)
        except OSError:
            try:
                os.kill(pid, signal.SIGHUP)
            except OSError:
                pass

    def spawn_shell(self, working_dir):
        if self.spawning or self.destroyed or self.owner.destroyed:
            return
        start_dir = (
            working_dir
            if (working_dir and os.path.isdir(working_dir))
            else os.path.expanduser("~")
        )
        shell = detect_shell()
        self.cleanup_silent_state()
        if self.owner.manager.config.get("silent_cd", True):
            argv, envv, silent_state = prepare_silent_shell_launch(shell)
            self.silent_state = silent_state
        else:
            argv, envv = [shell], None
        self.spawning = True
        self.current_term_dir = start_dir
        # Evita che il primo OSC 7 allo startup sposti Nautilus se è su una vista virtuale
        self.record_pushed_dir(start_dir)
        self.owner.update_header_tabs()
        log("avvio shell", shell, "in", start_dir, "silent_cd=", bool(self.silent_state))

        try:
            self.terminal.spawn_async(
                Vte.PtyFlags.DEFAULT,
                start_dir,
                argv,
                envv,
                GLib.SpawnFlags.DEFAULT,
                None,
                None,
                -1,
                None,
                self._on_shell_spawned,
            )
        except Exception as e:
            self.spawning = False
            self.cleanup_silent_state()
            log("errore spawn_async:", repr(e))

    def _on_shell_spawned(self, _term, pid, error, *_user_data):
        self.spawning = False
        if self.destroyed or self.owner.destroyed:
            self.cleanup_silent_state()
            if pid and pid > 0:
                self.shell_pid = pid
                self.kill_shell()
            return
        if error is not None or pid <= 0:
            log("spawn fallito:", repr(error))
            self.shell_pid = None
            self.cleanup_silent_state()
            return
        self.shell_pid = pid
        log("shell avviata pid=", pid)

        # Se l'utente ha cambiato cartella mentre la shell si stava avviando
        if (
            self.pending_dir is not None
            and self is self.owner.active_session
            and self.owner.panel.get_visible()
        ):
            target = self.pending_dir
            self.pending_dir = None
            GLib.timeout_add(150, self._deferred_sync, target)

    def _deferred_sync(self, target):
        if (
            not self.destroyed
            and not self.owner.destroyed
            and self is self.owner.active_session
            and self.owner.panel.get_visible()
        ):
            self.owner.sync_nautilus_to_terminal(target)
        return False

    def cleanup(self):
        if self.destroyed:
            return
        self.destroyed = True
        self.spawning = False
        self.kill_shell()
        self.cleanup_silent_state()
        self.current_term_dir = None
        self.pending_dir = None
        self.recent_pushed_dirs.clear()


# --- controller per singola finestra --------------------------------------------------


class WindowTerminal:
    """Gestisce il pannello terminale multi-scheda e la sincronizzazione per una `NautilusWindow`."""

    def __init__(self, manager, win, anchors):
        self.manager = manager
        self.win = win
        self.tab_overview, self.split_view, self.content_toolbar_view, self.tab_view = anchors

        self.layout = None
        self.paned = None
        self.paned_pos_handler = 0
        self.applying_position = False
        self.save_height_source = 0
        self.maximized = False
        self._maximized_hidden_child = None
        self._pre_maximize_layout = None

        self.sessions = []
        self.active_session = None

        self.attached_slots = {}  # hash(slot) -> handler_id (solo per riferimento/dedup)
        self.local_hosts = local_hostnames()
        self.destroyed = False
        self.auto_opened = False
        self.last_location_path = None
        self.updating_pin_btn = False
        self.navigating_from_terminal = False

        self.build_panel()
        self.setup_shortcuts()
        self.setup_view_menu()
        self.apply_theme()
        self.apply_font()
        self.mount(self.manager.config["layout"])
        self.connect_nautilus_signals()

        self.win_destroy_handler = win.connect("destroy", self.on_window_destroy)
        GLib.idle_add(self._restore_visible)
        log("pannello pronto sulla finestra", id(win), "layout=", self.layout)

    # proprietà di compatibilità delegate alla sessione attiva

    @property
    def terminal(self):
        return self.active_session.terminal if self.active_session is not None else None

    @property
    def shell_pid(self):
        return self.active_session.shell_pid if self.active_session is not None else None

    @shell_pid.setter
    def shell_pid(self, value):
        if self.active_session is not None:
            self.active_session.shell_pid = value

    @property
    def spawning(self):
        return self.active_session.spawning if self.active_session is not None else False

    @spawning.setter
    def spawning(self, value):
        if self.active_session is not None:
            self.active_session.spawning = value

    @property
    def silent_state(self):
        return self.active_session.silent_state if self.active_session is not None else None

    @silent_state.setter
    def silent_state(self, value):
        if self.active_session is not None:
            self.active_session.silent_state = value

    @property
    def current_term_dir(self):
        return self.active_session.current_term_dir if self.active_session is not None else None

    @current_term_dir.setter
    def current_term_dir(self, value):
        if self.active_session is not None:
            self.active_session.current_term_dir = value

    @property
    def pending_dir(self):
        return self.active_session.pending_dir if self.active_session is not None else None

    @pending_dir.setter
    def pending_dir(self, value):
        if self.active_session is not None:
            self.active_session.pending_dir = value

    @property
    def recent_pushed_dirs(self):
        return self.active_session.recent_pushed_dirs if self.active_session is not None else {}

    @property
    def silent_cd_action(self):
        return self.active_session.silent_cd_action if self.active_session is not None else None

    @property
    def smart_cp_action(self):
        return self.active_session.smart_cp_action if self.active_session is not None else None

    def _restore_visible(self):
        if self.destroyed:
            return False
        cur_dir = self.active_local_dir()
        if self.manager.config.get("visible"):
            self.last_location_path = norm_path(cur_dir) if cur_dir else None
            if not self.is_visible():
                self.show(persist=False, grab_focus=False)
                GLib.timeout_add(120, self._reapply_height_once)
        else:
            self.apply_folder_visibility(cur_dir)
            if self.is_visible():
                GLib.timeout_add(120, self._reapply_height_once)
        self.update_pin_ui()
        return False

    def _reapply_height_once(self):
        if not self.destroyed and self.is_visible():
            self.apply_saved_height()
        return False

    # costruzione UI

    def build_panel(self):
        self.panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.panel.add_css_class("nt-panel")
        self.panel.set_visible(False)  # sempre chiuso all'apertura della finestra

        # Intestazione sottile e discreta (mostra path singolo oppure linguette inline se 2+ tab)
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        header.add_css_class("nt-header")

        # Modalità 1 scheda: icona + percorso completo
        self.single_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.single_box.set_hexpand(True)

        icon = Gtk.Image.new_from_icon_name("utilities-terminal-symbolic")
        icon.set_pixel_size(14)
        icon.add_css_class("dim-label")
        self.single_box.append(icon)

        self.path_label = Gtk.Label(label=_("terminal"))
        self.path_label.set_xalign(0.0)
        self.path_label.set_hexpand(True)
        self.path_label.set_ellipsize(Pango.EllipsizeMode.START)
        self.path_label.add_css_class("dim-label")
        self.path_label.add_css_class("nt-path-label")
        self.single_box.append(self.path_label)
        header.append(self.single_box)

        # Modalità 2+ schede: barra linguette compatta inline
        self.tabs_scroll = Gtk.ScrolledWindow()
        self.tabs_scroll.set_policy(Gtk.PolicyType.EXTERNAL, Gtk.PolicyType.NEVER)
        self.tabs_scroll.set_hexpand(True)
        self.tabs_scroll.set_vexpand(False)
        self.tabs_scroll.set_visible(False)

        self.tabs_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=3)
        self.tabs_box.set_valign(Gtk.Align.CENTER)
        self.tabs_scroll.set_child(self.tabs_box)
        header.append(self.tabs_scroll)

        self.new_tab_btn = Gtk.Button.new_from_icon_name("list-add-symbolic")
        self.new_tab_btn.add_css_class("flat")
        self.new_tab_btn.set_focusable(False)
        self.new_tab_btn.set_tooltip_text(_("new_tab_tip"))
        self.new_tab_btn.connect("clicked", lambda *_: self.new_tab())
        header.append(self.new_tab_btn)

        self.pin_btn = Gtk.ToggleButton()
        self.pin_btn.set_icon_name("view-pin-symbolic")
        self.pin_btn.add_css_class("flat")
        self.pin_btn.set_focusable(False)
        self.pin_btn.set_tooltip_text(_("pin_folder_tip"))
        self.pin_btn.connect("toggled", self.on_pin_toggled)
        header.append(self.pin_btn)

        self.maximize_btn = Gtk.Button()
        self.maximize_btn.add_css_class("flat")
        self.maximize_btn.set_focusable(False)
        self.maximize_btn.connect("clicked", lambda *_: self.toggle_maximize())
        header.append(self.maximize_btn)

        close_btn = Gtk.Button.new_from_icon_name("window-close-symbolic")
        close_btn.add_css_class("flat")
        close_btn.set_focusable(False)
        close_btn.set_tooltip_text(_("close_tooltip"))
        close_btn.connect("clicked", lambda *_: self.hide())
        header.append(close_btn)

        self.panel.append(header)

        # Barra ricerca inline nello scrollback (nascosta di default, Ctrl+Shift+F)
        self.search_bar = self._build_search_bar()
        self.panel.append(self.search_bar)

        # Stack dei terminali (1 sessione iniziale, ulteriori create su richiesta con Ctrl+Shift+T / +)
        self.term_stack = Gtk.Stack()
        self.term_stack.set_hexpand(True)
        self.term_stack.set_vexpand(True)
        self.term_stack.set_hhomogeneous(False)
        self.term_stack.set_vhomogeneous(False)
        self.term_stack.set_transition_type(Gtk.StackTransitionType.NONE)

        self.term_wrap = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.term_wrap.add_css_class("nt-terminal-wrap")
        self.term_wrap.set_hexpand(True)
        self.term_wrap.set_vexpand(True)
        self.term_wrap.append(self.term_stack)

        self.panel.append(self.term_wrap)

        first = self._create_session()
        self.active_session = first
        self.term_stack.set_visible_child(first.scrolled)
        self.rebuild_context_menu()
        self.update_header_tabs()

    def _build_search_bar(self):
        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        bar.add_css_class("nt-search-bar")
        bar.set_visible(False)

        self.search_entry = Gtk.Entry()
        self.search_entry.set_hexpand(True)
        self.search_entry.set_placeholder_text(_("search_placeholder"))
        self.search_entry.set_icon_from_icon_name(
            Gtk.EntryIconPosition.PRIMARY, "edit-find-symbolic"
        )
        self.search_entry.connect("changed", self._on_search_changed)
        self.search_entry.connect("activate", lambda *_: self.search_previous())

        entry_key = Gtk.EventControllerKey()
        entry_key.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        entry_key.connect("key-pressed", self._on_search_entry_key_pressed)
        self.search_entry.add_controller(entry_key)
        bar.append(self.search_entry)

        self.search_case_btn = Gtk.ToggleButton(label="Aa")
        self.search_case_btn.add_css_class("flat")
        self.search_case_btn.set_focusable(False)
        self.search_case_btn.set_tooltip_text(_("search_match_case"))
        self.search_case_btn.connect("toggled", self._on_search_changed)
        bar.append(self.search_case_btn)

        self.search_regex_btn = Gtk.ToggleButton(label=".*")
        self.search_regex_btn.add_css_class("flat")
        self.search_regex_btn.set_focusable(False)
        self.search_regex_btn.set_tooltip_text(_("search_regex"))
        self.search_regex_btn.connect("toggled", self._on_search_changed)
        bar.append(self.search_regex_btn)

        self.search_prev_btn = Gtk.Button.new_from_icon_name("go-up-symbolic")
        self.search_prev_btn.add_css_class("flat")
        self.search_prev_btn.set_focusable(False)
        self.search_prev_btn.set_tooltip_text(_("search_prev"))
        self.search_prev_btn.connect("clicked", lambda *_: self.search_previous())
        bar.append(self.search_prev_btn)

        self.search_next_btn = Gtk.Button.new_from_icon_name("go-down-symbolic")
        self.search_next_btn.add_css_class("flat")
        self.search_next_btn.set_focusable(False)
        self.search_next_btn.set_tooltip_text(_("search_next"))
        self.search_next_btn.connect("clicked", lambda *_: self.search_next())
        bar.append(self.search_next_btn)

        self.search_close_btn = Gtk.Button.new_from_icon_name("window-close-symbolic")
        self.search_close_btn.add_css_class("flat")
        self.search_close_btn.set_focusable(False)
        self.search_close_btn.set_tooltip_text(_("search_close"))
        self.search_close_btn.connect("clicked", lambda *_: self.close_search())
        bar.append(self.search_close_btn)

        return bar

    def is_search_open(self):
        return bool(hasattr(self, "search_bar") and self.search_bar.get_visible())

    def open_search(self):
        if self.destroyed:
            return
        if not self.is_visible():
            self.show(persist=True, grab_focus=False)
        self.search_bar.set_visible(True)
        if self.search_entry.get_text():
            self._apply_search_to_session(self.active_session, jump=False)
        self.search_entry.grab_focus()
        self.search_entry.select_region(0, -1)

    def close_search(self, focus_terminal=True):
        if self.destroyed:
            return
        if hasattr(self, "search_bar"):
            self.search_bar.set_visible(False)
        if hasattr(self, "search_entry"):
            self.search_entry.remove_css_class("error")
        for session in self.sessions:
            if not session.destroyed:
                session.terminal.search_set_regex(None, 0)
        if focus_terminal and self.panel.get_visible() and self.terminal is not None:
            self.terminal.grab_focus()

    def _build_active_search_regex(self):
        return compile_vte_search_regex(
            self.search_entry.get_text(),
            match_case=self.search_case_btn.get_active(),
            use_regex=self.search_regex_btn.get_active(),
        )

    def _apply_search_to_session(self, session, jump=True):
        if self.destroyed or session is None or session.destroyed:
            return False
        regex, is_error = self._build_active_search_regex()
        term = session.terminal
        term.search_set_wrap_around(True)
        if is_error:
            term.search_set_regex(None, 0)
            self.search_entry.add_css_class("error")
            return False
        term.search_set_regex(regex, 0)
        if regex is None:
            self.search_entry.remove_css_class("error")
            return False
        if jump:
            found = term.search_find_previous()
            if found:
                self.search_entry.remove_css_class("error")
            else:
                self.search_entry.add_css_class("error")
            return found
        self.search_entry.remove_css_class("error")
        return True

    def _on_search_changed(self, *_args):
        if not self.is_search_open():
            return
        self._apply_search_to_session(self.active_session, jump=True)

    def search_previous(self):
        return self._run_search_step(previous=True)

    def search_next(self):
        return self._run_search_step(previous=False)

    def _run_search_step(self, previous=True):
        if self.destroyed or self.active_session is None or self.active_session.destroyed:
            return False
        term = self.active_session.terminal
        if term.search_get_regex() is None:
            regex, is_error = self._build_active_search_regex()
            if is_error or regex is None:
                if is_error:
                    self.search_entry.add_css_class("error")
                return False
            term.search_set_wrap_around(True)
            term.search_set_regex(regex, 0)
        found = term.search_find_previous() if previous else term.search_find_next()
        if found:
            self.search_entry.remove_css_class("error")
        else:
            self.search_entry.add_css_class("error")
        return found

    def _on_search_entry_key_pressed(self, _ctrl, keyval, _keycode, state):
        mods = state & Gtk.accelerator_get_default_mod_mask()
        ctrl_shift = Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.SHIFT_MASK
        if keyval == Gdk.KEY_Escape:
            self.close_search()
            return True
        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            if mods & Gdk.ModifierType.SHIFT_MASK:
                self.search_next()
            else:
                self.search_previous()
            return True
        if mods == ctrl_shift and keyval in (Gdk.KEY_F, Gdk.KEY_f):
            self.search_entry.select_region(0, -1)
            return True
        return False

    def _create_session(self):
        session = TerminalSession(self)
        self.sessions.append(session)
        self.term_stack.add_child(session.scrolled)
        self._apply_theme_to_session(session)
        self._apply_font_to_session(session)
        return session

    def rebuild_context_menu(self):
        for session in self.sessions:
            session.rebuild_context_menu()

    def sync_action_states(self):
        silent_val = bool(self.manager.config.get("silent_cd", True))
        smart_val = bool(self.manager.config.get("smart_copy_paste", False))
        for session in self.sessions:
            try:
                session.silent_cd_action.set_state(GLib.Variant("b", silent_val))
                session.smart_cp_action.set_state(GLib.Variant("b", smart_val))
            except Exception:
                pass

    def update_header_tabs(self):
        if self.destroyed or not hasattr(self, "path_label"):
            return
        active = self.active_session
        active_dir = active.current_term_dir if active is not None else None
        self.path_label.set_label(format_display_path(active_dir))

        multi = len(self.sessions) > 1
        self.single_box.set_visible(not multi)
        self.tabs_scroll.set_visible(multi)

        # Pulisci linguette esistenti
        child = self.tabs_box.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self.tabs_box.remove(child)
            child = nxt

        if not multi:
            return

        for session in self.sessions:
            pill = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
            pill.add_css_class("nt-tab")
            if session is active:
                pill.add_css_class("nt-tab-active")

            # Clic centrale sulla linguetta -> chiudi scheda terminale
            mid_click = Gtk.GestureClick()
            mid_click.set_button(2)
            mid_click.connect("pressed", lambda _g, _n, _x, _y, s=session: self.close_tab(s))
            pill.add_controller(mid_click)

            btn = Gtk.Button()
            btn.add_css_class("flat")
            btn.add_css_class("nt-tab-btn")
            btn.set_focusable(False)
            btn.set_tooltip_text(format_display_path(session.current_term_dir))

            lbl = Gtk.Label(label=format_tab_label(session.current_term_dir))
            lbl.set_ellipsize(Pango.EllipsizeMode.END)
            lbl.set_max_width_chars(20)
            btn.set_child(lbl)
            btn.connect("clicked", lambda _b, s=session: self.switch_to_session(s, grab_focus=True))
            pill.append(btn)

            x_btn = Gtk.Button.new_from_icon_name("window-close-symbolic")
            x_btn.add_css_class("flat")
            x_btn.add_css_class("nt-tab-close")
            x_btn.set_focusable(False)
            x_btn.set_tooltip_text(_("close_tab"))
            x_btn.connect("clicked", lambda _b, s=session: self.close_tab(s))
            pill.append(x_btn)

            self.tabs_box.append(pill)

    def new_tab(self, working_dir=None, grab_focus=True):
        """Apre una nuova scheda terminale (Ctrl+Shift+T o `+`) nella cartella corrente."""
        if self.destroyed:
            return None
        target_dir = (
            working_dir
            or self.active_local_dir()
            or (self.active_session.current_term_dir if self.active_session is not None else None)
        )
        if not self.is_visible():
            self.show(persist=True, grab_focus=False)
        session = self._create_session()
        self.switch_to_session(session, grab_focus=grab_focus)
        session.spawn_shell(target_dir)
        self.rebuild_context_menu()
        self.update_header_tabs()
        return session

    def switch_to_session(self, session, grab_focus=True):
        if self.destroyed or session is None or session not in self.sessions:
            return
        self.active_session = session
        self.term_stack.set_visible_child(session.scrolled)
        self.update_header_tabs()
        if self.is_search_open():
            self._apply_search_to_session(session, jump=True)
        if grab_focus and self.panel.get_visible():
            GLib.idle_add(self._focus_terminal_idle)

    def cycle_tab(self, delta):
        if len(self.sessions) <= 1 or self.active_session not in self.sessions:
            return
        idx = self.sessions.index(self.active_session)
        nxt = self.sessions[(idx + delta) % len(self.sessions)]
        self.switch_to_session(nxt, grab_focus=True)

    def close_tab(self, session=None):
        """Chiude la scheda terminale indicata (o quella attiva).
        Se è l'ultima scheda, chiude la shell e nasconde il pannello."""
        if self.destroyed:
            return
        target = session if session is not None else self.active_session
        if target is None or target not in self.sessions:
            return

        if len(self.sessions) == 1:
            # Ultima scheda: ferma la shell, ripristina stato pulito e nasconde il pannello
            target.spawning = False
            target.kill_shell()
            target.cleanup_silent_state()
            target.current_term_dir = None
            target.pending_dir = None
            target.recent_pushed_dirs.clear()
            target.terminal.reset(True, True)
            self.update_header_tabs()
            if self.panel.get_visible():
                self.hide()
            return

        idx = self.sessions.index(target)
        was_active = target is self.active_session
        self.sessions.remove(target)
        target.cleanup()
        if target.scrolled.get_parent() is self.term_stack:
            self.term_stack.remove(target.scrolled)

        if was_active:
            new_idx = min(idx, len(self.sessions) - 1)
            self.active_session = self.sessions[new_idx]
            self.term_stack.set_visible_child(self.active_session.scrolled)
            if self.is_search_open():
                self._apply_search_to_session(self.active_session, jump=True)
            if self.panel.get_visible():
                GLib.idle_add(self._focus_terminal_idle)

        self.rebuild_context_menu()
        self.update_header_tabs()

    def setup_view_menu(self):
        self.toggle_action = Gio.SimpleAction.new_stateful(
            "nt-toggle", None, GLib.Variant("b", False)
        )
        self.toggle_action.connect("activate", lambda *_: self.toggle())
        if hasattr(self.win, "add_action"):
            self.win.add_action(self.toggle_action)
        inject_view_menu_toggle(self.win, "nt-toggle", _("menu_show"), accel="F4")

    def setup_shortcuts(self):
        # F4 e Shift+F4 a livello di finestra in fase CAPTURE, così funzionano anche col focus nel terminale
        win_ctrl = Gtk.ShortcutController()
        win_ctrl.set_scope(Gtk.ShortcutScope.MANAGED)
        win_ctrl.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        win_ctrl.add_shortcut(
            Gtk.Shortcut.new(
                Gtk.ShortcutTrigger.parse_string("F4"),
                Gtk.CallbackAction.new(self.on_f4_shortcut),
            )
        )
        win_ctrl.add_shortcut(
            Gtk.Shortcut.new(
                Gtk.ShortcutTrigger.parse_string("<Shift>F4"),
                Gtk.CallbackAction.new(self.on_shift_f4_shortcut),
            )
        )
        self.win.add_controller(win_ctrl)

    def on_f4_shortcut(self, _widget, _args):
        try:
            if self.tab_overview is not None and self.tab_overview.get_open():
                return False
            self.toggle()
            return True
        except Exception as e:
            log("errore su F4:", repr(e))
            return False

    def on_shift_f4_shortcut(self, _widget, _args):
        try:
            if self.tab_overview is not None and self.tab_overview.get_open():
                return False
            if not self.is_visible():
                self.show()
                self.set_maximized(True)
            else:
                self.toggle_maximize()
            return True
        except Exception as e:
            log("errore su Shift+F4:", repr(e))
            return False

    def on_terminal_key_pressed(self, session, _ctrl, keyval, _keycode, state):
        mods = state & Gtk.accelerator_get_default_mod_mask()
        ctrl = Gdk.ModifierType.CONTROL_MASK
        ctrl_shift = ctrl | Gdk.ModifierType.SHIFT_MASK
        term = session.terminal

        if mods == ctrl_shift and keyval in (Gdk.KEY_T, Gdk.KEY_t):
            self.new_tab()
            return True
        elif mods == ctrl_shift and keyval in (Gdk.KEY_W, Gdk.KEY_w):
            self.close_tab(session)
            return True
        elif mods == ctrl_shift and keyval in (Gdk.KEY_F, Gdk.KEY_f):
            self.open_search()
            return True
        elif mods == ctrl and keyval == Gdk.KEY_Page_Up and len(self.sessions) > 1:
            self.cycle_tab(-1)
            return True
        elif mods == ctrl and keyval == Gdk.KEY_Page_Down and len(self.sessions) > 1:
            self.cycle_tab(1)
            return True
        elif mods == ctrl_shift and keyval in (Gdk.KEY_C, Gdk.KEY_c):
            if term.get_has_selection():
                session.copy_selection()
                return True
        elif mods == ctrl_shift and keyval in (Gdk.KEY_V, Gdk.KEY_v):
            term.paste_clipboard()
            return True
        elif (
            self.manager.config.get("smart_copy_paste", False)
            and mods == ctrl
            and keyval in (Gdk.KEY_C, Gdk.KEY_c)
        ):
            if term.get_has_selection():
                session.copy_selection()
                term.unselect_all()
                return True
        elif (
            self.manager.config.get("smart_copy_paste", False)
            and mods == ctrl
            and keyval in (Gdk.KEY_V, Gdk.KEY_v)
        ):
            term.paste_clipboard()
            return True
        elif mods in (ctrl, ctrl_shift) and keyval in (
            Gdk.KEY_plus,
            Gdk.KEY_equal,
            Gdk.KEY_KP_Add,
        ):
            term.set_font_scale(min(3.0, term.get_font_scale() + 0.1))
            return True
        elif mods == ctrl and keyval in (Gdk.KEY_minus, Gdk.KEY_KP_Subtract):
            term.set_font_scale(max(0.5, term.get_font_scale() - 0.1))
            return True
        elif mods == ctrl and keyval in (Gdk.KEY_0, Gdk.KEY_KP_0):
            term.set_font_scale(1.0)
            return True
        return False

    def copy_selection(self):
        if self.active_session is not None:
            self.active_session.copy_selection()

    def clear_terminal(self):
        if self.active_session is not None:
            self.active_session.clear_terminal()

    def on_terminal_drop(self, session, _target, value, _x, _y):
        try:
            if not isinstance(value, Gdk.FileList):
                return False
            paths = [p for f in value.get_files() if (p := f.get_path())]
            if not paths:
                return False
            text = " ".join(shlex.quote(p) for p in paths) + " "
            session.terminal.feed_child(text.encode("utf-8"))
            session.terminal.grab_focus()
            return True
        except Exception as e:
            log("errore drop:", repr(e))
            return False

    # tema e font

    def _current_theme_colors(self):
        dark = Adw.StyleManager.get_default().get_dark()
        bg_hex, fg_hex, pal_hex = PALETTE_DARK if dark else PALETTE_LIGHT
        return dark, rgba(fg_hex), rgba(bg_hex), [rgba(c) for c in pal_hex]

    def _apply_theme_to_session(self, session):
        _, fg, bg, pal = self._current_theme_colors()
        session.apply_theme(fg, bg, pal)

    def apply_theme(self):
        if self.destroyed:
            return
        dark, fg, bg, pal = self._current_theme_colors()
        for session in self.sessions:
            session.apply_theme(fg, bg, pal)
        # Allinea il padding interno allo sfondo del terminale
        css_name = "nt-dark" if dark else "nt-light"
        other = "nt-light" if dark else "nt-dark"
        self.term_wrap.remove_css_class(other)
        self.term_wrap.add_css_class(css_name)

    def _apply_font_to_session(self, session):
        font_name = self.manager.monospace_font()
        if font_name:
            session.apply_font(Pango.FontDescription.from_string(font_name))

    def apply_font(self):
        if self.destroyed:
            return
        font_name = self.manager.monospace_font()
        if font_name:
            desc = Pango.FontDescription.from_string(font_name)
            for session in self.sessions:
                session.apply_font(desc)

    # montaggio / cambio layout live (content vs full) e massimizzazione area file

    def update_maximize_ui(self):
        if self.maximized:
            self.maximize_btn.set_icon_name("go-down-symbolic")
            self.maximize_btn.set_tooltip_text(_("restore_size_tip"))
        else:
            self.maximize_btn.set_icon_name("go-up-symbolic")
            self.maximize_btn.set_tooltip_text(_("maximize_tip"))
        self.rebuild_context_menu()

    def toggle_maximize(self):
        self.set_maximized(not self.maximized)

    def set_maximized(self, maximized):
        if self.destroyed:
            return
        maximized = bool(maximized)
        if maximized == self.maximized:
            return

        if maximized:
            if not self.is_visible() or self.paned is None:
                return
            self._pre_maximize_layout = self.layout
            # In modalità full, monta temporaneamente sotto l'area file così
            # headerbar, tab bar, sidebar e statusbar restano sempre visibili.
            if self.layout == LAYOUT_FULL:
                self.mount(LAYOUT_CONTENT)
            if self.paned is None:
                self._pre_maximize_layout = None
                return
            start = self.paned.get_start_child()
            if start is None:
                self._pre_maximize_layout = None
                return
            self.maximized = True
            self._maximized_hidden_child = start
            start.set_visible(False)
            self.update_maximize_ui()
            GLib.idle_add(self._focus_terminal_idle)
            return

        # Ripristina l'area file e il layout/altezza precedenti
        self.maximized = False
        hidden = self._maximized_hidden_child
        self._maximized_hidden_child = None
        if hidden is not None:
            try:
                hidden.set_visible(True)
            except Exception:
                pass
        if self.paned is not None:
            start = self.paned.get_start_child()
            if start is not None and not start.get_visible():
                try:
                    start.set_visible(True)
                except Exception:
                    pass

        prev_layout = self._pre_maximize_layout
        self._pre_maximize_layout = None
        cfg_layout = self.manager.config.get("layout", LAYOUT_CONTENT)
        if prev_layout == LAYOUT_FULL and cfg_layout == LAYOUT_FULL and self.layout != LAYOUT_FULL:
            self.mount(LAYOUT_FULL)

        self.update_maximize_ui()
        if self.is_visible():
            self.apply_saved_height()

    def update_layout_ui(self):
        self.update_maximize_ui()

    def detach_paned(self):
        if self.paned is None:
            return
        if self.paned_pos_handler:
            self.paned.disconnect(self.paned_pos_handler)
            self.paned_pos_handler = 0

        old_paned = self.paned
        self.paned = None
        inner = old_paned.get_start_child()

        if self.tab_overview is not None and self.tab_overview.get_child() is old_paned:
            self.tab_overview.set_child(None)
            old_paned.set_start_child(None)
            old_paned.set_end_child(None)
            if inner is not None:
                self.tab_overview.set_child(inner)
        elif self.content_toolbar_view.get_content() is old_paned:
            self.content_toolbar_view.set_content(None)
            old_paned.set_start_child(None)
            old_paned.set_end_child(None)
            if inner is not None:
                self.content_toolbar_view.set_content(inner)
        else:
            parent = old_paned.get_parent()
            if isinstance(parent, Gtk.Paned):
                if parent.get_start_child() is old_paned:
                    parent.set_start_child(None)
                    old_paned.set_start_child(None)
                    old_paned.set_end_child(None)
                    if inner is not None:
                        parent.set_start_child(inner)
                elif parent.get_end_child() is old_paned:
                    parent.set_end_child(None)
                    old_paned.set_start_child(None)
                    old_paned.set_end_child(None)
                    if inner is not None:
                        parent.set_end_child(inner)
        self.layout = None

    def mount(self, layout):
        if self.destroyed:
            return
        if self.maximized:
            self._pre_maximize_layout = None
            self.set_maximized(False)
        if layout == LAYOUT_FULL and (self.tab_overview is None or self.split_view is None):
            layout = LAYOUT_CONTENT
        if layout == self.layout and self.paned is not None:
            return

        was_visible = self.panel.get_visible()
        had_focus = self.terminal.has_focus()

        self.detach_paned()

        paned = Gtk.Paned.new(Gtk.Orientation.VERTICAL)
        paned.set_resize_start_child(True)
        paned.set_shrink_start_child(False)
        paned.set_resize_end_child(False)
        paned.set_shrink_end_child(False)
        paned.set_wide_handle(False)

        if layout == LAYOUT_FULL:
            target = self.tab_overview.get_child()
            self.tab_overview.set_child(None)
            paned.set_start_child(target)
            paned.set_end_child(self.panel)
            self.tab_overview.set_child(paned)
        else:
            # Avvolge il contenuto attuale di content_toolbar_view (compatibile anche se
            # nautilus-preview-panel ha già avvolto tab_view in un Gtk.Paned orizzontale)
            target = self.content_toolbar_view.get_content()
            self.content_toolbar_view.set_content(None)
            paned.set_start_child(target)
            paned.set_end_child(self.panel)
            self.content_toolbar_view.set_content(paned)

        self.paned = paned
        self.layout = layout
        self.paned_pos_handler = paned.connect("notify::position", self.on_paned_position)
        self.update_layout_ui()

        if was_visible:
            self.apply_saved_height()
            if had_focus:
                GLib.idle_add(self._focus_terminal_idle)

        log("montato layout", layout)

    def apply_saved_height(self):
        if self.paned is None or self.maximized or not self.panel.get_visible():
            return

        def _apply():
            if self.destroyed or self.paned is None or self.maximized or not self.panel.get_visible():
                return False
            total = self.paned.get_height()
            if total <= 0:
                return False
            desired = clamp_panel_height(self.manager.config["height"], total)
            self.applying_position = True
            try:
                self.paned.set_position(total - desired)
            finally:
                self.applying_position = False
            return False

        _apply()
        GLib.idle_add(_apply)

    def on_paned_position(self, paned, _pspec):
        if self.applying_position or self.maximized or not self.panel.get_visible():
            return
        total = paned.get_height()
        if total <= 0:
            return
        new_height = total - paned.get_position()
        if new_height < MIN_PANEL_HEIGHT:
            return
        self.manager.schedule_height_save(new_height)

    # visibilità e focus

    def is_visible(self):
        return self.panel.get_visible()

    def toggle(self):
        if self.is_visible():
            self.hide()
        else:
            self.show()

    def show(self, persist=True, grab_focus=True):
        if self.destroyed:
            return
        self.panel.set_visible(True)
        self.toggle_action.set_state(GLib.Variant("b", True))
        if persist:
            matched = match_auto_folder(
                self.active_local_dir(), self.manager.config.get("auto_folders", [])
            )
            if matched and not self.manager.config.get("visible"):
                self.auto_opened = True
            else:
                self.auto_opened = False
                if hasattr(self.manager, "set_visible_config"):
                    self.manager.set_visible_config(True)
        self.apply_saved_height()
        self.update_pin_ui()

        current_dir = self.active_local_dir()
        pending = self.pending_dir
        self.pending_dir = None
        target_dir = current_dir if current_dir is not None else pending
        if self.shell_pid is None and not self.spawning:
            self.spawn_shell(target_dir)
        elif target_dir is not None:
            self.sync_nautilus_to_terminal(target_dir)

        if grab_focus:
            GLib.idle_add(self._focus_terminal_idle)

    def hide(self, persist=True):
        if self.destroyed:
            return
        if self.is_search_open():
            self.close_search(focus_terminal=False)
        if self.maximized:
            self.set_maximized(False)
        self.panel.set_visible(False)
        self.toggle_action.set_state(GLib.Variant("b", False))
        if persist:
            self.auto_opened = False
            if hasattr(self.manager, "set_visible_config"):
                self.manager.set_visible_config(False)
        self.restore_nautilus_focus()

    def update_pin_ui(self):
        if self.destroyed or not hasattr(self, "pin_btn"):
            return
        cur_dir = self.active_local_dir()
        matched = match_auto_folder(cur_dir, self.manager.config.get("auto_folders", []))
        self.updating_pin_btn = True
        try:
            self.pin_btn.set_sensitive(cur_dir is not None)
            self.pin_btn.set_active(matched is not None)
            if matched is not None:
                name = os.path.basename(matched) or matched
                self.pin_btn.set_tooltip_text(_("unpin_folder_tip", name=name))
            else:
                self.pin_btn.set_tooltip_text(_("pin_folder_tip"))
        finally:
            self.updating_pin_btn = False

    def on_pin_toggled(self, btn):
        if self.updating_pin_btn or self.destroyed:
            return
        cur_dir = self.active_local_dir()
        if not cur_dir:
            self.update_pin_ui()
            return
        if btn.get_active():
            if hasattr(self.manager, "add_auto_folder"):
                self.manager.add_auto_folder(cur_dir)
            self.auto_opened = True
            self.last_location_path = norm_path(cur_dir)
        else:
            matched = match_auto_folder(cur_dir, self.manager.config.get("auto_folders", []))
            if matched and hasattr(self.manager, "remove_auto_folder"):
                self.manager.remove_auto_folder(matched)
            self.auto_opened = False
        self.update_pin_ui()

    def apply_folder_visibility(self, cur_dir):
        if self.destroyed:
            return
        norm_cur = norm_path(cur_dir) if cur_dir else None
        if norm_cur == self.last_location_path:
            return
        self.last_location_path = norm_cur
        self.update_pin_ui()
        if self.manager.config.get("visible"):
            return
        matched = match_auto_folder(norm_cur, self.manager.config.get("auto_folders", []))
        if matched is not None:
            if not self.is_visible():
                self.auto_opened = True
                self.show(persist=False, grab_focus=False)
        elif self.auto_opened and self.is_visible() and not self.navigating_from_terminal:
            self.auto_opened = False
            self.hide(persist=False)

    def _focus_terminal_idle(self):
        if not self.destroyed and self.panel.get_visible() and self.terminal is not None:
            self.terminal.grab_focus()
        return False

    def restore_nautilus_focus(self):
        slot = active_slot_of(self.win)
        if slot is None:
            return
        fv = find_by_type(slot, "NautilusFilesView")
        target = fv if fv is not None else slot
        try:
            target.grab_focus()
        except Exception:
            pass

    # ciclo di vita shell (delegato alla sessione attiva / per sessione)

    def _is_silent_cd_ready(self):
        return bool(self.active_session is not None and self.active_session.is_silent_cd_ready())

    def spawn_shell(self, working_dir):
        if self.active_session is not None:
            self.active_session.spawn_shell(working_dir)

    def on_session_exited(self, session, status):
        log("shell terminata status=", status)
        if self.destroyed or session not in self.sessions:
            return
        if len(self.sessions) > 1:
            self.close_tab(session)
            return
        session.shell_pid = None
        session.spawning = False
        session.cleanup_silent_state()
        session.current_term_dir = None
        session.pending_dir = None
        session.recent_pushed_dirs.clear()
        self.update_header_tabs()
        if self.panel.get_visible():
            self.hide()

    def is_shell_idle(self):
        return bool(self.active_session is not None and self.active_session.is_shell_idle())

    # aggancio ai segnali di Nautilus

    def connect_nautilus_signals(self):
        self.win_active_slot_handler = self.win.connect(
            "notify::active-slot", self.on_active_slot_changed
        )
        self.win_action_state_handler = 0
        try:
            self.win_action_state_handler = self.win.connect(
                "action-state-changed", self.on_window_action_state_changed
            )
        except TypeError:
            pass
        self.tab_attached_handler = self.tab_view.connect(
            "page-attached",
            lambda _tv, page, _pos: self.attach_slot(page.get_child()),
        )
        self.tab_selected_handler = self.tab_view.connect(
            "notify::selected-page", self.on_tab_selected_page_changed
        )
        for i in range(self.tab_view.get_n_pages()):
            self.attach_slot(self.tab_view.get_nth_page(i).get_child())

    def on_tab_selected_page_changed(self, _tab_view, _pspec):
        if self.destroyed:
            return
        if self.maximized:
            self.set_maximized(False)

    def on_window_action_state_changed(self, _win, action_name, state):
        if self.destroyed or not self.maximized:
            return
        if action_name == "nsv-toggle":
            self.set_maximized(False)
        elif action_name == "npp-toggle":
            try:
                if state is not None and state.get_boolean():
                    self.set_maximized(False)
            except Exception:
                pass

    def attach_slot(self, slot):
        if slot is None or type_name(slot) != "NautilusWindowSlot":
            return
        key = hash(slot)
        if key in self.attached_slots:
            return
        handler_id = slot.connect("notify::location", self.on_slot_location_changed)
        self.attached_slots[key] = handler_id
        slot.weak_ref(self._forget_slot, key)

    def _forget_slot(self, key):
        self.attached_slots.pop(key, None)

    def active_local_dir(self):
        return gfile_to_local_path(slot_location(active_slot_of(self.win)))

    def _needs_location_tracking(self):
        return (
            self.is_visible()
            or any(s.shell_pid is not None or s.spawning for s in self.sessions)
            or self.auto_opened
            or bool(self.manager.config.get("auto_folders"))
        )

    def on_active_slot_changed(self, _win, _pspec):
        try:
            slot = active_slot_of(self.win)
            if slot is not None:
                self.attach_slot(slot)
            if self.maximized and not self.navigating_from_terminal:
                self.set_maximized(False)
            if not self._needs_location_tracking():
                self.last_location_path = None
                return
            # Su Ctrl+T il nuovo slot ha inizialmente location=None finché non carica:
            # ignoriamo questo stato transitorio per evitare falsi hide() con i pin.
            gfile = slot_location(slot)
            if slot is not None and gfile is None:
                return
            self.handle_nautilus_dir_change(gfile_to_local_path(gfile))
        except Exception as e:
            log("errore in on_active_slot_changed:", repr(e))

    def on_slot_location_changed(self, slot, _pspec):
        try:
            if slot is not active_slot_of(self.win):
                return
            if not self._needs_location_tracking():
                self.last_location_path = None
                return
            self.handle_nautilus_dir_change(gfile_to_local_path(slot_location(slot)))
        except Exception as e:
            log("errore in on_slot_location_changed:", repr(e))

    # sincronizzazione bidirezionale (solo sulla sessione attiva)

    def handle_nautilus_dir_change(self, path):
        self.apply_folder_visibility(path)
        if path is None or self.active_session is None:
            return
        if self.active_session.shell_pid is None and not self.active_session.spawning:
            return
        if not self.panel.get_visible() or self.active_session.spawning:
            self.active_session.pending_dir = path
            return
        self.sync_nautilus_to_terminal(path)

    def _record_pushed_dir(self, path):
        if self.active_session is not None:
            self.active_session.record_pushed_dir(path)

    def _consume_pushed_dir(self, normed):
        return bool(
            self.active_session is not None and self.active_session.consume_pushed_dir(normed)
        )

    def sync_nautilus_to_terminal(self, path):
        session = self.active_session
        if session is None or not path or session.shell_pid is None or not os.path.isdir(path):
            return
        target = norm_path(path)
        if target == norm_path(session.current_term_dir):
            return
        if not self.is_shell_idle():
            log("shell occupata: salto cd verso", path)
            return

        session.record_pushed_dir(path)
        session.current_term_dir = path
        self.update_header_tabs()
        log("Nautilus -> Terminale:", path)
        if (
            self.manager.config.get("silent_cd", True)
            and session.is_silent_cd_ready()
            and session.send_silent_cd(path)
        ):
            return
        session.terminal.feed_child(build_cd_command(path))

    def _read_terminal_dir_uri(self):
        return self.active_session.read_dir_uri() if self.active_session is not None else None

    def on_session_dir_changed(self, session):
        try:
            if self.destroyed or session.destroyed:
                return
            uri = session.read_dir_uri()
            path = local_path_from_term_uri(uri, self.local_hosts)
            if not path or not os.path.isdir(path):
                return

            session.current_term_dir = path
            self.update_header_tabs()

            normed = norm_path(path)
            if session.consume_pushed_dir(normed):
                return

            # Solo la scheda terminale attiva guida Nautilus; le schede in background non spostano i file
            if session is not self.active_session or not self.panel.get_visible():
                return

            slot = active_slot_of(self.win)
            if slot is None:
                return
            slot_path = gfile_to_local_path(slot_location(slot))
            if normed == norm_path(slot_path):
                return

            had_focus = session.terminal.has_focus()
            target_uri = Gio.File.new_for_path(path).get_uri()
            log("Terminale -> Nautilus:", path)
            self.navigating_from_terminal = True
            try:
                slot.activate_action("slot.open-location", GLib.Variant("s", target_uri))
            finally:
                self.navigating_from_terminal = False
            if had_focus:
                # Nautilus sposta il focus sulla nuova vista file al caricamento:
                # lo manteniamo nel terminale così si può continuare a digitare.
                GLib.idle_add(self._focus_terminal_idle)
                GLib.timeout_add(120, self._focus_terminal_idle)
        except Exception as e:
            log("errore in on_session_dir_changed:", repr(e))

    # cleanup

    def on_window_destroy(self, _win):
        self.cleanup()

    def cleanup(self):
        if self.destroyed:
            return
        if self.maximized:
            self.set_maximized(False)
        self.destroyed = True
        for session in list(self.sessions):
            session.cleanup()
        self.sessions.clear()
        self.active_session = None
        if self.paned is not None and self.paned_pos_handler:
            try:
                self.paned.disconnect(self.paned_pos_handler)
            except Exception:
                pass
            self.paned_pos_handler = 0
        win = self.win
        for attr in ("win_destroy_handler", "win_active_slot_handler", "win_action_state_handler"):
            hid = getattr(self, attr, 0)
            if win is not None and hid:
                try:
                    win.disconnect(hid)
                except Exception:
                    pass
                setattr(self, attr, 0)
        tv = self.tab_view
        for attr in ("tab_attached_handler", "tab_selected_handler"):
            hid = getattr(self, attr, 0)
            if tv is not None and hid:
                try:
                    tv.disconnect(hid)
                except Exception:
                    pass
                setattr(self, attr, 0)
        self.win = None
        self.tab_overview = None
        self.split_view = None
        self.content_toolbar_view = None
        self.tab_view = None
        self.paned = None
        if win is not None:
            self.manager.forget_window(win)


# --- gestore globale ------------------------------------------------------------------


class TerminalManager:
    def __init__(self):
        self.config = load_config()
        self.windows = {}  # hash(win) -> WindowTerminal
        self.app = None
        self.css_installed = False
        self.save_height_source = 0

        self.iface_settings = None
        try:
            self.iface_settings = Gio.Settings.new("org.gnome.desktop.interface")
            self.iface_settings.connect("changed::monospace-font-name", self.on_font_changed)
        except Exception as e:
            log("impossibile leggere org.gnome.desktop.interface:", repr(e))

        self.style_manager = Adw.StyleManager.get_default()
        self.style_manager.connect("notify::dark", self.on_theme_changed)

        GLib.idle_add(self.attach_to_app)

    def install_css(self):
        if self.css_installed:
            return
        display = Gdk.Display.get_default()
        if display is None:
            return
        provider = Gtk.CssProvider()
        dark_bg, _, _ = PALETTE_DARK
        light_bg, _, _ = PALETTE_LIGHT
        css = (
            PANEL_CSS
            + f".nt-terminal-wrap.nt-dark {{ background-color: {dark_bg}; }}\n"
            + f".nt-terminal-wrap.nt-light {{ background-color: {light_bg}; }}\n"
        )
        provider.load_from_string(css)
        Gtk.StyleContext.add_provider_for_display(
            display,
            provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )
        self.css_installed = True

    def monospace_font(self):
        if self.iface_settings is None:
            return None
        try:
            return self.iface_settings.get_string("monospace-font-name")
        except Exception:
            return None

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

    def on_window_removed(self, _app, win):
        wt = self.windows.get(hash(win))
        if wt is not None:
            wt.cleanup()

    def attach_window(self, win):
        try:
            if type_name(win) != "NautilusWindow":
                return
            key = hash(win)
            if key in self.windows:
                return
            anchors = find_layout_anchors(win)
            if anchors is None:
                log("ancoraggi non trovati nella finestra", id(win))
                return
            self.windows[key] = WindowTerminal(self, win, anchors)
        except Exception as e:
            log("errore in attach_window:", repr(e))

    def forget_window(self, win):
        self.windows.pop(hash(win), None)

    def set_visible_config(self, visible):
        visible = bool(visible)
        if self.config.get("visible") != visible:
            self.config["visible"] = visible
            save_config(self.config)

    def add_auto_folder(self, path):
        nf = norm_path(path)
        if not nf:
            return
        folders = list(self.config.get("auto_folders") or [])
        if nf not in folders:
            folders.append(nf)
        self.config["auto_folders"] = folders
        self.config["visible"] = False
        save_config(self.config)
        for wt in list(self.windows.values()):
            wt.update_pin_ui()

    def remove_auto_folder(self, path):
        nf = norm_path(path)
        folders = [f for f in (self.config.get("auto_folders") or []) if norm_path(f) != nf]
        self.config["auto_folders"] = folders
        save_config(self.config)
        for wt in list(self.windows.values()):
            wt.update_pin_ui()

    def active_window_terminal(self):
        if self.app is None:
            return None
        win = self.app.get_active_window()
        if win is None:
            return None
        return self.windows.get(hash(win))

    def toggle_active(self):
        wt = self.active_window_terminal()
        if wt is not None:
            wt.toggle()

    def toggle_silent_cd(self):
        new_val = not bool(self.config.get("silent_cd", True))
        self.config["silent_cd"] = new_val
        save_config(self.config)
        for wt in list(self.windows.values()):
            try:
                wt.sync_action_states()
            except Exception as e:
                log("errore sync silent_cd:", repr(e))

    def toggle_smart_copy_paste(self):
        new_val = not bool(self.config.get("smart_copy_paste", False))
        self.config["smart_copy_paste"] = new_val
        save_config(self.config)
        for wt in list(self.windows.values()):
            try:
                wt.sync_action_states()
            except Exception as e:
                log("errore sync smart_copy_paste:", repr(e))

    def toggle_layout(self):
        new_layout = (
            LAYOUT_FULL if self.config["layout"] == LAYOUT_CONTENT else LAYOUT_CONTENT
        )
        self.config["layout"] = new_layout
        save_config(self.config)
        for wt in list(self.windows.values()):
            try:
                wt.mount(new_layout)
            except Exception as e:
                log("errore cambio layout:", repr(e))

    def schedule_height_save(self, new_height):
        self.config["height"] = max(MIN_PANEL_HEIGHT, int(new_height))
        if self.save_height_source:
            GLib.source_remove(self.save_height_source)
        self.save_height_source = GLib.timeout_add(400, self._flush_height_save)

    def _flush_height_save(self):
        self.save_height_source = 0
        save_config(self.config)
        return False

    def on_theme_changed(self, *_args):
        for wt in list(self.windows.values()):
            try:
                wt.apply_theme()
            except Exception as e:
                log("errore cambio tema:", repr(e))

    def on_font_changed(self, *_args):
        for wt in list(self.windows.values()):
            try:
                wt.apply_font()
            except Exception as e:
                log("errore cambio font:", repr(e))


_manager = None


def manager():
    global _manager
    if _manager is None:
        _manager = TerminalManager()
    return _manager


class NautilusTerminalExtension(GObject.GObject, Nautilus.MenuProvider):
    def __init__(self):
        super().__init__()
        manager()

    def get_background_items(self, _current_folder):
        return []

    def get_file_items(self, _files):
        return []
