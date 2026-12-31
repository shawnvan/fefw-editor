"""skill_config_ui_ranges.py - Attack range matrix grid and canvas editor UI mixin."""
from __future__ import annotations

import tkinter as tk
from tkinter import messagebox, ttk

import mod_ref_ui as guard_ui
from mod_ui_theme import ScrolledTreeview
import skill_config as skc


class SkillRangesUiMixin:
    """Skill.bin 範囲 table browser and interactive grid canvas editor."""

    def _build_ranges_pane(self) -> None:
        left = ttk.Frame(self._ranges_pane, style="Section.TFrame", padding=10)
        self._ranges_pane.add(left, weight=2)
        ttk.Label(left, text="攻击范围模板 (範囲 · RID_*)", style="SectionTitle.TLabel").pack(anchor="w")
        self._range_q = tk.StringVar()
        self._range_q.trace_add("write", lambda *_a: self._refresh_range_list())
        ttk.Entry(left, textvariable=self._range_q).pack(fill="x", pady=(6, 8))

        rw = ScrolledTreeview(left, columns=("size", "cells"), show="tree headings", selectmode="browse")
        rw.pack(fill="both", expand=True)
        self.range_tree = rw.tree
        self.range_tree.heading("#0", text="范围编号 (RID)", anchor="w")
        self.range_tree.heading("size", text="尺寸", anchor="w")
        self.range_tree.heading("cells", text="生效格", anchor="w")
        self.range_tree.column("#0", width=200, minwidth=140)
        self.range_tree.column("size", width=78, minwidth=60, stretch=False)
        self.range_tree.column("cells", width=72, minwidth=55, stretch=False)
        self.range_tree.bind("<<TreeviewSelect>>", self._on_range_select)

        right = ttk.Frame(self._ranges_pane, style="Section.TFrame", padding=10)
        self._ranges_pane.add(right, weight=4)
        self.r_title = ttk.Label(right, text="在左侧选择一个范围模板", style="Title.TLabel")
        self.r_title.pack(anchor="w", pady=(0, 4))
        ttk.Label(
            right,
            text="点击格子循环切换：0(空白) → 2(作用范围·蓝) → 1(中心/基准点·金) → 0",
            style="Muted.TLabel",
        ).pack(anchor="w", pady=(0, 8))

        rbtns = ttk.Frame(right, style="Card.TFrame")
        rbtns.pack(fill="x", pady=(0, 8))
        ttk.Button(rbtns, text="应用范围修改 (Skill.bin)", style="Accent.TButton", command=self._apply_range_edit).pack(
            side="left"
        )
        ttk.Button(rbtns, text="+ 底部加一行", command=self._add_range_row).pack(side="left", padx=(8, 0))
        ttk.Button(rbtns, text="- 删最后一行", command=self._remove_range_row).pack(side="left", padx=(8, 0))

        rc_wrap = ttk.Frame(right, style="Card.TFrame")
        rc_wrap.pack(fill="both", expand=True)
        rc_wrap.columnconfigure(0, weight=1)
        rc_wrap.rowconfigure(0, weight=1)
        self.range_canvas = tk.Canvas(
            rc_wrap,
            bg=self.p.get("canvas_bg", self.p["card"]),
            highlightthickness=1,
            highlightbackground=self.p["border"],
        )
        r_vy = ttk.Scrollbar(rc_wrap, orient="vertical", command=self.range_canvas.yview)
        r_hx = ttk.Scrollbar(rc_wrap, orient="horizontal", command=self.range_canvas.xview)
        self.range_canvas.configure(yscrollcommand=r_vy.set, xscrollcommand=r_hx.set)
        self.range_canvas.grid(row=0, column=0, sticky="nsew")
        r_vy.grid(row=0, column=1, sticky="ns")
        r_hx.grid(row=1, column=0, sticky="ew")
        self.range_canvas.bind("<Button-1>", self._on_range_canvas_click)

    def select_range_group(self, group):
        if self._cur_range_name != group and self._range_grid_snapshot is not None:
            if self._snapshot_range_grid() != self._range_grid_snapshot:
                messagebox.showinfo("未应用草稿", "请先处理当前范围草稿。", parent=self)
                return False
        self._subview.set("ranges")
        self._on_subview_change()
        if self._cur_range_name == group:
            return True
        self._refresh_range_list()
        if not self.range_tree.exists(group):
            return False
        self.range_tree.selection_set(group)
        self.range_tree.see(group)
        self._on_range_select()
        return True

    def _refresh_range_list(self) -> None:
        self.range_tree.delete(*self.range_tree.get_children())
        if not self.session:
            return
        rt = self.session.skill_range_table()
        if rt is None:
            return
        q = self._range_q.get().strip().lower()
        for g in rt.groups:
            if q and q not in g.name.lower():
                continue
            info = skc.parse_range_grid(g)
            self.range_tree.insert(
                "", "end", iid=g.name, text=g.name,
                values=(f"{info['width']}x{info['height']}", info["active_count"]),
            )

    def _on_range_select(self, _e=None) -> None:
        sel = self.range_tree.selection()
        if not sel or not self.session:
            return
        rt = self.session.skill_range_table()
        if rt is None:
            return
        grp = next((g for g in rt.groups if g.name == sel[0]), None)
        if grp is None:
            return
        self._cur_range_name = grp.name
        info = skc.parse_range_grid(grp)
        self._cur_range_grid = [list(r) for r in info["rows"]]
        self._range_grid_snapshot = self._snapshot_range_grid()
        self.r_title.configure(text=f"{grp.name} · {info['width']}x{info['height']} (生效格 {info['active_count']})")
        self._draw_range_canvas()

    def _draw_range_canvas(self) -> None:
        self.range_canvas.delete("all")
        rows = self._cur_range_grid
        if not rows:
            self.range_canvas.configure(scrollregion=(0, 0, 200, 200))
            return
        cell = 30
        pad = 14
        max_cols = max((len(r) for r in rows), default=0)
        total_w = pad * 2 + max_cols * cell
        total_h = pad * 2 + len(rows) * cell
        self.range_canvas.configure(scrollregion=(0, 0, total_w, total_h))
        empty_fill = self.p.get("raised", self.p["card"])
        outline = self.p.get("border", "#363d4f")
        for y, r in enumerate(rows):
            for x, val in enumerate(r):
                x0 = pad + x * cell
                y0 = pad + y * cell
                x1 = x0 + cell - 3
                y1 = y0 + cell - 3
                if val == 1:
                    fill, txt = "#e0a94f", "1"
                elif val == 2:
                    fill, txt = "#4e84eb", "2"
                elif val > 0:
                    fill, txt = "#4caf7d", str(val)
                else:
                    fill, txt = empty_fill, ""
                self.range_canvas.create_rectangle(x0, y0, x1, y1, fill=fill, outline=outline)
                if txt:
                    self.range_canvas.create_text((x0 + x1) / 2, (y0 + y1) / 2, text=txt, fill="#ffffff", font=("Menlo", 11, "bold"))

    def _on_range_canvas_click(self, event: tk.Event) -> None:
        if not self._cur_range_grid:
            return
        cell = 30
        pad = 14
        gx = int(self.range_canvas.canvasx(event.x) - pad) // cell
        gy = int(self.range_canvas.canvasy(event.y) - pad) // cell
        if 0 <= gy < len(self._cur_range_grid) and 0 <= gx < len(self._cur_range_grid[gy]):
            cur = self._cur_range_grid[gy][gx]
            self._cur_range_grid[gy][gx] = 2 if cur == 0 else (1 if cur == 2 else 0)
            self._draw_range_canvas()

    def _add_range_row(self) -> None:
        if not self._cur_range_grid:
            return
        w = len(self._cur_range_grid[0])
        self._cur_range_grid.append([0] * w)
        self._draw_range_canvas()

    def _remove_range_row(self) -> None:
        if len(self._cur_range_grid) <= 1:
            return
        self._cur_range_grid.pop()
        self._draw_range_canvas()

    def _apply_range_edit(self) -> bool:
        if not self.session or not self._cur_range_name or not self._cur_range_grid:
            return False
        try:
            outcome = guard_ui.guarded_edit(self, "", lambda trial: trial.update_range_group(self._cur_range_name, self._cur_range_grid),
                template=guard_ui.guard.template_key("skill_range", self._cur_range_name))
            if outcome is None:
                return False
        except Exception as exc:
            messagebox.showerror("保存范围失败", str(exc), parent=self)
            return False
        keep = self._cur_range_name
        self._range_grid_snapshot = self._snapshot_range_grid()
        self._refresh_range_list()
        if self.range_tree.exists(keep):
            self.range_tree.selection_set(keep)
        self._update_dirty_lbl()
        self._set_status(f"已更新范围矩阵 {self._cur_range_name} (Skill.bin)")
        self._notify_data_changed()
        return True
