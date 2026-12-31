"""skill_config_ui.py - Interactive Tkinter Skill.bin & Skill.msbt.zst browser/editor."""
from __future__ import annotations

import mod_ref_ui as guard_ui

from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk
from typing import Any

import game_assets as ga
import item_config as ic
from mod_ui_theme import SegmentedBar
from mod_ui_widgets import (
    BaseModEditorFrame,
    ItemPickerDialog,
    SkillPickerDialog,
    TreeThumbHydrator,
)
from skill_config_ui_blessings import SkillBlessingsDlcUiMixin
from skill_config_ui_ranges import SkillRangesUiMixin
from skill_config_ui_skills import SkillMainTabUiMixin, _INTERNAL_SKILL_RE


class SkillConfigEditorFrame(
    SkillMainTabUiMixin,
    SkillRangesUiMixin,
    SkillBlessingsDlcUiMixin,
    BaseModEditorFrame,
):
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

    def _svar(self, name: str, default: str = "") -> tk.StringVar:
        if name not in self.s_vars:
            self.s_vars[name] = tk.StringVar(value=default)
        return self.s_vars[name]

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

    def _pick_romfs_dir(self) -> None:
        self._pick_romfs_dir_dialog("选择游戏完整 RomFS 目录（含 Layout/Textures/Icon_Skill.arc.zst 等）")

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
