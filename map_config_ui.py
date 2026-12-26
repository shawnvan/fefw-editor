"""map_config_ui.py - Interactive Tkinter Map Configuration Editor frame for mod_viewer.py."""
from __future__ import annotations

import mod_ref_ui as guard_ui

import collections
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from typing import Any

import gamedata_bin as gb
from map_canvas import MapCanvasFrame
import map_config as mc
from mod_ui_theme import ModernTabs, ScrollablePanel, ScrolledTreeview, SectionCard, SegmentedBar
from mod_ui_widgets import BaseModEditorFrame, ITEM_FILTER_OPTIONS, ItemPickerDialog


class MapConfigEditorFrame(BaseModEditorFrame):
    """Full 3-pane map configuration editor embedded inside ModViewerApp."""

    def __init__(self, master: tk.Misc, palette: dict[str, str], status_cb, *, on_open_global_ref=None, on_data_changed=None):
        super().__init__(master, palette, status_cb)
        self._on_open_global_ref = on_open_global_ref
        self._on_data_changed = on_data_changed
        self.session: mc.MapConfigSession | None = None
        self._stages: list[mc.StageInfo] = []
        self._stage_map: dict[str, mc.StageInfo] = {}
        self._cur_stage: mc.StageInfo | None = None
        self._unit_rows: dict[str, tuple[str, int, gb.Row]] = {}
        self._dup_unit_iids: set[str] = set()
        self._readonly_dup_unit_info: tuple[str, int, str] | None = None
        self._cur_unit: tuple[str, int, gb.Row] | None = None
        self._cur_person: gb.Row | None = None
        self._chest_rows: dict[str, dict[str, Any]] = {}
        self._cur_chest: dict[str, Any] | None = None
        self._list_subview = tk.StringVar(value="units")
        self._stage_lv_snapshot: tuple[str, str] | None = None
        self._unit_form_snapshot: tuple[Any, ...] | None = None
        self._person_form_snapshot: tuple[Any, ...] | None = None
        self._chest_form_snapshot: tuple[str, str, str] | None = None

        self._build_ui()

    def _reset_stage_detail_views(self) -> None:
        self.stage_lbl.configure(text="未选择关卡")
        self.st_rel_lv.set("0")
        self.st_abs_lv.set("0")
        self.u_title.configure(text="请在中间选择一条单位记录")
        for var in self.u_vars.values():
            var.set("")
        for ivar, lbl, dvar in self.item_vars:
            ivar.set("")
            lbl.configure(text="")
            dvar.set(False)
        self.p_title.configure(text="选中单位后自动关联其 Person.bin 模板")
        self.p_job_var.set("")
        self.p_rel_g.set("")
        self.p_fix_g.set("")
        for var in self.p_stat_vars.values():
            var.set("")
        self.p_drops_var.set("")
        self.p_skills_var.set("")
        self.c_info.configure(text="当前未选中子图宝箱（填写下方坐标可直接新增）")
        self.c_x.set("0")
        self.c_z.set("0")
        self.c_tid.set(mc.CHEST_TIDS[1])
        self._stage_lv_snapshot = None
        self._unit_form_snapshot = None
        self._person_form_snapshot = None
        self._chest_form_snapshot = None
        self._refresh_stage_units(redraw_map=False)
        self._refresh_stage_chests(redraw_map=False)
        self._refresh_map_canvas()
        self._update_list_count_lbl()

    def set_session(self, session: mc.MapConfigSession) -> None:
        prev_state = (
            self.session,
            self._stages,
            self._stage_map,
            self._cur_stage,
            self._cur_unit,
            self._cur_person,
            self._cur_chest,
        )
        try:
            self.session = session
            self._stages = self.session.stages()
            self._stage_map = {s.stage_id: s for s in self._stages}
            self._cur_stage = None
            self._cur_unit = None
            self._readonly_dup_unit_info = None
            self._dup_unit_iids.clear()
            self._cur_person = None
            self._cur_chest = None
            self._refresh_stages()
            self._reset_stage_detail_views()
            self._update_dirty_lbl()
            self._set_status(f"地图编辑器就绪：已索引 {len(self._stages)} 个战斗关卡")
        except Exception:
            (
                self.session,
                self._stages,
                self._stage_map,
                self._cur_stage,
                self._cur_unit,
                self._cur_person,
                self._cur_chest,
            ) = prev_state
            try:
                if self.session is not None:
                    self._refresh_stages()
                else:
                    self.stage_tree.delete(*self.stage_tree.get_children())
                    self._reset_stage_detail_views()
                self._update_dirty_lbl()
            except Exception:
                pass
            raise

    def _snapshot_stage_levels(self) -> tuple[str, str]:
        return (self.st_rel_lv.get(), self.st_abs_lv.get())

    def _snapshot_unit_form(self) -> tuple[Any, ...]:
        return (
            tuple(sorted((k, v.get()) for k, v in self.u_vars.items())),
            tuple((ivar.get(), bool(dvar.get())) for ivar, _lbl, dvar in self.item_vars),
        )

    def _snapshot_person_form(self) -> tuple[Any, ...]:
        return (
            self.p_job_var.get(),
            self.p_rel_g.get(),
            self.p_fix_g.get(),
            tuple(sorted((k, v.get()) for k, v in self.p_stat_vars.items())),
            self.p_drops_var.get(),
            self.p_skills_var.get(),
        )

    def _snapshot_chest_form(self) -> tuple[str, str, str]:
        return (self.c_x.get(), self.c_z.get(), self.c_tid.get())

    def has_unapplied_draft(self) -> bool:
        if not self.session:
            return False
        if self._cur_stage is not None and self._stage_lv_snapshot is not None:
            if self._snapshot_stage_levels() != self._stage_lv_snapshot:
                return True
        if self._cur_unit is not None and self._unit_form_snapshot is not None:
            if self._snapshot_unit_form() != self._unit_form_snapshot:
                return True
        if self._cur_person is not None and self._person_form_snapshot is not None:
            if self._snapshot_person_form() != self._person_form_snapshot:
                return True
        if self._cur_chest is not None and self._cur_chest.get("editable") and self._chest_form_snapshot is not None:
            if self._snapshot_chest_form() != self._chest_form_snapshot:
                return True
        return False

    def has_unsaved_changes(self) -> bool:
        if not self.session:
            return False
        nb, nt = self.session.dirty_summary()
        return bool(nb or nt or self.has_unapplied_draft())

    def load_session(
        self,
        vanilla_root: Path,
        mod_root: Path | None = None,
        *,
        job_session: Any | None = None,
    ) -> None:
        self.set_session(mc.MapConfigSession(vanilla_root, mod_root, job_session=job_session))

    def snapshot_selection(self) -> dict[str, Any]:
        return {
            "stage_id": self._cur_stage.stage_id if self._cur_stage is not None else None,
            "unit_key": (self._cur_unit[0], self._cur_unit[1]) if self._cur_unit is not None else None,
            "chest_key": (
                bool(self._cur_chest.get("editable")),
                self._cur_chest.get("under_index"),
                self._cur_chest.get("x"),
                self._cur_chest.get("z"),
            )
            if self._cur_chest is not None
            else None,
            "list_subview": self._list_subview.get(),
        }

    def restore_selection(self, snap: dict[str, Any] | None) -> None:
        if not snap or not self.session:
            return
        stage_id = snap.get("stage_id")
        if stage_id and self.stage_tree.exists(stage_id):
            self.stage_tree.selection_set(stage_id)
            self.stage_tree.see(stage_id)
            self._on_stage_select()
            unit_key = snap.get("unit_key")
            if unit_key is not None:
                uid = f"U:{unit_key[0]}:{unit_key[1]}"
                if uid in self._unit_rows and self.unit_tree.exists(uid):
                    self.unit_tree.selection_set(uid)
                    self.unit_tree.see(uid)
                    self._on_unit_select(force=True)
            chest_key = snap.get("chest_key")
            if chest_key is not None:
                is_edit, u_idx, cx, cz = chest_key
                for cid, row in self._chest_rows.items():
                    if is_edit and row.get("editable") and row.get("under_index") == u_idx:
                        self.chest_tree.selection_set(cid)
                        self.chest_tree.see(cid)
                        self._on_chest_select()
                        break
                    if (not is_edit) and (not row.get("editable")) and row.get("x") == cx and row.get("z") == cz:
                        self.chest_tree.selection_set(cid)
                        self.chest_tree.see(cid)
                        self._on_chest_select()
                        break
        subview = snap.get("list_subview")
        if subview in ("units", "chests") and self._list_subview.get() != subview:
            self._list_subview.set(subview)
            self._on_list_subview_change()

    def refresh_job_references(self, *, refresh_catalog: bool = True) -> None:
        if self.session is None:
            return
        if refresh_catalog:
            self.session.refresh_job_catalog()
        self._refresh_job_ride_labels()

    def refresh_all_views(self, *, force: bool = False) -> None:
        """Refresh stage list, current stage units, unit form, and dirty label."""
        if self.session is None:
            return
        if not force and self.has_unapplied_draft():
            self._update_dirty_lbl()
            return
        cur_stage_id = self._cur_stage.stage_id if self._cur_stage is not None else None
        cur_unit_key = (self._cur_unit[0], self._cur_unit[1]) if self._cur_unit is not None else None
        self._stages = self.session.stages()
        self._stage_map = {s.stage_id: s for s in self._stages}
        self._refresh_stages()
        if cur_stage_id and cur_stage_id in self._stage_map:
            self._cur_stage = self._stage_map[cur_stage_id]
            if self.stage_tree.exists(cur_stage_id):
                self.stage_tree.selection_set(cur_stage_id)
                self.stage_tree.see(cur_stage_id)
            self._refresh_stage_units(redraw_map=False)
            if cur_unit_key is not None:
                uid = f"U:{cur_unit_key[0]}:{cur_unit_key[1]}"
                if uid in self._unit_rows and self.unit_tree.exists(uid):
                    self.unit_tree.selection_set(uid)
                    self.unit_tree.see(uid)
                    self._on_unit_select(force=True)
        self._update_dirty_lbl()

    def _refresh_job_ride_labels(self, *_args: Any) -> None:
        if self.session is None:
            return
        if hasattr(self, "_p_job_name_lbl"):
            jid = self.p_job_var.get().strip()
            self._p_job_name_lbl.configure(text=self.session.catalog.job_name(jid) if jid else "")
        if hasattr(self, "_u_ride_name_lbl"):
            rid = self.u_vars["ride"].get().strip()
            self._u_ride_name_lbl.configure(text=self.session.catalog.ride_name(rid) if rid else "")

    # ------------------------------------------------------------------ UI build
    def _notify_data_changed(self) -> None:
        if callable(self._on_data_changed):
            self._on_data_changed()

    def _guard_map_switch_draft(self, action_label: str) -> bool:
        if not self.has_unapplied_draft():
            return True
        ans = messagebox.askyesnocancel(
            "存在未应用的表单修改",
            f"当前地图/单位表单有尚未应用的修改。\n"
            f"在「{action_label}」前是否先应用这些修改？\n\n"
            "• 是：先应用当前修改再继续\n"
            "• 否：放弃当前草稿并继续\n"
            "• 取消：留在当前条目",
            parent=self,
        )
        if ans is None:
            return False
        if ans is True:
            if (
                self._cur_stage is not None
                and self._stage_lv_snapshot is not None
                and self._snapshot_stage_levels() != self._stage_lv_snapshot
            ):
                if not self._apply_stage_levels():
                    return False
            if (
                self._cur_unit is not None
                and self._unit_form_snapshot is not None
                and self._snapshot_unit_form() != self._unit_form_snapshot
            ):
                if not self._apply_unit_edit():
                    return False
            if (
                self._cur_person is not None
                and self._person_form_snapshot is not None
                and self._snapshot_person_form() != self._person_form_snapshot
            ):
                if not self._apply_person_edit():
                    return False
            if (
                self._cur_chest is not None
                and self._cur_chest.get("editable")
                and self._chest_form_snapshot is not None
                and self._snapshot_chest_form() != self._chest_form_snapshot
            ):
                if not self._update_chest():
                    return False
        return True

    def find_stage_by_dispos(self, dispos_name: str) -> mc.StageInfo | None:
        if not dispos_name:
            return None
        return next((s for s in self._stages if s.dispos_name == dispos_name), None)

    def select_stage_unit(self, dispos_name: str, group_name: str = "", row_idx: int | None = None) -> bool:
        if not self.session:
            return False
        st = self.find_stage_by_dispos(dispos_name)
        if st is None:
            return False
        same_stage = self._cur_stage is not None and self._cur_stage.stage_id == st.stage_id
        same_unit = (
            same_stage
            and group_name
            and row_idx is not None
            and self._cur_unit is not None
            and self._cur_unit[0] == group_name
            and self._cur_unit[1] == row_idx
        )
        if same_unit:
            if self.stage_search.get() and not self.stage_tree.exists(st.stage_id):
                self.stage_search.set("")
                self._refresh_stages()
            if self.stage_tree.exists(st.stage_id):
                self.stage_tree.selection_set(st.stage_id)
                self.stage_tree.focus(st.stage_id)
                self.stage_tree.see(st.stage_id)
            uid = f"U:{group_name}:{row_idx}"
            if self.only_enemies.get() and not self.unit_tree.exists(uid):
                self.only_enemies.set(False)
                self._refresh_stage_units(redraw_map=True)
            self._list_subview.set("units")
            self._on_list_subview_change()
            self.nb.select(0)
            if uid in self._unit_rows and self.unit_tree.exists(uid):
                self.unit_tree.selection_set(uid)
                self.unit_tree.focus(uid)
                self.unit_tree.see(uid)
                return True
            return False
        if not self._guard_map_switch_draft(f"跳转至关卡 {st.stage_id}"):
            return False
        if self.stage_search.get():
            self.stage_search.set("")
            self._refresh_stages()
        if self.only_enemies.get():
            self.only_enemies.set(False)
        if not same_stage:
            if self.stage_tree.exists(st.stage_id):
                self.stage_tree.selection_set(st.stage_id)
                self.stage_tree.focus(st.stage_id)
                self.stage_tree.see(st.stage_id)
            self._on_stage_select()
        else:
            self._refresh_stage_units(redraw_map=False)
        self._list_subview.set("units")
        self._on_list_subview_change()
        if group_name and row_idx is not None:
            uid = f"U:{group_name}:{row_idx}"
            if uid in self._unit_rows and self.unit_tree.exists(uid):
                self.unit_tree.selection_set(uid)
                self.unit_tree.focus(uid)
                self.unit_tree.see(uid)
                self._on_unit_select()
                self.nb.select(0)
                return True
            return False
        return True

    def _on_click_global_ref(self) -> None:
        if self._on_open_global_ref is None:
            return
        if self._cur_unit is None:
            messagebox.showinfo("提示", "请先在关卡中选择一个配置单位，再查询其角色 (PID_) 全局引用。", parent=self)
            return
        pid = str(self._cur_unit[2].values.get("個人", "") or "").strip()
        if not pid:
            messagebox.showinfo("提示", "当前选中的配置单位未绑定角色 (PID_)。", parent=self)
            return
        self._on_open_global_ref(pid)

    def _build_ui(self) -> None:
        paned = ttk.PanedWindow(self, orient="horizontal")
        paned.pack(fill="both", expand=True)

        # ---- Pane 1: stages
        left = ttk.Frame(paned, style="Section.TFrame", padding=10)
        paned.add(left, weight=2)
        ttk.Label(left, text="关卡列表", style="SectionTitle.TLabel").pack(anchor="w")
        self.stage_search = tk.StringVar()
        self.stage_search.trace_add("write", lambda *_a: self._refresh_stages())
        ttk.Entry(left, textvariable=self.stage_search).pack(fill="x", pady=(6, 8))

        st_wrap = ScrolledTreeview(left, columns=("title", "terr"), show="tree headings", selectmode="browse")
        st_wrap.pack(fill="both", expand=True)
        self.stage_tree = st_wrap.tree
        self.stage_tree.heading("#0", text="关卡ID", anchor="w")
        self.stage_tree.heading("title", text="战斗名称", anchor="w")
        self.stage_tree.heading("terr", text="地形", anchor="w")
        self.stage_tree.column("#0", width=90, minwidth=70, stretch=False)
        self.stage_tree.column("title", width=145, minwidth=95)
        self.stage_tree.column("terr", width=65, minwidth=50, stretch=False)
        self.stage_tree.bind("<<TreeviewSelect>>", self._on_stage_select)

        # ---- Pane 2: tactical map + units / chests switcher on selected stage
        mid = ttk.Frame(paned, style="Section.TFrame", padding=10)
        paned.add(mid, weight=4)

        stage_bar = ttk.Frame(mid, style="Card.TFrame")
        stage_bar.pack(fill="x")
        self.stage_lbl = ttk.Label(stage_bar, text="请选择左侧关卡", style="SectionTitle.TLabel")
        self.stage_lbl.pack(side="left")
        self.only_enemies = tk.BooleanVar(value=True)
        if self._on_open_global_ref is not None:
            ttk.Button(stage_bar, text="查全局引用", style="Small.TButton", command=self._on_click_global_ref).pack(
                side="right", padx=(8, 0)
            )
        ttk.Checkbutton(
            stage_bar, text="仅显示敌方", variable=self.only_enemies,
            command=self._refresh_stage_units,
        ).pack(side="right")

        lv_bar = ttk.Frame(mid, style="Card.TFrame")
        lv_bar.pack(fill="x", pady=(6, 8))
        ttk.Label(lv_bar, text="关卡相对等级:", style="Muted.TLabel").pack(side="left")
        self.st_rel_lv = tk.StringVar(value="0")
        ttk.Entry(lv_bar, textvariable=self.st_rel_lv, width=6).pack(side="left", padx=(4, 10))
        ttk.Label(lv_bar, text="绝对等级:", style="Muted.TLabel").pack(side="left")
        self.st_abs_lv = tk.StringVar(value="0")
        ttk.Entry(lv_bar, textvariable=self.st_abs_lv, width=6).pack(side="left", padx=(4, 8))
        ttk.Button(lv_bar, text="应用关卡等级", style="Small.TButton", command=self._apply_stage_levels).pack(side="left")

        mid_paned = ttk.PanedWindow(mid, orient="vertical")
        mid_paned.pack(fill="both", expand=True)

        self.map_canvas = MapCanvasFrame(
            mid_paned,
            palette=self.p,
            on_select_unit=self._on_map_select_unit,
            on_select_chest=self._on_map_select_chest,
            on_tile_action=self._on_map_tile_action,
        )
        mid_paned.add(self.map_canvas, weight=3)

        list_panel = ttk.Frame(mid_paned, style="Card.TFrame", padding=(0, 8, 0, 0))
        mid_paned.add(list_panel, weight=2)

        list_bar = ttk.Frame(list_panel, style="Card.TFrame")
        list_bar.pack(fill="x", pady=(0, 6))
        SegmentedBar(
            list_bar,
            self._list_subview,
            [("units", "配置单位列表"), ("chests", "地图宝箱列表")],
            command=self._on_list_subview_change,
        ).pack(side="left")
        self._list_count_lbl = ttk.Label(list_bar, text="", style="Muted.TLabel")
        self._list_count_lbl.pack(side="right")

        self._list_stack = ttk.Frame(list_panel, style="Card.TFrame")
        self._list_stack.pack(fill="both", expand=True)

        self._u_wrap = ScrolledTreeview(
            self._list_stack, columns=("lv", "pos", "items"), show="tree headings", selectmode="browse"
        )
        self.unit_tree = self._u_wrap.tree
        self.unit_tree.heading("#0", text="分组 / 单位", anchor="w")
        self.unit_tree.heading("lv", text="LV", anchor="w")
        self.unit_tree.heading("pos", text="坐标", anchor="w")
        self.unit_tree.heading("items", text="携带道具与掉落", anchor="w")
        self.unit_tree.column("#0", width=185, minwidth=120)
        self.unit_tree.column("lv", width=48, minwidth=40, stretch=False)
        self.unit_tree.column("pos", width=76, minwidth=60, stretch=False)
        self.unit_tree.column("items", width=220, minwidth=120)
        self.unit_tree.tag_configure("drop", foreground=self.p["added"])
        self.unit_tree.bind("<<TreeviewSelect>>", self._on_unit_select)
        self._u_wrap.pack(fill="both", expand=True)

        self._c_wrap = ScrolledTreeview(
            self._list_stack, columns=("pos", "tid"), show="tree headings", selectmode="browse"
        )
        self.chest_tree = self._c_wrap.tree
        self.chest_tree.heading("#0", text="来源", anchor="w")
        self.chest_tree.heading("pos", text="坐标 (X, Z)", anchor="w")
        self.chest_tree.heading("tid", text="朝向 / 类型", anchor="w")
        self.chest_tree.column("#0", width=120, minwidth=90, stretch=False)
        self.chest_tree.column("pos", width=110, minwidth=85, stretch=False)
        self.chest_tree.column("tid", width=180, minwidth=120)
        self.chest_tree.bind("<<TreeviewSelect>>", self._on_chest_select)

        # ---- Pane 3: editors + batch + export
        right = ttk.Frame(paned, style="Section.TFrame", padding=10)
        paned.add(right, weight=4)
        self._map_paned = paned
        self._map_sash_set = False
        paned.bind("<Configure>", self._init_map_sash, add="+")

        self.nb = ModernTabs(right)
        self.nb.pack(fill="both", expand=True)

        self._build_unit_and_person_tab()
        self._build_batch_tab()
        self._build_chest_tab()

        # Bottom export bar
        self._build_export_bar(
            right,
            style="Card.TFrame",
            padding=(4, 10, 4, 0),
            pack_pady=0,
            include_save=False,
            project_btn_style="Small.TButton",
        )

    def _init_map_sash(self, event: tk.Event) -> None:
        if not self._map_sash_set and event.width > 800:
            self._map_sash_set = True
            try:
                w = event.width
                self._map_paned.sashpos(0, max(220, int(w * 0.21)))
                self._map_paned.sashpos(1, max(540, int(w * 0.56)))
            except tk.TclError:
                pass

    def _on_list_subview_change(self) -> None:
        if self._list_subview.get() == "chests":
            self._u_wrap.pack_forget()
            self._c_wrap.pack(fill="both", expand=True)
        else:
            self._c_wrap.pack_forget()
            self._u_wrap.pack(fill="both", expand=True)
        self._update_list_count_lbl()

    def _update_list_count_lbl(self) -> None:
        u_cnt = len(self._unit_rows)
        c_cnt = len(self._chest_rows)
        self._list_count_lbl.configure(text=f"单位 {u_cnt} · 宝箱 {c_cnt}")

    def _build_unit_and_person_tab(self) -> None:
        tab = ttk.Frame(self.nb, style="TFrame")
        self.nb.add(tab, text="单位与模板 (Dispos & Person)")

        scroll = ScrollablePanel(tab, style="TFrame", padding=8, palette=self.p)
        scroll.pack(fill="both", expand=True)
        body = scroll.body

        # Card 1: Dispos Unit
        c_unit = SectionCard(body, "单位配置 (Dispos)", subtitle="位置 / 等级 / 携带道具与掉落")
        c_unit.pack(fill="x", pady=(0, 10))
        u_in = c_unit.content

        self.u_title = ttk.Label(u_in, text="请在中间选择一条单位记录", style="CardBold.TLabel")
        self.u_title.pack(anchor="w", pady=(0, 8))

        grid = ttk.Frame(u_in, style="Card.TFrame")
        grid.pack(fill="x")
        self.u_vars = {
            "lv": tk.StringVar(), "army": tk.StringVar(), "diff": tk.StringVar(),
            "x": tk.StringVar(), "z": tk.StringVar(),
            "ax": tk.StringVar(), "az": tk.StringVar(),
            "legion": tk.StringVar(), "ride": tk.StringVar(),
        }
        specs = [
            ("显式等级:", "lv", 0, 0),
            ("阵营(0/1/3):", "army", 0, 2),
            ("难度掩码:", "diff", 1, 0),
            ("配置 X:", "x", 1, 2),
            ("配置 Z:", "z", 2, 0),
            ("出现 X:", "ax", 2, 2),
            ("出现 Z:", "az", 3, 0),
            ("军团兵:", "legion", 3, 2),
            ("坐骑:", "ride", 4, 0),
        ]
        for lbl, key, r, c in specs:
            ttk.Label(grid, text=lbl, style="Muted.TLabel").grid(row=r, column=c, sticky="w", padx=(0, 4), pady=4)
            w = 12 if key in ("legion", "ride") else 7
            ttk.Entry(grid, textvariable=self.u_vars[key], width=w).grid(row=r, column=c + 1, sticky="we", padx=(0, 10), pady=4)
        self._u_ride_name_lbl = ttk.Label(grid, text="", style="Muted.TLabel")
        self._u_ride_name_lbl.grid(row=4, column=2, columnspan=2, sticky="w", padx=(4, 0), pady=4)
        self.u_vars["ride"].trace_add("write", self._refresh_job_ride_labels)
        for col_i in (1, 3):
            grid.columnconfigure(col_i, weight=1)

        ttk.Separator(u_in, orient="horizontal").pack(fill="x", pady=8)
        ttk.Label(u_in, text="携带道具与掉落控制（アイテム１~５ / 落下１~５）", style="CardBold.TLabel").pack(anchor="w", pady=(0, 6))

        self.item_vars: list[tuple[tk.StringVar, ttk.Label, tk.BooleanVar]] = []
        for idx in range(5):
            row_f = ttk.Frame(u_in, style="Card.TFrame")
            row_f.pack(fill="x", pady=3)
            ttk.Label(row_f, text=f"槽{idx + 1}:", style="Muted.TLabel", width=4).pack(side="left")
            ivar = tk.StringVar()
            ent = ttk.Entry(row_f, textvariable=ivar, width=10)
            ent.pack(side="left", fill="x", expand=True, padx=(0, 4))
            lbl = ttk.Label(row_f, text="", style="Muted.TLabel", width=9)
            lbl.pack(side="left", padx=(0, 4))
            ttk.Button(row_f, text="选", width=3, style="Small.TButton", command=lambda i=idx: self._pick_unit_item(i)).pack(side="left", padx=(0, 4))
            dvar = tk.BooleanVar(value=False)
            ttk.Checkbutton(row_f, text="掉落", variable=dvar).pack(side="left")
            self.item_vars.append((ivar, lbl, dvar))

        ttk.Button(u_in, text="应用单位修改", style="Accent.TButton", command=self._apply_unit_edit).pack(anchor="w", pady=(10, 0))

        # Card 2: Linked Person Template
        c_per = SectionCard(body, "敌人强度模板 (Person.bin)", subtitle="自动关联选中单位模板")
        c_per.pack(fill="x", pady=(0, 10))
        p_in = c_per.content

        self.p_title = ttk.Label(p_in, text="选中单位后自动关联其 Person.bin 模板", style="CardBold.TLabel")
        self.p_title.pack(anchor="w", pady=(0, 8))

        top = ttk.Frame(p_in, style="Card.TFrame")
        top.pack(fill="x", pady=(0, 8))
        ttk.Label(top, text="兵种:", style="Muted.TLabel").grid(row=0, column=0, sticky="w", pady=3)
        self.p_job_var = tk.StringVar()
        self.p_job_var.trace_add("write", self._refresh_job_ride_labels)
        ttk.Entry(top, textvariable=self.p_job_var, width=16).grid(row=0, column=1, columnspan=2, sticky="we", padx=(4, 6), pady=3)
        self._p_job_name_lbl = ttk.Label(top, text="", style="Muted.TLabel")
        self._p_job_name_lbl.grid(row=0, column=3, sticky="w", pady=3)
        ttk.Label(top, text="相对成长:", style="Muted.TLabel").grid(row=1, column=0, sticky="w", pady=3)
        self.p_rel_g = tk.StringVar()
        ttk.Entry(top, textvariable=self.p_rel_g, width=6).grid(row=1, column=1, sticky="we", padx=(4, 10), pady=3)
        ttk.Label(top, text="固定成长:", style="Muted.TLabel").grid(row=1, column=2, sticky="w", pady=3)
        self.p_fix_g = tk.StringVar()
        ttk.Entry(top, textvariable=self.p_fix_g, width=6).grid(row=1, column=3, sticky="we", padx=(4, 0), pady=3)
        top.columnconfigure(1, weight=1)
        top.columnconfigure(3, weight=1)

        mat = ttk.Frame(p_in, style="Card.TFrame")
        mat.pack(fill="x", pady=4)
        ttk.Label(mat, text="属性", style="Muted.TLabel", width=4).grid(row=0, column=0, sticky="w")
        for c, (_, g_lbl) in enumerate(mc.DIFF_GROUPS, start=1):
            ttk.Label(mat, text=g_lbl, style="Muted.TLabel").grid(row=0, column=c, padx=1, pady=3)

        self.p_stat_vars: dict[tuple[str, str], tk.StringVar] = {}
        for r, (sk, s_lbl) in enumerate(mc.STAT_FIELDS, start=1):
            ttk.Label(mat, text=s_lbl, style="Card.TLabel").grid(row=r, column=0, sticky="w", pady=3)
            for c, (suf, _) in enumerate(mc.DIFF_GROUPS, start=1):
                v = tk.StringVar()
                self.p_stat_vars[(sk, suf)] = v
                ttk.Entry(mat, textvariable=v, width=3).grid(row=r, column=c, sticky="we", padx=1, pady=3)
        for col_i in range(1, len(mc.DIFF_GROUPS) + 1):
            mat.columnconfigure(col_i, weight=1)

        extra = ttk.Frame(p_in, style="Card.TFrame")
        extra.pack(fill="x", pady=(8, 0))
        ttk.Label(extra, text="模板掉落 (逗号分隔 IID_*):", style="Muted.TLabel").pack(anchor="w")
        self.p_drops_var = tk.StringVar()
        ttk.Entry(extra, textvariable=self.p_drops_var).pack(fill="x", pady=(3, 8))
        ttk.Label(extra, text="强制特技 (逗号分隔 SID_*):", style="Muted.TLabel").pack(anchor="w")
        self.p_skills_var = tk.StringVar()
        ttk.Entry(extra, textvariable=self.p_skills_var).pack(fill="x", pady=(3, 8))

        ttk.Button(p_in, text="应用角色模板修改", style="Accent.TButton", command=self._apply_person_edit).pack(anchor="w", pady=(4, 0))

    def _build_chest_tab(self) -> None:
        tab = ttk.Frame(self.nb, style="TFrame")
        self.nb.add(tab, text="地图宝箱 (Terrains)")
        scroll = ScrollablePanel(tab, style="TFrame", padding=8, palette=self.p)
        scroll.pack(fill="both", expand=True)
        card = SectionCard(scroll.body, "地图宝箱配置", subtitle="支持在子图新增/移动/删除宝箱")
        card.pack(fill="x")
        c_in = card.content

        ttk.Label(
            c_in,
            text="说明：可修改当前关卡子图 (submap) 的宝箱坐标与朝向；基础地图固有宝箱仅只读展示。\n"
                 "（注：宝箱内发放的物品存储在关卡脚本 Script/bmap/*.bin.zst 中，不在 Terrains/*.txt 内）",
            style="Muted.TLabel", justify="left", wraplength=340,
        ).pack(anchor="w", pady=(0, 10))

        self.c_info = ttk.Label(c_in, text="当前未选中子图宝箱（填写下方坐标可直接新增）", style="CardBold.TLabel", wraplength=340, justify="left")
        self.c_info.pack(anchor="w", pady=(0, 8))

        form = ttk.Frame(c_in, style="Card.TFrame")
        form.pack(fill="x")
        ttk.Label(form, text="X:", style="Muted.TLabel").grid(row=0, column=0, sticky="w", pady=4)
        self.c_x = tk.StringVar(value="0")
        ttk.Entry(form, textvariable=self.c_x, width=8).grid(row=0, column=1, sticky="we", padx=(4, 12), pady=4)
        ttk.Label(form, text="Z:", style="Muted.TLabel").grid(row=0, column=2, sticky="w", pady=4)
        self.c_z = tk.StringVar(value="0")
        ttk.Entry(form, textvariable=self.c_z, width=8).grid(row=0, column=3, sticky="we", padx=(4, 0), pady=4)
        ttk.Label(form, text="朝向类型:", style="Muted.TLabel").grid(row=1, column=0, sticky="w", pady=4)
        self.c_tid = tk.StringVar(value="TID_宝箱_下")
        ttk.Combobox(form, textvariable=self.c_tid, state="readonly", width=16, values=mc.CHEST_TIDS).grid(
            row=1, column=1, columnspan=3, sticky="we", padx=(4, 0), pady=4
        )
        form.columnconfigure(1, weight=1)
        form.columnconfigure(3, weight=1)

        btns = ttk.Frame(c_in, style="Card.TFrame")
        btns.pack(fill="x", pady=(14, 0))
        ttk.Button(btns, text="新增宝箱", style="Accent.TButton", command=self._add_chest).pack(side="left")
        ttk.Button(btns, text="更新选中", style="Small.TButton", command=self._update_chest).pack(side="left", padx=(6, 0))
        ttk.Button(btns, text="删除选中", style="Small.TButton", command=self._delete_chest).pack(side="left", padx=(6, 0))

    def _build_batch_tab(self) -> None:
        tab = ttk.Frame(self.nb, style="TFrame")
        self.nb.add(tab, text="批量调强与预设")
        scroll = ScrollablePanel(tab, style="TFrame", padding=8, palette=self.p)
        scroll.pack(fill="both", expand=True)
        card = SectionCard(scroll.body, "批量调强与掉落预设", subtitle="支持当前关卡或全部 138 个关卡")
        card.pack(fill="x")
        b_in = card.content

        self.b_scope = tk.StringVar(value="current")
        sc_f = ttk.Frame(b_in, style="Card.TFrame")
        sc_f.pack(fill="x", pady=(0, 8))
        ttk.Label(sc_f, text="作用范围:", style="CardBold.TLabel").pack(side="left")
        ttk.Radiobutton(sc_f, text="仅当前关卡", value="current", variable=self.b_scope).pack(side="left", padx=10)
        ttk.Radiobutton(sc_f, text="全部 138 个关卡", value="all", variable=self.b_scope).pack(side="left")

        g = ttk.Frame(b_in, style="Card.TFrame")
        g.pack(fill="x", pady=4)
        self.b_lv = tk.StringVar(value="0")
        self.b_add = tk.StringVar(value="0")
        self.b_scale = tk.StringVar(value="1.0")
        ttk.Label(g, text="关卡与敌兵等级偏移 (+/-):", style="Muted.TLabel").grid(row=0, column=0, sticky="w", pady=5)
        ttk.Entry(g, textvariable=self.b_lv, width=10).grid(row=0, column=1, sticky="w", padx=8, pady=5)
        ttk.Label(g, text="敌将模板基础全属性加值 (+/-):", style="Muted.TLabel").grid(row=1, column=0, sticky="w", pady=5)
        ttk.Entry(g, textvariable=self.b_add, width=10).grid(row=1, column=1, sticky="w", padx=8, pady=5)
        ttk.Label(g, text="非零模板属性倍率 (如 1.25):", style="Muted.TLabel").grid(row=2, column=0, sticky="w", pady=5)
        ttk.Entry(g, textvariable=self.b_scale, width=10).grid(row=2, column=1, sticky="w", padx=8, pady=5)

        self.b_drop_mode = tk.StringVar(value="none")
        dm_f = ttk.Frame(b_in, style="Card.TFrame")
        dm_f.pack(fill="x", pady=8)
        ttk.Label(dm_f, text="已有掉落:", style="Muted.TLabel").pack(side="left")
        for val, lbl in (("none", "不变"), ("first", "首格"), ("all", "全部")):
            ttk.Radiobutton(dm_f, text=lbl, value=val, variable=self.b_drop_mode).pack(side="left", padx=6)

        ad_f = ttk.Frame(b_in, style="Card.TFrame")
        ad_f.pack(fill="x", pady=6)
        ttk.Label(ad_f, text="追加掉落:", style="Muted.TLabel").pack(side="left")
        self.b_add_drop = tk.StringVar()
        ttk.Entry(ad_f, textvariable=self.b_add_drop, width=14).pack(side="left", fill="x", expand=True, padx=6)
        ttk.Button(ad_f, text="选…", width=4, style="Small.TButton", command=self._pick_batch_drop).pack(side="left")

        ttk.Button(b_in, text="执行批量预设", style="Accent.TButton", command=self._run_batch).pack(anchor="w", pady=(14, 0))

    # ------------------------------------------------------------------ refresh & actions
    def _refresh_stages(self) -> None:
        self.stage_tree.delete(*self.stage_tree.get_children())
        q = self.stage_search.get().strip().lower()
        for st in self._stages:
            if q and q not in f"{st.stage_id} {st.title} {st.dispos_name} {st.terrain_name}".lower():
                continue
            self.stage_tree.insert("", "end", iid=st.stage_id, text=st.stage_id, values=(st.title, st.terrain_name))

    def _refresh_map_canvas(self) -> None:
        sel_unit = (self._cur_unit[0], self._cur_unit[1]) if self._cur_unit else None
        self.map_canvas.set_data(
            self.session,
            self._cur_stage,
            only_enemies=self.only_enemies.get(),
            selected_unit=sel_unit,
            selected_chest=self._cur_chest,
        )

    def _on_stage_select(self, _e=None) -> None:
        sel = self.stage_tree.selection()
        if not sel or not self.session:
            return
        st = self._stage_map.get(sel[0])
        if st is None or (self._cur_stage is not None and st.stage_id == self._cur_stage.stage_id):
            return
        self._cur_stage = st
        self._cur_unit = None
        self._readonly_dup_unit_info = None
        self._cur_person = None
        self._cur_chest = None
        self.stage_lbl.configure(text=f"{st.stage_id} · {st.title} ({st.dispos_name} / {st.terrain_name})")
        self.st_rel_lv.set(str(st.rel_level))
        self.st_abs_lv.set(str(st.abs_level))
        self._stage_lv_snapshot = self._snapshot_stage_levels()
        self._unit_form_snapshot = None
        self._person_form_snapshot = None
        self._chest_form_snapshot = None
        self._refresh_stage_units(redraw_map=False)
        self._refresh_stage_chests(redraw_map=False)
        self._refresh_map_canvas()

    def _refresh_stage_units(self, *, redraw_map: bool = True) -> None:
        self.unit_tree.delete(*self.unit_tree.get_children())
        self._unit_rows.clear()
        self._dup_unit_iids.clear()
        st = self._cur_stage
        if not st or not self.session:
            if redraw_map:
                self._refresh_map_canvas()
            return
        only_en = self.only_enemies.get()
        cur_uid = f"U:{self._cur_unit[0]}:{self._cur_unit[1]}" if self._cur_unit else None
        groups = self.session.dispos_groups(st)
        name_counts = collections.Counter(g.name for g in groups)
        for g_idx, grp in enumerate(groups):
            is_dup_g = name_counts[grp.name] > 1
            gid = f"G:{grp.name}#{g_idx}" if is_dup_g else f"G:{grp.name}"
            g_text = f"{grp.name} [#{g_idx} · 同名只读]" if is_dup_g else grp.name
            inserted_grp = False
            for r_idx, row in enumerate(grp.rows):
                army = row.values.get("軍", 0)
                if only_en and army != 1:
                    continue
                if not inserted_grp:
                    self.unit_tree.insert("", "end", iid=gid, text=g_text, open=True)
                    inserted_grp = True
                pid = row.values.get("個人", "")
                pname = self.session.catalog.person_name(pid) if pid else "(空位)"
                lv = row.values.get("レベル", 0)
                pos = f"({row.values.get('配置X', 0)}, {row.values.get('配置Z', 0)})"
                items_txt = []
                has_drop = False
                for ik, dk in mc.ITEM_SLOTS:
                    it = row.values.get(ik, "")
                    if it:
                        dr = bool(row.values.get(dk, 0))
                        has_drop = has_drop or dr
                        iname = self.session.catalog.item_name(it)
                        items_txt.append(f"{iname}{'[掉]' if dr else ''}")
                uid = f"U:{grp.name}#{g_idx}:{r_idx}" if is_dup_g else f"U:{grp.name}:{r_idx}"
                if is_dup_g:
                    self._dup_unit_iids.add(uid)
                self._unit_rows[uid] = (grp.name, r_idx, row)
                self.unit_tree.insert(
                    gid, "end", iid=uid,
                    text=f"{pname} ({mc.ARMY_LABELS.get(army, army)})",
                    values=(lv, pos, " / ".join(items_txt)),
                    tags=("drop",) if has_drop else (),
                )
        if cur_uid and cur_uid in self._unit_rows:
            self.unit_tree.selection_set(cur_uid)
            self.unit_tree.see(cur_uid)
        if redraw_map:
            self._refresh_map_canvas()
        self._update_list_count_lbl()

    def _refresh_stage_chests(self, *, redraw_map: bool = True) -> None:
        self.chest_tree.delete(*self.chest_tree.get_children())
        self._chest_rows.clear()
        st = self._cur_stage
        if not st or not self.session:
            if redraw_map:
                self._refresh_map_canvas()
            return
        sub_c, base_c = self.session.stage_chests(st)
        for i, c in enumerate(sub_c):
            cid = f"SC:{i}"
            self._chest_rows[cid] = {"editable": True, **c}
            self.chest_tree.insert("", "end", iid=cid, text="子图可编辑", values=(f"({c['x']}, {c['z']})", c["tid"]))
        for i, c in enumerate(base_c):
            cid = f"BC:{i}"
            self._chest_rows[cid] = {"editable": False, **c}
            self.chest_tree.insert("", "end", iid=cid, text="基础地图", values=(f"({c['x']}, {c['z']})", c["tid"]))
        if redraw_map:
            self._refresh_map_canvas()
        self._update_list_count_lbl()

    def _show_readonly_dup_unit(self, gname: str, r_idx: int, row: gb.Row, uid: str) -> None:
        self._cur_unit = None
        self._cur_person = None
        self._unit_form_snapshot = None
        self._person_form_snapshot = None
        self._readonly_dup_unit_info = (gname, r_idx, uid)
        pid = row.values.get("個人", "")
        pname = self.session.catalog.person_name(pid) if (self.session and pid) else "(空位)"
        self.u_title.configure(
            text=f"[同名分组只读] {uid} · {pname} ({pid}) — 仅可浏览，请用全局批量替换处理"
        )
        self.u_vars["lv"].set(str(row.values.get("レベル", 0)))
        self.u_vars["army"].set(str(row.values.get("軍", 0)))
        self.u_vars["diff"].set(str(row.values.get("ノーマル", 0)))
        self.u_vars["x"].set(str(row.values.get("配置X", 0)))
        self.u_vars["z"].set(str(row.values.get("配置Z", 0)))
        self.u_vars["ax"].set(str(row.values.get("出現X", 0)))
        self.u_vars["az"].set(str(row.values.get("出現Z", 0)))
        self.u_vars["legion"].set(str(row.values.get("軍団兵", "")))
        self.u_vars["ride"].set(str(row.values.get("乗り物", "")))
        self._refresh_job_ride_labels()
        for (ik, dk), (ivar, lbl, dvar) in zip(mc.ITEM_SLOTS, self.item_vars):
            it = row.values.get(ik, "")
            ivar.set(it)
            lbl.configure(text=self.session.catalog.item_name(it) if (self.session and it) else "")
            dvar.set(bool(row.values.get(dk, 0)))
        self.p_title.configure(text="同名分组单位为只读浏览状态，禁止直接编辑关联角色")
        self._set_status(f"同名分组只读浏览：{uid}（请使用全局引用批量替换精确定位处理）")
        self._refresh_map_canvas()

    def _on_unit_select(self, _e=None, *, force: bool = False) -> None:
        sel = self.unit_tree.selection()
        if not sel or sel[0] not in self._unit_rows or not self.session or not self._cur_stage:
            return
        sel_uid = sel[0]
        gname, r_idx, row = self._unit_rows[sel_uid]
        if sel_uid in self._dup_unit_iids:
            self._show_readonly_dup_unit(gname, r_idx, row, sel_uid)
            return
        self._readonly_dup_unit_info = None
        if not force and self._cur_unit is not None and self._cur_unit[0] == gname and self._cur_unit[1] == r_idx:
            return
        self._cur_unit = (gname, r_idx, row)
        pid = row.values.get("個人", "")
        pname = self.session.catalog.person_name(pid) if pid else "(空位)"
        self.u_title.configure(text=f"{gname}[{r_idx}] · {pname} ({pid})")
        self.u_vars["lv"].set(str(row.values.get("レベル", 0)))
        self.u_vars["army"].set(str(row.values.get("軍", 0)))
        self.u_vars["diff"].set(str(row.values.get("ノーマル", 0)))
        self.u_vars["x"].set(str(row.values.get("配置X", 0)))
        self.u_vars["z"].set(str(row.values.get("配置Z", 0)))
        self.u_vars["ax"].set(str(row.values.get("出現X", 0)))
        self.u_vars["az"].set(str(row.values.get("出現Z", 0)))
        self.u_vars["legion"].set(str(row.values.get("軍団兵", "")))
        self.u_vars["ride"].set(str(row.values.get("乗り物", "")))
        self._refresh_job_ride_labels()

        for (ik, dk), (ivar, lbl, dvar) in zip(mc.ITEM_SLOTS, self.item_vars):
            it = row.values.get(ik, "")
            ivar.set(it)
            lbl.configure(text=self.session.catalog.item_name(it) if it else "")
            dvar.set(bool(row.values.get(dk, 0)))

        # Populate linked Person.bin template
        prow = self.session.person_row(pid)
        guard_ui.show_shared(self, pid)
        self._cur_person = prow
        self._unit_form_snapshot = self._snapshot_unit_form()
        if prow is None:
            self._person_form_snapshot = None
            self.p_title.configure(text=f"{pid or '(无 PID)'}：在 Person.bin 中未找到对应条目")
            return
        self.p_title.configure(text=f"{pid} · {pname}")
        self.p_job_var.set(prow.values.get("兵種", ""))
        self._refresh_job_ride_labels()
        self.p_rel_g.set(str(prow.values.get("相対成長", 0)))
        self.p_fix_g.set(str(prow.values.get("固定成長", 0)))
        for sk, _ in mc.STAT_FIELDS:
            for suf, _ in mc.DIFF_GROUPS:
                self.p_stat_vars[(sk, suf)].set(str(prow.values.get(sk + suf, 0)))
        self.p_drops_var.set(", ".join(prow.values.get("落下アイテム", [])))
        self.p_skills_var.set(", ".join(prow.values.get("強制スキル", [])))
        self._person_form_snapshot = self._snapshot_person_form()
        self._refresh_map_canvas()

    def _on_chest_select(self, _e=None) -> None:
        sel = self.chest_tree.selection()
        if not sel or sel[0] not in self._chest_rows or not self.session or not self._cur_stage:
            return
        c = self._chest_rows[sel[0]]
        self._cur_chest = c
        self.c_x.set(str(c["x"]))
        self.c_z.set(str(c["z"]))
        if c["tid"] in mc.CHEST_TIDS:
            self.c_tid.set(c["tid"])
        kind_txt = "子图宝箱（可编辑/删除）" if c["editable"] else "基础地图固有宝箱（只读）"
        self.c_info.configure(text=f"{kind_txt} · ({c['x']}, {c['z']}) {c['tid']}")
        self._chest_form_snapshot = self._snapshot_chest_form() if c.get("editable") else None
        self._refresh_map_canvas()

    def _on_map_select_unit(self, gname: str, r_idx: int) -> None:
        uid = f"U:{gname}:{r_idx}"
        if uid not in self._unit_rows:
            return
        self._list_subview.set("units")
        self._on_list_subview_change()
        self.unit_tree.selection_set(uid)
        self.unit_tree.see(uid)
        self._on_unit_select()
        self.nb.select(0)

    def _on_map_select_chest(self, chest: dict[str, Any]) -> None:
        is_sub = chest.get("source") == "submap"
        target_cid: str | None = None
        for cid, row in self._chest_rows.items():
            if is_sub and row.get("editable") and row.get("under_index") == chest.get("under_index"):
                target_cid = cid
                break
            if not is_sub and not row.get("editable") and row.get("x") == chest.get("x") and row.get("z") == chest.get("z"):
                target_cid = cid
                break
        if target_cid is not None:
            self._list_subview.set("chests")
            self._on_list_subview_change()
            self.chest_tree.selection_set(target_cid)
            self.chest_tree.see(target_cid)
            self._on_chest_select()
            self.nb.select(2)

    def _on_map_tile_action(self, mode: str, x: int, z: int) -> None:
        if not self.session or not self._cur_stage:
            return
        if mode == "move_unit":
            if not self._cur_unit:
                messagebox.showinfo("提示", "请先选中一个单位，再点击地图移动其坐标。")
                return
            gname, r_idx, row = self._cur_unit
            row.values["配置X"] = x
            row.values["配置Z"] = z
            self.u_vars["x"].set(str(x))
            self.u_vars["z"].set(str(z))
            if self._unit_form_snapshot is not None:
                u_pairs, item_pairs = self._unit_form_snapshot
                u_map = dict(u_pairs)
                u_map["x"] = str(x)
                u_map["z"] = str(z)
                self._unit_form_snapshot = (tuple(sorted(u_map.items())), item_pairs)
            self.session.mark_bin_dirty(f"Dispos/{self._cur_stage.dispos_name}.bin")
            self._refresh_stage_units()
            self._update_dirty_lbl()
            self._set_status(f"已将 {gname}[{r_idx}] 移动到 ({x}, {z})")
            self._notify_data_changed()
        elif mode == "move_chest":
            if not self._cur_chest or not self._cur_chest.get("editable"):
                messagebox.showinfo("提示", "请先选中一个「子图可编辑」宝箱，再点击地图移动。")
                return
            tid = self.c_tid.get() or self._cur_chest["tid"]
            under_idx = self._cur_chest["under_index"]
            self.session.update_chest(self._cur_stage, under_idx, x, z, tid)
            self.c_x.set(str(x))
            self.c_z.set(str(z))
            self._cur_chest = {"editable": True, "tid": tid, "x": x, "z": z, "under_index": under_idx}
            self._refresh_stage_chests()
            self._select_chest_by_under_index(under_idx)
            self._update_dirty_lbl()
            self._set_status(f"已将子图宝箱移动到 ({x}, {z})")
        elif mode == "place_chest":
            tid = self.c_tid.get() or mc.CHEST_TIDS[1]
            self.session.add_chest(self._cur_stage, x, z, tid)
            self.c_x.set(str(x))
            self.c_z.set(str(z))
            self._refresh_stage_chests(redraw_map=False)
            sub_ids = [cid for cid, row in self._chest_rows.items() if row.get("editable")]
            if sub_ids:
                last_cid = sub_ids[-1]
                self.chest_tree.selection_set(last_cid)
                self.chest_tree.see(last_cid)
                self._on_chest_select()
            else:
                self._refresh_map_canvas()
            self.nb.select(2)
            self._update_dirty_lbl()
            self._set_status(f"已在 ({x}, {z}) 放置宝箱 {tid}")

    def _select_chest_by_under_index(self, under_index: int) -> None:
        for cid, row in self._chest_rows.items():
            if row.get("editable") and row.get("under_index") == under_index:
                self.chest_tree.selection_set(cid)
                self.chest_tree.see(cid)
                self._on_chest_select()
                return

    def _pick_unit_item(self, slot_idx: int) -> None:
        if not self.session:
            return
        dlg = ItemPickerDialog(
            self,
            f"选择槽位 {slot_idx + 1} 道具",
            self.session.catalog.item_entries,
            self.p,
            initial_value=self.item_vars[slot_idx][0].get().strip(),
        )
        self.wait_window(dlg)
        if dlg.result is not None:
            ivar, lbl, _ = self.item_vars[slot_idx]
            ivar.set(dlg.result)
            lbl.configure(text=self.session.catalog.item_name(dlg.result) if dlg.result else "")

    def _pick_batch_drop(self) -> None:
        if not self.session:
            return
        dlg = ItemPickerDialog(
            self,
            "选择追加掉落道具",
            self.session.catalog.item_entries,
            self.p,
            initial_value=self.b_add_drop.get().strip(),
        )
        self.wait_window(dlg)
        if dlg.result is not None:
            self.b_add_drop.set(dlg.result)

    def _apply_stage_levels(self) -> bool:
        if not self.session or not self._cur_stage:
            return False
        try:
            rel_lv = int(self.st_rel_lv.get())
            abs_lv = int(self.st_abs_lv.get())
            self.session.set_stage_levels(self._cur_stage, rel_lv, abs_lv)
        except ValueError as exc:
            messagebox.showerror("输入错误", f"关卡等级输入无效：{exc}", parent=self)
            return False
        self._stage_lv_snapshot = self._snapshot_stage_levels()
        self._update_dirty_lbl()
        self._set_status(f"已更新 {self._cur_stage.stage_id} 关卡等级")
        self._notify_data_changed()
        return True

    def _apply_unit_edit(self) -> bool:
        if self._readonly_dup_unit_info is not None:
            messagebox.showwarning(
                "同名分组只读",
                f"当前选中的地图单位（{self._readonly_dup_unit_info[2]}）属于同名分组，"
                "普通地图编辑器仅允许只读浏览，禁止直接应用修改以免误改同名分组。\n\n"
                "请使用全局引用批量替换功能精确定位处理。",
                parent=self,
            )
            return False
        if not self.session or not self._cur_stage or not self._cur_unit:
            return False
        _, _, row = self._cur_unit
        try:
            lv = int(self.u_vars["lv"].get())
            army = int(self.u_vars["army"].get())
            diff = int(self.u_vars["diff"].get())
            x = int(self.u_vars["x"].get())
            z = int(self.u_vars["z"].get())
            ax = int(self.u_vars["ax"].get())
            az = int(self.u_vars["az"].get())
            if not (0 <= lv <= 99):
                raise ValueError(f"等级 (レベル) 需在 0..99 范围内：{lv}")
            if not (0 <= army <= 255):
                raise ValueError(f"阵营 (軍, u8) 需在 0..255 范围内：{army}")
            if not (0 <= diff <= 65535):
                raise ValueError(f"难度掩码 (ノーマル, b16) 需在 0..65535 范围内：{diff}")
            for lbl_c, cv in (("配置X", x), ("配置Z", z), ("出現X", ax), ("出現Z", az)):
                if not (-128 <= cv <= 127):
                    raise ValueError(f"坐标 ({lbl_c}, s8) 需在 -128..127 范围内：{cv}")
        except ValueError as exc:
            messagebox.showerror("输入错误", f"单位配置输入无效：{exc}", parent=self)
            return False
        row.values["レベル"] = lv
        row.values["軍"] = army
        row.values["ノーマル"] = diff
        row.values["配置X"] = x
        row.values["配置Z"] = z
        row.values["出現X"] = ax
        row.values["出現Z"] = az
        row.values["軍団兵"] = self.u_vars["legion"].get().strip()
        row.values["乗り物"] = self.u_vars["ride"].get().strip()
        for (ik, dk), (ivar, lbl, dvar) in zip(mc.ITEM_SLOTS, self.item_vars):
            it = ivar.get().strip()
            row.values[ik] = it
            row.values[dk] = 1 if (it and dvar.get()) else 0
            lbl.configure(text=self.session.catalog.item_name(it) if it else "")
        self.session.mark_bin_dirty(f"Dispos/{self._cur_stage.dispos_name}.bin")
        self._unit_form_snapshot = self._snapshot_unit_form()
        self._refresh_stage_units()
        self._update_dirty_lbl()
        self._set_status(f"已更新单位 {row.values.get('個人', '')} 的配置与道具")
        self._notify_data_changed()
        return True

    def _apply_person_edit(self) -> bool:
        if self._readonly_dup_unit_info is not None:
            messagebox.showwarning(
                "同名分组只读",
                f"当前选中的地图单位（{self._readonly_dup_unit_info[2]}）属于同名分组，"
                "普通地图编辑器仅允许只读浏览，禁止直接编辑关联角色。\n\n"
                "请使用全局引用批量替换功能精确定位处理。",
                parent=self,
            )
            return False
        if not self.session or not self._cur_stage or not self._cur_unit or self._cur_person is None:
            return False
        prow = self._cur_person
        try:
            rel_g = int(self.p_rel_g.get())
            fix_g = int(self.p_fix_g.get())
            if not (-128 <= rel_g <= 127):
                raise ValueError(f"相对成长 (相対成長, s8) 需在 -128..127 范围内：{rel_g}")
            if not (0 <= fix_g <= 255):
                raise ValueError(f"固定成长 (固定成長, u8) 需在 0..255 范围内：{fix_g}")
            parsed_stats: dict[str, int] = {}
            for sk, _ in mc.STAT_FIELDS:
                for suf, _ in mc.DIFF_GROUPS:
                    val = int(self.p_stat_vars[(sk, suf)].get())
                    if not (-32768 <= val <= 32767):
                        raise ValueError(f"属性 ({sk + suf}, s16) 需在 -32768..32767 范围内：{val}")
                    parsed_stats[sk + suf] = val
        except ValueError as exc:
            messagebox.showerror("输入错误", f"角色模板数值输入无效：{exc}", parent=self)
            return False
        changes = {**parsed_stats, "相対成長": rel_g, "固定成長": fix_g,
                   "兵種": self.p_job_var.get().strip(),
                   "落下アイテム": [x.strip() for x in self.p_drops_var.get().split(",") if x.strip()],
                   "強制スキル": [x.strip() for x in self.p_skills_var.get().split(",") if x.strip()]}
        if not guard_ui.guard_map_person(self, prow, changes):
            return False
        prow.values.update(changes)
        self.session.mark_bin_dirty("Person.bin")
        self._person_form_snapshot = self._snapshot_person_form()
        self._update_dirty_lbl()
        self._set_status(f"已更新模板 {prow.key} 的强度/技能/掉落")
        self._notify_data_changed()
        return True

    def _add_chest(self) -> None:
        if not self.session or not self._cur_stage:
            return
        try:
            x, z = int(self.c_x.get()), int(self.c_z.get())
            self.session.add_chest(self._cur_stage, x, z, self.c_tid.get())
        except Exception as exc:
            messagebox.showerror("添加宝箱失败", str(exc), parent=self)
            return
        self._refresh_stage_chests()
        self._update_dirty_lbl()
        self._set_status(f"已在 ({x}, {z}) 添加宝箱 {self.c_tid.get()}")
        self._notify_data_changed()

    def _update_chest(self) -> bool:
        if not self.session or not self._cur_stage or not self._cur_chest:
            return False
        if not self._cur_chest.get("editable"):
            messagebox.showinfo("提示", "基础地图固有宝箱暂为只读；请直接选中子图宝箱或点击「新增宝箱」。", parent=self)
            return False
        try:
            x, z = int(self.c_x.get()), int(self.c_z.get())
            self.session.update_chest(self._cur_stage, self._cur_chest["under_index"], x, z, self.c_tid.get())
        except Exception as exc:
            messagebox.showerror("更新宝箱失败", str(exc), parent=self)
            return False
        self._chest_form_snapshot = self._snapshot_chest_form()
        self._refresh_stage_chests()
        self._update_dirty_lbl()
        self._set_status(f"已更新宝箱 -> ({x}, {z}) {self.c_tid.get()}")
        self._notify_data_changed()
        return True

    def _delete_chest(self) -> None:
        if not self.session or not self._cur_stage or not self._cur_chest:
            return
        if not self._cur_chest.get("editable"):
            messagebox.showinfo("提示", "基础地图固有宝箱暂不支持直接删除。", parent=self)
            return
        self.session.remove_chest(self._cur_stage, self._cur_chest["under_index"])
        self._cur_chest = None
        self._chest_form_snapshot = None
        self._refresh_stage_chests()
        self._update_dirty_lbl()
        self._set_status("已删除选中的子图宝箱")
        self._notify_data_changed()

    def _run_batch(self) -> None:
        if not self.session:
            return
        try:
            lv_d = int(self.b_lv.get())
            st_add = int(self.b_add.get())
            st_scale = float(self.b_scale.get())
        except ValueError:
            messagebox.showerror("输入错误", "等级、属性加值需为整数，倍率需为数字。")
            return
        stage_ids = None
        if self.b_scope.get() == "current":
            if not self._cur_stage:
                messagebox.showinfo("提示", "请先在左侧选择一个关卡。")
                return
            stage_ids = [self._cur_stage.stage_id]
        if not self._guard_map_switch_draft("执行批量预设"):
            return
        if not guard_ui.guard_map_batch(self, stage_ids, st_add, st_scale):
            return
        rep = self.session.apply_preset(
            stage_ids,
            level_delta=lv_d, stat_add=st_add, stat_scale=st_scale,
            drop_mode=self.b_drop_mode.get(), add_drop_item=self.b_add_drop.get().strip(),
        )
        if self._cur_stage:
            self._refresh_stage_units()
            self.st_rel_lv.set(str(self._cur_stage.rel_level))
            self.st_abs_lv.set(str(self._cur_stage.abs_level))
            self._stage_lv_snapshot = self._snapshot_stage_levels()
        if self._cur_unit:
            self._on_unit_select(force=True)
        if self._cur_chest is not None:
            self._on_chest_select()
        self._update_dirty_lbl()
        msg = (
            f"批量处理完成：关卡 {rep['stages']} 个，扫描敌兵 {rep['enemies']} 名，"
            f"调整模板 {rep['persons_tuned']} 个，新增掉落 {rep['drops_set']} 处"
        )
        self._set_status(msg)
        self._notify_data_changed()
        messagebox.showinfo("批量预设完成", msg)

    def _update_dirty_lbl(self) -> None:
        if not self.session:
            self.dirty_lbl.configure(text="未加载")
            return
        nb, nt = self.session.dirty_summary()
        self.dirty_lbl.configure(text=f"待导出改动：{nb} 个 .bin 表 · {nt} 个地形文件")

    def _export_project(self) -> None:
        self._run_export_project(
            format_msg=lambda manifest, _dest: (
                f"已生成补丁工程：\nGameData 补丁：{len(manifest['gamedata_patches'])} 个\n"
                f"地形补丁：{len(manifest['terrain_patches'])} 个"
            ),
        )

    def _export_romfs(self) -> None:
        self._run_export_romfs(
            format_msg=lambda counts, out_dir: (
                f"已导出到：{out_dir}\nGameData：{counts['gamedata']} 个\n"
                f"地形：{counts['terrains']} 个\n基础 Mod 文件：{counts.get('copied_mod_files', 0)} 个"
            ),
        )
