"""job_config_ui.py - Tkinter UI panel for the FEFW Job (兵种与转职) editor.

Phase 1 scope:
- Left job browser with Chinese/Japanese/JID search and multi-dimensional filters
  (defaults to hiding dismount and enemy/placeholder classes).
- Right 7-tab editor: 基础信息, 能力与成长, 武器与资质, 技能与战技, 转职与限制,
  坐骑与移动, 全部字段与引用.
- Full MSBT text editing with shared-label warnings and independent key forking.
- Cross-editor jumps to Skill, Item, and Person editors, plus live sync callbacks.
- Reserved icon slot (via GameAssetResolver.load_job_icon) and inferred-field labels.
- No new-job cloning UI in Phase 1 (deferred to Phase 3 after runtime verification).
"""
from __future__ import annotations

import mod_ref_ui as guard_ui

from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk
from typing import Any, Callable

import g0_plan
import game_assets as ga
import job_config as jc
from job_config_ui_combat_cc import JobCombatCcUiMixin
from job_config_ui_dialogs import (
    _BatchEditJobsDialog,
    _ConditionGroupDialog,
    _MultiJobPickerDialog,
    _SimpleListPickerDialog,
    _fmt_short,
    _parse_ref_id,
)
from job_config_ui_inspect import JobInspectUiMixin
from job_config_ui_mount_support import JobMountSupportUiMixin
import mod_ref_index as mri
from mod_ui_theme import ModernTabs, ScrollablePanel, ScrolledTreeview, SectionCard, style_text_widget
from mod_ui_widgets import BaseModEditorFrame, TreeThumbHydrator, draw_icon_backdrop


class JobConfigEditorFrame(
    JobMountSupportUiMixin,
    JobCombatCcUiMixin,
    JobInspectUiMixin,
    BaseModEditorFrame,
):
    """Main Tkinter editor panel for `Job.bin` & `Job.msbt.zst`."""

    _managed_after_attrs = ("_filter_after_id", "_raw_search_after_id")

    def __init__(
        self,
        parent: tk.Misc,
        palette: dict[str, str],
        set_status: Callable[[str], None],
        *,
        on_open_skill: Callable[[str], None] | None = None,
        on_open_item: Callable[[str], None] | None = None,
        on_open_person: Callable[[str], None] | None = None,
        on_job_changed: Callable[[], None] | None = None,
        romfs_dir: Path | None = None,
        on_romfs_change: Callable[[Path | None], None] | None = None,
        on_open_global_ref: Callable[[str], None] | None = None,
        on_jump_ref: Callable[[mri.RefJumpTarget], Any] | None = None,
    ) -> None:
        super().__init__(parent, palette, set_status, on_romfs_change=on_romfs_change)
        self._on_open_skill = on_open_skill
        self._on_open_item = on_open_item
        self._on_open_person = on_open_person
        self._on_job_changed = on_job_changed
        self._on_open_global_ref = on_open_global_ref
        self._on_jump_ref = on_jump_ref

        self.session: jc.JobConfigSession | None = None
        self._cur_jid: str | None = None
        self._rendered_rev = -1
        self._rendered_companion_rev: Any = None
        self._populating = False
        self._form_dirty = False
        self._suppress_select_guard = False
        self._suppress_filter_trace = False
        self._filter_after_id: str | None = None
        self._raw_search_after_id: str | None = None
        self._raw_tab_loaded_key: Any = None
        self._appearance_tab_loaded_key: Any = None
        self._growth_tab_loaded_key: Any = None
        self._last_char_links: dict[str, list[tuple[str, str]]] | None = None
        self._growth_learn_cache: dict[str, Any] | None = None
        self._job_icon_photo: tk.PhotoImage | None = None
        self._header_icon_photo: tk.PhotoImage | None = None
        self.asset_resolver = ga.GameAssetResolver(romfs_root=romfs_dir)
        self._job_thumb_hydrator = self._register_hydrator(
            TreeThumbHydrator(
                self,
                get_tree=lambda: getattr(self, "job_tree", None),
                load_thumb=self._load_job_row_thumb,
                is_active=lambda: bool(self.session),
                batch_size=24,
                delay_ms=10,
            )
        )

        # Left filter state
        self._search_var = tk.StringVar()
        self._filter_rank = tk.StringVar(value="全部")
        self._filter_sex = tk.StringVar(value="全部")
        self._filter_move = tk.StringVar(value="全部")
        self._filter_weapon = tk.StringVar(value="全部")
        self._filter_skill = tk.StringVar()
        self._only_modified = tk.BooleanVar(value=False)
        self._show_dismount = tk.BooleanVar(value=False)
        self._show_enemy = tk.BooleanVar(value=False)

        # Form state
        self._basic_vars: dict[str, tk.StringVar] = {}
        self._stat_vars: dict[str, tk.StringVar] = {}
        self._stat_entries: dict[str, ttk.Entry] = {}
        self._weapon_bonus_vars: dict[str, tk.StringVar] = {}
        self._weapon_cc_vars: dict[str, tk.StringVar] = {}
        self._shared_choice_vars: dict[str, tk.StringVar] = {}
        self._active_skill_cat = tk.StringVar(value="所持スキル")
        self._growth_learn_mode = tk.StringVar(value="当前兵种可用资质 (LID_汎用)")
        self._cc_vars: dict[str, tk.StringVar] = {}
        self._mount_vars: dict[str, tk.StringVar] = {}
        self._cur_ride_id: str = ""
        self._ride_dirty: bool = False
        self._ride_populating: bool = False
        self._ride_sel_var = tk.StringVar()
        self._ride_scalar_vars: dict[str, tk.StringVar] = {}
        self._ride_tier_var = tk.StringVar(value="Lv1")
        self._ride_cur_tier: int = 1
        self._ride_stat_vars: dict[str, tk.StringVar] = {}
        self._ride_stat_entries: dict[str, ttk.Entry] = {}
        self._ride_scalar_widgets: list[tk.Widget] = []
        self._sup_bind_var = tk.StringVar()
        self._sup_group_var = tk.StringVar()
        self._sup_cell_vars: list[dict[str, tk.StringVar]] = []
        self._sup_cell_entries: list[dict[str, ttk.Entry]] = []
        self._cur_support_group: str = ""
        self._support_dirty: bool = False
        self._support_populating: bool = False
        self._raw_search = tk.StringVar()
        self._raw_only_changed = tk.BooleanVar(value=False)

        self._build_ui()
        self.apply_theme(palette)

    def set_romfs_dir(self, path: Path | None, *, notify_parent: bool = True) -> None:
        norm = ga.resolve_romfs_root(path)
        self.asset_resolver.set_roots(
            vanilla_root=self.session.van_base_root if self.session else None,
            mod_root=self.session.mod_data_root if self.session else None,
            romfs_root=norm,
        )
        if self.session is not None:
            self.session.set_romfs_root(norm)
        if notify_parent and self._on_romfs_change is not None:
            self._on_romfs_change(norm)
        self._appearance_tab_loaded_key = None
        self._job_thumb_hydrator.cancel()
        self._job_thumb_hydrator.clear_refs()
        if self.session:
            self._refresh_job_list(keep_jid=self._cur_jid)
        if self.session and self._cur_jid:
            row = self.session.find_job_row(self._cur_jid)
            if row is not None:
                self._refresh_header_icon(self._cur_jid, str(row.values.get("アイコン名", "") or ""))
            self._refresh_appearance_tab_if_active(force=True)

    def _pick_romfs_dir(self) -> None:
        self._pick_romfs_dir_dialog("选择解包后的完整游戏 RomFS 目录（含 Layout/Textures/*.arc.zst）")

    def load_session(
        self,
        van_root: Path,
        mod_root: Path | None = None,
        *,
        item_skill_session: Any | None = None,
        person_session: Any | None = None,
    ) -> None:
        self.set_session(
            jc.JobConfigSession(
                van_root,
                mod_root,
                item_skill_session=item_skill_session,
                person_session=person_session,
            )
        )

    def set_session(self, session: jc.JobConfigSession) -> None:
        self.session = session
        self._cur_jid = None
        self._rendered_rev = -1
        self._rendered_companion_rev = None
        self._form_dirty = False
        self._cur_support_group = ""
        self._support_dirty = False
        self._cur_ride_id = ""
        self._ride_dirty = False
        self._job_thumb_hydrator.cancel()
        self._job_thumb_hydrator.clear_refs()
        self._raw_tab_loaded_key = None
        self._appearance_tab_loaded_key = None
        self._growth_tab_loaded_key = None
        self._last_char_links = None
        self._growth_learn_cache = None
        self.asset_resolver.set_roots(
            vanilla_root=session.van_base_root,
            mod_root=session.mod_data_root,
            romfs_root=self.asset_resolver.romfs_root,
        )
        session.set_romfs_root(self.asset_resolver.romfs_root)
        n_rows = len(session.jobs_table().rows)
        src_path = (
            (session.mod_gd / "Job.bin")
            if (session.mod_gd and (session.mod_gd / "Job.bin").is_file())
            else (session.van_gd / "Job.bin")
        )
        parts = src_path.parts
        src_short = ".../" + "/".join(parts[-3:]) if len(parts) > 3 else str(src_path)
        g0_tag = " [g0-data 增量模式]" if session.is_g0_mod() else ""
        self.source_lbl.configure(text=f"数据源: {src_short}{g0_tag} · 共 {n_rows} 条兵种")
        self._refresh_static_comboboxes()
        self.refresh_all_views(force=True)
        self._set_status(f"兵种编辑器就绪：共 {n_rows} 条兵种")

    def has_unapplied_draft(self) -> bool:
        return bool(
            self.session
            and (
                (self._cur_jid and self._form_dirty)
                or (self._cur_support_group and self._support_dirty)
                or (self._cur_ride_id and self._ride_dirty)
            )
        )

    def has_unsaved_changes(self) -> bool:
        return bool((self.session and self.session.has_unsaved_changes()) or self.has_unapplied_draft())

    def _refresh_companion_readonly_views(self) -> None:
        if not self.session:
            return
        if self._filter_skill.get().strip():
            self._refresh_job_list(keep_jid=self._cur_jid)
        if not self._cur_jid or self.session.find_job_row(self._cur_jid) is None:
            return
        self._refresh_dedicated_equip_tree()
        self._refresh_skill_tree()
        self._refresh_banned_tree()
        self._refresh_char_link_tree()
        self._refresh_mount_detail()
        if self._cur_ride_id:
            self._refresh_ride_skill_trees(self._cur_ride_id)
        self._growth_tab_loaded_key = None
        self._refresh_growth_learn_if_active(force=True)
        self._appearance_tab_loaded_key = None
        self._refresh_appearance_tab_if_active(force=True)
        self._raw_tab_loaded_key = None
        self._refresh_raw_tab_if_active(force=True)

    def refresh_all_views(self, *, force: bool = False) -> None:
        if not self.session:
            return
        cur_rev = self.session._session_rev
        comp_rev = (self.session._person_companion_rev(), self.session._item_skill_companion_rev())
        if not force and self._rendered_rev == cur_rev:
            if self._rendered_companion_rev != comp_rev:
                self._rendered_companion_rev = comp_rev
                self._refresh_companion_readonly_views()
            self._update_dirty_lbl()
            return
        if not force and self.has_unapplied_draft() and self._cur_jid and self.session.find_job_row(self._cur_jid) is not None:
            # Never overwrite an active unapplied form/support draft on cross-editor return
            self._rendered_rev = cur_rev
            self._rendered_companion_rev = comp_rev
            self._refresh_job_list(keep_jid=self._cur_jid)
            self._refresh_companion_readonly_views()
            self._update_dirty_lbl()
            return
        self._rendered_rev = cur_rev
        self._rendered_companion_rev = comp_rev
        self._refresh_job_list(keep_jid=self._cur_jid)
        if self._cur_jid and self.session.find_job_row(self._cur_jid) is not None:
            self._populate_job(self._cur_jid)
        elif self.job_tree.get_children():
            first = self.job_tree.get_children()[0]
            self._suppress_select_guard = True
            try:
                self.job_tree.selection_set(first)
            finally:
                self._suppress_select_guard = False
            self._populate_job(first)
        self._update_dirty_lbl()

    def select_job_by_id(self, jid: str) -> bool:
        if not self.session or not jid or self.session.find_job_row(jid) is None:
            return False
        if jid == self._cur_jid:
            return True
        if not self._switch_to_job(jid):
            return False
        return True

    def _switch_to_job(self, target_jid: str) -> bool:
        """Unified handler for both programmatic jumps and manual Treeview selection."""
        if not self.session or not target_jid or self.session.find_job_row(target_jid) is None:
            return False
        if target_jid == self._cur_jid:
            return True
        applied_during_guard = False
        if self.has_unapplied_draft():
            ok, applied_during_guard = self._guard_unapplied_draft_detail(
                f"切换至 {target_jid}", refresh_on_apply=False
            )
            if not ok:
                if self._cur_jid and self.job_tree.exists(self._cur_jid):
                    self._suppress_select_guard = True
                    try:
                        self.job_tree.selection_set(self._cur_jid)
                        self.job_tree.focus(self._cur_jid)
                    finally:
                        self._suppress_select_guard = False
                return False

        # Ensure target is visible (and update origin status badge if previous job was just applied)
        if applied_during_guard:
            self._refresh_job_list(keep_jid=target_jid)
        if not self.job_tree.exists(target_jid):
            self._suppress_filter_trace = True
            try:
                self._search_var.set("")
                self._filter_rank.set("全部")
                self._filter_sex.set("全部")
                self._filter_move.set("全部")
                self._filter_weapon.set("全部")
                self._filter_skill.set("")
                self._only_modified.set(False)
                self._show_dismount.set(True)
                self._show_enemy.set(True)
            finally:
                self._suppress_filter_trace = False
            self._refresh_job_list(keep_jid=target_jid)
        if not self.job_tree.exists(target_jid):
            return False

        # Populate target first so self._cur_jid == target_jid before any async <<TreeviewSelect>> fires
        self._populate_job(target_jid)
        self._suppress_select_guard = True
        try:
            self.job_tree.selection_set(target_jid)
            self.job_tree.focus(target_jid)
            self.job_tree.see(target_jid)
        finally:
            self._suppress_select_guard = False
        return True

    def apply_theme(self, palette: dict[str, str]) -> None:
        self.p = palette
        self.job_tree.tag_configure("mod_added", foreground=self.p["added"])
        self.job_tree.tag_configure("mod_modified", foreground=self.p["modified"])
        self.job_tree.tag_configure("session_modified", foreground=self.p.get("edited", "#68b5ff"))
        self.job_tree.tag_configure("dismount", foreground=self.p["muted"])
        self.raw_tree.tag_configure("changed", foreground=self.p["modified"])
        self.raw_tree.tag_configure("inferred", foreground=self.p.get("muted", "#9099aa"))
        for sp in self._scroll_panels:
            sp.apply_theme(palette)
        for txt in (self.help_text, self.mount_detail_text, self.dismount_diff_text):
            style_text_widget(txt, palette, ("TkDefaultFont", 10))
        if hasattr(self, "_app_icon_canvas"):
            if self.session and self._cur_jid and self._is_appearance_tab_active():
                self._refresh_appearance_tab_if_active(force=True)
            else:
                draw_icon_backdrop(self._app_icon_canvas, palette, 72, 72)
                self._appearance_tab_loaded_key = None

    def _build_ui(self) -> None:
        self._scroll_panels: list[ScrollablePanel] = []

        # Top summary & export bar (pack right controls first so long paths never push export buttons off-screen)
        top = ttk.Frame(self, style="Section.TFrame", padding=(12, 8))
        top.pack(fill="x")
        export_bar = ttk.Frame(top, style="Card.TFrame")
        export_bar.pack(side="right")
        self.dirty_lbl = ttk.Label(export_bar, text="无未保存修改", style="Muted.TLabel")
        self.dirty_lbl.pack(side="left", padx=(0, 10))
        ttk.Button(export_bar, text="保存回当前 Mod", style="Accent.TButton", command=self._save_to_mod).pack(
            side="left", padx=(0, 6)
        )
        ttk.Button(export_bar, text="保存补丁工程…", command=self._export_project).pack(side="left", padx=(0, 6))
        ttk.Button(export_bar, text="导出 RomFS Mod…", command=self._export_romfs).pack(side="left")

        self.source_lbl = ttk.Label(top, text="未加载 Job.bin", style="Muted.TLabel")
        self.source_lbl.pack(side="left", fill="x", expand=True, padx=(0, 10))

        # Main horizontal split with initial sash sizing and draggable splitter
        self._paned = ttk.PanedWindow(self, orient="horizontal")
        self._paned.pack(fill="both", expand=True, pady=(8, 0))
        self._sash_set = False
        self._paned.bind("<Configure>", self._init_sash, add="+")

        # Left pane: Job list + filters
        left = ttk.Frame(self._paned, style="Section.TFrame", padding=10)
        self._paned.add(left, weight=3)
        self._build_left_panel(left)

        # Right pane: Header + 7 tabs
        right = ttk.Frame(self._paned, style="Section.TFrame", padding=10)
        self._paned.add(right, weight=7)
        self._build_right_panel(right)

    def _init_sash(self, event: tk.Event) -> None:
        if not self._sash_set and event.width > 640:
            self._sash_set = True
            try:
                target = max(300, min(420, int(event.width * 0.34)))
                self._paned.sashpos(0, target)
            except tk.TclError:
                pass

    def _build_left_panel(self, parent: ttk.Frame) -> None:
        hdr = ttk.Frame(parent, style="Card.TFrame")
        hdr.pack(fill="x")
        ttk.Label(hdr, text="兵种列表", style="SectionTitle.TLabel").pack(side="left")
        self._count_lbl = ttk.Label(hdr, text="", style="Muted.TLabel")
        self._count_lbl.pack(side="right")

        # Search row
        srow = ttk.Frame(parent, style="Card.TFrame")
        srow.pack(fill="x", pady=(6, 4))
        ttk.Label(srow, text="搜索:", style="Muted.TLabel").pack(side="left")
        ent = ttk.Entry(srow, textvariable=self._search_var)
        ent.pack(side="left", fill="x", expand=True, padx=(4, 0))
        self._search_var.trace_add("write", lambda *_a: self._schedule_filter_refresh())

        # Filter grid
        fgrid = ttk.Frame(parent, style="Card.TFrame")
        fgrid.pack(fill="x", pady=(2, 4))
        fgrid.columnconfigure(1, weight=1)
        fgrid.columnconfigure(3, weight=1)

        ttk.Label(fgrid, text="阶位:", style="Muted.TLabel").grid(row=0, column=0, sticky="w", pady=2)
        cb_rank = ttk.Combobox(
            fgrid, state="readonly", textvariable=self._filter_rank, width=10,
            values=("全部", *(f"{k}: {v}" for k, v in jc.RANK_LABELS.items())),
        )
        cb_rank.grid(row=0, column=1, sticky="ew", padx=(4, 8), pady=2)
        cb_rank.bind("<<ComboboxSelected>>", lambda _e: self._refresh_job_list(keep_jid=self._cur_jid))

        ttk.Label(fgrid, text="性别:", style="Muted.TLabel").grid(row=0, column=2, sticky="w", pady=2)
        cb_sex = ttk.Combobox(
            fgrid, state="readonly", textvariable=self._filter_sex, width=10,
            values=("全部", *(f"{k}: {v}" for k, v in jc.SEX_LABELS.items())),
        )
        cb_sex.grid(row=0, column=3, sticky="ew", padx=(4, 0), pady=2)
        cb_sex.bind("<<ComboboxSelected>>", lambda _e: self._refresh_job_list(keep_jid=self._cur_jid))

        ttk.Label(fgrid, text="移动:", style="Muted.TLabel").grid(row=1, column=0, sticky="w", pady=2)
        cb_mv = ttk.Combobox(
            fgrid, state="readonly", textvariable=self._filter_move, width=10,
            values=("全部", *(f"{k}: {v}" for k, v in jc.MOVE_TYPE_LABELS.items())),
        )
        cb_mv.grid(row=1, column=1, sticky="ew", padx=(4, 8), pady=2)
        cb_mv.bind("<<ComboboxSelected>>", lambda _e: self._refresh_job_list(keep_jid=self._cur_jid))

        ttk.Label(fgrid, text="武器:", style="Muted.TLabel").grid(row=1, column=2, sticky="w", pady=2)
        cb_wp = ttk.Combobox(
            fgrid, state="readonly", textvariable=self._filter_weapon, width=10,
            values=("全部", *(f"{jp} ({zh})" for _i, jp, zh, _c in jc.WEAPON_APTITUDE_FIELDS)),
        )
        cb_wp.grid(row=1, column=3, sticky="ew", padx=(4, 0), pady=2)
        cb_wp.bind("<<ComboboxSelected>>", lambda _e: self._refresh_job_list(keep_jid=self._cur_jid))

        ttk.Label(fgrid, text="技能:", style="Muted.TLabel").grid(row=2, column=0, sticky="w", pady=2)
        sk_ent = ttk.Entry(fgrid, textvariable=self._filter_skill)
        sk_ent.grid(row=2, column=1, columnspan=3, sticky="ew", padx=(4, 0), pady=2)
        self._filter_skill.trace_add("write", lambda *_a: self._schedule_filter_refresh())

        # Checkboxes
        cbox = ttk.Frame(parent, style="Card.TFrame")
        cbox.pack(fill="x", pady=(2, 6))
        ttk.Checkbutton(
            cbox, text="仅修改", variable=self._only_modified,
            command=lambda: self._refresh_job_list(keep_jid=self._cur_jid),
        ).pack(side="left")
        ttk.Checkbutton(
            cbox, text="显示下马形态", variable=self._show_dismount,
            command=lambda: self._refresh_job_list(keep_jid=self._cur_jid),
        ).pack(side="left", padx=(8, 0))
        ttk.Checkbutton(
            cbox, text="显示敌方/占位", variable=self._show_enemy,
            command=lambda: self._refresh_job_list(keep_jid=self._cur_jid),
        ).pack(side="left", padx=(8, 0))

        # Job Treeview
        cols = ("rank", "sex", "move_type", "move", "mount", "origin", "jid")
        wrap = ScrolledTreeview(parent, columns=cols, show="tree headings", selectmode="browse")
        wrap.pack(fill="both", expand=True)
        self.job_tree = wrap.tree
        self.job_tree.heading("#0", text="兵种名称", anchor="w")
        self.job_tree.heading("rank", text="阶位", anchor="w")
        self.job_tree.heading("sex", text="性别", anchor="w")
        self.job_tree.heading("move_type", text="移动类型", anchor="w")
        self.job_tree.heading("move", text="移动", anchor="e")
        self.job_tree.heading("mount", text="坐骑", anchor="w")
        self.job_tree.heading("origin", text="来源", anchor="w")
        self.job_tree.heading("jid", text="JID", anchor="w")
        self.job_tree.column("#0", width=96, minwidth=64)
        self.job_tree.column("rank", width=46, minwidth=34, stretch=False)
        self.job_tree.column("sex", width=42, minwidth=32, stretch=False)
        self.job_tree.column("move_type", width=56, minwidth=40, stretch=False)
        self.job_tree.column("move", width=34, minwidth=28, stretch=False)
        self.job_tree.column("mount", width=56, minwidth=36)
        self.job_tree.column("origin", width=54, minwidth=40, stretch=False)
        self.job_tree.column("jid", width=96, minwidth=50)
        self.job_tree.bind("<<TreeviewSelect>>", self._on_job_select)

    def _build_right_panel(self, parent: ttk.Frame) -> None:
        # Header row 1: Title + subtitle + reserved icon slot
        hdr = ttk.Frame(parent, style="Card.TFrame")
        hdr.pack(fill="x", pady=(0, 4))

        left_h = ttk.Frame(hdr, style="Card.TFrame")
        left_h.pack(side="left", fill="x", expand=True)
        self.job_title_lbl = ttk.Label(left_h, text="请选择一个兵种", style="SectionTitle.TLabel")
        self.job_title_lbl.pack(anchor="w")
        self.job_sub_lbl = ttk.Label(left_h, text="", style="Muted.TLabel")
        self.job_sub_lbl.pack(anchor="w")

        # Reserved icon slot (Phase 1 placeholder interface)
        self.icon_slot_lbl = ttk.Label(hdr, text="[图标预留位]", style="Muted.TLabel", padding=(6, 2))
        self.icon_slot_lbl.pack(side="right", padx=(8, 0))

        # Header row 2: Dedicated full-width action buttons so buttons never clip on narrow screens
        btns = ttk.Frame(parent, style="Card.TFrame")
        btns.pack(fill="x", pady=(0, 8))
        ttk.Button(btns, text="应用当前修改", style="Accent.TButton", command=self._apply_current_form).pack(
            side="left", padx=(0, 6)
        )
        ttk.Button(btns, text="撤销当前修改", style="Small.TButton", command=self._undo_current_job).pack(
            side="left", padx=(0, 6)
        )
        ttk.Button(btns, text="恢复原版", style="Small.TButton", command=self._restore_current_vanilla).pack(
            side="left", padx=(0, 10)
        )
        ttk.Button(btns, text="批量修改…", style="Small.TButton", command=self._open_batch_edit_dialog).pack(side="left")
        if self._on_open_global_ref is not None:
            ttk.Button(btns, text="查全局引用", style="Small.TButton", command=self._on_click_global_ref).pack(
                side="left", padx=(10, 0)
            )

        # 9 Tabs (keeping 全部字段与引用 as the rightmost tab)
        self.tabs = ModernTabs(parent, style="Card.TFrame")
        self.tabs.pack(fill="both", expand=True)

        self._tab_basic = self._make_scroll_tab("基础信息")
        self._tab_basic_panel = self._scroll_panels[-1]
        self._tab_stats = self._make_scroll_tab("能力与成长")
        self._tab_weapons = self._make_scroll_tab("武器与资质")
        self._tab_skills = ttk.Frame(self.tabs, style="Card.TFrame")
        self.tabs.add(self._tab_skills, text="技能与战技")
        self._tab_cc = self._make_scroll_tab("转职与限制")
        self._tab_mount = self._make_scroll_tab("坐骑与移动")
        self._tab_mount_panel = self._scroll_panels[-1]
        self._tab_support = self._make_scroll_tab("支援效果")
        self._tab_support_panel = self._scroll_panels[-1]
        self._tab_appearance = self._make_scroll_tab("外观与资源")
        self._tab_appearance_panel = self._scroll_panels[-1]
        self._tab_raw = ttk.Frame(self.tabs, style="Card.TFrame")
        self.tabs.add(self._tab_raw, text="全部字段与引用")

        self._build_basic_tab(self._tab_basic)
        self._build_stats_tab(self._tab_stats)
        self._build_weapons_tab(self._tab_weapons)
        self._build_skills_tab(self._tab_skills)
        self._build_cc_tab(self._tab_cc)
        self._build_mount_tab(self._tab_mount)
        self._build_support_tab(self._tab_support)
        self._build_appearance_tab(self._tab_appearance)
        self._build_raw_tab(self._tab_raw)
        self._bind_draft_tracers()
        self.tabs.bind("<<NotebookTabChanged>>", self._on_tab_changed)

    def _bind_draft_tracers(self) -> None:
        for k, v in self._basic_vars.items():
            if k not in ("JID", "名前_key", "ヘルプ_key"):
                v.trace_add("write", self._mark_form_dirty)
        for v in self._stat_vars.values():
            v.trace_add("write", self._mark_form_dirty)
        for v in self._weapon_bonus_vars.values():
            v.trace_add("write", self._mark_form_dirty)
        for v in self._weapon_cc_vars.values():
            v.trace_add("write", self._mark_form_dirty)
        for v in self._shared_choice_vars.values():
            v.trace_add("write", self._mark_form_dirty)
        for v in self._cc_vars.values():
            v.trace_add("write", self._mark_form_dirty)
        for v in self._mount_vars.values():
            v.trace_add("write", self._mark_form_dirty)
        self.help_text.bind("<<Modified>>", self._on_help_text_modified)

    def _mark_form_dirty(self, *_args: Any) -> None:
        if self._populating or not self.session or not self._cur_jid:
            return
        if not self._form_dirty:
            self._form_dirty = True
            self._update_dirty_lbl()

    def _on_help_text_modified(self, _e=None) -> None:
        if self._populating:
            self.help_text.edit_modified(False)
            return
        if self.help_text.edit_modified():
            self.help_text.edit_modified(False)
            self._mark_form_dirty()

    def _discard_current_draft(self) -> None:
        """Restore all form widgets (and support/ride drafts) back to the session's applied state."""
        if self.session and self._cur_support_group and self._support_dirty:
            self._populate_support_group(self._cur_support_group)
        self._support_dirty = False
        if self.session and self._cur_ride_id and self._ride_dirty:
            self._populate_ride_editor(self._cur_ride_id)
        self._ride_dirty = False
        if self.session and self._cur_jid and self.session.find_job_row(self._cur_jid) is not None:
            self._populate_job(self._cur_jid)
        else:
            self._form_dirty = False
            self._update_dirty_lbl()

    def _guard_unapplied_draft_detail(
        self,
        action_label: str,
        *,
        refresh_on_apply: bool = True,
    ) -> tuple[bool, bool]:
        """Prompt when unapplied form, support-matrix, or ride edits exist. Returns `(proceed, applied_now)`."""
        if not self.has_unapplied_draft():
            return (True, False)
        parts: list[str] = []
        if self._cur_jid and self._form_dirty:
            parts.append(f"兵种表单 ({self._cur_jid})")
        if self._cur_support_group and self._support_dirty:
            parts.append(f"支援效果分组 ({self._cur_support_group})")
        if self._cur_ride_id and self._ride_dirty:
            parts.append(f"坐骑配置 ({self._cur_ride_id})")
        ans = messagebox.askyesnocancel(
            "存在未应用的表单修改",
            f"当前{'、'.join(parts)}有尚未应用的修改。\n"
            f"在「{action_label}」前是否先应用这些修改？\n\n"
            "• 是：先应用当前修改再继续\n"
            "• 否：放弃当前草稿并继续\n"
            "• 取消：留在当前页面",
            parent=self,
        )
        if ans is None:
            return (False, False)
        if ans is True:
            applied_any = False
            if self._cur_support_group and self._support_dirty:
                if not self._apply_support_group_edits():
                    return (False, False)
                applied_any = True
            if self._cur_ride_id and self._ride_dirty:
                if not self._apply_ride_edits():
                    return (False, False)
                applied_any = True
            if self._cur_jid and self._form_dirty:
                if not self._apply_current_form(refresh_ui=refresh_on_apply):
                    return (False, False)
                applied_any = True
            return (True, applied_any)
        self._discard_current_draft()
        return (True, False)

    def _guard_unapplied_draft(self, action_label: str) -> bool:
        ok, _applied = self._guard_unapplied_draft_detail(action_label, refresh_on_apply=True)
        return ok

    def _field_has_unapplied_draft(self, uname: str) -> bool:
        if not self.has_unapplied_draft() or not self.session or not self._cur_jid:
            return False
        row = self.session.find_job_row(self._cur_jid)
        if row is None:
            return False
        try:
            if uname in self._stat_vars:
                return self._stat_vars[uname].get().strip() != str(row.values.get(uname, 0))
            if uname in self._weapon_bonus_vars:
                return self._weapon_bonus_vars[uname].get().strip() != str(row.values.get(uname, -1))
            if uname in self._weapon_cc_vars:
                return jc.parse_enum_choice(self._weapon_cc_vars[uname].get()) != int(row.values.get(uname, 0))
            if uname in self._shared_choice_vars:
                return jc.parse_enum_choice(self._shared_choice_vars[uname].get()) != int(row.values.get(uname, jc.SHARED_CHOICE_NONE))
            if uname in ("ランク", "性別", "移動タイプ", "系統", "配備", "思考"):
                return jc.parse_enum_choice(self._basic_vars[uname].get()) != int(row.values.get(uname, 0))
            if uname == "支援効果":
                return self._basic_vars["支援効果"].get().strip() != str(row.values.get("支援効果", "") or "")
            if uname in ("難易度差分", "成長経験", "戦闘経験", "補正率", "アイコン名", "アセットフラグ"):
                return self._basic_vars[uname].get().strip() != str(row.values.get(uname, ""))
            if uname == "継続ターン":
                cur_s = str(row.values.get("継続ターン", 0))
                return (
                    self._basic_vars["継続ターン"].get().strip() != cur_s
                    or self._mount_vars["継続ターン"].get().strip() != cur_s
                )
            if uname in ("下級職", "上級職", "CC必要アイテム", "CC表示武器"):
                return self._parse_ref_id(self._cc_vars[uname].get()) != str(row.values.get(uname, "") or "")
            if uname == "不合格係数":
                return self._cc_vars[uname].get().strip() != str(row.values.get(uname, 0))
            if uname == "返還試験":
                return jc.parse_enum_choice(self._cc_vars["返還試験"].get()) != int(row.values.get("返還試験", 0))
            if uname == "乗り物":
                rid = self._parse_ref_id(self._mount_vars["乗り物"].get())
                return rid != str(row.values.get("乗り物", "") or "")
            if uname == "下馬先":
                return self._parse_ref_id(self._mount_vars["下馬先"].get()) != str(row.values.get("下馬先", "") or "")
            if uname in ("占有サイズ", "戦闘範囲小", "戦闘範囲大"):
                return self._mount_vars[uname].get().strip() != str(row.values.get(uname, 0))
            if uname == "名前":
                return self._basic_vars["名前_text"].get() != self.session.job_name(self._cur_jid)
            if uname == "ヘルプ":
                return self.help_text.get("1.0", "end-1c") != self.session.job_help(self._cur_jid)
        except Exception:
            return True
        return False

    def _guard_overlapping_draft(self, target_fields: list[str] | tuple[str, ...], action_label: str) -> bool:
        if any(self._field_has_unapplied_draft(f) for f in target_fields):
            return self._guard_unapplied_draft(action_label)
        return True

    def _on_tab_changed(self, _e=None) -> None:
        if self._is_raw_tab_active():
            self._refresh_raw_tab_if_active(force=False)
        elif self._is_appearance_tab_active():
            self._refresh_appearance_tab_if_active(force=False)
        elif self._is_skills_tab_active():
            self._refresh_growth_learn_if_active(force=False)

    def _sync_fields_to_widgets(self, fields: list[str] | tuple[str, ...]) -> None:
        """Refresh ONLY the widgets corresponding to `fields`, preserving unrelated unapplied form drafts."""
        if not self.session or not self._cur_jid:
            return
        jid = self._cur_jid
        row = self.session.find_job_row(jid)
        if row is None:
            return
        fset = set(fields)
        skill_fields = {sf for sf, _ in jc.SKILL_ARRAY_FIELDS}
        wp_by_idx = {i: f"{i}: {zh} ({jp})" for i, jp, zh, _c in jc.WEAPON_APTITUDE_FIELDS}
        prev_pop = self._populating
        self._populating = True
        try:
            st = self.session.job_status(jid)
            self.job_title_lbl.configure(text=f"{st.zh_name}  ({jid})")
            self.job_sub_lbl.configure(
                text=f"分类: {st.category} · 来源: {st.origin_status} · 阶位: {jc.RANK_LABELS.get(st.rank, st.rank)} · 移动力: {st.move_total}"
            )
            for u in fset:
                if u in self._stat_vars:
                    self._stat_vars[u].set(str(row.values.get(u, 0)))
                elif u in self._weapon_bonus_vars:
                    self._weapon_bonus_vars[u].set(str(row.values.get(u, -1)))
                elif u in self._weapon_cc_vars:
                    rank_v = int(row.values.get(u, 0))
                    self._weapon_cc_vars[u].set(f"{rank_v}: {jc.MASTERY_RANK_LABELS.get(rank_v, '未知')}")
                elif u in self._shared_choice_vars:
                    sv = int(row.values.get(u, jc.SHARED_CHOICE_NONE))
                    self._shared_choice_vars[u].set(
                        f"{jc.SHARED_CHOICE_NONE}: 无" if sv == jc.SHARED_CHOICE_NONE else wp_by_idx.get(sv, f"{sv}: 未知")
                    )
                elif u in ("ランク", "性別", "移動タイプ", "系統", "配備", "思考"):
                    self._basic_vars[u].set(jc.format_enum_value(u, int(row.values.get(u, 0))))
                elif u == "支援効果":
                    sup_v = str(row.values.get("支援効果", "") or "")
                    self._basic_vars["支援効果"].set(sup_v)
                    self._sup_bind_var.set(sup_v)
                    self._update_support_hint()
                    if self._cur_support_group:
                        self._refresh_support_users_tree(self._cur_support_group)
                elif u in ("難易度差分", "成長経験", "戦闘経験", "補正率", "アイコン名", "アセットフラグ"):
                    self._basic_vars[u].set(str(row.values.get(u, "")))
                elif u == "継続ターン":
                    val_s = str(row.values.get("継続ターン", 0))
                    self._basic_vars["継続ターン"].set(val_s)
                    self._mount_vars["継続ターン"].set(val_s)
                elif u in ("下級職", "上級職"):
                    self._cc_vars[u].set(self._fmt_job_ref(str(row.values.get(u, "") or "")))
                elif u in ("CC必要アイテム", "CC表示武器"):
                    self._cc_vars[u].set(self._fmt_item_ref(str(row.values.get(u, "") or "")))
                elif u == "不合格係数":
                    self._cc_vars[u].set(str(row.values.get(u, 0)))
                elif u == "返還試験":
                    self._cc_vars["返還試験"].set(jc.format_enum_value("返還試験", int(row.values.get("返還試験", 0))))
                elif u == "乗り物":
                    rid = str(row.values.get("乗り物", "") or "")
                    self._mount_vars["乗り物"].set(self._fmt_ride_ref(rid))
                    self._refresh_mount_detail()
                elif u == "下馬先":
                    self._mount_vars["下馬先"].set(self._fmt_job_ref(str(row.values.get("下馬先", "") or "")))
                elif u in ("占有サイズ", "戦闘範囲小", "戦闘範囲大"):
                    self._mount_vars[u].set(str(row.values.get(u, 0)))
                elif u == "名前":
                    name_key = str(row.values.get("名前", "") or "")
                    self._basic_vars["名前_key"].set(name_key)
                    self._basic_vars["名前_text"].set(self.session.job_name(jid))
                    self._update_shared_text_hints(jid, name_key, str(row.values.get("ヘルプ", "") or ""))
                elif u == "ヘルプ":
                    help_key = str(row.values.get("ヘルプ", "") or "")
                    self._basic_vars["ヘルプ_key"].set(help_key)
                    self.help_text.delete("1.0", "end")
                    self.help_text.insert("1.0", self.session.job_help(jid))
                    self.help_text.edit_modified(False)
                    self._update_shared_text_hints(jid, str(row.values.get("名前", "") or ""), help_key)
            if "専用装備" in fset:
                self._refresh_dedicated_equip_tree()
            if fset & skill_fields:
                self._refresh_skill_cat_buttons()
                self._refresh_skill_tree()
            weapon_or_shared = (
                {jp for _i, jp, _z, _c in jc.WEAPON_APTITUDE_FIELDS}
                | {f"{jp}#2" for _i, jp, _z, _c in jc.WEAPON_APTITUDE_FIELDS}
                | set(jc.SHARED_CHOICE_FIELDS)
            )
            if fset & weapon_or_shared:
                self._growth_tab_loaded_key = None
                self._refresh_growth_learn_if_active(force=True)
            if fset & {"アイコン名", "アセットフラグ", "性別", "配備", "成長経験", "下馬先"} or (fset & skill_fields):
                self._refresh_header_icon(jid, str(row.values.get("アイコン名", "") or ""))
                self._appearance_tab_loaded_key = None
                self._refresh_appearance_tab_if_active(force=True)
            if fset & {"CC必要条件", "CC秘匿条件"}:
                self._refresh_cond_trees()
            if "CC禁止キャラ" in fset:
                self._refresh_banned_tree()
                self._refresh_char_link_tree()
            self._refresh_dismount_diff()
        finally:
            self._populating = prev_pop
        self._refresh_job_list(keep_jid=jid)
        self._refresh_raw_tab_if_active(force=True)
        self._notify_changed()

    def _make_scroll_tab(self, title: str) -> ttk.Frame:
        sp = ScrollablePanel(self.tabs, style="Card.TFrame", padding=10, palette=self.p)
        self._scroll_panels.append(sp)
        self.tabs.add(sp, text=title)
        return sp.body

    def _build_basic_tab(self, parent: ttk.Frame) -> None:
        # Text card
        c_txt = SectionCard(parent, title="名称与说明（直接编辑 CNzh/Job.msbt.zst）")
        c_txt.pack(fill="x", pady=(0, 10))
        b = c_txt.content
        b.columnconfigure(1, weight=1)

        self._basic_vars["JID"] = tk.StringVar()
        self._basic_vars["名前_key"] = tk.StringVar()
        self._basic_vars["名前_text"] = tk.StringVar()
        self._basic_vars["ヘルプ_key"] = tk.StringVar()

        ttk.Label(b, text="内部编号 (JID):", style="Muted.TLabel").grid(row=0, column=0, sticky="w", pady=3)
        ttk.Entry(b, textvariable=self._basic_vars["JID"], state="readonly").grid(
            row=0, column=1, columnspan=2, sticky="ew", padx=(6, 0), pady=3
        )

        ttk.Label(b, text="中文名称:", style="Muted.TLabel").grid(row=1, column=0, sticky="w", pady=3)
        ttk.Entry(b, textvariable=self._basic_vars["名前_text"]).grid(row=1, column=1, sticky="ew", padx=(6, 6), pady=3)
        ttk.Button(b, text="创建独立名称键", style="Small.TButton", command=lambda: self._fork_text("名前")).grid(
            row=1, column=2, sticky="e", pady=3
        )

        self._name_share_lbl = ttk.Label(b, text="", style="Muted.TLabel")
        self._name_share_lbl.grid(row=2, column=1, columnspan=2, sticky="w", padx=(6, 0))

        ttk.Label(b, text="中文说明:", style="Muted.TLabel").grid(row=3, column=0, sticky="nw", pady=3)
        self.help_text = tk.Text(b, height=3, width=28, wrap="word")
        self.help_text.grid(row=3, column=1, sticky="ew", padx=(6, 6), pady=3)
        ttk.Button(b, text="创建独立说明键", style="Small.TButton", command=lambda: self._fork_text("ヘルプ")).grid(
            row=3, column=2, sticky="ne", pady=3
        )

        self._help_share_lbl = ttk.Label(b, text="", style="Muted.TLabel")
        self._help_share_lbl.grid(row=4, column=1, columnspan=2, sticky="w", padx=(6, 0))

        # Core enum & metadata card
        c_meta = SectionCard(parent, title="核心分类与配置（保留未确认枚举原值）")
        c_meta.pack(fill="x", pady=(0, 10))
        m = c_meta.content
        for col in (1, 3):
            m.columnconfigure(col, weight=1)

        self._enum_combos: dict[str, ttk.Combobox] = {}
        enum_layout = [
            ("ランク", "兵种阶位", 0, 0),
            ("性別", "性别限制", 0, 2),
            ("移動タイプ", "移动类型", 1, 0),
            ("系統", "兵种系别", 1, 2),
            ("配備", "配备分类", 2, 0),
            ("思考", "AI思考类型", 2, 2),
        ]
        for fname, lbl, r, c in enum_layout:
            ttk.Label(m, text=f"{lbl} ({fname}):", style="Muted.TLabel").grid(row=r, column=c, sticky="w", pady=3, padx=(8 if c else 0, 0))
            v = tk.StringVar()
            self._basic_vars[fname] = v
            cb = ttk.Combobox(m, textvariable=v, width=13, values=[f"{k}: {t}" for k, t in jc.ENUM_TABLES[fname].items()])
            cb.grid(row=r, column=c + 1, sticky="ew", padx=(6, 0), pady=3)
            self._enum_combos[fname] = cb

        # Support group + shared preview + quick jump to Support tab
        ttk.Label(m, text="支援效果 (支援効果):", style="Muted.TLabel").grid(row=3, column=0, sticky="w", pady=3)
        self._basic_vars["支援効果"] = tk.StringVar()
        sup_cell = ttk.Frame(m, style="Card.TFrame")
        sup_cell.grid(row=3, column=1, sticky="ew", padx=(6, 0), pady=3)
        sup_cell.columnconfigure(0, weight=1)
        self._support_cb = ttk.Combobox(sup_cell, textvariable=self._basic_vars["支援効果"], width=10, state="readonly")
        self._support_cb.grid(row=0, column=0, sticky="ew")
        self._support_cb.bind("<<ComboboxSelected>>", lambda _e: self._update_support_hint())
        ttk.Button(
            sup_cell,
            text="编辑→",
            style="Small.TButton",
            width=5,
            command=self._open_support_tab_for_current_job,
        ).grid(row=0, column=1, padx=(4, 0))

        ttk.Label(m, text="难度差分 (難易度差分):", style="Muted.TLabel").grid(row=3, column=2, sticky="w", pady=3, padx=(8, 0))
        self._basic_vars["難易度差分"] = tk.StringVar()
        ttk.Entry(m, textvariable=self._basic_vars["難易度差分"], width=13).grid(row=3, column=3, sticky="ew", padx=(6, 0), pady=3)

        self._support_hint_lbl = ttk.Label(m, text="", style="Muted.TLabel")
        self._support_hint_lbl.grid(row=4, column=0, columnspan=4, sticky="w", pady=(2, 4))

        extra_fields = [
            ("成長経験", "精通所需经验", 5, 0),
            ("戦闘経験", "战斗经验基数", 5, 2),
            ("補正率", "补正率（推断）", 6, 0),
            ("継続ターン", "持续回合（推断）", 6, 2),
            ("アイコン名", "图标名称", 7, 0),
            ("アセットフラグ", "资源标记", 7, 2),
        ]
        for fname, lbl, r, c in extra_fields:
            ttk.Label(m, text=f"{lbl} ({fname}):", style="Muted.TLabel").grid(row=r, column=c, sticky="w", pady=3, padx=(8 if c else 0, 0))
            v = tk.StringVar()
            self._basic_vars[fname] = v
            ttk.Entry(m, textvariable=v, width=13).grid(row=r, column=c + 1, sticky="ew", padx=(6, 0), pady=3)

    def _build_stats_tab(self, parent: ttk.Frame) -> None:
        bar = SectionCard(parent, title="快捷批量调整（当前兵种）")
        bar.pack(fill="x", pady=(0, 8))
        b = bar.content

        r1 = ttk.Frame(b, style="Card.TFrame")
        r1.pack(fill="x", pady=(0, 4))
        ttk.Label(r1, text="目标能力组:", style="Muted.TLabel").pack(side="left")
        self._stat_op_group = tk.StringVar(value=f"{jc.STAT_GROUPS[0][1]}")
        cb = ttk.Combobox(
            r1, state="readonly", textvariable=self._stat_op_group, width=18,
            values=[g[1] for g in jc.STAT_GROUPS],
        )
        cb.pack(side="left", padx=(6, 8))
        ttk.Button(r1, text="全项 +N", style="Small.TButton", command=lambda: self._quick_stat_op("add")).pack(side="left", padx=(0, 4))
        ttk.Button(r1, text="全项 ×倍率", style="Small.TButton", command=lambda: self._quick_stat_op("scale")).pack(side="left", padx=(0, 4))
        ttk.Button(r1, text="统一设值", style="Small.TButton", command=lambda: self._quick_stat_op("set")).pack(side="left")

        r2 = ttk.Frame(b, style="Card.TFrame")
        r2.pack(fill="x")
        ttk.Button(r2, text="从他兵种复制…", style="Small.TButton", command=lambda: self._copy_from_other_job(("stats",))).pack(side="left", padx=(0, 6))
        ttk.Button(r2, text="同步至对应下马/骑乘", style="Small.TButton", command=lambda: self._sync_dismount_sections(("stat_group:", "stat_group:#3", "stat_group:#4", "stat_group:#5"))).pack(side="left")

        card = SectionCard(parent, title="6 组能力与成长矩阵（第4/6组标为推断）")
        card.pack(fill="x")
        g = card.content
        ttk.Label(g, text="属性", style="SectionTitle.TLabel").grid(row=0, column=0, sticky="w", padx=(0, 6), pady=3)
        short_headers = {
            "": "基础能力\n(s8)",
            "#2": "能力补正\n(s8)",
            "#3": "能力上限\n(u8)",
            "#4": "敌方成长\n(推断)",
            "#5": "成长率\n(u8)",
            "#6": "转职保底\n(推断)",
        }
        for ci, (suf, lbl, inf, _ft, _mn, _mx) in enumerate(jc.STAT_GROUPS, start=1):
            g.columnconfigure(ci, minsize=66)
            ttk.Label(
                g,
                text=short_headers.get(suf, lbl),
                style="Muted.TLabel" if inf else "Card.TLabel",
                justify="center",
            ).grid(row=0, column=ci, sticky="n", padx=3, pady=3)
        for ri, (jp, zh) in enumerate(jc.STAT_FIELDS, start=1):
            ttk.Label(g, text=f"{zh} ({jp})", style="Card.TLabel").grid(row=ri, column=0, sticky="w", padx=(0, 8), pady=1)
            for ci, (suf, *_rest) in enumerate(jc.STAT_GROUPS, start=1):
                uname = f"{jp}{suf}"
                v = tk.StringVar()
                self._stat_vars[uname] = v
                ent = ttk.Entry(g, textvariable=v, width=6, justify="right", style="Stat.TEntry")
                ent.grid(row=ri, column=ci, sticky="", padx=3, pady=1)
                self._stat_entries[uname] = ent

        ttk.Label(
            parent,
            text="提示：修改后点击「应用当前修改」写入会话；第 1–3/5 组为已核实字段，第 4/6 组保留「推断」标注。",
            style="Muted.TLabel",
            wraplength=520,
            justify="left",
        ).pack(anchor="w", pady=(6, 0))

    def _fmt_job_ref(self, jid: str) -> str:
        jid = jid.strip()
        if not jid or not self.session:
            return jid
        return f"{self.session.job_name(jid)} ({jid})"

    def _fmt_item_ref(self, iid: str) -> str:
        iid = iid.strip()
        if not iid or not self.session:
            return iid
        return f"{self.session.item_name(iid)} ({iid})"

    def _fmt_ride_ref(self, rid: str) -> str:
        rid = rid.strip()
        if not rid or not self.session:
            return rid
        return f"{self.session.ride_name(rid)} ({rid})"

    @staticmethod
    def _parse_ref_id(raw: str) -> str:
        return _parse_ref_id(raw)

    def _refresh_static_comboboxes(self) -> None:
        if not self.session:
            return
        sup_names = self.session.support_group_names()
        self._support_cb.configure(values=sup_names)
        self._sup_bind_cb.configure(values=sup_names)
        self._sup_group_cb.configure(values=sup_names)
        ride_vals = [""] + [self._fmt_ride_ref(rid) for rid in self.session.all_ride_ids()]
        self._ride_cb.configure(values=ride_vals)
        self._ride_sel_cb.configure(values=[self._fmt_ride_ref(rid) for rid in self.session.all_ride_ids()])

    def _update_dirty_lbl(self) -> None:
        if not self.session:
            self.dirty_lbl.configure(text="未加载")
            return
        parts = list(self.session.unsaved_summary()) if self.session.has_unsaved_changes() else []
        if self.has_unapplied_draft():
            parts.append("当前表单有未应用草稿")
        if parts:
            self.dirty_lbl.configure(text="未保存: " + ", ".join(parts))
        else:
            self.dirty_lbl.configure(text="无未保存修改")

    def _schedule_filter_refresh(self) -> None:
        if self._suppress_filter_trace or not self.session:
            return
        if self._filter_after_id is not None:
            try:
                self.after_cancel(self._filter_after_id)
            except Exception:
                pass
        self._filter_after_id = self.after(80, self._run_scheduled_filter_refresh)

    def _run_scheduled_filter_refresh(self) -> None:
        self._filter_after_id = None
        self._refresh_job_list(keep_jid=self._cur_jid)

    def _load_job_row_thumb(self, entry: tuple[str, str, str, int, tuple[int, int, int]]) -> tk.PhotoImage | None:
        jid, _disp, icon_name, sex, tint = entry
        return self._job_thumb_hydrator.get_or_load(
            (jid, icon_name, sex, tint),
            lambda: self.asset_resolver.load_job_icon_tk(jid, icon_name=icon_name, sex=sex, tint_rgb=tint, size=20),
        )

    def _refresh_job_list(self, keep_jid: str | None = None) -> None:
        if not self.session:
            return
        self._job_thumb_hydrator.cancel()
        if self._filter_after_id is not None:
            try:
                self.after_cancel(self._filter_after_id)
            except Exception:
                pass
            self._filter_after_id = None
        q = self._search_var.get().strip().lower()
        f_rank = self._filter_rank.get()
        f_sex = self._filter_sex.get()
        f_mv = self._filter_move.get()
        f_wp = self._filter_weapon.get()
        f_sk = self._filter_skill.get().strip().lower()
        only_mod = self._only_modified.get()
        show_dm = self._show_dismount.get()
        show_en = self._show_enemy.get()

        wp_field = f_wp.split(" ", 1)[0] if f_wp != "全部" else ""
        rank_val = jc.parse_enum_choice(f_rank) if f_rank != "全部" else None
        sex_val = jc.parse_enum_choice(f_sex) if f_sex != "全部" else None
        mv_val = jc.parse_enum_choice(f_mv) if f_mv != "全部" else None
        skill_name_cache: dict[str, str] = {}

        statuses = self.session.all_job_statuses()
        self.job_tree.delete(*self.job_tree.get_children())
        thumb_queue: list[tuple[str, str, str, int, tuple[int, int, int]]] = []
        shown = 0
        for st in statuses:
            if st.category == "dismount" and not show_dm:
                continue
            if st.category in ("enemy", "placeholder") and not show_en:
                continue
            if only_mod and st.origin_status == "vanilla":
                continue
            if rank_val is not None and st.rank != rank_val:
                continue
            if sex_val is not None and st.sex != sex_val:
                continue
            if mv_val is not None and st.move_type != mv_val:
                continue
            if q and q not in f"{st.zh_name} {st.jid} {st.mount_name}".lower():
                continue
            if wp_field or f_sk:
                row = self.session.find_job_row(st.jid)
                assert row is not None
                if wp_field and int(row.values.get(wp_field, -1)) < 0:
                    continue
                if f_sk:
                    matched_sk = False
                    for sf, _ in jc.SKILL_ARRAY_FIELDS:
                        for sid in (row.values.get(sf, []) or []):
                            sn = skill_name_cache.get(sid)
                            if sn is None:
                                sn = self.session.skill_name(sid)
                                skill_name_cache[sid] = sn
                            if f_sk in f"{sid} {sn}".lower():
                                matched_sk = True
                                break
                        if matched_sk:
                            break
                    if not matched_sk:
                        continue

            origin_lbl = {
                "vanilla": "原版",
                "mod_modified": "Mod修改",
                "mod_added": "Mod新增",
                "session_modified": "本次修改",
            }.get(st.origin_status, st.origin_status)
            tags: list[str] = []
            if st.origin_status != "vanilla":
                tags.append(st.origin_status)
            if st.is_dismount:
                tags.append("dismount")

            self.job_tree.insert(
                "",
                "end",
                iid=st.jid,
                text=st.zh_name,
                values=(
                    jc.RANK_LABELS.get(st.rank, str(st.rank)),
                    jc.SEX_LABELS.get(st.sex, str(st.sex)),
                    jc.MOVE_TYPE_LABELS.get(st.move_type, str(st.move_type)),
                    st.move_total,
                    st.mount_name or "-",
                    origin_lbl,
                    st.jid,
                ),
                tags=tuple(tags),
            )
            r_row = self.session.find_job_row(st.jid)
            ico_nm = str(r_row.values.get("アイコン名", "") or "") if r_row is not None else ""
            tint = (230, 92, 92) if st.category == "enemy" else (82, 160, 255)
            thumb_queue.append((st.jid, st.zh_name, ico_nm, st.sex, tint))
            shown += 1

        self._count_lbl.configure(text=f"显示 {shown} / {len(statuses)} 条")
        self._job_thumb_hydrator.enqueue(thumb_queue)
        target = keep_jid or self._cur_jid
        if target and self.job_tree.exists(target):
            self._suppress_select_guard = True
            try:
                self.job_tree.selection_set(target)
                self.job_tree.see(target)
            finally:
                self._suppress_select_guard = False

    def _on_job_select(self, _e=None) -> None:
        if self._suppress_select_guard:
            return
        sel = self.job_tree.selection()
        if not sel or not self.session:
            return
        target = sel[0]
        if target == self._cur_jid:
            return
        self._switch_to_job(target)

    def _populate_job(self, jid: str) -> None:
        if not self.session:
            return
        row = self.session.find_job_row(jid)
        if row is None:
            return
        guard_ui.show_shared(self, jid)
        self._populating = True
        try:
            self._cur_jid = jid
            st = self.session.job_status(jid)
            self.job_title_lbl.configure(text=f"{st.zh_name}  ({jid})")
            self.job_sub_lbl.configure(
                text=f"分类: {st.category} · 来源: {st.origin_status} · 阶位: {jc.RANK_LABELS.get(st.rank, st.rank)} · 移动力: {st.move_total}"
            )
            icon_name = str(row.values.get("アイコン名", "") or "")
            self._refresh_header_icon(jid, icon_name)

            # Tab 1: Basic
            self._basic_vars["JID"].set(jid)
            name_key = str(row.values.get("名前", "") or "")
            help_key = str(row.values.get("ヘルプ", "") or "")
            self._basic_vars["名前_key"].set(name_key)
            self._basic_vars["ヘルプ_key"].set(help_key)
            self._basic_vars["名前_text"].set(self.session.job_name(jid))
            self.help_text.delete("1.0", "end")
            self.help_text.insert("1.0", self.session.job_help(jid))
            self.help_text.edit_modified(False)
            self._update_shared_text_hints(jid, name_key, help_key)

            for ef in ("ランク", "性別", "移動タイプ", "系統", "配備", "思考"):
                self._basic_vars[ef].set(jc.format_enum_value(ef, int(row.values.get(ef, 0))))
            self._basic_vars["支援効果"].set(str(row.values.get("支援効果", "") or ""))
            self._update_support_hint()
            for f in ("難易度差分", "成長経験", "戦闘経験", "補正率", "継続ターン", "アイコン名", "アセットフラグ"):
                self._basic_vars[f].set(str(row.values.get(f, "")))

            # Tab 2: Stats 11x6
            for suf, *_ in jc.STAT_GROUPS:
                for jp, _ in jc.STAT_FIELDS:
                    u = f"{jp}{suf}"
                    self._stat_vars[u].set(str(row.values.get(u, 0)))

            # Tab 3: Weapons & aptitudes
            for _i, jp, _zh, _c in jc.WEAPON_APTITUDE_FIELDS:
                self._weapon_bonus_vars[jp].set(str(row.values.get(jp, -1)))
                rank_v = int(row.values.get(f"{jp}#2", 0))
                self._weapon_cc_vars[f"{jp}#2"].set(
                    f"{rank_v}: {jc.MASTERY_RANK_LABELS.get(rank_v, '未知')}"
                )
            wp_by_idx = {i: f"{i}: {zh} ({jp})" for i, jp, zh, _c in jc.WEAPON_APTITUDE_FIELDS}
            for sf in jc.SHARED_CHOICE_FIELDS:
                sv = int(row.values.get(sf, jc.SHARED_CHOICE_NONE))
                self._shared_choice_vars[sf].set(
                    f"{jc.SHARED_CHOICE_NONE}: 无" if sv == jc.SHARED_CHOICE_NONE else wp_by_idx.get(sv, f"{sv}: 未知")
                )
            self._refresh_dedicated_equip_tree()

            # Tab 4: Skills + Growth.bin 技能習得 linkage (Growth tree lazy-loaded when active)
            self._refresh_skill_cat_buttons()
            self._refresh_skill_tree()
            self._growth_tab_loaded_key = None
            if self._is_skills_tab_active():
                self._refresh_growth_learn_if_active(force=True)

            # Tab 5: CC & limits
            self._cc_vars["下級職"].set(self._fmt_job_ref(str(row.values.get("下級職", "") or "")))
            self._cc_vars["上級職"].set(self._fmt_job_ref(str(row.values.get("上級職", "") or "")))
            self._cc_vars["CC必要アイテム"].set(self._fmt_item_ref(str(row.values.get("CC必要アイテム", "") or "")))
            self._cc_vars["CC表示武器"].set(self._fmt_item_ref(str(row.values.get("CC表示武器", "") or "")))
            self._cc_vars["不合格係数"].set(str(row.values.get("不合格係数", 0)))
            self._cc_vars["返還試験"].set(jc.format_enum_value("返還試験", int(row.values.get("返還試験", 0))))
            self._refresh_cond_trees()
            self._refresh_banned_tree()
            self._refresh_char_link_tree()

            # Tab 6: Mount & dismount
            rid = str(row.values.get("乗り物", "") or "")
            self._mount_vars["乗り物"].set(self._fmt_ride_ref(rid))
            self._mount_vars["下馬先"].set(self._fmt_job_ref(str(row.values.get("下馬先", "") or "")))
            for f in ("占有サイズ", "継続ターン", "戦闘範囲小", "戦闘範囲大"):
                self._mount_vars[f].set(str(row.values.get(f, 0)))
            self._refresh_mount_detail()
            self._refresh_dismount_diff()
            if not self._ride_dirty:
                target_rid = rid if (rid and self.session.find_ride_row(rid) is not None) else (
                    self._cur_ride_id
                    if (self._cur_ride_id and self.session.find_ride_row(self._cur_ride_id) is not None)
                    else next((x for x in self.session.all_ride_ids() if x != "RID_無し"), "")
                )
                if target_rid:
                    self._populate_ride_editor(target_rid)

            # Tab 7: Support effects
            cur_sup = str(row.values.get("支援効果", "") or "")
            self._sup_bind_var.set(cur_sup)
            self._update_support_bind_hint(cur_sup)
            if not self._support_dirty:
                target_grp = cur_sup if cur_sup in self.session.support_group_names() else (
                    self.session.support_group_names()[0] if self.session.support_group_names() else ""
                )
                if target_grp:
                    self._populate_support_group(target_grp)

            # Tab 8: Appearance & resources (lazy-loaded when active)
            self._appearance_tab_loaded_key = None
            if self._is_appearance_tab_active():
                self._refresh_appearance_tab_if_active(force=True)

            # Tab 9: Raw fields & reverse refs (lazy-loaded on demand when active)
            self._raw_tab_loaded_key = None
            if self._is_raw_tab_active():
                self._refresh_raw_tab_if_active(force=True)
            self._form_dirty = False
        finally:
            self._populating = False
        self._update_dirty_lbl()

    def _update_shared_text_hints(self, jid: str, name_key: str, help_key: str) -> None:
        assert self.session is not None
        others_n = [k for k in self.session.find_shared_text_users(name_key, "名前") if k != jid]
        if others_n:
            self._name_share_lbl.configure(
                text=f"⚠ 键 {name_key} 与其他 {len(others_n)} 个兵种共享（{', '.join(others_n[:4])}），直接修改会一并影响；可点右侧创建独立键"
            )
        else:
            self._name_share_lbl.configure(text=f"文本键: {name_key or '(空)'}（独立）")

        others_h = [k for k in self.session.find_shared_text_users(help_key, "ヘルプ") if k != jid]
        if others_h:
            self._help_share_lbl.configure(
                text=f"⚠ 键 {help_key} 与其他 {len(others_h)} 个兵种共享（{', '.join(others_h[:4])}），直接修改会一并影响"
            )
        else:
            self._help_share_lbl.configure(text=f"文本键: {help_key or '(空)'}（独立）")

    def _notify_changed(self) -> None:
        self._update_dirty_lbl()
        if self._on_job_changed is not None:
            self._on_job_changed()

    def _apply_current_form(self, *, refresh_ui: bool = True) -> bool:
        if not self.session or not self._cur_jid:
            return False
        jid = self._cur_jid
        try:
            changes: dict[str, Any] = {}
            for ef in ("ランク", "性別", "移動タイプ", "系統", "配備", "思考"):
                changes[ef] = jc.parse_enum_choice(self._basic_vars[ef].get())
            changes["支援効果"] = self._basic_vars["支援効果"].get().strip()
            for f in ("難易度差分", "成長経験", "戦闘経験", "補正率", "アイコン名", "アセットフラグ"):
                changes[f] = self._basic_vars[f].get().strip()

            # Stats 11x6
            for u, v in self._stat_vars.items():
                changes[u] = v.get().strip()

            # Weapons & aptitudes
            for jp, v in self._weapon_bonus_vars.items():
                changes[jp] = v.get().strip()
            for k, v in self._weapon_cc_vars.items():
                changes[k] = jc.parse_enum_choice(v.get())
            for sf, v in self._shared_choice_vars.items():
                changes[sf] = jc.parse_enum_choice(v.get())

            # CC
            changes["下級職"] = self._parse_ref_id(self._cc_vars["下級職"].get())
            changes["上級職"] = self._parse_ref_id(self._cc_vars["上級職"].get())
            changes["CC必要アイテム"] = self._parse_ref_id(self._cc_vars["CC必要アイテム"].get())
            changes["CC表示武器"] = self._parse_ref_id(self._cc_vars["CC表示武器"].get())
            changes["不合格係数"] = self._cc_vars["不合格係数"].get().strip()
            changes["返還試験"] = jc.parse_enum_choice(self._cc_vars["返還試験"].get())

            # Mount & footprint
            changes["乗り物"] = self._parse_ref_id(self._mount_vars["乗り物"].get())
            changes["下馬先"] = self._parse_ref_id(self._mount_vars["下馬先"].get())
            for f in ("占有サイズ", "戦闘範囲小", "戦闘範囲大"):
                changes[f] = self._mount_vars[f].get().strip()
            # 継続ターン exists in both Basic & Mount tab; prefer whichever differs from current row
            cur_row = self.session.find_job_row(jid)
            assert cur_row is not None
            cur_ct = str(cur_row.values.get("継続ターン", 0))
            b_ct = self._basic_vars["継続ターン"].get().strip()
            m_ct = self._mount_vars["継続ターン"].get().strip()
            changes["継続ターン"] = m_ct if (m_ct != cur_ct and b_ct == cur_ct) else b_ct

            new_name = self._basic_vars["名前_text"].get()
            new_help = self.help_text.get("1.0", "end-1c")
            outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.apply_job_form_edits(jid, changes, name_text=new_name, help_text=new_help))
            if outcome is None:
                return False
            applied = outcome.value

            self._form_dirty = False
            if refresh_ui:
                self._refresh_job_list(keep_jid=jid)
                self._populate_job(jid)
            self._notify_changed()
            self._set_status(
                f"已应用 {jid} 修改（{len(applied)} 项）" if applied else f"{jid} 无字段变化"
            )
            return True
        except Exception as exc:
            messagebox.showerror("应用修改失败", str(exc), parent=self)
            return False

    def _fork_text(self, field: str) -> None:
        if not self.session or not self._cur_jid:
            return
        jid = self._cur_jid
        typed_text = (
            self._basic_vars["名前_text"].get()
            if field == "名前"
            else self.help_text.get("1.0", "end-1c")
        )
        try:
            outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.fork_job_text_label(jid, field, initial_text=typed_text))
            if outcome is None:
                return False
            new_lbl = outcome.value
            prev_pop = self._populating
            self._populating = True
            try:
                row = self.session.find_job_row(jid)
                assert row is not None
                name_key = str(row.values.get("名前", "") or "")
                help_key = str(row.values.get("ヘルプ", "") or "")
                self._basic_vars["名前_key"].set(name_key)
                self._basic_vars["ヘルプ_key"].set(help_key)
                self._update_shared_text_hints(jid, name_key, help_key)
                st = self.session.job_status(jid)
                self.job_title_lbl.configure(text=f"{st.zh_name}  ({jid})")
            finally:
                self._populating = prev_pop
            self._refresh_job_list(keep_jid=jid)
            self._refresh_raw_tab_if_active(force=True)
            self._notify_changed()
            self._set_status(f"已为 {jid}.{field} 创建独立文本键: {new_lbl}")
        except Exception as exc:
            messagebox.showerror("创建独立文本键失败", str(exc), parent=self)

    def _undo_current_job(self) -> None:
        if not self.session or not self._cur_jid:
            return
        had_draft = self.has_unapplied_draft()
        try:
            outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.undo_job(self._cur_jid))
            if outcome is None:
                return False
            undone = outcome.value
        except Exception as exc:
            messagebox.showerror("撤销失败", str(exc), parent=self)
            return
        if undone or had_draft:
            self._form_dirty = False
            self._refresh_static_comboboxes()
            self._refresh_job_list(keep_jid=self._cur_jid)
            self._populate_job(self._cur_jid)
            self._notify_changed()
            self._set_status(f"已撤销 {self._cur_jid} 的本次修改")

    def _restore_current_vanilla(self) -> None:
        if not self.session or not self._cur_jid:
            return
        if not messagebox.askyesno("确认恢复原版", f"将 {self._cur_jid} 恢复为原版数值与原版文本键，确认继续？", parent=self):
            return
        had_draft = self.has_unapplied_draft()
        try:
            outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.restore_job_vanilla(self._cur_jid))
            if outcome is None:
                return False
            restored = outcome.value
        except Exception as exc:
            messagebox.showerror("恢复原版失败", str(exc), parent=self)
            return
        if restored or had_draft:
            self._form_dirty = False
            self._refresh_static_comboboxes()
            self._refresh_job_list(keep_jid=self._cur_jid)
            self._populate_job(self._cur_jid)
            self._notify_changed()
            self._set_status(f"已将 {self._cur_jid} 恢复为原版")

    def _open_batch_edit_dialog(self, *, initial_op: str | None = None) -> None:
        if not self.session:
            return
        if not self._guard_unapplied_draft("打开批量修改"):
            return
        filtered = list(self.job_tree.get_children())
        dlg = _BatchEditJobsDialog(
            self,
            self.session,
            self.p,
            current_jid=self._cur_jid,
            filtered_jids=filtered,
            initial_op=initial_op,
        )
        self.wait_window(dlg)
        if not dlg.result:
            return
        rep = dlg.result
        self._refresh_job_list(keep_jid=self._cur_jid)
        if self._cur_jid and self.session.find_job_row(self._cur_jid) is not None:
            self._populate_job(self._cur_jid)
        self._refresh_raw_tab_if_active(force=True)
        self._notify_changed()
        clamp_note = f"，钳位 {rep['clamped_count']} 项" if rep.get("clamped_count") else ""
        self._set_status(
            f"批量修改完成：共修改 {rep['changed_jobs']} 个兵种（{rep['changed_fields']} 项字段{clamp_note}）"
        )

    def _quick_stat_op(self, kind: str) -> None:
        if not self.session or not self._cur_jid:
            return
        lbl = self._stat_op_group.get()
        grp = next((g for g in jc.STAT_GROUPS if g[1] == lbl), None)
        if grp is None:
            return
        suf = grp[0]
        target_fields = [f"{jp}{suf}" for jp, _ in jc.STAT_FIELDS[:9]]
        if not self._guard_overlapping_draft(target_fields, f"快捷调整「{lbl}」"):
            return
        try:
            applied: list[str] = []
            if kind == "add":
                val = simpledialog.askinteger("全属性加减", f"对「{lbl}」的 9 项战斗属性增减多少？（可填负数）", parent=self)
                if val is None:
                    return
                outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.apply_stat_group_op(self._cur_jid, suf, delta=val))
                if outcome is None:
                    return False
                applied = outcome.value
            elif kind == "scale":
                val = simpledialog.askfloat("全属性倍率", f"对「{lbl}」的 9 项战斗属性乘以倍率（如 1.2）：", parent=self)
                if val is None:
                    return
                outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.apply_stat_group_op(self._cur_jid, suf, scale=val))
                if outcome is None:
                    return False
                applied = outcome.value
            elif kind == "set":
                val = simpledialog.askinteger("统一设值", f"将「{lbl}」的 9 项战斗属性统一设为：", parent=self)
                if val is None:
                    return
                outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.apply_stat_group_op(self._cur_jid, suf, set_value=val))
                if outcome is None:
                    return False
                applied = outcome.value
            self._sync_fields_to_widgets(applied or target_fields)
        except Exception as exc:
            messagebox.showerror("快捷属性操作失败", str(exc), parent=self)

    def _copy_from_other_job(self, sections: tuple[str, ...]) -> None:
        if not self.session or not self._cur_jid:
            return
        affected: list[str] = []
        for sec in sections:
            if sec == "stats":
                affected.extend(f"{jp}{suf}" for suf, *_ in jc.STAT_GROUPS for jp, _ in jc.STAT_FIELDS)
            elif sec.startswith("stat_group:"):
                suf = sec.split(":", 1)[1]
                affected.extend(f"{jp}{suf}" for jp, _ in jc.STAT_FIELDS)
            elif sec == "weapons":
                for _i, jp, _, _ in jc.WEAPON_APTITUDE_FIELDS:
                    affected.extend((jp, f"{jp}#2"))
                affected.extend(jc.SHARED_CHOICE_FIELDS)
                affected.append("専用装備")
            elif sec == "skills":
                affected.extend(sf for sf, _ in jc.SKILL_ARRAY_FIELDS)
            elif sec == "cc":
                affected.extend(("CC必要条件", "CC秘匿条件", "CC必要アイテム", "CC禁止キャラ", "不合格係数", "返還試験", "CC表示武器", "性別"))
            elif sec == "appearance":
                affected.extend(("アイコン名", "アセットフラグ"))
        if not self._guard_overlapping_draft(affected, "从其他兵种复制配置"):
            return
        entries = [(jid, self.session.job_name(jid)) for jid in self.session.all_job_ids() if jid != self._cur_jid]
        dlg = _SimpleListPickerDialog(self, "选择源兵种进行复制", entries, self.p)
        self.wait_window(dlg)
        if not dlg.result:
            return
        try:
            outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.copy_from_job(self._cur_jid, dlg.result, sections=sections))
            if outcome is None:
                return False
            applied = outcome.value
            self._sync_fields_to_widgets(applied or affected)
            if applied:
                self._refresh_raw_tab_if_active(force=True)
                self._notify_changed()
            self._set_status(f"已从 {dlg.result} 复制配置到 {self._cur_jid}")
        except Exception as exc:
            messagebox.showerror("复制失败", str(exc), parent=self)

    def _sync_dismount_sections(self, sections: tuple[str, ...]) -> None:
        if not self.session or not self._cur_jid:
            return
        if not self._guard_unapplied_draft("同步至对应下马/骑乘形态"):
            return
        try:
            partner = self.session.dismount_of(self._cur_jid)[0] or self.session.mounted_of(self._cur_jid)
            outcome = guard_ui.guarded_edit(self, partner, lambda trial: trial.sync_with_dismount_partner(
                self._cur_jid, sections=sections))
            if outcome is None:
                return
            partner, applied = outcome.value
            self._refresh_job_list(keep_jid=self._cur_jid)
            self._refresh_dismount_diff()
            self._notify_changed()
            self._set_status(f"已将 {self._cur_jid} 同步至 {partner}（{len(applied)} 项变化）")
        except Exception as exc:
            messagebox.showinfo("同步提示", str(exc), parent=self)

    def _ensure_form_applied(self) -> bool:
        if self._support_dirty and not self._apply_support_group_edits():
            return False
        if self._ride_dirty and not self._apply_ride_edits():
            return False
        return (not self._cur_jid) or bool(self._apply_current_form())

    def _save_to_mod(self) -> None:
        def _after_save(_rep: dict[str, Any]) -> None:
            if self.session is not None:
                self._rendered_rev = self.session._session_rev
                self._rendered_companion_rev = (
                    self.session._person_companion_rev(),
                    self.session._item_skill_companion_rev(),
                )
            self._refresh_job_list(keep_jid=self._cur_jid)
            if self.session is not None and self._cur_jid and self.session.find_job_row(self._cur_jid) is not None:
                st = self.session.job_status(self._cur_jid)
                self.job_title_lbl.configure(text=f"{st.zh_name}  ({self._cur_jid})")
                self.job_sub_lbl.configure(
                    text=f"分类: {st.category} · 来源: {st.origin_status} · 阶位: {jc.RANK_LABELS.get(st.rank, st.rank)} · 移动力: {st.move_total}"
                )
                self._raw_tab_loaded_key = None
                self._refresh_raw_tab_if_active(force=True)
                self._appearance_tab_loaded_key = None
                self._refresh_appearance_tab_if_active(force=True)
                self._growth_tab_loaded_key = None
                self._refresh_growth_learn_if_active(force=True)
                self._update_support_hint()
                if self._cur_support_group:
                    self._refresh_support_users_tree(self._cur_support_group)
                if self._cur_ride_id and not self._ride_dirty:
                    self._populate_ride_editor(self._cur_ride_id, tier=self._ride_cur_tier)
            self._update_dirty_lbl()
            self._notify_changed()

        def _fmt(rep: dict[str, Any]) -> str:
            msg = f"已保存 {len(rep['files'])} 个文件到当前 Mod 目录。"
            if rep["g0_synced"]:
                msg += "\n已同步更新 G0 .plan 与 resources.bin。"
            return msg

        self._run_save_to_mod(
            pre_check=self._ensure_form_applied,
            require_unsaved_msg="当前没有未保存的兵种修改。",
            on_saved=_after_save,
            status_msg_fn=lambda _rep: "兵种修改已保存回当前 Mod 目录",
            warn_exc_types=((g0_plan.G0NativeCompatibilityError, "G0 原生 DLL 兼容性拦截"),),
            format_msg=_fmt,
        )

    def _export_project(self) -> None:
        self._run_export_project(
            pre_check=self._ensure_form_applied,
            dialog_title="选择补丁工程输出目录",
            ok_title="补丁工程导出成功",
            status_prefix="已导出兵种补丁工程",
            format_msg=lambda man, dest: f"已导出补丁工程 '{man['name']}' 到:\n{dest}",
        )

    def _export_romfs(self) -> None:
        def _fmt(counts: dict[str, Any], dest: Path) -> str:
            rm_note = f", 已清理={counts['removed']}" if counts.get("removed") else ""
            return f"已导出 RomFS Mod 到:\n{dest}\nGameData={counts['gamedata']}, Msg={counts['msg']}{rm_note}"

        self._run_export_romfs(
            pre_check=self._ensure_form_applied,
            dialog_title="选择 RomFS Mod 输出目录",
            append_romfs=False,
            ok_title="RomFS Mod 导出成功",
            err_title="导出 RomFS Mod 失败",
            status_prefix="已导出兵种 RomFS Mod",
            format_msg=_fmt,
        )
