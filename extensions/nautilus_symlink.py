# Nautilus Symlink — incolla file e cartelle dagli appunti come collegamenti simbolici
# assoluti o relativi (100% API ufficiale Nautilus 4.1 `MenuProvider`).
#
# Funzionalità:
# - Copia normalmente uno o più file o cartelle (`Ctrl+C`) in Nautilus o in un'altra app.
# - Tasto destro sullo sfondo di una cartella locale scrivibile -> sottomenu
#   «Incolla come collegamento simbolico» con:
#   - «Collegamento assoluto» (percorso completo del bersaglio).
#   - «Collegamento relativo» (percorso relativo rispetto alla cartella di destinazione).
# - Nessuna voce aggiunta al menu contestuale dei file: rileva in modo sincrono la
#   presenza di file negli appunti GTK4 (`Gdk.FileList`, `x-special/gnome-copied-files`,
#   `text/uri-list`) e legge i percorsi in modo asincrono al click.
# - Usa il nome originale esatto (nessun prefisso "Collegamento a ") e gestisce le
#   collisioni aggiungendo ` (symlink)`, ` (symlink 2)`, ecc. senza mai sovrascrivere.

import os
import subprocess
import sys
import urllib.parse

import gi

gi.require_version("GObject", "2.0")
gi.require_version("Gio", "2.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Nautilus", "4.1")

from gi.repository import Gdk, Gio, GLib, GObject, Nautilus  # type: ignore  # noqa: E402

DEBUG = bool(os.environ.get("NSYM_DEBUG"))

CLIPBOARD_MIME_TYPES = (
    "x-special/gnome-copied-files",
    "text/uri-list",
)

CLIPBOARD_DETECT_MIME_TYPES = (
    "x-special/gnome-copied-files",
    "text/uri-list",
    "application/vnd.portal.filetransfer",
)

MAX_CLIPBOARD_BYTES = 4 * 1024 * 1024

TRANSLATIONS = {
    "en": {
        "paste_as_symlink": "Paste as Symlink",
        "paste_as_symlink_tip": "Create symbolic links to the copied items in this folder",
        "paste_absolute": "Absolute Symlink",
        "paste_absolute_tip": "Create symbolic links using full paths",
        "paste_relative": "Relative Symlink",
        "paste_relative_tip": "Create symbolic links using relative paths",
        "err_title": "Paste as Symlink",
        "err_no_local_files": "No local files found in the clipboard.",
        "err_create_failed": "Could not create symlink for “{name}”: {error}",
        "err_multiple_failed": "Could not create {count} symlinks (first error: {error}).",
    },
    "it": {
        "paste_as_symlink": "Incolla come collegamento simbolico",
        "paste_as_symlink_tip": "Crea collegamenti simbolici agli elementi copiati in questa cartella",
        "paste_absolute": "Collegamento assoluto",
        "paste_absolute_tip": "Crea collegamenti simbolici con percorso assoluto",
        "paste_relative": "Collegamento relativo",
        "paste_relative_tip": "Crea collegamenti simbolici con percorso relativo",
        "err_title": "Incolla come collegamento simbolico",
        "err_no_local_files": "Nessun file locale trovato negli appunti.",
        "err_create_failed": "Impossibile creare il collegamento per «{name}»: {error}",
        "err_multiple_failed": "Impossibile creare {count} collegamenti (primo errore: {error}).",
    },
    "fr": {
        "paste_as_symlink": "Coller en tant que lien symbolique",
        "paste_as_symlink_tip": "Créer des liens symboliques vers les éléments copiés dans ce dossier",
        "paste_absolute": "Lien absolu",
        "paste_absolute_tip": "Créer des liens symboliques avec un chemin absolu",
        "paste_relative": "Lien relatif",
        "paste_relative_tip": "Créer des liens symboliques avec un chemin relatif",
        "err_title": "Coller en tant que lien symbolique",
        "err_no_local_files": "Aucun fichier local trouvé dans le presse-papiers.",
        "err_create_failed": "Impossible de créer le lien pour « {name} » : {error}",
        "err_multiple_failed": "Impossible de créer {count} liens symboliques (première erreur : {error}).",
    },
    "de": {
        "paste_as_symlink": "Als symbolischen Link einfügen",
        "paste_as_symlink_tip": "Symbolische Links zu den kopierten Objekten in diesem Ordner erstellen",
        "paste_absolute": "Absoluter Link",
        "paste_absolute_tip": "Symbolische Links mit absolutem Pfad erstellen",
        "paste_relative": "Relativer Link",
        "paste_relative_tip": "Symbolische Links mit relativem Pfad erstellen",
        "err_title": "Als symbolischen Link einfügen",
        "err_no_local_files": "Keine lokalen Dateien in der Zwischenablage gefunden.",
        "err_create_failed": "Symbolischer Link für „{name}“ konnte nicht erstellt werden: {error}",
        "err_multiple_failed": "{count} symbolische Links konnten nicht erstellt werden (erster Fehler: {error}).",
    },
    "es": {
        "paste_as_symlink": "Pegar como enlace simbólico",
        "paste_as_symlink_tip": "Crear enlaces simbólicos a los elementos copiados en esta carpeta",
        "paste_absolute": "Enlace absoluto",
        "paste_absolute_tip": "Crear enlaces simbólicos con ruta absoluta",
        "paste_relative": "Enlace relativo",
        "paste_relative_tip": "Crear enlaces simbólicos con ruta relativa",
        "err_title": "Pegar como enlace simbólico",
        "err_no_local_files": "No se encontraron archivos locales en el portapapeles.",
        "err_create_failed": "No se pudo crear el enlace para «{name}»: {error}",
        "err_multiple_failed": "No se pudieron crear {count} enlaces simbólicos (primer error: {error}).",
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
        print("[symlink]", *args, file=sys.stderr, flush=True)


# --- logica pura (testabile senza Nautilus) -------------------------------------------


def parse_uri_list(text):
    """Analizza un payload `text/uri-list` o `x-special/gnome-copied-files` e restituisce
    i percorsi locali (`file://`), preservando l'ordine ed evitando duplicati.

    Ignora righe vuote, commenti (`#...`), l'intestazione iniziale `copy`/`cut` di
    `x-special/gnome-copied-files` e gli URI remoti o non `file://`.
    """
    if not text:
        return []

    paths = []
    seen = set()
    saw_first_line = False

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if not saw_first_line:
            saw_first_line = True
            if line.lower() in ("copy", "cut"):
                continue
        if line.startswith("#"):
            continue

        parsed = urllib.parse.urlsplit(line)
        if parsed.scheme.lower() != "file":
            continue
        netloc = (parsed.netloc or "").lower()
        if netloc not in ("", "localhost"):
            continue

        local_path = urllib.parse.unquote(parsed.path)
        if not local_path or not local_path.startswith("/"):
            continue

        normalized = local_path.rstrip("/") or "/"
        if normalized not in seen:
            seen.add(normalized)
            paths.append(normalized)

    return paths


def compute_symlink_target(src_path, dst_dir, relative=False):
    """Calcola la stringa bersaglio per `os.symlink`:
    - `relative=False`: `os.path.abspath(src_path)`
    - `relative=True`: `os.path.relpath(os.path.abspath(src_path), os.path.abspath(dst_dir))`
    """
    abs_src = os.path.abspath(src_path)
    if not relative:
        return abs_src
    abs_dst = os.path.abspath(dst_dir)
    return os.path.relpath(abs_src, abs_dst)


def unique_link_path(dst_dir, name):
    """Restituisce un percorso libero in `dst_dir` usando il nome esatto `name` se
    disponibile, altrimenti `name (symlink)`, `name (symlink 2)`, ecc.

    Usa `os.path.lexists` per rilevare anche symlink rotti già presenti.
    """
    candidate = os.path.join(dst_dir, name)
    if not os.path.lexists(candidate):
        return candidate

    candidate = os.path.join(dst_dir, f"{name} (symlink)")
    if not os.path.lexists(candidate):
        return candidate

    index = 2
    while True:
        candidate = os.path.join(dst_dir, f"{name} (symlink {index})")
        if not os.path.lexists(candidate):
            return candidate
        index += 1


def create_symlinks(src_paths, dst_dir, relative=False):
    """Crea collegamenti simbolici in `dst_dir` per ogni percorso locale in `src_paths`.

    Restituisce `(created_paths, errors)` dove:
    - `created_paths` è la lista dei symlink creati;
    - `errors` è la lista di tuple `(src_path, error_message)`.

    Salta le sorgenti inesistenti, non sovrascrive mai file/symlink esistenti e supporta
    sia file che cartelle.
    """
    if not dst_dir or not os.path.isdir(dst_dir):
        return ([], [(dst_dir or "", "Destination is not a directory")])

    created = []
    errors = []

    for src in src_paths or ():
        if not src:
            continue
        abs_src = os.path.abspath(src)
        if not os.path.lexists(abs_src):
            log("sorgente inesistente, salto:", abs_src)
            continue

        name = os.path.basename(abs_src.rstrip(os.sep)) or "symlink"
        target = compute_symlink_target(abs_src, dst_dir, relative=relative)
        link_path = unique_link_path(dst_dir, name)

        try:
            os.symlink(target, link_path)
            created.append(link_path)
        except OSError as e:
            errors.append((abs_src, e.strerror or str(e)))

    return (created, errors)


def extract_paths_from_gfiles(gfiles):
    """Estrae percorsi locali (`file://`) da una sequenza di `Gio.File`."""
    if not gfiles:
        return []
    out = []
    seen = set()
    for gf in gfiles:
        if gf is None:
            continue
        try:
            if gf.get_uri_scheme() != "file":
                continue
            path = gf.get_path()
        except Exception:
            continue
        if not path:
            continue
        normalized = path.rstrip(os.sep) or os.sep
        if normalized not in seen:
            seen.add(normalized)
            out.append(normalized)
    return out


def extract_writable_dir(folder_info):
    """Restituisce il percorso locale se `folder_info` è una directory locale scrivibile,
    altrimenti `None`."""
    if folder_info is None:
        return None
    try:
        if folder_info.get_uri_scheme() != "file":
            return None
        gfile = folder_info.get_location()
        path = gfile.get_path() if gfile is not None else None
    except Exception:
        return None
    if not path or not os.path.isdir(path):
        return None
    if not os.access(path, os.W_OK | os.X_OK):
        return None
    return path


def notify_error(title, message):
    try:
        subprocess.Popen(["notify-send", "-u", "critical", title, message])
    except OSError:
        log("notify-send non disponibile:", title, message)


# --- helper GTK4 Clipboard (sincrono per rilevamento, asincrono per lettura) ----------


def _default_clipboard():
    try:
        display = Gdk.Display.get_default()
        return display.get_clipboard() if display is not None else None
    except Exception as e:
        log("errore accesso clipboard:", repr(e))
        return None


def clipboard_has_files(clipboard):
    """Controllo sincrono GTK4: restituisce True se gli appunti offrono file
    (`Gdk.FileList`, `x-special/gnome-copied-files` o `text/uri-list`)."""
    if clipboard is None:
        return False
    try:
        formats = clipboard.get_formats()
    except Exception:
        return False
    if formats is None:
        return False
    try:
        if formats.contain_gtype(Gdk.FileList.__gtype__):
            return True
    except Exception:
        pass
    for mime in CLIPBOARD_DETECT_MIME_TYPES:
        try:
            if formats.contain_mime_type(mime):
                return True
        except Exception:
            continue
    return False


def _read_stream_async(stream, callback):
    chunks = bytearray()

    def _close_quietly():
        try:
            stream.close(None)
        except Exception:
            pass

    def _read_next():
        try:
            stream.read_bytes_async(65536, GLib.PRIORITY_DEFAULT, None, _on_chunk)
        except Exception as e:
            _close_quietly()
            callback(None, e)

    def _on_chunk(src, res):
        try:
            gbytes = src.read_bytes_finish(res)
        except Exception as e:
            _close_quietly()
            callback(None, e)
            return

        data = gbytes.get_data() if gbytes is not None else b""
        if not data:
            _close_quietly()
            callback(bytes(chunks), None)
            return

        chunks.extend(data)
        if len(chunks) >= MAX_CLIPBOARD_BYTES:
            _close_quietly()
            callback(bytes(chunks), None)
            return
        _read_next()

    _read_next()


def _read_uri_list_async(clipboard, callback):
    def _on_stream(cb, res):
        try:
            stream, _mime = cb.read_finish(res)
        except Exception as e:
            log("errore read_finish:", repr(e))
            callback([], e)
            return

        if stream is None:
            callback([], None)
            return

        def _on_bytes(raw, err):
            if err is not None or raw is None:
                log("errore lettura stream clipboard:", repr(err))
                callback([], err)
                return
            text = raw.decode("utf-8", errors="replace")
            callback(parse_uri_list(text), None)

        _read_stream_async(stream, _on_bytes)

    try:
        clipboard.read_async(
            list(CLIPBOARD_MIME_TYPES),
            GLib.PRIORITY_DEFAULT,
            None,
            _on_stream,
        )
    except Exception as e:
        log("errore read_async:", repr(e))
        callback([], e)


def read_clipboard_paths_async(clipboard, callback):
    """Legge in modo asincrono i percorsi locali dagli appunti GTK4.

    Tenta prima `read_value_async(Gdk.FileList)` (gestisce nativamente `GdkFileList`,
    `text/uri-list` e il portale Flatpak) e ripiega su `read_async` con
    `x-special/gnome-copied-files` / `text/uri-list`.
    """
    if clipboard is None:
        callback([], None)
        return

    try:
        formats = clipboard.get_formats()
    except Exception as e:
        callback([], e)
        return

    if formats is None:
        callback([], None)
        return

    has_file_list = False
    try:
        has_file_list = bool(formats.contain_gtype(Gdk.FileList.__gtype__))
    except Exception:
        has_file_list = False

    has_mime = any(
        formats.contain_mime_type(mime) for mime in CLIPBOARD_MIME_TYPES
    )

    if has_file_list:
        def _on_value(cb, res):
            try:
                value = cb.read_value_finish(res)
            except Exception as e:
                log("read_value_finish fallito, provo MIME fallback:", repr(e))
                if has_mime:
                    _read_uri_list_async(cb, callback)
                else:
                    callback([], e)
                return

            gfiles = value.get_files() if value is not None else []
            paths = extract_paths_from_gfiles(gfiles)
            if paths or not has_mime:
                callback(paths, None)
            else:
                _read_uri_list_async(cb, callback)

        try:
            clipboard.read_value_async(
                Gdk.FileList.__gtype__,
                GLib.PRIORITY_DEFAULT,
                None,
                _on_value,
            )
            return
        except Exception as e:
            log("errore read_value_async:", repr(e))
            if not has_mime:
                callback([], e)
                return

    if has_mime:
        _read_uri_list_async(clipboard, callback)
    else:
        callback([], None)


# --- estensione Nautilus (100% API ufficiale MenuProvider) ----------------------------


class SymlinkExtension(GObject.GObject, Nautilus.MenuProvider):
    def __init__(self, clipboard_getter=None):
        super().__init__()
        self._clipboard_getter = clipboard_getter or _default_clipboard

    def _get_clipboard(self):
        return self._clipboard_getter()

    def get_file_items(self, _files):
        return []

    def get_background_items(self, current_folder):
        try:
            dst_dir = extract_writable_dir(current_folder)
            if not dst_dir:
                return []

            clipboard = self._get_clipboard()
            if not clipboard_has_files(clipboard):
                return []

            top_item = Nautilus.MenuItem(
                name="NautilusSymlink::PasteMenu",
                label=_("paste_as_symlink"),
                tip=_("paste_as_symlink_tip"),
            )
            submenu = Nautilus.Menu()

            abs_item = Nautilus.MenuItem(
                name="NautilusSymlink::PasteAbsolute",
                label=_("paste_absolute"),
                tip=_("paste_absolute_tip"),
            )
            abs_item.connect(
                "activate",
                lambda *_, d=dst_dir: self.paste_from_clipboard(d, relative=False),
            )
            submenu.append_item(abs_item)

            rel_item = Nautilus.MenuItem(
                name="NautilusSymlink::PasteRelative",
                label=_("paste_relative"),
                tip=_("paste_relative_tip"),
            )
            rel_item.connect(
                "activate",
                lambda *_, d=dst_dir: self.paste_from_clipboard(d, relative=True),
            )
            submenu.append_item(rel_item)

            top_item.set_submenu(submenu)
            return [top_item]
        except Exception as e:
            log("errore get_background_items:", repr(e))
            return []

    def paste_from_clipboard(self, dst_dir, relative=False):
        clipboard = self._get_clipboard()
        if clipboard is None:
            notify_error(_("err_title"), _("err_no_local_files"))
            return
        read_clipboard_paths_async(
            clipboard,
            lambda paths, err: self._on_paths_ready(
                paths, err, dst_dir, relative=relative
            ),
        )

    def _on_paths_ready(self, paths, err, dst_dir, relative=False):
        if not paths:
            if err is not None:
                log("errore lettura appunti:", repr(err))
            notify_error(_("err_title"), _("err_no_local_files"))
            return

        created, errors = create_symlinks(paths, dst_dir, relative=relative)
        log("symlink creati:", created, "errori:", errors)

        if errors:
            if len(errors) == 1:
                src, msg = errors[0]
                name = os.path.basename(src.rstrip(os.sep)) or src
                notify_error(_("err_title"), _("err_create_failed", name=name, error=msg))
            else:
                notify_error(
                    _("err_title"),
                    _("err_multiple_failed", count=len(errors), error=errors[0][1]),
                )
        elif not created:
            notify_error(_("err_title"), _("err_no_local_files"))
