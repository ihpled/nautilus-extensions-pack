import os
import sys
import tempfile
import unittest

import gi

gi.require_version("Gio", "2.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Vte", "3.91")

from gi.repository import Adw, Gio, GLib, Gtk  # type: ignore  # noqa: E402

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "extensions")))
import nautilus_terminal as nt


class PureLogicTests(unittest.TestCase):
    def test_local_path_from_term_uri(self):
        hosts = {None, "", "localhost", "workstation", "workstation.local"}
        self.assertEqual(
            nt.local_path_from_term_uri("file:///tmp", hosts),
            "/tmp",
        )
        self.assertEqual(
            nt.local_path_from_term_uri("file://workstation.local/home/alice/my%20dir", hosts),
            "/home/alice/my dir",
        )
        # Host remoto (es. sessione SSH) -> ignorato
        self.assertIsNone(
            nt.local_path_from_term_uri("file://prod-server.example.com/var/log", hosts),
        )
        self.assertIsNone(nt.local_path_from_term_uri("https://example.com/foo", hosts))
        self.assertIsNone(nt.local_path_from_term_uri("", hosts))
        self.assertIsNone(nt.local_path_from_term_uri(None, hosts))

    def test_build_cd_command(self):
        self.assertEqual(
            nt.build_cd_command("/tmp/hello world"),
            b"\x05\x15 cd -- '/tmp/hello world'\n",
        )
        self.assertEqual(
            nt.build_cd_command("/tmp/-weird'dir"),
            b"\x05\x15 cd -- '/tmp/-weird'\"'\"'dir'\n",
        )

    def test_format_display_path(self):
        self.assertEqual(nt.format_display_path("/home/alice", home="/home/alice"), "~")
        self.assertEqual(
            nt.format_display_path("/home/alice/Projects", home="/home/alice"),
            "~/Projects",
        )
        self.assertEqual(
            nt.format_display_path("/home/alice2/foo", home="/home/alice"),
            "/home/alice2/foo",
        )
        self.assertEqual(nt.format_display_path(None, home="/home/alice", lang="it"), "Terminale")
        self.assertEqual(nt.format_display_path(None, home="/home/alice", lang="en"), "Terminal")
        self.assertEqual(nt.detect_language({"LANG": "it_IT.UTF-8"}), "it")
        self.assertEqual(nt.detect_language({"LANG": "en_US.UTF-8", "LC_NUMERIC": "it_IT.UTF-8"}), "en")

    def test_clamp_panel_height(self):
        self.assertEqual(nt.clamp_panel_height(50, 600), nt.MIN_PANEL_HEIGHT)
        self.assertEqual(nt.clamp_panel_height(240, 600), 240)
        self.assertEqual(nt.clamp_panel_height(550, 600), 600 - nt.MIN_FILES_HEIGHT)
        self.assertEqual(nt.clamp_panel_height(240, 0), 240)

    def test_config_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = os.path.join(tmp, "sub", "config.json")
            # Default se il file non esiste
            self.assertEqual(
                nt.load_config(cfg_path),
                {
                    "layout": nt.LAYOUT_CONTENT,
                    "height": nt.DEFAULT_HEIGHT,
                    "visible": False,
                    "auto_folders": [],
                    "smart_copy_paste": False,
                },
            )
            proj = os.path.join(tmp, "Projects")
            os.makedirs(proj)
            nt.save_config(
                {
                    "layout": nt.LAYOUT_FULL,
                    "height": 310,
                    "visible": True,
                    "auto_folders": [proj],
                    "smart_copy_paste": True,
                },
                cfg_path,
            )
            self.assertEqual(
                nt.load_config(cfg_path),
                {
                    "layout": nt.LAYOUT_FULL,
                    "height": 310,
                    "visible": True,
                    "auto_folders": [os.path.realpath(proj)],
                    "smart_copy_paste": True,
                },
            )
            # Valori corrotti -> fallback sicuri
            with open(cfg_path, "w", encoding="utf-8") as f:
                f.write('{"layout": "bogus", "height": 10, "visible": "yes", "auto_folders": 123, "smart_copy_paste": "nope"}')
            self.assertEqual(
                nt.load_config(cfg_path),
                {
                    "layout": nt.LAYOUT_CONTENT,
                    "height": nt.DEFAULT_HEIGHT,
                    "visible": False,
                    "auto_folders": [],
                    "smart_copy_paste": False,
                },
            )

    def test_match_auto_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(tmp, "Dev")
            sub = os.path.join(root, "Proj", "src")
            sibling = os.path.join(tmp, "Dev2")
            os.makedirs(sub)
            os.makedirs(sibling)
            folders = [root]
            self.assertEqual(nt.match_auto_folder(root, folders), os.path.realpath(root))
            self.assertEqual(nt.match_auto_folder(sub, folders), os.path.realpath(root))
            self.assertIsNone(nt.match_auto_folder(sibling, folders))
            self.assertIsNone(nt.match_auto_folder(None, folders))

    def test_gfile_to_local_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            gf = Gio.File.new_for_path(tmp)
            self.assertEqual(nt.gfile_to_local_path(gf), tmp)
            # File non cartella -> None
            fp = os.path.join(tmp, "file.txt")
            with open(fp, "w", encoding="utf-8") as f:
                f.write("x")
            self.assertIsNone(nt.gfile_to_local_path(Gio.File.new_for_path(fp)))
        # Posizione virtuale -> None
        self.assertIsNone(nt.gfile_to_local_path(Gio.File.new_for_uri("trash:///")))
        self.assertIsNone(nt.gfile_to_local_path(None))


class FakeManager:
    def __init__(self, layout=nt.LAYOUT_CONTENT):
        self.config = {"layout": layout, "height": 220, "visible": False, "auto_folders": []}
        self.windows = {}

    def set_visible_config(self, visible):
        self.config["visible"] = bool(visible)

    def add_auto_folder(self, path):
        nf = nt.norm_path(path)
        if nf and nf not in self.config["auto_folders"]:
            self.config["auto_folders"].append(nf)
        self.config["visible"] = False

    def remove_auto_folder(self, path):
        nf = nt.norm_path(path)
        self.config["auto_folders"] = [f for f in self.config["auto_folders"] if f != nf]

    def monospace_font(self):
        return "Monospace 11"

    def toggle_layout(self):
        self.config["layout"] = (
            nt.LAYOUT_FULL if self.config["layout"] == nt.LAYOUT_CONTENT else nt.LAYOUT_CONTENT
        )

    def schedule_height_save(self, h):
        self.config["height"] = h

    def forget_window(self, win):
        self.windows.pop(hash(win), None)


class GtkVteIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Gtk.init()
        Adw.init()

    def build_fake_nautilus_window(self):
        """Replica la gerarchia di NautilusWindow 51.1 da nautilus-window.ui."""
        win = Adw.ApplicationWindow()
        toast = Adw.ToastOverlay()
        overview = Adw.TabOverview()
        split = Adw.OverlaySplitView()
        sidebar_tv = Adw.ToolbarView()
        sidebar_tv.set_content(Gtk.Box())
        split.set_sidebar(sidebar_tv)

        content_tv = Adw.ToolbarView()
        tab_view = Adw.TabView()
        content_tv.set_content(tab_view)
        split.set_content(content_tv)

        overview.set_view(tab_view)
        overview.set_child(split)
        toast.set_child(overview)
        win.set_content(toast)
        return win, overview, split, content_tv, tab_view

    def test_find_anchors_and_live_layout_switch(self):
        win, overview, split, content_tv, tab_view = self.build_fake_nautilus_window()
        anchors = nt.find_layout_anchors(win)
        self.assertIsNotNone(anchors)
        self.assertEqual(anchors, (overview, split, content_tv, tab_view))

        mgr = FakeManager(nt.LAYOUT_CONTENT)
        wt = nt.WindowTerminal(mgr, win, anchors)

        # Parte sempre chiuso, senza shell avviata
        self.assertFalse(wt.is_visible())
        self.assertIsNone(wt.shell_pid)
        self.assertEqual(wt.layout, nt.LAYOUT_CONTENT)
        self.assertIsInstance(content_tv.get_content(), Gtk.Paned)
        self.assertIs(content_tv.get_content().get_start_child(), tab_view)
        self.assertIs(content_tv.get_content().get_end_child(), wt.panel)
        self.assertIs(overview.get_child(), split)

        # Passa live a "full"
        wt.mount(nt.LAYOUT_FULL)
        self.assertEqual(wt.layout, nt.LAYOUT_FULL)
        self.assertIs(content_tv.get_content(), tab_view)
        self.assertIsInstance(overview.get_child(), Gtk.Paned)
        self.assertIs(overview.get_child().get_start_child(), split)
        self.assertIs(overview.get_child().get_end_child(), wt.panel)

        # Torna live a "content"
        wt.mount(nt.LAYOUT_CONTENT)
        self.assertEqual(wt.layout, nt.LAYOUT_CONTENT)
        self.assertIs(overview.get_child(), split)
        self.assertIsInstance(content_tv.get_content(), Gtk.Paned)
        self.assertIs(content_tv.get_content().get_end_child(), wt.panel)

        wt.cleanup()
        win.destroy()
        self.assertTrue(wt.destroyed)

    def test_live_shell_spawn_and_cd_sync(self):
        win, _overview, _split, _content_tv, _tab_view = self.build_fake_nautilus_window()
        anchors = nt.find_layout_anchors(win)
        mgr = FakeManager(nt.LAYOUT_CONTENT)
        wt = nt.WindowTerminal(mgr, win, anchors)

        with tempfile.TemporaryDirectory() as base:
            dir_a = os.path.join(base, "dir a")
            dir_b = os.path.join(base, "dir 'b' -test")
            os.makedirs(dir_a)
            os.makedirs(dir_b)

            loop = GLib.MainLoop()
            observed = []

            def on_cwd(*_args):
                uri = wt._read_terminal_dir_uri()
                p = nt.local_path_from_term_uri(uri, wt.local_hosts)
                if p:
                    observed.append(nt.norm_path(p))
                    if nt.norm_path(p) == nt.norm_path(dir_b):
                        loop.quit()

            if hasattr(nt.Vte, "TERMPROP_CURRENT_DIRECTORY_URI"):
                wt.terminal.connect(
                    f"termprop-changed::{nt.Vte.TERMPROP_CURRENT_DIRECTORY_URI}",
                    on_cwd,
                )
            else:
                wt.terminal.connect("current-directory-uri-changed", on_cwd)

            wt.panel.set_visible(True)
            wt.spawn_shell(dir_a)

            def push_cd():
                if wt.shell_pid is not None and wt.is_shell_idle():
                    wt.sync_nautilus_to_terminal(dir_b)
                    return False
                return True

            GLib.timeout_add(100, push_cd)
            GLib.timeout_add(4000, loop.quit)
            loop.run()

            self.assertIsNotNone(wt.shell_pid)
            self.assertTrue(wt.is_shell_idle())
            self.assertIn(nt.norm_path(dir_b), observed)

            wt.cleanup()
            win.destroy()
            self.assertIsNone(wt.shell_pid)

    def test_auto_folder_pin_reenter_does_not_bounce_to_stale_pending_dir(self):
        """Regressione: pin su Projects -> esci su Home -> rientra in Projects
        non deve inviare un `cd Home` stantio da pending_dir né rimbalzare Nautilus su Home."""
        win, _overview, _split, _content_tv, _tab_view = self.build_fake_nautilus_window()
        anchors = nt.find_layout_anchors(win)
        mgr = FakeManager(nt.LAYOUT_CONTENT)
        wt = nt.WindowTerminal(mgr, win, anchors)

        with tempfile.TemporaryDirectory() as base:
            home_dir = os.path.join(base, "home")
            projects_dir = os.path.join(base, "Projects")
            other_dir = os.path.join(base, "Other")
            os.makedirs(home_dir)
            os.makedirs(projects_dir)
            os.makedirs(other_dir)

            mgr.config["visible"] = False
            mgr.config["auto_folders"] = [projects_dir]

            current_slot_dir = [projects_dir]
            wt.active_local_dir = lambda: current_slot_dir[0]

            # Simula una shell già attiva e idle in Projects (nessun vero processo)
            wt.shell_pid = 999999
            wt.current_term_dir = projects_dir
            wt.is_shell_idle = lambda: True
            pushed = []
            wt.terminal.feed_child = lambda data: pushed.append(data.decode("utf-8"))

            # 1) Entra in Projects -> si apre automaticamente
            wt.handle_nautilus_dir_change(projects_dir)
            self.assertTrue(wt.is_visible())
            self.assertEqual(pushed, [])

            # 2) Esce in Home -> si nasconde e salva pending_dir = home_dir
            current_slot_dir[0] = home_dir
            wt.handle_nautilus_dir_change(home_dir)
            self.assertFalse(wt.is_visible())
            self.assertEqual(wt.pending_dir, home_dir)

            # 3) Rientra in Projects -> si riapre e NON deve inviare `cd home_dir`
            current_slot_dir[0] = projects_dir
            wt.handle_nautilus_dir_change(projects_dir)
            self.assertTrue(wt.is_visible())
            self.assertIsNone(wt.pending_dir)
            self.assertEqual(pushed, [])

            # 4) Eco OSC 7 multipli ravvicinati (A -> B -> C) vengono assorbiti senza rimbalzi
            wt.sync_nautilus_to_terminal(home_dir)
            wt.sync_nautilus_to_terminal(other_dir)
            self.assertTrue(wt._consume_pushed_dir(nt.norm_path(home_dir)))
            self.assertTrue(wt._consume_pushed_dir(nt.norm_path(other_dir)))
            self.assertFalse(wt._consume_pushed_dir(nt.norm_path(home_dir)))

            wt.shell_pid = None  # evita kill su PID finto
            wt.cleanup()
            win.destroy()


if __name__ == "__main__":
    unittest.main()
