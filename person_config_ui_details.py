"""person_config_ui_details.py - Stats, skills/learnset, profile/costume/support, and raw tab UI mixin."""
from __future__ import annotations

import mod_ref_ui as guard_ui

import tkinter as tk
from tkinter import messagebox, simpledialog, ttk
from typing import Any

from mod_ui_theme import ScrollablePanel, ScrolledTreeview, SectionCard
from mod_ui_widgets import ItemPickerDialog, SkillPickerDialog, filter_raw_fields_tree
import person_config as pc


class PersonDetailsUiMixin:
    """Stats, learnset, profile/costume/support, and raw-fields tabs and CRUD actions."""

    def _build_stats_growth_tab(self) -> None:
        sp = ScrollablePanel(self.nb)
        self.nb.add(sp, text="能力、成长与资质")
        f = sp.body

        def _grid_card(title: str, pairs: tuple[tuple[str, str], ...], cols: int = 4) -> None:
            card = SectionCard(f, title)
            card.pack(fill="x", pady=(0, 8))
            b = card.content
            for i, (k, lbl) in enumerate(pairs):
                r, c = divmod(i, cols)
                ttk.Label(b, text=lbl + ":", style="Muted.TLabel").grid(row=r, column=c * 2, sticky="w", pady=3, padx=(0, 4))
                ttk.Entry(b, textvariable=self._pvar(k), width=8).grid(row=r, column=c * 2 + 1, sticky="w", pady=3, padx=(0, 12))

        _grid_card("基础能力值", pc.PERSON_STAT_KEYS)
        _grid_card("个人成长率 (%)", pc.PERSON_GROWTH_KEYS, cols=3)
        _grid_card("属性上限值", pc.PERSON_CAP_KEYS)
        _grid_card("武器与兵种初始熟练度", pc.PERSON_APT_KEYS)
        _grid_card("技能资质补正 (+得意 / -苦手)", pc.PERSON_APT_MOD_KEYS)

    def _build_skills_learn_tab(self) -> None:
        sp = ScrollablePanel(self.nb)
        self._learnset_tab = sp
        self.nb.add(sp, text="技能、物品与学习表")
        f = sp.body

        self._item_skill_previews: dict[str, tuple[str, ttk.Label]] = {}
        c1 = SectionCard(f, "初始携带与强制技能/魔法 (逗号分隔)")
        c1.pack(fill="x", pady=(0, 8))
        b1 = c1.content
        b1.columnconfigure(1, weight=1)

        item_fields = [
            ("初期アイテム", "初始物品:", "item"),
            ("強制スキル", "强制特技:", "skill"),
            ("除外スキル", "除外特技:", "skill"),
            ("強制魔法", "强制魔法:", "item"),
            ("強制戦技", "强制战技:", "skill"),
            ("技能習得", "学习分组 (LID):", "lid"),
        ]
        for idx, (k, lbl, kind) in enumerate(item_fields):
            base_r = idx * 2
            ttk.Label(b1, text=lbl, style="Muted.TLabel").grid(row=base_r, column=0, sticky="w", pady=(4, 1))
            var = self._pvar(k)
            ttk.Entry(b1, textvariable=var).grid(row=base_r, column=1, sticky="ew", padx=(6, 6), pady=(4, 1))
            if kind in ("item", "skill"):
                ttk.Button(
                    b1,
                    text="添加…",
                    style="Small.TButton",
                    command=lambda fld=k, kd=kind: self._append_picker_token(fld, kd),
                ).grid(row=base_r, column=2, pady=(4, 1))
            plbl = ttk.Label(b1, text="", style="Muted.TLabel", wraplength=680, justify="left")
            plbl.grid(row=base_r + 1, column=1, columnspan=2, sticky="w", padx=(6, 0), pady=(0, 5))
            self._item_skill_previews[k] = (kind, plbl)
            var.trace_add("write", lambda *_a, fld=k: self._refresh_single_token_preview(fld))

        c2 = SectionCard(f, "Growth.bin 技能习得明细 (当前角色关联 LID 分组)")
        c2.pack(fill="both", expand=True)
        b2 = c2.content

        lbar = ttk.Frame(b2, style="Card.TFrame")
        lbar.pack(fill="x", pady=(0, 6))
        self._cur_lid_var = tk.StringVar()
        self._lid_combo = ttk.Combobox(lbar, textvariable=self._cur_lid_var, state="readonly", width=22)
        self._lid_combo.pack(side="left")
        self._lid_combo.bind("<<ComboboxSelected>>", lambda _e: self._refresh_learnset_tree())
        ttk.Button(lbar, text="新增习得条目…", style="Small.TButton", command=self._add_learnset_row).pack(side="left", padx=(8, 0))
        ttk.Button(lbar, text="删除选中条目", style="Small.TButton", command=self._remove_learnset_row).pack(side="right")

        lwrap = ScrolledTreeview(b2, columns=("lvl", "ptype", "plvl", "sname", "effect", "sid"), show="headings")
        lwrap.pack(fill="both", expand=True)
        self.learn_tree = lwrap.tree
        self.learn_tree.configure(height=9)
        for cid, txt, w in (
            ("lvl", "等级", 46),
            ("ptype", "技能类型", 92),
            ("plvl", "技能等级", 64),
            ("sname", "技能名称", 130),
            ("effect", "具体效果 / 说明", 280),
            ("sid", "技能 ID", 150),
        ):
            self.learn_tree.heading(cid, text=txt, anchor="w")
            self.learn_tree.column(cid, width=w, minwidth=40)

    def _build_profile_support_tab(self) -> None:
        sp = ScrollablePanel(self.nb)
        self.nb.add(sp, text="名册、着装限制与支援")
        f = sp.body

        c1 = SectionCard(f, "Profile.bin 名册与 Roster.msbt.zst")
        c1.pack(fill="x", pady=(0, 8))
        b1 = c1.content
        b1.columnconfigure(1, weight=1)
        b1.columnconfigure(3, weight=1)

        p_num_fields = [
            ("年", "生年:"),
            ("月", "生月:"),
            ("日", "生日:"),
            ("身長(cm)", "身高(cm):"),
        ]
        for idx, (k, lbl) in enumerate(p_num_fields):
            r, c = divmod(idx, 2)
            ttk.Label(b1, text=lbl, style="Muted.TLabel").grid(row=r, column=c * 2, sticky="w", pady=3)
            var = tk.StringVar()
            self.prf_vars[k] = var
            ttk.Entry(b1, textvariable=var, width=14).grid(row=r, column=c * 2 + 1, sticky="w", padx=(6, 12), pady=3)

        self._roster_keys_order = ("肩書", "趣味", "好きなもの", "嫌いなもの", "経歴1")
        for idx, (rk, lbl) in enumerate(
            (("肩書", "称号:"), ("趣味", "兴趣:"), ("好きなもの", "喜欢:"), ("嫌いなもの", "讨厌:"), ("経歴1", "经历1:")),
            start=2,
        ):
            ttk.Label(b1, text=lbl, style="Muted.TLabel").grid(row=idx, column=0, sticky="w", pady=3)
            var = tk.StringVar()
            self._roster_vars[rk] = var
            ttk.Entry(b1, textvariable=var).grid(row=idx, column=1, columnspan=3, sticky="ew", padx=(6, 0), pady=3)

        c2 = SectionCard(f, "Costume.bin 着装限制 (禁止骑乘/兵种/特技)")
        c2.pack(fill="x", pady=(0, 8))
        b2 = c2.content
        cbar = ttk.Frame(b2, style="Card.TFrame")
        cbar.pack(fill="x", pady=(0, 6))
        ttk.Button(cbar, text="新增着装限制…", style="Small.TButton", command=self._add_costume_rule).pack(side="left")
        ttk.Button(cbar, text="移除选中限制", style="Small.TButton", command=self._remove_costume_rule).pack(side="right")

        cwrap = ScrolledTreeview(b2, columns=("job", "skill", "effect"), show="headings")
        cwrap.pack(fill="x")
        self.costume_tree = cwrap.tree
        self.costume_tree.configure(height=4)
        self.costume_tree.heading("job", text="禁止兵种", anchor="w")
        self.costume_tree.heading("skill", text="禁止特技", anchor="w")
        self.costume_tree.heading("effect", text="说明 / 特技效果", anchor="w")
        self.costume_tree.column("job", width=160)
        self.costume_tree.column("skill", width=180)
        self.costume_tree.column("effect", width=300)

        c3 = SectionCard(f, "Reliance.bin 支援矩阵与对话概览")
        c3.pack(fill="x")
        self.reliance_summary_lbl = ttk.Label(c3.content, text="", style="Card.TLabel", justify="left", wraplength=680)
        self.reliance_summary_lbl.pack(anchor="w")

    def _build_raw_tab(self) -> None:
        frm = ttk.Frame(self.nb, style="Card.TFrame", padding=8)
        self.nb.add(frm, text="全字段 (Raw)")
        bar = ttk.Frame(frm, style="Card.TFrame")
        bar.pack(fill="x", pady=(0, 6))
        ttk.Label(bar, text="过滤字段:", style="Muted.TLabel").pack(side="left")
        ttk.Entry(bar, textvariable=self._raw_q).pack(side="left", fill="x", expand=True, padx=(6, 8))
        ttk.Button(bar, text="编辑选中字段…", style="Small.TButton", command=self._edit_raw_field).pack(side="right")

        rwrap = ScrolledTreeview(frm, columns=("ftype", "val", "hint"), show="tree headings", selectmode="browse")
        rwrap.pack(fill="both", expand=True)
        self.raw_tree = rwrap.tree
        self.raw_tree.heading("#0", text="字段名", anchor="w")
        self.raw_tree.heading("ftype", text="类型", anchor="w")
        self.raw_tree.heading("val", text="当前值", anchor="w")
        self.raw_tree.heading("hint", text="中文名称 / 效果说明", anchor="w")
        self.raw_tree.column("#0", width=155)
        self.raw_tree.column("ftype", width=72, stretch=False)
        self.raw_tree.column("val", width=220)
        self.raw_tree.column("hint", width=280)
        self.raw_tree.tag_configure("changed", foreground=self.p["modified"])
        self.raw_tree.bind("<Double-1>", lambda _e: self._edit_raw_field())

    def _refresh_single_token_preview(self, field_name: str) -> None:
        if not self.session or field_name not in self._item_skill_previews:
            return
        kind, lbl = self._item_skill_previews[field_name]
        raw = self._pvar(field_name).get().strip()
        if not raw:
            lbl.configure(text="")
            return
        tokens = [t.strip() for t in raw.replace("，", ",").split(",") if t.strip()]
        lines: list[str] = []
        for tok in tokens:
            if kind == "item":
                d = self.session.describe_item(tok)
                lines.append(f"• {d['name']} ({tok}) — {d['summary']}")
            elif kind == "skill":
                d = self.session.describe_skill(tok)
                if d:
                    lines.append(f"• {d['name']} ({tok})：{d['summary']}")
                else:
                    lines.append(f"• {self.session.skill_name(tok)} ({tok})")
            else:
                lines.append(f"• {self.session.describe_learnset_group(tok)}")
        lbl.configure(text="\n".join(lines))

    def _refresh_costume_tree(self, pid: str) -> None:
        if not self.session or not hasattr(self, "costume_tree"):
            return
        self.costume_tree.delete(*self.costume_tree.get_children())
        for r_idx, cr in self.session.find_costume_restrictions(pid):
            jid = str(cr.values.get("禁止兵種", ""))
            sid = str(cr.values.get("禁止スキル", ""))
            j_disp = f"{self.session.job_name(jid)} ({jid})" if jid else "-"
            if sid:
                sdesc = self.session.describe_skill(sid)
                s_disp = f"{sdesc['name']} ({sid})" if sdesc else f"{self.session.skill_name(sid)} ({sid})"
                eff_disp = sdesc["summary"] if sdesc else ""
            else:
                s_disp, eff_disp = "-", ""
            self.costume_tree.insert("", "end", iid=str(r_idx), values=(j_disp, s_disp, eff_disp))

    def select_learnset(self, pid, lid, index):
        if not self.select_person_by_id(pid):
            return False
        self.nb.select(self._learnset_tab)
        self._cur_lid_var.set(lid)
        self._refresh_learnset_tree()
        if index is not None and self.learn_tree.exists(str(index)):
            self.learn_tree.selection_set(str(index))
            self.learn_tree.see(str(index))
        return True

    def _refresh_learnset_tree(self) -> None:
        self.learn_tree.delete(*self.learn_tree.get_children())
        if not self.session:
            return
        lid = self._cur_lid_var.get().strip()
        if not lid:
            return
        grp = next((g for g in self.session.growth_learn_table().groups if g.name == lid), None)
        if grp is None:
            return
        for idx, r in enumerate(grp.rows):
            sid = str(r.values.get("スキル", ""))
            pt = int(r.values.get("技能タイプ", 0))
            desc = self.session.describe_skill(sid)
            sname = desc["name"] if desc else self.session.skill_name(sid)
            seff = desc["summary"] if desc else ""
            self.learn_tree.insert(
                "",
                "end",
                iid=str(idx),
                values=(
                    r.values.get("レベル", 0),
                    pc.PROFICIENCY_TYPE_LABELS.get(pt, str(pt)),
                    r.values.get("技能レベル", 0),
                    sname,
                    seff,
                    sid,
                ),
            )

    def _filter_raw_fields(self) -> None:
        filter_raw_fields_tree(self.raw_tree, self._raw_q, self._raw_cache, use_key_as_iid=True)

    def _append_picker_token(self, field_name: str, kind: str) -> None:
        if not self.session:
            return
        cur_txt = self._pvar(field_name).get().strip()
        picked: str | None = None
        if kind == "item":
            entries = self.session.item_picker_entries()
            dlg = ItemPickerDialog(self, f"选择 {field_name}", entries, self.p)
            self.wait_window(dlg)
            picked = dlg.result
        else:
            skills = self.session.skill_picker_entries()
            dlg = SkillPickerDialog(self, f"选择 {field_name}", skills, self.p)
            self.wait_window(dlg)
            picked = dlg.result
        if picked:
            tokens = [t.strip() for t in cur_txt.split(",") if t.strip()]
            tokens.append(picked)
            self._pvar(field_name).set(", ".join(tokens))

    def _add_learnset_row(self) -> None:
        if not self.session:
            return
        lid = self._cur_lid_var.get().strip()
        if not lid:
            messagebox.showinfo("提示", "当前角色未关联技能学习分组 (LID_*)", parent=self)
            return
        skills = self.session.skill_picker_entries()
        dlg = SkillPickerDialog(self, f"为 {lid} 添加习得技能", skills, self.p)
        self.wait_window(dlg)
        if not dlg.result:
            return
        lvl = simpledialog.askinteger("习得等级", "请输入习得等级 (1~99):", initialvalue=1, minvalue=1, maxvalue=99, parent=self)
        if lvl is None:
            return
        outcome = guard_ui.guarded_edit(self, self._cur_pid, lambda trial: trial.add_learnset_entry(lid, level=lvl, prof_type=0, prof_level=0, skill_id=dlg.result),
            template=guard_ui.guard.template_key("person_learnset", lid))
        if outcome is None:
            return False
        self._refresh_learnset_tree()
        self._update_dirty_lbl()

    def _remove_learnset_row(self) -> None:
        if not self.session:
            return
        sel = self.learn_tree.selection()
        lid = self._cur_lid_var.get().strip()
        if not sel or not lid:
            return
        outcome = guard_ui.guarded_edit(self, self._cur_pid, lambda trial: trial.remove_learnset_entry(lid, int(sel[0])),
            template=guard_ui.guard.template_key("person_learnset", lid))
        if outcome is None:
            return False
        self._refresh_learnset_tree()
        self._update_dirty_lbl()

    def _refresh_raw_cache_for_current(self) -> None:
        if not self.session or not self._cur_pid:
            return
        row = self.session.find_person_row(self._cur_pid)
        if row is None:
            return
        van_vals = self.session._van_person_map.get(self._cur_pid, {})
        self._raw_cache = []
        for fdef in self.session.person_table().fields:
            cur_v = row.values.get(fdef.unique_name)
            changed = cur_v != van_vals.get(fdef.unique_name) if van_vals else True
            hint = self.session.resolve_value_hint(fdef.unique_name, cur_v)
            self._raw_cache.append((fdef.unique_name, fdef.ftype, repr(cur_v), hint, changed))
        self._filter_raw_fields()

    def _add_costume_rule(self) -> None:
        if not self.session or not self._cur_pid:
            return
        # Pick prohibited job (optional) + prohibited skill via SkillPickerDialog
        dlg_win = tk.Toplevel(self)
        dlg_win.title("新增着装限制")
        dlg_win.geometry("560x210")
        dlg_win.configure(bg=self.p["bg"])
        dlg_win.transient(self)
        dlg_win.grab_set()
        frm = ttk.Frame(dlg_win, style="Card.TFrame", padding=14)
        frm.pack(fill="both", expand=True)
        frm.columnconfigure(1, weight=1)

        job_var = tk.StringVar()
        skill_var = tk.StringVar()
        skill_desc_lbl = ttk.Label(frm, text="", style="Muted.TLabel", wraplength=440, justify="left")

        ttk.Label(frm, text="禁止兵种 (可选):", style="Muted.TLabel").grid(row=0, column=0, sticky="w", pady=4)
        jcb = ttk.Combobox(
            frm,
            textvariable=job_var,
            values=[""] + [f"{jid} — {self.session.job_name(jid)}" for jid in self.session.all_job_ids()],
        )
        jcb.grid(row=0, column=1, columnspan=2, sticky="ew", padx=(6, 0), pady=4)

        ttk.Label(frm, text="禁止特技 (可选):", style="Muted.TLabel").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Entry(frm, textvariable=skill_var).grid(row=1, column=1, sticky="ew", padx=(6, 6), pady=4)

        def _pick_s() -> None:
            sdlg = SkillPickerDialog(dlg_win, "选择禁止特技", self.session.skill_picker_entries(), self.p)
            dlg_win.wait_window(sdlg)
            if sdlg.result:
                skill_var.set(sdlg.result)
                d = self.session.describe_skill(sdlg.result)
                skill_desc_lbl.configure(text=f"{d['name']}：{d['summary']}" if d else self.session.skill_name(sdlg.result))

        ttk.Button(frm, text="选择…", style="Small.TButton", command=_pick_s).grid(row=1, column=2, pady=4)
        skill_desc_lbl.grid(row=2, column=1, columnspan=2, sticky="w", padx=(6, 0), pady=(0, 6))

        res_box: dict[str, str] = {}

        def _ok() -> None:
            j_raw = job_var.get().split(" — ", 1)[0].strip()
            s_raw = skill_var.get().split(" — ", 1)[0].strip()
            if j_raw or s_raw:
                res_box["job"] = j_raw
                res_box["skill"] = s_raw
            dlg_win.destroy()

        bbar = ttk.Frame(frm, style="Card.TFrame")
        bbar.grid(row=3, column=0, columnspan=3, sticky="e", pady=(8, 0))
        ttk.Button(bbar, text="取消", command=dlg_win.destroy).pack(side="right")
        ttk.Button(bbar, text="添加限制", style="Accent.TButton", command=_ok).pack(side="right", padx=(0, 8))
        self.wait_window(dlg_win)

        if not res_box:
            return
        outcome = guard_ui.guarded_edit(self, self._cur_pid, lambda trial: trial.add_costume_restriction(self._cur_pid, job_id=res_box.get('job', ''), skill_id=res_box.get('skill', '')))
        if outcome is None:
            return False
        self._populate_person_form(self._cur_pid)
        self._update_dirty_lbl()
        self._notify_data_changed()

    def _remove_costume_rule(self) -> None:
        if not self.session or not self._cur_pid:
            return
        sel = self.costume_tree.selection()
        if not sel:
            return
        outcome = guard_ui.guarded_edit(self, self._cur_pid, lambda trial: trial.remove_costume_restriction(int(sel[0])))
        if outcome is None:
            return False
        self._populate_person_form(self._cur_pid)
        self._update_dirty_lbl()
        self._notify_data_changed()

    def _edit_raw_field(self) -> None:
        if not self.session or not self._cur_pid:
            return
        sel = self.raw_tree.selection()
        if not sel:
            return
        fname = sel[0]
        row = self.session.find_person_row(self._cur_pid)
        if row is None:
            return
        cur_val = row.values.get(fname)
        init = ", ".join(str(x) for x in cur_val) if isinstance(cur_val, list) else str(cur_val)
        new_val = simpledialog.askstring("编辑原生字段", f"{fname}:", initialvalue=init, parent=self)
        if new_val is None:
            return
        try:
            outcome = guard_ui.guarded_edit(self, self._cur_pid, lambda trial: trial.update_person_row(self._cur_pid, {fname: new_val}))
            if outcome is None:
                return False
            self._populate_person_form(self._cur_pid)
            self._refresh_person_list(keep_pid=self._cur_pid)
            self._update_dirty_lbl()
            self._notify_data_changed()
        except Exception as exc:
            messagebox.showerror("字段赋值失败", str(exc), parent=self)
