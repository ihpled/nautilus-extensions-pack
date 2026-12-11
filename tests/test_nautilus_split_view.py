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

import nautilus_preview_panel as npp
import nautilus_split_view as nsv
import nautilus_terminal as nt


class PureLogicTests(unittest.TestCase):
    def test_clamp_ratio(self):
        self.assertEqual(nsv.clamp_ratio(0.5), 0.5)
        self.assertEqual(nsv.clamp_ratio(0.01), nsv.MIN_RATIO)
        self.assertEqual(nsv.clamp_ratio(0.99), nsv.MAX_RATIO)
        self.assertEqual(nsv.clamp_ratio("bad"), nsv.DEFAULT_RATIO)
        self.assertEqual(nsv.clamp_ratio(float("nan")), nsv.DEFAULT_RATIO)

    def test_compute_paned_position(self):
        self.assertEqual(nsv.compute_paned_position(0, 0.5), 0)
        self.assertEqual(nsv.compute_paned_position(1000, 0.5), 500)
        # Rispetta la larghezza minima di entrambi i pannelli
        self.assertEqual(nsv.compute_paned_position(1000, 0.05, min_pane=180), 200)
        self.assertEqual(nsv.compute_paned_position(1000, 0.95, min_pane=180), 800)
        # Su finestre molto strette non supera i limiti
        pos = nsv.compute_paned_position(300, 0.5, min_pane=180)
        self.assertEqual(pos, 150)

    def test_config_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = os.path.join(tmp, "config.json")
            # Default quando il file non esiste
            default_cfg = nsv.load_config(cfg_path)
            self.assertEqual(default_cfg["orientation"], nsv.ORIENTATION_HORIZONTAL)
            self.assertEqual(default_cfg["ratio"], nsv.DEFAULT_RATIO)

            # Salvataggio e rilettura
            nsv.save_config(
                {
                    "orientation": nsv.ORIENTATION_VERTICAL,
                    "ratio": 0.35,
                    "sidebar_width": 230,
                    "split_sidebar_width": 165,
                },
                cfg_path,
            )
            loaded = nsv.load_config(cfg_path)
            self.assertEqual(loaded["orientation"], nsv.ORIENTATION_VERTICAL)
            self.assertAlmostEqual(loaded["ratio"], 0.35, places=3)
            self.assertEqual(loaded["sidebar_width"], 230)
            self.assertEqual(loaded["split_sidebar_width"], 165)

            # Valori corrotti degradano in sicurezza
            with open(cfg_path, "w", encoding="utf-8") as f:
                f.write('{"orientation": "diagonal", "ratio": 999, "sidebar_width": 10, "split_sidebar_width": 9999}')
            repaired = nsv.load_config(cfg_path)
            self.assertEqual(repaired["orientation"], nsv.ORIENTATION_HORIZONTAL)
            self.assertEqual(repaired["ratio"], nsv.MAX_RATIO)
            self.assertEqual(repaired["sidebar_width"], nsv.MIN_SIDEBAR_WIDTH)
            self.assertEqual(repaired["split_sidebar_width"], nsv.MAX_SIDEBAR_WIDTH)

    def test_sidebar_width_clamping_and_layout_policy(self):
        self.assertEqual(nsv.clamp_sidebar_width(50), nsv.MIN_SIDEBAR_WIDTH)
        self.assertEqual(nsv.clamp_sidebar_width(900), nsv.MAX_SIDEBAR_WIDTH)
        self.assertEqual(nsv.clamp_sidebar_width(350, total_width=700), 280)
        self.assertIsNone(nsv.clamp_sidebar_width("invalid"))

        # Vista normale senza personalizzazione -> default Nautilus
        self.assertEqual(nsv.resolve_sidebar_layout(False, None, None, 1200), ("default", None))
        # Vista normale con larghezza personalizzata -> fissa
        self.assertEqual(nsv.resolve_sidebar_layout(False, 240, None, 1200), ("fixed", 240))
        # Split orizzontale senza personalizzazione -> compattazione automatica
        kind, val = nsv.resolve_sidebar_layout(True, None, None, 1200)
        self.assertEqual(kind, "split_auto")
        self.assertEqual(val[1], nsv.SPLIT_AUTO_MAX_SIDEBAR_WIDTH)
        # Split orizzontale con sidebar normale già più stretta della soglia -> la rispetta
        self.assertEqual(nsv.resolve_sidebar_layout(True, 160, None, 1200), ("fixed", 160))
        # Split orizzontale con larghezza dedicata -> vince sulla normale
        self.assertEqual(nsv.resolve_sidebar_layout(True, 260, 175, 1200), ("fixed", 175))

    def test_resolve_open_uri(self):
        home = "/home/tester"
        expected_home = Gio.File.new_for_path(home).get_uri()
        self.assertEqual(
            nsv.resolve_open_uri("file:///var/log", home_dir=home),
            "file:///var/log",
        )
        self.assertEqual(
            nsv.resolve_open_uri("x-nautilus-search://0/", home_dir=home),
            expected_home,
        )
        self.assertEqual(
            nsv.resolve_open_uri(None, home_dir=home),
            expected_home,
        )

    def test_build_breadcrumbs(self):
        home = "/home/mauro"
        self.assertEqual(
            nsv.build_breadcrumbs("/home/mauro", home=home, lang="en"),
            [("Home", "/home/mauro", True)],
        )
        self.assertEqual(
            nsv.build_breadcrumbs("/home/mauro/Dev/Pack", home=home, lang="en"),
            [
                ("Home", "/home/mauro", True),
                ("Dev", "/home/mauro/Dev", False),
                ("Pack", "/home/mauro/Dev/Pack", False),
            ],
        )
        self.assertEqual(
            nsv.build_breadcrumbs("/etc/systemd/system", home=home, lang="en"),
            [
                ("/", "/", False),
                ("etc", "/etc", False),
                ("systemd", "/etc/systemd", False),
                ("system", "/etc/systemd/system", False),
            ],
        )
        # Percorso profondo compattato con ellissi
        deep = nsv.build_breadcrumbs(
            "/home/mauro/a/b/c/d/e/f", home=home, max_segments=4, lang="en"
        )
        self.assertEqual(deep[0], ("Home", "/home/mauro", True))
        self.assertEqual(deep[1], ("…", None, False))
        self.assertEqual([s[0] for s in deep[2:]], ["d", "e", "f"])


class FakeSplitManager:
    def __init__(self):
        self.config = {
            "orientation": nsv.ORIENTATION_HORIZONTAL,
            "ratio": 0.5,
            "sidebar_width": None,
            "split_sidebar_width": None,
        }
        self.saved_ratios = []
        self.windows = {}

    def forget_window(self, win):
        self.windows.pop(hash(win), None)

    def set_orientation(self, orient):
        self.config["orientation"] = orient
        for ws in list(self.windows.values()):
            ws.apply_orientation(orient)

    def set_sidebar_width(self, width, for_split=False):
        key = "split_sidebar_width" if for_split else "sidebar_width"
        self.config[key] = nsv.clamp_sidebar_width(width) if width is not None else None
        for ws in list(self.windows.values()):
            ws.apply_sidebar_width()

    def schedule_ratio_save(self, ratio):
        self.config["ratio"] = nsv.clamp_ratio(ratio)
        self.saved_ratios.append(self.config["ratio"])


class FakeSlot(Adw.Bin):
    """Simula un `NautilusWindowSlot` con proprietà `location`/`title`, azione
    `slot.open-location` e un `Gtk.ShortcutController` MANAGED."""

    __gtype_name__ = "NsvTestFakeSlot"

    location = GObject.Property(type=Gio.File)
    title = GObject.Property(type=str, default="")
    loading = GObject.Property(type=bool, default=False)

    def __init__(self, initial_path="/tmp"):
        super().__init__()
        self.set_hexpand(True)
        self.set_vexpand(True)
        self.opened_uris = []

        grp = Gio.SimpleActionGroup()
        act = Gio.SimpleAction.new("open-location", GLib.VariantType.new("s"))
        act.connect("activate", self._on_open_location)
        grp.add_action(act)
        self.insert_action_group("slot", grp)

        self.managed_ctrl = Gtk.ShortcutController()
        self.managed_ctrl.set_scope(Gtk.ShortcutScope.MANAGED)
        self.add_controller(self.managed_ctrl)

        self.local_ctrl = Gtk.ShortcutController()
        self.local_ctrl.set_scope(Gtk.ShortcutScope.LOCAL)
        self.add_controller(self.local_ctrl)

        if initial_path:
            gfile = Gio.File.new_for_path(initial_path)
            self.set_property("location", gfile)
            self.set_property("title", os.path.basename(initial_path) or "/")

    def _on_open_location(self, _action, param):
        uri = param.get_string()
        self.opened_uris.append(uri)
        gfile = Gio.File.new_for_uri(uri)
        self.set_property("location", gfile)
        path = gfile.get_path() or uri
        self.set_property("title", os.path.basename(path) or "/")


class FakeNautilusWindow(Adw.ApplicationWindow):
    """Finestra con la stessa gerarchia widget e proprietà `active-slot` di Nautilus 51."""

    __gtype_name__ = "NsvTestFakeWindow"

    active_slot = GObject.Property(type=GObject.Object)

    def __init__(self):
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

        self.left_slot = FakeSlot("/tmp")
        self.first_page = self.tab_view.append(self.left_slot)
        self.set_property("active-slot", self.left_slot)

        # Simula il comportamento reale di NautilusWindow: al cambio tab aggiorna active-slot
        self.tab_view.connect("notify::selected-page", self._on_selected_page_changed)

    def _on_selected_page_changed(self, tv, _pspec):
        page = tv.get_selected_page()
        if page is not None:
            self.set_property("active-slot", page.get_child())

    def add_tab(self, path="/tmp", select=False):
        slot = FakeSlot(path)
        page = self.tab_view.append(slot)
        if select:
            self.tab_view.set_selected_page(page)
        return page, slot


class GtkIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not Gtk.init_check():
            raise unittest.SkipTest("Display GTK non disponibile")

    def test_mount_coexistence_with_preview_and_terminal_and_unmount(self):
        """Verifica montaggio/smontaggio attorno a tab_view in coesistenza con
        Preview Panel e Terminal Panel, cambio pannello attivo, swap, sync,
        orientamento e isolamento dei ShortcutController MANAGED."""
        win = FakeNautilusWindow()

        # Monta prima Preview Panel e Terminal Panel (come avviene all'avvio)
        npp_mgr = type("M", (), {"config": {"width": 300, "visible": False, "auto_folders": []}, "forget_window": lambda *_: None, "schedule_width_save": lambda *_: None})()
        wp = npp.WindowPreviewPanel(npp_mgr, win, win.tab_view)

        nt_mgr = type("M", (), {"config": {"height": 220, "layout": nt.LAYOUT_CONTENT, "visible": False, "auto_folders": [], "smart_copy_paste": False}, "monospace_font": lambda *_: None, "forget_window": lambda *_: None, "schedule_height_save": lambda *_: None})()
        wt = nt.WindowTerminal(
            nt_mgr, win, (win.tab_overview, win.split_view, win.content_tv, win.tab_view)
        )

        # Adesso aggancia Split View
        anchors = nsv.find_split_anchors(win)
        self.assertIsNotNone(anchors)
        self.assertIs(anchors[1], win.split_view)
        self.assertIs(anchors[3], win.tab_view)

        orig_sb_max = win.split_view.get_max_sidebar_width()
        orig_sb_frac = win.split_view.get_sidebar_width_fraction()

        mgr = FakeSplitManager()
        ws = nsv.WindowSplitView(mgr, win, anchors)
        mgr.windows[hash(win)] = ws

        # Patch factory e collector per usare FakeSlot (al posto del GType C NautilusWindowSlot)
        created_slots = []
        orig_create = nsv.create_nautilus_slot
        orig_collect = nsv.collect_managed_shortcut_controllers
        try:
            def _make_fake_slot():
                s = FakeSlot(None)
                created_slots.append(s)
                return s

            def _collect_fake(slot):
                out = []
                if slot is None:
                    return out
                ctrls = slot.observe_controllers()
                for i in range(ctrls.get_n_items()):
                    c = ctrls.get_item(i)
                    if isinstance(c, Gtk.ShortcutController):
                        out.append(c)
                return out

            nsv.create_nautilus_slot = _make_fake_slot
            nsv.collect_managed_shortcut_controllers = _collect_fake

            # Apri vista divisa verso /var
            var_uri = Gio.File.new_for_path("/var").get_uri()
            ok = ws.open_split(target_uri=var_uri, activate_secondary=False)
            self.assertTrue(ok)
            self.assertTrue(ws.is_open)
            self.assertEqual(len(created_slots), 1)
            right_slot = created_slots[0]
            self.assertEqual(right_slot.opened_uris[-1], var_uri)

            # Preview Panel e Terminal restano montati correttamente intorno a split_paned
            self.assertIs(wp.paned.get_start_child(), ws.split_paned)
            self.assertIs(wt.paned.get_start_child(), wp.paned)

            # In Split View orizzontale la sidebar si stringe automaticamente
            self.assertEqual(win.split_view.get_max_sidebar_width(), nsv.SPLIT_AUTO_MAX_SIDEBAR_WIDTH)
            self.assertAlmostEqual(
                win.split_view.get_sidebar_width_fraction(),
                nsv.SPLIT_AUTO_SIDEBAR_FRACTION,
                places=2,
            )

            # Larghezza personalizzata della sidebar per Split View
            mgr.set_sidebar_width(168, for_split=True)
            self.assertEqual(win.split_view.get_min_sidebar_width(), 168)
            self.assertEqual(win.split_view.get_max_sidebar_width(), 168)

            # Pannello sinistro attivo: solo i suoi controller MANAGED sono MANAGED
            self.assertEqual(ws.active_pane, "left")
            self.assertEqual(win.left_slot.managed_ctrl.get_scope(), Gtk.ShortcutScope.MANAGED)
            self.assertEqual(right_slot.managed_ctrl.get_scope(), Gtk.ShortcutScope.LOCAL)
            # Il controller originariamente LOCAL resta sempre LOCAL
            self.assertEqual(win.left_slot.local_ctrl.get_scope(), Gtk.ShortcutScope.LOCAL)
            self.assertEqual(right_slot.local_ctrl.get_scope(), Gtk.ShortcutScope.LOCAL)

            # Attiva pannello destro: active-slot e scope MANAGED si scambiano
            ws.activate_pane("right")
            self.assertIs(win.get_property("active-slot"), right_slot)
            self.assertEqual(ws.active_pane, "right")
            self.assertEqual(win.left_slot.managed_ctrl.get_scope(), Gtk.ShortcutScope.LOCAL)
            self.assertEqual(right_slot.managed_ctrl.get_scope(), Gtk.ShortcutScope.MANAGED)

            # Swap pannelli: /tmp <-> /var
            ws.swap_panes()
            self.assertEqual(win.left_slot.get_property("location").get_path(), "/var")
            self.assertEqual(right_slot.get_property("location").get_path(), "/tmp")

            # Sync destro -> sinistro: entrambi su /tmp
            ws.sync_to_other_pane("right")
            self.assertEqual(win.left_slot.get_property("location").get_path(), "/tmp")

            # Cambio orientamento live orizzontale -> verticale (sidebar torna alla larghezza normale)
            ws.toggle_orientation()
            self.assertEqual(ws.orientation, nsv.ORIENTATION_VERTICAL)
            self.assertEqual(ws.split_paned.get_orientation(), Gtk.Orientation.VERTICAL)
            self.assertTrue(ws.right_pane_box.has_css_class("nsv-vertical"))
            self.assertEqual(win.split_view.get_max_sidebar_width(), orig_sb_max)
            self.assertAlmostEqual(win.split_view.get_sidebar_width_fraction(), orig_sb_frac, places=2)

            # Chiudi vista divisa: tab_view torna figlio diretto di preview paned,
            # active-slot torna a left_slot e i controller MANAGED sono ripristinati
            ws.close_split()
            self.assertFalse(ws.is_open)
            self.assertIs(wp.paned.get_start_child(), win.tab_view)
            self.assertIs(win.get_property("active-slot"), win.left_slot)
            self.assertEqual(win.left_slot.managed_ctrl.get_scope(), Gtk.ShortcutScope.MANAGED)
            self.assertEqual(win.split_view.get_max_sidebar_width(), orig_sb_max)
        finally:
            nsv.create_nautilus_slot = orig_create
            nsv.collect_managed_shortcut_controllers = orig_collect

        ws.cleanup()
        wt.cleanup()
        wp.cleanup()
        win.destroy()

    def test_per_tab_split_dolphin_style_stack_and_detach(self):
        """Verifica lo split per-scheda (stile Dolphin con Gtk.Stack):
        - tab 1 splittata con pannello destro attivo, tab 2 non splittata, tab 3 splittata indipendente;
        - il cambio tab mostra/nasconde il pannello destro, ripristina il pannello attivo per tab,
          aggiorna toggle_action, sidebar width e isola gli shortcut MANAGED di tutte le tab;
        - la chiusura di una tab splittata (page-detached) libera il suo right_slot senza toccare
          le altre tab; alla chiusura dell'ultima tab splittata split_paned viene smontato."""
        win = FakeNautilusWindow()
        page1 = win.first_page
        slot1 = win.left_slot
        page2, slot2 = win.add_tab("/etc", select=False)
        page3, slot3 = win.add_tab("/usr", select=False)

        orig_sb_max = win.split_view.get_max_sidebar_width()
        anchors = nsv.find_split_anchors(win)
        mgr = FakeSplitManager()
        ws = nsv.WindowSplitView(mgr, win, anchors)
        mgr.windows[hash(win)] = ws

        created_slots = []
        orig_create = nsv.create_nautilus_slot
        orig_collect = nsv.collect_managed_shortcut_controllers
        try:
            def _make_fake_slot():
                s = FakeSlot(None)
                created_slots.append(s)
                return s

            def _collect_fake(slot):
                out = []
                if slot is None:
                    return out
                ctrls = slot.observe_controllers()
                for i in range(ctrls.get_n_items()):
                    c = ctrls.get_item(i)
                    if isinstance(c, Gtk.ShortcutController):
                        out.append(c)
                return out

            nsv.create_nautilus_slot = _make_fake_slot
            nsv.collect_managed_shortcut_controllers = _collect_fake

            # 1. Apri split su Tab 1 (/var) e attiva il pannello destro
            var_uri = Gio.File.new_for_path("/var").get_uri()
            self.assertTrue(ws.open_split(target_uri=var_uri, activate_secondary=True))
            right1 = created_slots[0]
            self.assertTrue(ws.is_open)
            self.assertEqual(ws.active_pane, "right")
            self.assertIs(win.get_property("active-slot"), right1)
            self.assertTrue(ws.toggle_action.get_state().get_boolean())
            self.assertEqual(win.split_view.get_max_sidebar_width(), nsv.SPLIT_AUTO_MAX_SIDEBAR_WIDTH)
            self.assertEqual(slot1.managed_ctrl.get_scope(), Gtk.ShortcutScope.LOCAL)
            self.assertEqual(right1.managed_ctrl.get_scope(), Gtk.ShortcutScope.MANAGED)

            # 2. Passa a Tab 2 (NON splittata): il pannello destro si nasconde,
            #    la sidebar torna normale, active-slot va su slot2 e right1 resta LOCAL
            win.tab_view.set_selected_page(page2)
            self.assertFalse(ws.is_open)
            self.assertIsNone(ws.right_slot)
            self.assertIsNotNone(ws.split_paned)  # resta montato perché Tab 1 è ancora splittata
            self.assertFalse(ws.right_pane_box.get_visible())
            self.assertFalse(ws.left_header.box.get_visible())
            self.assertFalse(ws.toggle_action.get_state().get_boolean())
            self.assertIs(win.get_property("active-slot"), slot2)
            self.assertEqual(win.split_view.get_max_sidebar_width(), orig_sb_max)
            self.assertEqual(slot2.managed_ctrl.get_scope(), Gtk.ShortcutScope.MANAGED)
            self.assertEqual(right1.managed_ctrl.get_scope(), Gtk.ShortcutScope.LOCAL)

            # 3. Torna a Tab 1: riappare lo stesso right1 nello stack e ripristina active_pane="right"
            win.tab_view.set_selected_page(page1)
            self.assertTrue(ws.is_open)
            self.assertIs(ws.right_slot, right1)
            self.assertIs(ws.right_stack.get_visible_child(), right1)
            self.assertTrue(ws.right_pane_box.get_visible())
            self.assertTrue(ws.left_header.box.get_visible())
            self.assertEqual(ws.active_pane, "right")
            self.assertIs(win.get_property("active-slot"), right1)
            self.assertTrue(ws.toggle_action.get_state().get_boolean())
            self.assertEqual(win.split_view.get_max_sidebar_width(), nsv.SPLIT_AUTO_MAX_SIDEBAR_WIDTH)
            self.assertEqual(slot1.managed_ctrl.get_scope(), Gtk.ShortcutScope.LOCAL)
            self.assertEqual(right1.managed_ctrl.get_scope(), Gtk.ShortcutScope.MANAGED)

            # 4. Passa a Tab 3 e apri una seconda vista divisa indipendente (/opt) con focus a sinistra
            win.tab_view.set_selected_page(page3)
            self.assertFalse(ws.is_open)
            opt_uri = Gio.File.new_for_path("/opt").get_uri()
            self.assertTrue(ws.open_split(target_uri=opt_uri, activate_secondary=False))
            right3 = created_slots[1]
            self.assertIsNot(right3, right1)
            self.assertTrue(ws.is_open)
            self.assertIs(ws.right_slot, right3)
            self.assertIs(ws.right_stack.get_visible_child(), right3)
            self.assertEqual(ws.active_pane, "left")
            self.assertIs(win.get_property("active-slot"), slot3)
            # Solo slot3 è MANAGED; sia right3 che right1 (in background) sono LOCAL
            self.assertEqual(slot3.managed_ctrl.get_scope(), Gtk.ShortcutScope.MANAGED)
            self.assertEqual(right3.managed_ctrl.get_scope(), Gtk.ShortcutScope.LOCAL)
            self.assertEqual(right1.managed_ctrl.get_scope(), Gtk.ShortcutScope.LOCAL)

            # 5. Chiudi solo la vista divisa su Tab 3 (F3): Tab 1 resta splittata nello stack
            ws.close_split()
            self.assertFalse(ws.is_open)
            self.assertIsNotNone(ws.split_paned)
            self.assertFalse(ws.right_pane_box.get_visible())
            self.assertNotIn(hash(page3), ws.tab_splits)
            self.assertIn(hash(page1), ws.tab_splits)
            self.assertIsNone(right3.get_parent())

            # 6. Ri-seleziona Tab 1 (ancora splittata con right1 attivo) e poi chiudi la scheda Tab 1:
            #    page-detached deve liberare right1 e smontare split_paned (ultima tab splittata)
            win.tab_view.set_selected_page(page1)
            self.assertTrue(ws.is_open)
            self.assertIs(win.get_property("active-slot"), right1)

            win.tab_view.close_page(page1)
            self.assertFalse(ws.is_open)
            self.assertEqual(len(ws.tab_splits), 0)
            self.assertIsNone(ws.split_paned)
            self.assertIsNone(right1.get_parent())
            self.assertIs(win.content_tv.get_content(), win.tab_view)
            self.assertEqual(win.split_view.get_max_sidebar_width(), orig_sb_max)
            # active-slot punta a una delle schede rimaste (non al right1 distrutto)
            self.assertIn(win.get_property("active-slot"), (slot2, slot3))
        finally:
            nsv.create_nautilus_slot = orig_create
            nsv.collect_managed_shortcut_controllers = orig_collect

        ws.cleanup()
        win.destroy()


if __name__ == "__main__":
    unittest.main()
