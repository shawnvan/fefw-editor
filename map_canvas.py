"""Interactive 2D tactical map canvas for Fire Emblem Warriors Mod Tool."""

from __future__ import annotations

import sys
import tkinter as tk
from tkinter import ttk
from typing import Any, Callable

from map_config import ITEM_SLOTS, MapConfigSession, StageInfo


DEFAULT_PALETTE = {
    "bg": "#1a1d24",
    "surface": "#222631",
    "card": "#282d3a",
    "border": "#363d4f",
    "text": "#e6e9f0",
    "muted": "#9aa4b8",
    "faint": "#6d778c",
    "accent": "#5b8def",
    "added": "#4caf7d",
    "modified": "#e0a94f",
    "removed": "#e06c75",
    "select": "#334366",
}

MODE_OPTIONS = [
    ("inspect", "点选查看"),
    ("move_unit", "移动选中单位"),
    ("move_chest", "移动选中宝箱"),
    ("place_chest", "放置新宝箱"),
]

MODE_LABEL_TO_KEY = {label: key for key, label in MODE_OPTIONS}
MODE_KEY_TO_LABEL = {key: label for key, label in MODE_OPTIONS}


def _rgb_to_hex(rgb: tuple[int, int, int]) -> str:
    r, g, b = (max(0, min(255, int(c))) for c in rgb)
    return f"#{r:02x}{g:02x}{b:02x}"


def _dim_rgb(rgb: tuple[int, int, int], factor: float = 0.52) -> tuple[int, int, int]:
    base = (18, 21, 28)
    return tuple(int(c * factor + b * (1.0 - factor)) for c, b in zip(rgb, base))


def _contrast_text(rgb: tuple[int, int, int]) -> str:
    lum = 0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]
    return "#141820" if lum > 155 else "#eef2f8"


def _is_reinforcement_group(group_name: str) -> bool:
    return (
        "Reinforce" in group_name
        or "増援" in group_name
        or "增援" in group_name
        or group_name.startswith("Re")
    )


class MapCanvasFrame(ttk.Frame):
    """Scrollable interactive 2D tactical map widget rendered on a Tkinter Canvas."""

    MARGIN = 22

    def __init__(
        self,
        parent: tk.Misc,
        *,
        palette: dict[str, str] | None = None,
        on_select_unit: Callable[[str, int], None] | None = None,
        on_select_chest: Callable[[dict[str, Any]], None] | None = None,
        on_tile_action: Callable[[str, int, int], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.palette = dict(DEFAULT_PALETTE if palette is None else palette)
        self.on_select_unit = on_select_unit
        self.on_select_chest = on_select_chest
        self.on_tile_action = on_tile_action

        self.session: MapConfigSession | None = None
        self.stage: StageInfo | None = None
        self.only_enemies: bool = False
        self.selected_unit: tuple[str, int] | None = None
        self.selected_chest: dict[str, Any] | None = None

        self._grid_data: dict[str, Any] | None = None
        self._tile_units: dict[tuple[int, int], list[dict[str, Any]]] = {}
        self._tile_chests: dict[tuple[int, int], list[dict[str, Any]]] = {}
        self._hover_tile: tuple[int, int] | None = None

        self.zoom_var = tk.IntVar(value=18)
        self.show_grid_var = tk.BooleanVar(value=True)
        self.show_player_var = tk.BooleanVar(value=True)
        self.show_reinf_var = tk.BooleanVar(value=True)
        self.mode_label_var = tk.StringVar(value=MODE_KEY_TO_LABEL["inspect"])
        self.hover_var = tk.StringVar(value="悬停格子查看地形、单位与宝箱坐标")

        self._build_ui()

    def _build_ui(self) -> None:
        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)

        bar = ttk.Frame(self, style="Card.TFrame", padding=(6, 6))
        bar.grid(row=0, column=0, columnspan=2, sticky="ew")

        ttk.Label(bar, text="缩放:", style="Card.TLabel").pack(side="left")
        zoom_cb = ttk.Combobox(
            bar,
            width=4,
            state="readonly",
            values=("14", "18", "22", "26"),
            textvariable=self.zoom_var,
        )
        zoom_cb.pack(side="left", padx=(3, 8))
        zoom_cb.bind("<<ComboboxSelected>>", lambda _e: self.redraw())

        ttk.Checkbutton(bar, text="网格", variable=self.show_grid_var, command=self.redraw).pack(
            side="left", padx=3
        )
        ttk.Checkbutton(bar, text="我方", variable=self.show_player_var, command=self.redraw).pack(
            side="left", padx=3
        )
        ttk.Checkbutton(bar, text="增援", variable=self.show_reinf_var, command=self.redraw).pack(
            side="left", padx=3
        )

        ttk.Label(bar, text="操作:", style="Card.TLabel").pack(side="left", padx=(8, 2))
        mode_cb = ttk.Combobox(
            bar,
            width=12,
            state="readonly",
            values=[label for _key, label in MODE_OPTIONS],
            textvariable=self.mode_label_var,
        )
        mode_cb.pack(side="left", padx=(0, 8))

        self._hover_lbl = ttk.Label(bar, textvariable=self.hover_var, style="Muted.TLabel")
        self._hover_lbl.pack(side="left", fill="x", expand=True)

        self.canvas = tk.Canvas(
            self,
            bg=self.palette.get("canvas_bg", "#12151c"),
            highlightthickness=1,
            highlightbackground=self.palette["border"],
            cursor="crosshair",
            yscrollincrement=20,
            xscrollincrement=20,
        )
        self.canvas.grid(row=1, column=0, sticky="nsew")

        vbar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        vbar.grid(row=1, column=1, sticky="ns")
        hbar = ttk.Scrollbar(self, orient="horizontal", command=self.canvas.xview)
        hbar.grid(row=2, column=0, sticky="ew")
        self.canvas.configure(xscrollcommand=hbar.set, yscrollcommand=vbar.set)

        self.canvas.bind("<Motion>", self._on_canvas_motion)
        self.canvas.bind("<Leave>", self._on_canvas_leave)
        self.canvas.bind("<Button-1>", self._on_canvas_click)
        self.canvas.bind("<MouseWheel>", self._on_wheel)
        self.canvas.bind("<Shift-MouseWheel>", lambda e: self._on_wheel(e, force_x=True))
        self.canvas.bind("<Button-4>", lambda e: self._on_wheel(e, steps=-2))
        self.canvas.bind("<Button-5>", lambda e: self._on_wheel(e, steps=2))

        legend = ttk.Frame(self, style="Card.TFrame", padding=(6, 4))
        legend.grid(row=3, column=0, columnspan=2, sticky="ew")
        legend_items = [
            ("#4c8bf5", "我方"),
            ("#e05252", "敌方"),
            ("#e68a3e", "增援"),
            ("#4caf7d", "友军"),
            ("#f4c44e", "宝箱/掉落"),
            ("#c97a3e", "破坏障碍"),
        ]
        self._legend_swatches: list[tk.Canvas] = []
        for color, label in legend_items:
            sw = tk.Canvas(
                legend, width=10, height=10, bg=color,
                highlightthickness=1, highlightbackground=self.palette["border"],
            )
            sw.pack(side="left", padx=(0, 3))
            self._legend_swatches.append(sw)
            ttk.Label(legend, text=label, style="Muted.TLabel").pack(side="left", padx=(0, 10))

    def apply_theme(self, palette: dict[str, str], _fonts=None) -> None:
        self.palette = dict(palette)
        try:
            self.canvas.configure(
                bg=self.palette.get("canvas_bg", "#12151c"),
                highlightbackground=self.palette["border"],
            )
            for sw in self._legend_swatches:
                sw.configure(highlightbackground=self.palette["border"])
        except tk.TclError:
            pass
        self.redraw()

    def _on_wheel(self, event: tk.Event, *, steps: int | None = None, force_x: bool = False):
        horiz = force_x or bool(getattr(event, "state", 0) & 0x1)
        view = self.canvas.xview if horiz else self.canvas.yview
        if view() == (0.0, 1.0):
            return None
        if steps is None:
            delta = getattr(event, "delta", 0)
            if not delta:
                return None
            if sys.platform == "darwin":
                steps = -1 if delta > 0 else 1
            else:
                s = max(1, abs(int(delta / 120)))
                steps = -s if delta > 0 else s
        (self.canvas.xview_scroll if horiz else self.canvas.yview_scroll)(steps * 2, "units")
        return "break"

    @property
    def interaction_mode(self) -> str:
        return MODE_LABEL_TO_KEY.get(self.mode_label_var.get(), "inspect")

    def set_interaction_mode(self, mode: str) -> None:
        if mode in MODE_KEY_TO_LABEL:
            self.mode_label_var.set(MODE_KEY_TO_LABEL[mode])

    def set_data(
        self,
        session: MapConfigSession | None,
        stage: StageInfo | None,
        *,
        only_enemies: bool = False,
        selected_unit: tuple[str, int] | None = None,
        selected_chest: dict[str, Any] | None = None,
    ) -> None:
        self.session = session
        self.stage = stage
        self.only_enemies = only_enemies
        self.selected_unit = selected_unit
        self.selected_chest = selected_chest
        self.redraw()

    def _tile_bounds(self, x: int, z: int, tile: int) -> tuple[int, int, int, int]:
        x0 = self.MARGIN + x * tile
        y0 = self.MARGIN + z * tile
        return x0, y0, x0 + tile, y0 + tile

    def _canvas_to_tile(self, event_x: int, event_y: int) -> tuple[int, int] | None:
        if not self._grid_data:
            return None
        tile = max(10, int(self.zoom_var.get()))
        cx = self.canvas.canvasx(event_x) - self.MARGIN
        cy = self.canvas.canvasy(event_y) - self.MARGIN
        if cx < 0 or cy < 0:
            return None
        gx = int(cx // tile)
        gz = int(cy // tile)
        if 0 <= gx < self._grid_data["width"] and 0 <= gz < self._grid_data["height"]:
            return gx, gz
        return None

    def redraw(self) -> None:
        self.canvas.delete("all")
        self._tile_units.clear()
        self._tile_chests.clear()
        self._grid_data = None

        if self.session is None or self.stage is None:
            self.canvas.configure(scrollregion=(0, 0, 320, 200))
            self.canvas.create_text(
                160,
                100,
                text="请先在左侧选择一个关卡",
                fill=self.palette["muted"],
            )
            return

        grid = self.session.stage_terrain_grid(self.stage)
        if grid is None:
            self.canvas.configure(scrollregion=(0, 0, 320, 200))
            self.canvas.create_text(
                160,
                100,
                text=f"未找到地形文件: {self.stage.terrain_name or '无'}",
                fill=self.palette["muted"],
            )
            return

        self._grid_data = grid
        width: int = grid["width"]
        height: int = grid["height"]
        submap: tuple[int, int, int, int] | None = grid["submap"]
        unders: list[list[str]] = grid["unders"]
        uppers: dict[tuple[int, int], str] = grid["uppers"]

        tile = max(10, int(self.zoom_var.get()))
        m = self.MARGIN
        total_w = m + width * tile + 12
        total_h = m + height * tile + 12
        self.canvas.configure(scrollregion=(0, 0, total_w, total_h))

        # Coordinate rulers (top X, left Z)
        step = 1 if tile >= 22 else 2
        for x in range(0, width, step):
            cx = m + x * tile + tile / 2
            self.canvas.create_text(cx, m / 2, text=str(x), fill=self.palette["faint"], font=("TkDefaultFont", 8))
        for z in range(0, height, step):
            cy = m + z * tile + tile / 2
            self.canvas.create_text(m / 2, cy, text=str(z), fill=self.palette["faint"], font=("TkDefaultFont", 8))

        show_grid = self.show_grid_var.get()
        grid_outline = self.palette.get("grid_line", "#2a303d") if show_grid else ""

        # 1. Terrain base tiles
        for z in range(height):
            row = unders[z]
            for x in range(width):
                tid = row[x]
                rgb, _zh, _kind = self.session.catalog.terrain_info(tid)
                if rgb == (0, 0, 0):
                    rgb = (20, 23, 31)
                in_submap = True
                if submap is not None:
                    ox, oz, sx, sz = submap
                    in_submap = ox <= x < ox + sx and oz <= z < oz + sz
                if not in_submap:
                    rgb = _dim_rgb(rgb, 0.45)
                x0, y0, x1, y1 = self._tile_bounds(x, z, tile)
                self.canvas.create_rectangle(
                    x0,
                    y0,
                    x1,
                    y1,
                    fill=_rgb_to_hex(rgb),
                    outline=grid_outline,
                    width=1 if show_grid else 0,
                )

        # 2. Submap boundary highlight
        if submap is not None:
            ox, oz, sx, sz = submap
            x0, y0, _, _ = self._tile_bounds(ox, oz, tile)
            _, _, x1, y1 = self._tile_bounds(ox + sx - 1, oz + sz - 1, tile)
            self.canvas.create_rectangle(
                x0,
                y0,
                x1,
                y1,
                outline=self.palette["accent"],
                width=2,
                dash=(4, 3),
            )

        # 3. Upper obstacles (destructibles / barriers)
        for (x, z), utid in uppers.items():
            if not (0 <= x < width and 0 <= z < height):
                continue
            x0, y0, x1, y1 = self._tile_bounds(x, z, tile)
            pad = max(2, tile // 6)
            self.canvas.create_rectangle(
                x0 + pad,
                y0 + pad,
                x1 - pad,
                y1 - pad,
                outline="#d9823b",
                width=2,
                dash=(2, 2),
            )
            self.canvas.create_line(x0 + pad, y0 + pad, x1 - pad, y1 - pad, fill="#d9823b", width=1)
            self.canvas.create_line(x1 - pad, y0 + pad, x0 + pad, y1 - pad, fill="#d9823b", width=1)

        # 4. Chests (base + submap)
        submap_chests, base_chests = self.session.stage_chests(self.stage)
        all_chests: list[dict[str, Any]] = []
        for ch in base_chests:
            all_chests.append({"source": "base", "tid": ch["tid"], "x": ch["x"], "z": ch["z"]})
        for ch in submap_chests:
            all_chests.append(
                {
                    "source": "submap",
                    "tid": ch["tid"],
                    "x": ch["x"],
                    "z": ch["z"],
                    "under_index": ch["under_index"],
                }
            )
        for ch in all_chests:
            x, z = ch["x"], ch["z"]
            self._tile_chests.setdefault((x, z), []).append(ch)
            if not (0 <= x < width and 0 <= z < height):
                continue
            x0, y0, x1, y1 = self._tile_bounds(x, z, tile)
            pad = max(2, tile // 5)
            is_sub = ch["source"] == "submap"
            fill = "#f4c44e" if is_sub else "#a8873c"
            outline = "#fff4c2" if is_sub else "#52411a"
            self.canvas.create_rectangle(
                x0 + pad,
                y0 + pad,
                x1 - pad,
                y1 - pad,
                fill=fill,
                outline=outline,
                width=2 if is_sub else 1,
            )
            arrow = {"TID_宝箱_上": "↑", "TID_宝箱_下": "↓", "TID_宝箱_左": "←", "TID_宝箱_右": "→"}.get(
                ch["tid"], "箱"
            )
            self.canvas.create_text(
                (x0 + x1) / 2,
                (y0 + y1) / 2,
                text=arrow,
                fill="#1d1707",
                font=("TkDefaultFont", max(7, tile // 2 - 1), "bold"),
            )
            if self._is_selected_chest(ch):
                self.canvas.create_rectangle(
                    x0 + 1, y0 + 1, x1 - 1, y1 - 1, outline="#ffffff", width=2
                )

        # 5. Dispos units
        show_player = self.show_player_var.get()
        show_reinf = self.show_reinf_var.get()
        for grp in self.session.dispos_groups(self.stage):
            is_player = grp.name == "Player"
            is_reinf = _is_reinforcement_group(grp.name)
            for row_idx, row in enumerate(grp.rows):
                army = row.values.get("軍", 0)
                if self.only_enemies and army != 1:
                    continue
                if is_player and not show_player:
                    continue
                if is_reinf and not show_reinf:
                    continue

                ux = int(row.values.get("配置X", -1))
                uz = int(row.values.get("配置Z", -1))
                has_drop = any(bool(row.values.get(dk, 0)) for _ik, dk in ITEM_SLOTS)
                is_boss = any(isinstance(v, str) and "将星" in v for v in row.values.values())
                pid = str(row.values.get("個人", ""))
                pname = self.session.catalog.person_name(pid) if pid else "(空位)"
                entry = {
                    "group": grp.name,
                    "row_idx": row_idx,
                    "pid": pid,
                    "name": pname,
                    "army": army,
                    "x": ux,
                    "z": uz,
                    "has_drop": has_drop,
                    "is_boss": is_boss,
                    "is_reinf": is_reinf,
                }
                self._tile_units.setdefault((ux, uz), []).append(entry)

                if not (0 <= ux < width and 0 <= uz < height):
                    continue
                self._draw_unit(entry, tile)

        self._redraw_hover()

    def _is_selected_chest(self, ch: dict[str, Any]) -> bool:
        if not self.selected_chest:
            return False
        sel_is_sub = self.selected_chest.get("source") == "submap" or bool(
            self.selected_chest.get("editable")
        )
        if ch["source"] == "submap" and sel_is_sub:
            return ch.get("under_index") == self.selected_chest.get("under_index")
        if ch["source"] == "base" and not sel_is_sub:
            return ch["x"] == self.selected_chest.get("x") and ch["z"] == self.selected_chest.get("z")
        return False

    def _draw_unit(self, entry: dict[str, Any], tile: int) -> None:
        x0, y0, x1, y1 = self._tile_bounds(entry["x"], entry["z"], tile)
        group = entry["group"]
        army = entry["army"]
        if group == "Player":
            color = "#4c8bf5"
            glyph = "自"
        elif entry["is_reinf"]:
            color = "#e68a3e"
            glyph = "增"
        elif group == "Ally" or army == 3:
            color = "#4caf7d"
            glyph = "友"
        else:
            color = "#e05252"
            glyph = "★" if entry["is_boss"] else "敌"

        pad = max(1, tile // 8) if entry["is_boss"] else max(2, tile // 5)
        is_sel = self.selected_unit == (group, entry["row_idx"])
        outline = "#ffffff" if is_sel else ("#ffd166" if entry["has_drop"] else "#10141c")
        owidth = 2 if (is_sel or entry["has_drop"]) else 1

        self.canvas.create_oval(
            x0 + pad,
            y0 + pad,
            x1 - pad,
            y1 - pad,
            fill=color,
            outline=outline,
            width=owidth,
        )
        if tile >= 16:
            self.canvas.create_text(
                (x0 + x1) / 2,
                (y0 + y1) / 2,
                text=glyph,
                fill="#ffffff",
                font=("TkDefaultFont", max(7, tile // 2 - 2), "bold"),
            )
        if entry["has_drop"]:
            r = max(2, tile // 7)
            self.canvas.create_oval(
                x1 - r * 2 - 1,
                y0 + 1,
                x1 - 1,
                y0 + r * 2 + 1,
                fill="#ffd166",
                outline="#1d1707",
                width=1,
            )
        stack = self._tile_units.get((entry["x"], entry["z"]), [])
        if len(stack) > 1 and tile >= 14:
            self.canvas.create_text(
                x0 + 4,
                y1 - 4,
                text=str(len(stack)),
                fill="#ffffff",
                font=("TkDefaultFont", 7, "bold"),
            )

    def _redraw_hover(self) -> None:
        self.canvas.delete("hover_box")
        if self._hover_tile is None or not self._grid_data:
            return
        x, z = self._hover_tile
        tile = max(10, int(self.zoom_var.get()))
        x0, y0, x1, y1 = self._tile_bounds(x, z, tile)
        self.canvas.create_rectangle(
            x0 + 1,
            y0 + 1,
            x1 - 1,
            y1 - 1,
            outline="#7cc4ff",
            width=2,
            tags=("hover_box",),
        )

    def describe_tile(self, x: int, z: int) -> str:
        if self.session is None or not self._grid_data:
            return f"({x}, {z})"
        if not (0 <= x < self._grid_data["width"] and 0 <= z < self._grid_data["height"]):
            return f"({x}, {z})"
        tid = self._grid_data["unders"][z][x]
        _rgb, zh, _kind = self.session.catalog.terrain_info(tid)
        terrain_text = f"{zh} ({tid})" if zh else tid
        parts = [f"({x}, {z}) {terrain_text}"]
        upper = self._grid_data["uppers"].get((x, z))
        if upper:
            parts.append(f"障碍:{upper}")
        chests = self._tile_chests.get((x, z), [])
        if chests:
            ch_desc = "/".join(
                f"{'增补' if c['source'] == 'submap' else '底图'}:{c['tid']}" for c in chests
            )
            parts.append(f"宝箱[{ch_desc}]")
        units = self._tile_units.get((x, z), [])
        if units:
            u_desc = ", ".join(
                f"{u['name']}({u['group']}#{u['row_idx']}{'[掉]' if u['has_drop'] else ''})"
                for u in units[:3]
            )
            if len(units) > 3:
                u_desc += f" 等{len(units)}个"
            parts.append(f"单位[{u_desc}]")
        return " · ".join(parts)

    def _on_canvas_motion(self, event: tk.Event) -> None:
        pos = self._canvas_to_tile(event.x, event.y)
        if pos == self._hover_tile:
            return
        self._hover_tile = pos
        if pos is None:
            self.hover_var.set("悬停格子查看地形、单位与宝箱坐标")
        else:
            self.hover_var.set(self.describe_tile(pos[0], pos[1]))
        self._redraw_hover()

    def _on_canvas_leave(self, _event: tk.Event) -> None:
        self._hover_tile = None
        self.canvas.delete("hover_box")
        self.hover_var.set("悬停格子查看地形、单位与宝箱坐标")

    def click_tile(self, x: int, z: int) -> None:
        """Handle clicking tile (x, z); exposed for interactive clicks and tests."""
        if not self._grid_data:
            return
        mode = self.interaction_mode
        if mode != "inspect":
            if self.on_tile_action is not None:
                self.on_tile_action(mode, x, z)
            return

        units = self._tile_units.get((x, z), [])
        if units and self.on_select_unit is not None:
            idx = 0
            if self.selected_unit is not None:
                for i, u in enumerate(units):
                    if (u["group"], u["row_idx"]) == self.selected_unit:
                        idx = (i + 1) % len(units)
                        break
            chosen = units[idx]
            self.on_select_unit(chosen["group"], chosen["row_idx"])
            return

        chests = self._tile_chests.get((x, z), [])
        if chests and self.on_select_chest is not None:
            sub_chests = [c for c in chests if c["source"] == "submap"]
            chosen = sub_chests[0] if sub_chests else chests[0]
            self.on_select_chest(chosen)
            return

        self.hover_var.set(self.describe_tile(x, z))

    def _on_canvas_click(self, event: tk.Event) -> None:
        pos = self._canvas_to_tile(event.x, event.y)
        if pos is None:
            return
        self._hover_tile = pos
        self.hover_var.set(self.describe_tile(pos[0], pos[1]))
        self._redraw_hover()
        self.click_tile(pos[0], pos[1])
