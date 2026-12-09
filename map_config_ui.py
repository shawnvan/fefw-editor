"""map_config_ui.py - Interactive Tkinter Map Configuration Editor frame for mod_viewer.py."""
from __future__ import annotations

from pathlib import Path
import re
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from typing import Any

import gamedata_bin as gb
from map_canvas import MapCanvasFrame
import map_config as mc

_DERIVED_ITEM_RE = re.compile(r"(＋[０-９0-9]+|_チュートリアル|_SC\d+|_SCXX)")
ITEM_FILTER_OPTIONS = (
    "常用战斗道具",
    "全部",
    "剑",
    "枪",
    "斧",
    "弓",
    "拳套",
    "黑魔法",
    "白魔法",
    "盾牌/饰品",
    "消耗品/钥匙/金块",
    "炼成材料",
    "魔物/特殊",
    "食材/礼物/任务",
)
_COMMON_COMBAT_GROUPS = {
    "剑", "枪", "斧", "弓", "拳套", "黑魔法", "白魔法", "盾牌/饰品", "消耗品/钥匙/金块",
}


class ItemPickerDialog(tk.Toplevel):
    """Searchable & filterable modal picker for IID_* items."""

    def __init__(
        self,
        parent: tk.Misc,
        title: str,
        entries: list[tuple[str, str, str, str]],
        palette: dict[str, str],
    ):
        super().__init__(parent)
        self.title(title)
        self.geometry("680x560")
        self.configure(bg=palette["bg"])
        self.transient(parent)
        self.grab_set()
        self.result: str | None = None
        self._entries = entries

        top = ttk.Frame(self, style="Card.TFrame", padding=10)
        top.pack(fill="x")

        r1 = ttk.Frame(top, style="Card.TFrame")
        r1.pack(fill="x")
        ttk.Label(r1, text="搜索名称或编号:", style="Card.TLabel").pack(side="left")
        self._q = tk.StringVar()
        self._q.trace_add("write", lambda *_a: self._refresh())
        ent = ttk.Entry(r1, textvariable=self._q)
        ent.pack(side="left", fill="x", expand=True, padx=(8, 12))
        ent.focus_set()

        ttk.Label(r1, text="分类:", style="Card.TLabel").pack(side="left")
        self._cat = tk.StringVar(value="常用战斗道具")
        cb = ttk.Combobox(r1, textvariable=self._cat, state="readonly", width=16, values=ITEM_FILTER_OPTIONS)
        cb.pack(side="left", padx=(6, 0))
        cb.bind("<<ComboboxSelected>>", lambda _e: self._refresh())

        r2 = ttk.Frame(top, style="Card.TFrame")
        r2.pack(fill="x", pady=(8, 0))
        self._hide_derived = tk.BooleanVar(value=True)
        ttk.Checkbutton(
            r2, text="隐藏锻造(+1~+9)、教程与关卡衍生条目",
            variable=self._hide_derived, command=self._refresh,
        ).pack(side="left")
        self._count_lbl = ttk.Label(r2, text="", style="Muted.TLabel")
        self._count_lbl.pack(side="right")

        wrap = ttk.Frame(self, style="Card.TFrame", padding=(10, 4))
        wrap.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(wrap, columns=("cat", "key"), show="tree headings", selectmode="browse")
        self.tree.heading("#0", text="道具名称", anchor="w")
        self.tree.heading("cat", text="类型", anchor="w")
        self.tree.heading("key", text="内部编号 (IID)", anchor="w")
        self.tree.column("#0", width=230)
        self.tree.column("cat", width=95, stretch=False)
        self.tree.column("key", width=280)
        sb = ttk.Scrollbar(wrap, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.tree.bind("<Double-1>", lambda _e: self._accept())

        btns = ttk.Frame(self, style="Card.TFrame", padding=10)
        btns.pack(fill="x")
        ttk.Button(btns, text="清空槽位", command=self._clear).pack(side="left")
        ttk.Button(btns, text="取消", command=self.destroy).pack(side="right", padx=(6, 0))
        ttk.Button(btns, text="确定", style="Accent.TButton", command=self._accept).pack(side="right")

        self._refresh()

    def _refresh(self) -> None:
        self.tree.delete(*self.tree.get_children())
        q = self._q.get().strip().lower()
        want_cat = self._cat.get()
        hide_derived = self._hide_derived.get()
        matched = 0
        for key, zh, fg, kl in self._entries:
            if hide_derived and _DERIVED_ITEM_RE.search(key):
                continue
            if want_cat == "常用战斗道具":
                if fg not in _COMMON_COMBAT_GROUPS:
                    continue
            elif want_cat != "全部" and fg != want_cat:
                continue
            if q and q not in key.lower() and q not in zh.lower() and q not in kl.lower():
                continue
            matched += 1
            if matched <= 500:
                self.tree.insert("", "end", iid=key, text=zh, values=(kl, key))
        suffix = "（仅显示前 500 条）" if matched > 500 else ""
        self._count_lbl.configure(text=f"共 {matched} 项{suffix}")

    def _clear(self) -> None:
        self.result = ""
        self.destroy()

    def _accept(self) -> None:
        sel = self.tree.selection()
        if not sel:
            return
        self.result = sel[0]
        self.destroy()


class MapConfigEditorFrame(ttk.Frame):
    """Full 3-pane map configuration editor embedded inside ModViewerApp."""

    def __init__(self, master: tk.Misc, palette: dict[str, str], status_cb):
        super().__init__(master)
        self.p = palette
        self._set_status = status_cb
        self.session: mc.MapConfigSession | None = None
        self._stages: list[mc.StageInfo] = []
        self._stage_map: dict[str, mc.StageInfo] = {}
        self._cur_stage: mc.StageInfo | None = None
        self._unit_rows: dict[str, tuple[str, int, gb.Row]] = {}
        self._cur_unit: tuple[str, int, gb.Row] | None = None
        self._cur_person: gb.Row | None = None
        self._chest_rows: dict[str, dict[str, Any]] = {}
        self._cur_chest: dict[str, Any] | None = None

        self._build_ui()

    def load_session(self, vanilla_root: Path, mod_root: Path | None = None) -> None:
        self.session = mc.MapConfigSession(vanilla_root, mod_root)
        self._stages = self.session.stages()
        self._stage_map = {s.stage_id: s for s in self._stages}
        self._cur_stage = None
        self._cur_unit = None
        self._cur_person = None
        self._cur_chest = None
        self._refresh_stages()
        self._update_dirty_lbl()
        self._set_status(f"地图编辑器就绪：已索引 {len(self._stages)} 个战斗关卡")

    # ------------------------------------------------------------------ UI build
    def _build_ui(self) -> None:
        paned = ttk.PanedWindow(self, orient="horizontal")
        paned.pack(fill="both", expand=True)

        # ---- Pane 1: stages
        left = ttk.Frame(paned, style="Card.TFrame", padding=8)
        paned.add(left, weight=2)
        ttk.Label(left, text="关卡列表", style="Card.TLabel").pack(anchor="w")
        self.stage_search = tk.StringVar()
        self.stage_search.trace_add("write", lambda *_a: self._refresh_stages())
        ttk.Entry(left, textvariable=self.stage_search).pack(fill="x", pady=(6, 6))

        st_wrap = ttk.Frame(left, style="Card.TFrame")
        st_wrap.pack(fill="both", expand=True)
        self.stage_tree = ttk.Treeview(
            st_wrap, columns=("title", "terr"), show="tree headings", selectmode="browse"
        )
        self.stage_tree.heading("#0", text="关卡ID", anchor="w")
        self.stage_tree.heading("title", text="战斗名称", anchor="w")
        self.stage_tree.heading("terr", text="地形", anchor="w")
        self.stage_tree.column("#0", width=95, stretch=False)
        self.stage_tree.column("title", width=185)
        self.stage_tree.column("terr", width=65, stretch=False)
        sb = ttk.Scrollbar(st_wrap, orient="vertical", command=self.stage_tree.yview)
        self.stage_tree.configure(yscrollcommand=sb.set)
        self.stage_tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.stage_tree.bind("<<TreeviewSelect>>", self._on_stage_select)

        # ---- Pane 2: tactical map + units + chests on selected stage
        mid = ttk.Frame(paned, style="Card.TFrame", padding=8)
        paned.add(mid, weight=4)

        stage_bar = ttk.Frame(mid, style="Card.TFrame")
        stage_bar.pack(fill="x")
        self.stage_lbl = ttk.Label(stage_bar, text="请选择左侧关卡", style="Card.TLabel")
        self.stage_lbl.pack(side="left")
        self.only_enemies = tk.BooleanVar(value=True)
        ttk.Checkbutton(
            stage_bar, text="仅显示敌方", variable=self.only_enemies,
            command=self._refresh_stage_units,
        ).pack(side="right")

        lv_bar = ttk.Frame(mid, style="Card.TFrame")
        lv_bar.pack(fill="x", pady=(6, 6))
        ttk.Label(lv_bar, text="关卡相对等级:", style="Muted.TLabel").pack(side="left")
        self.st_rel_lv = tk.StringVar(value="0")
        ttk.Entry(lv_bar, textvariable=self.st_rel_lv, width=5).pack(side="left", padx=(4, 10))
        ttk.Label(lv_bar, text="绝对等级:", style="Muted.TLabel").pack(side="left")
        self.st_abs_lv = tk.StringVar(value="0")
        ttk.Entry(lv_bar, textvariable=self.st_abs_lv, width=5).pack(side="left", padx=(4, 8))
        ttk.Button(lv_bar, text="应用关卡等级", command=self._apply_stage_levels).pack(side="left")

        mid_paned = ttk.PanedWindow(mid, orient="vertical")
        mid_paned.pack(fill="both", expand=True)

        self.map_canvas = MapCanvasFrame(
            mid_paned,
            palette=self.p,
            on_select_unit=self._on_map_select_unit,
            on_select_chest=self._on_map_select_chest,
            on_tile_action=self._on_map_tile_action,
        )
        mid_paned.add(self.map_canvas, weight=3)

        list_panel = ttk.Frame(mid_paned, style="Card.TFrame", padding=(0, 6, 0, 0))
        mid_paned.add(list_panel, weight=2)

        ttk.Label(list_panel, text="配置单位（敌军 / 增援 / 我方）", style="Muted.TLabel").pack(anchor="w")
        u_wrap = ttk.Frame(list_panel, style="Card.TFrame")
        u_wrap.pack(fill="both", expand=True, pady=(2, 6))
        self.unit_tree = ttk.Treeview(
            u_wrap, columns=("lv", "pos", "items"), show="tree headings", selectmode="browse"
        )
        self.unit_tree.heading("#0", text="分组 / 单位", anchor="w")
        self.unit_tree.heading("lv", text="LV", anchor="w")
        self.unit_tree.heading("pos", text="坐标", anchor="w")
        self.unit_tree.heading("items", text="携带道具与掉落", anchor="w")
        self.unit_tree.column("#0", width=180)
        self.unit_tree.column("lv", width=42, stretch=False)
        self.unit_tree.column("pos", width=65, stretch=False)
        self.unit_tree.column("items", width=190)
        self.unit_tree.tag_configure("drop", foreground=self.p["added"])
        usb = ttk.Scrollbar(u_wrap, orient="vertical", command=self.unit_tree.yview)
        self.unit_tree.configure(yscrollcommand=usb.set)
        self.unit_tree.pack(side="left", fill="both", expand=True)
        usb.pack(side="right", fill="y")
        self.unit_tree.bind("<<TreeviewSelect>>", self._on_unit_select)

        ttk.Label(list_panel, text="地图宝箱（来自 Terrains/*.txt）", style="Muted.TLabel").pack(anchor="w")
        c_wrap = ttk.Frame(list_panel, style="Card.TFrame", height=110)
        c_wrap.pack(fill="x", pady=(2, 0))
        c_wrap.pack_propagate(False)
        self.chest_tree = ttk.Treeview(
            c_wrap, columns=("pos", "tid"), show="tree headings", selectmode="browse"
        )
        self.chest_tree.heading("#0", text="来源", anchor="w")
        self.chest_tree.heading("pos", text="坐标 (X, Z)", anchor="w")
        self.chest_tree.heading("tid", text="朝向 / 类型", anchor="w")
        self.chest_tree.column("#0", width=110, stretch=False)
        self.chest_tree.column("pos", width=100, stretch=False)
        self.chest_tree.column("tid", width=160)
        csb = ttk.Scrollbar(c_wrap, orient="vertical", command=self.chest_tree.yview)
        self.chest_tree.configure(yscrollcommand=csb.set)
        self.chest_tree.pack(side="left", fill="both", expand=True)
        csb.pack(side="right", fill="y")
        self.chest_tree.bind("<<TreeviewSelect>>", self._on_chest_select)

        # ---- Pane 3: editors + batch + export
        right = ttk.Frame(paned, style="Card.TFrame", padding=8)
        paned.add(right, weight=4)

        self.nb = ttk.Notebook(right)
        self.nb.pack(fill="both", expand=True)

        self._build_unit_tab()
        self._build_person_tab()
        self._build_chest_tab()
        self._build_batch_tab()

        # Bottom export bar
        exp = ttk.Frame(right, style="Card.TFrame", padding=(4, 8, 4, 0))
        exp.pack(fill="x")
        self.dirty_lbl = ttk.Label(exp, text="未改动", style="Muted.TLabel")
        self.dirty_lbl.pack(side="left")
        ttk.Button(exp, text="导出 romfs/ Mod…", style="Accent.TButton", command=self._export_romfs).pack(side="right")
        ttk.Button(exp, text="保存补丁工程…", command=self._export_project).pack(side="right", padx=(0, 8))

    def _build_unit_tab(self) -> None:
        tab = ttk.Frame(self.nb, style="Card.TFrame", padding=10)
        self.nb.add(tab, text="单位配置 (Dispos)")
        self.u_title = ttk.Label(tab, text="请在中间选择一条单位记录", style="Card.TLabel")
        self.u_title.pack(anchor="w", pady=(0, 8))

        grid = ttk.Frame(tab, style="Card.TFrame")
        grid.pack(fill="x")
        self.u_vars = {
            "lv": tk.StringVar(), "army": tk.StringVar(), "diff": tk.StringVar(),
            "x": tk.StringVar(), "z": tk.StringVar(),
            "ax": tk.StringVar(), "az": tk.StringVar(),
            "legion": tk.StringVar(), "ride": tk.StringVar(),
        }
        specs = [
            ("显式等级 (レベル):", "lv", 0, 0),
            ("阵营 (軍 0/1/3):", "army", 0, 2),
            ("难度掩码 (ノーマル):", "diff", 0, 4),
            ("配置 X:", "x", 1, 0),
            ("配置 Z:", "z", 1, 2),
            ("出现 X:", "ax", 2, 0),
            ("出现 Z:", "az", 2, 2),
            ("军团兵:", "legion", 3, 0),
            ("坐骑:", "ride", 3, 2),
        ]
        for lbl, key, r, c in specs:
            ttk.Label(grid, text=lbl, style="Muted.TLabel").grid(row=r, column=c, sticky="w", padx=(0, 4), pady=3)
            w = 16 if key in ("legion", "ride") else 7
            ttk.Entry(grid, textvariable=self.u_vars[key], width=w).grid(row=r, column=c + 1, sticky="w", padx=(0, 12), pady=3)

        ttk.Separator(tab, orient="horizontal").pack(fill="x", pady=10)
        ttk.Label(tab, text="携带道具与掉落控制（アイテム１~５ / 落下１~５）", style="Card.TLabel").pack(anchor="w", pady=(0, 6))

        self.item_vars: list[tuple[tk.StringVar, ttk.Label, tk.BooleanVar]] = []
        for idx in range(5):
            row_f = ttk.Frame(tab, style="Card.TFrame")
            row_f.pack(fill="x", pady=3)
            ttk.Label(row_f, text=f"槽位 {idx + 1}:", style="Muted.TLabel", width=7).pack(side="left")
            ivar = tk.StringVar()
            ent = ttk.Entry(row_f, textvariable=ivar, width=22)
            ent.pack(side="left", padx=(0, 6))
            lbl = ttk.Label(row_f, text="", style="Muted.TLabel", width=16)
            lbl.pack(side="left", padx=(0, 6))
            ttk.Button(row_f, text="选道具…", command=lambda i=idx: self._pick_unit_item(i)).pack(side="left", padx=(0, 8))
            dvar = tk.BooleanVar(value=False)
            ttk.Checkbutton(row_f, text="击破掉落", variable=dvar).pack(side="left")
            self.item_vars.append((ivar, lbl, dvar))

        ttk.Button(tab, text="应用单位修改", style="Accent.TButton", command=self._apply_unit_edit).pack(anchor="w", pady=(12, 0))

    def _build_person_tab(self) -> None:
        tab = ttk.Frame(self.nb, style="Card.TFrame", padding=10)
        self.nb.add(tab, text="敌人强度模板 (Person)")
        self.p_title = ttk.Label(tab, text="选中单位后自动关联其 Person.bin 模板", style="Card.TLabel")
        self.p_title.pack(anchor="w", pady=(0, 6))

        top = ttk.Frame(tab, style="Card.TFrame")
        top.pack(fill="x", pady=(0, 8))
        ttk.Label(top, text="兵种:", style="Muted.TLabel").pack(side="left")
        self.p_job_var = tk.StringVar()
        ttk.Entry(top, textvariable=self.p_job_var, width=22).pack(side="left", padx=(4, 10))
        ttk.Label(top, text="相对成长:", style="Muted.TLabel").pack(side="left")
        self.p_rel_g = tk.StringVar()
        ttk.Entry(top, textvariable=self.p_rel_g, width=5).pack(side="left", padx=(4, 10))
        ttk.Label(top, text="固定成长:", style="Muted.TLabel").pack(side="left")
        self.p_fix_g = tk.StringVar()
        ttk.Entry(top, textvariable=self.p_fix_g, width=5).pack(side="left", padx=(4, 10))

        # 9-stat matrix
        mat = ttk.Frame(tab, style="Card.TFrame")
        mat.pack(fill="x", pady=4)
        ttk.Label(mat, text="属性", style="Muted.TLabel", width=6).grid(row=0, column=0, sticky="w")
        for c, (_, g_lbl) in enumerate(mc.DIFF_GROUPS, start=1):
            ttk.Label(mat, text=g_lbl, style="Muted.TLabel", width=8).grid(row=0, column=c, padx=3, pady=2)

        self.p_stat_vars: dict[tuple[str, str], tk.StringVar] = {}
        for r, (sk, s_lbl) in enumerate(mc.STAT_FIELDS, start=1):
            ttk.Label(mat, text=s_lbl, style="Card.TLabel").grid(row=r, column=0, sticky="w", pady=2)
            for c, (suf, _) in enumerate(mc.DIFF_GROUPS, start=1):
                v = tk.StringVar()
                self.p_stat_vars[(sk, suf)] = v
                ttk.Entry(mat, textvariable=v, width=7).grid(row=r, column=c, padx=3, pady=2)

        extra = ttk.Frame(tab, style="Card.TFrame")
        extra.pack(fill="x", pady=(8, 0))
        ttk.Label(extra, text="模板掉落 (逗号分隔 IID_*):", style="Muted.TLabel").pack(anchor="w")
        self.p_drops_var = tk.StringVar()
        ttk.Entry(extra, textvariable=self.p_drops_var).pack(fill="x", pady=(2, 6))
        ttk.Label(extra, text="强制特技 (逗号分隔 SID_*):", style="Muted.TLabel").pack(anchor="w")
        self.p_skills_var = tk.StringVar()
        ttk.Entry(extra, textvariable=self.p_skills_var).pack(fill="x", pady=(2, 6))

        ttk.Button(tab, text="应用角色模板修改", style="Accent.TButton", command=self._apply_person_edit).pack(anchor="w", pady=(6, 0))

    def _build_chest_tab(self) -> None:
        tab = ttk.Frame(self.nb, style="Card.TFrame", padding=10)
        self.nb.add(tab, text="地图宝箱 (Terrains)")
        ttk.Label(
            tab,
            text="说明：可修改当前关卡子图 (submap) 的宝箱坐标与朝向；基础地图固有宝箱仅只读展示。\n"
                 "（注：宝箱内发放的物品存储在关卡脚本 Script/bmap/*.bin.zst 中，不在 Terrains/*.txt 内）",
            style="Muted.TLabel", justify="left", wraplength=480,
        ).pack(anchor="w", pady=(0, 10))

        self.c_info = ttk.Label(tab, text="当前未选中子图宝箱（填写下方坐标可直接新增）", style="Card.TLabel")
        self.c_info.pack(anchor="w", pady=(0, 8))

        form = ttk.Frame(tab, style="Card.TFrame")
        form.pack(fill="x")
        ttk.Label(form, text="X:", style="Muted.TLabel").grid(row=0, column=0, sticky="w")
        self.c_x = tk.StringVar(value="0")
        ttk.Entry(form, textvariable=self.c_x, width=7).grid(row=0, column=1, padx=(4, 12))
        ttk.Label(form, text="Z:", style="Muted.TLabel").grid(row=0, column=2, sticky="w")
        self.c_z = tk.StringVar(value="0")
        ttk.Entry(form, textvariable=self.c_z, width=7).grid(row=0, column=3, padx=(4, 12))
        ttk.Label(form, text="朝向类型:", style="Muted.TLabel").grid(row=0, column=4, sticky="w")
        self.c_tid = tk.StringVar(value="TID_宝箱_下")
        ttk.Combobox(form, textvariable=self.c_tid, state="readonly", width=14, values=mc.CHEST_TIDS).grid(
            row=0, column=5, padx=(4, 0)
        )

        btns = ttk.Frame(tab, style="Card.TFrame")
        btns.pack(fill="x", pady=(14, 0))
        ttk.Button(btns, text="新增宝箱", style="Accent.TButton", command=self._add_chest).pack(side="left")
        ttk.Button(btns, text="更新选中宝箱", command=self._update_chest).pack(side="left", padx=(8, 0))
        ttk.Button(btns, text="删除选中宝箱", command=self._delete_chest).pack(side="left", padx=(8, 0))

    def _build_batch_tab(self) -> None:
        tab = ttk.Frame(self.nb, style="Card.TFrame", padding=10)
        self.nb.add(tab, text="批量调强与掉落预设")

        self.b_scope = tk.StringVar(value="current")
        sc_f = ttk.Frame(tab, style="Card.TFrame")
        sc_f.pack(fill="x", pady=(0, 8))
        ttk.Label(sc_f, text="作用范围:", style="Card.TLabel").pack(side="left")
        ttk.Radiobutton(sc_f, text="仅当前关卡", value="current", variable=self.b_scope).pack(side="left", padx=8)
        ttk.Radiobutton(sc_f, text="全部 138 个关卡", value="all", variable=self.b_scope).pack(side="left")

        g = ttk.Frame(tab, style="Card.TFrame")
        g.pack(fill="x", pady=4)
        self.b_lv = tk.StringVar(value="0")
        self.b_add = tk.StringVar(value="0")
        self.b_scale = tk.StringVar(value="1.0")
        ttk.Label(g, text="关卡与敌兵等级偏移 (+/-):", style="Muted.TLabel").grid(row=0, column=0, sticky="w", pady=4)
        ttk.Entry(g, textvariable=self.b_lv, width=8).grid(row=0, column=1, sticky="w", padx=8)
        ttk.Label(g, text="敌将模板基础全属性加值 (+/-):", style="Muted.TLabel").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Entry(g, textvariable=self.b_add, width=8).grid(row=1, column=1, sticky="w", padx=8)
        ttk.Label(g, text="非零模板属性倍率 (如 1.25):", style="Muted.TLabel").grid(row=2, column=0, sticky="w", pady=4)
        ttk.Entry(g, textvariable=self.b_scale, width=8).grid(row=2, column=1, sticky="w", padx=8)

        self.b_drop_mode = tk.StringVar(value="none")
        dm_f = ttk.Frame(tab, style="Card.TFrame")
        dm_f.pack(fill="x", pady=6)
        ttk.Label(dm_f, text="已有道具掉落:", style="Muted.TLabel").pack(side="left")
        for val, lbl in (("none", "不变"), ("first", "首格掉落"), ("all", "全部道具掉落")):
            ttk.Radiobutton(dm_f, text=lbl, value=val, variable=self.b_drop_mode).pack(side="left", padx=6)

        ad_f = ttk.Frame(tab, style="Card.TFrame")
        ad_f.pack(fill="x", pady=6)
        ttk.Label(ad_f, text="无掉落敌军额外追加掉落物:", style="Muted.TLabel").pack(side="left")
        self.b_add_drop = tk.StringVar()
        ttk.Entry(ad_f, textvariable=self.b_add_drop, width=20).pack(side="left", padx=6)
        ttk.Button(ad_f, text="选道具…", command=self._pick_batch_drop).pack(side="left")

        ttk.Button(tab, text="执行批量预设", style="Accent.TButton", command=self._run_batch).pack(anchor="w", pady=(12, 0))

    # ------------------------------------------------------------------ refresh & actions
    def _refresh_stages(self) -> None:
        self.stage_tree.delete(*self.stage_tree.get_children())
        q = self.stage_search.get().strip().lower()
        for st in self._stages:
            if q and q not in f"{st.stage_id} {st.title} {st.dispos_name} {st.terrain_name}".lower():
                continue
            self.stage_tree.insert("", "end", iid=st.stage_id, text=st.stage_id, values=(st.title, st.terrain_name))

    def _refresh_map_canvas(self) -> None:
        sel_unit = (self._cur_unit[0], self._cur_unit[1]) if self._cur_unit else None
        self.map_canvas.set_data(
            self.session,
            self._cur_stage,
            only_enemies=self.only_enemies.get(),
            selected_unit=sel_unit,
            selected_chest=self._cur_chest,
        )

    def _on_stage_select(self, _e=None) -> None:
        sel = self.stage_tree.selection()
        if not sel or not self.session:
            return
        st = self._stage_map.get(sel[0])
        if st is None:
            return
        self._cur_stage = st
        self._cur_unit = None
        self._cur_person = None
        self._cur_chest = None
        self.stage_lbl.configure(text=f"{st.stage_id} · {st.title} ({st.dispos_name} / {st.terrain_name})")
        self.st_rel_lv.set(str(st.rel_level))
        self.st_abs_lv.set(str(st.abs_level))
        self._refresh_stage_units(redraw_map=False)
        self._refresh_stage_chests(redraw_map=False)
        self._refresh_map_canvas()

    def _refresh_stage_units(self, *, redraw_map: bool = True) -> None:
        self.unit_tree.delete(*self.unit_tree.get_children())
        self._unit_rows.clear()
        st = self._cur_stage
        if not st or not self.session:
            if redraw_map:
                self._refresh_map_canvas()
            return
        only_en = self.only_enemies.get()
        cur_uid = f"U:{self._cur_unit[0]}:{self._cur_unit[1]}" if self._cur_unit else None
        for grp in self.session.dispos_groups(st):
            gid = f"G:{grp.name}"
            inserted_grp = False
            for r_idx, row in enumerate(grp.rows):
                army = row.values.get("軍", 0)
                if only_en and army != 1:
                    continue
                if not inserted_grp:
                    self.unit_tree.insert("", "end", iid=gid, text=grp.name, open=True)
                    inserted_grp = True
                pid = row.values.get("個人", "")
                pname = self.session.catalog.person_name(pid) if pid else "(空位)"
                lv = row.values.get("レベル", 0)
                pos = f"({row.values.get('配置X', 0)}, {row.values.get('配置Z', 0)})"
                items_txt = []
                has_drop = False
                for ik, dk in mc.ITEM_SLOTS:
                    it = row.values.get(ik, "")
                    if it:
                        dr = bool(row.values.get(dk, 0))
                        has_drop = has_drop or dr
                        iname = self.session.catalog.item_name(it)
                        items_txt.append(f"{iname}{'[掉]' if dr else ''}")
                uid = f"U:{grp.name}:{r_idx}"
                self._unit_rows[uid] = (grp.name, r_idx, row)
                self.unit_tree.insert(
                    gid, "end", iid=uid,
                    text=f"{pname} ({mc.ARMY_LABELS.get(army, army)})",
                    values=(lv, pos, " / ".join(items_txt)),
                    tags=("drop",) if has_drop else (),
                )
        if cur_uid and cur_uid in self._unit_rows:
            self.unit_tree.selection_set(cur_uid)
            self.unit_tree.see(cur_uid)
        if redraw_map:
            self._refresh_map_canvas()

    def _refresh_stage_chests(self, *, redraw_map: bool = True) -> None:
        self.chest_tree.delete(*self.chest_tree.get_children())
        self._chest_rows.clear()
        st = self._cur_stage
        if not st or not self.session:
            if redraw_map:
                self._refresh_map_canvas()
            return
        sub_c, base_c = self.session.stage_chests(st)
        for i, c in enumerate(sub_c):
            cid = f"SC:{i}"
            self._chest_rows[cid] = {"editable": True, **c}
            self.chest_tree.insert("", "end", iid=cid, text="子图可编辑", values=(f"({c['x']}, {c['z']})", c["tid"]))
        for i, c in enumerate(base_c):
            cid = f"BC:{i}"
            self._chest_rows[cid] = {"editable": False, **c}
            self.chest_tree.insert("", "end", iid=cid, text="基础地图", values=(f"({c['x']}, {c['z']})", c["tid"]))
        if redraw_map:
            self._refresh_map_canvas()

    def _on_unit_select(self, _e=None) -> None:
        sel = self.unit_tree.selection()
        if not sel or sel[0] not in self._unit_rows or not self.session:
            return
        gname, r_idx, row = self._unit_rows[sel[0]]
        self._cur_unit = (gname, r_idx, row)
        pid = row.values.get("個人", "")
        pname = self.session.catalog.person_name(pid) if pid else "(空位)"
        self.u_title.configure(text=f"{gname}[{r_idx}] · {pname} ({pid})")
        self.u_vars["lv"].set(str(row.values.get("レベル", 0)))
        self.u_vars["army"].set(str(row.values.get("軍", 0)))
        self.u_vars["diff"].set(str(row.values.get("ノーマル", 0)))
        self.u_vars["x"].set(str(row.values.get("配置X", 0)))
        self.u_vars["z"].set(str(row.values.get("配置Z", 0)))
        self.u_vars["ax"].set(str(row.values.get("出現X", 0)))
        self.u_vars["az"].set(str(row.values.get("出現Z", 0)))
        self.u_vars["legion"].set(str(row.values.get("軍団兵", "")))
        self.u_vars["ride"].set(str(row.values.get("乗り物", "")))

        for (ik, dk), (ivar, lbl, dvar) in zip(mc.ITEM_SLOTS, self.item_vars):
            it = row.values.get(ik, "")
            ivar.set(it)
            lbl.configure(text=self.session.catalog.item_name(it) if it else "")
            dvar.set(bool(row.values.get(dk, 0)))

        # Populate linked Person.bin template
        prow = self.session.person_row(pid)
        self._cur_person = prow
        if prow is None:
            self.p_title.configure(text=f"{pid or '(无 PID)'}：在 Person.bin 中未找到对应条目")
            return
        self.p_title.configure(text=f"{pid} · {pname}")
        self.p_job_var.set(prow.values.get("兵種", ""))
        self.p_rel_g.set(str(prow.values.get("相対成長", 0)))
        self.p_fix_g.set(str(prow.values.get("固定成長", 0)))
        for sk, _ in mc.STAT_FIELDS:
            for suf, _ in mc.DIFF_GROUPS:
                self.p_stat_vars[(sk, suf)].set(str(prow.values.get(sk + suf, 0)))
        self.p_drops_var.set(", ".join(prow.values.get("落下アイテム", [])))
        self.p_skills_var.set(", ".join(prow.values.get("強制スキル", [])))
        self._refresh_map_canvas()

    def _on_chest_select(self, _e=None) -> None:
        sel = self.chest_tree.selection()
        if not sel or sel[0] not in self._chest_rows:
            return
        c = self._chest_rows[sel[0]]
        self._cur_chest = c
        self.c_x.set(str(c["x"]))
        self.c_z.set(str(c["z"]))
        if c["tid"] in mc.CHEST_TIDS:
            self.c_tid.set(c["tid"])
        kind_txt = "子图宝箱（可编辑/删除）" if c["editable"] else "基础地图固有宝箱（只读）"
        self.c_info.configure(text=f"{kind_txt} · ({c['x']}, {c['z']}) {c['tid']}")
        self._refresh_map_canvas()

    def _on_map_select_unit(self, gname: str, r_idx: int) -> None:
        uid = f"U:{gname}:{r_idx}"
        if uid not in self._unit_rows:
            return
        self.unit_tree.selection_set(uid)
        self.unit_tree.see(uid)
        self._on_unit_select()
        self.nb.select(0)

    def _on_map_select_chest(self, chest: dict[str, Any]) -> None:
        is_sub = chest.get("source") == "submap"
        target_cid: str | None = None
        for cid, row in self._chest_rows.items():
            if is_sub and row.get("editable") and row.get("under_index") == chest.get("under_index"):
                target_cid = cid
                break
            if not is_sub and not row.get("editable") and row.get("x") == chest.get("x") and row.get("z") == chest.get("z"):
                target_cid = cid
                break
        if target_cid is not None:
            self.chest_tree.selection_set(target_cid)
            self.chest_tree.see(target_cid)
            self._on_chest_select()
            self.nb.select(2)

    def _on_map_tile_action(self, mode: str, x: int, z: int) -> None:
        if not self.session or not self._cur_stage:
            return
        if mode == "move_unit":
            if not self._cur_unit:
                messagebox.showinfo("提示", "请先选中一个单位，再点击地图移动其坐标。")
                return
            gname, r_idx, row = self._cur_unit
            row.values["配置X"] = x
            row.values["配置Z"] = z
            self.u_vars["x"].set(str(x))
            self.u_vars["z"].set(str(z))
            self.session.mark_bin_dirty(f"Dispos/{self._cur_stage.dispos_name}.bin")
            self._refresh_stage_units()
            self._update_dirty_lbl()
            self._set_status(f"已将 {gname}[{r_idx}] 移动到 ({x}, {z})")
        elif mode == "move_chest":
            if not self._cur_chest or not self._cur_chest.get("editable"):
                messagebox.showinfo("提示", "请先选中一个「子图可编辑」宝箱，再点击地图移动。")
                return
            tid = self.c_tid.get() or self._cur_chest["tid"]
            under_idx = self._cur_chest["under_index"]
            self.session.update_chest(self._cur_stage, under_idx, x, z, tid)
            self.c_x.set(str(x))
            self.c_z.set(str(z))
            self._cur_chest = {"editable": True, "tid": tid, "x": x, "z": z, "under_index": under_idx}
            self._refresh_stage_chests()
            self._select_chest_by_under_index(under_idx)
            self._update_dirty_lbl()
            self._set_status(f"已将子图宝箱移动到 ({x}, {z})")
        elif mode == "place_chest":
            tid = self.c_tid.get() or mc.CHEST_TIDS[1]
            self.session.add_chest(self._cur_stage, x, z, tid)
            self.c_x.set(str(x))
            self.c_z.set(str(z))
            self._refresh_stage_chests(redraw_map=False)
            sub_ids = [cid for cid, row in self._chest_rows.items() if row.get("editable")]
            if sub_ids:
                last_cid = sub_ids[-1]
                self.chest_tree.selection_set(last_cid)
                self.chest_tree.see(last_cid)
                self._on_chest_select()
            else:
                self._refresh_map_canvas()
            self.nb.select(2)
            self._update_dirty_lbl()
            self._set_status(f"已在 ({x}, {z}) 放置宝箱 {tid}")

    def _select_chest_by_under_index(self, under_index: int) -> None:
        for cid, row in self._chest_rows.items():
            if row.get("editable") and row.get("under_index") == under_index:
                self.chest_tree.selection_set(cid)
                self.chest_tree.see(cid)
                self._on_chest_select()
                return

    def _pick_unit_item(self, slot_idx: int) -> None:
        if not self.session:
            return
        dlg = ItemPickerDialog(self, f"选择槽位 {slot_idx + 1} 道具", self.session.catalog.item_entries, self.p)
        self.wait_window(dlg)
        if dlg.result is not None:
            ivar, lbl, _ = self.item_vars[slot_idx]
            ivar.set(dlg.result)
            lbl.configure(text=self.session.catalog.item_name(dlg.result) if dlg.result else "")

    def _pick_batch_drop(self) -> None:
        if not self.session:
            return
        dlg = ItemPickerDialog(self, "选择追加掉落道具", self.session.catalog.item_entries, self.p)
        self.wait_window(dlg)
        if dlg.result is not None:
            self.b_add_drop.set(dlg.result)

    def _apply_stage_levels(self) -> None:
        if not self.session or not self._cur_stage:
            return
        try:
            rel_lv = int(self.st_rel_lv.get())
            abs_lv = int(self.st_abs_lv.get())
        except ValueError:
            messagebox.showerror("输入错误", "关卡等级必须为整数。")
            return
        self.session.set_stage_levels(self._cur_stage, rel_lv, abs_lv)
        self._update_dirty_lbl()
        self._set_status(f"已更新 {self._cur_stage.stage_id} 关卡等级")

    def _apply_unit_edit(self) -> None:
        if not self.session or not self._cur_stage or not self._cur_unit:
            return
        _, _, row = self._cur_unit
        try:
            row.values["レベル"] = max(0, min(99, int(self.u_vars["lv"].get())))
            row.values["軍"] = int(self.u_vars["army"].get())
            row.values["ノーマル"] = int(self.u_vars["diff"].get())
            row.values["配置X"] = int(self.u_vars["x"].get())
            row.values["配置Z"] = int(self.u_vars["z"].get())
            row.values["出現X"] = int(self.u_vars["ax"].get())
            row.values["出現Z"] = int(self.u_vars["az"].get())
        except ValueError:
            messagebox.showerror("输入错误", "等级、阵营与坐标必须为整数。")
            return
        row.values["軍団兵"] = self.u_vars["legion"].get().strip()
        row.values["乗り物"] = self.u_vars["ride"].get().strip()
        for (ik, dk), (ivar, lbl, dvar) in zip(mc.ITEM_SLOTS, self.item_vars):
            it = ivar.get().strip()
            row.values[ik] = it
            row.values[dk] = 1 if (it and dvar.get()) else 0
            lbl.configure(text=self.session.catalog.item_name(it) if it else "")
        self.session.mark_bin_dirty(f"Dispos/{self._cur_stage.dispos_name}.bin")
        self._refresh_stage_units()
        self._update_dirty_lbl()
        self._set_status(f"已更新单位 {row.values.get('個人', '')} 的配置与道具")

    def _apply_person_edit(self) -> None:
        if not self.session or self._cur_person is None:
            return
        prow = self._cur_person
        try:
            prow.values["相対成長"] = int(self.p_rel_g.get())
            prow.values["固定成長"] = int(self.p_fix_g.get())
            for sk, _ in mc.STAT_FIELDS:
                for suf, _ in mc.DIFF_GROUPS:
                    prow.values[sk + suf] = int(self.p_stat_vars[(sk, suf)].get())
        except ValueError:
            messagebox.showerror("输入错误", "属性和成长数值必须为整数。")
            return
        prow.values["兵種"] = self.p_job_var.get().strip()
        prow.values["落下アイテム"] = [x.strip() for x in self.p_drops_var.get().split(",") if x.strip()]
        prow.values["強制スキル"] = [x.strip() for x in self.p_skills_var.get().split(",") if x.strip()]
        self.session.mark_bin_dirty("Person.bin")
        self._update_dirty_lbl()
        self._set_status(f"已更新模板 {prow.key} 的强度/技能/掉落")

    def _add_chest(self) -> None:
        if not self.session or not self._cur_stage:
            return
        try:
            x, z = int(self.c_x.get()), int(self.c_z.get())
            self.session.add_chest(self._cur_stage, x, z, self.c_tid.get())
        except Exception as exc:
            messagebox.showerror("添加宝箱失败", str(exc))
            return
        self._refresh_stage_chests()
        self._update_dirty_lbl()
        self._set_status(f"已在 ({x}, {z}) 添加宝箱 {self.c_tid.get()}")

    def _update_chest(self) -> None:
        if not self.session or not self._cur_stage or not self._cur_chest:
            return
        if not self._cur_chest.get("editable"):
            messagebox.showinfo("提示", "基础地图固有宝箱暂为只读；请直接选中子图宝箱或点击「新增宝箱」。")
            return
        try:
            x, z = int(self.c_x.get()), int(self.c_z.get())
            self.session.update_chest(self._cur_stage, self._cur_chest["under_index"], x, z, self.c_tid.get())
        except Exception as exc:
            messagebox.showerror("更新宝箱失败", str(exc))
            return
        self._refresh_stage_chests()
        self._update_dirty_lbl()
        self._set_status(f"已更新宝箱 -> ({x}, {z}) {self.c_tid.get()}")

    def _delete_chest(self) -> None:
        if not self.session or not self._cur_stage or not self._cur_chest:
            return
        if not self._cur_chest.get("editable"):
            messagebox.showinfo("提示", "基础地图固有宝箱暂不支持直接删除。")
            return
        self.session.remove_chest(self._cur_stage, self._cur_chest["under_index"])
        self._cur_chest = None
        self._refresh_stage_chests()
        self._update_dirty_lbl()
        self._set_status("已删除选中的子图宝箱")

    def _run_batch(self) -> None:
        if not self.session:
            return
        try:
            lv_d = int(self.b_lv.get())
            st_add = int(self.b_add.get())
            st_scale = float(self.b_scale.get())
        except ValueError:
            messagebox.showerror("输入错误", "等级、属性加值需为整数，倍率需为数字。")
            return
        stage_ids = None
        if self.b_scope.get() == "current":
            if not self._cur_stage:
                messagebox.showinfo("提示", "请先在左侧选择一个关卡。")
                return
            stage_ids = [self._cur_stage.stage_id]
        rep = self.session.apply_preset(
            stage_ids,
            level_delta=lv_d, stat_add=st_add, stat_scale=st_scale,
            drop_mode=self.b_drop_mode.get(), add_drop_item=self.b_add_drop.get().strip(),
        )
        if self._cur_stage:
            self._refresh_stage_units()
            self.st_rel_lv.set(str(self._cur_stage.rel_level))
            self.st_abs_lv.set(str(self._cur_stage.abs_level))
        if self._cur_unit:
            self._on_unit_select()
        self._update_dirty_lbl()
        msg = (
            f"批量处理完成：关卡 {rep['stages']} 个，扫描敌兵 {rep['enemies']} 名，"
            f"调整模板 {rep['persons_tuned']} 个，新增掉落 {rep['drops_set']} 处"
        )
        self._set_status(msg)
        messagebox.showinfo("批量预设完成", msg)

    def _update_dirty_lbl(self) -> None:
        if not self.session:
            self.dirty_lbl.configure(text="未加载")
            return
        nb, nt = self.session.dirty_summary()
        self.dirty_lbl.configure(text=f"待导出改动：{nb} 个 .bin 表 · {nt} 个地形文件")

    def _export_project(self) -> None:
        if not self.session:
            return
        dest = filedialog.askdirectory(title="选择补丁工程保存目录")
        if not dest:
            return
        try:
            manifest = self.session.export_project(Path(dest))
        except Exception as exc:
            self._set_status(f"导出补丁工程失败：{exc}")
            messagebox.showerror("导出补丁工程失败", str(exc), parent=self)
            return
        self._set_status(f"已导出补丁工程 -> {dest}")
        messagebox.showinfo(
            "导出成功",
            f"已生成补丁工程：\nGameData 补丁：{len(manifest['gamedata_patches'])} 个\n地形补丁：{len(manifest['terrain_patches'])} 个",
            parent=self,
        )

    def _export_romfs(self) -> None:
        if not self.session:
            return
        dest = filedialog.askdirectory(title="选择导出 romfs/ Mod 目录")
        if not dest:
            return
        out_dir = Path(dest)
        if out_dir.name != "romfs":
            out_dir = out_dir / "romfs"
        try:
            counts = self.session.export_romfs(out_dir)
        except Exception as exc:
            self._set_status(f"导出 romfs Mod 失败：{exc}")
            messagebox.showerror("导出 romfs Mod 失败", str(exc), parent=self)
            return
        self._set_status(f"已导出 romfs Mod -> {out_dir}")
        messagebox.showinfo(
            "导出成功",
            f"已导出到：{out_dir}\nGameData：{counts['gamedata']} 个\n地形：{counts['terrains']} 个\n基础 Mod 文件：{counts.get('copied_mod_files', 0)} 个",
            parent=self,
        )
