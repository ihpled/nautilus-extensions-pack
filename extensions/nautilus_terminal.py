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
        "restore_size": "Restore terminal size",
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
        "restore_size": "Ripristina dimensione terminale",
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
        "restore_size": "Restaurer la taille du terminal",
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
        "restore_size": "Terminalgröße wiederherstellen",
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
        "restore_size": "Restaurar tamaño del terminal",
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


def format_display_path(path, home=None, lang=None):
    """Formatta un percorso per l'intestazione del pannello sostituendo $HOME con `~`."""
    if not path:
        return _("terminal", lang=lang)
    if home is None:
        home = os.path.expanduser("~")
    if home and (path == home or path.startswith(home + os.sep)):
        return "~" + path[len(home):]
    return path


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


# --- controller per singola finestra --------------------------------------------------


class WindowTerminal:
    """Gestisce il pannello terminale e la sincronizzazione per una `NautilusWindow`."""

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

        self.shell_pid = None
        self.spawning = False
        self.silent_state = None
        self.current_term_dir = None
        self.pending_dir = None
        self.recent_pushed_dirs = {}  # norm_path -> monotonic ts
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

        # Intestazione sottile e discreta
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        header.add_css_class("nt-header")

        icon = Gtk.Image.new_from_icon_name("utilities-terminal-symbolic")
        icon.set_pixel_size(14)
        icon.add_css_class("dim-label")
        header.append(icon)

        self.path_label = Gtk.Label(label=_("terminal"))
        self.path_label.set_xalign(0.0)
        self.path_label.set_hexpand(True)
        self.path_label.set_ellipsize(Pango.EllipsizeMode.START)
        self.path_label.add_css_class("dim-label")
        self.path_label.add_css_class("nt-path-label")
        header.append(self.path_label)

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

        # Terminale VTE dentro ScrolledWindow
        self.terminal = Vte.Terminal()
        self.terminal.set_scrollback_lines(SCROLLBACK_LINES)
        self.terminal.set_scroll_on_output(False)
        self.terminal.set_scroll_on_keystroke(True)
        self.terminal.set_mouse_autohide(True)
        self.terminal.set_hexpand(True)
        self.terminal.set_vexpand(True)
        self.terminal.connect("child-exited", self.on_child_exited)

        # Drag & drop di file/cartelle da Nautilus nel terminale (inserisce i percorsi quotati)
        drop_target = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)
        drop_target.connect("drop", self.on_terminal_drop)
        self.terminal.add_controller(drop_target)

        # Segnale directory corrente: termprop moderno su Vte 0.78+, fallback legacy
        if hasattr(Vte, "TERMPROP_CURRENT_DIRECTORY_URI"):
            self.terminal.connect(
                f"termprop-changed::{Vte.TERMPROP_CURRENT_DIRECTORY_URI}",
                self.on_terminal_dir_changed,
            )
        else:
            self.terminal.connect(
                "current-directory-uri-changed",
                self.on_terminal_dir_changed,
            )

        self.setup_terminal_actions()

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_hexpand(True)
        scrolled.set_vexpand(True)
        scrolled.set_child(self.terminal)

        self.term_wrap = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.term_wrap.add_css_class("nt-terminal-wrap")
        self.term_wrap.set_hexpand(True)
        self.term_wrap.set_vexpand(True)
        self.term_wrap.append(scrolled)

        self.panel.append(self.term_wrap)

    def setup_terminal_actions(self):
        group = Gio.SimpleActionGroup()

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

        clear_action = Gio.SimpleAction.new("clear", None)
        clear_action.connect("activate", lambda *_: self.clear_terminal())
        group.add_action(clear_action)

        maximize_action = Gio.SimpleAction.new("toggle-maximize", None)
        maximize_action.connect("activate", lambda *_: self.toggle_maximize())
        group.add_action(maximize_action)

        layout_action = Gio.SimpleAction.new("toggle-layout", None)
        layout_action.connect("activate", lambda *_: self.manager.toggle_layout())
        group.add_action(layout_action)

        self.silent_cd_action = Gio.SimpleAction.new_stateful(
            "silent-cd",
            None,
            GLib.Variant("b", bool(self.manager.config.get("silent_cd", True))),
        )
        self.silent_cd_action.connect("activate", lambda *_: self.manager.toggle_silent_cd())
        group.add_action(self.silent_cd_action)

        self.smart_cp_action = Gio.SimpleAction.new_stateful(
            "smart-copy-paste",
            None,
            GLib.Variant("b", bool(self.manager.config.get("smart_copy_paste", False))),
        )
        self.smart_cp_action.connect("activate", lambda *_: self.manager.toggle_smart_copy_paste())
        group.add_action(self.smart_cp_action)

        close_action = Gio.SimpleAction.new("close", None)
        close_action.connect("activate", lambda *_: self.hide())
        group.add_action(close_action)

        self.terminal.insert_action_group("nt", group)
        self.terminal.connect(
            "selection-changed",
            lambda term: self.copy_action.set_enabled(term.get_has_selection()),
        )

        self.rebuild_context_menu()

    def rebuild_context_menu(self):
        menu = Gio.Menu()

        sec_clip = Gio.Menu()
        sec_clip.append(_("copy"), "nt.copy")
        sec_clip.append(_("paste"), "nt.paste")
        sec_clip.append(_("select_all"), "nt.select-all")
        menu.append_section(None, sec_clip)

        sec_view = Gio.Menu()
        sec_view.append(_("clear"), "nt.clear")
        sec_view.append(_("silent_cd"), "nt.silent-cd")
        sec_view.append(_("smart_copy_paste"), "nt.smart-copy-paste")
        max_label = _("restore_size") if self.maximized else _("maximize")
        sec_view.append(max_label, "nt.toggle-maximize")
        cfg_layout = self.manager.config.get("layout", self.layout or LAYOUT_CONTENT)
        layout_label = (
            _("limit_content")
            if cfg_layout == LAYOUT_FULL
            else _("expand_full")
        )
        sec_view.append(layout_label, "nt.toggle-layout")
        sec_view.append(_("close_terminal"), "nt.close")
        menu.append_section(None, sec_view)

        self.terminal.set_context_menu_model(menu)

    def setup_view_menu(self):
        self.toggle_action = Gio.SimpleAction.new_stateful(
            "nt-toggle", None, GLib.Variant("b", False)
        )
        self.toggle_action.connect("activate", lambda *_: self.toggle())
        if hasattr(self.win, "add_action"):
            self.win.add_action(self.toggle_action)
        inject_view_menu_toggle(self.win, "nt-toggle", _("menu_show"), accel="F4")

    def setup_shortcuts(self):
        # F4 a livello di finestra in fase CAPTURE, così funziona anche col focus nel terminale
        win_ctrl = Gtk.ShortcutController()
        win_ctrl.set_scope(Gtk.ShortcutScope.MANAGED)
        win_ctrl.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        win_ctrl.add_shortcut(
            Gtk.Shortcut.new(
                Gtk.ShortcutTrigger.parse_string("F4"),
                Gtk.CallbackAction.new(self.on_f4_shortcut),
            )
        )
        self.win.add_controller(win_ctrl)

        # Scorciatoie standard del terminale (Copia/Incolla/Zoom)
        key_ctrl = Gtk.EventControllerKey()
        key_ctrl.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        key_ctrl.connect("key-pressed", self.on_terminal_key_pressed)
        self.terminal.add_controller(key_ctrl)

    def on_f4_shortcut(self, _widget, _args):
        try:
            if self.tab_overview is not None and self.tab_overview.get_open():
                return False
            self.toggle()
            return True
        except Exception as e:
            log("errore su F4:", repr(e))
            return False

    def on_terminal_key_pressed(self, _ctrl, keyval, _keycode, state):
        mods = state & Gtk.accelerator_get_default_mod_mask()
        ctrl = Gdk.ModifierType.CONTROL_MASK
        ctrl_shift = ctrl | Gdk.ModifierType.SHIFT_MASK

        if mods == ctrl_shift and keyval in (Gdk.KEY_C, Gdk.KEY_c):
            if self.terminal.get_has_selection():
                self.copy_selection()
                return True
        elif mods == ctrl_shift and keyval in (Gdk.KEY_V, Gdk.KEY_v):
            self.terminal.paste_clipboard()
            return True
        elif (
            self.manager.config.get("smart_copy_paste", False)
            and mods == ctrl
            and keyval in (Gdk.KEY_C, Gdk.KEY_c)
        ):
            if self.terminal.get_has_selection():
                self.copy_selection()
                self.terminal.unselect_all()
                return True
        elif (
            self.manager.config.get("smart_copy_paste", False)
            and mods == ctrl
            and keyval in (Gdk.KEY_V, Gdk.KEY_v)
        ):
            self.terminal.paste_clipboard()
            return True
        elif mods in (ctrl, ctrl_shift) and keyval in (
            Gdk.KEY_plus,
            Gdk.KEY_equal,
            Gdk.KEY_KP_Add,
        ):
            self.terminal.set_font_scale(min(3.0, self.terminal.get_font_scale() + 0.1))
            return True
        elif mods == ctrl and keyval in (Gdk.KEY_minus, Gdk.KEY_KP_Subtract):
            self.terminal.set_font_scale(max(0.5, self.terminal.get_font_scale() - 0.1))
            return True
        elif mods == ctrl and keyval in (Gdk.KEY_0, Gdk.KEY_KP_0):
            self.terminal.set_font_scale(1.0)
            return True
        return False

    def copy_selection(self):
        if self.terminal.get_has_selection():
            self.terminal.copy_clipboard_format(Vte.Format.TEXT)

    def clear_terminal(self):
        self.terminal.reset(True, True)
        if self.shell_pid is not None and self.is_shell_idle():
            # Forza un nuovo prompt pulito
            self.terminal.feed_child(b"\x0c")

    def on_terminal_drop(self, _target, value, _x, _y):
        try:
            if not isinstance(value, Gdk.FileList):
                return False
            paths = [p for f in value.get_files() if (p := f.get_path())]
            if not paths:
                return False
            text = " ".join(shlex.quote(p) for p in paths) + " "
            self.terminal.feed_child(text.encode("utf-8"))
            self.terminal.grab_focus()
            return True
        except Exception as e:
            log("errore drop:", repr(e))
            return False

    # tema e font

    def apply_theme(self):
        if self.destroyed:
            return
        dark = Adw.StyleManager.get_default().get_dark()
        bg_hex, fg_hex, pal_hex = PALETTE_DARK if dark else PALETTE_LIGHT
        self.terminal.set_colors(
            rgba(fg_hex),
            rgba(bg_hex),
            [rgba(c) for c in pal_hex],
        )
        # Allinea il padding interno allo sfondo del terminale
        css_name = "nt-dark" if dark else "nt-light"
        other = "nt-light" if dark else "nt-dark"
        self.term_wrap.remove_css_class(other)
        self.term_wrap.add_css_class(css_name)

    def apply_font(self):
        if self.destroyed:
            return
        font_name = self.manager.monospace_font()
        if font_name:
            self.terminal.set_font(Pango.FontDescription.from_string(font_name))

    # montaggio / cambio layout live (content vs full) e massimizzazione area file

    def update_maximize_ui(self):
        if self.maximized:
            self.maximize_btn.set_icon_name("go-down-symbolic")
            self.maximize_btn.set_tooltip_text(_("restore_size"))
        else:
            self.maximize_btn.set_icon_name("go-up-symbolic")
            self.maximize_btn.set_tooltip_text(_("maximize"))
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
        if not self.destroyed and self.panel.get_visible():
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

    # ciclo di vita shell

    def _cleanup_silent_state(self):
        state = self.silent_state
        self.silent_state = None
        if state and state.get("dir"):
            shutil.rmtree(state["dir"], ignore_errors=True)

    def _is_silent_cd_ready(self):
        if not self.silent_state:
            return False
        ready_file = self.silent_state.get("ready_file")
        return bool(ready_file and os.path.isfile(ready_file))

    def _send_silent_cd(self, path):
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

    def spawn_shell(self, working_dir):
        if self.spawning or self.destroyed:
            return
        start_dir = working_dir if (working_dir and os.path.isdir(working_dir)) else os.path.expanduser("~")
        shell = detect_shell()
        self._cleanup_silent_state()
        if self.manager.config.get("silent_cd", True):
            argv, envv, silent_state = prepare_silent_shell_launch(shell)
            self.silent_state = silent_state
        else:
            argv, envv = [shell], None
        self.spawning = True
        self.current_term_dir = start_dir
        # Evita che il primo OSC 7 allo startup sposti Nautilus se è su una vista virtuale
        self._record_pushed_dir(start_dir)
        self.path_label.set_label(format_display_path(start_dir))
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
                self.on_shell_spawned,
            )
        except Exception as e:
            self.spawning = False
            self._cleanup_silent_state()
            log("errore spawn_async:", repr(e))

    def on_shell_spawned(self, _term, pid, error, *_user_data):
        self.spawning = False
        if self.destroyed:
            self._cleanup_silent_state()
            if pid and pid > 0:
                self._kill_pid(pid)
            return
        if error is not None or pid <= 0:
            log("spawn fallito:", repr(error))
            self.shell_pid = None
            self._cleanup_silent_state()
            return
        self.shell_pid = pid
        log("shell avviata pid=", pid)

        # Se l'utente ha cambiato cartella mentre la shell si stava avviando
        if self.pending_dir is not None and self.panel.get_visible():
            target = self.pending_dir
            self.pending_dir = None
            GLib.timeout_add(150, self._deferred_sync, target)

    def _deferred_sync(self, target):
        if not self.destroyed and self.panel.get_visible():
            self.sync_nautilus_to_terminal(target)
        return False

    def on_child_exited(self, _term, status):
        log("shell terminata status=", status)
        self.shell_pid = None
        self.spawning = False
        self._cleanup_silent_state()
        self.current_term_dir = None
        self.pending_dir = None
        self.path_label.set_label(_("terminal"))
        if not self.destroyed and self.panel.get_visible():
            self.hide()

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

    def _kill_pid(self, pid):
        try:
            pgid = os.getpgid(pid)
            os.killpg(pgid, signal.SIGHUP)
        except OSError:
            try:
                os.kill(pid, signal.SIGHUP)
            except OSError:
                pass

    # aggancio ai segnali di Nautilus

    def connect_nautilus_signals(self):
        self.win.connect("notify::active-slot", self.on_active_slot_changed)
        self.tab_view.connect(
            "page-attached",
            lambda _tv, page, _pos: self.attach_slot(page.get_child()),
        )
        for i in range(self.tab_view.get_n_pages()):
            self.attach_slot(self.tab_view.get_nth_page(i).get_child())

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
            or self.shell_pid is not None
            or self.spawning
            or self.auto_opened
            or bool(self.manager.config.get("auto_folders"))
        )

    def on_active_slot_changed(self, _win, _pspec):
        try:
            slot = active_slot_of(self.win)
            if slot is not None:
                self.attach_slot(slot)
            if not self._needs_location_tracking():
                self.last_location_path = None
                return
            self.handle_nautilus_dir_change(gfile_to_local_path(slot_location(slot)))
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

    # sincronizzazione bidirezionale

    def handle_nautilus_dir_change(self, path):
        self.apply_folder_visibility(path)
        if path is None:
            return
        if self.shell_pid is None and not self.spawning:
            return
        if not self.panel.get_visible() or self.spawning:
            self.pending_dir = path
            return
        self.sync_nautilus_to_terminal(path)

    def _record_pushed_dir(self, path):
        normed = norm_path(path)
        if normed:
            self.recent_pushed_dirs[normed] = time.monotonic()

    def _consume_pushed_dir(self, normed):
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

    def sync_nautilus_to_terminal(self, path):
        if not path or self.shell_pid is None or not os.path.isdir(path):
            return
        target = norm_path(path)
        if target == norm_path(self.current_term_dir):
            return
        if not self.is_shell_idle():
            log("shell occupata: salto cd verso", path)
            return

        self._record_pushed_dir(path)
        self.current_term_dir = path
        self.path_label.set_label(format_display_path(path))
        log("Nautilus -> Terminale:", path)
        if (
            self.manager.config.get("silent_cd", True)
            and self._is_silent_cd_ready()
            and self._send_silent_cd(path)
        ):
            return
        self.terminal.feed_child(build_cd_command(path))

    def _read_terminal_dir_uri(self):
        if hasattr(Vte, "TERMPROP_CURRENT_DIRECTORY_URI") and hasattr(
            self.terminal, "ref_termprop_uri"
        ):
            uri_obj = self.terminal.ref_termprop_uri(Vte.TERMPROP_CURRENT_DIRECTORY_URI)
            return uri_obj.to_string() if uri_obj is not None else None
        return self.terminal.get_current_directory_uri()

    def on_terminal_dir_changed(self, *_args):
        try:
            uri = self._read_terminal_dir_uri()
            path = local_path_from_term_uri(uri, self.local_hosts)
            if not path or not os.path.isdir(path):
                return

            self.current_term_dir = path
            self.path_label.set_label(format_display_path(path))

            normed = norm_path(path)
            if self._consume_pushed_dir(normed):
                return

            if not self.panel.get_visible():
                return

            slot = active_slot_of(self.win)
            if slot is None:
                return
            slot_path = gfile_to_local_path(slot_location(slot))
            if normed == norm_path(slot_path):
                return

            had_focus = self.terminal.has_focus()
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
            log("errore in on_terminal_dir_changed:", repr(e))

    # cleanup

    def on_window_destroy(self, _win):
        self.cleanup()

    def cleanup(self):
        if self.destroyed:
            return
        if self.maximized:
            self.set_maximized(False)
        self.destroyed = True
        if self.shell_pid is not None:
            self._kill_pid(self.shell_pid)
            self.shell_pid = None
        self._cleanup_silent_state()
        if self.paned is not None and self.paned_pos_handler:
            try:
                self.paned.disconnect(self.paned_pos_handler)
            except Exception:
                pass
            self.paned_pos_handler = 0
        win = self.win
        if win is not None and self.win_destroy_handler:
            try:
                win.disconnect(self.win_destroy_handler)
            except Exception:
                pass
            self.win_destroy_handler = 0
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
                if hasattr(wt, "silent_cd_action"):
                    wt.silent_cd_action.set_state(GLib.Variant("b", new_val))
            except Exception as e:
                log("errore sync silent_cd:", repr(e))

    def toggle_smart_copy_paste(self):
        new_val = not bool(self.config.get("smart_copy_paste", False))
        self.config["smart_copy_paste"] = new_val
        save_config(self.config)
        for wt in list(self.windows.values()):
            try:
                if hasattr(wt, "smart_cp_action"):
                    wt.smart_cp_action.set_state(GLib.Variant("b", new_val))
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
