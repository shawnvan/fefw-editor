"""person_config_ui_growth.py - Class change, default jobs, and Growth.bin growth-list UI mixin."""
from __future__ import annotations

import mod_ref_ui as guard_ui

import tkinter as tk
from tkinter import messagebox, simpledialog, ttk

from mod_ui_theme import ScrollablePanel, ScrolledTreeview, SectionCard
from mod_ui_widgets import JobPickerDialog
import person_config as pc
from person_config_ui_dialogs import GrowthListStepDialog, _SEX_LABELS


class PersonGrowthUiMixin:
    """Default job pool, auto-growth bitmask, and Growth.bin 成長リスト tab and actions."""

    def find_person_for_growth_group(self, glid: str) -> str | None:
        if not self.session or not glid:
            return None
        pt = self.session.person_table()
        for r in pt.rows:
            if str(r.values.get("成長リスト", "") or "") == glid and r.key:
                return r.key
        return None

    def select_growth_group(self, glid: str) -> bool:
        owner = self.find_person_for_growth_group(glid)
        if owner is None:
            return False
        if not self.select_person_by_id(owner):
            return False
        self._jump_to_growth_tab()
        return True

    def _build_class_growth_tab(self) -> None:
        sp = ScrollablePanel(self.nb)
        self.nb.add(sp, text="转职与自动成长")
        self._class_growth_tab = sp
        f = sp.body

        # Card 1: Pre/Post default jobs
        c1 = SectionCard(
            f,
            "默认可转职兵种 (Person.前期/後期デフォルト兵種)",
            subtitle="控制前/后期默认解锁的可转职池；骑乘兵种需成对包含下馬形态",
        )
        c1.pack(fill="x", pady=(0, 8))
        b1 = c1.content
        b1.columnconfigure(0, weight=1)
        b1.columnconfigure(1, weight=1)

        def _make_job_pane(col_idx: int, slot: str, title: str) -> ttk.Treeview:
            pane = ttk.Frame(b1, style="Card.TFrame")
            pane.grid(row=0, column=col_idx, sticky="nsew", padx=(0, 8) if col_idx == 0 else (8, 0))
            hdr = ttk.Frame(pane, style="Card.TFrame")
            hdr.pack(fill="x", pady=(0, 4))
            ttk.Label(hdr, text=title, style="Card.TLabel").pack(side="left")

            tbar = ttk.Frame(pane, style="Card.TFrame")
            tbar.pack(fill="x", pady=(0, 4))
            ttk.Button(tbar, text="添加…", style="Small.TButton", command=lambda s=slot: self._add_default_job(s)).pack(side="left")
            ttk.Button(tbar, text="移除", style="Small.TButton", command=lambda s=slot: self._remove_default_job(s)).pack(side="left", padx=(4, 0))
            ttk.Button(tbar, text="↑", style="Small.TButton", width=2, command=lambda s=slot: self._move_default_job(s, -1)).pack(side="left", padx=(6, 0))
            ttk.Button(tbar, text="↓", style="Small.TButton", width=2, command=lambda s=slot: self._move_default_job(s, 1)).pack(side="left", padx=(2, 0))
            ttk.Button(tbar, text="补全下马", style="Small.TButton", command=lambda s=slot: self._fill_default_job_dismounts(s)).pack(side="right")
            if slot == "post":
                ttk.Button(tbar, text="复制前期", style="Small.TButton", command=self._copy_pre_to_post_jobs).pack(side="right", padx=(0, 4))

            wrap = ScrolledTreeview(pane, columns=("rank", "sex", "jid"), show="tree headings", selectmode="browse")
            wrap.pack(fill="both", expand=True)
            tr = wrap.tree
            tr.configure(height=5)
            tr.heading("#0", text="兵种名称", anchor="w")
            tr.heading("rank", text="阶位", anchor="w")
            tr.heading("sex", text="性别", anchor="w")
            tr.heading("jid", text="JID", anchor="w")
            tr.column("#0", width=110, minwidth=80)
            tr.column("rank", width=72, minwidth=56, stretch=False)
            tr.column("sex", width=46, minwidth=40, stretch=False)
            tr.column("jid", width=135, minwidth=90)
            tr.tag_configure("dismount", foreground=self.p["muted"])
            return tr

        self.pre_jobs_tree = _make_job_pane(0, "pre", "前期默认兵种 (前期デフォルト兵種)")
        self.post_jobs_tree = _make_job_pane(1, "post", "后期默认兵种 (後期デフォルト兵種)")

        sync_bar = ttk.Frame(b1, style="Card.TFrame")
        sync_bar.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        self._sync_pre_lvl_var = tk.StringVar(value="10")
        self._sync_post_lvl_var = tk.StringVar(value="35")
        self._sync_inc_start_var = tk.BooleanVar(value=True)
        self._sync_inc_dismount_var = tk.BooleanVar(value=True)
        ttk.Label(sync_bar, text="前期≤Lv.", style="Muted.TLabel").pack(side="left")
        ttk.Entry(sync_bar, textvariable=self._sync_pre_lvl_var, width=4).pack(side="left", padx=(2, 8))
        ttk.Label(sync_bar, text="后期≤Lv.", style="Muted.TLabel").pack(side="left")
        ttk.Entry(sync_bar, textvariable=self._sync_post_lvl_var, width=4).pack(side="left", padx=(2, 8))
        ttk.Checkbutton(sync_bar, text="含起始兵种", variable=self._sync_inc_start_var).pack(side="left", padx=(0, 6))
        ttk.Checkbutton(sync_bar, text="附带下马", variable=self._sync_inc_dismount_var).pack(side="left", padx=(0, 8))
        ttk.Button(
            sync_bar,
            text="从当前 成長リスト (类别0) 一键同步前/后期兵种",
            style="Accent.TButton",
            command=self._sync_default_jobs_from_growth,
        ).pack(side="right")

        # Card 2: Auto-growth parameters & skill bitmask
        c2 = SectionCard(f, "自动成长控制参数 (Person.成長リスト / 自動成長適用技能)")
        c2.pack(fill="x", pady=(0, 8))
        b2 = c2.content
        b2.columnconfigure(1, weight=1)

        gl_row = ttk.Frame(b2, style="Card.TFrame")
        gl_row.grid(row=0, column=0, columnspan=4, sticky="ew", pady=(0, 4))
        gl_row.columnconfigure(1, weight=1)
        ttk.Label(gl_row, text="关联成长表 (成長リスト):", style="Muted.TLabel").grid(row=0, column=0, sticky="w")
        self._growth_glid_combo = ttk.Combobox(gl_row, textvariable=self._pvar("成長リスト"))
        self._growth_glid_combo.grid(row=0, column=1, sticky="ew", padx=(6, 6))
        ttk.Button(gl_row, text="新建/克隆独立 GLID…", style="Small.TButton", command=self._clone_growth_list_dialog).grid(row=0, column=2, padx=(0, 4))
        ttk.Button(gl_row, text="还原当前 GLID", style="Small.TButton", command=self._revert_growth_list).grid(row=0, column=3)

        self._glid_owner_lbl = ttk.Label(b2, text="", style="Muted.TLabel", wraplength=700, justify="left")
        self._glid_owner_lbl.grid(row=1, column=0, columnspan=4, sticky="w", pady=(0, 6))

        p_row = ttk.Frame(b2, style="Card.TFrame")
        p_row.grid(row=2, column=0, columnspan=4, sticky="ew", pady=(0, 6))
        for idx, (k, lbl, w) in enumerate(
            (("固定成長", "固定成长:", 6), ("相対成長", "相对成长:", 6), ("最低成長", "最低成长:", 6), ("自動騎乗", "自动骑乘:", 18))
        ):
            ttk.Label(p_row, text=lbl, style="Muted.TLabel").pack(side="left", padx=(0 if idx == 0 else 10, 4))
            ttk.Entry(p_row, textvariable=self._pvar(k), width=w).pack(side="left")

        sk_hdr = ttk.Frame(b2, style="Card.TFrame")
        sk_hdr.grid(row=3, column=0, columnspan=4, sticky="ew", pady=(2, 2))
        ttk.Label(sk_hdr, text="自动成长适用技能 (自動成長適用技能 位掩码):", style="Muted.TLabel").pack(side="left")
        self._auto_skill_mask_lbl = ttk.Label(sk_hdr, text="掩码: 0 (0x0000)", style="Muted.TLabel")
        self._auto_skill_mask_lbl.pack(side="left", padx=(10, 0))
        ttk.Button(sk_hdr, text="按当前资质(>0)自动勾选", style="Small.TButton", command=self._auto_check_skills_from_apt).pack(side="right")

        sk_grid = ttk.Frame(b2, style="Card.TFrame")
        sk_grid.grid(row=4, column=0, columnspan=4, sticky="ew")
        for bit_idx, _k, zh_lbl in pc.AUTO_GROWTH_SKILL_BITS:
            bvar = tk.BooleanVar(value=False)
            self._auto_skill_vars[bit_idx] = bvar
            r_i, c_i = divmod(bit_idx, 7)
            ttk.Checkbutton(
                sk_grid,
                text=zh_lbl,
                variable=bvar,
                command=self._on_auto_skill_check_toggle,
            ).grid(row=r_i, column=c_i, sticky="w", padx=(0, 12), pady=2)

        # Card 3: Growth.bin 成長リスト step table
        c3 = SectionCard(f, "Growth.bin 成長リスト 职业与装备成长表 (Lv.1 ~ Lv.80～)")
        c3.pack(fill="both", expand=True)
        b3 = c3.content

        gbar = ttk.Frame(b3, style="Card.TFrame")
        gbar.pack(fill="x", pady=(0, 6))
        ttk.Label(gbar, text="显示类别:", style="Muted.TLabel").pack(side="left")
        self._growth_cat_filter = tk.StringVar(value="全部非空节点")
        cat_opts = ["全部非空节点"] + [pc.GROWTH_LIST_CATEGORY_LABELS[k] for k in sorted(pc.GROWTH_LIST_CATEGORY_LABELS)]
        self._growth_cat_combo = ttk.Combobox(gbar, textvariable=self._growth_cat_filter, state="readonly", width=25, values=cat_opts)
        self._growth_cat_combo.pack(side="left", padx=(6, 8))
        self._growth_cat_combo.bind("<<ComboboxSelected>>", lambda _e: self._refresh_growth_list_tree())
        ttk.Button(gbar, text="新增/修改节点…", style="Accent.TButton", command=self._add_growth_list_step).pack(side="left")
        ttk.Button(gbar, text="编辑选中…", style="Small.TButton", command=self._edit_growth_list_step).pack(side="left", padx=(6, 0))
        ttk.Button(gbar, text="删除选中", style="Small.TButton", command=self._remove_growth_list_step).pack(side="right")

        self._growth_summary_lbl = ttk.Label(b3, text="", style="Muted.TLabel", wraplength=700, justify="left")
        self._growth_summary_lbl.pack(anchor="w", pady=(0, 6))

        gwrap = ScrolledTreeview(b3, columns=("level", "cat", "cname", "detail", "token"), show="headings", selectmode="browse")
        gwrap.pack(fill="both", expand=True)
        self.growth_tree = gwrap.tree
        self.growth_tree.configure(height=9)
        for cid, txt, w in (
            ("level", "触发等级", 68),
            ("cat", "类别", 135),
            ("cname", "中文名称", 135),
            ("detail", "阶位 / 物品详情", 240),
            ("token", "原始值 (无前缀)", 130),
        ):
            self.growth_tree.heading(cid, text=txt, anchor="w")
            self.growth_tree.column(cid, width=w, minwidth=50)
        self.growth_tree.tag_configure("cat0", foreground=self.p["accent"])
        self.growth_tree.tag_configure("item", foreground=self.p["text"])
        self.growth_tree.bind("<Double-1>", lambda _e: self._edit_growth_list_step())

        self._pvar("成長リスト").trace_add("write", lambda *_a: self._on_glid_var_changed())
        self._pvar("自動成長適用技能").trace_add("write", lambda *_a: self._sync_auto_skill_checks_from_var())
        for dfld in ("前期デフォルト兵種", "後期デフォルト兵種"):
            self._pvar(dfld).trace_add(
                "write",
                lambda *_a: None if self._suppress_auto_sync else self._refresh_default_job_trees(),
            )

    def _refresh_glid_combobox(self) -> None:
        if not self.session:
            return
        glids = self.session.all_growth_list_ids()
        if hasattr(self, "_glid_combo"):
            self._glid_combo.configure(values=glids)
        if hasattr(self, "_growth_glid_combo"):
            self._growth_glid_combo.configure(values=glids)

    def _jump_to_growth_tab(self) -> None:
        if hasattr(self, "_class_growth_tab"):
            self.nb.select(self._class_growth_tab)

    def _pick_start_job(self) -> None:
        if not self.session:
            return
        cur = self._pvar("兵種").get().split(" — ", 1)[0].strip()
        dlg = JobPickerDialog(
            self,
            "选择初始兵种 (兵種)",
            self.session.job_picker_entries(),
            self.p,
            initial_value=cur or None,
            show_dismount_option=False,
        )
        self.wait_window(dlg)
        if dlg.result is not None:
            self._pvar("兵種").set(dlg.result)

    @staticmethod
    def _parse_token_list(raw: str) -> list[str]:
        return [t.strip() for t in raw.replace("，", ",").split(",") if t.strip()]

    def _job_list_for_slot(self, slot: str) -> list[str]:
        fld = "前期デフォルト兵種" if slot == "pre" else "後期デフォルト兵種"
        return self._parse_token_list(self._pvar(fld).get())

    def _commit_job_list_slot(self, slot: str, jobs: list[str]) -> None:
        if not self.session or not self._cur_pid:
            return
        kw = {"pre_jobs": jobs} if slot == "pre" else {"post_jobs": jobs}
        outcome = guard_ui.guarded_edit(self, self._cur_pid, lambda trial: trial.update_person_default_jobs(self._cur_pid, **kw))
        if outcome is None:
            return False
        res = outcome.value
        fld = "前期デフォルト兵種" if slot == "pre" else "後期デフォルト兵種"
        updated = res["pre"] if slot == "pre" else res["post"]
        self._suppress_auto_sync = True
        try:
            self._pvar(fld).set(", ".join(updated))
        finally:
            self._suppress_auto_sync = False
        self._refresh_default_job_trees()
        self._refresh_raw_cache_for_current()
        self._refresh_person_list(keep_pid=self._cur_pid)
        self._update_dirty_lbl()

    def _refresh_default_job_trees(self) -> None:
        if not self.session or not hasattr(self, "pre_jobs_tree"):
            return
        for slot, tr in (("pre", self.pre_jobs_tree), ("post", self.post_jobs_tree)):
            tr.delete(*tr.get_children())
            for idx, jid in enumerate(self._job_list_for_slot(slot)):
                meta = self.session.job_meta(jid)
                rk = pc.JOB_RANK_LABELS.get(meta["rank"], str(meta["rank"]))
                sx = _SEX_LABELS.get(meta["sex"], str(meta["sex"]))
                tag = ("dismount",) if meta["is_dismount"] else ()
                tr.insert("", "end", iid=f"{slot}:{idx}", text=meta["name"], values=(rk, sx, jid), tags=tag)

    def _add_default_job(self, slot: str) -> None:
        if not self.session or not self._cur_pid:
            return
        dlg = JobPickerDialog(
            self,
            "添加前期默认兵种" if slot == "pre" else "添加后期默认兵种",
            self.session.job_picker_entries(),
            self.p,
            show_dismount_option=True,
        )
        self.wait_window(dlg)
        if not dlg.result:
            return
        cur = self._job_list_for_slot(slot)
        if dlg.result not in cur:
            cur.append(dlg.result)
        if dlg.include_dismount:
            dm = self.session.dismount_pair(dlg.result)
            if dm and dm not in cur:
                cur.append(dm)
        self._commit_job_list_slot(slot, cur)

    def _remove_default_job(self, slot: str) -> None:
        if not self.session or not self._cur_pid:
            return
        tr = self.pre_jobs_tree if slot == "pre" else self.post_jobs_tree
        sel = tr.selection()
        if not sel:
            return
        idx = int(sel[0].split(":", 1)[1])
        cur = self._job_list_for_slot(slot)
        if 0 <= idx < len(cur):
            cur.pop(idx)
            self._commit_job_list_slot(slot, cur)

    def _move_default_job(self, slot: str, delta: int) -> None:
        if not self.session or not self._cur_pid:
            return
        tr = self.pre_jobs_tree if slot == "pre" else self.post_jobs_tree
        sel = tr.selection()
        if not sel:
            return
        idx = int(sel[0].split(":", 1)[1])
        cur = self._job_list_for_slot(slot)
        nxt = idx + delta
        if not (0 <= idx < len(cur) and 0 <= nxt < len(cur)):
            return
        cur[idx], cur[nxt] = cur[nxt], cur[idx]
        self._commit_job_list_slot(slot, cur)
        new_iid = f"{slot}:{nxt}"
        if tr.exists(new_iid):
            tr.selection_set(new_iid)

    def _fill_default_job_dismounts(self, slot: str) -> None:
        if not self.session or not self._cur_pid:
            return
        cur = self._job_list_for_slot(slot)
        expanded = self.session.expand_jobs_with_dismounts(cur)
        self._commit_job_list_slot(slot, expanded)

    def _copy_pre_to_post_jobs(self) -> None:
        if not self.session or not self._cur_pid:
            return
        pre = self._job_list_for_slot("pre")
        post = self._job_list_for_slot("post")
        merged = list(dict.fromkeys(pre + post))
        self._commit_job_list_slot("post", merged)

    def _sync_default_jobs_from_growth(self) -> None:
        if not self.session or not self._cur_pid:
            return
        try:
            pre_lvl = int(self._sync_pre_lvl_var.get().strip() or "10")
            post_lvl = int(self._sync_post_lvl_var.get().strip() or "35")
        except ValueError:
            messagebox.showerror("等级格式错误", "前期/后期同步等级上限必须为整数", parent=self)
            return
        # Ensure current GLID & start job from form are synced to Person row first
        cur_glid = self._pvar("成長リスト").get().strip()
        cur_job = self._pvar("兵種").get().split(" — ", 1)[0].strip()
        def sync_jobs(trial):
            trial.update_person_row(self._cur_pid, {"成長リスト": cur_glid, "兵種": cur_job})
            return trial.sync_default_jobs_from_growth(self._cur_pid, pre_max_level=pre_lvl, post_max_level=post_lvl, include_dismount=bool(self._sync_inc_dismount_var.get()), include_start_job=bool(self._sync_inc_start_var.get()))
        outcome = guard_ui.guarded_edit(self, self._cur_pid, lambda trial: sync_jobs(trial))
        if outcome is None:
            return False
        res = outcome.value
        self._suppress_auto_sync = True
        try:
            self._pvar("前期デフォルト兵種").set(", ".join(res["pre"]))
            self._pvar("後期デフォルト兵種").set(", ".join(res["post"]))
        finally:
            self._suppress_auto_sync = False
        self._refresh_default_job_trees()
        self._refresh_raw_cache_for_current()
        self._refresh_person_list(keep_pid=self._cur_pid)
        self._update_dirty_lbl()
        self._set_status(f"已从 {cur_glid or '成长表'} 同步前/后期默认兵种")

    def _sync_auto_skill_checks_from_var(self) -> None:
        if not hasattr(self, "_auto_skill_mask_lbl") or not self._auto_skill_vars:
            return
        raw = self._pvar("自動成長適用技能").get().strip()
        try:
            mask = int(raw or "0")
        except ValueError:
            mask = 0
        for bit_idx, bvar in self._auto_skill_vars.items():
            want = bool((mask >> bit_idx) & 1)
            if bvar.get() != want:
                bvar.set(want)
        self._auto_skill_mask_lbl.configure(text=f"掩码: {mask} (0x{mask:04X})")

    def _on_auto_skill_check_toggle(self) -> None:
        if self._suppress_auto_sync:
            return
        mask = sum((1 << bit_idx) for bit_idx, bvar in self._auto_skill_vars.items() if bvar.get())
        self._pvar("自動成長適用技能").set(str(mask))
        self._auto_skill_mask_lbl.configure(text=f"掩码: {mask} (0x{mask:04X})")

    def _auto_check_skills_from_apt(self) -> None:
        mask = 0
        for bit_idx, field_key, _zh in pc.AUTO_GROWTH_SKILL_BITS:
            raw = self._pvar(field_key).get().strip()
            try:
                val = int(raw or "0")
            except ValueError:
                val = 0
            if val > 0:
                mask |= (1 << bit_idx)
        self._pvar("自動成長適用技能").set(str(mask))
        self._sync_auto_skill_checks_from_var()

    def _on_glid_var_changed(self) -> None:
        if self._suppress_auto_sync:
            return
        self._refresh_growth_list_tree()

    def _selected_growth_category(self) -> int | None:
        lbl = self._growth_cat_filter.get()
        for cid, clbl in pc.GROWTH_LIST_CATEGORY_LABELS.items():
            if clbl == lbl:
                return cid
        return None

    def _refresh_growth_list_tree(self) -> None:
        if not self.session or not hasattr(self, "growth_tree"):
            return
        self.growth_tree.delete(*self.growth_tree.get_children())
        glid = self._pvar("成長リスト").get().strip()
        if not glid:
            self._glid_owner_lbl.configure(text="当前角色未设置 成長リスト")
            self._growth_summary_lbl.configure(text="")
            return

        grp = self.session.find_growth_list_group(glid)
        owners = self.session.growth_list_owners(glid)
        st = self.session.growth_list_status(glid)
        st_lbl = {"vanilla": "原版", "mod_added": "Mod新增", "mod_modified": "Mod已改", "unsaved": "未保存改动", "missing": "不存在"}.get(st, st)
        if grp is None:
            self._glid_owner_lbl.configure(text=f"成长表 {glid} 尚不存在于 Growth.bin 中，可点击「新建/克隆独立 GLID…」创建")
            self._growth_summary_lbl.configure(text="")
            return

        owner_names = [f"{self.session.person_name(p)}({p})" for p in owners[:4]]
        more = f" 等共 {len(owners)} 名角色" if len(owners) > 4 else ""
        share_txt = "仅当前角色独享" if len(owners) <= 1 else f"由 {', '.join(owner_names)}{more} 共用（修改将同步生效；若需独立请点右侧克隆）"
        self._glid_owner_lbl.configure(text=f"状态: [{st_lbl}] · 归属: {share_txt}")
        self._growth_summary_lbl.configure(text=self.session.describe_growth_list(glid))

        cat_filter = self._selected_growth_category()
        steps = self.session.growth_list_steps(glid, category=cat_filter)
        for s in steps:
            cat = s["category"]
            cat_lbl = pc.GROWTH_LIST_CATEGORY_LABELS.get(cat, str(cat))
            iid = f"{cat}:{s['level']}"
            tag = ("cat0",) if cat == 0 else ("item",)
            self.growth_tree.insert(
                "",
                "end",
                iid=iid,
                values=(f"Lv.{s['level']}" if s["level"] != "80～" else "Lv.80～", cat_lbl, s["cname"], s["detail"], s["token"]),
                tags=tag,
            )

    def _clone_growth_list_dialog(self) -> None:
        if not self.session or not self._cur_pid:
            return
        cur_glid = self._pvar("成長リスト").get().strip() or "GLID_カイ"
        suffix = self._cur_pid.removeprefix("PID_")
        suggestion = f"GLID_{suffix}"
        if self.session.find_growth_list_group(suggestion) is not None:
            suggestion = f"{suggestion}_Custom"
        new_glid = simpledialog.askstring(
            "新建 / 克隆独立 成長リスト",
            f"基于 {cur_glid} 克隆为新的成长表 ID (GLID_*):",
            initialvalue=suggestion,
            parent=self,
        )
        if not new_glid:
            return
        try:
            outcome = guard_ui.guarded_edit(self, self._cur_pid, lambda trial: trial.clone_growth_list_group(cur_glid, new_glid, assign_to_pid=self._cur_pid))
            if outcome is None:
                return False
            grp = outcome.value
            self._refresh_glid_combobox()
            self._suppress_auto_sync = True
            try:
                self._pvar("成長リスト").set(grp.name)
            finally:
                self._suppress_auto_sync = False
            self._refresh_identity_hints()
            self._refresh_growth_list_tree()
            self._refresh_raw_cache_for_current()
            self._refresh_person_list(keep_pid=self._cur_pid)
            self._update_dirty_lbl()
            self._set_status(f"已为 {self._cur_pid} 创建并绑定独立成长表 {grp.name}")
            self._notify_data_changed()
        except Exception as exc:
            messagebox.showerror("创建成长表失败", str(exc), parent=self)

    def _revert_growth_list(self) -> None:
        if not self.session:
            return
        glid = self._pvar("成長リスト").get().strip()
        if not glid:
            return
        try:
            outcome = guard_ui.guarded_edit(self, self._cur_pid, lambda trial: trial.revert_growth_list_group(glid),
                template=guard_ui.guard.template_key("person_growth_list", glid))
            if outcome is None:
                return False
            self._refresh_glid_combobox()
            self._refresh_identity_hints()
            self._refresh_growth_list_tree()
            self._update_dirty_lbl()
            self._set_status(f"已还原成长表 {glid}")
            self._notify_data_changed()
        except Exception as exc:
            messagebox.showerror("还原成长表失败", str(exc), parent=self)

    def _add_growth_list_step(self) -> None:
        if not self.session:
            return
        glid = self._pvar("成長リスト").get().strip()
        if not glid:
            messagebox.showinfo("提示", "请先填写或克隆一个 成長リスト (GLID_*)", parent=self)
            return
        if self.session.find_growth_list_group(glid) is None:
            if not messagebox.askyesno("创建成长表", f"成长表 {glid} 尚不存在，是否先创建空白成长表？", parent=self):
                return
        init_cat = self._selected_growth_category()
        if init_cat is None:
            init_cat = 0
        dlg = GrowthListStepDialog(self, self.session, glid, self.p, category=init_cat, level_col="1", initial_token="")
        self.wait_window(dlg)
        if not dlg.result:
            return
        cat, lvl_col, tok = dlg.result
        try:
            def add_step(trial):
                if trial.find_growth_list_group(glid) is None:
                    trial.ensure_growth_list_group(glid)
                trial.set_growth_list_step(glid, cat, lvl_col, tok)
            outcome = guard_ui.guarded_edit(self, self._cur_pid, add_step,
                template=guard_ui.guard.template_key("person_growth_list", glid))
            if outcome is None:
                return False
            self._refresh_glid_combobox()
            self._refresh_identity_hints()
            self._refresh_growth_list_tree()
            self._update_dirty_lbl()
            self._notify_data_changed()
        except Exception as exc:
            messagebox.showerror("添加节点失败", str(exc), parent=self)

    def _edit_growth_list_step(self) -> None:
        if not self.session:
            return
        sel = self.growth_tree.selection()
        glid = self._pvar("成長リスト").get().strip()
        if not sel or not glid:
            return
        old_cat_s, old_lvl = sel[0].split(":", 1)
        old_cat = int(old_cat_s)
        vals = self.growth_tree.item(sel[0], "values")
        old_tok = str(vals[4]) if len(vals) > 4 else ""
        dlg = GrowthListStepDialog(
            self,
            self.session,
            glid,
            self.p,
            category=old_cat,
            level_col=old_lvl,
            initial_token=old_tok,
            lock_category=True,
        )
        self.wait_window(dlg)
        if not dlg.result:
            return
        new_cat, new_lvl, new_tok = dlg.result
        try:
            def move_step(trial):
                if new_lvl != old_lvl or new_cat != old_cat:
                    trial.remove_growth_list_step(glid, old_cat, old_lvl)
                trial.set_growth_list_step(glid, new_cat, new_lvl, new_tok)
            outcome = guard_ui.guarded_edit(self, self._cur_pid, lambda trial: move_step(trial),
                template=guard_ui.guard.template_key("person_growth_list", glid))
            if outcome is None:
                return False
            self._refresh_glid_combobox()
            self._refresh_identity_hints()
            self._refresh_growth_list_tree()
            self._update_dirty_lbl()
            self._notify_data_changed()
        except Exception as exc:
            messagebox.showerror("修改节点失败", str(exc), parent=self)

    def _remove_growth_list_step(self) -> None:
        if not self.session:
            return
        sel = self.growth_tree.selection()
        glid = self._pvar("成長リスト").get().strip()
        if not sel or not glid:
            return
        cat_s, lvl_col = sel[0].split(":", 1)
        outcome = guard_ui.guarded_edit(self, self._cur_pid, lambda trial: trial.remove_growth_list_step(glid, int(cat_s), lvl_col),
            template=guard_ui.guard.template_key("person_growth_list", glid))
        if outcome is None:
            return False
        self._refresh_identity_hints()
        self._refresh_growth_list_tree()
        self._update_dirty_lbl()
        self._notify_data_changed()
