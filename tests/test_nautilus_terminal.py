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
                    "silent_cd": True,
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
                    "silent_cd": False,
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
                    "silent_cd": False,
                },
            )
            # Valori corrotti -> fallback sicuri
            with open(cfg_path, "w", encoding="utf-8") as f:
                f.write('{"layout": "bogus", "height": 10, "visible": "yes", "auto_folders": 123, "smart_copy_paste": "nope", "silent_cd": "invalid"}')
            self.assertEqual(
                nt.load_config(cfg_path),
                {
                    "layout": nt.LAYOUT_CONTENT,
                    "height": nt.DEFAULT_HEIGHT,
                    "visible": False,
                    "auto_folders": [],
                    "smart_copy_paste": False,
                    "silent_cd": True,
                },
            )

    def test_prepare_silent_shell_launch(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Shell non supportata -> nessuna directory temporanea
            argv, envv, state = nt.prepare_silent_shell_launch("/bin/sh", base_env={}, runtime_base=tmp)
            self.assertEqual(argv, ["/bin/sh"])
            self.assertIsNone(envv)
            self.assertIsNone(state)

            # Bash: crea rc.bash e vendor_conf.d per fish (caso `exec fish` in .bashrc)
            argv, envv, state = nt.prepare_silent_shell_launch(
                "/usr/bin/bash",
                base_env={"HOME": "/home/test", "TERM": "dumb", "XDG_DATA_DIRS": "/usr/share"},
                runtime_base=tmp,
            )
            self.assertEqual(argv[0], "/usr/bin/bash")
            self.assertEqual(argv[1], "--rcfile")
            self.assertTrue(os.path.isfile(argv[2]))
            self.assertTrue(
                os.path.isfile(os.path.join(state["dir"], "fish", "vendor_conf.d", "nautilus_terminal.fish"))
            )
            env_map = dict(item.split("=", 1) for item in envv)
            self.assertNotIn("TERM", env_map)
            self.assertEqual(env_map["NAUTILUS_TERMINAL_CD_FILE"], state["cd_file"])
            self.assertEqual(env_map["NAUTILUS_TERMINAL_READY_FILE"], state["ready_file"])
            self.assertTrue(env_map["XDG_DATA_DIRS"].startswith(state["dir"] + ":"))

            # Zsh: imposta ZDOTDIR con .zshenv e .zshrc
            argv, envv, state = nt.prepare_silent_shell_launch(
                "/usr/bin/zsh",
                base_env={"HOME": "/home/test"},
                runtime_base=tmp,
            )
            self.assertEqual(argv, ["/usr/bin/zsh"])
            env_map = dict(item.split("=", 1) for item in envv)
            zdot = env_map["ZDOTDIR"]
            self.assertTrue(os.path.isfile(os.path.join(zdot, ".zshenv")))
            self.assertTrue(os.path.isfile(os.path.join(zdot, ".zshrc")))

            # Fish: usa argv diretto + vendor_conf.d
            argv, envv, state = nt.prepare_silent_shell_launch(
                "/usr/bin/fish",
                base_env={"HOME": "/home/test"},
                runtime_base=tmp,
            )
            self.assertEqual(argv, ["/usr/bin/fish"])
            self.assertTrue(
                os.path.isfile(os.path.join(state["dir"], "fish", "vendor_conf.d", "nautilus_terminal.fish"))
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
    def __init__(self, layout=nt.LAYOUT_CONTENT, silent_cd=True):
        self.config = {
            "layout": layout,
            "height": 220,
            "visible": False,
            "auto_folders": [],
            "smart_copy_paste": False,
            "silent_cd": silent_cd,
        }
        self.windows = {}

    def toggle_silent_cd(self):
        new_val = not bool(self.config.get("silent_cd", True))
        self.config["silent_cd"] = new_val
        for wt in list(self.windows.values()):
            if hasattr(wt, "silent_cd_action"):
                wt.silent_cd_action.set_state(GLib.Variant("b", new_val))

    def toggle_smart_copy_paste(self):
        new_val = not bool(self.config.get("smart_copy_paste", False))
        self.config["smart_copy_paste"] = new_val
        for wt in list(self.windows.values()):
            if hasattr(wt, "smart_cp_action"):
                wt.smart_cp_action.set_state(GLib.Variant("b", new_val))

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
            silent_dir = wt.silent_state["dir"] if wt.silent_state else None

            def push_cd():
                if wt.shell_pid is not None and wt.is_shell_idle():
                    # Attendi che l'hook silenzioso sia pronto (se previsto)
                    if wt.silent_state and not wt._is_silent_cd_ready():
                        return True
                    wt.sync_nautilus_to_terminal(dir_b)
                    return False
                return True

            GLib.timeout_add(100, push_cd)
            GLib.timeout_add(4500, loop.quit)
            loop.run()

            self.assertIsNotNone(wt.shell_pid)
            self.assertTrue(wt.is_shell_idle())
            self.assertIn(nt.norm_path(dir_b), observed)

            # Con silent_cd attivo e shell supportata, nessun comando `cd --` appare sullo schermo
            if wt._is_silent_cd_ready():
                screen, _ = wt.terminal.get_text_range_format(
                    nt.Vte.Format.TEXT, 0, 0, 12, 160
                )
                self.assertNotIn("cd --", screen)

            # Disattivando silent_cd live dal menu contestuale, torna al comando `cd --` classico
            mgr.windows[hash(win)] = wt
            mgr.toggle_silent_cd()
            self.assertFalse(mgr.config["silent_cd"])
            self.assertFalse(wt.silent_cd_action.get_state().get_boolean())

            fed = []
            orig_feed = wt.terminal.feed_child
            wt.terminal.feed_child = lambda data: fed.append(data)
            try:
                wt.sync_nautilus_to_terminal(dir_a)
            finally:
                wt.terminal.feed_child = orig_feed
            self.assertEqual(fed, [nt.build_cd_command(dir_a)])

            wt.cleanup()
            win.destroy()
            self.assertIsNone(wt.shell_pid)
            if silent_dir:
                self.assertFalse(os.path.exists(silent_dir))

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

    def test_maximize_to_file_area_in_content_and_full_layouts(self):
        """Verifica il pulsante Massimizza/Ripristina:
        - in layout `content`: nasconde solo l'area file, aggiorna icona e non sporca config['height'];
        - in layout `full`: passa temporaneamente a `content` coprendo solo l'area file (mantenendo
          visibili headerbar e sidebar) e ripristina `full` al click successivo o su `hide()`."""
        win, overview, split, content_tv, tab_view = self.build_fake_nautilus_window()
        anchors = nt.find_layout_anchors(win)
        mgr = FakeManager(nt.LAYOUT_CONTENT)
        wt = nt.WindowTerminal(mgr, win, anchors)

        # 1) Layout content: massimizza e ripristina
        wt.panel.set_visible(True)
        self.assertFalse(wt.maximized)
        self.assertEqual(wt.maximize_btn.get_icon_name(), "go-up-symbolic")
        self.assertTrue(tab_view.get_visible())

        wt.toggle_maximize()
        self.assertTrue(wt.maximized)
        self.assertEqual(wt.maximize_btn.get_icon_name(), "go-down-symbolic")
        self.assertFalse(tab_view.get_visible())
        self.assertTrue(wt.panel.get_visible())
        self.assertEqual(mgr.config["height"], 220)

        wt.toggle_maximize()
        self.assertFalse(wt.maximized)
        self.assertEqual(wt.maximize_btn.get_icon_name(), "go-up-symbolic")
        self.assertTrue(tab_view.get_visible())

        # 2) Layout full: massimizza coprendo solo l'area file (overview/split restano visibili)
        mgr.config["layout"] = nt.LAYOUT_FULL
        wt.mount(nt.LAYOUT_FULL)
        self.assertEqual(wt.layout, nt.LAYOUT_FULL)

        wt.toggle_maximize()
        self.assertTrue(wt.maximized)
        self.assertEqual(wt.layout, nt.LAYOUT_CONTENT)
        self.assertTrue(split.get_visible())
        self.assertFalse(tab_view.get_visible())

        # Ripristina: torna a LAYOUT_FULL con area file visibile
        wt.toggle_maximize()
        self.assertFalse(wt.maximized)
        self.assertEqual(wt.layout, nt.LAYOUT_FULL)
        self.assertTrue(tab_view.get_visible())

        # 3) Chiudere il terminale mentre è massimizzato ripristina area file e layout
        wt.toggle_maximize()
        self.assertTrue(wt.maximized)
        self.assertFalse(tab_view.get_visible())
        wt.hide(persist=False)
        self.assertFalse(wt.maximized)
        self.assertFalse(wt.is_visible())
        self.assertTrue(tab_view.get_visible())
        self.assertEqual(wt.layout, nt.LAYOUT_FULL)

        wt.cleanup()
        win.destroy()


if __name__ == "__main__":
    unittest.main()
