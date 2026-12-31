"""item_config_ui_subtables.py - Shop, lottery, and value/category subview UI mixin."""
from __future__ import annotations

import collections
import tkinter as tk
from tkinter import messagebox, ttk

import gamedata_bin as gb
import mod_ref_ui as guard_ui
from mod_ui_theme import ScrollablePanel, ScrolledTreeview
from mod_ui_widgets import ItemPickerDialog


class ItemSubtablesUiMixin:
    """Subviews for shops (店), lotteries (抽選), and karma value/category tables (価値/分類)."""

    def select_shop_row(self, group_name: str, row_idx: int) -> bool:
        if not self.session or not group_name:
            return False
        tbl = self.session.shops_table()
        matching = [g for g in tbl.groups if g.name == group_name] if tbl else []
        if len(matching) != 1:
            return False
        grp = matching[0]
        if not (0 <= row_idx < len(grp.rows)):
            return False
        siid = f"S:{row_idx}"
        if self._cur_shop_group == group_name and self._cur_shop_idx == row_idx:
            self._subview.set("shops")
            self._on_subview_change()
            if self.shop_grp_tree.exists(group_name):
                self.shop_grp_tree.selection_set(group_name)
                self.shop_grp_tree.see(group_name)
            if self.shop_item_tree.exists(siid):
                self.shop_item_tree.selection_set(siid)
                self.shop_item_tree.focus(siid)
                self.shop_item_tree.see(siid)
            return True
        if not self._guard_any_item_subview_draft(f"切换至商店 {group_name}[{row_idx}]"):
            return False
        self._subview.set("shops")
        self._on_subview_change()
        if self._shop_q.get():
            self._shop_q.set("")
        self._refresh_shop_groups()
        if self.shop_grp_tree.exists(group_name):
            self.shop_grp_tree.selection_set(group_name)
            self.shop_grp_tree.see(group_name)
        self._cur_shop_group = group_name
        self._refresh_shop_items()
        if self.shop_item_tree.exists(siid):
            self.shop_item_tree.selection_set(siid)
            self.shop_item_tree.focus(siid)
            self.shop_item_tree.see(siid)
            self._on_shop_item_select(force=True)
            return True
        return False

    def select_lottery_row(self, group_name: str, row_idx: int) -> bool:
        if not self.session or not group_name:
            return False
        tbl = self.session.lottery_table()
        matching = [g for g in tbl.groups if g.name == group_name] if tbl else []
        if len(matching) != 1:
            return False
        grp = matching[0]
        if not (0 <= row_idx < len(grp.rows)):
            return False
        liid = f"L:{row_idx}"
        if self._cur_lot_group == group_name and self._cur_lot_idx == row_idx:
            self._subview.set("lottery")
            self._on_subview_change()
            if self.lot_grp_tree.exists(group_name):
                self.lot_grp_tree.selection_set(group_name)
                self.lot_grp_tree.see(group_name)
            if self.lot_item_tree.exists(liid):
                self.lot_item_tree.selection_set(liid)
                self.lot_item_tree.focus(liid)
                self.lot_item_tree.see(liid)
            return True
        if not self._guard_any_item_subview_draft(f"切换至抽奖池 {group_name}[{row_idx}]"):
            return False
        self._subview.set("lottery")
        self._on_subview_change()
        if self._lot_q.get():
            self._lot_q.set("")
        self._refresh_lottery_groups()
        if self.lot_grp_tree.exists(group_name):
            self.lot_grp_tree.selection_set(group_name)
            self.lot_grp_tree.see(group_name)
        self._cur_lot_group = group_name
        self._refresh_lottery_items()
        if self.lot_item_tree.exists(liid):
            self.lot_item_tree.selection_set(liid)
            self.lot_item_tree.focus(liid)
            self.lot_item_tree.see(liid)
            self._on_lottery_item_select(force=True)
            return True
        return False

    def _build_shops_pane(self) -> None:
        left = ttk.Frame(self._shops_pane, style="Section.TFrame", padding=10)
        self._shops_pane.add(left, weight=2)
        ttk.Label(left, text="商店列表", style="SectionTitle.TLabel").pack(anchor="w")
        self._shop_q = tk.StringVar()
        self._shop_q.trace_add("write", lambda *_a: self._refresh_shop_groups())
        ttk.Entry(left, textvariable=self._shop_q).pack(fill="x", pady=(6, 8))

        sw = ScrolledTreeview(left, columns=("cnt",), show="tree headings", selectmode="browse")
        sw.pack(fill="both", expand=True)
        self.shop_grp_tree = sw.tree
        self.shop_grp_tree.heading("#0", text="商店名称", anchor="w")
        self.shop_grp_tree.heading("cnt", text="条目", anchor="w")
        self.shop_grp_tree.column("#0", width=130, minwidth=95)
        self.shop_grp_tree.column("cnt", width=55, minwidth=45, stretch=False)
        self.shop_grp_tree.bind("<<TreeviewSelect>>", self._on_shop_group_select)

        mid = ttk.Frame(self._shops_pane, style="Section.TFrame", padding=10)
        self._shops_pane.add(mid, weight=3)
        mtop = ttk.Frame(mid, style="Card.TFrame")
        mtop.pack(fill="x", pady=(0, 8))
        self.shop_grp_lbl = ttk.Label(mtop, text="选择左侧商店", style="SectionTitle.TLabel")
        self.shop_grp_lbl.pack(side="left")
        ttk.Button(mtop, text="删除选中", style="Small.TButton", command=self._remove_shop_item).pack(side="right")
        ttk.Button(mtop, text="添加商品…", style="Accent.TButton", command=self._add_shop_item).pack(side="right", padx=(0, 6))

        siw = ScrolledTreeview(mid, columns=("price", "stock", "iid"), show="tree headings", selectmode="browse")
        siw.pack(fill="both", expand=True)
        self.shop_item_tree = siw.tree
        self.shop_item_tree.heading("#0", text="道具名称", anchor="w")
        self.shop_item_tree.heading("price", text="价格", anchor="w")
        self.shop_item_tree.heading("stock", text="库存", anchor="w")
        self.shop_item_tree.heading("iid", text="内部编号", anchor="w")
        self.shop_item_tree.column("#0", width=120, minwidth=85)
        self.shop_item_tree.column("price", width=58, minwidth=45, stretch=False)
        self.shop_item_tree.column("stock", width=52, minwidth=45, stretch=False)
        self.shop_item_tree.column("iid", width=115, minwidth=85)
        self.shop_item_tree.bind("<<TreeviewSelect>>", self._on_shop_item_select)

        right = ttk.Frame(self._shops_pane, style="Section.TFrame", padding=10)
        self._shops_pane.add(right, weight=4)
        self._shops_sash_set = False
        self._shops_pane.bind("<Configure>", self._init_shops_sash, add="+")
        self.s_title = ttk.Label(right, text="选中一条商品记录以编辑", style="Title.TLabel")
        self.s_title.pack(anchor="w", pady=(0, 8))

        s_scroll = ScrollablePanel(right, style="Card.TFrame", padding=4, palette=self.p)
        s_scroll.pack(fill="both", expand=True)
        s_body = s_scroll.body

        self.s_vars = {
            k: tk.StringVar()
            for k in ("名前", "アイテム", "販売条件", "交換対象", "交換個数", "値段", "割引率", "在庫数", "章補給")
        }
        sg = ttk.Frame(s_body, style="Card.TFrame")
        sg.pack(fill="x")
        ttk.Label(sg, text="商品道具:", style="Muted.TLabel").grid(row=0, column=0, sticky="w", pady=5)
        ttk.Entry(sg, textvariable=self.s_vars["アイテム"], width=16).grid(row=0, column=1, sticky="we", padx=4, pady=5)
        ttk.Button(sg, text="选道具…", style="Small.TButton", command=self._pick_shop_item).grid(row=0, column=2, sticky="w", padx=4, pady=5)
        self.s_item_lbl = ttk.Label(sg, text="", style="Muted.TLabel")
        self.s_item_lbl.grid(row=1, column=1, columnspan=2, sticky="w", padx=4)

        for r, (lbl, k) in enumerate(
            [
                ("商店售价 (覆写价):", "値段"),
                ("折扣率 (%):", "割引率"),
                ("库存数量 (0=无限):", "在庫数"),
                ("每章补货:", "章補給"),
                ("店名文本键:", "名前"),
                ("贩售条件 (逗号):", "販売条件"),
                ("兑换素材 (逗号):", "交換対象"),
                ("兑换数量 (逗号):", "交換個数"),
            ],
            start=2,
        ):
            ttk.Label(sg, text=lbl, style="Muted.TLabel").grid(row=r, column=0, sticky="w", pady=5)
            ttk.Entry(sg, textvariable=self.s_vars[k], width=18).grid(
                row=r, column=1, columnspan=2, sticky="we", padx=4, pady=5
            )
        sg.columnconfigure(1, weight=1)
        ttk.Button(s_body, text="应用商店商品修改", style="Accent.TButton", command=self._apply_shop_edit).pack(
            anchor="w", pady=(14, 0)
        )

    def _init_shops_sash(self, event: tk.Event) -> None:
        if not self._shops_sash_set and event.width > 700:
            self._shops_sash_set = True
            try:
                self._shops_pane.sashpos(0, max(200, int(event.width * 0.23)))
                self._shops_pane.sashpos(1, max(500, int(event.width * 0.59)))
            except tk.TclError:
                pass

    def _build_lottery_pane(self) -> None:
        left = ttk.Frame(self._lottery_pane, style="Section.TFrame", padding=10)
        self._lottery_pane.add(left, weight=2)
        ttk.Label(left, text="抽奖池列表", style="SectionTitle.TLabel").pack(anchor="w")
        self._lot_q = tk.StringVar()
        self._lot_q.trace_add("write", lambda *_a: self._refresh_lottery_groups())
        ttk.Entry(left, textvariable=self._lot_q).pack(fill="x", pady=(6, 8))

        lw = ScrolledTreeview(left, columns=("cnt",), show="tree headings", selectmode="browse")
        lw.pack(fill="both", expand=True)
        self.lot_grp_tree = lw.tree
        self.lot_grp_tree.heading("#0", text="抽奖池名称", anchor="w")
        self.lot_grp_tree.heading("cnt", text="条目", anchor="w")
        self.lot_grp_tree.column("#0", width=130, minwidth=95)
        self.lot_grp_tree.column("cnt", width=55, minwidth=45, stretch=False)
        self.lot_grp_tree.bind("<<TreeviewSelect>>", self._on_lottery_group_select)

        mid = ttk.Frame(self._lottery_pane, style="Section.TFrame", padding=10)
        self._lottery_pane.add(mid, weight=3)
        mtop = ttk.Frame(mid, style="Card.TFrame")
        mtop.pack(fill="x", pady=(0, 8))
        self.lot_grp_lbl = ttk.Label(mtop, text="选择左侧抽奖池", style="SectionTitle.TLabel")
        self.lot_grp_lbl.pack(side="left")
        ttk.Button(mtop, text="删除选中", style="Small.TButton", command=self._remove_lottery_item).pack(side="right")
        ttk.Button(mtop, text="添加条目…", style="Accent.TButton", command=self._add_lottery_item).pack(
            side="right", padx=(0, 6)
        )

        liw = ScrolledTreeview(mid, columns=("weight", "iid", "cond"), show="tree headings", selectmode="browse")
        liw.pack(fill="both", expand=True)
        self.lot_item_tree = liw.tree
        self.lot_item_tree.heading("#0", text="道具名称", anchor="w")
        self.lot_item_tree.heading("weight", text="比重", anchor="w")
        self.lot_item_tree.heading("iid", text="内部编号", anchor="w")
        self.lot_item_tree.heading("cond", text="条件", anchor="w")
        self.lot_item_tree.column("#0", width=120, minwidth=85)
        self.lot_item_tree.column("weight", width=55, minwidth=45, stretch=False)
        self.lot_item_tree.column("iid", width=120, minwidth=85)
        self.lot_item_tree.column("cond", width=85, minwidth=65)
        self.lot_item_tree.bind("<<TreeviewSelect>>", self._on_lottery_item_select)

        right = ttk.Frame(self._lottery_pane, style="Section.TFrame", padding=10)
        self._lottery_pane.add(right, weight=4)
        self._lot_sash_set = False
        self._lottery_pane.bind("<Configure>", self._init_lottery_sash, add="+")
        self.l_title = ttk.Label(right, text="选中一条抽奖条目以编辑", style="Title.TLabel")
        self.l_title.pack(anchor="w", pady=(0, 8))

        l_scroll = ScrollablePanel(right, style="Card.TFrame", padding=4, palette=self.p)
        l_scroll.pack(fill="both", expand=True)
        l_body = l_scroll.body

        self.l_vars = {k: tk.StringVar() for k in ("アイテム", "比重", "条件")}
        lg = ttk.Frame(l_body, style="Card.TFrame")
        lg.pack(fill="x")
        ttk.Label(lg, text="抽奖道具:", style="Muted.TLabel").grid(row=0, column=0, sticky="w", pady=5)
        ttk.Entry(lg, textvariable=self.l_vars["アイテム"], width=16).grid(row=0, column=1, sticky="we", padx=4, pady=5)
        ttk.Button(lg, text="选道具…", style="Small.TButton", command=self._pick_lottery_item).grid(row=0, column=2, sticky="w", padx=4, pady=5)
        self.l_item_lbl = ttk.Label(lg, text="", style="Muted.TLabel")
        self.l_item_lbl.grid(row=1, column=1, columnspan=2, sticky="w", padx=4)
        ttk.Label(lg, text="权重比重:", style="Muted.TLabel").grid(row=2, column=0, sticky="w", pady=5)
        ttk.Entry(lg, textvariable=self.l_vars["比重"], width=12).grid(row=2, column=1, sticky="w", padx=4, pady=5)
        ttk.Label(lg, text="抽取条件 (逗号):", style="Muted.TLabel").grid(row=3, column=0, sticky="w", pady=5)
        ttk.Entry(lg, textvariable=self.l_vars["条件"], width=18).grid(
            row=3, column=1, columnspan=2, sticky="we", padx=4, pady=5
        )
        lg.columnconfigure(1, weight=1)
        ttk.Button(l_body, text="应用抽奖条目修改", style="Accent.TButton", command=self._apply_lottery_edit).pack(
            anchor="w", pady=(14, 0)
        )

    def _init_lottery_sash(self, event: tk.Event) -> None:
        if not self._lot_sash_set and event.width > 700:
            self._lot_sash_set = True
            try:
                self._lottery_pane.sashpos(0, max(200, int(event.width * 0.23)))
                self._lottery_pane.sashpos(1, max(500, int(event.width * 0.59)))
            except tk.TclError:
                pass

    def _build_meta_pane(self) -> None:
        left = ttk.Frame(self._meta_pane, style="Section.TFrame", padding=10)
        self._meta_pane.add(left, weight=3)
        ttk.Label(left, text="因果价值兑换表", style="Title.TLabel").pack(anchor="w", pady=(0, 8))
        vw = ScrolledTreeview(left, columns=("req", "scrap"), show="tree headings", selectmode="browse")
        vw.pack(fill="both", expand=True)
        self.val_tree = vw.tree
        self.val_tree.heading("#0", text="价值等级", anchor="w")
        self.val_tree.heading("req", text="合成所需因果值", anchor="w")
        self.val_tree.heading("scrap", text="分解返还因果值", anchor="w")
        self.val_tree.column("#0", width=160, minwidth=110)
        self.val_tree.column("req", width=130, minwidth=90)
        self.val_tree.column("scrap", width=130, minwidth=90)
        self.val_tree.bind("<<TreeviewSelect>>", self._on_val_select)

        vf = ttk.Frame(left, style="Card.TFrame", padding=(0, 10, 0, 0))
        vf.pack(fill="x")
        self.v_req = tk.StringVar()
        self.v_scrap = tk.StringVar()
        ttk.Label(vf, text="所需因果值:", style="Muted.TLabel").pack(side="left")
        ttk.Entry(vf, textvariable=self.v_req, width=10).pack(side="left", padx=(4, 12))
        ttk.Label(vf, text="返还因果值:", style="Muted.TLabel").pack(side="left")
        ttk.Entry(vf, textvariable=self.v_scrap, width=10).pack(side="left", padx=(4, 12))
        ttk.Button(vf, text="应用修改", style="Accent.TButton", command=self._apply_val_edit).pack(side="left")

        right = ttk.Frame(self._meta_pane, style="Section.TFrame", padding=10)
        self._meta_pane.add(right, weight=2)
        ttk.Label(right, text="道具分类标签列表", style="Title.TLabel").pack(anchor="w", pady=(0, 8))
        cw = ScrolledTreeview(right, columns=("raw", "idx"), show="tree headings", selectmode="browse")
        cw.pack(fill="both", expand=True)
        self.cat_tree = cw.tree
        self.cat_tree.heading("#0", text="中文名称", anchor="w")
        self.cat_tree.heading("raw", text="原始键", anchor="w")
        self.cat_tree.heading("idx", text="索引", anchor="w")
        self.cat_tree.column("#0", width=140, minwidth=100)
        self.cat_tree.column("raw", width=130, minwidth=90)
        self.cat_tree.column("idx", width=65, minwidth=50, stretch=False)

    def _resolve_shop_group(self, tbl: gb.Table | None, sel_iid: str | None) -> gb.Group | None:
        if tbl is None or not sel_iid:
            return None
        g_idx = self._shop_grp_iid_to_idx.get(sel_iid)
        if g_idx is not None and 0 <= g_idx < len(tbl.groups):
            return tbl.groups[g_idx]
        return next((g for g in tbl.groups if g.name == sel_iid), None)

    def _resolve_lottery_group(self, tbl: gb.Table | None, sel_iid: str | None) -> gb.Group | None:
        if tbl is None or not sel_iid:
            return None
        g_idx = self._lot_grp_iid_to_idx.get(sel_iid)
        if g_idx is not None and 0 <= g_idx < len(tbl.groups):
            return tbl.groups[g_idx]
        return next((g for g in tbl.groups if g.name == sel_iid), None)

    def _is_cur_shop_group_dup(self) -> bool:
        if not self._cur_shop_group:
            return False
        if self._cur_shop_group in self._dup_shop_group_iids:
            return True
        if not self.session:
            return False
        tbl = self.session.shops_table()
        if tbl is None:
            return True
        grp = self._resolve_shop_group(tbl, self._cur_shop_group)
        if grp is None:
            return True
        return (
            self._cur_shop_group != grp.name
            or sum(1 for g in tbl.groups if g.name == grp.name) > 1
        )

    def _is_cur_lot_group_dup(self) -> bool:
        if not self._cur_lot_group:
            return False
        if self._cur_lot_group in self._dup_lot_group_iids:
            return True
        if not self.session:
            return False
        tbl = self.session.lottery_table()
        if tbl is None:
            return True
        grp = self._resolve_lottery_group(tbl, self._cur_lot_group)
        if grp is None:
            return True
        return (
            self._cur_lot_group != grp.name
            or sum(1 for g in tbl.groups if g.name == grp.name) > 1
        )

    def _warn_dup_group_readonly(self, kind_label: str, sel_iid: str) -> None:
        messagebox.showwarning(
            "同名分组只读",
            f"{kind_label}存在同名分组或无法唯一定位当前分组（{sel_iid}），普通编辑器仅支持只读浏览，"
            "禁止添加、修改或删除，以避免误改同名分组。\n\n"
            "请使用全局引用批量替换功能精确定位处理。",
            parent=self,
        )

    def _refresh_shop_groups(self) -> None:
        self.shop_grp_tree.delete(*self.shop_grp_tree.get_children())
        self._shop_grp_iid_to_idx.clear()
        self._dup_shop_group_iids.clear()
        if not self.session:
            return
        tbl = self.session.shops_table()
        if not tbl:
            return
        name_counts = collections.Counter(g.name for g in tbl.groups)
        q = self._shop_q.get().strip().lower()
        for g_idx, g in enumerate(tbl.groups):
            g_lbl = self.session.shop_group_label(g.name)
            is_dup = name_counts[g.name] > 1
            if is_dup:
                g_iid = f"{g.name}#{g_idx}"
                disp_lbl = f"{g_lbl} [#{g_idx} · 同名只读]"
                self._dup_shop_group_iids.add(g_iid)
            else:
                g_iid = g.name
                disp_lbl = g_lbl
            self._shop_grp_iid_to_idx[g_iid] = g_idx
            if q:
                in_grp = q in g.name.lower() or q in g_lbl.lower() or any(
                    q in str(r.values.get("アイテム", "")).lower()
                    or q in self.session.item_name(str(r.values.get("アイテム", ""))).lower()
                    for r in g.rows
                )
                if not in_grp:
                    continue
            self.shop_grp_tree.insert("", "end", iid=g_iid, text=disp_lbl, values=(len(g.rows),))

    def _on_shop_group_select(self, _e=None) -> None:
        sel = self.shop_grp_tree.selection()
        if not sel or not self.session:
            return
        if sel[0] == self._cur_shop_group:
            return
        self._cur_shop_group = sel[0]
        self._cur_shop_idx = None
        self._shop_form_snapshot = None
        self._refresh_shop_items()

    def _refresh_shop_items(self) -> None:
        self.shop_item_tree.delete(*self.shop_item_tree.get_children())
        if not self.session or not self._cur_shop_group:
            return
        tbl = self.session.shops_table()
        grp = self._resolve_shop_group(tbl, self._cur_shop_group)
        if not grp:
            return
        is_dup = self._is_cur_shop_group_dup()
        ro_sfx = " [同名只读]" if is_dup else ""
        self.shop_grp_lbl.configure(text=f"{self.session.shop_group_label(grp.name)}{ro_sfx} · 共 {len(grp.rows)} 件商品")
        for i, r in enumerate(grp.rows):
            iid = str(r.values.get("アイテム", ""))
            zh = self.session.item_name(iid) or iid
            self.shop_item_tree.insert(
                "", "end", iid=f"S:{i}", text=zh,
                values=(r.values.get("値段", 0), r.values.get("在庫数", 0), iid),
            )

    def _on_shop_item_select(self, _e=None, *, force: bool = False) -> None:
        sel = self.shop_item_tree.selection()
        if not sel or not self.session or not self._cur_shop_group:
            return
        idx = int(sel[0][2:])
        if not force and idx == self._cur_shop_idx:
            return
        self._cur_shop_idx = idx
        grp = self._resolve_shop_group(self.session.shops_table(), self._cur_shop_group)
        if grp is None or not (0 <= idx < len(grp.rows)):
            return
        r = grp.rows[idx]
        iid = str(r.values.get("アイテム", ""))
        is_dup = self._is_cur_shop_group_dup()
        ro_sfx = " [同名只读]" if is_dup else ""
        self.s_title.configure(text=f"{self.session.shop_group_label(grp.name)}[{idx}]{ro_sfx} · {self.session.item_name(iid)}")
        for k, var in self.s_vars.items():
            v = r.values.get(k, "")
            var.set(", ".join(str(x) for x in v) if isinstance(v, list) else str(v))
        self.s_item_lbl.configure(text=self.session.item_name(iid))
        self._shop_form_snapshot = None if is_dup else self._snapshot_shop_form()

    def _pick_shop_item(self) -> None:
        if not self.session:
            return
        dlg = ItemPickerDialog(
            self,
            "选择商店出售道具",
            self.session.item_picker_entries(),
            self.p,
            initial_value=self.s_vars["アイテム"].get().strip(),
        )
        self.wait_window(dlg)
        if dlg.result is not None:
            self.s_vars["アイテム"].set(dlg.result)
            self.s_item_lbl.configure(text=self.session.item_name(dlg.result))

    def _apply_shop_edit(self) -> bool:
        if not self.session or not self._cur_shop_group or self._cur_shop_idx is None:
            return False
        if self._is_cur_shop_group_dup():
            self._warn_dup_group_readonly("商店", self._cur_shop_group)
            return False
        try:
            vals = {k: var.get() for k, var in self.s_vars.items()}
            self.session.update_shop_row(self._cur_shop_group, self._cur_shop_idx, vals)
        except Exception as exc:
            messagebox.showerror("商店编辑失败", str(exc), parent=self)
            return False
        keep = f"S:{self._cur_shop_idx}"
        self._shop_form_snapshot = self._snapshot_shop_form()
        self._refresh_shop_items()
        if self.shop_item_tree.exists(keep):
            self.shop_item_tree.selection_set(keep)
        self._update_dirty_lbl()
        self._set_status(f"已更新商店 {self._cur_shop_group}[{self._cur_shop_idx}]")
        self._notify_data_changed()
        return True

    def _add_shop_item(self) -> None:
        if not self.session or not self._cur_shop_group:
            return
        if self._is_cur_shop_group_dup():
            self._warn_dup_group_readonly("商店", self._cur_shop_group)
            return
        dlg = ItemPickerDialog(self, f"添加到 {self._cur_shop_group}", self.session.item_picker_entries(), self.p)
        self.wait_window(dlg)
        if not dlg.result:
            return
        idx = self.session.add_shop_row(self._cur_shop_group, dlg.result)
        self._refresh_shop_items()
        self._refresh_shop_groups()
        self.shop_item_tree.selection_set(f"S:{idx}")
        self._on_shop_item_select(force=True)
        self._update_dirty_lbl()
        self._notify_data_changed()

    def _remove_shop_item(self) -> None:
        if not self.session or not self._cur_shop_group or self._cur_shop_idx is None:
            return
        if self._is_cur_shop_group_dup():
            self._warn_dup_group_readonly("商店", self._cur_shop_group)
            return
        self.session.remove_shop_row(self._cur_shop_group, self._cur_shop_idx)
        self._cur_shop_idx = None
        self._shop_form_snapshot = None
        self._refresh_shop_items()
        self._refresh_shop_groups()
        self._update_dirty_lbl()
        self._notify_data_changed()

    def _refresh_lottery_groups(self) -> None:
        self.lot_grp_tree.delete(*self.lot_grp_tree.get_children())
        self._lot_grp_iid_to_idx.clear()
        self._dup_lot_group_iids.clear()
        if not self.session:
            return
        tbl = self.session.lottery_table()
        if not tbl:
            return
        name_counts = collections.Counter(g.name for g in tbl.groups)
        q = self._lot_q.get().strip().lower()
        for g_idx, g in enumerate(tbl.groups):
            g_lbl = self.session.lottery_group_label(g.name)
            is_dup = name_counts[g.name] > 1
            if is_dup:
                g_iid = f"{g.name}#{g_idx}"
                disp_lbl = f"{g_lbl} [#{g_idx} · 同名只读]"
                self._dup_lot_group_iids.add(g_iid)
            else:
                g_iid = g.name
                disp_lbl = g_lbl
            self._lot_grp_iid_to_idx[g_iid] = g_idx
            if q:
                in_grp = q in g.name.lower() or q in g_lbl.lower() or any(
                    q in str(r.values.get("アイテム", "")).lower()
                    or q in self.session.item_name(str(r.values.get("アイテム", ""))).lower()
                    for r in g.rows
                )
                if not in_grp:
                    continue
            self.lot_grp_tree.insert("", "end", iid=g_iid, text=disp_lbl, values=(len(g.rows),))

    def _on_lottery_group_select(self, _e=None) -> None:
        sel = self.lot_grp_tree.selection()
        if not sel or not self.session:
            return
        if sel[0] == self._cur_lot_group:
            return
        self._cur_lot_group = sel[0]
        self._cur_lot_idx = None
        self._lottery_form_snapshot = None
        self._refresh_lottery_items()

    def _refresh_lottery_items(self) -> None:
        self.lot_item_tree.delete(*self.lot_item_tree.get_children())
        if not self.session or not self._cur_lot_group:
            return
        tbl = self.session.lottery_table()
        grp = self._resolve_lottery_group(tbl, self._cur_lot_group)
        if not grp:
            return
        is_dup = self._is_cur_lot_group_dup()
        ro_sfx = " [同名只读]" if is_dup else ""
        self.lot_grp_lbl.configure(text=f"{self.session.lottery_group_label(grp.name)}{ro_sfx} · 共 {len(grp.rows)} 条")
        for i, r in enumerate(grp.rows):
            iid = str(r.values.get("アイテム", ""))
            zh = self.session.item_name(iid) or iid
            cond = ", ".join(r.values.get("条件", []))
            self.lot_item_tree.insert(
                "", "end", iid=f"L:{i}", text=zh,
                values=(r.values.get("比重", 0), iid, cond),
            )

    def _on_lottery_item_select(self, _e=None, *, force: bool = False) -> None:
        sel = self.lot_item_tree.selection()
        if not sel or not self.session or not self._cur_lot_group:
            return
        idx = int(sel[0][2:])
        if not force and idx == self._cur_lot_idx:
            return
        self._cur_lot_idx = idx
        grp = self._resolve_lottery_group(self.session.lottery_table(), self._cur_lot_group)
        if grp is None or not (0 <= idx < len(grp.rows)):
            return
        r = grp.rows[idx]
        iid = str(r.values.get("アイテム", ""))
        is_dup = self._is_cur_lot_group_dup()
        ro_sfx = " [同名只读]" if is_dup else ""
        self.l_title.configure(text=f"{self.session.lottery_group_label(grp.name)}[{idx}]{ro_sfx} · {self.session.item_name(iid)}")
        self.l_vars["アイテム"].set(iid)
        self.l_vars["比重"].set(str(r.values.get("比重", 0)))
        self.l_vars["条件"].set(", ".join(r.values.get("条件", [])))
        self.l_item_lbl.configure(text=self.session.item_name(iid))
        self._lottery_form_snapshot = None if is_dup else self._snapshot_lottery_form()

    def _pick_lottery_item(self) -> None:
        if not self.session:
            return
        dlg = ItemPickerDialog(
            self,
            "选择抽奖道具",
            self.session.item_picker_entries(),
            self.p,
            initial_value=self.l_vars["アイテム"].get().strip(),
        )
        self.wait_window(dlg)
        if dlg.result is not None:
            self.l_vars["アイテム"].set(dlg.result)
            self.l_item_lbl.configure(text=self.session.item_name(dlg.result))

    def _apply_lottery_edit(self) -> bool:
        if not self.session or not self._cur_lot_group or self._cur_lot_idx is None:
            return False
        if self._is_cur_lot_group_dup():
            self._warn_dup_group_readonly("抽奖池", self._cur_lot_group)
            return False
        try:
            vals = {k: var.get() for k, var in self.l_vars.items()}
            outcome = guard_ui.guarded_edit(self, "", lambda trial: trial.update_lottery_row(self._cur_lot_group, self._cur_lot_idx, vals),
                template=guard_ui.guard.template_key("item_lottery", self._cur_lot_group))
            if outcome is None:
                return False
        except Exception as exc:
            messagebox.showerror("抽奖池编辑失败", str(exc), parent=self)
            return False
        keep = f"L:{self._cur_lot_idx}"
        self._lottery_form_snapshot = self._snapshot_lottery_form()
        self._refresh_lottery_items()
        if self.lot_item_tree.exists(keep):
            self.lot_item_tree.selection_set(keep)
        self._update_dirty_lbl()
        self._set_status(f"已更新抽奖池 {self._cur_lot_group}[{self._cur_lot_idx}]")
        self._notify_data_changed()
        return True

    def _add_lottery_item(self) -> None:
        if not self.session or not self._cur_lot_group:
            return
        if self._is_cur_lot_group_dup():
            self._warn_dup_group_readonly("抽奖池", self._cur_lot_group)
            return
        dlg = ItemPickerDialog(self, f"添加到 {self._cur_lot_group}", self.session.item_picker_entries(), self.p)
        self.wait_window(dlg)
        if not dlg.result:
            return
        outcome = guard_ui.guarded_edit(self, "", lambda trial: trial.add_lottery_row(self._cur_lot_group, dlg.result),
            template=guard_ui.guard.template_key("item_lottery", self._cur_lot_group))
        if outcome is None:
            return False
        idx = outcome.value
        self._refresh_lottery_items()
        self._refresh_lottery_groups()
        self.lot_item_tree.selection_set(f"L:{idx}")
        self._on_lottery_item_select(force=True)
        self._update_dirty_lbl()
        self._notify_data_changed()

    def _remove_lottery_item(self) -> None:
        if not self.session or not self._cur_lot_group or self._cur_lot_idx is None:
            return
        if self._is_cur_lot_group_dup():
            self._warn_dup_group_readonly("抽奖池", self._cur_lot_group)
            return
        outcome = guard_ui.guarded_edit(self, "", lambda trial: trial.remove_lottery_row(self._cur_lot_group, self._cur_lot_idx),
            template=guard_ui.guard.template_key("item_lottery", self._cur_lot_group))
        if outcome is None:
            return False
        self._cur_lot_idx = None
        self._lottery_form_snapshot = None
        self._refresh_lottery_items()
        self._refresh_lottery_groups()
        self._update_dirty_lbl()
        self._notify_data_changed()

    def _refresh_value_and_category(self) -> None:
        self.val_tree.delete(*self.val_tree.get_children())
        self.cat_tree.delete(*self.cat_tree.get_children())
        if not self.session:
            return
        vt = self.session.value_table()
        if vt:
            for i, r in enumerate(vt.rows):
                k_zh = r.key.replace("レベル", "等级 ")
                self.val_tree.insert(
                    "", "end", iid=f"V:{i}", text=k_zh,
                    values=(r.values.get("必要因果値", 0), r.values.get("廃棄因果値", 0)),
                )
        ct = self.session.category_table()
        if ct:
            for i, r in enumerate(ct.rows):
                self.cat_tree.insert(
                    "", "end", iid=f"C:{i}", text=self.session.category_tag_label(r.key),
                    values=(r.key, i),
                )

    def _on_val_select(self, _e=None) -> None:
        sel = self.val_tree.selection()
        if not sel or not self.session:
            return
        idx = int(sel[0][2:])
        self._cur_val_idx = idx
        r = self.session.value_table().rows[idx]
        self.v_req.set(str(r.values.get("必要因果値", 0)))
        self.v_scrap.set(str(r.values.get("廃棄因果値", 0)))
        self._val_form_snapshot = self._snapshot_val_form()

    def _apply_val_edit(self) -> bool:
        if not self.session or self._cur_val_idx is None:
            return False
        try:
            self.session.update_value_row(self._cur_val_idx, int(self.v_req.get()), int(self.v_scrap.get()))
        except Exception as exc:
            messagebox.showerror("修改失败", str(exc), parent=self)
            return False
        keep = f"V:{self._cur_val_idx}"
        self._val_form_snapshot = self._snapshot_val_form()
        self._refresh_value_and_category()
        if self.val_tree.exists(keep):
            self.val_tree.selection_set(keep)
        self._update_dirty_lbl()
        self._notify_data_changed()
        return True
