"""item_config_ui.py - Interactive Tkinter Item.bin browser & editor frame."""
from __future__ import annotations

from pathlib import Path
import re
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk
from typing import Any

import game_assets as ga
import gamedata_bin as gb
import item_config as ic
from map_config_ui import ItemPickerDialog
from mod_ui_theme import (
    ModernTabs,
    ScrollablePanel,
    ScrolledTreeview,
    SectionCard,
    SegmentedBar,
    build_fonts,
    style_text_widget,
)

_DERIVED_ITEM_RE = re.compile(r"(＋[０-９0-9]+|_チュートリアル|_SC\d+|_SCXX|_P\d+$)")


_INTERNAL_PICKER_SKILL_RE = re.compile(r"(^SID_\[e\]|^SID_>|^SID_SC\d+|_SC\d+|^SID_テスト)")


class SkillPickerDialog(tk.Toplevel):
    """Searchable modal picker for SID_* skills with Chinese names & effect details."""

    def __init__(
        self,
        parent: tk.Misc,
        title: str,
        skills: list[tuple[str, str, str]],
        palette: dict[str, str],
        *,
        initial_value: str | None = None,
    ):
        super().__init__(parent)
        self.title(title)
        self.geometry("940x640")
        self.minsize(720, 480)
        self.configure(bg=palette["bg"])
        self.transient(parent)
        self.grab_set()
        self.result: str | None = None
        self._skills = skills
        valid_sids = {sid for sid, _zh, _sm in skills}
        self._target_sid: str | None = None
        if initial_value:
            for tok in re.split(r"[,，&]+", initial_value):
                t = tok.strip()
                if t in valid_sids:
                    self._target_sid = t
                    break
        self._initial_locate = self._target_sid is not None
        self._locate_after_id: str | None = None

        init_hide_internal = True
        if self._target_sid:
            tgt_entry = next((s for s in skills if s[0] == self._target_sid), None)
            if tgt_entry and self._is_internal_or_empty(*tgt_entry):
                init_hide_internal = False

        top = ttk.Frame(self, style="Card.TFrame", padding=12)
        top.pack(fill="x")
        r1 = ttk.Frame(top, style="Card.TFrame")
        r1.pack(fill="x")
        ttk.Label(r1, text="搜索特技名称 / 效果 / 编号:", style="Card.TLabel").pack(side="left")
        self._q = tk.StringVar()
        self._q.trace_add("write", lambda *_a: self._refresh())
        ent = ttk.Entry(r1, textvariable=self._q)
        ent.pack(side="left", fill="x", expand=True, padx=(8, 10))
        ent.focus_set()
        self._count_lbl = ttk.Label(r1, text="", style="Muted.TLabel")
        self._count_lbl.pack(side="right")

        r2 = ttk.Frame(top, style="Card.TFrame")
        r2.pack(fill="x", pady=(6, 0))
        self._hide_internal = tk.BooleanVar(value=init_hide_internal)
        ttk.Checkbutton(
            r2,
            text="隐藏内部演出([e])/无效果说明标记",
            variable=self._hide_internal,
            command=self._refresh,
        ).pack(side="left")

        wrap = ScrolledTreeview(self, columns=("summary", "sid"), show="tree headings", selectmode="browse")
        wrap.pack(fill="both", expand=True, padx=12, pady=(8, 4))
        self.tree = wrap.tree
        self.tree.heading("#0", text="特技名称", anchor="w")
        self.tree.heading("summary", text="效果与数值说明", anchor="w")
        self.tree.heading("sid", text="内部编号", anchor="w")
        self.tree.column("#0", width=190, minwidth=120)
        self.tree.column("summary", width=450, minwidth=180)
        self.tree.column("sid", width=230, minwidth=140)
        self.tree.bind("<Double-1>", lambda _e: self._accept())
        self.tree.bind("<<TreeviewSelect>>", self._on_select)

        detail_box = ttk.Frame(self, style="Card.TFrame", padding=(12, 8))
        detail_box.pack(fill="x", padx=12, pady=(0, 4))
        self._detail_lbl = ttk.Label(
            detail_box,
            text="请在上方列表中选择一个特技以查看完整效果说明",
            style="Muted.TLabel",
            wraplength=880,
            justify="left",
        )
        self._detail_lbl.pack(anchor="w")

        btns = ttk.Frame(self, style="Card.TFrame", padding=12)
        btns.pack(fill="x")
        ttk.Button(btns, text="清空", command=self._clear).pack(side="left")
        ttk.Button(btns, text="取消", command=self.destroy).pack(side="right", padx=(6, 0))
        ttk.Button(btns, text="确定", style="Accent.TButton", command=self._accept).pack(side="right")

        self._skill_by_sid = {sid: (zh, summary) for sid, zh, summary in skills}
        self._refresh()

    @staticmethod
    def _is_internal_or_empty(sid: str, zh: str, summary: str) -> bool:
        if _INTERNAL_PICKER_SKILL_RE.search(sid):
            return True
        return not summary or summary == "武器/特技内部条件标记"

    def _on_select(self, _e: tk.Event) -> None:
        sel = self.tree.selection()
        if not sel:
            return
        sid = sel[0]
        zh, summary = self._skill_by_sid.get(sid, (sid, ""))
        self._detail_lbl.configure(text=f"{zh} ({sid})：{summary or '无额外效果说明'}")

    def _cancel_pending_locate(self) -> None:
        if self._locate_after_id is not None:
            try:
                self.after_cancel(self._locate_after_id)
            except tk.TclError:
                pass
            self._locate_after_id = None

    def destroy(self) -> None:
        self._cancel_pending_locate()
        super().destroy()

    def _scroll_to_sid(self, sid: str) -> None:
        self._locate_after_id = None
        try:
            if self.winfo_exists() and self.tree.winfo_exists() and self.tree.exists(sid):
                self.tree.selection_set(sid)
                self.tree.focus(sid)
                self.tree.see(sid)
                self._on_select(tk.Event())
        except tk.TclError:
            pass

    def _refresh(self) -> None:
        self.tree.delete(*self.tree.get_children())
        q = self._q.get().strip().lower()
        hide_int = bool(self._hide_internal.get())
        filtered: list[tuple[str, str, str]] = []
        for sid, zh, summary in self._skills:
            if hide_int and self._is_internal_or_empty(sid, zh, summary):
                continue
            if q and q not in sid.lower() and q not in zh.lower() and q not in summary.lower():
                continue
            filtered.append((sid, zh, summary))

        # Prioritize entries that have real CJK names and rich effect descriptions
        filtered.sort(
            key=lambda item: (
                1 if self._is_internal_or_empty(*item) else 0,
                0 if ic._has_cjk(item[1]) else 1,
            )
        )

        target_pos: int | None = None
        if self._target_sid:
            target_pos = next((i for i, item in enumerate(filtered) if item[0] == self._target_sid), None)

        matched = len(filtered)
        limit = max(500, target_pos + 80) if (self._initial_locate and target_pos is not None) else 500
        for sid, zh, summary in filtered[:limit]:
            self.tree.insert("", "end", iid=sid, text=zh, values=(summary, sid))
        suffix = f"（仅显示前 {limit} 条）" if matched > limit else ""
        self._count_lbl.configure(text=f"{matched} 项{suffix}")

        if self._initial_locate and self._target_sid and self.tree.exists(self._target_sid):
            self._initial_locate = False
            self._scroll_to_sid(self._target_sid)
            self._cancel_pending_locate()
            self._locate_after_id = self.after(30, lambda sid=self._target_sid: self._scroll_to_sid(sid))

    def _clear(self) -> None:
        self.result = ""
        self.destroy()

    def _accept(self) -> None:
        sel = self.tree.selection()
        if not sel:
            return
        self.result = sel[0]
        self.destroy()


def _parse_code_combo(val: str) -> int:
    head = val.strip().split(" - ", 1)[0].strip()
    return int(head, 0)


def _format_code_combo(code: int, mapping: dict[int, str]) -> str:
    label = mapping.get(code)
    return f"{code} - {label}" if label else str(code)


class ItemConfigEditorFrame(ttk.Frame):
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
    ):
        super().__init__(master)
        self.p = palette
        self._set_status = status_cb
        self._on_open_skill = on_open_skill
        self._on_session_saved = on_session_saved
        self._on_romfs_change = on_romfs_change
        self.session: ic.ItemConfigSession | None = None
        self.asset_resolver = ga.GameAssetResolver(romfs_root=romfs_dir)

        self._subview = tk.StringVar(value="items")
        self._cur_item_idx: int | None = None
        self._cur_shop_group: str | None = None
        self._cur_shop_idx: int | None = None
        self._cur_lot_group: str | None = None
        self._cur_lot_idx: int | None = None
        self._cur_val_idx: int | None = None

        self._syncing_flags = False
        self._suppress_icon_trace = False
        self._rendered_rev: int = -1
        self._item_thumb_after_id: str | None = None
        self._item_thumb_queue: list[tuple[str, str, str, str, int, int, int, int]] = []
        self._item_thumb_refs: dict[str, tk.PhotoImage] = {}
        self._item_icon_photo: tk.PhotoImage | None = None
        self._item_icon_combo: ttk.Combobox | None = None
        self._raw_cache: list[tuple[str, str, str, str, bool]] = []
        self._raw_q = tk.StringVar()
        self._raw_q.trace_add("write", lambda *_a: self._filter_raw_fields())
        self._build_ui()

    def destroy(self) -> None:
        if self._item_thumb_after_id is not None:
            try:
                self.after_cancel(self._item_thumb_after_id)
            except tk.TclError:
                pass
            self._item_thumb_after_id = None
        super().destroy()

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
        if hasattr(self, "_item_icon_canvas"):
            try:
                self._item_icon_canvas.configure(
                    bg=self.p.get("canvas_bg", self.p["card"]),
                    highlightbackground=self.p["border"],
                )
            except tk.TclError:
                pass
            if self._cur_item_idx is not None:
                self._render_item_icon_preview()

    def set_session(self, session: ic.ItemConfigSession) -> None:
        self.session = session
        self._cur_item_idx = None
        self._cur_shop_group = None
        self._cur_shop_idx = None
        self._cur_lot_group = None
        self._cur_lot_idx = None
        self._cur_val_idx = None
        self._rendered_rev = -1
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

    def has_unsaved_changes(self) -> bool:
        return bool(self.session and self.session.has_unsaved_changes())

    def select_item_by_id(self, iid: str) -> bool:
        """Locate and select an item row by IID (switching to items subview and clearing filters if hidden)."""
        if not self.session or not iid:
            return False
        tbl = self.session.items_table()
        idx = next((i for i, r in enumerate(tbl.rows) if r.key == iid), None)
        if idx is None:
            return False
        if self._subview.get() != "items":
            self._subview.set("items")
            self._on_subview_change()
        tree_iid = f"I:{idx}"
        if not self.item_tree.exists(tree_iid):
            self._search_var.set("")
            self._kind_filter.set("全部")
            self._status_filter.set("全部")
            self._refresh_item_list(keep_iid=tree_iid)
        if not self.item_tree.exists(tree_iid):
            return False
        self.item_tree.selection_set(tree_iid)
        self.item_tree.focus(tree_iid)
        self.item_tree.see(tree_iid)
        self._cur_item_idx = idx
        self._populate_item_form(idx)
        return True

    # ------------------------------------------------------------------ UI Build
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
        exp = ttk.Frame(self, style="Section.TFrame", padding=(12, 8))
        exp.pack(fill="x", pady=(8, 0))
        self.dirty_lbl = ttk.Label(exp, text="未改动", style="Muted.TLabel")
        self.dirty_lbl.pack(side="left")
        ttk.Button(exp, text="导出 romfs/ Mod…", style="Accent.TButton", command=self._export_romfs).pack(side="right")
        ttk.Button(exp, text="保存补丁工程…", command=self._export_project).pack(side="right", padx=(0, 8))
        ttk.Button(exp, text="保存回当前 Mod 目录…", command=self._save_to_mod).pack(side="right", padx=(0, 8))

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
        self._item_q.trace_add("write", lambda *_a: self._refresh_item_list())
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
        core_g = ttk.Frame(combat_in, style="Card.TFrame")
        core_g.pack(fill="x")
        for idx, (fname, lbl, _ft) in enumerate(ic.CORE_WEAPON_FIELDS):
            r, c = divmod(idx, 3)
            ttk.Label(core_g, text=f"{lbl}:", style="Muted.TLabel").grid(row=r, column=c * 2, sticky="w", pady=4)
            ttk.Entry(core_g, textvariable=self._var(fname), width=7).grid(
                row=r, column=c * 2 + 1, sticky="we", padx=(4, 10), pady=4
            )
        for col_i in (1, 3, 5):
            core_g.columnconfigure(col_i, weight=1)

        # Card 3: 装备补正与熟练度
        c_bonus = SectionCard(body, "装备补正与熟练度", subtitle="持有能力补正 (s16) & 武器魔法熟练度 (u8)")
        c_bonus.pack(fill="x", pady=(0, 10))
        bonus_in = c_bonus.content

        ttk.Label(bonus_in, text="装备 / 持有能力补正 (s16)", style="CardBold.TLabel").pack(anchor="w", pady=(0, 4))
        bon_g = ttk.Frame(bonus_in, style="Card.TFrame")
        bon_g.pack(fill="x", pady=(0, 8))
        for idx, (fname, lbl) in enumerate(ic.EQUIP_BONUS_FIELDS):
            r, c = divmod(idx, 3)
            ttk.Label(bon_g, text=f"{lbl}:", style="Muted.TLabel").grid(row=r, column=c * 2, sticky="w", pady=4)
            ttk.Entry(bon_g, textvariable=self._var(fname), width=7).grid(
                row=r, column=c * 2 + 1, sticky="we", padx=(4, 10), pady=4
            )
        for col_i in (1, 3, 5):
            bon_g.columnconfigure(col_i, weight=1)

        ttk.Separator(bonus_in, orient="horizontal").pack(fill="x", pady=8)
        ttk.Label(bonus_in, text="所需武器 / 魔法熟练度 (u8)", style="CardBold.TLabel").pack(anchor="w", pady=(0, 4))
        prof_g = ttk.Frame(bonus_in, style="Card.TFrame")
        prof_g.pack(fill="x")
        for idx, (fname, lbl) in enumerate(ic.PROF_FIELDS):
            r, c = divmod(idx, 4)
            ttk.Label(prof_g, text=f"{lbl}:", style="Muted.TLabel").grid(row=r, column=c * 2, sticky="w", pady=4)
            ttk.Entry(prof_g, textvariable=self._var(fname), width=6).grid(
                row=r, column=c * 2 + 1, sticky="we", padx=(4, 8), pady=4
            )
        for col_i in (1, 3, 5, 7):
            prof_g.columnconfigure(col_i, weight=1)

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
        tab = ttk.Frame(self.i_nb, style="TFrame", padding=8)
        self.i_nb.add(tab, text="全部字段 & 关联引用")

        pw = ttk.PanedWindow(tab, orient="vertical")
        pw.pack(fill="both", expand=True)

        ref_card = SectionCard(pw, "跨表关联引用", subtitle="商店 / 抽奖池 / 炼成 / 修理 / 转换")
        pw.add(ref_card, weight=1)
        ref_in = ref_card.content
        ref_in.columnconfigure(0, weight=1)
        ref_in.rowconfigure(0, weight=1)
        fonts = build_fonts()
        self.ref_text = tk.Text(ref_in, height=5, width=20, wrap="word")
        style_text_widget(self.ref_text, self.p, fonts.small)
        rsb = ttk.Scrollbar(ref_in, orient="vertical", command=self.ref_text.yview)
        self.ref_text.configure(yscrollcommand=rsb.set)
        self.ref_text.grid(row=0, column=0, sticky="nsew")
        rsb.grid(row=0, column=1, sticky="ns")

        fld_card = SectionCard(pw, "全部原始字段", subtitle="支持按字段名或数值过滤")
        pw.add(fld_card, weight=3)
        fld_in = fld_card.content

        fbar = ttk.Frame(fld_in, style="Card.TFrame")
        fbar.pack(fill="x", pady=(0, 6))
        ttk.Label(fbar, text="过滤字段:", style="Muted.TLabel").pack(side="left")
        ttk.Entry(fbar, textvariable=self._raw_q).pack(side="left", fill="x", expand=True, padx=(6, 0))

        raw_wrap = ScrolledTreeview(
            fld_in, columns=("ftype", "vanilla", "current"), show="tree headings", selectmode="browse"
        )
        raw_wrap.pack(fill="both", expand=True)
        self.raw_field_tree = raw_wrap.tree
        self.raw_field_tree.heading("#0", text="字段名", anchor="w")
        self.raw_field_tree.heading("ftype", text="类型", anchor="w")
        self.raw_field_tree.heading("vanilla", text="原版值", anchor="w")
        self.raw_field_tree.heading("current", text="当前值", anchor="w")
        self.raw_field_tree.column("#0", width=180, minwidth=120)
        self.raw_field_tree.column("ftype", width=78, minwidth=60, stretch=False)
        self.raw_field_tree.column("vanilla", width=220, minwidth=120)
        self.raw_field_tree.column("current", width=240, minwidth=140)
        self.raw_field_tree.tag_configure("changed", foreground=self.p["modified"])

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
        picked = filedialog.askdirectory(
            title="选择游戏完整 RomFS 目录（含 Layout/Textures/Icon_Item.arc.zst 等）",
            parent=self,
        )
        if not picked:
            return
        self.set_romfs_dir(Path(picked))
        self._set_status(f"已设置素材 RomFS: {picked}")

    def _refresh_item_icon_combo_values(self) -> None:
        if self._item_icon_combo is None:
            return
        names = self.asset_resolver.list_arc_texture_names(ga.ICON_ITEM_ARC_REL)
        self._item_icon_combo.configure(values=names)

    def _draw_icon_checkerboard(self, canvas: tk.Canvas, w: int = 48, h: int = 48, cell: int = 8) -> None:
        canvas.delete("all")
        bg = self.p.get("raised", self.p.get("canvas_bg", self.p["card"]))
        canvas.create_rectangle(0, 0, w, h, fill=bg, outline="")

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

        self._draw_icon_checkerboard(self._item_icon_canvas, 48, 48)
        res = self.asset_resolver.load_item_icon(
            row.key, icon_name=icon_name, kind=kind, use=use, category=cat, rarity=rarity
        )
        if res is not None and res.pil_image is not None:
            photo = ga.pil_to_tk_photo(res.pil_image, 42, 42)
            self._item_icon_photo = photo
            self._item_icon_canvas.create_image(24, 24, image=photo, anchor="center")
            if res.match_mode == "explicit_fallback":
                self._item_icon_meta_lbl.configure(
                    text=f"⚠ 指定图标「{res.missing_explicit}」不存在，当前显示默认图标: {res.note} ({res.width}×{res.height})",
                    foreground=self.p["modified"],
                )
            else:
                src_tag = "显式指定" if res.match_mode == "explicit" else "按分类自动映射"
                self._item_icon_meta_lbl.configure(
                    text=f"游戏内图标: {res.note} ({res.width}×{res.height} · {src_tag} · {res.source_label})",
                    foreground=self.p["muted"],
                )
        else:
            self._item_icon_photo = None
            self._item_icon_canvas.create_text(24, 24, text="—", fill=self.p["faint"])
            if not ga.can_decode_bntx():
                self._item_icon_meta_lbl.configure(
                    text=f"游戏内图标: 缺少解码库 ({', '.join(ga.missing_decode_deps())})",
                    foreground=self.p["muted"],
                )
            elif not self.asset_resolver.list_arc_texture_names(ga.ICON_ITEM_ARC_REL):
                self._item_icon_meta_lbl.configure(
                    text="游戏内图标: 未找到 Icon_Item.arc.zst（可点右侧「指定 RomFS…」）",
                    foreground=self.p["muted"],
                )
            elif icon_name:
                self._item_icon_meta_lbl.configure(
                    text=f"⚠ 指定图标「{icon_name}」不存在且无默认回退图标",
                    foreground=self.p["danger"],
                )
            else:
                self._item_icon_meta_lbl.configure(
                    text=f"游戏内图标: 无匹配贴图 ({row.key})",
                    foreground=self.p["muted"],
                )

    def _load_item_tree_thumb(
        self, iid_key: str, icon_name: str, kind: int, use: int, cat: int, rarity: int
    ) -> tk.PhotoImage | None:
        tex = self.asset_resolver.resolve_item_icon_name(
            iid_key, icon_name=icon_name, kind=kind, use=use, category=cat, rarity=rarity
        )
        if not tex:
            return None
        if tex in self._item_thumb_refs:
            return self._item_thumb_refs[tex]
        img = self.asset_resolver.load_item_icon_tk(
            iid_key, icon_name=icon_name, kind=kind, use=use, category=cat, rarity=rarity, size=20
        )
        if img is not None:
            self._item_thumb_refs[tex] = img
        return img

    def _hydrate_item_thumbs_step(self) -> None:
        self._item_thumb_after_id = None
        if not self.session or not self._item_thumb_queue:
            return
        batch = self._item_thumb_queue[:32]
        del self._item_thumb_queue[:32]
        for tree_iid, disp_name, iid_key, icon_name, kind, use, cat, rarity in batch:
            if not self.item_tree.exists(tree_iid):
                continue
            thumb = self._load_item_tree_thumb(iid_key, icon_name, kind, use, cat, rarity)
            if thumb is not None:
                try:
                    self.item_tree.item(tree_iid, image=thumb, text=f" {disp_name}")
                except tk.TclError:
                    pass
        if self._item_thumb_queue:
            self._item_thumb_after_id = self.after(14, self._hydrate_item_thumbs_step)

    # ------------------------------------------------------------------ Items Refresh & Actions
    def _refresh_item_list(self, keep_iid: str | None = None) -> None:
        if self._item_thumb_after_id is not None:
            try:
                self.after_cancel(self._item_thumb_after_id)
            except tk.TclError:
                pass
            self._item_thumb_after_id = None
        self._item_thumb_queue.clear()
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
            self.item_tree.selection_set(keep_iid)
            self.item_tree.see(keep_iid)
        if pending_thumbs:
            self._item_thumb_queue = pending_thumbs
            self._item_thumb_after_id = self.after(14, self._hydrate_item_thumbs_step)

    def _on_item_select(self, _e=None) -> None:
        sel = self.item_tree.selection()
        if not sel or not self.session:
            return
        idx = int(sel[0][2:])
        if idx == self._cur_item_idx:
            return
        self._cur_item_idx = idx
        self._populate_item_form(idx)

    def _populate_item_form(self, idx: int) -> None:
        if not self.session:
            return
        tbl = self.session.items_table()
        row = tbl.rows[idx]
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
        self._populate_linked_entity_tab(row)

        # Cross-references
        refs = self.session.find_item_references(row.key)
        lines = []
        if refs["shops"]:
            lines.append("【商店出售/兑换】 " + "；".join(refs["shops"][:12]))
        if refs["lotteries"]:
            lines.append("【抽奖池】 " + "；".join(refs["lotteries"][:12]))
        if refs["forge_from"]:
            lines.append("【炼成来源】 " + "；".join(refs["forge_from"]))
        if refs["repair_for"]:
            lines.append("【作为修理素材】 " + "；".join(refs["repair_for"][:10]))
        if refs["convert_from"]:
            lines.append("【转换来源】 " + "；".join(refs["convert_from"]))
        self.ref_text.delete("1.0", "end")
        self.ref_text.insert("1.0", "\n".join(lines) if lines else "无其他表引用记录")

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

    def _filter_raw_fields(self) -> None:
        self.raw_field_tree.delete(*self.raw_field_tree.get_children())
        q = self._raw_q.get().strip().lower()
        for flabel, ftype, vv, cv, changed in self._raw_cache:
            if q and q not in flabel.lower() and q not in vv.lower() and q not in cv.lower():
                continue
            self.raw_field_tree.insert(
                "", "end", text=flabel,
                values=(ftype, vv, cv),
                tags=("changed",) if changed else (),
            )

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

    def _populate_linked_entity_tab(self, row: gb.Row) -> None:
        if not self.session:
            return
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

    def _apply_legion_edit(self) -> None:
        if not self.session or not self._cur_legion_lid:
            return
        try:
            updates = {k: var.get() for k, var in self._legion_vars.items()}
            self.session.update_legion_row(self._cur_legion_lid, updates)
        except Exception as exc:
            messagebox.showerror("保存军团修改失败", str(exc))
            return
        if self._cur_item_idx is not None:
            self._populate_linked_entity_tab(self.session.items_table().rows[self._cur_item_idx])
        self._update_dirty_lbl()
        self._set_status(f"已更新关联军团 {self._cur_legion_lid} (Legion.bin)")

    def _apply_art_edit(self) -> None:
        if not self.session or not self._cur_art_sid:
            messagebox.showinfo("提示", "当前道具没有可编辑的专属战技 (使用スキル)。")
            return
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
            self.session.update_skill_row(self._cur_art_sid, updates)
        except Exception as exc:
            messagebox.showerror("保存战技修改失败", str(exc))
            return
        if self._cur_item_idx is not None:
            self._populate_item_form(self._cur_item_idx)
        self._update_dirty_lbl()
        self._set_status(f"已更新专属战技 {self._cur_art_sid} (Skill.bin)")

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
        self.session.update_skill_row(self._cur_art_sid, {"引数１": 0, "比較": 0})
        if self._cur_item_idx is not None:
            self._populate_item_form(self._cur_item_idx)
        self._update_dirty_lbl()
        self._set_status(f"已解除 {self._cur_art_sid} 的纹章限制")

    def _toggle_creator_range(self) -> None:
        if not self.session:
            return
        cr = self.session.find_editable_skill_row("SID_G0_TH_WeaponEffect_CreatorRange")
        if cr is None:
            return
        currently_locked = int(cr.values.get("引数１", 0) or 0) != 0
        self.session.set_creator_range_unlocked(currently_locked)
        if self._cur_item_idx is not None:
            self._populate_item_form(self._cur_item_idx)
        self._update_dirty_lbl()
        self._set_status("已" + ("解锁" if currently_locked else "恢复") + "天帝剑无纹章 1～2 格射程")

    def _toggle_recoil(self) -> None:
        if not self.session or self._cur_item_idx is None:
            return
        row = self.session.items_table().rows[self._cur_item_idx]
        has_recoil = "SID_G0_TH_WeaponEffect_RelicRecoil" in (row.values.get("装備スキル", []) or [])
        self.session.set_item_recoil_enabled(self._cur_item_idx, not has_recoil)
        self._populate_item_form(self._cur_item_idx)
        self._refresh_item_list(keep_iid=f"I:{self._cur_item_idx}")
        self._update_dirty_lbl()
        self._set_status("已" + ("移除" if has_recoil else "恢复") + "无纹章遗产反噬 (-10HP)")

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

    def _apply_item_edit(self) -> None:
        if not self.session or self._cur_item_idx is None:
            return
        idx = self._cur_item_idx
        try:
            updates = self._collect_item_form_updates()
            n_lbl = updates.get("名前", "")
            h_lbl = updates.get("ヘルプ", "")
            name_zh = self._name_zh_var.get().strip() if n_lbl else None
            help_zh = self._help_zh_text.get("1.0", "end-1c").strip() if h_lbl else None
            self.session.update_item_row(idx, updates, name_zh=name_zh, help_zh=help_zh)
        except Exception as exc:
            messagebox.showerror("保存道具字段失败", str(exc))
            return

        self._refresh_item_list(keep_iid=f"I:{idx}")
        self._populate_item_form(idx)
        self._update_dirty_lbl()
        row = self.session.items_table().rows[idx]
        self._set_status(f"已更新道具 {row.key}")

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
                new_name_label=name_lbl, new_name_zh=new_zh or "",
            )
        except Exception as exc:
            messagebox.showerror("复制失败", str(exc))
            return
        self._cur_item_idx = new_idx
        self._refresh_item_list(keep_iid=f"I:{new_idx}")
        self._populate_item_form(new_idx)
        self._update_dirty_lbl()
        self._set_status(f"已克隆创建新道具 {new_key}")

    def _revert_item(self, to_vanilla: bool) -> None:
        if not self.session or self._cur_item_idx is None:
            return
        ok = self.session.revert_item_row(self._cur_item_idx, to_vanilla=to_vanilla)
        if not ok:
            messagebox.showinfo("提示", "该条目在目标基线中不存在，无法恢复。")
            return
        self._refresh_item_list(keep_iid=f"I:{self._cur_item_idx}")
        self._populate_item_form(self._cur_item_idx)
        self._update_dirty_lbl()
        self._set_status("已恢复该道具数值")

    def _delete_item(self) -> None:
        if not self.session or self._cur_item_idx is None:
            return
        row = self.session.items_table().rows[self._cur_item_idx]
        if not messagebox.askyesno("确认删除", f"确认从当前 Item.bin 删除新增道具 {row.key}？"):
            return
        try:
            self.session.delete_added_item_row(self._cur_item_idx)
        except Exception as exc:
            messagebox.showerror("无法删除", str(exc))
            return
        self._cur_item_idx = None
        self._refresh_item_list()
        self._update_dirty_lbl()
        self._set_status(f"已删除 {row.key}")

    # ------------------------------------------------------------------ Shops Actions
    def _refresh_shop_groups(self) -> None:
        self.shop_grp_tree.delete(*self.shop_grp_tree.get_children())
        if not self.session:
            return
        tbl = self.session.shops_table()
        if not tbl:
            return
        q = self._shop_q.get().strip().lower()
        for g in tbl.groups:
            g_lbl = self.session.shop_group_label(g.name)
            if q:
                in_grp = q in g.name.lower() or q in g_lbl.lower() or any(
                    q in str(r.values.get("アイテム", "")).lower()
                    or q in self.session.item_name(str(r.values.get("アイテム", ""))).lower()
                    for r in g.rows
                )
                if not in_grp:
                    continue
            self.shop_grp_tree.insert("", "end", iid=g.name, text=g_lbl, values=(len(g.rows),))

    def _on_shop_group_select(self, _e=None) -> None:
        sel = self.shop_grp_tree.selection()
        if not sel or not self.session:
            return
        self._cur_shop_group = sel[0]
        self._cur_shop_idx = None
        self._refresh_shop_items()

    def _refresh_shop_items(self) -> None:
        self.shop_item_tree.delete(*self.shop_item_tree.get_children())
        if not self.session or not self._cur_shop_group:
            return
        tbl = self.session.shops_table()
        grp = next((g for g in tbl.groups if g.name == self._cur_shop_group), None) if tbl else None
        if not grp:
            return
        self.shop_grp_lbl.configure(text=f"{self.session.shop_group_label(grp.name)} · 共 {len(grp.rows)} 件商品")
        for i, r in enumerate(grp.rows):
            iid = str(r.values.get("アイテム", ""))
            zh = self.session.item_name(iid) or iid
            self.shop_item_tree.insert(
                "", "end", iid=f"S:{i}", text=zh,
                values=(r.values.get("値段", 0), r.values.get("在庫数", 0), iid),
            )

    def _on_shop_item_select(self, _e=None) -> None:
        sel = self.shop_item_tree.selection()
        if not sel or not self.session or not self._cur_shop_group:
            return
        idx = int(sel[0][2:])
        self._cur_shop_idx = idx
        grp = next(g for g in self.session.shops_table().groups if g.name == self._cur_shop_group)
        r = grp.rows[idx]
        iid = str(r.values.get("アイテム", ""))
        self.s_title.configure(text=f"{self.session.shop_group_label(grp.name)}[{idx}] · {self.session.item_name(iid)}")
        for k, var in self.s_vars.items():
            v = r.values.get(k, "")
            var.set(", ".join(str(x) for x in v) if isinstance(v, list) else str(v))
        self.s_item_lbl.configure(text=self.session.item_name(iid))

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

    def _apply_shop_edit(self) -> None:
        if not self.session or not self._cur_shop_group or self._cur_shop_idx is None:
            return
        try:
            vals = {k: var.get() for k, var in self.s_vars.items()}
            self.session.update_shop_row(self._cur_shop_group, self._cur_shop_idx, vals)
        except Exception as exc:
            messagebox.showerror("商店编辑失败", str(exc))
            return
        keep = f"S:{self._cur_shop_idx}"
        self._refresh_shop_items()
        if self.shop_item_tree.exists(keep):
            self.shop_item_tree.selection_set(keep)
        self._update_dirty_lbl()
        self._set_status(f"已更新商店 {self._cur_shop_group}[{self._cur_shop_idx}]")

    def _add_shop_item(self) -> None:
        if not self.session or not self._cur_shop_group:
            return
        dlg = ItemPickerDialog(self, f"添加到 {self._cur_shop_group}", self.session.item_picker_entries(), self.p)
        self.wait_window(dlg)
        if not dlg.result:
            return
        idx = self.session.add_shop_row(self._cur_shop_group, dlg.result)
        self._refresh_shop_items()
        self._refresh_shop_groups()
        self.shop_item_tree.selection_set(f"S:{idx}")
        self._on_shop_item_select()
        self._update_dirty_lbl()

    def _remove_shop_item(self) -> None:
        if not self.session or not self._cur_shop_group or self._cur_shop_idx is None:
            return
        self.session.remove_shop_row(self._cur_shop_group, self._cur_shop_idx)
        self._cur_shop_idx = None
        self._refresh_shop_items()
        self._refresh_shop_groups()
        self._update_dirty_lbl()

    # ------------------------------------------------------------------ Lottery Actions
    def _refresh_lottery_groups(self) -> None:
        self.lot_grp_tree.delete(*self.lot_grp_tree.get_children())
        if not self.session:
            return
        tbl = self.session.lottery_table()
        if not tbl:
            return
        q = self._lot_q.get().strip().lower()
        for g in tbl.groups:
            g_lbl = self.session.lottery_group_label(g.name)
            if q:
                in_grp = q in g.name.lower() or q in g_lbl.lower() or any(
                    q in str(r.values.get("アイテム", "")).lower()
                    or q in self.session.item_name(str(r.values.get("アイテム", ""))).lower()
                    for r in g.rows
                )
                if not in_grp:
                    continue
            self.lot_grp_tree.insert("", "end", iid=g.name, text=g_lbl, values=(len(g.rows),))

    def _on_lottery_group_select(self, _e=None) -> None:
        sel = self.lot_grp_tree.selection()
        if not sel or not self.session:
            return
        self._cur_lot_group = sel[0]
        self._cur_lot_idx = None
        self._refresh_lottery_items()

    def _refresh_lottery_items(self) -> None:
        self.lot_item_tree.delete(*self.lot_item_tree.get_children())
        if not self.session or not self._cur_lot_group:
            return
        tbl = self.session.lottery_table()
        grp = next((g for g in tbl.groups if g.name == self._cur_lot_group), None) if tbl else None
        if not grp:
            return
        self.lot_grp_lbl.configure(text=f"{self.session.lottery_group_label(grp.name)} · 共 {len(grp.rows)} 条")
        for i, r in enumerate(grp.rows):
            iid = str(r.values.get("アイテム", ""))
            zh = self.session.item_name(iid) or iid
            cond = ", ".join(r.values.get("条件", []))
            self.lot_item_tree.insert(
                "", "end", iid=f"L:{i}", text=zh,
                values=(r.values.get("比重", 0), iid, cond),
            )

    def _on_lottery_item_select(self, _e=None) -> None:
        sel = self.lot_item_tree.selection()
        if not sel or not self.session or not self._cur_lot_group:
            return
        idx = int(sel[0][2:])
        self._cur_lot_idx = idx
        grp = next(g for g in self.session.lottery_table().groups if g.name == self._cur_lot_group)
        r = grp.rows[idx]
        iid = str(r.values.get("アイテム", ""))
        self.l_title.configure(text=f"{self.session.lottery_group_label(grp.name)}[{idx}] · {self.session.item_name(iid)}")
        self.l_vars["アイテム"].set(iid)
        self.l_vars["比重"].set(str(r.values.get("比重", 0)))
        self.l_vars["条件"].set(", ".join(r.values.get("条件", [])))
        self.l_item_lbl.configure(text=self.session.item_name(iid))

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

    def _apply_lottery_edit(self) -> None:
        if not self.session or not self._cur_lot_group or self._cur_lot_idx is None:
            return
        try:
            vals = {k: var.get() for k, var in self.l_vars.items()}
            self.session.update_lottery_row(self._cur_lot_group, self._cur_lot_idx, vals)
        except Exception as exc:
            messagebox.showerror("抽奖池编辑失败", str(exc))
            return
        keep = f"L:{self._cur_lot_idx}"
        self._refresh_lottery_items()
        if self.lot_item_tree.exists(keep):
            self.lot_item_tree.selection_set(keep)
        self._update_dirty_lbl()
        self._set_status(f"已更新抽奖池 {self._cur_lot_group}[{self._cur_lot_idx}]")

    def _add_lottery_item(self) -> None:
        if not self.session or not self._cur_lot_group:
            return
        dlg = ItemPickerDialog(self, f"添加到 {self._cur_lot_group}", self.session.item_picker_entries(), self.p)
        self.wait_window(dlg)
        if not dlg.result:
            return
        idx = self.session.add_lottery_row(self._cur_lot_group, dlg.result)
        self._refresh_lottery_items()
        self._refresh_lottery_groups()
        self.lot_item_tree.selection_set(f"L:{idx}")
        self._on_lottery_item_select()
        self._update_dirty_lbl()

    def _remove_lottery_item(self) -> None:
        if not self.session or not self._cur_lot_group or self._cur_lot_idx is None:
            return
        self.session.remove_lottery_row(self._cur_lot_group, self._cur_lot_idx)
        self._cur_lot_idx = None
        self._refresh_lottery_items()
        self._refresh_lottery_groups()
        self._update_dirty_lbl()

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

    def _apply_val_edit(self) -> None:
        if not self.session or self._cur_val_idx is None:
            return
        try:
            self.session.update_value_row(self._cur_val_idx, int(self.v_req.get()), int(self.v_scrap.get()))
        except Exception as exc:
            messagebox.showerror("修改失败", str(exc))
            return
        keep = f"V:{self._cur_val_idx}"
        self._refresh_value_and_category()
        if self.val_tree.exists(keep):
            self.val_tree.selection_set(keep)
        self._update_dirty_lbl()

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
        if not self.session:
            return
        if self.session.mod_data_root is None:
            messagebox.showinfo("提示", "当前未加载 Mod 目录，请使用「导出 romfs/ Mod…」。")
            return
        target = self.session.mod_data_root
        g0_note = "\n（将同步更新 Item.bin.plan、resources.bin 与 resource-manifest.json，并自动生成 .bak 备份）" if self.session.is_g0_mod() else "\n（将自动生成 .bak 备份）"
        if not messagebox.askyesno("确认保存回 Mod 目录", f"将保存修改到：\n{target}{g0_note}"):
            return
        try:
            res = self.session.save_to_mod_dir()
        except Exception as exc:
            messagebox.showerror("保存失败", str(exc))
            return
        self._refresh_item_list(keep_iid=f"I:{self._cur_item_idx}" if self._cur_item_idx is not None else None)
        self._update_dirty_lbl()
        if self._on_session_saved:
            self._on_session_saved()
        self._set_status(f"已保存到 {target}")
        messagebox.showinfo(
            "保存成功",
            "已保存文件：\n" + "\n".join(res["files"]) + (
                "\n已同步更新 G0 .plan 与 SHA256 校验。" if res.get("g0_synced") else ""
            ),
        )

    def _export_project(self) -> None:
        if not self.session:
            return
        dest = filedialog.askdirectory(title="选择补丁工程保存目录")
        if not dest:
            return
        try:
            manifest = self.session.export_project(Path(dest))
        except Exception as exc:
            self._set_status(f"导出补丁工程失败：{exc}")
            messagebox.showerror("导出补丁工程失败", str(exc), parent=self)
            return
        self._set_status(f"已导出补丁工程 -> {dest}")
        messagebox.showinfo(
            "导出成功",
            f"已生成补丁工程：\nGameData 补丁：{manifest['gamedata_patches']}\nMsg 补丁：{manifest['msg_patches']}",
            parent=self,
        )

    def _export_romfs(self) -> None:
        if not self.session:
            return
        dest = filedialog.askdirectory(title="选择导出 romfs/ Mod 目录")
        if not dest:
            return
        out_dir = Path(dest)
        if out_dir.name != "romfs":
            out_dir = out_dir / "romfs"
        try:
            counts = self.session.export_romfs(out_dir, include_base_mod=False)
        except Exception as exc:
            self._set_status(f"导出 romfs Mod 失败：{exc}")
            messagebox.showerror("导出 romfs Mod 失败", str(exc), parent=self)
            return
        self._set_status(f"已导出 romfs Mod -> {out_dir}")
        messagebox.showinfo(
            "导出成功",
            f"已导出到：{out_dir}\nGameData：{counts['gamedata']} 个\nMsg：{counts['msg']} 个",
            parent=self,
        )
