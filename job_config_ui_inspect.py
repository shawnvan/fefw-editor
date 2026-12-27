"""job_config_ui_inspect.py - Mixin for Appearance (外观与资源), Raw Fields (全部字段与引用), and cross jumps."""
from __future__ import annotations

import json
import tkinter as tk
from tkinter import messagebox, simpledialog, ttk
from typing import Any

import game_assets as ga
import job_config as jc
from job_config_ui_dialogs import _fmt_short
import mod_ref_index as mri
import mod_ref_ui as guard_ui
from mod_ui_theme import ScrolledTreeview, SectionCard
from mod_ui_widgets import draw_icon_backdrop, render_icon_preview


class JobInspectUiMixin:
    """Appearance preview, header icon, raw 134-field inspector, and global reference jump handlers."""

    def _build_appearance_tab(self, parent: ttk.Frame) -> None:
        # Card 1: Icon preview + synced アイコン名 / アセットフラグ + resource completeness summary
        c1 = SectionCard(
            parent,
            title="图标预览与资源标记（与「基础信息」实时同步）",
            subtitle="修改图标名称或资源标记后需点击顶部「应用当前修改」写入会话；可点「刷新匹配预览」提前查看匹配结果",
        )
        c1.pack(fill="x", pady=(0, 8))
        b1 = c1.content

        top_row = ttk.Frame(b1, style="Card.TFrame")
        top_row.pack(fill="x", pady=(0, 6))

        icon_box = ttk.Frame(top_row, style="Card.TFrame")
        icon_box.pack(side="left", anchor="n", padx=(0, 12))
        self._app_icon_canvas = tk.Canvas(
            icon_box, width=72, height=72, highlightthickness=1, highlightbackground=self.p.get("border", "#3a4252")
        )
        self._app_icon_canvas.pack()
        draw_icon_backdrop(self._app_icon_canvas, self.p, 72, 72)

        form = ttk.Frame(top_row, style="Card.TFrame")
        form.pack(side="left", fill="x", expand=True)
        form.columnconfigure(1, weight=1)
        form.columnconfigure(3, weight=1)

        ttk.Label(form, text="图标名称 (アイコン名):", style="Muted.TLabel").grid(row=0, column=0, sticky="w", pady=3)
        ttk.Entry(form, textvariable=self._basic_vars["アイコン名"], width=18).grid(
            row=0, column=1, sticky="ew", padx=(6, 10), pady=3
        )
        ttk.Label(form, text="资源标记 (アセットフラグ):", style="Muted.TLabel").grid(row=0, column=2, sticky="w", pady=3)
        ttk.Entry(form, textvariable=self._basic_vars["アセットフラグ"], width=20).grid(
            row=0, column=3, sticky="ew", padx=(6, 0), pady=3
        )

        self._app_icon_meta_lbl = ttk.Label(form, text="游戏内图标: 等待加载", style="Muted.TLabel", wraplength=600, justify="left")
        self._app_icon_meta_lbl.grid(row=1, column=0, columnspan=4, sticky="w", pady=(4, 4))

        btn_row = ttk.Frame(form, style="Card.TFrame")
        btn_row.grid(row=2, column=0, columnspan=4, sticky="w", pady=(2, 0))
        ttk.Button(
            btn_row,
            text="从其他兵种复制外观引用…",
            style="Small.TButton",
            command=lambda: self._copy_from_other_job(("appearance",)),
        ).pack(side="left", padx=(0, 6))
        ttk.Button(
            btn_row,
            text="刷新匹配预览",
            style="Small.TButton",
            command=lambda: self._refresh_appearance_tab_if_active(force=True, use_live_draft=True),
        ).pack(side="left", padx=(0, 6))
        ttk.Button(
            btn_row,
            text="指定 RomFS…",
            style="Small.TButton",
            command=self._pick_romfs_dir,
        ).pack(side="left")

        self._app_summary_lbl = ttk.Label(b1, text="", style="SectionTitle.TLabel", wraplength=740, justify="left")
        self._app_summary_lbl.pack(anchor="w", pady=(2, 2))
        self._app_warn_lbl = ttk.Label(b1, text="", style="Muted.TLabel", wraplength=740, justify="left")
        self._app_warn_lbl.pack(anchor="w")

        # Card 2: AssetTable.bin matched rules
        c2 = SectionCard(parent, title="AssetTable.bin 模型与外观匹配规则（只读）")
        c2.pack(fill="x", pady=(0, 8))
        awrap = ScrolledTreeview(
            c2.content,
            columns=("cond", "body", "horse", "anim", "extra"),
            show="tree headings",
            selectmode="browse",
        )
        awrap.pack(fill="x")
        self.app_asset_tree = awrap.tree
        self.app_asset_tree.configure(height=7)
        self.app_asset_tree.heading("#0", text="匹配依据", anchor="w")
        self.app_asset_tree.heading("cond", text="触发条件", anchor="w")
        self.app_asset_tree.heading("body", text="体モデル / 体格", anchor="w")
        self.app_asset_tree.heading("horse", text="坐骑 / 马装", anchor="w")
        self.app_asset_tree.heading("anim", text="动画标记 (アニメ)", anchor="w")
        self.app_asset_tree.heading("extra", text="头 / 发 / 武器 / 饰品摘要", anchor="w")
        self.app_asset_tree.column("#0", width=95, minwidth=70, stretch=False)
        self.app_asset_tree.column("cond", width=185, minwidth=120)
        self.app_asset_tree.column("body", width=120, minwidth=90)
        self.app_asset_tree.column("horse", width=110, minwidth=80)
        self.app_asset_tree.column("anim", width=145, minwidth=100)
        self.app_asset_tree.column("extra", width=210, minwidth=120)

        # Card 3: AnimSet.bin battle animation sets
        c3 = SectionCard(parent, title="AnimSet.bin 战斗动作关联（AnimSet(バトル用)，只读）")
        c3.pack(fill="x", pady=(0, 8))
        anwrap = ScrolledTreeview(
            c3.content,
            columns=("via", "slots", "pfx", "sample"),
            show="tree headings",
            selectmode="browse",
        )
        anwrap.pack(fill="x")
        self.app_anim_tree = anwrap.tree
        self.app_anim_tree.configure(height=6)
        self.app_anim_tree.heading("#0", text="动作集名称 (兵種名)", anchor="w")
        self.app_anim_tree.heading("via", text="关联方式", anchor="w")
        self.app_anim_tree.heading("slots", text="动作槽", anchor="center")
        self.app_anim_tree.heading("pfx", text="AB 前缀", anchor="w")
        self.app_anim_tree.heading("sample", text="代表动作片段", anchor="w")
        self.app_anim_tree.column("#0", width=175, minwidth=120)
        self.app_anim_tree.column("via", width=130, minwidth=95)
        self.app_anim_tree.column("slots", width=60, minwidth=50, stretch=False)
        self.app_anim_tree.column("pfx", width=120, minwidth=85)
        self.app_anim_tree.column("sample", width=260, minwidth=140)

        # Card 4: Costume.bin costume restrictions
        c4 = SectionCard(parent, title="Costume.bin 服装限制关联（衣装制限，只读）")
        c4.pack(fill="x")
        cwrap = ScrolledTreeview(
            c4.content,
            columns=("char", "skill", "cond"),
            show="tree headings",
            selectmode="browse",
        )
        cwrap.pack(fill="x")
        self.app_costume_tree = cwrap.tree
        self.app_costume_tree.configure(height=4)
        self.app_costume_tree.heading("#0", text="关联方式", anchor="w")
        self.app_costume_tree.heading("char", text="受限角色", anchor="w")
        self.app_costume_tree.heading("skill", text="关联技能", anchor="w")
        self.app_costume_tree.heading("cond", text="生效条件", anchor="w")
        self.app_costume_tree.column("#0", width=135, minwidth=95)
        self.app_costume_tree.column("char", width=180, minwidth=120)
        self.app_costume_tree.column("skill", width=180, minwidth=120)
        self.app_costume_tree.column("cond", width=160, minwidth=100)

    def _build_raw_tab(self, parent: ttk.Frame) -> None:
        paned = ttk.PanedWindow(parent, orient="vertical")
        paned.pack(fill="both", expand=True, padx=6, pady=6)

        # Upper: all 134 fields
        up = ttk.Frame(paned, style="Card.TFrame", padding=6)
        paned.add(up, weight=3)
        bar = ttk.Frame(up, style="Card.TFrame")
        bar.pack(fill="x", pady=(0, 4))
        ttk.Label(bar, text="全部 134 字段:", style="SectionTitle.TLabel").pack(side="left")
        ttk.Entry(bar, textvariable=self._raw_search, width=22).pack(side="left", padx=(8, 6))
        self._raw_search.trace_add("write", lambda *_a: self._schedule_raw_search_refresh())
        ttk.Checkbutton(bar, text="仅显示修改字段", variable=self._raw_only_changed, command=self._refresh_raw_tree).pack(side="left", padx=(0, 8))
        ttk.Button(bar, text="编辑选中字段…", style="Small.TButton", command=self._edit_selected_raw_field).pack(side="left", padx=(0, 4))
        ttk.Button(bar, text="单字段恢复原版", style="Small.TButton", command=self._restore_selected_raw_field).pack(side="left")

        rwrap = ScrolledTreeview(up, columns=("zh", "ftype", "van", "mod", "cur"), show="tree headings", selectmode="browse")
        rwrap.pack(fill="both", expand=True)
        self.raw_tree = rwrap.tree
        self.raw_tree.heading("#0", text="原始键名", anchor="w")
        self.raw_tree.heading("zh", text="中文说明", anchor="w")
        self.raw_tree.heading("ftype", text="类型", anchor="w")
        self.raw_tree.heading("van", text="原版值", anchor="w")
        self.raw_tree.heading("mod", text="Mod值", anchor="w")
        self.raw_tree.heading("cur", text="当前值", anchor="w")
        self.raw_tree.column("#0", width=120)
        self.raw_tree.column("zh", width=170)
        self.raw_tree.column("ftype", width=65, stretch=False)
        self.raw_tree.column("van", width=110)
        self.raw_tree.column("mod", width=110)
        self.raw_tree.column("cur", width=110)
        self.raw_tree.bind("<Double-1>", lambda _e: self._edit_selected_raw_field())

        # Lower: reverse references
        lo = ttk.Frame(paned, style="Card.TFrame", padding=6)
        paned.add(lo, weight=2)
        lbar = ttk.Frame(lo, style="Card.TFrame")
        lbar.pack(fill="x", pady=(0, 4))
        ttk.Label(lbar, text="反向引用查询（双击可跳转兵种/角色/只读表）", style="SectionTitle.TLabel").pack(side="left")
        ttk.Button(lbar, text="刷新引用", style="Small.TButton", command=self._refresh_refs_tree).pack(side="right")
        if self._on_open_global_ref is not None:
            ttk.Button(lbar, text="在全局引用中打开", style="Small.TButton", command=self._on_click_global_ref).pack(
                side="right", padx=(0, 6)
            )

        ref_wrap = ScrolledTreeview(lo, columns=("table", "key", "field", "detail"), show="tree headings", selectmode="browse")
        ref_wrap.pack(fill="both", expand=True)
        self.refs_tree = ref_wrap.tree
        self.refs_tree.heading("#0", text="文件", anchor="w")
        self.refs_tree.heading("table", text="数据表", anchor="w")
        self.refs_tree.heading("key", text="记录键", anchor="w")
        self.refs_tree.heading("field", text="字段", anchor="w")
        self.refs_tree.heading("detail", text="详情", anchor="w")
        self.refs_tree.column("#0", width=110)
        self.refs_tree.column("table", width=110)
        self.refs_tree.column("key", width=130)
        self.refs_tree.column("field", width=95)
        self.refs_tree.column("detail", width=220)
        self.refs_tree.bind("<Double-1>", lambda _e: self._jump_selected_ref())
        self._refs_cache: list[dict[str, str]] = []

    def _is_raw_tab_active(self) -> bool:
        try:
            return int(self.tabs.index("current")) == int(self.tabs.index(self._tab_raw))
        except Exception:
            return False

    def _is_appearance_tab_active(self) -> bool:
        try:
            return int(self.tabs.index("current")) == int(self.tabs.index(self._tab_appearance_panel))
        except Exception:
            return False

    def _is_skills_tab_active(self) -> bool:
        try:
            return int(self.tabs.index("current")) == int(self.tabs.index(self._tab_skills))
        except Exception:
            return False

    def _job_icon_params(self, jid: str) -> tuple[int, tuple[int, int, int]]:
        if not self.session:
            return 0, (82, 160, 255)
        row = self.session.find_job_row(jid)
        sex = int(row.values.get("性別", 0) or 0) if row is not None else 0
        st = self.session.job_status(jid)
        tint = (230, 92, 92) if st.category == "enemy" else (82, 160, 255)
        return sex, tint

    def _refresh_header_icon(self, jid: str, icon_name: str) -> None:
        sex, tint = self._job_icon_params(jid)
        img = self.asset_resolver.load_job_icon(jid, icon_name=icon_name, sex=sex, tint_rgb=tint)
        if img is not None and img.pil_image is not None:
            photo = ga.pil_to_tk_photo(img.pil_image, 32, 32, fit_square=True)
            self._header_icon_photo = photo
            self.icon_slot_lbl.configure(
                image=photo,
                compound="left",
                text=f" {icon_name or img.note}",
            )
        else:
            self._header_icon_photo = None
            self.icon_slot_lbl.configure(
                image="",
                compound="none",
                text=f"[图标预留位 · {icon_name or '无'}]",
            )

    def _refresh_appearance_tab_if_active(
        self,
        *,
        force: bool = False,
        use_live_draft: bool = False,
    ) -> None:
        if not self.session or not self._cur_jid:
            return
        if not self._is_appearance_tab_active():
            self._appearance_tab_loaded_key = None
            return
        jid = self._cur_jid
        row = self.session.find_job_row(jid)
        if row is None:
            return
        applied_icon = str(row.values.get("アイコン名", "") or "").strip()
        applied_aid = str(row.values.get("アセットフラグ", "") or "").strip()
        eff_icon = self._basic_vars["アイコン名"].get().strip() if use_live_draft else applied_icon
        eff_aid = self._basic_vars["アセットフラグ"].get().strip() if use_live_draft else applied_aid
        key = (
            jid,
            self.session._session_rev,
            self.session._edit_seq,
            self.session._person_companion_rev(),
            self.session._item_skill_companion_rev(),
            eff_icon,
            eff_aid,
        )
        if not force and self._appearance_tab_loaded_key == key:
            return
        self._populate_appearance_tab(
            jid,
            icon_name_override=eff_icon,
            asset_flag_override=eff_aid,
            is_draft_preview=bool(use_live_draft and (eff_icon != applied_icon or eff_aid != applied_aid)),
        )
        self._appearance_tab_loaded_key = key

    def _refresh_raw_tab_if_active(self, *, force: bool = False) -> None:
        if not self.session or not self._cur_jid:
            return
        if not self._is_raw_tab_active():
            self._raw_tab_loaded_key = None
            return
        key = (
            self._cur_jid,
            self.session._session_rev,
            self.session._edit_seq,
            self.session._person_companion_rev(),
            self.session._item_skill_companion_rev(),
        )
        if not force and self._raw_tab_loaded_key == key:
            return
        self._refresh_raw_tree()
        self._refresh_refs_tree(char_links=self._last_char_links)
        self._raw_tab_loaded_key = key

    def _populate_appearance_tab(
        self,
        jid: str,
        *,
        icon_name_override: str | None = None,
        asset_flag_override: str | None = None,
        is_draft_preview: bool = False,
    ) -> None:
        if not self.session:
            return
        info = self.session.job_appearance_summary(
            jid,
            icon_name_override=icon_name_override,
            asset_flag_override=asset_flag_override,
        )
        icon_name = info["icon_name"]
        sex, tint = self._job_icon_params(jid)
        job_arc = self.asset_resolver.detect_job_icon_arc()
        res = self.asset_resolver.load_job_icon(jid, icon_name=icon_name, sex=sex, arc_rel=job_arc, tint_rgb=tint)
        self._job_icon_photo = render_icon_preview(
            self._app_icon_canvas,
            self._app_icon_meta_lbl,
            self.p,
            res,
            arc_available=bool(job_arc),
            arc_filename=job_arc or "兵种图标图集",
            explicit_name=icon_name,
            row_key=jid,
            canvas_size=72,
            icon_size=64,
        )
        if res is None and not job_arc and ga.can_decode_bntx():
            if self.asset_resolver.romfs_root:
                self._app_icon_meta_lbl.configure(
                    text=(
                        f"游戏内图标: 已指定 RomFS ({self.asset_resolver.romfs_root.name})，"
                        "但在 Layout/Textures/*.arc.zst 中未发现匹配兵种图标贴图（也可在 icons/jobs/ 放同名 PNG）"
                    ),
                    foreground=self.p.get("muted", "#9099aa"),
                )
            else:
                self._app_icon_meta_lbl.configure(
                    text=(
                        "游戏内图标: 当前目录/主 Mod 仅含道具与技能图标，不含兵种图标图集；"
                        "请点下方「指定 RomFS…」选择完整游戏 romfs 目录（或在 icons/jobs/ 放同名 PNG）"
                    ),
                    foreground=self.p.get("muted", "#9099aa"),
                )

        draft_tag = "  [草稿预览 · 尚未应用]" if is_draft_preview else ""
        partner_txt = ""
        if info["partner"]:
            p_jid, p_nm = info["partner"]
            partner_txt = f" · 骑乘/下马对应: {p_nm} ({p_jid})"
        self._app_summary_lbl.configure(text=info["summary_line"] + partner_txt + draft_tag)

        diag_warnings = list(info["warnings"])
        if job_arc:
            if res is None and icon_name:
                diag_warnings.append(f"图标「{icon_name}」在 {job_arc} 中未命中")
            elif res is not None and res.match_mode == "explicit_fallback":
                diag_warnings.append(f"图标「{res.missing_explicit}」未命中，已回退显示 {res.note}")

        if diag_warnings:
            self._app_warn_lbl.configure(
                text="提示: " + "；".join(diag_warnings),
                foreground=self.p.get("modified", "#e0a958"),
            )
        else:
            extra_ai = (
                f" · 命中アセット情報: {', '.join(info['asset_info_hits'][:4])}"
                if info["asset_info_hits"]
                else ""
            )
            self._app_warn_lbl.configure(
                text=(
                    f"已找到相关资源规则（AssetTable: JID {info['jid_rule_count']} 条 / "
                    f"资源标记 {info['aid_rule_count']} 条）{extra_ai}"
                ),
                foreground=self.p.get("muted", "#9099aa"),
            )

        self.app_asset_tree.delete(*self.app_asset_tree.get_children())
        for i, r in enumerate(info["asset_rules"]):
            body_txt = r["body_model"] + (f" (体格{r['physique']})" if r["physique"] else "")
            horse_txt = r["horse_model"]
            if r["horse_equip"]:
                horse_txt = f"{horse_txt} [{r['horse_equip']}]" if horse_txt else r["horse_equip"]
            self.app_asset_tree.insert(
                "",
                "end",
                iid=f"at_{i}",
                text=r["match_via"],
                values=(
                    r["cond_summary"],
                    body_txt or "—",
                    horse_txt or "—",
                    ", ".join(r["anims"]) or "—",
                    r["extra_summary"] or "—",
                ),
            )

        self.app_anim_tree.delete(*self.app_anim_tree.get_children())
        for i, r in enumerate(info["anim_sets"]):
            self.app_anim_tree.insert(
                "",
                "end",
                iid=f"an_{i}",
                text=r["name"],
                values=(
                    r["match_via"],
                    str(r["slots"]),
                    ", ".join(r["ab_prefixes"][:3]) or "—",
                    r["sample_motions"],
                ),
            )

        self.app_costume_tree.delete(*self.app_costume_tree.get_children())
        for i, r in enumerate(info["costume_rules"]):
            self.app_costume_tree.insert(
                "",
                "end",
                iid=f"cs_{i}",
                text=r["match_via"],
                values=(r["person_label"], r["skill_label"], r["cond_text"]),
            )

    def _schedule_raw_search_refresh(self) -> None:
        if not self.session:
            return
        if self._raw_search_after_id is not None:
            try:
                self.after_cancel(self._raw_search_after_id)
            except Exception:
                pass
        self._raw_search_after_id = self.after(80, self._run_scheduled_raw_search_refresh)

    def _run_scheduled_raw_search_refresh(self) -> None:
        self._raw_search_after_id = None
        self._refresh_raw_tree()

    def _refresh_raw_tree(self) -> None:
        self.raw_tree.delete(*self.raw_tree.get_children())
        if not self.session or not self._cur_jid:
            return
        q = self._raw_search.get().strip().lower()
        only_ch = self._raw_only_changed.get()
        for item in self.session.field_comparison(self._cur_jid):
            if only_ch and not (item["changed_from_van"] or item["changed_from_mod"]):
                continue
            u = item["unique_name"]
            zh = item["zh_label"]
            if q and q not in f"{u} {item['orig_name']} {zh} {item['cur_val']}".lower():
                continue
            tags = []
            if item["changed_from_van"] or item["changed_from_mod"]:
                tags.append("changed")
            elif item["inferred"]:
                tags.append("inferred")
            self.raw_tree.insert(
                "", "end", iid=u, text=u,
                values=(zh, item["ftype"], _fmt_short(item["van_val"]), _fmt_short(item["mod_val"]), _fmt_short(item["cur_val"])),
                tags=tuple(tags),
            )

    def _edit_selected_raw_field(self) -> None:
        if not self.session or not self._cur_jid:
            return
        sel = self.raw_tree.selection()
        if not sel:
            return
        uname = sel[0]
        if not self._guard_overlapping_draft([uname], f"编辑原始字段 {uname}"):
            return
        fdef = self.session.field_def(uname)
        row = self.session.find_job_row(self._cur_jid)
        assert row is not None
        cur_val = row.values.get(uname)
        init_txt = json.dumps(cur_val, ensure_ascii=False) if isinstance(cur_val, list) else str(cur_val)
        raw = simpledialog.askstring(
            "编辑原始字段",
            f"字段: {uname} ({jc.FIELD_LABELS_ZH.get(uname, uname)})\n类型: {fdef.ftype}\n（数组请使用 JSON 格式如 [\"A\"] 或 [[\"A\",\"B\"]]）",
            initialvalue=init_txt,
            parent=self,
        )
        if raw is None:
            return
        try:
            parsed: Any = raw
            if fdef.ftype.endswith("[]") or fdef.ftype.endswith("[,]"):
                parsed = json.loads(raw) if raw.strip() else []
            outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.update_job_fields(self._cur_jid, {uname: parsed}))
            if outcome is None:
                return False
            self._sync_fields_to_widgets([uname])
        except Exception as exc:
            messagebox.showerror("字段编辑失败", str(exc), parent=self)

    def _restore_selected_raw_field(self) -> None:
        sel = self.raw_tree.selection()
        if sel:
            self._restore_single_field(sel[0])

    def _refresh_refs_tree(self, *, char_links: dict[str, list[tuple[str, str]]] | None = None) -> None:
        self.refs_tree.delete(*self.refs_tree.get_children())
        self._refs_cache = []
        if not self.session or not self._cur_jid:
            return
        self._refs_cache = self.session.find_job_references(self._cur_jid, char_links=char_links)
        for idx, hit in enumerate(self._refs_cache):
            self.refs_tree.insert(
                "", "end", iid=f"REF:{idx}",
                text=hit["file"],
                values=(hit["table"], hit["key"], hit["field"], hit["detail"]),
            )

    def _on_click_global_ref(self) -> None:
        if self._on_open_global_ref is None:
            return
        if not self._cur_jid:
            messagebox.showinfo("提示", "请先选中一个兵种后再查询全局引用。", parent=self)
            return
        self._on_open_global_ref(self._cur_jid)

    def _jump_selected_ref(self) -> None:
        sel = self.refs_tree.selection()
        if not sel:
            return
        idx = int(sel[0].split(":")[1])
        if not (0 <= idx < len(self._refs_cache)):
            return
        hit = self._refs_cache[idx]
        tmode = hit.get("target_mode", "")
        if tmode == "job_edit":
            self.select_job_by_id(hit["key"])
        elif tmode == "person_edit":
            if hit["file"] == "Growth.bin" and hit["table"] == "成長リスト" and self._on_jump_ref is not None:
                self._on_jump_ref(mri.RefJumpTarget(
                    mode="person_edit",
                    subview="growth",
                    entity_id=hit["key"],
                    file_rel=hit["file"],
                    table=hit["table"],
                    group=hit["key"],
                    row_key=hit["key"],
                    field=hit.get("field", ""),
                ))
            elif self._on_open_person is not None and hit["key"].startswith("PID_"):
                self._on_open_person(hit["key"])
        elif tmode == "browse" and self._on_jump_ref is not None:
            self._on_jump_ref(mri.RefJumpTarget(
                mode="browse",
                subview="",
                entity_id="",
                file_rel=hit["file"],
                table=hit["table"],
                group="",
                row_key=hit["key"],
                field=hit.get("field", ""),
            ))
