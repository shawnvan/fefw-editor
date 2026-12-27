"""job_config_ui_combat_cc.py - Mixin for Weapons (武器与资质), Skills (技能与战技), and CC (转职与限制) tabs."""
from __future__ import annotations

import tkinter as tk
from tkinter import messagebox, ttk
from typing import Any

import job_config as jc
from job_config_ui_dialogs import _ConditionGroupDialog, _SimpleListPickerDialog
import mod_ref_ui as guard_ui
from mod_ui_theme import ScrolledTreeview, SectionCard
from mod_ui_widgets import ItemPickerDialog, JobPickerDialog, SkillPickerDialog


class JobCombatCcUiMixin:
    """Weapons/dedicated equip, skills/growth-learn, and CC condition/ban/char-link tab builders and handlers."""

    def _build_weapons_tab(self, parent: ttk.Frame) -> None:
        preset_card = SectionCard(parent, title="快捷预设与复制")
        preset_card.pack(fill="x", pady=(0, 8))
        pb = preset_card.content
        pr1 = ttk.Frame(pb, style="Card.TFrame")
        pr1.pack(fill="x", pady=(0, 4))
        ttk.Button(pr1, text="开放全部物理武器", style="Small.TButton", command=lambda: self._apply_weapon_preset("phys")).pack(side="left", padx=(0, 6))
        ttk.Button(pr1, text="开放黑/白魔法", style="Small.TButton", command=lambda: self._apply_weapon_preset("magic")).pack(side="left", padx=(0, 6))
        ttk.Button(pr1, text="开放全部武器与魔法", style="Small.TButton", command=lambda: self._apply_weapon_preset("all")).pack(side="left")
        pr2 = ttk.Frame(pb, style="Card.TFrame")
        pr2.pack(fill="x")
        ttk.Button(pr2, text="清空转职资质要求", style="Small.TButton", command=lambda: self._apply_weapon_preset("clear_cc")).pack(side="left", padx=(0, 6))
        ttk.Button(pr2, text="从他兵种复制…", style="Small.TButton", command=lambda: self._copy_from_other_job(("weapons",))).pack(side="left")

        wcard = SectionCard(parent, title="两组武器与兵种资质（左：可用性与技能经验加成 s8，-1=不可用；右：转职考试要求等级）")
        wcard.pack(fill="x", pady=(0, 8))
        wg = wcard.content
        wg.columnconfigure(2, weight=1)
        wg.columnconfigure(3, weight=1)
        ttk.Label(wg, text="分类", style="Muted.TLabel").grid(row=0, column=0, sticky="w", padx=(0, 8), pady=3)
        ttk.Label(wg, text="项目", style="Card.TLabel").grid(row=0, column=1, sticky="w", padx=(0, 10), pady=3)
        ttk.Label(wg, text="可用与经验加成 (s8, -1~5)", style="Card.TLabel").grid(row=0, column=2, sticky="ew", padx=4, pady=3)
        ttk.Label(wg, text="转职考试要求 (u8, E~S+)", style="Card.TLabel").grid(row=0, column=3, sticky="ew", padx=4, pady=3)

        rank_choices = [f"{k}: {v}" for k, v in jc.MASTERY_RANK_LABELS.items()]
        for ri, (idx, jp, zh, cat) in enumerate(jc.WEAPON_APTITUDE_FIELDS, start=1):
            ttk.Label(wg, text=cat, style="Muted.TLabel").grid(row=ri, column=0, sticky="w", padx=(0, 8), pady=2)
            ttk.Label(wg, text=f"{idx}. {zh} ({jp})", style="Card.TLabel").grid(row=ri, column=1, sticky="w", padx=(0, 10), pady=2)
            vb = tk.StringVar()
            self._weapon_bonus_vars[jp] = vb
            ttk.Entry(wg, textvariable=vb, width=8, justify="right").grid(row=ri, column=2, sticky="ew", padx=4, pady=2)
            vc = tk.StringVar()
            self._weapon_cc_vars[f"{jp}#2"] = vc
            ttk.Combobox(wg, textvariable=vc, values=rank_choices, width=10).grid(row=ri, column=3, sticky="ew", padx=4, pady=2)

        # 共有１/２/３ OR choice group
        sh_card = SectionCard(parent, title="转职或选资质组（共有１ / 共有２ / 共有３：落入其中的非零要求为 OR 关系，其余为 AND）")
        sh_card.pack(fill="x", pady=(0, 8))
        shb = sh_card.content
        sh_vals = [f"{jc.SHARED_CHOICE_NONE}: 无"] + [f"{i}: {zh} ({jp})" for i, jp, zh, _c in jc.WEAPON_APTITUDE_FIELDS]
        for ci, sf in enumerate(jc.SHARED_CHOICE_FIELDS):
            ttk.Label(shb, text=f"{sf}:", style="Muted.TLabel").pack(side="left", padx=(10 if ci else 0, 4))
            sv = tk.StringVar()
            self._shared_choice_vars[sf] = sv
            ttk.Combobox(shb, textvariable=sv, values=sh_vals, width=15).pack(side="left")

        # 専用装備
        eq_card = SectionCard(parent, title="专用装备 (専用装備)")
        eq_card.pack(fill="x")
        eb = eq_card.content
        eb_top = ttk.Frame(eb, style="Card.TFrame")
        eb_top.pack(fill="x", pady=(0, 4))
        ttk.Button(eb_top, text="添加专用装备…", style="Small.TButton", command=self._add_dedicated_equip).pack(side="left", padx=(0, 6))
        ttk.Button(eb_top, text="移除选中", style="Small.TButton", command=self._remove_dedicated_equip).pack(side="left", padx=(0, 6))
        ttk.Button(eb_top, text="跳转道具编辑器 →", style="Small.TButton", command=self._jump_dedicated_equip).pack(side="left")

        eq_wrap = ScrolledTreeview(eb, columns=("iid", "help"), show="tree headings")
        eq_wrap.pack(fill="x")
        self.equip_tree = eq_wrap.tree
        self.equip_tree.configure(height=3)
        self.equip_tree.heading("#0", text="装备名称", anchor="w")
        self.equip_tree.heading("iid", text="IID", anchor="w")
        self.equip_tree.heading("help", text="说明", anchor="w")
        self.equip_tree.column("#0", width=150)
        self.equip_tree.column("iid", width=160)
        self.equip_tree.column("help", width=300)
        self.equip_tree.bind("<Double-1>", lambda _e: self._jump_dedicated_equip())

    def _build_skills_tab(self, parent: ttk.Frame) -> None:
        pw = ttk.PanedWindow(parent, orient="vertical")
        pw.pack(fill="both", expand=True)

        top_pane = ttk.Frame(pw, style="Card.TFrame")
        pw.add(top_pane, weight=3)

        top = ttk.Frame(top_pane, style="Card.TFrame", padding=(8, 8))
        top.pack(fill="x")
        self._skill_cat_btns: dict[str, ttk.Button] = {}
        r1 = ttk.Frame(top, style="Card.TFrame")
        r1.pack(fill="x", pady=(0, 4))
        r2 = ttk.Frame(top, style="Card.TFrame")
        r2.pack(fill="x")
        for idx, (sf, zh) in enumerate(jc.SKILL_ARRAY_FIELDS):
            row_f = r1 if idx < 4 else r2
            btn = ttk.Button(
                row_f,
                text=f"{zh} (0)",
                style="Small.TButton",
                command=lambda f=sf: self._select_skill_cat(f),
            )
            btn.pack(side="left", padx=(0, 6), pady=2)
            self._skill_cat_btns[sf] = btn

        bar = ttk.Frame(top_pane, style="Card.TFrame", padding=(8, 4))
        bar.pack(fill="x")
        self._skill_cat_lbl = ttk.Label(bar, text="持有技能 (所持スキル)", style="SectionTitle.TLabel")
        self._skill_cat_lbl.pack(side="left")

        ops = ttk.Frame(top_pane, style="Card.TFrame", padding=(8, 2))
        ops.pack(fill="x")
        ttk.Button(ops, text="添加技能…", style="Accent.TButton", command=self._add_skill).pack(side="left", padx=(0, 4))
        ttk.Button(ops, text="替换…", style="Small.TButton", command=self._replace_skill).pack(side="left", padx=(0, 4))
        ttk.Button(ops, text="删除", style="Small.TButton", command=self._remove_skill).pack(side="left", padx=(0, 4))
        ttk.Button(ops, text="上移", style="Small.TButton", command=lambda: self._move_skill(-1)).pack(side="left", padx=(0, 4))
        ttk.Button(ops, text="下移", style="Small.TButton", command=lambda: self._move_skill(1)).pack(side="left", padx=(0, 8))
        ttk.Button(ops, text="清空本类", style="Small.TButton", command=self._clear_skill_cat).pack(side="left")

        ops2 = ttk.Frame(top_pane, style="Card.TFrame", padding=(8, 2))
        ops2.pack(fill="x")
        ttk.Button(ops2, text="我方→敌方", style="Small.TButton", command=lambda: self._copy_ally_enemy_skills(True)).pack(side="left", padx=(0, 4))
        ttk.Button(ops2, text="敌方→我方", style="Small.TButton", command=lambda: self._copy_ally_enemy_skills(False)).pack(side="left", padx=(0, 4))
        ttk.Button(ops2, text="从他兵种复制…", style="Small.TButton", command=lambda: self._copy_from_other_job(("skills",))).pack(side="left", padx=(0, 4))
        ttk.Button(ops2, text="同步下马/骑乘", style="Small.TButton", command=lambda: self._sync_dismount_sections(("skills",))).pack(side="left", padx=(0, 4))
        ttk.Button(ops2, text="跳转特技编辑器 →", style="Small.TButton", command=self._jump_selected_skill).pack(side="right")

        swrap = ScrolledTreeview(top_pane, columns=("sid", "help"), show="tree headings", selectmode="browse")
        swrap.pack(fill="both", expand=True, padx=8, pady=(4, 6))
        self.skill_tree = swrap.tree
        self.skill_tree.heading("#0", text="技能名称", anchor="w")
        self.skill_tree.heading("sid", text="SID", anchor="w")
        self.skill_tree.heading("help", text="效果说明", anchor="w")
        self.skill_tree.column("#0", width=160)
        self.skill_tree.column("sid", width=180)
        self.skill_tree.column("help", width=360)
        self.skill_tree.bind("<Double-1>", lambda _e: self._jump_selected_skill())

        # Bottom pane: Growth.bin :: 技能習得 linkage (read-only)
        bot_card = SectionCard(
            pw,
            title="技能习得联动（Growth.bin :: 技能習得，只读）",
            subtitle="本作 Growth.bin 按通用资质组 LID_汎用 与角色专属组 LID_* 组织；双击任意条目可跳转特技编辑器",
        )
        pw.add(bot_card, weight=2)
        gb_in = bot_card.content

        gbar = ttk.Frame(gb_in, style="Card.TFrame")
        gbar.pack(fill="x", pady=(0, 4))
        ttk.Label(gbar, text="筛选范围:", style="Muted.TLabel").pack(side="left")
        mode_cb = ttk.Combobox(
            gbar,
            textvariable=self._growth_learn_mode,
            state="readonly",
            width=28,
            values=(
                "当前兵种可用资质 (LID_汎用)",
                "仅擅长加成/转职资质 (LID_汎用)",
                "关联角色专属 (LID_*)",
                "全部相关 (可用通用+角色)",
                "全部通用资质 (LID_汎用)",
            ),
        )
        mode_cb.pack(side="left", padx=(6, 8))
        mode_cb.bind("<<ComboboxSelected>>", lambda _e: self._refresh_growth_learn_if_active(force=False))
        ttk.Button(
            gbar, text="跳转特技编辑器 →", style="Small.TButton", command=self._jump_selected_growth_skill
        ).pack(side="right")

        self._growth_learn_summary_lbl = ttk.Label(gb_in, text="", style="Muted.TLabel", wraplength=760, justify="left")
        self._growth_learn_summary_lbl.pack(anchor="w", pady=(0, 4))

        gwrap = ScrolledTreeview(
            gb_in,
            columns=("sid", "group", "req", "help"),
            show="tree headings",
            selectmode="browse",
        )
        gwrap.pack(fill="both", expand=True)
        self.growth_learn_tree = gwrap.tree
        self.growth_learn_tree.configure(height=6)
        self.growth_learn_tree.heading("#0", text="习得技能", anchor="w")
        self.growth_learn_tree.heading("sid", text="SID", anchor="w")
        self.growth_learn_tree.heading("group", text="来源分组", anchor="w")
        self.growth_learn_tree.heading("req", text="习得条件", anchor="w")
        self.growth_learn_tree.heading("help", text="效果说明", anchor="w")
        self.growth_learn_tree.column("#0", width=130, minwidth=90)
        self.growth_learn_tree.column("sid", width=165, minwidth=110)
        self.growth_learn_tree.column("group", width=145, minwidth=100)
        self.growth_learn_tree.column("req", width=135, minwidth=95)
        self.growth_learn_tree.column("help", width=260, minwidth=140)
        self.growth_learn_tree.bind("<Double-1>", lambda _e: self._jump_selected_growth_skill())

    def _build_cc_tab(self, parent: ttk.Frame) -> None:
        c1 = SectionCard(parent, title="上下级关联与转职参数（上下级允许非双向，修改不强制同步对方）")
        c1.pack(fill="x", pady=(0, 8))
        g = c1.content
        g.columnconfigure(1, weight=1)

        # 下級職 / 上級職 (full-width rows so nothing clips on narrower screens)
        for row_i, (rf, lbl) in enumerate((("下級職", "下级兵种"), ("上級職", "上级兵种"))):
            ttk.Label(g, text=f"{lbl} ({rf}):", style="Muted.TLabel").grid(row=row_i, column=0, sticky="w", pady=3)
            v = tk.StringVar()
            self._cc_vars[rf] = v
            ttk.Entry(g, textvariable=v).grid(row=row_i, column=1, sticky="ew", padx=(6, 6), pady=3)
            bfrm = ttk.Frame(g, style="Card.TFrame")
            bfrm.grid(row=row_i, column=2, sticky="e", pady=3)
            ttk.Button(bfrm, text="选择…", style="Small.TButton", command=lambda f=rf: self._pick_job_into(self._cc_vars, f)).pack(side="left", padx=(0, 4))
            ttk.Button(bfrm, text="清空", style="Small.TButton", command=lambda f=rf: self._cc_vars[f].set("")).pack(side="left", padx=(0, 4))
            ttk.Button(bfrm, text="→", width=3, style="Small.TButton", command=lambda f=rf: self._jump_job_var(self._cc_vars[f])).pack(side="left")

        # CC必要アイテム / CC表示武器
        for row_i, (ifld, lbl) in enumerate((("CC必要アイテム", "转职必要道具"), ("CC表示武器", "转职展示武器")), start=2):
            ttk.Label(g, text=f"{lbl}:", style="Muted.TLabel").grid(row=row_i, column=0, sticky="w", pady=3)
            v = tk.StringVar()
            self._cc_vars[ifld] = v
            ttk.Entry(g, textvariable=v).grid(row=row_i, column=1, sticky="ew", padx=(6, 6), pady=3)
            bfrm = ttk.Frame(g, style="Card.TFrame")
            bfrm.grid(row=row_i, column=2, sticky="e", pady=3)
            ttk.Button(bfrm, text="选择…", style="Small.TButton", command=lambda f=ifld: self._pick_item_into(self._cc_vars, f)).pack(side="left", padx=(0, 4))
            ttk.Button(bfrm, text="清空", style="Small.TButton", command=lambda f=ifld: self._cc_vars[f].set("")).pack(side="left", padx=(0, 4))
            ttk.Button(bfrm, text="→", width=3, style="Small.TButton", command=lambda f=ifld: self._jump_item_var(self._cc_vars[f])).pack(side="left")

        # 不合格係数 / 返還試験 on one compact row
        p_row = ttk.Frame(g, style="Card.TFrame")
        p_row.grid(row=4, column=0, columnspan=3, sticky="ew", pady=(4, 2))
        ttk.Label(p_row, text="不合格系数（推断, s8）:", style="Muted.TLabel").pack(side="left")
        self._cc_vars["不合格係数"] = tk.StringVar()
        ttk.Entry(p_row, textvariable=self._cc_vars["不合格係数"], width=8).pack(side="left", padx=(6, 16))
        ttk.Label(p_row, text="返还考试（推断）:", style="Muted.TLabel").pack(side="left")
        self._cc_vars["返還試験"] = tk.StringVar()
        ttk.Combobox(
            p_row, textvariable=self._cc_vars["返還試験"], width=22,
            values=[f"{k}: {v}" for k, v in jc.REFUND_EXAM_LABELS.items()],
        ).pack(side="left", padx=(6, 0))

        # Quick CC actions
        qbar = ttk.Frame(g, style="Card.TFrame")
        qbar.grid(row=5, column=0, columnspan=3, sticky="w", pady=(6, 0))
        ttk.Button(qbar, text="解除性别限制", style="Small.TButton", command=lambda: self._quick_cc_clear("sex")).pack(side="left", padx=(0, 6))
        ttk.Button(qbar, text="取消转职道具需求", style="Small.TButton", command=lambda: self._cc_vars["CC必要アイテム"].set("")).pack(side="left", padx=(0, 6))
        ttk.Button(qbar, text="清空禁止角色", style="Small.TButton", command=lambda: self._quick_cc_clear("banned")).pack(side="left", padx=(0, 6))
        ttk.Button(qbar, text="清空必要条件", style="Small.TButton", command=lambda: self._quick_cc_clear("CC必要条件")).pack(side="left", padx=(0, 6))
        ttk.Button(qbar, text="清空隐藏条件", style="Small.TButton", command=lambda: self._quick_cc_clear("CC秘匿条件")).pack(side="left")

        # Nested Condition Editors: stacked vertically so neither table clips on narrower screens
        c2 = SectionCard(parent, title="转职条件组（外层数组为条件组，内层为组内条件项；保留原始字符串结构）")
        c2.pack(fill="x", pady=(0, 8))
        cb = c2.content
        self._cond_trees: dict[str, ttk.Treeview] = {}
        for ci, (cfld, clbl) in enumerate((("CC必要条件", "转职必要条件 (CC必要条件)"), ("CC秘匿条件", "转职隐藏条件 (CC秘匿条件)"))):
            box = ttk.Frame(cb, style="Card.TFrame")
            box.pack(fill="x", pady=(0 if ci == 0 else 8, 0))
            ttk.Label(box, text=clbl, style="Card.TLabel").pack(anchor="w")
            tbar = ttk.Frame(box, style="Card.TFrame")
            tbar.pack(fill="x", pady=(2, 4))
            ttk.Button(tbar, text="+条件组", style="Small.TButton", command=lambda f=cfld: self._add_cond_group(f)).pack(side="left", padx=(0, 4))
            ttk.Button(tbar, text="编辑选中组", style="Small.TButton", command=lambda f=cfld: self._edit_cond_group(f)).pack(side="left", padx=(0, 4))
            ttk.Button(tbar, text="删除组", style="Small.TButton", command=lambda f=cfld: self._del_cond_group(f)).pack(side="left", padx=(0, 4))
            ttk.Button(tbar, text="恢复原版", style="Small.TButton", command=lambda f=cfld: self._restore_single_field(f)).pack(side="left")
            tw = ScrolledTreeview(box, columns=("conds",), show="tree headings")
            tw.pack(fill="x")
            tw.tree.configure(height=3)
            tw.tree.heading("#0", text="组#", anchor="w")
            tw.tree.heading("conds", text="组内条件", anchor="w")
            tw.tree.column("#0", width=52, stretch=False)
            tw.tree.column("conds", width=360)
            tw.tree.bind("<Double-1>", lambda _e, f=cfld: self._edit_cond_group(f))
            self._cond_trees[cfld] = tw.tree

        # Banned persons
        c3 = SectionCard(parent, title="禁止转职角色 (CC禁止キャラ)")
        c3.pack(fill="x", pady=(0, 8))
        b3 = c3.content
        bar3 = ttk.Frame(b3, style="Card.TFrame")
        bar3.pack(fill="x", pady=(0, 4))
        ttk.Button(bar3, text="添加禁止角色…", style="Small.TButton", command=self._add_banned_person).pack(side="left", padx=(0, 6))
        ttk.Button(bar3, text="移除选中", style="Small.TButton", command=self._remove_banned_person).pack(side="left", padx=(0, 6))
        ttk.Button(bar3, text="跳转角色编辑器 →", style="Small.TButton", command=self._jump_banned_person).pack(side="left")
        bw = ScrolledTreeview(b3, columns=("pid",), show="tree headings")
        bw.pack(fill="x")
        self.banned_tree = bw.tree
        self.banned_tree.configure(height=3)
        self.banned_tree.heading("#0", text="角色名称", anchor="w")
        self.banned_tree.heading("pid", text="PID", anchor="w")
        self.banned_tree.column("#0", width=180)
        self.banned_tree.column("pid", width=220)
        self.banned_tree.bind("<Double-1>", lambda _e: self._jump_banned_person())

        # Linked characters (read-only live view)
        c4 = SectionCard(parent, title="角色转职联动（来自实时角色编辑器 / Person.bin / Growth.bin，双击跳转角色编辑器）")
        c4.pack(fill="x")
        lw = ScrolledTreeview(c4.content, columns=("role", "id"), show="tree headings")
        lw.pack(fill="x")
        self.char_link_tree = lw.tree
        self.char_link_tree.configure(height=5)
        self.char_link_tree.heading("#0", text="角色 / 成长表", anchor="w")
        self.char_link_tree.heading("role", text="关联类型", anchor="w")
        self.char_link_tree.heading("id", text="编号", anchor="w")
        self.char_link_tree.column("#0", width=180)
        self.char_link_tree.column("role", width=130)
        self.char_link_tree.column("id", width=220)
        self.char_link_tree.bind("<Double-1>", lambda _e: self._jump_linked_char())

    def _apply_weapon_preset(self, preset: str) -> None:
        if not self.session or not self._cur_jid:
            return
        row = self.session.find_job_row(self._cur_jid)
        assert row is not None
        target_fields: list[str] = []
        if preset == "phys":
            target_fields = ["剣", "槍", "斧", "弓", "格闘"]
        elif preset == "magic":
            target_fields = ["黒魔", "白魔"]
        elif preset == "all":
            target_fields = ["剣", "槍", "斧", "弓", "格闘", "黒魔", "白魔"]
        elif preset == "clear_cc":
            target_fields = [f"{jp}#2" for _i, jp, _, _ in jc.WEAPON_APTITUDE_FIELDS] + list(jc.SHARED_CHOICE_FIELDS)
        if not self._guard_overlapping_draft(target_fields, "应用武器资质预设"):
            return
        changes: dict[str, Any] = {}
        if preset in ("phys", "magic", "all"):
            for jp in target_fields:
                if int(row.values.get(jp, -1)) < 0:
                    changes[jp] = 0
        elif preset == "clear_cc":
            for _i, jp, _, _ in jc.WEAPON_APTITUDE_FIELDS:
                changes[f"{jp}#2"] = 0
            for sf in jc.SHARED_CHOICE_FIELDS:
                changes[sf] = jc.SHARED_CHOICE_NONE
        if changes:
            outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.update_job_fields(self._cur_jid, changes))
            if outcome is None:
                return False
            applied = outcome.value
            self._sync_fields_to_widgets(applied or list(changes.keys()))

    def _refresh_dedicated_equip_tree(self) -> None:
        self.equip_tree.delete(*self.equip_tree.get_children())
        if not self.session or not self._cur_jid:
            return
        row = self.session.find_job_row(self._cur_jid)
        if row is None:
            return
        for idx, iid in enumerate(row.values.get("専用装備", []) or []):
            self.equip_tree.insert(
                "", "end", iid=f"EQ:{idx}",
                text=self.session.item_name(iid),
                values=(iid, self.session.item_help(iid)[:120]),
            )

    def _add_dedicated_equip(self) -> None:
        if not self.session or not self._cur_jid:
            return
        dlg = ItemPickerDialog(self, "选择专用装备", self.session.item_picker_entries(), self.p)
        self.wait_window(dlg)
        if not dlg.result:
            return
        row = self.session.find_job_row(self._cur_jid)
        assert row is not None
        cur = list(row.values.get("専用装備", []) or [])
        if dlg.result not in cur:
            cur.append(dlg.result)
            outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.update_job_fields(self._cur_jid, {'専用装備': cur}))
            if outcome is None:
                return False
            self._refresh_dedicated_equip_tree()
            self._refresh_raw_tab_if_active(force=True)
            self._notify_changed()

    def _remove_dedicated_equip(self) -> None:
        if not self.session or not self._cur_jid:
            return
        sel = self.equip_tree.selection()
        if not sel:
            return
        idx = int(sel[0].split(":")[1])
        row = self.session.find_job_row(self._cur_jid)
        assert row is not None
        cur = list(row.values.get("専用装備", []) or [])
        if 0 <= idx < len(cur):
            cur.pop(idx)
            outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.update_job_fields(self._cur_jid, {'専用装備': cur}))
            if outcome is None:
                return False
            self._refresh_dedicated_equip_tree()
            self._refresh_raw_tab_if_active(force=True)
            self._notify_changed()

    def _jump_dedicated_equip(self) -> None:
        sel = self.equip_tree.selection()
        if not sel or self._on_open_item is None:
            return
        vals = self.equip_tree.item(sel[0], "values")
        if vals and vals[0]:
            self._on_open_item(vals[0])

    def _select_skill_cat(self, field_name: str) -> None:
        self._active_skill_cat.set(field_name)
        zh = dict(jc.SKILL_ARRAY_FIELDS).get(field_name, field_name)
        self._skill_cat_lbl.configure(text=f"{zh} ({field_name})")
        self._refresh_skill_cat_buttons()
        self._refresh_skill_tree()

    def _refresh_skill_cat_buttons(self) -> None:
        if not self.session or not self._cur_jid:
            return
        row = self.session.find_job_row(self._cur_jid)
        if row is None:
            return
        active = self._active_skill_cat.get()
        for sf, zh in jc.SKILL_ARRAY_FIELDS:
            cnt = len(row.values.get(sf, []) or [])
            btn = self._skill_cat_btns[sf]
            btn.configure(
                text=f"{zh} ({cnt})",
                style="Accent.TButton" if sf == active else "Small.TButton",
            )

    def _refresh_skill_tree(self) -> None:
        self.skill_tree.delete(*self.skill_tree.get_children())
        if not self.session or not self._cur_jid:
            return
        row = self.session.find_job_row(self._cur_jid)
        if row is None:
            return
        sf = self._active_skill_cat.get()
        for idx, sid in enumerate(row.values.get(sf, []) or []):
            self.skill_tree.insert(
                "", "end", iid=f"SK:{idx}",
                text=self.session.skill_name(sid),
                values=(sid, self.session.skill_help(sid)[:160]),
            )

    def _add_skill(self) -> None:
        if not self.session or not self._cur_jid:
            return
        sf = self._active_skill_cat.get()
        dlg = SkillPickerDialog(self, f"添加到 {sf}", self.session.skill_picker_entries(), self.p)
        self.wait_window(dlg)
        if not dlg.result:
            return
        row = self.session.find_job_row(self._cur_jid)
        assert row is not None
        cur = list(row.values.get(sf, []) or [])
        cur.append(dlg.result)
        outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.update_job_fields(self._cur_jid, {sf: cur}))
        if outcome is None:
            return False
        self._refresh_skill_cat_buttons()
        self._refresh_skill_tree()
        self._refresh_raw_tab_if_active(force=True)
        self._notify_changed()

    def _replace_skill(self) -> None:
        if not self.session or not self._cur_jid:
            return
        sel = self.skill_tree.selection()
        if not sel:
            return
        idx = int(sel[0].split(":")[1])
        sf = self._active_skill_cat.get()
        row = self.session.find_job_row(self._cur_jid)
        assert row is not None
        cur = list(row.values.get(sf, []) or [])
        dlg = SkillPickerDialog(self, f"替换 {sf}", self.session.skill_picker_entries(), self.p, initial_value=cur[idx])
        self.wait_window(dlg)
        if not dlg.result:
            return
        cur[idx] = dlg.result
        outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.update_job_fields(self._cur_jid, {sf: cur}))
        if outcome is None:
            return False
        self._refresh_skill_tree()
        self._refresh_raw_tab_if_active(force=True)
        self._notify_changed()

    def _remove_skill(self) -> None:
        if not self.session or not self._cur_jid:
            return
        sel = self.skill_tree.selection()
        if not sel:
            return
        idx = int(sel[0].split(":")[1])
        sf = self._active_skill_cat.get()
        row = self.session.find_job_row(self._cur_jid)
        assert row is not None
        cur = list(row.values.get(sf, []) or [])
        if 0 <= idx < len(cur):
            cur.pop(idx)
            outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.update_job_fields(self._cur_jid, {sf: cur}))
            if outcome is None:
                return False
            self._refresh_skill_cat_buttons()
            self._refresh_skill_tree()
            self._refresh_raw_tab_if_active(force=True)
            self._notify_changed()

    def _move_skill(self, delta: int) -> None:
        if not self.session or not self._cur_jid:
            return
        sel = self.skill_tree.selection()
        if not sel:
            return
        idx = int(sel[0].split(":")[1])
        sf = self._active_skill_cat.get()
        row = self.session.find_job_row(self._cur_jid)
        assert row is not None
        cur = list(row.values.get(sf, []) or [])
        ni = idx + delta
        if not (0 <= ni < len(cur)):
            return
        cur[idx], cur[ni] = cur[ni], cur[idx]
        outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.update_job_fields(self._cur_jid, {sf: cur}))
        if outcome is None:
            return False
        self._refresh_skill_tree()
        self.skill_tree.selection_set(f"SK:{ni}")
        self._notify_changed()

    def _clear_skill_cat(self) -> None:
        if not self.session or not self._cur_jid:
            return
        sf = self._active_skill_cat.get()
        outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.update_job_fields(self._cur_jid, {sf: []}))
        if outcome is None:
            return False
        self._refresh_skill_cat_buttons()
        self._refresh_skill_tree()
        self._refresh_raw_tab_if_active(force=True)
        self._notify_changed()

    def _copy_ally_enemy_skills(self, ally_to_enemy: bool) -> None:
        if not self.session or not self._cur_jid:
            return
        row = self.session.find_job_row(self._cur_jid)
        assert row is not None
        if ally_to_enemy:
            changes = {
                "敵軍スキル": list(row.values.get("味方スキル", []) or []),
                "敵軍猛撃スキル": list(row.values.get("味方猛撃スキル", []) or []),
            }
        else:
            changes = {
                "味方スキル": list(row.values.get("敵軍スキル", []) or []),
                "味方猛撃スキル": list(row.values.get("敵軍猛撃スキル", []) or []),
            }
        outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.update_job_fields(self._cur_jid, changes))
        if outcome is None:
            return False
        self._refresh_skill_cat_buttons()
        self._refresh_skill_tree()
        self._refresh_raw_tab_if_active(force=True)
        self._notify_changed()

    def _jump_selected_skill(self) -> None:
        sel = self.skill_tree.selection()
        if not sel:
            messagebox.showinfo("提示", "请先在技能列表中选择一个技能。", parent=self)
            return
        if self._on_open_skill is None:
            return
        vals = self.skill_tree.item(sel[0], "values")
        if vals and vals[0]:
            self._on_open_skill(vals[0])

    def _refresh_growth_learn_if_active(self, *, force: bool = False) -> None:
        if not self.session or not self._cur_jid:
            self._growth_learn_cache = None
            self._growth_tab_loaded_key = None
            self.growth_learn_tree.delete(*self.growth_learn_tree.get_children())
            self._growth_learn_summary_lbl.configure(text="")
            return
        if not self._is_skills_tab_active():
            self._growth_tab_loaded_key = None
            return
        mode = self._growth_learn_mode.get()
        key = (
            self._cur_jid,
            self.session._session_rev,
            self.session._edit_seq,
            self.session._person_companion_rev(),
            self.session._item_skill_companion_rev(),
            mode,
        )
        if not force and self._growth_tab_loaded_key == key:
            return
        need_char = mode.startswith("关联角色专属") or mode.startswith("全部相关")
        need_all = mode.startswith("全部通用资质")
        self._growth_learn_cache = self.session.job_skill_learning_links(
            self._cur_jid,
            include_char_entries=need_char,
            include_generic_all=need_all,
        )
        self._growth_learn_summary_lbl.configure(text=self._growth_learn_cache["summary"])
        self._render_growth_learn_tree()
        self._growth_tab_loaded_key = key

    def _refresh_growth_learn_tree(self) -> None:
        self._growth_tab_loaded_key = None
        if self._is_skills_tab_active():
            self._refresh_growth_learn_if_active(force=True)

    def _render_growth_learn_tree(self) -> None:
        self.growth_learn_tree.delete(*self.growth_learn_tree.get_children())
        data = self._growth_learn_cache
        if not data:
            return
        mode = self._growth_learn_mode.get()
        if mode.startswith("仅擅长加成"):
            rows = data["generic_specialty"]
        elif mode.startswith("关联角色专属"):
            rows = data["char_entries"]
        elif mode.startswith("全部相关"):
            rows = list(data["generic_matched"]) + list(data["char_entries"])
        elif mode.startswith("全部通用资质"):
            rows = data["generic_all"]
        else:
            rows = data["generic_matched"]
        for idx, it in enumerate(rows):
            self.growth_learn_tree.insert(
                "",
                "end",
                iid=f"gl_{idx}",
                text=it["skill_name"],
                values=(it["sid"], it["source_label"], it["req_text"], it["skill_help"]),
            )

    def _jump_selected_growth_skill(self) -> None:
        sel = self.growth_learn_tree.selection()
        if not sel:
            messagebox.showinfo("提示", "请先在技能习得列表中选择一个技能。", parent=self)
            return
        if self._on_open_skill is None:
            return
        vals = self.growth_learn_tree.item(sel[0], "values")
        if vals and vals[0]:
            self._on_open_skill(vals[0])

    def _pick_job_into(self, target_vars: dict[str, tk.StringVar], field: str) -> None:
        if not self.session:
            return
        _names, meta = self.session.job_meta_for_person_editor()
        entries = sorted(meta.values(), key=lambda e: (e["rank"], e["is_dismount"], e["jid"]))
        init_jid = self._parse_ref_id(target_vars[field].get()) or None
        dlg = JobPickerDialog(self, f"选择兵种 ({field})", entries, self.p, initial_value=init_jid)
        self.wait_window(dlg)
        if dlg.result is not None:
            target_vars[field].set(self._fmt_job_ref(dlg.result) if dlg.result else "")

    def _pick_item_into(self, target_vars: dict[str, tk.StringVar], field: str) -> None:
        if not self.session:
            return
        init_iid = self._parse_ref_id(target_vars[field].get()) or None
        dlg = ItemPickerDialog(
            self,
            f"选择道具 ({field})",
            self.session.item_picker_entries(),
            self.p,
            initial_value=init_iid,
        )
        self.wait_window(dlg)
        if dlg.result is not None:
            target_vars[field].set(self._fmt_item_ref(dlg.result) if dlg.result else "")

    def _jump_job_var(self, var: tk.StringVar) -> None:
        jid = self._parse_ref_id(var.get())
        if jid:
            self.select_job_by_id(jid)

    def _jump_item_var(self, var: tk.StringVar) -> None:
        iid = self._parse_ref_id(var.get())
        if iid and self._on_open_item is not None:
            self._on_open_item(iid)

    def _quick_cc_clear(self, what: str) -> None:
        if not self.session or not self._cur_jid:
            return
        field_map = {
            "sex": "性別",
            "banned": "CC禁止キャラ",
            "CC必要条件": "CC必要条件",
            "CC秘匿条件": "CC秘匿条件",
        }
        target_field = field_map.get(what)
        if not target_field:
            return
        if not self._guard_overlapping_draft([target_field], f"快捷清空 {target_field}"):
            return
        if what == "sex":
            outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.update_job_fields(self._cur_jid, {'性別': 0}))
            if outcome is None:
                return False
        elif what == "banned":
            outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.update_job_fields(self._cur_jid, {'CC禁止キャラ': []}))
            if outcome is None:
                return False
        elif what in ("CC必要条件", "CC秘匿条件"):
            outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.update_job_fields(self._cur_jid, {what: []}))
            if outcome is None:
                return False
        self._sync_fields_to_widgets([target_field])

    def _refresh_cond_trees(self) -> None:
        if not self.session or not self._cur_jid:
            return
        row = self.session.find_job_row(self._cur_jid)
        if row is None:
            return
        for cfld, tree in self._cond_trees.items():
            tree.delete(*tree.get_children())
            for gi, grp in enumerate(row.values.get(cfld, []) or []):
                pretty = " , ".join(self.session.cc_condition_display(tok) for tok in grp)
                tree.insert("", "end", iid=f"CG:{gi}", text=f"组 {gi + 1}", values=(pretty,))

    def _add_cond_group(self, cfld: str) -> None:
        if not self.session or not self._cur_jid:
            return
        dlg = _ConditionGroupDialog(
            self,
            f"新增条件组 ({cfld})",
            self.session.cc_condition_options(cfld),
            self.session.cc_condition_label,
            self.p,
            allow_empty=False,
        )
        self.wait_window(dlg)
        if not dlg.result:
            return
        row = self.session.find_job_row(self._cur_jid)
        assert row is not None
        cur = [list(g) for g in (row.values.get(cfld, []) or [])]
        cur.append(dlg.result)
        outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.update_job_fields(self._cur_jid, {cfld: cur}))
        if outcome is None:
            return False
        self._refresh_cond_trees()
        self._refresh_raw_tab_if_active(force=True)
        self._notify_changed()

    def _edit_cond_group(self, cfld: str) -> None:
        if not self.session or not self._cur_jid:
            return
        tree = self._cond_trees[cfld]
        sel = tree.selection()
        if not sel:
            return
        gi = int(sel[0].split(":")[1])
        row = self.session.find_job_row(self._cur_jid)
        assert row is not None
        cur = [list(g) for g in (row.values.get(cfld, []) or [])]
        dlg = _ConditionGroupDialog(
            self,
            f"编辑条件组 ({cfld} 组 {gi + 1})",
            self.session.cc_condition_options(cfld),
            self.session.cc_condition_label,
            self.p,
            initial_items=cur[gi],
            allow_empty=True,
        )
        self.wait_window(dlg)
        if dlg.result is None:
            return
        if dlg.result:
            cur[gi] = dlg.result
        else:
            cur.pop(gi)
        outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.update_job_fields(self._cur_jid, {cfld: cur}))
        if outcome is None:
            return False
        self._refresh_cond_trees()
        self._refresh_raw_tab_if_active(force=True)
        self._notify_changed()

    def _del_cond_group(self, cfld: str) -> None:
        if not self.session or not self._cur_jid:
            return
        tree = self._cond_trees[cfld]
        sel = tree.selection()
        if not sel:
            return
        gi = int(sel[0].split(":")[1])
        row = self.session.find_job_row(self._cur_jid)
        assert row is not None
        cur = [list(g) for g in (row.values.get(cfld, []) or [])]
        if 0 <= gi < len(cur):
            cur.pop(gi)
            outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.update_job_fields(self._cur_jid, {cfld: cur}))
            if outcome is None:
                return False
            self._refresh_cond_trees()
            self._refresh_raw_tab_if_active(force=True)
            self._notify_changed()

    def _restore_single_field(self, field: str) -> None:
        if not self.session or not self._cur_jid:
            return
        if not self._guard_overlapping_draft([field], f"恢复字段 {field}"):
            return
        outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.restore_field_vanilla(self._cur_jid, field))
        if outcome and outcome.value:
            self._sync_fields_to_widgets([field])

    def _refresh_banned_tree(self) -> None:
        self.banned_tree.delete(*self.banned_tree.get_children())
        if not self.session or not self._cur_jid:
            return
        row = self.session.find_job_row(self._cur_jid)
        if row is None:
            return
        for idx, pid in enumerate(row.values.get("CC禁止キャラ", []) or []):
            self.banned_tree.insert("", "end", iid=f"BP:{idx}", text=self.session.person_name(pid), values=(pid,))

    def _add_banned_person(self) -> None:
        if not self.session or not self._cur_jid:
            return
        dlg = _SimpleListPickerDialog(self, "添加禁止转职角色", self.session.person_picker_entries(), self.p)
        self.wait_window(dlg)
        if not dlg.result:
            return
        row = self.session.find_job_row(self._cur_jid)
        assert row is not None
        cur = list(row.values.get("CC禁止キャラ", []) or [])
        if dlg.result not in cur:
            cur.append(dlg.result)
            outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.update_job_fields(self._cur_jid, {'CC禁止キャラ': cur}))
            if outcome is None:
                return False
            self._refresh_banned_tree()
            self._refresh_char_link_tree()
            self._refresh_raw_tab_if_active(force=True)
            self._notify_changed()

    def _remove_banned_person(self) -> None:
        if not self.session or not self._cur_jid:
            return
        sel = self.banned_tree.selection()
        if not sel:
            return
        idx = int(sel[0].split(":")[1])
        row = self.session.find_job_row(self._cur_jid)
        assert row is not None
        cur = list(row.values.get("CC禁止キャラ", []) or [])
        if 0 <= idx < len(cur):
            cur.pop(idx)
            outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.update_job_fields(self._cur_jid, {'CC禁止キャラ': cur}))
            if outcome is None:
                return False
            self._refresh_banned_tree()
            self._refresh_char_link_tree()
            self._refresh_raw_tab_if_active(force=True)
            self._notify_changed()

    def _jump_banned_person(self) -> None:
        sel = self.banned_tree.selection()
        if not sel or self._on_open_person is None:
            return
        vals = self.banned_tree.item(sel[0], "values")
        if vals and vals[0]:
            self._on_open_person(vals[0])

    def _refresh_char_link_tree(self) -> None:
        self.char_link_tree.delete(*self.char_link_tree.get_children())
        self._last_char_links = None
        if not self.session or not self._cur_jid:
            return
        links = self.session.find_job_character_links(self._cur_jid)
        self._last_char_links = links
        for key, role_lbl in (
            ("default_job", "默认兵种"),
            ("pre_default", "前期默认兵种"),
            ("post_default", "后期默认兵种"),
            ("banned", "禁止转职"),
            ("growth_list", "成长列表引用"),
            ("auto_growth_judge", "自动成长判定"),
        ):
            for idx, (cid, cname) in enumerate(links[key]):
                self.char_link_tree.insert("", "end", iid=f"CL:{key}:{idx}", text=cname, values=(role_lbl, cid))

    def _jump_linked_char(self) -> None:
        sel = self.char_link_tree.selection()
        if not sel or self._on_open_person is None:
            return
        vals = self.char_link_tree.item(sel[0], "values")
        if vals and len(vals) >= 2 and str(vals[1]).startswith("PID_"):
            self._on_open_person(str(vals[1]))
