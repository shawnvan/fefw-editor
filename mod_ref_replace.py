"""mod_ref_replace.py - Headless (Tk-free) controlled batch replace and unlink/clear engine.

Phase 3 of the Global Reference system for FEFW Mod Workbench:
- Declarative `REPLACEABLE_FIELDS` whitelist verified against real `GameData/*.bin` schemas.
- 5-case effective `BinFile` source alignment (blocks stale clean sessions against disk changes).
- Exact full raw values & stable row identity read directly from live/effective `BinFile`s
  (never derived from truncated preview strings).
- 4 material-count zeroing pairings (`Item.bin` 修理素材/錬成素材, `Skill.bin` 強化素材/伝授素材),
  `Item.bin/店` 交換対象/交換個数 order- & duplicate-preserving replace and paired clear,
  `Dispos/*.bin/配置` アイテムk/落下k clear pairing, 2D `data[,]` subgroup pruning,
  same-row `remove_row` precedence with separate operation vs reference counts,
  and explicit `Growth.bin/成長リスト` category & item `(種類, 用途)` rules
  (explicitly supporting white magic ライブ/リカバー `(種類=6, 用途=2)`).
- Strict two-phase lazy-load rebinding (V1 -> lazy-load -> V2 overall drift check + exact
  full-field rebind by stable `item_id`), `Person.bin` 7-case 3-way coordination based on
  shared BASE, and 6-stage atomic `execute_batch_replace` with full rollback restoring ALL
  participating real sessions (including partially-written session k) on publish failure.
- Memory-only mutations: zero direct disk writes, zero cross-session undo stack, zero Tk imports.
"""
from __future__ import annotations

from collections import defaultdict
import copy
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Sequence

import gamedata_bin as gb
import map_config as mc
import merge_adapters as ma
import mod_project as mp
import mod_ref_guard as guard
import mod_ref_index as mri
import person_config as pc


class BatchReplaceError(ValueError):
    """Base error for controlled batch replace / unlink operations."""


class BatchReplaceDriftError(BatchReplaceError):
    """Raised when disk, roots, session identity/revision, or bound items drifted."""


class BatchReplaceConflictError(BatchReplaceError):
    """Raised on dual-session Person.bin base mismatch, field conflict, or delete/modify conflict."""


SUPPORTED_ENTITY_TYPES: tuple[str, ...] = ("IID", "SID", "PID", "JID", "LID")

_ENTITY_DEF_LOCS: dict[str, tuple[str, str]] = {
    "IID": ("Item.bin", "アイテム"),
    "SID": ("Skill.bin", "スキル"),
    "PID": ("Person.bin", "個人"),
    "JID": ("Job.bin", "兵種"),
    "LID": ("Legion.bin", "軍団兵"),
}

_GROWTH_WEAPON_MAGIC_COMBOS: frozenset[tuple[int, int]] = frozenset(
    {(k, 1) for k in (0, 1, 2, 3, 4)}
    | {(5, 1), (5, 6), (5, 10)}
    | {(6, 1), (6, 2), (6, 4), (6, 6), (6, 7), (6, 8), (6, 9)}
    | {(7, 1), (7, 2), (7, 6), (7, 7)}
)
_GROWTH_ITEM_COMBOS: frozenset[tuple[int, int]] = frozenset({(14, 2)})
_GROWTH_ALLOWED_CATS: frozenset[int] = frozenset({0, 4, 5, 6, 7, 8})
_GROWTH_FORBIDDEN_CAT_LABELS: dict[int, str] = {
    1: "预留槽位 1",
    2: "坐骑阶段（仅乗り物）",
    3: "预留槽位 3",
    9: "预留槽位 9",
}

_DISPOS_ITEM_SLOTS: tuple[tuple[str, str], ...] = (
    ("アイテム１", "落下１"),
    ("アイテム２", "落下２"),
    ("アイテム３", "落下３"),
    ("アイテム４", "落下４"),
    ("アイテム５", "落下５"),
)


@dataclass(frozen=True)
class ReplaceableFieldSpec:
    """Declarative whitelist entry for one strongly typed replaceable field."""

    file_scope: str  # exact rel like "Item.bin" or "Dispos/*.bin"
    table: str
    field: str
    entity_type: str  # "IID" | "SID" | "PID" | "JID" | "LID"
    value_kind: str  # "scalar" | "list1d" | "list2d" | "growth_token"
    expected_ftype: str  # "data" | "data[]" | "data[,]" | "ref" | "string"
    clear_mode: str  # "set_empty" | "remove_elem" | "remove_row" | "disallow"
    paired_field: str = ""
    paired_mode: str = ""  # "" | "zero_on_clear" | "parallel_list" | "forbid_equal"
    dedup_on_replace: bool = False
    forbid_self_ref: bool = False


def _build_replaceable_fields() -> dict[tuple[str, str, str, str], ReplaceableFieldSpec]:
    specs: list[ReplaceableFieldSpec] = []

    def add(
        file_scope: str,
        table: str,
        field: str,
        entity_type: str,
        value_kind: str,
        expected_ftype: str,
        clear_mode: str,
        *,
        paired_field: str = "",
        paired_mode: str = "",
        dedup_on_replace: bool = False,
        forbid_self_ref: bool = False,
    ) -> None:
        specs.append(
            ReplaceableFieldSpec(
                file_scope=file_scope,
                table=table,
                field=field,
                entity_type=entity_type,
                value_kind=value_kind,
                expected_ftype=expected_ftype,
                clear_mode=clear_mode,
                paired_field=paired_field,
                paired_mode=paired_mode,
                dedup_on_replace=dedup_on_replace,
                forbid_self_ref=forbid_self_ref,
            )
        )

    # Item.bin / アイテム
    add("Item.bin", "アイテム", "修理素材", "IID", "scalar", "data", "set_empty",
        paired_field="素材数", paired_mode="zero_on_clear")
    add("Item.bin", "アイテム", "錬成素材", "IID", "scalar", "data", "set_empty",
        paired_field="素材数#2", paired_mode="zero_on_clear")
    for fn in ("変換先", "錬成先"):
        add("Item.bin", "アイテム", fn, "IID", "scalar", "data", "set_empty", forbid_self_ref=True)
    add("Item.bin", "アイテム", "使用スキル", "SID", "scalar", "data", "set_empty")
    for fn in ("装備スキル", "所持スキル", "付与スキル", "解除スキル", "必要スキル", "禁止スキル"):
        add("Item.bin", "アイテム", fn, "SID", "list1d", "data[]", "remove_elem", dedup_on_replace=True)

    # Item.bin / 店
    add("Item.bin", "店", "アイテム", "IID", "scalar", "data", "remove_row")
    add("Item.bin", "店", "交換対象", "IID", "list1d", "data[]", "remove_elem",
        paired_field="交換個数", paired_mode="parallel_list", dedup_on_replace=False)

    # Item.bin / 抽選
    add("Item.bin", "抽選", "アイテム", "IID", "scalar", "data", "remove_row")

    # Legion.bin / 軍団兵
    add("Legion.bin", "軍団兵", "装備", "IID", "list1d", "data[]", "remove_elem", dedup_on_replace=True)
    add("Legion.bin", "軍団兵", "計略", "SID", "scalar", "data", "set_empty")
    add("Legion.bin", "軍団兵", "追加スキル", "SID", "list1d", "data[]", "remove_elem", dedup_on_replace=True)

    # Skill.bin / スキル
    add("Skill.bin", "スキル", "強化素材", "IID", "scalar", "data", "set_empty",
        paired_field="素材数", paired_mode="zero_on_clear")
    add("Skill.bin", "スキル", "伝授素材", "IID", "scalar", "data", "set_empty",
        paired_field="素材数#2", paired_mode="zero_on_clear")
    add("Skill.bin", "スキル", "強制装備", "IID", "scalar", "data", "set_empty")
    add("Skill.bin", "スキル", "召喚対象", "PID", "scalar", "data", "set_empty")
    for fn in ("バーストスキル", "増強無効化", "強化スキル", "継続行動条件", "耐性スキル", "配置条件"):
        add("Skill.bin", "スキル", fn, "SID", "scalar", "data", "set_empty", forbid_self_ref=True)
    for fn in ("付与効果スキル", "同時習得スキル"):
        add("Skill.bin", "スキル", fn, "SID", "list1d", "data[]", "remove_elem",
            dedup_on_replace=True, forbid_self_ref=True)
    for fn in ("必要スキル", "必要スキル#2", "無効スキル", "無効スキル#2"):
        add("Skill.bin", "スキル", fn, "SID", "list2d", "data[,]", "remove_elem",
            dedup_on_replace=True, forbid_self_ref=True)

    # Skill.bin / 加護
    for fn in ("レベル１", "レベル２", "レベル３"):
        add("Skill.bin", "加護", fn, "SID", "scalar", "data", "set_empty")

    # Job.bin / 兵種
    for fn in ("CC必要アイテム", "CC表示武器"):
        add("Job.bin", "兵種", fn, "IID", "scalar", "data", "set_empty")
    add("Job.bin", "兵種", "専用装備", "IID", "list1d", "data[]", "remove_elem", dedup_on_replace=True)
    add("Job.bin", "兵種", "CC禁止キャラ", "PID", "list1d", "data[]", "remove_elem", dedup_on_replace=True)
    for fn in ("上級職", "下級職", "下馬先"):
        add("Job.bin", "兵種", fn, "JID", "scalar", "ref", "set_empty", forbid_self_ref=True)
    for fn in (
        "マスタースキル", "味方スキル", "味方猛撃スキル", "属性スキル",
        "戦技スキル", "所持スキル", "敵軍猛撃スキル",
    ):
        add("Job.bin", "兵種", fn, "SID", "list1d", "data[]", "remove_elem", dedup_on_replace=True)

    # Job.bin / 乗り物
    for fn in ("騎乗スキル1段階", "騎乗スキル2段階"):
        add("Job.bin", "乗り物", fn, "SID", "list1d", "data[]", "remove_elem", dedup_on_replace=True)

    # Person.bin / 個人 (explicitly excludes 技能習得 LID_)
    add("Person.bin", "個人", "兵種", "JID", "scalar", "data", "disallow")
    for fn in ("前期デフォルト兵種", "後期デフォルト兵種"):
        add("Person.bin", "個人", fn, "JID", "list1d", "data[]", "remove_elem", dedup_on_replace=True)
    for fn in ("初期アイテム", "落下アイテム", "落下アイテム3部"):
        add("Person.bin", "個人", fn, "IID", "list1d", "data[]", "remove_elem", dedup_on_replace=False)
    for fn in ("固有アイテム", "強制魔法", "除外魔法"):
        add("Person.bin", "個人", fn, "IID", "list1d", "data[]", "remove_elem", dedup_on_replace=True)
    for fn in ("強制スキル", "強制戦技", "除外スキル", "除外戦技"):
        add("Person.bin", "個人", fn, "SID", "list1d", "data[]", "remove_elem", dedup_on_replace=True)
    for fn in ("アセット流用", "オリジナル"):
        add("Person.bin", "個人", fn, "PID", "scalar", "data", "set_empty", forbid_self_ref=True)

    # Growth.bin / 技能習得
    add("Growth.bin", "技能習得", "スキル", "SID", "scalar", "data", "remove_row")

    # Growth.bin / 成長リスト (strictly GROWTH_LIST_LEVELS)
    for lvl in pc.GROWTH_LIST_LEVELS:
        add("Growth.bin", "成長リスト", lvl, "JID", "growth_token", "string", "set_empty")
        add("Growth.bin", "成長リスト", lvl, "IID", "growth_token", "string", "set_empty")

    # Costume.bin / 衣装制限
    add("Costume.bin", "衣装制限", "禁止キャラ", "PID", "scalar", "data", "set_empty")
    add("Costume.bin", "衣装制限", "禁止スキル", "SID", "scalar", "data", "set_empty")
    add("Costume.bin", "衣装制限", "禁止兵種", "JID", "scalar", "data", "set_empty")

    # Profile.bin / プロフィール
    for fn in ("贈り物_好", "贈り物_嫌"):
        add("Profile.bin", "プロフィール", fn, "IID", "list1d", "data[]", "remove_elem", dedup_on_replace=True)

    # Reliance.bin / 支援会話
    add("Reliance.bin", "支援会話", "対象１", "PID", "scalar", "data", "disallow",
        paired_field="対象２", paired_mode="forbid_equal")
    add("Reliance.bin", "支援会話", "対象２", "PID", "scalar", "data", "disallow",
        paired_field="対象１", paired_mode="forbid_equal")
    add("Reliance.bin", "支援会話", "いずれか加入", "PID", "list1d", "data[]", "remove_elem", dedup_on_replace=True)

    # Playable battle Dispos/*.bin / 配置
    for item_fn, drop_fn in _DISPOS_ITEM_SLOTS:
        add("Dispos/*.bin", "配置", item_fn, "IID", "scalar", "data", "set_empty",
            paired_field=drop_fn, paired_mode="zero_on_clear")
    add("Dispos/*.bin", "配置", "個人", "PID", "scalar", "data", "disallow")
    add("Dispos/*.bin", "配置", "軍団兵", "LID", "scalar", "data", "set_empty")

    reg: dict[tuple[str, str, str, str], ReplaceableFieldSpec] = {}
    for s in specs:
        key = (s.file_scope, s.table, s.field, s.entity_type)
        if key in reg:
            raise ValueError(f"Duplicate REPLACEABLE_FIELDS entry: {key}")
        reg[key] = s
    return reg


REPLACEABLE_FIELDS: dict[tuple[str, str, str, str], ReplaceableFieldSpec] = _build_replaceable_fields()


def verify_whitelist_schema(van_gd: Path, *, sample_dispos_rel: str | None = None) -> list[str]:
    """Verify every registered field (and paired field) exists with matching ftype in GameData/*.bin."""
    van_gd = Path(van_gd)
    errors: list[str] = []
    bf_cache: dict[str, gb.BinFile] = {}

    if sample_dispos_rel is None:
        bf_p = van_gd / "BattleField.bin"
        if bf_p.is_file():
            battle = gb.read_bin(bf_p)
            btbl = battle.table("戦場")
            if btbl is not None:
                for r in btbl.rows:
                    stem = str(r.values.get("配置名") or "").strip()
                    if stem and (van_gd / "Dispos" / f"{stem}.bin").is_file():
                        sample_dispos_rel = f"Dispos/{stem}.bin"
                        break
        if sample_dispos_rel is None:
            cands = sorted((van_gd / "Dispos").glob("*.bin")) if (van_gd / "Dispos").is_dir() else []
            for p in cands:
                if p.stem != "Dummy" and not p.stem.endswith("_Display"):
                    sample_dispos_rel = f"Dispos/{p.name}"
                    break

    for spec in REPLACEABLE_FIELDS.values():
        rel = sample_dispos_rel if spec.file_scope == "Dispos/*.bin" else spec.file_scope
        if not rel:
            errors.append(f"无法找到用于校验 {spec.file_scope} 的样例关卡文件")
            continue
        if rel not in bf_cache:
            path = van_gd / rel
            if not path.is_file():
                errors.append(f"文件不存在：{rel}")
                continue
            bf_cache[rel] = gb.read_bin(path)
        bf = bf_cache[rel]
        tbl = bf.table(spec.table)
        if tbl is None:
            errors.append(f"表不存在：{rel}/{spec.table}")
            continue
        fmap = {f.unique_name: f.ftype for f in tbl.fields}
        actual_ftype = fmap.get(spec.field)
        if actual_ftype is None:
            errors.append(f"字段不存在：{rel}/{spec.table}.{spec.field}")
            continue
        if actual_ftype != spec.expected_ftype:
            errors.append(
                f"字段类型不匹配：{rel}/{spec.table}.{spec.field} 期望 {spec.expected_ftype} 实际 {actual_ftype}"
            )
        if spec.paired_field:
            p_ftype = fmap.get(spec.paired_field)
            if p_ftype is None:
                errors.append(f"配对字段不存在：{rel}/{spec.table}.{spec.paired_field}")
            elif spec.paired_mode == "zero_on_clear" and p_ftype not in (
                "int", "u8", "s8", "b8", "u16", "s16", "b16", "u32", "s32", "b32", "u64", "s64", "b64"
            ):
                errors.append(
                    f"配对清零字段类型非数值/布尔：{rel}/{spec.table}.{spec.paired_field} ({p_ftype})"
                )
            elif spec.paired_mode == "parallel_list" and not p_ftype.endswith("[]"):
                errors.append(
                    f"配对等长数组字段类型非数组：{rel}/{spec.table}.{spec.paired_field} ({p_ftype})"
                )
            elif spec.paired_mode == "forbid_equal" and p_ftype != "data":
                errors.append(
                    f"配对互斥字段类型非 data：{rel}/{spec.table}.{spec.paired_field} ({p_ftype})"
                )
    return errors


# ---------------------------------------------------------------------------
# Frozen public models
# ---------------------------------------------------------------------------

def _freeze_val(val: Any) -> Any:
    if isinstance(val, list):
        return tuple(_freeze_val(x) for x in val)
    if isinstance(val, tuple):
        return tuple(_freeze_val(x) for x in val)
    if isinstance(val, dict):
        return tuple(sorted((k, _freeze_val(v)) for k, v in val.items()))
    return val


def _thaw_val(val: Any) -> Any:
    if isinstance(val, tuple):
        return [_thaw_val(x) for x in val]
    if isinstance(val, list):
        return [_thaw_val(x) for x in val]
    return val


def _fmt_full_short(val: Any, *, max_len: int = 80) -> str:
    if val is None:
        return "—"
    if isinstance(val, tuple):
        s = repr(list(_thaw_val(val)))
    elif isinstance(val, str):
        s = val if val else '""'
    else:
        s = str(val)
    return s if len(s) <= max_len else s[: max_len - 1] + "…"


@dataclass(frozen=True)
class BatchReplaceItem:
    item_id: str
    session_key: str  # "item_skill" | "job" | "person" | "map"
    file_rel: str
    table: str
    group: str
    row_identity: tuple[Any, ...]  # (file_rel, table, group, row_key, row_idx, excel_row)
    row_key: str
    row_idx: int
    field: str
    source_layer: str  # "memory" | "mod" | "vanilla"
    action_kind: str  # "replace_scalar" | "set_empty" | "replace_list1d" | "remove_elem1d" | "replace_list2d" | "remove_elem2d" | "remove_row" | "replace_growth_token" | "clear_growth_token"
    before_value: Any
    after_value: Any
    paired_field: str
    paired_before: Any
    paired_after: Any
    matched_positions: tuple[Any, ...]
    before_preview: str
    after_preview: str
    paired_note: str
    jump_target: mri.RefJumpTarget
    category: str
    label: str
    subsumed_by_item_id: str = ""
    row_snapshot: tuple[tuple[str, Any], ...] | None = None
    growth_category: int | None = None
    group_idx: int | None = None
    group_identity: tuple[Any, ...] = ()
    jump_ambiguous_group: bool = False


@dataclass(frozen=True)
class BlockedReplaceItem:
    file_rel: str
    table: str
    group: str
    row_key: str
    row_idx: int | None
    field: str
    source_layer: str
    value_preview: str
    reason: str
    category: str
    label: str
    jump_target: mri.RefJumpTarget
    group_idx: int | None = None
    jump_ambiguous_group: bool = False


@dataclass(frozen=True)
class SelectionSummary:
    operation_count: int
    affected_ref_count: int
    subsumed_count: int
    file_count: int
    executed_ids: tuple[str, ...]
    subsumed_ids: tuple[str, ...]
    touched_files: tuple[str, ...]
    needed_sessions: tuple[str, ...]


@dataclass(frozen=True)
class BatchReplacePlan:
    source_id: str
    source_type: str
    target_id: str
    mode: str  # "replace" | "clear"
    guard_version: Any
    snapshot: mri.GlobalRefSnapshot
    items: tuple[BatchReplaceItem, ...]
    blocked_or_manual: tuple[BlockedReplaceItem, ...]
    warnings: tuple[str, ...]
    total_candidate_count: int


@dataclass(frozen=True)
class BatchReplaceResult:
    source_id: str
    target_id: str
    mode: str
    executed_items: tuple[BatchReplaceItem, ...]
    subsumed_items: tuple[BatchReplaceItem, ...]
    operation_count: int
    affected_ref_count: int
    touched_files: tuple[str, ...]
    touched_sessions: tuple[str, ...]
    lazy_loaded_sessions: tuple[str, ...]
    ui_refresh_error: str
    index_refresh_error: str
    warnings: tuple[str, ...]
    post_snapshot: mri.GlobalRefSnapshot | None
    manual_count: int = 0
    readonly_scan_warnings: tuple[str, ...] = ()


# ---------------------------------------------------------------------------
# Session / effective BinFile helpers (5-case rule + Person.bin 7-case rules)
# ---------------------------------------------------------------------------

def _session_key_for_file(file_rel: str) -> str:
    if file_rel in ("Item.bin", "Legion.bin", "Skill.bin"):
        return "item_skill"
    if file_rel == "Job.bin":
        return "job"
    if file_rel in ("Person.bin", "Growth.bin", "Costume.bin", "Profile.bin", "Reliance.bin"):
        return "person"
    if file_rel.startswith("Dispos/"):
        return "map"
    return ""


def _session_for_key(sessions: mri.LoadedSessionsSnapshot, key: str) -> Any | None:
    return {
        "item_skill": sessions.item_skill_session,
        "job": sessions.job_session,
        "person": sessions.person_session,
        "map": sessions.map_session,
    }.get(key)


def _person_slot_for_file(file_rel: str) -> str:
    return {
        "Person.bin": "person",
        "Growth.bin": "growth",
        "AssetTable.bin": "asset",
        "Profile.bin": "profile",
        "Reliance.bin": "reliance",
        "Costume.bin": "costume",
    }.get(file_rel, "")


def _session_bin_triplet(sessions: mri.LoadedSessionsSnapshot, file_rel: str) -> tuple[bool, gb.BinFile | None, gb.BinFile | None, bool]:
    """Return `(session_has_file, cur_bf, base_bf, is_dirty)` for non-dual-Person files."""
    if file_rel in ("Item.bin", "Legion.bin", "Skill.bin"):
        iss = sessions.item_skill_session
        if iss is None:
            return False, None, None, False
        cur_attr, base_attr, dirty_attr = {
            "Item.bin": ("cur_bf", "base_bf", "_item_dirty"),
            "Legion.bin": ("cur_legion_bf", "base_legion_bf", "_legion_dirty"),
            "Skill.bin": ("cur_skill_bf", "base_skill_bf", "_skill_dirty"),
        }[file_rel]
        cur = getattr(iss, cur_attr, None)
        if cur is None:
            return False, None, None, False
        return True, cur, getattr(iss, base_attr, None), bool(getattr(iss, dirty_attr, False))

    if file_rel == "Job.bin":
        js = sessions.job_session
        if js is None or getattr(js, "cur_job", None) is None:
            return False, None, None, False
        return True, js.cur_job, getattr(js, "base_job", None), bool(getattr(js, "dirty_bin", False))

    pslot = _person_slot_for_file(file_rel)
    if pslot:
        ps = sessions.person_session
        if ps is None or ps.cur_bins.get(pslot) is None:
            return False, None, None, False
        return True, ps.cur_bins[pslot], ps.base_bins.get(pslot), bool(ps.dirty_bins.get(pslot, False))

    if file_rel.startswith("Dispos/"):
        ms = sessions.map_session
        if ms is None or file_rel not in getattr(ms, "_cur_bins", {}):
            return False, None, None, False
        return True, ms._cur_bins[file_rel], ms._base_bins.get(file_rel), (file_rel in ms._dirty_bins)

    return False, None, None, False


def _disk_path_and_layer(manager: mri.GlobalRefIndexManager, file_rel: str) -> tuple[Path | None, str]:
    mod_gd = manager._mod_gd
    if mod_gd is not None and (mod_gd / file_rel).is_file():
        return mod_gd / file_rel, "mod"
    van_gd = manager._van_gd
    if van_gd is not None and (van_gd / file_rel).is_file():
        return van_gd / file_rel, "vanilla"
    return None, "vanilla"


_table_has_duplicate_groups = mc._table_has_duplicate_groups
_bin_has_duplicate_groups = mc._bin_has_duplicate_groups


def _bins_differ(a: gb.BinFile | None, b: gb.BinFile | None) -> bool:
    return mc._bins_differ_safe(a, b)


def _has_vanilla_diff_masking(van_bf: gb.BinFile | None, cur_bf: gb.BinFile | None) -> bool:
    """True when duplicate-named groups cause gb.diff_bins(van, cur) to miss real edits vs vanilla."""
    if van_bf is None or cur_bf is None:
        return False
    if not (_bin_has_duplicate_groups(van_bf) or _bin_has_duplicate_groups(cur_bf)):
        return False
    return _bins_differ(van_bf, cur_bf) and not bool(gb.diff_bins(van_bf, cur_bf).get("tables"))


def find_export_masked_duplicate_bins(bundle: Any) -> list[str]:
    """Return GameData/* paths whose dirty edits would be misclassified as reverted by export_unified_romfs."""
    masked: set[str] = set()
    iss = getattr(bundle, "item_skill_session", None)
    if iss is not None:
        for is_dirty, rel, van_bf, cur_bf in (
            (getattr(iss, "_item_dirty", False), "Item.bin", getattr(iss, "van_bf", None), getattr(iss, "cur_bf", None)),
            (getattr(iss, "_legion_dirty", False), "Legion.bin", getattr(iss, "van_legion_bf", None), getattr(iss, "cur_legion_bf", None)),
            (getattr(iss, "_skill_dirty", False), "Skill.bin", getattr(iss, "van_skill_bf", None), getattr(iss, "cur_skill_bf", None)),
        ):
            if is_dirty and _has_vanilla_diff_masking(van_bf, cur_bf):
                masked.add(f"GameData/{rel}")

    js = getattr(bundle, "job_session", None)
    if js is not None and getattr(js, "dirty_bin", False):
        if _has_vanilla_diff_masking(getattr(js, "van_job", None), getattr(js, "cur_job", None)):
            masked.add("GameData/Job.bin")

    ps = getattr(bundle, "person_session", None)
    if ps is not None:
        for slot, fname in getattr(ps, "_bin_specs", {}).items():
            if ps.dirty_bins.get(slot):
                if _has_vanilla_diff_masking(ps.van_bins.get(slot), ps.cur_bins.get(slot)):
                    masked.add(f"GameData/{fname}")

    ms = getattr(bundle, "map_session", None)
    if ms is not None:
        for rel in getattr(ms, "_dirty_bins", set()):
            if _has_vanilla_diff_masking(ms._van_bins.get(rel), ms._cur_bins.get(rel)):
                masked.add(f"GameData/{rel}")

    return sorted(masked)


def _is_group_name_ambiguous(bf: gb.BinFile | None, table_name: str, group_name: str) -> bool:
    if bf is None or not group_name:
        return False
    tbl = bf.table(table_name)
    if tbl is None or tbl.kind != 2:
        return False
    return sum(1 for g in tbl.groups if g.name == group_name) > 1


def _read_disk_bin_cached(cache: dict[str, gb.BinFile], disk_path: Path | None, file_rel: str) -> gb.BinFile | None:
    if disk_path is None:
        return None
    ck = f"disk:{file_rel}"
    if ck not in cache:
        cache[ck] = gb.read_bin(disk_path)
    return cache[ck]


def _resolve_effective_bin(
    manager: mri.GlobalRefIndexManager,
    sessions: mri.LoadedSessionsSnapshot,
    file_rel: str,
    bin_cache: dict[str, Any],
) -> tuple[gb.BinFile | None, str]:
    """5-case effective BinFile source alignment (R3-02c)."""
    eff_ck = f"eff:{file_rel}"
    if eff_ck in bin_cache:
        return bin_cache[eff_ck]

    disk_p, disk_layer = _disk_path_and_layer(manager, file_rel)

    # Dual Person.bin alignment check (detailed field 3-way runs separately)
    if file_rel == "Person.bin":
        ps = sessions.person_session
        ms = sessions.map_session
        ps_has = ps is not None and ps.cur_bins.get("person") is not None
        ms_has = ms is not None and "Person.bin" in getattr(ms, "_cur_bins", {})
        if ps_has and ms_has:
            assert ps is not None and ms is not None
            p_base = ps.base_bins.get("person")
            m_base = ms._base_bins.get("Person.bin")
            if _bins_differ(p_base, m_base):
                raise BatchReplaceConflictError(
                    "Person.bin 在角色与地图编辑器中的底稿不一致，请先重新解析后再执行批量替换。"
                )
            p_dirty = bool(ps.dirty_bins.get("person", False))
            m_dirty = "Person.bin" in ms._dirty_bins
            if not p_dirty and not m_dirty:
                disk_bf = _read_disk_bin_cached(bin_cache, disk_p, file_rel)
                if disk_bf is not None and _bins_differ(p_base, disk_bf):
                    raise BatchReplaceDriftError(
                        "文件 Person.bin 的已加载干净会话底稿与当前磁盘不一致，请先重新解析后再执行批量替换。"
                    )
                layer = disk_layer
            else:
                layer = "memory"
            res = (ps.cur_bins["person"], layer)
            bin_cache[eff_ck] = res
            return res

        if ms_has and not ps_has:
            assert ms is not None
            m_cur = ms._cur_bins["Person.bin"]
            m_base = ms._base_bins.get("Person.bin")
            if "Person.bin" in ms._dirty_bins:
                res = (m_cur, "memory")
                bin_cache[eff_ck] = res
                return res
            disk_bf = _read_disk_bin_cached(bin_cache, disk_p, file_rel)
            if disk_bf is not None and _bins_differ(m_base, disk_bf):
                raise BatchReplaceDriftError(
                    "文件 Person.bin 的已加载地图会话底稿与当前磁盘不一致，请先重新解析后再执行批量替换。"
                )
            res = (m_cur, disk_layer)
            bin_cache[eff_ck] = res
            return res

    loaded, cur_bf, base_bf, is_dirty = _session_bin_triplet(sessions, file_rel)
    if loaded and cur_bf is not None:
        if is_dirty:
            # Case 1: dirty session -> use live memory
            res = (cur_bf, "memory")
            bin_cache[eff_ck] = res
            return res
        disk_bf = _read_disk_bin_cached(bin_cache, disk_p, file_rel)
        if disk_bf is not None and _bins_differ(base_bf, disk_bf):
            # Case 3 (R3-02c): stale clean session whose base differs from disk -> block
            raise BatchReplaceDriftError(
                f"文件 {file_rel} 的已加载干净会话底稿与当前磁盘不一致，请先重新解析后再执行批量替换。"
            )
        # Case 2: clean session matching disk -> use memory copy
        res = (cur_bf, disk_layer)
        bin_cache[eff_ck] = res
        return res

    # Case 4 & 5: unloaded session -> read Mod disk or vanilla baseline
    disk_bf = _read_disk_bin_cached(bin_cache, disk_p, file_rel)
    res = (disk_bf, disk_layer)
    bin_cache[eff_ck] = res
    return res


def _dual_person_loaded(sessions: mri.LoadedSessionsSnapshot) -> bool:
    ps = sessions.person_session
    ms = sessions.map_session
    return bool(
        ps is not None
        and ps.cur_bins.get("person") is not None
        and ms is not None
        and "Person.bin" in getattr(ms, "_cur_bins", {})
    )


def _find_table_row(
    bf: gb.BinFile | None,
    table_name: str,
    group_name: str,
    row_key: str,
    row_idx: int | None,
    *,
    group_idx: int | None = None,
    group_excel_row: int | None = None,
    row_excel_row: int | None = None,
) -> tuple[gb.Table | None, gb.Group | None, int | None, gb.Row | None]:
    if bf is None:
        return None, None, None, None
    tbl = bf.table(table_name)
    if tbl is None:
        return None, None, None, None
    if tbl.kind == 1:
        rows = tbl.rows
        grp = None
    else:
        if group_idx is not None:
            if not (0 <= group_idx < len(tbl.groups)):
                return tbl, None, None, None
            cand_grp = tbl.groups[group_idx]
            if cand_grp.name != group_name:
                return tbl, None, None, None
            if group_excel_row is not None and cand_grp.excel_row != group_excel_row:
                return tbl, None, None, None
            grp = cand_grp
        else:
            matching = [g for g in tbl.groups if g.name == group_name]
            if not matching:
                return tbl, None, None, None
            if len(matching) > 1:
                if group_excel_row is not None:
                    matching = [g for g in matching if g.excel_row == group_excel_row]
                if len(matching) > 1 and row_excel_row is not None and row_idx is not None:
                    matching = [
                        g for g in matching
                        if 0 <= row_idx < len(g.rows)
                        and g.rows[row_idx].excel_row == row_excel_row
                        and (not row_key or g.rows[row_idx].key == row_key)
                    ]
                if len(matching) != 1:
                    raise BatchReplaceError(
                        f"表 {table_name} 存在多个同名分组 {group_name!r}，无法唯一定位，已保守阻断"
                    )
            grp = matching[0]
        rows = grp.rows
    if row_idx is not None and 0 <= row_idx < len(rows):
        cand = rows[row_idx]
        if (not row_key or cand.key == row_key) and (row_excel_row is None or cand.excel_row == row_excel_row):
            return tbl, grp, row_idx, cand
    if row_key:
        for i, r in enumerate(rows):
            if r.key == row_key and (row_excel_row is None or r.excel_row == row_excel_row):
                return tbl, grp, i, r
    return tbl, grp, None, None


def _norm_eq(a: Any, b: Any) -> bool:
    return gb._norm_val(a) == gb._norm_val(b)


def _resolve_dual_person_row_field(
    ps: Any,
    ms: Any,
    row_key: str,
    row_idx: int | None,
    field: str,
) -> tuple[str, Any, str, str]:
    """7-case 3-way resolution for `Person.bin/個人` when both Person & Map sessions hold it.

    Returns `(status, effective_value, write_targets, reason)`:
      - `status`: `"ok" | "conflict"`
      - `write_targets`: `"both" | "person_only" | "map_only"`
    """
    _, _, _, p_row = _find_table_row(ps.cur_bins["person"], "個人", "", row_key, row_idx)
    _, _, _, m_row = _find_table_row(ms._cur_bins["Person.bin"], "個人", "", row_key, row_idx)
    _, _, _, b_row = _find_table_row(ps.base_bins["person"], "個人", "", row_key, row_idx)

    # Case 6: one side deleted row
    if b_row is not None and (p_row is None or m_row is None):
        return "conflict", None, "both", f"Person.bin:{row_key} 在角色与地图会话间存在删除/修改冲突"

    # Case 7: single-side added row
    if b_row is None and (p_row is None) != (m_row is None):
        if p_row is not None:
            return "ok", p_row.values.get(field), "person_only", ""
        # Added on Map side only; check Person side didn't delete same key
        if row_key and row_key in getattr(ps, "_deleted_person_ids", set()):
            return "conflict", None, "both", f"Person.bin:{row_key} 在角色侧已标记删除，在地图侧为新增"
        assert m_row is not None
        return "ok", m_row.values.get(field), "map_only", ""

    if p_row is None or m_row is None:
        return "conflict", None, "both", f"Person.bin:{row_key} 在当前会话中不存在"

    pv = p_row.values.get(field)
    mv = m_row.values.get(field)
    if b_row is None:
        # Both sides added same key
        if _norm_eq(pv, mv):
            return "ok", pv, "both", ""
        return "conflict", None, "both", f"Person.bin:{row_key}.{field} 在双方新增行中取值不同"

    bv = b_row.values.get(field)
    p_changed = not _norm_eq(pv, bv)
    m_changed = not _norm_eq(mv, bv)
    if not p_changed and not m_changed:
        return "ok", bv, "both", ""  # Case 1: BASE=A, P=A, M=A
    if p_changed and not m_changed:
        return "ok", pv, "both", ""  # Case 2: BASE=A, P=B, M=A
    if m_changed and not p_changed:
        return "ok", mv, "both", ""  # Case 3: BASE=A, P=A, M=B
    if _norm_eq(pv, mv):
        return "ok", pv, "both", ""  # Case 4: BASE=A, P=B, M=B
    # Case 5: BASE=A, P=B, M=C
    return (
        "conflict",
        None,
        "both",
        f"Person.bin:{row_key}.{field} 在角色与地图会话中被改为不同值（双侧冲突）",
    )


# ---------------------------------------------------------------------------
# Field transform & Growth.bin classification helpers
# ---------------------------------------------------------------------------

def _lookup_spec(file_rel: str, table: str, field: str, entity_type: str) -> ReplaceableFieldSpec | None:
    scope = "Dispos/*.bin" if file_rel.startswith("Dispos/") else file_rel
    return REPLACEABLE_FIELDS.get((scope, table, field, entity_type))


def _lookup_item_kind_use(
    manager: mri.GlobalRefIndexManager,
    sessions: mri.LoadedSessionsSnapshot,
    snapshot: mri.GlobalRefSnapshot,
    iid: str,
    bin_cache: dict[str, gb.BinFile],
) -> tuple[int, int] | None:
    for fn in ("Item.bin", "Item_P0.bin", "Item_P1.bin"):
        bf = None
        if fn == "Item.bin":
            bf, _ = _resolve_effective_bin(manager, sessions, fn, bin_cache)
        else:
            dp, _ = _disk_path_and_layer(manager, fn)
            bf = _read_disk_bin_cached(bin_cache, dp, fn)
        if bf is None:
            continue
        tbl = bf.table("アイテム")
        if tbl is None:
            continue
        for r in tbl.rows:
            if r.key == iid:
                try:
                    return (int(r.values.get("種類", -1)), int(r.values.get("用途", -1)))
                except (TypeError, ValueError):
                    return None
    rec = snapshot.get_entity(iid)
    if rec is not None and rec.entity_type == "IID":
        meta = rec.icon_meta_dict()
        if "kind" in meta and "use" in meta:
            try:
                return (int(meta["kind"]), int(meta["use"]))
            except (TypeError, ValueError):
                return None
    return None


def _check_growth_target_compat(
    growth_cat: int,
    source_type: str,
    target_id: str,
    mode: str,
    manager: mri.GlobalRefIndexManager,
    sessions: mri.LoadedSessionsSnapshot,
    snapshot: mri.GlobalRefSnapshot,
    bin_cache: dict[str, gb.BinFile],
) -> tuple[bool, str, str]:
    """Return `(ok, encoded_target_token, block_reason)` for a `Growth.bin/成長リスト` cell."""
    if growth_cat not in _GROWTH_ALLOWED_CATS:
        lbl = _GROWTH_FORBIDDEN_CAT_LABELS.get(growth_cat, f"未知类别 {growth_cat}")
        return False, "", f"Growth.bin 禁止类别（カテゴリ={growth_cat}: {lbl}）"

    if growth_cat == 0:
        if source_type != "JID":
            return False, "", "Growth.bin カテゴリ=0 仅支持兵种 JID"
        if mode == "clear":
            return True, "", ""
        tok = pc.jid_to_growth_token(target_id)
        if not tok or tok == "なし" or mri._is_sentinel(tok) or pc.growth_token_to_jid(tok) != target_id:
            return False, "", f"Growth.bin token 编解码往返校验失败或命中哨兵：{target_id!r} -> {tok!r}"
        return True, tok, ""

    # categories 4..7 (weapon/magic/special) and 8 (consumable item)
    if source_type != "IID":
        return False, "", f"Growth.bin カテゴリ={growth_cat} 仅支持道具 IID"
    if mode == "clear":
        return True, "", ""
    ku = _lookup_item_kind_use(manager, sessions, snapshot, target_id, bin_cache)
    if ku is None:
        return False, "", f"无法确认目标道具 {target_id} 的 種類/用途 分类"
    allowed = _GROWTH_WEAPON_MAGIC_COMBOS if growth_cat in (4, 5, 6, 7) else _GROWTH_ITEM_COMBOS
    if ku not in allowed:
        cat_desc = "武器/魔法/特殊武器(4..7)" if growth_cat in (4, 5, 6, 7) else "道具/药水(8)"
        return False, "", f"Growth.bin 跨用途阻断：カテゴリ={growth_cat} ({cat_desc}) 不接受目標 種類={ku[0]}, 用途={ku[1]}"
    tok = pc.iid_to_growth_token(target_id)
    if not tok or tok == "なし" or mri._is_sentinel(tok) or pc.growth_token_to_iid(tok) != target_id:
        return False, "", f"Growth.bin token 编解码往返校验失败或命中哨兵：{target_id!r} -> {tok!r}"
    return True, tok, ""


def _transform_list1d(
    raw_list: list[Any],
    source_id: str,
    target_id: str,
    mode: str,
    *,
    dedup: bool,
) -> tuple[list[Any], tuple[int, ...]]:
    positions = tuple(i for i, v in enumerate(raw_list) if isinstance(v, str) and v.strip() == source_id)
    if not positions:
        return list(raw_list), ()
    if mode == "clear":
        return [v for i, v in enumerate(raw_list) if i not in positions], positions
    replaced = [target_id if i in positions else v for i, v in enumerate(raw_list)]
    if not dedup:
        return replaced, positions
    out: list[Any] = []
    seen_target = False
    for v in replaced:
        if isinstance(v, str) and v.strip() == target_id:
            if seen_target:
                continue
            seen_target = True
        out.append(v)
    return out, positions


def _transform_list2d(
    raw_grid: list[Any],
    source_id: str,
    target_id: str,
    mode: str,
    *,
    dedup: bool,
) -> tuple[list[list[Any]], tuple[tuple[int, int], ...]]:
    positions: list[tuple[int, int]] = []
    out: list[list[Any]] = []
    for gi, sub in enumerate(raw_grid):
        if not isinstance(sub, list):
            out.append(sub)
            continue
        sub_hits = [ei for ei, v in enumerate(sub) if isinstance(v, str) and v.strip() == source_id]
        for ei in sub_hits:
            positions.append((gi, ei))
        if not sub_hits:
            out.append(list(sub))
            continue
        if mode == "clear":
            new_sub = [v for ei, v in enumerate(sub) if ei not in sub_hits]
            if new_sub:
                out.append(new_sub)
            # empty subgroup pruned automatically
        else:
            replaced = [target_id if ei in sub_hits else v for ei, v in enumerate(sub)]
            if dedup:
                dedup_sub: list[Any] = []
                seen_t = False
                for v in replaced:
                    if isinstance(v, str) and v.strip() == target_id:
                        if seen_t:
                            continue
                        seen_t = True
                    dedup_sub.append(v)
                out.append(dedup_sub)
            else:
                out.append(replaced)
    return out, tuple(positions)


def _is_valid_entity_in_effective_bin(
    manager: mri.GlobalRefIndexManager,
    sessions: mri.LoadedSessionsSnapshot,
    entity_id: str,
    bin_cache: dict[str, gb.BinFile],
) -> tuple[bool, str]:
    etype = mri._entity_type_of(entity_id)
    if etype not in SUPPORTED_ENTITY_TYPES:
        return False, f"不支持的实体类型：{entity_id}"
    if mri._is_sentinel(entity_id):
        return False, f"哨兵 ID 不支持批量替换：{entity_id}"
    def_file, def_table = _ENTITY_DEF_LOCS[etype]
    if def_file == "Person.bin" and _dual_person_loaded(sessions):
        ps = sessions.person_session
        ms = sessions.map_session
        assert ps is not None and ms is not None
        _, _, _, p_row = _find_table_row(ps.cur_bins["person"], "個人", "", entity_id, None)
        _, _, _, m_row = _find_table_row(ms._cur_bins["Person.bin"], "個人", "", entity_id, None)
        _, _, _, b_row = _find_table_row(ps.base_bins["person"], "個人", "", entity_id, None)
        if b_row is not None and (p_row is None or m_row is None):
            return False, f"实体 {entity_id} 已在角色或地图会话中删除"
        if p_row is None and m_row is None:
            return False, f"实体 {entity_id} 在当前有效 Person.bin/個人 中不存在"
        return True, ""
    bf, _ = _resolve_effective_bin(manager, sessions, def_file, bin_cache)
    if bf is not None:
        tbl = bf.table(def_table)
        if tbl is not None and any(r.key == entity_id for r in tbl.rows):
            return True, ""
    # Check DLC read-only definitions for IID/SID target validity
    dlc_files = {"IID": ("Item_P0.bin", "Item_P1.bin"), "SID": ("Skill_P0.bin", "Skill_P1.bin")}.get(etype, ())
    for df in dlc_files:
        dp, _ = _disk_path_and_layer(manager, df)
        dbf = _read_disk_bin_cached(bin_cache, dp, df)
        if dbf is not None:
            dtbl = dbf.table(def_table)
            if dtbl is not None and any(r.key == entity_id for r in dtbl.rows):
                return True, ""
    return False, f"实体 {entity_id} 在当前有效 {def_file}/{def_table} 中不存在"


def _is_deleted_in_session(sessions: mri.LoadedSessionsSnapshot, entity_id: str) -> bool:
    iss = sessions.item_skill_session
    if iss is not None:
        if entity_id in getattr(iss, "_deleted_item_ids", set()):
            return True
        if entity_id in getattr(iss, "_deleted_skill_ids", set()):
            return True
    ps = sessions.person_session
    if ps is not None and entity_id in getattr(ps, "_deleted_person_ids", set()):
        return True
    return False


def _make_item_id(
    file_rel: str,
    table: str,
    group: str,
    row_key: str,
    row_idx: int,
    excel_row: Any,
    field: str,
    *,
    group_idx: int | None = None,
    group_excel_row: Any = None,
) -> str:
    if group_idx is not None:
        g_tok = f"{group}#{group_idx}@{group_excel_row}"
    else:
        g_tok = group
    return f"{file_rel}|{table}|{g_tok}|{row_key}|{row_idx}|{excel_row}|{field}"


def _make_blocked_reason_unlisted(file_rel: str, table: str, field: str, is_managed: bool) -> str:
    if not is_managed:
        if file_rel.startswith("Dispos/"):
            return "非可编辑战斗关卡（Display/Dummy/非 BattleField 关卡），需手动处理"
        return "只读或未托管文件，需手动处理"
    if file_rel == "AssetTable.bin" and field in ("条件", "キーワード"):
        return "弱类型泛用字段（AssetTable 条件/キーワード），禁止自动改写"
    if file_rel.startswith("Dispos/") and field in ("攻撃引数", "移動引数"):
        return "弱类型泛用字段（Dispos 攻撃引数/移動引数），禁止自动改写"
    if file_rel == "Person.bin" and table == "個人" and field == "技能習得":
        return "Person.bin/個人.技能習得 属于技能习得组（非军团 LID），禁止自动改写"
    return f"未列入强类型白名单：{file_rel}/{table}.{field}"


def _growth_raw_matches(raw_val: Any, growth_cat: int, source_id: str, source_type: str) -> bool:
    if not isinstance(raw_val, str):
        return False
    sv = raw_val.strip()
    if not sv or sv == "なし":
        return False
    if sv == source_id:
        return True
    if growth_cat == 0 and source_type == "JID":
        return pc.growth_token_to_jid(sv) == source_id
    if growth_cat in (4, 5, 6, 7, 8) and source_type == "IID":
        return pc.growth_token_to_iid(sv) == source_id
    # For forbidden/unknown categories, match exact unprefixed token too so synthetic/mod rows surface
    bare = source_id.split("_", 1)[1] if "_" in source_id else source_id
    return sv == bare


# ---------------------------------------------------------------------------
# Plan builder & selection resolver
# ---------------------------------------------------------------------------

def build_batch_replace_plan(
    manager: mri.GlobalRefIndexManager,
    source_id: str,
    target_id: str = "",
    mode: str = "replace",
    *,
    snapshot: mri.GlobalRefSnapshot | None = None,
) -> BatchReplacePlan:
    """Build an immutable preview/execution plan reading full raw values from effective BinFiles."""
    if mode not in ("replace", "clear"):
        raise BatchReplaceError(f"不支持的批量操作模式：{mode!r}")
    source_id = (source_id or "").strip()
    target_id = (target_id or "").strip()

    source_type = mri._entity_type_of(source_id)
    if source_type not in SUPPORTED_ENTITY_TYPES or mri._is_sentinel(source_id):
        raise BatchReplaceError(f"源实体不支持批量替换/解除：{source_id!r}")

    snap = snapshot if snapshot is not None else guard.ensure_fresh_guard_snapshot(manager)
    if snapshot is not None:
        guard.scan_issues(snap)
    gv = getattr(snap, "guard_version", None)
    if gv is None:
        snap = guard.ensure_fresh_guard_snapshot(manager)
        gv = snap.guard_version

    sessions = manager._session_provider() if manager._session_provider else mri.LoadedSessionsSnapshot()
    bin_cache: dict[str, gb.BinFile] = {}

    # Reject non-legion LID_ (e.g. LID_汎用 skill learnset group)
    src_ok, src_reason = _is_valid_entity_in_effective_bin(manager, sessions, source_id, bin_cache)
    if not src_ok:
        if source_type == "LID":
            raise BatchReplaceError(f"拒绝非军团实体 {source_id}：{src_reason}")
        # Allow clearing/replacing dangling references for non-LID only if indexed as entity or referenced
        if source_id not in snap.entities and not snap._refs_by_target.get(source_id):
            raise BatchReplaceError(src_reason)

    if mode == "replace":
        if not target_id:
            raise BatchReplaceError("替换模式必须指定目标 ID")
        if target_id == source_id:
            raise BatchReplaceError("目标 ID 不能与源 ID 相同")
        target_type = mri._entity_type_of(target_id)
        if target_type != source_type:
            raise BatchReplaceError(f"跨类型替换被禁止：{source_id} ({source_type}) -> {target_id} ({target_type})")
        if mri._is_sentinel(target_id):
            raise BatchReplaceError(f"禁止替换为哨兵 ID：{target_id}")
        if _is_deleted_in_session(sessions, target_id):
            raise BatchReplaceError(f"目标实体已被当前会话删除：{target_id}")
        # R1-P1-02: Enforce target existence & exact entity type in effective GlobalRefSnapshot
        target_rec = snap.get_entity(target_id)
        if target_rec is None:
            raise BatchReplaceError(f"目标实体 {target_id} 在当前有效引用快照中不存在或已被删除")
        if target_rec.entity_type != source_type:
            raise BatchReplaceError(
                f"目标实体类型不匹配：{target_id} ({target_rec.entity_type}) != {source_type}"
            )
        if source_type == "LID" and (target_rec.file_rel != "Legion.bin" or target_rec.table != "軍団兵"):
            raise BatchReplaceError(f"目标实体 {target_id} 不属于 Legion.bin/軍団兵")
        tgt_ok, tgt_reason = _is_valid_entity_in_effective_bin(manager, sessions, target_id, bin_cache)
        if not tgt_ok:
            raise BatchReplaceError(tgt_reason)
    else:
        target_id = ""

    warnings: list[str] = list(guard.scan_issues(snap))
    items_mut: list[BatchReplaceItem] = []
    blocked_mut: list[BlockedReplaceItem] = []
    seen_edges: set[tuple[Any, ...]] = set()
    seen_locs: set[tuple[Any, ...]] = set()
    dual_person = _dual_person_loaded(sessions)

    def _raw_field_matches_source(spec_obj: ReplaceableFieldSpec, rv: Any, r_obj: gb.Row) -> bool:
        if spec_obj.value_kind == "growth_token":
            try:
                g_c = int(r_obj.values.get("カテゴリ", -1))
            except (TypeError, ValueError):
                g_c = -1
            return _growth_raw_matches(rv, g_c, source_id, source_type)
        if spec_obj.value_kind == "scalar":
            return isinstance(rv, str) and rv.strip() == source_id
        if spec_obj.value_kind == "list1d":
            return isinstance(rv, list) and any(isinstance(x, str) and x.strip() == source_id for x in rv)
        if spec_obj.value_kind == "list2d":
            return isinstance(rv, list) and any(
                isinstance(sub, list) and any(isinstance(x, str) and x.strip() == source_id for x in sub)
                for sub in rv
            )
        return False

    raw_edges = snap._refs_by_target.get(source_id, ())
    for edge in raw_edges:
        edge_key = (edge.file_rel, edge.table, edge.group, edge.row_key, edge.row_idx, edge.field)
        if edge_key in seen_edges:
            continue
        seen_edges.add(edge_key)

        is_managed = guard.is_managed_ref_location(
            edge.file_rel, edge.table, editable_dispos_stems=snap.playable_dispos
        )
        jt = mri._make_jump_target(
            edge.file_rel, edge.table, edge.group, edge.row_key, edge.row_idx, edge.field
        )
        if not is_managed:
            jt = mri.RefJumpTarget("browse", "", "", edge.file_rel, edge.table, edge.group, edge.row_key, edge.row_idx, edge.field)
        cat = mri._classify_category("reverse", edge.file_rel, edge.table, edge.field)
        lbl = f"{edge.file_rel}:{edge.table} · {edge.group + '/' if edge.group else ''}{edge.row_key or f'#{edge.row_idx}'} · {edge.field}"

        def _edge_is_dup_group() -> bool:
            if not edge.group:
                return False
            try:
                bf_chk, _ = _resolve_effective_bin(manager, sessions, edge.file_rel, bin_cache)
                if bf_chk is None:
                    dp, _ = _disk_path_and_layer(manager, edge.file_rel)
                    bf_chk = _read_disk_bin_cached(bin_cache, dp, edge.file_rel)
                return _is_group_name_ambiguous(bf_chk, edge.table, edge.group)
            except Exception:
                return False

        if not is_managed:
            blocked_mut.append(
                BlockedReplaceItem(
                    edge.file_rel, edge.table, edge.group, edge.row_key, edge.row_idx,
                    edge.field, edge.source_layer, edge.value_preview,
                    _make_blocked_reason_unlisted(edge.file_rel, edge.table, edge.field, False),
                    cat, lbl, jt,
                    jump_ambiguous_group=_edge_is_dup_group(),
                )
            )
            continue

        spec = _lookup_spec(edge.file_rel, edge.table, edge.field, source_type)
        if spec is None:
            blocked_mut.append(
                BlockedReplaceItem(
                    edge.file_rel, edge.table, edge.group, edge.row_key, edge.row_idx,
                    edge.field, edge.source_layer, edge.value_preview,
                    _make_blocked_reason_unlisted(edge.file_rel, edge.table, edge.field, True),
                    cat, lbl, jt,
                    jump_ambiguous_group=_edge_is_dup_group(),
                )
            )
            continue

        # 5-case effective BinFile lookup (raises BatchReplaceDriftError / ConflictError on Case 3 / base mismatch)
        eff_bf, eff_layer = _resolve_effective_bin(manager, sessions, edge.file_rel, bin_cache)
        if eff_bf is None:
            blocked_mut.append(
                BlockedReplaceItem(
                    edge.file_rel, edge.table, edge.group, edge.row_key, edge.row_idx,
                    edge.field, edge.source_layer, edge.value_preview,
                    f"无法读取有效数据文件：{edge.file_rel}", cat, lbl, jt,
                )
            )
            continue

        # Resolve all target row candidates (R1-P2-01: preserve distinct duplicate-named groups, fail-closed on ambiguity)
        candidates: list[tuple[int | None, gb.Group | None, int, gb.Row, Any, str]] = []
        if edge.file_rel == "Person.bin" and edge.table == "個人" and dual_person:
            ps = sessions.person_session
            ms = sessions.map_session
            st, dual_val, write_side, reason = _resolve_dual_person_row_field(
                ps, ms, edge.row_key, edge.row_idx, edge.field
            )
            if st == "conflict":
                blocked_mut.append(
                    BlockedReplaceItem(
                        edge.file_rel, edge.table, edge.group, edge.row_key, edge.row_idx,
                        edge.field, eff_layer, edge.value_preview, reason, cat, lbl, jt,
                    )
                )
                continue
            target_bf = ms._cur_bins["Person.bin"] if write_side == "map_only" else ps.cur_bins["person"]
            _tbl, _grp, actual_idx, row = _find_table_row(
                target_bf, edge.table, edge.group, edge.row_key, edge.row_idx
            )
            if row is None or actual_idx is None:
                blocked_mut.append(
                    BlockedReplaceItem(
                        edge.file_rel, edge.table, edge.group, edge.row_key, edge.row_idx,
                        edge.field, eff_layer, edge.value_preview,
                        f"无法定位行：{edge.row_key or f'#{edge.row_idx}'}", cat, lbl, jt,
                    )
                )
                continue
            candidates.append((None, None, actual_idx, row, dual_val, write_side))
        else:
            eff_tbl = eff_bf.table(edge.table)
            if eff_tbl is None:
                blocked_mut.append(
                    BlockedReplaceItem(
                        edge.file_rel, edge.table, edge.group, edge.row_key, edge.row_idx,
                        edge.field, eff_layer, edge.value_preview,
                        f"表不存在：{edge.file_rel}/{edge.table}", cat, lbl, jt,
                    )
                )
                continue
            if eff_tbl.kind == 2:
                matching_groups = [(gi, g) for gi, g in enumerate(eff_tbl.groups) if g.name == edge.group]
                if not matching_groups:
                    blocked_mut.append(
                        BlockedReplaceItem(
                            edge.file_rel, edge.table, edge.group, edge.row_key, edge.row_idx,
                            edge.field, eff_layer, edge.value_preview,
                            f"在当前有效文件中未找到分组：{edge.group}", cat, lbl, jt,
                        )
                    )
                    continue
                if len(matching_groups) == 1:
                    g_idx, grp = matching_groups[0]
                    _tbl, _grp, actual_idx, row = _find_table_row(
                        eff_bf, edge.table, edge.group, edge.row_key, edge.row_idx, group_idx=g_idx
                    )
                    if row is None or actual_idx is None:
                        blocked_mut.append(
                            BlockedReplaceItem(
                                edge.file_rel, edge.table, edge.group, edge.row_key, edge.row_idx,
                                edge.field, eff_layer, edge.value_preview,
                                f"在当前有效文件中未找到行：{edge.row_key or f'#{edge.row_idx}'}", cat, lbl, jt,
                            )
                        )
                        continue
                    candidates.append((g_idx, grp, actual_idx, row, row.values.get(edge.field), "both"))
                else:
                    # Multiple groups share edge.group: match across all, distinguish by stable metadata, fail-closed on ties
                    raw_cands: list[tuple[int, gb.Group, int, gb.Row, Any]] = []
                    for g_idx, grp in matching_groups:
                        if edge.row_idx is not None and 0 <= edge.row_idx < len(grp.rows):
                            r = grp.rows[edge.row_idx]
                            if not edge.row_key or r.key == edge.row_key:
                                rv = r.values.get(edge.field)
                                if _raw_field_matches_source(spec, rv, r):
                                    raw_cands.append((g_idx, grp, edge.row_idx, r, rv))
                        elif edge.row_key:
                            for ri, r in enumerate(grp.rows):
                                if r.key == edge.row_key:
                                    rv = r.values.get(edge.field)
                                    if _raw_field_matches_source(spec, rv, r):
                                        raw_cands.append((g_idx, grp, ri, r, rv))
                    if not raw_cands:
                        blocked_mut.append(
                            BlockedReplaceItem(
                                edge.file_rel, edge.table, edge.group, edge.row_key, edge.row_idx,
                                edge.field, eff_layer, edge.value_preview,
                                f"同名分组 {edge.group!r} 中无法唯一定位匹配行，已保守阻断", cat, lbl, jt,
                                group_idx=None, jump_ambiguous_group=True,
                            )
                        )
                        continue
                    meta_counts: dict[tuple[Any, ...], int] = defaultdict(int)
                    for _gi, grp, ri, r, _rv in raw_cands:
                        mk = (grp.name, grp.idx, grp.excel_row, r.key, ri, r.excel_row)
                        meta_counts[mk] += 1
                    for g_idx, grp, ri, r, rv in raw_cands:
                        mk = (grp.name, grp.idx, grp.excel_row, r.key, ri, r.excel_row)
                        if meta_counts[mk] > 1:
                            blocked_mut.append(
                                BlockedReplaceItem(
                                    edge.file_rel, edge.table, edge.group, r.key, ri,
                                    edge.field, eff_layer, _fmt_full_short(_freeze_val(rv)),
                                    "同名分组存在重复的分组/行元数据，无法唯一定位，已保守阻断",
                                    cat,
                                    f"{edge.file_rel}:{edge.table} · {edge.group}[#{g_idx}]/{r.key or f'#{ri}'} · {edge.field}",
                                    jt,
                                    group_idx=g_idx, jump_ambiguous_group=True,
                                )
                            )
                        else:
                            candidates.append((g_idx, grp, ri, r, rv, "both"))
            else:
                _tbl, _grp, actual_idx, row = _find_table_row(
                    eff_bf, edge.table, edge.group, edge.row_key, edge.row_idx
                )
                if row is None or actual_idx is None:
                    blocked_mut.append(
                        BlockedReplaceItem(
                            edge.file_rel, edge.table, edge.group, edge.row_key, edge.row_idx,
                            edge.field, eff_layer, edge.value_preview,
                            f"在当前有效文件中未找到行：{edge.row_key or f'#{edge.row_idx}'}", cat, lbl, jt,
                        )
                    )
                    continue
                candidates.append((None, None, actual_idx, row, row.values.get(edge.field), "both"))

        for g_idx, grp_obj, actual_idx, row, raw_val, write_side in candidates:
            grp_hdr_idx = grp_obj.idx if grp_obj is not None else None
            grp_excel_row = grp_obj.excel_row if grp_obj is not None else None
            loc_key = (
                edge.file_rel, edge.table, edge.group, g_idx, grp_hdr_idx, grp_excel_row,
                edge.row_key, actual_idx, row.excel_row, edge.field,
            )
            if loc_key in seen_locs:
                continue
            seen_locs.add(loc_key)
            eff_tbl_for_lbl = eff_bf.table(edge.table)
            is_dup_grp_name = (
                grp_obj is not None
                and g_idx is not None
                and eff_tbl_for_lbl is not None
                and sum(1 for g in eff_tbl_for_lbl.groups if g.name == edge.group) > 1
            )
            cand_lbl = (
                f"{edge.file_rel}:{edge.table} · {edge.group}[#{g_idx}]/{edge.row_key or f'#{actual_idx}'} · {edge.field}"
                if is_dup_grp_name
                else lbl
            )

            # Clear-mode disallowed required fields
            if mode == "clear" and spec.clear_mode == "disallow":
                blocked_mut.append(
                    BlockedReplaceItem(
                        edge.file_rel, edge.table, edge.group, edge.row_key, actual_idx,
                        edge.field, eff_layer, _fmt_full_short(raw_val),
                        f"必填字段不可清空：{edge.table}.{edge.field}", cat, cand_lbl, jt,
                        group_idx=g_idx, jump_ambiguous_group=is_dup_grp_name,
                    )
                )
                continue

            # Self-reference guard
            if mode == "replace" and spec.forbid_self_ref and row.key and row.key == target_id:
                blocked_mut.append(
                    BlockedReplaceItem(
                        edge.file_rel, edge.table, edge.group, edge.row_key, actual_idx,
                        edge.field, eff_layer, _fmt_full_short(raw_val),
                        f"禁止自引用：{row.key}.{edge.field} 不能指向自身 {target_id}", cat, cand_lbl, jt,
                        group_idx=g_idx, jump_ambiguous_group=is_dup_grp_name,
                    )
                )
                continue

            # Reliance 対象１ != 対象２ guard
            if mode == "replace" and spec.paired_mode == "forbid_equal" and spec.paired_field:
                other_val = str(row.values.get(spec.paired_field) or "").strip()
                if other_val == target_id:
                    blocked_mut.append(
                        BlockedReplaceItem(
                            edge.file_rel, edge.table, edge.group, edge.row_key, actual_idx,
                            edge.field, eff_layer, _fmt_full_short(raw_val),
                            f"禁止自支援：替换后 {edge.field} 与 {spec.paired_field} 同为 {target_id}",
                            cat, cand_lbl, jt,
                            group_idx=g_idx, jump_ambiguous_group=is_dup_grp_name,
                        )
                    )
                    continue

            # Growth.bin category / item classification check
            growth_cat: int | None = None
            if spec.value_kind == "growth_token":
                try:
                    growth_cat = int(row.values.get("カテゴリ", -1))
                except (TypeError, ValueError):
                    growth_cat = -1
                if not _growth_raw_matches(raw_val, growth_cat, source_id, source_type):
                    continue
                g_ok, g_tok, g_reason = _check_growth_target_compat(
                    growth_cat, source_type, target_id, mode, manager, sessions, snap, bin_cache
                )
                if not g_ok:
                    blocked_mut.append(
                        BlockedReplaceItem(
                            edge.file_rel, edge.table, edge.group, edge.row_key, actual_idx,
                            edge.field, eff_layer, _fmt_full_short(raw_val), g_reason, cat, cand_lbl, jt,
                            group_idx=g_idx, jump_ambiguous_group=is_dup_grp_name,
                        )
                    )
                    continue
                action_kind = "clear_growth_token" if mode == "clear" else "replace_growth_token"
                before_val = _freeze_val(raw_val)
                after_val: Any = g_tok
                matched_pos: tuple[Any, ...] = ("scalar",)
                paired_field = ""
                paired_before: Any = None
                paired_after: Any = None
                paired_note = f"Growth カテゴリ={growth_cat} token 往返校验通过"
                before_prev = str(raw_val or "")
                after_prev = '""（清空）' if mode == "clear" else g_tok

            elif spec.value_kind == "scalar":
                if not isinstance(raw_val, str) or raw_val.strip() != source_id:
                    continue
                before_val = raw_val
                matched_pos = ("scalar",)
                paired_field = spec.paired_field if spec.paired_mode == "zero_on_clear" else ""
                paired_before = None
                paired_after = None
                paired_note = ""

                if mode == "clear" and spec.clear_mode == "remove_row":
                    action_kind = "remove_row"
                    after_val = None
                    before_prev = raw_val
                    after_prev = "[移除整行]"
                    paired_note = (
                        "[移除商店行]" if edge.table == "店"
                        else ("[移除抽奖行]" if edge.table == "抽選" else "[移除技能习得行]")
                    )
                elif mode == "clear":
                    action_kind = "set_empty"
                    after_val = ""
                    before_prev = raw_val
                    after_prev = '""（清空）'
                    if paired_field:
                        p_raw = row.values.get(paired_field, 0)
                        paired_before = p_raw
                        paired_after = False if isinstance(p_raw, bool) else 0
                        paired_note = f"同步清零 {paired_field} ({p_raw!r} → {paired_after!r})"
                else:
                    action_kind = "replace_scalar"
                    after_val = target_id
                    before_prev = raw_val
                    after_prev = target_id
                    if paired_field:
                        p_raw = row.values.get(paired_field, 0)
                        paired_before = p_raw
                        paired_after = p_raw
                        paired_note = f"保留 {paired_field}={p_raw!r}"

            elif spec.value_kind == "list1d":
                if not isinstance(raw_val, list):
                    blocked_mut.append(
                        BlockedReplaceItem(
                            edge.file_rel, edge.table, edge.group, edge.row_key, actual_idx,
                            edge.field, eff_layer, _fmt_full_short(raw_val),
                            f"字段值并非数组：{type(raw_val).__name__}", cat, cand_lbl, jt,
                            group_idx=g_idx, jump_ambiguous_group=is_dup_grp_name,
                        )
                    )
                    continue
                new_list, positions = _transform_list1d(
                    raw_val, source_id, target_id, mode, dedup=spec.dedup_on_replace
                )
                if not positions:
                    continue
                before_val = _freeze_val(raw_val)
                after_val = _freeze_val(new_list)
                matched_pos = positions
                paired_field = ""
                paired_before = None
                paired_after = None
                paired_note = ""
                action_kind = "remove_elem1d" if mode == "clear" else "replace_list1d"

                if spec.paired_mode == "parallel_list" and spec.paired_field:
                    p_raw = row.values.get(spec.paired_field)
                    if not isinstance(p_raw, list) or len(p_raw) != len(raw_val):
                        blocked_mut.append(
                            BlockedReplaceItem(
                                edge.file_rel, edge.table, edge.group, edge.row_key, actual_idx,
                                edge.field, eff_layer, _fmt_full_short(raw_val),
                                f"配对数组长度不一致：{edge.field}({len(raw_val)}) vs {spec.paired_field}({len(p_raw) if isinstance(p_raw, list) else type(p_raw).__name__})",
                                cat, cand_lbl, jt,
                                group_idx=g_idx, jump_ambiguous_group=is_dup_grp_name,
                            )
                        )
                        continue
                    paired_field = spec.paired_field
                    paired_before = _freeze_val(p_raw)
                    if mode == "clear":
                        paired_after = _freeze_val([v for i, v in enumerate(p_raw) if i not in positions])
                        paired_note = f"同步移除 {paired_field} 对应索引 {list(positions)}"
                    else:
                        paired_after = _freeze_val(p_raw)
                        paired_note = f"保持 {paired_field} 原顺序与配对"
                elif mode == "replace" and spec.dedup_on_replace and len(new_list) < len(raw_val):
                    paired_note = f"去重保序（{len(raw_val)} → {len(new_list)}）"
                elif mode == "replace" and not spec.dedup_on_replace:
                    paired_note = "保持原序"

                if len(positions) > 1:
                    extra = f"命中 {len(positions)} 处"
                    paired_note = f"{paired_note} · {extra}" if paired_note else extra

                before_prev = _fmt_full_short(before_val)
                after_prev = _fmt_full_short(after_val)

            elif spec.value_kind == "list2d":
                if not isinstance(raw_val, list):
                    blocked_mut.append(
                        BlockedReplaceItem(
                            edge.file_rel, edge.table, edge.group, edge.row_key, actual_idx,
                            edge.field, eff_layer, _fmt_full_short(raw_val),
                            f"字段值并非二维数组：{type(raw_val).__name__}", cat, cand_lbl, jt,
                            group_idx=g_idx, jump_ambiguous_group=is_dup_grp_name,
                        )
                    )
                    continue
                new_grid, pos2d = _transform_list2d(
                    raw_val, source_id, target_id, mode, dedup=spec.dedup_on_replace
                )
                if not pos2d:
                    continue
                before_val = _freeze_val(raw_val)
                after_val = _freeze_val(new_grid)
                matched_pos = pos2d
                paired_field = ""
                paired_before = None
                paired_after = None
                action_kind = "remove_elem2d" if mode == "clear" else "replace_list2d"
                pruned = len(raw_val) - len(new_grid)
                paired_note = f"裁剪空子组 {pruned} 个" if (mode == "clear" and pruned > 0) else ""
                if len(pos2d) > 1:
                    extra = f"命中 {len(pos2d)} 处"
                    paired_note = f"{paired_note} · {extra}" if paired_note else extra
                before_prev = _fmt_full_short(before_val)
                after_prev = _fmt_full_short(after_val)
            else:
                continue

            grp_ident = (
                (g_idx, grp_obj.name, grp_obj.idx, grp_obj.excel_row)
                if grp_obj is not None and g_idx is not None
                else ()
            )
            row_ident = (
                edge.file_rel, edge.table, edge.group, g_idx, grp_hdr_idx, grp_excel_row,
                edge.row_key, actual_idx, row.excel_row,
            )
            item_id = _make_item_id(
                edge.file_rel, edge.table, edge.group, edge.row_key, actual_idx, row.excel_row, edge.field,
                group_idx=g_idx, group_excel_row=grp_excel_row,
            )
            row_snap = (
                tuple(sorted((k, _freeze_val(v)) for k, v in row.values.items()))
                if action_kind == "remove_row"
                else None
            )
            sess_key = _session_key_for_file(edge.file_rel)
            if edge.file_rel == "Person.bin" and edge.table == "個人" and dual_person and write_side == "map_only":
                sess_key = "map"

            items_mut.append(
                BatchReplaceItem(
                    item_id=item_id,
                    session_key=sess_key,
                    file_rel=edge.file_rel,
                    table=edge.table,
                    group=edge.group,
                    row_identity=row_ident,
                    row_key=edge.row_key,
                    row_idx=actual_idx,
                    field=edge.field,
                    source_layer=eff_layer,
                    action_kind=action_kind,
                    before_value=before_val,
                    after_value=after_val,
                    paired_field=paired_field,
                    paired_before=paired_before,
                    paired_after=paired_after,
                    matched_positions=matched_pos,
                    before_preview=before_prev,
                    after_preview=after_prev,
                    paired_note=paired_note,
                    jump_target=jt,
                    category=cat,
                    label=cand_lbl,
                    row_snapshot=row_snap,
                    growth_category=growth_cat,
                    group_idx=g_idx,
                    group_identity=grp_ident,
                    jump_ambiguous_group=is_dup_grp_name,
                )
            )

    # Also surface any Growth.bin/成長リスト rows in forbidden/unknown categories (1/2/3/9/unknown)
    # matching source_id or its bare token, even though mod_ref_index omits them.
    growth_bf, growth_layer = _resolve_effective_bin(manager, sessions, "Growth.bin", bin_cache)
    if growth_bf is not None:
        gtbl = growth_bf.table("成長リスト")
        if gtbl is not None:
            for g_idx, grp in enumerate(gtbl.groups):
                for ridx, row in enumerate(grp.rows):
                    try:
                        gcat = int(row.values.get("カテゴリ", -1))
                    except (TypeError, ValueError):
                        gcat = -1
                    if gcat in _GROWTH_ALLOWED_CATS:
                        continue
                    for fn in pc.GROWTH_LIST_LEVELS:
                        rv = row.values.get(fn)
                        if not _growth_raw_matches(rv, gcat, source_id, source_type):
                            continue
                        loc_key = (
                            "Growth.bin", "成長リスト", grp.name, g_idx, grp.idx, grp.excel_row,
                            str(row.key or ""), ridx, row.excel_row, fn,
                        )
                        if loc_key in seen_locs:
                            continue
                        seen_locs.add(loc_key)
                        lbl_cat = _GROWTH_FORBIDDEN_CAT_LABELS.get(gcat, f"未知类别 {gcat}")
                        is_dup_g = sum(1 for g in gtbl.groups if g.name == grp.name) > 1
                        g_lbl_part = f"{grp.name}[#{g_idx}]" if is_dup_g else grp.name
                        jt = mri._make_jump_target("Growth.bin", "成長リスト", grp.name, str(row.key or ""), ridx, fn)
                        blocked_mut.append(
                            BlockedReplaceItem(
                                "Growth.bin", "成長リスト", grp.name, str(row.key or ""), ridx,
                                fn, growth_layer, str(rv),
                                f"Growth.bin 禁止类别（カテゴリ={gcat}: {lbl_cat}）",
                                "角色使用",
                                f"Growth.bin:成長リスト · {g_lbl_part}[{ridx}] · {fn}",
                                jt,
                                group_idx=g_idx,
                                jump_ambiguous_group=is_dup_g,
                            )
                        )

    # Link same-row remove_row precedence
    remove_by_row: dict[tuple[Any, ...], BatchReplaceItem] = {
        it.row_identity: it for it in items_mut if it.action_kind == "remove_row"
    }
    final_items: list[BatchReplaceItem] = []
    for it in items_mut:
        owner = remove_by_row.get(it.row_identity)
        if owner is not None and owner.item_id != it.item_id:
            note = f"{it.paired_note} · 已被整行删除包含" if it.paired_note else "已被整行删除包含"
            final_items.append(
                BatchReplaceItem(
                    **{**it.__dict__, "subsumed_by_item_id": owner.item_id, "paired_note": note}
                )
            )
        else:
            final_items.append(it)

    final_items.sort(
        key=lambda it: (it.file_rel, it.table, it.group_idx if it.group_idx is not None else -1, it.group, it.row_idx, it.field)
    )
    blocked_mut.sort(key=lambda b: (b.file_rel, b.table, b.group, b.row_idx or -1, b.field))

    return BatchReplacePlan(
        source_id=source_id,
        source_type=source_type,
        target_id=target_id,
        mode=mode,
        guard_version=gv,
        snapshot=snap,
        items=tuple(final_items),
        blocked_or_manual=tuple(blocked_mut),
        warnings=tuple(warnings),
        total_candidate_count=len(final_items) + len(blocked_mut),
    )


def resolve_selection_summary(
    plan: BatchReplacePlan,
    selected_ids: Sequence[str] | set[str],
) -> SelectionSummary:
    """Resolve user-selected item_ids into distinct op count vs affected ref count."""
    sel_set = set(selected_ids)
    by_id = {it.item_id: it for it in plan.items}
    selected_items = [it for it in plan.items if it.item_id in sel_set]
    selected_remove_ids = {it.item_id for it in selected_items if it.action_kind == "remove_row"}

    executed: list[BatchReplaceItem] = []
    subsumed: list[BatchReplaceItem] = []
    for it in selected_items:
        if it.subsumed_by_item_id and it.subsumed_by_item_id in selected_remove_ids:
            subsumed.append(it)
        else:
            executed.append(it)

    # Also count subsumed non-selected items covered by a selected remove_row as affected refs
    affected_ids = {it.item_id for it in executed} | {it.item_id for it in subsumed}
    for it in plan.items:
        if it.subsumed_by_item_id and it.subsumed_by_item_id in selected_remove_ids:
            affected_ids.add(it.item_id)

    touched_files = sorted({it.file_rel for it in executed})
    needed_sessions = sorted({it.session_key for it in executed if it.session_key})
    affected_ref_count = sum(max(1, len(by_id[iid].matched_positions)) for iid in affected_ids)
    return SelectionSummary(
        operation_count=len(executed),
        affected_ref_count=affected_ref_count,
        subsumed_count=len([it for it in plan.items if it.subsumed_by_item_id in selected_remove_ids]),
        file_count=len(touched_files),
        executed_ids=tuple(it.item_id for it in executed),
        subsumed_ids=tuple(
            it.item_id for it in plan.items if it.subsumed_by_item_id in selected_remove_ids
        ),
        touched_files=tuple(touched_files),
        needed_sessions=tuple(needed_sessions),
    )


# ---------------------------------------------------------------------------
# Phase 3B: Two-phase lazy-load rebinding & 6-stage atomic execution
# ---------------------------------------------------------------------------

def _session_has_changes(sess: Any) -> bool:
    fn = getattr(sess, "has_unsaved_changes", None)
    return bool(fn()) if callable(fn) else False


def _verify_v1_v2_drift(
    plan_v1: BatchReplacePlan,
    snap_v2: mri.GlobalRefSnapshot,
    to_lazy_load: set[str],
    expected_loaded: set[str],
) -> None:
    """Ensure ONLY the expected newly lazy-loaded sessions transitioned from None -> clean loaded."""
    v1_van, v1_mod, v1_vers, v1_stats = plan_v1.guard_version
    v2_van, v2_mod, v2_vers, v2_stats = snap_v2.guard_version

    if v1_van != v2_van or v1_mod != v2_mod:
        raise BatchReplaceDriftError("懒加载期间原版或 Mod 根目录发生变化，请重新刷新预览。")
    if v1_stats != v2_stats:
        raise BatchReplaceDriftError("懒加载期间磁盘文件发生变化，请重新刷新预览。")

    slot_names = ("item_skill", "job", "person", "map")
    none_id = id(None)
    if len(v1_vers) != len(v2_vers):
        raise BatchReplaceDriftError("懒加载期间会话列表发生变化，请重新刷新预览。")
    for i, slot in enumerate(slot_names):
        if i >= len(v1_vers):
            break
        v1_id, v1_attrs = v1_vers[i]
        v2_id, v2_attrs = v2_vers[i]
        if v1_id != none_id:
            if (v2_id, v2_attrs) != (v1_id, v1_attrs):
                raise BatchReplaceDriftError(
                    f"懒加载期间既有会话 ({slot}) 发生变更或被替换，请重新刷新预览。"
                )
        else:
            if slot in to_lazy_load and v2_id == none_id:
                raise BatchReplaceDriftError(f"懒加载未能建立所需会话：{slot}")
            if slot not in expected_loaded and v2_id != none_id:
                raise BatchReplaceDriftError(f"懒加载期间出现非预期新会话：{slot}，请重新刷新预览。")


def _rebind_selected_items(
    plan_v1: BatchReplacePlan,
    plan_v2: BatchReplacePlan,
    original_selected_ids: set[str],
) -> list[str]:
    """Rebind user's exact selected_ids from V1 to V2 verifying all frozen fields match."""
    v1_map = {it.item_id: it for it in plan_v1.items}
    v2_map = {it.item_id: it for it in plan_v2.items}
    fields = (
        "row_identity",
        "before_value",
        "after_value",
        "paired_field",
        "paired_before",
        "paired_after",
        "matched_positions",
        "action_kind",
        "subsumed_by_item_id",
        "group_idx",
        "group_identity",
    )
    rebound: list[str] = []
    for iid in sorted(original_selected_ids):
        it1 = v1_map.get(iid)
        if it1 is None:
            continue
        it2 = v2_map.get(iid)
        if it2 is None:
            raise BatchReplaceDriftError(f"懒加载重绑定失败：原选中条目已不存在 ({iid})")
        for fn in fields:
            if getattr(it1, fn) != getattr(it2, fn):
                raise BatchReplaceDriftError(
                    f"懒加载重绑定校验失败：条目 {iid} 的字段 {fn} 已发生变化，请重新刷新预览。"
                )
        if it1.action_kind == "remove_row" and it1.row_snapshot != it2.row_snapshot:
            raise BatchReplaceDriftError(
                f"懒加载重绑定校验失败：待删行 {iid} 的原始整行内容已变化，请重新刷新预览。"
            )
        rebound.append(iid)
    return rebound


def _verify_and_apply_item_to_row(
    item: BatchReplaceItem,
    tbl: gb.Table,
    grp: gb.Group | None,
    row: gb.Row,
) -> None:
    cur_raw = row.values.get(item.field)
    if _freeze_val(cur_raw) != item.before_value:
        raise BatchReplaceDriftError(
            f"写入前复查失败：{item.file_rel}/{item.table}.{item.field} 原值已变化"
        )
    if item.paired_field:
        cur_p = row.values.get(item.paired_field)
        if _freeze_val(cur_p) != item.paired_before:
            raise BatchReplaceDriftError(
                f"写入前复查失败：{item.file_rel}/{item.table}.{item.paired_field} 配对原值已变化"
            )
    if item.action_kind == "remove_row":
        cur_snap = tuple(sorted((k, _freeze_val(v)) for k, v in row.values.items()))
        if cur_snap != item.row_snapshot:
            raise BatchReplaceDriftError(
                f"写入前复查失败：待删行 {item.file_rel}/{item.table}[{item.row_idx}] 原始内容已变化"
            )
        target_rows = grp.rows if grp is not None else tbl.rows
        target_rows.pop(item.row_idx)
        for new_i, rem_row in enumerate(target_rows):
            rem_row.idx = new_i
        return

    row.values[item.field] = _thaw_val(item.after_value)
    if item.paired_field:
        row.values[item.paired_field] = _thaw_val(item.paired_after)


def _sync_trial_metadata(
    trials: dict[str, Any],
    mutated_files_by_session: dict[str, set[str]],
) -> None:
    for skey, files in mutated_files_by_session.items():
        if not files or skey not in trials:
            continue
        tr = trials[skey]
        if skey == "item_skill":
            if "Item.bin" in files:
                tr._item_dirty = _bins_differ(tr.base_bf, tr.cur_bf)
                itbl = tr.cur_bf.table("アイテム")
                tr._rows = {r.key: r for r in itbl.rows if r.key} if itbl else {}
            if "Legion.bin" in files and tr.cur_legion_bf is not None:
                tr._legion_dirty = _bins_differ(tr.base_legion_bf, tr.cur_legion_bf)
            if "Skill.bin" in files and tr.cur_skill_bf is not None:
                tr._skill_dirty = _bins_differ(tr.base_skill_bf, tr.cur_skill_bf)
                stbl = tr.cur_skill_bf.table("スキル")
                if stbl is not None:
                    # Keep read-only DLC skill entries intact while rebinding main table rows
                    orig_keys = {r.key for r in stbl.rows if r.key}
                    new_map = {k: v for k, v in tr._skill_rows.items() if k not in orig_keys}
                    for r in stbl.rows:
                        if r.key and not r.key.startswith("SID_>"):
                            new_map[r.key] = r
                    tr._skill_rows = new_map
                tr._skill_dep_rev_cache = None
            tr._session_rev = int(getattr(tr, "_session_rev", 0)) + 1

        elif skey == "job":
            tr._edit_seq = int(getattr(tr, "_edit_seq", 0)) + 1
            tr._session_rev = int(getattr(tr, "_session_rev", 0)) + 1
            tr._cur_row_map_key = None
            tr._recompute_dirty_flags()
            tr.dirty_bin = _bins_differ(tr.base_job, tr.cur_job)

        elif skey == "person":
            for rel in files:
                slot = _person_slot_for_file(rel)
                if slot:
                    tr.dirty_bins[slot] = _bins_differ(tr.base_bins[slot], tr.cur_bins[slot])
            tr._edit_seq = int(getattr(tr, "_edit_seq", 0)) + 1
            tr._session_rev = int(getattr(tr, "_session_rev", 0)) + 1

        elif skey == "map":
            for rel in files:
                tr._sync_bin_dirty(rel)


def _validate_post_mutation_trials(
    trials: dict[str, Any],
    mutated_files_by_session: dict[str, set[str]],
    executed_items: Sequence[BatchReplaceItem],
    mutated_shop_rows: Sequence[gb.Row] = (),
    mutated_reliance_rows: Sequence[gb.Row] = (),
) -> None:
    checked_bins: list[tuple[str, gb.BinFile]] = []
    vanilla_checks: list[tuple[str, gb.BinFile | None, gb.BinFile | None]] = []

    if "item_skill" in mutated_files_by_session:
        tr = trials["item_skill"]
        files = mutated_files_by_session["item_skill"]
        if "Item.bin" in files:
            for r in mutated_shop_rows:
                tgt = r.values.get("交換対象")
                cnt = r.values.get("交換個数")
                if isinstance(tgt, list) and isinstance(cnt, list) and len(tgt) != len(cnt):
                    raise BatchReplaceError(
                        f"Item.bin/店 交換対象({len(tgt)}) 与 交換個数({len(cnt)}) 长度不一致"
                    )
            checked_bins.append(("Item.bin", tr.cur_bf))
            vanilla_checks.append(("Item.bin", tr.van_bf, tr.cur_bf))
        if "Legion.bin" in files and tr.cur_legion_bf is not None:
            checked_bins.append(("Legion.bin", tr.cur_legion_bf))
            vanilla_checks.append(("Legion.bin", tr.van_legion_bf, tr.cur_legion_bf))
        if "Skill.bin" in files and tr.cur_skill_bf is not None:
            checked_bins.append(("Skill.bin", tr.cur_skill_bf))
            vanilla_checks.append(("Skill.bin", tr.van_skill_bf, tr.cur_skill_bf))

    if "job" in mutated_files_by_session:
        checked_bins.append(("Job.bin", trials["job"].cur_job))
        vanilla_checks.append(("Job.bin", trials["job"].van_job, trials["job"].cur_job))

    if "person" in mutated_files_by_session:
        tr = trials["person"]
        files = mutated_files_by_session["person"]
        if "Growth.bin" in files:
            g_dups = ma.validate_growth_list_categories(tr.cur_bins["growth"])
            if g_dups:
                desc = "；".join(f"{d['group']} ({d['row']} x{d['count']})" for d in g_dups[:5])
                raise BatchReplaceError(f"Growth.bin 成长表后置校验失败：{desc}")
        if "Reliance.bin" in files:
            for r in mutated_reliance_rows:
                rv = r.values
                p1 = str(rv.get("対象１") or "").strip()
                p2 = str(rv.get("対象２") or "").strip()
                if p1 and p1 == p2:
                    raise BatchReplaceError(f"Reliance.bin/支援会話 产生自支援：{p1}")
        for rel in sorted(files):
            slot = _person_slot_for_file(rel)
            if slot:
                checked_bins.append((rel, tr.cur_bins[slot]))
                vanilla_checks.append((rel, tr.van_bins.get(slot), tr.cur_bins.get(slot)))

    if "map" in mutated_files_by_session:
        tr = trials["map"]
        for rel in sorted(mutated_files_by_session["map"]):
            if rel in tr._cur_bins:
                checked_bins.append((rel, tr._cur_bins[rel]))
                vanilla_checks.append((rel, tr._van_bins.get(rel), tr._cur_bins.get(rel)))

    for rel, van_bf, cur_bf in vanilla_checks:
        if _has_vanilla_diff_masking(van_bf, cur_bf):
            raise BatchReplaceError(
                f"已阻断不安全的同名分组修改：{rel} 存在与原版同名的重复分组，"
                "且本次修改会被统一导出差异检查（gb.diff_bins）误判为与原版相同而静默遗漏。"
                "请先移除或重命名与原版冲突的重复分组后再执行批量替换。"
            )

    for rel, bf in checked_bins:
        try:
            gb.write_bin(bf)
        except Exception as exc:
            raise BatchReplaceError(f"后置序列化校验失败 {rel}：{exc}") from exc


def _publish_sessions_atomically(
    real_sessions: dict[str, Any],
    trials: dict[str, Any],
    ordered_keys: Sequence[str],
    _publish_hook: Callable[..., None] | None = None,
) -> None:
    """Publish trials into real sessions; on ANY failure restore ALL sessions including partially-written k."""
    backups: dict[str, dict[str, Any]] = {k: dict(vars(real_sessions[k])) for k in ordered_keys}
    try:
        for k in ordered_keys:
            real_s = real_sessions[k]
            trial_s = trials[k]
            real_dict = vars(real_s)
            trial_dict = vars(trial_s)
            if _publish_hook is not None:
                _publish_hook("before_session", k, real_s, trial_s)
            # Delete attrs absent on trial
            for attr in list(real_dict.keys()):
                if attr not in trial_dict:
                    del real_dict[attr]
            # Write attrs one-by-one so mid-session faults truly test partial rollback (R3-11a)
            for attr, val in trial_dict.items():
                real_dict[attr] = val
                if _publish_hook is not None:
                    _publish_hook("after_attr", k, real_s, attr)
            if _publish_hook is not None:
                _publish_hook("after_session", k, real_s, trial_s)
    except BaseException:
        for k in ordered_keys:
            real_dict = vars(real_sessions[k])
            orig = backups[k]
            for attr in list(real_dict.keys()):
                if attr not in orig:
                    del real_dict[attr]
            real_dict.update(orig)
        raise


def execute_batch_replace(
    manager: mri.GlobalRefIndexManager,
    plan_v1: BatchReplacePlan,
    selected_ids: Sequence[str] | set[str],
    *,
    session_loader: Callable[[set[str]], Any] | None = None,
    on_refresh_ui: Callable[[BatchReplaceResult], None] | None = None,
    on_refresh_index: Callable[[BatchReplaceResult], mri.GlobalRefSnapshot | None] | None = None,
    _copy_hook: Callable[..., None] | None = None,
    _publish_hook: Callable[..., None] | None = None,
) -> BatchReplaceResult:
    """Execute selected batch replace/clear items atomically across memory sessions only."""
    # Stage 1: V1 freshness -> optional lazy-load -> V2 overall drift check + exact rebind
    guard.ensure_fresh_guard_snapshot(manager, expected=plan_v1.snapshot)

    orig_selected = set(selected_ids)
    sel_v1 = resolve_selection_summary(plan_v1, orig_selected)
    if sel_v1.operation_count == 0:
        raise BatchReplaceError("未勾选任何可执行的替换项。")

    v1_sessions = manager._session_provider() if manager._session_provider else mri.LoadedSessionsSnapshot()
    to_lazy_load = {k for k in sel_v1.needed_sessions if _session_for_key(v1_sessions, k) is None}
    lazy_loaded: tuple[str, ...] = ()

    if to_lazy_load:
        if session_loader is None:
            raise BatchReplaceError(f"需要懒加载会话 {sorted(to_lazy_load)}，但未提供 session_loader。")
        expected_loaded = set(to_lazy_load)
        if (to_lazy_load & {"job", "person"}) and v1_sessions.item_skill_session is None:
            expected_loaded.add("item_skill")

        session_loader(set(to_lazy_load))
        snap_v2 = guard.ensure_fresh_guard_snapshot(manager)
        _verify_v1_v2_drift(plan_v1, snap_v2, to_lazy_load, expected_loaded)

        # Ensure newly lazy-loaded sessions are clean
        v2_sessions = manager._session_provider() if manager._session_provider else mri.LoadedSessionsSnapshot()
        for sk in expected_loaded:
            ns = _session_for_key(v2_sessions, sk)
            if ns is not None and _session_has_changes(ns):
                raise BatchReplaceDriftError(f"懒加载的新会话 ({sk}) 包含非预期未保存修改，已中止。")

        plan_v2 = build_batch_replace_plan(
            manager, plan_v1.source_id, plan_v1.target_id, plan_v1.mode, snapshot=snap_v2
        )
        rebound_ids = _rebind_selected_items(plan_v1, plan_v2, orig_selected)
        active_plan = plan_v2
        active_snap = snap_v2
        active_selected = set(rebound_ids)
        lazy_loaded = tuple(sorted(to_lazy_load))
    else:
        active_plan = plan_v1
        active_snap = plan_v1.snapshot
        active_selected = orig_selected

    sel = resolve_selection_summary(active_plan, active_selected)
    if sel.operation_count == 0:
        raise BatchReplaceError("重绑定后无可执行操作。")

    by_id = {it.item_id: it for it in active_plan.items}
    executed_items = tuple(by_id[iid] for iid in sel.executed_ids)
    subsumed_items = tuple(by_id[iid] for iid in sel.subsumed_ids)

    # Stage 2: Collect participating real sessions & create isolated working copies
    sessions = manager._session_provider() if manager._session_provider else mri.LoadedSessionsSnapshot()
    dual_person = _dual_person_loaded(sessions)
    touched_person_bin = any(it.file_rel == "Person.bin" for it in executed_items)

    part_keys: set[str] = set(sel.needed_sessions)
    if touched_person_bin and dual_person:
        part_keys.add("person")
        part_keys.add("map")

    ordered_keys = [k for k in ("item_skill", "job", "person", "map") if k in part_keys]
    real_sessions: dict[str, Any] = {}
    for k in ordered_keys:
        rs = _session_for_key(sessions, k)
        if rs is None:
            raise BatchReplaceError(f"缺少执行所需的已加载会话：{k}")
        real_sessions[k] = rs

    # Re-verify 5-case source alignment for all touched files
    bin_cache: dict[str, gb.BinFile] = {}
    for frel in sel.touched_files:
        _resolve_effective_bin(manager, sessions, frel, bin_cache)

    trials: dict[str, Any] = {k: guard.working_copy(real_sessions[k]) for k in ordered_keys}

    # Stage 3: Copy-phase mutations (non-remove_row first, then remove_row in reverse row_idx)
    mutated_files_by_session: dict[str, set[str]] = defaultdict(set)
    mutated_shop_rows: list[gb.Row] = []
    mutated_reliance_rows: list[gb.Row] = []
    regular_items = [it for it in executed_items if it.action_kind != "remove_row"]
    remove_items = sorted(
        [it for it in executed_items if it.action_kind == "remove_row"],
        key=lambda it: (
            it.file_rel,
            it.table,
            it.group_idx if it.group_idx is not None else -1,
            it.group,
            -it.row_idx,
        ),
    )

    if "map" in trials:
        ms_trial = trials["map"]
        for it in executed_items:
            if it.file_rel.startswith("Dispos/") and it.file_rel not in ms_trial._cur_bins:
                ms_trial._load_bin(it.file_rel)

    for idx_step, it in enumerate(regular_items + remove_items):
        if _copy_hook is not None:
            _copy_hook(idx_step, it, trials)

        if it.file_rel == "Person.bin" and it.table == "個人" and dual_person:
            ps_t = trials["person"]
            ms_t = trials["map"]
            st, dual_v, write_side, reason = _resolve_dual_person_row_field(
                ps_t, ms_t, it.row_key, it.row_idx, it.field
            )
            if st == "conflict":
                raise BatchReplaceConflictError(reason)
            if _freeze_val(dual_v) != it.before_value:
                raise BatchReplaceDriftError(
                    f"写入前复查失败：Person.bin/個人.{it.row_key}.{it.field} 有效原值已变化"
                )
            new_val = _thaw_val(it.after_value)
            if write_side in ("both", "person_only"):
                ptbl, _pgrp, _pi, prow = _find_table_row(
                    ps_t.cur_bins["person"], "個人", "", it.row_key, it.row_idx
                )
                if ptbl is None or prow is None:
                    raise BatchReplaceDriftError(f"无法在 Person 副本中定位行：{it.row_key}")
                prow.values[it.field] = copy.deepcopy(new_val)
                if it.paired_field:
                    prow.values[it.paired_field] = _thaw_val(it.paired_after)
                mutated_files_by_session["person"].add("Person.bin")
            if write_side in ("both", "map_only"):
                mtbl, _mgrp, _mi, mrow = _find_table_row(
                    ms_t._cur_bins["Person.bin"], "個人", "", it.row_key, it.row_idx
                )
                if mtbl is None or mrow is None:
                    raise BatchReplaceDriftError(f"无法在 Map 副本中定位行：{it.row_key}")
                mrow.values[it.field] = copy.deepcopy(new_val)
                if it.paired_field:
                    mrow.values[it.paired_field] = _thaw_val(it.paired_after)
                mutated_files_by_session["map"].add("Person.bin")
            continue

        tr = trials[it.session_key]
        if it.session_key == "item_skill":
            bf = {"Item.bin": tr.cur_bf, "Legion.bin": tr.cur_legion_bf, "Skill.bin": tr.cur_skill_bf}[it.file_rel]
        elif it.session_key == "job":
            bf = tr.cur_job
        elif it.session_key == "person":
            bf = tr.cur_bins[_person_slot_for_file(it.file_rel)]
        else:
            bf = tr._cur_bins.get(it.file_rel)

        g_excel = it.group_identity[3] if len(it.group_identity) >= 4 else None
        r_excel = it.row_identity[-1] if it.row_identity else None
        tbl, grp, _ai, row = _find_table_row(
            bf,
            it.table,
            it.group,
            it.row_key,
            it.row_idx,
            group_idx=it.group_idx,
            group_excel_row=g_excel,
            row_excel_row=r_excel,
        )
        if tbl is None or row is None:
            raise BatchReplaceDriftError(f"无法在副本中定位：{it.file_rel}/{it.table}[{it.row_idx}]")
        _verify_and_apply_item_to_row(it, tbl, grp, row)
        mutated_files_by_session[it.session_key].add(it.file_rel)
        if it.file_rel == "Item.bin" and it.table == "店" and it.action_kind != "remove_row":
            mutated_shop_rows.append(row)
        elif it.file_rel == "Reliance.bin" and it.table == "支援会話":
            mutated_reliance_rows.append(row)

    _sync_trial_metadata(trials, mutated_files_by_session)

    # Stage 4: Post-mutation integrity validation & pre-publish freshness check
    _validate_post_mutation_trials(
        trials,
        mutated_files_by_session,
        executed_items,
        mutated_shop_rows=mutated_shop_rows,
        mutated_reliance_rows=mutated_reliance_rows,
    )
    guard.ensure_fresh_guard_snapshot(manager, expected=active_snap)

    # Stage 5: Atomic publish across ALL participating real sessions (rollback incl. partial k)
    _publish_sessions_atomically(real_sessions, trials, ordered_keys, _publish_hook=_publish_hook)

    # Stage 6: Isolated post-commit UI & index refresh (never roll back committed memory)
    result_warnings: list[str] = list(active_plan.warnings)
    ui_err = ""
    idx_err = ""
    post_snap: mri.GlobalRefSnapshot | None = None

    draft_result = BatchReplaceResult(
        source_id=active_plan.source_id,
        target_id=active_plan.target_id,
        mode=active_plan.mode,
        executed_items=executed_items,
        subsumed_items=subsumed_items,
        operation_count=sel.operation_count,
        affected_ref_count=sel.affected_ref_count,
        touched_files=sel.touched_files,
        touched_sessions=tuple(ordered_keys),
        lazy_loaded_sessions=lazy_loaded,
        ui_refresh_error="",
        index_refresh_error="",
        warnings=tuple(result_warnings),
        post_snapshot=None,
        manual_count=len(active_plan.blocked_or_manual),
        readonly_scan_warnings=tuple(active_plan.warnings),
    )

    if on_refresh_ui is not None:
        try:
            on_refresh_ui(draft_result)
        except Exception as exc:
            ui_err = f"{type(exc).__name__}: {exc}"
            result_warnings.append(f"替换已写入内存但部分界面刷新失败，请切页或重新刷新视图：{ui_err}")

    try:
        if on_refresh_index is not None:
            post_snap = on_refresh_index(draft_result)
        else:
            post_snap = manager.refresh()
    except Exception as exc:
        idx_err = f"{type(exc).__name__}: {exc}"
        manager.invalidate()
        result_warnings.append(f"引用索引刷新失败，已标记失效等待重建：{idx_err}")

    return BatchReplaceResult(
        source_id=draft_result.source_id,
        target_id=draft_result.target_id,
        mode=draft_result.mode,
        executed_items=executed_items,
        subsumed_items=subsumed_items,
        operation_count=sel.operation_count,
        affected_ref_count=sel.affected_ref_count,
        touched_files=sel.touched_files,
        touched_sessions=tuple(ordered_keys),
        lazy_loaded_sessions=lazy_loaded,
        ui_refresh_error=ui_err,
        index_refresh_error=idx_err,
        warnings=tuple(result_warnings),
        post_snapshot=post_snap,
        manual_count=len(active_plan.blocked_or_manual),
        readonly_scan_warnings=tuple(active_plan.warnings),
    )
