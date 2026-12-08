# Nautilus Compare — confronto rapido di file e cartelle da menu contestuale
# (100% API ufficiale Nautilus 4.1 `MenuProvider`).
#
# Funzionalità:
# - Selezione singola: «Seleziona per confronto» memorizza file o cartella; sul secondo
#   elemento dello stesso tipo compare «Confronta con «nome»». Cliccando sull'elemento già
#   selezionato propone «Annulla selezione per confronto».
# - Selezione di 2 o 3 file (o 2–3 cartelle): voce immediata «Confronta» / «Confronta (3 vie)».
# - Rilevamento automatico dello strumento di diff:
#   - Cartelle e 3-way: Meld → KDiff3 → Beyond Compare → Kompare.
#   - 2 file: Meld → VS Code (`code --diff`) → VSCodium (`codium --diff`) → KDiff3 →
#     Diffuse → Beyond Compare → Kompare (personalizzabile in
#     `~/.config/nautilus-compare/config.json` con `{"tool": "code"}` o `"meld"`).

import json
import os
import shutil
import subprocess
import sys

import gi

gi.require_version("GObject", "2.0")
gi.require_version("Gio", "2.0")
gi.require_version("Nautilus", "4.1")

from gi.repository import Gio, GObject, Nautilus  # type: ignore  # noqa: E402

DEBUG = bool(os.environ.get("NCMP_DEBUG"))

CONFIG_DIR = os.path.join(
    os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"),
    "nautilus-compare",
)
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")

# Strumenti supportati: nome -> (eseguibile, flag_prima_dei_path, supporta_cartelle, supporta_3way)
DIFF_TOOLS = {
    "meld": ("meld", [], True, True),
    "code": ("code", ["--diff"], False, False),
    "codium": ("codium", ["--diff"], False, False),
    "kdiff3": ("kdiff3", [], True, True),
    "diffuse": ("diffuse", [], False, True),
    "bcompare": ("bcompare", [], True, True),
    "kompare": ("kompare", [], True, False),
}

DEFAULT_ORDER = ("meld", "code", "codium", "kdiff3", "diffuse", "bcompare", "kompare")

TRANSLATIONS = {
    "en": {
        "select_for_compare": "Select for Compare",
        "select_tip": "Mark this item to compare with another",
        "clear_compare": "Clear Compare Selection",
        "clear_tip": "Forget the item previously selected for comparison",
        "compare_with": "Compare with “{name}”",
        "compare_with_tip": "Open a visual diff with “{name}”",
        "compare_selected": "Compare",
        "compare_selected_3": "Compare (3-way)",
        "compare_selected_tip": "Open a visual diff of the selected items",
        "err_title": "Compare",
        "err_no_tool": "No diff tool found (install Meld or VS Code).",
        "err_no_dir_tool": "No folder diff tool found (install Meld or KDiff3).",
        "err_missing": "The previously selected item no longer exists.",
    },
    "it": {
        "select_for_compare": "Seleziona per confronto",
        "select_tip": "Segna questo elemento per confrontarlo con un altro",
        "clear_compare": "Annulla selezione per confronto",
        "clear_tip": "Dimentica l'elemento selezionato per il confronto",
        "compare_with": "Confronta con «{name}»",
        "compare_with_tip": "Apri un confronto visuale con «{name}»",
        "compare_selected": "Confronta",
        "compare_selected_3": "Confronta (3 vie)",
        "compare_selected_tip": "Apri un confronto visuale degli elementi selezionati",
        "err_title": "Confronta",
        "err_no_tool": "Nessuno strumento di confronto trovato (installa Meld o VS Code).",
        "err_no_dir_tool": "Nessuno strumento di confronto cartelle trovato (installa Meld o KDiff3).",
        "err_missing": "L'elemento selezionato in precedenza non esiste più.",
    },
    "fr": {
        "select_for_compare": "Sélectionner pour comparer",
        "select_tip": "Marquer cet élément pour le comparer à un autre",
        "clear_compare": "Effacer la sélection de comparaison",
        "clear_tip": "Oublier l’élément sélectionné pour la comparaison",
        "compare_with": "Comparer avec « {name} »",
        "compare_with_tip": "Ouvrir une comparaison visuelle avec « {name} »",
        "compare_selected": "Comparer",
        "compare_selected_3": "Comparer (3 voies)",
        "compare_selected_tip": "Ouvrir une comparaison visuelle des éléments sélectionnés",
        "err_title": "Comparer",
        "err_no_tool": "Aucun outil de comparaison trouvé (installez Meld ou VS Code).",
        "err_no_dir_tool": "Aucun outil de comparaison de dossiers trouvé (installez Meld ou KDiff3).",
        "err_missing": "L’élément précédemment sélectionné n’existe plus.",
    },
    "de": {
        "select_for_compare": "Zum Vergleich auswählen",
        "select_tip": "Dieses Objekt für den Vergleich mit einem anderen vormerken",
        "clear_compare": "Vergleichsauswahl aufheben",
        "clear_tip": "Das zum Vergleich vorgemerkte Objekt verwerfen",
        "compare_with": "Vergleichen mit „{name}“",
        "compare_with_tip": "Visuellen Vergleich mit „{name}“ öffnen",
        "compare_selected": "Vergleichen",
        "compare_selected_3": "Vergleichen (3-Wege)",
        "compare_selected_tip": "Visuellen Vergleich der ausgewählten Objekte öffnen",
        "err_title": "Vergleichen",
        "err_no_tool": "Kein Vergleichswerkzeug gefunden (Meld oder VS Code installieren).",
        "err_no_dir_tool": "Kein Ordnervergleichswerkzeug gefunden (Meld oder KDiff3 installieren).",
        "err_missing": "Das zuvor ausgewählte Objekt existiert nicht mehr.",
    },
    "es": {
        "select_for_compare": "Seleccionar para comparar",
        "select_tip": "Marcar este elemento para compararlo con otro",
        "clear_compare": "Limpiar selección de comparación",
        "clear_tip": "Olvidar el elemento seleccionado para comparar",
        "compare_with": "Comparar con «{name}»",
        "compare_with_tip": "Abrir una comparación visual con «{name}»",
        "compare_selected": "Comparar",
        "compare_selected_3": "Comparar (3 vías)",
        "compare_selected_tip": "Abrir una comparación visual de los elementos seleccionados",
        "err_title": "Comparar",
        "err_no_tool": "No se encontró herramienta de comparación (instala Meld o VS Code).",
        "err_no_dir_tool": "No se encontró herramienta para comparar carpetas (instala Meld o KDiff3).",
        "err_missing": "El elemento seleccionado anteriormente ya no existe.",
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
        print("[compare]", *args, file=sys.stderr, flush=True)


# --- logica pura (testabile senza Nautilus) -------------------------------------------


def load_config(path=CONFIG_PATH):
    cfg = {"tool": "auto"}
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            tool = raw.get("tool")
            if isinstance(tool, str) and (tool == "auto" or tool in DIFF_TOOLS):
                cfg["tool"] = tool
    except (OSError, ValueError):
        pass
    return cfg


def resolve_diff_command(paths, is_dir=False, preferred="auto", which_fn=shutil.which):
    """Restituisce la lista di argomenti `[exe, ...flags, *paths]` per confrontare `paths`,
    oppure `None` se nessuno strumento compatibile è disponibile."""
    if not paths or len(paths) < 2 or len(paths) > 3:
        return None
    need_3way = len(paths) == 3

    order = list(DEFAULT_ORDER)
    if preferred in DIFF_TOOLS:
        order.remove(preferred)
        order.insert(0, preferred)

    for key in order:
        exe, flags, supports_dir, supports_3way = DIFF_TOOLS[key]
        if is_dir and not supports_dir:
            continue
        if need_3way and not supports_3way:
            continue
        resolved = which_fn(exe)
        if resolved:
            return [resolved, *flags, *paths]
    return None


def notify_error(title, message):
    try:
        subprocess.Popen(["notify-send", "-u", "critical", title, message])
    except OSError:
        log("notify-send non disponibile:", title, message)


def extract_local_targets(files):
    """Restituisce lista di `(path, is_dir, display_name)` se tutti gli elementi sono
    locali (`file://`), altrimenti `[]`."""
    if not files:
        return []
    out = []
    for f in files:
        if f.get_uri_scheme() != "file":
            return []
        gfile = f.get_location()
        path = gfile.get_path() if gfile is not None else None
        if not path:
            return []
        name = os.path.basename(path) or path
        out.append((path, bool(f.is_directory()), name))
    return out


# --- estensione Nautilus (100% API ufficiale MenuProvider) ----------------------------


class CompareExtension(GObject.GObject, Nautilus.MenuProvider):
    def __init__(self):
        super().__init__()
        self.saved = None  # tuple (path, is_dir, name)

    def _validate_saved(self):
        if self.saved is not None and not os.path.exists(self.saved[0]):
            self.saved = None

    def get_file_items(self, files):
        try:
            targets = extract_local_targets(files)
            if not targets:
                return []

            self._validate_saved()

            # Caso 1: 2 o 3 elementi dello stesso tipo -> confronto diretto
            if len(targets) in (2, 3):
                kinds = {is_dir for _p, is_dir, _n in targets}
                if len(kinds) != 1:
                    return []
                is_dir = next(iter(kinds))
                paths = [p for p, _d, _n in targets]
                label = _("compare_selected_3") if len(targets) == 3 else _("compare_selected")
                item = Nautilus.MenuItem(
                    name="NautilusCompare::CompareSelected",
                    label=label,
                    tip=_("compare_selected_tip"),
                )
                item.connect("activate", lambda *_: self.launch_diff(paths, is_dir=is_dir))
                return [item]

            # Caso 2: singolo elemento -> Seleziona / Confronta con / Annulla
            if len(targets) == 1:
                path, is_dir, name = targets[0]
                items = []

                if self.saved is not None and self.saved[0] == path:
                    clear_item = Nautilus.MenuItem(
                        name="NautilusCompare::Clear",
                        label=_("clear_compare"),
                        tip=_("clear_tip"),
                    )
                    clear_item.connect("activate", lambda *_: self.clear_saved())
                    return [clear_item]

                if self.saved is not None and self.saved[1] == is_dir:
                    saved_path, _saved_dir, saved_name = self.saved
                    cmp_item = Nautilus.MenuItem(
                        name="NautilusCompare::CompareWithSaved",
                        label=_("compare_with", name=saved_name),
                        tip=_("compare_with_tip", name=saved_name),
                    )
                    cmp_item.connect(
                        "activate",
                        lambda *_, p1=saved_path, p2=path, d=is_dir: self.launch_diff(
                            [p1, p2], is_dir=d
                        ),
                    )
                    items.append(cmp_item)

                sel_item = Nautilus.MenuItem(
                    name="NautilusCompare::Select",
                    label=_("select_for_compare"),
                    tip=_("select_tip"),
                )
                sel_item.connect(
                    "activate",
                    lambda *_, p=path, d=is_dir, n=name: self.set_saved(p, d, n),
                )
                items.append(sel_item)
                return items

            return []
        except Exception as e:
            log("errore get_file_items:", repr(e))
            return []

    def get_background_items(self, _current_folder):
        return []

    def set_saved(self, path, is_dir, name):
        self.saved = (path, is_dir, name)
        log("selezionato per confronto:", path)

    def clear_saved(self):
        self.saved = None

    def launch_diff(self, paths, is_dir=False):
        if any(not os.path.exists(p) for p in paths):
            self.saved = None
            notify_error(_("err_title"), _("err_missing"))
            return

        cfg = load_config()
        cmd = resolve_diff_command(paths, is_dir=is_dir, preferred=cfg["tool"])
        if cmd is None:
            msg = _("err_no_dir_tool") if is_dir else _("err_no_tool")
            notify_error(_("err_title"), msg)
            return

        try:
            log("eseguo:", cmd)
            subprocess.Popen(cmd)
        except OSError as e:
            notify_error(_("err_title"), str(e))
