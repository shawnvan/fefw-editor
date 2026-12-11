"""skill_config.py - Skill.bin schema metadata, classification, range grids & cross-references."""
from __future__ import annotations

from dataclasses import dataclass
import json
from typing import TYPE_CHECKING, Any

import gamedata_bin as gb

if TYPE_CHECKING:
    from item_config import ItemConfigSession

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


def extract_bin_skill_refs(bf: gb.BinFile | None, fname: str) -> set[str]:
    """Return all non-empty skill SIDs referenced by a single `.bin` file."""
    if bf is None:
        return set()
    refs: set[str] = set()
    if fname == "Item.bin":
        tbl = bf.table("アイテム")
        if tbl is not None:
            for r in tbl.rows:
                u_sid = r.values.get("使用スキル")
                if u_sid:
                    refs.add(str(u_sid))
                for fld in ("装備スキル", "所持スキル", "付与スキル", "解除スキル", "必要スキル", "禁止スキル"):
                    for sid in (r.values.get(fld) or []):
                        if sid:
                            refs.add(str(sid))
    elif fname == "Legion.bin":
        tbl = bf.table("軍団兵")
        if tbl is not None:
            for r in tbl.rows:
                g_sid = r.values.get("計略")
                if g_sid:
                    refs.add(str(g_sid))
                for sid in (r.values.get("追加スキル") or []):
                    if sid:
                        refs.add(str(sid))
    elif fname == "Person.bin":
        def _collect_nested_sids(val: Any) -> None:
            if isinstance(val, str):
                if val and val != "SID_無し":
                    refs.add(val)
            elif isinstance(val, (list, tuple)):
                for elem in val:
                    _collect_nested_sids(elem)

        tbl = bf.table("個人")
        if tbl is not None:
            for r in tbl.rows:
                for fld in ("強制スキル", "除外スキル", "強制戦技", "除外戦技"):
                    _collect_nested_sids(r.values.get(fld))
        dtbl = bf.table("難易度差分")
        if dtbl is not None:
            for r in dtbl.rows:
                for fld in ("初期スキル", "潜在スキル", "初期スキル#2", "潜在スキル#2", "初期スキル#3", "潜在スキル#3"):
                    _collect_nested_sids(r.values.get(fld))
    elif fname == "Growth.bin":
        ltbl = bf.table("技能習得")
        if ltbl is not None:
            rows = [r for grp in ltbl.groups for r in grp.rows] if ltbl.kind == 2 else ltbl.rows
            for r in rows:
                sid = r.values.get("スキル")
                if sid and str(sid) != "SID_無し":
                    refs.add(str(sid))
    elif fname == "Costume.bin":
        ctbl = bf.table("衣装制限")
        if ctbl is not None:
            for r in ctbl.rows:
                sid = r.values.get("禁止スキル")
                if sid and str(sid) != "SID_無し":
                    refs.add(str(sid))
    elif fname == "Skill.bin":
        stbl = bf.table("スキル")
        if stbl is not None:
            for r in stbl.rows:
                v = r.values
                for fld in ("同時習得スキル", "付与効果スキル"):
                    for sid in (v.get(fld) or []):
                        if sid and sid != r.key:
                            refs.add(str(sid))
                for fld in ("必要スキル", "無効スキル", "必要スキル#2", "無効スキル#2"):
                    for grp in (v.get(fld) or []):
                        if isinstance(grp, list):
                            for sid in grp:
                                if sid and sid != r.key:
                                    refs.add(str(sid))
                for fld in ("強化スキル", "バーストスキル", "耐性スキル", "増強無効化", "継続行動条件", "配置条件"):
                    sid = v.get(fld)
                    if sid and sid != r.key:
                        refs.add(str(sid))
        btbl = bf.table("加護")
        if btbl is not None:
            for r in btbl.rows:
                for f in ("レベル１", "レベル２", "レベル３"):
                    sid = r.values.get(f)
                    if sid:
                        refs.add(str(sid))
    return refs


def _build_skill_ref_index(
    session: "ItemConfigSession",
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
    session: "ItemConfigSession",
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
