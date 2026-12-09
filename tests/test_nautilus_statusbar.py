import os
import sys
import tempfile
import unittest

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk  # type: ignore  # noqa: E402

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "extensions")))
import nautilus_statusbar as nsb


class PureLogicTests(unittest.TestCase):
    def test_format_selection_summary(self):
        self.assertEqual(nsb.format_selection_summary(0, [], lang="it"), "Cartella vuota")
        self.assertEqual(nsb.format_selection_summary(0, [], lang="en"), "Empty folder")
        self.assertEqual(nsb.format_selection_summary(1, [], lang="it"), "1 elemento")
        self.assertEqual(nsb.format_selection_summary(1, [], lang="en"), "1 item")
        self.assertEqual(nsb.format_selection_summary(12, [], lang="it"), "12 elementi")
        self.assertEqual(nsb.format_selection_summary(12, [], lang="en"), "12 items")
        self.assertEqual(
            nsb.format_selection_summary(10, [("README.md", False, 2400)], lang="it"),
            f"«README.md» — {nsb.format_size(2400)}",
        )
        self.assertEqual(
            nsb.format_selection_summary(10, [("src", True, None)], lang="en"),
            "“src” (folder)",
        )
        self.assertEqual(
            nsb.format_selection_summary(
                10, [("agent-plugins", True, None)], lang="en", folder_details="(containing 5 items)"
            ),
            "“agent-plugins” (containing 5 items)",
        )
        self.assertEqual(
            nsb.format_selection_summary(10, [("a", False, 1000), ("b", False, 2000)], lang="it"),
            f"2 file selezionati ({nsb.format_size(3000)})",
        )
        self.assertEqual(
            nsb.format_selection_summary(10, [("d1", True, None), ("d2", True, None)], lang="en"),
            "2 folders selected",
        )
        self.assertEqual(
            nsb.format_selection_summary(
                10,
                [("d1", True, None), ("d2", True, None), ("d3", True, None)],
                lang="en",
                folder_details="(containing a total of 12 items)",
            ),
            "3 folders selected (containing a total of 12 items)",
        )
        self.assertEqual(
            nsb.format_selection_summary(10, [("d1", True, None), ("a", False, 500)], lang="it"),
            "2 selezionati (1 cartella, 1 file — 500 B)",
        )
        self.assertEqual(nsb.detect_language({"LC_MESSAGES": "it_IT.UTF-8"}), "it")
        self.assertEqual(nsb.detect_language({"LANG": "en_US.UTF-8"}), "en")

    def test_disk_usage(self):
        usage = nsb.disk_usage_for_path("/tmp")
        self.assertIsNotNone(usage)
        self.assertGreater(usage["total"], 0)
        self.assertGreaterEqual(usage["fraction"], 0.0)
        self.assertLessEqual(usage["fraction"], 1.0)
        self.assertIsNone(nsb.disk_usage_for_path("/nonexistent-path-xyz"))

        gf = nsb.Gio.File.new_for_path("/tmp")
        info = gf.query_filesystem_info("filesystem::size,filesystem::free,filesystem::used", None)
        async_usage = nsb.disk_usage_from_fs_info(info)
        self.assertIsNotNone(async_usage)
        self.assertGreater(async_usage["total"], 0)
        self.assertGreaterEqual(async_usage["fraction"], 0.0)
        self.assertLessEqual(async_usage["fraction"], 1.0)
        self.assertIsNone(nsb.disk_usage_from_fs_info(None))

    def test_remote_mount_detection(self):
        with tempfile.TemporaryDirectory() as tmp:
            mf = os.path.join(tmp, "mounts")
            with open(mf, "w", encoding="utf-8") as f:
                f.write("systemd-1 /home/alice/GDrive autofs rw 0 0\n")
                f.write("gdrive: /home/alice/GDrive fuse.rclone rw 0 0\n")
            mounts = nsb.read_remote_mounts(mf)
            self.assertTrue(nsb.path_on_mounts("/home/alice/GDrive/Shared", mounts))
            self.assertFalse(nsb.path_on_mounts("/home/alice/Projects", mounts))

    def test_zoom_index(self):
        self.assertEqual(nsb.zoom_index_for_icon_size("grid", 48), 0)
        self.assertEqual(nsb.zoom_index_for_icon_size("grid", 96), 2)
        self.assertEqual(nsb.zoom_index_for_icon_size("grid", 256), 4)
        self.assertEqual(nsb.zoom_index_for_icon_size("list", 16), 0)
        self.assertEqual(nsb.zoom_index_for_icon_size("list", 64), 2)

    def test_config_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "config.json")
            self.assertEqual(nsb.load_config(p), {"visible": True})
            nsb.save_config({"visible": False}, p)
            self.assertEqual(nsb.load_config(p), {"visible": False})


class FakeManager:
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

    def test_attach_with_wrapped_terminal_paned(self):
        """Verifica che la barra di stato si agganci correttamente anche quando
        `nautilus-terminal` ha già avvolto `AdwTabView` in un `Gtk.Paned`."""
        win = Adw.ApplicationWindow()
        toolbar_view = Adw.ToolbarView()
        paned = Gtk.Paned.new(Gtk.Orientation.VERTICAL)
        tab_view = Adw.TabView()
        paned.set_start_child(tab_view)
        paned.set_end_child(Gtk.Box())
        toolbar_view.set_content(paned)
        win.set_content(toolbar_view)

        found = nsb.find_content_toolbar_and_tab_view(win)
        self.assertEqual(found, (toolbar_view, tab_view))

        mgr = FakeManager()
        ws = nsb.WindowStatusbar(mgr, win, toolbar_view, tab_view)
        self.assertTrue(ws.is_visible())
        ws.set_visible(False)
        self.assertFalse(ws.is_visible())
        ws.cleanup()
        win.destroy()

    def test_floating_bar_hiding_and_label_reading(self):
        win = Adw.ApplicationWindow()
        toolbar_view = Adw.ToolbarView()
        tab_view = Adw.TabView()
        toolbar_view.set_content(tab_view)
        win.set_content(toolbar_view)

        mgr = FakeManager()
        ws = nsb.WindowStatusbar(mgr, win, toolbar_view, tab_view)

        # Simula NautilusFloatingBar con Gtk.Label annidate + Gtk.Spinner nascosto
        fb = Gtk.Box()
        spinner = Gtk.Spinner()
        spinner.set_visible(False)
        fb.append(spinner)
        lbl_box = Gtk.Box()
        p_lbl = Gtk.Label(label="")
        d_lbl = Gtk.Label(label="")
        lbl_box.append(p_lbl)
        lbl_box.append(d_lbl)
        fb.append(lbl_box)
        stop_btn = Gtk.Button(label="Stop")
        stop_btn.set_visible(False)
        fb.append(stop_btn)

        ws._attach_floating_bar(fb)
        ws.bound_floating_bar = fb
        # Nascosta via set_child_visible quando statusbar è visibile e non in loading
        self.assertFalse(fb.get_child_visible())

        # Aggiornamento label -> letto correttamente
        p_lbl.set_text("“ferrite” selected")
        d_lbl.set_text("(containing 5 items)")
        self.assertEqual(ws._floating_details, "(containing 5 items)")
        self.assertEqual(ws._resolve_folder_details([("ferrite", True, None)]), "(containing 5 items)")

        # Spinner attivo -> floating bar torna visibile
        spinner.set_visible(True)
        self.assertTrue(fb.get_child_visible())
        spinner.set_visible(False)
        self.assertFalse(fb.get_child_visible())

        # Disattivando la statusbar -> floating bar ripristinata
        ws.set_visible(False)
        self.assertTrue(fb.get_child_visible())

        ws.cleanup()
        win.destroy()


if __name__ == "__main__":
    unittest.main()
