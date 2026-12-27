"""mod_merge_ui_plan.py - Mixin for merge plan save/load, direction confirmation, and reuse report dialogs."""
from __future__ import annotations

from pathlib import Path
import queue
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from typing import Any, Callable

import mod_merge as mm
import mod_merge_plan as mmp
import mod_merge_preflight as mmpf
from mod_ui_theme import ScrolledTreeview, style_text_widget

HERE = Path(__file__).resolve().parent


class ModMergePlanMixin:
    """Merge plan persistence, async reload/cancellation, confirmation wizard, and reuse report UI."""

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

    def _cancel_load_poll(self) -> None:
        if self._load_poll_after_id is not None:
            try:
                self.after_cancel(self._load_poll_after_id)
            except tk.TclError:
                pass
            self._load_poll_after_id = None

    def is_loading_plan(self) -> bool:
        return self._loading_plan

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
