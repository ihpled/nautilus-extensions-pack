import datetime
import os
import struct
import sys
import tempfile
import unittest

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("GLib", "2.0")
from gi.repository import Adw, GLib, Gtk  # type: ignore  # noqa: E402

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "extensions")))
import nautilus_bulk_rename as nbr


def _build_synthetic_exif_jpeg(date_ascii="2026:07:14 18:30:45"):
    """Crea un file JPEG minimale valido con header APP1/TIFF e tag DateTimeOriginal."""
    date_bytes = date_ascii.encode("ascii") + b"\x00"
    # TIFF little-endian:
    # 0..7:   Header "II", 42, offset IFD0 = 8
    # 8..25:  IFD0 (1 entry: ExifIFDPointer 0x8769 -> offset 26) + next_ifd=0 (2+12+4=18)
    # 26..43: ExifIFD (1 entry: DateTimeOriginal 0x9003 -> offset 44) + next_ifd=0 (18)
    # 44..:   date_bytes
    header = b"II" + struct.pack("<HI", 42, 8)
    ifd0 = struct.pack("<H", 1) + struct.pack("<HHII", 0x8769, 4, 1, 26) + struct.pack("<I", 0)
    exif_ifd = (
        struct.pack("<H", 1)
        + struct.pack("<HHII", 0x9003, 2, len(date_bytes), 44)
        + struct.pack("<I", 0)
    )
    tiff = header + ifd0 + exif_ifd + date_bytes
    app1_payload = b"Exif\x00\x00" + tiff
    app1 = b"\xff\xe1" + struct.pack(">H", len(app1_payload) + 2) + app1_payload
    return b"\xff\xd8" + app1 + b"\xff\xd9"


def _make_item(path, is_dir=False, mtime=None, created_dt=None, exif_dt=None, enabled=True):
    return {
        "path": path,
        "name": os.path.basename(path),
        "is_dir": is_dir,
        "mtime": mtime or datetime.datetime(2026, 5, 10, 12, 0, 0),
        "created_dt": created_dt,
        "exif_dt": exif_dt,
        "size": 100,
        "enabled": enabled,
    }


class PureLogicTests(unittest.TestCase):
    def test_split_name_ext(self):
        self.assertEqual(nbr.split_name_ext("photo.JPG"), ("photo", ".JPG"))
        self.assertEqual(nbr.split_name_ext("backup.tar.gz"), ("backup", ".tar.gz"))
        self.assertEqual(nbr.split_name_ext("archive.tar.xz"), ("archive", ".tar.xz"))
        self.assertEqual(nbr.split_name_ext(".bashrc"), (".bashrc", ""))
        self.assertEqual(nbr.split_name_ext("v1.2.3", is_dir=True), ("v1.2.3", ""))

    def test_natural_sort_key(self):
        names = ["img10.jpg", "img2.jpg", "img1.jpg", "IMG20.jpg"]
        self.assertEqual(
            sorted(names, key=nbr.natural_sort_key),
            ["img1.jpg", "img2.jpg", "img10.jpg", "IMG20.jpg"],
        )

    def test_case_transforms(self):
        self.assertEqual(nbr.apply_case_transform("Hello World", "lower"), "hello world")
        self.assertEqual(nbr.apply_case_transform("Hello World", "upper"), "HELLO WORLD")
        self.assertEqual(nbr.apply_case_transform("my_file-name", "title"), "My_File-Name")
        self.assertEqual(nbr.apply_case_transform("HELLO WORLD", "sentence"), "Hello world")
        self.assertEqual(nbr.apply_case_transform("MyPhotoFile 01", "snake"), "my_photo_file_01")
        self.assertEqual(nbr.apply_case_transform("MyPhotoFile_01", "kebab"), "my-photo-file-01")

    def test_find_replace_regex_and_tokens(self):
        item = _make_item(
            "/tmp/Vacation/IMG_0042.JPG",
            mtime=datetime.datetime(2026, 6, 1, 9, 0, 0),
            exif_dt=datetime.datetime(2026, 7, 14, 18, 30, 0),
        )
        rules = nbr.default_rules()
        rules.update(
            {
                "find": r"IMG_(\d+)",
                "replace": r"{parent}_{exif:%Y%m%d}_\1_{n:03d}",
                "use_regex": True,
                "ext_case_mode": "lower",
            }
        )
        rx, err = nbr.compile_find_regex(rules)
        self.assertIsNone(err)
        self.assertEqual(
            nbr.compute_new_name(item, rules, 7, compiled_rx=rx),
            "Vacation_20260714_0042_007.jpg",
        )

    def test_numbering_prefix_date_and_scope(self):
        item = _make_item(
            "/tmp/docs/  Draft  Report .PDF",
            mtime=datetime.datetime(2026, 12, 8, 10, 0, 0),
        )
        rules = nbr.default_rules()
        rules.update(
            {
                "date_mode": "prefix",
                "date_source": "mtime",
                "date_format": "%Y-%m-%d",
                "numbering_mode": "suffix",
                "num_pad": 3,
                "trim_whitespace": True,
                "case_mode": "kebab",
                "ext_case_mode": "lower",
            }
        )
        self.assertEqual(
            nbr.compute_new_name(item, rules, 5),
            "2026-12-08-draft-report-005.pdf",
        )

        # Numbering = replace + prefix
        rules2 = nbr.default_rules()
        rules2.update({"numbering_mode": "replace", "prefix": "Slide_", "num_pad": 2})
        self.assertEqual(nbr.compute_new_name(item, rules2, 3), "Slide_03.PDF")

        # Scope = extension only
        rules3 = nbr.default_rules()
        rules3.update({"scope": "ext", "find": "PDF", "replace": "txt"})
        rx3, _ = nbr.compile_find_regex(rules3)
        self.assertEqual(nbr.compute_new_name(item, rules3, 1, compiled_rx=rx3), "  Draft  Report .txt")

    def test_created_date_sources_tokens_and_stat(self):
        with_created = _make_item(
            "/tmp/docs/notes.txt",
            mtime=datetime.datetime(2026, 12, 8, 10, 0, 0),
            created_dt=datetime.datetime(2026, 1, 15, 8, 30, 0),
        )
        without_created = _make_item(
            "/tmp/docs/notes.txt",
            mtime=datetime.datetime(2026, 12, 8, 10, 0, 0),
            created_dt=None,
        )

        # created_or_mtime usa created_dt se presente, altrimenti mtime
        rules = nbr.default_rules()
        rules.update({"date_mode": "prefix", "date_source": "created_or_mtime", "date_format": "%Y-%m-%d"})
        self.assertEqual(nbr.compute_new_name(with_created, rules, 1), "2026-01-15_notes.txt")
        self.assertEqual(nbr.compute_new_name(without_created, rules, 1), "2026-12-08_notes.txt")

        # created_only non inserisce nulla se manca created_dt
        rules["date_source"] = "created_only"
        self.assertEqual(nbr.compute_new_name(with_created, rules, 1), "2026-01-15_notes.txt")
        self.assertEqual(nbr.compute_new_name(without_created, rules, 1), "notes.txt")

        # Token {created} e {created:%Y%m%d}
        tok_rules = nbr.default_rules()
        tok_rules["prefix"] = "{created:%Y%m%d}_"
        self.assertEqual(nbr.compute_new_name(with_created, tok_rules, 1), "20260115_notes.txt")
        self.assertEqual(nbr.compute_new_name(without_created, tok_rules, 1), "20261208_notes.txt")

        # populate_stat_metadata popola mtime e (su FS con statx btime) created_dt
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "probe.txt")
            with open(p, "w", encoding="utf-8") as f:
                f.write("ok")
            it = _make_item(p, mtime=None, created_dt=None)
            it["mtime"] = None
            nbr.populate_stat_metadata([it])
            self.assertIsInstance(it["mtime"], datetime.datetime)
            # Su /tmp (tmpfs) created_dt può essere None o datetime, ma non deve mai sollevare errori
            self.assertTrue(it["created_dt"] is None or isinstance(it["created_dt"], datetime.datetime))

    def test_plan_conflicts_and_disabled_items(self):
        items = [
            _make_item("/dir/a.txt"),
            _make_item("/dir/b.txt"),
            _make_item("/dir/c.txt", enabled=False),
        ]
        # Tutti rinominati in "same.txt" -> conflitto duplicato
        rules = nbr.default_rules()
        rules["find"] = r".+"
        rules["replace"] = "same"
        rules["use_regex"] = True
        entries, rx_err = nbr.plan_renames(items, rules, existing_checker=lambda _: False, lang="en")
        self.assertIsNone(rx_err)
        self.assertIsNotNone(entries[0]["error"])
        self.assertIsNotNone(entries[1]["error"])
        self.assertIsNone(entries[2]["error"])  # disabilitato, non cambia

        # Rinominare a.txt in c.txt (disabilitato, quindi resta lì) -> conflitto!
        rules2 = nbr.default_rules()
        rules2["find"] = "a"
        rules2["replace"] = "c"
        entries2, _ = nbr.plan_renames(items, rules2, existing_checker=lambda _: False, lang="en")
        self.assertIsNotNone(entries2[0]["error"])

        # Contatore salta gli elementi disabilitati
        items3 = [
            _make_item("/dir/x.txt", enabled=True),
            _make_item("/dir/y.txt", enabled=False),
            _make_item("/dir/z.txt", enabled=True),
        ]
        rules3 = nbr.default_rules()
        rules3.update({"numbering_mode": "replace", "num_start": 1, "num_pad": 2})
        entries3, _ = nbr.plan_renames(items3, rules3, existing_checker=lambda _: False, lang="en")
        self.assertEqual(entries3[0]["new_name"], "01.txt")
        self.assertEqual(entries3[1]["new_name"], "y.txt")
        self.assertEqual(entries3[2]["new_name"], "02.txt")

    def test_execute_renames_swap_chain_and_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = os.path.join(tmp, "a.txt")
            b = os.path.join(tmp, "b.txt")
            c = os.path.join(tmp, "c.txt")
            with open(a, "w", encoding="utf-8") as f:
                f.write("A")
            with open(b, "w", encoding="utf-8") as f:
                f.write("B")
            with open(c, "w", encoding="utf-8") as f:
                f.write("C")

            # Ciclo a->b, b->c, c->a
            count, errs = nbr.execute_renames([(a, b), (b, c), (c, a)])
            self.assertEqual(count, 3)
            self.assertEqual(errs, [])
            with open(b, encoding="utf-8") as f:
                self.assertEqual(f.read(), "A")
            with open(c, encoding="utf-8") as f:
                self.assertEqual(f.read(), "B")
            with open(a, encoding="utf-8") as f:
                self.assertEqual(f.read(), "C")

            # Rollback su errore (secondo file sorgente inesistente)
            missing = os.path.join(tmp, "does_not_exist.txt")
            dst1 = os.path.join(tmp, "renamed_a.txt")
            dst2 = os.path.join(tmp, "renamed_missing.txt")
            count2, errs2 = nbr.execute_renames([(a, dst1), (missing, dst2)])
            self.assertEqual(count2, 0)
            self.assertTrue(errs2)
            # `a` deve essere tornato al suo posto grazie al rollback
            self.assertTrue(os.path.exists(a))
            self.assertFalse(os.path.exists(dst1))

    def test_exif_pure_jpeg_parser(self):
        self.assertEqual(
            nbr.parse_exif_date_string("2026:07:14 18:30:45"),
            datetime.datetime(2026, 7, 14, 18, 30, 45),
        )
        self.assertIsNone(nbr.parse_exif_date_string("0000:00:00 00:00:00"))

        with tempfile.TemporaryDirectory() as tmp:
            jpg = os.path.join(tmp, "sample.jpg")
            with open(jpg, "wb") as f:
                f.write(_build_synthetic_exif_jpeg("2026:07:14 18:30:45"))
            self.assertEqual(
                nbr._read_jpeg_exif_pure(jpg),
                datetime.datetime(2026, 7, 14, 18, 30, 45),
            )
            self.assertEqual(
                nbr.read_exif_datetime(jpg),
                datetime.datetime(2026, 7, 14, 18, 30, 45),
            )


class GtkIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Gtk.init()
        Adw.init()

    def _drain(self):
        ctx = GLib.MainContext.default()
        while ctx.pending():
            ctx.iteration(False)

    def test_window_preview_and_apply_renames(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = []
            for name in ("Photo 2.JPG", "Photo 10.JPG", "Photo 1.JPG"):
                p = os.path.join(tmp, name)
                with open(p, "w", encoding="utf-8") as f:
                    f.write(name)
                paths.append(p)

            items = [_make_item(p) for p in paths]
            win = nbr.BulkRenameWindow(None, items)
            self._drain()

            # Ordinamento naturale iniziale: 1, 2, 10
            self.assertEqual(
                [win.store.get_item(i).orig_name for i in range(win.store.get_n_items())],
                ["Photo 1.JPG", "Photo 2.JPG", "Photo 10.JPG"],
            )
            self.assertFalse(win.rename_btn.get_sensitive())

            # Imposta prefisso + numerazione replace + estensione minuscola
            win.prefix_row.set_text("Trip_")
            win.num_mode_row.set_selected(3)  # replace
            win.ext_case_row.set_selected(1)  # lower
            self._drain()

            self.assertTrue(win.rename_btn.get_sensitive())
            self.assertEqual(
                [win.store.get_item(i).new_name for i in range(win.store.get_n_items())],
                ["Trip_01.jpg", "Trip_02.jpg", "Trip_03.jpg"],
            )

            win.apply_renames()
            self._drain()

            self.assertEqual(
                sorted(os.listdir(tmp)),
                ["Trip_01.jpg", "Trip_02.jpg", "Trip_03.jpg"],
            )
            with open(os.path.join(tmp, "Trip_01.jpg"), encoding="utf-8") as f:
                self.assertEqual(f.read(), "Photo 1.JPG")
            win.destroy()


if __name__ == "__main__":
    unittest.main()
