import os
import stat
import string
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "extensions")))
import nautilus_symlink as nsym  # noqa: E402


class FakeFolderInfo:
    def __init__(self, path=None, scheme="file"):
        self._path = path
        self._scheme = scheme

    def get_uri_scheme(self):
        return self._scheme

    def get_location(self):
        if self._path is None:
            return None
        return nsym.Gio.File.new_for_path(self._path)


class FakeClipboard:
    """Clipboard stub compatibile con le chiamate GTK4 usate da `nautilus_symlink`."""

    def __init__(self, formats=None, file_list=None, stream_bytes=None, mime="text/uri-list", value_error=None):
        self._formats = formats
        self._file_list = file_list
        self._stream_bytes = stream_bytes
        self._mime = mime
        self._value_error = value_error

    def get_formats(self):
        return self._formats

    def read_value_async(self, _gtype, _priority, _cancellable, callback):
        callback(self, "value_result")

    def read_value_finish(self, _res):
        if self._value_error is not None:
            raise self._value_error
        return self._file_list

    def read_async(self, _mimes, _priority, _cancellable, callback):
        callback(self, "stream_result")

    def read_finish(self, _res):
        if self._stream_bytes is None:
            return (None, None)
        stream = nsym.Gio.MemoryInputStream.new_from_bytes(
            nsym.GLib.Bytes.new(self._stream_bytes)
        )
        return (stream, self._mime)


class ParseUriListTests(unittest.TestCase):
    def test_empty_and_comments(self):
        self.assertEqual(nsym.parse_uri_list(""), [])
        self.assertEqual(nsym.parse_uri_list(None), [])
        self.assertEqual(nsym.parse_uri_list("# comment\n\r\n   # another\n"), [])

    def test_standard_uri_list_with_crlf_and_encoding(self):
        payload = (
            "# Nautilus uri-list\r\n"
            "file:///home/user/my%20doc.txt\r\n"
            "file:///home/user/caff%C3%A8/note%231%3F%25.md\r\n"
            "file:///home/user/folder/\r\n"
            "file://localhost/tmp/local.bin\r\n"
        )
        self.assertEqual(
            nsym.parse_uri_list(payload),
            [
                "/home/user/my doc.txt",
                "/home/user/caffè/note#1?%.md",
                "/home/user/folder",
                "/tmp/local.bin",
            ],
        )

    def test_gnome_copied_files_copy_and_cut_headers(self):
        copy_payload = "copy\nfile:///tmp/a.txt\nfile:///tmp/b%20dir/\n"
        self.assertEqual(nsym.parse_uri_list(copy_payload), ["/tmp/a.txt", "/tmp/b dir"])

        cut_payload = "cut\r\nfile:///tmp/moved.txt\r\n"
        self.assertEqual(nsym.parse_uri_list(cut_payload), ["/tmp/moved.txt"])

    def test_ignores_remote_and_non_file_uris_and_deduplicates(self):
        payload = (
            "copy\n"
            "https://example.com/file.txt\n"
            "sftp://server/home/user/a.txt\n"
            "smb://nas/share/doc.pdf\n"
            "trash:///deleted.txt\n"
            "file://remotehost/etc/passwd\n"
            "file:///tmp/keep.txt\n"
            "file:///tmp/keep.txt\n"
            "file:///tmp/dir/\n"
            "file:///tmp/dir\n"
        )
        self.assertEqual(nsym.parse_uri_list(payload), ["/tmp/keep.txt", "/tmp/dir"])


class ComputeSymlinkTargetTests(unittest.TestCase):
    def test_absolute_target(self):
        self.assertEqual(
            nsym.compute_symlink_target("/tmp/a/../b/file.txt", "/tmp/dst", relative=False),
            "/tmp/b/file.txt",
        )

    def test_relative_targets(self):
        # Stessa directory
        self.assertEqual(
            nsym.compute_symlink_target("/tmp/work/file.txt", "/tmp/work", relative=True),
            "file.txt",
        )
        # Directory sorella
        self.assertEqual(
            nsym.compute_symlink_target("/tmp/src/file.txt", "/tmp/dst", relative=True),
            os.path.join("..", "src", "file.txt"),
        )
        # Directory genitore -> figlio
        self.assertEqual(
            nsym.compute_symlink_target("/tmp/root/sub/a.txt", "/tmp/root", relative=True),
            os.path.join("sub", "a.txt"),
        )
        # Directory annidata -> antenato
        self.assertEqual(
            nsym.compute_symlink_target("/tmp/root/a.txt", "/tmp/root/x/y", relative=True),
            os.path.join("..", "..", "a.txt"),
        )


class UniqueLinkPathTests(unittest.TestCase):
    def test_uses_exact_name_when_free_and_increments_on_collisions(self):
        with tempfile.TemporaryDirectory() as tmp:
            p1 = nsym.unique_link_path(tmp, "restic_key.pub")
            self.assertEqual(p1, os.path.join(tmp, "restic_key.pub"))

            # Crea file esistente -> collisione -> " (symlink)"
            open(p1, "w").close()
            p2 = nsym.unique_link_path(tmp, "restic_key.pub")
            self.assertEqual(p2, os.path.join(tmp, "restic_key.pub (symlink)"))

            # Crea symlink rotto su p2 -> collisione rilevata via lexists -> " (symlink 2)"
            os.symlink("/nonexistent/target", p2)
            p3 = nsym.unique_link_path(tmp, "restic_key.pub")
            self.assertEqual(p3, os.path.join(tmp, "restic_key.pub (symlink 2)"))

            open(p3, "w").close()
            p4 = nsym.unique_link_path(tmp, "restic_key.pub")
            self.assertEqual(p4, os.path.join(tmp, "restic_key.pub (symlink 3)"))


class CreateSymlinksTests(unittest.TestCase):
    def test_create_absolute_and_relative_symlinks_for_files_and_folders(self):
        with tempfile.TemporaryDirectory() as tmp:
            src_dir = os.path.join(tmp, "src")
            dst_abs = os.path.join(tmp, "dst_abs")
            dst_rel = os.path.join(tmp, "nested", "dst_rel")
            os.makedirs(src_dir)
            os.makedirs(dst_abs)
            os.makedirs(dst_rel)

            src_file = os.path.join(src_dir, "hello.txt")
            with open(src_file, "w", encoding="utf-8") as f:
                f.write("ciao")

            src_folder = os.path.join(src_dir, "my_folder")
            os.mkdir(src_folder)
            with open(os.path.join(src_folder, "inner.txt"), "w", encoding="utf-8") as f:
                f.write("inside")

            # Assoluti
            created_abs, errors_abs = nsym.create_symlinks(
                [src_file, src_folder], dst_abs, relative=False
            )
            self.assertEqual(errors_abs, [])
            self.assertEqual(
                created_abs,
                [os.path.join(dst_abs, "hello.txt"), os.path.join(dst_abs, "my_folder")],
            )
            self.assertTrue(os.path.islink(created_abs[0]))
            self.assertEqual(os.readlink(created_abs[0]), src_file)
            self.assertEqual(os.path.realpath(created_abs[0]), os.path.realpath(src_file))
            self.assertTrue(os.path.islink(created_abs[1]))
            self.assertEqual(os.readlink(created_abs[1]), src_folder)
            self.assertTrue(os.path.isfile(os.path.join(created_abs[1], "inner.txt")))

            # Relativi
            created_rel, errors_rel = nsym.create_symlinks(
                [src_file, src_folder], dst_rel, relative=True
            )
            self.assertEqual(errors_rel, [])
            self.assertEqual(
                created_rel,
                [os.path.join(dst_rel, "hello.txt"), os.path.join(dst_rel, "my_folder")],
            )
            self.assertEqual(
                os.readlink(created_rel[0]), os.path.join("..", "..", "src", "hello.txt")
            )
            self.assertEqual(os.path.realpath(created_rel[0]), os.path.realpath(src_file))
            self.assertEqual(
                os.readlink(created_rel[1]), os.path.join("..", "..", "src", "my_folder")
            )
            self.assertEqual(os.path.realpath(created_rel[1]), os.path.realpath(src_folder))
            with open(created_rel[0], "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), "ciao")

    def test_collisions_never_overwrite_and_same_dir_relative_resolves(self):
        with tempfile.TemporaryDirectory() as tmp:
            existing = os.path.join(tmp, "config.ini")
            with open(existing, "w", encoding="utf-8") as f:
                f.write("original-content")

            # Prima copia nella stessa cartella -> "config.ini (symlink)"
            created1, errors1 = nsym.create_symlinks([existing], tmp, relative=True)
            self.assertEqual(errors1, [])
            self.assertEqual(created1, [os.path.join(tmp, "config.ini (symlink)")])
            self.assertEqual(os.readlink(created1[0]), "config.ini")
            self.assertEqual(os.path.realpath(created1[0]), os.path.realpath(existing))

            # Seconda copia nella stessa cartella -> "config.ini (symlink 2)"
            created2, errors2 = nsym.create_symlinks([existing], tmp, relative=False)
            self.assertEqual(errors2, [])
            self.assertEqual(created2, [os.path.join(tmp, "config.ini (symlink 2)")])
            self.assertEqual(os.readlink(created2[0]), existing)

            # File originale intatto
            with open(existing, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), "original-content")

    def test_skips_missing_sources_and_reports_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            present = os.path.join(tmp, "present.txt")
            missing = os.path.join(tmp, "does_not_exist.txt")
            dst = os.path.join(tmp, "dst")
            open(present, "w").close()
            os.mkdir(dst)

            created, errors = nsym.create_symlinks([missing, present], dst)
            self.assertEqual(errors, [])
            self.assertEqual(created, [os.path.join(dst, "present.txt")])

            # Destinazione inesistente
            created_bad, errors_bad = nsym.create_symlinks([present], os.path.join(tmp, "nope"))
            self.assertEqual(created_bad, [])
            self.assertEqual(len(errors_bad), 1)

            # Errore OS simulato (es. filesystem FAT32 / EPERM)
            with mock.patch("os.symlink", side_effect=PermissionError(1, "Operation not permitted")):
                created_err, errors_err = nsym.create_symlinks([present], dst)
                self.assertEqual(created_err, [])
                self.assertEqual(len(errors_err), 1)
                self.assertEqual(errors_err[0][0], present)
                self.assertIn("Operation not permitted", errors_err[0][1])


class ExtensionAndClipboardTests(unittest.TestCase):
    def test_extract_paths_from_gfiles(self):
        gfiles = [
            nsym.Gio.File.new_for_path("/tmp/a.txt"),
            nsym.Gio.File.new_for_uri("sftp://example.com/remote.txt"),
            nsym.Gio.File.new_for_path("/tmp/a.txt"),
            nsym.Gio.File.new_for_path("/tmp/dir/"),
        ]
        self.assertEqual(nsym.extract_paths_from_gfiles(gfiles), ["/tmp/a.txt", "/tmp/dir"])

    def test_clipboard_has_files_detection(self):
        self.assertFalse(nsym.clipboard_has_files(None))

        empty_cb = FakeClipboard(formats=nsym.Gdk.ContentFormats.new([]))
        self.assertFalse(nsym.clipboard_has_files(empty_cb))

        text_cb = FakeClipboard(formats=nsym.Gdk.ContentFormats.new(["text/plain"]))
        self.assertFalse(nsym.clipboard_has_files(text_cb))

        uri_cb = FakeClipboard(formats=nsym.Gdk.ContentFormats.new(["text/uri-list"]))
        self.assertTrue(nsym.clipboard_has_files(uri_cb))

        gnome_cb = FakeClipboard(
            formats=nsym.Gdk.ContentFormats.new(["x-special/gnome-copied-files"])
        )
        self.assertTrue(nsym.clipboard_has_files(gnome_cb))

        fl_cb = FakeClipboard(
            formats=nsym.Gdk.ContentFormats.new_for_gtype(nsym.Gdk.FileList.__gtype__)
        )
        self.assertTrue(nsym.clipboard_has_files(fl_cb))

    def test_menu_provider_visibility_and_submenu_items(self):
        with tempfile.TemporaryDirectory() as tmp:
            ro_dir = os.path.join(tmp, "readonly")
            os.mkdir(ro_dir)
            os.chmod(ro_dir, stat.S_IRUSR | stat.S_IXUSR)
            try:
                uri_cb = FakeClipboard(formats=nsym.Gdk.ContentFormats.new(["text/uri-list"]))
                ext = nsym.SymlinkExtension(clipboard_getter=lambda: uri_cb)

                # Zero voci sul menu contestuale dei file
                self.assertEqual(ext.get_file_items([FakeFolderInfo(tmp)]), [])

                # Cartella remota -> nessuna voce
                self.assertEqual(ext.get_background_items(FakeFolderInfo(tmp, scheme="sftp")), [])

                # Cartella sola lettura (se non root) -> nessuna voce
                if os.geteuid() != 0:
                    self.assertEqual(ext.get_background_items(FakeFolderInfo(ro_dir)), [])

                # Cartella scrivibile + clipboard con file -> sottomenu con Assoluto & Relativo
                items = ext.get_background_items(FakeFolderInfo(tmp))
                self.assertEqual([i.get_property("name") for i in items], ["NautilusSymlink::PasteMenu"])
                submenu = items[0].get_property("menu")
                sub_items = submenu.get_items()
                self.assertEqual(
                    [i.get_property("name") for i in sub_items],
                    ["NautilusSymlink::PasteAbsolute", "NautilusSymlink::PasteRelative"],
                )

                # Clipboard senza file -> nessuna voce
                text_cb = FakeClipboard(formats=nsym.Gdk.ContentFormats.new(["text/plain"]))
                ext_empty = nsym.SymlinkExtension(clipboard_getter=lambda: text_cb)
                self.assertEqual(ext_empty.get_background_items(FakeFolderInfo(tmp)), [])
            finally:
                os.chmod(ro_dir, stat.S_IRWXU)

    def test_async_paste_via_file_list_and_mime_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "src.txt")
            dst1 = os.path.join(tmp, "dst1")
            dst2 = os.path.join(tmp, "dst2")
            with open(src, "w", encoding="utf-8") as f:
                f.write("data")
            os.mkdir(dst1)
            os.mkdir(dst2)

            # 1) Percorso Gdk.FileList (assoluto)
            fl = nsym.Gdk.FileList.new_from_list([nsym.Gio.File.new_for_path(src)])
            cb_fl = FakeClipboard(
                formats=nsym.Gdk.ContentFormats.new_for_gtype(nsym.Gdk.FileList.__gtype__),
                file_list=fl,
            )
            ext1 = nsym.SymlinkExtension(clipboard_getter=lambda: cb_fl)
            ext1.paste_from_clipboard(dst1, relative=False)

            link1 = os.path.join(dst1, "src.txt")
            self.assertTrue(os.path.islink(link1))
            self.assertEqual(os.readlink(link1), src)

            # 2) Fallback x-special/gnome-copied-files (relativo, con loop GLib per stream async)
            payload = f"copy\n{nsym.Gio.File.new_for_path(src).get_uri()}\n".encode("utf-8")
            cb_mime = FakeClipboard(
                formats=nsym.Gdk.ContentFormats.new(["x-special/gnome-copied-files"]),
                stream_bytes=payload,
                mime="x-special/gnome-copied-files",
            )
            ext2 = nsym.SymlinkExtension(clipboard_getter=lambda: cb_mime)

            loop = nsym.GLib.MainLoop()
            orig_ready = ext2._on_paths_ready

            def wrapped_ready(*args, **kwargs):
                orig_ready(*args, **kwargs)
                loop.quit()

            ext2._on_paths_ready = wrapped_ready
            ext2.paste_from_clipboard(dst2, relative=True)
            nsym.GLib.timeout_add(2000, loop.quit)
            loop.run()

            link2 = os.path.join(dst2, "src.txt")
            self.assertTrue(os.path.islink(link2))
            self.assertEqual(os.readlink(link2), os.path.join("..", "src.txt"))
            self.assertEqual(os.path.realpath(link2), os.path.realpath(src))

    def test_error_notifications(self):
        with tempfile.TemporaryDirectory() as tmp:
            ext = nsym.SymlinkExtension(clipboard_getter=lambda: None)
            with mock.patch.object(nsym, "notify_error") as notify_mock:
                ext.paste_from_clipboard(tmp, relative=False)
                notify_mock.assert_called_once()

            with mock.patch.object(nsym, "notify_error") as notify_mock:
                with mock.patch.object(
                    nsym,
                    "create_symlinks",
                    return_value=([], [("/tmp/a.txt", "Permission denied")]),
                ):
                    ext._on_paths_ready(["/tmp/a.txt"], None, tmp, relative=False)
                    notify_mock.assert_called_once()
                    self.assertIn("a.txt", notify_mock.call_args[0][1])

            with mock.patch.object(nsym, "notify_error") as notify_mock:
                with mock.patch.object(
                    nsym,
                    "create_symlinks",
                    return_value=(
                        [],
                        [("/tmp/a.txt", "Operation not permitted"), ("/tmp/b.txt", "Operation not permitted")],
                    ),
                ):
                    ext._on_paths_ready(["/tmp/a.txt", "/tmp/b.txt"], None, tmp, relative=False)
                    notify_mock.assert_called_once()
                    self.assertIn("2", notify_mock.call_args[0][1])


class I18NTests(unittest.TestCase):
    def test_translations_complete_and_consistent(self):
        expected_langs = ("en", "it", "fr", "de", "es")
        self.assertEqual(set(nsym.TRANSLATIONS.keys()), set(expected_langs))
        fmt = string.Formatter()

        def placeholders(s):
            return {field for _, field, _, _ in fmt.parse(s) if field is not None}

        en_table = nsym.TRANSLATIONS["en"]
        for lang in expected_langs:
            table = nsym.TRANSLATIONS[lang]
            self.assertEqual(set(table.keys()), set(en_table.keys()))
            for key, en_val in en_table.items():
                self.assertTrue(table[key])
                self.assertEqual(placeholders(table[key]), placeholders(en_val))

    def test_detect_language(self):
        self.assertEqual(nsym.detect_language({"LANG": "it_IT.UTF-8"}), "it")
        self.assertEqual(nsym.detect_language({"LANG": "fr_CA.UTF-8"}), "fr")
        self.assertEqual(nsym.detect_language({"LANG": "de_DE.UTF-8"}), "de")
        self.assertEqual(nsym.detect_language({"LANG": "es_ES.UTF-8"}), "es")
        self.assertEqual(nsym.detect_language({"LC_ALL": "C", "LANG": "it_IT.UTF-8"}), "en")
        self.assertEqual(nsym.detect_language({"LANGUAGE": "pt_BR:es:en"}), "es")


if __name__ == "__main__":
    unittest.main()
