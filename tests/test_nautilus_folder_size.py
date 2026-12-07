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


if __name__ == "__main__":
    unittest.main()
