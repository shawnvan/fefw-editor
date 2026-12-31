"""mod_viewer_refs.py - Global reference index orchestration, jump routing & batch replace mixin."""
from __future__ import annotations

from pathlib import Path
import queue
import tkinter as tk
from tkinter import messagebox
from typing import Any

import game_assets as ga
import mod_global_save as mgs
import mod_project as mp
import mod_ref_guard
import mod_ref_index as mri
import mod_ref_replace as mrr
from mod_ref_ui import BatchReplaceDialog, GlobalRefWindow


class ModViewerRefsMixin:
    """Global ref index async builds, snapshot broadcasts, jump routing, and batch replace dialog."""

    def set_impact_mute(self, muted):
        self._mute_normal_impact_preview = muted
        if muted:
            self.restore_impact_btn.pack(side="right")
        else:
            self.restore_impact_btn.pack_forget()

    def ensure_fresh_guard_snapshot(self, *, expected=None):
        mgr = self.get_ref_index_manager()
        mgr.set_roots(self._vanilla_raw_dir, self.mod_dir)
        if expected is None and (self._ref_building or self._ref_dirty_pending or self._ref_debounce_after_id):
            mgr.cancel_active_build()
            self._reset_ref_runtime_state(clear_views=False)
            self._set_ref_building_ui(False, "")
            if mgr.snapshot:
                mgr.snapshot.guard_version = None
        previous = mgr.snapshot
        snap = mod_ref_guard.ensure_fresh_guard_snapshot(mgr, expected=expected)
        if snap is not previous:
            self._broadcast_ref_snapshot(snap)
        return snap

    def _current_sessions_snapshot(self) -> mri.LoadedSessionsSnapshot:
        return mri.LoadedSessionsSnapshot(
            item_skill_session=self._shared_item_skill_session,
            job_session=self._active_job_session(),
            person_session=self._active_person_session(),
            map_session=self._active_map_session(),
        )

    def get_ref_index_manager(self) -> mri.GlobalRefIndexManager:
        if self._ref_index_mgr is None:
            self._ref_index_mgr = mri.GlobalRefIndexManager(
                self._vanilla_raw_dir,
                self.mod_dir,
                session_provider=self._current_sessions_snapshot,
            )
        return self._ref_index_mgr

    def _get_ref_asset_resolver(self) -> ga.GameAssetResolver:
        if self._ref_asset_resolver is None:
            self._ref_asset_resolver = ga.GameAssetResolver(
                vanilla_root=self._vanilla_raw_dir,
                mod_root=mp.resolve_mod_data_root(self.mod_dir) if self.mod_dir else None,
                romfs_root=self._romfs_dir,
            )
        return self._ref_asset_resolver

    def _reset_ref_runtime_state(self, *, clear_views: bool = True) -> None:
        self._cancel_after_id("_ref_debounce_after_id")
        self._cancel_after_id("_ref_build_after_id")
        self._ref_building = False
        self._ref_dirty_pending = False
        if self._ref_index_mgr is not None:
            self._ref_active_gen = self._ref_index_mgr.build_generation
        else:
            self._ref_active_gen = 0
        while True:
            try:
                self._ref_worker_queue.get_nowait()
            except queue.Empty:
                break
        if clear_views:
            if self._ref_query_frame is not None:
                try:
                    if self._ref_query_frame.winfo_exists():
                        self._ref_query_frame.clear_snapshot()
                except tk.TclError:
                    pass
            if self._ref_window is not None:
                try:
                    if self._ref_window.winfo_exists():
                        self._ref_window.browser.clear_snapshot()
                except tk.TclError:
                    pass
            for ed in (self._item_editor, self._skill_editor):
                if ed is not None and callable(getattr(ed, "on_global_ref_snapshot", None)):
                    try:
                        ed.on_global_ref_snapshot(None)
                    except tk.TclError:
                        pass

    def _sync_ref_roots_and_assets(self) -> None:
        if self._ref_asset_resolver is not None:
            self._ref_asset_resolver.set_roots(
                vanilla_root=self._vanilla_raw_dir,
                mod_root=mp.resolve_mod_data_root(self.mod_dir) if self.mod_dir else None,
                romfs_root=self._romfs_dir,
            )
        if self._ref_index_mgr is not None:
            changed = self._ref_index_mgr.set_roots(self._vanilla_raw_dir, self.mod_dir)
            if changed or self._ref_index_mgr.snapshot is None:
                self._reset_ref_runtime_state(clear_views=bool(changed))
            need_rebuild = (
                self._mode.get() == "ref_query"
                or (self._ref_window is not None and self._ref_window.winfo_exists())
                or (self._item_editor is not None and self._item_editor.session is not None)
                or any(ed is not None for ed in (self._skill_editor, self._job_editor, self._person_editor, self._map_editor))
            )
            if need_rebuild:
                self.request_ref_index_build(force_full=True)

    def notify_editor_data_changed(self) -> None:
        """Schedule a debounced incremental ref-index refresh after any editor mutation."""
        if self._ref_index_mgr is None:
            return
        if self._ref_building:
            self._ref_dirty_pending = True
            return
        if self._ref_index_mgr.snapshot is None:
            return
        self._cancel_after_id("_ref_debounce_after_id")
        try:
            if self.winfo_exists():
                self._ref_debounce_after_id = self.after(120, self._run_debounced_ref_refresh)
        except tk.TclError:
            pass

    def _run_debounced_ref_refresh(self) -> None:
        self._ref_debounce_after_id = None
        if self._ref_index_mgr is None or self._ref_index_mgr.snapshot is None:
            return
        if self._ref_building:
            self._ref_dirty_pending = True
            return
        self.request_ref_index_build(force_full=False)

    def _notify_ref_index_changed(self, *, full: bool = False) -> None:
        if self._ref_index_mgr is None:
            return
        if self._ref_building:
            self._ref_dirty_pending = True
            return
        if self._ref_index_mgr.snapshot is not None:
            if full:
                self._cancel_after_id("_ref_debounce_after_id")
                self._ref_dirty_pending = False
                self.request_ref_index_build(force_full=True)
            else:
                self.notify_editor_data_changed()

    def _ensure_ref_snapshot_for_inline(self) -> mri.GlobalRefSnapshot | None:
        mgr = self.get_ref_index_manager()
        if mgr.snapshot is not None:
            if (self._ref_dirty_pending or self._ref_debounce_after_id is not None) and not self._ref_building:
                self._cancel_after_id("_ref_debounce_after_id")
                self._ref_dirty_pending = False
                self.request_ref_index_build(force_full=False)
            return mgr.snapshot
        if not self._ref_building:
            self.request_ref_index_build(force_full=False)
        return None

    def _set_ref_building_ui(self, active: bool, text: str = "") -> None:
        if self._ref_query_frame is not None:
            self._ref_query_frame.set_building(active, text)
        if self._ref_window is not None:
            try:
                if self._ref_window.winfo_exists():
                    self._ref_window.browser.set_building(active, text)
            except tk.TclError:
                pass

    def _broadcast_ref_snapshot(self, snap: mri.GlobalRefSnapshot) -> None:
        if self._ref_query_frame is not None:
            try:
                if self._ref_query_frame.winfo_exists():
                    self._ref_query_frame.apply_snapshot(snap)
            except tk.TclError:
                pass
        if self._ref_window is not None:
            try:
                if self._ref_window.winfo_exists():
                    self._ref_window.browser.apply_snapshot(snap)
            except tk.TclError:
                pass
        for ed in (self._item_editor, self._skill_editor):
            if ed is not None and callable(getattr(ed, "on_global_ref_snapshot", None)):
                try:
                    ed.on_global_ref_snapshot(snap)
                except tk.TclError:
                    pass
        for editor in (self._map_editor, self._item_editor, self._skill_editor, self._job_editor, self._person_editor):
            if editor and hasattr(editor, "shared_banner"):
                editor.shared_banner.refresh(snap, editor.shared_banner.owner)
        for cb in list(self._ref_listeners):
            try:
                cb(snap)
            except Exception:
                pass

    def request_ref_index_build(self, *, force_full: bool = False) -> int:
        mgr = self.get_ref_index_manager()
        self._ref_building = True
        self._set_ref_building_ui(True, "正在后台构建全局引用索引…")

        def _on_progress(done: int, total: int, rel: str, gen: int) -> None:
            # Pure queue push — never call Tk methods from background threads
            self._ref_worker_queue.put(("progress", (gen, done, total, rel)))

        def _on_done(snap: mri.GlobalRefSnapshot | None, gen: int, err: BaseException | None) -> None:
            # Pure queue push — never call Tk methods from background threads
            self._ref_worker_queue.put(("done", (gen, snap, err)))

        gen = mgr.start_async_build(_on_done, _on_progress, force_full=force_full)
        self._ref_active_gen = gen
        self._cancel_after_id("_ref_build_after_id")
        self._ref_build_after_id = self.after(40, self._poll_ref_worker)
        return gen

    def _poll_ref_worker(self) -> None:
        self._ref_build_after_id = None
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return
        mgr_gen = self._ref_index_mgr.build_generation if self._ref_index_mgr is not None else -1
        last_prog: tuple[int, int, str] | None = None
        while True:
            try:
                kind, payload = self._ref_worker_queue.get_nowait()
            except queue.Empty:
                break
            if kind == "progress":
                gen, done, total, rel = payload
                if gen == self._ref_active_gen and gen == mgr_gen:
                    last_prog = (done, total, rel)
            elif kind == "done":
                gen, snap, err = payload
                if gen != self._ref_active_gen or gen != mgr_gen:
                    continue
                if snap is not None and snap.generation != mgr_gen:
                    continue
                self._ref_building = False
                if err is not None:
                    self._set_ref_building_ui(False, f"索引构建失败: {err}")
                    self.status_var.set(f"全局引用索引构建失败：{err}")
                    return
                if snap is None:
                    continue
                self._set_ref_building_ui(False, "")
                self._broadcast_ref_snapshot(snap)
                st = snap.stats
                self.status_var.set(
                    f"全局引用索引就绪（{st.build_mode}）：{st.entity_count} 实体 · {st.parsed_bin_count} .bin · 跳过 {st.skipped_count}"
                )
        if self._ref_building:
            if last_prog is not None:
                done, total, rel = last_prog
                self._set_ref_building_ui(True, f"正在扫描 ({done}/{total}): {rel}")
            self._ref_build_after_id = self.after(40, self._poll_ref_worker)
        elif self._ref_dirty_pending:
            self._ref_dirty_pending = False
            self.request_ref_index_build(force_full=False)

    def open_global_ref_query(
        self,
        entity_id: str | None = None,
        *,
        popout: bool = False,
        initial_state: dict[str, Any] | None = None,
    ) -> None:
        if popout:
            if self._ref_window is not None:
                try:
                    if self._ref_window.winfo_exists():
                        self._ref_window.deiconify()
                        self._ref_window.lift()
                        self._ref_window.focus_force()
                        if entity_id:
                            self._ref_window.browser.focus_entity(entity_id)
                        return
                except tk.TclError:
                    self._ref_window = None
            state = initial_state
            if state is None and self._ref_query_frame is not None:
                state = self._ref_query_frame.export_state()
            def _on_win_close() -> None:
                self._ref_window = None
            self._ref_window = GlobalRefWindow(
                self,
                self.palette,
                on_jump_target=self.open_reference_target,
                on_request_refresh=lambda force=True: self.request_ref_index_build(force_full=force),
                on_close=_on_win_close,
                on_batch_replace=self.open_batch_replace_dialog,
                asset_resolver=self._get_ref_asset_resolver(),
                initial_state=state,
            )
            mgr = self.get_ref_index_manager()
            if mgr.snapshot is not None:
                self._ref_window.browser.apply_snapshot(mgr.snapshot)
            elif not self._ref_building:
                self._ref_window.browser.set_building(True, "正在后台构建全局引用索引…")
                self.request_ref_index_build(force_full=False)
            if entity_id:
                self._ref_window.browser.focus_entity(entity_id)
            return

        self._mode.set("ref_query")
        self._on_mode_change()
        if self._ref_query_frame is not None and entity_id:
            self._ref_query_frame.focus_entity(entity_id)

    def _can_fallback_to_browse(self, target: mri.RefJumpTarget) -> bool:
        return bool(target.file_rel)

    def _fallback_browse_from_target(self, target: mri.RefJumpTarget) -> bool:
        if not self._can_fallback_to_browse(target):
            return False
        return self.open_in_browser(
            target.file_rel,
            table_name=target.table or None,
            group_name=target.group or None,
            row_key=target.row_key or None,
            row_idx=target.row_idx,
            field_name=target.field or None,
        )

    def open_reference_target(self, target: mri.RefJumpTarget) -> bool:
        """Unified router for jumping to any editor subview/row or read-only `browse` location."""
        mode = target.mode
        sub = target.subview
        snap = self._ref_index_mgr.snapshot if self._ref_index_mgr is not None else None
        if mode == "item_edit":
            if sub == "legion" and self._item_editor is None and snap is not None:
                lid = target.entity_id or target.row_key
                target_iid = lid if lid.startswith("IID_G0_Legion_") else f"IID_G0_Legion_{lid}"
                if target_iid not in snap.entities:
                    return self._fallback_browse_from_target(target)
            self._mode.set("item_edit")
            self._on_mode_change()
            ed = self._item_editor
            if ed is None:
                return False
            if sub == "shop":
                return ed.select_shop_row(target.group, target.row_idx if target.row_idx is not None else 0)
            if sub == "lottery":
                return ed.select_lottery_row(target.group, target.row_idx if target.row_idx is not None else 0)
            if sub == "legion":
                lid = target.entity_id or target.row_key
                if not ed.has_linked_legion_item(lid):
                    return self._fallback_browse_from_target(target)
                return ed.select_legion_by_id(lid)
            iid = target.entity_id or target.row_key
            return ed.select_item_by_id(iid)

        if mode == "skill_edit":
            self._mode.set("skill_edit")
            self._on_mode_change()
            ed = self._skill_editor
            if ed is None:
                return False
            if sub == "range":
                if not ed.select_range_group(target.group):
                    return False
                return True
            if sub == "blessing":
                return ed.select_blessing_by_id(target.entity_id or target.row_key)
            return ed.select_skill_by_id(target.entity_id or target.row_key)

        if mode == "job_edit":
            self._mode.set("job_edit")
            self._on_mode_change()
            ed = self._job_editor
            if ed is None:
                return False
            if sub == "ride" or target.table == "乗り物":
                return ed.select_ride_by_id(target.entity_id or target.row_key)
            if sub == "support" or target.table in ("支援効果", "支援テーブル"):
                return ed.select_support_group(target.group or target.entity_id or target.row_key)
            return ed.select_job_by_id(target.entity_id or target.row_key)

        if mode == "person_edit":
            if (sub == "growth" or target.table == "成長リスト") and self._person_editor is None and snap is not None:
                glid = target.group or target.entity_id or target.row_key
                if glid not in snap.glid_to_pid:
                    return self._fallback_browse_from_target(target)
            self._mode.set("person_edit")
            self._on_mode_change()
            ed = self._person_editor
            if ed is None:
                return False
            if sub == "learnset":
                if not snap:
                    return self._fallback_browse_from_target(target)
                key = mod_ref_guard.template_key("person_learnset", target.group)
                owners = snap.template_users.get(key, ())
                if not owners:
                    return self._fallback_browse_from_target(target)
                return ed.select_learnset(owners[0].row_key, target.group, target.row_idx)
            if sub == "growth" or target.table == "成長リスト":
                glid = target.group or target.entity_id or target.row_key
                if ed.find_person_for_growth_group(glid) is None:
                    return self._fallback_browse_from_target(target)
                return ed.select_growth_group(glid)
            return ed.select_person_by_id(target.entity_id or target.row_key)

        if mode == "map_edit":
            disp = target.dispos_name or (Path(target.file_rel).stem if target.file_rel.startswith("Dispos/") else "")
            if self._map_editor is None and snap is not None and disp not in snap.playable_dispos:
                return self._fallback_browse_from_target(target)
            self._mode.set("map_edit")
            self._on_mode_change()
            ed = self._map_editor
            if ed is None:
                return False
            if ed.find_stage_by_dispos(disp) is None:
                return self._fallback_browse_from_target(target)
            return ed.select_stage_unit(disp, target.group, target.row_idx)

        return self._fallback_browse_from_target(target)

    def _open_skill_in_editor(self, sid: str) -> None:
        self._mode.set("skill_edit")
        self._on_mode_change()
        if self._skill_editor is not None:
            self._skill_editor.select_skill_by_id(sid)

    def _open_item_in_editor(self, iid: str) -> None:
        self._mode.set("item_edit")
        self._on_mode_change()
        if self._item_editor is not None:
            self._item_editor.select_item_by_id(iid)

    def _open_person_in_editor(self, pid: str) -> None:
        self._mode.set("person_edit")
        self._on_mode_change()
        if self._person_editor is not None:
            self._person_editor.select_person_by_id(pid)

    def _open_job_in_editor(self, jid: str) -> None:
        self._mode.set("job_edit")
        self._on_mode_change()
        if self._job_editor is not None:
            self._job_editor.select_job_by_id(jid)

    def _refresh_views_after_batch_replace(self, result: mrr.BatchReplaceResult) -> None:
        if self._item_editor is not None and self._item_editor.session is not None:
            self._item_editor.refresh_all_views(force=True)
        if self._skill_editor is not None and self._skill_editor.session is not None:
            self._skill_editor.refresh_all_views(force=True)
        if self._job_editor is not None and self._job_editor.session is not None:
            self._job_editor.refresh_all_views(force=True)
        if self._person_editor is not None and self._person_editor.session is not None:
            self._person_editor.refresh_all_views(force=True)
        if self._map_editor is not None and self._map_editor.session is not None:
            self._map_editor.refresh_all_views(force=True)
        self._sync_global_action_buttons()
        self.status_var.set(
            f"批量{'替换' if result.mode == 'replace' else '解除'}完成："
            f"{result.operation_count} 项操作 / {result.affected_ref_count} 处引用 · {len(result.touched_files)} 个文件（仅内存）"
        )

    def _refresh_ref_index_after_batch_replace(self, _result: mrr.BatchReplaceResult) -> mri.GlobalRefSnapshot:
        mgr = self.get_ref_index_manager()
        mgr.set_roots(self._vanilla_raw_dir, self.mod_dir)
        snap = mgr.refresh()
        self._broadcast_ref_snapshot(snap)
        return snap

    def open_batch_replace_dialog(
        self,
        source_id: str,
        *,
        initial_mode: str = "replace",
        from_delete: bool = False,
    ) -> mrr.BatchReplaceResult | None:
        """Orchestrate G0/draft gates, preview dialog, two-phase lazy-load execute, and post refresh."""
        bundle = self._build_global_session_bundle()
        is_g0, g0_reason = mgs.detect_g0_unsupported(bundle)
        if is_g0:
            messagebox.showinfo(
                "暂不支持 G0 模式",
                f"当前为 G0 增量 Mod，已禁用跨会话批量替换/解除引用：\n{g0_reason}",
                parent=self,
            )
            return None

        draft_pages, _undetectable = self._check_unapplied_drafts()
        if draft_pages:
            messagebox.showwarning(
                "存在未应用草稿",
                f"检测到以下页面存在未应用的表单草稿：{'、'.join(draft_pages)}\n\n"
                "已阻止批量替换并保留当前输入，请先在对应页面应用或放弃草稿后再试。",
                parent=self,
            )
            return None

        try:
            snap = self.ensure_fresh_guard_snapshot()
        except Exception as exc:
            messagebox.showerror("无法打开批量替换", str(exc), parent=self)
            return None

        dlg = BatchReplaceDialog(
            self,
            self.get_ref_index_manager(),
            source_id,
            snapshot=snap,
            initial_mode=initial_mode,
            palette=self.palette,
        )
        decision = dlg.show()
        if decision.action == "jump" and decision.jump_target is not None:
            self.open_reference_target(decision.jump_target)
            return None
        if decision.action != "execute" or decision.plan is None:
            return None

        # Re-check G0 & unapplied drafts right before executing
        is_g0_now, g0_reason_now = mgs.detect_g0_unsupported(self._build_global_session_bundle())
        if is_g0_now:
            messagebox.showinfo("暂不支持 G0 模式", g0_reason_now, parent=self)
            return None
        draft_now, _ = self._check_unapplied_drafts()
        if draft_now:
            messagebox.showwarning(
                "存在未应用草稿",
                f"检测到未应用的表单草稿：{'、'.join(draft_now)}，已取消执行。",
                parent=self,
            )
            return None

        try:
            res = mrr.execute_batch_replace(
                self.get_ref_index_manager(),
                decision.plan,
                decision.selected_ids,
                session_loader=self._ensure_sessions_for_batch,
                on_refresh_ui=self._refresh_views_after_batch_replace,
                on_refresh_index=self._refresh_ref_index_after_batch_replace,
            )
        except Exception as exc:
            messagebox.showerror("批量替换失败", str(exc), parent=self)
            return None

        lines = [
            f"已完成批量{'替换' if res.mode == 'replace' else '解除'}（仅写入内存，未直接落盘）：",
            f"• 实际操作数：{res.operation_count}",
            f"• 受影响引用数：{res.affected_ref_count}",
            f"• 涉及文件：{len(res.touched_files)} 个",
            f"• 不可自动替换 / 剩余手动处理：{res.manual_count} 项",
        ]
        if res.lazy_loaded_sessions:
            lines.append(f"• 已按需懒加载会话：{', '.join(res.lazy_loaded_sessions)}")
        if from_delete and res.post_snapshot is not None:
            try:
                rem = mod_ref_guard.check_delete_dependencies(res.post_snapshot, source_id)
                lines.append(f"• 剩余托管阻断引用：{len(rem.managed_blockers)} 处")
            except Exception as exc:
                lines.append(f"• 剩余托管引用复查失败：{exc}")
        if res.readonly_scan_warnings:
            lines.append(f"\n⚠ 只读文件扫描警告（以下只读文件解析失败，引用统计可能不完整，共 {len(res.readonly_scan_warnings)} 条）：")
            lines.extend(f"• {w}" for w in res.readonly_scan_warnings[:6])
            if len(res.readonly_scan_warnings) > 6:
                lines.append(f"• …其余 {len(res.readonly_scan_warnings) - 6} 条已省略")
        if res.ui_refresh_error or res.index_refresh_error or res.readonly_scan_warnings:
            if res.ui_refresh_error:
                lines.append(f"\n⚠ 界面刷新失败（数据已写入内存，请切页或手动刷新视图）：{res.ui_refresh_error}")
            if res.index_refresh_error:
                lines.append(f"\n⚠ 引用索引刷新失败（已标记失效等待重建）：{res.index_refresh_error}")
            messagebox.showwarning("批量处理已完成（含风险/刷新提醒）", "\n".join(lines), parent=self)
        else:
            messagebox.showinfo("批量处理完成", "\n".join(lines), parent=self)
        return res
