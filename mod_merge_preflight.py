"""mod_merge_preflight.py - Tk-free preflight verification and structured issue diagnostics.

No Tk dependency. Diagnostic types, constants, and conflict indexing live in `mod_merge_diagnostics`
and are re-exported here for full backward compatibility.
"""
from __future__ import annotations

import time
from typing import Any

import mod_merge_export as mm_export
import mod_merge_models as mm_models
import mod_merge_preview as mmpv
import mod_merge_validate as mm_validate
from mod_merge_diagnostics import (
    ALL_PREFLIGHT_STAGES,
    CAT_BIN_FORMAT,
    CAT_BIN_RANGE,
    CAT_BIN_SERIALIZE,
    CAT_BUILD_BLOCKER,
    CAT_BUILD_ERROR,
    CAT_COMPANION_DEP,
    CAT_DELETED_REF,
    CAT_DISPOS_AI_REF,
    CAT_DISPOS_REF,
    CAT_GROWTH_DUPLICATE,
    CAT_HISTORICAL_WARNING,
    CAT_ICON_EXPLICIT_REF,
    CAT_ICON_JOB_LAYER,
    CAT_ICON_WARNING,
    CAT_INPUT_DRIFT,
    CAT_INVALID_CHOICE,
    CAT_JOB_STRUCTURE,
    CAT_MISSING_REF,
    CAT_MSBT_WARNING,
    CAT_NO_PLAN,
    CAT_PATH_COLLISION,
    CAT_PERSON_RELIANCE,
    CAT_PLAN_BLOCKER,
    CAT_ROMFS_MISMATCH,
    CAT_TERRAIN_DELETED_TID,
    CAT_TERRAIN_UNKNOWN_TID,
    CAT_UNCONSUMED_CONFLICT,
    CAT_UNEXPECTED_ERROR,
    CAT_UNKNOWN_CONFLICT_ID,
    CAT_UNRESOLVED_CONFLICT,
    InputDriftRecord,
    PlanConflictIndex,
    PreflightIssue,
    PreflightReport,
    SCOPE_NOTICE_TEXT,
    SEVERITY_LABELS,
    SEVERITY_ORDER,
    SEV_BLOCKER,
    SEV_ERROR,
    SEV_UNRESOLVED,
    SEV_WARNING,
    STAGE_BUILD,
    STAGE_DECISION,
    STAGE_INPUT,
    STAGE_LABELS,
    STAGE_PLAN,
    STAGE_VALIDATION,
    STATUS_BLOCKED,
    STATUS_ERROR,
    STATUS_INPUT_DRIFT,
    STATUS_LABELS,
    STATUS_NO_PLAN,
    STATUS_PASSED,
    STATUS_PASSED_WITH_WARNINGS,
    STATUS_UNRESOLVED,
    STATUS_VALIDATION_FAILED,
    _DEF_CATALOG_BY_FILE_TABLE,
    _VALID_CHOICE_SET,
    _build_report,
    _finalize_issues_order,
    _parse_terrain_conflict_id,
    compute_preflight_snapshot_key,
    format_conflict_hint,
    format_icon_conflict_hint_exact,
    format_validation_error_summary,
    is_valid_choice,
)

# ---------------------------------------------------------------------------
# Public Tk-free Preflight Entry Point
# ---------------------------------------------------------------------------

def preflight_merge(
    plan: Any,
    choices: dict[str, str] | None,
    *,
    romfs_root: Any = None,
    cancel_event: Any | None = None,
) -> PreflightReport:
    """Run read-only, in-memory preflight verification using the exact export core pipeline.

    Does NOT accept an output directory, never creates staging/temp dirs, never writes files,
    and never mutates `plan` or `choices`. Raises `MergeCancelledError` if `cancel_event` is set.
    """
    t0 = time.perf_counter()

    def _check_cancelled() -> None:
        if cancel_event is not None and callable(getattr(cancel_event, "is_set", None)) and cancel_event.is_set():
            raise mm_models.MergeCancelledError("导出前预检已取消，未执行任何写入。")

    def _elapsed() -> float:
        return (time.perf_counter() - t0) * 1000.0

    _check_cancelled()

    choices_snap: dict[str, str] = dict(choices) if choices is not None else {}
    snap_key = compute_preflight_snapshot_key(plan, choices_snap)

    # Stage 0: No plan
    if plan is None:
        iss = PreflightIssue(
            issue_id="no_plan:0",
            category=CAT_NO_PLAN,
            severity=SEV_BLOCKER,
            stage=STAGE_PLAN,
            rel_path="",
            reason="当前没有有效的合并分析计划，无法执行导出前预检。",
            suggestion="请先选择 Mod A 与 Mod B 并点击「分析」。",
        )
        return _build_report(
            status=STATUS_NO_PLAN,
            completed=False,
            build_completed=False,
            content_validated=False,
            aborted_stage=STAGE_PLAN,
            executed_stages=(),
            skipped_stages=ALL_PREFLIGHT_STAGES,
            snapshot_key=snap_key,
            issues=[iss],
            short_error_summary=iss.reason,
            summary_text="无分析计划，未执行预检步骤。",
            total_files_count=None,
            conflict_count=None,
            chosen_count=None,
            elapsed_ms=_elapsed(),
        )

    total_files = plan.total_files_count
    total_conflicts = plan.conflict_count
    chosen_valid = sum(
        1 for cid in plan.conflicts if is_valid_choice(choices_snap.get(cid))
    )

    executed: list[str] = []
    current_stage = STAGE_PLAN

    try:
        # Stage 1 & 2: Plan blockers & choice completeness (collect ALL without early masking)
        _check_cancelled()
        current_stage = STAGE_DECISION
        plan_issues = mm_export._collect_plan_and_choice_issues(plan, choices_snap)
        executed.extend((STAGE_PLAN, STAGE_DECISION))
        if plan_issues:
            has_blk = any(it.severity == SEV_BLOCKER for it in plan_issues)
            has_err = any(it.severity == SEV_ERROR for it in plan_issues)
            has_unres = any(it.severity == SEV_UNRESOLVED for it in plan_issues)
            if has_blk:
                status = STATUS_BLOCKED
                aborted = STAGE_PLAN
            else:
                status = STATUS_UNRESOLVED
                aborted = STAGE_DECISION
            parts: list[str] = []
            if has_blk:
                parts.append(f"阻断 {sum(1 for i in plan_issues if i.severity == SEV_BLOCKER)} 项")
            if has_err:
                parts.append(f"决策错误 {sum(1 for i in plan_issues if i.severity == SEV_ERROR)} 项")
            if has_unres:
                parts.append(f"待解决冲突 {sum(1 for i in plan_issues if i.severity == SEV_UNRESOLVED)} 项")
            summary = f"计划层检查未通过（{'、'.join(parts)}），未执行输入复查、内存构建与内容校验。"
            short_sum = "\n".join(f"• {it.reason}" for it in plan_issues[:12])
            if len(plan_issues) > 12:
                short_sum += f"\n…等共 {len(plan_issues)} 项计划层问题"
            return _build_report(
                status=status,
                completed=False,
                build_completed=False,
                content_validated=False,
                aborted_stage=aborted,
                executed_stages=tuple(executed),
                skipped_stages=(STAGE_INPUT, STAGE_BUILD, STAGE_VALIDATION),
                snapshot_key=snap_key,
                issues=plan_issues,
                short_error_summary=short_sum,
                summary_text=summary,
                total_files_count=total_files,
                conflict_count=total_conflicts,
                chosen_count=chosen_valid,
                elapsed_ms=_elapsed(),
            )

        # Stage 3: Input drift & RomFS root consistency
        _check_cancelled()
        current_stage = STAGE_INPUT
        drift_issues = mm_export._collect_input_drift_issues(plan, romfs_root)
        executed.append(STAGE_INPUT)
        if drift_issues:
            summary = f"检测到 {len(drift_issues)} 处输入漂移或来源不一致，已中止后续构建与校验。"
            short_sum = "\n".join(f"• {it.reason}" for it in drift_issues[:8])
            if len(drift_issues) > 8:
                short_sum += f"\n…等共 {len(drift_issues)} 处输入变化"
            return _build_report(
                status=STATUS_INPUT_DRIFT,
                completed=False,
                build_completed=False,
                content_validated=False,
                aborted_stage=STAGE_INPUT,
                executed_stages=tuple(executed),
                skipped_stages=(STAGE_BUILD, STAGE_VALIDATION),
                snapshot_key=snap_key,
                issues=drift_issues,
                short_error_summary=short_sum,
                summary_text=summary,
                total_files_count=total_files,
                conflict_count=total_conflicts,
                chosen_count=chosen_valid,
                elapsed_ms=_elapsed(),
            )

        # Stage 4: Shared in-memory merge build (for_export=False -> zero staging/readback byte copies)
        _check_cancelled()
        current_stage = STAGE_BUILD
        try:
            prep = mm_export._prepare_merge_outputs(
                plan,
                choices_snap,
                cancel_event=cancel_event,
                for_export=False,
            )
        except mm_models.MergeCancelledError:
            raise
        except mm_models.MergeBlockedError as exc:
            executed.append(STAGE_BUILD)
            iss = PreflightIssue(
                issue_id="build_blocked:0",
                category=CAT_BUILD_BLOCKER,
                severity=SEV_BLOCKER,
                stage=STAGE_BUILD,
                rel_path="",
                reason=str(exc),
                suggestion="请检查对应源文件的结构阻断或基线来源问题后重新分析。",
            )
            return _build_report(
                status=STATUS_BLOCKED,
                completed=False,
                build_completed=False,
                content_validated=False,
                aborted_stage=STAGE_BUILD,
                executed_stages=tuple(executed),
                skipped_stages=(STAGE_VALIDATION,),
                snapshot_key=snap_key,
                issues=[iss],
                short_error_summary=str(exc),
                summary_text="内存合并构建因阻断项中止，未执行内容校验。",
                total_files_count=total_files,
                conflict_count=total_conflicts,
                chosen_count=chosen_valid,
                elapsed_ms=_elapsed(),
            )
        except mm_models.MergeStaleInputError as exc:
            executed.append(STAGE_BUILD)
            iss = PreflightIssue(
                issue_id="build_stale:0",
                category=CAT_INPUT_DRIFT,
                severity=SEV_BLOCKER,
                stage=STAGE_BUILD,
                rel_path="",
                reason=str(exc),
                suggestion="请重新点击「分析」刷新输入快照后再预检。",
            )
            return _build_report(
                status=STATUS_INPUT_DRIFT,
                completed=False,
                build_completed=False,
                content_validated=False,
                aborted_stage=STAGE_BUILD,
                executed_stages=tuple(executed),
                skipped_stages=(STAGE_VALIDATION,),
                snapshot_key=snap_key,
                issues=[iss],
                short_error_summary=str(exc),
                summary_text="内存合并构建期间检测到输入变化或基线缺失，未执行内容校验。",
                total_files_count=total_files,
                conflict_count=total_conflicts,
                chosen_count=chosen_valid,
                elapsed_ms=_elapsed(),
            )
        except mm_models.MergeConflictUnresolvedError as exc:
            executed.append(STAGE_BUILD)
            iss = PreflightIssue(
                issue_id="build_unresolved:0",
                category=CAT_UNRESOLVED_CONFLICT,
                severity=SEV_UNRESOLVED,
                stage=STAGE_BUILD,
                rel_path="",
                reason=str(exc),
                suggestion="请补全或重新确认相关冲突选择后重检。",
            )
            return _build_report(
                status=STATUS_UNRESOLVED,
                completed=False,
                build_completed=False,
                content_validated=False,
                aborted_stage=STAGE_BUILD,
                executed_stages=tuple(executed),
                skipped_stages=(STAGE_VALIDATION,),
                snapshot_key=snap_key,
                issues=[iss],
                short_error_summary=str(exc),
                summary_text="内存合并构建检测到未解决冲突，未执行内容校验。",
                total_files_count=total_files,
                conflict_count=total_conflicts,
                chosen_count=chosen_valid,
                elapsed_ms=_elapsed(),
            )
        except mm_models.MergePathError as exc:
            executed.append(STAGE_BUILD)
            raw_collisions = getattr(exc, "collisions", ()) or ()
            path_issues: list[PreflightIssue] = []
            for idx_c, col in enumerate(raw_collisions, 1):
                c_kind, p1, p2 = col
                cand_cids: list[str] = []
                for p_cand in (p1, p2):
                    if p_cand:
                        rcid = mm_models.make_resource_conflict_id(p_cand)
                        if rcid in plan.conflicts and rcid not in cand_cids:
                            cand_cids.append(rcid)
                cand_tuple = tuple(cand_cids)
                cur_choices_snap = tuple(
                    (cid_k, choices_snap.get(cid_k) if is_valid_choice(choices_snap.get(cid_k)) else "未选")
                    for cid_k in cand_tuple
                )
                if c_kind == "top_level_romfs":
                    loc_p = p1 if p1 in plan.files else ""
                    msg_c = f"输出路径存在非法顶层 romfs 结构（将形成 romfs/{p1}）：{p1!r}"
                    path_issues.append(
                        PreflightIssue(
                            issue_id=f"build_path:{idx_c}",
                            category=CAT_PATH_COLLISION,
                            severity=SEV_ERROR,
                            stage=STAGE_BUILD,
                            rel_path=p1,
                            object_key="",
                            object_display=p1,
                            raw_ref_value=p1,
                            reason=msg_c,
                            candidate_conflict_ids=cand_tuple,
                            current_choices=cur_choices_snap,
                            locate_file_path=loc_p,
                            suggestion="输出根目录 romfs/ 下禁止出现名为 romfs 的顶层文件或目录，请检查源 Mod 目录结构或移除该文件。",
                            export_line=msg_c,
                        )
                    )
                elif c_kind == "unicode_collision":
                    loc_p = p1 if p1 in plan.files else (p2 if p2 in plan.files else "")
                    msg_c = f"输出路径存在 Unicode 等价路径冲突（NFC/NFD 差异）：{p1!r} 与 {p2!r}"
                    path_issues.append(
                        PreflightIssue(
                            issue_id=f"build_path:{idx_c}",
                            category=CAT_PATH_COLLISION,
                            severity=SEV_ERROR,
                            stage=STAGE_BUILD,
                            rel_path=p1,
                            object_key=p2,
                            object_display=f"{p1} <-> {p2}",
                            raw_ref_value=f"{p1} <-> {p2}",
                            reason=msg_c,
                            candidate_conflict_ids=cand_tuple,
                            current_choices=cur_choices_snap,
                            locate_file_path=loc_p,
                            suggestion="两个输出路径在 Unicode 规范化（NFC）与大小写无关规则下等价，在不同文件系统上会互相覆盖或导致回读/交付不一致，请重命名或移除其中一侧。",
                            export_line=msg_c,
                        )
                    )
                else:
                    kind_lbl = "文件与目录同名冲突" if c_kind == "file_dir_collision" else "路径大小写冲突"
                    loc_p = p1 if p1 in plan.files else (p2 if p2 in plan.files else "")
                    msg_c = f"输出路径存在{kind_lbl}：{p1!r} 与 {p2!r}"
                    path_issues.append(
                        PreflightIssue(
                            issue_id=f"build_path:{idx_c}",
                            category=CAT_PATH_COLLISION,
                            severity=SEV_ERROR,
                            stage=STAGE_BUILD,
                            rel_path=p1,
                            object_key=p2,
                            object_display=f"{p1} <-> {p2}",
                            raw_ref_value=f"{p1} <-> {p2}",
                            reason=msg_c,
                            candidate_conflict_ids=cand_tuple,
                            current_choices=cur_choices_snap,
                            locate_file_path=loc_p,
                            suggestion="同一输出路径不能同时作为文件和目录（含大小写无关及 Unicode 等价路径冲突），请调整源 Mod 中冲突文件路径或移除其中一侧。",
                            export_line=msg_c,
                        )
                    )
            if not path_issues:
                path_issues.append(
                    PreflightIssue(
                        issue_id="build_path:0",
                        category=CAT_PATH_COLLISION,
                        severity=SEV_ERROR,
                        stage=STAGE_BUILD,
                        rel_path="",
                        reason=str(exc),
                        suggestion="请检查源 Mod 中是否存在仅大小写不同、Unicode 等价、文件与目录同名冲突或非法顶层 romfs 路径。",
                        export_line=str(exc),
                    )
                )
            return _build_report(
                status=STATUS_VALIDATION_FAILED,
                completed=False,
                build_completed=False,
                content_validated=False,
                aborted_stage=STAGE_BUILD,
                executed_stages=tuple(executed),
                skipped_stages=(STAGE_VALIDATION,),
                snapshot_key=snap_key,
                issues=path_issues,
                short_error_summary=str(exc),
                summary_text=f"内存合并构建检测到 {len(path_issues)} 处输出路径冲突或非法路径结构，未执行内容校验。",
                total_files_count=total_files,
                conflict_count=total_conflicts,
                chosen_count=chosen_valid,
                elapsed_ms=_elapsed(),
            )
        except mm_models.MergeValidationError as exc:
            executed.append(STAGE_BUILD)
            iss = PreflightIssue(
                issue_id="build_err:0",
                category=CAT_BUILD_ERROR,
                severity=SEV_ERROR,
                stage=STAGE_BUILD,
                rel_path="",
                reason=str(exc),
                suggestion="请检查冲突决策或对应源文件格式后重检。",
            )
            return _build_report(
                status=STATUS_VALIDATION_FAILED,
                completed=False,
                build_completed=False,
                content_validated=False,
                aborted_stage=STAGE_BUILD,
                executed_stages=tuple(executed),
                skipped_stages=(STAGE_VALIDATION,),
                snapshot_key=snap_key,
                issues=[iss],
                short_error_summary=str(exc),
                summary_text="内存合并构建失败，未执行内容校验。",
                total_files_count=total_files,
                conflict_count=total_conflicts,
                chosen_count=chosen_valid,
                elapsed_ms=_elapsed(),
            )

        executed.append(STAGE_BUILD)

        # Stage 5: Shared standalone content & reference validation (untruncated structured diagnostics)
        _check_cancelled()
        current_stage = STAGE_VALIDATION
        val_warning_details: list[str] = []
        diag_issues: list[PreflightIssue] = []
        val_warnings = mm_validate.validate_merged_outputs_standalone(
            plan,
            prep.staged_bins,
            staged_terrains=prep.staged_terrains,
            staged_icons=prep.staged_icons,
            staged_bytes=prep.staged_bytes,
            msbt_warnings=prep.msbt_warnings,
            warning_details_out=val_warning_details,
            vanilla_bins=prep.staged_vanilla_bins,
            choices=choices_snap,
            abandoned_ids=prep.abandoned_ids,
            unserializable_bins=prep.unserializable_bins,
            diagnostics_out=diag_issues,
            raise_on_error=False,
        )
        executed.append(STAGE_VALIDATION)

        _check_cancelled()

        fatal_issues = [i for i in diag_issues if i.severity in (SEV_BLOCKER, SEV_ERROR)]
        if fatal_issues:
            err_lines = [i.export_line or i.reason for i in fatal_issues]
            short_sum = format_validation_error_summary(err_lines, limit=12)
            summary = f"内容校验失败：共 {len(fatal_issues)} 处错误"
            if val_warnings:
                summary += f"、{len(val_warnings)} 项警告（明细 {len(val_warning_details)} 条）"
            summary += "。"
            return _build_report(
                status=STATUS_VALIDATION_FAILED,
                completed=False,
                build_completed=not bool(prep.unserializable_bins),
                content_validated=True,
                aborted_stage=STAGE_VALIDATION,
                executed_stages=tuple(executed),
                skipped_stages=(),
                snapshot_key=snap_key,
                issues=diag_issues,
                short_error_summary=short_sum,
                summary_text=summary,
                total_files_count=total_files,
                conflict_count=total_conflicts,
                chosen_count=chosen_valid,
                warnings=tuple(val_warnings),
                warning_details=tuple(val_warning_details),
                elapsed_ms=_elapsed(),
            )

        written_rels = tuple(sorted(prep.staged_bytes))
        reverted_rels = tuple(sorted(prep.reverted_paths))
        warn_tuple = tuple(val_warnings)
        warn_det_tuple = tuple(val_warning_details)
        remaps_copy = {
            pid: dict(rm) for pid, rm in sorted(prep.actual_person_slot_remaps.items())
        }
        preview_snap = mmpv.build_final_diff_preview(
            plan,
            choices_snap,
            prep,
            snapshot_key=snap_key,
            cancel_event=cancel_event,
        )
        if (
            preview_snap.written_rel_paths != written_rels
            or preview_snap.written_count != len(written_rels)
            or preview_snap.reverted_rel_paths != reverted_rels
        ):
            raise mm_models.MergeValidationError("最终差分快照与预检输出清单不一致，已中止。")
        status = STATUS_PASSED_WITH_WARNINGS if warn_tuple else STATUS_PASSED
        summary = (
            f"{STATUS_LABELS[status]}：预计写出 {len(written_rels)} 个文件（{preview_snap.total_written_bytes} B），"
            f"省略写出 {len(reverted_rels)} 个（恢复原版 {preview_snap.reverted_count}、放弃新增 {preview_snap.dropped_count}），"
            f"有效自动合并 {prep.auto_merged} 项"
        )
        if warn_tuple:
            summary += f"，警告 {len(warn_tuple)} 项（明细 {len(warn_det_tuple)} 条）"
        summary += "。正式导出仍须验证目标目录、写盘与独立回读。"
        return _build_report(
            status=status,
            completed=True,
            build_completed=True,
            content_validated=True,
            aborted_stage=None,
            executed_stages=tuple(executed),
            skipped_stages=(),
            snapshot_key=snap_key,
            issues=diag_issues,
            short_error_summary="",
            summary_text=summary,
            total_files_count=total_files,
            conflict_count=total_conflicts,
            chosen_count=chosen_valid,
            rel_paths=written_rels,
            written_count=len(written_rels),
            reverted_paths=reverted_rels,
            auto_merged=prep.auto_merged,
            resolved_conflicts=total_conflicts,
            person_slot_remaps=remaps_copy,
            warnings=warn_tuple,
            warning_details=warn_det_tuple,
            elapsed_ms=_elapsed(),
            final_diff_preview=preview_snap,
        )
    except mm_models.MergeCancelledError:
        raise
    except Exception as exc:
        err_msg = f"{type(exc).__name__}: {exc}"
        iss = PreflightIssue(
            issue_id="unexpected:0",
            category=CAT_UNEXPECTED_ERROR,
            severity=SEV_ERROR,
            stage=current_stage,
            rel_path="",
            reason=f"预检在「{STAGE_LABELS.get(current_stage, current_stage)}」阶段遇到未预期异常：{err_msg}",
            suggestion="请保留报错信息并检查对应输入文件或重试。",
        )
        skipped = tuple(s for s in ALL_PREFLIGHT_STAGES if s not in executed)
        return _build_report(
            status=STATUS_ERROR,
            completed=False,
            build_completed=False,
            content_validated=False,
            aborted_stage=current_stage,
            executed_stages=tuple(executed),
            skipped_stages=skipped,
            snapshot_key=snap_key,
            issues=[iss],
            short_error_summary=err_msg,
            summary_text=f"预检在「{STAGE_LABELS.get(current_stage, current_stage)}」阶段异常中止：{err_msg}",
            total_files_count=total_files,
            conflict_count=total_conflicts,
            chosen_count=chosen_valid,
            elapsed_ms=_elapsed(),
            error_detail=err_msg,
        )
