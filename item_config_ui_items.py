"""item_config_ui_items.py - Main item list, property tabs, raw fields, and CRUD UI mixin."""
from __future__ import annotations

import re
import tkinter as tk
from tkinter import messagebox, simpledialog, ttk
from typing import Any

import game_assets as ga
import gamedata_bin as gb
import item_config as ic
import mod_ref_ui as guard_ui
from mod_ref_ui import build_ref_tree_and_raw_tab
from mod_ui_theme import (
    ModernTabs,
    ScrollablePanel,
    ScrolledTreeview,
    SectionCard,
    build_fonts,
    style_text_widget,
)
from mod_ui_widgets import (
    ItemPickerDialog,
    SkillPickerDialog,
    build_entry_grid,
    filter_raw_fields_tree,
    format_code_combo as _format_code_combo,
    parse_code_combo as _parse_code_combo,
    render_icon_preview,
)

_DERIVED_ITEM_RE = re.compile(r"(＋[０-９0-9]+|_チュートリアル|_SC\d+|_SCXX|_P\d+$)")


class ItemMainTabUiMixin:
    """Main Item.bin browser, property cards, raw-field tab, icons, and item CRUD actions."""

    def _reset_item_filters(self, *, keep_iid: str | None = None) -> None:
        self._suppress_search_trace = True
        try:
            self._item_cat.set("全部")
            self._hide_derived.set(False)
            self._item_q.set("")
        finally:
            self._suppress_search_trace = False
        self._refresh_item_list(keep_iid=keep_iid)

    def select_item_by_id(self, iid: str) -> bool:
        """Locate and select an item row by IID (switching to items subview and clearing filters if hidden)."""
        if not self.session or not iid:
            return False
        tbl = self.session.items_table()
        idx = next((i for i, r in enumerate(tbl.rows) if r.key == iid), None)
        if idx is None:
            return False
        if self._cur_item_idx == idx:
            if self._subview.get() != "items":
                self._subview.set("items")
                self._on_subview_change()
            tree_iid = f"I:{idx}"
            if not self.item_tree.exists(tree_iid):
                self._reset_item_filters(keep_iid=tree_iid)
            if self.item_tree.exists(tree_iid):
                self._suppress_select_guard = True
                try:
                    self.item_tree.selection_set(tree_iid)
                    self.item_tree.focus(tree_iid)
                    self.item_tree.see(tree_iid)
                finally:
                    self._suppress_select_guard = False
            return True
        if not self._guard_item_switch_draft(f"切换至道具 {iid}"):
            return False
        if self._subview.get() != "items":
            self._subview.set("items")
            self._on_subview_change()
        tree_iid = f"I:{idx}"
        if not self.item_tree.exists(tree_iid):
            self._reset_item_filters(keep_iid=tree_iid)
        if not self.item_tree.exists(tree_iid):
            return False
        self._suppress_select_guard = True
        try:
            self.item_tree.selection_set(tree_iid)
            self.item_tree.focus(tree_iid)
            self.item_tree.see(tree_iid)
        finally:
            self._suppress_select_guard = False
        self._cur_item_idx = idx
        self._populate_item_form(idx)
        return True

    def _build_items_pane(self) -> None:
        left = ttk.Frame(self._items_pane, style="Section.TFrame", padding=10)
        self._items_pane.add(left, weight=3)

        f1 = ttk.Frame(left, style="Card.TFrame")
        f1.pack(fill="x")
        ttk.Label(f1, text="搜索:", style="Muted.TLabel").pack(side="left")
        self._item_q = tk.StringVar()
        self._item_q.trace_add("write", lambda *_a: None if self._suppress_search_trace else self._refresh_item_list())
        ttk.Entry(f1, textvariable=self._item_q).pack(side="left", fill="x", expand=True, padx=(6, 8))

        self._item_cat = tk.StringVar(value="全部")
        cb = ttk.Combobox(
            f1, textvariable=self._item_cat, state="readonly", width=15,
            values=ic.ITEM_FILTER_CATEGORIES,
        )
        cb.pack(side="left")
        cb.bind("<<ComboboxSelected>>", lambda _e: self._refresh_item_list())

        f2 = ttk.Frame(left, style="Card.TFrame")
        f2.pack(fill="x", pady=(6, 8))
        self._hide_derived = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            f2, text="隐藏锻造(+1~+9)/教程/关卡衍生", variable=self._hide_derived,
            command=self._refresh_item_list,
        ).pack(side="left")
        self._item_count_lbl = ttk.Label(f2, text="", style="Muted.TLabel")
        self._item_count_lbl.pack(side="right")

        twrap = ScrolledTreeview(
            left, columns=("kind", "stats", "status", "iid"), show="tree headings", selectmode="browse"
        )
        twrap.pack(fill="both", expand=True)
        self.item_tree = twrap.tree
        self.item_tree.heading("#0", text="道具名称", anchor="w")
        self.item_tree.heading("kind", text="类型", anchor="w")
        self.item_tree.heading("stats", text="威/耐/价", anchor="w")
        self.item_tree.heading("status", text="来源", anchor="w")
        self.item_tree.heading("iid", text="内部编号", anchor="w")
        self.item_tree.column("#0", width=135, minwidth=95)
        self.item_tree.column("kind", width=66, minwidth=55, stretch=False)
        self.item_tree.column("stats", width=92, minwidth=75, stretch=False)
        self.item_tree.column("status", width=58, minwidth=50, stretch=False)
        self.item_tree.column("iid", width=135, minwidth=95)
        self.item_tree.tag_configure("mod_added", foreground=self.p["added"])
        self.item_tree.tag_configure("mod_modified", foreground=self.p["modified"])
        self.item_tree.tag_configure("edited", foreground=self.p.get("edited", "#68b5ff"))
        self.item_tree.bind("<<TreeviewSelect>>", self._on_item_select)

        # Right: editor
        right = ttk.Frame(self._items_pane, style="Section.TFrame", padding=10)
        self._items_pane.add(right, weight=5)
        self._items_sash_set = False
        self._items_pane.bind("<Configure>", self._init_items_sash, add="+")

        hdr = ttk.Frame(right, style="Card.TFrame")
        hdr.pack(fill="x", pady=(0, 6))
        self._item_icon_canvas = tk.Canvas(
            hdr,
            width=48,
            height=48,
            bg=self.p.get("canvas_bg", self.p["card"]),
            highlightthickness=1,
            highlightbackground=self.p["border"],
            bd=0,
        )
        self._item_icon_canvas.pack(side="left", padx=(0, 10))
        title_box = ttk.Frame(hdr, style="Card.TFrame")
        title_box.pack(side="left", fill="x", expand=True)
        self.i_title = ttk.Label(title_box, text="请在左侧选择一条道具记录", style="Title.TLabel")
        self.i_title.pack(anchor="w")
        self._item_icon_meta_lbl = ttk.Label(title_box, text="游戏内图标: 未选择道具", style="Muted.TLabel")
        self._item_icon_meta_lbl.pack(anchor="w")
        ttk.Button(hdr, text="指定 RomFS…", style="Small.TButton", command=self._pick_romfs_dir).pack(
            side="right", padx=(8, 0)
        )

        act = ttk.Frame(right, style="Card.TFrame")
        act.pack(fill="x", pady=(0, 8))
        ttk.Button(act, text="应用修改", style="Accent.TButton", command=self._apply_item_edit).pack(side="left")
        ttk.Button(act, text="复制新增…", style="Small.TButton", command=self._clone_item).pack(side="left", padx=(6, 0))
        ttk.Button(act, text="撤销修改", style="Small.TButton", command=lambda: self._revert_item(False)).pack(side="left", padx=(6, 0))
        ttk.Button(act, text="恢复原版", style="Small.TButton", command=lambda: self._revert_item(True)).pack(side="left", padx=(6, 0))
        ttk.Button(act, text="删除新增", style="Small.TButton", command=self._delete_item).pack(side="right")

        self.i_nb = ModernTabs(right)
        self.i_nb.pack(fill="both", expand=True)

        self.i_vars: dict[str, tk.StringVar] = {}
        self.i_flag_vars: dict[int, tk.BooleanVar] = {}
        self._cur_legion_lid: str | None = None
        self._legion_vars: dict[str, tk.StringVar] = {}
        self._cur_art_sid: str | None = None
        self._art_vars: dict[str, tk.StringVar] = {}
        self._build_item_main_tab()
        self._build_item_linked_tab()
        self._build_item_raw_tab()

    def _init_items_sash(self, event: tk.Event) -> None:
        if not self._items_sash_set and event.width > 600:
            self._items_sash_set = True
            try:
                self._items_pane.sashpos(0, max(360, int(event.width * 0.36)))
            except tk.TclError:
                pass

    def _build_item_main_tab(self) -> None:
        tab = ttk.Frame(self.i_nb, style="TFrame")
        self.i_nb.add(tab, text="属性与数值配置")

        jump_bar = ttk.Frame(tab, style="Card.TFrame", padding=(8, 6))
        jump_bar.pack(fill="x")
        ttk.Label(jump_bar, text="快速定位:", style="Muted.TLabel").pack(side="left", padx=(0, 8))

        scroll = ScrollablePanel(tab, style="TFrame", padding=8, palette=self.p)
        scroll.pack(fill="both", expand=True)
        body = scroll.body

        # Card 1: 文本与分类
        c_basic = SectionCard(body, "基础文本与分类", subtitle="名称 / 说明 / 主分类与用途")
        c_basic.pack(fill="x", pady=(0, 10))
        basic_in = c_basic.content

        txt_box = ttk.Frame(basic_in, style="Card.TFrame")
        txt_box.pack(fill="x", pady=(0, 8))
        ttk.Label(txt_box, text="名称键:", style="Muted.TLabel").grid(row=0, column=0, sticky="w", pady=4)
        ttk.Entry(txt_box, textvariable=self._var("名前"), width=15).grid(row=0, column=1, sticky="we", padx=(4, 10), pady=4)
        ttk.Label(txt_box, text="中文名称:", style="Muted.TLabel").grid(row=0, column=2, sticky="w", pady=4)
        self._name_zh_var = tk.StringVar()
        ttk.Entry(txt_box, textvariable=self._name_zh_var, width=15).grid(row=0, column=3, sticky="we", padx=(4, 0), pady=4)

        ttk.Label(txt_box, text="说明键:", style="Muted.TLabel").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Entry(txt_box, textvariable=self._var("ヘルプ"), width=15).grid(row=1, column=1, sticky="we", padx=(4, 10), pady=4)
        ttk.Label(txt_box, text="名称参数:", style="Muted.TLabel").grid(row=1, column=2, sticky="w", pady=4)
        ttk.Entry(txt_box, textvariable=self._var("引数"), width=15).grid(row=1, column=3, sticky="we", padx=(4, 0), pady=4)

        ttk.Label(txt_box, text="说明参数:", style="Muted.TLabel").grid(row=2, column=0, sticky="w", pady=4)
        ttk.Entry(txt_box, textvariable=self._var("引数0")).grid(row=2, column=1, columnspan=3, sticky="we", padx=(4, 0), pady=4)
        txt_box.columnconfigure(1, weight=1)
        txt_box.columnconfigure(3, weight=1)

        ttk.Label(basic_in, text="中文说明文本 (支持 {0} 占位符):", style="Muted.TLabel").pack(anchor="w", pady=(2, 3))
        fonts = build_fonts()
        self._help_zh_text = tk.Text(basic_in, height=3, width=20, wrap="word")
        style_text_widget(self._help_zh_text, self.p, fonts.body)
        self._help_zh_text.pack(fill="x")
        self._help_preview_lbl = ttk.Label(basic_in, text="", style="Muted.TLabel", wraplength=480, justify="left")
        self._help_preview_lbl.pack(anchor="w", pady=(4, 8))

        cat_g = ttk.Frame(basic_in, style="Card.TFrame")
        cat_g.pack(fill="x")
        kind_vals = [_format_code_combo(k, ic.ITEM_KIND_LABELS) for k in sorted(ic.ITEM_KIND_LABELS)]
        use_vals = [_format_code_combo(k, ic.ITEM_USE_LABELS) for k in sorted(ic.ITEM_USE_LABELS)]

        ttk.Label(cat_g, text="主分类:", style="Muted.TLabel").grid(row=0, column=0, sticky="w", pady=4)
        ttk.Combobox(cat_g, textvariable=self._var("種類"), values=kind_vals, width=16).grid(
            row=0, column=1, sticky="we", padx=(4, 10), pady=4
        )
        ttk.Label(cat_g, text="用途:", style="Muted.TLabel").grid(row=0, column=2, sticky="w", pady=4)
        ttk.Combobox(cat_g, textvariable=self._var("用途"), values=use_vals, width=16).grid(
            row=0, column=3, sticky="we", padx=(4, 0), pady=4
        )
        ttk.Label(cat_g, text="作用对象:", style="Muted.TLabel").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Entry(cat_g, textvariable=self._var("対象"), width=8).grid(row=1, column=1, sticky="we", padx=(4, 10), pady=4)
        ttk.Label(cat_g, text="分类标签:", style="Muted.TLabel").grid(row=1, column=2, sticky="w", pady=4)
        ttk.Entry(cat_g, textvariable=self._var("分類"), width=18).grid(row=1, column=3, sticky="we", padx=(4, 0), pady=4)
        cat_g.columnconfigure(1, weight=1)
        cat_g.columnconfigure(3, weight=1)

        # Card 2: 经济与核心战斗数值
        c_combat = SectionCard(body, "经济与核心战斗数值", subtitle="价格 / 价值 / 威力命中射程耐久")
        c_combat.pack(fill="x", pady=(0, 10))
        combat_in = c_combat.content

        self._combat_hint_lbl = ttk.Label(combat_in, text="", style="Muted.TLabel", wraplength=480, justify="left")
        self._combat_hint_lbl.pack(anchor="w", pady=(0, 6))

        econ_g = ttk.Frame(combat_in, style="Card.TFrame")
        econ_g.pack(fill="x", pady=(0, 8))
        econ_specs = [
            ("买价(G):", "値段", 0, 0),
            ("卖价(G):", "売値", 0, 2),
            ("因果价值:", "価値", 0, 4),
            ("基础经验:", "基礎経験", 1, 0),
            ("固定经验:", "固定経験", 1, 2),
            ("支援点数:", "支援スコア", 1, 4),
            ("污染值:", "汚染値", 2, 0),
            ("品阶:", "グレード", 2, 2),
            ("图标组:", "カテゴリ", 2, 4),
            ("稀有度:", "レア度", 3, 0),
            ("素材:", "素材", 3, 2),
            ("风味值:", "味", 3, 4),
        ]
        for lbl, key, r, c in econ_specs:
            ttk.Label(econ_g, text=lbl, style="Muted.TLabel").grid(row=r, column=c, sticky="w", pady=4)
            ttk.Entry(econ_g, textvariable=self._var(key), width=7).grid(
                row=r, column=c + 1, sticky="we", padx=(4, 10), pady=4
            )
        for col_i in (1, 3, 5):
            econ_g.columnconfigure(col_i, weight=1)

        ttk.Separator(combat_in, orient="horizontal").pack(fill="x", pady=8)
        ttk.Label(combat_in, text="核心战斗数值", style="CardBold.TLabel").pack(anchor="w", pady=(0, 4))
        build_entry_grid(combat_in, ic.CORE_WEAPON_FIELDS, self._var, cols=3, entry_width=7, pad_x=(4, 10), pady=4)

        # Card 3: 装备补正与熟练度
        c_bonus = SectionCard(body, "装备补正与熟练度", subtitle="持有能力补正 (s16) & 武器魔法熟练度 (u8)")
        c_bonus.pack(fill="x", pady=(0, 10))
        bonus_in = c_bonus.content

        ttk.Label(bonus_in, text="装备 / 持有能力补正 (s16)", style="CardBold.TLabel").pack(anchor="w", pady=(0, 4))
        build_entry_grid(
            bonus_in, ic.EQUIP_BONUS_FIELDS, self._var, cols=3, entry_width=7, pad_x=(4, 10), pady=4, pack_pady=(0, 8)
        )

        ttk.Separator(bonus_in, orient="horizontal").pack(fill="x", pady=8)
        ttk.Label(bonus_in, text="所需武器 / 魔法熟练度 (u8)", style="CardBold.TLabel").pack(anchor="w", pady=(0, 4))
        build_entry_grid(bonus_in, ic.PROF_FIELDS, self._var, cols=4, entry_width=6, pad_x=(4, 8), pady=4)

        # Card 4: 特技 / 锻造 / 标志位 / 资源
        c_skill = SectionCard(body, "特技、锻造、标志位与资源", subtitle="战技 / 修理炼成 / 32位标志 / 特效")
        c_skill.pack(fill="x", pady=(0, 10))
        inner = c_skill.content

        ttk.Label(inner, text="关联特技与战技", style="CardBold.TLabel").pack(anchor="w", pady=(0, 4))
        self._skill_previews: dict[str, ttk.Label] = {}

        row_u = ttk.Frame(inner, style="Card.TFrame")
        row_u.pack(fill="x", pady=3)
        ttk.Label(row_u, text="使用战技:", style="Muted.TLabel", width=12).pack(side="left")
        ttk.Entry(row_u, textvariable=self._var("使用スキル"), width=18).pack(side="left", fill="x", expand=True, padx=(4, 6))
        ttk.Button(row_u, text="选…", style="Small.TButton", command=lambda: self._pick_skill("使用スキル", multi=False)).pack(side="left")
        if self._on_open_skill is not None:
            ttk.Button(
                row_u,
                text="跳转Skill",
                style="Small.TButton",
                command=lambda: self._open_skill_sid_from_field("使用スキル"),
            ).pack(side="left", padx=(4, 0))
        ulbl = ttk.Label(inner, text="", style="Muted.TLabel", wraplength=460, justify="left")
        ulbl.pack(anchor="w", padx=(24, 0), pady=(0, 4))
        self._skill_previews["使用スキル"] = ulbl

        for fname, lbl in ic.SKILL_ARRAY_FIELDS:
            rf = ttk.Frame(inner, style="Card.TFrame")
            rf.pack(fill="x", pady=3)
            ttk.Label(rf, text=f"{lbl}:", style="Muted.TLabel", width=12).pack(side="left")
            ttk.Entry(rf, textvariable=self._var(fname), width=18).pack(side="left", fill="x", expand=True, padx=(4, 6))
            ttk.Button(rf, text="+ 选…", style="Small.TButton", command=lambda f=fname: self._pick_skill(f, multi=True)).pack(side="left")
            plbl = ttk.Label(inner, text="", style="Muted.TLabel", wraplength=460, justify="left")
            plbl.pack(anchor="w", padx=(24, 0), pady=(0, 4))
            self._skill_previews[fname] = plbl

        ttk.Separator(inner, orient="horizontal").pack(fill="x", pady=8)
        ttk.Label(inner, text="修理、炼成锻造与转换", style="CardBold.TLabel").pack(anchor="w", pady=(0, 4))

        fg = ttk.Frame(inner, style="Card.TFrame")
        fg.pack(fill="x")
        self._item_ref_labels: dict[str, ttk.Label] = {}

        def _add_item_ref_row(r: int, label: str, field: str, extra_fields: list[tuple[str, str]]) -> None:
            base_r = r * 2
            ttk.Label(fg, text=label, style="Muted.TLabel", width=9).grid(row=base_r, column=0, sticky="w", pady=3)
            ttk.Entry(fg, textvariable=self._var(field), width=18).grid(row=base_r, column=1, columnspan=2, sticky="we", padx=4, pady=3)
            ttk.Button(fg, text="选…", width=4, style="Small.TButton", command=lambda f=field: self._pick_ref_item(f)).grid(
                row=base_r, column=3, sticky="w", padx=(0, 6), pady=3
            )
            ilbl = ttk.Label(fg, text="", style="Muted.TLabel", width=14)
            ilbl.grid(row=base_r, column=4, columnspan=2, sticky="w", pady=3)
            self._item_ref_labels[field] = ilbl
            col = 1
            for elbl, ef in extra_fields:
                ttk.Label(fg, text=elbl, style="Muted.TLabel").grid(row=base_r + 1, column=col, sticky="w", pady=(0, 6))
                ttk.Entry(fg, textvariable=self._var(ef), width=8).grid(
                    row=base_r + 1, column=col + 1, sticky="we", padx=(4, 10), pady=(0, 6)
                )
                col += 2

        _add_item_ref_row(0, "修理素材:", "修理素材", [("数量:", "素材数"), ("费用:", "費用")])
        _add_item_ref_row(1, "锻造目标:", "錬成先", [("条件:", "条件")])
        _add_item_ref_row(2, "锻造素材:", "錬成素材", [("数量:", "素材数#2"), ("费用:", "費用#2")])
        _add_item_ref_row(3, "转换目标:", "変換先", [("转换数:", "変換数")])
        fg.columnconfigure(2, weight=1)
        fg.columnconfigure(4, weight=1)

        lg = ttk.Frame(inner, style="Card.TFrame")
        lg.pack(fill="x", pady=(4, 0))
        ttk.Label(lg, text="抽奖池分组:", style="Muted.TLabel", width=10).pack(side="left")
        ttk.Entry(lg, textvariable=self._var("抽選グループ"), width=20).pack(side="left", fill="x", expand=True, padx=4)

        ttk.Separator(inner, orient="horizontal").pack(fill="x", pady=8)
        fhead = ttk.Frame(inner, style="Card.TFrame")
        fhead.pack(fill="x")
        ttk.Label(fhead, text="标志位掩码 (32位):", style="CardBold.TLabel").pack(side="left")
        flag_var = self._var("フラグ", "0x00000000")
        flag_ent = ttk.Entry(fhead, textvariable=flag_var, width=14)
        flag_ent.pack(side="left", padx=(8, 0))
        flag_ent.bind("<FocusOut>", lambda _e: self._sync_flag_checks_from_entry())

        fgrid = ttk.Frame(inner, style="Card.TFrame")
        fgrid.pack(fill="x", pady=(6, 8))
        for idx, (bit, blbl) in enumerate(ic.FLAG_BITS):
            bv = tk.BooleanVar(value=False)
            self.i_flag_vars[bit] = bv
            r, c = divmod(idx, 2)
            ttk.Checkbutton(
                fgrid, text=blbl, variable=bv, command=self._sync_flag_entry_from_checks
            ).grid(row=r, column=c, sticky="w", padx=(0, 12), pady=3)
        fgrid.columnconfigure(0, weight=1)
        fgrid.columnconfigure(1, weight=1)

        ttk.Separator(inner, orient="horizontal").pack(fill="x", pady=8)
        ttk.Label(inner, text="特效与图标资源", style="CardBold.TLabel").pack(anchor="w", pady=(0, 4))
        ef_g = ttk.Frame(inner, style="Card.TFrame")
        ef_g.pack(fill="x")
        for idx, (fname, lbl) in enumerate(ic.EFFECT_FIELDS):
            r, c = divmod(idx, 2)
            ttk.Label(ef_g, text=f"{lbl}:", style="Muted.TLabel").grid(row=r, column=c * 2, sticky="w", pady=3)
            var = self._var(fname)
            if fname == "アイコン名":
                self._item_icon_combo = ttk.Combobox(ef_g, textvariable=var, width=16)
                self._item_icon_combo.grid(row=r, column=c * 2 + 1, sticky="we", padx=(4, 10), pady=3)
            else:
                ttk.Entry(ef_g, textvariable=var, width=16).grid(
                    row=r, column=c * 2 + 1, sticky="we", padx=(4, 10), pady=3
                )
        for watch_k in ("アイコン名", "種類", "用途", "カテゴリ", "レア度"):
            self._var(watch_k).trace_add("write", lambda *_a: self._on_item_icon_field_changed())
        ef_g.columnconfigure(1, weight=1)
        ef_g.columnconfigure(3, weight=1)

        # Anchor pills
        for sec_lbl, sec_w in (
            ("文本分类", c_basic),
            ("经济与战斗", c_combat),
            ("补正与熟练", c_bonus),
            ("特技锻造与标志", c_skill),
        ):
            ttk.Button(
                jump_bar, text=sec_lbl, style="Pill.TButton",
                command=lambda w=sec_w: scroll.scroll_to_widget(w),
            ).pack(side="left", padx=(0, 6))

    def _build_item_raw_tab(self) -> None:
        self.ref_panel, self.raw_field_tree = build_ref_tree_and_raw_tab(
            self.i_nb,
            "全部字段 & 关联引用",
            self.p,
            self._raw_q,
            ref_subtitle="双向关联 / 商店 / 抽奖池 / 锻造修理 / 关卡敌人 / DLC",
            raw_title="全部原始字段",
            on_jump_target=self._on_jump_ref,
            on_open_global=self._on_open_global_ref,
            on_refresh=lambda: (
                self._refresh_inline_item_refs(self.session.items_table().rows[self._cur_item_idx].key)
                if (self.session and self._cur_item_idx is not None)
                else None
            ),
        )
        self.ref_tree = self.ref_panel.tree

    def _refresh_item_icon_combo_values(self) -> None:
        if self._item_icon_combo is None:
            return
        names = self.asset_resolver.list_arc_texture_names(ga.ICON_ITEM_ARC_REL)
        self._item_icon_combo.configure(values=names)

    def _on_item_icon_field_changed(self) -> None:
        if self._suppress_icon_trace or self._cur_item_idx is None:
            return
        self._render_item_icon_preview()

    def _render_item_icon_preview(self) -> None:
        if not self.session or self._cur_item_idx is None or not hasattr(self, "_item_icon_canvas"):
            return
        tbl = self.session.items_table()
        if not (0 <= self._cur_item_idx < len(tbl.rows)):
            return
        row = tbl.rows[self._cur_item_idx]

        def _safe_int(val_str: str, default: int) -> int:
            try:
                return _parse_code_combo(val_str)
            except Exception:
                return default

        def _row_int(key: str, default: int) -> int:
            raw = row.values.get(key)
            return int(raw) if raw is not None and raw != "" else default

        icon_name = self._var("アイコン名").get().strip()
        kind = _safe_int(self._var("種類").get(), _row_int("種類", 15))
        use = _safe_int(self._var("用途").get(), _row_int("用途", 0))
        cat = _safe_int(self._var("カテゴリ").get(), _row_int("カテゴリ", 0))
        rarity = _safe_int(self._var("レア度").get(), _row_int("レア度", 0))

        res = self.asset_resolver.load_item_icon(
            row.key, icon_name=icon_name, kind=kind, use=use, category=cat, rarity=rarity
        )
        self._item_icon_photo = render_icon_preview(
            self._item_icon_canvas,
            self._item_icon_meta_lbl,
            self.p,
            res,
            arc_available=bool(self.asset_resolver.list_arc_texture_names(ga.ICON_ITEM_ARC_REL)),
            arc_filename="Icon_Item.arc.zst",
            explicit_name=icon_name,
            row_key=row.key,
            auto_tag="按分类自动映射",
        )

    def _load_item_tree_thumb(
        self, iid_key: str, icon_name: str, kind: int, use: int, cat: int, rarity: int
    ) -> tk.PhotoImage | None:
        tex = self.asset_resolver.resolve_item_icon_name(
            iid_key, icon_name=icon_name, kind=kind, use=use, category=cat, rarity=rarity
        )
        if not tex:
            return None
        return self._thumb_hydrator.get_or_load(
            tex,
            lambda: self.asset_resolver.load_item_icon_tk(
                iid_key, icon_name=icon_name, kind=kind, use=use, category=cat, rarity=rarity, size=20
            ),
        )

    def _refresh_item_list(self, keep_iid: str | None = None) -> None:
        self._thumb_hydrator.cancel()
        self.item_tree.delete(*self.item_tree.get_children())
        if not self.session:
            return
        q = self._item_q.get().strip().lower()
        want_cat = self._item_cat.get()
        hide_derived = self._hide_derived.get()
        tbl = self.session.items_table()
        shown = 0
        pending_thumbs: list[tuple[str, str, str, str, int, int, int, int]] = []
        has_icon_arc = ga.can_decode_bntx() and bool(self.asset_resolver.list_arc_texture_names(ga.ICON_ITEM_ARC_REL))
        for idx, row in enumerate(tbl.rows):
            if hide_derived and _DERIVED_ITEM_RE.search(row.key):
                continue
            st = self.session.row_status(idx)
            if want_cat == "仅 Mod 新增/修改":
                if st.origin_status == "vanilla" and not st.session_edited:
                    continue
            elif want_cat == "未保存修改":
                if not st.session_edited:
                    continue
            elif want_cat != "全部" and st.filter_cat != want_cat:
                continue

            if q:
                hay = f"{row.key} {st.zh_name} {row.values.get('名前', '')} {st.kind_label}".lower()
                if q not in hay:
                    skills_txt = " ".join(
                        str(row.values.get(f, "")) for f in ("使用スキル", "装備スキル", "所持スキル")
                    ).lower()
                    if q not in skills_txt:
                        continue

            stat_str = f"威{row.values.get('威力', 0)}/耐{row.values.get('耐久', 0)}/{row.values.get('値段', 0)}G"
            if st.session_edited:
                status_txt, tag = "已修改", ("edited",)
            elif st.origin_status == "mod_added":
                status_txt, tag = "Mod新增", ("mod_added",)
            elif st.origin_status == "mod_modified":
                status_txt, tag = "Mod修改", ("mod_modified",)
            else:
                status_txt, tag = "原版", ()

            iid = f"I:{idx}"
            disp_name = st.zh_name or row.key
            thumb = None
            if has_icon_arc:
                ic_name = str(row.values.get("アイコン名") or "")
                raw_k = row.values.get("種類")
                raw_u = row.values.get("用途")
                raw_c = row.values.get("カテゴリ")
                raw_r = row.values.get("レア度")
                k_v = int(raw_k) if raw_k is not None and raw_k != "" else 15
                u_v = int(raw_u) if raw_u is not None and raw_u != "" else 0
                c_v = int(raw_c) if raw_c is not None and raw_c != "" else 0
                r_v = int(raw_r) if raw_r is not None and raw_r != "" else 0
                tex = self.asset_resolver.resolve_item_icon_name(
                    row.key, icon_name=ic_name, kind=k_v, use=u_v, category=c_v, rarity=r_v
                )
                thumb = self._item_thumb_refs.get(tex) if tex else None
                if thumb is None and tex:
                    if shown < 32:
                        thumb = self._load_item_tree_thumb(row.key, ic_name, k_v, u_v, c_v, r_v)
                    else:
                        pending_thumbs.append((iid, disp_name, row.key, ic_name, k_v, u_v, c_v, r_v))
            ins_kw: dict[str, Any] = {
                "iid": iid,
                "text": f" {disp_name}" if thumb is not None else disp_name,
                "values": (st.kind_label, stat_str, status_txt, row.key),
                "tags": tag,
            }
            if thumb is not None:
                ins_kw["image"] = thumb
            self.item_tree.insert("", "end", **ins_kw)
            shown += 1

        self._item_count_lbl.configure(text=f"显示 {shown} / {len(tbl.rows)} 条")
        if keep_iid and self.item_tree.exists(keep_iid):
            self._suppress_select_guard = True
            try:
                self.item_tree.selection_set(keep_iid)
                self.item_tree.see(keep_iid)
            finally:
                self._suppress_select_guard = False
        if pending_thumbs:
            self._thumb_hydrator.enqueue(pending_thumbs)

    def _on_item_select(self, _e=None) -> None:
        if self._suppress_select_guard:
            return
        sel = self.item_tree.selection()
        if not sel or not self.session:
            return
        sel_iid = sel[0]
        idx = int(sel_iid[2:])
        if idx == self._cur_item_idx:
            return
        rows = self.session.items_table().rows
        target_key = rows[idx].key if 0 <= idx < len(rows) else f"#{idx}"
        if not self._guard_item_switch_draft(f"切换至道具 {target_key}"):
            self._suppress_select_guard = True
            try:
                prev_iid = f"I:{self._cur_item_idx}" if self._cur_item_idx is not None else ""
                if prev_iid and self.item_tree.exists(prev_iid):
                    self.item_tree.selection_set(prev_iid)
                    self.item_tree.focus(prev_iid)
                    self.item_tree.see(prev_iid)
                else:
                    self.item_tree.selection_remove(*self.item_tree.selection())
            finally:
                self._suppress_select_guard = False
            return
        self._cur_item_idx = idx
        if self.item_tree.exists(sel_iid):
            self._suppress_select_guard = True
            try:
                self.item_tree.selection_set(sel_iid)
                self.item_tree.focus(sel_iid)
                self.item_tree.see(sel_iid)
            finally:
                self._suppress_select_guard = False
        self._populate_item_form(idx)

    def _populate_item_form(self, idx: int, *, preserve_linked_drafts: bool = False) -> None:
        if not self.session:
            return
        tbl = self.session.items_table()
        row = tbl.rows[idx]
        guard_ui.show_shared(self, row.key)
        st = self.session.row_status(idx)
        self.i_title.configure(text=f"#{idx} · {st.zh_name or row.key} ({row.key})")

        self._suppress_icon_trace = True
        try:
            for fdef in tbl.fields:
                uname = fdef.unique_name
                val = row.values.get(uname, "")
                if uname == "種類":
                    self._var(uname).set(_format_code_combo(int(val), ic.ITEM_KIND_LABELS))
                elif uname == "用途":
                    self._var(uname).set(_format_code_combo(int(val), ic.ITEM_USE_LABELS))
                elif uname == "フラグ":
                    self._var(uname).set(f"0x{int(val):08x}")
                elif isinstance(val, list):
                    self._var(uname).set(", ".join(str(x) for x in val))
                else:
                    self._var(uname).set(str(val))
        finally:
            self._suppress_icon_trace = False

        self._sync_flag_checks_from_entry()
        self._render_item_icon_preview()

        n_lbl = str(row.values.get("名前", ""))
        self._name_zh_var.set(self.session.msg_text(n_lbl) if n_lbl else "")
        h_lbl = str(row.values.get("ヘルプ", ""))
        self._help_zh_text.delete("1.0", "end")
        if h_lbl:
            self._help_zh_text.insert("1.0", self.session.msg_text(h_lbl))
        prev = self.session.item_help_preview(row)
        self._help_preview_lbl.configure(text=f"游戏内预览: {prev}" if prev else "游戏内预览: （无说明文本）")

        if int(row.values.get("種類", 15)) == 14:
            self._combat_hint_lbl.configure(
                text="提示：此条目为道具/凭证类（主分类=14），武器与持有补正字段通常为 0；"
                     "若为军团契约/特技书/魔导书，请点击「关联与共鸣 (军团/战技/纹章)」标签页查看及编辑实际数值。"
            )
        else:
            self._combat_hint_lbl.configure(text="")

        self._refresh_item_skill_and_ref_labels()
        self._populate_linked_entity_tab(
            row,
            preserve_art_draft=preserve_linked_drafts,
            preserve_legion_draft=preserve_linked_drafts,
        )

        # Cross-references (clickable global ref Treeview)
        self._refresh_inline_item_refs(row.key)

        # Raw 80 fields table
        v_row = self.session.vanilla_row_for(row.key)
        self._raw_cache = []
        for fdef in tbl.fields:
            uname = fdef.unique_name
            vv = v_row.values.get(uname) if v_row else "—"
            cv = row.values.get(uname)
            changed = v_row is not None and gb._norm_val(vv) != gb._norm_val(cv)
            flabel = self.session.field_label(uname)
            self._raw_cache.append((flabel, fdef.ftype, str(vv), str(cv), changed))
        self._filter_raw_fields()
        self._item_form_snapshot = self._snapshot_item_form()

    def _filter_raw_fields(self) -> None:
        filter_raw_fields_tree(self.raw_field_tree, self._raw_q, self._raw_cache)

    def _refresh_item_skill_and_ref_labels(self) -> None:
        if not self.session:
            return
        for fname, lbl in self._skill_previews.items():
            raw = self._var(fname).get().strip()
            if not raw:
                lbl.configure(text="")
                continue
            sids = [s.strip() for s in raw.replace("，", ",").split(",") if s.strip()]
            lines = []
            for s in sids:
                d = self.session.describe_skill(s)
                if d:
                    lines.append(f"• {d['name']}：{d['summary']}")
                else:
                    lines.append(f"• {self.session.skill_name(s)} ({s})")
            lbl.configure(text="\n".join(lines))

        for field, lbl in self._item_ref_labels.items():
            iid = self._var(field).get().strip()
            lbl.configure(text=self.session.item_name(iid) if iid else "")

    def _sync_flag_checks_from_entry(self) -> None:
        if self._syncing_flags:
            return
        self._syncing_flags = True
        try:
            val = int(self._var("フラグ").get().strip() or "0", 0)
        except ValueError:
            val = 0
        for bit, bv in self.i_flag_vars.items():
            bv.set(bool(val & (1 << bit)))
        self._syncing_flags = False

    def _sync_flag_entry_from_checks(self) -> None:
        if self._syncing_flags:
            return
        self._syncing_flags = True
        try:
            val = int(self._var("フラグ").get().strip() or "0", 0)
        except ValueError:
            val = 0
        for bit, bv in self.i_flag_vars.items():
            if bv.get():
                val |= 1 << bit
            else:
                val &= ~(1 << bit)
        self._var("フラグ").set(f"0x{val:08x}")
        self._syncing_flags = False

    def _pick_skill(self, field_name: str, *, multi: bool) -> None:
        if not self.session:
            return
        dlg = SkillPickerDialog(
            self,
            f"选择特技 -> {field_name}",
            self.session.all_skills,
            self.p,
            initial_value=self._var(field_name).get().strip(),
        )
        self.wait_window(dlg)
        if dlg.result is None:
            return
        if not multi:
            self._var(field_name).set(dlg.result)
        elif dlg.result:
            cur = [x.strip() for x in self._var(field_name).get().replace("，", ",").split(",") if x.strip()]
            if dlg.result not in cur:
                cur.append(dlg.result)
            self._var(field_name).set(", ".join(cur))
        else:
            self._var(field_name).set("")
        self._refresh_item_skill_and_ref_labels()

    def _pick_ref_item(self, field_name: str) -> None:
        if not self.session:
            return
        dlg = ItemPickerDialog(
            self,
            f"选择道具 -> {field_name}",
            self.session.item_picker_entries(),
            self.p,
            initial_value=self._var(field_name).get().strip(),
        )
        self.wait_window(dlg)
        if dlg.result is not None:
            self._var(field_name).set(dlg.result)
            self._refresh_item_skill_and_ref_labels()

    def _collect_item_form_updates(self) -> dict[str, Any]:
        assert self.session is not None
        tbl = self.session.items_table()
        updates: dict[str, Any] = {}
        for fdef in tbl.fields:
            uname = fdef.unique_name
            if uname not in self.i_vars:
                continue
            raw = self.i_vars[uname].get()
            if uname in ("種類", "用途"):
                updates[uname] = _parse_code_combo(raw)
            else:
                updates[uname] = raw
        return updates

    def _apply_item_edit(self) -> bool:
        if not self.session or self._cur_item_idx is None:
            return False
        idx = self._cur_item_idx
        tbl = self.session.items_table()
        cur_row = tbl.rows[idx]
        fmap = {f.unique_name: f for f in tbl.fields}
        try:
            updates = self._collect_item_form_updates()
            preview_values = dict(cur_row.values)
            for fname, raw_val in updates.items():
                fdef = fmap.get(fname)
                if fdef is not None:
                    preview_values[fname] = ic.coerce_field_value(fdef.ftype, raw_val)
            n_lbl = updates.get("名前", "")
            h_lbl = updates.get("ヘルプ", "")
            name_zh = self._name_zh_var.get().strip() if n_lbl else None
            help_zh = self._help_zh_text.get("1.0", "end-1c").strip() if h_lbl else None
        except Exception as exc:
            messagebox.showerror("保存道具字段失败", str(exc))
            return False

        preview_row = gb.Row(
            key=cur_row.key,
            idx=cur_row.idx,
            kind_flag=cur_row.kind_flag,
            sub_flag=cur_row.sub_flag,
            excel_row=cur_row.excel_row,
            extra_q3=cur_row.extra_q3,
            values=preview_values,
            in_sheet_tbl=cur_row.in_sheet_tbl,
        )
        new_crest = self.session.crest_weapon_analysis(preview_row)
        new_art_sid = (new_crest.get("art_sid") or None) if new_crest.get("has_resonance") else None
        new_leg = self.session.linked_entity_info(preview_row).get("legion")
        new_leg_lid = new_leg["lid"] if new_leg is not None else None
        art_will_change = bool(self._has_art_draft() and new_art_sid != self._cur_art_sid)
        leg_will_change = bool(self._has_legion_draft() and new_leg_lid != self._cur_legion_lid)
        if art_will_change or leg_will_change:
            parts: list[str] = []
            if art_will_change:
                parts.append(f"关联战技 ({self._cur_art_sid})")
            if leg_will_change:
                parts.append(f"关联军团 ({self._cur_legion_lid})")
            ans = messagebox.askyesnocancel(
                "存在未应用的关联表单修改",
                f"应用道具主表修改后关联对象将会变化，但当前{'、'.join(parts)}有尚未应用的修改。\n"
                "在继续应用道具主表修改前，是否先应用原关联对象的修改？\n\n"
                "• 是：先应用原关联修改再继续\n"
                "• 否：放弃原关联草稿并继续\n"
                "• 取消：保留当前全部表单，不应用主表修改",
                parent=self,
            )
            if ans is None:
                return False
            if ans is True:
                if art_will_change and not self._apply_art_edit():
                    return False
                if leg_will_change and not self._apply_legion_edit():
                    return False

        try:
            # Rebinding a label must not copy the old display text over the new label.
            if n_lbl != cur_row.values.get("名前"):
                name_zh = None
            if h_lbl != cur_row.values.get("ヘルプ"):
                help_zh = None
            outcome = guard_ui.guarded_edit(self, cur_row.key, lambda trial: trial.update_item_row(idx, updates, name_zh=name_zh, help_zh=help_zh))
            if outcome is None:
                return False
        except Exception as exc:
            messagebox.showerror("保存道具字段失败", str(exc))
            return False

        self._refresh_item_list(keep_iid=f"I:{idx}")
        self._populate_item_form(idx, preserve_linked_drafts=True)
        self._update_dirty_lbl()
        row = self.session.items_table().rows[idx]
        self._set_status(f"已更新道具 {row.key}")
        self._notify_data_changed()
        return True

    def _clone_item(self) -> None:
        if not self.session or self._cur_item_idx is None:
            return
        src = self.session.items_table().rows[self._cur_item_idx]
        new_key = simpledialog.askstring(
            "复制为新道具", "输入新道具内部编号 (建议以 IID_G0_ 或 IID_CUSTOM_ 开头):",
            initialvalue=f"{src.key}_Copy", parent=self,
        )
        if not new_key:
            return
        new_zh = simpledialog.askstring(
            "新道具中文名称", "输入新道具中文名称 (留空则沿用原名称标签):",
            initialvalue=f"{self.session.item_name(src.key)}·改", parent=self,
        )
        slug = new_key.removeprefix("IID_")
        name_lbl = f"MIID_{slug}" if new_zh else ""
        try:
            new_idx = self.session.clone_item_row(
                self._cur_item_idx, new_key,
                new_name_label=name_lbl, new_name_zh=new_zh if name_lbl else None,
            )
        except Exception as exc:
            messagebox.showerror("复制失败", str(exc))
            return
        self._cur_item_idx = new_idx
        self._refresh_item_list(keep_iid=f"I:{new_idx}")
        self._populate_item_form(new_idx)
        self._update_dirty_lbl()
        self._set_status(f"已克隆创建新道具 {new_key}")
        self._notify_data_changed()

    def _revert_item(self, to_vanilla: bool) -> None:
        if not self.session or self._cur_item_idx is None:
            return
        outcome = guard_ui.guarded_edit(self, self.session.items_table().rows[self._cur_item_idx].key, lambda trial: trial.revert_item_row(self._cur_item_idx, to_vanilla=to_vanilla))
        if outcome is None:
            return False
        ok = outcome.value
        if not ok:
            messagebox.showinfo("提示", "该条目在目标基线中不存在，无法恢复。")
            return
        self._refresh_item_list(keep_iid=f"I:{self._cur_item_idx}")
        self._populate_item_form(self._cur_item_idx)
        self._update_dirty_lbl()
        self._set_status("已恢复该道具数值")
        self._notify_data_changed()

    def _delete_item(self) -> None:
        if not self.session or self._cur_item_idx is None:
            return
        row = self.session.items_table().rows[self._cur_item_idx]
        if not messagebox.askyesno("确认删除", f"确认从当前 Item.bin 删除新增道具 {row.key}？"):
            return
        try:
            if not guard_ui.guarded_delete(self, row.key, "delete_added_item_row", self._cur_item_idx):
                return
        except Exception as exc:
            messagebox.showerror("无法删除", str(exc))
            return
        self._cur_item_idx = None
        self._item_form_snapshot = None
        self._art_form_snapshot = None
        self._legion_form_snapshot = None
        self._refresh_item_list()
        self._update_dirty_lbl()
        self._set_status(f"已删除 {row.key}")
        self._notify_data_changed()
