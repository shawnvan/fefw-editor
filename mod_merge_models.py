"""mod_merge_models.py - Layer 0 data models, exceptions, constants, and pure helpers for mod_merge.

Zero upward dependencies inside the merge subsystem.
"""
from __future__ import annotations

from bisect import bisect_left
from dataclasses import dataclass, field
import json
from pathlib import Path
from typing import Any, Iterable

import fefw_schema as schema
import gamedata_bin as gb
import merge_adapters as ma
import mod_merge_bin_structure as mmbs

HERE = Path(__file__).resolve().parent

CHOICE_A = "A"
CHOICE_B = "B"
CHOICE_BASE = "BASE"
VALID_CHOICES = frozenset({CHOICE_A, CHOICE_B, CHOICE_BASE})


def _is_valid_choice(val: Any) -> bool:
    """Safely check whether `val` is a valid choice string without raising TypeError on unhashable types."""
    return isinstance(val, str) and val in VALID_CHOICES

_FIELD_ZH_LABELS: dict[str, str] = {
    "HP": "HP",
    "力": "力量",
    "魔力": "魔力",
    "技": "技巧",
    "速さ": "速度",
    "幸運": "幸运",
    "守備": "防守",
    "魔防": "魔防",
    "魅力": "魅力",
    "移動": "移动力",
    "視界": "视野",
    "名前": "名称键",
    "ヘルプ": "说明键",
    "通し番号": "通行编号",
    "header_extra": "文件头附加字段",
    "兵種": "兵种",
    "乗り物": "坐骑",
    "支援効果": "支援效果",
    "支援関係": "支援关系",
    "下級職": "下级职",
    "上級職": "上级职",
    "下馬先": "下马兵种",
    "所持スキル": "所持特技",
    "装備スキル": "装备特技",
    "使用スキル": "使用特技",
    "付与スキル": "赋予特技",
    "解除スキル": "解除特技",
    "必要スキル": "必要特技",
    "禁止スキル": "禁止特技",
    "落下アイテム": "掉落道具",
    "初期アイテム": "初始道具",
    "専用装備": "专用装备",
    "CC必要アイテム": "转职道具",
    "CC表示武器": "转职展示武器",
    "CC禁止キャラ": "转职禁止角色",
    "自動騎乗": "自动骑乘",
    "軍団兵": "军团兵",
    "計略": "计策",
    "威力": "威力",
    "命中": "命中",
    "必殺": "必杀",
    "重さ": "重量",
    "射程": "射程",
    "耐久": "耐久",
    "価格": "价格",
    "物攻": "物攻",
    "魔攻": "魔攻",
    "物防": "物防",
    "回避": "回避",
    "必避": "必避",
    "攻速": "攻速",
    "相性(縦軸と横軸の並び、数を揃える)": "支援相性",
}

_STATUS_LABELS: dict[str, str] = {
    "auto_a": "采用 A",
    "auto_b": "采用 B",
    "auto_same": "两侧一致",
    "auto_remap": "自动重排",
    "row_add_a": "新增(A)",
    "row_add_b": "新增(B)",
    "row_add_same": "两侧同新增",
    "row_del_a": "删除(A)",
    "row_del_b": "删除(B)",
    "row_del_same": "两侧同删除",
    "msbt_add_a": "新增标签(A)",
    "msbt_add_b": "新增标签(B)",
    "msbt_add_same": "两侧同新增",
    "msbt_del_a": "删除标签(A)",
    "msbt_del_b": "删除标签(B)",
    "msbt_del_same": "两侧同删除",
    "terrain_add_a": "新增覆盖(A)",
    "terrain_add_b": "新增覆盖(B)",
    "terrain_add_same": "两侧同新增覆盖",
    "terrain_del_a": "移除覆盖(A)",
    "terrain_del_b": "移除覆盖(B)",
    "terrain_del_same": "两侧同移除覆盖",
    "terrain_submap_add_a": "新增子地图(A)",
    "terrain_submap_add_b": "新增子地图(B)",
    "terrain_submap_add_same": "两侧同新增子地图",
    "face_add_a": "新增贴图(A)",
    "face_add_b": "新增贴图(B)",
    "face_add_same": "两侧同新增",
    "face_del_a": "删除贴图(A)",
    "face_del_b": "删除贴图(B)",
    "face_del_same": "两侧同删除",
    "icon_add_a": "新增图标(A)",
    "icon_add_b": "新增图标(B)",
    "icon_add_same": "两侧同新增图标",
    "icon_del_a": "删除图标(A)",
    "icon_del_b": "删除图标(B)",
    "icon_del_same": "两侧同删除图标",
    "conflict": "待解决冲突",
    "blocker": "阻断",
}

_G0_MARKER_FILES = frozenset({"resources.bin", "resource-manifest.json"})
_PATCH_PROJECT_MARKERS = ("mod.json",)
_RELIANCE_COL = "相性(縦軸と横軸の並び、数を揃える)"


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------

class MergeError(ValueError):
    """Base error for two-Mod merge analysis and export."""


class MergeInputError(MergeError):
    """Invalid vanilla / Mod A / Mod B input (missing, G0, patch project, incompatible)."""


class MergeStaleInputError(MergeError):
    """One or more input files changed on disk since `analyze_merge` ran."""


class MergeConflictUnresolvedError(MergeError):
    """One or more conflicts lack a valid user choice (`A`, `B`, or `BASE`)."""


class MergeBlockedError(MergeError):
    """Plan contains one or more structural/resource blockers that prevent export."""


class MergeValidationError(MergeError):
    """Post-merge binary, structural, reference, or readback validation error."""


class MergePathError(MergeError):
    """Export target directory protection, non-empty, G0, or source-overlap error."""


class MergeCancelledError(MergeError):
    """Merge export was safely cancelled before final delivery."""


_PERSON_SENTINELS = schema.PERSON_SENTINELS


# ---------------------------------------------------------------------------
# Stable IDs & Data Models
# ---------------------------------------------------------------------------

RESOURCE_TABLE_NAME = "普通资源"
RESOURCE_FIELD_NAME = "file"
RESOURCE_FIELD_DISPLAY = "整个文件"
RESOURCE_DROP_ADDED_DISPLAY = "不保留新增（省略输出）"
RESOURCE_REVERT_BASE_DISPLAY = "恢复原版（省略输出）"


def make_conflict_id(
    rel_path: str,
    table: str,
    group: str,
    row_id: str,
    field_name: str,
) -> str:
    """Build a collision-free canonical conflict identifier from stable structural keys."""
    return json.dumps(
        [rel_path, table, group, row_id, field_name],
        ensure_ascii=False,
        separators=(",", ":"),
    )


def make_resource_conflict_id(rel_posix: str) -> str:
    """Build a canonical conflict identifier for a whole-file plain RomFS resource conflict."""
    return json.dumps(
        ["resource", rel_posix],
        ensure_ascii=False,
        separators=(",", ":"),
    )


def parse_resource_conflict_id(cid: str) -> str | None:
    """Strictly parse a plain resource conflict identifier, returning canonical `rel_posix` or None."""
    if not isinstance(cid, str) or not cid:
        return None
    try:
        parsed = json.loads(cid)
    except Exception:
        return None
    if not isinstance(parsed, list) or len(parsed) != 2:
        return None
    if parsed[0] != "resource" or not isinstance(parsed[1], str) or not parsed[1]:
        return None
    rel_posix = parsed[1]
    if cid != make_resource_conflict_id(rel_posix):
        return None
    return rel_posix


def format_value_full(val: Any) -> str:
    """Format a typed GameData value cleanly without lossy truncation."""
    if val is None:
        return "—"
    if isinstance(val, list):
        return json.dumps(val, ensure_ascii=False)
    if isinstance(val, float):
        return f"{val:.6g}"
    return str(val)


def format_value_short(val: Any, max_len: int = 44) -> str:
    """Format a value for compact table display, abbreviating long strings/arrays."""
    full = format_value_full(val).replace("\r\n", "\n").replace("\n", " ↵ ")
    if len(full) <= max_len:
        return full
    return full[: max_len - 1] + "…"


@dataclass(frozen=True)
class FileDigest:
    """Recorded disk metadata and SHA-256 content digest for an input file."""

    rel_path: str
    size: int
    sha256: str
    disk_rel: str = ""

    @property
    def source_rel(self) -> str:
        return self.disk_rel or self.rel_path


@dataclass
class MergeItem:
    """Single preview row: auto-merged change, resolvable field conflict, or blocker."""

    item_id: str
    kind: str  # "auto" | "conflict" | "blocker"
    rel_path: str
    table: str
    group: str
    row_id: str
    row_key: str
    row_display: str
    field: str
    field_display: str
    base_val: Any
    a_val: Any
    b_val: Any
    auto_result: Any
    status: str
    status_label: str
    reason: str = ""
    conflict_id: str | None = None
    base_absent: bool = False
    face_meta: dict[str, Any] | None = None
    icon_meta: dict[str, Any] | None = None
    struct_meta: dict[str, Any] | None = None
    dispos_meta: dict[str, Any] | None = None
    resource_meta: dict[str, Any] | None = None
    semantic_fp: dict[str, Any] | None = None


@dataclass(frozen=True)
class FaceBaselineRecord:
    """Recorded disk resolution & digest of the baseline source for one `Face*.arc.zst` pack."""

    rel_path: str
    tier: str  # "romfs" | "vanilla" | "none" | "error"
    source_label: str
    resolved_path: Path | None
    exists: bool
    size: int = 0
    sha256: str = ""
    error: str = ""


@dataclass
class FilePlan:
    """Per-file merge plan and itemized breakdown."""

    rel_path: str
    category: str  # "bin" | "person_reliance" | "resource" | "special"
    in_vanilla: bool
    in_a: bool
    in_b: bool
    strategy: str  # "skip_unchanged" | "copy_a" | "copy_b" | "copy_same" | "choose_resource" | "merge_bin" | "merge_person_reliance" | "blocked"
    auto_count: int = 0
    conflict_count: int = 0
    blocker_count: int = 0
    items: list[MergeItem] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


@dataclass
class MergePlan:
    """Immutable-intent analysis result consumed by UI preview and Phase 2 export."""

    vanilla_root: Path
    vanilla_gamedata: Path
    mod_a_raw: Path
    mod_a_root: Path
    mod_b_raw: Path
    mod_b_root: Path
    romfs_root: Path | None
    mod_a_files: dict[str, FileDigest]
    mod_b_files: dict[str, FileDigest]
    vanilla_files: dict[str, FileDigest]
    files: dict[str, FilePlan]
    unchanged_files: list[str]
    items: list[MergeItem]
    conflicts: dict[str, MergeItem]
    blockers: list[MergeItem]
    baseline_notices: list[str]
    baseline_version_verified: bool = False
    warnings: list[str] = field(default_factory=list)
    warning_details: list[str] = field(default_factory=list)
    person_slot_remaps: dict[str, dict[str, int]] = field(default_factory=dict)
    person_serial_context: dict[str, Any] | None = None
    track_vanilla_terrains: bool = False
    vanilla_terrain_rels: tuple[str, ...] = ()
    vanilla_terrain_scan_errors: tuple[str, ...] = ()
    track_vanilla_dispos: bool = False
    vanilla_dispos_rels: tuple[str, ...] = ()
    vanilla_dispos_scan_errors: tuple[str, ...] = ()
    tracked_absent_companions: tuple[str, ...] = ()
    tracked_absent_resources: tuple[str, ...] = ()
    face_baseline_records: dict[str, FaceBaselineRecord] = field(default_factory=dict)
    icon_baseline_records: dict[str, FaceBaselineRecord] = field(default_factory=dict)
    icon_job_pairs: dict[str, Any] = field(default_factory=dict)
    vanilla_raw: Path | None = None

    @property
    def total_files_count(self) -> int:
        return len(self.files)

    @property
    def auto_count(self) -> int:
        return sum(1 for it in self.items if it.kind == "auto")

    @property
    def conflict_count(self) -> int:
        return len(self.conflicts)

    @property
    def blocker_count(self) -> int:
        return len(self.blockers)

    def unresolved_conflicts(self, choices: dict[str, str]) -> list[str]:
        return [
            cid
            for cid in self.conflicts
            if not _is_valid_choice(choices.get(cid))
        ]

    def unresolved_count(self, choices: dict[str, str]) -> int:
        return len(self.unresolved_conflicts(choices))

    def can_export(self, choices: dict[str, str]) -> bool:
        return self.blocker_count == 0 and self.unresolved_count(choices) == 0


def _is_gamedata_bin(rel_posix: str) -> bool:
    parts = Path(rel_posix).parts
    return len(parts) >= 2 and parts[0].lower() == "gamedata" and rel_posix.lower().endswith(".bin")


def _is_dispos_bin(rel_posix: str) -> bool:
    parts = Path(rel_posix).parts
    return (
        len(parts) >= 3
        and parts[0].lower() == "gamedata"
        and parts[1].lower() == "dispos"
        and rel_posix.lower().endswith(".bin")
    )


def _is_special_data_bin(rel_posix: str) -> bool:
    parts = Path(rel_posix).parts
    return len(parts) >= 2 and parts[0].lower() == "gamedata" and parts[-1].lower() == "data.bin"


def _bins_structurally_equal(van_bf: gb.BinFile, mod_bf: gb.BinFile) -> bool:
    """Return True iff header, table schemas, row/group order, effective metadata, and typed values match."""
    return mmbs.bins_structurally_equal_exact(van_bf, mod_bf)


def _find_rel_by_lower(container: Any, target_lower: str) -> str | None:
    """Return the canonical relative path in `container` matching `target_lower` case-insensitively."""
    for k in container:
        if str(k).lower() == target_lower:
            return str(k)
    return None


def compute_effective_person_slot_remaps(
    plan: MergePlan,
    choices: dict[str, str],
) -> dict[str, dict[str, int]]:
    """Predict deterministic `Person.通し番号` remaps under the user's current conflict `choices`."""
    ctx = plan.person_serial_context
    if not isinstance(ctx, dict):
        return dict(plan.person_slot_remaps)

    vanilla_used: set[int] = {int(s) for s in (ctx.get("base_fixed_serials") or ()) if int(s) > 0}
    for ex in ctx.get("existing_conflict_rows") or ():
        scid = ex.get("struct_cid")
        fcid = ex.get("field_cid")
        ser: int | None = ex.get("base_serial")
        if scid:
            ch = choices.get(scid)
            if ch == CHOICE_A:
                ser = ex.get("a_serial")
            elif ch == CHOICE_B:
                ser = ex.get("b_serial")
            else:
                ser = ex.get("base_serial")
        elif fcid:
            ch = choices.get(fcid)
            if ch == CHOICE_A:
                ser = ex.get("a_serial")
            elif ch == CHOICE_B:
                ser = ex.get("b_serial")
            else:
                ser = ex.get("base_serial")
        if ser is not None and int(ser) > 0:
            vanilla_used.add(int(ser))

    new_entries: list[tuple[str, int, str, bool]] = []
    for ne in ctx.get("new_entries") or ():
        pid = str(ne.get("pid", ""))
        cid = ne.get("cid")
        if cid is None:
            new_entries.append((pid, int(ne.get("serial", 0) or 0), str(ne.get("origin", "BOTH")), False))
        else:
            ch = choices.get(cid)
            if ch == CHOICE_A:
                new_entries.append((pid, int(ne.get("a_serial", 0) or 0), "A", True))
            elif ch == CHOICE_B:
                new_entries.append((pid, int(ne.get("b_serial", 0) or 0), "B", True))

    try:
        return mmbs.allocate_person_serial_slots(new_entries, vanilla_used, ma.PREFERRED_SERIAL_SLOTS)
    except ValueError:
        return {}


def _make_person_remap_item(
    p_rel: str,
    pid: str,
    remap: dict[str, int],
    *,
    row_display: str,
    field_display: str,
) -> MergeItem:
    """Create a deterministic `auto_remap` MergeItem from a computed `Person.通し番号` remap."""
    return MergeItem(
        item_id=json.dumps(["remap", p_rel, pid], ensure_ascii=False, separators=(",", ":")),
        kind="auto",
        rel_path=p_rel,
        table="個人",
        group="",
        row_id=f"key:{pid}",
        row_key=pid,
        row_display=row_display,
        field="通し番号",
        field_display=field_display,
        base_val="（新增）",
        a_val=f"槽位 {remap['from']} 存在冲突",
        b_val=remap["from"],
        auto_result=remap["to"],
        status="auto_remap",
        status_label=_STATUS_LABELS["auto_remap"],
        reason=f"新增角色 {pid} 的通行编号 ({remap['from']}) 存在槽位冲突，自动重排为 {remap['to']}",
    )


def build_effective_items_for_choices(
    plan: MergePlan,
    choices: dict[str, str],
) -> tuple[list[MergeItem], dict[str, list[MergeItem]], dict[str, dict[str, int]]]:
    """Return `(effective_all_items, effective_file_items, effective_person_remaps)` for current `choices`.

    Keeps the main table, detail view, auto-merge count, file tree, notice bar, and export result
    100% consistent whenever structural/field choices change `Person.通し番号` remaps.
    """
    eff_remaps = compute_effective_person_slot_remaps(plan, choices)
    ctx = plan.person_serial_context
    if not isinstance(ctx, dict):
        return list(plan.items), {rel: list(fp.items) for rel, fp in plan.files.items()}, eff_remaps

    p_rel = str(ctx.get("p_rel") or "GameData/Person.bin")
    pid_displays = ctx.get("pid_displays") or {}
    fld_disp = str(ctx.get("field_display") or "通行编号 (通し番号)")

    eff_file_items: dict[str, list[MergeItem]] = {}
    eff_all_items: list[MergeItem] = []
    for rel, fp in plan.files.items():
        if rel == p_rel:
            base_items = [it for it in fp.items if it.status != "auto_remap"]
            live_remap_items = [
                _make_person_remap_item(
                    p_rel,
                    pid,
                    rm,
                    row_display=str(pid_displays.get(pid) or pid),
                    field_display=fld_disp,
                )
                for pid, rm in sorted(eff_remaps.items())
            ]
            combined = live_remap_items + base_items
            eff_file_items[rel] = combined
            eff_all_items.extend(combined)
        else:
            copied = list(fp.items)
            eff_file_items[rel] = copied
            eff_all_items.extend(copied)
    return eff_all_items, eff_file_items, eff_remaps


def _aggregate_unknown_tid_warnings(
    entries: list[tuple[str, str, str]],
    *,
    verb: str,
) -> tuple[list[str], list[str], dict[str, list[str]]]:
    """Aggregate unrecognized terrain TID warnings by `(rel_path, tid)` while preserving every coordinate detail."""
    grouped: dict[tuple[str, str], list[str]] = {}
    seen_per_key: dict[tuple[str, str], set[str]] = {}
    for rel_p, loc_s, tid in entries:
        key = (rel_p, tid)
        seen = seen_per_key.setdefault(key, set())
        if loc_s in seen:
            continue
        seen.add(loc_s)
        grouped.setdefault(key, []).append(loc_s)

    summaries: list[str] = []
    details: list[str] = []
    by_file: dict[str, list[str]] = {}
    for (rel_p, tid), locs in sorted(grouped.items()):
        cnt = len(locs)
        if cnt == 1:
            msg = f"{rel_p} [{locs[0]}] {verb}未在 Terrain.bin「地形属性」表中收录的地形 ID：{tid}"
        else:
            sample = "、".join(locs[:3])
            more = " 等" if cnt > 3 else ""
            msg = (
                f"{rel_p} 共有 {cnt} 处坐标{verb}未在 Terrain.bin「地形属性」表中收录的地形 ID：{tid}"
                f"（示例：{sample}{more}）"
            )
        summaries.append(msg)
        by_file.setdefault(rel_p, []).append(msg)
        for loc_s in locs:
            details.append(f"{rel_p} [{loc_s}] {verb}未在 Terrain.bin「地形属性」表中收录的地形 ID：{tid}")
    return summaries, details, by_file


_DEF_CATALOG_FILES = schema.DEF_CATALOG_FILES

# Tuple of (file_names, table_name, fields, target_kind, ignore_self_key)
# Re-exported from fefw_schema.MERGE_CONFIRMED_REF_GROUPS (42 groups / 174 expanded specs).
_CONFIRMED_REF_SPECS: tuple[tuple[tuple[str, ...], str, tuple[str, ...], str, bool], ...] = (
    schema.iter_merge_confirmed_ref_tuples()
)

# Confirmed Dispos/*.bin::配置 AI behavior -> argument ref specs:
# (action_field, arg_field, behavior_name) -> (target_kind, comma_slot_index)
_DISPOS_AI_ARG_SPECS = schema.DISPOS_AI_ARG_SPECS


def _build_companion_dep_map() -> dict[str, tuple[str, ...]]:
    """Derive bidirectional companion BIN dependencies directly from `_DEF_CATALOG_FILES` & `_CONFIRMED_REF_SPECS`."""
    deps: dict[str, set[str]] = {}
    for catalog_files in _DEF_CATALOG_FILES.values():
        for fn in catalog_files:
            src_low = f"gamedata/{fn}".lower()
            for peer in catalog_files:
                if peer != fn:
                    deps.setdefault(src_low, set()).add(f"GameData/{peer}")
    for ref_files, _tbl, _flds, target_kind, _ign in _CONFIRMED_REF_SPECS:
        def_files = _DEF_CATALOG_FILES.get(target_kind, ())
        for rfn in ref_files:
            r_low = f"gamedata/{rfn}".lower()
            for dfn in def_files:
                if dfn != rfn:
                    deps.setdefault(r_low, set()).add(f"GameData/{dfn}")
        for dfn in def_files:
            d_low = f"gamedata/{dfn}".lower()
            for rfn in ref_files:
                if rfn != dfn:
                    deps.setdefault(d_low, set()).add(f"GameData/{rfn}")
    return {k: tuple(sorted(v)) for k, v in deps.items()}


def _target_kind_touched_files(target_kind: str) -> set[str]:
    """Return lowercase `gamedata/...` paths that define or reference `target_kind`."""
    out = {f"gamedata/{fn}".lower() for fn in _DEF_CATALOG_FILES.get(target_kind, ())}
    for ref_files, _tbl, _flds, tk, _ign in _CONFIRMED_REF_SPECS:
        if tk == target_kind:
            out.update(f"gamedata/{fn}".lower() for fn in ref_files)
    return out




# ---------------------------------------------------------------------------
# Final Diff Preview Data Models (Layer 0, shared with mod_merge_diagnostics)
# ---------------------------------------------------------------------------

ACTION_DROPPED = "dropped"
BASELINE_PRESENT = "present"
BASELINE_ABSENT = "absent"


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
