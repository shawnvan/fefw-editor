"""job_config_models.py - Shared constants, schema labels, field coercers, MSBT helpers, and row models."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
from pathlib import Path
import struct
from typing import Any

import fefw_core as core
import gamedata_bin as gb
import mod_session_base as msb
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
    return core.id_hash(text)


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
