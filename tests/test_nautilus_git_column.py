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
        self.assertEqual(st.summary(), "main ↑1 · 3 changes")
        self.assertTrue(st.has_tracked_changes("src"))
        self.assertFalse(st.has_tracked_changes("tmp"))

    def test_config_roundtrip_and_i18n(self):
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, "config.json")
            self.assertEqual(ngc.load_config(p), {"enabled": True})
            ngc.save_config({"enabled": False}, p)
            self.assertEqual(ngc.load_config(p), {"enabled": False})
        self.assertEqual(ngc.detect_language({"LANG": "en_US.UTF-8"}), "en")
        self.assertEqual(ngc.detect_language({"LANG": "it_IT.UTF-8"}), "it")
        self.assertEqual(ngc._("menu_toggle", lang="en"), "Git Status")
        self.assertEqual(ngc._("menu_toggle", lang="it"), "Stato Git")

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


if __name__ == "__main__":
    unittest.main()
