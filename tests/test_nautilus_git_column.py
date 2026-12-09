import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "extensions")))
import nautilus_git_column as ngc


class GitColumnTests(unittest.TestCase):
    def test_parse_branch_and_status(self):
        self.assertEqual(ngc.parse_branch("## main...origin/main [ahead 2, behind 1]"), "main ↑2 ↓1")
        self.assertEqual(ngc.parse_branch("## No commits yet on main"), "main")
        self.assertEqual(ngc.parse_branch("## HEAD (no branch)"), "detached")

        porcelain = "## main...origin/main [ahead 1]\0 M src/app.py\0A  new.py\0?? tmp/\0"
        st = ngc.parse_status(porcelain)
        self.assertEqual(st.branch, "main ↑1")
        self.assertEqual(st.label_for("src/app.py", False), "Modified")
        self.assertEqual(st.label_for("new.py", False), "Added")
        self.assertEqual(st.label_for("src", True), "Changes")
        self.assertEqual(st.label_for("tmp", True), "Untracked")
        self.assertEqual(st.display_label_for("src/app.py", False), "M")
        self.assertEqual(st.display_label_for("new.py", False), "A")
        self.assertEqual(st.display_label_for("src", True), "•")
        self.assertEqual(st.display_label_for("tmp", True), "?")
        self.assertEqual(st.summary(), "main ↑1 *3")
        self.assertEqual(
            ngc.compact_branch("feature/very-long-branch-name ↑2"),
            "feature/very-lo… ↑2",
        )
        self.assertTrue(st.has_tracked_changes("src"))
        self.assertFalse(st.has_tracked_changes("tmp"))

    def test_i18n(self):
        self.assertEqual(ngc.detect_language({"LANG": "en_US.UTF-8"}), "en")
        self.assertEqual(ngc.detect_language({"LANG": "it_IT.UTF-8"}), "it")
        self.assertEqual(ngc._("show_changes", lang="en"), "Show Git Changes")
        self.assertEqual(ngc._("show_changes", lang="it"), "Mostra modifiche Git")

    def test_remote_mount_detection_and_menu_skip(self):
        with tempfile.TemporaryDirectory() as td:
            mounts_file = os.path.join(td, "mounts")
            with open(mounts_file, "w", encoding="utf-8") as f:
                f.write("/dev/nvme0n1p2 / btrfs rw 0 0\n")
                f.write("systemd-1 /home/alice/GDrive autofs rw 0 0\n")
                f.write("gdrive: /home/alice/My\\040Drive fuse.rclone rw 0 0\n")
                f.write("//nas/share /mnt/nas cifs rw 0 0\n")
            mounts = ngc.read_remote_mounts(mounts_file)
            self.assertIn("/home/alice/GDrive", mounts)
            self.assertIn("/home/alice/My Drive", mounts)
            self.assertIn("/mnt/nas", mounts)
            self.assertNotIn("/", mounts)
            self.assertTrue(ngc.path_on_mounts("/home/alice/GDrive/Shared/Sub", mounts))
            self.assertFalse(ngc.path_on_mounts("/home/alice/GDrive2/Sub", mounts))

        class FakeLoc:
            def __init__(self, p):
                self._p = p

            def get_path(self):
                return self._p

        class FakeFileInfo:
            def __init__(self, p, is_dir):
                self._loc = FakeLoc(p)
                self._is_dir = is_dir

            def get_uri_scheme(self):
                return "file"

            def is_directory(self):
                return self._is_dir

            def get_location(self):
                return self._loc

        orig_idle = ngc.GLib.idle_add
        ngc.GLib.idle_add = lambda *_a, **_kw: 0
        try:
            prov = ngc.GitColumnProvider()
        finally:
            ngc.GLib.idle_add = orig_idle
        prov._fuse_mounts = ["/home/alice/GDrive"]
        prov._fuse_checked = 1e18
        called = []
        orig_find_root = prov._find_root
        prov._find_root = lambda d: (called.append(d), None)[1]
        try:
            self.assertEqual(prov._folder_items(FakeFileInfo("/home/alice/GDrive/Shared", True)), [])
            self.assertIsNone(prov._diff_target(FakeFileInfo("/home/alice/GDrive/Shared/a.txt", False)))
            self.assertEqual(called, [])
        finally:
            prov._find_root = orig_find_root

    def test_folder_has_git_detection_and_remote_skip(self):
        with tempfile.TemporaryDirectory() as td:
            plain = os.path.join(td, "plain")
            projects = os.path.join(td, "projects")
            repo = os.path.join(projects, "myrepo")
            sub = os.path.join(repo, "src")
            os.makedirs(plain)
            os.makedirs(os.path.join(repo, ".git"))
            os.makedirs(sub)

            self.assertFalse(ngc.folder_has_git(plain))
            self.assertTrue(ngc.folder_has_git(projects))  # contiene sottocartella repo
            self.assertTrue(ngc.folder_has_git(repo))      # radice repo
            self.assertTrue(ngc.folder_has_git(sub))       # dentro un repo
            # Salta cartelle su mount remoti/FUSE
            self.assertFalse(ngc.folder_has_git(projects, is_remote_fn=lambda p: p == projects))
            self.assertFalse(ngc.folder_has_git(projects, is_remote_fn=lambda p: p == repo))


class GitColumnGtkDynamicTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not ngc.Gtk.init_check():
            raise unittest.SkipTest("Display GTK non disponibile")

    def test_dynamic_column_per_pane_tree_view_and_toggle(self):
        """Verifica la visibilità dinamica della colonna Git:
        - nascosta in cartelle senza Git, visibile in cartelle con/dentro un repo;
        - indipendente tra i due pannelli della Split View;
        - resiste ai reset di Nautilus (`apply_columns_settings`);
        - compare in vista ad albero quando si espande un repo;
        - sparisce ovunque disattivando «Git Status» e ricompare riattivandolo."""
        import nautilus_split_view as nsv

        Adw = ngc.Adw
        Gio = ngc.Gio
        GLib = ngc.GLib
        GObject = ngc.GObject
        Gtk = ngc.Gtk

        def drain():
            ctx = GLib.MainContext.default()
            for _ in range(50):
                if not ctx.pending():
                    break
                ctx.iteration(False)

        class FakeSlot(Adw.Bin):
            __gtype_name__ = "NgcTestWindowSlot"
            location = GObject.Property(type=Gio.File)
            title = GObject.Property(type=str, default="")
            loading = GObject.Property(type=bool, default=False)

            def __init__(self, path=None):
                super().__init__()
                self.cv = Gtk.ColumnView()
                self.name_col = Gtk.ColumnViewColumn.new("Name", None)
                self.name_col.set_id("name")
                self.git_col = Gtk.ColumnViewColumn.new("Git", None)
                self.git_col.set_id(ngc.COLUMN_NAME)
                self.git_col.set_visible(False)
                self.cv.append_column(self.name_col)
                self.cv.append_column(self.git_col)
                self.set_child(self.cv)

                grp = Gio.SimpleActionGroup()
                act = Gio.SimpleAction.new("open-location", GLib.VariantType.new("s"))
                act.connect("activate", lambda _a, p: self.navigate_to(Gio.File.new_for_uri(p.get_string()).get_path()))
                grp.add_action(act)
                self.insert_action_group("slot", grp)

                if path:
                    self.navigate_to(path)

            def navigate_to(self, path):
                self.set_property("location", Gio.File.new_for_path(path))
                self.set_property("title", os.path.basename(path) or "/")

        class FakeWin(Adw.ApplicationWindow):
            __gtype_name__ = "NgcTestWindow"
            active_slot = GObject.Property(type=GObject.Object)

            def __init__(self, initial_path):
                super().__init__()
                self.tab_overview = Adw.TabOverview()
                self.split_view = Adw.OverlaySplitView()
                self.content_tv = Adw.ToolbarView()
                self.tab_bar = Adw.TabBar()
                self.tab_view = Adw.TabView()
                self.tab_bar.set_view(self.tab_view)
                self.tab_overview.set_view(self.tab_view)
                self.content_tv.add_top_bar(self.tab_bar)
                self.content_tv.set_content(self.tab_view)
                self.split_view.set_content(self.content_tv)
                self.tab_overview.set_child(self.split_view)
                self.set_content(self.tab_overview)
                self.left_slot = FakeSlot(initial_path)
                self.tab_view.append(self.left_slot)
                self.set_property("active-slot", self.left_slot)

        class FakeApp:
            def __init__(self, win):
                self._win = win

            def get_windows(self):
                return [self._win]

        class FakeSplitMgr:
            def __init__(self):
                self.config = {"orientation": nsv.ORIENTATION_HORIZONTAL, "ratio": 0.5, "sidebar_width": None, "split_sidebar_width": None}
                self.windows = {}

            def forget_window(self, w):
                self.windows.pop(hash(w), None)

            def set_orientation(self, o):
                self.config["orientation"] = o

            def set_sidebar_width(self, w, for_split=False):
                pass

            def schedule_ratio_save(self, r):
                self.config["ratio"] = r

        class FakeListSettings(GObject.GObject):
            __gsignals__ = {
                "changed": (GObject.SignalFlags.RUN_LAST | GObject.SignalFlags.DETAILED, None, (str,)),
            }

            def __init__(self, cols):
                super().__init__()
                self._cols = list(cols)

            def get_strv(self, _key):
                return list(self._cols)

            def set_strv(self, key, value):
                self._cols = list(value)
                self.emit(f"changed::{key}", key)

        with tempfile.TemporaryDirectory() as td:
            plain = os.path.join(td, "plain")
            parent_of_projects = os.path.join(td, "dev")
            projects = os.path.join(parent_of_projects, "projects")
            repo = os.path.join(projects, "app")
            os.makedirs(plain)
            os.makedirs(os.path.join(repo, ".git"))

            orig_win, orig_slot = ngc.WINDOW_TYPE, ngc.SLOT_TYPE
            orig_idle = ngc.GLib.idle_add
            orig_create = nsv.create_nautilus_slot
            orig_collect = nsv.collect_managed_shortcut_controllers
            created = []
            try:
                ngc.WINDOW_TYPE = "NgcTestWindow"
                ngc.SLOT_TYPE = "NgcTestWindowSlot"
                ngc.GLib.idle_add = lambda *_a, **_kw: 0
                prov = ngc.GitColumnProvider()
                ngc.GLib.idle_add = orig_idle
                # Collega un GSettings mock per isolare i test da dconf di sistema.
                fake_list_settings = FakeListSettings(["name", ngc.COLUMN_NAME])
                prov._list_settings = fake_list_settings
                prov._enabled = True
                fake_list_settings.connect(
                    "changed::default-visible-columns", prov._on_default_columns_changed
                )
                # Fuori dal processo Nautilus, Nautilus.FileInfo.lookup non è inizializzato.
                prov._invalidate_open_locations = lambda: False

                win = FakeWin(plain)
                prov._app = FakeApp(win)
                prov._attach_window(win)
                drain()

                # Cartella senza Git -> colonna nascosta
                self.assertFalse(win.left_slot.git_col.get_visible())

                # Apri Split View sul repo (senza attivare il pannello destro):
                # sinistro resta nascosto (plain), destro mostra la colonna Git (projects)!
                anchors = nsv.find_split_anchors(win)
                ws = nsv.WindowSplitView(FakeSplitMgr(), win, anchors)

                def _make_right():
                    s = FakeSlot()
                    created.append(s)
                    return s

                nsv.create_nautilus_slot = _make_right
                nsv.collect_managed_shortcut_controllers = lambda _s: []

                self.assertTrue(ws.open_split(target_uri=Gio.File.new_for_path(projects).get_uri(), activate_secondary=False))
                right_slot = created[0]
                drain()
                self.assertFalse(win.left_slot.git_col.get_visible())
                self.assertTrue(right_slot.git_col.get_visible())

                # Simula Nautilus che resetta la colonna (apply_columns_settings): deve restare True!
                right_slot.git_col.set_visible(False)
                self.assertTrue(right_slot.git_col.get_visible())

                # Vista ad albero: naviga su `dev` (nessun repo diretto -> nascosta),
                # poi `update_file_info_full` scopre `dev/projects/app` -> compare subito!
                win.left_slot.navigate_to(parent_of_projects)
                self.assertFalse(win.left_slot.git_col.get_visible())
                prov._note_git_path(repo)
                drain()
                self.assertTrue(win.left_slot.git_col.get_visible())

                # Deselezionare «Git» da Colonne visibili -> disabilita la funzionalità ovunque!
                fake_list_settings.set_strv("default-visible-columns", ["name"])
                drain()
                self.assertFalse(prov._enabled)
                self.assertFalse(win.left_slot.git_col.get_visible())
                self.assertFalse(right_slot.git_col.get_visible())

                # Riattivare «Git» da Colonne visibili -> riabilita e mostra solo dove c'è un repo!
                fake_list_settings.set_strv("default-visible-columns", ["name", ngc.COLUMN_NAME])
                drain()
                self.assertTrue(prov._enabled)
                self.assertTrue(right_slot.git_col.get_visible())

                # Override per-cartella (colonna disattivata solo su `projects`): rispettato!
                gproj = Gio.File.new_for_path(projects)
                meta_info = Gio.FileInfo()
                meta_info.set_attribute_stringv(ngc.FOLDER_VISIBLE_COLS_KEY, ["name"])
                gproj.set_attributes_from_info(meta_info, Gio.FileQueryInfoFlags.NONE, None)
                try:
                    right_slot.git_col.set_visible(False)
                    self.assertFalse(right_slot.git_col.get_visible())
                finally:
                    gproj.set_attribute(
                        ngc.FOLDER_VISIBLE_COLS_KEY,
                        Gio.FileAttributeType.INVALID,
                        None,
                        Gio.FileQueryInfoFlags.NONE,
                        None,
                    )

                ws.cleanup()
                win.destroy()
            finally:
                ngc.WINDOW_TYPE = orig_win
                ngc.SLOT_TYPE = orig_slot
                ngc.GLib.idle_add = orig_idle
                nsv.create_nautilus_slot = orig_create
                nsv.collect_managed_shortcut_controllers = orig_collect


if __name__ == "__main__":
    unittest.main()
