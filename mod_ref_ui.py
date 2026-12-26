"""mod_ref_ui.py - Reusable 3-pane Global Reference Query UI, floating window, and inline Treeview panel."""
from __future__ import annotations

from collections import defaultdict
from pathlib import Path
import tkinter as tk
from tkinter import ttk
from typing import Any, Callable

import game_assets as ga
import mod_ref_index as mri
from mod_ui_theme import (
    FontPack,
    ScrolledTreeview,
    SectionCard,
    SegmentedBar,
    build_fonts,
    refresh_widget_theme,
    style_text_widget,
)
from mod_ui_widgets import draw_icon_backdrop

_STAGE_AUTO_COLLAPSE_THRESHOLD = 20

_LAYER_BADGE_TEXT: dict[str, str] = {
    "memory": "[内存未保存]",
    "mod": "[Mod磁盘]",
    "vanilla": "[原版]",
}


def _load_entity_icon_tk(
    resolver: ga.GameAssetResolver | None,
    rec: mri.EntityRecord | None,
    size: int = 44,
) -> tk.PhotoImage | None:
    if resolver is None or rec is None:
        return None
    meta = rec.icon_meta_dict()
    try:
        if rec.entity_type == "IID":
            res = resolver.load_item_icon(
                rec.entity_id,
                icon_name=str(meta.get("icon_name", "")),
                kind=int(meta.get("kind", 15)),
                use=int(meta.get("use", 0)),
                category=int(meta.get("category", 0)),
                rarity=int(meta.get("rarity", 0)),
            )
            if res is not None and res.pil_image is not None:
                return ga.pil_to_tk_photo(res.pil_image, size, size, fit_square=True)
        elif rec.entity_type == "SID":
            res = resolver.load_skill_icon(
                rec.entity_id,
                disp_icon=str(meta.get("disp_icon", "")),
                state_icon=str(meta.get("state_icon", "")),
            )
            if res is not None and res.pil_image is not None:
                return ga.pil_to_tk_photo(res.pil_image, size, size, fit_square=True)
        elif rec.entity_type == "JID":
            res = resolver.load_job_icon(
                rec.entity_id,
                icon_name=str(meta.get("icon_name", "")),
                sex=int(meta.get("sex", 0)),
            )
            if res is not None and res.pil_image is not None:
                return ga.pil_to_tk_photo(res.pil_image, size, size, fit_square=True)
        elif rec.entity_type == "PID":
            res = resolver.load_face_portrait(
                str(meta.get("face", "")),
                pid=rec.entity_id,
                name_zh=rec.name_zh,
            )
            if res is not None and res.pil_image is not None:
                return ga.pil_to_tk_photo(res.pil_image, size, size, fit_square=True)
    except Exception:
        return None
    return None


def _draw_entity_icon(
    canvas: tk.Canvas,
    palette: dict[str, str],
    photo: tk.PhotoImage | None,
    fallback_text: str = "?",
    size: int = 48,
) -> None:
    try:
        if not canvas.winfo_exists():
            return
    except tk.TclError:
        return
    draw_icon_backdrop(canvas, palette, size, size)
    if photo is not None:
        canvas.create_image(size // 2, size // 2, image=photo, anchor="center")
    else:
        canvas.create_text(
            size // 2,
            size // 2,
            text=fallback_text[:4],
            fill=palette.get("muted", "#888"),
            font=("TkDefaultFont", 10, "bold"),
        )


def _direction_short(direction: str) -> str:
    return {"forward": "↗", "reverse": "↙", "shared": "⇄"}.get(direction, "•")


def _hit_layer_tag(layer: str) -> str:
    return layer if layer in ("memory", "mod", "vanilla") else "vanilla"


# ---------------------------------------------------------------------------
# Reusable 3-pane Global Reference Browser
# ---------------------------------------------------------------------------

class GlobalRefBrowserFrame(ttk.Frame):
    """3-pane global reference query view (entity list | summary + tree | hit detail)."""

    def __init__(
        self,
        master: tk.Misc,
        palette: dict[str, str],
        *,
        on_jump_target: Callable[[mri.RefJumpTarget], Any] | None = None,
        on_request_refresh: Callable[[bool], None] | None = None,
        on_popout: Callable[[dict[str, Any]], None] | None = None,
        on_batch_replace: Callable[[str], Any] | None = None,
        asset_resolver: ga.GameAssetResolver | None = None,
        status_cb: Callable[[str], None] | None = None,
    ) -> None:
        super().__init__(master, style="TFrame")
        self.p: dict[str, str] = dict(palette)
        self._on_jump_target = on_jump_target
        self._on_request_refresh = on_request_refresh
        self._on_popout = on_popout
        self._on_batch_replace = on_batch_replace
        self._asset_resolver = asset_resolver
        self._status_cb = status_cb

        self._snapshot: mri.GlobalRefSnapshot | None = None
        self._cur_entity_id: str | None = None
        self._cur_msbt_key: str | None = None
        self._cur_result: mri.EntityQueryResult | None = None
        self._cur_hit: mri.RefHit | None = None
        self._hit_by_iid: dict[str, mri.RefHit] = {}
        self._entity_icon_photo: tk.PhotoImage | None = None
        self._detail_icon_photo: tk.PhotoImage | None = None
        self._search_after_id: str | None = None
        self._tree_filter_after_id: str | None = None
        self._suppress_select = False
        self._building = False
        self._sash_set = False
        self._pending_focus_id: str | None = None

        # Filter state
        self._type_filter = tk.StringVar(value="ALL")
        self._entity_query = tk.StringVar()
        self._dir_filter = tk.StringVar(value="ALL")
        self._layer_filter = tk.StringVar(value="ALL")
        self._show_readonly_dlc = tk.BooleanVar(value=True)
        self._tree_query = tk.StringVar()

        self._build_ui()
        self.apply_theme(self.p)

        self._entity_query.trace_add("write", lambda *_a: self._schedule_entity_list())
        self._tree_query.trace_add("write", lambda *_a: self._schedule_ref_tree())
        self._show_readonly_dlc.trace_add("write", lambda *_a: self._render_ref_tree())

    def set_asset_resolver(self, resolver: ga.GameAssetResolver | None) -> None:
        self._asset_resolver = resolver
        self._refresh_summary_icon()
        if self._cur_hit is not None:
            self._render_hit_detail(self._cur_hit)

    def _cancel_after(self, attr: str) -> None:
        aid = getattr(self, attr, None)
        if aid is not None:
            try:
                self.after_cancel(aid)
            except tk.TclError:
                pass
            setattr(self, attr, None)

    def destroy(self) -> None:
        self._cancel_after("_search_after_id")
        self._cancel_after("_tree_filter_after_id")
        super().destroy()

    def _build_ui(self) -> None:
        self._paned = ttk.PanedWindow(self, orient="horizontal")
        self._paned.pack(fill="both", expand=True)
        self._paned.bind("<Configure>", self._init_sash, add="+")

        # ---- Left pane: Entity catalog & search
        left = ttk.Frame(self._paned, style="Section.TFrame", padding=10)
        self._paned.add(left, weight=2)

        ttk.Label(left, text="实体目录", style="SectionTitle.TLabel").pack(anchor="w")

        type_bar = ttk.Frame(left, style="Card.TFrame")
        type_bar.pack(fill="x", pady=(6, 6))
        self._type_cb = ttk.Combobox(
            type_bar,
            state="readonly",
            width=10,
            values=[
                "全部",
                "道具 (IID)",
                "特技 (SID)",
                "角色 (PID)",
                "兵种 (JID)",
                "军团 (LID)",
                "外观 (AID)",
            ],
        )
        self._type_cb.current(0)
        self._type_cb.pack(side="left")
        self._type_cb.bind("<<ComboboxSelected>>", self._on_type_combo)

        self._entity_count_lbl = ttk.Label(type_bar, text="0 项", style="Muted.TLabel")
        self._entity_count_lbl.pack(side="right")

        self._search_entry = ttk.Entry(left, textvariable=self._entity_query)
        self._search_entry.pack(fill="x", pady=(0, 8))

        ew = ScrolledTreeview(left, columns=("type", "layer", "id"), show="tree headings", selectmode="browse")
        ew.pack(fill="both", expand=True)
        self.entity_tree = ew.tree
        self.entity_tree.heading("#0", text="名称", anchor="w")
        self.entity_tree.heading("type", text="类", anchor="w")
        self.entity_tree.heading("layer", text="来源", anchor="w")
        self.entity_tree.heading("id", text="ID / MSBT键", anchor="w")
        self.entity_tree.column("#0", width=130, minwidth=80)
        self.entity_tree.column("type", width=42, minwidth=36, stretch=False)
        self.entity_tree.column("layer", width=62, minwidth=48, stretch=False)
        self.entity_tree.column("id", width=140, minwidth=90)
        self.entity_tree.bind("<<TreeviewSelect>>", self._on_entity_select)

        # ---- Middle pane: Summary card + filters + semantic reference tree
        mid = ttk.Frame(self._paned, style="Section.TFrame", padding=10)
        self._paned.add(mid, weight=5)

        summary_card = ttk.Frame(mid, style="Card.TFrame", padding=(6, 6))
        summary_card.pack(fill="x", pady=(0, 8))
        self.shared_banner = SharedTemplateBanner(summary_card)
        self.shared_banner.on_jump = self._on_jump_target
        self.shared_banner.pack(side="bottom", fill="x")

        self._icon_canvas = tk.Canvas(
            summary_card,
            width=48,
            height=48,
            highlightthickness=1,
            highlightbackground=self.p.get("border", "#444"),
            bg=self.p.get("card", "#222"),
        )
        self._icon_canvas.pack(side="left", padx=(0, 10))

        info_col = ttk.Frame(summary_card, style="Card.TFrame")
        info_col.pack(side="left", fill="x", expand=True)

        title_row = ttk.Frame(info_col, style="Card.TFrame")
        title_row.pack(fill="x")
        self._sum_title_lbl = ttk.Label(title_row, text="未选择实体", style="Title.TLabel")
        self._sum_title_lbl.pack(side="left")
        self._sum_layer_lbl = ttk.Label(title_row, text="", style="AccentChip.TLabel")
        self._sum_layer_lbl.pack(side="left", padx=(8, 0))

        self._sum_id_lbl = ttk.Label(info_col, text="请选择左侧实体或从编辑器点击「查全局引用」", style="Muted.TLabel")
        self._sum_id_lbl.pack(anchor="w", pady=(2, 2))
        self._sum_stats_lbl = ttk.Label(info_col, text="总计 0  |  ↗ 0  |  ↙ 0  |  ⇄ 0", style="Muted.TLabel")
        self._sum_stats_lbl.pack(anchor="w")

        btn_col = ttk.Frame(summary_card, style="Card.TFrame")
        btn_col.pack(side="right", padx=(8, 0))
        self._open_editor_btn = ttk.Button(
            btn_col,
            text="在对应编辑器打开",
            style="Accent.TButton",
            command=self._open_current_entity_editor,
            state="disabled",
        )
        self._open_editor_btn.pack(fill="x", pady=(0, 4))
        self._batch_replace_btn = ttk.Button(
            btn_col,
            text="批量替换/解除引用…",
            style="Small.TButton",
            command=self._handle_batch_replace,
            state="disabled",
        )
        self._batch_replace_btn.pack(fill="x", pady=(0, 4))
        sub_btns = ttk.Frame(btn_col, style="Card.TFrame")
        sub_btns.pack(fill="x")
        if self._on_popout is not None:
            self._popout_btn = ttk.Button(
                sub_btns,
                text="弹出悬浮窗",
                style="Small.TButton",
                command=self._handle_popout,
            )
            self._popout_btn.pack(side="left", padx=(0, 4))
        else:
            self._popout_btn = None
        self._refresh_btn = ttk.Button(
            sub_btns,
            text="刷新索引",
            style="Small.TButton",
            command=self._handle_refresh_clicked,
        )
        self._refresh_btn.pack(side="left")

        # Filter bar
        fbar1 = ttk.Frame(mid, style="Card.TFrame")
        fbar1.pack(fill="x", pady=(0, 4))
        SegmentedBar(
            fbar1,
            self._dir_filter,
            [("ALL", "全部"), ("forward", "↗ 关联"), ("reverse", "↙ 被引用"), ("shared", "⇄ 共享")],
            command=self._render_ref_tree,
        ).pack(side="left")

        ttk.Label(fbar1, text="来源:", style="Muted.TLabel").pack(side="left", padx=(10, 4))
        self._layer_cb = ttk.Combobox(
            fbar1,
            state="readonly",
            width=11,
            values=["全部", "内存未保存", "Mod 改动"],
        )
        self._layer_cb.current(0)
        self._layer_cb.pack(side="left")
        self._layer_cb.bind("<<ComboboxSelected>>", self._on_layer_combo)

        ttk.Checkbutton(
            fbar1,
            text="显示只读与 DLC 表",
            variable=self._show_readonly_dlc,
        ).pack(side="right")

        fbar2 = ttk.Frame(mid, style="Card.TFrame")
        fbar2.pack(fill="x", pady=(0, 6))
        ttk.Label(fbar2, text="树内过滤:", style="Muted.TLabel").pack(side="left")
        ttk.Entry(fbar2, textvariable=self._tree_query).pack(side="left", fill="x", expand=True, padx=(6, 10))
        self._progress_lbl = ttk.Label(fbar2, text="", style="Muted.TLabel")
        self._progress_lbl.pack(side="right")

        # Semantic reference tree
        rw = ScrolledTreeview(mid, columns=("dir", "layer", "loc", "field"), show="tree headings", selectmode="browse")
        rw.pack(fill="both", expand=True)
        self.ref_tree = rw.tree
        self.ref_tree.heading("#0", text="分组 / 引用项", anchor="w")
        self.ref_tree.heading("dir", text="方向", anchor="center")
        self.ref_tree.heading("layer", text="来源", anchor="w")
        self.ref_tree.heading("loc", text="文件 / 表", anchor="w")
        self.ref_tree.heading("field", text="字段", anchor="w")
        self.ref_tree.column("#0", width=260, minwidth=150)
        self.ref_tree.column("dir", width=42, minwidth=36, anchor="center", stretch=False)
        self.ref_tree.column("layer", width=74, minwidth=58, stretch=False)
        self.ref_tree.column("loc", width=155, minwidth=95)
        self.ref_tree.column("field", width=105, minwidth=70)
        self.ref_tree.bind("<<TreeviewSelect>>", self._on_ref_select)
        self.ref_tree.bind("<Double-1>", lambda _e: self._jump_selected_hit())
        self.ref_tree.bind("<Return>", lambda _e: self._jump_selected_hit())

        # ---- Right pane: Hit context detail
        right = ttk.Frame(self._paned, style="Section.TFrame", padding=10)
        self._paned.add(right, weight=3)

        rtop = ttk.Frame(right, style="Card.TFrame")
        rtop.pack(fill="x", pady=(0, 8))
        ttk.Label(rtop, text="引用上下文详情", style="SectionTitle.TLabel").pack(side="left")
        self._jump_btn = ttk.Button(
            rtop,
            text="跳转到此处 →",
            style="Accent.TButton",
            command=self._jump_selected_hit,
            state="disabled",
        )
        self._jump_btn.pack(side="right")

        self._detail_icon_row = ttk.Frame(right, style="Card.TFrame")
        self._detail_icon_row.pack(fill="x", pady=(0, 6))
        self._detail_icon_canvas = tk.Canvas(
            self._detail_icon_row,
            width=40,
            height=40,
            highlightthickness=1,
            highlightbackground=self.p.get("border", "#444"),
            bg=self.p.get("card", "#222"),
        )
        self._detail_icon_canvas.pack(side="left", padx=(0, 8))
        self._detail_hdr_lbl = ttk.Label(self._detail_icon_row, text="在中间选择一条引用记录", style="Muted.TLabel", wraplength=240, justify="left")
        self._detail_hdr_lbl.pack(side="left", fill="x", expand=True)

        dwrap = ttk.Frame(right, style="Card.TFrame")
        dwrap.pack(fill="both", expand=True)
        dwrap.columnconfigure(0, weight=1)
        dwrap.rowconfigure(0, weight=1)
        self.detail_text = tk.Text(dwrap, wrap="word", width=26, height=12)
        dsb = ttk.Scrollbar(dwrap, orient="vertical", command=self.detail_text.yview)
        self.detail_text.configure(yscrollcommand=dsb.set)
        self.detail_text.grid(row=0, column=0, sticky="nsew")
        dsb.grid(row=0, column=1, sticky="ns")
        self.detail_text.configure(state="disabled")

        self._footer_lbl = ttk.Label(mid, text="", style="Muted.TLabel")
        self._footer_lbl.pack(anchor="w", pady=(6, 0))

    def _init_sash(self, event: tk.Event) -> None:
        if not self._sash_set and event.width > 800:
            self._sash_set = True
            try:
                w = event.width
                self._paned.sashpos(0, max(230, int(w * 0.25)))
                self._paned.sashpos(1, max(620, int(w * 0.72)))
            except tk.TclError:
                pass

    def apply_theme(self, palette: dict[str, str], fonts: FontPack | None = None) -> None:
        self.p = dict(palette)
        fpack = fonts or build_fonts()
        style_text_widget(self.detail_text, self.p, fpack.small)
        for tr in (self.entity_tree, self.ref_tree):
            tr.tag_configure("memory", foreground=self.p.get("edited", "#68b5ff"))
            tr.tag_configure("mod", foreground=self.p.get("modified", "#e0a040"))
            tr.tag_configure("vanilla", foreground=self.p.get("text", "#e8e8e8"))
            tr.tag_configure("group", foreground=self.p.get("accent", "#5ba3ff"))
        self._refresh_summary_icon()
        if self._cur_hit is not None:
            self._render_hit_detail(self._cur_hit)
        else:
            _draw_entity_icon(self._detail_icon_canvas, self.p, None, "?", size=40)

    # ------------------------------------------------------------------ state sync
    def set_building(self, active: bool, progress_text: str = "") -> None:
        self._building = active
        try:
            if not self.winfo_exists():
                return
            if active:
                self._progress_lbl.configure(text=progress_text or "正在后台构建全局引用索引…")
            else:
                self._progress_lbl.configure(text=progress_text)
        except tk.TclError:
            pass

    def clear_snapshot(self, note: str = "目录已切换，等待重建索引…") -> None:
        self._cancel_after("_search_after_id")
        self._cancel_after("_tree_filter_after_id")
        self._snapshot = None
        self.shared_banner.refresh(None, "")
        self._cur_result = None
        self._hit_by_iid.clear()
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return
        self.entity_tree.delete(*self.entity_tree.get_children())
        self.ref_tree.delete(*self.ref_tree.get_children())
        self._entity_count_lbl.configure(text="未构建")
        self._footer_lbl.configure(text=note)
        self._progress_lbl.configure(text=note)
        self._reset_hit_detail()

    def apply_snapshot(self, snapshot: mri.GlobalRefSnapshot) -> None:
        self._snapshot = snapshot
        st = snapshot.stats
        mode_zh = "增量" if st.build_mode == "incremental" else "全量"
        ms = st.last_refresh_ms if st.build_mode == "incremental" else st.last_build_ms
        skip_txt = f" · 跳过 {st.skipped_count} 个非表文件" if st.skipped_count else ""
        diag_list = getattr(snapshot, "diagnostics", ()) or ()
        diag_txt = f" · {len(diag_list)} 处双会话冲突" if diag_list else ""
        self._footer_lbl.configure(
            text=f"已索引 {st.entity_count} 实体 · {st.parsed_bin_count} 个 .bin · {st.msbt_count} 个 MSBT · {mode_zh}耗时 {ms:.0f} ms{skip_txt}{diag_txt}"
        )
        self._progress_lbl.configure(text="")
        pending = self._pending_focus_id
        if pending:
            self._pending_focus_id = None
            self.focus_entity(pending)
            return
        self._refresh_entity_list(ensure_entity_id=self._cur_entity_id)
        if self._cur_entity_id:
            self._show_entity_or_msbt(self._cur_entity_id)
        elif self._cur_msbt_key:
            self._show_entity_or_msbt(self._cur_msbt_key)

    def export_state(self) -> dict[str, Any]:
        return {
            "type_filter": self._type_filter.get(),
            "type_combo_idx": self._type_cb.current(),
            "entity_query": self._entity_query.get(),
            "dir_filter": self._dir_filter.get(),
            "layer_filter": self._layer_filter.get(),
            "layer_combo_idx": self._layer_cb.current(),
            "show_readonly_dlc": bool(self._show_readonly_dlc.get()),
            "tree_query": self._tree_query.get(),
            "entity_id": self._cur_entity_id,
            "msbt_key": self._cur_msbt_key,
        }

    def import_state(self, state: dict[str, Any] | None) -> None:
        if not state:
            return
        if "type_combo_idx" in state and state["type_combo_idx"] >= 0:
            self._type_cb.current(state["type_combo_idx"])
        self._type_filter.set(state.get("type_filter", "ALL"))
        self._entity_query.set(state.get("entity_query", ""))
        self._dir_filter.set(state.get("dir_filter", "ALL"))
        if "layer_combo_idx" in state and state["layer_combo_idx"] >= 0:
            self._layer_cb.current(state["layer_combo_idx"])
        self._layer_filter.set(state.get("layer_filter", "ALL"))
        self._show_readonly_dlc.set(bool(state.get("show_readonly_dlc", True)))
        self._tree_query.set(state.get("tree_query", ""))
        self._refresh_entity_list()
        target = state.get("entity_id") or state.get("msbt_key")
        if target:
            self.focus_entity(str(target))

    def focus_entity(self, entity_id: str | None) -> None:
        if not entity_id:
            return
        if entity_id in mri.ENTITY_PREFIXES or any(entity_id.startswith(p) for p in mri.ENTITY_PREFIXES):
            self._cur_entity_id = entity_id
            self._cur_msbt_key = None
        else:
            self._cur_msbt_key = entity_id
            self._cur_entity_id = None
        if self._snapshot is None:
            self._pending_focus_id = entity_id
            self._sum_title_lbl.configure(text=entity_id)
            self._sum_id_lbl.configure(text="正在等待全局引用索引构建完成…")
            self._progress_lbl.configure(text="正在后台构建全局引用索引…")
            return
        self._pending_focus_id = None
        rec = self._snapshot.get_entity(entity_id)
        if rec is not None and not self.entity_tree.exists(entity_id):
            type_order = ("ALL", "IID", "SID", "PID", "JID", "LID", "AID")
            if self._type_filter.get() not in ("ALL", rec.entity_type):
                self._type_filter.set(rec.entity_type)
                if rec.entity_type in type_order:
                    self._type_cb.current(type_order.index(rec.entity_type))
            q = self._entity_query.get().strip().lower()
            if q and q not in f"{rec.entity_id} {rec.name_zh} {rec.name_key} {rec.help_key}".lower():
                self._entity_query.set("")
            self._refresh_entity_list(ensure_entity_id=entity_id)
        self._show_entity_or_msbt(entity_id)
        if self.entity_tree.exists(entity_id):
            self._suppress_select = True
            try:
                self.entity_tree.selection_set(entity_id)
                self.entity_tree.focus(entity_id)
                self.entity_tree.see(entity_id)
            finally:
                self._suppress_select = False

    # ------------------------------------------------------------------ left pane
    def _on_type_combo(self, _e=None) -> None:
        idx = self._type_cb.current()
        mapping = ("ALL", "IID", "SID", "PID", "JID", "LID", "AID")
        if 0 <= idx < len(mapping):
            self._type_filter.set(mapping[idx])
        self._refresh_entity_list()

    def _on_layer_combo(self, _e=None) -> None:
        idx = self._layer_cb.current()
        mapping = ("ALL", "memory", "mod_or_memory")
        if 0 <= idx < len(mapping):
            self._layer_filter.set(mapping[idx])
        self._render_ref_tree()

    def _schedule_entity_list(self) -> None:
        self._cancel_after("_search_after_id")
        self._search_after_id = self.after(90, self._refresh_entity_list)

    def _refresh_entity_list(self, ensure_entity_id: str | None = None) -> None:
        self._cancel_after("_search_after_id")
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return
        self.entity_tree.delete(*self.entity_tree.get_children())
        if self._snapshot is None:
            self._entity_count_lbl.configure(text="未构建")
            return
        q = self._entity_query.get().strip()
        et = self._type_filter.get()
        rows, total = self._snapshot.search_entities_with_total(q, et, limit=600)
        shown_ids: set[str] = set()
        for rec in rows:
            shown_ids.add(rec.entity_id)
            layer_txt = _LAYER_BADGE_TEXT.get(rec.source_layer, rec.source_layer).strip("[]")
            self.entity_tree.insert(
                "",
                "end",
                iid=rec.entity_id,
                text=rec.name_zh or rec.entity_id,
                values=(rec.entity_type, layer_txt, rec.entity_id),
                tags=(_hit_layer_tag(rec.source_layer),),
            )
        ensure_id = ensure_entity_id
        pinned = False
        if ensure_id and ensure_id not in shown_ids:
            e_rec = self._snapshot.get_entity(ensure_id)
            if e_rec is not None:
                type_ok = et in ("ALL", e_rec.entity_type)
                ql = q.lower()
                blob = f"{e_rec.entity_id} {e_rec.name_zh} {e_rec.name_key} {e_rec.help_key}".lower()
                query_ok = (not ql) or (ql in blob)
                if type_ok and query_ok:
                    layer_txt = _LAYER_BADGE_TEXT.get(e_rec.source_layer, e_rec.source_layer).strip("[]")
                    if len(rows) >= 600:
                        children = self.entity_tree.get_children()
                        if children:
                            self.entity_tree.delete(children[-1])
                    self.entity_tree.insert(
                        "",
                        0,
                        iid=e_rec.entity_id,
                        text=e_rec.name_zh or e_rec.entity_id,
                        values=(e_rec.entity_type, layer_txt, e_rec.entity_id),
                        tags=(_hit_layer_tag(e_rec.source_layer),),
                    )
                    shown_ids.add(e_rec.entity_id)
                    pinned = True
        # Allow searching directly by MSBT key
        msbt_added = False
        if q and q in self._snapshot.msbt_texts:
            mk_iid = f"MSBT:{q}"
            self.entity_tree.insert(
                "",
                0,
                iid=mk_iid,
                text=self._snapshot.msbt_texts[q][:24] or q,
                values=("MSG", "MSBT", q),
            )
            msbt_added = True
        shown_count = len(self.entity_tree.get_children())
        if msbt_added and total == 0:
            count_txt = "1 项 (MSBT)"
        elif msbt_added:
            ent_shown = shown_count - 1
            count_txt = (
                f"{ent_shown} / {total} 项 (+MSBT)"
                if ent_shown < total
                else f"{total} 项 (+MSBT)"
            )
        elif len(rows) < total or (pinned and shown_count < total):
            count_txt = f"{shown_count} / {total} 项"
        else:
            count_txt = f"{total} 项"
        self._entity_count_lbl.configure(text=count_txt)
        keep = ensure_entity_id or self._cur_entity_id
        if keep and self.entity_tree.exists(keep):
            self._suppress_select = True
            try:
                self.entity_tree.selection_set(keep)
                self.entity_tree.see(keep)
            finally:
                self._suppress_select = False

    def _on_entity_select(self, _e=None) -> None:
        if self._suppress_select or self._snapshot is None:
            return
        sel = self.entity_tree.selection()
        if not sel:
            return
        iid = sel[0]
        if iid.startswith("MSBT:"):
            self._show_entity_or_msbt(iid[5:])
        else:
            self._show_entity_or_msbt(iid)

    # ------------------------------------------------------------------ middle pane
    def _refresh_summary_icon(self) -> None:
        rec = self._cur_result.entity if self._cur_result is not None else None
        self._entity_icon_photo = _load_entity_icon_tk(self._asset_resolver, rec, size=44)
        fb = rec.entity_type if rec is not None else "REF"
        _draw_entity_icon(self._icon_canvas, self.p, self._entity_icon_photo, fb, size=48)

    @staticmethod
    def _hit_identity_key(hit: mri.RefHit) -> tuple[Any, ...]:
        return (hit.direction, hit.file_rel, hit.table, hit.group, hit.row_key, hit.row_idx, hit.field)

    def _reset_hit_detail(self) -> None:
        self._cur_hit = None
        self._jump_btn.configure(state="disabled")
        self._detail_icon_photo = None
        self._detail_hdr_lbl.configure(text="在中间选择一条引用记录")
        _draw_entity_icon(self._detail_icon_canvas, self.p, None, "?", size=40)
        self.detail_text.configure(state="normal")
        self.detail_text.delete("1.0", "end")
        self.detail_text.configure(state="disabled")

    def show_guard_hits(self, target, hits):
        """Show template results without treating a range or learnset as a Phase 1 entity."""
        self._cur_result = mri.EntityQueryResult(None, target, (), (), hits, hits)
        self._sum_title_lbl.configure(text=target)
        self._sum_stats_lbl.configure(text=f"本次影响 · {len(hits)} 处")
        self._sum_layer_lbl.configure(text="")
        self._sum_id_lbl.configure(text="修改或删除前快照")
        self._open_editor_btn.configure(state="disabled")
        self._batch_replace_btn.configure(state="disabled")
        self._render_ref_tree()

    def _show_entity_or_msbt(self, key: str) -> None:
        if self._snapshot is None:
            return
        self.shared_banner.refresh(self._snapshot, key)
        prev_key = self._cur_entity_id or self._cur_msbt_key
        prev_hit_sig = (
            self._hit_identity_key(self._cur_hit)
            if (self._cur_hit is not None and prev_key == key)
            else None
        )
        if any(key.startswith(p) for p in mri.ENTITY_PREFIXES):
            self._cur_entity_id = key
            self._cur_msbt_key = None
            res = self._snapshot.query_entity(key)
            self._cur_result = res
            rec = res.entity
            if rec is not None:
                self._sum_title_lbl.configure(text=rec.name_zh or key)
                self._sum_layer_lbl.configure(text=_LAYER_BADGE_TEXT.get(rec.source_layer, rec.source_layer))
                self._sum_id_lbl.configure(text=f"{rec.entity_id}  ·  {rec.file_rel}:{rec.table}")
                self._open_editor_btn.configure(state="normal" if rec.jump_target is not None else "disabled")
            else:
                self._sum_title_lbl.configure(text=self._snapshot.resolve_name(key))
                self._sum_layer_lbl.configure(text="[未定义/引用]")
                self._sum_id_lbl.configure(text=key)
                self._open_editor_btn.configure(state="disabled")
            self._sum_stats_lbl.configure(
                text=f"总计 {len(res.all_hits)}  |  ↗ {len(res.forward)}  |  ↙ {len(res.reverse)}  |  ⇄ {len(res.shared)}"
            )
            can_replace = (
                self._on_batch_replace is not None
                and mri._entity_type_of(key) in mrr.SUPPORTED_ENTITY_TYPES
                and not mri._is_sentinel(key)
                and (not key.startswith("LID_") or rec is not None)
            )
            self._batch_replace_btn.configure(state="normal" if can_replace else "disabled")
        else:
            self._cur_entity_id = None
            self._cur_msbt_key = key
            users = self._snapshot.find_msbt_users(key)
            res = mri.EntityQueryResult(None, key, (), (), users, users)
            self._cur_result = res
            self._sum_title_lbl.configure(text=self._snapshot.msbt_texts.get(key, "")[:28] or key)
            self._sum_layer_lbl.configure(text="[MSBT键]")
            self._sum_id_lbl.configure(text=key)
            self._sum_stats_lbl.configure(text=f"MSBT 共享使用 {len(users)} 处")
            self._open_editor_btn.configure(state="disabled")
            self._batch_replace_btn.configure(state="disabled")

        self._refresh_summary_icon()
        self._render_ref_tree()
        if prev_hit_sig is not None:
            for hid, hit in self._hit_by_iid.items():
                if self._hit_identity_key(hit) == prev_hit_sig and self.ref_tree.exists(hid):
                    self.ref_tree.selection_set(hid)
                    self.ref_tree.see(hid)
                    self._cur_hit = hit
                    self._jump_btn.configure(state="normal")
                    self._render_hit_detail(hit)
                    return
        self._reset_hit_detail()

    def _schedule_ref_tree(self) -> None:
        self._cancel_after("_tree_filter_after_id")
        self._tree_filter_after_id = self.after(80, self._render_ref_tree)

    def _filtered_hits(self) -> list[mri.RefHit]:
        if self._cur_result is None:
            return []
        want_dir = self._dir_filter.get()
        want_layer = self._layer_filter.get()
        show_ro = bool(self._show_readonly_dlc.get())
        q = self._tree_query.get().strip().lower()
        out: list[mri.RefHit] = []
        for h in self._cur_result.all_hits:
            if want_dir != "ALL" and h.direction != want_dir:
                continue
            if want_layer == "memory" and h.source_layer != "memory":
                continue
            if want_layer == "mod_or_memory" and h.source_layer == "vanilla":
                continue
            if not show_ro and h.is_readonly_or_dlc:
                continue
            if q:
                hay = f"{h.label} {h.file_rel} {h.table} {h.group} {h.row_key} {h.field} {h.stage_id} {h.value_preview} {h.msbt_key}".lower()
                if q not in hay:
                    continue
            out.append(h)
        return out

    def _render_ref_tree(self) -> None:
        self._cancel_after("_tree_filter_after_id")
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return
        self.ref_tree.delete(*self.ref_tree.get_children())
        self._hit_by_iid.clear()
        hits = self._filtered_hits()
        if not hits:
            self.ref_tree.insert("", "end", iid="EMPTY", text="无匹配引用记录", values=("", "", "", ""))
            return

        grouped: dict[str, list[mri.RefHit]] = defaultdict(list)
        for h in hits:
            grouped[h.category].append(h)

        idx_seq = 0
        for cat in sorted(grouped.keys(), key=mri.category_sort_key):
            cat_hits = grouped[cat]
            cat_iid = f"CAT:{cat}"
            auto_open = len(cat_hits) < _STAGE_AUTO_COLLAPSE_THRESHOLD or bool(self._tree_query.get().strip())
            self.ref_tree.insert(
                "",
                "end",
                iid=cat_iid,
                text=f"{cat} ({len(cat_hits)})",
                values=("", "", "", ""),
                tags=("group",),
                open=auto_open,
            )

            if cat in mri.STAGE_GROUPED_CATEGORIES and len(cat_hits) >= 4:
                by_stage: dict[str, list[mri.RefHit]] = defaultdict(list)
                for h in cat_hits:
                    skey = h.stage_id or h.file_rel
                    by_stage[skey].append(h)
                for skey in sorted(by_stage.keys()):
                    s_hits = by_stage[skey]
                    st_iid = f"STG:{cat}:{skey}"
                    st_open = bool(self._tree_query.get().strip()) or len(by_stage) <= 3
                    self.ref_tree.insert(
                        cat_iid,
                        "end",
                        iid=st_iid,
                        text=f"{skey} ({len(s_hits)})",
                        values=("", "", "", ""),
                        tags=("group",),
                        open=st_open,
                    )
                    for h in s_hits:
                        hid = f"H:{idx_seq}"
                        idx_seq += 1
                        self._hit_by_iid[hid] = h
                        self.ref_tree.insert(
                            st_iid,
                            "end",
                            iid=hid,
                            text=h.label,
                            values=(
                                _direction_short(h.direction),
                                _LAYER_BADGE_TEXT.get(h.source_layer, h.source_layer).strip("[]"),
                                f"{h.file_rel}:{h.table}",
                                h.field,
                            ),
                            tags=(_hit_layer_tag(h.source_layer),),
                        )
            else:
                for h in cat_hits:
                    hid = f"H:{idx_seq}"
                    idx_seq += 1
                    self._hit_by_iid[hid] = h
                    self.ref_tree.insert(
                        cat_iid,
                        "end",
                        iid=hid,
                        text=h.label,
                        values=(
                            _direction_short(h.direction),
                            _LAYER_BADGE_TEXT.get(h.source_layer, h.source_layer).strip("[]"),
                            f"{h.file_rel}:{h.table}",
                            h.field,
                        ),
                        tags=(_hit_layer_tag(h.source_layer),),
                    )

    def _on_ref_select(self, _e=None) -> None:
        sel = self.ref_tree.selection()
        if not sel:
            return
        hit = self._hit_by_iid.get(sel[0])
        if hit is None:
            self._reset_hit_detail()
            return
        self._cur_hit = hit
        self._jump_btn.configure(state="normal")
        self._render_hit_detail(hit)

    def _render_hit_detail(self, hit: mri.RefHit) -> None:
        layer_txt = _LAYER_BADGE_TEXT.get(hit.source_layer, hit.source_layer)
        self._detail_hdr_lbl.configure(text=f"{mri.DIRECTION_LABELS.get(hit.direction, hit.direction)}  {layer_txt}\n{hit.category}")
        d_rec = None
        if self._snapshot is not None:
            if hit.row_key and any(hit.row_key.startswith(p) for p in mri.ENTITY_PREFIXES):
                d_rec = self._snapshot.get_entity(hit.row_key)
            elif hit.jump_target.entity_id:
                d_rec = self._snapshot.get_entity(hit.jump_target.entity_id)
        self._detail_icon_photo = _load_entity_icon_tk(self._asset_resolver, d_rec, size=36)
        _draw_entity_icon(
            self._detail_icon_canvas,
            self.p,
            self._detail_icon_photo,
            (d_rec.entity_type if d_rec else hit.jump_target.mode[:3].upper()),
            size=40,
        )

        lines = [
            f"方向：{mri.DIRECTION_LABELS.get(hit.direction, hit.direction)}",
            f"语义分组：{hit.category}",
            f"来源层：{layer_txt}",
            f"文件：{hit.file_rel or '—'}",
            f"表 / 分组：{hit.table or '—'}" + (f" / {hit.group}" if hit.group else ""),
            f"行键 / 行号：{hit.row_key or '—'}" + (f"  [#{hit.row_idx}]" if hit.row_idx is not None else ""),
            f"字段：{hit.field or '—'}",
            f"值预览：{hit.value_preview or '—'}",
        ]
        if hit.stage_id:
            lines.append(f"关卡/场景：{hit.stage_id}")
        if hit.via_aid:
            lines.append(f"二跳来源：{hit.via_aid}")
        if hit.msbt_key:
            lines.append(f"\nMSBT 键：{hit.msbt_key}")
            lines.append(f"当前译文：\n{hit.msbt_text or '（无译文）'}")
        jt = hit.jump_target
        lines.append(f"\n跳转目标：{jt.mode}" + (f" / {jt.subview}" if jt.subview else ""))

        self.detail_text.configure(state="normal")
        self.detail_text.delete("1.0", "end")
        self.detail_text.insert("1.0", "\n".join(lines))
        self.detail_text.configure(state="disabled")

    # ------------------------------------------------------------------ actions
    def _open_current_entity_editor(self) -> None:
        if self._cur_result is None or self._cur_result.entity is None:
            return
        jt = self._cur_result.entity.jump_target
        if jt is not None and self._on_jump_target is not None:
            self._on_jump_target(jt)

    def _jump_selected_hit(self) -> None:
        if self._cur_hit is None or self._on_jump_target is None:
            return
        self._on_jump_target(self._cur_hit.jump_target)

    def _handle_popout(self) -> None:
        if self._on_popout is not None:
            self._on_popout(self.export_state())

    def _handle_refresh_clicked(self) -> None:
        if self._on_request_refresh is not None:
            self._on_request_refresh(True)

    def _handle_batch_replace(self) -> None:
        if self._on_batch_replace is not None and self._cur_entity_id:
            self._on_batch_replace(self._cur_entity_id)


# ---------------------------------------------------------------------------
# Non-modal floating window
# ---------------------------------------------------------------------------

class GlobalRefWindow(tk.Toplevel):
    """Non-modal floating window hosting a `GlobalRefBrowserFrame`."""

    def __init__(
        self,
        master: tk.Misc,
        palette: dict[str, str],
        *,
        on_jump_target: Callable[[mri.RefJumpTarget], Any] | None = None,
        on_request_refresh: Callable[[bool], None] | None = None,
        on_close: Callable[[], None] | None = None,
        on_batch_replace: Callable[[str], Any] | None = None,
        asset_resolver: ga.GameAssetResolver | None = None,
        initial_state: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(master)
        self.title("全局引用查询 · 悬浮窗")
        self.geometry("1120x680")
        self.minsize(820, 520)
        self._on_close_cb = on_close
        self._closed = False

        self.browser = GlobalRefBrowserFrame(
            self,
            palette,
            on_jump_target=on_jump_target,
            on_request_refresh=on_request_refresh,
            on_popout=None,
            on_batch_replace=on_batch_replace,
            asset_resolver=asset_resolver,
        )
        self.browser.pack(fill="both", expand=True, padx=8, pady=8)
        self.protocol("WM_DELETE_WINDOW", self._handle_close)
        if initial_state:
            self.browser.import_state(initial_state)

    def apply_theme(self, palette: dict[str, str], fonts: FontPack | None = None) -> None:
        if self._closed:
            return
        try:
            if not self.winfo_exists():
                return
            fpack = fonts or build_fonts()
            refresh_widget_theme(self, palette, fpack)
            self.browser.apply_theme(palette, fpack)
        except tk.TclError:
            pass

    def _handle_close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._on_close_cb is not None:
            try:
                self._on_close_cb()
            except Exception:
                pass
        try:
            self.destroy()
        except tk.TclError:
            pass

    def destroy(self) -> None:
        self._closed = True
        super().destroy()


# ---------------------------------------------------------------------------
# Inline clickable reference Treeview panel for Item/Skill editors
# ---------------------------------------------------------------------------

class InlineRefTreePanel(ttk.Frame):
    """Clickable Treeview reference panel backed by `GlobalRefSnapshot`."""

    def __init__(
        self,
        master: tk.Misc,
        palette: dict[str, str],
        *,
        on_jump_target: Callable[[mri.RefJumpTarget], Any] | None = None,
        on_open_global: Callable[[str], None] | None = None,
        on_refresh: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(master, style="Card.TFrame")
        self.p = dict(palette)
        self._on_jump_target = on_jump_target
        self._on_open_global = on_open_global
        self._on_refresh = on_refresh
        self._cur_entity_id: str = ""
        self._hit_by_iid: dict[str, mri.RefHit] = {}

        bar = ttk.Frame(self, style="Card.TFrame")
        bar.pack(fill="x", pady=(0, 4))
        self.summary_lbl = ttk.Label(bar, text="无引用记录", style="Muted.TLabel")
        self.summary_lbl.pack(side="left")
        if on_refresh is not None:
            ttk.Button(bar, text="刷新", style="Small.TButton", command=on_refresh).pack(side="right", padx=(4, 0))
        if on_open_global is not None:
            ttk.Button(
                bar,
                text="在全局引用中打开",
                style="Small.TButton",
                command=self._open_global_clicked,
            ).pack(side="right")

        wrap = ScrolledTreeview(self, columns=("dir", "layer", "loc", "field"), show="tree headings", selectmode="browse")
        wrap.pack(fill="both", expand=True)
        self.tree = wrap.tree
        self.tree.heading("#0", text="分组 / 引用项", anchor="w")
        self.tree.heading("dir", text="向", anchor="center")
        self.tree.heading("layer", text="来源", anchor="w")
        self.tree.heading("loc", text="文件 / 表", anchor="w")
        self.tree.heading("field", text="字段", anchor="w")
        self.tree.column("#0", width=210, minwidth=120)
        self.tree.column("dir", width=32, minwidth=28, anchor="center", stretch=False)
        self.tree.column("layer", width=66, minwidth=50, stretch=False)
        self.tree.column("loc", width=130, minwidth=80)
        self.tree.column("field", width=90, minwidth=65)
        self.tree.bind("<Double-1>", lambda _e: self._jump_selected())
        self.tree.bind("<Return>", lambda _e: self._jump_selected())
        self.apply_theme(self.p)

    def apply_theme(self, palette: dict[str, str]) -> None:
        self.p = dict(palette)
        self.tree.tag_configure("memory", foreground=self.p.get("edited", "#68b5ff"))
        self.tree.tag_configure("mod", foreground=self.p.get("modified", "#e0a040"))
        self.tree.tag_configure("vanilla", foreground=self.p.get("text", "#e8e8e8"))
        self.tree.tag_configure("group", foreground=self.p.get("accent", "#5ba3ff"))

    def set_loading(self, entity_id: str, note: str = "正在后台构建全局引用索引…") -> None:
        self._cur_entity_id = entity_id
        self._hit_by_iid.clear()
        self.tree.delete(*self.tree.get_children())
        self.summary_lbl.configure(text=note)

    def populate_from_snapshot(self, entity_id: str, snapshot: mri.GlobalRefSnapshot) -> None:
        self._cur_entity_id = entity_id
        self._hit_by_iid.clear()
        self.tree.delete(*self.tree.get_children())
        if not entity_id:
            self.summary_lbl.configure(text="无选中条目")
            return
        res = snapshot.query_entity(entity_id)
        self.summary_lbl.configure(
            text=f"总计 {len(res.all_hits)}（↗ {len(res.forward)} / ↙ {len(res.reverse)} / ⇄ {len(res.shared)}） · 双击跳转"
        )
        if not res.all_hits:
            self.tree.insert("", "end", text="无其他表引用记录")
            return
        grouped: dict[str, list[mri.RefHit]] = defaultdict(list)
        for h in res.all_hits:
            grouped[h.category].append(h)
        seq = 0
        for cat in sorted(grouped.keys(), key=mri.category_sort_key):
            cat_hits = grouped[cat]
            cat_iid = f"CAT:{cat}"
            self.tree.insert(
                "",
                "end",
                iid=cat_iid,
                text=f"{cat} ({len(cat_hits)})",
                tags=("group",),
                open=len(cat_hits) < 12,
            )
            for h in cat_hits:
                hid = f"H:{seq}"
                seq += 1
                self._hit_by_iid[hid] = h
                self.tree.insert(
                    cat_iid,
                    "end",
                    iid=hid,
                    text=h.label,
                    values=(
                        _direction_short(h.direction),
                        _LAYER_BADGE_TEXT.get(h.source_layer, h.source_layer).strip("[]"),
                        f"{h.file_rel}:{h.table}",
                        h.field,
                    ),
                    tags=(_hit_layer_tag(h.source_layer),),
                )

    def populate_fallback_lines(self, entity_id: str, sections: list[tuple[str, list[str]]], note: str = "") -> None:
        """Show quick local reference summary while global index is building."""
        self._cur_entity_id = entity_id
        self._hit_by_iid.clear()
        self.tree.delete(*self.tree.get_children())
        self.summary_lbl.configure(text=note or "索引构建中（先显示局部引用）")
        has_any = False
        for title, items in sections:
            if not items:
                continue
            has_any = True
            cid = f"FB:{title}"
            self.tree.insert("", "end", iid=cid, text=f"{title} ({len(items)})", tags=("group",), open=True)
            for txt in items[:20]:
                self.tree.insert(cid, "end", text=txt)
        if not has_any:
            self.tree.insert("", "end", text="正在构建全局索引，完成后自动刷新…")

    def _jump_selected(self) -> None:
        if self._on_jump_target is None:
            return
        sel = self.tree.selection()
        if not sel:
            return
        hit = self._hit_by_iid.get(sel[0])
        if hit is not None:
            self._on_jump_target(hit.jump_target)

    def _open_global_clicked(self) -> None:
        if self._on_open_global is not None and self._cur_entity_id:
            self._on_open_global(self._cur_entity_id)


def build_ref_tree_and_raw_tab(
    notebook: Any,
    tab_title: str,
    palette: dict[str, str],
    raw_q_var: tk.StringVar,
    *,
    ref_subtitle: str,
    raw_title: str,
    raw_subtitle: str = "支持按字段名或数值过滤",
    on_jump_target: Callable[[mri.RefJumpTarget], Any] | None = None,
    on_open_global: Callable[[str], None] | None = None,
    on_refresh: Callable[[], None] | None = None,
) -> tuple[InlineRefTreePanel, ttk.Treeview]:
    """Drop-in replacement for `build_ref_and_raw_tab` with clickable reference Treeview."""
    tab = ttk.Frame(notebook, style="TFrame", padding=8)
    notebook.add(tab, text=tab_title)

    pw = ttk.PanedWindow(tab, orient="vertical")
    pw.pack(fill="both", expand=True)

    ref_card = SectionCard(pw, "跨表关联引用（双击跳转）", subtitle=ref_subtitle)
    pw.add(ref_card, weight=2)
    ref_panel = InlineRefTreePanel(
        ref_card.content,
        palette,
        on_jump_target=on_jump_target,
        on_open_global=on_open_global,
        on_refresh=on_refresh,
    )
    ref_panel.pack(fill="both", expand=True)

    fld_card = SectionCard(pw, raw_title, subtitle=raw_subtitle)
    pw.add(fld_card, weight=3)
    fld_in = fld_card.content

    fbar = ttk.Frame(fld_in, style="Card.TFrame")
    fbar.pack(fill="x", pady=(0, 6))
    ttk.Label(fbar, text="过滤字段:", style="Muted.TLabel").pack(side="left")
    ttk.Entry(fbar, textvariable=raw_q_var).pack(side="left", fill="x", expand=True, padx=(6, 0))

    raw_wrap = ScrolledTreeview(
        fld_in, columns=("ftype", "vanilla", "current"), show="tree headings", selectmode="browse"
    )
    raw_wrap.pack(fill="both", expand=True)
    raw_tree = raw_wrap.tree
    raw_tree.heading("#0", text="字段名", anchor="w")
    raw_tree.heading("ftype", text="类型", anchor="w")
    raw_tree.heading("vanilla", text="原版值", anchor="w")
    raw_tree.heading("current", text="当前值", anchor="w")
    raw_tree.column("#0", width=180, minwidth=120)
    raw_tree.column("ftype", width=78, minwidth=60, stretch=False)
    raw_tree.column("vanilla", width=220, minwidth=120)
    raw_tree.column("current", width=240, minwidth=140)
    raw_tree.tag_configure("changed", foreground=palette["modified"])
    return ref_panel, raw_tree


# Guard dialogs only return decisions. Navigation and writes happen after grab release.
from dataclasses import dataclass
from tkinter import messagebox
import mod_ref_guard as guard
import mod_ref_replace as mrr


@dataclass(frozen=True)
class GuardDecision:
    action: str = "cancel"
    target: mri.RefJumpTarget | None = None
    mute: bool = False


class _GuardDialog(tk.Toplevel):
    def __init__(self, parent, title, headline, hits):
        super().__init__(parent)
        self.withdraw()
        self.title(title)
        try:
            _bg = ttk.Style(self).lookup("TFrame", "background")
            if _bg:
                self.configure(bg=_bg)
        except Exception:
            pass
        self.result = GuardDecision()
        self.hits = hits
        self.offset = 0
        self.groups = {}
        self.mute = tk.BooleanVar(self)
        self.protocol("WM_DELETE_WINDOW", self.destroy)
        self.bind("<Escape>", lambda _: self.destroy())
        self.header = ttk.Label(self, text=headline, padding=12, wraplength=760)
        self.header.pack(fill="x")
        body = ttk.Frame(self)
        body.pack(fill="both", expand=True, padx=12)
        self.tree = ttk.Treeview(body, columns=("field", "layer", "mode"), height=14)
        scroll = ttk.Scrollbar(body, command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True)
        for col, name, width in (("#0", "文件 / 分组 / 对象", 396), ("field", "字段", 140),
                                 ("layer", "来源", 112), ("mode", "类型", 86)):
            self.tree.heading(col, text=name)
            self.tree.column(col, width=width)
        self.tree.bind("<Double-1>", self.jump)
        self.tree.bind("<Return>", self.jump)
        self.more = ttk.Button(self, command=self.load_more)
        self.more.pack()
        self.load_more()
        self.bar = ttk.Frame(self, padding=10)
        self.bar.pack(fill="x")
        self.button("取消", "cancel")
        self.global_btn = self.button("在全局引用中展开", "open_global")

    def button(self, label, action):
        btn = ttk.Button(self.bar, text=label, command=lambda: self.finish(action))
        btn.pack(side="right", padx=4)
        return btn

    def load_more(self):
        stop = min(len(self.hits), self.offset + 100)
        for i in range(self.offset, stop):
            h = self.hits[i]
            group = (h.direction, h.category)
            if group not in self.groups:
                self.groups[group] = self.tree.insert("", "end", open=True,
                    text=("共享 · " if h.direction == "shared" else "引用 · ") + h.category)
            self.tree.insert(self.groups[group], "end", iid=str(i),
                text=f"{h.file_rel} / {h.group} / {h.row_key} #{h.row_idx}",
                values=(h.field, _LAYER_BADGE_TEXT.get(h.source_layer, h.source_layer),
                        "只读" if h.is_readonly_or_dlc else "托管"))
        self.offset = stop
        if stop == len(self.hits):
            self.more.pack_forget()
        else:
            self.more.configure(text=f"加载更多（{stop}/{len(self.hits)}）")

    def finish(self, action, target=None):
        self.result = GuardDecision(action, target, action == "apply" and self.mute.get())
        self.destroy()

    def jump(self, event):
        iid = self.tree.identify_row(event.y) if event.keysym != "Return" else self.tree.focus()
        if iid.isdecimal():
            self.finish("jump", self.hits[int(iid)].jump_target)

    def show(self):
        previous = self.grab_current()
        self.deiconify()
        self.wait_visibility()
        self.grab_set()
        self.wait_window()
        if previous and previous.winfo_exists():
            previous.grab_set()
        return self.result


class ImpactPreviewDialog(_GuardDialog):
    def __init__(self, parent, report):
        self.report = report
        counts = report.summary_counts
        title = f"{report.target} · {counts['fields']} 处字段，影响 {counts['objects']} 个对象"
        super().__init__(parent, "修改影响预览", title, report.impacted_hits)
        self.confirm = self.button("确认应用", "apply")
        if report.is_shared_mutation:
            self.header.configure(foreground="#c04832", text=title + "\n" + "  ".join(
                a.title + ("（" + a.fork_blocked_reason + "）" if a.fork_blocked_reason else "")
                for a in report.shared_alerts))
            self.fork_button = self.button("创建独立副本并应用", "fork_and_apply")
            if not all(a.fork_supported for a in report.shared_alerts):
                self.fork_button.configure(state="disabled")
        elif report.can_mute:
            ttk.Checkbutton(self.bar, text="本次会话不再提示普通引用预览", variable=self.mute).pack(side="left")


class DeleteDependencyDialog(_GuardDialog):
    def __init__(self, parent, report):
        blocked = bool(report.managed_blockers or report.scan_failed)
        title = "必须先解除托管引用" if blocked else "高危：强制删除可能导致只读文件断链"
        super().__init__(parent, "删除依赖检查", f"{report.target} · {title}",
                         report.managed_blockers + report.readonly_warnings)
        self.header.configure(foreground="#c04832", text=self.header.cget("text") + "\n" + "\n".join(report.unknown))
        self.accept = tk.BooleanVar(self)
        self.delete = self.button("禁止删除" if blocked else "强制删除", "delete")
        self.delete.configure(state="disabled")
        self.batch_replace_btn = None
        if (
            bool(report.managed_blockers)
            and not report.scan_failed
            and mri._entity_type_of(report.target) in mrr.SUPPORTED_ENTITY_TYPES
        ):
            self.batch_replace_btn = self.button("批量替换/解除这些引用…", "batch_replace")
        if not blocked:
            ttk.Checkbutton(self.bar, text="我已了解只读文件可能断链，仍强制删除",
                variable=self.accept, command=lambda: self.delete.configure(
                    state="normal" if self.accept.get() else "disabled")).pack(side="left")


class SharedTemplateBanner(ttk.Frame):
    def __init__(self, parent, editor=None):
        super().__init__(parent, padding=(8, 2))
        self.on_jump = None
        self.editor = editor
        self.owner = ""
        self.alerts = ()
        self.label = ttk.Label(self, style="Muted.TLabel")
        self.label.pack(side="left", fill="x", expand=True)
        self.actions = ttk.Frame(self)
        self.actions.pack(side="right")

    def refresh(self, snapshot, owner):
        self.owner = owner
        for btn in self.actions.winfo_children():
            btn.destroy()
        self.alerts = guard.analyze_shared_templates(snapshot, owner) if snapshot and owner else ()
        self.label.configure(text=("⚠ " + "   ·   ".join(a.title for a in self.alerts)) if self.alerts else "")
        if not self.alerts:
            return
        ttk.Button(self.actions, text="查看共享对象", command=self.details).pack(side="right")
        if self.editor and owner.startswith(("IID_", "SID_", "PID_")) and hasattr(self.editor, "_notify_data_changed"):
            for a in self.alerts:
                if a.template_key.kind == "msbt_label" and a.fork_supported and not hasattr(self.editor, "_cur_stage"):
                    ttk.Button(self.actions, text="独立名称" if a.field == "名前" else "独立说明",
                               command=lambda alert=a: self.fork(alert)).pack(side="right")

    def details(self):
        host = getattr(self.editor, "impact_guard_host", None)
        win = tk.Toplevel(self)
        win.title(self.owner + " · 共享对象")
        _style = ttk.Style(self)
        _bg = _style.lookup("TFrame", "background") or ""
        _fg = _style.lookup("TLabel", "foreground") or ""
        _sel = _style.lookup("Treeview", "selectbackground") or ""
        if _bg:
            try:
                win.configure(bg=_bg)
            except Exception:
                pass
        tabs = ttk.Notebook(win)
        tabs.pack(fill="both", expand=True)
        for a in self.alerts:
            lb_kw = {"width": 84, "height": 18}
            if _bg:
                lb_kw["bg"] = _bg
            if _fg:
                lb_kw["fg"] = _fg
            if _sel:
                lb_kw["selectbackground"] = _sel
            box = tk.Listbox(tabs, **lb_kw)
            tabs.add(box, text=a.field)
            box.insert("end", *(h.label for h in a.other_users))
            def jump(_, box=box, hits=a.other_users):
                if box.curselection():
                    hit = hits[box.curselection()[0]]
                    win.destroy()
                    if host:
                        host.open_reference_target(hit.jump_target)
                    elif self.on_jump:
                        self.on_jump(hit.jump_target)
            box.bind("<Double-1>", jump)

    def fork(self, alert):
        ed = self.editor
        if ed.has_unapplied_draft():
            messagebox.showinfo("提示", "请通过应用修改中的独立副本操作保留草稿，或先处理当前草稿。", parent=ed)
            return
        try:
            host = ed.impact_guard_host
            snap = host.ensure_fresh_guard_snapshot()
            current = guard.analyze_shared_templates(snap, self.owner)
            if alert not in current:
                raise ValueError("绑定已变化，请重新选择")
            kind = {"IID": "item", "SID": "skill", "PID": "person"}[self.owner[:3]]
            guard.fork_and_apply(ed.session, lambda s: getattr(s, f"fork_{kind}_text_label")(self.owner, alert.field),
                                 verify=lambda: host.ensure_fresh_guard_snapshot(expected=snap))
            if kind == "item":
                ed._populate_item_form(ed._cur_item_idx)
            elif kind == "skill":
                ed._populate_skill_form(ed._cur_skill_idx)
            else:
                ed._populate_person_form(self.owner)
            ed._update_dirty_lbl()
            ed._notify_data_changed()
        except Exception as exc:
            messagebox.showerror("创建独立副本失败", str(exc), parent=ed)


def show_shared(editor, owner):
    host = getattr(editor, "impact_guard_host", None)
    if host:
        mgr = host.get_ref_index_manager()
        editor.shared_banner.refresh(mgr.snapshot, owner)
        if mgr.snapshot is None and not host._ref_building:
            host.request_ref_index_build()


def _decision(editor, snap, report, *, deleting=False):
    host = editor.impact_guard_host
    if deleting:
        decision = DeleteDependencyDialog(editor, report).show()
    elif report.impacted_hits and not (report.can_mute and host._mute_normal_impact_preview):
        decision = ImpactPreviewDialog(editor, report).show()
    else:
        decision = GuardDecision("apply")
    if decision.action == "jump":
        host.open_reference_target(decision.target)
    elif decision.action == "batch_replace" and deleting:
        if hasattr(host, "open_batch_replace_dialog"):
            host.open_batch_replace_dialog(report.target, initial_mode="clear", from_delete=True)
    elif decision.action == "open_global":
        host.open_global_ref_query(report.target)
        browser = getattr(host, "_ref_query_frame", None)
        if browser and (report.target not in snap.entities or (not deleting and report.shared_alerts)):
            hits = (report.managed_blockers + report.readonly_warnings if deleting else report.impacted_hits)
            browser.show_guard_hits(report.target, hits)
    elif decision.action in ("apply", "fork_and_apply", "delete"):
        host.ensure_fresh_guard_snapshot(expected=snap)
        if decision.mute and not deleting and report.can_mute:
            host.set_impact_mute(True)
        return decision.action
    return "cancel"


def guarded_delete(editor, target, method, arg):
    host = getattr(editor, "impact_guard_host", None)
    if not host:
        getattr(editor.session, method)(arg)
        return True
    try:
        snap = host.ensure_fresh_guard_snapshot()
    except Exception as exc:
        problem = guard.DeleteReport(target, (), (), (str(exc),), scan_failed=True)
        DeleteDependencyDialog(editor, problem).show()
        return False
    support = method == "delete_added_support_group"
    report = guard.check_delete_dependencies(snap, target, support=support)
    allow = False
    if report.managed_blockers or report.readonly_warnings or report.unknown:
        if _decision(editor, snap, report, deleting=True) != "delete":
            return False
        allow = True
    report.require_allowed(allow)
    host.ensure_fresh_guard_snapshot(expected=snap)
    guard.delete_with_guard(editor.session, snap, target, method, arg, allow_readonly_refs=allow)
    return True


@dataclass
class EditOutcome:
    value: Any
    binding: str | None = None


def guarded_edit(editor, owner, operation, *, template=None):
    """Validate on a detached session. Cancellation never writes or refreshes the form."""
    host = getattr(editor, "impact_guard_host", None)
    session = editor.session
    if not host:
        if template and template.kind == "person_growth_list":
            return EditOutcome(guard.fork_and_apply(session, operation))
        return EditOutcome(operation(session))
    try:
        snap = host.ensure_fresh_guard_snapshot()
        trial = guard.working_copy(session)
        value = operation(trial)
        if isinstance(owner, (tuple, list)):
            reports = [guard.edit_report(snap, session, trial, jid) for jid in owner]
            report = guard.ModifyImpactReport(owner[0], (), tuple(
                h for part in reports for h in part.impacted_hits), False)
        else:
            report = guard.edit_report(snap, session, trial, owner or "", template)
        action = _decision(editor, snap, report)
        if action == "cancel":
            return None
        binding = None
        if action == "fork_and_apply":
            binding = guard.isolate_edits(session, trial, report)
        host.ensure_fresh_guard_snapshot(expected=snap)
        if session is not editor.session:
            raise ValueError("编辑会话已切换")
        if action == "apply" and not template and isinstance(owner, str) and owner.startswith(("IID_", "SID_", "LID_")):
            # Linked editors retain references to individual item/skill rows.
            # Replay only this already validated, single-row change in place,
            # with full snapshot rollback on any unexpected error.
            backup = guard.working_copy(session)
            try:
                value = operation(session)
            except BaseException:
                vars(session).update(vars(backup))
                raise
        else:
            vars(session).update(vars(trial))
        if binding and template.kind == "person_growth_list":
            editor._pvar("成長リスト").set(binding)
            editor._refresh_glid_combobox()
            if hasattr(editor, "sync_person_field_snapshot"):
                editor.sync_person_field_snapshot("成長リスト", binding)
        elif binding and template.kind == "job_support":
            editor._refresh_static_comboboxes()
            editor._sync_fields_to_widgets(["支援効果"])
            if hasattr(editor, "_sup_bind_var"):
                editor._sup_bind_var.set(binding)
            if hasattr(editor, "_update_support_bind_hint"):
                editor._update_support_bind_hint(binding)
        host.notify_editor_data_changed()
        return EditOutcome(value, binding)
    except Exception as exc:
        messagebox.showerror("修改未应用", str(exc), parent=editor)
        return None


def guard_map_person(editor, row, changes):
    if not any(row.values.get(k) != v for k, v in changes.items()):
        return True
    host = getattr(editor, "impact_guard_host", None)
    if not host:
        return True
    try:
        snap = host.ensure_fresh_guard_snapshot()
        report = guard.build_modify_impact_report(snap, row.key, changes)
        return _decision(editor, snap, report) == "apply" and editor._cur_person is row
    except Exception as exc:
        messagebox.showerror("地图模板修改未应用", str(exc), parent=editor)
        return False


def guard_map_batch(editor, stage_ids, stat_add, stat_scale):
    """Preview the preset's Person.bin changes without touching live units or dirty flags."""
    host = getattr(editor, "impact_guard_host", None)
    if not host or (not stat_add and abs(stat_scale - 1.0) <= 1e-6):
        return True
    import copy
    try:
        session = editor.session
        snap = host.ensure_fresh_guard_snapshot()
        trial = copy.copy(session)
        for name in ("_cur_bins", "_base_bins", "_van_bins", "_dirty_bins", "_bin_revs"):
            setattr(trial, name, getattr(session, name).copy())
        # No level or drop changes in this trial. Only the Person rows can be written.
        before = trial._load_bin("Person.bin")
        after = trial._cur_bins["Person.bin"] = copy.deepcopy(before)
        trial.apply_preset(stage_ids, stat_add=stat_add, stat_scale=stat_scale)
        reports = [guard.build_modify_impact_report(snap, old.key, ("stats",))
                   for old, new in zip(before.table("個人").rows, after.table("個人").rows)
                   if old.values != new.values]
        if not reports:
            return True
        report = guard.ModifyImpactReport(f"地图批量修改 · {len(reports)} 个角色", (),
            tuple(hit for part in reports for hit in part.impacted_hits), False)
        return _decision(editor, snap, report) == "apply" and editor.session is session
    except Exception as exc:
        messagebox.showerror("地图批量修改未应用", str(exc), parent=editor)
        return False


# ---------------------------------------------------------------------------
# Phase 3: Batch replace / unlink preview & selection dialog
# ---------------------------------------------------------------------------

_CHK_ON = "☑"
_CHK_OFF = "☐"
_CHK_PART = "◐"
_CHK_SUB = "⊘"


@dataclass(frozen=True)
class BatchReplaceDialogDecision:
    action: str = "cancel"  # "cancel" | "execute" | "jump"
    plan: mrr.BatchReplacePlan | None = None
    selected_ids: tuple[str, ...] = ()
    jump_target: mri.RefJumpTarget | None = None


class BatchReplaceDialog(tk.Toplevel):
    """Modal preview & selective confirmation dialog for controlled batch replace/clear."""

    def __init__(
        self,
        parent: tk.Misc,
        manager: mri.GlobalRefIndexManager,
        source_id: str,
        *,
        snapshot: mri.GlobalRefSnapshot | None = None,
        initial_mode: str = "replace",
        initial_target_id: str = "",
        palette: dict[str, str] | None = None,
    ) -> None:
        super().__init__(parent)
        self.withdraw()
        self.title("受控批量替换 / 解除引用")
        self.geometry("1040x720")
        self.minsize(820, 560)
        self._palette = dict(palette or {})
        try:
            _bg = self._palette.get("bg") or ttk.Style(self).lookup("TFrame", "background")
            if _bg:
                self.configure(bg=_bg)
        except Exception:
            pass

        self._manager = manager
        self.source_id = source_id
        self.source_type = mri._entity_type_of(source_id)
        self._snapshot = snapshot if snapshot is not None else manager.snapshot
        self.plan: mrr.BatchReplacePlan | None = None
        self.result = BatchReplaceDialogDecision()

        self._mode_var = tk.StringVar(self, value=initial_mode if initial_mode in ("replace", "clear") else "replace")
        self._target_search_var = tk.StringVar(self)
        self._target_display_var = tk.StringVar(self)
        self._target_candidates: list[tuple[str, str]] = []  # [(entity_id, display)]
        self._display_to_id: dict[str, str] = {}
        self._selected_target_id: str = initial_target_id

        self._selected_ids: set[str] = set()
        self._item_by_id: dict[str, mrr.BatchReplaceItem] = {}
        self._node_to_item_ids: dict[str, list[str]] = {}
        self._item_id_to_iid: dict[str, str] = {}
        self._manual_by_iid: dict[str, mrr.BlockedReplaceItem] = {}
        self._suppress_target_trace = False

        self.protocol("WM_DELETE_WINDOW", self.destroy)
        self.bind("<Escape>", lambda _e: self.destroy())

        self._build_ui()
        self._populate_target_candidates()
        if initial_target_id:
            self.select_target_id(initial_target_id)
        self._rebuild_plan()

        self._target_search_var.trace_add("write", lambda *_a: self._filter_target_combo())

    def _build_ui(self) -> None:
        src_name = self._snapshot.resolve_name(self.source_id) if self._snapshot else self.source_id
        top = ttk.Frame(self, padding=(12, 10, 12, 6))
        top.pack(fill="x")
        self._src_lbl = ttk.Label(
            top,
            text=f"源实体：{src_name} ({self.source_id})  ·  类型 {self.source_type}",
            style="SectionTitle.TLabel",
        )
        self._src_lbl.pack(anchor="w")

        ctrl = ttk.Frame(top)
        ctrl.pack(fill="x", pady=(6, 0))
        self._rb_replace = ttk.Radiobutton(
            ctrl,
            text="替换为目标 ID",
            value="replace",
            variable=self._mode_var,
            command=self._on_mode_changed,
        )
        self._rb_replace.pack(side="left")
        self._rb_clear = ttk.Radiobutton(
            ctrl,
            text="批量解除/清空可选引用",
            value="clear",
            variable=self._mode_var,
            command=self._on_mode_changed,
        )
        self._rb_clear.pack(side="left", padx=(14, 18))

        ttk.Label(ctrl, text="筛选目标:").pack(side="left")
        self._target_search_entry = ttk.Entry(ctrl, textvariable=self._target_search_var, width=18)
        self._target_search_entry.pack(side="left", padx=(4, 8))

        ttk.Label(ctrl, text="目标:").pack(side="left")
        self._target_combo = ttk.Combobox(ctrl, textvariable=self._target_display_var, state="readonly", width=36)
        self._target_combo.pack(side="left", padx=(4, 0), fill="x", expand=True)
        self._target_combo.bind("<<ComboboxSelected>>", self._on_target_selected)

        self._err_lbl = ttk.Label(top, text="", foreground="#c04832", wraplength=980)
        self._err_lbl.pack(anchor="w", pady=(4, 0))
        self._warn_lbl = ttk.Label(top, text="", foreground="#c97a16", wraplength=980)
        self._warn_lbl.pack(anchor="w", pady=(2, 0))

        # Paned upper (checkable auto replace) / lower (grayed manual/blocked)
        paned = ttk.PanedWindow(self, orient="vertical")
        paned.pack(fill="both", expand=True, padx=12, pady=(4, 6))

        upper = ttk.Frame(paned)
        paned.add(upper, weight=3)
        ubar = ttk.Frame(upper)
        ubar.pack(fill="x", pady=(0, 4))
        self._auto_title_lbl = ttk.Label(ubar, text="可自动处理项（0）", style="SectionTitle.TLabel")
        self._auto_title_lbl.pack(side="left")
        ttk.Button(ubar, text="反选", command=self._invert_selection).pack(side="right", padx=(4, 0))
        ttk.Button(ubar, text="全不选", command=self._select_none).pack(side="right", padx=(4, 0))
        ttk.Button(ubar, text="全选", command=self._select_all).pack(side="right")

        awrap = ScrolledTreeview(
            upper,
            columns=("layer", "change", "note"),
            show="tree headings",
            selectmode="browse",
        )
        awrap.pack(fill="both", expand=True)
        self.auto_tree = awrap.tree
        self.auto_tree.heading("#0", text="文件 / 分组 / 位置（点击勾选）", anchor="w")
        self.auto_tree.heading("layer", text="来源", anchor="w")
        self.auto_tree.heading("change", text="改前值 → 改后值", anchor="w")
        self.auto_tree.heading("note", text="联动备注", anchor="w")
        self.auto_tree.column("#0", width=360, minwidth=220)
        self.auto_tree.column("layer", width=86, minwidth=68, stretch=False)
        self.auto_tree.column("change", width=310, minwidth=180)
        self.auto_tree.column("note", width=220, minwidth=120)
        self.auto_tree.tag_configure("subsumed", foreground=self._palette.get("muted", "#888888"))
        self.auto_tree.tag_configure("group", foreground=self._palette.get("accent", "#4a8fe7"))
        self.auto_tree.bind("<Button-1>", self._on_auto_click)
        self.auto_tree.bind("<space>", self._on_auto_space)
        self.auto_tree.bind("<Double-1>", self._on_auto_double_click)

        lower = ttk.Frame(paned)
        paned.add(lower, weight=1)
        lbar = ttk.Frame(lower)
        lbar.pack(fill="x", pady=(4, 4))
        self._manual_title_lbl = ttk.Label(lbar, text="不可自动替换 / 需手动处理（0 · 双击跳转）", style="Muted.TLabel")
        self._manual_title_lbl.pack(side="left")

        mwrap = ScrolledTreeview(
            lower,
            columns=("layer", "preview", "reason"),
            show="tree headings",
            selectmode="browse",
        )
        mwrap.pack(fill="both", expand=True)
        self.manual_tree = mwrap.tree
        self.manual_tree.heading("#0", text="位置", anchor="w")
        self.manual_tree.heading("layer", text="来源", anchor="w")
        self.manual_tree.heading("preview", text="值预览", anchor="w")
        self.manual_tree.heading("reason", text="原因", anchor="w")
        self.manual_tree.column("#0", width=320, minwidth=180)
        self.manual_tree.column("layer", width=80, minwidth=64, stretch=False)
        self.manual_tree.column("preview", width=200, minwidth=120)
        self.manual_tree.column("reason", width=380, minwidth=200)
        self.manual_tree.tag_configure("manual", foreground=self._palette.get("muted", "#888888"))
        self.manual_tree.bind("<Double-1>", self._on_manual_jump)
        self.manual_tree.bind("<Return>", self._on_manual_jump)

        # Bottom summary & action bar
        bot = ttk.Frame(self, padding=(12, 6, 12, 12))
        bot.pack(fill="x")
        self._summary_lbl = ttk.Label(
            bot,
            text="实际操作数: 0  |  受影响引用数: 0  |  涉及文件: 0  |  手动处理: 0",
        )
        self._summary_lbl.pack(side="left")

        self.execute_btn = ttk.Button(
            bot,
            text="执行批量替换",
            style="Accent.TButton",
            command=self._on_execute,
            state="disabled",
        )
        self.execute_btn.pack(side="right", padx=(6, 0))
        self.cancel_btn = ttk.Button(bot, text="取消", command=self.destroy)
        self.cancel_btn.pack(side="right")

    def _populate_target_candidates(self) -> None:
        self._target_candidates.clear()
        self._display_to_id.clear()
        if self._snapshot is None:
            return
        sessions = self._manager._session_provider() if self._manager._session_provider else mri.LoadedSessionsSnapshot()
        recs = self._snapshot.search_entities("", self.source_type, limit=10000)
        for rec in recs:
            eid = rec.entity_id
            if eid == self.source_id or mri._is_sentinel(eid):
                continue
            if mrr._is_deleted_in_session(sessions, eid):
                continue
            disp = f"{rec.name_zh} ({eid})" if rec.name_zh and rec.name_zh != eid else eid
            self._target_candidates.append((eid, disp))
            self._display_to_id[disp] = eid
        self._filter_target_combo()

    def _filter_target_combo(self) -> None:
        q = self._target_search_var.get().strip().lower()
        parts = [p for p in q.split() if p]
        filtered = [
            disp for eid, disp in self._target_candidates
            if not parts or all(p in disp.lower() for p in parts)
        ]
        self._target_combo.configure(values=filtered)
        cur_disp = self._target_display_var.get()
        if cur_disp and cur_disp not in filtered and not parts:
            self._target_display_var.set("")

    def select_target_id(self, target_id: str) -> bool:
        """Select a target ID programmatically (also used by automated UI tests)."""
        self._selected_target_id = target_id
        for eid, disp in self._target_candidates:
            if eid == target_id:
                self._target_display_var.set(disp)
                self._rebuild_plan()
                return True
        return False

    def _on_mode_changed(self) -> None:
        is_replace = self._mode_var.get() == "replace"
        state = "normal" if is_replace else "disabled"
        cb_state = "readonly" if is_replace else "disabled"
        self._target_search_entry.configure(state=state)
        self._target_combo.configure(state=cb_state)
        self.execute_btn.configure(text="执行批量替换" if is_replace else "执行批量解除")
        self._rebuild_plan()

    def _on_target_selected(self, _e=None) -> None:
        disp = self._target_display_var.get()
        self._selected_target_id = self._display_to_id.get(disp, "")
        self._rebuild_plan()

    def _rebuild_plan(self) -> None:
        mode = self._mode_var.get()
        is_replace = mode == "replace"
        self._target_search_entry.configure(state="normal" if is_replace else "disabled")
        self._target_combo.configure(state="readonly" if is_replace else "disabled")
        self.execute_btn.configure(text="执行批量替换" if is_replace else "执行批量解除")

        self.auto_tree.delete(*self.auto_tree.get_children())
        self.manual_tree.delete(*self.manual_tree.get_children())
        self._item_by_id.clear()
        self._node_to_item_ids.clear()
        self._item_id_to_iid.clear()
        self._manual_by_iid.clear()
        self._selected_ids.clear()
        self._err_lbl.configure(text="")
        self._warn_lbl.configure(text="")

        ro_warnings: tuple[str, ...] = ()
        if self._snapshot is not None:
            try:
                ro_warnings = guard.scan_issues(self._snapshot)
            except Exception as exc:
                self.plan = None
                self._err_lbl.configure(text=str(exc))
                self._auto_title_lbl.configure(text="可自动处理项（托管文件扫描失败，已阻断）")
                self._manual_title_lbl.configure(text="不可自动替换 / 需手动处理（0）")
                self._update_summary()
                return

        def _apply_warn_banner(warns: tuple[str, ...]) -> None:
            if not warns:
                self._warn_lbl.configure(text="")
                return
            shown = "\n".join(f"• {w}" for w in warns[:4])
            tail = f"\n…共 {len(warns)} 条只读文件扫描警告" if len(warns) > 4 else ""
            self._warn_lbl.configure(
                text=f"⚠ 存在只读文件扫描失败，引用统计可能不完整（托管范围已校验）：\n{shown}{tail}"
            )

        target_id = self._selected_target_id if is_replace else ""
        if is_replace and not target_id:
            self.plan = None
            _apply_warn_banner(ro_warnings)
            self._auto_title_lbl.configure(text="可自动处理项（请先选择替换目标）")
            self._manual_title_lbl.configure(text="不可自动替换 / 需手动处理（0）")
            self._update_summary()
            return

        try:
            self.plan = mrr.build_batch_replace_plan(
                self._manager,
                self.source_id,
                target_id,
                mode,
                snapshot=self._snapshot,
            )
        except Exception as exc:
            self.plan = None
            _apply_warn_banner(ro_warnings)
            self._err_lbl.configure(text=str(exc))
            self._auto_title_lbl.configure(text="可自动处理项（无法生成计划）")
            self._manual_title_lbl.configure(text="不可自动替换 / 需手动处理（0）")
            self._update_summary()
            return

        _apply_warn_banner(self.plan.warnings)

        # Default select all non-subsumed auto items
        for it in self.plan.items:
            self._item_by_id[it.item_id] = it
            self._selected_ids.add(it.item_id)

        # Detect duplicate-named groups within the same (file_rel, table, group)
        dup_group_keys: dict[tuple[str, str, str], set[int | None]] = defaultdict(set)
        for it in self.plan.items:
            dup_group_keys[(it.file_rel, it.table, it.group)].add(it.group_idx)

        # Build hierarchy: File -> Group/Table -> Item
        by_file: dict[str, dict[str, list[mrr.BatchReplaceItem]]] = defaultdict(lambda: defaultdict(list))
        for it in self.plan.items:
            if it.group:
                if (it.jump_ambiguous_group or len(dup_group_keys[(it.file_rel, it.table, it.group)]) > 1) and it.group_idx is not None:
                    gkey = f"{it.table} / {it.group} [#{it.group_idx}]"
                else:
                    gkey = f"{it.table} / {it.group}"
            else:
                gkey = it.table
            by_file[it.file_rel][gkey].append(it)

        f_seq = 0
        for frel in sorted(by_file.keys()):
            f_iid = f"F:{f_seq}"
            f_seq += 1
            f_ids: list[str] = []
            self.auto_tree.insert("", "end", iid=f_iid, text=frel, values=("", "", ""), tags=("group",), open=True)
            g_seq = 0
            for gkey in sorted(by_file[frel].keys()):
                g_iid = f"G:{f_seq}:{g_seq}"
                g_seq += 1
                g_items = by_file[frel][gkey]
                g_ids = [it.item_id for it in g_items]
                f_ids.extend(g_ids)
                self._node_to_item_ids[g_iid] = g_ids
                self.auto_tree.insert(f_iid, "end", iid=g_iid, text=gkey, values=("", "", ""), tags=("group",), open=True)
                for it in g_items:
                    r_iid = f"I:{len(self._item_id_to_iid)}"
                    self._item_id_to_iid[it.item_id] = r_iid
                    self._node_to_item_ids[r_iid] = [it.item_id]
                    loc_txt = f"{it.row_key or f'#{it.row_idx}'} · {it.field}"
                    self.auto_tree.insert(
                        g_iid,
                        "end",
                        iid=r_iid,
                        text=loc_txt,
                        values=(
                            _LAYER_BADGE_TEXT.get(it.source_layer, it.source_layer).strip("[]"),
                            f"{it.before_preview} → {it.after_preview}",
                            it.paired_note,
                        ),
                    )
            self._node_to_item_ids[f_iid] = f_ids

        for idx, b in enumerate(self.plan.blocked_or_manual):
            m_iid = f"M:{idx}"
            self._manual_by_iid[m_iid] = b
            self.manual_tree.insert(
                "",
                "end",
                iid=m_iid,
                text=b.label,
                values=(
                    _LAYER_BADGE_TEXT.get(b.source_layer, b.source_layer).strip("[]"),
                    b.value_preview,
                    b.reason,
                ),
                tags=("manual",),
            )

        self._auto_title_lbl.configure(text=f"可自动处理项（{len(self.plan.items)}）")
        self._manual_title_lbl.configure(text=f"不可自动替换 / 需手动处理（{len(self.plan.blocked_or_manual)} · 双击跳转）")
        self._refresh_check_visuals()
        self._update_summary()

    def _active_remove_ids(self) -> set[str]:
        return {
            iid for iid in self._selected_ids
            if iid in self._item_by_id and self._item_by_id[iid].action_kind == "remove_row"
        }

    def _refresh_check_visuals(self) -> None:
        if self.plan is None:
            return
        active_removes = self._active_remove_ids()
        for it in self.plan.items:
            r_iid = self._item_id_to_iid[it.item_id]
            loc_txt = f"{it.row_key or f'#{it.row_idx}'} · {it.field}"
            is_sub = bool(it.subsumed_by_item_id and it.subsumed_by_item_id in active_removes)
            if is_sub:
                self.auto_tree.item(r_iid, text=f"{_CHK_SUB} {loc_txt}", tags=("subsumed",))
                self.auto_tree.set(r_iid, "note", it.paired_note)
            else:
                mark = _CHK_ON if it.item_id in self._selected_ids else _CHK_OFF
                self.auto_tree.item(r_iid, text=f"{mark} {loc_txt}", tags=())
                clean_note = it.paired_note.replace(" · 已被整行删除包含", "").replace("已被整行删除包含", "")
                self.auto_tree.set(r_iid, "note", clean_note)

        # Group & File aggregate checkboxes
        for node_iid, ids in self._node_to_item_ids.items():
            if node_iid.startswith("I:"):
                continue
            elig = [
                i for i in ids
                if not (self._item_by_id[i].subsumed_by_item_id in active_removes)
            ]
            if not elig:
                mark = _CHK_SUB
            else:
                cnt = sum(1 for i in elig if i in self._selected_ids)
                mark = _CHK_ON if cnt == len(elig) else (_CHK_OFF if cnt == 0 else _CHK_PART)
            base_txt = self.auto_tree.item(node_iid, "text")
            for g in (_CHK_ON, _CHK_OFF, _CHK_PART, _CHK_SUB):
                if base_txt.startswith(g + " "):
                    base_txt = base_txt[2:]
                    break
            self.auto_tree.item(node_iid, text=f"{mark} {base_txt}")

    def _update_summary(self) -> None:
        if self.plan is None:
            self._summary_lbl.configure(text="实际操作数: 0  |  受影响引用数: 0  |  涉及文件: 0  |  手动处理: 0")
            self.execute_btn.configure(state="disabled")
            return
        sel = mrr.resolve_selection_summary(self.plan, self._selected_ids)
        warn_part = (
            f"  |  ⚠ 只读扫描警告: {len(self.plan.warnings)} 条（统计可能不完整）"
            if self.plan.warnings
            else ""
        )
        self._summary_lbl.configure(
            text=(
                f"实际操作数: {sel.operation_count}  |  受影响引用数: {sel.affected_ref_count}"
                + (f"（含整行删除包含 {sel.subsumed_count} 处）" if sel.subsumed_count else "")
                + f"  |  涉及文件: {sel.file_count}  |  手动处理: {len(self.plan.blocked_or_manual)}"
                + warn_part
            )
        )
        self.execute_btn.configure(state="normal" if sel.operation_count > 0 else "disabled")

    def toggle_node(self, node_iid: str) -> None:
        """Toggle check state for a file, group, or row item (respecting remove_row subsumption)."""
        if self.plan is None:
            return
        ids = self._node_to_item_ids.get(node_iid)
        if not ids:
            return
        active_removes = self._active_remove_ids()
        if node_iid.startswith("I:"):
            iid = ids[0]
            it = self._item_by_id[iid]
            if it.subsumed_by_item_id and it.subsumed_by_item_id in active_removes:
                # Disabled while same-row remove_row is checked
                return
            if iid in self._selected_ids:
                self._selected_ids.remove(iid)
            else:
                self._selected_ids.add(iid)
        else:
            # First toggle non-subsumed remove_row & ordinary items cleanly
            all_on = all(i in self._selected_ids for i in ids if not (self._item_by_id[i].subsumed_by_item_id in active_removes))
            for i in ids:
                if all_on:
                    self._selected_ids.discard(i)
                else:
                    self._selected_ids.add(i)
        self._refresh_check_visuals()
        self._update_summary()

    def _on_auto_click(self, event: tk.Event) -> None:
        elem = self.auto_tree.identify_element(event.x, event.y)
        if elem in ("Treeitem.indicator",):
            return
        iid = self.auto_tree.identify_row(event.y)
        if iid:
            self.toggle_node(iid)

    def _on_auto_space(self, _e=None) -> None:
        iid = self.auto_tree.focus()
        if iid:
            self.toggle_node(iid)

    def _ambiguous_group_jump_message(
        self,
        *,
        file_rel: str,
        table: str,
        group: str,
        group_idx: int | None,
        row_idx: int | None,
        row_key: str,
        field: str,
    ) -> str:
        gidx_txt = f"#{group_idx}" if group_idx is not None else "未知（存在多组歧义）"
        row_txt = f"#{row_idx}" if row_idx is not None else "未知"
        if row_key:
            row_txt = f"{row_txt}（{row_key}）"
        return (
            "该目标所在的表存在多个同名分组，当前编辑器无法唯一定位，"
            "已保守阻止直接跳转以避免定位到错误分组。\n\n"
            f"• 文件：{file_rel}\n"
            f"• 表 / 组名：{table} / {group}\n"
            f"• 分组序号：{gidx_txt}\n"
            f"• 行号：{row_txt}\n"
            f"• 字段：{field}"
        )

    def jump_auto_item(self, node_iid: str) -> bool:
        """Jump from an auto-tree row item; blocks ambiguous duplicate-named groups."""
        if not node_iid or not node_iid.startswith("I:"):
            return False
        ids = self._node_to_item_ids.get(node_iid)
        if not ids:
            return False
        it = self._item_by_id[ids[0]]
        if it.jump_ambiguous_group:
            messagebox.showwarning(
                "同名分组无法唯一定位",
                self._ambiguous_group_jump_message(
                    file_rel=it.file_rel,
                    table=it.table,
                    group=it.group,
                    group_idx=it.group_idx,
                    row_idx=it.row_idx,
                    row_key=it.row_key,
                    field=it.field,
                ),
                parent=self,
            )
            return False
        if messagebox.askyesno(
            "确认跳转",
            f"关闭批量替换弹窗并跳转到：\n{it.label}？",
            parent=self,
        ):
            self.result = BatchReplaceDialogDecision("jump", self.plan, (), it.jump_target)
            self.destroy()
            return True
        return False

    def jump_manual_item(self, node_iid: str) -> bool:
        """Jump from a manual-tree item; blocks ambiguous duplicate-named groups."""
        b = self._manual_by_iid.get(node_iid)
        if b is None:
            return False
        if b.jump_ambiguous_group:
            messagebox.showwarning(
                "同名分组无法唯一定位",
                self._ambiguous_group_jump_message(
                    file_rel=b.file_rel,
                    table=b.table,
                    group=b.group,
                    group_idx=b.group_idx,
                    row_idx=b.row_idx,
                    row_key=b.row_key,
                    field=b.field,
                ),
                parent=self,
            )
            return False
        self.result = BatchReplaceDialogDecision("jump", self.plan, (), b.jump_target)
        self.destroy()
        return True

    def _on_auto_double_click(self, event: tk.Event) -> None:
        iid = self.auto_tree.identify_row(event.y)
        self.jump_auto_item(iid)

    def _on_manual_jump(self, event: tk.Event) -> None:
        iid = self.manual_tree.identify_row(event.y) if getattr(event, "keysym", "") != "Return" else self.manual_tree.focus()
        self.jump_manual_item(iid)

    def _select_all(self) -> None:
        if self.plan is None:
            return
        self._selected_ids = {it.item_id for it in self.plan.items}
        self._refresh_check_visuals()
        self._update_summary()

    def _select_none(self) -> None:
        self._selected_ids.clear()
        self._refresh_check_visuals()
        self._update_summary()

    def _invert_selection(self) -> None:
        if self.plan is None:
            return
        active_removes = self._active_remove_ids()
        new_sel: set[str] = set()
        for it in self.plan.items:
            if it.subsumed_by_item_id and it.subsumed_by_item_id in active_removes:
                continue
            if it.item_id not in self._selected_ids:
                new_sel.add(it.item_id)
        self._selected_ids = new_sel
        self._refresh_check_visuals()
        self._update_summary()

    def _on_execute(self) -> None:
        if self.plan is None:
            return
        sel = mrr.resolve_selection_summary(self.plan, self._selected_ids)
        if sel.operation_count == 0:
            return
        self.result = BatchReplaceDialogDecision("execute", self.plan, tuple(sorted(self._selected_ids)), None)
        self.destroy()

    def show(self) -> BatchReplaceDialogDecision:
        previous = self.grab_current()
        self.deiconify()
        self.wait_visibility()
        self.grab_set()
        self.wait_window()
        if previous and previous.winfo_exists():
            previous.grab_set()
        return self.result
