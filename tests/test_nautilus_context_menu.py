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
            cfg["known_items"] = {"ext:A": {"label": "Item A", "kind": "extension"}}
            ncm.save_config(cfg, p)
            loaded = ncm.load_config(p)
            self.assertEqual(loaded["modifier"], "alt")
            self.assertEqual(loaded["advanced_display"], "submenu")
            self.assertEqual(loaded["order"], ["ext:A", "ext:B"])
            # "normal" non viene salvato nel dict visibility (default implicito)
            self.assertEqual(loaded["visibility"], {"ext:B": "advanced", "ext:C": "hidden"})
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

        # Clic destro normale: [Color Tags] | [Open in VS Code] -> esattamente 2 sotto-sezioni, niente vuote
        normal_menu, _ = ncm.transform_menu_model(orig, cfg, modifier_held=False, lang="en")
        ext_sec = _flatten_menu(normal_menu)[1][1]
        self.assertEqual(len(ext_sec), 2)
        self.assertEqual(ext_sec[0][0], "section")
        self.assertEqual([e[1] for e in ext_sec[0][1]], ["Color Tags"])
        self.assertEqual(ext_sec[1][0], "section")
        self.assertEqual([e[1] for e in ext_sec[1][1]], ["Open in VS Code"])

        # Se anche VS Code viene nascosto -> resta 1 solo gruppo -> niente separatore pendente!
        cfg["visibility"]["ext:VSCodeOpen::Open"] = "hidden"
        one_group, _ = ncm.transform_menu_model(orig, cfg, modifier_held=False, lang="en")
        ext_sec_one = _flatten_menu(one_group)[1][1]
        self.assertEqual(len(ext_sec_one), 1)
        self.assertEqual(ext_sec_one[0][1], "Color Tags")

        # Con Shift premuto ricompare Bulk Rename -> torna lo split in 2 sezioni!
        with_shift, _ = ncm.transform_menu_model(orig, cfg, modifier_held=True, lang="en")
        ext_sec_shift = _flatten_menu(with_shift)[1][1]
        self.assertEqual(len(ext_sec_shift), 2)
        self.assertEqual([e[1] for e in ext_sec_shift[0][1]], ["Color Tags"])
        self.assertEqual([e[1] for e in ext_sec_shift[1][1]], ["Bulk Rename…"])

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


if __name__ == "__main__":
    unittest.main()
