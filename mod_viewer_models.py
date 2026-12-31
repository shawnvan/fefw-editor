"""mod_viewer_models.py - Pure constants, labels, and value helpers for ModViewerApp."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent

FILE_DESCRIPTIONS: dict[str, str] = {
    "AI.bin": "AI 行为指令与个体 AI 参数",
    "AnimSet.bin": "战斗与事件动作动画组",
    "AssetTable.bin": "模型/头像/立绘与外观条件资产索引",
    "AssetTable_P0.bin": "资产索引（联动/更新包 P0）",
    "AssetTable_P1.bin": "资产索引（DLC/更新包 P1）",
    "BattleField.bin": "战场总表（关联地形/配置/脚本/推荐等级/镜头）",
    "Calendar.bin": "游戏内日历、日程事件与角色生日",
    "Chapter.bin": "各章节/路线自由行动功能解锁标记",
    "CharaViewer.bin": "角色鉴赏模式数值调整",
    "CmdBtl.bin": "指令模拟战队伍与场地配置",
    "Costume.bin": "角色/兵种/特技着装限制规则",
    "Dungeon.bin": "迷宫全局参数、迷宫列表与遇敌象征",
    "EffectInfo.bin": "战斗与技能特效资源定义",
    "Ending.bin": "通关战绩、个人/配对后日谈与制作人员表",
    "FaceSet.bin": "头像表情集配置",
    "Facility.bin": "据点设施（料理/训练/温泉/神殿/止まり木）",
    "FacilityScene.bin": "设施过场演出（镜头/动作/站位/变量）",
    "Gmap.bin": "世界地图地点、道路、关口与探索事件",
    "GmapCommand.bin": "世界地图指令（引诱/设营/种田/派兵/兴行）",
    "GmapEvent.bin": "世界地图地域事件、待机对话与冥界化",
    "GroundAttribute.bin": "地面物理材质属性",
    "Growth.bin": "等级经验表、熟练度与 206 套角色成长表",
    "Growth_P0.bin": "成长与第 2 部补给表（更新包 P0）",
    "Hub.bin": "据点区域连接、快速传送与功能开放",
    "HubDebug.bin": "据点调试模板与背景检查",
    "HubMiniMap.bin": "据点小地图配置",
    "HubProgram.bin": "据点地图替换与脚本追加读取配置",
    "HubSound.bin": "据点环境音效配置",
    "Item.bin": "武器/魔法/道具/材料数值、商店与价值",
    "Item_P0.bin": "道具与武器数据（更新包 P0）",
    "Item_P1.bin": "道具与武器数据（更新包 P1）",
    "Job.bin": "兵种基础属性、补正、上限、支援与坐骑",
    "JobIntro.bin": "兵种介绍与兵种分组",
    "Legion.bin": "军团兵（指挥等级/编制/计策/属性）",
    "Movie.bin": "过场动画列表、字幕与 BGM 配置",
    "ObjectInfo.bin": "地图/据点可交互物件信息",
    "Person.bin": "角色/敌人数据（属性/成长/物品/掉落/难度差分）",
    "Profile.bin": "名册资料、所属势力、对话表情与排序",
    "PuppetDemo.bin": "木偶剧/过场站位与镜头配置",
    "Race.bin": "种族分类定义",
    "Recall.bin": "回想画廊分类与收录条件",
    "Recommend.bin": "系统推荐配装/兵种建议",
    "Reliance.bin": "支援关系、支援对话条件与招募规则",
    "Replacement.bin": "道具/数据替换映射表",
    "Reward.bin": "伟业录成就、因果报酬与名声等级阈值",
    "Reward_P0.bin": "配信奖励与通知（更新包 P0）",
    "Reward_P1.bin": "配信奖励与通知（更新包 P1）",
    "SideStory.bin": "外传关卡解锁条件与奖励配置",
    "Situation.bin": "角色状态与出击情况条件",
    "Skill.bin": "特技/战技/加护效果、范围与动作",
    "Skill_P0.bin": "特技与战技数据（更新包 P0）",
    "Skill_P1.bin": "特技与战技数据（更新包 P1）",
    "Subquest.bin": "支线任务、纳品需求与兵种解锁",
    "Subquest_P1.bin": "支线任务数据（更新包 P1）",
    "Template.bin": "数据表格式模板示例",
    "Terrain.bin": "地形属性（回避/防御/回复/宝箱/可破坏地形）",
    "Theater.bin": "剧场演目、看点与台本",
    "Timeline_Com.bin": "通用剧情时间线调度",
    "Timeline_Part0_Ism.bin": "第 0 部（伊斯马尔）剧情时间线",
    "Timeline_Part1_Dit.bin": "第 1 部（迪托利希篇）剧情时间线",
    "Timeline_Part1_Kai.bin": "第 1 部（凯篇）剧情时间线",
    "Timeline_Part1_Led.bin": "第 1 部（莱达篇）剧情时间线",
    "Timeline_Part1_Seo.bin": "第 1 部（西奥多拉篇）剧情时间线",
    "Timeline_Part2.bin": "第 2 部（战争篇）剧情时间线",
    "Timeline_Part3_Ism.bin": "第 3 部（伊斯马尔篇）剧情时间线",
    "Tutorial.bin": "游戏指南与 TIPS 词条",
    "Tutorial_P0.bin": "游戏指南词条（更新包 P0）",
    "Variable.bin": "全局/路线/章节存档标记与变量定义",
    "Variable_P0.bin": "变量定义（更新包 P0）",
    "Variable_P1.bin": "变量定义（更新包 P1）",
}

MODE_NAV_GROUPS: tuple[tuple[str, tuple[tuple[str, str, str], ...]], ...] = (
    (
        "Mod 编辑工作台",
        (
            ("item_edit", "道具与商店", "Item.bin / 商店 / 抽奖"),
            ("skill_edit", "特技与加护", "Skill.bin / 范围 / 加护"),
            ("job_edit", "兵种与转职", "Job.bin / 属性 / 技能 / 转职 / 坐骑"),
            ("person_edit", "角色与立绘", "Person / 外观 / 成长 / 立绘"),
            ("map_edit", "地图与关卡", "Dispos / Person / 宝箱"),
        ),
    ),
    (
        "数据浏览与对比",
        (
            ("ref_query", "全局引用查询", "跨表双向引用与精准跳转"),
            ("diff", "Mod 差分对比", "对比 Mod 与基线差异"),
            ("merge", "Mod 合并", "合并两个同基线 Mod 并处理冲突"),
            ("browse", "全量数据浏览", "浏览全部 GameData/*.bin"),
            ("terrain", "地形与宝箱", "Terrains/*.txt 只读浏览"),
        ),
    ),
)

MODE_TITLES: dict[str, str] = {
    mode: label for _grp, items in MODE_NAV_GROUPS for mode, label, _hint in items
}

def _fmt_val(val: Any) -> str:
    if isinstance(val, list):
        return json.dumps(val, ensure_ascii=False)
    if isinstance(val, float):
        return f"{val:.4g}"
    return str(val)

def _norm(val: Any) -> Any:
    if isinstance(val, float):
        return round(val, 6)
    if isinstance(val, list):
        return [_norm(x) for x in val]
    return val
