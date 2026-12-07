import os
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk  # type: ignore  # noqa: E402

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "extensions")))
import nautilus_preview_panel as npp


class PureLogicTests(unittest.TestCase):
    def test_format_helpers(self):
        self.assertEqual(npp.format_size(1500, decimal_point=","), "1,5 kB")
        self.assertEqual(npp.format_size(1500, decimal_point="."), "1.5 kB")
        self.assertEqual(npp.format_duration(65), "1:05")
        self.assertEqual(npp.format_duration(3661), "1:01:01")
        self.assertTrue(npp.format_permissions(0o100644).startswith("rw-r--r--"))
        self.assertEqual(npp.detect_language({"LANG": "it_IT.UTF-8"}), "it")
        self.assertEqual(npp.detect_language({"LANG": "en_US.UTF-8"}), "en")
        self.assertEqual(npp._("preview_title", lang="en"), "Preview")
        self.assertEqual(npp._("preview_title", lang="it"), "Anteprima")

    def test_is_text_like(self):
        self.assertTrue(npp.is_text_like("text/plain", "/tmp/a.txt"))
        self.assertTrue(npp.is_text_like("application/json", "/tmp/a.json"))
        self.assertTrue(npp.is_text_like("", "/tmp/Makefile"))
        self.assertTrue(npp.is_text_like("", "/tmp/script.py"))
        self.assertFalse(npp.is_text_like("application/octet-stream", "/tmp/blob.bin"))

    def test_read_text_snippet_and_binary_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            txt = os.path.join(tmp, "hello.py")
            with open(txt, "w", encoding="utf-8") as f:
                f.write("print('ciao')\n" * 10)
            content, trunc = npp.read_text_snippet(txt, max_lines=5)
            self.assertIsNotNone(content)
            self.assertTrue(trunc)
            self.assertEqual(len(content.splitlines()), 5)

            binary = os.path.join(tmp, "bin.dat")
            with open(binary, "wb") as f:
                f.write(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")
            content, _ = npp.read_text_snippet(binary)
            self.assertIsNone(content)

    def test_quick_dir_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "sub"))
            with open(os.path.join(tmp, "a.txt"), "w", encoding="utf-8") as f:
                f.write("hello")
            summary = npp.quick_dir_summary(tmp)
            self.assertEqual(summary["files"], 1)
            self.assertEqual(summary["dirs"], 1)
            self.assertEqual(summary["bytes"], 5)
            self.assertEqual(summary["sample"][0], ("sub", True))

    def test_config_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "config.json")
            self.assertEqual(
                npp.load_config(p),
                {"width": npp.DEFAULT_WIDTH, "visible": False, "auto_folders": []},
            )
            pics = os.path.join(tmp, "Pictures")
            os.makedirs(pics)
            npp.save_config({"width": 380, "visible": True, "auto_folders": [pics]}, p)
            self.assertEqual(
                npp.load_config(p),
                {"width": 380, "visible": True, "auto_folders": [os.path.realpath(pics)]},
            )

    def test_match_auto_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            pics = os.path.join(tmp, "Pictures")
            sub = os.path.join(pics, "2026")
            other = os.path.join(tmp, "Pictures2")
            os.makedirs(sub)
            os.makedirs(other)
            self.assertEqual(npp.match_auto_folder(pics, [pics]), os.path.realpath(pics))
            self.assertEqual(npp.match_auto_folder(sub, [pics]), os.path.realpath(pics))
            self.assertIsNone(npp.match_auto_folder(other, [pics]))

    def test_remote_mount_detection_includes_autofs(self):
        with tempfile.TemporaryDirectory() as tmp:
            mf = os.path.join(tmp, "mounts")
            with open(mf, "w", encoding="utf-8") as f:
                f.write("/dev/nvme0n1p2 / btrfs rw 0 0\n")
                f.write("systemd-1 /home/alice/GDrive autofs rw 0 0\n")
                f.write("gdrive: /home/alice/My\\040Drive fuse.rclone rw 0 0\n")
            mounts = npp._read_remote_mounts(mf)
            self.assertTrue(npp._path_on_mounts("/home/alice/GDrive/Shared", mounts))
            self.assertTrue(npp._path_on_mounts("/home/alice/My Drive/file.pdf", mounts))
            self.assertFalse(npp._path_on_mounts("/home/alice/Documents", mounts))


class FakeManager:
    def __init__(self):
        self.config = {"width": 320, "visible": False, "auto_folders": []}
        self.windows = {}
        self.executor = ThreadPoolExecutor(max_workers=1)
        self.thumbnail_factory = None

    def set_visible_config(self, visible):
        self.config["visible"] = bool(visible)

    def add_auto_folder(self, path):
        nf = npp.norm_folder(path)
        if nf and nf not in self.config["auto_folders"]:
            self.config["auto_folders"].append(nf)
        self.config["visible"] = False

    def remove_auto_folder(self, path):
        nf = npp.norm_folder(path)
        self.config["auto_folders"] = [f for f in self.config["auto_folders"] if f != nf]

    def schedule_width_save(self, w):
        self.config["width"] = w

    def forget_window(self, win):
        self.windows.pop(hash(win), None)


class GtkIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Gtk.init()
        Adw.init()

    def test_mount_and_coexistence_with_terminal_and_statusbar(self):
        """Verifica che il pannello anteprima si agganci dentro l'area file accanto a
        AdwTabView, anche quando nautilus-terminal ha già avvolto AdwTabView in un Paned."""
        win = Adw.ApplicationWindow()
        split = Adw.OverlaySplitView()
        split.set_sidebar(Gtk.Box())
        content_tv = Adw.ToolbarView()
        term_paned = Gtk.Paned.new(Gtk.Orientation.VERTICAL)
        tab_view = Adw.TabView()
        term_paned.set_start_child(tab_view)
        term_paned.set_end_child(Gtk.Box())
        content_tv.set_content(term_paned)
        content_tv.add_bottom_bar(Gtk.Box())  # simula nautilus-statusbar
        split.set_content(content_tv)
        win.set_content(split)

        anchor = npp.find_preview_anchors(win)
        self.assertIs(anchor, tab_view)

        mgr = FakeManager()
        wp = npp.WindowPreviewPanel(mgr, win, anchor)
        self.assertFalse(wp.is_visible())
        self.assertIsInstance(term_paned.get_start_child(), Gtk.Paned)
        self.assertIs(term_paned.get_start_child().get_start_child(), tab_view)
        self.assertIs(term_paned.get_start_child().get_end_child(), wp.panel)

        wp.show()
        self.assertTrue(wp.is_visible())
        wp.hide()
        self.assertFalse(wp.is_visible())

        wp.cleanup()
        mgr.executor.shutdown(wait=False)
        win.destroy()

    def test_remote_file_skips_content_download(self):
        """Su mount remoto/FUSE show_single_file non deve leggere/scaricare il file."""
        win = Adw.ApplicationWindow()
        tv = Adw.ToolbarView()
        tab_view = Adw.TabView()
        tv.set_content(tab_view)
        win.set_content(tv)

        mgr = FakeManager()
        wp = npp.WindowPreviewPanel(mgr, win, tab_view)
        with tempfile.TemporaryDirectory() as tmp:
            sample = os.path.join(tmp, "note.txt")
            with open(sample, "w", encoding="utf-8") as f:
                f.write("hello remote")
            # Simula che `tmp` sia un mount FUSE/rclone
            wp._remote_mounts = [tmp]
            wp._mounts_checked = 1e18

            dispatched = []
            wp._load_text_idle = lambda *a: dispatched.append(("text", a)) or False
            wp._load_image_idle = lambda *a: dispatched.append(("image", a)) or False
            wp._load_pdf_idle = lambda *a: dispatched.append(("pdf", a)) or False
            wp._load_media_idle = lambda *a: dispatched.append(("media", a)) or False
            def fake_thumb(*a):
                wp.work_idle_source = 0
                dispatched.append(("thumb", a))
                return False

            wp._load_thumbnail_idle = fake_thumb

            wp.show_single_file(npp.Gio.File.new_for_path(sample))
            ctx = npp.GLib.MainContext.default()
            for _ in range(20):
                if dispatched or not ctx.pending():
                    break
                ctx.iteration(False)

            self.assertEqual(len(dispatched), 1)
            self.assertEqual(dispatched[0][0], "thumb")
            self.assertIs(dispatched[0][1][-1], False)  # generate=False

        wp.cleanup()
        mgr.executor.shutdown(wait=False)
        win.destroy()


if __name__ == "__main__":
    unittest.main()
