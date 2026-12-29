# Nautilus Terminal — pannello terminale integrato in basso per Nautilus 51,
# sincronizzato bidirezionalmente con la cartella corrente (stile Dolphin),
# con supporto opzionale per staccare la sessione viva (comandi, output e
# processi attivi) in Ghostty o in un altro terminale esterno.
#
# Come funziona (dettagli e limiti nel README):
# - si aggancia a ogni `NautilusWindow` via `Gio.Application.get_default()`;
# - inserisce un `Gtk.Paned` verticale con un `Vte.Terminal` (GTK4 / Vte 3.91):
#   - modalità "content": solo sotto l'area file (a destra della sidebar);
#   - modalità "full": a tutta larghezza sotto anche alla sidebar (stile Dolphin);
#   la modalità si cambia al volo dal pulsante nella barra del terminale o dal menu
#   contestuale del terminale, senza chiudere la shell attiva;
# - parte sempre chiuso (la shell viene avviata solo alla prima apertura con F4 o
#   dal menu contestuale sullo sfondo);
# - ogni sessione gira dietro un micro PTY-proxy staccabile (`--pty-proxy` /
#   `--pty-attach`, stdlib Python puro senza importare GTK) con ring buffer ANSI:
#   il pulsante "Stacca in Ghostty" (o altro terminale esterno) trasferisce la
#   sessione viva con tutta la cronologia visiva a colori e chiude il pannello;
# - sincronizzazione bidirezionale:
#   - Nautilus -> Terminale: segue `active-slot` e `notify::location` di ogni
#     `NautilusWindowSlot`, inviando `cd` solo se la shell è idle (`tcgetpgrp` /
#     `/proc/<pid>/stat`);
#   - Terminale -> Nautilus: ascolta `termprop-changed::vte.cwd` (OSC 7) e aggiorna
#     la scheda attiva con l'azione interna `slot.open-location`.
#
# ATTENZIONE: tipi (`NautilusWindow`, `NautilusWindowSlot`, `NautilusFilesView`),
# proprietà (`location`, `active-slot`), azioni (`slot.open-location`) e gerarchia
# dei widget (`AdwTabOverview` -> `AdwOverlaySplitView` -> `AdwToolbarView` ->
# `AdwTabView`) sono interni a Nautilus 51.1, non API pubblica. Ogni accesso è
# difensivo così eventuali cambi in Nautilus 52+ non causano crash.

import collections
import errno
import fcntl
import json
import os
import pty
import re
import secrets
import selectors
import shlex
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import termios
import time
import tty

DEBUG = bool(os.environ.get("NT_DEBUG"))

# --- micro PTY-proxy staccabile (stdlib pura, nessuna dipendenza GTK) -----------------

PTY_PROXY_REPLAY_MAX_BYTES = 512 * 1024  # 512 KiB di storico ANSI per il replay
PTY_HANDOFF_TIMEOUT_SEC = 10
PTY_MAX_FRAME_BYTES = 4 * 1024 * 1024

MSG_DATA = 1
MSG_RESIZE = 2
MSG_HANDOFF = 3
MSG_SHUTDOWN = 4
MSG_INFO = 5
MSG_ATTACH = 6
MSG_EXIT = 7
MSG_CLEAR_BUFFER = 8

ATTACH_FLAG_REPLAY = 0x01

_FRAME_HEADER = struct.Struct("!BI")
_RESIZE_STRUCT = struct.Struct("!HH")
_ATTACH_STRUCT = struct.Struct("!BHH")
_HANDOFF_STRUCT = struct.Struct("!H")
_EXIT_STRUCT = struct.Struct("!i")

# Terminali esterni supportati in ordine di preferenza per "auto" (Ghostty prioritario)
EXTERNAL_TERMINAL_CANDIDATES = (
    ("ghostty", "ghostty", "Ghostty"),
    ("ptyxis", "ptyxis", "Ptyxis"),
    ("kgx", "kgx", "Console"),
    ("gnome-terminal", "gnome-terminal", "GNOME Terminal"),
    ("kitty", "kitty", "Kitty"),
    ("wezterm", "wezterm", "WezTerm"),
    ("alacritty", "alacritty", "Alacritty"),
    ("konsole", "konsole", "Konsole"),
    ("xfce4-terminal", "xfce4-terminal", "Xfce Terminal"),
    ("xterm", "xterm", "XTerm"),
)

_TERMINAL_KIND_BY_EXE = {exe: (kind, label) for exe, kind, label in EXTERNAL_TERMINAL_CANDIDATES}

# Sequenze di query VT che durante il replay causerebbero risposte spurie verso la shell
_REPLAY_QUERY_RE = re.compile(
    rb"\x1b\[[?]?[0-9;]*n"  # DSR / CPR (es. \x1b[6n)
    rb"|\x1b\[[>=]?[0-9;]*c"  # DA1 / DA2 / DA3
    rb"|\x1b\[>[0-9;]*q"  # XTVERSION
    rb"|\x1b\[[?]?[0-9;]*\$p"  # DECRQM
    rb"|\x1b\[(?:14|16|18|19|20|21)(?:;[0-9]*)?t"  # XTWINOPS query dimensioni/titolo
    rb"|\x1b\[\?u"  # Kitty keyboard query
    rb"|\x1b\][0-9]+;[^\x07\x1b]*\?(?:\x07|\x1b\\)"  # OSC color/clipboard/font query
    rb"|\x1bP[+$]q[^\x1b]*\x1b\\"  # DCS DECRQSS / XTGETTCAP
)


def _proxy_log(*args):
    if DEBUG:
        print("[nautilus-terminal:proxy]", *args, file=sys.stderr, flush=True)


def resolve_python_executable(which_fn=shutil.which):
    """Restituisce un interprete python3 eseguibile (in nautilus-python `sys.executable`
    è `/usr/bin/nautilus`, non Python)."""
    exe = sys.executable or ""
    base = os.path.basename(exe)
    if exe and base.startswith("python") and os.path.isfile(exe) and os.access(exe, os.X_OK):
        return exe
    return which_fn("python3") or "/usr/bin/python3"


def is_pid_foreground(pid):
    """True se `pid` appartiene al gruppo di processi in foreground sul proprio terminale
    di controllo (via `/proc/<pid>/stat`: `pgrp == tpgid`)."""
    if not pid or pid <= 0:
        return False
    try:
        with open(f"/proc/{int(pid)}/stat", "r", encoding="utf-8", errors="replace") as f:
            data = f.read()
        rparen = data.rfind(")")
        if rparen < 0:
            return False
        fields = data[rparen + 2:].split()
        if len(fields) < 6:
            return False
        pgrp = int(fields[2])
        tpgid = int(fields[5])
        return tpgid > 0 and pgrp == tpgid
    except (OSError, ValueError):
        return False


def detect_external_terminal(preferred="auto", which_fn=shutil.which):
    """Individua il terminale esterno da usare per staccare la sessione.
    Restituisce `(bin_path, kind, display_name)` oppure `(None, None, None)`."""
    pref = (preferred or "auto").strip() if isinstance(preferred, str) else "auto"
    if pref and pref.lower() != "auto":
        found = None
        if os.path.sep in pref:
            expanded = os.path.expanduser(pref)
            if os.path.isfile(expanded) and os.access(expanded, os.X_OK):
                found = expanded
        else:
            found = which_fn(pref)
        if found:
            base = os.path.basename(found).lower()
            kind, label = _TERMINAL_KIND_BY_EXE.get(base, (base, os.path.basename(found)))
            return found, kind, label
        return None, None, None

    for exe, kind, label in EXTERNAL_TERMINAL_CANDIDATES:
        found = which_fn(exe)
        if found:
            return found, kind, label
    return None, None, None


def build_external_terminal_argv(term_bin, kind, inner_argv, cwd=None):
    """Costruisce la riga di comando per lanciare `inner_argv` dentro il terminale esterno."""
    inner = list(inner_argv)
    if kind == "ghostty":
        res = [term_bin]
        if cwd:
            res.append(f"--working-directory={cwd}")
        res.append("-e")
        res.extend(inner)
        return res
    if kind in ("ptyxis", "kgx", "gnome-terminal"):
        res = [term_bin]
        if cwd:
            res.append(f"--working-directory={cwd}")
        res.append("--")
        res.extend(inner)
        return res
    if kind == "kitty":
        res = [term_bin]
        if cwd:
            res.extend(["--directory", cwd])
        res.extend(inner)
        return res
    if kind == "wezterm":
        res = [term_bin, "start"]
        if cwd:
            res.extend(["--cwd", cwd])
        res.append("--")
        res.extend(inner)
        return res
    if kind == "alacritty":
        res = [term_bin]
        if cwd:
            res.extend(["--working-directory", cwd])
        res.append("-e")
        res.extend(inner)
        return res
    if kind == "konsole":
        res = [term_bin]
        if cwd:
            res.extend(["--workdir", cwd])
        res.append("-e")
        res.extend(inner)
        return res
    if kind == "xfce4-terminal":
        res = [term_bin]
        if cwd:
            res.extend(["--working-directory", cwd])
        res.extend(["-x", *inner])
        return res
    return [term_bin, "-e", *inner]


class ReplayRingBuffer:
    """Ring buffer di byte raw del PTY con taglio pulito su confine riga/UTF-8."""

    def __init__(self, max_bytes=PTY_PROXY_REPLAY_MAX_BYTES):
        self.max_bytes = max(1024, int(max_bytes))
        self._chunks = collections.deque()
        self._total = 0
        self.wrapped = False

    def append(self, data):
        if not data:
            return
        if len(data) >= self.max_bytes:
            self._chunks.clear()
            self._chunks.append(data[-self.max_bytes:])
            self._total = self.max_bytes
            self.wrapped = True
            return
        self._chunks.append(data)
        self._total += len(data)
        while self._total > self.max_bytes and self._chunks:
            head = self._chunks[0]
            excess = self._total - self.max_bytes
            if len(head) <= excess:
                self._chunks.popleft()
                self._total -= len(head)
            else:
                self._chunks[0] = head[excess:]
                self._total -= excess
            self.wrapped = True

    def clear(self):
        self._chunks.clear()
        self._total = 0
        self.wrapped = False

    def raw_bytes(self):
        return b"".join(self._chunks)

    def snapshot(self):
        data = b"".join(self._chunks)
        if not data:
            return b""
        if self.wrapped:
            # Salta eventuali byte di continuazione UTF-8 troncati all'inizio
            i = 0
            n = len(data)
            while i < n and (data[i] & 0xC0) == 0x80:
                i += 1
            if i:
                data = data[i:]
            # Se c'è un newline nei primi 4 KiB, parti da una riga integra (evita CSI a metà)
            nl = data.find(b"\n", 0, 4096)
            if nl >= 0 and nl + 1 < len(data):
                data = data[nl + 1:]
        return data


def sanitize_replay_bytes(data):
    """Pulisce il buffer di replay per il terminale esterno:
    - taglia lo storico precedente all'ultimo `\\x1b[3J` (clear scrollback) se fuori
      dallo schermo alternativo;
    - rimuove sequenze di query VT che indurrebbero risposte spurie verso la shell."""
    if not data:
        return b""
    in_alt = data.rfind(b"\x1b[?1049h") > data.rfind(b"\x1b[?1049l")
    if not in_alt:
        clear_idx = data.rfind(b"\x1b[3J")
        if clear_idx >= 0:
            data = data[clear_idx + 4:]
    return _REPLAY_QUERY_RE.sub(b"", data)


def pack_frame(msg_type, payload=b""):
    return _FRAME_HEADER.pack(msg_type, len(payload)) + payload


class FrameReader:
    """Parser incrementale di frame binari `[type:1][len:4][payload:len]`."""

    def __init__(self, max_frame_bytes=PTY_MAX_FRAME_BYTES):
        self._buf = bytearray()
        self.max_frame_bytes = max_frame_bytes

    def feed(self, chunk):
        if chunk:
            self._buf.extend(chunk)
        frames = []
        while len(self._buf) >= _FRAME_HEADER.size:
            msg_type, length = _FRAME_HEADER.unpack_from(self._buf, 0)
            if length > self.max_frame_bytes:
                raise ValueError(f"frame too large: {length}")
            total = _FRAME_HEADER.size + length
            if len(self._buf) < total:
                break
            payload = bytes(self._buf[_FRAME_HEADER.size:total])
            del self._buf[:total]
            frames.append((msg_type, payload))
        return frames


def send_proxy_control(sock_path, msg_type, payload=b"", timeout=1.5):
    """Invia un singolo frame di controllo al PTY-proxy e attende la risposta."""
    if not sock_path:
        return None
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        s.settimeout(timeout)
        s.connect(sock_path)
        s.sendall(pack_frame(msg_type, payload))
        reader = FrameReader()
        while True:
            chunk = s.recv(4096)
            if not chunk:
                return None
            frames = reader.feed(chunk)
            if frames:
                return frames[0]
    except (OSError, ValueError):
        return None
    finally:
        try:
            s.close()
        except OSError:
            pass


def _set_pty_winsize(fd, rows, cols):
    rows = max(1, min(65535, int(rows)))
    cols = max(1, min(65535, int(cols)))
    try:
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
    except OSError:
        pass


def _get_tty_winsize(fd):
    try:
        packed = fcntl.ioctl(fd, termios.TIOCGWINSZ, b"\x00" * 8)
        rows, cols, _, _ = struct.unpack("HHHH", packed)
        if rows > 0 and cols > 0:
            return rows, cols
    except OSError:
        pass
    return 24, 80


def _write_all_fd(fd, data):
    view = memoryview(data)
    written = 0
    total = len(view)
    while written < total:
        try:
            n = os.write(fd, view[written:])
            if n <= 0:
                break
            written += n
        except InterruptedError:
            continue
        except BlockingIOError:
            time.sleep(0.002)


def _flush_sock_best_effort(sock, buf, timeout=0.4):
    if not buf:
        return
    deadline = time.monotonic() + timeout
    sel = selectors.DefaultSelector()
    try:
        sel.register(sock, selectors.EVENT_WRITE)
        while buf and time.monotonic() < deadline:
            rem = max(0.01, deadline - time.monotonic())
            events = sel.select(rem)
            if not events:
                break
            try:
                n = sock.send(buf)
                if n <= 0:
                    break
                del buf[:n]
            except BlockingIOError:
                continue
            except OSError:
                break
    except Exception:
        pass
    finally:
        sel.close()


def _run_pty_proxy(sock_path):
    """Avvia il micro PTY-proxy come daemon indipendente (double-fork, zero zombie).
    Legge la specifica JSON da stdin e scrive una riga JSON di stato su stdout."""
    raw_spec = sys.stdin.buffer.read()
    try:
        spec = json.loads(raw_spec.decode("utf-8"))
    except Exception as e:
        sys.stdout.write(json.dumps({"ok": False, "error": f"invalid spec: {e}"}) + "\n")
        sys.stdout.flush()
        return 1

    # Doppio fork: il processo padre esce subito così il daemon è adottato da PID 1
    # (nessun processo zombie in Nautilus dopo lo stacco in Ghostty).
    try:
        pid = os.fork()
    except OSError as e:
        sys.stdout.write(json.dumps({"ok": False, "error": f"fork failed: {e}"}) + "\n")
        sys.stdout.flush()
        return 1
    if pid > 0:
        os._exit(0)

    # Da qui siamo nel daemon vero e proprio
    ready_fd = os.dup(1)
    try:
        devnull = os.open(os.devnull, os.O_RDWR)
        os.dup2(devnull, 0)
        os.dup2(devnull, 1)
        if not DEBUG:
            os.dup2(devnull, 2)
        if devnull > 2:
            os.close(devnull)
    except OSError:
        pass

    def _report_ready(payload):
        nonlocal ready_fd
        if ready_fd is None:
            return
        try:
            _write_all_fd(ready_fd, (json.dumps(payload) + "\n").encode("utf-8"))
        except OSError:
            pass
        try:
            os.close(ready_fd)
        except OSError:
            pass
        ready_fd = None

    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    signal.signal(signal.SIGPIPE, signal.SIG_IGN)

    sig_r, sig_w = os.pipe()
    os.set_blocking(sig_r, False)
    os.set_blocking(sig_w, False)

    def _on_term_sig(_signum, _frame):
        try:
            os.write(sig_w, b"x")
        except OSError:
            pass

    signal.signal(signal.SIGTERM, _on_term_sig)
    signal.signal(signal.SIGINT, _on_term_sig)

    argv = spec.get("argv") or ["/bin/sh"]
    cwd = spec.get("cwd") or os.path.expanduser("~")
    env = spec.get("env")
    rows = max(2, int(spec.get("rows") or 24))
    cols = max(2, int(spec.get("cols") or 80))
    cleanup_dirs = [d for d in (spec.get("cleanup_dirs") or []) if isinstance(d, str) and d]

    server = None
    master_fd = None
    shell_proc = None
    sel = selectors.DefaultSelector()
    ring = ReplayRingBuffer(PTY_PROXY_REPLAY_MAX_BYTES)
    active_client = None
    active_reader = None
    active_outbuf = bytearray()
    pty_outbuf = bytearray()
    pending_clients = {}  # fd -> (sock, FrameReader)
    state = "initial"  # "initial" -> "attached" <-> "handoff"
    handoff_deadline = time.monotonic() + PTY_HANDOFF_TIMEOUT_SEC

    def _update_interest(fileobj, want_write):
        events = selectors.EVENT_READ | (selectors.EVENT_WRITE if want_write else 0)
        try:
            sel.modify(fileobj, events)
        except (KeyError, ValueError):
            pass

    def _close_active_client(flush=False):
        nonlocal active_client, active_reader, active_outbuf
        if active_client is None:
            return
        sock = active_client
        buf = active_outbuf
        active_client = None
        active_reader = None
        active_outbuf = bytearray()
        try:
            sel.unregister(sock)
        except (KeyError, ValueError):
            pass
        if flush and buf:
            _flush_sock_best_effort(sock, buf, timeout=0.4)
        try:
            sock.close()
        except OSError:
            pass

    def _close_pending(fd):
        entry = pending_clients.pop(fd, None)
        if entry is None:
            return
        sock, _ = entry
        try:
            sel.unregister(sock)
        except (KeyError, ValueError):
            pass
        try:
            sock.close()
        except OSError:
            pass

    def _enqueue_active(frame_bytes):
        if active_client is None or not frame_bytes:
            return
        active_outbuf.extend(frame_bytes)
        _update_interest(active_client, True)

    def _send_sigwinch():
        if master_fd is None or shell_proc is None:
            return
        try:
            fg_pgrp = os.tcgetpgrp(master_fd)
            if fg_pgrp > 0:
                os.killpg(fg_pgrp, signal.SIGWINCH)
                return
        except OSError:
            pass
        try:
            os.killpg(os.getpgid(shell_proc.pid), signal.SIGWINCH)
        except OSError:
            try:
                os.kill(shell_proc.pid, signal.SIGWINCH)
            except OSError:
                pass

    try:
        parent = os.path.dirname(sock_path)
        if parent:
            os.makedirs(parent, mode=0o700, exist_ok=True)
        try:
            os.unlink(sock_path)
        except FileNotFoundError:
            pass

        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(sock_path)
        os.chmod(sock_path, 0o600)
        server.listen(8)
        server.setblocking(False)

        master_fd, slave_fd = pty.openpty()
        _set_pty_winsize(slave_fd, rows, cols)

        def _attach_ctty():
            fcntl.ioctl(0, termios.TIOCSCTTY, 0)

        try:
            shell_proc = subprocess.Popen(
                argv,
                cwd=cwd if os.path.isdir(cwd) else os.path.expanduser("~"),
                env=env,
                stdin=slave_fd,
                stdout=slave_fd,
                stderr=slave_fd,
                start_new_session=True,
                preexec_fn=_attach_ctty,
                close_fds=True,
            )
        finally:
            os.close(slave_fd)

        os.set_blocking(master_fd, False)
        sel.register(sig_r, selectors.EVENT_READ)
        sel.register(server, selectors.EVENT_READ)
        sel.register(master_fd, selectors.EVENT_READ)

        _report_ready({"ok": True, "shell_pid": shell_proc.pid, "proxy_pid": os.getpid()})
        _proxy_log("avviato shell_pid=", shell_proc.pid, "sock=", sock_path)

        running = True
        exit_code = None

        while running:
            now = time.monotonic()
            timeout = 0.25
            if state in ("initial", "handoff") and handoff_deadline is not None:
                rem = handoff_deadline - now
                if rem <= 0:
                    _proxy_log("timeout scaduto in stato", state)
                    break
                timeout = min(timeout, max(0.02, rem))

            try:
                events = sel.select(timeout)
            except InterruptedError:
                continue

            for key, mask in events:
                fo = key.fileobj

                if fo == sig_r:
                    try:
                        os.read(sig_r, 64)
                    except OSError:
                        pass
                    running = False
                    break

                if fo is server:
                    while True:
                        try:
                            conn, _ = server.accept()
                        except BlockingIOError:
                            break
                        except OSError:
                            break
                        conn.setblocking(False)
                        pending_clients[conn.fileno()] = (conn, FrameReader())
                        sel.register(conn, selectors.EVENT_READ)
                    continue

                if fo == master_fd:
                    if mask & selectors.EVENT_READ:
                        eof = False
                        while True:
                            try:
                                chunk = os.read(master_fd, 65536)
                            except BlockingIOError:
                                break
                            except OSError as e:
                                if e.errno == errno.EIO:
                                    eof = True
                                    break
                                eof = True
                                break
                            if not chunk:
                                eof = True
                                break
                            ring.append(chunk)
                            if active_client is not None:
                                _enqueue_active(pack_frame(MSG_DATA, chunk))
                        if eof:
                            rc = shell_proc.poll()
                            if rc is None:
                                try:
                                    rc = shell_proc.wait(timeout=0.3)
                                except subprocess.TimeoutExpired:
                                    rc = 0
                            exit_code = int(rc if rc is not None else 0)
                            if active_client is not None:
                                _enqueue_active(pack_frame(MSG_EXIT, _EXIT_STRUCT.pack(exit_code)))
                                _close_active_client(flush=True)
                            running = False
                            break

                    if running and (mask & selectors.EVENT_WRITE) and pty_outbuf:
                        try:
                            n = os.write(master_fd, pty_outbuf)
                            if n > 0:
                                del pty_outbuf[:n]
                        except BlockingIOError:
                            pass
                        except OSError:
                            pty_outbuf.clear()
                        if not pty_outbuf:
                            _update_interest(master_fd, False)
                    continue

                if active_client is not None and fo is active_client:
                    if mask & selectors.EVENT_WRITE and active_outbuf:
                        try:
                            n = active_client.send(active_outbuf)
                            if n > 0:
                                del active_outbuf[:n]
                        except BlockingIOError:
                            pass
                        except OSError:
                            _close_active_client(flush=False)
                            if state == "attached":
                                running = False
                                break
                            continue
                        if active_client is not None and not active_outbuf:
                            _update_interest(active_client, False)

                    if active_client is not None and (mask & selectors.EVENT_READ):
                        disconnected = False
                        try:
                            data = active_client.recv(16384)
                            if not data:
                                disconnected = True
                            else:
                                for msg_type, payload in active_reader.feed(data):
                                    if msg_type == MSG_DATA and payload:
                                        pty_outbuf.extend(payload)
                                        _update_interest(master_fd, True)
                                    elif msg_type == MSG_RESIZE and len(payload) == _RESIZE_STRUCT.size:
                                        r, c = _RESIZE_STRUCT.unpack(payload)
                                        _set_pty_winsize(master_fd, r, c)
                        except BlockingIOError:
                            pass
                        except (OSError, ValueError):
                            disconnected = True

                        if disconnected:
                            _close_active_client(flush=False)
                            if state == "attached":
                                _proxy_log("client disconnesso in stato attached -> shutdown")
                                running = False
                                break
                    continue

                # Connessione in attesa di identificazione (MSG_ATTACH o controllo)
                fd = fo.fileno() if hasattr(fo, "fileno") else fo
                if fd in pending_clients:
                    conn, reader = pending_clients[fd]
                    try:
                        data = conn.recv(4096)
                    except BlockingIOError:
                        continue
                    except OSError:
                        _close_pending(fd)
                        continue
                    if not data:
                        _close_pending(fd)
                        continue
                    try:
                        frames = reader.feed(data)
                    except ValueError:
                        _close_pending(fd)
                        continue
                    if not frames:
                        continue

                    msg_type, payload = frames[0]
                    if msg_type == MSG_ATTACH and len(payload) == _ATTACH_STRUCT.size:
                        flags, r, c = _ATTACH_STRUCT.unpack(payload)
                        pending_clients.pop(fd, None)
                        prev_state = state
                        if active_client is not None:
                            _close_active_client(flush=False)
                        active_client = conn
                        active_reader = reader
                        active_outbuf = bytearray()
                        state = "attached"
                        handoff_deadline = None

                        if prev_state == "initial":
                            # Consegna eventuali byte prodotti dalla shell prima del primo attach
                            early = ring.raw_bytes()
                            if early:
                                _enqueue_active(pack_frame(MSG_DATA, early))
                        elif flags & ATTACH_FLAG_REPLAY:
                            replay = sanitize_replay_bytes(ring.snapshot())
                            if replay:
                                _enqueue_active(pack_frame(MSG_DATA, replay))

                        if r > 0 and c > 0:
                            _set_pty_winsize(master_fd, r, c)
                        if prev_state != "initial" and (flags & ATTACH_FLAG_REPLAY):
                            _send_sigwinch()

                        # Elabora eventuali frame già arrivati nello stesso pacchetto
                        for extra_type, extra_payload in frames[1:]:
                            if extra_type == MSG_DATA and extra_payload:
                                pty_outbuf.extend(extra_payload)
                                _update_interest(master_fd, True)
                            elif extra_type == MSG_RESIZE and len(extra_payload) == _RESIZE_STRUCT.size:
                                er, ec = _RESIZE_STRUCT.unpack(extra_payload)
                                _set_pty_winsize(master_fd, er, ec)

                    elif msg_type == MSG_HANDOFF:
                        tsec = PTY_HANDOFF_TIMEOUT_SEC
                        if len(payload) == _HANDOFF_STRUCT.size:
                            tsec = max(2, min(60, _HANDOFF_STRUCT.unpack(payload)[0]))
                        state = "handoff"
                        handoff_deadline = time.monotonic() + tsec
                        _close_active_client(flush=False)
                        reply = bytearray(pack_frame(MSG_HANDOFF, b"ok"))
                        _flush_sock_best_effort(conn, reply, timeout=0.3)
                        _close_pending(fd)

                    elif msg_type == MSG_CLEAR_BUFFER:
                        ring.clear()
                        reply = bytearray(pack_frame(MSG_CLEAR_BUFFER, b"ok"))
                        _flush_sock_best_effort(conn, reply, timeout=0.3)
                        _close_pending(fd)

                    elif msg_type == MSG_INFO:
                        info = json.dumps(
                            {
                                "shell_pid": shell_proc.pid,
                                "proxy_pid": os.getpid(),
                                "state": state,
                            }
                        ).encode("utf-8")
                        reply = bytearray(pack_frame(MSG_INFO, info))
                        _flush_sock_best_effort(conn, reply, timeout=0.3)
                        _close_pending(fd)

                    elif msg_type == MSG_SHUTDOWN:
                        reply = bytearray(pack_frame(MSG_SHUTDOWN, b"ok"))
                        _flush_sock_best_effort(conn, reply, timeout=0.3)
                        _close_pending(fd)
                        running = False
                        break

                    else:
                        _close_pending(fd)

            if running and shell_proc.poll() is not None:
                # Drena eventuali ultimi byte dal master_fd prima di uscire
                while True:
                    try:
                        chunk = os.read(master_fd, 65536)
                    except OSError:
                        break
                    if not chunk:
                        break
                    ring.append(chunk)
                    if active_client is not None:
                        _enqueue_active(pack_frame(MSG_DATA, chunk))
                exit_code = int(shell_proc.returncode or 0)
                if active_client is not None:
                    _enqueue_active(pack_frame(MSG_EXIT, _EXIT_STRUCT.pack(exit_code)))
                    _close_active_client(flush=True)
                break

    except Exception as e:
        _report_ready({"ok": False, "error": repr(e)})
        _proxy_log("errore fatale:", repr(e))
        return 1
    finally:
        _report_ready({"ok": False, "error": "aborted"})
        _close_active_client(flush=False)
        for fd in list(pending_clients.keys()):
            _close_pending(fd)
        if server is not None:
            try:
                sel.unregister(server)
            except Exception:
                pass
            try:
                server.close()
            except OSError:
                pass
        if master_fd is not None:
            try:
                sel.unregister(master_fd)
            except Exception:
                pass
            try:
                os.close(master_fd)
            except OSError:
                pass
        sel.close()
        for pfd in (sig_r, sig_w):
            try:
                os.close(pfd)
            except OSError:
                pass
        if shell_proc is not None and shell_proc.poll() is None:
            try:
                os.killpg(os.getpgid(shell_proc.pid), signal.SIGHUP)
            except OSError:
                try:
                    os.kill(shell_proc.pid, signal.SIGHUP)
                except OSError:
                    pass
            try:
                shell_proc.wait(timeout=0.3)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(os.getpgid(shell_proc.pid), signal.SIGTERM)
                except OSError:
                    try:
                        shell_proc.terminate()
                    except OSError:
                        pass
                try:
                    shell_proc.wait(timeout=0.2)
                except subprocess.TimeoutExpired:
                    pass
        try:
            os.unlink(sock_path)
        except OSError:
            pass
        for d in cleanup_dirs:
            shutil.rmtree(d, ignore_errors=True)
        _proxy_log("terminato sock=", sock_path)

    return 0


def _run_pty_attach(sock_path, want_replay=True):
    """Client terminale leggero che collega stdin/stdout al PTY-proxy (usato sia dentro
    VTE che dentro Ghostty/terminale esterno dopo lo stacco)."""
    signal.signal(signal.SIGPIPE, signal.SIG_IGN)

    winch_r, winch_w = os.pipe()
    os.set_blocking(winch_r, False)
    os.set_blocking(winch_w, False)
    stop_flag = [False]

    def _on_winch(_signum, _frame):
        try:
            os.write(winch_w, b"w")
        except OSError:
            pass

    def _on_stop(_signum, _frame):
        stop_flag[0] = True
        try:
            os.write(winch_w, b"q")
        except OSError:
            pass

    signal.signal(signal.SIGWINCH, _on_winch)
    signal.signal(signal.SIGTERM, _on_stop)
    signal.signal(signal.SIGHUP, _on_stop)

    # Attende brevemente che il proxy crei il socket all'avvio
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    connected = False
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline and not stop_flag[0]:
        try:
            sock.connect(sock_path)
            connected = True
            break
        except (FileNotFoundError, ConnectionRefusedError):
            time.sleep(0.01)
        except OSError:
            break

    if not connected:
        try:
            sock.close()
        except OSError:
            pass
        for pfd in (winch_r, winch_w):
            try:
                os.close(pfd)
            except OSError:
                pass
        return 1

    stdin_fd = sys.stdin.fileno()
    stdout_fd = sys.stdout.fileno()
    is_tty = os.isatty(stdin_fd)
    old_termios = None
    exit_code = 0
    sel = selectors.DefaultSelector()

    try:
        if is_tty:
            old_termios = termios.tcgetattr(stdin_fd)
            tty.setraw(stdin_fd)

        rows, cols = _get_tty_winsize(stdin_fd if is_tty else stdout_fd)
        flags = ATTACH_FLAG_REPLAY if want_replay else 0
        sock.sendall(pack_frame(MSG_ATTACH, _ATTACH_STRUCT.pack(flags, rows, cols)))
        sock.setblocking(False)
        os.set_blocking(stdin_fd, False)

        sel.register(sock, selectors.EVENT_READ)
        sel.register(stdin_fd, selectors.EVENT_READ)
        sel.register(winch_r, selectors.EVENT_READ)

        reader = FrameReader()
        sock_outbuf = bytearray()

        def _send_sock(frame_bytes):
            sock_outbuf.extend(frame_bytes)
            try:
                sel.modify(sock, selectors.EVENT_READ | selectors.EVENT_WRITE)
            except (KeyError, ValueError):
                pass

        while not stop_flag[0]:
            try:
                events = sel.select(0.25)
            except InterruptedError:
                continue

            for key, mask in events:
                fo = key.fileobj

                if fo == winch_r:
                    try:
                        os.read(winch_r, 64)
                    except OSError:
                        pass
                    if stop_flag[0]:
                        break
                    r, c = _get_tty_winsize(stdin_fd if is_tty else stdout_fd)
                    _send_sock(pack_frame(MSG_RESIZE, _RESIZE_STRUCT.pack(r, c)))
                    continue

                if fo == stdin_fd:
                    try:
                        chunk = os.read(stdin_fd, 16384)
                    except BlockingIOError:
                        continue
                    except OSError:
                        stop_flag[0] = True
                        break
                    if not chunk:
                        stop_flag[0] = True
                        break
                    _send_sock(pack_frame(MSG_DATA, chunk))
                    continue

                if fo is sock:
                    if (mask & selectors.EVENT_WRITE) and sock_outbuf:
                        try:
                            n = sock.send(sock_outbuf)
                            if n > 0:
                                del sock_outbuf[:n]
                        except BlockingIOError:
                            pass
                        except OSError:
                            stop_flag[0] = True
                            break
                        if not sock_outbuf:
                            try:
                                sel.modify(sock, selectors.EVENT_READ)
                            except (KeyError, ValueError):
                                pass

                    if mask & selectors.EVENT_READ:
                        try:
                            data = sock.recv(65536)
                        except BlockingIOError:
                            continue
                        except OSError:
                            stop_flag[0] = True
                            break
                        if not data:
                            stop_flag[0] = True
                            break
                        try:
                            frames = reader.feed(data)
                        except ValueError:
                            stop_flag[0] = True
                            break
                        for msg_type, payload in frames:
                            if msg_type == MSG_DATA and payload:
                                _write_all_fd(stdout_fd, payload)
                            elif msg_type == MSG_EXIT and len(payload) == _EXIT_STRUCT.size:
                                exit_code = _EXIT_STRUCT.unpack(payload)[0]
                                stop_flag[0] = True
                                break
    finally:
        sel.close()
        try:
            sock.close()
        except OSError:
            pass
        if old_termios is not None:
            try:
                termios.tcsetattr(stdin_fd, termios.TCSAFLUSH, old_termios)
            except OSError:
                pass
        for pfd in (winch_r, winch_w):
            try:
                os.close(pfd)
            except OSError:
                pass

    return exit_code


def _cli_main(argv):
    if not argv:
        return 2
    mode = argv[0]
    if mode == "--pty-proxy" and len(argv) >= 2:
        return _run_pty_proxy(argv[1])
    if mode == "--pty-attach" and len(argv) >= 2:
        want_replay = True
        idx = 1
        if argv[idx] == "--no-replay":
            want_replay = False
            idx += 1
        if idx < len(argv):
            return _run_pty_attach(argv[idx], want_replay=want_replay)
    return 2


if __name__ == "__main__":
    sys.exit(_cli_main(sys.argv[1:]))


import gi  # noqa: E402

gi.require_version("GObject", "2.0")
gi.require_version("Gio", "2.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Pango", "1.0")
gi.require_version("Vte", "3.91")
gi.require_version("Nautilus", "4.1")

from gi.repository import (  # type: ignore  # noqa: E402
    Adw,
    Gdk,
    Gio,
    GLib,
    GObject,
    Gtk,
    Nautilus,
    Pango,
    Vte,
)

CONFIG_DIR = os.path.join(
    os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"),
    "nautilus-terminal",
)
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")

LAYOUT_CONTENT = "content"  # solo sotto l'area file
LAYOUT_FULL = "full"  # a tutta larghezza (anche sotto la sidebar)
VALID_LAYOUTS = (LAYOUT_CONTENT, LAYOUT_FULL)

DEFAULT_HEIGHT = 240
MIN_PANEL_HEIGHT = 100
MIN_FILES_HEIGHT = 140
SCROLLBACK_LINES = 10000
PUSH_ECHO_WINDOW_SEC = 1.5
SILENT_CD_TRIGGER = b"\x1b[24;8~"  # Ctrl+Alt+Shift+F12 (sequenza privata di sincronizzazione)
SILENT_CD_SUPPORTED_SHELLS = ("bash", "zsh", "fish")

# Flag PCRE2 per Vte.Regex (VTE 3.91)
PCRE2_CASELESS = 0x00000008
PCRE2_MULTILINE = 0x00000400
VTE_REGEX_FLAGS_BASE = getattr(Vte, "REGEX_FLAGS_DEFAULT", 0x40180000) | PCRE2_MULTILINE

# Regex URL per Vte.Regex.new_for_match (O(N), supporta parentesi bilanciate ed esclude punteggiatura finale)
URL_MATCH_PATTERN = (
    r"\b(?:https?|ftp|file)://"
    r"(?:[^\s<>\"'`()\[\]{}\x00-\x1f]+|(?=[(\[{]))"
    r"(?:(?:\([^\s<>\"'`()\x00-\x1f]*\)|\[[^\s<>\"'`\[\]\x00-\x1f]*\]|\{[^\s<>\"'`{}\x00-\x1f]*\})"
    r"[^\s<>\"'`()\[\]{}\x00-\x1f]*)*"
    r"(?<![.,;:!?'\"`>])"
)
_URL_TRAILING_ALWAYS = ".,;:!?'\"`>"
_URL_CLOSING_PAIRS = {")": "(", "]": "[", "}": "{"}

# Palette Adwaita / GNOME Console (dark e light)
PALETTE_DARK = (
    "#1e1e1e",  # background
    "#ffffff",  # foreground
    [
        "#241f31", "#c01c28", "#2ec27e", "#f5c211",
        "#1e78e4", "#9841bb", "#0ab9dc", "#c0bfbc",
        "#5e5c64", "#ed333b", "#57e389", "#f8e45c",
        "#51a1ff", "#c061cb", "#4fd2fd", "#f6f5f4",
    ],
)
PALETTE_LIGHT = (
    "#ffffff",  # background
    "#1e1e1e",  # foreground
    [
        "#241f31", "#c01c28", "#26a269", "#a2734c",
        "#12488b", "#a347ba", "#2aa1b3", "#5e5c64",
        "#77767b", "#e01b24", "#2ec27e", "#e5a50a",
        "#3584e4", "#c061cb", "#33c7de", "#9a9996",
    ],
)

PANEL_CSS = """
.nt-panel {
    border-top: 1px solid alpha(currentColor, 0.14);
}
.nt-header {
    padding: 2px 6px 2px 10px;
    min-height: 28px;
    border-bottom: 1px solid alpha(currentColor, 0.08);
}
.nt-header button {
    min-height: 24px;
    min-width: 24px;
    padding: 2px 4px;
}
.nt-path-label {
    font-size: 0.85em;
}
.nt-terminal-wrap {
    padding: 4px 0 0 6px;
}
.nt-tab {
    border-radius: 6px;
    padding: 0 2px;
    background-color: alpha(currentColor, 0.05);
}
.nt-tab.nt-tab-active {
    background-color: alpha(@accent_bg_color, 0.18);
}
.nt-tab-btn {
    min-height: 22px;
    min-width: 0;
    padding: 1px 6px;
    font-size: 0.84em;
}
.nt-tab.nt-tab-active .nt-tab-btn {
    font-weight: 600;
}
.nt-tab-close {
    min-height: 18px;
    min-width: 18px;
    padding: 0 2px;
    opacity: 0.65;
}
.nt-tab-close:hover {
    opacity: 1.0;
}
.nt-search-bar {
    padding: 3px 6px 3px 10px;
    border-bottom: 1px solid alpha(currentColor, 0.08);
}
.nt-search-bar entry {
    min-height: 26px;
    font-size: 0.9em;
}
.nt-search-bar button,
.nt-search-bar togglebutton {
    min-height: 24px;
    min-width: 24px;
    padding: 1px 6px;
    font-size: 0.85em;
}
"""


TRANSLATIONS = {
    "en": {
        "terminal": "Terminal",
        "close_tooltip": "Close terminal (F4)",
        "copy": "Copy",
        "paste": "Paste",
        "select_all": "Select All",
        "clear": "Clear",
        "limit_content": "Restrict under file view",
        "expand_full": "Expand to full width",
        "close_terminal": "Close Terminal",
        "menu_show": "Terminal Panel",
        "menu_hide": "Terminal Panel",
        "menu_tip": "Show or hide the embedded terminal panel (F4)",
        "pin_folder_tip": "Always show in this folder and subfolders",
        "unpin_folder_tip": "Auto-open enabled for “{name}” (click to disable)",
        "smart_copy_paste": "Copy/Paste with Ctrl+C / Ctrl+V",
        "silent_cd": "Hide automatic cd commands",
        "maximize": "Maximize terminal",
        "maximize_tip": "Maximize terminal (Shift+F4)",
        "restore_size": "Restore terminal size",
        "restore_size_tip": "Restore terminal size (Shift+F4)",
        "new_tab": "New Terminal Tab",
        "new_tab_tip": "New terminal tab (Ctrl+Shift+T)",
        "close_tab": "Close Terminal Tab",
        "find": "Find…",
        "search_placeholder": "Find in terminal…",
        "search_match_case": "Match case",
        "search_regex": "Regular expression",
        "search_prev": "Previous match (Enter)",
        "search_next": "Next match (Shift+Enter)",
        "search_close": "Close search (Esc)",
        "open_link": "Open Link",
        "copy_link": "Copy Link",
        "detach_terminal": "Detach to {term}",
        "detach_terminal_tip": "Detach session to {term} (keeps commands and output)",
    },
    "it": {
        "terminal": "Terminale",
        "close_tooltip": "Chiudi terminale (F4)",
        "copy": "Copia",
        "paste": "Incolla",
        "select_all": "Seleziona tutto",
        "clear": "Pulisci",
        "limit_content": "Limita sotto l'area file",
        "expand_full": "Espandi a tutta larghezza",
        "close_terminal": "Chiudi terminale",
        "menu_show": "Pannello terminale",
        "menu_hide": "Pannello terminale",
        "menu_tip": "Apri o chiudi il terminale integrato (F4)",
        "pin_folder_tip": "Mostra sempre in questa cartella e sottocartelle",
        "unpin_folder_tip": "Apertura automatica attiva per «{name}» (clic per disattivare)",
        "smart_copy_paste": "Copia/Incolla con Ctrl+C / Ctrl+V",
        "silent_cd": "Nascondi i comandi cd automatici",
        "maximize": "Massimizza terminale",
        "maximize_tip": "Massimizza terminale (Shift+F4)",
        "restore_size": "Ripristina dimensione terminale",
        "restore_size_tip": "Ripristina dimensione terminale (Shift+F4)",
        "new_tab": "Nuova scheda terminale",
        "new_tab_tip": "Nuova scheda terminale (Ctrl+Shift+T)",
        "close_tab": "Chiudi scheda terminale",
        "find": "Trova…",
        "search_placeholder": "Cerca nel terminale…",
        "search_match_case": "Distingui maiuscole/minuscole",
        "search_regex": "Espressione regolare",
        "search_prev": "Occorrenza precedente (Invio)",
        "search_next": "Occorrenza successiva (Shift+Invio)",
        "search_close": "Chiudi ricerca (Esc)",
        "open_link": "Apri collegamento",
        "copy_link": "Copia collegamento",
        "detach_terminal": "Stacca in {term}",
        "detach_terminal_tip": "Stacca la sessione in {term} (mantiene comandi e output)",
    },
    "fr": {
        "terminal": "Terminal",
        "close_tooltip": "Fermer le terminal (F4)",
        "copy": "Copier",
        "paste": "Coller",
        "select_all": "Tout sélectionner",
        "clear": "Effacer",
        "limit_content": "Limiter sous la zone de fichiers",
        "expand_full": "Étendre sur toute la largeur",
        "close_terminal": "Fermer le terminal",
        "menu_show": "Panneau terminal",
        "menu_hide": "Panneau terminal",
        "menu_tip": "Afficher ou masquer le panneau terminal intégré (F4)",
        "pin_folder_tip": "Toujours afficher dans ce dossier et ses sous-dossiers",
        "unpin_folder_tip": "Ouverture automatique activée pour « {name} » (cliquer pour désactiver)",
        "smart_copy_paste": "Copier/Coller avec Ctrl+C / Ctrl+V",
        "silent_cd": "Masquer les commandes cd automatiques",
        "maximize": "Agrandir le terminal",
        "maximize_tip": "Agrandir le terminal (Maj+F4)",
        "restore_size": "Restaurer la taille du terminal",
        "restore_size_tip": "Restaurer la taille du terminal (Maj+F4)",
        "new_tab": "Nouvel onglet de terminal",
        "new_tab_tip": "Nouvel onglet de terminal (Ctrl+Maj+T)",
        "close_tab": "Fermer l’onglet de terminal",
        "find": "Rechercher…",
        "search_placeholder": "Rechercher dans le terminal…",
        "search_match_case": "Respecter la casse",
        "search_regex": "Expression régulière",
        "search_prev": "Occurrence précédente (Entrée)",
        "search_next": "Occurrence suivante (Maj+Entrée)",
        "search_close": "Fermer la recherche (Échap)",
        "open_link": "Ouvrir le lien",
        "copy_link": "Copier le lien",
        "detach_terminal": "Détacher dans {term}",
        "detach_terminal_tip": "Détacher la session dans {term} (conserve commandes et sorties)",
    },
    "de": {
        "terminal": "Terminal",
        "close_tooltip": "Terminal schließen (F4)",
        "copy": "Kopieren",
        "paste": "Einfügen",
        "select_all": "Alles auswählen",
        "clear": "Leeren",
        "limit_content": "Auf Dateibereich beschränken",
        "expand_full": "Auf volle Breite erweitern",
        "close_terminal": "Terminal schließen",
        "menu_show": "Terminal-Leiste",
        "menu_hide": "Terminal-Leiste",
        "menu_tip": "Integriertes Terminal anzeigen oder ausblenden (F4)",
        "pin_folder_tip": "In diesem Ordner und Unterordnern immer anzeigen",
        "unpin_folder_tip": "Automatisch geöffnet für „{name}“ (Klick zum Deaktivieren)",
        "smart_copy_paste": "Kopieren/Einfügen mit Strg+C / Strg+V",
        "silent_cd": "Automatische cd-Befehle ausblenden",
        "maximize": "Terminal maximieren",
        "maximize_tip": "Terminal maximieren (Umschalt+F4)",
        "restore_size": "Terminalgröße wiederherstellen",
        "restore_size_tip": "Terminalgröße wiederherstellen (Umschalt+F4)",
        "new_tab": "Neuer Terminal-Tab",
        "new_tab_tip": "Neuer Terminal-Tab (Strg+Umschalt+T)",
        "close_tab": "Terminal-Tab schließen",
        "find": "Suchen…",
        "search_placeholder": "Im Terminal suchen…",
        "search_match_case": "Groß-/Kleinschreibung beachten",
        "search_regex": "Regulärer Ausdruck",
        "search_prev": "Vorheriger Treffer (Eingabe)",
        "search_next": "Nächster Treffer (Umschalt+Eingabe)",
        "search_close": "Suche schließen (Esc)",
        "open_link": "Link öffnen",
        "copy_link": "Link kopieren",
        "detach_terminal": "In {term} auslagern",
        "detach_terminal_tip": "Sitzung in {term} auslagern (behält Befehle und Ausgabe)",
    },
    "es": {
        "terminal": "Terminal",
        "close_tooltip": "Cerrar terminal (F4)",
        "copy": "Copiar",
        "paste": "Pegar",
        "select_all": "Seleccionar todo",
        "clear": "Limpiar",
        "limit_content": "Limitar bajo el área de archivos",
        "expand_full": "Expandir a todo el ancho",
        "close_terminal": "Cerrar terminal",
        "menu_show": "Panel de terminal",
        "menu_hide": "Panel de terminal",
        "menu_tip": "Mostrar u ocultar el panel de terminal integrado (F4)",
        "pin_folder_tip": "Mostrar siempre en esta carpeta y subcarpetas",
        "unpin_folder_tip": "Apertura automática activa para «{name}» (clic para desactivar)",
        "smart_copy_paste": "Copiar/Pegar con Ctrl+C / Ctrl+V",
        "silent_cd": "Ocultar comandos cd automáticos",
        "maximize": "Maximizar terminal",
        "maximize_tip": "Maximizar terminal (Mayús+F4)",
        "restore_size": "Restaurar tamaño del terminal",
        "restore_size_tip": "Restaurar tamaño del terminal (Mayús+F4)",
        "new_tab": "Nueva pestaña de terminal",
        "new_tab_tip": "Nueva pestaña de terminal (Ctrl+Mayús+T)",
        "close_tab": "Cerrar pestaña de terminal",
        "find": "Buscar…",
        "search_placeholder": "Buscar en el terminal…",
        "search_match_case": "Coincidir mayúsculas y minúsculas",
        "search_regex": "Expresión regular",
        "search_prev": "Coincidencia anterior (Intro)",
        "search_next": "Coincidencia siguiente (Mayús+Intro)",
        "search_close": "Cerrar búsqueda (Esc)",
        "open_link": "Abrir enlace",
        "copy_link": "Copiar enlace",
        "detach_terminal": "Separar en {term}",
        "detach_terminal_tip": "Separar la sesión en {term} (mantiene comandos y salida)",
    },
}


def detect_language(env=None):
    src = os.environ if env is None else env
    for key in ("LC_ALL", "LC_MESSAGES", "LANGUAGE", "LANG"):
        val = src.get(key, "")
        if not val:
            continue
        for item in val.split(":"):
            code = item.split(".", 1)[0].split("@", 1)[0].split("_", 1)[0].lower()
            if not code:
                continue
            if code in ("c", "posix"):
                return "en"
            if code in TRANSLATIONS:
                return code
        return "en"
    return "en"


LANG = detect_language()


def _(key, lang=None, **kwargs):
    table = TRANSLATIONS.get(lang or LANG, TRANSLATIONS["en"])
    text = table.get(key, TRANSLATIONS["en"].get(key, key))
    return text.format(**kwargs) if kwargs else text


def log(*args):
    if DEBUG:
        print("[nautilus-terminal]", *args, file=sys.stderr, flush=True)


# --- logica pura (testabile senza Nautilus) -------------------------------------------


def local_hostnames():
    """Insieme di nomi host che indicano la macchina locale nelle URI OSC 7."""
    hosts = {None, "", "localhost"}
    try:
        hn = socket.gethostname()
        if hn:
            hosts.add(hn)
            hosts.add(hn.split(".", 1)[0])
    except OSError:
        pass
    try:
        fqdn = socket.getfqdn()
        if fqdn:
            hosts.add(fqdn)
            hosts.add(fqdn.split(".", 1)[0])
    except OSError:
        pass
    return hosts


def norm_path(path):
    """Normalizza un percorso locale per confronti affidabili (risolvendo symlink)."""
    if not path:
        return None
    try:
        return os.path.realpath(path)
    except OSError:
        return os.path.normpath(path)


def local_path_from_term_uri(uri, allowed_hosts=None):
    """Estrae un percorso locale da una URI `file://...` emessa dal terminale (OSC 7).
    Restituisce None se la URI è remota (es. sessione SSH) o non valida."""
    if not uri or not uri.startswith("file://"):
        return None
    try:
        path, host = GLib.filename_from_uri(uri)
    except GLib.Error:
        return None
    if allowed_hosts is None:
        allowed_hosts = local_hostnames()
    if host not in allowed_hosts:
        return None
    return path


def gfile_to_local_path(gfile):
    """Restituisce il percorso locale di un `Gio.File` (inclusi mount GVFS),
    oppure None per posizioni virtuali (cestino, recenti, ricerca…)."""
    if gfile is None:
        return None
    try:
        path = gfile.get_path()
    except Exception:
        return None
    if not path or not os.path.isdir(path):
        return None
    return path


def build_cd_command(path):
    """Comando inviato alla shell per cambiare directory:
    - Ctrl+E + Ctrl+U pulisce silenziosamente eventuale testo non inviato;
    - lo spazio iniziale evita di sporcare la cronologia se HISTCONTROL=ignorespace/ignoreboth;
    - `--` + `shlex.quote` gestisce spazi, virgolette e nomi che iniziano con `-`."""
    return f"\x05\x15 cd -- {shlex.quote(path)}\n".encode("utf-8")


def build_search_pattern(query, use_regex=False):
    """Costruisce il pattern PCRE2 per la ricerca nello scrollback.
    Escapa il testo letterale quando `use_regex=False`; restituisce None se vuoto."""
    if not query:
        return None
    if use_regex:
        return query
    return re.escape(query)


def clean_matched_url(url):
    """Rimuove punteggiatura finale e parentesi non bilanciate da un URL trovato nel terminale."""
    if not url:
        return url
    cleaned = url.strip()
    while cleaned:
        last = cleaned[-1]
        if last in _URL_TRAILING_ALWAYS:
            cleaned = cleaned[:-1]
        elif last in _URL_CLOSING_PAIRS:
            opener = _URL_CLOSING_PAIRS[last]
            if cleaned.count(last) > cleaned.count(opener):
                cleaned = cleaned[:-1]
            else:
                break
        else:
            break
    return cleaned


def compile_vte_search_regex(query, match_case=False, use_regex=False):
    """Compila un `Vte.Regex` per la ricerca. Restituisce `(regex, is_error)`."""
    pattern = build_search_pattern(query, use_regex=use_regex)
    if pattern is None:
        return None, False
    flags = VTE_REGEX_FLAGS_BASE
    if not match_case:
        flags |= PCRE2_CASELESS
    try:
        return Vte.Regex.new_for_search(pattern, -1, flags), False
    except GLib.Error:
        return None, True


def open_url(url):
    """Apre un URL con l'applicazione predefinita del sistema."""
    if not url:
        return False
    try:
        Gio.AppInfo.launch_default_for_uri(url, None)
        return True
    except Exception as e:
        log("impossibile aprire URL:", url, repr(e))
        return False


def format_display_path(path, home=None, lang=None):
    """Formatta un percorso per l'intestazione del pannello sostituendo $HOME con `~`."""
    if not path:
        return _("terminal", lang=lang)
    if home is None:
        home = os.path.expanduser("~")
    if home and (path == home or path.startswith(home + os.sep)):
        return "~" + path[len(home):]
    return path


def format_tab_label(path, home=None, lang=None):
    """Etichetta breve per una linguetta del terminale (nome cartella, `~` o `/`)."""
    if not path:
        return _("terminal", lang=lang)
    if home is None:
        home = os.path.expanduser("~")
    norm = os.path.normpath(path)
    norm_home = os.path.normpath(home) if home else ""
    if norm_home and norm == norm_home:
        return "~"
    if norm == os.sep:
        return "/"
    return os.path.basename(norm) or norm


def clamp_panel_height(desired, total_height):
    """Limita l'altezza del pannello a un intervallo sensato rispetto alla finestra."""
    if total_height <= 0:
        return max(MIN_PANEL_HEIGHT, int(desired))
    max_height = max(MIN_PANEL_HEIGHT, total_height - MIN_FILES_HEIGHT)
    return max(MIN_PANEL_HEIGHT, min(int(desired), max_height))


def match_auto_folder(path, auto_folders):
    """Restituisce il percorso più specifico in `auto_folders` che contiene `path`
    (incluso se coincide), oppure None."""
    target = norm_path(path)
    if not target or not auto_folders:
        return None
    best = None
    for folder in auto_folders:
        nf = norm_path(folder)
        if not nf:
            continue
        if target == nf or nf == os.sep or target.startswith(nf.rstrip(os.sep) + os.sep):
            if best is None or len(nf) > len(best):
                best = nf
    return best


def load_config(path=CONFIG_PATH):
    """Legge la configurazione salvata, con fallback sicuri."""
    cfg = {
        "layout": LAYOUT_CONTENT,
        "height": DEFAULT_HEIGHT,
        "visible": False,
        "auto_folders": [],
        "smart_copy_paste": False,
        "silent_cd": True,
        "external_terminal": "auto",
    }
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            if raw.get("layout") in VALID_LAYOUTS:
                cfg["layout"] = raw["layout"]
            height = raw.get("height")
            if isinstance(height, (int, float)) and height >= MIN_PANEL_HEIGHT:
                cfg["height"] = int(height)
            if isinstance(raw.get("visible"), bool):
                cfg["visible"] = raw["visible"]
            if isinstance(raw.get("smart_copy_paste"), bool):
                cfg["smart_copy_paste"] = raw["smart_copy_paste"]
            if isinstance(raw.get("silent_cd"), bool):
                cfg["silent_cd"] = raw["silent_cd"]
            ext_term = raw.get("external_terminal")
            if isinstance(ext_term, str) and ext_term.strip():
                cfg["external_terminal"] = ext_term.strip()
            raw_folders = raw.get("auto_folders")
            if isinstance(raw_folders, list):
                seen = set()
                folders = []
                for item in raw_folders:
                    if isinstance(item, str) and item.strip():
                        nf = norm_path(item.strip())
                        if nf and nf not in seen:
                            seen.add(nf)
                            folders.append(nf)
                cfg["auto_folders"] = folders
    except (OSError, ValueError):
        pass
    return cfg


def save_config(cfg, path=CONFIG_PATH):
    """Salva la configurazione in modo atomico."""
    try:
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "layout": cfg.get("layout", LAYOUT_CONTENT),
                    "height": int(cfg.get("height", DEFAULT_HEIGHT)),
                    "visible": bool(cfg.get("visible", False)),
                    "auto_folders": list(cfg.get("auto_folders") or []),
                    "smart_copy_paste": bool(cfg.get("smart_copy_paste", False)),
                    "silent_cd": bool(cfg.get("silent_cd", True)),
                    "external_terminal": str(cfg.get("external_terminal") or "auto").strip() or "auto",
                },
                f,
                indent=2,
            )
            f.write("\n")
        os.replace(tmp, path)
    except OSError as e:
        log("impossibile salvare config:", repr(e))


def detect_shell():
    """Shell dell'utente con fallback sicuro."""
    shell = os.environ.get("SHELL")
    if shell and os.path.isfile(shell) and os.access(shell, os.X_OK):
        return shell
    for candidate in ("/bin/bash", "/usr/bin/bash", "/bin/sh"):
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return "/bin/sh"


# --- hook silenzioso per `cd` senza echo in bash / zsh / fish -------------------------

BASH_SILENT_RC = r"""
[ -r /etc/bash.bashrc ] && . /etc/bash.bashrc
[ -r "$HOME/.bashrc" ] && . "$HOME/.bashrc"

if [ "${NAUTILUS_TERMINAL_ORIG_XDG_DATA_DIRS+x}" = "x" ]; then
    if [ -n "$NAUTILUS_TERMINAL_ORIG_XDG_DATA_DIRS" ]; then
        export XDG_DATA_DIRS="$NAUTILUS_TERMINAL_ORIG_XDG_DATA_DIRS"
    else
        unset XDG_DATA_DIRS
    fi
    unset NAUTILUS_TERMINAL_ORIG_XDG_DATA_DIRS
fi

case "$-" in
    *i*)
        __nt_saved_line=""
        __nt_saved_point=0
        __nt_pending_restore=0

        __nt_sync_cd() {
            local __nt_dir=""
            __nt_saved_line="$READLINE_LINE"
            __nt_saved_point="$READLINE_POINT"
            __nt_pending_restore=1
            READLINE_LINE=""
            READLINE_POINT=0
            if [ -r "$NAUTILUS_TERMINAL_CD_FILE" ]; then
                IFS= read -r __nt_dir < "$NAUTILUS_TERMINAL_CD_FILE" || true
                if [ -n "$__nt_dir" ]; then
                    builtin cd -- "$__nt_dir" 2>/dev/null || true
                fi
            fi
        }

        __nt_restore_line() {
            if [ "$__nt_pending_restore" = "1" ]; then
                __nt_pending_restore=0
                READLINE_LINE="$__nt_saved_line"
                READLINE_POINT="$__nt_saved_point"
                __nt_saved_line=""
            fi
        }

        __nt_prompt_fixup() {
            local __nt_rc=$?
            if [ "$__nt_pending_restore" = "1" ]; then
                printf '\033[1A\033[2K\r'
            fi
            return "$__nt_rc"
        }

        if [[ "$(declare -p PROMPT_COMMAND 2>/dev/null)" == "declare -a"* ]]; then
            PROMPT_COMMAND+=(__nt_prompt_fixup)
        elif [ -n "${PROMPT_COMMAND:-}" ]; then
            PROMPT_COMMAND="${PROMPT_COMMAND}; __nt_prompt_fixup"
        else
            PROMPT_COMMAND="__nt_prompt_fixup"
        fi

        for __nt_km in emacs vi-insert vi-command; do
            bind -m "$__nt_km" -x '"\030\036":__nt_sync_cd' 2>/dev/null || true
            bind -m "$__nt_km" -x '"\030\037":__nt_restore_line' 2>/dev/null || true
            bind -m "$__nt_km" '"\e[24;8~":"\030\036\r\030\037"' 2>/dev/null || true
        done
        unset __nt_km

        if [ -n "${NAUTILUS_TERMINAL_READY_FILE:-}" ]; then
            printf 'bash\n' > "$NAUTILUS_TERMINAL_READY_FILE"
        fi
        ;;
esac
"""

FISH_SILENT_CONF = r"""
if set -q NAUTILUS_TERMINAL_ORIG_XDG_DATA_DIRS
    if test -n "$NAUTILUS_TERMINAL_ORIG_XDG_DATA_DIRS"
        set -gx XDG_DATA_DIRS "$NAUTILUS_TERMINAL_ORIG_XDG_DATA_DIRS"
    else
        set -e XDG_DATA_DIRS
    end
    set -e NAUTILUS_TERMINAL_ORIG_XDG_DATA_DIRS
end

status is-interactive; or return

if set -q NAUTILUS_TERMINAL_CD_FILE
    function __nt_sync_cd
        if test -r "$NAUTILUS_TERMINAL_CD_FILE"
            set -l __nt_dir (string collect < "$NAUTILUS_TERMINAL_CD_FILE")
            set __nt_dir (string trim --right --chars=\n -- "$__nt_dir")
            if test -n "$__nt_dir"
                builtin cd -- "$__nt_dir" 2>/dev/null
                if functions -q __vte_osc7
                    __vte_osc7
                else
                    set -l __nt_host (hostname 2>/dev/null)
                    set -l __nt_enc (string escape --style=url -- "$PWD")
                    printf "\e]7;file://%s%s\a" "$__nt_host" "$__nt_enc"
                end
            end
        end
        commandline -f repaint
    end

    function __nt_install_bindings --on-event fish_prompt
        # Fish 4 usa 'ctrl-alt-shift-f12', Fish 3 usa '\e\[24\;8~'
        bind ctrl-alt-shift-f12 __nt_sync_cd 2>/dev/null
        bind \e\[24\;8~ __nt_sync_cd 2>/dev/null
        for __nt_m in default insert visual
            bind -M $__nt_m ctrl-alt-shift-f12 __nt_sync_cd 2>/dev/null
            bind -M $__nt_m \e\[24\;8~ __nt_sync_cd 2>/dev/null
        end
        if set -q NAUTILUS_TERMINAL_READY_FILE
            echo fish > "$NAUTILUS_TERMINAL_READY_FILE"
        end
        functions -e __nt_install_bindings
    end
end
"""

ZSH_SILENT_ENV = r"""
if [[ -r "${NAUTILUS_TERMINAL_ORIG_ZDOTDIR:-$HOME}/.zshenv" ]]; then
    source "${NAUTILUS_TERMINAL_ORIG_ZDOTDIR:-$HOME}/.zshenv"
fi
"""

ZSH_SILENT_RC = r"""
if [[ -n "${NAUTILUS_TERMINAL_ORIG_ZDOTDIR+x}" ]]; then
    if [[ -n "$NAUTILUS_TERMINAL_ORIG_ZDOTDIR" ]]; then
        export ZDOTDIR="$NAUTILUS_TERMINAL_ORIG_ZDOTDIR"
    else
        unset ZDOTDIR
    fi
    unset NAUTILUS_TERMINAL_ORIG_ZDOTDIR
fi
if [[ -n "${NAUTILUS_TERMINAL_ORIG_XDG_DATA_DIRS+x}" ]]; then
    if [[ -n "$NAUTILUS_TERMINAL_ORIG_XDG_DATA_DIRS" ]]; then
        export XDG_DATA_DIRS="$NAUTILUS_TERMINAL_ORIG_XDG_DATA_DIRS"
    else
        unset XDG_DATA_DIRS
    fi
    unset NAUTILUS_TERMINAL_ORIG_XDG_DATA_DIRS
fi
if [[ -r "${ZDOTDIR:-$HOME}/.zshrc" ]]; then
    source "${ZDOTDIR:-$HOME}/.zshrc"
fi
if [[ -o interactive ]] && [[ -n "${NAUTILUS_TERMINAL_CD_FILE:-}" ]]; then
    __nt_sync_cd() {
        local __nt_dir=""
        if [[ -r "$NAUTILUS_TERMINAL_CD_FILE" ]]; then
            IFS= read -r __nt_dir < "$NAUTILUS_TERMINAL_CD_FILE" || true
            if [[ -n "$__nt_dir" ]]; then
                builtin cd -q -- "$__nt_dir" 2>/dev/null || true
                local __nt_fn
                for __nt_fn in "${precmd_functions[@]}"; do
                    "$__nt_fn" 2>/dev/null || true
                done
                if (( ! ${+functions[__vte_osc7]} )); then
                    printf '\033]7;file://%s%s\007' "${HOST:-}" "$PWD"
                fi
            fi
        fi
        zle reset-prompt
    }
    zle -N __nt_sync_cd
    bindkey -M emacs '\e[24;8~' __nt_sync_cd 2>/dev/null || true
    bindkey -M viins '\e[24;8~' __nt_sync_cd 2>/dev/null || true
    bindkey -M vicmd '\e[24;8~' __nt_sync_cd 2>/dev/null || true
    if [[ -n "${NAUTILUS_TERMINAL_READY_FILE:-}" ]]; then
        print -r -- zsh > "$NAUTILUS_TERMINAL_READY_FILE"
    fi
fi
"""


def _runtime_tmp_base():
    rt = os.environ.get("XDG_RUNTIME_DIR")
    if rt and os.path.isdir(rt) and os.access(rt, os.W_OK):
        return rt
    return tempfile.gettempdir()


def prepare_silent_shell_launch(shell, base_env=None, runtime_base=None):
    """Prepara argv, envv e directory temporanea per la sincronizzazione `cd` silenziosa
    senza modificare i file di configurazione dell'utente.
    Restituisce `(argv, envv, state_dict)` oppure `([shell], None, None)` se la shell
    non è supportata o la creazione dei file fallisce."""
    shell_name = os.path.basename(shell or "")
    if shell_name not in SILENT_CD_SUPPORTED_SHELLS:
        return ([shell], None, None)

    try:
        base = runtime_base or _runtime_tmp_base()
        tmp_dir = tempfile.mkdtemp(prefix="nautilus-terminal-", dir=base)
        os.chmod(tmp_dir, 0o700)
        cd_file = os.path.join(tmp_dir, "target")
        ready_file = os.path.join(tmp_dir, "ready")

        # Installa sempre anche il conf.d di fish (via XDG_DATA_DIRS) così funziona
        # sia se SHELL=fish sia se ~/.bashrc lancia `exec fish`.
        fish_dir = os.path.join(tmp_dir, "fish", "vendor_conf.d")
        os.makedirs(fish_dir, exist_ok=True)
        with open(os.path.join(fish_dir, "nautilus_terminal.fish"), "w", encoding="utf-8") as f:
            f.write(FISH_SILENT_CONF)

        env_map = dict(os.environ if base_env is None else base_env)
        if env_map.get("TERM") in ("", "dumb"):
            env_map.pop("TERM", None)

        orig_xdg_data = env_map.get("XDG_DATA_DIRS", "")
        base_xdg_data = orig_xdg_data or "/usr/local/share:/usr/share"
        env_map["XDG_DATA_DIRS"] = f"{tmp_dir}:{base_xdg_data}"
        env_map["NAUTILUS_TERMINAL_ORIG_XDG_DATA_DIRS"] = orig_xdg_data
        env_map["NAUTILUS_TERMINAL_CD_FILE"] = cd_file
        env_map["NAUTILUS_TERMINAL_READY_FILE"] = ready_file

        if shell_name == "bash":
            rc_path = os.path.join(tmp_dir, "rc.bash")
            with open(rc_path, "w", encoding="utf-8") as f:
                f.write(BASH_SILENT_RC)
            argv = [shell, "--rcfile", rc_path]
        elif shell_name == "zsh":
            zsh_dir = os.path.join(tmp_dir, "zsh")
            os.makedirs(zsh_dir, exist_ok=True)
            with open(os.path.join(zsh_dir, ".zshenv"), "w", encoding="utf-8") as f:
                f.write(ZSH_SILENT_ENV)
            with open(os.path.join(zsh_dir, ".zshrc"), "w", encoding="utf-8") as f:
                f.write(ZSH_SILENT_RC)
            env_map["NAUTILUS_TERMINAL_ORIG_ZDOTDIR"] = env_map.get("ZDOTDIR", "")
            env_map["ZDOTDIR"] = zsh_dir
            argv = [shell]
        else:  # fish
            argv = [shell]

        envv = [f"{k}={v}" for k, v in env_map.items()]
        return (
            argv,
            envv,
            {"dir": tmp_dir, "cd_file": cd_file, "ready_file": ready_file},
        )
    except OSError as e:
        log("impossibile preparare hook silent_cd:", repr(e))
        return ([shell], None, None)


# --- accesso ai widget interni di Nautilus --------------------------------------------


def type_name(obj):
    return obj.__gtype__.name


def walk(widget):
    yield widget
    child = widget.get_first_child()
    while child is not None:
        yield from walk(child)
        child = child.get_next_sibling()


def find_by_type(widget, name):
    for w in walk(widget):
        if type_name(w) == name:
            return w
    return None


def find_layout_anchors(window):
    """Trova i contenitori interni di `NautilusWindow` senza scendere dentro le schede.
    Restituisce (tab_overview, split_view, content_toolbar_view, tab_view) o None."""
    tab_overview = None
    split_view = None
    tab_view = None

    stack = [window]
    while stack:
        w = stack.pop()
        if isinstance(w, Adw.TabOverview) and tab_overview is None:
            tab_overview = w
        elif isinstance(w, Adw.OverlaySplitView) and split_view is None:
            split_view = w
        elif isinstance(w, Adw.TabView) and tab_view is None:
            tab_view = w
            continue  # non scendere dentro le viste file
        child = w.get_first_child()
        while child is not None:
            stack.append(child)
            child = child.get_next_sibling()

    if tab_view is None:
        return None

    content_toolbar_view = None
    parent = tab_view.get_parent()
    while parent is not None and parent is not window:
        if isinstance(parent, Adw.ToolbarView):
            content_toolbar_view = parent
            break
        parent = parent.get_parent()

    if content_toolbar_view is None:
        return None

    return (tab_overview, split_view, content_toolbar_view, tab_view)


def inject_view_menu_toggle(window, action_name, label, accel=None):
    """Aggiunge una voce checkable nella sezione condivisa del menu View Options
    (`NautilusViewControls`), senza toccare il menu contestuale dello sfondo."""
    stack = [window]
    seen_menus = set()
    while stack:
        w = stack.pop()
        if isinstance(w, Adw.TabView):
            continue
        if type_name(w) == "NautilusViewControls":
            split_btn = w.get_child()
            popover = split_btn.get_popover() if isinstance(split_btn, Adw.SplitButton) else None
            menu = popover.get_menu_model() if isinstance(popover, Gtk.PopoverMenu) else None
            if isinstance(menu, Gio.Menu) and hash(menu) not in seen_menus:
                seen_menus.add(hash(menu))
                section = None
                for i in range(menu.get_n_items()):
                    v = menu.get_item_attribute_value(i, "x-panels-section", None)
                    if v is not None and v.get_boolean():
                        section = menu.get_item_link(i, Gio.MENU_LINK_SECTION)
                        break
                if section is None:
                    section = Gio.Menu()
                    sec_item = Gio.MenuItem.new_section(None, section)
                    sec_item.set_attribute_value("x-panels-section", GLib.Variant("b", True))
                    menu.append_item(sec_item)
                full_action = f"win.{action_name}"
                already = any(
                    (a := section.get_item_attribute_value(i, "action", None)) is not None
                    and a.get_string() == full_action
                    for i in range(section.get_n_items())
                )
                if not already:
                    it = Gio.MenuItem.new(label, full_action)
                    if accel:
                        it.set_attribute_value("accel", GLib.Variant("s", accel))
                    section.append_item(it)
            continue
        child = w.get_first_child()
        while child is not None:
            stack.append(child)
            child = child.get_next_sibling()


def slot_location(slot):
    if slot is None:
        return None
    try:
        return slot.get_property("location")
    except TypeError:
        return None


def active_slot_of(win):
    try:
        return win.get_property("active-slot")
    except TypeError:
        return None


def rgba(hex_color):
    c = Gdk.RGBA()
    c.parse(hex_color)
    return c


def _vte_version_string():
    try:
        return str(
            Vte.get_major_version() * 10000
            + Vte.get_minor_version() * 100
            + Vte.get_micro_version()
        )
    except Exception:
        return "8400"


def _make_proxy_socket_path():
    base = os.path.join(_runtime_tmp_base(), f"nautilus-terminal-pty-{os.getuid()}")
    os.makedirs(base, mode=0o700, exist_ok=True)
    return os.path.join(base, f"s-{os.getpid()}-{secrets.token_hex(6)}.sock")


def build_external_terminal_open_argv(term_bin, kind, cwd=None):
    """Fallback: apre il terminale esterno nella cartella indicata senza proxy attivo."""
    if kind in ("ghostty", "ptyxis", "kgx", "gnome-terminal"):
        return [term_bin, f"--working-directory={cwd}"] if cwd else [term_bin]
    if kind == "kitty":
        return [term_bin, "--directory", cwd] if cwd else [term_bin]
    if kind == "wezterm":
        return [term_bin, "start", "--cwd", cwd] if cwd else [term_bin]
    if kind in ("alacritty", "xfce4-terminal"):
        return [term_bin, "--working-directory", cwd] if cwd else [term_bin]
    if kind == "konsole":
        return [term_bin, "--workdir", cwd] if cwd else [term_bin]
    return [term_bin]


def launch_detached_external(argv, cwd=None):
    """Avvia il terminale esterno tramite `Gio.SubprocessLauncher` (auto-reaping in GLib,
    nessun processo zombie in Nautilus alla chiusura della finestra esterna)."""
    launcher = Gio.SubprocessLauncher.new(
        Gio.SubprocessFlags.STDOUT_SILENCE | Gio.SubprocessFlags.STDERR_SILENCE
    )
    if cwd and os.path.isdir(cwd):
        launcher.set_cwd(cwd)
    proc = launcher.spawnv(list(argv))
    proc.wait_async(None, lambda *_: None)
    return proc


# --- sessione singolo tab del terminale -----------------------------------------------


class TerminalSession:
    """Singola scheda terminale (`Vte.Terminal` + ciclo di vita shell) dentro `WindowTerminal`."""

    def __init__(self, owner):
        self.owner = owner
        self.shell_pid = None
        self.attach_pid = None
        self.proxy_socket = None
        self.proxy_pid = None
        self._proxy_launcher_proc = None
        self._proxy_watch_id = 0
        self._proxy_stdout_buf = bytearray()
        self._attach_spawned = False
        self._proxy_ready = False
        self.detaching = False
        self.spawning = False
        self.silent_state = None
        self.current_term_dir = None
        self.pending_dir = None
        self.recent_pushed_dirs = {}  # norm_path -> monotonic ts
        self.url_match_tag = -1
        self.context_url = None
        self.destroyed = False

        self.terminal = Vte.Terminal()
        self.terminal.set_scrollback_lines(SCROLLBACK_LINES)
        self.terminal.set_scroll_on_output(False)
        self.terminal.set_scroll_on_keystroke(True)
        self.terminal.set_mouse_autohide(True)
        self.terminal.set_hexpand(True)
        self.terminal.set_vexpand(True)
        if hasattr(self.terminal, "set_allow_hyperlink"):
            self.terminal.set_allow_hyperlink(True)
        if hasattr(self.terminal, "search_set_wrap_around"):
            self.terminal.search_set_wrap_around(True)
        self._setup_url_matching()
        self.terminal.connect("child-exited", self._on_child_exited)

        # Ctrl+Click sinistro apre URL (OSC 8 o regex); clic destro aggiorna voce Apri/Copia link
        left_click = Gtk.GestureClick()
        left_click.set_button(1)
        left_click.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        left_click.connect("pressed", self._on_left_click)
        self.terminal.add_controller(left_click)

        right_click = Gtk.GestureClick()
        right_click.set_button(3)
        right_click.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        right_click.connect("pressed", self._on_right_click)
        self.terminal.add_controller(right_click)

        # Drag & drop di file/cartelle da Nautilus nel terminale (inserisce i percorsi quotati)
        drop_target = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)
        drop_target.connect("drop", self._on_drop)
        self.terminal.add_controller(drop_target)

        # Segnale directory corrente: termprop moderno su Vte 0.78+, fallback legacy
        if hasattr(Vte, "TERMPROP_CURRENT_DIRECTORY_URI"):
            self.terminal.connect(
                f"termprop-changed::{Vte.TERMPROP_CURRENT_DIRECTORY_URI}",
                self._on_dir_changed,
            )
        else:
            self.terminal.connect(
                "current-directory-uri-changed",
                self._on_dir_changed,
            )

        # Scorciatoie standard del terminale (Copia/Incolla/Zoom/Tab)
        key_ctrl = Gtk.EventControllerKey()
        key_ctrl.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        key_ctrl.connect("key-pressed", self._on_key_pressed)
        self.terminal.add_controller(key_ctrl)

        self._setup_actions()

        self.scrolled = Gtk.ScrolledWindow()
        self.scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.scrolled.set_hexpand(True)
        self.scrolled.set_vexpand(True)
        self.scrolled.set_child(self.terminal)

    def _setup_url_matching(self):
        try:
            regex = Vte.Regex.new_for_match(
                URL_MATCH_PATTERN,
                -1,
                VTE_REGEX_FLAGS_BASE | PCRE2_CASELESS,
            )
            self.url_match_tag = self.terminal.match_add_regex(regex, 0)
            if self.url_match_tag >= 0 and hasattr(self.terminal, "match_set_cursor_name"):
                self.terminal.match_set_cursor_name(self.url_match_tag, "pointer")
        except Exception as e:
            self.url_match_tag = -1
            log("impossibile registrare regex URL:", repr(e))

    def url_at(self, x, y):
        """Restituisce l'URL sotto le coordinate (x, y) del widget (OSC 8 o regex), oppure None."""
        if self.destroyed:
            return None
        try:
            if hasattr(self.terminal, "check_hyperlink_at"):
                hyperlink = self.terminal.check_hyperlink_at(float(x), float(y))
                if hyperlink:
                    cleaned_hl = hyperlink.strip()
                    if cleaned_hl:
                        return cleaned_hl
        except Exception as e:
            log("errore check_hyperlink_at:", repr(e))
        try:
            if hasattr(self.terminal, "check_match_at"):
                res = self.terminal.check_match_at(float(x), float(y))
                match_str = res[0] if isinstance(res, tuple) else res
                if match_str:
                    cleaned = clean_matched_url(match_str)
                    if cleaned:
                        return cleaned
        except Exception as e:
            log("errore check_match_at:", repr(e))
        return None

    def handle_ctrl_click(self, x, y, state):
        """Apre l'URL sotto (x, y) se Ctrl è premuto. Restituisce True se gestito."""
        mods = state & Gtk.accelerator_get_default_mod_mask()
        if mods != Gdk.ModifierType.CONTROL_MASK:
            return False
        url = self.url_at(x, y)
        if not url:
            return False
        open_url(url)
        return True

    def _on_left_click(self, gesture, n_press, x, y):
        if n_press != 1:
            return
        event = gesture.get_current_event()
        state = event.get_modifier_state() if event is not None else Gdk.ModifierType(0)
        if self.handle_ctrl_click(x, y, state):
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)

    def _on_right_click(self, _gesture, _n_press, x, y):
        url = self.url_at(x, y)
        if url != self.context_url:
            self.context_url = url
            self.rebuild_context_menu()

    def open_context_link(self):
        if self.context_url:
            open_url(self.context_url)

    def copy_context_link(self):
        if self.context_url:
            try:
                self.terminal.get_clipboard().set(self.context_url)
            except Exception as e:
                log("impossibile copiare link:", repr(e))

    def _setup_actions(self):
        group = Gio.SimpleActionGroup()

        open_link_action = Gio.SimpleAction.new("open-link", None)
        open_link_action.connect("activate", lambda *_: self.open_context_link())
        group.add_action(open_link_action)

        copy_link_action = Gio.SimpleAction.new("copy-link", None)
        copy_link_action.connect("activate", lambda *_: self.copy_context_link())
        group.add_action(copy_link_action)

        self.copy_action = Gio.SimpleAction.new("copy", None)
        self.copy_action.set_enabled(False)
        self.copy_action.connect("activate", lambda *_: self.copy_selection())
        group.add_action(self.copy_action)

        paste_action = Gio.SimpleAction.new("paste", None)
        paste_action.connect("activate", lambda *_: self.terminal.paste_clipboard())
        group.add_action(paste_action)

        select_all_action = Gio.SimpleAction.new("select-all", None)
        select_all_action.connect("activate", lambda *_: self.terminal.select_all())
        group.add_action(select_all_action)

        find_action = Gio.SimpleAction.new("find", None)
        find_action.connect("activate", lambda *_: self.owner.open_search())
        group.add_action(find_action)

        clear_action = Gio.SimpleAction.new("clear", None)
        clear_action.connect("activate", lambda *_: self.clear_terminal())
        group.add_action(clear_action)

        new_tab_action = Gio.SimpleAction.new("new-tab", None)
        new_tab_action.connect("activate", lambda *_: self.owner.new_tab())
        group.add_action(new_tab_action)

        close_tab_action = Gio.SimpleAction.new("close-tab", None)
        close_tab_action.connect("activate", lambda *_: self.owner.close_tab(self))
        group.add_action(close_tab_action)

        detach_action = Gio.SimpleAction.new("detach", None)
        detach_action.connect("activate", lambda *_: self.owner.detach_session(self))
        group.add_action(detach_action)

        maximize_action = Gio.SimpleAction.new("toggle-maximize", None)
        maximize_action.connect("activate", lambda *_: self.owner.toggle_maximize())
        group.add_action(maximize_action)

        layout_action = Gio.SimpleAction.new("toggle-layout", None)
        layout_action.connect("activate", lambda *_: self.owner.manager.toggle_layout())
        group.add_action(layout_action)

        self.silent_cd_action = Gio.SimpleAction.new_stateful(
            "silent-cd",
            None,
            GLib.Variant("b", bool(self.owner.manager.config.get("silent_cd", True))),
        )
        self.silent_cd_action.connect("activate", lambda *_: self.owner.manager.toggle_silent_cd())
        group.add_action(self.silent_cd_action)

        self.smart_cp_action = Gio.SimpleAction.new_stateful(
            "smart-copy-paste",
            None,
            GLib.Variant("b", bool(self.owner.manager.config.get("smart_copy_paste", False))),
        )
        self.smart_cp_action.connect(
            "activate", lambda *_: self.owner.manager.toggle_smart_copy_paste()
        )
        group.add_action(self.smart_cp_action)

        close_action = Gio.SimpleAction.new("close", None)
        close_action.connect("activate", lambda *_: self.owner.hide())
        group.add_action(close_action)

        self.terminal.insert_action_group("nt", group)
        self.terminal.connect(
            "selection-changed",
            lambda term: self.copy_action.set_enabled(term.get_has_selection()),
        )

    def rebuild_context_menu(self):
        if self.destroyed:
            return
        menu = Gio.Menu()

        if self.context_url:
            sec_link = Gio.Menu()
            sec_link.append(_("open_link"), "nt.open-link")
            sec_link.append(_("copy_link"), "nt.copy-link")
            menu.append_section(None, sec_link)

        sec_clip = Gio.Menu()
        sec_clip.append(_("copy"), "nt.copy")
        sec_clip.append(_("paste"), "nt.paste")
        sec_clip.append(_("select_all"), "nt.select-all")
        sec_clip.append(_("find"), "nt.find")
        menu.append_section(None, sec_clip)

        sec_tabs = Gio.Menu()
        sec_tabs.append(_("new_tab"), "nt.new-tab")
        if len(self.owner.sessions) > 1:
            sec_tabs.append(_("close_tab"), "nt.close-tab")
        menu.append_section(None, sec_tabs)

        sec_view = Gio.Menu()
        sec_view.append(_("clear"), "nt.clear")
        sec_view.append(_("silent_cd"), "nt.silent-cd")
        sec_view.append(_("smart_copy_paste"), "nt.smart-copy-paste")
        ext_bin, _ext_kind, ext_label = self.owner.external_terminal_info()
        if ext_bin and ext_label:
            sec_view.append(_("detach_terminal", term=ext_label), "nt.detach")
        max_label = _("restore_size") if self.owner.maximized else _("maximize")
        sec_view.append(max_label, "nt.toggle-maximize")
        cfg_layout = self.owner.manager.config.get("layout", self.owner.layout or LAYOUT_CONTENT)
        layout_label = (
            _("limit_content")
            if cfg_layout == LAYOUT_FULL
            else _("expand_full")
        )
        sec_view.append(layout_label, "nt.toggle-layout")
        sec_view.append(_("close_terminal"), "nt.close")
        menu.append_section(None, sec_view)

        self.terminal.set_context_menu_model(menu)

    def _on_key_pressed(self, ctrl, keyval, keycode, state):
        return self.owner.on_terminal_key_pressed(self, ctrl, keyval, keycode, state)

    def _on_drop(self, target, value, x, y):
        return self.owner.on_terminal_drop(self, target, value, x, y)

    def _on_dir_changed(self, *_args):
        self.owner.on_session_dir_changed(self)

    def _on_child_exited(self, _term, status):
        self.owner.on_session_exited(self, status)

    def copy_selection(self):
        if self.terminal.get_has_selection():
            self.terminal.copy_clipboard_format(Vte.Format.TEXT)

    def clear_terminal(self):
        if self.proxy_socket:
            send_proxy_control(self.proxy_socket, MSG_CLEAR_BUFFER, timeout=0.3)
        self.terminal.reset(True, True)
        if self.shell_pid is not None and self.is_shell_idle():
            self.terminal.feed_child(b"\x0c")

    def apply_theme(self, fg_rgba, bg_rgba, pal_rgba):
        if not self.destroyed:
            self.terminal.set_colors(fg_rgba, bg_rgba, pal_rgba)

    def apply_font(self, font_desc):
        if not self.destroyed and font_desc is not None:
            self.terminal.set_font(font_desc)

    def cleanup_silent_state(self):
        state = self.silent_state
        self.silent_state = None
        if state and state.get("dir"):
            shutil.rmtree(state["dir"], ignore_errors=True)

    def is_silent_cd_ready(self):
        if not self.silent_state:
            return False
        ready_file = self.silent_state.get("ready_file")
        return bool(ready_file and os.path.isfile(ready_file))

    def send_silent_cd(self, path):
        if not self.silent_state or "\n" in path or "\r" in path:
            return False
        cd_file = self.silent_state.get("cd_file")
        if not cd_file:
            return False
        try:
            with open(cd_file, "w", encoding="utf-8") as f:
                f.write(path)
        except OSError as e:
            log("errore scrittura silent_cd:", repr(e))
            return False
        self.terminal.feed_child(SILENT_CD_TRIGGER)
        return True

    def record_pushed_dir(self, path):
        normed = norm_path(path)
        if normed:
            self.recent_pushed_dirs[normed] = time.monotonic()

    def consume_pushed_dir(self, normed):
        now = time.monotonic()
        expired = [
            k for k, ts in self.recent_pushed_dirs.items()
            if (now - ts) >= PUSH_ECHO_WINDOW_SEC
        ]
        for k in expired:
            self.recent_pushed_dirs.pop(k, None)
        if normed in self.recent_pushed_dirs:
            self.recent_pushed_dirs.pop(normed, None)
            return True
        return False

    def read_dir_uri(self):
        if hasattr(Vte, "TERMPROP_CURRENT_DIRECTORY_URI") and hasattr(
            self.terminal, "ref_termprop_uri"
        ):
            uri_obj = self.terminal.ref_termprop_uri(Vte.TERMPROP_CURRENT_DIRECTORY_URI)
            return uri_obj.to_string() if uri_obj is not None else None
        return self.terminal.get_current_directory_uri()

    def is_shell_idle(self):
        """True se la shell è il gruppo di processi in foreground sul PTY."""
        if self.shell_pid is None:
            return False
        if self.proxy_socket:
            return is_pid_foreground(self.shell_pid)
        pty = self.terminal.get_pty()
        if pty is None:
            return False
        try:
            fd = pty.get_fd()
            if fd < 0:
                return False
            fg_pgrp = os.tcgetpgrp(fd)
            shell_pgrp = os.getpgid(self.shell_pid)
            return fg_pgrp == shell_pgrp
        except OSError:
            return False

    def _stop_proxy_watch(self):
        if self._proxy_watch_id:
            try:
                GLib.source_remove(self._proxy_watch_id)
            except Exception:
                pass
            self._proxy_watch_id = 0
        proc = self._proxy_launcher_proc
        self._proxy_launcher_proc = None
        if proc is not None:
            try:
                if proc.stdout is not None:
                    proc.stdout.close()
            except OSError:
                pass
            try:
                if proc.poll() is None:
                    proc.wait(timeout=0.1)
            except Exception:
                pass
        self._proxy_stdout_buf.clear()

    def kill_shell(self):
        self._stop_proxy_watch()
        sock = self.proxy_socket
        proxy_pid = self.proxy_pid
        pid = self.shell_pid
        attach_pid = self.attach_pid
        self.proxy_socket = None
        self.proxy_pid = None
        self.shell_pid = None
        self.attach_pid = None
        self._attach_spawned = False
        self._proxy_ready = False

        if sock:
            res = send_proxy_control(sock, MSG_SHUTDOWN, timeout=0.5)
            if res is None:
                if proxy_pid is not None:
                    try:
                        os.kill(proxy_pid, signal.SIGTERM)
                    except OSError:
                        pass
                if pid is not None:
                    try:
                        os.killpg(os.getpgid(pid), signal.SIGHUP)
                    except OSError:
                        try:
                            os.kill(pid, signal.SIGHUP)
                        except OSError:
                            pass
        elif pid is not None:
            try:
                pgid = os.getpgid(pid)
                os.killpg(pgid, signal.SIGHUP)
            except OSError:
                try:
                    os.kill(pid, signal.SIGHUP)
                except OSError:
                    pass

        if attach_pid is not None and attach_pid != pid:
            try:
                os.kill(attach_pid, signal.SIGHUP)
            except OSError:
                pass

    def _build_shell_env_map(self, envv):
        if envv is not None:
            env_map = {}
            for item in envv:
                if "=" in item:
                    k, v = item.split("=", 1)
                    env_map[k] = v
        else:
            env_map = dict(os.environ)
        if env_map.get("TERM") in (None, "", "dumb"):
            env_map["TERM"] = "xterm-256color"
        env_map.setdefault("COLORTERM", "truecolor")
        env_map.setdefault("VTE_VERSION", _vte_version_string())
        return env_map

    def spawn_shell(self, working_dir):
        if self.spawning or self.destroyed or self.owner.destroyed:
            return
        start_dir = (
            working_dir
            if (working_dir and os.path.isdir(working_dir))
            else os.path.expanduser("~")
        )
        shell = detect_shell()
        self.cleanup_silent_state()
        if self.owner.manager.config.get("silent_cd", True):
            argv, envv, silent_state = prepare_silent_shell_launch(shell)
            self.silent_state = silent_state
        else:
            argv, envv = [shell], None
        self.spawning = True
        self.detaching = False
        self._attach_spawned = False
        self._proxy_ready = False
        self.current_term_dir = start_dir
        # Evita che il primo OSC 7 allo startup sposti Nautilus se è su una vista virtuale
        self.record_pushed_dir(start_dir)
        self.owner.update_header_tabs()
        log("avvio shell", shell, "in", start_dir, "silent_cd=", bool(self.silent_state))

        if self._spawn_via_proxy(start_dir, argv, envv):
            return

        # Fallback diretto su VTE se il PTY-proxy non può avviarsi
        try:
            self.terminal.spawn_async(
                Vte.PtyFlags.DEFAULT,
                start_dir,
                argv,
                envv,
                GLib.SpawnFlags.DEFAULT,
                None,
                None,
                -1,
                None,
                self._on_shell_spawned,
            )
        except Exception as e:
            self.spawning = False
            self.cleanup_silent_state()
            log("errore spawn_async:", repr(e))

    def _spawn_via_proxy(self, start_dir, argv, envv):
        python_exe = resolve_python_executable()
        script_path = os.path.abspath(__file__)
        if not python_exe or not os.path.isfile(script_path):
            return False

        try:
            sock_path = _make_proxy_socket_path()
            rows = self.terminal.get_row_count() if hasattr(self.terminal, "get_row_count") else 24
            cols = self.terminal.get_column_count() if hasattr(self.terminal, "get_column_count") else 80
            rows = int(rows) if rows and rows >= 2 else 24
            cols = int(cols) if cols and cols >= 2 else 80
            cleanup_dirs = (
                [self.silent_state["dir"]]
                if self.silent_state and self.silent_state.get("dir")
                else []
            )
            spec = {
                "argv": list(argv),
                "cwd": start_dir,
                "env": self._build_shell_env_map(envv),
                "rows": rows,
                "cols": cols,
                "cleanup_dirs": cleanup_dirs,
            }

            proc = subprocess.Popen(
                [python_exe, script_path, "--pty-proxy", sock_path],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=None if DEBUG else subprocess.DEVNULL,
                start_new_session=True,
                close_fds=True,
            )
            try:
                proc.stdin.write(json.dumps(spec).encode("utf-8"))
                proc.stdin.close()
            except OSError:
                try:
                    proc.kill()
                except OSError:
                    pass
                return False

            os.set_blocking(proc.stdout.fileno(), False)
            self.proxy_socket = sock_path
            self._proxy_launcher_proc = proc
            self._proxy_stdout_buf.clear()
            self._proxy_watch_id = GLib.io_add_watch(
                proc.stdout.fileno(),
                GLib.PRIORITY_DEFAULT,
                GLib.IO_IN | GLib.IO_HUP | GLib.IO_ERR,
                self._on_proxy_stdout_ready,
            )

            attach_argv = [python_exe, script_path, "--pty-attach", "--no-replay", sock_path]
            self.terminal.spawn_async(
                Vte.PtyFlags.DEFAULT,
                start_dir,
                attach_argv,
                None,
                GLib.SpawnFlags.DEFAULT,
                None,
                None,
                -1,
                None,
                self._on_shell_spawned,
            )
            return True
        except Exception as e:
            log("avvio PTY-proxy fallito, fallback VTE diretto:", repr(e))
            self._stop_proxy_watch()
            self.proxy_socket = None
            return False

    def _on_proxy_stdout_ready(self, fd, _condition):
        eof = False
        while True:
            try:
                chunk = os.read(fd, 4096)
                if not chunk:
                    eof = True
                    break
                self._proxy_stdout_buf.extend(chunk)
                if b"\n" in self._proxy_stdout_buf:
                    break
            except BlockingIOError:
                break
            except OSError:
                eof = True
                break

        if b"\n" not in self._proxy_stdout_buf and not eof:
            return True

        raw_line = bytes(self._proxy_stdout_buf).split(b"\n", 1)[0]
        self._stop_proxy_watch()

        if self.destroyed or self.owner.destroyed:
            if self.proxy_socket:
                send_proxy_control(self.proxy_socket, MSG_SHUTDOWN, timeout=0.4)
                self.proxy_socket = None
            return False

        try:
            info = json.loads(raw_line.decode("utf-8"))
        except Exception as e:
            log("risposta proxy non valida:", repr(e), raw_line)
            self.spawning = False
            self.proxy_socket = None
            self.cleanup_silent_state()
            return False

        if not info.get("ok") or not info.get("shell_pid"):
            log("proxy ha segnalato errore:", info)
            self.spawning = False
            self.proxy_socket = None
            self.cleanup_silent_state()
            return False

        self.shell_pid = int(info["shell_pid"])
        self.proxy_pid = int(info.get("proxy_pid") or 0) or None
        self._proxy_ready = True
        log("shell avviata via proxy pid=", self.shell_pid, "proxy_pid=", self.proxy_pid)
        self._finish_spawn_if_ready()
        return False

    def _finish_spawn_if_ready(self):
        if not (self._proxy_ready and self._attach_spawned):
            return
        self.spawning = False
        if (
            self.pending_dir is not None
            and self is self.owner.active_session
            and self.owner.panel.get_visible()
        ):
            target = self.pending_dir
            self.pending_dir = None
            GLib.timeout_add(150, self._deferred_sync, target)

    def _on_shell_spawned(self, _term, pid, error, *_user_data):
        if self.proxy_socket is not None:
            if self.destroyed or self.owner.destroyed:
                self.kill_shell()
                self.cleanup_silent_state()
                return
            if error is not None or pid <= 0:
                log("spawn client attach fallito:", repr(error))
                self.spawning = False
                self.kill_shell()
                self.cleanup_silent_state()
                return
            self.attach_pid = pid
            self._attach_spawned = True
            self._finish_spawn_if_ready()
            return

        self.spawning = False
        if self.destroyed or self.owner.destroyed:
            self.cleanup_silent_state()
            if pid and pid > 0:
                self.shell_pid = pid
                self.kill_shell()
            return
        if error is not None or pid <= 0:
            log("spawn fallito:", repr(error))
            self.shell_pid = None
            self.cleanup_silent_state()
            return
        self.shell_pid = pid
        log("shell avviata pid=", pid)

        # Se l'utente ha cambiato cartella mentre la shell si stava avviando
        if (
            self.pending_dir is not None
            and self is self.owner.active_session
            and self.owner.panel.get_visible()
        ):
            target = self.pending_dir
            self.pending_dir = None
            GLib.timeout_add(150, self._deferred_sync, target)

    def detach_to_external(self, term_bin, term_kind):
        """Stacca la sessione viva nel terminale esterno preservando comandi, output e processi.
        Restituisce True se il terminale esterno è stato avviato."""
        if self.destroyed or not term_bin:
            return False

        cwd = self.current_term_dir
        if not (cwd and os.path.isdir(cwd)):
            cwd = self.owner.active_local_dir()
        if not (cwd and os.path.isdir(cwd)):
            cwd = os.path.expanduser("~")

        sock_path = self.proxy_socket
        if sock_path and os.path.exists(sock_path):
            self.detaching = True
            reply = send_proxy_control(
                sock_path,
                MSG_HANDOFF,
                _HANDOFF_STRUCT.pack(PTY_HANDOFF_TIMEOUT_SEC),
                timeout=1.5,
            )
            if reply is not None:
                python_exe = resolve_python_executable()
                script_path = os.path.abspath(__file__)
                attach_argv = [python_exe, script_path, "--pty-attach", sock_path]
                launch_argv = build_external_terminal_argv(
                    term_bin, term_kind, attach_argv, cwd=cwd
                )
                try:
                    launch_detached_external(launch_argv, cwd=cwd)
                except (GLib.Error, OSError) as e:
                    log("impossibile avviare terminale esterno:", launch_argv, repr(e))
                    self.detaching = False
                    send_proxy_control(sock_path, MSG_SHUTDOWN, timeout=0.5)
                    return False

                # La proprietà di proxy, shell e silent_dir passa al terminale esterno
                self._stop_proxy_watch()
                self.proxy_socket = None
                self.proxy_pid = None
                self.shell_pid = None
                self.attach_pid = None
                self.silent_state = None
                self.spawning = False
                self._attach_spawned = False
                self._proxy_ready = False
                self.current_term_dir = None
                self.pending_dir = None
                self.recent_pushed_dirs.clear()
                return True
            self.detaching = False

        # Fallback: nessun proxy attivo -> apre il terminale esterno nella stessa cartella
        launch_argv = build_external_terminal_open_argv(term_bin, term_kind, cwd=cwd)
        try:
            launch_detached_external(launch_argv, cwd=cwd)
            return True
        except (GLib.Error, OSError) as e:
            log("impossibile avviare terminale esterno (fallback):", launch_argv, repr(e))
            return False

    def _deferred_sync(self, target):
        if (
            not self.destroyed
            and not self.owner.destroyed
            and self is self.owner.active_session
            and self.owner.panel.get_visible()
        ):
            self.owner.sync_nautilus_to_terminal(target)
        return False

    def cleanup(self, keep_proxy=False):
        if self.destroyed:
            return
        self.destroyed = True
        self.spawning = False
        if keep_proxy:
            self._stop_proxy_watch()
            self.proxy_socket = None
            self.proxy_pid = None
            self.shell_pid = None
            self.attach_pid = None
            self.silent_state = None
        else:
            self.kill_shell()
            self.cleanup_silent_state()
        self.current_term_dir = None
        self.pending_dir = None
        self.recent_pushed_dirs.clear()


# --- controller per singola finestra --------------------------------------------------


class WindowTerminal:
    """Gestisce il pannello terminale multi-scheda e la sincronizzazione per una `NautilusWindow`."""

    def __init__(self, manager, win, anchors):
        self.manager = manager
        self.win = win
        self.tab_overview, self.split_view, self.content_toolbar_view, self.tab_view = anchors

        self.layout = None
        self.paned = None
        self.paned_pos_handler = 0
        self.applying_position = False
        self.save_height_source = 0
        self.maximized = False
        self._maximized_hidden_child = None
        self._pre_maximize_layout = None

        self.sessions = []
        self.active_session = None

        self.attached_slots = {}  # hash(slot) -> handler_id (solo per riferimento/dedup)
        self.local_hosts = local_hostnames()
        self.destroyed = False
        self.auto_opened = False
        self.last_location_path = None
        self.updating_pin_btn = False
        self.navigating_from_terminal = False

        self.build_panel()
        self.setup_shortcuts()
        self.setup_view_menu()
        self.apply_theme()
        self.apply_font()
        self.mount(self.manager.config["layout"])
        self.connect_nautilus_signals()

        self.win_destroy_handler = win.connect("destroy", self.on_window_destroy)
        GLib.idle_add(self._restore_visible)
        log("pannello pronto sulla finestra", id(win), "layout=", self.layout)

    # proprietà di compatibilità delegate alla sessione attiva

    @property
    def terminal(self):
        return self.active_session.terminal if self.active_session is not None else None

    @property
    def shell_pid(self):
        return self.active_session.shell_pid if self.active_session is not None else None

    @shell_pid.setter
    def shell_pid(self, value):
        if self.active_session is not None:
            self.active_session.shell_pid = value

    @property
    def spawning(self):
        return self.active_session.spawning if self.active_session is not None else False

    @spawning.setter
    def spawning(self, value):
        if self.active_session is not None:
            self.active_session.spawning = value

    @property
    def silent_state(self):
        return self.active_session.silent_state if self.active_session is not None else None

    @silent_state.setter
    def silent_state(self, value):
        if self.active_session is not None:
            self.active_session.silent_state = value

    @property
    def current_term_dir(self):
        return self.active_session.current_term_dir if self.active_session is not None else None

    @current_term_dir.setter
    def current_term_dir(self, value):
        if self.active_session is not None:
            self.active_session.current_term_dir = value

    @property
    def pending_dir(self):
        return self.active_session.pending_dir if self.active_session is not None else None

    @pending_dir.setter
    def pending_dir(self, value):
        if self.active_session is not None:
            self.active_session.pending_dir = value

    @property
    def recent_pushed_dirs(self):
        return self.active_session.recent_pushed_dirs if self.active_session is not None else {}

    @property
    def silent_cd_action(self):
        return self.active_session.silent_cd_action if self.active_session is not None else None

    @property
    def smart_cp_action(self):
        return self.active_session.smart_cp_action if self.active_session is not None else None

    def _restore_visible(self):
        if self.destroyed:
            return False
        cur_dir = self.active_local_dir()
        if self.manager.config.get("visible"):
            self.last_location_path = norm_path(cur_dir) if cur_dir else None
            if not self.is_visible():
                self.show(persist=False, grab_focus=False)
                GLib.timeout_add(120, self._reapply_height_once)
        else:
            self.apply_folder_visibility(cur_dir)
            if self.is_visible():
                GLib.timeout_add(120, self._reapply_height_once)
        self.update_pin_ui()
        return False

    def _reapply_height_once(self):
        if not self.destroyed and self.is_visible():
            self.apply_saved_height()
        return False

    # costruzione UI

    def build_panel(self):
        self.panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.panel.add_css_class("nt-panel")
        self.panel.set_visible(False)  # sempre chiuso all'apertura della finestra

        # Intestazione sottile e discreta (mostra path singolo oppure linguette inline se 2+ tab)
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        header.add_css_class("nt-header")

        # Modalità 1 scheda: icona + percorso completo
        self.single_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.single_box.set_hexpand(True)

        icon = Gtk.Image.new_from_icon_name("utilities-terminal-symbolic")
        icon.set_pixel_size(14)
        icon.add_css_class("dim-label")
        self.single_box.append(icon)

        self.path_label = Gtk.Label(label=_("terminal"))
        self.path_label.set_xalign(0.0)
        self.path_label.set_hexpand(True)
        self.path_label.set_ellipsize(Pango.EllipsizeMode.START)
        self.path_label.add_css_class("dim-label")
        self.path_label.add_css_class("nt-path-label")
        self.single_box.append(self.path_label)
        header.append(self.single_box)

        # Modalità 2+ schede: barra linguette compatta inline
        self.tabs_scroll = Gtk.ScrolledWindow()
        self.tabs_scroll.set_policy(Gtk.PolicyType.EXTERNAL, Gtk.PolicyType.NEVER)
        self.tabs_scroll.set_hexpand(True)
        self.tabs_scroll.set_vexpand(False)
        self.tabs_scroll.set_visible(False)

        self.tabs_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=3)
        self.tabs_box.set_valign(Gtk.Align.CENTER)
        self.tabs_scroll.set_child(self.tabs_box)
        header.append(self.tabs_scroll)

        self.new_tab_btn = Gtk.Button.new_from_icon_name("list-add-symbolic")
        self.new_tab_btn.add_css_class("flat")
        self.new_tab_btn.set_focusable(False)
        self.new_tab_btn.set_tooltip_text(_("new_tab_tip"))
        self.new_tab_btn.connect("clicked", lambda *_: self.new_tab())
        header.append(self.new_tab_btn)

        self.pin_btn = Gtk.ToggleButton()
        self.pin_btn.set_icon_name("view-pin-symbolic")
        self.pin_btn.add_css_class("flat")
        self.pin_btn.set_focusable(False)
        self.pin_btn.set_tooltip_text(_("pin_folder_tip"))
        self.pin_btn.connect("toggled", self.on_pin_toggled)
        header.append(self.pin_btn)

        self.detach_btn = Gtk.Button.new_from_icon_name("window-new-symbolic")
        self.detach_btn.add_css_class("flat")
        self.detach_btn.set_focusable(False)
        self.detach_btn.connect("clicked", lambda *_: self.detach_session())
        header.append(self.detach_btn)

        self.maximize_btn = Gtk.Button()
        self.maximize_btn.add_css_class("flat")
        self.maximize_btn.set_focusable(False)
        self.maximize_btn.connect("clicked", lambda *_: self.toggle_maximize())
        header.append(self.maximize_btn)

        close_btn = Gtk.Button.new_from_icon_name("window-close-symbolic")
        close_btn.add_css_class("flat")
        close_btn.set_focusable(False)
        close_btn.set_tooltip_text(_("close_tooltip"))
        close_btn.connect("clicked", lambda *_: self.hide())
        header.append(close_btn)

        self.panel.append(header)

        # Barra ricerca inline nello scrollback (nascosta di default, Ctrl+Shift+F)
        self.search_bar = self._build_search_bar()
        self.panel.append(self.search_bar)

        # Stack dei terminali (1 sessione iniziale, ulteriori create su richiesta con Ctrl+Shift+T / +)
        self.term_stack = Gtk.Stack()
        self.term_stack.set_hexpand(True)
        self.term_stack.set_vexpand(True)
        self.term_stack.set_hhomogeneous(False)
        self.term_stack.set_vhomogeneous(False)
        self.term_stack.set_transition_type(Gtk.StackTransitionType.NONE)

        self.term_wrap = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.term_wrap.add_css_class("nt-terminal-wrap")
        self.term_wrap.set_hexpand(True)
        self.term_wrap.set_vexpand(True)
        self.term_wrap.append(self.term_stack)

        self.panel.append(self.term_wrap)

        first = self._create_session()
        self.active_session = first
        self.term_stack.set_visible_child(first.scrolled)
        self.update_detach_ui()
        self.rebuild_context_menu()
        self.update_header_tabs()

    def _build_search_bar(self):
        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        bar.add_css_class("nt-search-bar")
        bar.set_visible(False)

        self.search_entry = Gtk.Entry()
        self.search_entry.set_hexpand(True)
        self.search_entry.set_placeholder_text(_("search_placeholder"))
        self.search_entry.set_icon_from_icon_name(
            Gtk.EntryIconPosition.PRIMARY, "edit-find-symbolic"
        )
        self.search_entry.connect("changed", self._on_search_changed)
        self.search_entry.connect("activate", lambda *_: self.search_previous())

        entry_key = Gtk.EventControllerKey()
        entry_key.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        entry_key.connect("key-pressed", self._on_search_entry_key_pressed)
        self.search_entry.add_controller(entry_key)
        bar.append(self.search_entry)

        self.search_case_btn = Gtk.ToggleButton(label="Aa")
        self.search_case_btn.add_css_class("flat")
        self.search_case_btn.set_focusable(False)
        self.search_case_btn.set_tooltip_text(_("search_match_case"))
        self.search_case_btn.connect("toggled", self._on_search_changed)
        bar.append(self.search_case_btn)

        self.search_regex_btn = Gtk.ToggleButton(label=".*")
        self.search_regex_btn.add_css_class("flat")
        self.search_regex_btn.set_focusable(False)
        self.search_regex_btn.set_tooltip_text(_("search_regex"))
        self.search_regex_btn.connect("toggled", self._on_search_changed)
        bar.append(self.search_regex_btn)

        self.search_prev_btn = Gtk.Button.new_from_icon_name("go-up-symbolic")
        self.search_prev_btn.add_css_class("flat")
        self.search_prev_btn.set_focusable(False)
        self.search_prev_btn.set_tooltip_text(_("search_prev"))
        self.search_prev_btn.connect("clicked", lambda *_: self.search_previous())
        bar.append(self.search_prev_btn)

        self.search_next_btn = Gtk.Button.new_from_icon_name("go-down-symbolic")
        self.search_next_btn.add_css_class("flat")
        self.search_next_btn.set_focusable(False)
        self.search_next_btn.set_tooltip_text(_("search_next"))
        self.search_next_btn.connect("clicked", lambda *_: self.search_next())
        bar.append(self.search_next_btn)

        self.search_close_btn = Gtk.Button.new_from_icon_name("window-close-symbolic")
        self.search_close_btn.add_css_class("flat")
        self.search_close_btn.set_focusable(False)
        self.search_close_btn.set_tooltip_text(_("search_close"))
        self.search_close_btn.connect("clicked", lambda *_: self.close_search())
        bar.append(self.search_close_btn)

        return bar

    def is_search_open(self):
        return bool(hasattr(self, "search_bar") and self.search_bar.get_visible())

    def open_search(self):
        if self.destroyed:
            return
        if not self.is_visible():
            self.show(persist=True, grab_focus=False)
        self.search_bar.set_visible(True)
        if self.search_entry.get_text():
            self._apply_search_to_session(self.active_session, jump=False)
        self.search_entry.grab_focus()
        self.search_entry.select_region(0, -1)

    def close_search(self, focus_terminal=True):
        if self.destroyed:
            return
        if hasattr(self, "search_bar"):
            self.search_bar.set_visible(False)
        if hasattr(self, "search_entry"):
            self.search_entry.remove_css_class("error")
        for session in self.sessions:
            if not session.destroyed:
                session.terminal.search_set_regex(None, 0)
        if focus_terminal and self.panel.get_visible() and self.terminal is not None:
            self.terminal.grab_focus()

    def _build_active_search_regex(self):
        return compile_vte_search_regex(
            self.search_entry.get_text(),
            match_case=self.search_case_btn.get_active(),
            use_regex=self.search_regex_btn.get_active(),
        )

    def _apply_search_to_session(self, session, jump=True):
        if self.destroyed or session is None or session.destroyed:
            return False
        regex, is_error = self._build_active_search_regex()
        term = session.terminal
        term.search_set_wrap_around(True)
        if is_error:
            term.search_set_regex(None, 0)
            self.search_entry.add_css_class("error")
            return False
        term.search_set_regex(regex, 0)
        if regex is None:
            self.search_entry.remove_css_class("error")
            return False
        if jump:
            found = term.search_find_previous()
            if found:
                self.search_entry.remove_css_class("error")
            else:
                self.search_entry.add_css_class("error")
            return found
        self.search_entry.remove_css_class("error")
        return True

    def _on_search_changed(self, *_args):
        if not self.is_search_open():
            return
        self._apply_search_to_session(self.active_session, jump=True)

    def search_previous(self):
        return self._run_search_step(previous=True)

    def search_next(self):
        return self._run_search_step(previous=False)

    def _run_search_step(self, previous=True):
        if self.destroyed or self.active_session is None or self.active_session.destroyed:
            return False
        term = self.active_session.terminal
        if term.search_get_regex() is None:
            regex, is_error = self._build_active_search_regex()
            if is_error or regex is None:
                if is_error:
                    self.search_entry.add_css_class("error")
                return False
            term.search_set_wrap_around(True)
            term.search_set_regex(regex, 0)
        found = term.search_find_previous() if previous else term.search_find_next()
        if found:
            self.search_entry.remove_css_class("error")
        else:
            self.search_entry.add_css_class("error")
        return found

    def _on_search_entry_key_pressed(self, _ctrl, keyval, _keycode, state):
        mods = state & Gtk.accelerator_get_default_mod_mask()
        ctrl_shift = Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.SHIFT_MASK
        if keyval == Gdk.KEY_Escape:
            self.close_search()
            return True
        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            if mods & Gdk.ModifierType.SHIFT_MASK:
                self.search_next()
            else:
                self.search_previous()
            return True
        if mods == ctrl_shift and keyval in (Gdk.KEY_F, Gdk.KEY_f):
            self.search_entry.select_region(0, -1)
            return True
        return False

    def _create_session(self):
        session = TerminalSession(self)
        self.sessions.append(session)
        self.term_stack.add_child(session.scrolled)
        self._apply_theme_to_session(session)
        self._apply_font_to_session(session)
        return session

    def external_terminal_info(self):
        pref = self.manager.config.get("external_terminal", "auto")
        return detect_external_terminal(pref)

    def update_detach_ui(self):
        if self.destroyed or not hasattr(self, "detach_btn"):
            return
        ext_bin, _ext_kind, ext_label = self.external_terminal_info()
        if ext_bin and ext_label:
            self.detach_btn.set_visible(True)
            self.detach_btn.set_tooltip_text(_("detach_terminal_tip", term=ext_label))
        else:
            self.detach_btn.set_visible(False)

    def detach_session(self, session=None):
        """Stacca la sessione terminale nel terminale esterno (es. Ghostty) e chiude il pannello."""
        if self.destroyed:
            return False
        target = session if session is not None else self.active_session
        if target is None or target not in self.sessions:
            return False
        ext_bin, ext_kind, _ext_label = self.external_terminal_info()
        if not ext_bin:
            return False
        if not target.detach_to_external(ext_bin, ext_kind):
            return False

        if len(self.sessions) > 1:
            idx = self.sessions.index(target)
            was_active = target is self.active_session
            self.sessions.remove(target)
            target.cleanup(keep_proxy=True)
            if target.scrolled.get_parent() is self.term_stack:
                self.term_stack.remove(target.scrolled)
            if was_active:
                new_idx = min(idx, len(self.sessions) - 1)
                self.active_session = self.sessions[new_idx]
                self.term_stack.set_visible_child(self.active_session.scrolled)
            self.rebuild_context_menu()
            self.update_header_tabs()
        else:
            target.terminal.reset(True, True)
            self.update_header_tabs()

        if self.panel.get_visible():
            self.hide()
        return True

    def rebuild_context_menu(self):
        for session in self.sessions:
            session.rebuild_context_menu()

    def sync_action_states(self):
        silent_val = bool(self.manager.config.get("silent_cd", True))
        smart_val = bool(self.manager.config.get("smart_copy_paste", False))
        for session in self.sessions:
            try:
                session.silent_cd_action.set_state(GLib.Variant("b", silent_val))
                session.smart_cp_action.set_state(GLib.Variant("b", smart_val))
            except Exception:
                pass

    def update_header_tabs(self):
        if self.destroyed or not hasattr(self, "path_label"):
            return
        active = self.active_session
        active_dir = active.current_term_dir if active is not None else None
        self.path_label.set_label(format_display_path(active_dir))

        multi = len(self.sessions) > 1
        self.single_box.set_visible(not multi)
        self.tabs_scroll.set_visible(multi)

        # Pulisci linguette esistenti
        child = self.tabs_box.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self.tabs_box.remove(child)
            child = nxt

        if not multi:
            return

        for session in self.sessions:
            pill = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
            pill.add_css_class("nt-tab")
            if session is active:
                pill.add_css_class("nt-tab-active")

            # Clic centrale sulla linguetta -> chiudi scheda terminale
            mid_click = Gtk.GestureClick()
            mid_click.set_button(2)
            mid_click.connect("pressed", lambda _g, _n, _x, _y, s=session: self.close_tab(s))
            pill.add_controller(mid_click)

            btn = Gtk.Button()
            btn.add_css_class("flat")
            btn.add_css_class("nt-tab-btn")
            btn.set_focusable(False)
            btn.set_tooltip_text(format_display_path(session.current_term_dir))

            lbl = Gtk.Label(label=format_tab_label(session.current_term_dir))
            lbl.set_ellipsize(Pango.EllipsizeMode.END)
            lbl.set_max_width_chars(20)
            btn.set_child(lbl)
            btn.connect("clicked", lambda _b, s=session: self.switch_to_session(s, grab_focus=True))
            pill.append(btn)

            x_btn = Gtk.Button.new_from_icon_name("window-close-symbolic")
            x_btn.add_css_class("flat")
            x_btn.add_css_class("nt-tab-close")
            x_btn.set_focusable(False)
            x_btn.set_tooltip_text(_("close_tab"))
            x_btn.connect("clicked", lambda _b, s=session: self.close_tab(s))
            pill.append(x_btn)

            self.tabs_box.append(pill)

    def new_tab(self, working_dir=None, grab_focus=True):
        """Apre una nuova scheda terminale (Ctrl+Shift+T o `+`) nella cartella corrente."""
        if self.destroyed:
            return None
        target_dir = (
            working_dir
            or self.active_local_dir()
            or (self.active_session.current_term_dir if self.active_session is not None else None)
        )
        if not self.is_visible():
            self.show(persist=True, grab_focus=False)
        session = self._create_session()
        self.switch_to_session(session, grab_focus=grab_focus)
        session.spawn_shell(target_dir)
        self.rebuild_context_menu()
        self.update_header_tabs()
        return session

    def switch_to_session(self, session, grab_focus=True):
        if self.destroyed or session is None or session not in self.sessions:
            return
        self.active_session = session
        self.term_stack.set_visible_child(session.scrolled)
        self.update_header_tabs()
        if self.is_search_open():
            self._apply_search_to_session(session, jump=True)
        if grab_focus and self.panel.get_visible():
            GLib.idle_add(self._focus_terminal_idle)

    def cycle_tab(self, delta):
        if len(self.sessions) <= 1 or self.active_session not in self.sessions:
            return
        idx = self.sessions.index(self.active_session)
        nxt = self.sessions[(idx + delta) % len(self.sessions)]
        self.switch_to_session(nxt, grab_focus=True)

    def close_tab(self, session=None):
        """Chiude la scheda terminale indicata (o quella attiva).
        Se è l'ultima scheda, chiude la shell e nasconde il pannello."""
        if self.destroyed:
            return
        target = session if session is not None else self.active_session
        if target is None or target not in self.sessions:
            return

        if len(self.sessions) == 1:
            # Ultima scheda: ferma la shell, ripristina stato pulito e nasconde il pannello
            target.spawning = False
            target.kill_shell()
            target.cleanup_silent_state()
            target.current_term_dir = None
            target.pending_dir = None
            target.recent_pushed_dirs.clear()
            target.terminal.reset(True, True)
            self.update_header_tabs()
            if self.panel.get_visible():
                self.hide()
            return

        idx = self.sessions.index(target)
        was_active = target is self.active_session
        self.sessions.remove(target)
        target.cleanup()
        if target.scrolled.get_parent() is self.term_stack:
            self.term_stack.remove(target.scrolled)

        if was_active:
            new_idx = min(idx, len(self.sessions) - 1)
            self.active_session = self.sessions[new_idx]
            self.term_stack.set_visible_child(self.active_session.scrolled)
            if self.is_search_open():
                self._apply_search_to_session(self.active_session, jump=True)
            if self.panel.get_visible():
                GLib.idle_add(self._focus_terminal_idle)

        self.rebuild_context_menu()
        self.update_header_tabs()

    def setup_view_menu(self):
        self.toggle_action = Gio.SimpleAction.new_stateful(
            "nt-toggle", None, GLib.Variant("b", False)
        )
        self.toggle_action.connect("activate", lambda *_: self.toggle())
        if hasattr(self.win, "add_action"):
            self.win.add_action(self.toggle_action)
        inject_view_menu_toggle(self.win, "nt-toggle", _("menu_show"), accel="F4")

    def setup_shortcuts(self):
        # F4 e Shift+F4 a livello di finestra in fase CAPTURE, così funzionano anche col focus nel terminale
        win_ctrl = Gtk.ShortcutController()
        win_ctrl.set_scope(Gtk.ShortcutScope.MANAGED)
        win_ctrl.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        win_ctrl.add_shortcut(
            Gtk.Shortcut.new(
                Gtk.ShortcutTrigger.parse_string("F4"),
                Gtk.CallbackAction.new(self.on_f4_shortcut),
            )
        )
        win_ctrl.add_shortcut(
            Gtk.Shortcut.new(
                Gtk.ShortcutTrigger.parse_string("<Shift>F4"),
                Gtk.CallbackAction.new(self.on_shift_f4_shortcut),
            )
        )
        self.win.add_controller(win_ctrl)

    def on_f4_shortcut(self, _widget, _args):
        try:
            if self.tab_overview is not None and self.tab_overview.get_open():
                return False
            self.toggle()
            return True
        except Exception as e:
            log("errore su F4:", repr(e))
            return False

    def on_shift_f4_shortcut(self, _widget, _args):
        try:
            if self.tab_overview is not None and self.tab_overview.get_open():
                return False
            if not self.is_visible():
                self.show()
                self.set_maximized(True)
            else:
                self.toggle_maximize()
            return True
        except Exception as e:
            log("errore su Shift+F4:", repr(e))
            return False

    def on_terminal_key_pressed(self, session, _ctrl, keyval, _keycode, state):
        mods = state & Gtk.accelerator_get_default_mod_mask()
        ctrl = Gdk.ModifierType.CONTROL_MASK
        ctrl_shift = ctrl | Gdk.ModifierType.SHIFT_MASK
        term = session.terminal

        if mods == ctrl_shift and keyval in (Gdk.KEY_T, Gdk.KEY_t):
            self.new_tab()
            return True
        elif mods == ctrl_shift and keyval in (Gdk.KEY_W, Gdk.KEY_w):
            self.close_tab(session)
            return True
        elif mods == ctrl_shift and keyval in (Gdk.KEY_F, Gdk.KEY_f):
            self.open_search()
            return True
        elif mods == ctrl and keyval == Gdk.KEY_Page_Up and len(self.sessions) > 1:
            self.cycle_tab(-1)
            return True
        elif mods == ctrl and keyval == Gdk.KEY_Page_Down and len(self.sessions) > 1:
            self.cycle_tab(1)
            return True
        elif mods == ctrl_shift and keyval in (Gdk.KEY_C, Gdk.KEY_c):
            if term.get_has_selection():
                session.copy_selection()
                return True
        elif mods == ctrl_shift and keyval in (Gdk.KEY_V, Gdk.KEY_v):
            term.paste_clipboard()
            return True
        elif (
            self.manager.config.get("smart_copy_paste", False)
            and mods == ctrl
            and keyval in (Gdk.KEY_C, Gdk.KEY_c)
        ):
            if term.get_has_selection():
                session.copy_selection()
                term.unselect_all()
                return True
        elif (
            self.manager.config.get("smart_copy_paste", False)
            and mods == ctrl
            and keyval in (Gdk.KEY_V, Gdk.KEY_v)
        ):
            term.paste_clipboard()
            return True
        elif mods in (ctrl, ctrl_shift) and keyval in (
            Gdk.KEY_plus,
            Gdk.KEY_equal,
            Gdk.KEY_KP_Add,
        ):
            term.set_font_scale(min(3.0, term.get_font_scale() + 0.1))
            return True
        elif mods == ctrl and keyval in (Gdk.KEY_minus, Gdk.KEY_KP_Subtract):
            term.set_font_scale(max(0.5, term.get_font_scale() - 0.1))
            return True
        elif mods == ctrl and keyval in (Gdk.KEY_0, Gdk.KEY_KP_0):
            term.set_font_scale(1.0)
            return True
        return False

    def copy_selection(self):
        if self.active_session is not None:
            self.active_session.copy_selection()

    def clear_terminal(self):
        if self.active_session is not None:
            self.active_session.clear_terminal()

    def on_terminal_drop(self, session, _target, value, _x, _y):
        try:
            if not isinstance(value, Gdk.FileList):
                return False
            paths = [p for f in value.get_files() if (p := f.get_path())]
            if not paths:
                return False
            text = " ".join(shlex.quote(p) for p in paths) + " "
            session.terminal.feed_child(text.encode("utf-8"))
            session.terminal.grab_focus()
            return True
        except Exception as e:
            log("errore drop:", repr(e))
            return False

    # tema e font

    def _current_theme_colors(self):
        dark = Adw.StyleManager.get_default().get_dark()
        bg_hex, fg_hex, pal_hex = PALETTE_DARK if dark else PALETTE_LIGHT
        return dark, rgba(fg_hex), rgba(bg_hex), [rgba(c) for c in pal_hex]

    def _apply_theme_to_session(self, session):
        _, fg, bg, pal = self._current_theme_colors()
        session.apply_theme(fg, bg, pal)

    def apply_theme(self):
        if self.destroyed:
            return
        dark, fg, bg, pal = self._current_theme_colors()
        for session in self.sessions:
            session.apply_theme(fg, bg, pal)
        # Allinea il padding interno allo sfondo del terminale
        css_name = "nt-dark" if dark else "nt-light"
        other = "nt-light" if dark else "nt-dark"
        self.term_wrap.remove_css_class(other)
        self.term_wrap.add_css_class(css_name)

    def _apply_font_to_session(self, session):
        font_name = self.manager.monospace_font()
        if font_name:
            session.apply_font(Pango.FontDescription.from_string(font_name))

    def apply_font(self):
        if self.destroyed:
            return
        font_name = self.manager.monospace_font()
        if font_name:
            desc = Pango.FontDescription.from_string(font_name)
            for session in self.sessions:
                session.apply_font(desc)

    # montaggio / cambio layout live (content vs full) e massimizzazione area file

    def update_maximize_ui(self):
        if self.maximized:
            self.maximize_btn.set_icon_name("go-down-symbolic")
            self.maximize_btn.set_tooltip_text(_("restore_size_tip"))
        else:
            self.maximize_btn.set_icon_name("go-up-symbolic")
            self.maximize_btn.set_tooltip_text(_("maximize_tip"))
        self.rebuild_context_menu()

    def toggle_maximize(self):
        self.set_maximized(not self.maximized)

    def set_maximized(self, maximized):
        if self.destroyed:
            return
        maximized = bool(maximized)
        if maximized == self.maximized:
            return

        if maximized:
            if not self.is_visible() or self.paned is None:
                return
            self._pre_maximize_layout = self.layout
            # In modalità full, monta temporaneamente sotto l'area file così
            # headerbar, tab bar, sidebar e statusbar restano sempre visibili.
            if self.layout == LAYOUT_FULL:
                self.mount(LAYOUT_CONTENT)
            if self.paned is None:
                self._pre_maximize_layout = None
                return
            start = self.paned.get_start_child()
            if start is None:
                self._pre_maximize_layout = None
                return
            self.maximized = True
            self._maximized_hidden_child = start
            start.set_visible(False)
            self.update_maximize_ui()
            GLib.idle_add(self._focus_terminal_idle)
            return

        # Ripristina l'area file e il layout/altezza precedenti
        self.maximized = False
        hidden = self._maximized_hidden_child
        self._maximized_hidden_child = None
        if hidden is not None:
            try:
                hidden.set_visible(True)
            except Exception:
                pass
        if self.paned is not None:
            start = self.paned.get_start_child()
            if start is not None and not start.get_visible():
                try:
                    start.set_visible(True)
                except Exception:
                    pass

        prev_layout = self._pre_maximize_layout
        self._pre_maximize_layout = None
        cfg_layout = self.manager.config.get("layout", LAYOUT_CONTENT)
        if prev_layout == LAYOUT_FULL and cfg_layout == LAYOUT_FULL and self.layout != LAYOUT_FULL:
            self.mount(LAYOUT_FULL)

        self.update_maximize_ui()
        if self.is_visible():
            self.apply_saved_height()

    def update_layout_ui(self):
        self.update_maximize_ui()

    def detach_paned(self):
        if self.paned is None:
            return
        if self.paned_pos_handler:
            self.paned.disconnect(self.paned_pos_handler)
            self.paned_pos_handler = 0

        old_paned = self.paned
        self.paned = None
        inner = old_paned.get_start_child()

        if self.tab_overview is not None and self.tab_overview.get_child() is old_paned:
            self.tab_overview.set_child(None)
            old_paned.set_start_child(None)
            old_paned.set_end_child(None)
            if inner is not None:
                self.tab_overview.set_child(inner)
        elif self.content_toolbar_view.get_content() is old_paned:
            self.content_toolbar_view.set_content(None)
            old_paned.set_start_child(None)
            old_paned.set_end_child(None)
            if inner is not None:
                self.content_toolbar_view.set_content(inner)
        else:
            parent = old_paned.get_parent()
            if isinstance(parent, Gtk.Paned):
                if parent.get_start_child() is old_paned:
                    parent.set_start_child(None)
                    old_paned.set_start_child(None)
                    old_paned.set_end_child(None)
                    if inner is not None:
                        parent.set_start_child(inner)
                elif parent.get_end_child() is old_paned:
                    parent.set_end_child(None)
                    old_paned.set_start_child(None)
                    old_paned.set_end_child(None)
                    if inner is not None:
                        parent.set_end_child(inner)
        self.layout = None

    def mount(self, layout):
        if self.destroyed:
            return
        if self.maximized:
            self._pre_maximize_layout = None
            self.set_maximized(False)
        if layout == LAYOUT_FULL and (self.tab_overview is None or self.split_view is None):
            layout = LAYOUT_CONTENT
        if layout == self.layout and self.paned is not None:
            return

        was_visible = self.panel.get_visible()
        had_focus = self.terminal.has_focus()

        self.detach_paned()

        paned = Gtk.Paned.new(Gtk.Orientation.VERTICAL)
        paned.set_resize_start_child(True)
        paned.set_shrink_start_child(False)
        paned.set_resize_end_child(False)
        paned.set_shrink_end_child(False)
        paned.set_wide_handle(False)

        if layout == LAYOUT_FULL:
            target = self.tab_overview.get_child()
            self.tab_overview.set_child(None)
            paned.set_start_child(target)
            paned.set_end_child(self.panel)
            self.tab_overview.set_child(paned)
        else:
            # Avvolge il contenuto attuale di content_toolbar_view (compatibile anche se
            # nautilus-preview-panel ha già avvolto tab_view in un Gtk.Paned orizzontale)
            target = self.content_toolbar_view.get_content()
            self.content_toolbar_view.set_content(None)
            paned.set_start_child(target)
            paned.set_end_child(self.panel)
            self.content_toolbar_view.set_content(paned)

        self.paned = paned
        self.layout = layout
        self.paned_pos_handler = paned.connect("notify::position", self.on_paned_position)
        self.update_layout_ui()

        if was_visible:
            self.apply_saved_height()
            if had_focus:
                GLib.idle_add(self._focus_terminal_idle)

        log("montato layout", layout)

    def apply_saved_height(self):
        if self.paned is None or self.maximized or not self.panel.get_visible():
            return

        def _apply():
            if self.destroyed or self.paned is None or self.maximized or not self.panel.get_visible():
                return False
            total = self.paned.get_height()
            if total <= 0:
                return False
            desired = clamp_panel_height(self.manager.config["height"], total)
            self.applying_position = True
            try:
                self.paned.set_position(total - desired)
            finally:
                self.applying_position = False
            return False

        _apply()
        GLib.idle_add(_apply)

    def on_paned_position(self, paned, _pspec):
        if self.applying_position or self.maximized or not self.panel.get_visible():
            return
        total = paned.get_height()
        if total <= 0:
            return
        new_height = total - paned.get_position()
        if new_height < MIN_PANEL_HEIGHT:
            return
        self.manager.schedule_height_save(new_height)

    # visibilità e focus

    def is_visible(self):
        return self.panel.get_visible()

    def toggle(self):
        if self.is_visible():
            self.hide()
        else:
            self.show()

    def show(self, persist=True, grab_focus=True):
        if self.destroyed:
            return
        self.panel.set_visible(True)
        self.toggle_action.set_state(GLib.Variant("b", True))
        if persist:
            matched = match_auto_folder(
                self.active_local_dir(), self.manager.config.get("auto_folders", [])
            )
            if matched and not self.manager.config.get("visible"):
                self.auto_opened = True
            else:
                self.auto_opened = False
                if hasattr(self.manager, "set_visible_config"):
                    self.manager.set_visible_config(True)
        self.apply_saved_height()
        self.update_pin_ui()

        current_dir = self.active_local_dir()
        pending = self.pending_dir
        self.pending_dir = None
        target_dir = current_dir if current_dir is not None else pending
        if self.shell_pid is None and not self.spawning:
            self.spawn_shell(target_dir)
        elif target_dir is not None:
            self.sync_nautilus_to_terminal(target_dir)

        if grab_focus:
            GLib.idle_add(self._focus_terminal_idle)

    def hide(self, persist=True):
        if self.destroyed:
            return
        if self.is_search_open():
            self.close_search(focus_terminal=False)
        if self.maximized:
            self.set_maximized(False)
        self.panel.set_visible(False)
        self.toggle_action.set_state(GLib.Variant("b", False))
        if persist:
            self.auto_opened = False
            if hasattr(self.manager, "set_visible_config"):
                self.manager.set_visible_config(False)
        self.restore_nautilus_focus()

    def update_pin_ui(self):
        if self.destroyed or not hasattr(self, "pin_btn"):
            return
        cur_dir = self.active_local_dir()
        matched = match_auto_folder(cur_dir, self.manager.config.get("auto_folders", []))
        self.updating_pin_btn = True
        try:
            self.pin_btn.set_sensitive(cur_dir is not None)
            self.pin_btn.set_active(matched is not None)
            if matched is not None:
                name = os.path.basename(matched) or matched
                self.pin_btn.set_tooltip_text(_("unpin_folder_tip", name=name))
            else:
                self.pin_btn.set_tooltip_text(_("pin_folder_tip"))
        finally:
            self.updating_pin_btn = False

    def on_pin_toggled(self, btn):
        if self.updating_pin_btn or self.destroyed:
            return
        cur_dir = self.active_local_dir()
        if not cur_dir:
            self.update_pin_ui()
            return
        if btn.get_active():
            if hasattr(self.manager, "add_auto_folder"):
                self.manager.add_auto_folder(cur_dir)
            self.auto_opened = True
            self.last_location_path = norm_path(cur_dir)
        else:
            matched = match_auto_folder(cur_dir, self.manager.config.get("auto_folders", []))
            if matched and hasattr(self.manager, "remove_auto_folder"):
                self.manager.remove_auto_folder(matched)
            self.auto_opened = False
        self.update_pin_ui()

    def apply_folder_visibility(self, cur_dir):
        if self.destroyed:
            return
        norm_cur = norm_path(cur_dir) if cur_dir else None
        if norm_cur == self.last_location_path:
            return
        self.last_location_path = norm_cur
        self.update_pin_ui()
        if self.manager.config.get("visible"):
            return
        matched = match_auto_folder(norm_cur, self.manager.config.get("auto_folders", []))
        if matched is not None:
            if not self.is_visible():
                self.auto_opened = True
                self.show(persist=False, grab_focus=False)
        elif self.auto_opened and self.is_visible() and not self.navigating_from_terminal:
            self.auto_opened = False
            self.hide(persist=False)

    def _focus_terminal_idle(self):
        if not self.destroyed and self.panel.get_visible() and self.terminal is not None:
            self.terminal.grab_focus()
        return False

    def restore_nautilus_focus(self):
        slot = active_slot_of(self.win)
        if slot is None:
            return
        fv = find_by_type(slot, "NautilusFilesView")
        target = fv if fv is not None else slot
        try:
            target.grab_focus()
        except Exception:
            pass

    # ciclo di vita shell (delegato alla sessione attiva / per sessione)

    def _is_silent_cd_ready(self):
        return bool(self.active_session is not None and self.active_session.is_silent_cd_ready())

    def spawn_shell(self, working_dir):
        if self.active_session is not None:
            self.active_session.spawn_shell(working_dir)

    def on_session_exited(self, session, status):
        log("shell terminata status=", status)
        if self.destroyed or session not in self.sessions:
            return
        if session.detaching:
            session.detaching = False
            return
        if len(self.sessions) > 1:
            self.close_tab(session)
            return
        session._stop_proxy_watch()
        session.proxy_socket = None
        session.proxy_pid = None
        session.shell_pid = None
        session.attach_pid = None
        session.spawning = False
        session._attach_spawned = False
        session._proxy_ready = False
        session.cleanup_silent_state()
        session.current_term_dir = None
        session.pending_dir = None
        session.recent_pushed_dirs.clear()
        self.update_header_tabs()
        if self.panel.get_visible():
            self.hide()

    def is_shell_idle(self):
        return bool(self.active_session is not None and self.active_session.is_shell_idle())

    # aggancio ai segnali di Nautilus

    def connect_nautilus_signals(self):
        self.win_active_slot_handler = self.win.connect(
            "notify::active-slot", self.on_active_slot_changed
        )
        self.win_action_state_handler = 0
        try:
            self.win_action_state_handler = self.win.connect(
                "action-state-changed", self.on_window_action_state_changed
            )
        except TypeError:
            pass
        self.tab_attached_handler = self.tab_view.connect(
            "page-attached",
            lambda _tv, page, _pos: self.attach_slot(page.get_child()),
        )
        self.tab_selected_handler = self.tab_view.connect(
            "notify::selected-page", self.on_tab_selected_page_changed
        )
        for i in range(self.tab_view.get_n_pages()):
            self.attach_slot(self.tab_view.get_nth_page(i).get_child())

    def on_tab_selected_page_changed(self, _tab_view, _pspec):
        if self.destroyed:
            return
        if self.maximized:
            self.set_maximized(False)

    def on_window_action_state_changed(self, _win, action_name, state):
        if self.destroyed or not self.maximized:
            return
        if action_name == "nsv-toggle":
            self.set_maximized(False)
        elif action_name == "npp-toggle":
            try:
                if state is not None and state.get_boolean():
                    self.set_maximized(False)
            except Exception:
                pass

    def attach_slot(self, slot):
        if slot is None or type_name(slot) != "NautilusWindowSlot":
            return
        key = hash(slot)
        if key in self.attached_slots:
            return
        handler_id = slot.connect("notify::location", self.on_slot_location_changed)
        self.attached_slots[key] = handler_id
        slot.weak_ref(self._forget_slot, key)

    def _forget_slot(self, key):
        self.attached_slots.pop(key, None)

    def active_local_dir(self):
        return gfile_to_local_path(slot_location(active_slot_of(self.win)))

    def _needs_location_tracking(self):
        return (
            self.is_visible()
            or any(s.shell_pid is not None or s.spawning for s in self.sessions)
            or self.auto_opened
            or bool(self.manager.config.get("auto_folders"))
        )

    def on_active_slot_changed(self, _win, _pspec):
        try:
            slot = active_slot_of(self.win)
            if slot is not None:
                self.attach_slot(slot)
            if self.maximized and not self.navigating_from_terminal:
                self.set_maximized(False)
            if not self._needs_location_tracking():
                self.last_location_path = None
                return
            # Su Ctrl+T il nuovo slot ha inizialmente location=None finché non carica:
            # ignoriamo questo stato transitorio per evitare falsi hide() con i pin.
            gfile = slot_location(slot)
            if slot is not None and gfile is None:
                return
            self.handle_nautilus_dir_change(gfile_to_local_path(gfile))
        except Exception as e:
            log("errore in on_active_slot_changed:", repr(e))

    def on_slot_location_changed(self, slot, _pspec):
        try:
            if slot is not active_slot_of(self.win):
                return
            if not self._needs_location_tracking():
                self.last_location_path = None
                return
            self.handle_nautilus_dir_change(gfile_to_local_path(slot_location(slot)))
        except Exception as e:
            log("errore in on_slot_location_changed:", repr(e))

    # sincronizzazione bidirezionale (solo sulla sessione attiva)

    def handle_nautilus_dir_change(self, path):
        self.apply_folder_visibility(path)
        if path is None or self.active_session is None:
            return
        if self.active_session.shell_pid is None and not self.active_session.spawning:
            return
        if not self.panel.get_visible() or self.active_session.spawning:
            self.active_session.pending_dir = path
            return
        self.sync_nautilus_to_terminal(path)

    def _record_pushed_dir(self, path):
        if self.active_session is not None:
            self.active_session.record_pushed_dir(path)

    def _consume_pushed_dir(self, normed):
        return bool(
            self.active_session is not None and self.active_session.consume_pushed_dir(normed)
        )

    def sync_nautilus_to_terminal(self, path):
        session = self.active_session
        if session is None or not path or session.shell_pid is None or not os.path.isdir(path):
            return
        target = norm_path(path)
        if target == norm_path(session.current_term_dir):
            return
        if not self.is_shell_idle():
            log("shell occupata: salto cd verso", path)
            return

        session.record_pushed_dir(path)
        session.current_term_dir = path
        self.update_header_tabs()
        log("Nautilus -> Terminale:", path)
        if (
            self.manager.config.get("silent_cd", True)
            and session.is_silent_cd_ready()
            and session.send_silent_cd(path)
        ):
            return
        session.terminal.feed_child(build_cd_command(path))

    def _read_terminal_dir_uri(self):
        return self.active_session.read_dir_uri() if self.active_session is not None else None

    def on_session_dir_changed(self, session):
        try:
            if self.destroyed or session.destroyed:
                return
            uri = session.read_dir_uri()
            path = local_path_from_term_uri(uri, self.local_hosts)
            if not path or not os.path.isdir(path):
                return

            session.current_term_dir = path
            self.update_header_tabs()

            normed = norm_path(path)
            if session.consume_pushed_dir(normed):
                return

            # Solo la scheda terminale attiva guida Nautilus; le schede in background non spostano i file
            if session is not self.active_session or not self.panel.get_visible():
                return

            slot = active_slot_of(self.win)
            if slot is None:
                return
            slot_path = gfile_to_local_path(slot_location(slot))
            if normed == norm_path(slot_path):
                return

            had_focus = session.terminal.has_focus()
            target_uri = Gio.File.new_for_path(path).get_uri()
            log("Terminale -> Nautilus:", path)
            self.navigating_from_terminal = True
            try:
                slot.activate_action("slot.open-location", GLib.Variant("s", target_uri))
            finally:
                self.navigating_from_terminal = False
            if had_focus:
                # Nautilus sposta il focus sulla nuova vista file al caricamento:
                # lo manteniamo nel terminale così si può continuare a digitare.
                GLib.idle_add(self._focus_terminal_idle)
                GLib.timeout_add(120, self._focus_terminal_idle)
        except Exception as e:
            log("errore in on_session_dir_changed:", repr(e))

    # cleanup

    def on_window_destroy(self, _win):
        self.cleanup()

    def cleanup(self):
        if self.destroyed:
            return
        if self.maximized:
            self.set_maximized(False)
        self.destroyed = True
        for session in list(self.sessions):
            session.cleanup()
        self.sessions.clear()
        self.active_session = None
        if self.paned is not None and self.paned_pos_handler:
            try:
                self.paned.disconnect(self.paned_pos_handler)
            except Exception:
                pass
            self.paned_pos_handler = 0
        win = self.win
        for attr in ("win_destroy_handler", "win_active_slot_handler", "win_action_state_handler"):
            hid = getattr(self, attr, 0)
            if win is not None and hid:
                try:
                    win.disconnect(hid)
                except Exception:
                    pass
                setattr(self, attr, 0)
        tv = self.tab_view
        for attr in ("tab_attached_handler", "tab_selected_handler"):
            hid = getattr(self, attr, 0)
            if tv is not None and hid:
                try:
                    tv.disconnect(hid)
                except Exception:
                    pass
                setattr(self, attr, 0)
        self.win = None
        self.tab_overview = None
        self.split_view = None
        self.content_toolbar_view = None
        self.tab_view = None
        self.paned = None
        if win is not None:
            self.manager.forget_window(win)


# --- gestore globale ------------------------------------------------------------------


class TerminalManager:
    def __init__(self):
        self.config = load_config()
        self.windows = {}  # hash(win) -> WindowTerminal
        self.app = None
        self.css_installed = False
        self.save_height_source = 0

        self.iface_settings = None
        try:
            self.iface_settings = Gio.Settings.new("org.gnome.desktop.interface")
            self.iface_settings.connect("changed::monospace-font-name", self.on_font_changed)
        except Exception as e:
            log("impossibile leggere org.gnome.desktop.interface:", repr(e))

        self.style_manager = Adw.StyleManager.get_default()
        self.style_manager.connect("notify::dark", self.on_theme_changed)

        GLib.idle_add(self.attach_to_app)

    def install_css(self):
        if self.css_installed:
            return
        display = Gdk.Display.get_default()
        if display is None:
            return
        provider = Gtk.CssProvider()
        dark_bg, _, _ = PALETTE_DARK
        light_bg, _, _ = PALETTE_LIGHT
        css = (
            PANEL_CSS
            + f".nt-terminal-wrap.nt-dark {{ background-color: {dark_bg}; }}\n"
            + f".nt-terminal-wrap.nt-light {{ background-color: {light_bg}; }}\n"
        )
        provider.load_from_string(css)
        Gtk.StyleContext.add_provider_for_display(
            display,
            provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )
        self.css_installed = True

    def monospace_font(self):
        if self.iface_settings is None:
            return None
        try:
            return self.iface_settings.get_string("monospace-font-name")
        except Exception:
            return None

    def attach_to_app(self):
        app = Gio.Application.get_default()
        if app is None:
            return True
        self.app = app
        self.install_css()
        app.connect("window-added", lambda _a, win: self.attach_window(win))
        app.connect("window-removed", self.on_window_removed)
        for win in app.get_windows():
            self.attach_window(win)
        log("collegato all'applicazione", app.get_application_id())
        return False

    def on_window_removed(self, _app, win):
        wt = self.windows.get(hash(win))
        if wt is not None:
            wt.cleanup()

    def attach_window(self, win):
        try:
            if type_name(win) != "NautilusWindow":
                return
            key = hash(win)
            if key in self.windows:
                return
            anchors = find_layout_anchors(win)
            if anchors is None:
                log("ancoraggi non trovati nella finestra", id(win))
                return
            self.windows[key] = WindowTerminal(self, win, anchors)
        except Exception as e:
            log("errore in attach_window:", repr(e))

    def forget_window(self, win):
        self.windows.pop(hash(win), None)

    def set_visible_config(self, visible):
        visible = bool(visible)
        if self.config.get("visible") != visible:
            self.config["visible"] = visible
            save_config(self.config)

    def add_auto_folder(self, path):
        nf = norm_path(path)
        if not nf:
            return
        folders = list(self.config.get("auto_folders") or [])
        if nf not in folders:
            folders.append(nf)
        self.config["auto_folders"] = folders
        self.config["visible"] = False
        save_config(self.config)
        for wt in list(self.windows.values()):
            wt.update_pin_ui()

    def remove_auto_folder(self, path):
        nf = norm_path(path)
        folders = [f for f in (self.config.get("auto_folders") or []) if norm_path(f) != nf]
        self.config["auto_folders"] = folders
        save_config(self.config)
        for wt in list(self.windows.values()):
            wt.update_pin_ui()

    def active_window_terminal(self):
        if self.app is None:
            return None
        win = self.app.get_active_window()
        if win is None:
            return None
        return self.windows.get(hash(win))

    def toggle_active(self):
        wt = self.active_window_terminal()
        if wt is not None:
            wt.toggle()

    def toggle_silent_cd(self):
        new_val = not bool(self.config.get("silent_cd", True))
        self.config["silent_cd"] = new_val
        save_config(self.config)
        for wt in list(self.windows.values()):
            try:
                wt.sync_action_states()
            except Exception as e:
                log("errore sync silent_cd:", repr(e))

    def toggle_smart_copy_paste(self):
        new_val = not bool(self.config.get("smart_copy_paste", False))
        self.config["smart_copy_paste"] = new_val
        save_config(self.config)
        for wt in list(self.windows.values()):
            try:
                wt.sync_action_states()
            except Exception as e:
                log("errore sync smart_copy_paste:", repr(e))

    def toggle_layout(self):
        new_layout = (
            LAYOUT_FULL if self.config["layout"] == LAYOUT_CONTENT else LAYOUT_CONTENT
        )
        self.config["layout"] = new_layout
        save_config(self.config)
        for wt in list(self.windows.values()):
            try:
                wt.mount(new_layout)
            except Exception as e:
                log("errore cambio layout:", repr(e))

    def schedule_height_save(self, new_height):
        self.config["height"] = max(MIN_PANEL_HEIGHT, int(new_height))
        if self.save_height_source:
            GLib.source_remove(self.save_height_source)
        self.save_height_source = GLib.timeout_add(400, self._flush_height_save)

    def _flush_height_save(self):
        self.save_height_source = 0
        save_config(self.config)
        return False

    def on_theme_changed(self, *_args):
        for wt in list(self.windows.values()):
            try:
                wt.apply_theme()
            except Exception as e:
                log("errore cambio tema:", repr(e))

    def on_font_changed(self, *_args):
        for wt in list(self.windows.values()):
            try:
                wt.apply_font()
            except Exception as e:
                log("errore cambio font:", repr(e))


_manager = None


def manager():
    global _manager
    if _manager is None:
        _manager = TerminalManager()
    return _manager


class NautilusTerminalExtension(GObject.GObject, Nautilus.MenuProvider):
    def __init__(self):
        super().__init__()
        manager()

    def get_background_items(self, _current_folder):
        return []

    def get_file_items(self, _files):
        return []
