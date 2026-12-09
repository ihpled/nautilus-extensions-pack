import os
import re
import subprocess
import tempfile
import time
from collections import OrderedDict
from typing import Dict, List, Optional, Set, Tuple

import gi

gi.require_version("GObject", "2.0")
gi.require_version("Gio", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Nautilus", "4.1")
from gi.repository import Adw, Gio, GLib, GObject, Gtk, Nautilus  # type: ignore  # noqa: E402

# Nautilus Git Column — dynamic "Git" column in List View and "Show Git Changes" action.
# - file in a repo: Modified, Staged, Added, Deleted, Renamed, Untracked, Conflict (empty if clean)
# - subfolder of a repo: "Changes" if it contains modifications
# - repository root folder: branch, ahead/behind, and change count
# - enabled/disabled from Nautilus Visible Columns ("Git"), with zero overhead when unchecked;
#   when enabled, shown dynamically per tab / Split View pane only in folders with a Git repo.

TRANSLATIONS = {
    "en": {
        "col_label": "Git",
        "col_desc": "Git file status or repository branch",
        "show_changes": "Show Git Changes",
        "tip_file_diff": "Compare with HEAD",
        "tip_folder_diff": "Compare folder with HEAD in Meld",
        "err_git_show": "git show HEAD:{rel} failed",
        "err_no_diff_tool": "No diff tool found (install VS Code 'code' or 'meld').",
        "err_no_git": "Command 'git' not found.",
    },
    "it": {
        "col_label": "Git",
        "col_desc": "Stato Git del file o branch del repository",
        "show_changes": "Mostra modifiche Git",
        "tip_file_diff": "Confronta con la versione in HEAD",
        "tip_folder_diff": "Confronta la cartella con HEAD in Meld",
        "err_git_show": "git show HEAD:{rel} fallito",
        "err_no_diff_tool": "Nessuno strumento di diff trovato (installa VS Code 'code' o 'meld').",
        "err_no_git": "Comando 'git' non trovato.",
    },
    "fr": {
        "col_label": "Git",
        "col_desc": "État Git du fichier ou branche du dépôt",
        "show_changes": "Afficher les modifications Git",
        "tip_file_diff": "Comparer avec HEAD",
        "tip_folder_diff": "Comparer le dossier avec HEAD dans Meld",
        "err_git_show": "Échec de git show HEAD:{rel}",
        "err_no_diff_tool": "Aucun outil de diff trouvé (installez VS Code 'code' ou 'meld').",
        "err_no_git": "Commande 'git' introuvable.",
    },
    "de": {
        "col_label": "Git",
        "col_desc": "Git-Dateistatus oder Repository-Branch",
        "show_changes": "Git-Änderungen anzeigen",
        "tip_file_diff": "Mit HEAD vergleichen",
        "tip_folder_diff": "Ordner in Meld mit HEAD vergleichen",
        "err_git_show": "git show HEAD:{rel} fehlgeschlagen",
        "err_no_diff_tool": "Kein Diff-Werkzeug gefunden (VS Code 'code' oder 'meld' installieren).",
        "err_no_git": "Befehl 'git' nicht gefunden.",
    },
    "es": {
        "col_label": "Git",
        "col_desc": "Estado de Git del archivo o rama del repositorio",
        "show_changes": "Mostrar cambios de Git",
        "tip_file_diff": "Comparar con HEAD",
        "tip_folder_diff": "Comparar carpeta con HEAD en Meld",
        "err_git_show": "Falló git show HEAD:{rel}",
        "err_no_diff_tool": "No se encontró herramienta de diff (instala VS Code 'code' o 'meld').",
        "err_no_git": "Comando 'git' no encontrado.",
    },
}


def detect_language(env=None) -> str:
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


def _(key: str, lang: Optional[str] = None, **kwargs) -> str:
    table = TRANSLATIONS.get(lang or LANG, TRANSLATIONS["en"])
    text = table.get(key, TRANSLATIONS["en"].get(key, key))
    return text.format(**kwargs) if kwargs else text


def _type_name(obj) -> str:
    return GObject.type_name(obj.__gtype__) if obj is not None else ""


WINDOW_TYPE = "NautilusWindow"
SLOT_TYPE = "NautilusWindowSlot"
COLUMN_NAME = "GitColumnProvider::git_status"
COLUMN_IDS = (COLUMN_NAME, "git_status")
FOLDER_VISIBLE_COLS_KEY = "metadata::nautilus-list-view-visible-columns"


def window_slots_of(window):
    """Tutti i NautilusWindowSlot di una finestra (schede di AdwTabView + pannelli
    affiancati come Split View), senza scendere dentro gli slot."""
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
    if slot is None:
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


def slot_local_path(slot) -> Optional[str]:
    if slot is None:
        return None
    try:
        gfile = slot.get_property("location")
    except TypeError:
        return None
    if gfile is None or gfile.get_uri_scheme() != "file":
        return None
    return gfile.get_path()


ATTRIBUTE = "git_status"
CACHE_TTL = 3.0
REFRESH_DELAY_MS = 700  # un commit tocca più file in .git: si aspetta che finisca
MAX_MONITORS = 50  # oltre, si smette di monitorare il repo visto meno di recente
MAX_RUNNING = 4  # processi git in parallelo, es. aprendo una cartella con tanti repo
FUSE_TTL = 30.0
REMOTE_FS_PREFIXES = ("fuse", "autofs", "nfs", "cifs", "smb", "sshfs", "davfs", "9p")

CONFLICTS = {"DD", "AU", "UD", "UA", "DU", "AA", "UU"}
# Stati per cui ha senso il confronto con HEAD. Per i file rinominati servirebbe il percorso
# d'origine, che parse_status scarta; i non tracciati non hanno una versione in HEAD.
DIFFABLE = {"Modified", "Staged", "Added", "Conflict"}
COMPACT_LABELS = {
    "Modified": "M",
    "Added": "A",
    "Deleted": "D",
    "Renamed": "R",
    "Staged": "S",
    "Untracked": "?",
    "Conflict": "!",
    "Changes": "•",
}
MAX_BRANCH_LEN = 16
MAX_DIFFS = 10


def compact_branch(branch: str, max_len: int = MAX_BRANCH_LEN) -> str:
    """Abbrevia solo il nome del branch se supera `max_len`, preservando `↑N`/`↓N`."""
    if not branch or len(branch) <= max_len:
        return branch
    parts = branch.split(" ", 1)
    name = parts[0]
    suffix = f" {parts[1]}" if len(parts) > 1 else ""
    if len(name) > max_len:
        name = name[: max_len - 1] + "…"
    return name + suffix


class RepoStatus:
    def __init__(self, branch: str, files: Dict[str, str], untracked_dirs: List[str]):
        self.branch = branch
        self.files = files  # percorso relativo -> etichetta
        self.untracked_dirs = untracked_dirs  # "dir/" non tracciate, riportate da git come cartelle
        self.changed_dirs: Set[str] = set()
        for rel in list(files) + untracked_dirs:
            parent = os.path.dirname(rel.rstrip("/"))
            while parent:
                self.changed_dirs.add(parent)
                parent = os.path.dirname(parent)

    def label_for(self, rel: str, is_dir: bool) -> str:
        if rel in self.files:
            return self.files[rel]
        for d in self.untracked_dirs:
            if rel + "/" == d or rel.startswith(d):
                return "Untracked"
        if is_dir and rel in self.changed_dirs:
            return "Changes"
        return ""

    def display_label_for(self, rel: str, is_dir: bool) -> str:
        raw = self.label_for(rel, is_dir)
        return COMPACT_LABELS.get(raw, raw)

    def same_as(self, other: "RepoStatus") -> bool:
        return (self.branch, self.files, self.untracked_dirs) == (other.branch, other.files, other.untracked_dirs)

    def has_tracked_changes(self, rel_dir: str) -> bool:
        # Solo i file tracciati: se la cartella ha soltanto file non tracciati, Meld non
        # mostrerebbe nulla rispetto a HEAD.
        prefix = "" if rel_dir in ("", ".") else rel_dir + "/"
        return any(rel.startswith(prefix) and label != "Untracked" for rel, label in self.files.items())

    def summary(self) -> str:
        branch = compact_branch(self.branch)
        count = len(self.files) + len(self.untracked_dirs)
        if not count:
            return f"{branch} ✓"
        return f"{branch} *{count}"


def label_for_xy(xy: str) -> str:
    x, y = xy[0], xy[1]
    if xy == "??":
        return "Untracked"
    if xy in CONFLICTS:
        return "Conflict"
    if y == "M" or y == "T":
        return "Modified"
    if y == "D":
        return "Deleted"
    if x == "A":
        return "Added"
    if x == "R" or x == "C":
        return "Renamed"
    if x == "D":
        return "Deleted"
    return "Staged"


def parse_branch(header: str) -> str:
    # "## main...origin/main [ahead 1, behind 2]", "## No commits yet on main", "## HEAD (no branch)"
    header = header[3:]
    if header.startswith("No commits yet on "):
        return header[len("No commits yet on "):]
    if header.startswith("HEAD (no branch)"):
        return "detached"
    branch = header.split("...", 1)[0].split(" ", 1)[0]
    ahead = re.search(r"ahead (\d+)", header)
    behind = re.search(r"behind (\d+)", header)
    if ahead:
        branch += f" ↑{ahead.group(1)}"
    if behind:
        branch += f" ↓{behind.group(1)}"
    return branch


def parse_status(output: str) -> RepoStatus:
    # Formato `git status --porcelain=v1 -z --branch`: voci separate da NUL; per rinomine e copie
    # la voce successiva è il percorso d'origine e va saltata.
    entries = output.split("\0")
    branch = "?"
    files: Dict[str, str] = {}
    untracked_dirs: List[str] = []
    i = 0
    while i < len(entries):
        entry = entries[i]
        i += 1
        if not entry:
            continue
        if entry.startswith("## "):
            branch = parse_branch(entry)
            continue
        xy, rel = entry[:2], entry[3:]
        if xy[0] in "RC":
            i += 1
        if xy == "??" and rel.endswith("/"):
            untracked_dirs.append(rel)
        else:
            files[rel] = label_for_xy(xy)
    return RepoStatus(branch, files, untracked_dirs)


def unescape_mount(path: str) -> str:
    # In /proc/self/mounts spazi e simili sono scritti in ottale (es. "\040").
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), path)


def read_remote_mounts(mounts_file: str = "/proc/self/mounts") -> List[str]:
    """Restituisce i mount point FUSE, autofs o di rete da non interrogare con git/stat."""
    mounts: List[str] = []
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


def path_on_mounts(path: str, mounts: List[str]) -> bool:
    if not path or not mounts:
        return False
    for m in mounts:
        if m and (path == m or (m != "/" and path.startswith(m.rstrip("/") + "/"))):
            return True
    return False


def find_git_root(directory: str) -> Optional[str]:
    if not directory:
        return None
    d = directory
    while True:
        if os.path.exists(os.path.join(d, ".git")):
            return d
        parent = os.path.dirname(d)
        if parent == d:
            return None
        d = parent


def folder_has_git(folder_path: Optional[str], is_remote_fn=None) -> bool:
    """True se `folder_path` è dentro un repo Git o contiene almeno una sottocartella
    che è un repo Git (saltando sempre mount remoti/FUSE)."""
    if not folder_path:
        return False
    if is_remote_fn is not None and is_remote_fn(folder_path):
        return False
    if not os.path.isdir(folder_path):
        return False
    if find_git_root(folder_path) is not None:
        return True
    try:
        with os.scandir(folder_path) as it:
            for entry in it:
                try:
                    if not entry.is_dir(follow_symlinks=True):
                        continue
                except OSError:
                    continue
                if is_remote_fn is not None and is_remote_fn(entry.path):
                    continue
                if os.path.exists(os.path.join(entry.path, ".git")):
                    return True
    except OSError:
        pass
    return False


def folder_column_override(
    folder_path: Optional[str], col_name: str = COLUMN_NAME, is_remote_fn=None
) -> Optional[bool]:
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


def notify(title: str, body: str) -> None:
    subprocess.Popen(["notify-send", "-u", "critical", title, body])


class GitColumnProvider(
    GObject.GObject, Nautilus.ColumnProvider, Nautilus.InfoProvider, Nautilus.MenuProvider
):
    def __init__(self):
        super().__init__()
        self._enabled = True
        self._cache: Dict[str, Tuple[float, RepoStatus]] = {}
        self._pending: Dict[str, list] = {}  # radice repo -> [(provider, handle, closure, file, ...)]
        self._queue: List[str] = []
        self._running = 0
        self._fuse_mounts: List[str] = []
        self._fuse_checked = 0.0
        # In ordine di uso: in fondo i repo visti più di recente.
        self._monitors: "OrderedDict[str, Gio.FileMonitor]" = OrderedDict()
        self._refresh_timers: Dict[str, int] = {}
        self._windows: Set[int] = set()
        self._tab_views: Set[int] = set()
        self._scan_idles: Dict[int, int] = {}
        # hash(slot) -> {"folder": Optional[str], "desired": bool, "tree_git": bool}
        self._slots: Dict[int, dict] = {}
        self._hidden_slots: Set[int] = set()
        self._col_to_slot: Dict[int, int] = {}
        self._applying_col = 0
        self._sync_idle = 0
        self._sync_recheck = False
        self._prefs_settings = None
        self._list_settings = None
        self._app = None
        self._init_list_settings()
        GLib.idle_add(self._attach_to_app)

    def _init_list_settings(self) -> None:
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

    def _on_default_columns_changed(self, *_args) -> None:
        if self._list_settings is None:
            return
        try:
            cols = self._list_settings.get_strv("default-visible-columns")
            enabled = COLUMN_NAME in cols
        except Exception:
            return
        if enabled != self._enabled:
            self._set_enabled(enabled)
        else:
            self._schedule_sync_all(recheck=True)

    def _attach_to_app(self) -> bool:
        try:
            app = Gio.Application.get_default()
            if app is None:
                return True
            self._app = app
            self._connect_view_settings()
            app.connect("window-added", self._on_window_added)
            for win in app.get_windows():
                self._attach_window(win)
        except Exception:
            pass
        return False

    def _connect_view_settings(self) -> None:
        if self._prefs_settings is None:
            try:
                self._prefs_settings = Gio.Settings.new("org.gnome.nautilus.preferences")
                self._prefs_settings.connect(
                    "changed::default-folder-viewer", lambda *_: self._schedule_sync_all()
                )
            except Exception:
                pass
        self._init_list_settings()

    def _on_window_added(self, _app, win) -> None:
        self._attach_window(win)

    def _attach_window(self, win) -> None:
        if _type_name(win) != WINDOW_TYPE:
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

    def _forget_window(self, key: int) -> None:
        self._windows.discard(key)
        sid = self._scan_idles.pop(key, 0)
        if sid:
            GLib.source_remove(sid)

    def _on_tab_view_changed(self, tv, _pspec) -> None:
        root = tv.get_root()
        if root is not None and _type_name(root) == WINDOW_TYPE:
            self._schedule_scan_window(root)

    def _schedule_scan_window(self, win) -> None:
        key = hash(win)
        if key in self._scan_idles:
            return

        def _run():
            self._scan_idles.pop(key, None)
            self._scan_window_slots(win)
            return False

        self._scan_idles[key] = GLib.idle_add(_run)

    def _scan_window_slots(self, win) -> None:
        for slot in window_slots_of(win):
            self._attach_slot(slot)
        try:
            active = win.get_property("active-slot")
        except TypeError:
            active = None
        if active is not None:
            self._attach_slot(active)

    def _on_active_slot_changed(self, win, _pspec) -> None:
        try:
            slot = win.get_property("active-slot")
        except TypeError:
            return
        if slot is None:
            return
        self._attach_slot(slot)
        self._sync_slot(slot, recheck=False)

    def _attach_slot(self, slot) -> None:
        if slot is None or _type_name(slot) != SLOT_TYPE:
            return
        key = hash(slot)
        if key in self._slots:
            return
        self._slots[key] = {"folder": None, "desired": False, "tree_git": False}
        slot.connect("notify::location", self._on_slot_location_changed)
        try:
            slot.connect("notify::loading", self._on_slot_loading_changed)
        except TypeError:
            pass
        slot.weak_ref(self._forget_slot, key)
        self._sync_slot(slot, recheck=True)

    def _forget_slot(self, key: int) -> None:
        self._slots.pop(key, None)
        self._hidden_slots.discard(key)

    def _on_slot_location_changed(self, slot, _pspec) -> None:
        self._sync_slot(slot, recheck=True)

    def _on_slot_loading_changed(self, slot, _pspec) -> None:
        self._sync_slot(slot, recheck=False)

    def _all_slots(self) -> list:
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

    def _set_column_visible(self, col, visible: bool) -> None:
        if col is None or col.get_visible() == visible:
            return
        self._applying_col += 1
        try:
            col.set_visible(visible)
        finally:
            self._applying_col -= 1

    def _is_enabled_for_folder(self, folder_path: Optional[str]) -> bool:
        override = folder_column_override(folder_path, COLUMN_NAME, self._on_fuse)
        if override is not None:
            return override
        return self._enabled

    def _on_column_visible_changed(self, col, _pspec) -> None:
        if self._applying_col:
            return
        slot_key = self._col_to_slot.get(hash(col))
        rec = self._slots.get(slot_key) if slot_key is not None else None
        if rec is None:
            return
        # Rispetta eventuali override per-cartella impostati dall'utente in Colonne visibili.
        override = folder_column_override(rec["folder"], COLUMN_NAME, self._on_fuse)
        if override is False:
            rec["desired"] = False
            self._hidden_slots.discard(slot_key)
            if col.get_visible():
                self._set_column_visible(col, False)
            return
        desired = rec["desired"]
        if col.get_visible() != desired:
            self._set_column_visible(col, desired)

    def _forget_col(self, col_key: int) -> None:
        self._col_to_slot.pop(col_key, None)

    def _watch_column(self, col, slot_key: int) -> None:
        col_key = hash(col)
        if col_key in self._col_to_slot:
            self._col_to_slot[col_key] = slot_key
            return
        self._col_to_slot[col_key] = slot_key
        col.connect("notify::visible", self._on_column_visible_changed)
        col.weak_ref(self._forget_col, col_key)

    def _sync_slot(self, slot, recheck: bool = True) -> None:
        try:
            key = hash(slot)
            rec = self._slots.get(key)
            if rec is None:
                return
            folder = slot_local_path(slot)
            if folder != rec["folder"]:
                rec["folder"] = folder
                rec["tree_git"] = False
                recheck = True
            enabled_here = self._is_enabled_for_folder(folder)
            if not enabled_here:
                desired = False
            elif recheck:
                desired = bool(rec["tree_git"]) or folder_has_git(folder, self._on_fuse)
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
        except Exception:
            pass

    def _schedule_sync_all(self, recheck: bool = False) -> None:
        self._sync_recheck = self._sync_recheck or recheck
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

    def _note_git_path(self, path: str) -> None:
        """Se la vista ad albero rivela un repo Git dentro uno slot con colonna
        nascosta, mostra subito la colonna Git in quello slot."""
        if not self._hidden_slots or not self._enabled:
            return
        matched = False
        for key in list(self._hidden_slots):
            rec = self._slots.get(key)
            if rec is None:
                self._hidden_slots.discard(key)
                continue
            folder = rec["folder"]
            if folder and (path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)):
                rec["tree_git"] = True
                rec["desired"] = True
                self._hidden_slots.discard(key)
                matched = True
        if matched:
            self._schedule_sync_all(recheck=False)

    def _set_enabled(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if enabled == self._enabled:
            self._schedule_sync_all(recheck=True)
            return
        self._enabled = enabled

        if not enabled:
            old_cache = dict(self._cache)
            self._cache.clear()
            self._queue.clear()
            for timer in list(self._refresh_timers.values()):
                try:
                    GLib.source_remove(timer)
                except Exception:
                    pass
            self._refresh_timers.clear()
            for monitor in list(self._monitors.values()):
                try:
                    monitor.cancel()
                except Exception:
                    pass
            self._monitors.clear()
            for root in list(self._pending.keys()):
                for provider, handle, closure, file, _rel, _is_dir, _is_root in self._pending.pop(root, []):
                    file.add_string_attribute(ATTRIBUTE, "")
                    Nautilus.info_provider_update_complete_invoke(
                        closure, provider, handle, Nautilus.OperationResult.COMPLETE
                    )
            for root, (_ts, status) in old_cache.items():
                GLib.idle_add(self._invalidate, root, [status])
            self._schedule_sync_all(recheck=True)
        else:
            self._schedule_sync_all(recheck=True)
            GLib.idle_add(self._invalidate_open_locations)

    def _invalidate_open_locations(self) -> bool:
        try:
            seen_dirs: Set[str] = set()
            for slot in self._all_slots():
                folder_path = slot_local_path(slot)
                if (
                    not folder_path
                    or folder_path in seen_dirs
                    or self._on_fuse(folder_path)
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

    def get_columns(self) -> List[Nautilus.Column]:
        return [
            Nautilus.Column(
                name=COLUMN_NAME,
                attribute=ATTRIBUTE,
                label=_("col_label"),
                description=_("col_desc"),
            )
        ]

    # --- ricerca del repository ---

    def _on_fuse(self, path: str) -> bool:
        # Su mount FUSE, autofs o di rete (GDrive via rclone/systemd.automount, gvfs, portali)
        # anche un semplice stat/exists(".git") può forzare un automount o una richiesta di rete.
        now = time.monotonic()
        if now - self._fuse_checked > FUSE_TTL:
            self._fuse_mounts = read_remote_mounts()
            self._fuse_checked = now
        return path_on_mounts(path, self._fuse_mounts)

    _find_root = staticmethod(find_git_root)

    # --- InfoProvider asincrono ---

    def update_file_info_full(self, provider, handle, closure, file: Nautilus.FileInfo):
        if not self._enabled:
            file.add_string_attribute(ATTRIBUTE, "")
            return Nautilus.OperationResult.COMPLETE
        if file.get_uri_scheme() != "file":
            return Nautilus.OperationResult.COMPLETE
        path = file.get_location().get_path()
        if path is None or ".git" in path.split("/") or self._on_fuse(path):
            return Nautilus.OperationResult.COMPLETE

        is_dir = file.is_directory()
        if is_dir and os.path.exists(os.path.join(path, ".git")):
            # Radice di un repo: si mostra lo stato del repo stesso, non quello del repo padre.
            root, rel, is_root = path, "", True
        else:
            root = self._find_root(os.path.dirname(path))
            if root is None:
                return Nautilus.OperationResult.COMPLETE
            rel, is_root = os.path.relpath(path, root), False

        self._note_git_path(path)

        if root in self._monitors:
            self._monitors.move_to_end(root)

        cached = self._cache.get(root)
        if cached and time.monotonic() - cached[0] < CACHE_TTL:
            self._apply(file, cached[1], rel, is_dir, is_root)
            return Nautilus.OperationResult.COMPLETE

        waiting = self._pending.get(root)
        if waiting is None:
            self._pending[root] = waiting = []
            self._queue.append(root)
            self._run_queue()
        # Va conservato il `provider` ricevuto da Nautilus: non è `self`, e completando con
        # `self` Nautilus ignora la risposta e resta in attesa dopo il primo file.
        waiting.append((provider, handle, closure, file, rel, is_dir, is_root))
        return Nautilus.OperationResult.IN_PROGRESS

    def cancel_update(self, provider, handle):
        for waiting in self._pending.values():
            waiting[:] = [w for w in waiting if w[1] != handle]

    @staticmethod
    def _apply(file, status: Optional[RepoStatus], rel: str, is_dir: bool, is_root: bool) -> None:
        if status is None:
            value = ""
        elif is_root:
            value = status.summary()
        else:
            value = status.display_label_for(rel, is_dir)
        file.add_string_attribute(ATTRIBUTE, value)

    def _run_queue(self) -> None:
        while self._queue and self._running < MAX_RUNNING:
            root = self._queue.pop(0)
            try:
                proc = Gio.Subprocess.new(
                    [
                        "git", "--no-optional-locks", "-C", root,
                        "status", "--porcelain=v1", "-z", "--branch",
                    ],
                    Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_SILENCE,
                )
            except GLib.Error:
                self._finish(root, None)
                continue
            self._running += 1
            # communicate (byte) e non communicate_utf8: quest'ultimo tronca al primo NUL di -z.
            proc.communicate_async(None, None, self._on_status, root)

    def _on_status(self, proc: Gio.Subprocess, result: Gio.AsyncResult, root: str) -> None:
        self._running -= 1
        status = None
        try:
            _, stdout, _ = proc.communicate_finish(result)
            if proc.get_successful():
                data = stdout.get_data() if stdout is not None else b""
                status = parse_status(data.decode("utf-8", "surrogateescape"))
        except GLib.Error:
            pass
        self._finish(root, status)
        self._run_queue()

    def _finish(self, root: str, status: Optional[RepoStatus]) -> None:
        if not self._enabled:
            for provider, handle, closure, file, _rel, _is_dir, _is_root in self._pending.pop(root, []):
                file.add_string_attribute(ATTRIBUTE, "")
                Nautilus.info_provider_update_complete_invoke(
                    closure, provider, handle, Nautilus.OperationResult.COMPLETE
                )
            return
        old = self._cache.get(root)
        if status is not None:
            self._cache[root] = (time.monotonic(), status)
            self._watch(root)
        for provider, handle, closure, file, rel, is_dir, is_root in self._pending.pop(root, []):
            self._apply(file, status, rel, is_dir, is_root)
            Nautilus.info_provider_update_complete_invoke(
                closure, provider, handle, Nautilus.OperationResult.COMPLETE
            )
        if old is not None and status is not None and not status.same_as(old[1]):
            # Lo stato è cambiato: la radice (vista dalla cartella padre) e le cartelle con
            # "Changes" potrebbero mostrare valori vecchi. Fuori dalla callback, a completamenti
            # già consegnati.
            GLib.idle_add(self._invalidate, root, [old[1], status])

    # --- aggiornamento quando cambia il repository ---

    @staticmethod
    def _git_dir(root: str) -> Optional[str]:
        dot_git = os.path.join(root, ".git")
        if os.path.isdir(dot_git):
            return dot_git
        try:
            # Worktree e submodule: .git è un file "gitdir: <percorso>".
            with open(dot_git) as f:
                line = f.readline().strip()
        except OSError:
            return None
        if not line.startswith("gitdir:"):
            return None
        return os.path.normpath(os.path.join(root, line[len("gitdir:"):].strip()))

    def _watch(self, root: str) -> None:
        if root in self._monitors:
            self._monitors.move_to_end(root)
            return
        git_dir = self._git_dir(root)
        if git_dir is None:
            return
        try:
            monitor = Gio.File.new_for_path(git_dir).monitor_directory(Gio.FileMonitorFlags.NONE, None)
        except GLib.Error:
            return
        monitor.connect("changed", self._on_git_changed, root)
        self._monitors[root] = monitor
        while len(self._monitors) > MAX_MONITORS:
            old_root, old_monitor = self._monitors.popitem(last=False)
            old_monitor.cancel()
            timer = self._refresh_timers.pop(old_root, None)
            if timer:
                GLib.source_remove(timer)

    def _on_git_changed(self, monitor, file, other_file, event, root: str) -> None:
        timer = self._refresh_timers.pop(root, None)
        if timer:
            GLib.source_remove(timer)
        self._refresh_timers[root] = GLib.timeout_add(REFRESH_DELAY_MS, self._refresh, root)

    def _refresh(self, root: str) -> bool:
        self._refresh_timers.pop(root, None)
        cached = self._cache.pop(root, None)
        # Senza modifiche precedenti note, basta la radice: i file appena modificati cambiano
        # di data e Nautilus li riaggiorna da solo.
        self._invalidate(root, [cached[1]] if cached else [])
        return GLib.SOURCE_REMOVE

    @staticmethod
    def _invalidate(root: str, statuses: List[RepoStatus]) -> bool:
        paths = {root}
        for st in statuses:
            for rel in list(st.files) + st.untracked_dirs + list(st.changed_dirs):
                paths.add(os.path.join(root, rel.rstrip("/")))
        for path in paths:
            # lookup restituisce solo file già caricati da Nautilus: gli altri non servono.
            info = Nautilus.FileInfo.lookup(Gio.File.new_for_path(path))
            if info is not None:
                info.invalidate_extension_info()
        return GLib.SOURCE_REMOVE

    # --- menu "Show Git Changes" ---

    def _diff_target(self, file: Nautilus.FileInfo) -> Optional[Tuple[str, str, str]]:
        # Usa lo stato già in cache dalla colonna: aprire il menu non deve lanciare git.
        if file.get_uri_scheme() != "file" or file.is_directory():
            return None
        path = file.get_location().get_path()
        if path is None or self._on_fuse(path):
            return None
        root = self._find_root(os.path.dirname(path))
        cached = self._cache.get(root) if root else None
        if cached is None:
            return None
        rel = os.path.relpath(path, root)
        label = cached[1].files.get(rel)
        if label not in DIFFABLE:
            return None
        return root, rel, label

    def get_file_items(self, files: List[Nautilus.FileInfo]) -> List[Nautilus.MenuItem]:
        if not self._enabled:
            return []
        if len(files) == 1 and files[0].is_directory():
            return self._folder_items(files[0])
        if not files or len(files) > MAX_DIFFS:
            return []
        targets = []
        for file in files:
            target = self._diff_target(file)
            if target is None:
                return []
            targets.append(target)

        item = Nautilus.MenuItem(
            name="GitColumnProvider::ShowChanges",
            label=_("show_changes"),
            tip=_("tip_file_diff"),
        )
        item.connect("activate", self.on_show_changes, targets)
        return [item]

    def on_show_changes(self, menu: Nautilus.MenuItem, targets: List[Tuple[str, str, str]]):
        for root, rel, label in targets:
            if label == "Added":
                # Nuovo in stage: in HEAD non esiste, si confronta con un file vuoto.
                self._open_diff(root, rel, b"")
                continue
            proc = Gio.Subprocess.new(
                ["git", "--no-optional-locks", "-C", root, "show", f"HEAD:{rel}"],
                Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_PIPE,
            )
            proc.communicate_async(None, None, self._on_head_content, (root, rel))

    def _on_head_content(self, proc: Gio.Subprocess, result: Gio.AsyncResult, target) -> None:
        root, rel = target
        try:
            _, stdout, stderr = proc.communicate_finish(result)
        except GLib.Error as e:
            notify(_("show_changes"), e.message)
            return
        if not proc.get_successful():
            err = stderr.get_data().decode(errors="replace").strip() if stderr else ""
            notify(_("show_changes"), err or _("err_git_show", rel=rel))
            return
        self._open_diff(root, rel, stdout.get_data() if stdout else b"")

    @staticmethod
    def _open_diff(root: str, rel: str, head_content: bytes) -> None:
        # Keep original extension so editors apply proper syntax highlighting.
        base = os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir()
        tmpdir = tempfile.mkdtemp(prefix="git-diff-", dir=base)
        stem, ext = os.path.splitext(os.path.basename(rel))
        head_path = os.path.join(tmpdir, f"{stem} (HEAD){ext}")
        with open(head_path, "wb") as f:
            f.write(head_content)
        os.chmod(head_path, 0o444)
        target_path = os.path.join(root, rel)
        for cmd in (["code", "--diff", head_path, target_path], ["meld", head_path, target_path]):
            try:
                subprocess.Popen(cmd)
                return
            except FileNotFoundError:
                continue
        notify(_("show_changes"), _("err_no_diff_tool"))

    def _folder_items(self, file: Nautilus.FileInfo) -> List[Nautilus.MenuItem]:
        if file.get_uri_scheme() != "file":
            return []
        path = file.get_location().get_path()
        if path is None or self._on_fuse(path):
            return []
        if os.path.exists(os.path.join(path, ".git")):
            root, rel = path, "."
        else:
            root = self._find_root(os.path.dirname(path))
            if root is None:
                return []
            rel = os.path.relpath(path, root)
        cached = self._cache.get(root)
        if cached is None or not cached[1].has_tracked_changes(rel):
            return []

        item = Nautilus.MenuItem(
            name="GitColumnProvider::ShowFolderChanges",
            label=_("show_changes"),
            tip=_("tip_folder_diff"),
        )
        item.connect("activate", self.on_show_folder_changes, root, rel)
        return [item]

    def on_show_folder_changes(self, menu: Nautilus.MenuItem, root: str, rel: str):
        try:
            subprocess.Popen(
                ["git", "-C", root, "difftool", "--dir-diff", "--no-prompt", "--tool=meld", "HEAD", "--", rel]
            )
        except FileNotFoundError:
            notify(_("show_changes"), _("err_no_git"))
