"""Architectural, DAG, dialog-isolation, facade-identity, and CI-manifest guards for Phase 5B.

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

import job_config as jc
import job_config_io as jc_io
import job_config_models as jc_models
import job_config_refs as jc_refs
import job_config_ride_support as jc_rs
import job_config_ui as jui
import job_config_ui_combat_cc as jui_cc
import job_config_ui_dialogs as jui_dlg
import job_config_ui_inspect as jui_in
import job_config_ui_mount_support as jui_ms
from mod_ui_widgets import BaseModEditorFrame

ROOT = Path(__file__).resolve().parent

HEADLESS_LAYER_RANK: dict[str, int] = {
    "job_config_models": 0,
    "job_config_ride_support": 1,
    "job_config_refs": 1,
    "job_config_io": 1,
    "job_config": 2,
}

HEADLESS_MIXIN_MODULES = (
    "job_config_ride_support",
    "job_config_refs",
    "job_config_io",
)

HEADLESS_MODULES = tuple(HEADLESS_LAYER_RANK)

UI_LAYER_RANK: dict[str, int] = {
    "job_config_ui_dialogs": 0,
    "job_config_ui_mount_support": 1,
    "job_config_ui_combat_cc": 1,
    "job_config_ui_inspect": 1,
    "job_config_ui": 2,
}

UI_MIXIN_MODULES = (
    "job_config_ui_mount_support",
    "job_config_ui_combat_cc",
    "job_config_ui_inspect",
)

UI_MODULES = tuple(UI_LAYER_RANK)

NEW_JOB_CONFIG_MODULES = (
    "job_config_models",
    "job_config_ride_support",
    "job_config_refs",
    "job_config_io",
    "job_config_ui_dialogs",
    "job_config_ui_mount_support",
    "job_config_ui_combat_cc",
    "job_config_ui_inspect",
)

ALL_JOB_CONFIG_MODULES = (*HEADLESS_MODULES, *UI_MODULES)

# Exact 137 method names on JobConfigSession frozen from baseline commit eea322a.
EXPECTED_JOB_SESSION_METHODS: frozenset[str] = frozenset({
    "__init__", "_build_initial_msg_base", "_build_msbt_bytes_from_state", "_build_owned_bin_baseline",
    "_build_owned_msg_baseline", "_classify_g0_dir", "_coerce_field_changes", "_coerce_ride_field",
    "_coerce_support_s16", "_commit_staged_files", "_cur_msg_state", "_cur_msg_texts",
    "_detect_mod_pack_root", "_dismount_reverse_map", "_ensure_appearance_index", "_ensure_char_links_index",
    "_ensure_cur_row_map", "_ensure_fallback_items", "_ensure_fallback_persons", "_ensure_fallback_skills",
    "_ensure_not_protected_dir", "_ensure_not_vanilla_file", "_ensure_skill_learn_index", "_ensure_skill_lookup_cache",
    "_ensure_static_refs_index", "_ensure_support_group_for_restore", "_find_msg_file", "_find_support_group",
    "_flatten_cond_tokens", "_format_asset_cond", "_get_cached_bin", "_invalidate_ref_caches",
    "_is_g0_target_dir", "_is_label_referenced", "_item_skill_companion_rev", "_live_companion_item_ids",
    "_live_companion_person_ids", "_live_companion_skill_ids", "_load_json_dict", "_person_companion_rev",
    "_protected_roots", "_prune_orphan_created_labels", "_read_effective_table_ids_from_dir", "_rebuild_baseline_maps",
    "_recompute_dirty_flags", "_reindex_support_groups", "_resolve_target_ids_for_gamedata_dir", "_resolve_target_ids_for_project",
    "_revert_job_labels", "_row_changed_fields", "_snapshot_dependency_baseline", "_support_rows_sig",
    "_three_way_merge_msg_states", "_update_owned_bin_fields", "_update_owned_msg_keys", "_vanilla_file_inodes",
    "all_job_ids", "all_job_statuses", "all_ride_ids", "all_support_group_statuses",
    "apply_job_form_edits", "apply_ride_all_tiers_delta", "apply_stat_group_op", "apply_support_group_delta",
    "attach_companions", "batch_edit_jobs", "cc_condition_display", "cc_condition_label",
    "cc_condition_options", "classify_job", "clone_support_group", "copy_from_job",
    "copy_support_group_values", "delete_added_support_group", "dismount_of", "export_project",
    "export_romfs", "field_comparison", "field_def", "field_defs",
    "find_job_character_links", "find_job_references", "find_job_row", "find_ride_row",
    "find_shared_text_users", "fork_job_text_label", "has_unsaved_changes", "is_g0_mod",
    "item_help", "item_name", "item_picker_entries", "job_appearance_summary",
    "job_help", "job_meta_for_person_editor", "job_name", "job_skill_learning_links",
    "job_status", "jobs_table", "jobs_using_ride", "jobs_using_support",
    "mounted_of", "person_name", "person_picker_entries", "resolve_batch_target_jids",
    "restore_field_vanilla", "restore_job_vanilla", "restore_ride_vanilla", "restore_support_group_vanilla",
    "ride_info", "ride_is_editable", "ride_name", "ride_status",
    "ride_table", "ride_tier_stats", "save_to_mod_dir", "set_job_text",
    "set_romfs_root", "skill_help", "skill_name", "skill_picker_entries",
    "support_group_is_editable", "support_group_is_vanilla", "support_group_max_preview", "support_group_names",
    "support_group_origin", "support_group_summary", "support_table", "sync_with_dismount_partner",
    "undo_job", "undo_ride", "undo_support_group", "unsaved_summary",
    "update_job_fields", "update_ride_fields", "update_support_group_rows", "validate_for_export",
    "vanilla_support_group_summary",
})

# Exact 156 method names on JobConfigEditorFrame frozen from baseline commit eea322a.
EXPECTED_JOB_EDITOR_FRAME_METHODS: frozenset[str] = frozenset({
    "__init__", "_add_banned_person", "_add_cond_group", "_add_dedicated_equip",
    "_add_ride_skill", "_add_skill", "_apply_current_form", "_apply_job_support_binding",
    "_apply_ride_edits", "_apply_support_group_edits", "_apply_weapon_preset", "_bind_draft_tracers",
    "_build_appearance_tab", "_build_basic_tab", "_build_cc_tab", "_build_left_panel",
    "_build_mount_tab", "_build_raw_tab", "_build_right_panel", "_build_skills_tab",
    "_build_stats_tab", "_build_support_tab", "_build_ui", "_build_weapons_tab",
    "_clear_skill_cat", "_clone_support_group_dialog", "_confirm_shared_ride_edit", "_confirm_shared_support_edit",
    "_copy_ally_enemy_skills", "_copy_from_other_job", "_copy_support_from_other", "_del_cond_group",
    "_delete_current_support_group", "_discard_current_draft", "_edit_cond_group", "_edit_selected_raw_field",
    "_ensure_form_applied", "_export_project", "_export_romfs", "_field_has_unapplied_draft",
    "_fmt_item_ref", "_fmt_job_ref", "_fmt_ride_ref", "_fork_text",
    "_guard_overlapping_draft", "_guard_ride_draft", "_guard_support_draft", "_guard_unapplied_draft",
    "_guard_unapplied_draft_detail", "_init_sash", "_is_appearance_tab_active", "_is_raw_tab_active",
    "_is_skills_tab_active", "_job_icon_params", "_jump_banned_person", "_jump_dedicated_equip",
    "_jump_item_var", "_jump_job_var", "_jump_linked_char", "_jump_ride_skill",
    "_jump_selected_growth_skill", "_jump_selected_ref", "_jump_selected_skill", "_jump_support_user_job",
    "_load_job_row_thumb", "_load_ride_tier_into_entries", "_locate_current_job_ride", "_locate_current_job_support_group",
    "_make_scroll_tab", "_mark_form_dirty", "_mark_ride_dirty", "_mark_support_dirty",
    "_move_skill", "_notify_changed", "_on_click_global_ref", "_on_help_text_modified",
    "_on_job_select", "_on_ride_selected", "_on_ride_tier_combo_select", "_on_ride_tier_tree_select",
    "_on_support_group_selected", "_on_tab_changed", "_open_batch_edit_dialog", "_open_support_tab_for_current_job",
    "_parse_ref_id", "_pick_item_into", "_pick_job_into", "_pick_romfs_dir",
    "_populate_appearance_tab", "_populate_job", "_populate_ride_editor", "_populate_support_group",
    "_quick_cc_clear", "_quick_ride_all_tiers_delta", "_quick_stat_op", "_quick_support_delta",
    "_refresh_appearance_tab_if_active", "_refresh_banned_tree", "_refresh_char_link_tree", "_refresh_companion_readonly_views",
    "_refresh_cond_trees", "_refresh_dedicated_equip_tree", "_refresh_dismount_diff", "_refresh_growth_learn_if_active",
    "_refresh_growth_learn_tree", "_refresh_header_icon", "_refresh_job_list", "_refresh_mount_detail",
    "_refresh_raw_tab_if_active", "_refresh_raw_tree", "_refresh_refs_tree", "_refresh_ride_skill_trees",
    "_refresh_ride_tiers_tree", "_refresh_skill_cat_buttons", "_refresh_skill_tree", "_refresh_static_comboboxes",
    "_refresh_support_share_banner", "_refresh_support_users_tree", "_remove_banned_person", "_remove_dedicated_equip",
    "_remove_ride_skill", "_remove_skill", "_render_growth_learn_tree", "_replace_skill",
    "_restore_current_ride_vanilla", "_restore_current_support_group_vanilla", "_restore_current_vanilla", "_restore_selected_raw_field",
    "_restore_single_field", "_run_scheduled_filter_refresh", "_run_scheduled_raw_search_refresh", "_save_to_mod",
    "_schedule_filter_refresh", "_schedule_raw_search_refresh", "_select_skill_cat", "_switch_to_dismount_partner",
    "_switch_to_job", "_sync_dismount_sections", "_sync_fields_to_widgets", "_undo_current_job",
    "_undo_current_ride", "_undo_current_support_group", "_update_dirty_lbl", "_update_shared_text_hints",
    "_update_support_bind_hint", "_update_support_hint", "apply_theme", "has_unapplied_draft",
    "has_unsaved_changes", "load_session", "refresh_all_views", "select_job_by_id",
    "select_ride_by_id", "select_support_group", "set_romfs_dir", "set_session",
})

MODEL_REEXPORT_SYMBOLS: tuple[str, ...] = (
    "HERE", "RANK_LABELS", "SEX_LABELS", "MOVE_TYPE_LABELS", "SYSTEM_LABELS", "DEPLOY_LABELS",
    "AI_THINK_LABELS", "REFUND_EXAM_LABELS", "ENUM_TABLES", "STAT_FIELDS", "STAT_GROUPS",
    "WEAPON_APTITUDE_FIELDS", "MASTERY_RANK_LABELS", "SHARED_CHOICE_NONE", "SHARED_CHOICE_FIELDS",
    "SKILL_ARRAY_FIELDS", "REF_FIELDS", "CC_PROGRESS_CONDITIONS", "CC_ROUTE_CONDITIONS",
    "_CC_STATIC_LABELS", "SUPPORT_EMPTY_GROUP", "SUPPORT_STAT_FIELDS", "RIDE_KIND_LABELS",
    "RIDE_SCALAR_FIELDS", "RIDE_SKILL_ARRAY_FIELDS", "RIDE_STAT_TIERS", "SUPPORT_STAGE_LABELS",
    "WEAPON_BONUS_BOUNDS", "BATCH_PRESETS", "SCALAR_TYPE_BOUNDS", "INFERRED_FIELDS",
    "_build_field_labels", "FIELD_LABELS_ZH", "format_enum_value", "parse_enum_choice",
    "decode_extra_bounds", "_UNSET", "_effective_int_bounds", "_norm_val", "_sha256_bytes",
    "_dir_fs_id", "_file_sha256_hex", "_fnv1_64_low32", "_coerce_job_field", "_backup_file",
    "_read_table_ids_cached", "_read_msg_state", "_copy_msg_state", "_msg_entry_sig",
    "_msg_states_equal", "_write_edited_msbt_text", "_unrepresentable_control_tag_keys",
    "_copy_msg_entry", "JobRowStatus",
)

DIALOG_REEXPORT_SYMBOLS: tuple[str, ...] = (
    "_fmt_short",
    "_SimpleListPickerDialog",
    "_ConditionGroupDialog",
    "_MultiJobPickerDialog",
    "_BatchEditJobsDialog",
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


class TestJobConfigDagAndIsolation(unittest.TestCase):
    def test_zero_cycles_full_and_runtime_ast(self) -> None:
        universe = set(ALL_JOB_CONFIG_MODULES)
        for include_tc in (True, False):
            graph = {
                mod: (_collect_imports(ROOT / f"{mod}.py", include_type_checking=include_tc) & universe) - {mod}
                for mod in ALL_JOB_CONFIG_MODULES
            }
            sccs = _find_sccs(graph)
            mutual_2 = sorted(
                [a, b]
                for a, bs in graph.items()
                for b in bs
                if a < b and a in graph.get(b, set())
            )
            label = "full-AST" if include_tc else "runtime-AST"
            self.assertEqual(sccs, [], f"{label} SCCs found in job_config subsystem: {sccs}")
            self.assertEqual(mutual_2, [], f"{label} 2-cycles found in job_config subsystem: {mutual_2}")

    def test_strict_layer_ordering_and_mixin_isolation(self) -> None:
        for label, ranks, host, mixins, base_mod in (
            ("headless", HEADLESS_LAYER_RANK, "job_config", HEADLESS_MIXIN_MODULES, "job_config_models"),
            ("ui", UI_LAYER_RANK, "job_config_ui", UI_MIXIN_MODULES, "job_config_ui_dialogs"),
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
        forbidden = (*UI_MODULES, "mod_viewer", "tkinter")
        for mod in HEADLESS_MODULES:
            imps = _collect_imports(ROOT / f"{mod}.py", include_type_checking=True)
            for bad in forbidden:
                self.assertNotIn(bad, imps, f"Headless module {mod} must not import {bad}")
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                (
                    f"import sys; sys.path.insert(0, {str(ROOT)!r}); "
                    "import job_config; "
                    "bad = [m for m in ('tkinter', 'job_config_ui', 'job_config_ui_dialogs', 'mod_viewer') if m in sys.modules]; "
                    "assert not bad, f'Unexpected runtime imports: {bad}'"
                ),
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)

    def test_dialogs_have_zero_host_dependency_even_in_function_bodies(self) -> None:
        dlg_path = ROOT / "job_config_ui_dialogs.py"
        imps = _collect_imports(dlg_path, include_type_checking=True)
        for forbidden in ("job_config_ui", *UI_MIXIN_MODULES, "mod_viewer"):
            self.assertNotIn(forbidden, imps, f"job_config_ui_dialogs must not import {forbidden}")

        tree = ast.parse(dlg_path.read_text(encoding="utf-8"), filename=dlg_path.name)
        name_hits = [
            node.lineno
            for node in ast.walk(tree)
            if isinstance(node, ast.Name) and node.id == "JobConfigEditorFrame"
        ]
        attr_hits = [
            node.lineno
            for node in ast.walk(tree)
            if isinstance(node, ast.Attribute) and node.attr == "JobConfigEditorFrame"
        ]
        self.assertEqual(name_hits, [], f"Direct Name refs to JobConfigEditorFrame in dialogs: {name_hits}")
        self.assertEqual(attr_hits, [], f"Direct Attribute refs to JobConfigEditorFrame in dialogs: {attr_hits}")


class TestJobConfigMethodPartitionsAndDescriptors(unittest.TestCase):
    def test_job_config_session_partition_staticmethods_and_type_hints(self) -> None:
        self.assertTrue(issubclass(jc.JobConfigSession, jc_rs.JobRideSupportMixin))
        self.assertTrue(issubclass(jc.JobConfigSession, jc_refs.JobRefsLinksMixin))
        self.assertTrue(issubclass(jc.JobConfigSession, jc_io.JobExportIoMixin))

        specs = (
            (jc_rs.JobRideSupportMixin, 33),
            (jc_refs.JobRefsLinksMixin, 28),
            (jc_io.JobExportIoMixin, 26),
            (jc.JobConfigSession, 50),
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
                if cls is not jc.JobConfigSession:
                    self.assertNotIn(name, ("__init__",), f"{cls.__name__} must not define __init__")
                fn_obj = raw_obj.__func__ if isinstance(raw_obj, (staticmethod, classmethod)) else raw_obj
                typing.get_type_hints(fn_obj)
        self.assertEqual(total, 137)
        self.assertSetEqual(set(seen), set(EXPECTED_JOB_SESSION_METHODS))

        expected_statics = (
            (jc_rs.JobRideSupportMixin, "_find_support_group"),
            (jc_rs.JobRideSupportMixin, "_support_rows_sig"),
            (jc_rs.JobRideSupportMixin, "_reindex_support_groups"),
            (jc_rs.JobRideSupportMixin, "_coerce_support_s16"),
            (jc_refs.JobRefsLinksMixin, "_flatten_cond_tokens"),
            (jc_refs.JobRefsLinksMixin, "_format_asset_cond"),
            (jc.JobConfigSession, "_load_json_dict"),
            (jc.JobConfigSession, "_find_msg_file"),
        )
        self.assertEqual(len(expected_statics), 8)
        for owner, name in expected_statics:
            self.assertIsInstance(inspect.getattr_static(owner, name), staticmethod, f"{owner.__name__}.{name}")
            self.assertIsInstance(inspect.getattr_static(jc.JobConfigSession, name), staticmethod, f"JobConfigSession.{name}")

    def test_job_editor_frame_partition_staticmethod_and_type_hints(self) -> None:
        self.assertTrue(issubclass(jui.JobConfigEditorFrame, jui_ms.JobMountSupportUiMixin))
        self.assertTrue(issubclass(jui.JobConfigEditorFrame, jui_cc.JobCombatCcUiMixin))
        self.assertTrue(issubclass(jui.JobConfigEditorFrame, jui_in.JobInspectUiMixin))
        self.assertTrue(issubclass(jui.JobConfigEditorFrame, BaseModEditorFrame))
        self.assertIn("_managed_after_attrs", jui.JobConfigEditorFrame.__dict__)
        self.assertEqual(
            jui.JobConfigEditorFrame._managed_after_attrs,
            ("_filter_after_id", "_raw_search_after_id"),
        )

        specs = (
            (jui_ms.JobMountSupportUiMixin, 45),
            (jui_cc.JobCombatCcUiMixin, 38),
            (jui_in.JobInspectUiMixin, 18),
            (jui.JobConfigEditorFrame, 55),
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
                if cls is not jui.JobConfigEditorFrame:
                    self.assertNotIn(name, ("__init__",), f"{cls.__name__} must not define __init__")
                fn_obj = raw_obj.__func__ if isinstance(raw_obj, (staticmethod, classmethod)) else raw_obj
                typing.get_type_hints(fn_obj)
        self.assertEqual(total, 156)
        self.assertSetEqual(set(seen), set(EXPECTED_JOB_EDITOR_FRAME_METHODS))

        self.assertIsInstance(inspect.getattr_static(jui.JobConfigEditorFrame, "_parse_ref_id"), staticmethod)
        self.assertEqual(
            str(inspect.signature(jui.JobConfigEditorFrame._parse_ref_id)),
            "(raw: 'str') -> 'str'",
        )

    def test_parse_ref_id_nested_parentheses_behavior_parity(self) -> None:
        cases = (
            ("中文名 (JID_Foo(Bar))", "JID_Foo(Bar)"),
            ("枪骑兵 (JID_Test(Alt))", "JID_Test(Alt)"),
            ("JID_Hero (勇者)", "JID_Hero"),
            ("显示名 (custom_id)", "custom_id"),
            ("  JID_Plain  ", "JID_Plain"),
            ("  IID_Sword(EX)  ", "IID_Sword(EX)"),
            ("", ""),
        )
        for raw, expected in cases:
            self.assertEqual(jui_dlg._parse_ref_id(raw), expected, raw)
            self.assertEqual(jui.JobConfigEditorFrame._parse_ref_id(raw), expected, raw)


class TestJobConfigFacadeAndMonkeypatchSafety(unittest.TestCase):
    def test_facade_reexports_are_identical(self) -> None:
        self.assertEqual(len(MODEL_REEXPORT_SYMBOLS), 54)
        for sym in MODEL_REEXPORT_SYMBOLS:
            self.assertTrue(hasattr(jc, sym), f"job_config missing {sym}")
            self.assertIs(getattr(jc, sym), getattr(jc_models, sym), f"job_config.{sym} diverged")

        for sym in DIALOG_REEXPORT_SYMBOLS:
            self.assertTrue(hasattr(jui, sym), f"job_config_ui missing {sym}")
            self.assertIs(getattr(jui, sym), getattr(jui_dlg, sym), f"job_config_ui.{sym} diverged")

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
        for mod_obj in (jui_dlg, jui_ms, jui_cc, jui_in):
            self.assertIs(jui.messagebox, mod_obj.messagebox, mod_obj.__name__)
        for mod_obj in (jui_ms, jui_in):
            self.assertIs(jui.simpledialog, mod_obj.simpledialog, mod_obj.__name__)

        forbidden_from = {"tkinter.messagebox", "tkinter.filedialog", "tkinter.simpledialog"}
        bad: list[tuple[str, int, str]] = []
        for mod in UI_MODULES:
            tree = ast.parse((ROOT / f"{mod}.py").read_text(encoding="utf-8"), filename=f"{mod}.py")
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module in forbidden_from:
                    bad.append((mod, node.lineno, node.module))
        self.assertEqual(bad, [], f"Direct dialog from-imports break existing monkeypatches: {bad}")


class TestJobConfigCiWorkflowLists(unittest.TestCase):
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
        for mod in NEW_JOB_CONFIG_MODULES:
            self.assertIn(mod, checks_mods, f"checks.yml missing {mod}")
        self.assertIn("test_job_config_architecture", checks_text)

        rel_text = (ROOT / ".github/workflows/release-mod.yml").read_text(encoding="utf-8")
        matches = re.findall(r"for module in \((.*?)\):", rel_text, re.S)
        self.assertEqual(len(matches), 2)
        parsed: dict[str, list[str]] = {}
        for label, block in (("windows", matches[0]), ("linux", matches[1])):
            mods = re.findall(r'"([^"]+)"', block)
            self.assertEqual(len(mods), 88, label)
            self.assertEqual(len(mods), len(set(mods)), f"Duplicate modules in release-mod.yml ({label})")
            self.assertEqual(set(mods), expected_release_set, f"release-mod.yml ({label}) mismatch")
            for mod in NEW_JOB_CONFIG_MODULES:
                self.assertIn(mod, mods, f"{label}: missing {mod}")
            parsed[label] = mods
        self.assertEqual(set(parsed["windows"]), set(parsed["linux"]))


if __name__ == "__main__":
    unittest.main()
