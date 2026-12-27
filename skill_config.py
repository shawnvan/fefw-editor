"""skill_config.py - Skill.bin schema metadata, classification, range grids & cross-references."""
from __future__ import annotations

import copy
from dataclasses import dataclass
import json
import math
from pathlib import Path
import re
from typing import Any, Protocol

import fefw_core as core
import fefw_schema as schema
import gamedata_bin as gb
import msbt

_ARG_TAG_RE = re.compile(r"\{(\d+)\}")

SKILL_RANGE_ZH: dict[str, str] = {
    "RID_横３": "横排3格",
    "RID_横５": "横排5格",
    "RID_直線２": "直线2格",
    "RID_直線３": "直线3格",
    "RID_範囲１": "周围1格",
    "RID_範囲２": "周围2格",
    "RID_範囲３": "周围3格",
    "RID_菱形２": "菱形2格",
    "RID_扇形": "扇形范围",
    "RID_十字": "十字范围",
    "RID_単体": "单体",
    "RID_自分": "自身",
}

_BUILTIN_SKILL_ZH: dict[str, str] = {
    "SID_騎兵有効": "对骑兵有效",
    "SID_重装有効": "对重装有效",
    "SID_飛行有効": "对飞行有效",
    "SID_獣有効": "对兽有效",
    "SID_冥魔有効": "对冥魔有效",
    "SID_竜有効": "对龙有效",
    "SID_騎兵特効": "克制骑兵",
    "SID_重装特効": "克制重装",
    "SID_飛行特効": "克制飞行",
    "SID_獣特効": "克制兽",
    "SID_冥魔特効": "克制冥魔",
    "SID_竜特効": "克制龙",
    "SID_魔法攻撃効果": "视为魔法攻击",
    "SID_魔法防御効果": "以魔防结算伤害",
    "SID_物理防御効果": "以物防结算伤害",
    "SID_２連続攻撃": "2连续攻击",
    "SID_追撃禁止効果": "无法追击",
    "SID_戦技不能武器": "不可使用战技",
    "SID_移動不能攻撃": "命中后禁止移动",
    "SID_吸収": "吸血效果(回复造成伤害)",
    "SID_闇魔法": "暗魔法系",
    "SID_回復魔法": "回复魔法系",
    "SID_補助魔法": "辅助魔法系",
    "SID_壁配置": "可设置地形壁",
    "SID_壁配置[アナトリア]": "可设置地形壁(阿纳托利亚)",
    "SID_持ち替え対象": "允许战中切换装备",
    "SID_ゲスト": "客串单位禁止使用",
    "SID_騎乗禁止": "禁止骑乘时使用",
    "SID_強制後行効果": "强制后手攻击",
    "SID_強制反撃効果": "必定反击",
    "SID_手加減攻撃": "手下留情(不致死)",
    "SID_投擲槍": "可投掷枪",
    "SID_投擲斧": "可投掷斧",
    "SID_弓砲台": "弓炮台",
    "SID_魔砲台": "魔炮台",
    "SID_投石機": "投石机",
    "SID_崑崙魔法": "昆仑魔法",
    "SID_サラマンダー装備": "萨拉曼达装备限制",
    "SID_ツェルベロス装備": "刻耳柏洛斯装备限制",
    "SID_遺骸": "神之遗骸系武器",
    "SID_血印持ち": "需持有血印",
    "SID_アンスウェラー所持": "需持有应答者",
    "SID_SC00_09_瘴気無効": "第0部第9战瘴气无效",
    "SID_ダ・ミナの剣効果": "达·米纳剑效果",
    "SID_毒の剣効果": "毒剑效果",
    "SID_清めの剣効果": "净化剑效果",
    "SID_斬馬刀効果": "斩马刀效果",
    "SID_フリッサ効果": "芙莉莎效果",
    "SID_疾風の剣効果": "疾风剑效果",
    "SID_巨人の指輪効果": "巨人戒指效果",
    "SID_挑戦の宝珠効果": "挑战宝珠效果",
    "SID_海霊のお守り効果": "海灵护符效果",
    "SID_ガランの闇腕輪効果": "加兰暗手镯效果",
    "SID_アウロラの守護布効果": "欧若拉守护布效果",
    "SID_フォルタナ―の聖杖効果": "福尔塔纳圣杖效果",
    "SID_G0_TH_SpellGate_Fire": "黑魔法习得门(火焰系)",
    "SID_G0_TH_SpellGate_Miasma": "暗魔法习得门(瘴气系)",
    "SID_G0_TH_SpellGate_Heal": "白魔法习得门(回复系)",
    "SID_G0_TH_SpellEffect_MireHit": "命中后降物防效果(泥沼)",
    "SID_G0_TH_SpellEffect_SwarmHit": "命中后降速度效果(虫群)",
    "SID_G0_TH_SpellEffect_BansheeHit": "命中后降移动效果(女妖)",
    "SID_G0_TH_SpellEffect_IgnoreRes": "无视魔防(月神)",
    "SID_G0_TH_SpellEffect_BohrDamage": "命中时将敌人HP降至1",
    "SID_G0_TH_SpellEffect_TorchState": "照明状态效果",
    "SID_G0_TH_SpellEffect_WardState": "魔防提升状态效果",
    "SID_G0_TH_WeaponEffect_InitiatingDouble": "主动攻击时2连续攻击",
    "SID_G0_TH_WeaponEffect_Regen10": "每回合回复10%HP",
    "SID_G0_TH_WeaponEffect_Regen15": "每回合回复15%HP",
    "SID_G0_TH_WeaponEffect_Recoil5": "战斗后自身受到5点反伤",
    "SID_G0_TH_WeaponEffect_Recoil10": "战斗后自身受到10点反伤",
    "SID_G0_TH_WeaponEffect_RelicRecoil": "非纹章持有者战后受到反伤",
    "SID_G0_TH_WeaponEffect_Poison": "攻击命中时附加中毒",
    "SID_G0_TH_WeaponEffect_CreatorRange": "天帝霸剑远距离形态",
}

CREST_CONDITION_MAP: dict[int, tuple[str, str]] = {
    2030: ("SID_G0_TH_Crest_Ernest", "艾尔内斯特之纹章"),
    2031: ("SID_G0_TH_Crest_Macuil", "玛库伊尔之纹章"),
    2032: ("SID_G0_TH_Crest_Seiros", "赛罗司之纹章"),
    2033: ("SID_G0_TH_Crest_Dominic", "多米尼克之纹章"),
    2034: ("SID_G0_TH_Crest_Fraldarius", "伏拉鲁达力乌斯之纹章"),
    2035: ("SID_G0_TH_Crest_Noa", "诺亚之纹章"),
    2036: ("SID_G0_TH_Crest_Cethleann", "希思琳之纹章"),
    2037: ("SID_G0_TH_Crest_Daphnel", "达夫纳尔之纹章"),
    2038: ("SID_G0_TH_Crest_Blaiddyd", "布雷达德之纹章"),
    2039: ("SID_G0_TH_Crest_Gloucester", "古罗斯塔尔之纹章"),
    2040: ("SID_G0_TH_Crest_Goneril", "哥纳利尔之纹章"),
    2041: ("SID_G0_TH_Crest_Cichol", "奇霍尔之纹章"),
    2042: ("SID_G0_TH_Crest_Aubin", "奥班之纹章"),
    2043: ("SID_G0_TH_Crest_Gautier", "戈迪耶之纹章"),
    2044: ("SID_G0_TH_Crest_Indech", "印迪哈之纹章"),
    2045: ("SID_G0_TH_Crest_Beast", "兽之纹章"),
    2046: ("SID_G0_TH_Crest_Charon", "卡隆之纹章"),
    2047: ("SID_G0_TH_Crest_Timotheos", "提默特之纹章"),
    2048: ("SID_G0_TH_Crest_Riegan", "里刚之纹章"),
    2049: ("SID_G0_TH_Crest_Chevalier", "修巴利耶之纹章"),
    2050: ("SID_G0_TH_Crest_Lamine", "拉弥努之纹章"),
    2051: ("SID_G0_TH_Crest_Flames", "炎之纹章"),
}


def _decode_arg_text(doc: msbt.MsbtDocument, label: str) -> str:
    if not label or label not in doc.labels:
        return ""
    idx = doc.labels[label]
    if not (0 <= idx < len(doc.txt_entries)):
        return ""
    blob = doc.txt_entries[idx]
    if doc.utf16:
        return doc._decode_entry(blob).replace("\ue201", "～")
    try:
        return msbt._utf8_argument_template(blob).strip().replace("\ue201", "～")
    except ValueError:
        return doc._decode_entry(blob).replace("\ue201", "～")


def _has_cjk(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


def format_help_preview(template: str, args: list[str]) -> str:
    if not template:
        return ""
    try:
        return _ARG_TAG_RE.sub(
            lambda m: args[int(m.group(1))] if int(m.group(1)) < len(args) else m.group(0),
            template,
        ).replace("\n", " ")
    except Exception:
        return template.replace("\n", " ")


def coerce_field_value(ftype: str, raw: Any) -> Any:
    """Validate and coerce an edited field value according to its FieldDef ftype."""
    if ftype in ("u8", "b8"):
        v = int(raw, 0) if isinstance(raw, str) else int(raw)
        if not (0 <= v <= 0xFF):
            raise ValueError(f"{ftype} 必须在 0..255 之间，当前为 {v}")
        return v
    if ftype == "s8":
        v = int(raw)
        if not (-128 <= v <= 127):
            raise ValueError(f"s8 必须在 -128..127 之间，当前为 {v}")
        return v
    if ftype in ("u16", "b16"):
        v = int(raw, 0) if isinstance(raw, str) else int(raw)
        if not (0 <= v <= 0xFFFF):
            raise ValueError(f"{ftype} 必须在 0..65535 之间，当前为 {v}")
        return v
    if ftype == "s16":
        v = int(raw)
        if not (-32768 <= v <= 32767):
            raise ValueError(f"s16 必须在 -32768..32767 之间，当前为 {v}")
        return v
    if ftype in ("u32", "b32", "color"):
        v = int(raw, 0) if isinstance(raw, str) else int(raw)
        if not (0 <= v <= 0xFFFFFFFF):
            raise ValueError(f"{ftype} 必须在 0..0xFFFFFFFF 之间，当前为 {v}")
        return v
    if ftype in ("s32", "int"):
        v = int(raw)
        if not (-0x80000000 <= v <= 0x7FFFFFFF):
            raise ValueError(f"{ftype} 超出 32 位有符号整数范围: {v}")
        return v
    if ftype in ("float", "f32"):
        v = float(raw)
        if not math.isfinite(v):
            raise ValueError(f"{ftype} 必须是有限浮点数: {raw}")
        return v
    if ftype == "bool":
        if isinstance(raw, str):
            return raw.strip().lower() in ("1", "true", "yes", "on")
        return bool(raw)
    if ftype in ("string", "data", "ref"):
        return str(raw).strip()
    if ftype in ("string[]", "data[]"):
        if isinstance(raw, list):
            return [str(x).strip() for x in raw if str(x).strip()]
        return [x.strip() for x in str(raw).replace("，", ",").split(",") if x.strip()]
    if ftype in ("string[,]", "data[,]"):
        return parse_2d_skill_list(raw)
    if ftype in ("u8[]", "s8[]", "u16[]", "s16[]", "s32[]", "f32[]"):
        elem_t = ftype[:-2]
        if isinstance(raw, list):
            return [coerce_field_value(elem_t, x) for x in raw]
        parts = [x.strip() for x in str(raw).replace("，", ",").split(",") if x.strip()]
        return [coerce_field_value(elem_t, x) for x in parts]
    return raw

SKILL_KIND_LABELS: dict[int, str] = {
    0: "内部/效果标记",
    1: "一般/兵种/个人特技",
    2: "战技/武器技",
    3: "冥炎战技/觉醒技",
    4: "特殊范围反击",
    5: "计略",
    6: "魔物战技",
    7: "异常/状态效果",
    8: "天冠/加护效果",
    10: "纹章/天赋被动",
    11: "辅助/探索/指令",
    12: "骑乘/移动特技",
    13: "行动限制状态",
}

SKILL_FILTER_CATEGORIES: tuple[str, ...] = (
    "全部",
    "仅 Mod 新增/修改",
    "未保存修改",
    "一般/兵种/个人特技",
    "战技/武器技",
    "冥炎战技/觉醒技",
    "计略",
    "纹章/天赋被动",
    "异常/状态效果",
    "天冠/加护效果",
    "骑乘/移动特技",
    "辅助/探索/指令",
    "魔物/特殊反击",
    "内部/效果标记",
)


def classify_skill(key: str, kind: int) -> tuple[str, str]:
    """Return (filter_category, display_label) for a Skill.bin entry."""
    lbl = SKILL_KIND_LABELS.get(kind, f"类型 {kind}")
    if kind in (4, 6):
        return "魔物/特殊反击", lbl
    if kind in (1, 2, 3, 5, 7, 8, 10, 11, 12, 13):
        return lbl, lbl
    if kind == 0:
        return "内部/效果标记", lbl
    return "内部/效果标记", lbl


SKILL_TIMING_LABELS: dict[int, str] = {
    0: "常驻/无特定时机",
    1: "属性面板/基础判定",
    2: "装备/战斗数值计算",
    3: "战斗中(回避/条件触发)",
    4: "主动发起指令/命中判定",
    5: "战技发动时",
    6: "特效/克制判定",
    7: "必中/回避无效判定",
    8: "攻击破坏地形/壁",
    11: "回避后反制",
    12: "特殊动作赋予",
    13: "行动中换装",
    14: "强制全员必中/回避",
    15: "回合开始/自动结算",
    16: "敌方回合首次战斗",
    17: "攻击命中触发事件",
    18: "不致死(手下留情)",
    19: "解除状态",
    20: "发动必杀时",
    21: "行动后清除瘴气",
}

SKILL_TARGET_LABELS: dict[int, str] = {
    0: "自身/全局",
    1: "敌方/交战对象",
    3: "自身(常用)",
    7: "周围/友军条件",
}

SKILL_COMPARE_LABELS: dict[int, str] = {
    0: "0 - 无/始终成立",
    1: "1 - 等于 (==)",
    2: "2 - 不等于 (!=)",
    3: "3 - 大于 (>)",
    4: "4 - 大于等于 (>=)",
    5: "5 - 小于 (<)",
    6: "6 - 小于等于 (<=)",
}

SKILL_STANCE_LABELS: dict[int, str] = {
    0: "0 - 不限立场",
    1: "1 - 携带/可换装",
    2: "2 - 敌方先攻/后发制人",
    3: "3 - 先制追击",
    4: "4 - 先制反击",
}

SKILL_ACTION_LABELS: dict[int, str] = {
    0: "0 - 不限",
    1: "1 - 攻击行动",
    2: "2 - 特殊/冥炎强化",
}

SKILL_SELECT_METHOD_LABELS: dict[int, str] = {
    0: "0 - 被动/无选择",
    1: "1 - 单体目标(战技/攻击)",
    2: "2 - 固定范围/直线",
    3: "3 - 广域范围指定",
    4: "4 - 特殊指令范围",
}

SKILL_SELECT_TARGET_LABELS: dict[int, str] = {
    0: "0 - 无",
    1: "1 - 敌人",
    2: "2 - 全体/特殊",
    3: "3 - 自身/全范围",
    4: "4 - 我方/友军",
    6: "6 - 地形/格子",
}

SKILL_EFFECT_TARGET_LABELS: dict[int, str] = {
    0: "0 - 特殊/无",
    1: "1 - 对手",
    2: "2 - 全体",
    3: "3 - 自身(默认)",
    4: "4 - 我方",
}

SKILL_EFFECT_LABELS: dict[int, str] = {
    0: "无特殊程序效果",
    1: "武器/攻击有效",
    2: "武器/攻击特効",
    3: "射程变化",
    4: "魔法使用次数变化",
    5: "可装备战技槽位增加",
    7: "攻击附加异常/干扰",
    8: "魔法范围攻击",
    9: "战后 HP 回复",
    10: "回合开始 HP 增减(%)",
    11: "库存/特殊计数",
    12: "范围再行动(舞)",
    13: "影渡(传送转移)",
    15: "影缝(转移攻击)",
    16: "重突进(移动攻击)",
    17: "连续攻击次数",
    18: "伤害减免(%)",
    19: "特定条件触发效果",
    20: "回复/治疗",
    21: "体格/兵种限制",
    22: "伤害吸血(%)",
    23: "手下留情(最低留1HP)",
    24: "禁止装备某类武器",
    25: "冥炎地形减伤",
    26: "秘剑效果",
    27: "地形移动消耗调整",
    28: "召唤单位",
    29: "装备重量减轻(%)",
    30: "位置互换(替换)",
    31: "解除特定状态",
    32: "单发再移动",
    33: "天门效果",
    34: "圣焰槽变化",
    35: "战斗中换装",
    36: "障壁回复",
    39: "计策使用次数增加",
    40: "猛攻使用次数增加",
    41: "击破经验加成",
    42: "设置不可通行地形",
    43: "范围预览显示",
    44: "召唤物寿命",
    45: "探索成功率加成",
    46: "掌握追加指令",
    47: "命中率固定",
    48: "必杀固定加成",
    49: "受到冥魔攻击概率减伤",
    50: "必杀伤害加成",
    51: "受击固定减伤",
}

SKILL_DISPLAY_BITS: list[tuple[int, str]] = [
    (0, "bit0 (列表/状态显示)"),
    (1, "bit1 (战斗预测显示)"),
    (2, "bit2 (常规可见)"),
    (3, "bit3 (单位面板显示)"),
    (4, "bit4 (地形/光环效果)"),
    (5, "bit5 (触发效果显示)"),
    (7, "bit7 (异常状态栏)"),
    (9, "bit9 (冥炎战技)"),
    (11, "bit11 (战技图标)"),
    (12, "bit12 (演出效果)"),
]

SKILL_COMBAT_FLAT_FIELDS: list[tuple[str, str]] = [
    ("物攻", "物攻"),
    ("魔攻", "魔攻"),
    ("物防", "物防"),
    ("魔防", "魔防"),
    ("命中", "命中"),
    ("回避", "回避"),
    ("必殺", "必杀"),
    ("必避", "必杀回避"),
    ("攻速", "攻速"),
]

SKILL_COMBAT_MUL_FIELDS: list[tuple[str, str]] = [
    ("物攻#2", "物攻倍率"),
    ("魔攻#2", "魔攻倍率"),
    ("物防#2", "物防倍率"),
    ("魔防#2", "魔防倍率"),
    ("命中#2", "命中倍率"),
    ("回避#2", "回避倍率"),
    ("必殺#2", "必杀倍率"),
    ("必避#2", "必避倍率"),
    ("攻速#2", "攻速倍率"),
]

SKILL_STAT_FLAT_FIELDS: list[tuple[str, str]] = [
    ("HP", "HP"),
    ("力", "力量"),
    ("魔力", "魔力"),
    ("技", "技巧"),
    ("速さ", "速度"),
    ("幸運", "幸运"),
    ("守備", "防守"),
    ("魔防#3", "魔防"),
    ("魅力", "魅力"),
    ("視界", "视界"),
    ("移動", "移动"),
]

SKILL_STAT_MUL_FIELDS: list[tuple[str, str]] = [
    ("HP#2", "HP倍率"),
    ("力#2", "力量倍率"),
    ("魔力#2", "魔力倍率"),
    ("技#2", "技巧倍率"),
    ("速さ#2", "速度倍率"),
    ("幸運#2", "幸运倍率"),
    ("守備#2", "防守倍率"),
    ("魔防#4", "魔防倍率"),
    ("魅力#2", "魅力倍率"),
    ("視界#2", "视界倍率"),
    ("移動#2", "移动倍率"),
]

SKILL_GROWTH_STAT_FIELDS: list[tuple[str, str]] = [
    ("HP#4", "HP成长补正"),
    ("力#4", "力量成长补正"),
    ("魔力#4", "魔力成长补正"),
    ("技#4", "技巧成长补正"),
    ("速さ#4", "速度成长补正"),
    ("幸運#4", "幸运成长补正"),
    ("守備#4", "防守成长补正"),
    ("魔防#6", "魔防成长补正"),
    ("魅力#4", "魅力成长补正"),
    ("視界#4", "视界#4"),
    ("移動#4", "移动#4"),
]

SKILL_SUB_STAT_FIELDS: list[tuple[str, str]] = [
    ("HP#3", "HP#3"),
    ("力#3", "力量#3"),
    ("魔力#3", "魔力#3"),
    ("技#3", "技巧#3"),
    ("速さ#3", "速度#3"),
    ("幸運#3", "幸运#3"),
    ("守備#3", "防守#3"),
    ("魔防#5", "魔防#5"),
    ("魅力#3", "魅力#3"),
    ("視界#3", "视界#3"),
    ("移動#3", "移动#3"),
]

SKILL_LINKED_SINGLE_FIELDS: list[tuple[str, str, str]] = [
    ("強化スキル", "上位强化特技 (+)", "skill"),
    ("バーストスキル", "觉醒/爆发派生技", "skill"),
    ("耐性スキル", "对应耐性特技", "skill"),
    ("増強無効化", "增强失效标记", "skill"),
    ("継続行動条件", "持续行动条件", "skill"),
    ("配置条件", "地形配置条件", "skill"),
    ("強制装備", "强制装备武器", "item"),
    ("強化素材", "强化所需素材", "item"),
    ("伝授素材", "传授所需素材", "item"),
    ("効果範囲", "效果范围 (RID_*)", "range"),
    ("表示範囲", "显示范围 (RID_*)", "range"),
    ("変身先", "变身目标兵种/形态", "raw"),
    ("召喚対象", "召唤目标 (PID_*)", "raw"),
    ("戦闘モーション", "战斗动作组", "raw"),
    ("BMAPモーション", "大地图动作组", "raw"),
]

SKILL_LINKED_ARRAY_FIELDS: list[tuple[str, str, str]] = [
    ("同時習得スキル", "同时习得/子效果特技", "skill"),
    ("付与効果スキル", "命中/触发赋予状态特技", "skill"),
    ("配置地形", "配置地形列表 (TID_*)", "raw"),
    ("必要フラグ", "所需全局标记", "raw"),
    ("無効フラグ", "禁用全局标记", "raw"),
]

SKILL_LINKED_2D_FIELDS: list[tuple[str, str]] = [
    ("必要スキル", "所需前置特技 (组内&/组间,)"),
    ("無効スキル", "无效化/互斥特技 (组内&/组间,)"),
    ("必要スキル#2", "所需前置特技#2 (组内&/组间,)"),
    ("無効スキル#2", "无效化特技#2 (组内&/组间,)"),
]

SKILL_ASSET_FIELDS: list[tuple[str, str]] = [
    ("発動エフェクト", "发动特效"),
    ("発射(移動)エフェクト", "发射/移动特效"),
    ("着弾エフェクト", "着弹特效"),
    ("命中エフェクト", "命中特效"),
    ("血印エフェクト", "血印特效"),
    ("演出識別子", "演出标识符"),
    ("コンバット導入音", "战斗切入音效"),
    ("演出ボイス", "演出语音"),
    ("発動サウンド", "发动音效"),
    ("状態エフェクト", "状态特效"),
    ("状態アイコン", "状态图标"),
    ("表示アイコン", "显示图标"),
    ("使用済フラグ", "已使用标记"),
    ("消費済みフラグ", "已消耗标记"),
]

SKILL_FIELD_ZH: dict[str, str] = {
    "名前": "名称文本键",
    "引数": "名称参数",
    "ヘルプ": "说明文本键",
    "引数0": "说明参数列表",
    "変数": "变量名",
    "コマンド名": "指令文本键",
    "無効警告": "禁用警告文本键",
    "使用通知": "使用通知文本键",
    "種類": "特技分类",
    "選択方法": "选择方式",
    "選択対象": "选择目标",
    "選択許可": "选择许可",
    "習得優先": "习得优先级",
    "排他習得": "互斥习得",
    "装備判定": "装备判定",
    "装備優先": "装备优先级",
    "表示優先": "显示优先级",
    "選択実行": "选择即执行",
    "実行順": "执行顺序",
    "タイミング": "触发时机",
    "立場": "攻防立场",
    "行動": "行动类型",
    "対象": "条件1目标",
    "引数１": "条件1参数1",
    "比較": "条件1比较方式",
    "引数２": "条件1参数2",
    "対象#2": "条件2目标",
    "引数１#2": "条件2参数1",
    "比較#2": "条件2比较方式",
    "引数２#2": "条件2参数2",
    "必要スキル": "所需前置特技",
    "無効スキル": "互斥/失效特技",
    "増強無効化": "增强无效化",
    "必要スキル#2": "所需前置特技#2",
    "無効スキル#2": "互斥/失效特技#2",
    "必要フラグ": "所需全局标记",
    "無効フラグ": "禁止全局标记",
    "有効行動": "有效行动掩码",
    "効果": "程序效果码",
    "値": "效果数值数组",
    "効果対象": "效果作用对象",
    "回数": "使用次数",
    "耐久消費": "战技耐久消耗",
    "HP消費": "HP消耗",
    "汚染値": "冥炎污染值",
    "支援値": "支援点数",
    "内射程": "最小射程",
    "外射程": "最大射程",
    "サイズ": "大小/尺寸",
    "重複数": "可叠加次数",
    "基礎経験": "基础经验",
    "固定経験": "固定经验",
    "周期": "触发周期",
    "寿命": "持续回合(寿命)",
    "変化": "变化类型",
    "継続行動条件": "持续行动条件",
    "攻撃": "攻击属性掩码",
    "物攻": "物攻补正",
    "魔攻": "魔攻补正",
    "物防": "物防补正",
    "魔防": "魔防补正",
    "命中": "命中补正",
    "回避": "回避补正",
    "必殺": "必杀补正",
    "必避": "必杀回避补正",
    "攻速": "攻速补正",
    "物攻#2": "物攻倍率",
    "魔攻#2": "魔攻倍率",
    "物防#2": "物防倍率",
    "魔防#2": "魔防倍率",
    "命中#2": "命中倍率",
    "回避#2": "回避倍率",
    "必殺#2": "必杀倍率",
    "必避#2": "必避倍率",
    "攻速#2": "攻速倍率",
    "HP": "HP补正",
    "力": "力量补正",
    "魔力": "魔力补正",
    "技": "技巧补正",
    "速さ": "速度补正",
    "幸運": "幸运补正",
    "守備": "防守补正",
    "魔防#3": "魔防补正",
    "魅力": "魅力补正",
    "視界": "视界补正",
    "移動": "移动补正",
    "HP#2": "HP倍率",
    "力#2": "力量倍率",
    "魔力#2": "魔力倍率",
    "技#2": "技巧倍率",
    "速さ#2": "速度倍率",
    "幸運#2": "幸运倍率",
    "守備#2": "防守倍率",
    "魔防#4": "魔防倍率",
    "魅力#2": "魅力倍率",
    "視界#2": "视界倍率",
    "移動#2": "移动倍率",
    "HP#3": "HP补正#3",
    "力#3": "力量补正#3",
    "魔力#3": "魔力补正#3",
    "技#3": "技巧补正#3",
    "速さ#3": "速度补正#3",
    "幸運#3": "幸运补正#3",
    "守備#3": "防守补正#3",
    "魔防#5": "魔防补正#5",
    "魅力#3": "魅力补正#3",
    "視界#3": "视界补正#3",
    "移動#3": "移动补正#3",
    "HP#4": "HP成长补正",
    "力#4": "力量成长补正",
    "魔力#4": "魔力成长补正",
    "技#4": "技巧成长补正",
    "速さ#4": "速度成长补正",
    "幸運#4": "幸运成长补正",
    "守備#4": "防守成长补正",
    "魔防#6": "魔防成长补正",
    "魅力#4": "魅力成长补正",
    "視界#4": "视界补正#4",
    "移動#4": "移动补正#4",
    "同時習得スキル": "同时习得特技",
    "付与効果スキル": "赋予效果特技",
    "耐性スキル": "耐性特技",
    "バーストスキル": "爆发派生特技",
    "バースト閾値": "爆发阈值",
    "強制装備": "强制装备",
    "変身先": "变身目标",
    "効果範囲": "效果范围",
    "表示範囲": "显示范围",
    "範囲近": "近距离范围",
    "範囲遠": "远距离范围",
    "配置確率": "地形配置概率",
    "配置条件": "地形配置条件",
    "配置地形": "配置地形",
    "召喚対象": "召唤目标",
    "召喚人数": "召唤人数",
    "強化スキル": "强化目标特技",
    "強化素材": "强化素材",
    "素材数": "强化素材数",
    "伝授素材": "传授素材",
    "素材数#2": "传授素材数",
    "表示": "显示掩码",
    "発動エフェクト": "发动特效",
    "発射(移動)エフェクト": "发射/移动特效",
    "着弾エフェクト": "着弹特效",
    "命中エフェクト": "命中特效",
    "血印エフェクト": "血印特效",
    "演出識別子": "演出识别符",
    "戦闘モーション": "战斗动作",
    "BMAPモーション": "大地图动作",
    "コンバット導入音": "战斗切入音",
    "演出ボイス": "演出语音",
    "発動サウンド": "发动音效",
    "状態エフェクト": "状态特效",
    "状態アイコン": "状态图标",
    "表示アイコン": "显示图标",
    "使用済フラグ": "使用后标记",
    "消費済みフラグ": "消耗后标记",
}

BLESSING_FIELD_ZH: dict[str, str] = {
    "名前": "名称文本键",
    "アニメ名": "动画类型名",
    "謁見条件": "首次谒见标记",
    "通常フェイス": "通常立绘/头像",
    "未謁見フェイス": "未谒见头像",
    "ノーマル": "发动消耗·普通(白沙)",
    "ハード": "发动消耗·困难(白沙)",
    "ルナティック": "发动消耗·超难(白沙)",
    "発動エフェクト": "发动特效",
    "レベル１": "Lv.1 加护特技",
    "経験１": "Lv.1 所需侍奉经验",
    "レベル２": "Lv.2 加护特技",
    "経験２": "Lv.2 所需侍奉经验",
    "レベル３": "Lv.3 加护特技",
    "経験３": "Lv.3 所需侍奉经验",
}


@dataclass
class SkillRowStatus:
    row_idx: int
    key: str
    zh_name: str
    filter_cat: str
    kind_label: str
    origin_status: str  # "vanilla" | "mod_added" | "mod_modified"
    session_edited: bool
    source_file: str = "Skill.bin"


def format_2d_skill_list(groups: Any) -> str:
    """Format a `data[,]` / `string[,]` 2D array losslessly as `A & B, C`."""
    if not isinstance(groups, list) or not groups:
        return ""
    out_groups: list[str] = []
    for grp in groups:
        if isinstance(grp, list):
            parts = [str(x).strip() for x in grp if str(x).strip()]
            if parts:
                out_groups.append(" & ".join(parts))
        elif str(grp).strip():
            out_groups.append(str(grp).strip())
    return ", ".join(out_groups)


def parse_2d_skill_list(raw_val: Any) -> list[list[str]]:
    """Parse a `data[,]` / `string[,]` input (`A & B, C` or JSON `[["A","B"],["C"]]`)."""
    if isinstance(raw_val, list):
        out: list[list[str]] = []
        for grp in raw_val:
            if isinstance(grp, list):
                items = [str(x).strip() for x in grp if str(x).strip()]
                if items:
                    out.append(items)
            elif str(grp).strip():
                out.append([str(grp).strip()])
        return out

    text = str(raw_val).strip()
    if not text:
        return []
    if text.startswith("["):
        parsed = json.loads(text)
        if not isinstance(parsed, list):
            raise ValueError("二维列表 JSON 必须是数组")
        return parse_2d_skill_list(parsed)

    sep_outer = "|" if "|" in text else (";" if ";" in text else ("；" if "；" in text else ","))
    if sep_outer != ",":
        raw_groups = [g.strip() for g in text.split(sep_outer) if g.strip()]
        out_list: list[list[str]] = []
        for g in raw_groups:
            items = [x.strip() for x in g.replace("，", ",").replace("&", ",").split(",") if x.strip()]
            if items:
                out_list.append(items)
        return out_list

    raw_groups = [g.strip() for g in text.replace("，", ",").split(",") if g.strip()]
    result: list[list[str]] = []
    for g in raw_groups:
        items = [x.strip() for x in g.split("&") if x.strip()]
        if items:
            result.append(items)
    return result


def parse_range_grid(group: gb.Group) -> dict[str, Any]:
    """Summarize a `範囲` group (`RID_*`) into grid dimensions and cell matrix."""
    rows = [list(r.values.get("範囲", []) or []) for r in group.rows]
    height = len(rows)
    width = max((len(r) for r in rows), default=0)
    center: tuple[int, int] | None = None
    active_cells: list[tuple[int, int, int]] = []
    for y, r in enumerate(rows):
        for x, v in enumerate(r):
            iv = int(v)
            if iv == 1 and center is None:
                center = (x, y)
            if iv != 0:
                active_cells.append((x, y, iv))
    return {
        "name": group.name,
        "width": width,
        "height": height,
        "rows": rows,
        "center": center,
        "active_count": len(active_cells),
    }


_SKILL_REF_FILES_SET = frozenset(schema.SKILL_REF_FILES_CORE)
_SKILL_REF_SPECS_BY_FILE: dict[str, dict[str, tuple[schema.FieldRefSpec, ...]]] = {}
for _spec in schema.MERGE_CONFIRMED_REF_SPECS:
    if _spec.target_kind != "SID" or _spec.file not in _SKILL_REF_FILES_SET:
        continue
    _by_tbl = _SKILL_REF_SPECS_BY_FILE.setdefault(_spec.file, {})
    _by_tbl[_spec.table] = _by_tbl.get(_spec.table, ()) + (_spec,)


def extract_bin_skill_refs(bf: gb.BinFile | None, fname: str) -> set[str]:
    """Return all non-empty skill SIDs referenced by a single `.bin` file."""
    if bf is None or fname not in _SKILL_REF_FILES_SET:
        return set()
    by_table = _SKILL_REF_SPECS_BY_FILE.get(fname)
    if not by_table:
        return set()
    refs: set[str] = set()
    for tbl_name, specs in by_table.items():
        tbl = bf.table(tbl_name)
        if tbl is None:
            continue
        if fname == "Person.bin":
            def _collect_nested_sids(val: Any) -> None:
                if isinstance(val, str):
                    if val and val != "SID_無し":
                        refs.add(val)
                elif isinstance(val, (list, tuple)):
                    for elem in val:
                        _collect_nested_sids(elem)

            for r in tbl.rows:
                for spec in specs:
                    _collect_nested_sids(r.values.get(spec.field))
        elif fname == "Growth.bin":
            rows = [r for grp in tbl.groups for r in grp.rows] if tbl.kind == 2 else tbl.rows
            for r in rows:
                for spec in specs:
                    sid = r.values.get(spec.field)
                    if sid and str(sid) != "SID_無し":
                        refs.add(str(sid))
        elif fname == "Costume.bin":
            for r in tbl.rows:
                for spec in specs:
                    sid = r.values.get(spec.field)
                    if sid and str(sid) != "SID_無し":
                        refs.add(str(sid))
        else:
            for r in tbl.rows:
                v = r.values
                for spec in specs:
                    if spec.value_kind == "scalar":
                        sid = v.get(spec.field)
                        if sid and (not spec.ignore_self_key or sid != r.key):
                            refs.add(str(sid))
                    elif spec.value_kind == "list1d":
                        for sid in (v.get(spec.field) or []):
                            if sid and (not spec.ignore_self_key or sid != r.key):
                                refs.add(str(sid))
                    elif spec.value_kind == "list2d":
                        for grp in (v.get(spec.field) or []):
                            if isinstance(grp, list):
                                for sid in grp:
                                    if sid and (not spec.ignore_self_key or sid != r.key):
                                        refs.add(str(sid))
    return refs


class _SkillRefSessionLike(Protocol):
    """Structural session contract required by `_build_skill_ref_index` and `find_skill_references`."""

    mod_gd: Path | None
    cur_bf: gb.BinFile | None
    cur_legion_bf: gb.BinFile | None
    cur_skill_bf: gb.BinFile | None
    _person_rows: dict[str, Any]
    _person_msgs: dict[str, str]
    _skill_ref_cache: dict[str, dict[str, list[tuple[str, str]]]]
    _skill_ref_cache_rev: Any

    def items_table(self) -> gb.Table | None: ...
    def legion_table(self) -> gb.Table | None: ...
    def skill_table(self) -> gb.Table | None: ...
    def skill_blessing_table(self) -> gb.Table | None: ...
    def item_name(self, iid: str) -> str: ...
    def legion_name(self, lid: str) -> str: ...
    def skill_name(self, sid: str) -> str: ...
    def skill_msg_text(self, label: str) -> str: ...


def _build_skill_ref_index(
    session: _SkillRefSessionLike,
    *,
    extra_gd_dir: Path | None = None,
    candidate_bins: dict[str, gb.BinFile] | None = None,
) -> dict[str, dict[str, list[tuple[str, str]]]]:
    """Build a lightweight reverse index of skill references across live + on-disk bins."""
    index: dict[str, dict[str, list[tuple[str, str]]]] = {}

    def _entry(sid: str) -> dict[str, list[tuple[str, str]]]:
        ent = index.get(sid)
        if ent is None:
            ent = {"items": [], "legions": [], "persons": [], "skills": [], "blessings": []}
            index[sid] = ent
        return ent

    mod_gd = getattr(session, "mod_gd", None)
    mod_gd_res = mod_gd.resolve() if (mod_gd is not None and mod_gd.is_dir()) else None
    gd_dirs: list[Path] = []
    seen_gd: set[Path] = set()
    for d in (mod_gd, extra_gd_dir):
        if d is not None and d.is_dir():
            rd = d.resolve()
            if rd not in seen_gd:
                seen_gd.add(rd)
                gd_dirs.append(d)

    base_shas: dict[str, str | None] = getattr(session, "_base_disk_sha", {})
    sha_fn = getattr(session, "_file_sha256_hex", None)

    def _disk_matches_session_baseline(fname: str) -> bool:
        if mod_gd is None or not base_shas or not callable(sha_fn):
            return False
        return sha_fn(mod_gd / fname) == base_shas.get(fname)

    def _will_session_save(fname: str) -> bool:
        if fname == "Item.bin":
            return bool(getattr(session, "_item_dirty", False)) and session.cur_bf is not None
        if fname == "Legion.bin":
            return bool(getattr(session, "_legion_dirty", False)) and session.cur_legion_bf is not None
        if fname == "Skill.bin":
            return bool(getattr(session, "_skill_dirty", False)) and session.cur_skill_bf is not None
        return False

    def _disk_bins(fname: str, *, session_owned: bool = False) -> list[gb.BinFile]:
        out: list[gb.BinFile] = []
        if candidate_bins and fname in candidate_bins:
            out.append(candidate_bins[fname])
        if candidate_bins is not None and fname in ("Item.bin", "Legion.bin", "Skill.bin"):
            # Target export checks provide explicit final candidate bins for this session's files
            return out
        skip_mod_gd = session_owned and _will_session_save(fname) and _disk_matches_session_baseline(fname)
        for gd in gd_dirs:
            if skip_mod_gd and mod_gd_res is not None and gd.resolve() == mod_gd_res:
                continue
            p = gd / fname
            if p.is_file():
                try:
                    out.append(gb.read_bin(p))
                except Exception:
                    pass
        return out

    def _append_grouped_hits(
        bucket: str,
        raw_hits: list[tuple[str, str, str]],
    ) -> None:
        # raw_hits items: (sid, row_key, label) -> merge labels preserving order without duplicates
        grouped: dict[tuple[str, str], list[str]] = {}
        for sid, rkey, lbl in raw_hits:
            lst = grouped.setdefault((sid, rkey), [])
            if lbl not in lst:
                lst.append(lbl)
        for (sid, rkey), labels in grouped.items():
            _entry(sid)[bucket].append((rkey, ", ".join(labels)))

    # 1. Item.bin (live session + external/unowned disk or candidate target)
    item_raw_hits: list[tuple[str, str, str]] = []
    item_tables = [session.items_table()]
    for bf in _disk_bins("Item.bin", session_owned=True):
        itbl = bf.table("アイテム")
        if itbl is not None:
            item_tables.append(itbl)
    for itbl in item_tables:
        if itbl is None:
            continue
        for r in itbl.rows:
            u_sid = r.values.get("使用スキル")
            if u_sid:
                item_raw_hits.append((str(u_sid), r.key, "使用战技"))
            for fld, lbl in (
                ("装備スキル", "装备特技"),
                ("所持スキル", "持有特技"),
                ("付与スキル", "赋予特技"),
                ("解除スキル", "解除特技"),
                ("必要スキル", "必要特技"),
                ("禁止スキル", "禁止特技"),
            ):
                for sid in (r.values.get(fld) or []):
                    if sid:
                        item_raw_hits.append((str(sid), r.key, lbl))
    _append_grouped_hits("items", item_raw_hits)

    # 2. Legion.bin (live session + external/unowned disk or candidate target)
    legion_raw_hits: list[tuple[str, str, str]] = []
    legion_tables = [session.legion_table()]
    for bf in _disk_bins("Legion.bin", session_owned=True):
        ltbl = bf.table("軍団兵")
        if ltbl is not None:
            legion_tables.append(ltbl)
    for ltbl in legion_tables:
        if ltbl is None:
            continue
        for r in ltbl.rows:
            g_sid = r.values.get("計略")
            if g_sid:
                legion_raw_hits.append((str(g_sid), r.key, "计略"))
            for sid in (r.values.get("追加スキル") or []):
                if sid:
                    legion_raw_hits.append((str(sid), r.key, "追加特技"))
    _append_grouped_hits("legions", legion_raw_hits)

    # 3. Person.bin (live companion sessions + on-disk)
    person_row_sources: list[dict[str, Any]] = []
    provider = getattr(session, "_live_companion_bins_provider", None)
    live_person_bfs: list[gb.BinFile] = []
    if callable(provider):
        try:
            live_bins, _ = provider()
            raw_live = live_bins.get("Person.bin")
            if isinstance(raw_live, (list, tuple)):
                live_person_bfs = [bf for bf in raw_live if bf is not None]
            elif raw_live is not None:
                live_person_bfs = [raw_live]
        except Exception:
            live_person_bfs = []
    if live_person_bfs:
        for live_bf in live_person_bfs:
            ptbl = live_bf.table("個人")
            if ptbl:
                person_row_sources.append({r.key: r for r in ptbl.rows if r.key})
    else:
        person_row_sources.append(session._person_rows)
    for bf in _disk_bins("Person.bin"):
        ptbl = bf.table("個人")
        if ptbl:
            person_row_sources.append({r.key: r for r in ptbl.rows if r.key})

    seen_person_hits: set[tuple[str, str]] = set()
    for p_rows in person_row_sources:
        for pid, prow in p_rows.items():
            for fld, lbl in (
                ("強制スキル", "强制特技"),
                ("除外スキル", "除外特技"),
                ("強制戦技", "强制战技"),
            ):
                for sid in (prow.values.get(fld) or []):
                    if not sid:
                        continue
                    sid_s = str(sid)
                    hit_key = (pid, f"{sid_s}:{lbl}")
                    if hit_key in seen_person_hits:
                        continue
                    seen_person_hits.add(hit_key)
                    _entry(sid_s)["persons"].append((pid, f"{prow.values.get('名前', '')}|{lbl}"))

    # 4. Skill.bin & 加護 (live session + external/unowned disk or candidate target)
    skill_raw_hits: list[tuple[str, str, str]] = []
    blessing_raw_hits: list[tuple[str, str, str, str]] = []
    skill_bins_tables = [(session.skill_table(), session.skill_blessing_table())]
    for bf in _disk_bins("Skill.bin", session_owned=True):
        skill_bins_tables.append((bf.table("スキル"), bf.table("加護")))
    for stbl, btbl in skill_bins_tables:
        if stbl is not None:
            for r in stbl.rows:
                v = r.values
                for fld, lbl in (("同時習得スキル", "同时习得"), ("付与効果スキル", "赋予效果")):
                    for sid in (v.get(fld) or []):
                        if sid and sid != r.key:
                            skill_raw_hits.append((str(sid), r.key, lbl))
                for fld, lbl in (
                    ("必要スキル", "必要特技"),
                    ("無効スキル", "无效特技"),
                    ("必要スキル#2", "必要特技#2"),
                    ("無効スキル#2", "无效特技#2"),
                ):
                    for grp in (v.get(fld) or []):
                        if isinstance(grp, list):
                            for sid in grp:
                                if sid and sid != r.key:
                                    skill_raw_hits.append((str(sid), r.key, lbl))
                for fld, lbl in (
                    ("強化スキル", "强化前身"),
                    ("バーストスキル", "爆发前身"),
                    ("耐性スキル", "耐性关联"),
                    ("増強無効化", "增强无效"),
                    ("継続行動条件", "持续条件"),
                    ("配置条件", "配置条件"),
                ):
                    sid = v.get(fld)
                    if sid and sid != r.key:
                        skill_raw_hits.append((str(sid), r.key, lbl))
        if btbl is not None:
            for r in btbl.rows:
                bname_lbl = str(r.values.get("名前", ""))
                for f, lbl in (("レベル１", "Lv.1"), ("レベル２", "Lv.2"), ("レベル３", "Lv.3")):
                    sid = r.values.get(f)
                    if sid:
                        blessing_raw_hits.append((str(sid), r.key, bname_lbl, lbl))

    _append_grouped_hits("skills", skill_raw_hits)
    blessing_grouped: dict[tuple[str, str], tuple[str, list[str]]] = {}
    for sid, rkey, bname_lbl, lbl in blessing_raw_hits:
        bname_cur, lvls = blessing_grouped.setdefault((sid, rkey), (bname_lbl, []))
        if not bname_cur and bname_lbl:
            blessing_grouped[(sid, rkey)] = (bname_lbl, lvls)
        if lbl not in lvls:
            lvls.append(lbl)
    for (sid, rkey), (bname_lbl, lvls) in blessing_grouped.items():
        _entry(sid)["blessings"].append((rkey, f"{bname_lbl}|{', '.join(lvls)}"))

    return index


def find_skill_references(
    session: _SkillRefSessionLike,
    sid: str,
    *,
    extra_gd_dir: Path | None = None,
    candidate_bins: dict[str, gb.BinFile] | None = None,
) -> dict[str, list[str]]:
    """Find cross-references to a skill ID across Item.bin, Legion.bin, Person.bin, and Skill.bin."""
    empty: dict[str, list[str]] = {"items": [], "legions": [], "persons": [], "skills": [], "blessings": []}
    if not sid:
        return empty
    if candidate_bins is not None or extra_gd_dir is not None:
        index = _build_skill_ref_index(
            session,
            extra_gd_dir=extra_gd_dir,
            candidate_bins=candidate_bins,
        )
    else:
        rev = getattr(session, "_session_rev", -1)
        live_rev = -1
        provider = getattr(session, "_live_companion_bins_provider", None)
        if callable(provider):
            try:
                _, live_rev = provider()
            except Exception:
                live_rev = -1

        def _dir_sigs(gd_dir: Path | None) -> tuple[tuple[str, int, int] | None, ...]:
            if gd_dir is None or not gd_dir.is_dir():
                return ()
            out: list[tuple[str, int, int] | None] = []
            for fn in ("Item.bin", "Legion.bin", "Skill.bin", "Person.bin"):
                fp = gd_dir / fn
                try:
                    if fp.is_file():
                        st = fp.stat()
                        out.append((fn, st.st_mtime_ns, st.st_size))
                    else:
                        out.append(None)
                except OSError:
                    out.append(None)
            return tuple(out)

        dirty_flags = (
            bool(getattr(session, "_item_dirty", False)),
            bool(getattr(session, "_legion_dirty", False)),
            bool(getattr(session, "_skill_dirty", False)),
        )
        cache_key = (rev, live_rev, dirty_flags, _dir_sigs(session.mod_gd))
        if getattr(session, "_skill_ref_cache_rev", None) != cache_key:
            session._skill_ref_cache = _build_skill_ref_index(session)
            session._skill_ref_cache_rev = cache_key
        index = session._skill_ref_cache
    ent = index.get(sid)
    if ent is None:
        return empty

    def _fmt_person(pid: str, meta: str) -> str:
        nlbl, _, fld_lbl = meta.partition("|")
        pname = session._person_msgs.get(nlbl, "") or pid
        return f"{pname} ({pid}) [{fld_lbl}]" if fld_lbl else f"{pname} ({pid})"

    return {
        "items": [f"{session.item_name(k)} ({k}) [{lbls}]" for k, lbls in ent["items"]],
        "legions": [f"{session.legion_name(k)} ({k}) [{lbls}]" for k, lbls in ent["legions"]],
        "persons": [_fmt_person(pid, meta) for pid, meta in ent["persons"]],
        "skills": [f"{session.skill_name(k)} ({k}) [{lbls}]" for k, lbls in ent["skills"]],
        "blessings": [
            f"{session.skill_msg_text(meta.split('|', 1)[0]) or k} ({k}) [{meta.split('|', 1)[1]}]"
            for k, meta in ent["blessings"]
        ],
    }


class SkillSessionMixin:
    """Skill.bin / 範囲 / 加護 / Skill.msbt.zst session operations mixed into ItemConfigSession."""

    def _rebuild_skill_baseline_maps(self) -> None:
        vt = self.van_skill_bf.table("スキル") if self.van_skill_bf else None
        bt = self.base_skill_bf.table("スキル") if self.base_skill_bf else None
        self._van_skill_map = {r.key: (i, r) for i, r in enumerate(vt.rows)} if vt else {}
        self._base_skill_map = {r.key: (i, r) for i, r in enumerate(bt.rows)} if bt else {}

    def _rebuild_skill_origin_cache(self) -> None:
        cache: dict[str, str] = {}
        for key, (_bi, b_row) in self._base_skill_map.items():
            v_ent = self._van_skill_map.get(key)
            if v_ent is None:
                cache[key] = "mod_added"
                continue
            if v_ent[1].values != b_row.values and gb._row_diff(v_ent[1], b_row):
                cache[key] = "mod_modified"
                continue
            origin = "vanilla"
            if self._base_skill_msgs:
                for lbl_field in ("名前", "ヘルプ"):
                    lbl = str(b_row.values.get(lbl_field, ""))
                    if not lbl:
                        continue
                    if lbl in self._van_skill_msgs:
                        if lbl in self._base_skill_msgs and self._base_skill_msgs[lbl] != self._van_skill_msgs[lbl]:
                            origin = "mod_modified"
                            break
                    elif lbl in self._base_skill_msgs:
                        origin = "mod_modified"
                        break
            cache[key] = origin
        self._skill_origin_cache = cache

    def _load_skills(self) -> None:
        self._skill_msgs.clear()
        self._skill_msgs.update(self._van_skill_msgs)
        self._skill_msgs.update(self._base_skill_msgs)
        self._skill_rows.clear()
        self._skill_dlc_rows.clear()

        # Layer Skill_P0 / Skill_P1 for read-only reference, then main editable Skill.bin on top
        extra_bins: list[tuple[str, Path]] = []
        seen_paths: set[Path] = set()
        for fn in ("Skill_P0.bin", "Skill_P1.bin"):
            for gd in (self.mod_gd, self.van_gd):
                if gd and (gd / fn).is_file() and (gd / fn) not in seen_paths:
                    seen_paths.add(gd / fn)
                    extra_bins.append((fn, gd / fn))
                    break

        for fn, sb in extra_bins:
            tbl = gb.read_bin(sb).table("スキル")
            if tbl:
                for r in tbl.rows:
                    if r.key and not r.key.startswith("SID_>"):
                        self._skill_rows[r.key] = r
                        self._skill_dlc_rows.append((fn, r))

        if self.cur_skill_bf is not None:
            tbl = self.cur_skill_bf.table("スキル")
            if tbl:
                for r in tbl.rows:
                    if r.key and not r.key.startswith("SID_>"):
                        self._skill_rows[r.key] = r

        self._rebuild_skill_origin_cache()
        self._rebuild_all_skills_list()

    def _rebuild_all_skills_list(self) -> None:
        self.all_skills = []
        for sid in self._skill_rows:
            d = self.describe_skill(sid)
            if d:
                self.all_skills.append((sid, d["name"], d["summary"]))

    def _skill_dependents_map(self) -> dict[str, set[str]]:
        sig = (getattr(self, "_session_rev", 0), len(self._skill_rows))
        cached = getattr(self, "_skill_dep_rev_cache", None)
        if cached is not None and cached[0] == sig:
            return cached[1]
        rev: dict[str, set[str]] = {}
        for sid, row in self._skill_rows.items():
            if not sid or sid.startswith("SID_>"):
                continue
            vals = row.values
            for fn in ("付与効果スキル", "同時習得スキル"):
                for dep in (vals.get(fn) or ()):
                    if isinstance(dep, str) and dep:
                        rev.setdefault(dep, set()).add(sid)
            for grp in (vals.get("必要スキル") or ()):
                if isinstance(grp, (list, tuple)):
                    for dep in grp:
                        if isinstance(dep, str) and dep:
                            rev.setdefault(dep, set()).add(sid)
                elif isinstance(grp, str) and grp:
                    rev.setdefault(grp, set()).add(sid)
        self._skill_dep_rev_cache = (sig, rev)
        return rev

    def _refresh_skill_cache_entries(self, sids) -> None:
        seeds = [sid for sid in dict.fromkeys(sids) if sid and sid in self._skill_rows and not sid.startswith("SID_>")]
        if not seeds:
            return
        deps_map = self._skill_dependents_map()
        visited: set[str] = set()
        queue = list(seeds)
        targets: list[str] = []
        while queue:
            cur = queue.pop(0)
            if cur in visited or cur not in self._skill_rows or cur.startswith("SID_>"):
                continue
            visited.add(cur)
            targets.append(cur)
            for parent in deps_map.get(cur, ()):
                if parent not in visited:
                    queue.append(parent)
        idx_by_sid = {esid: i for i, (esid, _n, _s) in enumerate(self.all_skills)}
        for sid in targets:
            d = self.describe_skill(sid)
            if d is None:
                continue
            entry = (sid, d["name"], d["summary"])
            pos = idx_by_sid.get(sid)
            if pos is not None:
                self.all_skills[pos] = entry
            else:
                idx_by_sid[sid] = len(self.all_skills)
                self.all_skills.append(entry)

    def _refresh_skill_cache_for_msbt_label(self, label: str) -> None:
        if not label:
            return
        affected = [
            sid for sid, row in self._skill_rows.items()
            if row.values.get("名前") == label or row.values.get("ヘルプ") == label
        ]
        if affected:
            self._refresh_skill_cache_entries(affected)

    def skill_msg_text(self, label: str) -> str:
        if not label:
            return ""
        if self.skill_msg_doc is not None and label in self.skill_msg_doc.labels:
            return _decode_arg_text(self.skill_msg_doc, label)
        return self._van_skill_msgs.get(label) or self._skill_msgs.get(label, "")

    def set_skill_msg_text(self, label: str, text: str) -> None:
        from mod_ref_guard import _clone_msbt_doc
        orig_doc = _clone_msbt_doc(self.skill_msg_doc) if self.skill_msg_doc is not None else None
        orig_msgs = dict(self._skill_msgs)
        orig_all = list(self.all_skills)
        try:
            if not self._update_doc_msg_text(self.skill_msg_doc, self._van_skill_arg_labels, label, text):
                return
            self._skill_msgs[label] = text
            self._refresh_skill_cache_for_msbt_label(label)
        except BaseException:
            if orig_doc is not None and self.skill_msg_doc is not None:
                vars(self.skill_msg_doc).update(vars(orig_doc))
            self._skill_msgs = orig_msgs
            self.all_skills = orig_all
            raise
        self._skill_msg_dirty = True
        self._session_rev += 1

    def skill_name(self, sid: str, name_key: str = "") -> str:
        if not sid:
            return ""
        if not name_key and sid in self._skill_rows:
            name_key = str(self._skill_rows[sid].values.get("名前", ""))
        if name_key:
            txt = self.skill_msg_text(name_key)
            if txt:
                return txt

        base_sid = re.sub(r"\[＋[０-９0-9]+\]$", "", sid)
        if base_sid in _BUILTIN_SKILL_ZH:
            suffix = sid[len(base_sid):]
            return _BUILTIN_SKILL_ZH[base_sid] + suffix
        if base_sid.startswith("SID_G0_TH_WeaponGate_"):
            return f"纹章/武器共鸣条件 ({base_sid.removeprefix('SID_G0_TH_WeaponGate_')})"
        if base_sid.startswith("SID_G0_TH_WeaponEffect_Sacred"):
            return f"神圣武器纹章效果 ({base_sid.removeprefix('SID_G0_TH_WeaponEffect_')})"
        if base_sid.startswith("SID_G0_TH_LegionStats_"):
            return f"军团能力补正 ({base_sid.removeprefix('SID_G0_TH_LegionStats_')})"
        if base_sid.startswith("SID_G0_LightBowUnderworld"):
            return "光之弓冥魔强化"

        h = f"{core.id_hash(sid):08x}"
        zh = self._cn.get("skills", {}).get(h, "")
        if zh and _has_cjk(zh):
            return zh
        if sid in self._skill_msgs and self._skill_msgs[sid]:
            return self._skill_msgs[sid]

        cand_iid = "IID_" + sid.removeprefix("SID_")
        if self.find_item_row(cand_iid) is not None:
            return self.item_name(cand_iid)

        sr = self._skill_rows.get(sid)
        if sr is not None:
            hk = str(sr.values.get("ヘルプ", ""))
            ht = self._skill_msgs.get(hk, "")
            if ht:
                args = [str(x) for x in sr.values.get("引数0", [])]
                return format_help_preview(ht, args).rstrip("。")

        return sid.removeprefix("SID_")

    def _extract_skill_bonuses(self, row: gb.Row) -> dict[str, Any]:
        v = row.values
        stat_keys = [
            ("物攻", "物攻"), ("魔攻", "魔攻"), ("物防", "物防"), ("魔防", "魔防"),
            ("命中", "命中"), ("回避", "回避"), ("必殺", "必杀"), ("必避", "必避"),
            ("攻速", "攻速"), ("HP", "HP"), ("力", "力量"), ("魔力", "魔力"),
            ("技", "技巧"), ("速さ", "速度"), ("幸運", "幸运"), ("守備", "防守"),
            ("魔防#3", "魔防"), ("魅力", "魅力"), ("視界", "视界"), ("移動", "移动"),
        ]
        return {lbl: v[k] for k, lbl in stat_keys if v.get(k, 0)}

    def describe_skill(self, sid: str) -> dict[str, Any] | None:
        sr = self._skill_rows.get(sid)
        if sr is None:
            return None
        v = sr.values
        name = self.skill_name(sid, str(v.get("名前", "")))
        hkey = str(v.get("ヘルプ", ""))
        help_tmpl = self.skill_msg_text(hkey)
        args = [str(x) for x in v.get("引数0", [])]
        help_txt = format_help_preview(help_tmpl, args)
        bonuses = self._extract_skill_bonuses(sr)

        sub_sids = list(v.get("付与効果スキル", []) or []) + list(v.get("同時習得スキル", []) or [])
        sub_notes: list[str] = []
        for sub in sub_sids:
            sub_r = self._skill_rows.get(sub)
            if sub_r is None:
                continue
            sub_b = self._extract_skill_bonuses(sub_r)
            for bk, bv in sub_b.items():
                bonuses.setdefault(bk, bv)
            if not help_txt:
                shk = str(sub_r.values.get("ヘルプ", ""))
                sht = self.skill_msg_text(shk)
                if sht:
                    sargs = [str(x) for x in sub_r.values.get("引数0", [])]
                    help_txt = format_help_preview(sht, sargs)
            cyc = sub_r.values.get("周期", [])
            if cyc and sub_b:
                sub_notes.append(f"持续{cyc[0]}回合")

        rid = str(v.get("効果範囲", ""))
        range_zh = SKILL_RANGE_ZH.get(rid, rid)
        cost = v.get("耐久消費", 0)
        uses = v.get("回数", 0)
        rng = (v.get("内射程", 0), v.get("外射程", 0))
        arg1 = int(v.get("引数１", 0) or 0)
        comp = int(v.get("比較", 0) or 0)
        eff = int(v.get("効果", 0) or 0)
        eff_vals = list(v.get("値", []) or [])
        req_groups = list(v.get("必要スキル", []) or [])
        req_flat = [s for grp in req_groups for s in grp if s]

        cond_desc = ""
        crest_info: tuple[str, str] | None = None
        if arg1 == 2016:
            cond_desc = "无任何芙朵拉纹章时触发"
        elif arg1 in CREST_CONDITION_MAP:
            crest_info = CREST_CONDITION_MAP[arg1]
            cond_desc = f"需持有【{crest_info[1]}】(条件码 {arg1})"
        elif arg1 >= 1000:
            cond_desc = f"条件码 {arg1} (比较={comp})"

        eff_desc = ""
        if eff == 3 and eff_vals:
            eff_desc = f"射程+{eff_vals[0]}"
        elif eff == 9 and eff_vals:
            eff_desc = f"战后HP{eff_vals[0]}"
        elif eff == 10 and eff_vals:
            eff_desc = f"回合开始回复{eff_vals[0]}%HP"

        summary_parts: list[str] = []
        if help_txt:
            summary_parts.append(help_txt)
        if cond_desc:
            summary_parts.append(cond_desc)
        if req_flat:
            req_zh = ", ".join(self.skill_name(s) for s in req_flat)
            summary_parts.append(f"需装备/持有门控[{req_zh}]")
        if eff_desc:
            summary_parts.append(f"效果[{eff_desc}]")
        if bonuses:
            b_str = ", ".join(f"{k}{'+' if val > 0 else ''}{val}" for k, val in bonuses.items())
            summary_parts.append(f"数值[{b_str}]")
        if sub_notes:
            summary_parts.extend(sub_notes)
        meta_bits: list[str] = []
        if cost:
            meta_bits.append(f"消耗耐久{cost}")
        if uses:
            meta_bits.append(f"次数{uses}")
        if any(rng):
            meta_bits.append(f"射程{rng[0]}～{rng[1]}")
        elif range_zh:
            meta_bits.append(f"范围:{range_zh}")
        if meta_bits:
            summary_parts.append(" / ".join(meta_bits))

        return {
            "sid": sid,
            "name": name,
            "kind": v.get("種類", 0),
            "cost": cost,
            "uses": uses,
            "range": rng,
            "range_id": range_zh or rid,
            "arg1": arg1,
            "comp": comp,
            "crest_info": crest_info,
            "required_skills": req_groups,
            "effect_code": eff,
            "effect_vals": eff_vals,
            "bonuses": bonuses,
            "help": help_txt,
            "summary": "；".join(summary_parts) if summary_parts else "武器/特技内部条件标记",
        }

    def skill_table(self) -> gb.Table | None:
        return self.cur_skill_bf.table("スキル") if self.cur_skill_bf else None

    def skill_range_table(self) -> gb.Table | None:
        return self.cur_skill_bf.table("範囲") if self.cur_skill_bf else None

    def skill_blessing_table(self) -> gb.Table | None:
        return self.cur_skill_bf.table("加護") if self.cur_skill_bf else None

    def skill_motion_table(self) -> gb.Table | None:
        return self.cur_skill_bf.table("モーション") if self.cur_skill_bf else None

    def skill_dlc_rows(self) -> list[tuple[str, gb.Row]]:
        return list(self._skill_dlc_rows)

    def range_picker_ids(self) -> list[str]:
        rt = self.skill_range_table()
        return [g.name for g in rt.groups] if rt else []

    def skill_help_preview(self, row: gb.Row) -> str:
        hlabel = str(row.values.get("ヘルプ", ""))
        tmpl = self.skill_msg_text(hlabel)
        args = [str(x) for x in row.values.get("引数0", [])]
        return format_help_preview(tmpl, args)

    @staticmethod
    def skill_field_label(fname: str) -> str:
        return SKILL_FIELD_ZH.get(fname, fname)

    def vanilla_skill_row_for(self, sid: str) -> gb.Row | None:
        ent = self._van_skill_map.get(sid)
        return ent[1] if ent else None

    def base_skill_row_for(self, sid: str) -> gb.Row | None:
        ent = self._base_skill_map.get(sid)
        return ent[1] if ent else None

    def skill_row_status(self, row_idx: int) -> SkillRowStatus:
        tbl = self.skill_table()
        if tbl is None:
            raise ValueError("未加载 Skill.bin")
        row = tbl.rows[row_idx]
        zh = self.skill_name(row.key, str(row.values.get("名前", "")))
        fg, kl = classify_skill(row.key, int(row.values.get("種類", 0) or 0))
        b_ent = self._base_skill_map.get(row.key)

        if b_ent is None:
            origin = "mod_added"
            session_edited = True
        else:
            origin = self._skill_origin_cache.get(row.key, "vanilla")
            session_edited = bool(b_ent[1].values != row.values and gb._row_diff(b_ent[1], row))

        if not session_edited and self.skill_msg_doc is not None:
            for lbl_field in ("名前", "ヘルプ"):
                lbl = str(row.values.get(lbl_field, ""))
                if lbl and self.skill_msg_text(lbl) != self._base_skill_msgs.get(lbl, ""):
                    session_edited = True
                    break

        return SkillRowStatus(
            row_idx=row_idx,
            key=row.key,
            zh_name=zh,
            filter_cat=fg,
            kind_label=kl,
            origin_status=origin,
            session_edited=session_edited,
        )

    def find_skill_references(
        self,
        sid: str,
        *,
        extra_gd_dir: Path | None = None,
        candidate_bins: dict[str, gb.BinFile] | None = None,
    ) -> dict[str, list[str]]:
        return find_skill_references(
            self,
            sid,
            extra_gd_dir=extra_gd_dir,
            candidate_bins=candidate_bins,
        )

    def find_editable_skill_row(self, sid: str) -> gb.Row | None:
        tbl = self.skill_table()
        if tbl is None or not sid:
            return None
        return next((r for r in tbl.rows if r.key == sid), None)

    def find_shared_skill_text_users(self, label, field="名前"):
        return tuple(r.key for r in self.skill_table().rows if label and r.values.get(field) == label)

    def fork_skill_text_label(self, row_idx_or_sid, field="名前", *, initial_text=None):
        from mod_ref_guard import fork_text
        rows = self.skill_table().rows
        label = fork_text(rows, self.skill_msg_doc, row_idx_or_sid, field, initial_text, "MSID_")
        sid = rows[row_idx_or_sid].key if isinstance(row_idx_or_sid, int) else row_idx_or_sid
        self._skill_dirty = self._skill_msg_dirty = True
        self._skill_msgs[label] = self.skill_msg_text(label)
        self._refresh_skill_cache_entries((sid,))
        self._session_rev += 1
        return label

    def update_skill_row(
        self,
        sid: str,
        updates: dict[str, Any],
        *,
        name_zh: str | None = None,
        help_zh: str | None = None,
    ) -> None:
        tbl = self.skill_table()
        if tbl is None:
            raise ValueError("未加载可编辑的 Skill.bin")
        row = next((r for r in tbl.rows if r.key == sid), None)
        if row is None:
            raise ValueError(f"Skill.bin 中未找到特技: {sid}")
        fmap = {f.unique_name: f for f in tbl.fields}
        coerced: dict[str, Any] = {}
        for fname, raw_val in updates.items():
            fdef = fmap.get(fname)
            if fdef is None:
                continue
            coerced[fname] = coerce_field_value(fdef.ftype, raw_val)
        for fname, val in coerced.items():
            if gb._norm_val(row.values.get(fname)) != gb._norm_val(val):
                row.values[fname] = val
                self._skill_dirty = True
        if name_zh is not None:
            n_lbl = str(row.values.get("名前", ""))
            if n_lbl:
                self.set_skill_msg_text(n_lbl, name_zh)
        if help_zh is not None:
            h_lbl = str(row.values.get("ヘルプ", ""))
            if h_lbl:
                self.set_skill_msg_text(h_lbl, help_zh)
        self._skill_rows[sid] = row
        self._session_rev += 1
        self._refresh_skill_cache_entries((sid,))

    def clone_skill_row(
        self,
        src_idx: int,
        new_key: str,
        *,
        new_name_label: str = "",
        new_name_zh: str | None = None,
        new_help_label: str = "",
        new_help_zh: str | None = None,
    ) -> int:
        from mod_ref_guard import allocate_unique_msbt_label, _clone_msbt_doc
        new_key = new_key.strip()
        if not new_key:
            raise ValueError("新特技内部编号 (SID_*) 不能为空")
        tbl = self.skill_table()
        if tbl is None:
            raise ValueError("未加载可编辑的 Skill.bin")
        if any(r.key == new_key for r in tbl.rows):
            raise ValueError(f"内部编号已存在: {new_key}")
        dlc_conflict = next((fn for fn, r in self._skill_dlc_rows if r.key == new_key), None)
        if dlc_conflict is not None:
            raise ValueError(f"内部编号与只读 DLC 文件 {dlc_conflict} 中的特技冲突: {new_key}")

        src = tbl.rows[src_idx]
        max_er = max((r.excel_row for r in tbl.rows), default=5)
        cloned = gb.Row(
            key=new_key,
            idx=len(tbl.rows),
            kind_flag=src.kind_flag,
            sub_flag=src.sub_flag,
            excel_row=max_er + 1,
            extra_q3=src.extra_q3,
            values=copy.deepcopy(src.values),
            in_sheet_tbl=True,
        )
        trial_doc = None
        doc_changed = False
        pending_msgs: dict[str, str] = {}
        allocated_labels: list[str] = []
        must_exist_labels: list[str] = []
        for field_name, raw_label, req_zh, prefix in (
            ("名前", new_name_label, new_name_zh, "MSID_"),
            ("ヘルプ", new_help_label, new_help_zh, "MSID_H_"),
        ):
            req_label = (raw_label or "").strip()
            if not req_label:
                continue
            if self.skill_msg_doc is None:
                raise ValueError("缺少 Skill.msbt.zst 文本包，无法绑定或创建独立文本键")
            src_lbl = str(src.values.get(field_name, "") or "")
            if req_zh is None:
                if req_label in self.skill_msg_doc.labels:
                    cloned.values[field_name] = req_label
                    must_exist_labels.append(req_label)
                    continue
                if src_lbl and src_lbl in self.skill_msg_doc.labels:
                    resolved = allocate_unique_msbt_label(
                        req_label,
                        tbl.rows,
                        self.skill_msg_doc,
                        prefix=prefix,
                        extra_occupied=allocated_labels,
                    )
                    cloned.values[field_name] = resolved
                    allocated_labels.append(resolved)
                    must_exist_labels.append(resolved)
                    if trial_doc is None:
                        trial_doc = _clone_msbt_doc(self.skill_msg_doc)
                    trial_doc._set_blob(resolved, self.skill_msg_doc.txt_entries[self.skill_msg_doc.labels[src_lbl]])
                    pending_msgs[resolved] = self.skill_msg_text(src_lbl)
                    doc_changed = True
                    continue
                raise ValueError(f"无法创建文本键 {req_label}：未提供文本且源文本键不存在")

            resolved = allocate_unique_msbt_label(
                req_label,
                tbl.rows,
                self.skill_msg_doc,
                prefix=prefix,
                extra_occupied=allocated_labels,
            )
            cloned.values[field_name] = resolved
            allocated_labels.append(resolved)
            must_exist_labels.append(resolved)
            if trial_doc is None:
                trial_doc = _clone_msbt_doc(self.skill_msg_doc)
            if (src_lbl and src_lbl in self.skill_msg_doc.labels
                    and req_zh == self.skill_msg_text(src_lbl)):
                trial_doc._set_blob(resolved, self.skill_msg_doc.txt_entries[self.skill_msg_doc.labels[src_lbl]])
                pending_msgs[resolved] = req_zh
                doc_changed = True
            elif self._update_doc_msg_text(trial_doc, self._van_skill_arg_labels, resolved, req_zh):
                pending_msgs[resolved] = req_zh
                doc_changed = True

        target_doc = trial_doc if trial_doc is not None else self.skill_msg_doc
        for lbl in must_exist_labels:
            if target_doc is None or lbl not in target_doc.labels:
                raise ValueError(f"新绑定的 MSBT 文本键不存在：{lbl}")
        if doc_changed and trial_doc is not None:
            trial_doc.to_bytes()

        # Snapshot pre-mutation state so any error (including describe_skill) rolls back cleanly.
        orig_doc_snap = _clone_msbt_doc(self.skill_msg_doc) if doc_changed and self.skill_msg_doc is not None else None
        orig_skill_msgs = dict(self._skill_msgs)
        orig_rows_len = len(tbl.rows)
        had_prev_row = new_key in self._skill_rows
        prev_row_val = self._skill_rows.get(new_key)
        orig_all_skills_len = len(self.all_skills)
        try:
            if doc_changed and trial_doc is not None and self.skill_msg_doc is not None:
                vars(self.skill_msg_doc).update(vars(trial_doc))
                self._skill_msgs.update(pending_msgs)
            tbl.rows.append(cloned)
            if not new_key.startswith("SID_>"):
                self._skill_rows[new_key] = cloned
            d = self.describe_skill(new_key)
            if d is not None:
                self.all_skills.append((new_key, d["name"], d["summary"]))
        except BaseException:
            if orig_doc_snap is not None and self.skill_msg_doc is not None:
                vars(self.skill_msg_doc).update(vars(orig_doc_snap))
            self._skill_msgs = orig_skill_msgs
            del tbl.rows[orig_rows_len:]
            if had_prev_row:
                self._skill_rows[new_key] = prev_row_val
            else:
                self._skill_rows.pop(new_key, None)
            del self.all_skills[orig_all_skills_len:]
            raise

        if doc_changed and trial_doc is not None and self.skill_msg_doc is not None:
            self._skill_msg_dirty = True
        self._deleted_skill_ids.discard(new_key)
        self._skill_dirty = True
        self._session_rev += 1
        return len(tbl.rows) - 1

    def revert_skill_row(self, row_idx: int, *, to_vanilla: bool = False) -> bool:
        tbl = self.skill_table()
        if tbl is None:
            return False
        row = tbl.rows[row_idx]
        src_map = self._van_skill_map if to_vanilla else self._base_skill_map
        ent = src_map.get(row.key)
        if ent is None:
            return False
        row.values = copy.deepcopy(ent[1].values)
        self._skill_rows[row.key] = row
        self._skill_dirty = True
        self._session_rev += 1
        self._rebuild_all_skills_list()
        return True

    @staticmethod
    def _val_contains_token(val: Any, token: str) -> bool:
        if isinstance(val, str):
            return val == token
        if isinstance(val, list):
            return any(SkillSessionMixin._val_contains_token(x, token) for x in val)
        return False

    def _find_skill_delete_blockers(
        self,
        sid: str,
        *,
        extra_gd_dir: Path | None = None,
        candidate_bins: dict[str, gb.BinFile] | None = None,
    ) -> list[str]:
        """Collect all cross-references to `sid` across live sessions, disk, and candidate outputs."""
        if not sid:
            return []
        refs: list[str] = []
        ref_map = self.find_skill_references(
            sid,
            extra_gd_dir=extra_gd_dir,
            candidate_bins=candidate_bins,
        )
        for cat_lbl, key in (
            ("道具", "items"),
            ("军团兵", "legions"),
            ("角色", "persons"),
            ("特技", "skills"),
            ("加护", "blessings"),
        ):
            for desc in ref_map.get(key, ()):
                refs.append(f"[{cat_lbl}] {desc}")

        live_bins: dict[str, Any] = {}
        provider = getattr(self, "_live_companion_bins_provider", None)
        if callable(provider):
            try:
                live_bins, _live_rev = provider()
            except Exception:
                live_bins = {}

        gd_dirs: list[Path] = []
        seen_gd: set[Path] = set()
        for d in (self.mod_gd, extra_gd_dir):
            if d is not None and d.is_dir():
                rd = d.resolve()
                if rd not in seen_gd:
                    seen_gd.add(rd)
                    gd_dirs.append(d)

        seen_refs: set[str] = set(refs)
        for rel in ("Growth.bin", "Job.bin", "Costume.bin"):
            bf_list: list[gb.BinFile] = []
            if candidate_bins and rel in candidate_bins:
                bf_list.append(candidate_bins[rel])
            raw_live = live_bins.get(rel)
            if isinstance(raw_live, (list, tuple)):
                bf_list.extend(bf for bf in raw_live if bf is not None)
            elif raw_live is not None:
                bf_list.append(raw_live)
            for gd in gd_dirs:
                p = gd / rel
                if p.is_file():
                    try:
                        bf_list.append(gb.read_bin(p))
                    except Exception:
                        pass
            for bf in bf_list:
                for tbl in bf.tables:
                    if tbl.kind == 1:
                        for r_idx, r in enumerate(tbl.rows):
                            for fname, val in r.values.items():
                                if self._val_contains_token(val, sid):
                                    msg = f"[{rel}/{tbl.name}] {r.key or f'#{r_idx}'}.{fname}"
                                    if msg not in seen_refs:
                                        seen_refs.add(msg)
                                        refs.append(msg)
                    else:
                        for g in tbl.groups:
                            for r_idx, r in enumerate(g.rows):
                                for fname, val in r.values.items():
                                    if self._val_contains_token(val, sid):
                                        msg = f"[{rel}/{tbl.name}/{g.name}] #{r_idx}.{fname}"
                                        if msg not in seen_refs:
                                            seen_refs.add(msg)
                                            refs.append(msg)
        return refs

    def _validate_deleted_skills_before_persist(
        self,
        *,
        extra_gd_dir: Path | None = None,
        candidate_bins: dict[str, gb.BinFile] | None = None,
        extra_deleted_sids: set[str] | tuple[str, ...] = (),
        allow_target_skill_keys: set[str] | None = None,
    ) -> None:
        deleted_sids = set(self._deleted_skill_ids) | set(extra_deleted_sids)
        cur_keys: set[str] = set()
        if allow_target_skill_keys is not None:
            cur_keys = set(allow_target_skill_keys)
        elif self.cur_skill_bf is not None:
            ctbl = self.cur_skill_bf.table("スキル")
            if ctbl is not None:
                cur_keys = {r.key for r in ctbl.rows if r.key}
        if allow_target_skill_keys is None and self.base_skill_bf is not None and cur_keys:
            btbl = self.base_skill_bf.table("スキル")
            if btbl is not None:
                deleted_sids |= {r.key for r in btbl.rows if r.key and r.key not in cur_keys}
        deleted_sids -= cur_keys
        for sid in sorted(deleted_sids):
            refs = self._find_skill_delete_blockers(
                sid,
                extra_gd_dir=extra_gd_dir,
                candidate_bins=candidate_bins,
            )
            if refs:
                preview = "\n".join(f"• {r}" for r in refs[:8])
                tail = f"\n…等共 {len(refs)} 处引用" if len(refs) > 8 else ""
                raise ValueError(f"特技 {sid} 仍被以下 {len(refs)} 处引用，已中止保存/导出：\n{preview}{tail}")

    def _validate_saved_refs_against_target_skills(
        self,
        written_bins: dict[str, gb.BinFile],
        target_skill_bf: gb.BinFile | None,
    ) -> None:
        if target_skill_bf is None:
            return
        stbl = target_skill_bf.table("スキル")
        if stbl is None:
            return
        target_skill_keys = {r.key for r in stbl.rows if r.key}
        base_skill_bf = self.base_skill_bf or self.van_skill_bf
        base_sk_tbl = base_skill_bf.table("スキル") if base_skill_bf is not None else None
        base_skill_keys = {r.key for r in base_sk_tbl.rows if r.key} if base_sk_tbl is not None else set()
        van_sk_tbl = self.van_skill_bf.table("スキル") if self.van_skill_bf is not None else None
        van_skill_keys = {r.key for r in van_sk_tbl.rows if r.key} if van_sk_tbl is not None else set()
        cur_sk_tbl = self.cur_skill_bf.table("スキル") if self.cur_skill_bf is not None else None
        cur_skill_keys = {r.key for r in cur_sk_tbl.rows if r.key} if cur_sk_tbl is not None else set()
        known_skill_keys = base_skill_keys | van_skill_keys | cur_skill_keys
        for fname, out_bf in written_bins.items():
            out_refs = extract_bin_skill_refs(out_bf, fname)
            missing_now = sorted((out_refs & known_skill_keys) - target_skill_keys)
            if missing_now:
                raise ValueError(
                    f"无法保存 {fname}：引用的特技 {', '.join(missing_now[:5])} 在目标 Skill.bin 中不存在（可能已被其他会话删除）"
                )

    def delete_added_skill_row(self, row_idx: int, *, ref_snapshot=None, allow_readonly_refs=False) -> bool:
        tbl = self.skill_table()
        if tbl is None:
            return False
        row = tbl.rows[row_idx]
        if row.key in self._van_skill_map:
            raise ValueError("不能删除原版 Skill.bin 固有条目（会破坏原生行索引）")
        van_tbl = self.van_skill_bf.table("スキル") if self.van_skill_bf else None
        if van_tbl and row_idx < len(van_tbl.rows):
            raise ValueError("不能删除原版行位置内的条目")
        if ref_snapshot is not None:
            from mod_ref_guard import check_delete_dependencies
            check_delete_dependencies(ref_snapshot, row.key).require_allowed(allow_readonly_refs)
            refs = []
        else:
            refs = self._find_skill_delete_blockers(row.key)
        if refs:
            preview = "\n".join(f"• {r}" for r in refs[:8])
            tail = f"\n…等共 {len(refs)} 处引用" if len(refs) > 8 else ""
            raise ValueError(f"特技 {row.key} 仍被以下 {len(refs)} 处引用，请先解除引用后再删除：\n{preview}{tail}")
        self._deleted_skill_ids.add(row.key)
        tbl.rows.pop(row_idx)
        for i in range(row_idx, len(tbl.rows)):
            tbl.rows[i].idx = i
        self._skill_rows.pop(row.key, None)
        self._skill_dirty = True
        self._session_rev += 1
        self.all_skills = [x for x in self.all_skills if x[0] != row.key]
        return True

    def update_blessing_row(self, key: str, updates: dict[str, Any]) -> None:
        tbl = self.skill_blessing_table()
        if tbl is None:
            raise ValueError("Skill.bin 缺少 加護 表")
        row = next((r for r in tbl.rows if r.key == key), None)
        if row is None:
            raise ValueError(f"加護 表中未找到: {key}")
        fmap = {f.unique_name: f for f in tbl.fields}
        coerced: dict[str, Any] = {}
        for fname, raw_val in updates.items():
            fdef = fmap.get(fname)
            if fdef is not None:
                coerced[fname] = coerce_field_value(fdef.ftype, raw_val)
        for fname, val in coerced.items():
            if gb._norm_val(row.values.get(fname)) != gb._norm_val(val):
                row.values[fname] = val
                self._skill_dirty = True
        self._session_rev += 1

    def update_range_group(self, group_name: str, grid_rows: list[list[int]]) -> None:
        tbl = self.skill_range_table()
        if tbl is None:
            raise ValueError("Skill.bin 缺少 範囲 表")
        grp = next((g for g in tbl.groups if g.name == group_name), None)
        if grp is None:
            raise ValueError(f"範囲 表中未找到分组: {group_name}")
        norm_rows = [[coerce_field_value("u8", cell) for cell in r] for r in grid_rows]
        if not norm_rows:
            raise ValueError("范围矩阵至少需要 1 行")
        old_rows = [list(r.values.get("範囲", []) or []) for r in grp.rows]
        if old_rows == norm_rows:
            return
        max_er = max((r.excel_row for g in tbl.groups for r in g.rows), default=grp.excel_row)
        new_grp_rows: list[gb.Row] = []
        for idx, rvals in enumerate(norm_rows):
            if idx < len(grp.rows):
                r = grp.rows[idx]
                r.idx = idx
                r.values["範囲"] = rvals
                new_grp_rows.append(r)
            else:
                new_grp_rows.append(
                    gb.Row(
                        key=grp.name,
                        idx=idx,
                        kind_flag=1,
                        sub_flag=1,
                        excel_row=max_er + 1 + (idx - len(grp.rows)),
                        extra_q3=0,
                        values={"範囲": rvals},
                        in_sheet_tbl=True,
                    )
                )
        grp.rows = new_grp_rows
        self._skill_dirty = True
        self._session_rev += 1

    def set_creator_range_unlocked(self, unlocked: bool, *, crest_cond_id: int = 2051) -> None:
        cr = self.find_editable_skill_row("SID_G0_TH_WeaponEffect_CreatorRange")
        if cr is None:
            raise ValueError("未找到 SID_G0_TH_WeaponEffect_CreatorRange")
        if unlocked:
            self.update_skill_row("SID_G0_TH_WeaponEffect_CreatorRange", {"引数１": 0, "比較": 0})
        else:
            self.update_skill_row("SID_G0_TH_WeaponEffect_CreatorRange", {"引数１": crest_cond_id, "比較": 1})
