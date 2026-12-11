# Nautilus Checksums — calcolo e verifica rapida di hash crittografici da menu
# contestuale (stile Dolphin, 100% API ufficiale Nautilus 4.1 `MenuProvider`).
#
# Funzionalità:
# - selezione singola di un file locale: voce «Checksum…» nel menu contestuale;
# - calcolo in singolo passaggio (streaming a blocchi da 1 MiB con `hashlib` puro,
#   zero dipendenze esterne) di SHA-256, SHA-512, SHA-1, MD5 e BLAKE2b in background
#   con barra di avanzamento live e pulsante Annulla;
# - righe Adwaita con hash selezionabili in font monospace, copia con un clic e
#   feedback visivo (toast + spunta temporanea);
# - sezione «Verifica» con pulsante Incolla e riconoscimento automatico dell'algoritmo
#   dalla lunghezza (supporta hash grezzi, maiuscolo/minuscolo, output GNU `sha256sum`
#   e formato BSD `SHA256 (file) = <hex>`);
# - eseguibile anche standalone: `python3 extensions/nautilus_checksums.py /path/to/file`.

import hashlib
import locale
import os
import re
import sys
import threading
import time

import gi

gi.require_version("GObject", "2.0")
gi.require_version("Gio", "2.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Pango", "1.0")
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
)

DEBUG = bool(os.environ.get("NCHK_DEBUG"))

CHUNK_SIZE = 1024 * 1024  # 1 MiB

# Ordine di visualizzazione: (chiave_hashlib, etichetta_ui, lunghezza_hex)
ALGORITHMS = (
    ("sha256", "SHA-256", 64),
    ("sha512", "SHA-512", 128),
    ("sha1", "SHA-1", 40),
    ("md5", "MD5", 32),
    ("blake2b", "BLAKE2b", 128),
)

_RECOGNIZED_HEX_LENGTHS = frozenset(hex_len for _k, _lbl, hex_len in ALGORITHMS)
_HEX_RE = re.compile(r"^[0-9a-fA-F]+$")
_BSD_LINE_RE = re.compile(r"^[A-Za-z0-9_-]+\s*\(.*\)\s*=\s*([0-9a-fA-F]+)\s*$")
_PREFIX_LINE_RE = re.compile(
    r"^(?:md5|sha-?1|sha2?-?256|sha2?-?512|blake2b?(?:-\d+)?)\s*[:=]\s*([0-9a-fA-F]+)\s*$",
    re.IGNORECASE,
)

DIALOG_CSS = """
.nchk-content {
    padding: 16px;
}
.nchk-file-card {
    padding: 12px 14px;
}
.nchk-progress-card {
    padding: 10px 14px;
}
row.nchk-hash-row label.subtitle {
    font-family: monospace;
    font-size: 0.9em;
    letter-spacing: 0.01em;
}
row.nchk-hash-row.nchk-row-matched {
    background-color: alpha(var(--success-color, #2ec27e), 0.14);
}
row.nchk-verify-entry text {
    font-family: monospace;
}
.nchk-status-banner {
    padding: 10px 14px;
    border-radius: 10px;
}
.nchk-status-match {
    background-color: alpha(var(--success-color, #2ec27e), 0.16);
    color: var(--success-color, #26a269);
}
.nchk-status-mismatch {
    background-color: alpha(var(--error-color, #e01b24), 0.14);
    color: var(--error-color, #c01c28);
}
.nchk-status-invalid {
    background-color: alpha(var(--warning-color, #e5a50a), 0.16);
    color: var(--warning-color, #ae7b03);
}
.nchk-status-pending {
    background-color: alpha(currentColor, 0.06);
}
.nchk-copy-ok {
    color: var(--success-color, #26a269);
}
"""

TRANSLATIONS = {
    "en": {
        "menu_checksums": "Checksums…",
        "menu_checksums_tip": "Calculate and verify cryptographic hashes (SHA-256, SHA-512, SHA-1, MD5, BLAKE2b)",
        "window_title": "Checksums",
        "group_checksums": "Checksums",
        "group_verify": "Verify",
        "verify_placeholder": "Paste expected hash or sha256sum line",
        "paste_tooltip": "Paste from clipboard",
        "clear_tooltip": "Clear",
        "copy_tooltip": "Copy {alg}",
        "copied_toast": "{alg} copied to clipboard",
        "calculating": "Calculating…",
        "calculating_pct": "Calculating checksums… {pct}%",
        "btn_cancel": "Cancel",
        "btn_recalculate": "Recalculate",
        "status_cancelled": "Calculation cancelled",
        "status_error": "Could not read file: {error}",
        "verify_waiting": "Waiting for checksums…",
        "verify_match": "Matches {alg}",
        "verify_mismatch": "Does not match {algs}",
        "verify_invalid": "Unrecognized checksum format or length",
        "size_with_bytes": "{human} ({bytes} bytes)",
        "size_bytes_only": "{bytes} bytes",
        "size_one_byte": "1 byte",
    },
    "it": {
        "menu_checksums": "Checksum…",
        "menu_checksums_tip": "Calcola e verifica gli hash crittografici (SHA-256, SHA-512, SHA-1, MD5, BLAKE2b)",
        "window_title": "Checksum",
        "group_checksums": "Checksum",
        "group_verify": "Verifica",
        "verify_placeholder": "Incolla l'hash atteso o una riga sha256sum",
        "paste_tooltip": "Incolla dagli appunti",
        "clear_tooltip": "Cancella",
        "copy_tooltip": "Copia {alg}",
        "copied_toast": "{alg} copiato negli appunti",
        "calculating": "Calcolo…",
        "calculating_pct": "Calcolo checksum… {pct}%",
        "btn_cancel": "Annulla",
        "btn_recalculate": "Ricalcola",
        "status_cancelled": "Calcolo annullato",
        "status_error": "Impossibile leggere il file: {error}",
        "verify_waiting": "In attesa dei checksum…",
        "verify_match": "Corrisponde a {alg}",
        "verify_mismatch": "Non corrisponde a {algs}",
        "verify_invalid": "Formato o lunghezza del checksum non riconosciuti",
        "size_with_bytes": "{human} ({bytes} byte)",
        "size_bytes_only": "{bytes} byte",
        "size_one_byte": "1 byte",
    },
    "fr": {
        "menu_checksums": "Sommes de contrôle…",
        "menu_checksums_tip": "Calculer et vérifier les empreintes cryptographiques (SHA-256, SHA-512, SHA-1, MD5, BLAKE2b)",
        "window_title": "Sommes de contrôle",
        "group_checksums": "Empreintes",
        "group_verify": "Vérifier",
        "verify_placeholder": "Coller une empreinte attendue ou une ligne sha256sum",
        "paste_tooltip": "Coller depuis le presse-papiers",
        "clear_tooltip": "Effacer",
        "copy_tooltip": "Copier {alg}",
        "copied_toast": "{alg} copié dans le presse-papiers",
        "calculating": "Calcul…",
        "calculating_pct": "Calcul des empreintes… {pct}%",
        "btn_cancel": "Annuler",
        "btn_recalculate": "Recalculer",
        "status_cancelled": "Calcul annulé",
        "status_error": "Impossible de lire le fichier : {error}",
        "verify_waiting": "En attente des empreintes…",
        "verify_match": "Correspond à {alg}",
        "verify_mismatch": "Ne correspond pas à {algs}",
        "verify_invalid": "Format ou longueur d’empreinte non reconnu",
        "size_with_bytes": "{human} ({bytes} octets)",
        "size_bytes_only": "{bytes} octets",
        "size_one_byte": "1 octet",
    },
    "de": {
        "menu_checksums": "Prüfsummen…",
        "menu_checksums_tip": "Kryptografische Prüfsummen berechnen und prüfen (SHA-256, SHA-512, SHA-1, MD5, BLAKE2b)",
        "window_title": "Prüfsummen",
        "group_checksums": "Prüfsummen",
        "group_verify": "Überprüfen",
        "verify_placeholder": "Erwarteten Hash oder sha256sum-Zeile einfügen",
        "paste_tooltip": "Aus der Zwischenablage einfügen",
        "clear_tooltip": "Leeren",
        "copy_tooltip": "{alg} kopieren",
        "copied_toast": "{alg} in die Zwischenablage kopiert",
        "calculating": "Berechne…",
        "calculating_pct": "Prüfsummen werden berechnet… {pct}%",
        "btn_cancel": "Abbrechen",
        "btn_recalculate": "Neu berechnen",
        "status_cancelled": "Berechnung abgebrochen",
        "status_error": "Datei konnte nicht gelesen werden: {error}",
        "verify_waiting": "Warte auf Prüfsummen…",
        "verify_match": "Stimmt mit {alg} überein",
        "verify_mismatch": "Stimmt nicht mit {algs} überein",
        "verify_invalid": "Unbekanntes Prüfsummenformat oder falsche Länge",
        "size_with_bytes": "{human} ({bytes} Bytes)",
        "size_bytes_only": "{bytes} Bytes",
        "size_one_byte": "1 Byte",
    },
    "es": {
        "menu_checksums": "Sumas de verificación…",
        "menu_checksums_tip": "Calcular y verificar hashes criptográficos (SHA-256, SHA-512, SHA-1, MD5, BLAKE2b)",
        "window_title": "Sumas de verificación",
        "group_checksums": "Sumas de verificación",
        "group_verify": "Verificar",
        "verify_placeholder": "Pega el hash esperado o una línea de sha256sum",
        "paste_tooltip": "Pegar desde el portapapeles",
        "clear_tooltip": "Limpiar",
        "copy_tooltip": "Copiar {alg}",
        "copied_toast": "{alg} copiado al portapapeles",
        "calculating": "Calculando…",
        "calculating_pct": "Calculando sumas… {pct}%",
        "btn_cancel": "Cancelar",
        "btn_recalculate": "Recalcular",
        "status_cancelled": "Cálculo cancelado",
        "status_error": "No se pudo leer el archivo: {error}",
        "verify_waiting": "Esperando las sumas de verificación…",
        "verify_match": "Coincide con {alg}",
        "verify_mismatch": "No coincide con {algs}",
        "verify_invalid": "Formato o longitud de suma de verificación no reconocidos",
        "size_with_bytes": "{human} ({bytes} bytes)",
        "size_bytes_only": "{bytes} bytes",
        "size_one_byte": "1 byte",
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


def _decimal_point():
    try:
        return locale.localeconv().get("decimal_point") or "."
    except Exception:
        return "."


def log(*args):
    if DEBUG:
        print("[checksums]", *args, file=sys.stderr, flush=True)


# --- logica pura (testabile senza GUI né Nautilus) ------------------------------------


def format_size(nbytes, decimal_point=None):
    """Formatta i byte in unità SI (come GNOME Files)."""
    if nbytes < 0:
        return ""
    if nbytes < 1000:
        return f"{nbytes} B"
    dec = _decimal_point() if decimal_point is None else decimal_point
    units = ("kB", "MB", "GB", "TB", "PB")
    val = float(nbytes)
    for unit in units:
        val /= 1000.0
        if val < 1000.0 or unit == units[-1]:
            if val >= 100.0:
                return f"{val:.0f} {unit}"
            return f"{val:.1f} {unit}".replace(".", dec)
    return f"{nbytes} B"


def format_size_detail(nbytes, lang=None, decimal_point=None):
    """Restituisce la stringa leggibile + conteggio esatto di byte."""
    if nbytes < 0:
        return ""
    if nbytes == 1:
        return _("size_one_byte", lang=lang)
    exact = f"{nbytes:,}"
    if nbytes < 1000:
        return _("size_bytes_only", lang=lang, bytes=exact)
    human = format_size(nbytes, decimal_point=decimal_point)
    return _("size_with_bytes", lang=lang, human=human, bytes=exact)


def compute_file_checksums(path, progress_cb=None, cancel_event=None, chunk_size=CHUNK_SIZE):
    """Calcola in un singolo passaggio tutti gli hash definiti in `ALGORITHMS`.

    - `progress_cb(bytes_read, total_bytes)`: invocato dopo ogni blocco letto.
    - `cancel_event`: `threading.Event` opzionale; se impostato, interrompe subito e
      restituisce `None`.
    Restituisce `dict[str, str]` (chiavi lowercase: `sha256`, `sha512`, `sha1`, `md5`,
    `blake2b`) oppure `None` se annullato.
    """
    if cancel_event is not None and cancel_event.is_set():
        return None

    total_bytes = os.path.getsize(path)
    hashers = {key: hashlib.new(key) for key, _label, _hex_len in ALGORITHMS}
    bytes_read = 0
    reported = False

    with open(path, "rb") as f:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                return None
            chunk = f.read(chunk_size)
            if not chunk:
                break
            for h in hashers.values():
                h.update(chunk)
            bytes_read += len(chunk)
            if progress_cb is not None:
                progress_cb(bytes_read, total_bytes)
                reported = True

    if cancel_event is not None and cancel_event.is_set():
        return None
    if progress_cb is not None and not reported:
        progress_cb(bytes_read, total_bytes)

    return {key: h.hexdigest() for key, h in hashers.items()}


def parse_hash_input(text):
    """Estrae un digest esadecimale normalizzato (lowercase) dall'input utente.

    Supporta:
    - hash grezzo (maiuscolo/minuscolo, con spazi o a capo);
    - formato GNU coreutils (`<hex>  filename`, `<hex> *filename`, `\\<hex>  filename`);
    - formato BSD / OpenSSL (`SHA256 (file.iso) = <hex>`, `MD5(file)= <hex>`);
    - formato con prefisso algoritmo (`sha256:<hex>`, `sha256=<hex>`).

    Restituisce `str` lowercase oppure `None` se vuoto o non riconosciuto come hex.
    """
    if not text or not isinstance(text, str):
        return None
    stripped = text.strip()
    if not stripped:
        return None

    # Gestione eventuale hash spezzato su più righe senza altri token
    lines = [ln.strip() for ln in stripped.splitlines() if ln.strip()]
    if len(lines) > 1:
        joined = "".join(lines)
        if _HEX_RE.fullmatch(joined) and len(joined) in _RECOGNIZED_HEX_LENGTHS:
            return joined.lower()
    line = lines[0]

    # 1. Formato BSD / OpenSSL: `SHA256 (filename) = <hex>`
    m_bsd = _BSD_LINE_RE.match(line)
    if m_bsd:
        return m_bsd.group(1).lower()

    # 2. Formato con prefisso esplicito: `sha256:<hex>` o `sha256=<hex>`
    m_pref = _PREFIX_LINE_RE.match(line)
    if m_pref:
        return m_pref.group(1).lower()

    # 3. Token singolo oppure formato GNU coreutils (`<hex>  filename` / `<hex> *filename`)
    cleaned = line[1:] if line.startswith("\\") else line
    parts = cleaned.split()
    if not parts:
        return None

    if len(parts) == 1:
        token = parts[0]
        return token.lower() if _HEX_RE.fullmatch(token) else None

    # Hash raggruppato con spazi (es. `a1b2 c3d4 ...`) se l'unione ha lunghezza nota
    compact = "".join(parts)
    if _HEX_RE.fullmatch(compact) and len(compact) in _RECOGNIZED_HEX_LENGTHS:
        return compact.lower()

    # Linea GNU `sha256sum`: il primo token deve essere hex sufficientemente lungo
    first = parts[0]
    if _HEX_RE.fullmatch(first) and len(first) >= 16:
        return first.lower()

    return None


def verify_checksum(text, computed):
    """Confronta `text` (input utente) con il dizionario `computed`.

    Restituisce una tupla:
    - `("empty", None)` se `text` è vuoto o solo spazi;
    - `("invalid", None)` se non è un hex valido o la lunghezza non corrisponde
      ad alcun algoritmo supportato;
    - `("match", alg_name)` se corrisponde a uno degli hash calcolati (es. `"SHA-256"`);
    - `("mismatch", expected_algs)` se la lunghezza è riconosciuta ma nessun algoritmo
      compatibile corrisponde (es. `["SHA-256"]` o `["SHA-512", "BLAKE2b"]`).
    """
    if not text or not isinstance(text, str) or not text.strip():
        return ("empty", None)

    digest = parse_hash_input(text)
    if digest is None:
        return ("invalid", None)

    candidates = [
        (key, label) for key, label, hex_len in ALGORITHMS if hex_len == len(digest)
    ]
    if not candidates:
        return ("invalid", None)

    computed_map = computed or {}
    for key, label in candidates:
        val = computed_map.get(key)
        if val is None:
            val = computed_map.get(label)
        if isinstance(val, str) and val.lower() == digest:
            return ("match", label)

    return ("mismatch", [label for _key, label in candidates])


def extract_local_file(files):
    """Restituisce il percorso locale se `files` contiene esattamente 1 file regolare
    locale (`file://`), altrimenti `None`."""
    if not files or len(files) != 1:
        return None
    f = files[0]
    if f.get_uri_scheme() != "file":
        return None
    if f.is_directory():
        return None
    gfile = f.get_location()
    path = gfile.get_path() if gfile is not None else None
    if not path or not os.path.isfile(path):
        return None
    return path


# --- UI GTK4 / Adwaita ----------------------------------------------------------------

_CSS_INSTALLED = False


def install_css():
    global _CSS_INSTALLED
    if _CSS_INSTALLED:
        return
    display = Gdk.Display.get_default()
    if display is None:
        return
    provider = Gtk.CssProvider()
    provider.load_from_string(DIALOG_CSS)
    Gtk.StyleContext.add_provider_for_display(
        display,
        provider,
        Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
    )
    _CSS_INSTALLED = True


class ChecksumsWindow(Adw.Window):
    def __init__(self, parent, path):
        super().__init__(
            title=_("window_title"),
            default_width=580,
            default_height=-1,
        )
        if parent is not None:
            self.set_transient_for(parent)

        self.path = os.path.abspath(path)
        self.file_name = os.path.basename(self.path) or self.path
        self.folder_path = os.path.dirname(self.path)
        self.computed = None
        self.closed = False
        self._generation = 0
        self.cancel_event = threading.Event()
        self._work_idle_source = 0
        self._work_file = None
        self._copy_timers = {}
        self.hash_rows = {}
        self.copy_buttons = {}
        self.last_verify_result = ("empty", None)

        install_css()
        self._build_ui()
        self._connect_shortcuts()
        self.connect("close-request", self._on_close_request)
        self._start_calculation()

    def _build_ui(self):
        self.toast_overlay = Adw.ToastOverlay()
        self.set_content(self.toast_overlay)

        toolbar_view = Adw.ToolbarView()
        self.toast_overlay.set_child(toolbar_view)

        header = Adw.HeaderBar()
        self.title_widget = Adw.WindowTitle(
            title=_("window_title"),
            subtitle=self.file_name,
        )
        header.set_title_widget(self.title_widget)
        toolbar_view.add_top_bar(header)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_propagate_natural_height(True)
        scroll.set_max_content_height(720)
        toolbar_view.set_content(scroll)

        clamp = Adw.Clamp(maximum_size=620)
        scroll.set_child(clamp)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        content.add_css_class("nchk-content")
        clamp.set_child(content)

        # 1. Scheda info file
        content.append(self._build_file_card())

        # 2. Barra di avanzamento / stato calcolo (nascosta a fine calcolo)
        self.progress_card = self._build_progress_card()
        content.append(self.progress_card)

        # 3. Gruppo Checksums (SHA-256, SHA-512, SHA-1, MD5, BLAKE2b)
        hashes_group = Adw.PreferencesGroup(
            title=GLib.markup_escape_text(_("group_checksums"))
        )
        for key, label, _hex_len in ALGORITHMS:
            row = Adw.ActionRow(
                title=GLib.markup_escape_text(label),
                subtitle=_("calculating"),
            )
            row.add_css_class("property")
            row.add_css_class("nchk-hash-row")
            row.set_subtitle_selectable(True)
            row.set_subtitle_lines(0)

            copy_btn = Gtk.Button.new_from_icon_name("edit-copy-symbolic")
            copy_btn.add_css_class("flat")
            copy_btn.set_valign(Gtk.Align.CENTER)
            copy_btn.set_sensitive(False)
            copy_btn.set_tooltip_text(_("copy_tooltip", alg=label))
            copy_btn.connect("clicked", self._on_copy_clicked, key, label)
            row.add_suffix(copy_btn)

            hashes_group.add(row)
            self.hash_rows[key] = row
            self.copy_buttons[key] = copy_btn

        content.append(hashes_group)

        # 4. Gruppo Verifica (incolla hash o riga sha256sum)
        verify_group = Adw.PreferencesGroup(
            title=GLib.markup_escape_text(_("group_verify"))
        )

        self.verify_entry = Adw.EntryRow(title=_("verify_placeholder"))
        self.verify_entry.add_css_class("nchk-verify-entry")
        self.verify_entry.connect("changed", self._on_verify_changed)

        self.clear_btn = Gtk.Button.new_from_icon_name("edit-clear-symbolic")
        self.clear_btn.add_css_class("flat")
        self.clear_btn.set_valign(Gtk.Align.CENTER)
        self.clear_btn.set_visible(False)
        self.clear_btn.set_tooltip_text(_("clear_tooltip"))
        self.clear_btn.connect("clicked", lambda *_: self.verify_entry.set_text(""))
        self.verify_entry.add_suffix(self.clear_btn)

        self.paste_btn = Gtk.Button.new_from_icon_name("edit-paste-symbolic")
        self.paste_btn.add_css_class("flat")
        self.paste_btn.set_valign(Gtk.Align.CENTER)
        self.paste_btn.set_tooltip_text(_("paste_tooltip"))
        self.paste_btn.connect("clicked", self._on_paste_clicked)
        self.verify_entry.add_suffix(self.paste_btn)

        verify_group.add(self.verify_entry)
        content.append(verify_group)

        # 5. Banner di stato verifica live
        self.verify_banner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.verify_banner.add_css_class("nchk-status-banner")
        self.verify_banner.set_visible(False)

        self.verify_icon = Gtk.Image()
        self.verify_icon.set_valign(Gtk.Align.CENTER)
        self.verify_banner.append(self.verify_icon)

        self.verify_label = Gtk.Label()
        self.verify_label.set_xalign(0.0)
        self.verify_label.set_hexpand(True)
        self.verify_label.set_wrap(True)
        self.verify_label.add_css_class("heading")
        self.verify_banner.append(self.verify_label)

        content.append(self.verify_banner)

    def _build_file_card(self):
        card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        card.add_css_class("card")
        card.add_css_class("nchk-file-card")

        icon_img = Gtk.Image()
        icon_img.set_pixel_size(40)
        icon_img.set_valign(Gtk.Align.CENTER)
        gicon = None
        try:
            info = Gio.File.new_for_path(self.path).query_info(
                "standard::icon", Gio.FileQueryInfoFlags.NONE, None
            )
            gicon = info.get_icon()
        except Exception:
            pass
        if gicon is not None:
            icon_img.set_from_gicon(gicon)
        else:
            icon_img.set_from_icon_name("text-x-generic")
        card.append(icon_img)

        meta_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        meta_box.set_hexpand(True)
        meta_box.set_valign(Gtk.Align.CENTER)

        self.name_label = Gtk.Label(label=self.file_name)
        self.name_label.set_xalign(0.0)
        self.name_label.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        self.name_label.set_selectable(True)
        self.name_label.add_css_class("heading")
        meta_box.append(self.name_label)

        self.folder_label = Gtk.Label(label=self.folder_path)
        self.folder_label.set_xalign(0.0)
        self.folder_label.set_ellipsize(Pango.EllipsizeMode.START)
        self.folder_label.set_tooltip_text(self.folder_path)
        self.folder_label.add_css_class("dim-label")
        self.folder_label.add_css_class("caption")
        meta_box.append(self.folder_label)

        size_text = ""
        try:
            size_text = format_size_detail(os.path.getsize(self.path))
        except OSError:
            size_text = ""
        self.size_label = Gtk.Label(label=size_text)
        self.size_label.set_xalign(0.0)
        self.size_label.add_css_class("dim-label")
        self.size_label.add_css_class("caption")
        self.size_label.add_css_class("numeric")
        if not size_text:
            self.size_label.set_visible(False)
        meta_box.append(self.size_label)

        card.append(meta_box)
        return card

    def _build_progress_card(self):
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        card.add_css_class("card")
        card.add_css_class("nchk-progress-card")

        top_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.progress_label = Gtk.Label(label=_("calculating"))
        self.progress_label.set_xalign(0.0)
        self.progress_label.set_hexpand(True)
        self.progress_label.set_wrap(True)
        top_row.append(self.progress_label)

        self.cancel_btn = Gtk.Button(label=_("btn_cancel"))
        self.cancel_btn.set_valign(Gtk.Align.CENTER)
        self.cancel_btn.connect("clicked", self._on_cancel_clicked)
        top_row.append(self.cancel_btn)

        self.recalc_btn = Gtk.Button(label=_("btn_recalculate"))
        self.recalc_btn.set_valign(Gtk.Align.CENTER)
        self.recalc_btn.set_visible(False)
        self.recalc_btn.connect("clicked", lambda *_: self._start_calculation())
        top_row.append(self.recalc_btn)

        card.append(top_row)

        self.progress_bar = Gtk.ProgressBar()
        self.progress_bar.set_hexpand(True)
        card.append(self.progress_bar)
        return card

    def _connect_shortcuts(self):
        key_ctrl = Gtk.EventControllerKey()

        def on_key_pressed(_ctrl, keyval, *_args):
            if keyval == Gdk.KEY_Escape:
                self.close()
                return True
            return False

        key_ctrl.connect("key-pressed", on_key_pressed)
        self.add_controller(key_ctrl)

    def _stop_worker(self):
        self.cancel_event.set()
        if self._work_idle_source:
            GLib.source_remove(self._work_idle_source)
            self._work_idle_source = 0
        if self._work_file is not None:
            try:
                self._work_file.close()
            except OSError:
                pass
            self._work_file = None

    def _on_close_request(self, *_args):
        self.closed = True
        self._stop_worker()
        for tid in list(self._copy_timers.values()):
            if tid:
                GLib.source_remove(tid)
        self._copy_timers.clear()
        return False

    # --- calcolo cooperativo incrementale sul main loop (`GLib.idle_add`) -------------
    # Nota: in `nautilus-python` 4.x il C mainloop trattiene il GIL Python quando è idle,
    # quindi un `threading.Thread` resterebbe bloccato senza CPU. L'esecuzione a blocchi
    # brevi via `GLib.idle_add` (~16 ms per tick) gira a piena velocità SSD senza mai
    # bloccare la UI né soffrire di GIL starvation.

    def _start_calculation(self):
        self._stop_worker()
        self._generation += 1
        gen = self._generation
        self.cancel_event = threading.Event()
        cancel_ev = self.cancel_event
        self.computed = None

        self.progress_card.set_visible(True)
        self.progress_bar.set_visible(True)
        self.progress_bar.set_fraction(0.0)
        self.progress_label.set_label(_("calculating"))
        self.cancel_btn.set_visible(True)
        self.cancel_btn.set_sensitive(True)
        self.recalc_btn.set_visible(False)

        for key, _label, _hex_len in ALGORITHMS:
            row = self.hash_rows[key]
            row.set_subtitle(_("calculating"))
            row.remove_css_class("nchk-row-matched")
            self.copy_buttons[key].set_sensitive(False)

        self._update_verify_ui()

        try:
            total_bytes = os.path.getsize(self.path)
            fh = open(self.path, "rb")
        except OSError as exc:
            self._on_error(gen, str(exc))
            return

        self._work_file = fh
        hashers = {key: hashlib.new(key) for key, _label, _hex_len in ALGORITHMS}
        bytes_read = 0
        step_budget_sec = 0.016

        def _step():
            nonlocal bytes_read
            if self.closed or gen != self._generation:
                self._work_idle_source = 0
                try:
                    fh.close()
                except OSError:
                    pass
                if self._work_file is fh:
                    self._work_file = None
                return False

            if cancel_ev.is_set():
                self._work_idle_source = 0
                try:
                    fh.close()
                except OSError:
                    pass
                if self._work_file is fh:
                    self._work_file = None
                self._on_cancelled(gen)
                return False

            deadline = time.monotonic() + step_budget_sec
            try:
                while True:
                    chunk = fh.read(CHUNK_SIZE)
                    if not chunk:
                        self._work_idle_source = 0
                        fh.close()
                        if self._work_file is fh:
                            self._work_file = None
                        result = {key: h.hexdigest() for key, h in hashers.items()}
                        self._on_progress(gen, bytes_read, total_bytes)
                        self._on_computed(gen, result)
                        return False
                    for h in hashers.values():
                        h.update(chunk)
                    bytes_read += len(chunk)
                    if cancel_ev.is_set() or time.monotonic() >= deadline:
                        break
            except OSError as exc:
                self._work_idle_source = 0
                try:
                    fh.close()
                except OSError:
                    pass
                if self._work_file is fh:
                    self._work_file = None
                self._on_error(gen, str(exc))
                return False

            self._on_progress(gen, bytes_read, total_bytes)
            return True

        self._work_idle_source = GLib.idle_add(_step)

    def _on_progress(self, gen, bytes_read, total_bytes):
        if self.closed or gen != self._generation:
            return False
        if total_bytes > 0:
            frac = min(1.0, max(0.0, bytes_read / total_bytes))
            self.progress_bar.set_fraction(frac)
            pct = int(frac * 100)
            self.progress_label.set_label(_("calculating_pct", pct=pct))
        else:
            self.progress_bar.set_fraction(1.0)
        return False

    def _on_computed(self, gen, result):
        if self.closed or gen != self._generation:
            return False
        self.computed = result
        self.progress_card.set_visible(False)

        for key, _label, _hex_len in ALGORITHMS:
            digest = result.get(key, "")
            self.hash_rows[key].set_subtitle(digest)
            self.copy_buttons[key].set_sensitive(bool(digest))

        self._update_verify_ui()
        return False

    def _on_cancelled(self, gen):
        if self.closed or gen != self._generation:
            return False
        self.computed = None
        self.progress_card.set_visible(True)
        self.progress_bar.set_visible(False)
        self.cancel_btn.set_visible(False)
        self.recalc_btn.set_visible(True)
        self.progress_label.set_label(_("status_cancelled"))

        for key, _label, _hex_len in ALGORITHMS:
            self.hash_rows[key].set_subtitle("—")
            self.copy_buttons[key].set_sensitive(False)

        self._update_verify_ui()
        return False

    def _on_error(self, gen, error_msg):
        if self.closed or gen != self._generation:
            return False
        self.computed = None
        self.progress_card.set_visible(True)
        self.progress_bar.set_visible(False)
        self.cancel_btn.set_visible(False)
        self.recalc_btn.set_visible(True)
        self.progress_label.set_label(_("status_error", error=error_msg))

        for key, _label, _hex_len in ALGORITHMS:
            self.hash_rows[key].set_subtitle("—")
            self.copy_buttons[key].set_sensitive(False)

        self._update_verify_ui()
        return False

    def _on_cancel_clicked(self, *_args):
        self.cancel_btn.set_sensitive(False)
        self.cancel_event.set()

    # --- copia & verifica -------------------------------------------------------------

    def _on_copy_clicked(self, button, key, label):
        if not self.computed or key not in self.computed:
            return
        digest = self.computed[key]
        display = self.get_display() or Gdk.Display.get_default()
        if display is not None:
            clipboard = display.get_clipboard()
            if clipboard is not None:
                clipboard.set(digest)

        toast = Adw.Toast.new(_("copied_toast", alg=label))
        toast.set_timeout(2)
        self.toast_overlay.add_toast(toast)

        old_tid = self._copy_timers.pop(key, 0)
        if old_tid:
            GLib.source_remove(old_tid)
        button.set_icon_name("emblem-ok-symbolic")
        button.add_css_class("nchk-copy-ok")

        def _restore():
            self._copy_timers.pop(key, None)
            if not self.closed:
                button.set_icon_name("edit-copy-symbolic")
                button.remove_css_class("nchk-copy-ok")
            return False

        self._copy_timers[key] = GLib.timeout_add(1500, _restore)

    def _on_paste_clicked(self, *_args):
        display = self.get_display() or Gdk.Display.get_default()
        if display is None:
            return
        clipboard = display.get_clipboard()
        if clipboard is None:
            return

        def _on_read_done(cb, res):
            if self.closed:
                return
            try:
                text = cb.read_text_finish(res)
            except Exception:
                return
            if text:
                self.verify_entry.set_text(text.strip())

        clipboard.read_text_async(None, _on_read_done)

    def _on_verify_changed(self, *_args):
        self._update_verify_ui()

    def _update_verify_ui(self):
        text = self.verify_entry.get_text()
        has_text = bool(text.strip())
        self.clear_btn.set_visible(bool(text))

        for row in self.hash_rows.values():
            row.remove_css_class("nchk-row-matched")

        for css_cls in (
            "nchk-status-match",
            "nchk-status-mismatch",
            "nchk-status-invalid",
            "nchk-status-pending",
        ):
            self.verify_banner.remove_css_class(css_cls)

        if not has_text:
            self.last_verify_result = ("empty", None)
            self.verify_banner.set_visible(False)
            return

        if self.computed is None:
            self.last_verify_result = ("pending", None)
            self.verify_banner.add_css_class("nchk-status-pending")
            self.verify_icon.set_from_icon_name("content-loading-symbolic")
            self.verify_label.set_label(_("verify_waiting"))
            self.verify_banner.set_visible(True)
            return

        status, detail = verify_checksum(text, self.computed)
        self.last_verify_result = (status, detail)

        if status == "match":
            self.verify_banner.add_css_class("nchk-status-match")
            self.verify_icon.set_from_icon_name("emblem-ok-symbolic")
            self.verify_label.set_label(_("verify_match", alg=detail))
            self.verify_banner.set_visible(True)
            for key, label, _hex_len in ALGORITHMS:
                if label == detail:
                    self.hash_rows[key].add_css_class("nchk-row-matched")
                    break
        elif status == "mismatch":
            self.verify_banner.add_css_class("nchk-status-mismatch")
            self.verify_icon.set_from_icon_name("dialog-error-symbolic")
            self.verify_label.set_label(
                _("verify_mismatch", algs=" / ".join(detail))
            )
            self.verify_banner.set_visible(True)
        else:
            self.verify_banner.add_css_class("nchk-status-invalid")
            self.verify_icon.set_from_icon_name("dialog-warning-symbolic")
            self.verify_label.set_label(_("verify_invalid"))
            self.verify_banner.set_visible(True)


# --- estensione Nautilus (100% API ufficiale MenuProvider) ----------------------------


class ChecksumsExtension(GObject.GObject, Nautilus.MenuProvider):
    def get_file_items(self, files):
        try:
            path = extract_local_file(files)
            if not path:
                return []
            item = Nautilus.MenuItem(
                name="NautilusChecksums::ShowChecksums",
                label=_("menu_checksums"),
                tip=_("menu_checksums_tip"),
            )
            item.connect("activate", lambda *_, p=path: self.open_dialog(p))
            return [item]
        except Exception as exc:
            log("errore get_file_items:", repr(exc))
            return []

    def get_background_items(self, _current_folder):
        return []

    def open_dialog(self, path):
        try:
            install_css()
            app = Gio.Application.get_default()
            parent = app.get_active_window() if app is not None else None
            win = ChecksumsWindow(parent, path)
            win.present()
        except Exception as exc:
            log("errore apertura dialog:", repr(exc))


# --- esecuzione standalone ------------------------------------------------------------


def main(argv=None):
    args = sys.argv if argv is None else argv
    if len(args) != 2:
        print(f"Usage: {os.path.basename(args[0])} <file>", file=sys.stderr)
        return 2
    target = os.path.abspath(args[1])
    if not os.path.isfile(target):
        print(f"Error: not a regular file: {target}", file=sys.stderr)
        return 1

    app = Adw.Application(
        application_id="io.github.ihpled.NautilusChecksums",
        flags=Gio.ApplicationFlags.NON_UNIQUE,
    )

    def _on_activate(_app):
        install_css()
        win = ChecksumsWindow(None, target)
        win.set_application(app)
        win.present()

    app.connect("activate", _on_activate)
    return app.run([args[0]])


if __name__ == "__main__":
    sys.exit(main())
