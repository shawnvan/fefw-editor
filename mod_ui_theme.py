"""mod_ui_theme.py - Modern themes, typography, scrollable panels, and UI components for FEFW Mod Editor."""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import sys
import tkinter as tk
import tkinter.font as tkfont
from tkinter import ttk
from typing import Callable

SETTINGS_PATH = Path.home() / ".fefw_mod_viewer_settings.json"

THEMES: dict[str, dict[str, str]] = {
    "light": {
        "name": "清朗浅色",
        "bg": "#f2f4f8",
        "side": "#e6eaf2",
        "surface": "#ffffff",
        "card": "#ffffff",
        "raised": "#eef2f8",
        "border": "#d2dae6",
        "text": "#1b2230",
        "muted": "#526075",
        "faint": "#8994a7",
        "accent": "#3466f6",
        "accent_hi": "#507dff",
        "accent_fg": "#ffffff",
        "added": "#158052",
        "modified": "#b36800",
        "removed": "#cf3a44",
        "edited": "#1b6ae0",
        "select": "#dce7ff",
        "entry": "#ffffff",
        "track": "#e2e7f0",
        "canvas_bg": "#f7f9fc",
        "grid_line": "#d8e0ec",
        "danger": "#cf3a44",
    },
    "slate": {
        "name": "柔和护眼",
        "bg": "#232834",
        "side": "#1c212c",
        "surface": "#2b313f",
        "card": "#313847",
        "raised": "#394153",
        "border": "#465066",
        "text": "#edf1f8",
        "muted": "#aeb8cc",
        "faint": "#7d889e",
        "accent": "#6495ff",
        "accent_hi": "#80a9ff",
        "accent_fg": "#0f1524",
        "added": "#5ad19a",
        "modified": "#f0b85b",
        "removed": "#f07c86",
        "edited": "#7ec0ff",
        "select": "#3c4e74",
        "entry": "#262c38",
        "track": "#29303d",
        "canvas_bg": "#1f242f",
        "grid_line": "#384052",
        "danger": "#f07c86",
    },
    "dark": {
        "name": "经典深色",
        "bg": "#161920",
        "side": "#1b1f28",
        "surface": "#202530",
        "card": "#252b38",
        "raised": "#2e3545",
        "border": "#384054",
        "text": "#e8ecf4",
        "muted": "#9ca7bc",
        "faint": "#6c768c",
        "accent": "#5b8def",
        "accent_hi": "#7aa4f7",
        "accent_fg": "#ffffff",
        "added": "#4caf7d",
        "modified": "#e0a94f",
        "removed": "#e06c75",
        "edited": "#68b5ff",
        "select": "#324366",
        "entry": "#1c202a",
        "track": "#222733",
        "canvas_bg": "#13161d",
        "grid_line": "#2b3242",
        "danger": "#e06c75",
    },
}

FONT_PRESETS: dict[str, tuple[str, int]] = {
    "compact": ("小", 11),
    "normal": ("中", 13),
    "large": ("大", 15),
}


@dataclass
class FontPack:
    family: str
    mono: str
    size: int
    body: tuple[str, int]
    small: tuple[str, int]
    bold: tuple[str, int, str]
    h3: tuple[str, int, str]
    h2: tuple[str, int, str]
    title: tuple[str, int, str]
    mono_body: tuple[str, int]
    mono_small: tuple[str, int]


def load_ui_settings() -> dict[str, str]:
    try:
        data = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {
                "theme": data.get("theme", "light") if data.get("theme") in THEMES else "light",
                "font_size": data.get("font_size", "normal") if data.get("font_size") in FONT_PRESETS else "normal",
                "romfs_dir": str(data.get("romfs_dir") or ""),
            }
    except Exception:
        pass
    return {"theme": "light", "font_size": "normal", "romfs_dir": ""}


def save_ui_settings(theme: str, font_size: str, romfs_dir: str | None = None) -> None:
    try:
        prev = load_ui_settings()
        payload = {
            "theme": theme,
            "font_size": font_size,
            "romfs_dir": prev.get("romfs_dir", "") if romfs_dir is None else str(romfs_dir),
        }
        SETTINGS_PATH.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except OSError:
        pass


def short_path(path: Path | None, max_len: int = 38) -> str:
    if path is None:
        return "未选择"
    txt = str(path)
    if len(txt) <= max_len:
        return txt
    parts = path.parts
    if len(parts) >= 3:
        tail = "/".join(parts[-3:])
        if len(tail) + 2 <= max_len:
            return f"…/{tail}"
    return "…" + txt[-(max_len - 1):]


def pick_font_family(candidates: list[str], fallback: str) -> str:
    try:
        have = {f.lower(): f for f in tkfont.families()}
    except tk.TclError:
        return fallback
    for c in candidates:
        if c.lower() in have:
            return have[c.lower()]
    return fallback


def build_fonts(preset: str | None = None) -> FontPack:
    if preset is None:
        preset = load_ui_settings()["font_size"]
    base = FONT_PRESETS.get(preset, ("中", 13))[1]
    fam = pick_font_family(
        [
            "PingFang SC",
            "Hiragino Sans GB",
            "Microsoft YaHei UI",
            "Microsoft YaHei",
            "Noto Sans CJK SC",
            "SF Pro Text",
            "Segoe UI Variable Text",
            "Segoe UI",
            "Inter",
            "Helvetica Neue",
        ],
        "TkDefaultFont",
    )
    mono = pick_font_family(
        ["JetBrains Mono", "SF Mono", "Menlo", "Cascadia Mono", "Consolas", "DejaVu Sans Mono"],
        "TkFixedFont",
    )
    small = max(10, base - 1)
    mono_sz = max(10, base - 1)
    return FontPack(
        family=fam,
        mono=mono,
        size=base,
        body=(fam, base),
        small=(fam, small),
        bold=(fam, base, "bold"),
        h3=(fam, base + 1, "bold"),
        h2=(fam, base + 3, "bold"),
        title=(fam, base + 2, "bold"),
        mono_body=(mono, mono_sz),
        mono_small=(mono, max(10, mono_sz - 1)),
    )


def apply_mod_theme(root: tk.Misc, theme_key: str = "light", font_preset: str = "normal") -> tuple[dict[str, str], FontPack]:
    """Configure ttk.Style and named Tk fonts for the given theme & font size preset."""
    p = dict(THEMES.get(theme_key, THEMES["light"]))
    f = build_fonts(font_preset)

    for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont"):
        try:
            tkfont.nametofont(name).configure(family=f.family, size=f.size)
        except tk.TclError:
            pass
    try:
        tkfont.nametofont("TkFixedFont").configure(family=f.mono, size=f.mono_body[1])
    except tk.TclError:
        pass

    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass

    if isinstance(root, (tk.Tk, tk.Toplevel)):
        root.configure(bg=p["bg"])

    try:
        line_h = tkfont.Font(root, font=f.body).metrics("linespace")
    except tk.TclError:
        line_h = f.size + 6
    row_h = max(line_h + 12, 28)

    style.configure(
        ".",
        background=p["bg"],
        foreground=p["text"],
        fieldbackground=p["entry"],
        bordercolor=p["border"],
        lightcolor=p["border"],
        darkcolor=p["border"],
        troughcolor=p["track"],
        focuscolor=p["accent"],
        selectbackground=p["select"],
        selectforeground=p["text"],
        insertcolor=p["text"],
        arrowcolor=p["muted"],
        font=f.body,
        relief="flat",
    )

    style.configure("TFrame", background=p["bg"])
    style.configure("Side.TFrame", background=p["side"])
    style.configure("Header.TFrame", background=p["side"])
    style.configure("Surface.TFrame", background=p["surface"])
    style.configure("Card.TFrame", background=p["surface"])
    style.configure("Raised.TFrame", background=p["raised"])
    style.configure(
        "Section.TFrame",
        background=p["surface"],
        bordercolor=p["border"],
        lightcolor=p["border"],
        darkcolor=p["border"],
        relief="solid",
        borderwidth=1,
    )

    def lab(name: str, bg: str, fg: str, font=None, **extra) -> None:
        kw = {"background": bg, "foreground": fg, **extra}
        if font is not None:
            kw["font"] = font
        style.configure(name, **kw)

    lab("TLabel", p["bg"], p["text"], f.body)
    lab("Side.TLabel", p["side"], p["text"], f.body)
    lab("SideMuted.TLabel", p["side"], p["muted"], f.small)
    lab("SideSection.TLabel", p["side"], p["faint"], (f.family, max(10, f.size - 2), "bold"))
    lab("SideTitle.TLabel", p["side"], p["text"], f.h2)
    lab("Card.TLabel", p["surface"], p["text"], f.body)
    lab("CardBold.TLabel", p["surface"], p["text"], f.bold)
    lab("CardH3.TLabel", p["surface"], p["text"], f.h3)
    lab("Muted.TLabel", p["surface"], p["muted"], f.small)
    lab("Faint.TLabel", p["surface"], p["faint"], f.small)
    lab("Title.TLabel", p["surface"], p["text"], f.title)
    lab("SectionTitle.TLabel", p["surface"], p["text"], f.h3)
    lab("SectionMuted.TLabel", p["surface"], p["muted"], f.small)
    lab("Status.TLabel", p["side"], p["muted"], f.small)
    lab("Chip.TLabel", p["raised"], p["muted"], f.small, padding=(8, 3))
    lab("AccentChip.TLabel", p["select"], p["accent"], f.small, padding=(8, 3))

    # Buttons
    style.configure(
        "TButton",
        background=p["raised"],
        foreground=p["text"],
        bordercolor=p["border"],
        lightcolor=p["raised"],
        darkcolor=p["raised"],
        padding=(12, 6),
        focusthickness=0,
        font=f.body,
    )
    style.map(
        "TButton",
        background=[("disabled", p["surface"]), ("pressed", p["select"]), ("active", p["border"])],
        foreground=[("disabled", p["faint"])],
    )

    style.configure(
        "Accent.TButton",
        background=p["accent"],
        foreground=p["accent_fg"],
        bordercolor=p["accent"],
        lightcolor=p["accent"],
        darkcolor=p["accent"],
        padding=(13, 6),
        font=f.bold,
    )
    style.map(
        "Accent.TButton",
        background=[("disabled", p["raised"]), ("pressed", p["accent"]), ("active", p["accent_hi"])],
        foreground=[("disabled", p["faint"])],
    )

    style.configure(
        "Small.TButton",
        background=p["raised"],
        foreground=p["text"],
        bordercolor=p["border"],
        padding=(8, 4),
        font=f.small,
    )
    style.map("Small.TButton", background=[("active", p["border"])])

    style.configure(
        "Nav.TButton",
        background=p["side"],
        foreground=p["muted"],
        bordercolor=p["side"],
        lightcolor=p["side"],
        darkcolor=p["side"],
        padding=(12, 8),
        anchor="w",
        font=f.body,
    )
    style.map(
        "Nav.TButton",
        background=[("active", p["raised"])],
        foreground=[("active", p["text"])],
    )
    style.configure(
        "NavActive.TButton",
        background=p["select"],
        foreground=p["accent"],
        bordercolor=p["accent"],
        lightcolor=p["select"],
        darkcolor=p["select"],
        padding=(12, 8),
        anchor="w",
        font=f.bold,
    )
    style.map("NavActive.TButton", background=[("active", p["select"])])

    style.configure(
        "Pill.TButton",
        background=p["raised"],
        foreground=p["muted"],
        bordercolor=p["border"],
        padding=(10, 5),
        font=f.small,
    )
    style.map("Pill.TButton", background=[("active", p["border"])], foreground=[("active", p["text"])])

    style.configure(
        "PillActive.TButton",
        background=p["accent"],
        foreground=p["accent_fg"],
        bordercolor=p["accent"],
        padding=(10, 5),
        font=(f.family, f.small[1], "bold"),
    )
    style.map("PillActive.TButton", background=[("active", p["accent_hi"])])

    style.configure(
        "Tab.TButton",
        background=p["raised"],
        foreground=p["muted"],
        bordercolor=p["border"],
        padding=(14, 6),
        font=f.body,
    )
    style.map("Tab.TButton", background=[("active", p["border"])], foreground=[("active", p["text"])])

    style.configure(
        "TabActive.TButton",
        background=p["accent"],
        foreground=p["accent_fg"],
        bordercolor=p["accent"],
        padding=(14, 6),
        font=f.bold,
    )
    style.map("TabActive.TButton", background=[("active", p["accent_hi"])])

    # Checkbutton & Radiobutton
    for cls_name, bg in (("TCheckbutton", p["surface"]), ("Card.TCheckbutton", p["card"]), ("Side.TCheckbutton", p["side"])):
        style.configure(cls_name, background=bg, foreground=p["text"], font=f.body)
        style.map(cls_name, background=[("active", bg)], foreground=[("disabled", p["faint"])])
    for cls_name, bg in (("TRadiobutton", p["surface"]), ("Card.TRadiobutton", p["card"])):
        style.configure(cls_name, background=bg, foreground=p["text"], font=f.body)
        style.map(cls_name, background=[("active", bg)])

    # Inputs
    for w in ("TEntry", "TCombobox", "TSpinbox"):
        style.configure(
            w,
            fieldbackground=p["entry"],
            foreground=p["text"],
            background=p["raised"],
            bordercolor=p["border"],
            lightcolor=p["entry"],
            darkcolor=p["entry"],
            insertcolor=p["text"],
            arrowcolor=p["muted"],
            padding=(7, 5),
            font=f.body,
        )
        style.map(
            w,
            bordercolor=[("focus", p["accent"])],
            lightcolor=[("focus", p["accent"])],
            fieldbackground=[("readonly", p["entry"]), ("disabled", p["raised"])],
            foreground=[("disabled", p["faint"])],
            background=[("active", p["border"])],
        )
    style.map("TCombobox", selectbackground=[("readonly", p["entry"])], selectforeground=[("readonly", p["text"])])
    style.configure("Stat.TEntry", padding=(4, 2))

    root.option_add("*TCombobox*Listbox.background", p["card"])
    root.option_add("*TCombobox*Listbox.foreground", p["text"])
    root.option_add("*TCombobox*Listbox.selectBackground", p["select"])
    root.option_add("*TCombobox*Listbox.selectForeground", p["text"])
    root.option_add("*TCombobox*Listbox.font", f.body)
    root.option_add("*TCombobox*Listbox.borderWidth", 0)

    # Treeview
    style.configure(
        "Treeview",
        background=p["card"],
        foreground=p["text"],
        fieldbackground=p["card"],
        bordercolor=p["border"],
        rowheight=row_h,
        font=f.body,
    )
    style.configure(
        "Treeview.Heading",
        background=p["raised"],
        foreground=p["muted"],
        bordercolor=p["border"],
        relief="flat",
        padding=(8, 6),
        font=(f.family, f.small[1], "bold"),
    )
    style.map("Treeview", background=[("selected", p["select"])], foreground=[("selected", p["text"])])
    style.map("Treeview.Heading", background=[("active", p["border"])])

    # Notebook
    style.configure("TNotebook", background=p["surface"], bordercolor=p["border"], borderwidth=0, tabmargins=(0, 0, 0, 4))
    style.configure(
        "TNotebook.Tab",
        background=p["raised"],
        foreground=p["muted"],
        bordercolor=p["border"],
        padding=(14, 7),
        font=f.body,
    )
    style.map(
        "TNotebook.Tab",
        background=[("selected", p["accent"]), ("active", p["border"])],
        foreground=[("selected", p["accent_fg"]), ("active", p["text"])],
    )

    # Scrollbars & Panedwindow & Separator
    style.configure(
        "TScrollbar",
        background=p["border"],
        troughcolor=p["track"],
        bordercolor=p["track"],
        arrowcolor=p["muted"],
        gripcount=0,
        width=12,
    )
    style.map("TScrollbar", background=[("active", p["muted"]), ("pressed", p["accent"])])
    style.configure("TPanedwindow", background=p["bg"])
    style.configure("Sash", sashthickness=5, gripcount=0)
    style.configure("TSeparator", background=p["border"])

    return p, f


def style_text_widget(widget: tk.Text, palette: dict[str, str], font: tuple, *, muted: bool = False) -> None:
    widget.configure(
        bg=palette["entry"],
        fg=palette["muted"] if muted else palette["text"],
        insertbackground=palette["text"],
        selectbackground=palette["select"],
        selectforeground=palette["text"],
        highlightthickness=1,
        highlightbackground=palette["border"],
        highlightcolor=palette["accent"],
        relief="flat",
        font=font,
        padx=8,
        pady=6,
    )


def refresh_widget_theme(root: tk.Misc, palette: dict[str, str], fonts: FontPack) -> None:
    """Recursively refresh non-ttk widgets (Text, Canvas, ScrollablePanel, Treeview tags)."""
    def walk(w: tk.Misc) -> None:
        if isinstance(w, ScrollablePanel):
            w.apply_theme(palette)
        elif hasattr(w, "apply_theme") and callable(getattr(w, "apply_theme")) and w is not root:
            try:
                w.apply_theme(palette, fonts)
            except TypeError:
                try:
                    w.apply_theme(palette)
                except Exception:
                    pass
        elif isinstance(w, tk.Text):
            is_muted = getattr(w, "_is_muted_text", False)
            is_mono = getattr(w, "_is_mono_text", False)
            fnt = fonts.mono_body if is_mono else fonts.body
            style_text_widget(w, palette, fnt, muted=is_muted)
        elif isinstance(w, ttk.Treeview):
            for tag_name, key in (
                ("added", "added"),
                ("mod_added", "added"),
                ("drop", "added"),
                ("modified", "modified"),
                ("mod_modified", "modified"),
                ("changed", "modified"),
                ("removed", "removed"),
                ("edited", "edited"),
            ):
                try:
                    if w.tag_configure(tag_name) is not None:
                        w.tag_configure(tag_name, foreground=palette[key])
                except tk.TclError:
                    pass
        for child in w.winfo_children():
            walk(child)

    walk(root)


def _scroll_delta_steps(event: tk.Event) -> int:
    delta = getattr(event, "delta", 0)
    if not delta:
        return 0
    if sys.platform == "darwin":
        return -1 if delta > 0 else 1
    steps = max(1, abs(int(delta / 120)))
    return -steps if delta > 0 else steps


class ScrollablePanel(ttk.Frame):
    """Smooth vertical + auto-horizontal scrollable form container."""

    def __init__(self, master: tk.Misc, *, style: str = "TFrame", padding: int = 8, palette: dict[str, str] | None = None):
        super().__init__(master, style=style)
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        self._style = style
        bg_key = "bg" if style == "TFrame" else "surface"
        bg = (palette or {}).get(bg_key) or ttk.Style(self).lookup(style, "background") or "#f2f4f8"
        self._bg = bg

        self.canvas = tk.Canvas(
            self,
            bg=bg,
            highlightthickness=0,
            borderwidth=0,
            width=1,
            height=1,
            yscrollincrement=20,
            xscrollincrement=20,
        )
        self.vbar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.hbar = ttk.Scrollbar(self, orient="horizontal", command=self.canvas.xview)
        self.canvas.configure(yscrollcommand=self.vbar.set, xscrollcommand=self.hbar.set)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.vbar.grid(row=0, column=1, sticky="ns")
        self.hbar.grid(row=1, column=0, sticky="ew")
        self.hbar.grid_remove()

        self.body = ttk.Frame(self.canvas, style=style, padding=padding)
        self._win_id = self.canvas.create_window(0, 0, anchor="nw", window=self.body)

        self._pending: str | None = None
        self._repaint_after: str | None = None
        self._wired: set[str] = set()
        self._last_size: tuple[int, int] | None = None
        self._hbar_shown: bool = False
        self._last_body_children: int = -1
        self._tag = f"ModScroll:{id(self)}"

        for seq, cb in (
            ("<MouseWheel>", self._on_wheel),
            ("<Shift-MouseWheel>", lambda e: self._on_wheel(e, force_x=True)),
            ("<Button-4>", lambda e: self._on_wheel(e, steps=-2)),
            ("<Button-5>", lambda e: self._on_wheel(e, steps=2)),
        ):
            self.bind_class(self._tag, seq, cb)
            self.canvas.bind(seq, cb)

        self.body.bind("<Configure>", self._on_body_configure, add="+")
        self.canvas.bind("<Configure>", self._schedule, add="+")
        self.bind("<Map>", self._on_map, add="+")
        self.bind("<Destroy>", self._on_destroy, add="+")
        self._schedule()

    def apply_theme(self, palette: dict[str, str]) -> None:
        bg_key = "bg" if self._style == "TFrame" else "surface"
        bg = palette.get(bg_key) or ttk.Style(self).lookup(self._style, "background") or "#f2f4f8"
        self._bg = bg
        try:
            self.canvas.configure(bg=bg)
        except tk.TclError:
            pass

    def on_shown(self) -> None:
        """Called when this panel becomes the visible tab (e.g. inside ModernTabs)."""
        self._last_size = None
        self._schedule()
        self._schedule_darwin_repaint()

    def _on_map(self, _event=None) -> None:
        self._last_size = None
        self._schedule()
        self._schedule_darwin_repaint()

    def _schedule_darwin_repaint(self) -> None:
        # Work around macOS Tk 8.6 Cocoa CALayer occasionally leaving an unpainted light
        # backing rect when a Canvas with many ttk.Entry children is mapped via tab switch.
        if sys.platform != "darwin" or self._repaint_after is not None:
            return
        try:
            self._repaint_after = self.after(25, self._darwin_nudge_repaint)
        except tk.TclError:
            self._repaint_after = None

    def _darwin_nudge_repaint(self) -> None:
        self._repaint_after = None
        try:
            if not self.winfo_exists() or not self.winfo_ismapped():
                return
            self.canvas.configure(bg=self._bg)
            self.body.lift()
        except tk.TclError:
            pass

    def _on_body_configure(self, _event=None) -> None:
        # Ignore redundant <Configure> feedback when req size & child count have not changed
        try:
            n_ch = len(self.body.winfo_children())
            if self._last_size is not None and n_ch == self._last_body_children:
                vw = self.canvas.winfo_width()
                vh = self.canvas.winfo_height()
                if vw > 1 and vh > 1:
                    cw = max(vw, self.body.winfo_reqwidth())
                    ch = max(vh, self.body.winfo_reqheight())
                    if (cw, ch) == self._last_size:
                        return
        except tk.TclError:
            return
        self._schedule()

    def _schedule(self, _event=None) -> None:
        if self._pending is None:
            self._pending = self.after_idle(self._layout)

    def _layout(self) -> None:
        self._pending = None
        try:
            if not self.winfo_manager():
                return
            vw = self.canvas.winfo_width()
            vh = self.canvas.winfo_height()
            if vw <= 1 or vh <= 1:
                return
            req_w = self.body.winfo_reqwidth()
            req_h = self.body.winfo_reqheight()
            cw = max(vw, req_w)
            ch = max(vh, req_h)
            if self._last_size != (cw, ch):
                self._last_size = (cw, ch)
                self.canvas.itemconfigure(self._win_id, width=cw, height=ch)
                self.canvas.configure(scrollregion=(0, 0, cw, ch))
            if not self._hbar_shown and req_w > vw + 4:
                self._hbar_shown = True
                self.hbar.grid()
            elif self._hbar_shown and req_w <= vw:
                self._hbar_shown = False
                self.hbar.grid_remove()
                self.canvas.xview_moveto(0)
            n_ch = len(self.body.winfo_children())
            if n_ch != self._last_body_children:
                self._last_body_children = n_ch
                self._wire(self.body)
        except tk.TclError:
            pass

    def _wire(self, widget: tk.Misc) -> None:
        if isinstance(widget, (ttk.Treeview, tk.Text, tk.Listbox, tk.Canvas, ScrollablePanel)):
            return
        key = str(widget)
        if key not in self._wired:
            try:
                widget.bindtags((self._tag, *widget.bindtags()))
                self._wired.add(key)
            except tk.TclError:
                pass
        for child in widget.winfo_children():
            self._wire(child)

    def _on_wheel(self, event: tk.Event, *, steps: int | None = None, force_x: bool = False):
        horiz = force_x or bool(getattr(event, "state", 0) & 0x1)
        view = self.canvas.xview if horiz else self.canvas.yview
        if view() == (0.0, 1.0):
            return None
        if steps is None:
            steps = _scroll_delta_steps(event)
            if steps == 0:
                return None
        (self.canvas.xview_scroll if horiz else self.canvas.yview_scroll)(steps * 2, "units")
        return "break"

    def scroll_to_widget(self, widget: tk.Misc) -> None:
        """Smoothly scroll so that `widget` starts near the top of the viewport."""
        self.update_idletasks()
        try:
            y = widget.winfo_rooty() - self.body.winfo_rooty()
            total = max(1, self.body.winfo_height())
            self.canvas.yview_moveto(max(0.0, min(1.0, (y - 8) / total)))
        except tk.TclError:
            pass

    def _on_destroy(self, event: tk.Event) -> None:
        if event.widget is not self:
            return
        if self._pending is not None:
            try:
                self.after_cancel(self._pending)
            except tk.TclError:
                pass
            self._pending = None
        if self._repaint_after is not None:
            try:
                self.after_cancel(self._repaint_after)
            except tk.TclError:
                pass
            self._repaint_after = None
        for seq in ("<MouseWheel>", "<Shift-MouseWheel>", "<Button-4>", "<Button-5>"):
            try:
                self.unbind_class(self._tag, seq)
            except tk.TclError:
                pass


class SectionCard(ttk.Frame):
    """Clean visual section card with title bar and inner content frame."""

    def __init__(
        self,
        master: tk.Misc,
        title: str,
        *,
        subtitle: str = "",
        padding: tuple[int, int] = (12, 10),
    ):
        super().__init__(master, style="Section.TFrame", padding=padding)
        head = ttk.Frame(self, style="Card.TFrame")
        head.pack(fill="x", pady=(0, 8))
        ttk.Label(head, text=title, style="SectionTitle.TLabel").pack(side="left")
        if subtitle:
            ttk.Label(head, text=subtitle, style="SectionMuted.TLabel").pack(side="left", padx=(10, 0))
        self.header_right = ttk.Frame(head, style="Card.TFrame")
        self.header_right.pack(side="right")

        self.content = ttk.Frame(self, style="Card.TFrame")
        self.content.pack(fill="both", expand=True)


class ScrolledTreeview(ttk.Frame):
    """Treeview wrapped with both vertical and horizontal scrollbars."""

    def __init__(
        self,
        master: tk.Misc,
        *,
        columns: tuple[str, ...] = (),
        show: str = "tree headings",
        selectmode: str = "browse",
        style: str = "Card.TFrame",
    ):
        super().__init__(master, style=style)
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        self.tree = ttk.Treeview(self, columns=columns, show=show, selectmode=selectmode)
        self.vbar = ttk.Scrollbar(self, orient="vertical", command=self.tree.yview)
        self.hbar = ttk.Scrollbar(self, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=self.vbar.set, xscrollcommand=self.hbar.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        self.vbar.grid(row=0, column=1, sticky="ns")
        self.hbar.grid(row=1, column=0, sticky="ew")


class SegmentedBar(ttk.Frame):
    """Horizontal pill button group bound to a tk.StringVar."""

    def __init__(
        self,
        master: tk.Misc,
        variable: tk.StringVar,
        options: list[tuple[str, str]] | tuple[tuple[str, str], ...],
        *,
        command: Callable[[], None] | None = None,
        style: str = "Card.TFrame",
    ):
        super().__init__(master, style=style)
        self._var = variable
        self._cmd = command
        self._buttons: dict[str, ttk.Button] = {}
        for val, lbl in options:
            btn = ttk.Button(
                self,
                text=lbl,
                style="Pill.TButton",
                command=lambda v=val: self._select(v),
            )
            btn.pack(side="left", padx=(0, 6))
            self._buttons[val] = btn
        self._var.trace_add("write", lambda *_a: self._sync())
        self._sync()

    def _select(self, val: str) -> None:
        self._var.set(val)
        if self._cmd is not None:
            self._cmd()

    def _sync(self) -> None:
        cur = self._var.get()
        for val, btn in self._buttons.items():
            try:
                btn.configure(style="PillActive.TButton" if val == cur else "Pill.TButton")
            except tk.TclError:
                pass


class ModernTabs(ttk.Frame):
    """Uniformly aligned segmented tab container compatible with ttk.Notebook's key API.

    Automatically wraps tab buttons across multiple rows when the available width
    cannot fit all tabs on one line, so tabs are never clipped off-screen.
    """

    def __init__(self, master: tk.Misc, *, style: str = "Card.TFrame"):
        super().__init__(master, style=style)
        self._style = style
        # pack_propagate(False) + width=1 decouples tab-bar reqwidth from parent PanedWindow
        # so multi-row wrapping can NEVER oscillate pane widths.
        self._bar = ttk.Frame(self, style=style, width=1, height=36)
        self._bar.pack_propagate(False)
        self._bar.pack(fill="x")
        ttk.Separator(self, orient="horizontal").pack(fill="x")
        self._stack = ttk.Frame(self, style=style)
        self._stack.pack(fill="both", expand=True, pady=(6, 0))
        self._tabs: list[ttk.Frame] = []
        self._buttons: list[ttk.Button] = []
        self._last_layout_sig: tuple[int, tuple[tuple[int, int], ...]] | None = None
        self._last_bar_h: int = 36
        self._reflow_after: str | None = None
        self._current: int = 0
        self._bar.bind("<Configure>", self._on_bar_configure, add="+")
        self.bind("<Destroy>", self._on_destroy, add="+")

    def apply_theme(self, _palette: dict[str, str], _fonts: FontPack | None = None) -> None:
        if self._reflow_after is None:
            try:
                self._reflow_after = self.after_idle(lambda: self._run_scheduled_reflow(force=True))
            except tk.TclError:
                pass

    def _on_destroy(self, event: tk.Event) -> None:
        if event.widget is not self:
            return
        if self._reflow_after is not None:
            try:
                self.after_cancel(self._reflow_after)
            except tk.TclError:
                pass
            self._reflow_after = None

    def add(self, child: ttk.Frame, *, text: str = "") -> None:
        idx = len(self._tabs)
        self._tabs.append(child)
        btn = ttk.Button(
            self._bar,
            text=text,
            style="TabActive.TButton" if idx == 0 else "Tab.TButton",
            command=lambda i=idx: self.select(i),
        )
        self._buttons.append(btn)
        if idx == 0:
            child.pack(in_=self._stack, fill="both", expand=True)
            child.lift(self._stack)
        self._reflow_buttons(force=True)

    def _on_bar_configure(self, event: tk.Event) -> None:
        if event.width > 1 and self._reflow_after is None:
            self._reflow_after = self.after_idle(self._run_scheduled_reflow)

    def _run_scheduled_reflow(self, *, force: bool = False) -> None:
        self._reflow_after = None
        try:
            if self.winfo_exists():
                self._reflow_buttons(force=force)
        except tk.TclError:
            pass

    def _reflow_buttons(self, *, avail_width: int | None = None, force: bool = False) -> None:
        if not self._buttons:
            return
        w = avail_width if avail_width is not None else self._bar.winfo_width()
        gap_x = 6
        gap_y = 4
        row_h = max((btn.winfo_reqheight() for btn in self._buttons), default=30)
        coords: list[tuple[int, int]] = []
        if w <= 1:
            x = 0
            for btn in self._buttons:
                bw = max(btn.winfo_reqwidth(), 48)
                coords.append((x, 0))
                x += bw + gap_x
            n_rows = 1
        else:
            x = 0
            y = 0
            n_rows = 1
            for btn in self._buttons:
                bw = max(btn.winfo_reqwidth(), 48)
                if x > 0 and (x + bw > w):
                    x = 0
                    y += row_h + gap_y
                    n_rows += 1
                coords.append((x, y))
                x += bw + gap_x

        bar_h = n_rows * row_h + max(0, n_rows - 1) * gap_y + 4
        sig = (n_rows, tuple(coords))
        if not force and sig == self._last_layout_sig:
            if bar_h != self._last_bar_h:
                self._last_bar_h = bar_h
                self._bar.configure(height=bar_h)
            return
        self._last_layout_sig = sig
        self._last_bar_h = bar_h
        self._bar.configure(height=bar_h)
        for btn, (bx, by) in zip(self._buttons, coords):
            btn.place(x=bx, y=by, height=row_h)
            btn.lift()

    def tabs(self) -> tuple[str, ...]:
        return tuple(str(t) for t in self._tabs)

    def index(self, tab_id: str | int) -> int:
        if tab_id == "current":
            return self._current
        if isinstance(tab_id, int):
            return tab_id
        s = str(tab_id)
        for i, t in enumerate(self._tabs):
            if str(t) == s:
                return i
        raise tk.TclError(f"Unknown tab: {tab_id}")

    def select(self, tab_id: int | str | ttk.Frame | None = None) -> str | None:
        if tab_id is None:
            return str(self._tabs[self._current]) if self._tabs else None
        idx = self.index(tab_id)
        if not (0 <= idx < len(self._tabs)):
            return None
        target = self._tabs[idx]
        if idx == self._current and target.winfo_manager() == "pack":
            return None
        for i, t in enumerate(self._tabs):
            if i != idx and t.winfo_manager() == "pack":
                t.pack_forget()
        target.pack(in_=self._stack, fill="both", expand=True)
        target.lift(self._stack)
        self._current = idx
        for i, btn in enumerate(self._buttons):
            btn.configure(style="TabActive.TButton" if i == idx else "Tab.TButton")
        if hasattr(target, "on_shown"):
            target.on_shown()
        self.event_generate("<<NotebookTabChanged>>")
        return None
