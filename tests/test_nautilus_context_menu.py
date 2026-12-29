import os
import sys
import tempfile
import unittest

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")
gi.require_version("GLib", "2.0")
from gi.repository import Adw, Gio, GLib, Gtk  # type: ignore  # noqa: E402

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "extensions")))
import nautilus_context_menu as ncm


def _flatten_menu(menu):
    """Converte un `Gio.MenuModel` in lista strutturata leggibile per asserzioni nei test."""
    out = []
    for i in range(menu.get_n_items()):
        sec = menu.get_item_link(i, Gio.MENU_LINK_SECTION)
        if sec is not None:
            out.append(("section", _flatten_menu(sec)))
            continue
        sub = menu.get_item_link(i, Gio.MENU_LINK_SUBMENU)
        lbl_v = menu.get_item_attribute_value(i, "label", None)
        act_v = menu.get_item_attribute_value(i, "action", None)
        lbl = lbl_v.get_string() if lbl_v is not None else None
        act = act_v.get_string() if act_v is not None else None
        if sub is not None:
            out.append(("submenu", lbl, act, _flatten_menu(sub)))
        else:
            out.append(("item", lbl, act))
    return out


def _build_sample_nautilus_menu():
    root = Gio.Menu()

    native_sec = Gio.Menu()
    native_sec.append("_Open", "view.open")
    native_sec.append("_Compress…", "view.compress")
    root.append_section(None, native_sec)

    ext_sec = Gio.Menu()
    ext_sec.append("Open in VS Code", "view.extension_extensions_0_VSCodeOpen%3A%3AOpen")
    ext_sec.append("Bulk Rename…", "view.extension_extensions_1_NautilusBulkRename%3A%3AOpen")
    ext_sec.append("Compare", "view.extension_extensions_2_NautilusCompare%3A%3ACompareSelected")
    sub = Gio.Menu()
    sub.append("🔴 Red", "view.extension_sub_0_Red")
    tags_it = Gio.MenuItem.new("Color Tags", "view.extension_extensions_3_NautilusColorTags%3A%3AMenu")
    tags_it.set_submenu(sub)
    ext_sec.append_item(tags_it)
    root.append_section(None, ext_sec)

    return root


class PureLogicTests(unittest.TestCase):
    def test_clean_mnemonic_and_canonical_id(self):
        self.assertEqual(ncm.clean_mnemonic_label("_Rename"), "Rename")
        self.assertEqual(ncm.clean_mnemonic_label("Save __As"), "Save _As")

        self.assertEqual(
            ncm.canonical_item_id("view.extension_extensions_2_NautilusBulkRename%3A%3AOpen"),
            ("ext:NautilusBulkRename::Open", "extension"),
        )
        self.assertEqual(
            ncm.canonical_item_id("view.extension_extensions_1_CustomActions%3A%3Acopy_full_path%3A%3Abg"),
            ("ext:CustomActions::copy_full_path", "extension"),
        )
        self.assertEqual(
            ncm.canonical_item_id("view.compress"),
            ("native:view.compress", "native"),
        )
        self.assertEqual(
            ncm.canonical_item_id(None, label="_Scripts", has_submenu=True),
            ("submenu:Scripts", "submenu"),
        )

    def test_config_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "config.json")
            self.assertEqual(ncm.load_config(p), ncm.default_config())
            cfg = ncm.default_config()
            cfg["modifier"] = "alt"
            cfg["advanced_display"] = "submenu"
            cfg["order"] = ["ext:A", "ext:B"]
            cfg["visibility"] = {"ext:B": "advanced", "ext:C": "hidden", "ext:A": "normal"}
            cfg["placement"] = {"ext:A": "open"}
            cfg["known_items"] = {"ext:A": {"label": "Item A", "kind": "extension"}}
            ncm.save_config(cfg, p)
            loaded = ncm.load_config(p)
            self.assertEqual(loaded["modifier"], "alt")
            self.assertEqual(loaded["advanced_display"], "submenu")
            self.assertEqual(loaded["order"], ["ext:A", "ext:B"])
            # "normal" non viene salvato nel dict visibility (default implicito)
            self.assertEqual(loaded["visibility"], {"ext:B": "advanced", "ext:C": "hidden"})
            self.assertEqual(loaded["placement"], {"ext:A": "open"})
            self.assertEqual(loaded["known_items"], {"ext:A": {"label": "Item A", "kind": "extension"}})

    def test_move_item_in_order(self):
        order = ["native:view.open", "ext:A", "ext:B", "ext:C"]
        vis = ["ext:A", "ext:B", "ext:C"]
        order2 = ncm.move_item_in_order(order, vis, "ext:C", -1)
        self.assertEqual(order2, ["native:view.open", "ext:A", "ext:C", "ext:B"])
        order3 = ncm.move_item_in_order(order2, ["ext:A", "ext:C", "ext:B"], "ext:A", +1)
        self.assertEqual(order3, ["native:view.open", "ext:C", "ext:A", "ext:B"])

        # Drag & drop: sposta ext:C prima di ext:A, poi ext:A dopo ext:B
        dnd1 = ncm.reorder_item_by_drop(order, vis, "ext:C", "ext:A", place_after=False)
        self.assertEqual(dnd1, ["native:view.open", "ext:C", "ext:A", "ext:B"])
        dnd2 = ncm.reorder_item_by_drop(dnd1, ["ext:C", "ext:A", "ext:B"], "ext:A", "ext:B", place_after=True)
        self.assertEqual(dnd2, ["native:view.open", "ext:C", "ext:B", "ext:A"])

    def test_transform_menu_mode_a_inline_and_submenu(self):
        orig = _build_sample_nautilus_menu()
        cfg = ncm.default_config()
        cfg["order"] = [
            "ext:NautilusColorTags::Menu",
            "ext:NautilusBulkRename::Open",
            "ext:VSCodeOpen::Open",
        ]
        cfg["visibility"] = {
            "ext:NautilusBulkRename::Open": "advanced",
            "ext:NautilusCompare::CompareSelected": "hidden",
        }

        # 1. Clic destro normale (modifier_held=False): Bulk Rename nascosto, Compare nascosto, ordine rispettato
        normal_menu, discovered = ncm.transform_menu_model(orig, cfg, modifier_held=False, lang="en")
        self.assertEqual(len(discovered), 6)
        flat_normal = _flatten_menu(normal_menu)
        ext_section = flat_normal[1][1]
        self.assertEqual(
            [e[1] for e in ext_section],
            ["Color Tags", "Open in VS Code"],
        )
        # Il sottomenu di Color Tags viene preservato intatto
        self.assertEqual(ext_section[0][0], "submenu")
        self.assertEqual(len(ext_section[0][3]), 1)

        # 2. Shift + Clic destro (inline): Bulk Rename ricompare nella posizione ordinata (#2)
        shift_inline, _ = ncm.transform_menu_model(orig, cfg, modifier_held=True, lang="en")
        ext_section_shift = _flatten_menu(shift_inline)[1][1]
        self.assertEqual(
            [e[1] for e in ext_section_shift],
            ["Color Tags", "Bulk Rename…", "Open in VS Code"],
        )

        # 3. Shift + Clic destro (submenu): Bulk Rename finisce nel sottomenu "Advanced"
        cfg["advanced_display"] = "submenu"
        shift_sub, _ = ncm.transform_menu_model(orig, cfg, modifier_held=True, lang="en")
        flat_sub = _flatten_menu(shift_sub)
        self.assertEqual(len(flat_sub), 3)
        adv_sec = flat_sub[2][1]
        self.assertEqual(adv_sec[0][0], "submenu")
        self.assertEqual(adv_sec[0][1], "Advanced")
        self.assertEqual([e[1] for e in adv_sec[0][3]], ["Bulk Rename…"])

    def test_separators_split_and_auto_clean(self):
        orig = _build_sample_nautilus_menu()
        cfg = ncm.default_config()
        # Separatore iniziale (vuoto sopra), due separatori adiacenti, uno valido, uno finale
        cfg["order"] = [
            "sep:0",
            "ext:NautilusColorTags::Menu",
            "sep:1",
            "sep:2",
            "ext:NautilusBulkRename::Open",
            "ext:VSCodeOpen::Open",
            "sep:3",
        ]
        cfg["visibility"] = {
            "ext:NautilusCompare::CompareSelected": "hidden",
            "ext:NautilusBulkRename::Open": "advanced",
        }

        # Clic destro normale: [native] | [Color Tags] | [Open in VS Code] -> sezioni sorelle di livello 1
        normal_menu, _ = ncm.transform_menu_model(orig, cfg, modifier_held=False, lang="en")
        top = _flatten_menu(normal_menu)
        self.assertEqual(len(top), 3)
        self.assertEqual(top[1][0], "section")
        self.assertEqual([e[1] for e in top[1][1]], ["Color Tags"])
        self.assertEqual(top[2][0], "section")
        self.assertEqual([e[1] for e in top[2][1]], ["Open in VS Code"])

        # Se anche VS Code viene nascosto -> resta 1 solo gruppo -> niente separatore pendente!
        cfg["visibility"]["ext:VSCodeOpen::Open"] = "hidden"
        one_group, _ = ncm.transform_menu_model(orig, cfg, modifier_held=False, lang="en")
        top_one = _flatten_menu(one_group)
        self.assertEqual(len(top_one), 2)
        self.assertEqual([e[1] for e in top_one[1][1]], ["Color Tags"])

        # Con Shift premuto ricompare Bulk Rename -> torna lo split in 2 sezioni sorelle!
        with_shift, _ = ncm.transform_menu_model(orig, cfg, modifier_held=True, lang="en")
        top_shift = _flatten_menu(with_shift)
        self.assertEqual(len(top_shift), 3)
        self.assertEqual([e[1] for e in top_shift[1][1]], ["Color Tags"])
        self.assertEqual([e[1] for e in top_shift[2][1]], ["Bulk Rename…"])

    def test_move_items_into_open_submenu_native_and_fallback(self):
        # 1) Menu con sottomenu nativo `open_in_view_submenu` (come su cartella)
        root = Gio.Menu()
        sec_open = Gio.Menu()
        native_open_sub = Gio.Menu()
        s_nav = Gio.Menu()
        s_nav.append("Open", "view.open-with-default-application")
        s_nav.append("Open in New _Tab", "view.open-item-new-tab")
        native_open_sub.append_section(None, s_nav)
        open_item = Gio.MenuItem.new_submenu("_Open", native_open_sub)
        open_item.set_attribute_value("nautilus-menu-item", GLib.Variant("s", "open_in_view_submenu"))
        sec_open.append_item(open_item)
        root.append_section(None, sec_open)

        sec_ext = Gio.Menu()
        sec_ext.append("Open in Ghostty", "view.extension_extensions_0_Ghostty%3A%3Aopen")
        sec_ext.append("Open in VS Code", "view.extension_extensions_1_CustomActions%3A%3Avscode")
        sec_ext.append("Calculate Exact Size", "view.extension_extensions_2_FolderSize%3A%3AExact")
        root.append_section(None, sec_ext)

        cfg = ncm.default_config()
        cfg["order"] = [
            "ext:CustomActions::vscode",
            "ext:Ghostty::open",
            "ext:FolderSize::Exact",
        ]
        cfg["placement"] = {
            "ext:Ghostty::open": "open",
            "ext:CustomActions::vscode": "open",
        }
        cfg["visibility"] = {
            "ext:Ghostty::open": "advanced",
        }

        # Senza Shift: solo VS Code entra nel sottomenu nativo Open (in nuova sezione),
        # Ghostty (advanced) è nascosta, Calculate Exact Size resta al top-level!
        m_norm, _ = ncm.transform_menu_model(root, cfg, modifier_held=False, lang="en")
        flat = _flatten_menu(m_norm)
        # Il modello originale NON deve essere stato mutato
        self.assertEqual(native_open_sub.get_n_items(), 1)
        open_sub_node = flat[0][1][0]
        self.assertEqual(open_sub_node[0], "submenu")
        # 1 sezione nativa + 1 sezione aggiunta con Open in VS Code
        self.assertEqual(len(open_sub_node[3]), 2)
        self.assertEqual([x[1] for x in open_sub_node[3][1][1]], ["Open in VS Code"])
        # Nella sezione estensioni resta solo Calculate Exact Size
        self.assertEqual([x[1] for x in flat[1][1]], ["Calculate Exact Size"])

        # Con Shift: dentro Open compaiono sia VS Code sia Ghostty (nell'ordine configurato!)
        m_shift, _ = ncm.transform_menu_model(root, cfg, modifier_held=True, lang="en")
        open_sub_shift = _flatten_menu(m_shift)[0][1][0]
        self.assertEqual(
            [x[1] for x in open_sub_shift[3][1][1]],
            ["Open in VS Code", "Open in Ghostty"],
        )

        # 2) Menu sfondo / 3-dots (`current-view-menu`): item diretti nel root (New Folder…, Open With…)
        #    seguiti da sezione Paste/Select All -> Open › deve andare subito dopo "Open With…"
        bg = Gio.Menu()
        bg.append("New Folder…", "view.new-folder")
        bg.append("Open With…", "view.open-current-directory-with-other-application")
        bg_paste = Gio.Menu()
        bg_paste.append("Paste", "view.paste")
        bg.append_section(None, bg_paste)
        bg_ext = Gio.Menu()
        bg_ext.append("Open in Ghostty", "view.extension_background_0_Ghostty%3A%3Aopen")
        bg_ext.append("Open in VS Code", "view.extension_background_1_CustomActions%3A%3Avscode")
        bg_ext.append("Remember View", "view.extension_background_2_FolderView%3A%3ARemember")
        bg.append_section(None, bg_ext)

        m_bg, _ = ncm.transform_menu_model(bg, cfg, modifier_held=True, lang="en")
        bg_flat = _flatten_menu(m_bg)
        # Item diretti in cima: New Folder…, Open With…, Open › (subito dopo Open With…!)
        self.assertEqual(bg_flat[0][1], "New Folder…")
        self.assertEqual(bg_flat[1][1], "Open With…")
        self.assertEqual(bg_flat[2][0], "submenu")
        self.assertEqual(bg_flat[2][1], "Open")
        self.assertEqual([x[1] for x in bg_flat[2][3]], ["Open in VS Code", "Open in Ghostty"])
        # Sezione Paste invariata e sezione estensioni con solo Remember View
        self.assertEqual([x[1] for x in bg_flat[3][1]], ["Paste"])
        self.assertEqual([x[1] for x in bg_flat[4][1]], ["Remember View"])

        # 3) File singolo: Nautilus marca `open_in_view_submenu` con hidden-when="action-missing"
        #    -> inserisce il sottomenu "Open" visibile nella PRIMA sezione, nello stesso punto delle directory!
        file_root = Gio.Menu()
        f_sec_open = Gio.Menu()
        f_sec_open.append("Open With…", "view.open-with-other-application")
        hidden_open_item = Gio.MenuItem.new_submenu("_Open", native_open_sub)
        hidden_open_item.set_attribute_value("nautilus-menu-item", GLib.Variant("s", "open_in_view_submenu"))
        hidden_open_item.set_attribute_value("hidden-when", GLib.Variant("s", "action-missing"))
        f_sec_open.append_item(hidden_open_item)
        f_sec_open.append_submenu("_Scripts", Gio.Menu())
        file_root.append_section(None, f_sec_open)
        file_root.append_section(None, sec_ext)

        m_file, _ = ncm.transform_menu_model(file_root, cfg, modifier_held=True, lang="en")
        f_flat = _flatten_menu(m_file)
        # Prima sezione: Open With…, Open › (subito qui!), hidden _Open, _Scripts
        f_top = f_flat[0][1]
        self.assertEqual(f_top[0][1], "Open With…")
        self.assertEqual(f_top[1][0], "submenu")
        self.assertEqual(f_top[1][1], "Open")
        self.assertEqual([x[1] for x in f_top[1][3]], ["Open in VS Code", "Open in Ghostty"])
        # Sezione estensioni: solo Calculate Exact Size
        self.assertEqual([x[1] for x in f_flat[1][1]], ["Calculate Exact Size"])

    def test_record_discovered_contexts_and_separator_helpers(self):
        cfg = ncm.default_config()
        self.assertTrue(
            ncm.record_discovered_items(
                cfg, [("ext:A", "Action A", "extension")], context_tag="file"
            )
        )
        self.assertTrue(
            ncm.record_discovered_items(
                cfg, [("ext:A", "Action A", "extension")], context_tag="folder"
            )
        )
        self.assertEqual(cfg["known_items"]["ext:A"]["contexts"], ["file", "folder"])

        order, sep1 = ncm.add_separator_to_order([], ["ext:A", "ext:B"])
        self.assertEqual(order, ["ext:A", sep1, "ext:B"])
        self.assertEqual(ncm.remove_separator_from_order(order, sep1), ["ext:A", "ext:B"])

        # Autoscroll durante drag & drop vicino ai bordi
        self.assertLess(ncm.compute_autoscroll_step(5.0, 500.0), 0.0)
        self.assertGreater(ncm.compute_autoscroll_step(495.0, 500.0), 0.0)
        self.assertEqual(ncm.compute_autoscroll_step(250.0, 500.0), 0.0)
        self.assertLess(
            ncm.compute_autoscroll_step(2.0, 500.0), ncm.compute_autoscroll_step(50.0, 500.0)
        )


class FakeManager:
    def __init__(self, cfg, last_menu_ids=None, last_menu_label=None):
        self.config = cfg
        self.saved_count = 0
        self.last_menu_ids = last_menu_ids or []
        self.last_menu_label = last_menu_label

    def save(self):
        self.saved_count += 1

    def on_prefs_closed(self, _win):
        pass


class GtkIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Gtk.init()
        Adw.init()

    def test_prefs_window_last_menu_separators_and_reorder(self):
        cfg = ncm.default_config()
        cfg["known_items"] = {
            "ext:A": {"label": "Alpha Action", "kind": "extension", "contexts": ["file"]},
            "ext:B": {"label": "Beta Action", "kind": "extension", "contexts": ["file", "folder"]},
            "ext:C": {"label": "Folder Only", "kind": "extension", "contexts": ["folder"]},
            "native:view.compress": {"label": "Compress…", "kind": "native", "contexts": ["file"]},
        }
        # Di default mostra "Ultimo menu" nell'ESATTO ordine reale di last_menu_ids (anche se non alfabetico!)
        mgr = FakeManager(
            cfg, last_menu_ids=["ext:B", "ext:A", "native:view.compress"], last_menu_label="README.md"
        )
        win = ncm.ContextMenuPrefsWindow(mgr)
        self.assertEqual(win.scope_mode, "last")
        self.assertEqual(win._visible_ordered_ids(), ["ext:B", "ext:A"])

        # Sposta Alpha prima di Beta via drag & drop -> ordine diventa A, B
        win._on_drop_reorder("ext:A", "ext:B", place_after=False)
        ctx = GLib.MainContext.default()
        while ctx.pending():
            ctx.iteration(False)
        self.assertEqual(win._visible_ordered_ids(), ["ext:A", "ext:B"])
        self.assertGreater(mgr.saved_count, 0)

        # Aggiungi separatore -> compare tra A e B
        win._on_add_separator(None)
        vis = win._visible_ordered_ids()
        self.assertEqual(len(vis), 3)
        self.assertTrue(ncm.is_separator_id(vis[1]))

        # Rimuovi separatore
        win._on_remove_separator(None, vis[1])
        self.assertEqual(win._visible_ordered_ids(), ["ext:A", "ext:B"])

        # Passa a "Tutte rilevate" + mostra native -> include C e native:view.compress
        win.scope_mode = "all"
        win.show_native = True
        win.refresh_list()
        self.assertEqual(len(win.item_rows), 4)

        win.destroy()

    def test_reusable_pathbar_popover_respects_shift_toggle(self):
        # Costruisce un modello stile ellipsis pathbar (current-dir-menu)
        orig = Gio.Menu()
        sec_nav = Gio.Menu()
        sec_nav.append("Paste", "view.paste")
        sec_nav.append("Properties", "view.current-directory-properties")
        orig.append_section(None, sec_nav)
        sec_ext = Gio.Menu()
        sec_ext.append("Copy Full Path", "view.extension_background_0_CustomActions%3A%3Acopy_full_path")
        sec_ext.append("Open in VS Code", "view.extension_background_1_CustomActions%3A%3Aopen_vscode")
        orig.append_section(None, sec_ext)

        self.assertTrue(ncm._menu_looks_like_folder_context_menu(orig))

        # Simula il popover riutilizzato (senza Shift -> con Shift -> senza Shift)
        pop = Gtk.PopoverMenu.new_from_model(orig)
        mgr = ncm.ContextMenuManager.__new__(ncm.ContextMenuManager)
        mgr.config = ncm.default_config()
        mgr.config["visibility"] = {"ext:CustomActions::copy_full_path": "advanced"}
        mgr.prefs_window = None
        mgr.save_source = 0
        mgr.schedule_save = lambda: None
        mgr.last_click_ts = 0.0
        mgr.last_click_mods = ncm.Gdk.ModifierType(0)

        def _all_labels(menu):
            out = []
            for entry in _flatten_menu(menu):
                if entry[0] == "section":
                    for sub in entry[1]:
                        if sub[0] == "item":
                            out.append(sub[1])
                elif entry[0] == "item":
                    out.append(entry[1])
            return out

        orig_find = ncm._find_context_menu_host
        ncm._find_context_menu_host = lambda _w: (pop, True)
        try:
            # 1) Apertura normale (senza Shift): Copy Full Path nascosta
            mgr.is_modifier_active = lambda: False
            mgr._on_widget_show(pop)
            labels_normal = _all_labels(pop.get_menu_model())
            self.assertNotIn("Copy Full Path", labels_normal)
            self.assertIn("Open in VS Code", labels_normal)
            self.assertEqual(mgr.last_menu_context, "background")

            # 2) Riapertura dello STESSO popover con Shift: Copy Full Path ricompare!
            mgr.is_modifier_active = lambda: True
            mgr._on_widget_show(pop)
            labels_shift = _all_labels(pop.get_menu_model())
            self.assertIn("Copy Full Path", labels_shift)
            self.assertIn("Open in VS Code", labels_shift)

            # 3) Terza apertura senza Shift: sparisce di nuovo!
            mgr.is_modifier_active = lambda: False
            mgr._on_widget_show(pop)
            labels_normal2 = _all_labels(pop.get_menu_model())
            self.assertNotIn("Copy Full Path", labels_normal2)
        finally:
            ncm._find_context_menu_host = orig_find


if __name__ == "__main__":
    unittest.main()
