"""mod_merge_ui_preflight.py - Mixin for zero-write preflight, filter jumping, and final diff preview dialogs."""
from __future__ import annotations

import queue
import threading
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Any, Callable

import mod_merge as mm
import mod_merge_preflight as mmpf
import mod_merge_preview as mmpv
from mod_ui_theme import ScrolledTreeview, style_text_widget


class ModMergePreflightMixin:
    """Preflight execution/banner, issue & preview conflict locators, and dual-tab report dialog."""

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

    def _cancel_preflight_poll(self) -> None:
        if self._preflight_poll_after_id is not None:
            try:
                self.after_cancel(self._preflight_poll_after_id)
            except tk.TclError:
                pass
            self._preflight_poll_after_id = None

    def is_preflighting(self) -> bool:
        return self._preflighting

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
