import os
import pty
import re
import select
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

import gi

gi.require_version("Gdk", "4.0")
gi.require_version("Gio", "2.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Vte", "3.91")

from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # type: ignore  # noqa: E402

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
        self.assertEqual(nt.format_tab_label("/home/alice", home="/home/alice"), "~")
        self.assertEqual(nt.format_tab_label("/home/alice/Projects", home="/home/alice"), "Projects")
        self.assertEqual(nt.format_tab_label("/", home="/home/alice"), "/")
        self.assertEqual(nt.format_tab_label(None, home="/home/alice", lang="en"), "Terminal")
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
                    "external_terminal": "auto",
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
                    "external_terminal": "ghostty",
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
                    "external_terminal": "ghostty",
                },
            )
            # Valori corrotti -> fallback sicuri
            with open(cfg_path, "w", encoding="utf-8") as f:
                f.write('{"layout": "bogus", "height": 10, "visible": "yes", "auto_folders": 123, "smart_copy_paste": "nope", "silent_cd": "invalid", "external_terminal": 42}')
            self.assertEqual(
                nt.load_config(cfg_path),
                {
                    "layout": nt.LAYOUT_CONTENT,
                    "height": nt.DEFAULT_HEIGHT,
                    "visible": False,
                    "auto_folders": [],
                    "smart_copy_paste": False,
                    "silent_cd": True,
                    "external_terminal": "auto",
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

    def test_build_search_pattern(self):
        self.assertIsNone(nt.build_search_pattern(""))
        self.assertIsNone(nt.build_search_pattern(None))
        self.assertIsNone(nt.build_search_pattern("", use_regex=True))
        self.assertEqual(
            nt.build_search_pattern("foo.bar[0]+(a)?", use_regex=False),
            re.escape("foo.bar[0]+(a)?"),
        )
        self.assertEqual(
            nt.build_search_pattern(r"err\d+", use_regex=True),
            r"err\d+",
        )

    def test_compile_vte_search_regex(self):
        regex, is_err = nt.compile_vte_search_regex("")
        self.assertIsNone(regex)
        self.assertFalse(is_err)

        regex, is_err = nt.compile_vte_search_regex("hello.world", match_case=False, use_regex=False)
        self.assertIsNotNone(regex)
        self.assertFalse(is_err)

        regex, is_err = nt.compile_vte_search_regex("[unclosed", match_case=True, use_regex=True)
        self.assertIsNone(regex)
        self.assertTrue(is_err)

    def test_clean_matched_url(self):
        self.assertEqual(nt.clean_matched_url(""), "")
        self.assertIsNone(nt.clean_matched_url(None))
        self.assertEqual(
            nt.clean_matched_url("https://example.com/path.,;:!?"),
            "https://example.com/path",
        )
        self.assertEqual(
            nt.clean_matched_url("https://example.com/page),"),
            "https://example.com/page",
        )
        self.assertEqual(
            nt.clean_matched_url("https://en.wikipedia.org/wiki/Python_(programming_language)."),
            "https://en.wikipedia.org/wiki/Python_(programming_language)",
        )
        self.assertEqual(
            nt.clean_matched_url("https://en.wikipedia.org/wiki/Python_(programming_language))."),
            "https://en.wikipedia.org/wiki/Python_(programming_language)",
        )
        self.assertEqual(
            nt.clean_matched_url("https://example.com/items[0]!"),
            "https://example.com/items[0]",
        )
        self.assertEqual(
            nt.clean_matched_url("https://example.com/items']\""),
            "https://example.com/items",
        )
        self.assertEqual(
            nt.clean_matched_url("  file:///tmp/demo.txt;  "),
            "file:///tmp/demo.txt",
        )
        self.assertEqual(
            nt.clean_matched_url("ftp://ftp.example.org/pub/a.tar.gz!"),
            "ftp://ftp.example.org/pub/a.tar.gz",
        )

    def test_translations_completeness(self):
        expected_langs = {"en", "it", "fr", "de", "es"}
        self.assertEqual(set(nt.TRANSLATIONS.keys()), expected_langs)
        en_keys = set(nt.TRANSLATIONS["en"].keys())
        ph_re = re.compile(r"\{[a-zA-Z0-9_]+\}")
        for lang, table in nt.TRANSLATIONS.items():
            self.assertEqual(set(table.keys()), en_keys, f"Mismatch chiavi per {lang}")
            for key, val in table.items():
                self.assertTrue(val.strip(), f"Traduzione vuota per {lang}.{key}")
                self.assertEqual(
                    set(ph_re.findall(val)),
                    set(ph_re.findall(nt.TRANSLATIONS["en"][key])),
                    f"Placeholder diversi per {lang}.{key}",
                )

    def test_detect_external_terminal_and_argv(self):
        fake_bins = {"ghostty": "/usr/bin/ghostty", "ptyxis": "/usr/bin/ptyxis", "kitty": "/usr/bin/kitty"}
        which = lambda name: fake_bins.get(name)

        # Auto preferisce Ghostty se presente
        self.assertEqual(
            nt.detect_external_terminal("auto", which_fn=which),
            ("/usr/bin/ghostty", "ghostty", "Ghostty"),
        )
        # Fallback su Ptyxis se Ghostty manca
        self.assertEqual(
            nt.detect_external_terminal("auto", which_fn=lambda n: {"ptyxis": "/usr/bin/ptyxis"}.get(n)),
            ("/usr/bin/ptyxis", "ptyxis", "Ptyxis"),
        )
        # Preferenza esplicita
        self.assertEqual(
            nt.detect_external_terminal("kitty", which_fn=which),
            ("/usr/bin/kitty", "kitty", "Kitty"),
        )
        # Nessun terminale trovato
        self.assertEqual(
            nt.detect_external_terminal("auto", which_fn=lambda _n: None),
            (None, None, None),
        )

        inner = ["/usr/bin/python3", "/tmp/nt.py", "--pty-attach", "/run/s.sock"]
        self.assertEqual(
            nt.build_external_terminal_argv("/usr/bin/ghostty", "ghostty", inner, cwd="/tmp/proj"),
            ["/usr/bin/ghostty", "--working-directory=/tmp/proj", "-e", *inner],
        )
        self.assertEqual(
            nt.build_external_terminal_argv("/usr/bin/ptyxis", "ptyxis", inner, cwd="/tmp/proj"),
            ["/usr/bin/ptyxis", "--working-directory=/tmp/proj", "--", *inner],
        )
        self.assertEqual(
            nt.build_external_terminal_argv("/usr/bin/kitty", "kitty", inner, cwd="/tmp/proj"),
            ["/usr/bin/kitty", "--directory", "/tmp/proj", *inner],
        )
        self.assertEqual(
            nt.build_external_terminal_argv("/usr/bin/wezterm", "wezterm", inner, cwd="/tmp/proj"),
            ["/usr/bin/wezterm", "start", "--cwd", "/tmp/proj", "--", *inner],
        )

    def test_replay_ring_buffer_and_sanitize(self):
        rb = nt.ReplayRingBuffer(max_bytes=1024)
        rb.append(b"line1\r\n")
        rb.append(b"\x1b[32mgreen\x1b[0m\r\n")
        self.assertEqual(rb.snapshot(), b"line1\r\n\x1b[32mgreen\x1b[0m\r\n")

        # Overflow: taglia in modo pulito su confine di riga
        rb.append(b"x" * 1000 + b"\n" + b"tail-ok\n")
        snap = rb.snapshot()
        self.assertTrue(snap.endswith(b"tail-ok\n"))
        self.assertLessEqual(len(snap), 1024)

        rb.clear()
        self.assertEqual(rb.snapshot(), b"")

        # Sanitize rimuove query VT (DSR/DA/OSC/DCS/Kitty) ma preserva colori, OSC 7 e OSC 8
        dirty = (
            b"old_before_clear\r\n\x1b[3J"
            b"\x1b[32mhello\x1b[0m "
            b"\x1b[6n\x1b[c\x1b[>0q\x1b[?u\x1b[?2004$p\x1b[18t"
            b"\x1b]11;?\x07\x1b]10;?\x1b\\\x1bP$qm\x1b\\"
            b"\x1b]7;file://host/tmp\x1b\\"
            b"\x1b]8;;https://example.com\x1b\\link\x1b]8;;\x1b\\\r\n"
        )
        cleaned = nt.sanitize_replay_bytes(dirty)
        self.assertNotIn(b"old_before_clear", cleaned)
        self.assertIn(b"\x1b[32mhello\x1b[0m", cleaned)
        self.assertIn(b"\x1b]7;file://host/tmp\x1b\\", cleaned)
        self.assertIn(b"\x1b]8;;https://example.com\x1b\\link", cleaned)
        for q in (b"\x1b[6n", b"\x1b[c", b"\x1b[>0q", b"\x1b[?u", b"\x1b[?2004$p", b"\x1b]11;?", b"\x1bP$q"):
            self.assertNotIn(q, cleaned)

    def test_frame_reader_roundtrip(self):
        fr = nt.FrameReader()
        stream = nt.pack_frame(nt.MSG_DATA, b"abc") + nt.pack_frame(nt.MSG_RESIZE, b"\x00\x18\x00\x50")
        got = []
        for i in range(0, len(stream), 2):
            got.extend(fr.feed(stream[i:i + 2]))
        self.assertEqual(got, [(nt.MSG_DATA, b"abc"), (nt.MSG_RESIZE, b"\x00\x18\x00\x50")])
        with self.assertRaises(ValueError):
            nt.FrameReader(max_frame_bytes=4).feed(nt.pack_frame(nt.MSG_DATA, b"12345"))


class FakeManager:
    def __init__(self, layout=nt.LAYOUT_CONTENT, silent_cd=True):
        self.config = {
            "layout": layout,
            "height": 220,
            "visible": False,
            "auto_folders": [],
            "smart_copy_paste": False,
            "silent_cd": silent_cd,
            "external_terminal": "auto",
        }
        self.windows = {}

    def toggle_silent_cd(self):
        new_val = not bool(self.config.get("silent_cd", True))
        self.config["silent_cd"] = new_val
        for wt in list(self.windows.values()):
            if hasattr(wt, "sync_action_states"):
                wt.sync_action_states()

    def toggle_smart_copy_paste(self):
        new_val = not bool(self.config.get("smart_copy_paste", False))
        self.config["smart_copy_paste"] = new_val
        for wt in list(self.windows.values()):
            if hasattr(wt, "sync_action_states"):
                wt.sync_action_states()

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

        # 4) Cambio/creazione tab (Ctrl+T) e toggle Split View (F3) ripristinano;
        #    la navigazione nella stessa tab (sidebar/pathbar) mantiene massimizzato.
        mgr.config["layout"] = nt.LAYOUT_CONTENT
        wt.mount(nt.LAYOUT_CONTENT)
        wt.panel.set_visible(True)
        p1 = tab_view.append(Gtk.Box())
        tab_view.set_selected_page(p1)

        wt.toggle_maximize()
        self.assertTrue(wt.maximized)
        # Navigazione dentro la stessa scheda (es. clic su sidebar/pathbar) -> resta massimizzato
        with tempfile.TemporaryDirectory() as tmp:
            wt.handle_nautilus_dir_change(tmp)
        self.assertTrue(wt.maximized)
        self.assertFalse(tab_view.get_visible())

        # Apertura/cambio scheda (Ctrl+T) -> ripristina
        p2 = tab_view.append(Gtk.Box())
        tab_view.set_selected_page(p2)
        self.assertFalse(wt.maximized)
        self.assertTrue(tab_view.get_visible())

        # Toggle Split View (nsv-toggle) -> ripristina
        nsv_act = Gio.SimpleAction.new_stateful("nsv-toggle", None, GLib.Variant("b", False))
        win.add_action(nsv_act)
        wt.toggle_maximize()
        self.assertTrue(wt.maximized)
        nsv_act.set_state(GLib.Variant("b", True))
        self.assertFalse(wt.maximized)
        self.assertTrue(tab_view.get_visible())

        # Apertura Preview Panel (npp-toggle -> True) -> ripristina
        npp_act = Gio.SimpleAction.new_stateful("npp-toggle", None, GLib.Variant("b", False))
        win.add_action(npp_act)
        wt.toggle_maximize()
        self.assertTrue(wt.maximized)
        npp_act.set_state(GLib.Variant("b", True))
        self.assertFalse(wt.maximized)
        self.assertTrue(tab_view.get_visible())

        # 5) Shift+F4 a terminale chiuso lo apre direttamente massimizzato;
        #    un secondo Shift+F4 lo ripristina all'altezza salvata
        wt.hide(persist=False)
        self.assertFalse(wt.is_visible())
        self.assertFalse(wt.maximized)
        orig_spawn = nt.TerminalSession.spawn_shell
        nt.TerminalSession.spawn_shell = lambda *_a, **_kw: None
        try:
            self.assertTrue(wt.on_shift_f4_shortcut(None, None))
            self.assertTrue(wt.is_visible())
            self.assertTrue(wt.maximized)
            self.assertFalse(tab_view.get_visible())

            self.assertTrue(wt.on_shift_f4_shortcut(None, None))
            self.assertTrue(wt.is_visible())
            self.assertFalse(wt.maximized)
            self.assertTrue(tab_view.get_visible())
        finally:
            nt.TerminalSession.spawn_shell = orig_spawn

        wt.cleanup()
        win.destroy()

    def test_multi_tab_terminal_lifecycle_and_isolation(self):
        """Verifica i tab multipli del terminale (Ctrl+Shift+T / Ctrl+Shift+W / Ctrl+PgUp/PgDn):
        - con 1 tab mostra single_box; con 2+ tab mostra le linguette inline (tabs_scroll);
        - sync_nautilus_to_terminal agisce solo sulla tab terminale attiva senza toccare le altre;
        - chiudere una tab torna alla precedente tenendo il pannello aperto; chiudere l'ultima
          nasconde il pannello."""
        win, _overview, _split, _content_tv, _tab_view = self.build_fake_nautilus_window()
        anchors = nt.find_layout_anchors(win)
        mgr = FakeManager(nt.LAYOUT_CONTENT)
        wt = nt.WindowTerminal(mgr, win, anchors)

        with tempfile.TemporaryDirectory() as base:
            dir_a = os.path.join(base, "Alpha")
            dir_b = os.path.join(base, "Beta")
            dir_c = os.path.join(base, "Gamma")
            for d in (dir_a, dir_b, dir_c):
                os.makedirs(d)

            # Stato iniziale: 1 sessione, barra singola visibile, tab strip nascosto
            self.assertEqual(len(wt.sessions), 1)
            self.assertTrue(wt.single_box.get_visible())
            self.assertFalse(wt.tabs_scroll.get_visible())
            s1 = wt.active_session

            # Simula shell attiva su s1 senza avviare processi reali
            wt.panel.set_visible(True)
            s1.shell_pid = 999991
            s1.current_term_dir = dir_a
            s1.is_shell_idle = lambda: True
            fed_s1 = []
            s1.terminal.feed_child = lambda data: fed_s1.append(data)

            # Crea una seconda tab (senza spawn reale per il test unitario deterministico)
            orig_spawn = nt.TerminalSession.spawn_shell
            nt.TerminalSession.spawn_shell = lambda self_s, wd: setattr(self_s, "current_term_dir", wd)
            try:
                s2 = wt.new_tab(working_dir=dir_b, grab_focus=False)
            finally:
                nt.TerminalSession.spawn_shell = orig_spawn

            self.assertEqual(len(wt.sessions), 2)
            self.assertIs(wt.active_session, s2)
            self.assertIs(wt.term_stack.get_visible_child(), s2.scrolled)
            self.assertFalse(wt.single_box.get_visible())
            self.assertTrue(wt.tabs_scroll.get_visible())

            # Configura s2 finta e verifica isolamento sync: Nautilus -> solo tab attiva (s2)
            s2.shell_pid = 999992
            s2.is_shell_idle = lambda: True
            fed_s2 = []
            s2.terminal.feed_child = lambda data: fed_s2.append(data)

            wt.sync_nautilus_to_terminal(dir_c)
            self.assertEqual(len(fed_s2), 1)
            self.assertEqual(fed_s1, [])  # s1 in background NON toccata!
            self.assertEqual(s1.current_term_dir, dir_a)
            self.assertEqual(s2.current_term_dir, dir_c)

            # Ciclo tab (Ctrl+PgUp / Ctrl+PgDn)
            wt.cycle_tab(-1)
            self.assertIs(wt.active_session, s1)
            self.assertIs(wt.term_stack.get_visible_child(), s1.scrolled)
            wt.cycle_tab(1)
            self.assertIs(wt.active_session, s2)

            # Chiudi s2: torna a s1, pannello resta aperto e barra torna singola
            s2.shell_pid = None
            wt.close_tab(s2)
            self.assertEqual(len(wt.sessions), 1)
            self.assertIs(wt.active_session, s1)
            self.assertTrue(wt.panel.get_visible())
            self.assertTrue(wt.single_box.get_visible())
            self.assertFalse(wt.tabs_scroll.get_visible())

            # Chiudi l'ultima tab (s1): il pannello si nasconde
            s1.shell_pid = None
            wt.close_tab(s1)
            self.assertEqual(len(wt.sessions), 1)
            self.assertFalse(wt.panel.get_visible())

            wt.cleanup()
            win.destroy()

    def _collect_menu_actions(self, menu):
        actions = []
        for i in range(menu.get_n_items()):
            act = menu.get_item_attribute_value(i, "action", None)
            if act is not None:
                actions.append(act.get_string())
            sec = menu.get_item_link(i, Gio.MENU_LINK_SECTION)
            if sec is not None:
                actions.extend(self._collect_menu_actions(sec))
        return actions

    def _run_loop_ms(self, ms=120):
        loop = GLib.MainLoop()
        GLib.timeout_add(ms, lambda: (loop.quit(), False)[1])
        loop.run()

    def test_scrollback_search_bar_and_tab_switching(self):
        """Verifica la barra di ricerca scrollback (Ctrl+Shift+F):
        - nascosta di default, aperta da Ctrl+Shift+F e presente nel menu contestuale;
        - ricerca letterale, case-sensitive (Aa), regex (.*) e gestione regex invalida;
        - Enter / Shift+Enter, riapplicazione al cambio tab e chiusura pulita con Esc."""
        win, _overview, _split, _content_tv, _tab_view = self.build_fake_nautilus_window()
        anchors = nt.find_layout_anchors(win)
        mgr = FakeManager(nt.LAYOUT_CONTENT)
        wt = nt.WindowTerminal(mgr, win, anchors)

        win.set_default_size(800, 480)
        wt.panel.set_visible(True)
        win.present()
        self._run_loop_ms(120)

        s1 = wt.active_session
        self.assertFalse(wt.is_search_open())
        self.assertIn("nt.find", self._collect_menu_actions(s1.terminal.get_context_menu_model()))

        # Inserisce testo di test nello scrollback della prima tab
        s1.terminal.feed(b"alpha beta\r\nfooXbar\r\nfoo.bar\r\nHELLO world\r\nhello again\r\n")
        self._run_loop_ms(120)

        # Ctrl+Shift+F apre la barra di ricerca
        ctrl_shift = Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.SHIFT_MASK
        self.assertTrue(wt.on_terminal_key_pressed(s1, None, Gdk.KEY_F, 0, ctrl_shift))
        self.assertTrue(wt.is_search_open())

        # Ricerca letterale: "foo.bar" trova match, wrap-around attivo, regex impostata
        wt.search_entry.set_text("foo.bar")
        self.assertIsNotNone(s1.terminal.search_get_regex())
        self.assertTrue(s1.terminal.search_get_wrap_around())
        self.assertFalse(wt.search_entry.has_css_class("error"))
        self.assertTrue(s1.terminal.get_has_selection())

        # Ricerca letterale di "fooXbar" non deve fallire, ma "[invalid" letterale non dà errore
        wt.search_entry.set_text("[invalid")
        self.assertIsNotNone(s1.terminal.search_get_regex())

        # Attivando regex, "[invalid" è invalida -> classe .error e regex pulita senza crash
        wt.search_regex_btn.set_active(True)
        self.assertTrue(wt.search_entry.has_css_class("error"))
        self.assertIsNone(s1.terminal.search_get_regex())

        # Regex valida: "foo[XY]bar" trova "fooXbar"
        wt.search_entry.set_text(r"foo[XY]bar")
        self.assertIsNotNone(s1.terminal.search_get_regex())
        self.assertFalse(wt.search_entry.has_css_class("error"))

        # Case-sensitive (Aa): "HELLO" con case-sensitive attivo trova solo la riga maiuscola
        wt.search_regex_btn.set_active(False)
        wt.search_case_btn.set_active(True)
        wt.search_entry.set_text("HELLO")
        self.assertFalse(wt.search_entry.has_css_class("error"))
        wt.search_entry.set_text("NoSuchTokenXYZ")
        self.assertTrue(wt.search_entry.has_css_class("error"))

        # Enter -> search_previous; Shift+Enter -> search_next
        wt.search_case_btn.set_active(False)
        wt.search_entry.set_text("hello")
        calls = []
        orig_prev = wt.search_previous
        orig_next = wt.search_next
        wt.search_previous = lambda: (calls.append("prev"), orig_prev())[1]
        wt.search_next = lambda: (calls.append("next"), orig_next())[1]
        try:
            self.assertTrue(
                wt._on_search_entry_key_pressed(None, Gdk.KEY_Return, 0, Gdk.ModifierType(0))
            )
            self.assertTrue(
                wt._on_search_entry_key_pressed(
                    None, Gdk.KEY_Return, 0, Gdk.ModifierType.SHIFT_MASK
                )
            )
        finally:
            wt.search_previous = orig_prev
            wt.search_next = orig_next
        self.assertEqual(calls, ["prev", "next"])

        # Cambio tab mentre la ricerca è aperta -> riapplica regex sulla nuova tab
        orig_spawn = nt.TerminalSession.spawn_shell
        nt.TerminalSession.spawn_shell = lambda *_a, **_kw: None
        try:
            s2 = wt.new_tab(working_dir=None, grab_focus=False)
        finally:
            nt.TerminalSession.spawn_shell = orig_spawn

        s2.terminal.feed(b"second tab hello line\r\n")
        self._run_loop_ms(120)
        wt.switch_to_session(s1, grab_focus=False)
        self.assertIsNotNone(s1.terminal.search_get_regex())
        wt.switch_to_session(s2, grab_focus=False)
        self.assertIsNotNone(s2.terminal.search_get_regex())
        self.assertFalse(wt.search_entry.has_css_class("error"))

        # Escape chiude la barra, pulisce le regex su tutte le tab e riporta il focus
        self.assertTrue(
            wt._on_search_entry_key_pressed(None, Gdk.KEY_Escape, 0, Gdk.ModifierType(0))
        )
        self.assertFalse(wt.is_search_open())
        self.assertIsNone(s1.terminal.search_get_regex())
        self.assertIsNone(s2.terminal.search_get_regex())

        wt.cleanup()
        win.destroy()

    def test_clickable_urls_regex_osc8_and_context_menu(self):
        """Verifica il riconoscimento URL (https, file, ftp, OSC 8), Ctrl+Click e voci menu."""
        win, _overview, _split, _content_tv, _tab_view = self.build_fake_nautilus_window()
        anchors = nt.find_layout_anchors(win)
        mgr = FakeManager(nt.LAYOUT_CONTENT)
        wt = nt.WindowTerminal(mgr, win, anchors)

        win.set_default_size(960, 600)
        wt.panel.set_size_request(-1, 260)
        wt.panel.set_visible(True)
        win.present()
        self._run_loop_ms(150)

        s = wt.active_session
        self.assertTrue(s.terminal.get_allow_hyperlink())
        self.assertGreaterEqual(s.url_match_tag, 0)

        s.terminal.feed(
            b"See https://en.wikipedia.org/wiki/Python_(programming_language), ok\r\n"
            b"Local file:///tmp/demo.txt. and ftp://ftp.example.org/pub/a.tar.gz!\r\n"
            b"Hyper \x1b]8;;https://osc8.example.com/docs\x1b\\ClickHere\x1b]8;;\x1b\\ end"
        )
        self._run_loop_ms(120)
        vadj = s.terminal.get_vadjustment()
        if vadj is not None:
            vadj.set_value(vadj.get_lower())
            self._run_loop_ms(40)

        cw = float(s.terminal.get_char_width())
        ch = float(s.terminal.get_char_height())
        self.assertGreater(cw, 0)
        self.assertGreater(ch, 0)

        # Row 0: https:// con parentesi bilanciate e virgola finale
        https_x, https_y = cw * 10.0, ch * 0.5
        self.assertEqual(
            s.url_at(https_x, https_y),
            "https://en.wikipedia.org/wiki/Python_(programming_language)",
        )

        # Row 1: file:// e ftp://
        self.assertEqual(s.url_at(cw * 10.0, ch * 1.5), "file:///tmp/demo.txt")
        self.assertEqual(s.url_at(cw * 40.0, ch * 1.5), "ftp://ftp.example.org/pub/a.tar.gz")

        # Row 2: OSC 8 hyperlink ("ClickHere" inizia a colonna 6)
        osc8_x, osc8_y = cw * 8.0, ch * 2.5
        self.assertEqual(s.url_at(osc8_x, osc8_y), "https://osc8.example.com/docs")

        # Zona senza URL
        empty_x, empty_y = cw * 1.0, ch * 0.5
        self.assertIsNone(s.url_at(empty_x, empty_y))

        # Ctrl+Click apre l'URL; click normale senza Ctrl non fa nulla
        with mock.patch.object(Gio.AppInfo, "launch_default_for_uri") as launch_mock:
            self.assertFalse(s.handle_ctrl_click(https_x, https_y, Gdk.ModifierType(0)))
            launch_mock.assert_not_called()

            self.assertTrue(
                s.handle_ctrl_click(https_x, https_y, Gdk.ModifierType.CONTROL_MASK)
            )
            launch_mock.assert_called_once_with(
                "https://en.wikipedia.org/wiki/Python_(programming_language)", None
            )

            launch_mock.reset_mock()
            self.assertTrue(
                s.handle_ctrl_click(osc8_x, osc8_y, Gdk.ModifierType.CONTROL_MASK)
            )
            launch_mock.assert_called_once_with("https://osc8.example.com/docs", None)

        # Clic destro su URL aggiunge "Apri collegamento" / "Copia collegamento" al menu
        s._on_right_click(None, 1, https_x, https_y)
        self.assertEqual(
            s.context_url,
            "https://en.wikipedia.org/wiki/Python_(programming_language)",
        )
        actions = self._collect_menu_actions(s.terminal.get_context_menu_model())
        self.assertIn("nt.open-link", actions)
        self.assertIn("nt.copy-link", actions)

        # Clic destro fuori URL rimuove le voci link
        s._on_right_click(None, 1, empty_x, empty_y)
        self.assertIsNone(s.context_url)
        actions = self._collect_menu_actions(s.terminal.get_context_menu_model())
        self.assertNotIn("nt.open-link", actions)
        self.assertNotIn("nt.copy-link", actions)

        wt.cleanup()
        win.destroy()

    def test_detach_ui_and_multi_tab_behavior(self):
        """Verifica pulsante header, voce menu contestuale e stacco in modalità multi-tab."""
        win, _overview, _split, _content_tv, _tab_view = self.build_fake_nautilus_window()
        anchors = nt.find_layout_anchors(win)
        mgr = FakeManager(nt.LAYOUT_CONTENT)

        with mock.patch.object(
            nt,
            "detect_external_terminal",
            return_value=("/usr/bin/ghostty", "ghostty", "Ghostty"),
        ):
            wt = nt.WindowTerminal(mgr, win, anchors)
            self.assertTrue(wt.detach_btn.get_visible())
            self.assertEqual(wt.detach_btn.get_icon_name(), "window-new-symbolic")
            self.assertIn("Ghostty", wt.detach_btn.get_tooltip_text())
            actions = self._collect_menu_actions(wt.active_session.terminal.get_context_menu_model())
            self.assertIn("nt.detach", actions)

            # Multi-tab: staccare la seconda tab la rimuove, mantiene la prima e chiude il pannello
            wt.panel.set_visible(True)
            s1 = wt.active_session
            orig_spawn = nt.TerminalSession.spawn_shell
            nt.TerminalSession.spawn_shell = lambda *_a, **_kw: None
            try:
                s2 = wt.new_tab(working_dir=None, grab_focus=False)
            finally:
                nt.TerminalSession.spawn_shell = orig_spawn

            self.assertEqual(len(wt.sessions), 2)
            with mock.patch.object(s2, "detach_to_external", return_value=True) as detach_mock:
                self.assertTrue(wt.detach_session(s2))
                detach_mock.assert_called_once_with("/usr/bin/ghostty", "ghostty")
            self.assertEqual(len(wt.sessions), 1)
            self.assertIs(wt.active_session, s1)
            self.assertFalse(wt.is_visible())

            wt.cleanup()
            win.destroy()

        # Se nessun terminale esterno è presente, pulsante nascosto e voce menu omessa
        win2, _o2, _s2, _c2, _t2 = self.build_fake_nautilus_window()
        anchors2 = nt.find_layout_anchors(win2)
        with mock.patch.object(nt, "detect_external_terminal", return_value=(None, None, None)):
            wt2 = nt.WindowTerminal(mgr, win2, anchors2)
            self.assertFalse(wt2.detach_btn.get_visible())
            actions2 = self._collect_menu_actions(wt2.active_session.terminal.get_context_menu_model())
            self.assertNotIn("nt.detach", actions2)
            wt2.cleanup()
            win2.destroy()

    def test_live_pty_proxy_handoff_preserves_state_output_and_cleans_up(self):
        """Test end-to-end reale del PTY-proxy:
        - avvia una vera shell nel pannello VTE tramite `--pty-proxy`;
        - esegue comandi con variabile di sessione + output colorato ANSI;
        - stacca verso Ghostty (intercettando il Popen di Ghostty per test headless);
        - verifica chiusura pannello Nautilus, sopravvivenza shell e replay ANSI completo;
        - riaggancia il client `--pty-attach` reale, verifica la variabile viva nella stessa
          shell e verifica la pulizia di socket + silent_dir + proxy all'uscita."""
        win, _overview, _split, _content_tv, _tab_view = self.build_fake_nautilus_window()
        anchors = nt.find_layout_anchors(win)
        mgr = FakeManager(nt.LAYOUT_CONTENT)

        with tempfile.TemporaryDirectory() as workdir:
            with mock.patch.object(
                nt,
                "detect_external_terminal",
                return_value=("/usr/bin/ghostty", "ghostty", "Ghostty"),
            ):
                wt = nt.WindowTerminal(mgr, win, anchors)

                loop = GLib.MainLoop()
                wt.panel.set_visible(True)
                wt.spawn_shell(workdir)
                silent_dir = wt.silent_state["dir"] if wt.silent_state else None
                ready_file = wt.silent_state["ready_file"] if wt.silent_state else None

                def wait_ready():
                    if (
                        wt.shell_pid is not None
                        and not wt.spawning
                        and wt.is_shell_idle()
                        and (not wt.silent_state or wt._is_silent_cd_ready())
                    ):
                        loop.quit()
                        return False
                    return True

                GLib.timeout_add(80, wait_ready)
                GLib.timeout_add(4500, loop.quit)
                loop.run()

                orig_shell_pid = wt.shell_pid
                sock_path = wt.active_session.proxy_socket
                self.assertIsNotNone(orig_shell_pid)
                self.assertIsNotNone(sock_path)
                self.assertTrue(os.path.exists(sock_path))

                # Rileva se la shell attiva è fish (es. SHELL=fish o `exec fish` in ~/.bashrc)
                is_fish = False
                if ready_file and os.path.isfile(ready_file):
                    with open(ready_file, "r", encoding="utf-8") as rf:
                        is_fish = rf.read().strip() == "fish"

                # Esegue un comando nella sessione VTE (variabile locale + output colorato)
                if is_fish:
                    wt.terminal.feed_child(
                        b"set NT_HANDOFF_TOKEN session_live_42; printf '\\033[32mCOLOR_OUT_77\\033[0m\\n'\n"
                    )
                else:
                    wt.terminal.feed_child(
                        b"NT_HANDOFF_TOKEN=session_live_42; printf '\\033[32mCOLOR_OUT_77\\033[0m\\n'\n"
                    )
                self._run_loop_ms(400)

                # Intercetta solo il lancio del terminale esterno Ghostty
                launched = []

                def fake_launch(argv, cwd=None):
                    launched.append((list(argv), cwd))
                    return mock.MagicMock()

                with mock.patch.object(nt, "launch_detached_external", side_effect=fake_launch):
                    self.assertTrue(wt.detach_session())

                # Pannello Nautilus chiuso automaticamente; shell e socket restano vivi
                self.assertFalse(wt.is_visible())
                self.assertIsNone(wt.shell_pid)
                self.assertIsNone(wt.active_session.proxy_socket)
                self.assertEqual(len(launched), 1)
                launch_argv, launch_cwd = launched[0]
                self.assertEqual(launch_argv[0], "/usr/bin/ghostty")
                self.assertIn("-e", launch_argv)
                e_idx = launch_argv.index("-e")
                attach_argv = launch_argv[e_idx + 1:]
                self.assertIn("--pty-attach", attach_argv)
                self.assertEqual(attach_argv[-1], sock_path)
                self.assertEqual(nt.norm_path(launch_cwd), nt.norm_path(workdir))
                self.assertTrue(os.path.exists(sock_path))

                # Simula Ghostty eseguendo il vero `--pty-attach` dentro un PTY reale
                c_master, c_slave = pty.openpty()
                attach_proc = subprocess.Popen(
                    attach_argv,
                    stdin=c_slave,
                    stdout=c_slave,
                    stderr=c_slave,
                    close_fds=True,
                )
                os.close(c_slave)

                try:
                    captured = bytearray()
                    deadline = time.monotonic() + 3.0
                    while time.monotonic() < deadline:
                        r, _, _ = select.select([c_master], [], [], 0.1)
                        if r:
                            try:
                                chunk = os.read(c_master, 8192)
                                if not chunk:
                                    break
                                captured.extend(chunk)
                                if b"\x1b[32mCOLOR_OUT_77\x1b[0m" in captured:
                                    break
                            except OSError:
                                break

                    # 1) Replay con output precedente e codici colore ANSI preservati
                    self.assertIn(b"\x1b[32mCOLOR_OUT_77\x1b[0m", bytes(captured))

                    # 2) La stessa identica shell viva conserva la variabile non esportata e lo stesso PID
                    pid_expr = "$fish_pid" if is_fish else "$$"
                    os.write(
                        c_master,
                        f'echo "CHECK:$NT_HANDOFF_TOKEN:PID:{pid_expr}"\nexit\n'.encode("utf-8"),
                    )
                    deadline = time.monotonic() + 3.0
                    while time.monotonic() < deadline:
                        r, _, _ = select.select([c_master], [], [], 0.1)
                        if r:
                            try:
                                chunk = os.read(c_master, 8192)
                                if not chunk:
                                    break
                                captured.extend(chunk)
                            except OSError:
                                break
                        elif attach_proc.poll() is not None:
                            break

                    attach_proc.wait(timeout=3.0)
                    expected_check = f"CHECK:session_live_42:PID:{orig_shell_pid}".encode("utf-8")
                    self.assertIn(expected_check, bytes(captured))
                finally:
                    try:
                        os.close(c_master)
                    except OSError:
                        pass
                    if attach_proc.poll() is None:
                        attach_proc.terminate()
                        attach_proc.wait(timeout=2.0)

                # 3) All'uscita della sessione staccata il proxy rimuove socket e silent_dir
                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline and os.path.exists(sock_path):
                    time.sleep(0.05)
                self.assertFalse(os.path.exists(sock_path))
                if silent_dir:
                    self.assertFalse(os.path.exists(silent_dir))

                wt.cleanup()
                win.destroy()

    def test_pty_proxy_cleans_up_on_unexpected_disconnect_and_handoff_timeout(self):
        """Verifica che il proxy non lasci mai orfani né su disconnessione improvvisa
        né se nessun terminale si collega entro il timeout di handoff."""
        python_exe = nt.resolve_python_executable()
        script_path = os.path.abspath(nt.__file__)

        with tempfile.TemporaryDirectory() as tmp:
            # Caso 1: disconnessione improvvisa in stato ATTACHED -> proxy muore e pulisce socket
            sock1 = os.path.join(tmp, "unexpected.sock")
            launcher1 = subprocess.Popen(
                [python_exe, script_path, "--pty-proxy", sock1],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
                close_fds=True,
            )
            launcher1.stdin.write(
                nt.json.dumps({"argv": ["/bin/sh"], "cwd": tmp, "rows": 24, "cols": 80}).encode()
            )
            launcher1.stdin.close()
            ready1 = nt.json.loads(launcher1.stdout.readline().decode())
            launcher1.stdout.close()
            launcher1.wait(timeout=2.0)
            self.assertTrue(ready1["ok"])
            self.assertTrue(os.path.exists(sock1))

            c1 = nt.socket.socket(nt.socket.AF_UNIX, nt.socket.SOCK_STREAM)
            c1.connect(sock1)
            c1.sendall(nt.pack_frame(nt.MSG_ATTACH, nt._ATTACH_STRUCT.pack(0, 24, 80)))
            time.sleep(0.1)
            c1.close()  # disconnessione improvvisa senza MSG_HANDOFF

            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline and os.path.exists(sock1):
                time.sleep(0.05)
            self.assertFalse(os.path.exists(sock1))

            # Caso 2: MSG_HANDOFF con timeout 2s senza nuovo client -> proxy scade e pulisce socket
            sock2 = os.path.join(tmp, "timeout.sock")
            launcher2 = subprocess.Popen(
                [python_exe, script_path, "--pty-proxy", sock2],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
                close_fds=True,
            )
            launcher2.stdin.write(
                nt.json.dumps({"argv": ["/bin/sh"], "cwd": tmp, "rows": 24, "cols": 80}).encode()
            )
            launcher2.stdin.close()
            ready2 = nt.json.loads(launcher2.stdout.readline().decode())
            launcher2.stdout.close()
            launcher2.wait(timeout=2.0)
            self.assertTrue(ready2["ok"])

            reply = nt.send_proxy_control(sock2, nt.MSG_HANDOFF, nt._HANDOFF_STRUCT.pack(2))
            self.assertIsNotNone(reply)
            self.assertEqual(reply[0], nt.MSG_HANDOFF)

            deadline = time.monotonic() + 4.0
            while time.monotonic() < deadline and os.path.exists(sock2):
                time.sleep(0.05)
            self.assertFalse(os.path.exists(sock2))


if __name__ == "__main__":
    unittest.main()
