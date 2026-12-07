import json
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

# Nautilus Git Column — optional "Git" column in List View and "Show Git Changes" action.
# - file in a repo: Modified, Staged, Added, Deleted, Renamed, Untracked, Conflict (empty if clean)
# - subfolder of a repo: "Changes" if it contains modifications
# - repository root folder: branch, ahead/behind, and change count
# - toggleable on/off from Nautilus View Options menu ("Git Status"), with zero overhead when off.

CONFIG_DIR = os.path.join(
    os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"),
    "nautilus-git-column",
)
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")

TRANSLATIONS = {
    "en": {
        "col_label": "Git",
        "col_desc": "Git file status or repository branch",
        "menu_toggle": "Git Status",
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
        "menu_toggle": "Stato Git",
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
        "menu_toggle": "État Git",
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
        "menu_toggle": "Git-Status",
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
        "menu_toggle": "Estado de Git",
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


def load_config(path: str = CONFIG_PATH) -> Dict[str, bool]:
    cfg = {"enabled": True}
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, dict) and isinstance(raw.get("enabled"), bool):
            cfg["enabled"] = raw["enabled"]
    except (OSError, ValueError):
        pass
    return cfg


def save_config(cfg: Dict[str, bool], path: str = CONFIG_PATH) -> None:
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"enabled": bool(cfg.get("enabled", True))}, f, indent=2)
        os.replace(tmp, path)
    except OSError:
        pass


def _type_name(obj) -> str:
    return GObject.type_name(obj.__gtype__) if obj is not None else ""


def inject_view_menu_toggle(window, action_name: str, label: str) -> None:
    """Adds a checkable toggle to the shared section in Nautilus View Options menu."""
    stack = [window]
    seen_menus = set()
    while stack:
        w = stack.pop()
        if isinstance(w, Adw.TabView):
            continue
        if _type_name(w) == "NautilusViewControls":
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
MAX_DIFFS = 10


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

    def same_as(self, other: "RepoStatus") -> bool:
        return (self.branch, self.files, self.untracked_dirs) == (other.branch, other.files, other.untracked_dirs)

    def has_tracked_changes(self, rel_dir: str) -> bool:
        # Solo i file tracciati: se la cartella ha soltanto file non tracciati, Meld non
        # mostrerebbe nulla rispetto a HEAD.
        prefix = "" if rel_dir in ("", ".") else rel_dir + "/"
        return any(rel.startswith(prefix) and label != "Untracked" for rel, label in self.files.items())

    def summary(self) -> str:
        count = len(self.files) + len(self.untracked_dirs)
        if not count:
            return f"{self.branch} ✓"
        return f"{self.branch} · {count} change{'s' if count > 1 else ''}"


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


def notify(title: str, body: str) -> None:
    subprocess.Popen(["notify-send", "-u", "critical", title, body])


class GitColumnProvider(
    GObject.GObject, Nautilus.ColumnProvider, Nautilus.InfoProvider, Nautilus.MenuProvider
):
    def __init__(self):
        super().__init__()
        self._config = load_config()
        self._enabled = bool(self._config["enabled"])
        self._cache: Dict[str, Tuple[float, RepoStatus]] = {}
        self._pending: Dict[str, list] = {}  # radice repo -> [(provider, handle, closure, file, ...)]
        self._queue: List[str] = []
        self._running = 0
        self._fuse_mounts: List[str] = []
        self._fuse_checked = 0.0
        # In ordine di uso: in fondo i repo visti più di recente.
        self._monitors: "OrderedDict[str, Gio.FileMonitor]" = OrderedDict()
        self._refresh_timers: Dict[str, int] = {}
        self._win_actions: Dict[int, Gio.SimpleAction] = {}
        self._app = None
        GLib.idle_add(self._attach_to_app)

    def _attach_to_app(self) -> bool:
        try:
            app = Gio.Application.get_default()
            if app is None:
                return True
            self._app = app
            app.connect("window-added", self._on_window_added)
            app.connect("window-removed", self._on_window_removed)
            for win in app.get_windows():
                self._attach_window(win)
        except Exception:
            pass
        return False

    def _on_window_added(self, _app, win) -> None:
        self._attach_window(win)

    def _on_window_removed(self, _app, win) -> None:
        self._win_actions.pop(id(win), None)

    def _attach_window(self, win) -> None:
        if _type_name(win) != "NautilusWindow" or id(win) in self._win_actions:
            return
        try:
            action = Gio.SimpleAction.new_stateful(
                "ngc-toggle", None, GLib.Variant("b", self._enabled)
            )
            action.connect("activate", lambda *_: self.set_enabled(not self._enabled))
            if hasattr(win, "add_action"):
                win.add_action(action)
            self._win_actions[id(win)] = action
            inject_view_menu_toggle(win, "ngc-toggle", _("menu_toggle"))
        except Exception:
            pass

    def set_enabled(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if enabled == self._enabled:
            return
        self._enabled = enabled
        self._config["enabled"] = enabled
        save_config(self._config)
        for action in list(self._win_actions.values()):
            try:
                action.set_state(GLib.Variant("b", enabled))
            except Exception:
                pass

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
        else:
            GLib.idle_add(self._invalidate_open_locations)

    def _invalidate_open_locations(self) -> bool:
        try:
            if self._app is None:
                return False
            for win in self._app.get_windows():
                if _type_name(win) != "NautilusWindow":
                    continue
                slot = win.get_property("active-slot")
                gfile = slot.get_property("location") if slot is not None else None
                folder_path = gfile.get_path() if gfile is not None else None
                if not folder_path or self._on_fuse(folder_path) or not os.path.isdir(folder_path):
                    continue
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
                name="GitColumnProvider::git_status",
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

    @staticmethod
    def _find_root(directory: str) -> Optional[str]:
        d = directory
        while True:
            if os.path.exists(os.path.join(d, ".git")):
                return d
            parent = os.path.dirname(d)
            if parent == d:
                return None
            d = parent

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
            value = status.label_for(rel, is_dir)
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
