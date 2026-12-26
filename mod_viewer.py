"""mod_viewer.py - Tkinter GUI viewer for parsed GameData/*.bin, Terrains/*.txt, and Mod diffs.

Run:
  .venv/bin/python mod_viewer.py
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import queue
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from typing import Any

import game_assets as ga
import gamedata_bin as gb
import item_config as ic
from item_config_ui import ItemConfigEditorFrame
import job_config as jc
from job_config_ui import JobConfigEditorFrame
import map_config as mc
from map_config_ui import MapConfigEditorFrame
import mod_global_save as mgs
from mod_merge_ui import ModMergeFrame
import mod_project as mp
import mod_ref_index as mri
from mod_ref_ui import BatchReplaceDialog, GlobalRefBrowserFrame, GlobalRefWindow, SharedTemplateBanner
import mod_ref_guard
import mod_ref_replace as mrr
from mod_ui_theme import (
    FONT_PRESETS,
    THEMES,
    FontPack,
    ScrolledTreeview,
    SegmentedBar,
    apply_mod_theme,
    load_ui_settings,
    refresh_widget_theme,
    save_ui_settings,
    style_text_widget,
)
import msbt
import person_config as pc
from person_config_ui import PersonConfigEditorFrame
from skill_config_ui import SkillConfigEditorFrame

HERE = Path(__file__).resolve().parent
__version__ = "0.2.2-beta"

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

_INIT_UI_SETTINGS = load_ui_settings()
PALETTE: dict[str, str] = dict(THEMES[_INIT_UI_SETTINGS["theme"]])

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


def _short_path(path: Path | None, max_len: int = 38) -> str:
    if path is None:
        return "未选择"
    txt = str(path)
    if len(txt) <= max_len:
        return txt
    parts = path.parts
    if len(parts) >= 3:
        tail = "/".join(parts[-3:])
        if len(tail) + 2 <= max_len:
            return f"…/{tail}"
    return "…" + txt[-(max_len - 1):]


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


def _summarize_tdiff(td: dict[str, Any]) -> str:
    if td.get("status") == "added_table":
        return "+表"
    if "groups" in td:
        ag = sum(1 for g in td["groups"].values() if g.get("status") == "added_group")
        rg = sum(1 for g in td["groups"].values() if g.get("status") == "removed_group")
        mg = len(td["groups"]) - ag - rg
        parts = []
        if ag:
            parts.append(f"+{ag}组")
        if mg:
            parts.append(f"~{mg}组")
        if rg:
            parts.append(f"-{rg}组")
        return " ".join(parts)
    parts = []
    if td.get("added"):
        parts.append(f"+{len(td['added'])}")
    if td.get("modified"):
        parts.append(f"~{len(td['modified'])}")
    if td.get("removed"):
        parts.append(f"-{len(td['removed'])}")
    return " ".join(parts)


class ModViewerApp(tk.Tk):
    def __init__(
        self,
        vanilla_dir: Path | None = None,
        mod_dir: Path | None = None,
        initial_mode: str | None = None,
    ) -> None:
        super().__init__()
        self.title(f"FEFW Mod 工作台 · GameData 浏览器与编辑器 · v{__version__}")
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        win_w = min(1480, max(1120, sw - 80))
        win_h = min(940, max(720, sh - 100))
        self.geometry(f"{win_w}x{win_h}")
        self.minsize(1060, 700)

        ui_cfg = load_ui_settings()
        self._theme_key = tk.StringVar(value=ui_cfg["theme"])
        self._font_key = tk.StringVar(value=ui_cfg["font_size"])
        saved_romfs = Path(ui_cfg["romfs_dir"]) if ui_cfg.get("romfs_dir") else None
        self._romfs_dir: Path | None = saved_romfs if (saved_romfs and saved_romfs.is_dir()) else None
        self.palette: dict[str, str] = dict(THEMES[self._theme_key.get()])
        self.fonts: FontPack | None = None
        self._sidebar_visible = True
        self._nav_buttons: dict[str, ttk.Button] = {}

        self._vanilla_raw_dir: Path = Path(vanilla_dir) if vanilla_dir else (HERE / "GameData")
        self.vanilla_dir = mp._find_vanilla_gamedata(vanilla_dir) if vanilla_dir else (HERE / "GameData")
        default_mod_root = ic.default_mod_dir()
        if mod_dir is not None:
            self.mod_dir = mp.resolve_mod_gamedata_dir(mod_dir)
        elif default_mod_root is not None:
            self.mod_dir = mp.resolve_mod_gamedata_dir(default_mod_root)
        else:
            self.mod_dir = None

        if initial_mode:
            mode_val = initial_mode
        elif default_mod_root == ic.DEFAULT_MYMOD_DIR and mod_dir is None:
            mode_val = "item_edit"
        else:
            mode_val = "diff" if self.mod_dir else "browse"

        self._mode = tk.StringVar(value=mode_val)
        self._mode.trace_add("write", lambda *_a: self._sync_nav_state())
        self._detail_view = tk.StringVar(value="fields")
        self._filter_status = tk.StringVar(value="全部")
        self._search_var = tk.StringVar()
        self._only_changed_fields = tk.BooleanVar(value=False)

        self._diff_cache: dict[str, dict[str, Any]] = {}
        self._bin_cache: dict[Path, gb.BinFile] = {}
        self._bin_cache_sig: dict[Path, tuple[int, int]] = {}
        self._current_file_rel: str | None = None
        self._current_entries: list[dict[str, Any]] = []
        self._entry_by_iid: dict[str, dict[str, Any]] = {}
        self._selected_entry: dict[str, Any] | None = None
        self._terrain_files: list[Path] = []
        self._loading = False
        self._worker_queue: queue.Queue[tuple[dict[str, dict[str, Any]], dict[Path, gb.BinFile]]] = queue.Queue()
        self._dispos_titles: dict[str, str] = {}
        self._terrain_titles: dict[str, list[str]] = {}
        self._title_index_dir: Path | None = None
        self._bring_front_after_id: str | None = None
        self._topmost_after_id: str | None = None
        self._poll_after_id: str | None = None
        self._ref_build_after_id: str | None = None
        self._ref_debounce_after_id: str | None = None
        self._global_g0_blocked_reason: str = ""
        self._ref_index_mgr: mri.GlobalRefIndexManager | None = None
        self._ref_asset_resolver: ga.GameAssetResolver | None = None
        self._ref_query_frame: GlobalRefBrowserFrame | None = None
        self._ref_window: GlobalRefWindow | None = None
        self._ref_building: bool = False
        self._ref_dirty_pending: bool = False
        self._ref_active_gen: int = 0
        self._ref_worker_queue: queue.Queue[tuple[str, Any]] = queue.Queue()
        self._ref_listeners: list[Any] = []
        self._current_bin_is_mod: bool = False

        self._setup_style()
        self._build_ui()
        self._sync_nav_state()
        self._sync_global_action_buttons()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self._load_initial()

    def _setup_style(self) -> None:
        new_p, fonts = apply_mod_theme(self, self._theme_key.get(), self._font_key.get())
        self.palette.clear()
        self.palette.update(new_p)
        PALETTE.clear()
        PALETTE.update(new_p)
        self.fonts = fonts

    def _apply_appearance(self) -> None:
        theme = self._theme_key.get()
        font_sz = self._font_key.get()
        save_ui_settings(theme, font_sz)
        self._setup_style()
        assert self.fonts is not None
        refresh_widget_theme(self, self.palette, self.fonts)
        if self._person_editor is not None:
            self._person_editor.apply_theme(self.palette)
        if self._item_editor is not None:
            self._item_editor.apply_theme(self.palette)
        if self._skill_editor is not None:
            self._skill_editor.apply_theme(self.palette)
        if self._job_editor is not None:
            self._job_editor.apply_theme(self.palette)
        if self._merge_frame is not None:
            self._merge_frame.apply_theme(self.palette)
        if self._ref_query_frame is not None:
            self._ref_query_frame.apply_theme(self.palette, self.fonts)
        if self._ref_window is not None:
            self._ref_window.apply_theme(self.palette, self.fonts)
        self._sync_nav_state()

    def _toggle_sidebar(self) -> None:
        if self._sidebar_visible:
            self._sidebar.pack_forget()
            self._sidebar_visible = False
        else:
            self._sidebar.pack(side="left", fill="y", before=self._body)
            self._sidebar_visible = True

    def _select_mode(self, mode: str) -> None:
        self._mode.set(mode)
        self._on_mode_change()

    def _sync_nav_state(self) -> None:
        cur = self._mode.get()
        for mode, btn in self._nav_buttons.items():
            try:
                btn.configure(style="NavActive.TButton" if mode == cur else "Nav.TButton")
            except tk.TclError:
                pass
        if hasattr(self, "_mode_badge"):
            self._mode_badge.configure(text=MODE_TITLES.get(cur, cur))

    def _build_ui(self) -> None:
        # Top header bar
        top = ttk.Frame(self, style="Header.TFrame", padding=(12, 8))
        top.pack(fill="x")

        left_hdr = ttk.Frame(top, style="Header.TFrame")
        left_hdr.pack(side="left")
        ttk.Button(left_hdr, text="☰", width=3, style="Small.TButton", command=self._toggle_sidebar).pack(
            side="left", padx=(0, 10)
        )
        ttk.Label(left_hdr, text="FEFW Mod 工作台", style="SideTitle.TLabel").pack(side="left")
        self._mode_badge = ttk.Label(left_hdr, text="", style="AccentChip.TLabel")
        self._mode_badge.pack(side="left", padx=(10, 0))

        right_hdr = ttk.Frame(top, style="Header.TFrame")
        right_hdr.pack(side="right")

        self.van_lbl = ttk.Label(
            right_hdr, text=f"基线: {_short_path(self.vanilla_dir, 26)}", style="SideMuted.TLabel"
        )
        self.van_lbl.pack(side="left")
        ttk.Button(right_hdr, text="切换基线…", style="Small.TButton", command=self._pick_vanilla).pack(
            side="left", padx=(6, 10)
        )

        self.mod_lbl = ttk.Label(
            right_hdr, text=f"Mod: {_short_path(self.mod_dir, 26)}", style="SideMuted.TLabel"
        )
        self.mod_lbl.pack(side="left")
        ttk.Button(right_hdr, text="切换 Mod…", style="Small.TButton", command=self._pick_mod).pack(
            side="left", padx=(6, 10)
        )
        self._save_all_btn = ttk.Button(
            right_hdr, text="保存全部", style="Accent.TButton", command=self._on_save_all
        )
        self._save_all_btn.pack(side="left", padx=(0, 6))
        self._export_all_romfs_btn = ttk.Button(
            right_hdr, text="统一导出 RomFS…", style="Small.TButton", command=self._on_export_unified_romfs
        )
        self._export_all_romfs_btn.pack(side="left", padx=(0, 8))
        ttk.Button(right_hdr, text="重新解析", style="Small.TButton", command=self._reload).pack(side="left")

        self._top_sep = ttk.Separator(self, orient="horizontal")
        self._top_sep.pack(fill="x")

        self._global_g0_banner = ttk.Frame(self, style="Header.TFrame", padding=(12, 3))
        self._global_g0_hint_lbl = ttk.Label(
            self._global_g0_banner,
            text="提示：当前加载的是 G0 增量 Mod，首版「保存全部」与「统一导出 RomFS」已禁用，请继续使用各编辑页原有保存/导出入口。",
            style="SideMuted.TLabel",
        )
        self._global_g0_hint_lbl.pack(side="left")

        # Status bar (packed bottom before workspace so switching views keeps it visible)
        status_bar = ttk.Frame(self, style="Header.TFrame", padding=(12, 5))
        status_bar.pack(side="bottom", fill="x")
        self._mute_normal_impact_preview = False
        self.restore_impact_btn = ttk.Button(status_bar, text="普通预览已静音 · 点击恢复",
                                             command=lambda: self.set_impact_mute(False))
        self.status_var = tk.StringVar(value="就绪")
        ttk.Label(status_bar, textvariable=self.status_var, style="Status.TLabel").pack(side="left")

        # Main workspace: left sidebar + right body
        workspace = ttk.Frame(self)
        workspace.pack(fill="both", expand=True)

        self._sidebar = ttk.Frame(workspace, style="Side.TFrame", width=184, padding=(8, 10))
        self._sidebar.pack(side="left", fill="y")
        self._sidebar.pack_propagate(False)

        for g_idx, (grp_title, items) in enumerate(MODE_NAV_GROUPS):
            ttk.Label(
                self._sidebar, text=grp_title, style="SideSection.TLabel",
                padding=(4, 0, 0, 4),
            ).pack(anchor="w", pady=(0 if g_idx == 0 else 12, 2))
            for mode, label, _hint in items:
                btn = ttk.Button(
                    self._sidebar,
                    text=label,
                    style="Nav.TButton",
                    command=lambda m=mode: self._select_mode(m),
                )
                btn.pack(fill="x", pady=2)
                self._nav_buttons[mode] = btn

        # Bottom appearance controls in sidebar
        appear = ttk.Frame(self._sidebar, style="Side.TFrame")
        appear.pack(side="bottom", fill="x", pady=(8, 0))
        ttk.Separator(appear, orient="horizontal").pack(fill="x", pady=(0, 8))
        ttk.Label(appear, text="界面配色", style="SideSection.TLabel").pack(anchor="w", pady=(0, 4))
        SegmentedBar(
            appear,
            self._theme_key,
            [("light", "浅色"), ("slate", "柔灰"), ("dark", "深色")],
            command=self._apply_appearance,
            style="Side.TFrame",
        ).pack(fill="x", pady=(0, 8))
        ttk.Label(appear, text="字体大小", style="SideSection.TLabel").pack(anchor="w", pady=(0, 4))
        SegmentedBar(
            appear,
            self._font_key,
            [(k, lbl) for k, (lbl, _sz) in FONT_PRESETS.items()],
            command=self._apply_appearance,
            style="Side.TFrame",
        ).pack(fill="x")

        ttk.Separator(workspace, orient="vertical").pack(side="left", fill="y")

        self._body = ttk.Frame(workspace, padding=(10, 10, 10, 8))
        self._body.pack(side="left", fill="both", expand=True)

        # Main 3-pane split (browser modes)
        self._paned = ttk.PanedWindow(self._body, orient="horizontal")
        self._paned.pack(fill="both", expand=True)
        paned = self._paned
        self._map_editor: MapConfigEditorFrame | None = None
        self._item_editor: ItemConfigEditorFrame | None = None
        self._skill_editor: SkillConfigEditorFrame | None = None
        self._job_editor: JobConfigEditorFrame | None = None
        self._person_editor: PersonConfigEditorFrame | None = None
        self._merge_frame: ModMergeFrame | None = None
        self._shared_item_skill_session: ic.ItemConfigSession | None = None
        self._lazy_job_session: jc.JobConfigSession | None = None
        self._lazy_person_session: pc.PersonConfigSession | None = None
        self._lazy_map_session: mc.MapConfigSession | None = None

        # Pane 1: file list
        left = ttk.Frame(paned, style="Section.TFrame", padding=10)
        paned.add(left, weight=2)
        ttk.Label(left, text="文件列表", style="SectionTitle.TLabel").pack(anchor="w")
        self.file_search = ttk.Entry(left)
        self.file_search.pack(fill="x", pady=(6, 8))
        self.file_search.bind("<KeyRelease>", lambda _e: self._refresh_file_tree())

        f_wrap = ScrolledTreeview(left, columns=("desc", "info"), show="tree headings", selectmode="browse")
        f_wrap.pack(fill="both", expand=True)
        self.file_tree = f_wrap.tree
        self.file_tree.heading("#0", text="文件", anchor="w")
        self.file_tree.heading("desc", text="内容说明", anchor="w")
        self.file_tree.heading("info", text="摘要", anchor="w")
        self.file_tree.column("#0", width=140, minwidth=95)
        self.file_tree.column("desc", width=180, minwidth=110)
        self.file_tree.column("info", width=80, minwidth=65, stretch=False)
        self.file_tree.bind("<<TreeviewSelect>>", self._on_file_select)

        # Pane 2: entries (tables / groups / rows)
        mid = ttk.Frame(paned, style="Section.TFrame", padding=10)
        paned.add(mid, weight=3)
        mid_top = ttk.Frame(mid, style="Card.TFrame")
        mid_top.pack(fill="x")
        ttk.Label(mid_top, text="记录列表", style="SectionTitle.TLabel").pack(side="left")
        self.entry_count_lbl = ttk.Label(mid_top, text="", style="Muted.TLabel")
        self.entry_count_lbl.pack(side="right")

        mid_filter = ttk.Frame(mid, style="Card.TFrame")
        mid_filter.pack(fill="x", pady=(6, 8))
        self.search_entry = ttk.Entry(mid_filter, textvariable=self._search_var)
        self.search_entry.pack(side="left", fill="x", expand=True)
        self._search_var.trace_add("write", lambda *_a: self._refresh_entry_tree())
        self.status_cb = ttk.Combobox(
            mid_filter, state="readonly", width=9,
            textvariable=self._filter_status, values=("全部", "新增", "修改", "删除"),
        )
        self.status_cb.pack(side="left", padx=(6, 0))
        self.status_cb.bind("<<ComboboxSelected>>", lambda _e: self._refresh_entry_tree())

        e_wrap = ScrolledTreeview(mid, columns=("tag", "summary"), show="tree headings", selectmode="browse")
        e_wrap.pack(fill="both", expand=True)
        self.entry_tree = e_wrap.tree
        self.entry_tree.heading("#0", text="表 / 分组 / 行键", anchor="w")
        self.entry_tree.heading("tag", text="状态", anchor="w")
        self.entry_tree.heading("summary", text="说明", anchor="w")
        self.entry_tree.column("#0", width=170, minwidth=110)
        self.entry_tree.column("tag", width=64, minwidth=50, stretch=False)
        self.entry_tree.column("summary", width=150, minwidth=90)
        self.entry_tree.tag_configure("added", foreground=self.palette["added"])
        self.entry_tree.tag_configure("modified", foreground=self.palette["modified"])
        self.entry_tree.tag_configure("removed", foreground=self.palette["removed"])
        self.entry_tree.bind("<<TreeviewSelect>>", self._on_entry_select)

        # Pane 3: details (fields table + JSON preview)
        right = ttk.Frame(paned, style="Section.TFrame", padding=10)
        paned.add(right, weight=5)
        r_top = ttk.Frame(right, style="Card.TFrame")
        r_top.pack(fill="x")
        self.detail_title = ttk.Label(r_top, text="选中一条记录查看全部字段", style="SectionTitle.TLabel")
        self.detail_title.pack(side="left")
        ttk.Checkbutton(
            r_top, text="仅显示改动字段", variable=self._only_changed_fields,
            command=self._render_selected_entry,
        ).pack(side="right")

        r_bar = ttk.Frame(right, style="Card.TFrame")
        r_bar.pack(fill="x", pady=(8, 8))
        SegmentedBar(
            r_bar,
            self._detail_view,
            [("fields", "字段详情"), ("json", "JSON 原始结构")],
            command=self._on_detail_view_change,
        ).pack(side="left")

        self._detail_stack = ttk.Frame(right, style="Card.TFrame")
        self._detail_stack.pack(fill="both", expand=True)

        self._tab_fields = ScrolledTreeview(
            self._detail_stack, columns=("ftype", "vanilla", "mod"), show="tree headings", selectmode="browse"
        )
        self.field_tree = self._tab_fields.tree
        self.field_tree.heading("#0", text="字段名", anchor="w")
        self.field_tree.heading("ftype", text="类型", anchor="w")
        self.field_tree.heading("vanilla", text="原版值", anchor="w")
        self.field_tree.heading("mod", text="Mod / 解析值", anchor="w")
        self.field_tree.column("#0", width=180, minwidth=120)
        self.field_tree.column("ftype", width=80, minwidth=60, stretch=False)
        self.field_tree.column("vanilla", width=230, minwidth=120)
        self.field_tree.column("mod", width=260, minwidth=140)
        self.field_tree.tag_configure("changed", foreground=self.palette["modified"])
        self.field_tree.tag_configure("added", foreground=self.palette["added"])
        self._tab_fields.pack(fill="both", expand=True)

        self._tab_json = ttk.Frame(self._detail_stack, style="Card.TFrame")
        self._tab_json.columnconfigure(0, weight=1)
        self._tab_json.rowconfigure(0, weight=1)
        self.json_text = tk.Text(self._tab_json, wrap="none")
        self.json_text._is_mono_text = True  # type: ignore[attr-defined]
        assert self.fonts is not None
        style_text_widget(self.json_text, self.palette, self.fonts.mono_body)
        js_y = ttk.Scrollbar(self._tab_json, orient="vertical", command=self.json_text.yview)
        js_x = ttk.Scrollbar(self._tab_json, orient="horizontal", command=self.json_text.xview)
        self.json_text.configure(yscrollcommand=js_y.set, xscrollcommand=js_x.set)
        self.json_text.grid(row=0, column=0, sticky="nsew")
        js_y.grid(row=0, column=1, sticky="ns")
        js_x.grid(row=1, column=0, sticky="ew")

    def _on_detail_view_change(self) -> None:
        if self._detail_view.get() == "json":
            self._tab_fields.pack_forget()
            self._tab_json.pack(fill="both", expand=True)
        else:
            self._tab_json.pack_forget()
            self._tab_fields.pack(fill="both", expand=True)

    def _cancel_after_id(self, attr: str) -> None:
        aid = getattr(self, attr, None)
        if aid is not None:
            try:
                self.after_cancel(aid)
            except tk.TclError:
                pass
            setattr(self, attr, None)

    def destroy(self) -> None:
        self._loading = False
        self._cancel_after_id("_bring_front_after_id")
        self._cancel_after_id("_topmost_after_id")
        self._cancel_after_id("_poll_after_id")
        self._cancel_after_id("_ref_build_after_id")
        self._cancel_after_id("_ref_debounce_after_id")
        if self._ref_index_mgr is not None:
            self._ref_index_mgr.cancel_active_build()
        if self._ref_window is not None:
            win = self._ref_window
            self._ref_window = None
            try:
                if win.winfo_exists():
                    win.destroy()
            except tk.TclError:
                pass
        super().destroy()

    # ------------------------------------------------------------------ loading
    def _load_initial(self) -> None:
        if self._mode.get() in ("ref_query", "map_edit", "item_edit", "skill_edit", "job_edit", "person_edit", "merge"):
            self._on_mode_change()
        else:
            self._reload()
        self._cancel_after_id("_bring_front_after_id")
        self._bring_front_after_id = self.after(100, self._bring_to_front)

    def _clear_topmost(self) -> None:
        self._topmost_after_id = None
        try:
            if self.winfo_exists():
                self.attributes("-topmost", False)
        except tk.TclError:
            pass

    def _bring_to_front(self) -> None:
        self._bring_front_after_id = None
        try:
            if not self.winfo_exists() or self.state() == "withdrawn":
                return
            self.deiconify()
            self.lift()
            self.attributes("-topmost", True)
            self._cancel_after_id("_topmost_after_id")
            self._topmost_after_id = self.after(200, self._clear_topmost)
            self.focus_force()
        except tk.TclError:
            pass

    def _unsaved_editor_parts(
        self,
        *,
        editors: tuple[str, ...] = ("item_edit", "skill_edit", "job_edit", "person_edit", "map_edit"),
    ) -> list[str]:
        parts: list[str] = []
        item_skill_summary: list[str] = []
        item_skill_included = False
        if "item_edit" in editors and self._item_editor is not None:
            has_item_draft = bool(
                callable(getattr(self._item_editor, "has_unapplied_draft", None))
                and self._item_editor.has_unapplied_draft()
            )
            if self._item_editor.has_unsaved_changes():
                if self._item_editor.session is not None and not item_skill_included:
                    item_skill_summary.extend(self._item_editor.session.unsaved_summary())
                    item_skill_included = True
                if has_item_draft:
                    item_skill_summary.append("道具与商店表单有未应用草稿")
        if "skill_edit" in editors and self._skill_editor is not None:
            has_skill_draft = bool(
                callable(getattr(self._skill_editor, "has_unapplied_draft", None))
                and self._skill_editor.has_unapplied_draft()
            )
            if self._skill_editor.has_unsaved_changes():
                if self._skill_editor.session is not None and not item_skill_included:
                    item_skill_summary.extend(self._skill_editor.session.unsaved_summary())
                    item_skill_included = True
                if has_skill_draft:
                    item_skill_summary.append("特技与加护表单有未应用草稿")
        if (
            not item_skill_included
            and ("item_edit" in editors or "skill_edit" in editors)
            and self._shared_item_skill_session is not None
            and self._shared_item_skill_session.has_unsaved_changes()
        ):
            item_skill_summary.extend(self._shared_item_skill_session.unsaved_summary())
            item_skill_included = True
        if item_skill_summary:
            parts.append(f"• Item / Skill 编辑器: {', '.join(item_skill_summary)}")
        if "job_edit" in editors:
            j_sess = self._active_job_session()
            if j_sess is not None and (
                (self._job_editor is not None and self._job_editor.has_unsaved_changes())
                or j_sess.has_unsaved_changes()
            ):
                job_parts = list(j_sess.unsaved_summary())
                if self._job_editor is not None and self._job_editor.has_unapplied_draft():
                    job_parts.append("当前表单有未应用草稿")
                items = ", ".join(job_parts) or "未保存修改"
                parts.append(f"• 兵种与转职编辑器: {items}")
        if "person_edit" in editors:
            p_sess = self._active_person_session()
            if p_sess is not None and (
                (self._person_editor is not None and self._person_editor.has_unsaved_changes())
                or p_sess.has_unsaved_changes()
            ):
                person_parts = list(p_sess.unsaved_summary())
                if self._person_editor is not None and callable(getattr(self._person_editor, "has_unapplied_draft", None)) and self._person_editor.has_unapplied_draft():
                    person_parts.append("当前表单有未应用草稿")
                items = ", ".join(person_parts) or "未保存修改"
                parts.append(f"• 角色与立绘编辑器: {items}")
        if "map_edit" in editors:
            m_sess = self._active_map_session()
            if m_sess is not None:
                nb, nt = m_sess.dirty_summary()
                has_map_draft = bool(
                    self._map_editor is not None
                    and callable(getattr(self._map_editor, "has_unapplied_draft", None))
                    and self._map_editor.has_unapplied_draft()
                )
                map_parts: list[str] = []
                if nb or nt:
                    map_parts.append(f"{nb} 个 .bin / {nt} 张地形")
                if has_map_draft:
                    map_parts.append("当前表单有未应用草稿")
                if map_parts:
                    parts.append(f"• 地图配置编辑器: {', '.join(map_parts)}")
        return parts

    def _confirm_discard_unsaved(
        self,
        action_label: str,
        *,
        editors: tuple[str, ...] = ("item_edit", "skill_edit", "job_edit", "person_edit", "map_edit"),
    ) -> bool:
        parts = self._unsaved_editor_parts(editors=editors)
        if not parts:
            return True
        return bool(
            messagebox.askyesno(
                "存在未保存的修改",
                f"当前存在尚未保存/导出的编辑内容：\n"
                + "\n".join(parts)
                + f"\n\n执行「{action_label}」将会重新加载并丢弃这些修改，确认继续吗？",
                parent=self,
            )
        )

    def _active_job_session(self) -> jc.JobConfigSession | None:
        if self._job_editor is not None and self._job_editor.session is not None:
            return self._job_editor.session
        return self._lazy_job_session

    def _active_person_session(self) -> pc.PersonConfigSession | None:
        if self._person_editor is not None and self._person_editor.session is not None:
            return self._person_editor.session
        return self._lazy_person_session

    def _active_map_session(self) -> mc.MapConfigSession | None:
        if self._map_editor is not None and self._map_editor.session is not None:
            return self._map_editor.session
        return self._lazy_map_session

    def _build_global_session_bundle(self) -> mgs.GlobalSessionBundle:
        van_root = self.vanilla_dir.parent if self.vanilla_dir.name == "GameData" else self.vanilla_dir
        mod_root = mp.resolve_mod_data_root(self.mod_dir) if self.mod_dir else None
        return mgs.GlobalSessionBundle(
            vanilla_root=van_root,
            mod_data_root=mod_root,
            romfs_root=self._romfs_dir,
            item_skill_session=self._shared_item_skill_session,
            job_session=self._active_job_session(),
            person_session=self._active_person_session(),
            map_session=self._active_map_session(),
        )

    def _sync_global_action_buttons(self) -> None:
        if not hasattr(self, "_save_all_btn") or not hasattr(self, "_export_all_romfs_btn"):
            return
        bundle = self._build_global_session_bundle()
        is_g0, g0_reason = mgs.detect_g0_unsupported(bundle)
        self._global_g0_blocked_reason = g0_reason if is_g0 else ""
        if is_g0:
            self._save_all_btn.configure(state="disabled")
            self._export_all_romfs_btn.configure(state="disabled")
            if not self._global_g0_banner.winfo_manager():
                self._global_g0_banner.pack(fill="x", after=self._top_sep)
        else:
            if self._global_g0_banner.winfo_manager():
                self._global_g0_banner.pack_forget()
            self._export_all_romfs_btn.configure(state="normal")
            self._save_all_btn.configure(state="normal" if self.mod_dir is not None else "disabled")

    def _check_unapplied_drafts(self) -> tuple[list[str], list[str]]:
        draft_pages: list[str] = []
        undetectable_pages: list[str] = []
        editor_specs = (
            ("道具与商店", self._item_editor),
            ("特技与加护", self._skill_editor),
            ("兵种与转职", self._job_editor),
            ("角色与立绘", self._person_editor),
            ("地图与关卡", self._map_editor),
        )
        for label, ed in editor_specs:
            if ed is None or getattr(ed, "session", None) is None:
                continue
            draft_fn = getattr(ed, "has_unapplied_draft", None)
            if callable(draft_fn):
                if draft_fn():
                    draft_pages.append(label)
            else:
                undetectable_pages.append(label)
        return draft_pages, undetectable_pages

    def _confirm_global_action(
        self,
        *,
        action_title: str,
        target_path: Path,
        summary: mgs.GlobalChangeSummary,
        undetectable_pages: list[str],
        is_export: bool,
    ) -> bool:
        mod_lines = [f"• {name}: {', '.join(items)}" for name, items in summary.modules]
        lines = [
            f"即将执行「{action_title}」，涉及以下已应用的修改：",
            *mod_lines,
            "",
        ]
        if is_export:
            revert_cnt = len(summary.reverted_paths)
            extra_parts: list[str] = []
            if revert_cnt:
                extra_parts.append(f"其中 {revert_cnt} 个已恢复原版，不会带回旧底稿")
            if summary.base_mod_copy_count:
                extra_parts.append(f"另保留当前 Mod 原有文件 {summary.base_mod_copy_count} 个")
            extra_txt = f"（{'；'.join(extra_parts)}）" if extra_parts else ""
            lines.append(f"涉及变更文件：{summary.file_count} 个{extra_txt}")
        else:
            lines.append(f"待写入文件：{summary.file_count} 个（沿用现有 .bak 备份规则）")
        lines.append(f"目标路径：{target_path}")
        if summary.has_person_both_sides:
            lines.append("提示：角色与地图均修改了 Person.bin，将按共同底稿执行三路合并。")
        lines.append("")
        if undetectable_pages:
            lines.append(
                f"注意：仅处理已应用到会话的内容；{'、'.join(undetectable_pages)} 页面暂无草稿检测，"
                "请确认已先点击对应表单的「应用」按钮。"
            )
        else:
            lines.append("注意：仅处理已应用到会话的内容。")
        return bool(messagebox.askokcancel(action_title, "\n".join(lines), parent=self))

    def _snapshot_editor_selections(self) -> dict[str, Any]:
        snap: dict[str, Any] = {}
        if self._item_editor is not None and self._item_editor.session is not None:
            idx = self._item_editor._cur_item_idx
            rows = self._item_editor.session.items_table().rows
            iid = rows[idx].key if (idx is not None and 0 <= idx < len(rows)) else None
            snap["item"] = {"iid": iid, "subview": self._item_editor._subview.get()}
        if self._skill_editor is not None and self._skill_editor.session is not None:
            idx = self._skill_editor._cur_skill_idx
            tbl = self._skill_editor.session.skill_table()
            sid = tbl.rows[idx].key if (tbl is not None and idx is not None and 0 <= idx < len(tbl.rows)) else None
            snap["skill"] = {"sid": sid, "subview": self._skill_editor._subview.get()}
        if self._job_editor is not None and self._job_editor.session is not None:
            snap["job"] = {"jid": self._job_editor._cur_jid}
        if self._person_editor is not None and self._person_editor.session is not None:
            snap["person"] = {"pid": self._person_editor._cur_pid}
        if self._map_editor is not None and self._map_editor.session is not None:
            snap["map"] = self._map_editor.snapshot_selection()
        return snap

    def _restore_editor_selections(self, snap: dict[str, Any]) -> None:
        item_snap = snap.get("item")
        if item_snap and self._item_editor is not None and self._item_editor.session is not None:
            if item_snap.get("iid"):
                self._item_editor.select_item_by_id(item_snap["iid"])
            sub = item_snap.get("subview")
            if sub and self._item_editor._subview.get() != sub:
                self._item_editor._subview.set(sub)
                self._item_editor._on_subview_change()
        skill_snap = snap.get("skill")
        if skill_snap and self._skill_editor is not None and self._skill_editor.session is not None:
            if skill_snap.get("sid"):
                self._skill_editor.select_skill_by_id(skill_snap["sid"])
            sub = skill_snap.get("subview")
            if sub and self._skill_editor._subview.get() != sub:
                self._skill_editor._subview.set(sub)
                self._skill_editor._on_subview_change()
        job_snap = snap.get("job")
        if job_snap and self._job_editor is not None and self._job_editor.session is not None:
            if job_snap.get("jid"):
                self._job_editor.select_job_by_id(job_snap["jid"])
        person_snap = snap.get("person")
        if person_snap and self._person_editor is not None and self._person_editor.session is not None:
            if person_snap.get("pid"):
                self._person_editor.select_person_by_id(person_snap["pid"])
        map_snap = snap.get("map")
        if map_snap and self._map_editor is not None and self._map_editor.session is not None:
            self._map_editor.restore_selection(map_snap)

    def _on_save_all(self) -> bool:
        bundle = self._build_global_session_bundle()
        is_g0, g0_reason = mgs.detect_g0_unsupported(bundle)
        if is_g0:
            messagebox.showinfo("暂不支持 G0 模式", g0_reason, parent=self)
            return False
        if self.mod_dir is None:
            messagebox.showinfo("提示", "当前未加载普通 Mod 目录，请改用「统一导出 RomFS…」。", parent=self)
            return False

        draft_pages, undetectable_pages = self._check_unapplied_drafts()
        if draft_pages:
            messagebox.showwarning(
                "存在未应用草稿",
                f"检测到以下页面存在未应用的表单草稿：{'、'.join(draft_pages)}\n\n"
                "已停止保存并保留当前输入，请先在对应页面应用或放弃草稿后再试。",
                parent=self,
            )
            return False

        try:
            summary = mgs.preview_global_changes(bundle)
        except Exception as exc:
            messagebox.showerror("保存全部失败", str(exc), parent=self)
            return False
        if not summary.has_changes:
            messagebox.showinfo(
                "无改动",
                "当前没有已应用的未保存改动。\n（若刚在表单中修改了内容，请先点击对应页面的「应用」按钮。）",
                parent=self,
            )
            return False

        target_root = mp.resolve_mod_data_root(self.mod_dir)
        if not self._confirm_global_action(
            action_title="保存全部",
            target_path=target_root,
            summary=summary,
            undetectable_pages=undetectable_pages,
            is_export=False,
        ):
            return False

        sel_snap = self._snapshot_editor_selections()
        try:
            res = mgs.save_all_to_mod_dir(bundle, target_data_root=target_root)
        except Exception as exc:
            messagebox.showerror("保存全部失败", str(exc), parent=self)
            return False

        # Reload all loaded sessions from saved disk state & restore current selections
        try:
            staged = self._stage_editor_sessions(self.vanilla_dir, self.mod_dir)
            self._commit_editor_sessions(staged)
            self._restore_editor_selections(sel_snap)
        except Exception:
            # Sessions are already synced in-place; refresh all visible editor views as fallback
            self._sync_item_skill_views()
            self._sync_job_views()
            if self._map_editor is not None:
                self._map_editor._update_dirty_lbl()

        self._bin_cache.clear()
        self._bin_cache_sig.clear()
        self._diff_cache.clear()
        self._sync_global_action_buttons()
        self._notify_ref_index_changed(full=False)
        if self._mode.get() == "diff":
            self._reload()

        n_files = len(res.get("rel_paths", []))
        self.status_var.set(f"保存全部完成：已写入 {n_files} 个文件至 {target_root}")
        msg_lines = [
            f"已成功保存 {n_files} 个文件到：",
            str(target_root),
        ]
        if res.get("merged_person"):
            msg_lines.append("（已完成角色与地图对 Person.bin 的三路合并并同步双方会话）")
        warns = res.get("warnings") or []
        if warns:
            msg_lines.append("\n注意事项：")
            msg_lines.extend(f"• {w}" for w in warns[:6])
        messagebox.showinfo("保存全部完成", "\n".join(msg_lines), parent=self)
        return True

    def _on_export_unified_romfs(self, target_dir: Path | None = None) -> bool:
        bundle = self._build_global_session_bundle()
        is_g0, g0_reason = mgs.detect_g0_unsupported(bundle)
        if is_g0:
            messagebox.showinfo("暂不支持 G0 模式", g0_reason, parent=self)
            return False

        draft_pages, undetectable_pages = self._check_unapplied_drafts()
        if draft_pages:
            messagebox.showwarning(
                "存在未应用草稿",
                f"检测到以下页面存在未应用的表单草稿：{'、'.join(draft_pages)}\n\n"
                "已停止导出并保留当前输入，请先在对应页面应用或放弃草稿后再试。",
                parent=self,
            )
            return False

        masked_bins = mrr.find_export_masked_duplicate_bins(bundle)
        if masked_bins:
            messagebox.showerror(
                "统一导出已阻断",
                "检测到以下文件包含与原版同名的重复分组，继续统一导出会导致其被误判为「已恢复原版」而静默遗漏：\n\n"
                + "\n".join(f"• {p}" for p in masked_bins)
                + "\n\n已中止统一导出以防数据丢失。可使用「保存全部」保留当前 Mod，或先消除与原版同名的重复分组后再导出。",
                parent=self,
            )
            return False

        try:
            summary = mgs.preview_global_changes(bundle)
        except Exception as exc:
            messagebox.showerror("统一导出失败", str(exc), parent=self)
            return False
        if not summary.has_changes:
            messagebox.showinfo(
                "无改动",
                "当前没有已应用的未保存改动。\n（若刚在表单中修改了内容，请先点击对应页面的「应用」按钮。）",
                parent=self,
            )
            return False

        if target_dir is None:
            picked = filedialog.askdirectory(
                title="选择空的统一导出目录（将在其下生成一层 romfs/）",
                initialdir=str(HERE),
                parent=self,
            )
            if not picked:
                return False
            selected_dir = Path(picked)
        else:
            selected_dir = Path(target_dir)

        try:
            _raw_dir, out_romfs, _deliver_in_place = mgs.validate_export_target_dir(bundle, selected_dir)
        except Exception as exc:
            messagebox.showerror("导出目录无效", str(exc), parent=self)
            return False

        if not self._confirm_global_action(
            action_title="统一导出 RomFS",
            target_path=out_romfs,
            summary=summary,
            undetectable_pages=undetectable_pages,
            is_export=True,
        ):
            return False

        try:
            res = mgs.export_unified_romfs(bundle, selected_dir)
        except Exception as exc:
            messagebox.showerror("统一导出失败", str(exc), parent=self)
            return False

        n_written = len(res.get("rel_paths", []))
        n_copied = int(res.get("copied_base_files", 0))
        n_reverted = len(res.get("reverted_paths", []))
        self.status_var.set(f"统一导出完成：{res['target']}（变更 {n_written} 个，保留底稿 {n_copied} 个）")
        msg_lines = [
            f"已成功导出到：{res['target']}",
            f"写入变更文件：{n_written} 个",
        ]
        if n_reverted:
            msg_lines.append(f"恢复原版移除：{n_reverted} 个")
        if n_copied:
            msg_lines.append(f"保留当前 Mod 底稿文件：{n_copied} 个")
        msg_lines.append("（原会话、源 Mod 与未保存标记均保持不变）")
        warns = res.get("warnings") or []
        if warns:
            msg_lines.append("\n注意事项：")
            msg_lines.extend(f"• {w}" for w in warns[:6])
        messagebox.showinfo("统一导出完成", "\n".join(msg_lines), parent=self)
        return True

    def _on_close(self) -> None:
        if self._merge_frame is not None and self._merge_frame.is_exporting():
            if not messagebox.askyesno(
                "合并导出进行中",
                "后台正在导出合并 RomFS，现在退出将尝试在最终交付前中止导出。\n确认退出吗？",
                parent=self,
            ):
                return
        if not self._confirm_discard_unsaved("退出程序"):
            return
        self.destroy()

    def _stage_editor_sessions(
        self,
        van_gd: Path,
        mod_gd: Path | None,
    ) -> dict[str, Any]:
        van_root = van_gd.parent if van_gd.name == "GameData" else van_gd
        mod_root = mp.resolve_mod_data_root(mod_gd) if mod_gd else None
        staged: dict[str, Any] = {}
        need_iss = (
            self._item_editor is not None
            or self._skill_editor is not None
            or self._job_editor is not None
            or self._person_editor is not None
        )
        if need_iss:
            iss = ic.ItemConfigSession(van_root, mod_root)
            iss._live_companion_bins_provider = self._live_companion_bins
            staged["iss"] = iss
        if self._job_editor is not None:
            staged["job"] = jc.JobConfigSession(
                van_root,
                mod_root,
                item_skill_session=staged["iss"],
            )
        if self._map_editor is not None:
            msess = mc.MapConfigSession(van_root, mod_root, job_session=staged.get("job"))
            # Eagerly parse BattleField.bin during staging so set_session() cannot fail mid-switch
            msess.stages()
            staged["map"] = msess
        if self._person_editor is not None:
            staged["person"] = pc.PersonConfigSession(
                van_root,
                mod_root,
                item_skill_session=staged["iss"],
                job_session=staged.get("job"),
            )
            if "job" in staged:
                staged["job"].attach_companions(person_session=staged["person"])
        return staged

    def _commit_editor_sessions(self, staged: dict[str, Any]) -> None:
        prev_iss = self._shared_item_skill_session
        prev_lazy = (self._lazy_job_session, self._lazy_person_session, self._lazy_map_session)
        prev_map = self._map_editor.session if self._map_editor is not None else None
        prev_job = self._job_editor.session if self._job_editor is not None else None
        prev_person = self._person_editor.session if self._person_editor is not None else None
        try:
            self._lazy_job_session = None
            self._lazy_person_session = None
            self._lazy_map_session = None
            if "iss" in staged:
                self._shared_item_skill_session = staged["iss"]
                if self._item_editor is not None:
                    self._item_editor.set_session(staged["iss"])
                if self._skill_editor is not None:
                    self._skill_editor.set_session(staged["iss"])
            else:
                self._shared_item_skill_session = None
            if "map" in staged and self._map_editor is not None:
                self._map_editor.set_session(staged["map"])
            if "job" in staged and self._job_editor is not None:
                self._job_editor.set_session(staged["job"])
            if "person" in staged and self._person_editor is not None:
                self._person_editor.set_session(staged["person"])
        except Exception:
            self._shared_item_skill_session = prev_iss
            self._lazy_job_session, self._lazy_person_session, self._lazy_map_session = prev_lazy
            if prev_iss is not None:
                if self._item_editor is not None and self._item_editor.session is not prev_iss:
                    try:
                        self._item_editor.set_session(prev_iss)
                    except Exception:
                        pass
                if self._skill_editor is not None and self._skill_editor.session is not prev_iss:
                    try:
                        self._skill_editor.set_session(prev_iss)
                    except Exception:
                        pass
            if self._map_editor is not None and prev_map is not None and self._map_editor.session is not prev_map:
                try:
                    self._map_editor.set_session(prev_map)
                except Exception:
                    pass
            if self._job_editor is not None and prev_job is not None and self._job_editor.session is not prev_job:
                try:
                    self._job_editor.set_session(prev_job)
                except Exception:
                    pass
            if self._person_editor is not None and prev_person is not None and self._person_editor.session is not prev_person:
                try:
                    self._person_editor.set_session(prev_person)
                except Exception:
                    pass
            raise

    def set_vanilla_dir(self, path: Path) -> bool:
        if self._merge_frame is not None and self._merge_frame.is_exporting():
            messagebox.showwarning(
                "合并导出进行中",
                "「Mod 合并」正在后台导出 RomFS，请等待导出完成后再切换原版基线。",
                parent=self,
            )
            return False
        editors = tuple(
            e
            for e, active in (
                ("map_edit", self._map_editor is not None or self._active_map_session() is not None),
                ("item_edit", self._item_editor is not None or self._shared_item_skill_session is not None),
                ("skill_edit", self._skill_editor is not None or self._shared_item_skill_session is not None),
                ("job_edit", self._job_editor is not None or self._active_job_session() is not None),
                ("person_edit", self._person_editor is not None or self._active_person_session() is not None),
            )
            if active
        )
        if editors and not self._confirm_discard_unsaved("切换基线目录", editors=editors):
            return False
        raw_van = Path(path)
        new_van_gd = mp._find_vanilla_gamedata(raw_van)
        staged = self._stage_editor_sessions(new_van_gd, self.mod_dir)
        self._commit_editor_sessions(staged)
        self.set_impact_mute(False)
        self._vanilla_raw_dir = raw_van
        self.vanilla_dir = new_van_gd
        self.van_lbl.configure(text=f"基线: {_short_path(self.vanilla_dir, 26)}")
        self._bin_cache.clear()
        self._bin_cache_sig.clear()
        self._diff_cache.clear()
        self._sync_global_action_buttons()
        self._sync_ref_roots_and_assets()
        if self._merge_frame is not None:
            self._merge_frame.set_vanilla_dir(self._vanilla_raw_dir)
        if self._mode.get() == "diff":
            self._reload()
        if self._mode.get() not in ("map_edit", "item_edit", "skill_edit", "job_edit", "person_edit", "merge", "ref_query"):
            self._reload()
        return True

    def set_mod_dir(self, path: Path) -> bool:
        if self._merge_frame is not None and self._merge_frame.is_exporting():
            messagebox.showinfo(
                "提示",
                "Mod 合并正在导出，请等待完成后再切换 Mod 目录。",
                parent=self,
            )
            return False
        editors = tuple(
            e
            for e, active in (
                ("map_edit", self._map_editor is not None or self._active_map_session() is not None),
                ("item_edit", self._item_editor is not None or self._shared_item_skill_session is not None),
                ("skill_edit", self._skill_editor is not None or self._shared_item_skill_session is not None),
                ("job_edit", self._job_editor is not None or self._active_job_session() is not None),
                ("person_edit", self._person_editor is not None or self._active_person_session() is not None),
            )
            if active
        )
        if editors and not self._confirm_discard_unsaved("切换 Mod 目录", editors=editors):
            return False
        new_mod_dir = mp.resolve_mod_gamedata_dir(path)
        staged = self._stage_editor_sessions(self.vanilla_dir, new_mod_dir)
        self._commit_editor_sessions(staged)
        self.set_impact_mute(False)
        self.mod_dir = new_mod_dir
        self.mod_lbl.configure(text=f"Mod: {_short_path(self.mod_dir, 26)}")
        self._bin_cache.clear()
        self._bin_cache_sig.clear()
        self._diff_cache.clear()
        self._sync_global_action_buttons()
        self._sync_ref_roots_and_assets()
        if self._merge_frame is not None:
            self._merge_frame.set_active_mod_dir(self.mod_dir)
        if self._mode.get() == "diff":
            self._reload()
        if self._mode.get() not in ("map_edit", "item_edit", "skill_edit", "job_edit", "person_edit", "merge", "ref_query"):
            self._mode.set("diff")
            self._reload()
        return True

    def set_romfs_dir(self, path: Path | None) -> bool:
        if self._merge_frame is not None and self._merge_frame.is_exporting():
            messagebox.showinfo(
                "提示",
                "Mod 合并正在导出，请等待完成后再切换游戏素材目录 (RomFS)。",
                parent=self,
            )
            # Roll back any sub-editor that updated its own resolver prior to calling on_romfs_change
            for ed in (
                self._person_editor,
                self._item_editor,
                self._skill_editor,
                self._job_editor,
            ):
                if ed is not None:
                    ed.set_romfs_dir(self._romfs_dir, notify_parent=False)
            return False
        self._romfs_dir = path if (path and path.is_dir()) else None
        save_ui_settings(
            self._theme_key.get(),
            self._font_key.get(),
            romfs_dir=str(self._romfs_dir) if self._romfs_dir else "",
        )
        if self._person_editor is not None:
            self._person_editor.set_romfs_dir(self._romfs_dir, notify_parent=False)
        if self._item_editor is not None:
            self._item_editor.set_romfs_dir(self._romfs_dir, notify_parent=False)
        if self._skill_editor is not None:
            self._skill_editor.set_romfs_dir(self._romfs_dir, notify_parent=False)
        if self._job_editor is not None:
            self._job_editor.set_romfs_dir(self._romfs_dir, notify_parent=False)
        if self._merge_frame is not None:
            self._merge_frame.set_romfs_dir(self._romfs_dir)
        if self._ref_asset_resolver is not None:
            self._ref_asset_resolver.set_roots(
                vanilla_root=self._vanilla_raw_dir,
                mod_root=mp.resolve_mod_data_root(self.mod_dir) if self.mod_dir else None,
                romfs_root=self._romfs_dir,
            )
            if self._ref_query_frame is not None:
                self._ref_query_frame.set_asset_resolver(self._ref_asset_resolver)
            if self._ref_window is not None:
                self._ref_window.browser.set_asset_resolver(self._ref_asset_resolver)
        return True

    def _pick_vanilla(self) -> None:
        picked = filedialog.askdirectory(title="选择原版目录（或 GameData 目录）", initialdir=str(HERE))
        if picked:
            try:
                self.set_vanilla_dir(Path(picked))
            except Exception as exc:
                messagebox.showerror("切换基线目录失败", str(exc), parent=self)

    def _pick_mod(self) -> None:
        picked = filedialog.askdirectory(title="选择 Mod 目录（支持 romfs / g0-data / GameData）", initialdir=str(HERE))
        if picked:
            try:
                self.set_mod_dir(Path(picked))
            except Exception as exc:
                messagebox.showerror("切换 Mod 目录失败", str(exc), parent=self)

    def _on_mode_change(self) -> None:
        mode = self._mode.get()
        if mode == "diff" and not self.mod_dir:
            messagebox.showinfo("提示", "请先选择一个 Mod 的 GameData 目录。")
            self._mode.set("browse")
            mode = "browse"
        def _hide_all_editors() -> None:
            self._paned.pack_forget()
            for ed in (
                self._map_editor,
                self._item_editor,
                self._skill_editor,
                self._job_editor,
                self._person_editor,
            ):
                if ed is not None:
                    ed.pack_forget()
            if self._merge_frame is not None:
                self._merge_frame.on_hidden()
                self._merge_frame.pack_forget()
            if self._ref_query_frame is not None:
                self._ref_query_frame.pack_forget()

        if mode == "ref_query":
            _hide_all_editors()
            if self._ref_query_frame is None:
                self._ref_query_frame = GlobalRefBrowserFrame(
                    self._body,
                    self.palette,
                    on_jump_target=self.open_reference_target,
                    on_request_refresh=lambda force=True: self.request_ref_index_build(force_full=force),
                    on_popout=lambda st: self.open_global_ref_query(popout=True, initial_state=st),
                    on_batch_replace=self.open_batch_replace_dialog,
                    asset_resolver=self._get_ref_asset_resolver(),
                    status_cb=self.status_var.set,
                )
            self._ref_query_frame.pack(fill="both", expand=True)
            mgr = self.get_ref_index_manager()
            if mgr.snapshot is not None:
                self._ref_query_frame.apply_snapshot(mgr.snapshot)
                self.request_ref_index_build(force_full=False)
            elif not self._ref_building:
                self._ref_query_frame.set_building(True, "正在后台构建全局引用索引…")
                self.request_ref_index_build(force_full=False)
            self._sync_nav_state()
            return

        if mode == "merge":
            _hide_all_editors()
            if self._merge_frame is None:
                self._merge_frame = ModMergeFrame(
                    self._body,
                    self.palette,
                    self.status_var.set,
                    vanilla_dir=self._vanilla_raw_dir,
                    active_mod_dir=self.mod_dir,
                    romfs_dir=self._romfs_dir,
                    get_unsaved_parts=self._unsaved_editor_parts,
                )
            self._merge_frame.pack(fill="both", expand=True)
            self._merge_frame.on_shown()
            self._sync_nav_state()
            return

        if mode == "map_edit":
            _hide_all_editors()
            if self._map_editor is None:
                self._map_editor = MapConfigEditorFrame(
                    self._body,
                    self.palette,
                    self.status_var.set,
                    on_open_global_ref=self.open_global_ref_query,
                    on_data_changed=self.notify_editor_data_changed,
                )
                self._map_editor.impact_guard_host = self
                self._map_editor.shared_banner = SharedTemplateBanner(self._map_editor, self._map_editor)
                self._map_editor.shared_banner.pack(fill="x", before=self._map_editor.pack_slaves()[0])
                self._map_editor.pack(fill="both", expand=True)
                self._load_map_editor()
            else:
                self._map_editor.pack(fill="both", expand=True)
            self._sync_nav_state()
            return
        if mode == "item_edit":
            _hide_all_editors()
            if self._item_editor is None:
                self._item_editor = ItemConfigEditorFrame(
                    self._body,
                    self.palette,
                    self.status_var.set,
                    on_open_skill=self._open_skill_in_editor,
                    on_session_saved=self._sync_item_skill_views,
                    romfs_dir=self._romfs_dir,
                    on_romfs_change=self.set_romfs_dir,
                    on_open_global_ref=self.open_global_ref_query,
                    on_jump_ref=self.open_reference_target,
                    ref_index_provider=self._ensure_ref_snapshot_for_inline,
                    on_data_changed=self.notify_editor_data_changed,
                )
                self._item_editor.impact_guard_host = self
                self._item_editor.shared_banner = SharedTemplateBanner(self._item_editor, self._item_editor)
                self._item_editor.shared_banner.pack(fill="x", before=self._item_editor.pack_slaves()[0])
                self._item_editor.pack(fill="both", expand=True)
                self._load_item_editor()
            else:
                self._item_editor.refresh_all_views()
                self._item_editor.pack(fill="both", expand=True)
            self._sync_nav_state()
            return
        if mode == "skill_edit":
            _hide_all_editors()
            if self._skill_editor is None:
                self._skill_editor = SkillConfigEditorFrame(
                    self._body,
                    self.palette,
                    self.status_var.set,
                    on_session_saved=self._sync_item_skill_views,
                    romfs_dir=self._romfs_dir,
                    on_romfs_change=self.set_romfs_dir,
                    on_open_global_ref=self.open_global_ref_query,
                    on_jump_ref=self.open_reference_target,
                    ref_index_provider=self._ensure_ref_snapshot_for_inline,
                    on_data_changed=self.notify_editor_data_changed,
                )
                self._skill_editor.impact_guard_host = self
                self._skill_editor.shared_banner = SharedTemplateBanner(self._skill_editor, self._skill_editor)
                self._skill_editor.shared_banner.pack(fill="x", before=self._skill_editor.pack_slaves()[0])
                self._skill_editor.pack(fill="both", expand=True)
                self._load_skill_editor()
            else:
                self._skill_editor.refresh_all_views()
                self._skill_editor.pack(fill="both", expand=True)
            self._sync_nav_state()
            return
        if mode == "job_edit":
            _hide_all_editors()
            if self._job_editor is None:
                self._job_editor = JobConfigEditorFrame(
                    self._body,
                    self.palette,
                    self.status_var.set,
                    on_open_skill=self._open_skill_in_editor,
                    on_open_item=self._open_item_in_editor,
                    on_open_person=self._open_person_in_editor,
                    on_job_changed=self._sync_job_views,
                    romfs_dir=self._romfs_dir,
                    on_romfs_change=self.set_romfs_dir,
                    on_open_global_ref=self.open_global_ref_query,
                    on_jump_ref=self.open_reference_target,
                )
                self._job_editor.impact_guard_host = self
                self._job_editor.shared_banner = SharedTemplateBanner(self._job_editor, self._job_editor)
                self._job_editor.shared_banner.pack(fill="x", before=self._job_editor.pack_slaves()[0])
                self._job_editor.pack(fill="both", expand=True)
                self._load_job_editor()
            else:
                self._job_editor.refresh_all_views()
                self._job_editor.pack(fill="both", expand=True)
            self._sync_nav_state()
            return
        if mode == "person_edit":
            _hide_all_editors()
            if self._person_editor is None:
                self._person_editor = PersonConfigEditorFrame(
                    self._body,
                    self.palette,
                    self.status_var.set,
                    romfs_dir=self._romfs_dir,
                    on_romfs_change=self.set_romfs_dir,
                    on_open_global_ref=self.open_global_ref_query,
                    on_data_changed=self.notify_editor_data_changed,
                )
                self._person_editor.impact_guard_host = self
                self._person_editor.shared_banner = SharedTemplateBanner(self._person_editor, self._person_editor)
                self._person_editor.shared_banner.pack(fill="x", before=self._person_editor.pack_slaves()[0])
                self._person_editor.pack(fill="both", expand=True)
                self._load_person_editor()
            else:
                self._person_editor.refresh_all_views()
                self._person_editor.pack(fill="both", expand=True)
            self._sync_nav_state()
            return
        _hide_all_editors()
        self._paned.pack(fill="both", expand=True)
        self._sync_nav_state()
        self._refresh_file_tree()

    def _live_companion_bins(self) -> tuple[dict[str, list[gb.BinFile]], Any]:
        bins_by_rel: dict[str, list[gb.BinFile]] = {}
        revs: list[Any] = []
        ps = self._active_person_session()
        if ps is not None:
            for rel, slot in (("Person.bin", "person"), ("Growth.bin", "growth"), ("Costume.bin", "costume")):
                bf = ps.cur_bins.get(slot)
                if bf is not None:
                    bins_by_rel.setdefault(rel, []).append(bf)
            revs.append(("person", id(ps), int(getattr(ps, "_session_rev", 0)), int(getattr(ps, "_edit_seq", 0))))
        js = self._active_job_session()
        if js is not None:
            bins_by_rel.setdefault("Job.bin", []).append(js.cur_job)
            revs.append(("job", id(js), int(getattr(js, "_session_rev", 0)), int(getattr(js, "_edit_seq", 0))))
        ms = self._active_map_session()
        if ms is not None:
            for rel in ("Person.bin", "Growth.bin", "Costume.bin"):
                bf = ms._cur_bins.get(rel)
                if bf is not None:
                    bins_by_rel.setdefault(rel, []).append(bf)
            revs.append(("map", id(ms), int(getattr(ms, "_edit_seq", 0))))
        if not revs:
            return {}, -1
        return bins_by_rel, tuple(revs)

    def _ensure_shared_item_skill_session(self) -> ic.ItemConfigSession:
        if self._shared_item_skill_session is None:
            van_root = self.vanilla_dir.parent if self.vanilla_dir.name == "GameData" else self.vanilla_dir
            mod_root = mp.resolve_mod_data_root(self.mod_dir) if self.mod_dir else None
            iss = ic.ItemConfigSession(van_root, mod_root)
            iss._live_companion_bins_provider = self._live_companion_bins
            self._shared_item_skill_session = iss
        return self._shared_item_skill_session

    def _sync_item_skill_views(self) -> None:
        if self._item_editor is not None and self._item_editor.session is not None:
            self._item_editor.refresh_all_views()
        if self._skill_editor is not None and self._skill_editor.session is not None:
            self._skill_editor.refresh_all_views()
        if self._job_editor is not None and self._job_editor.session is not None:
            self._job_editor.refresh_all_views()
        if self._person_editor is not None and self._person_editor.session is not None:
            self._person_editor.refresh_item_skill_references()
        self._notify_ref_index_changed(full=False)

    def _sync_job_views(self) -> None:
        if self._person_editor is not None and self._person_editor.session is not None:
            self._person_editor.refresh_job_references()
        if self._map_editor is not None and self._map_editor.session is not None:
            self._map_editor.refresh_job_references()
        self._notify_ref_index_changed(full=False)

    # ------------------------------------------------------------------ global ref query & jump routing
    def set_impact_mute(self, muted):
        self._mute_normal_impact_preview = muted
        if muted:
            self.restore_impact_btn.pack(side="right")
        else:
            self.restore_impact_btn.pack_forget()

    def ensure_fresh_guard_snapshot(self, *, expected=None):
        mgr = self.get_ref_index_manager()
        mgr.set_roots(self._vanilla_raw_dir, self.mod_dir)
        if expected is None and (self._ref_building or self._ref_dirty_pending or self._ref_debounce_after_id):
            mgr.cancel_active_build()
            self._reset_ref_runtime_state(clear_views=False)
            self._set_ref_building_ui(False, "")
            if mgr.snapshot:
                mgr.snapshot.guard_version = None
        previous = mgr.snapshot
        snap = mod_ref_guard.ensure_fresh_guard_snapshot(mgr, expected=expected)
        if snap is not previous:
            self._broadcast_ref_snapshot(snap)
        return snap

    def _current_sessions_snapshot(self) -> mri.LoadedSessionsSnapshot:
        return mri.LoadedSessionsSnapshot(
            item_skill_session=self._shared_item_skill_session,
            job_session=self._active_job_session(),
            person_session=self._active_person_session(),
            map_session=self._active_map_session(),
        )

    def get_ref_index_manager(self) -> mri.GlobalRefIndexManager:
        if self._ref_index_mgr is None:
            self._ref_index_mgr = mri.GlobalRefIndexManager(
                self._vanilla_raw_dir,
                self.mod_dir,
                session_provider=self._current_sessions_snapshot,
            )
        return self._ref_index_mgr

    def _get_ref_asset_resolver(self) -> ga.GameAssetResolver:
        if self._ref_asset_resolver is None:
            self._ref_asset_resolver = ga.GameAssetResolver(
                vanilla_root=self._vanilla_raw_dir,
                mod_root=mp.resolve_mod_data_root(self.mod_dir) if self.mod_dir else None,
                romfs_root=self._romfs_dir,
            )
        return self._ref_asset_resolver

    def _reset_ref_runtime_state(self, *, clear_views: bool = True) -> None:
        self._cancel_after_id("_ref_debounce_after_id")
        self._cancel_after_id("_ref_build_after_id")
        self._ref_building = False
        self._ref_dirty_pending = False
        if self._ref_index_mgr is not None:
            self._ref_active_gen = self._ref_index_mgr.build_generation
        else:
            self._ref_active_gen = 0
        while True:
            try:
                self._ref_worker_queue.get_nowait()
            except queue.Empty:
                break
        if clear_views:
            if self._ref_query_frame is not None:
                try:
                    if self._ref_query_frame.winfo_exists():
                        self._ref_query_frame.clear_snapshot()
                except tk.TclError:
                    pass
            if self._ref_window is not None:
                try:
                    if self._ref_window.winfo_exists():
                        self._ref_window.browser.clear_snapshot()
                except tk.TclError:
                    pass
            for ed in (self._item_editor, self._skill_editor):
                if ed is not None and callable(getattr(ed, "on_global_ref_snapshot", None)):
                    try:
                        ed.on_global_ref_snapshot(None)
                    except tk.TclError:
                        pass

    def _sync_ref_roots_and_assets(self) -> None:
        if self._ref_asset_resolver is not None:
            self._ref_asset_resolver.set_roots(
                vanilla_root=self._vanilla_raw_dir,
                mod_root=mp.resolve_mod_data_root(self.mod_dir) if self.mod_dir else None,
                romfs_root=self._romfs_dir,
            )
        if self._ref_index_mgr is not None:
            changed = self._ref_index_mgr.set_roots(self._vanilla_raw_dir, self.mod_dir)
            if changed or self._ref_index_mgr.snapshot is None:
                self._reset_ref_runtime_state(clear_views=bool(changed))
            need_rebuild = (
                self._mode.get() == "ref_query"
                or (self._ref_window is not None and self._ref_window.winfo_exists())
                or (self._item_editor is not None and self._item_editor.session is not None)
                or any(ed is not None for ed in (self._skill_editor, self._job_editor, self._person_editor, self._map_editor))
            )
            if need_rebuild:
                self.request_ref_index_build(force_full=True)

    def notify_editor_data_changed(self) -> None:
        """Schedule a debounced incremental ref-index refresh after any editor mutation."""
        if self._ref_index_mgr is None:
            return
        if self._ref_building:
            self._ref_dirty_pending = True
            return
        if self._ref_index_mgr.snapshot is None:
            return
        self._cancel_after_id("_ref_debounce_after_id")
        try:
            if self.winfo_exists():
                self._ref_debounce_after_id = self.after(120, self._run_debounced_ref_refresh)
        except tk.TclError:
            pass

    def _run_debounced_ref_refresh(self) -> None:
        self._ref_debounce_after_id = None
        if self._ref_index_mgr is None or self._ref_index_mgr.snapshot is None:
            return
        if self._ref_building:
            self._ref_dirty_pending = True
            return
        self.request_ref_index_build(force_full=False)

    def _notify_ref_index_changed(self, *, full: bool = False) -> None:
        if self._ref_index_mgr is None:
            return
        if self._ref_building:
            self._ref_dirty_pending = True
            return
        if self._ref_index_mgr.snapshot is not None:
            if full:
                self._cancel_after_id("_ref_debounce_after_id")
                self._ref_dirty_pending = False
                self.request_ref_index_build(force_full=True)
            else:
                self.notify_editor_data_changed()

    def _ensure_ref_snapshot_for_inline(self) -> mri.GlobalRefSnapshot | None:
        mgr = self.get_ref_index_manager()
        if mgr.snapshot is not None:
            if (self._ref_dirty_pending or self._ref_debounce_after_id is not None) and not self._ref_building:
                self._cancel_after_id("_ref_debounce_after_id")
                self._ref_dirty_pending = False
                self.request_ref_index_build(force_full=False)
            return mgr.snapshot
        if not self._ref_building:
            self.request_ref_index_build(force_full=False)
        return None

    def _set_ref_building_ui(self, active: bool, text: str = "") -> None:
        if self._ref_query_frame is not None:
            self._ref_query_frame.set_building(active, text)
        if self._ref_window is not None:
            try:
                if self._ref_window.winfo_exists():
                    self._ref_window.browser.set_building(active, text)
            except tk.TclError:
                pass

    def _broadcast_ref_snapshot(self, snap: mri.GlobalRefSnapshot) -> None:
        if self._ref_query_frame is not None:
            try:
                if self._ref_query_frame.winfo_exists():
                    self._ref_query_frame.apply_snapshot(snap)
            except tk.TclError:
                pass
        if self._ref_window is not None:
            try:
                if self._ref_window.winfo_exists():
                    self._ref_window.browser.apply_snapshot(snap)
            except tk.TclError:
                pass
        for ed in (self._item_editor, self._skill_editor):
            if ed is not None and callable(getattr(ed, "on_global_ref_snapshot", None)):
                try:
                    ed.on_global_ref_snapshot(snap)
                except tk.TclError:
                    pass
        for editor in (self._map_editor, self._item_editor, self._skill_editor, self._job_editor, self._person_editor):
            if editor and hasattr(editor, "shared_banner"):
                editor.shared_banner.refresh(snap, editor.shared_banner.owner)
        for cb in list(self._ref_listeners):
            try:
                cb(snap)
            except Exception:
                pass

    def request_ref_index_build(self, *, force_full: bool = False) -> int:
        mgr = self.get_ref_index_manager()
        self._ref_building = True
        self._set_ref_building_ui(True, "正在后台构建全局引用索引…")

        def _on_progress(done: int, total: int, rel: str, gen: int) -> None:
            # Pure queue push — never call Tk methods from background threads
            self._ref_worker_queue.put(("progress", (gen, done, total, rel)))

        def _on_done(snap: mri.GlobalRefSnapshot | None, gen: int, err: BaseException | None) -> None:
            # Pure queue push — never call Tk methods from background threads
            self._ref_worker_queue.put(("done", (gen, snap, err)))

        gen = mgr.start_async_build(_on_done, _on_progress, force_full=force_full)
        self._ref_active_gen = gen
        self._cancel_after_id("_ref_build_after_id")
        self._ref_build_after_id = self.after(40, self._poll_ref_worker)
        return gen

    def _poll_ref_worker(self) -> None:
        self._ref_build_after_id = None
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return
        mgr_gen = self._ref_index_mgr.build_generation if self._ref_index_mgr is not None else -1
        last_prog: tuple[int, int, str] | None = None
        while True:
            try:
                kind, payload = self._ref_worker_queue.get_nowait()
            except queue.Empty:
                break
            if kind == "progress":
                gen, done, total, rel = payload
                if gen == self._ref_active_gen and gen == mgr_gen:
                    last_prog = (done, total, rel)
            elif kind == "done":
                gen, snap, err = payload
                if gen != self._ref_active_gen or gen != mgr_gen:
                    continue
                if snap is not None and snap.generation != mgr_gen:
                    continue
                self._ref_building = False
                if err is not None:
                    self._set_ref_building_ui(False, f"索引构建失败: {err}")
                    self.status_var.set(f"全局引用索引构建失败：{err}")
                    return
                if snap is None:
                    continue
                self._set_ref_building_ui(False, "")
                self._broadcast_ref_snapshot(snap)
                st = snap.stats
                self.status_var.set(
                    f"全局引用索引就绪（{st.build_mode}）：{st.entity_count} 实体 · {st.parsed_bin_count} .bin · 跳过 {st.skipped_count}"
                )
        if self._ref_building:
            if last_prog is not None:
                done, total, rel = last_prog
                self._set_ref_building_ui(True, f"正在扫描 ({done}/{total}): {rel}")
            self._ref_build_after_id = self.after(40, self._poll_ref_worker)
        elif self._ref_dirty_pending:
            self._ref_dirty_pending = False
            self.request_ref_index_build(force_full=False)

    def open_global_ref_query(
        self,
        entity_id: str | None = None,
        *,
        popout: bool = False,
        initial_state: dict[str, Any] | None = None,
    ) -> None:
        if popout:
            if self._ref_window is not None:
                try:
                    if self._ref_window.winfo_exists():
                        self._ref_window.deiconify()
                        self._ref_window.lift()
                        self._ref_window.focus_force()
                        if entity_id:
                            self._ref_window.browser.focus_entity(entity_id)
                        return
                except tk.TclError:
                    self._ref_window = None
            state = initial_state
            if state is None and self._ref_query_frame is not None:
                state = self._ref_query_frame.export_state()
            def _on_win_close() -> None:
                self._ref_window = None
            self._ref_window = GlobalRefWindow(
                self,
                self.palette,
                on_jump_target=self.open_reference_target,
                on_request_refresh=lambda force=True: self.request_ref_index_build(force_full=force),
                on_close=_on_win_close,
                on_batch_replace=self.open_batch_replace_dialog,
                asset_resolver=self._get_ref_asset_resolver(),
                initial_state=state,
            )
            mgr = self.get_ref_index_manager()
            if mgr.snapshot is not None:
                self._ref_window.browser.apply_snapshot(mgr.snapshot)
            elif not self._ref_building:
                self._ref_window.browser.set_building(True, "正在后台构建全局引用索引…")
                self.request_ref_index_build(force_full=False)
            if entity_id:
                self._ref_window.browser.focus_entity(entity_id)
            return

        self._mode.set("ref_query")
        self._on_mode_change()
        if self._ref_query_frame is not None and entity_id:
            self._ref_query_frame.focus_entity(entity_id)

    def _can_fallback_to_browse(self, target: mri.RefJumpTarget) -> bool:
        return bool(target.file_rel)

    def _fallback_browse_from_target(self, target: mri.RefJumpTarget) -> bool:
        if not self._can_fallback_to_browse(target):
            return False
        return self.open_in_browser(
            target.file_rel,
            table_name=target.table or None,
            group_name=target.group or None,
            row_key=target.row_key or None,
            row_idx=target.row_idx,
            field_name=target.field or None,
        )

    def open_reference_target(self, target: mri.RefJumpTarget) -> bool:
        """Unified router for jumping to any editor subview/row or read-only `browse` location."""
        mode = target.mode
        sub = target.subview
        snap = self._ref_index_mgr.snapshot if self._ref_index_mgr is not None else None
        if mode == "item_edit":
            if sub == "legion" and self._item_editor is None and snap is not None:
                lid = target.entity_id or target.row_key
                target_iid = lid if lid.startswith("IID_G0_Legion_") else f"IID_G0_Legion_{lid}"
                if target_iid not in snap.entities:
                    return self._fallback_browse_from_target(target)
            self._mode.set("item_edit")
            self._on_mode_change()
            ed = self._item_editor
            if ed is None:
                return False
            if sub == "shop":
                return ed.select_shop_row(target.group, target.row_idx if target.row_idx is not None else 0)
            if sub == "lottery":
                return ed.select_lottery_row(target.group, target.row_idx if target.row_idx is not None else 0)
            if sub == "legion":
                lid = target.entity_id or target.row_key
                if not ed.has_linked_legion_item(lid):
                    return self._fallback_browse_from_target(target)
                return ed.select_legion_by_id(lid)
            iid = target.entity_id or target.row_key
            return ed.select_item_by_id(iid)

        if mode == "skill_edit":
            self._mode.set("skill_edit")
            self._on_mode_change()
            ed = self._skill_editor
            if ed is None:
                return False
            if sub == "range":
                if not ed.select_range_group(target.group):
                    return False
                return True
            if sub == "blessing":
                return ed.select_blessing_by_id(target.entity_id or target.row_key)
            return ed.select_skill_by_id(target.entity_id or target.row_key)

        if mode == "job_edit":
            self._mode.set("job_edit")
            self._on_mode_change()
            ed = self._job_editor
            if ed is None:
                return False
            if sub == "ride" or target.table == "乗り物":
                return ed.select_ride_by_id(target.entity_id or target.row_key)
            if sub == "support" or target.table in ("支援効果", "支援テーブル"):
                return ed.select_support_group(target.group or target.entity_id or target.row_key)
            return ed.select_job_by_id(target.entity_id or target.row_key)

        if mode == "person_edit":
            if (sub == "growth" or target.table == "成長リスト") and self._person_editor is None and snap is not None:
                glid = target.group or target.entity_id or target.row_key
                if glid not in snap.glid_to_pid:
                    return self._fallback_browse_from_target(target)
            self._mode.set("person_edit")
            self._on_mode_change()
            ed = self._person_editor
            if ed is None:
                return False
            if sub == "learnset":
                if not snap:
                    return self._fallback_browse_from_target(target)
                key = mod_ref_guard.template_key("person_learnset", target.group)
                owners = snap.template_users.get(key, ())
                if not owners:
                    return self._fallback_browse_from_target(target)
                return ed.select_learnset(owners[0].row_key, target.group, target.row_idx)
            if sub == "growth" or target.table == "成長リスト":
                glid = target.group or target.entity_id or target.row_key
                if ed.find_person_for_growth_group(glid) is None:
                    return self._fallback_browse_from_target(target)
                return ed.select_growth_group(glid)
            return ed.select_person_by_id(target.entity_id or target.row_key)

        if mode == "map_edit":
            disp = target.dispos_name or (Path(target.file_rel).stem if target.file_rel.startswith("Dispos/") else "")
            if self._map_editor is None and snap is not None and disp not in snap.playable_dispos:
                return self._fallback_browse_from_target(target)
            self._mode.set("map_edit")
            self._on_mode_change()
            ed = self._map_editor
            if ed is None:
                return False
            if ed.find_stage_by_dispos(disp) is None:
                return self._fallback_browse_from_target(target)
            return ed.select_stage_unit(disp, target.group, target.row_idx)

        return self._fallback_browse_from_target(target)

    def _resolve_browse_bin_path(self, file_rel: str) -> tuple[Path | None, bool]:
        if self.mod_dir is not None:
            mod_p = self.mod_dir / file_rel
            if mod_p.is_file():
                return mod_p, True
        van_p = self.vanilla_dir / file_rel
        if van_p.is_file():
            return van_p, False
        return None, False

    def open_in_browser(
        self,
        file_rel: str,
        *,
        table_name: str | None = None,
        group_name: str | None = None,
        row_key: str | None = None,
        row_idx: int | None = None,
        field_name: str | None = None,
    ) -> bool:
        """Open a `.bin` file in `browse` mode (preferring active Mod version) and locate row/field."""
        rel = Path(file_rel).as_posix()
        resolved_path, is_mod = self._resolve_browse_bin_path(rel)
        if resolved_path is None:
            self.status_var.set(f"未在当前基线或 Mod 目录找到文件：{rel}")
            return False

        self._mode.set("browse")
        self._on_mode_change()
        if self.file_search.get():
            self.file_search.delete(0, "end")
        self._search_var.set("")
        self._filter_status.set("全部")
        self._refresh_file_tree()

        target_tree_iid = f"bin:{rel}"
        if self.file_tree.exists(target_tree_iid):
            self.file_tree.selection_set(target_tree_iid)
            self.file_tree.focus(target_tree_iid)
            self.file_tree.see(target_tree_iid)

        self._open_bin_file(resolved_path, file_rel=rel, is_mod_effective=is_mod, refresh_entries=False)

        # Match entry index
        want_specific_row = bool(row_key) or (row_idx is not None)
        match_idx: int | None = None
        for idx, ent in enumerate(self._current_entries):
            if table_name and ent.get("table") != table_name:
                continue
            if group_name is not None and group_name != "" and ent.get("group") != group_name:
                continue
            if row_idx is not None and ent.get("row_idx") == row_idx:
                if not row_key or ent.get("raw_key", ent.get("key")) == row_key:
                    match_idx = idx
                    break
            if row_key and (ent.get("raw_key") == row_key or ent.get("key") == row_key):
                match_idx = idx
                break
        if match_idx is None and not want_specific_row and table_name:
            for idx, ent in enumerate(self._current_entries):
                if ent.get("table") == table_name and (not group_name or ent.get("group") == group_name):
                    match_idx = idx
                    break

        self._refresh_entry_tree(ensure_entry_idx=match_idx)
        if want_specific_row and match_idx is None:
            self.status_var.set(f"已打开 {rel}，但未找到目标记录 ({table_name or ''}/{row_key or row_idx})")
            return False
        if match_idx is not None:
            eiid = f"E:{match_idx}"
            if self.entry_tree.exists(eiid):
                self.entry_tree.selection_set(eiid)
                self.entry_tree.focus(eiid)
                self.entry_tree.see(eiid)
                self._selected_entry = self._entry_by_iid.get(eiid)
                self._render_selected_entry()
                if field_name:
                    for fiid in self.field_tree.get_children():
                        if self.field_tree.item(fiid, "text") == field_name:
                            self.field_tree.selection_set(fiid)
                            self.field_tree.focus(fiid)
                            self.field_tree.see(fiid)
                            break
        return True

    def _open_skill_in_editor(self, sid: str) -> None:
        self._mode.set("skill_edit")
        self._on_mode_change()
        if self._skill_editor is not None:
            self._skill_editor.select_skill_by_id(sid)

    def _open_item_in_editor(self, iid: str) -> None:
        self._mode.set("item_edit")
        self._on_mode_change()
        if self._item_editor is not None:
            self._item_editor.select_item_by_id(iid)

    def _open_person_in_editor(self, pid: str) -> None:
        self._mode.set("person_edit")
        self._on_mode_change()
        if self._person_editor is not None:
            self._person_editor.select_person_by_id(pid)

    def _open_job_in_editor(self, jid: str) -> None:
        self._mode.set("job_edit")
        self._on_mode_change()
        if self._job_editor is not None:
            self._job_editor.select_job_by_id(jid)

    def _ensure_sessions_for_batch(self, session_keys: set[str]) -> None:
        """Lazily create only missing sessions without mutating pre-existing sessions."""
        van_root = self.vanilla_dir.parent if self.vanilla_dir.name == "GameData" else self.vanilla_dir
        mod_root = mp.resolve_mod_data_root(self.mod_dir) if self.mod_dir else None
        if ("item_skill" in session_keys or "job" in session_keys or "person" in session_keys):
            if self._shared_item_skill_session is None:
                self._ensure_shared_item_skill_session()
        if "job" in session_keys and self._active_job_session() is None:
            js = jc.JobConfigSession(
                van_root,
                mod_root,
                item_skill_session=self._shared_item_skill_session,
            )
            if self._job_editor is not None:
                self._job_editor.set_session(js)
            else:
                self._lazy_job_session = js
        if "person" in session_keys and self._active_person_session() is None:
            ps = pc.PersonConfigSession(
                van_root,
                mod_root,
                item_skill_session=self._shared_item_skill_session,
                job_session=self._active_job_session(),
            )
            if self._person_editor is not None:
                self._person_editor.set_session(ps)
            else:
                self._lazy_person_session = ps
        if "map" in session_keys and self._active_map_session() is None:
            ms = mc.MapConfigSession(
                van_root,
                mod_root,
                job_session=self._active_job_session(),
            )
            if self._map_editor is not None:
                self._map_editor.set_session(ms)
            else:
                self._lazy_map_session = ms

    def _refresh_views_after_batch_replace(self, result: mrr.BatchReplaceResult) -> None:
        if self._item_editor is not None and self._item_editor.session is not None:
            self._item_editor.refresh_all_views(force=True)
        if self._skill_editor is not None and self._skill_editor.session is not None:
            self._skill_editor.refresh_all_views(force=True)
        if self._job_editor is not None and self._job_editor.session is not None:
            self._job_editor.refresh_all_views(force=True)
        if self._person_editor is not None and self._person_editor.session is not None:
            self._person_editor.refresh_all_views(force=True)
        if self._map_editor is not None and self._map_editor.session is not None:
            self._map_editor.refresh_all_views(force=True)
        self._sync_global_action_buttons()
        self.status_var.set(
            f"批量{'替换' if result.mode == 'replace' else '解除'}完成："
            f"{result.operation_count} 项操作 / {result.affected_ref_count} 处引用 · {len(result.touched_files)} 个文件（仅内存）"
        )

    def _refresh_ref_index_after_batch_replace(self, _result: mrr.BatchReplaceResult) -> mri.GlobalRefSnapshot:
        mgr = self.get_ref_index_manager()
        mgr.set_roots(self._vanilla_raw_dir, self.mod_dir)
        snap = mgr.refresh()
        self._broadcast_ref_snapshot(snap)
        return snap

    def open_batch_replace_dialog(
        self,
        source_id: str,
        *,
        initial_mode: str = "replace",
        from_delete: bool = False,
    ) -> mrr.BatchReplaceResult | None:
        """Orchestrate G0/draft gates, preview dialog, two-phase lazy-load execute, and post refresh."""
        bundle = self._build_global_session_bundle()
        is_g0, g0_reason = mgs.detect_g0_unsupported(bundle)
        if is_g0:
            messagebox.showinfo(
                "暂不支持 G0 模式",
                f"当前为 G0 增量 Mod，已禁用跨会话批量替换/解除引用：\n{g0_reason}",
                parent=self,
            )
            return None

        draft_pages, _undetectable = self._check_unapplied_drafts()
        if draft_pages:
            messagebox.showwarning(
                "存在未应用草稿",
                f"检测到以下页面存在未应用的表单草稿：{'、'.join(draft_pages)}\n\n"
                "已阻止批量替换并保留当前输入，请先在对应页面应用或放弃草稿后再试。",
                parent=self,
            )
            return None

        try:
            snap = self.ensure_fresh_guard_snapshot()
        except Exception as exc:
            messagebox.showerror("无法打开批量替换", str(exc), parent=self)
            return None

        dlg = BatchReplaceDialog(
            self,
            self.get_ref_index_manager(),
            source_id,
            snapshot=snap,
            initial_mode=initial_mode,
            palette=self.palette,
        )
        decision = dlg.show()
        if decision.action == "jump" and decision.jump_target is not None:
            self.open_reference_target(decision.jump_target)
            return None
        if decision.action != "execute" or decision.plan is None:
            return None

        # Re-check G0 & unapplied drafts right before executing
        is_g0_now, g0_reason_now = mgs.detect_g0_unsupported(self._build_global_session_bundle())
        if is_g0_now:
            messagebox.showinfo("暂不支持 G0 模式", g0_reason_now, parent=self)
            return None
        draft_now, _ = self._check_unapplied_drafts()
        if draft_now:
            messagebox.showwarning(
                "存在未应用草稿",
                f"检测到未应用的表单草稿：{'、'.join(draft_now)}，已取消执行。",
                parent=self,
            )
            return None

        try:
            res = mrr.execute_batch_replace(
                self.get_ref_index_manager(),
                decision.plan,
                decision.selected_ids,
                session_loader=self._ensure_sessions_for_batch,
                on_refresh_ui=self._refresh_views_after_batch_replace,
                on_refresh_index=self._refresh_ref_index_after_batch_replace,
            )
        except Exception as exc:
            messagebox.showerror("批量替换失败", str(exc), parent=self)
            return None

        lines = [
            f"已完成批量{'替换' if res.mode == 'replace' else '解除'}（仅写入内存，未直接落盘）：",
            f"• 实际操作数：{res.operation_count}",
            f"• 受影响引用数：{res.affected_ref_count}",
            f"• 涉及文件：{len(res.touched_files)} 个",
            f"• 不可自动替换 / 剩余手动处理：{res.manual_count} 项",
        ]
        if res.lazy_loaded_sessions:
            lines.append(f"• 已按需懒加载会话：{', '.join(res.lazy_loaded_sessions)}")
        if from_delete and res.post_snapshot is not None:
            try:
                rem = mod_ref_guard.check_delete_dependencies(res.post_snapshot, source_id)
                lines.append(f"• 剩余托管阻断引用：{len(rem.managed_blockers)} 处")
            except Exception as exc:
                lines.append(f"• 剩余托管引用复查失败：{exc}")
        if res.readonly_scan_warnings:
            lines.append(f"\n⚠ 只读文件扫描警告（以下只读文件解析失败，引用统计可能不完整，共 {len(res.readonly_scan_warnings)} 条）：")
            lines.extend(f"• {w}" for w in res.readonly_scan_warnings[:6])
            if len(res.readonly_scan_warnings) > 6:
                lines.append(f"• …其余 {len(res.readonly_scan_warnings) - 6} 条已省略")
        if res.ui_refresh_error or res.index_refresh_error or res.readonly_scan_warnings:
            if res.ui_refresh_error:
                lines.append(f"\n⚠ 界面刷新失败（数据已写入内存，请切页或手动刷新视图）：{res.ui_refresh_error}")
            if res.index_refresh_error:
                lines.append(f"\n⚠ 引用索引刷新失败（已标记失效等待重建）：{res.index_refresh_error}")
            messagebox.showwarning("批量处理已完成（含风险/刷新提醒）", "\n".join(lines), parent=self)
        else:
            messagebox.showinfo("批量处理完成", "\n".join(lines), parent=self)
        return res

    def _load_map_editor(self) -> None:
        if self._map_editor is None:
            return
        if self._lazy_map_session is not None:
            ms = self._lazy_map_session
            self._lazy_map_session = None
            js = self._active_job_session()
            if js is not None:
                ms.attach_job_session(js)
            self._map_editor.set_session(ms)
            return
        van_root = self.vanilla_dir.parent if self.vanilla_dir.name == "GameData" else self.vanilla_dir
        mod_root = mp.resolve_mod_data_root(self.mod_dir) if self.mod_dir else None
        js = self._active_job_session()
        self._map_editor.load_session(van_root, mod_root, job_session=js)

    def _load_item_editor(self) -> None:
        if self._item_editor is None:
            return
        self._item_editor.set_session(self._ensure_shared_item_skill_session())

    def _load_skill_editor(self) -> None:
        if self._skill_editor is None:
            return
        self._skill_editor.set_session(self._ensure_shared_item_skill_session())

    def _load_job_editor(self) -> None:
        if self._job_editor is None:
            return
        if self._lazy_job_session is not None:
            js = self._lazy_job_session
            self._lazy_job_session = None
            js.attach_companions(
                item_skill_session=self._ensure_shared_item_skill_session(),
                person_session=self._active_person_session(),
            )
            self._job_editor.set_session(js)
        else:
            van_root = self.vanilla_dir.parent if self.vanilla_dir.name == "GameData" else self.vanilla_dir
            mod_root = mp.resolve_mod_data_root(self.mod_dir) if self.mod_dir else None
            ps = self._active_person_session()
            self._job_editor.load_session(
                van_root,
                mod_root,
                item_skill_session=self._ensure_shared_item_skill_session(),
                person_session=ps,
            )
        ps = self._active_person_session()
        if ps is not None and self._job_editor.session is not None:
            ps.attach_job_session(self._job_editor.session)
        ms = self._active_map_session()
        if ms is not None and self._job_editor.session is not None:
            ms.attach_job_session(self._job_editor.session)
            if self._map_editor is not None:
                self._map_editor.refresh_job_references(refresh_catalog=False)

    def _load_person_editor(self) -> None:
        if self._person_editor is None:
            return
        if self._lazy_person_session is not None:
            ps = self._lazy_person_session
            self._lazy_person_session = None
            ps.attach_job_session(self._active_job_session())
            self._person_editor.set_session(ps)
        else:
            van_root = self.vanilla_dir.parent if self.vanilla_dir.name == "GameData" else self.vanilla_dir
            mod_root = mp.resolve_mod_data_root(self.mod_dir) if self.mod_dir else None
            js = self._active_job_session()
            self._person_editor.load_session(
                van_root,
                mod_root,
                item_skill_session=self._ensure_shared_item_skill_session(),
                job_session=js,
            )
        js = self._active_job_session()
        if js is not None and self._person_editor.session is not None:
            js.attach_companions(person_session=self._person_editor.session)

    def _reload_item_skill_editors(self) -> None:
        self._shared_item_skill_session = None
        sess = self._ensure_shared_item_skill_session()
        if self._item_editor is not None:
            self._item_editor.set_session(sess)
        if self._skill_editor is not None:
            self._skill_editor.set_session(sess)
        if self._job_editor is not None and self._job_editor.session is not None:
            self._job_editor.session.attach_companions(item_skill_session=sess)
            self._job_editor.refresh_all_views()
        if self._person_editor is not None and self._person_editor.session is not None:
            self._person_editor.session._item_skill_sess = sess
            self._person_editor.refresh_item_skill_references()

    def _reload(self) -> None:
        if self._loading:
            return
        mode = self._mode.get()
        if mode == "map_edit":
            if not self._confirm_discard_unsaved("重新解析", editors=("map_edit",)):
                return
            self._load_map_editor()
            return
        if mode in ("item_edit", "skill_edit"):
            if not self._confirm_discard_unsaved("重新解析", editors=("item_edit", "skill_edit")):
                return
            self._reload_item_skill_editors()
            return
        if mode == "job_edit":
            if not self._confirm_discard_unsaved("重新解析", editors=("job_edit",)):
                return
            self._load_job_editor()
            return
        if mode == "person_edit":
            if not self._confirm_discard_unsaved("重新解析", editors=("person_edit",)):
                return
            self._load_person_editor()
            return
        if mode == "merge":
            if self._merge_frame is not None:
                self._merge_frame.refresh_unsaved_notice()
                if self._merge_frame._mod_a_dir is not None and self._merge_frame._mod_b_dir is not None:
                    self._merge_frame.start_analysis()
            return
        if mode == "ref_query":
            self.request_ref_index_build(force_full=True)
            return
        if mode == "diff" and self.mod_dir and self.mod_dir.is_dir():
            self._loading = True
            self.status_var.set("正在解析并对比 Mod 与原版 GameData/*.bin …")

            def worker() -> None:
                results: dict[str, dict[str, Any]] = {}
                loaded_bins: dict[Path, gb.BinFile] = {}
                mod_bins = sorted(p for p in self.mod_dir.rglob("*.bin") if p.name != "Data.bin")
                for mp in mod_bins:
                    rel = mp.relative_to(self.mod_dir).as_posix()
                    vp = self.vanilla_dir / rel
                    if not vp.is_file():
                        results[rel] = {"status": "new_file", "tables": {}}
                        continue
                    try:
                        vbf = gb.read_bin(vp)
                        mbf = gb.read_bin(mp)
                        loaded_bins[vp] = vbf
                        loaded_bins[mp] = mbf
                        diff = gb.diff_bins(vbf, mbf)
                        results[rel] = {"status": "ok", **diff}
                    except Exception as exc:
                        results[rel] = {"status": "error", "error": str(exc), "tables": {}}
                self._worker_queue.put((results, loaded_bins))

            threading.Thread(target=worker, daemon=True).start()
            self._cancel_after_id("_poll_after_id")
            self._poll_after_id = self.after(50, self._poll_worker)
        else:
            self._refresh_file_tree()

    def _poll_worker(self) -> None:
        self._poll_after_id = None
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return
        try:
            results, loaded_bins = self._worker_queue.get_nowait()
        except queue.Empty:
            if self._loading:
                self._poll_after_id = self.after(50, self._poll_worker)
            return
        self._bin_cache.update(loaded_bins)
        for p in loaded_bins:
            try:
                st = p.stat()
                self._bin_cache_sig[p] = (st.st_mtime_ns, st.st_size)
            except OSError:
                self._bin_cache_sig.pop(p, None)
        self._on_diff_loaded(results)

    def _on_diff_loaded(self, results: dict[str, dict[str, Any]]) -> None:
        self._diff_cache = results
        self._loading = False
        changed = sum(1 for r in results.values() if r.get("tables") or r.get("status") == "new_file")
        self.status_var.set(f"Mod 差分解析完成：共扫描 {len(results)} 个 .bin，其中 {changed} 个有变动")
        self._refresh_file_tree()

    def _get_bin(self, path: Path, *, force_reload: bool = False) -> gb.BinFile:
        sig: tuple[int, int] | None = None
        try:
            st = path.stat()
            sig = (st.st_mtime_ns, st.st_size)
        except OSError:
            pass
        if (
            force_reload
            or path not in self._bin_cache
            or (sig is not None and self._bin_cache_sig.get(path) != sig)
        ):
            self._bin_cache[path] = gb.read_bin(path)
            if sig is not None:
                self._bin_cache_sig[path] = sig
            else:
                self._bin_cache_sig.pop(path, None)
        return self._bin_cache[path]

    def _ensure_battle_titles(self) -> None:
        if self._title_index_dir == self.vanilla_dir:
            return
        self._title_index_dir = self.vanilla_dir
        self._dispos_titles = {}
        self._terrain_titles = {}
        bf_path = self.vanilla_dir / "BattleField.bin"
        if not bf_path.is_file():
            return
        bt_path = HERE / "CNzh" / "BattleTitle.msbt.zst"
        titles = msbt.read(str(bt_path)) if bt_path.is_file() else {}
        try:
            bf = self._get_bin(bf_path)
        except Exception:
            return
        tbl = bf.table("戦場")
        if not tbl:
            return
        for row in tbl.rows:
            tkey = row.values.get("タイトル名", "")
            title = titles.get(tkey, "") or row.key
            disp = row.values.get("配置名", "")
            disp_open = row.values.get("開示配置", "")
            terr = row.values.get("地形名", "")
            if disp and title:
                self._dispos_titles.setdefault(disp, title)
            if disp_open and title:
                self._dispos_titles.setdefault(disp_open, f"{title}（开示预览）")
            if terr and title:
                lst = self._terrain_titles.setdefault(terr, [])
                if title not in lst:
                    lst.append(title)

    def _describe_file(self, rel: str) -> str:
        if rel in FILE_DESCRIPTIONS:
            return FILE_DESCRIPTIONS[rel]
        self._ensure_battle_titles()
        if rel.startswith("Dispos/"):
            stem = Path(rel).stem
            if stem in self._dispos_titles:
                return f"关卡单位配置：{self._dispos_titles[stem]}"
            if stem.startswith("DB_"):
                return f"指挥模拟战配置（{stem}）"
            if stem.startswith("KL_"):
                return f"斗技场/特殊战配置（{stem}）"
            if stem.startswith("GraphicCheck_"):
                return "美术/模型检查用单位配置"
            if stem == "Dummy":
                return "占位空单位配置"
            if stem.endswith("_Display"):
                return "开示预览用单位配置"
            if stem.startswith("Tr") and "E_" in stem:
                return f"遭遇战单位配置（{stem}）"
            return "战斗地图单位配置（出战/敌人/增援/道具/掉落）"
        if rel.startswith("HubDispos/"):
            stem = Path(rel).stem
            if stem.startswith("Hub_000"):
                return "主据点达格西翁角色/NPC 配置"
            if stem.startswith("Dng_"):
                return f"迷宫探索点位与敌人配置（{stem}）"
            if stem.startswith("Hub_Btl_"):
                return f"据点战斗区域配置（{stem}）"
            if stem.startswith("Hub_Temple_"):
                return f"神殿区域角色配置（{stem}）"
            if stem == "HubTemplate":
                return "据点配置格式模板"
            return f"据点场景配置（{stem}）"
        if rel.startswith("Terrains/"):
            stem = Path(rel).stem
            tlist = self._terrain_titles.get(stem, [])
            if tlist:
                head = "、".join(tlist[:2])
                if len(tlist) > 2:
                    head += f" 等{len(tlist)}场"
                return f"地图地形/宝箱：{head}"
            if stem == "Template":
                return "地形 JSON 模板"
            return "地图地形网格与子图宝箱配置"
        return ""

    # ------------------------------------------------------------------ file tree
    def _refresh_file_tree(self) -> None:
        self.file_tree.delete(*self.file_tree.get_children())
        self.entry_tree.delete(*self.entry_tree.get_children())
        self.field_tree.delete(*self.field_tree.get_children())
        self.json_text.delete("1.0", "end")
        q = self.file_search.get().strip().lower()
        mode = self._mode.get()

        if mode == "diff":
            for rel, info in sorted(self._diff_cache.items()):
                file_desc = self._describe_file(rel)
                if q and q not in rel.lower() and q not in file_desc.lower():
                    continue
                tables = info.get("tables", {})
                if info.get("status") == "error":
                    desc = "解析失败"
                elif info.get("status") == "new_file":
                    desc = "新增文件"
                elif not tables:
                    desc = "无变动"
                else:
                    desc = f"{len(tables)} 张表改动"
                self.file_tree.insert("", "end", iid=f"diff:{rel}", text=rel, values=(file_desc, desc))
        elif mode == "browse":
            self._current_file_rel = None
            files_map: dict[str, tuple[Path, bool]] = {}
            base = self.vanilla_dir
            if base.is_dir():
                for p in sorted(base.rglob("*.bin")):
                    if p.name == "Data.bin":
                        continue
                    rel = p.relative_to(base).as_posix()
                    files_map[rel] = (p, False)
            if self.mod_dir and self.mod_dir.is_dir():
                for p in sorted(self.mod_dir.rglob("*.bin")):
                    if p.name == "Data.bin":
                        continue
                    rel = p.relative_to(self.mod_dir).as_posix()
                    files_map[rel] = (p, True)
            for rel in sorted(files_map.keys()):
                p, is_mod = files_map[rel]
                file_desc = self._describe_file(rel)
                if q and q not in rel.lower() and q not in file_desc.lower():
                    continue
                sz = f"{p.stat().st_size // 1024} KB"
                if is_mod:
                    sz = f"[Mod生效] {sz}"
                self.file_tree.insert("", "end", iid=f"bin:{rel}", text=rel, values=(file_desc, sz))
        else:
            tdir = self.vanilla_dir / "Terrains"
            if tdir.is_dir():
                for p in sorted(tdir.glob("*.txt")):
                    file_desc = self._describe_file(f"Terrains/{p.name}")
                    if q and q not in p.stem.lower() and q not in file_desc.lower():
                        continue
                    self.file_tree.insert("", "end", iid=f"txt:{p}", text=p.name,
                                          values=(file_desc, f"{p.stat().st_size // 1024} KB"))

    def _on_file_select(self, _event=None) -> None:
        sel = self.file_tree.selection()
        if not sel:
            return
        iid = sel[0]
        if iid.startswith("diff:"):
            self._open_diff_file(iid[5:])
        elif iid.startswith("bin:"):
            rel = iid[4:]
            if self._mode.get() == "browse" and self._current_file_rel == rel:
                return
            resolved, is_mod = self._resolve_browse_bin_path(rel)
            if resolved is not None:
                self._open_bin_file(resolved, file_rel=rel, is_mod_effective=is_mod)
            elif Path(rel).is_file():
                self._open_bin_file(Path(rel))
        elif iid.startswith("txt:"):
            self._open_terrain_file(Path(iid[4:]))

    # ------------------------------------------------------------------ open views
    def _open_diff_file(self, rel: str) -> None:
        self._current_file_rel = rel
        info = self._diff_cache.get(rel, {})
        if info.get("status") == "error":
            messagebox.showerror("解析失败", info.get("error", ""))
            return
        vp = self.vanilla_dir / rel
        mp = self.mod_dir / rel
        vbf = self._get_bin(vp) if vp.is_file() else None
        mbf = self._get_bin(mp) if mp.is_file() else None
        v_tables = {t.name: t for t in vbf.tables} if vbf else {}
        m_tables = {t.name: t for t in mbf.tables} if mbf else {}

        entries: list[dict[str, Any]] = []
        for tname, tdiff in info.get("tables", {}).items():
            mt = m_tables.get(tname)
            vt = v_tables.get(tname)
            fields = (mt or vt).fields if (mt or vt) else []
            if "groups" in tdiff:
                vg_map = {g.name: g for g in vt.groups} if vt else {}
                mg_map = {g.name: g for g in mt.groups} if mt else {}
                for gname, gd in tdiff["groups"].items():
                    if gd.get("status") == "added_group":
                        for idx, row in enumerate(mg_map[gname].rows):
                            entries.append({
                                "table": tname, "group": gname, "status": "新增", "tag": "added",
                                "key": row.key or f"#{idx}", "summary": f"新增分组 {gname}",
                                "fields": fields, "v_row": None, "m_row": row, "diff": None,
                            })
                    elif gd.get("status") == "removed_group":
                        entries.append({
                            "table": tname, "group": gname, "status": "删除", "tag": "removed",
                            "key": gname, "summary": "整组删除",
                            "fields": fields, "v_row": None, "m_row": None, "diff": gd,
                        })
                    else:
                        vg_rows = vg_map[gname].rows if gname in vg_map else []
                        mg_rows = mg_map[gname].rows if gname in mg_map else []
                        self._collect_row_diffs(entries, tname, gname, fields, vg_rows, mg_rows, gd)
            else:
                v_rows = vt.rows if vt else []
                m_rows = mt.rows if mt else []
                self._collect_row_diffs(entries, tname, "", fields, v_rows, m_rows, tdiff)

        self._current_entries = entries
        self._refresh_entry_tree()
        self.status_var.set(f"{rel}：{len(entries)} 条变更记录")

    def _collect_row_diffs(
        self, entries: list[dict[str, Any]], tname: str, gname: str,
        fields: list[gb.FieldDef], v_rows: list[gb.Row], m_rows: list[gb.Row], tdiff: dict[str, Any],
    ) -> None:
        for item in tdiff.get("added", []):
            idx = item["index"]
            mr = m_rows[idx]
            entries.append({
                "table": tname, "group": gname, "status": "新增", "tag": "added",
                "key": mr.key or f"[{idx}]", "summary": f"行 {idx}",
                "fields": fields, "v_row": None, "m_row": mr, "diff": None,
            })
        for item in tdiff.get("modified", []):
            mi, vi = item["index"], item["vanilla_index"]
            mr, vr = m_rows[mi], v_rows[vi]
            ch = item["changes"]
            preview = ", ".join(list(ch.keys())[:3])
            if len(ch) > 3:
                preview += f" 等{len(ch)}项"
            entries.append({
                "table": tname, "group": gname, "status": "修改", "tag": "modified",
                "key": mr.key or f"[{mi}]", "summary": preview,
                "fields": fields, "v_row": vr, "m_row": mr, "diff": ch,
            })
        for item in tdiff.get("removed", []):
            vi = item["index"]
            vr = v_rows[vi]
            entries.append({
                "table": tname, "group": gname, "status": "删除", "tag": "removed",
                "key": vr.key or f"[{vi}]", "summary": f"原索引 {vi}",
                "fields": fields, "v_row": vr, "m_row": None, "diff": None,
            })

    def _open_bin_file(
        self,
        path: Path,
        *,
        file_rel: str | None = None,
        is_mod_effective: bool = False,
        refresh_entries: bool = True,
    ) -> None:
        self._current_file_rel = file_rel or path.name
        self._current_bin_is_mod = is_mod_effective
        self.status_var.set(f"正在读取 {self._current_file_rel} …")
        self.update_idletasks()
        bf = self._get_bin(path)
        entries: list[dict[str, Any]] = []
        for t in bf.tables:
            if t.kind == 1:
                for i, r in enumerate(t.rows):
                    entries.append({
                        "table": t.name, "group": "", "status": "数据", "tag": "",
                        "key": r.key or f"[{i}]", "raw_key": r.key or "", "row_idx": i,
                        "summary": self._row_hint(r),
                        "fields": t.fields, "v_row": None, "m_row": r, "diff": None,
                    })
            else:
                for g in t.groups:
                    for i, r in enumerate(g.rows):
                        entries.append({
                            "table": t.name, "group": g.name, "status": "数据", "tag": "",
                            "key": f"{r.key or g.name}[{i}]", "raw_key": r.key or "", "row_idx": i,
                            "summary": self._row_hint(r),
                            "fields": t.fields, "v_row": None, "m_row": r, "diff": None,
                        })
        self._current_entries = entries
        if refresh_entries:
            self._refresh_entry_tree()
        mod_tag = " [Mod生效版本]" if is_mod_effective else ""
        self.status_var.set(f"{self._current_file_rel}{mod_tag}：共 {len(bf.tables)} 张表，{len(entries)} 条记录")

    def _open_terrain_file(self, path: Path) -> None:
        data = json.loads(path.read_text(encoding="utf-8"))
        entries: list[dict[str, Any]] = []
        w, h = data.get("width", 0), data.get("height", 0)
        raw_unders = data.get("unders", [])
        stride = 32 if len(raw_unders) == 1024 else w
        chests_base = [
            (idx % stride, idx // stride, tid)
            for idx, tid in enumerate(raw_unders)
            if "宝箱" in tid and stride > 0 and (idx % stride) < w and (idx // stride) < h
        ]
        entries.append({
            "table": path.stem, "group": "基础地图", "status": "地形", "tag": "",
            "key": f"{w}x{h} (基础宝箱 {len(chests_base)})",
            "summary": ", ".join(f"({x},{z}) {t}" for x, z, t in chests_base[:3]),
            "terrain_obj": {"width": w, "height": h, "base_chests": chests_base},
        })
        for sm in data.get("submaps", []):
            sm_chests = [u for u in sm.get("unders", []) if "宝箱" in u.get("tid", "")]
            entries.append({
                "table": path.stem, "group": "子图 submaps", "status": "地形", "tag": "added" if sm_chests else "",
                "key": sm.get("name", "?"),
                "summary": f"{sm.get('sizeX')}x{sm.get('sizeZ')} · 宝箱 {len(sm_chests)} · 覆写 {len(sm.get('unders', []))+len(sm.get('uppers', []))}",
                "terrain_obj": sm,
            })
        self._current_entries = entries
        self._refresh_entry_tree()
        self.status_var.set(f"{path.name}：{w}x{h}，{len(data.get('submaps', []))} 个子图")

    @staticmethod
    def _row_hint(r: gb.Row) -> str:
        for k in ("個人", "名前", "地形名", "配置名", "兵種", "アイテム１"):
            v = r.values.get(k)
            if v:
                return str(v)
        for v in r.values.values():
            if isinstance(v, str) and v:
                return v[:36]
        return ""

    # ------------------------------------------------------------------ entry tree
    def _refresh_entry_tree(self, *, ensure_entry_idx: int | None = None) -> None:
        self.entry_tree.delete(*self.entry_tree.get_children())
        self._entry_by_iid.clear()
        q = self._search_var.get().strip().lower()
        want_status = self._filter_status.get()
        mode = self._mode.get()

        parent_nodes: dict[tuple[str, str], str] = {}
        shown = 0
        ensured_inserted = False

        def _insert_one(idx: int, ent: dict[str, Any]) -> None:
            t_key = (ent["table"], "")
            if t_key not in parent_nodes:
                tiid = f"T:{len(parent_nodes)}"
                parent_nodes[t_key] = tiid
                self.entry_tree.insert("", "end", iid=tiid, text=ent["table"], open=True)
            p_iid = parent_nodes[t_key]
            if ent["group"]:
                g_key = (ent["table"], ent["group"])
                if g_key not in parent_nodes:
                    giid = f"G:{len(parent_nodes)}"
                    parent_nodes[g_key] = giid
                    self.entry_tree.insert(p_iid, "end", iid=giid, text=ent["group"], open=True)
                p_iid = parent_nodes[g_key]

            iid = f"E:{idx}"
            self._entry_by_iid[iid] = ent
            tags = (ent["tag"],) if ent.get("tag") else ()
            self.entry_tree.insert(
                p_iid, "end", iid=iid, text=ent["key"],
                values=(ent["status"], ent["summary"]), tags=tags,
            )

        for idx, ent in enumerate(self._current_entries):
            if mode == "diff" and want_status != "全部" and ent["status"] != want_status:
                continue
            if q and idx != ensure_entry_idx:
                hay = f"{ent['table']} {ent['group']} {ent['key']} {ent['summary']}".lower()
                if q not in hay:
                    m_row = ent.get("m_row")
                    if not (m_row and any(q in str(v).lower() for v in m_row.values.values())):
                        continue
            if mode == "browse" and shown >= 2000:
                if ensure_entry_idx is not None and not ensured_inserted and idx == ensure_entry_idx:
                    _insert_one(idx, ent)
                    shown += 1
                    ensured_inserted = True
                continue
            _insert_one(idx, ent)
            shown += 1
            if idx == ensure_entry_idx:
                ensured_inserted = True
        self.entry_count_lbl.configure(text=f"显示 {shown} / {len(self._current_entries)} 条")

    def _on_entry_select(self, _event=None) -> None:
        sel = self.entry_tree.selection()
        if not sel:
            return
        ent = self._entry_by_iid.get(sel[0])
        if ent is None or ent is self._selected_entry:
            return
        self._selected_entry = ent
        self._render_selected_entry()

    def _render_selected_entry(self) -> None:
        self.field_tree.delete(*self.field_tree.get_children())
        self.json_text.delete("1.0", "end")
        ent = self._selected_entry
        if not ent:
            return

        if "terrain_obj" in ent:
            obj = ent["terrain_obj"]
            self.detail_title.configure(text=f"{ent['table']} · {ent['key']}")
            if "base_chests" in obj:
                self.field_tree.insert("", "end", text="尺寸", values=("info", "—", f"{obj['width']} x {obj['height']}"))
                for x, z, tid in obj["base_chests"]:
                    self.field_tree.insert("", "end", text=f"基础宝箱 ({x}, {z})", values=("tid", "—", tid), tags=("added",))
            else:
                self.field_tree.insert("", "end", text="偏移 / 尺寸", values=(
                    "info", f"offset=({obj.get('offsetX', 0)}, {obj.get('offsetZ', 0)})",
                    f"{obj.get('sizeX', 0)} x {obj.get('sizeZ', 0)}",
                ))
                for u in obj.get("unders", []):
                    tag = ("added",) if "宝箱" in u.get("tid", "") else ()
                    self.field_tree.insert(
                        "", "end", text=f"under ({u.get('x')}, {u.get('z')})",
                        values=("tid", "—", u.get("tid", "")), tags=tag,
                    )
                for u in obj.get("uppers", []):
                    self.field_tree.insert(
                        "", "end", text=f"upper ({u.get('x')}, {u.get('z')})",
                        values=("tid", "—", u.get("tid", "")),
                    )
            self.json_text.insert("1.0", json.dumps(obj, ensure_ascii=False, indent=2))
            return

        mod_suffix = "  [Mod生效版本]" if (self._mode.get() == "browse" and self._current_bin_is_mod) else ""
        title = f"{ent['table']}  /  {ent['group'] + ' / ' if ent['group'] else ''}{ent['key']}  [{ent['status']}]{mod_suffix}"
        self.detail_title.configure(text=title)
        v_row: gb.Row | None = ent.get("v_row")
        m_row: gb.Row | None = ent.get("m_row")
        fields: list[gb.FieldDef] = ent.get("fields", [])
        only_changed = self._only_changed_fields.get()

        for fdef in fields:
            uname = fdef.unique_name
            vv = _norm(v_row.values.get(uname)) if v_row else None
            mv = _norm(m_row.values.get(uname)) if m_row else None
            changed = v_row is not None and m_row is not None and vv != mv
            if only_changed and not changed and ent["status"] == "修改":
                continue
            tag = ("changed",) if changed else (("added",) if ent["status"] == "新增" else ())
            self.field_tree.insert(
                "", "end", text=uname,
                values=(fdef.ftype, _fmt_val(vv) if v_row else "—", _fmt_val(mv) if m_row else "—"),
                tags=tag,
            )

        payload: dict[str, Any] = {"table": ent["table"], "group": ent["group"], "status": ent["status"], "key": ent["key"]}
        if ent.get("diff"):
            payload["changes"] = ent["diff"]
        if m_row:
            payload["data"] = gb.row_to_dict(m_row)
        elif v_row:
            payload["vanilla_data"] = gb.row_to_dict(v_row)
        self.json_text.insert("1.0", json.dumps(payload, ensure_ascii=False, indent=2))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="FEFW GameData / Mod 数据解析浏览器")
    parser.add_argument("--vanilla", type=Path, default=None, help="原版根目录或 GameData 目录")
    parser.add_argument("--mod", type=Path, default=None, help="Mod 目录（支持 romfs/、g0-data/ 或 GameData/）")
    parser.add_argument(
        "--mode",
        choices=("ref_query", "diff", "merge", "browse", "terrain", "map_edit", "item_edit", "skill_edit", "job_edit", "person_edit"),
        default=None,
        help="启动时直接进入的视图模式",
    )
    args = parser.parse_args(argv)
    app = ModViewerApp(vanilla_dir=args.vanilla, mod_dir=args.mod, initial_mode=args.mode)
    app.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
