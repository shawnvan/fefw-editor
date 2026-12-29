"""Architectural, DAG, facade-compatibility, and CI-manifest guards for the Phase 3 merge subsystem.

Contains zero real game data and performs zero writes inside the repository.
"""
from __future__ import annotations

import ast
import inspect
from pathlib import Path
import re
import subprocess
import sys
from tkinter import ttk
import typing
import unittest

import gamedata_bin as gb
import mod_merge as mm
import mod_merge_analyze as mm_analyze
import mod_merge_diagnostics as mm_diag
import mod_merge_export as mm_export
import mod_merge_fingerprint as mm_fp
import mod_merge_inputs as mm_inputs
import mod_merge_models as mm_models
import mod_merge_plan as mm_plan
import mod_merge_preflight as mm_preflight
import mod_merge_preview as mm_preview
import mod_merge_ui as mm_ui
import mod_merge_ui_plan as mm_ui_plan
import mod_merge_ui_preflight as mm_ui_preflight
import mod_merge_ui_preview_panel as mm_ui_preview_panel
import mod_merge_validate as mm_validate

ROOT = Path(__file__).resolve().parent

NEW_MERGE_MODULES = (
    "mod_merge_models",
    "mod_merge_diagnostics",
    "mod_merge_fingerprint",
    "mod_merge_inputs",
    "mod_merge_validate",
    "mod_merge_analyze",
    "mod_merge_export",
)

LEAF_MERGE_MODULES = (
    "mod_merge_bin_structure",
    "mod_merge_dispos",
    "mod_merge_face",
    "mod_merge_icon",
    "mod_merge_msbt",
    "mod_merge_terrain",
)

# Strict layered DAG ranks for runtime imports across the merge subsystem.
MERGE_LAYER_RANK: dict[str, int] = {
    # Leaf format engines
    "mod_merge_bin_structure": -1,
    "mod_merge_dispos": -1,
    "mod_merge_face": -1,
    "mod_merge_icon": -1,
    "mod_merge_msbt": -1,
    "mod_merge_terrain": -1,
    # Layer 0
    "mod_merge_models": 0,
    "mod_merge_diagnostics": 0,
    "mod_merge_fingerprint": 0,
    # Layer 1
    "mod_merge_inputs": 1,
    # Layer 2
    "mod_merge_validate": 2,
    # Layer 3
    "mod_merge_analyze": 3,
    "mod_merge_export": 3,
    # Layer 4
    "mod_merge_preview": 4,
    "mod_merge_plan": 4,
    "mod_merge_preflight": 4,
    # Layer 5
    "mod_merge": 5,
}

ALL_NON_UI_MERGE_MODULES = tuple(sorted(MERGE_LAYER_RANK))

MERGE_UI_MIXIN_MODULES = (
    "mod_merge_ui_preview_panel",
    "mod_merge_ui_plan",
    "mod_merge_ui_preflight",
)

MERGE_UI_MODULES = (
    *MERGE_UI_MIXIN_MODULES,
    "mod_merge_ui",
)

# Exact 112 method names on ModMergeFrame frozen from baseline commit 900e550 (no runtime Git dependency).
EXPECTED_MOD_MERGE_FRAME_METHODS: frozenset[str] = frozenset({
    "__init__", "_apply_pending_romfs_dir_if_any", "_apply_preflight_report", "_build_ui",
    "_cancel_export_poll", "_cancel_face_preview_poll", "_cancel_load_poll", "_cancel_poll",
    "_cancel_preflight_poll", "_check_fresh_preview", "_clear_face_preview_state", "_clear_preflight_state",
    "_close_active_load_dialog", "_close_preflight_candidate_win", "_close_preflight_report_win", "_close_reuse_report_win",
    "_copy_text_to_clipboard", "_effective_item_result_and_status", "_ensure_face_preview_worker", "_face_preview_worker_loop",
    "_fill_a_with_active_mod", "_finish_plan_load_on_main", "_format_item_detail", "_format_item_reuse_lines",
    "_get_filtered_preflight_issues", "_get_filtered_preview_files", "_handle_export_success", "_hide_face_preview_panel",
    "_hide_job_composite_strip", "_invalidate_in_flight", "_is_busy", "_is_preflight_report_fresh",
    "_jump_to_item_iid", "_mark_preflight_stale", "_on_file_select", "_on_item_select",
    "_on_preflight_button_click", "_on_toggle_preview_checker", "_open_full_value_dialog", "_open_warnings_dialog",
    "_pick_mod_a", "_pick_mod_b", "_pil_to_tk_photo_main", "_poll_analysis_worker",
    "_poll_export_worker", "_poll_face_preview_worker", "_poll_plan_load_worker", "_poll_preflight_worker",
    "_preview_meta_for_item", "_prompt_plan_load_confirmation", "_prompt_preflight_candidate_picker", "_prompt_preview_conflict_picker",
    "_put_face_cache", "_record_export_target_dirs", "_record_exported_target_dir", "_refresh_file_tree",
    "_refresh_item_tree", "_refresh_notice_bar", "_refresh_preflight_banner", "_refresh_preflight_issue_list",
    "_refresh_preflight_report_dialog", "_refresh_preview_file_list", "_refresh_preview_tab", "_refresh_reuse_banner_and_dialog",
    "_refresh_reuse_report_dialog", "_refresh_source_labels", "_refresh_summary_and_views", "_relax_filters_for_target",
    "_render_face_slot", "_resolve_face_side_spec", "_resolve_job_layer_disk_source", "_reuse_filter_mode",
    "_save_filter_state_once", "_selected_conflict_ids", "_set_detail_text", "_show_face_preview_panel",
    "_sync_busy_controls", "_update_face_preview_for_item", "_update_face_result_banner", "_update_job_composite_strip",
    "apply_choice_to_selection", "apply_theme", "cancel_plan_load", "cancel_preflight",
    "clear_choice_on_selection", "clear_plan", "destroy", "export_merged_romfs",
    "is_exporting", "is_face_preview_loading", "is_loading_plan", "is_preflighting",
    "load_merge_plan", "locate_preflight_issue", "locate_preview_conflict", "locate_preview_file",
    "on_hidden", "on_shown", "open_face_zoom_dialog", "open_preflight_report_dialog",
    "open_reuse_report_dialog", "refresh_unsaved_notice", "restore_saved_filters", "save_merge_plan",
    "set_active_mod_dir", "set_mod_a", "set_mod_b", "set_romfs_dir",
    "set_vanilla_dir", "start_analysis", "start_preflight", "undo_last_choice",
})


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


class TestMergeSubsystemDagAndCycles(unittest.TestCase):
    def test_zero_cycles_full_and_runtime_ast(self) -> None:
        universe = set(ALL_NON_UI_MERGE_MODULES)
        for include_tc in (True, False):
            graph = {
                mod: (_collect_imports(ROOT / f"{mod}.py", include_type_checking=include_tc) & universe) - {mod}
                for mod in ALL_NON_UI_MERGE_MODULES
            }
            sccs = _find_sccs(graph)
            mutual_2 = sorted(
                [a, b]
                for a, bs in graph.items()
                for b in bs
                if a < b and a in graph.get(b, set())
            )
            label = "full-AST" if include_tc else "runtime-AST"
            self.assertEqual(sccs, [], f"{label} SCCs found in merge subsystem: {sccs}")
            self.assertEqual(mutual_2, [], f"{label} 2-cycles found in merge subsystem: {mutual_2}")

    def test_strict_runtime_layer_ordering(self) -> None:
        universe = set(MERGE_LAYER_RANK)
        # Explicit directed intra-layer DAG edges permitted by the G1 architecture:
        # - mod_merge_fingerprint builds on mod_merge_models (FileDigest, MergeError, RESOURCE_* constants)
        # - mod_merge_preflight orchestrates mod_merge_preview to attach FinalDiffPreviewSnapshot
        allowed_same_layer = {
            ("mod_merge_diagnostics", "mod_merge_models"),
            ("mod_merge_fingerprint", "mod_merge_models"),
            ("mod_merge_preflight", "mod_merge_preview"),
        }
        violations: list[tuple[str, int, str, int]] = []
        for mod, rank in sorted(MERGE_LAYER_RANK.items()):
            deps = _collect_imports(ROOT / f"{mod}.py", include_type_checking=False) & universe
            for dep in sorted(deps):
                if dep == mod:
                    continue
                dep_rank = MERGE_LAYER_RANK[dep]
                # Leaf engines (-1) may depend on other leaf engines; all layers >= 0 must strictly point downward.
                if rank == -1 and dep_rank == -1:
                    continue
                if (mod, dep) in allowed_same_layer:
                    continue
                if dep_rank >= rank:
                    violations.append((mod, rank, dep, dep_rank))
        self.assertEqual(violations, [], f"Layer ordering violations: {violations}")

    def test_upper_and_new_modules_never_import_mod_merge(self) -> None:
        forbidden = (*NEW_MERGE_MODULES, "mod_merge_plan", "mod_merge_preflight", "mod_merge_preview")
        for mod in forbidden:
            full_imps = _collect_imports(ROOT / f"{mod}.py", include_type_checking=True)
            self.assertNotIn("mod_merge", full_imps, f"{mod}.py must not import mod_merge")

    def test_layer3_independence_and_no_fp_hack(self) -> None:
        analyze_src = (ROOT / "mod_merge_analyze.py").read_text(encoding="utf-8")
        analyze_imps = _collect_imports(ROOT / "mod_merge_analyze.py", include_type_checking=True)
        export_imps = _collect_imports(ROOT / "mod_merge_export.py", include_type_checking=True)

        self.assertNotIn("mod_merge_plan", analyze_imps)
        self.assertNotIn("mod_merge_export", analyze_imps)
        self.assertNotIn("_get_plan_fp_mod", analyze_src)
        self.assertNotIn("_PLAN_FP_MOD", analyze_src)
        self.assertNotIn("mod_merge_analyze", export_imps)

    def test_diagnostics_does_not_import_preview_at_runtime(self) -> None:
        full_imps = _collect_imports(ROOT / "mod_merge_diagnostics.py", include_type_checking=True)
        self.assertNotIn("mod_merge_preview", full_imps)
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                (
                    f"import sys; sys.path.insert(0, {str(ROOT)!r}); "
                    "import mod_merge_diagnostics; "
                    "assert 'mod_merge_preview' not in sys.modules, 'mod_merge_preview was imported at runtime!'"
                ),
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)

    def test_new_modules_preserve_module_attribute_imports_for_monkeypatching(self) -> None:
        watched = {"os", "shutil", "tempfile", "gamedata_bin"}
        bad: list[tuple[str, int, str]] = []
        for mod in NEW_MERGE_MODULES:
            tree = ast.parse((ROOT / f"{mod}.py").read_text(encoding="utf-8"), filename=f"{mod}.py")
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module:
                    base = node.module.split(".")[0]
                    if base in watched:
                        bad.append((mod, node.lineno, node.module))
        self.assertEqual(bad, [], f"Disallowed from-imports breaking monkeypatching: {bad}")


class TestMergeFacadeAndReexports(unittest.TestCase):
    def test_facade_module_attribute_reexports(self) -> None:
        import os
        import shutil
        import tempfile

        self.assertIs(mm.os, os)
        self.assertIs(mm.shutil, shutil)
        self.assertIs(mm.tempfile, tempfile)
        self.assertIs(mm.gb, gb)

    def test_facade_symbol_identity_with_owning_modules(self) -> None:
        expected_owners: dict[object, tuple[str, ...]] = {
            mm_models: (
                "HERE", "CHOICE_A", "CHOICE_B", "CHOICE_BASE", "VALID_CHOICES",
                "_FIELD_ZH_LABELS", "_STATUS_LABELS", "_G0_MARKER_FILES", "_PATCH_PROJECT_MARKERS",
                "_RELIANCE_COL", "_PERSON_SENTINELS", "RESOURCE_TABLE_NAME", "RESOURCE_FIELD_NAME",
                "RESOURCE_FIELD_DISPLAY", "RESOURCE_DROP_ADDED_DISPLAY", "RESOURCE_REVERT_BASE_DISPLAY",
                "_DEF_CATALOG_FILES", "_CONFIRMED_REF_SPECS", "_DISPOS_AI_ARG_SPECS",
                "MergeError", "MergeInputError", "MergeStaleInputError", "MergeConflictUnresolvedError",
                "MergeBlockedError", "MergeValidationError", "MergePathError", "MergeCancelledError",
                "FileDigest", "MergeItem", "FaceBaselineRecord", "FilePlan", "MergePlan",
                "make_conflict_id", "make_resource_conflict_id", "parse_resource_conflict_id",
                "format_value_full", "format_value_short", "_is_valid_choice", "_is_gamedata_bin",
                "_is_dispos_bin", "_is_special_data_bin", "_bins_structurally_equal", "_find_rel_by_lower",
                "compute_effective_person_slot_remaps", "_make_person_remap_item",
                "build_effective_items_for_choices", "_aggregate_unknown_tid_warnings",
                "_build_companion_dep_map", "_target_kind_touched_files",
            ),
            mm_inputs: (
                "MergeNameResolver", "_paths_overlap", "_detect_patch_project", "_detect_g0_in_mod",
                "resolve_and_validate_vanilla", "resolve_and_validate_mod_input", "_VanillaPathIndex",
                "_normalize_new_romfs_rel", "_same_optional_root", "_find_face_candidates_in_root",
                "_dedup_fs_paths", "_path_mixes_with_mod", "_vanilla_face_candidate_roots",
                "resolve_face_baseline_pack", "resolve_icon_baseline_pack", "_DISPOS_COMPANION_SPECS",
                "_ALL_DISPOS_COMPANION_BINS_LOW", "_STRICT_COMPANION_BINS_LOW",
                "_resolve_companion_vanilla_strict", "_resolve_icon_companion_vanilla_strict",
                "_mod_disk_path", "find_vanilla_file", "_probe_vanilla_file_strict", "_digest_file",
                "_scan_mod_root", "_verify_inputs_unchanged_structured", "verify_inputs_unchanged",
                "_ORIG_VERIFY_INPUTS_UNCHANGED",
            ),
            mm_validate: (
                "_check_person_reliance_post_integrity", "_MergedLayeredView",
                "_validate_job_bin_standalone", "_conflict_hint_for_id",
                "_iter_dispos_ai_arg_refs_detailed", "_iter_dispos_ai_arg_refs",
                "_iter_str_tokens", "_iter_table_row_ref_entries_structured",
                "_iter_table_row_ref_entries", "_collect_terrain_tid_refs_structured",
                "_resolve_system_icon_tex_names_best_effort", "validate_merged_outputs_standalone",
            ),
            mm_analyze: (
                "_make_blocker_item", "_event_to_merge_item", "_conflict_dict_to_merge_item",
                "_translate_conflict_reason", "_analyze_person_and_reliance", "_analyze_regular_bin",
                "_analyze_msbt_file", "_analyze_terrain_file", "_analyze_face_file",
                "_load_icon_companion_bins_for_analysis", "_analyze_icon_file",
                "_analyze_resource_file", "analyze_merge",
            ),
            mm_export: (
                "_write_staged_blob", "_collect_protected_inodes_merge", "validate_merge_export_target",
                "_PreparedMergeBuild",
                "_lookup_value_by_row_id", "_deliver_into_empty_dir", "_build_merged_bin_for_export",
                "_normalize_output_path_segment_key", "_detect_staged_output_path_collisions",
                "_detect_illegal_top_level_romfs_paths", "_verify_staged_physical_manifest",
                "_build_merged_person_reliance_for_export", "_collect_plan_and_choice_issues",
                "_raise_for_plan_and_choice_issues", "_collect_input_drift_issues",
                "_raise_for_input_drifts", "_build_resource_for_export",
                "verify_resource_choices_readback", "_prepare_merge_outputs", "export_merge",
            ),
            mm_preflight: ("PreflightIssue", "PreflightReport", "preflight_merge"),
        }
        for owner, names in expected_owners.items():
            owner_name = getattr(owner, "__name__", str(owner))
            for sym in names:
                self.assertTrue(hasattr(mm, sym), f"mod_merge missing {sym}")
                self.assertIs(getattr(mm, sym), getattr(owner, sym), f"mod_merge.{sym} != {owner_name}.{sym}")
        self.assertIs(mm.mmpf, mm_diag)

    def test_exception_inheritance_chains(self) -> None:
        for sub in (
            mm.MergeInputError,
            mm.MergeStaleInputError,
            mm.MergeConflictUnresolvedError,
            mm.MergeBlockedError,
            mm.MergeValidationError,
            mm.MergePathError,
            mm.MergeCancelledError,
        ):
            self.assertTrue(issubclass(sub, mm.MergeError), sub)
            self.assertTrue(issubclass(sub, Exception), sub)

        self.assertTrue(issubclass(mm_plan.MergePlanError, mm.MergeError))
        self.assertTrue(issubclass(mm_plan.MergePlanFormatError, mm_plan.MergePlanError))
        self.assertTrue(issubclass(mm_plan.MergePlanVersionError, mm_plan.MergePlanFormatError))
        self.assertTrue(issubclass(mm_plan.MergePlanLimitError, mm_plan.MergePlanFormatError))
        self.assertTrue(issubclass(mm_plan.MergePlanPathError, mm_plan.MergePlanError))
        self.assertTrue(issubclass(mm_plan.MergePlanPathError, mm.MergePathError))
        self.assertTrue(issubclass(mm_plan.MergePlanStaleError, mm_plan.MergePlanError))
        self.assertTrue(issubclass(mm_plan.MergePlanStaleError, mm.MergeStaleInputError))

    def test_preflight_and_plan_reexports_are_identical(self) -> None:
        diag_names = [
            name for name in dir(mm_diag)
            if not (name.startswith("__") and name.endswith("__"))
            and name not in {
                "annotations", "collections", "dataclass", "hashlib", "json",
                "Any", "Iterable", "mmd", "FinalDiffPreviewSnapshot",
            }
        ]
        self.assertEqual(len(diag_names), 67, sorted(diag_names))
        for sym in diag_names:
            self.assertIs(getattr(mm_preflight, sym), getattr(mm_diag, sym), f"preflight missing/diverged {sym}")
        self.assertIs(mm_preview.FinalDiffPreviewSnapshot, mm_models.FinalDiffPreviewSnapshot)
        self.assertIs(mm_diag.FinalDiffPreviewSnapshot, mm_models.FinalDiffPreviewSnapshot)
        self.assertIs(mm_preview.PreviewFileEntry, mm_models.PreviewFileEntry)
        self.assertIs(mm_preview.PreviewDecisionEntry, mm_models.PreviewDecisionEntry)
        self.assertIs(mm_preview._count_base_decision_kinds, mm_models._count_base_decision_kinds)

        fp_names = [
            "FINGERPRINT_VERSION", "MAX_LOCATOR_STR_LEN", "MAX_REL_PATH_LEN", "MAX_CONFLICT_ID_LEN",
            "CONFLICT_KIND_BIN_FIELD", "CONFLICT_KIND_BIN_STRUCT_ROW", "CONFLICT_KIND_BIN_STRUCT_GROUP",
            "CONFLICT_KIND_MSBT", "CONFLICT_KIND_TERRAIN", "CONFLICT_KIND_FACE", "CONFLICT_KIND_ICON",
            "CONFLICT_KIND_DISPOS", "CONFLICT_KIND_RESOURCE", "VALID_CONFLICT_KINDS",
            "_SHA256_RE", "_WIN_DRIVE_RE",
            "MergePlanError", "MergePlanFormatError", "MergePlanVersionError",
            "MergePlanLimitError", "MergePlanPathError", "MergePlanStaleError",
            "_validate_rel_path", "_validate_sha256", "_CanonicalHasher",
            "_truncate_locator", "_classify_bin_field_identity", "_hash_struct_row_snapshot",
            "compute_bin_field_semantic_fp", "compute_bin_struct_semantic_fp",
            "compute_msbt_semantic_fp", "compute_terrain_semantic_fp",
            "compute_face_semantic_fp", "compute_icon_semantic_fp",
            "compute_dispos_semantic_fp", "compute_resource_semantic_fp",
        ]
        for sym in fp_names:
            self.assertIs(getattr(mm_plan, sym), getattr(mm_fp, sym), f"plan missing/diverged {sym}")


    def test_runtime_type_hints_resolution(self) -> None:
        expected_preview_type = mm_preview.FinalDiffPreviewSnapshot | None
        report_hints = typing.get_type_hints(mm.PreflightReport)
        self.assertEqual(report_hints["final_diff_preview"], expected_preview_type)
        diag_build_hints = typing.get_type_hints(mm_diag._build_report)
        self.assertEqual(diag_build_hints["final_diff_preview"], expected_preview_type)
        pf_build_hints = typing.get_type_hints(mm_preflight._build_report)
        self.assertEqual(pf_build_hints["final_diff_preview"], expected_preview_type)
        prep_hints = typing.get_type_hints(mm_export._PreparedMergeBuild)
        self.assertIs(prep_hints["van_index"], mm_inputs._VanillaPathIndex)
        # Ensure preview models themselves also resolve cleanly at runtime.
        pv_hints = typing.get_type_hints(mm_preview.FinalDiffPreviewSnapshot)
        self.assertEqual(pv_hints["files"], tuple[mm_preview.PreviewFileEntry, ...])
        entry_hints = typing.get_type_hints(mm_preview.PreviewFileEntry)
        self.assertEqual(entry_hints["decisions"], tuple[mm_preview.PreviewDecisionEntry, ...])


class TestMergeUiModularArchitecture(unittest.TestCase):
    def test_ui_mixin_and_headless_dependency_matrix(self) -> None:
        # Mixins may depend on headless merge modules, but never on mod_merge_ui, mod_viewer, or sibling mixins.
        for mod in MERGE_UI_MIXIN_MODULES:
            imps = _collect_imports(ROOT / f"{mod}.py", include_type_checking=True)
            self.assertNotIn("mod_merge_ui", imps, f"{mod} must not import mod_merge_ui")
            self.assertNotIn("mod_viewer", imps, f"{mod} must not import mod_viewer")
            siblings = set(MERGE_UI_MIXIN_MODULES) - {mod}
            bad_siblings = sorted(imps & siblings)
            self.assertEqual(bad_siblings, [], f"{mod} must not import sibling mixins: {bad_siblings}")

        # Headless merge modules must never import any merge UI module.
        ui_set = set(MERGE_UI_MODULES)
        for mod in ALL_NON_UI_MERGE_MODULES:
            imps = _collect_imports(ROOT / f"{mod}.py", include_type_checking=True)
            bad_ui = sorted(imps & ui_set)
            self.assertEqual(bad_ui, [], f"Headless module {mod} must not import merge UI modules: {bad_ui}")

        # Host frame module composes all three mixins.
        host_imps = _collect_imports(ROOT / "mod_merge_ui.py", include_type_checking=False)
        for mixin_mod in MERGE_UI_MIXIN_MODULES:
            self.assertIn(mixin_mod, host_imps, f"mod_merge_ui must import {mixin_mod}")

    def test_method_partition_disjointness_descriptors_and_lifecycle(self) -> None:
        self.assertTrue(issubclass(mm_ui.ModMergeFrame, mm_ui_preview_panel.ModMergePreviewPanelMixin))
        self.assertTrue(issubclass(mm_ui.ModMergeFrame, mm_ui_plan.ModMergePlanMixin))
        self.assertTrue(issubclass(mm_ui.ModMergeFrame, mm_ui_preflight.ModMergePreflightMixin))
        self.assertTrue(issubclass(mm_ui.ModMergeFrame, ttk.Frame))

        def _direct_methods(cls: type) -> dict[str, object]:
            return {
                name: obj
                for name, obj in cls.__dict__.items()
                if isinstance(obj, (staticmethod, classmethod)) or callable(obj)
            }

        specs = (
            (mm_ui_preview_panel.ModMergePreviewPanelMixin, 23),
            (mm_ui_plan.ModMergePlanMixin, 15),
            (mm_ui_preflight.ModMergePreflightMixin, 31),
            (mm_ui.ModMergeFrame, 43),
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
                if cls is not mm_ui.ModMergeFrame:
                    self.assertNotIn(name, ("__init__", "destroy"), f"{cls.__name__} must not define {name}")
                fn_obj = raw_obj.__func__ if isinstance(raw_obj, (staticmethod, classmethod)) else raw_obj
                typing.get_type_hints(fn_obj)
        self.assertEqual(total, 112)
        self.assertEqual(len(seen), 112)
        self.assertSetEqual(set(seen), set(EXPECTED_MOD_MERGE_FRAME_METHODS))

        # Preserve @staticmethod descriptor on _preview_meta_for_item.
        self.assertIsInstance(
            inspect.getattr_static(mm_ui_preview_panel.ModMergePreviewPanelMixin, "_preview_meta_for_item"),
            staticmethod,
        )
        self.assertIsInstance(
            inspect.getattr_static(mm_ui.ModMergeFrame, "_preview_meta_for_item"),
            staticmethod,
        )

        # Preserve all 5 class-level constants on ModMergeFrame via their owning classes.
        for owner, const_name in (
            (mm_ui.ModMergeFrame, "ALL_FILES_IID"),
            (mm_ui_plan.ModMergePlanMixin, "_REUSE_FILTER_MAP"),
            (mm_ui_plan.ModMergePlanMixin, "_REUSE_STATUS_LABELS"),
            (mm_ui_preflight.ModMergePreflightMixin, "_PREFLIGHT_SEV_FILTER_MAP"),
            (mm_ui_preflight.ModMergePreflightMixin, "_PREVIEW_ACTION_FILTER_MAP"),
        ):
            self.assertIn(const_name, owner.__dict__, f"{owner.__name__} missing {const_name}")
            self.assertIs(getattr(mm_ui.ModMergeFrame, const_name), owner.__dict__[const_name])

    def test_dialog_module_object_identity_and_no_direct_from_imports(self) -> None:
        self.assertIs(mm_ui.messagebox, mm_ui_plan.messagebox)
        self.assertIs(mm_ui.filedialog, mm_ui_plan.filedialog)
        self.assertIs(mm_ui.messagebox, mm_ui_preflight.messagebox)

        forbidden_from = {"tkinter.messagebox", "tkinter.filedialog"}
        bad: list[tuple[str, int, str]] = []
        for mod in MERGE_UI_MODULES:
            tree = ast.parse((ROOT / f"{mod}.py").read_text(encoding="utf-8"), filename=f"{mod}.py")
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module in forbidden_from:
                    bad.append((mod, node.lineno, node.module))
        self.assertEqual(bad, [], f"Direct dialog from-imports break existing monkeypatches: {bad}")


class TestMergeCiWorkflowLists(unittest.TestCase):
    def test_checks_and_release_workflows_include_all_new_modules(self) -> None:
        prod_modules = {
            p.stem for p in ROOT.glob("*.py")
            if not p.name.startswith("test_") and not p.name.startswith("build_")
        }
        expected_release_extras = {
            "tkinter", "tkinter.ttk", "PIL.Image", "PIL.PngImagePlugin", "texture2ddecoder", "zstandard",
        }
        expected_release_set = (prod_modules - {"mod_tool", "mod_viewer"}) | expected_release_extras
        expected_added = (*NEW_MERGE_MODULES, *MERGE_UI_MIXIN_MODULES)

        checks_text = (ROOT / ".github/workflows/checks.yml").read_text(encoding="utf-8")
        m = re.search(r"for name in \((.*?)\):", checks_text, re.S)
        self.assertIsNotNone(m)
        checks_mods = re.findall(r"'([^']+)'", m.group(1))
        self.assertEqual(len(checks_mods), 68)
        self.assertEqual(len(checks_mods), len(set(checks_mods)), "Duplicate modules in checks.yml")
        self.assertEqual(set(checks_mods), prod_modules, "checks.yml module set mismatch with repo production modules")
        self.assertIn("mod_tool", checks_mods)
        self.assertIn("fefw_schema", checks_mods)
        for mod in expected_added:
            self.assertIn(mod, checks_mods)

        rel_text = (ROOT / ".github/workflows/release-mod.yml").read_text(encoding="utf-8")
        matches = re.findall(r"for module in \((.*?)\):", rel_text, re.S)
        self.assertEqual(len(matches), 2)
        parsed: dict[str, list[str]] = {}
        for label, block in (("windows", matches[0]), ("linux", matches[1])):
            mods = re.findall(r'"([^"]+)"', block)
            self.assertEqual(len(mods), 72, label)
            self.assertEqual(len(mods), len(set(mods)), f"Duplicate modules in release-mod.yml ({label})")
            self.assertEqual(set(mods), expected_release_set, f"release-mod.yml ({label}) module set mismatch")
            self.assertNotIn("mod_tool", mods, label)
            self.assertIn("fefw_schema", mods, label)
            for mod in expected_added:
                self.assertIn(mod, mods, f"{label}: missing {mod}")
            parsed[label] = mods
        self.assertEqual(set(parsed["windows"]), set(parsed["linux"]), "Windows and Linux release sets differ")


if __name__ == "__main__":
    unittest.main()
