import os
import pty
import select
import subprocess
import tempfile
import time
import unittest

REPO_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
INSTALL_SH = os.path.join(REPO_DIR, "install.sh")


def _run_in_pty(args, env, keystrokes, timeout=6.0):
    """Esegue `./install.sh` in un vero PTY, invia una sequenza di (delay_sec, bytes)
    e restituisce `(returncode, output_str)`."""
    master_fd, slave_fd = pty.openpty()
    proc = subprocess.Popen(
        [INSTALL_SH, *args],
        stdin=slave_fd,
        stdout=slave_fd,
        stderr=slave_fd,
        env=env,
        close_fds=True,
    )
    os.close(slave_fd)

    chunks = []
    start = time.monotonic()
    next_idx = 0
    next_send = start + (keystrokes[0][0] if keystrokes else 999.0)

    try:
        while True:
            now = time.monotonic()
            if now - start > timeout:
                proc.kill()
                raise TimeoutError("install.sh PTY test timed out")

            if next_idx < len(keystrokes) and now >= next_send:
                os.write(master_fd, keystrokes[next_idx][1])
                next_idx += 1
                if next_idx < len(keystrokes):
                    next_send = time.monotonic() + keystrokes[next_idx][0]

            r, _, _ = select.select([master_fd], [], [], 0.05)
            if r:
                try:
                    data = os.read(master_fd, 4096)
                    if data:
                        chunks.append(data)
                except OSError:
                    break

            if proc.poll() is not None:
                # Drain remaining output
                while True:
                    r2, _, _ = select.select([master_fd], [], [], 0.05)
                    if not r2:
                        break
                    try:
                        data = os.read(master_fd, 4096)
                        if not data:
                            break
                        chunks.append(data)
                    except OSError:
                        break
                break
    finally:
        os.close(master_fd)
        if proc.poll() is None:
            proc.wait(timeout=2.0)

    return proc.returncode, b"".join(chunks).decode("utf-8", errors="replace")


class InstallShTests(unittest.TestCase):
    def _make_env(self, tmpdir):
        env = os.environ.copy()
        env["XDG_DATA_HOME"] = tmpdir
        env["TERM"] = "xterm-256color"
        return env

    def _dest_dir(self, tmpdir):
        return os.path.join(tmpdir, "nautilus-python", "extensions")

    def test_cli_core_all_copy_list_and_uninstall(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = self._make_env(tmp)
            dest = self._dest_dir(tmp)

            # Non-TTY senza argomenti installa le 12 core
            res = subprocess.run(
                [INSTALL_SH],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                env=env,
                check=True,
            )
            installed = sorted(os.listdir(dest))
            self.assertEqual(len(installed), 12)
            self.assertNotIn("nautilus_git_column.py", installed)
            self.assertTrue(os.path.islink(os.path.join(dest, "nautilus_split_view.py")))

            # --list mostra installed e not installed
            lst = subprocess.run(
                [INSTALL_SH, "--list"],
                capture_output=True,
                text=True,
                env=env,
                check=True,
            ).stdout
            self.assertIn("split-view", lst)
            self.assertIn("installed (symlink", lst)
            self.assertIn("git-column      not installed", lst)

            # --all --copy installa tutte le 13 come copie regolari
            subprocess.run(
                [INSTALL_SH, "--all", "--copy"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                env=env,
                check=True,
            )
            self.assertEqual(len(os.listdir(dest)), 13)
            self.assertFalse(os.path.islink(os.path.join(dest, "nautilus_git_column.py")))
            self.assertTrue(os.path.isfile(os.path.join(dest, "nautilus_git_column.py")))

            # --uninstall rimuove una singola estensione e poi tutte
            subprocess.run(
                [INSTALL_SH, "--uninstall", "git-column"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                env=env,
                check=True,
            )
            self.assertEqual(len(os.listdir(dest)), 12)

            subprocess.run(
                [INSTALL_SH, "--uninstall"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                env=env,
                check=True,
            )
            self.assertEqual(os.listdir(dest), [])

    def test_interactive_tui_install_toggle_remove_and_cancel(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = self._make_env(tmp)
            dest = self._dest_dir(tmp)

            # 1) Avvia `./install.sh` senza argomenti in un TTY:
            #    seleziona voce 0 (split-view) con Spazio, scende alla 1 (terminal) con Freccia Giù,
            #    seleziona con Spazio, preme Invio per applicare, poi 'n' al prompt di riavvio.
            rc, out = _run_in_pty(
                [],
                env,
                [
                    (0.25, b" "),         # toggle split-view ON
                    (0.10, b"\x1b[B"),    # Down -> terminal
                    (0.10, b" "),         # toggle terminal ON
                    (0.10, b"\r"),        # Enter -> Apply
                    (0.30, b"n\r"),       # Decline restart
                ],
            )
            self.assertEqual(rc, 0, out)
            self.assertEqual(
                sorted(os.listdir(dest)),
                ["nautilus_split_view.py", "nautilus_terminal.py"],
            )
            self.assertTrue(os.path.islink(os.path.join(dest, "nautilus_split_view.py")))

            # 2) Riapri in modalità interattiva:
            #    deseleziona split-view (voce 0), premi 'm' per passare a copy (terminal -> copy),
            #    scendi alla 2 (preview-panel) e selezionala, poi Enter + 'n'.
            rc2, out2 = _run_in_pty(
                ["--interactive"],
                env,
                [
                    (0.25, b" "),             # toggle split-view OFF
                    (0.10, b"m"),             # switch mode symlink -> copy
                    (0.10, b"\x1b[B\x1b[B"),  # Down x2 -> preview-panel
                    (0.10, b" "),             # toggle preview-panel ON
                    (0.10, b"\r"),            # Enter -> Apply
                    (0.30, b"n\r"),           # Decline restart
                ],
            )
            self.assertEqual(rc2, 0, out2)
            self.assertEqual(
                sorted(os.listdir(dest)),
                ["nautilus_preview_panel.py", "nautilus_terminal.py"],
            )
            self.assertFalse(os.path.islink(os.path.join(dest, "nautilus_terminal.py")))
            self.assertFalse(os.path.islink(os.path.join(dest, "nautilus_preview_panel.py")))

            # 3) Annullamento con 'q' non modifica nulla
            rc3, out3 = _run_in_pty(
                [],
                env,
                [
                    (0.25, b"n"),  # deselect all
                    (0.10, b"q"),  # quit without applying
                ],
            )
            self.assertEqual(rc3, 0, out3)
            self.assertIn("Cancelled", out3)
            self.assertEqual(
                sorted(os.listdir(dest)),
                ["nautilus_preview_panel.py", "nautilus_terminal.py"],
            )

            # 4) Scorciatoia 'a' (All) e 'c' (Core) funzionano correttamente
            rc4, out4 = _run_in_pty(
                [],
                env,
                [
                    (0.25, b"a"),   # select all 13
                    (0.10, b"c"),   # back to 12 core
                    (0.10, b"\r"),  # Apply
                    (0.30, b"n\r"), # Decline restart
                ],
            )
            self.assertEqual(rc4, 0, out4)
            self.assertEqual(len(os.listdir(dest)), 12)
            self.assertNotIn("nautilus_git_column.py", os.listdir(dest))


if __name__ == "__main__":
    unittest.main()
