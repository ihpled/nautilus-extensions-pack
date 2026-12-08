# Nautilus Bulk Rename — finestra GTK4/Adwaita dedicata per rinomina massiva avanzata
# (stile Thunar Bulk Rename / Windows PowerRename).
#
# Funzionalità:
# - 100% API ufficiale `Nautilus 4.1` (`MenuProvider`), voce nel menu contestuale su 2+ file;
# - trova e sostituisci con supporto espressioni regolari (regex + backreference `\1`),
#   maiuscole/minuscole e sostituzione singola o globale;
# - prefisso, suffisso, numerazione automatica (inizio, passo, zeri iniziali, separatore)
#   e token dinamici (`{n}`, `{n:03d}`, `{name}`, `{ext}`, `{parent}`, `{mtime}`, `{exif}`);
# - inserimento date EXIF (con fallback a `mtime` o solo EXIF/mtime) lette in background
#   tramite `GExiv2`, `Pillow` o parser JPEG/EXIF puro in Python (zero dipendenze obbligatorie);
# - conversione maiuscole/minuscole (minuscolo, MAIUSCOLO, Titolo, Frase, snake_case,
#   kebab-case), case dell'estensione e pulizia spazi;
# - anteprima live prima/dopo con ordinamento naturale, selezione/esclusione per singolo file,
#   rilevamento conflitti/nomi invalidi ed esecuzione sicura a due fasi (gestisce catene/cicli
#   come `a -> b, b -> a` e rinomine solo maiuscole/minuscole) con rollback in caso di errore.

import datetime
import os
import re
import struct
import sys
import threading
import uuid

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

DEBUG = bool(os.environ.get("NBR_DEBUG"))

COMPOUND_EXTENSIONS = (
    ".tar.gz",
    ".tar.bz2",
    ".tar.xz",
    ".tar.zst",
    ".tar.lz4",
    ".tar.lz",
)

EXIF_EXTENSIONS = frozenset(
    {
        ".jpg",
        ".jpeg",
        ".tif",
        ".tiff",
        ".png",
        ".webp",
        ".heic",
        ".heif",
        ".avif",
        ".dng",
        ".cr2",
        ".cr3",
        ".nef",
        ".arw",
        ".orf",
        ".rw2",
        ".raf",
        ".pef",
        ".srw",
    }
)

DATE_FORMAT_PRESETS = (
    ("%Y-%m-%d", "YYYY-MM-DD (2026-12-08)"),
    ("%Y%m%d", "YYYYMMDD (20261208)"),
    ("%Y-%m-%d_%H-%M-%S", "YYYY-MM-DD_HH-MM-SS"),
    ("%Y%m%d_%H%M%S", "YYYYMMDD_HHMMSS"),
    ("%d-%m-%Y", "DD-MM-YYYY (08-12-2026)"),
    ("%Y", "YYYY (2026)"),
)

REMOTE_FS_PREFIXES = ("fuse", "autofs", "nfs", "cifs", "smb", "sshfs", "davfs", "9p")

DIALOG_CSS = """
.nbr-controls {
    padding: 12px 14px;
}
.nbr-preview-toolbar {
    padding: 8px 12px;
    border-bottom: 1px solid alpha(currentColor, 0.10);
}
.nbr-preview-banner {
    padding: 6px 12px;
    border-top: 1px solid alpha(currentColor, 0.10);
    font-size: 0.9em;
}
.nbr-name-changed {
    color: var(--accent-color, #3584e4);
    font-weight: 600;
}
.nbr-name-error {
    color: var(--error-color, #e01b24);
    font-weight: 600;
}
.nbr-name-unchanged {
    opacity: 0.65;
}
.nbr-arrow {
    opacity: 0.55;
}
.nbr-toggle-code {
    font-family: monospace;
    font-weight: 600;
    font-size: 0.85em;
}
.nbr-error-hint {
    color: var(--error-color, #e01b24);
    font-size: 0.85em;
}
.nbr-token-help {
    font-family: monospace;
    font-size: 0.85em;
}
"""

TRANSLATIONS = {
    "en": {
        "menu_label": "Bulk Rename…",
        "menu_tip": "Rename multiple items using regex, counters, case, and dates",
        "window_title": "Bulk Rename",
        "subtitle_summary": "{total} items · {changed} to rename",
        "subtitle_conflicts": "{total} items · {conflicts} conflict(s)",
        "btn_cancel": "Cancel",
        "btn_reset": "Reset",
        "btn_rename": "Rename",
        "btn_rename_n": "Rename ({n})",
        "group_scope": "Target",
        "scope_row": "Apply to",
        "scope_name": "Name only (keep extension)",
        "scope_ext": "Extension only",
        "scope_full": "Full filename",
        "group_replace": "Find & Replace",
        "find_label": "Find",
        "replace_label": "Replace with",
        "regex_tip": "Regular expression",
        "case_tip": "Case sensitive",
        "first_only_row": "Replace first match only",
        "group_insert": "Prefix, Suffix & Numbering",
        "prefix_label": "Prefix",
        "suffix_label": "Suffix",
        "num_mode_row": "Numbering",
        "num_none": "None",
        "num_suffix": "Append number (name_01)",
        "num_prefix": "Prepend number (01_name)",
        "num_replace": "Replace name (01)",
        "num_start": "Start",
        "num_step": "Step",
        "num_pad": "Digits",
        "num_sep": "Separator",
        "group_date": "Date (EXIF / Created / Modified)",
        "date_mode_row": "Insert date",
        "date_none": "None",
        "date_prefix": "Prepend date",
        "date_suffix": "Append date",
        "date_source_row": "Date source",
        "date_src_exif_mtime": "EXIF Date Taken (fallback Modified)",
        "date_src_exif_only": "EXIF Date Taken only",
        "date_src_created_mtime": "File Created (fallback Modified)",
        "date_src_created_only": "File Created only",
        "date_src_mtime": "File Modified (mtime)",
        "date_format_row": "Format",
        "date_custom_label": "Custom format (strftime)",
        "group_case": "Case & Cleanup",
        "case_mode_row": "Letter case",
        "case_none": "Unchanged",
        "case_lower": "lowercase",
        "case_upper": "UPPERCASE",
        "case_title": "Title Case",
        "case_sentence": "Sentence case",
        "case_snake": "snake_case",
        "case_kebab": "kebab-case",
        "ext_case_row": "Extension case",
        "trim_row": "Trim & collapse spaces",
        "col_orig": "Original Name",
        "col_new": "New Name",
        "sort_label": "Sort:",
        "sort_name_asc": "Name (A–Z)",
        "sort_name_desc": "Name (Z–A)",
        "sort_mtime_asc": "Modified (Oldest)",
        "sort_mtime_desc": "Modified (Newest)",
        "sort_created_asc": "Created (Oldest)",
        "sort_created_desc": "Created (Newest)",
        "sort_exif_asc": "EXIF Date (Oldest)",
        "sort_size_asc": "Size (Smallest)",
        "tokens_tip": "Template tokens help",
        "tokens_help": (
            "Available tokens in Replace, Prefix, and Suffix:\n"
            "  {n}              Counter (e.g. 01)\n"
            "  {n:03d}          Counter with custom padding\n"
            "  {name}           Original name without extension\n"
            "  {ext}            Original extension without dot\n"
            "  {parent}         Parent folder name\n"
            "  {created}        Created date (fallback to modified)\n"
            "  {created:%Y%m%d} Created date (custom format)\n"
            "  {mtime}          Modified date (selected format)\n"
            "  {mtime:%Y%m%d}   Modified date (custom format)\n"
            "  {exif}           EXIF date (fallback to modified)\n"
            "  {exif:%Y-%m}     EXIF date (custom format)\n"
            "  \\1, \\2           Regex capture groups (in Replace)"
        ),
        "err_empty": "Filename cannot be empty",
        "err_invalid_chars": "Filename contains invalid characters",
        "err_dot_name": "Reserved filename (“.” or “..”)",
        "err_duplicate": "Duplicate target filename in batch",
        "err_exists": "A file with this name already exists",
        "err_regex": "Invalid regex: {error}",
        "banner_ready": "{changed} of {total} items will be renamed",
        "banner_none": "No changes yet — configure rules on the left",
        "banner_conflicts": "{conflicts} conflict(s) must be resolved before renaming",
        "banner_exif_loading": "Reading EXIF metadata…",
        "rename_error_title": "Some items could not be renamed",
        "rename_error_body": "Changes were rolled back to keep files consistent.\n\n{details}",
        "btn_close": "Close",
    },
    "it": {
        "menu_label": "Rinomina massiva…",
        "menu_tip": "Rinomina più elementi con regex, contatori, maiuscole e date",
        "window_title": "Rinomina massiva",
        "subtitle_summary": "{total} elementi · {changed} da rinominare",
        "subtitle_conflicts": "{total} elementi · {conflicts} conflitti",
        "btn_cancel": "Annulla",
        "btn_reset": "Ripristina",
        "btn_rename": "Rinomina",
        "btn_rename_n": "Rinomina ({n})",
        "group_scope": "Ambito",
        "scope_row": "Applica a",
        "scope_name": "Solo nome (mantieni estensione)",
        "scope_ext": "Solo estensione",
        "scope_full": "Nome completo",
        "group_replace": "Trova e sostituisci",
        "find_label": "Trova",
        "replace_label": "Sostituisci con",
        "regex_tip": "Espressione regolare (regex)",
        "case_tip": "Distingui maiuscole/minuscole",
        "first_only_row": "Sostituisci solo la prima occorrenza",
        "group_insert": "Prefisso, suffisso e numerazione",
        "prefix_label": "Prefisso",
        "suffix_label": "Suffisso",
        "num_mode_row": "Numerazione",
        "num_none": "Nessuna",
        "num_suffix": "Aggiungi alla fine (nome_01)",
        "num_prefix": "Aggiungi all'inizio (01_nome)",
        "num_replace": "Sostituisci nome (01)",
        "num_start": "Inizio",
        "num_step": "Passo",
        "num_pad": "Cifre",
        "num_sep": "Separatore",
        "group_date": "Data (EXIF / Creazione / Modifica)",
        "date_mode_row": "Inserisci data",
        "date_none": "Nessuna",
        "date_prefix": "All'inizio del nome",
        "date_suffix": "Alla fine del nome",
        "date_source_row": "Sorgente data",
        "date_src_exif_mtime": "Data scatto EXIF (fallback Modifica)",
        "date_src_exif_only": "Solo data scatto EXIF",
        "date_src_created_mtime": "Data creazione (fallback Modifica)",
        "date_src_created_only": "Solo data creazione",
        "date_src_mtime": "Data modifica file (mtime)",
        "date_format_row": "Formato",
        "date_custom_label": "Formato personalizzato (strftime)",
        "group_case": "Maiuscole e pulizia",
        "case_mode_row": "Maiuscole/minuscole",
        "case_none": "Invariato",
        "case_lower": "minuscolo",
        "case_upper": "MAIUSCOLO",
        "case_title": "Iniziali Maiuscole",
        "case_sentence": "Prima lettera maiuscola",
        "case_snake": "snake_case",
        "case_kebab": "kebab-case",
        "ext_case_row": "Estensione",
        "trim_row": "Rimuovi spazi superflui",
        "col_orig": "Nome attuale",
        "col_new": "Nuovo nome",
        "sort_label": "Ordina:",
        "sort_name_asc": "Nome (A–Z)",
        "sort_name_desc": "Nome (Z–A)",
        "sort_mtime_asc": "Modifica (più vecchi)",
        "sort_mtime_desc": "Modifica (più recenti)",
        "sort_created_asc": "Creazione (più vecchi)",
        "sort_created_desc": "Creazione (più recenti)",
        "sort_exif_asc": "Data EXIF (più vecchi)",
        "sort_size_asc": "Dimensione (crescente)",
        "tokens_tip": "Guida ai segnaposto (token)",
        "tokens_help": (
            "Segnaposto usabili in Sostituisci, Prefisso e Suffisso:\n"
            "  {n}              Contatore (es. 01)\n"
            "  {n:03d}          Contatore con cifre personalizzate\n"
            "  {name}           Nome originale senza estensione\n"
            "  {ext}            Estensione originale senza punto\n"
            "  {parent}         Nome della cartella padre\n"
            "  {created}        Data creazione (fallback a modifica)\n"
            "  {created:%Y%m%d} Data creazione (formato libero)\n"
            "  {mtime}          Data modifica (formato selezionato)\n"
            "  {mtime:%Y%m%d}   Data modifica (formato libero)\n"
            "  {exif}           Data EXIF (fallback a modifica)\n"
            "  {exif:%Y-%m}     Data EXIF (formato libero)\n"
            "  \\1, \\2           Gruppi catturati regex (in Sostituisci)"
        ),
        "err_empty": "Il nome file non può essere vuoto",
        "err_invalid_chars": "Il nome contiene caratteri non validi",
        "err_dot_name": "Nome riservato («.» o «..»)",
        "err_duplicate": "Nome di destinazione duplicato nel batch",
        "err_exists": "Esiste già un file con questo nome",
        "err_regex": "Regex non valida: {error}",
        "banner_ready": "{changed} elementi su {total} verranno rinominati",
        "banner_none": "Nessuna modifica — imposta le regole a sinistra",
        "banner_conflicts": "Risolvi {conflicts} conflitti prima di rinominare",
        "banner_exif_loading": "Lettura metadati EXIF…",
        "rename_error_title": "Impossibile rinominare alcuni elementi",
        "rename_error_body": "Le modifiche sono state annullate per mantenere i file coerenti.\n\n{details}",
        "btn_close": "Chiudi",
    },
    "fr": {
        "menu_label": "Renommage par lot…",
        "menu_tip": "Renommer plusieurs éléments avec regex, compteurs, casse et dates",
        "window_title": "Renommage par lot",
        "subtitle_summary": "{total} éléments · {changed} à renommer",
        "subtitle_conflicts": "{total} éléments · {conflicts} conflit(s)",
        "btn_cancel": "Annuler",
        "btn_reset": "Réinitialiser",
        "btn_rename": "Renommer",
        "btn_rename_n": "Renommer ({n})",
        "group_scope": "Cible",
        "scope_row": "Appliquer à",
        "scope_name": "Nom uniquement (garder l’extension)",
        "scope_ext": "Extension uniquement",
        "scope_full": "Nom complet",
        "group_replace": "Rechercher et remplacer",
        "find_label": "Rechercher",
        "replace_label": "Remplacer par",
        "regex_tip": "Expression régulière",
        "case_tip": "Respecter la casse",
        "first_only_row": "Remplacer uniquement la première occurrence",
        "group_insert": "Préfixe, suffixe et numérotation",
        "prefix_label": "Préfixe",
        "suffix_label": "Suffixe",
        "num_mode_row": "Numérotation",
        "num_none": "Aucune",
        "num_suffix": "Ajouter à la fin (nom_01)",
        "num_prefix": "Ajouter au début (01_nom)",
        "num_replace": "Remplacer le nom (01)",
        "num_start": "Début",
        "num_step": "Pas",
        "num_pad": "Chiffres",
        "num_sep": "Séparateur",
        "group_date": "Date (EXIF / Création / Modification)",
        "date_mode_row": "Insérer une date",
        "date_none": "Aucune",
        "date_prefix": "Au début du nom",
        "date_suffix": "À la fin du nom",
        "date_source_row": "Source de date",
        "date_src_exif_mtime": "Date EXIF (sinon Modification)",
        "date_src_exif_only": "Date EXIF uniquement",
        "date_src_created_mtime": "Date de création (sinon Modification)",
        "date_src_created_only": "Date de création uniquement",
        "date_src_mtime": "Date de modification (mtime)",
        "date_format_row": "Format",
        "date_custom_label": "Format personnalisé (strftime)",
        "group_case": "Casse et nettoyage",
        "case_mode_row": "Casse",
        "case_none": "Inchangée",
        "case_lower": "minuscules",
        "case_upper": "MAJUSCULES",
        "case_title": "Majuscule À Chaque Mot",
        "case_sentence": "Majuscule en début de phrase",
        "case_snake": "snake_case",
        "case_kebab": "kebab-case",
        "ext_case_row": "Casse de l’extension",
        "trim_row": "Nettoyer les espaces superflus",
        "col_orig": "Nom actuel",
        "col_new": "Nouveau nom",
        "sort_label": "Trier :",
        "sort_name_asc": "Nom (A–Z)",
        "sort_name_desc": "Nom (Z–A)",
        "sort_mtime_asc": "Modification (plus anciens)",
        "sort_mtime_desc": "Modification (plus récents)",
        "sort_created_asc": "Création (plus anciens)",
        "sort_created_desc": "Création (plus récents)",
        "sort_exif_asc": "Date EXIF (plus anciens)",
        "sort_size_asc": "Taille (croissante)",
        "tokens_tip": "Aide sur les variables",
        "tokens_help": (
            "Variables utilisables dans Remplacer, Préfixe et Suffixe :\n"
            "  {n}              Compteur (ex. 01)\n"
            "  {n:03d}          Compteur avec zéros personnalisés\n"
            "  {name}           Nom original sans extension\n"
            "  {ext}            Extension originale sans point\n"
            "  {parent}         Nom du dossier parent\n"
            "  {created}        Date de création (sinon modification)\n"
            "  {created:%Y%m%d} Date de création (format libre)\n"
            "  {mtime}          Date de modification\n"
            "  {mtime:%Y%m%d}   Date de modification (format libre)\n"
            "  {exif}           Date EXIF (sinon modification)\n"
            "  {exif:%Y-%m}     Date EXIF (format libre)\n"
            "  \\1, \\2           Groupes regex (dans Remplacer)"
        ),
        "err_empty": "Le nom de fichier ne peut pas être vide",
        "err_invalid_chars": "Le nom contient des caractères invalides",
        "err_dot_name": "Nom réservé (« . » ou « .. »)",
        "err_duplicate": "Nom de destination en double dans le lot",
        "err_exists": "Un fichier portant ce nom existe déjà",
        "err_regex": "Regex invalide : {error}",
        "banner_ready": "{changed} éléments sur {total} seront renommés",
        "banner_none": "Aucune modification — configurez les règles à gauche",
        "banner_conflicts": "{conflicts} conflit(s) à résoudre avant de renommer",
        "banner_exif_loading": "Lecture des métadonnées EXIF…",
        "rename_error_title": "Impossible de renommer certains éléments",
        "rename_error_body": "Les modifications ont été annulées pour préserver la cohérence.\n\n{details}",
        "btn_close": "Fermer",
    },
    "de": {
        "menu_label": "Massenumbenennung…",
        "menu_tip": "Mehrere Objekte mit Regex, Zählern, Schreibweise und Datum umbenennen",
        "window_title": "Massenumbenennung",
        "subtitle_summary": "{total} Objekte · {changed} zum Umbenennen",
        "subtitle_conflicts": "{total} Objekte · {conflicts} Konflikt(e)",
        "btn_cancel": "Abbrechen",
        "btn_reset": "Zurücksetzen",
        "btn_rename": "Umbenennen",
        "btn_rename_n": "Umbenennen ({n})",
        "group_scope": "Zielbereich",
        "scope_row": "Anwenden auf",
        "scope_name": "Nur Name (Erweiterung behalten)",
        "scope_ext": "Nur Erweiterung",
        "scope_full": "Vollständiger Dateiname",
        "group_replace": "Suchen & Ersetzen",
        "find_label": "Suchen",
        "replace_label": "Ersetzen durch",
        "regex_tip": "Regulärer Ausdruck",
        "case_tip": "Groß-/Kleinschreibung beachten",
        "first_only_row": "Nur erstes Vorkommen ersetzen",
        "group_insert": "Präfix, Suffix & Nummerierung",
        "prefix_label": "Präfix",
        "suffix_label": "Suffix",
        "num_mode_row": "Nummerierung",
        "num_none": "Keine",
        "num_suffix": "Anhängen (Name_01)",
        "num_prefix": "Voranstellen (01_Name)",
        "num_replace": "Name ersetzen (01)",
        "num_start": "Start",
        "num_step": "Schritt",
        "num_pad": "Stellen",
        "num_sep": "Trenner",
        "group_date": "Datum (EXIF / Erstellt / Geändert)",
        "date_mode_row": "Datum einfügen",
        "date_none": "Keins",
        "date_prefix": "Voranstellen",
        "date_suffix": "Anhängen",
        "date_source_row": "Datumsquelle",
        "date_src_exif_mtime": "EXIF-Aufnahmedatum (Fallback Geändert)",
        "date_src_exif_only": "Nur EXIF-Aufnahmedatum",
        "date_src_created_mtime": "Erstellungsdatum (Fallback Geändert)",
        "date_src_created_only": "Nur Erstellungsdatum",
        "date_src_mtime": "Änderungsdatum (mtime)",
        "date_format_row": "Format",
        "date_custom_label": "Benutzerdefiniertes Format (strftime)",
        "group_case": "Groß-/Kleinschreibung & Bereinigung",
        "case_mode_row": "Schreibweise",
        "case_none": "Unverändert",
        "case_lower": "kleinschreibung",
        "case_upper": "GROSSSCHREIBUNG",
        "case_title": "Jedes Wort Groß",
        "case_sentence": "Satzanfang groß",
        "case_snake": "snake_case",
        "case_kebab": "kebab-case",
        "ext_case_row": "Dateierweiterung",
        "trim_row": "Überflüssige Leerzeichen entfernen",
        "col_orig": "Aktueller Name",
        "col_new": "Neuer Name",
        "sort_label": "Sortieren:",
        "sort_name_asc": "Name (A–Z)",
        "sort_name_desc": "Name (Z–A)",
        "sort_mtime_asc": "Geändert (älteste)",
        "sort_mtime_desc": "Geändert (neueste)",
        "sort_created_asc": "Erstellt (älteste)",
        "sort_created_desc": "Erstellt (neueste)",
        "sort_exif_asc": "EXIF-Datum (älteste)",
        "sort_size_asc": "Größe (kleinste)",
        "tokens_tip": "Hilfe zu Platzhaltern",
        "tokens_help": (
            "Verfügbare Platzhalter für Ersetzen, Präfix und Suffix:\n"
            "  {n}              Zähler (z. B. 01)\n"
            "  {n:03d}          Zähler mit eigener Stellenzahl\n"
            "  {name}           Originalname ohne Erweiterung\n"
            "  {ext}            Originalerweiterung ohne Punkt\n"
            "  {parent}         Name des übergeordneten Ordners\n"
            "  {created}        Erstellungsdatum (Fallback Geändert)\n"
            "  {created:%Y%m%d} Erstellungsdatum (eigenes Format)\n"
            "  {mtime}          Änderungsdatum\n"
            "  {mtime:%Y%m%d}   Änderungsdatum (eigenes Format)\n"
            "  {exif}           EXIF-Datum (Fallback Änderungsdatum)\n"
            "  {exif:%Y-%m}     EXIF-Datum (eigenes Format)\n"
            "  \\1, \\2           Regex-Gruppen (bei Ersetzen)"
        ),
        "err_empty": "Dateiname darf nicht leer sein",
        "err_invalid_chars": "Dateiname enthält ungültige Zeichen",
        "err_dot_name": "Reservierter Name („.“ oder „..“)",
        "err_duplicate": "Doppelter Zielname im Stapel",
        "err_exists": "Eine Datei mit diesem Namen existiert bereits",
        "err_regex": "Ungültiger Regex: {error}",
        "banner_ready": "{changed} von {total} Objekten werden umbenannt",
        "banner_none": "Noch keine Änderungen — Regeln links festlegen",
        "banner_conflicts": "{conflicts} Konflikt(e) vor dem Umbenennen beheben",
        "banner_exif_loading": "EXIF-Metadaten werden gelesen…",
        "rename_error_title": "Einige Objekte konnten nicht umbenannt werden",
        "rename_error_body": "Änderungen wurden zurückgerollt, um Konsistenz zu wahren.\n\n{details}",
        "btn_close": "Schließen",
    },
    "es": {
        "menu_label": "Renombrado masivo…",
        "menu_tip": "Renombrar varios elementos con regex, contadores, mayúsculas y fechas",
        "window_title": "Renombrado masivo",
        "subtitle_summary": "{total} elementos · {changed} por renombrar",
        "subtitle_conflicts": "{total} elementos · {conflicts} conflicto(s)",
        "btn_cancel": "Cancelar",
        "btn_reset": "Restablecer",
        "btn_rename": "Renombrar",
        "btn_rename_n": "Renombrar ({n})",
        "group_scope": "Ámbito",
        "scope_row": "Aplicar a",
        "scope_name": "Solo nombre (conservar extensión)",
        "scope_ext": "Solo extensión",
        "scope_full": "Nombre completo",
        "group_replace": "Buscar y reemplazar",
        "find_label": "Buscar",
        "replace_label": "Reemplazar con",
        "regex_tip": "Expresión regular",
        "case_tip": "Distinguir mayúsculas y minúsculas",
        "first_only_row": "Reemplazar solo la primera coincidencia",
        "group_insert": "Prefijo, sufijo y numeración",
        "prefix_label": "Prefijo",
        "suffix_label": "Sufijo",
        "num_mode_row": "Numeración",
        "num_none": "Ninguna",
        "num_suffix": "Al final (nombre_01)",
        "num_prefix": "Al principio (01_nombre)",
        "num_replace": "Reemplazar nombre (01)",
        "num_start": "Inicio",
        "num_step": "Paso",
        "num_pad": "Dígitos",
        "num_sep": "Separador",
        "group_date": "Fecha (EXIF / Creación / Modificación)",
        "date_mode_row": "Insertar fecha",
        "date_none": "Ninguna",
        "date_prefix": "Al principio del nombre",
        "date_suffix": "Al final del nombre",
        "date_source_row": "Fuente de fecha",
        "date_src_exif_mtime": "Fecha EXIF (alternativa Modificación)",
        "date_src_exif_only": "Solo fecha EXIF",
        "date_src_created_mtime": "Fecha de creación (alternativa Modificación)",
        "date_src_created_only": "Solo fecha de creación",
        "date_src_mtime": "Fecha de modificación (mtime)",
        "date_format_row": "Formato",
        "date_custom_label": "Formato personalizado (strftime)",
        "group_case": "Mayúsculas y limpieza",
        "case_mode_row": "Mayúsculas/minúsculas",
        "case_none": "Sin cambios",
        "case_lower": "minúsculas",
        "case_upper": "MAYÚSCULAS",
        "case_title": "Tipo Título",
        "case_sentence": "Tipo oración",
        "case_snake": "snake_case",
        "case_kebab": "kebab-case",
        "ext_case_row": "Extensión",
        "trim_row": "Limpiar espacios sobrantes",
        "col_orig": "Nombre actual",
        "col_new": "Nuevo nombre",
        "sort_label": "Ordenar:",
        "sort_name_asc": "Nombre (A–Z)",
        "sort_name_desc": "Nombre (Z–A)",
        "sort_mtime_asc": "Modificación (más antiguos)",
        "sort_mtime_desc": "Modificación (más recientes)",
        "sort_created_asc": "Creación (más antiguos)",
        "sort_created_desc": "Creación (más recientes)",
        "sort_exif_asc": "Fecha EXIF (más antiguos)",
        "sort_size_asc": "Tamaño (menor)",
        "tokens_tip": "Ayuda de marcadores",
        "tokens_help": (
            "Marcadores disponibles en Reemplazar, Prefijo y Sufijo:\n"
            "  {n}              Contador (ej. 01)\n"
            "  {n:03d}          Contador con dígitos personalizados\n"
            "  {name}           Nombre original sin extensión\n"
            "  {ext}            Extensión original sin punto\n"
            "  {parent}         Nombre de la carpeta padre\n"
            "  {created}        Fecha de creación (alternativa modificación)\n"
            "  {created:%Y%m%d} Fecha de creación (formato libre)\n"
            "  {mtime}          Fecha de modificación\n"
            "  {mtime:%Y%m%d}   Fecha de modificación (formato libre)\n"
            "  {exif}           Fecha EXIF (alternativa modificación)\n"
            "  {exif:%Y-%m}     Fecha EXIF (formato libre)\n"
            "  \\1, \\2           Grupos regex (en Reemplazar)"
        ),
        "err_empty": "El nombre de archivo no puede estar vacío",
        "err_invalid_chars": "El nombre contiene caracteres no válidos",
        "err_dot_name": "Nombre reservado («.» o «..»)",
        "err_duplicate": "Nombre de destino duplicado en el lote",
        "err_exists": "Ya existe un archivo con este nombre",
        "err_regex": "Regex no válida: {error}",
        "banner_ready": "Se renombrarán {changed} de {total} elementos",
        "banner_none": "Sin cambios aún — configura las reglas a la izquierda",
        "banner_conflicts": "Resuelve {conflicts} conflicto(s) antes de renombrar",
        "banner_exif_loading": "Leyendo metadatos EXIF…",
        "rename_error_title": "No se pudieron renombrar algunos elementos",
        "rename_error_body": "Se revirtieron los cambios para mantener la coherencia.\n\n{details}",
        "btn_close": "Cerrar",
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
        print("[bulk-rename]", *args, file=sys.stderr, flush=True)


# --- lettura EXIF (GExiv2 -> Pillow -> parser puro JPEG/TIFF) -------------------------

_GEXIV2_MOD = None
_GEXIV2_CHECKED = False


def _get_gexiv2():
    global _GEXIV2_MOD, _GEXIV2_CHECKED
    if not _GEXIV2_CHECKED:
        _GEXIV2_CHECKED = True
        for ver in ("0.16", "0.10"):
            try:
                gi.require_version("GExiv2", ver)
                from gi.repository import GExiv2  # type: ignore

                _GEXIV2_MOD = GExiv2
                break
            except Exception:
                continue
    return _GEXIV2_MOD


def parse_exif_date_string(raw):
    """Converte una stringa EXIF (`YYYY:MM:DD HH:MM:SS`) in `datetime.datetime` o None."""
    if not raw or not isinstance(raw, str):
        return None
    s = raw.strip().split("\x00", 1)[0].strip()
    if len(s) < 10 or s.startswith("0000:00:00"):
        return None
    for fmt in ("%Y:%m:%d %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y:%m:%d", "%Y-%m-%d"):
        try:
            return datetime.datetime.strptime(s[: len(fmt) + 2].strip(), fmt)
        except ValueError:
            continue
    # Fallback regex permissivo
    m = re.match(r"^(\d{4})[:\-](\d{2})[:\-](\d{2})(?:[ T](\d{2}):(\d{2}):(\d{2}))?", s)
    if m:
        try:
            vals = [int(x) if x is not None else 0 for x in m.groups()]
            return datetime.datetime(vals[0], vals[1], vals[2], vals[3], vals[4], vals[5])
        except ValueError:
            return None
    return None


def _read_jpeg_exif_pure(path):
    """Parser leggero e privo di dipendenze per il tag DateTimeOriginal nei file JPEG."""
    try:
        with open(path, "rb") as f:
            if f.read(2) != b"\xff\xd8":
                return None
            # Scansiona i marker JPEG cercando APP1 (0xFFE1) con header "Exif\x00\x00"
            for _ in range(32):
                b = f.read(1)
                while b and b != b"\xff":
                    b = f.read(1)
                if not b:
                    return None
                marker = f.read(1)
                while marker == b"\xff":
                    marker = f.read(1)
                if not marker or marker in (b"\xd9", b"\xda"):
                    return None
                seg_len_raw = f.read(2)
                if len(seg_len_raw) < 2:
                    return None
                seg_len = struct.unpack(">H", seg_len_raw)[0]
                if seg_len < 2:
                    return None
                if marker == b"\xe1":
                    data = f.read(seg_len - 2)
                    if data.startswith(b"Exif\x00\x00"):
                        return _parse_tiff_exif_date(data[6:])
                else:
                    f.seek(seg_len - 2, os.SEEK_CUR)
    except OSError:
        return None
    return None


def _parse_tiff_exif_date(tiff):
    if len(tiff) < 8:
        return None
    if tiff[:2] == b"II":
        endian = "<"
    elif tiff[:2] == b"MM":
        endian = ">"
    else:
        return None
    if struct.unpack(endian + "H", tiff[2:4])[0] != 42:
        return None
    ifd0_off = struct.unpack(endian + "I", tiff[4:8])[0]

    def _read_ifd(offset):
        entries = {}
        if offset <= 0 or offset + 2 > len(tiff):
            return entries
        count = struct.unpack(endian + "H", tiff[offset : offset + 2])[0]
        pos = offset + 2
        for _ in range(count):
            if pos + 12 > len(tiff):
                break
            tag, typ, cnt = struct.unpack(endian + "HHI", tiff[pos : pos + 8])
            val_bytes = tiff[pos + 8 : pos + 12]
            pos += 12
            if typ == 2 and cnt > 0:  # ASCII
                if cnt <= 4:
                    raw = val_bytes[:cnt]
                else:
                    val_off = struct.unpack(endian + "I", val_bytes)[0]
                    if val_off + cnt > len(tiff):
                        continue
                    raw = tiff[val_off : val_off + cnt]
                entries[tag] = raw.decode("ascii", "ignore")
            elif typ == 4 and cnt == 1:  # LONG (es. ExifIFDPointer)
                entries[tag] = struct.unpack(endian + "I", val_bytes)[0]
        return entries

    ifd0 = _read_ifd(ifd0_off)
    exif_ptr = ifd0.get(0x8769)
    exif_ifd = _read_ifd(exif_ptr) if isinstance(exif_ptr, int) else {}

    for candidate in (
        exif_ifd.get(0x9003),  # DateTimeOriginal
        exif_ifd.get(0x9004),  # DateTimeDigitized
        ifd0.get(0x0132),  # DateTime
    ):
        dt = parse_exif_date_string(candidate)
        if dt is not None:
            return dt
    return None


def read_exif_datetime(path):
    """Legge la data di scatto EXIF di un'immagine locale (`datetime.datetime` o None)."""
    if not path or not os.path.isfile(path):
        return None
    ext = os.path.splitext(path)[1].lower()
    if ext not in EXIF_EXTENSIONS:
        return None

    # 1. GExiv2 (supporta JPEG, TIFF, PNG, WebP, HEIC, AVIF, RAW)
    gexiv2 = _get_gexiv2()
    if gexiv2 is not None:
        try:
            meta = gexiv2.Metadata()
            meta.open_path(path)
            for tag in (
                "Exif.Photo.DateTimeOriginal",
                "Exif.Photo.DateTimeDigitized",
                "Exif.Image.DateTime",
            ):
                if meta.has_tag(tag):
                    dt = parse_exif_date_string(meta.get_tag_string(tag))
                    if dt is not None:
                        return dt
        except Exception:
            pass

    # 2. Pillow (se presente)
    try:
        from PIL import Image  # type: ignore

        with Image.open(path) as img:
            exif = img.getexif()
            if exif:
                exif_ifd = exif.get_ifd(0x8769) if hasattr(exif, "get_ifd") else {}
                for candidate in (
                    exif_ifd.get(36867),  # DateTimeOriginal
                    exif_ifd.get(36868),  # DateTimeDigitized
                    exif.get(306),  # DateTime
                ):
                    dt = parse_exif_date_string(candidate)
                    if dt is not None:
                        return dt
    except Exception:
        pass

    # 3. Fallback puro Python per JPEG
    if ext in (".jpg", ".jpeg"):
        return _read_jpeg_exif_pure(path)
    return None


# --- logica pura di rinomina (testabile senza Nautilus) -------------------------------


def default_rules():
    return {
        "scope": "name",  # "name" | "ext" | "full"
        "find": "",
        "replace": "",
        "use_regex": False,
        "case_sensitive": False,
        "first_only": False,
        "prefix": "",
        "suffix": "",
        "numbering_mode": "none",  # "none" | "suffix" | "prefix" | "replace"
        "num_start": 1,
        "num_step": 1,
        "num_pad": 2,
        "num_sep": "_",
        "date_mode": "none",  # "none" | "prefix" | "suffix"
        "date_source": "exif_or_mtime",  # "exif_or_mtime" | "exif_only" | "mtime"
        "date_format": "%Y-%m-%d",
        "date_sep": "_",
        "case_mode": "none",  # "none" | "lower" | "upper" | "title" | "sentence" | "snake" | "kebab"
        "ext_case_mode": "none",  # "none" | "lower" | "upper"
        "trim_whitespace": False,
    }


def natural_sort_key(text):
    """Chiave di ordinamento naturale (`img2.jpg` prima di `img10.jpg`)."""
    parts = re.split(r"(\d+)", text or "")
    return [(0, int(p)) if p.isdigit() else (1, p.casefold()) for p in parts]


def split_name_ext(name, is_dir=False):
    """Divide `name` in `(stem, ext)` preservando le cartelle, i dotfile e `.tar.*`."""
    if is_dir or not name:
        return (name, "")
    lower = name.lower()
    for comp in COMPOUND_EXTENSIONS:
        if lower.endswith(comp) and len(name) > len(comp):
            idx = len(name) - len(comp)
            if idx > 0 and not (idx == 1 and name[0] == "."):
                return (name[:idx], name[idx:])
    stem, ext = os.path.splitext(name)
    if not stem:
        return (name, "")
    return (stem, ext)


def format_counter(value, pad=2):
    pad = max(1, min(10, int(pad)))
    if value < 0:
        return f"-{abs(value):0{pad}d}"
    return f"{value:0{pad}d}"


def safe_strftime(dt, fmt):
    if dt is None or not fmt:
        return ""
    try:
        return dt.strftime(fmt)
    except Exception:
        return ""


def _to_word_delimited(text, sep):
    # Separa camelCase / spazi / trattini / underscore in parole minuscole
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)
    s = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", s)
    s = re.sub(r"[\s_\-]+", sep, s)
    s = re.sub(re.escape(sep) + r"{2,}", sep, s)
    return s.strip(sep).lower()


def apply_case_transform(text, mode):
    if not text or mode == "none":
        return text
    if mode == "lower":
        return text.lower()
    if mode == "upper":
        return text.upper()
    if mode == "title":
        # Preserva apostrofi meglio di str.title() (es. "don't" -> "Don't")
        return re.sub(
            r"(?:^|[\s_\-\(\)\[\]\.])([^\s_\-\(\)\[\]\.])",
            lambda m: m.group(0)[:-1] + m.group(1).upper(),
            text.lower(),
        )
    if mode == "sentence":
        low = text.lower()
        for i, ch in enumerate(low):
            if ch.isalpha():
                return low[:i] + ch.upper() + low[i + 1 :]
        return low
    if mode == "snake":
        return _to_word_delimited(text, "_")
    if mode == "kebab":
        return _to_word_delimited(text, "-")
    return text


_TOKEN_RE = re.compile(r"\{(n|name|ext|parent|created|mtime|exif)(?::([^{}]+))?\}")


def expand_tokens(template, ctx):
    """Espande i segnaposto `{n}`, `{n:03d}`, `{name}`, `{ext}`, `{parent}`,
    `{created}`, `{created:%Y-%m}`, `{mtime}`, `{mtime:%Y-%m}`, `{exif}`,
    `{exif:%Y-%m}` lasciando invariati eventuali altri `{...}` letterali."""
    if not template or "{" not in template:
        return template

    def _sub(match):
        key = match.group(1)
        spec = match.group(2)
        if key == "n":
            val = ctx["counter"]
            if spec:
                try:
                    return format(val, spec)
                except (ValueError, TypeError):
                    return format_counter(val, ctx["pad"])
            return format_counter(val, ctx["pad"])
        if key == "name":
            return ctx["stem"]
        if key == "ext":
            return ctx["ext_no_dot"]
        if key == "parent":
            return ctx["parent"]
        if key == "created":
            fmt = spec or ctx["date_format"]
            dt = ctx["created"] if ctx["created"] is not None else ctx["mtime"]
            return safe_strftime(dt, fmt)
        if key == "mtime":
            fmt = spec or ctx["date_format"]
            return safe_strftime(ctx["mtime"], fmt)
        if key == "exif":
            fmt = spec or ctx["date_format"]
            dt = ctx["exif"] if ctx["exif"] is not None else ctx["mtime"]
            return safe_strftime(dt, fmt)
        return match.group(0)

    return _TOKEN_RE.sub(_sub, template)


def compile_find_regex(rules):
    """Compila la regex di ricerca (o pattern letterale). Restituisce `(regex_or_none, err_or_none)`."""
    find = rules.get("find") or ""
    if not find:
        return (None, None)
    flags = 0 if rules.get("case_sensitive") else re.IGNORECASE
    if rules.get("use_regex"):
        try:
            return (re.compile(find, flags), None)
        except re.error as e:
            return (None, str(e))
    return (re.compile(re.escape(find), flags), None)


def compute_new_name(item, rules, counter_value, compiled_rx=None):
    """Calcola il nuovo nome per un singolo `item` (`dict` con `name`, `path`, `is_dir`,
    `mtime`, `exif_dt`). Non accede al filesystem."""
    orig_name = item["name"]
    is_dir = bool(item.get("is_dir", False))
    stem, ext = split_name_ext(orig_name, is_dir=is_dir)
    ext_no_dot = ext[1:] if ext.startswith(".") else ext
    parent_name = os.path.basename(os.path.dirname(item["path"])) if item.get("path") else ""

    date_format = rules.get("date_format") or "%Y-%m-%d"
    ctx = {
        "counter": counter_value,
        "pad": int(rules.get("num_pad", 2)),
        "stem": stem,
        "ext_no_dot": ext_no_dot,
        "parent": parent_name,
        "created": item.get("created_dt"),
        "mtime": item.get("mtime"),
        "exif": item.get("exif_dt"),
        "date_format": date_format,
    }

    scope = rules.get("scope", "name")
    if scope == "ext":
        target = ext_no_dot
    elif scope == "full":
        target = orig_name
    else:
        target = stem

    # 1. Trova e sostituisci
    find_str = rules.get("find") or ""
    if find_str and compiled_rx is not None:
        repl = rules.get("replace") or ""
        count = 1 if rules.get("first_only") else 0
        if rules.get("use_regex"):

            def _rx_repl(m):
                try:
                    expanded = m.expand(repl)
                except re.error:
                    expanded = repl
                return expand_tokens(expanded, ctx)

            target = compiled_rx.sub(_rx_repl, target, count=count)
        else:
            lit_repl = expand_tokens(repl, ctx)
            target = compiled_rx.sub(lambda _m: lit_repl, target, count=count)

    # 2. Numerazione in modalità "replace" (prima di prefisso/suffisso così `Trip_` + `01` -> `Trip_01`)
    num_mode = rules.get("numbering_mode", "none")
    num_str = format_counter(counter_value, rules.get("num_pad", 2))
    num_sep = rules.get("num_sep", "_")
    if num_mode == "replace":
        target = num_str

    # 3. Prefisso e suffisso (con supporto token)
    prefix = expand_tokens(rules.get("prefix") or "", ctx)
    suffix = expand_tokens(rules.get("suffix") or "", ctx)
    target = prefix + target + suffix

    # 4. Data EXIF / creazione / mtime
    date_mode = rules.get("date_mode", "none")
    if date_mode in ("prefix", "suffix"):
        src = rules.get("date_source", "exif_or_mtime")
        if src == "exif_only":
            dt = item.get("exif_dt")
        elif src == "created_or_mtime":
            dt = item.get("created_dt") or item.get("mtime")
        elif src == "created_only":
            dt = item.get("created_dt")
        elif src == "mtime":
            dt = item.get("mtime")
        else:
            dt = item.get("exif_dt") or item.get("mtime")
        date_str = safe_strftime(dt, date_format)
        if date_str:
            dsep = rules.get("date_sep", "_")
            if date_mode == "prefix":
                target = f"{date_str}{dsep}{target}" if target else date_str
            else:
                target = f"{target}{dsep}{date_str}" if target else date_str

    # 5. Numerazione prefix / suffix
    if num_mode == "prefix":
        target = f"{num_str}{num_sep}{target}" if target else num_str
    elif num_mode == "suffix":
        target = f"{target}{num_sep}{num_str}" if target else num_str

    # 6. Pulizia spazi e maiuscole/minuscole
    if rules.get("trim_whitespace"):
        target = re.sub(r"\s+", " ", target).strip()

    case_mode = rules.get("case_mode", "none")
    target = apply_case_transform(target, case_mode)

    # 7. Ricomposizione nome + estensione
    ext_case = rules.get("ext_case_mode", "none")
    if scope == "ext":
        if ext_case == "lower":
            target = target.lower()
        elif ext_case == "upper":
            target = target.upper()
        new_ext = f".{target}" if target else ""
        return stem + new_ext

    if scope == "full":
        if ext_case != "none" and not is_dir:
            s2, e2 = split_name_ext(target, is_dir=False)
            if e2:
                e2 = e2.lower() if ext_case == "lower" else e2.upper()
                return s2 + e2
        return target

    # scope == "name"
    out_ext = ext
    if out_ext and ext_case == "lower":
        out_ext = out_ext.lower()
    elif out_ext and ext_case == "upper":
        out_ext = out_ext.upper()
    return target + out_ext


def validate_filename(name, lang=None):
    """Restituisce None se `name` è un nome file valido su POSIX, altrimenti un errore leggibile."""
    if not name:
        return _("err_empty", lang=lang)
    if name in (".", ".."):
        return _("err_dot_name", lang=lang)
    if "/" in name or "\x00" in name:
        return _("err_invalid_chars", lang=lang)
    return None


def plan_renames(items, rules, existing_checker=os.path.lexists, lang=None):
    """Calcola il piano completo di rinomina con rilevamento conflitti.
    Restituisce `(entries, regex_error)` dove ogni entry è un dict:
    `{item, new_name, dst_path, changed, error}`."""
    compiled_rx, rx_err = compile_find_regex(rules)

    start = int(rules.get("num_start", 1))
    step = int(rules.get("num_step", 1))
    counter = start

    entries = []
    for item in items:
        if not item.get("enabled", True):
            entries.append(
                {
                    "item": item,
                    "new_name": item["name"],
                    "dst_path": item["path"],
                    "changed": False,
                    "error": None,
                }
            )
            continue

        if rx_err:
            new_name = item["name"]
        else:
            new_name = compute_new_name(item, rules, counter, compiled_rx=compiled_rx)
        counter += step

        parent = os.path.dirname(item["path"])
        dst_path = os.path.join(parent, new_name) if parent else new_name
        changed = new_name != item["name"]
        entries.append(
            {
                "item": item,
                "new_name": new_name,
                "dst_path": dst_path,
                "changed": changed,
                "error": None,
            }
        )

    if rx_err:
        return (entries, rx_err)

    # Validazione sintattica e conteggio destinazioni duplicate (inclusi i file invariati/disabilitati)
    dst_counts = {}
    moving_sources = set()
    for e in entries:
        if e["changed"]:
            err = validate_filename(e["new_name"], lang=lang)
            if err:
                e["error"] = err
                continue
            moving_sources.add(e["item"]["path"])
        dst_counts[e["dst_path"]] = dst_counts.get(e["dst_path"], 0) + 1

    for e in entries:
        if not e["changed"] or e["error"] is not None:
            continue
        dst = e["dst_path"]
        if dst_counts.get(dst, 0) > 1:
            e["error"] = _("err_duplicate", lang=lang)
        elif dst not in moving_sources and existing_checker(dst):
            # Attenzione ai filesystem case-insensitive (es. FAT32/exFAT):
            # se `dst.lower() == src.lower()` e punta allo stesso file, va gestito via 2 fasi
            src = e["item"]["path"]
            is_case_only_same = (
                os.path.dirname(src) == os.path.dirname(dst)
                and os.path.basename(src).casefold() == os.path.basename(dst).casefold()
                and _samefile_safe(src, dst)
            )
            if not is_case_only_same:
                e["error"] = _("err_exists", lang=lang)

    return (entries, None)


def _samefile_safe(a, b):
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def execute_renames(operations):
    """Esegue una lista di `(src_path, dst_path)` in modo sicuro a due fasi:
    - gestisce cicli/catene (`a->b, b->a`, `1->2, 2->3`) e rinomine solo maiuscole/minuscole
      passando per nomi temporanei nella stessa cartella;
    - in caso di errore effettua rollback automatico in ordine inverso.
    Restituisce `(renamed_count, error_messages)`."""
    ops = [(s, d) for s, d in operations if s != d]
    if not ops:
        return (0, [])

    all_sources = {s for s, _ in ops}
    needs_temp = set()
    for s, d in ops:
        if d in all_sources:
            needs_temp.add(s)
        elif (
            os.path.dirname(s) == os.path.dirname(d)
            and os.path.basename(s).casefold() == os.path.basename(d).casefold()
        ):
            needs_temp.add(s)

    # Qualsiasi elemento il cui `s` è destinazione di un altro ha bisogno di temp
    all_dests = {d for _, d in ops}
    for s, _d in ops:
        if s in all_dests:
            needs_temp.add(s)

    completed = []  # lista di (from_path, to_path) effettivamente eseguiti
    phase2 = []
    errors = []

    try:
        # Fase 1: sposta in file temporaneo univoco gli elementi coinvolti in collisioni
        for s, d in ops:
            if s in needs_temp:
                parent = os.path.dirname(s)
                base = os.path.basename(s)
                tmp = os.path.join(parent, f".nbr-tmp-{uuid.uuid4().hex[:10]}-{base}")
                while os.path.lexists(tmp):
                    tmp = os.path.join(parent, f".nbr-tmp-{uuid.uuid4().hex[:10]}-{base}")
                os.rename(s, tmp)
                completed.append((s, tmp))
                phase2.append((tmp, d))
            else:
                phase2.append((s, d))

        # Fase 2: sposta alle destinazioni definitive
        for cur, dst in phase2:
            os.rename(cur, dst)
            completed.append((cur, dst))
    except OSError as e:
        errors.append(f"{e.filename or ''}: {e.strerror or e}")
        # Rollback in ordine inverso
        for orig, moved in reversed(completed):
            try:
                if os.path.lexists(moved) and not os.path.lexists(orig):
                    os.rename(moved, orig)
            except OSError as rb_err:
                errors.append(f"Rollback failed ({moved} -> {orig}): {rb_err}")
        return (0, errors)

    return (len(ops), [])


def read_remote_mounts(mounts_file="/proc/self/mounts"):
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


def path_on_mounts(path, mounts):
    if not path or not mounts:
        return False
    for m in mounts:
        if m and (path == m or (m != "/" and path.startswith(m.rstrip("/") + "/"))):
            return True
    return False


# --- modello riga per Gtk.ColumnView --------------------------------------------------


class PreviewRow(GObject.GObject):
    enabled = GObject.Property(type=bool, default=True)
    orig_name = GObject.Property(type=str, default="")
    new_name = GObject.Property(type=str, default="")
    changed = GObject.Property(type=bool, default=False)
    error_text = GObject.Property(type=str, default="")
    is_dir = GObject.Property(type=bool, default=False)

    def __init__(self, item_index, item):
        super().__init__(
            enabled=bool(item.get("enabled", True)),
            orig_name=item["name"],
            new_name=item["name"],
            changed=False,
            error_text="",
            is_dir=bool(item.get("is_dir", False)),
        )
        self.item_index = item_index


# --- finestra GTK4 / Adwaita ----------------------------------------------------------


class BulkRenameWindow(Adw.Window):
    def __init__(self, parent, items, on_done=None):
        super().__init__(
            transient_for=parent,
            modal=False,
            default_width=1060,
            default_height=660,
        )
        self.set_size_request(760, 480)
        self.items = items
        self.on_done = on_done
        self.rules = default_rules()
        self.plan_entries = []
        self.regex_error = None
        self.syncing = False
        self.refresh_idle = 0
        self.closed = False
        self.exif_loading = False

        # Ordinamento iniziale naturale A-Z
        self.items.sort(key=lambda it: natural_sort_key(it["name"]))

        self._build_ui()
        self._connect_shortcuts()
        self.connect("close-request", self._on_close_request)
        self._schedule_refresh()
        self._start_exif_loader()

    def _build_ui(self):
        toolbar_view = Adw.ToolbarView()
        self.set_content(toolbar_view)

        # HeaderBar
        header = Adw.HeaderBar()
        header.set_show_start_title_buttons(False)
        header.set_show_end_title_buttons(False)

        cancel_btn = Gtk.Button(label=_("btn_cancel"))
        cancel_btn.connect("clicked", lambda *_: self.close())
        header.pack_start(cancel_btn)

        reset_btn = Gtk.Button(label=_("btn_reset"))
        reset_btn.connect("clicked", lambda *_: self.reset_rules())
        header.pack_start(reset_btn)

        self.title_widget = Adw.WindowTitle(title=_("window_title"), subtitle="")
        header.set_title_widget(self.title_widget)

        self.rename_btn = Gtk.Button(label=_("btn_rename"))
        self.rename_btn.add_css_class("suggested-action")
        self.rename_btn.set_sensitive(False)
        self.rename_btn.connect("clicked", lambda *_: self.apply_renames())
        header.pack_end(self.rename_btn)

        toolbar_view.add_top_bar(header)

        # Split orizzontale: sinistra controlli, destra anteprima live
        paned = Gtk.Paned.new(Gtk.Orientation.HORIZONTAL)
        paned.set_position(430)
        paned.set_shrink_start_child(False)
        paned.set_shrink_end_child(False)
        paned.set_resize_start_child(False)
        paned.set_resize_end_child(True)

        paned.set_start_child(self._build_controls_pane())
        paned.set_end_child(self._build_preview_pane())
        toolbar_view.set_content(paned)

    def _make_combo_row(self, title_escaped, labels):
        """Crea un `Adw.ComboRow` leggibile senza troncamenti a 20 caratteri nel menu."""
        row = Adw.ComboRow(title=title_escaped)
        if hasattr(row, "set_use_subtitle"):
            row.set_use_subtitle(True)
        row.set_model(Gtk.StringList.new(labels))

        factory = Gtk.SignalListItemFactory()

        def _setup(_f, list_item):
            box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            lbl = Gtk.Label()
            lbl.set_xalign(0.0)
            lbl.set_hexpand(True)
            lbl.set_ellipsize(Pango.EllipsizeMode.NONE)
            icon = Gtk.Image.new_from_icon_name("object-select-symbolic")
            box.append(lbl)
            box.append(icon)
            list_item.set_child(box)

        def _bind(_f, list_item):
            box = list_item.get_child()
            lbl = box.get_first_child()
            icon = lbl.get_next_sibling()
            item = list_item.get_item()
            lbl.set_label(item.get_string() if item is not None else "")
            icon.set_opacity(1.0 if row.get_selected_item() is item else 0.0)
            hid = row.connect(
                "notify::selected-item",
                lambda r, _p, ic=icon, it=item: ic.set_opacity(
                    1.0 if r.get_selected_item() is it else 0.0
                ),
            )
            list_item._nbr_sel_hid = hid

        def _unbind(_f, list_item):
            hid = getattr(list_item, "_nbr_sel_hid", 0)
            if hid:
                row.disconnect(hid)
                list_item._nbr_sel_hid = 0

        factory.connect("setup", _setup)
        factory.connect("bind", _bind)
        factory.connect("unbind", _unbind)
        row.set_list_factory(factory)
        row.connect("notify::selected", self._on_rule_changed)
        return row

    def _build_controls_pane(self):
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_size_request(370, -1)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        box.add_css_class("nbr-controls")
        scroll.set_child(box)

        def _esc(key):
            return GLib.markup_escape_text(_(key))

        # 1. Scope
        scope_group = Adw.PreferencesGroup(title=_esc("group_scope"))
        self.scope_keys = ("name", "ext", "full")
        self.scope_row = self._make_combo_row(
            _esc("scope_row"), [_("scope_name"), _("scope_ext"), _("scope_full")]
        )
        scope_group.add(self.scope_row)
        box.append(scope_group)

        # 2. Find & Replace
        rep_group = Adw.PreferencesGroup(title=_esc("group_replace"))

        # Pulsante aiuto token nell'header del gruppo
        help_btn = Gtk.MenuButton()
        help_btn.set_icon_name("help-about-symbolic")
        help_btn.add_css_class("flat")
        help_btn.set_tooltip_text(_("tokens_tip"))
        help_pop = Gtk.Popover()
        help_lbl = Gtk.Label(label=_("tokens_help"))
        help_lbl.set_xalign(0.0)
        help_lbl.set_selectable(True)
        help_lbl.add_css_class("nbr-token-help")
        help_lbl.set_margin_top(8)
        help_lbl.set_margin_bottom(8)
        help_lbl.set_margin_start(10)
        help_lbl.set_margin_end(10)
        help_pop.set_child(help_lbl)
        help_btn.set_popover(help_pop)
        rep_group.set_header_suffix(help_btn)

        self.find_row = Adw.EntryRow(title=_("find_label"))
        self.find_row.connect("changed", self._on_rule_changed)

        self.case_btn = Gtk.ToggleButton()
        case_lbl = Gtk.Label(label="Aa")
        case_lbl.add_css_class("nbr-toggle-code")
        self.case_btn.set_child(case_lbl)
        self.case_btn.add_css_class("flat")
        self.case_btn.set_valign(Gtk.Align.CENTER)
        self.case_btn.set_tooltip_text(_("case_tip"))
        self.case_btn.connect("toggled", self._on_rule_changed)
        self.find_row.add_suffix(self.case_btn)

        self.regex_btn = Gtk.ToggleButton()
        regex_lbl = Gtk.Label(label=".*")
        regex_lbl.add_css_class("nbr-toggle-code")
        self.regex_btn.set_child(regex_lbl)
        self.regex_btn.add_css_class("flat")
        self.regex_btn.set_valign(Gtk.Align.CENTER)
        self.regex_btn.set_tooltip_text(_("regex_tip"))
        self.regex_btn.connect("toggled", self._on_rule_changed)
        self.find_row.add_suffix(self.regex_btn)
        rep_group.add(self.find_row)

        self.replace_row = Adw.EntryRow(title=_("replace_label"))
        self.replace_row.connect("changed", self._on_rule_changed)
        rep_group.add(self.replace_row)

        self.first_only_row = Adw.SwitchRow(title=_("first_only_row"))
        self.first_only_row.connect("notify::active", self._on_rule_changed)
        rep_group.add(self.first_only_row)

        self.regex_error_label = Gtk.Label(label="")
        self.regex_error_label.set_xalign(0.0)
        self.regex_error_label.set_wrap(True)
        self.regex_error_label.add_css_class("nbr-error-hint")
        self.regex_error_label.set_visible(False)
        box.append(rep_group)
        box.append(self.regex_error_label)

        # 3. Prefix, Suffix & Numbering
        ins_group = Adw.PreferencesGroup(title=_esc("group_insert"))

        self.prefix_row = Adw.EntryRow(title=_("prefix_label"))
        self.prefix_row.connect("changed", self._on_rule_changed)
        ins_group.add(self.prefix_row)

        self.suffix_row = Adw.EntryRow(title=_("suffix_label"))
        self.suffix_row.connect("changed", self._on_rule_changed)
        ins_group.add(self.suffix_row)

        self.num_mode_keys = ("none", "suffix", "prefix", "replace")
        self.num_mode_row = self._make_combo_row(
            _esc("num_mode_row"),
            [_("num_none"), _("num_suffix"), _("num_prefix"), _("num_replace")],
        )
        ins_group.add(self.num_mode_row)

        # Opzioni numerazione (mostrate solo se attiva)
        self.num_start_row = Adw.SpinRow.new_with_range(0, 999999, 1)
        self.num_start_row.set_title(_("num_start"))
        self.num_start_row.set_value(1)
        self.num_start_row.connect("notify::value", self._on_rule_changed)
        ins_group.add(self.num_start_row)

        self.num_step_row = Adw.SpinRow.new_with_range(1, 1000, 1)
        self.num_step_row.set_title(_("num_step"))
        self.num_step_row.set_value(1)
        self.num_step_row.connect("notify::value", self._on_rule_changed)
        ins_group.add(self.num_step_row)

        self.num_pad_row = Adw.SpinRow.new_with_range(1, 8, 1)
        self.num_pad_row.set_title(_("num_pad"))
        self.num_pad_row.set_value(2)
        self.num_pad_row.connect("notify::value", self._on_rule_changed)
        ins_group.add(self.num_pad_row)

        self.num_sep_row = Adw.EntryRow(title=_("num_sep"))
        self.num_sep_row.set_text("_")
        self.num_sep_row.connect("changed", self._on_rule_changed)
        ins_group.add(self.num_sep_row)

        box.append(ins_group)

        # 4. Date (EXIF / mtime)
        date_group = Adw.PreferencesGroup(title=_esc("group_date"))

        self.date_mode_keys = ("none", "prefix", "suffix")
        self.date_mode_row = self._make_combo_row(
            _esc("date_mode_row"), [_("date_none"), _("date_prefix"), _("date_suffix")]
        )
        date_group.add(self.date_mode_row)

        self.date_source_keys = (
            "exif_or_mtime",
            "exif_only",
            "created_or_mtime",
            "created_only",
            "mtime",
        )
        self.date_source_row = self._make_combo_row(
            _esc("date_source_row"),
            [
                _("date_src_exif_mtime"),
                _("date_src_exif_only"),
                _("date_src_created_mtime"),
                _("date_src_created_only"),
                _("date_src_mtime"),
            ],
        )
        date_group.add(self.date_source_row)

        self.date_format_row = self._make_combo_row(
            _esc("date_format_row"),
            [label for _fmt, label in DATE_FORMAT_PRESETS] + ["Custom…"],
        )
        date_group.add(self.date_format_row)

        self.date_custom_row = Adw.EntryRow(title=_("date_custom_label"))
        self.date_custom_row.set_text("%Y-%m-%d")
        self.date_custom_row.connect("changed", self._on_rule_changed)
        date_group.add(self.date_custom_row)

        self.date_sep_row = Adw.EntryRow(title=_("num_sep"))
        self.date_sep_row.set_text("_")
        self.date_sep_row.connect("changed", self._on_rule_changed)
        date_group.add(self.date_sep_row)

        box.append(date_group)

        # 5. Case & Cleanup
        case_group = Adw.PreferencesGroup(title=_esc("group_case"))

        self.case_mode_keys = ("none", "lower", "upper", "title", "sentence", "snake", "kebab")
        self.case_mode_row = self._make_combo_row(
            _esc("case_mode_row"),
            [
                _("case_none"),
                _("case_lower"),
                _("case_upper"),
                _("case_title"),
                _("case_sentence"),
                _("case_snake"),
                _("case_kebab"),
            ],
        )
        case_group.add(self.case_mode_row)

        self.ext_case_keys = ("none", "lower", "upper")
        self.ext_case_row = self._make_combo_row(
            _esc("ext_case_row"), [_("case_none"), _("case_lower"), _("case_upper")]
        )
        case_group.add(self.ext_case_row)

        self.trim_row = Adw.SwitchRow(title=_esc("trim_row"))
        self.trim_row.connect("notify::active", self._on_rule_changed)
        case_group.add(self.trim_row)

        box.append(case_group)
        self._update_conditional_rows()
        return scroll

    def _build_preview_pane(self):
        vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)

        # Toolbar ordinamento
        tbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        tbar.add_css_class("nbr-preview-toolbar")

        sort_lbl = Gtk.Label(label=_("sort_label"))
        sort_lbl.add_css_class("dim-label")
        tbar.append(sort_lbl)

        self.sort_keys = (
            "name_asc",
            "name_desc",
            "mtime_asc",
            "mtime_desc",
            "created_asc",
            "created_desc",
            "exif_asc",
            "size_asc",
        )
        self.sort_dropdown = Gtk.DropDown.new_from_strings(
            [
                _("sort_name_asc"),
                _("sort_name_desc"),
                _("sort_mtime_asc"),
                _("sort_mtime_desc"),
                _("sort_created_asc"),
                _("sort_created_desc"),
                _("sort_exif_asc"),
                _("sort_size_asc"),
            ]
        )
        self.sort_dropdown.connect("notify::selected", self._on_sort_changed)
        tbar.append(self.sort_dropdown)

        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        tbar.append(spacer)

        self.exif_status_lbl = Gtk.Label(label="")
        self.exif_status_lbl.add_css_class("dim-label")
        self.exif_status_lbl.set_visible(False)
        tbar.append(self.exif_status_lbl)

        vbox.append(tbar)

        # Tabella anteprima virtualizzata (Gtk.ColumnView)
        self.store = Gio.ListStore.new(PreviewRow)
        self._rebuild_store()
        selection = Gtk.NoSelection.new(self.store)
        self.col_view = Gtk.ColumnView.new(selection)
        self.col_view.set_show_row_separators(True)
        self.col_view.set_single_click_activate(False)

        # Colonna 1: Checkbox includi/escludi
        chk_factory = Gtk.SignalListItemFactory()
        chk_factory.connect("setup", self._setup_check_cell)
        chk_factory.connect("bind", self._bind_check_cell)
        chk_factory.connect("unbind", self._unbind_check_cell)
        chk_col = Gtk.ColumnViewColumn.new("", chk_factory)
        chk_col.set_fixed_width(42)
        self.col_view.append_column(chk_col)

        # Colonna 2: Nome originale
        orig_factory = Gtk.SignalListItemFactory()
        orig_factory.connect("setup", self._setup_orig_cell)
        orig_factory.connect("bind", self._bind_orig_cell)
        orig_col = Gtk.ColumnViewColumn.new(_("col_orig"), orig_factory)
        orig_col.set_expand(True)
        orig_col.set_resizable(True)
        self.col_view.append_column(orig_col)

        # Colonna 3: Freccia stato
        arr_factory = Gtk.SignalListItemFactory()
        arr_factory.connect("setup", self._setup_arrow_cell)
        arr_factory.connect("bind", self._bind_arrow_cell)
        arr_col = Gtk.ColumnViewColumn.new("", arr_factory)
        arr_col.set_fixed_width(30)
        self.col_view.append_column(arr_col)

        # Colonna 4: Nuovo nome
        new_factory = Gtk.SignalListItemFactory()
        new_factory.connect("setup", self._setup_new_cell)
        new_factory.connect("bind", self._bind_new_cell)
        new_col = Gtk.ColumnViewColumn.new(_("col_new"), new_factory)
        new_col.set_expand(True)
        new_col.set_resizable(True)
        self.col_view.append_column(new_col)

        scroll = Gtk.ScrolledWindow()
        scroll.set_vexpand(True)
        scroll.set_hexpand(True)
        scroll.set_child(self.col_view)
        vbox.append(scroll)

        # Banner riepilogo in basso
        self.banner_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.banner_box.add_css_class("nbr-preview-banner")
        self.banner_icon = Gtk.Image.new_from_icon_name("emblem-ok-symbolic")
        self.banner_box.append(self.banner_icon)
        self.banner_label = Gtk.Label(label="")
        self.banner_label.set_xalign(0.0)
        self.banner_label.set_hexpand(True)
        self.banner_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.banner_box.append(self.banner_label)
        vbox.append(self.banner_box)

        return vbox

    # --- factory celle ColumnView -----------------------------------------------------

    def _setup_check_cell(self, _factory, list_item):
        chk = Gtk.CheckButton()
        chk.set_halign(Gtk.Align.CENTER)
        list_item.set_child(chk)

    def _bind_check_cell(self, _factory, list_item):
        chk = list_item.get_child()
        row = list_item.get_item()
        chk.set_active(row.enabled)
        hid = chk.connect("toggled", self._on_row_check_toggled, row)
        chk._nbr_hid = hid

    def _unbind_check_cell(self, _factory, list_item):
        chk = list_item.get_child()
        hid = getattr(chk, "_nbr_hid", 0)
        if hid:
            chk.disconnect(hid)
            chk._nbr_hid = 0

    def _on_row_check_toggled(self, chk, row):
        active = chk.get_active()
        row.enabled = active
        self.items[row.item_index]["enabled"] = active
        self._schedule_refresh()

    def _setup_orig_cell(self, _factory, list_item):
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        icon = Gtk.Image()
        icon.set_pixel_size(16)
        lbl = Gtk.Label()
        lbl.set_xalign(0.0)
        lbl.set_hexpand(True)
        lbl.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        box.append(icon)
        box.append(lbl)
        list_item.set_child(box)

    def _bind_orig_cell(self, _factory, list_item):
        box = list_item.get_child()
        icon = box.get_first_child()
        lbl = icon.get_next_sibling()
        row = list_item.get_item()
        icon.set_from_icon_name("folder-symbolic" if row.is_dir else "text-x-generic-symbolic")
        lbl.set_label(row.orig_name)
        lbl.set_tooltip_text(row.orig_name)
        box.set_opacity(1.0 if row.enabled else 0.45)

    def _setup_arrow_cell(self, _factory, list_item):
        img = Gtk.Image()
        img.set_pixel_size(14)
        img.set_halign(Gtk.Align.CENTER)
        list_item.set_child(img)

    def _bind_arrow_cell(self, _factory, list_item):
        img = list_item.get_child()
        row = list_item.get_item()
        img.remove_css_class("nbr-name-error")
        img.remove_css_class("nbr-arrow")
        if row.error_text:
            img.set_from_icon_name("dialog-warning-symbolic")
            img.add_css_class("nbr-name-error")
            img.set_tooltip_text(row.error_text)
        elif row.changed:
            img.set_from_icon_name("go-next-symbolic")
            img.add_css_class("nbr-arrow")
            img.set_tooltip_text(None)
        else:
            img.clear()
            img.set_tooltip_text(None)

    def _setup_new_cell(self, _factory, list_item):
        lbl = Gtk.Label()
        lbl.set_xalign(0.0)
        lbl.set_hexpand(True)
        lbl.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        list_item.set_child(lbl)

    def _bind_new_cell(self, _factory, list_item):
        lbl = list_item.get_child()
        row = list_item.get_item()
        lbl.remove_css_class("nbr-name-changed")
        lbl.remove_css_class("nbr-name-error")
        lbl.remove_css_class("nbr-name-unchanged")
        if row.error_text:
            text = row.new_name if row.new_name else "∅"
            lbl.set_label(f"{text}  ({row.error_text})")
            lbl.add_css_class("nbr-name-error")
            lbl.set_tooltip_text(row.error_text)
        elif row.changed:
            lbl.set_label(row.new_name)
            lbl.add_css_class("nbr-name-changed")
            lbl.set_tooltip_text(row.new_name)
        else:
            lbl.set_label(row.new_name)
            lbl.add_css_class("nbr-name-unchanged")
            lbl.set_tooltip_text(row.new_name)
        lbl.set_opacity(1.0 if row.enabled else 0.45)

    def _rebuild_store(self):
        self.store.remove_all()
        for idx, item in enumerate(self.items):
            self.store.append(PreviewRow(idx, item))

    # --- scorciatoie e chiusura -------------------------------------------------------

    def _connect_shortcuts(self):
        ctrl = Gtk.ShortcutController()
        ctrl.set_scope(Gtk.ShortcutScope.LOCAL)
        ctrl.add_shortcut(
            Gtk.Shortcut.new(
                Gtk.ShortcutTrigger.parse_string("Escape"),
                Gtk.CallbackAction.new(lambda *_: (self.close(), True)[1]),
            )
        )
        ctrl.add_shortcut(
            Gtk.Shortcut.new(
                Gtk.ShortcutTrigger.parse_string("<Control>Return"),
                Gtk.CallbackAction.new(self._on_ctrl_return),
            )
        )
        self.add_controller(ctrl)

    def _on_ctrl_return(self, *_args):
        if self.rename_btn.get_sensitive():
            self.apply_renames()
            return True
        return False

    def _on_close_request(self, *_args):
        self.closed = True
        if self.refresh_idle:
            GLib.source_remove(self.refresh_idle)
            self.refresh_idle = 0
        return False

    # --- lettura EXIF asincrona -------------------------------------------------------

    def _start_exif_loader(self):
        remote_mounts = read_remote_mounts()
        targets = [
            (idx, it["path"])
            for idx, it in enumerate(self.items)
            if not it.get("is_dir")
            and os.path.splitext(it["path"])[1].lower() in EXIF_EXTENSIONS
            and not path_on_mounts(it["path"], remote_mounts)
        ]
        if not targets:
            return
        self.exif_loading = True
        self.exif_status_lbl.set_label(_("banner_exif_loading"))
        self.exif_status_lbl.set_visible(True)

        def _worker():
            results = {}
            for idx, p in targets:
                if self.closed:
                    return
                dt = read_exif_datetime(p)
                if dt is not None:
                    results[idx] = dt
            GLib.idle_add(self._on_exif_loaded, results)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_exif_loaded(self, results):
        if self.closed:
            return False
        self.exif_loading = False
        self.exif_status_lbl.set_visible(False)
        for idx, dt in results.items():
            if 0 <= idx < len(self.items):
                self.items[idx]["exif_dt"] = dt
        self._schedule_refresh()
        return False

    # --- lettura regole dalla UI e aggiornamento anteprima ----------------------------

    def _update_conditional_rows(self):
        num_mode = self.num_mode_keys[self.num_mode_row.get_selected()]
        num_active = num_mode != "none"
        self.num_start_row.set_visible(num_active)
        self.num_step_row.set_visible(num_active)
        self.num_pad_row.set_visible(num_active)
        self.num_sep_row.set_visible(num_active and num_mode != "replace")

        date_mode = self.date_mode_keys[self.date_mode_row.get_selected()]
        date_active = date_mode != "none"
        self.date_source_row.set_visible(date_active)
        self.date_format_row.set_visible(date_active)
        is_custom = self.date_format_row.get_selected() >= len(DATE_FORMAT_PRESETS)
        self.date_custom_row.set_visible(date_active and is_custom)
        self.date_sep_row.set_visible(date_active)

    def _collect_rules(self):
        fmt_idx = self.date_format_row.get_selected()
        if fmt_idx < len(DATE_FORMAT_PRESETS):
            date_fmt = DATE_FORMAT_PRESETS[fmt_idx][0]
        else:
            date_fmt = self.date_custom_row.get_text() or "%Y-%m-%d"

        return {
            "scope": self.scope_keys[self.scope_row.get_selected()],
            "find": self.find_row.get_text(),
            "replace": self.replace_row.get_text(),
            "use_regex": self.regex_btn.get_active(),
            "case_sensitive": self.case_btn.get_active(),
            "first_only": self.first_only_row.get_active(),
            "prefix": self.prefix_row.get_text(),
            "suffix": self.suffix_row.get_text(),
            "numbering_mode": self.num_mode_keys[self.num_mode_row.get_selected()],
            "num_start": int(self.num_start_row.get_value()),
            "num_step": int(self.num_step_row.get_value()),
            "num_pad": int(self.num_pad_row.get_value()),
            "num_sep": self.num_sep_row.get_text(),
            "date_mode": self.date_mode_keys[self.date_mode_row.get_selected()],
            "date_source": self.date_source_keys[self.date_source_row.get_selected()],
            "date_format": date_fmt,
            "date_sep": self.date_sep_row.get_text(),
            "case_mode": self.case_mode_keys[self.case_mode_row.get_selected()],
            "ext_case_mode": self.ext_case_keys[self.ext_case_row.get_selected()],
            "trim_whitespace": self.trim_row.get_active(),
        }

    def reset_rules(self):
        self.syncing = True
        try:
            self.scope_row.set_selected(0)
            self.find_row.set_text("")
            self.replace_row.set_text("")
            self.regex_btn.set_active(False)
            self.case_btn.set_active(False)
            self.first_only_row.set_active(False)
            self.prefix_row.set_text("")
            self.suffix_row.set_text("")
            self.num_mode_row.set_selected(0)
            self.num_start_row.set_value(1)
            self.num_step_row.set_value(1)
            self.num_pad_row.set_value(2)
            self.num_sep_row.set_text("_")
            self.date_mode_row.set_selected(0)
            self.date_source_row.set_selected(0)
            self.date_format_row.set_selected(0)
            self.date_custom_row.set_text("%Y-%m-%d")
            self.date_sep_row.set_text("_")
            self.case_mode_row.set_selected(0)
            self.ext_case_row.set_selected(0)
            self.trim_row.set_active(False)
            for it in self.items:
                it["enabled"] = True
        finally:
            self.syncing = False
        self._update_conditional_rows()
        self._rebuild_store()
        self._schedule_refresh()

    def _on_rule_changed(self, *_args):
        if self.syncing or self.closed:
            return
        self._update_conditional_rows()
        self._schedule_refresh()

    def _on_sort_changed(self, *_args):
        if self.closed:
            return
        key = self.sort_keys[self.sort_dropdown.get_selected()]
        epoch = datetime.datetime(1970, 1, 1)
        if key == "name_asc":
            self.items.sort(key=lambda it: natural_sort_key(it["name"]))
        elif key == "name_desc":
            self.items.sort(key=lambda it: natural_sort_key(it["name"]), reverse=True)
        elif key == "mtime_asc":
            self.items.sort(key=lambda it: (it.get("mtime") or epoch, natural_sort_key(it["name"])))
        elif key == "mtime_desc":
            self.items.sort(
                key=lambda it: (it.get("mtime") or epoch, natural_sort_key(it["name"])),
                reverse=True,
            )
        elif key == "created_asc":
            self.items.sort(
                key=lambda it: (
                    it.get("created_dt") or it.get("mtime") or epoch,
                    natural_sort_key(it["name"]),
                )
            )
        elif key == "created_desc":
            self.items.sort(
                key=lambda it: (
                    it.get("created_dt") or it.get("mtime") or epoch,
                    natural_sort_key(it["name"]),
                ),
                reverse=True,
            )
        elif key == "exif_asc":
            self.items.sort(
                key=lambda it: (
                    it.get("exif_dt") or it.get("mtime") or epoch,
                    natural_sort_key(it["name"]),
                )
            )
        elif key == "size_asc":
            self.items.sort(key=lambda it: (it.get("size", 0), natural_sort_key(it["name"])))
        self._rebuild_store()
        self._schedule_refresh()

    def _schedule_refresh(self):
        if self.closed or self.refresh_idle:
            return
        self.refresh_idle = GLib.idle_add(self._refresh_preview)

    def _refresh_preview(self):
        self.refresh_idle = 0
        if self.closed:
            return False

        self.rules = self._collect_rules()
        self.plan_entries, self.regex_error = plan_renames(self.items, self.rules)

        if self.regex_error:
            self.find_row.add_css_class("error")
            self.regex_error_label.set_label(_("err_regex", error=self.regex_error))
            self.regex_error_label.set_visible(True)
        else:
            self.find_row.remove_css_class("error")
            self.regex_error_label.set_visible(False)

        # Aggiorna il modello ColumnView in-place (rebind pulito tramite splice/replace)
        new_rows = []
        changed_count = 0
        conflict_count = 0
        for idx, entry in enumerate(self.plan_entries):
            row = PreviewRow(idx, entry["item"])
            row.new_name = entry["new_name"]
            row.changed = entry["changed"]
            row.error_text = entry["error"] or ""
            new_rows.append(row)
            if entry["changed"]:
                changed_count += 1
            if entry["error"]:
                conflict_count += 1

        self.store.splice(0, self.store.get_n_items(), new_rows)

        total = len(self.items)
        if conflict_count > 0:
            self.title_widget.set_subtitle(
                _("subtitle_conflicts", total=total, conflicts=conflict_count)
            )
            self.banner_icon.set_from_icon_name("dialog-warning-symbolic")
            self.banner_label.set_label(_("banner_conflicts", conflicts=conflict_count))
            self.banner_label.add_css_class("nbr-name-error")
        elif changed_count > 0 and not self.regex_error:
            self.title_widget.set_subtitle(
                _("subtitle_summary", total=total, changed=changed_count)
            )
            self.banner_icon.set_from_icon_name("emblem-ok-symbolic")
            self.banner_label.set_label(_("banner_ready", changed=changed_count, total=total))
            self.banner_label.remove_css_class("nbr-name-error")
        else:
            self.title_widget.set_subtitle(_("subtitle_summary", total=total, changed=0))
            self.banner_icon.set_from_icon_name("dialog-information-symbolic")
            self.banner_label.set_label(_("banner_none"))
            self.banner_label.remove_css_class("nbr-name-error")

        can_apply = changed_count > 0 and conflict_count == 0 and not self.regex_error
        self.rename_btn.set_sensitive(can_apply)
        self.rename_btn.set_label(
            _("btn_rename_n", n=changed_count) if changed_count > 0 else _("btn_rename")
        )
        return False

    # --- esecuzione rinomina ----------------------------------------------------------

    def apply_renames(self):
        if self.regex_error:
            return
        ops = [
            (e["item"]["path"], e["dst_path"])
            for e in self.plan_entries
            if e["changed"] and not e["error"]
        ]
        if not ops:
            return

        _count, errors = execute_renames(ops)
        if errors:
            dlg = Adw.AlertDialog.new(
                _("rename_error_title"),
                _("rename_error_body", details="\n".join(errors[:6])),
            )
            dlg.add_response("close", _("btn_close"))
            dlg.set_default_response("close")
            dlg.present(self)
            self._schedule_refresh()
            return

        if self.on_done is not None:
            try:
                self.on_done()
            except Exception:
                pass
        self.close()


# --- estensione Nautilus (100% API ufficiale MenuProvider) ----------------------------


def collect_local_items(files):
    """Converte una lista di `Nautilus.FileInfo` in una lista di item locali.
    Se anche un solo elemento non è locale (`file://`), restituisce `[]`."""
    if not files or len(files) < 2:
        return []
    items = []
    for f in files:
        if f.get_uri_scheme() != "file":
            return []
        gfile = f.get_location()
        path = gfile.get_path() if gfile is not None else None
        if not path:
            return []
        name = os.path.basename(path)
        if not name:
            return []
        items.append(
            {
                "path": path,
                "name": name,
                "is_dir": bool(f.is_directory()),
                "mtime": None,
                "created_dt": None,
                "exif_dt": None,
                "size": 0,
                "enabled": True,
            }
        )
    return items


def read_created_datetime(path):
    """Legge la data di creazione reale (`time::created` via `statx` / Gio) o None."""
    if not path:
        return None
    try:
        info = Gio.File.new_for_path(path).query_info(
            "time::created",
            Gio.FileQueryInfoFlags.NOFOLLOW_SYMLINKS,
            None,
        )
        if info.has_attribute("time::created"):
            ts = info.get_attribute_uint64("time::created")
            if ts > 0:
                return datetime.datetime.fromtimestamp(ts)
    except Exception:
        pass
    return None


def populate_stat_metadata(items):
    """Popola `mtime`, `created_dt` e `size` all'apertura del dialog."""
    remote_mounts = read_remote_mounts()
    for it in items:
        path = it["path"]
        try:
            st = os.lstat(path)
            it["mtime"] = datetime.datetime.fromtimestamp(st.st_mtime)
            it["size"] = st.st_size
        except OSError:
            pass
        if not path_on_mounts(path, remote_mounts):
            it["created_dt"] = read_created_datetime(path)
    return items


class BulkRenameExtension(GObject.GObject, Nautilus.MenuProvider):
    def __init__(self):
        super().__init__()
        self.css_installed = False

    def _ensure_css(self):
        if self.css_installed:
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
        self.css_installed = True

    def get_file_items(self, files):
        try:
            items = collect_local_items(files)
            if len(items) < 2:
                return []
            item = Nautilus.MenuItem(
                name="NautilusBulkRename::Open",
                label=_("menu_label"),
                tip=_("menu_tip"),
            )
            item.connect("activate", lambda *_: self.open_dialog(items))
            return [item]
        except Exception as e:
            log("errore get_file_items:", repr(e))
            return []

    def get_background_items(self, _current_folder):
        return []

    def open_dialog(self, items):
        try:
            self._ensure_css()
            populate_stat_metadata(items)
            app = Gio.Application.get_default()
            parent = app.get_active_window() if app is not None else None
            win = BulkRenameWindow(parent, items)
            win.present()
        except Exception as e:
            log("errore apertura dialog:", repr(e))
