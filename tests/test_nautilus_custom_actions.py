import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "extensions")))

import nautilus_custom_actions as nca


def _file(path, mime="text/plain", is_dir=False, scheme="file"):
    name = os.path.basename(path.rstrip("/")) or "/"
    uri = f"{scheme}://{path}" if path.startswith("/") else f"{scheme}://host/{name}"
    return {
        "uri": uri,
        "scheme": scheme,
        "path": path if scheme == "file" else None,
        "name": name,
        "mime": mime,
        "is_dir": is_dir,
    }


class ConfigTests(unittest.TestCase):
    def test_normalize_and_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "config.json")
            raw = {
                "version": 1,
                "actions": [
                    {
                        "id": "act1",
                        "label": "  Convert  ",
                        "command": "magick %f %d/%b.webp",
                        "submenu": "  Tools / Images /  ",
                        "contexts": ["file", "invalid", "file"],
                        "selection": "bogus",
                        "mimetypes": "Image/*, !image/webp",
                        "extensions": ".JPG, png, .tar.gz",
                    },
                    {
                        "id": "act1",  # duplicato -> rigenerato
                        "label": "Second",
                        "command": "echo %n",
                    },
                    {"label": "Missing command"},  # ignorato
                ],
            }
            self.assertTrue(nca.save_config(raw, path))
            loaded = nca.load_config(path)
            self.assertEqual(len(loaded["actions"]), 2)

            a0, a1 = loaded["actions"]
            self.assertEqual(a0["id"], "act1")
            self.assertNotEqual(a1["id"], "act1")
            self.assertEqual(a0["label"], "Convert")
            self.assertEqual(a0["submenu"], "Tools / Images")
            self.assertEqual(a0["contexts"], ["file"])
            self.assertEqual(a0["selection"], "any")
            self.assertEqual(a0["mimetypes"], ["image/*", "!image/webp"])
            self.assertEqual(a0["extensions"], ["jpg", "png", "tar.gz"])

    def test_reorder_actions_by_drop(self):
        actions = [{"id": "a"}, {"id": "b"}, {"id": "c"}, {"id": "d"}]
        res = nca.reorder_actions_by_drop(actions, "d", "b", place_after=False)
        self.assertEqual([x["id"] for x in res], ["a", "d", "b", "c"])
        res2 = nca.reorder_actions_by_drop(actions, "a", "c", place_after=True)
        self.assertEqual([x["id"] for x in res2], ["b", "c", "a", "d"])


class MatchingTests(unittest.TestCase):
    def test_context_and_selection(self):
        f1 = _file("/tmp/a.txt")
        f2 = _file("/tmp/b.txt")
        d1 = _file("/tmp/dir", mime="inode/directory", is_dir=True)

        act_file_single = nca.default_action(
            label="One", command="echo %f", contexts=["file"], selection="single"
        )
        self.assertTrue(nca.action_matches(act_file_single, [f1]))
        self.assertFalse(nca.action_matches(act_file_single, [f1, f2]))
        self.assertFalse(nca.action_matches(act_file_single, [d1]))
        self.assertFalse(nca.action_matches(act_file_single, [d1], is_background=True))

        act_multi = nca.default_action(
            label="Multi", command="echo %F", contexts=["file", "folder"], selection="multiple"
        )
        self.assertFalse(nca.action_matches(act_multi, [f1]))
        self.assertTrue(nca.action_matches(act_multi, [f1, d1]))

        act_bg = nca.default_action(
            label="BG", command="echo %d", contexts=["background"]
        )
        self.assertTrue(nca.action_matches(act_bg, [d1], is_background=True))
        self.assertFalse(nca.action_matches(act_bg, [d1], is_background=False))

    def test_mimetypes_extensions_pattern_and_local_only(self):
        jpg = _file("/tmp/IMG_0042.JPG", mime="image/jpeg")
        svg = _file("/tmp/icon.svg", mime="image/svg+xml")
        tgz = _file("/tmp/archive.tar.gz", mime="application/gzip")
        remote = _file("/remote/a.jpg", mime="image/jpeg", scheme="sftp")

        act_img = nca.default_action(
            label="Img",
            command="echo %f",
            mimetypes=["image/*", "!image/svg+xml"],
        )
        self.assertTrue(nca.action_matches(act_img, [jpg]))
        self.assertFalse(nca.action_matches(act_img, [svg]))
        self.assertFalse(nca.action_matches(act_img, [remote]))

        act_remote = nca.default_action(
            label="Remote",
            command="echo %u",
            mimetypes=["image/*"],
            local_only=False,
        )
        self.assertTrue(nca.action_matches(act_remote, [remote]))

        act_ext = nca.default_action(
            label="Arc",
            command="tar -tvf %f",
            extensions=["tar.gz", "zip", "=makefile"],
        )
        self.assertTrue(nca.action_matches(act_ext, [tgz]))
        self.assertTrue(nca.action_matches(act_ext, [_file("/tmp/Makefile")]))
        self.assertFalse(nca.action_matches(act_ext, [jpg]))

        # readonly_only: /etc non è scrivibile da utente normale, tmpdir sì
        with tempfile.TemporaryDirectory() as tmp:
            writable_f = os.path.join(tmp, "w.txt")
            with open(writable_f, "w", encoding="utf-8") as fh:
                fh.write("x")
            ro_f = os.path.join(tmp, "ro.txt")
            with open(ro_f, "w", encoding="utf-8") as fh:
                fh.write("x")
            os.chmod(ro_f, 0o444)
            try:
                act_ro = nca.default_action(label="Admin", command="echo %f", readonly_only=True)
                self.assertFalse(nca.action_matches(act_ro, [_file(writable_f)]))
                self.assertTrue(nca.action_matches(act_ro, [_file(ro_f)]))
            finally:
                os.chmod(ro_f, 0o644)

        act_glob = nca.default_action(label="Glob", command="echo %f", name_pattern="*.jpg")
        self.assertTrue(nca.action_matches(act_glob, [jpg]))
        self.assertFalse(nca.action_matches(act_glob, [tgz]))

        act_rx = nca.default_action(label="Rx", command="echo %f", name_pattern=r"re:^IMG_\d+\.")
        self.assertTrue(nca.action_matches(act_rx, [jpg]))
        self.assertFalse(nca.action_matches(act_rx, [svg]))

        act_bad_rx = nca.default_action(label="BadRx", command="echo %f", name_pattern="re:[unclosed")
        self.assertFalse(nca.action_matches(act_bad_rx, [jpg]))

        act_disabled = nca.default_action(label="Off", command="echo %f", enabled=False)
        self.assertFalse(nca.action_matches(act_disabled, [jpg]))


class ExpansionAndExecutionTests(unittest.TestCase):
    def test_shell_quoting_safety(self):
        tricky = _file("/tmp/my dir/a'b $(touch pwn);.jpg", mime="image/jpeg")
        cmd = nca.expand_shell_command("magick %f %d/%b.webp && echo %% %c", [tricky])
        # Verifica che la shell non esegua metacaratteri e produca esattamente il percorso atteso
        out = subprocess.check_output(
            ["/bin/sh", "-c", "printf '%s|%s|%s' " + nca.expand_shell_command("%f %d/%b.webp %%", [tricky])],
            text=True,
        )
        self.assertEqual(
            out,
            "/tmp/my dir/a'b $(touch pwn);.jpg|/tmp/my dir/a'b $(touch pwn);.webp|%",
        )
        self.assertIn("&& echo % 1", cmd)

    def test_argv_expansion_no_shell(self):
        f1 = _file("/tmp/one file.txt")
        f2 = _file("/tmp/two.txt")
        argv = nca.expand_argv_command("code --wait %F --count=%c", [f1, f2])
        self.assertEqual(argv, ["code", "--wait", "/tmp/one file.txt", "/tmp/two.txt", "--count=2"])

    def test_for_each_and_terminal_wrapper(self):
        f1 = _file("/tmp/a.txt")
        f2 = _file("/tmp/b.txt")
        act = nca.default_action(
            label="Test",
            command="echo %f",
            for_each=True,
            run_in_terminal=True,
            keep_terminal_open=True,
            workdir="/tmp",
        )
        invs = nca.build_execution_invocations(
            act,
            [f1, f2],
            which_fn=lambda exe: "/usr/bin/ptyxis" if exe == "ptyxis" else None,
        )
        self.assertEqual(len(invs), 2)
        argv0, cwd0 = invs[0]
        self.assertEqual(cwd0, "/tmp")
        self.assertEqual(argv0[0], "/usr/bin/ptyxis")
        self.assertIn("--working-directory=/tmp", argv0)
        self.assertIn("--", argv0)
        self.assertIn("read -r _", argv0[-1])

    def test_execute_action_uses_popen_nonblocking(self):
        f1 = _file("/tmp/a.txt")
        act = nca.default_action(label="Run", command="echo %n", use_shell=False, workdir="/tmp")
        calls = []

        def fake_popen(argv, **kwargs):
            calls.append((argv, kwargs))

        launched = nca.execute_action(act, [f1], popen_fn=fake_popen)
        self.assertEqual(launched, 1)
        self.assertEqual(calls[0][0], ["echo", "a.txt"])
        self.assertEqual(calls[0][1]["cwd"], "/tmp")
        self.assertTrue(calls[0][1]["start_new_session"])

    def test_shell_shebang_detection(self):
        self.assertEqual(nca.detect_shell_for_command("echo %f"), "/bin/sh")
        self.assertEqual(
            nca.detect_shell_for_command("#!/usr/bin/env bash\necho %f", which_fn=lambda _: "/usr/bin/bash"),
            "/usr/bin/bash",
        )
        self.assertEqual(
            nca.detect_shell_for_command("#!/bin/bash\nset -e\necho %f", which_fn=lambda _: "/bin/bash"),
            "/bin/bash",
        )

    def test_label_formatting(self):
        f1 = _file("/tmp/report.pdf", mime="application/pdf")
        f2 = _file("/tmp/notes.pdf", mime="application/pdf")
        self.assertEqual(
            nca.format_action_label("Compress %c files (%n)", [f1, f2]),
            "Compress 2 files (report.pdf)",
        )


class MenuTreeTests(unittest.TestCase):
    def test_nested_submenus_and_empty_omission(self):
        jpg = _file("/tmp/photo.jpg", mime="image/jpeg")
        actions = [
            nca.default_action(id="a1", label="Top", command="echo 1", contexts=["file"]),
            nca.default_action(
                id="a2",
                label="WebP",
                command="echo 2",
                submenu="Tools / Images",
                mimetypes=["image/*"],
            ),
            nca.default_action(
                id="a3",
                label="PDF Only",
                command="echo 3",
                submenu="Documents",
                mimetypes=["application/pdf"],
            ),
        ]
        tree = nca.build_menu_tree(actions, [jpg])
        self.assertEqual(len(tree), 2)
        self.assertEqual(tree[0]["kind"], "action")
        self.assertEqual(tree[0]["action"]["id"], "a1")
        self.assertEqual(tree[1]["kind"], "submenu")
        self.assertEqual(tree[1]["title"], "Tools")
        self.assertEqual(tree[1]["items"][0]["title"], "Images")
        self.assertEqual(tree[1]["items"][0]["items"][0]["action"]["id"], "a2")

        # Costruzione reale Nautilus.MenuItem + callback activate
        activated = []
        items = nca.build_nautilus_menu_items(
            actions, [jpg], activate_cb=lambda a, t, bg: activated.append((a["id"], len(t), bg))
        )
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0].props.name, "CustomActions::a1")
        self.assertEqual(items[1].props.name, "CustomActions::Submenu::Tools")
        items[0].emit("activate")
        self.assertEqual(activated, [("a1", 1, False)])

        # Le voci di sfondo usano suffisso ::bg per non collidere nel GActionMap di Nautilus
        bg_folder = {"path": "/tmp/d", "uri": "file:///tmp/d", "name": "d", "mime": "inode/directory", "is_dir": True, "is_local": True, "is_readonly": False}
        bg_actions = [
            nca.default_action(id="a1", label="Copy Path", command="echo %F", contexts=["file", "background"]),
            nca.default_action(id="a2", label="Sub", submenu="Tools", command="echo %f", contexts=["background"]),
        ]
        bg_items = nca.build_nautilus_menu_items(
            bg_actions, [bg_folder], is_background=True,
            activate_cb=lambda a, t, bg: activated.append((a["id"], len(t), bg)),
        )
        self.assertEqual(bg_items[0].props.name, "CustomActions::a1::bg")
        self.assertEqual(bg_items[1].props.name, "CustomActions::Submenu::Tools::bg")
        bg_items[0].emit("activate")
        self.assertEqual(activated[-1], ("a1", 1, True))


class GtkUiTests(unittest.TestCase):
    def test_windows_instantiate_and_save(self):
        if nca.Gdk.Display.get_default() is None:
            self.skipTest("No graphical display available")

        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = os.path.join(tmp, "config.json")
            mgr = nca.CustomActionsManager(config_path=cfg_path, auto_attach=False)
            win = nca.CustomActionsWindow(mgr)
            self.assertTrue(win.empty_status.get_visible())

            # Salva un'azione tramite ActionEditorWindow (editor multi-riga + sync da file esterno)
            editor = nca.ActionEditorWindow(win, action=None, on_save=win._on_action_saved)
            self.assertFalse(editor.save_btn.get_sensitive())
            editor.label_row.set_text("Echo Name & Path")
            editor.set_command_text("echo %n %f")
            self.assertTrue(editor.save_btn.get_sensitive())
            self.assertIn("vacation photo.jpg", editor.preview_lbl.get_text())
            if nca.GtkSource is not None:
                self.assertIsInstance(editor.cmd_view, nca.GtkSource.View)
                self.assertTrue(editor.cmd_view.get_show_line_numbers())
                self.assertTrue(editor.cmd_view.get_auto_indent())
                self.assertTrue(editor.cmd_view.get_indent_on_tab())
                self.assertEqual(editor.cmd_buffer.get_language().get_id(), "sh")
                editor.set_command_text("#!/usr/bin/env python3\nprint(1)")
                self.assertEqual(editor.cmd_buffer.get_language().get_id(), "python3")
                editor.set_command_text("echo %n %f")

            # Verifica creazione file temp + reload da editor esterno + cleanup
            ext_path = editor._ensure_external_temp_file()
            ext_dir = editor._ext_tmp_dir
            self.assertTrue(os.path.isfile(ext_path))
            with open(ext_path, "w", encoding="utf-8") as fh:
                fh.write("#!/usr/bin/env bash\necho %n\necho %f\n")
            editor._reload_from_external_file()
            self.assertEqual(editor.get_command_text(), "#!/usr/bin/env bash\necho %n\necho %f")

            editor._on_save_clicked()
            editor._on_close_cleanup()
            self.assertFalse(os.path.exists(ext_dir))

            self.assertEqual(len(mgr.config["actions"]), 1)
            self.assertFalse(win.empty_status.get_visible())
            self.assertEqual(len(win.item_rows), 1)
            # Verifica persistenza su disco
            with open(cfg_path, "r", encoding="utf-8") as f:
                saved = json.load(f)
            self.assertEqual(saved["actions"][0]["label"], "Echo Name & Path")
            self.assertIn("\n", saved["actions"][0]["command"])

            win.destroy()


if __name__ == "__main__":
    unittest.main()
