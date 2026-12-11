import hashlib
import os
import string
import sys
import tempfile
import threading
import time
import unittest

import gi

gi.require_version("GLib", "2.0")
gi.require_version("Gio", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk  # type: ignore  # noqa: E402

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "extensions")))
import nautilus_checksums as nchk  # noqa: E402


def _expected_hashes(data: bytes) -> dict:
    return {
        "sha256": hashlib.sha256(data).hexdigest(),
        "sha512": hashlib.sha512(data).hexdigest(),
        "sha1": hashlib.sha1(data).hexdigest(),
        "md5": hashlib.md5(data).hexdigest(),
        "blake2b": hashlib.blake2b(data).hexdigest(),
    }


def _placeholders(text: str) -> set:
    return {field for _, field, _, _ in string.Formatter().parse(text) if field is not None}


class PureLogicTests(unittest.TestCase):
    def test_algorithms_order_and_lengths(self):
        keys = [k for k, _lbl, _ln in nchk.ALGORITHMS]
        self.assertEqual(keys, ["sha256", "sha512", "sha1", "md5", "blake2b"])
        lengths = {k: ln for k, _lbl, ln in nchk.ALGORITHMS}
        self.assertEqual(
            lengths,
            {"sha256": 64, "sha512": 128, "sha1": 40, "md5": 32, "blake2b": 128},
        )

    def test_compute_file_checksums_empty_and_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            empty_path = os.path.join(tmp, "empty.bin")
            open(empty_path, "wb").close()
            progress_empty = []
            res_empty = nchk.compute_file_checksums(
                empty_path,
                progress_cb=lambda r, t: progress_empty.append((r, t)),
            )
            self.assertEqual(res_empty, _expected_hashes(b""))
            self.assertEqual(progress_empty, [(0, 0)])

            payload = b"Nautilus Checksums Test Payload!\n" * 200  # 6600 bytes
            data_path = os.path.join(tmp, "sample.bin")
            with open(data_path, "wb") as f:
                f.write(payload)

            progress_calls = []
            res = nchk.compute_file_checksums(
                data_path,
                progress_cb=lambda r, t: progress_calls.append((r, t)),
                chunk_size=1024,
            )
            self.assertEqual(res, _expected_hashes(payload))
            self.assertGreater(len(progress_calls), 1)
            self.assertEqual(progress_calls[-1], (len(payload), len(payload)))
            # Progresso strettamente crescente
            reads = [r for r, _t in progress_calls]
            self.assertEqual(reads, sorted(reads))
            self.assertEqual(len(set(reads)), len(reads))

    def test_compute_file_checksums_cancellation(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "big.bin")
            with open(path, "wb") as f:
                f.write(b"x" * 10000)

            # Cancellato prima di iniziare
            ev_pre = threading.Event()
            ev_pre.set()
            self.assertIsNone(nchk.compute_file_checksums(path, cancel_event=ev_pre))

            # Cancellato dopo il primo blocco
            ev_mid = threading.Event()
            seen = []

            def on_prog(read, total):
                seen.append((read, total))
                ev_mid.set()

            res = nchk.compute_file_checksums(
                path,
                progress_cb=on_prog,
                cancel_event=ev_mid,
                chunk_size=1024,
            )
            self.assertIsNone(res)
            self.assertEqual(seen, [(1024, 10000)])

    def test_parse_hash_input_formats(self):
        h = _expected_hashes(b"hello")
        sha256 = h["sha256"]
        md5 = h["md5"]
        blake2b = h["blake2b"]

        # Raw lowercase / uppercase / whitespace
        self.assertEqual(nchk.parse_hash_input(sha256), sha256)
        self.assertEqual(nchk.parse_hash_input(f"  {sha256.upper()}\n"), sha256)

        # GNU coreutils (two spaces, binary star, spaces in filename, escaped)
        self.assertEqual(nchk.parse_hash_input(f"{sha256}  fedora-42.iso"), sha256)
        self.assertEqual(nchk.parse_hash_input(f"{sha256.upper()} *my image (1).iso"), sha256)
        self.assertEqual(nchk.parse_hash_input(f"\\{sha256}  file\\nname.bin"), sha256)

        # BSD / OpenSSL tag format
        self.assertEqual(nchk.parse_hash_input(f"SHA256 (fedora-42.iso) = {sha256}"), sha256)
        self.assertEqual(nchk.parse_hash_input(f"MD5 (archive (1).tar.gz) = {md5.upper()}"), md5)
        self.assertEqual(nchk.parse_hash_input(f"BLAKE2b(data.bin)= {blake2b}"), blake2b)

        # Prefixed format (Docker/OCI style)
        self.assertEqual(nchk.parse_hash_input(f"sha256:{sha256}"), sha256)
        self.assertEqual(nchk.parse_hash_input(f"SHA-256={sha256.upper()}"), sha256)

        # Wrapped multi-line / space-grouped hash
        wrapped = sha256[:32] + "\n" + sha256[32:]
        self.assertEqual(nchk.parse_hash_input(wrapped), sha256)
        grouped = " ".join(md5[i : i + 8] for i in range(0, 32, 8))
        self.assertEqual(nchk.parse_hash_input(grouped), md5)

        # Empty / invalid
        self.assertIsNone(nchk.parse_hash_input(""))
        self.assertIsNone(nchk.parse_hash_input("   \t\n  "))
        self.assertIsNone(nchk.parse_hash_input("not a checksum"))
        self.assertIsNone(nchk.parse_hash_input("z" * 64))
        self.assertIsNone(nchk.parse_hash_input("deadbeef file.txt"))

    def test_verify_checksum_all_algorithms_and_states(self):
        computed = _expected_hashes(b"verify me")

        # Empty
        self.assertEqual(nchk.verify_checksum("", computed), ("empty", None))
        self.assertEqual(nchk.verify_checksum("   \n ", computed), ("empty", None))

        # Match per ciascun algoritmo (raw, uppercase, GNU, BSD)
        self.assertEqual(nchk.verify_checksum(computed["sha256"], computed), ("match", "SHA-256"))
        self.assertEqual(
            nchk.verify_checksum(f"{computed['sha256'].upper()}  file.iso", computed),
            ("match", "SHA-256"),
        )
        self.assertEqual(
            nchk.verify_checksum(f"SHA512 (file.iso) = {computed['sha512']}", computed),
            ("match", "SHA-512"),
        )
        self.assertEqual(nchk.verify_checksum(computed["sha1"], computed), ("match", "SHA-1"))
        self.assertEqual(nchk.verify_checksum(computed["md5"].upper(), computed), ("match", "MD5"))
        self.assertEqual(
            nchk.verify_checksum(computed["blake2b"], computed),
            ("match", "BLAKE2b"),
        )

        # Mismatch per ciascuna lunghezza riconosciuta
        self.assertEqual(nchk.verify_checksum("0" * 32, computed), ("mismatch", ["MD5"]))
        self.assertEqual(nchk.verify_checksum("0" * 40, computed), ("mismatch", ["SHA-1"]))
        self.assertEqual(nchk.verify_checksum("0" * 64, computed), ("mismatch", ["SHA-256"]))
        self.assertEqual(
            nchk.verify_checksum("0" * 128, computed),
            ("mismatch", ["SHA-512", "BLAKE2b"]),
        )

        # Invalid (lunghezza non riconosciuta o caratteri non hex)
        self.assertEqual(nchk.verify_checksum("deadbeef", computed), ("invalid", None))
        self.assertEqual(nchk.verify_checksum("a" * 50, computed), ("invalid", None))
        self.assertEqual(nchk.verify_checksum("not-hex-at-all", computed), ("invalid", None))

    def test_format_size_and_detail(self):
        self.assertEqual(nchk.format_size(-1), "")
        self.assertEqual(nchk.format_size(0, decimal_point="."), "0 B")
        self.assertEqual(nchk.format_size(999, decimal_point="."), "999 B")
        self.assertEqual(nchk.format_size(1500, decimal_point="."), "1.5 kB")
        self.assertEqual(nchk.format_size(1500, decimal_point=","), "1,5 kB")
        self.assertEqual(nchk.format_size(125_000, decimal_point="."), "125 kB")
        self.assertEqual(nchk.format_size(4_200_000_000, decimal_point="."), "4.2 GB")

        self.assertEqual(nchk.format_size_detail(1, lang="en"), "1 byte")
        self.assertEqual(nchk.format_size_detail(42, lang="en"), "42 bytes")
        self.assertEqual(
            nchk.format_size_detail(1500, lang="en", decimal_point="."),
            "1.5 kB (1,500 bytes)",
        )

    def test_i18n_consistency_and_detect_language(self):
        expected_langs = {"en", "it", "fr", "de", "es"}
        self.assertEqual(set(nchk.TRANSLATIONS.keys()), expected_langs)
        en_table = nchk.TRANSLATIONS["en"]
        for lang in expected_langs:
            table = nchk.TRANSLATIONS[lang]
            self.assertEqual(set(table.keys()), set(en_table.keys()))
            for key, en_val in en_table.items():
                self.assertTrue(table[key], f"Empty translation [{lang}][{key}]")
                self.assertEqual(_placeholders(table[key]), _placeholders(en_val))

        self.assertEqual(nchk.detect_language({"LANG": "en_US.UTF-8"}), "en")
        self.assertEqual(nchk.detect_language({"LANG": "it_IT.UTF-8"}), "it")
        self.assertEqual(nchk.detect_language({"LANG": "fr_CA.UTF-8"}), "fr")
        self.assertEqual(nchk.detect_language({"LANG": "de_AT.UTF-8"}), "de")
        self.assertEqual(nchk.detect_language({"LANGUAGE": "pt_BR:es:en"}), "es")
        self.assertEqual(nchk.detect_language({"LC_ALL": "C", "LANG": "it_IT.UTF-8"}), "en")
        self.assertEqual(nchk.detect_language({"LANG": "ja_JP.UTF-8"}), "en")


class MenuProviderTests(unittest.TestCase):
    def test_get_file_items_filtering(self):
        with tempfile.TemporaryDirectory() as tmp:
            f1 = os.path.join(tmp, "iso.bin")
            f2 = os.path.join(tmp, "other.bin")
            d1 = os.path.join(tmp, "subdir")
            missing = os.path.join(tmp, "nope.bin")
            with open(f1, "wb") as fp:
                fp.write(b"abc")
            with open(f2, "wb") as fp:
                fp.write(b"def")
            os.mkdir(d1)

            class FakeFile:
                def __init__(self, path, is_dir=False, scheme="file"):
                    self._path = path
                    self._is_dir = is_dir
                    self._scheme = scheme

                def get_uri_scheme(self):
                    return self._scheme

                def get_location(self):
                    return Gio.File.new_for_path(self._path)

                def is_directory(self):
                    return self._is_dir

            ext = nchk.ChecksumsExtension()
            # 1 file locale regolare -> 1 voce Checksums
            items = ext.get_file_items([FakeFile(f1)])
            self.assertEqual([i.get_property("name") for i in items], ["NautilusChecksums::ShowChecksums"])

            # Cartella -> []
            self.assertEqual(ext.get_file_items([FakeFile(d1, is_dir=True)]), [])
            # Selezione multipla -> []
            self.assertEqual(ext.get_file_items([FakeFile(f1), FakeFile(f2)]), [])
            # Schema remoto -> []
            self.assertEqual(ext.get_file_items([FakeFile(f1, scheme="sftp")]), [])
            # File inesistente -> []
            self.assertEqual(ext.get_file_items([FakeFile(missing)]), [])
            # Background -> []
            self.assertEqual(ext.get_background_items(FakeFile(d1, is_dir=True)), [])


class GtkIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Gtk.init()
        Adw.init()

    def _wait_until(self, predicate, timeout=5.0):
        ctx = GLib.MainContext.default()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            while ctx.pending():
                ctx.iteration(False)
            if predicate():
                return True
            time.sleep(0.01)
        return predicate()

    def _drain(self):
        ctx = GLib.MainContext.default()
        while ctx.pending():
            ctx.iteration(False)

    def test_dialog_displays_hashes_and_verifies_live(self):
        payload = b"Fedora Linux Workstation ISO test content\n" * 64
        expected = _expected_hashes(payload)

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "sample.iso")
            with open(path, "wb") as f:
                f.write(payload)

            win = nchk.ChecksumsWindow(None, path)
            try:
                done = self._wait_until(lambda: win.computed is not None)
                self.assertTrue(done, "Background hash computation did not finish in time")
                self.assertFalse(win.progress_card.get_visible())

                # Tutti i 5 hash visualizzati nelle righe e pulsanti Copia attivi
                for key, _label, _hex_len in nchk.ALGORITHMS:
                    self.assertEqual(win.hash_rows[key].get_subtitle(), expected[key])
                    self.assertTrue(win.copy_buttons[key].get_sensitive())

                # Verifica live: match SHA-256 (formato GNU maiuscolo)
                win.verify_entry.set_text(f"{expected['sha256'].upper()}  sample.iso")
                self._drain()
                self.assertEqual(win.last_verify_result, ("match", "SHA-256"))
                self.assertTrue(win.verify_banner.get_visible())
                self.assertTrue(win.verify_banner.has_css_class("nchk-status-match"))
                self.assertTrue(win.hash_rows["sha256"].has_css_class("nchk-row-matched"))

                # Verifica live: match BLAKE2b
                win.verify_entry.set_text(expected["blake2b"])
                self._drain()
                self.assertEqual(win.last_verify_result, ("match", "BLAKE2b"))
                self.assertFalse(win.hash_rows["sha256"].has_css_class("nchk-row-matched"))
                self.assertTrue(win.hash_rows["blake2b"].has_css_class("nchk-row-matched"))

                # Verifica live: mismatch SHA-256
                win.verify_entry.set_text("f" * 64)
                self._drain()
                self.assertEqual(win.last_verify_result, ("mismatch", ["SHA-256"]))
                self.assertTrue(win.verify_banner.has_css_class("nchk-status-mismatch"))
                self.assertFalse(win.hash_rows["blake2b"].has_css_class("nchk-row-matched"))

                # Verifica live: input non riconosciuto
                win.verify_entry.set_text("not-a-valid-hash")
                self._drain()
                self.assertEqual(win.last_verify_result, ("invalid", None))
                self.assertTrue(win.verify_banner.has_css_class("nchk-status-invalid"))

                # Svuotamento -> nasconde banner
                win.verify_entry.set_text("")
                self._drain()
                self.assertEqual(win.last_verify_result, ("empty", None))
                self.assertFalse(win.verify_banner.get_visible())

                # Feedback visivo sul click Copia
                win.copy_buttons["sha256"].emit("clicked")
                self._drain()
                self.assertEqual(win.copy_buttons["sha256"].get_icon_name(), "emblem-ok-symbolic")
                self.assertTrue(win.copy_buttons["sha256"].has_css_class("nchk-copy-ok"))
            finally:
                win.close()
                self._drain()
                win.destroy()


if __name__ == "__main__":
    unittest.main()
