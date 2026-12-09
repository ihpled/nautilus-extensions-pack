import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "extensions")))
import nautilus_color_tags as nct


class ColorTagsTests(unittest.TestCase):
    def test_parse_and_serialize_canonical_order(self):
        self.assertEqual(nct.parse_tags("blue, red, invalid, red, GREEN"), ["red", "green", "blue"])
        self.assertEqual(nct.parse_tags(""), [])
        self.assertEqual(nct.parse_tags(None), [])
        self.assertEqual(nct.serialize_tags(["purple", "red", "bogus"]), "red,purple")
        self.assertEqual(nct.serialize_tags([]), "")

    def test_toggle_tag_for_selection(self):
        # Nessuno ha "red" -> aggiunge a tutti
        self.assertEqual(
            nct.toggle_tag_for_selection([[], ["blue"]], "red"),
            [["red"], ["red", "blue"]],
        )
        # Solo alcuni hanno "red" -> aggiunge a tutti
        self.assertEqual(
            nct.toggle_tag_for_selection([["red"], ["blue"]], "red"),
            [["red"], ["red", "blue"]],
        )
        # Tutti hanno "red" -> rimuove da tutti
        self.assertEqual(
            nct.toggle_tag_for_selection([["red"], ["red", "blue"]], "red"),
            [[], ["blue"]],
        )

    def test_format_column_and_menu_labels(self):
        self.assertEqual(nct.format_tags_column([], lang="en"), "")
        self.assertEqual(nct.format_tags_column(["red"], lang="it"), "🔴 Rosso")
        self.assertEqual(nct.format_tags_column(["blue", "red"], lang="en"), "🔴🔵 Red, Blue")
        self.assertEqual(
            nct.format_tags_column(["red"], custom_labels={"red": "Urgent"}, lang="en"),
            "🔴 Urgent",
        )
        self.assertEqual(nct.format_menu_item_label("green", "all", lang="it"), "✓ 🟢 Verde")
        self.assertEqual(nct.format_menu_item_label("green", "some", lang="it"), "– 🟢 Verde")
        self.assertEqual(nct.format_menu_item_label("green", "none", lang="it"), "🟢 Verde")

    def test_custom_labels_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "config.json")
            self.assertEqual(nct.load_custom_labels(p), {})
            with open(p, "w", encoding="utf-8") as f:
                json.dump({"labels": {"red": "Urgente", "unknown": "Ignore"}}, f)
            self.assertEqual(nct.load_custom_labels(p), {"red": "Urgente"})

    def test_gvfs_metadata_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "tagged.txt")
            open(p, "w").close()
            gf = nct.Gio.File.new_for_path(p)
            self.assertEqual(nct.read_file_tags(gf), [])
            self.assertTrue(nct.write_file_tags(gf, ["blue", "red"]))
            self.assertEqual(nct.read_file_tags(gf), ["red", "blue"])
            self.assertTrue(nct.write_file_tags(gf, []))
            self.assertEqual(nct.read_file_tags(gf), [])

    def test_folder_has_tags_and_remote_skip(self):
        with tempfile.TemporaryDirectory() as tmp:
            fp = os.path.join(tmp, "doc.txt")
            open(fp, "w").close()
            gf = nct.Gio.File.new_for_path(fp)
            self.assertFalse(nct.folder_has_tags(tmp))
            self.assertTrue(nct.write_file_tags(gf, ["green"]))
            self.assertTrue(nct.folder_has_tags(tmp))
            self.assertFalse(nct.folder_has_tags(tmp, is_remote_fn=lambda p: p == tmp))
            self.assertTrue(nct.write_file_tags(gf, []))
            self.assertFalse(nct.folder_has_tags(tmp))


class ColorTagsGtkDynamicTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not nct.HAS_GTK or not nct.Gtk.init_check():
            raise unittest.SkipTest("Display GTK non disponibile")

    def test_dynamic_tags_column_per_pane_and_live_toggle(self):
        """Verifica la visibilità dinamica della colonna Tag:
        - nascosta in cartelle senza tag, visibile in cartelle con almeno un file taggato;
        - indipendente tra i due pannelli della Split View;
        - compare dal vivo aggiungendo il primo tag e scompare rimuovendo l'ultimo;
        - resiste ai reset di Nautilus (`apply_columns_settings`)."""
        import nautilus_split_view as nsv

        Adw = nct.Adw
        Gio = nct.Gio
        GLib = nct.GLib
        GObject = nct.GObject
        Gtk = nct.Gtk

        def drain():
            ctx = GLib.MainContext.default()
            for _ in range(50):
                if not ctx.pending():
                    break
                ctx.iteration(False)

        class FakeSlot(Adw.Bin):
            __gtype_name__ = "NctTestWindowSlot"
            location = GObject.Property(type=Gio.File)
            title = GObject.Property(type=str, default="")
            loading = GObject.Property(type=bool, default=False)

            def __init__(self, path=None):
                super().__init__()
                self.cv = Gtk.ColumnView()
                self.name_col = Gtk.ColumnViewColumn.new("Name", None)
                self.name_col.set_id("name")
                self.tags_col = Gtk.ColumnViewColumn.new("Tags", None)
                self.tags_col.set_id(nct.COLUMN_NAME)
                self.tags_col.set_visible(True)
                self.cv.append_column(self.name_col)
                self.cv.append_column(self.tags_col)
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
            __gtype_name__ = "NctTestWindow"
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

        class FakeFileInfo:
            def __init__(self, gfile=None):
                self.invalidated = 0
                self._gfile = gfile
                self.attrs = {}

            def get_uri_scheme(self):
                return "file"

            def get_location(self):
                return self._gfile

            def add_string_attribute(self, key, val):
                self.attrs[key] = val

            def invalidate_extension_info(self):
                self.invalidated += 1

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
            clean_dir = os.path.join(td, "clean")
            tagged_dir = os.path.join(td, "tagged")
            os.makedirs(clean_dir)
            os.makedirs(tagged_dir)
            clean_file = os.path.join(clean_dir, "a.txt")
            tagged_file = os.path.join(tagged_dir, "b.txt")
            open(clean_file, "w").close()
            open(tagged_file, "w").close()

            gf_clean = Gio.File.new_for_path(clean_file)
            gf_tagged = Gio.File.new_for_path(tagged_file)
            nct.write_file_tags(gf_tagged, ["blue"])

            orig_win, orig_slot = nct.WINDOW_TYPE, nct.SLOT_TYPE
            orig_idle = nct.GLib.idle_add
            orig_create = nsv.create_nautilus_slot
            orig_collect = nsv.collect_managed_shortcut_controllers
            created = []
            try:
                nct.WINDOW_TYPE = "NctTestWindow"
                nct.SLOT_TYPE = "NctTestWindowSlot"
                nct.GLib.idle_add = lambda *_a, **_kw: 0
                ext = nct.ColorTagsExtension()
                nct.GLib.idle_add = orig_idle
                fake_list_settings = FakeListSettings(["name", nct.COLUMN_NAME])
                ext._list_settings = fake_list_settings
                ext._enabled = True
                fake_list_settings.connect(
                    "changed::default-visible-columns", ext._on_default_columns_changed
                )
                ext._invalidate_open_locations = lambda: False

                win = FakeWin(clean_dir)
                ext._app = FakeApp(win)
                ext._attach_window(win)
                drain()

                # Cartella senza tag -> colonna nascosta anche se in origine era True
                self.assertFalse(win.left_slot.tags_col.get_visible())

                # Simula Nautilus che prova a riattivarla (es. presente in default-visible-columns)
                win.left_slot.tags_col.set_visible(True)
                self.assertFalse(win.left_slot.tags_col.get_visible())

                # Apri Split View su cartella con file taggato: sinistro nascosto, destro visibile!
                anchors = nsv.find_split_anchors(win)
                ws = nsv.WindowSplitView(FakeSplitMgr(), win, anchors)

                def _make_right():
                    s = FakeSlot()
                    created.append(s)
                    return s

                nsv.create_nautilus_slot = _make_right
                nsv.collect_managed_shortcut_controllers = lambda _s: []

                self.assertTrue(ws.open_split(target_uri=Gio.File.new_for_path(tagged_dir).get_uri(), activate_secondary=False))
                right_slot = created[0]
                drain()
                self.assertFalse(win.left_slot.tags_col.get_visible())
                self.assertTrue(right_slot.tags_col.get_visible())

                # Aggiungi il primo tag in clean_dir -> la colonna Tag compare dal vivo nel pannello sinistro!
                fi = FakeFileInfo(gf_clean)
                ext._on_toggle_color([(fi, gf_clean)], "red")
                drain()
                self.assertEqual(fi.invalidated, 1)
                self.assertTrue(win.left_slot.tags_col.get_visible())

                # Rimuovi l'ultimo tag in clean_dir -> la colonna Tag scompare dal vivo!
                ext._on_clear_all([(fi, gf_clean)])
                drain()
                self.assertFalse(win.left_slot.tags_col.get_visible())
                self.assertTrue(right_slot.tags_col.get_visible())

                # Deselezionare «Tag» da Colonne visibili -> disabilita colonna, lettura metadati e menu!
                fi_tagged = FakeFileInfo(gf_tagged)
                self.assertEqual(len(ext.get_file_items([fi_tagged])), 1)
                fake_list_settings.set_strv("default-visible-columns", ["name"])
                drain()
                self.assertFalse(ext._enabled)
                self.assertFalse(right_slot.tags_col.get_visible())
                self.assertEqual(ext.get_file_items([fi_tagged]), [])
                ext.update_file_info(fi_tagged)
                self.assertEqual(fi_tagged.attrs[nct.COLUMN_ATTR], "")

                # Riattivare «Tag» da Colonne visibili -> ripristina visibilità dinamica e menu!
                fake_list_settings.set_strv("default-visible-columns", ["name", nct.COLUMN_NAME])
                drain()
                self.assertTrue(ext._enabled)
                self.assertFalse(win.left_slot.tags_col.get_visible())
                self.assertTrue(right_slot.tags_col.get_visible())
                self.assertEqual(len(ext.get_file_items([fi_tagged])), 1)

                # Override per-cartella (Tag nascosto solo su tagged_dir): rispettato!
                gtagged = Gio.File.new_for_path(tagged_dir)
                meta_info = Gio.FileInfo()
                meta_info.set_attribute_stringv(nct.FOLDER_VISIBLE_COLS_KEY, ["name"])
                gtagged.set_attributes_from_info(meta_info, Gio.FileQueryInfoFlags.NONE, None)
                try:
                    right_slot.tags_col.set_visible(False)
                    self.assertFalse(right_slot.tags_col.get_visible())
                finally:
                    gtagged.set_attribute(
                        nct.FOLDER_VISIBLE_COLS_KEY,
                        Gio.FileAttributeType.INVALID,
                        None,
                        Gio.FileQueryInfoFlags.NONE,
                        None,
                    )

                ws.cleanup()
                win.destroy()
            finally:
                nct.write_file_tags(gf_clean, [])
                nct.write_file_tags(gf_tagged, [])
                nct.WINDOW_TYPE = orig_win
                nct.SLOT_TYPE = orig_slot
                nct.GLib.idle_add = orig_idle
                nsv.create_nautilus_slot = orig_create
                nsv.collect_managed_shortcut_controllers = orig_collect


if __name__ == "__main__":
    unittest.main()
