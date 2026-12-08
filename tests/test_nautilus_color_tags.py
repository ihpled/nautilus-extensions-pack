import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "extensions")))
import nautilus_color_tags as nct


class ColorTagsTests(unittest.TestCase):
    def test_parse_and_serialize_canonical_order(self):
        self.assertEqual(nct.parse_tags("blue, red, invalid, red, GREEN"), ["red", "green", "blue"])
        self.assertEqual(nct.parse_tags(""), [])
        self.assertEqual(nct.parse_tags(None), [])
        self.assertEqual(nct.serialize_tags(["purple", "red", "bogus"]), "red,purple")
        self.assertEqual(nct.serialize_tags([]), "")

    def test_toggle_tag_for_selection(self):
        # Nessuno ha "red" -> aggiunge a tutti
        self.assertEqual(
            nct.toggle_tag_for_selection([[], ["blue"]], "red"),
            [["red"], ["red", "blue"]],
        )
        # Solo alcuni hanno "red" -> aggiunge a tutti
        self.assertEqual(
            nct.toggle_tag_for_selection([["red"], ["blue"]], "red"),
            [["red"], ["red", "blue"]],
        )
        # Tutti hanno "red" -> rimuove da tutti
        self.assertEqual(
            nct.toggle_tag_for_selection([["red"], ["red", "blue"]], "red"),
            [[], ["blue"]],
        )

    def test_format_column_and_menu_labels(self):
        self.assertEqual(nct.format_tags_column([], lang="en"), "")
        self.assertEqual(nct.format_tags_column(["red"], lang="it"), "🔴 Rosso")
        self.assertEqual(nct.format_tags_column(["blue", "red"], lang="en"), "🔴🔵 Red, Blue")
        self.assertEqual(
            nct.format_tags_column(["red"], custom_labels={"red": "Urgent"}, lang="en"),
            "🔴 Urgent",
        )
        self.assertEqual(nct.format_menu_item_label("green", "all", lang="it"), "✓ 🟢 Verde")
        self.assertEqual(nct.format_menu_item_label("green", "some", lang="it"), "– 🟢 Verde")
        self.assertEqual(nct.format_menu_item_label("green", "none", lang="it"), "🟢 Verde")

    def test_custom_labels_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "config.json")
            self.assertEqual(nct.load_custom_labels(p), {})
            with open(p, "w", encoding="utf-8") as f:
                json.dump({"labels": {"red": "Urgente", "unknown": "Ignore"}}, f)
            self.assertEqual(nct.load_custom_labels(p), {"red": "Urgente"})

    def test_gvfs_metadata_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "tagged.txt")
            open(p, "w").close()
            gf = nct.Gio.File.new_for_path(p)
            self.assertEqual(nct.read_file_tags(gf), [])
            self.assertTrue(nct.write_file_tags(gf, ["blue", "red"]))
            self.assertEqual(nct.read_file_tags(gf), ["red", "blue"])
            self.assertTrue(nct.write_file_tags(gf, []))
            self.assertEqual(nct.read_file_tags(gf), [])


if __name__ == "__main__":
    unittest.main()
