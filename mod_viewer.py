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

import gamedata_bin as gb
import item_config as ic
from item_config_ui import ItemConfigEditorFrame
from map_config_ui import MapConfigEditorFrame
import mod_project as mp
import msbt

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

PALETTE = {
    "bg": "#1a1d24",
    "surface": "#222631",
    "card": "#282d3a",
    "border": "#363d4f",
    "text": "#e6e9f0",
    "muted": "#9aa4b8",
    "faint": "#6d778c",
    "accent": "#5b8def",
    "added": "#4caf7d",
    "modified": "#e0a94f",
    "removed": "#e06c75",
    "select": "#334366",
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
        self.title("FEFW GameData / Mod 数据解析浏览器")
        self.geometry("1380x860")
        self.minsize(1040, 680)
        self.configure(bg=PALETTE["bg"])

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
        self._filter_status = tk.StringVar(value="全部")
        self._search_var = tk.StringVar()
        self._only_changed_fields = tk.BooleanVar(value=False)

        self._diff_cache: dict[str, dict[str, Any]] = {}
        self._bin_cache: dict[Path, gb.BinFile] = {}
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

        self._setup_style()
        self._build_ui()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self._load_initial()

    def _setup_style(self) -> None:
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        p = PALETTE
        style.configure(".", background=p["bg"], foreground=p["text"], fieldbackground=p["card"],
                        bordercolor=p["border"], font=("PingFang SC", 11))
        style.configure("TFrame", background=p["bg"])
        style.configure("Card.TFrame", background=p["surface"])
        style.configure("Card.TLabel", background=p["surface"], foreground=p["text"])
        style.configure("Muted.TLabel", background=p["surface"], foreground=p["muted"], font=("PingFang SC", 10))
        style.configure("Title.TLabel", background=p["surface"], foreground=p["text"], font=("PingFang SC", 13, "bold"))
        style.configure("TButton", background=p["card"], foreground=p["text"], padding=(10, 4))
        style.map("TButton", background=[("active", p["select"])])
        style.configure("Accent.TButton", background=p["accent"], foreground="#ffffff", padding=(10, 4))
        style.configure("TCheckbutton", background=p["surface"], foreground=p["text"])
        style.configure("TRadiobutton", background=p["surface"], foreground=p["text"])
        style.configure("TEntry", fieldbackground=p["card"], foreground=p["text"], insertcolor=p["text"])
        style.configure("TCombobox", fieldbackground=p["card"], foreground=p["text"])
        style.configure("Treeview", background=p["card"], foreground=p["text"],
                        fieldbackground=p["card"], rowheight=24, font=("Menlo", 11))
        style.configure("Treeview.Heading", background=p["surface"], foreground=p["muted"],
                        font=("PingFang SC", 10, "bold"))
        style.map("Treeview", background=[("selected", p["select"])])
        style.configure("TNotebook", background=p["surface"], borderwidth=0)
        style.configure("TNotebook.Tab", background=p["card"], foreground=p["muted"], padding=(12, 5))
        style.map("TNotebook.Tab", background=[("selected", p["select"])], foreground=[("selected", p["text"])])

    def _build_ui(self) -> None:
        # Top toolbar
        top = ttk.Frame(self, style="Card.TFrame", padding=(12, 10))
        top.pack(fill="x")

        row1 = ttk.Frame(top, style="Card.TFrame")
        row1.pack(fill="x")
        ttk.Label(row1, text="FEFW GameData / Mod 解析浏览器", style="Title.TLabel").pack(side="left")

        mode_box = ttk.Frame(row1, style="Card.TFrame")
        mode_box.pack(side="right")
        for val, lbl in (
            ("diff", "Mod 差分对比"),
            ("browse", "GameData 全量浏览"),
            ("terrain", "地图地形 / 宝箱"),
            ("map_edit", "地图配置编辑"),
            ("item_edit", "Item.bin 浏览与编辑"),
        ):
            ttk.Radiobutton(mode_box, text=lbl, value=val, variable=self._mode,
                            command=self._on_mode_change).pack(side="left", padx=(10, 0))

        row2 = ttk.Frame(top, style="Card.TFrame")
        row2.pack(fill="x", pady=(8, 0))
        self.van_lbl = ttk.Label(row2, text=f"基线目录: {self.vanilla_dir}", style="Muted.TLabel")
        self.van_lbl.pack(side="left")
        ttk.Button(row2, text="选基线…", command=self._pick_vanilla).pack(side="left", padx=(6, 16))

        mod_text = str(self.mod_dir) if self.mod_dir else "未选择"
        self.mod_lbl = ttk.Label(row2, text=f"Mod 目录: {mod_text}", style="Muted.TLabel")
        self.mod_lbl.pack(side="left")
        ttk.Button(row2, text="选 Mod…", command=self._pick_mod).pack(side="left", padx=(6, 12))
        ttk.Button(row2, text="重新解析", style="Accent.TButton", command=self._reload).pack(side="right")

        # Status bar (packed bottom before body so switching panes keeps it visible)
        self.status_var = tk.StringVar(value="就绪")
        ttk.Label(self, textvariable=self.status_var, style="Muted.TLabel", padding=(12, 4)).pack(
            side="bottom", fill="x"
        )

        self._body = ttk.Frame(self)
        self._body.pack(fill="both", expand=True, padx=10, pady=(8, 4))

        # Main 3-pane split (browser modes)
        self._paned = ttk.PanedWindow(self._body, orient="horizontal")
        self._paned.pack(fill="both", expand=True)
        paned = self._paned
        self._map_editor: MapConfigEditorFrame | None = None
        self._item_editor: ItemConfigEditorFrame | None = None

        # Pane 1: file list
        left = ttk.Frame(paned, style="Card.TFrame", padding=8)
        paned.add(left, weight=2)
        ttk.Label(left, text="文件列表", style="Card.TLabel").pack(anchor="w")
        self.file_search = ttk.Entry(left)
        self.file_search.pack(fill="x", pady=(6, 6))
        self.file_search.bind("<KeyRelease>", lambda _e: self._refresh_file_tree())

        f_wrap = ttk.Frame(left, style="Card.TFrame")
        f_wrap.pack(fill="both", expand=True)
        self.file_tree = ttk.Treeview(f_wrap, columns=("desc", "info"), show="tree headings", selectmode="browse")
        self.file_tree.heading("#0", text="文件", anchor="w")
        self.file_tree.heading("desc", text="内容说明", anchor="w")
        self.file_tree.heading("info", text="摘要", anchor="w")
        self.file_tree.column("#0", width=165)
        self.file_tree.column("desc", width=220)
        self.file_tree.column("info", width=85, stretch=False)
        f_sb = ttk.Scrollbar(f_wrap, orient="vertical", command=self.file_tree.yview)
        self.file_tree.configure(yscrollcommand=f_sb.set)
        self.file_tree.pack(side="left", fill="both", expand=True)
        f_sb.pack(side="right", fill="y")
        self.file_tree.bind("<<TreeviewSelect>>", self._on_file_select)

        # Pane 2: entries (tables / groups / rows)
        mid = ttk.Frame(paned, style="Card.TFrame", padding=8)
        paned.add(mid, weight=3)
        mid_top = ttk.Frame(mid, style="Card.TFrame")
        mid_top.pack(fill="x")
        ttk.Label(mid_top, text="记录列表", style="Card.TLabel").pack(side="left")
        self.entry_count_lbl = ttk.Label(mid_top, text="", style="Muted.TLabel")
        self.entry_count_lbl.pack(side="right")

        mid_filter = ttk.Frame(mid, style="Card.TFrame")
        mid_filter.pack(fill="x", pady=(6, 6))
        self.search_entry = ttk.Entry(mid_filter, textvariable=self._search_var)
        self.search_entry.pack(side="left", fill="x", expand=True)
        self._search_var.trace_add("write", lambda *_a: self._refresh_entry_tree())
        self.status_cb = ttk.Combobox(
            mid_filter, state="readonly", width=9,
            textvariable=self._filter_status, values=("全部", "新增", "修改", "删除"),
        )
        self.status_cb.pack(side="left", padx=(6, 0))
        self.status_cb.bind("<<ComboboxSelected>>", lambda _e: self._refresh_entry_tree())

        e_wrap = ttk.Frame(mid, style="Card.TFrame")
        e_wrap.pack(fill="both", expand=True)
        self.entry_tree = ttk.Treeview(e_wrap, columns=("tag", "summary"), show="tree headings", selectmode="browse")
        self.entry_tree.heading("#0", text="表 / 分组 / 行键", anchor="w")
        self.entry_tree.heading("tag", text="状态", anchor="w")
        self.entry_tree.heading("summary", text="说明", anchor="w")
        self.entry_tree.column("#0", width=210)
        self.entry_tree.column("tag", width=65, stretch=False)
        self.entry_tree.column("summary", width=150)
        self.entry_tree.tag_configure("added", foreground=PALETTE["added"])
        self.entry_tree.tag_configure("modified", foreground=PALETTE["modified"])
        self.entry_tree.tag_configure("removed", foreground=PALETTE["removed"])
        e_sb = ttk.Scrollbar(e_wrap, orient="vertical", command=self.entry_tree.yview)
        self.entry_tree.configure(yscrollcommand=e_sb.set)
        self.entry_tree.pack(side="left", fill="both", expand=True)
        e_sb.pack(side="right", fill="y")
        self.entry_tree.bind("<<TreeviewSelect>>", self._on_entry_select)

        # Pane 3: details (fields table + JSON preview)
        right = ttk.Frame(paned, style="Card.TFrame", padding=8)
        paned.add(right, weight=5)
        r_top = ttk.Frame(right, style="Card.TFrame")
        r_top.pack(fill="x")
        self.detail_title = ttk.Label(r_top, text="选中一条记录查看全部字段", style="Card.TLabel")
        self.detail_title.pack(side="left")
        ttk.Checkbutton(
            r_top, text="仅显示改动字段", variable=self._only_changed_fields,
            command=self._render_selected_entry,
        ).pack(side="right")

        nb = ttk.Notebook(right)
        nb.pack(fill="both", expand=True, pady=(6, 0))

        tab_fields = ttk.Frame(nb, style="Card.TFrame")
        nb.add(tab_fields, text="字段详情")
        self.field_tree = ttk.Treeview(
            tab_fields, columns=("ftype", "vanilla", "mod"), show="tree headings", selectmode="browse"
        )
        self.field_tree.heading("#0", text="字段名", anchor="w")
        self.field_tree.heading("ftype", text="类型", anchor="w")
        self.field_tree.heading("vanilla", text="原版值", anchor="w")
        self.field_tree.heading("mod", text="Mod / 解析值", anchor="w")
        self.field_tree.column("#0", width=165)
        self.field_tree.column("ftype", width=70, stretch=False)
        self.field_tree.column("vanilla", width=210)
        self.field_tree.column("mod", width=240)
        self.field_tree.tag_configure("changed", foreground=PALETTE["modified"])
        self.field_tree.tag_configure("added", foreground=PALETTE["added"])
        fld_sb = ttk.Scrollbar(tab_fields, orient="vertical", command=self.field_tree.yview)
        self.field_tree.configure(yscrollcommand=fld_sb.set)
        self.field_tree.pack(side="left", fill="both", expand=True)
        fld_sb.pack(side="right", fill="y")

        tab_json = ttk.Frame(nb, style="Card.TFrame")
        nb.add(tab_json, text="JSON 原始结构")
        self.json_text = tk.Text(
            tab_json, wrap="none", bg=PALETTE["card"], fg=PALETTE["text"],
            insertbackground=PALETTE["text"], font=("Menlo", 11), relief="flat"
        )
        js_y = ttk.Scrollbar(tab_json, orient="vertical", command=self.json_text.yview)
        js_x = ttk.Scrollbar(tab_json, orient="horizontal", command=self.json_text.xview)
        self.json_text.configure(yscrollcommand=js_y.set, xscrollcommand=js_x.set)
        js_y.pack(side="right", fill="y")
        js_x.pack(side="bottom", fill="x")
        self.json_text.pack(fill="both", expand=True)

    # ------------------------------------------------------------------ loading
    def _load_initial(self) -> None:
        if self._mode.get() in ("map_edit", "item_edit"):
            self._on_mode_change()
        else:
            self._reload()
        self.after(100, self._bring_to_front)

    def _bring_to_front(self) -> None:
        if self.state() == "withdrawn":
            return
        self.deiconify()
        self.lift()
        self.attributes("-topmost", True)
        self.after(200, lambda: self.attributes("-topmost", False))
        self.focus_force()

    def _unsaved_editor_parts(self, *, editors: tuple[str, ...] = ("item_edit", "map_edit")) -> list[str]:
        parts: list[str] = []
        if "item_edit" in editors and self._item_editor is not None and self._item_editor.has_unsaved_changes():
            assert self._item_editor.session is not None
            items = ", ".join(self._item_editor.session.unsaved_summary())
            parts.append(f"• Item.bin 编辑器: {items}")
        if "map_edit" in editors and self._map_editor is not None and self._map_editor.session is not None:
            nb, nt = self._map_editor.session.dirty_summary()
            if nb or nt:
                parts.append(f"• 地图配置编辑器: {nb} 个 .bin / {nt} 张地形")
        return parts

    def _confirm_discard_unsaved(self, action_label: str, *, editors: tuple[str, ...] = ("item_edit", "map_edit")) -> bool:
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

    def _on_close(self) -> None:
        if not self._confirm_discard_unsaved("退出程序"):
            return
        self.destroy()

    def set_vanilla_dir(self, path: Path) -> bool:
        editors = tuple(
            e for e, ed in (("map_edit", self._map_editor), ("item_edit", self._item_editor)) if ed is not None
        )
        if editors and not self._confirm_discard_unsaved("切换基线目录", editors=editors):
            return False
        self.vanilla_dir = mp._find_vanilla_gamedata(path)
        self.van_lbl.configure(text=f"基线目录: {self.vanilla_dir}")
        self._bin_cache.clear()
        self._diff_cache.clear()
        if self._map_editor is not None:
            self._load_map_editor()
        if self._item_editor is not None:
            self._load_item_editor()
        if self._mode.get() not in ("map_edit", "item_edit"):
            self._reload()
        return True

    def set_mod_dir(self, path: Path) -> bool:
        editors = tuple(
            e for e, ed in (("map_edit", self._map_editor), ("item_edit", self._item_editor)) if ed is not None
        )
        if editors and not self._confirm_discard_unsaved("切换 Mod 目录", editors=editors):
            return False
        self.mod_dir = mp.resolve_mod_gamedata_dir(path)
        self.mod_lbl.configure(text=f"Mod 目录: {self.mod_dir}")
        self._bin_cache.clear()
        self._diff_cache.clear()
        if self._map_editor is not None:
            self._load_map_editor()
        if self._item_editor is not None:
            self._load_item_editor()
        if self._mode.get() not in ("map_edit", "item_edit"):
            self._mode.set("diff")
            self._reload()
        return True

    def _pick_vanilla(self) -> None:
        picked = filedialog.askdirectory(title="选择原版目录（或 GameData 目录）", initialdir=str(HERE))
        if picked:
            self.set_vanilla_dir(Path(picked))

    def _pick_mod(self) -> None:
        picked = filedialog.askdirectory(title="选择 Mod 目录（支持 romfs / g0-data / GameData）", initialdir=str(HERE))
        if picked:
            self.set_mod_dir(Path(picked))

    def _on_mode_change(self) -> None:
        mode = self._mode.get()
        if mode == "diff" and not self.mod_dir:
            messagebox.showinfo("提示", "请先选择一个 Mod 的 GameData 目录。")
            self._mode.set("browse")
            mode = "browse"
        if mode == "map_edit":
            self._paned.pack_forget()
            if self._item_editor is not None:
                self._item_editor.pack_forget()
            if self._map_editor is None:
                self._map_editor = MapConfigEditorFrame(self._body, PALETTE, self.status_var.set)
                self._map_editor.pack(fill="both", expand=True)
                self._load_map_editor()
            else:
                self._map_editor.pack(fill="both", expand=True)
            return
        if mode == "item_edit":
            self._paned.pack_forget()
            if self._map_editor is not None:
                self._map_editor.pack_forget()
            if self._item_editor is None:
                self._item_editor = ItemConfigEditorFrame(self._body, PALETTE, self.status_var.set)
                self._item_editor.pack(fill="both", expand=True)
                self._load_item_editor()
            else:
                self._item_editor.pack(fill="both", expand=True)
            return
        if self._map_editor is not None:
            self._map_editor.pack_forget()
        if self._item_editor is not None:
            self._item_editor.pack_forget()
        self._paned.pack(fill="both", expand=True)
        self._refresh_file_tree()

    def _load_map_editor(self) -> None:
        if self._map_editor is None:
            return
        van_root = self.vanilla_dir.parent if self.vanilla_dir.name == "GameData" else self.vanilla_dir
        mod_root = mp.resolve_mod_data_root(self.mod_dir) if self.mod_dir else None
        self._map_editor.load_session(van_root, mod_root)

    def _load_item_editor(self) -> None:
        if self._item_editor is None:
            return
        van_root = self.vanilla_dir.parent if self.vanilla_dir.name == "GameData" else self.vanilla_dir
        mod_root = mp.resolve_mod_data_root(self.mod_dir) if self.mod_dir else None
        self._item_editor.load_session(van_root, mod_root)

    def _reload(self) -> None:
        if self._loading:
            return
        mode = self._mode.get()
        if mode == "map_edit":
            if not self._confirm_discard_unsaved("重新解析", editors=("map_edit",)):
                return
            self._load_map_editor()
            return
        if mode == "item_edit":
            if not self._confirm_discard_unsaved("重新解析", editors=("item_edit",)):
                return
            self._load_item_editor()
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
            self.after(50, self._poll_worker)
        else:
            self._refresh_file_tree()

    def _poll_worker(self) -> None:
        try:
            results, loaded_bins = self._worker_queue.get_nowait()
        except queue.Empty:
            if self._loading:
                self.after(50, self._poll_worker)
            return
        self._bin_cache.update(loaded_bins)
        self._on_diff_loaded(results)

    def _on_diff_loaded(self, results: dict[str, dict[str, Any]]) -> None:
        self._diff_cache = results
        self._loading = False
        changed = sum(1 for r in results.values() if r.get("tables") or r.get("status") == "new_file")
        self.status_var.set(f"Mod 差分解析完成：共扫描 {len(results)} 个 .bin，其中 {changed} 个有变动")
        self._refresh_file_tree()

    def _get_bin(self, path: Path) -> gb.BinFile:
        if path not in self._bin_cache:
            self._bin_cache[path] = gb.read_bin(path)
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
            base = self.vanilla_dir
            if base.is_dir():
                for p in sorted(base.rglob("*.bin")):
                    if p.name == "Data.bin":
                        continue
                    rel = p.relative_to(base).as_posix()
                    file_desc = self._describe_file(rel)
                    if q and q not in rel.lower() and q not in file_desc.lower():
                        continue
                    sz = f"{p.stat().st_size // 1024} KB"
                    self.file_tree.insert("", "end", iid=f"bin:{p}", text=rel, values=(file_desc, sz))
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
            self._open_bin_file(Path(iid[4:]))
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

    def _open_bin_file(self, path: Path) -> None:
        self.status_var.set(f"正在读取 {path.name} …")
        self.update_idletasks()
        bf = self._get_bin(path)
        entries: list[dict[str, Any]] = []
        for t in bf.tables:
            if t.kind == 1:
                for i, r in enumerate(t.rows):
                    entries.append({
                        "table": t.name, "group": "", "status": "数据", "tag": "",
                        "key": r.key or f"[{i}]", "summary": self._row_hint(r),
                        "fields": t.fields, "v_row": None, "m_row": r, "diff": None,
                    })
            else:
                for g in t.groups:
                    for i, r in enumerate(g.rows):
                        entries.append({
                            "table": t.name, "group": g.name, "status": "数据", "tag": "",
                            "key": f"{r.key or g.name}[{i}]", "summary": self._row_hint(r),
                            "fields": t.fields, "v_row": None, "m_row": r, "diff": None,
                        })
        self._current_entries = entries
        self._refresh_entry_tree()
        self.status_var.set(f"{path.name}：共 {len(bf.tables)} 张表，{len(entries)} 条记录")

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
    def _refresh_entry_tree(self) -> None:
        self.entry_tree.delete(*self.entry_tree.get_children())
        self._entry_by_iid.clear()
        q = self._search_var.get().strip().lower()
        want_status = self._filter_status.get()
        mode = self._mode.get()

        parent_nodes: dict[tuple[str, str], str] = {}
        shown = 0
        for idx, ent in enumerate(self._current_entries):
            if mode == "diff" and want_status != "全部" and ent["status"] != want_status:
                continue
            if q:
                hay = f"{ent['table']} {ent['group']} {ent['key']} {ent['summary']}".lower()
                if q not in hay:
                    m_row = ent.get("m_row")
                    if not (m_row and any(q in str(v).lower() for v in m_row.values.values())):
                        continue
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
            shown += 1
            if mode == "browse" and shown >= 2000:
                break
        self.entry_count_lbl.configure(text=f"显示 {shown} / {len(self._current_entries)} 条")

    def _on_entry_select(self, _event=None) -> None:
        sel = self.entry_tree.selection()
        if not sel:
            return
        ent = self._entry_by_iid.get(sel[0])
        if ent is None:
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

        title = f"{ent['table']}  /  {ent['group'] + ' / ' if ent['group'] else ''}{ent['key']}  [{ent['status']}]"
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
        choices=("diff", "browse", "terrain", "map_edit", "item_edit"),
        default=None,
        help="启动时直接进入的视图模式",
    )
    args = parser.parse_args(argv)
    app = ModViewerApp(vanilla_dir=args.vanilla, mod_dir=args.mod, initial_mode=args.mode)
    app.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
