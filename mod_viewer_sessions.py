"""mod_viewer_sessions.py - Session lifecycle, drafts, global save/export & companion sync mixin."""
from __future__ import annotations

from pathlib import Path
from tkinter import filedialog, messagebox
from typing import Any

import gamedata_bin as gb
import item_config as ic
import job_config as jc
import map_config as mc
import mod_global_save as mgs
import mod_project as mp
import mod_ref_replace as mrr
from mod_viewer_models import HERE
import person_config as pc


class ModViewerSessionsMixin:
    """Session staging/commit, unsaved/draft checks, global save/export, and editor loaders."""

    def _unsaved_editor_parts(
        self,
        *,
        editors: tuple[str, ...] = ("item_edit", "skill_edit", "job_edit", "person_edit", "map_edit"),
    ) -> list[str]:
        parts: list[str] = []
        item_skill_summary: list[str] = []
        item_skill_included = False
        if "item_edit" in editors and self._item_editor is not None:
            has_item_draft = bool(
                callable(getattr(self._item_editor, "has_unapplied_draft", None))
                and self._item_editor.has_unapplied_draft()
            )
            if self._item_editor.has_unsaved_changes():
                if self._item_editor.session is not None and not item_skill_included:
                    item_skill_summary.extend(self._item_editor.session.unsaved_summary())
                    item_skill_included = True
                if has_item_draft:
                    item_skill_summary.append("道具与商店表单有未应用草稿")
        if "skill_edit" in editors and self._skill_editor is not None:
            has_skill_draft = bool(
                callable(getattr(self._skill_editor, "has_unapplied_draft", None))
                and self._skill_editor.has_unapplied_draft()
            )
            if self._skill_editor.has_unsaved_changes():
                if self._skill_editor.session is not None and not item_skill_included:
                    item_skill_summary.extend(self._skill_editor.session.unsaved_summary())
                    item_skill_included = True
                if has_skill_draft:
                    item_skill_summary.append("特技与加护表单有未应用草稿")
        if (
            not item_skill_included
            and ("item_edit" in editors or "skill_edit" in editors)
            and self._shared_item_skill_session is not None
            and self._shared_item_skill_session.has_unsaved_changes()
        ):
            item_skill_summary.extend(self._shared_item_skill_session.unsaved_summary())
            item_skill_included = True
        if item_skill_summary:
            parts.append(f"• Item / Skill 编辑器: {', '.join(item_skill_summary)}")
        if "job_edit" in editors:
            j_sess = self._active_job_session()
            if j_sess is not None and (
                (self._job_editor is not None and self._job_editor.has_unsaved_changes())
                or j_sess.has_unsaved_changes()
            ):
                job_parts = list(j_sess.unsaved_summary())
                if self._job_editor is not None and self._job_editor.has_unapplied_draft():
                    job_parts.append("当前表单有未应用草稿")
                items = ", ".join(job_parts) or "未保存修改"
                parts.append(f"• 兵种与转职编辑器: {items}")
        if "person_edit" in editors:
            p_sess = self._active_person_session()
            if p_sess is not None and (
                (self._person_editor is not None and self._person_editor.has_unsaved_changes())
                or p_sess.has_unsaved_changes()
            ):
                person_parts = list(p_sess.unsaved_summary())
                if self._person_editor is not None and callable(getattr(self._person_editor, "has_unapplied_draft", None)) and self._person_editor.has_unapplied_draft():
                    person_parts.append("当前表单有未应用草稿")
                items = ", ".join(person_parts) or "未保存修改"
                parts.append(f"• 角色与立绘编辑器: {items}")
        if "map_edit" in editors:
            m_sess = self._active_map_session()
            if m_sess is not None:
                nb, nt = m_sess.dirty_summary()
                has_map_draft = bool(
                    self._map_editor is not None
                    and callable(getattr(self._map_editor, "has_unapplied_draft", None))
                    and self._map_editor.has_unapplied_draft()
                )
                map_parts: list[str] = []
                if nb or nt:
                    map_parts.append(f"{nb} 个 .bin / {nt} 张地形")
                if has_map_draft:
                    map_parts.append("当前表单有未应用草稿")
                if map_parts:
                    parts.append(f"• 地图配置编辑器: {', '.join(map_parts)}")
        return parts

    def _confirm_discard_unsaved(
        self,
        action_label: str,
        *,
        editors: tuple[str, ...] = ("item_edit", "skill_edit", "job_edit", "person_edit", "map_edit"),
    ) -> bool:
        parts = self._unsaved_editor_parts(editors=editors)
        if not parts:
            return True
        return bool(
            messagebox.askyesno(
                "存在未保存的修改",
                f"当前存在尚未保存/导出的编辑内容：\n"
                + "\n".join(parts)
                + f"\n\n执行「{action_label}」将会重新加载并丢弃这些修改，确认继续吗？",
                parent=self,
            )
        )

    def _active_job_session(self) -> jc.JobConfigSession | None:
        if self._job_editor is not None and self._job_editor.session is not None:
            return self._job_editor.session
        return self._lazy_job_session

    def _active_person_session(self) -> pc.PersonConfigSession | None:
        if self._person_editor is not None and self._person_editor.session is not None:
            return self._person_editor.session
        return self._lazy_person_session

    def _active_map_session(self) -> mc.MapConfigSession | None:
        if self._map_editor is not None and self._map_editor.session is not None:
            return self._map_editor.session
        return self._lazy_map_session

    def _build_global_session_bundle(self) -> mgs.GlobalSessionBundle:
        van_root = self.vanilla_dir.parent if self.vanilla_dir.name == "GameData" else self.vanilla_dir
        mod_root = mp.resolve_mod_data_root(self.mod_dir) if self.mod_dir else None
        return mgs.GlobalSessionBundle(
            vanilla_root=van_root,
            mod_data_root=mod_root,
            romfs_root=self._romfs_dir,
            item_skill_session=self._shared_item_skill_session,
            job_session=self._active_job_session(),
            person_session=self._active_person_session(),
            map_session=self._active_map_session(),
        )

    def _sync_global_action_buttons(self) -> None:
        if not hasattr(self, "_save_all_btn") or not hasattr(self, "_export_all_romfs_btn"):
            return
        bundle = self._build_global_session_bundle()
        is_g0, g0_reason = mgs.detect_g0_unsupported(bundle)
        self._global_g0_blocked_reason = g0_reason if is_g0 else ""
        if is_g0:
            self._save_all_btn.configure(state="disabled")
            self._export_all_romfs_btn.configure(state="disabled")
            if not self._global_g0_banner.winfo_manager():
                self._global_g0_banner.pack(fill="x", after=self._top_sep)
        else:
            if self._global_g0_banner.winfo_manager():
                self._global_g0_banner.pack_forget()
            self._export_all_romfs_btn.configure(state="normal")
            self._save_all_btn.configure(state="normal" if self.mod_dir is not None else "disabled")

    def _check_unapplied_drafts(self) -> tuple[list[str], list[str]]:
        draft_pages: list[str] = []
        undetectable_pages: list[str] = []
        editor_specs = (
            ("道具与商店", self._item_editor),
            ("特技与加护", self._skill_editor),
            ("兵种与转职", self._job_editor),
            ("角色与立绘", self._person_editor),
            ("地图与关卡", self._map_editor),
        )
        for label, ed in editor_specs:
            if ed is None or getattr(ed, "session", None) is None:
                continue
            draft_fn = getattr(ed, "has_unapplied_draft", None)
            if callable(draft_fn):
                if draft_fn():
                    draft_pages.append(label)
            else:
                undetectable_pages.append(label)
        return draft_pages, undetectable_pages

    def _confirm_global_action(
        self,
        *,
        action_title: str,
        target_path: Path,
        summary: mgs.GlobalChangeSummary,
        undetectable_pages: list[str],
        is_export: bool,
    ) -> bool:
        mod_lines = [f"• {name}: {', '.join(items)}" for name, items in summary.modules]
        lines = [
            f"即将执行「{action_title}」，涉及以下已应用的修改：",
            *mod_lines,
            "",
        ]
        if is_export:
            revert_cnt = len(summary.reverted_paths)
            extra_parts: list[str] = []
            if revert_cnt:
                extra_parts.append(f"其中 {revert_cnt} 个已恢复原版，不会带回旧底稿")
            if summary.base_mod_copy_count:
                extra_parts.append(f"另保留当前 Mod 原有文件 {summary.base_mod_copy_count} 个")
            extra_txt = f"（{'；'.join(extra_parts)}）" if extra_parts else ""
            lines.append(f"涉及变更文件：{summary.file_count} 个{extra_txt}")
        else:
            lines.append(f"待写入文件：{summary.file_count} 个（沿用现有 .bak 备份规则）")
        lines.append(f"目标路径：{target_path}")
        if summary.has_person_both_sides:
            lines.append("提示：角色与地图均修改了 Person.bin，将按共同底稿执行三路合并。")
        lines.append("")
        if undetectable_pages:
            lines.append(
                f"注意：仅处理已应用到会话的内容；{'、'.join(undetectable_pages)} 页面暂无草稿检测，"
                "请确认已先点击对应表单的「应用」按钮。"
            )
        else:
            lines.append("注意：仅处理已应用到会话的内容。")
        return bool(messagebox.askokcancel(action_title, "\n".join(lines), parent=self))

    def _snapshot_editor_selections(self) -> dict[str, Any]:
        snap: dict[str, Any] = {}
        if self._item_editor is not None and self._item_editor.session is not None:
            idx = self._item_editor._cur_item_idx
            rows = self._item_editor.session.items_table().rows
            iid = rows[idx].key if (idx is not None and 0 <= idx < len(rows)) else None
            snap["item"] = {"iid": iid, "subview": self._item_editor._subview.get()}
        if self._skill_editor is not None and self._skill_editor.session is not None:
            idx = self._skill_editor._cur_skill_idx
            tbl = self._skill_editor.session.skill_table()
            sid = tbl.rows[idx].key if (tbl is not None and idx is not None and 0 <= idx < len(tbl.rows)) else None
            snap["skill"] = {"sid": sid, "subview": self._skill_editor._subview.get()}
        if self._job_editor is not None and self._job_editor.session is not None:
            snap["job"] = {"jid": self._job_editor._cur_jid}
        if self._person_editor is not None and self._person_editor.session is not None:
            snap["person"] = {"pid": self._person_editor._cur_pid}
        if self._map_editor is not None and self._map_editor.session is not None:
            snap["map"] = self._map_editor.snapshot_selection()
        return snap

    def _restore_editor_selections(self, snap: dict[str, Any]) -> None:
        item_snap = snap.get("item")
        if item_snap and self._item_editor is not None and self._item_editor.session is not None:
            if item_snap.get("iid"):
                self._item_editor.select_item_by_id(item_snap["iid"])
            sub = item_snap.get("subview")
            if sub and self._item_editor._subview.get() != sub:
                self._item_editor._subview.set(sub)
                self._item_editor._on_subview_change()
        skill_snap = snap.get("skill")
        if skill_snap and self._skill_editor is not None and self._skill_editor.session is not None:
            if skill_snap.get("sid"):
                self._skill_editor.select_skill_by_id(skill_snap["sid"])
            sub = skill_snap.get("subview")
            if sub and self._skill_editor._subview.get() != sub:
                self._skill_editor._subview.set(sub)
                self._skill_editor._on_subview_change()
        job_snap = snap.get("job")
        if job_snap and self._job_editor is not None and self._job_editor.session is not None:
            if job_snap.get("jid"):
                self._job_editor.select_job_by_id(job_snap["jid"])
        person_snap = snap.get("person")
        if person_snap and self._person_editor is not None and self._person_editor.session is not None:
            if person_snap.get("pid"):
                self._person_editor.select_person_by_id(person_snap["pid"])
        map_snap = snap.get("map")
        if map_snap and self._map_editor is not None and self._map_editor.session is not None:
            self._map_editor.restore_selection(map_snap)

    def _on_save_all(self) -> bool:
        bundle = self._build_global_session_bundle()
        is_g0, g0_reason = mgs.detect_g0_unsupported(bundle)
        if is_g0:
            messagebox.showinfo("暂不支持 G0 模式", g0_reason, parent=self)
            return False
        if self.mod_dir is None:
            messagebox.showinfo("提示", "当前未加载普通 Mod 目录，请改用「统一导出 RomFS…」。", parent=self)
            return False

        draft_pages, undetectable_pages = self._check_unapplied_drafts()
        if draft_pages:
            messagebox.showwarning(
                "存在未应用草稿",
                f"检测到以下页面存在未应用的表单草稿：{'、'.join(draft_pages)}\n\n"
                "已停止保存并保留当前输入，请先在对应页面应用或放弃草稿后再试。",
                parent=self,
            )
            return False

        try:
            summary = mgs.preview_global_changes(bundle)
        except Exception as exc:
            messagebox.showerror("保存全部失败", str(exc), parent=self)
            return False
        if not summary.has_changes:
            messagebox.showinfo(
                "无改动",
                "当前没有已应用的未保存改动。\n（若刚在表单中修改了内容，请先点击对应页面的「应用」按钮。）",
                parent=self,
            )
            return False

        target_root = mp.resolve_mod_data_root(self.mod_dir)
        if not self._confirm_global_action(
            action_title="保存全部",
            target_path=target_root,
            summary=summary,
            undetectable_pages=undetectable_pages,
            is_export=False,
        ):
            return False

        sel_snap = self._snapshot_editor_selections()
        try:
            res = mgs.save_all_to_mod_dir(bundle, target_data_root=target_root)
        except Exception as exc:
            messagebox.showerror("保存全部失败", str(exc), parent=self)
            return False

        # Reload all loaded sessions from saved disk state & restore current selections
        try:
            staged = self._stage_editor_sessions(self.vanilla_dir, self.mod_dir)
            self._commit_editor_sessions(staged)
            self._restore_editor_selections(sel_snap)
        except Exception:
            # Sessions are already synced in-place; refresh all visible editor views as fallback
            self._sync_item_skill_views()
            self._sync_job_views()
            if self._map_editor is not None:
                self._map_editor._update_dirty_lbl()

        self._bin_cache.clear()
        self._bin_cache_sig.clear()
        self._diff_cache.clear()
        self._sync_global_action_buttons()
        self._notify_ref_index_changed(full=False)
        if self._mode.get() == "diff":
            self._reload()

        n_files = len(res.get("rel_paths", []))
        self.status_var.set(f"保存全部完成：已写入 {n_files} 个文件至 {target_root}")
        msg_lines = [
            f"已成功保存 {n_files} 个文件到：",
            str(target_root),
        ]
        if res.get("merged_person"):
            msg_lines.append("（已完成角色与地图对 Person.bin 的三路合并并同步双方会话）")
        warns = res.get("warnings") or []
        if warns:
            msg_lines.append("\n注意事项：")
            msg_lines.extend(f"• {w}" for w in warns[:6])
        messagebox.showinfo("保存全部完成", "\n".join(msg_lines), parent=self)
        return True

    def _on_export_unified_romfs(self, target_dir: Path | None = None) -> bool:
        bundle = self._build_global_session_bundle()
        is_g0, g0_reason = mgs.detect_g0_unsupported(bundle)
        if is_g0:
            messagebox.showinfo("暂不支持 G0 模式", g0_reason, parent=self)
            return False

        draft_pages, undetectable_pages = self._check_unapplied_drafts()
        if draft_pages:
            messagebox.showwarning(
                "存在未应用草稿",
                f"检测到以下页面存在未应用的表单草稿：{'、'.join(draft_pages)}\n\n"
                "已停止导出并保留当前输入，请先在对应页面应用或放弃草稿后再试。",
                parent=self,
            )
            return False

        masked_bins = mrr.find_export_masked_duplicate_bins(bundle)
        if masked_bins:
            messagebox.showerror(
                "统一导出已阻断",
                "检测到以下文件包含与原版同名的重复分组，继续统一导出会导致其被误判为「已恢复原版」而静默遗漏：\n\n"
                + "\n".join(f"• {p}" for p in masked_bins)
                + "\n\n已中止统一导出以防数据丢失。可使用「保存全部」保留当前 Mod，或先消除与原版同名的重复分组后再导出。",
                parent=self,
            )
            return False

        try:
            summary = mgs.preview_global_changes(bundle)
        except Exception as exc:
            messagebox.showerror("统一导出失败", str(exc), parent=self)
            return False
        if not summary.has_changes:
            messagebox.showinfo(
                "无改动",
                "当前没有已应用的未保存改动。\n（若刚在表单中修改了内容，请先点击对应页面的「应用」按钮。）",
                parent=self,
            )
            return False

        if target_dir is None:
            picked = filedialog.askdirectory(
                title="选择空的统一导出目录（将在其下生成一层 romfs/）",
                initialdir=str(HERE),
                parent=self,
            )
            if not picked:
                return False
            selected_dir = Path(picked)
        else:
            selected_dir = Path(target_dir)

        try:
            _raw_dir, out_romfs, _deliver_in_place = mgs.validate_export_target_dir(bundle, selected_dir)
        except Exception as exc:
            messagebox.showerror("导出目录无效", str(exc), parent=self)
            return False

        if not self._confirm_global_action(
            action_title="统一导出 RomFS",
            target_path=out_romfs,
            summary=summary,
            undetectable_pages=undetectable_pages,
            is_export=True,
        ):
            return False

        try:
            res = mgs.export_unified_romfs(bundle, selected_dir)
        except Exception as exc:
            messagebox.showerror("统一导出失败", str(exc), parent=self)
            return False

        n_written = len(res.get("rel_paths", []))
        n_copied = int(res.get("copied_base_files", 0))
        n_reverted = len(res.get("reverted_paths", []))
        self.status_var.set(f"统一导出完成：{res['target']}（变更 {n_written} 个，保留底稿 {n_copied} 个）")
        msg_lines = [
            f"已成功导出到：{res['target']}",
            f"写入变更文件：{n_written} 个",
        ]
        if n_reverted:
            msg_lines.append(f"恢复原版移除：{n_reverted} 个")
        if n_copied:
            msg_lines.append(f"保留当前 Mod 底稿文件：{n_copied} 个")
        msg_lines.append("（原会话、源 Mod 与未保存标记均保持不变）")
        warns = res.get("warnings") or []
        if warns:
            msg_lines.append("\n注意事项：")
            msg_lines.extend(f"• {w}" for w in warns[:6])
        messagebox.showinfo("统一导出完成", "\n".join(msg_lines), parent=self)
        return True

    def _stage_editor_sessions(
        self,
        van_gd: Path,
        mod_gd: Path | None,
    ) -> dict[str, Any]:
        van_root = van_gd.parent if van_gd.name == "GameData" else van_gd
        mod_root = mp.resolve_mod_data_root(mod_gd) if mod_gd else None
        staged: dict[str, Any] = {}
        need_iss = (
            self._item_editor is not None
            or self._skill_editor is not None
            or self._job_editor is not None
            or self._person_editor is not None
        )
        if need_iss:
            iss = ic.ItemConfigSession(van_root, mod_root)
            iss._live_companion_bins_provider = self._live_companion_bins
            staged["iss"] = iss
        if self._job_editor is not None:
            staged["job"] = jc.JobConfigSession(
                van_root,
                mod_root,
                item_skill_session=staged["iss"],
            )
        if self._map_editor is not None:
            msess = mc.MapConfigSession(van_root, mod_root, job_session=staged.get("job"))
            # Eagerly parse BattleField.bin during staging so set_session() cannot fail mid-switch
            msess.stages()
            staged["map"] = msess
        if self._person_editor is not None:
            staged["person"] = pc.PersonConfigSession(
                van_root,
                mod_root,
                item_skill_session=staged["iss"],
                job_session=staged.get("job"),
            )
            if "job" in staged:
                staged["job"].attach_companions(person_session=staged["person"])
        return staged

    def _commit_editor_sessions(self, staged: dict[str, Any]) -> None:
        prev_iss = self._shared_item_skill_session
        prev_lazy = (self._lazy_job_session, self._lazy_person_session, self._lazy_map_session)
        prev_map = self._map_editor.session if self._map_editor is not None else None
        prev_job = self._job_editor.session if self._job_editor is not None else None
        prev_person = self._person_editor.session if self._person_editor is not None else None
        try:
            self._lazy_job_session = None
            self._lazy_person_session = None
            self._lazy_map_session = None
            if "iss" in staged:
                self._shared_item_skill_session = staged["iss"]
                if self._item_editor is not None:
                    self._item_editor.set_session(staged["iss"])
                if self._skill_editor is not None:
                    self._skill_editor.set_session(staged["iss"])
            else:
                self._shared_item_skill_session = None
            if "map" in staged and self._map_editor is not None:
                self._map_editor.set_session(staged["map"])
            if "job" in staged and self._job_editor is not None:
                self._job_editor.set_session(staged["job"])
            if "person" in staged and self._person_editor is not None:
                self._person_editor.set_session(staged["person"])
        except Exception:
            self._shared_item_skill_session = prev_iss
            self._lazy_job_session, self._lazy_person_session, self._lazy_map_session = prev_lazy
            if prev_iss is not None:
                if self._item_editor is not None and self._item_editor.session is not prev_iss:
                    try:
                        self._item_editor.set_session(prev_iss)
                    except Exception:
                        pass
                if self._skill_editor is not None and self._skill_editor.session is not prev_iss:
                    try:
                        self._skill_editor.set_session(prev_iss)
                    except Exception:
                        pass
            if self._map_editor is not None and prev_map is not None and self._map_editor.session is not prev_map:
                try:
                    self._map_editor.set_session(prev_map)
                except Exception:
                    pass
            if self._job_editor is not None and prev_job is not None and self._job_editor.session is not prev_job:
                try:
                    self._job_editor.set_session(prev_job)
                except Exception:
                    pass
            if self._person_editor is not None and prev_person is not None and self._person_editor.session is not prev_person:
                try:
                    self._person_editor.set_session(prev_person)
                except Exception:
                    pass
            raise

    def _live_companion_bins(self) -> tuple[dict[str, list[gb.BinFile]], Any]:
        bins_by_rel: dict[str, list[gb.BinFile]] = {}
        revs: list[Any] = []
        ps = self._active_person_session()
        if ps is not None:
            for rel, slot in (("Person.bin", "person"), ("Growth.bin", "growth"), ("Costume.bin", "costume")):
                bf = ps.cur_bins.get(slot)
                if bf is not None:
                    bins_by_rel.setdefault(rel, []).append(bf)
            revs.append(("person", id(ps), int(getattr(ps, "_session_rev", 0)), int(getattr(ps, "_edit_seq", 0))))
        js = self._active_job_session()
        if js is not None:
            bins_by_rel.setdefault("Job.bin", []).append(js.cur_job)
            revs.append(("job", id(js), int(getattr(js, "_session_rev", 0)), int(getattr(js, "_edit_seq", 0))))
        ms = self._active_map_session()
        if ms is not None:
            for rel in ("Person.bin", "Growth.bin", "Costume.bin"):
                bf = ms._cur_bins.get(rel)
                if bf is not None:
                    bins_by_rel.setdefault(rel, []).append(bf)
            revs.append(("map", id(ms), int(getattr(ms, "_edit_seq", 0))))
        if not revs:
            return {}, -1
        return bins_by_rel, tuple(revs)

    def _ensure_shared_item_skill_session(self) -> ic.ItemConfigSession:
        if self._shared_item_skill_session is None:
            van_root = self.vanilla_dir.parent if self.vanilla_dir.name == "GameData" else self.vanilla_dir
            mod_root = mp.resolve_mod_data_root(self.mod_dir) if self.mod_dir else None
            iss = ic.ItemConfigSession(van_root, mod_root)
            iss._live_companion_bins_provider = self._live_companion_bins
            self._shared_item_skill_session = iss
        return self._shared_item_skill_session

    def _sync_item_skill_views(self) -> None:
        if self._item_editor is not None and self._item_editor.session is not None:
            self._item_editor.refresh_all_views()
        if self._skill_editor is not None and self._skill_editor.session is not None:
            self._skill_editor.refresh_all_views()
        if self._job_editor is not None and self._job_editor.session is not None:
            self._job_editor.refresh_all_views()
        if self._person_editor is not None and self._person_editor.session is not None:
            self._person_editor.refresh_item_skill_references()
        self._notify_ref_index_changed(full=False)

    def _sync_job_views(self) -> None:
        if self._person_editor is not None and self._person_editor.session is not None:
            self._person_editor.refresh_job_references()
        if self._map_editor is not None and self._map_editor.session is not None:
            self._map_editor.refresh_job_references()
        self._notify_ref_index_changed(full=False)

    def _ensure_sessions_for_batch(self, session_keys: set[str]) -> None:
        """Lazily create only missing sessions without mutating pre-existing sessions."""
        van_root = self.vanilla_dir.parent if self.vanilla_dir.name == "GameData" else self.vanilla_dir
        mod_root = mp.resolve_mod_data_root(self.mod_dir) if self.mod_dir else None
        if ("item_skill" in session_keys or "job" in session_keys or "person" in session_keys):
            if self._shared_item_skill_session is None:
                self._ensure_shared_item_skill_session()
        if "job" in session_keys and self._active_job_session() is None:
            js = jc.JobConfigSession(
                van_root,
                mod_root,
                item_skill_session=self._shared_item_skill_session,
            )
            if self._job_editor is not None:
                self._job_editor.set_session(js)
            else:
                self._lazy_job_session = js
        if "person" in session_keys and self._active_person_session() is None:
            ps = pc.PersonConfigSession(
                van_root,
                mod_root,
                item_skill_session=self._shared_item_skill_session,
                job_session=self._active_job_session(),
            )
            if self._person_editor is not None:
                self._person_editor.set_session(ps)
            else:
                self._lazy_person_session = ps
        if "map" in session_keys and self._active_map_session() is None:
            ms = mc.MapConfigSession(
                van_root,
                mod_root,
                job_session=self._active_job_session(),
            )
            if self._map_editor is not None:
                self._map_editor.set_session(ms)
            else:
                self._lazy_map_session = ms

    def _load_map_editor(self) -> None:
        if self._map_editor is None:
            return
        if self._lazy_map_session is not None:
            ms = self._lazy_map_session
            self._lazy_map_session = None
            js = self._active_job_session()
            if js is not None:
                ms.attach_job_session(js)
            self._map_editor.set_session(ms)
            return
        van_root = self.vanilla_dir.parent if self.vanilla_dir.name == "GameData" else self.vanilla_dir
        mod_root = mp.resolve_mod_data_root(self.mod_dir) if self.mod_dir else None
        js = self._active_job_session()
        self._map_editor.load_session(van_root, mod_root, job_session=js)

    def _load_item_editor(self) -> None:
        if self._item_editor is None:
            return
        self._item_editor.set_session(self._ensure_shared_item_skill_session())

    def _load_skill_editor(self) -> None:
        if self._skill_editor is None:
            return
        self._skill_editor.set_session(self._ensure_shared_item_skill_session())

    def _load_job_editor(self) -> None:
        if self._job_editor is None:
            return
        if self._lazy_job_session is not None:
            js = self._lazy_job_session
            self._lazy_job_session = None
            js.attach_companions(
                item_skill_session=self._ensure_shared_item_skill_session(),
                person_session=self._active_person_session(),
            )
            self._job_editor.set_session(js)
        else:
            van_root = self.vanilla_dir.parent if self.vanilla_dir.name == "GameData" else self.vanilla_dir
            mod_root = mp.resolve_mod_data_root(self.mod_dir) if self.mod_dir else None
            ps = self._active_person_session()
            self._job_editor.load_session(
                van_root,
                mod_root,
                item_skill_session=self._ensure_shared_item_skill_session(),
                person_session=ps,
            )
        ps = self._active_person_session()
        if ps is not None and self._job_editor.session is not None:
            ps.attach_job_session(self._job_editor.session)
        ms = self._active_map_session()
        if ms is not None and self._job_editor.session is not None:
            ms.attach_job_session(self._job_editor.session)
            if self._map_editor is not None:
                self._map_editor.refresh_job_references(refresh_catalog=False)

    def _load_person_editor(self) -> None:
        if self._person_editor is None:
            return
        if self._lazy_person_session is not None:
            ps = self._lazy_person_session
            self._lazy_person_session = None
            ps.attach_job_session(self._active_job_session())
            self._person_editor.set_session(ps)
        else:
            van_root = self.vanilla_dir.parent if self.vanilla_dir.name == "GameData" else self.vanilla_dir
            mod_root = mp.resolve_mod_data_root(self.mod_dir) if self.mod_dir else None
            js = self._active_job_session()
            self._person_editor.load_session(
                van_root,
                mod_root,
                item_skill_session=self._ensure_shared_item_skill_session(),
                job_session=js,
            )
        js = self._active_job_session()
        if js is not None and self._person_editor.session is not None:
            js.attach_companions(person_session=self._person_editor.session)

    def _reload_item_skill_editors(self) -> None:
        self._shared_item_skill_session = None
        sess = self._ensure_shared_item_skill_session()
        if self._item_editor is not None:
            self._item_editor.set_session(sess)
        if self._skill_editor is not None:
            self._skill_editor.set_session(sess)
        if self._job_editor is not None and self._job_editor.session is not None:
            self._job_editor.session.attach_companions(item_skill_session=sess)
            self._job_editor.refresh_all_views()
        if self._person_editor is not None and self._person_editor.session is not None:
            self._person_editor.session._item_skill_sess = sess
            self._person_editor.refresh_item_skill_references()
