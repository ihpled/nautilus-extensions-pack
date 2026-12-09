import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "extensions")))

import gi

gi.require_version("GObject", "2.0")
gi.require_version("Gio", "2.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, GObject, Gtk

import nautilus_folder_view as nfv
import nautilus_split_view as nsv


def _drain_main_loop(max_iters=50):
    ctx = GLib.MainContext.default()
    for _ in range(max_iters):
        if not ctx.pending():
            break
        ctx.iteration(False)


class FolderViewTests(unittest.TestCase):
    def test_parse_and_format_value(self):
        self.assertEqual(nfv.parse_value("grid:large"), ("grid", "large"))
        self.assertEqual(nfv.parse_value("list:small"), ("list", "small"))
        self.assertIsNone(nfv.parse_value("list:extra-large"))
        self.assertIsNone(nfv.parse_value("invalid"))
        self.assertIsNone(nfv.parse_value(""))
        self.assertEqual(nfv.format_value(("grid", "medium")), "grid:medium")

    def test_level_and_zoom_steps(self):
        self.assertEqual(nfv.level_for_icon_size("grid", 48), "small")
        self.assertEqual(nfv.level_for_icon_size("grid", 96), "medium")
        self.assertEqual(nfv.level_for_icon_size("list", 32), "medium")
        self.assertEqual(nfv.zoom_steps("grid", "small", "large"), 3)
        self.assertEqual(nfv.zoom_steps("list", "large", "small"), -2)

    def test_i18n_describe(self):
        self.assertEqual(nfv.describe(("grid", "large"), lang="en"), "grid, large icons")
        self.assertEqual(nfv.describe(("list", "small"), lang="it"), "elenco, icone piccole")
        self.assertEqual(nfv.detect_language({"LANG": "en_US.UTF-8"}), "en")
        self.assertEqual(nfv.detect_language({"LANG": "it_IT.UTF-8"}), "it")


# --- Mock GTK4/GSettings per test di integrazione con Split View ----------------------


class FakeSettings(GObject.GObject):
    __gsignals__ = {
        "changed": (GObject.SignalFlags.RUN_LAST | GObject.SignalFlags.DETAILED, None, (str,)),
    }

    def __init__(self, initial):
        super().__init__()
        self._values = dict(initial)

    def get_string(self, key):
        return self._values[key]

    def set_string(self, key, value):
        self._values[key] = value
        self.emit(f"changed::{key}", key)


class FakeGridView(Gtk.Box):
    __gtype_name__ = "NfvTestGridView"
    icon_size = GObject.Property(type=int, default=96)


class FakeListView(Gtk.Box):
    __gtype_name__ = "NfvTestListView"
    icon_size = GObject.Property(type=int, default=16)


class FakeFilesView(Adw.Bin):
    __gtype_name__ = "NfvTestFilesView"

    def __init__(self, settings_bundle, initial_view="list", initial_level="small"):
        super().__init__()
        self._settings = settings_bundle
        self._view = None
        self._level = None

        grp = Gio.SimpleActionGroup()
        zin = Gio.SimpleAction.new("zoom-in", None)
        zin.connect("activate", lambda *_: self.zoom(1))
        zout = Gio.SimpleAction.new("zoom-out", None)
        zout.connect("activate", lambda *_: self.zoom(-1))
        grp.add_action(zin)
        grp.add_action(zout)
        self.insert_action_group("view", grp)

        self.set_view(initial_view, initial_level, write_settings=False)

    def set_view(self, view, level=None, write_settings=True):
        if level is None:
            level = self._settings[view].get_string("default-zoom-level")
        self._view = view
        self._level = level
        idx = nfv.LEVELS[view].index(level)
        px = nfv.ICON_SIZES[view][idx]
        child = FakeGridView() if view == "grid" else FakeListView()
        child.set_property("icon-size", px)
        self.set_child(child)
        if write_settings:
            self._settings["prefs"].set_string("default-folder-viewer", nfv.VIEWER_NICKS[view])

    def zoom(self, delta):
        levels = nfv.LEVELS[self._view]
        idx = levels.index(self._level)
        new_idx = max(0, min(len(levels) - 1, idx + delta))
        if new_idx == idx:
            return
        self._level = levels[new_idx]
        px = nfv.ICON_SIZES[self._view][new_idx]
        self.get_child().set_property("icon-size", px)
        self._settings[self._view].set_string("default-zoom-level", self._level)


class FakeSlot(Adw.Bin):
    __gtype_name__ = "NfvTestWindowSlot"

    location = GObject.Property(type=Gio.File)
    title = GObject.Property(type=str, default="")
    loading = GObject.Property(type=bool, default=False)

    def __init__(self, settings_bundle, initial_path=None, defer_view=False):
        super().__init__()
        self.set_hexpand(True)
        self.set_vexpand(True)
        self._settings = settings_bundle
        self._defer_view = defer_view
        self.files_view = None

        grp = Gio.SimpleActionGroup()
        open_act = Gio.SimpleAction.new("open-location", GLib.VariantType.new("s"))
        open_act.connect("activate", self._on_open_location)
        grp.add_action(open_act)

        mode_act = Gio.SimpleAction.new("files-view-mode", GLib.VariantType.new("u"))
        mode_act.connect("activate", self._on_view_mode)
        grp.add_action(mode_act)
        self.insert_action_group("slot", grp)

        if not defer_view:
            self.ensure_files_view()

        if initial_path is not None:
            self.navigate_to(initial_path)

    def ensure_files_view(self):
        if self.files_view is None:
            view = nfv.NICK_TO_VIEW[self._settings["prefs"].get_string("default-folder-viewer")]
            level = self._settings[view].get_string("default-zoom-level")
            self.files_view = FakeFilesView(self._settings, view, level)
            self.set_child(self.files_view)

    def navigate_to(self, path):
        gfile = Gio.File.new_for_path(path)
        self.set_property("location", gfile)
        self.set_property("title", os.path.basename(path) or "/")

    def _on_open_location(self, _action, param):
        uri = param.get_string()
        gfile = Gio.File.new_for_uri(uri)
        if self._defer_view and self.files_view is None:
            self.set_property("loading", True)
            self.set_property("location", gfile)
        else:
            self.ensure_files_view()
            self.set_property("location", gfile)
        path = gfile.get_path() or uri
        self.set_property("title", os.path.basename(path) or "/")

    def finish_deferred_load(self):
        self.ensure_files_view()
        self.set_property("loading", False)

    def _on_view_mode(self, _action, param):
        vid = param.get_uint32()
        view = "grid" if vid == nfv.VIEW_IDS["grid"] else "list"
        self.ensure_files_view()
        self.files_view.set_view(view, level=None, write_settings=True)


class FakeNautilusWindow(Adw.ApplicationWindow):
    __gtype_name__ = "NfvTestWindow"
    active_slot = GObject.Property(type=GObject.Object)

    def __init__(self, settings_bundle, initial_path):
        super().__init__()
        self.tab_overview = Adw.TabOverview()
        self.split_view = Adw.OverlaySplitView()
        self.sidebar_tv = Adw.ToolbarView()
        self.content_tv = Adw.ToolbarView()
        self.tab_bar = Adw.TabBar()
        self.tab_view = Adw.TabView()

        self.tab_bar.set_view(self.tab_view)
        self.tab_overview.set_view(self.tab_view)

        self.content_tv.add_top_bar(self.tab_bar)
        self.content_tv.set_content(self.tab_view)
        self.split_view.set_sidebar(self.sidebar_tv)
        self.split_view.set_content(self.content_tv)
        self.tab_overview.set_child(self.split_view)
        self.set_content(self.tab_overview)

        self.left_slot = FakeSlot(settings_bundle, initial_path=initial_path)
        self.tab_view.append(self.left_slot)
        self.set_property("active-slot", self.left_slot)


class FakeApp:
    def __init__(self, win):
        self._win = win

    def get_windows(self):
        return [self._win]

    def get_active_window(self):
        return self._win


class FakeSplitManager:
    def __init__(self):
        self.config = {
            "orientation": nsv.ORIENTATION_HORIZONTAL,
            "ratio": 0.5,
            "sidebar_width": None,
            "split_sidebar_width": None,
        }
        self.windows = {}

    def forget_window(self, win):
        self.windows.pop(hash(win), None)

    def set_orientation(self, orient):
        self.config["orientation"] = orient

    def set_sidebar_width(self, width, for_split=False):
        pass

    def schedule_ratio_save(self, ratio):
        self.config["ratio"] = nsv.clamp_ratio(ratio)


class SplitViewFolderViewIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not Gtk.init_check():
            raise unittest.SkipTest("Display GTK non disponibile")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir_a = os.path.join(self.tmp.name, "alpha")
        self.dir_b = os.path.join(self.tmp.name, "beta")
        self.dir_c = os.path.join(self.tmp.name, "gamma")
        for d in (self.dir_a, self.dir_b, self.dir_c):
            os.mkdir(d)

        self.saved_store = {}
        self.settings_bundle = {
            "prefs": FakeSettings({"default-folder-viewer": "list-view"}),
            "grid": FakeSettings({"default-zoom-level": "medium"}),
            "list": FakeSettings({"default-zoom-level": "small"}),
        }

        # Patch dei tipi e dei metadati in-memory per non dipendere da gvfsd/dconf nei test
        self._orig_nfv = {
            "WINDOW_TYPE": nfv.WINDOW_TYPE,
            "SLOT_TYPE": nfv.SLOT_TYPE,
            "FILES_VIEW_TYPE": nfv.FILES_VIEW_TYPE,
            "VIEW_TYPES": dict(nfv.VIEW_TYPES),
            "read_saved": nfv.read_saved,
            "write_saved": nfv.write_saved,
            "Gio_Settings_new": nfv.Gio.Settings.new,
        }
        self._orig_nsv = {
            "create_nautilus_slot": nsv.create_nautilus_slot,
            "collect_managed_shortcut_controllers": nsv.collect_managed_shortcut_controllers,
        }

        nfv.WINDOW_TYPE = "NfvTestWindow"
        nfv.SLOT_TYPE = "NfvTestWindowSlot"
        nfv.FILES_VIEW_TYPE = "NfvTestFilesView"
        nfv.VIEW_TYPES = {"NfvTestGridView": "grid", "NfvTestListView": "list"}

        def _read_saved(gfile):
            return self.saved_store.get(gfile.get_uri())

        def _write_saved(gfile, state):
            if state is None:
                self.saved_store.pop(gfile.get_uri(), None)
            else:
                self.saved_store[gfile.get_uri()] = state

        nfv.read_saved = _read_saved
        nfv.write_saved = _write_saved

        def _make_manager(win):
            mgr = nfv.FolderViewManager.__new__(nfv.FolderViewManager)
            mgr.prefs = self.settings_bundle["prefs"]
            mgr.zoom_settings = {
                "grid": self.settings_bundle["grid"],
                "list": self.settings_bundle["list"],
            }
            mgr.default = mgr.read_settings()
            mgr.applying = 0
            mgr.slots = {}
            mgr.windows = set()
            mgr.tab_views = set()
            mgr.scan_idles = {}
            mgr.change_idle = 0
            mgr.app = FakeApp(win)
            mgr.prefs.connect("changed::default-folder-viewer", mgr.on_settings_changed)
            for s in mgr.zoom_settings.values():
                s.connect("changed::default-zoom-level", mgr.on_settings_changed)
            mgr.attach_window(win)
            return mgr

        self._make_manager = _make_manager

    def tearDown(self):
        nfv.WINDOW_TYPE = self._orig_nfv["WINDOW_TYPE"]
        nfv.SLOT_TYPE = self._orig_nfv["SLOT_TYPE"]
        nfv.FILES_VIEW_TYPE = self._orig_nfv["FILES_VIEW_TYPE"]
        nfv.VIEW_TYPES = self._orig_nfv["VIEW_TYPES"]
        nfv.read_saved = self._orig_nfv["read_saved"]
        nfv.write_saved = self._orig_nfv["write_saved"]
        nsv.create_nautilus_slot = self._orig_nsv["create_nautilus_slot"]
        nsv.collect_managed_shortcut_controllers = self._orig_nsv["collect_managed_shortcut_controllers"]
        self.tmp.cleanup()

    def test_split_view_secondary_pane_memory_navigation_remember_forget(self):
        """Verifica il ciclo completo sul secondo pannello della Split View:
        - apertura F3 su cartella già ricordata (anche con caricamento vista asincrono);
        - navigazione tra cartelle ricordate e non ricordate nel secondo pannello;
        - modifica vista/zoom su cartella ricordata (sia da pannello attivo che inattivo);
        - comando «Ricorda» e «Dimentica» dal secondo pannello e sincronizzazione tra pannelli."""
        gfile_a = Gio.File.new_for_path(self.dir_a)
        gfile_b = Gio.File.new_for_path(self.dir_b)
        gfile_c = Gio.File.new_for_path(self.dir_c)

        # alpha è ricordata come grid:large (default globale: list:small)
        self.saved_store[gfile_a.get_uri()] = ("grid", "large")

        win = FakeNautilusWindow(self.settings_bundle, self.dir_a)
        fv_mgr = self._make_manager(win)
        self.assertEqual(nfv.read_state(win.left_slot.files_view), ("grid", "large"))

        anchors = nsv.find_split_anchors(win)
        split_mgr = FakeSplitManager()
        ws = nsv.WindowSplitView(split_mgr, win, anchors)
        split_mgr.windows[hash(win)] = ws

        created_slots = []

        def _make_right_slot():
            s = FakeSlot(self.settings_bundle, initial_path=None, defer_view=True)
            created_slots.append(s)
            return s

        nsv.create_nautilus_slot = _make_right_slot
        nsv.collect_managed_shortcut_controllers = lambda _s: []

        # 1. Apri Split View con F3 (activate_secondary=False): active-slot resta left_slot,
        #    il pannello destro carica alpha in modo asincrono e deve comunque ricevere grid:large.
        self.assertTrue(ws.open_split(activate_secondary=False))
        right_slot = created_slots[0]
        _drain_main_loop()
        self.assertIn(hash(right_slot), fv_mgr.slots)
        self.assertTrue(fv_mgr.slots[hash(right_slot)]["pending_apply"])

        # Nautilus completa la creazione di FilesView e imposta loading=False
        right_slot.finish_deferred_load()
        _drain_main_loop()
        self.assertEqual(nfv.read_state(right_slot.files_view), ("grid", "large"))
        self.assertFalse(fv_mgr.slots[hash(right_slot)]["pending_apply"])
        self.assertEqual(fv_mgr.default["view"], "list")

        # 2. Navigazione nel pannello destro (anche senza attivarlo) verso cartella senza memoria (beta)
        #    -> torna alla vista predefinita list:small; poi torna su alpha -> riapplica grid:large.
        right_slot.navigate_to(self.dir_b)
        self.assertEqual(nfv.read_state(right_slot.files_view), ("list", "small"))
        right_slot.navigate_to(self.dir_a)
        self.assertEqual(nfv.read_state(right_slot.files_view), ("grid", "large"))

        # 3. Attiva il pannello destro e modifica zoom su cartella ricordata (alpha -> grid:extra-large):
        #    aggiorna la memoria di alpha senza alterare il default globale.
        ws.activate_pane("right")
        self.assertIs(win.get_property("active-slot"), right_slot)
        right_slot.files_view.zoom(1)
        _drain_main_loop()
        self.assertEqual(self.saved_store[gfile_a.get_uri()], ("grid", "extra-large"))
        self.assertEqual(fv_mgr.default["grid"], "medium")
        self.assertEqual(self.settings_bundle["grid"].get_string("default-zoom-level"), "medium")

        # 4. Modifica vista su cartella ricordata verso una vista che coincide col default (list:small):
        #    deve comunque aggiornare la memoria della cartella invece di ignorarla.
        right_slot.files_view.set_view("list", "small", write_settings=True)
        _drain_main_loop()
        self.assertEqual(self.saved_store[gfile_a.get_uri()], ("list", "small"))

        # 5. Zoom su pannello destro INATTIVO (es. Ctrl+scroll mentre il sinistro è attivo):
        #    aggiorna comunque la memoria della cartella del pannello destro.
        ws.activate_pane("left")
        right_slot.files_view.zoom(1)  # list:medium
        _drain_main_loop()
        self.assertEqual(self.saved_store[gfile_a.get_uri()], ("list", "medium"))
        self.assertEqual(fv_mgr.default["list"], "small")

        # 6. «Ricorda» dal secondo pannello su nuova cartella (gamma):
        #    cambia vista prima di ricordare -> il default torna a entry_default e gamma è ricordata.
        ws.activate_pane("right")
        right_slot.navigate_to(self.dir_c)
        self.assertEqual(nfv.read_state(right_slot.files_view), ("list", "small"))
        right_slot.files_view.set_view("grid", "small", write_settings=True)
        _drain_main_loop()
        fv_mgr.remember(gfile_c)
        self.assertEqual(self.saved_store[gfile_c.get_uri()], ("grid", "small"))
        self.assertEqual(fv_mgr.default["view"], "list")
        self.assertEqual(fv_mgr.default["list"], "small")

        # 7. «Dimentica» dal secondo pannello su gamma:
        #    rimuove la memoria e riporta il secondo pannello alla vista predefinita (list:small).
        fv_mgr.forget(gfile_c)
        self.assertNotIn(gfile_c.get_uri(), self.saved_store)
        self.assertEqual(nfv.read_state(right_slot.files_view), ("list", "small"))

        # 8. «Ricorda» dal pannello sinistro sincronizza anche il pannello destro se mostra la stessa cartella.
        win.left_slot.navigate_to(self.dir_b)
        right_slot.navigate_to(self.dir_b)
        ws.activate_pane("left")
        win.left_slot.files_view.set_view("grid", "large", write_settings=True)
        _drain_main_loop()
        fv_mgr.remember(gfile_b)
        self.assertEqual(nfv.read_state(right_slot.files_view), ("grid", "large"))

        ws.cleanup()
        win.destroy()


if __name__ == "__main__":
    unittest.main()
