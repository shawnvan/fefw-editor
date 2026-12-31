"""Architectural, DAG, dialog-isolation, facade-identity, and CI-manifest guards for Phase 5C.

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

from mod_ui_widgets import BaseModEditorFrame, JobPickerDialog
import person_assets as pa
import person_config as pc
import person_config_appearance as pc_app
import person_config_growth as pc_growth
import person_config_io as pc_io
import person_config_models as pc_models
import person_config_ui as pui
import person_config_ui_details as pui_det
import person_config_ui_dialogs as pui_dlg
import person_config_ui_growth as pui_grw
import person_config_ui_preview as pui_prv

ROOT = Path(__file__).resolve().parent

HEADLESS_LAYER_RANK: dict[str, int] = {
    "person_config_models": 0,
    "person_assets": 1,
    "person_config_appearance": 1,
    "person_config_growth": 1,
    "person_config_io": 1,
    "person_config": 2,
}

HEADLESS_MIXIN_MODULES = (
    "person_assets",
    "person_config_appearance",
    "person_config_growth",
    "person_config_io",
)

HEADLESS_MODULES = tuple(HEADLESS_LAYER_RANK)

UI_LAYER_RANK: dict[str, int] = {
    "person_config_ui_dialogs": 0,
    "person_config_ui_preview": 1,
    "person_config_ui_growth": 1,
    "person_config_ui_details": 1,
    "person_config_ui": 2,
}

UI_MIXIN_MODULES = (
    "person_config_ui_preview",
    "person_config_ui_growth",
    "person_config_ui_details",
)

UI_MODULES = tuple(UI_LAYER_RANK)

NEW_PERSON_CONFIG_MODULES = (
    "person_config_models",
    "person_config_appearance",
    "person_config_growth",
    "person_config_io",
    "person_config_ui_dialogs",
    "person_config_ui_preview",
    "person_config_ui_growth",
    "person_config_ui_details",
)

ALL_PERSON_CONFIG_MODULES = (*HEADLESS_MODULES, *UI_MODULES)

# Exact 10 method names on PersonPortraitAssetMixin frozen from baseline commit c82bc96.
EXPECTED_PERSON_ASSETS_METHODS: frozenset[str] = frozenset({
    "_build_forked_face_arc_writes", "_face_arc_search_roots", "_normalize_romfs_root", "_refresh_existing_mod_face_arcs",
    "detect_spine_dir_face_id", "find_persons_using_face_prefix", "import_spine_portrait", "import_spine_portrait_for_person",
    "resolve_face_arc_fallback_fid", "set_romfs_root",
})

# Exact 115 method names on PersonConfigSession (excluding person_assets mixin) frozen from commit c82bc96.
EXPECTED_PERSON_SESSION_METHODS: frozenset[str] = frozenset({
    "__init__", "_absorb_live_skill_keys", "_append_reliance_row", "_asset_tokens_for_person",
    "_clone_growth_group", "_commit_in_memory_baseline", "_direct_asset_tokens_for_person", "_ensure_growth_list_cat_row",
    "_ensure_item_skill_helper", "_ensure_not_protected_dir", "_ensure_not_vanilla", "_find_msg_file",
    "_is_appearance_shared", "_is_canonical_token_owner", "_is_rule_exclusive_to_tokens", "_load_bin_keys",
    "_load_catalog_msgs", "_load_job_meta", "_load_job_names", "_load_json_dict",
    "_next_asset_rule_key", "_next_unique_appearance_ref", "_paths_overlap", "_pick_primary_asset_rule",
    "_rebuild_baseline_caches", "_resolve_single_token_hint", "_rule_matching_person_pids", "_rule_sharing_mode",
    "_token_to_person_pids", "_validate_target_skill_refs", "_vanilla_file_inodes", "add_costume_restriction",
    "add_learnset_entry", "all_growth_list_ids", "all_item_ids", "all_job_ids",
    "all_skill_ids", "apply_person_bundle_edits", "asset_appearance_table", "asset_condset_table",
    "asset_rules_table", "attach_job_session", "available_model_catalog", "clan_name",
    "clone_growth_list_group", "clone_or_create_person", "costume_table", "delete_added_person",
    "derive_default_jobs_from_growth", "describe_growth_list", "describe_item", "describe_learnset_group",
    "describe_skill", "dismount_pair", "ensure_growth_list_group", "expand_jobs_with_dismounts",
    "export_project", "export_romfs", "find_appearance_row", "find_asset_rules_for_person",
    "find_costume_restrictions", "find_default_body_rule", "find_growth_list_group", "find_person_row",
    "find_primary_asset_rule", "find_profile_row", "find_shared_person_text_users", "find_support_conversations",
    "fork_person_text_label", "growth_learn_table", "growth_list_owners", "growth_list_status",
    "growth_list_steps", "growth_list_table", "has_unsaved_changes", "item_name",
    "item_picker_entries", "job_meta", "job_name", "job_picker_entries",
    "linked_asset_summary", "merge_external_mod", "model_owner_hints", "model_owner_pids",
    "msg_text", "person_fid_map", "person_name", "person_picker_entries",
    "person_status", "person_table", "profile_order_table", "profile_table",
    "refresh_job_references", "reliance_conv_table", "reliance_matrix_table", "remove_costume_restriction",
    "remove_growth_list_step", "remove_learnset_entry", "resolve_fids", "resolve_value_hint",
    "restore_deleted_person", "revert_growth_list_group", "revert_person", "save_to_mod_dir",
    "set_growth_list_step", "set_msg_text", "skill_name", "skill_picker_entries",
    "sync_default_jobs_from_growth", "unsaved_summary", "update_asset_appearance", "update_person_default_jobs",
    "update_person_row", "update_profile_row", "validate_new_character_identifiers",
})

# Exact 98 method names on PersonConfigEditorFrame frozen from baseline commit c82bc96.
EXPECTED_PERSON_EDITOR_FRAME_METHODS: frozenset[str] = frozenset({
    "__init__", "_add_costume_rule", "_add_default_job", "_add_growth_list_step",
    "_add_learnset_row", "_append_picker_token", "_apply_edits", "_assign_free_serial",
    "_auto_check_skills_from_apt", "_avar", "_build_class_growth_tab", "_build_identity_asset_tab",
    "_build_profile_support_tab", "_build_raw_tab", "_build_skills_learn_tab", "_build_stats_growth_tab",
    "_build_ui", "_clear_romfs_dir", "_clone_growth_list_dialog", "_clone_person",
    "_commit_job_list_slot", "_copy_pre_to_post_jobs", "_delete_person", "_draw_checkerboard",
    "_edit_growth_list_step", "_edit_raw_field", "_export_project", "_export_romfs",
    "_fill_default_job_dismounts", "_filter_raw_fields", "_guard_person_switch_draft", "_import_spine_dir",
    "_init_sash", "_job_list_for_slot", "_jump_to_growth_tab", "_load_tree_thumb",
    "_make_color_picker_widget", "_merge_other_mod", "_move_default_job", "_notify_data_changed",
    "_on_asset_field_changed", "_on_auto_skill_check_toggle", "_on_click_global_ref", "_on_glid_var_changed",
    "_on_person_select", "_parse_token_list", "_pick_color_swatch", "_pick_romfs_dir",
    "_pick_start_job", "_populate_person_form", "_pvar", "_refresh_all_color_swatches",
    "_refresh_asset_hints", "_refresh_combobox_catalogs", "_refresh_costume_tree", "_refresh_default_job_trees",
    "_refresh_glid_combobox", "_refresh_growth_list_tree", "_refresh_identity_hints", "_refresh_learnset_tree",
    "_refresh_person_list", "_refresh_raw_cache_for_current", "_refresh_single_token_preview", "_refresh_visual_previews",
    "_remove_costume_rule", "_remove_default_job", "_remove_growth_list_step", "_remove_learnset_row",
    "_render_face_preview", "_render_model_prototypes", "_render_spine_preview", "_result_to_tk",
    "_revert_growth_list", "_revert_person", "_save_to_mod", "_schedule_refresh",
    "_select_face_expr", "_selected_growth_category", "_snapshot_person_form", "_sync_auto_skill_checks_from_var",
    "_sync_default_jobs_from_growth", "_update_asset_source_bar", "_update_color_swatch", "_update_dirty_lbl",
    "apply_theme", "find_person_for_growth_group", "has_unapplied_draft", "has_unsaved_changes",
    "load_session", "refresh_all_views", "refresh_item_skill_references", "refresh_job_references",
    "select_growth_group", "select_learnset", "select_person_by_id", "set_romfs_dir",
    "set_session", "sync_person_field_snapshot",
})

# Exact 9 dialog methods frozen from baseline commit c82bc96.
EXPECTED_CLONE_DIALOG_METHODS: frozenset[str] = frozenset({
    "__init__", "_check_pid", "_pick_spine", "_submit",
})
EXPECTED_GROWTH_STEP_DIALOG_METHODS: frozenset[str] = frozenset({
    "__init__", "_cur_cat", "_pick_target", "_refresh_preview", "_submit",
})

MODEL_REEXPORT_SYMBOLS: tuple[str, ...] = (
    "PERSON_FILTER_CATEGORIES", "PERSON_STAT_KEYS", "PERSON_GROWTH_KEYS", "PERSON_CAP_KEYS",
    "PERSON_APT_KEYS", "PERSON_APT_MOD_KEYS", "GENDER_LABELS", "PROFICIENCY_TYPE_LABELS",
    "JOB_RANK_LABELS", "GROWTH_LIST_LEVELS", "GROWTH_LIST_CATEGORY_LABELS", "GROWTH_LIST_DEFAULT_CATS",
    "AUTO_GROWTH_SKILL_BITS",
    "growth_level_sort_key", "jid_to_growth_token", "growth_token_to_jid", "iid_to_growth_token",
    "growth_token_to_iid", "format_rgba_hex", "parse_rgba_hex", "abgr_u32_to_rgba",
    "rgba_to_abgr_u32", "abgr_u32_to_rgb_hex",
    "PersonRowStatus",
)

MODEL_PURE_FUNCTIONS: tuple[str, ...] = (
    "growth_level_sort_key", "jid_to_growth_token", "growth_token_to_jid", "iid_to_growth_token",
    "growth_token_to_iid", "format_rgba_hex", "parse_rgba_hex", "abgr_u32_to_rgba",
    "rgba_to_abgr_u32", "abgr_u32_to_rgb_hex",
)

DIALOG_REEXPORT_SYMBOLS: tuple[str, ...] = (
    "_ClonePersonDialog",
    "GrowthListStepDialog",
    "_SEX_LABELS",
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


def _imported_names_by_module(py_path: Path) -> dict[str, set[str]]:
    tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=py_path.name)
    out: dict[str, set[str]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            out.setdefault(node.module, set()).update(a.name for a in node.names)
    return out


class TestPersonConfigDagAndIsolation(unittest.TestCase):
    def test_zero_cycles_full_and_runtime_ast(self) -> None:
        universe = set(ALL_PERSON_CONFIG_MODULES)
        for include_tc in (True, False):
            graph = {
                mod: (_collect_imports(ROOT / f"{mod}.py", include_type_checking=include_tc) & universe) - {mod}
                for mod in ALL_PERSON_CONFIG_MODULES
            }
            sccs = _find_sccs(graph)
            mutual_2 = sorted(
                [a, b]
                for a, bs in graph.items()
                for b in bs
                if a < b and a in graph.get(b, set())
            )
            label = "full-AST" if include_tc else "runtime-AST"
            self.assertEqual(sccs, [], f"{label} SCCs found in person_config subsystem: {sccs}")
            self.assertEqual(mutual_2, [], f"{label} 2-cycles found in person_config subsystem: {mutual_2}")

    def test_strict_layer_ordering_and_mixin_isolation(self) -> None:
        for label, ranks, host, mixins, base_mod in (
            ("headless", HEADLESS_LAYER_RANK, "person_config", HEADLESS_MIXIN_MODULES, "person_config_models"),
            ("ui", UI_LAYER_RANK, "person_config_ui", UI_MIXIN_MODULES, "person_config_ui_dialogs"),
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
            for req in (base_mod, *mixins):
                self.assertIn(req, host_imps, f"{host} must import {req}")

    def test_headless_modules_isolated_from_ui_and_tkinter(self) -> None:
        forbidden = (*UI_MODULES, "mod_viewer", "mod_ref_ui", "tkinter")
        for mod in HEADLESS_MODULES:
            imps = _collect_imports(ROOT / f"{mod}.py", include_type_checking=True)
            for bad in forbidden:
                self.assertNotIn(bad, imps, f"Headless module {mod} must not import {bad}")
        for forbidden_l0 in ("gamedata_bin", "msbt", "item_config", "merge_adapters", "mod_project"):
            self.assertNotIn(forbidden_l0, _collect_imports(ROOT / "person_config_models.py", include_type_checking=True))
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                (
                    f"import sys; sys.path.insert(0, {str(ROOT)!r}); "
                    "import person_config; "
                    "bad = [m for m in ('tkinter', 'person_config_ui', 'person_config_ui_dialogs', 'mod_viewer', 'mod_ref_ui') if m in sys.modules]; "
                    "assert not bad, f'Unexpected runtime imports: {bad}'"
                ),
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)

    def test_dialogs_isolated_and_growth_ui_import_sources(self) -> None:
        dlg_path = ROOT / "person_config_ui_dialogs.py"
        imps = _collect_imports(dlg_path, include_type_checking=True)
        for forbidden in ("person_config_ui", *UI_MIXIN_MODULES, "mod_viewer"):
            self.assertNotIn(forbidden, imps, f"person_config_ui_dialogs must not import {forbidden}")

        tree = ast.parse(dlg_path.read_text(encoding="utf-8"), filename=dlg_path.name)
        name_hits = [
            node.lineno
            for node in ast.walk(tree)
            if isinstance(node, ast.Name) and node.id == "PersonConfigEditorFrame"
        ]
        attr_hits = [
            node.lineno
            for node in ast.walk(tree)
            if isinstance(node, ast.Attribute) and node.attr == "PersonConfigEditorFrame"
        ]
        self.assertEqual(name_hits, [], f"Direct Name refs to PersonConfigEditorFrame in dialogs: {name_hits}")
        self.assertEqual(attr_hits, [], f"Direct Attribute refs to PersonConfigEditorFrame in dialogs: {attr_hits}")

        growth_imports = _imported_names_by_module(ROOT / "person_config_ui_growth.py")
        self.assertTrue({"GrowthListStepDialog", "_SEX_LABELS"}.issubset(growth_imports.get("person_config_ui_dialogs", set())))
        self.assertIn("JobPickerDialog", growth_imports.get("mod_ui_widgets", set()))
        self.assertNotIn("person_config_ui", growth_imports)


class TestPersonConfigMethodPartitionsAndDescriptors(unittest.TestCase):
    def test_person_config_session_partition_mro_descriptors_and_type_hints(self) -> None:
        self.assertEqual(
            pc.PersonConfigSession.__mro__[:5],
            (
                pc.PersonConfigSession,
                pa.PersonPortraitAssetMixin,
                pc_app.PersonAppearanceMixin,
                pc_growth.PersonGrowthMixin,
                pc_io.PersonExportIoMixin,
            ),
        )

        # Headless 10 + 115 = 125 methods total
        pa_methods = _direct_methods(pa.PersonPortraitAssetMixin)
        self.assertEqual(len(pa_methods), 10)
        self.assertSetEqual(set(pa_methods), set(EXPECTED_PERSON_ASSETS_METHODS))
        self.assertNotIn("__init__", pa_methods)
        for name, raw_obj in pa_methods.items():
            fn_obj = raw_obj.__func__ if isinstance(raw_obj, (staticmethod, classmethod)) else raw_obj
            typing.get_type_hints(fn_obj)

        specs = (
            (pc_app.PersonAppearanceMixin, 22),
            (pc_growth.PersonGrowthMixin, 19),
            (pc_io.PersonExportIoMixin, 10),
            (pc.PersonConfigSession, 64),
        )
        seen: dict[str, str] = {}
        total = 0
        for cls, expected_cnt in specs:
            dmethods = _direct_methods(cls)
            self.assertEqual(len(dmethods), expected_cnt, f"{cls.__name__}: {sorted(dmethods)}")
            total += len(dmethods)
            for name, raw_obj in dmethods.items():
                self.assertNotIn(name, seen, f"Duplicate method {name} in {cls.__name__} and {seen.get(name)}")
                self.assertNotIn(name, pa_methods, f"Method {name} collides with PersonPortraitAssetMixin")
                seen[name] = cls.__name__
                if cls is not pc.PersonConfigSession:
                    self.assertNotIn(name, ("__init__",), f"{cls.__name__} must not define __init__")
                fn_obj = raw_obj.__func__ if isinstance(raw_obj, (staticmethod, classmethod)) else raw_obj
                typing.get_type_hints(fn_obj)
        self.assertEqual(total, 115)
        self.assertEqual(total + len(pa_methods), 125)
        self.assertSetEqual(set(seen), set(EXPECTED_PERSON_SESSION_METHODS))

        for fn_name in MODEL_PURE_FUNCTIONS:
            typing.get_type_hints(getattr(pc_models, fn_name))

        expected_statics = (
            (pa.PersonPortraitAssetMixin, "_normalize_romfs_root"),
            (pa.PersonPortraitAssetMixin, "detect_spine_dir_face_id"),
            (pc_app.PersonAppearanceMixin, "_is_rule_exclusive_to_tokens"),
            (pc_app.PersonAppearanceMixin, "_pick_primary_asset_rule"),
            (pc_io.PersonExportIoMixin, "_paths_overlap"),
            (pc.PersonConfigSession, "_load_json_dict"),
            (pc.PersonConfigSession, "_find_msg_file"),
        )
        for owner, name in expected_statics:
            self.assertIsInstance(inspect.getattr_static(owner, name), staticmethod, f"{owner.__name__}.{name}")
            self.assertIsInstance(inspect.getattr_static(pc.PersonConfigSession, name), staticmethod, f"PersonConfigSession.{name}")

        self.assertIsInstance(inspect.getattr_static(pc_app.PersonAppearanceMixin, "resolve_fids"), classmethod)
        self.assertIsInstance(inspect.getattr_static(pc.PersonConfigSession, "resolve_fids"), classmethod)

    def test_person_editor_frame_and_dialogs_partition_mro_and_type_hints(self) -> None:
        self.assertEqual(
            pui.PersonConfigEditorFrame.__mro__[:5],
            (
                pui.PersonConfigEditorFrame,
                pui_prv.PersonPreviewUiMixin,
                pui_grw.PersonGrowthUiMixin,
                pui_det.PersonDetailsUiMixin,
                BaseModEditorFrame,
            ),
        )
        self.assertIn("_managed_after_attrs", pui.PersonConfigEditorFrame.__dict__)
        self.assertEqual(pui.PersonConfigEditorFrame._managed_after_attrs, ("_search_after_id",))

        specs = (
            (pui_prv.PersonPreviewUiMixin, 20),
            (pui_grw.PersonGrowthUiMixin, 27),
            (pui_det.PersonDetailsUiMixin, 16),
            (pui.PersonConfigEditorFrame, 35),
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
                if cls is not pui.PersonConfigEditorFrame:
                    self.assertNotIn(name, ("__init__",), f"{cls.__name__} must not define __init__")
                fn_obj = raw_obj.__func__ if isinstance(raw_obj, (staticmethod, classmethod)) else raw_obj
                typing.get_type_hints(fn_obj)
        self.assertEqual(total, 98)
        self.assertSetEqual(set(seen), set(EXPECTED_PERSON_EDITOR_FRAME_METHODS))

        self.assertIsInstance(inspect.getattr_static(pui_grw.PersonGrowthUiMixin, "_parse_token_list"), staticmethod)
        self.assertIsInstance(inspect.getattr_static(pui.PersonConfigEditorFrame, "_parse_token_list"), staticmethod)

        # Standalone modal dialogs: 4 + 5 = 9 methods
        clone_methods = _direct_methods(pui_dlg._ClonePersonDialog)
        step_methods = _direct_methods(pui_dlg.GrowthListStepDialog)
        self.assertEqual(len(clone_methods), 4)
        self.assertEqual(len(step_methods), 5)
        self.assertSetEqual(set(clone_methods), set(EXPECTED_CLONE_DIALOG_METHODS))
        self.assertSetEqual(set(step_methods), set(EXPECTED_GROWTH_STEP_DIALOG_METHODS))
        for raw_obj in (*clone_methods.values(), *step_methods.values()):
            fn_obj = raw_obj.__func__ if isinstance(raw_obj, (staticmethod, classmethod)) else raw_obj
            typing.get_type_hints(fn_obj)


class TestPersonConfigFacadeAndMonkeypatchSafety(unittest.TestCase):
    def test_facade_reexports_are_identical(self) -> None:
        self.assertEqual(len(MODEL_REEXPORT_SYMBOLS), 24)
        for sym in MODEL_REEXPORT_SYMBOLS:
            self.assertTrue(hasattr(pc, sym), f"person_config missing {sym}")
            self.assertIs(getattr(pc, sym), getattr(pc_models, sym), f"person_config.{sym} diverged")
        self.assertIs(pc.SharedSpinePortraitError, pa.SharedSpinePortraitError)

        for sym in DIALOG_REEXPORT_SYMBOLS:
            self.assertTrue(hasattr(pui, sym), f"person_config_ui missing {sym}")
            self.assertIs(getattr(pui, sym), getattr(pui_dlg, sym), f"person_config_ui.{sym} diverged")
        self.assertIs(pui.JobPickerDialog, JobPickerDialog)

    def test_headless_modules_preserve_module_attribute_imports(self) -> None:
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
        for mod_obj in (pui_dlg, pui_prv, pui_grw, pui_det):
            self.assertIs(pui.messagebox, mod_obj.messagebox, mod_obj.__name__)
        for mod_obj in (pui_dlg, pui_prv):
            self.assertIs(pui.filedialog, mod_obj.filedialog, mod_obj.__name__)
        for mod_obj in (pui_grw, pui_det):
            self.assertIs(pui.simpledialog, mod_obj.simpledialog, mod_obj.__name__)
        self.assertIs(pui.colorchooser, pui_prv.colorchooser)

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


class TestPersonConfigCiWorkflowLists(unittest.TestCase):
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
        self.assertEqual(len(checks_mods), 75)
        self.assertEqual(len(checks_mods), len(set(checks_mods)), "Duplicate modules in checks.yml")
        self.assertEqual(set(checks_mods), prod_modules, "checks.yml module set mismatch")
        for mod in NEW_PERSON_CONFIG_MODULES:
            self.assertIn(mod, checks_mods, f"checks.yml missing {mod}")
        self.assertIn("test_person_config_architecture", checks_text)

        rel_text = (ROOT / ".github/workflows/release-mod.yml").read_text(encoding="utf-8")
        matches = re.findall(r"for module in \((.*?)\):", rel_text, re.S)
        self.assertEqual(len(matches), 2)
        parsed: dict[str, list[str]] = {}
        for label, block in (("windows", matches[0]), ("linux", matches[1])):
            mods = re.findall(r'"([^"]+)"', block)
            self.assertEqual(len(mods), 79, label)
            self.assertEqual(len(mods), len(set(mods)), f"Duplicate modules in release-mod.yml ({label})")
            self.assertEqual(set(mods), expected_release_set, f"release-mod.yml ({label}) mismatch")
            for mod in NEW_PERSON_CONFIG_MODULES:
                self.assertIn(mod, mods, f"{label}: missing {mod}")
            parsed[label] = mods
        self.assertEqual(set(parsed["windows"]), set(parsed["linux"]))


if __name__ == "__main__":
    unittest.main()
