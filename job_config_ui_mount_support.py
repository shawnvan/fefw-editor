"""job_config_ui_mount_support.py - Mixin for the Job editor Mount (坐骑与移动) and Support (支援效果) tabs."""
from __future__ import annotations

import tkinter as tk
from tkinter import messagebox, simpledialog, ttk
from typing import Any

import job_config as jc
from job_config_ui_dialogs import _SimpleListPickerDialog
import mod_ref_ui as guard_ui
from mod_ui_theme import ScrolledTreeview, SectionCard
from mod_ui_widgets import SkillPickerDialog


class JobMountSupportUiMixin:
    """Mount/ride (坐骑与移动) and support-effect group (支援効果) tab builders and handlers."""

    def _build_mount_tab(self, parent: ttk.Frame) -> None:
        c1 = SectionCard(parent, title="坐骑与下马形态配置")
        c1.pack(fill="x", pady=(0, 8))
        g = c1.content
        g.columnconfigure(1, weight=1)

        ttk.Label(g, text="默认坐骑 (乗り物):", style="Muted.TLabel").grid(row=0, column=0, sticky="w", pady=3)
        self._mount_vars["乗り物"] = tk.StringVar()
        self._ride_cb = ttk.Combobox(g, textvariable=self._mount_vars["乗り物"])
        self._ride_cb.grid(row=0, column=1, columnspan=2, sticky="ew", padx=(6, 0), pady=3)
        self._ride_cb.bind("<<ComboboxSelected>>", lambda _e: self._refresh_mount_detail())

        ttk.Label(g, text="下马形态 (下馬先 ref):", style="Muted.TLabel").grid(row=1, column=0, sticky="w", pady=3)
        self._mount_vars["下馬先"] = tk.StringVar()
        ttk.Entry(g, textvariable=self._mount_vars["下馬先"]).grid(row=1, column=1, sticky="ew", padx=(6, 6), pady=3)
        dm_btns = ttk.Frame(g, style="Card.TFrame")
        dm_btns.grid(row=1, column=2, sticky="e", pady=3)
        ttk.Button(dm_btns, text="选择…", style="Small.TButton", command=lambda: self._pick_job_into(self._mount_vars, "下馬先")).pack(side="left", padx=(0, 4))
        ttk.Button(dm_btns, text="清空", style="Small.TButton", command=lambda: self._mount_vars["下馬先"].set("")).pack(side="left")

        num_grid = ttk.Frame(g, style="Card.TFrame")
        num_grid.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(4, 0))
        for ri, (f1, l1, f2, l2) in enumerate(
            (
                ("占有サイズ", "占用尺寸", "継続ターン", "持续回合（推断）"),
                ("戦闘範囲小", "小战斗范围", "戦闘範囲大", "大战斗范围"),
            ),
        ):
            ttk.Label(num_grid, text=f"{l1}:", style="Muted.TLabel").grid(row=ri, column=0, sticky="w", pady=3)
            self._mount_vars[f1] = tk.StringVar()
            ttk.Entry(num_grid, textvariable=self._mount_vars[f1], width=10).grid(row=ri, column=1, sticky="w", padx=(6, 18), pady=3)
            ttk.Label(num_grid, text=f"{l2}:", style="Muted.TLabel").grid(row=ri, column=2, sticky="w", pady=3)
            self._mount_vars[f2] = tk.StringVar()
            ttk.Entry(num_grid, textvariable=self._mount_vars[f2], width=10).grid(row=ri, column=3, sticky="w", padx=(6, 0), pady=3)

        pbar = ttk.Frame(g, style="Card.TFrame")
        pbar.grid(row=3, column=0, columnspan=3, sticky="w", pady=(6, 0))
        self._dismount_status_lbl = ttk.Label(pbar, text="", style="Muted.TLabel")
        self._dismount_status_lbl.pack(side="left", padx=(0, 10))
        ttk.Button(pbar, text="切换至对应下马/骑乘形态 →", style="Small.TButton", command=self._switch_to_dismount_partner).pack(side="left", padx=(0, 6))
        ttk.Button(
            pbar, text="同步成长与技能至对应形态", style="Small.TButton",
            command=lambda: self._sync_dismount_sections(("stat_group:", "stat_group:#3", "stat_group:#4", "stat_group:#5", "weapons", "skills")),
        ).pack(side="left", padx=(0, 6))
        ttk.Button(
            pbar, text="批量修改移动力…", style="Small.TButton",
            command=lambda: self._open_batch_edit_dialog(initial_op="move"),
        ).pack(side="left")

        c2 = SectionCard(parent, title="坐骑详细信息（当前兵种关联的 Job.bin :: 乗り物）")
        c2.pack(fill="x", pady=(0, 8))
        self.mount_detail_text = tk.Text(c2.content, height=4, width=28, wrap="word", state="disabled")
        self.mount_detail_text.pack(fill="x")

        # Card 2b: Lightweight 乗り物 (28 rides) editor
        c2b = SectionCard(
            parent,
            title="坐骑配置编辑（Job.bin :: 乗り物 · 28 条现有坐骑参数、骑乘技能与 Lv1~10 补正）",
            subtitle="不新增/删除坐骑行，直接修改现有坐骑参数并安全导出；多兵种共享同一坐骑时修改会同时生效",
        )
        c2b.pack(fill="x", pady=(0, 8))
        rb = c2b.content

        rsel = ttk.Frame(rb, style="Card.TFrame")
        rsel.pack(fill="x", pady=(0, 4))
        ttk.Label(rsel, text="编辑坐骑:", style="Muted.TLabel").pack(side="left")
        self._ride_sel_cb = ttk.Combobox(rsel, textvariable=self._ride_sel_var, state="readonly", width=26)
        self._ride_sel_cb.pack(side="left", padx=(6, 6))
        self._ride_sel_cb.bind("<<ComboboxSelected>>", self._on_ride_selected)
        ttk.Button(rsel, text="定位当前兵种坐骑", style="Small.TButton", command=self._locate_current_job_ride).pack(
            side="left", padx=(0, 8)
        )
        self._ride_origin_lbl = ttk.Label(rsel, text="", style="Muted.TLabel")
        self._ride_origin_lbl.pack(side="left")

        rtop_ops = ttk.Frame(rb, style="Card.TFrame")
        rtop_ops.pack(fill="x", pady=(0, 4))
        self._ride_undo_btn = ttk.Button(rtop_ops, text="撤销本坐骑修改", style="Small.TButton", command=self._undo_current_ride)
        self._ride_undo_btn.pack(side="left", padx=(0, 6))
        self._ride_restore_btn = ttk.Button(rtop_ops, text="恢复本坐骑原版", style="Small.TButton", command=self._restore_current_ride_vanilla)
        self._ride_restore_btn.pack(side="left")

        self._ride_share_lbl = ttk.Label(rb, text="", style="Muted.TLabel", wraplength=740, justify="left")
        self._ride_share_lbl.pack(anchor="w", pady=(0, 6))

        # Scalar params grid
        sgrid = ttk.Frame(rb, style="Card.TFrame")
        sgrid.pack(fill="x", pady=(0, 6))
        self._ride_scalar_widgets = []
        for idx, (fname, zh, _ft) in enumerate(jc.RIDE_SCALAR_FIELDS):
            rr_i, cc_i = divmod(idx, 3)
            ttk.Label(sgrid, text=f"{zh}:", style="Muted.TLabel").grid(
                row=rr_i, column=cc_i * 2, sticky="w", pady=2, padx=(8 if cc_i else 0, 4)
            )
            v = tk.StringVar()
            v.trace_add("write", self._mark_ride_dirty)
            self._ride_scalar_vars[fname] = v
            if fname == "種類":
                w = ttk.Combobox(
                    sgrid,
                    textvariable=v,
                    width=13,
                    state="readonly",
                    values=[f"{k}: {t}" for k, t in jc.RIDE_KIND_LABELS.items()],
                )
            else:
                w = ttk.Entry(sgrid, textvariable=v, width=10)
            w.grid(row=rr_i, column=cc_i * 2 + 1, sticky="ew", pady=2)
            self._ride_scalar_widgets.append(w)
        for ci in range(3):
            sgrid.columnconfigure(ci * 2 + 1, weight=1)

        # Riding skills (Stage 1 & Stage 2)
        sk_box = ttk.Frame(rb, style="Card.TFrame")
        sk_box.pack(fill="x", pady=(2, 6))
        self._ride_skill_trees: dict[str, ttk.Treeview] = {}
        self._ride_skill_btns: list[ttk.Button] = []
        for col_idx, (sf, slbl) in enumerate(jc.RIDE_SKILL_ARRAY_FIELDS):
            sub_f = ttk.Frame(sk_box, style="Card.TFrame")
            sub_f.grid(row=0, column=col_idx, sticky="nsew", padx=(0 if col_idx == 0 else 8, 0))
            sk_box.columnconfigure(col_idx, weight=1)
            hdr_s = ttk.Frame(sub_f, style="Card.TFrame")
            hdr_s.pack(fill="x", pady=(0, 2))
            ttk.Label(hdr_s, text=slbl, style="CardBold.TLabel").pack(side="left")
            b_add = ttk.Button(hdr_s, text="+添加", style="Small.TButton", command=lambda f=sf: self._add_ride_skill(f))
            b_del = ttk.Button(hdr_s, text="删除", style="Small.TButton", command=lambda f=sf: self._remove_ride_skill(f))
            b_jmp = ttk.Button(hdr_s, text="跳转→", style="Small.TButton", command=lambda f=sf: self._jump_ride_skill(f))
            b_jmp.pack(side="right")
            b_del.pack(side="right", padx=(0, 4))
            b_add.pack(side="right", padx=(0, 4))
            self._ride_skill_btns.extend((b_add, b_del))
            sw = ScrolledTreeview(sub_f, columns=("sid",), show="tree headings", selectmode="browse")
            sw.pack(fill="x")
            tr = sw.tree
            tr.configure(height=3)
            tr.heading("#0", text="技能名称", anchor="w")
            tr.heading("sid", text="SID", anchor="w")
            tr.column("#0", width=110, minwidth=70)
            tr.column("sid", width=140, minwidth=90)
            tr.bind("<Double-1>", lambda _e, f=sf: self._jump_ride_skill(f))
            self._ride_skill_trees[sf] = tr

        # Lv1~10 stat bonus overview Treeview + single-tier 11-stat editor
        ttk.Label(
            rb,
            text="Lv1~Lv10 坐骑属性补正（-99~99，点击任意阶段行载入下方编辑）:",
            style="Muted.TLabel",
        ).pack(anchor="w", pady=(2, 2))
        stat_cols = tuple(jp for jp, _ in jc.STAT_FIELDS)
        twrap = ScrolledTreeview(rb, columns=stat_cols, show="tree headings", selectmode="browse")
        twrap.pack(fill="x", pady=(0, 6))
        self.ride_tiers_tree = twrap.tree
        self.ride_tiers_tree.configure(height=5)
        self.ride_tiers_tree.heading("#0", text="阶段", anchor="w")
        self.ride_tiers_tree.column("#0", width=52, minwidth=46, stretch=False)
        for jp, zh in jc.STAT_FIELDS:
            self.ride_tiers_tree.heading(jp, text=zh[:2], anchor="center")
            self.ride_tiers_tree.column(jp, width=42, minwidth=34, anchor="center")
        self.ride_tiers_tree.bind("<<TreeviewSelect>>", self._on_ride_tier_tree_select)

        tbar = ttk.Frame(rb, style="Card.TFrame")
        tbar.pack(fill="x", pady=(0, 4))
        ttk.Label(tbar, text="当前编辑阶段:", style="Muted.TLabel").pack(side="left")
        self._ride_tier_cb = ttk.Combobox(
            tbar,
            textvariable=self._ride_tier_var,
            state="readonly",
            width=7,
            values=[f"Lv{i}" for i in range(1, jc.RIDE_STAT_TIERS + 1)],
        )
        self._ride_tier_cb.pack(side="left", padx=(6, 10))
        self._ride_tier_cb.bind("<<ComboboxSelected>>", self._on_ride_tier_combo_select)

        rstat_grid = ttk.Frame(rb, style="Card.TFrame")
        rstat_grid.pack(fill="x", pady=(0, 6))
        self._ride_stat_vars = {}
        self._ride_stat_entries = {}
        for idx, (jp, zh) in enumerate(jc.STAT_FIELDS):
            ttk.Label(rstat_grid, text=zh[:2], style="Muted.TLabel").grid(row=0, column=idx, padx=2)
            sv = tk.StringVar()
            sv.trace_add("write", self._mark_ride_dirty)
            ent = ttk.Entry(rstat_grid, textvariable=sv, width=4, justify="center")
            ent.grid(row=1, column=idx, sticky="ew", padx=2, pady=2)
            rstat_grid.columnconfigure(idx, weight=1)
            self._ride_stat_vars[jp] = sv
            self._ride_stat_entries[jp] = ent

        rapply = ttk.Frame(rb, style="Card.TFrame")
        rapply.pack(fill="x")
        self._ride_apply_btn = ttk.Button(
            rapply, text="应用坐骑修改", style="Accent.TButton", command=self._apply_ride_edits
        )
        self._ride_apply_btn.pack(side="left", padx=(0, 6))
        self._ride_delta_btn = ttk.Button(
            rapply, text="Lv1~10 战斗属性 +N", style="Small.TButton", command=self._quick_ride_all_tiers_delta
        )
        self._ride_delta_btn.pack(side="left")

        c3 = SectionCard(parent, title="骑乘与下马形态属性差异对比")
        c3.pack(fill="x")
        self.dismount_diff_text = tk.Text(c3.content, height=6, width=28, wrap="word", state="disabled")
        self.dismount_diff_text.pack(fill="x")

    def _build_support_tab(self, parent: ttk.Frame) -> None:
        # Card 1: Current job binding
        c1 = SectionCard(parent, title="当前兵种关联的支援效果（兵種.支援効果）")
        c1.pack(fill="x", pady=(0, 8))
        b1 = c1.content
        r1 = ttk.Frame(b1, style="Card.TFrame")
        r1.pack(fill="x", pady=(0, 4))
        ttk.Label(r1, text="当前兵种支援组:", style="Muted.TLabel").pack(side="left")
        self._sup_bind_cb = ttk.Combobox(r1, textvariable=self._sup_bind_var, state="readonly", width=18)
        self._sup_bind_cb.pack(side="left", padx=(6, 6))
        ttk.Button(r1, text="应用绑定", style="Accent.TButton", command=self._apply_job_support_binding).pack(
            side="left", padx=(0, 6)
        )
        ttk.Button(r1, text="定位至当前组", style="Small.TButton", command=self._locate_current_job_support_group).pack(
            side="left"
        )

        r1b = ttk.Frame(b1, style="Card.TFrame")
        r1b.pack(fill="x")
        ttk.Button(
            r1b,
            text="克隆为当前兵种独立分组…",
            style="Small.TButton",
            command=lambda: self._clone_support_group_dialog(assign_current_job=True),
        ).pack(side="left", padx=(0, 8))
        self._sup_bind_hint_lbl = ttk.Label(r1b, text="", style="Muted.TLabel")
        self._sup_bind_hint_lbl.pack(side="left")

        # Card 2: Support group 5x9 editor
        c2 = SectionCard(parent, title="支援效果分组数值编辑（Job.bin :: 支援効果，s16 整数）")
        c2.pack(fill="x", pady=(0, 8))
        b2 = c2.content

        sel_row = ttk.Frame(b2, style="Card.TFrame")
        sel_row.pack(fill="x", pady=(0, 4))
        ttk.Label(sel_row, text="编辑分组:", style="Muted.TLabel").pack(side="left")
        self._sup_group_cb = ttk.Combobox(sel_row, textvariable=self._sup_group_var, state="readonly", width=22)
        self._sup_group_cb.pack(side="left", padx=(6, 8))
        self._sup_group_cb.bind("<<ComboboxSelected>>", self._on_support_group_selected)
        self._sup_origin_lbl = ttk.Label(sel_row, text="", style="Muted.TLabel")
        self._sup_origin_lbl.pack(side="left")

        op_row = ttk.Frame(b2, style="Card.TFrame")
        op_row.pack(fill="x", pady=(0, 6))
        ttk.Button(
            op_row,
            text="克隆当前组…",
            style="Small.TButton",
            command=lambda: self._clone_support_group_dialog(assign_current_job=False),
        ).pack(side="left", padx=(0, 4))
        self._sup_del_btn = ttk.Button(
            op_row, text="删除新增组", style="Small.TButton", command=self._delete_current_support_group
        )
        self._sup_del_btn.pack(side="left", padx=(0, 4))
        ttk.Button(op_row, text="撤销本组修改", style="Small.TButton", command=self._undo_current_support_group).pack(
            side="left", padx=(0, 4)
        )
        ttk.Button(
            op_row, text="恢复本组原版", style="Small.TButton", command=self._restore_current_support_group_vanilla
        ).pack(side="left")

        self._sup_share_lbl = ttk.Label(b2, text="", style="Muted.TLabel", wraplength=540, justify="left")
        self._sup_share_lbl.pack(anchor="w", pady=(0, 6))

        # 5 stages x 9 stats fixed-width compact matrix
        grid_f = ttk.Frame(b2, style="Card.TFrame")
        grid_f.pack(fill="x", pady=(0, 6))
        ttk.Label(grid_f, text="阶段", style="SectionTitle.TLabel").grid(row=0, column=0, sticky="w", padx=(0, 6), pady=3)
        for ci, (jp, zh) in enumerate(jc.SUPPORT_STAT_FIELDS, start=1):
            grid_f.columnconfigure(ci, minsize=46)
            short_zh = {"物理攻击": "物攻", "魔法攻击": "魔攻", "物理防御": "物防", "魔法防御": "魔防", "攻击速度": "攻速"}.get(zh, zh)
            ttk.Label(grid_f, text=short_zh, style="Card.TLabel", justify="center").grid(
                row=0, column=ci, sticky="n", padx=2, pady=3
            )

        self._sup_cell_vars = []
        self._sup_cell_entries = []
        for ri, st_lbl in enumerate(jc.SUPPORT_STAGE_LABELS):
            ttk.Label(grid_f, text=st_lbl, style="Muted.TLabel").grid(row=ri + 1, column=0, sticky="w", padx=(0, 6), pady=1)
            row_vars: dict[str, tk.StringVar] = {}
            row_ents: dict[str, ttk.Entry] = {}
            for ci, (jp, _zh) in enumerate(jc.SUPPORT_STAT_FIELDS, start=1):
                sv = tk.StringVar(value="0")
                sv.trace_add("write", self._mark_support_dirty)
                ent = ttk.Entry(grid_f, textvariable=sv, width=4, justify="right", style="Stat.TEntry")
                ent.grid(row=ri + 1, column=ci, sticky="", padx=2, pady=1)
                row_vars[jp] = sv
                row_ents[jp] = ent
            self._sup_cell_vars.append(row_vars)
            self._sup_cell_entries.append(row_ents)

        apply_row = ttk.Frame(b2, style="Card.TFrame")
        apply_row.pack(fill="x")
        self._sup_apply_btn = ttk.Button(
            apply_row, text="应用本组数值修改", style="Accent.TButton", command=self._apply_support_group_edits
        )
        self._sup_apply_btn.pack(side="left", padx=(0, 6))
        self._sup_delta_btn = ttk.Button(
            apply_row, text="Lv1~4 全项 +N", style="Small.TButton", command=self._quick_support_delta
        )
        self._sup_delta_btn.pack(side="left", padx=(0, 6))
        self._sup_copy_btn = ttk.Button(
            apply_row, text="从其他分组复制数值…", style="Small.TButton", command=self._copy_support_from_other
        )
        self._sup_copy_btn.pack(side="left")

        # Card 3: Jobs sharing this support group
        c3 = SectionCard(parent, title="关联同一支援效果组的兵种（双击或点按钮跳转）")
        c3.pack(fill="x")
        b3 = c3.content
        bar3 = ttk.Frame(b3, style="Card.TFrame")
        bar3.pack(fill="x", pady=(0, 4))
        self._sup_users_count_lbl = ttk.Label(bar3, text="0 个关联兵种", style="Muted.TLabel")
        self._sup_users_count_lbl.pack(side="left")
        ttk.Button(bar3, text="跳转选中兵种 →", style="Small.TButton", command=self._jump_support_user_job).pack(side="right")

        uwrap = ScrolledTreeview(b3, columns=("rank", "origin", "jid"), show="tree headings", selectmode="browse")
        uwrap.pack(fill="x")
        self.sup_users_tree = uwrap.tree
        self.sup_users_tree.configure(height=5)
        self.sup_users_tree.heading("#0", text="兵种名称", anchor="w")
        self.sup_users_tree.heading("rank", text="阶位", anchor="w")
        self.sup_users_tree.heading("origin", text="来源", anchor="w")
        self.sup_users_tree.heading("jid", text="JID", anchor="w")
        self.sup_users_tree.column("#0", width=150)
        self.sup_users_tree.column("rank", width=70, stretch=False)
        self.sup_users_tree.column("origin", width=90, stretch=False)
        self.sup_users_tree.column("jid", width=180)
        self.sup_users_tree.bind("<Double-1>", lambda _e: self._jump_support_user_job())

    def _update_support_hint(self) -> None:
        if not self.session:
            return
        gname = self._basic_vars["支援効果"].get().strip()
        users = self.session.jobs_using_support(gname)
        preview = self.session.support_group_max_preview(gname)
        self._support_hint_lbl.configure(
            text=f"支援组「{gname or '無し'}」被 {len(users)} 个兵种共享 · 满级加成: {preview}"
        )
        self._update_support_bind_hint(gname)

    def _update_support_bind_hint(self, gname: str) -> None:
        if not self.session:
            return
        users = self.session.jobs_using_support(gname)
        preview = self.session.support_group_max_preview(gname)
        self._sup_bind_hint_lbl.configure(text=f"满级加成: {preview} · 共 {len(users)} 个兵种使用")

    def _open_support_tab_for_current_job(self) -> None:
        if not self.session:
            return
        gname = self._basic_vars["支援効果"].get().strip()
        self.tabs.select(self._tab_support_panel)
        if gname and gname in self.session.support_group_names() and gname != self._cur_support_group:
            if self._guard_support_draft(f"切换到支援组 {gname}"):
                self._populate_support_group(gname)

    def _mark_support_dirty(self, *_args: Any) -> None:
        if self._support_populating or not self.session or not self._cur_support_group:
            return
        if not self._support_dirty:
            self._support_dirty = True
            self._update_dirty_lbl()

    def _guard_support_draft(self, action_label: str) -> bool:
        if not self._support_dirty or not self._cur_support_group:
            return True
        ans = messagebox.askyesnocancel(
            "存在未应用的支援效果修改",
            f"当前支援效果分组「{self._cur_support_group}」有尚未应用的数值修改。\n"
            f"在「{action_label}」前是否先应用这些修改？\n\n"
            "• 是：先应用当前修改再继续\n"
            "• 否：放弃当前草稿并继续\n"
            "• 取消：留在当前分组",
            parent=self,
        )
        if ans is None:
            return False
        if ans is True:
            return self._apply_support_group_edits()
        self._support_dirty = False
        self._populate_support_group(self._cur_support_group)
        self._update_dirty_lbl()
        return True

    def _populate_support_group(self, group_name: str) -> None:
        if not self.session or not group_name:
            return
        self._support_populating = True
        try:
            self._cur_support_group = group_name
            self._sup_group_var.set(group_name)
            origin_map = {
                "vanilla": "原版",
                "mod_modified": "Mod 修改",
                "mod_added": "Mod 新增",
                "session_edited": "本次修改",
                "session_added": "本次新增",
            }
            orig = self.session.support_group_origin(group_name)
            editable = self.session.support_group_is_editable(group_name)
            is_van = self.session.support_group_is_vanilla(group_name)
            self._sup_origin_lbl.configure(text=f"状态: {origin_map.get(orig, orig)}")
            self._sup_del_btn.configure(state="disabled" if is_van else "normal")
            self._sup_apply_btn.configure(state="normal" if editable else "disabled")
            self._sup_delta_btn.configure(state="normal" if editable else "disabled")
            self._sup_copy_btn.configure(state="normal" if editable else "disabled")

            rows = self.session.support_group_summary(group_name)
            for ri, row_vars in enumerate(self._sup_cell_vars):
                for jp, sv in row_vars.items():
                    ent = self._sup_cell_entries[ri][jp]
                    if editable and ri < len(rows):
                        sv.set(str(rows[ri].get(jp, 0)))
                        ent.configure(state="normal")
                    else:
                        sv.set("-")
                        ent.configure(state="disabled")

            self._refresh_support_share_banner(group_name)
            self._refresh_support_users_tree(group_name)
            self._support_dirty = False
        finally:
            self._support_populating = False
        self._update_dirty_lbl()

    def _refresh_support_share_banner(self, group_name: str) -> None:
        if not self.session or not group_name:
            return
        editable = self.session.support_group_is_editable(group_name)
        rows = self.session.support_group_summary(group_name)
        users = self.session.jobs_using_support(group_name)
        if not editable:
            if group_name != jc.SUPPORT_EMPTY_GROUP and len(rows) != len(jc.SUPPORT_STAGE_LABELS):
                self._sup_share_lbl.configure(
                    text=(
                        f"⚠ 分组「{group_name}」包含异常阶段行数（当前 {len(rows)} 行，正常应为 "
                        f"{len(jc.SUPPORT_STAGE_LABELS)} 行），已禁止编辑；请恢复原版或检查源 Job.bin。"
                    ),
                    foreground=self.p.get("removed", "#e06c75"),
                )
            else:
                self._sup_share_lbl.configure(
                    text=f"「{group_name}」为原版 0 行空占位分组，不可编辑数值；如需为当前兵种配置支援加成，请先在上方切换分组或克隆已有分组。",
                    foreground=self.p["muted"],
                )
        elif len(users) >= 2:
            names_preview = "、".join(self.session.job_name(j) for j in users[:6])
            more = f" 等 {len(users)} 个兵种" if len(users) > 6 else f"（共 {len(users)} 个兵种）"
            self._sup_share_lbl.configure(
                text=f"⚠ 当前分组「{group_name}」由 {names_preview}{more} 共享，直接修改将同时影响全部关联兵种；如需仅修改当前兵种，请点击「克隆为当前兵种独立分组…」。",
                foreground=self.p.get("modified", "#e0a94f"),
            )
        elif len(users) == 1:
            self._sup_share_lbl.configure(
                text=f"当前分组「{group_name}」仅被 {self.session.job_name(users[0])} ({users[0]}) 独占使用，可安全独立编辑。",
                foreground=self.p.get("added", "#4caf7d"),
            )
        else:
            self._sup_share_lbl.configure(
                text=f"当前分组「{group_name}」暂未被任何兵种引用。",
                foreground=self.p["muted"],
            )

    def _refresh_support_users_tree(self, group_name: str) -> None:
        self.sup_users_tree.delete(*self.sup_users_tree.get_children())
        if not self.session or not group_name:
            self._sup_users_count_lbl.configure(text="0 个关联兵种")
            return
        users = self.session.jobs_using_support(group_name)
        self._sup_users_count_lbl.configure(text=f"共 {len(users)} 个兵种使用分组「{group_name}」")
        for jid in users:
            st = self.session.job_status(jid)
            self.sup_users_tree.insert(
                "",
                "end",
                iid=jid,
                text=st.zh_name,
                values=(jc.RANK_LABELS.get(st.rank, str(st.rank)), st.origin_status, jid),
            )

    def _on_support_group_selected(self, _e=None) -> None:
        if not self.session:
            return
        want = self._sup_group_var.get().strip()
        if not want or want == self._cur_support_group:
            return
        if not self._guard_support_draft(f"切换到支援组 {want}"):
            self._sup_group_var.set(self._cur_support_group)
            return
        self._populate_support_group(want)

    def _locate_current_job_support_group(self) -> None:
        if not self.session or not self._cur_jid:
            return
        row = self.session.find_job_row(self._cur_jid)
        if row is None:
            return
        gname = str(row.values.get("支援効果", "") or "")
        if gname and gname in self.session.support_group_names() and gname != self._cur_support_group:
            if not self._guard_support_draft(f"定位至支援组 {gname}"):
                return
            self._populate_support_group(gname)

    def _apply_job_support_binding(self) -> None:
        if not self.session or not self._cur_jid:
            return
        new_grp = self._sup_bind_var.get().strip()
        if not new_grp:
            return
        if not self._guard_overlapping_draft(["支援効果"], "修改当前兵种支援效果组"):
            return
        try:
            outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.update_job_fields(self._cur_jid, {'支援効果': new_grp}))
            if outcome is None:
                return False
            self._sync_fields_to_widgets(["支援効果"])
            self._sup_bind_var.set(new_grp)
            self._update_support_bind_hint(new_grp)
            if self._cur_support_group:
                # Preserve any unapplied 5x9 matrix draft; only refresh share warning & users list
                self._refresh_support_share_banner(self._cur_support_group)
                self._refresh_support_users_tree(self._cur_support_group)
            self._set_status(f"已将 {self._cur_jid} 支援效果组绑定为「{new_grp}」")
        except Exception as exc:
            messagebox.showerror("绑定支援组失败", str(exc), parent=self)

    def _confirm_shared_support_edit(self, group_name: str, action_desc: str) -> bool:
        assert self.session is not None
        users = self.session.jobs_using_support(group_name)
        if len(users) < 2:
            return True
        preview = "、".join(f"{self.session.job_name(j)}({j})" for j in users[:8])
        more = f" 等共 {len(users)} 个兵种" if len(users) > 8 else f"（共 {len(users)} 个兵种）"
        return bool(
            messagebox.askyesno(
                "确认修改共享支援效果组",
                f"支援效果分组「{group_name}」当前被多个兵种共享：\n{preview}{more}\n\n"
                f"继续执行「{action_desc}」将同时影响上述全部兵种。\n"
                "如果只想修改当前兵种，请点「否」后改用「克隆为当前兵种独立分组…」。\n\n确认继续？",
                parent=self,
            )
        )

    def _apply_support_group_edits(self) -> bool:
        if not self.session or not self._cur_support_group:
            return False
        gname = self._cur_support_group
        if not self.session.support_group_is_editable(gname):
            return False
        cur_rows = self.session.support_group_summary(gname)
        new_rows: list[dict[str, str]] = []
        for ri in range(len(cur_rows)):
            new_rows.append({jp: self._sup_cell_vars[ri][jp].get().strip() for jp, _ in jc.SUPPORT_STAT_FIELDS})
        # Check if anything actually changed before prompting for shared-group confirmation
        try:
            changed_preview = False
            for ri, rdict in enumerate(new_rows):
                for jp, zh in jc.SUPPORT_STAT_FIELDS:
                    iv = self.session._coerce_support_s16(f"Lv{ri}.{zh}", rdict[jp])
                    if iv != cur_rows[ri].get(jp, 0):
                        changed_preview = True
        except Exception as exc:
            messagebox.showerror("支援效果数值校验失败", str(exc), parent=self)
            return False

        if not changed_preview:
            self._support_dirty = False
            self._update_dirty_lbl()
            return True
        if not getattr(self, "impact_guard_host", None) and not self._confirm_shared_support_edit(gname, f"保存分组「{gname}」数值修改"):
            return False
        try:
            outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.update_support_group_rows(gname, new_rows),
                template=guard_ui.guard.template_key("job_support", gname))
            if outcome is None:
                return False
            gname = outcome.binding or gname
            changed = outcome.value
            self._support_dirty = False
            self._populate_support_group(gname)
            self._update_support_hint()
            self._notify_changed()
            self._set_status(f"已更新支援效果组「{gname}」（{len(changed)} 项数值变化）")
            return True
        except Exception as exc:
            messagebox.showerror("应用支援效果修改失败", str(exc), parent=self)
            return False

    def _quick_support_delta(self) -> None:
        if not self.session or not self._cur_support_group:
            return
        gname = self._cur_support_group
        if not self.session.support_group_is_editable(gname):
            return
        if not self._guard_support_draft("全项增减"):
            return
        delta = simpledialog.askinteger(
            "Lv1~4 全项增减",
            f"对支援组「{gname}」的 Lv1~Lv4 全部 9 项属性增减多少？（可填负数）",
            parent=self,
        )
        if delta is None or delta == 0:
            return
        if not getattr(self, "impact_guard_host", None) and not self._confirm_shared_support_edit(gname, f"Lv1~4 全项 {delta:+d}"):
            return
        try:
            outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.apply_support_group_delta(gname, delta, include_lv0=False),
                template=guard_ui.guard.template_key("job_support", gname))
            if outcome is None:
                return False
            gname = outcome.binding or gname
            changed = outcome.value
            self._populate_support_group(gname)
            self._update_support_hint()
            self._notify_changed()
            self._set_status(f"已对支援组「{gname}」应用 {delta:+d}（{len(changed)} 项变化）")
        except Exception as exc:
            messagebox.showerror("快捷调整失败", str(exc), parent=self)

    def _copy_support_from_other(self) -> None:
        if not self.session or not self._cur_support_group:
            return
        gname = self._cur_support_group
        if not self.session.support_group_is_editable(gname):
            return
        if not self._guard_support_draft("从其他分组复制数值"):
            return
        entries = [
            (st["name"], f"{st['name']}（满级: {st['preview']}）")
            for st in self.session.all_support_group_statuses()
            if st["is_editable"] and st["name"] != gname
        ]
        if not entries:
            return
        dlg = _SimpleListPickerDialog(self, "选择源支援效果分组", entries, self.p)
        self.wait_window(dlg)
        if not dlg.result:
            return
        if not getattr(self, "impact_guard_host", None) and not self._confirm_shared_support_edit(gname, f"从「{dlg.result}」复制全部数值"):
            return
        try:
            outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.copy_support_group_values(gname, dlg.result),
                template=guard_ui.guard.template_key("job_support", gname))
            if outcome is None:
                return False
            gname = outcome.binding or gname
            changed = outcome.value
            self._populate_support_group(gname)
            self._update_support_hint()
            self._notify_changed()
            self._set_status(f"已从「{dlg.result}」复制支援数值到「{gname}」（{len(changed)} 项变化）")
        except Exception as exc:
            messagebox.showerror("复制失败", str(exc), parent=self)

    def _clone_support_group_dialog(self, *, assign_current_job: bool) -> None:
        if not self.session:
            return
        if not self._guard_support_draft("克隆独立支援效果组"):
            return
        if assign_current_job and not self._cur_jid:
            return
        if assign_current_job and not self._guard_overlapping_draft(["支援効果"], "克隆并绑定独立支援效果组"):
            return

        # Pick source group: prefer current job's group (when assign_current_job) or active editor group;
        # fall back to first editable group if current is empty 0-row 無し.
        src = ""
        if assign_current_job and self._cur_jid:
            row = self.session.find_job_row(self._cur_jid)
            if row is not None:
                cand = str(row.values.get("支援効果", "") or "")
                if self.session.support_group_is_editable(cand):
                    src = cand
        if not src and self._cur_support_group and self.session.support_group_is_editable(self._cur_support_group):
            src = self._cur_support_group
        if not src:
            editable = [st["name"] for st in self.session.all_support_group_statuses() if st["is_editable"]]
            if not editable:
                messagebox.showerror("无法克隆", "未找到有效的非空支援效果分组作为模板。", parent=self)
                return
            src = editable[0]

        base_sug = f"{self.session.job_name(self._cur_jid)}専用" if (assign_current_job and self._cur_jid) else f"{src}_独立"
        existing = set(self.session.support_group_names())
        sug = base_sug
        idx = 2
        while sug in existing:
            sug = f"{base_sug}{idx}"
            idx += 1

        new_name = simpledialog.askstring(
            "克隆独立支援效果组",
            f"基于模板分组「{src}」创建新支援效果分组。\n"
            + (f"创建后将自动绑定到当前兵种 {self.session.job_name(self._cur_jid)} ({self._cur_jid})。\n" if (assign_current_job and self._cur_jid) else "")
            + "请输入新分组名称：",
            initialvalue=sug,
            parent=self,
        )
        if not new_name:
            return
        try:
            outcome = guard_ui.guarded_edit(self, self._cur_jid if assign_current_job else "", lambda trial: trial.clone_support_group(src, new_name, assign_to_jid=self._cur_jid if assign_current_job else None))
            if outcome is None:
                return False
            created = outcome.value
            self._refresh_static_comboboxes()
            if assign_current_job and self._cur_jid:
                self._sync_fields_to_widgets(["支援効果"])
                self._sup_bind_var.set(created)
                self._update_support_bind_hint(created)
            self._populate_support_group(created)
            self._update_support_hint()
            self._notify_changed()
            self._set_status(f"已克隆独立支援效果组「{created}」（模板: {src}）")
        except Exception as exc:
            messagebox.showerror("克隆支援效果组失败", str(exc), parent=self)

    def _undo_current_support_group(self) -> None:
        if not self.session or not self._cur_support_group:
            return
        gname = self._cur_support_group
        had_draft = self._support_dirty
        if (getattr(self, "impact_guard_host", None)
                and self.session._find_support_group(self.session.base_job, gname) is None):
            return self._delete_current_support_group()
        try:
            outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.undo_support_group(gname),
                template=guard_ui.guard.template_key("job_support", gname))
            if outcome is None:
                return False
            gname = outcome.binding or gname
            undone = outcome.value
        except Exception as exc:
            messagebox.showerror("撤销支援组失败", str(exc), parent=self)
            return
        if undone or had_draft:
            self._support_dirty = False
            self._refresh_static_comboboxes()
            names = self.session.support_group_names()
            next_g = gname if gname in names else (names[0] if names else "")
            if next_g:
                self._populate_support_group(next_g)
            self._update_support_hint()
            self._notify_changed()
            self._set_status(f"已撤销支援效果组「{gname}」的本次修改")

    def _restore_current_support_group_vanilla(self) -> None:
        if not self.session or not self._cur_support_group:
            return
        gname = self._cur_support_group
        if not self.session.support_group_is_vanilla(gname):
            messagebox.showinfo("提示", f"「{gname}」为新增分组，无原版数据；如需移除请使用「删除新增组」。", parent=self)
            return
        if not getattr(self, "impact_guard_host", None) and not self._confirm_shared_support_edit(gname, f"恢复分组「{gname}」为原版数值"):
            return
        try:
            outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.restore_support_group_vanilla(gname),
                template=guard_ui.guard.template_key("job_support", gname))
            if outcome is None:
                return False
            gname = outcome.binding or gname
            restored = outcome.value
            if restored or self._support_dirty:
                self._support_dirty = False
                self._populate_support_group(gname)
                self._update_support_hint()
                self._notify_changed()
                self._set_status(f"已将支援效果组「{gname}」恢复为原版数值")
        except Exception as exc:
            messagebox.showerror("恢复原版失败", str(exc), parent=self)

    def _delete_current_support_group(self) -> None:
        if not self.session or not self._cur_support_group:
            return
        gname = self._cur_support_group
        if self.session.support_group_is_vanilla(gname):
            messagebox.showinfo("提示", f"原版支援效果分组「{gname}」不允许删除。", parent=self)
            return
        if not messagebox.askyesno("确认删除新增支援组", f"确定删除自定义支援效果分组「{gname}」？", parent=self):
            return
        try:
            if not guard_ui.guarded_delete(self, gname, "delete_added_support_group", gname):
                return
            self._support_dirty = False
            self._refresh_static_comboboxes()
            names = self.session.support_group_names()
            next_g = names[1] if len(names) > 1 else (names[0] if names else "")
            if next_g:
                self._populate_support_group(next_g)
            self._update_support_hint()
            self._notify_changed()
            self._set_status(f"已删除新增支援效果组「{gname}」")
        except Exception as exc:
            messagebox.showerror("删除失败", str(exc), parent=self)

    def _jump_support_user_job(self) -> None:
        if not self.session:
            return
        sel = self.sup_users_tree.selection()
        if not sel:
            messagebox.showinfo("提示", "请先在下方列表中选中一个兵种。", parent=self)
            return
        target_jid = sel[0]
        if self.select_job_by_id(target_jid):
            self.tabs.select(self._tab_basic_panel)
            self._set_status(f"已跳转至兵种：{self.session.job_name(target_jid)} ({target_jid})")

    def select_support_group(self, group_name: str) -> bool:
        if not self.session or not group_name or group_name not in self.session.support_group_names():
            return False
        if group_name == self._cur_support_group:
            self.tabs.select(self._tab_support_panel)
            return True
        if not self._guard_support_draft(f"定位至支援组 {group_name}"):
            return False
        self.tabs.select(self._tab_support_panel)
        self._populate_support_group(group_name)
        return True

    def _refresh_mount_detail(self) -> None:
        self.mount_detail_text.configure(state="normal")
        self.mount_detail_text.delete("1.0", "end")
        if self.session:
            rid = self._parse_ref_id(self._mount_vars["乗り物"].get())
            info = self.session.ride_info(rid)
            if info:
                lines = [
                    f"坐骑: {info['name']} ({info['rid']}) · 类型: {info['type']} · 固有={info['innate']} / 成长={info['growth']}",
                    f"说明: {info['description'] or '无'}",
                    f"1阶段技能: {', '.join(f'{self.session.skill_name(s)}({s})' for s in info['skills_lv1']) or '无'} | 2阶段技能: {', '.join(f'{self.session.skill_name(s)}({s})' for s in info['skills_lv2']) or '无'}",
                    f"同坐骑兵种 ({len(info['users'])}): {', '.join(f'{self.session.job_name(u)}({u})' for u in info['users'][:8])}",
                ]
                self.mount_detail_text.insert("1.0", "\n".join(lines))
            else:
                self.mount_detail_text.insert("1.0", "当前兵种未关联坐骑（步行/非骑乘）。")
        self.mount_detail_text.configure(state="disabled")

    def _mark_ride_dirty(self, *_args: Any) -> None:
        if self._ride_populating or not self.session or not self._cur_ride_id:
            return
        if not self.session.ride_is_editable(self._cur_ride_id):
            return
        if not self._ride_dirty:
            self._ride_dirty = True
            self._update_dirty_lbl()

    def _guard_ride_draft(self, action_label: str) -> bool:
        if not (self.session and self._cur_ride_id and self._ride_dirty):
            return True
        ans = messagebox.askyesnocancel(
            "坐骑配置有未应用修改",
            f"当前坐骑「{self.session.ride_name(self._cur_ride_id)} ({self._cur_ride_id})」有尚未应用的修改。\n"
            f"在「{action_label}」前是否先应用这些修改？",
            parent=self,
        )
        if ans is None:
            return False
        if ans is True:
            return self._apply_ride_edits()
        self._ride_dirty = False
        self._populate_ride_editor(self._cur_ride_id)
        self._update_dirty_lbl()
        return True

    def _confirm_shared_ride_edit(self, rid: str, action_desc: str) -> bool:
        assert self.session is not None
        users = self.session.jobs_using_ride(rid)
        if len(users) < 2:
            return True
        preview = "、".join(f"{self.session.job_name(j)}({j})" for j in users[:8])
        more = f" 等共 {len(users)} 个兵种" if len(users) > 8 else f"（共 {len(users)} 个兵种）"
        return bool(
            messagebox.askyesno(
                "确认修改共享坐骑配置",
                f"坐骑「{self.session.ride_name(rid)} ({rid})」当前被多个兵种共享：\n{preview}{more}\n\n"
                f"继续执行「{action_desc}」将同时影响上述全部兵种。确认继续？",
                parent=self,
            )
        )

    def _populate_ride_editor(self, rid: str, *, tier: int | None = None) -> None:
        if not self.session:
            return
        row = self.session.find_ride_row(rid)
        if row is None:
            return
        self._ride_populating = True
        try:
            self._cur_ride_id = rid
            self._ride_sel_var.set(self._fmt_ride_ref(rid))
            editable = self.session.ride_is_editable(rid)
            st_lbl = {
                "vanilla": "来源: 原版",
                "mod_modified": "来源: Mod修改",
                "session_modified": "来源: 本次修改",
            }.get(self.session.ride_status(rid), "")
            self._ride_origin_lbl.configure(text=st_lbl)

            users = self.session.jobs_using_ride(rid)
            if not editable:
                self._ride_share_lbl.configure(
                    text="ℹ 占位坐骑 RID_無し 为只读项，请选择其他坐骑进行编辑。",
                    foreground=self.p.get("muted", "#9099aa"),
                )
            elif len(users) >= 2:
                names = "、".join(self.session.job_name(j) for j in users[:6])
                more = f" 等 {len(users)} 个兵种" if len(users) > 6 else f"（{len(users)} 个兵种）"
                self._ride_share_lbl.configure(
                    text=f"⚠ 当前坐骑被 {names}{more} 共享，修改将同时影响全部关联兵种。",
                    foreground=self.p.get("modified", "#e0a958"),
                )
            elif len(users) == 1:
                self._ride_share_lbl.configure(
                    text=f"当前坐骑由 {self.session.job_name(users[0])} ({users[0]}) 独占使用。",
                    foreground=self.p.get("muted", "#9099aa"),
                )
            else:
                self._ride_share_lbl.configure(
                    text="当前坐骑未被兵种表设为默认坐骑（通常为玩家可获取/成长坐骑）。",
                    foreground=self.p.get("muted", "#9099aa"),
                )

            for fname, _zh, _ft in jc.RIDE_SCALAR_FIELDS:
                val = int(row.values.get(fname, 0) or 0)
                if fname == "種類":
                    self._ride_scalar_vars[fname].set(f"{val}: {jc.RIDE_KIND_LABELS.get(val, '未知')}")
                else:
                    self._ride_scalar_vars[fname].set(str(val))

            w_state = "normal" if editable else "disabled"
            cb_state = "readonly" if editable else "disabled"
            for idx, w in enumerate(self._ride_scalar_widgets):
                fname = jc.RIDE_SCALAR_FIELDS[idx][0]
                w.configure(state=cb_state if fname == "種類" else w_state)
            for b in self._ride_skill_btns:
                b.configure(state=w_state)
            for ent in self._ride_stat_entries.values():
                ent.configure(state=w_state)
            for btn in (self._ride_apply_btn, self._ride_delta_btn, self._ride_undo_btn, self._ride_restore_btn):
                btn.configure(state=w_state)

            self._refresh_ride_skill_trees(rid)
            self._refresh_ride_tiers_tree(rid)
            use_tier = tier if (tier is not None and 1 <= tier <= jc.RIDE_STAT_TIERS) else self._ride_cur_tier
            self._load_ride_tier_into_entries(rid, use_tier)
            self._ride_dirty = False
        finally:
            self._ride_populating = False
        self._update_dirty_lbl()

    def _refresh_ride_skill_trees(self, rid: str) -> None:
        assert self.session is not None
        row = self.session.find_ride_row(rid)
        for sf, _lbl in jc.RIDE_SKILL_ARRAY_FIELDS:
            tr = self._ride_skill_trees[sf]
            tr.delete(*tr.get_children())
            if row is None:
                continue
            for idx, sid in enumerate(row.values.get(sf, []) or []):
                tr.insert("", "end", iid=f"{sf}:{idx}", text=self.session.skill_name(sid), values=(sid,))

    def _refresh_ride_tiers_tree(self, rid: str) -> None:
        assert self.session is not None
        self.ride_tiers_tree.delete(*self.ride_tiers_tree.get_children())
        for t in range(1, jc.RIDE_STAT_TIERS + 1):
            st_map = self.session.ride_tier_stats(rid, t)
            vals = tuple(str(st_map[jp]) for jp, _ in jc.STAT_FIELDS)
            self.ride_tiers_tree.insert("", "end", iid=f"T:{t}", text=f"Lv{t}", values=vals)

    def _load_ride_tier_into_entries(self, rid: str, tier: int) -> None:
        assert self.session is not None
        prev_pop = self._ride_populating
        self._ride_populating = True
        try:
            self._ride_cur_tier = tier
            self._ride_tier_var.set(f"Lv{tier}")
            st_map = self.session.ride_tier_stats(rid, tier)
            for jp, _ in jc.STAT_FIELDS:
                self._ride_stat_vars[jp].set(str(st_map[jp]))
            tid = f"T:{tier}"
            if self.ride_tiers_tree.exists(tid):
                self.ride_tiers_tree.selection_set(tid)
                self.ride_tiers_tree.see(tid)
        finally:
            self._ride_populating = prev_pop

    def _on_ride_selected(self, _e=None) -> None:
        if not self.session:
            return
        want = self._parse_ref_id(self._ride_sel_var.get())
        if not want or want == self._cur_ride_id:
            return
        if not self._guard_ride_draft(f"切换至坐骑 {want}"):
            self._ride_sel_var.set(self._fmt_ride_ref(self._cur_ride_id))
            return
        self._populate_ride_editor(want)

    def _locate_current_job_ride(self) -> None:
        if not self.session or not self._cur_jid:
            return
        row = self.session.find_job_row(self._cur_jid)
        if row is None:
            return
        rid = str(row.values.get("乗り物", "") or "")
        if not rid or self.session.find_ride_row(rid) is None:
            messagebox.showinfo("提示", "当前兵种未关联默认坐骑。", parent=self)
            return
        if rid != self._cur_ride_id:
            if not self._guard_ride_draft(f"定位至坐骑 {rid}"):
                return
            self._populate_ride_editor(rid)

    def _on_ride_tier_tree_select(self, _e=None) -> None:
        if self._ride_populating or not self.session or not self._cur_ride_id:
            return
        sel = self.ride_tiers_tree.selection()
        if not sel:
            return
        try:
            want_t = int(sel[0].split(":")[1])
        except (IndexError, ValueError):
            return
        if want_t == self._ride_cur_tier:
            return
        if not self._guard_ride_draft(f"切换至坐骑成长阶段 Lv{want_t}"):
            tid = f"T:{self._ride_cur_tier}"
            if self.ride_tiers_tree.exists(tid):
                self._ride_populating = True
                try:
                    self.ride_tiers_tree.selection_set(tid)
                finally:
                    self._ride_populating = False
            return
        self._load_ride_tier_into_entries(self._cur_ride_id, want_t)

    def _on_ride_tier_combo_select(self, _e=None) -> None:
        if self._ride_populating or not self.session or not self._cur_ride_id:
            return
        raw = self._ride_tier_var.get().strip()
        try:
            want_t = int(raw.removeprefix("Lv"))
        except ValueError:
            return
        if want_t == self._ride_cur_tier:
            return
        if not self._guard_ride_draft(f"切换至坐骑成长阶段 Lv{want_t}"):
            self._ride_populating = True
            try:
                self._ride_tier_var.set(f"Lv{self._ride_cur_tier}")
            finally:
                self._ride_populating = False
            return
        self._load_ride_tier_into_entries(self._cur_ride_id, want_t)

    def _apply_ride_edits(self) -> bool:
        if not self.session or not self._cur_ride_id:
            return False
        rid = self._cur_ride_id
        if not self.session.ride_is_editable(rid):
            return False
        updates: dict[str, Any] = {}
        try:
            for fname, _zh, _ft in jc.RIDE_SCALAR_FIELDS:
                raw = self._ride_scalar_vars[fname].get().strip()
                updates[fname] = jc.parse_enum_choice(raw) if fname == "種類" else raw
            suf = "" if self._ride_cur_tier == 1 else f"#{self._ride_cur_tier}"
            for jp, _ in jc.STAT_FIELDS:
                updates[f"{jp}{suf}"] = self._ride_stat_vars[jp].get().strip()
            rt = self.session.ride_table()
            row = self.session.find_ride_row(rid)
            assert rt is not None and row is not None
            fmap = {f.unique_name: f for f in rt.fields}
            has_diff = False
            for k, v in updates.items():
                cv = self.session._coerce_ride_field(fmap[k], v, existing_val=row.values.get(k))
                if jc._norm_val(row.values.get(k)) != jc._norm_val(cv):
                    has_diff = True
        except Exception as exc:
            messagebox.showerror("坐骑参数校验失败", str(exc), parent=self)
            return False

        if not has_diff:
            self._ride_dirty = False
            self._update_dirty_lbl()
            return True
        if not getattr(self, "impact_guard_host", None) and not self._confirm_shared_ride_edit(rid, f"保存坐骑「{self.session.ride_name(rid)}」修改"):
            return False
        try:
            outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.update_ride_fields(rid, updates),
                template=guard_ui.guard.template_key("job_ride", rid))
            if outcome is None:
                return False
            changed = outcome.value
            self._ride_dirty = False
            self._populate_ride_editor(rid, tier=self._ride_cur_tier)
            self._refresh_mount_detail()
            self._notify_changed()
            self._set_status(f"已更新坐骑 {rid}（{len(changed)} 项变化）")
            return True
        except Exception as exc:
            messagebox.showerror("应用坐骑修改失败", str(exc), parent=self)
            return False

    def _quick_ride_all_tiers_delta(self) -> None:
        if not self.session or not self._cur_ride_id or not self.session.ride_is_editable(self._cur_ride_id):
            return
        rid = self._cur_ride_id
        if not self._guard_ride_draft("调整 Lv1~10 战斗属性"):
            return
        val = simpledialog.askinteger(
            "坐骑全阶段属性调整",
            f"将坐骑「{self.session.ride_name(rid)}」的 Lv1~Lv10 全部 9 项战斗属性统一增减多少？（可填负数）",
            parent=self,
        )
        if val is None or val == 0:
            return
        if not getattr(self, "impact_guard_host", None) and not self._confirm_shared_ride_edit(rid, f"Lv1~10 战斗属性 {val:+d}"):
            return
        try:
            outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.apply_ride_all_tiers_delta(rid, val),
                template=guard_ui.guard.template_key("job_ride", rid))
            if outcome is None:
                return False
            changed = outcome.value
            self._populate_ride_editor(rid, tier=self._ride_cur_tier)
            self._refresh_mount_detail()
            self._notify_changed()
            self._set_status(f"已调整坐骑 {rid} Lv1~10 战斗属性 {val:+d}（{len(changed)} 项变化）")
        except Exception as exc:
            messagebox.showerror("调整坐骑属性失败", str(exc), parent=self)

    def _add_ride_skill(self, field: str) -> None:
        if not self.session or not self._cur_ride_id or not self.session.ride_is_editable(self._cur_ride_id):
            return
        rid = self._cur_ride_id
        if not self._guard_ride_draft(f"添加坐骑技能 ({field})"):
            return
        dlg = SkillPickerDialog(self, f"选择坐骑技能 ({field})", self.session.skill_picker_entries(), self.p)
        self.wait_window(dlg)
        if not dlg.result:
            return
        row = self.session.find_ride_row(rid)
        assert row is not None
        cur = list(row.values.get(field, []) or [])
        if dlg.result in cur:
            return
        if not getattr(self, "impact_guard_host", None) and not self._confirm_shared_ride_edit(rid, f"添加骑乘技能 {dlg.result}"):
            return
        cur.append(dlg.result)
        outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.update_ride_fields(rid, {field: cur}),
            template=guard_ui.guard.template_key("job_ride", rid))
        if outcome is None:
            return False
        self._populate_ride_editor(rid, tier=self._ride_cur_tier)
        self._refresh_mount_detail()
        self._notify_changed()

    def _remove_ride_skill(self, field: str) -> None:
        if not self.session or not self._cur_ride_id or not self.session.ride_is_editable(self._cur_ride_id):
            return
        rid = self._cur_ride_id
        tr = self._ride_skill_trees[field]
        sel = tr.selection()
        if not sel:
            messagebox.showinfo("提示", "请先选中要删除的骑乘技能。", parent=self)
            return
        if not self._guard_ride_draft(f"删除坐骑技能 ({field})"):
            return
        idx = int(sel[0].split(":")[1])
        row = self.session.find_ride_row(rid)
        assert row is not None
        cur = list(row.values.get(field, []) or [])
        if not (0 <= idx < len(cur)):
            return
        removed = cur[idx]
        if not getattr(self, "impact_guard_host", None) and not self._confirm_shared_ride_edit(rid, f"删除骑乘技能 {removed}"):
            return
        cur.pop(idx)
        outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.update_ride_fields(rid, {field: cur}),
            template=guard_ui.guard.template_key("job_ride", rid))
        if outcome is None:
            return False
        self._populate_ride_editor(rid, tier=self._ride_cur_tier)
        self._refresh_mount_detail()
        self._notify_changed()

    def _jump_ride_skill(self, field: str) -> None:
        tr = self._ride_skill_trees[field]
        sel = tr.selection()
        if not sel:
            messagebox.showinfo("提示", "请先选中一条骑乘技能。", parent=self)
            return
        if self._on_open_skill is None:
            return
        vals = tr.item(sel[0], "values")
        if vals and vals[0]:
            self._on_open_skill(vals[0])

    def _undo_current_ride(self) -> None:
        if not self.session or not self._cur_ride_id or not self.session.ride_is_editable(self._cur_ride_id):
            return
        rid = self._cur_ride_id
        had_draft = self._ride_dirty
        outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.undo_ride(rid),
            template=guard_ui.guard.template_key("job_ride", rid))
        if outcome is None:
            return False
        undone = outcome.value
        if undone or had_draft:
            self._ride_dirty = False
            self._populate_ride_editor(rid, tier=self._ride_cur_tier)
            self._refresh_mount_detail()
            self._notify_changed()
            self._set_status(f"已撤销坐骑 {rid} 的本次修改")

    def _restore_current_ride_vanilla(self) -> None:
        if not self.session or not self._cur_ride_id or not self.session.ride_is_editable(self._cur_ride_id):
            return
        rid = self._cur_ride_id
        if not messagebox.askyesno("确认恢复坐骑原版", f"将坐骑「{self.session.ride_name(rid)} ({rid})」恢复为原版参数，确认继续？", parent=self):
            return
        had_draft = self._ride_dirty
        outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.restore_ride_vanilla(rid),
            template=guard_ui.guard.template_key("job_ride", rid))
        if outcome is None:
            return False
        restored = outcome.value
        if restored or had_draft:
            self._ride_dirty = False
            self._populate_ride_editor(rid, tier=self._ride_cur_tier)
            self._refresh_mount_detail()
            self._notify_changed()
            self._set_status(f"已将坐骑 {rid} 恢复为原版")

    def _refresh_dismount_diff(self) -> None:
        self.dismount_diff_text.configure(state="normal")
        self.dismount_diff_text.delete("1.0", "end")
        if not self.session or not self._cur_jid:
            self.dismount_diff_text.configure(state="disabled")
            return
        jid = self._cur_jid
        dm, explicit = self.session.dismount_of(jid)
        mt_jid = self.session.mounted_of(jid)
        if dm:
            self._dismount_status_lbl.configure(
                text=f"对应下马形态: {self.session.job_name(dm)} ({dm}) [{'显式 ref 指针' if explicit else '按命名规则匹配'}]"
            )
            partner = dm
        elif mt_jid:
            self._dismount_status_lbl.configure(
                text=f"当前为下马形态，所属骑乘兵种: {self.session.job_name(mt_jid)} ({mt_jid})"
            )
            partner = mt_jid
        else:
            self._dismount_status_lbl.configure(text="无关联下马/骑乘形态")
            self.dismount_diff_text.insert("1.0", "当前兵种没有关联的骑乘/下马形态。")
            self.dismount_diff_text.configure(state="disabled")
            return

        r1 = self.session.find_job_row(jid)
        r2 = self.session.find_job_row(partner)
        if r1 and r2:
            diffs: list[str] = []
            for fdef in self.session.field_defs():
                u = fdef.unique_name
                v1, v2 = r1.values.get(u), r2.values.get(u)
                if v1 != v2:
                    diffs.append(f"{jc.FIELD_LABELS_ZH.get(u, u)} ({u}): {v1} ↔ {v2}")
            self.dismount_diff_text.insert(
                "1.0",
                "\n".join(diffs[:40]) if diffs else "当前形态与对应形态所有字段完全一致。",
            )
        self.dismount_diff_text.configure(state="disabled")

    def _switch_to_dismount_partner(self) -> None:
        if not self.session or not self._cur_jid:
            return
        dm, _ = self.session.dismount_of(self._cur_jid)
        partner = dm or self.session.mounted_of(self._cur_jid)
        if not partner:
            messagebox.showinfo("提示", "当前兵种没有关联的骑乘或下马形态。", parent=self)
            return
        self.select_job_by_id(partner)

    def select_ride_by_id(self, rid: str) -> bool:
        if not self.session or not rid or self.session.find_ride_row(rid) is None:
            return False
        if rid == self._cur_ride_id:
            self.tabs.select(self._tab_mount_panel)
            return True
        if not self._guard_ride_draft(f"定位至坐骑 {rid}"):
            return False
        self.tabs.select(self._tab_mount_panel)
        self._populate_ride_editor(rid)
        return True
