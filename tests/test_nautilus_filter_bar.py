import os
import sys
import tempfile
import unittest

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")
gi.require_version("GObject", "2.0")
from gi.repository import Adw, Gio, GObject, Gtk  # type: ignore  # noqa: E402

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "extensions")))
import nautilus_filter_bar as nfb
import nautilus_statusbar as nsb


class PureLogicTests(unittest.TestCase):
    def test_is_glob_pattern(self):
        self.assertTrue(nfb.is_glob_pattern("*.pdf"))
        self.assertTrue(nfb.is_glob_pattern("img_??.jpg"))
        self.assertTrue(nfb.is_glob_pattern("doc[12].txt"))
        self.assertFalse(nfb.is_glob_pattern("report"))
        self.assertFalse(nfb.is_glob_pattern("file[unclosed"))
        self.assertFalse(nfb.is_glob_pattern(""))

    def test_compile_filter_substring(self):
        matcher, err = nfb.compile_filter("rep")
        self.assertIsNone(err)
        self.assertTrue(matcher("Report_2026.pdf", False))
        self.assertTrue(matcher("my_repo", True))
        self.assertFalse(matcher("notes.txt", False))

        matcher_cs, err = nfb.compile_filter("Rep", case_sensitive=True)
        self.assertIsNone(err)
        self.assertTrue(matcher_cs("Report.pdf", False))
        self.assertFalse(matcher_cs("report.pdf", False))

    def test_compile_filter_glob_and_multi(self):
        matcher, err = nfb.compile_filter("*.pdf")
        self.assertIsNone(err)
        self.assertTrue(matcher("invoice.PDF", False))
        self.assertFalse(matcher("invoice.pdf.bak", False))

        multi, err = nfb.compile_filter("*.jpg; *.png")
        self.assertIsNone(err)
        self.assertTrue(multi("photo.JPG", False))
        self.assertTrue(multi("icon.png", False))
        self.assertFalse(multi("readme.md", False))

        qmark, err = nfb.compile_filter("img_??.png", case_sensitive=True)
        self.assertIsNone(err)
        self.assertTrue(qmark("img_01.png", False))
        self.assertFalse(qmark("img_1.png", False))
        self.assertFalse(qmark("IMG_01.png", False))

    def test_compile_filter_regex_and_errors(self):
        matcher, err = nfb.compile_filter(r"^2026_\d+\.pdf$", regex=True)
        self.assertIsNone(err)
        self.assertTrue(matcher("2026_042.pdf", False))
        self.assertFalse(matcher("2025_042.pdf", False))

        bad, err = nfb.compile_filter(r"[unclosed(", regex=True)
        self.assertIsNone(bad)
        self.assertIsNotNone(err)

        empty, err = nfb.compile_filter("")
        self.assertIsNone(empty)
        self.assertIsNone(err)

    def test_keep_folders(self):
        matcher, err = nfb.compile_filter("*.pdf", keep_folders=True)
        self.assertIsNone(err)
        self.assertTrue(matcher("Archive", True))
        self.assertTrue(matcher("doc.pdf", False))
        self.assertFalse(matcher("notes.txt", False))

    def test_compile_filter_with_color_tags(self):
        # Solo tag (senza testo)
        matcher, err = nfb.compile_filter("", required_tags={"red"})
        self.assertIsNone(err)
        self.assertTrue(matcher("doc.pdf", False, {"red", "blue"}))
        self.assertFalse(matcher("doc.pdf", False, {"blue"}))
        self.assertFalse(matcher("doc.pdf", False, set()))

        # Tag multipli (AND) + glob combinati
        combo, err = nfb.compile_filter("*.pdf", required_tags={"red", "blue"})
        self.assertIsNone(err)
        self.assertTrue(combo("invoice.pdf", False, {"red", "blue", "green"}))
        self.assertFalse(combo("invoice.pdf", False, {"red"}))
        self.assertFalse(combo("notes.txt", False, {"red", "blue"}))

        # keep_folders lascia visibili le cartelle anche senza tag
        kf, err = nfb.compile_filter("", keep_folders=True, required_tags={"red"})
        self.assertIsNone(err)
        self.assertTrue(kf("Subfolder", True, set()))
        self.assertFalse(kf("plain.txt", False, set()))

    def test_format_match_counter(self):
        self.assertEqual(nfb.format_match_counter(5, 20, lang="en"), "5 / 20")
        self.assertEqual(nfb.format_match_counter(5, None, lang="it"), "5 visibili")
        self.assertEqual(nfb.format_match_counter(5, 3, lang="en"), "5 shown")

    def test_config_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "config.json")
            self.assertEqual(
                nfb.load_config(p),
                {"case_sensitive": False, "regex": False, "keep_folders": False, "sticky": False},
            )
            cfg = {"case_sensitive": True, "regex": True, "keep_folders": True, "sticky": False}
            nfb.save_config(cfg, p)
            self.assertEqual(nfb.load_config(p), cfg)


class FakeFileInfo(GObject.GObject):
    def __init__(self, name, is_dir=False):
        super().__init__()
        self._name = name
        self._is_dir = is_dir

    def get_name(self):
        return self._name

    def is_directory(self):
        return self._is_dir


class FakeViewItem(GObject.GObject):
    file = GObject.Property(type=GObject.GObject)

    def __init__(self, name, is_dir=False):
        super().__init__(file=FakeFileInfo(name, is_dir=is_dir))


class FakeSlot(Gtk.Box):
    filter = GObject.Property(type=Gtk.Filter)

    def __init__(self):
        super().__init__()


class FakeManager:
    def __init__(self, with_color_tags=False):
        self.config = {
            "case_sensitive": False,
            "regex": False,
            "keep_folders": False,
            "sticky": False,
        }
        self.windows = {}
        self._with_color_tags = with_color_tags

    def has_color_tags(self):
        return self._with_color_tags

    def update_preferences(self, **kwargs):
        for k, v in kwargs.items():
            if k in self.config:
                self.config[k] = bool(v)

    def forget_window(self, win):
        self.windows.pop(hash(win), None)


class FakeStatusbarManager:
    def __init__(self):
        self.config = {"visible": True}
        self.windows = {}

    def get_show_hidden(self):
        return False

    def set_show_hidden(self, _v):
        pass

    def forget_window(self, win):
        self.windows.pop(hash(win), None)


class GtkIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Gtk.init()
        Adw.init()

    def test_custom_filter_with_gtk_filter_list_model_and_orig_filter(self):
        store = Gio.ListStore.new(FakeViewItem)
        for name, is_dir in [
            ("Docs", True),
            ("report.pdf", False),
            ("notes.txt", False),
            ("secret.pdf", False),
        ]:
            store.append(FakeViewItem(name, is_dir))

        slot = FakeSlot()
        # Simula un filtro preesistente (es. nasconde "secret.pdf")
        orig = Gtk.CustomFilter.new(lambda it: it.get_property("file").get_name() != "secret.pdf")
        slot.set_property("filter", orig)

        flm = Gtk.FilterListModel.new(store, orig)
        slot.bind_property("filter", flm, "filter", GObject.BindingFlags.SYNC_CREATE)
        self.assertEqual(flm.get_n_items(), 3)

        # Monta WindowFilterBar su una finestra di test
        win = Adw.ApplicationWindow()
        toolbar_view = Adw.ToolbarView()
        tab_view = Adw.TabView()
        toolbar_view.set_content(tab_view)
        win.set_content(toolbar_view)

        mgr = FakeManager()
        wb = nfb.WindowFilterBar(mgr, win, toolbar_view, tab_view, None)
        state = wb._state_for_slot(slot)

        # Applica filtro "*.pdf"
        state["text"] = "*.pdf"
        wb._apply_state_to_slot(slot, state)
        names = [flm.get_item(i).get_property("file").get_name() for i in range(flm.get_n_items())]
        self.assertEqual(names, ["report.pdf"])

        # Abilita keep_folders
        state["keep_folders"] = True
        wb._apply_state_to_slot(slot, state)
        names = [flm.get_item(i).get_property("file").get_name() for i in range(flm.get_n_items())]
        self.assertEqual(names, ["Docs", "report.pdf"])

        # Rimuove filtro -> deve ripristinare esattamente `orig`
        state["text"] = ""
        wb._apply_state_to_slot(slot, state)
        self.assertIs(slot.get_property("filter"), orig)
        self.assertEqual(flm.get_n_items(), 3)

        wb.cleanup()
        win.destroy()

    def test_coexistence_with_statusbar_and_terminal_paned(self):
        win = Adw.ApplicationWindow()
        toolbar_view = Adw.ToolbarView()
        paned = Gtk.Paned.new(Gtk.Orientation.VERTICAL)
        tab_view = Adw.TabView()
        paned.set_start_child(tab_view)
        paned.set_end_child(Gtk.Box())
        toolbar_view.set_content(paned)
        win.set_content(toolbar_view)

        found = nfb.find_content_toolbar_and_tab_view(win)
        self.assertEqual(found, (toolbar_view, tab_view, None))

        fb = nfb.WindowFilterBar(FakeManager(with_color_tags=False), win, toolbar_view, tab_view, None)
        sb = nsb.WindowStatusbar(FakeStatusbarManager(), win, toolbar_view, tab_view)
        self.assertFalse(fb.bar.get_visible())
        # Senza nautilus_color_tags installata, il pulsante tag resta nascosto
        self.assertFalse(fb.tags_btn.get_visible())
        self.assertTrue(sb.is_visible())

        fb.cleanup()
        sb.cleanup()
        win.destroy()

    def test_tags_button_visible_only_when_color_tags_loaded(self):
        win = Adw.ApplicationWindow()
        toolbar_view = Adw.ToolbarView()
        tab_view = Adw.TabView()
        toolbar_view.set_content(tab_view)
        win.set_content(toolbar_view)

        fb = nfb.WindowFilterBar(FakeManager(with_color_tags=True), win, toolbar_view, tab_view, None)
        self.assertTrue(fb.tags_btn.get_visible())
        fb.cleanup()
        win.destroy()


if __name__ == "__main__":
    unittest.main()
