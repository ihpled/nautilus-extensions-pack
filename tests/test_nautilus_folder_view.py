import os
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "extensions")))
import nautilus_folder_view as nfv


class FolderViewTests(unittest.TestCase):
    def test_parse_and_format_value(self):
        self.assertEqual(nfv.parse_value("grid:large"), ("grid", "large"))
        self.assertEqual(nfv.parse_value("list:small"), ("list", "small"))
        self.assertIsNone(nfv.parse_value("list:extra-large"))
        self.assertIsNone(nfv.parse_value("invalid"))
        self.assertIsNone(nfv.parse_value(""))
        self.assertEqual(nfv.format_value(("grid", "medium")), "grid:medium")

    def test_level_and_zoom_steps(self):
        self.assertEqual(nfv.level_for_icon_size("grid", 48), "small")
        self.assertEqual(nfv.level_for_icon_size("grid", 96), "medium")
        self.assertEqual(nfv.level_for_icon_size("list", 32), "medium")
        self.assertEqual(nfv.zoom_steps("grid", "small", "large"), 3)
        self.assertEqual(nfv.zoom_steps("list", "large", "small"), -2)

    def test_i18n_describe(self):
        self.assertEqual(nfv.describe(("grid", "large"), lang="en"), "grid, large icons")
        self.assertEqual(nfv.describe(("list", "small"), lang="it"), "elenco, icone piccole")
        self.assertEqual(nfv.detect_language({"LANG": "en_US.UTF-8"}), "en")
        self.assertEqual(nfv.detect_language({"LANG": "it_IT.UTF-8"}), "it")


if __name__ == "__main__":
    unittest.main()
