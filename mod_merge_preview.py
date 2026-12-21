"""mod_merge_preview.py - Tk-free final diff preview snapshot and formatters.

Strictly immutable, lightweight metadata only: snapshots never retain raw byte payloads,
`BinFile`, decoded images, `Path`, mutable containers (`dict`/`list`/`set`), `MergePlan`,
`FilePlan`, `MergeItem`, or `_PreparedMergeBuild`.
"""
from __future__ import annotations

from bisect import bisect_left
from dataclasses import dataclass
import hashlib
from pathlib import PurePosixPath
from typing import Any, Iterable

import mod_merge_bin_structure as mmbs
import mod_merge_dispos as mmd
import mod_merge_face as mmf
import mod_merge_icon as mmi
import mod_merge_msbt as mmm
import mod_merge_terrain as mmt

# ---------------------------------------------------------------------------
# Constants & Labels
# ---------------------------------------------------------------------------

ACTION_ADDED = "added"
ACTION_MODIFIED = "modified"
ACTION_REVERTED = "reverted"
ACTION_DROPPED = "dropped"
ACTION_UNCHANGED = "unchanged"

ACTION_LABELS: dict[str, str] = {
    ACTION_ADDED: "新增",
    ACTION_MODIFIED: "修改",
    ACTION_REVERTED: "恢复原版",
    ACTION_DROPPED: "放弃新增",
    ACTION_UNCHANGED: "未变",
}

BASELINE_PRESENT = "present"
BASELINE_ABSENT = "absent"
BASELINE_UNKNOWN = "unknown"

ORIGIN_WHOLE_A = "whole_a"
ORIGIN_WHOLE_B = "whole_b"
ORIGIN_WHOLE_SAME = "whole_same"
ORIGIN_MERGED_REBUILD = "merged_rebuild"
ORIGIN_OMITTED_VANILLA = "omitted_vanilla"
ORIGIN_OMITTED_DROPPED = "omitted_dropped"
ORIGIN_UNCHANGED = "unchanged"
ORIGIN_UNKNOWN = "unknown"

ORIGIN_LABELS: dict[str, str] = {
    ORIGIN_WHOLE_A: "整文件复用 Mod A",
    ORIGIN_WHOLE_B: "整文件复用 Mod B",
    ORIGIN_WHOLE_SAME: "整文件复用（Mod A 与 Mod B 一致）",
    ORIGIN_MERGED_REBUILD: "合并重建输出（混合来源 / 重新封装）",
    ORIGIN_OMITTED_VANILLA: "省略输出（沿用原版）",
    ORIGIN_OMITTED_DROPPED: "省略输出（放弃新增）",
    ORIGIN_UNCHANGED: "未变动（跳过输出）",
    ORIGIN_UNKNOWN: "未知来源",
}

CATEGORY_LABELS: dict[str, str] = {
    "bin": "数据表 (BIN)",
    "dispos": "配置表 (Dispos)",
    "person_reliance": "角色与支援 (BIN)",
    "msbt": "文本 (MSBT)",
    "terrain": "地形 (JSON)",
    "face": "头像包 (ARC)",
    "icon": "图标包 (ARC)",
    "resource": "普通资源",
    "special": "特殊文件",
    "unchanged": "未变动文件",
}

STRATEGY_LABELS: dict[str, str] = {
    "skip_unchanged": "跳过未变",
    "copy_a": "采用 A",
    "copy_b": "采用 B",
    "copy_same": "两侧一致复制",
    "choose_resource": "普通资源人工选边",
    "merge_bin": "数据表三路合并",
    "merge_person_reliance": "角色/支援联动合并",
    "merge_msbt": "MSBT 文本合并",
    "merge_terrain": "地形三路合并",
    "merge_face": "头像包贴图合并",
    "merge_icon": "图标包贴图合并",
    "blocked": "阻断",
}

PREVIEW_SCOPE_NOTICE = (
    "说明：最终差分预览基于上次预检时的输入快照与冲突选择生成（纯内存只读）；"
    "正式导出仍将独立重建并复查来源漂移、目标目录、物理暂存清单与磁盘回读。"
)

_VALID_CHOICE_SET = frozenset({"A", "B", "BASE"})
_READ_ERROR_SHA = "__READ_ERROR__"
_MAX_ICON_REFS_IN_PREVIEW = 20


# ---------------------------------------------------------------------------
# Lightweight Immutable Data Models (NO mutable containers, NO payloads)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class PreviewDecisionEntry:
    """Immutable decision/auto-merge record associated with one output file."""

    item_id: str
    kind: str  # "auto" | "conflict"
    conflict_id: str | None
    table: str
    group: str
    row_key: str
    row_display: str
    field: str
    field_display: str
    status: str
    status_label: str
    choice: str | None
    choice_label: str
    base_absent: bool
    result_short: str
    reason: str
    detail_text: str


def _count_base_decision_kinds(decisions: Iterable[PreviewDecisionEntry]) -> tuple[int, int]:
    """Return `(revert_count, drop_count)` across BASE conflict decisions using `base_absent`."""
    revert_cnt = 0
    drop_cnt = 0
    for dec in decisions:
        if dec.kind == "conflict" and dec.choice == "BASE":
            if dec.base_absent:
                drop_cnt += 1
            else:
                revert_cnt += 1
    return revert_cnt, drop_cnt


@dataclass(frozen=True)
class PreviewFileEntry:
    """Immutable per-file diff summary and associated decision snapshot."""

    rel_path: str
    filename: str
    category: str
    category_label: str
    strategy: str
    strategy_label: str
    action: str
    action_label: str
    written: bool
    omitted: bool
    unchanged: bool
    in_a: bool | None
    in_b: bool | None
    baseline_state: str
    baseline_source_label: str
    baseline_size: int | None
    baseline_sha256: str
    baseline_digest_available: bool
    output_size: int | None
    output_sha256: str
    size_delta: int | None
    origin: str
    origin_label: str
    auto_count: int
    conflict_count: int
    choice_a_count: int
    choice_b_count: int
    choice_base_count: int
    conflict_ids: tuple[str, ...]
    decisions: tuple[PreviewDecisionEntry, ...]
    person_slot_remaps: tuple[tuple[str, int, int], ...]
    notes: tuple[str, ...]
    outcome_summary: str

    @property
    def baseline_size_display(self) -> str:
        if self.baseline_state == BASELINE_ABSENT:
            return "无原版"
        if self.baseline_digest_available and self.baseline_size is not None:
            return f"{self.baseline_size} B"
        return "不可用"

    @property
    def baseline_sha256_short(self) -> str:
        if self.baseline_state == BASELINE_ABSENT:
            return "—"
        if self.baseline_digest_available and len(self.baseline_sha256) == 64:
            return self.baseline_sha256[:12]
        return "不可用"

    @property
    def output_size_display(self) -> str:
        if self.written and self.output_size is not None:
            return f"{self.output_size} B"
        return "—"

    @property
    def output_sha256_short(self) -> str:
        if self.written and len(self.output_sha256) == 64:
            return self.output_sha256[:12]
        return "—"

    def format_detail_text(self) -> str:
        """Render complete human-readable detail clearly separating file outcome from decisions."""
        lines: list[str] = [
            "【本文件写出结果】",
            f"相对路径：{self.rel_path}",
            f"文件名：{self.filename}",
            f"类型：{self.category_label} ({self.category})  |  策略：{self.strategy_label} ({self.strategy})",
            f"最终动作：{self.action_label} ({self.action})",
            f"输出来源：{self.origin_label} ({self.origin})",
            f"结果说明：{self.outcome_summary}",
        ]
        # Baseline line
        if self.baseline_state == BASELINE_ABSENT:
            lines.append("原版基线：无原版（缺失）")
        elif self.baseline_digest_available and self.baseline_size is not None and len(self.baseline_sha256) == 64:
            src_sfx = f"（来源：{self.baseline_source_label}）" if self.baseline_source_label else ""
            lines.append(f"原版基线：{self.baseline_size} B  |  SHA-256: {self.baseline_sha256}{src_sfx}")
        elif self.baseline_state == BASELINE_PRESENT:
            src_sfx = f"（来源：{self.baseline_source_label}）" if self.baseline_source_label else ""
            lines.append(f"原版基线：存在，但摘要不可用{src_sfx}")
        else:
            src_sfx = f"（来源：{self.baseline_source_label}）" if self.baseline_source_label else ""
            lines.append(f"原版基线：未知 / 摘要不可用{src_sfx}")

        # Output line
        if self.written and self.output_size is not None and len(self.output_sha256) == 64:
            delta_txt = ""
            if self.size_delta is not None:
                sign = "+" if self.size_delta > 0 else ""
                delta_txt = f"  |  大小变化: {sign}{self.size_delta} B"
            lines.append(
                f"最终输出：{self.output_size} B  |  SHA-256: {self.output_sha256}{delta_txt}"
            )
            if self.choice_base_count > 0:
                base_rev_cnt, base_drop_cnt = _count_base_decision_kinds(self.decisions)
                if base_rev_cnt > 0 and base_drop_cnt > 0:
                    lines.append(
                        "混合决策提示：本文件同时含单项恢复原版与放弃新增 (BASE) 决策，但因与其他保留改动并存，本文件仍需写出合并结果。"
                    )
                elif base_drop_cnt > 0:
                    lines.append(
                        "混合决策提示：本文件含单项放弃新增 (BASE) 决策，但因与其他保留改动并存，本文件仍需写出合并结果。"
                    )
                elif base_rev_cnt > 0:
                    lines.append(
                        "混合决策提示：本文件含单项恢复原版 (BASE) 决策，但因与其他保留改动并存，本文件仍需写出合并结果。"
                    )
        elif self.omitted:
            if self.action == ACTION_DROPPED:
                lines.append("最终输出：不写出（放弃新增，不复制原版，不写入删除标记）")
            else:
                lines.append("最终输出：不写出（恢复并沿用原版，不复制原版，不写入删除标记）")
        else:
            lines.append("最终输出：不写出（相对原版无变动，跳过输出）")

        if self.person_slot_remaps:
            lines.append(f"实际角色通行编号重排（{len(self.person_slot_remaps)} 项）：")
            for pid, frm, to in self.person_slot_remaps:
                lines.append(f"  • {pid}: {frm} → {to}")

        if self.notes:
            lines.append("备注：")
            for n in self.notes:
                lines.append(f"  • {n}")

        lines.append("")
        base_detail = ""
        if self.choice_base_count > 0:
            base_rev_cnt, base_drop_cnt = _count_base_decision_kinds(self.decisions)
            b_parts: list[str] = []
            if base_rev_cnt > 0:
                b_parts.append(f"恢复原版 {base_rev_cnt}")
            if base_drop_cnt > 0:
                b_parts.append(f"放弃新增 {base_drop_cnt}")
            if b_parts:
                base_detail = f"（{'、'.join(b_parts)}）"
        lines.append(
            f"【相关自动合并项与冲突决策】（自动 {self.auto_count} 项 · 冲突 {self.conflict_count} 项"
            f"：A={self.choice_a_count} / B={self.choice_b_count} / BASE={self.choice_base_count}{base_detail}）"
        )
        if not self.decisions:
            if self.unchanged:
                lines.append("（未变动文件，无关联自动合并项或冲突决策）")
            else:
                lines.append("（无关联的逐项明细记录）")
        else:
            for idx, dec in enumerate(self.decisions, 1):
                kind_lbl = "冲突" if dec.kind == "conflict" else "自动"
                ch_txt = f"  |  选择：{dec.choice_label}" if dec.kind == "conflict" else ""
                lines.append(f"--- #{idx} [{kind_lbl}] {dec.row_display or dec.row_key} · {dec.field_display or dec.field}{ch_txt} ---")
                lines.append(dec.detail_text)
        return "\n".join(lines)


@dataclass(frozen=True)
class FinalDiffPreviewSnapshot:
    """Read-only, immutable snapshot of final merge outputs derived from one preflight build."""

    snapshot_key: str
    files: tuple[PreviewFileEntry, ...]
    written_count: int
    total_written_bytes: int
    added_count: int
    modified_count: int
    reverted_count: int
    dropped_count: int
    omitted_count: int
    unchanged_count: int
    total_files_in_snapshot: int
    written_rel_paths: tuple[str, ...]
    reverted_rel_paths: tuple[str, ...]
    unchanged_rel_paths: tuple[str, ...]
    person_slot_remaps: tuple[tuple[str, int, int], ...]
    scope_notice: str

    def get_file(self, rel_path: str) -> PreviewFileEntry | None:
        """O(log N) lookup by canonical relative path on the sorted `files` tuple."""
        idx = bisect_left(self.files, rel_path, key=lambda e: e.rel_path)
        if idx < len(self.files) and self.files[idx].rel_path == rel_path:
            return self.files[idx]
        return None

    def filter_files(
        self,
        *,
        actions: Iterable[str] | None = None,
        include_unchanged: bool = False,
        keyword: str = "",
    ) -> list[PreviewFileEntry]:
        """Return matching file entries without altering any full snapshot totals."""
        action_set = set(actions) if actions is not None else None
        kw = keyword.strip().lower()
        out: list[PreviewFileEntry] = []
        for entry in self.files:
            if action_set is not None:
                if entry.action not in action_set:
                    continue
            elif entry.unchanged and not include_unchanged:
                continue
            if kw:
                hay = " ".join((
                    entry.rel_path,
                    entry.filename,
                    entry.category,
                    entry.category_label,
                    entry.strategy,
                    entry.strategy_label,
                    entry.action,
                    entry.action_label,
                    entry.origin,
                    entry.origin_label,
                    entry.baseline_sha256,
                    entry.output_sha256,
                    entry.outcome_summary,
                )).lower()
                if kw not in hay:
                    continue
            out.append(entry)
        return out

    def summary_text(self) -> str:
        """Concise human-readable full-snapshot summary distinguishing empty success from failure."""
        if self.written_count == 0 and self.total_written_bytes == 0:
            head = "最终差分（空集）：写出 0 个文件（0 B）"
        else:
            head = f"最终差分：写出 {self.written_count} 个文件（共 {self.total_written_bytes} B）"
        return (
            f"{head}  |  新增 {self.added_count} · 修改 {self.modified_count} · "
            f"恢复原版 {self.reverted_count} · 放弃新增 {self.dropped_count} · "
            f"未变 {self.unchanged_count}"
        )

    def to_copyable_text(self, entries: Iterable[PreviewFileEntry] | None = None) -> str:
        target = list(self.files if entries is None else entries)
        lines: list[str] = [
            self.summary_text(),
            self.scope_notice,
            (
                f"全量统计（不受筛选影响）：总计 {self.total_files_in_snapshot} 项 | "
                f"写出 {self.written_count}（{self.total_written_bytes} B） | "
                f"省略 {self.omitted_count}（恢复原版 {self.reverted_count} / 放弃新增 {self.dropped_count}） | "
                f"未变 {self.unchanged_count}"
            ),
        ]
        if self.person_slot_remaps:
            lines.append("最终角色通行编号重排：")
            for pid, frm, to in self.person_slot_remaps:
                lines.append(f"  • {pid}: {frm} → {to}")
        lines.append("")
        lines.append(f"=== 文件明细（当前列出 {len(target)} / 共 {self.total_files_in_snapshot} 项）===")
        if not target:
            lines.append("（无匹配文件）")
        else:
            for e in target:
                if e.written and e.output_size is not None:
                    lines.append(
                        f"  [{e.action_label}] {e.rel_path} | {e.output_size} B | "
                        f"SHA-256: {e.output_sha256} | {e.origin_label}"
                    )
                else:
                    lines.append(f"  [{e.action_label}] {e.rel_path} | — | {e.origin_label}")
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# Internal Helpers (No Tk, No Disk Reads)
# ---------------------------------------------------------------------------

def _is_valid_digest_obj(dig: Any) -> bool:
    return (
        dig is not None
        and not isinstance(getattr(dig, "size", None), bool)
        and isinstance(getattr(dig, "size", None), int)
        and dig.size >= 0
        and isinstance(getattr(dig, "sha256", None), str)
        and len(dig.sha256) == 64
        and dig.sha256 != _READ_ERROR_SHA
    )


def _is_valid_face_baseline_digest(rec: Any) -> bool:
    return (
        rec is not None
        and bool(getattr(rec, "exists", False))
        and not isinstance(getattr(rec, "size", None), bool)
        and isinstance(getattr(rec, "size", None), int)
        and rec.size >= 0
        and isinstance(getattr(rec, "sha256", None), str)
        and len(rec.sha256) == 64
        and rec.sha256 != _READ_ERROR_SHA
    )


def _resolve_baseline_meta(
    rel_path: str,
    fp: Any | None,
    plan: Any,
    items: list[Any],
) -> tuple[str, str, int | None, str, bool]:
    """Resolve `(state, source_label, size, sha256, digest_available)` purely from `plan` memory."""
    face_recs = getattr(plan, "face_baseline_records", None) or {}
    icon_recs = getattr(plan, "icon_baseline_records", None) or {}
    van_files = getattr(plan, "vanilla_files", None) or {}

    if (fp is not None and fp.category == "face") or rel_path in face_recs:
        rec = face_recs.get(rel_path)
        if rec is not None:
            if not rec.exists and rec.tier == "none":
                return BASELINE_ABSENT, str(rec.source_label or "无原版头像包"), None, "", False
            if rec.exists and _is_valid_face_baseline_digest(rec):
                return BASELINE_PRESENT, str(rec.source_label or "原版头像包"), int(rec.size), str(rec.sha256), True
            if rec.exists:
                return BASELINE_PRESENT, str(rec.source_label or "原版头像包"), None, "", False
            return BASELINE_UNKNOWN, str(rec.source_label or "头像基线未知"), None, "", False

    if (fp is not None and fp.category == "icon") or rel_path in icon_recs:
        rec = icon_recs.get(rel_path)
        if rec is not None:
            if not rec.exists and rec.tier == "none":
                return BASELINE_ABSENT, str(rec.source_label or "无原版图标包"), None, "", False
            if rec.exists and _is_valid_face_baseline_digest(rec):
                return BASELINE_PRESENT, str(rec.source_label or "原版图标包"), int(rec.size), str(rec.sha256), True
            if rec.exists:
                return BASELINE_PRESENT, str(rec.source_label or "原版图标包"), None, "", False
            return BASELINE_UNKNOWN, str(rec.source_label or "图标基线未知"), None, "", False

    if fp is not None:
        if not fp.in_vanilla:
            return BASELINE_ABSENT, "无原版基线", None, "", False
        dig = van_files.get(rel_path)
        if not _is_valid_digest_obj(dig) and fp.category == "resource":
            for it in items:
                rmeta = getattr(it, "resource_meta", None)
                if isinstance(rmeta, dict):
                    bd = rmeta.get("base_digest")
                    if _is_valid_digest_obj(bd):
                        dig = bd
                        break
        if _is_valid_digest_obj(dig):
            return BASELINE_PRESENT, "原版基线", int(dig.size), str(dig.sha256), True
        return BASELINE_PRESENT, "原版基线（摘要不可用）", None, "", False

    # Unchanged file (never re-read disk)
    dig = van_files.get(rel_path)
    if _is_valid_digest_obj(dig):
        return BASELINE_PRESENT, "原版基线", int(dig.size), str(dig.sha256), True
    return BASELINE_UNKNOWN, "未记录原版摘要", None, "", False


def _format_choice_label(ch: str | None, *, base_absent: bool, table: str, mm: Any) -> str:
    if ch == "A":
        return "采用 A"
    if ch == "B":
        return "采用 B"
    if ch == "BASE":
        if base_absent:
            if table == mm.RESOURCE_TABLE_NAME:
                return mm.RESOURCE_DROP_ADDED_DISPLAY
            if table == "MSBT":
                return mmm.MSBT_DROP_ADDED_DISPLAY
            if table == "地形":
                return mmt.TERRAIN_DROP_ADDED_DISPLAY
            if table == "头像":
                return mmf.FACE_DROP_ADDED_DISPLAY
            if table == "图标":
                return mmi.ICON_DROP_ADDED_DISPLAY
        return "恢复原版"
    return "未选"


def _format_item_result_short(item: Any, ch: str | None, mm: Any) -> str:
    if item.kind == "auto":
        return mm.format_value_short(item.auto_result)
    if item.kind == "conflict":
        if ch == "A":
            return mm.format_value_short(item.a_val)
        if ch == "B":
            return mm.format_value_short(item.b_val)
        if ch == "BASE":
            if item.base_absent:
                return _format_choice_label(ch, base_absent=True, table=item.table, mm=mm)
            return mm.format_value_short(item.base_val)
        return "（待选择）"
    return mm.format_value_short(item.reason)


def _format_item_detail_for_choices(item: Any, choices_snap: dict[str, str], mm: Any) -> str:
    """Tk-free detail formatter mirroring `ModMergeFrame._format_item_detail`."""
    ch = choices_snap.get(item.conflict_id) if item.conflict_id else None
    if isinstance(item.dispos_meta, dict):
        return mmd.format_dispos_detail(
            rel_path=item.rel_path,
            group=item.group,
            row_display=item.row_display or item.row_key,
            field_display=item.field_display or item.field,
            dispos_meta=item.dispos_meta,
            choice=ch,
            reason=item.reason,
            include_full_snapshot=False,
        )
    if isinstance(item.struct_meta, dict):
        return mmbs.format_struct_detail(
            rel_path=item.rel_path,
            table=item.table,
            group=item.group,
            row_display=item.row_display or item.row_key,
            field_display=item.field_display or item.field,
            struct_meta=item.struct_meta,
            choice=ch,
            a_val=item.a_val,
            b_val=item.b_val,
            base_val=item.base_val,
            reason=item.reason,
            include_full_snapshot=False,
        )
    if item.table == mm.RESOURCE_TABLE_NAME and isinstance(item.resource_meta, dict):
        rmeta = item.resource_meta
        base_d = rmeta.get("base_digest")
        a_d = rmeta.get("a_digest")
        b_d = rmeta.get("b_digest")

        def _fmt_dig(dig: Any, absent_txt: str) -> str:
            if _is_valid_digest_obj(dig):
                return f"{dig.size} B  |  SHA-256: {dig.sha256}"
            return absent_txt

        absent_mod_lbl = "沿用原版" if _is_valid_digest_obj(base_d) else "（无）"
        if item.kind == "conflict":
            if ch == "A":
                impact = f"采用 A（{_fmt_dig(a_d, absent_mod_lbl)}）"
            elif ch == "B":
                impact = f"采用 B（{_fmt_dig(b_d, absent_mod_lbl)}）"
            elif ch == "BASE":
                if item.base_absent:
                    impact = mm.RESOURCE_DROP_ADDED_DISPLAY
                else:
                    impact = mm.RESOURCE_REVERT_BASE_DISPLAY
            else:
                impact = "（待选择）"
        elif item.kind == "auto":
            impact = str(item.auto_result or "")
        else:
            impact = str(item.reason or "")
        lines = [
            f"类型：{mm.RESOURCE_TABLE_NAME} / {mm.RESOURCE_FIELD_DISPLAY}",
            f"【原版】{_fmt_dig(base_d, '（无原版）')}",
            f"【Mod A】{_fmt_dig(a_d, absent_mod_lbl)}",
            f"【Mod B】{_fmt_dig(b_d, absent_mod_lbl)}",
            f"决策结果：{impact}",
        ]
        if item.reason:
            lines.append(f"说明：{item.reason}")
        return "\n".join(lines)

    res_full = (
        mm.format_value_full(item.auto_result)
        if item.kind == "auto"
        else (
            mm.format_value_full(item.a_val)
            if ch == "A"
            else (
                mm.format_value_full(item.b_val)
                if ch == "B"
                else (
                    _format_choice_label(ch, base_absent=item.base_absent, table=item.table, mm=mm)
                    if (ch == "BASE" and item.base_absent)
                    else (mm.format_value_full(item.base_val) if ch == "BASE" else "（待选择）")
                )
            )
        )
    )
    lines = [
        f"定位：表={item.table or '—'}  |  分组={item.group or '—'}  |  "
        f"对象={item.row_display or item.row_key or '—'}  |  字段={item.field_display or item.field or '—'}",
    ]
    fmeta = item.face_meta if item.table == "头像" else None
    imeta = item.icon_meta if item.table == "图标" else None
    if fmeta and (fmeta.get("base_summary") or fmeta.get("a_summary") or fmeta.get("b_summary")):
        lines.append(
            f"基线来源：{fmeta.get('baseline_source_label') or '无原版头像包'}  |  "
            f"内部条目：{fmeta.get('sarc_entry') or mmf.TARGET_BNTX_ENTRY}"
        )
        for lbl, key in (("原版", "base_summary"), ("Mod A", "a_summary"), ("Mod B", "b_summary")):
            sm = fmeta.get(key)
            if isinstance(sm, mmf.FaceTextureSummary):
                lines.append(f"【{lbl}】{sm.full_display()}")
            else:
                raw_v = item.base_val if key == "base_summary" else (item.a_val if key == "a_summary" else item.b_val)
                lines.append(f"【{lbl}】{mm.format_value_full(raw_v)}")
        lines.append(f"决策结果：{res_full}")
    elif imeta and (imeta.get("base_summary") or imeta.get("a_summary") or imeta.get("b_summary")):
        lines.append(
            f"分类：{imeta.get('pack_label') or '图标'}  |  "
            f"基线来源：{imeta.get('baseline_source_label') or '无原版图标包'}  |  "
            f"内部条目：{imeta.get('sarc_entry') or mmi.TARGET_BNTX_ENTRY}"
        )
        for lbl, key in (("原版", "base_summary"), ("Mod A", "a_summary"), ("Mod B", "b_summary")):
            sm = imeta.get(key)
            if isinstance(sm, mmf.FaceTextureSummary):
                lines.append(f"【{lbl}】{sm.full_display()}")
            else:
                raw_v = item.base_val if key == "base_summary" else (item.a_val if key == "a_summary" else item.b_val)
                lines.append(f"【{lbl}】{mm.format_value_full(raw_v)}")
        lines.append(f"决策结果：{res_full}")
        lines.extend(
            mmi.format_icon_refs_detail(
                list(imeta.get("refs") or ()),
                max_items=_MAX_ICON_REFS_IN_PREVIEW,
            )
        )
    else:
        lines.extend([
            f"原版：{mm.format_value_full(item.base_val)}",
            f"Mod A：{mm.format_value_full(item.a_val)}",
            f"Mod B：{mm.format_value_full(item.b_val)}",
            f"决策结果：{res_full}",
        ])
    if item.reason:
        lines.append(f"说明：{item.reason}")
    return "\n".join(lines)


def _category_and_label(rel_path: str, fp: Any | None) -> tuple[str, str]:
    if fp is None:
        return "unchanged", CATEGORY_LABELS["unchanged"]
    cat = str(fp.category or "special")
    if cat == "bin" and mmd.is_dispos_rel_path(rel_path):
        return cat, CATEGORY_LABELS["dispos"]
    return cat, CATEGORY_LABELS.get(cat, cat)


# ---------------------------------------------------------------------------
# Public Snapshot Builder (Reuses single `_PreparedMergeBuild`)
# ---------------------------------------------------------------------------

def build_final_diff_preview(
    plan: Any,
    choices: dict[str, str] | None,
    prep: Any,
    *,
    snapshot_key: str,
    cancel_event: Any | None = None,
) -> FinalDiffPreviewSnapshot:
    """Build an immutable final diff preview strictly from `prep.staged_bytes`, `prep.reverted_paths`,
    and `plan.unchanged_files` without re-scanning, re-parsing, or reading any file from disk.
    """
    import mod_merge as mm

    def _check_cancelled() -> None:
        if cancel_event is not None and callable(getattr(cancel_event, "is_set", None)) and cancel_event.is_set():
            raise mm.MergeCancelledError("导出前预检已取消，未执行任何写入。")

    _check_cancelled()
    choices_snap: dict[str, str] = dict(choices) if choices is not None else {}

    staged_bytes: dict[str, bytes] = prep.staged_bytes
    output_origins: dict[str, str] = getattr(prep, "output_origins", None) or {}
    reverted_list = list(prep.reverted_paths)
    unchanged_list = list(plan.unchanged_files)

    written_set = set(staged_bytes.keys())
    reverted_set = set(reverted_list)
    unchanged_set = set(unchanged_list)

    # Guard strict mutual exclusivity across the three authoritative path sets
    if written_set & reverted_set:
        dup = sorted(written_set & reverted_set)[:3]
        raise mm.MergeValidationError(f"最终差分快照冲突：路径同时出现在写出与省略集合中：{dup}")
    if written_set & unchanged_set:
        dup = sorted(written_set & unchanged_set)[:3]
        raise mm.MergeValidationError(f"最终差分快照冲突：路径同时出现在写出与未变集合中：{dup}")
    if reverted_set & unchanged_set:
        dup = sorted(reverted_set & unchanged_set)[:3]
        raise mm.MergeValidationError(f"最终差分快照冲突：路径同时出现在省略与未变集合中：{dup}")

    written_rels = tuple(sorted(written_set))
    reverted_rels = tuple(sorted(reverted_set))
    unchanged_rels = tuple(sorted(unchanged_set))
    all_rels = sorted(written_set | reverted_set | unchanged_set)

    # Single call to compute effective items (no per-file full-table scan)
    _eff_all, eff_file_items, _eff_remaps = mm.build_effective_items_for_choices(plan, choices_snap)

    actual_remaps_raw: dict[str, dict[str, int]] = getattr(prep, "actual_person_slot_remaps", None) or {}
    actual_remaps_tuple: tuple[tuple[str, int, int], ...] = tuple(
        (str(pid), int(rm.get("from", 0)), int(rm.get("to", 0)))
        for pid, rm in sorted(actual_remaps_raw.items())
    )
    p_rel = mm._find_rel_by_lower(plan.files, "gamedata/person.bin")
    p_ctx = plan.person_serial_context if isinstance(getattr(plan, "person_serial_context", None), dict) else None
    pid_displays = (p_ctx.get("pid_displays") or {}) if p_ctx is not None else {}
    p_fld_disp = str(p_ctx.get("field_display") or "通行编号 (通し番号)") if p_ctx is not None else "通行编号 (通し番号)"

    entries: list[PreviewFileEntry] = []
    total_written_bytes = 0
    added_cnt = 0
    modified_cnt = 0
    reverted_cnt = 0
    dropped_cnt = 0

    for rel_path in all_rels:
        _check_cancelled()
        fp = plan.files.get(rel_path)
        is_written = rel_path in written_set
        is_omitted = rel_path in reverted_set
        is_unchanged = rel_path in unchanged_set

        # Gather effective items; for Person.bin replace `auto_remap` with actual build remaps
        if rel_path == p_rel and fp is not None:
            base_items = [it for it in fp.items if it.status != "auto_remap"]
            live_remap_items = [
                mm._make_person_remap_item(
                    rel_path,
                    pid,
                    rm,
                    row_display=str(pid_displays.get(pid) or pid),
                    field_display=p_fld_disp,
                )
                for pid, rm in sorted(actual_remaps_raw.items())
            ]
            file_items = live_remap_items + base_items
            file_remaps = actual_remaps_tuple
            # Filter out potentially stale analysis-time remap-count notes
            raw_notes = [
                str(n)
                for n in (fp.notes or ())
                if "自动重排" not in str(n) or "通行编号" not in str(n)
            ]
            if actual_remaps_raw:
                raw_notes.append(f"实际自动重排 {len(actual_remaps_raw)} 个新增角色通行编号")
            notes_tuple = tuple(raw_notes)
        else:
            file_items = list(eff_file_items.get(rel_path, ())) if fp is not None else []
            file_remaps = ()
            notes_tuple = tuple(str(n) for n in (fp.notes or ())) if fp is not None else ()

        base_state, base_src_lbl, base_size, base_sha, base_dig_ok = _resolve_baseline_meta(
            rel_path, fp, plan, file_items
        )

        # Build immutable decision entries
        dec_entries: list[PreviewDecisionEntry] = []
        conflict_ids: list[str] = []
        auto_cnt = 0
        conf_cnt = 0
        ch_a = 0
        ch_b = 0
        ch_base = 0
        for it in file_items:
            if it.kind == "blocker":
                continue
            ch: str | None = None
            if it.kind == "conflict" and it.conflict_id is not None:
                conf_cnt += 1
                conflict_ids.append(it.conflict_id)
                raw_ch = choices_snap.get(it.conflict_id)
                if isinstance(raw_ch, str) and raw_ch in _VALID_CHOICE_SET:
                    ch = raw_ch
                    if ch == "A":
                        ch_a += 1
                    elif ch == "B":
                        ch_b += 1
                    elif ch == "BASE":
                        ch_base += 1
            elif it.kind == "auto":
                auto_cnt += 1
            dec_entries.append(
                PreviewDecisionEntry(
                    item_id=str(it.item_id or ""),
                    kind=str(it.kind),
                    conflict_id=it.conflict_id,
                    table=str(it.table or ""),
                    group=str(it.group or ""),
                    row_key=str(it.row_key or ""),
                    row_display=str(it.row_display or ""),
                    field=str(it.field or ""),
                    field_display=str(it.field_display or ""),
                    status=str(it.status or ""),
                    status_label=str(it.status_label or ""),
                    choice=ch,
                    choice_label=_format_choice_label(
                        ch, base_absent=bool(it.base_absent), table=str(it.table or ""), mm=mm
                    ),
                    base_absent=bool(it.base_absent),
                    result_short=_format_item_result_short(it, ch, mm),
                    reason=str(it.reason or ""),
                    detail_text=_format_item_detail_for_choices(it, choices_snap, mm),
                )
            )

        # Action, origin & byte metrics strictly derived from authoritative sets
        if is_written:
            blob = staged_bytes[rel_path]
            out_size: int | None = len(blob)
            out_sha = hashlib.sha256(blob).hexdigest()
            total_written_bytes += out_size
            size_delta: int | None = (
                (out_size - base_size) if (base_dig_ok and base_size is not None) else None
            )
            if base_state == BASELINE_ABSENT:
                action = ACTION_ADDED
                added_cnt += 1
            else:
                action = ACTION_MODIFIED
                modified_cnt += 1
            origin = str(output_origins.get(rel_path) or ORIGIN_UNKNOWN)
            if origin not in ORIGIN_LABELS:
                origin = ORIGIN_UNKNOWN
            if action == ACTION_ADDED:
                outcome_summary = f"新增写出 {out_size} B（{ORIGIN_LABELS[origin]}）"
            else:
                outcome_summary = f"修改写出 {out_size} B（{ORIGIN_LABELS[origin]}）"
            if ch_base > 0:
                base_rev_cnt, base_drop_cnt = _count_base_decision_kinds(dec_entries)
                if base_rev_cnt > 0 and base_drop_cnt > 0:
                    outcome_summary += "；含单项恢复原版与放弃新增决策，仍与其他保留改动合并写出"
                elif base_drop_cnt > 0:
                    outcome_summary += "；含单项放弃新增决策，仍与其他保留改动合并写出"
                elif base_rev_cnt > 0:
                    outcome_summary += "；含单项恢复原版决策，仍与其他保留改动合并写出"
        elif is_omitted:
            out_size = None
            out_sha = ""
            size_delta = None
            if base_state == BASELINE_ABSENT:
                action = ACTION_DROPPED
                dropped_cnt += 1
                origin = ORIGIN_OMITTED_DROPPED
                outcome_summary = "放弃新增，省略写出（不复制原版，不写入删除标记）"
            else:
                action = ACTION_REVERTED
                reverted_cnt += 1
                origin = ORIGIN_OMITTED_VANILLA
                outcome_summary = "恢复原版，省略写出（不复制原版，不写入删除标记）"
        else:
            out_size = None
            out_sha = ""
            size_delta = None
            action = ACTION_UNCHANGED
            origin = ORIGIN_UNCHANGED
            outcome_summary = "相对原版无变动，跳过输出"

        cat, cat_lbl = _category_and_label(rel_path, fp)
        strat = str(fp.strategy) if fp is not None else "skip_unchanged"
        strat_lbl = STRATEGY_LABELS.get(strat, strat)
        in_a: bool | None = bool(fp.in_a) if fp is not None else (rel_path in plan.mod_a_files)
        in_b: bool | None = bool(fp.in_b) if fp is not None else (rel_path in plan.mod_b_files)

        entries.append(
            PreviewFileEntry(
                rel_path=rel_path,
                filename=PurePosixPath(rel_path).name,
                category=cat,
                category_label=cat_lbl,
                strategy=strat,
                strategy_label=strat_lbl,
                action=action,
                action_label=ACTION_LABELS[action],
                written=is_written,
                omitted=is_omitted,
                unchanged=is_unchanged,
                in_a=in_a,
                in_b=in_b,
                baseline_state=base_state,
                baseline_source_label=base_src_lbl,
                baseline_size=base_size,
                baseline_sha256=base_sha,
                baseline_digest_available=base_dig_ok,
                output_size=out_size,
                output_sha256=out_sha,
                size_delta=size_delta,
                origin=origin,
                origin_label=ORIGIN_LABELS[origin],
                auto_count=auto_cnt,
                conflict_count=conf_cnt,
                choice_a_count=ch_a,
                choice_b_count=ch_b,
                choice_base_count=ch_base,
                conflict_ids=tuple(conflict_ids),
                decisions=tuple(dec_entries),
                person_slot_remaps=file_remaps,
                notes=notes_tuple,
                outcome_summary=outcome_summary,
            )
        )

    assert len(written_rels) == added_cnt + modified_cnt
    assert len(reverted_rels) == reverted_cnt + dropped_cnt
    assert len(entries) == len(written_rels) + len(reverted_rels) + len(unchanged_rels)

    return FinalDiffPreviewSnapshot(
        snapshot_key=snapshot_key,
        files=tuple(entries),
        written_count=len(written_rels),
        total_written_bytes=total_written_bytes,
        added_count=added_cnt,
        modified_count=modified_cnt,
        reverted_count=reverted_cnt,
        dropped_count=dropped_cnt,
        omitted_count=len(reverted_rels),
        unchanged_count=len(unchanged_rels),
        total_files_in_snapshot=len(entries),
        written_rel_paths=written_rels,
        reverted_rel_paths=reverted_rels,
        unchanged_rel_paths=unchanged_rels,
        person_slot_remaps=actual_remaps_tuple,
        scope_notice=PREVIEW_SCOPE_NOTICE,
    )
