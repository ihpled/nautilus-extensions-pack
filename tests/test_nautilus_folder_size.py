import os
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "extensions")))
import nautilus_folder_size as nfs


class FolderSizeTests(unittest.TestCase):
    def test_format_size(self):
        self.assertEqual(nfs.format_size(0), "0 B")
        self.assertEqual(nfs.format_size(999), "999 B")
        self.assertEqual(nfs.format_size(1500, decimal_point=","), "1,5 kB")
        self.assertEqual(nfs.format_size(1500, decimal_point="."), "1.5 kB")
        self.assertEqual(nfs.format_size(125_000), "125 kB")
        self.assertEqual(nfs.format_size(2_500_000, decimal_point=","), "2,5 MB")
        self.assertEqual(nfs.format_size(1_400_000_000, truncated=True, decimal_point=","), "> 1,4 GB")
        self.assertEqual(nfs.detect_language({"LANG": "it_IT.UTF-8"}), "it")
        self.assertEqual(nfs.detect_language({"LANG": "en_US.UTF-8"}), "en")

    def test_remote_mount_detection(self):
        with tempfile.TemporaryDirectory() as tmp:
            mounts_file = os.path.join(tmp, "mounts")
            with open(mounts_file, "w", encoding="utf-8") as f:
                f.write("/dev/nvme0n1p2 / btrfs rw 0 0\n")
                f.write("systemd-1 /home/alice/GDrive autofs rw 0 0\n")
                f.write("gdrive: /home/alice/My\\040Drive fuse.rclone rw 0 0\n")
                f.write("gvfsd-fuse /run/user/1000/gvfs fuse.gvfsd-fuse rw 0 0\n")
                f.write("//nas/share /mnt/nas cifs rw 0 0\n")
            mounts = nfs.read_remote_mounts(mounts_file)
            self.assertIn("/home/alice/GDrive", mounts)
            self.assertIn("/home/alice/My Drive", mounts)
            self.assertIn("/run/user/1000/gvfs", mounts)
            self.assertIn("/mnt/nas", mounts)
            self.assertNotIn("/", mounts)
            self.assertTrue(nfs.path_on_mounts("/home/alice/GDrive", mounts))
            self.assertTrue(nfs.path_on_mounts("/home/alice/GDrive/Shared", mounts))
            self.assertTrue(nfs.path_on_mounts("/home/alice/My Drive", mounts))
            self.assertTrue(nfs.path_on_mounts("/home/alice/My Drive/Docs", mounts))
            self.assertFalse(nfs.path_on_mounts("/home/alice/My Drive2", mounts))
            self.assertFalse(nfs.path_on_mounts("/home/alice/Projects", mounts))

    def test_scan_directory_size_and_hardlink_dedup(self):
        with tempfile.TemporaryDirectory() as tmp:
            sub = os.path.join(tmp, "sub")
            os.makedirs(sub)
            f1 = os.path.join(tmp, "a.bin")
            f2 = os.path.join(sub, "b.bin")
            with open(f1, "wb") as f:
                f.write(b"x" * 1000)
            with open(f2, "wb") as f:
                f.write(b"y" * 2500)
            # Hardlink di f1: non deve raddoppiare il conteggio
            os.link(f1, os.path.join(sub, "a_hardlink.bin"))
            # Symlink esterno: non deve essere seguito
            os.symlink("/etc", os.path.join(tmp, "etc_link"))

            res = nfs.scan_directory_size(tmp)
            self.assertFalse(res["truncated"])
            self.assertFalse(res["cancelled"])
            self.assertEqual(res["dirs"], 1)
            # 2 file reali + 1 symlink (non directory)
            self.assertGreaterEqual(res["bytes"], 3500)
            self.assertLess(res["bytes"], 4500)

    def test_scan_truncation_and_cancel(self):
        with tempfile.TemporaryDirectory() as tmp:
            for i in range(20):
                with open(os.path.join(tmp, f"f{i}.txt"), "wb") as f:
                    f.write(b"a" * 100)
            res = nfs.scan_directory_size(tmp, max_entries=5)
            self.assertTrue(res["truncated"])

            ev = threading.Event()
            ev.set()
            res_cancel = nfs.scan_directory_size(tmp, cancel_event=ev)
            self.assertTrue(res_cancel["cancelled"])

    def test_scan_top_children(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "bigdir"))
            with open(os.path.join(tmp, "bigdir", "data"), "wb") as f:
                f.write(b"z" * 5000)
            with open(os.path.join(tmp, "small.txt"), "wb") as f:
                f.write(b"s" * 200)
            res = nfs.scan_top_children(tmp, top_n=2)
            self.assertEqual(res["bytes"], 5200)
            self.assertEqual(res["top"][0], (5000, "bigdir/"))
            self.assertEqual(res["top"][1], (200, "small.txt"))

    def test_cache_invalidation(self):
        cache = nfs.SizeCache(ttl=60.0)
        res = {"bytes": 123, "files": 1, "dirs": 0, "truncated": False}
        cache.put("/tmp/x", 100, res)
        self.assertEqual(cache.get("/tmp/x", 100), res)
        self.assertIsNone(cache.get("/tmp/x", 101))  # mtime cambiato

    def test_extract_item_count_and_inline_format(self):
        self.assertEqual(nfs.extract_item_count("13 items"), "13")
        self.assertEqual(nfs.extract_item_count("1 item"), "1")
        self.assertEqual(nfs.extract_item_count("0 elementi"), "0")
        self.assertEqual(nfs.extract_item_count("1.234 elementi"), "1.234")
        self.assertIsNone(nfs.extract_item_count("…"))
        self.assertIsNone(nfs.extract_item_count(""))
        # Non deve mai scambiare una dimensione già formattata per un conteggio elementi
        self.assertIsNone(nfs.extract_item_count("98,8 MB"))
        self.assertIsNone(nfs.extract_item_count("98,8 MB (13)"))
        self.assertIsNone(nfs.extract_item_count("> 6,6 GB (46)"))

        self.assertEqual(nfs.format_inline_folder_size("98,8 MB", "13 items"), "98,8 MB (13)")
        self.assertEqual(nfs.format_inline_folder_size("> 6,6 GB", "46 items"), "> 6,6 GB (46)")
        self.assertEqual(nfs.format_inline_folder_size("4,0 MB", "…"), "4,0 MB")
        self.assertEqual(nfs.format_inline_folder_size("", "13 items"), "13 items")

    def test_incremental_scanner_starts_timer_on_first_step(self):
        import time

        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "a.bin"), "wb") as f:
                f.write(b"x" * 1234)
            # Anche se lo scanner aspetta in coda più di max_seconds prima del primo step(),
            # non deve scadere prematuramente con 0 byte.
            sc = nfs.IncrementalDirScanner(tmp, max_seconds=0.05)
            self.assertIsNone(sc.start)
            time.sleep(0.08)
            while not sc.step():
                pass
            res = sc.result()
            self.assertFalse(res["truncated"])
            self.assertEqual(res["bytes"], 1234)


class FolderSizeInlineGtkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not nfs.Gtk.init_check():
            raise unittest.SkipTest("Display GTK non disponibile")

    def test_inline_size_column_with_split_view_and_live_updates(self):
        """Verifica l'integrazione nella colonna nativa `size`:
        - formatta le cartelle come '<size> (<count>)' lasciando intatti i file;
        - cattura sia celle già legate all'avvio sia nuovi `bind`;
        - preserva la dimensione se Nautilus aggiorna il conteggio ('…' -> '2 items');
        - aggiorna contemporaneamente entrambi i pannelli della Split View."""
        import nautilus_split_view as nsv

        Adw = nfs.Adw
        Gio = nfs.Gio
        GLib = nfs.GLib
        GObject = nfs.GObject
        Gtk = nfs.Gtk

        def drain(max_iters=80):
            ctx = GLib.MainContext.default()
            for _ in range(max_iters):
                if not ctx.pending():
                    break
                ctx.iteration(False)

        class FakeNautilusFile(GObject.GObject):
            def __init__(self, path, is_dir):
                super().__init__()
                self._gfile = Gio.File.new_for_path(path)
                self._is_dir = is_dir

            def is_directory(self):
                return self._is_dir

            def get_uri_scheme(self):
                return "file"

            def get_location(self):
                return self._gfile

        class FakeViewItem(GObject.GObject):
            file = GObject.Property(type=GObject.Object)

            def __init__(self, nfile, native_size_text):
                super().__init__()
                self.set_property("file", nfile)
                self.native_size_text = native_size_text

        class FakeLabelCell(Adw.Bin):
            item = GObject.Property(type=GObject.Object)

            def __init__(self):
                super().__init__()
                self.label = Gtk.Label(label="")
                self.set_child(self.label)

        class FakeSlot(Adw.Bin):
            __gtype_name__ = "NfsTestWindowSlot"
            location = GObject.Property(type=Gio.File)
            title = GObject.Property(type=str, default="")
            loading = GObject.Property(type=bool, default=False)

            def __init__(self, items=None):
                super().__init__()
                self.store = Gio.ListStore.new(FakeViewItem)
                for it in (items or []):
                    self.store.append(it)
                self.sel = Gtk.NoSelection.new(self.store)
                self.cv = Gtk.ColumnView.new(self.sel)

                name_f = Gtk.SignalListItemFactory()
                name_f.connect("setup", lambda _f, li: li.set_child(Gtk.Label()))
                name_f.connect("bind", lambda _f, li: li.get_child().set_text(
                    os.path.basename(li.get_item().get_property("file").get_location().get_path())
                ))
                name_col = Gtk.ColumnViewColumn.new("Name", name_f)
                name_col.set_id("name")
                self.cv.append_column(name_col)

                self.size_factory = Gtk.SignalListItemFactory()
                self.size_factory.connect("setup", self._on_size_setup)
                self.size_factory.connect("bind", self._on_size_bind)
                self.size_factory.connect("unbind", self._on_size_unbind)
                self.size_col = Gtk.ColumnViewColumn.new("Size", self.size_factory)
                self.size_col.set_id("size")
                self.cv.append_column(self.size_col)
                self.set_child(self.cv)
                self.cells = {}  # path -> FakeLabelCell

                grp = Gio.SimpleActionGroup()
                act = Gio.SimpleAction.new("open-location", GLib.VariantType.new("s"))
                act.connect("activate", lambda _a, p: self.set_property("location", Gio.File.new_for_uri(p.get_string())))
                grp.add_action(act)
                self.insert_action_group("slot", grp)

            def _on_size_setup(self, _f, li):
                li.set_child(FakeLabelCell())

            def _on_size_bind(self, _f, li):
                cell = li.get_child()
                item = li.get_item()
                cell.set_property("item", item)
                cell.label.set_text(item.native_size_text)
                path = item.get_property("file").get_location().get_path()
                self.cells[path] = cell

            def _on_size_unbind(self, _f, li):
                cell = li.get_child()
                cell.set_property("item", None)

        class FakeWin(Adw.ApplicationWindow):
            __gtype_name__ = "NfsTestWindow"
            active_slot = GObject.Property(type=GObject.Object)

            def __init__(self, left_slot):
                super().__init__()
                self.tab_overview = Adw.TabOverview()
                self.split_view = Adw.OverlaySplitView()
                self.content_tv = Adw.ToolbarView()
                self.tab_bar = Adw.TabBar()
                self.tab_view = Adw.TabView()
                self.tab_bar.set_view(self.tab_view)
                self.tab_overview.set_view(self.tab_view)
                self.content_tv.add_top_bar(self.tab_bar)
                self.content_tv.set_content(self.tab_view)
                self.split_view.set_content(self.content_tv)
                self.tab_overview.set_child(self.split_view)
                self.set_content(self.tab_overview)
                self.left_slot = left_slot
                self.tab_view.append(self.left_slot)
                self.set_property("active-slot", self.left_slot)

        class FakeApp:
            def __init__(self, win):
                self._win = win

            def get_windows(self):
                return [self._win]

        class FakeSplitMgr:
            def __init__(self):
                self.config = {"orientation": nsv.ORIENTATION_HORIZONTAL, "ratio": 0.5, "sidebar_width": None, "split_sidebar_width": None}
                self.windows = {}

            def forget_window(self, w):
                self.windows.pop(hash(w), None)

            def set_orientation(self, o):
                self.config["orientation"] = o

            def set_sidebar_width(self, w, for_split=False):
                pass

            def schedule_ratio_save(self, r):
                self.config["ratio"] = r

        with tempfile.TemporaryDirectory() as tmp:
            dir_a = os.path.join(tmp, "alpha")
            dir_b = os.path.join(tmp, "beta")
            file_c = os.path.join(tmp, "readme.txt")
            os.makedirs(dir_a)
            os.makedirs(dir_b)
            with open(os.path.join(dir_a, "d1.bin"), "wb") as f:
                f.write(b"a" * 2500)
            with open(os.path.join(dir_b, "d2.bin"), "wb") as f:
                f.write(b"b" * 5000)
            with open(file_c, "wb") as f:
                f.write(b"hello")

            item_a = FakeViewItem(FakeNautilusFile(dir_a, True), "1 item")
            item_b = FakeViewItem(FakeNautilusFile(dir_b, True), "…")
            item_c = FakeViewItem(FakeNautilusFile(file_c, False), "5 bytes")

            orig_win, orig_slot = nfs.WINDOW_TYPE, nfs.SLOT_TYPE
            orig_idle = nfs.GLib.idle_add
            orig_create = nsv.create_nautilus_slot
            orig_collect = nsv.collect_managed_shortcut_controllers
            created = []
            try:
                nfs.WINDOW_TYPE = "NfsTestWindow"
                nfs.SLOT_TYPE = "NfsTestWindowSlot"
                nfs.GLib.idle_add = lambda *_a, **_kw: 0
                ext = nfs.FolderSizeExtension()
                nfs.GLib.idle_add = orig_idle

                left_slot = FakeSlot([item_a, item_c])
                left_slot.set_property("location", Gio.File.new_for_path(tmp))
                win = FakeWin(left_slot)
                ext._app = FakeApp(win)
                ext._attach_window(win)
                drain()

                # Celle già legate all'avvio: dir_a mostra '<size> (1)', file_c resta intatto!
                expected_a = f"{nfs.format_size(2500)} (1)"
                self.assertEqual(left_slot.cells[dir_a].label.get_text(), expected_a)
                self.assertEqual(left_slot.cells[file_c].label.get_text(), "5 bytes")

                # Aggiunta dinamica di dir_b con conteggio iniziale '…':
                # mostra prima '<size>', poi quando Nautilus aggiorna a '1 item' diventa '<size> (1)'!
                left_slot.store.append(item_b)
                drain()
                expected_b_only = nfs.format_size(5000)
                self.assertEqual(left_slot.cells[dir_b].label.get_text(), expected_b_only)
                left_slot.cells[dir_b].label.set_text("1 item")
                self.assertEqual(left_slot.cells[dir_b].label.get_text(), f"{expected_b_only} (1)")

                # Apri Split View con dir_a anche nel secondo pannello: aggiornato subito dalla cache!
                anchors = nsv.find_split_anchors(win)
                ws = nsv.WindowSplitView(FakeSplitMgr(), win, anchors)

                def _make_right():
                    s = FakeSlot([FakeViewItem(FakeNautilusFile(dir_a, True), "1 item")])
                    created.append(s)
                    return s

                nsv.create_nautilus_slot = _make_right
                nsv.collect_managed_shortcut_controllers = lambda _s: []
                self.assertTrue(ws.open_split(target_uri=Gio.File.new_for_path(tmp).get_uri(), activate_secondary=False))
                right_slot = created[0]
                drain()
                self.assertEqual(right_slot.cells[dir_a].label.get_text(), expected_a)

                ws.cleanup()
                win.destroy()
            finally:
                nfs.WINDOW_TYPE = orig_win
                nfs.SLOT_TYPE = orig_slot
                nfs.GLib.idle_add = orig_idle
                nsv.create_nautilus_slot = orig_create
                nsv.collect_managed_shortcut_controllers = orig_collect

    def test_sort_by_size_orders_folders_by_real_bytes_and_respects_dirs_first(self):
        """Verifica che ordinare per `Size` ordini le cartelle per byte reali (e non per
        numero di elementi), accodi le cartelle non ancora in cache e rispetti
        `sort-directories-first`."""
        Adw = nfs.Adw
        Gio = nfs.Gio
        GLib = nfs.GLib
        GObject = nfs.GObject
        Gtk = nfs.Gtk

        def drain(max_iters=120):
            ctx = GLib.MainContext.default()
            for _ in range(max_iters):
                if not ctx.pending():
                    break
                ctx.iteration(False)

        class FakeNautilusFile(GObject.GObject):
            def __init__(self, path, is_dir, item_count=0):
                super().__init__()
                self._gfile = Gio.File.new_for_path(path)
                self._is_dir = is_dir
                self.item_count = item_count

            def is_directory(self):
                return self._is_dir

            def get_uri_scheme(self):
                return "file"

            def get_location(self):
                return self._gfile

        class FakeViewItem(GObject.GObject):
            file = GObject.Property(type=GObject.Object)

            def __init__(self, nfile, native_size_text):
                super().__init__()
                self.set_property("file", nfile)
                self.native_size_text = native_size_text

        class FakeSlot(Adw.Bin):
            __gtype_name__ = "NfsSortTestSlot"
            location = GObject.Property(type=Gio.File)

            def __init__(self, store, folder_path):
                super().__init__()
                self.cv = Gtk.ColumnView()
                self.sort_model = Gtk.SortListModel.new(store, self.cv.get_sorter())
                self.sel = Gtk.NoSelection.new(self.sort_model)
                self.cv.set_model(self.sel)

                self.size_factory = Gtk.SignalListItemFactory()
                self.size_factory.connect("setup", lambda _f, li: li.set_child(Gtk.Label()))
                self.size_factory.connect("bind", lambda _f, li: li.get_child().set_text(li.get_item().native_size_text))
                self.size_col = Gtk.ColumnViewColumn.new("Size", self.size_factory)
                self.size_col.set_id("size")

                # Sorter nativo finto: ordina cartelle prima dei file, e tra cartelle per item_count
                def native_cmp(a, b, _d=None):
                    fa = a.get_property("file")
                    fb = b.get_property("file")
                    if fa.is_directory() != fb.is_directory():
                        return -1 if fa.is_directory() else 1
                    return -1 if fa.item_count < fb.item_count else (1 if fa.item_count > fb.item_count else 0)

                self.size_col.set_sorter(Gtk.CustomSorter.new(native_cmp))
                self.cv.append_column(self.size_col)
                self.set_child(self.cv)
                self.set_property("location", Gio.File.new_for_path(folder_path))

        class FakeWin(Adw.ApplicationWindow):
            __gtype_name__ = "NfsSortTestWindow"
            active_slot = GObject.Property(type=GObject.Object)

            def __init__(self, slot):
                super().__init__()
                self.set_content(slot)
                self.set_property("active-slot", slot)

        class FakeApp:
            def __init__(self, win):
                self._win = win

            def get_windows(self):
                return [self._win]

        with tempfile.TemporaryDirectory() as tmp:
            # big_dir: 1 solo file ma 100 KB (item_count=1)
            # small_dir: 10 file piccoli = 100 byte totali (item_count=10)
            # mid_dir: 2 file = 10 KB (item_count=2)
            big_dir = os.path.join(tmp, "big_dir")
            small_dir = os.path.join(tmp, "small_dir")
            mid_dir = os.path.join(tmp, "mid_dir")
            huge_file = os.path.join(tmp, "huge.bin")
            for d in (big_dir, small_dir, mid_dir):
                os.makedirs(d)
            with open(os.path.join(big_dir, "one.bin"), "wb") as f:
                f.write(b"x" * 100_000)
            for i in range(10):
                with open(os.path.join(small_dir, f"f{i}.bin"), "wb") as f:
                    f.write(b"y" * 10)
            for i in range(2):
                with open(os.path.join(mid_dir, f"m{i}.bin"), "wb") as f:
                    f.write(b"z" * 5_000)
            with open(huge_file, "wb") as f:
                f.write(b"h" * 500_000)

            store = Gio.ListStore.new(FakeViewItem)
            store.append(FakeViewItem(FakeNautilusFile(small_dir, True, 10), "10 items"))
            store.append(FakeViewItem(FakeNautilusFile(mid_dir, True, 2), "2 items"))
            store.append(FakeViewItem(FakeNautilusFile(big_dir, True, 1), "1 item"))
            store.append(FakeViewItem(FakeNautilusFile(huge_file, False, 0), "500 kB"))

            orig_win, orig_slot = nfs.WINDOW_TYPE, nfs.SLOT_TYPE
            orig_idle = nfs.GLib.idle_add
            try:
                nfs.WINDOW_TYPE = "NfsSortTestWindow"
                nfs.SLOT_TYPE = "NfsSortTestSlot"
                nfs.GLib.idle_add = lambda *_a, **_kw: 0
                ext = nfs.FolderSizeExtension()
                nfs.GLib.idle_add = orig_idle
                ext._sort_dirs_first = True

                slot = FakeSlot(store, tmp)
                win = FakeWin(slot)
                ext._app = FakeApp(win)
                ext._attach_window(win)

                # Ordina per Size decrescente: deve scansionare tutte e 3 le cartelle e
                # ordinarle per byte (big_dir 100 KB > mid_dir 10 KB > small_dir 100 B)!
                slot.cv.sort_by_column(slot.size_col, Gtk.SortType.DESCENDING)
                drain()

                names_desc = [
                    os.path.basename(slot.sort_model.get_item(i).get_property("file").get_location().get_path())
                    for i in range(slot.sort_model.get_n_items())
                ]
                # Le 3 cartelle sono ordinate per byte reali decrescenti (non per 10 > 2 > 1!)
                dir_names = [n for n in names_desc if n != "huge.bin"]
                self.assertEqual(dir_names, ["big_dir", "mid_dir", "small_dir"])

                # Con sort_dirs_first=False, huge.bin (500 KB) passa davanti a big_dir (100 KB)!
                ext._sort_dirs_first = False
                ext._notify_active_size_sorters()
                names_mixed = [
                    os.path.basename(slot.sort_model.get_item(i).get_property("file").get_location().get_path())
                    for i in range(slot.sort_model.get_n_items())
                ]
                self.assertEqual(names_mixed, ["huge.bin", "big_dir", "mid_dir", "small_dir"])

                win.destroy()
            finally:
                nfs.WINDOW_TYPE = orig_win
                nfs.SLOT_TYPE = orig_slot
                nfs.GLib.idle_add = orig_idle


if __name__ == "__main__":
    unittest.main()
