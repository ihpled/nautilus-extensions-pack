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


if __name__ == "__main__":
    unittest.main()
