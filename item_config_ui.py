"""item_config_ui.py - Interactive Tkinter Item.bin browser & editor frame."""
from __future__ import annotations

import mod_ref_ui as guard_ui

import collections
from pathlib import Path
import re
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk
from typing import Any

import game_assets as ga
import gamedata_bin as gb
import item_config as ic
from mod_ref_ui import build_ref_tree_and_raw_tab
from mod_ui_theme import (
    ModernTabs,
    ScrollablePanel,
    ScrolledTreeview,
    SectionCard,
    SegmentedBar,
    build_fonts,
    style_text_widget,
)
from mod_ui_widgets import (
    BaseModEditorFrame,
    ItemPickerDialog,
    SkillPickerDialog,
    TreeThumbHydrator,
    build_entry_grid,
    filter_raw_fields_tree,
    format_code_combo as _format_code_combo,
    parse_code_combo as _parse_code_combo,
    render_icon_preview,
)

_DERIVED_ITEM_RE = re.compile(r"(＋[０-９0-9]+|_チュートリアル|_SC\d+|_SCXX|_P\d+$)")


class ItemConfigEditorFrame(BaseModEditorFrame):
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

    def _reset_item_filters(self, *, keep_iid: str | None = None) -> None:
        self._suppress_search_trace = True
        try:
            self._item_cat.set("全部")
            self._hide_derived.set(False)
            self._item_q.set("")
        finally:
            self._suppress_search_trace = False
        self._refresh_item_list(keep_iid=keep_iid)

    def select_item_by_id(self, iid: str) -> bool:
        """Locate and select an item row by IID (switching to items subview and clearing filters if hidden)."""
        if not self.session or not iid:
            return False
        tbl = self.session.items_table()
        idx = next((i for i, r in enumerate(tbl.rows) if r.key == iid), None)
        if idx is None:
            return False
        if self._cur_item_idx == idx:
            if self._subview.get() != "items":
                self._subview.set("items")
                self._on_subview_change()
            tree_iid = f"I:{idx}"
            if not self.item_tree.exists(tree_iid):
                self._reset_item_filters(keep_iid=tree_iid)
            if self.item_tree.exists(tree_iid):
                self._suppress_select_guard = True
                try:
                    self.item_tree.selection_set(tree_iid)
                    self.item_tree.focus(tree_iid)
                    self.item_tree.see(tree_iid)
                finally:
                    self._suppress_select_guard = False
            return True
        if not self._guard_item_switch_draft(f"切换至道具 {iid}"):
            return False
        if self._subview.get() != "items":
            self._subview.set("items")
            self._on_subview_change()
        tree_iid = f"I:{idx}"
        if not self.item_tree.exists(tree_iid):
            self._reset_item_filters(keep_iid=tree_iid)
        if not self.item_tree.exists(tree_iid):
            return False
        self._suppress_select_guard = True
        try:
            self.item_tree.selection_set(tree_iid)
            self.item_tree.focus(tree_iid)
            self.item_tree.see(tree_iid)
        finally:
            self._suppress_select_guard = False
        self._cur_item_idx = idx
        self._populate_item_form(idx)
        return True

    # ------------------------------------------------------------------ UI Build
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

    def select_shop_row(self, group_name: str, row_idx: int) -> bool:
        if not self.session or not group_name:
            return False
        tbl = self.session.shops_table()
        matching = [g for g in tbl.groups if g.name == group_name] if tbl else []
        if len(matching) != 1:
            return False
        grp = matching[0]
        if not (0 <= row_idx < len(grp.rows)):
            return False
        siid = f"S:{row_idx}"
        if self._cur_shop_group == group_name and self._cur_shop_idx == row_idx:
            self._subview.set("shops")
            self._on_subview_change()
            if self.shop_grp_tree.exists(group_name):
                self.shop_grp_tree.selection_set(group_name)
                self.shop_grp_tree.see(group_name)
            if self.shop_item_tree.exists(siid):
                self.shop_item_tree.selection_set(siid)
                self.shop_item_tree.focus(siid)
                self.shop_item_tree.see(siid)
            return True
        if not self._guard_any_item_subview_draft(f"切换至商店 {group_name}[{row_idx}]"):
            return False
        self._subview.set("shops")
        self._on_subview_change()
        if self._shop_q.get():
            self._shop_q.set("")
        self._refresh_shop_groups()
        if self.shop_grp_tree.exists(group_name):
            self.shop_grp_tree.selection_set(group_name)
            self.shop_grp_tree.see(group_name)
        self._cur_shop_group = group_name
        self._refresh_shop_items()
        if self.shop_item_tree.exists(siid):
            self.shop_item_tree.selection_set(siid)
            self.shop_item_tree.focus(siid)
            self.shop_item_tree.see(siid)
            self._on_shop_item_select(force=True)
            return True
        return False

    def select_lottery_row(self, group_name: str, row_idx: int) -> bool:
        if not self.session or not group_name:
            return False
        tbl = self.session.lottery_table()
        matching = [g for g in tbl.groups if g.name == group_name] if tbl else []
        if len(matching) != 1:
            return False
        grp = matching[0]
        if not (0 <= row_idx < len(grp.rows)):
            return False
        liid = f"L:{row_idx}"
        if self._cur_lot_group == group_name and self._cur_lot_idx == row_idx:
            self._subview.set("lottery")
            self._on_subview_change()
            if self.lot_grp_tree.exists(group_name):
                self.lot_grp_tree.selection_set(group_name)
                self.lot_grp_tree.see(group_name)
            if self.lot_item_tree.exists(liid):
                self.lot_item_tree.selection_set(liid)
                self.lot_item_tree.focus(liid)
                self.lot_item_tree.see(liid)
            return True
        if not self._guard_any_item_subview_draft(f"切换至抽奖池 {group_name}[{row_idx}]"):
            return False
        self._subview.set("lottery")
        self._on_subview_change()
        if self._lot_q.get():
            self._lot_q.set("")
        self._refresh_lottery_groups()
        if self.lot_grp_tree.exists(group_name):
            self.lot_grp_tree.selection_set(group_name)
            self.lot_grp_tree.see(group_name)
        self._cur_lot_group = group_name
        self._refresh_lottery_items()
        if self.lot_item_tree.exists(liid):
            self.lot_item_tree.selection_set(liid)
            self.lot_item_tree.focus(liid)
            self.lot_item_tree.see(liid)
            self._on_lottery_item_select(force=True)
            return True
        return False

    def has_linked_legion_item(self, lid: str) -> bool:
        if not self.session or not lid:
            return False
        target_iid = lid if lid.startswith("IID_G0_Legion_") else f"IID_G0_Legion_{lid}"
        return any(r.key == target_iid for r in self.session.items_table().rows)

    def select_legion_by_id(self, lid: str) -> bool:
        if not self.session or not lid:
            return False
        target_iid = lid if lid.startswith("IID_G0_Legion_") else f"IID_G0_Legion_{lid}"
        if not self.select_item_by_id(target_iid):
            return False
        try:
            self.i_nb.select(self._linked_tab_frame)
        except Exception:
            pass
        return True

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

    # ------------------------------------------------------------------ Items Pane
    def _build_items_pane(self) -> None:
        left = ttk.Frame(self._items_pane, style="Section.TFrame", padding=10)
        self._items_pane.add(left, weight=3)

        f1 = ttk.Frame(left, style="Card.TFrame")
        f1.pack(fill="x")
        ttk.Label(f1, text="搜索:", style="Muted.TLabel").pack(side="left")
        self._item_q = tk.StringVar()
        self._item_q.trace_add("write", lambda *_a: None if self._suppress_search_trace else self._refresh_item_list())
        ttk.Entry(f1, textvariable=self._item_q).pack(side="left", fill="x", expand=True, padx=(6, 8))

        self._item_cat = tk.StringVar(value="全部")
        cb = ttk.Combobox(
            f1, textvariable=self._item_cat, state="readonly", width=15,
            values=ic.ITEM_FILTER_CATEGORIES,
        )
        cb.pack(side="left")
        cb.bind("<<ComboboxSelected>>", lambda _e: self._refresh_item_list())

        f2 = ttk.Frame(left, style="Card.TFrame")
        f2.pack(fill="x", pady=(6, 8))
        self._hide_derived = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            f2, text="隐藏锻造(+1~+9)/教程/关卡衍生", variable=self._hide_derived,
            command=self._refresh_item_list,
        ).pack(side="left")
        self._item_count_lbl = ttk.Label(f2, text="", style="Muted.TLabel")
        self._item_count_lbl.pack(side="right")

        twrap = ScrolledTreeview(
            left, columns=("kind", "stats", "status", "iid"), show="tree headings", selectmode="browse"
        )
        twrap.pack(fill="both", expand=True)
        self.item_tree = twrap.tree
        self.item_tree.heading("#0", text="道具名称", anchor="w")
        self.item_tree.heading("kind", text="类型", anchor="w")
        self.item_tree.heading("stats", text="威/耐/价", anchor="w")
        self.item_tree.heading("status", text="来源", anchor="w")
        self.item_tree.heading("iid", text="内部编号", anchor="w")
        self.item_tree.column("#0", width=135, minwidth=95)
        self.item_tree.column("kind", width=66, minwidth=55, stretch=False)
        self.item_tree.column("stats", width=92, minwidth=75, stretch=False)
        self.item_tree.column("status", width=58, minwidth=50, stretch=False)
        self.item_tree.column("iid", width=135, minwidth=95)
        self.item_tree.tag_configure("mod_added", foreground=self.p["added"])
        self.item_tree.tag_configure("mod_modified", foreground=self.p["modified"])
        self.item_tree.tag_configure("edited", foreground=self.p.get("edited", "#68b5ff"))
        self.item_tree.bind("<<TreeviewSelect>>", self._on_item_select)

        # Right: editor
        right = ttk.Frame(self._items_pane, style="Section.TFrame", padding=10)
        self._items_pane.add(right, weight=5)
        self._items_sash_set = False
        self._items_pane.bind("<Configure>", self._init_items_sash, add="+")

        hdr = ttk.Frame(right, style="Card.TFrame")
        hdr.pack(fill="x", pady=(0, 6))
        self._item_icon_canvas = tk.Canvas(
            hdr,
            width=48,
            height=48,
            bg=self.p.get("canvas_bg", self.p["card"]),
            highlightthickness=1,
            highlightbackground=self.p["border"],
            bd=0,
        )
        self._item_icon_canvas.pack(side="left", padx=(0, 10))
        title_box = ttk.Frame(hdr, style="Card.TFrame")
        title_box.pack(side="left", fill="x", expand=True)
        self.i_title = ttk.Label(title_box, text="请在左侧选择一条道具记录", style="Title.TLabel")
        self.i_title.pack(anchor="w")
        self._item_icon_meta_lbl = ttk.Label(title_box, text="游戏内图标: 未选择道具", style="Muted.TLabel")
        self._item_icon_meta_lbl.pack(anchor="w")
        ttk.Button(hdr, text="指定 RomFS…", style="Small.TButton", command=self._pick_romfs_dir).pack(
            side="right", padx=(8, 0)
        )

        act = ttk.Frame(right, style="Card.TFrame")
        act.pack(fill="x", pady=(0, 8))
        ttk.Button(act, text="应用修改", style="Accent.TButton", command=self._apply_item_edit).pack(side="left")
        ttk.Button(act, text="复制新增…", style="Small.TButton", command=self._clone_item).pack(side="left", padx=(6, 0))
        ttk.Button(act, text="撤销修改", style="Small.TButton", command=lambda: self._revert_item(False)).pack(side="left", padx=(6, 0))
        ttk.Button(act, text="恢复原版", style="Small.TButton", command=lambda: self._revert_item(True)).pack(side="left", padx=(6, 0))
        ttk.Button(act, text="删除新增", style="Small.TButton", command=self._delete_item).pack(side="right")

        self.i_nb = ModernTabs(right)
        self.i_nb.pack(fill="both", expand=True)

        self.i_vars: dict[str, tk.StringVar] = {}
        self.i_flag_vars: dict[int, tk.BooleanVar] = {}
        self._cur_legion_lid: str | None = None
        self._legion_vars: dict[str, tk.StringVar] = {}
        self._cur_art_sid: str | None = None
        self._art_vars: dict[str, tk.StringVar] = {}
        self._build_item_main_tab()
        self._build_item_linked_tab()
        self._build_item_raw_tab()

    def _init_items_sash(self, event: tk.Event) -> None:
        if not self._items_sash_set and event.width > 600:
            self._items_sash_set = True
            try:
                self._items_pane.sashpos(0, max(360, int(event.width * 0.36)))
            except tk.TclError:
                pass

    def _var(self, name: str, default: str = "") -> tk.StringVar:
        if name not in self.i_vars:
            self.i_vars[name] = tk.StringVar(value=default)
        return self.i_vars[name]

    def _build_item_main_tab(self) -> None:
        tab = ttk.Frame(self.i_nb, style="TFrame")
        self.i_nb.add(tab, text="属性与数值配置")

        jump_bar = ttk.Frame(tab, style="Card.TFrame", padding=(8, 6))
        jump_bar.pack(fill="x")
        ttk.Label(jump_bar, text="快速定位:", style="Muted.TLabel").pack(side="left", padx=(0, 8))

        scroll = ScrollablePanel(tab, style="TFrame", padding=8, palette=self.p)
        scroll.pack(fill="both", expand=True)
        body = scroll.body

        # Card 1: 文本与分类
        c_basic = SectionCard(body, "基础文本与分类", subtitle="名称 / 说明 / 主分类与用途")
        c_basic.pack(fill="x", pady=(0, 10))
        basic_in = c_basic.content

        txt_box = ttk.Frame(basic_in, style="Card.TFrame")
        txt_box.pack(fill="x", pady=(0, 8))
        ttk.Label(txt_box, text="名称键:", style="Muted.TLabel").grid(row=0, column=0, sticky="w", pady=4)
        ttk.Entry(txt_box, textvariable=self._var("名前"), width=15).grid(row=0, column=1, sticky="we", padx=(4, 10), pady=4)
        ttk.Label(txt_box, text="中文名称:", style="Muted.TLabel").grid(row=0, column=2, sticky="w", pady=4)
        self._name_zh_var = tk.StringVar()
        ttk.Entry(txt_box, textvariable=self._name_zh_var, width=15).grid(row=0, column=3, sticky="we", padx=(4, 0), pady=4)

        ttk.Label(txt_box, text="说明键:", style="Muted.TLabel").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Entry(txt_box, textvariable=self._var("ヘルプ"), width=15).grid(row=1, column=1, sticky="we", padx=(4, 10), pady=4)
        ttk.Label(txt_box, text="名称参数:", style="Muted.TLabel").grid(row=1, column=2, sticky="w", pady=4)
        ttk.Entry(txt_box, textvariable=self._var("引数"), width=15).grid(row=1, column=3, sticky="we", padx=(4, 0), pady=4)

        ttk.Label(txt_box, text="说明参数:", style="Muted.TLabel").grid(row=2, column=0, sticky="w", pady=4)
        ttk.Entry(txt_box, textvariable=self._var("引数0")).grid(row=2, column=1, columnspan=3, sticky="we", padx=(4, 0), pady=4)
        txt_box.columnconfigure(1, weight=1)
        txt_box.columnconfigure(3, weight=1)

        ttk.Label(basic_in, text="中文说明文本 (支持 {0} 占位符):", style="Muted.TLabel").pack(anchor="w", pady=(2, 3))
        fonts = build_fonts()
        self._help_zh_text = tk.Text(basic_in, height=3, width=20, wrap="word")
        style_text_widget(self._help_zh_text, self.p, fonts.body)
        self._help_zh_text.pack(fill="x")
        self._help_preview_lbl = ttk.Label(basic_in, text="", style="Muted.TLabel", wraplength=480, justify="left")
        self._help_preview_lbl.pack(anchor="w", pady=(4, 8))

        cat_g = ttk.Frame(basic_in, style="Card.TFrame")
        cat_g.pack(fill="x")
        kind_vals = [_format_code_combo(k, ic.ITEM_KIND_LABELS) for k in sorted(ic.ITEM_KIND_LABELS)]
        use_vals = [_format_code_combo(k, ic.ITEM_USE_LABELS) for k in sorted(ic.ITEM_USE_LABELS)]

        ttk.Label(cat_g, text="主分类:", style="Muted.TLabel").grid(row=0, column=0, sticky="w", pady=4)
        ttk.Combobox(cat_g, textvariable=self._var("種類"), values=kind_vals, width=16).grid(
            row=0, column=1, sticky="we", padx=(4, 10), pady=4
        )
        ttk.Label(cat_g, text="用途:", style="Muted.TLabel").grid(row=0, column=2, sticky="w", pady=4)
        ttk.Combobox(cat_g, textvariable=self._var("用途"), values=use_vals, width=16).grid(
            row=0, column=3, sticky="we", padx=(4, 0), pady=4
        )
        ttk.Label(cat_g, text="作用对象:", style="Muted.TLabel").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Entry(cat_g, textvariable=self._var("対象"), width=8).grid(row=1, column=1, sticky="we", padx=(4, 10), pady=4)
        ttk.Label(cat_g, text="分类标签:", style="Muted.TLabel").grid(row=1, column=2, sticky="w", pady=4)
        ttk.Entry(cat_g, textvariable=self._var("分類"), width=18).grid(row=1, column=3, sticky="we", padx=(4, 0), pady=4)
        cat_g.columnconfigure(1, weight=1)
        cat_g.columnconfigure(3, weight=1)

        # Card 2: 经济与核心战斗数值
        c_combat = SectionCard(body, "经济与核心战斗数值", subtitle="价格 / 价值 / 威力命中射程耐久")
        c_combat.pack(fill="x", pady=(0, 10))
        combat_in = c_combat.content

        self._combat_hint_lbl = ttk.Label(combat_in, text="", style="Muted.TLabel", wraplength=480, justify="left")
        self._combat_hint_lbl.pack(anchor="w", pady=(0, 6))

        econ_g = ttk.Frame(combat_in, style="Card.TFrame")
        econ_g.pack(fill="x", pady=(0, 8))
        econ_specs = [
            ("买价(G):", "値段", 0, 0),
            ("卖价(G):", "売値", 0, 2),
            ("因果价值:", "価値", 0, 4),
            ("基础经验:", "基礎経験", 1, 0),
            ("固定经验:", "固定経験", 1, 2),
            ("支援点数:", "支援スコア", 1, 4),
            ("污染值:", "汚染値", 2, 0),
            ("品阶:", "グレード", 2, 2),
            ("图标组:", "カテゴリ", 2, 4),
            ("稀有度:", "レア度", 3, 0),
            ("素材:", "素材", 3, 2),
            ("风味值:", "味", 3, 4),
        ]
        for lbl, key, r, c in econ_specs:
            ttk.Label(econ_g, text=lbl, style="Muted.TLabel").grid(row=r, column=c, sticky="w", pady=4)
            ttk.Entry(econ_g, textvariable=self._var(key), width=7).grid(
                row=r, column=c + 1, sticky="we", padx=(4, 10), pady=4
            )
        for col_i in (1, 3, 5):
            econ_g.columnconfigure(col_i, weight=1)

        ttk.Separator(combat_in, orient="horizontal").pack(fill="x", pady=8)
        ttk.Label(combat_in, text="核心战斗数值", style="CardBold.TLabel").pack(anchor="w", pady=(0, 4))
        build_entry_grid(combat_in, ic.CORE_WEAPON_FIELDS, self._var, cols=3, entry_width=7, pad_x=(4, 10), pady=4)

        # Card 3: 装备补正与熟练度
        c_bonus = SectionCard(body, "装备补正与熟练度", subtitle="持有能力补正 (s16) & 武器魔法熟练度 (u8)")
        c_bonus.pack(fill="x", pady=(0, 10))
        bonus_in = c_bonus.content

        ttk.Label(bonus_in, text="装备 / 持有能力补正 (s16)", style="CardBold.TLabel").pack(anchor="w", pady=(0, 4))
        build_entry_grid(
            bonus_in, ic.EQUIP_BONUS_FIELDS, self._var, cols=3, entry_width=7, pad_x=(4, 10), pady=4, pack_pady=(0, 8)
        )

        ttk.Separator(bonus_in, orient="horizontal").pack(fill="x", pady=8)
        ttk.Label(bonus_in, text="所需武器 / 魔法熟练度 (u8)", style="CardBold.TLabel").pack(anchor="w", pady=(0, 4))
        build_entry_grid(bonus_in, ic.PROF_FIELDS, self._var, cols=4, entry_width=6, pad_x=(4, 8), pady=4)

        # Card 4: 特技 / 锻造 / 标志位 / 资源
        c_skill = SectionCard(body, "特技、锻造、标志位与资源", subtitle="战技 / 修理炼成 / 32位标志 / 特效")
        c_skill.pack(fill="x", pady=(0, 10))
        inner = c_skill.content

        ttk.Label(inner, text="关联特技与战技", style="CardBold.TLabel").pack(anchor="w", pady=(0, 4))
        self._skill_previews: dict[str, ttk.Label] = {}

        row_u = ttk.Frame(inner, style="Card.TFrame")
        row_u.pack(fill="x", pady=3)
        ttk.Label(row_u, text="使用战技:", style="Muted.TLabel", width=12).pack(side="left")
        ttk.Entry(row_u, textvariable=self._var("使用スキル"), width=18).pack(side="left", fill="x", expand=True, padx=(4, 6))
        ttk.Button(row_u, text="选…", style="Small.TButton", command=lambda: self._pick_skill("使用スキル", multi=False)).pack(side="left")
        if self._on_open_skill is not None:
            ttk.Button(
                row_u,
                text="跳转Skill",
                style="Small.TButton",
                command=lambda: self._open_skill_sid_from_field("使用スキル"),
            ).pack(side="left", padx=(4, 0))
        ulbl = ttk.Label(inner, text="", style="Muted.TLabel", wraplength=460, justify="left")
        ulbl.pack(anchor="w", padx=(24, 0), pady=(0, 4))
        self._skill_previews["使用スキル"] = ulbl

        for fname, lbl in ic.SKILL_ARRAY_FIELDS:
            rf = ttk.Frame(inner, style="Card.TFrame")
            rf.pack(fill="x", pady=3)
            ttk.Label(rf, text=f"{lbl}:", style="Muted.TLabel", width=12).pack(side="left")
            ttk.Entry(rf, textvariable=self._var(fname), width=18).pack(side="left", fill="x", expand=True, padx=(4, 6))
            ttk.Button(rf, text="+ 选…", style="Small.TButton", command=lambda f=fname: self._pick_skill(f, multi=True)).pack(side="left")
            plbl = ttk.Label(inner, text="", style="Muted.TLabel", wraplength=460, justify="left")
            plbl.pack(anchor="w", padx=(24, 0), pady=(0, 4))
            self._skill_previews[fname] = plbl

        ttk.Separator(inner, orient="horizontal").pack(fill="x", pady=8)
        ttk.Label(inner, text="修理、炼成锻造与转换", style="CardBold.TLabel").pack(anchor="w", pady=(0, 4))

        fg = ttk.Frame(inner, style="Card.TFrame")
        fg.pack(fill="x")
        self._item_ref_labels: dict[str, ttk.Label] = {}

        def _add_item_ref_row(r: int, label: str, field: str, extra_fields: list[tuple[str, str]]) -> None:
            base_r = r * 2
            ttk.Label(fg, text=label, style="Muted.TLabel", width=9).grid(row=base_r, column=0, sticky="w", pady=3)
            ttk.Entry(fg, textvariable=self._var(field), width=18).grid(row=base_r, column=1, columnspan=2, sticky="we", padx=4, pady=3)
            ttk.Button(fg, text="选…", width=4, style="Small.TButton", command=lambda f=field: self._pick_ref_item(f)).grid(
                row=base_r, column=3, sticky="w", padx=(0, 6), pady=3
            )
            ilbl = ttk.Label(fg, text="", style="Muted.TLabel", width=14)
            ilbl.grid(row=base_r, column=4, columnspan=2, sticky="w", pady=3)
            self._item_ref_labels[field] = ilbl
            col = 1
            for elbl, ef in extra_fields:
                ttk.Label(fg, text=elbl, style="Muted.TLabel").grid(row=base_r + 1, column=col, sticky="w", pady=(0, 6))
                ttk.Entry(fg, textvariable=self._var(ef), width=8).grid(
                    row=base_r + 1, column=col + 1, sticky="we", padx=(4, 10), pady=(0, 6)
                )
                col += 2

        _add_item_ref_row(0, "修理素材:", "修理素材", [("数量:", "素材数"), ("费用:", "費用")])
        _add_item_ref_row(1, "锻造目标:", "錬成先", [("条件:", "条件")])
        _add_item_ref_row(2, "锻造素材:", "錬成素材", [("数量:", "素材数#2"), ("费用:", "費用#2")])
        _add_item_ref_row(3, "转换目标:", "変換先", [("转换数:", "変換数")])
        fg.columnconfigure(2, weight=1)
        fg.columnconfigure(4, weight=1)

        lg = ttk.Frame(inner, style="Card.TFrame")
        lg.pack(fill="x", pady=(4, 0))
        ttk.Label(lg, text="抽奖池分组:", style="Muted.TLabel", width=10).pack(side="left")
        ttk.Entry(lg, textvariable=self._var("抽選グループ"), width=20).pack(side="left", fill="x", expand=True, padx=4)

        ttk.Separator(inner, orient="horizontal").pack(fill="x", pady=8)
        fhead = ttk.Frame(inner, style="Card.TFrame")
        fhead.pack(fill="x")
        ttk.Label(fhead, text="标志位掩码 (32位):", style="CardBold.TLabel").pack(side="left")
        flag_var = self._var("フラグ", "0x00000000")
        flag_ent = ttk.Entry(fhead, textvariable=flag_var, width=14)
        flag_ent.pack(side="left", padx=(8, 0))
        flag_ent.bind("<FocusOut>", lambda _e: self._sync_flag_checks_from_entry())

        fgrid = ttk.Frame(inner, style="Card.TFrame")
        fgrid.pack(fill="x", pady=(6, 8))
        for idx, (bit, blbl) in enumerate(ic.FLAG_BITS):
            bv = tk.BooleanVar(value=False)
            self.i_flag_vars[bit] = bv
            r, c = divmod(idx, 2)
            ttk.Checkbutton(
                fgrid, text=blbl, variable=bv, command=self._sync_flag_entry_from_checks
            ).grid(row=r, column=c, sticky="w", padx=(0, 12), pady=3)
        fgrid.columnconfigure(0, weight=1)
        fgrid.columnconfigure(1, weight=1)

        ttk.Separator(inner, orient="horizontal").pack(fill="x", pady=8)
        ttk.Label(inner, text="特效与图标资源", style="CardBold.TLabel").pack(anchor="w", pady=(0, 4))
        ef_g = ttk.Frame(inner, style="Card.TFrame")
        ef_g.pack(fill="x")
        for idx, (fname, lbl) in enumerate(ic.EFFECT_FIELDS):
            r, c = divmod(idx, 2)
            ttk.Label(ef_g, text=f"{lbl}:", style="Muted.TLabel").grid(row=r, column=c * 2, sticky="w", pady=3)
            var = self._var(fname)
            if fname == "アイコン名":
                self._item_icon_combo = ttk.Combobox(ef_g, textvariable=var, width=16)
                self._item_icon_combo.grid(row=r, column=c * 2 + 1, sticky="we", padx=(4, 10), pady=3)
            else:
                ttk.Entry(ef_g, textvariable=var, width=16).grid(
                    row=r, column=c * 2 + 1, sticky="we", padx=(4, 10), pady=3
                )
        for watch_k in ("アイコン名", "種類", "用途", "カテゴリ", "レア度"):
            self._var(watch_k).trace_add("write", lambda *_a: self._on_item_icon_field_changed())
        ef_g.columnconfigure(1, weight=1)
        ef_g.columnconfigure(3, weight=1)

        # Anchor pills
        for sec_lbl, sec_w in (
            ("文本分类", c_basic),
            ("经济与战斗", c_combat),
            ("补正与熟练", c_bonus),
            ("特技锻造与标志", c_skill),
        ):
            ttk.Button(
                jump_bar, text=sec_lbl, style="Pill.TButton",
                command=lambda w=sec_w: scroll.scroll_to_widget(w),
            ).pack(side="left", padx=(0, 6))

    def _build_item_linked_tab(self) -> None:
        tab = ttk.Frame(self.i_nb, style="TFrame")
        self._linked_tab_frame = tab
        self.i_nb.add(tab, text="关联与共鸣 (军团/战技/纹章)")

        scroll = ScrollablePanel(tab, style="TFrame", padding=8, palette=self.p)
        scroll.pack(fill="both", expand=True)
        body = scroll.body

        self._linked_banner = ttk.Label(
            body,
            text="展示并直接编辑跨文件关联数据：军团契约(Legion.bin)、专属战技与纹章共鸣条件(Skill.bin)、抽奖池与招募角色。",
            style="Muted.TLabel", wraplength=480, justify="left",
        )
        self._linked_banner.pack(anchor="w", pady=(0, 8))

        # Embedded Skill.bin & Crest-Gate editor
        self._crest_edit_box = ttk.Frame(body, style="Section.TFrame", padding=(12, 10))
        self._crest_hdr_lbl = ttk.Label(self._crest_edit_box, text="专属战技与纹章共鸣设置 (Skill.bin)", style="SectionTitle.TLabel")
        self._crest_hdr_lbl.pack(anchor="w", pady=(0, 4))

        self._crest_summary_lbl = ttk.Label(self._crest_edit_box, text="", style="Muted.TLabel", wraplength=480, justify="left")
        self._crest_summary_lbl.pack(anchor="w", pady=(0, 8))

        for k in ("物攻", "魔攻", "命中", "必殺", "耐久消費", "内射程", "外射程", "引数１", "必要スキル"):
            self._art_vars[k] = tk.StringVar()

        ag1 = ttk.Frame(self._crest_edit_box, style="Card.TFrame")
        ag1.pack(fill="x", pady=(0, 6))
        for idx, (lbl, key) in enumerate([
            ("物攻:", "物攻"), ("魔攻:", "魔攻"), ("命中:", "命中"),
            ("必杀:", "必殺"), ("耐久消耗:", "耐久消費"), ("内射程:", "内射程"), ("外射程:", "外射程"),
        ]):
            r, c = divmod(idx, 4)
            ttk.Label(ag1, text=lbl, style="Muted.TLabel").grid(row=r, column=c * 2, sticky="w", pady=3)
            ttk.Entry(ag1, textvariable=self._art_vars[key], width=8).grid(
                row=r, column=c * 2 + 1, sticky="we", padx=(4, 12), pady=3
            )
        for col_i in (1, 3, 5, 7):
            ag1.columnconfigure(col_i, weight=1)

        ag2 = ttk.Frame(self._crest_edit_box, style="Card.TFrame")
        ag2.pack(fill="x", pady=(0, 8))
        crest_opts = ["0 - 无纹章限制"] + [f"{cid} - {nm}" for cid, (_sid, nm) in sorted(ic.CREST_CONDITION_MAP.items())]
        ttk.Label(ag2, text="战技纹章条件:", style="Muted.TLabel", width=15).grid(row=0, column=0, sticky="w", pady=3)
        ttk.Combobox(ag2, textvariable=self._art_vars["引数１"], values=crest_opts, width=22).grid(
            row=0, column=1, sticky="we", padx=4, pady=3
        )
        ttk.Label(ag2, text="武器门控 (必要スキル):", style="Muted.TLabel", width=18).grid(row=1, column=0, sticky="w", pady=3)
        ttk.Entry(ag2, textvariable=self._art_vars["必要スキル"], width=22).grid(row=1, column=1, sticky="we", padx=4, pady=3)
        ag2.columnconfigure(1, weight=1)

        ag_btns1 = ttk.Frame(self._crest_edit_box, style="Card.TFrame")
        ag_btns1.pack(fill="x", pady=(2, 4))
        ttk.Button(
            ag_btns1, text="应用战技与纹章修改 (Skill.bin)", style="Accent.TButton",
            command=self._apply_art_edit,
        ).pack(side="left")
        ttk.Button(
            ag_btns1, text="解除战技纹章限制", command=self._unlock_art_crest,
        ).pack(side="left", padx=(8, 0))
        self._btn_open_art_in_skill = ttk.Button(
            ag_btns1, text="在 Skill.bin 编辑器中打开", command=self._open_art_in_skill_editor,
        )
        if self._on_open_skill is not None:
            self._btn_open_art_in_skill.pack(side="right")

        ag_btns2 = ttk.Frame(self._crest_edit_box, style="Card.TFrame")
        ag_btns2.pack(fill="x", pady=(2, 2))
        self._btn_toggle_creator = ttk.Button(
            ag_btns2, text="切换天帝剑无纹章1~2射程", command=self._toggle_creator_range,
        )
        self._btn_toggle_creator.pack(side="left")
        self._btn_toggle_recoil = ttk.Button(
            ag_btns2, text="移除/恢复无纹章反噬(-10HP)", command=self._toggle_recoil,
        )
        self._btn_toggle_recoil.pack(side="left", padx=(8, 0))

        # Embedded Legion.bin editor
        self._legion_edit_box = ttk.Frame(body, style="Section.TFrame", padding=(12, 10))
        self._legion_hdr_lbl = ttk.Label(self._legion_edit_box, text="关联军团编辑 (Legion.bin)", style="SectionTitle.TLabel")
        self._legion_hdr_lbl.pack(anchor="w", pady=(0, 6))

        lg1 = ttk.Frame(self._legion_edit_box, style="Card.TFrame")
        lg1.pack(fill="x", pady=(0, 6))
        for k in (
            "レベル", "人数", "指揮", "値段", "価値", "褒賞", "在庫", "レア",
            "計略", "装備", "追加スキル",
            "HP", "力", "魔力", "技", "速さ", "幸運", "守備", "魔防", "魅力", "視界", "移動",
        ):
            self._legion_vars[k] = tk.StringVar()

        top_specs = [
            ("人数:", "人数", 0, 0), ("指挥等级:", "指揮", 0, 2), ("初始LV:", "レベル", 0, 4), ("军团售价:", "値段", 0, 6),
            ("价值:", "価値", 1, 0), ("褒赏:", "褒賞", 1, 2), ("库存:", "在庫", 1, 4), ("稀有度:", "レア", 1, 6),
        ]
        for lbl, key, r, c in top_specs:
            ttk.Label(lg1, text=lbl, style="Muted.TLabel").grid(row=r, column=c, sticky="w", pady=3)
            ttk.Entry(lg1, textvariable=self._legion_vars[key], width=8).grid(
                row=r, column=c + 1, sticky="we", padx=(4, 10), pady=3
            )
        for col_i in (1, 3, 5, 7):
            lg1.columnconfigure(col_i, weight=1)

        lg2 = ttk.Frame(self._legion_edit_box, style="Card.TFrame")
        lg2.pack(fill="x", pady=(0, 6))
        ttk.Label(lg2, text="计略:", style="Muted.TLabel", width=12).grid(row=0, column=0, sticky="w", pady=3)
        ttk.Entry(lg2, textvariable=self._legion_vars["計略"], width=30).grid(row=0, column=1, sticky="we", padx=4, pady=3)
        ttk.Button(lg2, text="选特技…", style="Small.TButton", command=self._pick_legion_gambit).grid(row=0, column=2, padx=4, pady=3)
        ttk.Label(lg2, text="配备武器:", style="Muted.TLabel", width=12).grid(row=1, column=0, sticky="w", pady=3)
        ttk.Entry(lg2, textvariable=self._legion_vars["装備"]).grid(row=1, column=1, columnspan=2, sticky="we", padx=4, pady=3)
        ttk.Label(lg2, text="追加特技:", style="Muted.TLabel", width=12).grid(row=2, column=0, sticky="w", pady=3)
        ttk.Entry(lg2, textvariable=self._legion_vars["追加スキル"]).grid(row=2, column=1, columnspan=2, sticky="we", padx=4, pady=3)
        lg2.columnconfigure(1, weight=1)

        lg3 = ttk.Frame(self._legion_edit_box, style="Card.TFrame")
        lg3.pack(fill="x", pady=(0, 6))
        stat_keys = [
            ("HP", "HP"), ("力", "力量"), ("魔力", "魔力"), ("技", "技巧"),
            ("速さ", "速度"), ("幸運", "幸运"), ("守備", "物防"), ("魔防", "魔防"),
            ("魅力", "魅力"), ("視界", "视界"), ("移動", "移动"),
        ]
        for idx, (sk, slbl) in enumerate(stat_keys):
            r, c = divmod(idx, 4)
            ttk.Label(lg3, text=f"{slbl}:", style="Muted.TLabel").grid(row=r, column=c * 2, sticky="w", pady=3)
            ttk.Entry(lg3, textvariable=self._legion_vars[sk], width=6).grid(
                row=r, column=c * 2 + 1, sticky="we", padx=(3, 8), pady=3
            )
        for col_i in (1, 3, 5, 7):
            lg3.columnconfigure(col_i, weight=1)

        ttk.Button(
            self._legion_edit_box, text="应用关联军团修改 (Legion.bin)", style="Accent.TButton",
            command=self._apply_legion_edit,
        ).pack(anchor="w", pady=(4, 2))

        self._linked_text_card = SectionCard(body, "跨表关联详情", subtitle="特技 / 角色 / 抽奖池解析")
        self._linked_text_card.pack(fill="both", expand=True)
        lt_in = self._linked_text_card.content
        lt_in.columnconfigure(0, weight=1)
        lt_in.rowconfigure(0, weight=1)
        fonts = build_fonts()
        self.linked_text = tk.Text(lt_in, height=14, width=20, wrap="word")
        style_text_widget(self.linked_text, self.p, fonts.body)
        sb = ttk.Scrollbar(lt_in, orient="vertical", command=self.linked_text.yview)
        self.linked_text.configure(yscrollcommand=sb.set)
        self.linked_text.grid(row=0, column=0, sticky="nsew")
        sb.grid(row=0, column=1, sticky="ns")

    def _build_item_raw_tab(self) -> None:
        self.ref_panel, self.raw_field_tree = build_ref_tree_and_raw_tab(
            self.i_nb,
            "全部字段 & 关联引用",
            self.p,
            self._raw_q,
            ref_subtitle="双向关联 / 商店 / 抽奖池 / 锻造修理 / 关卡敌人 / DLC",
            raw_title="全部原始字段",
            on_jump_target=self._on_jump_ref,
            on_open_global=self._on_open_global_ref,
            on_refresh=lambda: (
                self._refresh_inline_item_refs(self.session.items_table().rows[self._cur_item_idx].key)
                if (self.session and self._cur_item_idx is not None)
                else None
            ),
        )
        self.ref_tree = self.ref_panel.tree

    # ------------------------------------------------------------------ Shops Pane
    def _build_shops_pane(self) -> None:
        left = ttk.Frame(self._shops_pane, style="Section.TFrame", padding=10)
        self._shops_pane.add(left, weight=2)
        ttk.Label(left, text="商店列表", style="SectionTitle.TLabel").pack(anchor="w")
        self._shop_q = tk.StringVar()
        self._shop_q.trace_add("write", lambda *_a: self._refresh_shop_groups())
        ttk.Entry(left, textvariable=self._shop_q).pack(fill="x", pady=(6, 8))

        sw = ScrolledTreeview(left, columns=("cnt",), show="tree headings", selectmode="browse")
        sw.pack(fill="both", expand=True)
        self.shop_grp_tree = sw.tree
        self.shop_grp_tree.heading("#0", text="商店名称", anchor="w")
        self.shop_grp_tree.heading("cnt", text="条目", anchor="w")
        self.shop_grp_tree.column("#0", width=130, minwidth=95)
        self.shop_grp_tree.column("cnt", width=55, minwidth=45, stretch=False)
        self.shop_grp_tree.bind("<<TreeviewSelect>>", self._on_shop_group_select)

        mid = ttk.Frame(self._shops_pane, style="Section.TFrame", padding=10)
        self._shops_pane.add(mid, weight=3)
        mtop = ttk.Frame(mid, style="Card.TFrame")
        mtop.pack(fill="x", pady=(0, 8))
        self.shop_grp_lbl = ttk.Label(mtop, text="选择左侧商店", style="SectionTitle.TLabel")
        self.shop_grp_lbl.pack(side="left")
        ttk.Button(mtop, text="删除选中", style="Small.TButton", command=self._remove_shop_item).pack(side="right")
        ttk.Button(mtop, text="添加商品…", style="Accent.TButton", command=self._add_shop_item).pack(side="right", padx=(0, 6))

        siw = ScrolledTreeview(mid, columns=("price", "stock", "iid"), show="tree headings", selectmode="browse")
        siw.pack(fill="both", expand=True)
        self.shop_item_tree = siw.tree
        self.shop_item_tree.heading("#0", text="道具名称", anchor="w")
        self.shop_item_tree.heading("price", text="价格", anchor="w")
        self.shop_item_tree.heading("stock", text="库存", anchor="w")
        self.shop_item_tree.heading("iid", text="内部编号", anchor="w")
        self.shop_item_tree.column("#0", width=120, minwidth=85)
        self.shop_item_tree.column("price", width=58, minwidth=45, stretch=False)
        self.shop_item_tree.column("stock", width=52, minwidth=45, stretch=False)
        self.shop_item_tree.column("iid", width=115, minwidth=85)
        self.shop_item_tree.bind("<<TreeviewSelect>>", self._on_shop_item_select)

        right = ttk.Frame(self._shops_pane, style="Section.TFrame", padding=10)
        self._shops_pane.add(right, weight=4)
        self._shops_sash_set = False
        self._shops_pane.bind("<Configure>", self._init_shops_sash, add="+")
        self.s_title = ttk.Label(right, text="选中一条商品记录以编辑", style="Title.TLabel")
        self.s_title.pack(anchor="w", pady=(0, 8))

        s_scroll = ScrollablePanel(right, style="Card.TFrame", padding=4, palette=self.p)
        s_scroll.pack(fill="both", expand=True)
        s_body = s_scroll.body

        self.s_vars = {
            k: tk.StringVar()
            for k in ("名前", "アイテム", "販売条件", "交換対象", "交換個数", "値段", "割引率", "在庫数", "章補給")
        }
        sg = ttk.Frame(s_body, style="Card.TFrame")
        sg.pack(fill="x")
        ttk.Label(sg, text="商品道具:", style="Muted.TLabel").grid(row=0, column=0, sticky="w", pady=5)
        ttk.Entry(sg, textvariable=self.s_vars["アイテム"], width=16).grid(row=0, column=1, sticky="we", padx=4, pady=5)
        ttk.Button(sg, text="选道具…", style="Small.TButton", command=self._pick_shop_item).grid(row=0, column=2, sticky="w", padx=4, pady=5)
        self.s_item_lbl = ttk.Label(sg, text="", style="Muted.TLabel")
        self.s_item_lbl.grid(row=1, column=1, columnspan=2, sticky="w", padx=4)

        for r, (lbl, k) in enumerate(
            [
                ("商店售价 (覆写价):", "値段"),
                ("折扣率 (%):", "割引率"),
                ("库存数量 (0=无限):", "在庫数"),
                ("每章补货:", "章補給"),
                ("店名文本键:", "名前"),
                ("贩售条件 (逗号):", "販売条件"),
                ("兑换素材 (逗号):", "交換対象"),
                ("兑换数量 (逗号):", "交換個数"),
            ],
            start=2,
        ):
            ttk.Label(sg, text=lbl, style="Muted.TLabel").grid(row=r, column=0, sticky="w", pady=5)
            ttk.Entry(sg, textvariable=self.s_vars[k], width=18).grid(
                row=r, column=1, columnspan=2, sticky="we", padx=4, pady=5
            )
        sg.columnconfigure(1, weight=1)
        ttk.Button(s_body, text="应用商店商品修改", style="Accent.TButton", command=self._apply_shop_edit).pack(
            anchor="w", pady=(14, 0)
        )

    def _init_shops_sash(self, event: tk.Event) -> None:
        if not self._shops_sash_set and event.width > 700:
            self._shops_sash_set = True
            try:
                self._shops_pane.sashpos(0, max(200, int(event.width * 0.23)))
                self._shops_pane.sashpos(1, max(500, int(event.width * 0.59)))
            except tk.TclError:
                pass

    # ------------------------------------------------------------------ Lottery Pane
    def _build_lottery_pane(self) -> None:
        left = ttk.Frame(self._lottery_pane, style="Section.TFrame", padding=10)
        self._lottery_pane.add(left, weight=2)
        ttk.Label(left, text="抽奖池列表", style="SectionTitle.TLabel").pack(anchor="w")
        self._lot_q = tk.StringVar()
        self._lot_q.trace_add("write", lambda *_a: self._refresh_lottery_groups())
        ttk.Entry(left, textvariable=self._lot_q).pack(fill="x", pady=(6, 8))

        lw = ScrolledTreeview(left, columns=("cnt",), show="tree headings", selectmode="browse")
        lw.pack(fill="both", expand=True)
        self.lot_grp_tree = lw.tree
        self.lot_grp_tree.heading("#0", text="抽奖池名称", anchor="w")
        self.lot_grp_tree.heading("cnt", text="条目", anchor="w")
        self.lot_grp_tree.column("#0", width=130, minwidth=95)
        self.lot_grp_tree.column("cnt", width=55, minwidth=45, stretch=False)
        self.lot_grp_tree.bind("<<TreeviewSelect>>", self._on_lottery_group_select)

        mid = ttk.Frame(self._lottery_pane, style="Section.TFrame", padding=10)
        self._lottery_pane.add(mid, weight=3)
        mtop = ttk.Frame(mid, style="Card.TFrame")
        mtop.pack(fill="x", pady=(0, 8))
        self.lot_grp_lbl = ttk.Label(mtop, text="选择左侧抽奖池", style="SectionTitle.TLabel")
        self.lot_grp_lbl.pack(side="left")
        ttk.Button(mtop, text="删除选中", style="Small.TButton", command=self._remove_lottery_item).pack(side="right")
        ttk.Button(mtop, text="添加条目…", style="Accent.TButton", command=self._add_lottery_item).pack(
            side="right", padx=(0, 6)
        )

        liw = ScrolledTreeview(mid, columns=("weight", "iid", "cond"), show="tree headings", selectmode="browse")
        liw.pack(fill="both", expand=True)
        self.lot_item_tree = liw.tree
        self.lot_item_tree.heading("#0", text="道具名称", anchor="w")
        self.lot_item_tree.heading("weight", text="比重", anchor="w")
        self.lot_item_tree.heading("iid", text="内部编号", anchor="w")
        self.lot_item_tree.heading("cond", text="条件", anchor="w")
        self.lot_item_tree.column("#0", width=120, minwidth=85)
        self.lot_item_tree.column("weight", width=55, minwidth=45, stretch=False)
        self.lot_item_tree.column("iid", width=120, minwidth=85)
        self.lot_item_tree.column("cond", width=85, minwidth=65)
        self.lot_item_tree.bind("<<TreeviewSelect>>", self._on_lottery_item_select)

        right = ttk.Frame(self._lottery_pane, style="Section.TFrame", padding=10)
        self._lottery_pane.add(right, weight=4)
        self._lot_sash_set = False
        self._lottery_pane.bind("<Configure>", self._init_lottery_sash, add="+")
        self.l_title = ttk.Label(right, text="选中一条抽奖条目以编辑", style="Title.TLabel")
        self.l_title.pack(anchor="w", pady=(0, 8))

        l_scroll = ScrollablePanel(right, style="Card.TFrame", padding=4, palette=self.p)
        l_scroll.pack(fill="both", expand=True)
        l_body = l_scroll.body

        self.l_vars = {k: tk.StringVar() for k in ("アイテム", "比重", "条件")}
        lg = ttk.Frame(l_body, style="Card.TFrame")
        lg.pack(fill="x")
        ttk.Label(lg, text="抽奖道具:", style="Muted.TLabel").grid(row=0, column=0, sticky="w", pady=5)
        ttk.Entry(lg, textvariable=self.l_vars["アイテム"], width=16).grid(row=0, column=1, sticky="we", padx=4, pady=5)
        ttk.Button(lg, text="选道具…", style="Small.TButton", command=self._pick_lottery_item).grid(row=0, column=2, sticky="w", padx=4, pady=5)
        self.l_item_lbl = ttk.Label(lg, text="", style="Muted.TLabel")
        self.l_item_lbl.grid(row=1, column=1, columnspan=2, sticky="w", padx=4)
        ttk.Label(lg, text="权重比重:", style="Muted.TLabel").grid(row=2, column=0, sticky="w", pady=5)
        ttk.Entry(lg, textvariable=self.l_vars["比重"], width=12).grid(row=2, column=1, sticky="w", padx=4, pady=5)
        ttk.Label(lg, text="抽取条件 (逗号):", style="Muted.TLabel").grid(row=3, column=0, sticky="w", pady=5)
        ttk.Entry(lg, textvariable=self.l_vars["条件"], width=18).grid(
            row=3, column=1, columnspan=2, sticky="we", padx=4, pady=5
        )
        lg.columnconfigure(1, weight=1)
        ttk.Button(l_body, text="应用抽奖条目修改", style="Accent.TButton", command=self._apply_lottery_edit).pack(
            anchor="w", pady=(14, 0)
        )

    def _init_lottery_sash(self, event: tk.Event) -> None:
        if not self._lot_sash_set and event.width > 700:
            self._lot_sash_set = True
            try:
                self._lottery_pane.sashpos(0, max(200, int(event.width * 0.23)))
                self._lottery_pane.sashpos(1, max(500, int(event.width * 0.59)))
            except tk.TclError:
                pass

    # ------------------------------------------------------------------ Value & Category Pane
    def _build_meta_pane(self) -> None:
        left = ttk.Frame(self._meta_pane, style="Section.TFrame", padding=10)
        self._meta_pane.add(left, weight=3)
        ttk.Label(left, text="因果价值兑换表", style="Title.TLabel").pack(anchor="w", pady=(0, 8))
        vw = ScrolledTreeview(left, columns=("req", "scrap"), show="tree headings", selectmode="browse")
        vw.pack(fill="both", expand=True)
        self.val_tree = vw.tree
        self.val_tree.heading("#0", text="价值等级", anchor="w")
        self.val_tree.heading("req", text="合成所需因果值", anchor="w")
        self.val_tree.heading("scrap", text="分解返还因果值", anchor="w")
        self.val_tree.column("#0", width=160, minwidth=110)
        self.val_tree.column("req", width=130, minwidth=90)
        self.val_tree.column("scrap", width=130, minwidth=90)
        self.val_tree.bind("<<TreeviewSelect>>", self._on_val_select)

        vf = ttk.Frame(left, style="Card.TFrame", padding=(0, 10, 0, 0))
        vf.pack(fill="x")
        self.v_req = tk.StringVar()
        self.v_scrap = tk.StringVar()
        ttk.Label(vf, text="所需因果值:", style="Muted.TLabel").pack(side="left")
        ttk.Entry(vf, textvariable=self.v_req, width=10).pack(side="left", padx=(4, 12))
        ttk.Label(vf, text="返还因果值:", style="Muted.TLabel").pack(side="left")
        ttk.Entry(vf, textvariable=self.v_scrap, width=10).pack(side="left", padx=(4, 12))
        ttk.Button(vf, text="应用修改", style="Accent.TButton", command=self._apply_val_edit).pack(side="left")

        right = ttk.Frame(self._meta_pane, style="Section.TFrame", padding=10)
        self._meta_pane.add(right, weight=2)
        ttk.Label(right, text="道具分类标签列表", style="Title.TLabel").pack(anchor="w", pady=(0, 8))
        cw = ScrolledTreeview(right, columns=("raw", "idx"), show="tree headings", selectmode="browse")
        cw.pack(fill="both", expand=True)
        self.cat_tree = cw.tree
        self.cat_tree.heading("#0", text="中文名称", anchor="w")
        self.cat_tree.heading("raw", text="原始键", anchor="w")
        self.cat_tree.heading("idx", text="索引", anchor="w")
        self.cat_tree.column("#0", width=140, minwidth=100)
        self.cat_tree.column("raw", width=130, minwidth=90)
        self.cat_tree.column("idx", width=65, minwidth=50, stretch=False)

    # ------------------------------------------------------------------ Game Icon Previews
    def _pick_romfs_dir(self) -> None:
        self._pick_romfs_dir_dialog("选择游戏完整 RomFS 目录（含 Layout/Textures/Icon_Item.arc.zst 等）")

    def _refresh_item_icon_combo_values(self) -> None:
        if self._item_icon_combo is None:
            return
        names = self.asset_resolver.list_arc_texture_names(ga.ICON_ITEM_ARC_REL)
        self._item_icon_combo.configure(values=names)

    def _on_item_icon_field_changed(self) -> None:
        if self._suppress_icon_trace or self._cur_item_idx is None:
            return
        self._render_item_icon_preview()

    def _render_item_icon_preview(self) -> None:
        if not self.session or self._cur_item_idx is None or not hasattr(self, "_item_icon_canvas"):
            return
        tbl = self.session.items_table()
        if not (0 <= self._cur_item_idx < len(tbl.rows)):
            return
        row = tbl.rows[self._cur_item_idx]

        def _safe_int(val_str: str, default: int) -> int:
            try:
                return _parse_code_combo(val_str)
            except Exception:
                return default

        def _row_int(key: str, default: int) -> int:
            raw = row.values.get(key)
            return int(raw) if raw is not None and raw != "" else default

        icon_name = self._var("アイコン名").get().strip()
        kind = _safe_int(self._var("種類").get(), _row_int("種類", 15))
        use = _safe_int(self._var("用途").get(), _row_int("用途", 0))
        cat = _safe_int(self._var("カテゴリ").get(), _row_int("カテゴリ", 0))
        rarity = _safe_int(self._var("レア度").get(), _row_int("レア度", 0))

        res = self.asset_resolver.load_item_icon(
            row.key, icon_name=icon_name, kind=kind, use=use, category=cat, rarity=rarity
        )
        self._item_icon_photo = render_icon_preview(
            self._item_icon_canvas,
            self._item_icon_meta_lbl,
            self.p,
            res,
            arc_available=bool(self.asset_resolver.list_arc_texture_names(ga.ICON_ITEM_ARC_REL)),
            arc_filename="Icon_Item.arc.zst",
            explicit_name=icon_name,
            row_key=row.key,
            auto_tag="按分类自动映射",
        )

    def _load_item_tree_thumb(
        self, iid_key: str, icon_name: str, kind: int, use: int, cat: int, rarity: int
    ) -> tk.PhotoImage | None:
        tex = self.asset_resolver.resolve_item_icon_name(
            iid_key, icon_name=icon_name, kind=kind, use=use, category=cat, rarity=rarity
        )
        if not tex:
            return None
        return self._thumb_hydrator.get_or_load(
            tex,
            lambda: self.asset_resolver.load_item_icon_tk(
                iid_key, icon_name=icon_name, kind=kind, use=use, category=cat, rarity=rarity, size=20
            ),
        )

    # ------------------------------------------------------------------ Items Refresh & Actions
    def _refresh_item_list(self, keep_iid: str | None = None) -> None:
        self._thumb_hydrator.cancel()
        self.item_tree.delete(*self.item_tree.get_children())
        if not self.session:
            return
        q = self._item_q.get().strip().lower()
        want_cat = self._item_cat.get()
        hide_derived = self._hide_derived.get()
        tbl = self.session.items_table()
        shown = 0
        pending_thumbs: list[tuple[str, str, str, str, int, int, int, int]] = []
        has_icon_arc = ga.can_decode_bntx() and bool(self.asset_resolver.list_arc_texture_names(ga.ICON_ITEM_ARC_REL))
        for idx, row in enumerate(tbl.rows):
            if hide_derived and _DERIVED_ITEM_RE.search(row.key):
                continue
            st = self.session.row_status(idx)
            if want_cat == "仅 Mod 新增/修改":
                if st.origin_status == "vanilla" and not st.session_edited:
                    continue
            elif want_cat == "未保存修改":
                if not st.session_edited:
                    continue
            elif want_cat != "全部" and st.filter_cat != want_cat:
                continue

            if q:
                hay = f"{row.key} {st.zh_name} {row.values.get('名前', '')} {st.kind_label}".lower()
                if q not in hay:
                    skills_txt = " ".join(
                        str(row.values.get(f, "")) for f in ("使用スキル", "装備スキル", "所持スキル")
                    ).lower()
                    if q not in skills_txt:
                        continue

            stat_str = f"威{row.values.get('威力', 0)}/耐{row.values.get('耐久', 0)}/{row.values.get('値段', 0)}G"
            if st.session_edited:
                status_txt, tag = "已修改", ("edited",)
            elif st.origin_status == "mod_added":
                status_txt, tag = "Mod新增", ("mod_added",)
            elif st.origin_status == "mod_modified":
                status_txt, tag = "Mod修改", ("mod_modified",)
            else:
                status_txt, tag = "原版", ()

            iid = f"I:{idx}"
            disp_name = st.zh_name or row.key
            thumb = None
            if has_icon_arc:
                ic_name = str(row.values.get("アイコン名") or "")
                raw_k = row.values.get("種類")
                raw_u = row.values.get("用途")
                raw_c = row.values.get("カテゴリ")
                raw_r = row.values.get("レア度")
                k_v = int(raw_k) if raw_k is not None and raw_k != "" else 15
                u_v = int(raw_u) if raw_u is not None and raw_u != "" else 0
                c_v = int(raw_c) if raw_c is not None and raw_c != "" else 0
                r_v = int(raw_r) if raw_r is not None and raw_r != "" else 0
                tex = self.asset_resolver.resolve_item_icon_name(
                    row.key, icon_name=ic_name, kind=k_v, use=u_v, category=c_v, rarity=r_v
                )
                thumb = self._item_thumb_refs.get(tex) if tex else None
                if thumb is None and tex:
                    if shown < 32:
                        thumb = self._load_item_tree_thumb(row.key, ic_name, k_v, u_v, c_v, r_v)
                    else:
                        pending_thumbs.append((iid, disp_name, row.key, ic_name, k_v, u_v, c_v, r_v))
            ins_kw: dict[str, Any] = {
                "iid": iid,
                "text": f" {disp_name}" if thumb is not None else disp_name,
                "values": (st.kind_label, stat_str, status_txt, row.key),
                "tags": tag,
            }
            if thumb is not None:
                ins_kw["image"] = thumb
            self.item_tree.insert("", "end", **ins_kw)
            shown += 1

        self._item_count_lbl.configure(text=f"显示 {shown} / {len(tbl.rows)} 条")
        if keep_iid and self.item_tree.exists(keep_iid):
            self._suppress_select_guard = True
            try:
                self.item_tree.selection_set(keep_iid)
                self.item_tree.see(keep_iid)
            finally:
                self._suppress_select_guard = False
        if pending_thumbs:
            self._thumb_hydrator.enqueue(pending_thumbs)

    def _on_item_select(self, _e=None) -> None:
        if self._suppress_select_guard:
            return
        sel = self.item_tree.selection()
        if not sel or not self.session:
            return
        sel_iid = sel[0]
        idx = int(sel_iid[2:])
        if idx == self._cur_item_idx:
            return
        rows = self.session.items_table().rows
        target_key = rows[idx].key if 0 <= idx < len(rows) else f"#{idx}"
        if not self._guard_item_switch_draft(f"切换至道具 {target_key}"):
            self._suppress_select_guard = True
            try:
                prev_iid = f"I:{self._cur_item_idx}" if self._cur_item_idx is not None else ""
                if prev_iid and self.item_tree.exists(prev_iid):
                    self.item_tree.selection_set(prev_iid)
                    self.item_tree.focus(prev_iid)
                    self.item_tree.see(prev_iid)
                else:
                    self.item_tree.selection_remove(*self.item_tree.selection())
            finally:
                self._suppress_select_guard = False
            return
        self._cur_item_idx = idx
        if self.item_tree.exists(sel_iid):
            self._suppress_select_guard = True
            try:
                self.item_tree.selection_set(sel_iid)
                self.item_tree.focus(sel_iid)
                self.item_tree.see(sel_iid)
            finally:
                self._suppress_select_guard = False
        self._populate_item_form(idx)

    def _populate_item_form(self, idx: int, *, preserve_linked_drafts: bool = False) -> None:
        if not self.session:
            return
        tbl = self.session.items_table()
        row = tbl.rows[idx]
        guard_ui.show_shared(self, row.key)
        st = self.session.row_status(idx)
        self.i_title.configure(text=f"#{idx} · {st.zh_name or row.key} ({row.key})")

        self._suppress_icon_trace = True
        try:
            for fdef in tbl.fields:
                uname = fdef.unique_name
                val = row.values.get(uname, "")
                if uname == "種類":
                    self._var(uname).set(_format_code_combo(int(val), ic.ITEM_KIND_LABELS))
                elif uname == "用途":
                    self._var(uname).set(_format_code_combo(int(val), ic.ITEM_USE_LABELS))
                elif uname == "フラグ":
                    self._var(uname).set(f"0x{int(val):08x}")
                elif isinstance(val, list):
                    self._var(uname).set(", ".join(str(x) for x in val))
                else:
                    self._var(uname).set(str(val))
        finally:
            self._suppress_icon_trace = False

        self._sync_flag_checks_from_entry()
        self._render_item_icon_preview()

        n_lbl = str(row.values.get("名前", ""))
        self._name_zh_var.set(self.session.msg_text(n_lbl) if n_lbl else "")
        h_lbl = str(row.values.get("ヘルプ", ""))
        self._help_zh_text.delete("1.0", "end")
        if h_lbl:
            self._help_zh_text.insert("1.0", self.session.msg_text(h_lbl))
        prev = self.session.item_help_preview(row)
        self._help_preview_lbl.configure(text=f"游戏内预览: {prev}" if prev else "游戏内预览: （无说明文本）")

        if int(row.values.get("種類", 15)) == 14:
            self._combat_hint_lbl.configure(
                text="提示：此条目为道具/凭证类（主分类=14），武器与持有补正字段通常为 0；"
                     "若为军团契约/特技书/魔导书，请点击「关联与共鸣 (军团/战技/纹章)」标签页查看及编辑实际数值。"
            )
        else:
            self._combat_hint_lbl.configure(text="")

        self._refresh_item_skill_and_ref_labels()
        self._populate_linked_entity_tab(
            row,
            preserve_art_draft=preserve_linked_drafts,
            preserve_legion_draft=preserve_linked_drafts,
        )

        # Cross-references (clickable global ref Treeview)
        self._refresh_inline_item_refs(row.key)

        # Raw 80 fields table
        v_row = self.session.vanilla_row_for(row.key)
        self._raw_cache = []
        for fdef in tbl.fields:
            uname = fdef.unique_name
            vv = v_row.values.get(uname) if v_row else "—"
            cv = row.values.get(uname)
            changed = v_row is not None and gb._norm_val(vv) != gb._norm_val(cv)
            flabel = self.session.field_label(uname)
            self._raw_cache.append((flabel, fdef.ftype, str(vv), str(cv), changed))
        self._filter_raw_fields()
        self._item_form_snapshot = self._snapshot_item_form()

    def _filter_raw_fields(self) -> None:
        filter_raw_fields_tree(self.raw_field_tree, self._raw_q, self._raw_cache)

    def _refresh_item_skill_and_ref_labels(self) -> None:
        if not self.session:
            return
        for fname, lbl in self._skill_previews.items():
            raw = self._var(fname).get().strip()
            if not raw:
                lbl.configure(text="")
                continue
            sids = [s.strip() for s in raw.replace("，", ",").split(",") if s.strip()]
            lines = []
            for s in sids:
                d = self.session.describe_skill(s)
                if d:
                    lines.append(f"• {d['name']}：{d['summary']}")
                else:
                    lines.append(f"• {self.session.skill_name(s)} ({s})")
            lbl.configure(text="\n".join(lines))

        for field, lbl in self._item_ref_labels.items():
            iid = self._var(field).get().strip()
            lbl.configure(text=self.session.item_name(iid) if iid else "")

    def _populate_linked_entity_tab(
        self,
        row: gb.Row,
        *,
        preserve_art_draft: bool = False,
        preserve_legion_draft: bool = False,
    ) -> None:
        if not self.session:
            return
        keep_art_sid = self._cur_art_sid if (preserve_art_draft and self._has_art_draft()) else None
        keep_art_vals = {k: v.get() for k, v in self._art_vars.items()} if keep_art_sid else None
        keep_art_snap = self._art_form_snapshot if keep_art_sid else None
        keep_leg_lid = self._cur_legion_lid if (preserve_legion_draft and self._has_legion_draft()) else None
        keep_leg_vals = {k: v.get() for k, v in self._legion_vars.items()} if keep_leg_lid else None
        keep_leg_snap = self._legion_form_snapshot if keep_leg_lid else None
        info = self.session.linked_entity_info(row)
        crest_info = self.session.crest_weapon_analysis(row)
        self._legion_edit_box.pack_forget()
        self._crest_edit_box.pack_forget()
        self._cur_legion_lid = None
        self._cur_art_sid = None

        lines: list[str] = []
        if crest_info.get("has_resonance"):
            art_row = crest_info.get("art_row")
            art_desc = crest_info.get("art_desc")
            self._cur_art_sid = crest_info.get("art_sid") or None
            if art_row is not None and art_desc is not None:
                self._crest_hdr_lbl.configure(
                    text=f"专属战技与纹章共鸣: {art_desc['name']} ({self._cur_art_sid})"
                )
                for k in ("物攻", "魔攻", "命中", "必殺", "耐久消費", "内射程", "外射程"):
                    self._art_vars[k].set(str(art_row.values.get(k, 0)))
                a1 = int(art_row.values.get("引数１", 0) or 0)
                if a1 == 0:
                    self._art_vars["引数１"].set("0 - 无纹章限制")
                elif a1 in ic.CREST_CONDITION_MAP:
                    self._art_vars["引数１"].set(f"{a1} - {ic.CREST_CONDITION_MAP[a1][1]}")
                else:
                    self._art_vars["引数１"].set(str(a1))
                req_flat = [s for grp in (art_row.values.get("必要スキル", []) or []) for s in grp if s]
                self._art_vars["必要スキル"].set(", ".join(req_flat))
            else:
                self._crest_hdr_lbl.configure(text=f"武器纹章/共鸣效果 ({row.key})")
                for k in self._art_vars:
                    self._art_vars[k].set("")

            summary_bits = []
            if crest_info["gates"]:
                summary_bits.append("武器门控标记: " + ", ".join(crest_info["gates"]))
            if art_desc and art_desc.get("crest_info"):
                summary_bits.append(f"战技纹章要求: {art_desc['crest_info'][1]} ({art_desc['crest_info'][0]})")
            elif self._cur_art_sid:
                summary_bits.append("战技纹章要求: 无限制")
            if crest_info["creator_range_row"] is not None:
                ca1 = int(crest_info["creator_range_row"].values.get("引数１", 0) or 0)
                c_txt = "已解锁(无纹章也可1～2格)" if ca1 == 0 else f"需条件码 {ca1}(无对应纹章仅1格)"
                summary_bits.append(f"天帝剑动态射程(+1): {c_txt}")
                self._btn_toggle_creator.pack(side="left", padx=(8, 0))
            else:
                self._btn_toggle_creator.pack_forget()
            summary_bits.append("无纹章遗产反噬(-10HP): " + ("已启用" if crest_info["has_recoil"] else "未启用"))
            self._crest_summary_lbl.configure(text=" | ".join(summary_bits))
            self._crest_edit_box.pack(fill="x", pady=(0, 10), before=self._linked_text_card)

            lines.append("【纹章共鸣与门控机制说明】")
            if crest_info["gates"]:
                lines.append(f"  1. 武器在 Item.bin 挂载门控标记: {', '.join(crest_info['gates'])}")
            if art_desc:
                lines.append(f"  2. 专属战技 {art_desc['name']} ({art_desc['sid']}) -> {art_desc['summary']}")
            if crest_info["crest_sources"]:
                lines.append("  3. 可授予对应纹章的道具: " + "；".join(crest_info["crest_sources"][:8]))
            if crest_info["sacred_effects"]:
                for se in crest_info["sacred_effects"]:
                    sd = self.session.describe_skill(se)
                    if sd:
                        lines.append(f"  • 神圣武器效果 {se} -> {sd['summary']}")
            lines.append("")
        leg = info.get("legion")
        if leg is not None:
            lrow: gb.Row = leg["row"]
            self._cur_legion_lid = leg["lid"]
            self._legion_hdr_lbl.configure(text=f"关联军团 (Legion.bin): {leg['name']} ({leg['lid']})")
            for k, var in self._legion_vars.items():
                v = lrow.values.get(k, "")
                var.set(", ".join(str(x) for x in v) if isinstance(v, list) else str(v))
            self._legion_edit_box.pack(fill="x", pady=(0, 10), before=self._linked_text_card)
            if leg["help"]:
                lines.append(f"【Legion.bin 军团说明】\n{leg['help']}\n")
            g = leg.get("gambit")
            if g:
                b_str = ", ".join(f"{k}{'+' if v > 0 else ''}{v}" for k, v in g["bonuses"].items()) or "无"
                lines.append(
                    f"【军团计略 (Skill.bin)】 {g['name']} ({g['sid']})\n"
                    f"  次数: {g['uses']} | 范围: {g['range_id']} | 数值: {b_str}\n"
                    f"  说明: {g['help']}\n"
                )
            for es in leg.get("extra_skills", []):
                b_str = ", ".join(f"{k}{'+' if v > 0 else ''}{v}" for k, v in es["bonuses"].items()) or "无显式补正"
                lines.append(f"【追加军团特技】 {es['name'] or es['sid']} ({es['sid']}) -> {b_str}")

        per = info.get("person")
        if per is not None:
            s_str = ", ".join(f"{k}:{v}" for k, v in per["stats"].items())
            lines.append(
                f"【关联角色 (Person.bin)】 {per['name']} ({per['pid']})\n"
                f"  默认兵种: {per['job']}\n"
                f"  基础属性: {s_str}\n"
                f"  强制特技: {', '.join(per['skills'])}\n"
            )

        if info.get("skills"):
            lines.append("【关联特技 / 战技 / 魔法详情 (Skill.bin)】")
            for sk in info["skills"]:
                b_str = ", ".join(f"{k}{'+' if v > 0 else ''}{v}" for k, v in sk["bonuses"].items())
                rng = f"{sk['range'][0]}~{sk['range'][1]}" if any(sk["range"]) else (sk["range_id"] or "—")
                lines.append(
                    f"  [{sk['source_field']}] {sk['name']} ({sk['sid']})\n"
                    f"    耐久消耗={sk['cost']} | 次数={sk['uses']} | 范围={rng}"
                    + (f" | 补正: {b_str}" if b_str else "")
                    + (f"\n    说明: {sk['help']}" if sk["help"] else "")
                )

        if info.get("lottery"):
            lgrp_lbl = self.session.lottery_group_label(info.get("lottery_group", ""))
            lines.append(f"\n【关联抽奖池 ({lgrp_lbl})】")
            for ent in info["lottery"]:
                cond = f" [{', '.join(ent['cond'])}]" if ent["cond"] else ""
                lines.append(f"  - {ent['name']} ({ent['iid']}) | 比重={ent['weight']} ({ent['pct']:.1f}%){cond}")

        self.linked_text.delete("1.0", "end")
        self.linked_text.insert(
            "1.0",
            "\n".join(lines) if lines else "当前道具为标准条目，无跨表关联的军团/特技/抽奖/角色实体。",
        )
        if keep_art_sid and self._cur_art_sid == keep_art_sid and keep_art_vals is not None:
            for k, val in keep_art_vals.items():
                if k in self._art_vars:
                    self._art_vars[k].set(val)
            self._art_form_snapshot = keep_art_snap
        else:
            self._art_form_snapshot = self._snapshot_art_form() if self._cur_art_sid else None
        if keep_leg_lid and self._cur_legion_lid == keep_leg_lid and keep_leg_vals is not None:
            for k, val in keep_leg_vals.items():
                if k in self._legion_vars:
                    self._legion_vars[k].set(val)
            self._legion_form_snapshot = keep_leg_snap
        else:
            self._legion_form_snapshot = self._snapshot_legion_form() if self._cur_legion_lid else None

    def _pick_legion_gambit(self) -> None:
        if not self.session:
            return
        dlg = SkillPickerDialog(
            self,
            "选择军团计略 (SID_*)",
            self.session.all_skills,
            self.p,
            initial_value=self._legion_vars["計略"].get().strip(),
        )
        self.wait_window(dlg)
        if dlg.result is not None:
            self._legion_vars["計略"].set(dlg.result)

    def _apply_legion_edit(self) -> bool:
        if not self.session or not self._cur_legion_lid:
            return False
        try:
            updates = {k: var.get() for k, var in self._legion_vars.items()}
            outcome = guard_ui.guarded_edit(self, self._cur_legion_lid, lambda trial: trial.update_legion_row(self._cur_legion_lid, updates))
            if outcome is None:
                return False
        except Exception as exc:
            messagebox.showerror("保存军团修改失败", str(exc))
            return False
        if self._cur_item_idx is not None:
            self._populate_linked_entity_tab(
                self.session.items_table().rows[self._cur_item_idx],
                preserve_art_draft=True,
            )
        self._update_dirty_lbl()
        self._set_status(f"已更新关联军团 {self._cur_legion_lid} (Legion.bin)")
        self._notify_data_changed()
        return True

    def _apply_art_edit(self) -> bool:
        if not self.session or not self._cur_art_sid:
            messagebox.showinfo("提示", "当前道具没有可编辑的专属战技 (使用スキル)。")
            return False
        try:
            a1 = _parse_code_combo(self._art_vars["引数１"].get())
            updates = {
                "物攻": self._art_vars["物攻"].get(),
                "魔攻": self._art_vars["魔攻"].get(),
                "命中": self._art_vars["命中"].get(),
                "必殺": self._art_vars["必殺"].get(),
                "耐久消費": self._art_vars["耐久消費"].get(),
                "内射程": self._art_vars["内射程"].get(),
                "外射程": self._art_vars["外射程"].get(),
                "引数１": a1,
                "比較": 1 if a1 > 0 else 0,
                "必要スキル": self._art_vars["必要スキル"].get(),
            }
            outcome = guard_ui.guarded_edit(self, self._cur_art_sid, lambda trial: trial.update_skill_row(self._cur_art_sid, updates))
            if outcome is None:
                return False
        except Exception as exc:
            messagebox.showerror("保存战技修改失败", str(exc))
            return False
        if self._cur_item_idx is not None:
            row = self.session.items_table().rows[self._cur_item_idx]
            self._refresh_item_skill_and_ref_labels()
            self._populate_linked_entity_tab(row, preserve_legion_draft=True)
        self._update_dirty_lbl()
        self._set_status(f"已更新专属战技 {self._cur_art_sid} (Skill.bin)")
        self._notify_data_changed()
        return True

    def _open_art_in_skill_editor(self) -> None:
        if self._on_open_skill and self._cur_art_sid:
            self._on_open_skill(self._cur_art_sid)

    def _open_skill_sid_from_field(self, field_name: str) -> None:
        sid = self._var(field_name).get().strip()
        if self._on_open_skill and sid:
            self._on_open_skill(sid)

    def _unlock_art_crest(self) -> None:
        if not self.session or not self._cur_art_sid:
            return
        outcome = guard_ui.guarded_edit(self, self._cur_art_sid, lambda trial: trial.update_skill_row(self._cur_art_sid, {'引数１': 0, '比較': 0}))
        if outcome is None:
            return False
        if "引数１" in self._art_vars:
            new_a1 = "0 - 无纹章限制"
            self._art_vars["引数１"].set(new_a1)
            self._patch_art_snapshot_field("引数１", new_a1)
        if self._cur_item_idx is not None:
            row = self.session.items_table().rows[self._cur_item_idx]
            self._refresh_item_skill_and_ref_labels()
            self._populate_linked_entity_tab(row, preserve_art_draft=True, preserve_legion_draft=True)
        self._update_dirty_lbl()
        self._set_status(f"已解除 {self._cur_art_sid} 的纹章限制")

    def _toggle_creator_range(self) -> None:
        if not self.session:
            return
        cr = self.session.find_editable_skill_row("SID_G0_TH_WeaponEffect_CreatorRange")
        if cr is None:
            return
        currently_locked = int(cr.values.get("引数１", 0) or 0) != 0
        outcome = guard_ui.guarded_edit(self, cr.key, lambda trial: trial.set_creator_range_unlocked(currently_locked))
        if outcome is None:
            return False
        if self._cur_item_idx is not None:
            row = self.session.items_table().rows[self._cur_item_idx]
            self._refresh_item_skill_and_ref_labels()
            self._populate_linked_entity_tab(row, preserve_art_draft=True, preserve_legion_draft=True)
        self._update_dirty_lbl()
        self._set_status("已" + ("解锁" if currently_locked else "恢复") + "天帝剑无纹章 1～2 格射程")

    def _toggle_recoil(self) -> None:
        if not self.session or self._cur_item_idx is None:
            return
        recoil_sid = "SID_G0_TH_WeaponEffect_RelicRecoil"
        row = self.session.items_table().rows[self._cur_item_idx]
        pre_eq = [str(x) for x in (row.values.get("装備スキル", []) or [])]
        has_recoil = recoil_sid in pre_eq
        enable_recoil = not has_recoil
        outcome = guard_ui.guarded_edit(self, row.key, lambda trial: trial.set_item_recoil_enabled(self._cur_item_idx, enable_recoil))
        if outcome is None:
            return False
        row = self.session.items_table().rows[self._cur_item_idx]

        def _toggle_skill_token(tokens: list[str], sid: str, enable: bool) -> list[str]:
            if enable:
                return tokens if sid in tokens else [*tokens, sid]
            return [s for s in tokens if s != sid]

        form_eq = [s.strip() for s in self._var("装備スキル").get().replace("，", ",").split(",") if s.strip()]
        new_form_eq = ", ".join(_toggle_skill_token(form_eq, recoil_sid, enable_recoil))
        self._var("装備スキル").set(new_form_eq)
        if self._item_form_snapshot is not None:
            snap_raw = dict(self._item_form_snapshot[0]).get("装備スキル", "")
            snap_eq = [s.strip() for s in snap_raw.replace("，", ",").split(",") if s.strip()]
            new_snap_eq = ", ".join(_toggle_skill_token(snap_eq, recoil_sid, enable_recoil))
            self._patch_item_snapshot_field("装備スキル", new_snap_eq)

        self._refresh_item_skill_and_ref_labels()
        self._populate_linked_entity_tab(row, preserve_art_draft=True, preserve_legion_draft=True)
        self._refresh_item_list(keep_iid=f"I:{self._cur_item_idx}")
        self._update_dirty_lbl()
        self._set_status("已" + ("移除" if has_recoil else "恢复") + "无纹章遗产反噬 (-10HP)")
        self._notify_data_changed()

    def _sync_flag_checks_from_entry(self) -> None:
        if self._syncing_flags:
            return
        self._syncing_flags = True
        try:
            val = int(self._var("フラグ").get().strip() or "0", 0)
        except ValueError:
            val = 0
        for bit, bv in self.i_flag_vars.items():
            bv.set(bool(val & (1 << bit)))
        self._syncing_flags = False

    def _sync_flag_entry_from_checks(self) -> None:
        if self._syncing_flags:
            return
        self._syncing_flags = True
        try:
            val = int(self._var("フラグ").get().strip() or "0", 0)
        except ValueError:
            val = 0
        for bit, bv in self.i_flag_vars.items():
            if bv.get():
                val |= 1 << bit
            else:
                val &= ~(1 << bit)
        self._var("フラグ").set(f"0x{val:08x}")
        self._syncing_flags = False

    def _pick_skill(self, field_name: str, *, multi: bool) -> None:
        if not self.session:
            return
        dlg = SkillPickerDialog(
            self,
            f"选择特技 -> {field_name}",
            self.session.all_skills,
            self.p,
            initial_value=self._var(field_name).get().strip(),
        )
        self.wait_window(dlg)
        if dlg.result is None:
            return
        if not multi:
            self._var(field_name).set(dlg.result)
        elif dlg.result:
            cur = [x.strip() for x in self._var(field_name).get().replace("，", ",").split(",") if x.strip()]
            if dlg.result not in cur:
                cur.append(dlg.result)
            self._var(field_name).set(", ".join(cur))
        else:
            self._var(field_name).set("")
        self._refresh_item_skill_and_ref_labels()

    def _pick_ref_item(self, field_name: str) -> None:
        if not self.session:
            return
        dlg = ItemPickerDialog(
            self,
            f"选择道具 -> {field_name}",
            self.session.item_picker_entries(),
            self.p,
            initial_value=self._var(field_name).get().strip(),
        )
        self.wait_window(dlg)
        if dlg.result is not None:
            self._var(field_name).set(dlg.result)
            self._refresh_item_skill_and_ref_labels()

    def _collect_item_form_updates(self) -> dict[str, Any]:
        assert self.session is not None
        tbl = self.session.items_table()
        updates: dict[str, Any] = {}
        for fdef in tbl.fields:
            uname = fdef.unique_name
            if uname not in self.i_vars:
                continue
            raw = self.i_vars[uname].get()
            if uname in ("種類", "用途"):
                updates[uname] = _parse_code_combo(raw)
            else:
                updates[uname] = raw
        return updates

    def _apply_item_edit(self) -> bool:
        if not self.session or self._cur_item_idx is None:
            return False
        idx = self._cur_item_idx
        tbl = self.session.items_table()
        cur_row = tbl.rows[idx]
        fmap = {f.unique_name: f for f in tbl.fields}
        try:
            updates = self._collect_item_form_updates()
            preview_values = dict(cur_row.values)
            for fname, raw_val in updates.items():
                fdef = fmap.get(fname)
                if fdef is not None:
                    preview_values[fname] = ic.coerce_field_value(fdef.ftype, raw_val)
            n_lbl = updates.get("名前", "")
            h_lbl = updates.get("ヘルプ", "")
            name_zh = self._name_zh_var.get().strip() if n_lbl else None
            help_zh = self._help_zh_text.get("1.0", "end-1c").strip() if h_lbl else None
        except Exception as exc:
            messagebox.showerror("保存道具字段失败", str(exc))
            return False

        preview_row = gb.Row(
            key=cur_row.key,
            idx=cur_row.idx,
            kind_flag=cur_row.kind_flag,
            sub_flag=cur_row.sub_flag,
            excel_row=cur_row.excel_row,
            extra_q3=cur_row.extra_q3,
            values=preview_values,
            in_sheet_tbl=cur_row.in_sheet_tbl,
        )
        new_crest = self.session.crest_weapon_analysis(preview_row)
        new_art_sid = (new_crest.get("art_sid") or None) if new_crest.get("has_resonance") else None
        new_leg = self.session.linked_entity_info(preview_row).get("legion")
        new_leg_lid = new_leg["lid"] if new_leg is not None else None
        art_will_change = bool(self._has_art_draft() and new_art_sid != self._cur_art_sid)
        leg_will_change = bool(self._has_legion_draft() and new_leg_lid != self._cur_legion_lid)
        if art_will_change or leg_will_change:
            parts: list[str] = []
            if art_will_change:
                parts.append(f"关联战技 ({self._cur_art_sid})")
            if leg_will_change:
                parts.append(f"关联军团 ({self._cur_legion_lid})")
            ans = messagebox.askyesnocancel(
                "存在未应用的关联表单修改",
                f"应用道具主表修改后关联对象将会变化，但当前{'、'.join(parts)}有尚未应用的修改。\n"
                "在继续应用道具主表修改前，是否先应用原关联对象的修改？\n\n"
                "• 是：先应用原关联修改再继续\n"
                "• 否：放弃原关联草稿并继续\n"
                "• 取消：保留当前全部表单，不应用主表修改",
                parent=self,
            )
            if ans is None:
                return False
            if ans is True:
                if art_will_change and not self._apply_art_edit():
                    return False
                if leg_will_change and not self._apply_legion_edit():
                    return False

        try:
            # Rebinding a label must not copy the old display text over the new label.
            if n_lbl != cur_row.values.get("名前"):
                name_zh = None
            if h_lbl != cur_row.values.get("ヘルプ"):
                help_zh = None
            outcome = guard_ui.guarded_edit(self, cur_row.key, lambda trial: trial.update_item_row(idx, updates, name_zh=name_zh, help_zh=help_zh))
            if outcome is None:
                return False
        except Exception as exc:
            messagebox.showerror("保存道具字段失败", str(exc))
            return False

        self._refresh_item_list(keep_iid=f"I:{idx}")
        self._populate_item_form(idx, preserve_linked_drafts=True)
        self._update_dirty_lbl()
        row = self.session.items_table().rows[idx]
        self._set_status(f"已更新道具 {row.key}")
        self._notify_data_changed()
        return True

    def _clone_item(self) -> None:
        if not self.session or self._cur_item_idx is None:
            return
        src = self.session.items_table().rows[self._cur_item_idx]
        new_key = simpledialog.askstring(
            "复制为新道具", "输入新道具内部编号 (建议以 IID_G0_ 或 IID_CUSTOM_ 开头):",
            initialvalue=f"{src.key}_Copy", parent=self,
        )
        if not new_key:
            return
        new_zh = simpledialog.askstring(
            "新道具中文名称", "输入新道具中文名称 (留空则沿用原名称标签):",
            initialvalue=f"{self.session.item_name(src.key)}·改", parent=self,
        )
        slug = new_key.removeprefix("IID_")
        name_lbl = f"MIID_{slug}" if new_zh else ""
        try:
            new_idx = self.session.clone_item_row(
                self._cur_item_idx, new_key,
                new_name_label=name_lbl, new_name_zh=new_zh if name_lbl else None,
            )
        except Exception as exc:
            messagebox.showerror("复制失败", str(exc))
            return
        self._cur_item_idx = new_idx
        self._refresh_item_list(keep_iid=f"I:{new_idx}")
        self._populate_item_form(new_idx)
        self._update_dirty_lbl()
        self._set_status(f"已克隆创建新道具 {new_key}")
        self._notify_data_changed()

    def _revert_item(self, to_vanilla: bool) -> None:
        if not self.session or self._cur_item_idx is None:
            return
        outcome = guard_ui.guarded_edit(self, self.session.items_table().rows[self._cur_item_idx].key, lambda trial: trial.revert_item_row(self._cur_item_idx, to_vanilla=to_vanilla))
        if outcome is None:
            return False
        ok = outcome.value
        if not ok:
            messagebox.showinfo("提示", "该条目在目标基线中不存在，无法恢复。")
            return
        self._refresh_item_list(keep_iid=f"I:{self._cur_item_idx}")
        self._populate_item_form(self._cur_item_idx)
        self._update_dirty_lbl()
        self._set_status("已恢复该道具数值")
        self._notify_data_changed()

    def _delete_item(self) -> None:
        if not self.session or self._cur_item_idx is None:
            return
        row = self.session.items_table().rows[self._cur_item_idx]
        if not messagebox.askyesno("确认删除", f"确认从当前 Item.bin 删除新增道具 {row.key}？"):
            return
        try:
            if not guard_ui.guarded_delete(self, row.key, "delete_added_item_row", self._cur_item_idx):
                return
        except Exception as exc:
            messagebox.showerror("无法删除", str(exc))
            return
        self._cur_item_idx = None
        self._item_form_snapshot = None
        self._art_form_snapshot = None
        self._legion_form_snapshot = None
        self._refresh_item_list()
        self._update_dirty_lbl()
        self._set_status(f"已删除 {row.key}")
        self._notify_data_changed()

    def _resolve_shop_group(self, tbl: gb.Table | None, sel_iid: str | None) -> gb.Group | None:
        if tbl is None or not sel_iid:
            return None
        g_idx = self._shop_grp_iid_to_idx.get(sel_iid)
        if g_idx is not None and 0 <= g_idx < len(tbl.groups):
            return tbl.groups[g_idx]
        return next((g for g in tbl.groups if g.name == sel_iid), None)

    def _resolve_lottery_group(self, tbl: gb.Table | None, sel_iid: str | None) -> gb.Group | None:
        if tbl is None or not sel_iid:
            return None
        g_idx = self._lot_grp_iid_to_idx.get(sel_iid)
        if g_idx is not None and 0 <= g_idx < len(tbl.groups):
            return tbl.groups[g_idx]
        return next((g for g in tbl.groups if g.name == sel_iid), None)

    def _is_cur_shop_group_dup(self) -> bool:
        if not self._cur_shop_group:
            return False
        if self._cur_shop_group in self._dup_shop_group_iids:
            return True
        if not self.session:
            return False
        tbl = self.session.shops_table()
        if tbl is None:
            return True
        grp = self._resolve_shop_group(tbl, self._cur_shop_group)
        if grp is None:
            return True
        return (
            self._cur_shop_group != grp.name
            or sum(1 for g in tbl.groups if g.name == grp.name) > 1
        )

    def _is_cur_lot_group_dup(self) -> bool:
        if not self._cur_lot_group:
            return False
        if self._cur_lot_group in self._dup_lot_group_iids:
            return True
        if not self.session:
            return False
        tbl = self.session.lottery_table()
        if tbl is None:
            return True
        grp = self._resolve_lottery_group(tbl, self._cur_lot_group)
        if grp is None:
            return True
        return (
            self._cur_lot_group != grp.name
            or sum(1 for g in tbl.groups if g.name == grp.name) > 1
        )

    def _warn_dup_group_readonly(self, kind_label: str, sel_iid: str) -> None:
        messagebox.showwarning(
            "同名分组只读",
            f"{kind_label}存在同名分组或无法唯一定位当前分组（{sel_iid}），普通编辑器仅支持只读浏览，"
            "禁止添加、修改或删除，以避免误改同名分组。\n\n"
            "请使用全局引用批量替换功能精确定位处理。",
            parent=self,
        )

    # ------------------------------------------------------------------ Shops Actions
    def _refresh_shop_groups(self) -> None:
        self.shop_grp_tree.delete(*self.shop_grp_tree.get_children())
        self._shop_grp_iid_to_idx.clear()
        self._dup_shop_group_iids.clear()
        if not self.session:
            return
        tbl = self.session.shops_table()
        if not tbl:
            return
        name_counts = collections.Counter(g.name for g in tbl.groups)
        q = self._shop_q.get().strip().lower()
        for g_idx, g in enumerate(tbl.groups):
            g_lbl = self.session.shop_group_label(g.name)
            is_dup = name_counts[g.name] > 1
            if is_dup:
                g_iid = f"{g.name}#{g_idx}"
                disp_lbl = f"{g_lbl} [#{g_idx} · 同名只读]"
                self._dup_shop_group_iids.add(g_iid)
            else:
                g_iid = g.name
                disp_lbl = g_lbl
            self._shop_grp_iid_to_idx[g_iid] = g_idx
            if q:
                in_grp = q in g.name.lower() or q in g_lbl.lower() or any(
                    q in str(r.values.get("アイテム", "")).lower()
                    or q in self.session.item_name(str(r.values.get("アイテム", ""))).lower()
                    for r in g.rows
                )
                if not in_grp:
                    continue
            self.shop_grp_tree.insert("", "end", iid=g_iid, text=disp_lbl, values=(len(g.rows),))

    def _on_shop_group_select(self, _e=None) -> None:
        sel = self.shop_grp_tree.selection()
        if not sel or not self.session:
            return
        if sel[0] == self._cur_shop_group:
            return
        self._cur_shop_group = sel[0]
        self._cur_shop_idx = None
        self._shop_form_snapshot = None
        self._refresh_shop_items()

    def _refresh_shop_items(self) -> None:
        self.shop_item_tree.delete(*self.shop_item_tree.get_children())
        if not self.session or not self._cur_shop_group:
            return
        tbl = self.session.shops_table()
        grp = self._resolve_shop_group(tbl, self._cur_shop_group)
        if not grp:
            return
        is_dup = self._is_cur_shop_group_dup()
        ro_sfx = " [同名只读]" if is_dup else ""
        self.shop_grp_lbl.configure(text=f"{self.session.shop_group_label(grp.name)}{ro_sfx} · 共 {len(grp.rows)} 件商品")
        for i, r in enumerate(grp.rows):
            iid = str(r.values.get("アイテム", ""))
            zh = self.session.item_name(iid) or iid
            self.shop_item_tree.insert(
                "", "end", iid=f"S:{i}", text=zh,
                values=(r.values.get("値段", 0), r.values.get("在庫数", 0), iid),
            )

    def _on_shop_item_select(self, _e=None, *, force: bool = False) -> None:
        sel = self.shop_item_tree.selection()
        if not sel or not self.session or not self._cur_shop_group:
            return
        idx = int(sel[0][2:])
        if not force and idx == self._cur_shop_idx:
            return
        self._cur_shop_idx = idx
        grp = self._resolve_shop_group(self.session.shops_table(), self._cur_shop_group)
        if grp is None or not (0 <= idx < len(grp.rows)):
            return
        r = grp.rows[idx]
        iid = str(r.values.get("アイテム", ""))
        is_dup = self._is_cur_shop_group_dup()
        ro_sfx = " [同名只读]" if is_dup else ""
        self.s_title.configure(text=f"{self.session.shop_group_label(grp.name)}[{idx}]{ro_sfx} · {self.session.item_name(iid)}")
        for k, var in self.s_vars.items():
            v = r.values.get(k, "")
            var.set(", ".join(str(x) for x in v) if isinstance(v, list) else str(v))
        self.s_item_lbl.configure(text=self.session.item_name(iid))
        self._shop_form_snapshot = None if is_dup else self._snapshot_shop_form()

    def _pick_shop_item(self) -> None:
        if not self.session:
            return
        dlg = ItemPickerDialog(
            self,
            "选择商店出售道具",
            self.session.item_picker_entries(),
            self.p,
            initial_value=self.s_vars["アイテム"].get().strip(),
        )
        self.wait_window(dlg)
        if dlg.result is not None:
            self.s_vars["アイテム"].set(dlg.result)
            self.s_item_lbl.configure(text=self.session.item_name(dlg.result))

    def _apply_shop_edit(self) -> bool:
        if not self.session or not self._cur_shop_group or self._cur_shop_idx is None:
            return False
        if self._is_cur_shop_group_dup():
            self._warn_dup_group_readonly("商店", self._cur_shop_group)
            return False
        try:
            vals = {k: var.get() for k, var in self.s_vars.items()}
            self.session.update_shop_row(self._cur_shop_group, self._cur_shop_idx, vals)
        except Exception as exc:
            messagebox.showerror("商店编辑失败", str(exc), parent=self)
            return False
        keep = f"S:{self._cur_shop_idx}"
        self._shop_form_snapshot = self._snapshot_shop_form()
        self._refresh_shop_items()
        if self.shop_item_tree.exists(keep):
            self.shop_item_tree.selection_set(keep)
        self._update_dirty_lbl()
        self._set_status(f"已更新商店 {self._cur_shop_group}[{self._cur_shop_idx}]")
        self._notify_data_changed()
        return True

    def _add_shop_item(self) -> None:
        if not self.session or not self._cur_shop_group:
            return
        if self._is_cur_shop_group_dup():
            self._warn_dup_group_readonly("商店", self._cur_shop_group)
            return
        dlg = ItemPickerDialog(self, f"添加到 {self._cur_shop_group}", self.session.item_picker_entries(), self.p)
        self.wait_window(dlg)
        if not dlg.result:
            return
        idx = self.session.add_shop_row(self._cur_shop_group, dlg.result)
        self._refresh_shop_items()
        self._refresh_shop_groups()
        self.shop_item_tree.selection_set(f"S:{idx}")
        self._on_shop_item_select(force=True)
        self._update_dirty_lbl()
        self._notify_data_changed()

    def _remove_shop_item(self) -> None:
        if not self.session or not self._cur_shop_group or self._cur_shop_idx is None:
            return
        if self._is_cur_shop_group_dup():
            self._warn_dup_group_readonly("商店", self._cur_shop_group)
            return
        self.session.remove_shop_row(self._cur_shop_group, self._cur_shop_idx)
        self._cur_shop_idx = None
        self._shop_form_snapshot = None
        self._refresh_shop_items()
        self._refresh_shop_groups()
        self._update_dirty_lbl()
        self._notify_data_changed()

    # ------------------------------------------------------------------ Lottery Actions
    def _refresh_lottery_groups(self) -> None:
        self.lot_grp_tree.delete(*self.lot_grp_tree.get_children())
        self._lot_grp_iid_to_idx.clear()
        self._dup_lot_group_iids.clear()
        if not self.session:
            return
        tbl = self.session.lottery_table()
        if not tbl:
            return
        name_counts = collections.Counter(g.name for g in tbl.groups)
        q = self._lot_q.get().strip().lower()
        for g_idx, g in enumerate(tbl.groups):
            g_lbl = self.session.lottery_group_label(g.name)
            is_dup = name_counts[g.name] > 1
            if is_dup:
                g_iid = f"{g.name}#{g_idx}"
                disp_lbl = f"{g_lbl} [#{g_idx} · 同名只读]"
                self._dup_lot_group_iids.add(g_iid)
            else:
                g_iid = g.name
                disp_lbl = g_lbl
            self._lot_grp_iid_to_idx[g_iid] = g_idx
            if q:
                in_grp = q in g.name.lower() or q in g_lbl.lower() or any(
                    q in str(r.values.get("アイテム", "")).lower()
                    or q in self.session.item_name(str(r.values.get("アイテム", ""))).lower()
                    for r in g.rows
                )
                if not in_grp:
                    continue
            self.lot_grp_tree.insert("", "end", iid=g_iid, text=disp_lbl, values=(len(g.rows),))

    def _on_lottery_group_select(self, _e=None) -> None:
        sel = self.lot_grp_tree.selection()
        if not sel or not self.session:
            return
        if sel[0] == self._cur_lot_group:
            return
        self._cur_lot_group = sel[0]
        self._cur_lot_idx = None
        self._lottery_form_snapshot = None
        self._refresh_lottery_items()

    def _refresh_lottery_items(self) -> None:
        self.lot_item_tree.delete(*self.lot_item_tree.get_children())
        if not self.session or not self._cur_lot_group:
            return
        tbl = self.session.lottery_table()
        grp = self._resolve_lottery_group(tbl, self._cur_lot_group)
        if not grp:
            return
        is_dup = self._is_cur_lot_group_dup()
        ro_sfx = " [同名只读]" if is_dup else ""
        self.lot_grp_lbl.configure(text=f"{self.session.lottery_group_label(grp.name)}{ro_sfx} · 共 {len(grp.rows)} 条")
        for i, r in enumerate(grp.rows):
            iid = str(r.values.get("アイテム", ""))
            zh = self.session.item_name(iid) or iid
            cond = ", ".join(r.values.get("条件", []))
            self.lot_item_tree.insert(
                "", "end", iid=f"L:{i}", text=zh,
                values=(r.values.get("比重", 0), iid, cond),
            )

    def _on_lottery_item_select(self, _e=None, *, force: bool = False) -> None:
        sel = self.lot_item_tree.selection()
        if not sel or not self.session or not self._cur_lot_group:
            return
        idx = int(sel[0][2:])
        if not force and idx == self._cur_lot_idx:
            return
        self._cur_lot_idx = idx
        grp = self._resolve_lottery_group(self.session.lottery_table(), self._cur_lot_group)
        if grp is None or not (0 <= idx < len(grp.rows)):
            return
        r = grp.rows[idx]
        iid = str(r.values.get("アイテム", ""))
        is_dup = self._is_cur_lot_group_dup()
        ro_sfx = " [同名只读]" if is_dup else ""
        self.l_title.configure(text=f"{self.session.lottery_group_label(grp.name)}[{idx}]{ro_sfx} · {self.session.item_name(iid)}")
        self.l_vars["アイテム"].set(iid)
        self.l_vars["比重"].set(str(r.values.get("比重", 0)))
        self.l_vars["条件"].set(", ".join(r.values.get("条件", [])))
        self.l_item_lbl.configure(text=self.session.item_name(iid))
        self._lottery_form_snapshot = None if is_dup else self._snapshot_lottery_form()

    def _pick_lottery_item(self) -> None:
        if not self.session:
            return
        dlg = ItemPickerDialog(
            self,
            "选择抽奖道具",
            self.session.item_picker_entries(),
            self.p,
            initial_value=self.l_vars["アイテム"].get().strip(),
        )
        self.wait_window(dlg)
        if dlg.result is not None:
            self.l_vars["アイテム"].set(dlg.result)
            self.l_item_lbl.configure(text=self.session.item_name(dlg.result))

    def _apply_lottery_edit(self) -> bool:
        if not self.session or not self._cur_lot_group or self._cur_lot_idx is None:
            return False
        if self._is_cur_lot_group_dup():
            self._warn_dup_group_readonly("抽奖池", self._cur_lot_group)
            return False
        try:
            vals = {k: var.get() for k, var in self.l_vars.items()}
            outcome = guard_ui.guarded_edit(self, "", lambda trial: trial.update_lottery_row(self._cur_lot_group, self._cur_lot_idx, vals),
                template=guard_ui.guard.template_key("item_lottery", self._cur_lot_group))
            if outcome is None:
                return False
        except Exception as exc:
            messagebox.showerror("抽奖池编辑失败", str(exc), parent=self)
            return False
        keep = f"L:{self._cur_lot_idx}"
        self._lottery_form_snapshot = self._snapshot_lottery_form()
        self._refresh_lottery_items()
        if self.lot_item_tree.exists(keep):
            self.lot_item_tree.selection_set(keep)
        self._update_dirty_lbl()
        self._set_status(f"已更新抽奖池 {self._cur_lot_group}[{self._cur_lot_idx}]")
        self._notify_data_changed()
        return True

    def _add_lottery_item(self) -> None:
        if not self.session or not self._cur_lot_group:
            return
        if self._is_cur_lot_group_dup():
            self._warn_dup_group_readonly("抽奖池", self._cur_lot_group)
            return
        dlg = ItemPickerDialog(self, f"添加到 {self._cur_lot_group}", self.session.item_picker_entries(), self.p)
        self.wait_window(dlg)
        if not dlg.result:
            return
        outcome = guard_ui.guarded_edit(self, "", lambda trial: trial.add_lottery_row(self._cur_lot_group, dlg.result),
            template=guard_ui.guard.template_key("item_lottery", self._cur_lot_group))
        if outcome is None:
            return False
        idx = outcome.value
        self._refresh_lottery_items()
        self._refresh_lottery_groups()
        self.lot_item_tree.selection_set(f"L:{idx}")
        self._on_lottery_item_select(force=True)
        self._update_dirty_lbl()
        self._notify_data_changed()

    def _remove_lottery_item(self) -> None:
        if not self.session or not self._cur_lot_group or self._cur_lot_idx is None:
            return
        if self._is_cur_lot_group_dup():
            self._warn_dup_group_readonly("抽奖池", self._cur_lot_group)
            return
        outcome = guard_ui.guarded_edit(self, "", lambda trial: trial.remove_lottery_row(self._cur_lot_group, self._cur_lot_idx),
            template=guard_ui.guard.template_key("item_lottery", self._cur_lot_group))
        if outcome is None:
            return False
        self._cur_lot_idx = None
        self._lottery_form_snapshot = None
        self._refresh_lottery_items()
        self._refresh_lottery_groups()
        self._update_dirty_lbl()
        self._notify_data_changed()

    # ------------------------------------------------------------------ Value & Category
    def _refresh_value_and_category(self) -> None:
        self.val_tree.delete(*self.val_tree.get_children())
        self.cat_tree.delete(*self.cat_tree.get_children())
        if not self.session:
            return
        vt = self.session.value_table()
        if vt:
            for i, r in enumerate(vt.rows):
                k_zh = r.key.replace("レベル", "等级 ")
                self.val_tree.insert(
                    "", "end", iid=f"V:{i}", text=k_zh,
                    values=(r.values.get("必要因果値", 0), r.values.get("廃棄因果値", 0)),
                )
        ct = self.session.category_table()
        if ct:
            for i, r in enumerate(ct.rows):
                self.cat_tree.insert(
                    "", "end", iid=f"C:{i}", text=self.session.category_tag_label(r.key),
                    values=(r.key, i),
                )

    def _on_val_select(self, _e=None) -> None:
        sel = self.val_tree.selection()
        if not sel or not self.session:
            return
        idx = int(sel[0][2:])
        self._cur_val_idx = idx
        r = self.session.value_table().rows[idx]
        self.v_req.set(str(r.values.get("必要因果値", 0)))
        self.v_scrap.set(str(r.values.get("廃棄因果値", 0)))
        self._val_form_snapshot = self._snapshot_val_form()

    def _apply_val_edit(self) -> bool:
        if not self.session or self._cur_val_idx is None:
            return False
        try:
            self.session.update_value_row(self._cur_val_idx, int(self.v_req.get()), int(self.v_scrap.get()))
        except Exception as exc:
            messagebox.showerror("修改失败", str(exc), parent=self)
            return False
        keep = f"V:{self._cur_val_idx}"
        self._val_form_snapshot = self._snapshot_val_form()
        self._refresh_value_and_category()
        if self.val_tree.exists(keep):
            self.val_tree.selection_set(keep)
        self._update_dirty_lbl()
        self._notify_data_changed()
        return True

    # ------------------------------------------------------------------ Dirty & Export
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
