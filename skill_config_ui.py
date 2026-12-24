"""skill_config_ui.py - Interactive Tkinter Skill.bin & Skill.msbt.zst browser/editor."""
from __future__ import annotations

import mod_ref_ui as guard_ui

from pathlib import Path
import re
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk
from typing import Any

import game_assets as ga
import gamedata_bin as gb
import item_config as ic
from mod_ref_ui import build_ref_tree_and_raw_tab
from mod_ui_theme import (
    ModernTabs,
    ScrollablePanel,
    ScrolledTreeview,
    SectionCard,
    SegmentedBar,
    build_fonts,
    style_text_widget,
)
from mod_ui_widgets import (
    BaseModEditorFrame,
    ItemPickerDialog,
    SkillPickerDialog,
    TreeThumbHydrator,
    build_entry_grid,
    filter_raw_fields_tree,
    format_code_combo as _format_code_combo,
    parse_code_combo as _parse_code_combo,
    render_icon_preview,
)
import skill_config as skc

_INTERNAL_SKILL_RE = re.compile(r"(^SID_\[e\]|^SID_>|^SID_SC\d+|_SC\d+|^SID_テスト)")


class SkillConfigEditorFrame(BaseModEditorFrame):
    """Full Skill.bin + Skill.msbt.zst browser and editor embedded inside ModViewerApp."""

    _managed_after_attrs = ("_skill_search_after_id",)

    def __init__(
        self,
        master: tk.Misc,
        palette: dict[str, str],
        status_cb,
        *,
        on_session_saved=None,
        romfs_dir: Path | None = None,
        on_romfs_change=None,
        on_open_global_ref=None,
        on_jump_ref=None,
        ref_index_provider=None,
        on_data_changed=None,
    ):
        super().__init__(
            master,
            palette,
            status_cb,
            on_session_saved=on_session_saved,
            on_romfs_change=on_romfs_change,
        )
        self._on_open_global_ref = on_open_global_ref
        self._on_jump_ref = on_jump_ref
        self._ref_index_provider = ref_index_provider
        self._on_data_changed = on_data_changed
        self.session: ic.ItemConfigSession | None = None
        self.asset_resolver = ga.GameAssetResolver(romfs_root=romfs_dir)

        self._subview = tk.StringVar(value="skills")
        self._cur_skill_idx: int | None = None
        self._cur_range_name: str | None = None
        self._cur_range_grid: list[list[int]] = []
        self._cur_blessing_key: str | None = None
        self._syncing_display_bits = False
        self._suppress_icon_trace = False
        self._suppress_select_guard = False
        self._rendered_rev: int = -1
        self._skill_form_snapshot: tuple[Any, ...] | None = None
        self._range_grid_snapshot: tuple[tuple[int, ...], ...] | None = None
        self._blessing_form_snapshot: tuple[Any, ...] | None = None
        self._skill_search_after_id: str | None = None
        self._thumb_hydrator = self._register_hydrator(
            TreeThumbHydrator(
                self,
                lambda: self.skill_tree,
                lambda e: self._load_skill_tree_thumb(e[2], e[3], e[4]),
                is_active=lambda: self.session is not None,
                batch_size=32,
                delay_ms=14,
            )
        )
        self._skill_thumb_refs = self._thumb_hydrator.refs
        self._skill_icon_photo: tk.PhotoImage | None = None
        self._disp_icon_combo: ttk.Combobox | None = None
        self._suppress_search_trace = False
        self._populated_tabs: set[int] = set()
        self._raw_row_iids: dict[str, str] = {}
        self._s_raw_cache: list[tuple[str, str, str, str, bool]] = []
        self._s_raw_q = tk.StringVar()
        self._s_raw_q.trace_add("write", lambda *_a: self._filter_skill_raw_fields())

        self._build_ui()

    def set_romfs_dir(self, romfs_dir: Path | None, *, notify_parent: bool = True) -> None:
        norm = ga.resolve_romfs_root(romfs_dir)
        van_root = self.session.van_gd.parent if self.session else None
        mod_root = self.session.mod_data_root if self.session else None
        self.asset_resolver.set_roots(vanilla_root=van_root, mod_root=mod_root, romfs_root=norm)
        self._skill_thumb_refs.clear()
        self._refresh_icon_combo_values()
        if notify_parent and self._on_romfs_change is not None:
            self._on_romfs_change(norm)
        if self.session:
            src_label = str(self.session.mod_skill_path or self.session.van_skill_path)
            g0_tag = " [g0-data 增量校验模式]" if self.session.is_g0_mod() else ""
            tbl = self.session.skill_table()
            n_rows = len(tbl.rows) if tbl else 0
            icon_info = self.asset_resolver.arc_status_summary(ga.ICON_SKILL_ARC_REL, "Icon_Skill")
            self.source_lbl.configure(text=f"数据源: {src_label}{g0_tag} · 共 {n_rows} 条特技 · {icon_info}")
            keep = f"S:{self._cur_skill_idx}" if self._cur_skill_idx is not None else None
            self._refresh_skill_list(keep_iid=keep)
            if self._cur_skill_idx is not None:
                self._render_skill_icon_preview()

    def set_session(self, session: ic.ItemConfigSession) -> None:
        self.session = session
        self._cur_skill_idx = None
        self._cur_range_name = None
        self._cur_range_grid = []
        self._cur_blessing_key = None
        self._rendered_rev = -1
        self._skill_form_snapshot = None
        self._range_grid_snapshot = None
        self._blessing_form_snapshot = None
        self._populated_tabs.clear()
        self._raw_row_iids.clear()
        self.s_raw_tree.delete(*self.s_raw_tree.get_children())
        self.asset_resolver.set_roots(
            vanilla_root=session.van_gd.parent,
            mod_root=session.mod_data_root,
            romfs_root=self.asset_resolver.romfs_root,
        )
        self._skill_thumb_refs.clear()
        self._refresh_icon_combo_values()

        src_label = str(session.mod_skill_path or session.van_skill_path)
        g0_tag = " [g0-data 增量校验模式]" if session.is_g0_mod() else ""
        tbl = session.skill_table()
        n_rows = len(tbl.rows) if tbl else 0
        icon_info = self.asset_resolver.arc_status_summary(ga.ICON_SKILL_ARC_REL, "Icon_Skill")
        self.source_lbl.configure(text=f"数据源: {src_label}{g0_tag} · 共 {n_rows} 条特技 · {icon_info}")

        self.refresh_all_views(force=True)
        self._set_status(f"Skill.bin 编辑器就绪：共 {n_rows} 条特技")

    def load_session(self, vanilla_root: Path, mod_root: Path | None = None) -> None:
        self.set_session(ic.ItemConfigSession(vanilla_root, mod_root))

    def refresh_all_views(self, *, force: bool = False) -> None:
        if not self.session:
            return
        cur_rev = getattr(self.session, "_session_rev", 0)
        if not force and self._rendered_rev == cur_rev:
            self._update_dirty_lbl()
            return
        if not force and self.has_unapplied_draft():
            self._rendered_rev = cur_rev
            keep = f"S:{self._cur_skill_idx}" if self._cur_skill_idx is not None else None
            self._refresh_skill_list(keep_iid=keep)
            self._refresh_range_list()
            self._refresh_blessing_list()
            self._refresh_dlc_list()
            self._update_dirty_lbl()
            return
        self._rendered_rev = cur_rev
        keep = f"S:{self._cur_skill_idx}" if self._cur_skill_idx is not None else None
        self._refresh_skill_list(keep_iid=keep)
        if self._cur_skill_idx is not None and self.session.skill_table():
            if 0 <= self._cur_skill_idx < len(self.session.skill_table().rows):
                self._populate_skill_form(self._cur_skill_idx)
        self._refresh_range_list()
        self._refresh_blessing_list()
        self._refresh_dlc_list()
        self._update_dirty_lbl()

    def _snapshot_skill_form(self) -> tuple[Any, ...]:
        return (
            tuple(sorted((k, v.get()) for k, v in self.s_vars.items())),
            self._s_name_zh_var.get(),
            self._s_help_zh_text.get("1.0", "end-1c"),
        )

    def _snapshot_range_grid(self) -> tuple[tuple[int, ...], ...]:
        return tuple(tuple(r) for r in self._cur_range_grid)

    def _snapshot_blessing_form(self) -> tuple[Any, ...]:
        return tuple(sorted((k, v.get()) for k, v in self.b_vars.items()))

    def _has_skill_main_draft(self) -> bool:
        return bool(
            self.session
            and self._cur_skill_idx is not None
            and self._skill_form_snapshot is not None
            and self._snapshot_skill_form() != self._skill_form_snapshot
        )

    def has_unapplied_draft(self) -> bool:
        if not self.session:
            return False
        if self._has_skill_main_draft():
            return True
        if self._cur_range_name and self._range_grid_snapshot is not None:
            if self._snapshot_range_grid() != self._range_grid_snapshot:
                return True
        if self._cur_blessing_key and self._blessing_form_snapshot is not None:
            if self._snapshot_blessing_form() != self._blessing_form_snapshot:
                return True
        return False

    def has_unsaved_changes(self) -> bool:
        return bool((self.session and self.session.has_unsaved_changes()) or self.has_unapplied_draft())

    def _guard_skill_switch_draft(self, action_label: str) -> bool:
        if not self._has_skill_main_draft():
            return True
        ans = messagebox.askyesnocancel(
            "存在未应用的表单修改",
            f"当前特技表单有尚未应用的修改。\n"
            f"在「{action_label}」前是否先应用这些修改？\n\n"
            "• 是：先应用当前修改再继续\n"
            "• 否：放弃当前草稿并继续\n"
            "• 取消：留在当前特技",
            parent=self,
        )
        if ans is None:
            return False
        if ans is True and not self._apply_skill_edit():
            return False
        return True

    def select_skill_by_id(self, sid: str) -> bool:
        if not self.session or not sid:
            return False
        tbl = self.session.skill_table()
        if tbl is None:
            return False
        idx = next((i for i, r in enumerate(tbl.rows) if r.key == sid), None)
        if idx is None:
            return False
        if self._cur_skill_idx == idx:
            self._subview.set("skills")
            self._on_subview_change()
            iid = f"S:{idx}"
            if not self.skill_tree.exists(iid):
                self._suppress_search_trace = True
                try:
                    self._skill_cat.set("全部")
                    self._hide_internal.set(False)
                    self._skill_q.set("")
                finally:
                    self._suppress_search_trace = False
                self._refresh_skill_list(keep_iid=iid)
            if self.skill_tree.exists(iid):
                self._suppress_select_guard = True
                try:
                    self.skill_tree.selection_set(iid)
                    self.skill_tree.see(iid)
                finally:
                    self._suppress_select_guard = False
                return True
            return False
        if not self._guard_skill_switch_draft(f"切换至特技 {sid}"):
            return False
        self._subview.set("skills")
        self._on_subview_change()
        iid = f"S:{idx}"
        if not self.skill_tree.exists(iid):
            self._suppress_search_trace = True
            try:
                self._skill_cat.set("全部")
                self._hide_internal.set(False)
                self._skill_q.set("")
            finally:
                self._suppress_search_trace = False
            self._refresh_skill_list(keep_iid=iid)
        if self.skill_tree.exists(iid):
            self._cur_skill_idx = idx
            self._suppress_select_guard = True
            try:
                self.skill_tree.selection_set(iid)
                self.skill_tree.see(iid)
            finally:
                self._suppress_select_guard = False
            self._populate_skill_form(idx)
            return True
        return False

    # ------------------------------------------------------------------ UI Build
    def _notify_data_changed(self) -> None:
        if callable(self._on_data_changed):
            self._on_data_changed()

    def _guard_blessing_switch_draft(self, action_label: str) -> bool:
        if not (
            self.session
            and self._cur_blessing_key
            and self._blessing_form_snapshot is not None
            and self._snapshot_blessing_form() != self._blessing_form_snapshot
        ):
            return True
        ans = messagebox.askyesnocancel(
            "存在未应用的加护修改",
            f"当前神像加护 ({self._cur_blessing_key}) 有尚未应用的修改。\n"
            f"在「{action_label}」前是否先应用这些修改？\n\n"
            "• 是：先应用当前修改再继续\n"
            "• 否：放弃当前草稿并继续\n"
            "• 取消：留在当前条目",
            parent=self,
        )
        if ans is None:
            return False
        if ans is True and not self._apply_blessing_edit():
            return False
        return True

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

    def _on_click_global_ref(self) -> None:
        if self._on_open_global_ref is None or not self.session:
            return
        eid = None
        if self._subview.get() == "blessings" and self._cur_blessing_key:
            bt = self.session.skill_blessing_table()
            row = next((r for r in bt.rows if r.key == self._cur_blessing_key), None) if bt else None
            if row is not None:
                eid = str(row.values.get("レベル１", "") or "") or None
        if not eid and self._cur_skill_idx is not None:
            tbl = self.session.skill_table()
            if tbl is not None and 0 <= self._cur_skill_idx < len(tbl.rows):
                eid = tbl.rows[self._cur_skill_idx].key
        if not eid:
            messagebox.showinfo("提示", "请先选中一个特技条目后再查询全局引用。", parent=self)
            return
        self._on_open_global_ref(eid)

    def on_global_ref_snapshot(self, snapshot: Any) -> None:
        if not self.session or self._cur_skill_idx is None or not hasattr(self, "s_ref_panel"):
            return
        tbl = self.session.skill_table()
        if tbl is not None and 0 <= self._cur_skill_idx < len(tbl.rows):
            sid = tbl.rows[self._cur_skill_idx].key
            if snapshot is None:
                self._populate_local_fallback_skill_refs(sid, note="目录已切换，正在重建全局引用索引（暂显示局部引用）")
                return
            self.s_ref_panel.populate_from_snapshot(sid, snapshot)

    def _populate_local_fallback_skill_refs(self, sid: str, note: str) -> None:
        refs = self.session.find_skill_references(sid)
        self.s_ref_panel.populate_fallback_lines(
            sid,
            [
                ("关联道具/武器/特技书 (Item.bin)", refs["items"]),
                ("关联军团 (Legion.bin)", refs["legions"]),
                ("关联角色 (Person.bin)", refs["persons"]),
                ("被其他特技引用 (Skill.bin)", refs["skills"]),
                ("神像加护 (加護)", refs["blessings"]),
            ],
            note=note,
        )

    def _refresh_inline_skill_refs(self, sid: str) -> None:
        if not hasattr(self, "s_ref_panel") or not self.session:
            return
        snap = self._ref_index_provider() if callable(self._ref_index_provider) else None
        if snap is not None:
            self.s_ref_panel.populate_from_snapshot(sid, snap)
            return
        self._populate_local_fallback_skill_refs(sid, note="正在后台构建全局引用索引（暂显示局部引用）")

    def _build_ui(self) -> None:
        top = ttk.Frame(self, style="Section.TFrame", padding=(12, 8))
        top.pack(fill="x")

        SegmentedBar(
            top,
            self._subview,
            [
                ("skills", "特技/战技主表"),
                ("ranges", "攻击范围矩阵"),
                ("blessings", "神像加护表"),
                ("dlc", "DLC 只读参考"),
            ],
            command=self._on_subview_change,
        ).pack(side="left")

        if self._on_open_global_ref is not None:
            ttk.Button(top, text="查全局引用", style="Small.TButton", command=self._on_click_global_ref).pack(
                side="right", padx=(8, 0)
            )
        self.source_lbl = ttk.Label(top, text="未加载 Skill.bin", style="Muted.TLabel")
        self.source_lbl.pack(side="right")

        self._stack = ttk.Frame(self)
        self._stack.pack(fill="both", expand=True, pady=(8, 0))

        self._skills_pane = ttk.PanedWindow(self._stack, orient="horizontal")
        self._ranges_pane = ttk.PanedWindow(self._stack, orient="horizontal")
        self._blessings_pane = ttk.PanedWindow(self._stack, orient="horizontal")
        self._dlc_pane = ttk.PanedWindow(self._stack, orient="horizontal")

        self._build_skills_pane()
        self._build_ranges_pane()
        self._build_blessings_pane()
        self._build_dlc_pane()
        self._skills_pane.pack(fill="both", expand=True)

        self._build_export_bar()

    def _on_subview_change(self) -> None:
        for pane in (self._skills_pane, self._ranges_pane, self._blessings_pane, self._dlc_pane):
            pane.pack_forget()
        sv = self._subview.get()
        if sv == "skills":
            self._skills_pane.pack(fill="both", expand=True)
        elif sv == "ranges":
            self._ranges_pane.pack(fill="both", expand=True)
        elif sv == "blessings":
            self._blessings_pane.pack(fill="both", expand=True)
        else:
            self._dlc_pane.pack(fill="both", expand=True)

    # ------------------------------------------------------------------ Skills Main Pane
    def _build_skills_pane(self) -> None:
        left = ttk.Frame(self._skills_pane, style="Section.TFrame", padding=10)
        self._skills_pane.add(left, weight=3)

        f1 = ttk.Frame(left, style="Card.TFrame")
        f1.pack(fill="x")
        ttk.Label(f1, text="搜索:", style="Muted.TLabel").pack(side="left")
        self._skill_q = tk.StringVar()
        self._skill_q.trace_add("write", lambda *_a: self._schedule_skill_refresh())
        ttk.Entry(f1, textvariable=self._skill_q).pack(side="left", fill="x", expand=True, padx=(6, 8))

        self._skill_cat = tk.StringVar(value="全部")
        cb = ttk.Combobox(
            f1, textvariable=self._skill_cat, state="readonly", width=16,
            values=skc.SKILL_FILTER_CATEGORIES,
        )
        cb.pack(side="left")
        cb.bind("<<ComboboxSelected>>", lambda _e: self._refresh_skill_list())

        f2 = ttk.Frame(left, style="Card.TFrame")
        f2.pack(fill="x", pady=(6, 8))
        self._hide_internal = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            f2, text="隐藏内部演出([e])/占位/关卡专用", variable=self._hide_internal,
            command=self._refresh_skill_list,
        ).pack(side="left")
        self._skill_count_lbl = ttk.Label(f2, text="", style="Muted.TLabel")
        self._skill_count_lbl.pack(side="right")

        twrap = ScrolledTreeview(
            left, columns=("kind", "stats", "status", "sid"), show="tree headings", selectmode="browse"
        )
        twrap.pack(fill="both", expand=True)
        self.skill_tree = twrap.tree
        self.skill_tree.heading("#0", text="特技名称", anchor="w")
        self.skill_tree.heading("kind", text="分类", anchor="w")
        self.skill_tree.heading("stats", text="攻/耗/射程", anchor="w")
        self.skill_tree.heading("status", text="来源", anchor="w")
        self.skill_tree.heading("sid", text="内部编号", anchor="w")
        self.skill_tree.column("#0", width=135, minwidth=95)
        self.skill_tree.column("kind", width=86, minwidth=65, stretch=False)
        self.skill_tree.column("stats", width=92, minwidth=75, stretch=False)
        self.skill_tree.column("status", width=58, minwidth=50, stretch=False)
        self.skill_tree.column("sid", width=135, minwidth=95)
        self.skill_tree.tag_configure("mod_added", foreground=self.p["added"])
        self.skill_tree.tag_configure("mod_modified", foreground=self.p["modified"])
        self.skill_tree.tag_configure("edited", foreground=self.p.get("edited", "#68b5ff"))
        self.skill_tree.bind("<<TreeviewSelect>>", self._on_skill_select)

        right = ttk.Frame(self._skills_pane, style="Section.TFrame", padding=10)
        self._skills_pane.add(right, weight=5)
        self._skills_sash_set = False
        self._skills_pane.bind("<Configure>", self._init_skills_sash, add="+")

        hdr = ttk.Frame(right, style="Card.TFrame")
        hdr.pack(fill="x", pady=(0, 6))
        self._skill_icon_canvas = tk.Canvas(
            hdr,
            width=48,
            height=48,
            bg=self.p.get("canvas_bg", self.p["card"]),
            highlightthickness=1,
            highlightbackground=self.p["border"],
            bd=0,
        )
        self._skill_icon_canvas.pack(side="left", padx=(0, 10))
        title_box = ttk.Frame(hdr, style="Card.TFrame")
        title_box.pack(side="left", fill="x", expand=True)
        self.s_title = ttk.Label(title_box, text="请在左侧选择一条特技记录", style="Title.TLabel")
        self.s_title.pack(anchor="w")
        self._skill_icon_meta_lbl = ttk.Label(title_box, text="游戏内图标: 未选择特技", style="Muted.TLabel")
        self._skill_icon_meta_lbl.pack(anchor="w")
        ttk.Button(hdr, text="指定 RomFS…", style="Small.TButton", command=self._pick_romfs_dir).pack(
            side="right", padx=(8, 0)
        )

        act = ttk.Frame(right, style="Card.TFrame")
        act.pack(fill="x", pady=(0, 8))
        ttk.Button(act, text="应用修改", style="Accent.TButton", command=self._apply_skill_edit).pack(side="left")
        ttk.Button(act, text="复制新增…", style="Small.TButton", command=self._clone_skill).pack(side="left", padx=(6, 0))
        ttk.Button(act, text="撤销修改", style="Small.TButton", command=lambda: self._revert_skill(False)).pack(side="left", padx=(6, 0))
        ttk.Button(act, text="恢复原版", style="Small.TButton", command=lambda: self._revert_skill(True)).pack(side="left", padx=(6, 0))
        ttk.Button(act, text="删除新增", style="Small.TButton", command=self._delete_skill).pack(side="right")

        self.s_nb = ModernTabs(right)
        self.s_nb.pack(fill="both", expand=True)
        self.s_nb.bind("<<NotebookTabChanged>>", self._on_skill_tab_changed)

        self.s_vars: dict[str, tk.StringVar] = {}
        self.s_disp_vars: dict[int, tk.BooleanVar] = {}
        self._build_skill_core_tab()
        self._build_skill_links_assets_tab()
        self._build_skill_raw_tab()

    def _init_skills_sash(self, event: tk.Event) -> None:
        if not self._skills_sash_set and event.width > 600:
            self._skills_sash_set = True
            try:
                self._skills_pane.sashpos(0, max(360, int(event.width * 0.36)))
            except tk.TclError:
                pass

    def _svar(self, name: str, default: str = "") -> tk.StringVar:
        if name not in self.s_vars:
            self.s_vars[name] = tk.StringVar(value=default)
        return self.s_vars[name]

    def _build_skill_core_tab(self) -> None:
        tab = ttk.Frame(self.s_nb, style="TFrame")
        self.s_nb.add(tab, text="核心属性与数值")

        jump_bar = ttk.Frame(tab, style="Card.TFrame", padding=(8, 6))
        jump_bar.pack(fill="x")
        ttk.Label(jump_bar, text="快速定位:", style="Muted.TLabel").pack(side="left", padx=(0, 8))

        scroll = ScrollablePanel(tab, style="TFrame", padding=8, palette=self.p)
        scroll.pack(fill="both", expand=True)
        body = scroll.body

        # Card 1: 基础与文本
        c_basic = SectionCard(body, "基础文本与分类", subtitle="名称 / 说明文本 / 选择方式与优先级")
        c_basic.pack(fill="x", pady=(0, 10))
        b_in = c_basic.content

        txt_box = ttk.Frame(b_in, style="Card.TFrame")
        txt_box.pack(fill="x", pady=(0, 6))
        ttk.Label(txt_box, text="名称键:", style="Muted.TLabel").grid(row=0, column=0, sticky="w", pady=4)
        ttk.Entry(txt_box, textvariable=self._svar("名前"), width=15).grid(row=0, column=1, sticky="we", padx=(4, 10), pady=4)
        ttk.Label(txt_box, text="中文名称:", style="Muted.TLabel").grid(row=0, column=2, sticky="w", pady=4)
        self._s_name_zh_var = tk.StringVar()
        ttk.Entry(txt_box, textvariable=self._s_name_zh_var, width=15).grid(row=0, column=3, sticky="we", padx=(4, 0), pady=4)

        ttk.Label(txt_box, text="说明键:", style="Muted.TLabel").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Entry(txt_box, textvariable=self._svar("ヘルプ"), width=15).grid(row=1, column=1, sticky="we", padx=(4, 10), pady=4)
        ttk.Label(txt_box, text="名称参数:", style="Muted.TLabel").grid(row=1, column=2, sticky="w", pady=4)
        ttk.Entry(txt_box, textvariable=self._svar("引数"), width=15).grid(row=1, column=3, sticky="we", padx=(4, 0), pady=4)

        ttk.Label(txt_box, text="说明参数:", style="Muted.TLabel").grid(row=2, column=0, sticky="w", pady=4)
        ttk.Entry(txt_box, textvariable=self._svar("引数0")).grid(row=2, column=1, columnspan=3, sticky="we", padx=(4, 0), pady=4)
        txt_box.columnconfigure(1, weight=1)
        txt_box.columnconfigure(3, weight=1)

        ttk.Label(b_in, text="中文说明文本 (支持 {0} 占位符):", style="Muted.TLabel").pack(anchor="w", pady=(2, 3))
        fonts = build_fonts()
        self._s_help_zh_text = tk.Text(b_in, height=3, width=20, wrap="word")
        style_text_widget(self._s_help_zh_text, self.p, fonts.body)
        self._s_help_zh_text.pack(fill="x")
        self._s_help_preview_lbl = ttk.Label(b_in, text="", style="Muted.TLabel", wraplength=480, justify="left")
        self._s_help_preview_lbl.pack(anchor="w", pady=(4, 8))

        msg_extra = ttk.Frame(b_in, style="Card.TFrame")
        msg_extra.pack(fill="x", pady=(0, 8))
        for idx, (fname, lbl) in enumerate([
            ("コマンド名", "指令键:"),
            ("無効警告", "禁用警告:"),
            ("使用通知", "使用通知:"),
            ("変数", "变量名:"),
        ]):
            r, c = divmod(idx, 2)
            ttk.Label(msg_extra, text=lbl, style="Muted.TLabel").grid(row=r, column=c * 2, sticky="w", pady=3)
            ttk.Entry(msg_extra, textvariable=self._svar(fname), width=15).grid(
                row=r, column=c * 2 + 1, sticky="we", padx=(4, 10), pady=3
            )
        msg_extra.columnconfigure(1, weight=1)
        msg_extra.columnconfigure(3, weight=1)

        ttk.Separator(b_in, orient="horizontal").pack(fill="x", pady=8)

        grid = ttk.Frame(b_in, style="Card.TFrame")
        grid.pack(fill="x")
        kind_vals = [_format_code_combo(k, skc.SKILL_KIND_LABELS) for k in sorted(skc.SKILL_KIND_LABELS)]
        sel_m_vals = [_format_code_combo(k, skc.SKILL_SELECT_METHOD_LABELS) for k in sorted(skc.SKILL_SELECT_METHOD_LABELS)]
        sel_t_vals = [_format_code_combo(k, skc.SKILL_SELECT_TARGET_LABELS) for k in sorted(skc.SKILL_SELECT_TARGET_LABELS)]

        ttk.Label(grid, text="特技分类:", style="Muted.TLabel").grid(row=0, column=0, sticky="w", pady=4)
        ttk.Combobox(grid, textvariable=self._svar("種類"), values=kind_vals, width=16).grid(
            row=0, column=1, sticky="we", padx=(4, 10), pady=4
        )
        ttk.Label(grid, text="选择方式:", style="Muted.TLabel").grid(row=0, column=2, sticky="w", pady=4)
        ttk.Combobox(grid, textvariable=self._svar("選択方法"), values=sel_m_vals, width=16).grid(
            row=0, column=3, sticky="we", padx=(4, 0), pady=4
        )
        ttk.Label(grid, text="选择目标:", style="Muted.TLabel").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Combobox(grid, textvariable=self._svar("選択対象"), values=sel_t_vals, width=16).grid(
            row=1, column=1, sticky="we", padx=(4, 10), pady=4
        )

        prio_specs = [
            ("选择许可:", "選択許可", 1, 2),
            ("习得优先:", "習得優先", 2, 0),
            ("互斥习得:", "排他習得", 2, 2),
            ("装备判定:", "装備判定", 3, 0),
            ("装备优先:", "装備優先", 3, 2),
            ("显示优先:", "表示優先", 4, 0),
            ("选择即执行:", "選択実行", 4, 2),
            ("执行顺序:", "実行順", 5, 0),
        ]
        for lbl, key, r, c in prio_specs:
            ttk.Label(grid, text=lbl, style="Muted.TLabel").grid(row=r, column=c, sticky="w", pady=4)
            ttk.Entry(grid, textvariable=self._svar(key), width=10).grid(
                row=r, column=c + 1, sticky="we", padx=(4, 10), pady=4
            )
        grid.columnconfigure(1, weight=1)
        grid.columnconfigure(3, weight=1)

        # Card 2: 触发条件与效果
        c_trig = SectionCard(body, "触发条件与程序效果", subtitle="时机立场 / 纹章阈值条件 / 消耗射程")
        c_trig.pack(fill="x", pady=(0, 10))
        t_in = c_trig.content

        ttk.Label(t_in, text="触发时机与战斗立场", style="CardBold.TLabel").pack(anchor="w", pady=(0, 4))
        tg = ttk.Frame(t_in, style="Card.TFrame")
        tg.pack(fill="x", pady=(0, 8))
        timing_vals = [_format_code_combo(k, skc.SKILL_TIMING_LABELS) for k in sorted(skc.SKILL_TIMING_LABELS)]
        stance_vals = [_format_code_combo(k, skc.SKILL_STANCE_LABELS) for k in sorted(skc.SKILL_STANCE_LABELS)]
        action_vals = [_format_code_combo(k, skc.SKILL_ACTION_LABELS) for k in sorted(skc.SKILL_ACTION_LABELS)]

        ttk.Label(tg, text="触发时机:", style="Muted.TLabel").grid(row=0, column=0, sticky="w", pady=3)
        ttk.Combobox(tg, textvariable=self._svar("タイミング"), values=timing_vals, width=16).grid(
            row=0, column=1, sticky="we", padx=(4, 10), pady=3
        )
        ttk.Label(tg, text="攻防立场:", style="Muted.TLabel").grid(row=0, column=2, sticky="w", pady=3)
        ttk.Combobox(tg, textvariable=self._svar("立場"), values=stance_vals, width=15).grid(
            row=0, column=3, sticky="we", padx=(4, 0), pady=3
        )
        ttk.Label(tg, text="行动类型:", style="Muted.TLabel").grid(row=1, column=0, sticky="w", pady=3)
        ttk.Combobox(tg, textvariable=self._svar("行動"), values=action_vals, width=16).grid(
            row=1, column=1, sticky="we", padx=(4, 10), pady=3
        )
        ttk.Label(tg, text="有效行动:", style="Muted.TLabel").grid(row=1, column=2, sticky="w", pady=3)
        ttk.Entry(tg, textvariable=self._svar("有効行動"), width=10).grid(
            row=1, column=3, sticky="we", padx=(4, 0), pady=3
        )
        tg.columnconfigure(1, weight=1)
        tg.columnconfigure(3, weight=1)

        ttk.Separator(t_in, orient="horizontal").pack(fill="x", pady=8)
        ttk.Label(t_in, text="条件判定 1 & 条件判定 2 (纹章条件 / 属性阈值)", style="CardBold.TLabel").pack(anchor="w", pady=(0, 4))
        cg = ttk.Frame(t_in, style="Card.TFrame")
        cg.pack(fill="x", pady=(0, 8))
        tgt_vals = [_format_code_combo(k, skc.SKILL_TARGET_LABELS) for k in sorted(skc.SKILL_TARGET_LABELS)]
        cmp_vals = [_format_code_combo(k, skc.SKILL_COMPARE_LABELS) for k in sorted(skc.SKILL_COMPARE_LABELS)]
        crest_opts = (
            ["0 - 无特殊条件", "2016 - 无任何芙朵拉纹章"]
            + [f"{cid} - {nm}" for cid, (_sid, nm) in sorted(ic.CREST_CONDITION_MAP.items())]
        )

        for r, (pfx, title) in enumerate([("", "条件1"), ("#2", "条件2")]):
            base_r = r * 2
            ttk.Label(cg, text=f"{title} 目标:", style="Muted.TLabel").grid(row=base_r, column=0, sticky="w", pady=3)
            ttk.Combobox(cg, textvariable=self._svar(f"対象{pfx}"), values=tgt_vals, width=14).grid(
                row=base_r, column=1, sticky="we", padx=(4, 10), pady=3
            )
            ttk.Label(cg, text="参数1(纹章):", style="Muted.TLabel").grid(row=base_r, column=2, sticky="w", pady=3)
            ttk.Combobox(cg, textvariable=self._svar(f"引数１{pfx}"), values=crest_opts, width=18).grid(
                row=base_r, column=3, sticky="we", padx=(4, 0), pady=3
            )
            ttk.Label(cg, text=f"{title} 比较:", style="Muted.TLabel").grid(row=base_r + 1, column=0, sticky="w", pady=3)
            ttk.Combobox(cg, textvariable=self._svar(f"比較{pfx}"), values=cmp_vals, width=14).grid(
                row=base_r + 1, column=1, sticky="we", padx=(4, 10), pady=3
            )
            ttk.Label(cg, text="参数2(阈值):", style="Muted.TLabel").grid(row=base_r + 1, column=2, sticky="w", pady=3)
            ttk.Entry(cg, textvariable=self._svar(f"引数２{pfx}"), width=10).grid(
                row=base_r + 1, column=3, sticky="we", padx=(4, 0), pady=3
            )
        cg.columnconfigure(1, weight=1)
        cg.columnconfigure(3, weight=1)

        ttk.Separator(t_in, orient="horizontal").pack(fill="x", pady=8)
        ttk.Label(t_in, text="程序效果、消耗、射程与状态生命周期", style="CardBold.TLabel").pack(anchor="w", pady=(0, 4))
        eg0 = ttk.Frame(t_in, style="Card.TFrame")
        eg0.pack(fill="x", pady=(0, 4))
        eff_vals = [_format_code_combo(k, skc.SKILL_EFFECT_LABELS) for k in sorted(skc.SKILL_EFFECT_LABELS)]
        etgt_vals = [_format_code_combo(k, skc.SKILL_EFFECT_TARGET_LABELS) for k in sorted(skc.SKILL_EFFECT_TARGET_LABELS)]

        ttk.Label(eg0, text="效果码:", style="Muted.TLabel").grid(row=0, column=0, sticky="w", pady=3)
        ttk.Combobox(eg0, textvariable=self._svar("効果"), values=eff_vals, width=15).grid(
            row=0, column=1, sticky="we", padx=(4, 8), pady=3
        )
        ttk.Label(eg0, text="数值:", style="Muted.TLabel").grid(row=0, column=2, sticky="w", pady=3)
        ttk.Entry(eg0, textvariable=self._svar("値"), width=7).grid(
            row=0, column=3, sticky="we", padx=(4, 8), pady=3
        )
        ttk.Label(eg0, text="对象:", style="Muted.TLabel").grid(row=0, column=4, sticky="w", pady=3)
        ttk.Combobox(eg0, textvariable=self._svar("効果対象"), values=etgt_vals, width=12).grid(
            row=0, column=5, sticky="we", padx=(4, 0), pady=3
        )
        eg0.columnconfigure(1, weight=2)
        eg0.columnconfigure(3, weight=1)
        eg0.columnconfigure(5, weight=1)

        num_specs = [
            ("使用次数:", "回数"), ("耐久消耗:", "耐久消費"), ("HP消耗:", "HP消費"),
            ("冥炎污染:", "汚染値"), ("支援点数:", "支援値"), ("最小射程:", "内射程"),
            ("最大射程:", "外射程"), ("尺寸:", "サイズ"), ("叠加次数:", "重複数"),
            ("基础经验:", "基礎経験"), ("固定经验:", "固定経験"), ("持续回合:", "寿命"),
            ("变化类型:", "変化"), ("周期:", "周期"),
        ]
        build_entry_grid(t_in, num_specs, self._svar, cols=3, entry_width=8, pad_x=(4, 8), pady=3, label_first=True)

        # Card 3: 战斗数值与能力补正
        c_stats = SectionCard(body, "战斗数值与能力补正", subtitle="固定值 (s16) / 倍率 (float) / 成长补正")
        c_stats.pack(fill="x", pady=(0, 10))
        s_in = c_stats.content

        atk_row = ttk.Frame(s_in, style="Card.TFrame")
        atk_row.pack(fill="x", pady=(0, 6))
        ttk.Label(atk_row, text="战斗数值补正（固定 / 倍率）", style="CardBold.TLabel").pack(side="left")
        ttk.Entry(atk_row, textvariable=self._svar("攻撃"), width=10).pack(side="right")
        ttk.Label(atk_row, text="攻击属性掩码:", style="Muted.TLabel").pack(side="right", padx=(8, 4))

        cg2 = ttk.Frame(s_in, style="Card.TFrame")
        cg2.pack(fill="x", pady=(0, 8))
        ttk.Label(cg2, text="项目", style="Muted.TLabel", width=10).grid(row=0, column=0, sticky="w")
        ttk.Label(cg2, text="固定值 (s16)", style="Muted.TLabel").grid(row=0, column=1, sticky="w", padx=4)
        ttk.Label(cg2, text="倍率 (float)", style="Muted.TLabel").grid(row=0, column=2, sticky="w", padx=4)
        for idx, ((f_flat, lbl), (f_mul, _mlbl)) in enumerate(zip(skc.SKILL_COMBAT_FLAT_FIELDS, skc.SKILL_COMBAT_MUL_FIELDS)):
            ttk.Label(cg2, text=f"{lbl}:", style="Muted.TLabel", width=10).grid(row=idx + 1, column=0, sticky="w", pady=3)
            ttk.Entry(cg2, textvariable=self._svar(f_flat), width=10).grid(row=idx + 1, column=1, sticky="we", padx=4, pady=3)
            ttk.Entry(cg2, textvariable=self._svar(f_mul), width=10).grid(row=idx + 1, column=2, sticky="we", padx=4, pady=3)
        cg2.columnconfigure(1, weight=1)
        cg2.columnconfigure(2, weight=1)

        ttk.Separator(s_in, orient="horizontal").pack(fill="x", pady=8)
        ttk.Label(s_in, text="单位能力补正（固定 / 倍率 / 成长#4）", style="CardBold.TLabel").pack(anchor="w", pady=(0, 6))
        sg = ttk.Frame(s_in, style="Card.TFrame")
        sg.pack(fill="x")
        ttk.Label(sg, text="能力", style="Muted.TLabel", width=8).grid(row=0, column=0, sticky="w")
        ttk.Label(sg, text="固定", style="Muted.TLabel").grid(row=0, column=1, sticky="w", padx=4)
        ttk.Label(sg, text="倍率", style="Muted.TLabel").grid(row=0, column=2, sticky="w", padx=4)
        ttk.Label(sg, text="成长#4", style="Muted.TLabel").grid(row=0, column=3, sticky="w", padx=4)
        for idx, ((f_flat, lbl), (f_mul, _ml), (f_grow, _gl)) in enumerate(
            zip(skc.SKILL_STAT_FLAT_FIELDS, skc.SKILL_STAT_MUL_FIELDS, skc.SKILL_GROWTH_STAT_FIELDS)
        ):
            ttk.Label(sg, text=f"{lbl}:", style="Muted.TLabel", width=8).grid(row=idx + 1, column=0, sticky="w", pady=3)
            ttk.Entry(sg, textvariable=self._svar(f_flat), width=8).grid(row=idx + 1, column=1, sticky="we", padx=4, pady=3)
            ttk.Entry(sg, textvariable=self._svar(f_mul), width=8).grid(row=idx + 1, column=2, sticky="we", padx=4, pady=3)
            ttk.Entry(sg, textvariable=self._svar(f_grow), width=8).grid(row=idx + 1, column=3, sticky="we", padx=4, pady=3)
        for col_i in (1, 2, 3):
            sg.columnconfigure(col_i, weight=1)

        for sec_lbl, sec_w in (
            ("文本分类", c_basic),
            ("触发与效果", c_trig),
            ("战斗与能力补正", c_stats),
        ):
            ttk.Button(
                jump_bar, text=sec_lbl, style="Pill.TButton",
                command=lambda w=sec_w: scroll.scroll_to_widget(w),
            ).pack(side="left", padx=(0, 6))

    def _build_skill_links_assets_tab(self) -> None:
        tab = ttk.Frame(self.s_nb, style="TFrame")
        self.s_nb.add(tab, text="关联特技 / 范围 / 特效标记")

        jump_bar = ttk.Frame(tab, style="Card.TFrame", padding=(8, 6))
        jump_bar.pack(fill="x")
        ttk.Label(jump_bar, text="快速定位:", style="Muted.TLabel").pack(side="left", padx=(0, 8))

        scroll = ScrollablePanel(tab, style="TFrame", padding=8, palette=self.p)
        scroll.pack(fill="both", expand=True)
        body = scroll.body

        # Card 1: 关联特技 / 范围 / 强化
        c_links = SectionCard(body, "前置条件、子效果与单项关联", subtitle="组内 & 且，组间 , 或")
        c_links.pack(fill="x", pady=(0, 10))
        l_in = c_links.content

        g2d = ttk.Frame(l_in, style="Card.TFrame")
        g2d.pack(fill="x", pady=(0, 8))
        for idx, (fname, lbl) in enumerate(skc.SKILL_LINKED_2D_FIELDS):
            r, c = divmod(idx, 2)
            short_lbl = lbl.split(" (", 1)[0] + ":"
            ttk.Label(g2d, text=short_lbl, style="Muted.TLabel").grid(row=r, column=c * 3, sticky="w", pady=3)
            ttk.Entry(g2d, textvariable=self._svar(fname), width=13).grid(
                row=r, column=c * 3 + 1, sticky="we", padx=(3, 4), pady=3
            )
            ttk.Button(g2d, text="+", width=3, style="Small.TButton", command=lambda f=fname: self._pick_skill(f, multi=True)).grid(
                row=r, column=c * 3 + 2, sticky="w", padx=(0, 8), pady=3
            )
        g2d.columnconfigure(1, weight=1)
        g2d.columnconfigure(4, weight=1)

        ttk.Label(l_in, text="子效果 / 赋予状态 / 地形与标记数组", style="CardBold.TLabel").pack(anchor="w", pady=(0, 4))
        g1d = ttk.Frame(l_in, style="Card.TFrame")
        g1d.pack(fill="x", pady=(0, 8))
        for idx, (fname, lbl, kind) in enumerate(skc.SKILL_LINKED_ARRAY_FIELDS):
            if idx < 2:
                ttk.Label(g1d, text=f"{lbl}:", style="Muted.TLabel").grid(row=idx, column=0, sticky="w", pady=3)
                ttk.Entry(g1d, textvariable=self._svar(fname), width=16).grid(
                    row=idx, column=1, columnspan=2, sticky="we", padx=(4, 6), pady=3
                )
                ttk.Button(g1d, text="+ 选…", width=5, style="Small.TButton", command=lambda f=fname: self._pick_skill(f, multi=True)).grid(
                    row=idx, column=3, sticky="w", pady=3
                )
            else:
                sub_idx = idx - 2
                r_off = 2 + sub_idx // 2
                c_off = (sub_idx % 2) * 2
                short_lbl = lbl.split(" (", 1)[0] + ":"
                ttk.Label(g1d, text=short_lbl, style="Muted.TLabel").grid(row=r_off, column=c_off, sticky="w", pady=3)
                ttk.Entry(g1d, textvariable=self._svar(fname), width=12).grid(
                    row=r_off, column=c_off + 1, sticky="we", padx=(4, 8), pady=3
                )
        g1d.columnconfigure(1, weight=1)
        g1d.columnconfigure(3, weight=1)

        ttk.Label(l_in, text="单项关联（强化 / 爆发 / 素材 / 范围 / 召唤）", style="CardBold.TLabel").pack(anchor="w", pady=(0, 4))
        sg = ttk.Frame(l_in, style="Card.TFrame")
        sg.pack(fill="x", pady=(0, 8))
        for idx, (fname, lbl, kind) in enumerate(skc.SKILL_LINKED_SINGLE_FIELDS):
            r, c = divmod(idx, 2)
            base_c = c * 3
            ttk.Label(sg, text=f"{lbl}:", style="Muted.TLabel").grid(row=r, column=base_c, sticky="w", pady=3)
            ttk.Entry(sg, textvariable=self._svar(fname), width=13).grid(
                row=r, column=base_c + 1, sticky="we", padx=(3, 4), pady=3
            )
            if kind == "skill":
                ttk.Button(sg, text="选…", width=4, style="Small.TButton", command=lambda f=fname: self._pick_skill(f, multi=False)).grid(
                    row=r, column=base_c + 2, sticky="w", padx=(0, 8), pady=3
                )
            elif kind == "item":
                ttk.Button(sg, text="选…", width=4, style="Small.TButton", command=lambda f=fname: self._pick_item(f)).grid(
                    row=r, column=base_c + 2, sticky="w", padx=(0, 8), pady=3
                )
        sg.columnconfigure(1, weight=1)
        sg.columnconfigure(4, weight=1)

        build_entry_grid(
            l_in,
            [
                ("バースト閾値", "爆发:"),
                ("素材数", "强化数:"),
                ("素材数#2", "传授数:"),
                ("範囲近", "近:"),
                ("範囲遠", "远:"),
                ("配置確率", "地形%:"),
                ("召喚人数", "召唤:"),
            ],
            self._svar,
            cols=3,
            entry_width=7,
            pad_x=(4, 10),
            pady=3,
        )

        # Card 2: 实时关联解析预览
        c_prev = SectionCard(body, "关联特技与范围实时预览")
        c_prev.pack(fill="x", pady=(0, 10))
        p_in = c_prev.content
        p_in.columnconfigure(0, weight=1)
        p_in.rowconfigure(0, weight=1)
        fonts = build_fonts()
        self._s_link_summary_text = tk.Text(p_in, height=8, width=20, wrap="word")
        self._s_link_summary_text._is_muted_text = True  # type: ignore[attr-defined]
        self._s_link_summary_text._is_mono_text = True  # type: ignore[attr-defined]
        style_text_widget(self._s_link_summary_text, self.p, fonts.mono_body, muted=True)
        lsb = ttk.Scrollbar(p_in, orient="vertical", command=self._s_link_summary_text.yview)
        self._s_link_summary_text.configure(yscrollcommand=lsb.set)
        self._s_link_summary_text.grid(row=0, column=0, sticky="nsew")
        lsb.grid(row=0, column=1, sticky="ns")

        # Card 3: 特效 / 音效 / 图标 / 显示标记
        c_assets = SectionCard(body, "显示标记与特效资源", subtitle="16位 UI 标记 / 特效 / 语音 / 图标")
        c_assets.pack(fill="x", pady=(0, 10))
        a_in = c_assets.content

        fhead = ttk.Frame(a_in, style="Card.TFrame")
        fhead.pack(fill="x")
        ttk.Label(fhead, text="显示与UI标记掩码 (表示, 16位):", style="CardBold.TLabel").pack(side="left")
        dvar = self._svar("表示", "0x0000")
        dent = ttk.Entry(fhead, textvariable=dvar, width=12)
        dent.pack(side="left", padx=(8, 0))
        dent.bind("<FocusOut>", lambda _e: self._sync_display_checks_from_entry())

        dgrid = ttk.Frame(a_in, style="Card.TFrame")
        dgrid.pack(fill="x", pady=(6, 8))
        for idx, (bit, blbl) in enumerate(skc.SKILL_DISPLAY_BITS):
            bv = tk.BooleanVar(value=False)
            self.s_disp_vars[bit] = bv
            r, c = divmod(idx, 2)
            ttk.Checkbutton(
                dgrid, text=blbl, variable=bv, command=self._sync_display_entry_from_checks
            ).grid(row=r, column=c, sticky="w", padx=(0, 12), pady=3)
        dgrid.columnconfigure(0, weight=1)
        dgrid.columnconfigure(1, weight=1)

        ttk.Separator(a_in, orient="horizontal").pack(fill="x", pady=8)
        ttk.Label(a_in, text="特效、语音、图标与使用标记", style="CardBold.TLabel").pack(anchor="w", pady=(0, 4))
        ag = ttk.Frame(a_in, style="Card.TFrame")
        ag.pack(fill="x")
        for idx, (fname, lbl) in enumerate(skc.SKILL_ASSET_FIELDS):
            r, c = divmod(idx, 2)
            ttk.Label(ag, text=f"{lbl}:", style="Muted.TLabel").grid(row=r, column=c * 2, sticky="w", pady=3)
            var = self._svar(fname)
            if fname == "表示アイコン":
                self._disp_icon_combo = ttk.Combobox(ag, textvariable=var, width=15)
                self._disp_icon_combo.grid(row=r, column=c * 2 + 1, sticky="we", padx=(4, 10), pady=3)
                var.trace_add("write", lambda *_a: self._on_skill_icon_field_changed())
            else:
                ttk.Entry(ag, textvariable=var, width=15).grid(
                    row=r, column=c * 2 + 1, sticky="we", padx=(4, 10), pady=3
                )
                if fname == "状態アイコン":
                    var.trace_add("write", lambda *_a: self._on_skill_icon_field_changed())
        ag.columnconfigure(1, weight=1)
        ag.columnconfigure(3, weight=1)

        for sec_lbl, sec_w in (
            ("前置与关联", c_links),
            ("关联预览", c_prev),
            ("标记与特效", c_assets),
        ):
            ttk.Button(
                jump_bar, text=sec_lbl, style="Pill.TButton",
                command=lambda w=sec_w: scroll.scroll_to_widget(w),
            ).pack(side="left", padx=(0, 6))

    def _build_skill_raw_tab(self) -> None:
        self.s_ref_panel, self.s_raw_tree = build_ref_tree_and_raw_tab(
            self.s_nb,
            "全部 157 字段 & 关联引用",
            self.p,
            self._s_raw_q,
            ref_subtitle="双向关联 / 道具 / 军团 / 角色 / 特技 / 加护 / DLC",
            raw_title="全部 157 字段明细",
            on_jump_target=self._on_jump_ref,
            on_open_global=self._on_open_global_ref,
            on_refresh=lambda: (
                self._refresh_inline_skill_refs(self.session.skill_table().rows[self._cur_skill_idx].key)
                if (self.session and self._cur_skill_idx is not None and self.session.skill_table() is not None)
                else None
            ),
        )
        self.s_ref_tree = self.s_ref_panel.tree

    # ------------------------------------------------------------------ Ranges Pane
    def _build_ranges_pane(self) -> None:
        left = ttk.Frame(self._ranges_pane, style="Section.TFrame", padding=10)
        self._ranges_pane.add(left, weight=2)
        ttk.Label(left, text="攻击范围模板 (範囲 · RID_*)", style="SectionTitle.TLabel").pack(anchor="w")
        self._range_q = tk.StringVar()
        self._range_q.trace_add("write", lambda *_a: self._refresh_range_list())
        ttk.Entry(left, textvariable=self._range_q).pack(fill="x", pady=(6, 8))

        rw = ScrolledTreeview(left, columns=("size", "cells"), show="tree headings", selectmode="browse")
        rw.pack(fill="both", expand=True)
        self.range_tree = rw.tree
        self.range_tree.heading("#0", text="范围编号 (RID)", anchor="w")
        self.range_tree.heading("size", text="尺寸", anchor="w")
        self.range_tree.heading("cells", text="生效格", anchor="w")
        self.range_tree.column("#0", width=200, minwidth=140)
        self.range_tree.column("size", width=78, minwidth=60, stretch=False)
        self.range_tree.column("cells", width=72, minwidth=55, stretch=False)
        self.range_tree.bind("<<TreeviewSelect>>", self._on_range_select)

        right = ttk.Frame(self._ranges_pane, style="Section.TFrame", padding=10)
        self._ranges_pane.add(right, weight=4)
        self.r_title = ttk.Label(right, text="在左侧选择一个范围模板", style="Title.TLabel")
        self.r_title.pack(anchor="w", pady=(0, 4))
        ttk.Label(
            right,
            text="点击格子循环切换：0(空白) → 2(作用范围·蓝) → 1(中心/基准点·金) → 0",
            style="Muted.TLabel",
        ).pack(anchor="w", pady=(0, 8))

        rbtns = ttk.Frame(right, style="Card.TFrame")
        rbtns.pack(fill="x", pady=(0, 8))
        ttk.Button(rbtns, text="应用范围修改 (Skill.bin)", style="Accent.TButton", command=self._apply_range_edit).pack(
            side="left"
        )
        ttk.Button(rbtns, text="+ 底部加一行", command=self._add_range_row).pack(side="left", padx=(8, 0))
        ttk.Button(rbtns, text="- 删最后一行", command=self._remove_range_row).pack(side="left", padx=(8, 0))

        rc_wrap = ttk.Frame(right, style="Card.TFrame")
        rc_wrap.pack(fill="both", expand=True)
        rc_wrap.columnconfigure(0, weight=1)
        rc_wrap.rowconfigure(0, weight=1)
        self.range_canvas = tk.Canvas(
            rc_wrap,
            bg=self.p.get("canvas_bg", self.p["card"]),
            highlightthickness=1,
            highlightbackground=self.p["border"],
        )
        r_vy = ttk.Scrollbar(rc_wrap, orient="vertical", command=self.range_canvas.yview)
        r_hx = ttk.Scrollbar(rc_wrap, orient="horizontal", command=self.range_canvas.xview)
        self.range_canvas.configure(yscrollcommand=r_vy.set, xscrollcommand=r_hx.set)
        self.range_canvas.grid(row=0, column=0, sticky="nsew")
        r_vy.grid(row=0, column=1, sticky="ns")
        r_hx.grid(row=1, column=0, sticky="ew")
        self.range_canvas.bind("<Button-1>", self._on_range_canvas_click)

    # ------------------------------------------------------------------ Blessings Pane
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

    # ------------------------------------------------------------------ DLC Read-Only Pane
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

    def apply_theme(self, palette: dict[str, str], _fonts=None) -> None:
        self.p = palette
        if hasattr(self, "s_ref_panel"):
            self.s_ref_panel.apply_theme(palette)
        self._restyle_canvases(
            getattr(self, "range_canvas", None),
            getattr(self, "_skill_icon_canvas", None),
        )
        if self._cur_range_grid:
            try:
                self._draw_range_canvas()
            except tk.TclError:
                pass
        if hasattr(self, "_skill_icon_canvas") and self._cur_skill_idx is not None:
            self._render_skill_icon_preview()

    # ------------------------------------------------------------------ Game Icon Previews
    def _pick_romfs_dir(self) -> None:
        self._pick_romfs_dir_dialog("选择游戏完整 RomFS 目录（含 Layout/Textures/Icon_Skill.arc.zst 等）")

    def _refresh_icon_combo_values(self) -> None:
        if self._disp_icon_combo is None:
            return
        names = self.asset_resolver.list_arc_texture_names(ga.ICON_SKILL_ARC_REL)
        self._disp_icon_combo.configure(values=names)

    def _on_skill_icon_field_changed(self) -> None:
        if self._suppress_icon_trace or self._cur_skill_idx is None:
            return
        self._render_skill_icon_preview()

    def _render_skill_icon_preview(self) -> None:
        if not self.session or self._cur_skill_idx is None or not hasattr(self, "_skill_icon_canvas"):
            return
        tbl = self.session.skill_table()
        if tbl is None or not (0 <= self._cur_skill_idx < len(tbl.rows)):
            return
        row = tbl.rows[self._cur_skill_idx]
        disp = self._svar("表示アイコン").get().strip()
        state = self._svar("状態アイコン").get().strip()
        res = self.asset_resolver.load_skill_icon(row.key, disp_icon=disp, state_icon=state)
        self._skill_icon_photo = render_icon_preview(
            self._skill_icon_canvas,
            self._skill_icon_meta_lbl,
            self.p,
            res,
            arc_available=bool(self.asset_resolver.list_arc_texture_names(ga.ICON_SKILL_ARC_REL)),
            arc_filename="Icon_Skill.arc.zst",
            explicit_name=disp,
            row_key=row.key,
            auto_tag="自动匹配",
        )

    def _load_skill_tree_thumb(self, sid: str, disp: str, state: str) -> tk.PhotoImage | None:
        key = f"{sid}|{disp}|{state}"
        return self._thumb_hydrator.get_or_load(
            key,
            lambda: self.asset_resolver.load_skill_icon_tk(sid, disp_icon=disp, state_icon=state, size=20),
        )

    # ------------------------------------------------------------------ Skills Actions
    def _schedule_skill_refresh(self) -> None:
        if self._suppress_search_trace:
            return
        if self._skill_search_after_id is not None:
            self.after_cancel(self._skill_search_after_id)
        self._skill_search_after_id = self.after(90, self._refresh_skill_list)

    def _refresh_skill_list(self, keep_iid: str | None = None) -> None:
        self._cancel_after_attr("_skill_search_after_id")
        self._thumb_hydrator.cancel()
        self.skill_tree.delete(*self.skill_tree.get_children())
        if not self.session:
            return
        tbl = self.session.skill_table()
        if tbl is None:
            self._skill_count_lbl.configure(text="未找到 Skill.bin")
            return
        q = self._skill_q.get().strip().lower()
        want_cat = self._skill_cat.get()
        hide_internal = self._hide_internal.get()
        shown = 0
        pending_thumbs: list[tuple[str, str, str, str, str]] = []
        has_icon_arc = ga.can_decode_bntx() and bool(self.asset_resolver.list_arc_texture_names(ga.ICON_SKILL_ARC_REL))
        for idx, row in enumerate(tbl.rows):
            if hide_internal and _INTERNAL_SKILL_RE.search(row.key):
                continue
            st = self.session.skill_row_status(idx)
            if want_cat == "仅 Mod 新增/修改":
                if st.origin_status == "vanilla" and not st.session_edited:
                    continue
            elif want_cat == "未保存修改":
                if not st.session_edited:
                    continue
            elif want_cat != "全部" and st.filter_cat != want_cat:
                continue

            if q:
                help_txt = self.session.skill_msg_text(str(row.values.get("ヘルプ", "")))
                hay = f"{row.key} {st.zh_name} {row.values.get('名前', '')} {st.kind_label} {help_txt}".lower()
                if q not in hay:
                    continue

            patk = int(row.values.get("物攻", 0) or 0)
            matk = int(row.values.get("魔攻", 0) or 0)
            cost = int(row.values.get("耐久消費", 0) or 0)
            r0, r1 = int(row.values.get("内射程", 0) or 0), int(row.values.get("外射程", 0) or 0)
            stat_bits = []
            if patk or matk:
                stat_bits.append(f"攻{patk}/{matk}" if matk else f"物{patk}")
            if cost:
                stat_bits.append(f"耗{cost}")
            if r0 or r1:
                stat_bits.append(f"{r0}~{r1}")
            stat_str = " ".join(stat_bits) if stat_bits else "—"

            if st.session_edited:
                status_txt, tag = "已修改", ("edited",)
            elif st.origin_status == "mod_added":
                status_txt, tag = "Mod新增", ("mod_added",)
            elif st.origin_status == "mod_modified":
                status_txt, tag = "Mod修改", ("mod_modified",)
            else:
                status_txt, tag = "原版", ()

            iid = f"S:{idx}"
            disp_name = st.zh_name or row.key
            thumb = None
            if has_icon_arc:
                d_ic = str(row.values.get("表示アイコン") or "")
                s_ic = str(row.values.get("状態アイコン") or "")
                tkey = f"{row.key}|{d_ic}|{s_ic}"
                thumb = self._skill_thumb_refs.get(tkey)
                if thumb is None:
                    if shown < 32:
                        thumb = self._load_skill_tree_thumb(row.key, d_ic, s_ic)
                    else:
                        pending_thumbs.append((iid, disp_name, row.key, d_ic, s_ic))
            ins_kw: dict[str, Any] = {
                "iid": iid,
                "text": f" {disp_name}" if thumb is not None else disp_name,
                "values": (st.kind_label, stat_str, status_txt, row.key),
                "tags": tag,
            }
            if thumb is not None:
                ins_kw["image"] = thumb
            self.skill_tree.insert("", "end", **ins_kw)
            shown += 1

        self._skill_count_lbl.configure(text=f"显示 {shown} / {len(tbl.rows)} 条")
        if keep_iid and self.skill_tree.exists(keep_iid):
            self._suppress_select_guard = True
            try:
                self.skill_tree.selection_set(keep_iid)
                self.skill_tree.see(keep_iid)
            finally:
                self._suppress_select_guard = False
        if pending_thumbs:
            self._thumb_hydrator.enqueue(pending_thumbs)

    def _on_skill_select(self, _e=None) -> None:
        if self._suppress_select_guard:
            return
        sel = self.skill_tree.selection()
        if not sel or not self.session:
            return
        sel_iid = sel[0]
        idx = int(sel_iid[2:])
        if idx == self._cur_skill_idx:
            return
        tbl = self.session.skill_table()
        target_key = tbl.rows[idx].key if (tbl is not None and 0 <= idx < len(tbl.rows)) else f"#{idx}"
        if not self._guard_skill_switch_draft(f"切换至特技 {target_key}"):
            self._suppress_select_guard = True
            try:
                prev_iid = f"S:{self._cur_skill_idx}" if self._cur_skill_idx is not None else ""
                if prev_iid and self.skill_tree.exists(prev_iid):
                    self.skill_tree.selection_set(prev_iid)
                    self.skill_tree.focus(prev_iid)
                    self.skill_tree.see(prev_iid)
                else:
                    self.skill_tree.selection_remove(*self.skill_tree.selection())
            finally:
                self._suppress_select_guard = False
            return
        self._cur_skill_idx = idx
        if self.skill_tree.exists(sel_iid):
            self._suppress_select_guard = True
            try:
                self.skill_tree.selection_set(sel_iid)
                self.skill_tree.focus(sel_iid)
                self.skill_tree.see(sel_iid)
            finally:
                self._suppress_select_guard = False
        self._populate_skill_form(idx)

    def _on_skill_tab_changed(self, _e=None) -> None:
        if self._cur_skill_idx is None or not self.session:
            return
        try:
            cur_tab = self.s_nb.index("current")
        except tk.TclError:
            return
        self._ensure_skill_tab_populated(self._cur_skill_idx, cur_tab)

    def _ensure_skill_tab_populated(self, idx: int, tab_idx: int) -> None:
        if tab_idx in self._populated_tabs or not self.session:
            return
        tbl = self.session.skill_table()
        if tbl is None or not (0 <= idx < len(tbl.rows)):
            return
        row = tbl.rows[idx]
        if tab_idx == 1:
            self._refresh_skill_link_labels()
            self._populated_tabs.add(1)
        elif tab_idx == 2:
            self._populate_skill_raw_tab(tbl, row)
            self._populated_tabs.add(2)

    def _populate_skill_form(self, idx: int) -> None:
        if not self.session:
            return
        tbl = self.session.skill_table()
        if tbl is None:
            return
        row = tbl.rows[idx]
        guard_ui.show_shared(self, row.key)
        st = self.session.skill_row_status(idx)
        self.s_title.configure(text=f"#{idx} · {st.zh_name or row.key} ({row.key})")

        combo_maps: dict[str, dict[int, str]] = {
            "種類": skc.SKILL_KIND_LABELS,
            "選択方法": skc.SKILL_SELECT_METHOD_LABELS,
            "選択対象": skc.SKILL_SELECT_TARGET_LABELS,
            "タイミング": skc.SKILL_TIMING_LABELS,
            "立場": skc.SKILL_STANCE_LABELS,
            "行動": skc.SKILL_ACTION_LABELS,
            "対象": skc.SKILL_TARGET_LABELS,
            "対象#2": skc.SKILL_TARGET_LABELS,
            "比較": skc.SKILL_COMPARE_LABELS,
            "比較#2": skc.SKILL_COMPARE_LABELS,
            "効果": skc.SKILL_EFFECT_LABELS,
            "効果対象": skc.SKILL_EFFECT_TARGET_LABELS,
        }

        self._suppress_icon_trace = True
        try:
            for fdef in tbl.fields:
                uname = fdef.unique_name
                val = row.values.get(uname, "")
                if uname in combo_maps:
                    self._svar(uname).set(_format_code_combo(int(val or 0), combo_maps[uname]))
                elif uname in ("引数１", "引数１#2"):
                    iv = int(val or 0)
                    if iv == 0:
                        self._svar(uname).set("0 - 无特殊条件")
                    elif iv == 2016:
                        self._svar(uname).set("2016 - 无任何芙朵拉纹章")
                    elif iv in ic.CREST_CONDITION_MAP:
                        self._svar(uname).set(f"{iv} - {ic.CREST_CONDITION_MAP[iv][1]}")
                    else:
                        self._svar(uname).set(str(iv))
                elif uname in ("表示", "攻撃", "有効行動"):
                    self._svar(uname).set(f"0x{int(val or 0):04x}")
                elif fdef.ftype in ("string[,]", "data[,]"):
                    self._svar(uname).set(skc.format_2d_skill_list(val))
                elif isinstance(val, list):
                    self._svar(uname).set(", ".join(str(x) for x in val))
                elif fdef.ftype == "float":
                    self._svar(uname).set(f"{float(val):.4g}")
                else:
                    self._svar(uname).set(str(val))
        finally:
            self._suppress_icon_trace = False

        self._sync_display_checks_from_entry()
        self._render_skill_icon_preview()

        n_lbl = str(row.values.get("名前", ""))
        self._s_name_zh_var.set(self.session.skill_msg_text(n_lbl) if n_lbl else "")
        h_lbl = str(row.values.get("ヘルプ", ""))
        self._s_help_zh_text.delete("1.0", "end")
        if h_lbl:
            self._s_help_zh_text.insert("1.0", self.session.skill_msg_text(h_lbl))
        prev = self.session.skill_help_preview(row)
        self._s_help_preview_lbl.configure(text=f"游戏内预览: {prev}" if prev else "游戏内预览: （无说明文本）")

        self._populated_tabs.clear()
        try:
            cur_tab = self.s_nb.index("current")
        except tk.TclError:
            cur_tab = 0
        self._ensure_skill_tab_populated(idx, cur_tab)
        self._skill_form_snapshot = self._snapshot_skill_form()

    def _populate_skill_raw_tab(self, tbl: gb.Table, row: gb.Row) -> None:
        assert self.session is not None
        self._refresh_inline_skill_refs(row.key)

        v_row = self.session.vanilla_skill_row_for(row.key)
        self._s_raw_cache = []
        for fdef in tbl.fields:
            uname = fdef.unique_name
            vv = v_row.values.get(uname) if v_row else "—"
            cv = row.values.get(uname)
            changed = v_row is not None and gb._norm_val(vv) != gb._norm_val(cv)
            flabel = self.session.skill_field_label(uname)
            self._s_raw_cache.append((flabel, fdef.ftype, str(vv), str(cv), changed))
        self._filter_skill_raw_fields()

    def _filter_skill_raw_fields(self) -> None:
        self._raw_row_iids.clear()
        filter_raw_fields_tree(self.s_raw_tree, self._s_raw_q, self._s_raw_cache)

    def _refresh_skill_link_labels(self) -> None:
        if not self.session:
            return
        lines: list[str] = []
        for fname, lbl in skc.SKILL_LINKED_2D_FIELDS:
            raw = self._svar(fname).get().strip()
            if raw:
                groups = skc.parse_2d_skill_list(raw)
                g_strs = [
                    " 且 ".join(f"{self.session.skill_name(s)}({s})" for s in grp)
                    for grp in groups
                ]
                lines.append(f"[{lbl.split(' (', 1)[0]}] " + " 或 ".join(g_strs))

        for fname, lbl, kind in skc.SKILL_LINKED_ARRAY_FIELDS:
            raw = self._svar(fname).get().strip()
            if not raw or kind != "skill":
                continue
            sids = [s.strip() for s in raw.replace("，", ",").split(",") if s.strip()]
            sub_lines = []
            for s in sids[:6]:
                d = self.session.describe_skill(s)
                sub_lines.append(f"• {d['name']}：{d['summary']}" if d else f"• {self.session.skill_name(s)} ({s})")
            if len(sids) > 6:
                sub_lines.append(f"… 共 {len(sids)} 项")
            lines.append(f"[{lbl}] " + " | ".join(sub_lines))

        for fname, lbl, kind in skc.SKILL_LINKED_SINGLE_FIELDS:
            raw = self._svar(fname).get().strip()
            if not raw:
                continue
            if kind == "item":
                lines.append(f"[{lbl}] {self.session.item_name(raw)} ({raw})")
            elif kind == "skill":
                lines.append(f"[{lbl}] {self.session.skill_name(raw)} ({raw})")

        rid = self._svar("効果範囲").get().strip()
        rt = self.session.skill_range_table()
        if rid and rt:
            grp = next((g for g in rt.groups if g.name == rid), None)
            if grp:
                info = skc.parse_range_grid(grp)
                lines.append(f"[范围预览 {rid}] ({info['width']}x{info['height']}, 生效格={info['active_count']}):")
                for r in info["rows"][:9]:
                    trimmed = "".join("■" if c == 2 else ("★" if c == 1 else "·") for c in r).rstrip("·")
                    lines.append("  " + (trimmed or "·"))

        self._s_link_summary_text.delete("1.0", "end")
        self._s_link_summary_text.insert("1.0", "\n".join(lines) if lines else "无关联特技/素材/范围详情")

    def _sync_display_checks_from_entry(self) -> None:
        if self._syncing_display_bits:
            return
        self._syncing_display_bits = True
        try:
            val = int(self._svar("表示").get().strip() or "0", 0)
        except ValueError:
            val = 0
        for bit, bv in self.s_disp_vars.items():
            bv.set(bool(val & (1 << bit)))
        self._syncing_display_bits = False

    def _sync_display_entry_from_checks(self) -> None:
        if self._syncing_display_bits:
            return
        self._syncing_display_bits = True
        try:
            val = int(self._svar("表示").get().strip() or "0", 0)
        except ValueError:
            val = 0
        for bit, bv in self.s_disp_vars.items():
            if bv.get():
                val |= 1 << bit
            else:
                val &= ~(1 << bit)
        self._svar("表示").set(f"0x{val:04x}")
        self._syncing_display_bits = False

    def _pick_skill(self, field_name: str, *, multi: bool) -> None:
        if not self.session:
            return
        dlg = SkillPickerDialog(
            self,
            f"选择特技 -> {field_name}",
            self.session.all_skills,
            self.p,
            initial_value=self._svar(field_name).get().strip(),
        )
        self.wait_window(dlg)
        if dlg.result is None:
            return
        if not multi:
            self._svar(field_name).set(dlg.result)
        elif dlg.result:
            cur = self._svar(field_name).get().strip()
            if field_name in ("必要スキル", "無効スキル", "必要スキル#2", "無効スキル#2"):
                groups = skc.parse_2d_skill_list(cur)
                if not any(dlg.result in g for g in groups):
                    groups.append([dlg.result])
                self._svar(field_name).set(skc.format_2d_skill_list(groups))
            else:
                parts = [x.strip() for x in cur.replace("，", ",").split(",") if x.strip()]
                if dlg.result not in parts:
                    parts.append(dlg.result)
                self._svar(field_name).set(", ".join(parts))
        else:
            self._svar(field_name).set("")
        self._refresh_skill_link_labels()

    def _pick_item(self, field_name: str) -> None:
        if not self.session:
            return
        dlg = ItemPickerDialog(
            self,
            f"选择道具 -> {field_name}",
            self.session.item_picker_entries(),
            self.p,
            initial_value=self._svar(field_name).get().strip(),
        )
        self.wait_window(dlg)
        if dlg.result is not None:
            self._svar(field_name).set(dlg.result)
            self._refresh_skill_link_labels()

    def _collect_skill_form_updates(self) -> dict[str, Any]:
        assert self.session is not None
        tbl = self.session.skill_table()
        assert tbl is not None
        combo_fields = {
            "種類", "選択方法", "選択対象", "タイミング", "立場", "行動",
            "対象", "対象#2", "比較", "比較#2", "効果", "効果対象",
            "引数１", "引数１#2",
        }
        updates: dict[str, Any] = {}
        for fdef in tbl.fields:
            uname = fdef.unique_name
            if uname not in self.s_vars:
                continue
            raw = self.s_vars[uname].get()
            if uname in combo_fields:
                updates[uname] = _parse_code_combo(raw)
            elif uname in ("表示", "攻撃", "有効行動"):
                updates[uname] = int(raw.strip() or "0", 0)
            else:
                updates[uname] = raw
        return updates

    def _apply_skill_edit(self) -> bool:
        if not self.session or self._cur_skill_idx is None:
            return False
        tbl = self.session.skill_table()
        if tbl is None:
            return False
        idx = self._cur_skill_idx
        row = tbl.rows[idx]
        try:
            updates = self._collect_skill_form_updates()
            n_lbl = str(updates.get("名前", "")).strip()
            h_lbl = str(updates.get("ヘルプ", "")).strip()
            name_zh = self._s_name_zh_var.get().strip() if n_lbl else None
            help_zh = self._s_help_zh_text.get("1.0", "end-1c").strip() if h_lbl else None
            # Rebinding a label must not copy the old display text over the new label.
            if n_lbl != row.values.get("名前"):
                name_zh = None
            if h_lbl != row.values.get("ヘルプ"):
                help_zh = None
            outcome = guard_ui.guarded_edit(self, row.key, lambda trial: trial.update_skill_row(row.key, updates, name_zh=name_zh, help_zh=help_zh))
            if outcome is None:
                return False
        except Exception as exc:
            messagebox.showerror("保存特技字段失败", str(exc), parent=self)
            return False

        self._refresh_skill_list(keep_iid=f"S:{idx}")
        self._populate_skill_form(idx)
        self._rendered_rev = self.session._session_rev
        self._update_dirty_lbl()
        self._set_status(f"已更新特技 {row.key}")
        self._notify_data_changed()
        return True

    def _clone_skill(self) -> None:
        if not self.session or self._cur_skill_idx is None:
            return
        tbl = self.session.skill_table()
        if tbl is None:
            return
        src = tbl.rows[self._cur_skill_idx]
        new_key = simpledialog.askstring(
            "复制为新特技", "输入新特技内部编号 (建议以 SID_G0_ 或 SID_CUSTOM_ 开头):",
            initialvalue=f"{src.key}_Copy", parent=self,
        )
        if not new_key:
            return
        new_zh = simpledialog.askstring(
            "新特技中文名称", "输入新特技中文名称 (留空则沿用原名称标签):",
            initialvalue=f"{self.session.skill_name(src.key)}·改", parent=self,
        )
        slug = new_key.removeprefix("SID_")
        name_lbl = f"MSID_{slug}" if new_zh else ""
        help_lbl = f"MSID_H_{slug}" if new_zh and src.values.get("ヘルプ") else ""
        help_zh = self.session.skill_msg_text(str(src.values.get("ヘルプ", ""))) if help_lbl else ""
        try:
            new_idx = self.session.clone_skill_row(
                self._cur_skill_idx,
                new_key,
                new_name_label=name_lbl,
                new_name_zh=new_zh if name_lbl else None,
                new_help_label=help_lbl,
                new_help_zh=help_zh if help_lbl else None,
            )
        except Exception as exc:
            messagebox.showerror("复制失败", str(exc), parent=self)
            return
        self._cur_skill_idx = new_idx
        self._refresh_skill_list(keep_iid=f"S:{new_idx}")
        self._populate_skill_form(new_idx)
        self._rendered_rev = self.session._session_rev
        self._update_dirty_lbl()
        self._set_status(f"已克隆创建新特技 {new_key}")
        self._notify_data_changed()

    def _revert_skill(self, to_vanilla: bool) -> None:
        if not self.session or self._cur_skill_idx is None:
            return
        outcome = guard_ui.guarded_edit(self, self.session.skill_table().rows[self._cur_skill_idx].key, lambda trial: trial.revert_skill_row(self._cur_skill_idx, to_vanilla=to_vanilla))
        if outcome is None:
            return False
        ok = outcome.value
        if not ok:
            messagebox.showinfo("提示", "该条目在目标基线中不存在，无法恢复。", parent=self)
            return
        self._refresh_skill_list(keep_iid=f"S:{self._cur_skill_idx}")
        self._populate_skill_form(self._cur_skill_idx)
        self._rendered_rev = self.session._session_rev
        self._update_dirty_lbl()
        self._set_status("已恢复该特技数值")
        self._notify_data_changed()

    def _delete_skill(self) -> None:
        if not self.session or self._cur_skill_idx is None:
            return
        tbl = self.session.skill_table()
        if tbl is None:
            return
        row = tbl.rows[self._cur_skill_idx]
        if not messagebox.askyesno("确认删除", f"确认从当前 Skill.bin 删除新增特技 {row.key}？", parent=self):
            return
        try:
            if not guard_ui.guarded_delete(self, row.key, "delete_added_skill_row", self._cur_skill_idx):
                return
        except Exception as exc:
            messagebox.showerror("无法删除", str(exc), parent=self)
            return
        self._cur_skill_idx = None
        self._skill_form_snapshot = None
        self._refresh_skill_list()
        self._rendered_rev = self.session._session_rev
        self._update_dirty_lbl()
        self._set_status(f"已删除 {row.key}")
        self._notify_data_changed()

    # ------------------------------------------------------------------ Ranges Actions
    def select_range_group(self, group):
        if self._cur_range_name != group and self._range_grid_snapshot is not None:
            if self._snapshot_range_grid() != self._range_grid_snapshot:
                messagebox.showinfo("未应用草稿", "请先处理当前范围草稿。", parent=self)
                return False
        self._subview.set("ranges")
        self._on_subview_change()
        if self._cur_range_name == group:
            return True
        self._refresh_range_list()
        if not self.range_tree.exists(group):
            return False
        self.range_tree.selection_set(group)
        self.range_tree.see(group)
        self._on_range_select()
        return True

    def _refresh_range_list(self) -> None:
        self.range_tree.delete(*self.range_tree.get_children())
        if not self.session:
            return
        rt = self.session.skill_range_table()
        if rt is None:
            return
        q = self._range_q.get().strip().lower()
        for g in rt.groups:
            if q and q not in g.name.lower():
                continue
            info = skc.parse_range_grid(g)
            self.range_tree.insert(
                "", "end", iid=g.name, text=g.name,
                values=(f"{info['width']}x{info['height']}", info["active_count"]),
            )

    def _on_range_select(self, _e=None) -> None:
        sel = self.range_tree.selection()
        if not sel or not self.session:
            return
        rt = self.session.skill_range_table()
        if rt is None:
            return
        grp = next((g for g in rt.groups if g.name == sel[0]), None)
        if grp is None:
            return
        self._cur_range_name = grp.name
        info = skc.parse_range_grid(grp)
        self._cur_range_grid = [list(r) for r in info["rows"]]
        self._range_grid_snapshot = self._snapshot_range_grid()
        self.r_title.configure(text=f"{grp.name} · {info['width']}x{info['height']} (生效格 {info['active_count']})")
        self._draw_range_canvas()

    def _draw_range_canvas(self) -> None:
        self.range_canvas.delete("all")
        rows = self._cur_range_grid
        if not rows:
            self.range_canvas.configure(scrollregion=(0, 0, 200, 200))
            return
        cell = 30
        pad = 14
        max_cols = max((len(r) for r in rows), default=0)
        total_w = pad * 2 + max_cols * cell
        total_h = pad * 2 + len(rows) * cell
        self.range_canvas.configure(scrollregion=(0, 0, total_w, total_h))
        empty_fill = self.p.get("raised", self.p["card"])
        outline = self.p.get("border", "#363d4f")
        for y, r in enumerate(rows):
            for x, val in enumerate(r):
                x0 = pad + x * cell
                y0 = pad + y * cell
                x1 = x0 + cell - 3
                y1 = y0 + cell - 3
                if val == 1:
                    fill, txt = "#e0a94f", "1"
                elif val == 2:
                    fill, txt = "#4e84eb", "2"
                elif val > 0:
                    fill, txt = "#4caf7d", str(val)
                else:
                    fill, txt = empty_fill, ""
                self.range_canvas.create_rectangle(x0, y0, x1, y1, fill=fill, outline=outline)
                if txt:
                    self.range_canvas.create_text((x0 + x1) / 2, (y0 + y1) / 2, text=txt, fill="#ffffff", font=("Menlo", 11, "bold"))

    def _on_range_canvas_click(self, event: tk.Event) -> None:
        if not self._cur_range_grid:
            return
        cell = 30
        pad = 14
        gx = int(self.range_canvas.canvasx(event.x) - pad) // cell
        gy = int(self.range_canvas.canvasy(event.y) - pad) // cell
        if 0 <= gy < len(self._cur_range_grid) and 0 <= gx < len(self._cur_range_grid[gy]):
            cur = self._cur_range_grid[gy][gx]
            self._cur_range_grid[gy][gx] = 2 if cur == 0 else (1 if cur == 2 else 0)
            self._draw_range_canvas()

    def _add_range_row(self) -> None:
        if not self._cur_range_grid:
            return
        w = len(self._cur_range_grid[0])
        self._cur_range_grid.append([0] * w)
        self._draw_range_canvas()

    def _remove_range_row(self) -> None:
        if len(self._cur_range_grid) <= 1:
            return
        self._cur_range_grid.pop()
        self._draw_range_canvas()

    def _apply_range_edit(self) -> bool:
        if not self.session or not self._cur_range_name or not self._cur_range_grid:
            return False
        try:
            outcome = guard_ui.guarded_edit(self, "", lambda trial: trial.update_range_group(self._cur_range_name, self._cur_range_grid),
                template=guard_ui.guard.template_key("skill_range", self._cur_range_name))
            if outcome is None:
                return False
        except Exception as exc:
            messagebox.showerror("保存范围失败", str(exc), parent=self)
            return False
        keep = self._cur_range_name
        self._range_grid_snapshot = self._snapshot_range_grid()
        self._refresh_range_list()
        if self.range_tree.exists(keep):
            self.range_tree.selection_set(keep)
        self._update_dirty_lbl()
        self._set_status(f"已更新范围矩阵 {self._cur_range_name} (Skill.bin)")
        self._notify_data_changed()
        return True

    # ------------------------------------------------------------------ Blessings Actions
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

    # ------------------------------------------------------------------ DLC Read-Only Actions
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

    # ------------------------------------------------------------------ Dirty & Export
    def _update_dirty_lbl(self) -> None:
        if not self.session:
            self.dirty_lbl.configure(text="未加载")
            return
        _s_dirty, _smsg_dirty, diff_tables = self.session.skill_dirty_summary()
        parts = []
        if self.session._skill_dirty:
            parts.append("Skill.bin 已修改(未保存)")
        if self.session._skill_msg_dirty:
            parts.append("Skill.msbt 已修改(未保存)")
        if self.session._item_dirty:
            parts.append("Item.bin 已修改(未保存)")
        if self.session._legion_dirty:
            parts.append("Legion.bin 已修改(未保存)")
        if self.session._msg_dirty:
            parts.append("Item.msbt 已修改(未保存)")
        status = " · ".join(parts) if parts else "当前无未保存改动"
        self.dirty_lbl.configure(text=f"{status} · 相对原版 Skill.bin 共有 {diff_tables} 张表有差异")

    def _save_to_mod(self) -> None:
        def _after_save(_res: dict[str, Any]) -> None:
            self.refresh_all_views()
            if self._on_session_saved:
                self._on_session_saved()

        self._run_save_to_mod(
            require_mod_root=True,
            confirm_note_fn=lambda: (
                "\n（将同步更新 .plan、resources.bin 与 resource-manifest.json，并自动生成 .bak 备份）"
                if self.session.is_g0_mod()
                else "\n（将自动生成 .bak 备份）"
            ),
            on_saved=_after_save,
            status_msg_fn=lambda _res: f"已保存到 {self.session.mod_data_root}",
            format_msg=lambda res: "已保存文件：\n" + "\n".join(res["files"]) + (
                "\n已同步更新 G0 .plan 与 SHA256 校验。" if res.get("g0_synced") else ""
            ),
        )

    def _export_project(self) -> None:
        self._run_export_project(
            format_msg=lambda manifest, _dest: (
                f"已生成补丁工程：\nGameData 补丁：{manifest['gamedata_patches']}\nMsg 补丁：{manifest['msg_patches']}"
            ),
        )

    def _export_romfs(self) -> None:
        self._run_export_romfs(
            export_kwargs={"include_base_mod": False},
            format_msg=lambda counts, out_dir: (
                f"已导出到：{out_dir}\nGameData：{counts['gamedata']} 个\nMsg：{counts['msg']} 个"
            ),
        )
