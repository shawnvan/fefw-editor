"""item_config.py - Item.bin browser, editor, cross-reference & export engine."""
from __future__ import annotations

import copy
from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import struct
from typing import Any
import uuid

import fefw_core as core
import g0_plan
import gamedata_bin as gb
import map_config as mc
import merge_adapters as ma
import mod_project as mp
import msbt
import skill_config as skc

HERE = Path(__file__).resolve().parent

DEFAULT_MYMOD_DIR = HERE / "myMod" / "mods" / "我画猪猪-主Mod"

ITEM_KIND_LABELS: dict[int, str] = {
    0: "剑",
    1: "枪",
    2: "斧",
    3: "弓",
    4: "拳套",
    5: "黑魔法",
    6: "白魔法",
    7: "魔物/特殊",
    13: "盾牌/饰品",
    14: "道具/材料/杂物",
    15: "无/占位",
}

ITEM_USE_LABELS: dict[int, str] = {
    0: "无",
    1: "攻击武器/魔法",
    2: "恢复药/恢复杖",
    3: "连携石",
    4: "异常恢复杖",
    5: "解毒/圣水/露",
    6: "辅助魔法/杖",
    7: "妨害魔法/杖",
    8: "传送杖",
    9: "救援杖",
    10: "计略/大魔法",
    12: "宝箱钥匙",
    13: "炼成材料",
    14: "考试票证",
    15: "能力提升道具",
    16: "档案/果实",
    17: "随机箱",
    18: "金币掉落",
    19: "礼物/点心",
    20: "食材",
    21: "魔道宝石",
    22: "换金道具",
    23: "魔响石",
    24: "商会通知",
    25: "任务/剧情/杂物",
    26: "盾牌",
    27: "魔道之杖",
    28: "面具/宝珠",
    29: "戒指",
}

ITEM_FILTER_CATEGORIES: tuple[str, ...] = (
    "全部",
    "仅 Mod 新增/修改",
    "未保存修改",
    "剑",
    "枪",
    "斧",
    "弓",
    "拳套",
    "黑魔法",
    "白魔法",
    "魔物/特殊",
    "盾牌/饰品",
    "军团契约",
    "坐骑契约",
    "招募/遣散契约",
    "特技书/魔导书/档案",
    "随机武具箱",
    "消耗品/钥匙/票证",
    "炼成材料/魔响石",
    "礼物/食材/换金/任务",
    "其他",
)


def classify_item(key: str, kind: int, usage: int) -> tuple[str, str]:
    """Return (filter_category, display_label) for any Item.bin entry."""
    if kind in ITEM_KIND_LABELS and kind not in (14, 15):
        lbl = ITEM_KIND_LABELS[kind]
        return lbl, lbl
    if kind == 14:
        if key.startswith("IID_G0_Legion_"):
            return "军团契约", "军团契约"
        if key.startswith("IID_G0_Mount_"):
            return "坐骑契约", "坐骑契约"
        if key.startswith("IID_G0_Recruit_"):
            return "招募/遣散契约", "招募契约"
        if key.startswith("IID_G0_Dismiss_"):
            return "招募/遣散契约", "遣散契约"
        if usage == 16:
            if key.startswith("IID_G0_MagicBook_"):
                return "特技书/魔导书/档案", "魔导书"
            if key.startswith("IID_G0_TH_Book_"):
                return "特技书/魔导书/档案", "特技书"
            if key.startswith("IID_G0_ShunaFruit_"):
                return "特技书/魔导书/档案", "修娜之实"
            return "特技书/魔导书/档案", "档案/习得"
        if usage == 17:
            return "随机武具箱", "随机箱"
        if usage in (2, 3, 5, 12, 14, 15):
            return "消耗品/钥匙/票证", "消耗/钥匙"
        if usage in (13, 23):
            return "炼成材料/魔响石", "炼成/魔响石"
        return "礼物/食材/换金/任务", ITEM_USE_LABELS.get(usage, "礼物/杂物")
    return "其他", "其他"

CORE_WEAPON_FIELDS: list[tuple[str, str, str]] = [
    ("威力", "威力", "u8"),
    ("命中", "命中", "s16"),
    ("必殺", "必杀", "s16"),
    ("重さ", "重量", "u8"),
    ("耐久", "耐久", "u8"),
    ("内射程", "内射程", "u8"),
    ("外射程", "外射程", "u8"),
    ("HP回復率", "HP回复率", "u8"),
    ("魔法回復率", "魔法回复率", "u8"),
]

EQUIP_BONUS_FIELDS: list[tuple[str, str]] = [
    ("物理攻撃", "物理攻击"),
    ("魔法攻撃", "魔法攻击"),
    ("物理防御", "物理防御"),
    ("魔法防御", "魔法防御"),
    ("回避", "回避"),
    ("必避", "必避"),
    ("攻速", "攻速"),
    ("HP", "HP"),
    ("力", "力量"),
    ("魔力", "魔力"),
    ("技", "技巧"),
    ("速さ", "速度"),
    ("幸運", "幸运"),
    ("守備", "防守"),
    ("魔防", "魔防"),
    ("魅力", "魅力"),
    ("視界", "视界"),
    ("移動", "移动"),
]

PROF_FIELDS: list[tuple[str, str]] = [
    ("剣", "剑"),
    ("槍", "枪"),
    ("斧", "斧"),
    ("弓", "弓"),
    ("格闘", "格斗"),
    ("黒魔", "黑魔"),
    ("白魔", "白魔"),
    ("特殊", "特殊"),
]

SKILL_ARRAY_FIELDS: list[tuple[str, str]] = [
    ("装備スキル", "装备特技"),
    ("所持スキル", "持有特技"),
    ("付与スキル", "使用习得/赋予特技"),
    ("解除スキル", "解除状态特技"),
    ("必要スキル", "所需前置特技"),
    ("禁止スキル", "禁止装备特技"),
]

EFFECT_FIELDS: list[tuple[str, str]] = [
    ("発動エフェクト", "发动特效"),
    ("発射(移動)エフェクト", "发射/移动特效"),
    ("着弾エフェクト", "着弹特效"),
    ("命中エフェクト", "命中特效"),
    ("アセットフラグ", "资产标记"),
    ("アイコン名", "图标名"),
]

ITEM_FIELD_ZH: dict[str, str] = {
    "名前": "名称文本键",
    "引数": "名称参数",
    "ヘルプ": "说明文本键",
    "引数0": "说明参数列表",
    "種類": "主分类",
    "用途": "用途",
    "対象": "作用对象",
    "値段": "买价(金币)",
    "売値": "卖价(金币)",
    "価値": "因果价值等级",
    "基礎経験": "基础经验",
    "固定経験": "固定经验",
    "耐久": "耐久/使用次数",
    "威力": "威力",
    "重さ": "重量",
    "汚染値": "污染值",
    "支援スコア": "支援点数",
    "内射程": "最小射程",
    "外射程": "最大射程",
    "素材": "素材类型",
    "味": "风味值",
    "グレード": "品阶等级",
    "HP回復率": "HP回复率",
    "魔法回復率": "魔法回复率",
    "剣": "所需剑熟练度",
    "槍": "所需枪熟练度",
    "斧": "所需斧熟练度",
    "弓": "所需弓熟练度",
    "格闘": "所需拳套熟练度",
    "黒魔": "所需黑魔熟练度",
    "白魔": "所需白魔熟练度",
    "特殊": "所需特殊熟练度",
    "物理攻撃": "物攻补正",
    "魔法攻撃": "魔攻补正",
    "物理防御": "物防补正",
    "魔法防御": "魔防补正",
    "命中": "命中补正",
    "回避": "回避补正",
    "必殺": "必杀补正",
    "必避": "必杀回避补正",
    "攻速": "攻速补正",
    "HP": "HP补正",
    "力": "力量补正",
    "魔力": "魔力补正",
    "技": "技巧补正",
    "速さ": "速度补正",
    "幸運": "幸运补正",
    "守備": "防守补正",
    "魔防": "魔防补正",
    "魅力": "魅力补正",
    "視界": "视界补正",
    "移動": "移动补正",
    "装備スキル": "装备特技",
    "所持スキル": "持有特技",
    "使用スキル": "使用战技",
    "付与スキル": "习得/赋予特技",
    "解除スキル": "解除特技",
    "必要スキル": "必要特技",
    "禁止スキル": "禁止特技",
    "修理素材": "修理素材",
    "素材数": "修理素材数",
    "費用": "修理费用",
    "錬成先": "锻造目标",
    "錬成素材": "锻造素材",
    "素材数#2": "锻造素材数",
    "費用#2": "锻造费用",
    "条件": "锻造条件",
    "フラグ": "标志位掩码",
    "変換先": "转换目标",
    "変換数": "转换数量",
    "抽選グループ": "抽奖池分组",
    "分類": "分类标签",
    "カテゴリ": "图标/分组编号",
    "レア度": "稀有度",
    "発動エフェクト": "发动特效",
    "発射(移動)エフェクト": "发射/移动特效",
    "着弾エフェクト": "着弹特效",
    "命中エフェクト": "命中特效",
    "アセットフラグ": "资产标记",
    "アイコン名": "图标名",
}

CATEGORY_TAG_ZH: dict[str, str] = {
    "なし": "无",
    "釣り": "钓鱼",
    "本": "书籍",
    "弓": "弓",
    "チェス": "棋艺",
    "化粧": "化妆",
    "服飾": "服饰",
    "鍛錬": "锻炼",
    "動物": "动物",
    "農業": "农业",
    "刃物": "刀剑利器",
    "花": "花卉",
    "甘味": "甜点",
    "絵": "绘画",
    "酒": "美酒",
    "宝石": "宝石",
    "野菜": "蔬菜",
    "辛味": "辛辣",
    "音楽": "音乐",
    "料理": "料理",
    "戦闘": "战斗",
    "魚": "鱼类",
    "魔法": "魔法",
    "肉": "肉类",
    "馬": "马匹",
    "旅行": "旅行",
    "飲み物": "饮品",
    "高級品": "高级品",
    "女性": "女性向",
    "勲章": "勋章",
    "子供": "孩童向",
    "芸術": "艺术",
    "テフ": "特芙",
    "遺物": "遗物",
}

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

_EXTRA_SPOT_ZH: dict[str, str] = {
    "セント・メリーダ支部": "圣·梅利达分部",
    "セント・メリーダ": "圣·梅利达",
    "ディムテーヌ農園": "迪姆提努农园",
    "メッシリーナ": "梅西利纳",
    "ブレストン": "布雷斯顿",
    "オレンス": "奥伦斯",
    "マオン": "马昂",
    "カッシート": "卡西托",
    "ダ・ミナ": "达·米纳",
    "リベイラ": "利贝拉",
    "グラン・アラゴン": "格兰·阿拉贡",
    "モンス": "蒙斯",
    "パンドラ": "潘多拉",
    "メガエラ": "梅加埃拉",
    "ジーマ": "吉玛",
    "G0_芙朵拉": "芙朵拉",
}

_SHOP_SUFFIX_ZH: dict[str, str] = {
    "武器屋": "武器店",
    "道具屋": "道具店",
    "市場": "市场",
    "手形屋": "票证店",
    "酒場": "酒馆",
    "飲み物係": "调饮师",
    "アンナの店": "安娜的秘密商店",
}

_LOTTERY_EXTRA_ZH: dict[str, str] = {
    "ダグシオン上層": "鞑古席翁上层",
    "個人行動探索": "个人行动·探索",
    "個人行動実戦": "个人行动·实战",
    "個人行動訓練": "个人行动·训练",
    "サンプル1": "测试样本 1",
    "サンプル2": "测试样本 2",
    "虫真珠_サブクエストTUT": "虫珍珠 (支线教程)",
    "虫真珠_サブクエスト": "虫珍珠 (支线任务)",
    "大粒の虫真珠_サブクエスト": "大粒虫珍珠 (支线任务)",
    "マミー金": "木乃伊金币",
    "馬": "野生马",
    "汗血馬": "汗血马",
    "黒馬": "黑马",
    "ユニコーン": "莫诺凯洛斯",
    "オルニウス": "野生欧鲁尼乌斯",
    "白羽のオルニウス": "白羽欧鲁尼乌斯",
    "メガニウス": "美加尼乌斯",
    "赤羽のメガニウス": "红羽美加尼乌斯",
    "マジニウス": "玛吉尼乌斯",
    "黒羽のマジニウス": "黑羽玛吉尼乌斯",
    "ペガサス": "野生飞马",
    "ダークペガサス": "暗飞马",
    "ファルコン": "圣飞马",
    "レッドファルコン": "红圣飞马",
    "バウ": "野生巴乌",
    "レッドバウ": "红巴乌",
    "ブラックバウ": "黑巴乌",
    "ダグザンゾウ": "萨拉弥斯战象",
    "ノブタ": "沙猪",
    "ヤク": "亚库牛",
    "クサリク": "库沙里克",
    "オオカミ肉": "狼肉",
    "サソリ肉": "沙之主肉",
    "海獣肉": "海兽肉",
    "トカゲ肉": "飞蜥蜴肉",
    "砂虫肉": "沙虫肉",
    "クマ肉": "熊肉",
    "ルフ肉": "鲁弗肉",
    "巨大肉": "巨大肉",
}

FLAG_BITS: list[tuple[int, str]] = [
    (0, "bit0 (魔物/特殊/竞技)"),
    (1, "bit1 (神器/遗产系)"),
    (2, "bit2 (魔物固有攻击)"),
    (4, "bit4 (特殊限制)"),
    (5, "bit5 (开启抽奖箱)"),
    (6, "bit6 (全体恢复系)"),
    (7, "bit7 (大魔法/计略)"),
    (8, "bit8 (教程/敌人专属)"),
    (9, "bit9 (关键/不可丢弃)"),
    (10, "bit10 (邪剑/特殊)"),
    (11, "bit11 (消耗种子/饵)"),
    (12, "bit12 (白魔法/杖)"),
    (13, "bit13 (古具/材料)"),
    (14, "bit14 (专武/改)"),
]

# Custom G0 condition IDs evaluated in Skill.bin (`引数１` when `対象 == 3`)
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

_ARG_TAG_RE = re.compile(r"\{(\d+)\}")


def _sha256_bytes(data: bytes) -> bytes:
    return hashlib.sha256(data).digest()


def _backup_file(path: Path) -> Path | None:
    """Create a .bak (or .bakN) backup atomically; clean up partial files on failure."""
    if not path.is_file():
        return None
    bak = path.with_name(path.name + ".bak")
    idx = 1
    while bak.exists():
        bak = path.with_name(f"{path.name}.bak{idx}")
        idx += 1
    tmp_bak = path.with_name(f".{bak.name}.tmp-{os.getpid()}")
    try:
        shutil.copy2(path, tmp_bak)
        os.replace(tmp_bak, bak)
    except Exception:
        tmp_bak.unlink(missing_ok=True)
        bak.unlink(missing_ok=True)
        raise
    return bak


def _encode_arg_text(text: str) -> bytes:
    """Encode UTF-8 MSBT text, restoring `{n}` placeholders to FEFW control tags."""
    out = bytearray()
    last = 0
    for m in _ARG_TAG_RE.finditer(text):
        out.extend(text[last:m.start()].encode("utf-8"))
        idx = int(m.group(1)) & 0xFF
        out.extend(b"\x0e\x01\x00" + bytes([idx]) + b"\x00\x00\x00")
        last = m.end()
    out.extend(text[last:].encode("utf-8"))
    out.append(0)
    return bytes(out)


def _update_segments_for_edited_text(
    orig_segs: list[str | int],
    new_text: str,
    *,
    default_encode_new_tags: bool,
) -> list[str | int]:
    """Update edited MSBT text while preserving literal `{n}` tokens vs real argument slots."""
    import difflib

    orig_tokens: list[tuple[str, int]] = []
    lit_ids: set[int] = set()
    arg_ids: set[int] = set()
    for seg in orig_segs:
        if isinstance(seg, int) and not isinstance(seg, bool):
            orig_tokens.append(("arg", seg))
            arg_ids.add(seg)
        else:
            for m in _ARG_TAG_RE.finditer(str(seg)):
                tid = int(m.group(1))
                orig_tokens.append(("lit", tid))
                lit_ids.add(tid)

    new_matches = list(_ARG_TAG_RE.finditer(new_text))
    if not new_matches:
        return [new_text]

    is_arg_flags: list[bool | None] = [None] * len(new_matches)
    if len(new_matches) == len(orig_tokens):
        is_arg_flags = [kind == "arg" for kind, _tid in orig_tokens]
    else:
        orig_ids = [tid for _k, tid in orig_tokens]
        new_ids = [int(m.group(1)) for m in new_matches]
        sm = difflib.SequenceMatcher(None, orig_ids, new_ids, autojunk=False)
        for block in sm.get_matching_blocks():
            for k in range(block.size):
                is_arg_flags[block.b + k] = (orig_tokens[block.a + k][0] == "arg")
        for j, m in enumerate(new_matches):
            if is_arg_flags[j] is None:
                tid = int(m.group(1))
                if tid in arg_ids and tid not in lit_ids:
                    is_arg_flags[j] = True
                elif tid in lit_ids and tid not in arg_ids:
                    is_arg_flags[j] = False
                else:
                    is_arg_flags[j] = default_encode_new_tags

    out: list[str | int] = []
    buf: list[str] = []
    last = 0
    for j, m in enumerate(new_matches):
        if m.start() > last:
            buf.append(new_text[last:m.start()])
        if is_arg_flags[j]:
            if buf:
                out.append("".join(buf))
                buf.clear()
            out.append(int(m.group(1)))
        else:
            buf.append(m.group(0))
        last = m.end()
    if last < len(new_text):
        buf.append(new_text[last:])
    if buf or not out:
        out.append("".join(buf))
    return out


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
        return skc.parse_2d_skill_list(raw)
    if ftype in ("u8[]", "s8[]", "u16[]", "s16[]", "s32[]", "f32[]"):
        elem_t = ftype[:-2]
        if isinstance(raw, list):
            return [coerce_field_value(elem_t, x) for x in raw]
        parts = [x.strip() for x in str(raw).replace("，", ",").split(",") if x.strip()]
        return [coerce_field_value(elem_t, x) for x in parts]
    return raw


def default_mod_dir() -> Path | None:
    if (DEFAULT_MYMOD_DIR / "g0-data" / "GameData" / "Item.bin").is_file():
        return DEFAULT_MYMOD_DIR
    fallback = HERE / "FEFW-Veyle" / "romfs"
    if (fallback / "GameData" / "Item.bin").is_file():
        return fallback
    return None


@dataclass
class ItemRowStatus:
    row_idx: int
    key: str
    zh_name: str
    filter_cat: str
    kind_label: str
    origin_status: str  # "vanilla" | "mod_added" | "mod_modified"
    session_edited: bool


class ItemConfigSession:
    """Interactive Item.bin + Item.msbt.zst browser, editor, and exporter."""

    def __init__(self, vanilla_root: Path, mod_root: Path | None = None):
        self.vanilla_root = vanilla_root
        self.van_gd = mp._find_vanilla_gamedata(vanilla_root)

        self.mod_input_root = mod_root
        self.mod_data_root = mp.resolve_mod_data_root(mod_root) if mod_root else None
        self.mod_gd = mp.resolve_mod_gamedata_dir(mod_root) if mod_root else None
        self.mod_pack_root = self._detect_mod_pack_root(self.mod_data_root)

        self.van_item_path = self.van_gd / "Item.bin"
        self.mod_item_path = (
            self.mod_gd / "Item.bin"
            if (self.mod_gd and (self.mod_gd / "Item.bin").is_file())
            else None
        )

        self.van_bf: gb.BinFile = gb.read_bin(self.van_item_path)
        self.base_bf: gb.BinFile = (
            gb.read_bin(self.mod_item_path) if self.mod_item_path else self.van_bf
        )
        self.cur_bf: gb.BinFile = copy.deepcopy(self.base_bf)

        # Indexes for fast status & revert lookup
        self._van_item_map: dict[str, tuple[int, gb.Row]] = {}
        self._base_item_map: dict[str, tuple[int, gb.Row]] = {}
        self._rebuild_baseline_maps()

        # Localized catalogs (layered: mod MSBT > vanilla MSBT > json fallback)
        cn_path = HERE / "chinese_names.json"
        self._cn: dict[str, dict[str, str]] = (
            json.loads(cn_path.read_text(encoding="utf-8")) if cn_path.is_file() else {}
        )
        self._item_ids = self._load_json(HERE / "item_ids.json")
        self._skill_ids = self._load_json(HERE / "skill_ids.json")

        self.van_item_msg_path = self._find_msg_file(vanilla_root, "Item.msbt.zst", prefer_mod=False)
        self.mod_item_msg_path = self._find_msg_file(vanilla_root, "Item.msbt.zst", prefer_mod=True)
        self.item_msg_doc: msbt.MsbtDocument | None = (
            msbt.load_doc(str(self.mod_item_msg_path))
            if self.mod_item_msg_path and self.mod_item_msg_path.is_file()
            else None
        )
        self._base_item_msgs: dict[str, str] = (
            self._read_doc_texts(self.item_msg_doc) if self.item_msg_doc else {}
        )
        self._base_item_msgs_plain: dict[str, str] = (
            self.item_msg_doc.get_texts(preserve_args=False) if self.item_msg_doc else {}
        )
        self._base_item_arg_labels: set[str] = (
            self.item_msg_doc.arg_labels() if self.item_msg_doc else set()
        )
        self._base_item_arg_segments: dict[str, list[str | int]] = (
            self._read_doc_arg_segments(self.item_msg_doc) if self.item_msg_doc else {}
        )
        van_msg_doc = (
            msbt.load_doc(str(self.van_item_msg_path))
            if self.van_item_msg_path and self.van_item_msg_path.is_file()
            else None
        )
        self._van_item_msgs: dict[str, str] = (
            self._read_doc_texts(van_msg_doc) if van_msg_doc is not None else {}
        )
        self._van_item_msgs_plain: dict[str, str] = (
            van_msg_doc.get_texts(preserve_args=False) if van_msg_doc is not None else {}
        )
        self._van_item_arg_labels: set[str] = (
            van_msg_doc.arg_labels() if van_msg_doc is not None else set()
        )
        self._van_item_arg_segments: dict[str, list[str | int]] = (
            self._read_doc_arg_segments(van_msg_doc) if van_msg_doc is not None else {}
        )

        self._skill_msgs: dict[str, str] = {}
        self._skill_rows: dict[str, gb.Row] = {}
        self._skill_dlc_rows: list[tuple[str, gb.Row]] = []
        self.van_skill_path = self.van_gd / "Skill.bin"
        self.mod_skill_path = (
            self.mod_gd / "Skill.bin"
            if (self.mod_gd and (self.mod_gd / "Skill.bin").is_file())
            else None
        )
        self.van_skill_bf: gb.BinFile | None = (
            gb.read_bin(self.van_skill_path) if self.van_skill_path.is_file() else None
        )
        self.base_skill_bf: gb.BinFile | None = (
            gb.read_bin(self.mod_skill_path) if self.mod_skill_path else self.van_skill_bf
        )
        self.cur_skill_bf: gb.BinFile | None = (
            copy.deepcopy(self.base_skill_bf) if self.base_skill_bf else None
        )
        self._van_skill_map: dict[str, tuple[int, gb.Row]] = {}
        self._base_skill_map: dict[str, tuple[int, gb.Row]] = {}
        self._skill_origin_cache: dict[str, str] = {}
        self._rebuild_skill_baseline_maps()

        self.van_skill_msg_path = self._find_msg_file(vanilla_root, "Skill.msbt.zst", prefer_mod=False)
        self.mod_skill_msg_path = self._find_msg_file(vanilla_root, "Skill.msbt.zst", prefer_mod=True)
        self.skill_msg_doc: msbt.MsbtDocument | None = (
            msbt.load_doc(str(self.mod_skill_msg_path))
            if self.mod_skill_msg_path and self.mod_skill_msg_path.is_file()
            else None
        )
        self._base_skill_msgs: dict[str, str] = (
            self._read_doc_texts(self.skill_msg_doc) if self.skill_msg_doc else {}
        )
        self._base_skill_msgs_plain: dict[str, str] = (
            self.skill_msg_doc.get_texts(preserve_args=False) if self.skill_msg_doc else {}
        )
        self._base_skill_arg_labels: set[str] = (
            self.skill_msg_doc.arg_labels() if self.skill_msg_doc else set()
        )
        self._base_skill_arg_segments: dict[str, list[str | int]] = (
            self._read_doc_arg_segments(self.skill_msg_doc) if self.skill_msg_doc else {}
        )
        van_skill_msg_doc = (
            msbt.load_doc(str(self.van_skill_msg_path))
            if self.van_skill_msg_path and self.van_skill_msg_path.is_file()
            else None
        )
        self._van_skill_msgs: dict[str, str] = (
            self._read_doc_texts(van_skill_msg_doc) if van_skill_msg_doc is not None else {}
        )
        self._van_skill_msgs_plain: dict[str, str] = (
            van_skill_msg_doc.get_texts(preserve_args=False) if van_skill_msg_doc is not None else {}
        )
        self._van_skill_arg_labels: set[str] = (
            van_skill_msg_doc.arg_labels() if van_skill_msg_doc is not None else set()
        )
        self._van_skill_arg_segments: dict[str, list[str | int]] = (
            self._read_doc_arg_segments(van_skill_msg_doc) if van_skill_msg_doc is not None else {}
        )

        self.all_skills: list[tuple[str, str, str]] = []
        self._load_skills()

        self._spot_map: dict[str, str] = {}
        self._shop_type_msgs: dict[str, str] = {}
        self._load_spot_and_shop_names()

        self.van_legion_path = self.van_gd / "Legion.bin"
        self.mod_legion_path = (
            self.mod_gd / "Legion.bin"
            if (self.mod_gd and (self.mod_gd / "Legion.bin").is_file())
            else None
        )
        self.van_legion_bf: gb.BinFile | None = (
            gb.read_bin(self.van_legion_path) if self.van_legion_path.is_file() else None
        )
        self.base_legion_bf: gb.BinFile | None = (
            gb.read_bin(self.mod_legion_path) if self.mod_legion_path else self.van_legion_bf
        )
        self.cur_legion_bf: gb.BinFile | None = (
            copy.deepcopy(self.base_legion_bf) if self.base_legion_bf else None
        )
        self._legion_msgs: dict[str, str] = {}
        self._load_legion_msgs()

        self._person_rows: dict[str, gb.Row] = {}
        self._person_msgs: dict[str, str] = {}
        self._live_companion_bins_provider: Any = None
        self._load_persons()

        self._item_dirty = False
        self._msg_dirty = False
        self._legion_dirty = False
        self._skill_dirty = False
        self._skill_msg_dirty = False
        self._deleted_skill_ids: set[str] = set()
        self._base_disk_sha: dict[str, str | None] = self._snapshot_base_disk_shas()
        self._session_rev = 1
        self._exported_romfs_files: dict[tuple[int, int], dict[str, str | None]] = {}
        self._exported_project_files: dict[tuple[int, int], dict[str, str | None]] = {}
        self._own_deleted_project_keys: dict[tuple[int, int], dict[str, str]] = {}

    @staticmethod
    def _load_json(path: Path) -> dict[str, Any]:
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}

    @staticmethod
    def _detect_mod_pack_root(data_root: Path | None) -> Path | None:
        if data_root is None:
            return None
        if data_root.name.lower() == "g0-data":
            return data_root.parent
        if (data_root / "resources.bin").is_file() or (data_root.parent / "resource-manifest.json").is_file():
            return data_root.parent
        return None

    def is_g0_mod(self) -> bool:
        return self.mod_pack_root is not None and self.mod_data_root is not None and (
            self.mod_data_root.name.lower() == "g0-data"
            or (self.mod_data_root / "resources.bin").is_file()
            or (self.mod_pack_root / "resource-manifest.json").is_file()
        )

    def _find_msg_file(self, vanilla_root: Path, filename: str, *, prefer_mod: bool) -> Path | None:
        if prefer_mod and self.mod_data_root:
            cand = self.mod_data_root / "Msg" / "CNzh" / filename
            if cand.is_file():
                return cand
        van_dir = mp._find_vanilla_msg_dir(vanilla_root, "CNzh")
        if van_dir and (van_dir / filename).is_file():
            return van_dir / filename
        fallback = HERE / "CNzh" / filename
        return fallback if fallback.is_file() else None

    @staticmethod
    def _read_doc_texts(doc: msbt.MsbtDocument) -> dict[str, str]:
        return {label: _decode_arg_text(doc, label) for label in doc.labels}

    @staticmethod
    def _read_doc_arg_segments(doc: msbt.MsbtDocument) -> dict[str, list[str | int]]:
        if doc.utf16:
            return {}
        out: dict[str, list[str | int]] = {}
        for label in doc.arg_labels():
            idx = doc.labels[label]
            try:
                out[label] = msbt.split_utf8_arg_segments(doc.txt_entries[idx])
            except ValueError:
                continue
        return out

    def _rebuild_baseline_maps(self) -> None:
        vt = self.van_bf.table("アイテム")
        bt = self.base_bf.table("アイテム")
        self._van_item_map = {r.key: (i, r) for i, r in enumerate(vt.rows)} if vt else {}
        self._base_item_map = {r.key: (i, r) for i, r in enumerate(bt.rows)} if bt else {}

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

    def _load_spot_and_shop_names(self) -> None:
        spot_msg_p = self._find_msg_file(self.vanilla_root, "Spot.msbt.zst", prefer_mod=False)
        spot_msgs = msbt.read(str(spot_msg_p)) if spot_msg_p and spot_msg_p.is_file() else {}
        gmap_p = self.van_gd / "Gmap.bin"
        if gmap_p.is_file():
            tbl = gb.read_bin(gmap_p).table("スポット")
            if tbl:
                for r in tbl.rows:
                    zh = spot_msgs.get(r.values.get("名前", ""), "")
                    if zh:
                        self._spot_map[r.key] = zh
        fac_p = self._find_msg_file(self.vanilla_root, "System_Facility.msbt.zst", prefer_mod=False)
        if fac_p and fac_p.is_file():
            self._shop_type_msgs = msbt.read(str(fac_p))

    def _load_legion_msgs(self) -> None:
        van_lm = self._find_msg_file(self.vanilla_root, "Legion.msbt.zst", prefer_mod=False)
        mod_lm = self._find_msg_file(self.vanilla_root, "Legion.msbt.zst", prefer_mod=True)
        if van_lm and van_lm.is_file():
            self._legion_msgs.update(msbt.read(str(van_lm)))
        if mod_lm and mod_lm.is_file() and mod_lm != van_lm:
            self._legion_msgs.update(msbt.read(str(mod_lm)))

    def _load_persons(self) -> None:
        van_pm = self._find_msg_file(self.vanilla_root, "Person.msbt.zst", prefer_mod=False)
        mod_pm = self._find_msg_file(self.vanilla_root, "Person.msbt.zst", prefer_mod=True)
        if van_pm and van_pm.is_file():
            self._person_msgs.update(msbt.read(str(van_pm)))
        if mod_pm and mod_pm.is_file() and mod_pm != van_pm:
            self._person_msgs.update(msbt.read(str(mod_pm)))
        pbin = None
        if self.mod_gd and (self.mod_gd / "Person.bin").is_file():
            pbin = self.mod_gd / "Person.bin"
        elif (self.van_gd / "Person.bin").is_file():
            pbin = self.van_gd / "Person.bin"
        if pbin is not None:
            tbl = gb.read_bin(pbin).table("個人")
            if tbl:
                self._person_rows = {r.key: r for r in tbl.rows if r.key}

    # ------------------------------------------------------------------ Names & formatting
    def msg_text(self, label: str) -> str:
        if not label:
            return ""
        if self.item_msg_doc is not None and label in self.item_msg_doc.labels:
            return _decode_arg_text(self.item_msg_doc, label)
        return self._van_item_msgs.get(label, "")

    @staticmethod
    def _update_doc_msg_text(
        doc: msbt.MsbtDocument | None,
        van_arg_labels: set[str],
        label: str,
        text: str,
    ) -> bool:
        if not label or doc is None:
            return False
        cur = _decode_arg_text(doc, label)
        if cur == text and label in doc.labels:
            return False
        default_enc = (label in van_arg_labels) or ("_H_" in label)
        if not doc.utf16 and label in doc.labels:
            blob = doc.txt_entries[doc.labels[label]]
            if msbt.has_utf8_arg_tags(blob) or _ARG_TAG_RE.search(cur):
                try:
                    orig_segs = msbt.split_utf8_arg_segments(blob)
                    new_segs = _update_segments_for_edited_text(
                        orig_segs, text, default_encode_new_tags=default_enc,
                    )
                    doc.set_segments(label, new_segs)
                    return True
                except ValueError:
                    pass
        doc.set_text(label, text, encode_args=default_enc)
        return True

    def set_msg_text(self, label: str, text: str) -> None:
        if self._update_doc_msg_text(self.item_msg_doc, self._van_item_arg_labels, label, text):
            self._msg_dirty = True
            self._session_rev += 1

    def skill_msg_text(self, label: str) -> str:
        if not label:
            return ""
        if self.skill_msg_doc is not None and label in self.skill_msg_doc.labels:
            return _decode_arg_text(self.skill_msg_doc, label)
        return self._van_skill_msgs.get(label) or self._skill_msgs.get(label, "")

    def set_skill_msg_text(self, label: str, text: str) -> None:
        if self._update_doc_msg_text(self.skill_msg_doc, self._van_skill_arg_labels, label, text):
            self._skill_msgs[label] = text
            self._skill_msg_dirty = True
            self._session_rev += 1

    def item_name(self, iid: str, name_key: str = "") -> str:
        if not iid:
            return ""
        if not name_key:
            row = self.find_item_row(iid)
            if row is not None:
                name_key = str(row.values.get("名前", ""))
        if name_key:
            t = self.msg_text(name_key)
            if t:
                return t
        h = f"{core.id_hash(iid):08x}"
        zh = self._cn.get("items", {}).get(h, "")
        if zh:
            return zh
        meta = self._item_ids.get(h, {})
        return meta.get("en") or meta.get("jp") or iid.removeprefix("IID_")

    def item_help_preview(self, row: gb.Row) -> str:
        hlabel = str(row.values.get("ヘルプ", ""))
        tmpl = self.msg_text(hlabel)
        args = [str(x) for x in row.values.get("引数0", [])]
        return format_help_preview(tmpl, args)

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

        # Match spell/item IDs like SID_ファイアー -> IID_ファイアー -> 火焰
        cand_iid = "IID_" + sid.removeprefix("SID_")
        if self.find_item_row(cand_iid) is not None:
            return self.item_name(cand_iid)

        # Fallback: first clause of Chinese skill help text if available
        sr = self._skill_rows.get(sid)
        if sr is not None:
            hk = str(sr.values.get("ヘルプ", ""))
            ht = self._skill_msgs.get(hk, "")
            if ht:
                args = [str(x) for x in sr.values.get("引数0", [])]
                return format_help_preview(ht, args).rstrip("。")

        return sid.removeprefix("SID_")

    def shop_group_label(self, group_name: str) -> str:
        if group_name == "G0_RMAP_Reception":
            return "随机地图接待处"
        if group_name.startswith("ヴァンダル商会"):
            base = self._shop_type_msgs.get("MID_Shop_Talimun", "旺达尔商会")
            rest = group_name.removeprefix("ヴァンダル商会").lstrip("_")
            return f"{base} · {rest}" if rest else base
        if group_name.endswith("商人"):
            place = group_name[:-2]
            pzh = _EXTRA_SPOT_ZH.get(place) or self._spot_map.get(place) or place
            return f"{pzh} · 旅行商人"
        if "_" in group_name:
            place, suff = group_name.rsplit("_", 1)
            pzh = _EXTRA_SPOT_ZH.get(place) or self._spot_map.get(place) or place
            szh = _SHOP_SUFFIX_ZH.get(suff, suff)
            return f"{pzh} · {szh}"
        return group_name

    def lottery_group_label(self, group_name: str) -> str:
        if group_name in _LOTTERY_EXTRA_ZH:
            return _LOTTERY_EXTRA_ZH[group_name]
        if "_友好LV_" in group_name:
            animal, lv = group_name.split("_友好LV_", 1)
            azh = _LOTTERY_EXTRA_ZH.get(animal, animal)
            return f"{azh} · 友好度 Lv.{lv}"
        cand_iid = f"IID_{group_name}"
        if self.find_item_row(cand_iid) is not None:
            return self.item_name(cand_iid)
        return group_name

    @staticmethod
    def category_tag_label(tag: str) -> str:
        return CATEGORY_TAG_ZH.get(tag, tag)

    @staticmethod
    def field_label(fname: str) -> str:
        return ITEM_FIELD_ZH.get(fname, fname)

    # ------------------------------------------------------------------ Table access
    def items_table(self) -> gb.Table:
        tbl = self.cur_bf.table("アイテム")
        if tbl is None:
            raise ValueError("Item.bin 缺少 アイテム 表")
        return tbl

    def shops_table(self) -> gb.Table | None:
        return self.cur_bf.table("店")

    def lottery_table(self) -> gb.Table | None:
        return self.cur_bf.table("抽選")

    def value_table(self) -> gb.Table | None:
        return self.cur_bf.table("価値")

    def category_table(self) -> gb.Table | None:
        return self.cur_bf.table("分類")

    def find_item_row(self, iid: str) -> gb.Row | None:
        for r in self.items_table().rows:
            if r.key == iid:
                return r
        return None

    def item_picker_entries(self) -> list[tuple[str, str, str, str]]:
        out: list[tuple[str, str, str, str]] = []
        for r in self.items_table().rows:
            if not r.key or r.key.startswith(">") or r.key == "IID_無し":
                continue
            zh = self.item_name(r.key, str(r.values.get("名前", "")))
            fg, kl = classify_item(r.key, int(r.values.get("種類", 15)), int(r.values.get("用途", 0)))
            out.append((r.key, zh, fg, kl))
        return out

    def row_status(self, row_idx: int) -> ItemRowStatus:
        tbl = self.items_table()
        row = tbl.rows[row_idx]
        zh = self.item_name(row.key, str(row.values.get("名前", "")))
        fg, kl = classify_item(row.key, int(row.values.get("種類", 15)), int(row.values.get("用途", 0)))

        v_entry = self._van_item_map.get(row.key)
        b_entry = self._base_item_map.get(row.key)

        if b_entry is None:
            origin = "mod_added"
            session_edited = True
        else:
            if v_entry is None:
                origin = "mod_added"
            elif gb._row_diff(v_entry[1], b_entry[1]):
                origin = "mod_modified"
            else:
                origin = "vanilla"
                # Detect mod modifications that only altered MSBT text/placeholders
                if self._base_item_msgs:
                    for lbl_field in ("名前", "ヘルプ"):
                        lbl = str(b_entry[1].values.get(lbl_field, ""))
                        if not lbl:
                            continue
                        if lbl in self._van_item_msgs:
                            if lbl in self._base_item_msgs and self._base_item_msgs[lbl] != self._van_item_msgs[lbl]:
                                origin = "mod_modified"
                                break
                        elif lbl in self._base_item_msgs:
                            origin = "mod_modified"
                            break
            session_edited = bool(gb._row_diff(b_entry[1], row))

        # Check if associated MSBT name/help was edited in session
        if not session_edited and self.item_msg_doc is not None:
            for lbl_field in ("名前", "ヘルプ"):
                lbl = str(row.values.get(lbl_field, ""))
                if lbl and self.msg_text(lbl) != self._base_item_msgs.get(lbl, ""):
                    session_edited = True
                    break

        return ItemRowStatus(
            row_idx=row_idx,
            key=row.key,
            zh_name=zh,
            filter_cat=fg,
            kind_label=kl,
            origin_status=origin,
            session_edited=session_edited,
        )

    def vanilla_row_for(self, key: str) -> gb.Row | None:
        ent = self._van_item_map.get(key)
        return ent[1] if ent else None

    def base_row_for(self, key: str) -> gb.Row | None:
        ent = self._base_item_map.get(key)
        return ent[1] if ent else None

    # ------------------------------------------------------------------ Item mutations
    def update_item_row(
        self,
        row_idx: int,
        updates: dict[str, Any],
        *,
        name_zh: str | None = None,
        help_zh: str | None = None,
    ) -> None:
        tbl = self.items_table()
        row = tbl.rows[row_idx]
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
                self._item_dirty = True

        if name_zh is not None:
            n_lbl = str(row.values.get("名前", ""))
            if n_lbl:
                self.set_msg_text(n_lbl, name_zh)
        if help_zh is not None:
            h_lbl = str(row.values.get("ヘルプ", ""))
            if h_lbl:
                self.set_msg_text(h_lbl, help_zh)
        self._session_rev += 1

    def clone_item_row(
        self,
        src_idx: int,
        new_key: str,
        *,
        new_name_label: str = "",
        new_name_zh: str = "",
        new_help_label: str = "",
        new_help_zh: str = "",
    ) -> int:
        new_key = new_key.strip()
        if not new_key:
            raise ValueError("新道具内部编号 (IID_*) 不能为空")
        tbl = self.items_table()
        if any(r.key == new_key for r in tbl.rows):
            raise ValueError(f"内部编号已存在: {new_key}")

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
        if new_name_label:
            cloned.values["名前"] = new_name_label.strip()
            if new_name_zh:
                self.set_msg_text(new_name_label.strip(), new_name_zh)
        if new_help_label:
            cloned.values["ヘルプ"] = new_help_label.strip()
            if new_help_zh:
                self.set_msg_text(new_help_label.strip(), new_help_zh)

        tbl.rows.append(cloned)
        self._item_dirty = True
        self._session_rev += 1
        return len(tbl.rows) - 1

    def revert_item_row(self, row_idx: int, *, to_vanilla: bool = False) -> bool:
        tbl = self.items_table()
        row = tbl.rows[row_idx]
        src_map = self._van_item_map if to_vanilla else self._base_item_map
        ent = src_map.get(row.key)
        if ent is None:
            return False
        row.values = copy.deepcopy(ent[1].values)
        self._item_dirty = True
        self._session_rev += 1
        return True

    def delete_added_item_row(self, row_idx: int) -> bool:
        tbl = self.items_table()
        row = tbl.rows[row_idx]
        if row.key in self._van_item_map:
            raise ValueError("不能删除原版 Item.bin 固有条目（会破坏原生行索引）")
        # Keep vanilla prefix intact
        van_tbl = self.van_bf.table("アイテム")
        if van_tbl and row_idx < len(van_tbl.rows):
            raise ValueError("不能删除原版行位置内的条目")
        tbl.rows.pop(row_idx)
        for i in range(row_idx, len(tbl.rows)):
            tbl.rows[i].idx = i
        self._item_dirty = True
        self._session_rev += 1
        return True

    # ------------------------------------------------------------------ Shops, Lottery, Value
    def update_shop_row(self, group_name: str, row_idx: int, values: dict[str, Any]) -> None:
        tbl = self.shops_table()
        if tbl is None:
            raise ValueError("Item.bin 缺少 店 表")
        grp = next((g for g in tbl.groups if g.name == group_name), None)
        if grp is None:
            raise ValueError(f"未找到商店分组: {group_name}")
        row = grp.rows[row_idx]
        fmap = {f.unique_name: f for f in tbl.fields}
        coerced: dict[str, Any] = {}
        for k, raw_val in values.items():
            fdef = fmap.get(k)
            if fdef:
                coerced[k] = coerce_field_value(fdef.ftype, raw_val)
        target_items = coerced.get("交換対象", row.values.get("交換対象", []))
        target_counts = coerced.get("交換個数", row.values.get("交換個数", []))
        if len(target_items) != len(target_counts):
            raise ValueError("「交換対象」与「交換個数」数量必须一致")
        for k, val in coerced.items():
            if gb._norm_val(row.values.get(k)) != gb._norm_val(val):
                row.values[k] = val
                self._item_dirty = True
        self._session_rev += 1

    def add_shop_row(self, group_name: str, item_id: str, price: int = 0, stock: int = 0) -> int:
        tbl = self.shops_table()
        if tbl is None:
            raise ValueError("Item.bin 缺少 店 表")
        grp = next((g for g in tbl.groups if g.name == group_name), None)
        if grp is None:
            raise ValueError(f"未找到商店分组: {group_name}")
        max_er = max((r.excel_row for g in tbl.groups for r in g.rows), default=grp.excel_row)
        new_row = gb.Row(
            key=grp.name,
            idx=len(grp.rows),
            kind_flag=1,
            sub_flag=1,
            excel_row=max_er + 1,
            extra_q3=0,
            values={
                "名前": "",
                "アイテム": item_id.strip(),
                "販売条件": [],
                "交換対象": [],
                "交換個数": [],
                "値段": coerce_field_value("u16", price),
                "割引率": 0,
                "在庫数": coerce_field_value("u8", stock),
                "章補給": 0,
            },
            in_sheet_tbl=True,
        )
        grp.rows.append(new_row)
        self._item_dirty = True
        self._session_rev += 1
        return len(grp.rows) - 1

    def remove_shop_row(self, group_name: str, row_idx: int) -> None:
        tbl = self.shops_table()
        if tbl is None:
            return
        grp = next((g for g in tbl.groups if g.name == group_name), None)
        if grp is None or not (0 <= row_idx < len(grp.rows)):
            return
        grp.rows.pop(row_idx)
        for i in range(row_idx, len(grp.rows)):
            grp.rows[i].idx = i
        self._item_dirty = True
        self._session_rev += 1

    def update_lottery_row(self, group_name: str, row_idx: int, values: dict[str, Any]) -> None:
        tbl = self.lottery_table()
        if tbl is None:
            raise ValueError("Item.bin 缺少 抽選 表")
        grp = next((g for g in tbl.groups if g.name == group_name), None)
        if grp is None:
            raise ValueError(f"未找到抽奖分组: {group_name}")
        row = grp.rows[row_idx]
        fmap = {f.unique_name: f for f in tbl.fields}
        coerced: dict[str, Any] = {}
        for k, raw_val in values.items():
            fdef = fmap.get(k)
            if fdef:
                coerced[k] = coerce_field_value(fdef.ftype, raw_val)
        for k, val in coerced.items():
            if gb._norm_val(row.values.get(k)) != gb._norm_val(val):
                row.values[k] = val
                self._item_dirty = True
        self._session_rev += 1

    def add_lottery_row(self, group_name: str, item_id: str, weight: int = 10, cond: list[str] | None = None) -> int:
        tbl = self.lottery_table()
        if tbl is None:
            raise ValueError("Item.bin 缺少 抽選 表")
        grp = next((g for g in tbl.groups if g.name == group_name), None)
        if grp is None:
            raise ValueError(f"未找到抽奖分组: {group_name}")
        max_er = max((r.excel_row for g in tbl.groups for r in g.rows), default=grp.excel_row)
        new_row = gb.Row(
            key=grp.name,
            idx=len(grp.rows),
            kind_flag=1,
            sub_flag=1,
            excel_row=max_er + 1,
            extra_q3=0,
            values={
                "アイテム": item_id.strip(),
                "比重": coerce_field_value("u16", weight),
                "条件": list(cond or []),
            },
            in_sheet_tbl=True,
        )
        grp.rows.append(new_row)
        self._item_dirty = True
        self._session_rev += 1
        return len(grp.rows) - 1

    def remove_lottery_row(self, group_name: str, row_idx: int) -> None:
        tbl = self.lottery_table()
        if tbl is None:
            return
        grp = next((g for g in tbl.groups if g.name == group_name), None)
        if grp is None or not (0 <= row_idx < len(grp.rows)):
            return
        grp.rows.pop(row_idx)
        for i in range(row_idx, len(grp.rows)):
            grp.rows[i].idx = i
        self._item_dirty = True
        self._session_rev += 1

    def update_value_row(self, row_idx: int, req_karma: int, scrap_karma: int) -> None:
        tbl = self.value_table()
        if tbl is None:
            raise ValueError("Item.bin 缺少 価値 表")
        row = tbl.rows[row_idx]
        row.values["必要因果値"] = coerce_field_value("u16", req_karma)
        row.values["廃棄因果値"] = coerce_field_value("u16", scrap_karma)
        self._item_dirty = True
        self._session_rev += 1

    # ------------------------------------------------------------------ Cross-references
    def find_item_references(self, iid: str) -> dict[str, list[str]]:
        refs: dict[str, list[str]] = {
            "shops": [],
            "lotteries": [],
            "forge_from": [],
            "repair_for": [],
            "convert_from": [],
        }
        if not iid:
            return refs
        shop_tbl = self.shops_table()
        if shop_tbl:
            for g in shop_tbl.groups:
                for i, r in enumerate(g.rows):
                    if r.values.get("アイテム") == iid:
                        refs["shops"].append(
                            f"{self.shop_group_label(g.name)}[{i}] (价={r.values.get('値段', 0)}, 库存={r.values.get('在庫数', 0)})"
                        )
                    elif iid in r.values.get("交換対象", []):
                        refs["shops"].append(
                            f"{self.shop_group_label(g.name)}[{i}] 作为兑换素材 -> {self.item_name(r.values.get('アイテム', ''))}"
                        )
        lot_tbl = self.lottery_table()
        if lot_tbl:
            for g in lot_tbl.groups:
                for i, r in enumerate(g.rows):
                    if r.values.get("アイテム") == iid:
                        refs["lotteries"].append(f"{self.lottery_group_label(g.name)}[{i}] (比重={r.values.get('比重', 0)})")
        for r in self.items_table().rows:
            if r.values.get("錬成先") == iid:
                refs["forge_from"].append(f"{self.item_name(r.key)} ({r.key})")
            if r.values.get("修理素材") == iid:
                refs["repair_for"].append(f"{self.item_name(r.key)} ({r.key})")
            if r.values.get("変換先") == iid:
                refs["convert_from"].append(f"{self.item_name(r.key)} ({r.key})")
        return refs

    # ------------------------------------------------------------------ Linked Entities (Legion / Skill / Person / Lottery)
    def legion_table(self) -> gb.Table | None:
        return self.cur_legion_bf.table("軍団兵") if self.cur_legion_bf else None

    def find_legion_row(self, lid: str) -> gb.Row | None:
        tbl = self.legion_table()
        if tbl is None or not lid:
            return None
        return next((r for r in tbl.rows if r.key == lid), None)

    def legion_name(self, lid: str, name_key: str = "") -> str:
        if not name_key:
            lr = self.find_legion_row(lid)
            if lr is not None:
                name_key = str(lr.values.get("名前", ""))
        return self._legion_msgs.get(name_key, "") or lid.removeprefix("LID_")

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

        # Follow sub-skills if parent skill delegates its actual effect/help (e.g. 状态赋予/宝珠)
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

    def linked_entity_info(self, row: gb.Row) -> dict[str, Any]:
        info: dict[str, Any] = {"kind": "standard", "skills": [], "lottery": [], "legion": None, "person": None}

        # 1. Linked Legion (IID_G0_Legion_<LID>)
        if row.key.startswith("IID_G0_Legion_"):
            lid = row.key.removeprefix("IID_G0_Legion_")
            lrow = self.find_legion_row(lid)
            if lrow is not None:
                info["kind"] = "legion"
                gambit_sid = str(lrow.values.get("計略", ""))
                extra_sids = list(lrow.values.get("追加スキル", []))
                info["legion"] = {
                    "lid": lid,
                    "name": self.legion_name(lid, str(lrow.values.get("名前", ""))),
                    "help": self._legion_msgs.get(str(lrow.values.get("ヘルプ", "")), ""),
                    "row": lrow,
                    "gambit": self.describe_skill(gambit_sid) if gambit_sid else None,
                    "extra_skills": [d for s in extra_sids if (d := self.describe_skill(s)) is not None],
                }

        # 2. Linked Person (IID_G0_Recruit_* / IID_G0_Dismiss_*)
        elif row.key.startswith(("IID_G0_Recruit_", "IID_G0_Dismiss_")):
            slug = row.key.split("_", 3)[-1]
            pid = f"PID_G0_Recruit_{slug}"
            prow = self._person_rows.get(pid)
            if prow is not None:
                info["kind"] = "person"
                info["person"] = {
                    "pid": pid,
                    "name": self._person_msgs.get(str(prow.values.get("名前", "")), "") or pid,
                    "job": prow.values.get("兵種", ""),
                    "stats": {k: prow.values.get(k, 0) for k in ("HP", "力", "魔力", "技", "速さ", "幸運", "守備", "魔防", "魅力")},
                    "skills": list(prow.values.get("強制スキル", [])),
                }

        # 3. Linked Skills (使用スキル / 付与スキル / 装備スキル / 所持スキル)
        seen_sids: set[str] = set()
        for fld in ("使用スキル", "付与スキル", "装備スキル", "所持スキル"):
            val = row.values.get(fld)
            sids = [val] if isinstance(val, str) else (list(val) if isinstance(val, list) else [])
            for sid in sids:
                if sid and sid not in seen_sids:
                    seen_sids.add(sid)
                    d = self.describe_skill(sid)
                    if d is not None:
                        d["source_field"] = fld
                        info["skills"].append(d)

        # 4. Linked Lottery Group (抽選グループ)
        lgrp_name = str(row.values.get("抽選グループ", ""))
        lot_tbl = self.lottery_table()
        if lgrp_name and lot_tbl:
            grp = next((g for g in lot_tbl.groups if g.name == lgrp_name), None)
            if grp:
                total_w = sum(int(r.values.get("比重", 0)) for r in grp.rows)
                for r in grp.rows:
                    iid = str(r.values.get("アイテム", ""))
                    w = int(r.values.get("比重", 0))
                    pct = (w * 100.0 / total_w) if total_w > 0 else 0.0
                    info["lottery"].append({
                        "iid": iid,
                        "name": self.item_name(iid),
                        "weight": w,
                        "pct": pct,
                        "cond": list(r.values.get("条件", [])),
                    })
                info["lottery_group"] = lgrp_name

        return info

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
        return skc.SKILL_FIELD_ZH.get(fname, fname)

    def vanilla_skill_row_for(self, sid: str) -> gb.Row | None:
        ent = self._van_skill_map.get(sid)
        return ent[1] if ent else None

    def base_skill_row_for(self, sid: str) -> gb.Row | None:
        ent = self._base_skill_map.get(sid)
        return ent[1] if ent else None

    def skill_row_status(self, row_idx: int) -> skc.SkillRowStatus:
        tbl = self.skill_table()
        if tbl is None:
            raise ValueError("未加载 Skill.bin")
        row = tbl.rows[row_idx]
        zh = self.skill_name(row.key, str(row.values.get("名前", "")))
        fg, kl = skc.classify_skill(row.key, int(row.values.get("種類", 0) or 0))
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

        return skc.SkillRowStatus(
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
        return skc.find_skill_references(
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

    def crest_weapon_analysis(self, row: gb.Row) -> dict[str, Any]:
        """Analyze WeaponGate, Crest condition IDs, dynamic range, and RelicRecoil for an item."""
        eq = list(row.values.get("装備スキル", []) or [])
        held = list(row.values.get("所持スキル", []) or [])
        art_sid = str(row.values.get("使用スキル", "") or "")
        gates = list(dict.fromkeys(s for s in eq + held if "WeaponGate_" in s))

        art_row = self.find_editable_skill_row(art_sid) if art_sid else None
        art_desc = self.describe_skill(art_sid) if art_sid else None
        cr_row = (
            self.find_editable_skill_row("SID_G0_TH_WeaponEffect_CreatorRange")
            if "SID_G0_TH_WeaponEffect_CreatorRange" in eq
            else None
        )
        has_recoil = "SID_G0_TH_WeaponEffect_RelicRecoil" in eq
        sacred_effects = [s for s in eq if "WeaponEffect_Sacred" in s]

        crest_sources: list[str] = []
        target_crest_sid = None
        if art_desc and art_desc.get("crest_info"):
            target_crest_sid = art_desc["crest_info"][0]
        elif cr_row is not None:
            a1 = int(cr_row.values.get("引数１", 0) or 0)
            if a1 in CREST_CONDITION_MAP:
                target_crest_sid = CREST_CONDITION_MAP[a1][0]
        if target_crest_sid:
            for it in self.items_table().rows:
                if target_crest_sid in (it.values.get("付与スキル", []) or []):
                    crest_sources.append(f"{self.item_name(it.key)} ({it.key})")

        return {
            "has_resonance": bool(art_row is not None or gates or cr_row is not None or has_recoil or sacred_effects),
            "art_sid": art_sid,
            "art_row": art_row,
            "art_desc": art_desc,
            "gates": gates,
            "creator_range_row": cr_row,
            "has_recoil": has_recoil,
            "sacred_effects": sacred_effects,
            "target_crest_sid": target_crest_sid,
            "crest_sources": crest_sources,
        }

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
        d = self.describe_skill(sid)
        if d is not None:
            entry = (sid, d["name"], d["summary"])
            for i, (esid, _n, _s) in enumerate(self.all_skills):
                if esid == sid:
                    self.all_skills[i] = entry
                    break
            else:
                self.all_skills.append(entry)

    def clone_skill_row(
        self,
        src_idx: int,
        new_key: str,
        *,
        new_name_label: str = "",
        new_name_zh: str = "",
        new_help_label: str = "",
        new_help_zh: str = "",
    ) -> int:
        new_key = new_key.strip()
        if not new_key:
            raise ValueError("新特技内部编号 (SID_*) 不能为空")
        tbl = self.skill_table()
        if tbl is None:
            raise ValueError("未加载可编辑的 Skill.bin")
        if any(r.key == new_key for r in tbl.rows):
            raise ValueError(f"内部编号已存在: {new_key}")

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
        if new_name_label:
            cloned.values["名前"] = new_name_label.strip()
            if new_name_zh:
                self.set_skill_msg_text(new_name_label.strip(), new_name_zh)
        if new_help_label:
            cloned.values["ヘルプ"] = new_help_label.strip()
            if new_help_zh:
                self.set_skill_msg_text(new_help_label.strip(), new_help_zh)

        self._deleted_skill_ids.discard(new_key)
        tbl.rows.append(cloned)
        self._skill_rows[new_key] = cloned
        self._skill_dirty = True
        self._session_rev += 1
        d = self.describe_skill(new_key)
        if d is not None:
            self.all_skills.append((new_key, d["name"], d["summary"]))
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
            return any(ItemConfigSession._val_contains_token(x, token) for x in val)
        return False

    def _snapshot_base_disk_shas(self) -> dict[str, str | None]:
        out: dict[str, str | None] = {}
        for rel in ("Item.bin", "Legion.bin", "Skill.bin"):
            out[rel] = self._file_sha256_hex(self.mod_gd / rel) if self.mod_gd else None
        return out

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
            out_refs = skc.extract_bin_skill_refs(out_bf, fname)
            missing_now = sorted((out_refs & known_skill_keys) - target_skill_keys)
            if missing_now:
                raise ValueError(
                    f"无法保存 {fname}：引用的特技 {', '.join(missing_now[:5])} 在目标 Skill.bin 中不存在（可能已被其他会话删除）"
                )

    def delete_added_skill_row(self, row_idx: int) -> bool:
        tbl = self.skill_table()
        if tbl is None:
            return False
        row = tbl.rows[row_idx]
        if row.key in self._van_skill_map:
            raise ValueError("不能删除原版 Skill.bin 固有条目（会破坏原生行索引）")
        van_tbl = self.van_skill_bf.table("スキル") if self.van_skill_bf else None
        if van_tbl and row_idx < len(van_tbl.rows):
            raise ValueError("不能删除原版行位置内的条目")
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

    def set_item_recoil_enabled(self, row_idx: int, enabled: bool) -> None:
        row = self.items_table().rows[row_idx]
        eq = list(row.values.get("装備スキル", []) or [])
        recoil = "SID_G0_TH_WeaponEffect_RelicRecoil"
        if enabled and recoil not in eq:
            eq.append(recoil)
            row.values["装備スキル"] = eq
            self._item_dirty = True
            self._session_rev += 1
        elif not enabled and recoil in eq:
            row.values["装備スキル"] = [s for s in eq if s != recoil]
            self._item_dirty = True
            self._session_rev += 1

    def update_legion_row(self, lid: str, updates: dict[str, Any]) -> None:
        tbl = self.legion_table()
        if tbl is None:
            raise ValueError("未加载 Legion.bin")
        row = next((r for r in tbl.rows if r.key == lid), None)
        if row is None:
            raise ValueError(f"Legion.bin 中未找到: {lid}")
        fmap = {f.unique_name: f for f in tbl.fields}
        for fname, raw_val in updates.items():
            fdef = fmap.get(fname)
            if fdef is None:
                continue
            val = coerce_field_value(fdef.ftype, raw_val)
            if gb._norm_val(row.values.get(fname)) != gb._norm_val(val):
                row.values[fname] = val
                self._legion_dirty = True
        self._session_rev += 1

    # ------------------------------------------------------------------ Dirty & Export
    def has_unsaved_changes(self) -> bool:
        return bool(
            self._item_dirty
            or self._legion_dirty
            or self._skill_dirty
            or self._msg_dirty
            or self._skill_msg_dirty
        )

    def unsaved_summary(self) -> list[str]:
        parts: list[str] = []
        if self._item_dirty:
            parts.append("Item.bin")
        if self._legion_dirty:
            parts.append("Legion.bin")
        if self._skill_dirty:
            parts.append("Skill.bin")
        if self._msg_dirty:
            parts.append("Item.msbt.zst")
        if self._skill_msg_dirty:
            parts.append("Skill.msbt.zst")
        return parts

    def dirty_summary(self) -> tuple[bool, bool, int]:
        """Return (any_bin_dirty_vs_base, any_msg_dirty_vs_base, total_diff_tables_vs_vanilla)."""
        diff_tables = len(gb.diff_bins(self.van_bf, self.cur_bf).get("tables", {}))
        return (
            (self._item_dirty or self._legion_dirty or self._skill_dirty),
            (self._msg_dirty or self._skill_msg_dirty),
            diff_tables,
        )

    def skill_dirty_summary(self) -> tuple[bool, bool, int]:
        """Return (skill_bin_dirty_vs_base, skill_msg_dirty_vs_base, skill_diff_tables_vs_vanilla)."""
        diff_tables = (
            len(gb.diff_bins(self.van_skill_bf, self.cur_skill_bf).get("tables", {}))
            if (self.van_skill_bf is not None and self.cur_skill_bf is not None)
            else 0
        )
        return self._skill_dirty, self._skill_msg_dirty, diff_tables

    def _doc_has_changes_vs_vanilla(
        self,
        doc: msbt.MsbtDocument | None,
        van_msgs: dict[str, str],
        van_arg_labels: set[str],
        van_arg_segments: dict[str, list[str | int]],
    ) -> bool:
        if doc is None:
            return False
        cur = self._read_doc_texts(doc)
        if cur != van_msgs:
            return True
        cur_args = doc.arg_labels()
        cur_segs = self._read_doc_arg_segments(doc)
        return any(
            (k in cur_args) != (k in van_arg_labels)
            or cur_segs.get(k) != van_arg_segments.get(k)
            for k in cur
        )

    def _msg_has_changes_vs_vanilla(self) -> bool:
        return self._doc_has_changes_vs_vanilla(
            self.item_msg_doc,
            self._van_item_msgs,
            self._van_item_arg_labels,
            self._van_item_arg_segments,
        )

    def _skill_msg_has_changes_vs_vanilla(self) -> bool:
        return self._doc_has_changes_vs_vanilla(
            self.skill_msg_doc,
            self._van_skill_msgs,
            self._van_skill_arg_labels,
            self._van_skill_arg_segments,
        )

    @staticmethod
    def _has_bin_diff(van_bf: gb.BinFile | None, cur_bf: gb.BinFile | None) -> bool:
        if van_bf is None or cur_bf is None:
            return False
        return bool(gb.diff_bins(van_bf, cur_bf).get("tables"))

    @staticmethod
    def _dir_fs_id(path: Path) -> tuple[int, int]:
        st = os.stat(path)
        return (st.st_dev, st.st_ino)

    @staticmethod
    def _same_fs_entry(a: Path, b: Path) -> bool:
        try:
            return a.exists() and b.exists() and os.path.samefile(a, b)
        except OSError:
            return False

    @staticmethod
    def _is_same_or_within_fs(cand: Path, base: Path) -> bool:
        if not base.exists():
            return False
        cur = cand
        while True:
            if cur.exists():
                try:
                    if os.path.samefile(cur, base):
                        return True
                except OSError:
                    pass
            parent = cur.parent
            if parent == cur:
                break
            cur = parent
        return False

    def _vanilla_baseline_dirs(self) -> list[Path]:
        dirs: list[Path] = []
        seen: set[Path] = set()

        def _add(p: Path | None) -> None:
            if p is None or not p.is_dir():
                return
            rp = p.resolve()
            if rp not in seen:
                seen.add(rp)
                dirs.append(p)

        _add(self.van_gd)
        for msg_p in (self.van_item_msg_path, self.van_skill_msg_path):
            if msg_p is not None:
                _add(msg_p.parent)
                if msg_p.parent.parent.name.lower() == "msg":
                    _add(msg_p.parent.parent)
        for root in (self.vanilla_root, self.van_gd.parent, self.vanilla_root / "romfs"):
            if not root.is_dir():
                continue
            for sub in (
                "Msg", "CNzh", "TWzh", "JPja", "EUen", "USen",
                "EUde", "EUes", "EUfr", "EUit", "KRko",
                "Character", "Layout", "Sound", "Script", "UI", "Shaders",
            ):
                _add(mp._find_child_dir_ci(root, sub))
        return dirs

    def _vanilla_file_inodes(self) -> set[tuple[int, int]]:
        inodes: set[tuple[int, int]] = set()
        for fpath in (
            self.van_item_path,
            self.van_legion_path,
            self.van_skill_path,
            self.van_item_msg_path,
            self.van_skill_msg_path,
        ):
            if fpath is not None and fpath.exists():
                try:
                    st = os.stat(fpath)
                    inodes.add((st.st_dev, st.st_ino))
                except OSError:
                    pass
        for bdir in self._vanilla_baseline_dirs():
            for p in bdir.rglob("*"):
                if not p.is_file():
                    continue
                try:
                    st = os.stat(p)
                    inodes.add((st.st_dev, st.st_ino))
                except OSError:
                    pass
        return inodes

    def _ensure_dest_not_vanilla_file(
        self,
        dest: Path,
        action_name: str,
        *,
        rel_in_romfs: Path | None = None,
        van_inodes: set[tuple[int, int]] | None = None,
    ) -> None:
        for bdir in self._vanilla_baseline_dirs():
            if self._is_same_or_within_fs(dest, bdir):
                raise ValueError(f"{action_name}不能覆盖原版基线目录/文件: {dest}")

        if rel_in_romfs is not None and rel_in_romfs.parts:
            cands: list[Path] = [
                self.vanilla_root / rel_in_romfs,
                self.van_gd.parent / rel_in_romfs,
                self.vanilla_root / "romfs" / rel_in_romfs,
                self.van_gd.parent / "romfs" / rel_in_romfs,
            ]
            top = rel_in_romfs.parts[0].lower()
            if top == "gamedata" and len(rel_in_romfs.parts) >= 2:
                cands.append(self.van_gd.joinpath(*rel_in_romfs.parts[1:]))
            elif top == "msg" and len(rel_in_romfs.parts) >= 3:
                lang = rel_in_romfs.parts[1]
                sub_parts = rel_in_romfs.parts[2:]
                for root in (self.vanilla_root, self.van_gd.parent):
                    vmd = mp._find_vanilla_msg_dir(root, lang)
                    if vmd is not None:
                        cands.append(vmd.joinpath(*sub_parts))
                if self.van_item_msg_path is not None and self.van_item_msg_path.parent.name.lower() == lang.lower():
                    cands.append(self.van_item_msg_path.parent.joinpath(*sub_parts))
                if self.van_skill_msg_path is not None and self.van_skill_msg_path.parent.name.lower() == lang.lower():
                    cands.append(self.van_skill_msg_path.parent.joinpath(*sub_parts))
            for cand in cands:
                if self._same_fs_entry(dest, cand):
                    raise ValueError(f"{action_name}目标文件与原版基线指向同一文件 (可能是硬链接/符号链接): {dest}")

        if dest.exists():
            inodes = van_inodes if van_inodes is not None else self._vanilla_file_inodes()
            try:
                st = os.stat(dest)
                if (st.st_dev, st.st_ino) in inodes:
                    raise ValueError(f"{action_name}目标文件与原版基线指向同一文件 (可能是硬链接/符号链接): {dest}")
            except OSError:
                pass

    def _ensure_not_vanilla_target(self, target_dir: Path, action_name: str) -> None:
        van_gd = self.van_gd.resolve()
        van_root = van_gd.parent.resolve()
        dest_gd = mp._find_child_dir_ci(target_dir, "GameData") or (target_dir / "GameData")
        msg_dest = target_dir / "Msg" / "CNzh" / "Item.msbt.zst"
        skill_msg_dest = target_dir / "Msg" / "CNzh" / "Skill.msbt.zst"

        overlaps = (
            self._same_fs_entry(target_dir, van_root)
            or self._is_same_or_within_fs(target_dir, van_gd)
            or self._is_same_or_within_fs(dest_gd, van_gd)
            or self._same_fs_entry(dest_gd / "Item.bin", self.van_item_path)
            or self._same_fs_entry(dest_gd / "Legion.bin", self.van_legion_path)
            or self._same_fs_entry(dest_gd / "Skill.bin", self.van_skill_path)
            or (
                self.van_item_msg_path is not None
                and (
                    self._same_fs_entry(msg_dest, self.van_item_msg_path)
                    or self._is_same_or_within_fs(target_dir, self.van_item_msg_path.parent)
                )
            )
            or (
                self.van_skill_msg_path is not None
                and (
                    self._same_fs_entry(skill_msg_dest, self.van_skill_msg_path)
                    or self._is_same_or_within_fs(target_dir, self.van_skill_msg_path.parent)
                )
            )
        )
        if overlaps:
            raise ValueError(f"{action_name}目标目录不能指向或覆盖原版基线目录: {target_dir}")

    @staticmethod
    def _file_sha256_hex(path: Path) -> str | None:
        if not path.is_file():
            return None
        return _sha256_bytes(path.read_bytes()).hex()

    @staticmethod
    def _build_msg_baseline_patch(
        doc: msbt.MsbtDocument | None,
        van_msgs: dict[str, str],
        van_msgs_plain: dict[str, str],
        van_arg_labels: set[str],
        van_arg_segments: dict[str, list[str | int]],
        base_msgs: dict[str, str],
        base_msgs_plain: dict[str, str],
        base_arg_labels: set[str],
        base_arg_segments: dict[str, list[str | int]],
        *,
        encode_args: bool = True,
        per_entry_args: bool = False,
    ) -> dict[str, Any] | None:
        if doc is None:
            return None
        if per_entry_args:
            return msbt.build_arg_diff_patch(
                van_msgs,
                van_arg_labels,
                van_arg_segments,
                base_msgs,
                base_arg_labels,
                base_arg_segments,
            )
        base_map = base_msgs if encode_args else base_msgs_plain
        van_map = van_msgs if encode_args else van_msgs_plain
        if base_map == van_map:
            return None
        added = {k: v for k, v in base_map.items() if k not in van_map}
        modified = {k: v for k, v in base_map.items() if k in van_map and van_map[k] != v}
        removed = [k for k in van_map if k not in base_map]
        if not (added or modified or removed):
            return None
        obj: dict[str, Any] = {"added": added, "modified": modified, "removed": removed}
        if encode_args:
            obj["encode_args"] = True
        return obj

    def _baseline_patch_obj(
        self,
        key: str,
        *,
        encode_args: bool = True,
        per_entry_args: bool = False,
    ) -> dict[str, Any] | None:
        if key == "gamedata:Item.bin":
            p = mp.build_bin_patch(self.van_bf, self.base_bf)
            return p if p.get("tables") else None
        if key == "gamedata:Legion.bin":
            if self.van_legion_bf is None or self.base_legion_bf is None:
                return None
            p = mp.build_bin_patch(self.van_legion_bf, self.base_legion_bf)
            return p if p.get("tables") else None
        if key == "gamedata:Skill.bin":
            if self.van_skill_bf is None or self.base_skill_bf is None:
                return None
            p = mp.build_bin_patch(self.van_skill_bf, self.base_skill_bf)
            return p if p.get("tables") else None
        if key == "msg:CNzh/Item.msbt.zst":
            return self._build_msg_baseline_patch(
                self.item_msg_doc,
                self._van_item_msgs,
                self._van_item_msgs_plain,
                self._van_item_arg_labels,
                self._van_item_arg_segments,
                self._base_item_msgs,
                self._base_item_msgs_plain,
                self._base_item_arg_labels,
                self._base_item_arg_segments,
                encode_args=encode_args,
                per_entry_args=per_entry_args,
            )
        if key == "msg:CNzh/Skill.msbt.zst":
            return self._build_msg_baseline_patch(
                self.skill_msg_doc,
                self._van_skill_msgs,
                self._van_skill_msgs_plain,
                self._van_skill_arg_labels,
                self._van_skill_arg_segments,
                self._base_skill_msgs,
                self._base_skill_msgs_plain,
                self._base_skill_arg_labels,
                self._base_skill_arg_segments,
                encode_args=encode_args,
                per_entry_args=per_entry_args,
            )
        return None

    @staticmethod
    def _canonical_patch_hash(key: str, patch_obj: dict[str, Any]) -> str:
        if key in ("msg:CNzh/Item.msbt.zst", "msg:CNzh/Skill.msbt.zst"):
            norm: dict[str, Any] = {
                "added": patch_obj.get("added", {}),
                "modified": patch_obj.get("modified", {}),
                "removed": sorted(patch_obj.get("removed", [])),
            }
            if isinstance(patch_obj.get("arg_labels"), list):
                norm["arg_labels"] = sorted(str(x) for x in patch_obj["arg_labels"])
                if isinstance(patch_obj.get("arg_segments"), dict):
                    norm["arg_segments"] = patch_obj["arg_segments"]
            else:
                norm["encode_args"] = bool(patch_obj.get("encode_args", False))
        else:
            norm = patch_obj
        raw = json.dumps(norm, sort_keys=True, ensure_ascii=False).encode("utf-8")
        return _sha256_bytes(raw).hex()

    def _baseline_matches_disk_patch(self, key: str, patch_path: Path) -> bool:
        """Compare on-disk patch JSON against this session's loaded baseline semantically (order-independent)."""
        if not patch_path.is_file():
            return False
        try:
            disk_obj = json.loads(patch_path.read_text(encoding="utf-8"))
        except Exception:
            return False
        if not isinstance(disk_obj, dict):
            return False

        if key in ("gamedata:Item.bin", "gamedata:Legion.bin", "gamedata:Skill.bin"):
            base_patch = self._baseline_patch_obj(key)
            return base_patch is not None and disk_obj == base_patch
        if key in ("msg:CNzh/Item.msbt.zst", "msg:CNzh/Skill.msbt.zst"):
            has_arg_labels = isinstance(disk_obj.get("arg_labels"), list)
            want_args = bool(disk_obj.get("encode_args", False))
            base_msg = self._baseline_patch_obj(
                key,
                encode_args=want_args,
                per_entry_args=has_arg_labels,
            )
            if base_msg is None:
                return False
            if has_arg_labels:
                if set(str(x) for x in disk_obj.get("arg_labels", [])) != set(base_msg.get("arg_labels", [])):
                    return False
                if isinstance(disk_obj.get("arg_segments"), dict):
                    if disk_obj.get("arg_segments") != base_msg.get("arg_segments", {}):
                        return False
            return (
                disk_obj.get("added", {}) == base_msg.get("added", {})
                and disk_obj.get("modified", {}) == base_msg.get("modified", {})
                and set(disk_obj.get("removed", [])) == set(base_msg.get("removed", []))
            )
        return False

    def export_romfs(self, out_romfs_dir: Path, *, include_base_mod: bool = False) -> dict[str, int]:
        self._ensure_not_vanilla_target(out_romfs_dir, "导出 romfs")
        van_inodes = self._vanilla_file_inodes()

        planned_copies: list[tuple[Path, Path, Path]] = []
        if include_base_mod and self.mod_data_root and self.mod_data_root.is_dir():
            for src in sorted(self.mod_data_root.rglob("*")):
                if not src.is_file() or mp.is_macos_metadata(src.name):
                    continue
                if src.name.endswith(".plan") or src.name == "resources.bin":
                    continue
                rel = src.relative_to(self.mod_data_root)
                dest = out_romfs_dir / rel
                self._ensure_dest_not_vanilla_file(
                    dest, "导出 romfs", rel_in_romfs=rel, van_inodes=van_inodes,
                )
                planned_copies.append((src, dest, rel))

        dest_bin = out_romfs_dir / "GameData" / "Item.bin"
        dest_legion = out_romfs_dir / "GameData" / "Legion.bin"
        dest_skill = out_romfs_dir / "GameData" / "Skill.bin"
        dest_msg = out_romfs_dir / "Msg" / "CNzh" / "Item.msbt.zst"
        dest_skill_msg = out_romfs_dir / "Msg" / "CNzh" / "Skill.msbt.zst"

        write_legion = self.cur_legion_bf is not None and self._has_bin_diff(self.van_legion_bf, self.cur_legion_bf)
        write_skill = self.cur_skill_bf is not None and self._has_bin_diff(self.van_skill_bf, self.cur_skill_bf)
        write_msg = self.item_msg_doc is not None and self._msg_has_changes_vs_vanilla()
        write_skill_msg = self.skill_msg_doc is not None and self._skill_msg_has_changes_vs_vanilla()

        # Validate every actual write destination BEFORE touching disk (catches hardlinks/symlinks)
        self._ensure_dest_not_vanilla_file(
            dest_bin, "导出 romfs", rel_in_romfs=Path("GameData/Item.bin"), van_inodes=van_inodes,
        )
        if write_legion:
            self._ensure_dest_not_vanilla_file(
                dest_legion, "导出 romfs", rel_in_romfs=Path("GameData/Legion.bin"), van_inodes=van_inodes,
            )
        if write_skill:
            self._ensure_dest_not_vanilla_file(
                dest_skill, "导出 romfs", rel_in_romfs=Path("GameData/Skill.bin"), van_inodes=van_inodes,
            )
        if write_msg:
            self._ensure_dest_not_vanilla_file(
                dest_msg, "导出 romfs", rel_in_romfs=Path("Msg/CNzh/Item.msbt.zst"), van_inodes=van_inodes,
            )
        if write_skill_msg:
            self._ensure_dest_not_vanilla_file(
                dest_skill_msg, "导出 romfs", rel_in_romfs=Path("Msg/CNzh/Skill.msbt.zst"), van_inodes=van_inodes,
            )

        # Build unified write / copy / unlink / keep plan for GameData/*.bin BEFORE touching disk
        copied_bins = {rel.as_posix(): src for src, _dest, rel in planned_copies}
        out_gd_dir = out_romfs_dir / "GameData"
        prev_romfs_map = (
            self._exported_romfs_files.get(self._dir_fs_id(out_romfs_dir), {})
            if out_romfs_dir.is_dir()
            else {}
        )
        before_target_skill_keys: set[str] = set()
        if dest_skill.is_file():
            try:
                bt_sk = gb.read_bin(dest_skill).table("スキル")
                if bt_sk is not None:
                    before_target_skill_keys = {r.key for r in bt_sk.rows if r.key}
            except Exception:
                pass

        romfs_candidates: dict[str, gb.BinFile] = {}
        bin_actions: dict[str, str] = {}
        for fname in ("Item.bin", "Legion.bin", "Skill.bin", "Person.bin", "Growth.bin", "Job.bin", "Costume.bin"):
            gd_rel = f"GameData/{fname}"
            target_bin_p = out_gd_dir / fname
            if fname == "Item.bin":
                bin_actions[fname] = "write"
                romfs_candidates[fname] = self.cur_bf
                continue
            if fname == "Legion.bin" and write_legion and self.cur_legion_bf is not None:
                bin_actions[fname] = "write"
                romfs_candidates[fname] = self.cur_legion_bf
                continue
            if fname == "Skill.bin" and write_skill and self.cur_skill_bf is not None:
                bin_actions[fname] = "write"
                romfs_candidates[fname] = self.cur_skill_bf
                continue
            src_override = copied_bins.get(gd_rel)
            if src_override is not None and src_override.is_file():
                bin_actions[fname] = "copy"
                try:
                    romfs_candidates[fname] = gb.read_bin(src_override)
                except Exception:
                    pass
                continue
            will_unlink = (
                fname in ("Legion.bin", "Skill.bin")
                and (not include_base_mod)
                and gd_rel in prev_romfs_map
                and prev_romfs_map[gd_rel] is not None
                and target_bin_p.is_file()
                and self._file_sha256_hex(target_bin_p) == prev_romfs_map[gd_rel]
            )
            if will_unlink:
                bin_actions[fname] = "unlink"
                if fname == "Skill.bin" and self.van_skill_bf is not None:
                    romfs_candidates["Skill.bin"] = self.van_skill_bf
                elif fname == "Legion.bin" and self.van_legion_bf is not None:
                    romfs_candidates["Legion.bin"] = self.van_legion_bf
            elif target_bin_p.is_file():
                bin_actions[fname] = "keep"
                try:
                    romfs_candidates[fname] = gb.read_bin(target_bin_p)
                except Exception:
                    pass
            else:
                bin_actions[fname] = "absent"

        after_skill_bf = romfs_candidates.get("Skill.bin") or self.van_skill_bf
        after_target_skill_keys = (
            {r.key for r in after_skill_bf.table("スキル").rows if r.key}
            if (after_skill_bf is not None and after_skill_bf.table("スキル") is not None)
            else set()
        )
        extra_del_romfs = before_target_skill_keys - after_target_skill_keys
        if self._deleted_skill_ids or self._skill_dirty or extra_del_romfs:
            self._validate_deleted_skills_before_persist(
                candidate_bins=romfs_candidates,
                extra_deleted_sids=extra_del_romfs,
                allow_target_skill_keys=after_target_skill_keys,
            )

        out_romfs_dir.mkdir(parents=True, exist_ok=True)
        prev_exported = self._exported_romfs_files.setdefault(self._dir_fs_id(out_romfs_dir), {})
        counts = {"gamedata": 0, "msg": 0, "copied_mod_files": 0}
        for src, dest, _rel in planned_copies:
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp_copy = dest.with_name(f".{dest.name}.tmp-{os.getpid()}")
            try:
                shutil.copy2(src, tmp_copy)
                os.replace(tmp_copy, dest)
            finally:
                tmp_copy.unlink(missing_ok=True)
            counts["copied_mod_files"] += 1

        item_bytes = gb.write_bin(self.cur_bf)
        dest_bin.parent.mkdir(parents=True, exist_ok=True)
        dest_bin.write_bytes(item_bytes)
        prev_exported["GameData/Item.bin"] = _sha256_bytes(item_bytes).hex()
        counts["gamedata"] += 1

        if bin_actions["Legion.bin"] == "write" and self.cur_legion_bf is not None:
            legion_bytes = gb.write_bin(self.cur_legion_bf)
            dest_legion.write_bytes(legion_bytes)
            prev_exported["GameData/Legion.bin"] = _sha256_bytes(legion_bytes).hex()
            counts["gamedata"] += 1
        elif bin_actions["Legion.bin"] == "unlink":
            dest_legion.unlink(missing_ok=True)
            prev_exported.pop("GameData/Legion.bin", None)
        elif not include_base_mod and "GameData/Legion.bin" in prev_exported and bin_actions["Legion.bin"] != "copy":
            prev_exported["GameData/Legion.bin"] = None

        if bin_actions["Skill.bin"] == "write" and self.cur_skill_bf is not None:
            skill_bytes = gb.write_bin(self.cur_skill_bf)
            dest_skill.write_bytes(skill_bytes)
            prev_exported["GameData/Skill.bin"] = _sha256_bytes(skill_bytes).hex()
            counts["gamedata"] += 1
        elif bin_actions["Skill.bin"] == "unlink":
            dest_skill.unlink(missing_ok=True)
            prev_exported.pop("GameData/Skill.bin", None)
        elif not include_base_mod and "GameData/Skill.bin" in prev_exported and bin_actions["Skill.bin"] != "copy":
            prev_exported["GameData/Skill.bin"] = None

        if write_msg and self.item_msg_doc is not None:
            dest_msg.parent.mkdir(parents=True, exist_ok=True)
            msbt.save_doc(self.item_msg_doc, str(dest_msg))
            prev_exported["Msg/CNzh/Item.msbt.zst"] = _sha256_bytes(dest_msg.read_bytes()).hex()
            counts["msg"] += 1
        elif not include_base_mod and "Msg/CNzh/Item.msbt.zst" in prev_exported:
            owned = prev_exported["Msg/CNzh/Item.msbt.zst"]
            if owned is not None and self._file_sha256_hex(dest_msg) == owned:
                dest_msg.unlink(missing_ok=True)
                prev_exported.pop("Msg/CNzh/Item.msbt.zst", None)
            else:
                prev_exported["Msg/CNzh/Item.msbt.zst"] = None

        if write_skill_msg and self.skill_msg_doc is not None:
            dest_skill_msg.parent.mkdir(parents=True, exist_ok=True)
            msbt.save_doc(self.skill_msg_doc, str(dest_skill_msg))
            prev_exported["Msg/CNzh/Skill.msbt.zst"] = _sha256_bytes(dest_skill_msg.read_bytes()).hex()
            counts["msg"] += 1
        elif not include_base_mod and "Msg/CNzh/Skill.msbt.zst" in prev_exported:
            owned = prev_exported["Msg/CNzh/Skill.msbt.zst"]
            if owned is not None and self._file_sha256_hex(dest_skill_msg) == owned:
                dest_skill_msg.unlink(missing_ok=True)
                prev_exported.pop("Msg/CNzh/Skill.msbt.zst", None)
            else:
                prev_exported["Msg/CNzh/Skill.msbt.zst"] = None
        return counts

    def export_project(self, project_dir: Path, *, name: str | None = None) -> dict[str, Any]:
        self._ensure_not_vanilla_target(project_dir, "导出补丁工程")
        project_dir.mkdir(parents=True, exist_ok=True)

        with mp.project_export_lock(project_dir):
            # Read and validate existing mod.json BEFORE mutating any patch file
            manifest_path = project_dir / "mod.json"
            manifest_raw = manifest_path.read_bytes() if manifest_path.is_file() else None
            existing = mp.load_and_validate_manifest(manifest_path)
            manifest_exports: dict[str, str] = dict(existing.get("item_editor_exports", {}))
            manifest_tombstones: dict[str, str] = dict(existing.get("item_editor_tombstones", {}))
            proj_fs_id = self._dir_fs_id(project_dir)
            session_exports: dict[str, str | None] = self._exported_project_files.get(proj_fs_id, {})
            own_deleted: dict[str, str] = self._own_deleted_project_keys.get(proj_fs_id, {})

            item_patch_path = project_dir / "patches" / "gamedata" / "Item.bin.patch.json"
            legion_patch_path = project_dir / "patches" / "gamedata" / "Legion.bin.patch.json"
            skill_patch_path = project_dir / "patches" / "gamedata" / "Skill.bin.patch.json"
            msg_patch_path = project_dir / "patches" / "msg" / "CNzh" / "Item.msbt.zst.json"
            skill_msg_patch_path = project_dir / "patches" / "msg" / "CNzh" / "Skill.msbt.zst.json"

            disowned_keys: set[str] = set()
            expected_originals: dict[Path, bytes | None] = {manifest_path: manifest_raw}

            def _read_disk(path: Path) -> tuple[bytes | None, str | None]:
                if not path.is_file():
                    return None, None
                raw = path.read_bytes()
                return raw, _sha256_bytes(raw).hex()

            def _can_replace_or_unlink(key: str, patch_path: Path, on_disk_sha: str | None) -> bool:
                if on_disk_sha is None:
                    return True
                if key in session_exports:
                    owned = session_exports[key]
                    if owned is not None and on_disk_sha == owned:
                        return True
                    disowned_keys.add(key)
                    return False
                if key in manifest_exports:
                    if on_disk_sha == manifest_exports[key] and self._baseline_matches_disk_patch(key, patch_path):
                        return True
                    disowned_keys.add(key)
                    return False
                # Allow safe takeover for semantically identical extract_mod_project patches
                if self._baseline_matches_disk_patch(key, patch_path):
                    return True
                disowned_keys.add(key)
                return False

            planned_writes: list[tuple[Path, bytes, str]] = []
            planned_unlinks: list[tuple[Path, str, str]] = []
            written_gd: list[str] = []
            removed_gd: set[str] = set()
            written_msg: list[str] = []
            removed_msg: set[str] = set()

            def _plan_entry(
                key: str,
                patch_path: Path,
                new_blob: bytes | None,
                manifest_name: str,
                written_list: list[str],
                removed_set: set[str],
            ) -> None:
                on_disk_raw, on_disk_sha = _read_disk(patch_path)
                if new_blob is not None:
                    new_sha = _sha256_bytes(new_blob).hex()
                    if on_disk_sha == new_sha:
                        written_list.append(manifest_name)
                        if key not in manifest_exports:
                            manifest_exports[key] = new_sha
                        manifest_tombstones.pop(key, None)
                        return
                    if on_disk_sha is None:
                        if key in session_exports:
                            raise ValueError(
                                f"目标补丁 {patch_path.name} 已被其他会话删除，为避免重新创建他人已移除的补丁已中止导出"
                            )
                        if key in manifest_tombstones:
                            base_has_diff = self._baseline_patch_obj(key, encode_args=True) is not None
                            if base_has_diff and own_deleted.get(key) != manifest_tombstones[key]:
                                raise ValueError(
                                    f"工程中的 {patch_path.name} 已被其他会话删除，当前会话持有旧基线差异；请先重载最新基线后再导出"
                                )
                    elif not _can_replace_or_unlink(key, patch_path, on_disk_sha):
                        raise ValueError(
                            f"目标补丁 {patch_path.name} 已被其他会话或版本修改，与当前会话基线不一致，为避免覆盖他人改动已中止导出"
                        )
                    manifest_tombstones.pop(key, None)
                    expected_originals[patch_path] = on_disk_raw
                    planned_writes.append((patch_path, new_blob, key))
                    written_list.append(manifest_name)
                elif on_disk_sha is not None and _can_replace_or_unlink(key, patch_path, on_disk_sha):
                    tomb_hash = ""
                    try:
                        assert on_disk_raw is not None
                        tomb_hash = self._canonical_patch_hash(key, json.loads(on_disk_raw.decode("utf-8")))
                    except Exception:
                        tomb_hash = on_disk_sha
                    tomb_token = f"{tomb_hash}:{uuid.uuid4().hex}"
                    expected_originals[patch_path] = on_disk_raw
                    planned_unlinks.append((patch_path, key, tomb_token))
                    removed_set.add(manifest_name)

            patch = mp.build_bin_patch(self.van_bf, self.cur_bf)
            _plan_entry(
                "gamedata:Item.bin",
                item_patch_path,
                json.dumps(patch, ensure_ascii=False, indent=2).encode("utf-8") if patch.get("tables") else None,
                "Item.bin",
                written_gd,
                removed_gd,
            )

            lpatch = (
                mp.build_bin_patch(self.van_legion_bf, self.cur_legion_bf)
                if (self.van_legion_bf is not None and self.cur_legion_bf is not None)
                else {}
            )
            _plan_entry(
                "gamedata:Legion.bin",
                legion_patch_path,
                json.dumps(lpatch, ensure_ascii=False, indent=2).encode("utf-8") if lpatch.get("tables") else None,
                "Legion.bin",
                written_gd,
                removed_gd,
            )

            spatch = (
                mp.build_bin_patch(self.van_skill_bf, self.cur_skill_bf)
                if (self.van_skill_bf is not None and self.cur_skill_bf is not None)
                else {}
            )
            _plan_entry(
                "gamedata:Skill.bin",
                skill_patch_path,
                json.dumps(spatch, ensure_ascii=False, indent=2).encode("utf-8") if spatch.get("tables") else None,
                "Skill.bin",
                written_gd,
                removed_gd,
            )

            msg_blob: bytes | None = None
            if self.item_msg_doc is not None and self._msg_has_changes_vs_vanilla():
                cur_texts, cur_arg_labels, cur_arg_segments = msbt.read_doc_arg_data(
                    self.item_msg_doc, replace_tilde=True,
                )
                msg_obj = msbt.build_arg_diff_patch(
                    self._van_item_msgs,
                    self._van_item_arg_labels,
                    self._van_item_arg_segments,
                    cur_texts,
                    cur_arg_labels,
                    cur_arg_segments,
                )
                if msg_obj is not None:
                    msg_blob = json.dumps(
                        msg_obj,
                        ensure_ascii=False,
                        indent=2,
                    ).encode("utf-8")
            _plan_entry(
                "msg:CNzh/Item.msbt.zst",
                msg_patch_path,
                msg_blob,
                "CNzh/Item.msbt.zst",
                written_msg,
                removed_msg,
            )

            skill_msg_blob: bytes | None = None
            if self.skill_msg_doc is not None and self._skill_msg_has_changes_vs_vanilla():
                cur_stexts, cur_sarg_labels, cur_sarg_segments = msbt.read_doc_arg_data(
                    self.skill_msg_doc, replace_tilde=True,
                )
                smsg_obj = msbt.build_arg_diff_patch(
                    self._van_skill_msgs,
                    self._van_skill_arg_labels,
                    self._van_skill_arg_segments,
                    cur_stexts,
                    cur_sarg_labels,
                    cur_sarg_segments,
                )
                if smsg_obj is not None:
                    skill_msg_blob = json.dumps(
                        smsg_obj,
                        ensure_ascii=False,
                        indent=2,
                    ).encode("utf-8")
            _plan_entry(
                "msg:CNzh/Skill.msbt.zst",
                skill_msg_patch_path,
                skill_msg_blob,
                "CNzh/Skill.msbt.zst",
                written_msg,
                removed_msg,
            )

            # Prepare updated manifest & validate all target paths BEFORE touching disk
            new_export_hashes: dict[str, str] = {}
            for _dest, blob, key in planned_writes:
                digest = _sha256_bytes(blob).hex()
                new_export_hashes[key] = digest
                manifest_exports[key] = digest
            for _dest, key, tomb_hash in planned_unlinks:
                manifest_exports.pop(key, None)
                manifest_tombstones[key] = tomb_hash

            gd_patches = [p for p in existing.get("gamedata_patches", []) if p not in removed_gd]
            for p in written_gd:
                if p not in gd_patches:
                    gd_patches.append(p)
            msg_patches = [p for p in existing.get("msg_patches", []) if p not in removed_msg]
            for p in written_msg:
                if p not in msg_patches:
                    msg_patches.append(p)

            manifest = dict(existing)
            manifest["schema"] = existing.get("schema", 1)
            manifest["name"] = name if name is not None else existing.get("name", "custom-item-mod")
            manifest["gamedata_patches"] = gd_patches
            manifest.setdefault("terrain_patches", [])
            manifest["msg_patches"] = msg_patches
            manifest.setdefault("asset_files_count", 0)
            if manifest_exports:
                manifest["item_editor_exports"] = manifest_exports
            else:
                manifest.pop("item_editor_exports", None)
            if manifest_tombstones:
                manifest["item_editor_tombstones"] = manifest_tombstones
            else:
                manifest.pop("item_editor_tombstones", None)
            manifest_bytes = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")

            van_inodes = self._vanilla_file_inodes()
            self._ensure_dest_not_vanilla_file(manifest_path, "导出补丁工程", van_inodes=van_inodes)
            for dest, _blob, _key in planned_writes:
                self._ensure_dest_not_vanilla_file(dest, "导出补丁工程", van_inodes=van_inodes)
            for dest, _key, _th in planned_unlinks:
                self._ensure_dest_not_vanilla_file(dest, "导出补丁工程", van_inodes=van_inodes)

            # Validate final candidate project bins against effective Skill.bin diff BEFORE committing
            before_sk_bf = mp.resolve_project_gamedata_bin(project_dir, self.van_gd, "Skill.bin")
            before_proj_skill_keys = (
                {r.key for r in before_sk_bf.table("スキル").rows if r.key}
                if (before_sk_bf is not None and before_sk_bf.table("スキル") is not None)
                else set()
            )
            planned_write_keys = {key for _dest, _blob, key in planned_writes}
            planned_unlink_keys = {key for _dest, key, _th in planned_unlinks}
            proj_candidates: dict[str, gb.BinFile] = {}
            vanilla_fallbacks: dict[str, gb.BinFile | None] = {
                "Item.bin": self.van_bf,
                "Legion.bin": self.van_legion_bf,
                "Skill.bin": self.van_skill_bf,
            }
            for fname, cur_opt in (
                ("Item.bin", self.cur_bf),
                ("Legion.bin", self.cur_legion_bf),
                ("Skill.bin", self.cur_skill_bf),
                ("Person.bin", None),
                ("Growth.bin", None),
                ("Job.bin", None),
                ("Costume.bin", None),
            ):
                gk = f"gamedata:{fname}"
                gp = project_dir / "patches" / "gamedata" / f"{fname}.patch.json"
                if gk in planned_write_keys and cur_opt is not None:
                    proj_candidates[fname] = cur_opt
                elif gk not in planned_unlink_keys and gp.is_file():
                    van_p = self.van_gd / fname
                    if van_p.is_file():
                        try:
                            proj_candidates[fname] = mp.apply_bin_patch(
                                gb.read_bin(van_p), json.loads(gp.read_text(encoding="utf-8")),
                            )
                        except Exception:
                            pass
                elif (project_dir / "assets" / "romfs" / "GameData" / fname).is_file():
                    try:
                        proj_candidates[fname] = gb.read_bin(
                            project_dir / "assets" / "romfs" / "GameData" / fname,
                        )
                    except Exception:
                        pass
                elif fname in vanilla_fallbacks and vanilla_fallbacks[fname] is not None:
                    proj_candidates[fname] = vanilla_fallbacks[fname]

            after_sk_bf = proj_candidates.get("Skill.bin") or self.van_skill_bf
            after_proj_skill_keys = (
                {r.key for r in after_sk_bf.table("スキル").rows if r.key}
                if (after_sk_bf is not None and after_sk_bf.table("スキル") is not None)
                else set()
            )
            extra_del_proj = before_proj_skill_keys - after_proj_skill_keys
            if self._deleted_skill_ids or self._skill_dirty or extra_del_proj:
                self._validate_deleted_skills_before_persist(
                    candidate_bins=proj_candidates,
                    extra_deleted_sids=extra_del_proj,
                    allow_target_skill_keys=after_proj_skill_keys,
                )

            commit_writes = [(dest, blob) for dest, blob, _key in planned_writes] + [(manifest_path, manifest_bytes)]
            commit_unlinks = [dest for dest, _key, _th in planned_unlinks]
            mp.atomic_commit_files(commit_writes, commit_unlinks, expected_originals=expected_originals)

            prev_exported = self._exported_project_files.setdefault(proj_fs_id, {})
            own_del_map = self._own_deleted_project_keys.setdefault(proj_fs_id, {})
            for key, digest in new_export_hashes.items():
                prev_exported[key] = digest
                own_del_map.pop(key, None)
            for _dest, key, tomb_token in planned_unlinks:
                prev_exported.pop(key, None)
                own_del_map[key] = tomb_token
            for key in disowned_keys:
                prev_exported[key] = None
            return manifest

    def save_to_mod_dir(self, target_data_root: Path | None = None) -> dict[str, Any]:
        """Validate & save edited files back into the mod directory atomically under shared dir lock."""
        raw_target = target_data_root or self.mod_data_root
        if raw_target is None:
            raise ValueError("未加载可写 Mod 目录，请使用「导出 romfs/ Mod…」")
        data_root = mp.resolve_mod_data_root(Path(raw_target))
        self._ensure_not_vanilla_target(data_root, "保存回 Mod 目录")

        pack_root = self._detect_mod_pack_root(data_root)
        gd_dir = mp._find_child_dir_ci(data_root, "GameData") or (data_root / "GameData")

        with mp.project_export_lock(data_root):
            item_dest = gd_dir / "Item.bin"
            legion_dest = gd_dir / "Legion.bin"
            skill_dest = gd_dir / "Skill.bin"

            write_item = (
                self._item_dirty
                or not item_dest.is_file()
                or (pack_root is not None and not (gd_dir / "Item.bin.plan").is_file())
            )
            write_legion = self._legion_dirty and self.cur_legion_bf is not None
            write_skill = self._skill_dirty and self.cur_skill_bf is not None
            same_mod_root = (
                self.mod_data_root is not None
                and mp.resolve_mod_data_root(self.mod_data_root).resolve() == data_root.resolve()
            )

            # Check for external concurrent modifications on bins we are about to write and merge or abort
            candidate_write_bins: dict[str, gb.BinFile] = {}
            for rel, do_write, base_bf, cur_bf, dest_p in (
                ("Item.bin", write_item, self.base_bf, self.cur_bf, item_dest),
                ("Legion.bin", write_legion, self.base_legion_bf, self.cur_legion_bf, legion_dest),
                ("Skill.bin", write_skill, self.base_skill_bf, self.cur_skill_bf, skill_dest),
            ):
                if not do_write or cur_bf is None:
                    continue
                out_bf = cur_bf
                if same_mod_root and dest_p.is_file():
                    cur_disk_sha = self._file_sha256_hex(dest_p)
                    if cur_disk_sha != self._base_disk_sha.get(rel):
                        disk_bf = gb.read_bin(dest_p)
                        m_base = base_bf or cur_bf
                        merged_bytes, m_info = ma.merge_bin_three_way(m_base, disk_bf, cur_bf)
                        if m_info.get("conflicts"):
                            raise ValueError(
                                f"GameData/{rel} 已被其他会话修改且存在冲突，请先重新加载后再保存: {m_info['conflicts'][:3]}"
                            )
                        out_bf = gb.read_bin(merged_bytes)
                candidate_write_bins[rel] = out_bf

            # Build full post-save candidate snapshot of target gd_dir inside lock (written > target disk > vanilla)
            before_disk_skill_keys: set[str] = set()
            if skill_dest.is_file():
                try:
                    dt_sk = gb.read_bin(skill_dest).table("スキル")
                    if dt_sk is not None:
                        before_disk_skill_keys = {r.key for r in dt_sk.rows if r.key}
                except Exception:
                    pass

            vanilla_fallbacks: dict[str, gb.BinFile | None] = {
                "Item.bin": self.van_bf,
                "Legion.bin": self.van_legion_bf,
                "Skill.bin": self.van_skill_bf,
            }
            save_candidates: dict[str, gb.BinFile] = {}
            for fname in ("Item.bin", "Legion.bin", "Skill.bin", "Person.bin", "Growth.bin", "Job.bin", "Costume.bin"):
                if fname in candidate_write_bins:
                    save_candidates[fname] = candidate_write_bins[fname]
                elif (gd_dir / fname).is_file():
                    try:
                        save_candidates[fname] = gb.read_bin(gd_dir / fname)
                    except Exception:
                        pass
                elif fname in vanilla_fallbacks and vanilla_fallbacks[fname] is not None:
                    save_candidates[fname] = vanilla_fallbacks[fname]

            final_skill_bf = save_candidates.get("Skill.bin") or self.van_skill_bf
            final_skill_keys = (
                {r.key for r in final_skill_bf.table("スキル").rows if r.key}
                if (final_skill_bf is not None and final_skill_bf.table("スキル") is not None)
                else set()
            )
            disk_removed_sids = before_disk_skill_keys - final_skill_keys
            if self._deleted_skill_ids or self._skill_dirty or disk_removed_sids:
                self._validate_deleted_skills_before_persist(
                    candidate_bins=save_candidates,
                    extra_deleted_sids=disk_removed_sids,
                    allow_target_skill_keys=final_skill_keys,
                )
            if candidate_write_bins:
                self._validate_saved_refs_against_target_skills(candidate_write_bins, final_skill_bf)

            staged: list[tuple[Path, bytes]] = []
            updated_files: list[str] = []

            item_bytes: bytes | None = None
            if "Item.bin" in candidate_write_bins:
                item_bytes = gb.write_bin(candidate_write_bins["Item.bin"])
                staged.append((item_dest, item_bytes))
                updated_files.append(str(item_dest))

            legion_bytes: bytes | None = None
            if "Legion.bin" in candidate_write_bins:
                legion_bytes = gb.write_bin(candidate_write_bins["Legion.bin"])
                staged.append((legion_dest, legion_bytes))
                updated_files.append(str(legion_dest))

            skill_bytes: bytes | None = None
            if "Skill.bin" in candidate_write_bins:
                skill_bytes = gb.write_bin(candidate_write_bins["Skill.bin"])
                staged.append((skill_dest, skill_bytes))
                updated_files.append(str(skill_dest))

            msg_bytes: bytes | None = None
            msg_dest = data_root / "Msg" / "CNzh" / "Item.msbt.zst"
            if self.item_msg_doc is not None and self._msg_dirty:
                import zstandard
                msg_bytes = zstandard.ZstdCompressor(level=19).compress(self.item_msg_doc.to_bytes())
                staged.append((msg_dest, msg_bytes))
                updated_files.append(str(msg_dest))

            skill_msg_bytes: bytes | None = None
            skill_msg_dest = data_root / "Msg" / "CNzh" / "Skill.msbt.zst"
            if self.skill_msg_doc is not None and self._skill_msg_dirty:
                import zstandard
                skill_msg_bytes = zstandard.ZstdCompressor(level=19).compress(self.skill_msg_doc.to_bytes())
                staged.append((skill_msg_dest, skill_msg_bytes))
                updated_files.append(str(skill_msg_dest))

            plan_synced = False
            if pack_root is not None:
                g0_writes = self._stage_g0_metadata(
                    pack_root,
                    data_root,
                    gd_dir=gd_dir,
                    item_dest=item_dest,
                    item_bytes=item_bytes,
                    legion_dest=legion_dest,
                    legion_bytes=legion_bytes,
                    skill_dest=skill_dest,
                    skill_bytes=skill_bytes,
                    msg_dest=msg_dest,
                    msg_bytes=msg_bytes,
                    skill_msg_dest=skill_msg_dest,
                    skill_msg_bytes=skill_msg_bytes,
                )
                staged.extend(g0_writes)
                plan_synced = True

            # Validate every staged destination against vanilla files (including hardlinks) BEFORE any write
            van_inodes = self._vanilla_file_inodes()
            for dest, _blob in staged:
                self._ensure_dest_not_vanilla_file(dest, "保存回 Mod 目录", van_inodes=van_inodes)

            # Phase A: write all temp files first; Phase B: back up & replace with full rollback
            tmp_paths: list[tuple[Path, Path]] = []
            backups: list[tuple[Path, Path | None]] = []
            replaced: list[tuple[Path, Path | None]] = []
            try:
                for dest, blob in staged:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    tmp_path = dest.with_name(f".{dest.name}.tmp-{os.getpid()}")
                    tmp_paths.append((dest, tmp_path))
                    tmp_path.write_bytes(blob)

                for dest, tmp_path in tmp_paths:
                    bak = _backup_file(dest)
                    backups.append((dest, bak))
                    os.replace(tmp_path, dest)
                    replaced.append((dest, bak))
            except Exception:
                for _dest, tmp_path in tmp_paths:
                    tmp_path.unlink(missing_ok=True)
                for dest, bak in reversed(replaced):
                    if bak is not None and bak.is_file():
                        shutil.copy2(bak, dest)
                    else:
                        dest.unlink(missing_ok=True)
                for _dest, bak in reversed(backups):
                    if bak is not None and bak.is_file():
                        bak.unlink(missing_ok=True)
                raise

            # Update baseline & cached hashes ONLY for files actually written
            if same_mod_root:
                self.mod_gd = gd_dir
            if item_bytes is not None:
                if candidate_write_bins["Item.bin"] is not self.cur_bf:
                    self.cur_bf = copy.deepcopy(candidate_write_bins["Item.bin"])
                    itbl = self.cur_bf.table("アイテム")
                    self._rows = {r.key: r for r in itbl.rows if r.key} if itbl else {}
                self.base_bf = copy.deepcopy(self.cur_bf)
                self._item_dirty = False
                if same_mod_root:
                    self._base_disk_sha["Item.bin"] = _sha256_bytes(item_bytes).hex()
            if legion_bytes is not None:
                if candidate_write_bins["Legion.bin"] is not self.cur_legion_bf:
                    self.cur_legion_bf = copy.deepcopy(candidate_write_bins["Legion.bin"])
                self.base_legion_bf = copy.deepcopy(self.cur_legion_bf)
                self._legion_dirty = False
                if same_mod_root:
                    self._base_disk_sha["Legion.bin"] = _sha256_bytes(legion_bytes).hex()
            if skill_bytes is not None:
                if candidate_write_bins["Skill.bin"] is not self.cur_skill_bf:
                    self.cur_skill_bf = copy.deepcopy(candidate_write_bins["Skill.bin"])
                    stbl = self.cur_skill_bf.table("スキル")
                    self._skill_rows = {r.key: r for r in stbl.rows if r.key} if stbl else {}
                    self._rebuild_all_skills_list()
                self.base_skill_bf = copy.deepcopy(self.cur_skill_bf)
                self._rebuild_skill_baseline_maps()
                self._skill_dirty = False
                self._deleted_skill_ids.clear()
                if same_mod_root:
                    self._base_disk_sha["Skill.bin"] = _sha256_bytes(skill_bytes).hex()
            if self.item_msg_doc is not None and msg_bytes is not None:
                self._base_item_msgs = self._read_doc_texts(self.item_msg_doc)
                self._base_item_msgs_plain = self.item_msg_doc.get_texts(preserve_args=False)
                self._base_item_arg_labels = self.item_msg_doc.arg_labels()
                self._base_item_arg_segments = self._read_doc_arg_segments(self.item_msg_doc)
                self._msg_dirty = False
            if self.skill_msg_doc is not None and skill_msg_bytes is not None:
                self._base_skill_msgs = self._read_doc_texts(self.skill_msg_doc)
                self._base_skill_msgs_plain = self.skill_msg_doc.get_texts(preserve_args=False)
                self._base_skill_arg_labels = self.skill_msg_doc.arg_labels()
                self._base_skill_arg_segments = self._read_doc_arg_segments(self.skill_msg_doc)
                self._skill_msgs.update(self._base_skill_msgs)
                self._skill_msg_dirty = False
            self._rebuild_baseline_maps()
            if skill_bytes is not None or skill_msg_bytes is not None:
                self._rebuild_skill_origin_cache()
            self._session_rev += 1
            return {"files": updated_files, "g0_synced": plan_synced}

    def _stage_g0_metadata(
        self,
        pack_root: Path,
        data_root: Path,
        *,
        gd_dir: Path,
        item_dest: Path,
        item_bytes: bytes | None = None,
        legion_dest: Path,
        legion_bytes: bytes | None = None,
        skill_dest: Path,
        skill_bytes: bytes | None = None,
        msg_dest: Path,
        msg_bytes: bytes | None = None,
        skill_msg_dest: Path | None = None,
        skill_msg_bytes: bytes | None = None,
    ) -> list[tuple[Path, bytes]]:
        """Generate & validate .plan, resources.bin, and resource-manifest.json in memory."""
        staged: list[tuple[Path, bytes]] = []
        new_hashes: dict[str, tuple[bytes, int, int]] = {}
        expected_base_hashes: dict[str, bytes] = {}
        expected_paths: dict[str, tuple[str, str]] = {}

        if item_bytes is not None:
            if not self.van_item_path.is_file():
                raise FileNotFoundError(f"缺少原版基线文件，无法生成 G0 增量计划: {self.van_item_path}")
            van_item_bytes = self.van_item_path.read_bytes()
            expected_base_hashes["GameData/Item.bin"] = _sha256_bytes(van_item_bytes)
            item_plan = g0_plan.plan_table(van_item_bytes, item_bytes)
            plan_bytes = g0_plan.encode_table_plan(item_plan)
            item_plan_dest = gd_dir / "Item.bin.plan"
            staged.append((item_plan_dest, plan_bytes))
            new_hashes["GameData/Item.bin"] = (_sha256_bytes(item_bytes), len(item_bytes), len(plan_bytes))
            expected_paths["GameData/Item.bin"] = (
                item_dest.relative_to(pack_root).as_posix(),
                item_plan_dest.relative_to(pack_root).as_posix(),
            )

        if legion_bytes is not None:
            if not self.van_legion_path.is_file():
                raise FileNotFoundError(f"缺少原版 Legion.bin，无法生成 G0 增量计划: {self.van_legion_path}")
            van_legion_bytes = self.van_legion_path.read_bytes()
            expected_base_hashes["GameData/Legion.bin"] = _sha256_bytes(van_legion_bytes)
            lplan_bytes = g0_plan.encode_table_plan(g0_plan.plan_table(van_legion_bytes, legion_bytes))
            lplan_dest = gd_dir / "Legion.bin.plan"
            staged.append((lplan_dest, lplan_bytes))
            new_hashes["GameData/Legion.bin"] = (_sha256_bytes(legion_bytes), len(legion_bytes), len(lplan_bytes))
            expected_paths["GameData/Legion.bin"] = (
                legion_dest.relative_to(pack_root).as_posix(),
                lplan_dest.relative_to(pack_root).as_posix(),
            )

        if skill_bytes is not None:
            if not self.van_skill_path.is_file():
                raise FileNotFoundError(f"缺少原版 Skill.bin，无法生成 G0 增量计划: {self.van_skill_path}")
            van_skill_bytes = self.van_skill_path.read_bytes()
            expected_base_hashes["GameData/Skill.bin"] = _sha256_bytes(van_skill_bytes)
            splan_bytes = g0_plan.encode_table_plan(g0_plan.plan_table(van_skill_bytes, skill_bytes))
            splan_dest = gd_dir / "Skill.bin.plan"
            staged.append((splan_dest, splan_bytes))
            new_hashes["GameData/Skill.bin"] = (_sha256_bytes(skill_bytes), len(skill_bytes), len(splan_bytes))
            expected_paths["GameData/Skill.bin"] = (
                skill_dest.relative_to(pack_root).as_posix(),
                splan_dest.relative_to(pack_root).as_posix(),
            )

        if msg_bytes is not None:
            if not self.van_item_msg_path or not self.van_item_msg_path.is_file():
                raise FileNotFoundError("缺少原版 CNzh/Item.msbt.zst，无法生成 G0 文本增量计划")
            import zstandard
            dctx = zstandard.ZstdDecompressor()
            van_raw = dctx.decompress(self.van_item_msg_path.read_bytes())
            mod_raw = dctx.decompress(msg_bytes)
            expected_base_hashes["Msg/CNzh/Item.msbt.zst"] = _sha256_bytes(van_raw)
            mplan = g0_plan.encode_message_plan(g0_plan.plan_message(van_raw, mod_raw))
            mplan_dest = msg_dest.with_name(msg_dest.name + ".plan")
            staged.append((mplan_dest, mplan))
            new_hashes["Msg/CNzh/Item.msbt.zst"] = (_sha256_bytes(msg_bytes), len(msg_bytes), len(mplan))
            expected_paths["Msg/CNzh/Item.msbt.zst"] = (
                msg_dest.relative_to(pack_root).as_posix(),
                mplan_dest.relative_to(pack_root).as_posix(),
            )

        if skill_msg_bytes is not None and skill_msg_dest is not None:
            if not self.van_skill_msg_path or not self.van_skill_msg_path.is_file():
                raise FileNotFoundError("缺少原版 CNzh/Skill.msbt.zst，无法生成 G0 文本增量计划")
            import zstandard
            dctx = zstandard.ZstdDecompressor()
            van_sraw = dctx.decompress(self.van_skill_msg_path.read_bytes())
            mod_sraw = dctx.decompress(skill_msg_bytes)
            expected_base_hashes["Msg/CNzh/Skill.msbt.zst"] = _sha256_bytes(van_sraw)
            smplan = g0_plan.encode_message_plan(g0_plan.plan_message(van_sraw, mod_sraw))
            smplan_dest = skill_msg_dest.with_name(skill_msg_dest.name + ".plan")
            staged.append((smplan_dest, smplan))
            new_hashes["Msg/CNzh/Skill.msbt.zst"] = (
                _sha256_bytes(skill_msg_bytes),
                len(skill_msg_bytes),
                len(smplan),
            )
            expected_paths["Msg/CNzh/Skill.msbt.zst"] = (
                skill_msg_dest.relative_to(pack_root).as_posix(),
                smplan_dest.relative_to(pack_root).as_posix(),
            )

        res_bin = data_root / "resources.bin"
        if not res_bin.is_file():
            raise FileNotFoundError(f"G0 Mod 缺少索引文件 resources.bin: {res_bin}")
        res_out, matched = g0_plan.patch_resources_bin(
            res_bin.read_bytes(),
            {vp: h for vp, (h, _bl, _pl) in new_hashes.items()},
            expected_base_hashes=expected_base_hashes,
            expected_paths=expected_paths,
        )
        missing_res = sorted(set(new_hashes) - matched)
        if missing_res:
            raise ValueError(f"resources.bin 缺少对应条目，无法完成 G0 同步: {', '.join(missing_res)}")
        staged.append((res_bin, res_out))

        manifest_path = pack_root / "resource-manifest.json"
        if manifest_path.is_file():
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            files = manifest.get("files")
            if not isinstance(files, list):
                raise ValueError("resource-manifest.json 格式无效：缺少 files 列表")
            matched_manifest: set[str] = set()
            for ent in files:
                vp = ent.get("path")
                if vp in new_hashes:
                    exp_src, exp_plan = expected_paths[vp]
                    if "source" in ent and str(ent["source"]).replace("\\", "/") != exp_src:
                        raise ValueError(
                            f"resource-manifest.json 源文件路径与写入目标不一致 ({vp})："
                            f"清单={ent['source']!r}，实际={exp_src!r}"
                        )
                    if "plan" in ent and str(ent["plan"]).replace("\\", "/") != exp_plan:
                        raise ValueError(
                            f"resource-manifest.json 计划路径与写入目标不一致 ({vp})："
                            f"清单={ent['plan']!r}，实际={exp_plan!r}"
                        )
                    digest, b_len, p_len = new_hashes[vp]
                    ent["source_sha256"] = digest.hex()
                    if "bytes" in ent:
                        ent["bytes"] = b_len
                    if "plan_bytes" in ent:
                        ent["plan_bytes"] = p_len
                    matched_manifest.add(vp)
            missing_manifest = sorted(set(new_hashes) - matched_manifest)
            if missing_manifest:
                raise ValueError(f"resource-manifest.json 缺少对应条目: {', '.join(missing_manifest)}")
            staged.append((manifest_path, (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")))

        return staged
