"""skill_config_ui_blessings.py - Blessings (加護) and read-only DLC skill browser UI mixin."""
from __future__ import annotations

import tkinter as tk
from tkinter import messagebox, ttk

import gamedata_bin as gb
import mod_ref_ui as guard_ui
from mod_ui_theme import ScrollablePanel, ScrolledTreeview, SectionCard
from mod_ui_widgets import SkillPickerDialog
import skill_config as skc


class SkillBlessingsDlcUiMixin:
    """Skill.bin 加護 table editor and DLC Skill_P0/P1 read-only reference viewer."""

    def select_blessing_by_id(self, key: str) -> bool:
        if not self.session or not key:
            return False
        bt = self.session.skill_blessing_table()
        if bt is None or not any(r.key == key for r in bt.rows):
            return False
        if self._cur_blessing_key == key:
            self._subview.set("blessings")
            self._on_subview_change()
            if self.blessing_tree.exists(key):
                self.blessing_tree.selection_set(key)
                self.blessing_tree.focus(key)
                self.blessing_tree.see(key)
            return True
        if not self._guard_blessing_switch_draft(f"切换至加护 {key}"):
            return False
        self._subview.set("blessings")
        self._on_subview_change()
        self._refresh_blessing_list()
        if self.blessing_tree.exists(key):
            self.blessing_tree.selection_set(key)
            self.blessing_tree.focus(key)
            self.blessing_tree.see(key)
            self._on_blessing_select(force=True)
            return True
        return False

    def _build_blessings_pane(self) -> None:
        left = ttk.Frame(self._blessings_pane, style="Section.TFrame", padding=10)
        self._blessings_pane.add(left, weight=2)
        ttk.Label(left, text="神像加护列表 (加護 · MIR_*)", style="SectionTitle.TLabel").pack(anchor="w", pady=(0, 8))
        bw = ScrolledTreeview(left, columns=("key", "cost", "lv1"), show="tree headings", selectmode="browse")
        bw.pack(fill="both", expand=True)
        self.blessing_tree = bw.tree
        self.blessing_tree.heading("#0", text="加护名称", anchor="w")
        self.blessing_tree.heading("key", text="内部编号", anchor="w")
        self.blessing_tree.heading("cost", text="白沙消耗(普/困/超)", anchor="w")
        self.blessing_tree.heading("lv1", text="关联特技", anchor="w")
        self.blessing_tree.column("#0", width=95, minwidth=75)
        self.blessing_tree.column("key", width=95, minwidth=75)
        self.blessing_tree.column("cost", width=105, minwidth=80, stretch=False)
        self.blessing_tree.column("lv1", width=115, minwidth=85)
        self.blessing_tree.bind("<<TreeviewSelect>>", self._on_blessing_select)

        right = ttk.Frame(self._blessings_pane, style="Section.TFrame", padding=10)
        self._blessings_pane.add(right, weight=4)
        self._bless_sash_set = False
        self._blessings_pane.bind("<Configure>", self._init_blessings_sash, add="+")
        self.b_title = ttk.Label(right, text="在左侧选择一个神像加护", style="Title.TLabel")
        self.b_title.pack(anchor="w", pady=(0, 8))

        b_scroll = ScrollablePanel(right, style="TFrame", padding=6, palette=self.p)
        b_scroll.pack(fill="both", expand=True)
        b_body = b_scroll.body

        # Card 1: 效果、消耗与持续时间总览
        c_detail = SectionCard(b_body, "加护效果、白沙消耗与持续时间", subtitle="关联 Skill.bin 特技与天刻之白沙消耗")
        c_detail.pack(fill="x", pady=(0, 10))
        self._b_detail_box = c_detail.content
        self._b_empty_lbl = ttk.Label(
            self._b_detail_box,
            text="在左侧选择一位神明后，此处将显示对应的天刻之白沙消耗、持续回合(寿命)及实际战斗/回溯效果。",
            style="Muted.TLabel", wraplength=480, justify="left",
        )
        self._b_empty_lbl.pack(anchor="w")

        # Card 2: 加護表字段编辑
        c_form = SectionCard(b_body, "基础配置与发动消耗编辑 (Skill.bin · 加護)")
        c_form.pack(fill="x", pady=(0, 6))
        f_in = c_form.content

        ttk.Label(
            f_in,
            text="说明：战斗中发动任意神明的加护（含芙托娜回溯）均消耗「天刻之白沙」，此处普通/困难/超难字段即每次发动的白沙消耗量。",
            style="Muted.TLabel", wraplength=480, justify="left",
        ).pack(anchor="w", pady=(0, 8))

        self.b_vars: dict[str, tk.StringVar] = {f: tk.StringVar() for f in skc.BLESSING_FIELD_ZH}
        bg = ttk.Frame(f_in, style="Card.TFrame")
        bg.pack(fill="x")
        for r, (fname, lbl) in enumerate(skc.BLESSING_FIELD_ZH.items()):
            ttk.Label(bg, text=f"{lbl}:", style="Muted.TLabel").grid(row=r, column=0, sticky="w", padx=(0, 8), pady=4)
            ttk.Entry(bg, textvariable=self.b_vars[fname], width=14).grid(
                row=r, column=1, sticky="we", padx=4, pady=4
            )
            if fname in ("レベル１", "レベル２", "レベル３"):
                ttk.Button(bg, text="选特技…", style="Small.TButton", command=lambda f=fname: self._pick_blessing_skill(f)).grid(
                    row=r, column=2, padx=(4, 0), pady=4
                )
        bg.columnconfigure(1, weight=1)
        ttk.Button(f_in, text="应用加护修改 (Skill.bin)", style="Accent.TButton", command=self._apply_blessing_edit).pack(
            anchor="w", pady=(12, 0)
        )

    def _init_blessings_sash(self, event: tk.Event) -> None:
        if not self._bless_sash_set and event.width > 600:
            self._bless_sash_set = True
            try:
                self._blessings_pane.sashpos(0, max(300, int(event.width * 0.34)))
            except tk.TclError:
                pass

    def _build_dlc_pane(self) -> None:
        left = ttk.Frame(self._dlc_pane, style="Section.TFrame", padding=10)
        self._dlc_pane.add(left, weight=2)
        ttk.Label(left, text="DLC 更新包特技 (Skill_P0.bin / Skill_P1.bin)", style="SectionTitle.TLabel").pack(
            anchor="w", pady=(0, 8)
        )
        dw = ScrolledTreeview(left, columns=("src", "sid"), show="tree headings", selectmode="browse")
        dw.pack(fill="both", expand=True)
        self.dlc_tree = dw.tree
        self.dlc_tree.heading("#0", text="特技名称", anchor="w")
        self.dlc_tree.heading("src", text="来源文件", anchor="w")
        self.dlc_tree.heading("sid", text="内部编号", anchor="w")
        self.dlc_tree.column("#0", width=160, minwidth=110)
        self.dlc_tree.column("src", width=105, minwidth=80, stretch=False)
        self.dlc_tree.column("sid", width=220, minwidth=140)
        self.dlc_tree.bind("<<TreeviewSelect>>", self._on_dlc_select)

        right = ttk.Frame(self._dlc_pane, style="Section.TFrame", padding=10)
        self._dlc_pane.add(right, weight=4)
        self.dlc_title = ttk.Label(right, text="选择左侧 DLC 特技以查看字段", style="Title.TLabel")
        self.dlc_title.pack(anchor="w", pady=(0, 4))
        self.dlc_summary_lbl = ttk.Label(right, text="", style="Muted.TLabel", wraplength=480, justify="left")
        self.dlc_summary_lbl.pack(anchor="w", pady=(0, 8))

        dfw = ScrolledTreeview(right, columns=("ftype", "val"), show="tree headings", selectmode="browse")
        dfw.pack(fill="both", expand=True)
        self.dlc_field_tree = dfw.tree
        self.dlc_field_tree.heading("#0", text="字段名", anchor="w")
        self.dlc_field_tree.heading("ftype", text="类型", anchor="w")
        self.dlc_field_tree.heading("val", text="数值", anchor="w")
        self.dlc_field_tree.column("#0", width=190, minwidth=120)
        self.dlc_field_tree.column("ftype", width=80, minwidth=60, stretch=False)
        self.dlc_field_tree.column("val", width=380, minwidth=180)

    def _refresh_blessing_list(self) -> None:
        self.blessing_tree.delete(*self.blessing_tree.get_children())
        if not self.session:
            return
        bt = self.session.skill_blessing_table()
        if bt is None:
            return
        for r in bt.rows:
            nm = self.session.skill_msg_text(str(r.values.get("名前", ""))) or r.key
            c_norm = r.values.get("ノーマル", 0)
            c_hard = r.values.get("ハード", 0)
            c_luna = r.values.get("ルナティック", 0)
            cost_str = "—" if r.key == "MIR_無し" else f"{c_norm} / {c_hard} / {c_luna}"
            lv1 = str(r.values.get("レベル１", "") or "")
            if r.key == "MIR_フォトナ" and not lv1:
                lv1 = "SID_フォトナ (回溯)"
            self.blessing_tree.insert("", "end", iid=r.key, text=nm, values=(r.key, cost_str, lv1))

    def _refresh_blessing_detail(self, row: gb.Row) -> None:
        for ch in self._b_detail_box.winfo_children():
            ch.destroy()
        if not self.session:
            return

        v = row.values
        if row.key == "MIR_無し":
            ttk.Label(self._b_detail_box, text="空槽位（未启用神明加护）。", style="Muted.TLabel").pack(anchor="w")
            return

        c_norm, c_hard, c_luna = v.get("ノーマル", 0), v.get("ハード", 0), v.get("ルナティック", 0)
        cost_note = f"发动消耗「天刻之白沙」：普通 {c_norm} / 困难 {c_hard} / 超难 {c_luna}"
        if row.key != "MIR_フォトナ":
            cost_note += "  （注：在伟业录解锁「加护消耗减少」因果报酬后可降低 20% 消耗）"
        ttk.Label(
            self._b_detail_box, text=cost_note, style="CardBold.TLabel", wraplength=520, justify="left"
        ).pack(anchor="w", pady=(0, 8))

        def _render_linked_skill_block(badge: str, sid: str, extra_note: str = "") -> None:
            box = ttk.Frame(self._b_detail_box, style="Section.TFrame", padding=(10, 8))
            box.pack(fill="x", pady=4)
            top_r = ttk.Frame(box, style="Card.TFrame")
            top_r.pack(fill="x")
            sr = self.session.find_editable_skill_row(sid) if (self.session and sid) else None
            desc = self.session.describe_skill(sid) if (self.session and sid) else None
            title_txt = f"{badge}  ·  {desc['name'] if desc else (sid or '未配置')}"
            if sid:
                title_txt += f" ({sid})"
            ttk.Label(top_r, text=title_txt, style="CardBold.TLabel").pack(side="left")
            if sr is not None:
                ttk.Button(
                    top_r, text="编辑该特技 →", style="Small.TButton",
                    command=lambda s=sid: self.select_skill_by_id(s),
                ).pack(side="right")

            if sr is None:
                ttk.Label(box, text="未在 Skill.bin スキル 表中找到对应特技。", style="Muted.TLabel").pack(anchor="w", pady=(4, 0))
                return

            life = int(sr.values.get("寿命", 0) or 0)
            cyc = list(sr.values.get("周期", []) or [])
            uses = int(sr.values.get("回数", 0) or 0)
            dur_parts = [f"持续时间(寿命): {life} 回合" if life > 0 else "持续时间(寿命): 0 (即时/非回合制状态)"]
            if cyc:
                dur_parts.append(f"周期: {cyc}")
            if uses:
                dur_parts.append(f"次数: {uses}")
            if extra_note:
                dur_parts.append(extra_note)
            ttk.Label(box, text=" | ".join(dur_parts), style="Muted.TLabel", wraplength=500, justify="left").pack(
                anchor="w", pady=(4, 2)
            )

            eff_txt = (desc or {}).get("summary") or self.session.skill_help_preview(sr) or "（无说明文本）"
            ttk.Label(box, text=f"效果详情: {eff_txt}", style="Card.TLabel", wraplength=500, justify="left").pack(
                anchor="w", pady=(2, 0)
            )

        if row.key == "MIR_フォトナ":
            ttk.Label(
                self._b_detail_box,
                text="芙托娜机制说明：默认即解锁的战中「回溯行动」加护，不通过神殿侍奉提升 Lv.1~Lv.3（故下方 Lv.1~3 字段为空）。"
                     "回溯逻辑由引擎内置实现，对应文本与图标定义在特技表 SID_フォトナ 中；每次回溯消耗的天刻之白沙由下方「发动消耗·普通/困难/超难(白沙)」字段控制。",
                style="Muted.TLabel", wraplength=520, justify="left",
            ).pack(anchor="w", pady=(0, 6))
            _render_linked_skill_block("回溯能力", "SID_フォトナ", "引擎内置回溯逻辑")
        else:
            for lv_lbl, s_key, exp_key in (
                ("Lv.1", "レベル１", "経験１"),
                ("Lv.2", "レベル２", "経験２"),
                ("Lv.3", "レベル３", "経験３"),
            ):
                sid = str(v.get(s_key, "") or "").strip()
                req_exp = v.get(exp_key, 0)
                if sid:
                    _render_linked_skill_block(lv_lbl, sid, f"所需侍奉经验: {req_exp}")

    def _on_blessing_select(self, _e=None, *, force: bool = False) -> None:
        sel = self.blessing_tree.selection()
        if not sel or not self.session:
            return
        if not force and sel[0] == self._cur_blessing_key:
            return
        bt = self.session.skill_blessing_table()
        if bt is None:
            return
        row = next((r for r in bt.rows if r.key == sel[0]), None)
        if row is None:
            return
        self._cur_blessing_key = row.key
        nm = self.session.skill_msg_text(str(row.values.get("名前", ""))) or row.key
        self.b_title.configure(text=f"神像加护: {nm} ({row.key})")
        for fname, var in self.b_vars.items():
            var.set(str(row.values.get(fname, "")))
        self._refresh_blessing_detail(row)
        self._blessing_form_snapshot = self._snapshot_blessing_form()

    def _pick_blessing_skill(self, field_name: str) -> None:
        if not self.session:
            return
        dlg = SkillPickerDialog(
            self,
            f"选择加护特技 -> {field_name}",
            self.session.all_skills,
            self.p,
            initial_value=self.b_vars[field_name].get().strip(),
        )
        self.wait_window(dlg)
        if dlg.result is not None:
            self.b_vars[field_name].set(dlg.result)

    def _apply_blessing_edit(self) -> bool:
        if not self.session or not self._cur_blessing_key:
            return False
        try:
            outcome = guard_ui.guarded_edit(self, self._cur_blessing_key, lambda trial: trial.update_blessing_row(self._cur_blessing_key, {k: v.get() for k, v in self.b_vars.items()}))
            if outcome is None:
                return False
        except Exception as exc:
            messagebox.showerror("保存加护失败", str(exc), parent=self)
            return False
        keep = self._cur_blessing_key
        self._blessing_form_snapshot = self._snapshot_blessing_form()
        self._refresh_blessing_list()
        if self.blessing_tree.exists(keep):
            self.blessing_tree.selection_set(keep)
            self._on_blessing_select(force=True)
        self._update_dirty_lbl()
        self._set_status(f"已更新神像加护 {self._cur_blessing_key} (Skill.bin)")
        self._notify_data_changed()
        return True

    def _refresh_dlc_list(self) -> None:
        self.dlc_tree.delete(*self.dlc_tree.get_children())
        if not self.session:
            return
        for idx, (fn, row) in enumerate(self.session.skill_dlc_rows()):
            zh = self.session.skill_name(row.key, str(row.values.get("名前", "")))
            self.dlc_tree.insert("", "end", iid=f"D:{idx}", text=zh or row.key, values=(fn, row.key))

    def _on_dlc_select(self, _e=None) -> None:
        sel = self.dlc_tree.selection()
        if not sel or not self.session:
            return
        idx = int(sel[0][2:])
        dlc_list = self.session.skill_dlc_rows()
        if not (0 <= idx < len(dlc_list)):
            return
        fn, row = dlc_list[idx]
        d = self.session.describe_skill(row.key)
        self.dlc_title.configure(text=f"[{fn}] {d['name'] if d else row.key} ({row.key})")
        self.dlc_summary_lbl.configure(text=d["summary"] if d else "")
        self.dlc_field_tree.delete(*self.dlc_field_tree.get_children())
        tbl = self.session.skill_table()
        if tbl is None:
            return
        for fdef in tbl.fields:
            uname = fdef.unique_name
            self.dlc_field_tree.insert(
                "", "end",
                text=self.session.skill_field_label(uname),
                values=(fdef.ftype, str(row.values.get(uname, ""))),
            )
