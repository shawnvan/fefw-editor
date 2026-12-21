"""mod_merge_ui.py - Tkinter UI frame for the Mod Workbench 'Mod 合并' page."""
from __future__ import annotations

from collections import OrderedDict
import io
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
import mod_merge_preview as mmpv
import mod_merge_terrain as mmt
import mod_project as mp
from mod_ui_theme import ScrolledTreeview, style_text_widget

HERE = Path(__file__).resolve().parent


def _short_dir(path: Path | None, max_len: int = 44) -> str:
    if path is None:
        return "未选择"
    txt = str(path)
    if len(txt) <= max_len:
        return txt
    parts = path.parts
    if len(parts) >= 3:
        tail = "/".join(parts[-3:])
        if len(tail) + 2 <= max_len:
            return f"…/{tail}"
    return "…" + txt[-(max_len - 1):]


class ModMergeFrame(ttk.Frame):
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

    # ------------------------------------------------------------------ UI construction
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

    # ------------------------------------------------------------------ Theme & lifecycle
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

    def _cancel_face_preview_poll(self) -> None:
        if self._face_preview_poll_after_id is not None:
            try:
                self.after_cancel(self._face_preview_poll_after_id)
            except tk.TclError:
                pass
            self._face_preview_poll_after_id = None

    def _clear_face_preview_state(
        self,
        *,
        clear_cache: bool = True,
        close_zooms: bool = False,
        stop_worker: bool = False,
    ) -> None:
        self._face_preview_req_seq += 1
        self._face_preview_loading = False
        self._face_preview_item_iid = None
        self._cancel_face_preview_poll()
        with self._face_preview_cond:
            self._face_preview_pending_job = None
            if stop_worker:
                self._face_preview_stop = True
            self._face_preview_cond.notify_all()
        while True:
            try:
                self._face_preview_queue.get_nowait()
            except queue.Empty:
                break
        for k in ("base", "a", "b"):
            self._face_preview_results[k] = None
            self._face_preview_photos[k] = None
        for jk in ("job_base", "job_clr"):
            self._face_preview_results.pop(jk, None)
        self._hide_job_composite_strip()
        if clear_cache:
            self._face_preview_cache.clear()
        if close_zooms:
            for win in list(self._face_zoom_windows):
                try:
                    if win.winfo_exists():
                        win.destroy()
                except tk.TclError:
                    pass
            self._face_zoom_windows.clear()

    def _ensure_face_preview_worker(self) -> None:
        with self._face_preview_cond:
            if self._face_preview_stop:
                return
            if self._face_preview_worker_thread is not None and self._face_preview_worker_thread.is_alive():
                return
            t = threading.Thread(target=self._face_preview_worker_loop, daemon=True)
            self._face_preview_worker_thread = t
            self._face_preview_worker_starts += 1
            t.start()

    def _face_preview_worker_loop(self) -> None:
        while True:
            with self._face_preview_cond:
                while not self._face_preview_stop and self._face_preview_pending_job is None:
                    self._face_preview_cond.wait()
                if self._face_preview_stop:
                    return
                job = self._face_preview_pending_job
                self._face_preview_pending_job = None
            if job is None:
                continue
            gen, req_seq, iid, rel_path, sarc_entry, tex_name, side_jobs = job
            out: dict[str, tuple[tuple[Any, ...] | None, mmf.DecodedFacePreview | None]] = {}
            aborted = False
            for side, job_spec in side_jobs.items():
                if self._face_preview_stop or gen != self._analysis_gen or req_seq != self._face_preview_req_seq:
                    aborted = True
                    break
                if len(job_spec) == 5:
                    ckey, arc_p, slbl, exp_sha, j_tex_name = job_spec
                else:
                    ckey, arc_p, slbl, exp_sha = job_spec
                    j_tex_name = tex_name
                res = mmf.decode_face_texture_from_disk(
                    arc_p,
                    sarc_entry,
                    j_tex_name,
                    rel_path=rel_path,
                    side_label=slbl,
                    expected_file_sha256=exp_sha or None,
                )
                out[side] = (ckey, res)
            if not aborted and not self._face_preview_stop and gen == self._analysis_gen and req_seq == self._face_preview_req_seq:
                self._face_preview_queue.put((gen, req_seq, iid, out))

    def is_face_preview_loading(self) -> bool:
        return self._face_preview_loading

    def _cancel_poll(self) -> None:
        if self._poll_after_id is not None:
            try:
                self.after_cancel(self._poll_after_id)
            except tk.TclError:
                pass
            self._poll_after_id = None

    def _cancel_load_poll(self) -> None:
        if self._load_poll_after_id is not None:
            try:
                self.after_cancel(self._load_poll_after_id)
            except tk.TclError:
                pass
            self._load_poll_after_id = None

    def _cancel_export_poll(self) -> None:
        if self._export_poll_after_id is not None:
            try:
                self.after_cancel(self._export_poll_after_id)
            except tk.TclError:
                pass
            self._export_poll_after_id = None

    def _cancel_preflight_poll(self) -> None:
        if self._preflight_poll_after_id is not None:
            try:
                self.after_cancel(self._preflight_poll_after_id)
            except tk.TclError:
                pass
            self._preflight_poll_after_id = None

    def is_exporting(self) -> bool:
        return self._exporting

    def is_loading_plan(self) -> bool:
        return self._loading_plan

    def is_preflighting(self) -> bool:
        return self._preflighting

    def _close_reuse_report_win(self) -> None:
        win = self._reuse_report_win
        self._reuse_report_win = None
        self._reuse_report_widgets = {}
        if win is not None:
            try:
                if win.winfo_exists():
                    win.destroy()
            except tk.TclError:
                pass

    def _close_active_load_dialog(self) -> None:
        dlg = self._active_load_dialog
        self._active_load_dialog = None
        if dlg is not None:
            try:
                dlg.grab_release()
            except tk.TclError:
                pass
            try:
                if dlg.winfo_exists():
                    dlg.destroy()
            except tk.TclError:
                pass

    def cancel_plan_load(self) -> None:
        """Safely cancel an in-flight plan load without disturbing the existing plan or choices."""
        self._load_gen += 1
        self._loading_plan = False
        self._cancel_load_poll()
        self._close_active_load_dialog()
        self._sync_busy_controls()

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

    # ------------------------------------------------------------------ External sync from ModViewerApp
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

    # ------------------------------------------------------------------ Source pickers & notices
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

    # ------------------------------------------------------------------ Conflict decisions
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

    # ------------------------------------------------------------------ Phase 2: Export workflow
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

    # ------------------------------------------------------------------ Background analysis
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

    # ------------------------------------------------------------------ Rendering & Filtering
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

    def _format_item_detail(self, item: mm.MergeItem, *, include_full_snapshot: bool = False) -> str:
        if isinstance(item.dispos_meta, dict):
            ch = self._choices.get(item.conflict_id) if item.conflict_id else None
            txt = mmd.format_dispos_detail(
                rel_path=item.rel_path,
                group=item.group,
                row_display=item.row_display or item.row_key,
                field_display=item.field_display or item.field,
                dispos_meta=item.dispos_meta,
                choice=ch,
                reason=item.reason,
                include_full_snapshot=include_full_snapshot,
            )
            extra_reuse = self._format_item_reuse_lines(item)
            return f"{txt}\n{extra_reuse}" if extra_reuse else txt
        if isinstance(item.struct_meta, dict):
            ch = self._choices.get(item.conflict_id) if item.conflict_id else None
            txt = mmbs.format_struct_detail(
                rel_path=item.rel_path,
                table=item.table,
                group=item.group,
                row_display=item.row_display or item.row_key,
                field_display=item.field_display or item.field,
                struct_meta=item.struct_meta,
                choice=ch,
                a_val=item.a_val,
                b_val=item.b_val,
                base_val=item.base_val,
                reason=item.reason,
                include_full_snapshot=include_full_snapshot,
            )
            extra_reuse = self._format_item_reuse_lines(item)
            return f"{txt}\n{extra_reuse}" if extra_reuse else txt
        if item.table == mm.RESOURCE_TABLE_NAME and isinstance(item.resource_meta, dict):
            _res_short, status_txt, _tag = self._effective_item_result_and_status(item)
            rmeta = item.resource_meta
            base_d = rmeta.get("base_digest")
            a_d = rmeta.get("a_digest")
            b_d = rmeta.get("b_digest")

            def _fmt_dig_full(dig: Any, absent_txt: str) -> str:
                if isinstance(dig, mm.FileDigest):
                    return f"{dig.size} B  |  SHA-256: {dig.sha256}"
                return absent_txt

            absent_mod_lbl = "沿用原版" if isinstance(base_d, mm.FileDigest) else "（无）"
            ch = self._choices.get(item.conflict_id) if item.conflict_id else None
            if item.kind == "conflict":
                if ch == mm.CHOICE_A:
                    impact = f"采用 A（导出写入：{_fmt_dig_full(a_d, absent_mod_lbl)}）"
                elif ch == mm.CHOICE_B:
                    impact = f"采用 B（导出写入：{_fmt_dig_full(b_d, absent_mod_lbl)}）"
                elif ch == mm.CHOICE_BASE:
                    if item.base_absent:
                        impact = f"{mm.RESOURCE_DROP_ADDED_DISPLAY}（放弃新增，不复制原版，不写入删除标记，记录到 reverted_paths）"
                    else:
                        impact = f"{mm.RESOURCE_REVERT_BASE_DISPLAY}（不复制原版，不写入删除标记，记录到 reverted_paths）"
                else:
                    impact = "（待选择）"
            elif item.kind == "auto":
                impact = str(item.auto_result or "")
            else:
                impact = _res_short

            lines = [
                f"文件：{item.rel_path}    状态：{status_txt}",
                f"类型：{mm.RESOURCE_TABLE_NAME} / {mm.RESOURCE_FIELD_DISPLAY}",
                f"相对路径：{item.rel_path}  |  文件名：{item.row_key}",
                f"【原版】{_fmt_dig_full(base_d, '（无原版）')}",
                f"【Mod A】{_fmt_dig_full(a_d, absent_mod_lbl)}",
                f"【Mod B】{_fmt_dig_full(b_d, absent_mod_lbl)}",
                f"选择结果与导出影响：{impact}",
                "风险提示：普通资源按整个文件覆盖处理（原样保留所选来源的全部字节，不解压、转码、重压缩或拼接），工具不检查内部格式与兼容性。",
            ]
            if item.reason:
                lines.append(f"说明/原因：{item.reason}")
            extra_reuse = self._format_item_reuse_lines(item)
            if extra_reuse:
                lines.append(extra_reuse)
            return "\n".join(lines)
        res_txt, status_txt, _tag = self._effective_item_result_and_status(item)
        if item.kind == "conflict" and item.conflict_id:
            ch = self._choices.get(item.conflict_id)
            if ch == mm.CHOICE_A:
                res_full = mm.format_value_full(item.a_val)
            elif ch == mm.CHOICE_B:
                res_full = mm.format_value_full(item.b_val)
            elif ch == mm.CHOICE_BASE:
                if item.table == "MSBT" and item.base_absent:
                    res_full = mmm.MSBT_DROP_ADDED_DISPLAY
                elif item.table == "地形" and item.base_absent:
                    res_full = mmt.TERRAIN_DROP_ADDED_DISPLAY
                elif item.table == "头像" and item.base_absent:
                    res_full = mmf.FACE_DROP_ADDED_DISPLAY
                elif item.table == "图标" and item.base_absent:
                    res_full = mmi.ICON_DROP_ADDED_DISPLAY
                else:
                    res_full = mm.format_value_full(item.base_val)
            else:
                res_full = "（待选择）"
        elif item.kind == "auto":
            res_full = mm.format_value_full(item.auto_result)
        else:
            res_full = res_txt

        lines = [
            f"文件：{item.rel_path}    状态：{status_txt}",
            f"定位：表={item.table or '—'}  |  分组={item.group or '—'}  |  对象={item.row_display or item.row_key or '—'}  |  字段={item.field_display or item.field or '—'}",
        ]
        fmeta = item.face_meta if item.table == "头像" else None
        imeta = item.icon_meta if item.table == "图标" else None
        if fmeta and (fmeta.get("base_summary") or fmeta.get("a_summary") or fmeta.get("b_summary")):
            b_src_lbl = str(fmeta.get("baseline_source_label") or "无原版头像包")
            lines.append(f"基线来源：{b_src_lbl}  |  内部条目：{fmeta.get('sarc_entry') or mmf.TARGET_BNTX_ENTRY}")
            diff_attrs = fmeta.get("diff_attrs") or ()
            if diff_attrs:
                lines.append(f"差异属性：{'、'.join(diff_attrs)}")
            for lbl, key in (("原版", "base_summary"), ("Mod A", "a_summary"), ("Mod B", "b_summary")):
                sm = fmeta.get(key)
                if isinstance(sm, mmf.FaceTextureSummary):
                    lines.append(f"【{lbl}】{sm.full_display()}")
                else:
                    raw_v = item.base_val if key == "base_summary" else (item.a_val if key == "a_summary" else item.b_val)
                    lines.append(f"【{lbl}】{mm.format_value_full(raw_v)}")
            lines.append(f"结果：{res_full}")
            if mmf.FACE_DELETED_DISPLAY in res_full or item.status in ("face_del_a", "face_del_b", "face_del_same"):
                lines.append("删除提示：删除仅从此指定头像包移除该贴图，不承诺游戏中的显示或回退结果。")
        elif imeta and (imeta.get("base_summary") or imeta.get("a_summary") or imeta.get("b_summary")):
            b_src_lbl = str(imeta.get("baseline_source_label") or "无原版图标包")
            pack_lbl = str(imeta.get("pack_label") or "图标")
            lines.append(
                f"分类：{pack_lbl}  |  基线来源：{b_src_lbl}  |  内部条目：{imeta.get('sarc_entry') or mmi.TARGET_BNTX_ENTRY}"
            )
            role = str(imeta.get("layer_role") or "")
            partner_name = str(imeta.get("partner_name") or "")
            if role:
                lines.append(f"兵种分层：{mmi.job_layer_role_label(role)}  |  对应层：{partner_name or '无'}")
            diff_attrs = imeta.get("diff_attrs") or ()
            if diff_attrs:
                lines.append(f"差异属性：{'、'.join(diff_attrs)}")
            for lbl, key in (("原版", "base_summary"), ("Mod A", "a_summary"), ("Mod B", "b_summary")):
                sm = imeta.get(key)
                if isinstance(sm, mmf.FaceTextureSummary):
                    lines.append(f"【{lbl}】{sm.full_display()}")
                else:
                    raw_v = item.base_val if key == "base_summary" else (item.a_val if key == "a_summary" else item.b_val)
                    lines.append(f"【{lbl}】{mm.format_value_full(raw_v)}")
            lines.append(f"结果：{res_full}")
            if mmi.ICON_DELETED_DISPLAY in res_full or item.status in ("icon_del_a", "icon_del_b", "icon_del_same"):
                lines.append("删除提示：删除仅从此指定图标包移除该贴图，不承诺游戏中的显示或回退结果。")
            lines.extend(
                mmi.format_icon_refs_detail(
                    list(imeta.get("refs") or ()),
                    max_items=(None if include_full_snapshot else 80),
                )
            )
        else:
            lines.extend([
                f"原版：{mm.format_value_full(item.base_val)}",
                f"Mod A：{mm.format_value_full(item.a_val)}",
                f"Mod B：{mm.format_value_full(item.b_val)}",
                f"结果：{res_full}",
            ])
        if item.reason:
            lines.append(f"说明/原因：{item.reason}")
        extra_reuse = self._format_item_reuse_lines(item)
        if extra_reuse:
            lines.append(extra_reuse)
        return "\n".join(lines)

    # ------------------------------------------------------------------ Face portrait visual preview & zoom
    def _hide_face_preview_panel(self) -> None:
        self._hide_job_composite_strip()
        if self._face_preview_frame.winfo_manager():
            self._face_preview_frame.pack_forget()

    def _show_face_preview_panel(self) -> None:
        if not self._face_preview_frame.winfo_manager():
            self._face_preview_frame.pack(fill="x", pady=(6, 0), before=self._det_hdr_frame)

    def _pil_to_tk_photo_main(
        self,
        pil_img: Any,
        max_w: int,
        max_h: int,
        *,
        upscale_icon: bool = False,
        checkerboard: bool = False,
    ) -> tk.PhotoImage:
        from PIL import Image as _PILImage

        img = pil_img
        if img.mode != "RGBA":
            img = img.convert("RGBA")
        w, h = img.size
        if max_w > 0 and max_h > 0:
            if upscale_icon and w <= 64 and h <= 64:
                scale = max(1, min(max_w // max(1, w), max_h // max(1, h)))
                nw = max(1, w * scale)
                nh = max(1, h * scale)
                if (nw, nh) != (w, h):
                    img = img.resize((nw, nh), _PILImage.Resampling.NEAREST)
            else:
                scale = min(max_w / max(1, w), max_h / max(1, h), 1.0)
                nw = max(1, int(round(w * scale)))
                nh = max(1, int(round(h * scale)))
                if (nw, nh) != (w, h):
                    img = img.resize((nw, nh), _PILImage.Resampling.LANCZOS)
        if checkerboard:
            cw, ch = img.size
            bg = _PILImage.new("RGBA", (cw, ch), (225, 225, 225, 255))
            cell = 8
            dark = (182, 182, 182, 255)
            for yy in range(0, ch, cell):
                for xx in range(0, cw, cell):
                    if ((xx // cell) + (yy // cell)) % 2 == 1:
                        bg.paste(dark, (xx, yy, min(cw, xx + cell), min(ch, yy + cell)))
            img = _PILImage.alpha_composite(bg, img)
        buf = io.BytesIO()
        img.save(buf, format="PNG", compress_level=1)
        return tk.PhotoImage(data=buf.getvalue())

    def _on_toggle_preview_checker(self) -> None:
        iid = self._face_preview_item_iid
        item = self._item_by_iid.get(iid) if iid is not None else None
        if item is not None and self._plan is not None:
            self._update_face_preview_for_item(iid, item)

    @staticmethod
    def _preview_meta_for_item(item: mm.MergeItem) -> tuple[dict[str, Any] | None, str, bool]:
        if item.table == "头像" and isinstance(item.face_meta, dict):
            return item.face_meta, "头像", False
        if item.table == "图标" and isinstance(item.icon_meta, dict):
            return item.icon_meta, str(item.icon_meta.get("pack_label") or "图标"), True
        return None, "", False

    def _put_face_cache(self, key: tuple[Any, ...], val: mmf.DecodedFacePreview) -> None:
        self._face_preview_cache[key] = val
        self._face_preview_cache.move_to_end(key)
        while len(self._face_preview_cache) > self._face_preview_cache_max:
            self._face_preview_cache.popitem(last=False)

    def _resolve_face_side_spec(
        self,
        item: mm.MergeItem,
        side: str,
    ) -> tuple[str, mmf.FaceTextureSummary | None, Path | None, str]:
        """Return `(source_badge, summary, arc_disk_path_to_decode, file_sha256)` for one side."""
        plan = self._plan
        pmeta, _plbl, _is_icon = self._preview_meta_for_item(item)
        fmeta = pmeta or {}
        if side == "base":
            sm = fmeta.get("base_summary")
            tier = str(fmeta.get("baseline_tier") or "none")
            bp = fmeta.get("baseline_path")
            bsha = str(fmeta.get("baseline_sha256") or "")
            if tier == "romfs":
                badge = "来源：外置只读 RomFS"
            elif tier == "vanilla":
                badge = "来源：原版基线"
            else:
                badge = "来源：无原版包"
            return badge, sm, (Path(bp) if bp is not None else None), bsha

        assert plan is not None
        is_a = side == "a"
        sm = fmeta.get("a_summary" if is_a else "b_summary")
        fmap = plan.mod_a_files if is_a else plan.mod_b_files
        mroot = plan.mod_a_root if is_a else plan.mod_b_root
        mlbl = "Mod A" if is_a else "Mod B"
        if isinstance(sm, mmf.FaceTextureSummary) and sm.state == "inherited_vanilla":
            bp = fmeta.get("baseline_path")
            bsha = str(fmeta.get("baseline_sha256") or "")
            return f"来源：{mlbl}（未提供包，沿用原版）", sm, (Path(bp) if bp is not None else None), bsha
        dig = fmap.get(item.rel_path)
        if dig is None:
            return f"来源：{mlbl}（未提供包）", sm, None, ""
        return f"来源：{mlbl}（{dig.source_rel}）", sm, (mroot / dig.source_rel), dig.sha256

    def _resolve_job_layer_disk_source(
        self,
        item: mm.MergeItem,
        src_tag: str,
    ) -> tuple[Path | None, str]:
        """Return `(arc_disk_path, sha256)` for one decided job layer source (`van`/`a`/`b`/`same`)."""
        plan = self._plan
        if plan is None:
            return None, ""
        pmeta = item.icon_meta or {}
        if src_tag == "van":
            bp = pmeta.get("baseline_path")
            bsha = str(pmeta.get("baseline_sha256") or "")
            return (Path(bp) if bp is not None else None), bsha
        is_a = src_tag in ("a", "same")
        fmap = plan.mod_a_files if is_a else plan.mod_b_files
        mroot = plan.mod_a_root if is_a else plan.mod_b_root
        dig = fmap.get(item.rel_path)
        if dig is None:
            # Whole-pack absent side inherits vanilla
            bp = pmeta.get("baseline_path")
            bsha = str(pmeta.get("baseline_sha256") or "")
            return (Path(bp) if bp is not None else None), bsha
        return mroot / dig.source_rel, dig.sha256

    def _hide_job_composite_strip(self) -> None:
        self._job_comp_photo = None
        if self._job_comp_frame.winfo_manager():
            self._job_comp_frame.pack_forget()

    def _update_job_composite_strip(self, item: mm.MergeItem, *, loading: bool = False) -> None:
        plan = self._plan
        imeta = item.icon_meta if item.table == "图标" else None
        if (
            plan is None
            or not isinstance(imeta, dict)
            or imeta.get("pack_kind") != "job"
            or not imeta.get("texture_name")
        ):
            self._hide_job_composite_strip()
            return
        tname = str(imeta["texture_name"])
        base_name = mmi.job_pair_base_name(tname)
        snap = plan.icon_job_pairs.get(base_name)
        if snap is None:
            self._hide_job_composite_strip()
            return
        if not self._job_comp_frame.winfo_manager():
            self._job_comp_frame.pack(fill="x", pady=(0, 4))

        b_eff, b_src, b_unres = mmi._pick_summary_for_decision(
            snap.base_decision_kind, snap.base_conflict_id,
            snap.base_vanilla, snap.base_a, snap.base_b, self._choices,
        )
        c_eff, c_src, c_unres = mmi._pick_summary_for_decision(
            snap.clr_decision_kind, snap.clr_conflict_id,
            snap.clr_vanilla, snap.clr_a, snap.clr_b, self._choices,
        )
        src_lbl = {"van": "原版", "a": "Mod A", "b": "Mod B", "same": "两侧一致", "del": "已删除", "unresolved": "待选"}
        info = f"当前决策合成预览（tint=(82,160,255)）｜ 主图 {base_name}：{src_lbl.get(b_src, b_src)}  |  着色层 {snap.clr_name}：{src_lbl.get(c_src, c_src)}"
        if b_unres or c_unres:
            self._job_comp_photo = None
            self._job_comp_img_lbl.configure(image="", text=mmi.ICON_PENDING_LAYER_DISPLAY, width=14, height=4)
            self._job_comp_info_lbl.configure(text=info + "  （未解决关联层，暂不合成）")
            return
        if b_eff is None or not b_eff.has_texture:
            self._job_comp_photo = None
            lbl_txt = mmi.ICON_MISSING_LAYER_DISPLAY if (c_eff is not None and c_eff.has_texture) else mmi.ICON_DELETED_DISPLAY
            self._job_comp_img_lbl.configure(image="", text=lbl_txt, width=14, height=4)
            self._job_comp_info_lbl.configure(text=info)
            return
        if loading:
            self._job_comp_photo = None
            self._job_comp_img_lbl.configure(image="", text="正在合成…", width=14, height=4)
            self._job_comp_info_lbl.configure(text=info)
            return
        b_dec = self._face_preview_results.get("job_base")
        c_dec = self._face_preview_results.get("job_clr")
        if b_dec is None or not b_dec.ok or b_dec.pil_image is None:
            self._job_comp_photo = None
            self._job_comp_img_lbl.configure(image="", text=mmi.ICON_UNDECODABLE_DISPLAY, width=14, height=4)
            self._job_comp_info_lbl.configure(text=info + (f"  （{b_dec.error_reason}）" if b_dec else ""))
            return
        clr_pil = (c_dec.pil_image if (c_eff and c_eff.has_texture and c_dec and c_dec.ok) else None)
        if c_eff and c_eff.has_texture and clr_pil is None:
            self._job_comp_photo = None
            self._job_comp_img_lbl.configure(image="", text=mmi.ICON_UNDECODABLE_DISPLAY, width=14, height=4)
            self._job_comp_info_lbl.configure(text=info + "  （着色层解码失败，无法合成）")
            return
        try:
            comp_img = mmi.composite_job_icon_preview(b_dec.pil_image, clr_pil, tint_rgb=(82, 160, 255))
            photo = self._pil_to_tk_photo_main(
                comp_img, 96, 96, upscale_icon=True, checkerboard=self._preview_checker_var.get()
            )
            self._job_comp_photo = photo
            self._job_comp_img_lbl.configure(image=photo, text="", width=100, height=100)
            note = "（无着色层，仅显示主图）" if clr_pil is None else ""
            if {b_src, c_src} == {"a", "b"}:
                note = "（跨来源混合）"
            self._job_comp_info_lbl.configure(text=f"{info} {note}".strip())
        except Exception as exc:
            self._job_comp_photo = None
            self._job_comp_img_lbl.configure(image="", text=f"{mmi.ICON_UNDECODABLE_DISPLAY}\n{exc}", width=14, height=4)
            self._job_comp_info_lbl.configure(text=info)

    def _render_face_slot(
        self,
        side: str,
        badge: str,
        summary: mmf.FaceTextureSummary | None,
        decoded: mmf.DecodedFacePreview | None,
        *,
        loading: bool = False,
        is_icon: bool = False,
    ) -> None:
        slot = self._face_slots[side]
        slot["source"].configure(text=badge)
        img_lbl: tk.Label = slot["image"]
        meta_lbl: ttk.Label = slot["meta"]
        zoom_btn: ttk.Button = slot["zoom_btn"]

        if summary is None:
            self._face_preview_photos[side] = None
            img_lbl.configure(image="", text="无贴图预览", width=22, height=7)
            meta_lbl.configure(text="")
            zoom_btn.configure(state="disabled")
            return

        if not summary.has_texture:
            self._face_preview_photos[side] = None
            if summary.state == "absent_vanilla":
                ph = mmf.FACE_ABSENT_VANILLA_DISPLAY
            elif summary.state == "deleted":
                ph = f"{mmf.FACE_DELETED_DISPLAY}\n（仅从此包移除）"
            else:
                ph = mmf.FACE_ABSENT_SIDE_DISPLAY
            img_lbl.configure(image="", text=ph, width=22, height=7)
            meta_lbl.configure(text=summary.short_display())
            zoom_btn.configure(state="disabled")
            return

        short_meta = (
            f"{summary.width}×{summary.height} · {summary.fmt_name} · mip={summary.mip_cnt}\n"
            f"数据:{summary.data_sha256[:10]}  属性:{summary.attr_sha256[:8]}"
        )
        meta_lbl.configure(text=short_meta)

        if loading:
            self._face_preview_photos[side] = None
            img_lbl.configure(image="", text="正在解码缩略图…", width=22, height=7)
            zoom_btn.configure(state="disabled")
            return

        if decoded is None:
            self._face_preview_photos[side] = None
            img_lbl.configure(image="", text=mmf.FACE_UNDECODABLE_DISPLAY, width=22, height=7)
            zoom_btn.configure(state="disabled")
            return

        if decoded.ok and decoded.pil_image is not None:
            try:
                photo = self._pil_to_tk_photo_main(
                    decoded.pil_image,
                    112,
                    112,
                    upscale_icon=is_icon,
                    checkerboard=self._preview_checker_var.get() if is_icon else False,
                )
                self._face_preview_photos[side] = photo
                img_lbl.configure(image=photo, text="", width=116, height=116)
                zoom_btn.configure(state="normal")
                return
            except Exception as exc:
                self._face_preview_photos[side] = None
                img_lbl.configure(
                    image="",
                    text=f"{mmf.FACE_UNDECODABLE_DISPLAY}\n{exc}",
                    width=22,
                    height=7,
                )
                zoom_btn.configure(state="disabled")
                return

        self._face_preview_photos[side] = None
        err_msg = decoded.error_reason or "解码失败"
        if decoded.stale:
            disp_msg = err_msg
        else:
            disp_msg = f"{mmf.FACE_UNDECODABLE_DISPLAY}\n{err_msg}"
        img_lbl.configure(
            image="",
            text=disp_msg,
            width=22,
            height=7,
        )
        zoom_btn.configure(state="disabled")

    def _update_face_result_banner(self, item: mm.MergeItem) -> None:
        res_txt, status_txt, _tag = self._effective_item_result_and_status(item)
        pmeta, plbl, is_icon = self._preview_meta_for_item(item)
        fmeta = pmeta or {}
        diffs = fmeta.get("diff_attrs") or ()
        diff_note = f"  |  差异属性：{'、'.join(diffs)}" if diffs else ""
        extra_note = ""
        if item.kind == "conflict" and item.conflict_id:
            ch = self._choices.get(item.conflict_id)
            if ch == mm.CHOICE_A:
                adopt = "当前结果：采用 Mod A"
            elif ch == mm.CHOICE_B:
                adopt = "当前结果：采用 Mod B"
            elif ch == mm.CHOICE_BASE:
                drop_lbl = mmi.ICON_DROP_ADDED_DISPLAY if is_icon else mmf.FACE_DROP_ADDED_DISPLAY
                adopt = f"当前结果：恢复原版（{drop_lbl}）" if item.base_absent else "当前结果：恢复原版"
            else:
                adopt = "当前结果：待选择（请在上方选择 采用 A / 采用 B / 恢复原版）"
        else:
            adopt = f"当前结果：{status_txt}（{res_txt}）"
        if (
            mmf.FACE_DELETED_DISPLAY in res_txt
            or item.status in ("face_del_a", "face_del_b", "face_del_same", "icon_del_a", "icon_del_b", "icon_del_same")
        ):
            extra_note = "  |  提示：删除仅从本包移除，不承诺游戏内回退效果"
        if is_icon and fmeta.get("refs_summary"):
            extra_note += f"  |  {fmeta['refs_summary']}"
        self._face_result_lbl.configure(text=f"{adopt}{diff_note}{extra_note}")

    def _update_face_preview_for_item(self, iid: str, item: mm.MergeItem) -> None:
        pmeta, plbl, is_icon = self._preview_meta_for_item(item)
        if (
            self._plan is None
            or not pmeta
            or pmeta.get("sarc_entry") != mmf.TARGET_BNTX_ENTRY
            or not pmeta.get("texture_name")
            or (pmeta.get("base_summary") is None and pmeta.get("a_summary") is None and pmeta.get("b_summary") is None)
        ):
            self._clear_face_preview_state(clear_cache=False, close_zooms=False)
            self._hide_job_composite_strip()
            self._hide_face_preview_panel()
            return

        self._face_preview_title_lbl.configure(text=f"{plbl}贴图三图对比（点击缩略图可放大）")
        self._show_face_preview_panel()
        self._update_face_result_banner(item)

        self._face_preview_req_seq += 1
        req_seq = self._face_preview_req_seq
        gen = self._analysis_gen
        self._face_preview_item_iid = iid
        self._cancel_face_preview_poll()

        sarc_entry = str(pmeta.get("sarc_entry") or mmf.TARGET_BNTX_ENTRY)
        tex_name = str(pmeta.get("texture_name") or "")
        rel_path = item.rel_path

        jobs: dict[str, tuple[Any, ...]] = {}
        side_specs: dict[str, tuple[str, mmf.FaceTextureSummary | None, Path | None, str]] = {}
        for side in ("base", "a", "b"):
            badge, sm, arc_p, fsha = self._resolve_face_side_spec(item, side)
            side_specs[side] = (badge, sm, arc_p, fsha)
            if sm is None or not sm.has_texture or arc_p is None:
                self._face_preview_results[side] = None
                self._render_face_slot(side, badge, sm, None, loading=False, is_icon=is_icon)
                continue
            cache_key = (gen, side, str(arc_p), fsha, sarc_entry, tex_name)
            cached = self._face_preview_cache.get(cache_key)
            if cached is not None:
                self._face_preview_cache.move_to_end(cache_key)
                self._face_preview_results[side] = cached
                self._render_face_slot(side, badge, sm, cached, loading=False, is_icon=is_icon)
            else:
                self._face_preview_results[side] = None
                self._render_face_slot(side, badge, sm, None, loading=True, is_icon=is_icon)
                jobs[side] = (cache_key, arc_p, f"{side}:{rel_path}", fsha, tex_name)

        # For Job icons, also queue decided base + _Clr layers for composite preview
        comp_loading = False
        if is_icon and pmeta.get("pack_kind") == "job" and self._plan is not None:
            base_name = mmi.job_pair_base_name(tex_name)
            snap = self._plan.icon_job_pairs.get(base_name)
            if snap is not None:
                for slot_k, l_name, dk, l_cid, sv, sa, sb in (
                    ("job_base", base_name, snap.base_decision_kind, snap.base_conflict_id, snap.base_vanilla, snap.base_a, snap.base_b),
                    ("job_clr", snap.clr_name, snap.clr_decision_kind, snap.clr_conflict_id, snap.clr_vanilla, snap.clr_a, snap.clr_b),
                ):
                    eff_sm, eff_src, is_unres = mmi._pick_summary_for_decision(dk, l_cid, sv, sa, sb, self._choices)
                    if is_unres or eff_sm is None or not eff_sm.has_texture:
                        self._face_preview_results.pop(slot_k, None)
                        continue
                    arc_p, fsha = self._resolve_job_layer_disk_source(item, eff_src)
                    if arc_p is None:
                        self._face_preview_results.pop(slot_k, None)
                        continue
                    ck = (gen, eff_src, str(arc_p), fsha, sarc_entry, l_name)
                    cached = self._face_preview_cache.get(ck)
                    if cached is not None:
                        self._face_preview_cache.move_to_end(ck)
                        self._face_preview_results[slot_k] = cached
                    else:
                        self._face_preview_results.pop(slot_k, None)
                        jobs[slot_k] = (ck, arc_p, f"{eff_src}:{rel_path}", fsha, l_name)
                        comp_loading = True
        self._update_job_composite_strip(item, loading=comp_loading)

        has_any_ok = any(
            res is not None and res.ok and res.pil_image is not None
            for s_k, res in self._face_preview_results.items()
            if s_k in ("base", "a", "b")
        )
        self._face_zoom_all_btn.configure(state="normal" if has_any_ok else "disabled")

        if not jobs:
            self._face_preview_loading = False
            with self._face_preview_cond:
                self._face_preview_pending_job = None
            return

        self._face_preview_loading = True
        self._ensure_face_preview_worker()
        with self._face_preview_cond:
            self._face_preview_pending_job = (gen, req_seq, iid, rel_path, sarc_entry, tex_name, jobs)
            self._face_preview_cond.notify()
        self._face_preview_poll_after_id = self.after(25, self._poll_face_preview_worker)

    def _poll_face_preview_worker(self) -> None:
        self._face_preview_poll_after_id = None
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return

        drained: list[
            tuple[int, int, str, dict[str, tuple[tuple[Any, ...] | None, mmf.DecodedFacePreview | None]]]
        ] = []
        while True:
            try:
                drained.append(self._face_preview_queue.get_nowait())
            except queue.Empty:
                break

        matched = None
        for entry in drained:
            if entry[0] == self._analysis_gen and entry[1] == self._face_preview_req_seq:
                matched = entry

        if matched is None:
            if self._face_preview_loading:
                self._face_preview_poll_after_id = self.after(25, self._poll_face_preview_worker)
            return

        self._face_preview_loading = False
        _gen, _req_seq, iid, out = matched
        if iid != self._face_preview_item_iid:
            return
        item = self._item_by_iid.get(iid)
        if item is None or self._plan is None:
            return
        _pmeta, _plbl, is_icon = self._preview_meta_for_item(item)

        for side, (ckey, res) in out.items():
            if ckey is not None and res is not None and not res.stale:
                self._put_face_cache(ckey, res)
            self._face_preview_results[side] = res
            if side in ("base", "a", "b"):
                badge, sm, _arc_p, _fsha = self._resolve_face_side_spec(item, side)
                self._render_face_slot(side, badge, sm, res, loading=False, is_icon=is_icon)
        if is_icon:
            self._update_job_composite_strip(item, loading=False)

        has_any_ok = any(
            res is not None and res.ok and res.pil_image is not None
            for s_k, res in self._face_preview_results.items()
            if s_k in ("base", "a", "b")
        )
        self._face_zoom_all_btn.configure(state="normal" if has_any_ok else "disabled")

    def open_face_zoom_dialog(self, side: str | None = None) -> tk.Toplevel | None:
        """Open a large-size portrait/icon comparison/inspection window for one side or all available sides."""
        iid = self._face_preview_item_iid
        item = self._item_by_iid.get(iid) if iid is not None else None
        pmeta, plbl, is_icon = self._preview_meta_for_item(item) if item is not None else (None, "", False)
        if item is None or self._plan is None or pmeta is None:
            return None

        sides = [side] if side in ("base", "a", "b") else ["base", "a", "b"]
        valid_sides = [
            s for s in sides
            if self._face_preview_results.get(s) is not None
            and self._face_preview_results[s].ok  # type: ignore[union-attr]
            and self._face_preview_results[s].pil_image is not None  # type: ignore[union-attr]
        ]
        if not valid_sides:
            return None

        win = tk.Toplevel(self)
        win.title(f"{plbl}放大预览 · {item.group} / {item.row_display or item.row_key}")
        win.transient(self.winfo_toplevel())
        self._face_zoom_windows.append(win)

        def _on_close() -> None:
            if win in self._face_zoom_windows:
                self._face_zoom_windows.remove(win)
            try:
                win.destroy()
            except tk.TclError:
                pass

        win.protocol("WM_DELETE_WINDOW", _on_close)
        body = ttk.Frame(win, style="Card.TFrame", padding=10)
        body.pack(fill="both", expand=True)

        photos: list[tk.PhotoImage] = []
        win._zoom_photos = photos  # type: ignore[attr-defined]
        titles = {"base": "原版", "a": "Mod A", "b": "Mod B"}
        max_dim = 350 if len(valid_sides) == 1 else 280
        for col_i, s in enumerate(valid_sides):
            res = self._face_preview_results[s]
            assert res is not None and res.pil_image is not None
            badge, sm, _arc_p, _fsha = self._resolve_face_side_spec(item, s)
            col_f = ttk.Frame(body, style="Card.TFrame", padding=6)
            col_f.grid(row=0, column=col_i, sticky="n", padx=(0 if col_i == 0 else 8, 0))
            ttk.Label(col_f, text=f"{titles[s]} · {badge}", style="SectionTitle.TLabel").pack(anchor="w")
            photo = self._pil_to_tk_photo_main(
                res.pil_image,
                max_dim,
                max_dim,
                upscale_icon=is_icon,
                checkerboard=self._preview_checker_var.get() if is_icon else False,
            )
            photos.append(photo)
            tk.Label(col_f, image=photo, relief="solid", borderwidth=1).pack(pady=6)
            if sm is not None:
                ttk.Label(
                    col_f,
                    text=sm.full_display(),
                    style="Muted.TLabel",
                    wraplength=max_dim + 40,
                    justify="left",
                ).pack(anchor="w")

        ttk.Button(body, text="关闭", style="Small.TButton", command=_on_close).grid(
            row=1, column=0, columnspan=len(valid_sides), sticky="e", pady=(8, 0)
        )
        return win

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

    def _open_full_value_dialog(self) -> tk.Toplevel | None:
        sel = self.item_tree.selection()
        if not sel:
            return None
        item = self._item_by_iid.get(sel[0])
        if item is None:
            return None
        win = tk.Toplevel(self)
        win.title(f"完整内容 · {item.rel_path}")
        win.geometry("760x520")
        win.transient(self.winfo_toplevel())
        txt = tk.Text(win, wrap="word")
        style_text_widget(txt, self.palette, ("TkFixedFont", 12))
        ysb = ttk.Scrollbar(win, orient="vertical", command=txt.yview)
        txt.configure(yscrollcommand=ysb.set)
        txt.pack(side="left", fill="both", expand=True, padx=(8, 0), pady=8)
        ysb.pack(side="left", fill="y", pady=8, padx=(0, 8))
        txt.insert("1.0", self._format_item_detail(item, include_full_snapshot=True))
        txt.configure(state="disabled")
        win._detail_text = txt  # type: ignore[attr-defined]
        return win

    def _open_warnings_dialog(self) -> None:
        plan = self._plan
        if plan is None:
            return
        warn_list = list(plan.warnings)
        detail_list = list(getattr(plan, "warning_details", []) or [])
        last_res = self._last_export_result or {}
        exp_warns = list(last_res.get("warnings") or [])
        exp_details = list(last_res.get("warning_details") or [])

        lines: list[str] = []
        if warn_list:
            lines.append(f"=== 分析阶段警告汇总（共 {len(warn_list)} 项）===")
            lines.extend(f"{i}. {w}" for i, w in enumerate(warn_list, 1))
        if detail_list:
            lines.append("")
            lines.append(f"=== 分析阶段完整坐标明细（共 {len(detail_list)} 条）===")
            lines.extend(f"• {d}" for d in detail_list)
        if exp_warns:
            lines.append("")
            lines.append(f"=== 最近一次导出警告汇总（共 {len(exp_warns)} 项）===")
            lines.extend(f"{i}. {w}" for i, w in enumerate(exp_warns, 1))
        if exp_details:
            lines.append("")
            lines.append(f"=== 最近一次导出完整坐标明细（共 {len(exp_details)} 条）===")
            lines.extend(f"• {d}" for d in exp_details)
        if not lines:
            lines.append("当前无警告。")

        win = tk.Toplevel(self)
        win.title("全部警告与坐标明细")
        win.geometry("820x520")
        win.transient(self.winfo_toplevel())
        txt = tk.Text(win, wrap="word")
        style_text_widget(txt, self.palette, ("TkFixedFont", 12))
        ysb = ttk.Scrollbar(win, orient="vertical", command=txt.yview)
        txt.configure(yscrollcommand=ysb.set)
        txt.pack(side="left", fill="both", expand=True, padx=(8, 0), pady=8)
        ysb.pack(side="left", fill="y", pady=8, padx=(0, 8))
        txt.insert("1.0", "\n".join(lines))
        txt.configure(state="disabled")

    # ------------------------------------------------------------------ Phase 3E: Merge Plan Save / Load / Reuse Report
    _REUSE_FILTER_MAP: dict[str, str] = {
        "全部项": "all",
        "已恢复": mmp.REUSE_RESTORED,
        "内容变化": mmp.REUSE_CHANGED,
        "历史未选": mmp.REUSE_UNSELECTED,
        "新增": mmp.REUSE_ADDED,
        "待确认": "pending_confirm",
    }
    _REUSE_STATUS_LABELS: dict[str, str] = {
        mmp.REUSE_RESTORED: "已恢复",
        mmp.REUSE_CHANGED: "内容变化",
        mmp.REUSE_UNSELECTED: "历史未选",
        mmp.REUSE_ADDED: "新增",
        mmp.REUSE_OBSOLETE: "已失效",
    }

    def _reuse_filter_mode(self) -> str:
        return self._REUSE_FILTER_MAP.get(self._reuse_filter_var.get(), "all")

    def _format_item_reuse_lines(self, item: mm.MergeItem) -> str:
        if self._reuse_report is None or item.conflict_id is None:
            return ""
        rep_entry = self._reuse_report.get_entry(item.conflict_id)
        if rep_entry is None:
            return ""
        st_lbl = self._REUSE_STATUS_LABELS.get(rep_entry.status, rep_entry.status)
        hist_s = rep_entry.historical_choice or "未选"
        diff_s = "、".join(rep_entry.diff_sides) if rep_entry.diff_sides else "无"
        out = [f"方案复用：{st_lbl} | 历史选择：{hist_s} | 差异来源：{diff_s}"]
        if rep_entry.reason:
            out.append(f"复用说明：{rep_entry.reason}")
        return "\n".join(out)

    def _refresh_reuse_banner_and_dialog(self) -> None:
        rep = self._reuse_report
        if rep is None:
            if self._reuse_bar.winfo_manager():
                self._reuse_bar.pack_forget()
            self._close_reuse_report_win()
            return
        self._reuse_banner_lbl.configure(text=rep.summary_text(self._choices))
        if not self._reuse_bar.winfo_manager():
            self._reuse_bar.pack(fill="x", anchor="w", pady=(3, 0))
        self._refresh_reuse_report_dialog()

    def save_merge_plan(
        self,
        plan_path: Path | None = None,
        *,
        confirm_overwrite: bool = True,
    ) -> bool:
        """Save current analysis conflict decisions and semantic fingerprints to an independent JSON file."""
        if self._is_busy():
            return False
        if self._plan is None:
            messagebox.showinfo("提示", "当前没有有效的合并分析计划，请先完成分析后再保存方案。", parent=self)
            return False

        if plan_path is None:
            picked = filedialog.asksaveasfilename(
                title="保存 Mod 合并方案（独立 JSON 文件，不触发 RomFS 导出）",
                defaultextension=".json",
                filetypes=[("Mod 合并方案 (*.json)", "*.json"), ("全部文件", "*.*")],
                initialdir=str(HERE),
                parent=self,
            )
            if not picked:
                return False
            dest = Path(picked)
        else:
            dest = Path(plan_path)
            if dest.exists() and confirm_overwrite:
                if not messagebox.askyesno(
                    "确认覆盖方案",
                    f"目标方案文件已存在：\n{dest}\n\n确认覆盖吗？",
                    parent=self,
                ):
                    return False

        forbidden: list[Path] = list(self._exported_target_dirs)

        try:
            res = mmp.save_merge_plan_file(
                self._plan,
                dict(self._choices),
                dest,
                romfs_root=self._romfs_dir,
                forbidden_dirs=tuple(forbidden),
                verify_inputs=True,
            )
        except Exception as exc:
            self._set_status(f"保存合并方案失败：{exc}")
            messagebox.showerror("保存方案失败", str(exc), parent=self)
            return False

        self._set_status(
            f"已保存合并方案：{res['path']}（记录 {res['conflict_count']} 项冲突，已选 {res['chosen_count']} 项，未触发 RomFS 导出）"
        )
        return True

    def load_merge_plan(
        self,
        plan_path: Path | None = None,
        *,
        run_async: bool = True,
        direction_confirm_cb: Callable[
            [mmp.LoadedMergePlan, mm.MergePlan, mmp.SourceDirectionResult], str | None
        ] | None = None,
    ) -> bool:
        """Strictly load a merge plan JSON, freshly analyze current inputs, confirm direction/replacement, and apply."""
        if self._is_busy():
            return False
        if self._mod_a_dir is None or self._mod_b_dir is None:
            messagebox.showinfo("提示", "请先在当前界面选择 Mod A 和 Mod B 目录后再加载方案。", parent=self)
            return False

        if plan_path is None:
            picked = filedialog.askopenfilename(
                title="加载 Mod 合并方案（只读读取，不会自动切换源目录）",
                filetypes=[("Mod 合并方案 (*.json)", "*.json"), ("全部文件", "*.*")],
                initialdir=str(HERE),
                parent=self,
            )
            if not picked:
                return False
            selected_path = Path(picked)
        else:
            selected_path = Path(plan_path)

        # Stage 1: strict read-only JSON parse & validation (existing UI/plan/choices untouched on error)
        try:
            loaded = mmp.load_merge_plan_file(selected_path)
        except Exception as exc:
            self._set_status(f"加载合并方案失败：{exc}")
            messagebox.showerror("加载方案失败", str(exc), parent=self)
            return False

        van_arg = self._vanilla_dir
        a_arg = self._mod_a_dir
        b_arg = self._mod_b_dir
        romfs_arg = self._romfs_dir

        if not run_async:
            try:
                fresh_plan = mm.analyze_merge(van_arg, a_arg, b_arg, romfs_root=romfs_arg)
            except Exception as exc:
                self._set_status(f"加载方案时重新分析失败：{exc}")
                messagebox.showerror("重新分析失败", str(exc), parent=self)
                return False
            return self._finish_plan_load_on_main(loaded, fresh_plan, direction_confirm_cb)

        # Stage 2: background fresh analysis while preserving existing plan & choices until confirmed
        self.refresh_unsaved_notice()
        self._load_gen += 1
        gen = self._load_gen
        self._loading_plan = True
        self._sync_busy_controls()
        self._set_status(f"正在读取方案并重新分析当前磁盘输入：{selected_path.name}…")

        def worker() -> None:
            try:
                fresh = mm.analyze_merge(van_arg, a_arg, b_arg, romfs_root=romfs_arg)
                self._load_queue.put((gen, loaded, fresh, None, direction_confirm_cb))
            except Exception as exc:
                self._load_queue.put((gen, loaded, None, exc, direction_confirm_cb))

        threading.Thread(target=worker, daemon=True).start()
        self._cancel_load_poll()
        self._load_poll_after_id = self.after(40, self._poll_plan_load_worker)
        return True

    def _poll_plan_load_worker(self) -> None:
        self._load_poll_after_id = None
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return

        drained: list[tuple[int, mmp.LoadedMergePlan | None, mm.MergePlan | None, Exception | None, Any]] = []
        while True:
            try:
                drained.append(self._load_queue.get_nowait())
            except queue.Empty:
                break

        matched = None
        for entry in drained:
            if entry[0] == self._load_gen:
                matched = entry

        if matched is None:
            if self._loading_plan:
                self._load_poll_after_id = self.after(40, self._poll_plan_load_worker)
            return

        _gen, loaded, fresh_plan, err, confirm_cb = matched
        self._loading_plan = False
        self._sync_busy_controls()

        if err is not None:
            # Preserve existing plan, choices, undo stack, and reuse report!
            self._set_status(f"加载方案时重新分析失败：{err}")
            messagebox.showerror("加载方案失败（重新分析异常）", str(err), parent=self)
            return

        assert loaded is not None and fresh_plan is not None
        self._finish_plan_load_on_main(loaded, fresh_plan, confirm_cb)

    def _finish_plan_load_on_main(
        self,
        loaded: mmp.LoadedMergePlan,
        fresh_plan: mm.MergePlan,
        confirm_cb: Callable[
            [mmp.LoadedMergePlan, mm.MergePlan, mmp.SourceDirectionResult], str | None
        ] | None,
    ) -> bool:
        dir_res = mmp.detect_source_direction(loaded, fresh_plan)
        try:
            if confirm_cb is not None:
                chosen_dir = confirm_cb(loaded, fresh_plan, dir_res)
            else:
                chosen_dir = self._prompt_plan_load_confirmation(loaded, fresh_plan, dir_res)
        except Exception as exc:
            self._close_active_load_dialog()
            self._set_status(f"加载方案确认窗口异常：{exc}")
            messagebox.showerror("加载方案失败", str(exc), parent=self)
            return False

        try:
            if not self.winfo_exists():
                return False
        except tk.TclError:
            return False

        if chosen_dir is None:
            self._set_status("已取消加载合并方案，保留原有界面与选择。")
            return False

        if chosen_dir not in (mmp.DIRECTION_DIRECT, mmp.DIRECTION_SWAPPED, mmp.DIRECTION_INSPECT_ONLY):
            messagebox.showerror("来源方向无效", f"非法来源方向：{chosen_dir!r}", parent=self)
            return False

        report = mmp.match_merge_plan(loaded, fresh_plan, direction=chosen_dir)
        # Atomically replace plan & choices, clearing stale undo stack, export result, and previews
        self._analysis_gen += 1
        self._clear_face_preview_state(clear_cache=True, close_zooms=True)
        self._clear_preflight_state(close_window=True)
        self._hide_face_preview_panel()
        self._plan = fresh_plan
        self._choices = {
            cid: ch
            for cid, ch in report.restored_choices.items()
            if cid in fresh_plan.conflicts and mmpf.is_valid_choice(ch)
        }
        self._choice_undo_stack.clear()
        self._last_export_result = None
        self._pending_export_notice = None
        self._selected_file_filter = None
        self._reuse_report = report
        self._reuse_filter_var.set("全部项")
        self._refresh_summary_and_views()
        self._set_status(report.summary_text(self._choices))
        return True

    def _prompt_plan_load_confirmation(
        self,
        loaded: mmp.LoadedMergePlan,
        fresh_plan: mm.MergePlan,
        dir_res: mmp.SourceDirectionResult,
    ) -> str | None:
        """Modal dialog showing source comparison, direction choice, and preview counts before replacing state."""
        result_box: list[str | None] = [None]
        dlg = tk.Toplevel(self)
        self._active_load_dialog = dlg
        try:
            dlg.title("加载合并方案确认与来源方向选择")
            dlg.geometry("760x580")
            dlg.transient(self.winfo_toplevel())

            body = ttk.Frame(dlg, style="Card.TFrame", padding=12)
            body.pack(fill="both", expand=True)

            plan_name = loaded.source_path.name if loaded.source_path else "(内存方案)"
            ttk.Label(
                body,
                text=f"方案文件：{plan_name}    保存时间：{loaded.saved_at}",
                style="SectionTitle.TLabel",
            ).pack(anchor="w", pady=(0, 6))

            src_lines = [
                f"原版基线：方案={dir_res.saved_vanilla_name}  |  当前={dir_res.current_vanilla_name}（{'完全一致' if dir_res.vanilla_status == 'exact_match' else '存在局部变化'}）",
                f"原 Mod A：{dir_res.saved_a_name}（{dir_res.saved_a_count} 个文件）  |  原 Mod B：{dir_res.saved_b_name}（{dir_res.saved_b_count} 个文件）",
                f"当前 Mod A：{dir_res.current_a_name}（{dir_res.current_a_count} 个文件）  |  当前 Mod B：{dir_res.current_b_name}（{dir_res.current_b_count} 个文件）",
                f"来源方向判定：{dir_res.reason}",
            ]
            if dir_res.vanilla_diffs:
                src_lines.append("原版差异示例：" + "；".join(dir_res.vanilla_diffs[:4]))
            if dir_res.face_baseline_diffs:
                src_lines.append("头像基线差异：" + "；".join(dir_res.face_baseline_diffs[:4]))
            ttk.Label(
                body,
                text="\n".join(src_lines),
                style="Card.TLabel",
                wraplength=720,
                justify="left",
            ).pack(anchor="w", pady=(0, 8))

            init_dir = dir_res.auto_direction if (not dir_res.requires_confirmation and dir_res.auto_direction) else ""
            dir_var = tk.StringVar(value=init_dir)

            radio_frame = ttk.LabelFrame(body, text="来源对应方向（必须明确选择）", padding=8)
            radio_frame.pack(fill="x", pady=(0, 8))

            preview_txt = tk.Text(body, height=11, wrap="word", state="disabled")
            style_text_widget(preview_txt, self.palette, ("TkFixedFont", 11))
            preview_txt.pack(fill="both", expand=True, pady=(0, 8))

            warn_parts: list[str] = [
                "提示：确认加载后，将用本次对当前磁盘重新分析的结果和恢复的选择一次性替换当前计划与选择，并清空旧撤销栈、旧导出结果与旧预览。"
            ]
            if self._plan is not None and self._choices:
                warn_parts.append(f"注意：当前界面已有 {len(self._choices)} 项已选决策将被替换。")
            if fresh_plan.blocker_count > 0:
                warn_parts.append(
                    f"警告：新分析计划包含 {fresh_plan.blocker_count} 个阻断项，加载后仍禁止导出，无法通过历史方案绕过。"
                )
            ttk.Label(
                body,
                text="\n".join(warn_parts),
                style="Muted.TLabel",
                wraplength=720,
                justify="left",
            ).pack(anchor="w", pady=(0, 8))

            btn_row = ttk.Frame(body, style="Card.TFrame")
            btn_row.pack(fill="x")

            def _close_dlg() -> None:
                if self._active_load_dialog is dlg:
                    self._active_load_dialog = None
                try:
                    dlg.grab_release()
                except tk.TclError:
                    pass
                try:
                    if dlg.winfo_exists():
                        dlg.destroy()
                except tk.TclError:
                    pass

            def _on_cancel() -> None:
                result_box[0] = None
                _close_dlg()

            def _on_confirm() -> None:
                val = dir_var.get()
                if val not in (mmp.DIRECTION_DIRECT, mmp.DIRECTION_SWAPPED, mmp.DIRECTION_INSPECT_ONLY):
                    return
                result_box[0] = val
                _close_dlg()

            cancel_btn = ttk.Button(btn_row, text="取消", style="Small.TButton", command=_on_cancel)
            cancel_btn.pack(side="right", padx=(6, 0))
            confirm_btn = ttk.Button(btn_row, text="确认加载", style="Accent.TButton", command=_on_confirm)
            confirm_btn.pack(side="right")

            def _update_preview(*_args: Any) -> None:
                sel = dir_var.get()
                preview_txt.configure(state="normal")
                preview_txt.delete("1.0", "end")
                if sel not in (mmp.DIRECTION_DIRECT, mmp.DIRECTION_SWAPPED, mmp.DIRECTION_INSPECT_ONLY):
                    confirm_btn.configure(state="disabled")
                    preview_txt.insert(
                        "1.0",
                        "请在上方明确选择原方案 Mod A / Mod B 与当前 Mod A / Mod B 的对应方向，或选择「仅查看不恢复」。\n"
                        f"（参考文件摘要重合：正向 A→A {dir_res.direct_file_matches[0]}/{dir_res.saved_a_count}、"
                        f"B→B {dir_res.direct_file_matches[1]}/{dir_res.saved_b_count}；"
                        f"对调 A→B {dir_res.swapped_file_matches[0]}/{dir_res.saved_a_count}、"
                        f"B→A {dir_res.swapped_file_matches[1]}/{dir_res.saved_b_count}）",
                    )
                    preview_txt.configure(state="disabled")
                    return
                confirm_btn.configure(state="normal")
                rep = mmp.match_merge_plan(loaded, fresh_plan, direction=sel)
                lines = [
                    rep.summary_text(),
                    f"当前新分析结果：自动合并 {rep.current_auto_count} 项 · 冲突 {rep.current_conflict_count} 项 · "
                    f"加载后待解决 {rep.unresolved_count()} 项 · 阻断 {rep.current_blocker_count} 项",
                ]
                if rep.notices:
                    lines.append("")
                    lines.extend(f"• {n}" for n in rep.notices)
                changed_list = [e for e in rep.current_entries if e.status == mmp.REUSE_CHANGED]
                if changed_list:
                    lines.append(f"\n需重新确认的内容变化（共 {len(changed_list)} 项）：")
                    for e in changed_list[:6]:
                        hist = e.historical_choice or "未选"
                        lines.append(f"  - [{e.rel_path}] {e.object_label} / {e.field_label}（曾选 {hist}）：{e.reason}")
                    if len(changed_list) > 6:
                        lines.append(f"  …其余 {len(changed_list) - 6} 项可在加载后的复用报告中查看")
                if rep.obsolete_entries:
                    lines.append(f"\n已失效历史冲突（共 {len(rep.obsolete_entries)} 项，不会写回当前选择）：")
                    for e in rep.obsolete_entries[:6]:
                        hist = e.historical_choice or "未选"
                        lines.append(f"  - [{e.rel_path}] {e.object_label} / {e.field_label}（曾选 {hist}）：{e.reason}")
                    if len(rep.obsolete_entries) > 6:
                        lines.append(f"  …其余 {len(rep.obsolete_entries) - 6} 项可在复用报告中查看")
                preview_txt.insert("1.0", "\n".join(lines))
                preview_txt.configure(state="disabled")

            for val, lbl in (
                (mmp.DIRECTION_DIRECT, "原 Mod A → 当前 Mod A，原 Mod B → 当前 Mod B（正向）"),
                (mmp.DIRECTION_SWAPPED, "原 Mod A → 当前 Mod B，原 Mod B → 当前 Mod A（对调，自动反转 A↔B，BASE 保持）"),
                (mmp.DIRECTION_INSPECT_ONLY, "仅查看不恢复（加载新分析与复用报告，但不自动恢复任何选择）"),
            ):
                ttk.Radiobutton(
                    radio_frame,
                    text=lbl,
                    variable=dir_var,
                    value=val,
                    command=_update_preview,
                ).pack(anchor="w", pady=2)

            _update_preview()
            dlg.protocol("WM_DELETE_WINDOW", _on_cancel)
            dlg.grab_set()
            dlg.wait_window()
            return result_box[0]
        finally:
            if self._active_load_dialog is dlg:
                self._active_load_dialog = None
            try:
                dlg.grab_release()
            except tk.TclError:
                pass
            try:
                if dlg.winfo_exists():
                    dlg.destroy()
            except tk.TclError:
                pass

    def open_reuse_report_dialog(self) -> tk.Toplevel | None:
        """Open (or raise & refresh) the live Reuse Report window."""
        if self._reuse_report is None:
            return None
        if self._reuse_report_win is not None:
            try:
                if self._reuse_report_win.winfo_exists():
                    self._refresh_reuse_report_dialog()
                    self._reuse_report_win.lift()
                    return self._reuse_report_win
            except tk.TclError:
                self._reuse_report_win = None
                self._reuse_report_widgets = {}

        win = tk.Toplevel(self)
        self._reuse_report_win = win
        win.title("合并方案复用报告")
        win.geometry("960x640")
        win.transient(self.winfo_toplevel())

        def _on_close() -> None:
            self._close_reuse_report_win()

        win.protocol("WM_DELETE_WINDOW", _on_close)

        body = ttk.Frame(win, style="Card.TFrame", padding=10)
        body.pack(fill="both", expand=True)

        summary_lbl = ttk.Label(body, text="", style="SectionTitle.TLabel", wraplength=920, justify="left")
        summary_lbl.pack(anchor="w", pady=(0, 4))
        notice_lbl = ttk.Label(body, text="", style="Muted.TLabel", wraplength=920, justify="left")
        notice_lbl.pack(anchor="w", pady=(0, 6))

        fbar = ttk.Frame(body, style="Card.TFrame")
        fbar.pack(fill="x", pady=(0, 6))
        ttk.Label(fbar, text="筛选当前冲突：", style="Card.TLabel").pack(side="left")
        filter_var = tk.StringVar(value="全部项")
        filter_combo = ttk.Combobox(
            fbar,
            textvariable=filter_var,
            values=("全部项", "已恢复", "内容变化", "历史未选", "新增", "待确认"),
            state="readonly",
            width=12,
        )
        filter_combo.pack(side="left", padx=(6, 12))
        live_lbl = ttk.Label(fbar, text="", style="Card.TLabel")
        live_lbl.pack(side="right")

        paned = ttk.PanedWindow(body, orient="vertical")
        paned.pack(fill="both", expand=True)

        cur_frame = ttk.Frame(paned, style="Section.TFrame", padding=6)
        paned.add(cur_frame, weight=3)
        ttk.Label(cur_frame, text="当前冲突复用明细（双击可定位到主表）", style="SectionTitle.TLabel").pack(anchor="w", pady=(0, 4))
        cur_cols = ("file", "obj", "field", "status", "hist", "cur", "diffs", "reason")
        cur_wrap = ScrolledTreeview(cur_frame, columns=cur_cols, show="headings", selectmode="browse")
        cur_wrap.pack(fill="both", expand=True)
        cur_tree = cur_wrap.tree
        for cid, txt, w in (
            ("file", "文件", 150),
            ("obj", "原始对象", 150),
            ("field", "字段", 90),
            ("status", "复用状态", 78),
            ("hist", "历史选择", 68),
            ("cur", "当前选择", 68),
            ("diffs", "差异来源", 82),
            ("reason", "说明", 230),
        ):
            cur_tree.heading(cid, text=txt, anchor="w")
            cur_tree.column(cid, width=w, minwidth=55, stretch=(cid in ("file", "obj", "reason")))

        obs_frame = ttk.Frame(paned, style="Section.TFrame", padding=6)
        paned.add(obs_frame, weight=2)
        obs_title_lbl = ttk.Label(
            obs_frame,
            text="已失效历史冲突（仅作核对展示，不会写回当前选择）",
            style="SectionTitle.TLabel",
        )
        obs_title_lbl.pack(anchor="w", pady=(0, 4))
        obs_cols = ("file", "obj", "field", "hist", "reason")
        obs_wrap = ScrolledTreeview(obs_frame, columns=obs_cols, show="headings", selectmode="browse")
        obs_wrap.pack(fill="both", expand=True)
        obs_tree = obs_wrap.tree
        for cid, txt, w in (
            ("file", "文件", 170),
            ("obj", "历史对象", 180),
            ("field", "字段", 100),
            ("hist", "历史选择", 75),
            ("reason", "失效原因", 360),
        ):
            obs_tree.heading(cid, text=txt, anchor="w")
            obs_tree.column(cid, width=w, minwidth=60, stretch=(cid in ("file", "obj", "reason")))

        def _jump_to_main(_event=None) -> None:
            sel = cur_tree.selection()
            if not sel:
                return
            cid_target = sel[0]
            self._selected_file_filter = None
            self._reuse_filter_var.set("全部项")
            self._only_conflicts_var.set(False)
            self._keyword_var.set("")
            self._refresh_item_tree()
            if self.item_tree.exists(cid_target):
                self.item_tree.selection_set(cid_target)
                self.item_tree.see(cid_target)
                self._on_item_select()

        cur_tree.bind("<Double-1>", _jump_to_main)
        filter_combo.bind("<<ComboboxSelected>>", lambda _e: self._refresh_reuse_report_dialog())

        self._reuse_report_widgets = {
            "summary_lbl": summary_lbl,
            "notice_lbl": notice_lbl,
            "live_lbl": live_lbl,
            "filter_var": filter_var,
            "cur_tree": cur_tree,
            "obs_tree": obs_tree,
            "obs_title_lbl": obs_title_lbl,
        }
        self._refresh_reuse_report_dialog()
        return win

    def _refresh_reuse_report_dialog(self) -> None:
        win = self._reuse_report_win
        rep = self._reuse_report
        if win is None or rep is None:
            return
        try:
            if not win.winfo_exists():
                self._reuse_report_win = None
                self._reuse_report_widgets = {}
                return
        except tk.TclError:
            self._reuse_report_win = None
            self._reuse_report_widgets = {}
            return

        w = self._reuse_report_widgets
        w["summary_lbl"].configure(text=rep.summary_text(self._choices))
        n_lines = [rep.direction_result.reason, *rep.notices]
        w["notice_lbl"].configure(text="  |  ".join(n_lines))

        unres = self._plan.unresolved_count(self._choices) if self._plan is not None else rep.unresolved_count(self._choices)
        chosen_now = sum(1 for cid in (self._plan.conflicts if self._plan is not None else {}) if mmpf.is_valid_choice(self._choices.get(cid)))
        blk_now = self._plan.blocker_count if self._plan is not None else rep.current_blocker_count
        w["live_lbl"].configure(text=f"实时状态：已选 {chosen_now}/{rep.current_conflict_count} · 待解决 {unres} · 阻断 {blk_now}")

        mode = self._REUSE_FILTER_MAP.get(w["filter_var"].get(), "all")
        cur_tree: ttk.Treeview = w["cur_tree"]
        cur_tree.delete(*cur_tree.get_children())
        for e in rep.filter_current_entries(mode, self._choices):
            cur_ch = self._choices.get(e.conflict_id) or "（待选）"
            hist_ch = e.historical_choice or "未选"
            diff_s = "、".join(e.diff_sides) if e.diff_sides else "—"
            st_lbl = self._REUSE_STATUS_LABELS.get(e.status, e.status)
            cur_tree.insert(
                "",
                "end",
                iid=e.conflict_id,
                values=(e.rel_path, e.object_label, e.field_label, st_lbl, hist_ch, cur_ch, diff_s, e.reason),
            )

        obs_tree: ttk.Treeview = w["obs_tree"]
        obs_tree.delete(*obs_tree.get_children())
        w["obs_title_lbl"].configure(
            text=f"已失效历史冲突（共 {rep.obsolete_count} 项，仅作核对展示，不会写回当前选择）"
        )
        for idx, e in enumerate(rep.obsolete_entries):
            obs_tree.insert(
                "",
                "end",
                iid=f"obs:{idx}",
                values=(e.rel_path, e.object_label, e.field_label, e.historical_choice or "未选", e.reason),
            )

    # ------------------------------------------------------------------ Phase 3H: Preflight Verification & Issue Locator
    _PREFLIGHT_SEV_FILTER_MAP: dict[str, tuple[str, ...] | None] = {
        "全部": None,
        "仅阻断": (mmpf.SEV_BLOCKER,),
        "仅错误": (mmpf.SEV_ERROR,),
        "仅待解决": (mmpf.SEV_UNRESOLVED,),
        "仅警告": (mmpf.SEV_WARNING,),
    }
    _PREVIEW_ACTION_FILTER_MAP: dict[str, tuple[str, ...] | None] = {
        "全部": None,
        "仅写出": (mmpv.ACTION_ADDED, mmpv.ACTION_MODIFIED),
        "仅新增": (mmpv.ACTION_ADDED,),
        "仅修改": (mmpv.ACTION_MODIFIED,),
        "仅省略": (mmpv.ACTION_REVERTED, mmpv.ACTION_DROPPED),
        "仅恢复原版": (mmpv.ACTION_REVERTED,),
        "仅放弃新增": (mmpv.ACTION_DROPPED,),
        "仅未变": (mmpv.ACTION_UNCHANGED,),
    }

    def _on_preflight_button_click(self) -> None:
        if self._preflighting:
            self.cancel_preflight()
        else:
            self.start_preflight(run_async=True, open_dialog=True)

    def _close_preflight_candidate_win(self) -> None:
        win = self._preflight_candidate_win
        self._preflight_candidate_win = None
        if win is not None:
            try:
                if win.winfo_exists():
                    win.destroy()
            except tk.TclError:
                pass

    def _close_preflight_report_win(self) -> None:
        win = self._preflight_report_win
        self._preflight_report_win = None
        self._preflight_report_widgets = {}
        if win is not None:
            try:
                if win.winfo_exists():
                    win.destroy()
            except tk.TclError:
                pass

    def _clear_preflight_state(self, *, close_window: bool = False) -> None:
        self._preflight_report = None
        self._preflight_stale = False
        self._preflight_open_dialog_pending = False
        self._saved_filter_state = None
        if self._restore_filter_btn.winfo_manager():
            self._restore_filter_btn.pack_forget()
        self._close_preflight_candidate_win()
        if close_window:
            self._close_preflight_report_win()
        else:
            self._refresh_preflight_report_dialog()
        self._refresh_preflight_banner()

    def _mark_preflight_stale(self) -> None:
        if self._preflight_report is not None:
            self._preflight_stale = True
            self._close_preflight_candidate_win()
            self._refresh_preflight_banner()
            self._refresh_preflight_report_dialog()

    def _refresh_preflight_banner(self) -> None:
        rep = self._preflight_report
        if rep is None:
            if self._preflight_bar.winfo_manager():
                self._preflight_bar.pack_forget()
            return
        if self._preflight_stale:
            txt = f"预检结果已过期（选择已变更，旧定位已失效）：原状态为「{rep.status_label}」，请点击「预检」重新核验。"
            fg = self.palette.get("modified", self.palette.get("fg", "#e5c07b"))
        elif rep.status == mmpf.STATUS_PASSED:
            txt = f"预检：{rep.summary_text}"
            fg = self.palette.get("added", self.palette.get("fg", "#98c379"))
        elif rep.status == mmpf.STATUS_PASSED_WITH_WARNINGS:
            txt = f"预检：{rep.summary_text}"
            fg = self.palette.get("modified", self.palette.get("fg", "#e5c07b"))
        else:
            txt = f"预检未通过（{rep.status_label}）：{rep.summary_text}"
            fg = self.palette.get("danger", self.palette.get("fg", "#e06c75"))
        self._preflight_banner_lbl.configure(text=txt, foreground=fg)
        if not self._preflight_bar.winfo_manager():
            self._preflight_bar.pack(fill="x", anchor="w", pady=(3, 0))

    def cancel_preflight(self) -> bool:
        """Safely cancel an in-flight background preflight without disturbing plan or choices."""
        was_running = self._preflighting
        if self._preflight_cancel_event is not None:
            self._preflight_cancel_event.set()
            self._preflight_cancel_event = None
        self._preflight_gen += 1
        self._preflighting = False
        self._preflight_open_dialog_pending = False
        self._cancel_preflight_poll()
        self._sync_busy_controls()
        if was_running:
            if self._preflight_report is not None:
                self._preflight_stale = True
                self._close_preflight_candidate_win()
                self._refresh_preflight_banner()
                self._refresh_preflight_report_dialog()
            self._set_status("已取消导出前预检。")
        return was_running

    def start_preflight(
        self,
        *,
        run_async: bool = True,
        open_dialog: bool = True,
    ) -> bool:
        """Run read-only in-memory preflight verification on current plan & choices snapshot."""
        if self._is_busy():
            return False
        if self._plan is None:
            messagebox.showinfo("提示", "当前没有有效的合并分析计划，请先选择 Mod A/B 并点击「分析」。", parent=self)
            return False

        plan = self._plan
        choices_snap = dict(self._choices)
        romfs_arg = self._romfs_dir
        snap_key = mmpf.compute_preflight_snapshot_key(plan, choices_snap)

        if self._preflight_report is not None:
            self._preflight_stale = True
            self._close_preflight_candidate_win()
            self._refresh_preflight_banner()
            self._refresh_preflight_report_dialog()

        if not run_async:
            try:
                rep = mmpf.preflight_merge(plan, choices_snap, romfs_root=romfs_arg)
            except mm.MergeCancelledError as exc:
                self._set_status(str(exc))
                return False
            self._apply_preflight_report(rep, snap_key, open_dialog=open_dialog)
            return True

        self._preflight_gen += 1
        gen = self._preflight_gen
        cancel_ev = threading.Event()
        self._preflight_cancel_event = cancel_ev
        self._preflighting = True
        self._preflight_open_dialog_pending = open_dialog
        self._sync_busy_controls()
        self._set_status("正在后台执行导出前预检（纯内存校验，不写入任何目录）…")

        def worker() -> None:
            try:
                rep = mmpf.preflight_merge(
                    plan,
                    choices_snap,
                    romfs_root=romfs_arg,
                    cancel_event=cancel_ev,
                )
                self._preflight_queue.put((gen, snap_key, rep, None))
            except Exception as exc:
                self._preflight_queue.put((gen, snap_key, None, exc))

        threading.Thread(target=worker, daemon=True).start()
        self._cancel_preflight_poll()
        self._preflight_poll_after_id = self.after(40, self._poll_preflight_worker)
        return True

    def _poll_preflight_worker(self) -> None:
        self._preflight_poll_after_id = None
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return

        drained: list[tuple[int, str, mmpf.PreflightReport | None, Exception | None]] = []
        while True:
            try:
                drained.append(self._preflight_queue.get_nowait())
            except queue.Empty:
                break

        matched: tuple[int, str, mmpf.PreflightReport | None, Exception | None] | None = None
        for entry in drained:
            if entry[0] == self._preflight_gen:
                matched = entry

        if matched is None:
            if self._preflighting:
                self._preflight_poll_after_id = self.after(40, self._poll_preflight_worker)
            return

        _gen, snap_key, rep, err = matched
        open_dlg = self._preflight_open_dialog_pending
        self._preflight_open_dialog_pending = False
        self._preflighting = False
        self._preflight_cancel_event = None
        self._sync_busy_controls()

        if err is not None:
            if isinstance(err, mm.MergeCancelledError):
                if self._preflight_report is not None:
                    self._preflight_stale = True
                    self._refresh_preflight_banner()
                    self._refresh_preflight_report_dialog()
                self._set_status(str(err))
                return
            self._clear_preflight_state(close_window=False)
            self._set_status(f"导出前预检异常：{err}")
            messagebox.showerror("导出前预检失败", str(err), parent=self)
            return

        assert rep is not None
        self._apply_preflight_report(rep, snap_key, open_dialog=open_dlg)

    def _apply_preflight_report(
        self,
        rep: mmpf.PreflightReport,
        expected_snap_key: str,
        *,
        open_dialog: bool,
    ) -> None:
        cur_snap = mmpf.compute_preflight_snapshot_key(self._plan, self._choices)
        if cur_snap != expected_snap_key or cur_snap != rep.snapshot_key:
            # Snapshot changed while worker was finishing — drop stale result silently.
            return
        self._preflight_report = rep
        self._preflight_stale = False
        self._refresh_preflight_banner()
        self._sync_busy_controls()
        self._set_status(f"预检完成：{rep.summary_text}")
        if open_dialog:
            self.open_preflight_report_dialog()
        else:
            self._refresh_preflight_report_dialog()

    def _copy_text_to_clipboard(self, text: str, notice: str) -> None:
        try:
            self.clipboard_clear()
            self.clipboard_append(text)
            self._set_status(notice)
        except tk.TclError:
            self._set_status("当前环境无法写入剪贴板。")

    def restore_saved_filters(self) -> bool:
        """Restore the original tree/table filters saved before issue localization."""
        saved = self._saved_filter_state
        if saved is None:
            return False
        self._saved_filter_state = None
        if self._restore_filter_btn.winfo_manager():
            self._restore_filter_btn.pack_forget()
        self._selected_file_filter = saved["file_filter"]
        self._only_conflicts_var.set(bool(saved["only_conflicts"]))
        self._reuse_filter_var.set(str(saved["reuse_filter"]))
        self._keyword_var.set(str(saved["keyword"]))
        target_f_iid = self._selected_file_filter or self.ALL_FILES_IID
        if self.file_tree.exists(target_f_iid):
            self.file_tree.selection_set(target_f_iid)
            self.file_tree.see(target_f_iid)
        self._refresh_item_tree()
        self._set_status("已恢复定位前的原始筛选条件。")
        return True

    def _save_filter_state_once(self) -> None:
        if self._saved_filter_state is None:
            self._saved_filter_state = {
                "file_filter": self._selected_file_filter,
                "only_conflicts": self._only_conflicts_var.get(),
                "keyword": self._keyword_var.get(),
                "reuse_filter": self._reuse_filter_var.get(),
            }

    def _relax_filters_for_target(
        self,
        *,
        need_all_files: bool = False,
        need_non_conflict: bool = False,
        target_iid: str | None = None,
    ) -> bool:
        relaxed = False
        file_filter = self._selected_file_filter
        if need_all_files and file_filter is not None:
            self._save_filter_state_once()
            self._selected_file_filter = None
            if self.file_tree.exists(self.ALL_FILES_IID):
                self.file_tree.selection_set(self.ALL_FILES_IID)
                self.file_tree.see(self.ALL_FILES_IID)
            relaxed = True
        if need_non_conflict and self._only_conflicts_var.get():
            self._save_filter_state_once()
            self._only_conflicts_var.set(False)
            relaxed = True
        if self._keyword_var.get().strip():
            self._save_filter_state_once()
            self._keyword_var.set("")
            relaxed = True
        if self._reuse_filter_var.get() != "全部项":
            self._save_filter_state_once()
            self._reuse_filter_var.set("全部项")
            relaxed = True
        if relaxed:
            if not self._restore_filter_btn.winfo_manager():
                self._restore_filter_btn.pack(side="right", padx=(0, 8))
            self._refresh_item_tree()
        elif target_iid is not None and not self.item_tree.exists(target_iid):
            if self._selected_file_filter is not None:
                self._save_filter_state_once()
                self._selected_file_filter = None
                if self.file_tree.exists(self.ALL_FILES_IID):
                    self.file_tree.selection_set(self.ALL_FILES_IID)
                    self.file_tree.see(self.ALL_FILES_IID)
                relaxed = True
            if self._only_conflicts_var.get():
                self._save_filter_state_once()
                self._only_conflicts_var.set(False)
                relaxed = True
            if relaxed:
                if not self._restore_filter_btn.winfo_manager():
                    self._restore_filter_btn.pack(side="right", padx=(0, 8))
                self._refresh_item_tree()
        return relaxed

    def _jump_to_item_iid(self, target_iid: str, *, need_non_conflict: bool = False, extra_note: str = "") -> bool:
        target_rel: str | None = None
        if self._plan is not None and target_iid in self._plan.conflicts:
            target_rel = self._plan.conflicts[target_iid].rel_path
        else:
            for it in self._effective_items:
                if (it.conflict_id or it.item_id) == target_iid:
                    target_rel = it.rel_path
                    break

        need_refresh = False
        relaxed = False
        if target_rel and self.file_tree.exists(target_rel):
            if self._selected_file_filter != target_rel:
                self._save_filter_state_once()
                self._selected_file_filter = target_rel
                self.file_tree.selection_set(target_rel)
                self.file_tree.see(target_rel)
                relaxed = True
                need_refresh = True
        elif not self.item_tree.exists(target_iid) and self._selected_file_filter is not None:
            self._save_filter_state_once()
            self._selected_file_filter = None
            if self.file_tree.exists(self.ALL_FILES_IID):
                self.file_tree.selection_set(self.ALL_FILES_IID)
                self.file_tree.see(self.ALL_FILES_IID)
            relaxed = True
            need_refresh = True

        if need_refresh:
            self._refresh_item_tree()

        if not self.item_tree.exists(target_iid):
            sub_relaxed = self._relax_filters_for_target(
                need_all_files=True,
                need_non_conflict=need_non_conflict,
                target_iid=target_iid,
            )
            relaxed = relaxed or sub_relaxed
        if relaxed and not self._restore_filter_btn.winfo_manager():
            self._restore_filter_btn.pack(side="right", padx=(0, 8))
        if not self.item_tree.exists(target_iid):
            return False
        if target_rel and self.file_tree.exists(target_rel):
            self.file_tree.selection_set(target_rel)
            self.file_tree.see(target_rel)
        self.item_tree.selection_set(target_iid)
        self.item_tree.focus(target_iid)
        self.item_tree.see(target_iid)
        self._on_item_select()
        try:
            self.detail_text.see("1.0")
        except tk.TclError:
            pass
        if extra_note:
            self._set_status(extra_note)
        return True

    def _prompt_preflight_candidate_picker(
        self,
        issue: mmpf.PreflightIssue,
        candidates: list[str],
    ) -> str | None:
        assert self._plan is not None
        self._close_preflight_candidate_win()
        win = tk.Toplevel(self)
        self._preflight_candidate_win = win
        win.title("选择要定位的冲突候选")
        win.geometry("760x360")
        win.transient(self.winfo_toplevel())

        chosen_box: list[str | None] = [None]

        body = ttk.Frame(win, style="Card.TFrame", padding=10)
        body.pack(fill="both", expand=True)
        ttk.Label(
            body,
            text=f"该问题关联了 {len(candidates)} 个可改选冲突，请明确选择一个进行定位（不会自动猜第一个）：",
            style="SectionTitle.TLabel",
            wraplength=720,
            justify="left",
        ).pack(anchor="w", pady=(0, 4))
        ttk.Label(
            body,
            text=f"问题：{issue.rel_path} — {mm.format_value_short(issue.reason, 120)}",
            style="Muted.TLabel",
            wraplength=720,
            justify="left",
        ).pack(anchor="w", pady=(0, 6))

        cols = ("file", "obj", "field", "choice")
        c_wrap = ScrolledTreeview(body, columns=cols, show="headings", selectmode="browse")
        c_wrap.pack(fill="both", expand=True)
        c_tree = c_wrap.tree
        for col_id, txt, w in (
            ("file", "文件", 190),
            ("obj", "对象", 230),
            ("field", "字段", 180),
            ("choice", "当前选择", 90),
        ):
            c_tree.heading(col_id, text=txt, anchor="w")
            c_tree.column(col_id, width=w, minwidth=60, stretch=(col_id in ("file", "obj", "field")))

        for cid in candidates:
            it = self._plan.conflicts[cid]
            ch = self._choices.get(cid)
            ch_lbl = ch if mmpf.is_valid_choice(ch) else "未选"
            c_tree.insert(
                "",
                "end",
                iid=cid,
                values=(it.rel_path, it.row_display or it.row_key, it.field_display or it.field, ch_lbl),
            )

        btn_row = ttk.Frame(body, style="Card.TFrame")
        btn_row.pack(fill="x", pady=(8, 0))

        def _confirm(_e=None) -> None:
            sel = c_tree.selection()
            if not sel:
                return
            chosen_box[0] = sel[0]
            win.destroy()

        def _cancel() -> None:
            win.destroy()

        ttk.Button(btn_row, text="定位所选冲突", style="Accent.TButton", command=_confirm).pack(side="right")
        ttk.Button(btn_row, text="取消", style="Small.TButton", command=_cancel).pack(side="right", padx=(0, 8))
        c_tree.bind("<Double-1>", _confirm)
        win.protocol("WM_DELETE_WINDOW", _cancel)
        win.grab_set()
        self.wait_window(win)
        self._preflight_candidate_win = None
        return chosen_box[0]

    def locate_preflight_issue(
        self,
        issue: mmpf.PreflightIssue,
        *,
        candidate_picker_cb: Callable[[mmpf.PreflightIssue, list[str]], str | None] | None = None,
    ) -> dict[str, Any]:
        """Locate a preflight issue in the main tree/table without altering choices, undo stack, or plan."""
        plan = self._plan
        rep = self._preflight_report
        if plan is None or rep is None:
            return {"located": False, "mode": "no_plan", "message": "当前无有效预检报告。"}
        cur_snap = mmpf.compute_preflight_snapshot_key(plan, self._choices)
        if self._preflight_stale or cur_snap != rep.snapshot_key:
            msg = "当前预检报告已过期（选择或计划已变更），旧定位已失效。请重新执行「预检」。"
            messagebox.showinfo("预检报告已过期", msg, parent=self)
            return {"located": False, "mode": "stale", "message": msg}

        valid_cids = [cid for cid in issue.candidate_conflict_ids if cid in plan.conflicts]
        if len(valid_cids) > 1:
            if candidate_picker_cb is not None:
                picked = candidate_picker_cb(issue, valid_cids)
            else:
                picked = self._prompt_preflight_candidate_picker(issue, valid_cids)
            if not picked or picked not in valid_cids:
                return {"located": False, "mode": "cancelled_multi", "candidates": tuple(valid_cids)}
            note = f"已从 {len(valid_cids)} 个候选中定位至：{picked}"
            if issue.inherited_source:
                note = f"原版继承引用（来源 {issue.rel_path}）：已定位至可改选定义冲突。"
            ok = self._jump_to_item_iid(picked, need_non_conflict=False, extra_note=note)
            return {"located": ok, "mode": "conflict", "conflict_id": picked, "candidates": tuple(valid_cids)}

        if len(valid_cids) == 1:
            cid = valid_cids[0]
            note = f"已定位相关冲突：{plan.conflicts[cid].rel_path} [{plan.conflicts[cid].field_display}]"
            if issue.inherited_source:
                note = f"原版继承引用（实际出错文件 {issue.rel_path}）：已定位至可改选的定义冲突。"
            ok = self._jump_to_item_iid(cid, need_non_conflict=False, extra_note=note)
            return {"located": ok, "mode": "conflict", "conflict_id": cid}

        # Plan blocker item localization
        for biid in issue.candidate_item_ids:
            if any(it.item_id == biid for it in self._effective_items):
                ok = self._jump_to_item_iid(
                    biid,
                    need_non_conflict=True,
                    extra_note=f"已定位阻断项：{issue.rel_path}",
                )
                return {"located": ok, "mode": "blocker", "item_id": biid}

        # File-level fallback (only when file actually exists in file_tree; never fabricate missing rows)
        file_rel = issue.locate_file_path if issue.drift_source else (issue.locate_file_path or issue.rel_path)
        if file_rel and self.file_tree.exists(file_rel):
            if self._selected_file_filter != file_rel:
                self._save_filter_state_once()
                self._selected_file_filter = file_rel
                if not self._restore_filter_btn.winfo_manager():
                    self._restore_filter_btn.pack(side="right", padx=(0, 8))
            self.file_tree.selection_set(file_rel)
            self.file_tree.see(file_rel)
            self._refresh_item_tree()
            msg = f"该问题无对应冲突行，已定位至文件：{file_rel}（原因：{issue.reason}）"
            self._set_status(msg)
            return {"located": True, "mode": "file", "rel_path": file_rel, "message": msg}

        # Unmapped / inherited file not present in plan.files: never fabricate a row
        detail = issue.format_detail_text()
        self._set_status(f"无对应可跳转行：{issue.rel_path or '计划层'}（{issue.category}）")
        messagebox.showinfo("无对应可跳转行", detail, parent=self)
        return {"located": False, "mode": "unmapped", "rel_path": issue.rel_path, "message": detail}

    def _prompt_preview_conflict_picker(
        self,
        entry: mmpv.PreviewFileEntry,
        candidates: list[str],
    ) -> str | None:
        assert self._plan is not None
        self._close_preflight_candidate_win()
        win = tk.Toplevel(self)
        self._preflight_candidate_win = win
        win.title("选择要定位的冲突决策")
        win.geometry("760x360")
        win.transient(self.winfo_toplevel())

        chosen_box: list[str | None] = [None]

        body = ttk.Frame(win, style="Card.TFrame", padding=10)
        body.pack(fill="both", expand=True)
        ttk.Label(
            body,
            text=f"文件 {entry.rel_path} 关联了 {len(candidates)} 个冲突决策，请明确选择一个进行定位（不会自动猜第一个）：",
            style="SectionTitle.TLabel",
            wraplength=720,
            justify="left",
        ).pack(anchor="w", pady=(0, 6))

        cols = ("obj", "field", "choice", "reason")
        c_wrap = ScrolledTreeview(body, columns=cols, show="headings", selectmode="browse")
        c_wrap.pack(fill="both", expand=True)
        c_tree = c_wrap.tree
        for col_id, txt, w in (
            ("obj", "对象", 220),
            ("field", "字段", 160),
            ("choice", "当前选择", 90),
            ("reason", "说明", 230),
        ):
            c_tree.heading(col_id, text=txt, anchor="w")
            c_tree.column(col_id, width=w, minwidth=60, stretch=(col_id in ("obj", "field", "reason")))

        for cid in candidates:
            it = self._plan.conflicts[cid]
            ch = self._choices.get(cid)
            ch_lbl = ch if mmpf.is_valid_choice(ch) else "未选"
            c_tree.insert(
                "",
                "end",
                iid=cid,
                values=(
                    it.row_display or it.row_key,
                    it.field_display or it.field,
                    ch_lbl,
                    mm.format_value_short(it.reason, 80),
                ),
            )

        btn_row = ttk.Frame(body, style="Card.TFrame")
        btn_row.pack(fill="x", pady=(8, 0))

        def _confirm(_e=None) -> None:
            sel = c_tree.selection()
            if not sel:
                return
            chosen_box[0] = sel[0]
            win.destroy()

        def _cancel() -> None:
            win.destroy()

        ttk.Button(btn_row, text="定位所选冲突", style="Accent.TButton", command=_confirm).pack(side="right")
        ttk.Button(btn_row, text="取消", style="Small.TButton", command=_cancel).pack(side="right", padx=(0, 8))
        c_tree.bind("<Double-1>", _confirm)
        win.protocol("WM_DELETE_WINDOW", _cancel)
        win.grab_set()
        self.wait_window(win)
        self._preflight_candidate_win = None
        return chosen_box[0]

    def _is_preflight_report_fresh(self) -> bool:
        """Return True iff the current preflight report matches the live plan/choices snapshot."""
        plan = self._plan
        rep = self._preflight_report
        if plan is None or rep is None or self._preflight_stale:
            return False
        cur_snap = mmpf.compute_preflight_snapshot_key(plan, self._choices)
        if cur_snap != rep.snapshot_key:
            return False
        pv = rep.final_diff_preview
        if pv is not None and cur_snap != pv.snapshot_key:
            return False
        return True

    def _check_fresh_preview(self) -> tuple[mmpv.FinalDiffPreviewSnapshot | None, dict[str, Any] | None]:
        plan = self._plan
        rep = self._preflight_report
        if plan is None or rep is None:
            return None, {"located": False, "mode": "no_plan", "message": "当前无有效预检报告。"}
        preview = rep.final_diff_preview
        if preview is None:
            return None, {"located": False, "mode": "no_preview", "message": "当前预检报告不包含最终差分快照。"}
        cur_snap = mmpf.compute_preflight_snapshot_key(plan, self._choices)
        if self._preflight_stale or cur_snap != rep.snapshot_key or cur_snap != preview.snapshot_key:
            msg = "当前最终差分预览已过期（选择或计划已变更），旧定位已失效。请重新执行「预检」。"
            messagebox.showinfo("最终差分已过期", msg, parent=self)
            return None, {"located": False, "mode": "stale", "message": msg}
        return preview, None

    def locate_preview_conflict(self, rel_path: str, conflict_id: str) -> dict[str, Any]:
        """Locate one specific conflict decision from a file in the final diff preview (read-only)."""
        return self.locate_preview_file(rel_path, conflict_id=conflict_id)

    def locate_preview_file(
        self,
        rel_path: str,
        *,
        conflict_id: str | None = None,
        candidate_picker_cb: Callable[[mmpv.PreviewFileEntry, list[str]], str | None] | None = None,
    ) -> dict[str, Any]:
        """Locate a preview file's conflict(s) in the main table without mutating choices/undo/plan."""
        preview, err = self._check_fresh_preview()
        if preview is None:
            return err or {"located": False, "mode": "no_preview"}
        assert self._plan is not None
        plan = self._plan
        entry = preview.get_file(rel_path)
        if entry is None:
            msg = f"最终差分快照中不存在文件：{rel_path}"
            messagebox.showinfo("无法定位", msg, parent=self)
            return {"located": False, "mode": "not_found", "rel_path": rel_path, "message": msg}

        valid_cids = [cid for cid in entry.conflict_ids if cid in plan.conflicts]
        if conflict_id is not None:
            if conflict_id not in valid_cids:
                msg = f"文件 {rel_path} 中不存在指定的冲突决策（可能为自动项或已失效）：{conflict_id}"
                self._set_status(msg)
                messagebox.showinfo("无对应冲突可定位", msg, parent=self)
                return {
                    "located": False,
                    "mode": "no_conflict",
                    "rel_path": rel_path,
                    "conflict_id": conflict_id,
                    "message": msg,
                }
            it = plan.conflicts[conflict_id]
            note = f"已从最终差分定位冲突：{rel_path} [{it.field_display or it.field}]"
            ok = self._jump_to_item_iid(conflict_id, need_non_conflict=False, extra_note=note)
            return {"located": ok, "mode": "conflict", "rel_path": rel_path, "conflict_id": conflict_id}

        if not valid_cids:
            if entry.unchanged:
                reason_txt = "该文件相对原版无变动，未进入合并冲突列表。"
            elif entry.auto_count > 0:
                reason_txt = f"该文件仅包含 {entry.auto_count} 项自动合并改动，无需要人工改选的冲突项。"
            else:
                reason_txt = "该文件没有关联的人工冲突决策。"
            msg = f"{rel_path}：{reason_txt}"
            self._set_status(msg)
            messagebox.showinfo("无对应冲突可定位", msg, parent=self)
            return {"located": False, "mode": "no_conflict", "rel_path": rel_path, "message": msg}

        if len(valid_cids) == 1:
            cid = valid_cids[0]
            it = plan.conflicts[cid]
            note = f"已从最终差分定位冲突：{rel_path} [{it.field_display or it.field}]"
            ok = self._jump_to_item_iid(cid, need_non_conflict=False, extra_note=note)
            return {"located": ok, "mode": "conflict", "rel_path": rel_path, "conflict_id": cid}

        # Multiple conflicts in same file: never guess the first one
        if candidate_picker_cb is not None:
            picked = candidate_picker_cb(entry, valid_cids)
        else:
            picked = self._prompt_preview_conflict_picker(entry, valid_cids)
        if not picked or picked not in valid_cids:
            return {
                "located": False,
                "mode": "cancelled_multi",
                "rel_path": rel_path,
                "candidates": tuple(valid_cids),
            }
        it = plan.conflicts[picked]
        note = f"已从 {len(valid_cids)} 个同文件冲突中定位：{rel_path} [{it.field_display or it.field}]"
        ok = self._jump_to_item_iid(picked, need_non_conflict=False, extra_note=note)
        return {
            "located": ok,
            "mode": "conflict",
            "rel_path": rel_path,
            "conflict_id": picked,
            "candidates": tuple(valid_cids),
        }

    def open_preflight_report_dialog(self, *, initial_tab: str | None = None) -> tk.Toplevel | None:
        """Open (or raise & refresh) the non-modal Preflight Report window."""
        if self._preflight_report is None:
            return None
        if self._preflight_report_win is not None:
            try:
                if self._preflight_report_win.winfo_exists():
                    self._refresh_preflight_report_dialog()
                    nb_existing = self._preflight_report_widgets.get("notebook")
                    if nb_existing is not None and initial_tab is not None:
                        tab_map = {"issues": 0, "preview": 1, "output": 2}
                        if initial_tab in tab_map:
                            nb_existing.select(tab_map[initial_tab])
                    self._preflight_report_win.lift()
                    return self._preflight_report_win
            except tk.TclError:
                self._preflight_report_win = None
                self._preflight_report_widgets = {}

        win = tk.Toplevel(self)
        self._preflight_report_win = win
        win.title("导出前预检报告")
        win.geometry("1120x740")
        win.transient(self.winfo_toplevel())

        def _on_close() -> None:
            self._close_preflight_report_win()

        win.protocol("WM_DELETE_WINDOW", _on_close)

        body = ttk.Frame(win, style="Card.TFrame", padding=10)
        body.pack(fill="both", expand=True)

        hdr_row = ttk.Frame(body, style="Card.TFrame")
        hdr_row.pack(fill="x", pady=(0, 4))
        status_lbl = ttk.Label(hdr_row, text="", style="SectionTitle.TLabel", wraplength=680, justify="left")
        status_lbl.pack(side="left", fill="x", expand=True, anchor="w")

        def _rerun_or_cancel() -> None:
            if self._preflighting:
                self.cancel_preflight()
            else:
                self.start_preflight(run_async=True, open_dialog=False)

        def _copy_all() -> None:
            if not self._is_preflight_report_fresh():
                self._set_status("当前预检报告已过期或无效，已拒绝复制旧报告。请重新执行「预检」。")
                return
            assert self._preflight_report is not None
            self._copy_text_to_clipboard(
                self._preflight_report.to_copyable_text(),
                "已复制完整预检报告到剪贴板。",
            )

        def _copy_filtered() -> None:
            if not self._is_preflight_report_fresh():
                self._set_status("当前预检报告已过期或无效，已拒绝复制旧明细。请重新执行「预检」。")
                return
            rep = self._preflight_report
            assert rep is not None
            filtered = self._get_filtered_preflight_issues()
            self._copy_text_to_clipboard(
                rep.to_copyable_text(filtered),
                f"已复制当前筛选结果（{len(filtered)} 条）到剪贴板。",
            )

        ttk.Button(hdr_row, text="关闭", style="Small.TButton", command=_on_close).pack(side="right", padx=(6, 0))
        copy_filtered_btn = ttk.Button(hdr_row, text="复制当前明细", style="Small.TButton", command=_copy_filtered)
        copy_filtered_btn.pack(side="right", padx=(6, 0))
        copy_all_btn = ttk.Button(hdr_row, text="复制报告", style="Small.TButton", command=_copy_all)
        copy_all_btn.pack(side="right", padx=(6, 0))
        rerun_btn = ttk.Button(hdr_row, text="重新预检", style="Accent.TButton", command=_rerun_or_cancel)
        rerun_btn.pack(side="right", padx=(6, 0))

        scope_lbl = ttk.Label(body, text=mmpf.SCOPE_NOTICE_TEXT, style="Muted.TLabel", wraplength=1080, justify="left")
        scope_lbl.pack(anchor="w", pady=(0, 4))
        totals_lbl = ttk.Label(body, text="", style="Card.TLabel", wraplength=1080, justify="left")
        totals_lbl.pack(anchor="w", pady=(0, 6))

        nb = ttk.Notebook(body)
        nb.pack(fill="both", expand=True)

        # Tab 0: Issues & locator
        tab_issues = ttk.Frame(nb, style="Card.TFrame", padding=6)
        nb.add(tab_issues, text="问题与警告明细")

        fbar = ttk.Frame(tab_issues, style="Card.TFrame")
        fbar.pack(fill="x", pady=(0, 6))
        ttk.Label(fbar, text="严重度：", style="Card.TLabel").pack(side="left")
        sev_var = tk.StringVar(value="全部")
        sev_combo = ttk.Combobox(
            fbar,
            textvariable=sev_var,
            values=("全部", "仅阻断", "仅错误", "仅待解决", "仅警告"),
            state="readonly",
            width=10,
        )
        sev_combo.pack(side="left", padx=(4, 10))
        ttk.Label(fbar, text="文件：", style="Card.TLabel").pack(side="left")
        file_var = tk.StringVar(value="（全部文件）")
        file_combo = ttk.Combobox(
            fbar,
            textvariable=file_var,
            values=("（全部文件）",),
            state="readonly",
            width=30,
        )
        file_combo.pack(side="left", padx=(4, 10))
        ttk.Label(fbar, text="关键词：", style="Card.TLabel").pack(side="left")
        kw_var = tk.StringVar(value="")
        kw_entry = ttk.Entry(fbar, textvariable=kw_var, width=22)
        kw_entry.pack(side="left", padx=(4, 10))
        filter_cnt_lbl = ttk.Label(fbar, text="显示 0 / 0 条", style="Muted.TLabel")
        filter_cnt_lbl.pack(side="right")

        split = ttk.PanedWindow(tab_issues, orient="vertical")
        split.pack(fill="both", expand=True)

        top_box = ttk.Frame(split, style="Section.TFrame", padding=4)
        split.add(top_box, weight=3)
        cols = ("sev", "stage", "cat", "file", "loc", "field", "ref", "cands", "reason")
        it_wrap = ScrolledTreeview(top_box, columns=cols, show="headings", selectmode="browse")
        it_wrap.pack(fill="both", expand=True)
        issue_tree = it_wrap.tree
        for cid, txt, w in (
            ("sev", "严重度", 68),
            ("stage", "阶段", 90),
            ("cat", "类别", 125),
            ("file", "文件", 170),
            ("loc", "表/组/对象", 160),
            ("field", "字段", 100),
            ("ref", "原始引用", 130),
            ("cands", "候选数", 56),
            ("reason", "原因摘要", 220),
        ):
            issue_tree.heading(cid, text=txt, anchor="w")
            issue_tree.column(cid, width=w, minwidth=45, stretch=(cid in ("file", "loc", "reason")))

        issue_tree.tag_configure("blocker", foreground=self.palette.get("danger", "#e06c75"))
        issue_tree.tag_configure("error", foreground=self.palette.get("danger", "#e06c75"))
        issue_tree.tag_configure("unresolved", foreground=self.palette.get("modified", "#e5c07b"))
        issue_tree.tag_configure("warning", foreground=self.palette.get("added", "#98c379"))

        act_row = ttk.Frame(top_box, style="Card.TFrame")
        act_row.pack(fill="x", pady=(4, 0))
        issue_by_iid: dict[str, mmpf.PreflightIssue] = {}

        def _selected_issue() -> mmpf.PreflightIssue | None:
            sel = issue_tree.selection()
            if not sel:
                return None
            return issue_by_iid.get(sel[0])

        def _do_locate(_e=None) -> None:
            iss = _selected_issue()
            if iss is not None:
                self.locate_preflight_issue(iss)

        def _copy_selected() -> None:
            if not self._is_preflight_report_fresh():
                self._set_status("当前预检报告已过期或无效，已拒绝复制旧问题明细。请重新执行「预检」。")
                return
            iss = _selected_issue()
            if iss is not None:
                self._copy_text_to_clipboard(iss.format_detail_text(), "已复制选中问题明细到剪贴板。")

        locate_btn = ttk.Button(act_row, text="定位到主表", style="Accent.TButton", command=_do_locate)
        locate_btn.pack(side="left")
        copy_selected_btn = ttk.Button(act_row, text="复制选中项", style="Small.TButton", command=_copy_selected)
        copy_selected_btn.pack(side="left", padx=(8, 0))
        ttk.Label(act_row, text="双击任意问题行也可定位（不修改选择、撤销栈或方案）", style="Muted.TLabel").pack(side="right")

        bot_box = ttk.Frame(split, style="Section.TFrame", padding=4)
        split.add(bot_box, weight=2)
        det_txt = tk.Text(bot_box, height=8, wrap="word", state="disabled")
        style_text_widget(det_txt, self.palette, ("TkFixedFont", 11))
        det_ysb = ttk.Scrollbar(bot_box, orient="vertical", command=det_txt.yview)
        det_txt.configure(yscrollcommand=det_ysb.set)
        det_txt.pack(side="left", fill="both", expand=True)
        det_ysb.pack(side="left", fill="y")

        def _on_iss_sel(_e=None) -> None:
            iss = _selected_issue()
            det_txt.configure(state="normal")
            det_txt.delete("1.0", "end")
            if iss is not None:
                det_txt.insert("1.0", iss.format_detail_text())
            else:
                det_txt.insert("1.0", "选择一条问题查看完整位置、原因、相关决策与建议。")
            det_txt.configure(state="disabled")

        issue_tree.bind("<<TreeviewSelect>>", _on_iss_sel)
        issue_tree.bind("<Double-1>", _do_locate)

        # Tab 1: Final diff preview (Phase 3J)
        tab_preview = ttk.Frame(nb, style="Card.TFrame", padding=6)
        nb.add(tab_preview, text="最终差分")

        pv_summary_lbl = ttk.Label(tab_preview, text="", style="SectionTitle.TLabel", wraplength=1060, justify="left")
        pv_summary_lbl.pack(anchor="w", pady=(0, 2))
        pv_scope_lbl = ttk.Label(tab_preview, text=mmpv.PREVIEW_SCOPE_NOTICE, style="Muted.TLabel", wraplength=1060, justify="left")
        pv_scope_lbl.pack(anchor="w", pady=(0, 6))

        pv_fbar = ttk.Frame(tab_preview, style="Card.TFrame")
        pv_fbar.pack(fill="x", pady=(0, 6))
        ttk.Label(pv_fbar, text="动作：", style="Card.TLabel").pack(side="left")
        pv_action_var = tk.StringVar(value="全部")
        pv_action_combo = ttk.Combobox(
            pv_fbar,
            textvariable=pv_action_var,
            values=tuple(self._PREVIEW_ACTION_FILTER_MAP.keys()),
            state="readonly",
            width=12,
        )
        pv_action_combo.pack(side="left", padx=(4, 10))
        pv_show_unch_var = tk.BooleanVar(value=False)
        pv_show_unch_chk = ttk.Checkbutton(
            pv_fbar,
            text="展开未变项 (0)",
            variable=pv_show_unch_var,
            command=lambda: self._refresh_preview_file_list(),
        )
        pv_show_unch_chk.pack(side="left", padx=(0, 10))
        ttk.Label(pv_fbar, text="搜索：", style="Card.TLabel").pack(side="left")
        pv_kw_var = tk.StringVar(value="")
        pv_kw_entry = ttk.Entry(pv_fbar, textvariable=pv_kw_var, width=26)
        pv_kw_entry.pack(side="left", padx=(4, 10))
        def _do_pv_copy_all() -> None:
            if not self._is_preflight_report_fresh() or self._preflight_report is None or self._preflight_report.final_diff_preview is None:
                self._set_status("当前最终差分预览已过期或无效，已拒绝复制。请重新执行「预检」。")
                return
            self._copy_text_to_clipboard(
                self._preflight_report.final_diff_preview.to_copyable_text(),
                "已复制最终差分预览到剪贴板。",
            )

        pv_copy_all_btn = ttk.Button(
            pv_fbar,
            text="复制最终差分",
            style="Small.TButton",
            command=_do_pv_copy_all,
        )
        pv_copy_all_btn.pack(side="right", padx=(6, 0))
        pv_filter_cnt_lbl = ttk.Label(pv_fbar, text="命中 0 / 0 项", style="Muted.TLabel")
        pv_filter_cnt_lbl.pack(side="right")

        pv_split = ttk.PanedWindow(tab_preview, orient="vertical")
        pv_split.pack(fill="both", expand=True)

        pv_top = ttk.Frame(pv_split, style="Section.TFrame", padding=4)
        pv_split.add(pv_top, weight=3)
        pv_cols = ("action", "path", "type", "origin", "base_size", "out_size", "out_sha", "decisions")
        pv_wrap = ScrolledTreeview(pv_top, columns=pv_cols, show="headings", selectmode="browse")
        pv_wrap.pack(fill="both", expand=True)
        pv_file_tree = pv_wrap.tree
        for cid, txt, w in (
            ("action", "动作", 76),
            ("path", "相对路径", 260),
            ("type", "类型", 110),
            ("origin", "来源", 175),
            ("base_size", "原版大小", 82),
            ("out_size", "输出大小", 82),
            ("out_sha", "输出摘要(短)", 108),
            ("decisions", "自动/冲突", 84),
        ):
            pv_file_tree.heading(cid, text=txt, anchor="w")
            pv_file_tree.column(cid, width=w, minwidth=50, stretch=(cid in ("path", "origin")))

        pv_file_tree.tag_configure("added", foreground=self.palette.get("added", "#98c379"))
        pv_file_tree.tag_configure("modified", foreground=self.palette.get("modified", "#e5c07b"))
        pv_file_tree.tag_configure("reverted", foreground=self.palette.get("muted", "#a0a0a0"))
        pv_file_tree.tag_configure("dropped", foreground=self.palette.get("danger", "#e06c75"))
        pv_file_tree.tag_configure("unchanged", foreground=self.palette.get("muted", "#888888"))

        pv_act_row = ttk.Frame(pv_top, style="Card.TFrame")
        pv_act_row.pack(fill="x", pady=(4, 0))
        pv_entry_by_rel: dict[str, mmpv.PreviewFileEntry] = {}
        pv_dec_by_iid: dict[str, mmpv.PreviewDecisionEntry] = {}

        def _selected_pv_entry() -> mmpv.PreviewFileEntry | None:
            sel = pv_file_tree.selection()
            if not sel:
                return None
            return pv_entry_by_rel.get(sel[0])

        def _do_pv_locate_file(_e=None) -> None:
            ent = _selected_pv_entry()
            if ent is not None:
                self.locate_preview_file(ent.rel_path)

        def _do_pv_copy_detail() -> None:
            if not self._is_preflight_report_fresh() or self._preflight_report is None or self._preflight_report.final_diff_preview is None:
                self._set_status("当前最终差分预览已过期或无效，已拒绝复制文件详情。请重新执行「预检」。")
                return
            ent = _selected_pv_entry()
            if ent is not None:
                self._copy_text_to_clipboard(ent.format_detail_text(), f"已复制 {ent.rel_path} 的最终差分详情。")

        pv_locate_file_btn = ttk.Button(pv_act_row, text="定位该文件冲突…", style="Accent.TButton", command=_do_pv_locate_file)
        pv_locate_file_btn.pack(side="left")
        pv_copy_detail_btn = ttk.Button(pv_act_row, text="复制文件详情", style="Small.TButton", command=_do_pv_copy_detail)
        pv_copy_detail_btn.pack(side="left", padx=(8, 0))
        ttk.Label(pv_act_row, text="只读浏览不会修改选择、撤销栈、脏状态或触发重新构建", style="Muted.TLabel").pack(side="right")

        pv_bot = ttk.PanedWindow(pv_split, orient="horizontal")
        pv_split.add(pv_bot, weight=3)

        pv_det_box = ttk.Frame(pv_bot, style="Section.TFrame", padding=4)
        pv_bot.add(pv_det_box, weight=3)
        pv_det_txt = tk.Text(pv_det_box, height=10, wrap="word", state="disabled")
        style_text_widget(pv_det_txt, self.palette, ("TkFixedFont", 11))
        pv_det_ysb = ttk.Scrollbar(pv_det_box, orient="vertical", command=pv_det_txt.yview)
        pv_det_txt.configure(yscrollcommand=pv_det_ysb.set)
        pv_det_txt.pack(side="left", fill="both", expand=True)
        pv_det_ysb.pack(side="left", fill="y")

        pv_dec_box = ttk.Frame(pv_bot, style="Section.TFrame", padding=4)
        pv_bot.add(pv_dec_box, weight=2)
        pv_dec_hdr = ttk.Frame(pv_dec_box, style="Card.TFrame")
        pv_dec_hdr.pack(fill="x", pady=(0, 4))
        ttk.Label(pv_dec_hdr, text="关联决策与自动项", style="SectionTitle.TLabel").pack(side="left")

        pv_dec_cols = ("kind", "obj", "field", "choice", "result")
        pv_dec_wrap = ScrolledTreeview(pv_dec_box, columns=pv_dec_cols, show="headings", selectmode="browse")
        pv_dec_wrap.pack(fill="both", expand=True)
        pv_dec_tree = pv_dec_wrap.tree
        for cid, txt, w in (
            ("kind", "类型", 46),
            ("obj", "对象", 120),
            ("field", "字段", 88),
            ("choice", "选择", 72),
            ("result", "结果", 110),
        ):
            pv_dec_tree.heading(cid, text=txt, anchor="w")
            pv_dec_tree.column(cid, width=w, minwidth=40, stretch=(cid in ("obj", "result")))

        def _do_pv_locate_dec(_e=None) -> None:
            ent = _selected_pv_entry()
            sel = pv_dec_tree.selection()
            if ent is None or not sel:
                return
            dec = pv_dec_by_iid.get(sel[0])
            if dec is None:
                return
            if dec.conflict_id is None:
                msg = f"{ent.rel_path} 的「{dec.row_display or dec.row_key} · {dec.field_display or dec.field}」是自动合并项，无需人工改选。"
                self._set_status(msg)
                messagebox.showinfo("无对应冲突可定位", msg, parent=self)
                return
            self.locate_preview_conflict(ent.rel_path, dec.conflict_id)

        pv_locate_conflict_btn = ttk.Button(pv_dec_hdr, text="定位选中冲突", style="Small.TButton", command=_do_pv_locate_dec)
        pv_locate_conflict_btn.pack(side="right")

        def _on_pv_file_sel(_e=None) -> None:
            pv_dec_tree.delete(*pv_dec_tree.get_children())
            pv_dec_by_iid.clear()
            pv_det_txt.configure(state="normal")
            pv_det_txt.delete("1.0", "end")
            if self._preflight_stale or self._preflight_report is None or self._preflight_report.final_diff_preview is None:
                pv_det_txt.insert("1.0", "当前无可用的最新最终差分快照（已过期或未通过预检）。请重新执行「预检」。")
                pv_det_txt.configure(state="disabled")
                return
            ent = _selected_pv_entry()
            if ent is None:
                pv_det_txt.insert("1.0", "在上方选择一条文件记录，查看完整基线与输出大小、完整 SHA-256、来源及关联决策。")
                pv_det_txt.configure(state="disabled")
                return
            pv_det_txt.insert("1.0", ent.format_detail_text())
            pv_det_txt.configure(state="disabled")
            for idx_d, dec in enumerate(ent.decisions):
                d_iid = f"dec:{idx_d}"
                pv_dec_by_iid[d_iid] = dec
                k_lbl = "冲突" if dec.kind == "conflict" else "自动"
                ch_lbl = dec.choice_label if dec.kind == "conflict" else dec.status_label
                pv_dec_tree.insert(
                    "",
                    "end",
                    iid=d_iid,
                    values=(
                        k_lbl,
                        dec.row_display or dec.row_key or "—",
                        dec.field_display or dec.field or "—",
                        ch_lbl,
                        dec.result_short,
                    ),
                )

        pv_file_tree.bind("<<TreeviewSelect>>", _on_pv_file_sel)
        pv_file_tree.bind("<Double-1>", _do_pv_locate_file)
        pv_dec_tree.bind("<Double-1>", _do_pv_locate_dec)

        # Tab 2: Output preview & warnings
        tab_out = ttk.Frame(nb, style="Card.TFrame", padding=6)
        nb.add(tab_out, text="预计输出与警告")
        out_txt = tk.Text(tab_out, wrap="word", state="disabled")
        style_text_widget(out_txt, self.palette, ("TkFixedFont", 11))
        out_ysb = ttk.Scrollbar(tab_out, orient="vertical", command=out_txt.yview)
        out_txt.configure(yscrollcommand=out_ysb.set)
        out_txt.pack(side="left", fill="both", expand=True)
        out_ysb.pack(side="left", fill="y")

        self._preflight_report_widgets = {
            "notebook": nb,
            "status_lbl": status_lbl,
            "scope_lbl": scope_lbl,
            "totals_lbl": totals_lbl,
            "rerun_btn": rerun_btn,
            "locate_btn": locate_btn,
            "copy_all_btn": copy_all_btn,
            "copy_filtered_btn": copy_filtered_btn,
            "copy_selected_btn": copy_selected_btn,
            "copy_all_cb": _copy_all,
            "copy_filtered_cb": _copy_filtered,
            "copy_selected_cb": _copy_selected,
            "sev_var": sev_var,
            "file_var": file_var,
            "file_combo": file_combo,
            "kw_var": kw_var,
            "kw_entry": kw_entry,
            "filter_cnt_lbl": filter_cnt_lbl,
            "issue_tree": issue_tree,
            "issue_by_iid": issue_by_iid,
            "detail_text": det_txt,
            "output_text": out_txt,
            "on_iss_sel": _on_iss_sel,
            "preview_summary_lbl": pv_summary_lbl,
            "preview_scope_lbl": pv_scope_lbl,
            "preview_action_var": pv_action_var,
            "preview_show_unchanged_var": pv_show_unch_var,
            "preview_show_unchanged_chk": pv_show_unch_chk,
            "preview_kw_var": pv_kw_var,
            "preview_filter_cnt_lbl": pv_filter_cnt_lbl,
            "preview_file_tree": pv_file_tree,
            "preview_entry_by_rel": pv_entry_by_rel,
            "preview_dec_tree": pv_dec_tree,
            "preview_dec_by_iid": pv_dec_by_iid,
            "preview_detail_text": pv_det_txt,
            "preview_locate_file_btn": pv_locate_file_btn,
            "preview_locate_conflict_btn": pv_locate_conflict_btn,
            "preview_copy_detail_btn": pv_copy_detail_btn,
            "preview_copy_all_btn": pv_copy_all_btn,
            "on_pv_file_sel": _on_pv_file_sel,
        }

        sev_combo.bind("<<ComboboxSelected>>", lambda _e: self._refresh_preflight_issue_list())
        file_combo.bind("<<ComboboxSelected>>", lambda _e: self._refresh_preflight_issue_list())
        kw_var.trace_add("write", lambda *_a: self._refresh_preflight_issue_list())
        pv_action_combo.bind("<<ComboboxSelected>>", lambda _e: self._refresh_preview_file_list())
        pv_kw_var.trace_add("write", lambda *_a: self._refresh_preview_file_list())

        self._refresh_preflight_report_dialog()

        rep_now = self._preflight_report
        if initial_tab == "preview":
            nb.select(1)
        elif initial_tab == "output":
            nb.select(2)
        elif initial_tab == "issues":
            nb.select(0)
        elif (
            rep_now is not None
            and rep_now.status == mmpf.STATUS_PASSED
            and rep_now.final_diff_preview is not None
            and not self._preflight_stale
        ):
            nb.select(1)
        else:
            nb.select(0)
        return win

    def _get_filtered_preview_files(self) -> list[mmpv.PreviewFileEntry]:
        rep = self._preflight_report
        w = self._preflight_report_widgets
        if rep is None or self._preflight_stale or rep.final_diff_preview is None:
            return []
        preview = rep.final_diff_preview
        if not w:
            return list(preview.files)
        acts = self._PREVIEW_ACTION_FILTER_MAP.get(w["preview_action_var"].get(), None)
        inc_unch = bool(w["preview_show_unchanged_var"].get())
        kw = w["preview_kw_var"].get()
        return preview.filter_files(actions=acts, include_unchanged=inc_unch, keyword=kw)

    def _refresh_preview_file_list(self) -> None:
        w = self._preflight_report_widgets
        if not w:
            return
        win = self._preflight_report_win
        if win is None:
            return
        try:
            if not win.winfo_exists():
                return
        except tk.TclError:
            return
        pv_tree: ttk.Treeview = w["preview_file_tree"]
        pv_entry_by_rel: dict[str, mmpv.PreviewFileEntry] = w["preview_entry_by_rel"]
        pv_dec_tree: ttk.Treeview = w["preview_dec_tree"]
        pv_dec_by_iid: dict[str, mmpv.PreviewDecisionEntry] = w["preview_dec_by_iid"]
        prev_sel = set(pv_tree.selection())
        pv_tree.delete(*pv_tree.get_children())
        pv_entry_by_rel.clear()
        pv_dec_tree.delete(*pv_dec_tree.get_children())
        pv_dec_by_iid.clear()

        rep = self._preflight_report
        if rep is None or self._preflight_stale or rep.final_diff_preview is None:
            w["preview_filter_cnt_lbl"].configure(text="命中 0 / 0 项")
            w["on_pv_file_sel"]()
            return

        preview = rep.final_diff_preview
        filtered = self._get_filtered_preview_files()
        hit_written = 0
        reselect: list[str] = []
        for ent in filtered:
            pv_entry_by_rel[ent.rel_path] = ent
            if ent.written:
                hit_written += 1
            dec_summary = (
                f"{ent.auto_count} / {ent.conflict_count}"
                if (ent.auto_count or ent.conflict_count)
                else "—"
            )
            pv_tree.insert(
                "",
                "end",
                iid=ent.rel_path,
                values=(
                    ent.action_label,
                    ent.rel_path,
                    ent.category_label,
                    ent.origin_label,
                    ent.baseline_size_display,
                    ent.output_size_display,
                    ent.output_sha256_short,
                    dec_summary,
                ),
                tags=(ent.action,),
            )
            if ent.rel_path in prev_sel:
                reselect.append(ent.rel_path)

        w["preview_filter_cnt_lbl"].configure(
            text=(
                f"筛选命中 {len(filtered)} / {preview.total_files_in_snapshot} 项"
                f"（写出 {hit_written} / {preview.written_count}）"
            )
        )
        if reselect:
            pv_tree.selection_set(reselect)
        w["on_pv_file_sel"]()

    def _refresh_preview_tab(self) -> None:
        w = self._preflight_report_widgets
        if not w:
            return
        rep = self._preflight_report
        sum_lbl = w["preview_summary_lbl"]
        chk = w["preview_show_unchanged_chk"]
        if rep is None:
            sum_lbl.configure(text="当前无预检结果（无最终差分快照）。", foreground=self.palette.get("muted", "#a0a0a0"))
            chk.configure(text="展开未变项 (0)")
            self._refresh_preview_file_list()
            return
        if self._preflight_stale:
            sum_lbl.configure(
                text="⚠ 最终差分预览已过期（选择、计划或预检状态已变更），旧详情与旧定位已禁用。请点击「重新预检」。",
                foreground=self.palette.get("modified", "#e5c07b"),
            )
            chk.configure(text="展开未变项 (—)")
            self._refresh_preview_file_list()
            return
        preview = rep.final_diff_preview
        if preview is None:
            sum_lbl.configure(
                text=f"✗ 无最终差分快照（预检状态：{rep.status_label}）。请先修复阻断/未解决/校验问题后重新预检。",
                foreground=self.palette.get("danger", "#e06c75"),
            )
            chk.configure(text="展开未变项 (—)")
            self._refresh_preview_file_list()
            return
        fg = self.palette.get("added", "#98c379") if rep.status == mmpf.STATUS_PASSED else self.palette.get("modified", "#e5c07b")
        sum_lbl.configure(text=preview.summary_text(), foreground=fg)
        chk.configure(text=f"展开未变项 ({preview.unchanged_count})")
        self._refresh_preview_file_list()

    def _get_filtered_preflight_issues(self) -> list[mmpf.PreflightIssue]:
        rep = self._preflight_report
        w = self._preflight_report_widgets
        if rep is None:
            return []
        if not w:
            return list(rep.issues)
        sevs = self._PREFLIGHT_SEV_FILTER_MAP.get(w["sev_var"].get(), None)
        f_val = w["file_var"].get()
        rel_f = None if f_val == "（全部文件）" else f_val
        kw = w["kw_var"].get()
        return rep.filter_issues(severities=sevs, rel_path=rel_f, keyword=kw)

    def _refresh_preflight_issue_list(self) -> None:
        rep = self._preflight_report
        w = self._preflight_report_widgets
        if rep is None or not w:
            return
        issue_tree: ttk.Treeview = w["issue_tree"]
        issue_by_iid: dict[str, mmpf.PreflightIssue] = w["issue_by_iid"]
        issue_tree.delete(*issue_tree.get_children())
        issue_by_iid.clear()
        filtered = self._get_filtered_preflight_issues()
        for iss in filtered:
            issue_by_iid[iss.issue_id] = iss
            loc_s = " / ".join(p for p in (iss.table, iss.group, iss.object_display or iss.object_key) if p)
            c_cnt = str(len(iss.candidate_conflict_ids)) if iss.candidate_conflict_ids else ("1(阻)" if iss.candidate_item_ids else "0")
            issue_tree.insert(
                "",
                "end",
                iid=iss.issue_id,
                values=(
                    iss.severity_label,
                    iss.stage_label,
                    iss.category,
                    iss.rel_path or "（计划/全局）",
                    loc_s or "—",
                    iss.field_display or iss.field or "—",
                    iss.raw_ref_value or "—",
                    c_cnt,
                    mm.format_value_short(iss.reason, 90),
                ),
                tags=(iss.severity,),
            )
        w["filter_cnt_lbl"].configure(text=f"显示 {len(filtered)} / {len(rep.issues)} 条")
        w["on_iss_sel"]()

    def _refresh_preflight_report_dialog(self) -> None:
        win = self._preflight_report_win
        rep = self._preflight_report
        w = self._preflight_report_widgets
        if win is None or rep is None or not w:
            return
        try:
            if not win.winfo_exists():
                self._preflight_report_win = None
                self._preflight_report_widgets = {}
                return
        except tk.TclError:
            self._preflight_report_win = None
            self._preflight_report_widgets = {}
            return

        if self._preflight_stale:
            st_txt = f"⚠ 已过期（选择已变更，旧定位已失效）· 原状态：{rep.status_label}"
            fg = self.palette.get("modified", "#e5c07b")
        elif rep.status == mmpf.STATUS_PASSED:
            st_txt = f"✓ {rep.status_label}（耗时 {rep.elapsed_ms:.1f} ms）"
            fg = self.palette.get("added", "#98c379")
        elif rep.status == mmpf.STATUS_PASSED_WITH_WARNINGS:
            st_txt = f"⚠ {rep.status_label}（耗时 {rep.elapsed_ms:.1f} ms）"
            fg = self.palette.get("modified", "#e5c07b")
        else:
            st_txt = f"✗ {rep.status_label}（耗时 {rep.elapsed_ms:.1f} ms）"
            fg = self.palette.get("danger", "#e06c75")
        w["status_lbl"].configure(text=st_txt, foreground=fg)

        pv = rep.final_diff_preview
        if rep.completed:
            if pv is not None:
                omit_sum = f"省略写出 {len(rep.reverted_paths or ())}（恢复原版 {pv.reverted_count}/放弃新增 {pv.dropped_count}）"
            else:
                omit_sum = f"省略写出 {len(rep.reverted_paths or ())}"
            out_sum = f"预计写出 {rep.written_count} · {omit_sum} · 有效自动 {rep.auto_merged} · 已选 {rep.chosen_count}/{rep.conflict_count}"
        else:
            out_sum = f"输出清单：未完成（中止于 {mmpf.STAGE_LABELS.get(rep.aborted_stage or '', '—')}）"
        w["totals_lbl"].configure(
            text=(
                f"完整统计（筛选不影响总数）：阻断 {rep.blocker_count} · 错误 {rep.error_count} · "
                f"待解决 {rep.unresolved_count} · 警告 {rep.warning_count}（明细 {rep.warning_detail_count}）  |  {out_sum}"
            )
        )

        file_vals = ["（全部文件）", *rep.file_paths_in_issues()]
        w["file_combo"].configure(values=file_vals)
        if w["file_var"].get() not in file_vals:
            w["file_var"].set("（全部文件）")

        self._refresh_preflight_issue_list()
        self._refresh_preview_tab()

        out_lines: list[str] = [
            f"已执行阶段：{' → '.join(mmpf.STAGE_LABELS.get(s, s) for s in rep.executed_stages) or '无'}",
            f"未执行阶段：{' → '.join(mmpf.STAGE_LABELS.get(s, s) for s in rep.skipped_stages) or '无'}",
        ]
        if rep.aborted_stage:
            out_lines.append(f"中止阶段：{mmpf.STAGE_LABELS.get(rep.aborted_stage, rep.aborted_stage)} ({rep.aborted_stage})")
        out_lines.append("")
        if rep.completed:
            out_lines.extend([
                f"预计写出文件（{rep.written_count} 个）：",
                *(f"  + {p}" for p in (rep.rel_paths or ())),
            ])
            if not rep.rel_paths:
                out_lines.append("  （无）")
            out_lines.append("")
            if pv is not None:
                omit_hdr = f"省略写出文件（{len(rep.reverted_paths or ())} 个：恢复原版 {pv.reverted_count}、放弃新增 {pv.dropped_count}）："
            else:
                omit_hdr = f"省略写出文件（{len(rep.reverted_paths or ())} 个）："
            out_lines.append(omit_hdr)
            for p in (rep.reverted_paths or ()):
                ent = pv.get_file(p) if pv is not None else None
                if ent is not None:
                    out_lines.append(f"  = {p} [{ent.action_label}]")
                else:
                    out_lines.append(f"  = {p}")
            if not rep.reverted_paths:
                out_lines.append("  （无）")
            out_lines.append("")
            out_lines.append(f"有效自动合并项：{rep.auto_merged}  |  已解决冲突：{rep.resolved_conflicts}")
            if rep.person_slot_remaps:
                out_lines.append("")
                out_lines.append(f"最终角色通行编号重排（{len(rep.person_slot_remaps)} 项）：")
                for pid, rm in sorted(rep.person_slot_remaps.items()):
                    out_lines.append(f"  • {pid}: {rm.get('from')} → {rm.get('to')}")
        else:
            out_lines.append("预计写出 / 省略 / 自动合并 / 角色重排：未完成（不以 0 代替未知）")
        if rep.warnings:
            out_lines.append("")
            out_lines.append(f"=== 警告摘要（共 {len(rep.warnings)} 项）===")
            out_lines.extend(f"{i}. {wm}" for i, wm in enumerate(rep.warnings, 1))
        if rep.warning_details:
            out_lines.append("")
            out_lines.append(f"=== 完整警告明细（共 {len(rep.warning_details)} 条）===")
            out_lines.extend(f"• {wd}" for wd in rep.warning_details)

        out_txt: tk.Text = w["output_text"]
        out_txt.configure(state="normal")
        out_txt.delete("1.0", "end")
        out_txt.insert("1.0", "\n".join(out_lines))
        out_txt.configure(state="disabled")
        self._sync_busy_controls()
