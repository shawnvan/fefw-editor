"""mod_merge_bin_structure.py - Headless (no-Tk) BIN structural conflict planner, merger & readback verifier.

Phase 3D: Enables human-resolved whole-row and whole-group structural conflicts on
explicitly scoped, uniquely-keyed GameData/*.bin tables:
- Whole-row scope:
  - GameData/Item.bin   :: アイテム
  - GameData/Job.bin    :: 兵種
  - GameData/Skill.bin  :: スキル
  - GameData/Person.bin :: 個人
- Whole-group scope:
  - GameData/Job.bin    :: 支援効果 (valid, uniquely named 5-stage groups; protects '無し')

Guarantees:
- Explicit scope whitelist (never opens structural choices merely by ID prefix).
- Typed, delimiter-unambiguous structural conflict IDs isolated from field conflict IDs.
- Exact typed value comparison (distinguishes bool/int/float/f32 bits, array order, empty vs absent).
- Explicit metadata classification: `idx` recalculated sequentially; `kind_flag`, `sub_flag`,
  `excel_row`, `extra_q3`, `in_sheet_tbl` (and group header metadata) compared & preserved faithfully.
- Pre-index uniqueness checks across all three sides; blocks duplicates, anonymous/`>`/placeholder keys,
  invalid stage counts, schema mismatches, and unresolvable ordering constraints.
- Deterministic Kahn topological placement with A/B-naming-independent tie breaking in shared gaps.
- Independent expected-manifest construction from original 3-way inputs + decisions and full disk readback
  verification (including omitted reverted-to-vanilla files having zero staging residue).
"""
from __future__ import annotations

import collections
import copy
from dataclasses import dataclass, field
import heapq
import json
import math
from pathlib import Path
import struct
from typing import Any, Callable

import gamedata_bin as gb
import gamedata_verify as gv

CHOICE_A = "A"
CHOICE_B = "B"
CHOICE_BASE = "BASE"
VALID_CHOICES = frozenset({CHOICE_A, CHOICE_B, CHOICE_BASE})

# Explicit Phase 3D structural resolution scopes (lowercase canonical rel_path, raw table name)
STRUCT_ROW_SCOPE: frozenset[tuple[str, str]] = frozenset({
    ("gamedata/item.bin", "アイテム"),
    ("gamedata/job.bin", "兵種"),
    ("gamedata/skill.bin", "スキル"),
    ("gamedata/person.bin", "個人"),
})

STRUCT_GROUP_SCOPE: frozenset[tuple[str, str]] = frozenset({
    ("gamedata/job.bin", "支援効果"),
})

PLACEHOLDER_ROW_KEYS: dict[tuple[str, str], frozenset[str]] = {
    ("gamedata/item.bin", "アイテム"): frozenset({"", ">", "IID_無し"}),
    ("gamedata/job.bin", "兵種"): frozenset({"", ">", "JID_無し"}),
    ("gamedata/skill.bin", "スキル"): frozenset({"", ">", "SID_無し"}),
    ("gamedata/person.bin", "個人"): frozenset({"", ">", "PID_無し"}),
}

SUPPORT_EMPTY_GROUP = "無し"
SUPPORT_STAGE_LABELS: tuple[str, ...] = (
    "Lv0 (无支援)",
    "Lv1 (C)",
    "Lv2 (B)",
    "Lv3 (A)",
    "Lv4 (满级)",
)
SUPPORT_STAGE_COUNT = len(SUPPORT_STAGE_LABELS)

# Distinct UI / table status markers (never derived by reverse-parsing text)
BIN_ABSENT_VANILLA_DISPLAY = "（原版不存在）"
BIN_DELETED_DISPLAY = "（已删除）"
BIN_INHERIT_VANILLA_DISPLAY = "（沿用原版）"
BIN_DROP_ADDED_ROW_DISPLAY = "不保留新增记录"
BIN_DROP_ADDED_GROUP_DISPLAY = "不保留新增分组"
BIN_FIELD_ROW_DISPLAY = "整条记录"
BIN_FIELD_GROUP_DISPLAY = "整个分组"

ROW_EFFECTIVE_META_KEYS: tuple[str, ...] = (
    "kind_flag",
    "sub_flag",
    "excel_row",
    "extra_q3",
    "in_sheet_tbl",
)
GROUP_ROW_EFFECTIVE_META_KEYS: tuple[str, ...] = (
    "key",
    "kind_flag",
    "sub_flag",
    "excel_row",
    "extra_q3",
)
GROUP_EFFECTIVE_META_KEYS: tuple[str, ...] = (
    "sub_flag",
    "excel_row",
    "extra_q3",
)

_META_LABELS: dict[str, str] = {
    "key": "行键 (key)",
    "kind_flag": "元数据: kind_flag",
    "sub_flag": "元数据: sub_flag",
    "excel_row": "元数据: excel_row",
    "extra_q3": "元数据: extra_q3",
    "in_sheet_tbl": "元数据: in_sheet_tbl",
    "idx": "容器索引: idx",
}


class BinReadbackError(ValueError):
    """Raised when independent disk readback of a merged BIN mismatches the expected manifest."""


# ---------------------------------------------------------------------------
# Scope & Typed Conflict ID Helpers
# ---------------------------------------------------------------------------

def is_struct_row_scope(rel_path: str, table_name: str) -> bool:
    return (rel_path.lower(), table_name) in STRUCT_ROW_SCOPE


def is_struct_group_scope(rel_path: str, table_name: str) -> bool:
    return (rel_path.lower(), table_name) in STRUCT_GROUP_SCOPE


def is_placeholder_row_key(rel_path: str, table_name: str, key: str) -> bool:
    if not key or key == ">":
        return True
    return key in PLACEHOLDER_ROW_KEYS.get((rel_path.lower(), table_name), frozenset({"", ">"}))


def make_struct_conflict_id(
    rel_path: str,
    table: str,
    group: str,
    object_kind: str,
    raw_key: str,
) -> str:
    """Collision-free typed structural conflict ID isolated from field conflict IDs."""
    return json.dumps(
        ["bin_struct", rel_path, table, group, object_kind, raw_key],
        ensure_ascii=False,
        separators=(",", ":"),
    )


def is_struct_conflict_id(cid: str) -> bool:
    try:
        parsed = json.loads(cid)
    except Exception:
        return False
    return isinstance(parsed, list) and len(parsed) == 6 and parsed[0] == "bin_struct"


def conflict_subtype_label(object_kind: str, subtype: str) -> str:
    if subtype == "same_key_diff_add":
        return "同名分组异值新增" if object_kind == "group" else "同 ID 异值新增"
    if subtype == "del_a_mod_b":
        return "A 删除、B 修改"
    if subtype == "mod_a_del_b":
        return "A 修改、B 删除"
    return subtype


# ---------------------------------------------------------------------------
# Exact Typed Value, Metadata & Schema Comparison (No Rounding / No Type Coercion)
# ---------------------------------------------------------------------------

def exact_value_token(val: Any) -> Any:
    """Return a lossless hashable/comparable token preserving exact Python/BIN types and array order."""
    if val is None:
        return ("none",)
    if isinstance(val, bool):
        return ("bool", val)
    if isinstance(val, int):
        return ("int", val)
    if isinstance(val, float):
        if not math.isfinite(val):
            return ("float_nonfinite", struct.pack("<d", val).hex())
        try:
            f32_hex = struct.pack("<f", val).hex()
        except OverflowError:
            return ("float_overflow", struct.pack("<d", val).hex())
        return ("f32", f32_hex)
    if isinstance(val, str):
        return ("str", val)
    if isinstance(val, list):
        return ("list", tuple(exact_value_token(x) for x in val))
    if isinstance(val, tuple):
        return ("tuple", tuple(exact_value_token(x) for x in val))
    if isinstance(val, dict):
        return ("dict", tuple((str(k), exact_value_token(v)) for k, v in sorted(val.items())))
    return (type(val).__qualname__, repr(val))


def values_equal_exact(v1: Any, v2: Any) -> bool:
    return exact_value_token(v1) == exact_value_token(v2)


def row_effective_meta(row: gb.Row, *, is_grouped: bool = False) -> dict[str, Any]:
    """Return effective serialized row metadata (excluding recalculatable container `idx`)."""
    meta: dict[str, Any] = {
        "key": row.key,
        "kind_flag": int(row.kind_flag),
        "sub_flag": int(row.sub_flag),
        "excel_row": int(row.excel_row),
        "extra_q3": int(row.extra_q3),
    }
    if not is_grouped:
        meta["in_sheet_tbl"] = bool(row.in_sheet_tbl) if row.key else False
    return meta


def group_effective_meta(grp: gb.Group) -> dict[str, Any]:
    """Return effective serialized group header metadata (excluding recalculatable `idx`)."""
    return {
        "name": grp.name,
        "sub_flag": int(grp.sub_flag),
        "excel_row": int(grp.excel_row),
        "extra_q3": int(grp.extra_q3),
    }


def row_equal_exact(
    r1: gb.Row,
    r2: gb.Row,
    fields: list[gb.FieldDef],
    *,
    is_grouped: bool = False,
) -> bool:
    if row_effective_meta(r1, is_grouped=is_grouped) != row_effective_meta(r2, is_grouped=is_grouped):
        return False
    fnames = [f.unique_name for f in fields]
    if set(r1.values.keys()) != set(r2.values.keys()):
        return False
    all_keys = list(dict.fromkeys([*fnames, *r1.values.keys()]))
    for fn in all_keys:
        if not values_equal_exact(r1.values.get(fn), r2.values.get(fn)):
            return False
    return True


def group_equal_exact(g1: gb.Group, g2: gb.Group, fields: list[gb.FieldDef]) -> bool:
    if group_effective_meta(g1) != group_effective_meta(g2):
        return False
    if len(g1.rows) != len(g2.rows):
        return False
    for r1, r2 in zip(g1.rows, g2.rows):
        if not row_equal_exact(r1, r2, fields, is_grouped=True):
            return False
    return True


def table_schema_exact_sig(t: gb.Table) -> tuple[Any, ...]:
    return (
        t.name,
        int(t.version),
        int(t.kind),
        int(t.row_size),
        tuple((f.name, f.unique_name, f.ftype, int(f.extra), int(f.size), int(f.offset)) for f in t.fields),
    )


def bins_structurally_equal_exact(van_bf: gb.BinFile, mod_bf: gb.BinFile) -> bool:
    """Lossless semantic + effective-metadata + order equality between two parsed BinFile objects."""
    if tuple(van_bf.header_extra) != tuple(mod_bf.header_extra):
        return False
    if len(van_bf.tables) != len(mod_bf.tables):
        return False
    for vt, mt_tbl in zip(van_bf.tables, mod_bf.tables):
        if table_schema_exact_sig(vt) != table_schema_exact_sig(mt_tbl):
            return False
        if vt.kind == 1:
            if len(vt.rows) != len(mt_tbl.rows):
                return False
            for vr, mr in zip(vt.rows, mt_tbl.rows):
                if not row_equal_exact(vr, mr, vt.fields, is_grouped=False):
                    return False
        else:
            if len(vt.groups) != len(mt_tbl.groups):
                return False
            for vg, mg in zip(vt.groups, mt_tbl.groups):
                if not group_equal_exact(vg, mg, vt.fields):
                    return False
    return True


def validate_row_meta_serializable(row: gb.Row, *, is_grouped: bool = False) -> str | None:
    """Check row metadata integer bounds and float finiteness before serialization."""
    for fld, hi in (("kind_flag", 0xFFFF), ("sub_flag", 0xFFFF), ("excel_row", 0xFFFF), ("extra_q3", 0xFFFFFFFFFFFFFFFF)):
        v = getattr(row, fld)
        if isinstance(v, bool) or not isinstance(v, int) or v < 0 or v > hi:
            return f"元数据 {fld}={v!r} 超出可序列化范围 [0, {hi}]"
    for fn, val in row.values.items():
        err = _check_value_finite(fn, val)
        if err:
            return err
    return None


def _check_value_finite(fname: str, val: Any) -> str | None:
    if isinstance(val, float):
        if not math.isfinite(val):
            return f"字段「{fname}」包含非有限浮点数 {val!r}"
        try:
            struct.pack("<f", val)
        except OverflowError:
            return f"字段「{fname}」浮点值 {val!r} 超出 f32 范围"
    elif isinstance(val, list):
        for elem in val:
            err = _check_value_finite(fname, elem)
            if err:
                return err
    return None


# ---------------------------------------------------------------------------
# Value Formatting & Snapshot / Diff Builders
# ---------------------------------------------------------------------------

def format_typed_value(val: Any) -> str:
    """Format a real typed value while distinguishing real empty values from missing/deleted."""
    if val is None:
        return "None"
    if isinstance(val, bool):
        return "True" if val else "False"
    if isinstance(val, str):
        return '"" (空字符串)' if val == "" else val
    if isinstance(val, list):
        if len(val) == 0:
            return "[] (空数组)"
        return json.dumps(val, ensure_ascii=False)
    if isinstance(val, float):
        return repr(val)
    return str(val)


def format_typed_value_compact(val: Any, max_len: int = 36) -> str:
    if isinstance(val, str) and val == "":
        return '""'
    if isinstance(val, list) and len(val) == 0:
        return "[]"
    txt = format_typed_value(val).replace("\r\n", "\n").replace("\n", " ↵ ")
    if len(txt) <= max_len:
        return txt
    return txt[: max_len - 1] + "…"


def snapshot_row(row: gb.Row, fields: list[gb.FieldDef], *, is_grouped: bool = False) -> dict[str, Any]:
    meta = row_effective_meta(row, is_grouped=is_grouped)
    meta["idx"] = int(row.idx)
    ordered_vals: dict[str, Any] = {}
    for f in fields:
        if f.unique_name in row.values:
            ordered_vals[f.unique_name] = copy.deepcopy(row.values[f.unique_name])
    for k, v in row.values.items():
        if k not in ordered_vals:
            ordered_vals[k] = copy.deepcopy(v)
    return {
        "key": row.key,
        "metadata": meta,
        "values": ordered_vals,
    }


def snapshot_group(grp: gb.Group, fields: list[gb.FieldDef]) -> dict[str, Any]:
    meta = group_effective_meta(grp)
    meta["idx"] = int(grp.idx)
    return {
        "name": grp.name,
        "metadata": meta,
        "stages": [
            {
                "stage": ri,
                "stage_label": SUPPORT_STAGE_LABELS[ri] if ri < len(SUPPORT_STAGE_LABELS) else f"Lv{ri}",
                "row": snapshot_row(r, fields, is_grouped=True),
            }
            for ri, r in enumerate(grp.rows)
        ],
    }


def _field_label(fname: str, format_field_fn: Callable[[str], str] | None) -> str:
    if format_field_fn is not None:
        return format_field_fn(fname)
    return fname


def build_row_struct_meta(
    *,
    rel_path: str,
    table_name: str,
    raw_key: str,
    subtype: str,
    fields: list[gb.FieldDef],
    base_row: gb.Row | None,
    a_row: gb.Row | None,
    b_row: gb.Row | None,
    format_field_fn: Callable[[str], str] | None = None,
) -> tuple[dict[str, Any], str, str, str]:
    """Build structured metadata and compact 3-way table cell displays for a whole-row conflict."""
    base_state = "present" if base_row is not None else "absent"
    a_state = "present" if a_row is not None else "deleted"
    b_state = "present" if b_row is not None else "deleted"

    diff_fields: list[dict[str, Any]] = []
    fnames = [f.unique_name for f in fields]
    extra_keys: list[str] = []
    for rr in (base_row, a_row, b_row):
        if rr is not None:
            for k in rr.values:
                if k not in fnames and k not in extra_keys:
                    extra_keys.append(k)
    all_fnames = [*fnames, *extra_keys]

    def _present_vals_differ(v_base: Any, v_a: Any, v_b: Any) -> bool:
        present = []
        if base_row is not None:
            present.append(v_base)
        if a_row is not None:
            present.append(v_a)
        if b_row is not None:
            present.append(v_b)
        if len(present) < 2:
            return False
        first = present[0]
        return any(not values_equal_exact(first, other) for other in present[1:])

    for fn in all_fnames:
        vb = base_row.values.get(fn) if base_row is not None else None
        va = a_row.values.get(fn) if a_row is not None else None
        vb_ = b_row.values.get(fn) if b_row is not None else None
        if _present_vals_differ(vb, va, vb_):
            diff_fields.append({
                "stage": None,
                "stage_label": "",
                "field": fn,
                "field_display": _field_label(fn, format_field_fn),
                "is_metadata": False,
                "base_val": copy.deepcopy(vb) if base_row is not None else None,
                "a_val": copy.deepcopy(va) if a_row is not None else None,
                "b_val": copy.deepcopy(vb_) if b_row is not None else None,
            })

    b_meta = row_effective_meta(base_row, is_grouped=False) if base_row is not None else None
    a_meta = row_effective_meta(a_row, is_grouped=False) if a_row is not None else None
    o_meta = row_effective_meta(b_row, is_grouped=False) if b_row is not None else None
    for mk in ROW_EFFECTIVE_META_KEYS:
        mb = b_meta[mk] if b_meta is not None else None
        ma_ = a_meta[mk] if a_meta is not None else None
        mo = o_meta[mk] if o_meta is not None else None
        if _present_vals_differ(mb, ma_, mo):
            diff_fields.append({
                "stage": None,
                "stage_label": "",
                "field": mk,
                "field_display": _META_LABELS.get(mk, f"元数据: {mk}"),
                "is_metadata": True,
                "base_val": mb,
                "a_val": ma_,
                "b_val": mo,
            })

    def _side_summary(side_prefix: str, row: gb.Row | None, val_key: str, absent_lbl: str) -> str:
        if row is None:
            return absent_lbl
        if diff_fields:
            parts = [
                f"{df['field']}={format_typed_value_compact(df[val_key], 18)}"
                for df in diff_fields[:3]
            ]
            more = f" (+{len(diff_fields) - 3}项)" if len(diff_fields) > 3 else ""
            return f"{side_prefix}：{', '.join(parts)}{more}"
        return f"{side_prefix}：{raw_key}"

    if subtype == "same_key_diff_add":
        base_disp = BIN_ABSENT_VANILLA_DISPLAY
        a_disp = _side_summary("新增", a_row, "a_val", BIN_DELETED_DISPLAY)
        b_disp = _side_summary("新增", b_row, "b_val", BIN_DELETED_DISPLAY)
    elif subtype == "del_a_mod_b":
        base_disp = _side_summary("原版", base_row, "base_val", BIN_ABSENT_VANILLA_DISPLAY)
        a_disp = BIN_DELETED_DISPLAY
        b_disp = _side_summary("修改", b_row, "b_val", BIN_DELETED_DISPLAY)
    else:  # mod_a_del_b
        base_disp = _side_summary("原版", base_row, "base_val", BIN_ABSENT_VANILLA_DISPLAY)
        a_disp = _side_summary("修改", a_row, "a_val", BIN_DELETED_DISPLAY)
        b_disp = BIN_DELETED_DISPLAY

    struct_meta: dict[str, Any] = {
        "object_kind": "row",
        "conflict_subtype": subtype,
        "conflict_type_label": conflict_subtype_label("row", subtype),
        "rel_path": rel_path,
        "table": table_name,
        "group": "",
        "raw_key": raw_key,
        "base_state": base_state,
        "a_state": a_state,
        "b_state": b_state,
        "drop_base_label": BIN_DROP_ADDED_ROW_DISPLAY,
        "field_types": [(f.unique_name, f.ftype) for f in fields],
        "diff_fields": diff_fields,
        "base_snapshot": snapshot_row(base_row, fields, is_grouped=False) if base_row is not None else None,
        "a_snapshot": snapshot_row(a_row, fields, is_grouped=False) if a_row is not None else None,
        "b_snapshot": snapshot_row(b_row, fields, is_grouped=False) if b_row is not None else None,
    }
    return struct_meta, base_disp, a_disp, b_disp


def build_group_struct_meta(
    *,
    rel_path: str,
    table_name: str,
    group_name: str,
    subtype: str,
    fields: list[gb.FieldDef],
    base_grp: gb.Group | None,
    a_grp: gb.Group | None,
    b_grp: gb.Group | None,
    format_field_fn: Callable[[str], str] | None = None,
) -> tuple[dict[str, Any], str, str, str]:
    """Build structured metadata and compact 3-way table cell displays for a whole-group conflict."""
    base_state = "present" if base_grp is not None else "absent"
    a_state = "present" if a_grp is not None else "deleted"
    b_state = "present" if b_grp is not None else "deleted"

    diff_fields: list[dict[str, Any]] = []

    def _present_vals_differ(v_base: Any, v_a: Any, v_b: Any) -> bool:
        present = []
        if base_grp is not None:
            present.append(v_base)
        if a_grp is not None:
            present.append(v_a)
        if b_grp is not None:
            present.append(v_b)
        if len(present) < 2:
            return False
        first = present[0]
        return any(not values_equal_exact(first, other) for other in present[1:])

    # Group header metadata diffs
    b_gmeta = group_effective_meta(base_grp) if base_grp is not None else None
    a_gmeta = group_effective_meta(a_grp) if a_grp is not None else None
    o_gmeta = group_effective_meta(b_grp) if b_grp is not None else None
    for mk in GROUP_EFFECTIVE_META_KEYS:
        mb = b_gmeta[mk] if b_gmeta is not None else None
        ma_ = a_gmeta[mk] if a_gmeta is not None else None
        mo = o_gmeta[mk] if o_gmeta is not None else None
        if _present_vals_differ(mb, ma_, mo):
            diff_fields.append({
                "stage": None,
                "stage_label": "分组头",
                "field": mk,
                "field_display": f"分组{_META_LABELS.get(mk, mk)}",
                "is_metadata": True,
                "base_val": mb,
                "a_val": ma_,
                "b_val": mo,
            })

    # Per-stage field & row-metadata diffs (0..4)
    fnames = [f.unique_name for f in fields]
    stage_count = max(
        len(base_grp.rows) if base_grp is not None else 0,
        len(a_grp.rows) if a_grp is not None else 0,
        len(b_grp.rows) if b_grp is not None else 0,
    )
    for ri in range(stage_count):
        slabel = SUPPORT_STAGE_LABELS[ri] if ri < len(SUPPORT_STAGE_LABELS) else f"Lv{ri}"
        br = base_grp.rows[ri] if (base_grp is not None and ri < len(base_grp.rows)) else None
        ar = a_grp.rows[ri] if (a_grp is not None and ri < len(a_grp.rows)) else None
        or_ = b_grp.rows[ri] if (b_grp is not None and ri < len(b_grp.rows)) else None
        for fn in fnames:
            vb = br.values.get(fn) if br is not None else None
            va = ar.values.get(fn) if ar is not None else None
            vo = or_.values.get(fn) if or_ is not None else None
            if _present_vals_differ(vb, va, vo):
                diff_fields.append({
                    "stage": ri,
                    "stage_label": slabel,
                    "field": fn,
                    "field_display": _field_label(fn, format_field_fn),
                    "is_metadata": False,
                    "base_val": copy.deepcopy(vb) if br is not None else None,
                    "a_val": copy.deepcopy(va) if ar is not None else None,
                    "b_val": copy.deepcopy(vo) if or_ is not None else None,
                })
        bm = row_effective_meta(br, is_grouped=True) if br is not None else None
        am = row_effective_meta(ar, is_grouped=True) if ar is not None else None
        om = row_effective_meta(or_, is_grouped=True) if or_ is not None else None
        for mk in GROUP_ROW_EFFECTIVE_META_KEYS:
            mb = bm[mk] if bm is not None else None
            ma_ = am[mk] if am is not None else None
            mo = om[mk] if om is not None else None
            if _present_vals_differ(mb, ma_, mo):
                diff_fields.append({
                    "stage": ri,
                    "stage_label": slabel,
                    "field": mk,
                    "field_display": _META_LABELS.get(mk, f"元数据: {mk}"),
                    "is_metadata": True,
                    "base_val": mb,
                    "a_val": ma_,
                    "b_val": mo,
                })

    def _grp_summary(side_prefix: str, grp: gb.Group | None, val_key: str, absent_lbl: str) -> str:
        if grp is None:
            return absent_lbl
        if diff_fields:
            parts = []
            for df in diff_fields[:3]:
                st_p = f"Lv{df['stage']}." if df["stage"] is not None else ""
                parts.append(f"{st_p}{df['field']}={format_typed_value_compact(df[val_key], 14)}")
            more = f" (+{len(diff_fields) - 3}项)" if len(diff_fields) > 3 else ""
            return f"{side_prefix}({len(grp.rows)}阶段)：{', '.join(parts)}{more}"
        return f"{side_prefix}：{group_name} ({len(grp.rows)}阶段)"

    if subtype == "same_key_diff_add":
        base_disp = BIN_ABSENT_VANILLA_DISPLAY
        a_disp = _grp_summary("新增", a_grp, "a_val", BIN_DELETED_DISPLAY)
        b_disp = _grp_summary("新增", b_grp, "b_val", BIN_DELETED_DISPLAY)
    elif subtype == "del_a_mod_b":
        base_disp = _grp_summary("原版", base_grp, "base_val", BIN_ABSENT_VANILLA_DISPLAY)
        a_disp = BIN_DELETED_DISPLAY
        b_disp = _grp_summary("修改", b_grp, "b_val", BIN_DELETED_DISPLAY)
    else:  # mod_a_del_b
        base_disp = _grp_summary("原版", base_grp, "base_val", BIN_ABSENT_VANILLA_DISPLAY)
        a_disp = _grp_summary("修改", a_grp, "a_val", BIN_DELETED_DISPLAY)
        b_disp = BIN_DELETED_DISPLAY

    struct_meta: dict[str, Any] = {
        "object_kind": "group",
        "conflict_subtype": subtype,
        "conflict_type_label": conflict_subtype_label("group", subtype),
        "rel_path": rel_path,
        "table": table_name,
        "group": group_name,
        "raw_key": group_name,
        "base_state": base_state,
        "a_state": a_state,
        "b_state": b_state,
        "drop_base_label": BIN_DROP_ADDED_GROUP_DISPLAY,
        "field_types": [(f.unique_name, f.ftype) for f in fields],
        "diff_fields": diff_fields,
        "base_snapshot": snapshot_group(base_grp, fields) if base_grp is not None else None,
        "a_snapshot": snapshot_group(a_grp, fields) if a_grp is not None else None,
        "b_snapshot": snapshot_group(b_grp, fields) if b_grp is not None else None,
    }
    return struct_meta, base_disp, a_disp, b_disp


def summarize_auto_row_for_display(row: gb.Row, fields: list[gb.FieldDef], *, prefix: str) -> str:
    """Create a meaningful per-record summary (never collapsing distinct rows to '新增 1 行')."""
    highlights: list[str] = []
    for fn in ("威力", "耐久", "HP", "力", "通し番号", "支援効果", "名前"):
        if fn in row.values and row.values[fn] not in ("", None, []):
            highlights.append(f"{fn}={format_typed_value_compact(row.values[fn], 16)}")
            if len(highlights) >= 2:
                break
    if highlights:
        return f"{prefix} {row.key} ({', '.join(highlights)})"
    return f"{prefix} {row.key}"


def summarize_auto_group_for_display(grp: gb.Group, *, prefix: str) -> str:
    return f"{prefix} {grp.name} ({len(grp.rows)}阶段)"


# ---------------------------------------------------------------------------
# UI-Ready Structured Result & Detail Formatters (Zero Tk Dependency)
# ---------------------------------------------------------------------------

def effective_struct_result_and_status(
    struct_meta: dict[str, Any],
    choice: str | None,
    *,
    a_val: Any,
    b_val: Any,
    base_val: Any,
) -> tuple[str, str, str]:
    """Compute `(result_text, status_text, tag)` strictly from structured `struct_meta`."""
    obj_kind = str(struct_meta.get("object_kind") or "row")
    raw_key = str(struct_meta.get("raw_key") or "")
    base_state = str(struct_meta.get("base_state") or "present")
    a_state = str(struct_meta.get("a_state") or "present")
    b_state = str(struct_meta.get("b_state") or "present")
    type_lbl = str(struct_meta.get("conflict_type_label") or "结构冲突")
    del_noun = "分组" if obj_kind == "group" else "记录"

    if choice == CHOICE_A:
        if a_state == "deleted":
            return f"删除{del_noun}：{raw_key}", "已选 A（删除）", "resolved"
        return format_typed_value_compact(a_val, 44), "已选 A", "resolved"
    if choice == CHOICE_B:
        if b_state == "deleted":
            return f"删除{del_noun}：{raw_key}", "已选 B（删除）", "resolved"
        return format_typed_value_compact(b_val, 44), "已选 B", "resolved"
    if choice == CHOICE_BASE:
        if base_state == "absent":
            drop_lbl = str(
                struct_meta.get("drop_base_label")
                or (BIN_DROP_ADDED_GROUP_DISPLAY if obj_kind == "group" else BIN_DROP_ADDED_ROW_DISPLAY)
            )
            return drop_lbl, "已恢复原版", "resolved"
        return f"保留原版{del_noun}：{raw_key}", "已恢复原版", "resolved"
    return "（待选择）", f"待解决：{type_lbl}", "conflict"


def format_struct_detail(
    *,
    rel_path: str,
    table: str,
    group: str,
    row_display: str,
    field_display: str,
    struct_meta: dict[str, Any],
    choice: str | None,
    a_val: Any,
    b_val: Any,
    base_val: Any,
    reason: str = "",
    include_full_snapshot: bool = False,
) -> str:
    """Format rich detail or full-value dialog text for a BIN structural conflict."""
    res_txt, status_txt, _tag = effective_struct_result_and_status(
        struct_meta, choice, a_val=a_val, b_val=b_val, base_val=base_val
    )
    obj_kind = str(struct_meta.get("object_kind") or "row")
    subtype = str(struct_meta.get("conflict_subtype") or "")
    type_lbl = str(struct_meta.get("conflict_type_label") or "结构冲突")
    raw_key = str(struct_meta.get("raw_key") or "")
    base_state = str(struct_meta.get("base_state") or "present")
    a_state = str(struct_meta.get("a_state") or "present")
    b_state = str(struct_meta.get("b_state") or "present")
    diff_fields = list(struct_meta.get("diff_fields") or [])
    noun = "分组" if obj_kind == "group" else "记录"

    lines = [
        f"文件：{rel_path}    状态：{status_txt}    冲突类型：{type_lbl}",
        f"定位：表={table or '—'}  |  分组={group or '—'}  |  对象={row_display or raw_key}  |  字段={field_display}",
        f"三方状态：原版={'原版不存在' if base_state == 'absent' else '原版存在'}  |  "
        f"Mod A={'已删除' if a_state == 'deleted' else '存在'}  |  "
        f"Mod B={'已删除' if b_state == 'deleted' else '存在'}",
        f"当前结果：{res_txt}",
    ]

    # Choice impact preview (before and after choosing)
    lines.append("")
    lines.append("【选择影响预览】")
    if subtype == "same_key_diff_add":
        lines.append(f"  • 采用 A：写入 Mod A 的完整新增{noun}「{raw_key}」，舍弃 Mod B 在上述差异项中的值。")
        lines.append(f"  • 采用 B：写入 Mod B 的完整新增{noun}「{raw_key}」，舍弃 Mod A 在上述差异项中的值。")
        lines.append(f"  • 恢复原版：{struct_meta.get('drop_base_label')}（原版不存在「{raw_key}」，双方新增均不保留）。")
    elif subtype == "del_a_mod_b":
        lines.append(f"  • 采用 A：删除原版{noun}「{raw_key}」，舍弃 Mod B 对该{noun}的全部修改（仍须通过引用完整性校验）。")
        lines.append(f"  • 采用 B：保留 Mod B 修改后的完整{noun}「{raw_key}」，放弃 Mod A 的删除操作。")
        lines.append(f"  • 恢复原版：恢复未修改的完整原版{noun}「{raw_key}」，舍弃 A 的删除与 B 的修改。")
    elif subtype == "mod_a_del_b":
        lines.append(f"  • 采用 A：保留 Mod A 修改后的完整{noun}「{raw_key}」，放弃 Mod B 的删除操作。")
        lines.append(f"  • 采用 B：删除原版{noun}「{raw_key}」，舍弃 Mod A 对该{noun}的全部修改（仍须通过引用完整性校验）。")
        lines.append(f"  • 恢复原版：恢复未修改的完整原版{noun}「{raw_key}」，舍弃 A 的修改与 B 的删除。")

    # Differing fields first (grouped by stage for groups)
    lines.append("")
    lines.append(f"【差异字段与有效元数据（共 {len(diff_fields)} 项）】")
    if not diff_fields:
        lines.append("  （无字段或有效元数据差异）")
    elif obj_kind == "group":
        by_stage: dict[int | None, list[dict[str, Any]]] = collections.defaultdict(list)
        for df in diff_fields:
            by_stage[df.get("stage")].append(df)
        for st_key in sorted(by_stage, key=lambda x: (-1 if x is None else x)):
            st_items = by_stage[st_key]
            hdr = "分组头元数据" if st_key is None else f"阶段 Lv{st_key} ({st_items[0].get('stage_label', '')})"
            lines.append(f"  [{hdr}]")
            for df in st_items:
                vb_s = BIN_ABSENT_VANILLA_DISPLAY if base_state == "absent" else format_typed_value(df.get("base_val"))
                va_s = BIN_DELETED_DISPLAY if a_state == "deleted" else format_typed_value(df.get("a_val"))
                vo_s = BIN_DELETED_DISPLAY if b_state == "deleted" else format_typed_value(df.get("b_val"))
                lines.append(f"    - {df['field_display']}: 原版={vb_s}  |  Mod A={va_s}  |  Mod B={vo_s}")
    else:
        for df in diff_fields:
            vb_s = BIN_ABSENT_VANILLA_DISPLAY if base_state == "absent" else format_typed_value(df.get("base_val"))
            va_s = BIN_DELETED_DISPLAY if a_state == "deleted" else format_typed_value(df.get("a_val"))
            vo_s = BIN_DELETED_DISPLAY if b_state == "deleted" else format_typed_value(df.get("b_val"))
            lines.append(f"  - {df['field_display']}: 原版={vb_s}  |  Mod A={va_s}  |  Mod B={vo_s}")

    if reason:
        lines.append("")
        lines.append(f"说明/原因：{reason}")

    if not include_full_snapshot:
        lines.append("")
        lines.append("提示：点击右上角「弹出查看完整值…」或双击本行可查看完整字段、数组与有效元数据。")
        return "\n".join(lines)

    # Full snapshot section for full-value dialog
    lines.append("")
    lines.append("==================== 完整记录与有效元数据 ====================")
    for side_lbl, snap_key, absent_desc in (
        ("原版", "base_snapshot", BIN_ABSENT_VANILLA_DISPLAY),
        ("Mod A", "a_snapshot", BIN_DELETED_DISPLAY),
        ("Mod B", "b_snapshot", BIN_DELETED_DISPLAY),
    ):
        snap = struct_meta.get(snap_key)
        lines.append("")
        lines.append(f"【{side_lbl}】")
        if snap is None:
            lines.append(f"  {absent_desc}")
            continue
        meta = snap.get("metadata") or {}
        meta_s = ", ".join(f"{k}={format_typed_value(v)}" for k, v in meta.items())
        lines.append(f"  元数据：{meta_s}")
        if obj_kind == "group":
            for st in snap.get("stages") or []:
                r_snap = st.get("row") or {}
                r_meta = r_snap.get("metadata") or {}
                rm_s = ", ".join(f"{k}={format_typed_value(v)}" for k, v in r_meta.items())
                lines.append(f"  --- 阶段 Lv{st.get('stage')} ({st.get('stage_label')}) ---")
                lines.append(f"    行元数据：{rm_s}")
                for fn, fv in (r_snap.get("values") or {}).items():
                    lines.append(f"    {fn} = {format_typed_value(fv)}")
        else:
            for fn, fv in (snap.get("values") or {}).items():
                lines.append(f"  {fn} = {format_typed_value(fv)}")

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Deterministic Anchor-Based Topological Ordering (A/B Swap-Invariant)
# ---------------------------------------------------------------------------

def plan_key_order(
    base_keys: list[str],
    a_keys: list[str],
    b_keys: list[str],
    kept_base_keys: set[str],
    insert_sources: dict[str, str],
    *,
    pinned_first: str | None = None,
) -> tuple[list[str] | None, str | None]:
    """Compute a deterministic, A/B-naming-independent key order via Kahn topological sort.

    `insert_sources` maps each kept inserted key (not in `base_keys`) to:
    - `"A"`: use Mod A's adjacent anchors & relative insert order
    - `"B"`: use Mod B's adjacent anchors & relative insert order
    - `"BOTH"`: identical addition on both sides -> both sides' anchors must agree

    Returns `(ordered_keys, None)` on success, or `(None, error_reason)` if ordering
    constraints are contradictory / unresolvable.
    """
    base_pos = {k: i for i, k in enumerate(base_keys)}

    # Guard against reordering of vanilla keys relative to base
    for side_lbl, skeys in (("Mod A", a_keys), ("Mod B", b_keys)):
        prev_p = -1
        for k in skeys:
            bp = base_pos.get(k)
            if bp is not None:
                if bp < prev_p:
                    return None, f"{side_lbl} 改变了原版条目的相对顺序（在 {k} 处发生乱序），存在不可消解的顺序约束"
                prev_p = bp

    if pinned_first is not None:
        for side_lbl, skeys in (("原版", base_keys), ("Mod A", a_keys), ("Mod B", b_keys)):
            if not skeys or skeys[0] != pinned_first:
                return None, f"{side_lbl} 的空占位分组「{pinned_first}」未位于首位，已阻断保护"

    nodes: list[str] = [k for k in base_keys if k in kept_base_keys] + sorted(insert_sources.keys())
    node_set = set(nodes)
    adj: dict[str, set[str]] = {k: set() for k in nodes}
    in_deg: dict[str, int] = {k: 0 for k in nodes}

    def _add_edge(u: str, v: str) -> None:
        if u == v or u not in node_set or v not in node_set:
            return
        if v not in adj[u]:
            adj[u].add(v)
            in_deg[v] += 1

    # 1. Preserve relative order of all surviving base keys
    kept_base_seq = [k for k in base_keys if k in kept_base_keys]
    for i in range(len(kept_base_seq) - 1):
        _add_edge(kept_base_seq[i], kept_base_seq[i + 1])

    # 2. Enforce each side's active anchors & insert order
    for side_tag, skeys in (("A", a_keys), ("B", b_keys)):
        active_s = [
            k
            for k in skeys
            if (k in kept_base_keys) or (insert_sources.get(k) in (side_tag, "BOTH"))
        ]
        for i in range(len(active_s) - 1):
            _add_edge(active_s[i], active_s[i + 1])

    # 3. Kahn's topological sort with deterministic, A/B-independent priority:
    #    - Base rows before inserted rows only when unconstrained by edges
    #    - Among unconstrained inserted rows in the same gap, break ties by raw key string
    heap: list[tuple[int, int, str]] = []
    for k in nodes:
        if in_deg[k] == 0:
            prio = (0, base_pos[k], "") if k in kept_base_keys else (1, 0, k)
            heapq.heappush(heap, prio)

    ordered: list[str] = []
    while heap:
        is_ins, b_idx, raw_k = heapq.heappop(heap)
        cur = base_keys[b_idx] if is_ins == 0 else raw_k
        ordered.append(cur)
        for nxt in adj[cur]:
            in_deg[nxt] -= 1
            if in_deg[nxt] == 0:
                prio = (0, base_pos[nxt], "") if nxt in kept_base_keys else (1, 0, nxt)
                heapq.heappush(heap, prio)

    if len(ordered) != len(nodes):
        stuck = sorted(k for k in nodes if in_deg[k] > 0)
        sample = "、".join(stuck[:5])
        return None, f"存在不可消解的插入顺序约束（冲突键：{sample}）"

    if pinned_first is not None and (not ordered or ordered[0] != pinned_first):
        return None, f"无法将空占位分组「{pinned_first}」保持在首位，存在顺序冲突"

    return ordered, None


# ---------------------------------------------------------------------------
# Three-Way Structural Table Mergers (Flat Rows & Support Effect Groups)
# ---------------------------------------------------------------------------

def merge_structural_flat_table(
    rel_path: str,
    base_tbl: gb.Table,
    a_tbl: gb.Table,
    b_tbl: gb.Table,
    conflicts: list[dict[str, Any]],
    *,
    conflict_resolver: Callable[[dict[str, Any]], str | None] | None = None,
    events: list[dict[str, Any]] | None = None,
    format_field_fn: Callable[[str], str] | None = None,
    a_file_present: bool = True,
    b_file_present: bool = True,
    pre_blocked_keys: dict[str, str] | None = None,
    absent_keys_out: set[str] | None = None,
) -> list[gb.Row]:
    """Three-way structural + field merge for a scoped uniquely-keyed flat (`kind == 1`) table.

    Pre-checks uniqueness on all three sides before building any index, plans each key
    once before emitting events/conflicts, preserves effective metadata, and places
    insertions using deterministic Kahn anchor sorting.
    """
    tname = base_tbl.name
    fields = base_tbl.fields
    pre_blocked = pre_blocked_keys or {}

    # 1. Exact schema check
    if table_schema_exact_sig(a_tbl) != table_schema_exact_sig(base_tbl) or table_schema_exact_sig(b_tbl) != table_schema_exact_sig(base_tbl):
        conflicts.append({
            "table": tname,
            "group": "",
            "row": tname,
            "resolvable": False,
            "reason": f"表 {tname} 的字段定义或版本与原版基线不兼容，无法执行结构合并",
        })
        return [copy.deepcopy(r) for r in a_tbl.rows]

    # 2. Pre-index uniqueness, anonymous/`>` check, and serializability check across all 3 sides
    pre_err = False
    for side_lbl, tbl_side in (("原版", base_tbl), ("Mod A", a_tbl), ("Mod B", b_tbl)):
        seen: dict[str, int] = collections.Counter()
        for idx, r in enumerate(tbl_side.rows):
            if not r.key or r.key == ">":
                conflicts.append({
                    "table": tname,
                    "group": "",
                    "row": r.key or f"#{idx}",
                    "resolvable": False,
                    "reason": f"{side_lbl} 的 {tname} 表第 {idx} 行存在匿名或占位键 {r.key!r}，无法升级为结构选择",
                })
                pre_err = True
                continue
            seen[r.key] += 1
            m_err = validate_row_meta_serializable(r, is_grouped=False)
            if m_err:
                conflicts.append({
                    "table": tname,
                    "group": "",
                    "row": r.key,
                    "resolvable": False,
                    "reason": f"{side_lbl} 的 {tname}/{r.key} 存在无法保真序列化的数据：{m_err}",
                })
                pre_err = True
        for k, cnt in sorted(seen.items()):
            if cnt > 1:
                conflicts.append({
                    "table": tname,
                    "group": "",
                    "row": k,
                    "resolvable": False,
                    "reason": f"{side_lbl} 的 {tname} 表存在重复原始键 {k!r}（出现 {cnt} 次），禁止覆盖或升级为结构选择",
                })
                pre_err = True
    if pre_err:
        return [copy.deepcopy(r) for r in a_tbl.rows]

    base_keys = [r.key for r in base_tbl.rows]
    a_keys = [r.key for r in a_tbl.rows]
    b_keys = [r.key for r in b_tbl.rows]
    base_map = {r.key: r for r in base_tbl.rows}
    a_map = {r.key: r for r in a_tbl.rows}
    b_map = {r.key: r for r in b_tbl.rows}

    all_keys_ordered = list(dict.fromkeys([*base_keys, *a_keys, *b_keys]))
    kept_base_keys: set[str] = set()
    insert_sources: dict[str, str] = {}
    chosen_rows: dict[str, gb.Row] = {}
    absent_keys: set[str] = set()

    for k in all_keys_ordered:
        br = base_map.get(k)
        ar = a_map.get(k)
        or_ = b_map.get(k)

        # Case 1: Not in base (newly added)
        if br is None:
            if ar is not None and or_ is None:
                chosen_rows[k] = copy.deepcopy(ar)
                insert_sources[k] = "A"
                if events is not None:
                    events.append({
                        "table": tname,
                        "group": "",
                        "row": k,
                        "row_id": f"key:{k}",
                        "field": "",
                        "field_display": BIN_FIELD_ROW_DISPLAY,
                        "base": BIN_ABSENT_VANILLA_DISPLAY,
                        "incoming": summarize_auto_row_for_display(ar, fields, prefix="新增"),
                        "ours": BIN_INHERIT_VANILLA_DISPLAY if not b_file_present else "（未新增）",
                        "result": summarize_auto_row_for_display(ar, fields, prefix="保留"),
                        "status": "row_add_a",
                        "base_absent": True,
                    })
                continue
            if or_ is not None and ar is None:
                chosen_rows[k] = copy.deepcopy(or_)
                insert_sources[k] = "B"
                if events is not None:
                    events.append({
                        "table": tname,
                        "group": "",
                        "row": k,
                        "row_id": f"key:{k}",
                        "field": "",
                        "field_display": BIN_FIELD_ROW_DISPLAY,
                        "base": BIN_ABSENT_VANILLA_DISPLAY,
                        "incoming": BIN_INHERIT_VANILLA_DISPLAY if not a_file_present else "（未新增）",
                        "ours": summarize_auto_row_for_display(or_, fields, prefix="新增"),
                        "result": summarize_auto_row_for_display(or_, fields, prefix="保留"),
                        "status": "row_add_b",
                        "base_absent": True,
                    })
                continue
            assert ar is not None and or_ is not None
            if row_equal_exact(ar, or_, fields, is_grouped=False):
                chosen_rows[k] = copy.deepcopy(ar)
                insert_sources[k] = "BOTH"
                if events is not None:
                    events.append({
                        "table": tname,
                        "group": "",
                        "row": k,
                        "row_id": f"key:{k}",
                        "field": "",
                        "field_display": BIN_FIELD_ROW_DISPLAY,
                        "base": BIN_ABSENT_VANILLA_DISPLAY,
                        "incoming": summarize_auto_row_for_display(ar, fields, prefix="新增"),
                        "ours": summarize_auto_row_for_display(or_, fields, prefix="新增"),
                        "result": summarize_auto_row_for_display(ar, fields, prefix="保留"),
                        "status": "row_add_same",
                        "base_absent": True,
                    })
                continue

            # Same key added by both with different contents
            if is_placeholder_row_key(rel_path, tname, k):
                conflicts.append({
                    "table": tname,
                    "group": "",
                    "row": k,
                    "resolvable": False,
                    "reason": f"占位键 {k!r} 不允许升级为结构冲突选择",
                })
                continue
            if k in pre_blocked:
                conflicts.append({
                    "table": tname,
                    "group": "",
                    "row": k,
                    "resolvable": False,
                    "reason": pre_blocked[k],
                })
                continue

            cid = make_struct_conflict_id(rel_path, tname, "", "row", k)
            smeta, b_disp, a_disp, o_disp = build_row_struct_meta(
                rel_path=rel_path,
                table_name=tname,
                raw_key=k,
                subtype="same_key_diff_add",
                fields=fields,
                base_row=None,
                a_row=ar,
                b_row=or_,
                format_field_fn=format_field_fn,
            )
            cdict = {
                "conflict_kind": "bin_struct",
                "object_kind": "row",
                "conflict_subtype": "same_key_diff_add",
                "conflict_id": cid,
                "rel_path": rel_path,
                "table": tname,
                "group": "",
                "row": k,
                "row_id": f"struct_row:{k}",
                "field": "",
                "field_display": BIN_FIELD_ROW_DISPLAY,
                "base": b_disp,
                "incoming": a_disp,
                "ours": o_disp,
                "base_absent": True,
                "resolvable": True,
                "struct_meta": smeta,
                "reason": f"Mod A 与 Mod B 均新增了键 {k} 但内容或元数据不同，请选择采用 A、采用 B 或恢复原版（不保留新增记录）",
            }
            if conflict_resolver is not None:
                ch = conflict_resolver(cdict)
                if ch == CHOICE_A:
                    chosen_rows[k] = copy.deepcopy(ar)
                    insert_sources[k] = "A"
                elif ch == CHOICE_B:
                    chosen_rows[k] = copy.deepcopy(or_)
                    insert_sources[k] = "B"
                elif ch == CHOICE_BASE:
                    absent_keys.add(k)
                else:
                    conflicts.append(cdict)
            else:
                conflicts.append(cdict)
            continue

        # Case 2: In base, deleted in both
        if ar is None and or_ is None:
            if is_placeholder_row_key(rel_path, tname, k):
                conflicts.append({
                    "table": tname,
                    "group": "",
                    "row": k,
                    "resolvable": False,
                    "reason": f"原版占位键 {k!r} 被删除，禁止移除占位记录",
                })
                continue
            absent_keys.add(k)
            if events is not None:
                events.append({
                    "table": tname,
                    "group": "",
                    "row": k,
                    "row_id": f"key:{k}",
                    "field": "",
                    "field_display": BIN_FIELD_ROW_DISPLAY,
                    "base": summarize_auto_row_for_display(br, fields, prefix="原版"),
                    "incoming": BIN_DELETED_DISPLAY,
                    "ours": BIN_DELETED_DISPLAY,
                    "result": f"删除记录：{k}",
                    "status": "row_del_same",
                })
            continue

        # Case 3: In base, deleted in A, present in B
        if ar is None and or_ is not None:
            if is_placeholder_row_key(rel_path, tname, k):
                conflicts.append({
                    "table": tname,
                    "group": "",
                    "row": k,
                    "resolvable": False,
                    "reason": f"Mod A 删除了原版占位键 {k!r}，禁止移除占位记录",
                })
                continue
            if row_equal_exact(br, or_, fields, is_grouped=False):
                absent_keys.add(k)
                if events is not None:
                    events.append({
                        "table": tname,
                        "group": "",
                        "row": k,
                        "row_id": f"key:{k}",
                        "field": "",
                        "field_display": BIN_FIELD_ROW_DISPLAY,
                        "base": summarize_auto_row_for_display(br, fields, prefix="原版"),
                        "incoming": BIN_DELETED_DISPLAY,
                        "ours": BIN_INHERIT_VANILLA_DISPLAY if not b_file_present else "未改动",
                        "result": f"删除记录：{k}",
                        "status": "row_del_a",
                    })
                continue

            if k in pre_blocked:
                conflicts.append({
                    "table": tname,
                    "group": "",
                    "row": k,
                    "resolvable": False,
                    "reason": pre_blocked[k],
                })
                continue

            cid = make_struct_conflict_id(rel_path, tname, "", "row", k)
            smeta, b_disp, a_disp, o_disp = build_row_struct_meta(
                rel_path=rel_path,
                table_name=tname,
                raw_key=k,
                subtype="del_a_mod_b",
                fields=fields,
                base_row=br,
                a_row=None,
                b_row=or_,
                format_field_fn=format_field_fn,
            )
            cdict = {
                "conflict_kind": "bin_struct",
                "object_kind": "row",
                "conflict_subtype": "del_a_mod_b",
                "conflict_id": cid,
                "rel_path": rel_path,
                "table": tname,
                "group": "",
                "row": k,
                "row_id": f"struct_row:{k}",
                "field": "",
                "field_display": BIN_FIELD_ROW_DISPLAY,
                "base": b_disp,
                "incoming": a_disp,
                "ours": o_disp,
                "base_absent": False,
                "resolvable": True,
                "struct_meta": smeta,
                "reason": f"Mod A 删除了原版记录 {k}，而 Mod B 修改了该记录，请选择采用 A（删除）、采用 B（保留修改）或恢复原版",
            }
            if conflict_resolver is not None:
                ch = conflict_resolver(cdict)
                if ch == CHOICE_A:
                    absent_keys.add(k)
                elif ch == CHOICE_B:
                    kept_base_keys.add(k)
                    chosen_rows[k] = copy.deepcopy(or_)
                elif ch == CHOICE_BASE:
                    kept_base_keys.add(k)
                    chosen_rows[k] = copy.deepcopy(br)
                else:
                    conflicts.append(cdict)
            else:
                conflicts.append(cdict)
            continue

        # Case 4: In base, present in A, deleted in B
        if ar is not None and or_ is None:
            if is_placeholder_row_key(rel_path, tname, k):
                conflicts.append({
                    "table": tname,
                    "group": "",
                    "row": k,
                    "resolvable": False,
                    "reason": f"Mod B 删除了原版占位键 {k!r}，禁止移除占位记录",
                })
                continue
            if row_equal_exact(br, ar, fields, is_grouped=False):
                absent_keys.add(k)
                if events is not None:
                    events.append({
                        "table": tname,
                        "group": "",
                        "row": k,
                        "row_id": f"key:{k}",
                        "field": "",
                        "field_display": BIN_FIELD_ROW_DISPLAY,
                        "base": summarize_auto_row_for_display(br, fields, prefix="原版"),
                        "incoming": BIN_INHERIT_VANILLA_DISPLAY if not a_file_present else "未改动",
                        "ours": BIN_DELETED_DISPLAY,
                        "result": f"删除记录：{k}",
                        "status": "row_del_b",
                    })
                continue

            if k in pre_blocked:
                conflicts.append({
                    "table": tname,
                    "group": "",
                    "row": k,
                    "resolvable": False,
                    "reason": pre_blocked[k],
                })
                continue

            cid = make_struct_conflict_id(rel_path, tname, "", "row", k)
            smeta, b_disp, a_disp, o_disp = build_row_struct_meta(
                rel_path=rel_path,
                table_name=tname,
                raw_key=k,
                subtype="mod_a_del_b",
                fields=fields,
                base_row=br,
                a_row=ar,
                b_row=None,
                format_field_fn=format_field_fn,
            )
            cdict = {
                "conflict_kind": "bin_struct",
                "object_kind": "row",
                "conflict_subtype": "mod_a_del_b",
                "conflict_id": cid,
                "rel_path": rel_path,
                "table": tname,
                "group": "",
                "row": k,
                "row_id": f"struct_row:{k}",
                "field": "",
                "field_display": BIN_FIELD_ROW_DISPLAY,
                "base": b_disp,
                "incoming": a_disp,
                "ours": o_disp,
                "base_absent": False,
                "resolvable": True,
                "struct_meta": smeta,
                "reason": f"Mod A 修改了原版记录 {k}，而 Mod B 删除了该记录，请选择采用 A（保留修改）、采用 B（删除）或恢复原版",
            }
            if conflict_resolver is not None:
                ch = conflict_resolver(cdict)
                if ch == CHOICE_A:
                    kept_base_keys.add(k)
                    chosen_rows[k] = copy.deepcopy(ar)
                elif ch == CHOICE_B:
                    absent_keys.add(k)
                elif ch == CHOICE_BASE:
                    kept_base_keys.add(k)
                    chosen_rows[k] = copy.deepcopy(br)
                else:
                    conflicts.append(cdict)
            else:
                conflicts.append(cdict)
            continue

        # Case 5: Present in all three -> exact field-level 3-way merge + effective metadata 3-way merge
        assert br is not None and ar is not None and or_ is not None
        kept_base_keys.add(k)
        merged = copy.deepcopy(br)
        row_id = f"key:{k}"

        # Effective row metadata 3-way merge
        bm = row_effective_meta(br, is_grouped=False)
        am = row_effective_meta(ar, is_grouped=False)
        om = row_effective_meta(or_, is_grouped=False)
        for mk in ROW_EFFECTIVE_META_KEYS:
            vb_m, va_m, vo_m = bm[mk], am[mk], om[mk]
            if va_m == vb_m and vo_m == vb_m:
                continue
            if vo_m == vb_m:
                setattr(merged, mk, va_m)
                if events is not None:
                    events.append({
                        "table": tname,
                        "group": "",
                        "row": k,
                        "row_id": row_id,
                        "field": mk,
                        "field_display": _META_LABELS.get(mk, mk),
                        "base": vb_m,
                        "incoming": va_m,
                        "ours": vo_m,
                        "result": va_m,
                        "status": "auto_a",
                    })
            elif va_m == vb_m:
                setattr(merged, mk, vo_m)
                if events is not None:
                    events.append({
                        "table": tname,
                        "group": "",
                        "row": k,
                        "row_id": row_id,
                        "field": mk,
                        "field_display": _META_LABELS.get(mk, mk),
                        "base": vb_m,
                        "incoming": va_m,
                        "ours": vo_m,
                        "result": vo_m,
                        "status": "auto_b",
                    })
            elif va_m == vo_m:
                setattr(merged, mk, va_m)
                if events is not None:
                    events.append({
                        "table": tname,
                        "group": "",
                        "row": k,
                        "row_id": row_id,
                        "field": mk,
                        "field_display": _META_LABELS.get(mk, mk),
                        "base": vb_m,
                        "incoming": va_m,
                        "ours": vo_m,
                        "result": va_m,
                        "status": "auto_same",
                    })
            else:
                conflicts.append({
                    "table": tname,
                    "group": "",
                    "row": k,
                    "row_id": row_id,
                    "field": mk,
                    "base": vb_m,
                    "incoming": va_m,
                    "ours": vo_m,
                    "resolvable": False,
                    "reason": f"记录 {k} 的有效元数据 {mk} 在 A ({va_m!r}) 与 B ({vo_m!r}) 中同时被修改为不同值，无法按普通字段保真合并",
                })

        # Exact field-level 3-way merge
        fnames = list(dict.fromkeys([*(f.unique_name for f in fields), *br.values.keys()]))
        for fname in fnames:
            raw_bv = br.values.get(fname)
            raw_iv = ar.values.get(fname)
            raw_ov = or_.values.get(fname)
            a_eq_b = values_equal_exact(raw_iv, raw_bv)
            o_eq_b = values_equal_exact(raw_ov, raw_bv)
            if a_eq_b and o_eq_b:
                continue
            if o_eq_b:
                merged.values[fname] = copy.deepcopy(raw_iv)
                if events is not None:
                    events.append({
                        "table": tname,
                        "group": "",
                        "row": k,
                        "row_id": row_id,
                        "field": fname,
                        "base": raw_bv,
                        "incoming": raw_iv,
                        "ours": raw_ov,
                        "result": raw_iv,
                        "status": "auto_a",
                    })
            elif a_eq_b:
                merged.values[fname] = copy.deepcopy(raw_ov)
                if events is not None:
                    events.append({
                        "table": tname,
                        "group": "",
                        "row": k,
                        "row_id": row_id,
                        "field": fname,
                        "base": raw_bv,
                        "incoming": raw_iv,
                        "ours": raw_ov,
                        "result": raw_ov,
                        "status": "auto_b",
                    })
            elif values_equal_exact(raw_iv, raw_ov):
                merged.values[fname] = copy.deepcopy(raw_iv)
                if events is not None:
                    events.append({
                        "table": tname,
                        "group": "",
                        "row": k,
                        "row_id": row_id,
                        "field": fname,
                        "base": raw_bv,
                        "incoming": raw_iv,
                        "ours": raw_ov,
                        "result": raw_iv,
                        "status": "auto_same",
                    })
            else:
                ft_map = {f.unique_name: f.ftype for f in fields}
                cdict = {
                    "table": tname,
                    "group": "",
                    "row": k,
                    "row_id": row_id,
                    "field": fname,
                    "field_type": ft_map.get(fname, ""),
                    "identity_anchor": {"kind": "key", "reliable": True},
                    "base": raw_bv,
                    "incoming": raw_iv,
                    "ours": raw_ov,
                    "resolvable": True,
                    "reason": "both mods modified same field differently",
                }
                if conflict_resolver is not None:
                    ch = conflict_resolver(cdict)
                    if ch == CHOICE_A:
                        merged.values[fname] = copy.deepcopy(raw_iv)
                    elif ch == CHOICE_B:
                        merged.values[fname] = copy.deepcopy(raw_ov)
                    elif ch == CHOICE_BASE:
                        merged.values[fname] = copy.deepcopy(raw_bv)
                    else:
                        conflicts.append(cdict)
                else:
                    conflicts.append(cdict)

        chosen_rows[k] = merged

    if absent_keys_out is not None:
        absent_keys_out.update(absent_keys)

    # 3. Deterministic anchor-based placement
    ordered_keys, order_err = plan_key_order(
        base_keys,
        a_keys,
        b_keys,
        kept_base_keys,
        insert_sources,
    )
    if order_err is not None or ordered_keys is None:
        conflicts.append({
            "table": tname,
            "group": "",
            "row": tname,
            "resolvable": False,
            "reason": order_err or f"表 {tname} 存在不可消解的行顺序约束",
        })
        return [copy.deepcopy(r) for r in a_tbl.rows]

    out_rows: list[gb.Row] = []
    for idx, k in enumerate(ordered_keys):
        r = chosen_rows[k]
        r.idx = idx
        out_rows.append(r)
    return out_rows


def merge_structural_support_table(
    rel_path: str,
    base_tbl: gb.Table,
    a_tbl: gb.Table,
    b_tbl: gb.Table,
    conflicts: list[dict[str, Any]],
    *,
    conflict_resolver: Callable[[dict[str, Any]], str | None] | None = None,
    events: list[dict[str, Any]] | None = None,
    format_field_fn: Callable[[str], str] | None = None,
    a_file_present: bool = True,
    b_file_present: bool = True,
    absent_groups_out: set[str] | None = None,
) -> list[gb.Group]:
    """Three-way structural + stage-field merge for `Job.bin::支援効果`."""
    tname = base_tbl.name
    fields = base_tbl.fields

    if table_schema_exact_sig(a_tbl) != table_schema_exact_sig(base_tbl) or table_schema_exact_sig(b_tbl) != table_schema_exact_sig(base_tbl):
        conflicts.append({
            "table": tname,
            "group": "",
            "row": tname,
            "resolvable": False,
            "reason": f"表 {tname} 的字段定义或版本与原版基线不兼容，无法执行分组结构合并",
        })
        return [copy.deepcopy(g) for g in a_tbl.groups]

    # Pre-index uniqueness, empty-group protection, and 5-stage validation across all 3 sides
    pre_err = False
    for side_lbl, tbl_side in (("原版", base_tbl), ("Mod A", a_tbl), ("Mod B", b_tbl)):
        seen: dict[str, int] = collections.Counter()
        has_empty_placeholder = False
        for gi, g in enumerate(tbl_side.groups):
            if not g.name or g.name == ">":
                conflicts.append({
                    "table": tname,
                    "group": g.name or f"#{gi}",
                    "row": g.name or f"#{gi}",
                    "resolvable": False,
                    "reason": f"{side_lbl} 的 {tname} 第 {gi} 个分组名称为空或占位符 {g.name!r}",
                })
                pre_err = True
                continue
            seen[g.name] += 1
            if g.name == SUPPORT_EMPTY_GROUP:
                has_empty_placeholder = True
                if len(g.rows) != 0:
                    conflicts.append({
                        "table": tname,
                        "group": g.name,
                        "row": g.name,
                        "resolvable": False,
                        "reason": f"{side_lbl} 的空占位分组「{SUPPORT_EMPTY_GROUP}」包含 {len(g.rows)} 行（必须为 0 行）",
                    })
                    pre_err = True
                elif gi != 0:
                    conflicts.append({
                        "table": tname,
                        "group": g.name,
                        "row": g.name,
                        "resolvable": False,
                        "reason": f"{side_lbl} 的空占位分组「{SUPPORT_EMPTY_GROUP}」未位于首位",
                    })
                    pre_err = True
            else:
                if len(g.rows) != SUPPORT_STAGE_COUNT:
                    conflicts.append({
                        "table": tname,
                        "group": g.name,
                        "row": g.name,
                        "resolvable": False,
                        "reason": f"{side_lbl} 的支援效果分组「{g.name}」阶段行数非法（应为 {SUPPORT_STAGE_COUNT} 行，实际 {len(g.rows)} 行）",
                    })
                    pre_err = True
                for ri, sr in enumerate(g.rows):
                    m_err = validate_row_meta_serializable(sr, is_grouped=True)
                    if m_err:
                        conflicts.append({
                            "table": tname,
                            "group": g.name,
                            "row": f"{g.name}[Lv{ri}]",
                            "resolvable": False,
                            "reason": f"{side_lbl} 的 {tname}/{g.name}[Lv{ri}] 数据无法保真序列化：{m_err}",
                        })
                        pre_err = True
            for fld, hi in (("sub_flag", 0xFFFF), ("excel_row", 0xFFFF), ("extra_q3", 0xFFFFFFFFFFFFFFFF)):
                v = getattr(g, fld)
                if isinstance(v, bool) or not isinstance(v, int) or v < 0 or v > hi:
                    conflicts.append({
                        "table": tname,
                        "group": g.name,
                        "row": g.name,
                        "resolvable": False,
                        "reason": f"{side_lbl} 的分组「{g.name}」元数据 {fld}={v!r} 超出范围",
                    })
                    pre_err = True
        if not has_empty_placeholder:
            conflicts.append({
                "table": tname,
                "group": SUPPORT_EMPTY_GROUP,
                "row": SUPPORT_EMPTY_GROUP,
                "resolvable": False,
                "reason": f"{side_lbl} 的 {tname} 缺少空占位分组「{SUPPORT_EMPTY_GROUP}」，已阻断保护",
            })
            pre_err = True
        for gname, cnt in sorted(seen.items()):
            if cnt > 1:
                conflicts.append({
                    "table": tname,
                    "group": gname,
                    "row": gname,
                    "resolvable": False,
                    "reason": f"{side_lbl} 的 {tname} 存在重复分组名「{gname}」（出现 {cnt} 次），禁止升级为结构选择",
                })
                pre_err = True
    if pre_err:
        return [copy.deepcopy(g) for g in a_tbl.groups]

    base_names = [g.name for g in base_tbl.groups]
    a_names = [g.name for g in a_tbl.groups]
    b_names = [g.name for g in b_tbl.groups]
    base_map = {g.name: g for g in base_tbl.groups}
    a_map = {g.name: g for g in a_tbl.groups}
    b_map = {g.name: g for g in b_tbl.groups}

    all_names = list(dict.fromkeys([*base_names, *a_names, *b_names]))
    kept_base_names: set[str] = set()
    insert_sources: dict[str, str] = {}
    chosen_groups: dict[str, gb.Group] = {}
    absent_groups: set[str] = set()

    for gname in all_names:
        bg = base_map.get(gname)
        ag = a_map.get(gname)
        og = b_map.get(gname)

        # Empty placeholder protection ('無し')
        if gname == SUPPORT_EMPTY_GROUP:
            assert bg is not None and ag is not None and og is not None
            if not group_equal_exact(bg, ag, fields) or not group_equal_exact(bg, og, fields):
                conflicts.append({
                    "table": tname,
                    "group": gname,
                    "row": gname,
                    "resolvable": False,
                    "reason": f"空占位分组「{SUPPORT_EMPTY_GROUP}」元数据或内容被改动，已阻断保护",
                })
                continue
            kept_base_names.add(gname)
            chosen_groups[gname] = copy.deepcopy(bg)
            continue

        # Case 1: Newly added group
        if bg is None:
            if ag is not None and og is None:
                chosen_groups[gname] = copy.deepcopy(ag)
                insert_sources[gname] = "A"
                if events is not None:
                    events.append({
                        "table": tname,
                        "group": gname,
                        "row": gname,
                        "row_id": f"group:{gname}",
                        "field": "",
                        "field_display": BIN_FIELD_GROUP_DISPLAY,
                        "base": BIN_ABSENT_VANILLA_DISPLAY,
                        "incoming": summarize_auto_group_for_display(ag, prefix="新增"),
                        "ours": BIN_INHERIT_VANILLA_DISPLAY if not b_file_present else "（未新增）",
                        "result": summarize_auto_group_for_display(ag, prefix="保留"),
                        "status": "auto_a",
                        "base_absent": True,
                    })
                continue
            if og is not None and ag is None:
                chosen_groups[gname] = copy.deepcopy(og)
                insert_sources[gname] = "B"
                if events is not None:
                    events.append({
                        "table": tname,
                        "group": gname,
                        "row": gname,
                        "row_id": f"group:{gname}",
                        "field": "",
                        "field_display": BIN_FIELD_GROUP_DISPLAY,
                        "base": BIN_ABSENT_VANILLA_DISPLAY,
                        "incoming": BIN_INHERIT_VANILLA_DISPLAY if not a_file_present else "（未新增）",
                        "ours": summarize_auto_group_for_display(og, prefix="新增"),
                        "result": summarize_auto_group_for_display(og, prefix="保留"),
                        "status": "auto_b",
                        "base_absent": True,
                    })
                continue
            assert ag is not None and og is not None
            if group_equal_exact(ag, og, fields):
                chosen_groups[gname] = copy.deepcopy(ag)
                insert_sources[gname] = "BOTH"
                if events is not None:
                    events.append({
                        "table": tname,
                        "group": gname,
                        "row": gname,
                        "row_id": f"group:{gname}",
                        "field": "",
                        "field_display": BIN_FIELD_GROUP_DISPLAY,
                        "base": BIN_ABSENT_VANILLA_DISPLAY,
                        "incoming": summarize_auto_group_for_display(ag, prefix="新增"),
                        "ours": summarize_auto_group_for_display(og, prefix="新增"),
                        "result": summarize_auto_group_for_display(ag, prefix="保留"),
                        "status": "auto_same",
                        "base_absent": True,
                    })
                continue

            # Same new group name with different contents -> single whole-group structural conflict
            cid = make_struct_conflict_id(rel_path, tname, gname, "group", gname)
            smeta, b_disp, a_disp, o_disp = build_group_struct_meta(
                rel_path=rel_path,
                table_name=tname,
                group_name=gname,
                subtype="same_key_diff_add",
                fields=fields,
                base_grp=None,
                a_grp=ag,
                b_grp=og,
                format_field_fn=format_field_fn,
            )
            cdict = {
                "conflict_kind": "bin_struct",
                "object_kind": "group",
                "conflict_subtype": "same_key_diff_add",
                "conflict_id": cid,
                "rel_path": rel_path,
                "table": tname,
                "group": gname,
                "row": gname,
                "row_id": f"struct_group:{gname}",
                "field": "",
                "field_display": BIN_FIELD_GROUP_DISPLAY,
                "base": b_disp,
                "incoming": a_disp,
                "ours": o_disp,
                "base_absent": True,
                "resolvable": True,
                "struct_meta": smeta,
                "reason": f"Mod A 与 Mod B 均新增了同名支援效果分组「{gname}」但阶段数值或元数据不同，请选择采用 A、采用 B 或恢复原版（不保留新增分组）",
            }
            if conflict_resolver is not None:
                ch = conflict_resolver(cdict)
                if ch == CHOICE_A:
                    chosen_groups[gname] = copy.deepcopy(ag)
                    insert_sources[gname] = "A"
                elif ch == CHOICE_B:
                    chosen_groups[gname] = copy.deepcopy(og)
                    insert_sources[gname] = "B"
                elif ch == CHOICE_BASE:
                    absent_groups.add(gname)
                else:
                    conflicts.append(cdict)
            else:
                conflicts.append(cdict)
            continue

        # Case 2: Deleted in both
        if ag is None and og is None:
            absent_groups.add(gname)
            if events is not None:
                events.append({
                    "table": tname,
                    "group": gname,
                    "row": gname,
                    "row_id": f"group:{gname}",
                    "field": "",
                    "field_display": BIN_FIELD_GROUP_DISPLAY,
                    "base": summarize_auto_group_for_display(bg, prefix="原版"),
                    "incoming": BIN_DELETED_DISPLAY,
                    "ours": BIN_DELETED_DISPLAY,
                    "result": f"删除分组：{gname}",
                    "status": "auto_same",
                })
            continue

        # Case 3: Deleted in A, present in B
        if ag is None and og is not None:
            if group_equal_exact(bg, og, fields):
                absent_groups.add(gname)
                if events is not None:
                    events.append({
                        "table": tname,
                        "group": gname,
                        "row": gname,
                        "row_id": f"group:{gname}",
                        "field": "",
                        "field_display": BIN_FIELD_GROUP_DISPLAY,
                        "base": summarize_auto_group_for_display(bg, prefix="原版"),
                        "incoming": BIN_DELETED_DISPLAY,
                        "ours": BIN_INHERIT_VANILLA_DISPLAY if not b_file_present else "未改动",
                        "result": f"删除分组：{gname}",
                        "status": "auto_a",
                    })
                continue

            cid = make_struct_conflict_id(rel_path, tname, gname, "group", gname)
            smeta, b_disp, a_disp, o_disp = build_group_struct_meta(
                rel_path=rel_path,
                table_name=tname,
                group_name=gname,
                subtype="del_a_mod_b",
                fields=fields,
                base_grp=bg,
                a_grp=None,
                b_grp=og,
                format_field_fn=format_field_fn,
            )
            cdict = {
                "conflict_kind": "bin_struct",
                "object_kind": "group",
                "conflict_subtype": "del_a_mod_b",
                "conflict_id": cid,
                "rel_path": rel_path,
                "table": tname,
                "group": gname,
                "row": gname,
                "row_id": f"struct_group:{gname}",
                "field": "",
                "field_display": BIN_FIELD_GROUP_DISPLAY,
                "base": b_disp,
                "incoming": a_disp,
                "ours": o_disp,
                "base_absent": False,
                "resolvable": True,
                "struct_meta": smeta,
                "reason": f"Mod A 删除了支援效果分组「{gname}」，而 Mod B 修改了该分组，请选择采用 A（删除）、采用 B（保留修改）或恢复原版",
            }
            if conflict_resolver is not None:
                ch = conflict_resolver(cdict)
                if ch == CHOICE_A:
                    absent_groups.add(gname)
                elif ch == CHOICE_B:
                    kept_base_names.add(gname)
                    chosen_groups[gname] = copy.deepcopy(og)
                elif ch == CHOICE_BASE:
                    kept_base_names.add(gname)
                    chosen_groups[gname] = copy.deepcopy(bg)
                else:
                    conflicts.append(cdict)
            else:
                conflicts.append(cdict)
            continue

        # Case 4: Present in A, deleted in B
        if ag is not None and og is None:
            if group_equal_exact(bg, ag, fields):
                absent_groups.add(gname)
                if events is not None:
                    events.append({
                        "table": tname,
                        "group": gname,
                        "row": gname,
                        "row_id": f"group:{gname}",
                        "field": "",
                        "field_display": BIN_FIELD_GROUP_DISPLAY,
                        "base": summarize_auto_group_for_display(bg, prefix="原版"),
                        "incoming": BIN_INHERIT_VANILLA_DISPLAY if not a_file_present else "未改动",
                        "ours": BIN_DELETED_DISPLAY,
                        "result": f"删除分组：{gname}",
                        "status": "auto_b",
                    })
                continue

            cid = make_struct_conflict_id(rel_path, tname, gname, "group", gname)
            smeta, b_disp, a_disp, o_disp = build_group_struct_meta(
                rel_path=rel_path,
                table_name=tname,
                group_name=gname,
                subtype="mod_a_del_b",
                fields=fields,
                base_grp=bg,
                a_grp=ag,
                b_grp=None,
                format_field_fn=format_field_fn,
            )
            cdict = {
                "conflict_kind": "bin_struct",
                "object_kind": "group",
                "conflict_subtype": "mod_a_del_b",
                "conflict_id": cid,
                "rel_path": rel_path,
                "table": tname,
                "group": gname,
                "row": gname,
                "row_id": f"struct_group:{gname}",
                "field": "",
                "field_display": BIN_FIELD_GROUP_DISPLAY,
                "base": b_disp,
                "incoming": a_disp,
                "ours": o_disp,
                "base_absent": False,
                "resolvable": True,
                "struct_meta": smeta,
                "reason": f"Mod A 修改了支援效果分组「{gname}」，而 Mod B 删除了该分组，请选择采用 A（保留修改）、采用 B（删除）或恢复原版",
            }
            if conflict_resolver is not None:
                ch = conflict_resolver(cdict)
                if ch == CHOICE_A:
                    kept_base_names.add(gname)
                    chosen_groups[gname] = copy.deepcopy(ag)
                elif ch == CHOICE_B:
                    absent_groups.add(gname)
                elif ch == CHOICE_BASE:
                    kept_base_names.add(gname)
                    chosen_groups[gname] = copy.deepcopy(bg)
                else:
                    conflicts.append(cdict)
            else:
                conflicts.append(cdict)
            continue

        # Case 5: Existing valid 5-stage group in ALL THREE sides -> MUST continue stage-by-stage field merge!
        assert bg is not None and ag is not None and og is not None
        kept_base_names.add(gname)
        merged_g = copy.deepcopy(bg)

        # Group header metadata 3-way merge
        bgm = group_effective_meta(bg)
        agm = group_effective_meta(ag)
        ogm = group_effective_meta(og)
        for mk in GROUP_EFFECTIVE_META_KEYS:
            vb_m, va_m, vo_m = bgm[mk], agm[mk], ogm[mk]
            if va_m == vb_m and vo_m == vb_m:
                continue
            gmeta_disp = f"分组{_META_LABELS.get(mk, mk)}"
            if vo_m == vb_m:
                setattr(merged_g, mk, va_m)
                if events is not None:
                    events.append({
                        "table": tname,
                        "group": gname,
                        "row": gname,
                        "row_id": f"group:{gname}",
                        "field": mk,
                        "field_display": gmeta_disp,
                        "base": vb_m,
                        "incoming": va_m,
                        "ours": vo_m,
                        "result": va_m,
                        "status": "auto_a",
                    })
            elif va_m == vb_m:
                setattr(merged_g, mk, vo_m)
                if events is not None:
                    events.append({
                        "table": tname,
                        "group": gname,
                        "row": gname,
                        "row_id": f"group:{gname}",
                        "field": mk,
                        "field_display": gmeta_disp,
                        "base": vb_m,
                        "incoming": va_m,
                        "ours": vo_m,
                        "result": vo_m,
                        "status": "auto_b",
                    })
            elif va_m == vo_m:
                setattr(merged_g, mk, va_m)
                if events is not None:
                    events.append({
                        "table": tname,
                        "group": gname,
                        "row": gname,
                        "row_id": f"group:{gname}",
                        "field": mk,
                        "field_display": gmeta_disp,
                        "base": vb_m,
                        "incoming": va_m,
                        "ours": vo_m,
                        "result": va_m,
                        "status": "auto_same",
                    })
            else:
                conflicts.append({
                    "table": tname,
                    "group": gname,
                    "row": gname,
                    "field": mk,
                    "resolvable": False,
                    "reason": f"支援效果分组「{gname}」的分组元数据 {mk} 在 A ({va_m!r}) 与 B ({vo_m!r}) 中冲突，无法按字段保真合并",
                })

        merged_stage_rows: list[gb.Row] = []
        fnames = [f.unique_name for f in fields]
        for ri in range(SUPPORT_STAGE_COUNT):
            br, ir, or_ = bg.rows[ri], ag.rows[ri], og.rows[ri]
            merged_r = copy.deepcopy(br)
            row_label = f"{gname}[Lv{ri}]"
            row_id = f"stage:{ri}"

            # Stage row effective metadata 3-way merge
            brm = row_effective_meta(br, is_grouped=True)
            arm = row_effective_meta(ir, is_grouped=True)
            orm = row_effective_meta(or_, is_grouped=True)
            for mk in GROUP_ROW_EFFECTIVE_META_KEYS:
                vb_m, va_m, vo_m = brm[mk], arm[mk], orm[mk]
                if va_m == vb_m and vo_m == vb_m:
                    continue
                rmeta_disp = _META_LABELS.get(mk, mk)
                if vo_m == vb_m:
                    setattr(merged_r, mk, va_m)
                    if events is not None:
                        events.append({
                            "table": tname,
                            "group": gname,
                            "row": row_label,
                            "row_id": row_id,
                            "field": mk,
                            "field_display": rmeta_disp,
                            "base": vb_m,
                            "incoming": va_m,
                            "ours": vo_m,
                            "result": va_m,
                            "status": "auto_a",
                        })
                elif va_m == vb_m:
                    setattr(merged_r, mk, vo_m)
                    if events is not None:
                        events.append({
                            "table": tname,
                            "group": gname,
                            "row": row_label,
                            "row_id": row_id,
                            "field": mk,
                            "field_display": rmeta_disp,
                            "base": vb_m,
                            "incoming": va_m,
                            "ours": vo_m,
                            "result": vo_m,
                            "status": "auto_b",
                        })
                elif va_m == vo_m:
                    setattr(merged_r, mk, va_m)
                    if events is not None:
                        events.append({
                            "table": tname,
                            "group": gname,
                            "row": row_label,
                            "row_id": row_id,
                            "field": mk,
                            "field_display": rmeta_disp,
                            "base": vb_m,
                            "incoming": va_m,
                            "ours": vo_m,
                            "result": va_m,
                            "status": "auto_same",
                        })
                else:
                    conflicts.append({
                        "table": tname,
                        "group": gname,
                        "row": row_label,
                        "row_id": row_id,
                        "field": mk,
                        "resolvable": False,
                        "reason": f"支援效果阶段 {row_label} 的有效元数据 {mk} 在 A ({va_m!r}) 与 B ({vo_m!r}) 中冲突，无法保真合并",
                    })

            all_f = list(dict.fromkeys([*fnames, *br.values.keys(), *ir.values.keys(), *or_.values.keys()]))
            for fn in all_f:
                bv = br.values.get(fn)
                iv = ir.values.get(fn)
                ov = or_.values.get(fn)
                a_eq_b = values_equal_exact(iv, bv)
                o_eq_b = values_equal_exact(ov, bv)
                if a_eq_b and o_eq_b:
                    continue
                if o_eq_b:
                    merged_r.values[fn] = copy.deepcopy(iv)
                    if events is not None:
                        events.append({
                            "table": tname,
                            "group": gname,
                            "row": row_label,
                            "row_id": row_id,
                            "field": fn,
                            "base": bv,
                            "incoming": iv,
                            "ours": ov,
                            "result": iv,
                            "status": "auto_a",
                        })
                elif a_eq_b:
                    merged_r.values[fn] = copy.deepcopy(ov)
                    if events is not None:
                        events.append({
                            "table": tname,
                            "group": gname,
                            "row": row_label,
                            "row_id": row_id,
                            "field": fn,
                            "base": bv,
                            "incoming": iv,
                            "ours": ov,
                            "result": ov,
                            "status": "auto_b",
                        })
                elif values_equal_exact(iv, ov):
                    merged_r.values[fn] = copy.deepcopy(ov)
                    if events is not None:
                        events.append({
                            "table": tname,
                            "group": gname,
                            "row": row_label,
                            "row_id": row_id,
                            "field": fn,
                            "base": bv,
                            "incoming": iv,
                            "ours": ov,
                            "result": ov,
                            "status": "auto_same",
                        })
                else:
                    ft_map = {f.unique_name: f.ftype for f in fields}
                    cdict = {
                        "table": tname,
                        "group": gname,
                        "row": row_label,
                        "row_id": row_id,
                        "field": fn,
                        "field_type": ft_map.get(fn, ""),
                        "identity_anchor": {
                            "kind": "stage",
                            "stage_index": ri,
                            "stage_count": len(bg.rows),
                            "base_stage_count": len(bg.rows),
                            "a_stage_count": len(ag.rows),
                            "b_stage_count": len(og.rows),
                            "base_key": br.key,
                            "a_key": ir.key,
                            "b_key": or_.key,
                            "reliable": (
                                tname == "支援効果"
                                and len(bg.rows) == len(ag.rows) == len(og.rows)
                                and len(bg.rows) > 0
                            ),
                        },
                        "base": bv,
                        "incoming": iv,
                        "ours": ov,
                        "reason": "both sides modified same field",
                        "resolvable": True,
                    }
                    if conflict_resolver is not None:
                        ch = conflict_resolver(cdict)
                        if ch == CHOICE_A:
                            merged_r.values[fn] = copy.deepcopy(iv)
                        elif ch == CHOICE_B:
                            merged_r.values[fn] = copy.deepcopy(ov)
                        elif ch == CHOICE_BASE:
                            merged_r.values[fn] = copy.deepcopy(bv)
                        else:
                            conflicts.append(cdict)
                    else:
                        conflicts.append(cdict)
            merged_r.idx = ri
            merged_stage_rows.append(merged_r)
        merged_g.rows = merged_stage_rows
        chosen_groups[gname] = merged_g

    if absent_groups_out is not None:
        absent_groups_out.update(absent_groups)

    ordered_names, order_err = plan_key_order(
        base_names,
        a_names,
        b_names,
        kept_base_names,
        insert_sources,
        pinned_first=SUPPORT_EMPTY_GROUP,
    )
    if order_err is not None or ordered_names is None:
        conflicts.append({
            "table": tname,
            "group": "",
            "row": tname,
            "resolvable": False,
            "reason": order_err or f"表 {tname} 存在不可消解的分组顺序约束",
        })
        return [copy.deepcopy(g) for g in a_tbl.groups]

    out_groups: list[gb.Group] = []
    for gi, gname in enumerate(ordered_names):
        g = chosen_groups[gname]
        g.idx = gi
        for ri, sr in enumerate(g.rows):
            sr.idx = ri
        out_groups.append(g)
    return out_groups


# ---------------------------------------------------------------------------
# Expected Manifest & Independent Disk Readback Verification
# ---------------------------------------------------------------------------

@dataclass
class BinBuildManifest:
    """Expected post-merge BIN state built from original 3-way inputs + decisions (not from bytes)."""

    rel_path: str
    omitted: bool
    expected_bf: gb.BinFile
    absent_row_keys: dict[str, set[str]] = field(default_factory=dict)
    absent_group_names: dict[str, set[str]] = field(default_factory=dict)
    structural_tables: set[str] = field(default_factory=set)
    renumbered_indices: bool = True


def verify_bin_readback(
    rel_path: str,
    staged_path: Path,
    manifest: BinBuildManifest,
    *,
    van_path: Path | None = None,
) -> gb.BinFile | None:
    """Independently read staged BIN from disk and verify against the 3-way expected manifest.

    For omitted (`reverted_paths`) files, verifies zero residue on disk and vanilla equivalence.
    For written files, verifies binary header/relocs, schema, key/group sets & uniqueness, order,
    sequential `idx`, full typed values, effective metadata, unmodified rows, and true absence of
    deleted / BASE-dropped rows and groups.
    """
    if manifest.omitted:
        if staged_path.exists() or staged_path.is_symlink():
            raise BinReadbackError(
                f"BIN 回读核对失败：应省略的文件 {rel_path} 在暂存路径存在残留 ({staged_path})"
            )
        if van_path is not None and van_path.is_file():
            van_bf = gb.read_bin(van_path)
            if not bins_structurally_equal_exact(van_bf, manifest.expected_bf):
                raise BinReadbackError(
                    f"BIN 回读核对失败：省略文件 {rel_path} 的预期内容与原版基线不等价"
                )
            for tname, abs_keys in manifest.absent_row_keys.items():
                vt = van_bf.table(tname)
                if vt is not None:
                    v_keys = {r.key for r in vt.rows}
                    present = sorted(abs_keys & v_keys)
                    if present:
                        raise BinReadbackError(
                            f"BIN 回读核对失败：省略文件 {rel_path}/{tname} 中本应不存在的键在原版中仍存在：{present[:5]}"
                        )
            for tname, abs_grps in manifest.absent_group_names.items():
                vt = van_bf.table(tname)
                if vt is not None:
                    v_grps = {g.name for g in vt.groups}
                    present = sorted(abs_grps & v_grps)
                    if present:
                        raise BinReadbackError(
                            f"BIN 回读核对失败：省略文件 {rel_path}/{tname} 中本应不存在的分组在原版中仍存在：{present[:5]}"
                        )
        return None

    if not staged_path.is_file() or staged_path.is_symlink():
        raise BinReadbackError(f"BIN 回读核对失败：暂存磁盘缺少预期输出文件 {rel_path}")

    disk_bytes = staged_path.read_bytes()
    try:
        gv.verify_raw_bin_bytes(disk_bytes)
        rb_bf = gb.read_bin(disk_bytes)
    except Exception as exc:
        raise BinReadbackError(f"BIN 回读核对失败：{rel_path} 二进制解析异常：{exc}") from exc

    exp_bf = manifest.expected_bf
    if tuple(rb_bf.header_extra) != tuple(exp_bf.header_extra):
        raise BinReadbackError(
            f"BIN 回读核对失败：{rel_path} 文件头附加字段不匹配（预期={exp_bf.header_extra}，实际={rb_bf.header_extra}）"
        )
    if len(rb_bf.tables) != len(exp_bf.tables):
        raise BinReadbackError(
            f"BIN 回读核对失败：{rel_path} 数据表数量不一致（预期={len(exp_bf.tables)}，实际={len(rb_bf.tables)}）"
        )

    for et, rt in zip(exp_bf.tables, rb_bf.tables):
        if table_schema_exact_sig(et) != table_schema_exact_sig(rt):
            raise BinReadbackError(
                f"BIN 回读核对失败：{rel_path} 数据表结构不匹配（预期={et.name}，实际={rt.name}）"
            )
        tname = et.name
        is_struct_tbl = tname in manifest.structural_tables

        if et.kind == 1:
            actual_keys = [r.key for r in rt.rows]
            expected_keys = [r.key for r in et.rows]

            # Explicit absence verification (never equate lookup failure with deletion)
            abs_keys = manifest.absent_row_keys.get(tname) or set()
            if abs_keys:
                resurrected = sorted(abs_keys & set(actual_keys))
                if resurrected:
                    raise BinReadbackError(
                        f"BIN 回读核对失败：{rel_path}/{tname} 中已删除或不保留的记录被复活：{resurrected[:5]}"
                    )

            if is_struct_tbl and len(set(actual_keys)) != len(actual_keys):
                dups = [k for k, c in collections.Counter(actual_keys).items() if c > 1]
                raise BinReadbackError(
                    f"BIN 回读核对失败：{rel_path}/{tname} 出现重复原始键：{dups[:5]}"
                )

            if len(rt.rows) != len(et.rows):
                raise BinReadbackError(
                    f"BIN 回读核对失败：{rel_path}/{tname} 记录数不一致（预期={len(et.rows)}，实际={len(rt.rows)}）"
                )
            if actual_keys != expected_keys:
                raise BinReadbackError(
                    f"BIN 回读核对失败：{rel_path}/{tname} 键集合或顺序与预期不一致"
                )

            for idx, (er, rr) in enumerate(zip(et.rows, rt.rows)):
                if is_struct_tbl:
                    exp_idx = idx if manifest.renumbered_indices else er.idx
                    if rr.idx != exp_idx:
                        raise BinReadbackError(
                            f"BIN 回读核对失败：{rel_path}/{tname}/{rr.key} 容器索引 idx={rr.idx} != {exp_idx}"
                        )
                if row_effective_meta(er, is_grouped=False) != row_effective_meta(rr, is_grouped=False):
                    raise BinReadbackError(
                        f"BIN 回读核对失败：{rel_path}/{tname}/{rr.key or f'#{idx}'} 有效元数据与预期不一致"
                    )
                for f in et.fields:
                    fn = f.unique_name
                    if not values_equal_exact(er.values.get(fn), rr.values.get(fn)):
                        raise BinReadbackError(
                            f"BIN 回读核对失败：{rel_path}/{tname}/{rr.key or f'#{idx}'} 字段「{fn}」"
                            f"预期={er.values.get(fn)!r}，实际={rr.values.get(fn)!r}"
                        )
        else:
            actual_gnames = [g.name for g in rt.groups]
            expected_gnames = [g.name for g in et.groups]

            abs_grps = manifest.absent_group_names.get(tname) or set()
            if abs_grps:
                resurrected_g = sorted(abs_grps & set(actual_gnames))
                if resurrected_g:
                    raise BinReadbackError(
                        f"BIN 回读核对失败：{rel_path}/{tname} 中已删除或不保留的分组被复活：{resurrected_g[:5]}"
                    )

            if is_struct_tbl and len(set(actual_gnames)) != len(actual_gnames):
                dups_g = [g for g, c in collections.Counter(actual_gnames).items() if c > 1]
                raise BinReadbackError(
                    f"BIN 回读核对失败：{rel_path}/{tname} 出现重复分组名：{dups_g[:5]}"
                )

            if len(rt.groups) != len(et.groups):
                raise BinReadbackError(
                    f"BIN 回读核对失败：{rel_path}/{tname} 分组数不一致（预期={len(et.groups)}，实际={len(rt.groups)}）"
                )
            if actual_gnames != expected_gnames:
                raise BinReadbackError(
                    f"BIN 回读核对失败：{rel_path}/{tname} 分组集合或顺序与预期不一致"
                )

            for gi, (eg, rg) in enumerate(zip(et.groups, rt.groups)):
                if is_struct_tbl:
                    exp_gi = gi if manifest.renumbered_indices else eg.idx
                    if rg.idx != exp_gi:
                        raise BinReadbackError(
                            f"BIN 回读核对失败：{rel_path}/{tname}/{rg.name} 分组索引 idx={rg.idx} != {exp_gi}"
                        )
                if group_effective_meta(eg) != group_effective_meta(rg):
                    raise BinReadbackError(
                        f"BIN 回读核对失败：{rel_path}/{tname}/{rg.name} 分组元数据与预期不一致"
                    )
                if len(rg.rows) != len(eg.rows):
                    raise BinReadbackError(
                        f"BIN 回读核对失败：{rel_path}/{tname}/{rg.name} 阶段/行数不一致"
                        f"（预期={len(eg.rows)}，实际={len(rg.rows)}）"
                    )
                for ri, (er, rr) in enumerate(zip(eg.rows, rg.rows)):
                    if is_struct_tbl:
                        exp_ri = ri if manifest.renumbered_indices else er.idx
                        if rr.idx != exp_ri:
                            raise BinReadbackError(
                                f"BIN 回读核对失败：{rel_path}/{tname}/{rg.name}[Lv{ri}] 阶段索引 idx={rr.idx} != {exp_ri}"
                            )
                    if row_effective_meta(er, is_grouped=True) != row_effective_meta(rr, is_grouped=True):
                        raise BinReadbackError(
                            f"BIN 回读核对失败：{rel_path}/{tname}/{rg.name}[#{ri}] 有效元数据与预期不一致"
                        )
                    for f in et.fields:
                        fn = f.unique_name
                        if not values_equal_exact(er.values.get(fn), rr.values.get(fn)):
                            raise BinReadbackError(
                                f"BIN 回读核对失败：{rel_path}/{tname}/{rg.name}[Lv{ri}] 字段「{fn}」"
                                f"预期={er.values.get(fn)!r}，实际={rr.values.get(fn)!r}"
                            )

    return rb_bf


# ---------------------------------------------------------------------------
# P2-01 / P2-02 / P2-03 Helpers: Deterministic Serials, Index Guard & Snapshot Readback
# ---------------------------------------------------------------------------

def allocate_person_serial_slots(
    new_entries: list[tuple[str, int, str, bool]],
    vanilla_used_serials: set[int],
    preferred_slots: tuple[int, ...],
) -> dict[str, dict[str, int]]:
    """Deterministic, A/B-naming-independent `Person.通し番号` collision resolver.

    Each entry is `(pid, serial, origin_side, is_user_chosen)` where `origin_side` is
    `"A"`, `"B"`, or `"BOTH"`.
    - User-chosen structural conflict PIDs (Tier 1) keep priority over auto-added PIDs (Tier 2).
    - Ties within the same tier break deterministically by raw `pid` (swap-invariant).
    - Within-side duplicates (two surviving rows from the same single side sharing a non-zero
      serial) are NOT silently remapped so post-integrity validation catches the broken input.
    """
    side_ser_counts: dict[str, collections.Counter[int]] = {
        "A": collections.Counter(),
        "B": collections.Counter(),
    }
    for _pid, ser, origin, _chosen in new_entries:
        if ser > 0:
            if origin == "BOTH":
                side_ser_counts["A"][ser] += 1
                side_ser_counts["B"][ser] += 1
            elif origin in side_ser_counts:
                side_ser_counts[origin][ser] += 1

    reserved_all = set(vanilla_used_serials) | {
        ser for _pid, ser, _origin, _chosen in new_entries if ser > 0
    }
    assigned = set(vanilla_used_serials)
    remaps: dict[str, dict[str, int]] = {}

    ordered = sorted(new_entries, key=lambda ent: (0 if ent[3] else 1, ent[0]))
    for pid, ser, origin, _chosen in ordered:
        if ser <= 0:
            continue
        within_side_dup = (
            (origin == "BOTH" and (side_ser_counts["A"][ser] > 1 or side_ser_counts["B"][ser] > 1))
            or (origin in side_ser_counts and side_ser_counts[origin][ser] > 1)
        )
        if within_side_dup:
            assigned.add(ser)
            continue
        if ser not in assigned:
            assigned.add(ser)
            continue
        new_ser = next((cand for cand in preferred_slots if cand not in reserved_all and cand not in assigned), None)
        if new_ser is None:
            raise ValueError("Person.通し番号 已无可用空槽位 (1..254)")
        assigned.add(new_ser)
        reserved_all.add(new_ser)
        remaps[pid] = {"from": ser, "to": new_ser}

    return remaps


def bin_structural_indices_valid(rel_path: str, bf: gb.BinFile) -> bool:
    """Return True iff every Phase 3D structural table in `bf` has canonical sequential container indices."""
    for tbl in bf.tables:
        if tbl.kind == 1 and is_struct_row_scope(rel_path, tbl.name):
            if any(r.idx != i for i, r in enumerate(tbl.rows)):
                return False
        elif tbl.kind == 2 and is_struct_group_scope(rel_path, tbl.name):
            for gi, grp in enumerate(tbl.groups):
                if grp.idx != gi:
                    return False
                if any(sr.idx != ri for ri, sr in enumerate(grp.rows)):
                    return False
    return True


def verify_struct_choices_readback(
    plan_conflicts: dict[str, Any],
    choices: dict[str, str],
    readback_bins: dict[str, gb.BinFile],
    load_vanilla_bin: Callable[[str], gb.BinFile | None],
    *,
    allowed_person_slot_remaps: dict[str, dict[str, int]] | None = None,
) -> None:
    """Verify every structural conflict choice on disk against analysis-time frozen 3-way snapshots.

    Independent of `BinBuildManifest` (catches builder bugs that select the wrong source before staging).
    """
    slot_remaps = allowed_person_slot_remaps or {}
    van_cache: dict[str, gb.BinFile] = {}

    def _get_disk_bf(rel_path: str) -> gb.BinFile:
        if rel_path in readback_bins:
            return readback_bins[rel_path]
        if rel_path not in van_cache:
            vbf = load_vanilla_bin(rel_path)
            if vbf is None:
                raise BinReadbackError(f"独立决策回读核对失败：找不到 {rel_path} 用于核对结构冲突选择")
            van_cache[rel_path] = vbf
        return van_cache[rel_path]

    def _verify_row_against_snapshot(
        rel_path: str,
        tname: str,
        raw_key: str,
        actual_row: gb.Row,
        snap: dict[str, Any],
        fields: list[gb.FieldDef],
        *,
        is_grouped: bool = False,
        stage_label: str = "",
        allowed_field_overrides: dict[str, Any] | None = None,
    ) -> None:
        loc = f"{rel_path}/{tname}/{raw_key}" + (f"[{stage_label}]" if stage_label else "")
        exp_meta = dict(snap.get("metadata") or {})
        exp_meta.pop("idx", None)
        act_meta = row_effective_meta(actual_row, is_grouped=is_grouped)
        if act_meta != exp_meta:
            raise BinReadbackError(
                f"独立决策回读核对失败：{loc} 有效元数据与分析快照不一致（预期={exp_meta!r}，实际={act_meta!r}）"
            )
        exp_vals = snap.get("values") or {}
        overrides = allowed_field_overrides or {}
        for f in fields:
            fn = f.unique_name
            exp_v = overrides[fn] if fn in overrides else exp_vals.get(fn)
            act_v = actual_row.values.get(fn)
            if not values_equal_exact(act_v, exp_v):
                raise BinReadbackError(
                    f"独立决策回读核对失败：{loc} 字段「{fn}」与分析快照不一致（预期={exp_v!r}，实际={act_v!r}）"
                )

    for cid, citem in plan_conflicts.items():
        smeta = getattr(citem, "struct_meta", None)
        if not isinstance(smeta, dict):
            continue
        ch = choices.get(cid)
        if ch == CHOICE_A:
            exp_snap = smeta.get("a_snapshot")
        elif ch == CHOICE_B:
            exp_snap = smeta.get("b_snapshot")
        elif ch == CHOICE_BASE:
            exp_snap = smeta.get("base_snapshot")
        else:
            raise BinReadbackError(f"独立决策回读核对失败：冲突 {cid} 选择值非法 ({ch!r})")

        rel_path = citem.rel_path
        tname = str(smeta.get("table") or citem.table)
        raw_key = str(smeta.get("raw_key") or citem.row_key)
        obj_kind = str(smeta.get("object_kind") or "row")

        rb_bf = _get_disk_bf(rel_path)
        tbl = rb_bf.table(tname)
        if tbl is None:
            raise BinReadbackError(f"独立决策回读核对失败：{rel_path} 缺少数据表 {tname}")

        if obj_kind == "row":
            matches = [r for r in tbl.rows if r.key == raw_key]
            if exp_snap is None:
                if matches:
                    raise BinReadbackError(
                        f"独立决策回读核对失败：{rel_path}/{tname} 中已选删除或不保留的记录「{raw_key}」仍存在"
                    )
                continue
            if len(matches) != 1:
                raise BinReadbackError(
                    f"独立决策回读核对失败：{rel_path}/{tname} 中记录「{raw_key}」出现 {len(matches)} 次（预期 1 次）"
                )
            overrides: dict[str, Any] | None = None
            if rel_path.lower() == "gamedata/person.bin" and tname == "個人" and raw_key in slot_remaps:
                rm = slot_remaps[raw_key]
                exp_orig_ser = (exp_snap.get("values") or {}).get("通し番号")
                if int(exp_orig_ser or 0) == int(rm.get("from", -1)):
                    overrides = {"通し番号": int(rm["to"])}
            _verify_row_against_snapshot(
                rel_path,
                tname,
                raw_key,
                matches[0],
                exp_snap,
                tbl.fields,
                is_grouped=False,
                allowed_field_overrides=overrides,
            )
        else:
            g_matches = [g for g in tbl.groups if g.name == raw_key]
            if exp_snap is None:
                if g_matches:
                    raise BinReadbackError(
                        f"独立决策回读核对失败：{rel_path}/{tname} 中已选删除或不保留的分组「{raw_key}」仍存在"
                    )
                continue
            if len(g_matches) != 1:
                raise BinReadbackError(
                    f"独立决策回读核对失败：{rel_path}/{tname} 中分组「{raw_key}」出现 {len(g_matches)} 次（预期 1 次）"
                )
            act_g = g_matches[0]
            exp_gmeta = dict(exp_snap.get("metadata") or {})
            exp_gmeta.pop("idx", None)
            act_gmeta = group_effective_meta(act_g)
            if act_gmeta != exp_gmeta:
                raise BinReadbackError(
                    f"独立决策回读核对失败：{rel_path}/{tname}/{raw_key} 分组元数据与分析快照不一致"
                    f"（预期={exp_gmeta!r}，实际={act_gmeta!r}）"
                )
            exp_stages = exp_snap.get("stages") or []
            if len(act_g.rows) != len(exp_stages):
                raise BinReadbackError(
                    f"独立决策回读核对失败：{rel_path}/{tname}/{raw_key} 阶段数与分析快照不一致"
                    f"（预期={len(exp_stages)}，实际={len(act_g.rows)}）"
                )
            for ri, (act_sr, exp_st) in enumerate(zip(act_g.rows, exp_stages)):
                _verify_row_against_snapshot(
                    rel_path,
                    tname,
                    raw_key,
                    act_sr,
                    exp_st["row"],
                    tbl.fields,
                    is_grouped=True,
                    stage_label=f"Lv{ri}",
                )
