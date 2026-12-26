"""mod_merge_dispos.py - Unit-, equipment-slot-, and AI-behavior-aware 3-way merge for GameData/Dispos/*.bin.

No Tk dependency. Strictly scoped to `GameData/Dispos/*.bin` table `配置` (kind=2, 42 fields).
Reuses `gamedata_bin`, `map_config.ITEM_SLOTS`, `merge_adapters._resolve_bin_header_extra_three_way`,
and `mod_merge_bin_structure` exact-comparison/snapshot helpers.
"""
from __future__ import annotations

import bisect
import collections
import copy
from dataclasses import dataclass, field
import heapq
import json
from pathlib import Path
from typing import Any, Callable

import gamedata_bin as gb
import map_config as mc
import merge_adapters as ma
import mod_merge_bin_structure as mmbs

CHOICE_A = "A"
CHOICE_B = "B"
CHOICE_BASE = "BASE"

DISPOS_TABLE_NAME = "配置"
DISPOS_TABLE_KIND = 2
DISPOS_EXPECTED_FIELD_COUNT = 42

# Canonical supported `GameData/Dispos/*.bin::配置` schema verified identical across all 171 vanilla files.
# Checked via `mod_merge_bin_structure.table_schema_exact_sig()` (covers name, version, kind, row_size,
# and all 42 `(name, unique_name, ftype, extra, size, offset)` entries in exact order).
SUPPORTED_DISPOS_SCHEMA_SIGS: frozenset[tuple[Any, ...]] = frozenset({
    (
        "配置",
        0x20251201,
        2,
        328,
        (
            ("個人", "個人", "data", 0, 16, 32),
            ("軍", "軍", "u8", 0, 1, 48),
            ("ノーマル", "ノーマル", "b16", 0, 2, 50),
            ("出現X", "出現X", "s8", 0, 1, 52),
            ("出現Z", "出現Z", "s8", 0, 1, 53),
            ("配置X", "配置X", "s8", 0, 1, 54),
            ("配置Z", "配置Z", "s8", 0, 1, 55),
            ("サイズ", "サイズ", "u8", 0, 1, 56),
            ("向き", "向き", "u8", 0, 1, 57),
            ("進撃", "進撃", "u8", 0, 1, 58),
            ("レベル", "レベル", "u8", 4811533251891953664, 1, 59),
            ("軍団兵", "軍団兵", "data", 0, 16, 64),
            ("乗り物", "乗り物", "data", 0, 16, 80),
            ("信頼レベル", "信頼レベル", "u8", 0, 1, 96),
            ("アイテム１", "アイテム１", "data", 0, 16, 104),
            ("落下１", "落下１", "b32", 0, 4, 120),
            ("アイテム２", "アイテム２", "data", 0, 16, 128),
            ("落下２", "落下２", "b32", 0, 4, 144),
            ("アイテム３", "アイテム３", "data", 0, 16, 152),
            ("落下３", "落下３", "b32", 0, 4, 168),
            ("アイテム４", "アイテム４", "data", 0, 16, 176),
            ("落下４", "落下４", "b32", 0, 4, 192),
            ("アイテム５", "アイテム５", "data", 0, 16, 200),
            ("落下５", "落下５", "b32", 0, 4, 216),
            ("条件", "条件", "string", 0, 8, 224),
            ("条件引数", "条件引数", "string", 0, 8, 232),
            ("行動", "行動", "string", 0, 8, 240),
            ("行動引数", "行動引数", "string", 0, 8, 248),
            ("攻撃", "攻撃", "string", 0, 8, 256),
            ("攻撃引数", "攻撃引数", "string", 0, 8, 264),
            ("移動", "移動", "string", 0, 8, 272),
            ("移動引数", "移動引数", "string", 0, 8, 280),
            ("戦闘評価", "戦闘評価", "u8", 0, 1, 288),
            ("行動優先", "行動優先", "u8", 4863606122583425024, 1, 289),
            ("回復率A", "回復率A", "u8", 4812096201845374976, 1, 290),
            ("回復率B", "回復率B", "u8", 4812096201845374976, 1, 291),
            ("小隊番号", "小隊番号", "u8", 4812096201845374976, 1, 292),
            ("猛撃処理", "猛撃処理", "u8", 0, 1, 293),
            ("猛撃処理引数", "猛撃処理引数", "string", 0, 8, 296),
            ("猛撃禁止ターン", "猛撃禁止ターン", "s8", 4812096205058211840, 1, 304),
            ("移動制限", "移動制限", "string", 0, 8, 312),
            ("AIフラグ", "AIフラグ", "b32", 0, 4, 320),
        ),
    ),
})

DISPOS_UNIT_ROW = "row"
DISPOS_UNIT_GROUP = "group_unit"
DISPOS_UNIT_SCALAR = "scalar"

DISPOS_FIELD_ROW_DISPLAY = "整条单位记录"
DISPOS_DROP_ADDED_ROW_DISPLAY = "不保留新增单位（放弃双方新增）"
DISPOS_ABSENT_BASE_DISPLAY = "（原版不存在）"
DISPOS_DELETED_DISPLAY = "（已删除）"
DISPOS_EMPTY_STR_DISPLAY = '""（空字符串）'
DISPOS_EMPTY_SLOT_LABEL = "空位"

# Exact 42-field partition into 30 independent minimum-safe decision units:
# - 12 composite pairs (24 fields): pos_appear, pos_deploy, item_slot_1..5, ai_cond, ai_action, ai_attack, ai_move, ai_rush
# - 18 scalar fields (18 fields)
# Total: 24 + 18 = 42 fields, zero omissions, zero duplicates.
_ITEM_SLOT_UNITS: tuple[tuple[str, str, str, tuple[str, ...]], ...] = tuple(
    (
        f"item_slot_{idx}",
        DISPOS_UNIT_GROUP,
        f"装备槽 {idx} ({ik}, {dk})",
        (ik, dk),
    )
    for idx, (ik, dk) in enumerate(mc.ITEM_SLOTS, 1)
)

DISPOS_DECISION_UNITS: tuple[tuple[str, str, str, tuple[str, ...]], ...] = (
    ("個人", DISPOS_UNIT_SCALAR, "角色 (個人)", ("個人",)),
    ("軍", DISPOS_UNIT_SCALAR, "阵营 (軍)", ("軍",)),
    ("ノーマル", DISPOS_UNIT_SCALAR, "难度标记 (ノーマル)", ("ノーマル",)),
    ("pos_appear", DISPOS_UNIT_GROUP, "出现位置 (出現X, 出現Z)", ("出現X", "出現Z")),
    ("pos_deploy", DISPOS_UNIT_GROUP, "初始位置 (配置X, 配置Z)", ("配置X", "配置Z")),
    ("サイズ", DISPOS_UNIT_SCALAR, "体型 (サイズ)", ("サイズ",)),
    ("向き", DISPOS_UNIT_SCALAR, "朝向 (向き)", ("向き",)),
    ("進撃", DISPOS_UNIT_SCALAR, "出击标记 (進撃)", ("進撃",)),
    ("レベル", DISPOS_UNIT_SCALAR, "等级 (レベル)", ("レベル",)),
    ("軍団兵", DISPOS_UNIT_SCALAR, "军团兵 (軍団兵)", ("軍団兵",)),
    ("乗り物", DISPOS_UNIT_SCALAR, "坐骑 (乗り物)", ("乗り物",)),
    ("信頼レベル", DISPOS_UNIT_SCALAR, "信赖等级 (信頼レベル)", ("信頼レベル",)),
    *_ITEM_SLOT_UNITS,
    ("ai_cond", DISPOS_UNIT_GROUP, "AI 条件 (条件, 条件引数)", ("条件", "条件引数")),
    ("ai_action", DISPOS_UNIT_GROUP, "AI 行动 (行動, 行動引数)", ("行動", "行動引数")),
    ("ai_attack", DISPOS_UNIT_GROUP, "AI 攻击 (攻撃, 攻撃引数)", ("攻撃", "攻撃引数")),
    ("ai_move", DISPOS_UNIT_GROUP, "AI 移动 (移動, 移動引数)", ("移動", "移動引数")),
    ("戦闘評価", DISPOS_UNIT_SCALAR, "战斗评价 (戦闘評価)", ("戦闘評価",)),
    ("行動優先", DISPOS_UNIT_SCALAR, "行动优先 (行動優先)", ("行動優先",)),
    ("回復率A", DISPOS_UNIT_SCALAR, "回复率A (回復率A)", ("回復率A",)),
    ("回復率B", DISPOS_UNIT_SCALAR, "回复率B (回復率B)", ("回復率B",)),
    ("小隊番号", DISPOS_UNIT_SCALAR, "小队编号 (小隊番号)", ("小隊番号",)),
    ("ai_rush", DISPOS_UNIT_GROUP, "猛击处理 (猛撃処理, 猛撃処理引数)", ("猛撃処理", "猛撃処理引数")),
    ("猛撃禁止ターン", DISPOS_UNIT_SCALAR, "猛击禁止回合 (猛撃禁止ターン)", ("猛撃禁止ターン",)),
    ("移動制限", DISPOS_UNIT_SCALAR, "移动限制 (移動制限)", ("移動制限",)),
    ("AIフラグ", DISPOS_UNIT_SCALAR, "AI 标记 (AIフラグ)", ("AIフラグ",)),
)

DISPOS_UNIT_BY_ID: dict[str, tuple[str, str, str, tuple[str, ...]]] = {
    u[0]: u for u in DISPOS_DECISION_UNITS
}
DISPOS_FIELD_TO_UNIT: dict[str, tuple[str, str, str, tuple[str, ...]]] = {}
for _unit in DISPOS_DECISION_UNITS:
    for _mf in _unit[3]:
        if _mf in DISPOS_FIELD_TO_UNIT:
            raise AssertionError(f"Duplicate field in DISPOS_DECISION_UNITS: {_mf}")
        DISPOS_FIELD_TO_UNIT[_mf] = _unit

ALL_DISPOS_FIELDS: frozenset[str] = frozenset(DISPOS_FIELD_TO_UNIT.keys())
if len(ALL_DISPOS_FIELDS) != DISPOS_EXPECTED_FIELD_COUNT:
    raise AssertionError(
        f"Expected {DISPOS_EXPECTED_FIELD_COUNT} Dispos fields, got {len(ALL_DISPOS_FIELDS)}"
    )

DISPOS_ITEM_FIELDS: tuple[str, ...] = tuple(ik for ik, _dk in mc.ITEM_SLOTS)
DISPOS_AI_BEHAVIOR_PAIRS: tuple[tuple[str, str], ...] = (
    ("条件", "条件引数"),
    ("行動", "行動引数"),
    ("攻撃", "攻撃引数"),
    ("移動", "移動引数"),
    ("猛撃処理", "猛撃処理引数"),
)


class DisposReadbackError(mmbs.BinReadbackError):
    """Raised when independent disk readback verification of a Dispos merge fails."""


# ---------------------------------------------------------------------------
# Scope & Typed Conflict ID Helpers
# ---------------------------------------------------------------------------

def is_dispos_rel_path(rel_posix: str) -> bool:
    """Strictly match `GameData/Dispos/<name>.bin` (case-insensitive path segments)."""
    parts = Path(rel_posix).parts
    return (
        len(parts) == 3
        and parts[0].lower() == "gamedata"
        and parts[1].lower() == "dispos"
        and parts[2].lower().endswith(".bin")
    )


def make_dispos_conflict_id(
    rel_path: str,
    group_name: str,
    excel_row: int,
    unit_kind: str,
    unit_id: str,
) -> str:
    """Collision-free typed conflict ID for `GameData/Dispos/*.bin::配置`.

    Never contains `idx`, localized display names, or A/B direction.
    """
    return json.dumps(
        ["dispos", rel_path, DISPOS_TABLE_NAME, group_name, f"er:{int(excel_row)}", unit_kind, unit_id],
        ensure_ascii=False,
        separators=(",", ":"),
    )


def is_dispos_conflict_id(cid: str) -> bool:
    return parse_dispos_conflict_id(cid) is not None


def parse_dispos_conflict_id(cid: str) -> tuple[str, str, str, int, str, str] | None:
    """Return `(rel_path, table, group, excel_row, unit_kind, unit_id)` or None."""
    try:
        parsed = json.loads(cid)
    except Exception:
        return None
    if not isinstance(parsed, list) or len(parsed) != 7:
        return None
    if not all(isinstance(x, str) for x in parsed):
        return None
    tag, rel_path, tbl, grp, er_tok, ukind, uid = parsed
    if tag != "dispos" or tbl != DISPOS_TABLE_NAME:
        return None
    if ukind not in (DISPOS_UNIT_ROW, DISPOS_UNIT_GROUP, DISPOS_UNIT_SCALAR):
        return None
    if not er_tok.startswith("er:"):
        return None
    er_str = er_tok[3:]
    if not er_str.isdigit():
        return None
    er_val = int(er_str)
    if er_val <= 0:
        return None
    if ukind == DISPOS_UNIT_ROW and uid != "":
        return None
    if ukind == DISPOS_UNIT_GROUP and uid not in DISPOS_UNIT_BY_ID:
        return None
    if ukind == DISPOS_UNIT_SCALAR and uid not in ALL_DISPOS_FIELDS:
        return None
    return (rel_path, tbl, grp, er_val, ukind, uid)


def conflict_subtype_label(subtype: str) -> str:
    return {
        "same_key_diff_add": "同行号异值新增（可能为两个不同单位）",
        "del_a_mod_b": "A 删除、B 修改",
        "mod_a_del_b": "A 修改、B 删除",
        "pid_replace_vs_mod": "换人与修改冲突（整行决策）",
        "unit_diff": "属性或组合冲突",
    }.get(subtype, subtype)


# ---------------------------------------------------------------------------
# Display & Search Formatting Helpers (No Tk dependency)
# ---------------------------------------------------------------------------

def _fmt_single_val(val: Any) -> str:
    if val is None:
        return "（无）"
    if isinstance(val, str):
        return DISPOS_EMPTY_STR_DISPLAY if val == "" else val
    if isinstance(val, bool):
        return "True" if val else "False"
    return str(val)


def format_dispos_unit_value(
    unit_kind: str,
    member_fields: tuple[str, ...] | list[str],
    val: Any,
    *,
    compact: bool = False,
) -> str:
    """Format a Dispos scalar, composite tuple, or row summary preserving exact empty strings."""
    if val is None:
        return "（无）"
    if unit_kind == DISPOS_UNIT_ROW:
        if isinstance(val, dict):
            pid = str(val.get("個人", "") or "")
            pid_s = pid if pid else DISPOS_EMPTY_SLOT_LABEL
            x = val.get("配置X", "?")
            z = val.get("配置Z", "?")
            lv = val.get("レベル", "?")
            army = val.get("軍", "?")
            if compact:
                return f"{pid_s} ({x},{z}) Lv{lv}"
            return f"角色={pid_s} | 军={army} | Lv={lv} | 位置=({x},{z})"
        return str(val)
    if unit_kind == DISPOS_UNIT_GROUP:
        if isinstance(val, (tuple, list)):
            parts = [f"{fn}={_fmt_single_val(v)}" for fn, v in zip(member_fields, val)]
            joined = ", ".join(parts)
            return f"({joined})"
        if isinstance(val, dict):
            parts = [f"{fn}={_fmt_single_val(val.get(fn))}" for fn in member_fields]
            return f"({', '.join(parts)})"
        return str(val)
    return _fmt_single_val(val)


def _format_dispos_unit_from_values_dict(
    unit_kind: str,
    member_fields: tuple[str, ...] | list[str],
    vals_dict: dict[str, Any] | None,
    state: str,
    *,
    compact: bool = False,
) -> str:
    if state == "absent":
        return DISPOS_ABSENT_BASE_DISPLAY
    if state == "deleted":
        return DISPOS_DELETED_DISPLAY
    if vals_dict is None:
        return "（无）"
    if unit_kind == DISPOS_UNIT_ROW:
        return format_dispos_unit_value(unit_kind, member_fields, vals_dict, compact=compact)
    if unit_kind == DISPOS_UNIT_GROUP:
        tup = tuple(vals_dict.get(fn) for fn in member_fields)
        return format_dispos_unit_value(unit_kind, member_fields, tup, compact=compact)
    fn = member_fields[0]
    return format_dispos_unit_value(unit_kind, member_fields, vals_dict.get(fn), compact=compact)


def format_dispos_row_display(
    row: gb.Row | None,
    group_name: str,
    excel_row: int,
    *,
    person_name_fn: Callable[[str], str] | None = None,
    raw_pid: str | None = None,
    pos: tuple[Any, Any] | None = None,
) -> str:
    """Format object column label distinguishing duplicate PIDs and empty slots.

    Example: `タリムーン · PID_SC13_11_タリムーン · 行23 · (X,Z)` or `空位 · 行15 · (3,4)`.
    """
    if row is not None:
        pid = str(row.values.get("個人", "") or "")
        px = row.values.get("配置X", "?")
        pz = row.values.get("配置Z", "?")
    else:
        pid = str(raw_pid or "")
        px, pz = pos if pos is not None else ("?", "?")

    er_s = f"行{int(excel_row)}"
    pos_s = f"({px},{pz})"
    if not pid:
        return f"{DISPOS_EMPTY_SLOT_LABEL} · {er_s} · {pos_s}"

    zh_name = ""
    if person_name_fn is not None:
        try:
            zh_name = str(person_name_fn(pid) or "").strip()
        except Exception:
            zh_name = ""
    if zh_name and zh_name != pid:
        return f"{zh_name} · {pid} · {er_s} · {pos_s}"
    return f"{pid} · {er_s} · {pos_s}"


def format_dispos_row_display_from_meta(
    dispos_meta: dict[str, Any],
    *,
    person_name_fn: Callable[[str], str] | None = None,
) -> str:
    grp = str(dispos_meta.get("group") or "")
    er = int(dispos_meta.get("excel_row") or 0)
    # Prefer base snapshot for stable identity display, otherwise A then B.
    snap = dispos_meta.get("base_snapshot") or dispos_meta.get("a_snapshot") or dispos_meta.get("b_snapshot")
    vals = snap.get("values") if isinstance(snap, dict) else {}
    pid = str(vals.get("個人", "") or "")
    px = vals.get("配置X", "?")
    pz = vals.get("配置Z", "?")
    return format_dispos_row_display(
        None, grp, er, person_name_fn=person_name_fn, raw_pid=pid, pos=(px, pz)
    )


def effective_dispos_result_and_status(
    dispos_meta: dict[str, Any],
    choice: str | None,
    *,
    a_val: Any = None,
    b_val: Any = None,
    base_val: Any = None,
) -> tuple[str, str, str]:
    """Compute `(result_text, status_text, tag)` strictly from structured `dispos_meta`."""
    ukind = str(dispos_meta.get("unit_kind") or DISPOS_UNIT_SCALAR)
    mfields = tuple(dispos_meta.get("member_fields") or ())
    er = int(dispos_meta.get("excel_row") or 0)
    base_state = str(dispos_meta.get("base_state") or "present")
    a_state = str(dispos_meta.get("a_state") or "present")
    b_state = str(dispos_meta.get("b_state") or "present")
    type_lbl = str(dispos_meta.get("conflict_type_label") or "配置冲突")

    if choice == CHOICE_A:
        if a_state == "deleted":
            return f"删除单位：行{er}", "已选 A（删除）", "resolved"
        txt = _format_dispos_unit_from_values_dict(
            ukind, mfields, dispos_meta.get("a_values"), a_state, compact=True
        )
        return txt, "已选 A", "resolved"
    if choice == CHOICE_B:
        if b_state == "deleted":
            return f"删除单位：行{er}", "已选 B（删除）", "resolved"
        txt = _format_dispos_unit_from_values_dict(
            ukind, mfields, dispos_meta.get("b_values"), b_state, compact=True
        )
        return txt, "已选 B", "resolved"
    if choice == CHOICE_BASE:
        if base_state == "absent":
            return DISPOS_DROP_ADDED_ROW_DISPLAY, "已恢复原版", "resolved"
        if ukind == DISPOS_UNIT_ROW:
            return f"沿用原版单位：行{er}", "已恢复原版", "resolved"
        txt = _format_dispos_unit_from_values_dict(
            ukind, mfields, dispos_meta.get("base_values"), base_state, compact=True
        )
        return txt, "已恢复原版", "resolved"
    return "（待选择）", f"待解决：{type_lbl}", "conflict"


def _row_context_lines(snap: dict[str, Any] | None) -> list[str]:
    if not isinstance(snap, dict):
        return []
    vals = snap.get("values") or {}
    pid = str(vals.get("個人", "") or "")
    pid_s = pid if pid else DISPOS_EMPTY_SLOT_LABEL
    items = [str(vals.get(ik, "") or "") for ik in DISPOS_ITEM_FIELDS]
    items_nonempty = [f"{i+1}:{it}" for i, it in enumerate(items) if it]
    items_s = "、".join(items_nonempty) if items_nonempty else "（空）"
    return [
        f"上下文：角色={pid_s}  |  阵营(軍)={vals.get('軍')}  |  等级(レベル)={vals.get('レベル')}  |  "
        f"初始位置=({vals.get('配置X')},{vals.get('配置Z')})  |  出现位置=({vals.get('出現X')},{vals.get('出現Z')})",
        f"装备：{items_s}",
        f"AI：条件=({vals.get('条件')!r}, {vals.get('条件引数')!r})  "
        f"行動=({vals.get('行動')!r}, {vals.get('行動引数')!r})  "
        f"攻撃=({vals.get('攻撃')!r}, {vals.get('攻撃引数')!r})  "
        f"移動=({vals.get('移動')!r}, {vals.get('移動引数')!r})  "
        f"猛撃処理=({vals.get('猛撃処理')!r}, {vals.get('猛撃処理引数')!r})",
    ]


def format_dispos_detail(
    *,
    rel_path: str,
    group: str,
    row_display: str,
    field_display: str,
    dispos_meta: dict[str, Any],
    choice: str | None,
    reason: str = "",
    include_full_snapshot: bool = False,
) -> str:
    """Format rich detail or full-value dialog text for a Dispos conflict."""
    ukind = str(dispos_meta.get("unit_kind") or DISPOS_UNIT_SCALAR)
    mfields = tuple(dispos_meta.get("member_fields") or ())
    er = int(dispos_meta.get("excel_row") or 0)
    base_state = str(dispos_meta.get("base_state") or "present")
    a_state = str(dispos_meta.get("a_state") or "present")
    b_state = str(dispos_meta.get("b_state") or "present")
    res_txt, status_txt, _tag = effective_dispos_result_and_status(dispos_meta, choice)

    lines = [
        f"文件：{rel_path}    状态：{status_txt}",
        f"定位：表={DISPOS_TABLE_NAME}  |  分组={group}  |  原版行号=行{er}  |  对象={row_display}  |  决策单位={field_display}",
    ]
    if reason:
        lines.append(f"说明：{reason}")
    if dispos_meta.get("same_add_warning"):
        lines.append("风险提示：双方在同一分组使用相同新行号添加了不同内容，可能代表两个不同单位，请核对后再选边。")

    base_s = _format_dispos_unit_from_values_dict(ukind, mfields, dispos_meta.get("base_values"), base_state)
    a_s = _format_dispos_unit_from_values_dict(ukind, mfields, dispos_meta.get("a_values"), a_state)
    b_s = _format_dispos_unit_from_values_dict(ukind, mfields, dispos_meta.get("b_values"), b_state)
    lines.append(f"原版 (BASE)：{base_s}")
    lines.append(f"Mod A：{a_s}")
    lines.append(f"Mod B：{b_s}")
    lines.append(f"当前结果：{res_txt}")

    if ukind == DISPOS_UNIT_GROUP and mfields:
        lines.append("—— 组合成员明细 ——")
        bv = dispos_meta.get("base_values") or {}
        av = dispos_meta.get("a_values") or {}
        b_v = dispos_meta.get("b_values") or {}
        for fn in mfields:
            lines.append(
                f"  • {fn}：原版={_fmt_single_val(bv.get(fn))}  |  Mod A={_fmt_single_val(av.get(fn))}  |  Mod B={_fmt_single_val(b_v.get(fn))}"
            )
    elif ukind == DISPOS_UNIT_ROW:
        diffs = dispos_meta.get("diff_fields") or []
        if diffs:
            lines.append(f"—— 差异字段（共 {len(diffs)} 项）——")
            for df in diffs:
                lines.append(
                    f"  • {df.get('field_display') or df.get('field')}："
                    f"原版={df.get('base')}  |  Mod A={df.get('a')}  |  Mod B={df.get('b')}"
                )

    ctx_snap = (
        dispos_meta.get("a_snapshot")
        if choice == CHOICE_A and isinstance(dispos_meta.get("a_snapshot"), dict)
        else dispos_meta.get("b_snapshot")
        if choice == CHOICE_B and isinstance(dispos_meta.get("b_snapshot"), dict)
        else dispos_meta.get("base_snapshot")
        or dispos_meta.get("a_snapshot")
        or dispos_meta.get("b_snapshot")
    )
    lines.extend(_row_context_lines(ctx_snap))

    if include_full_snapshot:
        lines.append("—— 完整 42 字段快照 ——")
        for lbl, skey, st_val in (
            ("原版 (BASE)", "base_snapshot", base_state),
            ("Mod A", "a_snapshot", a_state),
            ("Mod B", "b_snapshot", b_state),
        ):
            snap = dispos_meta.get(skey)
            if not isinstance(snap, dict):
                lines.append(f"【{lbl}】{_format_dispos_unit_from_values_dict(DISPOS_UNIT_ROW, (), None, st_val)}")
                continue
            lines.append(f"【{lbl}】元数据={snap.get('metadata')}")
            vals = snap.get("values") or {}
            for fn in sorted(vals.keys()):
                lines.append(f"  {fn} = {_fmt_single_val(vals.get(fn))}")
    return "\n".join(lines)


def dispos_search_terms(
    dispos_meta: dict[str, Any],
    *,
    person_name_fn: Callable[[str], str] | None = None,
) -> list[str]:
    """Collect searchable tokens: group, PID, Chinese name, row number, coords, items, AI IDs."""
    terms: list[str] = [
        str(dispos_meta.get("group") or ""),
        f"行{int(dispos_meta.get('excel_row') or 0)}",
        str(int(dispos_meta.get("excel_row") or 0)),
        str(dispos_meta.get("unit_id") or ""),
        str(dispos_meta.get("unit_label") or ""),
        str(dispos_meta.get("conflict_type_label") or ""),
    ]
    for mf in dispos_meta.get("member_fields") or ():
        terms.append(str(mf))
    for skey in ("base_snapshot", "a_snapshot", "b_snapshot"):
        snap = dispos_meta.get(skey)
        if not isinstance(snap, dict):
            continue
        vals = snap.get("values") or {}
        pid = str(vals.get("個人", "") or "")
        if pid:
            terms.append(pid)
            if person_name_fn is not None:
                try:
                    zh = str(person_name_fn(pid) or "")
                    if zh:
                        terms.append(zh)
                except Exception:
                    pass
        else:
            terms.append(DISPOS_EMPTY_SLOT_LABEL)
        px, pz = vals.get("配置X"), vals.get("配置Z")
        if px is not None and pz is not None:
            terms.append(f"({px},{pz})")
            terms.append(f"{px},{pz}")
        ax, az = vals.get("出現X"), vals.get("出現Z")
        if ax is not None and az is not None:
            terms.append(f"({ax},{az})")
            terms.append(f"{ax},{az}")
        for ik in DISPOS_ITEM_FIELDS:
            iv = str(vals.get(ik, "") or "")
            if iv:
                terms.append(iv)
        for act_f, arg_f in DISPOS_AI_BEHAVIOR_PAIRS:
            av = str(vals.get(act_f, "") or "")
            agv = str(vals.get(arg_f, "") or "")
            if av:
                terms.append(av)
            if agv:
                terms.append(agv)
    return [t for t in terms if t]


# ---------------------------------------------------------------------------
# Structure & Identity Validation Helpers
# ---------------------------------------------------------------------------

def _blocker_dict(rel_path: str, reason: str, *, group: str = "", row_key: str = "") -> dict[str, Any]:
    return {
        "table": DISPOS_TABLE_NAME,
        "group": group,
        "row": row_key,
        "row_id": "",
        "field": "",
        "base": None,
        "incoming": None,
        "ours": None,
        "resolvable": False,
        "reason": reason,
    }


def dispos_indices_valid(bf: gb.BinFile) -> bool:
    """Return True iff `配置` groups and rows have canonical sequential `idx` values."""
    tbl = bf.table(DISPOS_TABLE_NAME)
    if tbl is None or tbl.kind != DISPOS_TABLE_KIND:
        return True
    for gi, grp in enumerate(tbl.groups):
        if grp.idx != gi:
            return False
        for ri, row in enumerate(grp.rows):
            if row.idx != ri:
                return False
    return True


def _validate_group_meta_serializable(grp: gb.Group) -> str | None:
    for fld, hi in (("sub_flag", 0xFFFF), ("excel_row", 0xFFFF), ("extra_q3", 0xFFFFFFFFFFFFFFFF)):
        v = getattr(grp, fld)
        if isinstance(v, bool) or not isinstance(v, int) or v < 0 or v > hi:
            return f"分组元数据 {fld}={v!r} 超出可序列化范围 [0, {hi}]"
    return None


def validate_dispos_bin_structure(
    bf: gb.BinFile,
    side_label: str,
    rel_path: str,
) -> tuple[gb.Table | None, list[dict[str, Any]]]:
    """Validate single-table `配置` (kind=2, 42 fields), unique groups, positive file-unique `excel_row`, row.key == group.name."""
    blockers: list[dict[str, Any]] = []
    if len(bf.tables) != 1:
        names = [t.name for t in bf.tables]
        blockers.append(_blocker_dict(
            rel_path,
            f"{side_label} 的 {rel_path} 包含 {len(bf.tables)} 张表 {names}（仅支持单表「配置」），已阻断",
        ))
        return None, blockers

    tbl = bf.tables[0]
    if tbl.name != DISPOS_TABLE_NAME or tbl.kind != DISPOS_TABLE_KIND:
        blockers.append(_blocker_dict(
            rel_path,
            f"{side_label} 的 {rel_path} 表结构不兼容（name={tbl.name!r}, kind={tbl.kind}，预期「配置」kind=2），已阻断",
        ))
        return None, blockers

    fnames = [f.unique_name for f in tbl.fields]
    if len(fnames) != len(set(fnames)) or set(fnames) != ALL_DISPOS_FIELDS:
        missing = sorted(ALL_DISPOS_FIELDS - set(fnames))
        extra = sorted(set(fnames) - ALL_DISPOS_FIELDS)
        blockers.append(_blocker_dict(
            rel_path,
            f"{side_label} 的 {rel_path} 字段布局不兼容（字段数={len(fnames)}，缺少={missing[:5]}，额外={extra[:5]}），已阻断",
        ))
        return None, blockers

    schema_sig = mmbs.table_schema_exact_sig(tbl)
    if schema_sig not in SUPPORTED_DISPOS_SCHEMA_SIGS:
        blockers.append(_blocker_dict(
            rel_path,
            f"{side_label} 的 {rel_path}「配置」表 schema/字段类型/长度/顺序/偏移不受支持"
            f"（version=0x{tbl.version:x}, kind={tbl.kind}, row_size={tbl.row_size}），已阻断",
        ))
        return None, blockers

    seen_groups: set[str] = set()
    seen_erows: dict[int, str] = {}
    for gi, grp in enumerate(tbl.groups):
        if not grp.name:
            blockers.append(_blocker_dict(
                rel_path,
                f"{side_label} 的 {rel_path} 存在空分组名（组序 {gi}），已阻断",
            ))
            continue
        if grp.name in seen_groups:
            blockers.append(_blocker_dict(
                rel_path,
                f"{side_label} 的 {rel_path} 存在重复分组名「{grp.name}」，已阻断",
                group=grp.name,
            ))
            continue
        seen_groups.add(grp.name)

        gmeta_err = _validate_group_meta_serializable(grp)
        if gmeta_err:
            blockers.append(_blocker_dict(
                rel_path,
                f"{side_label} 的 {rel_path} 分组「{grp.name}」{gmeta_err}，已阻断",
                group=grp.name,
            ))

        for ri, row in enumerate(grp.rows):
            if row.key != grp.name:
                blockers.append(_blocker_dict(
                    rel_path,
                    f"{side_label} 的 {rel_path} 分组「{grp.name}」第 {ri} 行 row.key={row.key!r} 与所在组名不一致，已阻断",
                    group=grp.name,
                    row_key=f"行{row.excel_row}",
                ))
            meta_err = mmbs.validate_row_meta_serializable(row, is_grouped=True)
            if meta_err:
                blockers.append(_blocker_dict(
                    rel_path,
                    f"{side_label} 的 {rel_path} 分组「{grp.name}」行{row.excel_row}：{meta_err}，已阻断",
                    group=grp.name,
                    row_key=f"行{row.excel_row}",
                ))
            er = row.excel_row
            if isinstance(er, bool) or not isinstance(er, int) or er <= 0:
                blockers.append(_blocker_dict(
                    rel_path,
                    f"{side_label} 的 {rel_path} 分组「{grp.name}」第 {ri} 行存在非法行号 excel_row={er!r}（必须为正整数），已阻断",
                    group=grp.name,
                ))
                continue
            if er in seen_erows:
                prev_grp = seen_erows[er]
                blockers.append(_blocker_dict(
                    rel_path,
                    f"{side_label} 的 {rel_path} 存在重复 excel_row={er}（分组「{prev_grp}」与「{grp.name}」），无法确定行身份，已阻断",
                    group=grp.name,
                    row_key=f"行{er}",
                ))
            else:
                seen_erows[er] = grp.name

    return tbl, blockers


def _row_values_sig(row: gb.Row, fields: list[gb.FieldDef]) -> tuple[Any, ...]:
    """Full field-value signature excluding `idx` and `excel_row` (for shift/swap detection)."""
    return tuple((f.unique_name, mmbs.exact_value_token(row.values.get(f.unique_name))) for f in fields)


def _row_pid_pos_sig(row: gb.Row) -> tuple[str, Any, Any] | None:
    pid = str(row.values.get("個人", "") or "")
    if not pid:
        return None
    return (pid, row.values.get("配置X"), row.values.get("配置Z"))


def _detect_suspicious_renumbering_or_swap(
    base_grp: gb.Group,
    side_grp: gb.Group,
    fields: list[gb.FieldDef],
    side_label: str,
    rel_path: str,
) -> list[dict[str, Any]]:
    """Detect ambiguous PID swaps, uniform row-number shifts, or verbatim row swaps within one group."""
    blockers: list[dict[str, Any]] = []
    base_by_er = {r.excel_row: r for r in base_grp.rows}
    side_by_er = {r.excel_row: r for r in side_grp.rows}

    deleted_ers = [er for er in base_by_er if er not in side_by_er]
    added_ers = [er for er in side_by_er if er not in base_by_er]
    matched_ers = [er for er in base_by_er if er in side_by_er]

    pid_changed_ers = [
        er for er in matched_ers
        if not mmbs.values_equal_exact(side_by_er[er].values.get("個人"), base_by_er[er].values.get("個人"))
    ]

    # 1. PID permutation / cross-assignment across >= 2 changed/deleted rows in the same group.
    #    - Catches swapping two units and renumbering: 23(A->B), 24(B->A).
    #    - Catches shifting >= 2 rows reusing existing numbers: 23(del A), 24(B->A), 25(C->B), 26(add C).
    #    - Allows legitimate single-row replacement: 23(A->NEW) with no deleted rows.
    if len(pid_changed_ers) >= 2:
        pool_base_pids = {
            str(base_by_er[er].values.get("個人", "") or "")
            for er in (*pid_changed_ers, *deleted_ers)
            if str(base_by_er[er].values.get("個人", "") or "")
        }
        cross_hits = [
            er for er in pid_changed_ers
            if str(side_by_er[er].values.get("個人", "") or "") in pool_base_pids
        ]
        if len(cross_hits) >= 2:
            blockers.append(_blocker_dict(
                rel_path,
                f"{side_label} 分组「{base_grp.name}」检测到疑似单位互换或行号重编"
                f"（涉及行号：{sorted(cross_hits)}），无法可靠确定行身份，已阻断",
                group=base_grp.name,
                row_key=f"行{sorted(cross_hits)[0]}",
            ))
            return blockers

    # 1b. Deletion + matched row content/position overwrite (catches duplicate-PID delete+renumber, e.g. del 25, 26->25).
    if deleted_ers:
        del_sigs = {er: _row_values_sig(base_by_er[er], fields) for er in deleted_ers}
        del_pps = {er: _row_pid_pos_sig(base_by_er[er]) for er in deleted_ers}
        for m_er in matched_ers:
            s_row = side_by_er[m_er]
            b_row = base_by_er[m_er]
            m_side_sig = _row_values_sig(s_row, fields)
            m_base_sig = _row_values_sig(b_row, fields)
            if m_side_sig == m_base_sig:
                continue
            m_side_pp = _row_pid_pos_sig(s_row)
            m_base_pp = _row_pid_pos_sig(b_row)
            for del_er in deleted_ers:
                if m_side_sig == del_sigs[del_er] or (
                    del_pps[del_er] is not None
                    and m_side_pp == del_pps[del_er]
                    and m_base_pp != del_pps[del_er]
                ):
                    blockers.append(_blocker_dict(
                        rel_path,
                        f"{side_label} 分组「{base_grp.name}」原版行{del_er} 删除后，"
                        f"行{m_er} 与被删行内容或位置高度重合，疑似行号重编或覆盖原版身份，已阻断",
                        group=base_grp.name,
                        row_key=f"行{m_er}",
                    ))
                    return blockers

    # 2. Single deletion + single matched PID change whose content matches the deleted row verbatim.
    if len(deleted_ers) == 1 and len(pid_changed_ers) == 1:
        del_r = base_by_er[deleted_ers[0]]
        chg_r = side_by_er[pid_changed_ers[0]]
        if _row_values_sig(chg_r, fields) == _row_values_sig(del_r, fields) or (
            _row_pid_pos_sig(del_r) is not None and _row_pid_pos_sig(chg_r) == _row_pid_pos_sig(del_r)
        ):
            blockers.append(_blocker_dict(
                rel_path,
                f"{side_label} 分组「{base_grp.name}」原版行{deleted_ers[0]} 删除后，"
                f"行{pid_changed_ers[0]} 与被删行内容高度重合，疑似行号平移或覆盖原版身份，已阻断",
                group=base_grp.name,
                row_key=f"行{pid_changed_ers[0]}",
            ))
            return blockers

    # 3. Uniform non-zero excel_row shift across >= 2 deleted/changed rows matched to added/changed rows.
    candidate_src_ers = [*deleted_ers, *pid_changed_ers]
    candidate_dst_ers = [*added_ers, *pid_changed_ers]
    if len(candidate_src_ers) >= 2 and len(candidate_dst_ers) >= 2:
        delta_hits: dict[int, set[tuple[int, int]]] = collections.defaultdict(set)
        src_full = {er: _row_values_sig(base_by_er[er], fields) for er in candidate_src_ers}
        src_pp = {er: _row_pid_pos_sig(base_by_er[er]) for er in candidate_src_ers}
        for s_er in candidate_src_ers:
            for d_er in candidate_dst_ers:
                if d_er == s_er:
                    continue
                d_row = side_by_er[d_er]
                if _row_values_sig(d_row, fields) == src_full[s_er] or (
                    src_pp[s_er] is not None and _row_pid_pos_sig(d_row) == src_pp[s_er]
                ):
                    delta_hits[d_er - s_er].add((s_er, d_er))
        for delta, pairs in sorted(delta_hits.items()):
            distinct_src = {s for s, _d in pairs}
            distinct_dst = {d for _s, d in pairs}
            if delta != 0 and len(distinct_src) >= 2 and len(distinct_dst) >= 2:
                blockers.append(_blocker_dict(
                    rel_path,
                    f"{side_label} 分组「{base_grp.name}」检测到疑似批量行号平移（偏移 {delta:+d}，"
                    f"匹配 {sorted(pairs)[:5]}），无法可靠确定行身份，已阻断",
                    group=base_grp.name,
                    row_key=f"行{sorted(distinct_dst)[0]}",
                ))
                return blockers

    # 4. Verbatim full-content swap/cycle among >= 2 modified rows (ignores unrelated edited rows!).
    mod_matched = [
        er for er in matched_ers
        if _row_values_sig(side_by_er[er], fields) != _row_values_sig(base_by_er[er], fields)
    ]
    if len(mod_matched) >= 2:
        base_sigs = {er: _row_values_sig(base_by_er[er], fields) for er in mod_matched}
        side_sigs = {er: _row_values_sig(side_by_er[er], fields) for er in mod_matched}
        by_base_sig: dict[tuple[Any, ...], list[int]] = collections.defaultdict(list)
        for er, bsig in base_sigs.items():
            by_base_sig[bsig].append(er)
        adj: dict[int, set[int]] = {}
        for er in mod_matched:
            targets = {o for o in by_base_sig.get(side_sigs[er], ()) if o != er}
            if targets:
                adj[er] = targets
        # Iteratively prune nodes lacking either an incoming or outgoing edge inside `active`;
        # remaining nodes participate in a verbatim full-row permutation cycle of length >= 2.
        active = set(adj.keys())
        while active:
            out_ok = {u for u in active if any(v in active for v in adj.get(u, ()))}
            in_ok = {v for u in out_ok for v in adj.get(u, ()) if v in out_ok}
            nxt = out_ok & in_ok
            if nxt == active:
                break
            active = nxt
        if len(active) >= 2:
            swapped = sorted(active)
            blockers.append(_blocker_dict(
                rel_path,
                f"{side_label} 分组「{base_grp.name}」检测到多行内容完全互换"
                f"（涉及行号：{swapped}），无法可靠确定单位身份，已阻断",
                group=base_grp.name,
                row_key=f"行{swapped[0]}",
            ))
            return blockers

    return blockers


def validate_dispos_side_against_base(
    base_tbl: gb.Table,
    side_tbl: gb.Table,
    side_label: str,
    rel_path: str,
) -> list[dict[str, Any]]:
    """Verify schema compatibility, exact group order, no cross-group reuse, surviving row order, and no bulk renumbering."""
    blockers: list[dict[str, Any]] = []
    if mmbs.table_schema_exact_sig(base_tbl) != mmbs.table_schema_exact_sig(side_tbl):
        blockers.append(_blocker_dict(
            rel_path,
            f"{side_label} 的 {rel_path}「配置」表结构与原版不兼容，已阻断",
        ))
        return blockers

    base_gnames = [g.name for g in base_tbl.groups]
    side_gnames = [g.name for g in side_tbl.groups]
    if side_gnames != base_gnames:
        added_g = [g for g in side_gnames if g not in base_gnames]
        removed_g = [g for g in base_gnames if g not in side_gnames]
        parts: list[str] = []
        if added_g:
            parts.append(f"新增分组 {added_g[:5]}")
        if removed_g:
            parts.append(f"缺失分组 {removed_g[:5]}")
        if not parts:
            parts.append("分组顺序发生变化")
        blockers.append(_blocker_dict(
            rel_path,
            f"{side_label} 的 {rel_path}「配置」{'、'.join(parts)}（仅允许在原版既有分组内增删单位），已阻断",
        ))
        return blockers

    base_erow_to_grp: dict[int, str] = {}
    for bg in base_tbl.groups:
        for r in bg.rows:
            base_erow_to_grp[r.excel_row] = bg.name

    for bg, sg in zip(base_tbl.groups, side_tbl.groups):
        base_pos = {r.excel_row: i for i, r in enumerate(bg.rows)}
        prev_pos = -1
        for r in sg.rows:
            er = r.excel_row
            owner = base_erow_to_grp.get(er)
            if owner is not None and owner != bg.name:
                blockers.append(_blocker_dict(
                    rel_path,
                    f"{side_label} 分组「{bg.name}」出现原属分组「{owner}」的行号 excel_row={er}"
                    f"（疑似跨组移动或行号复用），已阻断",
                    group=bg.name,
                    row_key=f"行{er}",
                ))
                continue
            if er in base_pos:
                cur_pos = base_pos[er]
                if cur_pos < prev_pos:
                    blockers.append(_blocker_dict(
                        rel_path,
                        f"{side_label} 分组「{bg.name}」原版行相对顺序被重排（行{er} 前移），"
                        f"无法可靠保持原版顺序，已阻断",
                        group=bg.name,
                        row_key=f"行{er}",
                    ))
                prev_pos = cur_pos

        if not any(b.get("group") == bg.name for b in blockers):
            blockers.extend(
                _detect_suspicious_renumbering_or_swap(bg, sg, base_tbl.fields, side_label, rel_path)
            )

    return blockers


# ---------------------------------------------------------------------------
# Gap & Order Planner for Added Rows (Swap-Invariant, Deterministic)
# ---------------------------------------------------------------------------

def _compute_added_gap_intervals(
    base_rows: list[gb.Row],
    side_rows: list[gb.Row],
    base_all_erows: set[int],
) -> dict[int, tuple[int, int, int]]:
    """For each added row `er` in `side_rows`, return `(gap_lo, gap_hi, order_in_side)`."""
    base_pos = {r.excel_row: i for i, r in enumerate(base_rows)}
    n_base = len(base_rows)
    side_base_pos = [base_pos.get(r.excel_row) for r in side_rows]

    out: dict[int, tuple[int, int, int]] = {}
    for i, r in enumerate(side_rows):
        if r.excel_row in base_all_erows:
            continue
        prev_bp = -1
        for j in range(i - 1, -1, -1):
            bp = side_base_pos[j]
            if bp is not None:
                prev_bp = bp
                break
        next_bp = n_base
        for j in range(i + 1, len(side_rows)):
            bp = side_base_pos[j]
            if bp is not None:
                next_bp = bp
                break
        out[r.excel_row] = (prev_bp + 1, next_bp, i)
    return out


def build_added_row_gap_anchor(
    base_rows: list[gb.Row],
    side_rows: list[gb.Row],
    excel_row: int,
    base_all_erows: set[int],
) -> dict[str, Any] | None:
    """Return stable vanilla-row-based gap anchor for an added row (never uses container `idx`)."""
    if excel_row in base_all_erows:
        return None
    target_idx = next((i for i, r in enumerate(side_rows) if r.excel_row == excel_row), None)
    if target_idx is None:
        return None
    base_pos = {r.excel_row: i for i, r in enumerate(base_rows)}
    prev_bp = -1
    prev_er: int | None = None
    for j in range(target_idx - 1, -1, -1):
        bp = base_pos.get(side_rows[j].excel_row)
        if bp is not None:
            prev_bp = bp
            prev_er = side_rows[j].excel_row
            break
    next_bp = len(base_rows)
    next_er: int | None = None
    for j in range(target_idx + 1, len(side_rows)):
        bp = base_pos.get(side_rows[j].excel_row)
        if bp is not None:
            next_bp = bp
            next_er = side_rows[j].excel_row
            break
    return {
        "prev_er": prev_er,
        "next_er": next_er,
        "deleted_between": tuple(base_rows[k].excel_row for k in range(prev_bp + 1, next_bp)),
    }


def _plan_merged_added_gaps(
    base_rows: list[gb.Row],
    a_rows: list[gb.Row],
    b_rows: list[gb.Row],
    base_all_erows: set[int],
    vanilla_possible_survive: dict[int, bool],
    rel_path: str,
    gname: str,
) -> tuple[list[int], dict[int, list[int]], list[int], list[int], list[dict[str, Any]]]:
    """Merge equivalent gaps separated only by unconditionally deleted vanilla rows.

    Returns `(surviving_base_indices, added_by_slot, order_a, order_b, blockers)`.
    """
    gaps_a = _compute_added_gap_intervals(base_rows, a_rows, base_all_erows)
    gaps_b = _compute_added_gap_intervals(base_rows, b_rows, base_all_erows)
    order_a = [r.excel_row for r in a_rows if r.excel_row in gaps_a]
    order_b = [r.excel_row for r in b_rows if r.excel_row in gaps_b]

    surviving_base_indices = [
        k for k, vr in enumerate(base_rows)
        if vanilla_possible_survive.get(vr.excel_row, True)
    ]

    added_by_slot: dict[int, list[int]] = collections.defaultdict(list)
    blockers: list[dict[str, Any]] = []
    for er in sorted(set(gaps_a) | set(gaps_b)):
        in_a = er in gaps_a
        in_b = er in gaps_b
        if in_a and in_b:
            lo_a, hi_a, _oa = gaps_a[er]
            lo_b, hi_b, _ob = gaps_b[er]
            lo = max(lo_a, lo_b)
            hi = min(hi_a, hi_b)
            if lo > hi:
                blockers.append(_blocker_dict(
                    rel_path,
                    f"分组「{gname}」中 A 与 B 新增的同号单位（行{er}）位于不同原版行间隙"
                    f"（Mod A=[{lo_a},{hi_a}]，Mod B=[{lo_b},{hi_b}]），无法可靠对齐，已阻断",
                    group=gname,
                    row_key=f"行{er}",
                ))
                continue
        elif in_a:
            lo, hi, _oa = gaps_a[er]
        else:
            lo, hi, _ob = gaps_b[er]

        if lo < hi:
            surv_anchors = [
                base_rows[k].excel_row
                for k in range(lo, hi)
                if vanilla_possible_survive.get(base_rows[k].excel_row, False)
            ]
            if surv_anchors:
                blockers.append(_blocker_dict(
                    rel_path,
                    f"分组「{gname}」新增行{er} 所在间隙的原版锚点行 {surv_anchors} "
                    f"在一侧被删除而在另一侧可能保留，存在多种插入位置解释，已阻断",
                    group=gname,
                    row_key=f"行{er}",
                ))
                continue
        slot_idx = bisect.bisect_left(surviving_base_indices, lo)
        added_by_slot[slot_idx].append(er)

    return surviving_base_indices, added_by_slot, order_a, order_b, blockers


def _verify_relative_order_constraints(
    rel_path: str,
    gname: str,
    final_erows: list[int],
    side_rows: list[gb.Row],
    side_label: str,
) -> None:
    """Independently verify that `final_erows` preserves every pairwise order of surviving rows from `side_rows`."""
    final_pos = {er: i for i, er in enumerate(final_erows)}
    surv = [r.excel_row for r in side_rows if r.excel_row in final_pos]
    for u, v in zip(surv, surv[1:]):
        if final_pos[u] >= final_pos[v]:
            raise DisposReadbackError(
                f"独立三方回读失败：{rel_path}/{gname} 最终行序违反 {side_label} 相对顺序"
                f"（预期行{u} 在行{v} 之前，实际顺序={final_erows}）"
            )


def _toposort_added_in_gap(
    items: list[int],
    order_a: list[int],
    order_b: list[int],
) -> list[int] | None:
    """Kahn topological sort respecting both A and B constraints; ties break by numeric `excel_row`."""
    item_set = set(items)
    if len(item_set) <= 1:
        return list(items)
    adj: dict[int, set[int]] = {er: set() for er in item_set}
    indeg: dict[int, int] = {er: 0 for er in item_set}

    for seq in (order_a, order_b):
        filtered = [er for er in seq if er in item_set]
        for u, v in zip(filtered, filtered[1:]):
            if v not in adj[u]:
                adj[u].add(v)
                indeg[v] += 1

    heap = [er for er in item_set if indeg[er] == 0]
    heapq.heapify(heap)
    result: list[int] = []
    while heap:
        u = heapq.heappop(heap)
        result.append(u)
        for v in adj[u]:
            indeg[v] -= 1
            if indeg[v] == 0:
                heapq.heappush(heap, v)
    if len(result) != len(item_set):
        return None
    return result


# ---------------------------------------------------------------------------
# Metadata & Conflict Dict Builders
# ---------------------------------------------------------------------------

def _build_base_anchor(base_row: gb.Row | None) -> dict[str, Any] | None:
    if base_row is None:
        return None
    return {
        "excel_row": int(base_row.excel_row),
        "kind_flag": int(base_row.kind_flag),
        "sub_flag": int(base_row.sub_flag),
        "extra_q3": int(base_row.extra_q3),
        "pid": str(base_row.values.get("個人", "") or ""),
        "pos_x": base_row.values.get("配置X"),
        "pos_z": base_row.values.get("配置Z"),
    }


def _row_diff_fields_summary(
    base_row: gb.Row | None,
    a_row: gb.Row | None,
    b_row: gb.Row | None,
    fields: list[gb.FieldDef],
    a_state: str,
    b_state: str,
) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    if base_row is not None and a_row is not None and b_row is not None:
        for f in fields:
            fn = f.unique_name
            bv, av, b_v = base_row.values.get(fn), a_row.values.get(fn), b_row.values.get(fn)
            if not (mmbs.values_equal_exact(bv, av) and mmbs.values_equal_exact(bv, b_v)):
                unit = DISPOS_FIELD_TO_UNIT.get(fn)
                out.append({
                    "field": fn,
                    "field_display": unit[2] if (unit and unit[1] == DISPOS_UNIT_SCALAR) else fn,
                    "base": _fmt_single_val(bv),
                    "a": _fmt_single_val(av),
                    "b": _fmt_single_val(b_v),
                })
        return out
    for f in fields:
        fn = f.unique_name
        av = a_row.values.get(fn) if a_row is not None else None
        b_v = b_row.values.get(fn) if b_row is not None else None
        if a_row is not None and b_row is not None and mmbs.values_equal_exact(av, b_v):
            continue
        if base_row is not None:
            bv = base_row.values.get(fn)
            if a_row is not None and mmbs.values_equal_exact(bv, av) and b_row is None:
                continue
            if b_row is not None and mmbs.values_equal_exact(bv, b_v) and a_row is None:
                continue
            out.append({
                "field": fn,
                "field_display": fn,
                "base": _fmt_single_val(bv),
                "a": DISPOS_DELETED_DISPLAY if a_state == "deleted" else _fmt_single_val(av),
                "b": DISPOS_DELETED_DISPLAY if b_state == "deleted" else _fmt_single_val(b_v),
            })
        else:
            out.append({
                "field": fn,
                "field_display": fn,
                "base": DISPOS_ABSENT_BASE_DISPLAY,
                "a": _fmt_single_val(av),
                "b": _fmt_single_val(b_v),
            })
    return out


def _make_dispos_conflict_dict(
    *,
    rel_path: str,
    group_name: str,
    excel_row: int,
    unit_kind: str,
    unit_id: str,
    unit_label: str,
    member_fields: tuple[str, ...],
    fields: list[gb.FieldDef],
    subtype: str,
    base_row: gb.Row | None,
    a_row: gb.Row | None,
    b_row: gb.Row | None,
    base_state: str,
    a_state: str,
    b_state: str,
    a_gap_anchor: dict[str, Any] | None = None,
    b_gap_anchor: dict[str, Any] | None = None,
    person_name_fn: Callable[[str], str] | None = None,
) -> dict[str, Any]:
    ftype_map = {f.unique_name: f.ftype for f in fields}
    cid = make_dispos_conflict_id(rel_path, group_name, excel_row, unit_kind, unit_id)
    schema_sig = tuple(
        (f.name, f.unique_name, f.ftype, int(f.extra), int(f.size), int(f.offset))
        for f in fields
    )
    snap_base = mmbs.snapshot_row(base_row, fields, is_grouped=True) if base_row is not None else None
    snap_a = mmbs.snapshot_row(a_row, fields, is_grouped=True) if a_row is not None else None
    snap_b = mmbs.snapshot_row(b_row, fields, is_grouped=True) if b_row is not None else None

    def _extract_vals(row: gb.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        if unit_kind == DISPOS_UNIT_ROW:
            return copy.deepcopy(row.values)
        return {fn: copy.deepcopy(row.values.get(fn)) for fn in member_fields}

    b_vals = _extract_vals(base_row)
    a_vals = _extract_vals(a_row)
    b__vals = _extract_vals(b_row)

    def _extract_preview(row: gb.Row | None, state: str) -> Any:
        if state == "absent":
            return DISPOS_ABSENT_BASE_DISPLAY
        if state == "deleted":
            return DISPOS_DELETED_DISPLAY
        if row is None:
            return None
        if unit_kind == DISPOS_UNIT_ROW:
            return {
                "個人": row.values.get("個人", ""),
                "軍": row.values.get("軍"),
                "レベル": row.values.get("レベル"),
                "配置X": row.values.get("配置X"),
                "配置Z": row.values.get("配置Z"),
            }
        if unit_kind == DISPOS_UNIT_GROUP:
            return tuple(copy.deepcopy(row.values.get(fn)) for fn in member_fields)
        return copy.deepcopy(row.values.get(member_fields[0]))

    type_lbl = conflict_subtype_label(subtype)
    reason_map = {
        "same_key_diff_add": f"A 与 B 在分组「{group_name}」新增了相同行号（行{excel_row}）但内容不同的单位，可能代表两个不同单位，请选边或放弃双方新增",
        "del_a_mod_b": f"A 删除了分组「{group_name}」原版行{excel_row}，而 B 修改了该单位，请选择删除、保留 B 或恢复原版",
        "mod_a_del_b": f"A 修改了分组「{group_name}」原版行{excel_row}，而 B 删除了该单位，请选择保留 A、删除或恢复原版",
        "pid_replace_vs_mod": f"分组「{group_name}」原版行{excel_row} 发生换人（個人变更）且另一侧同时修改了该单位，按整行冲突决策以防属性错配",
        "unit_diff": f"A 与 B 将分组「{group_name}」行{excel_row} 的「{unit_label}」修改为不同值，请选择采用 A、采用 B 或恢复原版",
    }

    diff_fields = _row_diff_fields_summary(base_row, a_row, b_row, fields, a_state, b_state) if unit_kind == DISPOS_UNIT_ROW else []
    row_disp_ref = base_row if base_row is not None else (a_row if a_row is not None else b_row)
    row_disp = format_dispos_row_display(row_disp_ref, group_name, excel_row, person_name_fn=person_name_fn)

    dispos_meta: dict[str, Any] = {
        "kind": "dispos",
        "rel_path": rel_path,
        "table": DISPOS_TABLE_NAME,
        "group": group_name,
        "excel_row": int(excel_row),
        "unit_kind": unit_kind,
        "unit_id": unit_id,
        "unit_label": unit_label,
        "member_fields": tuple(member_fields),
        "member_types": tuple((fn, ftype_map.get(fn, "")) for fn in member_fields),
        "schema_sig": schema_sig,
        "conflict_subtype": subtype,
        "conflict_type_label": type_lbl,
        "base_state": base_state,
        "a_state": a_state,
        "b_state": b_state,
        "base_anchor": _build_base_anchor(base_row),
        "a_gap_anchor": a_gap_anchor,
        "b_gap_anchor": b_gap_anchor,
        "base_snapshot": snap_base,
        "a_snapshot": snap_a,
        "b_snapshot": snap_b,
        "base_pid": str(base_row.values.get("個人", "") or "") if base_row is not None else "",
        "a_pid": str(a_row.values.get("個人", "") or "") if a_row is not None else "",
        "b_pid": str(b_row.values.get("個人", "") or "") if b_row is not None else "",
        "base_values": b_vals,
        "a_values": a_vals,
        "b_values": b__vals,
        "diff_fields": diff_fields,
        "drop_base_label": DISPOS_DROP_ADDED_ROW_DISPLAY if base_state == "absent" else "",
        "same_add_warning": subtype == "same_key_diff_add",
    }

    return {
        "conflict_kind": "dispos",
        "conflict_id": cid,
        "table": DISPOS_TABLE_NAME,
        "group": group_name,
        "row": row_disp,
        "row_id": f"er:{int(excel_row)}",
        "field": unit_id if unit_kind != DISPOS_UNIT_ROW else "",
        "field_display": DISPOS_FIELD_ROW_DISPLAY if unit_kind == DISPOS_UNIT_ROW else unit_label,
        "field_type": ftype_map.get(member_fields[0], "") if unit_kind == DISPOS_UNIT_SCALAR else "",
        "base": _extract_preview(base_row, base_state),
        "incoming": _extract_preview(a_row, a_state),
        "ours": _extract_preview(b_row, b_state),
        "base_absent": base_state == "absent",
        "resolvable": True,
        "reason": reason_map.get(subtype, type_lbl),
        "dispos_meta": dispos_meta,
    }


def _emit_auto_event(
    events: list[dict[str, Any]] | None,
    *,
    group_name: str,
    excel_row: int,
    row_display: str,
    field: str,
    field_display: str,
    base_val: Any,
    a_val: Any,
    b_val: Any,
    result_val: Any,
    status: str,
) -> None:
    if events is None:
        return
    events.append({
        "table": DISPOS_TABLE_NAME,
        "group": group_name,
        "row": row_display,
        "row_id": f"er:{int(excel_row)}" if excel_row > 0 else f"grp:{group_name}",
        "field": field,
        "field_display": field_display,
        "base": base_val,
        "incoming": a_val,
        "ours": b_val,
        "result": result_val,
        "status": status,
    })


# ---------------------------------------------------------------------------
# Main 3-Way Merge Engine
# ---------------------------------------------------------------------------

def merge_dispos_three_way(
    base_bf: gb.BinFile,
    inc_bf: gb.BinFile,
    ours_bf: gb.BinFile,
    *,
    rel_path: str,
    a_file_present: bool = True,
    b_file_present: bool = True,
    conflict_resolver: Callable[[dict[str, Any]], str | None] | None = None,
    events: list[dict[str, Any]] | None = None,
    person_name_fn: Callable[[str], str] | None = None,
    return_bin_file: bool = False,
) -> tuple[bytes | None, dict[str, Any]]:
    """3-way merge `GameData/Dispos/*.bin::配置` by unit identity, equipment slots, and AI pairs."""
    conflicts: list[dict[str, Any]] = []
    absent_dispos_rows: dict[str, set[int]] = {}

    eff_inc = inc_bf if a_file_present else base_bf
    eff_ours = ours_bf if b_file_present else base_bf

    # 1. Validate base & present sides independently
    base_tbl, base_blks = validate_dispos_bin_structure(base_bf, "原版", rel_path)
    conflicts.extend(base_blks)
    inc_tbl = base_tbl
    ours_tbl = base_tbl
    if a_file_present:
        inc_tbl, inc_blks = validate_dispos_bin_structure(eff_inc, "Mod A", rel_path)
        conflicts.extend(inc_blks)
    if b_file_present:
        ours_tbl, ours_blks = validate_dispos_bin_structure(eff_ours, "Mod B", rel_path)
        conflicts.extend(ours_blks)

    if base_tbl is None or inc_tbl is None or ours_tbl is None or conflicts:
        out_info: dict[str, Any] = {
            "conflicts": conflicts,
            "preview_write_skipped": True,
            "absent_dispos_rows": absent_dispos_rows,
        }
        if return_bin_file:
            out_info["bin_file"] = copy.deepcopy(base_bf)
        return None, out_info

    # 2. Validate both sides against base (schema, group set/order, cross-group move, order, renumbering)
    if a_file_present:
        conflicts.extend(validate_dispos_side_against_base(base_tbl, inc_tbl, "Mod A", rel_path))
    if b_file_present:
        conflicts.extend(validate_dispos_side_against_base(base_tbl, ours_tbl, "Mod B", rel_path))

    # 3. Resolve header_extra symmetrically
    out_bf = gb.BinFile(tables=[], header_extra=tuple(base_bf.header_extra))
    ma._resolve_bin_header_extra_three_way(
        base_bf, eff_inc, eff_ours, out_bf, conflicts, events=events, rel_path=rel_path
    )

    if conflicts:
        out_info = {
            "conflicts": conflicts,
            "preview_write_skipped": True,
            "absent_dispos_rows": absent_dispos_rows,
        }
        if return_bin_file:
            out_info["bin_file"] = copy.deepcopy(base_bf)
        return None, out_info

    fields = base_tbl.fields
    base_all_erows: set[int] = {r.excel_row for g in base_tbl.groups for r in g.rows}
    inc_added_erow_to_grp: dict[int, str] = {}
    ours_added_erow_to_grp: dict[int, str] = {}
    for g in inc_tbl.groups:
        for r in g.rows:
            if r.excel_row not in base_all_erows:
                inc_added_erow_to_grp[r.excel_row] = g.name
    for g in ours_tbl.groups:
        for r in g.rows:
            if r.excel_row not in base_all_erows:
                ours_added_erow_to_grp[r.excel_row] = g.name

    for er in sorted(set(inc_added_erow_to_grp) & set(ours_added_erow_to_grp)):
        ga, gb_name = inc_added_erow_to_grp[er], ours_added_erow_to_grp[er]
        if ga != gb_name:
            conflicts.append(_blocker_dict(
                rel_path,
                f"A 与 B 在不同分组中新增了相同行号 excel_row={er}（Mod A：「{ga}」，Mod B：「{gb_name}」），"
                f"无法确定归属分组，已阻断",
                group=ga,
                row_key=f"行{er}",
            ))

    if conflicts:
        out_info = {
            "conflicts": conflicts,
            "preview_write_skipped": True,
            "absent_dispos_rows": absent_dispos_rows,
        }
        if return_bin_file:
            out_info["bin_file"] = copy.deepcopy(base_bf)
        return None, out_info

    # 4. Merge each group strictly preserving vanilla group set and order
    out_groups: list[gb.Group] = []
    for gi, (bg, ag, b_g) in enumerate(zip(base_tbl.groups, inc_tbl.groups, ours_tbl.groups)):
        gname = bg.name
        # 4a. Group header metadata 3-way check
        bm = mmbs.group_effective_meta(bg)
        am = mmbs.group_effective_meta(ag)
        b_m = mmbs.group_effective_meta(b_g)
        chosen_gmeta = dict(bm)
        gmeta_blocked = False
        for mfld in ("sub_flag", "excel_row", "extra_q3"):
            bv, av, b_v = bm[mfld], am[mfld], b_m[mfld]
            if av == b_v:
                chosen_gmeta[mfld] = av
                if av != bv:
                    _emit_auto_event(
                        events, group_name=gname, excel_row=0, row_display=gname,
                        field=f"group_meta.{mfld}", field_display=f"分组头 {mfld}",
                        base_val=bv, a_val=av, b_val=b_v, result_val=av, status="auto_same",
                    )
            elif av == bv:
                chosen_gmeta[mfld] = b_v
                _emit_auto_event(
                    events, group_name=gname, excel_row=0, row_display=gname,
                    field=f"group_meta.{mfld}", field_display=f"分组头 {mfld}",
                    base_val=bv, a_val=av, b_val=b_v, result_val=b_v, status="auto_b",
                )
            elif b_v == bv:
                chosen_gmeta[mfld] = av
                _emit_auto_event(
                    events, group_name=gname, excel_row=0, row_display=gname,
                    field=f"group_meta.{mfld}", field_display=f"分组头 {mfld}",
                    base_val=bv, a_val=av, b_val=b_v, result_val=av, status="auto_a",
                )
            else:
                conflicts.append(_blocker_dict(
                    rel_path,
                    f"分组「{gname}」的组头元数据 {mfld} 在 A 与 B 中修改不一致（原版={bv}，Mod A={av}，Mod B={b_v}），"
                    f"无法无损自动合并，已阻断",
                    group=gname,
                ))
                gmeta_blocked = True

        if gmeta_blocked:
            out_groups.append(copy.deepcopy(bg))
            continue

        base_by_er = {r.excel_row: r for r in bg.rows}
        inc_by_er = {r.excel_row: r for r in ag.rows}
        ours_by_er = {r.excel_row: r for r in b_g.rows}

        # Determine which vanilla rows can possibly survive (used to check deleted-anchor ambiguity)
        vanilla_possible_survive: dict[int, bool] = {}
        for vr in bg.rows:
            er = vr.excel_row
            ar = inc_by_er.get(er)
            br = ours_by_er.get(er)
            if ar is None and br is None:
                vanilla_possible_survive[er] = False
            elif ar is None and br is not None:
                vanilla_possible_survive[er] = not mmbs.row_equal_exact(br, vr, fields, is_grouped=True)
            elif br is None and ar is not None:
                vanilla_possible_survive[er] = not mmbs.row_equal_exact(ar, vr, fields, is_grouped=True)
            else:
                vanilla_possible_survive[er] = True

        # 4b. Plan added rows by merging equivalent gaps separated only by unconditionally deleted vanilla rows
        surviving_base_indices, added_by_slot, order_a, order_b, gap_blockers = _plan_merged_added_gaps(
            bg.rows, ag.rows, b_g.rows, base_all_erows, vanilla_possible_survive, rel_path, gname
        )
        if gap_blockers:
            conflicts.extend(gap_blockers)
            out_groups.append(copy.deepcopy(bg))
            continue

        # Helper to process one added slot `er`
        def _resolve_added_row(er: int) -> gb.Row | None:
            ar = inc_by_er.get(er)
            br = ours_by_er.get(er)
            if ar is not None and br is None:
                disp = format_dispos_row_display(ar, gname, er, person_name_fn=person_name_fn)
                _emit_auto_event(
                    events, group_name=gname, excel_row=er, row_display=disp,
                    field="", field_display=DISPOS_FIELD_ROW_DISPLAY,
                    base_val=DISPOS_ABSENT_BASE_DISPLAY, a_val=format_dispos_unit_value(DISPOS_UNIT_ROW, (), ar.values, compact=True),
                    b_val="（未新增）", result_val=f"新增单位：行{er}", status="row_add_a",
                )
                return copy.deepcopy(ar)
            if br is not None and ar is None:
                disp = format_dispos_row_display(br, gname, er, person_name_fn=person_name_fn)
                _emit_auto_event(
                    events, group_name=gname, excel_row=er, row_display=disp,
                    field="", field_display=DISPOS_FIELD_ROW_DISPLAY,
                    base_val=DISPOS_ABSENT_BASE_DISPLAY, a_val="（未新增）",
                    b_val=format_dispos_unit_value(DISPOS_UNIT_ROW, (), br.values, compact=True),
                    result_val=f"新增单位：行{er}", status="row_add_b",
                )
                return copy.deepcopy(br)
            assert ar is not None and br is not None
            if mmbs.row_equal_exact(ar, br, fields, is_grouped=True):
                disp = format_dispos_row_display(ar, gname, er, person_name_fn=person_name_fn)
                _emit_auto_event(
                    events, group_name=gname, excel_row=er, row_display=disp,
                    field="", field_display=DISPOS_FIELD_ROW_DISPLAY,
                    base_val=DISPOS_ABSENT_BASE_DISPLAY,
                    a_val=format_dispos_unit_value(DISPOS_UNIT_ROW, (), ar.values, compact=True),
                    b_val=format_dispos_unit_value(DISPOS_UNIT_ROW, (), br.values, compact=True),
                    result_val=f"同值新增去重：行{er}", status="row_add_same",
                )
                return copy.deepcopy(ar)

            cdict = _make_dispos_conflict_dict(
                rel_path=rel_path, group_name=gname, excel_row=er,
                unit_kind=DISPOS_UNIT_ROW, unit_id="", unit_label=DISPOS_FIELD_ROW_DISPLAY,
                member_fields=(), fields=fields, subtype="same_key_diff_add",
                base_row=None, a_row=ar, b_row=br,
                base_state="absent", a_state="present", b_state="present",
                a_gap_anchor=build_added_row_gap_anchor(bg.rows, ag.rows, er, base_all_erows),
                b_gap_anchor=build_added_row_gap_anchor(bg.rows, b_g.rows, er, base_all_erows),
                person_name_fn=person_name_fn,
            )
            ch = conflict_resolver(cdict) if conflict_resolver is not None else None
            if ch == CHOICE_A:
                return copy.deepcopy(ar)
            if ch == CHOICE_B:
                return copy.deepcopy(br)
            if ch == CHOICE_BASE:
                absent_dispos_rows.setdefault(gname, set()).add(er)
                return None
            conflicts.append(cdict)
            return None

        # Helper to process one vanilla row `vr`
        def _resolve_vanilla_row(vr: gb.Row) -> gb.Row | None:
            er = vr.excel_row
            ar = inc_by_er.get(er)
            br = ours_by_er.get(er)
            disp = format_dispos_row_display(vr, gname, er, person_name_fn=person_name_fn)

            # Deletion combinations
            if ar is None and br is None:
                _emit_auto_event(
                    events, group_name=gname, excel_row=er, row_display=disp,
                    field="", field_display=DISPOS_FIELD_ROW_DISPLAY,
                    base_val=format_dispos_unit_value(DISPOS_UNIT_ROW, (), vr.values, compact=True),
                    a_val=DISPOS_DELETED_DISPLAY, b_val=DISPOS_DELETED_DISPLAY,
                    result_val=f"删除单位：行{er}", status="row_del_same",
                )
                absent_dispos_rows.setdefault(gname, set()).add(er)
                return None

            if ar is None and br is not None:
                if mmbs.row_equal_exact(br, vr, fields, is_grouped=True):
                    _emit_auto_event(
                        events, group_name=gname, excel_row=er, row_display=disp,
                        field="", field_display=DISPOS_FIELD_ROW_DISPLAY,
                        base_val=format_dispos_unit_value(DISPOS_UNIT_ROW, (), vr.values, compact=True),
                        a_val=DISPOS_DELETED_DISPLAY, b_val="沿用原版",
                        result_val=f"删除单位：行{er}", status="row_del_a",
                    )
                    absent_dispos_rows.setdefault(gname, set()).add(er)
                    return None
                cdict = _make_dispos_conflict_dict(
                    rel_path=rel_path, group_name=gname, excel_row=er,
                    unit_kind=DISPOS_UNIT_ROW, unit_id="", unit_label=DISPOS_FIELD_ROW_DISPLAY,
                    member_fields=(), fields=fields, subtype="del_a_mod_b",
                    base_row=vr, a_row=None, b_row=br,
                    base_state="present", a_state="deleted", b_state="present",
                    person_name_fn=person_name_fn,
                )
                ch = conflict_resolver(cdict) if conflict_resolver is not None else None
                if ch == CHOICE_A:
                    absent_dispos_rows.setdefault(gname, set()).add(er)
                    return None
                if ch == CHOICE_B:
                    return copy.deepcopy(br)
                if ch == CHOICE_BASE:
                    return copy.deepcopy(vr)
                conflicts.append(cdict)
                return copy.deepcopy(vr)

            if br is None and ar is not None:
                if mmbs.row_equal_exact(ar, vr, fields, is_grouped=True):
                    _emit_auto_event(
                        events, group_name=gname, excel_row=er, row_display=disp,
                        field="", field_display=DISPOS_FIELD_ROW_DISPLAY,
                        base_val=format_dispos_unit_value(DISPOS_UNIT_ROW, (), vr.values, compact=True),
                        a_val="沿用原版", b_val=DISPOS_DELETED_DISPLAY,
                        result_val=f"删除单位：行{er}", status="row_del_b",
                    )
                    absent_dispos_rows.setdefault(gname, set()).add(er)
                    return None
                cdict = _make_dispos_conflict_dict(
                    rel_path=rel_path, group_name=gname, excel_row=er,
                    unit_kind=DISPOS_UNIT_ROW, unit_id="", unit_label=DISPOS_FIELD_ROW_DISPLAY,
                    member_fields=(), fields=fields, subtype="mod_a_del_b",
                    base_row=vr, a_row=ar, b_row=None,
                    base_state="present", a_state="present", b_state="deleted",
                    person_name_fn=person_name_fn,
                )
                ch = conflict_resolver(cdict) if conflict_resolver is not None else None
                if ch == CHOICE_A:
                    return copy.deepcopy(ar)
                if ch == CHOICE_B:
                    absent_dispos_rows.setdefault(gname, set()).add(er)
                    return None
                if ch == CHOICE_BASE:
                    return copy.deepcopy(vr)
                conflicts.append(cdict)
                return copy.deepcopy(vr)

            assert ar is not None and br is not None
            # Fast skip if all three rows identical
            if mmbs.row_equal_exact(ar, vr, fields, is_grouped=True) and mmbs.row_equal_exact(br, vr, fields, is_grouped=True):
                return copy.deepcopy(vr)

            # Check unit identity replacement rule:
            # If one side changes 個人 and the other side modifies ANY field/meta differently (unless both changed 個人 to same new PID),
            # escalate the entire row to a single whole-row conflict so old unit's gear/AI never leaks onto the new unit.
            a_pid_chg = not mmbs.values_equal_exact(ar.values.get("個人"), vr.values.get("個人"))
            b_pid_chg = not mmbs.values_equal_exact(br.values.get("個人"), vr.values.get("個人"))
            a_any_chg = not mmbs.row_equal_exact(ar, vr, fields, is_grouped=True)
            b_any_chg = not mmbs.row_equal_exact(br, vr, fields, is_grouped=True)
            same_new_pid = a_pid_chg and b_pid_chg and mmbs.values_equal_exact(ar.values.get("個人"), br.values.get("個人"))
            if (a_pid_chg or b_pid_chg) and not same_new_pid:
                if (a_pid_chg and b_any_chg) or (b_pid_chg and a_any_chg):
                    cdict = _make_dispos_conflict_dict(
                        rel_path=rel_path, group_name=gname, excel_row=er,
                        unit_kind=DISPOS_UNIT_ROW, unit_id="", unit_label=DISPOS_FIELD_ROW_DISPLAY,
                        member_fields=(), fields=fields, subtype="pid_replace_vs_mod",
                        base_row=vr, a_row=ar, b_row=br,
                        base_state="present", a_state="present", b_state="present",
                        person_name_fn=person_name_fn,
                    )
                    ch = conflict_resolver(cdict) if conflict_resolver is not None else None
                    if ch == CHOICE_A:
                        return copy.deepcopy(ar)
                    if ch == CHOICE_B:
                        return copy.deepcopy(br)
                    if ch == CHOICE_BASE:
                        return copy.deepcopy(vr)
                    conflicts.append(cdict)
                    return copy.deepcopy(vr)

            # Row effective metadata 3-way check (`kind_flag`, `sub_flag`, `extra_q3`; `key` already verified == gname)
            out_row = copy.deepcopy(vr)
            for mfld in ("kind_flag", "sub_flag", "extra_q3"):
                bv, av, b_v = getattr(vr, mfld), getattr(ar, mfld), getattr(br, mfld)
                if av == b_v:
                    setattr(out_row, mfld, av)
                    if av != bv:
                        _emit_auto_event(
                            events, group_name=gname, excel_row=er, row_display=disp,
                            field=f"row_meta.{mfld}", field_display=f"行元数据 {mfld}",
                            base_val=bv, a_val=av, b_val=b_v, result_val=av, status="auto_same",
                        )
                elif av == bv:
                    setattr(out_row, mfld, b_v)
                    _emit_auto_event(
                        events, group_name=gname, excel_row=er, row_display=disp,
                        field=f"row_meta.{mfld}", field_display=f"行元数据 {mfld}",
                        base_val=bv, a_val=av, b_val=b_v, result_val=b_v, status="auto_b",
                    )
                elif b_v == bv:
                    setattr(out_row, mfld, av)
                    _emit_auto_event(
                        events, group_name=gname, excel_row=er, row_display=disp,
                        field=f"row_meta.{mfld}", field_display=f"行元数据 {mfld}",
                        base_val=bv, a_val=av, b_val=b_v, result_val=av, status="auto_a",
                    )
                else:
                    conflicts.append(_blocker_dict(
                        rel_path,
                        f"分组「{gname}」行{er} 的有效元数据 {mfld} 在 A 与 B 中修改不一致"
                        f"（原版={bv}，Mod A={av}，Mod B={b_v}），无法无损自动合并，已阻断",
                        group=gname,
                        row_key=f"行{er}",
                    ))

            # Merge all 30 independent minimum-safe decision units covering all 42 fields
            for uid, ukind, ulabel, mfields in DISPOS_DECISION_UNITS:
                if ukind == DISPOS_UNIT_SCALAR:
                    fn = mfields[0]
                    bv, av, b_v = vr.values.get(fn), ar.values.get(fn), br.values.get(fn)
                    a_eq_b = mmbs.values_equal_exact(av, b_v)
                    a_eq_base = mmbs.values_equal_exact(av, bv)
                    b_eq_base = mmbs.values_equal_exact(b_v, bv)
                    if a_eq_base and b_eq_base:
                        continue
                    if a_eq_b:
                        out_row.values[fn] = copy.deepcopy(av)
                        _emit_auto_event(
                            events, group_name=gname, excel_row=er, row_display=disp,
                            field=fn, field_display=ulabel,
                            base_val=bv, a_val=av, b_val=b_v, result_val=av, status="auto_same",
                        )
                        continue
                    if a_eq_base:
                        out_row.values[fn] = copy.deepcopy(b_v)
                        _emit_auto_event(
                            events, group_name=gname, excel_row=er, row_display=disp,
                            field=fn, field_display=ulabel,
                            base_val=bv, a_val=av, b_val=b_v, result_val=b_v, status="auto_b",
                        )
                        continue
                    if b_eq_base:
                        out_row.values[fn] = copy.deepcopy(av)
                        _emit_auto_event(
                            events, group_name=gname, excel_row=er, row_display=disp,
                            field=fn, field_display=ulabel,
                            base_val=bv, a_val=av, b_val=b_v, result_val=av, status="auto_a",
                        )
                        continue
                else:
                    bt = tuple(vr.values.get(fn) for fn in mfields)
                    at = tuple(ar.values.get(fn) for fn in mfields)
                    b_t = tuple(br.values.get(fn) for fn in mfields)
                    a_eq_b = all(mmbs.values_equal_exact(x, y) for x, y in zip(at, b_t))
                    a_eq_base = all(mmbs.values_equal_exact(x, y) for x, y in zip(at, bt))
                    b_eq_base = all(mmbs.values_equal_exact(x, y) for x, y in zip(b_t, bt))
                    if a_eq_base and b_eq_base:
                        continue
                    if a_eq_b:
                        for fn, val in zip(mfields, at):
                            out_row.values[fn] = copy.deepcopy(val)
                        _emit_auto_event(
                            events, group_name=gname, excel_row=er, row_display=disp,
                            field=uid, field_display=ulabel,
                            base_val=bt, a_val=at, b_val=b_t, result_val=at, status="auto_same",
                        )
                        continue
                    if a_eq_base:
                        for fn, val in zip(mfields, b_t):
                            out_row.values[fn] = copy.deepcopy(val)
                        _emit_auto_event(
                            events, group_name=gname, excel_row=er, row_display=disp,
                            field=uid, field_display=ulabel,
                            base_val=bt, a_val=at, b_val=b_t, result_val=b_t, status="auto_b",
                        )
                        continue
                    if b_eq_base:
                        for fn, val in zip(mfields, at):
                            out_row.values[fn] = copy.deepcopy(val)
                        _emit_auto_event(
                            events, group_name=gname, excel_row=er, row_display=disp,
                            field=uid, field_display=ulabel,
                            base_val=bt, a_val=at, b_val=b_t, result_val=at, status="auto_a",
                        )
                        continue

                cdict = _make_dispos_conflict_dict(
                    rel_path=rel_path, group_name=gname, excel_row=er,
                    unit_kind=ukind, unit_id=uid, unit_label=ulabel,
                    member_fields=mfields, fields=fields, subtype="unit_diff",
                    base_row=vr, a_row=ar, b_row=br,
                    base_state="present", a_state="present", b_state="present",
                    person_name_fn=person_name_fn,
                )
                ch = conflict_resolver(cdict) if conflict_resolver is not None else None
                if ch == CHOICE_A:
                    for fn in mfields:
                        out_row.values[fn] = copy.deepcopy(ar.values.get(fn))
                elif ch == CHOICE_B:
                    for fn in mfields:
                        out_row.values[fn] = copy.deepcopy(br.values.get(fn))
                elif ch == CHOICE_BASE:
                    for fn in mfields:
                        out_row.values[fn] = copy.deepcopy(vr.values.get(fn))
                else:
                    conflicts.append(cdict)

            return out_row

        # Assemble final rows using merged surviving gaps while still emitting auto-delete events
        merged_rows: list[gb.Row] = []
        emitted_slots: set[int] = set()
        for gap_k in range(len(bg.rows) + 1):
            slot_idx = bisect.bisect_left(surviving_base_indices, gap_k)
            if slot_idx not in emitted_slots:
                emitted_slots.add(slot_idx)
                slot_ers = added_by_slot.get(slot_idx)
                if slot_ers:
                    if conflict_resolver is not None:
                        # Export mode: determine surviving added rows FIRST so BASE-dropped rows
                        # never introduce spurious ordering constraints between remaining rows.
                        kept_by_er: dict[int, gb.Row] = {}
                        for er in sorted(slot_ers):
                            rr = _resolve_added_row(er)
                            if rr is not None:
                                kept_by_er[er] = rr
                        ordered_ers = _toposort_added_in_gap(list(kept_by_er.keys()), order_a, order_b)
                        if ordered_ers is None:
                            conflicts.append(_blocker_dict(
                                rel_path,
                                f"分组「{gname}」同一合并间隙内保留新增行 {sorted(kept_by_er)} 在 A 与 B 中的相对顺序存在冲突，"
                                f"无法共同满足，已阻断",
                                group=gname,
                                row_key=f"行{sorted(kept_by_er)[0]}",
                            ))
                        else:
                            for er in ordered_ers:
                                merged_rows.append(kept_by_er[er])
                    else:
                        ordered_ers = _toposort_added_in_gap(slot_ers, order_a, order_b)
                        if ordered_ers is None:
                            conflicts.append(_blocker_dict(
                                rel_path,
                                f"分组「{gname}」同一合并间隙内新增行 {sorted(slot_ers)} 在 A 与 B 中的相对顺序存在冲突，"
                                f"无法共同满足，已阻断",
                                group=gname,
                                row_key=f"行{sorted(slot_ers)[0]}",
                            ))
                        else:
                            for er in ordered_ers:
                                rr = _resolve_added_row(er)
                                if rr is not None:
                                    merged_rows.append(rr)
            if gap_k < len(bg.rows):
                rr = _resolve_vanilla_row(bg.rows[gap_k])
                if rr is not None:
                    merged_rows.append(rr)

        # Renumber sequential container `idx` while preserving original `excel_row` and effective metadata
        for ri, r in enumerate(merged_rows):
            r.idx = ri

        out_groups.append(gb.Group(
            name=gname,
            idx=gi,
            sub_flag=chosen_gmeta["sub_flag"],
            excel_row=chosen_gmeta["excel_row"],
            extra_q3=chosen_gmeta["extra_q3"],
            rows=merged_rows,
        ))

    out_tbl = gb.Table(
        name=base_tbl.name,
        version=base_tbl.version,
        kind=base_tbl.kind,
        row_size=base_tbl.row_size,
        fields=copy.deepcopy(base_tbl.fields),
        groups=out_groups,
    )
    out_bf.tables = [out_tbl]

    has_blockers = any(not c.get("resolvable") for c in conflicts)
    omitted = (not conflicts) and mmbs.bins_structurally_equal_exact(base_bf, out_bf)

    write_error: str | None = None
    blob: bytes | None = None
    if not has_blockers:
        try:
            blob = gb.write_bin(out_bf)
        except Exception as exc:
            write_error = str(exc)

    info: dict[str, Any] = {
        "conflicts": conflicts,
        "omitted": omitted,
        "write_error": write_error,
        "preview_write_skipped": bool(has_blockers or write_error is not None),
        "absent_dispos_rows": absent_dispos_rows,
    }
    if return_bin_file:
        info["bin_file"] = out_bf
    return blob, info


# ---------------------------------------------------------------------------
# Independent Disk Readback Verification
# ---------------------------------------------------------------------------

def verify_dispos_file_absent_rows(
    rel_path: str,
    rb_bf: gb.BinFile,
    absent_dispos_rows: dict[str, set[int]],
) -> None:
    """Verify deleted/BASE-dropped Dispos `excel_row`s are truly absent and all `excel_row`s stay file-unique."""
    tbl = rb_bf.table(DISPOS_TABLE_NAME)
    if tbl is None or tbl.kind != DISPOS_TABLE_KIND:
        raise DisposReadbackError(f"Dispos 回读核对失败：{rel_path} 缺少「配置」分组表")
    seen_er: dict[int, str] = {}
    for gi, grp in enumerate(tbl.groups):
        if grp.idx != gi:
            raise DisposReadbackError(
                f"Dispos 回读核对失败：{rel_path}/{grp.name} 分组索引 idx={grp.idx} != {gi}"
            )
        abs_set = absent_dispos_rows.get(grp.name) or set()
        for ri, row in enumerate(grp.rows):
            if row.idx != ri:
                raise DisposReadbackError(
                    f"Dispos 回读核对失败：{rel_path}/{grp.name}[行{row.excel_row}] 组内索引 idx={row.idx} != {ri}"
                )
            if row.key != grp.name:
                raise DisposReadbackError(
                    f"Dispos 回读核对失败：{rel_path}/{grp.name}[行{row.excel_row}] row.key={row.key!r} != {grp.name!r}"
                )
            if row.excel_row in abs_set:
                raise DisposReadbackError(
                    f"Dispos 回读核对失败：{rel_path}/{grp.name} 中已删除或不保留的行{row.excel_row} 被复活"
                )
            if row.excel_row in seen_er:
                raise DisposReadbackError(
                    f"Dispos 回读核对失败：{rel_path} 出现重复行号 excel_row={row.excel_row}"
                    f"（分组「{seen_er[row.excel_row]}」与「{grp.name}」）"
                )
            seen_er[row.excel_row] = grp.name


def verify_dispos_choices_readback(
    plan_conflicts: dict[str, Any],
    choices: dict[str, str],
    readback_bins: dict[str, gb.BinFile],
    load_vanilla_bin: Callable[[str], gb.BinFile | None],
) -> None:
    """Independently verify every Dispos conflict decision against analysis-time frozen snapshots."""
    van_cache: dict[str, gb.BinFile] = {}

    def _get_disk_bf(rel_path: str) -> gb.BinFile:
        if rel_path in readback_bins:
            return readback_bins[rel_path]
        if rel_path not in van_cache:
            vbf = load_vanilla_bin(rel_path)
            if vbf is None:
                raise DisposReadbackError(f"独立 Dispos 决策回读失败：找不到 {rel_path}")
            van_cache[rel_path] = vbf
        return van_cache[rel_path]

    for cid, citem in plan_conflicts.items():
        dmeta = getattr(citem, "dispos_meta", None)
        if not isinstance(dmeta, dict):
            continue
        ch = choices.get(cid)
        if ch == CHOICE_A:
            exp_snap = dmeta.get("a_snapshot")
            exp_vals = dmeta.get("a_values")
            exp_state = str(dmeta.get("a_state") or "present")
        elif ch == CHOICE_B:
            exp_snap = dmeta.get("b_snapshot")
            exp_vals = dmeta.get("b_values")
            exp_state = str(dmeta.get("b_state") or "present")
        elif ch == CHOICE_BASE:
            exp_snap = dmeta.get("base_snapshot")
            exp_vals = dmeta.get("base_values")
            exp_state = str(dmeta.get("base_state") or "present")
        else:
            raise DisposReadbackError(f"独立 Dispos 决策回读失败：冲突 {cid} 选择值非法 ({ch!r})")

        rel_path = citem.rel_path
        gname = str(dmeta.get("group") or citem.group)
        er = int(dmeta.get("excel_row") or 0)
        ukind = str(dmeta.get("unit_kind") or DISPOS_UNIT_SCALAR)
        mfields = tuple(dmeta.get("member_fields") or ())
        rb_bf = _get_disk_bf(rel_path)
        tbl = rb_bf.table(DISPOS_TABLE_NAME)
        if tbl is None or tbl.kind != DISPOS_TABLE_KIND:
            raise DisposReadbackError(f"独立 Dispos 决策回读失败：{rel_path} 缺少「配置」分组表")
        grp = next((g for g in tbl.groups if g.name == gname), None)
        if grp is None:
            raise DisposReadbackError(f"独立 Dispos 决策回读失败：{rel_path} 缺少分组「{gname}」")

        matches = [r for r in grp.rows if r.excel_row == er]
        if exp_state in ("absent", "deleted") or exp_snap is None:
            if matches:
                raise DisposReadbackError(
                    f"独立 Dispos 决策回读失败：{rel_path}/{gname} 中已选删除或不保留的行{er} 仍存在"
                )
            continue

        if len(matches) != 1:
            raise DisposReadbackError(
                f"独立 Dispos 决策回读失败：{rel_path}/{gname} 中行{er} 出现 {len(matches)} 次（预期 1 次）"
            )
        act_row = matches[0]
        if ukind == DISPOS_UNIT_ROW:
            exp_meta = dict(exp_snap.get("metadata") or {})
            exp_meta.pop("idx", None)
            act_meta = mmbs.row_effective_meta(act_row, is_grouped=True)
            if act_meta != exp_meta:
                raise DisposReadbackError(
                    f"独立 Dispos 决策回读失败：{rel_path}/{gname}[行{er}] 有效元数据不一致"
                    f"（预期={exp_meta!r}，实际={act_meta!r}）"
                )
            snap_vals = exp_snap.get("values") or {}
            for f in tbl.fields:
                fn = f.unique_name
                if not mmbs.values_equal_exact(act_row.values.get(fn), snap_vals.get(fn)):
                    raise DisposReadbackError(
                        f"独立 Dispos 决策回读失败：{rel_path}/{gname}[行{er}] 字段「{fn}」"
                        f"预期={snap_vals.get(fn)!r}，实际={act_row.values.get(fn)!r}"
                    )
        else:
            if not isinstance(exp_vals, dict):
                raise DisposReadbackError(
                    f"独立 Dispos 决策回读失败：{rel_path}/{gname}[行{er}] 缺少预期决策值快照"
                )
            for fn in mfields:
                if not mmbs.values_equal_exact(act_row.values.get(fn), exp_vals.get(fn)):
                    raise DisposReadbackError(
                        f"独立 Dispos 决策回读失败：{rel_path}/{gname}[行{er}] 成员字段「{fn}」"
                        f"预期={exp_vals.get(fn)!r}，实际={act_row.values.get(fn)!r}"
                    )


def verify_dispos_against_three_way_inputs(
    rel_path: str,
    staged_path: Path,
    van_bf: gb.BinFile,
    a_bf: gb.BinFile,
    b_bf: gb.BinFile,
    choices: dict[str, str],
    *,
    a_file_present: bool,
    b_file_present: bool,
) -> gb.BinFile | None:
    """Independently verify staged disk Dispos BIN directly from original 3-way inputs & choices.

    NEVER trusts `merge_dispos_three_way`'s returned `bin_file` or `blob`. Covers:
    - `header_extra`, table count/schema exact sig, group set/order/idx/metadata
    - auto-merged fields & composites, unmodified rows & fields, user-selected conflicts
    - row additions, deletions, BASE-drops (explicit absence), gap order, sequential `idx`, metadata
    - fast-path copies and omitted (`reverted_paths`) zero-residue verification.
    """
    eff_a = a_bf if a_file_present else van_bf
    eff_b = b_bf if b_file_present else van_bf

    base_tbl, base_blks = validate_dispos_bin_structure(van_bf, "原版", rel_path)
    if base_tbl is None or base_blks:
        raise DisposReadbackError(f"独立三方回读失败：{rel_path} 原版结构无效：{base_blks[:2]}")
    a_tbl = base_tbl
    b_tbl = base_tbl
    if a_file_present:
        a_tbl, a_blks = validate_dispos_bin_structure(eff_a, "Mod A", rel_path)
        if a_tbl is None or a_blks:
            raise DisposReadbackError(f"独立三方回读失败：{rel_path} Mod A 结构无效：{a_blks[:2]}")
        s_blks = validate_dispos_side_against_base(base_tbl, a_tbl, "Mod A", rel_path)
        if s_blks:
            raise DisposReadbackError(f"独立三方回读失败：{rel_path} Mod A 与原版不兼容：{s_blks[:2]}")
    if b_file_present:
        b_tbl, b_blks = validate_dispos_bin_structure(eff_b, "Mod B", rel_path)
        if b_tbl is None or b_blks:
            raise DisposReadbackError(f"独立三方回读失败：{rel_path} Mod B 结构无效：{b_blks[:2]}")
        s_blks = validate_dispos_side_against_base(base_tbl, b_tbl, "Mod B", rel_path)
        if s_blks:
            raise DisposReadbackError(f"独立三方回读失败：{rel_path} Mod B 与原版不兼容：{s_blks[:2]}")

    # Independently resolve expected `header_extra`
    b_hdr = tuple(van_bf.header_extra)
    a_hdr = tuple(eff_a.header_extra)
    o_hdr = tuple(eff_b.header_extra)
    if a_hdr == o_hdr:
        exp_hdr = a_hdr
    elif a_hdr == b_hdr and mmbs.bins_structurally_equal_exact(van_bf, eff_a):
        exp_hdr = o_hdr
    elif o_hdr == b_hdr and mmbs.bins_structurally_equal_exact(van_bf, eff_b):
        exp_hdr = a_hdr
    else:
        raise DisposReadbackError(
            f"独立三方回读失败：{rel_path} header_extra 分歧（原版={b_hdr}，A={a_hdr}，B={o_hdr}）"
        )

    fields = base_tbl.fields
    base_all_erows = {r.excel_row for g in base_tbl.groups for r in g.rows}
    exp_groups: list[gb.Group] = []
    exp_absent: dict[str, set[int]] = {}

    def _pick_meta(b_val: int, a_val: int, o_val: int, label: str) -> int:
        if a_val == o_val:
            return a_val
        if a_val == b_val:
            return o_val
        if o_val == b_val:
            return a_val
        raise DisposReadbackError(
            f"独立三方回读失败：{rel_path} {label} 分歧（原版={b_val}，A={a_val}，B={o_val}）"
        )

    for gi, (bg, ag, og) in enumerate(zip(base_tbl.groups, a_tbl.groups, b_tbl.groups)):
        gname = bg.name
        exp_g_sub = _pick_meta(bg.sub_flag, ag.sub_flag, og.sub_flag, f"{gname}.sub_flag")
        exp_g_er = _pick_meta(bg.excel_row, ag.excel_row, og.excel_row, f"{gname}.excel_row")
        exp_g_q3 = _pick_meta(bg.extra_q3, ag.extra_q3, og.extra_q3, f"{gname}.extra_q3")

        a_by_er = {r.excel_row: r for r in ag.rows}
        b_by_er = {r.excel_row: r for r in og.rows}

        van_poss: dict[int, bool] = {}
        for vr in bg.rows:
            ar_chk = a_by_er.get(vr.excel_row)
            br_chk = b_by_er.get(vr.excel_row)
            if ar_chk is None and br_chk is None:
                van_poss[vr.excel_row] = False
            elif ar_chk is None and br_chk is not None:
                van_poss[vr.excel_row] = not mmbs.row_equal_exact(br_chk, vr, fields, is_grouped=True)
            elif br_chk is None and ar_chk is not None:
                van_poss[vr.excel_row] = not mmbs.row_equal_exact(ar_chk, vr, fields, is_grouped=True)
            else:
                van_poss[vr.excel_row] = True

        surv_indices, added_by_slot, ord_a, ord_b, gap_blks = _plan_merged_added_gaps(
            bg.rows, ag.rows, og.rows, base_all_erows, van_poss, rel_path, gname
        )
        if gap_blks:
            raise DisposReadbackError(f"独立三方回读失败：{gap_blks[0]['reason']}")

        exp_rows: list[gb.Row] = []
        abs_set: set[int] = set()
        emitted_slots: set[int] = set()

        for gap_k in range(len(bg.rows) + 1):
            slot_idx = bisect.bisect_left(surv_indices, gap_k)
            if slot_idx not in emitted_slots:
                emitted_slots.add(slot_idx)
                slot_ers = added_by_slot.get(slot_idx)
                if slot_ers:
                    # Resolve surviving added rows FIRST so BASE-dropped rows do not impose ordering constraints.
                    kept_by_er_exp: dict[int, gb.Row] = {}
                    for er in sorted(slot_ers):
                        ar = a_by_er.get(er)
                        br = b_by_er.get(er)
                        if ar is not None and br is None:
                            kept_by_er_exp[er] = copy.deepcopy(ar)
                        elif br is not None and ar is None:
                            kept_by_er_exp[er] = copy.deepcopy(br)
                        else:
                            assert ar is not None and br is not None
                            if mmbs.row_equal_exact(ar, br, fields, is_grouped=True):
                                kept_by_er_exp[er] = copy.deepcopy(ar)
                            else:
                                cid = make_dispos_conflict_id(rel_path, gname, er, DISPOS_UNIT_ROW, "")
                                ch = choices.get(cid)
                                if ch == CHOICE_A:
                                    kept_by_er_exp[er] = copy.deepcopy(ar)
                                elif ch == CHOICE_B:
                                    kept_by_er_exp[er] = copy.deepcopy(br)
                                elif ch == CHOICE_BASE:
                                    abs_set.add(er)
                                else:
                                    raise DisposReadbackError(f"独立三方回读失败：{rel_path}/{gname}[行{er}] 缺少新增冲突决策")
                    ordered = _toposort_added_in_gap(list(kept_by_er_exp.keys()), ord_a, ord_b)
                    if ordered is None:
                        raise DisposReadbackError(f"独立三方回读失败：{rel_path}/{gname} 新增行顺序冲突")
                    for er in ordered:
                        exp_rows.append(kept_by_er_exp[er])

            if gap_k >= len(bg.rows):
                continue
            vr = bg.rows[gap_k]
            er = vr.excel_row
            ar = a_by_er.get(er)
            br = b_by_er.get(er)
            if ar is None and br is None:
                abs_set.add(er)
            elif ar is None and br is not None:
                if mmbs.row_equal_exact(br, vr, fields, is_grouped=True):
                    abs_set.add(er)
                else:
                    cid = make_dispos_conflict_id(rel_path, gname, er, DISPOS_UNIT_ROW, "")
                    ch = choices.get(cid)
                    if ch == CHOICE_A:
                        abs_set.add(er)
                    elif ch == CHOICE_B:
                        exp_rows.append(copy.deepcopy(br))
                    elif ch == CHOICE_BASE:
                        exp_rows.append(copy.deepcopy(vr))
                    else:
                        raise DisposReadbackError(f"独立三方回读失败：{rel_path}/{gname}[行{er}] 缺少删改冲突决策")
            elif br is None and ar is not None:
                if mmbs.row_equal_exact(ar, vr, fields, is_grouped=True):
                    abs_set.add(er)
                else:
                    cid = make_dispos_conflict_id(rel_path, gname, er, DISPOS_UNIT_ROW, "")
                    ch = choices.get(cid)
                    if ch == CHOICE_A:
                        exp_rows.append(copy.deepcopy(ar))
                    elif ch == CHOICE_B:
                        abs_set.add(er)
                    elif ch == CHOICE_BASE:
                        exp_rows.append(copy.deepcopy(vr))
                    else:
                        raise DisposReadbackError(f"独立三方回读失败：{rel_path}/{gname}[行{er}] 缺少改删冲突决策")
            else:
                assert ar is not None and br is not None
                a_pid_chg = not mmbs.values_equal_exact(ar.values.get("個人"), vr.values.get("個人"))
                b_pid_chg = not mmbs.values_equal_exact(br.values.get("個人"), vr.values.get("個人"))
                a_any_chg = not mmbs.row_equal_exact(ar, vr, fields, is_grouped=True)
                b_any_chg = not mmbs.row_equal_exact(br, vr, fields, is_grouped=True)
                same_new_pid = a_pid_chg and b_pid_chg and mmbs.values_equal_exact(
                    ar.values.get("個人"), br.values.get("個人")
                )
                if (a_pid_chg or b_pid_chg) and not same_new_pid and (
                    (a_pid_chg and b_any_chg) or (b_pid_chg and a_any_chg)
                ):
                    cid = make_dispos_conflict_id(rel_path, gname, er, DISPOS_UNIT_ROW, "")
                    ch = choices.get(cid)
                    if ch == CHOICE_A:
                        exp_rows.append(copy.deepcopy(ar))
                    elif ch == CHOICE_B:
                        exp_rows.append(copy.deepcopy(br))
                    elif ch == CHOICE_BASE:
                        exp_rows.append(copy.deepcopy(vr))
                    else:
                        raise DisposReadbackError(f"独立三方回读失败：{rel_path}/{gname}[行{er}] 缺少换人冲突决策")
                else:
                    erow = copy.deepcopy(vr)
                    erow.kind_flag = _pick_meta(vr.kind_flag, ar.kind_flag, br.kind_flag, f"{gname}[行{er}].kind_flag")
                    erow.sub_flag = _pick_meta(vr.sub_flag, ar.sub_flag, br.sub_flag, f"{gname}[行{er}].sub_flag")
                    erow.extra_q3 = _pick_meta(vr.extra_q3, ar.extra_q3, br.extra_q3, f"{gname}[行{er}].extra_q3")
                    for uid, ukind, _ul, mfields in DISPOS_DECISION_UNITS:
                        bt = tuple(vr.values.get(fn) for fn in mfields)
                        at = tuple(ar.values.get(fn) for fn in mfields)
                        ot = tuple(br.values.get(fn) for fn in mfields)
                        a_eq_b = all(mmbs.values_equal_exact(x, y) for x, y in zip(at, ot))
                        a_eq_base = all(mmbs.values_equal_exact(x, y) for x, y in zip(at, bt))
                        b_eq_base = all(mmbs.values_equal_exact(x, y) for x, y in zip(ot, bt))
                        if a_eq_base and b_eq_base:
                            src_r = vr
                        elif a_eq_b:
                            src_r = ar
                        elif a_eq_base:
                            src_r = br
                        elif b_eq_base:
                            src_r = ar
                        else:
                            cid = make_dispos_conflict_id(rel_path, gname, er, ukind, uid)
                            ch = choices.get(cid)
                            if ch == CHOICE_A:
                                src_r = ar
                            elif ch == CHOICE_B:
                                src_r = br
                            elif ch == CHOICE_BASE:
                                src_r = vr
                            else:
                                raise DisposReadbackError(
                                    f"独立三方回读失败：{rel_path}/{gname}[行{er}] 缺少决策单位「{uid}」选择"
                                )
                        for fn in mfields:
                            erow.values[fn] = copy.deepcopy(src_r.values.get(fn))
                    exp_rows.append(erow)

        for ri, r in enumerate(exp_rows):
            r.idx = ri
        if abs_set:
            exp_absent[gname] = abs_set
        exp_groups.append(gb.Group(
            name=gname, idx=gi, sub_flag=exp_g_sub, excel_row=exp_g_er, extra_q3=exp_g_q3, rows=exp_rows
        ))

    exp_tbl = gb.Table(
        name=base_tbl.name, version=base_tbl.version, kind=base_tbl.kind,
        row_size=base_tbl.row_size, fields=copy.deepcopy(base_tbl.fields), groups=exp_groups,
    )
    exp_bf = gb.BinFile(tables=[exp_tbl], header_extra=exp_hdr)
    should_omit = mmbs.bins_structurally_equal_exact(van_bf, exp_bf)

    if should_omit:
        if staged_path.exists() or staged_path.is_symlink():
            raise DisposReadbackError(
                f"独立三方回读失败：{rel_path} 按原始三方与选择应等价省略，但暂存磁盘存在残留"
            )
        return None

    if not staged_path.is_file() or staged_path.is_symlink():
        raise DisposReadbackError(
            f"独立三方回读失败：{rel_path} 按原始三方与选择应写出有效文件，但暂存磁盘缺失"
        )
    import gamedata_verify as gv
    disk_bytes = staged_path.read_bytes()
    try:
        gv.verify_raw_bin_bytes(disk_bytes)
        rb_bf = gb.read_bin(disk_bytes)
    except Exception as exc:
        raise DisposReadbackError(f"独立三方回读失败：{rel_path} 磁盘回读解析异常：{exc}") from exc

    if tuple(rb_bf.header_extra) != exp_hdr:
        raise DisposReadbackError(
            f"独立三方回读失败：{rel_path} header_extra 不匹配（预期={exp_hdr}，实际={rb_bf.header_extra}）"
        )
    if len(rb_bf.tables) != 1 or mmbs.table_schema_exact_sig(rb_bf.tables[0]) != mmbs.table_schema_exact_sig(exp_tbl):
        raise DisposReadbackError(f"独立三方回读失败：{rel_path} 表数量或结构与原始三方预期不匹配")

    verify_dispos_file_absent_rows(rel_path, rb_bf, exp_absent)

    rt = rb_bf.tables[0]
    if [g.name for g in rt.groups] != [g.name for g in exp_groups]:
        raise DisposReadbackError(f"独立三方回读失败：{rel_path} 分组集合或顺序与预期不匹配")
    for eg, rg, ag_chk, og_chk in zip(exp_groups, rt.groups, a_tbl.groups, b_tbl.groups):
        if mmbs.group_effective_meta(eg) != mmbs.group_effective_meta(rg):
            raise DisposReadbackError(
                f"独立三方回读失败：{rel_path}/{rg.name} 分组元数据与原始三方预期不匹配"
            )
        actual_erows = [r.excel_row for r in rg.rows]
        if actual_erows != [r.excel_row for r in eg.rows]:
            raise DisposReadbackError(
                f"独立三方回读失败：{rel_path}/{rg.name} 行集合或顺序不匹配"
                f"（预期={[r.excel_row for r in eg.rows]}，实际={actual_erows}）"
            )
        # Independently verify pairwise relative order constraints from Mod A and Mod B
        _verify_relative_order_constraints(rel_path, rg.name, actual_erows, ag_chk.rows, "Mod A")
        _verify_relative_order_constraints(rel_path, rg.name, actual_erows, og_chk.rows, "Mod B")
        for er_obj, rr_obj in zip(eg.rows, rg.rows):
            if mmbs.row_effective_meta(er_obj, is_grouped=True) != mmbs.row_effective_meta(rr_obj, is_grouped=True):
                raise DisposReadbackError(
                    f"独立三方回读失败：{rel_path}/{rg.name}[行{rr_obj.excel_row}] 行元数据与预期不匹配"
                )
            for f in exp_tbl.fields:
                fn = f.unique_name
                if not mmbs.values_equal_exact(er_obj.values.get(fn), rr_obj.values.get(fn)):
                    raise DisposReadbackError(
                        f"独立三方回读失败：{rel_path}/{rg.name}[行{rr_obj.excel_row}] 字段「{fn}」"
                        f"预期={er_obj.values.get(fn)!r}，实际={rr_obj.values.get(fn)!r}"
                    )
    return rb_bf
