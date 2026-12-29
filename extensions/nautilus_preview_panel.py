# Nautilus Preview Panel — pannello laterale destro con anteprima live e
# metadati per Nautilus 51 (stile Dolphin Information Panel / macOS Finder).
#
# Funzionalità:
# - toggle rapido con F11 (o menu contestuale sullo sfondo); parte sempre chiuso;
# - pannello destro ridimensionabile (`Gtk.Paned` orizzontale su `AdwOverlaySplitView`),
#   progettato per coesistere senza conflitti con `nautilus-terminal` (sia in modalità
#   "content" sia "full") e `nautilus-statusbar`;
# - si aggiorna in tempo reale al cambio selezione (debounced + asincrono):
#   - immagini (PNG, JPEG, WebP, SVG, AVIF, HEIC, GIF…) via Glycin / Gdk.Texture;
#   - PDF via Papers' embedded viewer (text selection, links, zoom and page navigation),
#     with a Poppler fallback;
#   - documenti Office (.docx, .xlsx, .pptx, .odt, .ods, .odp, .doc, .xls, .ppt, .rtf)
#     in modalità ibrida: metadati + thumbnail immediati, rendering PDF asincrono via
#     LibreOffice con cache su disco, e fallback testuale/tabellare in pure Python;
#   - codice e testo con syntax highlighting vero via GtkSourceView 5 (Adwaita light/dark),
#     rendering Markdown nativo GTK4 (con toggle Anteprima/Sorgente, tabelle, checklist,
#     blocchi di codice, link cliccabili e immagini locali), formattazione automatica per
#     JSON minificato e tabelle allineate per CSV/TSV;
#   - archivi (.zip, .7z, .rar, .tar, .tar.gz/.tgz, .tar.bz2/.tbz2, .tar.xz/.txz, .tar.zst) senza estrazione;
#   - video/audio con thumbnail GNOME + durata/risoluzione/codec via GstPbutils;
#   - cartelle con riepilogo contenuto + dimensione (calcolo rapido asincrono) e primi file;
#   - altri file con thumbnail GNOME (se presente) o icona MIME;
# - scheda metadati (dimensione, tipo, date, permessi, symlink, info media) + pulsanti
#   «Apri» e «Copia percorso».
#
# ATTENZIONE: accede a widget/proprietà interni di Nautilus 51.1 (`NautilusWindow`,
# `AdwOverlaySplitView`, `AdwToolbarView`, `AdwTabView`, `NautilusWindowSlot`,
# `NautilusFilesView`). Ogni accesso è difensivo così eventuali cambi in Nautilus 52+
# non causano crash.

import csv
import ctypes
import ctypes.util
import datetime
import hashlib
import io
import json
import locale
import os
import re
import shutil
import stat
import sys
import tarfile
import tempfile
import time
import xml.etree.ElementTree as ET
import zipfile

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

# Librerie di anteprima opzionali (tutte presenti su Fedora 45, con fallback sicuri)
try:
    gi.require_foreign("cairo")
    import cairo
    gi.require_version("Poppler", "0.18")
    from gi.repository import Poppler  # type: ignore
except Exception:
    cairo = None
    Poppler = None

try:
    gi.require_version("PapersDocument", "4.0")
    gi.require_version("PapersView", "4.0")
    from gi.repository import PapersDocument, PapersView  # type: ignore
    _PAPERS_IMPORT_ERROR = None
except Exception as e:
    PapersDocument = None
    PapersView = None
    _PAPERS_IMPORT_ERROR = e

_PAPERS_INIT_RESULT = None
_PAPERS_WARNING_LOGGED = False

try:
    gi.require_version("GtkSource", "5")
    from gi.repository import GtkSource  # type: ignore
except Exception:
    GtkSource = None

try:
    gi.require_version("Gly", "2")
    gi.require_version("GlyGtk4", "2")
    from gi.repository import Gly, GlyGtk4  # type: ignore
except Exception:
    Gly = None
    GlyGtk4 = None

try:
    gi.require_version("GnomeDesktop", "4.0")
    from gi.repository import GnomeDesktop  # type: ignore
except Exception:
    GnomeDesktop = None

try:
    gi.require_version("Gst", "1.0")
    gi.require_version("GstPbutils", "1.0")
    from gi.repository import Gst, GstPbutils  # type: ignore
except Exception:
    Gst = None
    GstPbutils = None

DEBUG = bool(os.environ.get("NPP_DEBUG"))

CONFIG_DIR = os.path.join(
    os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"),
    "nautilus-preview-panel",
)
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")
OFFICE_CACHE_DIR = os.path.join(
    os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"),
    "nautilus-preview-panel",
    "office",
)

DEFAULT_WIDTH = 320
MIN_PANEL_WIDTH = 220
MAX_PANEL_WIDTH = 600
MIN_FILES_WIDTH = 320

TEXT_PREVIEW_MAX_BYTES = 24 * 1024
TEXT_PREVIEW_MAX_LINES = 250
DEFAULT_REMOTE_PREVIEWS = True
DEFAULT_REMOTE_MAX_MB = 10
DEFAULT_OFFICE_PDF_PREVIEWS = True
REMOTE_MAX_MB_OPTIONS = (2, 5, 10, 25, 50)
REMOTE_PDF_PREVIEW_MAX_BYTES = DEFAULT_REMOTE_MAX_MB * 1024 * 1024
OFFICE_LOCAL_MAX_BYTES = 50 * 1024 * 1024
OFFICE_XML_MAX_BYTES = 4 * 1024 * 1024
OFFICE_CONVERT_DELAY_MS = 180
OFFICE_CONVERT_TIMEOUT_S = 20
OFFICE_CACHE_MAX_FILES = 60
OFFICE_CACHE_MAX_BYTES = 100 * 1024 * 1024
PDF_DPI_SCALE = 96.0 / 72.0  # 100% = 96 DPI (come GNOME Papers), invece dei 72 pt/in nativi
PDF_ZOOM_PRESETS = (50, 75, 100, 125, 150, 200)
ARCHIVE_PREVIEW_MAX_ENTRIES = 25
ARCHIVE_TAR_MAX_BYTES = 100 * 1024 * 1024
ARCHIVE_STREAM_MAX_PAYLOAD_BYTES = 16 * 1024 * 1024
ARCHIVE_STREAM_MAX_SECONDS = 0.25
ARCHIVE_MAX_SCAN_ENTRIES = 50_000
CSV_PREVIEW_MAX_ROWS = 30
CSV_PREVIEW_MAX_COLS = 12
CSV_PREVIEW_MAX_COL_WIDTH = 28
DIR_SCAN_MAX_ENTRIES = 20_000
DIR_SCAN_MAX_SECONDS = 1.0
MAX_TICK_SECONDS = 0.004
MOUNT_CACHE_TTL = 30.0
REMOTE_FS_PREFIXES = ("fuse", "autofs", "nfs", "cifs", "smb", "sshfs", "davfs", "9p")
DEBOUNCE_MS = 60


def _read_remote_mounts(mounts_file="/proc/self/mounts"):
    mounts = []
    try:
        with open(mounts_file, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                fields = line.split()
                if len(fields) >= 3:
                    fstype = fields[2].lower()
                    if any(fstype.startswith(p) for p in REMOTE_FS_PREFIXES):
                        mp = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), fields[1])
                        mounts.append(mp)
    except OSError:
        pass
    return mounts


def _path_on_mounts(path, mounts):
    if not path or not mounts:
        return False
    for m in mounts:
        if m and (path == m or (m != "/" and path.startswith(m.rstrip("/") + "/"))):
            return True
    return False

TEXT_EXTENSIONS = {
    ".txt", ".md", ".markdown", ".mdown", ".mkd", ".rst", ".log", ".csv", ".tsv",
    ".py", ".pyi", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx",
    ".json", ".jsonc", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf",
    ".xml", ".html", ".htm", ".css", ".scss", ".less", ".svg",
    ".sh", ".bash", ".zsh", ".fish", ".c", ".h", ".cpp", ".hpp", ".cc",
    ".rs", ".go", ".java", ".kt", ".kts", ".cs", ".rb", ".php", ".lua",
    ".sql", ".dockerfile", ".makefile", ".service", ".timer", ".desktop",
    ".gitignore", ".gitattributes", ".editorconfig", ".env",
}
TEXT_BASENAMES = {
    "makefile", "dockerfile", "containerfile", "license", "readme",
    "changelog", "authors", "cmakelists.txt", "meson.build", "justfile",
}
TEXT_MIME_EXTRAS = {
    "application/json",
    "application/xml",
    "application/javascript",
    "application/x-shellscript",
    "application/x-python",
    "application/toml",
    "application/x-yaml",
    "application/x-desktop",
    "application/x-perl",
    "application/x-ruby",
    "application/sql",
}

ARCHIVE_EXTENSIONS = (
    ".tar.gz", ".tar.bz2", ".tar.xz", ".tar.zst",
    ".tgz", ".tbz2", ".tbz", ".txz", ".tzst",
    ".tar", ".zip", ".7z", ".rar",
)
COMPRESSED_TAR_EXTENSIONS = (
    ".tar.gz", ".tar.bz2", ".tar.xz", ".tar.zst",
    ".tgz", ".tbz2", ".tbz", ".txz", ".tzst",
)
ARCHIVE_MIMES = {
    "application/zip",
    "application/x-zip-compressed",
    "application/x-7z-compressed",
    "application/vnd.rar",
    "application/x-rar",
    "application/x-rar-compressed",
    "application/x-tar",
    "application/x-compressed-tar",
    "application/x-bzip-compressed-tar",
    "application/x-bzip2-compressed-tar",
    "application/x-xz-compressed-tar",
    "application/x-zstd-compressed-tar",
}
_COMPRESSED_TAR_MAGICS = (
    b"\x1f\x8b",          # gzip
    b"BZh",               # bzip2
    b"\xfd7zXZ\x00",      # xz
    b"\x28\xb5\x2f\xfd",  # zstd
)
_LIBARCHIVE_MAGICS = (
    b"7z\xbc\xaf\x27\x1c",   # 7z
    b"Rar!\x1a\x07\x00",     # RAR4
    b"Rar!\x1a\x07\x01\x00", # RAR5
)
_LIBARCHIVE_EXTENSIONS = (".7z", ".rar")
_LIBARCHIVE_LIB = None
_LIBARCHIVE_LOADED = False

MARKDOWN_EXTENSIONS = {".md", ".markdown", ".mdown", ".mkd"}
MARKDOWN_MIMES = {"text/markdown", "text/x-markdown"}
MD_INLINE_IMAGE_MAX_COUNT = 6
MD_INLINE_IMAGE_MAX_BYTES = 4 * 1024 * 1024
MD_INLINE_IMAGE_MAX_WIDTH = 260
MD_INLINE_IMAGE_MAX_HEIGHT = 180

OFFICE_EXTENSIONS = {
    ".docx", ".docm", ".dotx", ".doc", ".odt", ".ott", ".rtf",
    ".xlsx", ".xlsm", ".xltx", ".xls", ".ods", ".ots",
    ".pptx", ".pptm", ".potx", ".ppsx", ".ppt", ".odp", ".otp",
    ".odg", ".otg",
}
OFFICE_MIMES = {
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.template",
    "application/vnd.ms-word.document.macroenabled.12",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.template",
    "application/vnd.ms-excel.sheet.macroenabled.12",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "application/vnd.openxmlformats-officedocument.presentationml.template",
    "application/vnd.openxmlformats-officedocument.presentationml.slideshow",
    "application/vnd.ms-powerpoint.presentation.macroenabled.12",
    "application/msword",
    "application/vnd.ms-excel",
    "application/vnd.ms-powerpoint",
    "application/rtf",
    "text/rtf",
    "application/vnd.oasis.opendocument.text",
    "application/vnd.oasis.opendocument.text-template",
    "application/vnd.oasis.opendocument.text-master",
    "application/vnd.oasis.opendocument.spreadsheet",
    "application/vnd.oasis.opendocument.spreadsheet-template",
    "application/vnd.oasis.opendocument.presentation",
    "application/vnd.oasis.opendocument.presentation-template",
    "application/vnd.oasis.opendocument.graphics",
    "application/vnd.oasis.opendocument.graphics-template",
}
OFFICE_MIME_TO_EXT = {
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.template": ".dotx",
    "application/vnd.ms-word.document.macroenabled.12": ".docm",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.template": ".xltx",
    "application/vnd.ms-excel.sheet.macroenabled.12": ".xlsm",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": ".pptx",
    "application/vnd.openxmlformats-officedocument.presentationml.template": ".potx",
    "application/vnd.openxmlformats-officedocument.presentationml.slideshow": ".ppsx",
    "application/vnd.ms-powerpoint.presentation.macroenabled.12": ".pptm",
    "application/msword": ".doc",
    "application/vnd.ms-excel": ".xls",
    "application/vnd.ms-powerpoint": ".ppt",
    "application/rtf": ".rtf",
    "text/rtf": ".rtf",
    "application/vnd.oasis.opendocument.text": ".odt",
    "application/vnd.oasis.opendocument.text-template": ".ott",
    "application/vnd.oasis.opendocument.text-master": ".odm",
    "application/vnd.oasis.opendocument.spreadsheet": ".ods",
    "application/vnd.oasis.opendocument.spreadsheet-template": ".ots",
    "application/vnd.oasis.opendocument.presentation": ".odp",
    "application/vnd.oasis.opendocument.presentation-template": ".otp",
    "application/vnd.oasis.opendocument.graphics": ".odg",
    "application/vnd.oasis.opendocument.graphics-template": ".otg",
}

PANEL_CSS = """
.npp-panel {
    border-left: 1px solid alpha(currentColor, 0.14);
}
.npp-header {
    padding: 4px 8px 4px 12px;
    min-height: 32px;
    border-bottom: 1px solid alpha(currentColor, 0.08);
}
.npp-header button,
.npp-header menubutton > button {
    min-height: 24px;
    min-width: 24px;
    padding: 2px 4px;
}
.npp-options-box {
    padding: 6px 8px;
}
.npp-size-presets button {
    min-height: 24px;
    min-width: 28px;
    padding: 2px 6px;
    font-size: 0.84em;
    font-feature-settings: "tnum";
}
.npp-pdf-toolbar button,
.npp-pdf-toolbar menubutton > button,
.npp-pdf-nav button {
    min-height: 24px;
    min-width: 24px;
    padding: 2px 4px;
}
.npp-pdf-zoom {
    font-size: 0.84em;
    font-feature-settings: "tnum";
}
.npp-pdf-toolbar menubutton > button {
    padding: 2px 8px;
}
.npp-pdf-zoom-menu button {
    min-height: 26px;
    padding: 2px 12px;
}
.npp-preview-frame {
    background-color: alpha(currentColor, 0.04);
    border-radius: 10px;
    padding: 8px;
    min-height: 180px;
}
.npp-filename {
    font-weight: 700;
    font-size: 1.02em;
}
.npp-meta-key {
    font-size: 0.85em;
    opacity: 0.68;
}
.npp-meta-val {
    font-size: 0.88em;
}
.npp-source-view {
    font-size: 0.82em;
}
.npp-dir-list {
    font-size: 0.86em;
}
.npp-archive-header {
    font-size: 0.88em;
    font-weight: 600;
}
.npp-archive-entry {
    font-size: 0.84em;
    font-family: monospace;
}
.npp-archive-size {
    font-size: 0.80em;
    font-family: monospace;
}
.npp-office-status {
    font-size: 0.84em;
    padding: 4px 2px 0 2px;
}
.npp-md-toolbar button {
    min-height: 24px;
    padding: 2px 10px;
    font-size: 0.84em;
}
.npp-md-view {
    font-size: 0.90em;
    background-color: transparent;
}
"""

TRANSLATIONS = {
    "en": {
        "preview_title": "Preview",
        "close_tooltip": "Close preview panel (F11)",
        "open": "Open",
        "copy_path": "Copy Path",
        "copied": "Copied!",
        "no_selection": "No file selected",
        "multi_selection_title": "{n} items selected",
        "multi_selection_sub": "Multiple selection",
        "meta_items": "Items",
        "meta_files": "Files",
        "meta_folders": "Folders",
        "meta_files_size": "Files size",
        "meta_size": "Size",
        "meta_contents": "Contents",
        "meta_type": "Type",
        "meta_modified": "Modified",
        "meta_created": "Created",
        "meta_permissions": "Permissions",
        "meta_link": "Link target",
        "meta_resolution": "Resolution",
        "meta_pages": "Pages",
        "meta_title": "Title",
        "meta_author": "Author",
        "meta_duration": "Duration",
        "meta_video": "Video",
        "meta_audio": "Audio",
        "meta_uncompressed": "Uncompressed",
        "meta_compression": "Compression",
        "meta_sheets": "Sheets",
        "meta_slides": "Slides",
        "meta_words": "Words",
        "contents_value": "{files} files, {dirs} folders",
        "archive_summary": "{files} files, {dirs} folders · {size}",
        "archive_summary_files": "{files} files · {size}",
        "archive_summary_partial": "First {n} entries…",
        "archive_empty": "Empty archive",
        "more_items": "… (+{n} more)",
        "page_of": "Page {cur} / {total}",
        "pdf_fit_width": "Fit to width",
        "pdf_fit_short": "Fit",
        "pdf_zoom_out": "Zoom out",
        "pdf_zoom_in": "Zoom in",
        "pdf_zoom_actual": "Actual size (100%)",
        "truncated_note": "\n\n… (preview truncated)",
        "calc_exact": "Calculate exact size",
        "calculating_short": "Calculating…",
        "stop": "Stop",
        "menu_show": "Preview Panel",
        "menu_hide": "Preview Panel",
        "menu_tip": "Show or hide the right-side preview panel (F11)",
        "pin_folder_tip": "Always show in this folder and subfolders",
        "unpin_folder_tip": "Auto-open enabled for “{name}” (click to disable)",
        "options_tooltip": "Preview options",
        "remote_previews_label": "Remote file previews",
        "remote_max_size_label": "Max size",
        "office_previews_label": "Office PDF previews",
        "office_rendering": "Rendering Office preview…",
        "office_slide_heading": "Slide {n}",
        "md_rendered": "Preview",
        "md_source": "Source",
    },
    "it": {
        "preview_title": "Anteprima",
        "close_tooltip": "Chiudi pannello anteprima (F11)",
        "open": "Apri",
        "copy_path": "Copia percorso",
        "copied": "Copiato!",
        "no_selection": "Nessun file selezionato",
        "multi_selection_title": "{n} elementi selezionati",
        "multi_selection_sub": "Selezione multipla",
        "meta_items": "Elementi",
        "meta_files": "File",
        "meta_folders": "Cartelle",
        "meta_files_size": "Dimensione file",
        "meta_size": "Dimensione",
        "meta_contents": "Contenuto",
        "meta_type": "Tipo",
        "meta_modified": "Modificato",
        "meta_created": "Creato",
        "meta_permissions": "Permessi",
        "meta_link": "Collegamento",
        "meta_resolution": "Risoluzione",
        "meta_pages": "Pagine",
        "meta_title": "Titolo",
        "meta_author": "Autore",
        "meta_duration": "Durata",
        "meta_video": "Video",
        "meta_audio": "Audio",
        "meta_uncompressed": "Non compresso",
        "meta_compression": "Compressione",
        "meta_sheets": "Fogli",
        "meta_slides": "Diapositive",
        "meta_words": "Parole",
        "contents_value": "{files} file, {dirs} sottocartelle",
        "archive_summary": "{files} file, {dirs} cartelle · {size}",
        "archive_summary_files": "{files} file · {size}",
        "archive_summary_partial": "Prime {n} voci…",
        "archive_empty": "Archivio vuoto",
        "more_items": "… (+{n} altri)",
        "page_of": "Pagina {cur} / {total}",
        "pdf_fit_width": "Adatta alla larghezza",
        "pdf_fit_short": "Adatta",
        "pdf_zoom_out": "Riduci zoom",
        "pdf_zoom_in": "Aumenta zoom",
        "pdf_zoom_actual": "Dimensione reale (100%)",
        "truncated_note": "\n\n… (anteprima troncata)",
        "calc_exact": "Calcola dimensione esatta",
        "calculating_short": "Calcolo…",
        "stop": "Ferma",
        "menu_show": "Pannello anteprima",
        "menu_hide": "Pannello anteprima",
        "menu_tip": "Apri o chiudi il pannello laterale di anteprima (F11)",
        "pin_folder_tip": "Mostra sempre in questa cartella e sottocartelle",
        "unpin_folder_tip": "Apertura automatica attiva per «{name}» (clic per disattivare)",
        "options_tooltip": "Opzioni anteprima",
        "remote_previews_label": "Anteprime file remoti",
        "remote_max_size_label": "Dimensione max",
        "office_previews_label": "Anteprime PDF Office",
        "office_rendering": "Generazione anteprima Office…",
        "office_slide_heading": "Diapositiva {n}",
        "md_rendered": "Anteprima",
        "md_source": "Sorgente",
    },
    "fr": {
        "preview_title": "Aperçu",
        "close_tooltip": "Fermer le panneau d’aperçu (F11)",
        "open": "Ouvrir",
        "copy_path": "Copier le chemin",
        "copied": "Copié !",
        "no_selection": "Aucun fichier sélectionné",
        "multi_selection_title": "{n} éléments sélectionnés",
        "multi_selection_sub": "Sélection multiple",
        "meta_items": "Éléments",
        "meta_files": "Fichiers",
        "meta_folders": "Dossiers",
        "meta_files_size": "Taille des fichiers",
        "meta_size": "Taille",
        "meta_contents": "Contenu",
        "meta_type": "Type",
        "meta_modified": "Modifié",
        "meta_created": "Créé",
        "meta_permissions": "Permissions",
        "meta_link": "Cible du lien",
        "meta_resolution": "Résolution",
        "meta_pages": "Pages",
        "meta_title": "Titre",
        "meta_author": "Auteur",
        "meta_duration": "Durée",
        "meta_video": "Vidéo",
        "meta_audio": "Audio",
        "meta_uncompressed": "Décompressé",
        "meta_compression": "Compression",
        "meta_sheets": "Feuilles",
        "meta_slides": "Diapositives",
        "meta_words": "Mots",
        "contents_value": "{files} fichiers, {dirs} dossiers",
        "archive_summary": "{files} fichiers, {dirs} dossiers · {size}",
        "archive_summary_files": "{files} fichiers · {size}",
        "archive_summary_partial": "{n} premières entrées…",
        "archive_empty": "Archive vide",
        "more_items": "… (+{n} autres)",
        "page_of": "Page {cur} / {total}",
        "pdf_fit_width": "Ajuster à la largeur",
        "pdf_fit_short": "Ajuster",
        "pdf_zoom_out": "Zoom arrière",
        "pdf_zoom_in": "Zoom avant",
        "pdf_zoom_actual": "Taille réelle (100 %)",
        "truncated_note": "\n\n… (aperçu tronqué)",
        "calc_exact": "Calculer la taille exacte",
        "calculating_short": "Calcul…",
        "stop": "Arrêter",
        "menu_show": "Panneau d’aperçu",
        "menu_hide": "Panneau d’aperçu",
        "menu_tip": "Afficher ou masquer le panneau d’aperçu latéral (F11)",
        "pin_folder_tip": "Toujours afficher dans ce dossier et ses sous-dossiers",
        "unpin_folder_tip": "Ouverture automatique activée pour « {name} » (cliquer pour désactiver)",
        "options_tooltip": "Options d’aperçu",
        "remote_previews_label": "Aperçu des fichiers distants",
        "remote_max_size_label": "Taille max",
        "office_previews_label": "Aperçu PDF Office",
        "office_rendering": "Génération de l’aperçu Office…",
        "office_slide_heading": "Diapositive {n}",
        "md_rendered": "Aperçu",
        "md_source": "Source",
    },
    "de": {
        "preview_title": "Vorschau",
        "close_tooltip": "Vorschaubereich schließen (F11)",
        "open": "Öffnen",
        "copy_path": "Pfad kopieren",
        "copied": "Kopiert!",
        "no_selection": "Keine Datei ausgewählt",
        "multi_selection_title": "{n} Objekte ausgewählt",
        "multi_selection_sub": "Mehrfachauswahl",
        "meta_items": "Objekte",
        "meta_files": "Dateien",
        "meta_folders": "Ordner",
        "meta_files_size": "Dateigröße",
        "meta_size": "Größe",
        "meta_contents": "Inhalt",
        "meta_type": "Typ",
        "meta_modified": "Geändert",
        "meta_created": "Erstellt",
        "meta_permissions": "Zugriffsrechte",
        "meta_link": "Verknüpfungsziel",
        "meta_resolution": "Auflösung",
        "meta_pages": "Seiten",
        "meta_title": "Titel",
        "meta_author": "Autor",
        "meta_duration": "Dauer",
        "meta_video": "Video",
        "meta_audio": "Audio",
        "meta_uncompressed": "Unkomprimiert",
        "meta_compression": "Kompression",
        "meta_sheets": "Tabellen",
        "meta_slides": "Folien",
        "meta_words": "Wörter",
        "contents_value": "{files} Dateien, {dirs} Ordner",
        "archive_summary": "{files} Dateien, {dirs} Ordner · {size}",
        "archive_summary_files": "{files} Dateien · {size}",
        "archive_summary_partial": "Erste {n} Einträge…",
        "archive_empty": "Leeres Archiv",
        "more_items": "… (+{n} weitere)",
        "page_of": "Seite {cur} / {total}",
        "pdf_fit_width": "An Breite anpassen",
        "pdf_fit_short": "Breite",
        "pdf_zoom_out": "Verkleinern",
        "pdf_zoom_in": "Vergrößern",
        "pdf_zoom_actual": "Originalgröße (100 %)",
        "truncated_note": "\n\n… (Vorschau gekürzt)",
        "calc_exact": "Genaue Größe berechnen",
        "calculating_short": "Berechne…",
        "stop": "Stopp",
        "menu_show": "Vorschaubereich",
        "menu_hide": "Vorschaubereich",
        "menu_tip": "Vorschaubereich rechts anzeigen oder ausblenden (F11)",
        "pin_folder_tip": "In diesem Ordner und Unterordnern immer anzeigen",
        "unpin_folder_tip": "Automatisch geöffnet für „{name}“ (Klick zum Deaktivieren)",
        "options_tooltip": "Vorschau-Optionen",
        "remote_previews_label": "Vorschau für entfernte Dateien",
        "remote_max_size_label": "Max. Größe",
        "office_previews_label": "Office-PDF-Vorschau",
        "office_rendering": "Office-Vorschau wird erstellt…",
        "office_slide_heading": "Folie {n}",
        "md_rendered": "Vorschau",
        "md_source": "Quelltext",
    },
    "es": {
        "preview_title": "Vista previa",
        "close_tooltip": "Cerrar panel de vista previa (F11)",
        "open": "Abrir",
        "copy_path": "Copiar ruta",
        "copied": "¡Copiado!",
        "no_selection": "Ningún archivo seleccionado",
        "multi_selection_title": "{n} elementos seleccionados",
        "multi_selection_sub": "Selección múltiple",
        "meta_items": "Elementos",
        "meta_files": "Archivos",
        "meta_folders": "Carpetas",
        "meta_files_size": "Tamaño de archivos",
        "meta_size": "Tamaño",
        "meta_contents": "Contenido",
        "meta_type": "Tipo",
        "meta_modified": "Modificado",
        "meta_created": "Creado",
        "meta_permissions": "Permisos",
        "meta_link": "Destino del enlace",
        "meta_resolution": "Resolución",
        "meta_pages": "Páginas",
        "meta_title": "Título",
        "meta_author": "Autor",
        "meta_duration": "Duración",
        "meta_video": "Vídeo",
        "meta_audio": "Audio",
        "meta_uncompressed": "Sin comprimir",
        "meta_compression": "Compresión",
        "meta_sheets": "Hojas",
        "meta_slides": "Diapositivas",
        "meta_words": "Palabras",
        "contents_value": "{files} archivos, {dirs} carpetas",
        "archive_summary": "{files} archivos, {dirs} carpetas · {size}",
        "archive_summary_files": "{files} archivos · {size}",
        "archive_summary_partial": "Primeros {n} elementos…",
        "archive_empty": "Archivo vacío",
        "more_items": "… (+{n} más)",
        "page_of": "Página {cur} / {total}",
        "pdf_fit_width": "Ajustar al ancho",
        "pdf_fit_short": "Ajustar",
        "pdf_zoom_out": "Alejar",
        "pdf_zoom_in": "Acercar",
        "pdf_zoom_actual": "Tamaño real (100%)",
        "truncated_note": "\n\n… (vista previa truncada)",
        "calc_exact": "Calcular tamaño exacto",
        "calculating_short": "Calculando…",
        "stop": "Detener",
        "menu_show": "Panel de vista previa",
        "menu_hide": "Panel de vista previa",
        "menu_tip": "Mostrar u ocultar el panel lateral de vista previa (F11)",
        "pin_folder_tip": "Mostrar siempre en esta carpeta y subcarpetas",
        "unpin_folder_tip": "Apertura automática activa para «{name}» (clic para desactivar)",
        "options_tooltip": "Opciones de vista previa",
        "remote_previews_label": "Vista previa de archivos remotos",
        "remote_max_size_label": "Tamaño máx.",
        "office_previews_label": "Vista previa PDF de Office",
        "office_rendering": "Generando vista previa de Office…",
        "office_slide_heading": "Diapositiva {n}",
        "md_rendered": "Vista previa",
        "md_source": "Código",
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
        print("[preview-panel]", *args, file=sys.stderr, flush=True)


def _ensure_papers_initialized():
    global _PAPERS_INIT_RESULT, _PAPERS_WARNING_LOGGED
    if PapersDocument is None or PapersView is None:
        if not _PAPERS_WARNING_LOGGED:
            log("Papers viewer bindings unavailable; using Poppler fallback:",
                repr(_PAPERS_IMPORT_ERROR))
            _PAPERS_WARNING_LOGGED = True
        return False
    if _PAPERS_INIT_RESULT is None:
        try:
            _PAPERS_INIT_RESULT = bool(PapersDocument.init())
            if not _PAPERS_INIT_RESULT:
                log("Papers viewer initialization returned false; using Poppler fallback")
        except Exception as e:
            log("Papers viewer initialization failed:", repr(e))
            _PAPERS_INIT_RESULT = False
    return _PAPERS_INIT_RESULT


# --- logica pura (testabile senza Nautilus) -------------------------------------------


def format_size(num_bytes, truncated=False, decimal_point=None):
    prefix = "> " if truncated else ""
    if num_bytes is None or num_bytes < 0:
        return ""
    if num_bytes < 1000:
        return f"{prefix}{num_bytes} B"
    dec = _decimal_point() if decimal_point is None else decimal_point
    units = ("kB", "MB", "GB", "TB", "PB")
    val = float(num_bytes)
    for unit in units:
        val /= 1000.0
        if val < 1000.0 or unit == units[-1]:
            if val >= 100.0:
                return f"{prefix}{val:.0f} {unit}"
            return f"{prefix}{val:.1f} {unit}".replace(".", dec)
    return f"{prefix}{num_bytes} B"


def format_duration(seconds):
    if seconds is None or seconds < 0:
        return ""
    s = int(round(seconds))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    if h > 0:
        return f"{h}:{m:02d}:{sec:02d}"
    return f"{m}:{sec:02d}"


def format_timestamp(ts):
    if not ts:
        return ""
    try:
        dt = datetime.datetime.fromtimestamp(ts)
        return dt.strftime("%d/%m/%Y %H:%M")
    except (OSError, OverflowError, ValueError):
        return ""


def format_permissions(mode):
    try:
        rwx = stat.filemode(mode)[1:]
        octal = f"{stat.S_IMODE(mode):03o}"
        return f"{rwx} ({octal})"
    except Exception:
        return ""


def is_text_like(mime_type, path):
    """True se il file è ragionevolmente leggibile come testo/codice."""
    if mime_type:
        if mime_type.startswith("text/"):
            return True
        if mime_type in TEXT_MIME_EXTRAS or mime_type.endswith("+xml") or mime_type.endswith("+json"):
            return True
    if path:
        base = os.path.basename(path).lower()
        if base in TEXT_BASENAMES:
            return True
        _, ext = os.path.splitext(base)
        if ext in TEXT_EXTENSIONS:
            return True
    return False


def decode_text_snippet(raw, max_bytes=TEXT_PREVIEW_MAX_BYTES, max_lines=TEXT_PREVIEW_MAX_LINES):
    """Decodifica in sicurezza un buffer di byte come testo (scarta file binari con NUL).
    Restituisce (text, truncated) oppure (None, False) se binario."""
    if raw is None:
        return (None, False)
    if b"\x00" in raw[:4096]:
        return (None, False)
    truncated = len(raw) > max_bytes
    if truncated:
        raw = raw[:max_bytes]
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("latin-1", errors="replace")
    lines = text.splitlines()
    if len(lines) > max_lines:
        text = "\n".join(lines[:max_lines])
        truncated = True
    return (text, truncated)


def read_text_snippet(path, max_bytes=TEXT_PREVIEW_MAX_BYTES, max_lines=TEXT_PREVIEW_MAX_LINES):
    """Legge l'inizio di un file di testo in sicurezza (scarta file binari con NUL).
    Restituisce (text, truncated) oppure (None, False) se binario/illeggibile."""
    try:
        with open(path, "rb") as f:
            raw = f.read(max_bytes + 1)
    except OSError:
        return (None, False)
    return decode_text_snippet(raw, max_bytes=max_bytes, max_lines=max_lines)


def is_archive(mime_type, path):
    """True se il file è un archivio supportato (.zip, .7z, .rar, .tar, .tar.gz/bz2/xz/zst)."""
    if path:
        base = os.path.basename(path).lower()
        if base.endswith(ARCHIVE_EXTENSIONS):
            return True
    if mime_type and mime_type in ARCHIVE_MIMES:
        return True
    return False


def _normalize_archive_entry(raw_name):
    name = raw_name
    while name.startswith("./"):
        name = name[2:]
    name = name.lstrip("/")
    name = name.rstrip("/")
    if not name or name == ".":
        return None
    return name


def _is_compressed_tar(path):
    try:
        with open(path, "rb") as f:
            head = f.read(8)
        if any(head.startswith(m) for m in _COMPRESSED_TAR_MAGICS):
            return True
    except OSError:
        pass
    return os.path.basename(path).lower().endswith(COMPRESSED_TAR_EXTENSIONS)


def _is_libarchive_archive(head_bytes=b"", filename=""):
    if head_bytes and any(head_bytes.startswith(m) for m in _LIBARCHIVE_MAGICS):
        return True
    if filename:
        return os.path.basename(filename).lower().endswith(_LIBARCHIVE_EXTENSIONS)
    return False


def _get_libarchive():
    """Carica lazy `libarchive.so.13` via ctypes per ispezionare `.7z` e `.rar` (RAR4/RAR5)."""
    global _LIBARCHIVE_LIB, _LIBARCHIVE_LOADED
    if _LIBARCHIVE_LOADED:
        return _LIBARCHIVE_LIB
    _LIBARCHIVE_LOADED = True
    try:
        libname = ctypes.util.find_library("archive") or "libarchive.so.13"
        lib = ctypes.CDLL(libname)
        lib.archive_read_new.restype = ctypes.c_void_p
        lib.archive_read_support_filter_all.argtypes = [ctypes.c_void_p]
        lib.archive_read_support_filter_all.restype = ctypes.c_int
        lib.archive_read_support_format_7zip.argtypes = [ctypes.c_void_p]
        lib.archive_read_support_format_7zip.restype = ctypes.c_int
        lib.archive_read_support_format_rar.argtypes = [ctypes.c_void_p]
        lib.archive_read_support_format_rar.restype = ctypes.c_int
        lib.archive_read_support_format_rar5.argtypes = [ctypes.c_void_p]
        lib.archive_read_support_format_rar5.restype = ctypes.c_int
        lib.archive_read_open_filename.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t]
        lib.archive_read_open_filename.restype = ctypes.c_int
        lib.archive_read_open_memory.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t]
        lib.archive_read_open_memory.restype = ctypes.c_int
        lib.archive_read_next_header.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
        lib.archive_read_next_header.restype = ctypes.c_int
        lib.archive_entry_pathname_utf8.argtypes = [ctypes.c_void_p]
        lib.archive_entry_pathname_utf8.restype = ctypes.c_char_p
        lib.archive_entry_pathname.argtypes = [ctypes.c_void_p]
        lib.archive_entry_pathname.restype = ctypes.c_char_p
        lib.archive_entry_size.argtypes = [ctypes.c_void_p]
        lib.archive_entry_size.restype = ctypes.c_int64
        lib.archive_entry_filetype.argtypes = [ctypes.c_void_p]
        lib.archive_entry_filetype.restype = ctypes.c_uint
        lib.archive_read_free.argtypes = [ctypes.c_void_p]
        lib.archive_read_free.restype = ctypes.c_int
        _LIBARCHIVE_LIB = lib
    except Exception as e:
        log("libarchive non disponibile:", repr(e))
        _LIBARCHIVE_LIB = None
    return _LIBARCHIVE_LIB


def _inspect_libarchive(
    path=None,
    raw_bytes=None,
    compressed_size=0,
    max_entries=ARCHIVE_PREVIEW_MAX_ENTRIES,
):
    """Ispeziona `.7z` o `.rar` (RAR4/RAR5) via `libarchive` senza estrarre su disco."""
    lib = _get_libarchive()
    if lib is None:
        return None
    arch = lib.archive_read_new()
    if not arch:
        return None
    buf = None
    try:
        lib.archive_read_support_filter_all(arch)
        lib.archive_read_support_format_7zip(arch)
        lib.archive_read_support_format_rar(arch)
        lib.archive_read_support_format_rar5(arch)
        if raw_bytes is not None:
            buf = ctypes.create_string_buffer(raw_bytes, len(raw_bytes))
            rc = lib.archive_read_open_memory(arch, buf, len(raw_bytes))
        elif path:
            rc = lib.archive_read_open_filename(arch, os.fsencode(path), 65536)
        else:
            return None
        if rc != 0:
            return None

        dirs = 0
        files = 0
        uncompressed_size = 0
        entries = []
        scan_truncated = False
        had_error = False
        entry = ctypes.c_void_p()
        idx = 0
        while True:
            r = lib.archive_read_next_header(arch, ctypes.byref(entry))
            if r == 1:  # ARCHIVE_EOF
                break
            if r < 0 and r != -20:  # not ARCHIVE_WARN
                had_error = True
                break
            if idx >= ARCHIVE_MAX_SCAN_ENTRIES:
                scan_truncated = True
                break
            idx += 1
            raw_name = lib.archive_entry_pathname_utf8(entry) or lib.archive_entry_pathname(entry)
            if not raw_name:
                continue
            raw_str = raw_name.decode("utf-8", errors="replace")
            ft = lib.archive_entry_filetype(entry)
            is_dir = bool(stat.S_ISDIR(ft)) or raw_str.endswith("/")
            name = _normalize_archive_entry(raw_str)
            if name is None:
                continue
            size = 0 if is_dir else max(0, int(lib.archive_entry_size(entry)))
            if is_dir:
                dirs += 1
            else:
                files += 1
                uncompressed_size += size
            if len(entries) < max_entries:
                entries.append((name, size, is_dir))

        count = dirs + files
        if had_error and count == 0:
            return None
        return {
            "count": count,
            "dirs": dirs,
            "files": files,
            "uncompressed_size": uncompressed_size,
            "compressed_size": compressed_size,
            "entries": entries,
            "truncated": scan_truncated or had_error or (count > len(entries)),
            "partial": had_error,
        }
    except Exception as e:
        log("_inspect_libarchive errore:", repr(e))
        return None
    finally:
        lib.archive_read_free(arch)
        del buf


def _inspect_tar_streaming(
    path,
    compressed_size,
    max_entries=ARCHIVE_PREVIEW_MAX_ENTRIES,
    max_payload_bytes=ARCHIVE_STREAM_MAX_PAYLOAD_BYTES,
    max_seconds=ARCHIVE_STREAM_MAX_SECONDS,
):
    """Streaming rapido delle prime `max_entries` voci per tarball compressi > soglia,
    senza decomprimere l'intero archivio."""
    start = time.monotonic()
    dirs = 0
    files = 0
    uncompressed_size = 0
    entries = []
    streamed_payload = 0
    stopped_early = False

    try:
        with tarfile.open(path, mode="r|*") as tf:
            for member in tf:
                name = _normalize_archive_entry(member.name)
                if name is None:
                    continue
                if len(entries) >= max_entries:
                    stopped_early = True
                    break
                is_dir = member.isdir()
                size = 0 if is_dir else max(0, member.size)
                if is_dir:
                    dirs += 1
                else:
                    files += 1
                    uncompressed_size += size
                    streamed_payload += size
                entries.append((name, size, is_dir))
                if (
                    (max_payload_bytes is not None and streamed_payload > max_payload_bytes)
                    or (max_seconds is not None and (time.monotonic() - start) >= max_seconds)
                ):
                    stopped_early = True
                    break
    except Exception as e:
        log("_inspect_tar_streaming errore per", path, repr(e))
        if not entries:
            return None
        stopped_early = True

    count = dirs + files
    return {
        "count": count,
        "dirs": dirs,
        "files": files,
        "uncompressed_size": uncompressed_size,
        "compressed_size": compressed_size,
        "entries": entries,
        "truncated": stopped_early,
        "partial": stopped_early,
    }


def inspect_archive_bytes(raw_bytes, filename="", max_entries=ARCHIVE_PREVIEW_MAX_ENTRIES):
    """Ispeziona un archivio (.zip, .7z, .rar o .tar.*) già in memoria senza toccare il disco."""
    if not raw_bytes:
        return None
    compressed_size = len(raw_bytes)
    bio = io.BytesIO(raw_bytes)
    try:
        if zipfile.is_zipfile(bio):
            bio.seek(0)
            dirs = 0
            files = 0
            uncompressed_size = 0
            entries = []
            scan_truncated = False
            with zipfile.ZipFile(bio, "r") as zf:
                for idx, zi in enumerate(zf.infolist()):
                    if idx >= ARCHIVE_MAX_SCAN_ENTRIES:
                        scan_truncated = True
                        break
                    name = _normalize_archive_entry(zi.filename)
                    if name is None:
                        continue
                    is_dir = zi.is_dir()
                    size = 0 if is_dir else max(0, zi.file_size)
                    if is_dir:
                        dirs += 1
                    else:
                        files += 1
                        uncompressed_size += size
                    if len(entries) < max_entries:
                        entries.append((name, size, is_dir))
            count = dirs + files
            return {
                "count": count,
                "dirs": dirs,
                "files": files,
                "uncompressed_size": uncompressed_size,
                "compressed_size": compressed_size,
                "entries": entries,
                "truncated": scan_truncated or (count > len(entries)),
                "partial": False,
            }

        if _is_libarchive_archive(raw_bytes[:16], filename=filename):
            return _inspect_libarchive(
                raw_bytes=raw_bytes,
                compressed_size=compressed_size,
                max_entries=max_entries,
            )

        bio.seek(0)
        dirs = 0
        files = 0
        uncompressed_size = 0
        entries = []
        scan_truncated = False
        with tarfile.open(fileobj=bio, mode="r:*") as tf:
            for idx, member in enumerate(tf):
                if idx >= ARCHIVE_MAX_SCAN_ENTRIES:
                    scan_truncated = True
                    break
                name = _normalize_archive_entry(member.name)
                if name is None:
                    continue
                is_dir = member.isdir()
                size = 0 if is_dir else max(0, member.size)
                if is_dir:
                    dirs += 1
                else:
                    files += 1
                    uncompressed_size += size
                if len(entries) < max_entries:
                    entries.append((name, size, is_dir))
        count = dirs + files
        return {
            "count": count,
            "dirs": dirs,
            "files": files,
            "uncompressed_size": uncompressed_size,
            "compressed_size": compressed_size,
            "entries": entries,
            "truncated": scan_truncated or (count > len(entries)),
            "partial": False,
        }
    except Exception as e:
        log("inspect_archive_bytes errore per", filename, repr(e))
        return None


def inspect_archive(
    path,
    max_entries=ARCHIVE_PREVIEW_MAX_ENTRIES,
    max_tar_bytes=ARCHIVE_TAR_MAX_BYTES,
):
    """Ispeziona un archivio locale (.zip, .7z, .rar o .tar.*) senza estrarlo.
    Per i tarball compressi oltre `max_tar_bytes`, legge in streaming solo le prime voci
    (`partial=True`) in pochi millisecondi. Restituisce None se corrotto o illeggibile."""
    if not path or not os.path.isfile(path):
        return None
    try:
        compressed_size = os.path.getsize(path)
    except OSError:
        return None

    try:
        if zipfile.is_zipfile(path):
            dirs = 0
            files = 0
            uncompressed_size = 0
            entries = []
            scan_truncated = False
            with zipfile.ZipFile(path, "r") as zf:
                for idx, zi in enumerate(zf.infolist()):
                    if idx >= ARCHIVE_MAX_SCAN_ENTRIES:
                        scan_truncated = True
                        break
                    name = _normalize_archive_entry(zi.filename)
                    if name is None:
                        continue
                    is_dir = zi.is_dir()
                    size = 0 if is_dir else max(0, zi.file_size)
                    if is_dir:
                        dirs += 1
                    else:
                        files += 1
                        uncompressed_size += size
                    if len(entries) < max_entries:
                        entries.append((name, size, is_dir))
            count = dirs + files
            return {
                "count": count,
                "dirs": dirs,
                "files": files,
                "uncompressed_size": uncompressed_size,
                "compressed_size": compressed_size,
                "entries": entries,
                "truncated": scan_truncated or (count > len(entries)),
                "partial": False,
            }

        head = b""
        try:
            with open(path, "rb") as f:
                head = f.read(16)
        except OSError:
            pass
        if _is_libarchive_archive(head, filename=path):
            return _inspect_libarchive(
                path=path,
                compressed_size=compressed_size,
                max_entries=max_entries,
            )

        if _is_compressed_tar(path) and max_tar_bytes is not None and compressed_size > max_tar_bytes:
            return _inspect_tar_streaming(
                path, compressed_size=compressed_size, max_entries=max_entries
            )

        dirs = 0
        files = 0
        uncompressed_size = 0
        entries = []
        scan_truncated = False
        with tarfile.open(path, "r:*") as tf:
            for idx, member in enumerate(tf):
                if idx >= ARCHIVE_MAX_SCAN_ENTRIES:
                    scan_truncated = True
                    break
                name = _normalize_archive_entry(member.name)
                if name is None:
                    continue
                is_dir = member.isdir()
                size = 0 if is_dir else max(0, member.size)
                if is_dir:
                    dirs += 1
                else:
                    files += 1
                    uncompressed_size += size
                if len(entries) < max_entries:
                    entries.append((name, size, is_dir))
        count = dirs + files
        return {
            "count": count,
            "dirs": dirs,
            "files": files,
            "uncompressed_size": uncompressed_size,
            "compressed_size": compressed_size,
            "entries": entries,
            "truncated": scan_truncated or (count > len(entries)),
            "partial": False,
        }
    except Exception as e:
        log("inspect_archive errore per", path, repr(e))
        return None


def is_json_file(mime_type, path):
    """True se il file è JSON."""
    if mime_type == "application/json" or (mime_type and mime_type.endswith("+json")):
        return True
    if path:
        _, ext = os.path.splitext(os.path.basename(path).lower())
        if ext == ".json":
            return True
    return False


def is_csv_file(mime_type, path):
    """Restituisce '\\t' per TSV, '' per CSV (auto-detect delimitatore), oppure None."""
    if mime_type == "text/tab-separated-values":
        return "\t"
    if mime_type == "text/csv":
        return ""
    if path:
        _, ext = os.path.splitext(os.path.basename(path).lower())
        if ext == ".tsv":
            return "\t"
        if ext == ".csv":
            return ""
    return None


def _format_json_preview_ex(text, max_chars=TEXT_PREVIEW_MAX_BYTES):
    """Formatta JSON (es. minificato) con indent=2; restituisce (testo, troncato).
    In caso di JSON non valido restituisce (text, False)."""
    if not text or not text.strip():
        return (text, False)
    try:
        parsed = json.loads(text)
    except (ValueError, TypeError):
        return (text, False)
    pretty = json.dumps(parsed, indent=2, ensure_ascii=False)
    if max_chars is not None and len(pretty) > max_chars:
        cut = pretty[:max_chars]
        nl = cut.rfind("\n")
        if nl > 0:
            cut = cut[:nl]
        return (cut, True)
    return (pretty, False)


def format_json_preview(text, max_chars=TEXT_PREVIEW_MAX_BYTES):
    """Formatta JSON valido con indent=2; fallback al testo grezzo se non valido."""
    formatted, _ = _format_json_preview_ex(text, max_chars=max_chars)
    return formatted


def _detect_csv_delimiter(sample):
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
        return dialect.delimiter
    except csv.Error:
        first_line = ""
        for line in sample.splitlines():
            if line.strip():
                first_line = line
                break
        if "\t" in first_line:
            return "\t"
        if first_line.count(";") > first_line.count(","):
            return ";"
        return ","


def _format_table_rows(
    rows,
    max_rows=CSV_PREVIEW_MAX_ROWS,
    max_cols=CSV_PREVIEW_MAX_COLS,
    max_col_width=CSV_PREVIEW_MAX_COL_WIDTH,
    rows_truncated=False,
):
    """Formatta una lista di righe in colonne allineate con separatore di intestazione.
    Restituisce (testo_formattato, troncato)."""
    if not rows:
        return ("", False)

    if len(rows) > max_rows:
        rows = rows[:max_rows]
        rows_truncated = True

    total_cols = max(len(r) for r in rows)
    if total_cols == 0:
        return ("", False)

    cols_truncated = total_cols > max_cols
    ncols = min(total_cols, max_cols)

    norm_rows = []
    for row_idx, row in enumerate(rows):
        norm = []
        for c in range(ncols):
            cell = row[c] if c < len(row) else ""
            cell = str(cell).replace("\r\n", " ").replace("\n", " ").replace("\r", " ").strip()
            if max_col_width and len(cell) > max_col_width:
                cell = cell[: max_col_width - 1] + "…"
            norm.append(cell)
        if cols_truncated:
            norm.append(f"(+{total_cols - max_cols})" if row_idx == 0 else "…")
        norm_rows.append(norm)

    display_cols = len(norm_rows[0])
    widths = [max(1, max(len(r[c]) for r in norm_rows)) for c in range(display_cols)]

    out_lines = [
        " │ ".join(norm_rows[0][c].ljust(widths[c]) for c in range(display_cols)).rstrip(),
        "─┼─".join("─" * widths[c] for c in range(display_cols)),
    ]
    for row in norm_rows[1:]:
        out_lines.append(
            " │ ".join(row[c].ljust(widths[c]) for c in range(display_cols)).rstrip()
        )

    return ("\n".join(out_lines), rows_truncated or cols_truncated)


def _format_csv_preview_ex(
    text,
    delimiter=None,
    max_rows=CSV_PREVIEW_MAX_ROWS,
    max_cols=CSV_PREVIEW_MAX_COLS,
    max_col_width=CSV_PREVIEW_MAX_COL_WIDTH,
):
    """Formatta CSV/TSV in colonne allineate con separatore di intestazione.
    Restituisce (testo_formattato, troncato)."""
    if not text or not text.strip():
        return (text, False)
    cleaned = text.lstrip("\ufeff")
    delim = delimiter if delimiter else _detect_csv_delimiter(cleaned[:4096])

    rows = []
    rows_truncated = False
    try:
        reader = csv.reader(io.StringIO(cleaned), delimiter=delim)
        for row in reader:
            if not row:
                continue
            if len(rows) >= max_rows:
                rows_truncated = True
                break
            rows.append(row)
    except csv.Error:
        return (text, False)

    if not rows:
        return (text, False)

    formatted, truncated = _format_table_rows(
        rows,
        max_rows=max_rows,
        max_cols=max_cols,
        max_col_width=max_col_width,
        rows_truncated=rows_truncated,
    )
    if not formatted:
        return (text, False)
    return (formatted, truncated)


def format_csv_preview(
    text,
    delimiter=None,
    max_rows=CSV_PREVIEW_MAX_ROWS,
    max_cols=CSV_PREVIEW_MAX_COLS,
):
    """Formatta CSV/TSV in colonne allineate con linea separatrice per l'intestazione."""
    formatted, _ = _format_csv_preview_ex(
        text, delimiter=delimiter, max_rows=max_rows, max_cols=max_cols
    )
    return formatted


# --- supporto Markdown nativo (pure Python -> blocchi e span per Gtk.TextView) --------


def is_markdown_file(mime_type, path):
    """True se il file è Markdown (.md, .markdown, .mdown, .mkd)."""
    if mime_type and mime_type.lower() in MARKDOWN_MIMES:
        return True
    if path:
        _, ext = os.path.splitext(os.path.basename(path).lower())
        if ext in MARKDOWN_EXTENSIONS:
            return True
    return False


def strip_markdown_frontmatter(text):
    """Estrae un eventuale frontmatter YAML `--- ... ---` all'inizio del documento.
    Restituisce `(body_text, meta_dict)` con eventuali `title` e `author`."""
    if not text:
        return ("", {})
    cleaned = text.lstrip("\ufeff")
    lines = cleaned.splitlines()
    if not lines or lines[0].strip() != "---":
        return (cleaned, {})
    end_idx = None
    for idx in range(1, min(len(lines), 40)):
        if lines[idx].strip() in ("---", "..."):
            end_idx = idx
            break
    if end_idx is None:
        return (cleaned, {})
    meta = {}
    for line in lines[1:end_idx]:
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        key = k.strip().lower()
        val = v.strip().strip("\"'").strip()
        if key in ("title", "author") and val and key not in meta:
            meta[key] = val
    body = "\n".join(lines[end_idx + 1 :]).lstrip("\n")
    return (body, meta)


_MD_LINK_OR_IMG_RE = re.compile(
    r"(!)?\[([^\]]*)\]\(([^)\s]+)(?:\s+[\"'][^\"']*[\"'])?\)"
)
_MD_AUTOLINK_RE = re.compile(r"<((?:https?://|mailto:)[^>\s]+)>")
_MD_HTML_IMG_RE = re.compile(
    r"<img\b[^>]*\bsrc=[\"']([^\"']+)[\"'][^>]*>", re.IGNORECASE
)
_MD_HTML_ALT_RE = re.compile(r"\balt=[\"']([^\"']*)[\"']", re.IGNORECASE)
_MD_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_MD_HEADING_RE = re.compile(r"^(#{1,6})(?:\s+(.*))?$")
_MD_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})(.*)$")
_MD_HR_RE = re.compile(r"^\s*(?:(?:\*\s*){3,}|(?:-\s*){3,}|(?:_\s*){3,})\s*$")
_MD_UL_RE = re.compile(r"^(\s*)[-*+]\s+(.*)$")
_MD_OL_RE = re.compile(r"^(\s*)(\d+)[.)]\s+(.*)$")
_MD_TASK_RE = re.compile(r"^\[([ xX])\]\s+(.*)$")
_MD_TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{2,}:?(?:\s*\|\s*:?-{2,}:?)*\s*\|?\s*$")
_MD_ALERT_RE = re.compile(r"^\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]\s*$", re.IGNORECASE)


def parse_markdown_inline(text, bold=False, italic=False, strike=False, href=None):
    """Trasforma una riga Markdown in una lista di span stilizzati."""
    spans = []
    n = len(text)
    i = 0
    buf = []

    def _flush():
        if buf:
            spans.append(
                {
                    "text": "".join(buf),
                    "bold": bold,
                    "italic": italic,
                    "strike": strike,
                    "code": False,
                    "href": href,
                }
            )
            buf.clear()

    while i < n:
        ch = text[i]

        # Escape con backslash
        if ch == "\\" and i + 1 < n and text[i + 1] in "\\`*_{}[]()#+-.!~|<>":
            buf.append(text[i + 1])
            i += 2
            continue

        # Codice inline (`...` o ``...``)
        if ch == "`":
            ticks = 1
            while i + ticks < n and text[i + ticks] == "`":
                ticks += 1
            delim = "`" * ticks
            end = text.find(delim, i + ticks)
            if end != -1:
                _flush()
                code_txt = text[i + ticks : end]
                if len(code_txt) >= 2 and code_txt.startswith(" ") and code_txt.endswith(" "):
                    code_txt = code_txt[1:-1]
                spans.append(
                    {
                        "text": code_txt,
                        "bold": bold,
                        "italic": italic,
                        "strike": strike,
                        "code": True,
                        "href": href,
                    }
                )
                i = end + ticks
                continue

        # Link o immagine inline: [testo](url) / ![alt](src)
        if ch in ("[", "!"):
            m = _MD_LINK_OR_IMG_RE.match(text, i)
            if m:
                _flush()
                is_img = bool(m.group(1))
                label = m.group(2)
                url = m.group(3).strip("<>")
                if is_img:
                    alt = label or os.path.basename(url) or "image"
                    img_href = url if url.startswith(("http://", "https://")) else None
                    spans.append(
                        {
                            "text": f"🖼 {alt}",
                            "bold": False,
                            "italic": True,
                            "strike": False,
                            "code": False,
                            "href": img_href,
                        }
                    )
                else:
                    inner = parse_markdown_inline(
                        label or url,
                        bold=bold,
                        italic=italic,
                        strike=strike,
                        href=url,
                    )
                    spans.extend(inner)
                i = m.end()
                continue

        # Autolink <https://...>
        if ch == "<":
            m = _MD_AUTOLINK_RE.match(text, i)
            if m:
                _flush()
                url = m.group(1)
                spans.append(
                    {
                        "text": url,
                        "bold": bold,
                        "italic": italic,
                        "strike": strike,
                        "code": False,
                        "href": url,
                    }
                )
                i = m.end()
                continue

        # Barrato ~~...~~
        if ch == "~" and text.startswith("~~", i) and not strike:
            end = text.find("~~", i + 2)
            if end != -1 and end > i + 2:
                _flush()
                spans.extend(
                    parse_markdown_inline(
                        text[i + 2 : end],
                        bold=bold,
                        italic=italic,
                        strike=True,
                        href=href,
                    )
                )
                i = end + 2
                continue

        # Grassetto+corsivo ***...*** o ___...___
        if ch in ("*", "_") and text.startswith(ch * 3, i) and not (bold and italic):
            if ch == "_" and i > 0 and text[i - 1].isalnum():
                buf.append(ch)
                i += 1
                continue
            delim = ch * 3
            end = text.find(delim, i + 3)
            if end != -1 and end > i + 3:
                _flush()
                spans.extend(
                    parse_markdown_inline(
                        text[i + 3 : end],
                        bold=True,
                        italic=True,
                        strike=strike,
                        href=href,
                    )
                )
                i = end + 3
                continue

        # Grassetto **...** o __...__
        if ch in ("*", "_") and text.startswith(ch * 2, i) and not bold:
            if ch == "_" and i > 0 and text[i - 1].isalnum():
                buf.append(ch)
                i += 1
                continue
            delim = ch * 2
            end = text.find(delim, i + 2)
            if end != -1 and end > i + 2 and text[i + 2] != " ":
                _flush()
                spans.extend(
                    parse_markdown_inline(
                        text[i + 2 : end],
                        bold=True,
                        italic=italic,
                        strike=strike,
                        href=href,
                    )
                )
                i = end + 2
                continue

        # Corsivo *...* o _..._ (evita underscore dentro identificatori snake_case)
        if ch in ("*", "_") and not italic:
            if ch == "_" and i > 0 and text[i - 1].isalnum():
                buf.append(ch)
                i += 1
                continue
            if i + 1 < n and text[i + 1] not in (" ", ch):
                end = i + 1
                found = -1
                while end < n:
                    pos = text.find(ch, end)
                    if pos == -1:
                        break
                    if pos > i + 1 and text[pos - 1] != " " and text[pos - 1] != "\\":
                        if ch == "_" and pos + 1 < n and text[pos + 1].isalnum():
                            end = pos + 1
                            continue
                        found = pos
                        break
                    end = pos + 1
                if found != -1:
                    _flush()
                    spans.extend(
                        parse_markdown_inline(
                            text[i + 1 : found],
                            bold=bold,
                            italic=True,
                            strike=strike,
                            href=href,
                        )
                    )
                    i = found + 1
                    continue

        buf.append(ch)
        i += 1

    _flush()
    return spans


def _split_md_table_row(line):
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    cells = []
    cur = []
    esc = False
    for ch in s:
        if esc:
            cur.append(ch)
            esc = False
        elif ch == "\\":
            esc = True
        elif ch == "|":
            cells.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    cells.append("".join(cur).strip())
    return cells


def _extract_standalone_image(line):
    s = line.strip()
    m = _MD_LINK_OR_IMG_RE.fullmatch(s)
    if m and m.group(1):
        return (m.group(2).strip(), m.group(3).strip("<>"))
    hm = _MD_HTML_IMG_RE.search(s)
    if hm:
        stripped_html = re.sub(r"<[^>]+>", "", s).strip()
        if not stripped_html:
            alt_m = _MD_HTML_ALT_RE.search(hm.group(0))
            return ((alt_m.group(1).strip() if alt_m else ""), hm.group(1).strip())
    return None


def parse_markdown_blocks(text):
    """Parsing pure-Python di Markdown (GFM) in una sequenza di blocchi strutturati."""
    cleaned = _MD_HTML_COMMENT_RE.sub("", text or "")
    lines = cleaned.splitlines()
    blocks = []
    n = len(lines)
    i = 0

    while i < n:
        line = lines[i]
        stripped = line.strip()
        if not stripped:
            i += 1
            continue

        # Blocco codice fenced (``` o ~~~)
        fm = _MD_FENCE_RE.match(line)
        if fm:
            fence_char = fm.group(1)[0]
            fence_len = len(fm.group(1))
            lang = fm.group(2).strip().split()[0] if fm.group(2).strip() else ""
            code_lines = []
            i += 1
            while i < n:
                end_m = _MD_FENCE_RE.match(lines[i])
                if (
                    end_m
                    and end_m.group(1)[0] == fence_char
                    and len(end_m.group(1)) >= fence_len
                    and not end_m.group(2).strip()
                ):
                    i += 1
                    break
                code_lines.append(lines[i])
                i += 1
            blocks.append({"type": "code", "lang": lang, "text": "\n".join(code_lines)})
            continue

        # Titoli ATX (# .. ######)
        hm = _MD_HEADING_RE.match(stripped)
        if hm:
            level = len(hm.group(1))
            htext = re.sub(r"\s+#+\s*$", "", (hm.group(2) or "").strip())
            blocks.append(
                {
                    "type": "heading",
                    "level": level,
                    "spans": parse_markdown_inline(htext),
                }
            )
            i += 1
            continue

        # Linea orizzontale (---, ***, ___)
        if _MD_HR_RE.match(line):
            blocks.append({"type": "hr"})
            i += 1
            continue

        # Immagine standalone (![alt](src) o <img ...>)
        img = _extract_standalone_image(line)
        if img is not None:
            blocks.append({"type": "image", "alt": img[0], "src": img[1]})
            i += 1
            continue

        # Tabella GFM (header con `|` + riga separatore `---`)
        if "|" in line and i + 1 < n and _MD_TABLE_SEP_RE.match(lines[i + 1]):
            header = _split_md_table_row(line)
            rows = [header]
            i += 2
            while i < n and lines[i].strip() and "|" in lines[i]:
                rows.append(_split_md_table_row(lines[i]))
                i += 1
            blocks.append({"type": "table", "rows": rows})
            continue

        # Citazione (> ...) e GitHub Alerts (> [!NOTE], > [!WARNING], ...)
        if stripped.startswith(">"):
            q_lines = []
            while i < n and lines[i].lstrip().startswith(">"):
                q_line = lines[i].lstrip()[1:]
                if q_line.startswith(" "):
                    q_line = q_line[1:]
                q_lines.append(q_line.rstrip())
                i += 1
            alert = None
            if q_lines:
                am = _MD_ALERT_RE.match(q_lines[0].strip())
                if am:
                    alert = am.group(1).upper()
                    q_lines = q_lines[1:]
            q_text = "\n".join(ql for ql in q_lines if ql.strip() or len(q_lines) > 1).strip()
            blocks.append(
                {
                    "type": "blockquote",
                    "alert": alert,
                    "spans": parse_markdown_inline(q_text) if q_text else [],
                }
            )
            continue

        # Liste (puntate, numerate, checklist)
        ulm = _MD_UL_RE.match(line)
        olm = None if ulm else _MD_OL_RE.match(line)
        if ulm or olm:
            if ulm:
                indent_spaces = len(ulm.group(1).replace("\t", "  "))
                level = min(3, indent_spaces // 2)
                item_text = ulm.group(2).strip()
                tm = _MD_TASK_RE.match(item_text)
                if tm:
                    checked = tm.group(1).lower() == "x"
                    marker = "☑" if checked else "☐"
                    item_text = tm.group(2).strip()
                else:
                    checked = None
                    marker = ("•", "◦", "▪", "▫")[level]
                ordered = False
            else:
                indent_spaces = len(olm.group(1).replace("\t", "  "))
                level = min(3, indent_spaces // 2)
                marker = f"{olm.group(2)}."
                item_text = olm.group(3).strip()
                checked = None
                ordered = True
            i += 1
            # Raccoglie eventuali righe di continuazione indentate
            cont = [item_text]
            while i < n:
                nxt = lines[i]
                if not nxt.strip():
                    break
                if (
                    _MD_UL_RE.match(nxt)
                    or _MD_OL_RE.match(nxt)
                    or _MD_HEADING_RE.match(nxt.strip())
                    or _MD_FENCE_RE.match(nxt)
                    or _MD_HR_RE.match(nxt)
                    or nxt.lstrip().startswith(">")
                ):
                    break
                if nxt.startswith((" ", "\t")):
                    cont.append(nxt.strip())
                    i += 1
                else:
                    break
            blocks.append(
                {
                    "type": "list_item",
                    "indent": level,
                    "ordered": ordered,
                    "marker": marker,
                    "checked": checked,
                    "spans": parse_markdown_inline(" ".join(cont)),
                }
            )
            continue

        # Titolo Setext (riga seguita da === o ---)
        if i + 1 < n and re.match(r"^\s*(=+|-+)\s*$", lines[i + 1]):
            level = 1 if lines[i + 1].strip().startswith("=") else 2
            blocks.append(
                {
                    "type": "heading",
                    "level": level,
                    "spans": parse_markdown_inline(stripped),
                }
            )
            i += 2
            continue

        # Paragrafo normale (unisce righe contigue)
        p_lines = [stripped]
        i += 1
        while i < n:
            nxt = lines[i]
            ns = nxt.strip()
            if not ns:
                break
            if (
                _MD_HEADING_RE.match(ns)
                or _MD_FENCE_RE.match(nxt)
                or _MD_HR_RE.match(nxt)
                or ns.startswith(">")
                or _MD_UL_RE.match(nxt)
                or _MD_OL_RE.match(nxt)
                or _extract_standalone_image(nxt) is not None
                or ("|" in nxt and i + 1 < n and _MD_TABLE_SEP_RE.match(lines[i + 1]))
            ):
                break
            p_lines.append(ns)
            i += 1
        blocks.append(
            {
                "type": "paragraph",
                "spans": parse_markdown_inline(" ".join(p_lines)),
            }
        )

    return blocks


# --- supporto file Office (ibrido: pure-Python + LibreOffice -> PDF con cache) --------


def is_office_file(mime_type, path):
    """True se il file è un documento, foglio di calcolo o presentazione Office/ODF."""
    if mime_type and mime_type.lower() in OFFICE_MIMES:
        return True
    if path:
        _, ext = os.path.splitext(os.path.basename(path).lower())
        if ext in OFFICE_EXTENSIONS:
            return True
    return False


def find_libreoffice_binary():
    """Restituisce il percorso di `soffice` o `libreoffice` se installato, altrimenti None."""
    return shutil.which("soffice") or shutil.which("libreoffice")


def office_cache_key(path, mtime, size):
    """Chiave deterministica per il PDF cachato di un file Office locale."""
    try:
        real = os.path.realpath(path)
    except OSError:
        real = path or ""
    m_ms = int(round(float(mtime) * 1000)) if mtime else 0
    sz = int(size) if size else 0
    digest = hashlib.sha256(f"local|{real}|{m_ms}|{sz}".encode("utf-8", errors="replace")).hexdigest()
    return f"{digest[:32]}.pdf"


def office_remote_cache_key(raw_bytes):
    """Chiave deterministica per il PDF cachato di un file Office remoto (hash del contenuto)."""
    h = hashlib.sha256()
    h.update(b"remote|")
    h.update(raw_bytes or b"")
    return f"{h.hexdigest()[:32]}.pdf"


def prune_office_cache(
    cache_dir=OFFICE_CACHE_DIR,
    max_files=OFFICE_CACHE_MAX_FILES,
    max_bytes=OFFICE_CACHE_MAX_BYTES,
):
    """Mantiene la cache PDF Office entro i limiti LRU e ripulisce eventuali dir temporanee obsolete."""
    if not cache_dir or not os.path.isdir(cache_dir):
        return
    now = time.time()
    pdfs = []
    try:
        with os.scandir(cache_dir) as it:
            for entry in it:
                try:
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if entry.is_dir(follow_symlinks=False) and entry.name.startswith(".tmp-"):
                    if (now - st.st_mtime) > 300:
                        shutil.rmtree(entry.path, ignore_errors=True)
                elif entry.is_file(follow_symlinks=False) and entry.name.endswith(".pdf"):
                    pdfs.append((st.st_mtime, st.st_size, entry.path))
    except OSError:
        return

    pdfs.sort(key=lambda item: item[0], reverse=True)
    kept_bytes = 0
    for idx, (_mtime, sz, p) in enumerate(pdfs):
        if idx >= max_files or (kept_bytes + sz) > max_bytes:
            try:
                os.unlink(p)
            except OSError:
                pass
        else:
            kept_bytes += sz


def _merge_meta_rows(primary_rows, secondary_rows):
    """Unisce due liste di metadati `(chiave, valore)` evitando chiavi duplicate."""
    out = []
    seen = set()
    for rows in (primary_rows, secondary_rows):
        if not rows:
            continue
        for k, v in rows:
            if not k or not v or k in seen:
                continue
            seen.add(k)
            out.append((k, v))
    return out


def office_metadata_rows(info):
    """Converte il dizionario prodotto da `inspect_office_*` in righe metadati."""
    if not isinstance(info, dict):
        return []
    rows = []
    if info.get("sheets"):
        rows.append((_("meta_sheets"), str(info["sheets"])))
    if info.get("slides"):
        rows.append((_("meta_slides"), str(info["slides"])))
    elif info.get("pages"):
        rows.append((_("meta_pages"), str(info["pages"])))
    if info.get("words"):
        rows.append((_("meta_words"), str(info["words"])))
    if info.get("title"):
        rows.append((_("meta_title"), info["title"]))
    if info.get("author"):
        rows.append((_("meta_author"), info["author"]))
    return rows


def _xml_local_name(tag):
    if not isinstance(tag, str):
        return ""
    if "}" in tag:
        return tag.rsplit("}", 1)[1]
    return tag


def _read_zip_member_capped(zf, name, max_bytes=OFFICE_XML_MAX_BYTES):
    try:
        with zf.open(name, "r") as f:
            data = f.read(max_bytes + 1)
        if len(data) > max_bytes:
            return None
        return data
    except Exception:
        return None


def _parse_positive_int(text):
    if not text:
        return None
    try:
        val = int(str(text).strip())
        return val if val > 0 else None
    except ValueError:
        return None


def _excel_col_index(cell_ref):
    idx = 0
    found = False
    for ch in cell_ref or "":
        if "A" <= ch <= "Z":
            idx = idx * 26 + (ord(ch) - ord("A") + 1)
            found = True
        elif "a" <= ch <= "z":
            idx = idx * 26 + (ord(ch) - ord("a") + 1)
            found = True
        else:
            break
    return (idx - 1) if found else -1


def _parse_ooxml_metadata(zf, info):
    core_xml = _read_zip_member_capped(zf, "docProps/core.xml", max_bytes=512 * 1024)
    if core_xml:
        try:
            root = ET.fromstring(core_xml)
            for el in root.iter():
                lname = _xml_local_name(el.tag)
                txt = (el.text or "").strip()
                if not txt:
                    continue
                if lname == "title" and not info.get("title"):
                    info["title"] = txt
                elif lname == "creator" and not info.get("author"):
                    info["author"] = txt
        except ET.ParseError:
            pass

    app_xml = _read_zip_member_capped(zf, "docProps/app.xml", max_bytes=512 * 1024)
    if app_xml:
        try:
            root = ET.fromstring(app_xml)
            for el in root.iter():
                lname = _xml_local_name(el.tag)
                val = _parse_positive_int(el.text)
                if val is None:
                    continue
                if lname == "Pages" and not info.get("pages"):
                    info["pages"] = val
                elif lname == "Slides" and not info.get("slides"):
                    info["slides"] = val
                elif lname == "Words" and not info.get("words"):
                    info["words"] = val
        except ET.ParseError:
            pass

    for thumb_name in ("docProps/thumbnail.png", "docProps/thumbnail.jpeg", "docProps/thumbnail.jpg"):
        if thumb_name in zf.namelist():
            data = _read_zip_member_capped(zf, thumb_name, max_bytes=2 * 1024 * 1024)
            if data:
                info["thumbnail_bytes"] = data
                break


def _extract_docx_text(zf, max_chars=TEXT_PREVIEW_MAX_BYTES, max_lines=TEXT_PREVIEW_MAX_LINES):
    lines = []
    total_chars = 0
    truncated = False
    try:
        with zf.open("word/document.xml", "r") as stream:
            for _ev, elem in ET.iterparse(stream, events=("end",)):
                if _xml_local_name(elem.tag) == "p":
                    parts = []
                    for node in elem.iter():
                        ln = _xml_local_name(node.tag)
                        if ln == "t" and node.text:
                            parts.append(node.text)
                        elif ln == "tab":
                            parts.append("\t")
                        elif ln in ("br", "cr"):
                            parts.append("\n")
                    para = "".join(parts).rstrip()
                    if para:
                        for subline in para.splitlines():
                            lines.append(subline)
                            total_chars += len(subline) + 1
                            if len(lines) >= max_lines or total_chars >= max_chars:
                                truncated = True
                                break
                    elem.clear()
                    if truncated:
                        break
    except Exception:
        pass
    text = "\n".join(lines)
    if len(text) > max_chars:
        text = text[:max_chars]
        truncated = True
    return (text, truncated)


def _extract_xlsx_preview(zf, info):
    names = set(zf.namelist())
    sheet_names = []
    first_rid = None

    if "xl/workbook.xml" in names:
        wb_data = _read_zip_member_capped(zf, "xl/workbook.xml", max_bytes=1024 * 1024)
        if wb_data:
            try:
                root = ET.fromstring(wb_data)
                for el in root.iter():
                    if _xml_local_name(el.tag) == "sheet":
                        nm = el.attrib.get("name", "").strip()
                        if nm:
                            sheet_names.append(nm)
                        if first_rid is None:
                            for ak, av in el.attrib.items():
                                if _xml_local_name(ak) == "id" and av:
                                    first_rid = av
                                    break
            except ET.ParseError:
                pass

    if sheet_names:
        info["sheets"] = len(sheet_names)

    first_sheet_path = None
    if first_rid and "xl/_rels/workbook.xml.rels" in names:
        rels_data = _read_zip_member_capped(zf, "xl/_rels/workbook.xml.rels", max_bytes=512 * 1024)
        if rels_data:
            try:
                root = ET.fromstring(rels_data)
                for el in root.iter():
                    if _xml_local_name(el.tag) == "Relationship" and el.attrib.get("Id") == first_rid:
                        tgt = (el.attrib.get("Target") or "").lstrip("/")
                        if tgt:
                            cand = tgt if tgt.startswith("xl/") else f"xl/{tgt}"
                            if cand in names:
                                first_sheet_path = cand
                        break
            except ET.ParseError:
                pass

    if first_sheet_path is None:
        if "xl/worksheets/sheet1.xml" in names:
            first_sheet_path = "xl/worksheets/sheet1.xml"
        else:
            ws_files = sorted(n for n in names if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"))
            if ws_files:
                first_sheet_path = ws_files[0]

    if first_sheet_path is None:
        return ("", False)

    shared_strings = []
    if "xl/sharedStrings.xml" in names:
        try:
            with zf.open("xl/sharedStrings.xml", "r") as stream:
                for _ev, elem in ET.iterparse(stream, events=("end",)):
                    if _xml_local_name(elem.tag) == "si":
                        txt = "".join(
                            node.text for node in elem.iter()
                            if _xml_local_name(node.tag) == "t" and node.text
                        )
                        shared_strings.append(txt)
                        elem.clear()
                        if len(shared_strings) >= 50_000:
                            break
        except Exception:
            pass

    rows = []
    rows_truncated = False
    try:
        with zf.open(first_sheet_path, "r") as stream:
            for _ev, elem in ET.iterparse(stream, events=("end",)):
                if _xml_local_name(elem.tag) == "row":
                    row_cells = []
                    for cell in elem:
                        if _xml_local_name(cell.tag) != "c":
                            continue
                        col_idx = _excel_col_index(cell.attrib.get("r", ""))
                        if col_idx < 0:
                            col_idx = len(row_cells)
                        if col_idx > CSV_PREVIEW_MAX_COLS + 2:
                            if len(row_cells) <= CSV_PREVIEW_MAX_COLS:
                                row_cells.extend([""] * (CSV_PREVIEW_MAX_COLS + 1 - len(row_cells)))
                            continue
                        ctype = cell.attrib.get("t", "")
                        val = ""
                        if ctype == "inlineStr":
                            val = "".join(
                                node.text for node in cell.iter()
                                if _xml_local_name(node.tag) == "t" and node.text
                            )
                        else:
                            v_text = ""
                            for ch in cell:
                                if _xml_local_name(ch.tag) == "v" and ch.text is not None:
                                    v_text = ch.text
                                    break
                            if ctype == "s":
                                try:
                                    sidx = int(v_text)
                                    val = shared_strings[sidx] if 0 <= sidx < len(shared_strings) else ""
                                except (ValueError, IndexError):
                                    val = ""
                            elif ctype == "b":
                                val = "TRUE" if v_text == "1" else "FALSE"
                            else:
                                val = v_text
                        while len(row_cells) <= col_idx:
                            row_cells.append("")
                        row_cells[col_idx] = val

                    while row_cells and not row_cells[-1]:
                        row_cells.pop()
                    if row_cells:
                        if len(rows) >= CSV_PREVIEW_MAX_ROWS:
                            rows_truncated = True
                            elem.clear()
                            break
                        rows.append(row_cells)
                    elem.clear()
    except Exception:
        pass

    if not rows:
        return ("", False)

    table, trunc = _format_table_rows(rows, rows_truncated=rows_truncated)
    if sheet_names:
        hdr = f"[{sheet_names[0]}]" if len(sheet_names) == 1 else f"[{sheet_names[0]} (1/{len(sheet_names)})]"
        return (f"{hdr}\n{table}", trunc)
    return (table, trunc)


def _extract_pptx_text(zf, info, max_chars=TEXT_PREVIEW_MAX_BYTES, max_lines=TEXT_PREVIEW_MAX_LINES):
    slide_re = re.compile(r"^ppt/slides/slide(\d+)\.xml$")
    slides = []
    for name in zf.namelist():
        m = slide_re.match(name)
        if m:
            slides.append((int(m.group(1)), name))
    slides.sort(key=lambda item: item[0])
    if slides:
        info["slides"] = len(slides)

    lines = []
    total_chars = 0
    truncated = False
    for idx, (_num, sname) in enumerate(slides, start=1):
        slide_lines = []
        sdata = _read_zip_member_capped(zf, sname, max_bytes=1024 * 1024)
        if sdata:
            try:
                root = ET.fromstring(sdata)
                for p in root.iter():
                    if _xml_local_name(p.tag) == "p":
                        txt = "".join(
                            node.text for node in p.iter()
                            if _xml_local_name(node.tag) == "t" and node.text
                        ).strip()
                        if txt:
                            slide_lines.append(txt)
            except ET.ParseError:
                pass

        if lines:
            lines.append("")
            total_chars += 1
        heading = f"── {_('office_slide_heading', n=idx)} ──"
        lines.append(heading)
        total_chars += len(heading) + 1
        for sl in slide_lines:
            lines.append(sl)
            total_chars += len(sl) + 1
            if len(lines) >= max_lines or total_chars >= max_chars:
                truncated = True
                break
        if truncated:
            if idx < len(slides):
                truncated = True
            break
    text = "\n".join(lines)
    if len(text) > max_chars:
        text = text[:max_chars]
        truncated = True
    return (text, truncated)


def _parse_odf_metadata(zf, info):
    meta_xml = _read_zip_member_capped(zf, "meta.xml", max_bytes=512 * 1024)
    if meta_xml:
        try:
            root = ET.fromstring(meta_xml)
            for el in root.iter():
                lname = _xml_local_name(el.tag)
                txt = (el.text or "").strip()
                if lname == "title" and txt and not info.get("title"):
                    info["title"] = txt
                elif lname in ("creator", "initial-creator") and txt and not info.get("author"):
                    info["author"] = txt
                elif lname == "document-statistic":
                    for ak, av in el.attrib.items():
                        al = _xml_local_name(ak)
                        val = _parse_positive_int(av)
                        if val is None:
                            continue
                        if al == "page-count" and not info.get("pages"):
                            info["pages"] = val
                        elif al == "word-count" and not info.get("words"):
                            info["words"] = val
                        elif al == "table-count" and not info.get("sheets"):
                            info["sheets"] = val
        except ET.ParseError:
            pass

    if "Thumbnails/thumbnail.png" in zf.namelist():
        data = _read_zip_member_capped(zf, "Thumbnails/thumbnail.png", max_bytes=2 * 1024 * 1024)
        if data:
            info["thumbnail_bytes"] = data


def _odf_element_text(elem):
    parts = []

    def _walk(node):
        ln = _xml_local_name(node.tag)
        if ln == "s":
            cnt = 1
            for ak, av in node.attrib.items():
                if _xml_local_name(ak) == "c":
                    cnt = max(1, min(16, _parse_positive_int(av) or 1))
                    break
            parts.append(" " * cnt)
        elif ln == "tab":
            parts.append("\t")
        elif ln == "line-break":
            parts.append("\n")
        if node.text:
            parts.append(node.text)
        for ch in node:
            _walk(ch)
            if ch.tail:
                parts.append(ch.tail)

    _walk(elem)
    return "".join(parts)


def _extract_odt_text(zf, max_chars=TEXT_PREVIEW_MAX_BYTES, max_lines=TEXT_PREVIEW_MAX_LINES):
    lines = []
    total_chars = 0
    truncated = False
    try:
        with zf.open("content.xml", "r") as stream:
            for _ev, elem in ET.iterparse(stream, events=("end",)):
                if _xml_local_name(elem.tag) in ("p", "h"):
                    para = _odf_element_text(elem).rstrip()
                    if para:
                        for subline in para.splitlines():
                            lines.append(subline)
                            total_chars += len(subline) + 1
                            if len(lines) >= max_lines or total_chars >= max_chars:
                                truncated = True
                                break
                    elem.clear()
                    if truncated:
                        break
    except Exception:
        pass
    text = "\n".join(lines)
    if len(text) > max_chars:
        text = text[:max_chars]
        truncated = True
    return (text, truncated)


def _extract_ods_preview(zf, info):
    sheet_names = []
    rows = []
    rows_truncated = False
    table_count = 0
    first_table_done = False

    try:
        with zf.open("content.xml", "r") as stream:
            for ev, elem in ET.iterparse(stream, events=("start", "end")):
                ln = _xml_local_name(elem.tag)
                if ev == "start" and ln == "table":
                    table_count += 1
                    tname = ""
                    for ak, av in elem.attrib.items():
                        if _xml_local_name(ak) == "name" and av:
                            tname = av.strip()
                            break
                    sheet_names.append(tname or f"Sheet {table_count}")
                elif ev == "end" and ln == "table":
                    if table_count == 1:
                        first_table_done = True
                    elem.clear()
                elif ev == "end" and ln == "table-row" and table_count == 1 and not first_table_done:
                    if not rows_truncated:
                        row_repeat = 1
                        for ak, av in elem.attrib.items():
                            if _xml_local_name(ak) == "number-rows-repeated":
                                row_repeat = _parse_positive_int(av) or 1
                                break
                        row_cells = []
                        for cell in elem:
                            cln = _xml_local_name(cell.tag)
                            if cln not in ("table-cell", "covered-table-cell"):
                                continue
                            col_repeat = 1
                            val_attr = ""
                            for ak, av in cell.attrib.items():
                                akl = _xml_local_name(ak)
                                if akl == "number-columns-repeated":
                                    col_repeat = _parse_positive_int(av) or 1
                                elif akl == "value" and not val_attr:
                                    val_attr = av
                            p_texts = [
                                _odf_element_text(ch).strip()
                                for ch in cell
                                if _xml_local_name(ch.tag) == "p"
                            ]
                            cell_val = " ".join(t for t in p_texts if t) or val_attr
                            cap_repeat = min(col_repeat, max(0, CSV_PREVIEW_MAX_COLS + 2 - len(row_cells)))
                            if cap_repeat > 0:
                                row_cells.extend([cell_val] * cap_repeat)
                            if len(row_cells) >= CSV_PREVIEW_MAX_COLS + 2:
                                break
                        while row_cells and not row_cells[-1]:
                            row_cells.pop()
                        if row_cells:
                            reps = min(row_repeat, max(1, CSV_PREVIEW_MAX_ROWS - len(rows) + 1))
                            for _ in range(reps):
                                if len(rows) >= CSV_PREVIEW_MAX_ROWS:
                                    rows_truncated = True
                                    break
                                rows.append(list(row_cells))
                    elem.clear()
    except Exception:
        pass

    if table_count > 0:
        info["sheets"] = table_count
    if not rows:
        return ("", False)

    table, trunc = _format_table_rows(rows, rows_truncated=rows_truncated)
    if sheet_names:
        hdr = f"[{sheet_names[0]}]" if len(sheet_names) == 1 else f"[{sheet_names[0]} (1/{len(sheet_names)})]"
        return (f"{hdr}\n{table}", trunc)
    return (table, trunc)


def _extract_odp_text(zf, info, max_chars=TEXT_PREVIEW_MAX_BYTES, max_lines=TEXT_PREVIEW_MAX_LINES):
    lines = []
    total_chars = 0
    truncated = False
    slide_count = 0
    try:
        with zf.open("content.xml", "r") as stream:
            for _ev, elem in ET.iterparse(stream, events=("end",)):
                if _xml_local_name(elem.tag) == "page":
                    slide_count += 1
                    if not truncated:
                        slide_lines = []
                        for node in elem.iter():
                            if _xml_local_name(node.tag) in ("p", "h"):
                                txt = _odf_element_text(node).strip()
                                if txt:
                                    slide_lines.append(txt)
                        if lines:
                            lines.append("")
                            total_chars += 1
                        heading = f"── {_('office_slide_heading', n=slide_count)} ──"
                        lines.append(heading)
                        total_chars += len(heading) + 1
                        for sl in slide_lines:
                            lines.append(sl)
                            total_chars += len(sl) + 1
                            if len(lines) >= max_lines or total_chars >= max_chars:
                                truncated = True
                                break
                    elem.clear()
    except Exception:
        pass
    if slide_count > 0:
        info["slides"] = slide_count
    text = "\n".join(lines)
    if len(text) > max_chars:
        text = text[:max_chars]
        truncated = True
    return (text, truncated)


def inspect_office_bytes(
    raw_bytes,
    filename="",
    max_chars=TEXT_PREVIEW_MAX_BYTES,
    max_lines=TEXT_PREVIEW_MAX_LINES,
):
    """Ispeziona in pure Python un file Office moderno (OOXML/ODF) già in memoria:
    estrae metadati, thumbnail incorporata e testo/tabella di fallback."""
    if not raw_bytes:
        return None
    bio = io.BytesIO(raw_bytes)
    if not zipfile.is_zipfile(bio):
        return None
    bio.seek(0)
    try:
        with zipfile.ZipFile(bio, "r") as zf:
            return _inspect_office_zipfile(zf, filename=filename, max_chars=max_chars, max_lines=max_lines)
    except Exception as e:
        log("inspect_office_bytes errore per", filename, repr(e))
        return None


def inspect_office_file(
    path,
    max_chars=TEXT_PREVIEW_MAX_BYTES,
    max_lines=TEXT_PREVIEW_MAX_LINES,
):
    """Ispeziona in pure Python un file Office locale (OOXML/ODF) senza sottoprocessi."""
    if not path or not os.path.isfile(path):
        return None
    try:
        if not zipfile.is_zipfile(path):
            return None
        with zipfile.ZipFile(path, "r") as zf:
            return _inspect_office_zipfile(zf, filename=path, max_chars=max_chars, max_lines=max_lines)
    except Exception as e:
        log("inspect_office_file errore per", path, repr(e))
        return None


def _inspect_office_zipfile(zf, filename="", max_chars=TEXT_PREVIEW_MAX_BYTES, max_lines=TEXT_PREVIEW_MAX_LINES):
    names = set(zf.namelist())
    ext = os.path.splitext(os.path.basename(filename or "").lower())[1]
    info = {
        "kind": "office",
        "title": "",
        "author": "",
        "pages": None,
        "slides": None,
        "sheets": None,
        "words": None,
        "text": "",
        "truncated": False,
        "is_table": False,
        "thumbnail_bytes": None,
    }

    # OOXML (.docx, .xlsx, .pptx)
    if "word/document.xml" in names:
        info["kind"] = "document"
        _parse_ooxml_metadata(zf, info)
        info["text"], info["truncated"] = _extract_docx_text(zf, max_chars=max_chars, max_lines=max_lines)
        return info

    if "xl/workbook.xml" in names or any(n.startswith("xl/worksheets/") for n in names):
        info["kind"] = "spreadsheet"
        info["is_table"] = True
        _parse_ooxml_metadata(zf, info)
        info["text"], info["truncated"] = _extract_xlsx_preview(zf, info)
        return info

    if "ppt/presentation.xml" in names or any(n.startswith("ppt/slides/slide") for n in names):
        info["kind"] = "presentation"
        _parse_ooxml_metadata(zf, info)
        info["text"], info["truncated"] = _extract_pptx_text(zf, info, max_chars=max_chars, max_lines=max_lines)
        return info

    # OpenDocument (.odt, .ods, .odp, .odg)
    odf_mime = ""
    if "mimetype" in names:
        mdata = _read_zip_member_capped(zf, "mimetype", max_bytes=256)
        if mdata:
            odf_mime = mdata.decode("ascii", errors="ignore").strip().lower()

    if odf_mime.startswith("application/vnd.oasis.opendocument.") or (
        "content.xml" in names and ext in (".odt", ".ott", ".ods", ".ots", ".odp", ".otp", ".odg", ".otg")
    ):
        _parse_odf_metadata(zf, info)
        if "spreadsheet" in odf_mime or ext in (".ods", ".ots"):
            info["kind"] = "spreadsheet"
            info["is_table"] = True
            if "content.xml" in names:
                info["text"], info["truncated"] = _extract_ods_preview(zf, info)
        elif "presentation" in odf_mime or ext in (".odp", ".otp"):
            info["kind"] = "presentation"
            if "content.xml" in names:
                info["text"], info["truncated"] = _extract_odp_text(zf, info, max_chars=max_chars, max_lines=max_lines)
        elif "graphics" in odf_mime or ext in (".odg", ".otg"):
            info["kind"] = "drawing"
        else:
            info["kind"] = "document"
            if "content.xml" in names:
                info["text"], info["truncated"] = _extract_odt_text(zf, max_chars=max_chars, max_lines=max_lines)
        return info

    return None


def quick_dir_summary(path, max_entries=DIR_SCAN_MAX_ENTRIES, max_seconds=DIR_SCAN_MAX_SECONDS, cancel_event=None):
    """Riepilogo rapido di una cartella: dimensione, conteggi e primi 8 elementi."""
    start = time.monotonic()
    sample = []
    try:
        top_entries = sorted(os.scandir(path), key=lambda e: (not e.is_dir(follow_symlinks=False), e.name.lower()))
        for e in top_entries[:8]:
            sample.append((e.name, e.is_dir(follow_symlinks=False)))
        immediate_count = len(top_entries)
    except OSError:
        return {"bytes": 0, "files": 0, "dirs": 0, "immediate": 0, "sample": [], "truncated": False}

    try:
        root_dev = os.lstat(path).st_dev
    except OSError:
        root_dev = None

    total_bytes = 0
    files = 0
    dirs = 0
    seen = 0
    truncated = False
    stack = [path]
    while stack:
        if cancel_event is not None and cancel_event.is_set():
            return None
        if (time.monotonic() - start) >= max_seconds:
            truncated = True
            break
        cur = stack.pop()
        try:
            it = os.scandir(cur)
        except OSError:
            continue
        with it:
            for e in it:
                seen += 1
                if seen > max_entries:
                    truncated = True
                    break
                if (seen & 255) == 0:
                    if cancel_event is not None and cancel_event.is_set():
                        return None
                    if (time.monotonic() - start) >= max_seconds:
                        truncated = True
                        break
                try:
                    st = e.stat(follow_symlinks=False)
                except OSError:
                    continue
                if e.is_dir(follow_symlinks=False):
                    if root_dev is not None and st.st_dev != root_dev:
                        continue
                    dirs += 1
                    stack.append(e.path)
                else:
                    files += 1
                    total_bytes += st.st_size
            if truncated:
                break

    return {
        "bytes": total_bytes,
        "files": files,
        "dirs": dirs,
        "immediate": immediate_count,
        "sample": sample,
        "truncated": truncated,
    }


def clamp_panel_width(desired, total_width):
    if total_width <= 0:
        return max(MIN_PANEL_WIDTH, min(MAX_PANEL_WIDTH, int(desired)))
    max_w = max(MIN_PANEL_WIDTH, min(MAX_PANEL_WIDTH, total_width - MIN_FILES_WIDTH))
    return max(MIN_PANEL_WIDTH, min(int(desired), max_w))


def norm_folder(path):
    if not path:
        return None
    try:
        return os.path.realpath(path)
    except OSError:
        return os.path.normpath(path)


def match_auto_folder(path, auto_folders):
    """Restituisce il percorso più specifico in `auto_folders` che contiene `path`
    (incluso se coincide), oppure None."""
    target = norm_folder(path)
    if not target or not auto_folders:
        return None
    best = None
    for folder in auto_folders:
        nf = norm_folder(folder)
        if not nf:
            continue
        if target == nf or nf == os.sep or target.startswith(nf.rstrip(os.sep) + os.sep):
            if best is None or len(nf) > len(best):
                best = nf
    return best


def remote_max_bytes(cfg):
    """Restituisce il limite in byte per le anteprime su mount remoti/FUSE, oppure 0 se disabilitate."""
    if not isinstance(cfg, dict):
        return DEFAULT_REMOTE_MAX_MB * 1024 * 1024 if DEFAULT_REMOTE_PREVIEWS else 0
    if not cfg.get("remote_previews", DEFAULT_REMOTE_PREVIEWS):
        return 0
    mb = cfg.get("remote_preview_max_mb", DEFAULT_REMOTE_MAX_MB)
    if not isinstance(mb, (int, float)) or mb <= 0:
        return 0
    return int(mb * 1024 * 1024)


def load_config(path=CONFIG_PATH):
    cfg = {
        "width": DEFAULT_WIDTH,
        "visible": False,
        "auto_folders": [],
        "remote_previews": DEFAULT_REMOTE_PREVIEWS,
        "remote_preview_max_mb": DEFAULT_REMOTE_MAX_MB,
        "office_pdf_previews": DEFAULT_OFFICE_PDF_PREVIEWS,
    }
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            w = raw.get("width")
            if isinstance(w, (int, float)) and w >= MIN_PANEL_WIDTH:
                cfg["width"] = int(w)
            if isinstance(raw.get("visible"), bool):
                cfg["visible"] = raw["visible"]
            if isinstance(raw.get("remote_previews"), bool):
                cfg["remote_previews"] = raw["remote_previews"]
            rmb = raw.get("remote_preview_max_mb")
            if isinstance(rmb, (int, float)) and not isinstance(rmb, bool) and 1 <= rmb <= 500:
                cfg["remote_preview_max_mb"] = int(rmb)
            if isinstance(raw.get("office_pdf_previews"), bool):
                cfg["office_pdf_previews"] = raw["office_pdf_previews"]
            raw_folders = raw.get("auto_folders")
            if isinstance(raw_folders, list):
                seen = set()
                folders = []
                for item in raw_folders:
                    if isinstance(item, str) and item.strip():
                        nf = norm_folder(item.strip())
                        if nf and nf not in seen:
                            seen.add(nf)
                            folders.append(nf)
                cfg["auto_folders"] = folders
    except (OSError, ValueError):
        pass
    return cfg


def save_config(cfg, path=CONFIG_PATH):
    try:
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "width": int(cfg.get("width", DEFAULT_WIDTH)),
                    "visible": bool(cfg.get("visible", False)),
                    "auto_folders": list(cfg.get("auto_folders") or []),
                    "remote_previews": bool(cfg.get("remote_previews", DEFAULT_REMOTE_PREVIEWS)),
                    "remote_preview_max_mb": int(
                        cfg.get("remote_preview_max_mb", DEFAULT_REMOTE_MAX_MB)
                    ),
                    "office_pdf_previews": bool(
                        cfg.get("office_pdf_previews", DEFAULT_OFFICE_PDF_PREVIEWS)
                    ),
                },
                f,
                indent=2,
            )
            f.write("\n")
        os.replace(tmp, path)
    except OSError as e:
        log("impossibile salvare config:", repr(e))


# --- helpers rendering anteprime ------------------------------------------------------


def load_image_texture_from_bytes(gbytes):
    """Decodifica un `GLib.Bytes` immagine come (Gdk.Texture, width, height) usando Glycin o Gdk.Texture."""
    if gbytes is None:
        return (None, 0, 0)
    if Gly is not None and GlyGtk4 is not None and hasattr(Gly.Loader, "new_for_bytes"):
        try:
            loader = Gly.Loader.new_for_bytes(gbytes)
            img = loader.load()
            frame = img.next_frame()
            tex = GlyGtk4.frame_get_texture(frame)
            if tex is not None:
                return (tex, tex.get_width(), tex.get_height())
        except Exception as e:
            log("Gly bytes fallback:", repr(e))
    try:
        tex = Gdk.Texture.new_from_bytes(gbytes)
        return (tex, tex.get_width(), tex.get_height())
    except Exception as e:
        log("Gdk.Texture.new_from_bytes fallito:", repr(e))
        return (None, 0, 0)


def load_image_texture(path):
    """Carica un'immagine come (Gdk.Texture, width, height) usando Glycin o Gdk.Texture."""
    if Gly is not None and GlyGtk4 is not None:
        try:
            loader = Gly.Loader.new(Gio.File.new_for_path(path))
            img = loader.load()
            frame = img.next_frame()
            tex = GlyGtk4.frame_get_texture(frame)
            if tex is not None:
                return (tex, tex.get_width(), tex.get_height())
        except Exception as e:
            log("Gly fallback per", path, repr(e))
    try:
        tex = Gdk.Texture.new_from_filename(path)
        return (tex, tex.get_width(), tex.get_height())
    except Exception as e:
        log("Gdk.Texture fallito per", path, repr(e))
        return (None, 0, 0)


def extract_papers_info_field(info, field):
    """Estrae in sicurezza un campo testuale da `PapersDocument.DocumentInfo`.
    In Papers 4.0+ (GNOME 50–51) metodi come `info.author()` restituiscono una tupla
    `(has_value, str_or_none)`, mentre versioni precedenti o mock possono esporre una stringa."""
    if info is None:
        return ""
    val = getattr(info, field, None)
    if callable(val):
        try:
            res = val()
        except Exception:
            return ""
        if isinstance(res, tuple):
            ok = bool(res[0]) if len(res) >= 1 else False
            text = res[1] if len(res) >= 2 else ""
            return text.strip() if (ok and isinstance(text, str)) else ""
        return res.strip() if isinstance(res, str) else ""
    return val.strip() if isinstance(val, str) else ""


def discover_media_info(uri):
    """Estrae metadati audio/video (durata, risoluzione, codec) via GstPbutils."""
    if Gst is None or GstPbutils is None:
        return {}
    try:
        Gst.init(None)
        disc = GstPbutils.Discoverer.new(2 * Gst.SECOND)
        info = disc.discover_uri(uri)
        out = {}
        dur = info.get_duration()
        if dur and dur > 0:
            out["duration"] = dur / Gst.SECOND
        vstreams = info.get_video_streams()
        if vstreams:
            vs = vstreams[0]
            w, h = vs.get_width(), vs.get_height()
            if w > 0 and h > 0:
                out["resolution"] = f"{w} × {h} px"
            caps = vs.get_caps()
            if caps:
                out["video_codec"] = GstPbutils.pb_utils_get_codec_description(caps)
        astreams = info.get_audio_streams()
        if astreams:
            a = astreams[0]
            caps = a.get_caps()
            if caps:
                out["audio_codec"] = GstPbutils.pb_utils_get_codec_description(caps)
        return out
    except Exception as e:
        log("discover_media_info:", repr(e))
        return {}


# --- accesso ai widget interni di Nautilus --------------------------------------------


def _disable_menu_button_focus(menu_btn):
    """Impedisce a `Gtk.MenuButton` e al suo `Gtk.ToggleButton` interno di rubare il fuoco
    alla vista file di Nautilus quando viene cliccato."""
    menu_btn.set_focusable(False)
    menu_btn.set_focus_on_click(False)
    child = menu_btn.get_first_child()
    while child is not None:
        if isinstance(child, Gtk.Button):
            child.set_focusable(False)
            child.set_focus_on_click(False)
        child = child.get_next_sibling()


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


def find_preview_anchors(window):
    """Trova `Adw.TabView` in `NautilusWindow` senza scendere dentro le viste file.
    Montare il pannello anteprima accanto a `tab_view` lo mantiene dentro l'area file
    (sotto la barra superiore di Nautilus, così i pulsanti finestra e il drag restano
    a tutta larghezza in cima)."""
    stack = [window]
    while stack:
        w = stack.pop()
        if isinstance(w, Adw.TabView):
            return w if w.get_parent() is not None else None
        child = w.get_first_child()
        while child is not None:
            stack.append(child)
            child = child.get_next_sibling()
    return None


def wrap_widget_in_paned(target, paned):
    """Inserisce `paned` al posto di `target` nel suo genitore diretto (supporta
    `Adw.ToolbarView`, `Adw.TabOverview` e un altro `Gtk.Paned`), mettendo `target`
    come `start_child`."""
    parent = target.get_parent()
    if isinstance(parent, Adw.ToolbarView) and parent.get_content() is target:
        parent.set_content(None)
        paned.set_start_child(target)
        parent.set_content(paned)
        return True
    if isinstance(parent, Adw.TabOverview) and parent.get_child() is target:
        parent.set_child(None)
        paned.set_start_child(target)
        parent.set_child(paned)
        return True
    if isinstance(parent, Gtk.Paned):
        if parent.get_start_child() is target:
            parent.set_start_child(None)
            paned.set_start_child(target)
            parent.set_start_child(paned)
            return True
        if parent.get_end_child() is target:
            parent.set_end_child(None)
            paned.set_start_child(target)
            parent.set_end_child(paned)
            return True
    return False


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


def active_slot_of(win):
    try:
        return win.get_property("active-slot")
    except TypeError:
        return None


def slot_location(slot):
    if slot is None:
        return None
    try:
        return slot.get_property("location")
    except TypeError:
        return None


def find_selection_model(slot):
    if slot is None:
        return None
    fv = find_by_type(slot, "NautilusFilesView")
    if fv is None:
        return None
    for w in walk(fv):
        if isinstance(w, (Gtk.GridView, Gtk.ListView)):
            m = w.get_model()
            if m is not None:
                return m
    return None


def get_selected_gfiles(model, limit=100):
    """Restituisce lista di `Gio.File` selezionati (fino a `limit`) e conteggio totale."""
    if model is None:
        return ([], 0)
    bitset = model.get_selection()
    if bitset is None:
        return ([], 0)
    n_sel = bitset.get_size()
    if n_sel == 0:
        return ([], 0)

    out = []
    ok, it, pos = Gtk.BitsetIter.init_first(bitset)
    while ok and len(out) < limit:
        raw = model.get_item(pos)
        if isinstance(raw, Gtk.TreeListRow):
            raw = raw.get_item()
        nfile = None
        if raw is not None:
            try:
                nfile = raw.get_property("file")
            except TypeError:
                nfile = raw if isinstance(raw, Nautilus.FileInfo) else None
        if nfile is not None:
            try:
                gf = nfile.get_location()
                if gf is not None:
                    out.append(gf)
            except Exception:
                pass
        ok, pos = it.next()
    return (out, n_sel)


# --- pannello anteprima per singola finestra ------------------------------------------


class WindowPreviewPanel:
    def __init__(self, manager, win, tab_view):
        self.manager = manager
        self.win = win
        self.tab_view = tab_view
        self.destroyed = False

        self.paned = None
        self.paned_pos_handler = 0
        self.applying_position = False

        self.attached_slots = set()
        self.bound_model = None
        self.model_handlers = []
        self.debounce_source = 0

        self.req_id = 0
        self.work_idle_source = 0
        self.remote_cancellable = None
        self.current_gfile = None
        self.current_is_remote = False
        self.current_is_office = False
        self.current_md_path = None
        self.md_links = []
        self.md_tags = {}
        self.md_mode = "rendered"
        self.current_dir_path = None
        self.current_dir_base_rows = None
        self.office_delay_source = 0
        self.office_timeout_source = 0
        self.office_proc = None
        self.office_cancellable = None
        self.office_work_dir = None
        self.current_pdf_doc = None
        self.current_pdf_page = 0
        self.current_pdf_page_count = 0
        self.current_papers_job = None
        self.current_papers_model = None
        self.current_papers_model_handlers = []
        self.current_papers_view = None
        self.current_papers_undo_context = None
        self.current_papers_annotations_context = None
        self.current_papers_search_context = None
        self.current_papers_annotation_model = None
        self.pdf_zoom = 1.0
        self.pdf_fit_width = True
        self.pdf_resize_source = 0
        self.live_size_label = None
        self.live_contents_label = None
        self.exact_scanning = False
        self.auto_opened = False
        self.last_location_path = None
        self.updating_pin_btn = False
        self.updating_options_ui = False
        self._remote_mounts = []
        self._mounts_checked = 0.0

        self.build_panel()
        self.mount()
        self.setup_shortcuts()
        self.setup_view_menu()
        self.apply_theme()
        self.connect_signals()
        GLib.idle_add(self._restore_visible)
        log("pannello anteprima pronto sulla finestra", id(win))

    def _active_local_dir(self):
        gfile = slot_location(active_slot_of(self.win))
        if gfile is None:
            return None
        try:
            p = gfile.get_path()
        except Exception:
            return None
        return p if (p and os.path.isdir(p)) else None

    def _restore_visible(self):
        if self.destroyed:
            return False
        cur_dir = self._active_local_dir()
        if self.manager.config.get("visible"):
            self.last_location_path = norm_folder(cur_dir) if cur_dir else None
            if not self.is_visible():
                self.show(persist=False)
                GLib.timeout_add(120, self._reapply_width_once)
        else:
            self.apply_folder_visibility(cur_dir)
            if self.is_visible():
                GLib.timeout_add(120, self._reapply_width_once)
        self.update_pin_ui()
        return False

    def _reapply_width_once(self):
        if not self.destroyed and self.is_visible():
            self.apply_saved_width()
        return False

    def build_panel(self):
        self.panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.panel.add_css_class("npp-panel")
        self.panel.set_visible(False)  # sempre chiuso all'apertura

        # Header compatto dentro l'area file (non si confonde con la barra finestra in alto)
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        header.add_css_class("npp-header")

        title = Gtk.Label(label=_("preview_title"))
        title.set_xalign(0.0)
        title.set_hexpand(True)
        title.add_css_class("heading")
        header.append(title)

        self.options_btn = self._build_options_menu_button()
        header.append(self.options_btn)

        self.pin_btn = Gtk.ToggleButton()
        self.pin_btn.set_icon_name("view-pin-symbolic")
        self.pin_btn.add_css_class("flat")
        self.pin_btn.set_focusable(False)
        self.pin_btn.set_tooltip_text(_("pin_folder_tip"))
        self.pin_btn.connect("toggled", self.on_pin_toggled)
        header.append(self.pin_btn)

        close_btn = Gtk.Button.new_from_icon_name("window-close-symbolic")
        close_btn.add_css_class("flat")
        close_btn.set_focusable(False)
        close_btn.set_tooltip_text(_("close_tooltip"))
        close_btn.connect("clicked", lambda *_: self.hide())
        header.append(close_btn)
        self.panel.append(header)

        # Corpo scrollabile
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_vexpand(True)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        body.set_margin_top(12)
        body.set_margin_bottom(14)
        body.set_margin_start(12)
        body.set_margin_end(12)

        # Area anteprima (Stack con vista immagine, testo/codice, icona/cartella)
        self.preview_frame = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.preview_frame.add_css_class("npp-preview-frame")
        self.preview_frame.set_halign(Gtk.Align.FILL)

        self.preview_stack = Gtk.Stack()
        self.preview_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.preview_stack.set_transition_duration(120)

        # Pagina 1: immagine / thumbnail
        img_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.picture = Gtk.Picture()
        self.picture.set_can_shrink(True)
        self.picture.set_content_fit(Gtk.ContentFit.CONTAIN)
        self.picture.set_size_request(-1, 210)
        self.picture.set_vexpand(True)
        img_box.append(self.picture)
        self.preview_stack.add_named(img_box, "image")

        # Pagina PDF (PapersView con fallback vettoriale Poppler/Cairo)
        pdf_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        pdf_toolbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        pdf_toolbar.set_halign(Gtk.Align.CENTER)
        pdf_toolbar.add_css_class("npp-pdf-toolbar")

        zoom_out_btn = Gtk.Button.new_from_icon_name("list-remove-symbolic")
        zoom_out_btn.add_css_class("flat")
        zoom_out_btn.set_focusable(False)
        zoom_out_btn.set_tooltip_text(_("pdf_zoom_out"))
        zoom_out_btn.connect("clicked", lambda *_: self.set_pdf_zoom(factor=1 / 1.25))
        pdf_toolbar.append(zoom_out_btn)

        self.pdf_zoom_popover = Gtk.Popover()
        self.pdf_zoom_popover.set_has_arrow(True)
        zoom_menu_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        zoom_menu_box.add_css_class("npp-pdf-zoom-menu")

        def _make_zoom_item(text, on_click, tooltip=None):
            item_btn = Gtk.Button()
            item_btn.add_css_class("flat")
            item_btn.set_focusable(False)
            lbl = Gtk.Label(label=text)
            lbl.set_xalign(0.0)
            item_btn.set_child(lbl)
            if tooltip:
                item_btn.set_tooltip_text(tooltip)
            item_btn.connect("clicked", lambda *_: (self.pdf_zoom_popover.popdown(), on_click()))
            return item_btn

        self.pdf_fit_btn = _make_zoom_item(
            _("pdf_fit_width"), lambda: self.set_pdf_zoom(fit=True)
        )
        zoom_menu_box.append(self.pdf_fit_btn)

        zoom_sep = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
        zoom_sep.set_margin_top(2)
        zoom_sep.set_margin_bottom(2)
        zoom_menu_box.append(zoom_sep)

        for pct in PDF_ZOOM_PRESETS:
            tip = _("pdf_zoom_actual") if pct == 100 else None
            zoom_menu_box.append(
                _make_zoom_item(
                    f"{pct}%",
                    lambda p=pct: self.set_pdf_zoom(scale=p / 100.0),
                    tooltip=tip,
                )
            )
        self.pdf_zoom_popover.set_child(zoom_menu_box)

        zoom_btn_content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.pdf_zoom_label = Gtk.Label(label="100%")
        self.pdf_zoom_label.set_width_chars(5)
        self.pdf_zoom_label.set_xalign(0.5)
        self.pdf_zoom_label.add_css_class("npp-pdf-zoom")
        zoom_btn_content.append(self.pdf_zoom_label)
        zoom_arrow = Gtk.Image.new_from_icon_name("pan-down-symbolic")
        zoom_arrow.set_pixel_size(12)
        zoom_btn_content.append(zoom_arrow)

        self.pdf_zoom_menu_btn = Gtk.MenuButton()
        self.pdf_zoom_menu_btn.add_css_class("flat")
        self.pdf_zoom_menu_btn.set_child(zoom_btn_content)
        self.pdf_zoom_menu_btn.set_popover(self.pdf_zoom_popover)
        self.pdf_zoom_menu_btn.set_tooltip_text(_("pdf_fit_width"))
        _disable_menu_button_focus(self.pdf_zoom_menu_btn)
        pdf_toolbar.append(self.pdf_zoom_menu_btn)

        zoom_in_btn = Gtk.Button.new_from_icon_name("list-add-symbolic")
        zoom_in_btn.add_css_class("flat")
        zoom_in_btn.set_focusable(False)
        zoom_in_btn.set_tooltip_text(_("pdf_zoom_in"))
        zoom_in_btn.connect("clicked", lambda *_: self.set_pdf_zoom(factor=1.25))
        pdf_toolbar.append(zoom_in_btn)

        pdf_box.append(pdf_toolbar)

        self.pdf_scroll = Gtk.ScrolledWindow()
        self.pdf_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        self.pdf_scroll.set_size_request(-1, 340)
        self.pdf_scroll.set_vexpand(True)
        self.pdf_canvas = Gtk.DrawingArea()
        self.pdf_canvas.set_draw_func(self._draw_pdf)
        self.pdf_scroll.set_child(self.pdf_canvas)
        self.pdf_scroll.connect("notify::width", self._on_pdf_width_changed)
        pdf_box.append(self.pdf_scroll)

        self.pdf_page_controls = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.pdf_page_controls.set_halign(Gtk.Align.CENTER)
        self.pdf_page_controls.add_css_class("npp-pdf-nav")
        prev = Gtk.Button.new_from_icon_name("go-previous-symbolic")
        prev.add_css_class("flat")
        prev.set_focusable(False)
        prev.connect("clicked", lambda *_: self.step_pdf_page(-1))
        self.pdf_view_prev = prev
        self.pdf_page_controls.append(prev)
        self.pdf_view_page_label = Gtk.Label(label="")
        self.pdf_view_page_label.add_css_class("dim-label")
        self.pdf_page_controls.append(self.pdf_view_page_label)
        nxt = Gtk.Button.new_from_icon_name("go-next-symbolic")
        nxt.add_css_class("flat")
        nxt.set_focusable(False)
        nxt.connect("clicked", lambda *_: self.step_pdf_page(1))
        self.pdf_view_next = nxt
        self.pdf_page_controls.append(nxt)
        pdf_box.append(self.pdf_page_controls)
        self.preview_stack.add_named(pdf_box, "pdf")

        # Pagina 2: codice / testo
        text_scroll = Gtk.ScrolledWindow()
        text_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        text_scroll.set_min_content_height(240)
        text_scroll.set_vexpand(True)
        if GtkSource is not None:
            GtkSource.init()
            self.source_buffer = GtkSource.Buffer()
            self.source_view = GtkSource.View.new_with_buffer(self.source_buffer)
            self.source_view.set_show_line_numbers(True)
            self.source_view.set_highlight_current_line(False)
        else:
            self.source_buffer = Gtk.TextBuffer()
            self.source_view = Gtk.TextView.new_with_buffer(self.source_buffer)
        self.source_view.set_editable(False)
        self.source_view.set_cursor_visible(False)
        self.source_view.set_monospace(True)
        self.source_view.set_wrap_mode(Gtk.WrapMode.NONE)
        self.source_view.add_css_class("npp-source-view")
        text_scroll.set_child(self.source_view)
        self.preview_stack.add_named(text_scroll, "text")

        # Pagina Markdown (renderer nativo GTK4 + toggle Anteprima / Sorgente)
        md_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        md_toolbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        md_toolbar.set_halign(Gtk.Align.CENTER)
        md_toolbar.add_css_class("linked")
        md_toolbar.add_css_class("npp-md-toolbar")

        self.md_rendered_btn = Gtk.ToggleButton(label=_("md_rendered"))
        self.md_rendered_btn.set_focusable(False)
        self.md_rendered_btn.set_active(True)
        self.md_rendered_btn.connect("toggled", self._on_md_mode_toggled, "rendered")
        md_toolbar.append(self.md_rendered_btn)

        self.md_source_btn = Gtk.ToggleButton(label=_("md_source"))
        self.md_source_btn.set_focusable(False)
        self.md_source_btn.set_group(self.md_rendered_btn)
        self.md_source_btn.connect("toggled", self._on_md_mode_toggled, "source")
        md_toolbar.append(self.md_source_btn)
        md_box.append(md_toolbar)

        self.md_view_stack = Gtk.Stack()
        self.md_view_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.md_view_stack.set_transition_duration(80)
        self.md_view_stack.set_vexpand(True)

        md_scroll = Gtk.ScrolledWindow()
        md_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        md_scroll.set_min_content_height(260)
        md_scroll.set_vexpand(True)
        self.md_buffer = Gtk.TextBuffer()
        self._init_md_tags()
        self.md_view = Gtk.TextView.new_with_buffer(self.md_buffer)
        self.md_view.set_editable(False)
        self.md_view.set_cursor_visible(False)
        self.md_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.md_view.set_left_margin(6)
        self.md_view.set_right_margin(6)
        self.md_view.set_top_margin(4)
        self.md_view.set_bottom_margin(6)
        self.md_view.add_css_class("npp-md-view")

        md_motion = Gtk.EventControllerMotion.new()
        md_motion.connect("motion", self._on_md_motion)
        self.md_view.add_controller(md_motion)
        md_click = Gtk.GestureClick.new()
        md_click.set_button(1)
        md_click.connect("released", self._on_md_click)
        self.md_view.add_controller(md_click)

        md_scroll.set_child(self.md_view)
        self.md_view_stack.add_named(md_scroll, "rendered")

        md_src_scroll = Gtk.ScrolledWindow()
        md_src_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        md_src_scroll.set_min_content_height(260)
        md_src_scroll.set_vexpand(True)
        if GtkSource is not None:
            self.md_source_buffer = GtkSource.Buffer()
            self.md_source_view = GtkSource.View.new_with_buffer(self.md_source_buffer)
            self.md_source_view.set_show_line_numbers(True)
            self.md_source_view.set_highlight_current_line(False)
        else:
            self.md_source_buffer = Gtk.TextBuffer()
            self.md_source_view = Gtk.TextView.new_with_buffer(self.md_source_buffer)
        self.md_source_view.set_editable(False)
        self.md_source_view.set_cursor_visible(False)
        self.md_source_view.set_monospace(True)
        self.md_source_view.set_wrap_mode(Gtk.WrapMode.NONE)
        self.md_source_view.add_css_class("npp-source-view")
        md_src_scroll.set_child(self.md_source_view)
        self.md_view_stack.add_named(md_src_scroll, "source")

        md_box.append(self.md_view_stack)
        self.preview_stack.add_named(md_box, "markdown")

        # Pagina 3: icona / cartella / selezione multipla
        icon_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        icon_box.set_valign(Gtk.Align.CENTER)
        icon_box.set_halign(Gtk.Align.CENTER)
        icon_box.set_margin_top(16)
        icon_box.set_margin_bottom(16)
        self.fallback_icon = Gtk.Image()
        self.fallback_icon.set_pixel_size(72)
        icon_box.append(self.fallback_icon)
        self.dir_sample_label = Gtk.Label(label="")
        self.dir_sample_label.set_xalign(0.0)
        self.dir_sample_label.set_wrap(True)
        self.dir_sample_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.dir_sample_label.set_lines(8)
        self.dir_sample_label.add_css_class("dim-label")
        self.dir_sample_label.add_css_class("npp-dir-list")
        self.dir_sample_label.set_visible(False)
        icon_box.append(self.dir_sample_label)
        self.preview_stack.add_named(icon_box, "icon")

        # Pagina 4: archivio (.zip, .tar.*)
        archive_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)

        archive_hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        archive_icon = Gtk.Image.new_from_icon_name("package-x-generic-symbolic")
        archive_icon.set_pixel_size(18)
        archive_hdr.append(archive_icon)

        self.archive_header_label = Gtk.Label(label="")
        self.archive_header_label.set_xalign(0.0)
        self.archive_header_label.set_hexpand(True)
        self.archive_header_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.archive_header_label.add_css_class("npp-archive-header")
        archive_hdr.append(self.archive_header_label)
        archive_box.append(archive_hdr)

        archive_scroll = Gtk.ScrolledWindow()
        archive_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        archive_scroll.set_min_content_height(180)
        archive_scroll.set_vexpand(True)
        self.archive_list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        archive_scroll.set_child(self.archive_list_box)
        archive_box.append(archive_scroll)

        self.preview_stack.add_named(archive_box, "archive")

        self.preview_frame.append(self.preview_stack)

        self.office_status_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.office_status_box.set_halign(Gtk.Align.CENTER)
        self.office_status_box.add_css_class("npp-office-status")
        self.office_status_box.set_visible(False)
        self.office_status_spinner = Gtk.Spinner()
        self.office_status_box.append(self.office_status_spinner)
        office_status_lbl = Gtk.Label(label=_("office_rendering"))
        office_status_lbl.add_css_class("dim-label")
        self.office_status_box.append(office_status_lbl)
        self.preview_frame.append(self.office_status_box)

        body.append(self.preview_frame)

        # Nome file e sottotitolo
        self.name_label = Gtk.Label(label="")
        self.name_label.set_xalign(0.0)
        self.name_label.set_wrap(True)
        self.name_label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self.name_label.set_selectable(True)
        self.name_label.add_css_class("npp-filename")
        body.append(self.name_label)

        self.sub_label = Gtk.Label(label="")
        self.sub_label.set_xalign(0.0)
        self.sub_label.set_wrap(True)
        self.sub_label.add_css_class("dim-label")
        body.append(self.sub_label)

        body.append(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))

        # Griglia metadati chiave/valore
        self.meta_grid = Gtk.Grid()
        self.meta_grid.set_column_spacing(10)
        self.meta_grid.set_row_spacing(6)
        body.append(self.meta_grid)

        # Pulsante opzionale per calcolo esatto sulle cartelle grandi (> ...)
        self.exact_size_btn = Gtk.Button(label=_("calc_exact"))
        self.exact_size_btn.set_focusable(False)
        self.exact_size_btn.set_visible(False)
        self.exact_size_btn.connect("clicked", self.on_exact_size_clicked)
        body.append(self.exact_size_btn)

        # Pulsanti rapidi
        self.actions_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.actions_box.set_margin_top(6)

        self.open_btn = Gtk.Button(label=_("open"))
        self.open_btn.set_hexpand(True)
        self.open_btn.set_focusable(False)
        self.open_btn.connect("clicked", self.on_open_clicked)
        self.actions_box.append(self.open_btn)

        self.copy_path_btn = Gtk.Button(label=_("copy_path"))
        self.copy_path_btn.set_hexpand(True)
        self.copy_path_btn.set_focusable(False)
        self.copy_path_btn.connect("clicked", self.on_copy_path_clicked)
        self.actions_box.append(self.copy_path_btn)

        body.append(self.actions_box)

        scrolled.set_child(body)
        self.panel.append(scrolled)
        self.update_options_ui()

    def _build_options_menu_button(self):
        popover = Gtk.Popover()
        popover.set_has_arrow(True)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.add_css_class("npp-options-box")

        row_remote = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        remote_lbl = Gtk.Label(label=_("remote_previews_label"))
        remote_lbl.set_xalign(0.0)
        remote_lbl.set_hexpand(True)
        row_remote.append(remote_lbl)

        self.remote_previews_switch = Gtk.Switch()
        self.remote_previews_switch.set_valign(Gtk.Align.CENTER)
        self.remote_previews_switch.set_focusable(False)
        self.remote_previews_switch.connect("notify::active", self.on_remote_previews_toggled)
        row_remote.append(self.remote_previews_switch)
        box.append(row_remote)

        self.remote_size_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        size_lbl = Gtk.Label(label=_("remote_max_size_label"))
        size_lbl.set_xalign(0.0)
        size_lbl.set_hexpand(True)
        size_lbl.add_css_class("dim-label")
        self.remote_size_row.append(size_lbl)

        presets_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        presets_box.add_css_class("linked")
        presets_box.add_css_class("npp-size-presets")
        self.remote_size_buttons = {}
        first_btn = None
        for mb in REMOTE_MAX_MB_OPTIONS:
            btn = Gtk.ToggleButton(label=str(mb))
            btn.set_focusable(False)
            if first_btn is None:
                first_btn = btn
            else:
                btn.set_group(first_btn)
            btn.connect("toggled", self.on_remote_max_mb_toggled, mb)
            presets_box.append(btn)
            self.remote_size_buttons[mb] = btn
        self.remote_size_row.append(presets_box)

        unit_lbl = Gtk.Label(label="MB")
        unit_lbl.add_css_class("dim-label")
        unit_lbl.add_css_class("npp-pdf-zoom")
        self.remote_size_row.append(unit_lbl)
        box.append(self.remote_size_row)

        box.append(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))

        row_office = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        office_lbl = Gtk.Label(label=_("office_previews_label"))
        office_lbl.set_xalign(0.0)
        office_lbl.set_hexpand(True)
        row_office.append(office_lbl)

        self.office_previews_switch = Gtk.Switch()
        self.office_previews_switch.set_valign(Gtk.Align.CENTER)
        self.office_previews_switch.set_focusable(False)
        self.office_previews_switch.connect("notify::active", self.on_office_previews_toggled)
        row_office.append(self.office_previews_switch)
        box.append(row_office)

        popover.set_child(box)

        menu_btn = Gtk.MenuButton()
        menu_btn.set_icon_name("emblem-system-symbolic")
        menu_btn.add_css_class("flat")
        menu_btn.set_tooltip_text(_("options_tooltip"))
        menu_btn.set_popover(popover)
        _disable_menu_button_focus(menu_btn)
        return menu_btn

    def update_options_ui(self):
        if self.destroyed or not hasattr(self, "remote_previews_switch"):
            return
        enabled = bool(self.manager.config.get("remote_previews", DEFAULT_REMOTE_PREVIEWS))
        max_mb = int(self.manager.config.get("remote_preview_max_mb", DEFAULT_REMOTE_MAX_MB))
        office_enabled = bool(
            self.manager.config.get("office_pdf_previews", DEFAULT_OFFICE_PDF_PREVIEWS)
        )
        self.updating_options_ui = True
        try:
            if self.remote_previews_switch.get_active() != enabled:
                self.remote_previews_switch.set_active(enabled)
            self.remote_size_row.set_sensitive(enabled)
            for mb, btn in self.remote_size_buttons.items():
                want = mb == max_mb
                if btn.get_active() != want:
                    btn.set_active(want)
            if hasattr(self, "office_previews_switch"):
                if self.office_previews_switch.get_active() != office_enabled:
                    self.office_previews_switch.set_active(office_enabled)
        finally:
            self.updating_options_ui = False

    def on_remote_previews_toggled(self, switch, _pspec):
        if self.updating_options_ui or self.destroyed:
            return
        enabled = bool(switch.get_active())
        if hasattr(self.manager, "set_remote_previews_config"):
            self.manager.set_remote_previews_config(enabled=enabled)
        else:
            self.manager.config["remote_previews"] = enabled
            self.update_options_ui()
            self.refresh_if_remote()

    def on_remote_max_mb_toggled(self, btn, mb):
        if self.updating_options_ui or self.destroyed or not btn.get_active():
            return
        if hasattr(self.manager, "set_remote_previews_config"):
            self.manager.set_remote_previews_config(max_mb=mb)
        else:
            self.manager.config["remote_preview_max_mb"] = mb
            self.update_options_ui()
            self.refresh_if_remote()

    def on_office_previews_toggled(self, switch, _pspec):
        if self.updating_options_ui or self.destroyed:
            return
        enabled = bool(switch.get_active())
        if hasattr(self.manager, "set_office_pdf_previews_config"):
            self.manager.set_office_pdf_previews_config(enabled)
        else:
            self.manager.config["office_pdf_previews"] = enabled
            self.update_options_ui()
            self.refresh_if_office()

    def refresh_if_remote(self):
        if not self.destroyed and self.is_visible() and self.current_is_remote:
            self.current_gfile = None
            self.schedule_update(immediate=True)

    def refresh_if_office(self):
        if not self.destroyed and self.is_visible() and self.current_is_office:
            self.current_gfile = None
            self.schedule_update(immediate=True)

    def mount(self):
        paned = Gtk.Paned.new(Gtk.Orientation.HORIZONTAL)
        paned.set_resize_start_child(True)
        paned.set_shrink_start_child(False)
        paned.set_resize_end_child(False)
        paned.set_shrink_end_child(False)
        paned.set_wide_handle(False)

        if not wrap_widget_in_paned(self.tab_view, paned):
            log("impossibile montare pannello anteprima attorno a tab_view")
            return
        paned.set_end_child(self.panel)

        self.paned = paned
        self.paned_pos_handler = paned.connect("notify::position", self.on_paned_position)

    def setup_view_menu(self):
        self.toggle_action = Gio.SimpleAction.new_stateful(
            "npp-toggle", None, GLib.Variant("b", False)
        )
        self.toggle_action.connect("activate", lambda *_: self.toggle())
        if hasattr(self.win, "add_action"):
            self.win.add_action(self.toggle_action)
        inject_view_menu_toggle(self.win, "npp-toggle", _("menu_show"), accel="F11")

    def setup_shortcuts(self):
        ctrl = Gtk.ShortcutController()
        ctrl.set_scope(Gtk.ShortcutScope.MANAGED)
        ctrl.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        ctrl.add_shortcut(
            Gtk.Shortcut.new(
                Gtk.ShortcutTrigger.parse_string("F11"),
                Gtk.CallbackAction.new(self.on_f11_shortcut),
            )
        )
        self.win.add_controller(ctrl)

    def on_f11_shortcut(self, _widget, _args):
        try:
            self.toggle()
            return True
        except Exception as e:
            log("errore F11:", repr(e))
            return False

    def apply_theme(self):
        if self.destroyed:
            return
        dark = Adw.StyleManager.get_default().get_dark()
        if GtkSource is not None:
            sm = GtkSource.StyleSchemeManager.get_default()
            scheme = sm.get_scheme("Adwaita-dark" if dark else "Adwaita")
            if scheme is not None:
                self.source_buffer.set_style_scheme(scheme)
                if hasattr(self, "md_source_buffer"):
                    self.md_source_buffer.set_style_scheme(scheme)
        self._update_md_tag_colors(dark)

    def apply_saved_width(self):
        if self.paned is None or not self.panel.get_visible():
            return

        def _apply():
            if self.destroyed or self.paned is None or not self.panel.get_visible():
                return False
            total = self.paned.get_width()
            if total <= 0:
                return False
            desired = clamp_panel_width(self.manager.config["width"], total)
            self.applying_position = True
            try:
                self.paned.set_position(total - desired)
            finally:
                self.applying_position = False
            return False

        _apply()
        GLib.idle_add(_apply)

    def on_paned_position(self, paned, _pspec):
        if self.applying_position or not self.panel.get_visible():
            return
        total = paned.get_width()
        if total <= 0:
            return
        new_w = total - paned.get_position()
        if new_w < MIN_PANEL_WIDTH:
            return
        self.manager.schedule_width_save(new_w)

    # visibilità

    def is_visible(self):
        return self.panel.get_visible()

    def toggle(self):
        if self.is_visible():
            self.hide()
        else:
            self.show()

    def show(self, persist=True):
        if self.destroyed:
            return
        self.panel.set_visible(True)
        self.toggle_action.set_state(GLib.Variant("b", True))
        if persist:
            matched = match_auto_folder(
                self._active_local_dir(), self.manager.config.get("auto_folders", [])
            )
            if matched and not self.manager.config.get("visible"):
                self.auto_opened = True
            else:
                self.auto_opened = False
                if hasattr(self.manager, "set_visible_config"):
                    self.manager.set_visible_config(True)
        self.apply_saved_width()
        self.update_pin_ui()
        self.schedule_update(immediate=True)

    def _set_office_rendering(self, active):
        if not hasattr(self, "office_status_box"):
            return
        if active:
            self.office_status_spinner.start()
            self.office_status_box.set_visible(True)
        else:
            self.office_status_spinner.stop()
            self.office_status_box.set_visible(False)

    def _cancel_work(self):
        if self.work_idle_source:
            GLib.source_remove(self.work_idle_source)
            self.work_idle_source = 0
        if self.pdf_resize_source:
            GLib.source_remove(self.pdf_resize_source)
            self.pdf_resize_source = 0
        if self.office_delay_source:
            GLib.source_remove(self.office_delay_source)
            self.office_delay_source = 0
        if self.office_timeout_source:
            GLib.source_remove(self.office_timeout_source)
            self.office_timeout_source = 0
        office_cancellable = self.office_cancellable
        self.office_cancellable = None
        if office_cancellable is not None:
            try:
                office_cancellable.cancel()
            except Exception:
                pass
        office_proc = self.office_proc
        self.office_proc = None
        if office_proc is not None:
            try:
                office_proc.force_exit()
            except Exception:
                pass
        office_work_dir = self.office_work_dir
        self.office_work_dir = None
        if office_work_dir:
            shutil.rmtree(office_work_dir, ignore_errors=True)
        self._set_office_rendering(False)
        cancellable = self.remote_cancellable
        self.remote_cancellable = None
        if cancellable is not None:
            try:
                cancellable.cancel()
            except Exception:
                pass
        job = self.current_papers_job
        self.current_papers_job = None
        if job is not None:
            try:
                job.cancel()
            except Exception as e:
                log("Papers PDF job cancellation failed:", repr(e))
        self.exact_scanning = False
        self.live_size_label = None
        self.live_contents_label = None
        if hasattr(self, "exact_size_btn"):
            self.exact_size_btn.set_visible(False)

    def _clear_papers_view(self):
        if self.current_papers_model is not None:
            for hid in self.current_papers_model_handlers:
                try:
                    self.current_papers_model.disconnect(hid)
                except Exception:
                    pass
        self.current_papers_model_handlers = []
        if self.current_papers_view is not None:
            self.pdf_scroll.set_child(self.pdf_canvas)
        self.current_papers_view = None
        self.current_papers_model = None
        self.current_papers_undo_context = None
        self.current_papers_annotations_context = None
        self.current_papers_search_context = None
        self.current_papers_annotation_model = None

    def hide(self, persist=True):
        if self.destroyed:
            return
        self._cancel_work()
        self._clear_papers_view()
        self.current_gfile = None
        self.current_pdf_doc = None
        self.current_pdf_page_count = 0
        self.panel.set_visible(False)
        self.toggle_action.set_state(GLib.Variant("b", False))
        if persist:
            self.auto_opened = False
            if hasattr(self.manager, "set_visible_config"):
                self.manager.set_visible_config(False)

    def update_pin_ui(self):
        if self.destroyed or not hasattr(self, "pin_btn"):
            return
        cur_dir = self._active_local_dir()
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
        cur_dir = self._active_local_dir()
        if not cur_dir:
            self.update_pin_ui()
            return
        if btn.get_active():
            if hasattr(self.manager, "add_auto_folder"):
                self.manager.add_auto_folder(cur_dir)
            self.auto_opened = True
            self.last_location_path = norm_folder(cur_dir)
        else:
            matched = match_auto_folder(cur_dir, self.manager.config.get("auto_folders", []))
            if matched and hasattr(self.manager, "remove_auto_folder"):
                self.manager.remove_auto_folder(matched)
            self.auto_opened = False
        self.update_pin_ui()

    def apply_folder_visibility(self, cur_dir):
        if self.destroyed:
            return
        norm_cur = norm_folder(cur_dir) if cur_dir else None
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
                self.show(persist=False)
        elif self.auto_opened and self.is_visible():
            self.auto_opened = False
            self.hide(persist=False)

    # aggancio segnali Nautilus

    def connect_signals(self):
        self.win.connect("notify::active-slot", lambda *_: self.on_slot_switch())
        self.tab_view.connect(
            "page-attached",
            lambda _tv, page, _pos: self.attach_slot(page.get_child()),
        )
        for i in range(self.tab_view.get_n_pages()):
            self.attach_slot(self.tab_view.get_nth_page(i).get_child())

    def attach_slot(self, slot):
        if slot is None or type_name(slot) != "NautilusWindowSlot":
            return
        key = hash(slot)
        if key in self.attached_slots:
            return
        self.attached_slots.add(key)
        slot.connect("notify::location", lambda s, *_: self.on_slot_updated(s))
        slot.connect("notify::loading", lambda s, *_: self.on_slot_loading(s))
        slot.weak_ref(self._forget_slot, key)

    def _forget_slot(self, key):
        self.attached_slots.discard(key)

    def _needs_location_tracking(self):
        return (
            self.is_visible()
            or self.auto_opened
            or bool(self.manager.config.get("auto_folders"))
        )

    def on_slot_switch(self):
        slot = active_slot_of(self.win)
        if slot is not None:
            self.attach_slot(slot)
        if not self._needs_location_tracking():
            self.last_location_path = None
            return
        self.apply_folder_visibility(self._active_local_dir())
        self.schedule_update()

    def on_slot_updated(self, slot):
        if slot is active_slot_of(self.win):
            if not self._needs_location_tracking():
                self.last_location_path = None
                return
            self.apply_folder_visibility(self._active_local_dir())
            self.schedule_update()

    def on_slot_loading(self, slot):
        if slot is active_slot_of(self.win) and self.is_visible():
            self.schedule_update()

    def _unbind_model(self):
        if self.bound_model is not None:
            for hid in self.model_handlers:
                try:
                    self.bound_model.disconnect(hid)
                except Exception:
                    pass
            self.bound_model = None
            self.model_handlers = []

    def _bind_active_model(self):
        slot = active_slot_of(self.win)
        model = find_selection_model(slot)
        if model is not self.bound_model:
            self._unbind_model()
            if model is not None:
                self.bound_model = model
                self.model_handlers = [
                    model.connect("selection-changed", lambda *_: self.schedule_update()),
                    model.connect("items-changed", lambda *_: self.schedule_update()),
                ]
        return (slot, model)

    def schedule_update(self, immediate=False):
        if self.destroyed or not self.panel.get_visible():
            return
        if self.debounce_source:
            GLib.source_remove(self.debounce_source)
            self.debounce_source = 0
        if immediate:
            self.debounce_source = GLib.idle_add(self._trigger_update)
        else:
            self.debounce_source = GLib.timeout_add(DEBOUNCE_MS, self._trigger_update)

    def _trigger_update(self):
        self.debounce_source = 0
        if self.destroyed or not self.panel.get_visible():
            return False
        try:
            slot, model = self._bind_active_model()
            selected, total_sel = get_selected_gfiles(model)
            if total_sel == 0:
                loc = slot_location(slot) if slot is not None else None
                if loc is not None:
                    self.show_single_file(loc)
                else:
                    self.show_empty()
            elif total_sel == 1 and selected:
                self.show_single_file(selected[0])
            else:
                self.show_multi_selection(selected, total_sel)
        except Exception as e:
            log("errore _trigger_update:", repr(e))
        return False

    # rendering degli stati

    def _clear_meta_grid(self):
        child = self.meta_grid.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self.meta_grid.remove(child)
            child = nxt

    def _set_meta_rows(self, rows):
        self._clear_meta_grid()
        for row_idx, (k, v) in enumerate(rows):
            if not v:
                continue
            kl = Gtk.Label(label=k)
            kl.set_xalign(0.0)
            kl.set_yalign(0.0)
            kl.add_css_class("npp-meta-key")

            vl = Gtk.Label(label=str(v))
            vl.set_xalign(0.0)
            vl.set_yalign(0.0)
            vl.set_hexpand(True)
            vl.set_wrap(True)
            vl.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
            vl.set_selectable(True)
            vl.add_css_class("npp-meta-val")

            self.meta_grid.attach(kl, 0, row_idx, 1, 1)
            self.meta_grid.attach(vl, 1, row_idx, 1, 1)

    def show_empty(self):
        self.req_id += 1
        self._cancel_work()
        self._clear_papers_view()
        self.current_gfile = None
        self.current_pdf_doc = None
        self.current_pdf_page_count = 0
        self.fallback_icon.set_from_icon_name("folder-symbolic")
        self.dir_sample_label.set_visible(False)
        self.preview_stack.set_visible_child_name("icon")
        self.name_label.set_label(_("no_selection"))
        self.sub_label.set_label("")
        self._set_meta_rows([])
        self.actions_box.set_visible(False)

    def show_multi_selection(self, gfiles, total_sel):
        self.req_id += 1
        self._cancel_work()
        self._clear_papers_view()
        self.current_gfile = None
        self.current_pdf_doc = None
        self.current_pdf_page_count = 0
        self.fallback_icon.set_from_icon_name("edit-select-all-symbolic")
        self.dir_sample_label.set_visible(False)
        self.preview_stack.set_visible_child_name("icon")

        n_dirs = 0
        n_files = 0
        total_bytes = 0
        for gf in gfiles:
            p = gf.get_path()
            if p:
                try:
                    st = os.lstat(p)
                    if stat.S_ISDIR(st.st_mode):
                        n_dirs += 1
                    else:
                        n_files += 1
                        total_bytes += st.st_size
                except OSError:
                    pass

        self.name_label.set_label(_("multi_selection_title", n=total_sel))
        self.sub_label.set_label(_("multi_selection_sub"))
        rows = [(_("meta_items"), str(total_sel))]
        if n_files:
            rows.append((_("meta_files"), str(n_files)))
        if n_dirs:
            rows.append((_("meta_folders"), str(n_dirs)))
        if total_bytes:
            prefix = "> " if total_sel > len(gfiles) else ""
            rows.append((_("meta_files_size"), f"{prefix}{format_size(total_bytes)}"))
        self._set_meta_rows(rows)
        self.actions_box.set_visible(False)

    def show_single_file(self, gfile):
        if self.current_gfile is not None and self.current_gfile.equal(gfile):
            return
        self.req_id += 1
        req_id = self.req_id
        self._cancel_work()
        self._clear_papers_view()
        self.current_gfile = gfile
        self.current_is_office = False
        self.current_pdf_doc = None
        self.current_pdf_page_count = 0
        self.current_pdf_page = 0
        self.pdf_page_controls.set_visible(False)
        self.actions_box.set_visible(True)
        self.copy_path_btn.set_label(_("copy_path"))

        path = gfile.get_path()
        uri = gfile.get_uri()
        scheme = gfile.get_uri_scheme() or ""
        is_remote = (scheme != "file") or bool(path and self._on_remote_mount(path))
        self.current_is_remote = is_remote

        # Info rapide da Gio: su mount FUSE/rete usa `standard::fast-content-type` per
        # evitare che GIO apra il file remoto (su rclone scaricherebbe un chunk intero).
        ct_attr = "standard::fast-content-type" if is_remote else "standard::content-type"
        attrs = (
            f"standard::display-name,standard::type,{ct_attr},"
            "standard::size,standard::icon,standard::symlink-target,"
            "metadata::custom-icon,metadata::custom-icon-name,"
            "time::modified,time::created"
        )
        try:
            info = gfile.query_info(attrs, Gio.FileQueryInfoFlags.NONE, None)
        except GLib.Error:
            self.name_label.set_label(gfile.get_basename() or uri)
            self.sub_label.set_label(uri)
            self.fallback_icon.set_from_icon_name("text-x-generic-symbolic")
            self.dir_sample_label.set_visible(False)
            self.preview_stack.set_visible_child_name("icon")
            self._set_meta_rows([("URI", uri)])
            return

        display_name = info.get_display_name() or gfile.get_basename() or uri
        ftype = info.get_file_type()
        is_dir = ftype == Gio.FileType.DIRECTORY
        mime = (
            info.get_attribute_string("standard::fast-content-type")
            if is_remote
            else info.get_content_type()
        ) or ""
        mime_desc = Gio.content_type_get_description(mime) if mime else ""
        size = info.get_size()
        gicon = info.get_icon()
        if info.has_attribute("metadata::custom-icon"):
            ci = info.get_attribute_string("metadata::custom-icon")
            if ci:
                ci_file = Gio.File.new_for_uri(ci) if "://" in ci else Gio.File.new_for_path(ci)
                p = ci_file.get_path()
                if p and os.path.isfile(p):
                    gicon = Gio.FileIcon.new(ci_file)
        elif info.has_attribute("metadata::custom-icon-name"):
            cin = info.get_attribute_string("metadata::custom-icon-name")
            if cin:
                gicon = Gio.ThemedIcon.new(cin)

        self.name_label.set_label(display_name)
        self.sub_label.set_label(mime_desc or mime)
        if gicon is not None:
            self.fallback_icon.set_from_gicon(gicon)
        else:
            self.fallback_icon.set_from_icon_name("folder-symbolic" if is_dir else "text-x-generic-symbolic")
        self.dir_sample_label.set_visible(False)
        self.preview_stack.set_visible_child_name("icon")

        # Metadati base
        base_rows = []
        if not is_dir:
            base_rows.append((_("meta_size"), format_size(size)))
        if mime:
            base_rows.append((_("meta_type"), f"{mime_desc} ({mime})" if mime_desc else mime))

        mtime = None
        if path:
            try:
                st = os.lstat(path)
                mtime = st.st_mtime
                base_rows.append((_("meta_modified"), format_timestamp(st.st_mtime)))
                if hasattr(st, "st_birthtime") and st.st_birthtime:
                    base_rows.append((_("meta_created"), format_timestamp(st.st_birthtime)))
                base_rows.append((_("meta_permissions"), format_permissions(st.st_mode)))
            except OSError:
                pass
        if info.has_attribute("standard::symlink-target"):
            target = info.get_symlink_target()
            if target:
                base_rows.append((_("meta_link"), target))

        self._set_meta_rows(base_rows)

        if not path and not is_remote:
            return

        name_or_path = path or display_name
        self.current_is_office = (not is_dir) and is_office_file(mime, name_or_path)

        # Dispatch sul main loop con `GLib.idle_add` (niente thread Python -> nessuno
        # starvation sul GIL in `nautilus-python`; il frame 0 mostra già nome e metadati)
        if is_dir:
            if not path:
                return
            self.current_dir_path = path
            self.current_dir_base_rows = list(base_rows)
            self.work_idle_source = GLib.idle_add(
                self._start_dir_scan, req_id, path, base_rows, False
            )
        elif is_remote:
            self.current_dir_path = None
            limit = remote_max_bytes(self.manager.config)
            within_limit = (limit > 0) and (0 < size <= limit)
            if within_limit and mime == "application/pdf" and PapersDocument is not None and PapersView is not None:
                self.work_idle_source = GLib.idle_add(
                    self._load_papers_pdf, req_id, uri, base_rows, mtime, True
                )
            elif within_limit and mime.startswith("image/"):
                self.work_idle_source = GLib.idle_add(
                    self._load_remote_image, req_id, gfile, base_rows
                )
            elif within_limit and is_office_file(mime, name_or_path):
                self.work_idle_source = GLib.idle_add(
                    self._load_remote_office, req_id, gfile, name_or_path, mime, base_rows
                )
            elif within_limit and is_archive(mime, name_or_path):
                self.work_idle_source = GLib.idle_add(
                    self._load_remote_archive, req_id, gfile, name_or_path, base_rows
                )
            elif within_limit and is_text_like(mime, name_or_path):
                self.work_idle_source = GLib.idle_add(
                    self._load_remote_text, req_id, gfile, name_or_path, mime, base_rows
                )
            else:
                # Anteprime remote disabilitate, file oltre il limite o tipo media: solo thumbnail cache.
                self.work_idle_source = GLib.idle_add(
                    self._load_thumbnail_idle, req_id, uri, mime, mtime, False
                )
        elif mime.startswith("image/"):
            self.current_dir_path = None
            self.work_idle_source = GLib.idle_add(self._load_image_idle, req_id, path, base_rows)
        elif mime == "application/pdf":
            self.current_dir_path = None
            if PapersDocument is not None and PapersView is not None:
                self.work_idle_source = GLib.idle_add(
                    self._load_papers_pdf, req_id, uri, base_rows, mtime, False
                )
            elif Poppler is not None and cairo is not None:
                self.work_idle_source = GLib.idle_add(
                    self._load_pdf_idle, req_id, uri, base_rows
                )
            else:
                log("PDF preview unavailable: Papers and Poppler bindings are missing")
                self.work_idle_source = GLib.idle_add(
                    self._load_thumbnail_idle, req_id, uri, mime, mtime
                )
        elif is_office_file(mime, path):
            self.current_dir_path = None
            self.work_idle_source = GLib.idle_add(
                self._load_office_idle, req_id, path, uri, mime, mtime, size, base_rows
            )
        elif is_archive(mime, path):
            self.current_dir_path = None
            self.work_idle_source = GLib.idle_add(self._load_archive_idle, req_id, path, base_rows)
        elif is_text_like(mime, path):
            self.current_dir_path = None
            self.work_idle_source = GLib.idle_add(self._load_text_idle, req_id, path, mime, base_rows)
        elif mime.startswith(("video/", "audio/")):
            self.current_dir_path = None
            self.work_idle_source = GLib.idle_add(self._load_media_idle, req_id, uri, path, mime, mtime, base_rows)
        else:
            self.current_dir_path = None
            self.work_idle_source = GLib.idle_add(self._load_thumbnail_idle, req_id, uri, mime, mtime)

    # caricamento asincrono cooperativo sul main loop

    def on_exact_size_clicked(self, _btn):
        if self.destroyed or not self.current_dir_path:
            return
        if self.exact_scanning:
            # L'utente ferma il calcolo esatto in corso
            self._cancel_work()
            self.exact_size_btn.set_label(_("calc_exact"))
            self.exact_size_btn.set_visible(True)
            return
        self.req_id += 1
        req_id = self.req_id
        self._cancel_work()
        self.exact_scanning = True
        self.exact_size_btn.set_label(_("stop"))
        self.exact_size_btn.set_visible(True)
        self.work_idle_source = GLib.idle_add(
            self._start_dir_scan,
            req_id,
            self.current_dir_path,
            list(self.current_dir_base_rows or []),
            True,
        )

    def _setup_live_dir_rows(self, base_rows):
        """Prepara le righe Size e Contents aggiornabili in tempo reale senza ricostruire la griglia."""
        self._set_meta_rows(
            [
                (_("meta_size"), _("calculating_short")),
                (_("meta_contents"), "…"),
            ]
            + base_rows
        )
        self.live_size_label = self.meta_grid.get_child_at(1, 0)
        self.live_contents_label = self.meta_grid.get_child_at(1, 1)

    def _on_remote_mount(self, path):
        now = time.monotonic()
        if (now - self._mounts_checked) > MOUNT_CACHE_TTL:
            self._remote_mounts = _read_remote_mounts()
            self._mounts_checked = now
        return _path_on_mounts(path, self._remote_mounts)

    def _start_dir_scan(self, req_id, path, base_rows, exact=False):
        self.work_idle_source = 0
        if self.destroyed or req_id != self.req_id:
            return False

        # Su mount FUSE/rete (es. rclone GDrive, gvfs) evita la scansione ricorsiva automatica
        # per non bloccare il main loop GTK; resta disponibile il pulsante esplicito se richiesto.
        if not exact and self._on_remote_mount(path):
            self.exact_size_btn.set_label(_("calc_exact"))
            self.exact_size_btn.set_visible(True)
            return False

        start = time.monotonic()
        sample = []
        try:
            top_entries = sorted(
                os.scandir(path),
                key=lambda e: (not e.is_dir(follow_symlinks=False), e.name.lower()),
            )
            for e in top_entries[:8]:
                sample.append((e.name, e.is_dir(follow_symlinks=False)))
            immediate_count = len(top_entries)
        except OSError:
            return False

        if sample:
            lines = [f"{'📁' if is_d else '📄'} {name}" for name, is_d in sample]
            if immediate_count > len(sample):
                lines.append(_("more_items", n=immediate_count - len(sample)))
            self.dir_sample_label.set_text("\n".join(lines))
            self.dir_sample_label.set_visible(True)

        self._setup_live_dir_rows(base_rows)

        try:
            root_dev = os.lstat(path).st_dev
        except OSError:
            root_dev = None

        max_entries = None if exact else DIR_SCAN_MAX_ENTRIES
        max_seconds = None if exact else DIR_SCAN_MAX_SECONDS
        seen_inodes = set()

        state = {
            "stack": [path],
            "iter": None,
            "bytes": 0,
            "files": 0,
            "dirs": 0,
            "seen": 0,
            "truncated": False,
            "last_ui": start,
        }

        def _update_live(final=False):
            if self.live_size_label is not None:
                txt = format_size(state["bytes"], truncated=(final and state["truncated"]))
                self.live_size_label.set_text(txt if final else f"{txt} …")
            if self.live_contents_label is not None:
                self.live_contents_label.set_text(
                    _("contents_value", files=state["files"], dirs=state["dirs"])
                )

        def _step():
            if self.destroyed or req_id != self.req_id:
                if state["iter"] is not None:
                    state["iter"].close()
                self.work_idle_source = 0
                return False

            tick_start = time.monotonic()
            budget = 600 if exact else 400
            processed = 0
            while budget > 0:
                now_step = time.monotonic()
                if max_seconds is not None and (now_step - start) >= max_seconds:
                    state["truncated"] = True
                    break
                if processed > 0 and (now_step - tick_start) >= MAX_TICK_SECONDS:
                    break
                if state["iter"] is None:
                    if not state["stack"]:
                        break
                    cur = state["stack"].pop()
                    try:
                        state["iter"] = os.scandir(cur)
                    except OSError:
                        continue
                try:
                    e = next(state["iter"])
                except StopIteration:
                    state["iter"].close()
                    state["iter"] = None
                    continue
                except OSError:
                    state["iter"].close()
                    state["iter"] = None
                    continue

                budget -= 1
                processed += 1
                state["seen"] += 1
                if max_entries is not None and state["seen"] > max_entries:
                    state["truncated"] = True
                    break
                try:
                    st = e.stat(follow_symlinks=False)
                except OSError:
                    continue
                if e.is_dir(follow_symlinks=False):
                    if root_dev is not None and st.st_dev != root_dev:
                        continue
                    state["dirs"] += 1
                    state["stack"].append(e.path)
                else:
                    if st.st_nlink > 1:
                        key = (st.st_dev, st.st_ino)
                        if key in seen_inodes:
                            continue
                        seen_inodes.add(key)
                    state["files"] += 1
                    state["bytes"] += st.st_size

            finished = state["truncated"] or (state["iter"] is None and not state["stack"])
            now = time.monotonic()
            if not finished:
                if (now - state["last_ui"]) >= 0.08:
                    state["last_ui"] = now
                    _update_live(final=False)
                return True

            if state["iter"] is not None:
                state["iter"].close()
            self.work_idle_source = 0
            self.exact_scanning = False
            _update_live(final=True)
            if state["truncated"]:
                self.exact_size_btn.set_label(_("calc_exact"))
                self.exact_size_btn.set_visible(True)
            else:
                self.exact_size_btn.set_visible(False)
            return False

        self.work_idle_source = GLib.idle_add(_step, priority=GLib.PRIORITY_LOW)
        return False

    def _load_image_idle(self, req_id, path, base_rows):
        self.work_idle_source = 0
        if self.destroyed or req_id != self.req_id:
            return False
        tex, w, h = load_image_texture(path)
        if tex is not None:
            self._apply_image_preview(req_id, tex, w, h, base_rows)
        return False

    def _apply_image_preview(self, req_id, tex, w, h, base_rows):
        if self.destroyed or req_id != self.req_id:
            return False
        self.picture.set_paintable(tex)
        self.preview_stack.set_visible_child_name("image")
        if w > 0 and h > 0:
            self._set_meta_rows([(_("meta_resolution"), f"{w} × {h} px")] + base_rows)
        return False

    def _pdf_available_width(self):
        # GTK coordinates are logical pixels; Cairo's target device scale
        # is handled by GTK when drawing the vector PDF.
        width = self.pdf_scroll.get_width()
        return max(220, width - 24) if width > 0 else 320

    def _on_pdf_width_changed(self, *_args):
        if self.current_papers_view is not None:
            return
        if self.pdf_resize_source:
            GLib.source_remove(self.pdf_resize_source)
        self.pdf_resize_source = GLib.timeout_add(120, self._pdf_resize_idle)

    def _pdf_resize_idle(self):
        self.pdf_resize_source = 0
        if (
            not self.destroyed
            and self.current_papers_view is None
            and self.current_pdf_doc is not None
            and self.pdf_fit_width
        ):
            self._update_pdf_canvas()
        return False

    def set_pdf_zoom(self, factor=None, fit=False, reset=False, scale=None):
        if self.current_pdf_doc is None:
            return
        if reset:
            scale = 1.0
        if self.current_papers_view is not None:
            model = self.current_papers_model
            try:
                if fit:
                    model.set_sizing_mode(PapersView.SizingMode.FIT_WIDTH)
                elif scale is not None:
                    ratio = max(0.25, min(4.0, float(scale)))
                    model.set_sizing_mode(PapersView.SizingMode.FREE)
                    model.set_scale(ratio * PDF_DPI_SCALE)
                elif factor is not None:
                    # PapersView.zoom_in/zoom_out non escono automaticamente da FIT_WIDTH:
                    # passiamo a FREE e aggiorniamo esplicitamente la scala normalizzata a 96 DPI.
                    cur_ratio = (model.get_scale() or PDF_DPI_SCALE) / PDF_DPI_SCALE
                    model.set_sizing_mode(PapersView.SizingMode.FREE)
                    if hasattr(model, "set_scale"):
                        new_ratio = max(0.25, min(4.0, cur_ratio * factor))
                        model.set_scale(new_ratio * PDF_DPI_SCALE)
                    elif factor >= 1:
                        self.current_papers_view.zoom_in()
                    else:
                        self.current_papers_view.zoom_out()
                self._update_papers_zoom_label()
            except Exception as e:
                log("Papers PDF zoom failed:", repr(e))
            return
        if fit:
            self.pdf_fit_width = True
            self.pdf_zoom = 1.0
        elif scale is not None:
            self.pdf_fit_width = False
            self.pdf_zoom = max(0.25, min(4.0, float(scale)))
        elif factor is not None:
            # When leaving fit mode, use its current effective magnification (96 DPI normalized).
            if self.pdf_fit_width:
                page = self.current_pdf_doc.get_page(self.current_pdf_page)
                pw, _ = page.get_size()
                self.pdf_zoom = (
                    (self._pdf_available_width() / pw) / PDF_DPI_SCALE if pw > 0 else 1.0
                )
            self.pdf_fit_width = False
            self.pdf_zoom = max(0.25, min(4.0, self.pdf_zoom * factor))
        self._update_pdf_canvas()

    def _update_pdf_canvas(self):
        doc = self.current_pdf_doc
        if doc is None or self.destroyed or self.current_papers_view is not None:
            return
        try:
            page = doc.get_page(self.current_pdf_page)
            pw, ph = page.get_size()
            if pw <= 0 or ph <= 0:
                return
            zoom = (
                self._pdf_available_width() / pw
                if self.pdf_fit_width
                else self.pdf_zoom * PDF_DPI_SCALE
            )
            zoom = max(0.2 * PDF_DPI_SCALE, min(4.0 * PDF_DPI_SCALE, zoom))
            width = max(1, int(round(pw * zoom)))
            height = max(1, int(round(ph * zoom)))
            # Avoid pathological PDF dimensions exhausting memory or layout.
            if width > 4096 or height > 8192:
                limit = min(4096 / width, 8192 / height)
                zoom *= limit
                width, height = int(pw * zoom), int(ph * zoom)
            self.pdf_canvas.set_content_width(width)
            self.pdf_canvas.set_content_height(height)
            self.pdf_canvas.set_size_request(width, height)
            self.pdf_zoom_label.set_text(
                _("pdf_fit_short")
                if self.pdf_fit_width
                else f"{(zoom / PDF_DPI_SCALE) * 100:.0f}%"
            )
            self.pdf_canvas.queue_draw()
        except Exception as e:
            log("PDF layout error:", repr(e))

    def _draw_pdf(self, area, ctx, width, height):
        if self.destroyed or self.current_pdf_doc is None or self.current_papers_view is not None:
            return
        try:
            page = self.current_pdf_doc.get_page(self.current_pdf_page)
            pw, ph = page.get_size()
            if pw <= 0 or ph <= 0:
                return
            scale = min(width / pw, height / ph)
            ctx.set_source_rgb(1, 1, 1)
            ctx.paint()
            ctx.save()
            ctx.scale(scale, scale)
            page.render(ctx)
            ctx.restore()
        except Exception as e:
            log("PDF draw error:", repr(e))

    def _load_papers_pdf(self, req_id, uri, base_rows, mtime, is_remote=False):
        self.work_idle_source = 0
        if self.destroyed or req_id != self.req_id:
            return False
        if not _ensure_papers_initialized():
            return self._fallback_pdf_preview(req_id, uri, base_rows, mtime, is_remote)
        try:
            job = PapersView.JobLoad.new()
            job.set_uri(uri)
            job.connect(
                "finished",
                self._on_papers_pdf_loaded,
                req_id,
                uri,
                base_rows,
                mtime,
                is_remote,
            )
            self.current_papers_job = job
            job.scheduler_push_job(PapersView.JobPriority.PRIORITY_NONE)
        except Exception as e:
            self.current_papers_job = None
            log("Papers PDF load could not be scheduled:", repr(e))
            return self._fallback_pdf_preview(req_id, uri, base_rows, mtime, is_remote)
        return False

    def _on_papers_pdf_loaded(self, job, req_id, uri, base_rows, mtime, is_remote):
        if self.current_papers_job is job:
            self.current_papers_job = None
        if self.destroyed or req_id != self.req_id:
            return
        try:
            if not job.is_succeeded():
                raise RuntimeError("Papers load job failed")
            doc = job.get_loaded_document()
            if doc is None:
                raise RuntimeError("Papers returned no document")
            n_pages = doc.get_n_pages()
            if n_pages < 1:
                raise RuntimeError("Papers document has no pages")

            annotation_model = PapersView.AnnotationModel.new()
            model = PapersView.DocumentModel(annotation_model=annotation_model)
            model.set_continuous(True)
            model.set_sizing_mode(PapersView.SizingMode.FIT_WIDTH)
            undo_context = PapersView.UndoContext.new(model)
            annotations_context = PapersView.AnnotationsContext.new(
                model, undo_context
            )
            search_context = PapersView.SearchContext.new(model)
            view = PapersView.View.new()
            view.set_model(model)
            view.set_annotations_context(annotations_context)
            view.set_search_context(search_context)
            # The view initializes its page caches on this document notification.
            model.set_document(doc)
            view.set_hexpand(True)
            view.set_vexpand(True)
            model_handlers = [
                model.connect("notify::page", self._on_papers_page_changed),
                model.connect("notify::scale", self._on_papers_zoom_changed),
                model.connect("notify::sizing-mode", self._on_papers_zoom_changed),
            ]

            info = doc.get_info()
            raw_title = doc.get_title()
            title = raw_title.strip() if isinstance(raw_title, str) else ""
            if not title:
                title = extract_papers_info_field(info, "title")
            author = extract_papers_info_field(info, "author")
        except Exception as e:
            log("Papers PDF preview failed; trying fallback:", repr(e))
            self._fallback_pdf_preview(req_id, uri, base_rows, mtime, is_remote)
            return

        if self.destroyed or req_id != self.req_id:
            return
        self.current_pdf_doc = doc
        self.current_pdf_page_count = n_pages
        self.current_papers_model = model
        self.current_papers_model_handlers = model_handlers
        self.current_papers_view = view
        self.current_papers_annotation_model = annotation_model
        self.current_papers_undo_context = undo_context
        self.current_papers_annotations_context = annotations_context
        self.current_papers_search_context = search_context
        self.current_pdf_page = model.get_page()
        self.pdf_fit_width = True
        self.pdf_zoom = model.get_scale()
        self.pdf_scroll.set_child(view)
        self.preview_stack.set_visible_child_name("pdf")
        self._update_pdf_nav_labels()
        self._update_papers_zoom_label()
        extra = [(_("meta_pages"), str(n_pages))]
        if title:
            extra.append((_("meta_title"), title))
        if author:
            extra.append((_("meta_author"), author))
        self._set_meta_rows(_merge_meta_rows(extra, base_rows))

    def _on_papers_page_changed(self, model, _pspec):
        if not self.destroyed and model is self.current_papers_model:
            self.current_pdf_page = model.get_page()
            self._update_pdf_nav_labels()

    def _on_papers_zoom_changed(self, model=None, *_args):
        if not self.destroyed and (model is None or model is self.current_papers_model):
            self._update_papers_zoom_label()

    def _update_papers_zoom_label(self):
        model = self.current_papers_model
        if model is None:
            return
        if model.get_sizing_mode() == PapersView.SizingMode.FIT_WIDTH:
            self.pdf_zoom_label.set_text(_("pdf_fit_short"))
            return
        scale = model.get_scale()
        if scale and scale > 0:
            self.pdf_zoom_label.set_text(f"{(scale / PDF_DPI_SCALE) * 100:.0f}%")

    def _fallback_pdf_preview(self, req_id, uri, base_rows, mtime, is_remote=False):
        if self.destroyed or req_id != self.req_id:
            return False
        self._clear_papers_view()
        if not is_remote and Poppler is not None and cairo is not None:
            return self._load_pdf_idle(req_id, uri, base_rows)
        if not is_remote:
            log("PDF preview fallback unavailable: Poppler bindings are missing")
        return self._load_thumbnail_idle(
            req_id, uri, "application/pdf", mtime, not is_remote
        )

    def _load_pdf_idle(self, req_id, uri, base_rows):
        self.work_idle_source = 0
        if self.destroyed or req_id != self.req_id:
            return False
        self._clear_papers_view()
        try:
            doc = Poppler.Document.new_from_file(uri, None)
            n_pages = doc.get_n_pages()
            if n_pages < 1:
                return False
            title = doc.get_title() or ""
            author = doc.get_author() or ""
        except Exception as e:
            log("PDF preview error:", repr(e))
            return False
        if self.destroyed or req_id != self.req_id:
            return False
        self.current_pdf_doc = doc
        self.current_pdf_page_count = n_pages
        self.current_pdf_page = 0
        self.pdf_fit_width = True
        self.pdf_zoom = 1.0
        self.preview_stack.set_visible_child_name("pdf")
        self._update_pdf_nav_labels()
        self._update_pdf_canvas()
        GLib.idle_add(self._pdf_resize_idle)
        extra = [(_("meta_pages"), str(n_pages))]
        if title:
            extra.append((_("meta_title"), title))
        if author:
            extra.append((_("meta_author"), author))
        self._set_meta_rows(_merge_meta_rows(extra, base_rows))
        return False

    def _update_pdf_nav_labels(self):
        if self.current_pdf_doc is None:
            return
        n = self.current_pdf_page_count or self.current_pdf_doc.get_n_pages()
        if self.current_papers_model is not None:
            self.current_pdf_page = self.current_papers_model.get_page()
        label = _("page_of", cur=self.current_pdf_page + 1, total=n)
        self.pdf_view_page_label.set_label(label)
        self.pdf_view_prev.set_sensitive(self.current_pdf_page > 0)
        self.pdf_view_next.set_sensitive(self.current_pdf_page < n - 1)
        self.pdf_page_controls.set_visible(n > 1)

    def step_pdf_page(self, delta):
        if self.current_pdf_doc is None:
            return
        n = self.current_pdf_page_count or self.current_pdf_doc.get_n_pages()
        nxt = max(0, min(n - 1, self.current_pdf_page + delta))
        if nxt == self.current_pdf_page:
            return
        if self.current_papers_view is not None and self.current_papers_model is not None:
            try:
                if delta == 1 and hasattr(self.current_papers_view, "next_page"):
                    self.current_papers_view.next_page()
                elif delta == -1 and hasattr(self.current_papers_view, "previous_page"):
                    self.current_papers_view.previous_page()
                else:
                    self.current_papers_model.set_page(nxt)
            except Exception as e:
                log("Papers PDF page step failed:", repr(e))
                self.current_papers_model.set_page(nxt)
            self._update_pdf_nav_labels()
            return
        self.current_pdf_page = nxt
        self._update_pdf_nav_labels()
        self._update_pdf_canvas()
        self.pdf_scroll.get_vadjustment().set_value(0)

    def _clear_archive_list(self):
        child = self.archive_list_box.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self.archive_list_box.remove(child)
            child = nxt

    def _load_archive_idle(self, req_id, path, base_rows):
        self.work_idle_source = 0
        if self.destroyed or req_id != self.req_id:
            return False
        summary = inspect_archive(path)
        if summary is not None:
            self._apply_archive_preview(req_id, summary, base_rows)
        return False

    def _apply_archive_preview(self, req_id, summary, base_rows):
        if self.destroyed or req_id != self.req_id:
            return False
        self._clear_archive_list()

        files = summary["files"]
        dirs = summary["dirs"]
        count = summary["count"]
        uncomp = summary["uncompressed_size"]
        comp = summary["compressed_size"]
        partial = bool(summary.get("partial"))

        if count == 0:
            self.archive_header_label.set_text(_("archive_empty"))
        elif partial:
            self.archive_header_label.set_text(
                _("archive_summary_partial", n=len(summary["entries"]))
            )
        elif dirs > 0:
            self.archive_header_label.set_text(
                _("archive_summary", files=files, dirs=dirs, size=format_size(uncomp))
            )
        else:
            self.archive_header_label.set_text(
                _("archive_summary_files", files=files, size=format_size(uncomp))
            )

        for name, entry_size, is_dir in summary["entries"]:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            lbl = Gtk.Label(label=f"{'📁' if is_dir else '📄'} {name}")
            lbl.set_xalign(0.0)
            lbl.set_hexpand(True)
            lbl.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
            lbl.add_css_class("npp-archive-entry")
            row.append(lbl)

            if not is_dir:
                sz = Gtk.Label(label=format_size(entry_size))
                sz.set_xalign(1.0)
                sz.add_css_class("dim-label")
                sz.add_css_class("npp-archive-size")
                row.append(sz)

            self.archive_list_box.append(row)

        if summary["truncated"]:
            remaining = 0 if partial else max(0, count - len(summary["entries"]))
            more_text = _("more_items", n=remaining) if remaining > 0 else "…"
            more_lbl = Gtk.Label(label=more_text)
            more_lbl.set_xalign(0.0)
            more_lbl.add_css_class("dim-label")
            more_lbl.add_css_class("npp-archive-entry")
            self.archive_list_box.append(more_lbl)

        self.preview_stack.set_visible_child_name("archive")

        if not partial:
            extra = [(_("meta_contents"), _("contents_value", files=files, dirs=dirs))]
            if uncomp > 0 or files > 0:
                extra.append((_("meta_uncompressed"), format_size(uncomp)))
            if uncomp > 0:
                saved = max(0, int(round((1.0 - comp / uncomp) * 100.0)))
                extra.append((_("meta_compression"), f"{saved}%"))
            self._set_meta_rows(extra + base_rows)
        return False

    def _new_remote_cancellable(self):
        prev = self.remote_cancellable
        if prev is not None:
            try:
                prev.cancel()
            except Exception:
                pass
        c = Gio.Cancellable()
        self.remote_cancellable = c
        return c

    def _load_remote_image(self, req_id, gfile, base_rows):
        self.work_idle_source = 0
        if self.destroyed or req_id != self.req_id:
            return False
        cancellable = self._new_remote_cancellable()

        def _on_loaded(gf, res, _data=None):
            if self.remote_cancellable is cancellable:
                self.remote_cancellable = None
            try:
                gbytes, _etag = gf.load_bytes_finish(res)
            except GLib.Error as e:
                if not e.matches(Gio.io_error_quark(), Gio.IOErrorEnum.CANCELLED):
                    log("remote image load errore:", repr(e))
                return
            except Exception as e:
                log("remote image load errore:", repr(e))
                return
            if self.destroyed or req_id != self.req_id or gbytes is None:
                return
            tex, w, h = load_image_texture_from_bytes(gbytes)
            if tex is not None:
                self._apply_image_preview(req_id, tex, w, h, base_rows)

        try:
            gfile.load_bytes_async(cancellable, _on_loaded, None)
        except Exception as e:
            log("remote image schedule errore:", repr(e))
        return False

    def _load_remote_archive(self, req_id, gfile, name_or_path, base_rows):
        self.work_idle_source = 0
        if self.destroyed or req_id != self.req_id:
            return False
        cancellable = self._new_remote_cancellable()

        def _on_loaded(gf, res, _data=None):
            if self.remote_cancellable is cancellable:
                self.remote_cancellable = None
            try:
                gbytes, _etag = gf.load_bytes_finish(res)
            except GLib.Error as e:
                if not e.matches(Gio.io_error_quark(), Gio.IOErrorEnum.CANCELLED):
                    log("remote archive load errore:", repr(e))
                return
            except Exception as e:
                log("remote archive load errore:", repr(e))
                return
            if self.destroyed or req_id != self.req_id or gbytes is None:
                return
            raw = gbytes.get_data() or b""
            summary = inspect_archive_bytes(raw, filename=name_or_path)
            if summary is not None:
                self._apply_archive_preview(req_id, summary, base_rows)

        try:
            gfile.load_bytes_async(cancellable, _on_loaded, None)
        except Exception as e:
            log("remote archive schedule errore:", repr(e))
        return False

    def _load_remote_text(self, req_id, gfile, name_or_path, mime, base_rows):
        self.work_idle_source = 0
        if self.destroyed or req_id != self.req_id:
            return False
        cancellable = self._new_remote_cancellable()

        def _on_read(stream, res, _data=None):
            if self.remote_cancellable is cancellable:
                self.remote_cancellable = None
            try:
                gbytes = stream.read_bytes_finish(res)
            except GLib.Error as e:
                if not e.matches(Gio.io_error_quark(), Gio.IOErrorEnum.CANCELLED):
                    log("remote text read errore:", repr(e))
                return
            except Exception as e:
                log("remote text read errore:", repr(e))
                return
            finally:
                try:
                    stream.close_async(GLib.PRIORITY_LOW, None, None, None)
                except Exception:
                    pass
            if self.destroyed or req_id != self.req_id or gbytes is None:
                return
            text, truncated = decode_text_snippet(gbytes.get_data() or b"")
            if text is not None:
                self._prepare_and_apply_text_preview(
                    req_id, name_or_path, mime, text, truncated, base_rows
                )

        def _on_opened(gf, res, _data=None):
            try:
                stream = gf.read_finish(res)
            except GLib.Error as e:
                if self.remote_cancellable is cancellable:
                    self.remote_cancellable = None
                if not e.matches(Gio.io_error_quark(), Gio.IOErrorEnum.CANCELLED):
                    log("remote text open errore:", repr(e))
                return
            except Exception as e:
                if self.remote_cancellable is cancellable:
                    self.remote_cancellable = None
                log("remote text open errore:", repr(e))
                return
            if self.destroyed or req_id != self.req_id:
                try:
                    stream.close_async(GLib.PRIORITY_LOW, None, None, None)
                except Exception:
                    pass
                return
            try:
                stream.read_bytes_async(
                    TEXT_PREVIEW_MAX_BYTES + 1,
                    GLib.PRIORITY_DEFAULT,
                    cancellable,
                    _on_read,
                    None,
                )
            except Exception as e:
                log("remote text read_bytes_async errore:", repr(e))

        try:
            gfile.read_async(GLib.PRIORITY_DEFAULT, cancellable, _on_opened, None)
        except Exception as e:
            log("remote text read_async errore:", repr(e))
        return False

    def _init_md_tags(self):
        buf = self.md_buffer
        self.md_tags = {
            "h1": buf.create_tag("h1", weight=Pango.Weight.BOLD, scale=1.40, pixels_above_lines=8, pixels_below_lines=4),
            "h2": buf.create_tag("h2", weight=Pango.Weight.BOLD, scale=1.22, pixels_above_lines=8, pixels_below_lines=3),
            "h3": buf.create_tag("h3", weight=Pango.Weight.BOLD, scale=1.10, pixels_above_lines=6, pixels_below_lines=2),
            "h4": buf.create_tag("h4", weight=Pango.Weight.BOLD, scale=1.02, pixels_above_lines=5, pixels_below_lines=2),
            "h5": buf.create_tag("h5", weight=Pango.Weight.BOLD, scale=0.96, pixels_above_lines=4, pixels_below_lines=1),
            "h6": buf.create_tag("h6", weight=Pango.Weight.BOLD, scale=0.92, pixels_above_lines=4, pixels_below_lines=1),
            "bold": buf.create_tag("bold", weight=Pango.Weight.BOLD),
            "italic": buf.create_tag("italic", style=Pango.Style.ITALIC),
            "strike": buf.create_tag("strike", strikethrough=True),
            "code_inline": buf.create_tag("code_inline", family="monospace", scale=0.92),
            "code_block": buf.create_tag("code_block", family="monospace", scale=0.88, left_margin=10, right_margin=10, pixels_above_lines=2, pixels_below_lines=2),
            "table_block": buf.create_tag("table_block", family="monospace", scale=0.84, left_margin=4, right_margin=4),
            "quote": buf.create_tag("quote", left_margin=14, style=Pango.Style.ITALIC, pixels_above_lines=2, pixels_below_lines=2),
            "link": buf.create_tag("link", underline=Pango.Underline.SINGLE),
            "muted": buf.create_tag("muted", scale=0.88),
            "hr": buf.create_tag("hr", scale=0.80, pixels_above_lines=4, pixels_below_lines=4),
            "list_0": buf.create_tag("list_0", left_margin=6, indent=-6),
            "list_1": buf.create_tag("list_1", left_margin=20, indent=-6),
            "list_2": buf.create_tag("list_2", left_margin=34, indent=-6),
            "list_3": buf.create_tag("list_3", left_margin=48, indent=-6),
            "alert_NOTE": buf.create_tag("alert_NOTE", weight=Pango.Weight.BOLD, left_margin=14),
            "alert_TIP": buf.create_tag("alert_TIP", weight=Pango.Weight.BOLD, left_margin=14),
            "alert_IMPORTANT": buf.create_tag("alert_IMPORTANT", weight=Pango.Weight.BOLD, left_margin=14),
            "alert_WARNING": buf.create_tag("alert_WARNING", weight=Pango.Weight.BOLD, left_margin=14),
            "alert_CAUTION": buf.create_tag("alert_CAUTION", weight=Pango.Weight.BOLD, left_margin=14),
        }

    def _update_md_tag_colors(self, dark):
        if not self.md_tags:
            return

        def _rgba(spec):
            c = Gdk.RGBA()
            c.parse(spec)
            return c

        if dark:
            code_bg = _rgba("rgba(255, 255, 255, 0.09)")
            block_bg = _rgba("rgba(255, 255, 255, 0.06)")
            quote_fg = _rgba("#9a9996")
            link_fg = _rgba("#78aeed")
            hr_fg = _rgba("rgba(255, 255, 255, 0.25)")
            alerts = {
                "NOTE": "#78aeed",
                "TIP": "#57e389",
                "IMPORTANT": "#c061cb",
                "WARNING": "#ffa348",
                "CAUTION": "#f66151",
            }
        else:
            code_bg = _rgba("rgba(0, 0, 0, 0.07)")
            block_bg = _rgba("rgba(0, 0, 0, 0.045)")
            quote_fg = _rgba("#5e5c64")
            link_fg = _rgba("#1c71d8")
            hr_fg = _rgba("rgba(0, 0, 0, 0.22)")
            alerts = {
                "NOTE": "#1c71d8",
                "TIP": "#26a269",
                "IMPORTANT": "#813d9c",
                "WARNING": "#c64600",
                "CAUTION": "#c01c28",
            }

        self.md_tags["code_inline"].set_property("background-rgba", code_bg)
        self.md_tags["code_block"].set_property("paragraph-background-rgba", block_bg)
        self.md_tags["table_block"].set_property("paragraph-background-rgba", block_bg)
        self.md_tags["quote"].set_property("foreground-rgba", quote_fg)
        self.md_tags["muted"].set_property("foreground-rgba", quote_fg)
        self.md_tags["link"].set_property("foreground-rgba", link_fg)
        self.md_tags["hr"].set_property("foreground-rgba", hr_fg)
        for name, color in alerts.items():
            self.md_tags[f"alert_{name}"].set_property("foreground-rgba", _rgba(color))

    def _on_md_mode_toggled(self, btn, mode):
        if self.destroyed or not btn.get_active():
            return
        self.md_mode = mode
        self.md_view_stack.set_visible_child_name(mode)

    def _md_link_at_coords(self, x, y):
        if not self.md_links:
            return None
        try:
            bx, by = self.md_view.window_to_buffer_coords(
                Gtk.TextWindowType.WIDGET, int(x), int(y)
            )
            ok, it = self.md_view.get_iter_at_location(bx, by)
            if not ok:
                return None
            off = it.get_offset()
            for start, end, href in self.md_links:
                if start <= off < end:
                    return href
        except Exception:
            return None
        return None

    def _on_md_motion(self, _ctrl, x, y):
        if self.destroyed:
            return
        href = self._md_link_at_coords(x, y)
        self.md_view.set_cursor_from_name("pointer" if href else "text")

    def _on_md_click(self, _gesture, n_press, x, y):
        if self.destroyed or n_press != 1:
            return
        if self.md_buffer.get_has_selection():
            return
        href = self._md_link_at_coords(x, y)
        if not href:
            return
        try:
            if href.startswith(("http://", "https://", "mailto:")):
                Gio.AppInfo.launch_default_for_uri(href, None)
                return
            if self.current_md_path and not self.current_is_remote:
                base_dir = os.path.dirname(self.current_md_path)
                rel = href.split("#", 1)[0].split("?", 1)[0]
                if rel:
                    target = os.path.normpath(os.path.join(base_dir, rel))
                    if os.path.exists(target):
                        Gio.AppInfo.launch_default_for_uri(
                            Gio.File.new_for_path(target).get_uri(), None
                        )
        except Exception as e:
            log("md link open errore:", repr(e))

    def _render_md_spans(self, spans, extra_tags=()):
        buf = self.md_buffer
        for sp in spans:
            txt = sp.get("text") or ""
            if not txt:
                continue
            start_off = buf.get_char_count()
            buf.insert(buf.get_end_iter(), txt)
            end_off = buf.get_char_count()
            s_it = buf.get_iter_at_offset(start_off)
            e_it = buf.get_iter_at_offset(end_off)
            tags = list(extra_tags)
            if sp.get("bold"):
                tags.append(self.md_tags["bold"])
            if sp.get("italic"):
                tags.append(self.md_tags["italic"])
            if sp.get("strike"):
                tags.append(self.md_tags["strike"])
            if sp.get("code"):
                tags.append(self.md_tags["code_inline"])
            href = sp.get("href")
            if href:
                tags.append(self.md_tags["link"])
                self.md_links.append((start_off, end_off, href))
            for t in tags:
                buf.apply_tag(t, s_it, e_it)

    def _insert_md_text(self, text, *tag_names):
        buf = self.md_buffer
        start_off = buf.get_char_count()
        buf.insert(buf.get_end_iter(), text)
        if tag_names:
            s_it = buf.get_iter_at_offset(start_off)
            e_it = buf.get_end_iter()
            for tn in tag_names:
                tag = self.md_tags.get(tn)
                if tag is not None:
                    buf.apply_tag(tag, s_it, e_it)

    def _try_embed_md_local_image(self, src, alt, md_path):
        if not src or self.current_is_remote or not md_path:
            return False
        if src.startswith(("http://", "https://", "data:", "mailto:")):
            return False
        rel = src.split("#", 1)[0].split("?", 1)[0]
        if not rel:
            return False
        img_path = os.path.normpath(os.path.join(os.path.dirname(md_path), rel))
        try:
            if not os.path.isfile(img_path) or os.path.getsize(img_path) > MD_INLINE_IMAGE_MAX_BYTES:
                return False
        except OSError:
            return False
        tex, w, h = load_image_texture(img_path)
        if tex is None or w <= 0 or h <= 0:
            return False
        scale = min(1.0, MD_INLINE_IMAGE_MAX_WIDTH / w, MD_INLINE_IMAGE_MAX_HEIGHT / h)
        disp_w = max(24, int(round(w * scale)))
        disp_h = max(24, int(round(h * scale)))
        pic = Gtk.Picture.new_for_paintable(tex)
        pic.set_can_shrink(True)
        pic.set_content_fit(Gtk.ContentFit.CONTAIN)
        pic.set_size_request(disp_w, disp_h)
        if alt:
            pic.set_tooltip_text(alt)
        anchor = self.md_buffer.create_child_anchor(self.md_buffer.get_end_iter())
        self.md_view.add_child_at_anchor(pic, anchor)
        return True

    def _apply_markdown_preview(self, req_id, path, mime, text, truncated, base_rows):
        if self.destroyed or req_id != self.req_id:
            return False
        self.current_md_path = path if (path and not self.current_is_remote) else None
        self.md_links = []
        self.md_buffer.set_text("")

        body, fm_meta = strip_markdown_frontmatter(text)
        extra_meta = []
        if fm_meta.get("title"):
            extra_meta.append((_("meta_title"), fm_meta["title"]))
        if fm_meta.get("author"):
            extra_meta.append((_("meta_author"), fm_meta["author"]))
        if extra_meta:
            self._set_meta_rows(_merge_meta_rows(extra_meta, base_rows))

        blocks = parse_markdown_blocks(body)
        embedded_images = 0

        for idx, blk in enumerate(blocks):
            btype = blk["type"]
            if idx > 0:
                prev_type = blocks[idx - 1]["type"]
                sep = "\n" if (btype == "list_item" and prev_type == "list_item") else "\n\n"
                self._insert_md_text(sep)

            if btype == "heading":
                htag = self.md_tags.get(f"h{blk['level']}", self.md_tags["h3"])
                self._render_md_spans(blk["spans"], extra_tags=(htag,))
            elif btype == "code":
                lang = blk.get("lang")
                if lang:
                    self._insert_md_text(f"{lang}\n", "muted")
                self._insert_md_text(blk["text"], "code_block")
            elif btype == "hr":
                self._insert_md_text("─" * 28, "hr")
            elif btype == "table":
                formatted, _trunc = _format_table_rows(
                    blk["rows"],
                    max_rows=CSV_PREVIEW_MAX_ROWS,
                    max_cols=8,
                    max_col_width=22,
                )
                self._insert_md_text(formatted, "table_block")
            elif btype == "blockquote":
                alert = blk.get("alert")
                if alert:
                    self._insert_md_text(f"▍ {alert}\n", f"alert_{alert}")
                if blk["spans"]:
                    self._insert_md_text("▍ ", "quote")
                    self._render_md_spans(blk["spans"], extra_tags=(self.md_tags["quote"],))
            elif btype == "list_item":
                ltag = self.md_tags.get(f"list_{blk['indent']}", self.md_tags["list_0"])
                self._insert_md_text(f"{blk['marker']} ", f"list_{blk['indent']}")
                extra = [ltag]
                if blk.get("checked") is True:
                    extra.append(self.md_tags["muted"])
                self._render_md_spans(blk["spans"], extra_tags=tuple(extra))
            elif btype == "image":
                src = blk.get("src", "")
                alt = blk.get("alt", "")
                if (
                    embedded_images < MD_INLINE_IMAGE_MAX_COUNT
                    and self._try_embed_md_local_image(src, alt, self.current_md_path)
                ):
                    embedded_images += 1
                else:
                    label = f"🖼 {alt or os.path.basename(src) or 'image'}"
                    href = src if src.startswith(("http://", "https://")) else None
                    self._render_md_spans(
                        [
                            {
                                "text": label,
                                "bold": False,
                                "italic": True,
                                "strike": False,
                                "code": False,
                                "href": href,
                            }
                        ]
                    )
            else:
                self._render_md_spans(blk["spans"])

        if truncated:
            self._insert_md_text(_("truncated_note"), "muted")

        # Popola anche la vista sorgente (GtkSourceView con syntax highlighting markdown)
        if GtkSource is not None:
            lm = GtkSource.LanguageManager.get_default()
            lang = lm.guess_language(path, mime or "text/markdown")
            self.md_source_buffer.set_language(lang)
        self.apply_theme()
        suffix = _("truncated_note") if truncated else ""
        self.md_source_buffer.set_text(text + suffix)

        want_source = self.md_mode == "source"
        if self.md_source_btn.get_active() != want_source:
            (self.md_source_btn if want_source else self.md_rendered_btn).set_active(True)
        self.md_view_stack.set_visible_child_name(self.md_mode)
        self.preview_stack.set_visible_child_name("markdown")
        return False

    def _prepare_and_apply_text_preview(self, req_id, path, mime, text, truncated, base_rows):
        if is_markdown_file(mime, path):
            self._apply_markdown_preview(req_id, path, mime, text, truncated, base_rows)
            return
        highlight = True
        csv_delim = is_csv_file(mime, path)
        if csv_delim is not None:
            formatted, csv_trunc = _format_csv_preview_ex(
                text, delimiter=(csv_delim or None)
            )
            text = formatted
            truncated = truncated or csv_trunc
            highlight = False
        elif is_json_file(mime, path) and not truncated:
            formatted, json_trunc = _format_json_preview_ex(
                text, max_chars=TEXT_PREVIEW_MAX_BYTES
            )
            lines = formatted.splitlines()
            if len(lines) > TEXT_PREVIEW_MAX_LINES:
                formatted = "\n".join(lines[:TEXT_PREVIEW_MAX_LINES])
                json_trunc = True
            text = formatted
            truncated = truncated or json_trunc
        self._apply_text_preview(
            req_id, path, mime, text, truncated, base_rows, highlight=highlight
        )

    def _load_text_idle(self, req_id, path, mime, base_rows):
        self.work_idle_source = 0
        if self.destroyed or req_id != self.req_id:
            return False
        text, truncated = read_text_snippet(path)
        if text is not None:
            self._prepare_and_apply_text_preview(
                req_id, path, mime, text, truncated, base_rows
            )
        return False

    def _has_pdf_viewer(self):
        return (
            (PapersDocument is not None and PapersView is not None)
            or (Poppler is not None and cairo is not None)
        )

    def _load_office_idle(self, req_id, path, uri, mime, mtime, size, base_rows):
        self.work_idle_source = 0
        if self.destroyed or req_id != self.req_id:
            return False
        info = inspect_office_file(path)
        self._handle_office_preview(
            req_id=req_id,
            local_path=path,
            raw_bytes=None,
            filename=path,
            uri=uri,
            mime=mime,
            mtime=mtime,
            size=size,
            base_rows=base_rows,
            info=info,
            is_remote=False,
        )
        return False

    def _load_remote_office(self, req_id, gfile, name_or_path, mime, base_rows):
        self.work_idle_source = 0
        if self.destroyed or req_id != self.req_id:
            return False
        cancellable = self._new_remote_cancellable()

        def _on_loaded(gf, res, _data=None):
            if self.remote_cancellable is cancellable:
                self.remote_cancellable = None
            try:
                gbytes, _etag = gf.load_bytes_finish(res)
            except GLib.Error as e:
                if not e.matches(Gio.io_error_quark(), Gio.IOErrorEnum.CANCELLED):
                    log("remote office load errore:", repr(e))
                return
            except Exception as e:
                log("remote office load errore:", repr(e))
                return
            if self.destroyed or req_id != self.req_id or gbytes is None:
                return
            raw = gbytes.get_data() or b""
            info = inspect_office_bytes(raw, filename=name_or_path)
            self._handle_office_preview(
                req_id=req_id,
                local_path=None,
                raw_bytes=raw,
                filename=name_or_path,
                uri=gf.get_uri(),
                mime=mime,
                mtime=None,
                size=len(raw),
                base_rows=base_rows,
                info=info,
                is_remote=True,
            )

        try:
            gfile.load_bytes_async(cancellable, _on_loaded, None)
        except Exception as e:
            log("remote office schedule errore:", repr(e))
        return False

    def _show_office_embedded_or_cached_thumb(self, info, uri, mime, mtime, is_remote):
        if info and info.get("thumbnail_bytes"):
            tex, _w, _h = load_image_texture_from_bytes(GLib.Bytes.new(info["thumbnail_bytes"]))
            if tex is not None:
                self.picture.set_paintable(tex)
                self.preview_stack.set_visible_child_name("image")
                return True
        if not is_remote:
            tex = self._lookup_gnome_thumbnail(uri, mime, mtime, generate=False)
            if tex is not None:
                self.picture.set_paintable(tex)
                self.preview_stack.set_visible_child_name("image")
                return True
        return False

    def _handle_office_preview(
        self,
        req_id,
        local_path,
        raw_bytes,
        filename,
        uri,
        mime,
        mtime,
        size,
        base_rows,
        info,
        is_remote,
    ):
        if self.destroyed or req_id != self.req_id:
            return
        merged_rows = _merge_meta_rows(office_metadata_rows(info), base_rows)
        if merged_rows != base_rows:
            self._set_meta_rows(merged_rows)

        want_pdf = bool(
            self.manager.config.get("office_pdf_previews", DEFAULT_OFFICE_PDF_PREVIEWS)
        )
        within_local_cap = is_remote or (not size) or (size <= OFFICE_LOCAL_MAX_BYTES)
        lo_bin = (
            find_libreoffice_binary()
            if (want_pdf and within_local_cap and self._has_pdf_viewer())
            else None
        )

        if lo_bin:
            cache_name = (
                office_remote_cache_key(raw_bytes)
                if is_remote
                else office_cache_key(local_path, mtime, size)
            )
            cache_pdf = os.path.join(OFFICE_CACHE_DIR, cache_name)
            try:
                if os.path.isfile(cache_pdf) and os.path.getsize(cache_pdf) > 0:
                    try:
                        os.utime(cache_pdf, None)
                    except OSError:
                        pass
                    self._open_office_pdf(req_id, cache_pdf, merged_rows)
                    return
            except OSError:
                pass

            self._show_office_embedded_or_cached_thumb(info, uri, mime, mtime, is_remote)
            self._set_office_rendering(True)
            self._schedule_office_pdf_conversion(
                req_id=req_id,
                lo_bin=lo_bin,
                local_path=local_path,
                raw_bytes=raw_bytes,
                filename=filename,
                mime=mime,
                cache_pdf=cache_pdf,
                merged_rows=merged_rows,
                info=info,
                uri=uri,
                mtime=mtime,
                is_remote=is_remote,
            )
            return

        self._apply_office_fallback(
            req_id, info, filename, merged_rows, uri, mime, mtime, is_remote
        )

    def _open_office_pdf(self, req_id, pdf_path, merged_rows):
        if self.destroyed or req_id != self.req_id:
            return
        self._set_office_rendering(False)
        pdf_uri = Gio.File.new_for_path(pdf_path).get_uri()
        if PapersDocument is not None and PapersView is not None:
            self._load_papers_pdf(req_id, pdf_uri, merged_rows, None, False)
        elif Poppler is not None and cairo is not None:
            self._load_pdf_idle(req_id, pdf_uri, merged_rows)

    def _apply_office_fallback(
        self, req_id, info, filename, merged_rows, uri, mime, mtime, is_remote
    ):
        if self.destroyed or req_id != self.req_id:
            return
        self._set_office_rendering(False)
        if info and info.get("text"):
            self._apply_text_preview(
                req_id,
                filename,
                "text/plain",
                info["text"],
                bool(info.get("truncated")),
                merged_rows,
                highlight=False,
                wrap=(not bool(info.get("is_table"))),
            )
            return
        if self._show_office_embedded_or_cached_thumb(info, uri, mime, mtime, is_remote):
            return
        if not is_remote:
            tex = self._lookup_gnome_thumbnail(uri, mime, mtime, generate=True)
            if tex is not None:
                self._apply_thumbnail_only(req_id, tex)

    def _schedule_office_pdf_conversion(
        self,
        req_id,
        lo_bin,
        local_path,
        raw_bytes,
        filename,
        mime,
        cache_pdf,
        merged_rows,
        info,
        uri,
        mtime,
        is_remote,
    ):
        def _begin():
            self.office_delay_source = 0
            if self.destroyed or req_id != self.req_id:
                return False
            self._start_office_pdf_conversion(
                req_id=req_id,
                lo_bin=lo_bin,
                local_path=local_path,
                raw_bytes=raw_bytes,
                filename=filename,
                mime=mime,
                cache_pdf=cache_pdf,
                merged_rows=merged_rows,
                info=info,
                uri=uri,
                mtime=mtime,
                is_remote=is_remote,
            )
            return False

        self.office_delay_source = GLib.timeout_add(OFFICE_CONVERT_DELAY_MS, _begin)

    def _start_office_pdf_conversion(
        self,
        req_id,
        lo_bin,
        local_path,
        raw_bytes,
        filename,
        mime,
        cache_pdf,
        merged_rows,
        info,
        uri,
        mtime,
        is_remote,
    ):
        if self.destroyed or req_id != self.req_id:
            return
        work_dir = None
        try:
            cache_dir = os.path.dirname(cache_pdf)
            os.makedirs(cache_dir, exist_ok=True)
            work_dir = tempfile.mkdtemp(prefix=".tmp-", dir=cache_dir)
            profile_dir = os.path.join(work_dir, "profile")
            out_dir = os.path.join(work_dir, "out")
            os.makedirs(profile_dir, exist_ok=True)
            os.makedirs(out_dir, exist_ok=True)

            input_path = local_path
            if is_remote or not input_path:
                base = os.path.basename(filename or "document")
                stem, ext = os.path.splitext(base)
                if not ext or ext.lower() not in OFFICE_EXTENSIONS:
                    ext = OFFICE_MIME_TO_EXT.get((mime or "").lower(), ".docx")
                safe_stem = re.sub(r"[^A-Za-z0-9._-]", "_", stem)[:64] or "document"
                input_path = os.path.join(work_dir, f"{safe_stem}{ext}")
                with open(input_path, "wb") as f:
                    f.write(raw_bytes or b"")

            profile_uri = Gio.File.new_for_path(profile_dir).get_uri()
            argv = [
                lo_bin,
                "--headless",
                "--invisible",
                "--nocrashreport",
                "--nodefault",
                "--nofirststartwizard",
                "--nologo",
                "--norestore",
                "--nolockcheck",
                f"-env:UserInstallation={profile_uri}",
                "--convert-to",
                "pdf",
                "--outdir",
                out_dir,
                input_path,
            ]
            cancellable = Gio.Cancellable()
            proc = Gio.Subprocess.new(
                argv,
                Gio.SubprocessFlags.STDOUT_SILENCE | Gio.SubprocessFlags.STDERR_SILENCE,
            )
            self.office_work_dir = work_dir
            self.office_cancellable = cancellable
            self.office_proc = proc
        except Exception as e:
            log("office conversion spawn errore:", repr(e))
            if work_dir:
                shutil.rmtree(work_dir, ignore_errors=True)
            self._apply_office_fallback(
                req_id, info, filename, merged_rows, uri, mime, mtime, is_remote
            )
            return

        def _cleanup_work_dir():
            if self.office_work_dir == work_dir:
                self.office_work_dir = None
            shutil.rmtree(work_dir, ignore_errors=True)

        def _on_timeout():
            self.office_timeout_source = 0
            if self.office_proc is proc:
                log("office conversion timeout per", filename)
                try:
                    proc.force_exit()
                except Exception:
                    pass
                try:
                    cancellable.cancel()
                except Exception:
                    pass
            return False

        self.office_timeout_source = GLib.timeout_add_seconds(
            OFFICE_CONVERT_TIMEOUT_S, _on_timeout
        )

        def _on_done(p, res, _data=None):
            if self.office_timeout_source:
                GLib.source_remove(self.office_timeout_source)
                self.office_timeout_source = 0
            if self.office_proc is p:
                self.office_proc = None
            if self.office_cancellable is cancellable:
                self.office_cancellable = None

            ok = False
            try:
                ok = bool(p.wait_check_finish(res))
            except GLib.Error as e:
                if not e.matches(Gio.io_error_quark(), Gio.IOErrorEnum.CANCELLED):
                    log("office conversion fallita per", filename, repr(e))
            except Exception as e:
                log("office conversion fallita per", filename, repr(e))

            if self.destroyed or req_id != self.req_id:
                _cleanup_work_dir()
                return

            produced = None
            if ok and os.path.isdir(out_dir):
                expected = os.path.splitext(os.path.basename(input_path))[0] + ".pdf"
                cand = os.path.join(out_dir, expected)
                if os.path.isfile(cand) and os.path.getsize(cand) > 0:
                    produced = cand
                else:
                    try:
                        for entry in os.scandir(out_dir):
                            if entry.is_file() and entry.name.lower().endswith(".pdf") and entry.stat().st_size > 0:
                                produced = entry.path
                                break
                    except OSError:
                        pass

            if produced:
                try:
                    os.replace(produced, cache_pdf)
                    _cleanup_work_dir()
                    prune_office_cache(os.path.dirname(cache_pdf))
                    self._open_office_pdf(req_id, cache_pdf, merged_rows)
                    return
                except OSError as e:
                    log("office cache replace errore:", repr(e))

            _cleanup_work_dir()
            self._apply_office_fallback(
                req_id, info, filename, merged_rows, uri, mime, mtime, is_remote
            )

        try:
            proc.wait_check_async(cancellable, _on_done, None)
        except Exception as e:
            log("office wait_check_async errore:", repr(e))
            if self.office_timeout_source:
                GLib.source_remove(self.office_timeout_source)
                self.office_timeout_source = 0
            self.office_proc = None
            self.office_cancellable = None
            _cleanup_work_dir()
            self._apply_office_fallback(
                req_id, info, filename, merged_rows, uri, mime, mtime, is_remote
            )

    def _apply_text_preview(
        self, req_id, path, mime, text, truncated, base_rows, highlight=True, wrap=False
    ):
        if self.destroyed or req_id != self.req_id:
            return False
        if GtkSource is not None:
            if highlight:
                lm = GtkSource.LanguageManager.get_default()
                lang = lm.guess_language(path, mime or None)
                self.source_buffer.set_language(lang)
            else:
                self.source_buffer.set_language(None)
            self.apply_theme()
        self.source_view.set_wrap_mode(
            Gtk.WrapMode.WORD_CHAR if wrap else Gtk.WrapMode.NONE
        )
        suffix = _("truncated_note") if truncated else ""
        self.source_buffer.set_text(text + suffix)
        self.preview_stack.set_visible_child_name("text")
        return False

    def _load_media_idle(self, req_id, uri, _path, mime, mtime, base_rows):
        self.work_idle_source = 0
        if self.destroyed or req_id != self.req_id:
            return False
        tex = self._lookup_gnome_thumbnail(uri, mime, mtime)
        meta = discover_media_info(uri)
        self._apply_media_preview(req_id, tex, meta, base_rows)
        return False

    def _apply_media_preview(self, req_id, tex, meta, base_rows):
        if self.destroyed or req_id != self.req_id:
            return False
        if tex is not None:
            self.picture.set_paintable(tex)
            self.preview_stack.set_visible_child_name("image")
        extra = []
        if meta.get("duration") is not None:
            extra.append((_("meta_duration"), format_duration(meta["duration"])))
        if meta.get("resolution"):
            extra.append((_("meta_resolution"), meta["resolution"]))
        if meta.get("video_codec"):
            extra.append((_("meta_video"), meta["video_codec"]))
        if meta.get("audio_codec"):
            extra.append((_("meta_audio"), meta["audio_codec"]))
        if extra:
            self._set_meta_rows(extra + base_rows)
        return False

    def _load_thumbnail_idle(self, req_id, uri, mime, mtime, generate=True):
        self.work_idle_source = 0
        if self.destroyed or req_id != self.req_id:
            return False
        tex = self._lookup_gnome_thumbnail(uri, mime, mtime, generate=generate)
        if tex is not None:
            self._apply_thumbnail_only(req_id, tex)
        return False

    def _apply_thumbnail_only(self, req_id, tex):
        if self.destroyed or req_id != self.req_id:
            return False
        self.picture.set_paintable(tex)
        self.preview_stack.set_visible_child_name("image")
        return False

    def _lookup_gnome_thumbnail(self, uri, mime, mtime, generate=True):
        if GnomeDesktop is None or not uri or not mtime:
            return None
        try:
            tf = self.manager.thumbnail_factory
            if tf is None:
                return None
            thumb_path = tf.lookup(uri, int(mtime))
            if thumb_path and os.path.isfile(thumb_path):
                return Gdk.Texture.new_from_filename(thumb_path)
            if generate and mime and tf.can_thumbnail(uri, mime, int(mtime)):
                pixbuf = tf.generate_thumbnail(uri, mime)
                if pixbuf is not None:
                    tf.save_thumbnail(pixbuf, uri, int(mtime))
                    return Gdk.Texture.new_for_pixbuf(pixbuf)
        except Exception as e:
            log("thumbnail errore:", repr(e))
        return None

    # azioni pulsanti

    def on_open_clicked(self, _btn):
        if self.current_gfile is None:
            return
        try:
            Gio.AppInfo.launch_default_for_uri(self.current_gfile.get_uri(), None)
        except Exception as e:
            log("errore apertura file:", repr(e))

    def on_copy_path_clicked(self, _btn):
        if self.current_gfile is None:
            return
        text = self.current_gfile.get_path() or self.current_gfile.get_uri()
        display = Gdk.Display.get_default()
        if display is not None:
            display.get_clipboard().set(text)
            self.copy_path_btn.set_label(_("copied"))
            GLib.timeout_add(1200, self._reset_copy_label)

    def _reset_copy_label(self):
        if not self.destroyed:
            self.copy_path_btn.set_label(_("copy_path"))
        return False

    # cleanup

    def cleanup(self):
        if self.destroyed:
            return
        self.destroyed = True
        self._cancel_work()
        if self.debounce_source:
            GLib.source_remove(self.debounce_source)
            self.debounce_source = 0
        self._unbind_model()
        if self.paned is not None and self.paned_pos_handler:
            try:
                self.paned.disconnect(self.paned_pos_handler)
            except Exception:
                pass
            self.paned_pos_handler = 0
        win = self.win
        self.win = None
        self.tab_view = None
        self.paned = None
        self._clear_papers_view()
        self.current_pdf_doc = None
        self.current_pdf_page_count = 0
        if win is not None:
            self.manager.forget_window(win)


# --- gestore globale ------------------------------------------------------------------


class PreviewPanelManager:
    def __init__(self):
        self.config = load_config()
        self.windows = {}
        self.app = None
        self.css_installed = False
        self.save_width_source = 0
        self.thumbnail_factory = (
            GnomeDesktop.DesktopThumbnailFactory.new(GnomeDesktop.DesktopThumbnailSize.LARGE)
            if GnomeDesktop is not None
            else None
        )

        self.style_manager = Adw.StyleManager.get_default()
        self.style_manager.connect("notify::dark", lambda *_: self.on_theme_changed())

        GLib.idle_add(self.attach_to_app)

    def install_css(self):
        if self.css_installed:
            return
        display = Gdk.Display.get_default()
        if display is None:
            return
        provider = Gtk.CssProvider()
        provider.load_from_string(PANEL_CSS)
        Gtk.StyleContext.add_provider_for_display(
            display,
            provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )
        self.css_installed = True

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

    def attach_window(self, win):
        try:
            if type_name(win) != "NautilusWindow":
                return
            key = hash(win)
            if key in self.windows:
                return
            anchors = find_preview_anchors(win)
            if anchors is None:
                return
            self.windows[key] = WindowPreviewPanel(self, win, anchors)
        except Exception as e:
            log("errore attach_window:", repr(e))

    def on_window_removed(self, _app, win):
        wp = self.windows.get(hash(win))
        if wp is not None:
            wp.cleanup()

    def forget_window(self, win):
        self.windows.pop(hash(win), None)

    def set_visible_config(self, visible):
        visible = bool(visible)
        if self.config.get("visible") != visible:
            self.config["visible"] = visible
            save_config(self.config)

    def set_remote_previews_config(self, enabled=None, max_mb=None):
        changed = False
        if enabled is not None:
            val = bool(enabled)
            if self.config.get("remote_previews", DEFAULT_REMOTE_PREVIEWS) != val:
                self.config["remote_previews"] = val
                changed = True
        if max_mb is not None:
            val = max(1, min(500, int(max_mb)))
            if self.config.get("remote_preview_max_mb", DEFAULT_REMOTE_MAX_MB) != val:
                self.config["remote_preview_max_mb"] = val
                changed = True
        if changed:
            save_config(self.config)
            for wp in list(self.windows.values()):
                wp.update_options_ui()
                wp.refresh_if_remote()

    def set_office_pdf_previews_config(self, enabled):
        val = bool(enabled)
        if self.config.get("office_pdf_previews", DEFAULT_OFFICE_PDF_PREVIEWS) != val:
            self.config["office_pdf_previews"] = val
            save_config(self.config)
            for wp in list(self.windows.values()):
                wp.update_options_ui()
                wp.refresh_if_office()

    def add_auto_folder(self, path):
        nf = norm_folder(path)
        if not nf:
            return
        folders = list(self.config.get("auto_folders") or [])
        if nf not in folders:
            folders.append(nf)
        self.config["auto_folders"] = folders
        self.config["visible"] = False
        save_config(self.config)
        for wp in list(self.windows.values()):
            wp.update_pin_ui()

    def remove_auto_folder(self, path):
        nf = norm_folder(path)
        folders = [f for f in (self.config.get("auto_folders") or []) if norm_folder(f) != nf]
        self.config["auto_folders"] = folders
        save_config(self.config)
        for wp in list(self.windows.values()):
            wp.update_pin_ui()

    def active_window_panel(self):
        if self.app is None:
            return None
        win = self.app.get_active_window()
        if win is None:
            return None
        return self.windows.get(hash(win))

    def toggle_active(self):
        wp = self.active_window_panel()
        if wp is not None:
            wp.toggle()

    def schedule_width_save(self, new_width):
        self.config["width"] = max(MIN_PANEL_WIDTH, min(MAX_PANEL_WIDTH, int(new_width)))
        if self.save_width_source:
            GLib.source_remove(self.save_width_source)
        self.save_width_source = GLib.timeout_add(400, self._flush_width_save)

    def _flush_width_save(self):
        self.save_width_source = 0
        save_config(self.config)
        return False

    def on_theme_changed(self):
        for wp in list(self.windows.values()):
            try:
                wp.apply_theme()
            except Exception:
                pass


_manager = None


def manager():
    global _manager
    if _manager is None:
        _manager = PreviewPanelManager()
    return _manager


class NautilusPreviewPanelExtension(GObject.GObject, Nautilus.MenuProvider):
    def __init__(self):
        super().__init__()
        manager()

    def get_background_items(self, _current_folder):
        return []

    def get_file_items(self, _files):
        return []
