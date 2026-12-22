"""mod_merge_preflight.py - Tk-free preflight verification and structured issue diagnostics.

No Tk dependency. Reuses `mod_merge` shared planning, decision checking, input-drift
verification, in-memory merge building, and standalone content validation without creating
output directories, staging dirs, temp files, or delivering any bytes to disk.
"""
from __future__ import annotations

import collections
from dataclasses import dataclass
import hashlib
import json
import time
from typing import Any, Callable, Iterable

import mod_merge_bin_structure as mmbs
import mod_merge_dispos as mmd
import mod_merge_icon as mmi
import mod_merge_preview as mmpv
import mod_merge_terrain as mmt

# ---------------------------------------------------------------------------
# Report status, severity, stage, and stable category constants
# ---------------------------------------------------------------------------

STATUS_NO_PLAN = "no_plan"
STATUS_PASSED = "passed"
STATUS_PASSED_WITH_WARNINGS = "passed_with_warnings"
STATUS_BLOCKED = "blocked"
STATUS_UNRESOLVED = "unresolved"
STATUS_INPUT_DRIFT = "input_drift"
STATUS_VALIDATION_FAILED = "validation_failed"
STATUS_ERROR = "error"

STATUS_LABELS: dict[str, str] = {
    STATUS_NO_PLAN: "无分析计划",
    STATUS_PASSED: "内容预检通过",
    STATUS_PASSED_WITH_WARNINGS: "内容预检通过（含警告）",
    STATUS_BLOCKED: "存在阻断项",
    STATUS_UNRESOLVED: "存在未解决/非法决策",
    STATUS_INPUT_DRIFT: "输入已变化（需重分析）",
    STATUS_VALIDATION_FAILED: "内容校验失败",
    STATUS_ERROR: "预检异常中止",
}

SEV_BLOCKER = "blocker"
SEV_ERROR = "error"
SEV_UNRESOLVED = "unresolved"
SEV_WARNING = "warning"

SEVERITY_LABELS: dict[str, str] = {
    SEV_BLOCKER: "阻断",
    SEV_ERROR: "错误",
    SEV_UNRESOLVED: "待解决",
    SEV_WARNING: "警告",
}

SEVERITY_ORDER: dict[str, int] = {
    SEV_BLOCKER: 0,
    SEV_ERROR: 1,
    SEV_UNRESOLVED: 2,
    SEV_WARNING: 3,
}

STAGE_PLAN = "plan_check"
STAGE_DECISION = "decision_check"
STAGE_INPUT = "input_verify"
STAGE_BUILD = "merge_build"
STAGE_VALIDATION = "content_validation"

ALL_PREFLIGHT_STAGES: tuple[str, ...] = (
    STAGE_PLAN,
    STAGE_DECISION,
    STAGE_INPUT,
    STAGE_BUILD,
    STAGE_VALIDATION,
)

STAGE_LABELS: dict[str, str] = {
    STAGE_PLAN: "计划检查",
    STAGE_DECISION: "决策检查",
    STAGE_INPUT: "输入复查",
    STAGE_BUILD: "内存合并构建",
    STAGE_VALIDATION: "内容与引用校验",
}

# Stable issue category codes
CAT_NO_PLAN = "no_plan"
CAT_PLAN_BLOCKER = "plan_blocker"
CAT_UNRESOLVED_CONFLICT = "unresolved_conflict"
CAT_INVALID_CHOICE = "invalid_choice"
CAT_UNKNOWN_CONFLICT_ID = "unknown_conflict_id"
CAT_ROMFS_MISMATCH = "romfs_mismatch"
CAT_INPUT_DRIFT = "input_drift"
CAT_BUILD_BLOCKER = "build_blocker"
CAT_BUILD_ERROR = "build_error"
CAT_UNCONSUMED_CONFLICT = "unconsumed_conflict"
CAT_PATH_COLLISION = "path_collision"
CAT_BIN_FORMAT = "bin_format"
CAT_BIN_RANGE = "bin_range"
CAT_BIN_SERIALIZE = "bin_serialize"
CAT_GROWTH_DUPLICATE = "growth_duplicate"
CAT_PERSON_RELIANCE = "person_reliance"
CAT_JOB_STRUCTURE = "job_structure"
CAT_MISSING_REF = "missing_ref"
CAT_DELETED_REF = "deleted_ref"
CAT_DISPOS_REF = "dispos_ref"
CAT_DISPOS_AI_REF = "dispos_ai_ref"
CAT_TERRAIN_DELETED_TID = "terrain_deleted_tid"
CAT_TERRAIN_UNKNOWN_TID = "terrain_unknown_tid"
CAT_ICON_JOB_LAYER = "icon_job_layer"
CAT_ICON_EXPLICIT_REF = "icon_explicit_ref"
CAT_ICON_WARNING = "icon_warning"
CAT_MSBT_WARNING = "msbt_warning"
CAT_COMPANION_DEP = "companion_dep"
CAT_HISTORICAL_WARNING = "historical_warning"
CAT_UNEXPECTED_ERROR = "unexpected_error"

SCOPE_NOTICE_TEXT = (
    "说明：预检仅基于当前输入快照与冲突选择在内存中执行合并构建与内容校验，"
    "不创建输出目录、暂存文件或写入磁盘；目标路径保护、实际写盘、独立磁盘回读与原子交付仍须通过正式导出验证。"
)

_VALID_CHOICE_SET = frozenset({"A", "B", "BASE"})


def is_valid_choice(val: Any) -> bool:
    """Safely check whether `val` is a valid merge choice without raising TypeError on unhashable objects."""
    return isinstance(val, str) and val in _VALID_CHOICE_SET


@dataclass(frozen=True)
class InputDriftRecord:
    """Structured disk-drift record preserving source, canonical relative path, change kind, and message."""

    source: str
    rel_path: str
    change_kind: str
    message: str

# Mapping from (lowercase file rel_path, table_name) -> target definition kind
_DEF_CATALOG_BY_FILE_TABLE: dict[tuple[str, str], str] = {
    ("gamedata/item.bin", "アイテム"): "IID",
    ("gamedata/item_p0.bin", "アイテム"): "IID",
    ("gamedata/item_p1.bin", "アイテム"): "IID",
    ("gamedata/skill.bin", "スキル"): "SID",
    ("gamedata/skill_p0.bin", "スキル"): "SID",
    ("gamedata/skill_p1.bin", "スキル"): "SID",
    ("gamedata/person.bin", "個人"): "PID",
    ("gamedata/job.bin", "兵種"): "JID",
    ("gamedata/job.bin", "乗り物"): "RID",
    ("gamedata/job.bin", "支援効果"): "SUPPORT",
    ("gamedata/legion.bin", "軍団兵"): "LID",
    ("gamedata/reliance.bin", "支援一覧"): "REL_RID",
    ("gamedata/terrain.bin", "地形属性"): "TID",
}


# ---------------------------------------------------------------------------
# Immutable Diagnostic & Report Data Models (NO binary/doc/texture payloads)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class PreflightIssue:
    """Single structured diagnostic entry produced by preflight or standalone validation.

    Strictly holds lightweight metadata strings/tuples; never holds `BinFile`, raw bytes,
    decoded textures, or MSBT/Terrain document objects.
    """

    issue_id: str
    category: str
    severity: str
    stage: str
    rel_path: str
    reason: str
    table: str = ""
    group: str = ""
    object_key: str = ""
    object_display: str = ""
    field: str = ""
    field_display: str = ""
    raw_ref_value: str = ""
    target_kind: str = ""
    suggestion: str = ""
    candidate_conflict_ids: tuple[str, ...] = ()
    candidate_item_ids: tuple[str, ...] = ()
    locate_file_path: str = ""
    inherited_source: bool = False
    inherited_note: str = ""
    current_choices: tuple[tuple[str, str], ...] = ()
    export_line: str = ""
    drift_source: str = ""
    drift_kind: str = ""

    @property
    def severity_label(self) -> str:
        return SEVERITY_LABELS.get(self.severity, self.severity)

    @property
    def stage_label(self) -> str:
        return STAGE_LABELS.get(self.stage, self.stage)

    def format_detail_text(self) -> str:
        lines: list[str] = [
            f"[{self.severity_label}] 类别：{self.category}  |  阶段：{self.stage_label} ({self.stage})",
        ]
        if self.rel_path:
            lines.append(f"文件：{self.rel_path}")
        loc_parts: list[str] = []
        if self.table:
            loc_parts.append(f"表={self.table}")
        if self.group:
            loc_parts.append(f"分组={self.group}")
        if self.object_display or self.object_key:
            loc_parts.append(f"对象={self.object_display or self.object_key}")
        if self.field_display or self.field:
            if self.field_display and self.field and self.field_display != self.field:
                loc_parts.append(f"字段={self.field_display} ({self.field})")
            else:
                loc_parts.append(f"字段={self.field_display or self.field}")
        if loc_parts:
            lines.append("定位：" + "  |  ".join(loc_parts))
        if self.raw_ref_value:
            kind_sfx = f" ({self.target_kind})" if self.target_kind else ""
            lines.append(f"原始引用值：{self.raw_ref_value}{kind_sfx}")
        if self.inherited_source:
            note = self.inherited_note or "该问题来自未在本批修改的原版继承文件。"
            lines.append(f"来源说明：原版继承 — {note}")
        if self.drift_source or self.drift_kind:
            d_parts: list[str] = []
            if self.drift_source:
                d_parts.append(f"来源={self.drift_source}")
            if self.drift_kind:
                d_parts.append(f"变化类型={self.drift_kind}")
            lines.append("输入漂移：" + "  |  ".join(d_parts))
        lines.append(f"原因：{self.reason}")
        if self.current_choices:
            ch_lines = [f"{cid} => {ch}" for cid, ch in self.current_choices]
            lines.append(f"相关决策（{len(self.current_choices)} 项）：")
            for cl in ch_lines:
                lines.append(f"  • {cl}")
        elif self.candidate_conflict_ids:
            lines.append(f"相关冲突 ID（{len(self.candidate_conflict_ids)} 项）：")
            for cid in self.candidate_conflict_ids:
                lines.append(f"  • {cid}")
        elif self.candidate_item_ids:
            lines.append(f"相关阻断条目：{', '.join(self.candidate_item_ids)}")
        if self.suggestion:
            lines.append(f"建议：{self.suggestion}")
        return "\n".join(lines)


@dataclass(frozen=True)
class PreflightReport:
    """Immutable structured result of `preflight_merge`.

    When `completed` is False, output prediction fields (`rel_paths`, `written_count`,
    `reverted_paths`, `auto_merged`, `resolved_conflicts`, `person_slot_remaps`) are ALL
    `None` so unknown values are never misrepresented as `0`.
    """

    status: str
    completed: bool
    build_completed: bool
    content_validated: bool
    aborted_stage: str | None
    executed_stages: tuple[str, ...]
    skipped_stages: tuple[str, ...]
    snapshot_key: str
    issues: tuple[PreflightIssue, ...]
    short_error_summary: str
    summary_text: str
    scope_notice: str
    blocker_count: int
    error_count: int
    unresolved_count: int
    warning_count: int
    warning_detail_count: int
    total_files_count: int | None
    conflict_count: int | None
    chosen_count: int | None
    rel_paths: tuple[str, ...] | None
    written_count: int | None
    reverted_paths: tuple[str, ...] | None
    auto_merged: int | None
    resolved_conflicts: int | None
    person_slot_remaps: dict[str, dict[str, int]] | None
    warnings: tuple[str, ...]
    warning_details: tuple[str, ...]
    elapsed_ms: float
    error_detail: str = ""
    final_diff_preview: mmpv.FinalDiffPreviewSnapshot | None = None

    @property
    def status_label(self) -> str:
        return STATUS_LABELS.get(self.status, self.status)

    @property
    def is_passed(self) -> bool:
        return self.completed and self.status in (STATUS_PASSED, STATUS_PASSED_WITH_WARNINGS)

    def file_paths_in_issues(self) -> list[str]:
        seen: set[str] = set()
        out: list[str] = []
        for iss in self.issues:
            if iss.rel_path and iss.rel_path not in seen:
                seen.add(iss.rel_path)
                out.append(iss.rel_path)
        return out

    def filter_issues(
        self,
        *,
        severities: Iterable[str] | None = None,
        rel_path: str | None = None,
        keyword: str = "",
    ) -> list[PreflightIssue]:
        """Return matching issues WITHOUT altering any report summary totals."""
        sev_set = set(severities) if severities is not None else None
        kw = keyword.strip().lower()
        out: list[PreflightIssue] = []
        for iss in self.issues:
            if sev_set is not None and iss.severity not in sev_set:
                continue
            if rel_path is not None and rel_path != "" and iss.rel_path != rel_path:
                continue
            if kw:
                hay = " ".join((
                    iss.category,
                    iss.severity_label,
                    iss.stage_label,
                    iss.rel_path,
                    iss.table,
                    iss.group,
                    iss.object_key,
                    iss.object_display,
                    iss.field,
                    iss.field_display,
                    iss.raw_ref_value,
                    iss.target_kind,
                    iss.reason,
                    iss.suggestion,
                    iss.inherited_note,
                    " ".join(iss.candidate_conflict_ids),
                    iss.export_line,
                )).lower()
                if kw not in hay:
                    continue
            out.append(iss)
        return out

    def to_copyable_text(self, issues: Iterable[PreflightIssue] | None = None) -> str:
        """Render a complete human-readable, copyable text version of the report."""
        lines: list[str] = [
            f"预检状态：{self.status_label} ({self.status})",
            f"摘要：{self.summary_text}",
            f"耗时：{self.elapsed_ms:.1f} ms",
            self.scope_notice,
            (
                f"完整统计（不受筛选影响）：阻断 {self.blocker_count} · 错误 {self.error_count} · "
                f"待解决 {self.unresolved_count} · 警告 {self.warning_count}（明细 {self.warning_detail_count}）"
            ),
            f"已执行阶段：{' → '.join(STAGE_LABELS.get(s, s) for s in self.executed_stages) or '无'}",
        ]
        if self.skipped_stages:
            lines.append(
                f"未执行阶段：{' → '.join(STAGE_LABELS.get(s, s) for s in self.skipped_stages)}"
            )
        if self.aborted_stage:
            lines.append(f"中止阶段：{STAGE_LABELS.get(self.aborted_stage, self.aborted_stage)} ({self.aborted_stage})")
        if self.completed:
            pv = self.final_diff_preview
            if pv is not None:
                omit_cnt_line = (
                    f"省略写出文件数：{len(self.reverted_paths or ())}（恢复原版 {pv.reverted_count} · 放弃新增 {pv.dropped_count}）"
                )
            else:
                omit_cnt_line = f"省略写出文件数：{len(self.reverted_paths or ())}"
            lines.extend([
                f"预计写出文件数：{self.written_count}",
                omit_cnt_line,
                f"有效自动合并项：{self.auto_merged}",
                f"已解决冲突数：{self.resolved_conflicts}",
            ])
            if self.rel_paths:
                lines.append("预计写出清单：")
                lines.extend(f"  + {p}" for p in self.rel_paths)
            if self.reverted_paths:
                lines.append("预计省略写出清单：")
                for p in self.reverted_paths:
                    ent = pv.get_file(p) if pv is not None else None
                    if ent is not None:
                        lines.append(f"  = {p} [{ent.action_label}]")
                    else:
                        lines.append(f"  = {p}")
            if self.person_slot_remaps:
                lines.append("角色通行编号重排：")
                for pid, rm in sorted(self.person_slot_remaps.items()):
                    lines.append(f"  • {pid}: {rm.get('from')} → {rm.get('to')}")
        else:
            lines.append("预计输出清单：未完成（因前置问题或校验失败中止，不以 0 代替未知）")

        target_issues = list(self.issues if issues is None else issues)
        lines.append("")
        lines.append(f"=== 问题与警告明细（当前列出 {len(target_issues)} / 共 {len(self.issues)} 条）===")
        if not target_issues:
            lines.append("（无匹配条目）")
        else:
            for idx, iss in enumerate(target_issues, 1):
                lines.append(f"--- #{idx} ---")
                lines.append(iss.format_detail_text())
        if self.final_diff_preview is not None:
            lines.append("")
            lines.append("=== 最终差分预览摘要 ===")
            lines.append(self.final_diff_preview.to_copyable_text())
        if self.warning_details:
            lines.append("")
            lines.append(f"=== 完整警告明细（共 {len(self.warning_details)} 条）===")
            for wd in self.warning_details:
                lines.append(f"• {wd}")
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# Snapshot key helper
# ---------------------------------------------------------------------------

def compute_preflight_snapshot_key(plan: Any, choices: dict[str, str] | None) -> str:
    """Compute a deterministic key identifying `(plan_instance, choice_snapshot)`.

    Only changes in plan identity or choices invalidate this key; UI filter changes never do.
    """
    if plan is None:
        return "no_plan"
    items: list[list[str]] = []
    if choices:
        for k in sorted(choices, key=str):
            v = choices[k]
            items.append([str(k), repr(v) if not isinstance(v, str) else v])
    payload = json.dumps(
        {"plan_obj": id(plan), "choices": items},
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:24]


# ---------------------------------------------------------------------------
# O(1) Structured Conflict Index (NO regex on Chinese text, NO substring hits)
# ---------------------------------------------------------------------------

class PlanConflictIndex:
    """Multi-dimensional exact conflict lookup index built once per `plan`."""

    def __init__(self, plan: Any) -> None:
        self.plan = plan
        self.conflicts: dict[str, Any] = getattr(plan, "conflicts", {}) or {}
        self.by_dispos_field: dict[tuple[str, str, int, str], list[str]] = collections.defaultdict(list)
        self.by_dispos_row: dict[tuple[str, str, int], list[str]] = collections.defaultdict(list)
        self.by_def_catalog: dict[tuple[str, str], list[str]] = collections.defaultdict(list)
        self.by_bin_struct: dict[tuple[str, str, str, str], list[str]] = collections.defaultdict(list)
        self.by_bin_field_key: dict[tuple[str, str, str, str, str], list[str]] = collections.defaultdict(list)
        self.by_bin_field_rowid: dict[tuple[str, str, str, str, str], list[str]] = collections.defaultdict(list)
        self.by_bin_group_field: dict[tuple[str, str, str, str], list[str]] = collections.defaultdict(list)
        self.by_terrain_cell: dict[tuple[str, str, str, str], list[str]] = collections.defaultdict(list)
        self.by_icon_tex: dict[tuple[str, str], list[str]] = collections.defaultdict(list)
        self._build()

    def _build(self) -> None:
        for cid, citem in self.conflicts.items():
            rel_low = str(citem.rel_path or "").lower()
            table = str(citem.table or "")
            group = str(citem.group or "")
            row_id = str(citem.row_id or "")
            row_key = str(citem.row_key or "")
            field = str(citem.field or "")

            dmeta = citem.dispos_meta
            if isinstance(dmeta, dict):
                parsed = mmd.parse_dispos_conflict_id(cid)
                if parsed is not None:
                    _p_rel, _p_tbl, p_grp, p_er, p_ukind, _p_uid = parsed
                    if p_ukind == mmd.DISPOS_UNIT_ROW:
                        self.by_dispos_row[(rel_low, p_grp, p_er)].append(cid)
                    else:
                        mfields = tuple(dmeta.get("member_fields") or ())
                        if not mfields and field:
                            mfields = (field,)
                        for mf in mfields:
                            self.by_dispos_field[(rel_low, p_grp, p_er, str(mf))].append(cid)
                continue

            smeta = citem.struct_meta
            if isinstance(smeta, dict):
                raw_key = str(smeta.get("raw_key") or row_key or group)
                if raw_key:
                    self.by_bin_struct[(rel_low, table, group, raw_key)].append(cid)
                    cat_kind = _DEF_CATALOG_BY_FILE_TABLE.get((rel_low, table))
                    if cat_kind is not None:
                        self.by_def_catalog[(cat_kind, raw_key)].append(cid)
                continue

            if table == "地形":
                parsed_t = _parse_terrain_conflict_id(cid)
                if parsed_t is not None:
                    t_rel, t_scope, t_rid, t_layer = parsed_t
                    self.by_terrain_cell[(t_rel.lower(), t_scope, t_rid, t_layer)].append(cid)
                continue

            if table == "图标":
                imeta = citem.icon_meta
                tname = ""
                if isinstance(imeta, dict):
                    tname = str(imeta.get("texture_name") or "")
                if not tname and row_key:
                    tname = row_key
                if tname:
                    self.by_icon_tex[(rel_low, tname)].append(cid)
                continue

            if table in ("MSBT", "头像", "普通资源"):
                continue

            # Regular BIN field conflict (including GameData/Dispos/sub/*.bin)
            if row_key and field:
                self.by_bin_field_key[(rel_low, table, group, row_key, field)].append(cid)
            if row_id and field:
                self.by_bin_field_rowid[(rel_low, table, group, row_id, field)].append(cid)
            if group and field:
                self.by_bin_group_field[(rel_low, table, group, field)].append(cid)

    def _validate_dedup(self, cids: Iterable[str]) -> tuple[str, ...]:
        seen: set[str] = set()
        out: list[str] = []
        for cid in cids:
            if cid and cid in self.conflicts and cid not in seen:
                seen.add(cid)
                out.append(cid)
        return tuple(out)

    def find_dispos_conflicts(
        self,
        rel_path: str,
        group: str,
        excel_row: int,
        field: str,
        *,
        target_kind: str = "",
        raw_ref: str = "",
    ) -> tuple[str, ...]:
        rel_low = rel_path.lower()
        hits: list[str] = []
        if excel_row > 0:
            hits.extend(self.by_dispos_field.get((rel_low, group, excel_row, field), ()))
            hits.extend(self.by_dispos_row.get((rel_low, group, excel_row), ()))
        if target_kind and raw_ref:
            hits.extend(self.by_def_catalog.get((target_kind, raw_ref), ()))
        return self._validate_dedup(hits)

    def find_bin_ref_conflicts(
        self,
        rel_path: str,
        table: str,
        group: str,
        row_key: str,
        excel_row: int,
        field: str,
        *,
        row_id: str = "",
        target_kind: str = "",
        raw_ref: str = "",
    ) -> tuple[str, ...]:
        rel_low = rel_path.lower()
        # Regular BIN `group` in conflict IDs is `""` for flat tables, or the raw group name for grouped tables.
        norm_grp = group
        if "/" in norm_grp and norm_grp.startswith(f"{table}/"):
            norm_grp = norm_grp[len(table) + 1:]
        elif norm_grp == table:
            norm_grp = ""
        hits: list[str] = []
        valid_rkey = bool(row_key) and row_key != ">" and row_key != norm_grp
        if row_id and field:
            hits.extend(self.by_bin_field_rowid.get((rel_low, table, norm_grp, row_id, field), ()))
        if valid_rkey and field:
            hits.extend(self.by_bin_field_key.get((rel_low, table, norm_grp, row_key, field), ()))
            hits.extend(self.by_bin_field_rowid.get((rel_low, table, norm_grp, f"key:{row_key}", field), ()))
        if valid_rkey:
            hits.extend(self.by_bin_struct.get((rel_low, table, norm_grp, row_key), ()))
        if excel_row > 0 and field:
            hits.extend(self.by_bin_field_rowid.get((rel_low, table, norm_grp, f"er:{excel_row}", field), ()))
            hits.extend(self.by_bin_field_rowid.get((rel_low, table, norm_grp, f"shop_er:{excel_row}", field), ()))
        if norm_grp and field and not valid_rkey and not row_id and excel_row <= 0:
            hits.extend(self.by_bin_group_field.get((rel_low, table, norm_grp, field), ()))
        if norm_grp:
            hits.extend(self.by_bin_struct.get((rel_low, table, norm_grp, norm_grp), ()))
        if target_kind and raw_ref:
            hits.extend(self.by_def_catalog.get((target_kind, raw_ref), ()))
        return self._validate_dedup(hits)

    def find_bin_group_field_conflicts(
        self,
        rel_path: str,
        table: str,
        group: str,
        field: str,
        *,
        cat_val: str = "",
    ) -> tuple[str, ...]:
        rel_low = rel_path.lower()
        hits: list[str] = []
        if cat_val and field:
            hits.extend(self.by_bin_field_rowid.get((rel_low, table, group, f"cat:{cat_val}", field), ()))
        if not hits:
            hits.extend(self.by_bin_group_field.get((rel_low, table, group, field), ()))
        hits.extend(self.by_bin_struct.get((rel_low, table, group, group), ()))
        return self._validate_dedup(hits)

    def find_def_catalog_conflicts(self, target_kind: str, raw_key: str) -> tuple[str, ...]:
        if not target_kind or not raw_key:
            return ()
        return self._validate_dedup(self.by_def_catalog.get((target_kind, raw_key), ()))

    def find_terrain_conflicts(
        self,
        rel_path: str,
        scope_group_key: str,
        row_id: str,
        layer: str,
        *,
        tid: str = "",
    ) -> tuple[str, ...]:
        hits: list[str] = []
        hits.extend(self.by_terrain_cell.get((rel_path.lower(), scope_group_key, row_id, layer), ()))
        if tid:
            hits.extend(self.by_def_catalog.get(("TID", tid), ()))
        return self._validate_dedup(hits)

    def find_icon_texture_conflicts(self, arc_rel: str, exact_tex_names: Iterable[str]) -> tuple[str, ...]:
        rel_low = arc_rel.lower()
        hits: list[str] = []
        for tname in exact_tex_names:
            if tname:
                hits.extend(self.by_icon_tex.get((rel_low, tname), ()))
        return self._validate_dedup(hits)

    def find_icon_ref_conflicts(
        self,
        src_bin_rel: str,
        table_name: str,
        row_key: str,
        excel_row: int,
        field_name: str,
        arc_rel: str,
        exact_tex_names: Iterable[str],
    ) -> tuple[str, ...]:
        hits: list[str] = []
        hits.extend(
            self.find_bin_ref_conflicts(
                src_bin_rel, table_name, "", row_key, excel_row, field_name
            )
        )
        hits.extend(self.find_icon_texture_conflicts(arc_rel, exact_tex_names))
        return self._validate_dedup(hits)

    def choices_snapshot(
        self,
        cids: Iterable[str],
        choices: dict[str, str] | None,
    ) -> tuple[tuple[str, str], ...]:
        ch_map = choices or {}
        out: list[tuple[str, str]] = []
        for cid in cids:
            if cid in self.conflicts:
                ch = ch_map.get(cid)
                out.append((cid, ch if is_valid_choice(ch) else "未选"))
        return tuple(out)


def _parse_terrain_conflict_id(cid: str) -> tuple[str, str, str, str] | None:
    """Strictly parse `make_terrain_conflict_id` JSON tuple `(rel_path, scope_group_key, row_id, field)`."""
    try:
        parsed = json.loads(cid)
    except Exception:
        return None
    if not isinstance(parsed, list) or len(parsed) != 5:
        return None
    if not all(isinstance(x, str) for x in parsed):
        return None
    rel_path, tbl, scope_gk, row_id, field = parsed
    if tbl != "Terrain":
        return None
    return (rel_path, scope_gk, row_id, field)


# ---------------------------------------------------------------------------
# Shared hint & short-summary formatters (exact parity with legacy messages)
# ---------------------------------------------------------------------------

def format_conflict_hint(
    cids: Iterable[str],
    plan: Any,
    choices: dict[str, str] | None,
    *,
    max_hits: int = 2,
) -> str:
    """Format an actionable hint matching legacy `（可改选冲突：...）` wording."""
    conflicts = getattr(plan, "conflicts", {}) or {}
    ch_map = choices or {}
    hits: list[str] = []
    seen: set[str] = set()
    for cid in cids:
        if cid in seen or cid not in conflicts:
            continue
        seen.add(cid)
        citem = conflicts[cid]
        cur = ch_map.get(cid, "未选")
        if not is_valid_choice(cur):
            cur = "未选"
        loc = f"{citem.rel_path} [{citem.table}/{citem.group or citem.row_key}]"
        if isinstance(citem.dispos_meta, dict):
            loc = f"{citem.rel_path} [{citem.table}/{citem.group}/行{citem.dispos_meta.get('excel_row')}]"
        if citem.field_display:
            loc += f"({citem.field_display})"
        hits.append(f"{loc}, 当前选择={cur}")
        if len(hits) >= max_hits:
            break
    if not hits:
        return ""
    return "（可改选冲突：" + "；".join(hits) + "）"


def format_icon_conflict_hint_exact(
    cids: Iterable[str],
    plan: Any,
    choices: dict[str, str] | None,
    *,
    max_hits: int = 2,
) -> str:
    """Format exact-matched icon conflict hint without substring collisions."""
    conflicts = getattr(plan, "conflicts", {}) or {}
    ch_map = choices or {}
    hits: list[str] = []
    seen: set[str] = set()
    for cid in cids:
        if cid in seen or cid not in conflicts:
            continue
        seen.add(cid)
        citem = conflicts[cid]
        rk = citem.row_key or ""
        ch = ch_map.get(cid)
        hits.append(f"当前「{rk}」选了 {ch}" if is_valid_choice(ch) else f"冲突「{rk}」待选")
        if len(hits) >= max_hits:
            break
    return "，".join(hits)


def format_validation_error_summary(errors: list[str], *, limit: int = 12) -> str:
    """Select up to `limit` representative errors across distinct `(file, table)` buckets."""
    if not errors:
        return ""
    selected: list[str] = []
    seen_idx: set[int] = set()
    seen_buckets: set[str] = set()
    for idx, e in enumerate(errors):
        if len(selected) >= limit:
            break
        bkt = e.split("]", 1)[0]
        if "/" in bkt and "[" in bkt:
            file_part, inner = bkt.split("[", 1)
            tbl_part = inner.split("/", 1)[0]
            bkt = f"{file_part.strip()}|{tbl_part.strip()}"
        if bkt not in seen_buckets:
            seen_buckets.add(bkt)
            seen_idx.add(idx)
            selected.append(e)
    for idx, e in enumerate(errors):
        if len(selected) >= limit:
            break
        if idx not in seen_idx:
            selected.append(e)
    preview = "\n".join(f"• {e}" for e in selected)
    tail = f"\n…等共 {len(errors)} 处校验错误" if len(errors) > limit else ""
    return f"合并结果校验失败，已中止导出：\n{preview}{tail}"


def _finalize_issues_order(issues: list[PreflightIssue]) -> tuple[PreflightIssue, ...]:
    """Deterministic ordering: severity -> stage -> rel_path -> table -> group -> object -> field -> issue_id."""
    stage_idx = {st: i for i, st in enumerate(ALL_PREFLIGHT_STAGES)}
    return tuple(
        sorted(
            issues,
            key=lambda it: (
                SEVERITY_ORDER.get(it.severity, 99),
                stage_idx.get(it.stage, 99),
                it.rel_path,
                it.table,
                it.group,
                it.object_key,
                it.field,
                it.category,
                it.issue_id,
            ),
        )
    )


def _build_report(
    *,
    status: str,
    completed: bool,
    build_completed: bool,
    content_validated: bool,
    aborted_stage: str | None,
    executed_stages: tuple[str, ...],
    skipped_stages: tuple[str, ...],
    snapshot_key: str,
    issues: list[PreflightIssue],
    short_error_summary: str,
    summary_text: str,
    total_files_count: int | None,
    conflict_count: int | None,
    chosen_count: int | None,
    rel_paths: tuple[str, ...] | None = None,
    written_count: int | None = None,
    reverted_paths: tuple[str, ...] | None = None,
    auto_merged: int | None = None,
    resolved_conflicts: int | None = None,
    person_slot_remaps: dict[str, dict[str, int]] | None = None,
    warnings: tuple[str, ...] = (),
    warning_details: tuple[str, ...] = (),
    elapsed_ms: float = 0.0,
    error_detail: str = "",
    final_diff_preview: mmpv.FinalDiffPreviewSnapshot | None = None,
) -> PreflightReport:
    ordered = _finalize_issues_order(issues)
    blk_cnt = sum(1 for i in ordered if i.severity == SEV_BLOCKER)
    err_cnt = sum(1 for i in ordered if i.severity == SEV_ERROR)
    unres_cnt = sum(1 for i in ordered if i.severity == SEV_UNRESOLVED)
    # Keep warning aggregation count strictly consistent with `export_merge` / `warnings` list
    warn_cnt = len(warnings) if warnings else sum(1 for i in ordered if i.severity == SEV_WARNING)
    warn_det_cnt = len(warning_details)

    if not completed:
        rel_paths = None
        written_count = None
        reverted_paths = None
        auto_merged = None
        resolved_conflicts = None
        person_slot_remaps = None
        final_diff_preview = None
    elif status not in (STATUS_PASSED, STATUS_PASSED_WITH_WARNINGS):
        final_diff_preview = None

    return PreflightReport(
        status=status,
        completed=completed,
        build_completed=build_completed,
        content_validated=content_validated,
        aborted_stage=aborted_stage,
        executed_stages=executed_stages,
        skipped_stages=skipped_stages,
        snapshot_key=snapshot_key,
        issues=ordered,
        short_error_summary=short_error_summary,
        summary_text=summary_text,
        scope_notice=SCOPE_NOTICE_TEXT,
        blocker_count=blk_cnt,
        error_count=err_cnt,
        unresolved_count=unres_cnt,
        warning_count=warn_cnt,
        warning_detail_count=warn_det_cnt,
        total_files_count=total_files_count,
        conflict_count=conflict_count,
        chosen_count=chosen_count,
        rel_paths=rel_paths,
        written_count=written_count,
        reverted_paths=reverted_paths,
        auto_merged=auto_merged,
        resolved_conflicts=resolved_conflicts,
        person_slot_remaps=person_slot_remaps,
        warnings=warnings,
        warning_details=warning_details,
        elapsed_ms=elapsed_ms,
        error_detail=error_detail,
        final_diff_preview=final_diff_preview,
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
    import mod_merge as mm

    t0 = time.perf_counter()

    def _check_cancelled() -> None:
        if cancel_event is not None and callable(getattr(cancel_event, "is_set", None)) and cancel_event.is_set():
            raise mm.MergeCancelledError("导出前预检已取消，未执行任何写入。")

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
        plan_issues = mm._collect_plan_and_choice_issues(plan, choices_snap)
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
        drift_issues = mm._collect_input_drift_issues(plan, romfs_root)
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
            prep = mm._prepare_merge_outputs(
                plan,
                choices_snap,
                cancel_event=cancel_event,
                for_export=False,
            )
        except mm.MergeCancelledError:
            raise
        except mm.MergeBlockedError as exc:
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
        except mm.MergeStaleInputError as exc:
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
        except mm.MergeConflictUnresolvedError as exc:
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
        except mm.MergePathError as exc:
            executed.append(STAGE_BUILD)
            raw_collisions = getattr(exc, "collisions", ()) or ()
            path_issues: list[PreflightIssue] = []
            for idx_c, col in enumerate(raw_collisions, 1):
                c_kind, p1, p2 = col
                cand_cids: list[str] = []
                for p_cand in (p1, p2):
                    if p_cand:
                        rcid = mm.make_resource_conflict_id(p_cand)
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
        except mm.MergeValidationError as exc:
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
        val_warnings = mm.validate_merged_outputs_standalone(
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
            raise mm.MergeValidationError("最终差分快照与预检输出清单不一致，已中止。")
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
    except mm.MergeCancelledError:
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
