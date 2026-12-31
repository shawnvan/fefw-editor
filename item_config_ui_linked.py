"""item_config_ui_linked.py - Linked Legion/Skill/crest-resonance editor tab UI mixin."""
from __future__ import annotations

import tkinter as tk
from tkinter import messagebox, ttk

import gamedata_bin as gb
import item_config as ic
import mod_ref_ui as guard_ui
from mod_ui_theme import ScrollablePanel, SectionCard, build_fonts, style_text_widget
from mod_ui_widgets import SkillPickerDialog, parse_code_combo as _parse_code_combo


class ItemLinkedTabUiMixin:
    """Cross-table linked entities tab (Legion.bin, Skill.bin arts, crest gates, recoil)."""

    def has_linked_legion_item(self, lid: str) -> bool:
        if not self.session or not lid:
            return False
        target_iid = lid if lid.startswith("IID_G0_Legion_") else f"IID_G0_Legion_{lid}"
        return any(r.key == target_iid for r in self.session.items_table().rows)

    def select_legion_by_id(self, lid: str) -> bool:
        if not self.session or not lid:
            return False
        target_iid = lid if lid.startswith("IID_G0_Legion_") else f"IID_G0_Legion_{lid}"
        if not self.select_item_by_id(target_iid):
            return False
        try:
            self.i_nb.select(self._linked_tab_frame)
        except Exception:
            pass
        return True

    def _build_item_linked_tab(self) -> None:
        tab = ttk.Frame(self.i_nb, style="TFrame")
        self._linked_tab_frame = tab
        self.i_nb.add(tab, text="关联与共鸣 (军团/战技/纹章)")

        scroll = ScrollablePanel(tab, style="TFrame", padding=8, palette=self.p)
        scroll.pack(fill="both", expand=True)
        body = scroll.body

        self._linked_banner = ttk.Label(
            body,
            text="展示并直接编辑跨文件关联数据：军团契约(Legion.bin)、专属战技与纹章共鸣条件(Skill.bin)、抽奖池与招募角色。",
            style="Muted.TLabel", wraplength=480, justify="left",
        )
        self._linked_banner.pack(anchor="w", pady=(0, 8))

        # Embedded Skill.bin & Crest-Gate editor
        self._crest_edit_box = ttk.Frame(body, style="Section.TFrame", padding=(12, 10))
        self._crest_hdr_lbl = ttk.Label(self._crest_edit_box, text="专属战技与纹章共鸣设置 (Skill.bin)", style="SectionTitle.TLabel")
        self._crest_hdr_lbl.pack(anchor="w", pady=(0, 4))

        self._crest_summary_lbl = ttk.Label(self._crest_edit_box, text="", style="Muted.TLabel", wraplength=480, justify="left")
        self._crest_summary_lbl.pack(anchor="w", pady=(0, 8))

        for k in ("物攻", "魔攻", "命中", "必殺", "耐久消費", "内射程", "外射程", "引数１", "必要スキル"):
            self._art_vars[k] = tk.StringVar()

        ag1 = ttk.Frame(self._crest_edit_box, style="Card.TFrame")
        ag1.pack(fill="x", pady=(0, 6))
        for idx, (lbl, key) in enumerate([
            ("物攻:", "物攻"), ("魔攻:", "魔攻"), ("命中:", "命中"),
            ("必杀:", "必殺"), ("耐久消耗:", "耐久消費"), ("内射程:", "内射程"), ("外射程:", "外射程"),
        ]):
            r, c = divmod(idx, 4)
            ttk.Label(ag1, text=lbl, style="Muted.TLabel").grid(row=r, column=c * 2, sticky="w", pady=3)
            ttk.Entry(ag1, textvariable=self._art_vars[key], width=8).grid(
                row=r, column=c * 2 + 1, sticky="we", padx=(4, 12), pady=3
            )
        for col_i in (1, 3, 5, 7):
            ag1.columnconfigure(col_i, weight=1)

        ag2 = ttk.Frame(self._crest_edit_box, style="Card.TFrame")
        ag2.pack(fill="x", pady=(0, 8))
        crest_opts = ["0 - 无纹章限制"] + [f"{cid} - {nm}" for cid, (_sid, nm) in sorted(ic.CREST_CONDITION_MAP.items())]
        ttk.Label(ag2, text="战技纹章条件:", style="Muted.TLabel", width=15).grid(row=0, column=0, sticky="w", pady=3)
        ttk.Combobox(ag2, textvariable=self._art_vars["引数１"], values=crest_opts, width=22).grid(
            row=0, column=1, sticky="we", padx=4, pady=3
        )
        ttk.Label(ag2, text="武器门控 (必要スキル):", style="Muted.TLabel", width=18).grid(row=1, column=0, sticky="w", pady=3)
        ttk.Entry(ag2, textvariable=self._art_vars["必要スキル"], width=22).grid(row=1, column=1, sticky="we", padx=4, pady=3)
        ag2.columnconfigure(1, weight=1)

        ag_btns1 = ttk.Frame(self._crest_edit_box, style="Card.TFrame")
        ag_btns1.pack(fill="x", pady=(2, 4))
        ttk.Button(
            ag_btns1, text="应用战技与纹章修改 (Skill.bin)", style="Accent.TButton",
            command=self._apply_art_edit,
        ).pack(side="left")
        ttk.Button(
            ag_btns1, text="解除战技纹章限制", command=self._unlock_art_crest,
        ).pack(side="left", padx=(8, 0))
        self._btn_open_art_in_skill = ttk.Button(
            ag_btns1, text="在 Skill.bin 编辑器中打开", command=self._open_art_in_skill_editor,
        )
        if self._on_open_skill is not None:
            self._btn_open_art_in_skill.pack(side="right")

        ag_btns2 = ttk.Frame(self._crest_edit_box, style="Card.TFrame")
        ag_btns2.pack(fill="x", pady=(2, 2))
        self._btn_toggle_creator = ttk.Button(
            ag_btns2, text="切换天帝剑无纹章1~2射程", command=self._toggle_creator_range,
        )
        self._btn_toggle_creator.pack(side="left")
        self._btn_toggle_recoil = ttk.Button(
            ag_btns2, text="移除/恢复无纹章反噬(-10HP)", command=self._toggle_recoil,
        )
        self._btn_toggle_recoil.pack(side="left", padx=(8, 0))

        # Embedded Legion.bin editor
        self._legion_edit_box = ttk.Frame(body, style="Section.TFrame", padding=(12, 10))
        self._legion_hdr_lbl = ttk.Label(self._legion_edit_box, text="关联军团编辑 (Legion.bin)", style="SectionTitle.TLabel")
        self._legion_hdr_lbl.pack(anchor="w", pady=(0, 6))

        lg1 = ttk.Frame(self._legion_edit_box, style="Card.TFrame")
        lg1.pack(fill="x", pady=(0, 6))
        for k in (
            "レベル", "人数", "指揮", "値段", "価値", "褒賞", "在庫", "レア",
            "計略", "装備", "追加スキル",
            "HP", "力", "魔力", "技", "速さ", "幸運", "守備", "魔防", "魅力", "視界", "移動",
        ):
            self._legion_vars[k] = tk.StringVar()

        top_specs = [
            ("人数:", "人数", 0, 0), ("指挥等级:", "指揮", 0, 2), ("初始LV:", "レベル", 0, 4), ("军团售价:", "値段", 0, 6),
            ("价值:", "価値", 1, 0), ("褒赏:", "褒賞", 1, 2), ("库存:", "在庫", 1, 4), ("稀有度:", "レア", 1, 6),
        ]
        for lbl, key, r, c in top_specs:
            ttk.Label(lg1, text=lbl, style="Muted.TLabel").grid(row=r, column=c, sticky="w", pady=3)
            ttk.Entry(lg1, textvariable=self._legion_vars[key], width=8).grid(
                row=r, column=c + 1, sticky="we", padx=(4, 10), pady=3
            )
        for col_i in (1, 3, 5, 7):
            lg1.columnconfigure(col_i, weight=1)

        lg2 = ttk.Frame(self._legion_edit_box, style="Card.TFrame")
        lg2.pack(fill="x", pady=(0, 6))
        ttk.Label(lg2, text="计略:", style="Muted.TLabel", width=12).grid(row=0, column=0, sticky="w", pady=3)
        ttk.Entry(lg2, textvariable=self._legion_vars["計略"], width=30).grid(row=0, column=1, sticky="we", padx=4, pady=3)
        ttk.Button(lg2, text="选特技…", style="Small.TButton", command=self._pick_legion_gambit).grid(row=0, column=2, padx=4, pady=3)
        ttk.Label(lg2, text="配备武器:", style="Muted.TLabel", width=12).grid(row=1, column=0, sticky="w", pady=3)
        ttk.Entry(lg2, textvariable=self._legion_vars["装備"]).grid(row=1, column=1, columnspan=2, sticky="we", padx=4, pady=3)
        ttk.Label(lg2, text="追加特技:", style="Muted.TLabel", width=12).grid(row=2, column=0, sticky="w", pady=3)
        ttk.Entry(lg2, textvariable=self._legion_vars["追加スキル"]).grid(row=2, column=1, columnspan=2, sticky="we", padx=4, pady=3)
        lg2.columnconfigure(1, weight=1)

        lg3 = ttk.Frame(self._legion_edit_box, style="Card.TFrame")
        lg3.pack(fill="x", pady=(0, 6))
        stat_keys = [
            ("HP", "HP"), ("力", "力量"), ("魔力", "魔力"), ("技", "技巧"),
            ("速さ", "速度"), ("幸運", "幸运"), ("守備", "物防"), ("魔防", "魔防"),
            ("魅力", "魅力"), ("視界", "视界"), ("移動", "移动"),
        ]
        for idx, (sk, slbl) in enumerate(stat_keys):
            r, c = divmod(idx, 4)
            ttk.Label(lg3, text=f"{slbl}:", style="Muted.TLabel").grid(row=r, column=c * 2, sticky="w", pady=3)
            ttk.Entry(lg3, textvariable=self._legion_vars[sk], width=6).grid(
                row=r, column=c * 2 + 1, sticky="we", padx=(3, 8), pady=3
            )
        for col_i in (1, 3, 5, 7):
            lg3.columnconfigure(col_i, weight=1)

        ttk.Button(
            self._legion_edit_box, text="应用关联军团修改 (Legion.bin)", style="Accent.TButton",
            command=self._apply_legion_edit,
        ).pack(anchor="w", pady=(4, 2))

        self._linked_text_card = SectionCard(body, "跨表关联详情", subtitle="特技 / 角色 / 抽奖池解析")
        self._linked_text_card.pack(fill="both", expand=True)
        lt_in = self._linked_text_card.content
        lt_in.columnconfigure(0, weight=1)
        lt_in.rowconfigure(0, weight=1)
        fonts = build_fonts()
        self.linked_text = tk.Text(lt_in, height=14, width=20, wrap="word")
        style_text_widget(self.linked_text, self.p, fonts.body)
        sb = ttk.Scrollbar(lt_in, orient="vertical", command=self.linked_text.yview)
        self.linked_text.configure(yscrollcommand=sb.set)
        self.linked_text.grid(row=0, column=0, sticky="nsew")
        sb.grid(row=0, column=1, sticky="ns")

    def _populate_linked_entity_tab(
        self,
        row: gb.Row,
        *,
        preserve_art_draft: bool = False,
        preserve_legion_draft: bool = False,
    ) -> None:
        if not self.session:
            return
        keep_art_sid = self._cur_art_sid if (preserve_art_draft and self._has_art_draft()) else None
        keep_art_vals = {k: v.get() for k, v in self._art_vars.items()} if keep_art_sid else None
        keep_art_snap = self._art_form_snapshot if keep_art_sid else None
        keep_leg_lid = self._cur_legion_lid if (preserve_legion_draft and self._has_legion_draft()) else None
        keep_leg_vals = {k: v.get() for k, v in self._legion_vars.items()} if keep_leg_lid else None
        keep_leg_snap = self._legion_form_snapshot if keep_leg_lid else None
        info = self.session.linked_entity_info(row)
        crest_info = self.session.crest_weapon_analysis(row)
        self._legion_edit_box.pack_forget()
        self._crest_edit_box.pack_forget()
        self._cur_legion_lid = None
        self._cur_art_sid = None

        lines: list[str] = []
        if crest_info.get("has_resonance"):
            art_row = crest_info.get("art_row")
            art_desc = crest_info.get("art_desc")
            self._cur_art_sid = crest_info.get("art_sid") or None
            if art_row is not None and art_desc is not None:
                self._crest_hdr_lbl.configure(
                    text=f"专属战技与纹章共鸣: {art_desc['name']} ({self._cur_art_sid})"
                )
                for k in ("物攻", "魔攻", "命中", "必殺", "耐久消費", "内射程", "外射程"):
                    self._art_vars[k].set(str(art_row.values.get(k, 0)))
                a1 = int(art_row.values.get("引数１", 0) or 0)
                if a1 == 0:
                    self._art_vars["引数１"].set("0 - 无纹章限制")
                elif a1 in ic.CREST_CONDITION_MAP:
                    self._art_vars["引数１"].set(f"{a1} - {ic.CREST_CONDITION_MAP[a1][1]}")
                else:
                    self._art_vars["引数１"].set(str(a1))
                req_flat = [s for grp in (art_row.values.get("必要スキル", []) or []) for s in grp if s]
                self._art_vars["必要スキル"].set(", ".join(req_flat))
            else:
                self._crest_hdr_lbl.configure(text=f"武器纹章/共鸣效果 ({row.key})")
                for k in self._art_vars:
                    self._art_vars[k].set("")

            summary_bits = []
            if crest_info["gates"]:
                summary_bits.append("武器门控标记: " + ", ".join(crest_info["gates"]))
            if art_desc and art_desc.get("crest_info"):
                summary_bits.append(f"战技纹章要求: {art_desc['crest_info'][1]} ({art_desc['crest_info'][0]})")
            elif self._cur_art_sid:
                summary_bits.append("战技纹章要求: 无限制")
            if crest_info["creator_range_row"] is not None:
                ca1 = int(crest_info["creator_range_row"].values.get("引数１", 0) or 0)
                c_txt = "已解锁(无纹章也可1～2格)" if ca1 == 0 else f"需条件码 {ca1}(无对应纹章仅1格)"
                summary_bits.append(f"天帝剑动态射程(+1): {c_txt}")
                self._btn_toggle_creator.pack(side="left", padx=(8, 0))
            else:
                self._btn_toggle_creator.pack_forget()
            summary_bits.append("无纹章遗产反噬(-10HP): " + ("已启用" if crest_info["has_recoil"] else "未启用"))
            self._crest_summary_lbl.configure(text=" | ".join(summary_bits))
            self._crest_edit_box.pack(fill="x", pady=(0, 10), before=self._linked_text_card)

            lines.append("【纹章共鸣与门控机制说明】")
            if crest_info["gates"]:
                lines.append(f"  1. 武器在 Item.bin 挂载门控标记: {', '.join(crest_info['gates'])}")
            if art_desc:
                lines.append(f"  2. 专属战技 {art_desc['name']} ({art_desc['sid']}) -> {art_desc['summary']}")
            if crest_info["crest_sources"]:
                lines.append("  3. 可授予对应纹章的道具: " + "；".join(crest_info["crest_sources"][:8]))
            if crest_info["sacred_effects"]:
                for se in crest_info["sacred_effects"]:
                    sd = self.session.describe_skill(se)
                    if sd:
                        lines.append(f"  • 神圣武器效果 {se} -> {sd['summary']}")
            lines.append("")
        leg = info.get("legion")
        if leg is not None:
            lrow: gb.Row = leg["row"]
            self._cur_legion_lid = leg["lid"]
            self._legion_hdr_lbl.configure(text=f"关联军团 (Legion.bin): {leg['name']} ({leg['lid']})")
            for k, var in self._legion_vars.items():
                v = lrow.values.get(k, "")
                var.set(", ".join(str(x) for x in v) if isinstance(v, list) else str(v))
            self._legion_edit_box.pack(fill="x", pady=(0, 10), before=self._linked_text_card)
            if leg["help"]:
                lines.append(f"【Legion.bin 军团说明】\n{leg['help']}\n")
            g = leg.get("gambit")
            if g:
                b_str = ", ".join(f"{k}{'+' if v > 0 else ''}{v}" for k, v in g["bonuses"].items()) or "无"
                lines.append(
                    f"【军团计略 (Skill.bin)】 {g['name']} ({g['sid']})\n"
                    f"  次数: {g['uses']} | 范围: {g['range_id']} | 数值: {b_str}\n"
                    f"  说明: {g['help']}\n"
                )
            for es in leg.get("extra_skills", []):
                b_str = ", ".join(f"{k}{'+' if v > 0 else ''}{v}" for k, v in es["bonuses"].items()) or "无显式补正"
                lines.append(f"【追加军团特技】 {es['name'] or es['sid']} ({es['sid']}) -> {b_str}")

        per = info.get("person")
        if per is not None:
            s_str = ", ".join(f"{k}:{v}" for k, v in per["stats"].items())
            lines.append(
                f"【关联角色 (Person.bin)】 {per['name']} ({per['pid']})\n"
                f"  默认兵种: {per['job']}\n"
                f"  基础属性: {s_str}\n"
                f"  强制特技: {', '.join(per['skills'])}\n"
            )

        if info.get("skills"):
            lines.append("【关联特技 / 战技 / 魔法详情 (Skill.bin)】")
            for sk in info["skills"]:
                b_str = ", ".join(f"{k}{'+' if v > 0 else ''}{v}" for k, v in sk["bonuses"].items())
                rng = f"{sk['range'][0]}~{sk['range'][1]}" if any(sk["range"]) else (sk["range_id"] or "—")
                lines.append(
                    f"  [{sk['source_field']}] {sk['name']} ({sk['sid']})\n"
                    f"    耐久消耗={sk['cost']} | 次数={sk['uses']} | 范围={rng}"
                    + (f" | 补正: {b_str}" if b_str else "")
                    + (f"\n    说明: {sk['help']}" if sk["help"] else "")
                )

        if info.get("lottery"):
            lgrp_lbl = self.session.lottery_group_label(info.get("lottery_group", ""))
            lines.append(f"\n【关联抽奖池 ({lgrp_lbl})】")
            for ent in info["lottery"]:
                cond = f" [{', '.join(ent['cond'])}]" if ent["cond"] else ""
                lines.append(f"  - {ent['name']} ({ent['iid']}) | 比重={ent['weight']} ({ent['pct']:.1f}%){cond}")

        self.linked_text.delete("1.0", "end")
        self.linked_text.insert(
            "1.0",
            "\n".join(lines) if lines else "当前道具为标准条目，无跨表关联的军团/特技/抽奖/角色实体。",
        )
        if keep_art_sid and self._cur_art_sid == keep_art_sid and keep_art_vals is not None:
            for k, val in keep_art_vals.items():
                if k in self._art_vars:
                    self._art_vars[k].set(val)
            self._art_form_snapshot = keep_art_snap
        else:
            self._art_form_snapshot = self._snapshot_art_form() if self._cur_art_sid else None
        if keep_leg_lid and self._cur_legion_lid == keep_leg_lid and keep_leg_vals is not None:
            for k, val in keep_leg_vals.items():
                if k in self._legion_vars:
                    self._legion_vars[k].set(val)
            self._legion_form_snapshot = keep_leg_snap
        else:
            self._legion_form_snapshot = self._snapshot_legion_form() if self._cur_legion_lid else None

    def _pick_legion_gambit(self) -> None:
        if not self.session:
            return
        dlg = SkillPickerDialog(
            self,
            "选择军团计略 (SID_*)",
            self.session.all_skills,
            self.p,
            initial_value=self._legion_vars["計略"].get().strip(),
        )
        self.wait_window(dlg)
        if dlg.result is not None:
            self._legion_vars["計略"].set(dlg.result)

    def _apply_legion_edit(self) -> bool:
        if not self.session or not self._cur_legion_lid:
            return False
        try:
            updates = {k: var.get() for k, var in self._legion_vars.items()}
            outcome = guard_ui.guarded_edit(self, self._cur_legion_lid, lambda trial: trial.update_legion_row(self._cur_legion_lid, updates))
            if outcome is None:
                return False
        except Exception as exc:
            messagebox.showerror("保存军团修改失败", str(exc))
            return False
        if self._cur_item_idx is not None:
            self._populate_linked_entity_tab(
                self.session.items_table().rows[self._cur_item_idx],
                preserve_art_draft=True,
            )
        self._update_dirty_lbl()
        self._set_status(f"已更新关联军团 {self._cur_legion_lid} (Legion.bin)")
        self._notify_data_changed()
        return True

    def _apply_art_edit(self) -> bool:
        if not self.session or not self._cur_art_sid:
            messagebox.showinfo("提示", "当前道具没有可编辑的专属战技 (使用スキル)。")
            return False
        try:
            a1 = _parse_code_combo(self._art_vars["引数１"].get())
            updates = {
                "物攻": self._art_vars["物攻"].get(),
                "魔攻": self._art_vars["魔攻"].get(),
                "命中": self._art_vars["命中"].get(),
                "必殺": self._art_vars["必殺"].get(),
                "耐久消費": self._art_vars["耐久消費"].get(),
                "内射程": self._art_vars["内射程"].get(),
                "外射程": self._art_vars["外射程"].get(),
                "引数１": a1,
                "比較": 1 if a1 > 0 else 0,
                "必要スキル": self._art_vars["必要スキル"].get(),
            }
            outcome = guard_ui.guarded_edit(self, self._cur_art_sid, lambda trial: trial.update_skill_row(self._cur_art_sid, updates))
            if outcome is None:
                return False
        except Exception as exc:
            messagebox.showerror("保存战技修改失败", str(exc))
            return False
        if self._cur_item_idx is not None:
            row = self.session.items_table().rows[self._cur_item_idx]
            self._refresh_item_skill_and_ref_labels()
            self._populate_linked_entity_tab(row, preserve_legion_draft=True)
        self._update_dirty_lbl()
        self._set_status(f"已更新专属战技 {self._cur_art_sid} (Skill.bin)")
        self._notify_data_changed()
        return True

    def _open_art_in_skill_editor(self) -> None:
        if self._on_open_skill and self._cur_art_sid:
            self._on_open_skill(self._cur_art_sid)

    def _open_skill_sid_from_field(self, field_name: str) -> None:
        sid = self._var(field_name).get().strip()
        if self._on_open_skill and sid:
            self._on_open_skill(sid)

    def _unlock_art_crest(self) -> None:
        if not self.session or not self._cur_art_sid:
            return
        outcome = guard_ui.guarded_edit(self, self._cur_art_sid, lambda trial: trial.update_skill_row(self._cur_art_sid, {'引数１': 0, '比較': 0}))
        if outcome is None:
            return False
        if "引数１" in self._art_vars:
            new_a1 = "0 - 无纹章限制"
            self._art_vars["引数１"].set(new_a1)
            self._patch_art_snapshot_field("引数１", new_a1)
        if self._cur_item_idx is not None:
            row = self.session.items_table().rows[self._cur_item_idx]
            self._refresh_item_skill_and_ref_labels()
            self._populate_linked_entity_tab(row, preserve_art_draft=True, preserve_legion_draft=True)
        self._update_dirty_lbl()
        self._set_status(f"已解除 {self._cur_art_sid} 的纹章限制")

    def _toggle_creator_range(self) -> None:
        if not self.session:
            return
        cr = self.session.find_editable_skill_row("SID_G0_TH_WeaponEffect_CreatorRange")
        if cr is None:
            return
        currently_locked = int(cr.values.get("引数１", 0) or 0) != 0
        outcome = guard_ui.guarded_edit(self, cr.key, lambda trial: trial.set_creator_range_unlocked(currently_locked))
        if outcome is None:
            return False
        if self._cur_item_idx is not None:
            row = self.session.items_table().rows[self._cur_item_idx]
            self._refresh_item_skill_and_ref_labels()
            self._populate_linked_entity_tab(row, preserve_art_draft=True, preserve_legion_draft=True)
        self._update_dirty_lbl()
        self._set_status("已" + ("解锁" if currently_locked else "恢复") + "天帝剑无纹章 1～2 格射程")

    def _toggle_recoil(self) -> None:
        if not self.session or self._cur_item_idx is None:
            return
        recoil_sid = "SID_G0_TH_WeaponEffect_RelicRecoil"
        row = self.session.items_table().rows[self._cur_item_idx]
        pre_eq = [str(x) for x in (row.values.get("装備スキル", []) or [])]
        has_recoil = recoil_sid in pre_eq
        enable_recoil = not has_recoil
        outcome = guard_ui.guarded_edit(self, row.key, lambda trial: trial.set_item_recoil_enabled(self._cur_item_idx, enable_recoil))
        if outcome is None:
            return False
        row = self.session.items_table().rows[self._cur_item_idx]

        def _toggle_skill_token(tokens: list[str], sid: str, enable: bool) -> list[str]:
            if enable:
                return tokens if sid in tokens else [*tokens, sid]
            return [s for s in tokens if s != sid]

        form_eq = [s.strip() for s in self._var("装備スキル").get().replace("，", ",").split(",") if s.strip()]
        new_form_eq = ", ".join(_toggle_skill_token(form_eq, recoil_sid, enable_recoil))
        self._var("装備スキル").set(new_form_eq)
        if self._item_form_snapshot is not None:
            snap_raw = dict(self._item_form_snapshot[0]).get("装備スキル", "")
            snap_eq = [s.strip() for s in snap_raw.replace("，", ",").split(",") if s.strip()]
            new_snap_eq = ", ".join(_toggle_skill_token(snap_eq, recoil_sid, enable_recoil))
            self._patch_item_snapshot_field("装備スキル", new_snap_eq)

        self._refresh_item_skill_and_ref_labels()
        self._populate_linked_entity_tab(row, preserve_art_draft=True, preserve_legion_draft=True)
        self._refresh_item_list(keep_iid=f"I:{self._cur_item_idx}")
        self._update_dirty_lbl()
        self._set_status("已" + ("移除" if has_recoil else "恢复") + "无纹章遗产反噬 (-10HP)")
        self._notify_data_changed()
