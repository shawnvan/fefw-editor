"""job_config.py - Job (兵種) editor session, field metadata, validation, and atomic export.

Manages `GameData/Job.bin` (tables: `兵種`, `支援効果`, `乗り物`) and `Msg/CNzh/Job.msbt.zst`
while keeping `Person.bin` / `Skill.bin` / `Item.bin` strictly read-only from this session
(cross-module edits delegate to their respective sessions to avoid split writes).

Phase 1 scope:
- Browse, filter, inspect, and edit existing Job rows (all 134 fields).
- Preserve all `ref` row pointers (`下級職`, `上級職`, `下馬先`), unknown fields, and unknown enums.
- Preserve non-bidirectional `下級職`/`上級職` links without forced synchronization.
- Label unverified semantics (stat groups #4/#6, `返還試験`, `不合格係数`, etc.) as inferred.
- Enforce G0 native-DLL compatibility gate, target-directory reference validation,
  vanilla/RomFS/G0 path protection, incremental patch project updates, repeat RomFS export
  cleanup/3-way merge, safe shared-MSBT undo/restore, and cached reverse-reference indexing.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import tempfile
import threading
from typing import Any

import g0_plan
import gamedata_bin as gb
import merge_adapters as ma
import mod_project as mp
import mod_session_base as msb
import mod_tool as mt
import msbt

HERE = Path(__file__).resolve().parent

# ---------------------------------------------------------------------------
# Enum labels & field metadata
# ---------------------------------------------------------------------------
RANK_LABELS: dict[int, str] = {
    0: "特殊 / 基础",
    1: "下级",
    2: "中级",
    3: "上级",
    4: "最上级",
    5: "神将 / 5阶",
}

SEX_LABELS: dict[int, str] = {
    0: "无限制",
    1: "仅限男性（推断）",
    2: "仅限女性",
}

MOVE_TYPE_LABELS: dict[int, str] = {
    0: "无 / 不可移动",
    1: "步行",
    2: "轻装",
    3: "重装",
    4: "魔道",
    5: "骑马",
    6: "重骑",
    7: "跳跃（驼鸟）",
    8: "飞行",
    9: "战车",
    10: "大型步行（战象/魔兽）",
    11: "森骑",
    12: "森兽",
    13: "砂兽",
    14: "海兽",
    15: "巨型步行（龙/茧）",
    16: "巨型海兽",
}

SYSTEM_LABELS: dict[int, str] = {
    0: "无 / 下马 / 敌方",
    1: "斗士 / 近战系",
    2: "猎兵 / 弓盗系",
    3: "士兵 / 枪重骑系",
    4: "飞驼 / 飞行系",
    5: "咒师 / 魔法系",
}

DEPLOY_LABELS: dict[int, str] = {
    0: "敌方 / 魔兽 / 占位",
    1: "步行可转职",
    2: "骑乘 / 下马可转职",
}

AI_THINK_LABELS: dict[int, str] = {
    0: "标准",
    1: "思考1（木乃伊金/银）",
    2: "思考2（库萨里克）",
    3: "思考3（野猪/牦牛）",
}

REFUND_EXAM_LABELS: dict[int, str] = {
    0: "否（推断）",
    1: "不合格返还凭证（推断）",
}

ENUM_TABLES: dict[str, dict[int, str]] = {
    "ランク": RANK_LABELS,
    "性別": SEX_LABELS,
    "移動タイプ": MOVE_TYPE_LABELS,
    "系統": SYSTEM_LABELS,
    "配備": DEPLOY_LABELS,
    "思考": AI_THINK_LABELS,
    "返還試験": REFUND_EXAM_LABELS,
}

STAT_FIELDS: tuple[tuple[str, str], ...] = (
    ("HP", "HP"),
    ("力", "力量"),
    ("魔力", "魔力"),
    ("技", "技巧"),
    ("速さ", "速度"),
    ("幸運", "幸运"),
    ("守備", "防守"),
    ("魔防", "魔防"),
    ("魅力", "魅力"),
    ("視界", "视野"),
    ("移動", "移动力"),
)

# (suffix, label, is_inferred, ftype, default_min, default_max)
STAT_GROUPS: tuple[tuple[str, str, bool, str, int, int], ...] = (
    ("", "基础能力", False, "s16", -99, 99),
    ("#2", "能力补正", False, "s16", -99, 99),
    ("#3", "能力上限", False, "s16", 0, 255),
    ("#4", "敌方成长率%（推断）", True, "s16", 0, 100),
    ("#5", "我方成长补正%", False, "s16", -99, 99),
    ("#6", "转职保底能力（推断）", True, "s8", 0, 99),
)

WEAPON_APTITUDE_FIELDS: tuple[tuple[int, str, str, str], ...] = (
    (0, "剣", "剑术", "物理武器"),
    (1, "槍", "枪术", "物理武器"),
    (2, "斧", "斧术", "物理武器"),
    (3, "弓", "箭术", "物理武器"),
    (4, "格闘", "格斗术", "物理武器"),
    (5, "黒魔", "黑魔法", "魔法"),
    (6, "白魔", "白魔法", "魔法"),
    (7, "特殊", "特殊", "特殊"),
    (8, "歩兵", "步兵", "兵种资质"),
    (9, "騎兵", "骑兵", "兵种资质"),
    (10, "重装", "重装", "兵种资质"),
    (11, "飛行", "飞行", "兵种资质"),
    (12, "指揮", "指挥", "其他"),
)

MASTERY_RANK_LABELS: dict[int, str] = {
    0: "无",
    1: "E",
    2: "E+",
    3: "D",
    4: "D+",
    5: "C",
    6: "C+",
    7: "B",
    8: "B+",
    9: "A",
    10: "A+",
    11: "S",
    12: "S+",
}

SHARED_CHOICE_NONE = 15
SHARED_CHOICE_FIELDS: tuple[str, str, str] = ("共有１", "共有２", "共有３")

SKILL_ARRAY_FIELDS: tuple[tuple[str, str], ...] = (
    ("所持スキル", "持有技能"),
    ("味方スキル", "我方技能"),
    ("敵軍スキル", "敌方技能"),
    ("味方猛撃スキル", "我方猛击技能"),
    ("敵軍猛撃スキル", "敌方猛击技能"),
    ("戦技スキル", "战技"),
    ("属性スキル", "属性技能"),
    ("マスタースキル", "精通技能"),
)

REF_FIELDS: tuple[str, str, str] = ("下級職", "上級職", "下馬先")

CC_PROGRESS_CONDITIONS: tuple[tuple[str, str], ...] = (
    ("1部", "第1部"),
    ("2部", "第2部"),
    ("3部", "第3部"),
    ("2部以降", "第2部及以后"),
    ("3部以降", "第3部及以后"),
)

CC_ROUTE_CONDITIONS: tuple[tuple[str, str], ...] = (
    ("レダ篇", "蕾达篇"),
    ("カイ篇", "凯伊篇"),
    ("ディートリヒ篇", "迪托利希篇"),
    ("セオドラ篇", "赛奥朵拉篇"),
    ("イシュマール篇", "伊修玛尔篇"),
    ("アナトリア篇", "爱娜特莉亚篇"),
    ("オルヘル篇", "欧露赫露篇"),
    ("タリムーン篇", "谭利穆恩篇"),
    ("ベルトラン篇", "贝特兰篇"),
)

_CC_STATIC_LABELS: dict[str, str] = {
    **dict(CC_PROGRESS_CONDITIONS),
    **dict(CC_ROUTE_CONDITIONS),
}

SUPPORT_EMPTY_GROUP = "無し"

SUPPORT_STAT_FIELDS: tuple[tuple[str, str], ...] = (
    ("物攻", "物理攻击"),
    ("魔攻", "魔法攻击"),
    ("物防", "物理防御"),
    ("魔防", "魔法防御"),
    ("命中", "命中"),
    ("回避", "回避"),
    ("必殺", "必杀"),
    ("必避", "必避"),
    ("攻速", "攻击速度"),
)

RIDE_KIND_LABELS: dict[int, str] = {
    0: "无 / 占位",
    1: "马",
    2: "欧鲁尼乌斯",
    3: "飞马",
    4: "飞龙",
    5: "战象",
}

RIDE_SCALAR_FIELDS: tuple[tuple[str, str, str], ...] = (
    ("種類", "坐骑类别", "u8"),
    ("成長", "可成长 (0/1)", "u8"),
    ("固有", "固有标识", "u8"),
    ("価値", "稀有价值", "u8"),
    ("名声経験", "名声经验", "u8"),
    ("肉", "肉类偏好", "u8"),
    ("魚", "鱼类偏好", "u8"),
    ("野菜", "蔬菜偏好", "u8"),
    ("味", "口味偏好", "u8"),
)

RIDE_SKILL_ARRAY_FIELDS: tuple[tuple[str, str], ...] = (
    ("騎乗スキル1段階", "1阶段骑乘技能"),
    ("騎乗スキル2段階", "2阶段骑乘技能"),
)

RIDE_STAT_TIERS: int = 10

SUPPORT_STAGE_LABELS: tuple[str, ...] = (
    "Lv0 (无支援)",
    "Lv1 (C)",
    "Lv2 (B)",
    "Lv3 (A)",
    "Lv4 (满级)",
)

WEAPON_BONUS_BOUNDS: tuple[int, int] = (-1, 5)

BATCH_PRESETS: tuple[dict[str, Any], ...] = (
    {
        "id": "unlock_sex",
        "label": "全兵种解除性别限制",
        "op_type": "sex",
        "params": {"value": 0},
    },
    {
        "id": "caps_plus_20",
        "label": "全兵种能力上限 +20",
        "op_type": "stat_group",
        "params": {"group_suffix": "#3", "mode": "delta", "value": 20, "include_extra": False},
    },
    {
        "id": "move_plus_1",
        "label": "全兵种移动力 +1（移动补正 移動#2 +1）",
        "op_type": "move",
        "params": {"field": "total", "mode": "delta", "value": 1},
    },
    {
        "id": "move_plus_2",
        "label": "全兵种移动力 +2（移动补正 移動#2 +2）",
        "op_type": "move",
        "params": {"field": "total", "mode": "delta", "value": 2},
    },
    {
        "id": "move_min_6",
        "label": "全兵种总移动力保底设为 6",
        "op_type": "move",
        "params": {"field": "total", "mode": "min", "value": 6},
    },
    {
        "id": "growth_x1_5",
        "label": "全兵种成长率 ×1.5",
        "op_type": "stat_group",
        "params": {"group_suffix": "#5", "mode": "scale", "value": 1.5, "include_extra": False},
    },
    {
        "id": "clear_cc_item",
        "label": "全兵种取消转职道具需求",
        "op_type": "cc_item",
        "params": {"mode": "clear"},
    },
    {
        "id": "unlock_phys",
        "label": "全兵种开放全部物理武器",
        "op_type": "weapon",
        "params": {"target": "phys", "mode": "unlock"},
    },
    {
        "id": "unlock_magic",
        "label": "全兵种开放黑/白魔法",
        "op_type": "weapon",
        "params": {"target": "magic", "mode": "unlock"},
    },
    {
        "id": "clear_cc_cond",
        "label": "全兵种清空转职必要/隐藏条件",
        "op_type": "cc_cond",
        "params": {"mode": "clear_both"},
    },
    {
        "id": "clear_cc_banned",
        "label": "全兵种清空禁止转职角色",
        "op_type": "cc_banned",
        "params": {"mode": "clear"},
    },
)

SCALAR_TYPE_BOUNDS: dict[str, tuple[int, int]] = {
    "u8": (0, 255),
    "b8": (0, 255),
    "s8": (-128, 127),
    "u16": (0, 65535),
    "b16": (0, 65535),
    "s16": (-32768, 32767),
    "u32": (0, 0xFFFFFFFF),
    "b32": (0, 0xFFFFFFFF),
    "s32": (-0x80000000, 0x7FFFFFFF),
    "int": (-0x80000000, 0x7FFFFFFF),
}

INFERRED_FIELDS: frozenset[str] = frozenset({
    *(f"{k}#4" for k, _ in STAT_FIELDS),
    *(f"{k}#6" for k, _ in STAT_FIELDS),
    "返還試験",
    "不合格係数",
    "補正率",
    "継続ターン",
})


def _build_field_labels() -> dict[str, str]:
    labels: dict[str, str] = {
        "名前": "名称文本键",
        "ヘルプ": "说明文本键",
        "移動タイプ": "移动类型",
        "ランク": "兵种阶位",
        "性別": "性别限制",
        "思考": "AI思考类型",
        "支援効果": "支援效果分组",
        "下級職": "下级兵种（行引用）",
        "上級職": "上级兵种（行引用）",
        "下馬先": "下马形态（行引用）",
        "配備": "配备分类",
        "乗り物": "默认坐骑",
        "補正率": "补正率（推断）",
        "専用装備": "专用装备",
        "所持スキル": "持有技能",
        "味方スキル": "我方技能",
        "敵軍スキル": "敌方技能",
        "味方猛撃スキル": "我方猛击技能",
        "敵軍猛撃スキル": "敌方猛击技能",
        "戦技スキル": "战技",
        "属性スキル": "属性技能",
        "マスタースキル": "精通技能",
        "難易度差分": "难度差分",
        "成長経験": "精通所需经验",
        "戦闘経験": "战斗经验基数",
        "継続ターン": "持续回合（推断）",
        "占有サイズ": "占用尺寸",
        "戦闘範囲小": "小战斗范围",
        "戦闘範囲大": "大战斗范围",
        "共有１": "转职或选资质1",
        "共有２": "转职或选资质2",
        "共有３": "转职或选资质3",
        "CC必要条件": "转职必要条件组",
        "CC秘匿条件": "转职隐藏条件组",
        "CC必要アイテム": "转职必要道具",
        "CC禁止キャラ": "禁止转职角色",
        "不合格係数": "不合格系数（推断）",
        "返還試験": "返还考试（推断）",
        "アイコン名": "图标名称",
        "CC表示武器": "转职展示武器",
        "系統": "兵种系别",
        "アセットフラグ": "资源标记",
    }
    for suf, glbl, _inf, _ft, _mn, _mx in STAT_GROUPS:
        for jp, zh in STAT_FIELDS:
            labels[f"{jp}{suf}"] = f"{glbl}·{zh}"
    for _idx, jp, zh, _cat in WEAPON_APTITUDE_FIELDS:
        labels[jp] = f"可用与经验加成·{zh}"
        labels[f"{jp}#2"] = f"转职要求·{zh}"
    return labels


FIELD_LABELS_ZH: dict[str, str] = _build_field_labels()


def format_enum_value(field_name: str, val: int) -> str:
    table = ENUM_TABLES.get(field_name)
    if table and val in table:
        return f"{val}: {table[val]}"
    return f"{val}: 未知枚举（待验证）"


def parse_enum_choice(text: str) -> int:
    head = str(text or "").split(":", 1)[0].strip()
    return int(head)


def decode_extra_bounds(fdef: gb.FieldDef) -> tuple[float, float] | None:
    """Decode `(min, max)` float32 bounds packed into `FieldDef.extra` when non-zero."""
    if not fdef.extra:
        return None
    lo, hi = struct.unpack("<ff", struct.pack("<Q", fdef.extra))
    if lo == 0.0 and hi == 0.0:
        return None
    if lo <= hi:
        return (lo, hi)
    return None


_UNSET = object()


def _effective_int_bounds(fdef: gb.FieldDef) -> tuple[int, int]:
    """Return integer `(lo, hi)` intersecting `SCALAR_TYPE_BOUNDS` with `FieldDef.extra` bounds."""
    type_lo, type_hi = SCALAR_TYPE_BOUNDS[fdef.ftype]
    extra = decode_extra_bounds(fdef)
    if extra is not None:
        lo = max(type_lo, int(extra[0]))
        hi = min(type_hi, int(extra[1]))
        if lo <= hi:
            return (lo, hi)
    return (type_lo, type_hi)


def _norm_val(v: Any) -> Any:
    if isinstance(v, float):
        return round(v, 6)
    if isinstance(v, list):
        return [_norm_val(x) for x in v]
    return v


_sha256_bytes = msb.sha256_bytes
_dir_fs_id = msb.dir_fs_id


def _file_sha256_hex(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _fnv1_64_low32(text: str) -> int:
    h = 0xCBF29CE484222325
    for b in text.encode("utf-8"):
        h = ((h * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF) ^ b
    return h & 0xFFFFFFFF


def _coerce_job_field(fdef: gb.FieldDef, raw_val: Any) -> Any:
    ft = fdef.ftype
    if ft == "ref":
        if not isinstance(raw_val, str):
            raise ValueError(f"字段 {fdef.unique_name} 需要字符串（清空请传空字符串 ''），收到 {raw_val!r}")
        return raw_val.strip()
    if ft in ("string", "data"):
        if raw_val is None:
            return ""
        return str(raw_val).strip()
    if ft == "bool":
        if isinstance(raw_val, bool):
            return raw_val
        if isinstance(raw_val, (int, float)):
            return bool(raw_val)
        s = str(raw_val).strip().lower()
        if s in ("true", "1", "yes", "on"):
            return True
        if s in ("false", "0", "no", "off", ""):
            return False
        raise ValueError(f"字段 {fdef.unique_name} 需要布尔值，收到 {raw_val!r}")
    if ft in SCALAR_TYPE_BOUNDS:
        if isinstance(raw_val, bool):
            raise ValueError(f"字段 {fdef.unique_name} 需要整数，收到布尔值 {raw_val!r}")
        try:
            iv = int(str(raw_val).strip()) if isinstance(raw_val, str) else int(raw_val)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"字段 {fdef.unique_name} 需要整数，收到 {raw_val!r}") from exc
        lo, hi = SCALAR_TYPE_BOUNDS[ft]
        if not (lo <= iv <= hi):
            raise ValueError(f"字段 {fdef.unique_name} ({ft}) 超出范围 [{lo}, {hi}]：{iv}")
        return iv
    if ft in ("f32", "float"):
        try:
            return float(str(raw_val).strip()) if isinstance(raw_val, str) else float(raw_val)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"字段 {fdef.unique_name} 需要浮点数，收到 {raw_val!r}") from exc
    if ft in ("string[]", "data[]"):
        if raw_val is None:
            return []
        if isinstance(raw_val, str):
            return [s.strip() for s in raw_val.replace("，", ",").split(",") if s.strip()]
        if isinstance(raw_val, (list, tuple)):
            return [str(x).strip() for x in raw_val if str(x).strip()]
        raise ValueError(f"字段 {fdef.unique_name} 需要字符串数组，收到 {raw_val!r}")
    if ft in ("string[,]", "data[,]"):
        if raw_val is None:
            return []
        if isinstance(raw_val, (list, tuple)):
            out: list[list[str]] = []
            for grp in raw_val:
                if not isinstance(grp, (list, tuple)):
                    raise ValueError(f"字段 {fdef.unique_name} 嵌套数组元素无效：{grp!r}")
                items = [str(x).strip() for x in grp if str(x).strip()]
                if items:
                    out.append(items)
            return out
        raise ValueError(f"字段 {fdef.unique_name} 需要二维字符串数组，收到 {raw_val!r}")
    return raw_val


_backup_file = msb.backup_file
_read_table_ids_cached = msb.read_table_ids_cached


def _read_msg_state(doc: msbt.MsbtDocument | None) -> dict[str, Any]:
    """Read complete MSBT state: decoded arg texts, arg_labels, exact arg_segments, and raw entry blobs."""
    if doc is None:
        return {"texts": {}, "arg_labels": set(), "arg_segments": {}, "raw_blobs": {}}
    texts, arg_labels, arg_segments = msbt.read_doc_arg_data(doc, replace_tilde=False)
    raw_blobs = {
        lbl: bytes(doc.txt_entries[idx])
        for lbl, idx in doc.labels.items()
        if 0 <= idx < len(doc.txt_entries)
    }
    return {
        "texts": texts,
        "arg_labels": arg_labels,
        "arg_segments": arg_segments,
        "raw_blobs": raw_blobs,
    }


def _copy_msg_state(state: dict[str, Any]) -> dict[str, Any]:
    return {
        "texts": dict(state["texts"]),
        "arg_labels": set(state["arg_labels"]),
        "arg_segments": {k: list(v) for k, v in state["arg_segments"].items()},
        "raw_blobs": dict(state["raw_blobs"]),
    }


def _msg_entry_sig(state: dict[str, Any], key: str) -> tuple[Any, ...] | None:
    if key not in state["texts"]:
        return None
    has_arg = key in state["arg_labels"]
    segs = state["arg_segments"].get(key)
    raw_b = state["raw_blobs"].get(key)
    # Include raw bytes when an entry contains control tags that cannot be losslessly segmented
    unparsed_raw = raw_b if (raw_b is not None and (b"\x0e" in raw_b) and segs is None) else None
    return (
        state["texts"][key],
        has_arg,
        tuple(segs) if segs is not None else None,
        unparsed_raw,
    )


def _msg_states_equal(a: dict[str, Any], b: dict[str, Any]) -> bool:
    keys = set(a["texts"]) | set(b["texts"])
    return all(_msg_entry_sig(a, k) == _msg_entry_sig(b, k) for k in keys)


def _write_edited_msbt_text(
    doc: msbt.MsbtDocument,
    label: str,
    new_text: str,
    *,
    source_label: str | None = None,
) -> None:
    """Write edited text into `doc[label]` preserving literal `{n}` vs real argument tags from `source_label`."""
    ref_label = source_label if source_label is not None else label
    had_arg_tag = bool(ref_label and doc.label_has_arg_tag(ref_label))
    if not doc.utf16 and ref_label and ref_label in doc.labels:
        blob = doc.txt_entries[doc.labels[ref_label]]
        if msbt.has_utf8_arg_tags(blob) or msbt._ARG_TAG_RE.search(new_text):
            orig_segs: list[str | int] | None = None
            try:
                orig_segs = msbt.split_utf8_arg_segments(blob)
            except ValueError:
                orig_segs = None
            if orig_segs is not None:
                new_segs = msbt.update_segments_for_edited_text(
                    orig_segs,
                    new_text,
                    default_encode_new_tags=had_arg_tag,
                )
                doc.set_segments(label, new_segs)
                return
    doc.set_text(label, new_text, encode_args=had_arg_tag)


def _unrepresentable_control_tag_keys(
    state: dict[str, Any],
    van_state: dict[str, Any],
) -> list[str]:
    """Return labels with non-vanilla raw `\\x0e` control tags that cannot be expressed via `arg_segments`."""
    out: list[str] = []
    for k in sorted(state["texts"]):
        raw_b = state["raw_blobs"].get(k)
        if raw_b is None or b"\x0e" not in raw_b:
            continue
        if k in state["arg_segments"]:
            continue
        if raw_b != van_state["raw_blobs"].get(k):
            out.append(k)
    return out


def _copy_msg_entry(dst: dict[str, Any], src: dict[str, Any], key: str) -> None:
    if key not in src["texts"]:
        dst["texts"].pop(key, None)
        dst["arg_labels"].discard(key)
        dst["arg_segments"].pop(key, None)
        dst["raw_blobs"].pop(key, None)
        return
    dst["texts"][key] = src["texts"][key]
    if key in src["arg_labels"]:
        dst["arg_labels"].add(key)
    else:
        dst["arg_labels"].discard(key)
    if key in src["arg_segments"]:
        dst["arg_segments"][key] = list(src["arg_segments"][key])
    else:
        dst["arg_segments"].pop(key, None)
    if key in src["raw_blobs"]:
        dst["raw_blobs"][key] = src["raw_blobs"][key]
    else:
        dst["raw_blobs"].pop(key, None)


@dataclass
class JobRowStatus:
    jid: str
    zh_name: str
    rank: int
    sex: int
    move_type: int
    move_total: int
    mount_rid: str
    mount_name: str
    category: str          # "playable" | "dismount" | "enemy" | "placeholder"
    origin_status: str     # "vanilla" | "mod_modified" | "mod_added" | "session_modified"
    changed_fields: tuple[str, ...]
    is_dismount: bool
    dismount_jid: str
    mounted_jid: str


class JobConfigSession:
    """In-memory editing session for `Job.bin` and `Job.msbt.zst`."""

    def __init__(
        self,
        van_root: Path,
        mod_root: Path | None = None,
        *,
        item_skill_session: Any | None = None,
        person_session: Any | None = None,
    ) -> None:
        self.van_root = Path(van_root)
        self.van_gd = mp._find_vanilla_gamedata(self.van_root)
        self.van_base_root = self.van_gd.parent if self.van_gd.name == "GameData" else self.van_root
        self.mod_root = Path(mod_root) if mod_root else None
        self.mod_data_root = mp.resolve_mod_data_root(self.mod_root) if self.mod_root else None
        self.mod_gd = mp.resolve_mod_gamedata_dir(self.mod_root) if self.mod_root else None
        self._romfs_root: Path | None = None

        self._item_skill_session = item_skill_session
        self._person_session = person_session

        van_job_p = self.van_gd / "Job.bin"
        if not van_job_p.is_file():
            raise FileNotFoundError(f"缺少原版 Job.bin: {van_job_p}")
        self.van_job: gb.BinFile = gb.read_bin(van_job_p)
        mod_job_p = (self.mod_gd / "Job.bin") if (self.mod_gd and (self.mod_gd / "Job.bin").is_file()) else None
        self.base_job: gb.BinFile = gb.read_bin(mod_job_p) if mod_job_p is not None else copy.deepcopy(self.van_job)
        self.cur_job: gb.BinFile = copy.deepcopy(self.base_job)

        # Load Job.msbt.zst (vanilla, mod baseline, live working copy)
        self.van_msg_path: Path | None = self._find_msg_file(self.van_base_root, "Job.msbt.zst")
        if self.van_msg_path is None:
            self.van_msg_path = self._find_msg_file(HERE, "Job.msbt.zst")
        self.mod_msg_path: Path | None = (
            self._find_msg_file(self.mod_data_root, "Job.msbt.zst") if self.mod_data_root else None
        )
        self.van_msg_doc: msbt.MsbtDocument | None = (
            msbt.load_doc(str(self.van_msg_path)) if self.van_msg_path else None
        )
        self.base_msg_doc: msbt.MsbtDocument | None = (
            msbt.load_doc(str(self.mod_msg_path))
            if self.mod_msg_path
            else (copy.deepcopy(self.van_msg_doc) if self.van_msg_doc is not None else None)
        )
        self.cur_msg_doc: msbt.MsbtDocument | None = (
            copy.deepcopy(self.base_msg_doc) if self.base_msg_doc is not None else None
        )

        # Load Ride.msbt.zst (read-only lookup, Mod priority over vanilla)
        van_ride_msg_p = self._find_msg_file(self.van_base_root, "Ride.msbt.zst")
        if van_ride_msg_p is None:
            van_ride_msg_p = self._find_msg_file(HERE, "Ride.msbt.zst")
        self._van_ride_msgs: dict[str, str] = msbt.read(str(van_ride_msg_p)) if van_ride_msg_p else {}
        mod_ride_msg_p = (
            self._find_msg_file(self.mod_data_root, "Ride.msbt.zst") if self.mod_data_root else None
        )
        self._mod_ride_msgs: dict[str, str] = msbt.read(str(mod_ride_msg_p)) if mod_ride_msg_p else {}

        # Static catalogs for Chinese names & ride metadata
        self._job_ids: dict[str, Any] = self._load_json_dict(HERE / "job_ids.json")
        self._cn_names: dict[str, Any] = self._load_json_dict(HERE / "chinese_names.json")
        self._ride_details_by_key: dict[str, dict[str, Any]] = msb.load_ride_details_catalog(
            HERE / "ride_details.json"
        )

        self.dirty_bin: bool = False
        self.dirty_msg: bool = False
        self._edit_seq: int = 0
        self._session_rev: int = 0
        self._statuses_cache_key: Any = None
        self._statuses_cache: list[JobRowStatus] = []
        self._cur_row_map_key: Any = None
        self._cur_row_map: dict[str, gb.Row] = {}

        # Track MSBT label ownership for safe shared-label undo/restore & orphan cleanup
        self._created_msg_labels: set[str] = set()
        self._edited_msg_labels: dict[str, set[str]] = {}

        # Export locks & per-destination snapshots for incremental project & repeat RomFS export
        self._export_lock = threading.Lock()
        self._exported_project_snapshots: dict[tuple[int, int], dict[str, Any]] = {}
        self._exported_romfs_snapshots: dict[tuple[int, int], dict[str, Any]] = {}

        # Session-level caches for companion tables and reverse-reference indices (P3)
        self._fallback_skills: dict[str, tuple[str, str]] | None = None
        self._fallback_items: dict[str, tuple[str, str]] | None = None
        self._fallback_persons: dict[str, str] | None = None
        self._companion_bin_cache: dict[str, gb.BinFile | None] = {}
        self._char_links_cache_key: Any = None
        self._char_links_index: dict[str, dict[str, list[tuple[str, str]]]] = {}
        self._static_refs_cache_key: Any = None
        self._static_refs_by_token: dict[str, list[dict[str, str]]] = {}
        self._appearance_index_cache_key: Any = None
        self._appearance_index: dict[str, Any] | None = None
        self._skill_learn_cache_key: Any = None
        self._skill_learn_index: dict[str, Any] | None = None
        self._skill_lookup_cache_key: Any = None
        self._skill_row_by_sid: dict[str, gb.Row] = {}
        self._skill_name_cache: dict[str, str] = {}
        self._skill_help_cache: dict[str, str] = {}

        self._rebuild_baseline_maps()
        self._snapshot_dependency_baseline()

    # ------------------------------------------------------------------
    # Companion linkage & RomFS protection
    # ------------------------------------------------------------------
    def attach_companions(
        self,
        *,
        item_skill_session: Any | None = None,
        person_session: Any | None = None,
    ) -> None:
        if item_skill_session is not None:
            self._item_skill_session = item_skill_session
            self._skill_lookup_cache_key = None
        if person_session is not None:
            self._person_session = person_session
            self._invalidate_ref_caches()

    def _invalidate_ref_caches(self) -> None:
        self._char_links_cache_key = None
        self._static_refs_cache_key = None
        self._appearance_index_cache_key = None
        self._skill_learn_cache_key = None
        self._skill_lookup_cache_key = None

    def set_romfs_root(self, path: Path | None) -> None:
        if path is None:
            self._romfs_root = None
            return
        p = Path(path)
        self._romfs_root = p.parent if p.name.lower() == "gamedata" else p

    @staticmethod
    def _load_json_dict(path: Path) -> dict[str, Any]:
        return msb.load_json_dict(path)

    @staticmethod
    def _find_msg_file(root: Path | None, fname: str) -> Path | None:
        return msb.find_msg_file(root, fname)

    def _rebuild_baseline_maps(self) -> None:
        vt = self.van_job.table("兵種")
        bt = self.base_job.table("兵種")
        assert vt is not None and bt is not None
        self._van_job_map: dict[str, gb.Row] = {r.key: r for r in vt.rows if r.key}
        self._base_job_map: dict[str, gb.Row] = {r.key: r for r in bt.rows if r.key}
        self._van_msg_state: dict[str, Any] = _read_msg_state(self.van_msg_doc)
        self._van_msg_texts: dict[str, str] = self._van_msg_state["texts"]
        self._van_arg_labels: set[str] = self._van_msg_state["arg_labels"]
        self._van_arg_segments: dict[str, list[str | int]] = self._van_msg_state["arg_segments"]
        self._base_msg_state: dict[str, Any] = _read_msg_state(self.base_msg_doc)
        self._base_msg_texts: dict[str, str] = self._base_msg_state["texts"]
        self._base_arg_labels: set[str] = self._base_msg_state["arg_labels"]
        self._base_arg_segments: dict[str, list[str | int]] = self._base_msg_state["arg_segments"]

    def _snapshot_dependency_baseline(self) -> None:
        """Capture an independent snapshot of valid Skill/Item/Person/MSBT IDs at load/save time."""
        van_s, van_i, van_p = self._resolve_target_ids_for_gamedata_dir(None)
        if self.mod_gd is not None and self.mod_gd.is_dir():
            mod_s, mod_i, mod_p = self._resolve_target_ids_for_gamedata_dir(self.mod_gd)
            self._baseline_skill_ids: frozenset[str] = frozenset((van_s or set()) | (mod_s or set()))
            self._baseline_item_ids: frozenset[str] = frozenset((van_i or set()) | (mod_i or set()))
            self._baseline_person_ids: frozenset[str] = frozenset((van_p or set()) | (mod_p or set()))
        else:
            self._baseline_skill_ids = frozenset(van_s or set())
            self._baseline_item_ids = frozenset(van_i or set())
            self._baseline_person_ids = frozenset(van_p or set())
        self._baseline_msg_keys: frozenset[str] = frozenset(
            set(self._van_msg_texts.keys()) | set(self._base_msg_texts.keys())
        )

    def _cur_msg_state(self) -> dict[str, Any]:
        return _read_msg_state(self.cur_msg_doc)

    def _cur_msg_texts(self) -> dict[str, str]:
        return self._cur_msg_state()["texts"]

    def _recompute_dirty_flags(self) -> None:
        self.dirty_bin = bool(gb.diff_bins(self.base_job, self.cur_job)["tables"])
        if self.base_msg_doc is None and self.cur_msg_doc is None:
            self.dirty_msg = False
        elif self.base_msg_doc is None or self.cur_msg_doc is None:
            self.dirty_msg = True
        else:
            self.dirty_msg = not _msg_states_equal(self._cur_msg_state(), self._base_msg_state)

    def has_unsaved_changes(self) -> bool:
        return self.dirty_bin or self.dirty_msg

    def unsaved_summary(self) -> list[str]:
        parts: list[str] = []
        if self.dirty_bin:
            diff = gb.diff_bins(self.base_job, self.cur_job)["tables"]
            jt_d = diff.get("兵種", {})
            n_mod = len(jt_d.get("modified", []))
            n_add = len(jt_d.get("added", []))
            st_d = diff.get("支援効果", {})
            st_groups = st_d.get("groups", {}) if isinstance(st_d, dict) else {}
            n_sup = len(st_groups)
            rt_d = diff.get("乗り物", {})
            n_ride = len(rt_d.get("modified", [])) + len(rt_d.get("added", []))
            sub: list[str] = []
            if n_mod:
                sub.append(f"{n_mod} 兵种修改")
            if n_add:
                sub.append(f"{n_add} 兵种新增")
            if n_sup:
                sub.append(f"{n_sup} 支援组")
            if n_ride:
                sub.append(f"{n_ride} 坐骑修改")
            if sub:
                parts.append(f"Job.bin ({' / '.join(sub)})")
            else:
                parts.append("Job.bin")
        if self.dirty_msg:
            parts.append("Job.msbt.zst")
        return parts

    # ------------------------------------------------------------------
    # Table accessors & row metadata
    # ------------------------------------------------------------------
    def jobs_table(self) -> gb.Table:
        t = self.cur_job.table("兵種")
        assert t is not None
        return t

    def support_table(self) -> gb.Table | None:
        return self.cur_job.table("支援効果")

    def ride_table(self) -> gb.Table | None:
        return self.cur_job.table("乗り物")

    def field_defs(self) -> list[gb.FieldDef]:
        return list(self.jobs_table().fields)

    def field_def(self, uname: str) -> gb.FieldDef:
        for f in self.jobs_table().fields:
            if f.unique_name == uname:
                return f
        raise KeyError(f"兵種表中不存在字段: {uname}")

    def _ensure_cur_row_map(self) -> dict[str, gb.Row]:
        jt = self.jobs_table()
        key = (self._edit_seq, self._session_rev, len(jt.rows))
        if self._cur_row_map_key != key:
            self._cur_row_map = {r.key: r for r in jt.rows if r.key}
            self._cur_row_map_key = key
        return self._cur_row_map

    def find_job_row(self, jid: str) -> gb.Row | None:
        return self._ensure_cur_row_map().get(jid)

    def all_job_ids(self) -> list[str]:
        return [r.key for r in self.jobs_table().rows if r.key]

    def _dismount_reverse_map(self) -> dict[str, str]:
        rev: dict[str, str] = {}
        for r in self.jobs_table().rows:
            dm = str(r.values.get("下馬先", "") or "")
            if dm and dm not in rev:
                rev[dm] = r.key
        return rev

    def dismount_of(self, jid: str) -> tuple[str, bool]:
        """Return `(dismount_jid, is_explicit_ref)` for a job."""
        row = self.find_job_row(jid)
        if row is None:
            return "", False
        ref_dm = str(row.values.get("下馬先", "") or "")
        if ref_dm:
            return ref_dm, True
        if not jid.endswith("下馬"):
            cand = f"{jid}下馬"
            if self.find_job_row(cand) is not None:
                return cand, False
        return "", False

    def mounted_of(self, jid: str) -> str:
        rev = self._dismount_reverse_map()
        if jid in rev:
            return rev[jid]
        if jid.endswith("下馬"):
            cand = jid[:-2]
            if self.find_job_row(cand) is not None:
                return cand
        return ""

    def job_name(self, jid: str, *, _cur_msgs: dict[str, str] | None = None) -> str:
        row = self.find_job_row(jid)
        cur_msgs = _cur_msgs if _cur_msgs is not None else self._cur_msg_texts()
        if row is not None:
            mkey = str(row.values.get("名前", "") or "")
            if mkey and mkey in cur_msgs and cur_msgs[mkey]:
                return cur_msgs[mkey]
            if mkey and mkey in self._van_msg_texts and self._van_msg_texts[mkey]:
                return self._van_msg_texts[mkey]
        h_hex = f"{_fnv1_64_low32(jid):08x}"
        cn_cls = self._cn_names.get("classes", {})
        if isinstance(cn_cls, dict) and h_hex in cn_cls:
            return str(cn_cls[h_hex])
        cn_var = self._cn_names.get("class_variants", {})
        if isinstance(cn_var, dict) and h_hex in cn_var:
            return str(cn_var[h_hex])
        info = self._job_ids.get(h_hex) or self._job_ids.get(jid)
        if isinstance(info, dict):
            nm = info.get("cn") or info.get("zh") or info.get("en")
            if nm:
                return str(nm)
        return jid.removeprefix("JID_")

    def job_help(self, jid: str, *, _cur_msgs: dict[str, str] | None = None) -> str:
        row = self.find_job_row(jid)
        if row is None:
            return ""
        hkey = str(row.values.get("ヘルプ", "") or "")
        if not hkey:
            return ""
        cur_msgs = _cur_msgs if _cur_msgs is not None else self._cur_msg_texts()
        if hkey in cur_msgs:
            return cur_msgs[hkey]
        return self._van_msg_texts.get(hkey, "")

    def ride_name(self, rid: str, *, _cur_msgs: dict[str, str] | None = None) -> str:
        if not rid:
            return ""
        rrow = self.find_ride_row(rid)
        mkey = str(rrow.values.get("名前", "") or "") if rrow is not None else ""
        return msb.resolve_ride_name(
            rid,
            mkey,
            mod_ride_msgs=self._mod_ride_msgs,
            van_ride_msgs=self._van_ride_msgs,
            ride_details_by_key=self._ride_details_by_key,
        )

    def ride_info(self, rid: str) -> dict[str, Any] | None:
        if not rid:
            return None
        rrow = self.find_ride_row(rid)
        rd = self._ride_details_by_key.get(rid, {})
        name = self.ride_name(rid)
        hkey = str(rrow.values.get("ヘルプ", "") or "") if rrow is not None else ""
        help_txt = ""
        if hkey:
            help_txt = self._mod_ride_msgs.get(hkey, "") or self._van_ride_msgs.get(hkey, "")
        if not help_txt:
            help_txt = str(rd.get("description", "") or "")
        if not help_txt and hkey:
            cur_msgs = self._cur_msg_texts()
            help_txt = cur_msgs.get(hkey, "") or self._van_msg_texts.get(hkey, "")
        kind_str = ""
        if rrow is not None:
            kv_raw = rrow.values.get("種類")
            if isinstance(kv_raw, int) and not isinstance(kv_raw, bool):
                kind_str = RIDE_KIND_LABELS.get(kv_raw, f"未知({kv_raw})")
            elif kv_raw is not None and str(kv_raw):
                kind_str = str(kv_raw)
        if not kind_str:
            kind_str = str(rd.get("type", "") or "")
        users = [
            r.key for r in self.jobs_table().rows
            if str(r.values.get("乗り物", "") or "") == rid
        ]
        skills_lv1 = list(rrow.values.get("騎乗スキル1段階", []) or []) if rrow else []
        skills_lv2 = list(rrow.values.get("騎乗スキル2段階", []) or []) if rrow else []
        return {
            "rid": rid,
            "name": name,
            "type": kind_str,
            "description": help_txt,
            "innate": int(rrow.values.get("固有", 0)) if rrow else 0,
            "growth": int(rrow.values.get("成長", 0)) if rrow else 0,
            "skills_lv1": skills_lv1,
            "skills_lv2": skills_lv2,
            "catalog_skills": rd.get("skills", []),
            "users": users,
        }

    def all_ride_ids(self) -> list[str]:
        rt = self.ride_table()
        if rt is None:
            return []
        return [r.key for r in rt.rows if r.key]

    def find_ride_row(self, rid: str, bf: gb.BinFile | None = None) -> gb.Row | None:
        if not rid:
            return None
        tbl = (bf or self.cur_job).table("乗り物")
        if tbl is None:
            return None
        return next((r for r in tbl.rows if r.key == rid), None)

    def ride_is_editable(self, rid: str) -> bool:
        return bool(rid and rid != "RID_無し" and self.find_ride_row(rid) is not None)

    def jobs_using_ride(self, rid: str) -> list[str]:
        if not rid:
            return []
        return [
            r.key for r in self.jobs_table().rows
            if r.key and str(r.values.get("乗り物", "") or "") == rid
        ]

    def ride_status(self, rid: str) -> str:
        cur = self.find_ride_row(rid, self.cur_job)
        if cur is None:
            return "missing"
        base = self.find_ride_row(rid, self.base_job)
        van = self.find_ride_row(rid, self.van_job)
        if base is not None and self._row_changed_fields(base, cur):
            return "session_modified"
        if van is not None and self._row_changed_fields(van, cur):
            return "mod_modified"
        return "vanilla"

    def ride_tier_stats(self, rid: str, tier: int) -> dict[str, int]:
        if not (1 <= tier <= RIDE_STAT_TIERS):
            raise ValueError(f"坐骑成长阶段应为 1~{RIDE_STAT_TIERS}，收到: {tier}")
        row = self.find_ride_row(rid)
        if row is None:
            raise KeyError(f"坐骑不存在: {rid!r}")
        suf = "" if tier == 1 else f"#{tier}"
        return {jp: int(row.values.get(f"{jp}{suf}", 0) or 0) for jp, _ in STAT_FIELDS}

    def _coerce_ride_field(self, fdef: gb.FieldDef, raw: Any, *, existing_val: Any = _UNSET) -> Any:
        ft = fdef.ftype
        if ft in SCALAR_TYPE_BOUNDS:
            type_lo, type_hi = SCALAR_TYPE_BOUNDS[ft]
            if isinstance(raw, bool):
                raise ValueError(f"字段 {fdef.unique_name} 不接受布尔值")
            try:
                iv = int(str(raw).strip(), 0) if isinstance(raw, str) else int(raw)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"字段 {fdef.unique_name} 需要整数，收到: {raw!r}") from exc
            if iv < type_lo or iv > type_hi:
                raise ValueError(f"字段 {fdef.unique_name} 超出 {ft} 范围 [{type_lo}, {type_hi}]: {iv}")
            elo, ehi = _effective_int_bounds(fdef)
            if (iv < elo or iv > ehi) and (existing_val is _UNSET or iv != existing_val):
                raise ValueError(f"字段 {fdef.unique_name} 超出表内声明范围 [{elo}, {ehi}]: {iv}")
            return iv
        if ft in ("data[]", "string[]"):
            if not isinstance(raw, (list, tuple)):
                raise ValueError(f"字段 {fdef.unique_name} 需要字符串列表，收到: {type(raw).__name__}")
            return [str(x).strip() for x in raw if str(x).strip()]
        if ft in ("string", "data"):
            if not isinstance(raw, str):
                raise ValueError(f"字段 {fdef.unique_name} 需要字符串，收到: {type(raw).__name__}")
            return raw.strip()
        raise ValueError(f"坐骑表暂不支持直接编辑字段类型 {ft} ({fdef.unique_name})")

    def update_ride_fields(self, rid: str, updates: dict[str, Any]) -> list[str]:
        """Atomically validate and update existing `Job.bin :: 乗り物` row fields (no row expansion)."""
        if not rid or rid == "RID_無し":
            raise ValueError("占位坐骑 RID_無し 不可编辑")
        rt = self.ride_table()
        row = self.find_ride_row(rid)
        if rt is None or row is None:
            raise KeyError(f"坐骑不存在: {rid!r}")
        fdef_map = {f.unique_name: f for f in rt.fields}
        coerced: dict[str, Any] = {}
        for k, raw in updates.items():
            if k in ("RID", "名前", "ヘルプ"):
                raise ValueError(f"暂不支持直接修改坐骑键/文本键字段: {k}")
            fdef = fdef_map.get(k)
            if fdef is None:
                raise KeyError(f"乗り物 表不存在字段: {k!r}")
            coerced[k] = self._coerce_ride_field(fdef, raw, existing_val=row.values.get(k))
        changed: list[str] = []
        for k, val in coerced.items():
            if _norm_val(row.values.get(k)) != _norm_val(val):
                row.values[k] = copy.deepcopy(val)
                changed.append(k)
        if changed:
            self._edit_seq += 1
            self._recompute_dirty_flags()
        return changed

    def apply_ride_all_tiers_delta(
        self,
        rid: str,
        delta: int,
        *,
        include_extra: bool = False,
    ) -> list[str]:
        """Adjust Lv1~Lv10 ride stat bonuses by `delta` clamped to per-field table bounds."""
        if not self.ride_is_editable(rid):
            raise ValueError(f"坐骑 {rid!r} 不可编辑")
        rt = self.ride_table()
        row = self.find_ride_row(rid)
        assert rt is not None and row is not None
        fdef_map = {f.unique_name: f for f in rt.fields}
        stat_cols = STAT_FIELDS if include_extra else STAT_FIELDS[:9]
        updates: dict[str, int] = {}
        for tier in range(1, RIDE_STAT_TIERS + 1):
            suf = "" if tier == 1 else f"#{tier}"
            for jp, _ in stat_cols:
                k = f"{jp}{suf}"
                lo, hi = _effective_int_bounds(fdef_map[k])
                cur_v = int(row.values.get(k, 0) or 0)
                updates[k] = max(lo, min(hi, cur_v + int(delta)))
        return self.update_ride_fields(rid, updates)

    def undo_ride(self, rid: str) -> bool:
        cur = self.find_ride_row(rid, self.cur_job)
        base = self.find_ride_row(rid, self.base_job)
        if cur is None or base is None:
            return False
        if not self._row_changed_fields(base, cur):
            return False
        cur.values = copy.deepcopy(base.values)
        self._edit_seq += 1
        self._recompute_dirty_flags()
        return True

    def restore_ride_vanilla(self, rid: str) -> bool:
        cur = self.find_ride_row(rid, self.cur_job)
        van = self.find_ride_row(rid, self.van_job)
        if cur is None or van is None:
            return False
        if not self._row_changed_fields(van, cur):
            return False
        cur.values = copy.deepcopy(van.values)
        self._edit_seq += 1
        self._recompute_dirty_flags()
        return True

    @staticmethod
    def _find_support_group(bf: gb.BinFile | None, group_name: str) -> gb.Group | None:
        if bf is None or not group_name:
            return None
        st = bf.table("支援効果")
        if st is None:
            return None
        return next((g for g in st.groups if g.name == group_name), None)

    @staticmethod
    def _support_rows_sig(grp: gb.Group | None) -> list[tuple[tuple[str, int], ...]] | None:
        if grp is None:
            return None
        return [
            tuple((k, int(r.values.get(k, 0))) for k, _ in SUPPORT_STAT_FIELDS)
            for r in grp.rows
        ]

    def support_group_names(self) -> list[str]:
        st = self.support_table()
        if st is None:
            return []
        return [g.name for g in st.groups if g.name]

    def support_group_summary(self, group_name: str) -> list[dict[str, int]]:
        grp = self._find_support_group(self.cur_job, group_name)
        if grp is None:
            return []
        return [{k: int(r.values.get(k, 0)) for k, _ in SUPPORT_STAT_FIELDS} for r in grp.rows]

    def vanilla_support_group_summary(self, group_name: str) -> list[dict[str, int]]:
        grp = self._find_support_group(self.van_job, group_name)
        if grp is None:
            return []
        return [{k: int(r.values.get(k, 0)) for k, _ in SUPPORT_STAT_FIELDS} for r in grp.rows]

    def support_group_is_vanilla(self, group_name: str) -> bool:
        return self._find_support_group(self.van_job, group_name) is not None

    def support_group_is_editable(self, group_name: str) -> bool:
        grp = self._find_support_group(self.cur_job, group_name)
        return grp is not None and len(grp.rows) == len(SUPPORT_STAGE_LABELS) and group_name != SUPPORT_EMPTY_GROUP

    @staticmethod
    def _reindex_support_groups(st: gb.Table) -> None:
        for gi, g in enumerate(st.groups):
            g.idx = gi
            for ri, r in enumerate(g.rows):
                r.idx = ri

    def support_group_origin(self, group_name: str) -> str:
        cur_g = self._find_support_group(self.cur_job, group_name)
        if cur_g is None:
            return "missing"
        base_g = self._find_support_group(self.base_job, group_name)
        van_g = self._find_support_group(self.van_job, group_name)
        cur_sig = self._support_rows_sig(cur_g)
        if base_g is None:
            return "session_added"
        if cur_sig != self._support_rows_sig(base_g):
            return "session_edited"
        if van_g is None:
            return "mod_added"
        if cur_sig != self._support_rows_sig(van_g):
            return "mod_modified"
        return "vanilla"

    def support_group_max_preview(self, group_name: str) -> str:
        rows = self.support_group_summary(group_name)
        if not rows:
            return "无加成"
        top = rows[-1]
        nonzero = [f"{zh}{v:+d}" for k, zh in SUPPORT_STAT_FIELDS if (v := int(top.get(k, 0))) != 0]
        return "、".join(nonzero) if nonzero else "全 0"

    def all_support_group_statuses(self) -> list[dict[str, Any]]:
        st = self.support_table()
        if st is None:
            return []
        users_by_grp: dict[str, list[str]] = {}
        for r in self.jobs_table().rows:
            if not r.key:
                continue
            g = str(r.values.get("支援効果", "") or "")
            if g:
                users_by_grp.setdefault(g, []).append(r.key)
        out: list[dict[str, Any]] = []
        for g in st.groups:
            if not g.name:
                continue
            out.append({
                "name": g.name,
                "origin": self.support_group_origin(g.name),
                "row_count": len(g.rows),
                "users": users_by_grp.get(g.name, []),
                "is_vanilla": self.support_group_is_vanilla(g.name),
                "is_editable": len(g.rows) == len(SUPPORT_STAGE_LABELS) and g.name != SUPPORT_EMPTY_GROUP,
                "preview": self.support_group_max_preview(g.name),
            })
        return out

    def jobs_using_support(self, group_name: str) -> list[str]:
        return [
            r.key for r in self.jobs_table().rows
            if str(r.values.get("支援効果", "") or "") == group_name
        ]

    @staticmethod
    def _coerce_support_s16(field_name: str, raw: Any) -> int:
        if isinstance(raw, bool):
            raise ValueError(f"支援效果字段「{field_name}」必须是整数，不能是布尔值")
        s = str(raw).strip() if raw is not None else ""
        if not s:
            raise ValueError(f"支援效果字段「{field_name}」不能为空")
        try:
            iv = int(s, 0) if isinstance(raw, str) else int(raw)
        except Exception as exc:
            raise ValueError(f"支援效果字段「{field_name}」数值非法: {raw!r}") from exc
        lo, hi = SCALAR_TYPE_BOUNDS["s16"]
        if iv < lo or iv > hi:
            raise ValueError(f"支援效果字段「{field_name}」超出 s16 范围 [{lo}, {hi}]: {iv}")
        return iv

    def update_support_group_rows(
        self,
        group_name: str,
        rows_values: list[dict[str, Any]],
    ) -> list[tuple[int, str]]:
        """Atomically validate (s16 bounds) and update all rows of an existing 支援効果 group."""
        grp = self._find_support_group(self.cur_job, group_name)
        if grp is None:
            raise KeyError(f"找不到支援效果分组: {group_name!r}")
        if group_name == SUPPORT_EMPTY_GROUP or not grp.rows:
            raise ValueError(f"支援效果分组「{group_name}」为 0 行空占位组，不可编辑数值")
        if len(grp.rows) != len(SUPPORT_STAGE_LABELS):
            raise ValueError(
                f"支援效果分组「{group_name}」包含异常阶段行数（当前 {len(grp.rows)} 行，正常应为 {len(SUPPORT_STAGE_LABELS)} 行），禁止编辑"
            )
        if len(rows_values) != len(grp.rows):
            raise ValueError(f"支援效果分组「{group_name}」需要 {len(grp.rows)} 个阶段行，收到 {len(rows_values)} 行")

        # Validate every cell before mutating any row (atomic)
        validated: list[dict[str, int]] = []
        for ri, row_in in enumerate(rows_values):
            if not isinstance(row_in, dict):
                raise ValueError(f"第 {ri} 阶段数据格式非法")
            coerced: dict[str, int] = {}
            for k, zh in SUPPORT_STAT_FIELDS:
                if k in row_in:
                    coerced[k] = self._coerce_support_s16(f"Lv{ri}.{zh}", row_in[k])
                else:
                    coerced[k] = int(grp.rows[ri].values.get(k, 0))
            validated.append(coerced)

        changed: list[tuple[int, str]] = []
        for ri, coerced in enumerate(validated):
            r = grp.rows[ri]
            for k, val in coerced.items():
                if int(r.values.get(k, 0)) != val:
                    r.values[k] = val
                    changed.append((ri, k))
        if changed:
            self._edit_seq += 1
            self._recompute_dirty_flags()
        return changed

    def apply_support_group_delta(
        self,
        group_name: str,
        delta: int,
        *,
        include_lv0: bool = False,
    ) -> list[tuple[int, str]]:
        """Add `delta` to all non-zero (or all) cells across stages of a support group."""
        grp = self._find_support_group(self.cur_job, group_name)
        if grp is None:
            raise KeyError(f"找不到支援效果分组: {group_name!r}")
        if group_name == SUPPORT_EMPTY_GROUP or not grp.rows:
            raise ValueError(f"支援效果分组「{group_name}」为 0 行空占位组，不可调整")
        delta_i = self._coerce_support_s16("增量", delta)
        next_rows: list[dict[str, int]] = []
        for ri, r in enumerate(grp.rows):
            vals = {k: int(r.values.get(k, 0)) for k, _ in SUPPORT_STAT_FIELDS}
            if ri > 0 or include_lv0:
                for k in vals:
                    vals[k] = vals[k] + delta_i
            next_rows.append(vals)
        return self.update_support_group_rows(group_name, next_rows)

    def copy_support_group_values(self, target_name: str, source_name: str) -> list[tuple[int, str]]:
        """Copy all stage stat values from `source_name` into `target_name`."""
        src = self._find_support_group(self.cur_job, source_name)
        if src is None or not src.rows:
            raise ValueError(f"源支援效果分组「{source_name}」不存在或无有效数据行")
        src_rows = [{k: int(r.values.get(k, 0)) for k, _ in SUPPORT_STAT_FIELDS} for r in src.rows]
        return self.update_support_group_rows(target_name, src_rows)

    def clone_support_group(
        self,
        source_name: str,
        new_name: str,
        *,
        assign_to_jid: str | None = None,
    ) -> str:
        """Clone an existing non-empty 支援効果 group into a new independent group."""
        st = self.support_table()
        if st is None:
            raise RuntimeError("Job.bin 中缺少 支援効果 表")
        src = self._find_support_group(self.cur_job, source_name)
        if src is None:
            raise KeyError(f"找不到源支援效果分组: {source_name!r}")
        if source_name == SUPPORT_EMPTY_GROUP or len(src.rows) != len(SUPPORT_STAGE_LABELS):
            raise ValueError(f"不能从无效或空占位分组「{source_name}」克隆，请选择含 {len(SUPPORT_STAGE_LABELS)} 个阶段的有效支援分组（如 援護、攻勢、魔道）")
        clean_name = str(new_name or "").strip()
        if not clean_name:
            raise ValueError("新支援效果分组名称不能为空")
        if any(ord(ch) < 32 for ch in clean_name):
            raise ValueError("新支援效果分组名称不能包含控制字符")
        if self._find_support_group(self.cur_job, clean_name) is not None:
            raise ValueError(f"支援效果分组「{clean_name}」已存在，请换一个名称")
        target_job_row: gb.Row | None = None
        if assign_to_jid is not None:
            target_job_row = self.find_job_row(assign_to_jid)
            if target_job_row is None:
                raise KeyError(f"找不到要绑定的兵种: {assign_to_jid}")

        cloned = copy.deepcopy(src)
        cloned.name = clean_name
        for r in cloned.rows:
            r.key = clean_name
        st.groups.append(cloned)
        self._reindex_support_groups(st)
        if target_job_row is not None:
            target_job_row.values["支援効果"] = clean_name
        self._edit_seq += 1
        self._recompute_dirty_flags()
        return clean_name

    def undo_support_group(self, group_name: str) -> bool:
        """Undo current-session edits on `group_name` (or delete if added in this session and unused)."""
        st = self.support_table()
        if st is None:
            return False
        cur_idx = next((i for i, g in enumerate(st.groups) if g.name == group_name), None)
        if cur_idx is None:
            return False
        base_g = self._find_support_group(self.base_job, group_name)
        if base_g is None:
            users = self.jobs_using_support(group_name)
            if users:
                preview = "、".join(f"{self.job_name(j)}({j})" for j in users[:6])
                raise ValueError(
                    f"支援效果分组「{group_name}」为本会话新增，但仍被 {len(users)} 个兵种引用（{preview}）；"
                    "请先将这些兵种切换到其他支援组后再撤销/删除。"
                )
            st.groups.pop(cur_idx)
            self._reindex_support_groups(st)
            self._edit_seq += 1
            self._recompute_dirty_flags()
            return True
        if self._support_rows_sig(st.groups[cur_idx]) == self._support_rows_sig(base_g):
            return False
        st.groups[cur_idx] = copy.deepcopy(base_g)
        self._reindex_support_groups(st)
        self._edit_seq += 1
        self._recompute_dirty_flags()
        return True

    def restore_support_group_vanilla(self, group_name: str) -> bool:
        """Restore a vanilla 支援効果 group back to vanilla values."""
        st = self.support_table()
        if st is None:
            return False
        cur_idx = next((i for i, g in enumerate(st.groups) if g.name == group_name), None)
        if cur_idx is None:
            return False
        van_g = self._find_support_group(self.van_job, group_name)
        if van_g is None:
            raise ValueError(f"支援效果分组「{group_name}」不是原版分组，无法恢复原版（如需移除请使用「删除新增组」）")
        if self._support_rows_sig(st.groups[cur_idx]) == self._support_rows_sig(van_g):
            return False
        st.groups[cur_idx] = copy.deepcopy(van_g)
        self._reindex_support_groups(st)
        self._edit_seq += 1
        self._recompute_dirty_flags()
        return True

    def delete_added_support_group(self, group_name: str) -> None:
        """Delete a non-vanilla (custom/cloned) 支援効果 group if no job references it."""
        st = self.support_table()
        if st is None:
            raise RuntimeError("Job.bin 中缺少 支援効果 表")
        cur_idx = next((i for i, g in enumerate(st.groups) if g.name == group_name), None)
        if cur_idx is None:
            raise KeyError(f"找不到支援效果分组: {group_name!r}")
        if self.support_group_is_vanilla(group_name):
            raise ValueError(f"原版支援效果分组「{group_name}」不允许删除")
        users = self.jobs_using_support(group_name)
        if users:
            preview = "、".join(f"{self.job_name(j)}({j})" for j in users[:6])
            more = f" 等 {len(users)} 个兵种" if len(users) > 6 else ""
            raise ValueError(
                f"无法删除支援效果分组「{group_name}」：仍有兵种正在引用（{preview}{more}）。\n"
                "请先将这些兵种改绑为其他支援分组后再删除。"
            )
        st.groups.pop(cur_idx)
        self._reindex_support_groups(st)
        self._edit_seq += 1
        self._recompute_dirty_flags()

    def classify_job(self, row: gb.Row, rev_dismount: dict[str, str] | None = None) -> str:
        if row.key == "JID_無し":
            return "placeholder"
        rev = rev_dismount if rev_dismount is not None else self._dismount_reverse_map()
        if row.key in rev or row.key.endswith("下馬"):
            return "dismount"
        deploy = int(row.values.get("配備", 0))
        mexp = int(row.values.get("成長経験", 0))
        if deploy in (1, 2) or mexp > 0:
            return "playable"
        return "enemy"

    def _row_changed_fields(self, a: gb.Row | None, b: gb.Row) -> list[str]:
        if a is None:
            return list(b.values.keys())
        return [
            k for k in b.values
            if _norm_val(a.values.get(k)) != _norm_val(b.values.get(k))
        ]

    def job_status(
        self,
        jid: str,
        rev_dismount: dict[str, str] | None = None,
        *,
        _cur_msgs: dict[str, str] | None = None,
    ) -> JobRowStatus:
        row = self.find_job_row(jid)
        if row is None:
            raise KeyError(f"找不到兵种: {jid}")
        rev = rev_dismount if rev_dismount is not None else self._dismount_reverse_map()
        cat = self.classify_job(row, rev)
        van_r = self._van_job_map.get(jid)
        base_r = self._base_job_map.get(jid)
        sess_ch = self._row_changed_fields(base_r, row)
        van_ch = self._row_changed_fields(van_r, row) if van_r is not None else list(row.values.keys())

        cur_msgs = _cur_msgs if _cur_msgs is not None else self._cur_msg_texts()
        for tfield in ("名前", "ヘルプ"):
            lbl = str(row.values.get(tfield, "") or "")
            if lbl and cur_msgs.get(lbl, "") != self._base_msg_texts.get(lbl, ""):
                if f"MSBT:{tfield}" not in sess_ch:
                    sess_ch.append(f"MSBT:{tfield}")

        if sess_ch:
            origin = "session_modified"
        elif van_r is None:
            origin = "mod_added"
        else:
            has_msg_mod = any(
                (lbl := str(row.values.get(tf, "") or ""))
                and cur_msgs.get(lbl, "") != self._van_msg_texts.get(lbl, "")
                for tf in ("名前", "ヘルプ")
            )
            origin = "mod_modified" if (van_ch or has_msg_mod) else "vanilla"

        dm_jid, _explicit = self.dismount_of(jid)
        mt_jid = rev.get(jid, "") or (jid[:-2] if jid.endswith("下馬") and self.find_job_row(jid[:-2]) else "")
        mount_rid = str(row.values.get("乗り物", "") or "")
        move_total = int(row.values.get("移動", 0)) + int(row.values.get("移動#2", 0))
        return JobRowStatus(
            jid=jid,
            zh_name=self.job_name(jid, _cur_msgs=cur_msgs),
            rank=int(row.values.get("ランク", 0)),
            sex=int(row.values.get("性別", 0)),
            move_type=int(row.values.get("移動タイプ", 0)),
            move_total=move_total,
            mount_rid=mount_rid,
            mount_name=self.ride_name(mount_rid, _cur_msgs=cur_msgs),
            category=cat,
            origin_status=origin,
            changed_fields=tuple(van_ch),
            is_dismount=(cat == "dismount"),
            dismount_jid=dm_jid,
            mounted_jid=mt_jid,
        )

    def all_job_statuses(self) -> list[JobRowStatus]:
        key = (self._edit_seq, self._session_rev, id(self.cur_msg_doc))
        if self._statuses_cache_key == key:
            return list(self._statuses_cache)
        cur_msgs = self._cur_msg_texts()
        rev = self._dismount_reverse_map()
        statuses = [
            self.job_status(r.key, rev, _cur_msgs=cur_msgs)
            for r in self.jobs_table().rows
            if r.key
        ]
        self._statuses_cache = statuses
        self._statuses_cache_key = key
        return list(statuses)

    def job_meta_for_person_editor(self) -> tuple[dict[str, str], dict[str, dict[str, Any]]]:
        """Provide live job names & metadata for unified PersonConfigSession linkage."""
        names: dict[str, str] = {}
        meta: dict[str, dict[str, Any]] = {}
        cur_msgs = self._cur_msg_texts()
        rev = self._dismount_reverse_map()
        for r in self.jobs_table().rows:
            if not r.key:
                continue
            nm = self.job_name(r.key, _cur_msgs=cur_msgs)
            dm_jid, _explicit = self.dismount_of(r.key)
            names[r.key] = nm
            meta[r.key] = {
                "jid": r.key,
                "name": nm,
                "rank": int(r.values.get("ランク", 0)),
                "sex": int(r.values.get("性別", 0)),
                "move_type": int(r.values.get("移動タイプ", 0)),
                "mount": str(r.values.get("乗り物", "") or ""),
                "is_dismount": (r.key in rev) or r.key.endswith("下馬"),
                "dismount_jid": dm_jid,
            }
        return names, meta

    # ------------------------------------------------------------------
    # MSBT editing, shared-label isolation, & orphan cleanup (P2-4)
    # ------------------------------------------------------------------
    def find_shared_text_users(self, label: str, field: str = "名前") -> list[str]:
        if not label:
            return []
        return [
            r.key for r in self.jobs_table().rows
            if str(r.values.get(field, "") or "") == label
        ]

    def _is_label_referenced(self, label: str) -> bool:
        if not label:
            return False
        for r in self.jobs_table().rows:
            if str(r.values.get("名前", "") or "") == label or str(r.values.get("ヘルプ", "") or "") == label:
                return True
        rt = self.ride_table()
        if rt is not None:
            for r in rt.rows:
                if str(r.values.get("名前", "") or "") == label or str(r.values.get("ヘルプ", "") or "") == label:
                    return True
        return False

    def _prune_orphan_created_labels(self) -> int:
        if self.cur_msg_doc is None or not self._created_msg_labels:
            return 0
        removed = 0
        for lbl in list(self._created_msg_labels):
            if not self._is_label_referenced(lbl):
                if lbl in self.cur_msg_doc.labels:
                    self.cur_msg_doc.remove_label(lbl)
                self._created_msg_labels.discard(lbl)
                self._edited_msg_labels.pop(lbl, None)
                removed += 1
        return removed

    def set_job_text(self, jid: str, field: str, text: str) -> str:
        if field not in ("名前", "ヘルプ"):
            raise ValueError(f"不支持文本字段: {field}")
        if self.cur_msg_doc is None:
            raise RuntimeError("未找到原版 Job.msbt.zst，无法编辑文本")
        row = self.find_job_row(jid)
        if row is None:
            raise KeyError(f"找不到兵种: {jid}")
        label = str(row.values.get(field, "") or "").strip()
        if not label:
            label = self.fork_job_text_label(jid, field, initial_text=str(text))
            self._edited_msg_labels.setdefault(label, set()).add(jid)
            return label
        new_text = str(text)
        # No-op if text is unchanged (preserves raw arg tags / literal braces without re-encoding)
        if self._cur_msg_texts().get(label) == new_text and label in self.cur_msg_doc.labels:
            return label
        _write_edited_msbt_text(self.cur_msg_doc, label, new_text)
        self._edited_msg_labels.setdefault(label, set()).add(jid)
        self._edit_seq += 1
        self._recompute_dirty_flags()
        return label

    def fork_job_text_label(
        self,
        jid: str,
        field: str,
        new_label: str | None = None,
        *,
        initial_text: str | None = None,
    ) -> str:
        """Create an independent MSBT label for `jid`, preserving arg tags/raw blobs & pruning orphan labels."""
        if field not in ("名前", "ヘルプ"):
            raise ValueError(f"不支持文本字段: {field}")
        if self.cur_msg_doc is None:
            raise RuntimeError("未找到原版 Job.msbt.zst，无法创建独立文本键")
        row = self.find_job_row(jid)
        if row is None:
            raise KeyError(f"找不到兵种: {jid}")

        old_label = str(row.values.get(field, "") or "")
        cur_state = self._cur_msg_state()
        old_text = cur_state["texts"].get(old_label, "") if old_label else ""
        old_blob = cur_state["raw_blobs"].get(old_label) if old_label else None
        if new_label:
            cand = new_label.strip()
            if not cand or not cand.isascii():
                raise ValueError(f"MSBT 文本键必须为非空 ASCII 字符串: {cand!r}")
            if cand in self.cur_msg_doc.labels:
                raise ValueError(f"MSBT 文本键已存在: {cand!r}")
            label = cand
        else:
            prefix = "MJID_H_" if field == "ヘルプ" else "MJID_"
            base_slug = old_label.removeprefix(prefix) if old_label.startswith(prefix) else f"Job_{_fnv1_64_low32(jid):08x}"
            if not base_slug or not base_slug.isascii():
                base_slug = f"Job_{_fnv1_64_low32(jid):08x}"
            # Strip trailing _CustomN when forking repeatedly
            if "_Custom" in base_slug:
                stem, tail = base_slug.rsplit("_Custom", 1)
                if tail.isdigit() and stem:
                    base_slug = stem
            idx = 1
            while True:
                cand = f"{prefix}{base_slug}_Custom{idx}"
                if cand not in self.cur_msg_doc.labels:
                    label = cand
                    break
                idx += 1

        if old_blob is not None and (initial_text is None or str(initial_text) == old_text):
            # Preserve exact raw binary entry (arg tags, mixed literal braces, control codes)
            self.cur_msg_doc._set_blob(label, old_blob)
        else:
            cur_text = str(initial_text) if initial_text is not None else old_text
            _write_edited_msbt_text(
                self.cur_msg_doc,
                label,
                cur_text,
                source_label=old_label or None,
            )
        self._created_msg_labels.add(label)
        if initial_text is not None:
            self._edited_msg_labels.setdefault(label, set()).add(jid)
        row.values[field] = label
        self._prune_orphan_created_labels()
        self._edit_seq += 1
        self._recompute_dirty_flags()
        return label

    # ------------------------------------------------------------------
    # Field editing, atomic form apply, batch stat ops, copy/sync, undo & restore
    # ------------------------------------------------------------------
    def _coerce_field_changes(self, jid: str, changes: dict[str, Any]) -> tuple[gb.Row, dict[str, Any]]:
        row = self.find_job_row(jid)
        if row is None:
            raise KeyError(f"找不到兵种: {jid}")
        fmap = {f.unique_name: f for f in self.jobs_table().fields}
        valid_jids = {r.key for r in self.jobs_table().rows if r.key}

        coerced: dict[str, Any] = {}
        for uname, raw_val in changes.items():
            if uname not in fmap:
                raise KeyError(f"兵種表不包含字段: {uname}")
            fdef = fmap[uname]
            val = _coerce_job_field(fdef, raw_val)
            if fdef.ftype == "ref" and val and val not in valid_jids:
                raise ValueError(f"引用字段 {uname} 指向不存在的兵种: {val!r}")
            coerced[uname] = val
        return row, coerced

    def update_job_fields(self, jid: str, changes: dict[str, Any]) -> list[str]:
        """Validate and apply field updates to a single Job row (never auto-syncs asymmetric refs)."""
        row, coerced = self._coerce_field_changes(jid, changes)
        applied: list[str] = []
        for uname, val in coerced.items():
            if _norm_val(row.values.get(uname)) != _norm_val(val):
                row.values[uname] = copy.deepcopy(val)
                applied.append(uname)
        if applied:
            self._prune_orphan_created_labels()
            self._edit_seq += 1
            self._recompute_dirty_flags()
        return applied

    def apply_job_form_edits(
        self,
        jid: str,
        field_changes: dict[str, Any],
        *,
        name_text: str | None = None,
        help_text: str | None = None,
    ) -> list[str]:
        """Atomically validate & apply both Job.bin field changes and MSBT texts in one memory transaction."""
        row, coerced = self._coerce_field_changes(jid, field_changes)
        want_name = name_text is not None and name_text != self.job_name(jid)
        want_help = help_text is not None and help_text != self.job_help(jid)
        if (want_name or want_help) and self.cur_msg_doc is None:
            raise RuntimeError("未找到原版 Job.msbt.zst，无法编辑兵种中文文本")

        row_snap = copy.deepcopy(row.values)
        msg_snap = copy.deepcopy(self.cur_msg_doc) if self.cur_msg_doc is not None else None
        created_snap = set(self._created_msg_labels)
        edited_snap = {k: set(v) for k, v in self._edited_msg_labels.items()}
        try:
            applied: list[str] = []
            for uname, val in coerced.items():
                if _norm_val(row.values.get(uname)) != _norm_val(val):
                    row.values[uname] = copy.deepcopy(val)
                    applied.append(uname)
            if want_name:
                assert name_text is not None
                self.set_job_text(jid, "名前", name_text)
                applied.append("MSBT:名前")
            if want_help:
                assert help_text is not None
                self.set_job_text(jid, "ヘルプ", help_text)
                applied.append("MSBT:ヘルプ")
            if applied:
                self._prune_orphan_created_labels()
                self._edit_seq += 1
                self._recompute_dirty_flags()
            return applied
        except Exception:
            row.values = row_snap
            self.cur_msg_doc = msg_snap
            self._created_msg_labels = created_snap
            self._edited_msg_labels = edited_snap
            self._recompute_dirty_flags()
            raise

    def apply_stat_group_op(
        self,
        jid: str,
        group_suffix: str,
        *,
        delta: int = 0,
        scale: float | None = None,
        set_value: int | None = None,
        include_extra: bool = False,
    ) -> list[str]:
        row = self.find_job_row(jid)
        if row is None:
            raise KeyError(f"找不到兵种: {jid}")
        grp = next((g for g in STAT_GROUPS if g[0] == group_suffix), None)
        if grp is None:
            raise ValueError(f"未知能力组后缀: {group_suffix!r}")
        _suf, _lbl, _inf, ftype, _dmin, _dmax = grp
        type_lo, type_hi = SCALAR_TYPE_BOUNDS[ftype]
        target_stats = STAT_FIELDS if include_extra else STAT_FIELDS[:9]
        updates: dict[str, int] = {}
        for jp, _zh in target_stats:
            uname = f"{jp}{group_suffix}"
            fdef = self.field_def(uname)
            bounds = decode_extra_bounds(fdef)
            lo = max(type_lo, int(bounds[0])) if bounds else type_lo
            hi = min(type_hi, int(bounds[1])) if bounds else type_hi
            cur_v = int(row.values.get(uname, 0))
            if set_value is not None:
                nv = int(set_value)
            elif scale is not None:
                nv = int(round(cur_v * float(scale)))
            else:
                nv = cur_v + int(delta)
            nv = max(lo, min(hi, nv))
            updates[uname] = nv
        return self.update_job_fields(jid, updates)

    def copy_from_job(
        self,
        target_jid: str,
        source_jid: str,
        *,
        sections: tuple[str, ...] = ("stats",),
    ) -> list[str]:
        tgt = self.find_job_row(target_jid)
        src = self.find_job_row(source_jid)
        if tgt is None or src is None:
            raise KeyError(f"兵种不存在: target={target_jid!r}, source={source_jid!r}")
        changes: dict[str, Any] = {}
        for sec in sections:
            if sec == "stats":
                for suf, *_ in STAT_GROUPS:
                    for jp, _ in STAT_FIELDS:
                        k = f"{jp}{suf}"
                        changes[k] = src.values[k]
            elif sec.startswith("stat_group:"):
                suf = sec.split(":", 1)[1]
                for jp, _ in STAT_FIELDS:
                    k = f"{jp}{suf}"
                    changes[k] = src.values[k]
            elif sec == "weapons":
                for _idx, jp, _, _ in WEAPON_APTITUDE_FIELDS:
                    changes[jp] = src.values[jp]
                    changes[f"{jp}#2"] = src.values[f"{jp}#2"]
                for sh in SHARED_CHOICE_FIELDS:
                    changes[sh] = src.values[sh]
                changes["専用装備"] = copy.deepcopy(src.values["専用装備"])
            elif sec == "skills":
                for sf, _ in SKILL_ARRAY_FIELDS:
                    changes[sf] = copy.deepcopy(src.values[sf])
            elif sec == "cc":
                for k in ("CC必要条件", "CC秘匿条件", "CC必要アイテム", "CC禁止キャラ", "不合格係数", "返還試験", "CC表示武器", "性別"):
                    changes[k] = copy.deepcopy(src.values[k])
            elif sec == "appearance":
                for k in ("アイコン名", "アセットフラグ"):
                    changes[k] = copy.deepcopy(src.values[k])
            else:
                raise ValueError(f"未知复制分区: {sec!r}")
        return self.update_job_fields(target_jid, changes)

    def sync_with_dismount_partner(
        self,
        jid: str,
        *,
        sections: tuple[str, ...] = ("stat_group:", "stat_group:#3", "stat_group:#4", "stat_group:#5", "weapons", "skills"),
    ) -> tuple[str, list[str]]:
        dm, _exp = self.dismount_of(jid)
        partner = dm or self.mounted_of(jid)
        if not partner:
            raise ValueError(f"兵种 {jid} 未找到关联的骑乘/下马形态")
        applied = self.copy_from_job(partner, jid, sections=sections)
        return partner, applied

    # ------------------------------------------------------------------
    # Batch editing (atomic with dry-run preview & scalar clamping)
    # ------------------------------------------------------------------
    def resolve_batch_target_jids(
        self,
        scope: str,
        *,
        current_jid: str | None = None,
        filtered_jids: list[str] | tuple[str, ...] | None = None,
        custom_jids: list[str] | tuple[str, ...] | None = None,
        include_dismount: bool = False,
        include_enemy: bool = False,
    ) -> list[str]:
        """Resolve an ordered, deduplicated list of target JIDs for a batch edit scope."""
        statuses = self.all_job_statuses()
        st_by_jid = {st.jid: st for st in statuses}
        order = [st.jid for st in statuses]
        selected: set[str] = set()

        if scope == "current":
            if current_jid and current_jid in st_by_jid:
                selected.add(current_jid)
                if include_dismount:
                    dm, _exp = self.dismount_of(current_jid)
                    if dm and dm in st_by_jid:
                        selected.add(dm)
        elif scope == "filtered":
            for jid in (filtered_jids or ()):
                st = st_by_jid.get(jid)
                if st is None or st.category == "placeholder":
                    continue
                selected.add(jid)
                if include_dismount:
                    dm, _exp = self.dismount_of(jid)
                    if dm and dm in st_by_jid:
                        selected.add(dm)
        elif scope == "playable":
            for st in statuses:
                if st.category == "playable":
                    selected.add(st.jid)
                elif st.category == "dismount" and include_dismount:
                    selected.add(st.jid)
                elif st.category == "enemy" and include_enemy:
                    selected.add(st.jid)
        elif scope == "all":
            for st in statuses:
                if st.category == "placeholder":
                    continue
                if st.category == "dismount" and not include_dismount:
                    continue
                if st.category == "enemy" and not include_enemy:
                    continue
                selected.add(st.jid)
        elif scope == "custom":
            for jid in (custom_jids or ()):
                if jid in st_by_jid:
                    selected.add(jid)
        else:
            raise ValueError(f"未知批量作用范围: {scope!r}")

        return [jid for jid in order if jid in selected]

    def batch_edit_jobs(
        self,
        target_jids: list[str] | tuple[str, ...],
        op_type: str,
        params: dict[str, Any],
        *,
        clamp: bool = True,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Atomically preview (`dry_run=True`) or apply a batch operation across multiple jobs."""
        seen: set[str] = set()
        targets: list[tuple[str, gb.Row]] = []
        for jid in target_jids:
            if jid in seen:
                continue
            seen.add(jid)
            row = self.find_job_row(jid)
            if row is None:
                raise KeyError(f"找不到目标兵种: {jid}")
            targets.append((jid, row))

        if not targets:
            return {
                "target_count": 0,
                "changed_jobs": 0,
                "changed_fields": 0,
                "clamped_count": 0,
                "changed_jids": [],
                "sample_diffs": [],
            }

        clamped_count = 0

        def _apply_scalar(
            uname: str,
            raw_new: int,
            *,
            bounds_override: tuple[int, int] | None = None,
        ) -> int:
            nonlocal clamped_count
            fdef = self.field_def(uname)
            type_lo, type_hi = SCALAR_TYPE_BOUNDS[fdef.ftype]
            bounds = decode_extra_bounds(fdef)
            lo = max(type_lo, int(bounds[0])) if bounds else type_lo
            hi = min(type_hi, int(bounds[1])) if bounds else type_hi
            if bounds_override is not None:
                lo = max(lo, int(bounds_override[0]))
                hi = min(hi, int(bounds_override[1]))
            if raw_new < lo or raw_new > hi:
                if clamp:
                    clamped_count += 1
                    return max(lo, min(hi, raw_new))
                raise ValueError(f"字段 {uname} 结果 {raw_new} 超出合法范围 [{lo}, {hi}]")
            return raw_new

        # Validate operation parameters upfront
        valid_stat_suffixes = {g[0]: g for g in STAT_GROUPS}
        valid_weapon_jps = {jp for _i, jp, _zh, _c in WEAPON_APTITUDE_FIELDS}
        valid_skill_fields = {sf for sf, _ in SKILL_ARRAY_FIELDS}

        if op_type == "stat_group":
            suf = str(params.get("group_suffix", ""))
            if suf not in valid_stat_suffixes:
                raise ValueError(f"未知能力组后缀: {suf!r}")
            mode = str(params.get("mode", "delta"))
            if mode not in ("delta", "scale", "set"):
                raise ValueError(f"未知能力调整模式: {mode!r}")
            raw_val = params.get("value")
            if raw_val is None or isinstance(raw_val, bool):
                raise ValueError("请输入有效的调整数值")
            num_val = float(raw_val) if mode == "scale" else int(str(raw_val).strip(), 0) if isinstance(raw_val, str) else int(raw_val)
            include_extra = bool(params.get("include_extra", False))
            stat_list = STAT_FIELDS if include_extra else STAT_FIELDS[:9]
        elif op_type == "move":
            move_field = str(params.get("field", "移動"))
            if move_field not in ("移動", "移動#2", "移動#3", "total"):
                raise ValueError(f"未知移动力目标字段: {move_field!r}")
            mode = str(params.get("mode", "delta"))
            if mode not in ("delta", "set", "min"):
                raise ValueError(f"未知移动力调整模式: {mode!r}")
            raw_val = params.get("value")
            if raw_val is None or isinstance(raw_val, bool):
                raise ValueError("请输入有效的移动力数值")
            num_val = int(str(raw_val).strip(), 0) if isinstance(raw_val, str) else int(raw_val)
        elif op_type == "sex":
            raw_val = params.get("value", 0)
            sex_val = int(str(raw_val).strip(), 0) if isinstance(raw_val, str) else int(raw_val)
            if sex_val not in SEX_LABELS:
                raise ValueError(f"性别限制值非法: {sex_val!r}")
        elif op_type == "weapon":
            mode = str(params.get("mode", "unlock"))
            if mode not in ("unlock", "set", "clear_cc"):
                raise ValueError(f"未知武器资质调整模式: {mode!r}")
            target_wp = str(params.get("target", "phys"))
            if mode == "clear_cc":
                wp_fields: list[str] = []
            elif target_wp == "phys":
                wp_fields = ["剣", "槍", "斧", "弓", "格闘"]
            elif target_wp == "magic":
                wp_fields = ["黒魔", "白魔"]
            elif target_wp == "all":
                wp_fields = ["剣", "槍", "斧", "弓", "格闘", "黒魔", "白魔"]
            elif target_wp in valid_weapon_jps:
                wp_fields = [target_wp]
            else:
                raise ValueError(f"未知武器/资质目标: {target_wp!r}")
            if mode == "set":
                raw_val = params.get("value", 0)
                wp_set_val = int(str(raw_val).strip(), 0) if isinstance(raw_val, str) else int(raw_val)
        elif op_type == "skill":
            sk_field = str(params.get("field", ""))
            if sk_field not in valid_skill_fields:
                raise ValueError(f"未知技能数组字段: {sk_field!r}")
            mode = str(params.get("mode", "add"))
            if mode not in ("add", "remove", "replace"):
                raise ValueError(f"未知技能批量操作模式: {mode!r}")
            sid = str(params.get("sid", "") or "").strip()
            old_sid = str(params.get("old_sid", "") or "").strip()
            if not sid:
                raise ValueError("请选择目标技能 SID")
            if mode == "replace" and not old_sid:
                raise ValueError("替换技能时必须选择原技能 SID")
        elif op_type == "cc_cond":
            mode = str(params.get("mode", "clear_both"))
            if mode not in ("clear_req", "clear_hid", "clear_both", "remove_token"):
                raise ValueError(f"未知转职条件操作模式: {mode!r}")
            cond_token = str(params.get("token", "") or "").strip()
            if mode == "remove_token" and not cond_token:
                raise ValueError("移除指定条件时必须选择一个条件标记")
        elif op_type == "cc_item":
            mode = str(params.get("mode", "clear"))
            if mode not in ("clear", "set"):
                raise ValueError(f"未知转职道具操作模式: {mode!r}")
            cc_iid = str(params.get("iid", "") or "").strip()
            if mode == "set" and not cc_iid:
                raise ValueError("统一设置转职道具时必须选择一个道具 IID")
        elif op_type == "cc_banned":
            mode = str(params.get("mode", "clear"))
            if mode not in ("clear", "remove_pid"):
                raise ValueError(f"未知禁止角色操作模式: {mode!r}")
            ban_pid = str(params.get("pid", "") or "").strip()
            if mode == "remove_pid" and not ban_pid:
                raise ValueError("移除指定禁止角色时必须选择一个角色 PID")
        else:
            raise ValueError(f"未知批量操作类型: {op_type!r}")

        staged: list[tuple[str, gb.Row, dict[str, Any]]] = []
        sample_diffs: list[str] = []
        changed_fields = 0

        for jid, row in targets:
            changes: dict[str, Any] = {}
            if op_type == "stat_group":
                for jp, _zh in stat_list:
                    uname = f"{jp}{suf}"
                    cur_v = int(row.values.get(uname, 0))
                    if mode == "delta":
                        nv = _apply_scalar(uname, cur_v + int(num_val))
                    elif mode == "scale":
                        nv = _apply_scalar(uname, int(round(cur_v * float(num_val))))
                    else:
                        nv = _apply_scalar(uname, int(num_val))
                    if nv != cur_v:
                        changes[uname] = nv
            elif op_type == "move":
                if move_field == "total":
                    base_m = int(row.values.get("移動", 0))
                    cur_b = int(row.values.get("移動#2", 0))
                    cur_total = base_m + cur_b
                    if mode == "delta":
                        want_b = cur_b + int(num_val)
                    elif mode == "set":
                        want_b = int(num_val) - base_m
                    else:
                        want_b = (int(num_val) - base_m) if cur_total < int(num_val) else cur_b
                    nv = _apply_scalar("移動#2", want_b)
                    if nv != cur_b:
                        changes["移動#2"] = nv
                else:
                    cur_v = int(row.values.get(move_field, 0))
                    if mode == "delta":
                        raw_nv = cur_v + int(num_val)
                    elif mode == "set":
                        raw_nv = int(num_val)
                    else:
                        raw_nv = max(cur_v, int(num_val))
                    nv = _apply_scalar(move_field, raw_nv)
                    if nv != cur_v:
                        changes[move_field] = nv
            elif op_type == "sex":
                cur_v = int(row.values.get("性別", 0))
                if sex_val != cur_v:
                    changes["性別"] = sex_val
            elif op_type == "weapon":
                if mode == "clear_cc":
                    for _i, jp, _zh, _c in WEAPON_APTITUDE_FIELDS:
                        k2 = f"{jp}#2"
                        if int(row.values.get(k2, 0)) != 0:
                            changes[k2] = 0
                    for sf in SHARED_CHOICE_FIELDS:
                        if int(row.values.get(sf, SHARED_CHOICE_NONE)) != SHARED_CHOICE_NONE:
                            changes[sf] = SHARED_CHOICE_NONE
                elif mode == "unlock":
                    for jp in wp_fields:
                        if int(row.values.get(jp, -1)) < 0:
                            changes[jp] = 0
                else:
                    for jp in wp_fields:
                        nv = _apply_scalar(jp, wp_set_val, bounds_override=WEAPON_BONUS_BOUNDS)
                        if int(row.values.get(jp, -1)) != nv:
                            changes[jp] = nv
            elif op_type == "skill":
                cur_list = list(row.values.get(sk_field, []) or [])
                if mode == "add":
                    if sid not in cur_list:
                        changes[sk_field] = cur_list + [sid]
                elif mode == "remove":
                    nxt = [x for x in cur_list if x != sid]
                    if nxt != cur_list:
                        changes[sk_field] = nxt
                else:
                    if old_sid != sid and old_sid in cur_list:
                        already_has_new = sid in cur_list
                        nxt: list[str] = []
                        inserted_new = False
                        for x in cur_list:
                            if x == old_sid:
                                if not already_has_new and not inserted_new:
                                    nxt.append(sid)
                                    inserted_new = True
                            else:
                                nxt.append(x)
                        if nxt != cur_list:
                            changes[sk_field] = nxt
            elif op_type == "cc_cond":
                if mode in ("clear_req", "clear_both") and (row.values.get("CC必要条件") or []):
                    changes["CC必要条件"] = []
                if mode in ("clear_hid", "clear_both") and (row.values.get("CC秘匿条件") or []):
                    changes["CC秘匿条件"] = []
                if mode == "remove_token":
                    for cf in ("CC必要条件", "CC秘匿条件"):
                        cur_grps = [list(g) for g in (row.values.get(cf) or [])]
                        nxt_grps = [[t for t in g if t != cond_token] for g in cur_grps]
                        nxt_grps = [g for g in nxt_grps if g]
                        if nxt_grps != cur_grps:
                            changes[cf] = nxt_grps
            elif op_type == "cc_item":
                cur_v = str(row.values.get("CC必要アイテム", "") or "")
                want_v = "" if mode == "clear" else cc_iid
                if want_v != cur_v:
                    changes["CC必要アイテム"] = want_v
            elif op_type == "cc_banned":
                cur_list = list(row.values.get("CC禁止キャラ", []) or [])
                if mode == "clear":
                    if cur_list:
                        changes["CC禁止キャラ"] = []
                else:
                    nxt = [p for p in cur_list if p != ban_pid]
                    if nxt != cur_list:
                        changes["CC禁止キャラ"] = nxt

            if not changes:
                continue
            # Validate coerced values atomically before applying anything
            _r, coerced = self._coerce_field_changes(jid, changes)
            staged.append((jid, row, coerced))
            changed_fields += len(coerced)
            if len(sample_diffs) < 20:
                items_str = ", ".join(
                    f"{FIELD_LABELS_ZH.get(k, k)} {row.values.get(k)!r}→{v!r}"
                    for k, v in list(coerced.items())[:3]
                )
                more = f" 等{len(coerced)}项" if len(coerced) > 3 else ""
                sample_diffs.append(f"{self.job_name(jid)} ({jid}): {items_str}{more}")

        if not dry_run and staged:
            for _jid, row, coerced in staged:
                for uname, val in coerced.items():
                    row.values[uname] = copy.deepcopy(val)
            self._prune_orphan_created_labels()
            self._edit_seq += 1
            self._recompute_dirty_flags()

        return {
            "target_count": len(targets),
            "changed_jobs": len(staged),
            "changed_fields": changed_fields,
            "clamped_count": clamped_count,
            "changed_jids": [jid for jid, _r, _c in staged],
            "sample_diffs": sample_diffs,
        }

    def _revert_job_labels(
        self,
        jid: str,
        target_row: gb.Row,
        target_state: dict[str, Any],
        *,
        revert_shared_text: bool = False,
    ) -> bool:
        """Safely restore MSBT labels for `jid` (including exact arg tags/raw blobs) without clobbering other jobs."""
        changed = False
        if self.cur_msg_doc is None:
            return False
        if self._prune_orphan_created_labels():
            changed = True
        cur_state = self._cur_msg_state()
        for field in ("名前", "ヘルプ"):
            lbl = str(target_row.values.get(field, "") or "")
            if not lbl or lbl not in target_state["texts"]:
                continue
            editors = self._edited_msg_labels.get(lbl, set())
            jid_edited = jid in editors
            other_editors = editors - {jid}
            other_users = [k for k in self.find_shared_text_users(lbl, field) if k != jid]
            # Never clobber a shared label actively edited by another job (unless caller explicitly requested it)
            if other_editors and not revert_shared_text:
                editors.discard(jid)
                continue
            # If another job shares this label and `jid` never edited it, preserve its text unless explicit
            if other_users and not jid_edited and not revert_shared_text:
                continue
            if _msg_entry_sig(cur_state, lbl) != _msg_entry_sig(target_state, lbl):
                raw_blob = target_state["raw_blobs"].get(lbl)
                if raw_blob is not None:
                    self.cur_msg_doc._set_blob(lbl, raw_blob)
                elif lbl in target_state["arg_segments"]:
                    self.cur_msg_doc.set_segments(lbl, target_state["arg_segments"][lbl])
                else:
                    self.cur_msg_doc.set_text(
                        lbl,
                        target_state["texts"][lbl],
                        encode_args=(lbl in target_state["arg_labels"]),
                    )
                changed = True
            editors.discard(jid)
            if not editors:
                self._edited_msg_labels.pop(lbl, None)
        return changed

    def _ensure_support_group_for_restore(self, target_sup: str, source_bf: gb.BinFile, source_label: str) -> bool:
        """Ensure `target_sup` exists in `cur_job`'s 支援効果 table before restoring a job's binding.

        If the group was deleted in this session but exists in `source_bf`, restore it automatically
        and reindex groups so undo/restore never leaves a dangling `支援効果` reference.
        """
        if not target_sup:
            return False
        if self._find_support_group(self.cur_job, target_sup) is not None:
            return False
        src_g = self._find_support_group(source_bf, target_sup)
        st = self.support_table()
        if src_g is not None and st is not None:
            st.groups.append(copy.deepcopy(src_g))
            self._reindex_support_groups(st)
            return True
        raise ValueError(
            f"无法恢复支援效果引用「{target_sup}」：当前 支援効果 表与{source_label}中均不存在该分组。"
        )

    def undo_job(self, jid: str, *, revert_shared_text: bool = False) -> bool:
        """Revert `jid` back to the active Mod baseline without clobbering other jobs' MSBT edits."""
        row = self.find_job_row(jid)
        base_r = self._base_job_map.get(jid)
        if row is None or base_r is None:
            return False
        changed = False
        old_cur_labels = {str(row.values.get(f, "") or "") for f in ("名前", "ヘルプ")}
        if self._row_changed_fields(base_r, row):
            base_sup = str(base_r.values.get("支援効果", "") or "")
            if self._ensure_support_group_for_restore(base_sup, self.base_job, "底稿"):
                changed = True
            row.values = copy.deepcopy(base_r.values)
            changed = True
        for lbl in old_cur_labels:
            if lbl in self._edited_msg_labels and lbl not in {str(base_r.values.get(f, "") or "") for f in ("名前", "ヘルプ")}:
                self._edited_msg_labels[lbl].discard(jid)
                if not self._edited_msg_labels[lbl]:
                    self._edited_msg_labels.pop(lbl, None)
        if self._revert_job_labels(jid, base_r, self._base_msg_state, revert_shared_text=revert_shared_text):
            changed = True
        if changed:
            self._edit_seq += 1
            self._recompute_dirty_flags()
        return changed

    def restore_job_vanilla(self, jid: str, *, revert_shared_text: bool = False) -> bool:
        """Restore `jid` back to vanilla `Job.bin` & vanilla `Job.msbt.zst`, pruning orphaned labels."""
        row = self.find_job_row(jid)
        van_r = self._van_job_map.get(jid)
        if row is None or van_r is None:
            return False
        changed = False
        old_cur_labels = {str(row.values.get(f, "") or "") for f in ("名前", "ヘルプ")}
        if self._row_changed_fields(van_r, row):
            van_sup = str(van_r.values.get("支援効果", "") or "")
            if self._ensure_support_group_for_restore(van_sup, self.van_job, "原版"):
                changed = True
            row.values = copy.deepcopy(van_r.values)
            changed = True
        for lbl in old_cur_labels:
            if lbl in self._edited_msg_labels and lbl not in {str(van_r.values.get(f, "") or "") for f in ("名前", "ヘルプ")}:
                self._edited_msg_labels[lbl].discard(jid)
                if not self._edited_msg_labels[lbl]:
                    self._edited_msg_labels.pop(lbl, None)
        if self._revert_job_labels(jid, van_r, self._van_msg_state, revert_shared_text=revert_shared_text):
            changed = True
        if changed:
            self._edit_seq += 1
            self._recompute_dirty_flags()
        return changed

    def restore_field_vanilla(self, jid: str, uname: str) -> bool:
        row = self.find_job_row(jid)
        van_r = self._van_job_map.get(jid)
        if row is None or van_r is None or uname not in van_r.values:
            return False
        if _norm_val(row.values.get(uname)) == _norm_val(van_r.values.get(uname)):
            return False
        if uname == "支援効果":
            self._ensure_support_group_for_restore(str(van_r.values.get("支援効果", "") or ""), self.van_job, "原版")
        row.values[uname] = copy.deepcopy(van_r.values[uname])
        self._prune_orphan_created_labels()
        self._edit_seq += 1
        self._recompute_dirty_flags()
        return True

    def field_comparison(self, jid: str) -> list[dict[str, Any]]:
        row = self.find_job_row(jid)
        if row is None:
            return []
        van_r = self._van_job_map.get(jid)
        base_r = self._base_job_map.get(jid)
        out: list[dict[str, Any]] = []
        for fdef in self.jobs_table().fields:
            u = fdef.unique_name
            vv = van_r.values.get(u) if van_r else None
            bv = base_r.values.get(u) if base_r else None
            cv = row.values.get(u)
            out.append({
                "unique_name": u,
                "orig_name": fdef.name,
                "zh_label": FIELD_LABELS_ZH.get(u, u),
                "ftype": fdef.ftype,
                "inferred": u in INFERRED_FIELDS,
                "van_val": vv,
                "mod_val": bv,
                "cur_val": cv,
                "changed_from_van": van_r is not None and _norm_val(vv) != _norm_val(cv),
                "changed_from_mod": base_r is not None and _norm_val(bv) != _norm_val(cv),
            })
        return out

    # ------------------------------------------------------------------
    # Companion lookups & cached reverse-reference index (P3-7)
    # ------------------------------------------------------------------
    def _ensure_fallback_skills(self) -> dict[str, tuple[str, str]]:
        if self._fallback_skills is None:
            self._fallback_skills = msb.load_fallback_skills_map(
                self.van_gd, self.mod_gd, self.mod_data_root, self.van_base_root, HERE
            )
        return self._fallback_skills

    def _ensure_fallback_items(self) -> dict[str, tuple[str, str, str, str]]:
        if self._fallback_items is None:
            import item_config as ic
            self._fallback_items = msb.load_fallback_items_map(
                self.van_gd, self.mod_gd, ic.classify_item, self.mod_data_root, self.van_base_root, HERE
            )
        return self._fallback_items

    def _ensure_fallback_persons(self) -> dict[str, str]:
        if self._fallback_persons is None:
            self._fallback_persons = msb.load_fallback_persons_map(
                self.van_gd, self.mod_gd, self.mod_data_root, self.van_base_root, HERE
            )
        return self._fallback_persons

    def _item_skill_companion_rev(self) -> Any:
        if self._item_skill_session is None:
            return ("disk", str(self.mod_gd or self.van_gd))
        return (
            "live",
            id(self._item_skill_session),
            int(getattr(self._item_skill_session, "_session_rev", 0)),
            int(getattr(self._item_skill_session, "_edit_seq", 0)),
        )

    def _ensure_skill_lookup_cache(self) -> None:
        rev = self._item_skill_companion_rev()
        if self._skill_lookup_cache_key == rev:
            return
        self._skill_name_cache = {}
        self._skill_help_cache = {}
        self._skill_row_by_sid = {}
        if self._item_skill_session is not None:
            st = self._item_skill_session.skill_table()
            if st is not None:
                self._skill_row_by_sid = {r.key: r for r in st.rows if r.key}
        self._skill_lookup_cache_key = rev

    def skill_name(self, sid: str) -> str:
        if not sid:
            return ""
        if self._item_skill_session is not None:
            self._ensure_skill_lookup_cache()
            cached = self._skill_name_cache.get(sid)
            if cached is not None:
                return cached
            val = str(self._item_skill_session.skill_name(sid))
            self._skill_name_cache[sid] = val
            return val
        return self._ensure_fallback_skills().get(sid, (sid.removeprefix("SID_"), ""))[0]

    def skill_help(self, sid: str) -> str:
        if not sid:
            return ""
        if self._item_skill_session is not None:
            self._ensure_skill_lookup_cache()
            if sid in self._skill_help_cache:
                return self._skill_help_cache[sid]
            srow = self._skill_row_by_sid.get(sid)
            if srow is not None and hasattr(self._item_skill_session, "skill_help_preview"):
                val = str(self._item_skill_session.skill_help_preview(srow) or "")
                self._skill_help_cache[sid] = val
                return val
            if hasattr(self._item_skill_session, "describe_skill"):
                desc = self._item_skill_session.describe_skill(sid)
                if isinstance(desc, dict) and "summary" in desc:
                    val = str(desc["summary"] or "")
                    self._skill_help_cache[sid] = val
                    return val
            val = self._ensure_fallback_skills().get(sid, ("", ""))[1]
            self._skill_help_cache[sid] = val
            return val
        return self._ensure_fallback_skills().get(sid, ("", ""))[1]

    def skill_picker_entries(self) -> list[tuple[str, str, str]]:
        if self._item_skill_session is not None and hasattr(self._item_skill_session, "all_skills"):
            return list(self._item_skill_session.all_skills)
        return [(sid, nm, hp) for sid, (nm, hp) in self._ensure_fallback_skills().items()]

    def item_name(self, iid: str) -> str:
        if not iid:
            return ""
        if self._item_skill_session is not None:
            return str(self._item_skill_session.item_name(iid))
        entry = self._ensure_fallback_items().get(iid)
        return entry[0] if entry is not None else iid.removeprefix("IID_")

    def item_help(self, iid: str) -> str:
        if not iid:
            return ""
        if self._item_skill_session is not None:
            irow = self._item_skill_session.find_item_row(iid)
            if irow is not None and hasattr(self._item_skill_session, "item_help_preview"):
                return str(self._item_skill_session.item_help_preview(irow) or "")
        entry = self._ensure_fallback_items().get(iid)
        return entry[1] if entry is not None else ""

    def item_picker_entries(self) -> list[tuple[str, str, str, str]]:
        if self._item_skill_session is not None and hasattr(self._item_skill_session, "item_picker_entries"):
            return list(self._item_skill_session.item_picker_entries())
        return [
            (iid, nm, fg, kl)
            for iid, (nm, _hp, fg, kl) in self._ensure_fallback_items().items()
            if iid and not iid.startswith(">") and iid != "IID_無し"
        ]

    def person_name(self, pid: str) -> str:
        if not pid:
            return ""
        if self._person_session is not None:
            return str(self._person_session.person_name(pid))
        return self._ensure_fallback_persons().get(pid, pid.removeprefix("PID_"))

    def person_picker_entries(self) -> list[tuple[str, str]]:
        if self._person_session is not None:
            tbl = self._person_session.person_table()
            return [(r.key, self._person_session.person_name(r.key)) for r in tbl.rows if r.key]
        return list(self._ensure_fallback_persons().items())

    def cc_condition_label(self, token: str) -> str:
        tok = str(token or "").strip()
        if not tok:
            return ""
        if tok in _CC_STATIC_LABELS:
            return _CC_STATIC_LABELS[tok]
        if tok.startswith("!") and tok[1:]:
            inner = self.cc_condition_label(tok[1:])
            return f"非{inner}" if inner != tok[1:] else tok
        prefix = "共有_兵種解放_"
        if tok.startswith(prefix):
            suffix = tok[len(prefix):]
            jid = f"JID_{suffix}"
            if self.find_job_row(jid) is not None:
                return f"兵种解放：{self.job_name(jid)}"
            return f"兵种解放：{suffix}"
        return tok

    def cc_condition_display(self, token: str) -> str:
        tok = str(token or "").strip()
        if not tok:
            return ""
        zh = self.cc_condition_label(tok)
        return f"{zh} ({tok})" if zh and zh != tok else tok

    def cc_condition_options(self, field: str) -> list[tuple[str, str, str]]:
        """Return ordered `(token, zh_label, category)` options for CC condition dropdowns."""
        by_cat: dict[str, list[str]] = {
            "兵种解放": [],
            "路线篇目": [k for k, _ in CC_ROUTE_CONDITIONS],
            "章节进度": [k for k, _ in CC_PROGRESS_CONDITIONS],
            "其他标记": [],
        }
        seen: set[str] = set(by_cat["路线篇目"]) | set(by_cat["章节进度"])

        def _collect_from(bf: gb.BinFile | None) -> None:
            if bf is None or not bf.tables:
                return
            for r in bf.tables[0].rows:
                for cf in ("CC必要条件", "CC秘匿条件"):
                    for grp in (r.values.get(cf) or []):
                        for raw_tok in grp:
                            tok = str(raw_tok or "").strip()
                            if not tok or tok in seen:
                                continue
                            seen.add(tok)
                            if tok.startswith("共有_兵種解放_"):
                                by_cat["兵种解放"].append(tok)
                            elif tok.endswith("篇"):
                                by_cat["路线篇目"].append(tok)
                            elif "部" in tok:
                                by_cat["章节进度"].append(tok)
                            else:
                                by_cat["其他标记"].append(tok)

        _collect_from(self.van_job)
        _collect_from(self.cur_job)
        by_cat["兵种解放"].sort(key=lambda t: (self.cc_condition_label(t), t))
        by_cat["其他标记"].sort()

        order = (
            ("兵种解放", "章节进度", "路线篇目", "其他标记")
            if field == "CC必要条件"
            else ("路线篇目", "章节进度", "兵种解放", "其他标记")
        )
        out: list[tuple[str, str, str]] = []
        for cat in order:
            for tok in by_cat[cat]:
                out.append((tok, self.cc_condition_label(tok), cat))
        return out

    def _person_companion_rev(self) -> Any:
        if self._person_session is None:
            return ("disk", str(self.mod_gd or self.van_gd))
        return (
            "live",
            id(self._person_session),
            int(getattr(self._person_session, "_session_rev", 0)),
            int(getattr(self._person_session, "_edit_seq", 0)),
        )

    def _get_cached_bin(self, rel_name: str, person_slot: str | None = None) -> gb.BinFile | None:
        if person_slot and self._person_session is not None:
            bf = self._person_session.cur_bins.get(person_slot)
            if bf is not None:
                return bf
        if rel_name in self._companion_bin_cache:
            return self._companion_bin_cache[rel_name]
        path = (self.mod_gd / rel_name) if (self.mod_gd and (self.mod_gd / rel_name).is_file()) else (self.van_gd / rel_name)
        bf = gb.read_bin(path) if path.is_file() else None
        self._companion_bin_cache[rel_name] = bf
        return bf

    def _ensure_char_links_index(self) -> dict[str, dict[str, list[tuple[str, str]]]]:
        rev = self._person_companion_rev()
        if self._char_links_cache_key == rev:
            return self._char_links_index

        index: dict[str, dict[str, list[tuple[str, str]]]] = {}

        def _bucket(j: str) -> dict[str, list[tuple[str, str]]]:
            b = index.get(j)
            if b is None:
                b = {
                    "default_job": [],
                    "pre_default": [],
                    "post_default": [],
                    "growth_list": [],
                    "auto_growth_judge": [],
                }
                index[j] = b
            return b

        pbf = self._get_cached_bin("Person.bin", person_slot="person")
        glid_to_pids: dict[str, list[str]] = {}
        if pbf is not None:
            pt = pbf.table("個人")
            if pt is not None:
                for pr in pt.rows:
                    if not pr.key:
                        continue
                    pnm = self.person_name(pr.key)
                    j0 = str(pr.values.get("兵種", "") or "")
                    if j0:
                        _bucket(j0)["default_job"].append((pr.key, pnm))
                    for jpre in (pr.values.get("前期デフォルト兵種", []) or []):
                        if jpre:
                            _bucket(str(jpre))["pre_default"].append((pr.key, pnm))
                    for jpost in (pr.values.get("後期デフォルト兵種", []) or []):
                        if jpost:
                            _bucket(str(jpost))["post_default"].append((pr.key, pnm))
                    glid = str(pr.values.get("成長リスト", "") or "")
                    if glid:
                        glid_to_pids.setdefault(glid, []).append(pr.key)

        gbf = self._get_cached_bin("Growth.bin", person_slot="growth")
        known_jids = {r.key for r in self.jobs_table().rows if r.key}
        tok_to_jid = {j.removeprefix("JID_"): j for j in known_jids}
        if gbf is not None:
            gl = gbf.table("成長リスト")
            if gl is not None:
                for grp in gl.groups:
                    matched_jids: set[str] = set()
                    for gr in grp.rows:
                        for v in gr.values.values():
                            if isinstance(v, str) and v:
                                if v in known_jids:
                                    matched_jids.add(v)
                                elif v in tok_to_jid:
                                    matched_jids.add(tok_to_jid[v])
                    if matched_jids:
                        pids = glid_to_pids.get(grp.name, [])
                        label = ", ".join(self.person_name(p) for p in pids[:3]) or grp.name
                        for mj in matched_jids:
                            _bucket(mj)["growth_list"].append((grp.name, label))
            ag = gbf.table("自動成長兵種判定")
            if ag is not None:
                for ar in ag.rows:
                    aj = str(ar.values.get("兵種", "") or "")
                    if aj:
                        lim = str(ar.values.get("限定対象", "") or "")
                        _bucket(aj)["auto_growth_judge"].append(
                            (ar.key or aj, self.person_name(lim) if lim else "通用")
                        )

        self._char_links_index = index
        self._char_links_cache_key = rev
        return index

    def _ensure_static_refs_index(self) -> dict[str, list[dict[str, str]]]:
        rev = self._person_companion_rev()
        if self._static_refs_cache_key == rev:
            return self._static_refs_by_token

        by_tok: dict[str, list[dict[str, str]]] = {}

        def _collect_tokens(val: Any, out: set[str], *, allow_aid: bool) -> None:
            if isinstance(val, str):
                if val.startswith("JID_") or (allow_aid and val.startswith("AID_")):
                    out.add(val)
            elif isinstance(val, list):
                for x in val:
                    _collect_tokens(x, out, allow_aid=allow_aid)

        scan_specs: tuple[tuple[str, str | None, bool], ...] = (
            ("JobIntro.bin", None, False),
            ("Costume.bin", "costume", False),
            ("Facility.bin", None, False),
            ("FacilityScene.bin", None, False),
            ("Replacement.bin", None, False),
            ("AssetTable.bin", "asset", True),
        )
        for fname, pslot, allow_aid in scan_specs:
            bf = self._get_cached_bin(fname, person_slot=pslot)
            if bf is None:
                continue
            for tbl in bf.tables:
                if tbl.kind == 1:
                    for idx, r in enumerate(tbl.rows):
                        seen_in_row: set[str] = set()
                        for k, v in r.values.items():
                            toks: set[str] = set()
                            _collect_tokens(v, toks, allow_aid=allow_aid)
                            for tok in toks:
                                if tok in seen_in_row:
                                    continue
                                seen_in_row.add(tok)
                                by_tok.setdefault(tok, []).append({
                                    "file": fname,
                                    "table": tbl.name,
                                    "key": r.key or f"#{idx}",
                                    "field": k,
                                    "detail": str(v)[:80],
                                    "target_mode": "browse",
                                })
                else:
                    for g in tbl.groups:
                        for idx, r in enumerate(g.rows):
                            seen_in_row = set()
                            for k, v in r.values.items():
                                toks = set()
                                _collect_tokens(v, toks, allow_aid=False)
                                for tok in toks:
                                    if tok in seen_in_row:
                                        continue
                                    seen_in_row.add(tok)
                                    by_tok.setdefault(tok, []).append({
                                        "file": fname,
                                        "table": f"{tbl.name}/{g.name}",
                                        "key": r.key or f"#{idx}",
                                        "field": k,
                                        "detail": str(v)[:80],
                                        "target_mode": "browse",
                                    })

        self._static_refs_by_token = by_tok
        self._static_refs_cache_key = rev
        return by_tok

    def find_job_character_links(self, jid: str) -> dict[str, list[tuple[str, str]]]:
        """O(1) cached lookup of character/growth links for `jid` plus live `CC禁止キャラ`."""
        row = self.find_job_row(jid)
        banned_pids = list(row.values.get("CC禁止キャラ", []) or []) if row else []
        idx_map = self._ensure_char_links_index()
        entry = idx_map.get(jid)
        return {
            "default_job": list(entry["default_job"]) if entry else [],
            "pre_default": list(entry["pre_default"]) if entry else [],
            "post_default": list(entry["post_default"]) if entry else [],
            "banned": [(pid, self.person_name(pid)) for pid in banned_pids],
            "growth_list": list(entry["growth_list"]) if entry else [],
            "auto_growth_judge": list(entry["auto_growth_judge"]) if entry else [],
        }

    def find_job_references(
        self,
        jid: str,
        *,
        char_links: dict[str, list[tuple[str, str]]] | None = None,
    ) -> list[dict[str, str]]:
        """Fast indexed lookup of cross-file references to `jid` (and its `アセットフラグ`)."""
        hits: list[dict[str, str]] = []
        row = self.find_job_row(jid)
        aid = str(row.values.get("アセットフラグ", "") or "") if row else ""
        # 1. Intra-table Job.bin refs
        for r in self.jobs_table().rows:
            for rf in REF_FIELDS:
                if str(r.values.get(rf, "") or "") == jid:
                    hits.append({
                        "file": "Job.bin",
                        "table": "兵種",
                        "key": r.key,
                        "field": rf,
                        "detail": f"{self.job_name(r.key)} ({r.key})",
                        "target_mode": "job_edit",
                    })
        # 2. Person.bin & Growth.bin (reuse provided char_links if already fetched)
        links = char_links if char_links is not None else self.find_job_character_links(jid)
        for cat_lbl, key_name in (
            ("默认兵种", "default_job"),
            ("前期默认兵种", "pre_default"),
            ("後期默认兵种", "post_default"),
        ):
            for pid, pnm in links[key_name]:
                hits.append({
                    "file": "Person.bin",
                    "table": "個人",
                    "key": pid,
                    "field": cat_lbl,
                    "detail": f"{pnm} ({pid})",
                    "target_mode": "person_edit",
                })
        for glid, lbl in links["growth_list"]:
            hits.append({
                "file": "Growth.bin",
                "table": "成長リスト",
                "key": glid,
                "field": "成长表",
                "detail": lbl,
                "target_mode": "person_edit",
            })
        for key, lbl in links["auto_growth_judge"]:
            hits.append({
                "file": "Growth.bin",
                "table": "自動成長兵種判定",
                "key": key,
                "field": "兵種",
                "detail": lbl,
                "target_mode": "browse",
            })
        # 3. Cached static cross-file index (strictly require AID_ prefix for asset-flag lookup)
        static_idx = self._ensure_static_refs_index()
        hits.extend(static_idx.get(jid, ()))
        if aid and aid.startswith("AID_") and aid != jid:
            hits.extend(static_idx.get(aid, ()))
        return hits

    # ------------------------------------------------------------------
    # Appearance & resource inspection (AssetTable / AnimSet / Costume)
    # ------------------------------------------------------------------
    @staticmethod
    def _flatten_cond_tokens(cond_val: Any) -> set[str]:
        out: set[str] = set()
        if isinstance(cond_val, list):
            for item in cond_val:
                if isinstance(item, list):
                    for tok in item:
                        if isinstance(tok, str) and tok:
                            out.add(tok)
                elif isinstance(item, str) and item:
                    out.add(item)
        elif isinstance(cond_val, str) and cond_val:
            out.add(cond_val)
        return out

    @staticmethod
    def _format_asset_cond(cond_val: Any, *, max_groups: int = 3) -> str:
        if not isinstance(cond_val, list) or not cond_val:
            return str(cond_val or "")
        parts: list[str] = []
        for grp in cond_val[:max_groups]:
            if isinstance(grp, list):
                parts.append(" + ".join(str(x) for x in grp if x))
            elif grp:
                parts.append(str(grp))
        extra = len(cond_val) - max_groups
        text = " | ".join(p for p in parts if p)
        if extra > 0:
            text += f"  (+{extra} 组)"
        return text

    def _ensure_appearance_index(self) -> dict[str, Any]:
        rev = self._person_companion_rev()
        if self._appearance_index_cache_key == rev and self._appearance_index is not None:
            return self._appearance_index

        # 1. AssetTable.bin :: アセットテーブル & アセット情報 (separate JID_ and AID_ indices)
        asset_by_jid: dict[str, list[dict[str, Any]]] = {}
        asset_by_aid: dict[str, list[dict[str, Any]]] = {}
        asset_info_keys: set[str] = set()
        at_bf = self._get_cached_bin("AssetTable.bin", person_slot="asset")
        if at_bf is not None:
            t_at = at_bf.table("アセットテーブル")
            if t_at is not None:
                for idx, r in enumerate(t_at.rows):
                    cond_val = r.values.get("条件")
                    toks = self._flatten_cond_tokens(cond_val)
                    jid_toks = [t for t in toks if t.startswith("JID_")]
                    aid_toks = [t for t in toks if t.startswith("AID_")]
                    if not jid_toks and not aid_toks:
                        continue
                    body = str(r.values.get("体モデル", "") or "")
                    phys = r.values.get("体格", 0)
                    head = str(r.values.get("頭モデル", "") or "")
                    hair = str(r.values.get("髪モデル", "") or "")
                    horse = str(r.values.get("馬モデル", "") or "")
                    h_eq = [
                        str(r.values.get(f, "") or "")
                        for f in ("馬衣装1", "馬衣装2")
                        if r.values.get(f)
                    ]
                    anims = [str(a) for a in (r.values.get("アニメ") or []) if a]
                    extras: list[str] = []
                    if head:
                        extras.append(f"头:{head}")
                    if hair:
                        extras.append(f"发:{hair}")
                    for lbl_e, fname_e in (
                        ("右", "右手"),
                        ("左", "左手"),
                        ("魔", "魔法"),
                        ("饰", "アクセサリ"),
                        ("音", "足音"),
                        ("材", "鎧(服)材質"),
                    ):
                        ev = r.values.get(fname_e)
                        if isinstance(ev, list):
                            ev_s = ",".join(str(x) for x in ev if x)
                        else:
                            ev_s = str(ev or "")
                        if ev_s:
                            extras.append(f"{lbl_e}:{ev_s}")
                    entry = {
                        "row_index": idx,
                        "cond_summary": self._format_asset_cond(cond_val),
                        "body_model": body,
                        "physique": int(phys) if isinstance(phys, int) else 0,
                        "horse_model": horse,
                        "horse_equip": " / ".join(h_eq),
                        "anims": anims,
                        "extra_summary": " · ".join(extras),
                    }
                    for tok in jid_toks:
                        asset_by_jid.setdefault(tok, []).append(entry)
                    for tok in aid_toks:
                        asset_by_aid.setdefault(tok, []).append(entry)
            t_ai = at_bf.table("アセット情報")
            if t_ai is not None:
                asset_info_keys = {r.key for r in t_ai.rows if r.key}

        # 2. AnimSet.bin :: AnimSet(バトル用)
        anim_rows: list[dict[str, Any]] = []
        anim_by_ab_pfx: dict[str, list[int]] = {}
        anim_by_jtok: dict[str, list[int]] = {}
        anim_bf = self._get_cached_bin("AnimSet.bin")
        if anim_bf is not None:
            t_ab = anim_bf.table("AnimSet(バトル用)")
            if t_ab is not None:
                _ab_re = re.compile(r"^(AB_[0-9A-Za-z]+)")
                _anim_pfx_re = re.compile(r"^(?:上級汎用|汎用|骨格大デフォルト|骨格大|デフォルト|ダンジョン)?(?:男|女)?")
                _anim_boundary_chars = set("男女素剣槍斧弓格黒白特短魔（(デ物騎歩重飛竜天戦下")
                known_jtoks = sorted(
                    {
                        r.key.removeprefix("JID_")
                        for r in self.jobs_table().rows
                        if r.key and r.key != "JID_無し" and len(r.key.removeprefix("JID_")) >= 2
                    },
                    key=len,
                    reverse=True,
                )
                key_motion_fields = ("IdleStart", "Attack1", "Special1", "WinNStart")
                for idx, r in enumerate(t_ab.rows):
                    nm = str(r.values.get("兵種名", "") or "")
                    if not nm:
                        continue
                    pfxs: set[str] = set()
                    non_empty = 0
                    explicit_clips: list[str] = []
                    for k, v in r.values.items():
                        if k == "兵種名" or not isinstance(v, str) or not v:
                            continue
                        non_empty += 1
                        m = _ab_re.match(v)
                        if m:
                            pfxs.add(m.group(1))
                        if k in key_motion_fields and v != "&" and not v.startswith("&"):
                            explicit_clips.append(f"{k}={v}")
                    if not explicit_clips:
                        for k, v in r.values.items():
                            if k != "兵種名" and isinstance(v, str) and v and not v.startswith("&"):
                                explicit_clips.append(f"{k}={v}")
                                if len(explicit_clips) >= 3:
                                    break
                    rec_idx = len(anim_rows)
                    anim_rows.append({
                        "row_index": idx,
                        "name": nm,
                        "slots": non_empty,
                        "ab_prefixes": sorted(pfxs),
                        "sample_motions": ", ".join(explicit_clips[:3]) or "(& 继承默认动作)",
                    })
                    for pfx in pfxs:
                        anim_by_ab_pfx.setdefault(pfx, []).append(rec_idx)
                    # Assign to at most one longest matching job token on strict token boundary
                    stripped = _anim_pfx_re.sub("", nm, count=1)
                    for jt in known_jtoks:
                        rest: str | None = None
                        if nm.startswith(jt):
                            rest = nm[len(jt):]
                        elif stripped.startswith(jt):
                            rest = stripped[len(jt):]
                        if rest is not None and (not rest or rest[0] in _anim_boundary_chars):
                            anim_by_jtok.setdefault(jt, []).append(rec_idx)
                            break

        # 3. Costume.bin :: 衣装制限
        costume_by_jid: dict[str, list[dict[str, Any]]] = {}
        costume_by_sid: dict[str, list[dict[str, Any]]] = {}
        cos_bf = self._get_cached_bin("Costume.bin", person_slot="costume")
        if cos_bf is not None:
            t_cos = cos_bf.table("衣装制限")
            if t_cos is not None:
                for idx, r in enumerate(t_cos.rows):
                    pid = str(r.values.get("禁止キャラ", "") or "")
                    cjid = str(r.values.get("禁止兵種", "") or "")
                    csid = str(r.values.get("禁止スキル", "") or "")
                    conds = [str(c) for c in (r.values.get("禁止条件") or []) if c]
                    rec = {
                        "row_index": idx,
                        "pid": pid,
                        "jid": cjid,
                        "sid": csid,
                        "conds": conds,
                    }
                    if cjid:
                        costume_by_jid.setdefault(cjid, []).append(rec)
                    if csid:
                        costume_by_sid.setdefault(csid, []).append(rec)

        self._appearance_index = {
            "has_asset_bin": at_bf is not None,
            "has_anim_bin": anim_bf is not None,
            "has_costume_bin": cos_bf is not None,
            "asset_by_jid": asset_by_jid,
            "asset_by_aid": asset_by_aid,
            "asset_info_keys": asset_info_keys,
            "anim_rows": anim_rows,
            "anim_by_ab_pfx": anim_by_ab_pfx,
            "anim_by_jtok": anim_by_jtok,
            "costume_by_jid": costume_by_jid,
            "costume_by_sid": costume_by_sid,
        }
        self._appearance_index_cache_key = rev
        return self._appearance_index

    def job_appearance_summary(
        self,
        jid: str,
        *,
        icon_name_override: str | None = None,
        asset_flag_override: str | None = None,
    ) -> dict[str, Any]:
        """Return cached appearance & resource rules for `jid` across AssetTable, AnimSet, and Costume."""
        row = self.find_job_row(jid)
        if row is None:
            raise KeyError(f"兵种不存在: {jid!r}")
        idx = self._ensure_appearance_index()
        icon_name = (
            str(icon_name_override).strip()
            if icon_name_override is not None
            else str(row.values.get("アイコン名", "") or "").strip()
        )
        asset_flag = (
            str(asset_flag_override).strip()
            if asset_flag_override is not None
            else str(row.values.get("アセットフラグ", "") or "").strip()
        )

        # 1. AssetTable rules (strictly separate JID_ vs AID_ lookup)
        by_row: dict[int, dict[str, Any]] = {}
        asset_rules: list[dict[str, Any]] = []
        jid_rule_rows: set[int] = set()
        aid_rule_rows: set[int] = set()
        aid_invalid_prefix = bool(asset_flag and not asset_flag.startswith("AID_"))
        lookup_pairs: list[tuple[str, str, dict[str, list[dict[str, Any]]], set[int]]] = [
            ("JID", jid, idx["asset_by_jid"], jid_rule_rows),
        ]
        if asset_flag and not aid_invalid_prefix:
            lookup_pairs.append(("アセットフラグ", asset_flag, idx["asset_by_aid"], aid_rule_rows))
        for via_lbl, tok, tok_map, bucket in lookup_pairs:
            if not tok:
                continue
            for entry in tok_map.get(tok, ()):
                ridx = entry["row_index"]
                bucket.add(ridx)
                if ridx in by_row:
                    if via_lbl not in by_row[ridx]["match_via"]:
                        by_row[ridx]["match_via"] += f" + {via_lbl}"
                else:
                    rec = dict(entry)
                    rec["match_via"] = via_lbl
                    by_row[ridx] = rec
                    asset_rules.append(rec)

        jid_rule_count = len(jid_rule_rows)
        aid_rule_count = len(aid_rule_rows)
        van_row = self._van_job_map.get(jid)
        van_asset_flag = str(van_row.values.get("アセットフラグ", "") or "").strip() if van_row is not None else ""
        aid_modified = bool(asset_flag != van_asset_flag)

        body_models = sorted({r["body_model"] for r in asset_rules if r["body_model"]})
        horse_models = sorted({r["horse_model"] for r in asset_rules if r["horse_model"]})
        anim_tokens = sorted({a for r in asset_rules for a in r["anims"] if a})

        # Check AssetTable :: アセット情報 hits for matched models
        ai_keys: set[str] = idx["asset_info_keys"]
        asset_info_hits: list[str] = []
        for mdl in body_models + horse_models:
            stem = re.sub(r"[^0-9A-Za-z_].*$", "", mdl).rstrip("#")
            for cand in (mdl, stem):
                if cand and cand in ai_keys and cand not in asset_info_hits:
                    asset_info_hits.append(cand)

        # 2. AnimSet(バトル用) rules: strict JID boundary match (never アイコン名), then AssetTable AB_ prefix matches
        _ab_re = re.compile(r"^(AB_[0-9A-Za-z]+)")
        jtok = jid.removeprefix("JID_")

        anim_seen: dict[int, dict[str, Any]] = {}
        anim_list: list[dict[str, Any]] = []
        for rec_i in idx["anim_by_jtok"].get(jtok, ()):
            rec = idx["anim_rows"][rec_i]
            out_r = dict(rec)
            out_r["match_via"] = "推断: 兵種名匹配"
            out_r["inferred"] = True
            anim_seen[rec["row_index"]] = out_r
            anim_list.append(out_r)

        ab_prefixes_from_at = sorted({
            m.group(1) for tok in anim_tokens if (m := _ab_re.match(tok))
        })
        anim_truncated = 0
        for pfx in ab_prefixes_from_at:
            hits_idx = idx["anim_by_ab_pfx"].get(pfx, ())
            # Avoid flooding generic AB_999MA/FA fallback rows when dozens of unrelated sets share it
            if len(hits_idx) > 25:
                anim_truncated += len(hits_idx)
                continue
            for rec_i in hits_idx:
                rec = idx["anim_rows"][rec_i]
                ridx = rec["row_index"]
                via_txt = f"推断: 动画前缀 {pfx}"
                if ridx in anim_seen:
                    if via_txt not in anim_seen[ridx]["match_via"]:
                        anim_seen[ridx]["match_via"] += f" / 动画前缀 {pfx}"
                else:
                    out_r = dict(rec)
                    out_r["match_via"] = via_txt
                    out_r["inferred"] = True
                    anim_seen[ridx] = out_r
                    anim_list.append(out_r)

        # 3. Costume.bin rules: direct 禁止兵種 + job's skills matching 禁止スキル
        job_sids: set[str] = set()
        for sf, _ in SKILL_ARRAY_FIELDS:
            job_sids.update(str(s) for s in (row.values.get(sf) or []) if s)

        costume_seen: set[int] = set()
        costume_list: list[dict[str, Any]] = []
        for rec in idx["costume_by_jid"].get(jid, ()):
            costume_seen.add(rec["row_index"])
            costume_list.append({
                **rec,
                "match_via": "禁止兵種",
                "person_label": f"{self.person_name(rec['pid'])} ({rec['pid']})" if rec["pid"] else "全角色",
                "skill_label": f"{self.skill_name(rec['sid'])} ({rec['sid']})" if rec["sid"] else "—",
                "cond_text": ", ".join(rec["conds"]) or "无条件",
            })
        for sid in sorted(job_sids):
            for rec in idx["costume_by_sid"].get(sid, ()):
                if rec["row_index"] in costume_seen:
                    continue
                costume_seen.add(rec["row_index"])
                costume_list.append({
                    **rec,
                    "match_via": f"关联技能 ({self.skill_name(sid)})",
                    "person_label": f"{self.person_name(rec['pid'])} ({rec['pid']})" if rec["pid"] else "全角色",
                    "skill_label": f"{self.skill_name(rec['sid'])} ({rec['sid']})" if rec["sid"] else "—",
                    "cond_text": ", ".join(rec["conds"]) or "无条件",
                })

        # 4. Completeness diagnostics
        dm, _exp = self.dismount_of(jid)
        partner = dm or self.mounted_of(jid)
        partner_info = (partner, self.job_name(partner)) if partner else None

        warnings: list[str] = []
        if jid != "JID_無し":
            if not icon_name:
                warnings.append("未设置图标名称 (アイコン名)")
            if not asset_flag:
                warnings.append("未设置资源标记 (アセットフラグ)")
            elif aid_invalid_prefix:
                warnings.append(f"资源标记「{asset_flag}」不符合原版 AID_ 前缀格式，未计入直接命中，实际效果待验证")
            elif aid_rule_count == 0 and aid_modified:
                warnings.append(f"资源标记「{asset_flag}」在 AssetTable.bin 中未直接命中，实际效果待验证")
            if not idx["has_asset_bin"]:
                warnings.append("未找到 AssetTable.bin，无法展示模型规则")
            elif not asset_rules:
                warnings.append("AssetTable.bin 未命中直接规则（可能继承通用或骑乘/下马形态外观）")
            if not idx["has_anim_bin"]:
                warnings.append("未找到 AnimSet.bin，无法展示战斗动作集")
            elif not anim_list and asset_rules:
                if anim_truncated:
                    warnings.append(f"该兵种使用通用动作前缀（匹配 {anim_truncated} 条通用动作集，已折叠）")
                else:
                    warnings.append("AnimSet.bin 未命中专属动作组（游戏将回退通用步兵/骑兵动作集）")

        summary_bits = [
            f"AssetTable {len(asset_rules)} 条 (JID {jid_rule_count} / 标记 {aid_rule_count})",
            f"AnimSet {len(anim_list)} 条（推断）" + (f" (+{anim_truncated} 通用折叠)" if anim_truncated else ""),
            f"Costume {len(costume_list)} 条",
        ]
        if body_models:
            summary_bits.append(f"体模型: {', '.join(body_models[:3])}{'…' if len(body_models) > 3 else ''}")
        if horse_models:
            summary_bits.append(f"坐骑模型: {', '.join(horse_models[:2])}")

        return {
            "jid": jid,
            "icon_name": icon_name,
            "asset_flag": asset_flag,
            "jid_rule_count": jid_rule_count,
            "aid_rule_count": aid_rule_count,
            "aid_modified": aid_modified,
            "asset_rules": asset_rules,
            "body_models": body_models,
            "horse_models": horse_models,
            "anim_tokens": anim_tokens,
            "asset_info_hits": asset_info_hits,
            "anim_sets": anim_list,
            "anim_truncated": anim_truncated,
            "costume_rules": costume_list,
            "partner": partner_info,
            "warnings": warnings,
            "summary_line": " · ".join(summary_bits),
        }

    # ------------------------------------------------------------------
    # Growth.bin :: 技能習得 linkage (read-only view for Tab 4)
    # ------------------------------------------------------------------
    def _ensure_skill_learn_index(self) -> dict[str, Any]:
        rev = self._person_companion_rev()
        if self._skill_learn_cache_key == rev and self._skill_learn_index is not None:
            return self._skill_learn_index

        gbf = self._get_cached_bin("Growth.bin", person_slot="growth")
        pbf = self._get_cached_bin("Person.bin", person_slot="person")
        wp_by_idx = {i: zh for i, _jp, zh, _cat in WEAPON_APTITUDE_FIELDS}

        groups_map: dict[str, list[dict[str, Any]]] = {}
        if gbf is not None:
            t_sk = gbf.table("技能習得")
            if t_sk is not None:
                for grp in t_sk.groups:
                    if not grp.name:
                        continue
                    items: list[dict[str, Any]] = []
                    for r in grp.rows:
                        sid = str(r.values.get("スキル", "") or "")
                        if not sid:
                            continue
                        lvl = int(r.values.get("レベル", 0) or 0)
                        stype = int(r.values.get("技能タイプ", 0) or 0)
                        srank = int(r.values.get("技能レベル", 0) or 0)
                        conds = [str(c) for c in (r.values.get("必要条件") or []) if c]
                        req_parts: list[str] = []
                        entry_kind = "normal"
                        if srank > 0:
                            rlbl = MASTERY_RANK_LABELS.get(srank, str(srank))
                            req_parts.append(f"{wp_by_idx.get(stype, f'类型{stype}')} {rlbl} ({srank})")
                        if lvl > 0:
                            req_parts.append(f"Lv.{lvl}")
                        if not req_parts:
                            if sid.startswith("SID_秘伝"):
                                entry_kind = "secret_book"
                                req_parts.append("秘传技能（特殊习得 · Lv0/技能0）")
                            else:
                                entry_kind = "special_unverified"
                                req_parts.append("特殊习得 / 条件未确认（Lv0/技能0）")
                        if conds:
                            req_parts.append("条件: " + ", ".join(conds))
                        items.append({
                            "group": grp.name,
                            "sid": sid,
                            "level": lvl,
                            "skill_type": stype,
                            "skill_type_zh": (
                                wp_by_idx.get(stype, f"类型 {stype}")
                                if srank > 0
                                else ("秘传技能" if entry_kind == "secret_book" else "等级 / 特殊习得")
                            ),
                            "skill_level": srank,
                            "skill_level_label": MASTERY_RANK_LABELS.get(srank, str(srank)) if srank > 0 else "—",
                            "entry_kind": entry_kind,
                            "conds": conds,
                            "req_text": " · ".join(req_parts),
                        })
                    groups_map[grp.name] = items

        pid_to_lids: dict[str, list[str]] = {}
        if pbf is not None:
            t_per = pbf.table("個人")
            if t_per is not None:
                for pr in t_per.rows:
                    if not pr.key:
                        continue
                    lids = [str(x) for x in (pr.values.get("技能習得") or []) if x]
                    if lids:
                        pid_to_lids[pr.key] = lids

        self._skill_learn_index = {
            "has_growth_bin": gbf is not None,
            "groups": groups_map,
            "pid_to_lids": pid_to_lids,
        }
        self._skill_learn_cache_key = rev
        return self._skill_learn_index

    def job_skill_learning_links(
        self,
        jid: str,
        *,
        include_char_entries: bool = True,
        include_generic_all: bool = True,
    ) -> dict[str, Any]:
        """Return `Growth.bin :: 技能習得` entries related to `jid`.

        In FEFW, `Growth.bin :: 技能習得` is structured by `LID_汎用` (weapon/class-aptitude proficiency
        unlocks indexed by `技能タイプ` 0..12) and per-character `LID_*` groups (linked via `Person.bin`).
        Separates usable proficiencies (`>= 0`), specialty bonuses (`> 0`), and CC/shared requirements.
        """
        row = self.find_job_row(jid)
        if row is None:
            raise KeyError(f"兵种不存在: {jid!r}")
        idx = self._ensure_skill_learn_index()
        groups_map: dict[str, list[dict[str, Any]]] = idx["groups"]
        pid_to_lids: dict[str, list[str]] = idx["pid_to_lids"]

        # Classify weapon/movement aptitude types: usable (>=0), specialty bonus (>0), CC req (>0), shared
        shared_types = {
            int(row.values.get(sf, SHARED_CHOICE_NONE))
            for sf in SHARED_CHOICE_FIELDS
            if int(row.values.get(sf, SHARED_CHOICE_NONE)) != SHARED_CHOICE_NONE
        }
        usable_type_ids: list[int] = []
        usable_type_names: list[str] = []
        specialty_type_ids: list[int] = []
        specialty_type_names: list[str] = []
        type_reasons: dict[int, str] = {}
        for tidx, jp, zh, _cat in WEAPON_APTITUDE_FIELDS:
            bonus_v = int(row.values.get(jp, -1))
            cc_v = int(row.values.get(f"{jp}#2", 0))
            is_shared = tidx in shared_types
            reasons: list[str] = []
            if bonus_v > 0:
                reasons.append(f"经验加成+{bonus_v}")
            elif bonus_v == 0:
                reasons.append("可用(0)")
            if cc_v > 0:
                reasons.append(f"转职要求 {MASTERY_RANK_LABELS.get(cc_v, str(cc_v))}")
            if is_shared:
                reasons.append("共享资质")
            if reasons:
                type_reasons[tidx] = " / ".join(reasons)
            if bonus_v >= 0:
                usable_type_ids.append(tidx)
                usable_type_names.append(zh)
            if bonus_v > 0 or cc_v > 0 or is_shared:
                specialty_type_ids.append(tidx)
                specialty_type_names.append(zh)

        usable_set = set(usable_type_ids)
        specialty_set = set(specialty_type_ids)

        def _enrich(item: dict[str, Any], source_label: str, *, match_reason: str = "") -> dict[str, Any]:
            sid = item["sid"]
            return {
                **item,
                "source_label": source_label,
                "match_reason": match_reason,
                "skill_name": self.skill_name(sid),
                "skill_help": self.skill_help(sid).replace("\n", " "),
            }

        generic_all_raw = groups_map.get("LID_汎用", [])
        generic_all_count = len(generic_all_raw)
        generic_matched: list[dict[str, Any]] = []
        generic_specialty: list[dict[str, Any]] = []
        generic_all: list[dict[str, Any]] = []
        for it in generic_all_raw:
            stype = it["skill_type"]
            is_usable_hit = it["skill_level"] > 0 and stype in usable_set
            is_spec_hit = it["skill_level"] > 0 and stype in specialty_set
            if is_usable_hit or is_spec_hit or include_generic_all:
                reason = type_reasons.get(stype, "") if (is_usable_hit or is_spec_hit) else ""
                src = f"通用 ({reason})" if reason else "通用资质 (LID_汎用)"
                enriched = _enrich(it, src, match_reason=reason)
                if include_generic_all:
                    generic_all.append(enriched)
                if is_usable_hit:
                    generic_matched.append(enriched)
                if is_spec_hit:
                    generic_specialty.append(enriched)

        # Linked characters via Person.bin (default / pre / post job) -> their non-generic LID_* groups
        char_links = self.find_job_character_links(jid)
        lid_users: dict[str, list[str]] = {}
        seen_pids: set[str] = set()
        for bucket in ("default_job", "pre_default", "post_default"):
            for pid, pnm in char_links.get(bucket, ()):
                if pid in seen_pids:
                    continue
                seen_pids.add(pid)
                for lid in pid_to_lids.get(pid, ()):
                    if lid in ("LID_汎用", "LID_無し"):
                        continue
                    lid_users.setdefault(lid, []).append(pnm)

        char_entries_count = sum(len(groups_map.get(lid, ())) for lid in lid_users)
        char_entries: list[dict[str, Any]] = []
        if include_char_entries:
            for lid, names in sorted(lid_users.items()):
                who = "、".join(names[:3]) + (f" 等{len(names)}人" if len(names) > 3 else "")
                src_lbl = f"{who} ({lid})"
                for it in groups_map.get(lid, ()):
                    char_entries.append(_enrich(it, src_lbl))

        if not idx["has_growth_bin"]:
            summary = "未找到 Growth.bin，无法展示技能习得联动"
        else:
            usable_txt = "、".join(usable_type_names) if usable_type_names else "无可用武器/资质"
            spec_txt = "、".join(specialty_type_names) if specialty_type_names else "无"
            summary = (
                f"可用资质: {usable_txt} · 擅长或转职要求: {spec_txt} · "
                f"通用习得 {len(generic_matched)}/{generic_all_count} 条 · "
                f"关联角色专属 {len(lid_users)} 组（{char_entries_count} 条）"
            )

        return {
            "jid": jid,
            "has_growth_bin": idx["has_growth_bin"],
            "active_type_ids": usable_type_ids,
            "active_type_names": usable_type_names,
            "usable_type_ids": usable_type_ids,
            "usable_type_names": usable_type_names,
            "specialty_type_ids": specialty_type_ids,
            "specialty_type_names": specialty_type_names,
            "type_reasons": type_reasons,
            "generic_matched": generic_matched,
            "generic_specialty": generic_specialty,
            "generic_all": generic_all,
            "generic_all_count": generic_all_count,
            "char_groups": sorted(lid_users.keys()),
            "char_entries": char_entries,
            "char_entries_count": char_entries_count,
            "summary": summary,
        }

    # ------------------------------------------------------------------
    # Target-aware validation & path protection (P1-2, P1-3)
    # ------------------------------------------------------------------
    def _live_companion_skill_ids(self) -> set[str]:
        if self._item_skill_session is not None:
            st = self._item_skill_session.skill_table()
            if st is not None:
                ids = {r.key for r in st.rows if r.key}
                if hasattr(self._item_skill_session, "all_skills"):
                    ids.update(s[0] for s in self._item_skill_session.all_skills if s and s[0])
                return ids
        return set(self._ensure_fallback_skills().keys())

    def _live_companion_item_ids(self) -> set[str]:
        if self._item_skill_session is not None:
            it = self._item_skill_session.items_table()
            if it is not None:
                return {r.key for r in it.rows if r.key}
        return set(self._ensure_fallback_items().keys())

    def _live_companion_person_ids(self) -> set[str]:
        if self._person_session is not None:
            pt = self._person_session.person_table()
            if pt is not None:
                return {r.key for r in pt.rows if r.key}
        return set(self._ensure_fallback_persons().keys())

    def _read_effective_table_ids_from_dir(
        self,
        gd_dir: Path | None,
        filenames: tuple[str, ...],
        table_name: str,
    ) -> set[str] | None:
        out: set[str] = set()
        found_any = False
        for fn in filenames:
            p = (gd_dir / fn) if (gd_dir is not None and (gd_dir / fn).is_file()) else (self.van_gd / fn)
            if not p.is_file():
                continue
            found_any = True
            out.update(_read_table_ids_cached(p, table_name))
        return out if found_any else None

    def _resolve_target_ids_for_gamedata_dir(
        self,
        gd_dir: Path | None,
    ) -> tuple[set[str] | None, set[str] | None, set[str] | None]:
        sids = self._read_effective_table_ids_from_dir(gd_dir, ("Skill.bin", "Skill_P0.bin", "Skill_P1.bin"), "スキル")
        iids = self._read_effective_table_ids_from_dir(gd_dir, ("Item.bin", "Item_P0.bin", "Item_P1.bin"), "アイテム")
        pids = self._read_effective_table_ids_from_dir(gd_dir, ("Person.bin",), "個人")
        return sids, iids, pids

    def _resolve_target_ids_for_project(
        self,
        project_dir: Path,
    ) -> tuple[set[str] | None, set[str] | None, set[str] | None]:
        sids: set[str] = set()
        found_s = False
        for fn in ("Skill.bin", "Skill_P0.bin", "Skill_P1.bin"):
            bf = mp.resolve_project_gamedata_bin(project_dir, self.van_gd, fn)
            if bf is not None:
                found_s = True
                tbl = bf.table("スキル")
                if tbl is not None:
                    sids.update(r.key for r in tbl.rows if r.key)
        iids: set[str] = set()
        found_i = False
        for fn in ("Item.bin", "Item_P0.bin", "Item_P1.bin"):
            bf = mp.resolve_project_gamedata_bin(project_dir, self.van_gd, fn)
            if bf is not None:
                found_i = True
                tbl = bf.table("アイテム")
                if tbl is not None:
                    iids.update(r.key for r in tbl.rows if r.key)
        pids: set[str] = set()
        found_p = False
        pbf = mp.resolve_project_gamedata_bin(project_dir, self.van_gd, "Person.bin")
        if pbf is not None:
            found_p = True
            pt = pbf.table("個人")
            if pt is not None:
                pids.update(r.key for r in pt.rows if r.key)
        return (sids if found_s else None), (iids if found_i else None), (pids if found_p else None)

    def validate_for_export(
        self,
        *,
        target_is_g0: bool = False,
        candidate_job: gb.BinFile | None = None,
        before_job: gb.BinFile | None = None,
        target_skill_ids: set[str] | None = None,
        target_item_ids: set[str] | None = None,
        target_person_ids: set[str] | None = None,
        target_msg_texts: dict[str, str] | None = None,
    ) -> dict[str, list[str]]:
        """Validate Job.bin & Job.msbt.zst against effective target directory dependencies."""
        errors: list[str] = []
        warnings: list[str] = []
        historical_warnings: list[str] = []
        g0_blockers: list[str] = []

        cand_bf = candidate_job if candidate_job is not None else self.cur_job
        jt = cand_bf.table("兵種")
        assert jt is not None
        before_bf = before_job if before_job is not None else self.base_job
        before_jt = before_bf.table("兵種")
        before_map = {r.key: r for r in before_jt.rows if r.key} if before_jt is not None else {}

        seen_jids: set[str] = set()
        valid_jids: set[str] = set()
        for idx, r in enumerate(jt.rows):
            if not r.key:
                errors.append(f"兵種表第 {idx} 行缺少 JID")
            elif r.key in seen_jids:
                errors.append(f"兵種表存在重复 JID: {r.key}")
            else:
                seen_jids.add(r.key)
                valid_jids.add(r.key)

        # Export-stage checks use target directory IDs; edit-stage falls back to live companions.
        # Distinguish "target set explicitly resolved (even if empty)" from "table absent in fixture".
        valid_sids = target_skill_ids if target_skill_ids is not None else self._live_companion_skill_ids()
        valid_iids = target_item_ids if target_item_ids is not None else self._live_companion_item_ids()
        valid_pids = target_person_ids if target_person_ids is not None else self._live_companion_person_ids()
        check_sids = (
            target_skill_ids is not None
            or bool(valid_sids)
            or (self._item_skill_session is not None and self._item_skill_session.skill_table() is not None)
        )
        check_iids = (
            target_item_ids is not None
            or bool(valid_iids)
            or (self._item_skill_session is not None and self._item_skill_session.items_table() is not None)
        )
        check_pids = (
            target_person_ids is not None
            or bool(valid_pids)
            or (self._person_session is not None and self._person_session.person_table() is not None)
        )
        live_sids = self._live_companion_skill_ids()
        live_iids = self._live_companion_item_ids()
        live_pids = self._live_companion_person_ids()

        rt = cand_bf.table("乗り物")
        valid_rids = {r.key for r in rt.rows if r.key} if rt is not None else set()
        st = cand_bf.table("支援効果")
        valid_supports: set[str] = set()
        if st is not None:
            lo16, hi16 = SCALAR_TYPE_BOUNDS["s16"]
            seen_sup_idxs: set[int] = set()
            for gi, g in enumerate(st.groups):
                if not g.name:
                    errors.append("支援効果 表包含空名称分组")
                    continue
                if g.name in valid_supports:
                    errors.append(f"支援効果 表包含重复分组名称: {g.name!r}")
                valid_supports.add(g.name)
                if g.idx != gi or g.idx in seen_sup_idxs:
                    errors.append(f"支援効果 分组「{g.name}」索引异常（idx={g.idx}，预期={gi}）")
                seen_sup_idxs.add(g.idx)
                if g.name == SUPPORT_EMPTY_GROUP:
                    if len(g.rows) != 0:
                        errors.append(f"支援効果 空占位分组「{g.name}」应为 0 行，实际为 {len(g.rows)} 行")
                elif len(g.rows) != len(SUPPORT_STAGE_LABELS):
                    errors.append(
                        f"支援効果 分组「{g.name}」应固定为 {len(SUPPORT_STAGE_LABELS)} 个阶段行，实际为 {len(g.rows)} 行"
                    )
                for ri, sr in enumerate(g.rows):
                    for sk, szh in SUPPORT_STAT_FIELDS:
                        sv = sr.values.get(sk, 0)
                        if isinstance(sv, bool) or not isinstance(sv, int) or sv < lo16 or sv > hi16:
                            errors.append(f"支援効果.{g.name}[Lv{ri}].{szh} 超出 s16 范围: {sv!r}")
        before_st = before_bf.table("支援効果") if before_bf is not None else None
        prior_supports: frozenset[str] = (
            frozenset(g.name for g in before_st.groups if g.name) if before_st is not None else frozenset()
        )
        before_rt = before_bf.table("乗り物") if before_bf is not None else None
        prior_rids: frozenset[str] = (
            frozenset(r.key for r in before_rt.rows if r.key) if before_rt is not None else frozenset()
        )
        eff_msgs = target_msg_texts if target_msg_texts is not None else self._cur_msg_texts()
        # Use the independent dependency baseline captured at load/save time (immune to UI cache warmup order)
        prior_sids: frozenset[str] = self._baseline_skill_ids
        prior_iids: frozenset[str] = self._baseline_item_ids
        prior_pids: frozenset[str] = self._baseline_person_ids
        prior_msgs: frozenset[str] = self._baseline_msg_keys

        def _report_ref_issue(
            jid: str,
            field: str,
            token: str,
            kind_lbl: str,
            *,
            live_set: set[str] | None = None,
            prior_valid_set: set[str] | frozenset[str] | None = None,
        ) -> None:
            before_r = before_map.get(jid)
            was_present = False
            if before_r is not None:
                bv = before_r.values.get(field)
                if isinstance(bv, list):
                    was_present = token in bv
                else:
                    was_present = str(bv or "") == token
            in_unsaved_companion = bool(live_set and token in live_set)
            was_valid_at_load = bool(prior_valid_set and token in prior_valid_set)
            # Only classify as historical if it was ALREADY invalid on baseline at load time
            # AND unchanged AND not an unsaved companion addition.
            if was_present and not in_unsaved_companion and not was_valid_at_load:
                historical_warnings.append(f"[底稿原有] {jid}.{field}: 找不到{kind_lbl} {token!r}")
                return
            hint = "（属于其他编辑器未保存的新增条目，请先保存或导出关联模块）" if in_unsaved_companion else ""
            errors.append(f"{jid}.{field}: 目标目录中缺少{kind_lbl} {token!r}{hint}")

        for r in jt.rows:
            if not r.key:
                continue
            for rf in REF_FIELDS:
                val = r.values.get(rf)
                if not isinstance(val, str):
                    errors.append(f"{r.key}.{rf}: 引用值必须为字符串（收到 {val!r}）")
                elif val and val not in valid_jids:
                    errors.append(f"{r.key}.{rf}: 引用目标兵种不存在 {val!r}")
            rid = str(r.values.get("乗り物", "") or "")
            if rid and rid not in valid_rids:
                _report_ref_issue(r.key, "乗り物", rid, "坐骑 RID", prior_valid_set=prior_rids)
            sup = str(r.values.get("支援効果", "") or "")
            if sup and sup not in valid_supports:
                _report_ref_issue(r.key, "支援効果", sup, "支援效果分组", prior_valid_set=prior_supports)
            for iid_field in ("CC必要アイテム", "CC表示武器"):
                iid = str(r.values.get(iid_field, "") or "")
                if iid and check_iids and iid not in valid_iids:
                    _report_ref_issue(r.key, iid_field, iid, "道具 IID", live_set=live_iids, prior_valid_set=prior_iids)
            for iid in (r.values.get("専用装備", []) or []):
                if iid and check_iids and iid not in valid_iids:
                    _report_ref_issue(r.key, "専用装備", iid, "专用装备 IID", live_set=live_iids, prior_valid_set=prior_iids)
            for sf, _slbl in SKILL_ARRAY_FIELDS:
                for sid in (r.values.get(sf, []) or []):
                    if sid and check_sids and sid not in valid_sids:
                        _report_ref_issue(r.key, sf, sid, "特技 SID", live_set=live_sids, prior_valid_set=prior_sids)
            for pid in (r.values.get("CC禁止キャラ", []) or []):
                if pid and check_pids and pid not in valid_pids:
                    _report_ref_issue(r.key, "CC禁止キャラ", pid, "角色 PID", live_set=live_pids, prior_valid_set=prior_pids)
            if self.cur_msg_doc is not None:
                for tfield in ("名前", "ヘルプ"):
                    lbl = str(r.values.get(tfield, "") or "")
                    if lbl and lbl not in eff_msgs:
                        _report_ref_issue(r.key, tfield, lbl, "MSBT 文本键", prior_valid_set=prior_msgs)

        # Validate 乗り物 table scalars, declared extra bounds, skill refs, and duplicate conversion RID refs
        if rt is not None:
            before_ride_map = {r.key: r for r in before_rt.rows if r.key} if before_rt is not None else {}
            base_rt = self.base_job.table("乗り物")
            base_ride_map = {r.key: r for r in base_rt.rows if r.key} if base_rt is not None else {}
            rt_fdefs = {f.unique_name: f for f in rt.fields}
            lo8, hi8 = SCALAR_TYPE_BOUNDS["s8"]
            lo_u8, hi_u8 = SCALAR_TYPE_BOUNDS["u8"]
            for rr in rt.rows:
                if not rr.key:
                    continue
                before_rr = before_ride_map.get(rr.key)
                base_rr = base_ride_map.get(rr.key)
                for sf, szh, ft in RIDE_SCALAR_FIELDS:
                    rv = rr.values.get(sf, 0)
                    lo_b, hi_b = (lo_u8, hi_u8) if ft == "u8" else (lo8, hi8)
                    if isinstance(rv, bool) or not isinstance(rv, int) or rv < lo_b or rv > hi_b:
                        errors.append(f"乗り物.{rr.key}.{szh} 超出 {ft} 范围: {rv!r}")
                        continue
                    fdef = rt_fdefs.get(sf)
                    if fdef is not None:
                        elo, ehi = _effective_int_bounds(fdef)
                        if rv < elo or rv > ehi:
                            is_preexisting = (
                                (before_rr is not None and before_rr.values.get(sf) == rv)
                                or (base_rr is not None and base_rr.values.get(sf) == rv)
                            )
                            if is_preexisting:
                                warnings.append(
                                    f"[底稿原有] 乗り物.{rr.key}.{szh} 超出表内声明范围 [{elo}, {ehi}]: {rv}"
                                )
                            else:
                                errors.append(
                                    f"乗り物.{rr.key}.{szh} 超出表内声明范围 [{elo}, {ehi}]: {rv}"
                                )
                for tier in range(1, RIDE_STAT_TIERS + 1):
                    suf = "" if tier == 1 else f"#{tier}"
                    for jp, _ in STAT_FIELDS:
                        k = f"{jp}{suf}"
                        rv = rr.values.get(k, 0)
                        if isinstance(rv, bool) or not isinstance(rv, int) or rv < lo8 or rv > hi8:
                            errors.append(f"乗り物.{rr.key}.{k} 超出 s8 范围: {rv!r}")
                            continue
                        fdef = rt_fdefs.get(k)
                        if fdef is not None:
                            elo, ehi = _effective_int_bounds(fdef)
                            if rv < elo or rv > ehi:
                                is_preexisting = (
                                    (before_rr is not None and before_rr.values.get(k) == rv)
                                    or (base_rr is not None and base_rr.values.get(k) == rv)
                                )
                                if is_preexisting:
                                    warnings.append(
                                        f"[底稿原有] 乗り物.{rr.key}.{k} 超出表内声明范围 [{elo}, {ehi}]: {rv}"
                                    )
                                else:
                                    errors.append(
                                        f"乗り物.{rr.key}.{k} 超出表内声明范围 [{elo}, {ehi}]: {rv}"
                                    )
                dup_rid = str(rr.values.get("重複変換", "") or "")
                if dup_rid and dup_rid not in valid_rids:
                    was_p = before_rr is not None and str(before_rr.values.get("重複変換", "") or "") == dup_rid
                    if was_p and dup_rid not in prior_rids:
                        historical_warnings.append(f"[底稿原有] 乗り物.{rr.key}.重複変換: 找不到坐骑 RID {dup_rid!r}")
                    else:
                        errors.append(f"乗り物.{rr.key}.重複変換: 目标目录中缺少坐骑 RID {dup_rid!r}")
                for rsf, _rslbl in RIDE_SKILL_ARRAY_FIELDS:
                    for sid in (rr.values.get(rsf, []) or []):
                        if sid and check_sids and sid not in valid_sids:
                            was_p = before_rr is not None and sid in (before_rr.values.get(rsf, []) or [])
                            in_live = bool(live_sids and sid in live_sids)
                            was_v = bool(prior_sids and sid in prior_sids)
                            if was_p and not in_live and not was_v:
                                historical_warnings.append(f"[底稿原有] 乗り物.{rr.key}.{rsf}: 找不到特技 SID {sid!r}")
                            else:
                                hint = "（属于其他编辑器未保存的新增条目，请先保存或导出关联模块）" if in_live else ""
                                errors.append(f"乗り物.{rr.key}.{rsf}: 目标目录中缺少特技 SID {sid!r}{hint}")

        if not errors:
            try:
                blob = gb.write_bin(cand_bf)
                mt.verify_raw_bin_bytes(blob)
                if target_is_g0:
                    van_bytes = (self.van_gd / "Job.bin").read_bytes()
                    g0_blockers = g0_plan.check_g0_native_compatibility(
                        van_bytes, blob, rel_path="GameData/Job.bin"
                    )
            except Exception as exc:
                errors.append(f"二进制预序列化或校验失败: {exc}")

        return {
            "errors": errors,
            "warnings": warnings,
            "historical_warnings": historical_warnings,
            "g0_blockers": g0_blockers,
        }

    def _classify_g0_dir(self, *paths: Path) -> tuple[str, Path | None, str]:
        return msb.classify_g0_dir(*paths, plan_names=("Job.bin.plan", "Job.msbt.zst.plan"))

    def _detect_mod_pack_root(self, data_root: Path) -> Path | None:
        return msb.detect_mod_pack_root(
            data_root,
            extra_probe=data_root / "GameData" / "Job.bin",
            plan_names=("Job.bin.plan", "Job.msbt.zst.plan"),
        )

    def _is_g0_target_dir(self, *paths: Path) -> bool:
        return msb.is_g0_target_dir(*paths, plan_names=("Job.bin.plan", "Job.msbt.zst.plan"))

    def is_g0_mod(self) -> bool:
        return self.mod_data_root is not None and self._detect_mod_pack_root(self.mod_data_root) is not None

    def _protected_roots(self, *, protect_romfs: bool = True) -> list[Path]:
        return msb.protected_roots(
            self.van_base_root,
            self.van_gd,
            self._romfs_root,
            protect_romfs=protect_romfs,
            include_romfs_root=True,
        )

    def _vanilla_file_inodes(self, *, include_romfs: bool = True) -> set[tuple[int, int]]:
        return msb.collect_file_inodes(self._protected_roots(protect_romfs=include_romfs))

    def _ensure_not_protected_dir(
        self,
        target_dir: Path,
        label: str,
        *,
        protect_romfs: bool = True,
        forbid_ancestor: bool = False,
    ) -> None:
        msb.ensure_not_protected_dir(
            target_dir,
            label,
            self.van_base_root,
            self.van_gd,
            self._romfs_root,
            protect_romfs=protect_romfs,
            forbid_ancestor=forbid_ancestor,
        )

    def _ensure_not_vanilla_file(
        self,
        dest: Path,
        label: str,
        van_inodes: set[tuple[int, int]],
        *,
        protect_romfs: bool = True,
    ) -> None:
        msb.ensure_not_vanilla_file(
            dest,
            label,
            van_inodes,
            self.van_base_root,
            self.van_gd,
            self._romfs_root,
            protect_romfs=protect_romfs,
        )

    def _commit_staged_files(self, staged: list[tuple[Path, bytes]]) -> None:
        msb.commit_staged_files_with_backup(staged)

    # ------------------------------------------------------------------
    # Export 1: Save back to active Mod dir (RomFS or G0)
    # ------------------------------------------------------------------
    def save_to_mod_dir(self, target_dir: Path | None = None) -> dict[str, Any]:
        """Atomically save modified Job.bin & Job.msbt.zst back to the active Mod directory."""
        base_target = Path(target_dir) if target_dir is not None else self.mod_data_root
        if base_target is None:
            raise ValueError("当前未加载 Mod 目录，请改用「导出 RomFS Mod」或「保存补丁工程」")
        data_root = mp.resolve_mod_data_root(base_target)
        self._ensure_not_protected_dir(data_root, "保存回 Mod 目录", protect_romfs=True)
        van_inodes = self._vanilla_file_inodes(include_romfs=True)
        gd_dir = data_root / "GameData"
        msg_dest = data_root / "Msg" / "CNzh" / "Job.msbt.zst"
        g0_state, pack_root, g0_reason = self._classify_g0_dir(
            base_target, data_root, gd_dir, gd_dir / "Job.bin", msg_dest.parent, msg_dest
        )
        if g0_state == "incomplete":
            raise ValueError(g0_reason)
        is_g0 = g0_state == "complete" and pack_root is not None
        if is_g0:
            # Ensure target GameData isn't symlinked into a DIFFERENT G0 pack than data_root
            assert pack_root is not None
            expected_g0_data = (pack_root / "g0-data").resolve()
            if data_root.resolve() != expected_g0_data:
                raise ValueError(
                    f"目标目录通过符号链接或嵌套路径指向 G0 数据目录 ({expected_g0_data})，请直接打开该 G0 Mod 根目录后保存。"
                )

        res_bin = data_root / "resources.bin"
        if is_g0 and not res_bin.is_file():
            raise FileNotFoundError(f"G0 Mod 缺少索引文件 resources.bin: {res_bin}")

        with self._export_lock, mp.project_export_lock(data_root):
            t_sids, t_iids, t_pids = self._resolve_target_ids_for_gamedata_dir(gd_dir)
            if self.cur_msg_doc is not None and self.dirty_msg:
                eff_target_msg_texts: dict[str, str] | None = self._cur_msg_texts()
            elif self.cur_msg_doc is not None:
                disk_msg_p = self._find_msg_file(data_root, "Job.msbt.zst")
                if disk_msg_p is not None and disk_msg_p.is_file():
                    eff_target_msg_texts = _read_msg_state(msbt.load_doc(str(disk_msg_p)))["texts"]
                else:
                    eff_target_msg_texts = dict(self._van_msg_texts)
            else:
                eff_target_msg_texts = None
            val = self.validate_for_export(
                target_is_g0=is_g0,
                target_skill_ids=t_sids,
                target_item_ids=t_iids,
                target_person_ids=t_pids,
                target_msg_texts=eff_target_msg_texts,
            )
            if val["errors"]:
                raise ValueError("导出校验失败：\n" + "\n".join(f"- {e}" for e in val["errors"][:10]))

            staged: list[tuple[Path, bytes]] = []
            updated_files: list[str] = []
            g0_bins: list[tuple[str, Path, Path, bytes]] = []
            g0_msgs: list[tuple[str, Path | None, Path, bytes, bytes | None]] = []

            if self.dirty_bin:
                blob = gb.write_bin(self.cur_job)
                mt.verify_raw_bin_bytes(blob)
                dest = gd_dir / "Job.bin"
                staged.append((dest, blob))
                updated_files.append(str(dest))
                if is_g0:
                    g0_bins.append(("GameData/Job.bin", self.van_gd / "Job.bin", dest, blob))

            if self.dirty_msg and self.cur_msg_doc is not None:
                raw_msbt = self.cur_msg_doc.to_bytes()
                zblob = msb.compress_msbt_bytes(raw_msbt, level=19)
                dest = data_root / "Msg" / "CNzh" / "Job.msbt.zst"
                staged.append((dest, zblob))
                updated_files.append(str(dest))
                if is_g0:
                    g0_msgs.append(("Msg/CNzh/Job.msbt.zst", self.van_msg_path, dest, zblob, raw_msbt))

            g0_synced = False
            if is_g0 and (g0_bins or g0_msgs):
                assert pack_root is not None
                staged.extend(
                    msb.stage_g0_metadata(
                        pack_root,
                        data_root,
                        bin_entries=g0_bins,
                        msg_entries=g0_msgs,
                        enforce_native_compat=True,
                        verify_manifest_paths=False,
                        missing_res_hint="请改用「导出 RomFS Mod」或「保存补丁工程」",
                    )
                )
                g0_synced = True

            for dest, _blob in staged:
                self._ensure_not_vanilla_file(dest, "保存回 Mod 目录", van_inodes, protect_romfs=True)
            if staged:
                self._commit_staged_files(staged)

        if target_dir is None or (
            self.mod_data_root is not None and data_root.resolve() == self.mod_data_root.resolve()
        ):
            self.base_job = copy.deepcopy(self.cur_job)
            if self.cur_msg_doc is not None:
                self.base_msg_doc = copy.deepcopy(self.cur_msg_doc)
            self._created_msg_labels.clear()
            self._edited_msg_labels.clear()
            self._rebuild_baseline_maps()
            self._snapshot_dependency_baseline()
            self._recompute_dirty_flags()
            self._session_rev += 1

        return {
            "files": updated_files,
            "g0_synced": g0_synced,
            "warnings": val["warnings"],
            "historical_warnings": val["historical_warnings"],
        }

    # ------------------------------------------------------------------
    # Export 2: Incremental atomic Patch Project export (P1-1, P1-2, P1-3)
    # ------------------------------------------------------------------
    def _three_way_merge_msg_states(
        self,
        prev_s: dict[str, Any],
        disk_s: dict[str, Any],
        cur_s: dict[str, Any],
    ) -> dict[str, Any]:
        merged: dict[str, Any] = {"texts": {}, "arg_labels": set(), "arg_segments": {}, "raw_blobs": {}}
        conflicts: list[str] = []
        all_keys = sorted(set(prev_s["texts"]) | set(disk_s["texts"]) | set(cur_s["texts"]))
        for k in all_keys:
            bs = _msg_entry_sig(prev_s, k)
            ds = _msg_entry_sig(disk_s, k)
            cs = _msg_entry_sig(cur_s, k)
            if cs == bs:
                if ds is not None:
                    _copy_msg_entry(merged, disk_s, k)
            elif ds == bs or ds == cs:
                if cs is not None:
                    _copy_msg_entry(merged, cur_s, k)
            else:
                conflicts.append(k)
        if conflicts:
            raise ValueError(f"导出文本补丁冲突 (Job.msbt.zst): {', '.join(conflicts[:5])}")
        return merged

    def _build_owned_bin_baseline(
        self,
        base_0: gb.BinFile,
        last_cur: gb.BinFile,
        owned_fields: set[tuple[str, Any, str]],
    ) -> gb.BinFile:
        """Construct the 3-way merge baseline containing ONLY field/group edits actually owned by this session."""
        out = copy.deepcopy(base_0)
        if not owned_fields:
            return out
        by_table: dict[str, dict[Any, set[str]]] = {}
        for tname, rkey, fname in owned_fields:
            by_table.setdefault(tname, {}).setdefault(rkey, set()).add(fname)
        for tname, row_fields in by_table.items():
            t_out = out.table(tname)
            t_cur = last_cur.table(tname)
            if t_out is None or t_cur is None:
                continue
            if t_out.kind == 2:
                # 1. Remove any baseline groups whose deletion was owned & exported by this session
                deleted_groups = {
                    rkey[1]
                    for rkey, fns in row_fields.items()
                    if isinstance(rkey, tuple) and len(rkey) == 2 and rkey[0] == "group_del" and "__group__" in fns
                }
                if deleted_groups:
                    t_out.groups = [g for g in t_out.groups if g.name not in deleted_groups]
                out_gmap = {g.name: g for g in t_out.groups if g.name}
                cur_gmap = {g.name: g for g in t_cur.groups if g.name}
                # 2. Restore any session-owned added groups into the merge baseline
                for rkey, fns in row_fields.items():
                    if isinstance(rkey, tuple) and len(rkey) == 2 and rkey[0] == "group_add" and "__group__" in fns:
                        gname = rkey[1]
                        if gname not in out_gmap and gname in cur_gmap:
                            copied = copy.deepcopy(cur_gmap[gname])
                            t_out.groups.append(copied)
                            out_gmap[gname] = copied
                # 3. Restore per-row cell edits on owned groups using structured (kind, gname, row_idx) keys
                for rkey, fns in row_fields.items():
                    if not (isinstance(rkey, tuple) and len(rkey) == 3 and rkey[0] == "group_cell"):
                        continue
                    _tag, gname, ri = rkey
                    g_out = out_gmap.get(gname)
                    g_cur = cur_gmap.get(gname)
                    if g_out is None or g_cur is None:
                        continue
                    if ri >= len(g_out.rows) or ri >= len(g_cur.rows):
                        continue
                    for fn in fns:
                        if fn in g_cur.rows[ri].values:
                            g_out.rows[ri].values[fn] = copy.deepcopy(g_cur.rows[ri].values[fn])
                self._reindex_support_groups(t_out)
                continue
            cur_map = {r.key: r for r in t_cur.rows if r.key}
            for r_out in t_out.rows:
                if r_out.key not in row_fields:
                    continue
                r_cur = cur_map.get(r_out.key)
                if r_cur is None:
                    continue
                for fn in row_fields[r_out.key]:
                    if fn in r_cur.values:
                        r_out.values[fn] = copy.deepcopy(r_cur.values[fn])
        return out

    def _update_owned_bin_fields(
        self,
        owned_fields: set[tuple[str, Any, str]],
        prev_bf: gb.BinFile,
        cur_bf: gb.BinFile,
        final_bf: gb.BinFile,
        initial_disk_bf: gb.BinFile,
    ) -> set[tuple[str, Any, str]]:
        """Update session-owned Job.bin fields/groups: only items whose merged output differs from initial disk are owned."""
        next_owned = set(owned_fields)
        for t_prev in prev_bf.tables:
            tname = t_prev.name
            t_cur = cur_bf.table(tname)
            t_fin = final_bf.table(tname)
            t_ini = initial_disk_bf.table(tname)
            if t_cur is None or t_fin is None or t_ini is None:
                continue
            if t_prev.kind == 2:
                prev_gmap = {g.name: g for g in t_prev.groups if g.name}
                cur_gmap = {g.name: g for g in t_cur.groups if g.name}
                fin_gmap = {g.name: g for g in t_fin.groups if g.name}
                ini_gmap = {g.name: g for g in t_ini.groups if g.name}

                def _discard_group_cells(target_gname: str) -> None:
                    nonlocal next_owned
                    next_owned = {
                        item for item in next_owned
                        if not (
                            item[0] == tname
                            and isinstance(item[1], tuple)
                            and len(item[1]) == 3
                            and item[1][0] == "group_cell"
                            and item[1][1] == target_gname
                        )
                    }

                for gname in set(prev_gmap) | set(cur_gmap):
                    gp = prev_gmap.get(gname)
                    gc = cur_gmap.get(gname)
                    gf = fin_gmap.get(gname)
                    gi = ini_gmap.get(gname)
                    add_key = (tname, ("group_add", gname), "__group__")
                    del_key = (tname, ("group_del", gname), "__group__")
                    if gp is None and gc is not None:
                        next_owned.discard(del_key)
                        if gf is not None and gi is None:
                            next_owned.add(add_key)
                        else:
                            next_owned.discard(add_key)
                            _discard_group_cells(gname)
                            if gf is not None and gi is not None:
                                n_rows = min(len(gf.rows), len(gi.rows))
                                for ri in range(n_rows):
                                    rf, ri_row = gf.rows[ri], gi.rows[ri]
                                    for fn in set(rf.values) | set(ri_row.values):
                                        if _norm_val(rf.values.get(fn)) != _norm_val(ri_row.values.get(fn)):
                                            next_owned.add((tname, ("group_cell", gname, ri), fn))
                        continue
                    if gp is not None and gc is None:
                        next_owned.discard(add_key)
                        _discard_group_cells(gname)
                        if gf is None and gi is not None:
                            next_owned.add(del_key)
                        else:
                            next_owned.discard(del_key)
                        continue
                    if gp is None or gc is None or gf is None or gi is None:
                        continue
                    n_rows = min(len(gp.rows), len(gc.rows), len(gf.rows), len(gi.rows))
                    for ri in range(n_rows):
                        rp, rc, rf, ri_row = gp.rows[ri], gc.rows[ri], gf.rows[ri], gi.rows[ri]
                        for fn in set(rp.values) | set(rc.values):
                            if _norm_val(rp.values.get(fn)) == _norm_val(rc.values.get(fn)):
                                continue
                            key = (tname, ("group_cell", gname, ri), fn)
                            if _norm_val(rf.values.get(fn)) != _norm_val(ri_row.values.get(fn)):
                                next_owned.add(key)
                            else:
                                next_owned.discard(key)
                continue
            prev_map = {r.key: r for r in t_prev.rows if r.key}
            cur_map = {r.key: r for r in t_cur.rows if r.key}
            fin_map = {r.key: r for r in t_fin.rows if r.key}
            ini_map = {r.key: r for r in t_ini.rows if r.key}
            for rkey in set(prev_map) | set(cur_map):
                rp = prev_map.get(rkey)
                rc = cur_map.get(rkey)
                rf = fin_map.get(rkey)
                ri = ini_map.get(rkey)
                if rp is None or rc is None or rf is None or ri is None:
                    continue
                for fn in set(rp.values) | set(rc.values):
                    if _norm_val(rp.values.get(fn)) == _norm_val(rc.values.get(fn)):
                        continue
                    key = (tname, rkey, fn)
                    if _norm_val(rf.values.get(fn)) != _norm_val(ri.values.get(fn)):
                        next_owned.add(key)
                    else:
                        next_owned.discard(key)
        return next_owned

    def _build_initial_msg_base(self, initial_disk_s: dict[str, Any]) -> dict[str, Any]:
        base_0: dict[str, Any] = {"texts": {}, "arg_labels": set(), "arg_segments": {}, "raw_blobs": {}}
        all_keys = set(self._van_msg_state["texts"]) | set(self._base_msg_state["texts"]) | set(initial_disk_s["texts"])
        for k in all_keys:
            if (
                _msg_entry_sig(initial_disk_s, k) == _msg_entry_sig(self._base_msg_state, k)
                and k in self._base_msg_state["texts"]
            ):
                _copy_msg_entry(base_0, self._base_msg_state, k)
            elif k in self._van_msg_state["texts"]:
                _copy_msg_entry(base_0, self._van_msg_state, k)
        return base_0

    def _build_owned_msg_baseline(
        self,
        base_0: dict[str, Any],
        last_cur: dict[str, Any],
        owned_keys: set[str],
    ) -> dict[str, Any]:
        prev_s = _copy_msg_state(base_0)
        for k in owned_keys:
            _copy_msg_entry(prev_s, last_cur, k)
        return prev_s

    def _update_owned_msg_keys(
        self,
        owned_keys: set[str],
        prev_s: dict[str, Any],
        cur_s: dict[str, Any],
        merged_s: dict[str, Any],
        initial_disk_s: dict[str, Any],
    ) -> set[str]:
        next_owned = set(owned_keys)
        for k in set(prev_s["texts"]) | set(cur_s["texts"]):
            if _msg_entry_sig(prev_s, k) == _msg_entry_sig(cur_s, k):
                continue
            if _msg_entry_sig(merged_s, k) != _msg_entry_sig(initial_disk_s, k):
                next_owned.add(k)
            else:
                next_owned.discard(k)
        return next_owned

    def export_project(self, project_dir: Path, name: str | None = None) -> dict[str, Any]:
        """Incrementally export Job.bin & Job.msbt.zst patches into a `mod_project` directory."""
        out_dir = Path(project_dir)
        self._ensure_not_protected_dir(out_dir, "保存补丁工程", protect_romfs=True, forbid_ancestor=True)
        if self._is_g0_target_dir(
            out_dir,
            out_dir / "patches" / "gamedata",
            out_dir / "assets" / "romfs" / "GameData",
            out_dir / "assets" / "romfs" / "Msg" / "CNzh",
        ):
            raise ValueError("目标目录属于或指向 G0 Mod 目录，不能作为补丁工程输出目录，请选择空目录或已有补丁工程目录。")
        manifest_path = out_dir / "mod.json"
        if out_dir.exists():
            if not out_dir.is_dir():
                raise ValueError(f"目标路径不是目录：{out_dir}")
            non_meta = [p for p in out_dir.iterdir() if not mp.is_macos_metadata(p.name)]
            if non_meta and not manifest_path.is_file():
                raise ValueError(
                    f"目标目录非空且不是有效的补丁工程（缺少 mod.json）：{out_dir}\n"
                    "为防止误删已有文件，请选择空目录或已有补丁工程目录。"
                )

        van_inodes = self._vanilla_file_inodes(include_romfs=True)
        out_dir.mkdir(parents=True, exist_ok=True)
        proj_fs_id = _dir_fs_id(out_dir)

        with self._export_lock, mp.project_export_lock(out_dir):
            manifest_raw = manifest_path.read_bytes() if manifest_path.is_file() else None
            existing = mp.load_and_validate_manifest(manifest_path)
            snap = self._exported_project_snapshots.get(proj_fs_id)

            writes: list[tuple[Path, bytes]] = []
            unlinks: list[Path] = []
            expected_originals: dict[Path, bytes | None] = {manifest_path: manifest_raw}
            gd_patches = list(existing.get("gamedata_patches", []))
            msg_patches = list(existing.get("msg_patches", []))

            # 1. Incremental Job.bin.patch.json (respecting full-asset priority: patch > assets/romfs > vanilla)
            job_patch_dest = out_dir / "patches" / "gamedata" / "Job.bin.patch.json"
            disk_job_raw = job_patch_dest.read_bytes() if job_patch_dest.is_file() else None
            asset_job_path = out_dir / "assets" / "romfs" / "GameData" / "Job.bin"
            asset_job_bf = gb.read_bin(asset_job_path) if asset_job_path.is_file() else None
            fallback_job_bf = asset_job_bf if asset_job_bf is not None else self.van_job
            eff_disk_job_bf = mp.resolve_project_gamedata_bin(out_dir, self.van_gd, "Job.bin")
            if eff_disk_job_bf is None:
                eff_disk_job_bf = self.van_job

            if snap is not None:
                initial_disk_job_bf = snap["initial_disk_job_bf"]
                base_0_job_bf = snap["base_0_job_bf"]
                owned_job_fields: set[tuple[str, str, str]] = set(snap["owned_job_fields"])
                prev_job_bf = self._build_owned_bin_baseline(
                    base_0_job_bf, snap["last_cur_job_bf"], owned_job_fields
                )
            else:
                initial_disk_job_bf = copy.deepcopy(eff_disk_job_bf)
                base_0_job_bf = ma.reconcile_first_export_bin_baseline(
                    self.van_job, initial_disk_job_bf, self.base_job
                )
                owned_job_fields = set()
                prev_job_bf = base_0_job_bf

            if gb.diff_bins(prev_job_bf, self.cur_job).get("tables"):
                expected_originals[job_patch_dest] = disk_job_raw
                merged_bytes, m_info = ma.merge_bin_three_way(prev_job_bf, eff_disk_job_bf, self.cur_job)
                if m_info.get("conflicts"):
                    raise ValueError(f"导出补丁冲突 (Job.bin): {m_info['conflicts'][:3]}")
                mt.verify_raw_bin_bytes(merged_bytes)
                final_job_bf = gb.read_bin(merged_bytes)
                owned_job_fields = self._update_owned_bin_fields(
                    owned_job_fields, prev_job_bf, self.cur_job, final_job_bf, initial_disk_job_bf
                )
                if gb.diff_bins(fallback_job_bf, final_job_bf).get("tables"):
                    final_patch = mp.build_bin_patch(self.van_job, final_job_bf)
                    writes.append((job_patch_dest, json.dumps(final_patch, ensure_ascii=False, indent=2).encode("utf-8")))
                    if "Job.bin" not in gd_patches:
                        gd_patches.append("Job.bin")
                else:
                    if disk_job_raw is not None:
                        unlinks.append(job_patch_dest)
                    gd_patches = [p for p in gd_patches if p != "Job.bin"]
            else:
                final_job_bf = eff_disk_job_bf

            # 2. Incremental Job.msbt.zst.json (full arg_labels/arg_segments/raw_blobs, template control tags & asset priority)
            msg_patch_dest = out_dir / "patches" / "msg" / "CNzh" / "Job.msbt.zst.json"
            tpl_rel = "templates/Msg/CNzh/Job.msbt.zst"
            tpl_dest = out_dir / tpl_rel
            disk_msg_raw = msg_patch_dest.read_bytes() if msg_patch_dest.is_file() else None
            disk_msg_obj = json.loads(disk_msg_raw.decode("utf-8")) if disk_msg_raw is not None else None
            asset_msg_path = out_dir / "assets" / "romfs" / "Msg" / "CNzh" / "Job.msbt.zst"
            asset_msg_doc = msbt.load_doc(str(asset_msg_path)) if asset_msg_path.is_file() else None
            asset_msg_state = _read_msg_state(asset_msg_doc) if asset_msg_doc is not None else None
            fallback_msg_state = asset_msg_state if asset_msg_state is not None else self._van_msg_state
            merged_msg_state = _copy_msg_state(fallback_msg_state)
            initial_disk_msg = _copy_msg_state(fallback_msg_state)
            base_0_msg = _copy_msg_state(self._van_msg_state)
            owned_msg_keys: set[str] = set()

            if self.cur_msg_doc is not None:
                cur_s = self._cur_msg_state()
                disk_s = _copy_msg_state(fallback_msg_state)
                disk_doc: msbt.MsbtDocument | None = asset_msg_doc
                if isinstance(disk_msg_obj, dict) and self.van_msg_doc is not None:
                    disk_doc = mp.load_msg_patch_doc(
                        disk_msg_obj,
                        lang="CNzh",
                        fname="Job.msbt.zst",
                        vanilla_root=self.van_base_root,
                        project_dir=out_dir,
                        base_van_doc=self.van_msg_doc,
                    )
                    disk_s = _read_msg_state(disk_doc)

                if snap is not None:
                    initial_disk_msg = snap["initial_disk_msg"]
                    base_0_msg = snap["base_0_msg"]
                    owned_msg_keys = set(snap["owned_msg_keys"])
                    prev_s = self._build_owned_msg_baseline(base_0_msg, snap["last_cur_msg"], owned_msg_keys)
                else:
                    initial_disk_msg = _copy_msg_state(disk_s)
                    base_0_msg = self._build_initial_msg_base(initial_disk_msg)
                    owned_msg_keys = set()
                    prev_s = base_0_msg

                if not _msg_states_equal(cur_s, prev_s):
                    expected_originals[msg_patch_dest] = disk_msg_raw
                    merged_msg_state = self._three_way_merge_msg_states(prev_s, disk_s, cur_s)
                    owned_msg_keys = self._update_owned_msg_keys(
                        owned_msg_keys, prev_s, cur_s, merged_msg_state, initial_disk_msg
                    )
                    mrel = "CNzh/Job.msbt.zst"
                    old_tpl_rel = (
                        str(disk_msg_obj.get("template"))
                        if isinstance(disk_msg_obj, dict) and isinstance(disk_msg_obj.get("template"), str)
                        else None
                    )
                    expected_managed_tpl = out_dir.resolve() / "templates" / "Msg" / "CNzh" / "Job.msbt.zst"

                    def _assert_managed_tpl_safe(action_label: str) -> None:
                        """Reject symlink redirection anywhere along the managed template path."""
                        for part in (
                            out_dir / "templates",
                            out_dir / "templates" / "Msg",
                            out_dir / "templates" / "Msg" / "CNzh",
                            tpl_dest,
                        ):
                            if part.is_symlink():
                                raise ValueError(
                                    f"检测到补丁工程模板路径存在符号链接重定向（{action_label}）：{part}，"
                                    "已拒绝操作以保护原有资产。"
                                )
                        if tpl_dest.resolve() != expected_managed_tpl:
                            raise ValueError(
                                f"补丁工程模板真实路径与标准位置不一致（{action_label}）："
                                f"{tpl_dest.resolve()} != {expected_managed_tpl}，已拒绝操作以保护原有资产。"
                            )

                    def _maybe_unlink_managed_template() -> None:
                        """Only unlink the verified standard module-managed template; reject symlinked templates."""
                        if not old_tpl_rel:
                            return
                        old_tpl_p = out_dir / old_tpl_rel
                        norm_parts = Path(os.path.normpath(old_tpl_rel)).parts
                        points_under_templates = bool(norm_parts and norm_parts[0] == "templates")
                        if points_under_templates or (out_dir / "templates").is_symlink():
                            _assert_managed_tpl_safe("清理旧模板")
                        if (
                            old_tpl_p.resolve() == expected_managed_tpl
                            and tpl_dest.resolve() == expected_managed_tpl
                            and tpl_dest.is_file()
                        ):
                            expected_originals[tpl_dest] = tpl_dest.read_bytes()
                            unlinks.append(tpl_dest)

                    if not _msg_states_equal(merged_msg_state, fallback_msg_state):
                        unrep_keys = _unrepresentable_control_tag_keys(merged_msg_state, self._van_msg_state)
                        cand_tpl_bytes: bytes | None = None
                        cand_tpl_rel: str | None = None
                        if unrep_keys:
                            # Validate managed template path before writing (blocks symlinked templates -> assets)
                            _assert_managed_tpl_safe("写入模板")
                            # Use template MSBT patch to preserve raw non-arg \x0e control tags bit-for-bit
                            cand_tpl_rel = tpl_rel
                            cand_tpl_bytes = self._build_msbt_bytes_from_state(
                                merged_msg_state,
                                base_doc=disk_doc if disk_doc is not None else self.van_msg_doc,
                            )
                            payload: dict[str, Any] = {
                                "template": cand_tpl_rel,
                                "arg_labels": sorted(merged_msg_state["arg_labels"]),
                                "arg_segments": {
                                    k: merged_msg_state["arg_segments"][k]
                                    for k in sorted(merged_msg_state["arg_labels"])
                                    if k in merged_msg_state["arg_segments"]
                                },
                                "texts": dict(merged_msg_state["texts"]),
                            }
                            expected_originals[tpl_dest] = tpl_dest.read_bytes() if tpl_dest.is_file() else None
                            writes.append((tpl_dest, cand_tpl_bytes))
                        else:
                            delta_payload = msbt.build_arg_diff_patch(
                                self._van_msg_texts,
                                self._van_arg_labels,
                                self._van_arg_segments,
                                merged_msg_state["texts"],
                                merged_msg_state["arg_labels"],
                                merged_msg_state["arg_segments"],
                            )
                            if delta_payload is None:
                                # merged_msg_state == vanilla while asset_msg_state != vanilla: emit empty override patch
                                delta_payload = {"added": {}, "modified": {}, "removed": []}
                            payload = delta_payload
                            _maybe_unlink_managed_template()

                        # Pre-commit roundtrip verification: ensure rebuilt MSBT matches merged_msg_state losslessly
                        rebuilt_doc = mp.load_msg_patch_doc(
                            payload,
                            lang="CNzh",
                            fname="Job.msbt.zst",
                            vanilla_root=self.van_base_root,
                            tpl_bytes=cand_tpl_bytes,
                            tpl_rel=cand_tpl_rel,
                            base_van_doc=self.van_msg_doc,
                        )
                        rebuilt_state = _read_msg_state(rebuilt_doc)
                        if not _msg_states_equal(rebuilt_state, merged_msg_state) or any(
                            rebuilt_state["raw_blobs"].get(k) != merged_msg_state["raw_blobs"].get(k)
                            for k in unrep_keys
                        ):
                            raise ValueError(
                                "导出补丁工程校验失败：Job.msbt.zst 包含无法在补丁工程中无损重建的控制标签，"
                                "请改用「导出 RomFS Mod」。"
                            )

                        writes.append((msg_patch_dest, json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")))
                        if mrel not in msg_patches:
                            msg_patches.append(mrel)
                    else:
                        if disk_msg_raw is not None:
                            unlinks.append(msg_patch_dest)
                        _maybe_unlink_managed_template()
                        msg_patches = [p for p in msg_patches if p != mrel]
                else:
                    merged_msg_state = disk_s
            merged_msg_texts = merged_msg_state["texts"]

            # 3. Validate final merged Job.bin against target project's effective Skill/Item/Person bins (P1-3)
            if gb.diff_bins(self.van_job, final_job_bf).get("tables"):
                t_sids, t_iids, t_pids = self._resolve_target_ids_for_project(out_dir)
                val = self.validate_for_export(
                    target_is_g0=False,
                    candidate_job=final_job_bf,
                    before_job=eff_disk_job_bf,
                    target_skill_ids=t_sids,
                    target_item_ids=t_iids,
                    target_person_ids=t_pids,
                    target_msg_texts=merged_msg_texts,
                )
                if val["errors"]:
                    raise ValueError("导出补丁工程校验失败：\n" + "\n".join(f"- {e}" for e in val["errors"][:10]))

            # 4. Merge manifest preserving all other modules' patches & assets
            existing_assets = msb.list_project_assets(out_dir)
            manifest = msb.build_updated_manifest(
                existing,
                name=name or existing.get("name", out_dir.name),
                default_name=out_dir.name,
                gd_patches=gd_patches,
                msg_patches=msg_patches,
                asset_files=existing_assets,
                sort_patches=True,
            )
            writes.append((manifest_path, json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")))

            for dest, _b in writes:
                self._ensure_not_vanilla_file(dest, "保存补丁工程", van_inodes, protect_romfs=True)
            for dest in unlinks:
                self._ensure_not_vanilla_file(dest, "保存补丁工程", van_inodes, protect_romfs=True)
            write_resolved = {dest.resolve() for dest, _b in writes}
            overlap = [str(dest) for dest in unlinks if dest.resolve() in write_resolved]
            if overlap:
                raise RuntimeError(f"原子提交内部冲突：同一文件同时处于写入与删除列表: {', '.join(overlap)}")

            mp.atomic_commit_files(writes, unlinks, expected_originals=expected_originals)

            self._exported_project_snapshots[proj_fs_id] = {
                "initial_disk_job_bf": initial_disk_job_bf,
                "base_0_job_bf": base_0_job_bf,
                "owned_job_fields": owned_job_fields,
                "last_cur_job_bf": copy.deepcopy(self.cur_job),
                "initial_disk_msg": initial_disk_msg,
                "base_0_msg": base_0_msg,
                "owned_msg_keys": owned_msg_keys,
                "last_cur_msg": _copy_msg_state(self._cur_msg_state()),
            }
            return manifest

    # ------------------------------------------------------------------
    # Export 3: Standalone RomFS export with path/G0 guards & repeat tracking (P1-2, P1-3, P2-5)
    # ------------------------------------------------------------------
    def _build_msbt_bytes_from_state(
        self,
        merged_state: dict[str, Any],
        *,
        base_doc: msbt.MsbtDocument | None = None,
    ) -> bytes:
        src_doc = base_doc if base_doc is not None else self.van_msg_doc
        assert src_doc is not None
        return msb.build_msbt_bytes_from_state(merged_state, src_doc)

    def export_romfs(self, out_romfs_dir: Path) -> dict[str, int]:
        """Export RomFS mod (`GameData/Job.bin` + `Msg/CNzh/Job.msbt.zst`) with full safety & repeat tracking."""
        raw_dir = Path(out_romfs_dir)
        # Derive final data_root BEFORE path protection checks!
        if raw_dir.name.lower() == "romfs" or (raw_dir / "GameData").is_dir():
            data_root = raw_dir
        else:
            data_root = raw_dir / "romfs"

        dest_bin = data_root / "GameData" / "Job.bin"
        dest_msg = data_root / "Msg" / "CNzh" / "Job.msbt.zst"

        if self._is_g0_target_dir(raw_dir, data_root, dest_bin.parent, dest_bin, dest_msg.parent, dest_msg):
            raise ValueError(
                "禁止使用「导出 RomFS Mod」直接写入 G0 Mod 目录（含通过符号链接指向 G0 的目录，会破坏 .plan 与 resources.bin 一致性）；"
                "请使用「保存回当前 Mod」，或选择独立的 RomFS 输出目录。"
            )
        self._ensure_not_protected_dir(raw_dir, "导出 RomFS Mod", protect_romfs=True, forbid_ancestor=False)
        self._ensure_not_protected_dir(data_root, "导出 RomFS Mod", protect_romfs=True, forbid_ancestor=True)

        van_inodes = self._vanilla_file_inodes(include_romfs=True)
        self._ensure_not_vanilla_file(dest_bin, "导出 RomFS Mod", van_inodes, protect_romfs=True)
        self._ensure_not_vanilla_file(dest_msg, "导出 RomFS Mod", van_inodes, protect_romfs=True)

        data_root.mkdir(parents=True, exist_ok=True)
        dir_id = _dir_fs_id(data_root)

        with self._export_lock, mp.project_export_lock(data_root):
            snap = self._exported_romfs_snapshots.get(dir_id)
            writes: list[tuple[Path, bytes]] = []
            unlinks: list[Path] = []
            expected_originals: dict[Path, bytes | None] = {}
            counts = {"gamedata": 0, "msg": 0, "removed": 0}

            # 1. Job.bin: ownership-aware 3-way merge; never clobber pre-existing identical edits on undo
            disk_bin_raw = dest_bin.read_bytes() if dest_bin.is_file() else None
            disk_bin_bf: gb.BinFile | None = gb.read_bin(disk_bin_raw) if disk_bin_raw is not None else None
            eff_disk_job_bf = disk_bin_bf if disk_bin_bf is not None else self.van_job

            if snap is not None:
                initial_disk_job_bf = snap["initial_disk_job_bf"]
                base_0_job_bf = snap["base_0_job_bf"]
                owned_job_fields: set[tuple[str, str, str]] = set(snap["owned_job_fields"])
                prev_bf = self._build_owned_bin_baseline(
                    base_0_job_bf, snap["last_cur_job_bf"], owned_job_fields
                )
            else:
                initial_disk_job_bf = copy.deepcopy(eff_disk_job_bf)
                base_0_job_bf = ma.reconcile_first_export_bin_baseline(
                    self.van_job, initial_disk_job_bf, self.base_job
                )
                owned_job_fields = set()
                prev_bf = base_0_job_bf

            has_bin_change = bool(gb.diff_bins(prev_bf, self.cur_job).get("tables"))
            if has_bin_change:
                if disk_bin_bf is not None:
                    merged_bytes, m_info = ma.merge_bin_three_way(prev_bf, disk_bin_bf, self.cur_job)
                    if m_info.get("conflicts"):
                        raise ValueError(f"导出 RomFS 合并冲突 (Job.bin): {m_info['conflicts'][:3]}")
                    mt.verify_raw_bin_bytes(merged_bytes)
                    final_job_bf = gb.read_bin(merged_bytes)
                else:
                    final_job_bf = self.cur_job
                owned_job_fields = self._update_owned_bin_fields(
                    owned_job_fields, prev_bf, self.cur_job, final_job_bf, initial_disk_job_bf
                )
            else:
                final_job_bf = eff_disk_job_bf

            job_has_diff = bool(gb.diff_bins(self.van_job, final_job_bf).get("tables"))
            new_job_sha: str | None = snap.get("job_sha") if snap is not None else None
            if has_bin_change:
                if job_has_diff:
                    blob = gb.write_bin(final_job_bf)
                    mt.verify_raw_bin_bytes(blob)
                    expected_originals[dest_bin] = disk_bin_raw
                    writes.append((dest_bin, blob))
                    new_job_sha = hashlib.sha256(blob).hexdigest()
                    counts["gamedata"] = 1
                elif disk_bin_raw is not None:
                    expected_originals[dest_bin] = disk_bin_raw
                    unlinks.append(dest_bin)
                    new_job_sha = None
                    counts["removed"] += 1

            # 2. Job.msbt.zst: ownership-aware 3-way merge preserving arg tags, literal braces, and raw blobs
            disk_msg_raw = dest_msg.read_bytes() if dest_msg.is_file() else None
            disk_msg_doc = msbt.load_doc(str(dest_msg)) if disk_msg_raw is not None else None
            merged_msg_state = _copy_msg_state(self._van_msg_state)
            initial_disk_msg = _copy_msg_state(self._van_msg_state)
            base_0_msg = _copy_msg_state(self._van_msg_state)
            owned_msg_keys: set[str] = set()
            new_msg_sha: str | None = snap.get("msg_sha") if snap is not None else None

            if self.cur_msg_doc is not None:
                cur_s = self._cur_msg_state()
                disk_s = (
                    _read_msg_state(disk_msg_doc)
                    if disk_msg_doc is not None
                    else _copy_msg_state(self._van_msg_state)
                )
                if snap is not None:
                    initial_disk_msg = snap["initial_disk_msg"]
                    base_0_msg = snap["base_0_msg"]
                    owned_msg_keys = set(snap["owned_msg_keys"])
                    prev_s = self._build_owned_msg_baseline(base_0_msg, snap["last_cur_msg"], owned_msg_keys)
                else:
                    initial_disk_msg = _copy_msg_state(disk_s)
                    base_0_msg = self._build_initial_msg_base(initial_disk_msg)
                    owned_msg_keys = set()
                    prev_s = base_0_msg

                has_msg_change = not _msg_states_equal(cur_s, prev_s)
                if has_msg_change:
                    merged_msg_state = self._three_way_merge_msg_states(prev_s, disk_s, cur_s)
                    owned_msg_keys = self._update_owned_msg_keys(
                        owned_msg_keys, prev_s, cur_s, merged_msg_state, initial_disk_msg
                    )
                    if not _msg_states_equal(merged_msg_state, self._van_msg_state):
                        zblob = self._build_msbt_bytes_from_state(
                            merged_msg_state,
                            base_doc=disk_msg_doc if disk_msg_doc is not None else self.van_msg_doc,
                        )
                        expected_originals[dest_msg] = disk_msg_raw
                        writes.append((dest_msg, zblob))
                        new_msg_sha = hashlib.sha256(zblob).hexdigest()
                        counts["msg"] = 1
                    elif disk_msg_raw is not None:
                        expected_originals[dest_msg] = disk_msg_raw
                        unlinks.append(dest_msg)
                        new_msg_sha = None
                        counts["removed"] += 1
                else:
                    merged_msg_state = disk_s
            merged_msg_texts = merged_msg_state["texts"]

            # 3. Validate final Job.bin against target RomFS directory's effective Skill/Item/Person bins (P1-3)
            if job_has_diff and has_bin_change:
                t_sids, t_iids, t_pids = self._resolve_target_ids_for_gamedata_dir(data_root / "GameData")
                val = self.validate_for_export(
                    target_is_g0=False,
                    candidate_job=final_job_bf,
                    before_job=eff_disk_job_bf,
                    target_skill_ids=t_sids,
                    target_item_ids=t_iids,
                    target_person_ids=t_pids,
                    target_msg_texts=merged_msg_texts,
                )
                if val["errors"]:
                    raise ValueError("导出 RomFS 校验失败：\n" + "\n".join(f"- {e}" for e in val["errors"][:10]))

            for dest, _b in writes:
                self._ensure_not_vanilla_file(dest, "导出 RomFS Mod", van_inodes, protect_romfs=True)
            for dest in unlinks:
                self._ensure_not_vanilla_file(dest, "导出 RomFS Mod", van_inodes, protect_romfs=True)

            if writes or unlinks:
                mp.atomic_commit_files(writes, unlinks, expected_originals=expected_originals)

            self._exported_romfs_snapshots[dir_id] = {
                "initial_disk_job_bf": initial_disk_job_bf,
                "base_0_job_bf": base_0_job_bf,
                "owned_job_fields": owned_job_fields,
                "last_cur_job_bf": copy.deepcopy(self.cur_job),
                "job_sha": new_job_sha,
                "initial_disk_msg": initial_disk_msg,
                "base_0_msg": base_0_msg,
                "owned_msg_keys": owned_msg_keys,
                "last_cur_msg": _copy_msg_state(self._cur_msg_state()),
                "msg_sha": new_msg_sha,
            }
            return counts
