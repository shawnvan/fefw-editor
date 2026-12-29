"""person_config_ui_preview.py - Identity/appearance tab, visual preview, and Spine import mixin."""
from __future__ import annotations

from pathlib import Path
import tkinter as tk
from tkinter import colorchooser, filedialog, messagebox, ttk

import game_assets as ga
import merge_adapters as ma
from mod_ui_theme import ScrollablePanel, SectionCard
import person_config as pc


class PersonPreviewUiMixin:
    """Identity/appearance tab builder, portrait/Spine/model preview, color swatches, and Spine import."""

    def _build_identity_asset_tab(self) -> None:
        sp = ScrollablePanel(self.nb)
        self.nb.add(sp, text="身份与外观 (路线B)")
        f = sp.body

        # Visual Preview Card (Face.arc / Spine 2D / Model Prototype Thumbnails)
        c0 = SectionCard(f, "游戏内素材预览 (半身像 / Spine 2D 立绘 / 模型原型)")
        c0.pack(fill="x", pady=(0, 8))
        b0 = c0.content

        src_bar = ttk.Frame(b0, style="Card.TFrame")
        src_bar.pack(fill="x", pady=(0, 6))
        self._asset_src_lbl = ttk.Label(src_bar, text="素材源: 准备中…", style="Muted.TLabel")
        self._asset_src_lbl.pack(side="left")
        self._clear_romfs_btn = ttk.Button(
            src_bar, text="清除 RomFS", style="Small.TButton", command=self._clear_romfs_dir
        )
        self._clear_romfs_btn.pack(side="right", padx=(6, 0))
        ttk.Button(
            src_bar, text="指定游戏 RomFS…", style="Small.TButton", command=self._pick_romfs_dir
        ).pack(side="right")

        pv_row = ttk.Frame(b0, style="Card.TFrame")
        pv_row.pack(fill="x")
        pv_row.columnconfigure(2, weight=1)

        # Col 0: Static Portrait (Face*.arc.zst / Bundled Fallback)
        col_face = ttk.Frame(pv_row, style="Card.TFrame")
        col_face.grid(row=0, column=0, sticky="nw", padx=(0, 12))
        ttk.Label(col_face, text="半身像 / 表情差分 (Face.arc)", style="Muted.TLabel").pack(anchor="w", pady=(0, 3))
        self._face_canvas = tk.Canvas(
            col_face,
            width=184,
            height=184,
            bg=self.p["canvas_bg"],
            highlightthickness=1,
            highlightbackground=self.p["border"],
            bd=0,
        )
        self._face_canvas.pack()
        expr_bar = ttk.Frame(col_face, style="Card.TFrame")
        expr_bar.pack(fill="x", pady=(4, 2))
        for stem, label in ga.FACE_EXPRESSION_ARCS:
            btn = ttk.Button(
                expr_bar,
                text=label,
                style="Small.TButton",
                command=lambda s=stem: self._select_face_expr(s),
            )
            btn.pack(side="left", padx=(0, 3))
            self._expr_buttons[stem] = btn
        self._face_meta_lbl = ttk.Label(col_face, text="未选择角色", style="Muted.TLabel", wraplength=192)
        self._face_meta_lbl.pack(anchor="w")

        # Col 1: Route B Spine 2D Portrait (UI/Face/<prefix>/<prefix>.bntx.zst)
        col_spine = ttk.Frame(pv_row, style="Card.TFrame")
        col_spine.grid(row=0, column=1, sticky="nw", padx=(0, 12))
        ttk.Label(col_spine, text="路线 B 2D Spine 立绘 (UI/Face)", style="Muted.TLabel").pack(anchor="w", pady=(0, 3))
        self._spine_canvas = tk.Canvas(
            col_spine,
            width=196,
            height=184,
            bg=self.p["canvas_bg"],
            highlightthickness=1,
            highlightbackground=self.p["border"],
            bd=0,
        )
        self._spine_canvas.pack()
        sp_ctl = ttk.Frame(col_spine, style="Card.TFrame")
        sp_ctl.pack(fill="x", pady=(4, 2))
        ttk.Checkbutton(
            sp_ctl,
            text="显示 Eye/Face 锚点",
            variable=self._show_anchors_var,
            command=self._render_spine_preview,
        ).pack(side="left")
        ttk.Button(sp_ctl, text="导入…", style="Small.TButton", command=self._import_spine_dir).pack(side="right")
        self._spine_meta_lbl = ttk.Label(col_spine, text="未选择角色", style="Muted.TLabel", wraplength=204)
        self._spine_meta_lbl.pack(anchor="w")

        # Col 2: Body / Head / Hair Prototype Thumbnails + Anchor Coordinates
        col_proto = ttk.Frame(pv_row, style="Card.TFrame")
        col_proto.grid(row=0, column=2, sticky="nsew")
        ttk.Label(col_proto, text="体 / 头 / 发 模型原型参考", style="Muted.TLabel").pack(anchor="w", pady=(0, 4))
        for ak, role_lbl in (("体モデル", "体模"), ("頭モデル", "头模"), ("髪モデル", "发模")):
            row_f = ttk.Frame(col_proto, style="Card.TFrame")
            row_f.pack(fill="x", pady=3)
            img_lbl = tk.Label(
                row_f,
                text=role_lbl,
                width=5,
                height=2,
                bg=self.p["raised"],
                fg=self.p["muted"],
                relief="flat",
            )
            img_lbl.pack(side="left", padx=(0, 8))
            txt_f = ttk.Frame(row_f, style="Card.TFrame")
            txt_f.pack(side="left", fill="x", expand=True)
            code_lbl = ttk.Label(txt_f, text=f"{role_lbl}: -", style="Card.TLabel")
            code_lbl.pack(anchor="w")
            own_lbl = ttk.Label(txt_f, text="原型角色: -", style="Muted.TLabel")
            own_lbl.pack(anchor="w")
            self._proto_widgets[ak] = (img_lbl, code_lbl, own_lbl)
        self._anchor_info_lbl = ttk.Label(col_proto, text="", style="Muted.TLabel", wraplength=260, justify="left")
        self._anchor_info_lbl.pack(anchor="w", pady=(6, 0))

        c1 = SectionCard(f, "基础身份与支援槽位")
        c1.pack(fill="x", pady=(0, 8))
        b1 = c1.content
        b1.columnconfigure(1, weight=1)
        b1.columnconfigure(3, weight=1)

        self._name_zh_var = tk.StringVar()
        self._hash_info_lbl = ttk.Label(b1, text="", style="Muted.TLabel")

        ttk.Label(b1, text="中文名称:", style="Muted.TLabel").grid(row=0, column=0, sticky="w", pady=3)
        ttk.Entry(b1, textvariable=self._name_zh_var).grid(row=0, column=1, sticky="ew", padx=(6, 12), pady=3)
        ttk.Label(b1, text="短标识符 (識別子):", style="Muted.TLabel").grid(row=0, column=2, sticky="w", pady=3)
        ttk.Entry(b1, textvariable=self._pvar("識別子")).grid(row=0, column=3, sticky="ew", padx=(6, 0), pady=3)

        ttk.Label(b1, text="性别 (0无/1男/2女):", style="Muted.TLabel").grid(row=1, column=0, sticky="w", pady=3)
        ttk.Entry(b1, textvariable=self._pvar("性別"), width=10).grid(row=1, column=1, sticky="w", padx=(6, 12), pady=3)
        ttk.Label(b1, text="初始兵种 (兵種):", style="Muted.TLabel").grid(row=1, column=2, sticky="w", pady=3)
        job_frm = ttk.Frame(b1, style="Card.TFrame")
        job_frm.grid(row=1, column=3, sticky="ew", padx=(6, 0), pady=3)
        self._job_combo = ttk.Combobox(job_frm, textvariable=self._pvar("兵種"))
        self._job_combo.pack(side="left", fill="x", expand=True)
        ttk.Button(job_frm, text="选…", style="Small.TButton", command=self._pick_start_job).pack(side="left", padx=(6, 0))

        ttk.Label(b1, text="通し番号 (0=无支援):", style="Muted.TLabel").grid(row=2, column=0, sticky="w", pady=3)
        ser_frm = ttk.Frame(b1, style="Card.TFrame")
        ser_frm.grid(row=2, column=1, sticky="ew", padx=(6, 12), pady=3)
        ttk.Entry(ser_frm, textvariable=self._pvar("通し番号"), width=8).pack(side="left")
        ttk.Button(ser_frm, text="分配空位", style="Small.TButton", command=self._assign_free_serial).pack(side="left", padx=(6, 0))
        ttk.Label(b1, text="支援关系 (支援関係):", style="Muted.TLabel").grid(row=2, column=2, sticky="w", pady=3)
        ttk.Entry(b1, textvariable=self._pvar("支援関係")).grid(row=2, column=3, sticky="ew", padx=(6, 0), pady=3)

        ttk.Label(b1, text="成长表 (成長リスト):", style="Muted.TLabel").grid(row=3, column=0, sticky="w", pady=3)
        glid_frm = ttk.Frame(b1, style="Card.TFrame")
        glid_frm.grid(row=3, column=1, sticky="ew", padx=(6, 12), pady=3)
        self._glid_combo = ttk.Combobox(glid_frm, textvariable=self._pvar("成長リスト"))
        self._glid_combo.pack(side="left", fill="x", expand=True)
        ttk.Button(glid_frm, text="编辑成长表 →", style="Small.TButton", command=self._jump_to_growth_tab).pack(side="left", padx=(6, 0))
        ttk.Label(b1, text="名册 (プロフィール):", style="Muted.TLabel").grid(row=3, column=2, sticky="w", pady=3)
        ttk.Entry(b1, textvariable=self._pvar("プロフィール")).grid(row=3, column=3, sticky="ew", padx=(6, 0), pady=3)

        ttk.Label(b1, text="所属 (BID_*):", style="Muted.TLabel").grid(row=4, column=0, sticky="w", pady=3)
        ttk.Entry(b1, textvariable=self._pvar("所属")).grid(row=4, column=1, sticky="ew", padx=(6, 12), pady=3)
        ttk.Label(b1, text="外观标记 (アセットフラグ):", style="Muted.TLabel").grid(row=4, column=2, sticky="w", pady=3)
        ttk.Entry(b1, textvariable=self._pvar("アセットフラグ")).grid(row=4, column=3, sticky="ew", padx=(6, 0), pady=3)

        self._identity_hint_lbl = ttk.Label(b1, text="", style="Muted.TLabel", wraplength=680, justify="left")
        self._identity_hint_lbl.grid(row=5, column=0, columnspan=4, sticky="w", pady=(4, 0))
        self._hash_info_lbl.grid(row=6, column=0, columnspan=4, sticky="w", pady=(2, 0))
        for fld in ("兵種", "所属", "成長リスト", "性別"):
            self._pvar(fld).trace_add("write", lambda *_a: self._refresh_identity_hints())

        # Appearance & Spine Portrait Card
        c2 = SectionCard(f, "外观基底与路线 B 2D 立绘 (AssetTable / 容姿情報 / Spine)")
        c2.pack(fill="x", pady=(0, 8))
        b2 = c2.content
        b2.columnconfigure(1, weight=1)
        b2.columnconfigure(3, weight=1)

        self._body_combo = ttk.Combobox(b2, textvariable=self._avar("体モデル"))
        self._head_combo = ttk.Combobox(b2, textvariable=self._avar("頭モデル"))
        self._hair_combo = ttk.Combobox(b2, textvariable=self._avar("髪モデル"))
        self._voice_combo = ttk.Combobox(b2, textvariable=self._avar("ボイス"))
        self._face_combo = ttk.Combobox(b2, textvariable=self._avar("フェイス"))

        grid_items = [
            ("体模型 (体モデル):", self._body_combo, "头模型 (頭モデル):", self._head_combo),
            ("发模型 (髪モデル):", self._hair_combo, "语音前缀 (ボイス):", self._voice_combo),
            ("2D 立绘 (フェイス):", self._face_combo, "表情动画:", ttk.Entry(b2, textvariable=self._avar("表情アニメ"))),
        ]
        for r_i, (l1, w1, l2, w2) in enumerate(grid_items):
            ttk.Label(b2, text=l1, style="Muted.TLabel").grid(row=r_i, column=0, sticky="w", pady=3)
            w1.grid(row=r_i, column=1, sticky="ew", padx=(6, 12), pady=3)
            ttk.Label(b2, text=l2, style="Muted.TLabel").grid(row=r_i, column=2, sticky="w", pady=3)
            w2.grid(row=r_i, column=3, sticky="ew", padx=(6, 0), pady=3)

        ttk.Label(b2, text="全身缩放:", style="Muted.TLabel").grid(row=3, column=0, sticky="w", pady=3)
        ttk.Entry(b2, textvariable=self._avar("全身")).grid(row=3, column=1, sticky="ew", padx=(6, 12), pady=3)
        ttk.Label(b2, text="头缩放:", style="Muted.TLabel").grid(row=3, column=2, sticky="w", pady=3)
        ttk.Entry(b2, textvariable=self._avar("頭")).grid(row=3, column=3, sticky="ew", padx=(6, 0), pady=3)

        color_rows = [
            ("肤色 (ABGR):", "肌カラー", "发色 (ABGR):", "髪カラー"),
            ("瞳色 (ABGR):", "目基本色", "掩码0 (ABGR):", "マスク０"),
            ("掩码1 (ABGR):", "マスク１", "掩码2 (ABGR):", "マスク２"),
        ]
        for idx, (l1, k1, l2, k2) in enumerate(color_rows, start=4):
            ttk.Label(b2, text=l1, style="Muted.TLabel").grid(row=idx, column=0, sticky="w", pady=3)
            self._make_color_picker_widget(b2, k1).grid(row=idx, column=1, sticky="ew", padx=(6, 12), pady=3)
            ttk.Label(b2, text=l2, style="Muted.TLabel").grid(row=idx, column=2, sticky="w", pady=3)
            self._make_color_picker_widget(b2, k2).grid(row=idx, column=3, sticky="ew", padx=(6, 0), pady=3)

        self._asset_hint_lbl = ttk.Label(b2, text="", style="Muted.TLabel", wraplength=680, justify="left")
        self._asset_hint_lbl.grid(row=7, column=0, columnspan=4, sticky="w", pady=(6, 0))
        for ak in ("体モデル", "頭モデル", "髪モデル", "ボイス", "フェイス"):
            self._avar(ak).trace_add("write", lambda *_a, _k=ak: self._on_asset_field_changed(_k))

        sp_row = ttk.Frame(b2, style="Card.TFrame")
        sp_row.grid(row=8, column=0, columnspan=4, sticky="ew", pady=(6, 0))
        self._spine_status_lbl = ttk.Label(sp_row, text="Spine 立绘: 未配置独立目录", style="Muted.TLabel")
        self._spine_status_lbl.pack(side="left")
        ttk.Button(sp_row, text="导入 Spine 立绘目录…", style="Small.TButton", command=self._import_spine_dir).pack(side="right")

    def _refresh_identity_hints(self) -> None:
        if not self.session or not hasattr(self, "_identity_hint_lbl"):
            return
        bits: list[str] = []
        jid = self._pvar("兵種").get().split(" — ", 1)[0].strip()
        if jid:
            bits.append(f"兵种: {self.session.job_name(jid)}")
        bid = self._pvar("所属").get().split(" — ", 1)[0].strip()
        if bid:
            bits.append(f"所属: {self.session.clan_name(bid)}")
        glid = self._pvar("成長リスト").get().strip()
        if glid:
            bits.append(self.session.describe_growth_list(glid))
        self._identity_hint_lbl.configure(text=" · ".join(bits))

    def _refresh_asset_hints(self) -> None:
        if not self.session or not hasattr(self, "_asset_hint_lbl"):
            return
        hints_map = getattr(self, "_model_hints", None) or self.session.model_owner_hints()
        bits: list[str] = []
        for ak, bucket, lbl in (
            ("体モデル", "body", "体"),
            ("頭モデル", "head", "头"),
            ("髪モデル", "hair", "发"),
            ("ボイス", "voice", "语音"),
            ("フェイス", "face", "立绘"),
        ):
            code = self._avar(ak).get().split(" — ", 1)[0].strip()
            if code and code in hints_map.get(bucket, {}):
                bits.append(f"{lbl}: {hints_map[bucket][code]}")
        self._asset_hint_lbl.configure(text=("参考原型角色 — " + " · ".join(bits)) if bits else "")

    def _make_color_picker_widget(self, parent: tk.Misc, key: str) -> ttk.Frame:
        wrap = ttk.Frame(parent, style="Card.TFrame")
        sw = tk.Canvas(
            wrap,
            width=28,
            height=20,
            bg=self.p["canvas_bg"],
            highlightthickness=1,
            highlightbackground=self.p["border"],
            bd=0,
            cursor="hand2",
        )
        sw.pack(side="left", padx=(0, 6))
        sw.bind("<Button-1>", lambda _e, k=key: self._pick_color_swatch(k))
        self._color_swatches[key] = sw
        var = self._avar(key)
        ttk.Entry(wrap, textvariable=var).pack(side="left", fill="x", expand=True)
        var.trace_add("write", lambda *_a, k=key: self._update_color_swatch(k))
        return wrap

    def _update_color_swatch(self, key: str) -> None:
        sw = self._color_swatches.get(key)
        if sw is None:
            return
        sw.delete("all")
        raw = self._avar(key).get().strip()
        try:
            u = pc.parse_rgba_hex(raw) if raw else 0
        except ValueError:
            sw.configure(bg=self.p["canvas_bg"], highlightbackground=self.p["danger"])
            sw.create_text(14, 10, text="?", fill=self.p["danger"], font=("Helvetica", 10, "bold"))
            return
        sw.configure(highlightbackground=self.p["border"])
        if u == 0:
            sw.configure(bg=self.p["canvas_bg"])
            sw.create_line(2, 18, 26, 2, fill=self.p["faint"], width=1)
            return
        rgb_hex = pc.abgr_u32_to_rgb_hex(u)
        sw.configure(bg=rgb_hex)

    def _refresh_all_color_swatches(self) -> None:
        for k in self._color_swatches:
            self._update_color_swatch(k)

    def _pick_color_swatch(self, key: str) -> None:
        raw = self._avar(key).get().strip()
        try:
            cur_u = pc.parse_rgba_hex(raw) if raw else 0
        except ValueError:
            cur_u = 0
        r, g, b, a = pc.abgr_u32_to_rgba(cur_u)
        init_hex = f"#{r:02X}{g:02X}{b:02X}" if cur_u else "#FFFFFF"
        rgb, hex_str = colorchooser.askcolor(color=init_hex, title=f"选择颜色 ({key})", parent=self)
        if not rgb or not hex_str:
            return
        nr, ng, nb = int(round(rgb[0])), int(round(rgb[1])), int(round(rgb[2]))
        na = a if cur_u != 0 and a > 0 else 255
        self._avar(key).set(pc.format_rgba_hex(pc.rgba_to_abgr_u32(nr, ng, nb, na)))

    def _on_asset_field_changed(self, key: str) -> None:
        self._refresh_asset_hints()
        if self._suppress_preview_trace or not self.session:
            return
        if key in ("体モデル", "頭モデル", "髪モデル"):
            self._render_model_prototypes()
        elif key == "フェイス":
            self._render_spine_preview()

    def _update_asset_source_bar(self) -> None:
        if not hasattr(self, "_asset_src_lbl"):
            return
        summary = self.asset_resolver.source_status_summary()
        self._asset_src_lbl.configure(text=f"素材源: {summary}")
        if hasattr(self, "_clear_romfs_btn"):
            state = "normal" if self.asset_resolver.romfs_root is not None else "disabled"
            self._clear_romfs_btn.configure(state=state)

    def _pick_romfs_dir(self) -> None:
        self._pick_romfs_dir_dialog("选择游戏完整 RomFS 目录（含 Layout/Textures、UI/Face 等）")

    def _clear_romfs_dir(self) -> None:
        self.set_romfs_dir(None)
        self._set_status("已清除自定义游戏 RomFS 路径")

    def _select_face_expr(self, expr_stem: str) -> None:
        self._face_expr_var.set(expr_stem)
        self._render_face_preview()

    def _draw_checkerboard(self, canvas: tk.Canvas, w: int, h: int, cell: int = 12) -> None:
        canvas.delete("all")
        is_light = self.p["bg"].lower().startswith(("#f", "#e", "#d"))
        c1 = "#eef2f8" if is_light else "#232936"
        c2 = "#ffffff" if is_light else "#2b3242"
        canvas.create_rectangle(0, 0, w, h, fill=c1, outline="")
        for y in range(0, h, cell):
            row_odd = (y // cell) & 1
            for x in range(cell if row_odd else 0, w, cell * 2):
                canvas.create_rectangle(x, y, min(w, x + cell), min(h, y + cell), fill=c2, outline="")

    def _result_to_tk(self, res: ga.AssetImageResult, max_w: int, max_h: int) -> tk.PhotoImage | None:
        if res.pil_image is not None:
            return ga.pil_to_tk_photo(res.pil_image, max_w, max_h)
        if res.png_path is not None:
            return ga.png_file_to_tk_photo(res.png_path, max_w, max_h)
        return None

    def _refresh_visual_previews(self) -> None:
        if not self.session or not self._cur_pid:
            return
        self._update_asset_source_bar()
        self._render_face_preview()
        self._render_spine_preview()
        self._render_model_prototypes()

    def _render_face_preview(self) -> None:
        if not self.session or not self._cur_pid or not hasattr(self, "_face_canvas"):
            return
        pid = self._cur_pid
        cname = self.session.person_name(pid)
        fid = self._cur_fid_key
        fb_fid = self._cur_fallback_fid

        avail = self.asset_resolver.available_face_expressions(fid, fallback_fid=fb_fid)
        avail_stems = {s for s, _lbl in avail}
        cur_expr = self._face_expr_var.get()
        if avail_stems and cur_expr not in avail_stems:
            cur_expr = avail[0][0]
            self._face_expr_var.set(cur_expr)

        for stem, btn in self._expr_buttons.items():
            enabled = stem in avail_stems
            btn.configure(
                state="normal" if enabled else "disabled",
                style="Accent.TButton" if (enabled and stem == cur_expr) else "Small.TButton",
            )

        res = self.asset_resolver.load_face_portrait(
            fid, expr=cur_expr, pid=pid, name_zh=cname, fallback_fid=fb_fid
        )
        cw, ch = 184, 184
        self._draw_checkerboard(self._face_canvas, cw, ch)
        if res is not None:
            photo = self._result_to_tk(res, cw - 8, ch - 8)
            self._face_preview_photo = photo
            if photo is not None:
                self._face_canvas.create_image(cw // 2, ch // 2, image=photo, anchor="center")
            self._face_meta_lbl.configure(
                text=f"{res.width}×{res.height} · {res.format_str}\n{res.source_label} ({res.note})"
            )
            # Also sync right-header 44x44 avatar
            hdr_photo = self._result_to_tk(res, 44, 44)
            self._header_avatar_photo = hdr_photo
            if hdr_photo is not None:
                self._header_avatar_lbl.configure(image=hdr_photo, text="", width=46, height=46)
            else:
                self._header_avatar_lbl.configure(image="", text=cname[:1] or "?", width=5, height=2)
        else:
            self._face_preview_photo = None
            self._header_avatar_photo = None
            self._header_avatar_lbl.configure(image="", text=cname[:1] or "?", width=5, height=2)
            hint = f"未找到 {fid or pid}\n半身像资源"
            if not ga.can_decode_bntx():
                hint += f"\n(缺少 {', '.join(ga.missing_decode_deps())})"
            self._face_canvas.create_text(cw // 2, ch // 2, text=hint, fill=self.p["muted"], justify="center")
            self._face_meta_lbl.configure(text=f"无可用半身像 ({fid or '-'})")

    def _render_spine_preview(self) -> None:
        if not self.session or not self._cur_pid or not hasattr(self, "_spine_canvas"):
            return
        face_id = self._avar("フェイス").get().split(" — ", 1)[0].strip()
        cw, ch = 196, 184
        self._draw_checkerboard(self._spine_canvas, cw, ch)

        # Format anchor coordinate summary
        anc_bits: list[str] = []
        for ak, short_lbl in (("EyeLevel", "视线"), ("EyeCenter", "瞳心"), ("FaceCenter", "面心")):
            ax, ay = self._cur_anchors.get(ak, (-1.0, -1.0))
            if 0.0 <= ax <= 1.0 and 0.0 <= ay <= 1.0:
                anc_bits.append(f"{short_lbl}({ax:.2f},{ay:.2f})")
        if hasattr(self, "_anchor_info_lbl"):
            self._anchor_info_lbl.configure(
                text=("容姿锚点: " + " · ".join(anc_bits)) if anc_bits else "容姿锚点: 未定义"
            )

        if not face_id or face_id == "NoFace":
            self._spine_preview_photo = None
            self._spine_canvas.create_text(cw // 2, ch // 2, text="未配置 2D 立绘\n(フェイス = NoFace)", fill=self.p["muted"], justify="center")
            self._spine_meta_lbl.configure(text="无 Spine 立绘配置")
            return

        if not ga.can_decode_bntx():
            self._spine_preview_photo = None
            deps = ", ".join(ga.missing_decode_deps())
            self._spine_canvas.create_text(
                cw // 2, ch // 2,
                text=f"需要安装解码库:\npip install {deps}",
                fill=self.p["muted"], justify="center",
            )
            self._spine_meta_lbl.configure(text=f"フェイス={face_id} (缺少 {deps})")
            return

        try:
            res = self.asset_resolver.load_spine_portrait(face_id)
        except Exception as exc:
            self._spine_preview_photo = None
            self._spine_canvas.create_text(cw // 2, ch // 2, text=f"立绘解码失败:\n{exc}", fill=self.p["danger"], justify="center", width=cw - 16)
            self._spine_meta_lbl.configure(text=f"解码失败: {face_id}")
            return

        if res is None:
            self._spine_preview_photo = None
            prefix = face_id.partition("_")[0]
            self._spine_canvas.create_text(
                cw // 2,
                ch // 2,
                text=f"未找到 UI/Face/{prefix}/\n可点击「指定游戏 RomFS」\n或「导入…」加载立绘",
                fill=self.p["muted"],
                justify="center",
            )
            self._spine_meta_lbl.configure(text=f"フェイス={face_id} · 本地无 .bntx")
            return

        photo = self._result_to_tk(res, cw - 8, ch - 8)
        self._spine_preview_photo = photo
        if photo is not None:
            dw, dh = photo.width(), photo.height()
            ox = (cw - dw) // 2
            oy = (ch - dh) // 2
            self._spine_canvas.create_image(cw // 2, ch // 2, image=photo, anchor="center")
            if self._show_anchors_var.get() and not res.is_atlas_sheet:
                anchor_styles = (
                    ("EyeLevel", "#00b4d8", "EyeL"),
                    ("EyeCenter", "#2ec4b6", "EyeC"),
                    ("FaceCenter", "#ff9f1c", "Face"),
                )
                for ak, color, tag_txt in anchor_styles:
                    ax, ay = self._cur_anchors.get(ak, (-1.0, -1.0))
                    if 0.0 <= ax <= 1.0 and 0.0 <= ay <= 1.0:
                        px = ox + ax * dw
                        py = oy + ay * dh
                        self._spine_canvas.create_line(px - 8, py, px + 8, py, fill=color, width=2)
                        self._spine_canvas.create_line(px, py - 8, px, py + 8, fill=color, width=2)
                        self._spine_canvas.create_text(
                            px + 10, py - 6, text=tag_txt, fill=color, anchor="w", font=("Helvetica", 9, "bold")
                        )
        meta_line = f"{res.width}×{res.height} · {res.format_str}"
        if res.note:
            meta_line += f"\n{res.source_label} · {res.note}"
        else:
            meta_line += f"\n{res.source_label}"
        self._spine_meta_lbl.configure(text=meta_line)

    def _render_model_prototypes(self) -> None:
        if not self.session or not self._proto_widgets:
            return
        for ak, bucket, role_lbl in (("体モデル", "body", "体模"), ("頭モデル", "head", "头模"), ("髪モデル", "hair", "发模")):
            img_lbl, code_lbl, own_lbl = self._proto_widgets[ak]
            code = self._avar(ak).get().split(" — ", 1)[0].strip()
            code_lbl.configure(text=f"{role_lbl}: {code or '未设置'}")
            owners = self._model_owner_pids.get(bucket, {}).get(code, []) if code else []
            if owners:
                names = "/".join(dict.fromkeys(pname for _p, pname, _f in owners))
                own_lbl.configure(text=f"原型: {names}")
                rep_pid, rep_name, rep_fid = owners[0]
                thumb = self.asset_resolver.load_unit_thumb_tk(
                    pid=rep_pid,
                    fid_key=rep_fid,
                    name_zh=rep_name,
                    size=40,
                    prefer_game_arc=True,
                )
                self._proto_photos[ak] = thumb
                if thumb is not None:
                    img_lbl.configure(image=thumb, text="", width=42, height=42)
                else:
                    img_lbl.configure(image="", text=rep_name[:2] or role_lbl, width=5, height=2)
            else:
                own_lbl.configure(text="原型: 无匹配角色" if code else "原型: -")
                self._proto_photos[ak] = None
                img_lbl.configure(image="", text=role_lbl, width=5, height=2)

    def _assign_free_serial(self) -> None:
        if not self.session:
            return
        slots = ma.available_serial_slots(self.session.cur_bins["person"])
        if not slots:
            messagebox.showwarning("无可用空位", "Person.通し番号 已无空闲槽位", parent=self)
            return
        self._pvar("通し番号").set(str(slots[0]))
        if self._cur_pid and not self._pvar("支援関係").get().strip():
            self._pvar("支援関係").set(f"RID_{self._cur_pid.removeprefix('PID_')}")

    def _import_spine_dir(self) -> None:
        if not self.session or not self._cur_pid:
            return
        cur_face_id = self._avar("フェイス").get().split(" — ", 1)[0].strip().partition("_")[0]
        picked = filedialog.askdirectory(
            title=f"选择 Spine 立绘目录 (含 <前缀>.skel/.atlas/.bntx/.spdb，当前: {cur_face_id or '未设置'})",
            parent=self,
        )
        if not picked:
            return
        picked_path = Path(picked)
        bundle_face_id = self.session.detect_spine_dir_face_id(picked_path)
        sharers = [p for p in self.session.find_persons_using_face_prefix(bundle_face_id) if p != self._cur_pid]
        allow_shared = False
        if sharers:
            sample_names = "、".join(f"{self.session.person_name(p)}({p})" for p in sharers[:5])
            more = f" 等共 {len(sharers)} 名角色" if len(sharers) > 5 else f"（共 {len(sharers)} 名）"
            clean_suffix = self._cur_pid.removeprefix("PID_").replace("_", "")
            suggested = f"{clean_suffix}Port"
            ok = messagebox.askyesno(
                "检测到共享 Spine 立绘前缀",
                f"所选立绘目录前缀「{bundle_face_id}」正被其他角色共享：\n{sample_names}{more}。\n\n"
                f"因 .atlas.zst 内部绑定了前缀名，直接导入将同时替换上述全部角色的立绘。\n"
                f"• 如需「仅替换当前角色」，请点「否」并使用独立前缀（如 {suggested}）导出 Spine 目录后再导入；\n"
                f"• 如确需「替换全部共享角色」，请点「是」继续。",
                default="no",
                parent=self,
            )
            if not ok:
                return
            allow_shared = True
        try:
            info = self.session.import_spine_portrait_for_person(
                self._cur_pid,
                picked_path,
                face_id=bundle_face_id,
                allow_shared_overwrite=allow_shared,
            )
            self.asset_resolver.update_staged_portraits(self.session.staged_portraits)
            asum = self.session.linked_asset_summary(self._cur_pid)
            self._cur_fallback_fid = asum["fallback_fid"]
            new_face_val = asum["face_id"] or bundle_face_id
            self._avar("フェイス").set(new_face_val)
            self._loaded_asset_fields["フェイス"] = new_face_val
            self._refresh_person_list(keep_pid=self._cur_pid)
            self._refresh_visual_previews()
            self._update_dirty_lbl()
            self._set_status(f"已校验并暂存 Spine 立绘 {bundle_face_id} (Spine {info['spine_version']})")
        except Exception as exc:
            messagebox.showerror("Spine 立绘导入失败", str(exc), parent=self)
