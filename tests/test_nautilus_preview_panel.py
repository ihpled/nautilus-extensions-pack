import io
import os
import re
import sys
import tarfile
import tempfile
import time
import unittest
import zipfile
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import patch

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk  # type: ignore  # noqa: E402

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "extensions")))
import nautilus_preview_panel as npp


class PureLogicTests(unittest.TestCase):
    def test_format_helpers(self):
        self.assertEqual(npp.format_size(1500, decimal_point=","), "1,5 kB")
        self.assertEqual(npp.format_size(1500, decimal_point="."), "1.5 kB")
        self.assertEqual(npp.format_duration(65), "1:05")
        self.assertEqual(npp.format_duration(3661), "1:01:01")
        self.assertTrue(npp.format_permissions(0o100644).startswith("rw-r--r--"))
        self.assertEqual(npp.detect_language({"LANG": "it_IT.UTF-8"}), "it")
        self.assertEqual(npp.detect_language({"LANG": "en_US.UTF-8"}), "en")
        self.assertEqual(npp._("preview_title", lang="en"), "Preview")
        self.assertEqual(npp._("preview_title", lang="it"), "Anteprima")

    def test_is_text_like(self):
        self.assertTrue(npp.is_text_like("text/plain", "/tmp/a.txt"))
        self.assertTrue(npp.is_text_like("application/json", "/tmp/a.json"))
        self.assertTrue(npp.is_text_like("", "/tmp/Makefile"))
        self.assertTrue(npp.is_text_like("", "/tmp/script.py"))
        self.assertFalse(npp.is_text_like("application/octet-stream", "/tmp/blob.bin"))

    def test_read_text_snippet_and_binary_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            txt = os.path.join(tmp, "hello.py")
            with open(txt, "w", encoding="utf-8") as f:
                f.write("print('ciao')\n" * 10)
            content, trunc = npp.read_text_snippet(txt, max_lines=5)
            self.assertIsNotNone(content)
            self.assertTrue(trunc)
            self.assertEqual(len(content.splitlines()), 5)

            binary = os.path.join(tmp, "bin.dat")
            with open(binary, "wb") as f:
                f.write(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")
            content, _ = npp.read_text_snippet(binary)
            self.assertIsNone(content)

    def test_quick_dir_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "sub"))
            with open(os.path.join(tmp, "a.txt"), "w", encoding="utf-8") as f:
                f.write("hello")
            summary = npp.quick_dir_summary(tmp)
            self.assertEqual(summary["files"], 1)
            self.assertEqual(summary["dirs"], 1)
            self.assertEqual(summary["bytes"], 5)
            self.assertEqual(summary["sample"][0], ("sub", True))

    def test_config_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "config.json")
            self.assertEqual(
                npp.load_config(p),
                {
                    "width": npp.DEFAULT_WIDTH,
                    "visible": False,
                    "auto_folders": [],
                    "remote_previews": npp.DEFAULT_REMOTE_PREVIEWS,
                    "remote_preview_max_mb": npp.DEFAULT_REMOTE_MAX_MB,
                    "office_pdf_previews": npp.DEFAULT_OFFICE_PDF_PREVIEWS,
                },
            )
            pics = os.path.join(tmp, "Pictures")
            os.makedirs(pics)
            npp.save_config(
                {
                    "width": 380,
                    "visible": True,
                    "auto_folders": [pics],
                    "remote_previews": False,
                    "remote_preview_max_mb": 25,
                    "office_pdf_previews": False,
                },
                p,
            )
            self.assertEqual(
                npp.load_config(p),
                {
                    "width": 380,
                    "visible": True,
                    "auto_folders": [os.path.realpath(pics)],
                    "remote_previews": False,
                    "remote_preview_max_mb": 25,
                    "office_pdf_previews": False,
                },
            )
            self.assertEqual(npp.remote_max_bytes({"remote_previews": False, "remote_preview_max_mb": 25}), 0)
            self.assertEqual(
                npp.remote_max_bytes({"remote_previews": True, "remote_preview_max_mb": 5}),
                5 * 1024 * 1024,
            )

    def _make_sample_docx_bytes(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(
                "[Content_Types].xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                '<Default Extension="xml" ContentType="application/xml"/>'
                '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
                "</Types>",
            )
            zf.writestr(
                "_rels/.rels",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
                "</Relationships>",
            )
            zf.writestr(
                "docProps/core.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties"'
                ' xmlns:dc="http://purl.org/dc/elements/1.1/">'
                "<dc:title>Quarterly Report</dc:title>"
                "<dc:creator>Ada Lovelace</dc:creator>"
                "</cp:coreProperties>",
            )
            zf.writestr(
                "docProps/app.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties">'
                "<Pages>3</Pages><Words>420</Words>"
                "</Properties>",
            )
            zf.writestr(
                "word/document.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                "<w:body>"
                "<w:p><w:r><w:t>Hello Office Preview</w:t></w:r></w:p>"
                "<w:p><w:r><w:t>Col1</w:t><w:tab/><w:t>Col2</w:t><w:br/><w:t>Second line</w:t></w:r></w:p>"
                "</w:body></w:document>",
            )
        return buf.getvalue()

    def _make_sample_xlsx_bytes(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(
                "xl/workbook.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
                ' xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                "<sheets>"
                '<sheet name="Budget" sheetId="1" r:id="rId1"/>'
                '<sheet name="Notes" sheetId="2" r:id="rId2"/>'
                "</sheets></workbook>",
            )
            zf.writestr(
                "xl/_rels/workbook.xml.rels",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Target="worksheets/sheet1.xml"/>'
                "</Relationships>",
            )
            zf.writestr(
                "xl/sharedStrings.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                "<si><t>Item</t></si><si><t>Qty</t></si><si><t>Active</t></si>"
                "<si><t>Widget</t></si>"
                "</sst>",
            )
            zf.writestr(
                "xl/worksheets/sheet1.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                "<sheetData>"
                '<row r="1">'
                '<c r="A1" t="s"><v>0</v></c>'
                '<c r="B1" t="s"><v>1</v></c>'
                '<c r="D1" t="s"><v>2</v></c>'
                "</row>"
                '<row r="2">'
                '<c r="A2" t="s"><v>3</v></c>'
                '<c r="B2"><v>42</v></c>'
                '<c r="C2" t="inlineStr"><is><t>Inline</t></is></c>'
                '<c r="D2" t="b"><v>1</v></c>'
                "</row>"
                "</sheetData></worksheet>",
            )
        return buf.getvalue()

    def _make_sample_pptx_bytes(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("ppt/presentation.xml", "<p:presentation xmlns:p='urn:p'/>")
            zf.writestr(
                "ppt/slides/slide1.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"'
                ' xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
                "<a:p><a:r><a:t>Kickoff Deck</a:t></a:r></a:p>"
                "</p:sld>",
            )
            zf.writestr(
                "ppt/slides/slide2.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"'
                ' xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
                "<a:p><a:r><a:t>Next Steps</a:t></a:r></a:p>"
                "</p:sld>",
            )
        return buf.getvalue()

    def _make_sample_odf_bytes(self, kind="odt"):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            mime_map = {
                "odt": "application/vnd.oasis.opendocument.text",
                "ods": "application/vnd.oasis.opendocument.spreadsheet",
                "odp": "application/vnd.oasis.opendocument.presentation",
            }
            zf.writestr("mimetype", mime_map[kind].encode("ascii"))
            zf.writestr(
                "meta.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<office:document-meta xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0"'
                ' xmlns:dc="http://purl.org/dc/elements/1.1/"'
                ' xmlns:meta="urn:oasis:names:tc:opendocument:xmlns:meta:1.0">'
                "<office:meta>"
                "<dc:title>ODF Title</dc:title>"
                "<meta:initial-creator>Grace Hopper</meta:initial-creator>"
                '<meta:document-statistic meta:page-count="2" meta:word-count="99"/>'
                "</office:meta></office:document-meta>",
            )
            if kind == "odt":
                zf.writestr(
                    "content.xml",
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<office:document-content xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0"'
                    ' xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0">'
                    "<office:body><office:text>"
                    '<text:h>Heading<text:s text:c="2"/>One</text:h>'
                    "<text:p>Body paragraph</text:p>"
                    "</office:text></office:body></office:document-content>",
                )
            elif kind == "ods":
                zf.writestr(
                    "content.xml",
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<office:document-content xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0"'
                    ' xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0"'
                    ' xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0">'
                    "<office:body><office:spreadsheet>"
                    '<table:table table:name="Sales">'
                    "<table:table-row>"
                    "<table:table-cell><text:p>Month</text:p></table:table-cell>"
                    "<table:table-cell><text:p>Total</text:p></table:table-cell>"
                    "</table:table-row>"
                    "<table:table-row>"
                    "<table:table-cell><text:p>Jan</text:p></table:table-cell>"
                    '<table:table-cell office:value="1200"><text:p>1200</text:p></table:table-cell>'
                    "</table:table-row>"
                    '<table:table-row table:number-rows-repeated="1000000">'
                    '<table:table-cell table:number-columns-repeated="1024"/>'
                    "</table:table-row>"
                    "</table:table>"
                    "</office:spreadsheet></office:body></office:document-content>",
                )
            elif kind == "odp":
                zf.writestr(
                    "content.xml",
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<office:document-content xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0"'
                    ' xmlns:draw="urn:oasis:names:tc:opendocument:xmlns:drawing:1.0"'
                    ' xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0">'
                    "<office:body><office:presentation>"
                    '<draw:page draw:name="page1"><text:p>First ODP Slide</text:p></draw:page>'
                    '<draw:page draw:name="page2"><text:p>Second ODP Slide</text:p></draw:page>'
                    "</office:presentation></office:body></office:document-content>",
                )
        return buf.getvalue()

    def test_is_office_file_and_merge_meta_rows(self):
        for name in (
            "a.docx", "A.XLSX", "deck.pptx", "doc.odt", "calc.ods", "slides.odp",
            "legacy.doc", "old.xls", "old.ppt", "note.rtf", "draw.odg",
        ):
            self.assertTrue(npp.is_office_file("", f"/tmp/{name}"), name)
        for mime in (
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "application/vnd.oasis.opendocument.spreadsheet",
            "application/msword",
            "text/rtf",
        ):
            self.assertTrue(npp.is_office_file(mime, "/tmp/noext"), mime)
        self.assertFalse(npp.is_office_file("application/pdf", "/tmp/a.pdf"))
        self.assertFalse(npp.is_office_file("application/zip", "/tmp/a.zip"))
        self.assertFalse(npp.is_office_file("text/plain", "/tmp/a.txt"))

        merged = npp._merge_meta_rows(
            [("Pages", "4"), ("Title", "From PDF"), ("Empty", "")],
            [("Title", "From Office"), ("Author", "Ada"), ("Pages", "3")],
        )
        self.assertEqual(merged, [("Pages", "4"), ("Title", "From PDF"), ("Author", "Ada")])

    def test_inspect_office_ooxml_and_odf(self):
        docx_info = npp.inspect_office_bytes(self._make_sample_docx_bytes(), "report.docx")
        self.assertIsNotNone(docx_info)
        self.assertEqual(docx_info["kind"], "document")
        self.assertEqual(docx_info["title"], "Quarterly Report")
        self.assertEqual(docx_info["author"], "Ada Lovelace")
        self.assertEqual(docx_info["pages"], 3)
        self.assertEqual(docx_info["words"], 420)
        self.assertIn("Hello Office Preview", docx_info["text"])
        self.assertIn("Col1\tCol2", docx_info["text"])
        self.assertIn("Second line", docx_info["text"])

        xlsx_info = npp.inspect_office_bytes(self._make_sample_xlsx_bytes(), "budget.xlsx")
        self.assertIsNotNone(xlsx_info)
        self.assertEqual(xlsx_info["kind"], "spreadsheet")
        self.assertTrue(xlsx_info["is_table"])
        self.assertEqual(xlsx_info["sheets"], 2)
        self.assertIn("[Budget (1/2)]", xlsx_info["text"])
        self.assertIn("─┼─", xlsx_info["text"])
        self.assertIn("Widget", xlsx_info["text"])
        self.assertIn("Inline", xlsx_info["text"])
        self.assertIn("TRUE", xlsx_info["text"])

        pptx_info = npp.inspect_office_bytes(self._make_sample_pptx_bytes(), "deck.pptx")
        self.assertIsNotNone(pptx_info)
        self.assertEqual(pptx_info["kind"], "presentation")
        self.assertEqual(pptx_info["slides"], 2)
        self.assertIn("Kickoff Deck", pptx_info["text"])
        self.assertIn("Next Steps", pptx_info["text"])

        odt_info = npp.inspect_office_bytes(self._make_sample_odf_bytes("odt"), "doc.odt")
        self.assertEqual(odt_info["title"], "ODF Title")
        self.assertEqual(odt_info["author"], "Grace Hopper")
        self.assertEqual(odt_info["pages"], 2)
        self.assertIn("Heading  One", odt_info["text"])
        self.assertIn("Body paragraph", odt_info["text"])

        ods_info = npp.inspect_office_bytes(self._make_sample_odf_bytes("ods"), "sales.ods")
        self.assertEqual(ods_info["sheets"], 1)
        self.assertTrue(ods_info["is_table"])
        self.assertIn("[Sales]", ods_info["text"])
        self.assertIn("1200", ods_info["text"])

        odp_info = npp.inspect_office_bytes(self._make_sample_odf_bytes("odp"), "talk.odp")
        self.assertEqual(odp_info["slides"], 2)
        self.assertIn("First ODP Slide", odp_info["text"])
        self.assertIn("Second ODP Slide", odp_info["text"])

        self.assertIsNone(npp.inspect_office_bytes(b"not a zip legacy binary", "legacy.doc"))

    def test_office_cache_keys_and_prune(self):
        k1 = npp.office_cache_key("/tmp/a.docx", 1700000000.0, 100)
        k2 = npp.office_cache_key("/tmp/a.docx", 1700000001.0, 100)
        self.assertTrue(k1.endswith(".pdf"))
        self.assertNotEqual(k1, k2)
        rk1 = npp.office_remote_cache_key(b"abc")
        rk2 = npp.office_remote_cache_key(b"xyz")
        self.assertNotEqual(rk1, rk2)

        with tempfile.TemporaryDirectory() as tmp:
            stale_tmp = os.path.join(tmp, ".tmp-stale")
            os.makedirs(stale_tmp)
            old_ts = time.time() - 600
            os.utime(stale_tmp, (old_ts, old_ts))

            for idx in range(4):
                fp = os.path.join(tmp, f"f{idx}.pdf")
                with open(fp, "wb") as f:
                    f.write(b"x" * 100)
                ts = time.time() - (40 - idx * 10)
                os.utime(fp, (ts, ts))

            npp.prune_office_cache(tmp, max_files=2, max_bytes=1024)
            remaining = sorted(os.listdir(tmp))
            self.assertEqual(remaining, ["f2.pdf", "f3.pdf"])

    def test_inspect_archive_bytes(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("dir/", b"")
            zf.writestr("dir/hello.txt", b"remote archive content")
        summary = npp.inspect_archive_bytes(buf.getvalue(), filename="sample.zip")
        self.assertIsNotNone(summary)
        self.assertEqual(summary["files"], 1)
        self.assertEqual(summary["dirs"], 1)
        self.assertEqual(summary["entries"][1][0], "dir/hello.txt")

        tbuf = io.BytesIO()
        with tarfile.open(fileobj=tbuf, mode="w:gz") as tf:
            data = b"tar remote data"
            ti = tarfile.TarInfo("doc.txt")
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))
        tsummary = npp.inspect_archive_bytes(tbuf.getvalue(), filename="sample.tar.gz")
        self.assertIsNotNone(tsummary)
        self.assertEqual(tsummary["files"], 1)
        self.assertEqual(tsummary["entries"][0][0], "doc.txt")

    def test_match_auto_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            pics = os.path.join(tmp, "Pictures")
            sub = os.path.join(pics, "2026")
            other = os.path.join(tmp, "Pictures2")
            os.makedirs(sub)
            os.makedirs(other)
            self.assertEqual(npp.match_auto_folder(pics, [pics]), os.path.realpath(pics))
            self.assertEqual(npp.match_auto_folder(sub, [pics]), os.path.realpath(pics))
            self.assertIsNone(npp.match_auto_folder(other, [pics]))

    def test_remote_mount_detection_includes_autofs(self):
        with tempfile.TemporaryDirectory() as tmp:
            mf = os.path.join(tmp, "mounts")
            with open(mf, "w", encoding="utf-8") as f:
                f.write("/dev/nvme0n1p2 / btrfs rw 0 0\n")
                f.write("systemd-1 /home/alice/GDrive autofs rw 0 0\n")
                f.write("gdrive: /home/alice/My\\040Drive fuse.rclone rw 0 0\n")
            mounts = npp._read_remote_mounts(mf)
            self.assertTrue(npp._path_on_mounts("/home/alice/GDrive/Shared", mounts))
            self.assertTrue(npp._path_on_mounts("/home/alice/My Drive/file.pdf", mounts))
            self.assertFalse(npp._path_on_mounts("/home/alice/Documents", mounts))

    def test_translations_parity(self):
        expected_langs = {"en", "it", "fr", "de", "es"}
        self.assertEqual(set(npp.TRANSLATIONS.keys()), expected_langs)
        en_keys = set(npp.TRANSLATIONS["en"].keys())
        placeholder_re = re.compile(r"\{[a-zA-Z0-9_]+\}")
        for lang, table in npp.TRANSLATIONS.items():
            self.assertEqual(set(table.keys()), en_keys, f"Mismatch chiavi in {lang}")
            for key, en_val in npp.TRANSLATIONS["en"].items():
                self.assertEqual(
                    set(placeholder_re.findall(table[key])),
                    set(placeholder_re.findall(en_val)),
                    f"Mismatch placeholder per {lang}.{key}",
                )

    def test_is_archive(self):
        for name in (
            "a.zip", "A.ZIP", "a.7z", "A.7Z", "a.rar", "A.RAR",
            "a.tar", "a.tar.gz", "a.tgz",
            "a.tar.bz2", "a.tbz2", "a.tar.xz", "a.txz", "a.tar.zst",
        ):
            self.assertTrue(npp.is_archive("", f"/tmp/{name}"), name)
        for mime in (
            "application/zip",
            "application/x-7z-compressed",
            "application/vnd.rar",
            "application/x-rar",
            "application/x-tar",
            "application/x-compressed-tar",
            "application/x-xz-compressed-tar",
            "application/x-zstd-compressed-tar",
        ):
            self.assertTrue(npp.is_archive(mime, "/tmp/noext"), mime)
        self.assertFalse(npp.is_archive("application/vnd.openxmlformats-officedocument.wordprocessingml.document", "/tmp/doc.docx"))
        self.assertFalse(npp.is_archive("application/gzip", "/tmp/single.log.gz"))
        self.assertFalse(npp.is_archive("application/json", "/tmp/data.json"))

    def test_inspect_archive_zip(self):
        with tempfile.TemporaryDirectory() as tmp:
            zp = os.path.join(tmp, "bundle.zip")
            with zipfile.ZipFile(zp, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("src/", b"")
                zf.writestr("src/app.py", b"print('ciao')\n" * 400)
                zf.writestr("docs/relazione_è.txt", "contenuto".encode("utf-8"))
                for i in range(10):
                    zf.writestr(f"items/file_{i:02d}.txt", f"payload {i}".encode("utf-8"))

            res = npp.inspect_archive(zp, max_entries=5, max_tar_bytes=1)
            self.assertIsNotNone(res)
            self.assertEqual(res["dirs"], 1)
            self.assertEqual(res["files"], 12)
            self.assertEqual(res["count"], 13)
            self.assertGreater(res["uncompressed_size"], res["compressed_size"])
            self.assertEqual(len(res["entries"]), 5)
            self.assertTrue(res["truncated"])
            self.assertEqual(res["entries"][0], ("src", 0, True))
            self.assertEqual(res["entries"][1][0], "src/app.py")
            self.assertFalse(res["entries"][1][2])
            self.assertEqual(res["entries"][2][0], "docs/relazione_è.txt")

            full = npp.inspect_archive(zp, max_entries=25)
            self.assertFalse(full["truncated"])
            self.assertEqual(len(full["entries"]), 13)

            empty_zp = os.path.join(tmp, "empty.zip")
            with zipfile.ZipFile(empty_zp, "w"):
                pass
            empty_res = npp.inspect_archive(empty_zp)
            self.assertEqual(empty_res["count"], 0)
            self.assertEqual(empty_res["entries"], [])
            self.assertFalse(empty_res["truncated"])

    def test_inspect_archive_tar_variants(self):
        modes = [
            ("test.tar", "w"),
            ("test.tar.gz", "w:gz"),
            ("test.tar.bz2", "w:bz2"),
            ("test.tar.xz", "w:xz"),
        ]
        if "zst" in tarfile.TarFile.OPEN_METH:
            modes.append(("test.tar.zst", "w:zst"))

        with tempfile.TemporaryDirectory() as tmp:
            for fname, mode in modes:
                tp = os.path.join(tmp, fname)
                with tarfile.open(tp, mode) as tf:
                    dinfo = tarfile.TarInfo("./project/")
                    dinfo.type = tarfile.DIRTYPE
                    tf.addfile(dinfo)

                    f1 = tarfile.TarInfo("./project/.gitignore")
                    data1 = b"*.pyc\n" * 40
                    f1.size = len(data1)
                    tf.addfile(f1, io.BytesIO(data1))

                    f2 = tarfile.TarInfo("project/readme.md")
                    data2 = b"# Title\nhello\n"
                    f2.size = len(data2)
                    tf.addfile(f2, io.BytesIO(data2))

                res = npp.inspect_archive(tp, max_entries=2)
                self.assertIsNotNone(res, fname)
                self.assertEqual(res["dirs"], 1, fname)
                self.assertEqual(res["files"], 2, fname)
                self.assertEqual(res["count"], 3, fname)
                self.assertEqual(res["uncompressed_size"], len(data1) + len(data2), fname)
                self.assertEqual(len(res["entries"]), 2, fname)
                self.assertTrue(res["truncated"], fname)
                self.assertEqual(res["entries"][0], ("project", 0, True), fname)
                self.assertEqual(res["entries"][1], ("project/.gitignore", len(data1), False), fname)

                if mode != "w":
                    # Oltre la soglia di dimensione: streaming veloce parziale delle prime voci
                    streamed = npp.inspect_archive(tp, max_entries=2, max_tar_bytes=1)
                    self.assertIsNotNone(streamed, fname)
                    self.assertTrue(streamed["partial"], fname)
                    self.assertTrue(streamed["truncated"], fname)
                    self.assertEqual(len(streamed["entries"]), 2, fname)
                    self.assertEqual(streamed["entries"][0], ("project", 0, True), fname)

    def test_inspect_archive_7z_and_corrupt_rar(self):
        import shutil
        import subprocess

        with tempfile.TemporaryDirectory() as tmp:
            bad_7z = os.path.join(tmp, "corrupt.7z")
            with open(bad_7z, "wb") as f:
                f.write(b"7z\xbc\xaf\x27\x1cnot really a 7z archive")
            self.assertIsNone(npp.inspect_archive(bad_7z))

            bad_rar = os.path.join(tmp, "corrupt.rar")
            with open(bad_rar, "wb") as f:
                f.write(b"not a rar archive at all")
            self.assertIsNone(npp.inspect_archive(bad_rar))

            seven_z = shutil.which("7z") or shutil.which("7za")
            if seven_z and npp._get_libarchive() is not None:
                src_dir = os.path.join(tmp, "src")
                os.makedirs(os.path.join(src_dir, "pkg"))
                with open(os.path.join(src_dir, "pkg", "hello.txt"), "w", encoding="utf-8") as f:
                    f.write("hello 7z world\n" * 50)
                with open(os.path.join(src_dir, "pkg", "notes.md"), "w", encoding="utf-8") as f:
                    f.write("# Notes\n")
                arc = os.path.join(tmp, "bundle.7z")
                subprocess.run(
                    [seven_z, "a", "-bd", arc, "pkg"],
                    cwd=src_dir,
                    check=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                res = npp.inspect_archive(arc, max_entries=2)
                self.assertIsNotNone(res)
                self.assertFalse(res["partial"])
                self.assertEqual(res["dirs"], 1)
                self.assertEqual(res["files"], 2)
                self.assertEqual(res["count"], 3)
                self.assertEqual(len(res["entries"]), 2)
                self.assertTrue(res["truncated"])

                with open(arc, "rb") as f:
                    raw = f.read()
                mem_res = npp.inspect_archive_bytes(raw, filename="bundle.7z")
                self.assertIsNotNone(mem_res)
                self.assertEqual(mem_res["count"], 3)
                self.assertEqual(mem_res["files"], 2)
                self.assertEqual(mem_res["dirs"], 1)

    def test_inspect_archive_corrupt_and_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad_zip = os.path.join(tmp, "corrupt.zip")
            with open(bad_zip, "wb") as f:
                f.write(b"not a zip archive at all")
            self.assertIsNone(npp.inspect_archive(bad_zip))

            bad_tgz = os.path.join(tmp, "corrupt.tar.gz")
            with open(bad_tgz, "wb") as f:
                f.write(b"\x1f\x8b\x08\x00broken gzip payload")
            self.assertIsNone(npp.inspect_archive(bad_tgz))

            self.assertIsNone(npp.inspect_archive(os.path.join(tmp, "missing.zip")))

    def test_format_json_preview(self):
        raw = '{"name":"città","items":[1,2,3],"ok":true}'
        pretty = npp.format_json_preview(raw)
        self.assertIn('\n  "name": "città",\n', pretty)
        self.assertIn('  "ok": true', pretty)

        invalid = '{"unterminated": [1, 2'
        self.assertEqual(npp.format_json_preview(invalid), invalid)

        big = '{"items":[' + ",".join(f'{{"id":{i}}}' for i in range(100)) + "]}"
        capped = npp.format_json_preview(big, max_chars=120)
        self.assertLessEqual(len(capped), 120)
        self.assertIn('\n', capped)

    def test_format_csv_preview(self):
        csv_text = '\ufeffname,age,note\n"Smith, John",30,"line1\nline2"\nAlice,25,Roma\n'
        table = npp.format_csv_preview(csv_text)
        lines = table.splitlines()
        self.assertEqual(len(lines), 4)
        self.assertIn("│", lines[0])
        self.assertIn("─┼─", lines[1])
        self.assertIn("Smith, John", lines[2])
        self.assertIn("line1 line2", lines[2])
        self.assertFalse(lines[0].startswith("\ufeff"))

        semi_csv = "nome;città;punti\nMario;Torino;42\n"
        semi_table = npp.format_csv_preview(semi_csv)
        self.assertIn("Torino", semi_table)
        self.assertIn("─┼─", semi_table)

        tsv_text = "id\tlang\tscore\n1\tPython\t100\n2\tRust\t98\n"
        tsv_table = npp.format_csv_preview(tsv_text, delimiter="\t")
        self.assertIn("Python", tsv_table)
        self.assertEqual(len(tsv_table.splitlines()), 4)

        wide_rows = [",".join(f"c{i}" for i in range(15))]
        wide_rows.extend(",".join(f"v{r}_{i}" for i in range(15)) for r in range(40))
        capped = npp.format_csv_preview("\n".join(wide_rows), max_rows=5, max_cols=4)
        capped_lines = capped.splitlines()
        # 1 header + 1 separator + 4 data rows = 6 lines
        self.assertEqual(len(capped_lines), 6)
        self.assertIn("(+11)", capped_lines[0])
        self.assertIn("…", capped_lines[2])

        single_col = "only\nval1\nval2\n"
        single_table = npp.format_csv_preview(single_col)
        self.assertEqual(len(single_table.splitlines()), 4)
        self.assertEqual(npp.format_csv_preview(""), "")

    def test_markdown_detection_frontmatter_and_inline(self):
        for name in ("README.md", "notes.markdown", "doc.mdown", "guide.mkd"):
            self.assertTrue(npp.is_markdown_file("", f"/tmp/{name}"), name)
        self.assertTrue(npp.is_markdown_file("text/markdown", "/tmp/noext"))
        self.assertFalse(npp.is_markdown_file("text/plain", "/tmp/readme.txt"))

        body, meta = npp.strip_markdown_frontmatter(
            "---\ntitle: \"Design Doc\"\nauthor: Ada\n---\n\n# Intro\n"
        )
        self.assertEqual(meta, {"title": "Design Doc", "author": "Ada"})
        self.assertEqual(body, "# Intro")

        # Un separatore `---` senza chiusura non viene scambiato per frontmatter
        plain, meta2 = npp.strip_markdown_frontmatter("---\nSolo testo\n")
        self.assertEqual(meta2, {})
        self.assertIn("Solo testo", plain)

        spans = npp.parse_markdown_inline(
            "Use `my_var` with **bold**, *ital*, ~~old~~, snake_case_id, and [**link**](https://example.com)"
        )
        by_text = {s["text"]: s for s in spans}
        self.assertTrue(by_text["my_var"]["code"])
        self.assertTrue(by_text["bold"]["bold"])
        self.assertTrue(by_text["ital"]["italic"])
        self.assertTrue(by_text["old"]["strike"])
        self.assertEqual(by_text["link"]["href"], "https://example.com")
        self.assertTrue(by_text["link"]["bold"])
        # snake_case_id non deve diventare corsivo
        joined_plain = "".join(s["text"] for s in spans if not s["italic"])
        self.assertIn("snake_case_id", joined_plain)

    def test_markdown_blocks_parsing(self):
        md = (
            "<!-- commento ignorato -->\n"
            "# Titolo Principale\n\n"
            "> [!TIP]\n"
            "> Consiglio utile\n\n"
            "- [x] Completato\n"
            "- [ ] Da fare\n"
            "  - Sotto-voce\n"
            "1. Primo passo\n\n"
            "| Nome | Valore |\n"
            "| --- | ---: |\n"
            "| Alpha | 42 |\n\n"
            "```python\n"
            "print('ciao')\n"
            "```\n\n"
            "---\n\n"
            "![Diagram](img/arch.png)\n"
        )
        blocks = npp.parse_markdown_blocks(md)
        types = [b["type"] for b in blocks]
        self.assertEqual(
            types,
            [
                "heading",
                "blockquote",
                "list_item",
                "list_item",
                "list_item",
                "list_item",
                "table",
                "code",
                "hr",
                "image",
            ],
        )
        self.assertEqual(blocks[0]["level"], 1)
        self.assertEqual(blocks[1]["alert"], "TIP")
        self.assertEqual(blocks[2]["marker"], "☑")
        self.assertTrue(blocks[2]["checked"])
        self.assertEqual(blocks[3]["marker"], "☐")
        self.assertFalse(blocks[3]["checked"])
        self.assertEqual(blocks[4]["indent"], 1)
        self.assertTrue(blocks[5]["ordered"])
        self.assertEqual(blocks[6]["rows"], [["Nome", "Valore"], ["Alpha", "42"]])
        self.assertEqual(blocks[7]["lang"], "python")
        self.assertEqual(blocks[7]["text"], "print('ciao')")
        self.assertEqual(blocks[9], {"type": "image", "alt": "Diagram", "src": "img/arch.png"})


class FakeManager:
    def __init__(self):
        self.config = {
            "width": 320,
            "visible": False,
            "auto_folders": [],
            "remote_previews": npp.DEFAULT_REMOTE_PREVIEWS,
            "remote_preview_max_mb": npp.DEFAULT_REMOTE_MAX_MB,
            "office_pdf_previews": npp.DEFAULT_OFFICE_PDF_PREVIEWS,
        }
        self.windows = {}
        self.executor = ThreadPoolExecutor(max_workers=1)
        self.thumbnail_factory = None

    def set_visible_config(self, visible):
        self.config["visible"] = bool(visible)

    def set_remote_previews_config(self, enabled=None, max_mb=None):
        if enabled is not None:
            self.config["remote_previews"] = bool(enabled)
        if max_mb is not None:
            self.config["remote_preview_max_mb"] = int(max_mb)
        for wp in list(self.windows.values()):
            wp.update_options_ui()
            wp.refresh_if_remote()

    def set_office_pdf_previews_config(self, enabled):
        self.config["office_pdf_previews"] = bool(enabled)
        for wp in list(self.windows.values()):
            wp.update_options_ui()
            wp.refresh_if_office()

    def add_auto_folder(self, path):
        nf = npp.norm_folder(path)
        if nf and nf not in self.config["auto_folders"]:
            self.config["auto_folders"].append(nf)
        self.config["visible"] = False

    def remove_auto_folder(self, path):
        nf = npp.norm_folder(path)
        self.config["auto_folders"] = [f for f in self.config["auto_folders"] if f != nf]

    def schedule_width_save(self, w):
        self.config["width"] = w

    def forget_window(self, win):
        self.windows.pop(hash(win), None)


class GtkIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Gtk.init()
        Adw.init()

    def test_mount_and_coexistence_with_terminal_and_statusbar(self):
        """Verifica che il pannello anteprima si agganci dentro l'area file accanto a
        AdwTabView, anche quando nautilus-terminal ha già avvolto AdwTabView in un Paned."""
        win = Adw.ApplicationWindow()
        split = Adw.OverlaySplitView()
        split.set_sidebar(Gtk.Box())
        content_tv = Adw.ToolbarView()
        term_paned = Gtk.Paned.new(Gtk.Orientation.VERTICAL)
        tab_view = Adw.TabView()
        term_paned.set_start_child(tab_view)
        term_paned.set_end_child(Gtk.Box())
        content_tv.set_content(term_paned)
        content_tv.add_bottom_bar(Gtk.Box())  # simula nautilus-statusbar
        split.set_content(content_tv)
        win.set_content(split)

        anchor = npp.find_preview_anchors(win)
        self.assertIs(anchor, tab_view)

        mgr = FakeManager()
        wp = npp.WindowPreviewPanel(mgr, win, anchor)
        self.assertFalse(wp.is_visible())
        self.assertIsInstance(term_paned.get_start_child(), Gtk.Paned)
        self.assertIs(term_paned.get_start_child().get_start_child(), tab_view)
        self.assertIs(term_paned.get_start_child().get_end_child(), wp.panel)

        wp.show()
        self.assertTrue(wp.is_visible())
        wp.hide()
        self.assertFalse(wp.is_visible())

        wp.cleanup()
        mgr.executor.shutdown(wait=False)
        win.destroy()

    def test_remote_file_skips_content_download(self):
        """Quando `remote_previews` è False (o il file supera il limite), show_single_file
        non deve scaricare il contenuto del file remoto."""
        win = Adw.ApplicationWindow()
        tv = Adw.ToolbarView()
        tab_view = Adw.TabView()
        tv.set_content(tab_view)
        win.set_content(tv)

        mgr = FakeManager()
        mgr.config["remote_previews"] = False
        wp = npp.WindowPreviewPanel(mgr, win, tab_view)
        with tempfile.TemporaryDirectory() as tmp:
            sample = os.path.join(tmp, "note.txt")
            with open(sample, "w", encoding="utf-8") as f:
                f.write("hello remote")
            # Simula che `tmp` sia un mount FUSE/rclone
            wp._remote_mounts = [tmp]
            wp._mounts_checked = 1e18

            dispatched = []
            wp._load_remote_text = lambda *a: dispatched.append(("remote_text", a)) or False
            wp._load_remote_image = lambda *a: dispatched.append(("remote_image", a)) or False
            wp._load_remote_archive = lambda *a: dispatched.append(("remote_archive", a)) or False
            wp._load_papers_pdf = lambda *a: dispatched.append(("papers", a)) or False
            def fake_thumb(*a):
                wp.work_idle_source = 0
                dispatched.append(("thumb", a))
                return False

            wp._load_thumbnail_idle = fake_thumb

            wp.show_single_file(npp.Gio.File.new_for_path(sample))
            self._pump_main_context()

            self.assertEqual(len(dispatched), 1)
            self.assertEqual(dispatched[0][0], "thumb")
            self.assertIs(dispatched[0][1][-1], False)  # generate=False

        wp.cleanup()
        mgr.executor.shutdown(wait=False)
        win.destroy()

    def test_remote_async_previews_for_text_image_archive_and_options_ui(self):
        """Verifica il caricamento asincrono GIO su mount remoto per testo, immagini e archivi
        e il rispetto del limite in MB configurabile dal popover opzioni."""
        win, mgr, wp = self._make_panel()
        mgr.windows[hash(win)] = wp

        # Controllo popover opzioni (switch + preset MB)
        self.assertTrue(wp.remote_previews_switch.get_active())
        self.assertTrue(wp.remote_size_row.get_sensitive())
        wp.remote_size_buttons[25].set_active(True)
        self.assertEqual(mgr.config["remote_preview_max_mb"], 25)
        wp.remote_previews_switch.set_active(False)
        self.assertFalse(mgr.config["remote_previews"])
        self.assertFalse(wp.remote_size_row.get_sensitive())
        wp.remote_previews_switch.set_active(True)
        wp.remote_size_buttons[2].set_active(True)
        self.assertEqual(mgr.config["remote_preview_max_mb"], 2)

        with tempfile.TemporaryDirectory() as tmp:
            wp._remote_mounts = [tmp]
            wp._mounts_checked = 1e18

            # 1) Testo remoto (entro il limite)
            txt_path = os.path.join(tmp, "remote.py")
            with open(txt_path, "w", encoding="utf-8") as f:
                f.write("print('async remote ok')\n")
            wp.show_single_file(npp.Gio.File.new_for_path(txt_path))
            self._wait_until(lambda: wp.preview_stack.get_visible_child_name() == "text")
            self.assertEqual(wp.preview_stack.get_visible_child_name(), "text")
            self.assertIn("async remote ok", self._get_buffer_text(wp.source_buffer))

            # 2) Archivio .zip remoto (entro il limite)
            zip_path = os.path.join(tmp, "remote.zip")
            with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("hello.txt", b"hello zip")
            wp.show_single_file(npp.Gio.File.new_for_path(zip_path))
            self._wait_until(lambda: wp.preview_stack.get_visible_child_name() == "archive")
            self.assertEqual(wp.preview_stack.get_visible_child_name(), "archive")

            # 3) Immagine PNG remota (entro il limite)
            png_path = os.path.join(tmp, "tiny.png")
            surf = npp.cairo.ImageSurface(npp.cairo.FORMAT_ARGB32, 8, 6)
            surf.write_to_png(png_path)
            wp.show_single_file(npp.Gio.File.new_for_path(png_path))
            self._wait_until(lambda: wp.preview_stack.get_visible_child_name() == "image")
            self.assertEqual(wp.preview_stack.get_visible_child_name(), "image")

            # 4) File oltre il limite di 2 MB -> solo thumbnail
            big_path = os.path.join(tmp, "huge.txt")
            with open(big_path, "wb") as f:
                f.write(b"a")
                f.truncate(2 * 1024 * 1024 + 1)
            thumbs = []

            def fake_thumb(*a):
                wp.work_idle_source = 0
                thumbs.append(a)
                return False

            wp._load_thumbnail_idle = fake_thumb
            wp.show_single_file(npp.Gio.File.new_for_path(big_path))
            self._wait_until(lambda: len(thumbs) == 1)
            self.assertEqual(len(thumbs), 1)
            self.assertIs(thumbs[0][-1], False)

        wp.cleanup()
        mgr.executor.shutdown(wait=False)
        win.destroy()

    def test_remote_pdfs_use_papers_only_within_size_limit(self):
        win, mgr, wp = self._make_panel()
        with tempfile.TemporaryDirectory() as tmp:
            paths = []
            for name, size in (
                ("small.pdf", 1024),
                ("limit.pdf", npp.REMOTE_PDF_PREVIEW_MAX_BYTES),
                ("large.pdf", npp.REMOTE_PDF_PREVIEW_MAX_BYTES + 1),
            ):
                path = os.path.join(tmp, name)
                with open(path, "wb") as pdf:
                    pdf.write(b"%PDF-1.4\n")
                    pdf.truncate(size)
                paths.append(path)

            wp._remote_mounts = [tmp]
            wp._mounts_checked = 1e18
            dispatched = []

            def fake_papers(*args):
                wp.work_idle_source = 0
                dispatched.append(("papers", args))
                return False

            def fake_thumb(*args):
                wp.work_idle_source = 0
                dispatched.append(("thumb", args))
                return False

            wp._load_papers_pdf = fake_papers
            wp._load_thumbnail_idle = fake_thumb
            with (
                patch.object(npp, "PapersDocument", SimpleNamespace()),
                patch.object(npp, "PapersView", SimpleNamespace()),
            ):
                for path in paths:
                    wp.show_single_file(npp.Gio.File.new_for_path(path))
                    self._pump_main_context()

            self.assertEqual([kind for kind, _args in dispatched], [
                "papers", "papers", "thumb"
            ])
            self.assertTrue(dispatched[0][1][-1])
            self.assertTrue(dispatched[1][1][-1])
            self.assertFalse(dispatched[2][1][-1])

        wp.cleanup()
        mgr.executor.shutdown(wait=False)
        win.destroy()

    def _pump_main_context(self, max_iters=30):
        ctx = npp.GLib.MainContext.default()
        for _ in range(max_iters):
            if not ctx.pending():
                break
            ctx.iteration(False)

    def _wait_until(self, predicate, timeout=2.0):
        ctx = npp.GLib.MainContext.default()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            while ctx.pending():
                ctx.iteration(False)
            if predicate():
                return True
            time.sleep(0.01)
        return predicate()

    def _make_panel(self):
        win = Adw.ApplicationWindow()
        tv = Adw.ToolbarView()
        tab_view = Adw.TabView()
        tv.set_content(tab_view)
        win.set_content(tv)
        mgr = FakeManager()
        wp = npp.WindowPreviewPanel(mgr, win, tab_view)
        return win, mgr, wp

    def _get_buffer_text(self, buf):
        return buf.get_text(buf.get_start_iter(), buf.get_end_iter(), True)

    def test_papers_pdf_uses_embedded_viewer(self):
        win, mgr, wp = self._make_panel()

        class FakeDocument:
            def get_n_pages(self):
                return 2

            def get_title(self):
                return "Papers test"

            def get_info(self):
                return SimpleNamespace(author=lambda: (True, "Preview test"))

        class FakeModel:
            def __init__(self):
                self.page = 0
                self.sizing_mode = "fit-width"
                self.scale = 0.8 * npp.PDF_DPI_SCALE
                self.disconnected = []

            def set_document(self, document):
                self._assert_view_ready()
                self.document = document

            def _assert_view_ready(self):
                if (
                    not hasattr(self, "view")
                    or self.view.model is not self
                    or not hasattr(self.view, "annotations_context")
                    or not hasattr(self.view, "search_context")
                ):
                    raise AssertionError(
                        "Papers view must be initialized before its document"
                    )

            def set_continuous(self, _continuous):
                pass

            def set_sizing_mode(self, mode):
                self.sizing_mode = mode

            def get_sizing_mode(self):
                return self.sizing_mode

            def set_scale(self, scale):
                self.scale = scale

            def get_scale(self):
                return self.scale

            def set_page(self, page):
                self.page = page

            def get_page(self):
                return self.page

            def connect(self, *_args):
                return 1

            def disconnect(self, hid):
                self.disconnected.append(hid)

        class FakeView(Gtk.Box):
            def set_model(self, model):
                self.model = model
                model.view = self

            def set_annotations_context(self, context):
                self.annotations_context = context

            def set_search_context(self, context):
                self.search_context = context

            def next_page(self):
                self.model.page = min(1, self.model.page + 1)
                return True

            def previous_page(self):
                self.model.page = max(0, self.model.page - 1)
                return True

        document = FakeDocument()
        model = FakeModel()
        view = FakeView()

        class FakeJob:
            def set_uri(self, _uri):
                pass

            def connect(self, _signal, callback, *args):
                self.callback = callback
                self.args = args

            def scheduler_push_job(self, _priority):
                def complete():
                    self.callback(self, *self.args)
                    return False

                npp.GLib.idle_add(complete)

            def is_succeeded(self):
                return True

            def get_loaded_document(self):
                return document

            def cancel(self):
                pass

        job = FakeJob()
        fake_papers_view = SimpleNamespace(
            JobLoad=SimpleNamespace(new=lambda: job),
            JobPriority=SimpleNamespace(PRIORITY_NONE=0),
            DocumentModel=lambda annotation_model: model,
            AnnotationModel=SimpleNamespace(new=lambda: object()),
            UndoContext=SimpleNamespace(new=lambda _model: object()),
            AnnotationsContext=SimpleNamespace(
                new=lambda _model, _undo_context: object()
            ),
            SearchContext=SimpleNamespace(new=lambda _model: object()),
            SizingMode=SimpleNamespace(FIT_WIDTH="fit-width", FREE="free"),
            View=SimpleNamespace(new=lambda: view),
        )
        fake_papers_document = SimpleNamespace(init=lambda: True)

        with (
            patch.object(npp, "PapersDocument", fake_papers_document),
            patch.object(npp, "PapersView", fake_papers_view),
            patch.object(npp, "_PAPERS_INIT_RESULT", None),
        ):
            wp._load_papers_pdf(0, "file:///test.pdf", [], 0)
            self._pump_main_context()

            child = wp.pdf_scroll.get_child()
            if isinstance(child, Gtk.Viewport):
                child = child.get_child()
            self.assertIs(child, view)
            self.assertIs(wp.current_pdf_doc, document)
            self.assertEqual(wp.current_pdf_page_count, 2)
            self.assertEqual(wp.preview_stack.get_visible_child_name(), "pdf")
            self.assertEqual(wp.pdf_view_page_label.get_text(), npp._("page_of", cur=1, total=2))
            # Author estratto correttamente dal metodo Papers 4.0 (tuple (ok, str))
            meta_texts = []
            for r in range(6):
                lbl = wp.meta_grid.get_child_at(1, r)
                if lbl is not None:
                    meta_texts.append(lbl.get_text())
            self.assertIn("Preview test", meta_texts)

            # Zoom da FIT_WIDTH deve passare a FREE e scalare esplicitamente (normalizzato a 96 DPI)
            wp.set_pdf_zoom(factor=1.25)
            self.assertEqual(model.sizing_mode, "free")
            self.assertAlmostEqual(model.scale, 1.0 * npp.PDF_DPI_SCALE)
            self.assertEqual(wp.pdf_zoom_label.get_text(), "100%")

            # Preset percentuale e ritorno a Fit to width
            wp.set_pdf_zoom(scale=1.5)
            self.assertAlmostEqual(model.scale, 1.5 * npp.PDF_DPI_SCALE)
            self.assertEqual(wp.pdf_zoom_label.get_text(), "150%")
            wp.set_pdf_zoom(fit=True)
            self.assertEqual(model.sizing_mode, "fit-width")
            self.assertEqual(wp.pdf_zoom_label.get_text(), npp._("pdf_fit_short"))
            self.assertNotEqual(wp.pdf_zoom_label.get_text(), "pdf_fit_short")

            # Cambio pagina con next_page / previous_page
            wp.step_pdf_page(1)
            self.assertEqual(model.page, 1)
            self.assertEqual(wp.pdf_view_page_label.get_text(), npp._("page_of", cur=2, total=2))
            wp.step_pdf_page(-1)
            self.assertEqual(model.page, 0)

        wp.cleanup()
        self.assertEqual(len(model.disconnected), 3)
        mgr.executor.shutdown(wait=False)
        win.destroy()

    def test_extract_papers_info_field(self):
        self.assertEqual(npp.extract_papers_info_field(None, "author"), "")
        self.assertEqual(
            npp.extract_papers_info_field(SimpleNamespace(author=lambda: (True, "Jane Doe")), "author"),
            "Jane Doe",
        )
        self.assertEqual(
            npp.extract_papers_info_field(SimpleNamespace(author=lambda: (False, None)), "author"),
            "",
        )
        self.assertEqual(
            npp.extract_papers_info_field(SimpleNamespace(author="Plain Author"), "author"),
            "Plain Author",
        )

    def test_archive_preview_rendering(self):
        win, mgr, wp = self._make_panel()
        with tempfile.TemporaryDirectory() as tmp:
            zp = os.path.join(tmp, "release.zip")
            with zipfile.ZipFile(zp, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("pkg/", b"")
                for i in range(30):
                    zf.writestr(f"pkg/file_{i:02d}.txt", b"hello archive\n" * 20)

            wp.show_single_file(npp.Gio.File.new_for_path(zp))
            self._pump_main_context()

            self.assertEqual(wp.preview_stack.get_visible_child_name(), "archive")
            self.assertIn("30", wp.archive_header_label.get_text())

            rows = []
            child = wp.archive_list_box.get_first_child()
            while child is not None:
                rows.append(child)
                child = child.get_next_sibling()
            # 25 entries + 1 "... (+6 more)" label
            self.assertEqual(len(rows), npp.ARCHIVE_PREVIEW_MAX_ENTRIES + 1)
            self.assertIn("+6", rows[-1].get_text())

            meta_keys = []
            r = 0
            while True:
                k = wp.meta_grid.get_child_at(0, r)
                if k is None:
                    break
                meta_keys.append(k.get_text())
                r += 1
            self.assertIn(npp._("meta_uncompressed"), meta_keys)
            self.assertIn(npp._("meta_compression"), meta_keys)

            # Verifica rendering parziale (es. tarball compresso > 100 MB in streaming)
            wp._apply_archive_preview(
                wp.req_id,
                {
                    "count": 2,
                    "dirs": 1,
                    "files": 1,
                    "uncompressed_size": 100,
                    "compressed_size": 130_000_000,
                    "entries": [("kafka", 0, True), ("kafka/LICENSE", 100, False)],
                    "truncated": True,
                    "partial": True,
                },
                [(npp._("meta_size"), "130 MB")],
            )
            self.assertEqual(
                wp.archive_header_label.get_text(),
                npp._("archive_summary_partial", n=2),
            )
            partial_rows = []
            child = wp.archive_list_box.get_first_child()
            while child is not None:
                partial_rows.append(child)
                child = child.get_next_sibling()
            self.assertEqual(len(partial_rows), 3)
            self.assertEqual(partial_rows[-1].get_text(), "…")

        wp.cleanup()
        mgr.executor.shutdown(wait=False)
        win.destroy()

    def test_remote_archive_skips_inspection(self):
        win, mgr, wp = self._make_panel()
        mgr.config["remote_previews"] = False
        with tempfile.TemporaryDirectory() as tmp:
            zp = os.path.join(tmp, "remote.zip")
            with zipfile.ZipFile(zp, "w") as zf:
                zf.writestr("a.txt", b"remote data")
            wp._remote_mounts = [tmp]
            wp._mounts_checked = 1e18

            dispatched = []
            wp._load_archive_idle = lambda *a: dispatched.append(("archive", a)) or False
            wp._load_remote_archive = lambda *a: dispatched.append(("remote_archive", a)) or False

            def fake_thumb(*a):
                wp.work_idle_source = 0
                dispatched.append(("thumb", a))
                return False

            wp._load_thumbnail_idle = fake_thumb

            wp.show_single_file(npp.Gio.File.new_for_path(zp))
            self._pump_main_context()

            self.assertEqual(len(dispatched), 1)
            self.assertEqual(dispatched[0][0], "thumb")
            self.assertIs(dispatched[0][1][-1], False)

        wp.cleanup()
        mgr.executor.shutdown(wait=False)
        win.destroy()

    def test_json_and_csv_preview_rendering(self):
        win, mgr, wp = self._make_panel()
        with tempfile.TemporaryDirectory() as tmp:
            jp = os.path.join(tmp, "minified.json")
            with open(jp, "w", encoding="utf-8") as f:
                f.write('{"alpha":1,"beta":["x","y"]}')

            wp.show_single_file(npp.Gio.File.new_for_path(jp))
            self._pump_main_context()
            self.assertEqual(wp.preview_stack.get_visible_child_name(), "text")
            buf_txt = self._get_buffer_text(wp.source_buffer)
            self.assertIn('\n  "alpha": 1,\n', buf_txt)

            bad_jp = os.path.join(tmp, "broken.json")
            with open(bad_jp, "w", encoding="utf-8") as f:
                f.write("{not valid json")
            wp.show_single_file(npp.Gio.File.new_for_path(bad_jp))
            self._pump_main_context()
            self.assertEqual(wp.preview_stack.get_visible_child_name(), "text")
            self.assertEqual(self._get_buffer_text(wp.source_buffer), "{not valid json")

            cp = os.path.join(tmp, "report.csv")
            with open(cp, "w", encoding="utf-8") as f:
                f.write("item,qty,price\nApple,10,1.50\nBanana,5,0.90\n")
            wp.show_single_file(npp.Gio.File.new_for_path(cp))
            self._pump_main_context()
            self.assertEqual(wp.preview_stack.get_visible_child_name(), "text")
            csv_txt = self._get_buffer_text(wp.source_buffer)
            self.assertIn("─┼─", csv_txt)
            self.assertIn("Apple", csv_txt)

            tp = os.path.join(tmp, "metrics.tsv")
            with open(tp, "w", encoding="utf-8") as f:
                f.write("host\tcpu\nnode1\t42%\n")
            wp.show_single_file(npp.Gio.File.new_for_path(tp))
            self._pump_main_context()
            self.assertEqual(wp.preview_stack.get_visible_child_name(), "text")
            tsv_txt = self._get_buffer_text(wp.source_buffer)
            self.assertIn("─┼─", tsv_txt)
            self.assertIn("node1", tsv_txt)

        wp.cleanup()
        mgr.executor.shutdown(wait=False)
        win.destroy()

    def test_office_options_toggle_and_pure_python_fallback(self):
        """Verifica il toggle `office_pdf_previews` nel menu opzioni e il fallback
        istantaneo in pure Python per .docx e .xlsx (sia locali sia remoti)."""
        win, mgr, wp = self._make_panel()
        mgr.windows[hash(win)] = wp

        self.assertTrue(wp.office_previews_switch.get_active())
        wp.office_previews_switch.set_active(False)
        self.assertFalse(mgr.config["office_pdf_previews"])

        helper = PureLogicTests()
        with tempfile.TemporaryDirectory() as tmp:
            docx_path = os.path.join(tmp, "report.docx")
            with open(docx_path, "wb") as f:
                f.write(helper._make_sample_docx_bytes())

            xlsx_path = os.path.join(tmp, "budget.xlsx")
            with open(xlsx_path, "wb") as f:
                f.write(helper._make_sample_xlsx_bytes())

            # Locale .docx con PDF disabilitato -> fallback testuale + metadati
            wp.show_single_file(npp.Gio.File.new_for_path(docx_path))
            self._pump_main_context()
            self.assertEqual(wp.preview_stack.get_visible_child_name(), "text")
            self.assertIn("Hello Office Preview", self._get_buffer_text(wp.source_buffer))
            self.assertFalse(wp.office_status_box.get_visible())

            meta_vals = []
            r = 0
            while True:
                v = wp.meta_grid.get_child_at(1, r)
                if v is None:
                    break
                meta_vals.append(v.get_text())
                r += 1
            self.assertIn("Ada Lovelace", meta_vals)
            self.assertIn("Quarterly Report", meta_vals)

            # Locale .xlsx con PDF disabilitato -> tabella allineata
            wp.show_single_file(npp.Gio.File.new_for_path(xlsx_path))
            self._pump_main_context()
            self.assertEqual(wp.preview_stack.get_visible_child_name(), "text")
            buf = self._get_buffer_text(wp.source_buffer)
            self.assertIn("[Budget (1/2)]", buf)
            self.assertIn("─┼─", buf)

            # Remoto .docx entro il limite -> download async + fallback pure Python
            wp._remote_mounts = [tmp]
            wp._mounts_checked = 1e18
            wp.current_gfile = None
            wp.show_single_file(npp.Gio.File.new_for_path(docx_path))
            self._wait_until(
                lambda: wp.preview_stack.get_visible_child_name() == "text"
                and "Hello Office Preview" in self._get_buffer_text(wp.source_buffer)
            )
            self.assertIn("Hello Office Preview", self._get_buffer_text(wp.source_buffer))

        wp.cleanup()
        mgr.executor.shutdown(wait=False)
        win.destroy()

    def test_office_cache_hit_and_libreoffice_conversion(self):
        """Verifica il cache hit immediato e (se soffice è disponibile) la conversione
        ibrida reale in PDF + riapertura dalla cache senza rilanciare LibreOffice."""
        win, mgr, wp = self._make_panel()
        helper = PureLogicTests()

        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = os.path.join(tmp, "cache")
            os.makedirs(cache_dir)
            docx_path = os.path.join(tmp, "sample.docx")
            with open(docx_path, "wb") as f:
                f.write(helper._make_sample_docx_bytes())
            st = os.lstat(docx_path)

            # 1) Cache hit: non deve schedulare alcuna conversione LibreOffice
            cached_pdf = os.path.join(
                cache_dir, npp.office_cache_key(docx_path, st.st_mtime, st.st_size)
            )
            with open(cached_pdf, "wb") as f:
                f.write(b"%PDF-1.4\n")

            opened = []
            scheduled = []
            with (
                patch.object(npp, "OFFICE_CACHE_DIR", cache_dir),
                patch.object(npp, "find_libreoffice_binary", lambda: "/usr/bin/soffice"),
                patch.object(wp, "_open_office_pdf", lambda req_id, pdf_p, rows: opened.append(pdf_p)),
                patch.object(wp, "_schedule_office_pdf_conversion", lambda **kw: scheduled.append(kw)),
            ):
                wp.show_single_file(npp.Gio.File.new_for_path(docx_path))
                self._pump_main_context()

            self.assertEqual(opened, [cached_pdf])
            self.assertEqual(scheduled, [])

            # 2) Fallimento conversione -> fallback pulito al testo pure Python
            os.unlink(cached_pdf)
            wp.current_gfile = None
            with (
                patch.object(npp, "OFFICE_CACHE_DIR", cache_dir),
                patch.object(npp, "OFFICE_CONVERT_DELAY_MS", 1),
                patch.object(npp, "find_libreoffice_binary", lambda: "/bin/false"),
            ):
                wp.show_single_file(npp.Gio.File.new_for_path(docx_path))
                self._wait_until(
                    lambda: wp.preview_stack.get_visible_child_name() == "text"
                    and not wp.office_status_box.get_visible(),
                    timeout=3.0,
                )
                self.assertEqual(wp.preview_stack.get_visible_child_name(), "text")
                self.assertFalse(wp.office_status_box.get_visible())
                self.assertIn("Hello Office Preview", self._get_buffer_text(wp.source_buffer))

            # 3) Conversione reale end-to-end con LibreOffice se presente sul sistema
            real_lo = npp.find_libreoffice_binary()
            if real_lo and wp._has_pdf_viewer():
                wp.current_gfile = None
                with (
                    patch.object(npp, "OFFICE_CACHE_DIR", cache_dir),
                    patch.object(npp, "OFFICE_CONVERT_DELAY_MS", 10),
                ):
                    wp.show_single_file(npp.Gio.File.new_for_path(docx_path))
                    self._wait_until(
                        lambda: wp.preview_stack.get_visible_child_name() == "pdf"
                        and not wp.office_status_box.get_visible(),
                        timeout=15.0,
                    )
                    self.assertEqual(wp.preview_stack.get_visible_child_name(), "pdf")
                    self.assertFalse(wp.office_status_box.get_visible())
                    self.assertTrue(os.path.isfile(cached_pdf))
                    self.assertGreater(os.path.getsize(cached_pdf), 100)

        wp.cleanup()
        mgr.executor.shutdown(wait=False)
        win.destroy()

    def test_menu_buttons_do_not_steal_focus(self):
        """Verifica che i Gtk.MenuButton (Fit e Preview options) disabilitino il fuoco
        anche sul Gtk.ToggleButton interno così da non rubare il fuoco ai file di Nautilus."""
        win, mgr, wp = self._make_panel()
        for mb in (wp.options_btn, wp.pdf_zoom_menu_btn):
            self.assertFalse(mb.get_focusable())
            self.assertFalse(mb.get_focus_on_click())
            child = mb.get_first_child()
            saw_btn = False
            while child is not None:
                if isinstance(child, Gtk.Button):
                    saw_btn = True
                    self.assertFalse(child.get_focusable())
                    self.assertFalse(child.get_focus_on_click())
                child = child.get_next_sibling()
            self.assertTrue(saw_btn)
        wp.cleanup()
        mgr.executor.shutdown(wait=False)
        win.destroy()

    def test_markdown_preview_rendering_toggle_and_local_image(self):
        """Verifica il renderer nativo GTK4 per Markdown: frontmatter nei metadati,
        blocchi stilizzati, immagine locale incorporata, link e toggle Anteprima/Sorgente."""
        win, mgr, wp = self._make_panel()
        with tempfile.TemporaryDirectory() as tmp:
            png_path = os.path.join(tmp, "logo.png")
            surf = npp.cairo.ImageSurface(npp.cairo.FORMAT_ARGB32, 32, 20)
            surf.write_to_png(png_path)

            md_path = os.path.join(tmp, "GUIDE.md")
            with open(md_path, "w", encoding="utf-8") as f:
                f.write(
                    "---\n"
                    "title: User Guide\n"
                    "author: Grace Hopper\n"
                    "---\n\n"
                    "# Welcome\n\n"
                    "- [x] Ready\n"
                    "- [ ] Pending\n\n"
                    "| Key | Value |\n"
                    "| --- | --- |\n"
                    "| Mode | Native |\n\n"
                    "See [Docs](https://example.org/docs).\n\n"
                    "![Logo](logo.png)\n"
                )

            wp.show_single_file(npp.Gio.File.new_for_path(md_path))
            self._pump_main_context()

            self.assertEqual(wp.preview_stack.get_visible_child_name(), "markdown")
            self.assertEqual(wp.md_view_stack.get_visible_child_name(), "rendered")

            rendered = self._get_buffer_text(wp.md_buffer)
            self.assertIn("Welcome", rendered)
            self.assertIn("☑ Ready", rendered)
            self.assertIn("☐ Pending", rendered)
            self.assertIn("─┼─", rendered)
            self.assertIn("Native", rendered)
            self.assertTrue(any(href == "https://example.org/docs" for _, _, href in wp.md_links))

            # Immagine locale incorporata tramite child anchor (visibile in get_slice come U+FFFC)
            rendered_slice = wp.md_buffer.get_slice(
                wp.md_buffer.get_start_iter(), wp.md_buffer.get_end_iter(), True
            )
            self.assertIn("\ufffc", rendered_slice)

            # Frontmatter nei metadati
            meta_vals = []
            r = 0
            while True:
                v = wp.meta_grid.get_child_at(1, r)
                if v is None:
                    break
                meta_vals.append(v.get_text())
                r += 1
            self.assertIn("User Guide", meta_vals)
            self.assertIn("Grace Hopper", meta_vals)

            # Toggle verso Sorgente e ritorno ad Anteprima
            wp.md_source_btn.set_active(True)
            self.assertEqual(wp.md_view_stack.get_visible_child_name(), "source")
            self.assertIn("# Welcome", self._get_buffer_text(wp.md_source_buffer))
            wp.md_rendered_btn.set_active(True)
            self.assertEqual(wp.md_view_stack.get_visible_child_name(), "rendered")

            # File Markdown remoto (entro il limite): renderizza senza caricare immagini locali
            wp._remote_mounts = [tmp]
            wp._mounts_checked = 1e18
            wp.current_gfile = None
            wp.show_single_file(npp.Gio.File.new_for_path(md_path))
            self._wait_until(
                lambda: wp.preview_stack.get_visible_child_name() == "markdown"
                and "🖼 Logo" in self._get_buffer_text(wp.md_buffer)
            )
            self.assertIn("🖼 Logo", self._get_buffer_text(wp.md_buffer))

        wp.cleanup()
        mgr.executor.shutdown(wait=False)
        win.destroy()


if __name__ == "__main__":
    unittest.main()
