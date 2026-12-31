"""skill_config_models.py - Constants, labels, row status model & pure helpers for Skill.bin."""
from __future__ import annotations

from dataclasses import dataclass
import json
import math
import re
from typing import Any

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
