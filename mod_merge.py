"""mod_merge.py - Thin public compatibility facade for the modular merge subsystem.

Phase 3 decomposition (strict layered DAG, zero merge-subsystem cycles):
- Layer 0: `mod_merge_models`, `mod_merge_diagnostics`, `mod_merge_fingerprint`
- Layer 1: `mod_merge_inputs`
- Layer 2: `mod_merge_validate`
- Layer 3: `mod_merge_analyze`, `mod_merge_export`
- Layer 4: `mod_merge_preview`, `mod_merge_plan`, `mod_merge_preflight`
- Layer 5: `mod_merge` (this facade)

Module attributes `os`, `shutil`, `tempfile`, and `gb` are intentionally re-exported so
existing monkeypatches against `mod_merge.os.walk`, `mod_merge.os.rename`,
`mod_merge.shutil.rmtree`, `mod_merge.tempfile.mkdtemp`, and `mod_merge.gb.read_bin`
continue to work unchanged.
"""
from __future__ import annotations

import os
import shutil
import tempfile

import gamedata_bin as gb
import mod_merge_diagnostics as mmpf
from mod_merge_analyze import (
    _analyze_face_file,
    _analyze_icon_file,
    _analyze_msbt_file,
    _analyze_person_and_reliance,
    _analyze_regular_bin,
    _analyze_resource_file,
    _analyze_terrain_file,
    _conflict_dict_to_merge_item,
    _event_to_merge_item,
    _load_icon_companion_bins_for_analysis,
    _make_blocker_item,
    _translate_conflict_reason,
    analyze_merge,
)
from mod_merge_export import (
    _PreparedMergeBuild,
    _build_merged_bin_for_export,
    _build_merged_person_reliance_for_export,
    _build_resource_for_export,
    _collect_input_drift_issues,
    _collect_plan_and_choice_issues,
    _collect_protected_inodes_merge,
    _deliver_into_empty_dir,
    _detect_illegal_top_level_romfs_paths,
    _detect_staged_output_path_collisions,
    _lookup_value_by_row_id,
    _normalize_output_path_segment_key,
    _prepare_merge_outputs,
    _raise_for_input_drifts,
    _raise_for_plan_and_choice_issues,
    _verify_staged_physical_manifest,
    _write_staged_blob,
    export_merge,
    validate_merge_export_target,
    verify_resource_choices_readback,
)
from mod_merge_inputs import (
    MergeNameResolver,
    _ALL_DISPOS_COMPANION_BINS_LOW,
    _DISPOS_COMPANION_SPECS,
    _ORIG_VERIFY_INPUTS_UNCHANGED,
    _STRICT_COMPANION_BINS_LOW,
    _VanillaPathIndex,
    _dedup_fs_paths,
    _detect_g0_in_mod,
    _detect_patch_project,
    _digest_file,
    _find_face_candidates_in_root,
    _mod_disk_path,
    _normalize_new_romfs_rel,
    _path_mixes_with_mod,
    _paths_overlap,
    _probe_vanilla_file_strict,
    _resolve_companion_vanilla_strict,
    _resolve_icon_companion_vanilla_strict,
    _same_optional_root,
    _scan_mod_root,
    _vanilla_face_candidate_roots,
    _verify_inputs_unchanged_structured,
    find_vanilla_file,
    resolve_and_validate_mod_input,
    resolve_and_validate_vanilla,
    resolve_face_baseline_pack,
    resolve_icon_baseline_pack,
    verify_inputs_unchanged,
)
from mod_merge_models import (
    CHOICE_A,
    CHOICE_B,
    CHOICE_BASE,
    FaceBaselineRecord,
    FileDigest,
    FilePlan,
    HERE,
    MergeBlockedError,
    MergeCancelledError,
    MergeConflictUnresolvedError,
    MergeError,
    MergeInputError,
    MergeItem,
    MergePathError,
    MergePlan,
    MergeStaleInputError,
    MergeValidationError,
    RESOURCE_DROP_ADDED_DISPLAY,
    RESOURCE_FIELD_DISPLAY,
    RESOURCE_FIELD_NAME,
    RESOURCE_REVERT_BASE_DISPLAY,
    RESOURCE_TABLE_NAME,
    VALID_CHOICES,
    _CONFIRMED_REF_SPECS,
    _DEF_CATALOG_FILES,
    _DISPOS_AI_ARG_SPECS,
    _FIELD_ZH_LABELS,
    _G0_MARKER_FILES,
    _PATCH_PROJECT_MARKERS,
    _PERSON_SENTINELS,
    _RELIANCE_COL,
    _STATUS_LABELS,
    _aggregate_unknown_tid_warnings,
    _bins_structurally_equal,
    _build_companion_dep_map,
    _find_rel_by_lower,
    _is_dispos_bin,
    _is_gamedata_bin,
    _is_special_data_bin,
    _is_valid_choice,
    _make_person_remap_item,
    _target_kind_touched_files,
    build_effective_items_for_choices,
    compute_effective_person_slot_remaps,
    format_value_full,
    format_value_short,
    make_conflict_id,
    make_resource_conflict_id,
    parse_resource_conflict_id,
)
from mod_merge_preflight import PreflightIssue, PreflightReport, preflight_merge
from mod_merge_validate import (
    _MergedLayeredView,
    _check_person_reliance_post_integrity,
    _collect_terrain_tid_refs_structured,
    _conflict_hint_for_id,
    _iter_dispos_ai_arg_refs,
    _iter_dispos_ai_arg_refs_detailed,
    _iter_str_tokens,
    _iter_table_row_ref_entries,
    _iter_table_row_ref_entries_structured,
    _resolve_system_icon_tex_names_best_effort,
    _validate_job_bin_standalone,
    validate_merged_outputs_standalone,
)
