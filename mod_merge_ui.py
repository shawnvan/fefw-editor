"""mod_merge_ui.py - Tkinter UI frame for the Mod Workbench 'Mod 合并' page."""
from __future__ import annotations

from pathlib import Path
import queue
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from typing import Any, Callable

import mod_merge as mm
import mod_merge_msbt as mmm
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
        self._selected_file_filter: str | None = None  # None = all files
        self._item_by_iid: dict[str, mm.MergeItem] = {}

        # Background worker state
        self._is_visible = False
        self._analyzing = False
        self._exporting = False
        self._analysis_gen = 0
        self._export_gen = 0
        self._export_cancel_event: threading.Event | None = None
        self._pending_export_notice: tuple[str, str, str] | None = None
        self._worker_queue: queue.Queue[tuple[int, mm.MergePlan | None, Exception | None]] = queue.Queue()
        self._export_queue: queue.Queue[tuple[int, dict[str, Any] | None, Exception | None]] = queue.Queue()
        self._poll_after_id: str | None = None
        self._export_poll_after_id: str | None = None
        self._last_export_result: dict[str, Any] | None = None

        # Filter variables
        self._only_conflicts_var = tk.BooleanVar(value=False)
        self._keyword_var = tk.StringVar(value="")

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
        self._baseline_notice_lbl = ttk.Label(
            src_card,
            text="",
            style="Muted.TLabel",
            wraplength=1120,
            justify="left",
        )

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
        ttk.Label(filter_bar, text="关键词：", style="Card.TLabel").pack(side="left")
        self.keyword_entry = ttk.Entry(filter_bar, textvariable=self._keyword_var, width=28)
        self.keyword_entry.pack(side="left", padx=(4, 10))
        self._keyword_var.trace_add("write", lambda *_a: self._refresh_item_tree())
        self._filter_count_lbl = ttk.Label(filter_bar, text="显示 0 / 0 项", style="Muted.TLabel")
        self._filter_count_lbl.pack(side="right")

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
        self._btn_clear_choice.pack(side="left", padx=(0, 10))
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

        # Full-value / blocker detail panel at bottom
        det_hdr = ttk.Frame(right, style="Card.TFrame")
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
        """Invalidate any in-flight analysis and clear current plan & choices."""
        if self._exporting:
            return
        self._invalidate_in_flight(cancel_export=False)
        self._plan = None
        self._choices.clear()
        self._selected_file_filter = None
        self._last_export_result = None
        self._pending_export_notice = None
        self._refresh_summary_and_views()

    def on_shown(self) -> None:
        self._is_visible = True
        self.refresh_unsaved_notice()
        self._sync_busy_controls()
        if self._pending_export_notice is not None:
            kind, title, body = self._pending_export_notice
            self._pending_export_notice = None
            if kind == "error":
                messagebox.showerror(title, body, parent=self)
            else:
                messagebox.showinfo(title, body, parent=self)

    def on_hidden(self) -> None:
        self._is_visible = False
        # Analysis is read-only and may safely drop stale results when leaving the page;
        # disk-writing export keeps running and polling so state and results are never lost.
        if self._analyzing:
            self._analysis_gen += 1
            self._analyzing = False
            self._cancel_poll()
        self._sync_busy_controls()

    def destroy(self) -> None:
        self._is_visible = False
        self._invalidate_in_flight(cancel_export=True)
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
        self._romfs_dir = Path(romfs_dir) if romfs_dir is not None else None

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
        self._van_lbl.configure(text=f"原版基线：{_short_dir(self._vanilla_dir, 42)}")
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
        return self._analyzing or self._exporting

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

        sel_cids = self._selected_conflict_ids() if (not busy and self._plan is not None) else []
        dec_state = "normal" if sel_cids else "disabled"
        has_chosen = any(cid in self._choices for cid in sel_cids)
        self._btn_choose_a.configure(state=dec_state)
        self._btn_choose_b.configure(state=dec_state)
        self._btn_choose_base.configure(state=dec_state)
        self._btn_clear_choice.configure(state="normal" if (not busy and has_chosen) else "disabled")

        can_exp = (not busy) and self._plan is not None and self._plan.can_export(self._choices)
        self._export_btn.configure(
            state="normal" if can_exp else "disabled",
            text="导出中…" if self._exporting else "导出合并 RomFS…",
        )

    # ------------------------------------------------------------------ Conflict decisions
    def apply_choice_to_selection(self, choice: str) -> int:
        """Apply `choice` (`A` / `B` / `BASE`) strictly to currently selected resolvable conflicts."""
        if self._is_busy() or self._plan is None or choice not in mm.VALID_CHOICES:
            return 0
        cids = self._selected_conflict_ids()
        if not cids:
            return 0
        for cid in cids:
            self._choices[cid] = choice
        self._refresh_summary_and_views()
        lbl = {"A": "采用 A", "B": "采用 B", "BASE": "恢复原版"}[choice]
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
        for cid in cids:
            self._choices.pop(cid, None)
        self._refresh_summary_and_views()
        unres = self._plan.unresolved_count(self._choices)
        self._set_status(f"已撤销 {len(cids)} 项选中冲突的选择，剩余待解决冲突 {unres} 项")
        return len(cids)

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
            _raw_dir, out_romfs, _deliver_in_place = mm.validate_merge_export_target(
                plan,
                selected_dir,
                romfs_root=self._romfs_dir,
            )
        except Exception as exc:
            messagebox.showerror("导出目录无效", str(exc), parent=self)
            return False

        confirm_lines = [
            "即将导出合并后的普通 RomFS Mod：",
            f"• 原版基线：{plan.vanilla_gamedata}",
            f"• Mod A：{plan.mod_a_root}",
            f"• Mod B：{plan.mod_b_root}",
            f"• 输出位置：{out_romfs}",
            f"• 涉及文件：{plan.total_files_count} 个（自动合并 {plan.auto_count} 项，已解决冲突 {plan.conflict_count} 项）",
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
            self._handle_export_success(res)
            return True

        self._export_gen += 1
        gen = self._export_gen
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
        self._exporting = False
        self._export_cancel_event = None
        self._sync_busy_controls()

        if err is not None:
            if isinstance(err, mm.MergeCancelledError):
                self._set_status(str(err))
                return
            self._set_status(f"导出合并 RomFS 失败：{err}")
            if self._is_visible:
                messagebox.showerror("导出合并 RomFS 失败", str(err), parent=self)
            else:
                self._pending_export_notice = ("error", "导出合并 RomFS 失败", str(err))
            return

        assert res is not None
        self._handle_export_success(res)

    def _handle_export_success(self, res: dict[str, Any]) -> None:
        self._last_export_result = res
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
        warns = res.get("warnings") or []
        if warns:
            lines.append("\n注意事项：")
            lines.extend(f"• {w}" for w in warns[:6])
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
        self._analyzing = True
        self._plan = None
        self._choices.clear()
        self._selected_file_filter = None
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
        if choice == mm.CHOICE_A:
            return mm.format_value_short(item.a_val), "已选 A", "resolved"
        if choice == mm.CHOICE_B:
            return mm.format_value_short(item.b_val), "已选 B", "resolved"
        if choice == mm.CHOICE_BASE:
            if item.table == "MSBT" and item.base_absent:
                return mmm.MSBT_DROP_ADDED_DISPLAY, "已恢复原版", "resolved"
            return mm.format_value_short(item.base_val), "已恢复原版", "resolved"
        return "（待选择）", "待解决冲突", "conflict"

    def _refresh_summary_and_views(self) -> None:
        plan = self._plan
        if plan is None:
            self._sum_files_lbl.configure(text="涉及文件：0")
            self._sum_auto_lbl.configure(text="自动合并项：0")
            self._sum_conflict_lbl.configure(text="待解决冲突：0")
            self._sum_blocker_lbl.configure(text="阻断项：0")
            if self._baseline_notice_lbl.winfo_manager():
                self._baseline_notice_lbl.pack_forget()
        else:
            unresolved = plan.unresolved_count(self._choices)
            self._sum_files_lbl.configure(text=f"涉及文件：{plan.total_files_count}")
            self._sum_auto_lbl.configure(text=f"自动合并项：{plan.auto_count}")
            self._sum_conflict_lbl.configure(
                text=f"待解决冲突：{unresolved} / {plan.conflict_count}"
            )
            self._sum_blocker_lbl.configure(text=f"阻断项：{plan.blocker_count}")
            notices = list(plan.baseline_notices) + list(plan.warnings)
            if notices:
                self._baseline_notice_lbl.configure(text="基线提示：" + " ".join(notices))
                if not self._baseline_notice_lbl.winfo_manager():
                    self._baseline_notice_lbl.pack(anchor="w", pady=(3, 0))
            elif self._baseline_notice_lbl.winfo_manager():
                self._baseline_notice_lbl.pack_forget()

        self._refresh_file_tree()
        self._refresh_item_tree()
        self._sync_busy_controls()

    def _refresh_file_tree(self) -> None:
        self.file_tree.delete(*self.file_tree.get_children())
        plan = self._plan
        if plan is None:
            return

        total_unres = plan.unresolved_count(self._choices)
        all_sum = f"冲突 {total_unres} · 阻断 {plan.blocker_count} · 自动 {plan.auto_count}"
        self.file_tree.insert("", "end", iid=self.ALL_FILES_IID, text="（全部文件）", values=(all_sum,))

        for rel, fp in plan.files.items():
            unres = sum(
                1
                for it in fp.items
                if it.kind == "conflict"
                and it.conflict_id is not None
                and self._choices.get(it.conflict_id) not in mm.VALID_CHOICES
            )
            parts: list[str] = []
            if fp.blocker_count:
                parts.append(f"阻断 {fp.blocker_count}")
            if fp.conflict_count:
                parts.append(f"冲突 {unres}/{fp.conflict_count}")
            if fp.auto_count:
                parts.append(f"自动 {fp.auto_count}")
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

        shown = 0
        reselect: list[str] = []
        for idx, item in enumerate(plan.items):
            if file_filter is not None and item.rel_path != file_filter:
                continue
            if only_conflicts and item.kind != "conflict":
                continue
            res_txt, status_txt, tag = self._effective_item_result_and_status(item)
            if kw:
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
                ]).lower()
                if kw not in hay:
                    continue

            iid = item.conflict_id if item.conflict_id is not None else f"I:{idx}"
            self._item_by_iid[iid] = item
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
                    mm.format_value_short(item.base_val),
                    mm.format_value_short(item.a_val),
                    mm.format_value_short(item.b_val),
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
        self._filter_count_lbl.configure(text=f"显示 {shown} / {len(plan.items)} 项")
        self._on_item_select()

    def _set_detail_text(self, content: str) -> None:
        self.detail_text.configure(state="normal")
        self.detail_text.delete("1.0", "end")
        self.detail_text.insert("1.0", content)
        self.detail_text.configure(state="disabled")

    def _format_item_detail(self, item: mm.MergeItem) -> str:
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
            f"原版：{mm.format_value_full(item.base_val)}",
            f"Mod A：{mm.format_value_full(item.a_val)}",
            f"Mod B：{mm.format_value_full(item.b_val)}",
            f"结果：{res_full}",
        ]
        if item.reason:
            lines.append(f"说明/原因：{item.reason}")
        return "\n".join(lines)

    def _on_item_select(self, _event=None) -> None:
        sel = self.item_tree.selection()
        if not sel:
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
        self._sync_busy_controls()

    def _open_full_value_dialog(self) -> None:
        sel = self.item_tree.selection()
        if not sel:
            return
        item = self._item_by_iid.get(sel[0])
        if item is None:
            return
        win = tk.Toplevel(self)
        win.title(f"完整内容 · {item.rel_path}")
        win.geometry("760x480")
        win.transient(self.winfo_toplevel())
        txt = tk.Text(win, wrap="word")
        style_text_widget(txt, self.palette, ("TkFixedFont", 12))
        ysb = ttk.Scrollbar(win, orient="vertical", command=txt.yview)
        txt.configure(yscrollcommand=ysb.set)
        txt.pack(side="left", fill="both", expand=True, padx=(8, 0), pady=8)
        ysb.pack(side="left", fill="y", pady=8, padx=(0, 8))
        txt.insert("1.0", self._format_item_detail(item))
        txt.configure(state="disabled")
