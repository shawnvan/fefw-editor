"""mod_viewer.py - Tkinter GUI viewer for parsed GameData/*.bin, Terrains/*.txt, and Mod diffs.

Run:
  .venv/bin/python mod_viewer.py
"""
from __future__ import annotations

import argparse
from pathlib import Path
import queue
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from typing import Any

import game_assets as ga
import gamedata_bin as gb
import item_config as ic
from item_config_ui import ItemConfigEditorFrame
import job_config as jc
from job_config_ui import JobConfigEditorFrame
import map_config as mc
from map_config_ui import MapConfigEditorFrame
from mod_merge_ui import ModMergeFrame
import mod_project as mp
import mod_ref_index as mri
from mod_ref_ui import BatchReplaceDialog, GlobalRefBrowserFrame, GlobalRefWindow, SharedTemplateBanner
from mod_ui_theme import (
    FONT_PRESETS,
    THEMES,
    FontPack,
    ScrolledTreeview,
    SegmentedBar,
    apply_mod_theme,
    load_ui_settings,
    refresh_widget_theme,
    save_ui_settings,
    short_path,
    style_text_widget,
)
from mod_viewer_browser import ModViewerBrowserMixin
from mod_viewer_models import (
    FILE_DESCRIPTIONS,
    HERE,
    MODE_NAV_GROUPS,
    MODE_TITLES,
    _fmt_val,
    _norm,
)
from mod_viewer_refs import ModViewerRefsMixin
from mod_viewer_sessions import ModViewerSessionsMixin
import person_config as pc
from person_config_ui import PersonConfigEditorFrame
from skill_config_ui import SkillConfigEditorFrame

__version__ = "0.3.1-beta"

_INIT_UI_SETTINGS = load_ui_settings()

PALETTE: dict[str, str] = dict(THEMES[_INIT_UI_SETTINGS["theme"]])

def _short_path(path: Path | None, max_len: int = 38) -> str:
    return short_path(path, max_len=max_len)


class ModViewerApp(
    ModViewerSessionsMixin,
    ModViewerRefsMixin,
    ModViewerBrowserMixin,
    tk.Tk,
):
    def __init__(
        self,
        vanilla_dir: Path | None = None,
        mod_dir: Path | None = None,
        initial_mode: str | None = None,
    ) -> None:
        super().__init__()
        self.title(f"FEFW Mod 工作台 · GameData 浏览器与编辑器 · v{__version__}")
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        win_w = min(1480, max(1120, sw - 80))
        win_h = min(940, max(720, sh - 100))
        self.geometry(f"{win_w}x{win_h}")
        self.minsize(1060, 700)

        ui_cfg = load_ui_settings()
        self._theme_key = tk.StringVar(value=ui_cfg["theme"])
        self._font_key = tk.StringVar(value=ui_cfg["font_size"])
        saved_romfs = Path(ui_cfg["romfs_dir"]) if ui_cfg.get("romfs_dir") else None
        self._romfs_dir: Path | None = saved_romfs if (saved_romfs and saved_romfs.is_dir()) else None
        self.palette: dict[str, str] = dict(THEMES[self._theme_key.get()])
        self.fonts: FontPack | None = None
        self._sidebar_visible = True
        self._nav_buttons: dict[str, ttk.Button] = {}

        self._vanilla_raw_dir: Path = Path(vanilla_dir) if vanilla_dir else (HERE / "GameData")
        self.vanilla_dir = mp._find_vanilla_gamedata(vanilla_dir) if vanilla_dir else (HERE / "GameData")
        default_mod_root = ic.default_mod_dir()
        if mod_dir is not None:
            self.mod_dir = mp.resolve_mod_gamedata_dir(mod_dir)
        elif default_mod_root is not None:
            self.mod_dir = mp.resolve_mod_gamedata_dir(default_mod_root)
        else:
            self.mod_dir = None

        if initial_mode:
            mode_val = initial_mode
        elif default_mod_root == ic.DEFAULT_MYMOD_DIR and mod_dir is None:
            mode_val = "item_edit"
        else:
            mode_val = "diff" if self.mod_dir else "browse"

        self._mode = tk.StringVar(value=mode_val)
        self._mode.trace_add("write", lambda *_a: self._sync_nav_state())
        self._detail_view = tk.StringVar(value="fields")
        self._filter_status = tk.StringVar(value="全部")
        self._search_var = tk.StringVar()
        self._only_changed_fields = tk.BooleanVar(value=False)

        self._diff_cache: dict[str, dict[str, Any]] = {}
        self._bin_cache: dict[Path, gb.BinFile] = {}
        self._bin_cache_sig: dict[Path, tuple[int, int]] = {}
        self._current_file_rel: str | None = None
        self._current_entries: list[dict[str, Any]] = []
        self._entry_by_iid: dict[str, dict[str, Any]] = {}
        self._selected_entry: dict[str, Any] | None = None
        self._terrain_files: list[Path] = []
        self._loading = False
        self._worker_queue: queue.Queue[tuple[dict[str, dict[str, Any]], dict[Path, gb.BinFile]]] = queue.Queue()
        self._dispos_titles: dict[str, str] = {}
        self._terrain_titles: dict[str, list[str]] = {}
        self._title_index_dir: Path | None = None
        self._bring_front_after_id: str | None = None
        self._topmost_after_id: str | None = None
        self._poll_after_id: str | None = None
        self._ref_build_after_id: str | None = None
        self._ref_debounce_after_id: str | None = None
        self._global_g0_blocked_reason: str = ""
        self._ref_index_mgr: mri.GlobalRefIndexManager | None = None
        self._ref_asset_resolver: ga.GameAssetResolver | None = None
        self._ref_query_frame: GlobalRefBrowserFrame | None = None
        self._ref_window: GlobalRefWindow | None = None
        self._ref_building: bool = False
        self._ref_dirty_pending: bool = False
        self._ref_active_gen: int = 0
        self._ref_worker_queue: queue.Queue[tuple[str, Any]] = queue.Queue()
        self._ref_listeners: list[Any] = []
        self._current_bin_is_mod: bool = False

        self._setup_style()
        self._build_ui()
        self._sync_nav_state()
        self._sync_global_action_buttons()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self._load_initial()

    def _setup_style(self) -> None:
        new_p, fonts = apply_mod_theme(self, self._theme_key.get(), self._font_key.get())
        self.palette.clear()
        self.palette.update(new_p)
        PALETTE.clear()
        PALETTE.update(new_p)
        self.fonts = fonts

    def _apply_appearance(self) -> None:
        theme = self._theme_key.get()
        font_sz = self._font_key.get()
        save_ui_settings(theme, font_sz)
        self._setup_style()
        assert self.fonts is not None
        refresh_widget_theme(self, self.palette, self.fonts)
        if self._person_editor is not None:
            self._person_editor.apply_theme(self.palette)
        if self._item_editor is not None:
            self._item_editor.apply_theme(self.palette)
        if self._skill_editor is not None:
            self._skill_editor.apply_theme(self.palette)
        if self._job_editor is not None:
            self._job_editor.apply_theme(self.palette)
        if self._merge_frame is not None:
            self._merge_frame.apply_theme(self.palette)
        if self._ref_query_frame is not None:
            self._ref_query_frame.apply_theme(self.palette, self.fonts)
        if self._ref_window is not None:
            self._ref_window.apply_theme(self.palette, self.fonts)
        self._sync_nav_state()

    def _toggle_sidebar(self) -> None:
        if self._sidebar_visible:
            self._sidebar.pack_forget()
            self._sidebar_visible = False
        else:
            self._sidebar.pack(side="left", fill="y", before=self._body)
            self._sidebar_visible = True

    def _select_mode(self, mode: str) -> None:
        self._mode.set(mode)
        self._on_mode_change()

    def _sync_nav_state(self) -> None:
        cur = self._mode.get()
        for mode, btn in self._nav_buttons.items():
            try:
                btn.configure(style="NavActive.TButton" if mode == cur else "Nav.TButton")
            except tk.TclError:
                pass
        if hasattr(self, "_mode_badge"):
            self._mode_badge.configure(text=MODE_TITLES.get(cur, cur))

    def _build_ui(self) -> None:
        # Top header bar
        top = ttk.Frame(self, style="Header.TFrame", padding=(12, 8))
        top.pack(fill="x")

        left_hdr = ttk.Frame(top, style="Header.TFrame")
        left_hdr.pack(side="left")
        ttk.Button(left_hdr, text="☰", width=3, style="Small.TButton", command=self._toggle_sidebar).pack(
            side="left", padx=(0, 10)
        )
        ttk.Label(left_hdr, text="FEFW Mod 工作台", style="SideTitle.TLabel").pack(side="left")
        self._mode_badge = ttk.Label(left_hdr, text="", style="AccentChip.TLabel")
        self._mode_badge.pack(side="left", padx=(10, 0))

        right_hdr = ttk.Frame(top, style="Header.TFrame")
        right_hdr.pack(side="right")

        self.van_lbl = ttk.Label(
            right_hdr, text=f"基线: {_short_path(self.vanilla_dir, 26)}", style="SideMuted.TLabel"
        )
        self.van_lbl.pack(side="left")
        ttk.Button(right_hdr, text="切换基线…", style="Small.TButton", command=self._pick_vanilla).pack(
            side="left", padx=(6, 10)
        )

        self.mod_lbl = ttk.Label(
            right_hdr, text=f"Mod: {_short_path(self.mod_dir, 26)}", style="SideMuted.TLabel"
        )
        self.mod_lbl.pack(side="left")
        ttk.Button(right_hdr, text="切换 Mod…", style="Small.TButton", command=self._pick_mod).pack(
            side="left", padx=(6, 10)
        )
        self._save_all_btn = ttk.Button(
            right_hdr, text="保存全部", style="Accent.TButton", command=self._on_save_all
        )
        self._save_all_btn.pack(side="left", padx=(0, 6))
        self._export_all_romfs_btn = ttk.Button(
            right_hdr, text="统一导出 RomFS…", style="Small.TButton", command=self._on_export_unified_romfs
        )
        self._export_all_romfs_btn.pack(side="left", padx=(0, 8))
        ttk.Button(right_hdr, text="重新解析", style="Small.TButton", command=self._reload).pack(side="left")

        self._top_sep = ttk.Separator(self, orient="horizontal")
        self._top_sep.pack(fill="x")

        self._global_g0_banner = ttk.Frame(self, style="Header.TFrame", padding=(12, 3))
        self._global_g0_hint_lbl = ttk.Label(
            self._global_g0_banner,
            text="提示：当前加载的是 G0 增量 Mod，首版「保存全部」与「统一导出 RomFS」已禁用，请继续使用各编辑页原有保存/导出入口。",
            style="SideMuted.TLabel",
        )
        self._global_g0_hint_lbl.pack(side="left")

        # Status bar (packed bottom before workspace so switching views keeps it visible)
        status_bar = ttk.Frame(self, style="Header.TFrame", padding=(12, 5))
        status_bar.pack(side="bottom", fill="x")
        self._mute_normal_impact_preview = False
        self.restore_impact_btn = ttk.Button(status_bar, text="普通预览已静音 · 点击恢复",
                                             command=lambda: self.set_impact_mute(False))
        self.status_var = tk.StringVar(value="就绪")
        ttk.Label(status_bar, textvariable=self.status_var, style="Status.TLabel").pack(side="left")

        # Main workspace: left sidebar + right body
        workspace = ttk.Frame(self)
        workspace.pack(fill="both", expand=True)

        self._sidebar = ttk.Frame(workspace, style="Side.TFrame", width=184, padding=(8, 10))
        self._sidebar.pack(side="left", fill="y")
        self._sidebar.pack_propagate(False)

        for g_idx, (grp_title, items) in enumerate(MODE_NAV_GROUPS):
            ttk.Label(
                self._sidebar, text=grp_title, style="SideSection.TLabel",
                padding=(4, 0, 0, 4),
            ).pack(anchor="w", pady=(0 if g_idx == 0 else 12, 2))
            for mode, label, _hint in items:
                btn = ttk.Button(
                    self._sidebar,
                    text=label,
                    style="Nav.TButton",
                    command=lambda m=mode: self._select_mode(m),
                )
                btn.pack(fill="x", pady=2)
                self._nav_buttons[mode] = btn

        # Bottom appearance controls in sidebar
        appear = ttk.Frame(self._sidebar, style="Side.TFrame")
        appear.pack(side="bottom", fill="x", pady=(8, 0))
        ttk.Separator(appear, orient="horizontal").pack(fill="x", pady=(0, 8))
        ttk.Label(appear, text="界面配色", style="SideSection.TLabel").pack(anchor="w", pady=(0, 4))
        SegmentedBar(
            appear,
            self._theme_key,
            [("light", "浅色"), ("slate", "柔灰"), ("dark", "深色")],
            command=self._apply_appearance,
            style="Side.TFrame",
        ).pack(fill="x", pady=(0, 8))
        ttk.Label(appear, text="字体大小", style="SideSection.TLabel").pack(anchor="w", pady=(0, 4))
        SegmentedBar(
            appear,
            self._font_key,
            [(k, lbl) for k, (lbl, _sz) in FONT_PRESETS.items()],
            command=self._apply_appearance,
            style="Side.TFrame",
        ).pack(fill="x")

        ttk.Separator(workspace, orient="vertical").pack(side="left", fill="y")

        self._body = ttk.Frame(workspace, padding=(10, 10, 10, 8))
        self._body.pack(side="left", fill="both", expand=True)

        # Main 3-pane split (browser modes)
        self._paned = ttk.PanedWindow(self._body, orient="horizontal")
        self._paned.pack(fill="both", expand=True)
        paned = self._paned
        self._map_editor: MapConfigEditorFrame | None = None
        self._item_editor: ItemConfigEditorFrame | None = None
        self._skill_editor: SkillConfigEditorFrame | None = None
        self._job_editor: JobConfigEditorFrame | None = None
        self._person_editor: PersonConfigEditorFrame | None = None
        self._merge_frame: ModMergeFrame | None = None
        self._shared_item_skill_session: ic.ItemConfigSession | None = None
        self._lazy_job_session: jc.JobConfigSession | None = None
        self._lazy_person_session: pc.PersonConfigSession | None = None
        self._lazy_map_session: mc.MapConfigSession | None = None

        # Pane 1: file list
        left = ttk.Frame(paned, style="Section.TFrame", padding=10)
        paned.add(left, weight=2)
        ttk.Label(left, text="文件列表", style="SectionTitle.TLabel").pack(anchor="w")
        self.file_search = ttk.Entry(left)
        self.file_search.pack(fill="x", pady=(6, 8))
        self.file_search.bind("<KeyRelease>", lambda _e: self._refresh_file_tree())

        f_wrap = ScrolledTreeview(left, columns=("desc", "info"), show="tree headings", selectmode="browse")
        f_wrap.pack(fill="both", expand=True)
        self.file_tree = f_wrap.tree
        self.file_tree.heading("#0", text="文件", anchor="w")
        self.file_tree.heading("desc", text="内容说明", anchor="w")
        self.file_tree.heading("info", text="摘要", anchor="w")
        self.file_tree.column("#0", width=140, minwidth=95)
        self.file_tree.column("desc", width=180, minwidth=110)
        self.file_tree.column("info", width=80, minwidth=65, stretch=False)
        self.file_tree.bind("<<TreeviewSelect>>", self._on_file_select)

        # Pane 2: entries (tables / groups / rows)
        mid = ttk.Frame(paned, style="Section.TFrame", padding=10)
        paned.add(mid, weight=3)
        mid_top = ttk.Frame(mid, style="Card.TFrame")
        mid_top.pack(fill="x")
        ttk.Label(mid_top, text="记录列表", style="SectionTitle.TLabel").pack(side="left")
        self.entry_count_lbl = ttk.Label(mid_top, text="", style="Muted.TLabel")
        self.entry_count_lbl.pack(side="right")

        mid_filter = ttk.Frame(mid, style="Card.TFrame")
        mid_filter.pack(fill="x", pady=(6, 8))
        self.search_entry = ttk.Entry(mid_filter, textvariable=self._search_var)
        self.search_entry.pack(side="left", fill="x", expand=True)
        self._search_var.trace_add("write", lambda *_a: self._refresh_entry_tree())
        self.status_cb = ttk.Combobox(
            mid_filter, state="readonly", width=9,
            textvariable=self._filter_status, values=("全部", "新增", "修改", "删除"),
        )
        self.status_cb.pack(side="left", padx=(6, 0))
        self.status_cb.bind("<<ComboboxSelected>>", lambda _e: self._refresh_entry_tree())

        e_wrap = ScrolledTreeview(mid, columns=("tag", "summary"), show="tree headings", selectmode="browse")
        e_wrap.pack(fill="both", expand=True)
        self.entry_tree = e_wrap.tree
        self.entry_tree.heading("#0", text="表 / 分组 / 行键", anchor="w")
        self.entry_tree.heading("tag", text="状态", anchor="w")
        self.entry_tree.heading("summary", text="说明", anchor="w")
        self.entry_tree.column("#0", width=170, minwidth=110)
        self.entry_tree.column("tag", width=64, minwidth=50, stretch=False)
        self.entry_tree.column("summary", width=150, minwidth=90)
        self.entry_tree.tag_configure("added", foreground=self.palette["added"])
        self.entry_tree.tag_configure("modified", foreground=self.palette["modified"])
        self.entry_tree.tag_configure("removed", foreground=self.palette["removed"])
        self.entry_tree.bind("<<TreeviewSelect>>", self._on_entry_select)

        # Pane 3: details (fields table + JSON preview)
        right = ttk.Frame(paned, style="Section.TFrame", padding=10)
        paned.add(right, weight=5)
        r_top = ttk.Frame(right, style="Card.TFrame")
        r_top.pack(fill="x")
        self.detail_title = ttk.Label(r_top, text="选中一条记录查看全部字段", style="SectionTitle.TLabel")
        self.detail_title.pack(side="left")
        ttk.Checkbutton(
            r_top, text="仅显示改动字段", variable=self._only_changed_fields,
            command=self._render_selected_entry,
        ).pack(side="right")

        r_bar = ttk.Frame(right, style="Card.TFrame")
        r_bar.pack(fill="x", pady=(8, 8))
        SegmentedBar(
            r_bar,
            self._detail_view,
            [("fields", "字段详情"), ("json", "JSON 原始结构")],
            command=self._on_detail_view_change,
        ).pack(side="left")

        self._detail_stack = ttk.Frame(right, style="Card.TFrame")
        self._detail_stack.pack(fill="both", expand=True)

        self._tab_fields = ScrolledTreeview(
            self._detail_stack, columns=("ftype", "vanilla", "mod"), show="tree headings", selectmode="browse"
        )
        self.field_tree = self._tab_fields.tree
        self.field_tree.heading("#0", text="字段名", anchor="w")
        self.field_tree.heading("ftype", text="类型", anchor="w")
        self.field_tree.heading("vanilla", text="原版值", anchor="w")
        self.field_tree.heading("mod", text="Mod / 解析值", anchor="w")
        self.field_tree.column("#0", width=180, minwidth=120)
        self.field_tree.column("ftype", width=80, minwidth=60, stretch=False)
        self.field_tree.column("vanilla", width=230, minwidth=120)
        self.field_tree.column("mod", width=260, minwidth=140)
        self.field_tree.tag_configure("changed", foreground=self.palette["modified"])
        self.field_tree.tag_configure("added", foreground=self.palette["added"])
        self._tab_fields.pack(fill="both", expand=True)

        self._tab_json = ttk.Frame(self._detail_stack, style="Card.TFrame")
        self._tab_json.columnconfigure(0, weight=1)
        self._tab_json.rowconfigure(0, weight=1)
        self.json_text = tk.Text(self._tab_json, wrap="none")
        self.json_text._is_mono_text = True  # type: ignore[attr-defined]
        assert self.fonts is not None
        style_text_widget(self.json_text, self.palette, self.fonts.mono_body)
        js_y = ttk.Scrollbar(self._tab_json, orient="vertical", command=self.json_text.yview)
        js_x = ttk.Scrollbar(self._tab_json, orient="horizontal", command=self.json_text.xview)
        self.json_text.configure(yscrollcommand=js_y.set, xscrollcommand=js_x.set)
        self.json_text.grid(row=0, column=0, sticky="nsew")
        js_y.grid(row=0, column=1, sticky="ns")
        js_x.grid(row=1, column=0, sticky="ew")

    def _cancel_after_id(self, attr: str) -> None:
        aid = getattr(self, attr, None)
        if aid is not None:
            try:
                self.after_cancel(aid)
            except tk.TclError:
                pass
            setattr(self, attr, None)

    def destroy(self) -> None:
        self._loading = False
        self._cancel_after_id("_bring_front_after_id")
        self._cancel_after_id("_topmost_after_id")
        self._cancel_after_id("_poll_after_id")
        self._cancel_after_id("_ref_build_after_id")
        self._cancel_after_id("_ref_debounce_after_id")
        if self._ref_index_mgr is not None:
            self._ref_index_mgr.cancel_active_build()
        if self._ref_window is not None:
            win = self._ref_window
            self._ref_window = None
            try:
                if win.winfo_exists():
                    win.destroy()
            except tk.TclError:
                pass
        super().destroy()

    def _load_initial(self) -> None:
        if self._mode.get() in ("ref_query", "map_edit", "item_edit", "skill_edit", "job_edit", "person_edit", "merge"):
            self._on_mode_change()
        else:
            self._reload()
        self._cancel_after_id("_bring_front_after_id")
        self._bring_front_after_id = self.after(100, self._bring_to_front)

    def _clear_topmost(self) -> None:
        self._topmost_after_id = None
        try:
            if self.winfo_exists():
                self.attributes("-topmost", False)
        except tk.TclError:
            pass

    def _bring_to_front(self) -> None:
        self._bring_front_after_id = None
        try:
            if not self.winfo_exists() or self.state() == "withdrawn":
                return
            self.deiconify()
            self.lift()
            self.attributes("-topmost", True)
            self._cancel_after_id("_topmost_after_id")
            self._topmost_after_id = self.after(200, self._clear_topmost)
            self.focus_force()
        except tk.TclError:
            pass

    def _on_close(self) -> None:
        if self._merge_frame is not None and self._merge_frame.is_exporting():
            if not messagebox.askyesno(
                "合并导出进行中",
                "后台正在导出合并 RomFS，现在退出将尝试在最终交付前中止导出。\n确认退出吗？",
                parent=self,
            ):
                return
        if not self._confirm_discard_unsaved("退出程序"):
            return
        self.destroy()

    def set_vanilla_dir(self, path: Path) -> bool:
        if self._merge_frame is not None and self._merge_frame.is_exporting():
            messagebox.showwarning(
                "合并导出进行中",
                "「Mod 合并」正在后台导出 RomFS，请等待导出完成后再切换原版基线。",
                parent=self,
            )
            return False
        editors = tuple(
            e
            for e, active in (
                ("map_edit", self._map_editor is not None or self._active_map_session() is not None),
                ("item_edit", self._item_editor is not None or self._shared_item_skill_session is not None),
                ("skill_edit", self._skill_editor is not None or self._shared_item_skill_session is not None),
                ("job_edit", self._job_editor is not None or self._active_job_session() is not None),
                ("person_edit", self._person_editor is not None or self._active_person_session() is not None),
            )
            if active
        )
        if editors and not self._confirm_discard_unsaved("切换基线目录", editors=editors):
            return False
        raw_van = Path(path)
        new_van_gd = mp._find_vanilla_gamedata(raw_van)
        staged = self._stage_editor_sessions(new_van_gd, self.mod_dir)
        self._commit_editor_sessions(staged)
        self.set_impact_mute(False)
        self._vanilla_raw_dir = raw_van
        self.vanilla_dir = new_van_gd
        self.van_lbl.configure(text=f"基线: {_short_path(self.vanilla_dir, 26)}")
        self._bin_cache.clear()
        self._bin_cache_sig.clear()
        self._diff_cache.clear()
        self._sync_global_action_buttons()
        self._sync_ref_roots_and_assets()
        if self._merge_frame is not None:
            self._merge_frame.set_vanilla_dir(self._vanilla_raw_dir)
        if self._mode.get() == "diff":
            self._reload()
        if self._mode.get() not in ("map_edit", "item_edit", "skill_edit", "job_edit", "person_edit", "merge", "ref_query"):
            self._reload()
        return True

    def set_mod_dir(self, path: Path) -> bool:
        if self._merge_frame is not None and self._merge_frame.is_exporting():
            messagebox.showinfo(
                "提示",
                "Mod 合并正在导出，请等待完成后再切换 Mod 目录。",
                parent=self,
            )
            return False
        editors = tuple(
            e
            for e, active in (
                ("map_edit", self._map_editor is not None or self._active_map_session() is not None),
                ("item_edit", self._item_editor is not None or self._shared_item_skill_session is not None),
                ("skill_edit", self._skill_editor is not None or self._shared_item_skill_session is not None),
                ("job_edit", self._job_editor is not None or self._active_job_session() is not None),
                ("person_edit", self._person_editor is not None or self._active_person_session() is not None),
            )
            if active
        )
        if editors and not self._confirm_discard_unsaved("切换 Mod 目录", editors=editors):
            return False
        new_mod_dir = mp.resolve_mod_gamedata_dir(path)
        staged = self._stage_editor_sessions(self.vanilla_dir, new_mod_dir)
        self._commit_editor_sessions(staged)
        self.set_impact_mute(False)
        self.mod_dir = new_mod_dir
        self.mod_lbl.configure(text=f"Mod: {_short_path(self.mod_dir, 26)}")
        self._bin_cache.clear()
        self._bin_cache_sig.clear()
        self._diff_cache.clear()
        self._sync_global_action_buttons()
        self._sync_ref_roots_and_assets()
        if self._merge_frame is not None:
            self._merge_frame.set_active_mod_dir(self.mod_dir)
        if self._mode.get() == "diff":
            self._reload()
        if self._mode.get() not in ("map_edit", "item_edit", "skill_edit", "job_edit", "person_edit", "merge", "ref_query"):
            self._mode.set("diff")
            self._reload()
        return True

    def set_romfs_dir(self, path: Path | None) -> bool:
        if self._merge_frame is not None and self._merge_frame.is_exporting():
            messagebox.showinfo(
                "提示",
                "Mod 合并正在导出，请等待完成后再切换游戏素材目录 (RomFS)。",
                parent=self,
            )
            # Roll back any sub-editor that updated its own resolver prior to calling on_romfs_change
            for ed in (
                self._person_editor,
                self._item_editor,
                self._skill_editor,
                self._job_editor,
            ):
                if ed is not None:
                    ed.set_romfs_dir(self._romfs_dir, notify_parent=False)
            return False
        self._romfs_dir = path if (path and path.is_dir()) else None
        save_ui_settings(
            self._theme_key.get(),
            self._font_key.get(),
            romfs_dir=str(self._romfs_dir) if self._romfs_dir else "",
        )
        if self._person_editor is not None:
            self._person_editor.set_romfs_dir(self._romfs_dir, notify_parent=False)
        if self._item_editor is not None:
            self._item_editor.set_romfs_dir(self._romfs_dir, notify_parent=False)
        if self._skill_editor is not None:
            self._skill_editor.set_romfs_dir(self._romfs_dir, notify_parent=False)
        if self._job_editor is not None:
            self._job_editor.set_romfs_dir(self._romfs_dir, notify_parent=False)
        if self._merge_frame is not None:
            self._merge_frame.set_romfs_dir(self._romfs_dir)
        if self._ref_asset_resolver is not None:
            self._ref_asset_resolver.set_roots(
                vanilla_root=self._vanilla_raw_dir,
                mod_root=mp.resolve_mod_data_root(self.mod_dir) if self.mod_dir else None,
                romfs_root=self._romfs_dir,
            )
            if self._ref_query_frame is not None:
                self._ref_query_frame.set_asset_resolver(self._ref_asset_resolver)
            if self._ref_window is not None:
                self._ref_window.browser.set_asset_resolver(self._ref_asset_resolver)
        return True

    def _pick_vanilla(self) -> None:
        picked = filedialog.askdirectory(title="选择原版目录（或 GameData 目录）", initialdir=str(HERE))
        if picked:
            try:
                self.set_vanilla_dir(Path(picked))
            except Exception as exc:
                messagebox.showerror("切换基线目录失败", str(exc), parent=self)

    def _pick_mod(self) -> None:
        picked = filedialog.askdirectory(title="选择 Mod 目录（支持 romfs / g0-data / GameData）", initialdir=str(HERE))
        if picked:
            try:
                self.set_mod_dir(Path(picked))
            except Exception as exc:
                messagebox.showerror("切换 Mod 目录失败", str(exc), parent=self)

    def _on_mode_change(self) -> None:
        mode = self._mode.get()
        if mode == "diff" and not self.mod_dir:
            messagebox.showinfo("提示", "请先选择一个 Mod 的 GameData 目录。")
            self._mode.set("browse")
            mode = "browse"
        def _hide_all_editors() -> None:
            self._paned.pack_forget()
            for ed in (
                self._map_editor,
                self._item_editor,
                self._skill_editor,
                self._job_editor,
                self._person_editor,
            ):
                if ed is not None:
                    ed.pack_forget()
            if self._merge_frame is not None:
                self._merge_frame.on_hidden()
                self._merge_frame.pack_forget()
            if self._ref_query_frame is not None:
                self._ref_query_frame.pack_forget()

        if mode == "ref_query":
            _hide_all_editors()
            if self._ref_query_frame is None:
                self._ref_query_frame = GlobalRefBrowserFrame(
                    self._body,
                    self.palette,
                    on_jump_target=self.open_reference_target,
                    on_request_refresh=lambda force=True: self.request_ref_index_build(force_full=force),
                    on_popout=lambda st: self.open_global_ref_query(popout=True, initial_state=st),
                    on_batch_replace=self.open_batch_replace_dialog,
                    asset_resolver=self._get_ref_asset_resolver(),
                    status_cb=self.status_var.set,
                )
            self._ref_query_frame.pack(fill="both", expand=True)
            mgr = self.get_ref_index_manager()
            if mgr.snapshot is not None:
                self._ref_query_frame.apply_snapshot(mgr.snapshot)
                self.request_ref_index_build(force_full=False)
            elif not self._ref_building:
                self._ref_query_frame.set_building(True, "正在后台构建全局引用索引…")
                self.request_ref_index_build(force_full=False)
            self._sync_nav_state()
            return

        if mode == "merge":
            _hide_all_editors()
            if self._merge_frame is None:
                self._merge_frame = ModMergeFrame(
                    self._body,
                    self.palette,
                    self.status_var.set,
                    vanilla_dir=self._vanilla_raw_dir,
                    active_mod_dir=self.mod_dir,
                    romfs_dir=self._romfs_dir,
                    get_unsaved_parts=self._unsaved_editor_parts,
                )
            self._merge_frame.pack(fill="both", expand=True)
            self._merge_frame.on_shown()
            self._sync_nav_state()
            return

        if mode == "map_edit":
            _hide_all_editors()
            if self._map_editor is None:
                self._map_editor = MapConfigEditorFrame(
                    self._body,
                    self.palette,
                    self.status_var.set,
                    on_open_global_ref=self.open_global_ref_query,
                    on_data_changed=self.notify_editor_data_changed,
                )
                self._map_editor.impact_guard_host = self
                self._map_editor.shared_banner = SharedTemplateBanner(self._map_editor, self._map_editor)
                self._map_editor.shared_banner.pack(fill="x", before=self._map_editor.pack_slaves()[0])
                self._map_editor.pack(fill="both", expand=True)
                self._load_map_editor()
            else:
                self._map_editor.pack(fill="both", expand=True)
            self._sync_nav_state()
            return
        if mode == "item_edit":
            _hide_all_editors()
            if self._item_editor is None:
                self._item_editor = ItemConfigEditorFrame(
                    self._body,
                    self.palette,
                    self.status_var.set,
                    on_open_skill=self._open_skill_in_editor,
                    on_session_saved=self._sync_item_skill_views,
                    romfs_dir=self._romfs_dir,
                    on_romfs_change=self.set_romfs_dir,
                    on_open_global_ref=self.open_global_ref_query,
                    on_jump_ref=self.open_reference_target,
                    ref_index_provider=self._ensure_ref_snapshot_for_inline,
                    on_data_changed=self.notify_editor_data_changed,
                )
                self._item_editor.impact_guard_host = self
                self._item_editor.shared_banner = SharedTemplateBanner(self._item_editor, self._item_editor)
                self._item_editor.shared_banner.pack(fill="x", before=self._item_editor.pack_slaves()[0])
                self._item_editor.pack(fill="both", expand=True)
                self._load_item_editor()
            else:
                self._item_editor.refresh_all_views()
                self._item_editor.pack(fill="both", expand=True)
            self._sync_nav_state()
            return
        if mode == "skill_edit":
            _hide_all_editors()
            if self._skill_editor is None:
                self._skill_editor = SkillConfigEditorFrame(
                    self._body,
                    self.palette,
                    self.status_var.set,
                    on_session_saved=self._sync_item_skill_views,
                    romfs_dir=self._romfs_dir,
                    on_romfs_change=self.set_romfs_dir,
                    on_open_global_ref=self.open_global_ref_query,
                    on_jump_ref=self.open_reference_target,
                    ref_index_provider=self._ensure_ref_snapshot_for_inline,
                    on_data_changed=self.notify_editor_data_changed,
                )
                self._skill_editor.impact_guard_host = self
                self._skill_editor.shared_banner = SharedTemplateBanner(self._skill_editor, self._skill_editor)
                self._skill_editor.shared_banner.pack(fill="x", before=self._skill_editor.pack_slaves()[0])
                self._skill_editor.pack(fill="both", expand=True)
                self._load_skill_editor()
            else:
                self._skill_editor.refresh_all_views()
                self._skill_editor.pack(fill="both", expand=True)
            self._sync_nav_state()
            return
        if mode == "job_edit":
            _hide_all_editors()
            if self._job_editor is None:
                self._job_editor = JobConfigEditorFrame(
                    self._body,
                    self.palette,
                    self.status_var.set,
                    on_open_skill=self._open_skill_in_editor,
                    on_open_item=self._open_item_in_editor,
                    on_open_person=self._open_person_in_editor,
                    on_job_changed=self._sync_job_views,
                    romfs_dir=self._romfs_dir,
                    on_romfs_change=self.set_romfs_dir,
                    on_open_global_ref=self.open_global_ref_query,
                    on_jump_ref=self.open_reference_target,
                )
                self._job_editor.impact_guard_host = self
                self._job_editor.shared_banner = SharedTemplateBanner(self._job_editor, self._job_editor)
                self._job_editor.shared_banner.pack(fill="x", before=self._job_editor.pack_slaves()[0])
                self._job_editor.pack(fill="both", expand=True)
                self._load_job_editor()
            else:
                self._job_editor.refresh_all_views()
                self._job_editor.pack(fill="both", expand=True)
            self._sync_nav_state()
            return
        if mode == "person_edit":
            _hide_all_editors()
            if self._person_editor is None:
                self._person_editor = PersonConfigEditorFrame(
                    self._body,
                    self.palette,
                    self.status_var.set,
                    romfs_dir=self._romfs_dir,
                    on_romfs_change=self.set_romfs_dir,
                    on_open_global_ref=self.open_global_ref_query,
                    on_data_changed=self.notify_editor_data_changed,
                )
                self._person_editor.impact_guard_host = self
                self._person_editor.shared_banner = SharedTemplateBanner(self._person_editor, self._person_editor)
                self._person_editor.shared_banner.pack(fill="x", before=self._person_editor.pack_slaves()[0])
                self._person_editor.pack(fill="both", expand=True)
                self._load_person_editor()
            else:
                self._person_editor.refresh_all_views()
                self._person_editor.pack(fill="both", expand=True)
            self._sync_nav_state()
            return
        _hide_all_editors()
        self._paned.pack(fill="both", expand=True)
        self._sync_nav_state()
        self._refresh_file_tree()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="FEFW GameData / Mod 数据解析浏览器")
    parser.add_argument("--vanilla", type=Path, default=None, help="原版根目录或 GameData 目录")
    parser.add_argument("--mod", type=Path, default=None, help="Mod 目录（支持 romfs/、g0-data/ 或 GameData/）")
    parser.add_argument(
        "--mode",
        choices=("ref_query", "diff", "merge", "browse", "terrain", "map_edit", "item_edit", "skill_edit", "job_edit", "person_edit"),
        default=None,
        help="启动时直接进入的视图模式",
    )
    args = parser.parse_args(argv)
    app = ModViewerApp(vanilla_dir=args.vanilla, mod_dir=args.mod, initial_mode=args.mode)
    app.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
