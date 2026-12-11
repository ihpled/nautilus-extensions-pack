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

            # Non-TTY senza argomenti installa le 13 core
            res = subprocess.run(
                [INSTALL_SH],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                env=env,
                check=True,
            )
            installed = sorted(os.listdir(dest))
            self.assertEqual(len(installed), 13)
            self.assertIn("nautilus_checksums.py", installed)
            self.assertNotIn("nautilus_git_column.py", installed)
            self.assertNotIn("nautilus_symlink.py", installed)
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
            self.assertIn("symlink         not installed", lst)

            # --all --copy installa tutte le 15 come copie regolari
            subprocess.run(
                [INSTALL_SH, "--all", "--copy"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                env=env,
                check=True,
            )
            self.assertEqual(len(os.listdir(dest)), 15)
            self.assertFalse(os.path.islink(os.path.join(dest, "nautilus_git_column.py")))
            self.assertTrue(os.path.isfile(os.path.join(dest, "nautilus_git_column.py")))
            self.assertTrue(os.path.isfile(os.path.join(dest, "nautilus_symlink.py")))

            # --uninstall rimuove una singola estensione e poi tutte
            subprocess.run(
                [INSTALL_SH, "--uninstall", "git-column"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                env=env,
                check=True,
            )
            self.assertEqual(len(os.listdir(dest)), 14)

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
                    (0.25, b"a"),   # select all 15
                    (0.10, b"c"),   # back to 13 core
                    (0.10, b"\r"),  # Apply
                    (0.30, b"n\r"), # Decline restart
                ],
            )
            self.assertEqual(rc4, 0, out4)
            self.assertEqual(len(os.listdir(dest)), 13)
            self.assertNotIn("nautilus_git_column.py", os.listdir(dest))
            self.assertNotIn("nautilus_symlink.py", os.listdir(dest))

    def test_update_flag_and_interactive_outdated_copy_refresh(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = self._make_env(tmp)
            dest = self._dest_dir(tmp)

            # Installa due estensioni come copie
            subprocess.run(
                [INSTALL_SH, "--copy", "split-view", "terminal"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                env=env,
                check=True,
            )

            # Simula copie obsolete (come dopo un `git pull`)
            split_dst = os.path.join(dest, "nautilus_split_view.py")
            term_dst = os.path.join(dest, "nautilus_terminal.py")
            with open(split_dst, "a", encoding="utf-8") as f:
                f.write("\n# stale\n")
            with open(term_dst, "a", encoding="utf-8") as f:
                f.write("\n# stale\n")

            # --list segnala `(copy, outdated)`
            lst = subprocess.run(
                [INSTALL_SH, "--list"],
                capture_output=True,
                text=True,
                env=env,
                check=True,
            ).stdout
            self.assertIn("split-view      installed (copy, outdated)", lst)
            self.assertIn("terminal        installed (copy, outdated)", lst)

            # --update aggiorna solo le estensioni già installate preservando la modalità copy
            upd = subprocess.run(
                [INSTALL_SH, "--update"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                env=env,
                check=True,
            ).stdout
            self.assertIn("Installed split-view (copy", upd)
            self.assertIn("Installed terminal (copy", upd)
            self.assertEqual(len(os.listdir(dest)), 2)

            # Un secondo --update non riscrive nulla
            upd2 = subprocess.run(
                [INSTALL_SH, "--update"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                env=env,
                check=True,
            ).stdout
            self.assertIn("already up to date", upd2)

            # Anche nel menu interattivo, una copia obsoleta viene aggiornata premendo Enter
            with open(term_dst, "a", encoding="utf-8") as f:
                f.write("\n# stale again\n")
            rc, out = _run_in_pty(
                ["--copy"],
                env,
                [
                    (0.25, b"\r"),    # Enter -> Apply pending update
                    (0.30, b"n\r"),   # Decline restart
                ],
            )
            self.assertEqual(rc, 0, out)
            self.assertIn("Installed terminal (copy", out)
            with open(term_dst, "r", encoding="utf-8") as f:
                self.assertNotIn("# stale again", f.read())


if __name__ == "__main__":
    unittest.main()
