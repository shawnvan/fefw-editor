"""item_config_ui.py - Interactive Tkinter Item.bin browser & editor frame."""
from __future__ import annotations

import mod_ref_ui as guard_ui

from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk
from typing import Any

import game_assets as ga
import item_config as ic
from item_config_ui_items import ItemMainTabUiMixin, _DERIVED_ITEM_RE
from item_config_ui_linked import ItemLinkedTabUiMixin
from item_config_ui_subtables import ItemSubtablesUiMixin
from mod_ui_theme import SegmentedBar
from mod_ui_widgets import (
    BaseModEditorFrame,
    ItemPickerDialog,
    SkillPickerDialog,
    TreeThumbHydrator,
)


class ItemConfigEditorFrame(
    ItemMainTabUiMixin,
    ItemLinkedTabUiMixin,
    ItemSubtablesUiMixin,
    BaseModEditorFrame,
):
    """Full Item.bin browser and editor embedded inside ModViewerApp."""

    def __init__(
        self,
        master: tk.Misc,
        palette: dict[str, str],
        status_cb,
        *,
        on_open_skill=None,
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
        self._on_open_skill = on_open_skill
        self._on_open_global_ref = on_open_global_ref
        self._on_jump_ref = on_jump_ref
        self._ref_index_provider = ref_index_provider
        self._on_data_changed = on_data_changed
        self.session: ic.ItemConfigSession | None = None
        self.asset_resolver = ga.GameAssetResolver(romfs_root=romfs_dir)

        self._subview = tk.StringVar(value="items")
        self._cur_item_idx: int | None = None
        self._cur_shop_group: str | None = None
        self._cur_shop_idx: int | None = None
        self._cur_lot_group: str | None = None
        self._cur_lot_idx: int | None = None
        self._shop_grp_iid_to_idx: dict[str, int] = {}
        self._lot_grp_iid_to_idx: dict[str, int] = {}
        self._dup_shop_group_iids: set[str] = set()
        self._dup_lot_group_iids: set[str] = set()
        self._cur_val_idx: int | None = None

        self._syncing_flags = False
        self._suppress_icon_trace = False
        self._suppress_select_guard = False
        self._suppress_search_trace = False
        self._rendered_rev: int = -1
        self._item_form_snapshot: tuple[Any, ...] | None = None
        self._art_form_snapshot: tuple[Any, ...] | None = None
        self._legion_form_snapshot: tuple[Any, ...] | None = None
        self._shop_form_snapshot: tuple[Any, ...] | None = None
        self._lottery_form_snapshot: tuple[Any, ...] | None = None
        self._val_form_snapshot: tuple[Any, ...] | None = None
        self._thumb_hydrator = self._register_hydrator(
            TreeThumbHydrator(
                self,
                lambda: self.item_tree,
                lambda e: self._load_item_tree_thumb(e[2], e[3], e[4], e[5], e[6], e[7]),
                is_active=lambda: self.session is not None,
                batch_size=32,
                delay_ms=14,
            )
        )
        self._item_thumb_refs = self._thumb_hydrator.refs
        self._item_icon_photo: tk.PhotoImage | None = None
        self._item_icon_combo: ttk.Combobox | None = None
        self._raw_cache: list[tuple[str, str, str, str, bool]] = []
        self._raw_q = tk.StringVar()
        self._raw_q.trace_add("write", lambda *_a: self._filter_raw_fields())
        self._build_ui()

    def set_romfs_dir(self, romfs_dir: Path | None, *, notify_parent: bool = True) -> None:
        norm = ga.resolve_romfs_root(romfs_dir)
        van_root = self.session.van_gd.parent if self.session else None
        mod_root = self.session.mod_data_root if self.session else None
        self.asset_resolver.set_roots(vanilla_root=van_root, mod_root=mod_root, romfs_root=norm)
        self._item_thumb_refs.clear()
        self._refresh_item_icon_combo_values()
        if notify_parent and self._on_romfs_change is not None:
            self._on_romfs_change(norm)
        if self.session:
            src_label = str(self.session.mod_item_path or self.session.van_item_path)
            g0_tag = " [g0-data 增量校验模式]" if self.session.is_g0_mod() else ""
            n_rows = len(self.session.items_table().rows)
            icon_info = self.asset_resolver.arc_status_summary(ga.ICON_ITEM_ARC_REL, "Icon_Item")
            self.source_lbl.configure(text=f"数据源: {src_label}{g0_tag} · 共 {n_rows} 条道具 · {icon_info}")
            keep = f"I:{self._cur_item_idx}" if self._cur_item_idx is not None else None
            self._refresh_item_list(keep_iid=keep)
            if self._cur_item_idx is not None:
                self._render_item_icon_preview()

    def apply_theme(self, palette: dict[str, str]) -> None:
        self.p = palette
        self._restyle_canvases(getattr(self, "_item_icon_canvas", None))
        if hasattr(self, "ref_panel"):
            self.ref_panel.apply_theme(palette)
        if hasattr(self, "_item_icon_canvas") and self._cur_item_idx is not None:
            self._render_item_icon_preview()

    def set_session(self, session: ic.ItemConfigSession) -> None:
        self.session = session
        self._cur_item_idx = None
        self._cur_shop_group = None
        self._cur_shop_idx = None
        self._cur_lot_group = None
        self._cur_lot_idx = None
        self._shop_grp_iid_to_idx.clear()
        self._lot_grp_iid_to_idx.clear()
        self._dup_shop_group_iids.clear()
        self._dup_lot_group_iids.clear()
        self._cur_val_idx = None
        self._rendered_rev = -1
        self._item_form_snapshot = None
        self._art_form_snapshot = None
        self._legion_form_snapshot = None
        self._shop_form_snapshot = None
        self._lottery_form_snapshot = None
        self._val_form_snapshot = None
        self.asset_resolver.set_roots(
            vanilla_root=session.van_gd.parent,
            mod_root=session.mod_data_root,
            romfs_root=self.asset_resolver.romfs_root,
        )
        self._item_thumb_refs.clear()
        self._refresh_item_icon_combo_values()

        src_label = str(self.session.mod_item_path or self.session.van_item_path)
        g0_tag = " [g0-data 增量校验模式]" if self.session.is_g0_mod() else ""
        n_rows = len(self.session.items_table().rows)
        icon_info = self.asset_resolver.arc_status_summary(ga.ICON_ITEM_ARC_REL, "Icon_Item")
        self.source_lbl.configure(text=f"数据源: {src_label}{g0_tag} · 共 {n_rows} 条道具 · {icon_info}")

        self.refresh_all_views(force=True)
        self._set_status(f"Item.bin 编辑器就绪：共 {n_rows} 条道具")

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
            keep = f"I:{self._cur_item_idx}" if self._cur_item_idx is not None else None
            self._refresh_item_list(keep_iid=keep)
            self._refresh_shop_groups()
            self._refresh_lottery_groups()
            self._refresh_value_and_category()
            self._update_dirty_lbl()
            return
        self._rendered_rev = cur_rev
        keep = f"I:{self._cur_item_idx}" if self._cur_item_idx is not None else None
        self._refresh_item_list(keep_iid=keep)
        if self._cur_item_idx is not None:
            if 0 <= self._cur_item_idx < len(self.session.items_table().rows):
                self._populate_item_form(self._cur_item_idx)
        self._refresh_shop_groups()
        self._refresh_lottery_groups()
        self._refresh_value_and_category()
        self._update_dirty_lbl()

    def _snapshot_item_form(self) -> tuple[Any, ...]:
        return (
            tuple(sorted((k, v.get()) for k, v in self.i_vars.items())),
            self._name_zh_var.get(),
            self._help_zh_text.get("1.0", "end-1c"),
        )

    def _snapshot_art_form(self) -> tuple[Any, ...]:
        return tuple(sorted((k, v.get()) for k, v in self._art_vars.items()))

    def _snapshot_legion_form(self) -> tuple[Any, ...]:
        return tuple(sorted((k, v.get()) for k, v in self._legion_vars.items()))

    def _snapshot_shop_form(self) -> tuple[Any, ...]:
        return tuple(sorted((k, v.get()) for k, v in self.s_vars.items()))

    def _snapshot_lottery_form(self) -> tuple[Any, ...]:
        return tuple(sorted((k, v.get()) for k, v in self.l_vars.items()))

    def _snapshot_val_form(self) -> tuple[str, str]:
        return (self.v_req.get(), self.v_scrap.get())

    def _patch_item_snapshot_field(self, key: str, new_val: str) -> None:
        if self._item_form_snapshot is None:
            return
        fields_t, name_zh, help_zh = self._item_form_snapshot
        fields_d = dict(fields_t)
        fields_d[key] = new_val
        self._item_form_snapshot = (tuple(sorted(fields_d.items())), name_zh, help_zh)

    def _patch_art_snapshot_field(self, key: str, new_val: str) -> None:
        if self._art_form_snapshot is None:
            return
        art_d = dict(self._art_form_snapshot)
        art_d[key] = new_val
        self._art_form_snapshot = tuple(sorted(art_d.items()))

    def _has_item_main_draft(self) -> bool:
        return bool(
            self.session
            and self._cur_item_idx is not None
            and self._item_form_snapshot is not None
            and self._snapshot_item_form() != self._item_form_snapshot
        )

    def _has_art_draft(self) -> bool:
        return bool(
            self.session
            and self._cur_art_sid
            and self._art_form_snapshot is not None
            and self._snapshot_art_form() != self._art_form_snapshot
        )

    def _has_legion_draft(self) -> bool:
        return bool(
            self.session
            and self._cur_legion_lid
            and self._legion_form_snapshot is not None
            and self._snapshot_legion_form() != self._legion_form_snapshot
        )

    def _has_shop_draft(self) -> bool:
        return bool(
            self.session
            and self._cur_shop_group
            and self._cur_shop_idx is not None
            and self._shop_form_snapshot is not None
            and self._snapshot_shop_form() != self._shop_form_snapshot
        )

    def _has_lottery_draft(self) -> bool:
        return bool(
            self.session
            and self._cur_lot_group
            and self._cur_lot_idx is not None
            and self._lottery_form_snapshot is not None
            and self._snapshot_lottery_form() != self._lottery_form_snapshot
        )

    def _has_val_draft(self) -> bool:
        return bool(
            self.session
            and self._cur_val_idx is not None
            and self._val_form_snapshot is not None
            and self._snapshot_val_form() != self._val_form_snapshot
        )

    def has_unapplied_draft(self) -> bool:
        if not self.session:
            return False
        return (
            self._has_item_main_draft()
            or self._has_art_draft()
            or self._has_legion_draft()
            or self._has_shop_draft()
            or self._has_lottery_draft()
            or self._has_val_draft()
        )

    def _guard_item_switch_draft(self, action_label: str) -> bool:
        parts: list[str] = []
        has_main = self._has_item_main_draft()
        has_art = self._has_art_draft()
        has_leg = self._has_legion_draft()
        if has_main:
            parts.append("道具主表单")
        if has_art:
            parts.append(f"关联战技 ({self._cur_art_sid})")
        if has_leg:
            parts.append(f"关联军团 ({self._cur_legion_lid})")
        if not parts:
            return True
        ans = messagebox.askyesnocancel(
            "存在未应用的表单修改",
            f"当前{'、'.join(parts)}有尚未应用的修改。\n"
            f"在「{action_label}」前是否先应用这些修改？\n\n"
            "• 是：先应用当前修改再继续\n"
            "• 否：放弃当前草稿并继续\n"
            "• 取消：留在当前条目",
            parent=self,
        )
        if ans is None:
            return False
        if ans is True:
            if has_art and not self._apply_art_edit():
                return False
            if has_leg and not self._apply_legion_edit():
                return False
            if has_main and not self._apply_item_edit():
                return False
        return True

    def has_unsaved_changes(self) -> bool:
        return bool((self.session and self.session.has_unsaved_changes()) or self.has_unapplied_draft())

    def _notify_data_changed(self) -> None:
        if callable(self._on_data_changed):
            self._on_data_changed()

    def _guard_any_item_subview_draft(self, action_label: str) -> bool:
        parts: list[str] = []
        has_main = self._has_item_main_draft()
        has_art = self._has_art_draft()
        has_leg = self._has_legion_draft()
        has_shop = self._has_shop_draft()
        has_lot = self._has_lottery_draft()
        has_val = self._has_val_draft()
        if has_main:
            parts.append("道具主表单")
        if has_art:
            parts.append(f"关联战技 ({self._cur_art_sid})")
        if has_leg:
            parts.append(f"关联军团 ({self._cur_legion_lid})")
        if has_shop:
            parts.append(f"商店商品 ({self._cur_shop_group}[{self._cur_shop_idx}])")
        if has_lot:
            parts.append(f"抽奖池 ({self._cur_lot_group}[{self._cur_lot_idx}])")
        if has_val:
            parts.append("因果价值")
        if not parts:
            return True
        ans = messagebox.askyesnocancel(
            "存在未应用的表单修改",
            f"当前{'、'.join(parts)}有尚未应用的修改。\n"
            f"在「{action_label}」前是否先应用这些修改？\n\n"
            "• 是：先应用当前修改再继续\n"
            "• 否：放弃当前草稿并继续\n"
            "• 取消：留在当前条目",
            parent=self,
        )
        if ans is None:
            return False
        if ans is True:
            if has_art and not self._apply_art_edit():
                return False
            if has_leg and not self._apply_legion_edit():
                return False
            if has_main and not self._apply_item_edit():
                return False
            if has_shop and not self._apply_shop_edit():
                return False
            if has_lot and not self._apply_lottery_edit():
                return False
            if has_val and not self._apply_val_edit():
                return False
        return True

    def _current_global_ref_id(self) -> str | None:
        if not self.session:
            return None
        sv = self._subview.get()
        if sv == "shops" and self._cur_shop_group and self._cur_shop_idx is not None:
            iid = self.s_vars["アイテム"].get().strip()
            if iid:
                return iid
        elif sv == "lottery" and self._cur_lot_group and self._cur_lot_idx is not None:
            iid = self.l_vars["アイテム"].get().strip()
            if iid:
                return iid
        if self._cur_item_idx is not None:
            rows = self.session.items_table().rows
            if 0 <= self._cur_item_idx < len(rows):
                return rows[self._cur_item_idx].key
        return None

    def _on_click_global_ref(self) -> None:
        if self._on_open_global_ref is None:
            return
        eid = self._current_global_ref_id()
        if not eid:
            messagebox.showinfo("提示", "请先选中一个道具条目后再查询全局引用。", parent=self)
            return
        self._on_open_global_ref(eid)

    def on_global_ref_snapshot(self, snapshot: Any) -> None:
        if not self.session or self._cur_item_idx is None or not hasattr(self, "ref_panel"):
            return
        rows = self.session.items_table().rows
        if 0 <= self._cur_item_idx < len(rows):
            iid = rows[self._cur_item_idx].key
            if snapshot is None:
                self._populate_local_fallback_item_refs(iid, note="目录已切换，正在重建全局引用索引（暂显示局部引用）")
                return
            self.ref_panel.populate_from_snapshot(iid, snapshot)

    def _populate_local_fallback_item_refs(self, iid: str, note: str) -> None:
        refs = self.session.find_item_references(iid)
        self.ref_panel.populate_fallback_lines(
            iid,
            [
                ("商店出售/兑换", refs["shops"]),
                ("抽奖池", refs["lotteries"]),
                ("炼成来源", refs["forge_from"]),
                ("作为修理素材", refs["repair_for"]),
                ("转换来源", refs["convert_from"]),
            ],
            note=note,
        )

    def _refresh_inline_item_refs(self, iid: str) -> None:
        if not hasattr(self, "ref_panel") or not self.session:
            return
        snap = self._ref_index_provider() if callable(self._ref_index_provider) else None
        if snap is not None:
            self.ref_panel.populate_from_snapshot(iid, snap)
            return
        self._populate_local_fallback_item_refs(iid, note="正在后台构建全局引用索引（暂显示局部引用）")

    def _build_ui(self) -> None:
        top = ttk.Frame(self, style="Section.TFrame", padding=(12, 8))
        top.pack(fill="x")

        SegmentedBar(
            top,
            self._subview,
            [
                ("items", "道具主表"),
                ("shops", "商店货架"),
                ("lottery", "抽奖掉落池"),
                ("meta", "因果价值与分类"),
            ],
            command=self._on_subview_change,
        ).pack(side="left")

        if self._on_open_global_ref is not None:
            ttk.Button(top, text="查全局引用", style="Small.TButton", command=self._on_click_global_ref).pack(
                side="right", padx=(8, 0)
            )
        self.source_lbl = ttk.Label(top, text="未加载 Item.bin", style="Muted.TLabel")
        self.source_lbl.pack(side="right")

        self._stack = ttk.Frame(self)
        self._stack.pack(fill="both", expand=True, pady=(8, 0))

        self._items_pane = ttk.PanedWindow(self._stack, orient="horizontal")
        self._shops_pane = ttk.PanedWindow(self._stack, orient="horizontal")
        self._lottery_pane = ttk.PanedWindow(self._stack, orient="horizontal")
        self._meta_pane = ttk.PanedWindow(self._stack, orient="horizontal")

        self._build_items_pane()
        self._build_shops_pane()
        self._build_lottery_pane()
        self._build_meta_pane()
        self._items_pane.pack(fill="both", expand=True)

        # Bottom export bar
        self._build_export_bar()

    def _on_subview_change(self) -> None:
        for pane in (self._items_pane, self._shops_pane, self._lottery_pane, self._meta_pane):
            pane.pack_forget()
        sv = self._subview.get()
        if sv == "items":
            self._items_pane.pack(fill="both", expand=True)
        elif sv == "shops":
            self._shops_pane.pack(fill="both", expand=True)
        elif sv == "lottery":
            self._lottery_pane.pack(fill="both", expand=True)
        else:
            self._meta_pane.pack(fill="both", expand=True)

    def _var(self, name: str, default: str = "") -> tk.StringVar:
        if name not in self.i_vars:
            self.i_vars[name] = tk.StringVar(value=default)
        return self.i_vars[name]

    def _pick_romfs_dir(self) -> None:
        self._pick_romfs_dir_dialog("选择游戏完整 RomFS 目录（含 Layout/Textures/Icon_Item.arc.zst 等）")

    def _update_dirty_lbl(self) -> None:
        if not self.session:
            self.dirty_lbl.configure(text="未加载")
            return
        item_dirty, msg_dirty, diff_tables = self.session.dirty_summary()
        parts = []
        if self.session._item_dirty:
            parts.append("Item.bin 已修改(未保存)")
        if self.session._legion_dirty:
            parts.append("Legion.bin 已修改(未保存)")
        if self.session._skill_dirty:
            parts.append("Skill.bin 已修改(未保存)")
        if self.session._skill_msg_dirty:
            parts.append("Skill.msbt 已修改(未保存)")
        if self.session._msg_dirty:
            parts.append("Item.msbt 已修改(未保存)")
        status = " · ".join(parts) if parts else "当前无未保存改动"
        self.dirty_lbl.configure(text=f"{status} · 相对原版 Item.bin 共有 {diff_tables} 张表有差异")

    def _save_to_mod(self) -> None:
        def _after_save(_res: dict[str, Any]) -> None:
            self._refresh_item_list(keep_iid=f"I:{self._cur_item_idx}" if self._cur_item_idx is not None else None)
            self._update_dirty_lbl()
            if self._on_session_saved:
                self._on_session_saved()

        self._run_save_to_mod(
            require_mod_root=True,
            confirm_note_fn=lambda: (
                "\n（将同步更新 Item.bin.plan、resources.bin 与 resource-manifest.json，并自动生成 .bak 备份）"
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
