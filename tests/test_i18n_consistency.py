import os
import string
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "extensions")))

import nautilus_bulk_rename
import nautilus_checksums
import nautilus_color_tags
import nautilus_compare
import nautilus_context_menu
import nautilus_custom_actions
import nautilus_filter_bar
import nautilus_folder_size
import nautilus_folder_view
import nautilus_git_column
import nautilus_preview_panel
import nautilus_split_view
import nautilus_statusbar
import nautilus_symlink
import nautilus_terminal

EXPECTED_LANGS = ("en", "it", "fr", "de", "es")
MODULES = (
    nautilus_terminal,
    nautilus_preview_panel,
    nautilus_split_view,
    nautilus_statusbar,
    nautilus_filter_bar,
    nautilus_bulk_rename,
    nautilus_checksums,
    nautilus_compare,
    nautilus_color_tags,
    nautilus_context_menu,
    nautilus_custom_actions,
    nautilus_folder_size,
    nautilus_folder_view,
    nautilus_git_column,
    nautilus_symlink,
)


def _placeholders(text):
    fmt = string.Formatter()
    return {field for _, field, _, _ in fmt.parse(text) if field is not None}


class I18NConsistencyTests(unittest.TestCase):
    def test_all_languages_and_keys_match(self):
        for mod in MODULES:
            with self.subTest(module=mod.__name__):
                self.assertEqual(set(mod.TRANSLATIONS.keys()), set(EXPECTED_LANGS))
                en_table = mod.TRANSLATIONS["en"]
                for lang in EXPECTED_LANGS:
                    table = mod.TRANSLATIONS[lang]
                    self.assertEqual(
                        set(table.keys()),
                        set(en_table.keys()),
                        f"Key mismatch in {mod.__name__} [{lang}]",
                    )
                    for key, en_val in en_table.items():
                        val = table[key]
                        self.assertTrue(val, f"Empty translation {mod.__name__}[{lang}][{key}]")
                        self.assertEqual(
                            _placeholders(val),
                            _placeholders(en_val),
                            f"Placeholder mismatch in {mod.__name__}[{lang}][{key}]",
                        )

    def test_detect_language_all_locales(self):
        cases = [
            ({"LANG": "en_US.UTF-8"}, "en"),
            ({"LANG": "it_IT.UTF-8"}, "it"),
            ({"LANG": "fr_FR.UTF-8"}, "fr"),
            ({"LANG": "fr_CA.UTF-8"}, "fr"),
            ({"LANG": "de_DE.UTF-8"}, "de"),
            ({"LANG": "de_AT.UTF-8"}, "de"),
            ({"LANG": "es_ES.UTF-8"}, "es"),
            ({"LANG": "es_MX.UTF-8"}, "es"),
            ({"LANGUAGE": "pt_BR:es:en"}, "es"),
            ({"LC_ALL": "C", "LANG": "fr_FR.UTF-8"}, "en"),
            ({"LANG": "ja_JP.UTF-8"}, "en"),
            ({"LANG": "en_US.UTF-8", "LC_NUMERIC": "de_DE.UTF-8"}, "en"),
        ]
        for mod in MODULES:
            for env, expected in cases:
                with self.subTest(module=mod.__name__, env=env):
                    self.assertEqual(mod.detect_language(env), expected)


if __name__ == "__main__":
    unittest.main()
