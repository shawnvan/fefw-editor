"""mod_merge_ui.py - Tkinter UI frame for the Mod Workbench 'Mod 合并' page."""
from __future__ import annotations

from collections import OrderedDict
from pathlib import Path
import queue
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from typing import Any, Callable

import mod_merge as mm
import mod_merge_bin_structure as mmbs
import mod_merge_dispos as mmd
import mod_merge_face as mmf
import mod_merge_icon as mmi
import mod_merge_msbt as mmm
import mod_merge_plan as mmp
import mod_merge_preflight as mmpf
import mod_merge_terrain as mmt
from mod_merge_ui_plan import ModMergePlanMixin
from mod_merge_ui_preflight import ModMergePreflightMixin
from mod_merge_ui_preview_panel import ModMergePreviewPanelMixin
import mod_project as mp
from mod_ui_theme import ScrolledTreeview, short_path, style_text_widget

HERE = Path(__file__).resolve().parent


def _short_dir(path: Path | None, max_len: int = 44) -> str:
    return short_path(path, max_len=max_len)


class ModMergeFrame(ModMergePreviewPanelMixin, ModMergePlanMixin, ModMergePreflightMixin, ttk.Frame):
    """Two-Mod merge & conflict resolution page hosted inside `ModViewerApp`."""

    ALL_FILES_IID = "__ALL__"

    def __init__(
        self,
        master: tk.Misc,
        palette: dict[str, str],
        set_status: Callable[[str], None],
        *,
        vanilla_dir: Path,
        active_mod_dir: Path | None = None,
        romfs_dir: Path | None = None,
        get_unsaved_parts: Callable[[], list[str]] | None = None,
    ) -> None:
        super().__init__(master)
        self.palette = dict(palette)
        self._set_status = set_status
        self._get_unsaved_parts = get_unsaved_parts or (lambda: [])

        self._vanilla_dir = Path(vanilla_dir)
        self._active_mod_dir: Path | None = Path(active_mod_dir) if active_mod_dir else None
        self._romfs_dir: Path | None = Path(romfs_dir) if romfs_dir else None

        # Mod A defaults to active workbench Mod (resolved to data root when available); B chosen separately.
        self._mod_a_dir: Path | None = (
            mp.resolve_mod_data_root(self._active_mod_dir) if self._active_mod_dir is not None else None
        )
        self._mod_b_dir: Path | None = None
        self._mod_a_user_overridden = False

        self._plan: mm.MergePlan | None = None
        self._choices: dict[str, str] = {}
        self._choice_undo_stack: list[dict[str, str]] = []
        self._reuse_report: mmp.ReuseReport | None = None
        self._selected_file_filter: str | None = None  # None = all files
        self._item_by_iid: dict[str, mm.MergeItem] = {}
        self._effective_items: list[mm.MergeItem] = []
        self._effective_file_items: dict[str, list[mm.MergeItem]] = {}
        self._effective_person_remaps: dict[str, dict[str, int]] = {}

        # Background worker state
        self._is_visible = False
        self._analyzing = False
        self._loading_plan = False
        self._exporting = False
        self._analysis_gen = 0
        self._load_gen = 0
        self._export_gen = 0
        self._export_cancel_event: threading.Event | None = None
        self._pending_export_notice: tuple[str, str, str] | None = None
        self._preflighting = False
        self._preflight_gen = 0
        self._preflight_cancel_event: threading.Event | None = None
        self._preflight_queue: queue.Queue[
            tuple[int, str, mmpf.PreflightReport | None, Exception | None]
        ] = queue.Queue()
        self._preflight_poll_after_id: str | None = None
        self._preflight_report: mmpf.PreflightReport | None = None
        self._preflight_stale = False
        self._preflight_open_dialog_pending = False
        self._preflight_report_win: tk.Toplevel | None = None
        self._preflight_report_widgets: dict[str, Any] = {}
        self._preflight_candidate_win: tk.Toplevel | None = None
        self._saved_filter_state: dict[str, Any] | None = None
        self._worker_queue: queue.Queue[tuple[int, mm.MergePlan | None, Exception | None]] = queue.Queue()
        self._load_queue: queue.Queue[
            tuple[int, mmp.LoadedMergePlan | None, mm.MergePlan | None, Exception | None, Any]
        ] = queue.Queue()
        self._export_queue: queue.Queue[tuple[int, dict[str, Any] | None, Exception | None]] = queue.Queue()
        self._poll_after_id: str | None = None
        self._load_poll_after_id: str | None = None
        self._export_poll_after_id: str | None = None
        self._last_export_result: dict[str, Any] | None = None
        self._exported_target_dirs: list[Path] = []
        self._pending_export_dirs: dict[int, tuple[Path, Path, bool]] = {}
        self._has_pending_romfs_dir = False
        self._pending_romfs_dir: Path | None = None
        self._reuse_report_win: tk.Toplevel | None = None
        self._reuse_report_widgets: dict[str, Any] = {}
        self._active_load_dialog: tk.Toplevel | None = None

        # Face texture preview state (bounded LRU cache, single bounded worker thread, coalesced latest request)
        self._face_preview_cache_max = 48
        self._face_preview_cache: OrderedDict[tuple[Any, ...], mmf.DecodedFacePreview] = OrderedDict()
        self._face_preview_queue: queue.Queue[
            tuple[int, int, str, dict[str, tuple[tuple[Any, ...] | None, mmf.DecodedFacePreview | None]]]
        ] = queue.Queue()
        self._face_preview_cond = threading.Condition()
        self._face_preview_pending_job: tuple[
            int, int, str, str, str, str, dict[str, tuple[tuple[Any, ...], Path, str, str]]
        ] | None = None
        self._face_preview_worker_thread: threading.Thread | None = None
        self._face_preview_worker_starts = 0
        self._face_preview_stop = False
        self._face_preview_req_seq = 0
        self._face_preview_loading = False
        self._face_preview_poll_after_id: str | None = None
        self._face_preview_item_iid: str | None = None
        self._face_preview_results: dict[str, mmf.DecodedFacePreview | None] = {
            "base": None,
            "a": None,
            "b": None,
        }
        self._face_preview_photos: dict[str, tk.PhotoImage | None] = {
            "base": None,
            "a": None,
            "b": None,
        }
        self._face_zoom_windows: list[tk.Toplevel] = []

        # Filter variables
        self._only_conflicts_var = tk.BooleanVar(value=False)
        self._keyword_var = tk.StringVar(value="")
        self._reuse_filter_var = tk.StringVar(value="全部项")

        self._build_ui()
        self.apply_theme(self.palette)
        self._refresh_source_labels()
        self.refresh_unsaved_notice()
        self._refresh_summary_and_views()

    def _build_ui(self) -> None:
        # 1. Top source selection card
        src_card = ttk.Frame(self, style="Section.TFrame", padding=(10, 8))
        src_card.pack(fill="x", pady=(0, 8))

        row0 = ttk.Frame(src_card, style="Card.TFrame")
        row0.pack(fill="x", pady=(0, 4))
        ttk.Label(row0, text="双 Mod 合并（只读分析与冲突处理）", style="SectionTitle.TLabel").pack(side="left")
        self._van_lbl = ttk.Label(row0, text="", style="Muted.TLabel")
        self._van_lbl.pack(side="right")

        row_a = ttk.Frame(src_card, style="Card.TFrame")
        row_a.pack(fill="x", pady=2)
        ttk.Label(row_a, text="Mod A（默认当前 Mod）：", width=20, style="Card.TLabel").pack(side="left")
        self._mod_a_lbl = ttk.Label(row_a, text="未选择", style="Muted.TLabel")
        self._mod_a_lbl.pack(side="left", fill="x", expand=True)
        self._use_cur_a_btn = ttk.Button(
            row_a, text="填入当前 Mod", style="Small.TButton", command=self._fill_a_with_active_mod
        )
        self._use_cur_a_btn.pack(side="right", padx=(6, 0))
        self._pick_a_btn = ttk.Button(
            row_a, text="选择 Mod A…", style="Small.TButton", command=self._pick_mod_a
        )
        self._pick_a_btn.pack(side="right", padx=(6, 0))

        row_b = ttk.Frame(src_card, style="Card.TFrame")
        row_b.pack(fill="x", pady=2)
        ttk.Label(row_b, text="Mod B（对比/合并源）：", width=20, style="Card.TLabel").pack(side="left")
        self._mod_b_lbl = ttk.Label(row_b, text="未选择", style="Muted.TLabel")
        self._mod_b_lbl.pack(side="left", fill="x", expand=True)
        self._analyze_btn = ttk.Button(
            row_b, text="分析", style="Accent.TButton", command=self.start_analysis
        )
        self._analyze_btn.pack(side="right", padx=(8, 0))
        self._pick_b_btn = ttk.Button(
            row_b, text="选择 Mod B…", style="Small.TButton", command=self._pick_mod_b
        )
        self._pick_b_btn.pack(side="right", padx=(6, 0))

        # Disk-only persistent hint & dynamic warnings
        self._disk_hint_lbl = ttk.Label(
            src_card,
            text="说明：仅读取磁盘上已保存的普通 RomFS Mod 内容，选择 A/B 不会切换工作台当前 Mod，也不会修改原版、源 Mod 或当前编辑会话。",
            style="Muted.TLabel",
            wraplength=1120,
            justify="left",
        )
        self._disk_hint_lbl.pack(anchor="w", pady=(6, 0))

        self._unsaved_banner = ttk.Label(
            src_card,
            text="",
            style="Card.TLabel",
            wraplength=1120,
            justify="left",
        )
        self._notice_bar = ttk.Frame(src_card, style="Card.TFrame")
        self._baseline_notice_lbl = ttk.Label(
            self._notice_bar,
            text="",
            style="Muted.TLabel",
            wraplength=980,
            justify="left",
        )
        self._baseline_notice_lbl.pack(side="left", fill="x", expand=True, anchor="w")
        self._btn_view_warnings = ttk.Button(
            self._notice_bar,
            text="查看全部警告…",
            style="Small.TButton",
            command=self._open_warnings_dialog,
        )

        # Reuse report summary bar (shown only when a merge plan has been loaded)
        self._reuse_bar = ttk.Frame(src_card, style="Card.TFrame")
        self._reuse_banner_lbl = ttk.Label(
            self._reuse_bar,
            text="",
            style="Card.TLabel",
            wraplength=980,
            justify="left",
        )
        self._reuse_banner_lbl.pack(side="left", fill="x", expand=True, anchor="w")
        self._reuse_banner_btn = ttk.Button(
            self._reuse_bar,
            text="查看复用报告…",
            style="Small.TButton",
            command=self.open_reuse_report_dialog,
        )
        self._reuse_banner_btn.pack(side="right", padx=(8, 0), anchor="n")

        # Preflight report summary bar (independent from export notice & reuse report)
        self._preflight_bar = ttk.Frame(src_card, style="Card.TFrame")
        self._preflight_banner_lbl = ttk.Label(
            self._preflight_bar,
            text="",
            style="Card.TLabel",
            wraplength=920,
            justify="left",
        )
        self._preflight_banner_lbl.pack(side="left", fill="x", expand=True, anchor="w")
        self._preflight_banner_btn = ttk.Button(
            self._preflight_bar,
            text="查看预检报告…",
            style="Small.TButton",
            command=self.open_preflight_report_dialog,
        )
        self._preflight_banner_btn.pack(side="right", padx=(8, 0), anchor="n")
        self._preflight_preview_btn = ttk.Button(
            self._preflight_bar,
            text="最终差分…",
            style="Small.TButton",
            command=lambda: self.open_preflight_report_dialog(initial_tab="preview"),
        )
        self._preflight_preview_btn.pack(side="right", padx=(8, 0), anchor="n")

        # 2. Summary bar (always computed across ALL files)
        sum_card = ttk.Frame(self, style="Section.TFrame", padding=(10, 6))
        sum_card.pack(fill="x", pady=(0, 8))
        self._sum_files_lbl = ttk.Label(sum_card, text="涉及文件：0", style="SectionTitle.TLabel")
        self._sum_files_lbl.pack(side="left", padx=(0, 18))
        self._sum_auto_lbl = ttk.Label(sum_card, text="自动合并项：0", style="Card.TLabel")
        self._sum_auto_lbl.pack(side="left", padx=(0, 18))
        self._sum_conflict_lbl = ttk.Label(sum_card, text="待解决冲突：0", style="Card.TLabel")
        self._sum_conflict_lbl.pack(side="left", padx=(0, 18))
        self._sum_blocker_lbl = ttk.Label(sum_card, text="阻断项：0", style="Card.TLabel")
        self._sum_blocker_lbl.pack(side="left", padx=(0, 18))

        self._summary_right_frame = ttk.Frame(sum_card, style="Card.TFrame")
        self._summary_right_frame.pack(side="right")
        self._export_btn = ttk.Button(
            self._summary_right_frame,
            text="导出合并 RomFS…",
            style="Accent.TButton",
            command=self.export_merged_romfs,
        )
        self._export_btn.pack(side="right")
        self._report_btn = ttk.Button(
            self._summary_right_frame,
            text="复用报告…",
            style="Small.TButton",
            command=self.open_reuse_report_dialog,
        )
        self._report_btn.pack(side="right", padx=(0, 6))
        self._load_plan_btn = ttk.Button(
            self._summary_right_frame,
            text="加载方案…",
            style="Small.TButton",
            command=self.load_merge_plan,
        )
        self._load_plan_btn.pack(side="right", padx=(0, 6))
        self._save_plan_btn = ttk.Button(
            self._summary_right_frame,
            text="保存方案…",
            style="Small.TButton",
            command=self.save_merge_plan,
        )
        self._save_plan_btn.pack(side="right", padx=(0, 6))
        self._preflight_report_btn = ttk.Button(
            self._summary_right_frame,
            text="预检报告…",
            style="Small.TButton",
            command=self.open_preflight_report_dialog,
        )
        self._preflight_report_btn.pack(side="right", padx=(0, 6))
        self._preflight_btn = ttk.Button(
            self._summary_right_frame,
            text="预检",
            style="Small.TButton",
            command=self._on_preflight_button_click,
        )
        self._preflight_btn.pack(side="right", padx=(0, 6))

        # 3. Main split: left file filter + right items & detail preview
        paned = ttk.PanedWindow(self, orient="horizontal")
        paned.pack(fill="both", expand=True)

        left = ttk.Frame(paned, style="Section.TFrame", padding=8)
        paned.add(left, weight=2)
        ttk.Label(left, text="涉及文件", style="SectionTitle.TLabel").pack(anchor="w", pady=(0, 6))
        f_wrap = ScrolledTreeview(left, columns=("summary",), show="tree headings", selectmode="browse")
        f_wrap.pack(fill="both", expand=True)
        self.file_tree = f_wrap.tree
        self.file_tree.heading("#0", text="相对路径", anchor="w")
        self.file_tree.heading("summary", text="状态摘要", anchor="w")
        self.file_tree.column("#0", width=210, minwidth=130)
        self.file_tree.column("summary", width=110, minwidth=80, stretch=False)
        self.file_tree.bind("<<TreeviewSelect>>", self._on_file_select)

        right = ttk.Frame(paned, style="Section.TFrame", padding=8)
        paned.add(right, weight=6)

        # Right toolbar: filters + decision bar container
        filter_bar = ttk.Frame(right, style="Card.TFrame")
        filter_bar.pack(fill="x", pady=(0, 6))
        ttk.Checkbutton(
            filter_bar,
            text="仅看冲突",
            variable=self._only_conflicts_var,
            command=self._refresh_item_tree,
        ).pack(side="left", padx=(0, 10))
        ttk.Label(filter_bar, text="复用筛选：", style="Card.TLabel").pack(side="left")
        self._reuse_filter_combo = ttk.Combobox(
            filter_bar,
            textvariable=self._reuse_filter_var,
            values=("全部项", "已恢复", "内容变化", "历史未选", "新增", "待确认"),
            state="disabled",
            width=10,
        )
        self._reuse_filter_combo.pack(side="left", padx=(4, 10))
        self._reuse_filter_combo.bind("<<ComboboxSelected>>", lambda _e: self._refresh_item_tree())
        ttk.Label(filter_bar, text="关键词：", style="Card.TLabel").pack(side="left")
        self.keyword_entry = ttk.Entry(filter_bar, textvariable=self._keyword_var, width=28)
        self.keyword_entry.pack(side="left", padx=(4, 10))
        self._keyword_var.trace_add("write", lambda *_a: self._refresh_item_tree())
        self._filter_count_lbl = ttk.Label(filter_bar, text="显示 0 / 0 项", style="Muted.TLabel")
        self._filter_count_lbl.pack(side="right")
        self._restore_filter_btn = ttk.Button(
            filter_bar,
            text="恢复原筛选",
            style="Small.TButton",
            command=self.restore_saved_filters,
        )

        # Conflict decision toolbar (acts ONLY on currently selected resolvable conflicts)
        self._action_bar = ttk.Frame(right, style="Card.TFrame")
        self._action_bar.pack(fill="x", pady=(0, 6))
        ttk.Label(self._action_bar, text="选中冲突处理：", style="Card.TLabel").pack(side="left", padx=(0, 6))
        self._btn_choose_a = ttk.Button(
            self._action_bar,
            text="采用 A",
            style="Small.TButton",
            command=lambda: self.apply_choice_to_selection(mm.CHOICE_A),
        )
        self._btn_choose_a.pack(side="left", padx=(0, 6))
        self._btn_choose_b = ttk.Button(
            self._action_bar,
            text="采用 B",
            style="Small.TButton",
            command=lambda: self.apply_choice_to_selection(mm.CHOICE_B),
        )
        self._btn_choose_b.pack(side="left", padx=(0, 6))
        self._btn_choose_base = ttk.Button(
            self._action_bar,
            text="恢复原版",
            style="Small.TButton",
            command=lambda: self.apply_choice_to_selection(mm.CHOICE_BASE),
        )
        self._btn_choose_base.pack(side="left", padx=(0, 6))
        self._btn_clear_choice = ttk.Button(
            self._action_bar,
            text="撤销选择",
            style="Small.TButton",
            command=self.clear_choice_on_selection,
        )
        self._btn_clear_choice.pack(side="left", padx=(0, 6))
        self._btn_undo_choice = ttk.Button(
            self._action_bar,
            text="撤销上一步",
            style="Small.TButton",
            command=self.undo_last_choice,
        )
        self._btn_undo_choice.pack(side="left", padx=(0, 10))
        self._sel_hint_lbl = ttk.Label(
            self._action_bar,
            text="提示：支持 Shift/Ctrl 多选，批量操作仅作用于当前选中项",
            style="Muted.TLabel",
        )
        self._sel_hint_lbl.pack(side="left")

        # Main items table
        cols = ("file", "table", "group", "obj", "field", "base", "a_val", "b_val", "result", "status")
        i_wrap = ScrolledTreeview(right, columns=cols, show="headings", selectmode="extended")
        i_wrap.pack(fill="both", expand=True)
        self.item_tree = i_wrap.tree
        headings = (
            ("file", "文件", 150, 95, True),
            ("table", "表", 85, 60, False),
            ("group", "分组", 90, 60, False),
            ("obj", "对象", 155, 95, True),
            ("field", "字段", 125, 80, True),
            ("base", "原版", 105, 65, True),
            ("a_val", "Mod A", 105, 65, True),
            ("b_val", "Mod B", 105, 65, True),
            ("result", "结果", 115, 70, True),
            ("status", "状态", 95, 70, False),
        )
        for cid, text, w, mw, stretch in headings:
            self.item_tree.heading(cid, text=text, anchor="w")
            self.item_tree.column(cid, width=w, minwidth=mw, stretch=stretch)
        self.item_tree.bind("<<TreeviewSelect>>", self._on_item_select)
        self.item_tree.bind("<Double-1>", lambda _e: self._open_full_value_dialog())

        # Face / Icon portrait three-way visual comparison panel
        self._face_preview_frame = ttk.Frame(right, style="Section.TFrame", padding=(8, 6))
        fp_hdr = ttk.Frame(self._face_preview_frame, style="Card.TFrame")
        fp_hdr.pack(fill="x", pady=(0, 4))
        self._face_preview_title_lbl = ttk.Label(
            fp_hdr,
            text="头像贴图三图对比（点击缩略图可放大）",
            style="SectionTitle.TLabel",
        )
        self._face_preview_title_lbl.pack(side="left")
        self._face_zoom_all_btn = ttk.Button(
            fp_hdr,
            text="放大对比查看…",
            style="Small.TButton",
            command=lambda: self.open_face_zoom_dialog(None),
        )
        self._face_zoom_all_btn.pack(side="right")
        self._preview_checker_var = tk.BooleanVar(value=True)
        self._preview_checker_chk = ttk.Checkbutton(
            fp_hdr,
            text="透明棋盘格",
            variable=self._preview_checker_var,
            command=self._on_toggle_preview_checker,
        )
        self._preview_checker_chk.pack(side="right", padx=(0, 8))

        self._face_result_lbl = ttk.Label(
            self._face_preview_frame,
            text="",
            style="Card.TLabel",
            wraplength=920,
            justify="left",
        )
        self._face_result_lbl.pack(fill="x", anchor="w", pady=(0, 4))

        self._job_comp_frame = ttk.Frame(self._face_preview_frame, style="Card.TFrame", padding=(4, 2))
        self._job_comp_img_lbl = tk.Label(
            self._job_comp_frame,
            text="",
            width=12,
            height=4,
            relief="solid",
            borderwidth=1,
        )
        self._job_comp_img_lbl.pack(side="left", padx=(0, 8))
        self._job_comp_info_lbl = ttk.Label(
            self._job_comp_frame,
            text="",
            style="Muted.TLabel",
            wraplength=760,
            justify="left",
        )
        self._job_comp_info_lbl.pack(side="left", fill="x", expand=True)
        self._job_comp_photo: tk.PhotoImage | None = None

        fp_cards = ttk.Frame(self._face_preview_frame, style="Card.TFrame")
        fp_cards.pack(fill="x")
        for col_i in range(3):
            fp_cards.columnconfigure(col_i, weight=1, uniform="face_col")

        self._face_slots: dict[str, dict[str, Any]] = {}
        for col_i, (skey, stitle) in enumerate((("base", "原版"), ("a", "Mod A"), ("b", "Mod B"))):
            card = ttk.Frame(fp_cards, style="Card.TFrame", padding=(6, 4))
            card.grid(row=0, column=col_i, sticky="nsew", padx=(0 if col_i == 0 else 6, 0))
            hdr_r = ttk.Frame(card, style="Card.TFrame")
            hdr_r.pack(fill="x")
            title_lbl = ttk.Label(hdr_r, text=stitle, style="SectionTitle.TLabel")
            title_lbl.pack(side="left")
            zoom_btn = ttk.Button(
                hdr_r,
                text="放大",
                style="Small.TButton",
                command=lambda k=skey: self.open_face_zoom_dialog(k),
            )
            zoom_btn.pack(side="right")
            src_lbl = ttk.Label(card, text="", style="Muted.TLabel", wraplength=260, justify="left")
            src_lbl.pack(anchor="w", pady=(2, 2))
            img_lbl = tk.Label(
                card,
                text="",
                width=22,
                height=7,
                wraplength=150,
                justify="center",
                relief="solid",
                borderwidth=1,
                cursor="hand2",
            )
            img_lbl.pack(pady=(2, 2))
            img_lbl.bind("<Button-1>", lambda _e, k=skey: self.open_face_zoom_dialog(k))
            meta_lbl = ttk.Label(card, text="", style="Muted.TLabel", wraplength=260, justify="left")
            meta_lbl.pack(anchor="w")
            self._face_slots[skey] = {
                "card": card,
                "title": title_lbl,
                "source": src_lbl,
                "image": img_lbl,
                "meta": meta_lbl,
                "zoom_btn": zoom_btn,
            }

        # Full-value / blocker detail panel at bottom
        det_hdr = ttk.Frame(right, style="Card.TFrame")
        self._det_hdr_frame = det_hdr
        det_hdr.pack(fill="x", pady=(6, 2))
        ttk.Label(det_hdr, text="完整内容 / 阻断原因", style="SectionTitle.TLabel").pack(side="left")
        self._full_val_btn = ttk.Button(
            det_hdr, text="弹出查看完整值…", style="Small.TButton", command=self._open_full_value_dialog
        )
        self._full_val_btn.pack(side="right")

        det_box = ttk.Frame(right, style="Card.TFrame")
        det_box.pack(fill="x")
        det_box.columnconfigure(0, weight=1)
        self.detail_text = tk.Text(det_box, height=6, wrap="word", state="disabled")
        self.detail_text._is_mono_text = True  # type: ignore[attr-defined]
        det_y = ttk.Scrollbar(det_box, orient="vertical", command=self.detail_text.yview)
        self.detail_text.configure(yscrollcommand=det_y.set)
        self.detail_text.grid(row=0, column=0, sticky="nsew")
        det_y.grid(row=0, column=1, sticky="ns")

    def apply_theme(self, palette: dict[str, str]) -> None:
        self.palette = dict(palette)
        self.item_tree.tag_configure("auto", foreground=self.palette["added"])
        self.item_tree.tag_configure("conflict", foreground=self.palette["modified"])
        self.item_tree.tag_configure("resolved", foreground=self.palette["edited"])
        self.item_tree.tag_configure("blocker", foreground=self.palette["danger"])
        self.file_tree.tag_configure("blocker", foreground=self.palette["danger"])
        self.file_tree.tag_configure("conflict", foreground=self.palette["modified"])
        self.file_tree.tag_configure("auto", foreground=self.palette["added"])
        self._unsaved_banner.configure(foreground=self.palette["modified"])
        self._sum_conflict_lbl.configure(foreground=self.palette["modified"])
        self._sum_blocker_lbl.configure(foreground=self.palette["danger"])
        self._sum_auto_lbl.configure(foreground=self.palette["added"])
        style_text_widget(self.detail_text, self.palette, ("TkFixedFont", 11))
        img_bg = self.palette.get("panel_bg", self.palette.get("bg", "#1e1e1e"))
        img_fg = self.palette.get("muted", self.palette.get("fg", "#cccccc"))
        for slot in self._face_slots.values():
            slot["image"].configure(bg=img_bg, fg=img_fg)
        self._job_comp_img_lbl.configure(bg=img_bg, fg=img_fg)
        pf_w = self._preflight_report_widgets
        if pf_w:
            det_txt = pf_w.get("detail_text")
            if det_txt is not None:
                try:
                    if det_txt.winfo_exists():
                        style_text_widget(det_txt, self.palette, ("TkFixedFont", 11))
                except tk.TclError:
                    pass
            out_txt = pf_w.get("output_text")
            if out_txt is not None:
                try:
                    if out_txt.winfo_exists():
                        style_text_widget(out_txt, self.palette, ("TkFixedFont", 11))
                except tk.TclError:
                    pass
            pv_det = pf_w.get("preview_detail_text")
            if pv_det is not None:
                try:
                    if pv_det.winfo_exists():
                        style_text_widget(pv_det, self.palette, ("TkFixedFont", 11))
                except tk.TclError:
                    pass
            pv_tree = pf_w.get("preview_file_tree")
            if pv_tree is not None:
                try:
                    if pv_tree.winfo_exists():
                        pv_tree.tag_configure("added", foreground=self.palette.get("added", "#98c379"))
                        pv_tree.tag_configure("modified", foreground=self.palette.get("modified", "#e5c07b"))
                        pv_tree.tag_configure("reverted", foreground=self.palette.get("muted", "#a0a0a0"))
                        pv_tree.tag_configure("dropped", foreground=self.palette.get("danger", "#e06c75"))
                        pv_tree.tag_configure("unchanged", foreground=self.palette.get("muted", "#888888"))
                except tk.TclError:
                    pass
        self._refresh_preflight_banner()

    def _cancel_poll(self) -> None:
        if self._poll_after_id is not None:
            try:
                self.after_cancel(self._poll_after_id)
            except tk.TclError:
                pass
            self._poll_after_id = None

    def _cancel_export_poll(self) -> None:
        if self._export_poll_after_id is not None:
            try:
                self.after_cancel(self._export_poll_after_id)
            except tk.TclError:
                pass
            self._export_poll_after_id = None

    def is_exporting(self) -> bool:
        return self._exporting

    def _invalidate_in_flight(self, *, cancel_export: bool = False) -> None:
        self._analysis_gen += 1
        self._analyzing = False
        self._cancel_poll()
        self._load_gen += 1
        self._loading_plan = False
        self._cancel_load_poll()
        self._close_active_load_dialog()
        self.cancel_preflight()
        self._clear_face_preview_state(clear_cache=True, close_zooms=cancel_export)
        if cancel_export:
            if self._export_cancel_event is not None:
                self._export_cancel_event.set()
                self._export_cancel_event = None
            self._export_gen += 1
            self._exporting = False
            self._cancel_export_poll()
            self._pending_export_notice = None
        self._sync_busy_controls()

    def clear_plan(self) -> None:
        """Invalidate any in-flight analysis/load and clear current plan, choices, undo stack, and reuse report."""
        if self._exporting:
            return
        self._invalidate_in_flight(cancel_export=False)
        self._clear_face_preview_state(clear_cache=True, close_zooms=True)
        self._clear_preflight_state(close_window=True)
        self._plan = None
        self._choices.clear()
        self._choice_undo_stack.clear()
        self._reuse_report = None
        self._reuse_filter_var.set("全部项")
        self._close_reuse_report_win()
        self._selected_file_filter = None
        self._last_export_result = None
        self._pending_export_notice = None
        self._hide_face_preview_panel()
        self._refresh_summary_and_views()

    def on_shown(self) -> None:
        self._is_visible = True
        self.refresh_unsaved_notice()
        self._sync_busy_controls()
        if self._plan is not None and not self._analyzing:
            self._on_item_select()
        if self._pending_export_notice is not None:
            kind, title, body = self._pending_export_notice
            self._pending_export_notice = None
            if kind == "error":
                messagebox.showerror(title, body, parent=self)
            else:
                messagebox.showinfo(title, body, parent=self)

    def on_hidden(self) -> None:
        self._is_visible = False
        self._clear_face_preview_state(clear_cache=False, close_zooms=False)
        # Analysis is read-only and may safely drop stale results when leaving the page;
        # disk-writing export keeps running and polling so state and results are never lost.
        if self._analyzing:
            self._analysis_gen += 1
            self._analyzing = False
            self._cancel_poll()
        if self._loading_plan:
            self.cancel_plan_load()
        if self._preflighting:
            self.cancel_preflight()
        self._sync_busy_controls()

    def destroy(self) -> None:
        self._is_visible = False
        self._invalidate_in_flight(cancel_export=True)
        self._close_reuse_report_win()
        self._close_preflight_candidate_win()
        self._close_preflight_report_win()
        self._clear_face_preview_state(clear_cache=True, close_zooms=True, stop_worker=True)
        super().destroy()

    def set_vanilla_dir(self, vanilla_dir: Path) -> None:
        if self._exporting:
            return
        new_van = Path(vanilla_dir)
        if new_van != self._vanilla_dir:
            self._vanilla_dir = new_van
            self.clear_plan()
            self._refresh_source_labels()

    def set_active_mod_dir(self, active_mod_dir: Path | None) -> None:
        if self._exporting:
            return
        self._active_mod_dir = Path(active_mod_dir) if active_mod_dir is not None else None
        if not self._mod_a_user_overridden:
            new_a = mp.resolve_mod_data_root(self._active_mod_dir) if self._active_mod_dir is not None else None
            if new_a != self._mod_a_dir:
                self._mod_a_dir = new_a
                self.clear_plan()
        self._refresh_source_labels()
        self.refresh_unsaved_notice()

    def set_romfs_dir(self, romfs_dir: Path | None) -> None:
        new_romfs = Path(romfs_dir) if romfs_dir is not None else None
        if self._exporting:
            self._has_pending_romfs_dir = True
            self._pending_romfs_dir = new_romfs
            return
        self._has_pending_romfs_dir = False
        self._pending_romfs_dir = None
        if new_romfs != self._romfs_dir:
            self._romfs_dir = new_romfs
            self.clear_plan()
            self._refresh_source_labels()

    def _apply_pending_romfs_dir_if_any(self) -> None:
        if not self._has_pending_romfs_dir or self._exporting:
            return
        pending = self._pending_romfs_dir
        self._has_pending_romfs_dir = False
        self._pending_romfs_dir = None
        if pending != self._romfs_dir:
            self._romfs_dir = pending
            self.clear_plan()
            self._refresh_source_labels()

    def set_mod_a(self, path: Path | None, *, user_selected: bool = True) -> None:
        if self._exporting:
            return
        self._mod_a_user_overridden = user_selected
        self._mod_a_dir = Path(path) if path is not None else None
        self.clear_plan()
        self._refresh_source_labels()
        self.refresh_unsaved_notice()

    def set_mod_b(self, path: Path | None) -> None:
        if self._exporting:
            return
        self._mod_b_dir = Path(path) if path is not None else None
        self.clear_plan()
        self._refresh_source_labels()
        self.refresh_unsaved_notice()

    def _refresh_source_labels(self) -> None:
        van_txt = f"原版基线：{_short_dir(self._vanilla_dir, 36)}"
        if self._romfs_dir is not None:
            van_txt += f"  |  只读 RomFS：{_short_dir(self._romfs_dir, 32)}"
        self._van_lbl.configure(text=van_txt)
        self._mod_a_lbl.configure(text=_short_dir(self._mod_a_dir, 64))
        self._mod_b_lbl.configure(text=_short_dir(self._mod_b_dir, 64))
        self._sync_busy_controls()

    def refresh_unsaved_notice(self) -> None:
        parts = self._get_unsaved_parts()
        if parts:
            compact = "；".join(p.lstrip("• ").strip() for p in parts[:3])
            if len(parts) > 3:
                compact += f" 等 {len(parts)} 项"
            self._unsaved_banner.configure(
                text=f"提醒：当前工作台存在未保存修改（{compact}）。「Mod 合并」仅读取磁盘上已保存的内容，不会自动应用或保存这些修改。"
            )
            if not self._unsaved_banner.winfo_manager():
                self._unsaved_banner.pack(anchor="w", pady=(4, 0))
        else:
            if self._unsaved_banner.winfo_manager():
                self._unsaved_banner.pack_forget()

    def _fill_a_with_active_mod(self) -> None:
        if self._is_busy():
            return
        if self._active_mod_dir is None:
            messagebox.showinfo("提示", "当前工作台尚未加载 Mod，请点击「选择 Mod A…」手动选择。", parent=self)
            return
        self.set_mod_a(mp.resolve_mod_data_root(self._active_mod_dir), user_selected=False)

    def _pick_mod_a(self) -> None:
        if self._is_busy():
            return
        picked = filedialog.askdirectory(
            title="选择 Mod A 目录（普通 RomFS Mod，不切换工作台当前 Mod）",
            initialdir=str(self._mod_a_dir.parent if self._mod_a_dir else HERE),
            parent=self,
        )
        if picked:
            self.set_mod_a(Path(picked), user_selected=True)

    def _pick_mod_b(self) -> None:
        if self._is_busy():
            return
        picked = filedialog.askdirectory(
            title="选择 Mod B 目录（普通 RomFS Mod）",
            initialdir=str(self._mod_b_dir.parent if self._mod_b_dir else HERE),
            parent=self,
        )
        if picked:
            self.set_mod_b(Path(picked))

    def _is_busy(self) -> bool:
        return self._analyzing or self._loading_plan or self._exporting or self._preflighting

    def _selected_conflict_ids(self) -> list[str]:
        cids: list[str] = []
        for iid in self.item_tree.selection():
            item = self._item_by_iid.get(iid)
            if item is not None and item.kind == "conflict" and item.conflict_id is not None:
                cids.append(item.conflict_id)
        return cids

    def _sync_busy_controls(self) -> None:
        busy = self._is_busy()
        state_norm = "disabled" if busy else "normal"
        self._pick_a_btn.configure(state=state_norm)
        self._pick_b_btn.configure(state=state_norm)
        self._use_cur_a_btn.configure(
            state="disabled" if (busy or self._active_mod_dir is None) else "normal"
        )
        self._analyze_btn.configure(
            state="disabled" if (busy or self._mod_a_dir is None or self._mod_b_dir is None) else "normal",
            text="分析中…" if self._analyzing else "分析",
        )
        self._save_plan_btn.configure(
            state="disabled" if (busy or self._plan is None) else "normal"
        )
        self._load_plan_btn.configure(
            state="disabled" if (busy or self._mod_a_dir is None or self._mod_b_dir is None) else "normal",
            text="加载中…" if self._loading_plan else "加载方案…",
        )
        self._report_btn.configure(
            state="normal" if (not busy and self._reuse_report is not None) else "disabled"
        )
        self._reuse_filter_combo.configure(
            state="readonly" if (not busy and self._reuse_report is not None) else "disabled"
        )
        if self._preflighting:
            self._preflight_btn.configure(state="normal", text="取消预检")
        else:
            self._preflight_btn.configure(
                state="normal" if (not busy and self._plan is not None) else "disabled",
                text="预检",
            )
        self._preflight_report_btn.configure(
            state="normal" if (self._preflight_report is not None and not self._preflighting) else "disabled"
        )
        has_fresh_report = (not busy) and self._is_preflight_report_fresh()
        has_fresh_preview = (
            has_fresh_report
            and self._preflight_report is not None
            and self._preflight_report.final_diff_preview is not None
        )
        self._preflight_preview_btn.configure(state="normal" if has_fresh_preview else "disabled")
        pf_w = self._preflight_report_widgets
        if pf_w:
            re_btn = pf_w.get("rerun_btn")
            if re_btn is not None:
                try:
                    if re_btn.winfo_exists():
                        re_btn.configure(
                            state="normal" if (self._preflighting or (not busy and self._plan is not None)) else "disabled",
                            text="取消预检" if self._preflighting else "重新预检",
                        )
                except tk.TclError:
                    pass
            for rep_btn_key in ("locate_btn", "copy_all_btn", "copy_filtered_btn", "copy_selected_btn"):
                r_btn = pf_w.get(rep_btn_key)
                if r_btn is not None:
                    try:
                        if r_btn.winfo_exists():
                            r_btn.configure(state="normal" if has_fresh_report else "disabled")
                    except tk.TclError:
                        pass
            for pv_btn_key in ("preview_locate_file_btn", "preview_locate_conflict_btn", "preview_copy_detail_btn", "preview_copy_all_btn"):
                pv_btn = pf_w.get(pv_btn_key)
                if pv_btn is not None:
                    try:
                        if pv_btn.winfo_exists():
                            pv_btn.configure(state="normal" if has_fresh_preview else "disabled")
                    except tk.TclError:
                        pass

        sel_cids = self._selected_conflict_ids() if (not busy and self._plan is not None) else []
        dec_state = "normal" if sel_cids else "disabled"
        has_chosen = any(cid in self._choices for cid in sel_cids)
        self._btn_choose_a.configure(state=dec_state)
        self._btn_choose_b.configure(state=dec_state)
        self._btn_choose_base.configure(state=dec_state)
        self._btn_clear_choice.configure(state="normal" if (not busy and has_chosen) else "disabled")
        self._btn_undo_choice.configure(
            state="normal" if (not busy and self._plan is not None and bool(self._choice_undo_stack)) else "disabled"
        )

        can_exp = (not busy) and self._plan is not None and self._plan.can_export(self._choices)
        self._export_btn.configure(
            state="normal" if can_exp else "disabled",
            text="导出中…" if self._exporting else "导出合并 RomFS…",
        )

    def apply_choice_to_selection(self, choice: str) -> int:
        """Apply `choice` (`A` / `B` / `BASE`) strictly to currently selected resolvable conflicts."""
        if self._is_busy() or self._plan is None or not mmpf.is_valid_choice(choice):
            return 0
        cids = self._selected_conflict_ids()
        if not cids:
            return 0
        self._choice_undo_stack.append(dict(self._choices))
        for cid in cids:
            self._choices[cid] = choice
        self._mark_preflight_stale()
        self._refresh_summary_and_views()
        if choice == mm.CHOICE_BASE:
            sel_items = [self._plan.conflicts[cid] for cid in cids if cid in self._plan.conflicts]
            if sel_items and all(
                it.table == mm.RESOURCE_TABLE_NAME and it.base_absent for it in sel_items
            ):
                lbl = "不保留新增"
            else:
                lbl = "恢复原版"
        else:
            lbl = {"A": "采用 A", "B": "采用 B"}[choice]
        unres = self._plan.unresolved_count(self._choices)
        self._set_status(f"已对 {len(cids)} 项选中冲突执行「{lbl}」，剩余待解决冲突 {unres} 项")
        return len(cids)

    def clear_choice_on_selection(self) -> int:
        """Clear saved choices strictly on currently selected resolvable conflicts."""
        if self._is_busy() or self._plan is None:
            return 0
        cids = [cid for cid in self._selected_conflict_ids() if cid in self._choices]
        if not cids:
            return 0
        self._choice_undo_stack.append(dict(self._choices))
        for cid in cids:
            self._choices.pop(cid, None)
        self._mark_preflight_stale()
        self._refresh_summary_and_views()
        unres = self._plan.unresolved_count(self._choices)
        self._set_status(f"已撤销 {len(cids)} 项选中冲突的选择，剩余待解决冲突 {unres} 项")
        return len(cids)

    def undo_last_choice(self) -> bool:
        """Undo the most recent conflict choice or batch operation."""
        if self._is_busy() or self._plan is None or not self._choice_undo_stack:
            return False
        prev = self._choice_undo_stack.pop()
        self._choices = {
            cid: ch
            for cid, ch in prev.items()
            if cid in self._plan.conflicts and mmpf.is_valid_choice(ch)
        }
        self._mark_preflight_stale()
        self._refresh_summary_and_views()
        unres = self._plan.unresolved_count(self._choices)
        self._set_status(f"已撤销上一步选择操作，剩余待解决冲突 {unres} 项")
        return True

    def export_merged_romfs(self, target_dir: Path | None = None, *, run_async: bool = True) -> bool:
        """Validate, confirm once, and export merged RomFS to an independent empty directory."""
        if self._is_busy() or self._plan is None:
            return False
        plan = self._plan
        if not plan.can_export(self._choices):
            if plan.blocker_count > 0:
                messagebox.showerror(
                    "存在阻断项",
                    f"当前存在 {plan.blocker_count} 个阻断项，首版不支持强制忽略，无法导出。",
                    parent=self,
                )
            else:
                unres = plan.unresolved_count(self._choices)
                messagebox.showinfo(
                    "尚有未解决冲突",
                    f"全部文件尚有 {unres} 项冲突未选择（含筛选隐藏项），请全部解决后再导出。",
                    parent=self,
                )
            return False

        if target_dir is None:
            picked = filedialog.askdirectory(
                title="选择空的合并输出目录（将在其下生成一层 romfs/；若选 romfs 则直接写入）",
                initialdir=str(HERE),
                parent=self,
            )
            if not picked:
                return False
            selected_dir = Path(picked)
        else:
            selected_dir = Path(target_dir)

        try:
            raw_dir, out_romfs, deliver_in_place = mm.validate_merge_export_target(
                plan,
                selected_dir,
                romfs_root=self._romfs_dir,
            )
        except Exception as exc:
            messagebox.showerror("导出目录无效", str(exc), parent=self)
            return False

        eff_items_confirm, _eff_f_confirm, _eff_r_confirm = mm.build_effective_items_for_choices(plan, self._choices)
        eff_auto_confirm = sum(1 for it in eff_items_confirm if it.kind == "auto")
        confirm_lines = [
            "即将导出合并后的普通 RomFS Mod：",
            f"• 原版基线：{plan.vanilla_gamedata}",
            f"• Mod A：{plan.mod_a_root}",
            f"• Mod B：{plan.mod_b_root}",
            f"• 输出位置：{out_romfs}",
            f"• 涉及文件：{plan.total_files_count} 个（自动合并 {eff_auto_confirm} 项，已解决冲突 {plan.conflict_count} 项）",
            "",
            "提示：不会修改原版、源 Mod A/B 或当前工作台编辑会话；仅输出相对原版有变化的文件。",
            "请确认 A 与 B 均基于当前选定的原版基线。确认开始导出吗？",
        ]
        if not messagebox.askokcancel("导出合并 RomFS", "\n".join(confirm_lines), parent=self):
            return False

        choices_snap = dict(self._choices)
        romfs_arg = self._romfs_dir

        if not run_async:
            try:
                res = mm.export_merge(plan, choices_snap, selected_dir, romfs_root=romfs_arg)
            except Exception as exc:
                self._set_status(f"导出合并 RomFS 失败：{exc}")
                messagebox.showerror("导出合并 RomFS 失败", str(exc), parent=self)
                return False
            self._record_export_target_dirs(raw_dir, out_romfs, deliver_in_place)
            self._handle_export_success(res)
            return True

        self._export_gen += 1
        gen = self._export_gen
        self._pending_export_dirs[gen] = (raw_dir, out_romfs, deliver_in_place)
        cancel_ev = threading.Event()
        self._export_cancel_event = cancel_ev
        self._exporting = True
        self._last_export_result = None
        self._pending_export_notice = None
        self._sync_busy_controls()
        self._set_status("正在后台构建、校验并回读核对合并 RomFS…")

        def worker() -> None:
            try:
                res = mm.export_merge(
                    plan,
                    choices_snap,
                    selected_dir,
                    romfs_root=romfs_arg,
                    cancel_event=cancel_ev,
                )
                self._export_queue.put((gen, res, None))
            except Exception as exc:
                self._export_queue.put((gen, None, exc))

        threading.Thread(target=worker, daemon=True).start()
        self._cancel_export_poll()
        self._export_poll_after_id = self.after(40, self._poll_export_worker)
        return True

    def _poll_export_worker(self) -> None:
        self._export_poll_after_id = None
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return

        drained: list[tuple[int, dict[str, Any] | None, Exception | None]] = []
        while True:
            try:
                drained.append(self._export_queue.get_nowait())
            except queue.Empty:
                break

        matched: tuple[int, dict[str, Any] | None, Exception | None] | None = None
        for entry in drained:
            if entry[0] == self._export_gen:
                matched = entry

        if matched is None:
            if self._exporting:
                self._export_poll_after_id = self.after(40, self._poll_export_worker)
            return

        _gen, res, err = matched
        exp_dirs = self._pending_export_dirs.pop(_gen, None)
        self._exporting = False
        self._export_cancel_event = None
        self._sync_busy_controls()

        if err is not None:
            if isinstance(err, mm.MergeCancelledError):
                self._set_status(str(err))
                self._apply_pending_romfs_dir_if_any()
                return
            self._set_status(f"导出合并 RomFS 失败：{err}")
            if self._is_visible:
                messagebox.showerror("导出合并 RomFS 失败", str(err), parent=self)
            else:
                self._pending_export_notice = ("error", "导出合并 RomFS 失败", str(err))
            self._apply_pending_romfs_dir_if_any()
            return

        assert res is not None
        if exp_dirs is not None:
            self._record_export_target_dirs(*exp_dirs)
        self._handle_export_success(res)
        self._apply_pending_romfs_dir_if_any()

    def _record_exported_target_dir(self, path: Path | None) -> None:
        if path is None:
            return
        p = Path(path)
        if p not in self._exported_target_dirs:
            self._exported_target_dirs.append(p)

    def _record_export_target_dirs(
        self,
        raw_dir: Path,
        out_romfs: Path,
        deliver_in_place: bool,
    ) -> None:
        """Record exported RomFS target(s) using `resolve_export_romfs_target` semantics."""
        self._record_exported_target_dir(out_romfs)
        if not deliver_in_place:
            self._record_exported_target_dir(raw_dir)

    def _handle_export_success(self, res: dict[str, Any]) -> None:
        self._last_export_result = res
        target_p = res.get("target")
        if target_p is not None:
            self._record_exported_target_dir(Path(target_p))
        self._refresh_notice_bar()
        n_written = int(res.get("written_count", 0))
        reverted = res.get("reverted_paths") or []
        val_sum = str(res.get("validation_summary", "校验通过"))
        target = res.get("target")
        self._set_status(f"导出合并 RomFS 完成：{target}（写入 {n_written} 个文件）")
        lines = [
            f"输出位置：{target}",
            f"写入文件数：{n_written} 个",
            f"校验结果：{val_sum}",
        ]
        if reverted:
            lines.append(f"恢复为原版未输出：{len(reverted)} 个（{', '.join(reverted[:5])}）")
        slot_remaps = res.get("person_slot_remaps") or {}
        if slot_remaps:
            rm_desc = "、".join(
                f"{pid} ({rm['from']} → {rm['to']})"
                for pid, rm in sorted(slot_remaps.items())[:5]
            )
            if len(slot_remaps) > 5:
                rm_desc += f" 等共 {len(slot_remaps)} 项"
            lines.append(f"角色通行编号重排：{rm_desc}")
        warns = res.get("warnings") or []
        if warns:
            lines.append(f"\n注意事项（共 {len(warns)} 条）：")
            lines.extend(f"• {w}" for w in warns[:6])
            if len(warns) > 6:
                lines.append(f"…其余 {len(warns) - 6} 条警告已省略，可在合并页点击「查看全部警告」查看完整明细。")
        body = "\n".join(lines)
        if self._is_visible:
            messagebox.showinfo("导出合并 RomFS 完成", body, parent=self)
        else:
            self._pending_export_notice = ("info", "导出合并 RomFS 完成", body)

    def start_analysis(self) -> bool:
        """Start background read-only analysis of Mod A and Mod B against vanilla."""
        if self._is_busy():
            return False
        if self._mod_a_dir is None or self._mod_b_dir is None:
            messagebox.showinfo("提示", "请先分别选择 Mod A 和 Mod B 目录。", parent=self)
            return False

        self.refresh_unsaved_notice()
        self._analysis_gen += 1
        gen = self._analysis_gen
        self._clear_face_preview_state(clear_cache=True, close_zooms=True)
        self._clear_preflight_state(close_window=True)
        self._hide_face_preview_panel()
        self._analyzing = True
        self._plan = None
        self._choices.clear()
        self._choice_undo_stack.clear()
        self._reuse_report = None
        self._reuse_filter_var.set("全部项")
        self._close_reuse_report_win()
        self._selected_file_filter = None
        self._last_export_result = None
        self._pending_export_notice = None
        self._refresh_summary_and_views()
        self._sync_busy_controls()
        self._set_status("正在后台分析两个 Mod 与原版基线的差异与冲突…")

        van_arg = self._vanilla_dir
        a_arg = self._mod_a_dir
        b_arg = self._mod_b_dir
        romfs_arg = self._romfs_dir

        def worker() -> None:
            try:
                plan = mm.analyze_merge(van_arg, a_arg, b_arg, romfs_root=romfs_arg)
                self._worker_queue.put((gen, plan, None))
            except Exception as exc:
                self._worker_queue.put((gen, None, exc))

        threading.Thread(target=worker, daemon=True).start()
        self._cancel_poll()
        self._poll_after_id = self.after(40, self._poll_analysis_worker)
        return True

    def _poll_analysis_worker(self) -> None:
        self._poll_after_id = None
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return

        drained: list[tuple[int, mm.MergePlan | None, Exception | None]] = []
        while True:
            try:
                drained.append(self._worker_queue.get_nowait())
            except queue.Empty:
                break

        matched: tuple[int, mm.MergePlan | None, Exception | None] | None = None
        for entry in drained:
            if entry[0] == self._analysis_gen:
                matched = entry

        if matched is None:
            if self._analyzing:
                self._poll_after_id = self.after(40, self._poll_analysis_worker)
            return

        _gen, plan, err = matched
        self._analyzing = False
        self._sync_busy_controls()

        if err is not None:
            self._plan = None
            self._choices.clear()
            self._refresh_summary_and_views()
            self._set_status(f"Mod 合并分析失败：{err}")
            messagebox.showerror("分析失败", str(err), parent=self)
            return

        self._plan = plan
        self._choices.clear()
        self._choice_undo_stack.clear()
        self._clear_preflight_state(close_window=True)
        self._reuse_report = None
        self._reuse_filter_var.set("全部项")
        self._close_reuse_report_win()
        self._selected_file_filter = None
        self._refresh_summary_and_views()
        assert plan is not None
        self._set_status(
            f"Mod 合并分析完成：涉及 {plan.total_files_count} 个文件，"
            f"自动合并 {plan.auto_count} 项，待解决冲突 {plan.conflict_count} 项，阻断 {plan.blocker_count} 项"
        )

    def _effective_item_result_and_status(self, item: mm.MergeItem) -> tuple[str, str, str]:
        """Return `(result_text, status_text, tag)` reflecting current choices."""
        if item.kind == "auto":
            return mm.format_value_short(item.auto_result), item.status_label, "auto"
        if item.kind == "blocker":
            return "阻断导出", item.status_label, "blocker"
        cid = item.conflict_id
        choice = self._choices.get(cid) if cid is not None else None
        if isinstance(item.dispos_meta, dict):
            res_s, st_s, tg_s = mmd.effective_dispos_result_and_status(
                item.dispos_meta,
                choice,
                a_val=item.a_val,
                b_val=item.b_val,
                base_val=item.base_val,
            )
            if not mmpf.is_valid_choice(choice) and self._reuse_report is not None and cid is not None:
                rep_entry = self._reuse_report.get_entry(cid)
                if rep_entry is not None and rep_entry.status == mmp.REUSE_CHANGED and rep_entry.historical_choice:
                    return f"（待确认 · 曾选 {rep_entry.historical_choice}）", "内容变化/待确认", "conflict"
                if rep_entry is not None and rep_entry.status == mmp.REUSE_ADDED:
                    return "（新增 · 待选择）", "新增冲突", "conflict"
            return res_s, st_s, tg_s
        if isinstance(item.struct_meta, dict):
            res_s, st_s, tg_s = mmbs.effective_struct_result_and_status(
                item.struct_meta,
                choice,
                a_val=item.a_val,
                b_val=item.b_val,
                base_val=item.base_val,
            )
            if not mmpf.is_valid_choice(choice) and self._reuse_report is not None and cid is not None:
                rep_entry = self._reuse_report.get_entry(cid)
                if rep_entry is not None and rep_entry.status == mmp.REUSE_CHANGED and rep_entry.historical_choice:
                    return f"（待确认 · 曾选 {rep_entry.historical_choice}）", "内容变化/待确认", "conflict"
                if rep_entry is not None and rep_entry.status == mmp.REUSE_ADDED:
                    return "（新增 · 待选择）", "新增冲突", "conflict"
            return res_s, st_s, tg_s
        if item.table == mm.RESOURCE_TABLE_NAME:
            if choice == mm.CHOICE_A:
                return f"采用 A · {mm.format_value_short(item.a_val)}", "已选 A", "resolved"
            if choice == mm.CHOICE_B:
                return f"采用 B · {mm.format_value_short(item.b_val)}", "已选 B", "resolved"
            if choice == mm.CHOICE_BASE:
                if item.base_absent:
                    return mm.RESOURCE_DROP_ADDED_DISPLAY, "已放弃新增", "resolved"
                return mm.RESOURCE_REVERT_BASE_DISPLAY, "已恢复原版", "resolved"
        if choice == mm.CHOICE_A:
            return mm.format_value_short(item.a_val), "已选 A", "resolved"
        if choice == mm.CHOICE_B:
            return mm.format_value_short(item.b_val), "已选 B", "resolved"
        if choice == mm.CHOICE_BASE:
            if item.table == "MSBT" and item.base_absent:
                return mmm.MSBT_DROP_ADDED_DISPLAY, "已恢复原版", "resolved"
            if item.table == "地形" and item.base_absent:
                return mmt.TERRAIN_DROP_ADDED_DISPLAY, "已恢复原版", "resolved"
            if item.table == "头像" and item.base_absent:
                return mmf.FACE_DROP_ADDED_DISPLAY, "已恢复原版", "resolved"
            if item.table == "图标" and item.base_absent:
                return mmi.ICON_DROP_ADDED_DISPLAY, "已恢复原版", "resolved"
            return mm.format_value_short(item.base_val), "已恢复原版", "resolved"
        if self._reuse_report is not None and cid is not None:
            rep_entry = self._reuse_report.get_entry(cid)
            if rep_entry is not None and rep_entry.status == mmp.REUSE_CHANGED and rep_entry.historical_choice:
                return f"（待确认 · 曾选 {rep_entry.historical_choice}）", "内容变化/待确认", "conflict"
            if rep_entry is not None and rep_entry.status == mmp.REUSE_ADDED:
                return "（新增 · 待选择）", "新增冲突", "conflict"
        return "（待选择）", "待解决冲突", "conflict"

    def _refresh_notice_bar(self) -> None:
        plan = self._plan
        if plan is None:
            if self._notice_bar.winfo_manager():
                self._notice_bar.pack_forget()
            return

        base_parts = list(plan.baseline_notices)
        plan_warns = list(plan.warnings)
        plan_details = list(getattr(plan, "warning_details", []) or [])
        has_exported = self._last_export_result is not None
        last_res = self._last_export_result or {}
        exp_warns = list(last_res.get("warnings") or [])
        exp_details = list(last_res.get("warning_details") or [])

        banner_parts: list[str] = []
        if base_parts:
            banner_parts.append("基线提示：" + " ".join(base_parts))

        eff_remaps = mm.compute_effective_person_slot_remaps(plan, self._choices)
        if eff_remaps:
            rm_desc = "、".join(
                f"{pid} ({rm['from']} → {rm['to']})"
                for pid, rm in sorted(eff_remaps.items())[:5]
            )
            if len(eff_remaps) > 5:
                rm_desc += f" 等共 {len(eff_remaps)} 项"
            banner_parts.append(f"当前选择角色通行编号重排预览：{rm_desc}")

        max_preview = 3
        if has_exported:
            if exp_warns:
                preview_items = [mm.format_value_short(w, 120) for w in exp_warns[:max_preview]]
                cnt_desc = f"共 {len(exp_warns)} 项"
                if len(exp_details) > len(exp_warns):
                    cnt_desc += f" / {len(exp_details)} 处明细"
                if plan_warns:
                    cnt_desc += f"；分析阶段 {len(plan_warns)} 项"
                warn_line = f"最近导出警告（{cnt_desc}）：" + "；".join(preview_items)
                if len(exp_warns) > max_preview:
                    warn_line += f"；…其余 {len(exp_warns) - max_preview} 项请点击「查看全部警告」"
                banner_parts.append(warn_line)
                self._btn_view_warnings.configure(text=f"查看全部警告 ({len(exp_warns)})")
                if not self._btn_view_warnings.winfo_manager():
                    self._btn_view_warnings.pack(side="right", padx=(8, 0), anchor="n")
            elif plan_warns:
                banner_parts.append(f"最近导出 0 项警告（分析阶段提示 {len(plan_warns)} 项，可点击右侧查看）")
                self._btn_view_warnings.configure(text=f"查看全部警告 ({len(plan_warns)})")
                if not self._btn_view_warnings.winfo_manager():
                    self._btn_view_warnings.pack(side="right", padx=(8, 0), anchor="n")
            elif self._btn_view_warnings.winfo_manager():
                self._btn_view_warnings.pack_forget()
        elif plan_warns:
            preview_items = [mm.format_value_short(w, 120) for w in plan_warns[:max_preview]]
            cnt_desc = f"共 {len(plan_warns)} 项"
            if len(plan_details) > len(plan_warns):
                cnt_desc += f" / {len(plan_details)} 处明细"
            warn_line = f"分析警告（{cnt_desc}）：" + "；".join(preview_items)
            if len(plan_warns) > max_preview:
                warn_line += f"；…其余 {len(plan_warns) - max_preview} 项请点击「查看全部警告」"
            banner_parts.append(warn_line)
            self._btn_view_warnings.configure(text=f"查看全部警告 ({len(plan_warns)})")
            if not self._btn_view_warnings.winfo_manager():
                self._btn_view_warnings.pack(side="right", padx=(8, 0), anchor="n")
        elif self._btn_view_warnings.winfo_manager():
            self._btn_view_warnings.pack_forget()

        if banner_parts:
            self._baseline_notice_lbl.configure(text="\n".join(banner_parts))
            if not self._notice_bar.winfo_manager():
                self._notice_bar.pack(fill="x", anchor="w", pady=(3, 0))
        elif self._notice_bar.winfo_manager():
            self._notice_bar.pack_forget()

    def _refresh_summary_and_views(self) -> None:
        plan = self._plan
        if plan is None:
            self._effective_items = []
            self._effective_file_items = {}
            self._effective_person_remaps = {}
            self._sum_files_lbl.configure(text="涉及文件：0")
            self._sum_auto_lbl.configure(text="自动合并项：0")
            self._sum_conflict_lbl.configure(text="待解决冲突：0")
            self._sum_blocker_lbl.configure(text="阻断项：0")
        else:
            eff_items, eff_file_items, eff_remaps = mm.build_effective_items_for_choices(plan, self._choices)
            self._effective_items = eff_items
            self._effective_file_items = eff_file_items
            self._effective_person_remaps = eff_remaps
            eff_auto = sum(1 for it in eff_items if it.kind == "auto")
            unresolved = plan.unresolved_count(self._choices)
            self._sum_files_lbl.configure(text=f"涉及文件：{plan.total_files_count}")
            self._sum_auto_lbl.configure(text=f"自动合并项：{eff_auto}")
            self._sum_conflict_lbl.configure(
                text=f"待解决冲突：{unresolved} / {plan.conflict_count}"
            )
            self._sum_blocker_lbl.configure(text=f"阻断项：{plan.blocker_count}")

        self._refresh_notice_bar()
        self._refresh_reuse_banner_and_dialog()
        self._refresh_file_tree()
        self._refresh_item_tree()
        self._sync_busy_controls()

    def _refresh_file_tree(self) -> None:
        self.file_tree.delete(*self.file_tree.get_children())
        plan = self._plan
        if plan is None:
            return

        total_unres = plan.unresolved_count(self._choices)
        total_auto = sum(1 for it in self._effective_items if it.kind == "auto")
        all_sum = f"冲突 {total_unres} · 阻断 {plan.blocker_count} · 自动 {total_auto}"
        self.file_tree.insert("", "end", iid=self.ALL_FILES_IID, text="（全部文件）", values=(all_sum,))

        for rel, fp in plan.files.items():
            fp_items = self._effective_file_items.get(rel, fp.items)
            unres = sum(
                1
                for it in fp_items
                if it.kind == "conflict"
                and it.conflict_id is not None
                and not mmpf.is_valid_choice(self._choices.get(it.conflict_id))
            )
            fp_auto = sum(1 for it in fp_items if it.kind == "auto")
            parts: list[str] = []
            if fp.category == "icon":
                parts.append(mmi.icon_pack_label(rel))
            elif fp.category == "face":
                parts.append("头像")
            elif fp.category == "resource":
                parts.append(mm.RESOURCE_TABLE_NAME)
            if fp.blocker_count:
                parts.append(f"阻断 {fp.blocker_count}")
            if fp.conflict_count:
                parts.append(f"冲突 {unres}/{fp.conflict_count}")
            if fp_auto:
                parts.append(f"自动 {fp_auto}")
            tag = "blocker" if fp.blocker_count else ("conflict" if unres else "auto")
            self.file_tree.insert("", "end", iid=rel, text=rel, values=(" · ".join(parts) or "无改动",), tags=(tag,))

        target_iid = self._selected_file_filter or self.ALL_FILES_IID
        if self.file_tree.exists(target_iid):
            self.file_tree.selection_set(target_iid)

    def _on_file_select(self, _event=None) -> None:
        sel = self.file_tree.selection()
        if not sel:
            return
        iid = sel[0]
        self._selected_file_filter = None if iid == self.ALL_FILES_IID else iid
        self._refresh_item_tree()

    def _refresh_item_tree(self) -> None:
        prev_sel = set(self.item_tree.selection())
        self.item_tree.delete(*self.item_tree.get_children())
        self._item_by_iid.clear()
        plan = self._plan
        if plan is None:
            self._filter_count_lbl.configure(text="显示 0 / 0 项")
            self._set_detail_text("请选择 Mod A 和 Mod B 后点击「分析」。")
            return

        only_conflicts = self._only_conflicts_var.get()
        kw = self._keyword_var.get().strip().lower()
        file_filter = self._selected_file_filter
        reuse_mode = self._reuse_filter_mode()
        reuse_allowed_cids: set[str] | None = None
        if reuse_mode != "all" and self._reuse_report is not None:
            reuse_allowed_cids = {
                e.conflict_id
                for e in self._reuse_report.filter_current_entries(reuse_mode, self._choices)
            }

        shown = 0
        reselect: list[str] = []
        eff_items = self._effective_items
        for idx, item in enumerate(eff_items):
            if file_filter is not None and item.rel_path != file_filter:
                continue
            if only_conflicts and item.kind != "conflict":
                continue
            if reuse_allowed_cids is not None:
                if item.kind != "conflict" or item.conflict_id not in reuse_allowed_cids:
                    continue
            res_txt, status_txt, tag = self._effective_item_result_and_status(item)
            if kw:
                extra_terms: list[str] = []
                if isinstance(item.dispos_meta, dict):
                    extra_terms.extend(mmd.dispos_search_terms(item.dispos_meta))
                if isinstance(item.struct_meta, dict):
                    extra_terms.append(str(item.struct_meta.get("conflict_type_label") or ""))
                    extra_terms.append(str(item.struct_meta.get("raw_key") or ""))
                    for df in item.struct_meta.get("diff_fields") or ():
                        extra_terms.append(str(df.get("field") or ""))
                        extra_terms.append(str(df.get("field_display") or ""))
                if isinstance(item.icon_meta, dict):
                    extra_terms.extend(
                        mmi.icon_search_terms(
                            item.rel_path,
                            str(item.icon_meta.get("texture_name") or item.row_key),
                            list(item.icon_meta.get("refs") or ()),
                        )
                    )
                if isinstance(item.resource_meta, dict):
                    extra_terms.extend([mm.RESOURCE_TABLE_NAME, mm.RESOURCE_FIELD_DISPLAY])
                    for dk in ("base_digest", "a_digest", "b_digest"):
                        dg = item.resource_meta.get(dk)
                        if isinstance(dg, mm.FileDigest):
                            extra_terms.append(dg.sha256)
                            extra_terms.append(f"{dg.size} B")
                    if item.base_absent:
                        extra_terms.extend(["无原版", "不保留新增", "放弃新增"])
                    else:
                        extra_terms.append("恢复原版")
                hay = " ".join([
                    item.rel_path,
                    item.table,
                    item.group,
                    item.row_key,
                    item.row_display,
                    item.field,
                    item.field_display,
                    mm.format_value_full(item.base_val),
                    mm.format_value_full(item.a_val),
                    mm.format_value_full(item.b_val),
                    res_txt,
                    status_txt,
                    item.reason,
                    *extra_terms,
                ]).lower()
                if kw not in hay:
                    continue

            iid = item.conflict_id if item.conflict_id is not None else (item.item_id or f"I:{idx}")
            self._item_by_iid[iid] = item
            if isinstance(item.dispos_meta, dict):
                dm = item.dispos_meta
                uk = str(dm.get("unit_kind") or mmd.DISPOS_UNIT_SCALAR)
                mf = tuple(dm.get("member_fields") or ())
                b_short = mmd._format_dispos_unit_from_values_dict(
                    uk, mf, dm.get("base_values"), str(dm.get("base_state") or "present"), compact=True
                )
                a_short = mmd._format_dispos_unit_from_values_dict(
                    uk, mf, dm.get("a_values"), str(dm.get("a_state") or "present"), compact=True
                )
                b__short = mmd._format_dispos_unit_from_values_dict(
                    uk, mf, dm.get("b_values"), str(dm.get("b_state") or "present"), compact=True
                )
            else:
                b_short = mm.format_value_short(item.base_val)
                a_short = mm.format_value_short(item.a_val)
                b__short = mm.format_value_short(item.b_val)
            self.item_tree.insert(
                "",
                "end",
                iid=iid,
                values=(
                    item.rel_path,
                    item.table or "—",
                    item.group or "—",
                    item.row_display or item.row_key or "—",
                    item.field_display or item.field or "—",
                    b_short,
                    a_short,
                    b__short,
                    res_txt,
                    status_txt,
                ),
                tags=(tag,),
            )
            if iid in prev_sel:
                reselect.append(iid)
            shown += 1

        if reselect:
            self.item_tree.selection_set(reselect)
        self._filter_count_lbl.configure(text=f"显示 {shown} / {len(eff_items)} 项")
        self._on_item_select()

    def _set_detail_text(self, content: str) -> None:
        self.detail_text.configure(state="normal")
        self.detail_text.delete("1.0", "end")
        self.detail_text.insert("1.0", content)
        self.detail_text.configure(state="disabled")

    def _on_item_select(self, _event=None) -> None:
        sel = self.item_tree.selection()
        if not sel:
            self._clear_face_preview_state(clear_cache=False, close_zooms=False)
            self._hide_face_preview_panel()
            if self._plan is None:
                self._set_detail_text("请选择 Mod A 和 Mod B 后点击「分析」。")
            elif self._plan.blocker_count:
                blk_lines = [
                    f"当前存在 {self._plan.blocker_count} 个阻断项（不可强制忽略）：",
                    *(f"• [{b.rel_path}] {b.reason}" for b in self._plan.blockers[:8]),
                ]
                self._set_detail_text("\n".join(blk_lines))
            else:
                self._set_detail_text("选中一条记录以查看完整原版 / Mod A / Mod B 内容或阻断详情。")
            self._sync_busy_controls()
            return
        item = self._item_by_iid.get(sel[0])
        if item is not None:
            self._set_detail_text(self._format_item_detail(item))
            self._update_face_preview_for_item(sel[0], item)
        self._sync_busy_controls()
