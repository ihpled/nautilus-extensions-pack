# Nautilus Custom Actions — definisci azioni personalizzate nel menu contestuale di Nautilus 50–51
# con una finestra GTK4/Adwaita dedicata (ispirata ad actions-for-nautilus).
#
# Funzionalità:
# - Menu contestuale 100% API ufficiale `Nautilus 4.1` (`MenuProvider`: file, cartelle e sfondo);
# - Comandi arbitrari con segnaposto sicuri (`%f`, `%F`, `%n`, `%N`, `%b`, `%e`, `%d`, `%u`, `%U`, `%c`),
#   quoting POSIX automatico (`shlex.quote`) in modalità shell e passaggio diretto argv senza shell;
# - Esecuzione singola o per-file (`for_each`), esecuzione nel terminale di sistema con opzione
#   "Mantieni aperto al termine", directory di lavoro personalizzabile;
# - Condizioni di visibilità: contesto (File / Cartelle / Sfondo), cardinalità selezione
#   (Qualsiasi / Singolo / Multiplo), tipi MIME (con wildcard e negazione `!`), estensioni,
#   pattern nome (glob o `re:...`), solo file locali;
# - Raggruppamento automatico in sottomenu (anche annidati tramite `/`) con omissione automatica
#   dei sottomenu vuoti;
# - Finestra GTK4/Adwaita nativa (apribile da Opzioni vista ▾ → Azioni personalizzate… oppure
#   eseguendo direttamente lo script) con drag & drop, modelli pronti, editor con anteprima live
#   del comando espanso e Importa/Esporta JSON in `~/.config/nautilus-custom-actions/config.json`.

import fnmatch
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import urllib.parse
import uuid

import gi

gi.require_version("GObject", "2.0")
gi.require_version("Gio", "2.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Nautilus", "4.1")

from gi.repository import (  # type: ignore  # noqa: E402
    Adw,
    Gdk,
    Gio,
    GLib,
    GObject,
    Gtk,
    Nautilus,
)

try:
    gi.require_version("GtkSource", "5")
    from gi.repository import GtkSource  # type: ignore  # noqa: E402
except Exception:
    GtkSource = None

DEBUG = bool(os.environ.get("NCA_DEBUG"))

CONFIG_DIR = os.path.join(
    os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"),
    "nautilus-custom-actions",
)
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")

VALID_CONTEXTS = ("file", "folder", "background")
VALID_SELECTIONS = ("any", "single", "multiple")

PLACEHOLDERS = ("%f", "%F", "%n", "%N", "%b", "%e", "%d", "%u", "%U", "%c")

TERMINAL_CANDIDATES = (
    ("ptyxis", "ptyxis"),
    ("kgx", "kgx"),
    ("gnome-terminal", "gnome-terminal"),
    ("ghostty", "ghostty"),
    ("kitty", "kitty"),
    ("alacritty", "alacritty"),
    ("konsole", "konsole"),
    ("xfce4-terminal", "xfce4-terminal"),
    ("xterm", "xterm"),
)

PREFS_CSS = """
.nca-page {
    padding: 12px 16px 20px 16px;
}
.nca-empty {
    padding: 28px 16px;
}
.nca-row-btn {
    min-width: 28px;
    min-height: 28px;
    padding: 2px;
}
.nca-drag-handle {
    opacity: 0.55;
}
.nca-dragging {
    opacity: 0.35;
}
.nca-drop-before {
    box-shadow: inset 0 2px 0 0 var(--accent-color, #3584e4);
}
.nca-drop-after {
    box-shadow: inset 0 -2px 0 0 var(--accent-color, #3584e4);
}
.nca-token-chip {
    font-family: monospace;
    font-size: 12px;
    min-height: 24px;
    padding: 2px 8px;
}
.nca-preview-box {
    font-family: monospace;
    font-size: 12px;
    padding: 8px 12px;
    border-radius: 8px;
    background-color: alpha(currentColor, 0.06);
}
.nca-mono {
    font-family: monospace;
}
.nca-cmd-scroll {
    border-radius: 8px;
    border: 1px solid alpha(currentColor, 0.16);
}
.nca-cmd-view {
    font-family: monospace;
    font-size: 13px;
}
.nca-sync-hint {
    color: var(--accent-color, #3584e4);
}
"""

TRANSLATIONS = {
    "en": {
        "menu_configure": "Custom Actions…",
        "win_title": "Custom Actions",
        "win_subtitle": "Create custom context menu commands for files, folders, and background",
        "btn_new": "New Action",
        "btn_templates": "Templates",
        "btn_close": "Close",
        "btn_cancel": "Cancel",
        "btn_save": "Save",
        "btn_delete": "Delete",
        "btn_import": "Import JSON…",
        "btn_export": "Export JSON…",
        "btn_open_config": "Open Config Folder",
        "more_tip": "More options",
        "empty_title": "No Custom Actions Yet",
        "empty_desc": "Add your own shell commands or pick a ready-made template to show them in the right-click menu.",
        "group_actions": "Configured Actions",
        "group_actions_desc": "Drag rows to reorder. Disabled actions stay saved but are hidden from the menu.",
        "tip_edit": "Edit action",
        "tip_duplicate": "Duplicate action",
        "tip_delete": "Delete action",
        "tip_toggle": "Enable or disable action",
        "ctx_file": "Files",
        "ctx_folder": "Folders",
        "ctx_background": "Background",
        "sel_any": "Any selection (1+)",
        "sel_single": "Single item only",
        "sel_multiple": "Multiple items (2+)",
        "editor_title_new": "New Custom Action",
        "editor_title_edit": "Edit Custom Action",
        "group_menu": "Menu Appearance",
        "field_label": "Name",
        "field_tip": "Description / Tooltip (optional)",
        "field_submenu": "Submenu (optional, use / for nested)",
        "field_enabled": "Enabled",
        "group_command": "Command & Execution",
        "field_command": "Command / Script",
        "btn_external_editor": "Open in Editor…",
        "tip_external_editor": "Edit this command or script in your external text editor with live sync on save",
        "ext_editor_watching": "Watching external editor — saving there updates this command automatically",
        "ext_editor_error": "Could not open external editor: {error}",
        "lines_count": "{n} lines",
        "field_workdir": "Working directory (default %d)",
        "field_use_shell": "Run through shell (/bin/sh -c)",
        "field_use_shell_sub": "Enables pipes, redirections, &&, and environment variables (placeholders are safely quoted)",
        "field_for_each": "Run once per selected item",
        "field_for_each_sub": "Executes the command separately for every selected file or folder",
        "field_terminal": "Run in terminal",
        "field_terminal_sub": "Launches the command inside the system terminal emulator",
        "field_keep_open": "Keep terminal open after exit",
        "field_keep_open_sub": "Wait for Enter before closing the terminal window",
        "tokens_title": "Insert placeholder",
        "tok_f": "Full path of file",
        "tok_F": "All selected paths",
        "tok_n": "File name",
        "tok_N": "All selected names",
        "tok_b": "Name without extension",
        "tok_e": "File extension",
        "tok_d": "Parent / current folder",
        "tok_u": "File URI",
        "tok_U": "All selected URIs",
        "tok_c": "Selection count",
        "preview_title": "Live Command Preview",
        "preview_empty": "(enter a command above)",
        "group_conditions": "Visibility Conditions",
        "field_contexts": "Show on",
        "field_contexts_sub": "Choose where the action appears in the right-click menu",
        "field_selection": "Selection count",
        "field_mimetypes": "MIME types (comma-separated, e.g. image/*, !image/svg+xml)",
        "field_extensions": "Extensions (comma-separated, e.g. jpg, png, =Makefile)",
        "field_name_pattern": "Name pattern (glob e.g. *.log, or re:regex)",
        "field_local_only": "Local files only",
        "field_local_only_sub": "Hide on remote locations (sftp://, smb://, etc.)",
        "field_readonly_only": "Read-only / non-writable items only",
        "field_readonly_only_sub": "Show only when you lack write permission (useful for admin actions)",
        "delete_title": "Delete Action?",
        "delete_body": "Remove “{label}” from your custom actions?",
        "import_title": "Import Custom Actions",
        "export_title": "Export Custom Actions",
        "json_filter": "JSON files",
        "toast_imported": "Imported {count} action(s)",
        "toast_exported": "Exported {count} action(s)",
        "toast_error": "Error: {error}",
        "term_press_enter": "Press Enter to close…",
        "copy_suffix": "(copy)",
        "tpl_copy_path": "Copy Full Path",
        "tpl_copy_path_tip": "Copy selected file path(s) to the clipboard",
        "tpl_convert_webp": "Convert to WebP",
        "tpl_convert_webp_tip": "Convert selected images to WebP using ImageMagick",
        "tpl_convert_webp_sub": "Images",
        "tpl_sha256": "Compute SHA-256",
        "tpl_sha256_tip": "Show SHA-256 checksums in a terminal window",
        "tpl_sha256_sub": "Utilities",
        "tpl_strip_metadata": "Strip Metadata (EXIF/PDF)",
        "tpl_strip_metadata_tip": "Remove EXIF, GPS, and document metadata using exiftool",
        "tpl_strip_metadata_sub": "Utilities",
        "tpl_chmod_x": "Make Executable (chmod +x)",
        "tpl_chmod_x_tip": "Add execute permission to selected files",
        "tpl_chmod_x_sub": "Utilities",
        "tpl_open_vscode": "Open in VS Code",
        "tpl_open_vscode_tip": "Open selected file or folder in Visual Studio Code",
        "tpl_extract_here": "List Archive Contents",
        "tpl_extract_here_tip": "Inspect archive contents in a terminal window",
        "tpl_extract_here_sub": "Utilities",
    },
    "it": {
        "menu_configure": "Azioni personalizzate…",
        "win_title": "Azioni personalizzate",
        "win_subtitle": "Crea comandi personalizzati nel menu contestuale per file, cartelle e sfondo",
        "btn_new": "Nuova azione",
        "btn_templates": "Modelli",
        "btn_close": "Chiudi",
        "btn_cancel": "Annulla",
        "btn_save": "Salva",
        "btn_delete": "Elimina",
        "btn_import": "Importa JSON…",
        "btn_export": "Esporta JSON…",
        "btn_open_config": "Apri cartella configurazione",
        "more_tip": "Altre opzioni",
        "empty_title": "Nessuna azione personalizzata",
        "empty_desc": "Crea un comando personalizzato o scegli un modello pronto per aggiungerlo al menu del tasto destro.",
        "group_actions": "Azioni configurate",
        "group_actions_desc": "Trascina le righe per riordinarle. Le azioni disattivate restano salvate ma non compaiono nel menu.",
        "tip_edit": "Modifica azione",
        "tip_duplicate": "Duplica azione",
        "tip_delete": "Elimina azione",
        "tip_toggle": "Attiva o disattiva azione",
        "ctx_file": "File",
        "ctx_folder": "Cartelle",
        "ctx_background": "Sfondo",
        "sel_any": "Qualsiasi selezione (1+)",
        "sel_single": "Solo 1 elemento",
        "sel_multiple": "Più elementi (2+)",
        "editor_title_new": "Nuova azione personalizzata",
        "editor_title_edit": "Modifica azione personalizzata",
        "group_menu": "Aspetto nel menu",
        "field_label": "Nome",
        "field_tip": "Descrizione / Tooltip (opzionale)",
        "field_submenu": "Sottomenu (opzionale, usa / per annidare)",
        "field_enabled": "Attiva",
        "group_command": "Comando ed esecuzione",
        "field_command": "Comando / Script",
        "btn_external_editor": "Apri nell'editor…",
        "tip_external_editor": "Modifica questo comando o script nel tuo editor di testo esterno con sincronizzazione live al salvataggio",
        "ext_editor_watching": "In ascolto sull'editor esterno — salvando lì il comando si aggiorna automaticamente qui",
        "ext_editor_error": "Impossibile aprire l'editor esterno: {error}",
        "lines_count": "{n} righe",
        "field_workdir": "Cartella di lavoro (predefinita %d)",
        "field_use_shell": "Esegui tramite shell (/bin/sh -c)",
        "field_use_shell_sub": "Abilita pipe, redirect, && e variabili d'ambiente (i segnaposto vengono quotati in sicurezza)",
        "field_for_each": "Ripeti per ogni elemento selezionato",
        "field_for_each_sub": "Esegue il comando separatamente per ciascun file o cartella selezionata",
        "field_terminal": "Esegui nel terminale",
        "field_terminal_sub": "Avvia il comando nell'emulatore di terminale di sistema",
        "field_keep_open": "Mantieni aperto il terminale al termine",
        "field_keep_open_sub": "Attendi Invio prima di chiudere la finestra del terminale",
        "tokens_title": "Inserisci segnaposto",
        "tok_f": "Percorso completo del file",
        "tok_F": "Tutti i percorsi selezionati",
        "tok_n": "Nome del file",
        "tok_N": "Tutti i nomi selezionati",
        "tok_b": "Nome senza estensione",
        "tok_e": "Estensione del file",
        "tok_d": "Cartella padre / corrente",
        "tok_u": "URI del file",
        "tok_U": "Tutti gli URI selezionati",
        "tok_c": "Numero elementi selezionati",
        "preview_title": "Anteprima comando espanso",
        "preview_empty": "(inserisci un comando sopra)",
        "group_conditions": "Condizioni di visibilità",
        "field_contexts": "Mostra su",
        "field_contexts_sub": "Scegli in quali contesti del menu contestuale mostrare l'azione",
        "field_selection": "Numero di elementi",
        "field_mimetypes": "Tipi MIME (separati da virgola, es. image/*, !image/svg+xml)",
        "field_extensions": "Estensioni (separate da virgola, es. jpg, png, =Makefile)",
        "field_name_pattern": "Pattern nome (glob es. *.log, oppure re:regex)",
        "field_local_only": "Solo file locali",
        "field_local_only_sub": "Nascondi su posizioni remote (sftp://, smb://, ecc.)",
        "field_readonly_only": "Solo elementi non scrivibili (sola lettura)",
        "field_readonly_only_sub": "Mostra solo quando non hai permessi di scrittura (utile per azioni da amministratore)",
        "delete_title": "Eliminare l'azione?",
        "delete_body": "Rimuovere «{label}» dalle azioni personalizzate?",
        "import_title": "Importa azioni personalizzate",
        "export_title": "Esporta azioni personalizzate",
        "json_filter": "File JSON",
        "toast_imported": "Importate {count} azioni",
        "toast_exported": "Esportate {count} azioni",
        "toast_error": "Errore: {error}",
        "term_press_enter": "Premi Invio per chiudere…",
        "copy_suffix": "(copia)",
        "tpl_copy_path": "Copia percorso completo",
        "tpl_copy_path_tip": "Copia negli appunti il percorso dei file selezionati",
        "tpl_convert_webp": "Converti in WebP",
        "tpl_convert_webp_tip": "Converte le immagini selezionate in WebP con ImageMagick",
        "tpl_convert_webp_sub": "Immagini",
        "tpl_sha256": "Calcola SHA-256",
        "tpl_sha256_tip": "Mostra i checksum SHA-256 in una finestra terminale",
        "tpl_sha256_sub": "Utilità",
        "tpl_strip_metadata": "Rimuovi metadati (EXIF/PDF)",
        "tpl_strip_metadata_tip": "Rimuove metadati EXIF, GPS e documento con exiftool",
        "tpl_strip_metadata_sub": "Utilità",
        "tpl_chmod_x": "Rendi eseguibile (chmod +x)",
        "tpl_chmod_x_tip": "Aggiunge il permesso di esecuzione ai file selezionati",
        "tpl_chmod_x_sub": "Utilità",
        "tpl_open_vscode": "Apri in VS Code",
        "tpl_open_vscode_tip": "Apre il file o la cartella selezionata in Visual Studio Code",
        "tpl_extract_here": "Elenca contenuto archivio",
        "tpl_extract_here_tip": "Ispeziona il contenuto dell'archivio in un terminale",
        "tpl_extract_here_sub": "Utilità",
    },
    "fr": {
        "menu_configure": "Actions personnalisées…",
        "win_title": "Actions personnalisées",
        "win_subtitle": "Créez des commandes personnalisées dans le menu contextuel pour les fichiers, dossiers et l'arrière-plan",
        "btn_new": "Nouvelle action",
        "btn_templates": "Modèles",
        "btn_close": "Fermer",
        "btn_cancel": "Annuler",
        "btn_save": "Enregistrer",
        "btn_delete": "Supprimer",
        "btn_import": "Importer JSON…",
        "btn_export": "Exporter JSON…",
        "btn_open_config": "Ouvrir le dossier de configuration",
        "more_tip": "Plus d'options",
        "empty_title": "Aucune action personnalisée",
        "empty_desc": "Ajoutez vos propres commandes shell ou choisissez un modèle prêt à l'emploi pour les afficher dans le menu contextuel.",
        "group_actions": "Actions configurées",
        "group_actions_desc": "Glissez les lignes pour réordonner. Les actions désactivées restent enregistrées mais sont masquées du menu.",
        "tip_edit": "Modifier l'action",
        "tip_duplicate": "Dupliquer l'action",
        "tip_delete": "Supprimer l'action",
        "tip_toggle": "Activer ou désactiver l'action",
        "ctx_file": "Fichiers",
        "ctx_folder": "Dossiers",
        "ctx_background": "Arrière-plan",
        "sel_any": "Toute sélection (1+)",
        "sel_single": "Élément unique",
        "sel_multiple": "Plusieurs éléments (2+)",
        "editor_title_new": "Nouvelle action personnalisée",
        "editor_title_edit": "Modifier l'action personnalisée",
        "group_menu": "Apparence dans le menu",
        "field_label": "Nom",
        "field_tip": "Description / Info-bulle (facultatif)",
        "field_submenu": "Sous-menu (facultatif, utilisez / pour imbriquer)",
        "field_enabled": "Activée",
        "group_command": "Commande et exécution",
        "field_command": "Commande / Script",
        "btn_external_editor": "Ouvrir dans l'éditeur…",
        "tip_external_editor": "Modifier cette commande ou ce script dans votre éditeur externe avec synchronisation en direct",
        "ext_editor_watching": "Synchronisé avec l'éditeur externe — enregistrez là-bas pour mettre à jour ici",
        "ext_editor_error": "Impossible d'ouvrir l'éditeur externe : {error}",
        "lines_count": "{n} lignes",
        "field_workdir": "Dossier de travail (par défaut %d)",
        "field_use_shell": "Exécuter via le shell (/bin/sh -c)",
        "field_use_shell_sub": "Active les pipes, redirections, && et variables d'environnement (les paramètres sont protégés)",
        "field_for_each": "Exécuter une fois par élément sélectionné",
        "field_for_each_sub": "Lance la commande séparément pour chaque fichier ou dossier sélectionné",
        "field_terminal": "Exécuter dans le terminal",
        "field_terminal_sub": "Lance la commande dans l'émulateur de terminal du système",
        "field_keep_open": "Garder le terminal ouvert à la fin",
        "field_keep_open_sub": "Attendre Entrée avant de fermer la fenêtre du terminal",
        "tokens_title": "Insérer un paramètre",
        "tok_f": "Chemin complet du fichier",
        "tok_F": "Tous les chemins sélectionnés",
        "tok_n": "Nom du fichier",
        "tok_N": "Tous les noms sélectionnés",
        "tok_b": "Nom sans extension",
        "tok_e": "Extension du fichier",
        "tok_d": "Dossier parent / courant",
        "tok_u": "URI du fichier",
        "tok_U": "Toutes les URI sélectionnées",
        "tok_c": "Nombre d'éléments",
        "preview_title": "Aperçu de la commande",
        "preview_empty": "(saisissez une commande ci-dessus)",
        "group_conditions": "Conditions de visibilité",
        "field_contexts": "Afficher sur",
        "field_contexts_sub": "Choisissez où l'action apparaît dans le menu contextuel",
        "field_selection": "Nombre d'éléments",
        "field_mimetypes": "Types MIME (séparés par des virgules, ex. image/*, !image/svg+xml)",
        "field_extensions": "Extensions (séparées par des virgules, ex. jpg, png, =Makefile)",
        "field_name_pattern": "Motif de nom (glob ex. *.log, ou re:regex)",
        "field_local_only": "Fichiers locaux uniquement",
        "field_local_only_sub": "Masquer sur les emplacements distants (sftp://, smb://, etc.)",
        "field_readonly_only": "Éléments en lecture seule uniquement",
        "field_readonly_only_sub": "Afficher uniquement sans droit d'écriture (utile pour les actions administrateur)",
        "delete_title": "Supprimer l'action ?",
        "delete_body": "Retirer « {label} » de vos actions personnalisées ?",
        "import_title": "Importer des actions personnalisées",
        "export_title": "Exporter les actions personnalisées",
        "json_filter": "Fichiers JSON",
        "toast_imported": "{count} action(s) importée(s)",
        "toast_exported": "{count} action(s) exportée(s)",
        "toast_error": "Erreur : {error}",
        "term_press_enter": "Appuyez sur Entrée pour fermer…",
        "copy_suffix": "(copie)",
        "tpl_copy_path": "Copier le chemin complet",
        "tpl_copy_path_tip": "Copie le chemin des fichiers sélectionnés dans le presse-papiers",
        "tpl_convert_webp": "Convertir en WebP",
        "tpl_convert_webp_tip": "Convertit les images sélectionnées en WebP avec ImageMagick",
        "tpl_convert_webp_sub": "Images",
        "tpl_sha256": "Calculer SHA-256",
        "tpl_sha256_tip": "Affiche les sommes SHA-256 dans une fenêtre de terminal",
        "tpl_sha256_sub": "Utilitaires",
        "tpl_strip_metadata": "Supprimer les métadonnées (EXIF/PDF)",
        "tpl_strip_metadata_tip": "Supprime les métadonnées EXIF, GPS et de document avec exiftool",
        "tpl_strip_metadata_sub": "Utilitaires",
        "tpl_chmod_x": "Rendre exécutable (chmod +x)",
        "tpl_chmod_x_tip": "Ajoute la permission d'exécution aux fichiers sélectionnés",
        "tpl_chmod_x_sub": "Utilitaires",
        "tpl_open_vscode": "Ouvrir dans VS Code",
        "tpl_open_vscode_tip": "Ouvre le fichier ou dossier sélectionné dans Visual Studio Code",
        "tpl_extract_here": "Lister le contenu de l'archive",
        "tpl_extract_here_tip": "Inspecte le contenu de l'archive dans un terminal",
        "tpl_extract_here_sub": "Utilitaires",
    },
    "de": {
        "menu_configure": "Benutzerdefinierte Aktionen…",
        "win_title": "Benutzerdefinierte Aktionen",
        "win_subtitle": "Eigene Kontextmenü-Befehle für Dateien, Ordner und Hintergrund erstellen",
        "btn_new": "Neue Aktion",
        "btn_templates": "Vorlagen",
        "btn_close": "Schließen",
        "btn_cancel": "Abbrechen",
        "btn_save": "Speichern",
        "btn_delete": "Löschen",
        "btn_import": "JSON importieren…",
        "btn_export": "JSON exportieren…",
        "btn_open_config": "Konfigurationsordner öffnen",
        "more_tip": "Weitere Optionen",
        "empty_title": "Noch keine benutzerdefinierten Aktionen",
        "empty_desc": "Erstellen Sie eigene Shell-Befehle oder wählen Sie eine Vorlage, um sie im Kontextmenü anzuzeigen.",
        "group_actions": "Konfigurierte Aktionen",
        "group_actions_desc": "Zeilen zum Sortieren ziehen. Deaktivierte Aktionen bleiben gespeichert, erscheinen aber nicht im Menü.",
        "tip_edit": "Aktion bearbeiten",
        "tip_duplicate": "Aktion duplizieren",
        "tip_delete": "Aktion löschen",
        "tip_toggle": "Aktion aktivieren oder deaktivieren",
        "ctx_file": "Dateien",
        "ctx_folder": "Ordner",
        "ctx_background": "Hintergrund",
        "sel_any": "Beliebige Auswahl (1+)",
        "sel_single": "Nur einzelnes Element",
        "sel_multiple": "Mehrere Elemente (2+)",
        "editor_title_new": "Neue benutzerdefinierte Aktion",
        "editor_title_edit": "Benutzerdefinierte Aktion bearbeiten",
        "group_menu": "Darstellung im Menü",
        "field_label": "Name",
        "field_tip": "Beschreibung / Tooltip (optional)",
        "field_submenu": "Untermenü (optional, / für Verschachtelung)",
        "field_enabled": "Aktiviert",
        "group_command": "Befehl & Ausführung",
        "field_command": "Befehl / Skript",
        "btn_external_editor": "Im Editor öffnen…",
        "tip_external_editor": "Diesen Befehl oder dieses Skript im externen Texteditor mit Live-Synchronisierung bearbeiten",
        "ext_editor_watching": "Mit externem Editor synchronisiert — Speichern aktualisiert diesen Befehl automatisch",
        "ext_editor_error": "Externer Editor konnte nicht geöffnet werden: {error}",
        "lines_count": "{n} Zeilen",
        "field_workdir": "Arbeitsverzeichnis (Standard %d)",
        "field_use_shell": "Über Shell ausführen (/bin/sh -c)",
        "field_use_shell_sub": "Aktiviert Pipes, Umleitungen, && und Umgebungsvariablen (Platzhalter werden sicher gequotet)",
        "field_for_each": "Einmal pro ausgewähltem Element ausführen",
        "field_for_each_sub": "Führt den Befehl für jede ausgewählte Datei oder jeden Ordner einzeln aus",
        "field_terminal": "Im Terminal ausführen",
        "field_terminal_sub": "Startet den Befehl im System-Terminalemulator",
        "field_keep_open": "Terminal nach Beendigung offen halten",
        "field_keep_open_sub": "Vor dem Schließen des Terminalfensters auf Eingabe warten",
        "tokens_title": "Platzhalter einfügen",
        "tok_f": "Vollständiger Dateipfad",
        "tok_F": "Alle ausgewählten Pfade",
        "tok_n": "Dateiname",
        "tok_N": "Alle ausgewählten Namen",
        "tok_b": "Name ohne Erweiterung",
        "tok_e": "Dateierweiterung",
        "tok_d": "Übergeordneter / aktueller Ordner",
        "tok_u": "Datei-URI",
        "tok_U": "Alle ausgewählten URIs",
        "tok_c": "Anzahl ausgewählter Elemente",
        "preview_title": "Befehlsvorschau",
        "preview_empty": "(oben einen Befehl eingeben)",
        "group_conditions": "Sichtbarkeitsbedingungen",
        "field_contexts": "Anzeigen bei",
        "field_contexts_sub": "Wählen Sie, wo die Aktion im Kontextmenü erscheint",
        "field_selection": "Auswahlanzahl",
        "field_mimetypes": "MIME-Typen (kommagetrennt, z. B. image/*, !image/svg+xml)",
        "field_extensions": "Erweiterungen (kommagetrennt, z. B. jpg, png, =Makefile)",
        "field_name_pattern": "Namensmuster (Glob z. B. *.log, oder re:Regex)",
        "field_local_only": "Nur lokale Dateien",
        "field_local_only_sub": "Auf entfernten Orten ausblenden (sftp://, smb:// usw.)",
        "field_readonly_only": "Nur schreibgeschützte Elemente",
        "field_readonly_only_sub": "Nur anzeigen, wenn keine Schreibrechte vorliegen (nützlich für Admin-Aktionen)",
        "delete_title": "Aktion löschen?",
        "delete_body": "„{label}“ aus den benutzerdefinierten Aktionen entfernen?",
        "import_title": "Benutzerdefinierte Aktionen importieren",
        "export_title": "Benutzerdefinierte Aktionen exportieren",
        "json_filter": "JSON-Dateien",
        "toast_imported": "{count} Aktion(en) importiert",
        "toast_exported": "{count} Aktion(en) exportiert",
        "toast_error": "Fehler: {error}",
        "term_press_enter": "Zum Schließen Eingabetaste drücken…",
        "copy_suffix": "(Kopie)",
        "tpl_copy_path": "Vollständigen Pfad kopieren",
        "tpl_copy_path_tip": "Kopiert den Pfad ausgewählter Dateien in die Zwischenablage",
        "tpl_convert_webp": "In WebP umwandeln",
        "tpl_convert_webp_tip": "Wandelt ausgewählte Bilder mit ImageMagick in WebP um",
        "tpl_convert_webp_sub": "Bilder",
        "tpl_sha256": "SHA-256 berechnen",
        "tpl_sha256_tip": "Zeigt SHA-256-Prüfsummen in einem Terminalfenster an",
        "tpl_sha256_sub": "Werkzeuge",
        "tpl_strip_metadata": "Metadaten entfernen (EXIF/PDF)",
        "tpl_strip_metadata_tip": "Entfernt EXIF-, GPS- und Dokument-Metadaten mit exiftool",
        "tpl_strip_metadata_sub": "Werkzeuge",
        "tpl_chmod_x": "Ausführbar machen (chmod +x)",
        "tpl_chmod_x_tip": "Fügt ausgewählten Dateien Ausführungsrechte hinzu",
        "tpl_chmod_x_sub": "Werkzeuge",
        "tpl_open_vscode": "In VS Code öffnen",
        "tpl_open_vscode_tip": "Öffnet die ausgewählte Datei oder den Ordner in Visual Studio Code",
        "tpl_extract_here": "Archivinhalt auflisten",
        "tpl_extract_here_tip": "Zeigt den Inhalt des Archivs in einem Terminalfenster an",
        "tpl_extract_here_sub": "Werkzeuge",
    },
    "es": {
        "menu_configure": "Acciones personalizadas…",
        "win_title": "Acciones personalizadas",
        "win_subtitle": "Crea comandos personalizados en el menú contextual para archivos, carpetas y fondo",
        "btn_new": "Nueva acción",
        "btn_templates": "Plantillas",
        "btn_close": "Cerrar",
        "btn_cancel": "Cancelar",
        "btn_save": "Guardar",
        "btn_delete": "Eliminar",
        "btn_import": "Importar JSON…",
        "btn_export": "Exportar JSON…",
        "btn_open_config": "Abrir carpeta de configuración",
        "more_tip": "Más opciones",
        "empty_title": "Sin acciones personalizadas",
        "empty_desc": "Añade tus propios comandos o elige una plantilla lista para mostrarlos en el menú contextual.",
        "group_actions": "Acciones configuradas",
        "group_actions_desc": "Arrastra las filas para reordenar. Las acciones desactivadas siguen guardadas pero no aparecen en el menú.",
        "tip_edit": "Editar acción",
        "tip_duplicate": "Duplicar acción",
        "tip_delete": "Eliminar acción",
        "tip_toggle": "Activar o desactivar acción",
        "ctx_file": "Archivos",
        "ctx_folder": "Carpetas",
        "ctx_background": "Fondo",
        "sel_any": "Cualquier selección (1+)",
        "sel_single": "Solo 1 elemento",
        "sel_multiple": "Varios elementos (2+)",
        "editor_title_new": "Nueva acción personalizada",
        "editor_title_edit": "Editar acción personalizada",
        "group_menu": "Apariencia en el menú",
        "field_label": "Nombre",
        "field_tip": "Descripción / Ayuda (opcional)",
        "field_submenu": "Submenú (opcional, usa / para anidar)",
        "field_enabled": "Activada",
        "group_command": "Comando y ejecución",
        "field_command": "Comando / Script",
        "btn_external_editor": "Abrir en editor…",
        "tip_external_editor": "Edita este comando o script en tu editor de texto externo con sincronización en vivo al guardar",
        "ext_editor_watching": "Sincronizado con el editor externo — guardar allí actualiza este comando automáticamente",
        "ext_editor_error": "No se pudo abrir el editor externo: {error}",
        "lines_count": "{n} líneas",
        "field_workdir": "Directorio de trabajo (predeterminado %d)",
        "field_use_shell": "Ejecutar mediante shell (/bin/sh -c)",
        "field_use_shell_sub": "Permite tuberías, redirecciones, && y variables de entorno (los marcadores se escapan con seguridad)",
        "field_for_each": "Ejecutar una vez por cada elemento",
        "field_for_each_sub": "Ejecuta el comando por separado para cada archivo o carpeta seleccionada",
        "field_terminal": "Ejecutar en terminal",
        "field_terminal_sub": "Lanza el comando dentro del emulador de terminal del sistema",
        "field_keep_open": "Mantener abierta la terminal al terminar",
        "field_keep_open_sub": "Esperar a pulsar Intro antes de cerrar la ventana de terminal",
        "tokens_title": "Insertar marcador",
        "tok_f": "Ruta completa del archivo",
        "tok_F": "Todas las rutas seleccionadas",
        "tok_n": "Nombre del archivo",
        "tok_N": "Todos los nombres seleccionados",
        "tok_b": "Nombre sin extensión",
        "tok_e": "Extensión del archivo",
        "tok_d": "Carpeta padre / actual",
        "tok_u": "URI del archivo",
        "tok_U": "Todas las URI seleccionadas",
        "tok_c": "Cantidad seleccionada",
        "preview_title": "Vista previa del comando",
        "preview_empty": "(escribe un comando arriba)",
        "group_conditions": "Condiciones de visibilidad",
        "field_contexts": "Mostrar en",
        "field_contexts_sub": "Elige dónde aparece la acción en el menú contextual",
        "field_selection": "Cantidad seleccionada",
        "field_mimetypes": "Tipos MIME (separados por comas, ej. image/*, !image/svg+xml)",
        "field_extensions": "Extensiones (separadas por comas, ej. jpg, png, =Makefile)",
        "field_name_pattern": "Patrón de nombre (glob ej. *.log, o re:regex)",
        "field_local_only": "Solo archivos locales",
        "field_local_only_sub": "Ocultar en ubicaciones remotas (sftp://, smb://, etc.)",
        "field_readonly_only": "Solo elementos de solo lectura (sin escritura)",
        "field_readonly_only_sub": "Mostrar solo cuando faltan permisos de escritura (útil para acciones de administrador)",
        "delete_title": "¿Eliminar acción?",
        "delete_body": "¿Quitar «{label}» de tus acciones personalizadas?",
        "import_title": "Importar acciones personalizadas",
        "export_title": "Exportar acciones personalizadas",
        "json_filter": "Archivos JSON",
        "toast_imported": "{count} acción(es) importada(s)",
        "toast_exported": "{count} acción(es) exportada(s)",
        "toast_error": "Error: {error}",
        "term_press_enter": "Pulsa Intro para cerrar…",
        "copy_suffix": "(copia)",
        "tpl_copy_path": "Copiar ruta completa",
        "tpl_copy_path_tip": "Copia la ruta de los archivos seleccionados al portapapeles",
        "tpl_convert_webp": "Convertir a WebP",
        "tpl_convert_webp_tip": "Convierte las imágenes seleccionadas a WebP con ImageMagick",
        "tpl_convert_webp_sub": "Imágenes",
        "tpl_sha256": "Calcular SHA-256",
        "tpl_sha256_tip": "Muestra las sumas SHA-256 en una ventana de terminal",
        "tpl_sha256_sub": "Utilidades",
        "tpl_strip_metadata": "Eliminar metadatos (EXIF/PDF)",
        "tpl_strip_metadata_tip": "Elimina metadatos EXIF, GPS y de documento con exiftool",
        "tpl_strip_metadata_sub": "Utilidades",
        "tpl_chmod_x": "Hacer ejecutable (chmod +x)",
        "tpl_chmod_x_tip": "Añade permiso de ejecución a los archivos seleccionados",
        "tpl_chmod_x_sub": "Utilidades",
        "tpl_open_vscode": "Abrir en VS Code",
        "tpl_open_vscode_tip": "Abre el archivo o carpeta seleccionada en Visual Studio Code",
        "tpl_extract_here": "Listar contenido del archivo",
        "tpl_extract_here_tip": "Inspecciona el contenido del archivo comprimido en un terminal",
        "tpl_extract_here_sub": "Utilidades",
    },
}


def detect_language(env=None):
    env = os.environ if env is None else env
    candidates = []
    lc_all = env.get("LC_ALL", "")
    if lc_all:
        candidates.append(lc_all)
    else:
        language = env.get("LANGUAGE", "")
        if language:
            candidates.extend(p for p in language.split(":") if p)
        for var in ("LC_MESSAGES", "LANG"):
            val = env.get(var, "")
            if val:
                candidates.append(val)
    for loc in candidates:
        base = loc.split(".", 1)[0].split("@", 1)[0].lower()
        if base in ("c", "posix"):
            return "en"
        code = base.split("_", 1)[0].split("-", 1)[0]
        if code in TRANSLATIONS:
            return code
    return "en"


LANG = detect_language()


def _(key, **kwargs):
    text = TRANSLATIONS.get(LANG, TRANSLATIONS["en"]).get(key, TRANSLATIONS["en"][key])
    return text.format(**kwargs) if kwargs else text


def log(*args):
    if DEBUG:
        print("[custom-actions]", *args, file=sys.stderr, flush=True)


def type_name(obj):
    try:
        return GObject.type_name(obj.__gtype__)
    except Exception:
        return type(obj).__name__


def iter_children(widget):
    child = widget.get_first_child()
    while child is not None:
        yield child
        child = child.get_next_sibling()


def find_descendants(root, predicate):
    out = []
    stack = [root]
    while stack:
        w = stack.pop()
        if predicate(w):
            out.append(w)
        try:
            for c in iter_children(w):
                stack.append(c)
        except Exception:
            pass
    return out


# --- modello dati e persistenza -------------------------------------------------------


def generate_action_id():
    return uuid.uuid4().hex[:8]


def _normalize_str_list(value, *, lower=False, strip_dot=False):
    if isinstance(value, str):
        parts = [p.strip() for p in value.split(",")]
    elif isinstance(value, list):
        parts = [str(p).strip() for p in value]
    else:
        return []
    out = []
    seen = set()
    for p in parts:
        if not p:
            continue
        if lower:
            p = p.lower()
        if strip_dot:
            p = p.lstrip(".")
        if p and p not in seen:
            seen.add(p)
            out.append(p)
    return out


def default_action(**overrides):
    act = {
        "id": generate_action_id(),
        "enabled": True,
        "label": "",
        "tip": "",
        "submenu": "",
        "command": "",
        "use_shell": True,
        "run_in_terminal": False,
        "keep_terminal_open": True,
        "for_each": False,
        "workdir": "%d",
        "contexts": ["file"],
        "selection": "any",
        "mimetypes": [],
        "extensions": [],
        "name_pattern": "",
        "local_only": True,
        "readonly_only": False,
    }
    act.update(overrides)
    return act


def normalize_action(raw):
    if not isinstance(raw, dict):
        return None
    label = str(raw.get("label") or "").strip()
    command = str(raw.get("command") or "").strip()
    if not label or not command:
        return None

    aid = str(raw.get("id") or "").strip()
    if not aid or not re.match(r"^[A-Za-z0-9_.-]+$", aid):
        aid = generate_action_id()

    raw_ctxs = raw.get("contexts")
    contexts = []
    if isinstance(raw_ctxs, list):
        for c in raw_ctxs:
            if c in VALID_CONTEXTS and c not in contexts:
                contexts.append(c)
    if not contexts:
        contexts = ["file"]

    selection = raw.get("selection", "any")
    if selection not in VALID_SELECTIONS:
        selection = "any"

    submenu = str(raw.get("submenu") or "").strip()
    if submenu:
        parts = [p.strip() for p in submenu.split("/") if p.strip()]
        submenu = " / ".join(parts)

    return {
        "id": aid,
        "enabled": bool(raw.get("enabled", True)),
        "label": label,
        "tip": str(raw.get("tip") or "").strip(),
        "submenu": submenu,
        "command": command,
        "use_shell": bool(raw.get("use_shell", True)),
        "run_in_terminal": bool(raw.get("run_in_terminal", False)),
        "keep_terminal_open": bool(raw.get("keep_terminal_open", True)),
        "for_each": bool(raw.get("for_each", False)),
        "workdir": str(raw.get("workdir") if raw.get("workdir") is not None else "%d").strip(),
        "contexts": contexts,
        "selection": selection,
        "mimetypes": _normalize_str_list(raw.get("mimetypes", []), lower=True),
        "extensions": _normalize_str_list(raw.get("extensions", []), lower=True, strip_dot=True),
        "name_pattern": str(raw.get("name_pattern") or "").strip(),
        "local_only": bool(raw.get("local_only", True)),
        "readonly_only": bool(raw.get("readonly_only", False)),
    }


def default_config():
    return {
        "version": 1,
        "actions": [],
    }


def normalize_config(raw):
    cfg = default_config()
    if not isinstance(raw, dict):
        return cfg
    raw_actions = raw.get("actions")
    if isinstance(raw_actions, list):
        seen_ids = set()
        for item in raw_actions:
            act = normalize_action(item)
            if act is None:
                continue
            while act["id"] in seen_ids:
                act["id"] = generate_action_id()
            seen_ids.add(act["id"])
            cfg["actions"].append(act)
    return cfg


def load_config(path=CONFIG_PATH):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return normalize_config(json.load(f))
    except FileNotFoundError:
        return default_config()
    except Exception as e:
        log("errore lettura config:", repr(e))
        return default_config()


def save_config(cfg, path=CONFIG_PATH):
    try:
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(normalize_config(cfg), f, indent=2, ensure_ascii=False)
        os.replace(tmp, path)
        return True
    except Exception as e:
        log("errore salvataggio config:", repr(e))
        return False


def reorder_actions_by_drop(actions, src_id, target_id, place_after=False):
    """Sposta l'azione `src_id` prima o dopo `target_id` restituendo una nuova lista."""
    if not src_id or not target_id or src_id == target_id:
        return list(actions)
    src_item = None
    rest = []
    for a in actions:
        if a["id"] == src_id:
            src_item = a
        else:
            rest.append(a)
    if src_item is None:
        return list(actions)
    target_idx = None
    for i, a in enumerate(rest):
        if a["id"] == target_id:
            target_idx = i
            break
    if target_idx is None:
        return list(actions)
    insert_idx = target_idx + 1 if place_after else target_idx
    rest.insert(insert_idx, src_item)
    return rest


def build_builtin_templates():
    """Restituisce i modelli pronti all'uso (localizzati) da inserire via menu Modelli."""
    return [
        default_action(
            label=_("tpl_copy_path"),
            tip=_("tpl_copy_path_tip"),
            submenu="",
            command="if command -v wl-copy >/dev/null 2>&1; then printf '%s\\n' %F | wl-copy; "
            "elif command -v xclip >/dev/null 2>&1; then printf '%s\\n' %F | xclip -selection clipboard; fi",
            use_shell=True,
            run_in_terminal=False,
            for_each=False,
            contexts=["file", "folder", "background"],
            selection="any",
            local_only=True,
        ),
        default_action(
            label=_("tpl_convert_webp"),
            tip=_("tpl_convert_webp_tip"),
            submenu=_("tpl_convert_webp_sub"),
            command="magick %f %d/%b.webp",
            use_shell=True,
            run_in_terminal=False,
            for_each=True,
            contexts=["file"],
            selection="any",
            mimetypes=["image/*", "!image/webp"],
            local_only=True,
        ),
        default_action(
            label=_("tpl_strip_metadata"),
            tip=_("tpl_strip_metadata_tip"),
            submenu=_("tpl_strip_metadata_sub"),
            command=(
                'if ! command -v exiftool >/dev/null 2>&1; then\n'
                '  notify-send -u critical "Strip Metadata" "exiftool is not installed"\n'
                '  exit 1\n'
                'fi\n'
                'err=$(mktemp)\n'
                'if exiftool -q -overwrite_original -all= -tagsFromFile @ -Orientation -ICC_Profile -- %F 2>"$err"; then\n'
                '  if [ %c -eq 1 ]; then\n'
                '    notify-send "Metadata removed" %n\n'
                '  else\n'
                '    notify-send "Metadata removed" "%c files cleaned"\n'
                '  fi\n'
                'else\n'
                '  notify-send -u critical "Metadata cleanup failed" "$(cat "$err")"\n'
                'fi\n'
                'rm -f "$err"'
            ),
            use_shell=True,
            run_in_terminal=False,
            for_each=False,
            contexts=["file"],
            selection="any",
            mimetypes=["image/*", "application/pdf"],
            local_only=True,
        ),
        default_action(
            label=_("tpl_sha256"),
            tip=_("tpl_sha256_tip"),
            submenu=_("tpl_sha256_sub"),
            command="sha256sum %F",
            use_shell=True,
            run_in_terminal=True,
            keep_terminal_open=True,
            for_each=False,
            contexts=["file"],
            selection="any",
            local_only=True,
        ),
        default_action(
            label=_("tpl_chmod_x"),
            tip=_("tpl_chmod_x_tip"),
            submenu=_("tpl_chmod_x_sub"),
            command="chmod +x %F",
            use_shell=True,
            run_in_terminal=False,
            for_each=False,
            contexts=["file"],
            selection="any",
            local_only=True,
        ),
        default_action(
            label=_("tpl_open_vscode"),
            tip=_("tpl_open_vscode_tip"),
            submenu="",
            command="code %F",
            use_shell=False,
            run_in_terminal=False,
            for_each=False,
            contexts=["file", "folder", "background"],
            selection="any",
            local_only=True,
        ),
        default_action(
            label=_("tpl_extract_here"),
            tip=_("tpl_extract_here_tip"),
            submenu=_("tpl_extract_here_sub"),
            command="tar -tvf %f 2>/dev/null || unzip -l %f 2>/dev/null || 7z l %f",
            use_shell=True,
            run_in_terminal=True,
            keep_terminal_open=True,
            for_each=False,
            contexts=["file"],
            selection="single",
            extensions=["tar", "tar.gz", "tgz", "tar.xz", "tar.bz2", "zip", "7z"],
            local_only=True,
        ),
    ]


# --- descrizione file & matching condizioni (zero I/O bloccante) ----------------------


def describe_nautilus_file(file_info):
    """Estrae metadati in-memory da un `Nautilus.FileInfo` senza accedere al disco."""
    uri = ""
    scheme = ""
    path = None
    name = ""
    mime = ""
    is_dir = False

    try:
        uri = file_info.get_uri() or ""
    except Exception:
        pass
    try:
        scheme = (file_info.get_uri_scheme() or "").lower()
    except Exception:
        pass
    try:
        loc = file_info.get_location()
        if loc is not None:
            path = loc.get_path()
    except Exception:
        pass
    if not path and scheme == "file" and uri.startswith("file://"):
        try:
            path = urllib.parse.unquote(urllib.parse.urlparse(uri).path)
        except Exception:
            path = None
    try:
        name = file_info.get_name() or ""
    except Exception:
        pass
    if not name and path:
        name = os.path.basename(path.rstrip("/")) or "/"
    try:
        mime = (file_info.get_mime_type() or "").lower()
    except Exception:
        pass
    try:
        is_dir = bool(file_info.is_directory())
    except Exception:
        pass

    return {
        "uri": uri,
        "scheme": scheme,
        "path": path,
        "name": name,
        "mime": mime,
        "is_dir": is_dir,
    }


def split_stem_ext(name, is_dir=False):
    if is_dir or not name or name in (".", ".."):
        return name, ""
    if name.startswith(".") and "." not in name[1:]:
        return name, ""
    stem, dot_ext = os.path.splitext(name)
    return stem, dot_ext.lstrip(".")


def _match_mimetypes(mime, patterns):
    if not patterns:
        return True
    mime_l = (mime or "").lower()
    positives = [p for p in patterns if not p.startswith("!")]
    negatives = [p[1:] for p in patterns if p.startswith("!") and len(p) > 1]

    for neg in negatives:
        if fnmatch.fnmatchcase(mime_l, neg):
            return False
    if positives:
        return any(fnmatch.fnmatchcase(mime_l, pos) for pos in positives)
    return True


def _match_extensions(name, extensions):
    if not extensions:
        return True
    lower_name = (name or "").lower()
    for ext in extensions:
        if ext.startswith("="):
            if lower_name == ext[1:].strip():
                return True
        elif lower_name.endswith("." + ext) and len(lower_name) > len(ext) + 1:
            return True
    return False


def _match_name_pattern(name, pattern):
    if not pattern:
        return True
    if pattern.startswith("re:"):
        rx = pattern[3:]
        if not rx:
            return True
        try:
            return re.search(rx, name or "") is not None
        except re.error:
            return False
    return fnmatch.fnmatch((name or "").lower(), pattern.lower())


def action_matches(action, targets, is_background=False):
    """Valuta se `action` deve comparire per la lista di target descritti da `describe_nautilus_file`."""
    if not action.get("enabled", True):
        return False
    if not targets:
        return False

    contexts = action.get("contexts") or ["file"]
    if is_background:
        if "background" not in contexts:
            return False
    else:
        # Ogni elemento selezionato deve appartenere ai contesti ammessi (file / folder)
        allow_file = "file" in contexts
        allow_folder = "folder" in contexts
        if not allow_file and not allow_folder:
            return False
        for t in targets:
            if t.get("is_dir"):
                if not allow_folder:
                    return False
            else:
                if not allow_file:
                    return False

        sel = action.get("selection", "any")
        n = len(targets)
        if sel == "single" and n != 1:
            return False
        if sel == "multiple" and n < 2:
            return False

    if action.get("local_only", True):
        for t in targets:
            if not t.get("path"):
                return False

    if action.get("readonly_only", False):
        # Mostra solo se almeno un target locale non ha permessi di scrittura
        local_paths = [t.get("path") for t in targets if t.get("scheme") == "file" and t.get("path")]
        if len(local_paths) != len(targets):
            return False
        if all(os.access(p, os.W_OK) for p in local_paths):
            return False

    mimetypes = action.get("mimetypes") or []
    extensions = action.get("extensions") or []
    name_pattern = action.get("name_pattern") or ""

    for t in targets:
        if mimetypes and not _match_mimetypes(t.get("mime", ""), mimetypes):
            return False
        if extensions:
            if t.get("is_dir") and not is_background:
                return False
            if not _match_extensions(t.get("name", ""), extensions):
                return False
        if name_pattern and not _match_name_pattern(t.get("name", ""), name_pattern):
            return False

    return True


# --- espansione placeholder ed esecuzione ---------------------------------------------


def _target_values(targets, is_background=False):
    first = targets[0]
    first_path = first.get("path") or first.get("uri") or ""
    first_name = first.get("name") or ""
    stem, ext = split_stem_ext(first_name, is_dir=bool(first.get("is_dir")))

    if is_background:
        workdir = first.get("path") or ""
    else:
        if first.get("path"):
            workdir = os.path.dirname(first["path"].rstrip("/")) or "/"
        else:
            workdir = ""

    paths = [t.get("path") or t.get("uri") or "" for t in targets]
    names = [t.get("name") or "" for t in targets]
    uris = [t.get("uri") or "" for t in targets]

    return {
        "f": first_path,
        "F": paths,
        "n": first_name,
        "N": names,
        "b": stem,
        "e": ext,
        "d": workdir,
        "u": first.get("uri") or "",
        "U": uris,
        "c": str(len(targets)),
    }


_PLACEHOLDER_RE = re.compile(r"%(%|f|F|n|N|b|e|d|u|U|c)")


def format_action_label(label_tpl, targets, is_background=False):
    """Sostituisce opzionalmente `%n`, `%b`, `%e`, `%d`, `%c`, `%%` nell'etichetta del menu."""
    if "%" not in label_tpl or not targets:
        return label_tpl
    vals = _target_values(targets, is_background=is_background)

    def _repl(m):
        k = m.group(1)
        if k == "%":
            return "%"
        v = vals.get(k, "")
        if isinstance(v, list):
            return ", ".join(v)
        return str(v)

    return _PLACEHOLDER_RE.sub(_repl, label_tpl)


def expand_shell_command(template, targets, is_background=False):
    """Espande i placeholder in modalità shell quotando in modo sicuro ogni valore con `shlex.quote`."""
    vals = _target_values(targets, is_background=is_background)

    def _repl(m):
        k = m.group(1)
        if k == "%":
            return "%"
        v = vals[k]
        if isinstance(v, list):
            return " ".join(shlex.quote(x) for x in v)
        if k == "c":
            return str(v)
        return shlex.quote(str(v))

    return _PLACEHOLDER_RE.sub(_repl, template)


def expand_argv_command(template, targets, is_background=False):
    """Espande i placeholder in modalità argv (senza shell) restituendo una lista `argv`."""
    vals = _target_values(targets, is_background=is_background)
    try:
        tokens = shlex.split(template)
    except ValueError:
        tokens = template.split()

    argv = []
    for tok in tokens:
        if tok in ("%F", "%N", "%U"):
            argv.extend(vals[tok[1]])
            continue

        def _repl(m):
            k = m.group(1)
            if k == "%":
                return "%"
            v = vals[k]
            if isinstance(v, list):
                return " ".join(v)
            return str(v)

        argv.append(_PLACEHOLDER_RE.sub(_repl, tok))
    return argv


def resolve_workdir(workdir_tpl, targets, is_background=False):
    if not workdir_tpl:
        return None
    vals = _target_values(targets, is_background=is_background)

    def _repl(m):
        k = m.group(1)
        if k == "%":
            return "%"
        v = vals[k]
        return v[0] if isinstance(v, list) and v else str(v)

    expanded = _PLACEHOLDER_RE.sub(_repl, workdir_tpl).strip()
    if not expanded:
        return None
    expanded = os.path.expanduser(expanded)
    return expanded if os.path.isdir(expanded) else None


def detect_terminal(which_fn=shutil.which):
    for exe, kind in TERMINAL_CANDIDATES:
        found = which_fn(exe)
        if found:
            return found, kind
    return None, None


def wrap_in_terminal(cmd_argv, *, cwd=None, keep_open=True, which_fn=shutil.which):
    """Avvolge `cmd_argv` nell'emulatore di terminale disponibile sul sistema."""
    term_bin, kind = detect_terminal(which_fn=which_fn)
    if not term_bin:
        return cmd_argv

    if keep_open:
        quoted = " ".join(shlex.quote(a) for a in cmd_argv)
        prompt = shlex.quote(_("term_press_enter"))
        inner = [
            "/bin/sh",
            "-c",
            f"{quoted}; printf '\\n%s' {prompt}; read -r _",
        ]
    else:
        inner = list(cmd_argv)

    if kind == "ptyxis":
        res = [term_bin]
        if cwd:
            res.append(f"--working-directory={cwd}")
        res.append("--")
        res.extend(inner)
        return res
    if kind in ("kgx", "gnome-terminal"):
        res = [term_bin]
        if cwd:
            res.append(f"--working-directory={cwd}")
        res.append("--")
        res.extend(inner)
        return res
    if kind in ("ghostty", "alacritty"):
        res = [term_bin]
        if cwd:
            res.extend(["--working-directory", cwd])
        res.append("-e")
        res.extend(inner)
        return res
    if kind == "kitty":
        res = [term_bin]
        if cwd:
            res.extend(["--directory", cwd])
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


def detect_shell_for_command(cmd_text, which_fn=shutil.which):
    """Usa `bash` se lo script inizia con shebang bash, altrimenti `/bin/sh`."""
    first_line = (cmd_text or "").lstrip().splitlines()[0].strip() if (cmd_text or "").strip() else ""
    if first_line.startswith("#!") and re.search(r"(?:/|\s)bash(?:\s|$)", first_line):
        return which_fn("bash") or "/bin/sh"
    return "/bin/sh"


def open_in_external_editor(file_path):
    """Apre `file_path` nell'editor di testo grafico predefinito (con token di attivazione Wayland)."""
    gfile = Gio.File.new_for_path(file_path)
    display = Gdk.Display.get_default()
    ctx = display.get_app_launch_context() if display is not None else Gio.AppLaunchContext()

    for mime in ("application/x-shellscript", "text/plain"):
        try:
            app_info = Gio.AppInfo.get_default_for_type(mime, False)
            if app_info is not None and not app_info.needs_terminal():
                app_info.launch([gfile], ctx)
                return True
        except Exception as e:
            log("launch AppInfo fallito per", mime, repr(e))

    subprocess.Popen(
        ["xdg-open", file_path],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    return True


def build_execution_invocations(action, targets, is_background=False, which_fn=shutil.which):
    """Costruisce la lista di `(argv, cwd)` da lanciare per `action` e `targets`."""
    if not targets:
        return []

    batches = [[t] for t in targets] if (action.get("for_each") and not is_background) else [targets]
    invocations = []
    use_shell = bool(action.get("use_shell", True))
    run_in_term = bool(action.get("run_in_terminal", False))
    keep_open = bool(action.get("keep_terminal_open", True))
    workdir_tpl = action.get("workdir", "%d")
    cmd_tpl = action.get("command", "")

    for batch in batches:
        cwd = resolve_workdir(workdir_tpl, batch, is_background=is_background)
        if use_shell:
            shell_bin = detect_shell_for_command(cmd_tpl, which_fn=which_fn)
            shell_cmd = expand_shell_command(cmd_tpl, batch, is_background=is_background)
            argv = [shell_bin, "-c", shell_cmd]
        else:
            argv = expand_argv_command(cmd_tpl, batch, is_background=is_background)
            if not argv:
                continue
        if run_in_term:
            argv = wrap_in_terminal(argv, cwd=cwd, keep_open=keep_open, which_fn=which_fn)
        invocations.append((argv, cwd))
    return invocations


def execute_action(action, targets, is_background=False, popen_fn=subprocess.Popen):
    invocations = build_execution_invocations(action, targets, is_background=is_background)
    launched = 0
    for argv, cwd in invocations:
        try:
            log("eseguo:", argv, "cwd=", cwd)
            popen_fn(
                argv,
                cwd=cwd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            launched += 1
        except Exception as e:
            log("errore esecuzione azione:", action.get("id"), repr(e))
    return launched


# --- costruzione menu Nautilus 4.1 ----------------------------------------------------


def _slugify(text):
    slug = re.sub(r"[^A-Za-z0-9]+", "_", text.strip()).strip("_")
    return slug or "group"


def build_menu_tree(actions, targets, is_background=False):
    """Costruisce una struttura ad albero (dict ricorsivo) di voci e sottomenu per le azioni compatibili.

    Ogni nodo ha `{"items": [action_or_submenu_node, ...]}` dove un nodo sottomenu è
    `{"kind": "submenu", "title": str, "path": str, "items": [...]}` e una foglia è
    `{"kind": "action", "action": dict, "label": str}`.
    I sottomenu privi di azioni compatibili non vengono mai creati.
    """
    root = {"items": []}
    submenu_index = {}

    for act in actions:
        if not action_matches(act, targets, is_background=is_background):
            continue
        submenu_str = (act.get("submenu") or "").strip()
        container = root
        if submenu_str:
            parts = [p.strip() for p in submenu_str.split("/") if p.strip()]
            prefix = []
            for part in parts:
                prefix.append(part)
                key = tuple(prefix)
                node = submenu_index.get(key)
                if node is None:
                    node = {
                        "kind": "submenu",
                        "title": part,
                        "path": "/".join(prefix),
                        "items": [],
                    }
                    submenu_index[key] = node
                    container["items"].append(node)
                container = node
        container["items"].append(
            {
                "kind": "action",
                "action": act,
                "label": format_action_label(act["label"], targets, is_background=is_background),
            }
        )
    return root["items"]


def build_nautilus_menu_items(actions, targets, is_background=False, activate_cb=None):
    """Converte `build_menu_tree(...)` in una lista di `Nautilus.MenuItem` (con eventuali `Nautilus.Menu`)."""
    tree = build_menu_tree(actions, targets, is_background=is_background)
    if not tree:
        return []

    # Nautilus registra le azioni di `get_file_items` e `get_background_items` nello stesso
    # `GActionMap` (`view.extension_extensions_<idx>_<name>`): differenziare il suffisso per lo
    # sfondo evita che l'azione di sfondo sovrascriva quella sui file a parità di indice.
    bg_suffix = "::bg" if is_background else ""

    def _to_menu_items(nodes):
        out = []
        for node in nodes:
            if node["kind"] == "submenu":
                sub_menu = Nautilus.Menu()
                for child_item in _to_menu_items(node["items"]):
                    sub_menu.append_item(child_item)
                mi = Nautilus.MenuItem(
                    name=f"CustomActions::Submenu::{_slugify(node['path'])}{bg_suffix}",
                    label=node["title"],
                    tip="",
                )
                mi.set_submenu(sub_menu)
                out.append(mi)
            else:
                act = node["action"]
                mi = Nautilus.MenuItem(
                    name=f"CustomActions::{act['id']}{bg_suffix}",
                    label=node["label"],
                    tip=act.get("tip") or "",
                )
                cb = activate_cb or execute_action
                mi.connect(
                    "activate",
                    lambda _mi, a=act, t=targets, bg=is_background, fn=cb: fn(a, t, bg),
                )
                out.append(mi)
        return out

    return _to_menu_items(tree)


# --- iniezione voce nel menu View Options (▾) di Nautilus -----------------------------


def inject_view_menu_action(window, action_name, label):
    """Aggiunge la voce «Azioni personalizzate…» nella sezione condivisa del menu View Options
    (`NautilusViewControls` → `Adw.SplitButton`), senza toccare il menu contestuale dei file."""
    stack = [window]
    seen_menus = set()
    injected = False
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
                    section.append_item(Gio.MenuItem.new(label, full_action))
                    log("voce aggiunta al menu View Options:", label)
                injected = True
            continue
        child = w.get_first_child()
        while child is not None:
            stack.append(child)
            child = child.get_next_sibling()
    return injected


# --- UI GTK4/Adwaita: Editor singola azione -------------------------------------------


SAMPLE_TARGETS_FILE = [
    {
        "uri": "file:///home/user/Pictures/vacation%20photo.jpg",
        "scheme": "file",
        "path": "/home/user/Pictures/vacation photo.jpg",
        "name": "vacation photo.jpg",
        "mime": "image/jpeg",
        "is_dir": False,
    },
    {
        "uri": "file:///home/user/Pictures/sunset.png",
        "scheme": "file",
        "path": "/home/user/Pictures/sunset.png",
        "name": "sunset.png",
        "mime": "image/png",
        "is_dir": False,
    },
]

SAMPLE_TARGETS_BG = [
    {
        "uri": "file:///home/user/Pictures",
        "scheme": "file",
        "path": "/home/user/Pictures",
        "name": "Pictures",
        "mime": "inode/directory",
        "is_dir": True,
    },
]


class ActionEditorWindow(Adw.Window):
    """Finestra modale per creare o modificare una singola Custom Action."""

    def __init__(self, parent, action=None, on_save=None):
        super().__init__(
            title=_("editor_title_edit") if action else _("editor_title_new"),
            default_width=720,
            default_height=740,
            modal=True,
        )
        if parent is not None:
            self.set_transient_for(parent)

        self.on_save_cb = on_save
        self.original = dict(action) if action else default_action()
        self.is_new = action is None
        self._ext_tmp_dir = None
        self._ext_file_path = None
        self._ext_monitor = None
        self._ext_reload_source = 0
        self._ext_ignore_until = 0.0
        self._updating_buffer = False
        self._style_sig_id = 0

        toolbar = Adw.ToolbarView()
        self.set_content(toolbar)

        header = Adw.HeaderBar()
        header.set_show_end_title_buttons(False)
        header.set_show_start_title_buttons(False)
        header.set_title_widget(Adw.WindowTitle.new(self.get_title(), ""))

        cancel_btn = Gtk.Button(label=_("btn_cancel"))
        cancel_btn.connect("clicked", lambda *_: self.close())
        header.pack_start(cancel_btn)

        self.save_btn = Gtk.Button(label=_("btn_save"))
        self.save_btn.add_css_class("suggested-action")
        self.save_btn.connect("clicked", self._on_save_clicked)
        header.pack_end(self.save_btn)
        toolbar.add_top_bar(header)

        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_vexpand(True)

        clamp = Adw.Clamp(maximum_size=700)
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        page.add_css_class("nca-page")
        clamp.set_child(page)
        scroller.set_child(clamp)
        toolbar.set_content(scroller)

        # --- Gruppo 1: Aspetto nel menu ---
        g_menu = Adw.PreferencesGroup(title=GLib.markup_escape_text(_("group_menu")))
        page.append(g_menu)

        self.label_row = Adw.EntryRow(title=GLib.markup_escape_text(_("field_label")))
        self.label_row.set_text(self.original.get("label", ""))
        self.label_row.connect("changed", self._on_fields_changed)
        g_menu.add(self.label_row)

        self.tip_row = Adw.EntryRow(title=GLib.markup_escape_text(_("field_tip")))
        self.tip_row.set_text(self.original.get("tip", ""))
        g_menu.add(self.tip_row)

        self.submenu_row = Adw.EntryRow(title=GLib.markup_escape_text(_("field_submenu")))
        self.submenu_row.set_text(self.original.get("submenu", ""))
        g_menu.add(self.submenu_row)

        self.enabled_row = Adw.SwitchRow(title=GLib.markup_escape_text(_("field_enabled")))
        self.enabled_row.set_active(bool(self.original.get("enabled", True)))
        g_menu.add(self.enabled_row)

        # --- Gruppo 2: Comando & Esecuzione ---
        g_cmd = Adw.PreferencesGroup(title=GLib.markup_escape_text(_("group_command")))
        page.append(g_cmd)

        # Editor comando/script multi-riga + pulsante «Apri nell'editor…»
        cmd_row = Adw.PreferencesRow(activatable=False)
        cmd_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        cmd_box.set_margin_top(10)
        cmd_box.set_margin_bottom(10)
        cmd_box.set_margin_start(12)
        cmd_box.set_margin_end(12)

        cmd_hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        cmd_lbl = Gtk.Label(label=_("field_command"), xalign=0.0, hexpand=True)
        cmd_lbl.add_css_class("caption-heading")
        cmd_hdr.append(cmd_lbl)

        self.ext_edit_btn = Gtk.Button()
        ext_btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        ext_btn_box.append(Gtk.Image.new_from_icon_name("document-edit-symbolic"))
        ext_btn_box.append(Gtk.Label(label=_("btn_external_editor")))
        self.ext_edit_btn.set_child(ext_btn_box)
        self.ext_edit_btn.add_css_class("flat")
        self.ext_edit_btn.set_tooltip_text(_("tip_external_editor"))
        self.ext_edit_btn.connect("clicked", self._on_open_external_editor)
        cmd_hdr.append(self.ext_edit_btn)
        cmd_box.append(cmd_hdr)

        cmd_scroll = Gtk.ScrolledWindow()
        cmd_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        cmd_scroll.set_min_content_height(110)
        cmd_scroll.set_max_content_height(280)
        cmd_scroll.set_propagate_natural_height(True)
        cmd_scroll.add_css_class("nca-cmd-scroll")

        if GtkSource is not None:
            GtkSource.init()
            self.cmd_buffer = GtkSource.Buffer()
            self.cmd_buffer.set_highlight_syntax(True)
            self.cmd_buffer.set_highlight_matching_brackets(True)
            self.cmd_view = GtkSource.View.new_with_buffer(self.cmd_buffer)
            self.cmd_view.set_show_line_numbers(True)
            self.cmd_view.set_highlight_current_line(True)
            self.cmd_view.set_auto_indent(True)
            self.cmd_view.set_indent_on_tab(True)
            self.cmd_view.set_insert_spaces_instead_of_tabs(True)
            self.cmd_view.set_tab_width(2)
            self.cmd_view.set_indent_width(2)
            self.cmd_view.set_smart_backspace(True)
            self._apply_source_theme()
            self._style_sig_id = Adw.StyleManager.get_default().connect(
                "notify::dark", lambda *_: self._apply_source_theme()
            )
        else:
            self.cmd_buffer = Gtk.TextBuffer()
            self.cmd_view = Gtk.TextView.new_with_buffer(self.cmd_buffer)

        self.cmd_view.set_accepts_tab(True)
        self.cmd_view.set_monospace(True)
        self.cmd_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.cmd_view.set_top_margin(8)
        self.cmd_view.set_bottom_margin(8)
        self.cmd_view.set_left_margin(8)
        self.cmd_view.set_right_margin(8)
        self.cmd_view.add_css_class("nca-cmd-view")
        self.cmd_buffer.set_text(self.original.get("command", ""))
        self._update_source_language()
        self.cmd_buffer.connect("changed", self._on_fields_changed)
        cmd_scroll.set_child(self.cmd_view)
        cmd_box.append(cmd_scroll)

        self.ext_sync_lbl = Gtk.Label(label=_("ext_editor_watching"), xalign=0.0, wrap=True)
        self.ext_sync_lbl.add_css_class("caption")
        self.ext_sync_lbl.add_css_class("nca-sync-hint")
        self.ext_sync_lbl.set_visible(False)
        cmd_box.append(self.ext_sync_lbl)

        cmd_row.set_child(cmd_box)
        g_cmd.add(cmd_row)

        # Barra compatta di segnaposto cliccabili
        tok_row = Adw.PreferencesRow(activatable=False)
        tok_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        tok_box.set_margin_top(8)
        tok_box.set_margin_bottom(8)
        tok_box.set_margin_start(12)
        tok_box.set_margin_end(12)
        tok_lbl = Gtk.Label(label=_("tokens_title"), xalign=0.0)
        tok_lbl.add_css_class("caption")
        tok_lbl.add_css_class("dim-label")
        tok_box.append(tok_lbl)

        flow = Gtk.FlowBox()
        flow.set_selection_mode(Gtk.SelectionMode.NONE)
        flow.set_row_spacing(4)
        flow.set_column_spacing(4)
        flow.set_max_children_per_line(10)
        for tok in PLACEHOLDERS:
            btn = Gtk.Button(label=tok)
            btn.add_css_class("nca-token-chip")
            btn.set_tooltip_text(_(f"tok_{tok[1]}"))
            btn.connect("clicked", self._on_insert_token, tok)
            flow.append(btn)
        tok_box.append(flow)
        tok_row.set_child(tok_box)
        g_cmd.add(tok_row)

        self.workdir_row = Adw.EntryRow(title=GLib.markup_escape_text(_("field_workdir")))
        self.workdir_row.add_css_class("nca-mono")
        self.workdir_row.set_text(self.original.get("workdir", "%d"))
        self.workdir_row.connect("changed", self._on_fields_changed)
        g_cmd.add(self.workdir_row)

        self.shell_row = Adw.SwitchRow(
            title=GLib.markup_escape_text(_("field_use_shell")),
            subtitle=GLib.markup_escape_text(_("field_use_shell_sub")),
        )
        self.shell_row.set_active(bool(self.original.get("use_shell", True)))
        self.shell_row.connect("notify::active", self._on_fields_changed)
        g_cmd.add(self.shell_row)

        self.foreach_row = Adw.SwitchRow(
            title=GLib.markup_escape_text(_("field_for_each")),
            subtitle=GLib.markup_escape_text(_("field_for_each_sub")),
        )
        self.foreach_row.set_active(bool(self.original.get("for_each", False)))
        self.foreach_row.connect("notify::active", self._on_fields_changed)
        g_cmd.add(self.foreach_row)

        self.term_row = Adw.SwitchRow(
            title=GLib.markup_escape_text(_("field_terminal")),
            subtitle=GLib.markup_escape_text(_("field_terminal_sub")),
        )
        self.term_row.set_active(bool(self.original.get("run_in_terminal", False)))
        self.term_row.connect("notify::active", self._on_term_toggled)
        g_cmd.add(self.term_row)

        self.keep_open_row = Adw.SwitchRow(
            title=GLib.markup_escape_text(_("field_keep_open")),
            subtitle=GLib.markup_escape_text(_("field_keep_open_sub")),
        )
        self.keep_open_row.set_active(bool(self.original.get("keep_terminal_open", True)))
        self.keep_open_row.set_sensitive(self.term_row.get_active())
        self.keep_open_row.connect("notify::active", self._on_fields_changed)
        g_cmd.add(self.keep_open_row)

        # Anteprima live del comando espanso
        prev_row = Adw.PreferencesRow(activatable=False)
        prev_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        prev_box.set_margin_top(8)
        prev_box.set_margin_bottom(8)
        prev_box.set_margin_start(12)
        prev_box.set_margin_end(12)
        prev_title = Gtk.Label(label=_("preview_title"), xalign=0.0)
        prev_title.add_css_class("caption")
        prev_title.add_css_class("dim-label")
        prev_box.append(prev_title)

        self.preview_lbl = Gtk.Label(xalign=0.0, wrap=True, selectable=True)
        self.preview_lbl.set_wrap_mode(2)  # Pango.WrapMode.WORD_CHAR
        self.preview_lbl.add_css_class("nca-preview-box")
        prev_box.append(self.preview_lbl)
        prev_row.set_child(prev_box)
        g_cmd.add(prev_row)

        # --- Gruppo 3: Condizioni di visibilità ---
        g_cond = Adw.PreferencesGroup(title=GLib.markup_escape_text(_("group_conditions")))
        page.append(g_cond)

        ctx_row = Adw.ActionRow(
            title=GLib.markup_escape_text(_("field_contexts")),
            subtitle=GLib.markup_escape_text(_("field_contexts_sub")),
        )
        ctx_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        ctx_box.add_css_class("linked")
        ctx_box.set_valign(Gtk.Align.CENTER)
        orig_ctxs = set(self.original.get("contexts") or ["file"])
        self.ctx_buttons = {}
        for ctx in VALID_CONTEXTS:
            tb = Gtk.ToggleButton(label=_(f"ctx_{ctx}"))
            tb.set_active(ctx in orig_ctxs)
            tb.connect("toggled", self._on_fields_changed)
            ctx_box.append(tb)
            self.ctx_buttons[ctx] = tb
        ctx_row.add_suffix(ctx_box)
        g_cond.add(ctx_row)

        self.sel_row = Adw.ComboRow(title=GLib.markup_escape_text(_("field_selection")))
        self.sel_row.set_model(
            Gtk.StringList.new([_("sel_any"), _("sel_single"), _("sel_multiple")])
        )
        sel_val = self.original.get("selection", "any")
        self.sel_row.set_selected(
            VALID_SELECTIONS.index(sel_val) if sel_val in VALID_SELECTIONS else 0
        )
        self.sel_row.connect("notify::selected", self._on_fields_changed)
        g_cond.add(self.sel_row)

        self.mime_row = Adw.EntryRow(title=GLib.markup_escape_text(_("field_mimetypes")))
        self.mime_row.set_text(", ".join(self.original.get("mimetypes") or []))
        g_cond.add(self.mime_row)

        self.ext_row = Adw.EntryRow(title=GLib.markup_escape_text(_("field_extensions")))
        self.ext_row.set_text(", ".join(self.original.get("extensions") or []))
        g_cond.add(self.ext_row)

        self.pattern_row = Adw.EntryRow(title=GLib.markup_escape_text(_("field_name_pattern")))
        self.pattern_row.set_text(self.original.get("name_pattern", ""))
        g_cond.add(self.pattern_row)

        self.local_row = Adw.SwitchRow(
            title=GLib.markup_escape_text(_("field_local_only")),
            subtitle=GLib.markup_escape_text(_("field_local_only_sub")),
        )
        self.local_row.set_active(bool(self.original.get("local_only", True)))
        g_cond.add(self.local_row)

        self.readonly_row = Adw.SwitchRow(
            title=GLib.markup_escape_text(_("field_readonly_only")),
            subtitle=GLib.markup_escape_text(_("field_readonly_only_sub")),
        )
        self.readonly_row.set_active(bool(self.original.get("readonly_only", False)))
        g_cond.add(self.readonly_row)

        # Esc per chiudere e cleanup del file temporaneo dell'editor esterno
        key_ctrl = Gtk.EventControllerKey.new()
        key_ctrl.connect(
            "key-pressed",
            lambda _c, kv, _kc, _st: (self.close(), True)[1] if kv == Gdk.KEY_Escape else False,
        )
        self.add_controller(key_ctrl)
        self.connect("close-request", self._on_close_cleanup)
        self.connect("destroy", self._on_close_cleanup)

        self._update_state()

    def get_command_text(self):
        start, end = self.cmd_buffer.get_bounds()
        return self.cmd_buffer.get_text(start, end, False)

    def set_command_text(self, text):
        self._updating_buffer = True
        try:
            self.cmd_buffer.set_text(text)
        finally:
            self._updating_buffer = False
        self._update_state()

    def _apply_source_theme(self):
        if GtkSource is None or not isinstance(self.cmd_buffer, GtkSource.Buffer):
            return
        dark = Adw.StyleManager.get_default().get_dark()
        sm = GtkSource.StyleSchemeManager.get_default()
        scheme = sm.get_scheme("Adwaita-dark" if dark else "Adwaita")
        if scheme is not None:
            self.cmd_buffer.set_style_scheme(scheme)

    def _update_source_language(self):
        if GtkSource is None or not isinstance(self.cmd_buffer, GtkSource.Buffer):
            return
        lm = GtkSource.LanguageManager.get_default()
        text = self.get_command_text().lstrip()
        lang_id = "sh"
        if text.startswith("#!"):
            first = text.splitlines()[0].lower()
            if "python" in first:
                lang_id = "python3"
            elif "perl" in first:
                lang_id = "perl"
            elif "ruby" in first:
                lang_id = "ruby"
            elif "node" in first or "deno" in first:
                lang_id = "js"
        lang = lm.get_language(lang_id) or lm.get_language("sh")
        if self.cmd_buffer.get_language() != lang:
            self.cmd_buffer.set_language(lang)

    def _on_close_cleanup(self, *_args):
        if self._style_sig_id:
            try:
                Adw.StyleManager.get_default().disconnect(self._style_sig_id)
            except Exception:
                pass
            self._style_sig_id = 0
        if self._ext_reload_source:
            GLib.source_remove(self._ext_reload_source)
            self._ext_reload_source = 0
        if self._ext_monitor is not None:
            try:
                self._ext_monitor.cancel()
            except Exception:
                pass
            self._ext_monitor = None
        if self._ext_tmp_dir:
            shutil.rmtree(self._ext_tmp_dir, ignore_errors=True)
            self._ext_tmp_dir = None
            self._ext_file_path = None
        return False

    def _ensure_external_temp_file(self):
        if self._ext_file_path and os.path.isdir(self._ext_tmp_dir or ""):
            return self._ext_file_path
        self._ext_tmp_dir = tempfile.mkdtemp(prefix="nca-edit-")
        base = _slugify(self.label_row.get_text() or self.original.get("id") or "action").lower()
        self._ext_file_path = os.path.join(self._ext_tmp_dir, f"{base}.sh")
        self._write_external_temp_file(self.get_command_text())

        # Monitora la cartella (intercetta anche atomic save write+rename di Sublime Text / Vim)
        dir_gfile = Gio.File.new_for_path(self._ext_tmp_dir)
        self._ext_monitor = dir_gfile.monitor_directory(Gio.FileMonitorFlags.WATCH_MOVES, None)
        self._ext_monitor.connect("changed", self._on_ext_dir_changed)
        return self._ext_file_path

    def _write_external_temp_file(self, content):
        if not self._ext_file_path:
            return
        self._ext_ignore_until = GLib.get_monotonic_time() + 300_000  # 300 ms
        text = content if (not content or content.endswith("\n")) else (content + "\n")
        with open(self._ext_file_path, "w", encoding="utf-8") as f:
            f.write(text)

    def _on_open_external_editor(self, *_args):
        try:
            path = self._ensure_external_temp_file()
            # Aggiorna il file temp con il testo corrente nella TextView prima di aprire
            self._write_external_temp_file(self.get_command_text())
            open_in_external_editor(path)
            self.ext_sync_lbl.set_text(_("ext_editor_watching"))
            self.ext_sync_lbl.set_visible(True)
        except Exception as e:
            self.ext_sync_lbl.set_text(_("ext_editor_error", error=str(e)))
            self.ext_sync_lbl.set_visible(True)

    def _on_ext_dir_changed(self, _monitor, gfile, other_file, event_type):
        if not self._ext_file_path:
            return
        if GLib.get_monotonic_time() < self._ext_ignore_until:
            return
        target_name = os.path.basename(self._ext_file_path)
        names = set()
        if gfile is not None:
            names.add(gfile.get_basename())
        if other_file is not None:
            names.add(other_file.get_basename())
        if target_name not in names:
            return
        if event_type in (
            Gio.FileMonitorEvent.CHANGED,
            Gio.FileMonitorEvent.CHANGES_DONE_HINT,
            Gio.FileMonitorEvent.CREATED,
            Gio.FileMonitorEvent.MOVED_IN,
            Gio.FileMonitorEvent.RENAMED,
        ):
            if self._ext_reload_source:
                GLib.source_remove(self._ext_reload_source)
            self._ext_reload_source = GLib.timeout_add(120, self._reload_from_external_file)

    def _reload_from_external_file(self):
        self._ext_reload_source = 0
        if not self._ext_file_path or not os.path.isfile(self._ext_file_path):
            return False
        try:
            with open(self._ext_file_path, "r", encoding="utf-8") as f:
                raw = f.read()
            cleaned = raw.rstrip("\n")
            if cleaned != self.get_command_text():
                self.set_command_text(cleaned)
        except Exception as e:
            log("errore reload da editor esterno:", repr(e))
        return False

    def _on_insert_token(self, _btn, tok):
        ins_mark = self.cmd_buffer.get_insert()
        it = self.cmd_buffer.get_iter_at_mark(ins_mark)
        sep = ""
        if not it.starts_line():
            prev = it.copy()
            prev.backward_char()
            if prev.get_char() not in (" ", "\t", "/", "=", "'", '"'):
                sep = " "
        self.cmd_buffer.insert_at_cursor(sep + tok)
        self.cmd_view.grab_focus()

    def _on_term_toggled(self, *_args):
        self.keep_open_row.set_sensitive(self.term_row.get_active())
        self._update_state()

    def _on_fields_changed(self, *_args):
        self._update_source_language()
        self._update_state()

    def _selected_contexts(self):
        return [c for c in VALID_CONTEXTS if self.ctx_buttons[c].get_active()]

    def _collect_action(self):
        ctxs = self._selected_contexts()
        return normalize_action(
            {
                "id": self.original.get("id") or generate_action_id(),
                "enabled": self.enabled_row.get_active(),
                "label": self.label_row.get_text(),
                "tip": self.tip_row.get_text(),
                "submenu": self.submenu_row.get_text(),
                "command": self.get_command_text(),
                "use_shell": self.shell_row.get_active(),
                "run_in_terminal": self.term_row.get_active(),
                "keep_terminal_open": self.keep_open_row.get_active(),
                "for_each": self.foreach_row.get_active(),
                "workdir": self.workdir_row.get_text(),
                "contexts": ctxs or ["file"],
                "selection": VALID_SELECTIONS[self.sel_row.get_selected()],
                "mimetypes": self.mime_row.get_text(),
                "extensions": self.ext_row.get_text(),
                "name_pattern": self.pattern_row.get_text(),
                "local_only": self.local_row.get_active(),
                "readonly_only": self.readonly_row.get_active(),
            }
        )

    def _update_state(self):
        ctxs = self._selected_contexts()
        label_ok = bool(self.label_row.get_text().strip())
        cmd_txt = self.get_command_text().strip()
        self.save_btn.set_sensitive(label_ok and bool(cmd_txt) and bool(ctxs))

        # Mostra la selezione di cardinalità solo se è attivo almeno File o Cartelle
        has_sel_ctx = ("file" in ctxs) or ("folder" in ctxs)
        self.sel_row.set_sensitive(has_sel_ctx)

        if not cmd_txt:
            self.preview_lbl.set_text(_("preview_empty"))
            return

        is_bg_only = ctxs == ["background"]
        sample = SAMPLE_TARGETS_BG if is_bg_only else (
            SAMPLE_TARGETS_FILE[:1]
            if VALID_SELECTIONS[self.sel_row.get_selected()] == "single"
            else SAMPLE_TARGETS_FILE
        )
        if self.shell_row.get_active():
            preview = expand_shell_command(cmd_txt, sample[:1] if self.foreach_row.get_active() else sample, is_background=is_bg_only)
        else:
            argv = expand_argv_command(cmd_txt, sample[:1] if self.foreach_row.get_active() else sample, is_background=is_bg_only)
            preview = " ".join(shlex.quote(a) for a in argv)
        self.preview_lbl.set_text(preview)

    def _on_save_clicked(self, *_args):
        act = self._collect_action()
        if act is None:
            return
        if self.on_save_cb is not None:
            self.on_save_cb(act, self.is_new)
        self.close()


# --- UI GTK4/Adwaita: Finestra principale gestione azioni -----------------------------


def compute_autoscroll_step(y, height, zone=64.0, max_step=16.0):
    """Calcola il passo verticale (px/frame) per l'autoscroll durante un drag & drop
    vicino al bordo superiore o inferiore di una `Gtk.ScrolledWindow`."""
    if height <= 0:
        return 0.0
    eff_zone = min(zone, height / 3.0)
    if eff_zone <= 0:
        return 0.0
    if y < eff_zone:
        ratio = (eff_zone - max(0.0, y)) / eff_zone
        return -max(2.0, max_step * ratio)
    if y > (height - eff_zone):
        ratio = (min(height, y) - (height - eff_zone)) / eff_zone
        return max(2.0, max_step * ratio)
    return 0.0


class CustomActionsWindow(Adw.Window):
    def __init__(self, mgr, parent=None):
        super().__init__(
            title=_("win_title"),
            default_width=760,
            default_height=640,
        )
        if parent is not None:
            self.set_transient_for(parent)

        self.manager = mgr
        self.closed = False
        self.item_rows = []
        self._templates = build_builtin_templates()
        self._autoscroll_step = 0.0
        self._autoscroll_source = 0

        self.toast_overlay = Adw.ToastOverlay()
        self.set_content(self.toast_overlay)

        toolbar = Adw.ToolbarView()
        self.toast_overlay.set_child(toolbar)

        # HeaderBar
        header = Adw.HeaderBar()
        header.set_title_widget(Adw.WindowTitle.new(_("win_title"), _("win_subtitle")))

        new_btn = Gtk.Button(label=_("btn_new"))
        new_btn.add_css_class("suggested-action")
        new_btn.connect("clicked", lambda *_: self._open_editor(None))
        header.pack_start(new_btn)

        # Gruppo azioni locale alla finestra (Adw.Window usa insert_action_group)
        self._action_group = Gio.SimpleActionGroup()
        self.insert_action_group("nca", self._action_group)

        # Menu Modelli pronti
        tpl_menu = Gio.Menu()
        for idx, tpl in enumerate(self._templates):
            act_name = f"add-tpl-{idx}"
            sa = Gio.SimpleAction.new(act_name, None)
            sa.connect("activate", lambda _a, _p, i=idx: self._add_template(i))
            self._action_group.add_action(sa)
            title = f"{tpl['submenu']} › {tpl['label']}" if tpl["submenu"] else tpl["label"]
            tpl_menu.append(title, f"nca.{act_name}")

        tpl_btn = Gtk.MenuButton(label=_("btn_templates"))
        tpl_btn.set_menu_model(tpl_menu)
        header.pack_start(tpl_btn)

        # Menu ⋯ (Importa / Esporta / Apri cartella configurazione)
        more_menu = Gio.Menu()
        for name, label, cb in (
            ("import-json", _("btn_import"), self._on_import_clicked),
            ("export-json", _("btn_export"), self._on_export_clicked),
            ("open-config-dir", _("btn_open_config"), self._on_open_config_dir),
        ):
            sa = Gio.SimpleAction.new(name, None)
            sa.connect("activate", lambda _a, _p, fn=cb: fn())
            self._action_group.add_action(sa)
            more_menu.append(label, f"nca.{name}")

        more_btn = Gtk.MenuButton(icon_name="view-more-symbolic")
        more_btn.set_tooltip_text(_("more_tip"))
        more_btn.set_menu_model(more_menu)
        header.pack_end(more_btn)

        close_btn = Gtk.Button(label=_("btn_close"))
        close_btn.connect("clicked", lambda *_: self.close())
        header.pack_end(close_btn)

        toolbar.add_top_bar(header)

        # Corpo scrollabile
        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_vexpand(True)
        self.scroll = scroller
        self._install_dnd_autoscroll(scroller)

        clamp = Adw.Clamp(maximum_size=740)
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        page.add_css_class("nca-page")
        clamp.set_child(page)
        scroller.set_child(clamp)
        toolbar.set_content(scroller)

        # Stato vuoto
        self.empty_status = Adw.StatusPage(
            icon_name="utilities-terminal-symbolic",
            title=_("empty_title"),
            description=_("empty_desc"),
        )
        self.empty_status.add_css_class("nca-empty")
        empty_btn = Gtk.Button(label=_("btn_new"))
        empty_btn.add_css_class("suggested-action")
        empty_btn.add_css_class("pill")
        empty_btn.set_halign(Gtk.Align.CENTER)
        empty_btn.connect("clicked", lambda *_: self._open_editor(None))
        self.empty_status.set_child(empty_btn)
        page.append(self.empty_status)

        # Gruppo azioni
        self.actions_group = Adw.PreferencesGroup(
            title=GLib.markup_escape_text(_("group_actions")),
            description=GLib.markup_escape_text(_("group_actions_desc")),
        )
        page.append(self.actions_group)

        key_ctrl = Gtk.EventControllerKey.new()
        key_ctrl.connect(
            "key-pressed",
            lambda _c, kv, _kc, _st: (self.close(), True)[1] if kv == Gdk.KEY_Escape else False,
        )
        self.add_controller(key_ctrl)
        self.connect("close-request", self._on_close_request)

        self.refresh_list()

    def _on_close_request(self, *_args):
        self._stop_autoscroll()
        self.closed = True
        self.manager.on_prefs_closed(self)
        return False

    def _install_dnd_autoscroll(self, scroll):
        motion = Gtk.DropControllerMotion.new()
        motion.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        motion.connect("enter", self._on_dnd_scroll_motion)
        motion.connect("motion", self._on_dnd_scroll_motion)
        motion.connect("leave", lambda *_a: self._stop_autoscroll())
        scroll.add_controller(motion)

    def _on_dnd_scroll_motion(self, _ctrl, _x, y):
        h = self.scroll.get_height()
        step = compute_autoscroll_step(y, h)
        self._autoscroll_step = step
        if step != 0.0 and not self._autoscroll_source:
            self._autoscroll_source = GLib.timeout_add(16, self._tick_autoscroll)
        elif step == 0.0:
            self._stop_autoscroll()

    def _tick_autoscroll(self):
        if self.closed or self._autoscroll_step == 0.0:
            self._autoscroll_source = 0
            return False
        vadj = self.scroll.get_vadjustment()
        if vadj is not None:
            lower = vadj.get_lower()
            upper = max(lower, vadj.get_upper() - vadj.get_page_size())
            cur = vadj.get_value()
            nxt = max(lower, min(upper, cur + self._autoscroll_step))
            if nxt != cur:
                vadj.set_value(nxt)
        return True

    def _stop_autoscroll(self):
        self._autoscroll_step = 0.0
        if self._autoscroll_source:
            GLib.source_remove(self._autoscroll_source)
            self._autoscroll_source = 0

    def _toast(self, msg):
        self.toast_overlay.add_toast(Adw.Toast.new(msg))

    def _summarize_action(self, act):
        parts = []
        ctxs = [_(f"ctx_{c}") for c in act.get("contexts", []) if c in VALID_CONTEXTS]
        if ctxs:
            parts.append(", ".join(ctxs))
        if act.get("mimetypes"):
            parts.append(", ".join(act["mimetypes"][:2]) + ("…" if len(act["mimetypes"]) > 2 else ""))
        elif act.get("extensions"):
            parts.append(
                ", ".join(e[1:] if e.startswith("=") else "." + e for e in act["extensions"][:3])
                + ("…" if len(act["extensions"]) > 3 else "")
            )
        raw_cmd = act.get("command", "")
        lines = [ln.strip() for ln in raw_cmd.splitlines() if ln.strip()]
        non_comment = [ln for ln in lines if not ln.startswith("#")]
        cmd = (non_comment[0] if non_comment else (lines[0] if lines else ""))
        if len(lines) > 1:
            cmd = f"{cmd} … ({_('lines_count', n=len(lines))})"
        elif len(cmd) > 64:
            cmd = cmd[:61] + "…"
        parts.append(cmd)
        return " · ".join(parts)

    def _attach_row_dnd(self, row, aid):
        handle = Gtk.Image.new_from_icon_name("list-drag-handle-symbolic")
        handle.add_css_class("nca-drag-handle")
        handle.set_margin_end(4)
        handle.set_valign(Gtk.Align.CENTER)
        row.add_prefix(handle)

        drag_src = Gtk.DragSource.new()
        drag_src.set_actions(Gdk.DragAction.MOVE)
        drag_src.connect(
            "prepare",
            lambda _src, _x, _y, a=aid: Gdk.ContentProvider.new_for_value(
                GObject.Value(GObject.TYPE_STRING, a)
            ),
        )

        def _on_drag_begin(src, _drag):
            row.add_css_class("nca-dragging")
            try:
                paintable = Gtk.WidgetPaintable.new(row)
                src.set_icon(paintable, 24, max(12, row.get_height() // 2))
            except Exception:
                pass

        drag_src.connect("drag-begin", _on_drag_begin)
        drag_src.connect("drag-end", lambda *_a: (row.remove_css_class("nca-dragging"), self._stop_autoscroll()))
        drag_src.connect("drag-cancel", lambda *_a: (row.remove_css_class("nca-dragging"), self._stop_autoscroll(), False)[2])
        row.add_controller(drag_src)

        drop_tgt = Gtk.DropTarget.new(GObject.TYPE_STRING, Gdk.DragAction.MOVE)

        def _clear_indicator():
            row.remove_css_class("nca-drop-before")
            row.remove_css_class("nca-drop-after")

        def _update_indicator(_tgt, _x, y):
            h = row.get_height() or 1
            if y < h / 2.0:
                row.add_css_class("nca-drop-before")
                row.remove_css_class("nca-drop-after")
            else:
                row.add_css_class("nca-drop-after")
                row.remove_css_class("nca-drop-before")
            return Gdk.DragAction.MOVE

        def _on_drop(_tgt, value, _x, y):
            _clear_indicator()
            self._stop_autoscroll()
            if not isinstance(value, str) or value == aid:
                return False
            h = row.get_height() or 1
            place_after = y >= (h / 2.0)
            self._on_drop_reorder(value, aid, place_after)
            return True

        drop_tgt.connect("enter", _update_indicator)
        drop_tgt.connect("motion", _update_indicator)
        drop_tgt.connect("leave", lambda *_a: _clear_indicator())
        drop_tgt.connect("drop", _on_drop)
        row.add_controller(drop_tgt)

    def _on_drop_reorder(self, src_id, target_id, place_after):
        actions = self.manager.config.get("actions", [])
        self.manager.config["actions"] = reorder_actions_by_drop(
            actions, src_id, target_id, place_after=place_after
        )
        self.manager.save()
        GLib.idle_add(self._refresh_list_idle)

    def _refresh_list_idle(self):
        if not self.closed:
            self.refresh_list()
        return False

    def refresh_list(self):
        if self.closed:
            return
        self.manager.reload_if_changed()
        for row in self.item_rows:
            self.actions_group.remove(row)
        self.item_rows.clear()

        actions = self.manager.config.get("actions", [])
        has_items = len(actions) > 0
        self.empty_status.set_visible(not has_items)
        self.actions_group.set_visible(has_items)
        if not has_items:
            return

        for act in actions:
            aid = act["id"]
            title_txt = (
                f"{act['submenu']} › {act['label']}" if act.get("submenu") else act["label"]
            )
            row = Adw.ActionRow(
                title=GLib.markup_escape_text(title_txt),
                subtitle=GLib.markup_escape_text(self._summarize_action(act)),
                activatable=True,
            )
            row.connect("activated", lambda _r, a=act: self._open_editor(a))
            self._attach_row_dnd(row, aid)

            sw = Gtk.Switch()
            sw.set_active(bool(act.get("enabled", True)))
            sw.set_valign(Gtk.Align.CENTER)
            sw.set_tooltip_text(_("tip_toggle"))
            sw.connect("state-set", self._on_toggle_enabled, aid)
            row.add_suffix(sw)

            edit_btn = Gtk.Button.new_from_icon_name("document-edit-symbolic")
            edit_btn.add_css_class("flat")
            edit_btn.add_css_class("nca-row-btn")
            edit_btn.set_valign(Gtk.Align.CENTER)
            edit_btn.set_tooltip_text(_("tip_edit"))
            edit_btn.connect("clicked", lambda _b, a=act: self._open_editor(a))
            row.add_suffix(edit_btn)

            dup_btn = Gtk.Button.new_from_icon_name("edit-copy-symbolic")
            dup_btn.add_css_class("flat")
            dup_btn.add_css_class("nca-row-btn")
            dup_btn.set_valign(Gtk.Align.CENTER)
            dup_btn.set_tooltip_text(_("tip_duplicate"))
            dup_btn.connect("clicked", lambda _b, a=act: self._duplicate_action(a))
            row.add_suffix(dup_btn)

            del_btn = Gtk.Button.new_from_icon_name("user-trash-symbolic")
            del_btn.add_css_class("flat")
            del_btn.add_css_class("nca-row-btn")
            del_btn.set_valign(Gtk.Align.CENTER)
            del_btn.set_tooltip_text(_("tip_delete"))
            del_btn.connect("clicked", lambda _b, a=act: self._confirm_delete(a))
            row.add_suffix(del_btn)

            self.actions_group.add(row)
            self.item_rows.append(row)

    def _on_toggle_enabled(self, _sw, state, aid):
        for act in self.manager.config.get("actions", []):
            if act["id"] == aid:
                act["enabled"] = bool(state)
                self.manager.save()
                break
        return False

    def _open_editor(self, action):
        dlg = ActionEditorWindow(self, action=action, on_save=self._on_action_saved)
        dlg.present()

    def _on_action_saved(self, act, is_new):
        actions = self.manager.config.setdefault("actions", [])
        if is_new:
            existing_ids = {a["id"] for a in actions}
            while act["id"] in existing_ids:
                act["id"] = generate_action_id()
            actions.append(act)
        else:
            replaced = False
            for i, old in enumerate(actions):
                if old["id"] == act["id"]:
                    actions[i] = act
                    replaced = True
                    break
            if not replaced:
                actions.append(act)
        self.manager.save()
        self.refresh_list()

    def _add_template(self, idx):
        if idx < 0 or idx >= len(self._templates):
            return
        tpl = dict(self._templates[idx])
        tpl["id"] = generate_action_id()
        # Apre l'editor precompilato così l'utente può rivedere o personalizzare prima di salvare
        dlg = ActionEditorWindow(self, action=tpl, on_save=lambda a, _n: self._on_action_saved(a, True))
        dlg.set_title(_("editor_title_new"))
        dlg.is_new = True
        dlg.present()

    def _duplicate_action(self, act):
        dup = dict(act)
        dup["id"] = generate_action_id()
        dup["label"] = f"{act['label']} {_('copy_suffix')}"
        self.manager.config.setdefault("actions", []).append(dup)
        self.manager.save()
        self.refresh_list()

    def _confirm_delete(self, act):
        dlg = Adw.AlertDialog.new(
            _("delete_title"),
            _("delete_body", label=act["label"]),
        )
        dlg.add_response("cancel", _("btn_cancel"))
        dlg.add_response("delete", _("btn_delete"))
        dlg.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)
        dlg.set_default_response("cancel")
        dlg.connect("response", self._on_delete_response, act["id"])
        dlg.present(self)

    def _on_delete_response(self, _dlg, response, aid):
        if response != "delete":
            return
        self.manager.config["actions"] = [
            a for a in self.manager.config.get("actions", []) if a["id"] != aid
        ]
        self.manager.save()
        self.refresh_list()

    def _json_dialog(self, title):
        dlg = Gtk.FileDialog.new()
        dlg.set_title(title)
        flt = Gtk.FileFilter.new()
        flt.set_name(_("json_filter"))
        flt.add_pattern("*.json")
        flt.add_mime_type("application/json")
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(flt)
        dlg.set_filters(filters)
        return dlg

    def _on_import_clicked(self):
        dlg = self._json_dialog(_("import_title"))
        dlg.open(self, None, self._on_import_done)

    def _on_import_done(self, dlg, res):
        try:
            gfile = dlg.open_finish(res)
        except Exception:
            return
        path = gfile.get_path() if gfile else None
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, list):
                raw = {"version": 1, "actions": raw}
            imported = normalize_config(raw)["actions"]
            actions = self.manager.config.setdefault("actions", [])
            existing_ids = {a["id"] for a in actions}
            for act in imported:
                while act["id"] in existing_ids:
                    act["id"] = generate_action_id()
                existing_ids.add(act["id"])
                actions.append(act)
            self.manager.save()
            self.refresh_list()
            self._toast(_("toast_imported", count=len(imported)))
        except Exception as e:
            self._toast(_("toast_error", error=str(e)))

    def _on_export_clicked(self):
        dlg = self._json_dialog(_("export_title"))
        dlg.set_initial_name("nautilus-custom-actions.json")
        dlg.save(self, None, self._on_export_done)

    def _on_export_done(self, dlg, res):
        try:
            gfile = dlg.save_finish(res)
        except Exception:
            return
        path = gfile.get_path() if gfile else None
        if not path:
            return
        try:
            if save_config(self.manager.config, path=path):
                self._toast(_("toast_exported", count=len(self.manager.config.get("actions", []))))
        except Exception as e:
            self._toast(_("toast_error", error=str(e)))

    def _on_open_config_dir(self):
        os.makedirs(CONFIG_DIR, exist_ok=True)
        try:
            subprocess.Popen(
                ["xdg-open", CONFIG_DIR],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except Exception as e:
            self._toast(_("toast_error", error=str(e)))


# --- gestore globale ------------------------------------------------------------------


class CustomActionsManager:
    def __init__(self, config_path=CONFIG_PATH, auto_attach=True):
        self.config_path = config_path
        self.config = load_config(self.config_path)
        self._config_mtime = self._stat_mtime()
        self.app = None
        self.windows = {}
        self.prefs_window = None
        self.css_installed = False
        self._attach_source = 0
        if auto_attach:
            self._attach_source = GLib.idle_add(self.attach_to_app)

    def _stat_mtime(self):
        try:
            return os.stat(self.config_path).st_mtime_ns
        except OSError:
            return 0

    def reload_if_changed(self):
        mtime = self._stat_mtime()
        if mtime != self._config_mtime:
            self.config = load_config(self.config_path)
            self._config_mtime = mtime
            log("config ricaricata da disco, azioni:", len(self.config.get("actions", [])))

    def save(self):
        if save_config(self.config, self.config_path):
            self._config_mtime = self._stat_mtime()

    def install_css(self):
        if self.css_installed:
            return
        display = Gdk.Display.get_default()
        if display is None:
            return
        provider = Gtk.CssProvider()
        provider.load_from_string(PREFS_CSS)
        Gtk.StyleContext.add_provider_for_display(
            display,
            provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )
        self.css_installed = True

    def attach_to_app(self):
        self._attach_source = 0
        app = Gio.Application.get_default()
        if app is None:
            self._attach_source = GLib.timeout_add(150, self.attach_to_app)
            return False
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
            self.windows[key] = win
            act = Gio.SimpleAction.new("nca-configure", None)
            act.connect("activate", lambda *_, w=win: self.open_prefs(w))
            if hasattr(win, "add_action"):
                win.add_action(act)
            inject_view_menu_action(win, "nca-configure", _("menu_configure"))
            log("agganciato a NautilusWindow", id(win))
        except Exception as e:
            log("errore attach_window:", repr(e))

    def on_window_removed(self, _app, win):
        self.windows.pop(hash(win), None)

    def open_prefs(self, parent=None):
        self.install_css()
        if self.prefs_window is not None and not self.prefs_window.closed:
            self.prefs_window.refresh_list()
            self.prefs_window.present()
            return
        self.prefs_window = CustomActionsWindow(self, parent=parent)
        self.prefs_window.present()

    def on_prefs_closed(self, win):
        if self.prefs_window is win:
            self.prefs_window = None


_manager = None


def manager():
    global _manager
    if _manager is None:
        _manager = CustomActionsManager()
    return _manager


# --- estensione ufficiale Nautilus 4.1 MenuProvider -----------------------------------


class NautilusCustomActionsExtension(GObject.GObject, Nautilus.MenuProvider):
    def __init__(self):
        super().__init__()
        manager()

    def get_file_items(self, files):
        if not files:
            return []
        mgr = manager()
        mgr.reload_if_changed()
        actions = mgr.config.get("actions", [])
        if not actions:
            return []
        targets = [describe_nautilus_file(f) for f in files]
        return build_nautilus_menu_items(actions, targets, is_background=False)

    def get_background_items(self, current_folder):
        if current_folder is None:
            return []
        mgr = manager()
        mgr.reload_if_changed()
        actions = mgr.config.get("actions", [])
        if not actions:
            return []
        targets = [describe_nautilus_file(current_folder)]
        return build_nautilus_menu_items(actions, targets, is_background=True)


# --- esecuzione standalone del configuratore ------------------------------------------


def main():
    app = Adw.Application(application_id="io.github.ihpled.NautilusCustomActions")

    def _on_activate(_app):
        mgr = manager()
        mgr.install_css()
        win = CustomActionsWindow(mgr)
        win.set_application(app)
        win.present()

    app.connect("activate", _on_activate)
    return app.run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
