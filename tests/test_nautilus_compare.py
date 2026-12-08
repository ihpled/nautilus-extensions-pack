import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "extensions")))
import nautilus_compare as ncmp


class CompareTests(unittest.TestCase):
    def test_resolve_diff_command_files(self):
        fake_which = lambda name: f"/usr/bin/{name}" if name in ("meld", "code") else None
        self.assertEqual(
            ncmp.resolve_diff_command(["/a", "/b"], is_dir=False, which_fn=fake_which),
            ["/usr/bin/meld", "/a", "/b"],
        )
        # Preferenza esplicita su VS Code
        self.assertEqual(
            ncmp.resolve_diff_command(
                ["/a", "/b"], is_dir=False, preferred="code", which_fn=fake_which
            ),
            ["/usr/bin/code", "--diff", "/a", "/b"],
        )
        # Fallback su VS Code se Meld non è installato
        only_code = lambda name: "/usr/bin/code" if name == "code" else None
        self.assertEqual(
            ncmp.resolve_diff_command(["/a", "/b"], is_dir=False, which_fn=only_code),
            ["/usr/bin/code", "--diff", "/a", "/b"],
        )
        # 3-way richiede uno strumento compatibile (code non supporta 3-way)
        self.assertIsNone(
            ncmp.resolve_diff_command(["/a", "/b", "/c"], is_dir=False, which_fn=only_code)
        )
        self.assertEqual(
            ncmp.resolve_diff_command(["/a", "/b", "/c"], is_dir=False, which_fn=fake_which),
            ["/usr/bin/meld", "/a", "/b", "/c"],
        )

    def test_resolve_diff_command_folders(self):
        # VS Code non diffa cartelle -> salta code e sceglie meld
        both = lambda name: f"/usr/bin/{name}" if name in ("meld", "code") else None
        self.assertEqual(
            ncmp.resolve_diff_command(
                ["/dir1", "/dir2"], is_dir=True, preferred="code", which_fn=both
            ),
            ["/usr/bin/meld", "/dir1", "/dir2"],
        )
        only_code = lambda name: "/usr/bin/code" if name == "code" else None
        self.assertIsNone(
            ncmp.resolve_diff_command(["/dir1", "/dir2"], is_dir=True, which_fn=only_code)
        )

    def test_load_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "config.json")
            self.assertEqual(ncmp.load_config(p), {"tool": "auto"})
            with open(p, "w", encoding="utf-8") as f:
                json.dump({"tool": "code"}, f)
            self.assertEqual(ncmp.load_config(p), {"tool": "code"})
            with open(p, "w", encoding="utf-8") as f:
                json.dump({"tool": "invalid-tool"}, f)
            self.assertEqual(ncmp.load_config(p), {"tool": "auto"})

    def test_saved_selection_lifecycle(self):
        with tempfile.TemporaryDirectory() as tmp:
            f1 = os.path.join(tmp, "a.txt")
            f2 = os.path.join(tmp, "b.txt")
            d1 = os.path.join(tmp, "sub")
            open(f1, "w").close()
            open(f2, "w").close()
            os.mkdir(d1)

            class FakeFile:
                def __init__(self, path, is_dir=False):
                    self._path = path
                    self._is_dir = is_dir

                def get_uri_scheme(self):
                    return "file"

                def get_location(self):
                    return ncmp.Gio.File.new_for_path(self._path)

                def is_directory(self):
                    return self._is_dir

            ext = ncmp.CompareExtension()
            # 1 file senza selezione salvata -> solo "Seleziona per confronto"
            items = ext.get_file_items([FakeFile(f1)])
            self.assertEqual([i.get_property("name") for i in items], ["NautilusCompare::Select"])

            # Salva f1 -> su f1 stesso propone "Annulla", su f2 propone "Confronta con" + "Seleziona"
            ext.set_saved(f1, False, "a.txt")
            self.assertEqual(
                [i.get_property("name") for i in ext.get_file_items([FakeFile(f1)])],
                ["NautilusCompare::Clear"],
            )
            self.assertEqual(
                [i.get_property("name") for i in ext.get_file_items([FakeFile(f2)])],
                ["NautilusCompare::CompareWithSaved", "NautilusCompare::Select"],
            )
            # Tipo diverso (cartella) -> solo "Seleziona"
            self.assertEqual(
                [i.get_property("name") for i in ext.get_file_items([FakeFile(d1, True)])],
                ["NautilusCompare::Select"],
            )
            # 2 file insieme -> "Confronta" diretto
            self.assertEqual(
                [i.get_property("name") for i in ext.get_file_items([FakeFile(f1), FakeFile(f2)])],
                ["NautilusCompare::CompareSelected"],
            )
            # 1 file + 1 cartella -> nessuna voce
            self.assertEqual(
                ext.get_file_items([FakeFile(f1), FakeFile(d1, True)]),
                [],
            )


if __name__ == "__main__":
    unittest.main()
