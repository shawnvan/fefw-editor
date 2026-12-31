"""Architectural, DAG, property-setter, facade-identity, and CI-manifest guards for Phase 5D.

Contains zero real game data and performs zero writes inside the repository.
"""
from __future__ import annotations

import ast
import inspect
from pathlib import Path
import re
import subprocess
import sys
import typing
import unittest
from unittest import mock

import item_config as ic
import item_config_io as ic_io
import item_config_links as ic_links
import item_config_models as ic_models
import item_config_subtables as ic_sub
import item_config_ui as ic_ui
import item_config_ui_items as ic_ui_items
import item_config_ui_linked as ic_ui_linked
import item_config_ui_subtables as ic_ui_sub
from mod_ui_widgets import BaseModEditorFrame, ItemPickerDialog, SkillPickerDialog
import msbt
import skill_config as skc

ROOT = Path(__file__).resolve().parent

HEADLESS_LAYER_RANK: dict[str, int] = {
    "item_config_models": 0,
    "item_config_subtables": 1,
    "item_config_links": 1,
    "item_config_io": 1,
    "item_config": 2,
}

HEADLESS_MIXIN_MODULES = (
    "item_config_subtables",
    "item_config_links",
    "item_config_io",
)

HEADLESS_MODULES = tuple(HEADLESS_LAYER_RANK)

UI_LAYER_RANK: dict[str, int] = {
    "item_config_ui_items": 0,
    "item_config_ui_linked": 0,
    "item_config_ui_subtables": 0,
    "item_config_ui": 1,
}

UI_MIXIN_MODULES = (
    "item_config_ui_items",
    "item_config_ui_linked",
    "item_config_ui_subtables",
)

UI_MODULES = tuple(UI_LAYER_RANK)

NEW_ITEM_CONFIG_MODULES = (
    "item_config_models",
    "item_config_subtables",
    "item_config_links",
    "item_config_io",
    "item_config_ui_items",
    "item_config_ui_linked",
    "item_config_ui_subtables",
)

ALL_ITEM_CONFIG_MODULES = (*HEADLESS_MODULES, *UI_MODULES)

# Exact 5 @property descriptors (5 getters + 5 setters = 10 AST FunctionDefs) frozen from commit 43212b8.
EXPECTED_ITEM_SESSION_PROPERTIES: frozenset[str] = frozenset({
    "_item_dirty",
    "_legion_dirty",
    "_msg_dirty",
    "_skill_dirty",
    "_skill_msg_dirty",
})

# Exact 78 callable/static method names on ItemConfigSession (plus 5 properties = 88 AST FunctionDefs)
# excluding SkillSessionMixin, frozen from commit 43212b8.
EXPECTED_ITEM_SESSION_METHODS: frozenset[str] = frozenset({
    "__init__", "_baseline_matches_disk_patch", "_baseline_patch_obj", "_build_msg_baseline_patch",
    "_bump_file_rev", "_canonical_patch_hash", "_detect_mod_pack_root", "_dir_fs_id",
    "_doc_has_changes_vs_vanilla", "_ensure_dest_not_vanilla_file", "_ensure_not_vanilla_target",
    "_file_sha256_hex", "_find_msg_file", "_has_bin_diff", "_is_same_or_within_fs",
    "_load_json", "_load_legion_msgs", "_load_persons", "_load_spot_and_shop_names",
    "_msg_has_changes_vs_vanilla", "_read_doc_arg_segments", "_read_doc_texts",
    "_rebuild_baseline_maps", "_same_fs_entry", "_skill_msg_has_changes_vs_vanilla",
    "_snapshot_base_disk_shas", "_stage_g0_metadata", "_update_doc_msg_text",
    "_vanilla_baseline_dirs", "_vanilla_file_inodes", "add_lottery_row", "add_shop_row",
    "base_row_for", "category_table", "category_tag_label", "clone_item_row",
    "crest_weapon_analysis", "delete_added_item_row", "dirty_summary", "export_project",
    "export_romfs", "field_label", "find_item_references", "find_item_row",
    "find_legion_row", "find_shared_item_text_users", "fork_item_text_label",
    "has_unsaved_changes", "is_g0_mod", "item_help_preview", "item_name",
    "item_picker_entries", "items_table", "legion_name", "legion_table",
    "linked_entity_info", "lottery_group_label", "lottery_table", "msg_text",
    "remove_lottery_row", "remove_shop_row", "restore_deleted_item", "revert_item_row",
    "row_status", "save_to_mod_dir", "set_item_recoil_enabled", "set_msg_text",
    "shop_group_label", "shops_table", "skill_dirty_summary", "unsaved_summary",
    "update_item_row", "update_legion_row", "update_lottery_row", "update_shop_row",
    "update_value_row", "value_table", "vanilla_row_for",
})

# Exact 105 method names on ItemConfigEditorFrame frozen from commit 43212b8.
EXPECTED_ITEM_EDITOR_FRAME_METHODS: frozenset[str] = frozenset({
    "__init__", "_add_lottery_item", "_add_shop_item", "_apply_art_edit",
    "_apply_item_edit", "_apply_legion_edit", "_apply_lottery_edit", "_apply_shop_edit",
    "_apply_val_edit", "_build_item_linked_tab", "_build_item_main_tab", "_build_item_raw_tab",
    "_build_items_pane", "_build_lottery_pane", "_build_meta_pane", "_build_shops_pane",
    "_build_ui", "_clone_item", "_collect_item_form_updates", "_current_global_ref_id",
    "_delete_item", "_export_project", "_export_romfs", "_filter_raw_fields",
    "_guard_any_item_subview_draft", "_guard_item_switch_draft", "_has_art_draft",
    "_has_item_main_draft", "_has_legion_draft", "_has_lottery_draft", "_has_shop_draft",
    "_has_val_draft", "_init_items_sash", "_init_lottery_sash", "_init_shops_sash",
    "_is_cur_lot_group_dup", "_is_cur_shop_group_dup", "_load_item_tree_thumb",
    "_notify_data_changed", "_on_click_global_ref", "_on_item_icon_field_changed",
    "_on_item_select", "_on_lottery_group_select", "_on_lottery_item_select",
    "_on_shop_group_select", "_on_shop_item_select", "_on_subview_change", "_on_val_select",
    "_open_art_in_skill_editor", "_open_skill_sid_from_field", "_patch_art_snapshot_field",
    "_patch_item_snapshot_field", "_pick_legion_gambit", "_pick_lottery_item",
    "_pick_ref_item", "_pick_romfs_dir", "_pick_shop_item", "_pick_skill",
    "_populate_item_form", "_populate_linked_entity_tab", "_populate_local_fallback_item_refs",
    "_refresh_inline_item_refs", "_refresh_item_icon_combo_values", "_refresh_item_list",
    "_refresh_item_skill_and_ref_labels", "_refresh_lottery_groups", "_refresh_lottery_items",
    "_refresh_shop_groups", "_refresh_shop_items", "_refresh_value_and_category",
    "_remove_lottery_item", "_remove_shop_item", "_render_item_icon_preview",
    "_reset_item_filters", "_resolve_lottery_group", "_resolve_shop_group",
    "_revert_item", "_save_to_mod", "_snapshot_art_form", "_snapshot_item_form",
    "_snapshot_legion_form", "_snapshot_lottery_form", "_snapshot_shop_form",
    "_snapshot_val_form", "_sync_flag_checks_from_entry", "_sync_flag_entry_from_checks",
    "_toggle_creator_range", "_toggle_recoil", "_unlock_art_crest", "_update_dirty_lbl",
    "_var", "_warn_dup_group_readonly", "apply_theme", "has_linked_legion_item",
    "has_unapplied_draft", "has_unsaved_changes", "load_session", "on_global_ref_snapshot",
    "refresh_all_views", "select_item_by_id", "select_legion_by_id", "select_lottery_row",
    "select_shop_row", "set_romfs_dir", "set_session",
})

MODEL_REEXPORT_SYMBOLS: tuple[str, ...] = (
    "HERE",
    "DEFAULT_MYMOD_DIR",
    "ITEM_KIND_LABELS",
    "ITEM_USE_LABELS",
    "ITEM_FILTER_CATEGORIES",
    "classify_item",
    "CORE_WEAPON_FIELDS",
    "EQUIP_BONUS_FIELDS",
    "PROF_FIELDS",
    "SKILL_ARRAY_FIELDS",
    "EFFECT_FIELDS",
    "ITEM_FIELD_ZH",
    "CATEGORY_TAG_ZH",
    "_EXTRA_SPOT_ZH",
    "_SHOP_SUFFIX_ZH",
    "_LOTTERY_EXTRA_ZH",
    "FLAG_BITS",
    "default_mod_dir",
    "ItemRowStatus",
)

MODEL_PURE_FUNCTIONS: tuple[str, ...] = (
    "classify_item",
    "default_mod_dir",
)

EXPECTED_STATIC_METHODS: tuple[tuple[type, str], ...] = (
    (ic.ItemConfigSession, "_load_json"),
    (ic.ItemConfigSession, "_detect_mod_pack_root"),
    (ic.ItemConfigSession, "_read_doc_texts"),
    (ic.ItemConfigSession, "_read_doc_arg_segments"),
    (ic.ItemConfigSession, "_update_doc_msg_text"),
    (ic.ItemConfigSession, "field_label"),
    (ic_sub.ItemSubtablesMixin, "category_tag_label"),
    (ic_io.ItemExportIoMixin, "_has_bin_diff"),
    (ic_io.ItemExportIoMixin, "_dir_fs_id"),
    (ic_io.ItemExportIoMixin, "_same_fs_entry"),
    (ic_io.ItemExportIoMixin, "_is_same_or_within_fs"),
    (ic_io.ItemExportIoMixin, "_file_sha256_hex"),
    (ic_io.ItemExportIoMixin, "_build_msg_baseline_patch"),
    (ic_io.ItemExportIoMixin, "_canonical_patch_hash"),
)


def _is_type_checking_if(node: ast.If) -> bool:
    test = node.test
    if isinstance(test, ast.Name) and test.id == "TYPE_CHECKING":
        return True
    if isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING":
        return True
    return False


def _collect_imports(py_path: Path, *, include_type_checking: bool) -> set[str]:
    tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=py_path.name)
    found: set[str] = set()

    def walk(node: ast.AST) -> None:
        if isinstance(node, ast.If) and not include_type_checking and _is_type_checking_if(node):
            for stmt in node.orelse:
                walk(stmt)
            return
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.add(alias.name.split(".")[0])
            return
        if isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module.split(".")[0])
            return
        for child in ast.iter_child_nodes(node):
            walk(child)

    walk(tree)
    return found


def _find_sccs(graph: dict[str, set[str]]) -> list[list[str]]:
    index_counter = [0]
    stack: list[str] = []
    lowlink: dict[str, int] = {}
    index: dict[str, int] = {}
    on_stack: set[str] = set()
    sccs: list[list[str]] = []

    def strongconnect(v: str) -> None:
        index[v] = index_counter[0]
        lowlink[v] = index_counter[0]
        index_counter[0] += 1
        stack.append(v)
        on_stack.add(v)
        for w in sorted(graph.get(v, set())):
            if w not in index:
                strongconnect(w)
                lowlink[v] = min(lowlink[v], lowlink[w])
            elif w in on_stack:
                lowlink[v] = min(lowlink[v], index[w])
        if lowlink[v] == index[v]:
            scc = []
            while True:
                w = stack.pop()
                on_stack.remove(w)
                scc.append(w)
                if w == v:
                    break
            if len(scc) >= 2:
                sccs.append(sorted(scc))

    for v in sorted(graph):
        if v not in index:
            strongconnect(v)
    return sorted(sccs)


def _direct_methods(cls: type) -> dict[str, object]:
    return {
        name: obj
        for name, obj in cls.__dict__.items()
        if isinstance(obj, (staticmethod, classmethod)) or callable(obj)
    }


def _direct_properties(cls: type) -> dict[str, property]:
    return {
        name: obj
        for name, obj in cls.__dict__.items()
        if isinstance(obj, property)
    }


def _class_function_defs(py_path: Path, cls_name: str) -> tuple[list[tuple[str, str]], int]:
    tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=py_path.name)
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == cls_name)
    defs: list[tuple[str, str]] = []
    for node in cls.body:
        if isinstance(node, ast.FunctionDef):
            if any(isinstance(d, ast.Attribute) and d.attr == "setter" for d in node.decorator_list):
                kind = "setter"
            elif any(isinstance(d, ast.Name) and d.id == "property" for d in node.decorator_list):
                kind = "getter"
            elif any(isinstance(d, ast.Name) and d.id == "staticmethod" for d in node.decorator_list):
                kind = "staticmethod"
            else:
                kind = "method"
            defs.append((node.name, kind))
    return defs, len(defs)


class TestItemConfigDagAndIsolation(unittest.TestCase):
    def test_zero_cycles_full_and_runtime_ast(self) -> None:
        universe = set(ALL_ITEM_CONFIG_MODULES)
        for include_tc in (True, False):
            graph = {
                mod: (_collect_imports(ROOT / f"{mod}.py", include_type_checking=include_tc) & universe) - {mod}
                for mod in ALL_ITEM_CONFIG_MODULES
            }
            sccs = _find_sccs(graph)
            mutual_2 = sorted(
                [a, b]
                for a, bs in graph.items()
                for b in bs
                if a < b and a in graph.get(b, set())
            )
            label = "full-AST" if include_tc else "runtime-AST"
            self.assertEqual(sccs, [], f"{label} SCCs found in item_config subsystem: {sccs}")
            self.assertEqual(mutual_2, [], f"{label} 2-cycles found in item_config subsystem: {mutual_2}")

    def test_strict_layer_ordering_and_mixin_isolation(self) -> None:
        for label, ranks, host, mixins, req_deps in (
            ("headless", HEADLESS_LAYER_RANK, "item_config", HEADLESS_MIXIN_MODULES, ("item_config_models", *HEADLESS_MIXIN_MODULES)),
            ("ui", UI_LAYER_RANK, "item_config_ui", UI_MIXIN_MODULES, UI_MIXIN_MODULES),
        ):
            universe = set(ranks)
            for mod, rank in sorted(ranks.items()):
                deps = _collect_imports(ROOT / f"{mod}.py", include_type_checking=True) & universe
                for dep in sorted(deps):
                    if dep == mod:
                        continue
                    self.assertLess(
                        ranks[dep], rank,
                        f"{label} layer violation: {mod} (L{rank}) imports {dep} (L{ranks[dep]})",
                    )
            for mod in mixins:
                imps = _collect_imports(ROOT / f"{mod}.py", include_type_checking=True)
                self.assertNotIn(host, imps, f"{mod} must not import {host}")
                siblings = set(mixins) - {mod}
                self.assertEqual(sorted(imps & siblings), [], f"{mod} must not import sibling mixins")
                if label == "ui":
                    self.assertNotIn("mod_viewer", imps, f"{mod} must not import mod_viewer")
            host_imps = _collect_imports(ROOT / f"{host}.py", include_type_checking=False)
            for req in req_deps:
                self.assertIn(req, host_imps, f"{host} must import {req}")

    def test_headless_modules_isolated_from_ui_and_tkinter(self) -> None:
        forbidden = (*UI_MODULES, "mod_viewer", "mod_ref_ui", "tkinter")
        for mod in HEADLESS_MODULES:
            imps = _collect_imports(ROOT / f"{mod}.py", include_type_checking=True)
            for bad in forbidden:
                self.assertNotIn(bad, imps, f"Headless module {mod} must not import {bad}")
        l0_path = ROOT / "item_config_models.py"
        l0_imps = _collect_imports(l0_path, include_type_checking=True)
        for forbidden_l0 in (
            "gamedata_bin", "msbt", "skill_config", "merge_adapters",
            "mod_project", "mod_session_base", "fefw_core", "item_config",
        ):
            self.assertNotIn(forbidden_l0, l0_imps)
        non_stdlib_l0 = sorted(l0_imps - sys.stdlib_module_names)
        self.assertEqual(
            non_stdlib_l0,
            [],
            f"item_config_models.py must only import stdlib modules (including TYPE_CHECKING), found: {non_stdlib_l0}",
        )
        l0_tree = ast.parse(l0_path.read_text(encoding="utf-8"), filename=l0_path.name)
        rel_imports_l0 = [
            (node.lineno, node.level, node.module)
            for node in ast.walk(l0_tree)
            if isinstance(node, ast.ImportFrom) and node.level > 0
        ]
        self.assertEqual(
            rel_imports_l0,
            [],
            f"item_config_models.py must not use relative imports: {rel_imports_l0}",
        )
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                (
                    f"import sys; sys.path.insert(0, {str(ROOT)!r}); "
                    "import item_config; "
                    "bad = [m for m in ('tkinter', 'item_config_ui', 'item_config_ui_items', "
                    "'item_config_ui_linked', 'item_config_ui_subtables', 'mod_viewer', 'mod_ref_ui') "
                    "if m in sys.modules]; "
                    "assert not bad, f'Unexpected runtime imports: {bad}'"
                ),
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)


class TestItemConfigMethodPartitionsAndDescriptors(unittest.TestCase):
    def test_item_config_session_partition_mro_properties_descriptors_and_type_hints(self) -> None:
        self.assertEqual(
            ic.ItemConfigSession.__mro__[:5],
            (
                ic.ItemConfigSession,
                skc.SkillSessionMixin,
                ic_sub.ItemSubtablesMixin,
                ic_links.ItemLinkedEntitiesMixin,
                ic_io.ItemExportIoMixin,
            ),
        )

        sk_methods = _direct_methods(skc.SkillSessionMixin)
        self.assertEqual(len(sk_methods), 38)

        specs = (
            (ic_sub.ItemSubtablesMixin, 14),
            (ic_links.ItemLinkedEntitiesMixin, 8),
            (ic_io.ItemExportIoMixin, 25),
            (ic.ItemConfigSession, 31),
        )
        seen: dict[str, str] = {}
        total = 0
        for cls, expected_cnt in specs:
            dmethods = _direct_methods(cls)
            self.assertEqual(len(dmethods), expected_cnt, f"{cls.__name__}: {sorted(dmethods)}")
            total += len(dmethods)
            for name, raw_obj in dmethods.items():
                self.assertNotIn(name, seen, f"Duplicate method {name} in {cls.__name__} and {seen.get(name)}")
                self.assertNotIn(name, sk_methods, f"Method {name} collides with SkillSessionMixin")
                seen[name] = cls.__name__
                if cls is not ic.ItemConfigSession:
                    self.assertNotIn(name, ("__init__",), f"{cls.__name__} must not define __init__")
                    self.assertEqual(_direct_properties(cls), {}, f"{cls.__name__} must not define properties")
                fn_obj = raw_obj.__func__ if isinstance(raw_obj, (staticmethod, classmethod)) else raw_obj
                typing.get_type_hints(fn_obj)
        self.assertEqual(total, 78)
        self.assertSetEqual(set(seen), set(EXPECTED_ITEM_SESSION_METHODS))

        # P2-01: Verify all 5 @property descriptors have both fget and fset and resolvable type hints
        props = _direct_properties(ic.ItemConfigSession)
        self.assertSetEqual(set(props), set(EXPECTED_ITEM_SESSION_PROPERTIES))
        for name, prop in props.items():
            self.assertIsInstance(prop, property, name)
            self.assertIsNotNone(prop.fget, f"property {name} missing getter")
            self.assertIsNotNone(prop.fset, f"property {name} missing setter")
            self.assertTrue(callable(prop.fget), name)
            self.assertTrue(callable(prop.fset), name)
            self.assertNotIn(name, sk_methods, f"property {name} collides with SkillSessionMixin")
            typing.get_type_hints(prop.fget)
            typing.get_type_hints(prop.fset)

        # Verify AST FunctionDef totals match baseline 43212b8 (64 methods + 14 staticmethods + 5 getters + 5 setters = 88)
        ast_counts = {
            "method": 0,
            "staticmethod": 0,
            "getter": 0,
            "setter": 0,
        }
        total_ast_defs = 0
        for mod, cls_name in (
            ("item_config_subtables", "ItemSubtablesMixin"),
            ("item_config_links", "ItemLinkedEntitiesMixin"),
            ("item_config_io", "ItemExportIoMixin"),
            ("item_config", "ItemConfigSession"),
        ):
            defs, cnt = _class_function_defs(ROOT / f"{mod}.py", cls_name)
            total_ast_defs += cnt
            for _fn_name, kind in defs:
                ast_counts[kind] += 1
        self.assertEqual(total_ast_defs, 88)
        self.assertEqual(ast_counts, {"method": 64, "staticmethod": 14, "getter": 5, "setter": 5})

        for fn_name in MODEL_PURE_FUNCTIONS:
            typing.get_type_hints(getattr(ic_models, fn_name))
        typing.get_type_hints(ic._update_segments_for_edited_text)

        self.assertEqual(len(EXPECTED_STATIC_METHODS), 14)
        for owner, name in EXPECTED_STATIC_METHODS:
            self.assertIsInstance(inspect.getattr_static(owner, name), staticmethod, f"{owner.__name__}.{name}")
            self.assertIsInstance(inspect.getattr_static(ic.ItemConfigSession, name), staticmethod, f"ItemConfigSession.{name}")

    def test_item_editor_frame_partition_mro_and_type_hints(self) -> None:
        self.assertEqual(
            ic_ui.ItemConfigEditorFrame.__mro__[:5],
            (
                ic_ui.ItemConfigEditorFrame,
                ic_ui_items.ItemMainTabUiMixin,
                ic_ui_linked.ItemLinkedTabUiMixin,
                ic_ui_sub.ItemSubtablesUiMixin,
                BaseModEditorFrame,
            ),
        )

        specs = (
            (ic_ui_items.ItemMainTabUiMixin, 24),
            (ic_ui_linked.ItemLinkedTabUiMixin, 12),
            (ic_ui_sub.ItemSubtablesUiMixin, 31),
            (ic_ui.ItemConfigEditorFrame, 38),
        )
        seen: dict[str, str] = {}
        total = 0
        for cls, expected_cnt in specs:
            dmethods = _direct_methods(cls)
            self.assertEqual(len(dmethods), expected_cnt, f"{cls.__name__}: {sorted(dmethods)}")
            total += len(dmethods)
            for name, raw_obj in dmethods.items():
                self.assertNotIn(name, seen, f"Duplicate method {name} in {cls.__name__} and {seen.get(name)}")
                seen[name] = cls.__name__
                if cls is not ic_ui.ItemConfigEditorFrame:
                    self.assertNotIn(name, ("__init__",), f"{cls.__name__} must not define __init__")
                fn_obj = raw_obj.__func__ if isinstance(raw_obj, (staticmethod, classmethod)) else raw_obj
                typing.get_type_hints(fn_obj)
        self.assertEqual(total, 105)
        self.assertSetEqual(set(seen), set(EXPECTED_ITEM_EDITOR_FRAME_METHODS))


class TestItemConfigFacadeAndMonkeypatchSafety(unittest.TestCase):
    def test_facade_reexports_are_identical(self) -> None:
        self.assertEqual(len(MODEL_REEXPORT_SYMBOLS), 19)
        for sym in MODEL_REEXPORT_SYMBOLS:
            self.assertTrue(hasattr(ic, sym), f"item_config missing {sym}")
            self.assertIs(getattr(ic, sym), getattr(ic_models, sym), f"item_config.{sym} diverged")

        self.assertIs(ic.SKILL_RANGE_ZH, skc.SKILL_RANGE_ZH)
        self.assertIs(ic._BUILTIN_SKILL_ZH, skc._BUILTIN_SKILL_ZH)
        self.assertIs(ic.CREST_CONDITION_MAP, skc.CREST_CONDITION_MAP)
        self.assertIs(ic._ARG_TAG_RE, skc._ARG_TAG_RE)
        self.assertIs(ic.format_help_preview, skc.format_help_preview)
        self.assertIs(ic.coerce_field_value, skc.coerce_field_value)

        self.assertIs(ic_ui._DERIVED_ITEM_RE, ic_ui_items._DERIVED_ITEM_RE)
        self.assertIs(ic_ui.ItemPickerDialog, ItemPickerDialog)
        self.assertIs(ic_ui.SkillPickerDialog, SkillPickerDialog)

    def test_update_segments_wrapper_preserves_dynamic_binding(self) -> None:
        # P2-02: Must stay a wrapper function in item_config, not a direct alias to msbt.
        fn = ic._update_segments_for_edited_text
        self.assertTrue(inspect.isfunction(fn))
        self.assertEqual(fn.__module__, "item_config")
        self.assertIsNot(fn, msbt.update_segments_for_edited_text)

        sentinel: list[str | int] = ["SENTINEL"]
        with mock.patch("msbt.update_segments_for_edited_text", return_value=sentinel) as m_fn:
            got = ic._update_segments_for_edited_text(["a"], "b", default_encode_new_tags=True)
        self.assertIs(got, sentinel)
        m_fn.assert_called_once_with(["a"], "b", default_encode_new_tags=True)

    def test_headless_modules_preserve_module_attribute_imports(self) -> None:
        self.assertIs(ic.os, ic_io.os)
        self.assertIs(ic.shutil, ic_io.shutil)

        watched = {"os", "shutil", "tempfile", "gamedata_bin"}
        bad: list[tuple[str, int, str]] = []
        for mod in HEADLESS_MODULES:
            tree = ast.parse((ROOT / f"{mod}.py").read_text(encoding="utf-8"), filename=f"{mod}.py")
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module:
                    if node.module.split(".")[0] in watched:
                        bad.append((mod, node.lineno, node.module))
        self.assertEqual(bad, [], f"Disallowed from-imports breaking monkeypatching: {bad}")

    def test_ui_dialog_module_object_identity_and_no_direct_from_imports(self) -> None:
        for mod_obj in (ic_ui_items, ic_ui_linked, ic_ui_sub):
            self.assertIs(ic_ui.messagebox, mod_obj.messagebox, mod_obj.__name__)
        self.assertIs(ic_ui.simpledialog, ic_ui_items.simpledialog)
        self.assertTrue(hasattr(ic_ui, "filedialog"))

        forbidden_from = {
            "tkinter.messagebox",
            "tkinter.filedialog",
            "tkinter.colorchooser",
            "tkinter.simpledialog",
        }
        bad: list[tuple[str, int, str]] = []
        for mod in UI_MODULES:
            tree = ast.parse((ROOT / f"{mod}.py").read_text(encoding="utf-8"), filename=f"{mod}.py")
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module in forbidden_from:
                    bad.append((mod, node.lineno, node.module))
        self.assertEqual(bad, [], f"Direct dialog from-imports break existing monkeypatches: {bad}")


class TestItemConfigCiWorkflowLists(unittest.TestCase):
    def test_checks_and_release_workflows_include_all_new_modules(self) -> None:
        prod_modules = {
            p.stem for p in ROOT.glob("*.py")
            if not p.name.startswith("test_") and not p.name.startswith("build_")
        }
        expected_release_extras = {
            "tkinter", "tkinter.ttk", "PIL.Image", "PIL.PngImagePlugin", "texture2ddecoder", "zstandard",
        }
        expected_release_set = (prod_modules - {"mod_tool", "mod_viewer"}) | expected_release_extras

        checks_text = (ROOT / ".github/workflows/checks.yml").read_text(encoding="utf-8")
        m = re.search(r"for name in \((.*?)\):", checks_text, re.S)
        self.assertIsNotNone(m)
        checks_mods = re.findall(r"'([^']+)'", m.group(1))
        self.assertEqual(len(checks_mods), 84)
        self.assertEqual(len(checks_mods), len(set(checks_mods)), "Duplicate modules in checks.yml")
        self.assertEqual(set(checks_mods), prod_modules, "checks.yml module set mismatch")
        for mod in NEW_ITEM_CONFIG_MODULES:
            self.assertIn(mod, checks_mods, f"checks.yml missing {mod}")
        self.assertIn("test_item_config_architecture", checks_text)

        rel_text = (ROOT / ".github/workflows/release-mod.yml").read_text(encoding="utf-8")
        matches = re.findall(r"for module in \((.*?)\):", rel_text, re.S)
        self.assertEqual(len(matches), 2)
        parsed: dict[str, list[str]] = {}
        for label, block in (("windows", matches[0]), ("linux", matches[1])):
            mods = re.findall(r'"([^"]+)"', block)
            self.assertEqual(len(mods), 88, label)
            self.assertEqual(len(mods), len(set(mods)), f"Duplicate modules in release-mod.yml ({label})")
            self.assertEqual(set(mods), expected_release_set, f"release-mod.yml ({label}) mismatch")
            for mod in NEW_ITEM_CONFIG_MODULES:
                self.assertIn(mod, mods, f"{label}: missing {mod}")
            parsed[label] = mods
        self.assertEqual(set(parsed["windows"]), set(parsed["linux"]))


if __name__ == "__main__":
    unittest.main()
