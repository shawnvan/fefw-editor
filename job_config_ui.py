"""job_config_ui.py - Tkinter UI panel for the FEFW Job (兵种与转职) editor.

Phase 1 scope:
- Left job browser with Chinese/Japanese/JID search and multi-dimensional filters
  (defaults to hiding dismount and enemy/placeholder classes).
- Right 7-tab editor: 基础信息, 能力与成长, 武器与资质, 技能与战技, 转职与限制,
  坐骑与移动, 全部字段与引用.
- Full MSBT text editing with shared-label warnings and independent key forking.
- Cross-editor jumps to Skill, Item, and Person editors, plus live sync callbacks.
- Reserved icon slot (via GameAssetResolver.load_job_icon) and inferred-field labels.
- No new-job cloning UI in Phase 1 (deferred to Phase 3 after runtime verification).
"""
from __future__ import annotations

import json
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk
from typing import Any, Callable

import g0_plan
import game_assets as ga
from item_config_ui import SkillPickerDialog
import job_config as jc
from map_config_ui import ItemPickerDialog
from mod_ui_theme import ModernTabs, ScrollablePanel, ScrolledTreeview, SectionCard, style_text_widget
from person_config_ui import JobPickerDialog


def _fmt_short(val: Any) -> str:
    if val is None:
        return "—"
    if isinstance(val, list):
        return json.dumps(val, ensure_ascii=False)
    return str(val)


class _SimpleListPickerDialog(tk.Toplevel):
    """Generic searchable picker for PID_* characters or JID_* jobs."""

    def __init__(
        self,
        parent: tk.Misc,
        title: str,
        entries: list[tuple[str, str]],
        palette: dict[str, str],
    ) -> None:
        super().__init__(parent)
        self.title(title)
        self.geometry("620x480")
        self.minsize(480, 360)
        self.configure(bg=palette["bg"])
        self.transient(parent)
        self.grab_set()
        self.result: str | None = None
        self._entries = entries

        top = ttk.Frame(self, style="Card.TFrame", padding=10)
        top.pack(fill="x")
        ttk.Label(top, text="搜索名称 / ID:", style="Card.TLabel").pack(side="left")
        self._q = tk.StringVar()
        self._q.trace_add("write", lambda *_a: self._refresh())
        ent = ttk.Entry(top, textvariable=self._q)
        ent.pack(side="left", fill="x", expand=True, padx=(8, 0))
        ent.focus_set()

        wrap = ScrolledTreeview(self, columns=("id",), show="tree headings", selectmode="browse")
        wrap.pack(fill="both", expand=True, padx=10, pady=(0, 8))
        self.tree = wrap.tree
        self.tree.heading("#0", text="名称", anchor="w")
        self.tree.heading("id", text="内部编号", anchor="w")
        self.tree.column("#0", width=260, minwidth=140)
        self.tree.column("id", width=260, minwidth=140)
        self.tree.bind("<Double-1>", lambda _e: self._confirm())

        btns = ttk.Frame(self, style="Card.TFrame", padding=(10, 6))
        btns.pack(fill="x")
        ttk.Button(btns, text="取消", command=self.destroy).pack(side="right", padx=(6, 0))
        ttk.Button(btns, text="确定", style="Accent.TButton", command=self._confirm).pack(side="right")

        self._refresh()

    def _refresh(self) -> None:
        q = self._q.get().strip().lower()
        self.tree.delete(*self.tree.get_children())
        for key, name in self._entries:
            if q and q not in f"{name} {key}".lower():
                continue
            self.tree.insert("", "end", iid=key, text=name, values=(key,))

    def _confirm(self) -> None:
        sel = self.tree.selection()
        if not sel:
            return
        self.result = sel[0]
        self.destroy()


class _ConditionGroupDialog(tk.Toplevel):
    """Dropdown-based editor for one CC必要条件 / CC秘匿条件 group (no free-text input)."""

    def __init__(
        self,
        parent: tk.Misc,
        title: str,
        options: list[tuple[str, str, str]],
        label_fn: Callable[[str], str],
        palette: dict[str, str],
        *,
        initial_items: list[str] | None = None,
        allow_empty: bool = False,
    ) -> None:
        super().__init__(parent)
        self.title(title)
        self.geometry("640x430")
        self.minsize(520, 360)
        self.configure(bg=palette["bg"])
        self.transient(parent)
        self.grab_set()
        self.result: list[str] | None = None
        self._options = options
        self._label_fn = label_fn
        self._allow_empty = allow_empty
        self._items: list[str] = list(initial_items or [])
        self._display_to_token: dict[str, str] = {}

        # Current items in this condition group
        top = ttk.Frame(self, style="Card.TFrame", padding=(12, 10))
        top.pack(fill="both", expand=True)
        ttk.Label(top, text="当前条件组内的条件项（下拉选择添加，不可自由输入）:", style="Card.TLabel").pack(anchor="w", pady=(0, 6))

        wrap = ScrolledTreeview(top, columns=("raw",), show="tree headings", selectmode="browse")
        wrap.pack(fill="both", expand=True)
        self.tree = wrap.tree
        self.tree.configure(height=6)
        self.tree.heading("#0", text="中文含义", anchor="w")
        self.tree.heading("raw", text="原始条件标记", anchor="w")
        self.tree.column("#0", width=250, minwidth=150)
        self.tree.column("raw", width=260, minwidth=150)

        item_ops = ttk.Frame(top, style="Card.TFrame")
        item_ops.pack(fill="x", pady=(6, 10))
        ttk.Button(item_ops, text="↑ 上移", style="Small.TButton", command=lambda: self._move(-1)).pack(side="left", padx=(0, 4))
        ttk.Button(item_ops, text="↓ 下移", style="Small.TButton", command=lambda: self._move(1)).pack(side="left", padx=(0, 8))
        ttk.Button(item_ops, text="移除选中", style="Small.TButton", command=self._remove_selected).pack(side="left")
        self._hint_lbl = ttk.Label(
            item_ops,
            text="清空全部条件项并确定将删除该条件组" if allow_empty else "请至少选择 1 项条件",
            style="Muted.TLabel",
        )
        self._hint_lbl.pack(side="right")

        # Readonly dropdown selector bar
        add_box = ttk.Frame(top, style="Card.TFrame")
        add_box.pack(fill="x", pady=(0, 6))
        cats_present: list[str] = ["全部"]
        for _tok, _zh, cat in options:
            if cat not in cats_present:
                cats_present.append(cat)
        ttk.Label(add_box, text="分类:", style="Muted.TLabel").pack(side="left")
        self._cat_var = tk.StringVar(value="全部")
        self.cat_cb = ttk.Combobox(add_box, textvariable=self._cat_var, state="readonly", width=10, values=cats_present)
        self.cat_cb.pack(side="left", padx=(4, 8))
        self.cat_cb.bind("<<ComboboxSelected>>", lambda _e: self._refresh_dropdown())

        ttk.Label(add_box, text="条件:", style="Muted.TLabel").pack(side="left")
        self._choice_var = tk.StringVar()
        self.choice_cb = ttk.Combobox(add_box, textvariable=self._choice_var, state="readonly")
        self.choice_cb.pack(side="left", fill="x", expand=True, padx=(4, 6))
        ttk.Button(add_box, text="+ 添加", style="Accent.TButton", command=self._add_selected).pack(side="left")

        btns = ttk.Frame(self, style="Card.TFrame", padding=(12, 8))
        btns.pack(fill="x")
        ttk.Button(btns, text="取消", command=self.destroy).pack(side="right", padx=(6, 0))
        ttk.Button(btns, text="确定", style="Accent.TButton", command=self._confirm).pack(side="right")

        self._refresh_dropdown()
        self._refresh_tree()

    def _fmt_option(self, tok: str, zh: str) -> str:
        return f"{zh} ({tok})" if zh and zh != tok else tok

    def _refresh_dropdown(self) -> None:
        want_cat = self._cat_var.get()
        self._display_to_token.clear()
        vals: list[str] = []
        for tok, zh, cat in self._options:
            if want_cat != "全部" and cat != want_cat:
                continue
            disp = self._fmt_option(tok, zh)
            self._display_to_token[disp] = tok
            vals.append(disp)
        self.choice_cb.configure(values=vals)
        if vals:
            self._choice_var.set(vals[0])
        else:
            self._choice_var.set("")

    def _refresh_tree(self) -> None:
        self.tree.delete(*self.tree.get_children())
        for idx, tok in enumerate(self._items):
            zh = self._label_fn(tok)
            self.tree.insert("", "end", iid=f"CI:{idx}", text=zh, values=(tok,))

    def _add_selected(self) -> None:
        tok = self._display_to_token.get(self._choice_var.get(), "")
        if not tok:
            return
        if tok not in self._items:
            self._items.append(tok)
            self._refresh_tree()
            self.tree.selection_set(f"CI:{len(self._items) - 1}")

    def _remove_selected(self) -> None:
        sel = self.tree.selection()
        if not sel:
            return
        idx = int(sel[0].split(":")[1])
        if 0 <= idx < len(self._items):
            self._items.pop(idx)
            self._refresh_tree()

    def _move(self, delta: int) -> None:
        sel = self.tree.selection()
        if not sel:
            return
        idx = int(sel[0].split(":")[1])
        ni = idx + delta
        if 0 <= idx < len(self._items) and 0 <= ni < len(self._items):
            self._items[idx], self._items[ni] = self._items[ni], self._items[idx]
            self._refresh_tree()
            self.tree.selection_set(f"CI:{ni}")

    def _confirm(self) -> None:
        if not self._items and not self._allow_empty:
            # Convenience: if user picked a condition in the dropdown and clicked OK directly, include it
            tok = self._display_to_token.get(self._choice_var.get(), "")
            if tok:
                self._items.append(tok)
            else:
                return
        self.result = list(self._items)
        self.destroy()


class JobConfigEditorFrame(ttk.Frame):
    """Main Tkinter editor panel for `Job.bin` & `Job.msbt.zst`."""

    def __init__(
        self,
        parent: tk.Misc,
        palette: dict[str, str],
        set_status: Callable[[str], None],
        *,
        on_open_skill: Callable[[str], None] | None = None,
        on_open_item: Callable[[str], None] | None = None,
        on_open_person: Callable[[str], None] | None = None,
        on_job_changed: Callable[[], None] | None = None,
        romfs_dir: Path | None = None,
    ) -> None:
        super().__init__(parent)
        self.p = palette
        self._set_status = set_status
        self._on_open_skill = on_open_skill
        self._on_open_item = on_open_item
        self._on_open_person = on_open_person
        self._on_job_changed = on_job_changed

        self.session: jc.JobConfigSession | None = None
        self._cur_jid: str | None = None
        self._rendered_rev = -1
        self._populating = False
        self._form_dirty = False
        self._suppress_select_guard = False
        self._suppress_filter_trace = False
        self._filter_after_id: str | None = None
        self._raw_search_after_id: str | None = None
        self._raw_tab_loaded_key: tuple[str | None, int] | None = None
        self._last_char_links: dict[str, list[tuple[str, str]]] | None = None
        self.asset_resolver = ga.GameAssetResolver(romfs_root=romfs_dir)

        # Left filter state
        self._search_var = tk.StringVar()
        self._filter_rank = tk.StringVar(value="全部")
        self._filter_sex = tk.StringVar(value="全部")
        self._filter_move = tk.StringVar(value="全部")
        self._filter_weapon = tk.StringVar(value="全部")
        self._filter_skill = tk.StringVar()
        self._only_modified = tk.BooleanVar(value=False)
        self._show_dismount = tk.BooleanVar(value=False)
        self._show_enemy = tk.BooleanVar(value=False)

        # Form state
        self._basic_vars: dict[str, tk.StringVar] = {}
        self._stat_vars: dict[str, tk.StringVar] = {}
        self._stat_entries: dict[str, ttk.Entry] = {}
        self._weapon_bonus_vars: dict[str, tk.StringVar] = {}
        self._weapon_cc_vars: dict[str, tk.StringVar] = {}
        self._shared_choice_vars: dict[str, tk.StringVar] = {}
        self._active_skill_cat = tk.StringVar(value="所持スキル")
        self._cc_vars: dict[str, tk.StringVar] = {}
        self._mount_vars: dict[str, tk.StringVar] = {}
        self._raw_search = tk.StringVar()
        self._raw_only_changed = tk.BooleanVar(value=False)

        self._build_ui()
        self.apply_theme(palette)

    # ------------------------------------------------------------------
    # Lifecycle & external API
    # ------------------------------------------------------------------
    def set_romfs_dir(self, path: Path | None) -> None:
        self.asset_resolver.set_roots(
            vanilla_root=self.session.van_base_root if self.session else None,
            mod_root=self.session.mod_data_root if self.session else None,
            romfs_root=path,
        )
        if self.session is not None:
            self.session.set_romfs_root(path)

    def load_session(
        self,
        van_root: Path,
        mod_root: Path | None = None,
        *,
        item_skill_session: Any | None = None,
        person_session: Any | None = None,
    ) -> None:
        self.set_session(
            jc.JobConfigSession(
                van_root,
                mod_root,
                item_skill_session=item_skill_session,
                person_session=person_session,
            )
        )

    def set_session(self, session: jc.JobConfigSession) -> None:
        self.session = session
        self._cur_jid = None
        self._rendered_rev = -1
        self._form_dirty = False
        self._raw_tab_loaded_key = None
        self._last_char_links = None
        self.asset_resolver.set_roots(
            vanilla_root=session.van_base_root,
            mod_root=session.mod_data_root,
            romfs_root=self.asset_resolver.romfs_root,
        )
        session.set_romfs_root(self.asset_resolver.romfs_root)
        n_rows = len(session.jobs_table().rows)
        src_path = (
            (session.mod_gd / "Job.bin")
            if (session.mod_gd and (session.mod_gd / "Job.bin").is_file())
            else (session.van_gd / "Job.bin")
        )
        parts = src_path.parts
        src_short = ".../" + "/".join(parts[-3:]) if len(parts) > 3 else str(src_path)
        g0_tag = " [g0-data 增量模式]" if session.is_g0_mod() else ""
        self.source_lbl.configure(text=f"数据源: {src_short}{g0_tag} · 共 {n_rows} 条兵种")
        self._refresh_static_comboboxes()
        self.refresh_all_views(force=True)
        self._set_status(f"兵种编辑器就绪：共 {n_rows} 条兵种")

    def has_unapplied_draft(self) -> bool:
        return bool(self.session and self._cur_jid and self._form_dirty)

    def has_unsaved_changes(self) -> bool:
        return bool((self.session and self.session.has_unsaved_changes()) or self.has_unapplied_draft())

    def refresh_all_views(self, *, force: bool = False) -> None:
        if not self.session:
            return
        cur_rev = self.session._session_rev
        if not force and self._rendered_rev == cur_rev:
            self._update_dirty_lbl()
            return
        self._rendered_rev = cur_rev
        self._refresh_job_list(keep_jid=self._cur_jid)
        if self._cur_jid and self.session.find_job_row(self._cur_jid) is not None:
            self._populate_job(self._cur_jid)
        elif self.job_tree.get_children():
            first = self.job_tree.get_children()[0]
            self._suppress_select_guard = True
            try:
                self.job_tree.selection_set(first)
            finally:
                self._suppress_select_guard = False
            self._populate_job(first)
        self._update_dirty_lbl()

    def select_job_by_id(self, jid: str) -> bool:
        if not self.session or not jid or self.session.find_job_row(jid) is None:
            return False
        if jid == self._cur_jid:
            return True
        if not self._switch_to_job(jid):
            return False
        return True

    def _switch_to_job(self, target_jid: str) -> bool:
        """Unified handler for both programmatic jumps and manual Treeview selection."""
        if not self.session or not target_jid or self.session.find_job_row(target_jid) is None:
            return False
        if target_jid == self._cur_jid:
            return True
        applied_during_guard = False
        if self.has_unapplied_draft():
            ok, applied_during_guard = self._guard_unapplied_draft_detail(
                f"切换至 {target_jid}", refresh_on_apply=False
            )
            if not ok:
                if self._cur_jid and self.job_tree.exists(self._cur_jid):
                    self._suppress_select_guard = True
                    try:
                        self.job_tree.selection_set(self._cur_jid)
                        self.job_tree.focus(self._cur_jid)
                    finally:
                        self._suppress_select_guard = False
                return False

        # Ensure target is visible (and update origin status badge if previous job was just applied)
        if applied_during_guard:
            self._refresh_job_list(keep_jid=target_jid)
        if not self.job_tree.exists(target_jid):
            self._suppress_filter_trace = True
            try:
                self._search_var.set("")
                self._filter_rank.set("全部")
                self._filter_sex.set("全部")
                self._filter_move.set("全部")
                self._filter_weapon.set("全部")
                self._filter_skill.set("")
                self._only_modified.set(False)
                self._show_dismount.set(True)
                self._show_enemy.set(True)
            finally:
                self._suppress_filter_trace = False
            self._refresh_job_list(keep_jid=target_jid)
        if not self.job_tree.exists(target_jid):
            return False

        # Populate target first so self._cur_jid == target_jid before any async <<TreeviewSelect>> fires
        self._populate_job(target_jid)
        self._suppress_select_guard = True
        try:
            self.job_tree.selection_set(target_jid)
            self.job_tree.focus(target_jid)
            self.job_tree.see(target_jid)
        finally:
            self._suppress_select_guard = False
        return True

    def apply_theme(self, palette: dict[str, str]) -> None:
        self.p = palette
        self.job_tree.tag_configure("mod_added", foreground=self.p["added"])
        self.job_tree.tag_configure("mod_modified", foreground=self.p["modified"])
        self.job_tree.tag_configure("session_modified", foreground=self.p.get("edited", "#68b5ff"))
        self.job_tree.tag_configure("dismount", foreground=self.p["muted"])
        self.raw_tree.tag_configure("changed", foreground=self.p["modified"])
        self.raw_tree.tag_configure("inferred", foreground=self.p.get("muted", "#9099aa"))
        for sp in self._scroll_panels:
            sp.apply_theme(palette)
        for txt in (self.help_text, self.mount_detail_text, self.dismount_diff_text):
            style_text_widget(txt, palette, ("TkDefaultFont", 10))

    # ------------------------------------------------------------------
    # UI layout
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        self._scroll_panels: list[ScrollablePanel] = []

        # Top summary & export bar (pack right controls first so long paths never push export buttons off-screen)
        top = ttk.Frame(self, style="Section.TFrame", padding=(12, 8))
        top.pack(fill="x")
        export_bar = ttk.Frame(top, style="Card.TFrame")
        export_bar.pack(side="right")
        self.dirty_lbl = ttk.Label(export_bar, text="无未保存修改", style="Muted.TLabel")
        self.dirty_lbl.pack(side="left", padx=(0, 10))
        ttk.Button(export_bar, text="保存回当前 Mod", style="Accent.TButton", command=self._save_to_mod).pack(
            side="left", padx=(0, 6)
        )
        ttk.Button(export_bar, text="保存补丁工程…", command=self._export_project).pack(side="left", padx=(0, 6))
        ttk.Button(export_bar, text="导出 RomFS Mod…", command=self._export_romfs).pack(side="left")

        self.source_lbl = ttk.Label(top, text="未加载 Job.bin", style="Muted.TLabel")
        self.source_lbl.pack(side="left", fill="x", expand=True, padx=(0, 10))

        # Main horizontal split with initial sash sizing and draggable splitter
        self._paned = ttk.PanedWindow(self, orient="horizontal")
        self._paned.pack(fill="both", expand=True, pady=(8, 0))
        self._sash_set = False
        self._paned.bind("<Configure>", self._init_sash, add="+")

        # Left pane: Job list + filters
        left = ttk.Frame(self._paned, style="Section.TFrame", padding=10)
        self._paned.add(left, weight=3)
        self._build_left_panel(left)

        # Right pane: Header + 7 tabs
        right = ttk.Frame(self._paned, style="Section.TFrame", padding=10)
        self._paned.add(right, weight=7)
        self._build_right_panel(right)

    def _init_sash(self, event: tk.Event) -> None:
        if not self._sash_set and event.width > 640:
            self._sash_set = True
            try:
                target = max(300, min(420, int(event.width * 0.34)))
                self._paned.sashpos(0, target)
            except tk.TclError:
                pass

    def _build_left_panel(self, parent: ttk.Frame) -> None:
        hdr = ttk.Frame(parent, style="Card.TFrame")
        hdr.pack(fill="x")
        ttk.Label(hdr, text="兵种列表", style="SectionTitle.TLabel").pack(side="left")
        self._count_lbl = ttk.Label(hdr, text="", style="Muted.TLabel")
        self._count_lbl.pack(side="right")

        # Search row
        srow = ttk.Frame(parent, style="Card.TFrame")
        srow.pack(fill="x", pady=(6, 4))
        ttk.Label(srow, text="搜索:", style="Muted.TLabel").pack(side="left")
        ent = ttk.Entry(srow, textvariable=self._search_var)
        ent.pack(side="left", fill="x", expand=True, padx=(4, 0))
        self._search_var.trace_add("write", lambda *_a: self._schedule_filter_refresh())

        # Filter grid
        fgrid = ttk.Frame(parent, style="Card.TFrame")
        fgrid.pack(fill="x", pady=(2, 4))
        fgrid.columnconfigure(1, weight=1)
        fgrid.columnconfigure(3, weight=1)

        ttk.Label(fgrid, text="阶位:", style="Muted.TLabel").grid(row=0, column=0, sticky="w", pady=2)
        cb_rank = ttk.Combobox(
            fgrid, state="readonly", textvariable=self._filter_rank, width=10,
            values=("全部", *(f"{k}: {v}" for k, v in jc.RANK_LABELS.items())),
        )
        cb_rank.grid(row=0, column=1, sticky="ew", padx=(4, 8), pady=2)
        cb_rank.bind("<<ComboboxSelected>>", lambda _e: self._refresh_job_list(keep_jid=self._cur_jid))

        ttk.Label(fgrid, text="性别:", style="Muted.TLabel").grid(row=0, column=2, sticky="w", pady=2)
        cb_sex = ttk.Combobox(
            fgrid, state="readonly", textvariable=self._filter_sex, width=10,
            values=("全部", *(f"{k}: {v}" for k, v in jc.SEX_LABELS.items())),
        )
        cb_sex.grid(row=0, column=3, sticky="ew", padx=(4, 0), pady=2)
        cb_sex.bind("<<ComboboxSelected>>", lambda _e: self._refresh_job_list(keep_jid=self._cur_jid))

        ttk.Label(fgrid, text="移动:", style="Muted.TLabel").grid(row=1, column=0, sticky="w", pady=2)
        cb_mv = ttk.Combobox(
            fgrid, state="readonly", textvariable=self._filter_move, width=10,
            values=("全部", *(f"{k}: {v}" for k, v in jc.MOVE_TYPE_LABELS.items())),
        )
        cb_mv.grid(row=1, column=1, sticky="ew", padx=(4, 8), pady=2)
        cb_mv.bind("<<ComboboxSelected>>", lambda _e: self._refresh_job_list(keep_jid=self._cur_jid))

        ttk.Label(fgrid, text="武器:", style="Muted.TLabel").grid(row=1, column=2, sticky="w", pady=2)
        cb_wp = ttk.Combobox(
            fgrid, state="readonly", textvariable=self._filter_weapon, width=10,
            values=("全部", *(f"{jp} ({zh})" for _i, jp, zh, _c in jc.WEAPON_APTITUDE_FIELDS)),
        )
        cb_wp.grid(row=1, column=3, sticky="ew", padx=(4, 0), pady=2)
        cb_wp.bind("<<ComboboxSelected>>", lambda _e: self._refresh_job_list(keep_jid=self._cur_jid))

        ttk.Label(fgrid, text="技能:", style="Muted.TLabel").grid(row=2, column=0, sticky="w", pady=2)
        sk_ent = ttk.Entry(fgrid, textvariable=self._filter_skill)
        sk_ent.grid(row=2, column=1, columnspan=3, sticky="ew", padx=(4, 0), pady=2)
        self._filter_skill.trace_add("write", lambda *_a: self._schedule_filter_refresh())

        # Checkboxes
        cbox = ttk.Frame(parent, style="Card.TFrame")
        cbox.pack(fill="x", pady=(2, 6))
        ttk.Checkbutton(
            cbox, text="仅修改", variable=self._only_modified,
            command=lambda: self._refresh_job_list(keep_jid=self._cur_jid),
        ).pack(side="left")
        ttk.Checkbutton(
            cbox, text="显示下马形态", variable=self._show_dismount,
            command=lambda: self._refresh_job_list(keep_jid=self._cur_jid),
        ).pack(side="left", padx=(8, 0))
        ttk.Checkbutton(
            cbox, text="显示敌方/占位", variable=self._show_enemy,
            command=lambda: self._refresh_job_list(keep_jid=self._cur_jid),
        ).pack(side="left", padx=(8, 0))

        # Job Treeview
        cols = ("rank", "sex", "move_type", "move", "mount", "origin", "jid")
        wrap = ScrolledTreeview(parent, columns=cols, show="tree headings", selectmode="browse")
        wrap.pack(fill="both", expand=True)
        self.job_tree = wrap.tree
        self.job_tree.heading("#0", text="兵种名称", anchor="w")
        self.job_tree.heading("rank", text="阶位", anchor="w")
        self.job_tree.heading("sex", text="性别", anchor="w")
        self.job_tree.heading("move_type", text="移动类型", anchor="w")
        self.job_tree.heading("move", text="移动", anchor="e")
        self.job_tree.heading("mount", text="坐骑", anchor="w")
        self.job_tree.heading("origin", text="来源", anchor="w")
        self.job_tree.heading("jid", text="JID", anchor="w")
        self.job_tree.column("#0", width=96, minwidth=64)
        self.job_tree.column("rank", width=46, minwidth=34, stretch=False)
        self.job_tree.column("sex", width=42, minwidth=32, stretch=False)
        self.job_tree.column("move_type", width=56, minwidth=40, stretch=False)
        self.job_tree.column("move", width=34, minwidth=28, stretch=False)
        self.job_tree.column("mount", width=56, minwidth=36)
        self.job_tree.column("origin", width=54, minwidth=40, stretch=False)
        self.job_tree.column("jid", width=96, minwidth=50)
        self.job_tree.bind("<<TreeviewSelect>>", self._on_job_select)

    def _build_right_panel(self, parent: ttk.Frame) -> None:
        # Header row 1: Title + subtitle + reserved icon slot
        hdr = ttk.Frame(parent, style="Card.TFrame")
        hdr.pack(fill="x", pady=(0, 4))

        left_h = ttk.Frame(hdr, style="Card.TFrame")
        left_h.pack(side="left", fill="x", expand=True)
        self.job_title_lbl = ttk.Label(left_h, text="请选择一个兵种", style="SectionTitle.TLabel")
        self.job_title_lbl.pack(anchor="w")
        self.job_sub_lbl = ttk.Label(left_h, text="", style="Muted.TLabel")
        self.job_sub_lbl.pack(anchor="w")

        # Reserved icon slot (Phase 1 placeholder interface)
        self.icon_slot_lbl = ttk.Label(hdr, text="[图标预留位]", style="Muted.TLabel", padding=(6, 2))
        self.icon_slot_lbl.pack(side="right", padx=(8, 0))

        # Header row 2: Dedicated full-width action buttons so buttons never clip on narrow screens
        btns = ttk.Frame(parent, style="Card.TFrame")
        btns.pack(fill="x", pady=(0, 8))
        ttk.Button(btns, text="应用当前修改", style="Accent.TButton", command=self._apply_current_form).pack(
            side="left", padx=(0, 6)
        )
        ttk.Button(btns, text="撤销当前修改", style="Small.TButton", command=self._undo_current_job).pack(
            side="left", padx=(0, 6)
        )
        ttk.Button(btns, text="恢复原版", style="Small.TButton", command=self._restore_current_vanilla).pack(side="left")

        # 7 Tabs
        self.tabs = ModernTabs(parent, style="Card.TFrame")
        self.tabs.pack(fill="both", expand=True)

        self._tab_basic = self._make_scroll_tab("基础信息")
        self._tab_stats = self._make_scroll_tab("能力与成长")
        self._tab_weapons = self._make_scroll_tab("武器与资质")
        self._tab_skills = ttk.Frame(self.tabs, style="Card.TFrame")
        self.tabs.add(self._tab_skills, text="技能与战技")
        self._tab_cc = self._make_scroll_tab("转职与限制")
        self._tab_mount = self._make_scroll_tab("坐骑与移动")
        self._tab_raw = ttk.Frame(self.tabs, style="Card.TFrame")
        self.tabs.add(self._tab_raw, text="全部字段与引用")

        self._build_basic_tab(self._tab_basic)
        self._build_stats_tab(self._tab_stats)
        self._build_weapons_tab(self._tab_weapons)
        self._build_skills_tab(self._tab_skills)
        self._build_cc_tab(self._tab_cc)
        self._build_mount_tab(self._tab_mount)
        self._build_raw_tab(self._tab_raw)
        self._bind_draft_tracers()
        self.tabs.bind("<<NotebookTabChanged>>", self._on_tab_changed)

    def _bind_draft_tracers(self) -> None:
        for k, v in self._basic_vars.items():
            if k not in ("JID", "名前_key", "ヘルプ_key"):
                v.trace_add("write", self._mark_form_dirty)
        for v in self._stat_vars.values():
            v.trace_add("write", self._mark_form_dirty)
        for v in self._weapon_bonus_vars.values():
            v.trace_add("write", self._mark_form_dirty)
        for v in self._weapon_cc_vars.values():
            v.trace_add("write", self._mark_form_dirty)
        for v in self._shared_choice_vars.values():
            v.trace_add("write", self._mark_form_dirty)
        for v in self._cc_vars.values():
            v.trace_add("write", self._mark_form_dirty)
        for v in self._mount_vars.values():
            v.trace_add("write", self._mark_form_dirty)
        self.help_text.bind("<<Modified>>", self._on_help_text_modified)

    def _mark_form_dirty(self, *_args: Any) -> None:
        if self._populating or not self.session or not self._cur_jid:
            return
        if not self._form_dirty:
            self._form_dirty = True
            self._update_dirty_lbl()

    def _on_help_text_modified(self, _e=None) -> None:
        if self._populating:
            self.help_text.edit_modified(False)
            return
        if self.help_text.edit_modified():
            self.help_text.edit_modified(False)
            self._mark_form_dirty()

    def _discard_current_draft(self) -> None:
        """Restore all form widgets back to the session's applied state and clear the draft flag."""
        if self.session and self._cur_jid and self.session.find_job_row(self._cur_jid) is not None:
            self._populate_job(self._cur_jid)
        else:
            self._form_dirty = False
            self._update_dirty_lbl()

    def _guard_unapplied_draft_detail(
        self,
        action_label: str,
        *,
        refresh_on_apply: bool = True,
    ) -> tuple[bool, bool]:
        """Prompt when unapplied form edits exist. Returns `(proceed, applied_now)`."""
        if not self.has_unapplied_draft():
            return (True, False)
        ans = messagebox.askyesnocancel(
            "存在未应用的表单修改",
            f"当前兵种 ({self._cur_jid}) 有尚未应用的表单修改。\n"
            f"在「{action_label}」前是否先应用这些修改？\n\n"
            "• 是：先应用当前修改再继续\n"
            "• 否：放弃当前表单草稿并继续\n"
            "• 取消：留在当前兵种",
            parent=self,
        )
        if ans is None:
            return (False, False)
        if ans is True:
            ok = self._apply_current_form(refresh_ui=refresh_on_apply)
            return (ok, ok)
        self._discard_current_draft()
        return (True, False)

    def _guard_unapplied_draft(self, action_label: str) -> bool:
        ok, _applied = self._guard_unapplied_draft_detail(action_label, refresh_on_apply=True)
        return ok

    def _field_has_unapplied_draft(self, uname: str) -> bool:
        if not self.has_unapplied_draft() or not self.session or not self._cur_jid:
            return False
        row = self.session.find_job_row(self._cur_jid)
        if row is None:
            return False
        try:
            if uname in self._stat_vars:
                return self._stat_vars[uname].get().strip() != str(row.values.get(uname, 0))
            if uname in self._weapon_bonus_vars:
                return self._weapon_bonus_vars[uname].get().strip() != str(row.values.get(uname, -1))
            if uname in self._weapon_cc_vars:
                return jc.parse_enum_choice(self._weapon_cc_vars[uname].get()) != int(row.values.get(uname, 0))
            if uname in self._shared_choice_vars:
                return jc.parse_enum_choice(self._shared_choice_vars[uname].get()) != int(row.values.get(uname, jc.SHARED_CHOICE_NONE))
            if uname in ("ランク", "性別", "移動タイプ", "系統", "配備", "思考"):
                return jc.parse_enum_choice(self._basic_vars[uname].get()) != int(row.values.get(uname, 0))
            if uname == "支援効果":
                return self._basic_vars["支援効果"].get().strip() != str(row.values.get("支援効果", "") or "")
            if uname in ("難易度差分", "成長経験", "戦闘経験", "補正率", "アイコン名", "アセットフラグ"):
                return self._basic_vars[uname].get().strip() != str(row.values.get(uname, ""))
            if uname == "継続ターン":
                cur_s = str(row.values.get("継続ターン", 0))
                return (
                    self._basic_vars["継続ターン"].get().strip() != cur_s
                    or self._mount_vars["継続ターン"].get().strip() != cur_s
                )
            if uname in ("下級職", "上級職", "CC必要アイテム", "CC表示武器"):
                return self._parse_ref_id(self._cc_vars[uname].get()) != str(row.values.get(uname, "") or "")
            if uname == "不合格係数":
                return self._cc_vars[uname].get().strip() != str(row.values.get(uname, 0))
            if uname == "返還試験":
                return jc.parse_enum_choice(self._cc_vars["返還試験"].get()) != int(row.values.get("返還試験", 0))
            if uname == "乗り物":
                rid = self._parse_ref_id(self._mount_vars["乗り物"].get())
                return rid != str(row.values.get("乗り物", "") or "")
            if uname == "下馬先":
                return self._parse_ref_id(self._mount_vars["下馬先"].get()) != str(row.values.get("下馬先", "") or "")
            if uname in ("占有サイズ", "戦闘範囲小", "戦闘範囲大"):
                return self._mount_vars[uname].get().strip() != str(row.values.get(uname, 0))
            if uname == "名前":
                return self._basic_vars["名前_text"].get() != self.session.job_name(self._cur_jid)
            if uname == "ヘルプ":
                return self.help_text.get("1.0", "end-1c") != self.session.job_help(self._cur_jid)
        except Exception:
            return True
        return False

    def _guard_overlapping_draft(self, target_fields: list[str] | tuple[str, ...], action_label: str) -> bool:
        if any(self._field_has_unapplied_draft(f) for f in target_fields):
            return self._guard_unapplied_draft(action_label)
        return True

    def _is_raw_tab_active(self) -> bool:
        try:
            return int(self.tabs.index("current")) == 6
        except Exception:
            return False

    def _on_tab_changed(self, _e=None) -> None:
        if self._is_raw_tab_active():
            self._refresh_raw_tab_if_active(force=False)

    def _refresh_raw_tab_if_active(self, *, force: bool = False) -> None:
        if not self.session or not self._cur_jid:
            return
        if not self._is_raw_tab_active():
            self._raw_tab_loaded_key = None
            return
        key = (self._cur_jid, self.session._session_rev)
        if not force and self._raw_tab_loaded_key == key:
            return
        self._refresh_raw_tree()
        self._refresh_refs_tree(char_links=self._last_char_links)
        self._raw_tab_loaded_key = key

    def _sync_fields_to_widgets(self, fields: list[str] | tuple[str, ...]) -> None:
        """Refresh ONLY the widgets corresponding to `fields`, preserving unrelated unapplied form drafts."""
        if not self.session or not self._cur_jid:
            return
        jid = self._cur_jid
        row = self.session.find_job_row(jid)
        if row is None:
            return
        fset = set(fields)
        skill_fields = {sf for sf, _ in jc.SKILL_ARRAY_FIELDS}
        wp_by_idx = {i: f"{i}: {zh} ({jp})" for i, jp, zh, _c in jc.WEAPON_APTITUDE_FIELDS}
        prev_pop = self._populating
        self._populating = True
        try:
            st = self.session.job_status(jid)
            self.job_title_lbl.configure(text=f"{st.zh_name}  ({jid})")
            self.job_sub_lbl.configure(
                text=f"分类: {st.category} · 来源: {st.origin_status} · 阶位: {jc.RANK_LABELS.get(st.rank, st.rank)} · 移动力: {st.move_total}"
            )
            for u in fset:
                if u in self._stat_vars:
                    self._stat_vars[u].set(str(row.values.get(u, 0)))
                elif u in self._weapon_bonus_vars:
                    self._weapon_bonus_vars[u].set(str(row.values.get(u, -1)))
                elif u in self._weapon_cc_vars:
                    rank_v = int(row.values.get(u, 0))
                    self._weapon_cc_vars[u].set(f"{rank_v}: {jc.MASTERY_RANK_LABELS.get(rank_v, '未知')}")
                elif u in self._shared_choice_vars:
                    sv = int(row.values.get(u, jc.SHARED_CHOICE_NONE))
                    self._shared_choice_vars[u].set(
                        f"{jc.SHARED_CHOICE_NONE}: 无" if sv == jc.SHARED_CHOICE_NONE else wp_by_idx.get(sv, f"{sv}: 未知")
                    )
                elif u in ("ランク", "性別", "移動タイプ", "系統", "配備", "思考"):
                    self._basic_vars[u].set(jc.format_enum_value(u, int(row.values.get(u, 0))))
                elif u == "支援効果":
                    self._basic_vars["支援効果"].set(str(row.values.get("支援効果", "") or ""))
                    self._update_support_hint()
                elif u in ("難易度差分", "成長経験", "戦闘経験", "補正率", "アイコン名", "アセットフラグ"):
                    self._basic_vars[u].set(str(row.values.get(u, "")))
                elif u == "継続ターン":
                    val_s = str(row.values.get("継続ターン", 0))
                    self._basic_vars["継続ターン"].set(val_s)
                    self._mount_vars["継続ターン"].set(val_s)
                elif u in ("下級職", "上級職"):
                    self._cc_vars[u].set(self._fmt_job_ref(str(row.values.get(u, "") or "")))
                elif u in ("CC必要アイテム", "CC表示武器"):
                    self._cc_vars[u].set(self._fmt_item_ref(str(row.values.get(u, "") or "")))
                elif u == "不合格係数":
                    self._cc_vars[u].set(str(row.values.get(u, 0)))
                elif u == "返還試験":
                    self._cc_vars["返還試験"].set(jc.format_enum_value("返還試験", int(row.values.get("返還試験", 0))))
                elif u == "乗り物":
                    rid = str(row.values.get("乗り物", "") or "")
                    self._mount_vars["乗り物"].set(self._fmt_ride_ref(rid))
                    self._refresh_mount_detail()
                elif u == "下馬先":
                    self._mount_vars["下馬先"].set(self._fmt_job_ref(str(row.values.get("下馬先", "") or "")))
                elif u in ("占有サイズ", "戦闘範囲小", "戦闘範囲大"):
                    self._mount_vars[u].set(str(row.values.get(u, 0)))
                elif u == "名前":
                    name_key = str(row.values.get("名前", "") or "")
                    self._basic_vars["名前_key"].set(name_key)
                    self._basic_vars["名前_text"].set(self.session.job_name(jid))
                    self._update_shared_text_hints(jid, name_key, str(row.values.get("ヘルプ", "") or ""))
                elif u == "ヘルプ":
                    help_key = str(row.values.get("ヘルプ", "") or "")
                    self._basic_vars["ヘルプ_key"].set(help_key)
                    self.help_text.delete("1.0", "end")
                    self.help_text.insert("1.0", self.session.job_help(jid))
                    self.help_text.edit_modified(False)
                    self._update_shared_text_hints(jid, str(row.values.get("名前", "") or ""), help_key)
            if "専用装備" in fset:
                self._refresh_dedicated_equip_tree()
            if fset & skill_fields:
                self._refresh_skill_cat_buttons()
                self._refresh_skill_tree()
            if fset & {"CC必要条件", "CC秘匿条件"}:
                self._refresh_cond_trees()
            if "CC禁止キャラ" in fset:
                self._refresh_banned_tree()
                self._refresh_char_link_tree()
            self._refresh_dismount_diff()
        finally:
            self._populating = prev_pop
        self._refresh_job_list(keep_jid=jid)
        self._refresh_raw_tab_if_active(force=True)
        self._notify_changed()

    def _make_scroll_tab(self, title: str) -> ttk.Frame:
        sp = ScrollablePanel(self.tabs, style="Card.TFrame", padding=10, palette=self.p)
        self._scroll_panels.append(sp)
        self.tabs.add(sp, text=title)
        return sp.body

    # ------------------------------------------------------------------
    # Tab 1: 基础信息
    # ------------------------------------------------------------------
    def _build_basic_tab(self, parent: ttk.Frame) -> None:
        # Text card
        c_txt = SectionCard(parent, title="名称与说明（直接编辑 CNzh/Job.msbt.zst）")
        c_txt.pack(fill="x", pady=(0, 10))
        b = c_txt.content
        b.columnconfigure(1, weight=1)

        self._basic_vars["JID"] = tk.StringVar()
        self._basic_vars["名前_key"] = tk.StringVar()
        self._basic_vars["名前_text"] = tk.StringVar()
        self._basic_vars["ヘルプ_key"] = tk.StringVar()

        ttk.Label(b, text="内部编号 (JID):", style="Muted.TLabel").grid(row=0, column=0, sticky="w", pady=3)
        ttk.Entry(b, textvariable=self._basic_vars["JID"], state="readonly").grid(
            row=0, column=1, columnspan=2, sticky="ew", padx=(6, 0), pady=3
        )

        ttk.Label(b, text="中文名称:", style="Muted.TLabel").grid(row=1, column=0, sticky="w", pady=3)
        ttk.Entry(b, textvariable=self._basic_vars["名前_text"]).grid(row=1, column=1, sticky="ew", padx=(6, 6), pady=3)
        ttk.Button(b, text="创建独立名称键", style="Small.TButton", command=lambda: self._fork_text("名前")).grid(
            row=1, column=2, sticky="e", pady=3
        )

        self._name_share_lbl = ttk.Label(b, text="", style="Muted.TLabel")
        self._name_share_lbl.grid(row=2, column=1, columnspan=2, sticky="w", padx=(6, 0))

        ttk.Label(b, text="中文说明:", style="Muted.TLabel").grid(row=3, column=0, sticky="nw", pady=3)
        self.help_text = tk.Text(b, height=3, width=28, wrap="word")
        self.help_text.grid(row=3, column=1, sticky="ew", padx=(6, 6), pady=3)
        ttk.Button(b, text="创建独立说明键", style="Small.TButton", command=lambda: self._fork_text("ヘルプ")).grid(
            row=3, column=2, sticky="ne", pady=3
        )

        self._help_share_lbl = ttk.Label(b, text="", style="Muted.TLabel")
        self._help_share_lbl.grid(row=4, column=1, columnspan=2, sticky="w", padx=(6, 0))

        # Core enum & metadata card
        c_meta = SectionCard(parent, title="核心分类与配置（保留未确认枚举原值）")
        c_meta.pack(fill="x", pady=(0, 10))
        m = c_meta.content
        for col in (1, 3):
            m.columnconfigure(col, weight=1)

        self._enum_combos: dict[str, ttk.Combobox] = {}
        enum_layout = [
            ("ランク", "兵种阶位", 0, 0),
            ("性別", "性别限制", 0, 2),
            ("移動タイプ", "移动类型", 1, 0),
            ("系統", "兵种系别", 1, 2),
            ("配備", "配备分类", 2, 0),
            ("思考", "AI思考类型", 2, 2),
        ]
        for fname, lbl, r, c in enum_layout:
            ttk.Label(m, text=f"{lbl} ({fname}):", style="Muted.TLabel").grid(row=r, column=c, sticky="w", pady=3, padx=(8 if c else 0, 0))
            v = tk.StringVar()
            self._basic_vars[fname] = v
            cb = ttk.Combobox(m, textvariable=v, width=13, values=[f"{k}: {t}" for k, t in jc.ENUM_TABLES[fname].items()])
            cb.grid(row=r, column=c + 1, sticky="ew", padx=(6, 0), pady=3)
            self._enum_combos[fname] = cb

        # Support group + shared preview
        ttk.Label(m, text="支援效果 (支援効果):", style="Muted.TLabel").grid(row=3, column=0, sticky="w", pady=3)
        self._basic_vars["支援効果"] = tk.StringVar()
        self._support_cb = ttk.Combobox(m, textvariable=self._basic_vars["支援効果"], width=13)
        self._support_cb.grid(row=3, column=1, sticky="ew", padx=(6, 0), pady=3)
        self._support_cb.bind("<<ComboboxSelected>>", lambda _e: self._update_support_hint())

        ttk.Label(m, text="难度差分 (難易度差分):", style="Muted.TLabel").grid(row=3, column=2, sticky="w", pady=3, padx=(8, 0))
        self._basic_vars["難易度差分"] = tk.StringVar()
        ttk.Entry(m, textvariable=self._basic_vars["難易度差分"], width=13).grid(row=3, column=3, sticky="ew", padx=(6, 0), pady=3)

        self._support_hint_lbl = ttk.Label(m, text="", style="Muted.TLabel")
        self._support_hint_lbl.grid(row=4, column=0, columnspan=4, sticky="w", pady=(2, 4))

        extra_fields = [
            ("成長経験", "精通所需经验", 5, 0),
            ("戦闘経験", "战斗经验基数", 5, 2),
            ("補正率", "补正率（推断）", 6, 0),
            ("継続ターン", "持续回合（推断）", 6, 2),
            ("アイコン名", "图标名称", 7, 0),
            ("アセットフラグ", "资源标记", 7, 2),
        ]
        for fname, lbl, r, c in extra_fields:
            ttk.Label(m, text=f"{lbl} ({fname}):", style="Muted.TLabel").grid(row=r, column=c, sticky="w", pady=3, padx=(8 if c else 0, 0))
            v = tk.StringVar()
            self._basic_vars[fname] = v
            ttk.Entry(m, textvariable=v, width=13).grid(row=r, column=c + 1, sticky="ew", padx=(6, 0), pady=3)

    # ------------------------------------------------------------------
    # Tab 2: 能力与成长 (11 x 6 table)
    # ------------------------------------------------------------------
    def _build_stats_tab(self, parent: ttk.Frame) -> None:
        bar = SectionCard(parent, title="快捷批量调整（当前兵种）")
        bar.pack(fill="x", pady=(0, 8))
        b = bar.content

        r1 = ttk.Frame(b, style="Card.TFrame")
        r1.pack(fill="x", pady=(0, 4))
        ttk.Label(r1, text="目标能力组:", style="Muted.TLabel").pack(side="left")
        self._stat_op_group = tk.StringVar(value=f"{jc.STAT_GROUPS[0][1]}")
        cb = ttk.Combobox(
            r1, state="readonly", textvariable=self._stat_op_group, width=18,
            values=[g[1] for g in jc.STAT_GROUPS],
        )
        cb.pack(side="left", padx=(6, 8))
        ttk.Button(r1, text="全项 +N", style="Small.TButton", command=lambda: self._quick_stat_op("add")).pack(side="left", padx=(0, 4))
        ttk.Button(r1, text="全项 ×倍率", style="Small.TButton", command=lambda: self._quick_stat_op("scale")).pack(side="left", padx=(0, 4))
        ttk.Button(r1, text="统一设值", style="Small.TButton", command=lambda: self._quick_stat_op("set")).pack(side="left")

        r2 = ttk.Frame(b, style="Card.TFrame")
        r2.pack(fill="x")
        ttk.Button(r2, text="从他兵种复制…", style="Small.TButton", command=lambda: self._copy_from_other_job(("stats",))).pack(side="left", padx=(0, 6))
        ttk.Button(r2, text="同步至对应下马/骑乘", style="Small.TButton", command=lambda: self._sync_dismount_sections(("stat_group:", "stat_group:#3", "stat_group:#4", "stat_group:#5"))).pack(side="left")

        card = SectionCard(parent, title="6 组能力与成长矩阵（第4/6组标为推断）")
        card.pack(fill="x")
        g = card.content
        ttk.Label(g, text="属性", style="SectionTitle.TLabel").grid(row=0, column=0, sticky="w", padx=(0, 6), pady=3)
        short_headers = {
            "": "基础能力\n(s8)",
            "#2": "能力补正\n(s8)",
            "#3": "能力上限\n(u8)",
            "#4": "敌方成长\n(推断)",
            "#5": "成长率\n(u8)",
            "#6": "转职保底\n(推断)",
        }
        for ci, (suf, lbl, inf, _ft, _mn, _mx) in enumerate(jc.STAT_GROUPS, start=1):
            g.columnconfigure(ci, minsize=66)
            ttk.Label(
                g,
                text=short_headers.get(suf, lbl),
                style="Muted.TLabel" if inf else "Card.TLabel",
                justify="center",
            ).grid(row=0, column=ci, sticky="n", padx=3, pady=3)
        for ri, (jp, zh) in enumerate(jc.STAT_FIELDS, start=1):
            ttk.Label(g, text=f"{zh} ({jp})", style="Card.TLabel").grid(row=ri, column=0, sticky="w", padx=(0, 8), pady=1)
            for ci, (suf, *_rest) in enumerate(jc.STAT_GROUPS, start=1):
                uname = f"{jp}{suf}"
                v = tk.StringVar()
                self._stat_vars[uname] = v
                ent = ttk.Entry(g, textvariable=v, width=6, justify="right", style="Stat.TEntry")
                ent.grid(row=ri, column=ci, sticky="", padx=3, pady=1)
                self._stat_entries[uname] = ent

        ttk.Label(
            parent,
            text="提示：修改后点击「应用当前修改」写入会话；第 1–3/5 组为已核实字段，第 4/6 组保留「推断」标注。",
            style="Muted.TLabel",
            wraplength=520,
            justify="left",
        ).pack(anchor="w", pady=(6, 0))

    # ------------------------------------------------------------------
    # Tab 3: 武器与资质
    # ------------------------------------------------------------------
    def _build_weapons_tab(self, parent: ttk.Frame) -> None:
        preset_card = SectionCard(parent, title="快捷预设与复制")
        preset_card.pack(fill="x", pady=(0, 8))
        pb = preset_card.content
        pr1 = ttk.Frame(pb, style="Card.TFrame")
        pr1.pack(fill="x", pady=(0, 4))
        ttk.Button(pr1, text="开放全部物理武器", style="Small.TButton", command=lambda: self._apply_weapon_preset("phys")).pack(side="left", padx=(0, 6))
        ttk.Button(pr1, text="开放黑/白魔法", style="Small.TButton", command=lambda: self._apply_weapon_preset("magic")).pack(side="left", padx=(0, 6))
        ttk.Button(pr1, text="开放全部武器与魔法", style="Small.TButton", command=lambda: self._apply_weapon_preset("all")).pack(side="left")
        pr2 = ttk.Frame(pb, style="Card.TFrame")
        pr2.pack(fill="x")
        ttk.Button(pr2, text="清空转职资质要求", style="Small.TButton", command=lambda: self._apply_weapon_preset("clear_cc")).pack(side="left", padx=(0, 6))
        ttk.Button(pr2, text="从他兵种复制…", style="Small.TButton", command=lambda: self._copy_from_other_job(("weapons",))).pack(side="left")

        wcard = SectionCard(parent, title="两组武器与兵种资质（左：可用性与技能经验加成 s8，-1=不可用；右：转职考试要求等级）")
        wcard.pack(fill="x", pady=(0, 8))
        wg = wcard.content
        wg.columnconfigure(2, weight=1)
        wg.columnconfigure(3, weight=1)
        ttk.Label(wg, text="分类", style="Muted.TLabel").grid(row=0, column=0, sticky="w", padx=(0, 8), pady=3)
        ttk.Label(wg, text="项目", style="Card.TLabel").grid(row=0, column=1, sticky="w", padx=(0, 10), pady=3)
        ttk.Label(wg, text="可用与经验加成 (s8, -1~5)", style="Card.TLabel").grid(row=0, column=2, sticky="ew", padx=4, pady=3)
        ttk.Label(wg, text="转职考试要求 (u8, E~S+)", style="Card.TLabel").grid(row=0, column=3, sticky="ew", padx=4, pady=3)

        rank_choices = [f"{k}: {v}" for k, v in jc.MASTERY_RANK_LABELS.items()]
        for ri, (idx, jp, zh, cat) in enumerate(jc.WEAPON_APTITUDE_FIELDS, start=1):
            ttk.Label(wg, text=cat, style="Muted.TLabel").grid(row=ri, column=0, sticky="w", padx=(0, 8), pady=2)
            ttk.Label(wg, text=f"{idx}. {zh} ({jp})", style="Card.TLabel").grid(row=ri, column=1, sticky="w", padx=(0, 10), pady=2)
            vb = tk.StringVar()
            self._weapon_bonus_vars[jp] = vb
            ttk.Entry(wg, textvariable=vb, width=8, justify="right").grid(row=ri, column=2, sticky="ew", padx=4, pady=2)
            vc = tk.StringVar()
            self._weapon_cc_vars[f"{jp}#2"] = vc
            ttk.Combobox(wg, textvariable=vc, values=rank_choices, width=10).grid(row=ri, column=3, sticky="ew", padx=4, pady=2)

        # 共有１/２/３ OR choice group
        sh_card = SectionCard(parent, title="转职或选资质组（共有１ / 共有２ / 共有３：落入其中的非零要求为 OR 关系，其余为 AND）")
        sh_card.pack(fill="x", pady=(0, 8))
        shb = sh_card.content
        sh_vals = [f"{jc.SHARED_CHOICE_NONE}: 无"] + [f"{i}: {zh} ({jp})" for i, jp, zh, _c in jc.WEAPON_APTITUDE_FIELDS]
        for ci, sf in enumerate(jc.SHARED_CHOICE_FIELDS):
            ttk.Label(shb, text=f"{sf}:", style="Muted.TLabel").pack(side="left", padx=(10 if ci else 0, 4))
            sv = tk.StringVar()
            self._shared_choice_vars[sf] = sv
            ttk.Combobox(shb, textvariable=sv, values=sh_vals, width=15).pack(side="left")

        # 専用装備
        eq_card = SectionCard(parent, title="专用装备 (専用装備)")
        eq_card.pack(fill="x")
        eb = eq_card.content
        eb_top = ttk.Frame(eb, style="Card.TFrame")
        eb_top.pack(fill="x", pady=(0, 4))
        ttk.Button(eb_top, text="添加专用装备…", style="Small.TButton", command=self._add_dedicated_equip).pack(side="left", padx=(0, 6))
        ttk.Button(eb_top, text="移除选中", style="Small.TButton", command=self._remove_dedicated_equip).pack(side="left", padx=(0, 6))
        ttk.Button(eb_top, text="跳转道具编辑器 →", style="Small.TButton", command=self._jump_dedicated_equip).pack(side="left")

        eq_wrap = ScrolledTreeview(eb, columns=("iid", "help"), show="tree headings")
        eq_wrap.pack(fill="x")
        self.equip_tree = eq_wrap.tree
        self.equip_tree.configure(height=3)
        self.equip_tree.heading("#0", text="装备名称", anchor="w")
        self.equip_tree.heading("iid", text="IID", anchor="w")
        self.equip_tree.heading("help", text="说明", anchor="w")
        self.equip_tree.column("#0", width=150)
        self.equip_tree.column("iid", width=160)
        self.equip_tree.column("help", width=300)
        self.equip_tree.bind("<Double-1>", lambda _e: self._jump_dedicated_equip())

    # ------------------------------------------------------------------
    # Tab 4: 技能与战技 (all 8 skill arrays)
    # ------------------------------------------------------------------
    def _build_skills_tab(self, parent: ttk.Frame) -> None:
        top = ttk.Frame(parent, style="Card.TFrame", padding=(8, 8))
        top.pack(fill="x")
        self._skill_cat_btns: dict[str, ttk.Button] = {}
        r1 = ttk.Frame(top, style="Card.TFrame")
        r1.pack(fill="x", pady=(0, 4))
        r2 = ttk.Frame(top, style="Card.TFrame")
        r2.pack(fill="x")
        for idx, (sf, zh) in enumerate(jc.SKILL_ARRAY_FIELDS):
            row_f = r1 if idx < 4 else r2
            btn = ttk.Button(
                row_f,
                text=f"{zh} (0)",
                style="Small.TButton",
                command=lambda f=sf: self._select_skill_cat(f),
            )
            btn.pack(side="left", padx=(0, 6), pady=2)
            self._skill_cat_btns[sf] = btn

        bar = ttk.Frame(parent, style="Card.TFrame", padding=(8, 4))
        bar.pack(fill="x")
        self._skill_cat_lbl = ttk.Label(bar, text="持有技能 (所持スキル)", style="SectionTitle.TLabel")
        self._skill_cat_lbl.pack(side="left")

        ops = ttk.Frame(parent, style="Card.TFrame", padding=(8, 2))
        ops.pack(fill="x")
        ttk.Button(ops, text="添加技能…", style="Accent.TButton", command=self._add_skill).pack(side="left", padx=(0, 4))
        ttk.Button(ops, text="替换…", style="Small.TButton", command=self._replace_skill).pack(side="left", padx=(0, 4))
        ttk.Button(ops, text="删除", style="Small.TButton", command=self._remove_skill).pack(side="left", padx=(0, 4))
        ttk.Button(ops, text="上移", style="Small.TButton", command=lambda: self._move_skill(-1)).pack(side="left", padx=(0, 4))
        ttk.Button(ops, text="下移", style="Small.TButton", command=lambda: self._move_skill(1)).pack(side="left", padx=(0, 8))
        ttk.Button(ops, text="清空本类", style="Small.TButton", command=self._clear_skill_cat).pack(side="left")

        ops2 = ttk.Frame(parent, style="Card.TFrame", padding=(8, 2))
        ops2.pack(fill="x")
        ttk.Button(ops2, text="我方→敌方", style="Small.TButton", command=lambda: self._copy_ally_enemy_skills(True)).pack(side="left", padx=(0, 4))
        ttk.Button(ops2, text="敌方→我方", style="Small.TButton", command=lambda: self._copy_ally_enemy_skills(False)).pack(side="left", padx=(0, 4))
        ttk.Button(ops2, text="从他兵种复制…", style="Small.TButton", command=lambda: self._copy_from_other_job(("skills",))).pack(side="left", padx=(0, 4))
        ttk.Button(ops2, text="同步下马/骑乘", style="Small.TButton", command=lambda: self._sync_dismount_sections(("skills",))).pack(side="left", padx=(0, 4))
        ttk.Button(ops2, text="跳转特技编辑器 →", style="Small.TButton", command=self._jump_selected_skill).pack(side="right")

        swrap = ScrolledTreeview(parent, columns=("sid", "help"), show="tree headings", selectmode="browse")
        swrap.pack(fill="both", expand=True, padx=8, pady=(4, 8))
        self.skill_tree = swrap.tree
        self.skill_tree.heading("#0", text="技能名称", anchor="w")
        self.skill_tree.heading("sid", text="SID", anchor="w")
        self.skill_tree.heading("help", text="效果说明", anchor="w")
        self.skill_tree.column("#0", width=160)
        self.skill_tree.column("sid", width=180)
        self.skill_tree.column("help", width=360)
        self.skill_tree.bind("<Double-1>", lambda _e: self._jump_selected_skill())

    # ------------------------------------------------------------------
    # Tab 5: 转职与限制
    # ------------------------------------------------------------------
    def _build_cc_tab(self, parent: ttk.Frame) -> None:
        c1 = SectionCard(parent, title="上下级关联与转职参数（上下级允许非双向，修改不强制同步对方）")
        c1.pack(fill="x", pady=(0, 8))
        g = c1.content
        g.columnconfigure(1, weight=1)

        # 下級職 / 上級職 (full-width rows so nothing clips on narrower screens)
        for row_i, (rf, lbl) in enumerate((("下級職", "下级兵种"), ("上級職", "上级兵种"))):
            ttk.Label(g, text=f"{lbl} ({rf}):", style="Muted.TLabel").grid(row=row_i, column=0, sticky="w", pady=3)
            v = tk.StringVar()
            self._cc_vars[rf] = v
            ttk.Entry(g, textvariable=v).grid(row=row_i, column=1, sticky="ew", padx=(6, 6), pady=3)
            bfrm = ttk.Frame(g, style="Card.TFrame")
            bfrm.grid(row=row_i, column=2, sticky="e", pady=3)
            ttk.Button(bfrm, text="选择…", style="Small.TButton", command=lambda f=rf: self._pick_job_into(self._cc_vars, f)).pack(side="left", padx=(0, 4))
            ttk.Button(bfrm, text="清空", style="Small.TButton", command=lambda f=rf: self._cc_vars[f].set("")).pack(side="left", padx=(0, 4))
            ttk.Button(bfrm, text="→", width=3, style="Small.TButton", command=lambda f=rf: self._jump_job_var(self._cc_vars[f])).pack(side="left")

        # CC必要アイテム / CC表示武器
        for row_i, (ifld, lbl) in enumerate((("CC必要アイテム", "转职必要道具"), ("CC表示武器", "转职展示武器")), start=2):
            ttk.Label(g, text=f"{lbl}:", style="Muted.TLabel").grid(row=row_i, column=0, sticky="w", pady=3)
            v = tk.StringVar()
            self._cc_vars[ifld] = v
            ttk.Entry(g, textvariable=v).grid(row=row_i, column=1, sticky="ew", padx=(6, 6), pady=3)
            bfrm = ttk.Frame(g, style="Card.TFrame")
            bfrm.grid(row=row_i, column=2, sticky="e", pady=3)
            ttk.Button(bfrm, text="选择…", style="Small.TButton", command=lambda f=ifld: self._pick_item_into(self._cc_vars, f)).pack(side="left", padx=(0, 4))
            ttk.Button(bfrm, text="清空", style="Small.TButton", command=lambda f=ifld: self._cc_vars[f].set("")).pack(side="left", padx=(0, 4))
            ttk.Button(bfrm, text="→", width=3, style="Small.TButton", command=lambda f=ifld: self._jump_item_var(self._cc_vars[f])).pack(side="left")

        # 不合格係数 / 返還試験 on one compact row
        p_row = ttk.Frame(g, style="Card.TFrame")
        p_row.grid(row=4, column=0, columnspan=3, sticky="ew", pady=(4, 2))
        ttk.Label(p_row, text="不合格系数（推断, s8）:", style="Muted.TLabel").pack(side="left")
        self._cc_vars["不合格係数"] = tk.StringVar()
        ttk.Entry(p_row, textvariable=self._cc_vars["不合格係数"], width=8).pack(side="left", padx=(6, 16))
        ttk.Label(p_row, text="返还考试（推断）:", style="Muted.TLabel").pack(side="left")
        self._cc_vars["返還試験"] = tk.StringVar()
        ttk.Combobox(
            p_row, textvariable=self._cc_vars["返還試験"], width=22,
            values=[f"{k}: {v}" for k, v in jc.REFUND_EXAM_LABELS.items()],
        ).pack(side="left", padx=(6, 0))

        # Quick CC actions
        qbar = ttk.Frame(g, style="Card.TFrame")
        qbar.grid(row=5, column=0, columnspan=3, sticky="w", pady=(6, 0))
        ttk.Button(qbar, text="解除性别限制", style="Small.TButton", command=lambda: self._quick_cc_clear("sex")).pack(side="left", padx=(0, 6))
        ttk.Button(qbar, text="取消转职道具需求", style="Small.TButton", command=lambda: self._cc_vars["CC必要アイテム"].set("")).pack(side="left", padx=(0, 6))
        ttk.Button(qbar, text="清空禁止角色", style="Small.TButton", command=lambda: self._quick_cc_clear("banned")).pack(side="left", padx=(0, 6))
        ttk.Button(qbar, text="清空必要条件", style="Small.TButton", command=lambda: self._quick_cc_clear("CC必要条件")).pack(side="left", padx=(0, 6))
        ttk.Button(qbar, text="清空隐藏条件", style="Small.TButton", command=lambda: self._quick_cc_clear("CC秘匿条件")).pack(side="left")

        # Nested Condition Editors: stacked vertically so neither table clips on narrower screens
        c2 = SectionCard(parent, title="转职条件组（外层数组为条件组，内层为组内条件项；保留原始字符串结构）")
        c2.pack(fill="x", pady=(0, 8))
        cb = c2.content
        self._cond_trees: dict[str, ttk.Treeview] = {}
        for ci, (cfld, clbl) in enumerate((("CC必要条件", "转职必要条件 (CC必要条件)"), ("CC秘匿条件", "转职隐藏条件 (CC秘匿条件)"))):
            box = ttk.Frame(cb, style="Card.TFrame")
            box.pack(fill="x", pady=(0 if ci == 0 else 8, 0))
            ttk.Label(box, text=clbl, style="Card.TLabel").pack(anchor="w")
            tbar = ttk.Frame(box, style="Card.TFrame")
            tbar.pack(fill="x", pady=(2, 4))
            ttk.Button(tbar, text="+条件组", style="Small.TButton", command=lambda f=cfld: self._add_cond_group(f)).pack(side="left", padx=(0, 4))
            ttk.Button(tbar, text="编辑选中组", style="Small.TButton", command=lambda f=cfld: self._edit_cond_group(f)).pack(side="left", padx=(0, 4))
            ttk.Button(tbar, text="删除组", style="Small.TButton", command=lambda f=cfld: self._del_cond_group(f)).pack(side="left", padx=(0, 4))
            ttk.Button(tbar, text="恢复原版", style="Small.TButton", command=lambda f=cfld: self._restore_single_field(f)).pack(side="left")
            tw = ScrolledTreeview(box, columns=("conds",), show="tree headings")
            tw.pack(fill="x")
            tw.tree.configure(height=3)
            tw.tree.heading("#0", text="组#", anchor="w")
            tw.tree.heading("conds", text="组内条件", anchor="w")
            tw.tree.column("#0", width=52, stretch=False)
            tw.tree.column("conds", width=360)
            tw.tree.bind("<Double-1>", lambda _e, f=cfld: self._edit_cond_group(f))
            self._cond_trees[cfld] = tw.tree

        # Banned persons
        c3 = SectionCard(parent, title="禁止转职角色 (CC禁止キャラ)")
        c3.pack(fill="x", pady=(0, 8))
        b3 = c3.content
        bar3 = ttk.Frame(b3, style="Card.TFrame")
        bar3.pack(fill="x", pady=(0, 4))
        ttk.Button(bar3, text="添加禁止角色…", style="Small.TButton", command=self._add_banned_person).pack(side="left", padx=(0, 6))
        ttk.Button(bar3, text="移除选中", style="Small.TButton", command=self._remove_banned_person).pack(side="left", padx=(0, 6))
        ttk.Button(bar3, text="跳转角色编辑器 →", style="Small.TButton", command=self._jump_banned_person).pack(side="left")
        bw = ScrolledTreeview(b3, columns=("pid",), show="tree headings")
        bw.pack(fill="x")
        self.banned_tree = bw.tree
        self.banned_tree.configure(height=3)
        self.banned_tree.heading("#0", text="角色名称", anchor="w")
        self.banned_tree.heading("pid", text="PID", anchor="w")
        self.banned_tree.column("#0", width=180)
        self.banned_tree.column("pid", width=220)
        self.banned_tree.bind("<Double-1>", lambda _e: self._jump_banned_person())

        # Linked characters (read-only live view)
        c4 = SectionCard(parent, title="角色转职联动（来自实时角色编辑器 / Person.bin / Growth.bin，双击跳转角色编辑器）")
        c4.pack(fill="x")
        lw = ScrolledTreeview(c4.content, columns=("role", "id"), show="tree headings")
        lw.pack(fill="x")
        self.char_link_tree = lw.tree
        self.char_link_tree.configure(height=5)
        self.char_link_tree.heading("#0", text="角色 / 成长表", anchor="w")
        self.char_link_tree.heading("role", text="关联类型", anchor="w")
        self.char_link_tree.heading("id", text="编号", anchor="w")
        self.char_link_tree.column("#0", width=180)
        self.char_link_tree.column("role", width=130)
        self.char_link_tree.column("id", width=220)
        self.char_link_tree.bind("<Double-1>", lambda _e: self._jump_linked_char())

    # ------------------------------------------------------------------
    # Tab 6: 坐骑与移动
    # ------------------------------------------------------------------
    def _build_mount_tab(self, parent: ttk.Frame) -> None:
        c1 = SectionCard(parent, title="坐骑与下马形态配置")
        c1.pack(fill="x", pady=(0, 8))
        g = c1.content
        g.columnconfigure(1, weight=1)

        ttk.Label(g, text="默认坐骑 (乗り物):", style="Muted.TLabel").grid(row=0, column=0, sticky="w", pady=3)
        self._mount_vars["乗り物"] = tk.StringVar()
        self._ride_cb = ttk.Combobox(g, textvariable=self._mount_vars["乗り物"])
        self._ride_cb.grid(row=0, column=1, columnspan=2, sticky="ew", padx=(6, 0), pady=3)
        self._ride_cb.bind("<<ComboboxSelected>>", lambda _e: self._refresh_mount_detail())

        ttk.Label(g, text="下马形态 (下馬先 ref):", style="Muted.TLabel").grid(row=1, column=0, sticky="w", pady=3)
        self._mount_vars["下馬先"] = tk.StringVar()
        ttk.Entry(g, textvariable=self._mount_vars["下馬先"]).grid(row=1, column=1, sticky="ew", padx=(6, 6), pady=3)
        dm_btns = ttk.Frame(g, style="Card.TFrame")
        dm_btns.grid(row=1, column=2, sticky="e", pady=3)
        ttk.Button(dm_btns, text="选择…", style="Small.TButton", command=lambda: self._pick_job_into(self._mount_vars, "下馬先")).pack(side="left", padx=(0, 4))
        ttk.Button(dm_btns, text="清空", style="Small.TButton", command=lambda: self._mount_vars["下馬先"].set("")).pack(side="left")

        num_grid = ttk.Frame(g, style="Card.TFrame")
        num_grid.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(4, 0))
        for ri, (f1, l1, f2, l2) in enumerate(
            (
                ("占有サイズ", "占用尺寸", "継続ターン", "持续回合（推断）"),
                ("戦闘範囲小", "小战斗范围", "戦闘範囲大", "大战斗范围"),
            ),
        ):
            ttk.Label(num_grid, text=f"{l1}:", style="Muted.TLabel").grid(row=ri, column=0, sticky="w", pady=3)
            self._mount_vars[f1] = tk.StringVar()
            ttk.Entry(num_grid, textvariable=self._mount_vars[f1], width=10).grid(row=ri, column=1, sticky="w", padx=(6, 18), pady=3)
            ttk.Label(num_grid, text=f"{l2}:", style="Muted.TLabel").grid(row=ri, column=2, sticky="w", pady=3)
            self._mount_vars[f2] = tk.StringVar()
            ttk.Entry(num_grid, textvariable=self._mount_vars[f2], width=10).grid(row=ri, column=3, sticky="w", padx=(6, 0), pady=3)

        pbar = ttk.Frame(g, style="Card.TFrame")
        pbar.grid(row=3, column=0, columnspan=3, sticky="w", pady=(6, 0))
        self._dismount_status_lbl = ttk.Label(pbar, text="", style="Muted.TLabel")
        self._dismount_status_lbl.pack(side="left", padx=(0, 10))
        ttk.Button(pbar, text="切换至对应下马/骑乘形态 →", style="Small.TButton", command=self._switch_to_dismount_partner).pack(side="left", padx=(0, 6))
        ttk.Button(
            pbar, text="同步成长与技能至对应形态", style="Small.TButton",
            command=lambda: self._sync_dismount_sections(("stat_group:", "stat_group:#3", "stat_group:#4", "stat_group:#5", "weapons", "skills")),
        ).pack(side="left")

        c2 = SectionCard(parent, title="坐骑详细信息（读取自 Job.bin :: 乗り物 与坐骑目录）")
        c2.pack(fill="x", pady=(0, 8))
        self.mount_detail_text = tk.Text(c2.content, height=6, width=28, wrap="word", state="disabled")
        self.mount_detail_text.pack(fill="x")

        c3 = SectionCard(parent, title="骑乘与下马形态属性差异对比")
        c3.pack(fill="x")
        self.dismount_diff_text = tk.Text(c3.content, height=6, width=28, wrap="word", state="disabled")
        self.dismount_diff_text.pack(fill="x")

    # ------------------------------------------------------------------
    # Tab 7: 全部字段与引用
    # ------------------------------------------------------------------
    def _build_raw_tab(self, parent: ttk.Frame) -> None:
        paned = ttk.PanedWindow(parent, orient="vertical")
        paned.pack(fill="both", expand=True, padx=6, pady=6)

        # Upper: all 134 fields
        up = ttk.Frame(paned, style="Card.TFrame", padding=6)
        paned.add(up, weight=3)
        bar = ttk.Frame(up, style="Card.TFrame")
        bar.pack(fill="x", pady=(0, 4))
        ttk.Label(bar, text="全部 134 字段:", style="SectionTitle.TLabel").pack(side="left")
        ttk.Entry(bar, textvariable=self._raw_search, width=22).pack(side="left", padx=(8, 6))
        self._raw_search.trace_add("write", lambda *_a: self._schedule_raw_search_refresh())
        ttk.Checkbutton(bar, text="仅显示修改字段", variable=self._raw_only_changed, command=self._refresh_raw_tree).pack(side="left", padx=(0, 8))
        ttk.Button(bar, text="编辑选中字段…", style="Small.TButton", command=self._edit_selected_raw_field).pack(side="left", padx=(0, 4))
        ttk.Button(bar, text="单字段恢复原版", style="Small.TButton", command=self._restore_selected_raw_field).pack(side="left")

        rwrap = ScrolledTreeview(up, columns=("zh", "ftype", "van", "mod", "cur"), show="tree headings", selectmode="browse")
        rwrap.pack(fill="both", expand=True)
        self.raw_tree = rwrap.tree
        self.raw_tree.heading("#0", text="原始键名", anchor="w")
        self.raw_tree.heading("zh", text="中文说明", anchor="w")
        self.raw_tree.heading("ftype", text="类型", anchor="w")
        self.raw_tree.heading("van", text="原版值", anchor="w")
        self.raw_tree.heading("mod", text="Mod值", anchor="w")
        self.raw_tree.heading("cur", text="当前值", anchor="w")
        self.raw_tree.column("#0", width=120)
        self.raw_tree.column("zh", width=170)
        self.raw_tree.column("ftype", width=65, stretch=False)
        self.raw_tree.column("van", width=110)
        self.raw_tree.column("mod", width=110)
        self.raw_tree.column("cur", width=110)
        self.raw_tree.bind("<Double-1>", lambda _e: self._edit_selected_raw_field())

        # Lower: reverse references
        lo = ttk.Frame(paned, style="Card.TFrame", padding=6)
        paned.add(lo, weight=2)
        lbar = ttk.Frame(lo, style="Card.TFrame")
        lbar.pack(fill="x", pady=(0, 4))
        ttk.Label(lbar, text="反向引用查询（双击可跳转兵种/角色编辑器）", style="SectionTitle.TLabel").pack(side="left")
        ttk.Button(lbar, text="刷新引用", style="Small.TButton", command=self._refresh_refs_tree).pack(side="right")

        ref_wrap = ScrolledTreeview(lo, columns=("table", "key", "field", "detail"), show="tree headings", selectmode="browse")
        ref_wrap.pack(fill="both", expand=True)
        self.refs_tree = ref_wrap.tree
        self.refs_tree.heading("#0", text="文件", anchor="w")
        self.refs_tree.heading("table", text="数据表", anchor="w")
        self.refs_tree.heading("key", text="记录键", anchor="w")
        self.refs_tree.heading("field", text="字段", anchor="w")
        self.refs_tree.heading("detail", text="详情", anchor="w")
        self.refs_tree.column("#0", width=110)
        self.refs_tree.column("table", width=110)
        self.refs_tree.column("key", width=130)
        self.refs_tree.column("field", width=95)
        self.refs_tree.column("detail", width=220)
        self.refs_tree.bind("<Double-1>", lambda _e: self._jump_selected_ref())
        self._refs_cache: list[dict[str, str]] = []

    # ------------------------------------------------------------------
    # Refresh & populate helpers
    # ------------------------------------------------------------------
    def _fmt_job_ref(self, jid: str) -> str:
        jid = jid.strip()
        if not jid or not self.session:
            return jid
        return f"{self.session.job_name(jid)} ({jid})"

    def _fmt_item_ref(self, iid: str) -> str:
        iid = iid.strip()
        if not iid or not self.session:
            return iid
        return f"{self.session.item_name(iid)} ({iid})"

    def _fmt_ride_ref(self, rid: str) -> str:
        rid = rid.strip()
        if not rid or not self.session:
            return rid
        return f"{self.session.ride_name(rid)} ({rid})"

    @staticmethod
    def _parse_ref_id(raw: str) -> str:
        s = raw.strip()
        if not s:
            return ""
        # Support legacy "RID_xxx (马)" / "JID_xxx (名称)" prefix style as well as "中文名 (JID_xxx)"
        for prefix in ("JID_", "IID_", "RID_", "SID_", "PID_"):
            if s.startswith(prefix):
                return s.split(" ", 1)[0].strip()
        if "(" in s and s.endswith(")"):
            inner = s.rsplit("(", 1)[1][:-1].strip()
            if inner:
                return inner
        return s

    def _refresh_static_comboboxes(self) -> None:
        if not self.session:
            return
        self._support_cb.configure(values=self.session.support_group_names())
        ride_vals = [""] + [self._fmt_ride_ref(rid) for rid in self.session.all_ride_ids()]
        self._ride_cb.configure(values=ride_vals)

    def _update_dirty_lbl(self) -> None:
        if not self.session:
            self.dirty_lbl.configure(text="未加载")
            return
        parts = list(self.session.unsaved_summary()) if self.session.has_unsaved_changes() else []
        if self.has_unapplied_draft():
            parts.append("当前表单有未应用草稿")
        if parts:
            self.dirty_lbl.configure(text="未保存: " + ", ".join(parts))
        else:
            self.dirty_lbl.configure(text="无未保存修改")

    def _schedule_filter_refresh(self) -> None:
        if self._suppress_filter_trace or not self.session:
            return
        if self._filter_after_id is not None:
            try:
                self.after_cancel(self._filter_after_id)
            except Exception:
                pass
        self._filter_after_id = self.after(80, self._run_scheduled_filter_refresh)

    def _run_scheduled_filter_refresh(self) -> None:
        self._filter_after_id = None
        self._refresh_job_list(keep_jid=self._cur_jid)

    def _schedule_raw_search_refresh(self) -> None:
        if not self.session:
            return
        if self._raw_search_after_id is not None:
            try:
                self.after_cancel(self._raw_search_after_id)
            except Exception:
                pass
        self._raw_search_after_id = self.after(80, self._run_scheduled_raw_search_refresh)

    def _run_scheduled_raw_search_refresh(self) -> None:
        self._raw_search_after_id = None
        self._refresh_raw_tree()

    def _refresh_job_list(self, keep_jid: str | None = None) -> None:
        if not self.session:
            return
        if self._filter_after_id is not None:
            try:
                self.after_cancel(self._filter_after_id)
            except Exception:
                pass
            self._filter_after_id = None
        q = self._search_var.get().strip().lower()
        f_rank = self._filter_rank.get()
        f_sex = self._filter_sex.get()
        f_mv = self._filter_move.get()
        f_wp = self._filter_weapon.get()
        f_sk = self._filter_skill.get().strip().lower()
        only_mod = self._only_modified.get()
        show_dm = self._show_dismount.get()
        show_en = self._show_enemy.get()

        wp_field = f_wp.split(" ", 1)[0] if f_wp != "全部" else ""
        rank_val = jc.parse_enum_choice(f_rank) if f_rank != "全部" else None
        sex_val = jc.parse_enum_choice(f_sex) if f_sex != "全部" else None
        mv_val = jc.parse_enum_choice(f_mv) if f_mv != "全部" else None
        skill_name_cache: dict[str, str] = {}

        statuses = self.session.all_job_statuses()
        self.job_tree.delete(*self.job_tree.get_children())
        shown = 0
        for st in statuses:
            if st.category == "dismount" and not show_dm:
                continue
            if st.category in ("enemy", "placeholder") and not show_en:
                continue
            if only_mod and st.origin_status == "vanilla":
                continue
            if rank_val is not None and st.rank != rank_val:
                continue
            if sex_val is not None and st.sex != sex_val:
                continue
            if mv_val is not None and st.move_type != mv_val:
                continue
            if q and q not in f"{st.zh_name} {st.jid} {st.mount_name}".lower():
                continue
            if wp_field or f_sk:
                row = self.session.find_job_row(st.jid)
                assert row is not None
                if wp_field and int(row.values.get(wp_field, -1)) < 0:
                    continue
                if f_sk:
                    matched_sk = False
                    for sf, _ in jc.SKILL_ARRAY_FIELDS:
                        for sid in (row.values.get(sf, []) or []):
                            sn = skill_name_cache.get(sid)
                            if sn is None:
                                sn = self.session.skill_name(sid)
                                skill_name_cache[sid] = sn
                            if f_sk in f"{sid} {sn}".lower():
                                matched_sk = True
                                break
                        if matched_sk:
                            break
                    if not matched_sk:
                        continue

            origin_lbl = {
                "vanilla": "原版",
                "mod_modified": "Mod修改",
                "mod_added": "Mod新增",
                "session_modified": "本次修改",
            }.get(st.origin_status, st.origin_status)
            tags: list[str] = []
            if st.origin_status != "vanilla":
                tags.append(st.origin_status)
            if st.is_dismount:
                tags.append("dismount")

            self.job_tree.insert(
                "",
                "end",
                iid=st.jid,
                text=st.zh_name,
                values=(
                    jc.RANK_LABELS.get(st.rank, str(st.rank)),
                    jc.SEX_LABELS.get(st.sex, str(st.sex)),
                    jc.MOVE_TYPE_LABELS.get(st.move_type, str(st.move_type)),
                    st.move_total,
                    st.mount_name or "-",
                    origin_lbl,
                    st.jid,
                ),
                tags=tuple(tags),
            )
            shown += 1

        self._count_lbl.configure(text=f"显示 {shown} / {len(statuses)} 条")
        target = keep_jid or self._cur_jid
        if target and self.job_tree.exists(target):
            self._suppress_select_guard = True
            try:
                self.job_tree.selection_set(target)
                self.job_tree.see(target)
            finally:
                self._suppress_select_guard = False

    def _on_job_select(self, _e=None) -> None:
        if self._suppress_select_guard:
            return
        sel = self.job_tree.selection()
        if not sel or not self.session:
            return
        target = sel[0]
        if target == self._cur_jid:
            return
        self._switch_to_job(target)

    def _populate_job(self, jid: str) -> None:
        if not self.session:
            return
        row = self.session.find_job_row(jid)
        if row is None:
            return
        self._populating = True
        try:
            self._cur_jid = jid
            st = self.session.job_status(jid)
            self.job_title_lbl.configure(text=f"{st.zh_name}  ({jid})")
            self.job_sub_lbl.configure(
                text=f"分类: {st.category} · 来源: {st.origin_status} · 阶位: {jc.RANK_LABELS.get(st.rank, st.rank)} · 移动力: {st.move_total}"
            )
            icon_name = str(row.values.get("アイコン名", "") or "")
            _img = self.asset_resolver.load_job_icon(jid, icon_name=icon_name)
            self.icon_slot_lbl.configure(
                text=f"[图标预留位 · {icon_name or '无'}]" if _img is None else f"[图标: {icon_name}]"
            )

            # Tab 1: Basic
            self._basic_vars["JID"].set(jid)
            name_key = str(row.values.get("名前", "") or "")
            help_key = str(row.values.get("ヘルプ", "") or "")
            self._basic_vars["名前_key"].set(name_key)
            self._basic_vars["ヘルプ_key"].set(help_key)
            self._basic_vars["名前_text"].set(self.session.job_name(jid))
            self.help_text.delete("1.0", "end")
            self.help_text.insert("1.0", self.session.job_help(jid))
            self.help_text.edit_modified(False)
            self._update_shared_text_hints(jid, name_key, help_key)

            for ef in ("ランク", "性別", "移動タイプ", "系統", "配備", "思考"):
                self._basic_vars[ef].set(jc.format_enum_value(ef, int(row.values.get(ef, 0))))
            self._basic_vars["支援効果"].set(str(row.values.get("支援効果", "") or ""))
            self._update_support_hint()
            for f in ("難易度差分", "成長経験", "戦闘経験", "補正率", "継続ターン", "アイコン名", "アセットフラグ"):
                self._basic_vars[f].set(str(row.values.get(f, "")))

            # Tab 2: Stats 11x6
            for suf, *_ in jc.STAT_GROUPS:
                for jp, _ in jc.STAT_FIELDS:
                    u = f"{jp}{suf}"
                    self._stat_vars[u].set(str(row.values.get(u, 0)))

            # Tab 3: Weapons & aptitudes
            for _i, jp, _zh, _c in jc.WEAPON_APTITUDE_FIELDS:
                self._weapon_bonus_vars[jp].set(str(row.values.get(jp, -1)))
                rank_v = int(row.values.get(f"{jp}#2", 0))
                self._weapon_cc_vars[f"{jp}#2"].set(
                    f"{rank_v}: {jc.MASTERY_RANK_LABELS.get(rank_v, '未知')}"
                )
            wp_by_idx = {i: f"{i}: {zh} ({jp})" for i, jp, zh, _c in jc.WEAPON_APTITUDE_FIELDS}
            for sf in jc.SHARED_CHOICE_FIELDS:
                sv = int(row.values.get(sf, jc.SHARED_CHOICE_NONE))
                self._shared_choice_vars[sf].set(
                    f"{jc.SHARED_CHOICE_NONE}: 无" if sv == jc.SHARED_CHOICE_NONE else wp_by_idx.get(sv, f"{sv}: 未知")
                )
            self._refresh_dedicated_equip_tree()

            # Tab 4: Skills
            self._refresh_skill_cat_buttons()
            self._refresh_skill_tree()

            # Tab 5: CC & limits
            self._cc_vars["下級職"].set(self._fmt_job_ref(str(row.values.get("下級職", "") or "")))
            self._cc_vars["上級職"].set(self._fmt_job_ref(str(row.values.get("上級職", "") or "")))
            self._cc_vars["CC必要アイテム"].set(self._fmt_item_ref(str(row.values.get("CC必要アイテム", "") or "")))
            self._cc_vars["CC表示武器"].set(self._fmt_item_ref(str(row.values.get("CC表示武器", "") or "")))
            self._cc_vars["不合格係数"].set(str(row.values.get("不合格係数", 0)))
            self._cc_vars["返還試験"].set(jc.format_enum_value("返還試験", int(row.values.get("返還試験", 0))))
            self._refresh_cond_trees()
            self._refresh_banned_tree()
            self._refresh_char_link_tree()

            # Tab 6: Mount & dismount
            rid = str(row.values.get("乗り物", "") or "")
            self._mount_vars["乗り物"].set(self._fmt_ride_ref(rid))
            self._mount_vars["下馬先"].set(self._fmt_job_ref(str(row.values.get("下馬先", "") or "")))
            for f in ("占有サイズ", "継続ターン", "戦闘範囲小", "戦闘範囲大"):
                self._mount_vars[f].set(str(row.values.get(f, 0)))
            self._refresh_mount_detail()
            self._refresh_dismount_diff()

            # Tab 7: Raw fields & reverse refs (lazy-loaded on demand when tab 7 is active)
            self._raw_tab_loaded_key = None
            if self._is_raw_tab_active():
                self._refresh_raw_tab_if_active(force=True)
            self._form_dirty = False
        finally:
            self._populating = False
        self._update_dirty_lbl()

    def _update_shared_text_hints(self, jid: str, name_key: str, help_key: str) -> None:
        assert self.session is not None
        others_n = [k for k in self.session.find_shared_text_users(name_key, "名前") if k != jid]
        if others_n:
            self._name_share_lbl.configure(
                text=f"⚠ 键 {name_key} 与其他 {len(others_n)} 个兵种共享（{', '.join(others_n[:4])}），直接修改会一并影响；可点右侧创建独立键"
            )
        else:
            self._name_share_lbl.configure(text=f"文本键: {name_key or '(空)'}（独立）")

        others_h = [k for k in self.session.find_shared_text_users(help_key, "ヘルプ") if k != jid]
        if others_h:
            self._help_share_lbl.configure(
                text=f"⚠ 键 {help_key} 与其他 {len(others_h)} 个兵种共享（{', '.join(others_h[:4])}），直接修改会一并影响"
            )
        else:
            self._help_share_lbl.configure(text=f"文本键: {help_key or '(空)'}（独立）")

    def _update_support_hint(self) -> None:
        if not self.session:
            return
        gname = self._basic_vars["支援効果"].get().strip()
        users = self.session.jobs_using_support(gname)
        rows = self.session.support_group_summary(gname)
        preview = ""
        if rows:
            last = rows[-1]
            nz = [f"{k}+{v}" for k, v in last.items() if v]
            preview = f" · 满级加成: {', '.join(nz) or '无'}"
        self._support_hint_lbl.configure(
            text=f"支援组「{gname or '無し'}」被 {len(users)} 个兵种共享{preview}"
        )

    # ------------------------------------------------------------------
    # Applying form changes & undo/restore
    # ------------------------------------------------------------------
    def _notify_changed(self) -> None:
        self._update_dirty_lbl()
        if self._on_job_changed is not None:
            self._on_job_changed()

    def _apply_current_form(self, *, refresh_ui: bool = True) -> bool:
        if not self.session or not self._cur_jid:
            return False
        jid = self._cur_jid
        try:
            changes: dict[str, Any] = {}
            for ef in ("ランク", "性別", "移動タイプ", "系統", "配備", "思考"):
                changes[ef] = jc.parse_enum_choice(self._basic_vars[ef].get())
            changes["支援効果"] = self._basic_vars["支援効果"].get().strip()
            for f in ("難易度差分", "成長経験", "戦闘経験", "補正率", "アイコン名", "アセットフラグ"):
                changes[f] = self._basic_vars[f].get().strip()

            # Stats 11x6
            for u, v in self._stat_vars.items():
                changes[u] = v.get().strip()

            # Weapons & aptitudes
            for jp, v in self._weapon_bonus_vars.items():
                changes[jp] = v.get().strip()
            for k, v in self._weapon_cc_vars.items():
                changes[k] = jc.parse_enum_choice(v.get())
            for sf, v in self._shared_choice_vars.items():
                changes[sf] = jc.parse_enum_choice(v.get())

            # CC
            changes["下級職"] = self._parse_ref_id(self._cc_vars["下級職"].get())
            changes["上級職"] = self._parse_ref_id(self._cc_vars["上級職"].get())
            changes["CC必要アイテム"] = self._parse_ref_id(self._cc_vars["CC必要アイテム"].get())
            changes["CC表示武器"] = self._parse_ref_id(self._cc_vars["CC表示武器"].get())
            changes["不合格係数"] = self._cc_vars["不合格係数"].get().strip()
            changes["返還試験"] = jc.parse_enum_choice(self._cc_vars["返還試験"].get())

            # Mount & footprint
            changes["乗り物"] = self._parse_ref_id(self._mount_vars["乗り物"].get())
            changes["下馬先"] = self._parse_ref_id(self._mount_vars["下馬先"].get())
            for f in ("占有サイズ", "戦闘範囲小", "戦闘範囲大"):
                changes[f] = self._mount_vars[f].get().strip()
            # 継続ターン exists in both Basic & Mount tab; prefer whichever differs from current row
            cur_row = self.session.find_job_row(jid)
            assert cur_row is not None
            cur_ct = str(cur_row.values.get("継続ターン", 0))
            b_ct = self._basic_vars["継続ターン"].get().strip()
            m_ct = self._mount_vars["継続ターン"].get().strip()
            changes["継続ターン"] = m_ct if (m_ct != cur_ct and b_ct == cur_ct) else b_ct

            new_name = self._basic_vars["名前_text"].get()
            new_help = self.help_text.get("1.0", "end-1c")
            applied = self.session.apply_job_form_edits(
                jid,
                changes,
                name_text=new_name,
                help_text=new_help,
            )

            self._form_dirty = False
            if refresh_ui:
                self._refresh_job_list(keep_jid=jid)
                self._populate_job(jid)
            self._notify_changed()
            self._set_status(
                f"已应用 {jid} 修改（{len(applied)} 项）" if applied else f"{jid} 无字段变化"
            )
            return True
        except Exception as exc:
            messagebox.showerror("应用修改失败", str(exc), parent=self)
            return False

    def _fork_text(self, field: str) -> None:
        if not self.session or not self._cur_jid:
            return
        jid = self._cur_jid
        typed_text = (
            self._basic_vars["名前_text"].get()
            if field == "名前"
            else self.help_text.get("1.0", "end-1c")
        )
        try:
            new_lbl = self.session.fork_job_text_label(jid, field, initial_text=typed_text)
            prev_pop = self._populating
            self._populating = True
            try:
                row = self.session.find_job_row(jid)
                assert row is not None
                name_key = str(row.values.get("名前", "") or "")
                help_key = str(row.values.get("ヘルプ", "") or "")
                self._basic_vars["名前_key"].set(name_key)
                self._basic_vars["ヘルプ_key"].set(help_key)
                self._update_shared_text_hints(jid, name_key, help_key)
                st = self.session.job_status(jid)
                self.job_title_lbl.configure(text=f"{st.zh_name}  ({jid})")
            finally:
                self._populating = prev_pop
            self._refresh_job_list(keep_jid=jid)
            self._refresh_raw_tab_if_active(force=True)
            self._notify_changed()
            self._set_status(f"已为 {jid}.{field} 创建独立文本键: {new_lbl}")
        except Exception as exc:
            messagebox.showerror("创建独立文本键失败", str(exc), parent=self)

    def _undo_current_job(self) -> None:
        if not self.session or not self._cur_jid:
            return
        had_draft = self.has_unapplied_draft()
        undone = self.session.undo_job(self._cur_jid)
        if undone or had_draft:
            self._form_dirty = False
            self._refresh_job_list(keep_jid=self._cur_jid)
            self._populate_job(self._cur_jid)
            self._notify_changed()
            self._set_status(f"已撤销 {self._cur_jid} 的本次修改")

    def _restore_current_vanilla(self) -> None:
        if not self.session or not self._cur_jid:
            return
        if not messagebox.askyesno("确认恢复原版", f"将 {self._cur_jid} 恢复为原版数值与原版文本键，确认继续？", parent=self):
            return
        had_draft = self.has_unapplied_draft()
        restored = self.session.restore_job_vanilla(self._cur_jid)
        if restored or had_draft:
            self._form_dirty = False
            self._refresh_job_list(keep_jid=self._cur_jid)
            self._populate_job(self._cur_jid)
            self._notify_changed()
            self._set_status(f"已将 {self._cur_jid} 恢复为原版")

    # ------------------------------------------------------------------
    # Quick ops: stats, weapons, skills, CC, mount/dismount
    # ------------------------------------------------------------------
    def _quick_stat_op(self, kind: str) -> None:
        if not self.session or not self._cur_jid:
            return
        lbl = self._stat_op_group.get()
        grp = next((g for g in jc.STAT_GROUPS if g[1] == lbl), None)
        if grp is None:
            return
        suf = grp[0]
        target_fields = [f"{jp}{suf}" for jp, _ in jc.STAT_FIELDS[:9]]
        if not self._guard_overlapping_draft(target_fields, f"快捷调整「{lbl}」"):
            return
        try:
            applied: list[str] = []
            if kind == "add":
                val = simpledialog.askinteger("全属性加减", f"对「{lbl}」的 9 项战斗属性增减多少？（可填负数）", parent=self)
                if val is None:
                    return
                applied = self.session.apply_stat_group_op(self._cur_jid, suf, delta=val)
            elif kind == "scale":
                val = simpledialog.askfloat("全属性倍率", f"对「{lbl}」的 9 项战斗属性乘以倍率（如 1.2）：", parent=self)
                if val is None:
                    return
                applied = self.session.apply_stat_group_op(self._cur_jid, suf, scale=val)
            elif kind == "set":
                val = simpledialog.askinteger("统一设值", f"将「{lbl}」的 9 项战斗属性统一设为：", parent=self)
                if val is None:
                    return
                applied = self.session.apply_stat_group_op(self._cur_jid, suf, set_value=val)
            self._sync_fields_to_widgets(applied or target_fields)
        except Exception as exc:
            messagebox.showerror("快捷属性操作失败", str(exc), parent=self)

    def _copy_from_other_job(self, sections: tuple[str, ...]) -> None:
        if not self.session or not self._cur_jid:
            return
        affected: list[str] = []
        for sec in sections:
            if sec == "stats":
                affected.extend(f"{jp}{suf}" for suf, *_ in jc.STAT_GROUPS for jp, _ in jc.STAT_FIELDS)
            elif sec.startswith("stat_group:"):
                suf = sec.split(":", 1)[1]
                affected.extend(f"{jp}{suf}" for jp, _ in jc.STAT_FIELDS)
            elif sec == "weapons":
                for _i, jp, _, _ in jc.WEAPON_APTITUDE_FIELDS:
                    affected.extend((jp, f"{jp}#2"))
                affected.extend(jc.SHARED_CHOICE_FIELDS)
                affected.append("専用装備")
            elif sec == "skills":
                affected.extend(sf for sf, _ in jc.SKILL_ARRAY_FIELDS)
            elif sec == "cc":
                affected.extend(("CC必要条件", "CC秘匿条件", "CC必要アイテム", "CC禁止キャラ", "不合格係数", "返還試験", "CC表示武器", "性別"))
        if not self._guard_overlapping_draft(affected, "从其他兵种复制配置"):
            return
        entries = [(jid, self.session.job_name(jid)) for jid in self.session.all_job_ids() if jid != self._cur_jid]
        dlg = _SimpleListPickerDialog(self, "选择源兵种进行复制", entries, self.p)
        self.wait_window(dlg)
        if not dlg.result:
            return
        try:
            applied = self.session.copy_from_job(self._cur_jid, dlg.result, sections=sections)
            self._sync_fields_to_widgets(applied or affected)
            self._set_status(f"已从 {dlg.result} 复制配置到 {self._cur_jid}")
        except Exception as exc:
            messagebox.showerror("复制失败", str(exc), parent=self)

    def _sync_dismount_sections(self, sections: tuple[str, ...]) -> None:
        if not self.session or not self._cur_jid:
            return
        if not self._guard_unapplied_draft("同步至对应下马/骑乘形态"):
            return
        try:
            partner, applied = self.session.sync_with_dismount_partner(self._cur_jid, sections=sections)
            self._refresh_job_list(keep_jid=self._cur_jid)
            self._refresh_dismount_diff()
            self._notify_changed()
            self._set_status(f"已将 {self._cur_jid} 同步至 {partner}（{len(applied)} 项变化）")
        except Exception as exc:
            messagebox.showinfo("同步提示", str(exc), parent=self)

    def _apply_weapon_preset(self, preset: str) -> None:
        if not self.session or not self._cur_jid:
            return
        row = self.session.find_job_row(self._cur_jid)
        assert row is not None
        target_fields: list[str] = []
        if preset == "phys":
            target_fields = ["剣", "槍", "斧", "弓", "格闘"]
        elif preset == "magic":
            target_fields = ["黒魔", "白魔"]
        elif preset == "all":
            target_fields = ["剣", "槍", "斧", "弓", "格闘", "黒魔", "白魔"]
        elif preset == "clear_cc":
            target_fields = [f"{jp}#2" for _i, jp, _, _ in jc.WEAPON_APTITUDE_FIELDS] + list(jc.SHARED_CHOICE_FIELDS)
        if not self._guard_overlapping_draft(target_fields, "应用武器资质预设"):
            return
        changes: dict[str, Any] = {}
        if preset in ("phys", "magic", "all"):
            for jp in target_fields:
                if int(row.values.get(jp, -1)) < 0:
                    changes[jp] = 0
        elif preset == "clear_cc":
            for _i, jp, _, _ in jc.WEAPON_APTITUDE_FIELDS:
                changes[f"{jp}#2"] = 0
            for sf in jc.SHARED_CHOICE_FIELDS:
                changes[sf] = jc.SHARED_CHOICE_NONE
        if changes:
            applied = self.session.update_job_fields(self._cur_jid, changes)
            self._sync_fields_to_widgets(applied or list(changes.keys()))

    def _refresh_dedicated_equip_tree(self) -> None:
        self.equip_tree.delete(*self.equip_tree.get_children())
        if not self.session or not self._cur_jid:
            return
        row = self.session.find_job_row(self._cur_jid)
        if row is None:
            return
        for idx, iid in enumerate(row.values.get("専用装備", []) or []):
            self.equip_tree.insert(
                "", "end", iid=f"EQ:{idx}",
                text=self.session.item_name(iid),
                values=(iid, self.session.item_help(iid)[:120]),
            )

    def _add_dedicated_equip(self) -> None:
        if not self.session or not self._cur_jid:
            return
        dlg = ItemPickerDialog(self, "选择专用装备", self.session.item_picker_entries(), self.p)
        self.wait_window(dlg)
        if not dlg.result:
            return
        row = self.session.find_job_row(self._cur_jid)
        assert row is not None
        cur = list(row.values.get("専用装備", []) or [])
        if dlg.result not in cur:
            cur.append(dlg.result)
            self.session.update_job_fields(self._cur_jid, {"専用装備": cur})
            self._refresh_dedicated_equip_tree()
            self._refresh_raw_tab_if_active(force=True)
            self._notify_changed()

    def _remove_dedicated_equip(self) -> None:
        if not self.session or not self._cur_jid:
            return
        sel = self.equip_tree.selection()
        if not sel:
            return
        idx = int(sel[0].split(":")[1])
        row = self.session.find_job_row(self._cur_jid)
        assert row is not None
        cur = list(row.values.get("専用装備", []) or [])
        if 0 <= idx < len(cur):
            cur.pop(idx)
            self.session.update_job_fields(self._cur_jid, {"専用装備": cur})
            self._refresh_dedicated_equip_tree()
            self._refresh_raw_tab_if_active(force=True)
            self._notify_changed()

    def _jump_dedicated_equip(self) -> None:
        sel = self.equip_tree.selection()
        if not sel or self._on_open_item is None:
            return
        vals = self.equip_tree.item(sel[0], "values")
        if vals and vals[0]:
            self._on_open_item(vals[0])

    # Skills tab handlers
    def _select_skill_cat(self, field_name: str) -> None:
        self._active_skill_cat.set(field_name)
        zh = dict(jc.SKILL_ARRAY_FIELDS).get(field_name, field_name)
        self._skill_cat_lbl.configure(text=f"{zh} ({field_name})")
        self._refresh_skill_cat_buttons()
        self._refresh_skill_tree()

    def _refresh_skill_cat_buttons(self) -> None:
        if not self.session or not self._cur_jid:
            return
        row = self.session.find_job_row(self._cur_jid)
        if row is None:
            return
        active = self._active_skill_cat.get()
        for sf, zh in jc.SKILL_ARRAY_FIELDS:
            cnt = len(row.values.get(sf, []) or [])
            btn = self._skill_cat_btns[sf]
            btn.configure(
                text=f"{zh} ({cnt})",
                style="Accent.TButton" if sf == active else "Small.TButton",
            )

    def _refresh_skill_tree(self) -> None:
        self.skill_tree.delete(*self.skill_tree.get_children())
        if not self.session or not self._cur_jid:
            return
        row = self.session.find_job_row(self._cur_jid)
        if row is None:
            return
        sf = self._active_skill_cat.get()
        for idx, sid in enumerate(row.values.get(sf, []) or []):
            self.skill_tree.insert(
                "", "end", iid=f"SK:{idx}",
                text=self.session.skill_name(sid),
                values=(sid, self.session.skill_help(sid)[:160]),
            )

    def _add_skill(self) -> None:
        if not self.session or not self._cur_jid:
            return
        sf = self._active_skill_cat.get()
        dlg = SkillPickerDialog(self, f"添加到 {sf}", self.session.skill_picker_entries(), self.p)
        self.wait_window(dlg)
        if not dlg.result:
            return
        row = self.session.find_job_row(self._cur_jid)
        assert row is not None
        cur = list(row.values.get(sf, []) or [])
        cur.append(dlg.result)
        self.session.update_job_fields(self._cur_jid, {sf: cur})
        self._refresh_skill_cat_buttons()
        self._refresh_skill_tree()
        self._refresh_raw_tab_if_active(force=True)
        self._notify_changed()

    def _replace_skill(self) -> None:
        if not self.session or not self._cur_jid:
            return
        sel = self.skill_tree.selection()
        if not sel:
            return
        idx = int(sel[0].split(":")[1])
        sf = self._active_skill_cat.get()
        row = self.session.find_job_row(self._cur_jid)
        assert row is not None
        cur = list(row.values.get(sf, []) or [])
        dlg = SkillPickerDialog(self, f"替换 {sf}", self.session.skill_picker_entries(), self.p, initial_value=cur[idx])
        self.wait_window(dlg)
        if not dlg.result:
            return
        cur[idx] = dlg.result
        self.session.update_job_fields(self._cur_jid, {sf: cur})
        self._refresh_skill_tree()
        self._refresh_raw_tab_if_active(force=True)
        self._notify_changed()

    def _remove_skill(self) -> None:
        if not self.session or not self._cur_jid:
            return
        sel = self.skill_tree.selection()
        if not sel:
            return
        idx = int(sel[0].split(":")[1])
        sf = self._active_skill_cat.get()
        row = self.session.find_job_row(self._cur_jid)
        assert row is not None
        cur = list(row.values.get(sf, []) or [])
        if 0 <= idx < len(cur):
            cur.pop(idx)
            self.session.update_job_fields(self._cur_jid, {sf: cur})
            self._refresh_skill_cat_buttons()
            self._refresh_skill_tree()
            self._refresh_raw_tab_if_active(force=True)
            self._notify_changed()

    def _move_skill(self, delta: int) -> None:
        if not self.session or not self._cur_jid:
            return
        sel = self.skill_tree.selection()
        if not sel:
            return
        idx = int(sel[0].split(":")[1])
        sf = self._active_skill_cat.get()
        row = self.session.find_job_row(self._cur_jid)
        assert row is not None
        cur = list(row.values.get(sf, []) or [])
        ni = idx + delta
        if not (0 <= ni < len(cur)):
            return
        cur[idx], cur[ni] = cur[ni], cur[idx]
        self.session.update_job_fields(self._cur_jid, {sf: cur})
        self._refresh_skill_tree()
        self.skill_tree.selection_set(f"SK:{ni}")
        self._notify_changed()

    def _clear_skill_cat(self) -> None:
        if not self.session or not self._cur_jid:
            return
        sf = self._active_skill_cat.get()
        self.session.update_job_fields(self._cur_jid, {sf: []})
        self._refresh_skill_cat_buttons()
        self._refresh_skill_tree()
        self._refresh_raw_tab_if_active(force=True)
        self._notify_changed()

    def _copy_ally_enemy_skills(self, ally_to_enemy: bool) -> None:
        if not self.session or not self._cur_jid:
            return
        row = self.session.find_job_row(self._cur_jid)
        assert row is not None
        if ally_to_enemy:
            changes = {
                "敵軍スキル": list(row.values.get("味方スキル", []) or []),
                "敵軍猛撃スキル": list(row.values.get("味方猛撃スキル", []) or []),
            }
        else:
            changes = {
                "味方スキル": list(row.values.get("敵軍スキル", []) or []),
                "味方猛撃スキル": list(row.values.get("敵軍猛撃スキル", []) or []),
            }
        self.session.update_job_fields(self._cur_jid, changes)
        self._refresh_skill_cat_buttons()
        self._refresh_skill_tree()
        self._refresh_raw_tab_if_active(force=True)
        self._notify_changed()

    def _jump_selected_skill(self) -> None:
        sel = self.skill_tree.selection()
        if not sel or self._on_open_skill is None:
            return
        vals = self.skill_tree.item(sel[0], "values")
        if vals and vals[0]:
            self._on_open_skill(vals[0])

    # CC & limits tab handlers
    def _pick_job_into(self, target_vars: dict[str, tk.StringVar], field: str) -> None:
        if not self.session:
            return
        _names, meta = self.session.job_meta_for_person_editor()
        entries = sorted(meta.values(), key=lambda e: (e["rank"], e["is_dismount"], e["jid"]))
        init_jid = self._parse_ref_id(target_vars[field].get()) or None
        dlg = JobPickerDialog(self, f"选择兵种 ({field})", entries, self.p, initial_value=init_jid)
        self.wait_window(dlg)
        if dlg.result is not None:
            target_vars[field].set(self._fmt_job_ref(dlg.result) if dlg.result else "")

    def _pick_item_into(self, target_vars: dict[str, tk.StringVar], field: str) -> None:
        if not self.session:
            return
        init_iid = self._parse_ref_id(target_vars[field].get()) or None
        dlg = ItemPickerDialog(
            self,
            f"选择道具 ({field})",
            self.session.item_picker_entries(),
            self.p,
            initial_value=init_iid,
        )
        self.wait_window(dlg)
        if dlg.result is not None:
            target_vars[field].set(self._fmt_item_ref(dlg.result) if dlg.result else "")

    def _jump_job_var(self, var: tk.StringVar) -> None:
        jid = self._parse_ref_id(var.get())
        if jid:
            self.select_job_by_id(jid)

    def _jump_item_var(self, var: tk.StringVar) -> None:
        iid = self._parse_ref_id(var.get())
        if iid and self._on_open_item is not None:
            self._on_open_item(iid)

    def _quick_cc_clear(self, what: str) -> None:
        if not self.session or not self._cur_jid:
            return
        field_map = {
            "sex": "性別",
            "banned": "CC禁止キャラ",
            "CC必要条件": "CC必要条件",
            "CC秘匿条件": "CC秘匿条件",
        }
        target_field = field_map.get(what)
        if not target_field:
            return
        if not self._guard_overlapping_draft([target_field], f"快捷清空 {target_field}"):
            return
        if what == "sex":
            self.session.update_job_fields(self._cur_jid, {"性別": 0})
        elif what == "banned":
            self.session.update_job_fields(self._cur_jid, {"CC禁止キャラ": []})
        elif what in ("CC必要条件", "CC秘匿条件"):
            self.session.update_job_fields(self._cur_jid, {what: []})
        self._sync_fields_to_widgets([target_field])

    def _refresh_cond_trees(self) -> None:
        if not self.session or not self._cur_jid:
            return
        row = self.session.find_job_row(self._cur_jid)
        if row is None:
            return
        for cfld, tree in self._cond_trees.items():
            tree.delete(*tree.get_children())
            for gi, grp in enumerate(row.values.get(cfld, []) or []):
                pretty = " , ".join(self.session.cc_condition_display(tok) for tok in grp)
                tree.insert("", "end", iid=f"CG:{gi}", text=f"组 {gi + 1}", values=(pretty,))

    def _add_cond_group(self, cfld: str) -> None:
        if not self.session or not self._cur_jid:
            return
        dlg = _ConditionGroupDialog(
            self,
            f"新增条件组 ({cfld})",
            self.session.cc_condition_options(cfld),
            self.session.cc_condition_label,
            self.p,
            allow_empty=False,
        )
        self.wait_window(dlg)
        if not dlg.result:
            return
        row = self.session.find_job_row(self._cur_jid)
        assert row is not None
        cur = [list(g) for g in (row.values.get(cfld, []) or [])]
        cur.append(dlg.result)
        self.session.update_job_fields(self._cur_jid, {cfld: cur})
        self._refresh_cond_trees()
        self._refresh_raw_tab_if_active(force=True)
        self._notify_changed()

    def _edit_cond_group(self, cfld: str) -> None:
        if not self.session or not self._cur_jid:
            return
        tree = self._cond_trees[cfld]
        sel = tree.selection()
        if not sel:
            return
        gi = int(sel[0].split(":")[1])
        row = self.session.find_job_row(self._cur_jid)
        assert row is not None
        cur = [list(g) for g in (row.values.get(cfld, []) or [])]
        dlg = _ConditionGroupDialog(
            self,
            f"编辑条件组 ({cfld} 组 {gi + 1})",
            self.session.cc_condition_options(cfld),
            self.session.cc_condition_label,
            self.p,
            initial_items=cur[gi],
            allow_empty=True,
        )
        self.wait_window(dlg)
        if dlg.result is None:
            return
        if dlg.result:
            cur[gi] = dlg.result
        else:
            cur.pop(gi)
        self.session.update_job_fields(self._cur_jid, {cfld: cur})
        self._refresh_cond_trees()
        self._refresh_raw_tab_if_active(force=True)
        self._notify_changed()

    def _del_cond_group(self, cfld: str) -> None:
        if not self.session or not self._cur_jid:
            return
        tree = self._cond_trees[cfld]
        sel = tree.selection()
        if not sel:
            return
        gi = int(sel[0].split(":")[1])
        row = self.session.find_job_row(self._cur_jid)
        assert row is not None
        cur = [list(g) for g in (row.values.get(cfld, []) or [])]
        if 0 <= gi < len(cur):
            cur.pop(gi)
            self.session.update_job_fields(self._cur_jid, {cfld: cur})
            self._refresh_cond_trees()
            self._refresh_raw_tab_if_active(force=True)
            self._notify_changed()

    def _restore_single_field(self, field: str) -> None:
        if not self.session or not self._cur_jid:
            return
        if not self._guard_overlapping_draft([field], f"恢复字段 {field}"):
            return
        if self.session.restore_field_vanilla(self._cur_jid, field):
            self._sync_fields_to_widgets([field])

    def _refresh_banned_tree(self) -> None:
        self.banned_tree.delete(*self.banned_tree.get_children())
        if not self.session or not self._cur_jid:
            return
        row = self.session.find_job_row(self._cur_jid)
        if row is None:
            return
        for idx, pid in enumerate(row.values.get("CC禁止キャラ", []) or []):
            self.banned_tree.insert("", "end", iid=f"BP:{idx}", text=self.session.person_name(pid), values=(pid,))

    def _add_banned_person(self) -> None:
        if not self.session or not self._cur_jid:
            return
        dlg = _SimpleListPickerDialog(self, "添加禁止转职角色", self.session.person_picker_entries(), self.p)
        self.wait_window(dlg)
        if not dlg.result:
            return
        row = self.session.find_job_row(self._cur_jid)
        assert row is not None
        cur = list(row.values.get("CC禁止キャラ", []) or [])
        if dlg.result not in cur:
            cur.append(dlg.result)
            self.session.update_job_fields(self._cur_jid, {"CC禁止キャラ": cur})
            self._refresh_banned_tree()
            self._refresh_char_link_tree()
            self._refresh_raw_tab_if_active(force=True)
            self._notify_changed()

    def _remove_banned_person(self) -> None:
        if not self.session or not self._cur_jid:
            return
        sel = self.banned_tree.selection()
        if not sel:
            return
        idx = int(sel[0].split(":")[1])
        row = self.session.find_job_row(self._cur_jid)
        assert row is not None
        cur = list(row.values.get("CC禁止キャラ", []) or [])
        if 0 <= idx < len(cur):
            cur.pop(idx)
            self.session.update_job_fields(self._cur_jid, {"CC禁止キャラ": cur})
            self._refresh_banned_tree()
            self._refresh_char_link_tree()
            self._refresh_raw_tab_if_active(force=True)
            self._notify_changed()

    def _jump_banned_person(self) -> None:
        sel = self.banned_tree.selection()
        if not sel or self._on_open_person is None:
            return
        vals = self.banned_tree.item(sel[0], "values")
        if vals and vals[0]:
            self._on_open_person(vals[0])

    def _refresh_char_link_tree(self) -> None:
        self.char_link_tree.delete(*self.char_link_tree.get_children())
        self._last_char_links = None
        if not self.session or not self._cur_jid:
            return
        links = self.session.find_job_character_links(self._cur_jid)
        self._last_char_links = links
        for key, role_lbl in (
            ("default_job", "默认兵种"),
            ("pre_default", "前期默认兵种"),
            ("post_default", "后期默认兵种"),
            ("banned", "禁止转职"),
            ("growth_list", "成长列表引用"),
            ("auto_growth_judge", "自动成长判定"),
        ):
            for idx, (cid, cname) in enumerate(links[key]):
                self.char_link_tree.insert("", "end", iid=f"CL:{key}:{idx}", text=cname, values=(role_lbl, cid))

    def _jump_linked_char(self) -> None:
        sel = self.char_link_tree.selection()
        if not sel or self._on_open_person is None:
            return
        vals = self.char_link_tree.item(sel[0], "values")
        if vals and len(vals) >= 2 and str(vals[1]).startswith("PID_"):
            self._on_open_person(str(vals[1]))

    # Mount & dismount tab helpers
    def _refresh_mount_detail(self) -> None:
        self.mount_detail_text.configure(state="normal")
        self.mount_detail_text.delete("1.0", "end")
        if self.session:
            rid = self._parse_ref_id(self._mount_vars["乗り物"].get())
            info = self.session.ride_info(rid)
            if info:
                lines = [
                    f"坐骑: {info['name']} ({info['rid']}) · 类型: {info['type']} · 固有={info['innate']} / 成长={info['growth']}",
                    f"说明: {info['description'] or '无'}",
                    f"1阶段技能: {', '.join(f'{self.session.skill_name(s)}({s})' for s in info['skills_lv1']) or '无'} | 2阶段技能: {', '.join(f'{self.session.skill_name(s)}({s})' for s in info['skills_lv2']) or '无'}",
                    f"同坐骑兵种 ({len(info['users'])}): {', '.join(f'{self.session.job_name(u)}({u})' for u in info['users'][:8])}",
                ]
                self.mount_detail_text.insert("1.0", "\n".join(lines))
            else:
                self.mount_detail_text.insert("1.0", "当前兵种未关联坐骑（步行/非骑乘）。")
        self.mount_detail_text.configure(state="disabled")

    def _refresh_dismount_diff(self) -> None:
        self.dismount_diff_text.configure(state="normal")
        self.dismount_diff_text.delete("1.0", "end")
        if not self.session or not self._cur_jid:
            self.dismount_diff_text.configure(state="disabled")
            return
        jid = self._cur_jid
        dm, explicit = self.session.dismount_of(jid)
        mt_jid = self.session.mounted_of(jid)
        if dm:
            self._dismount_status_lbl.configure(
                text=f"对应下马形态: {self.session.job_name(dm)} ({dm}) [{'显式 ref 指针' if explicit else '按命名规则匹配'}]"
            )
            partner = dm
        elif mt_jid:
            self._dismount_status_lbl.configure(
                text=f"当前为下马形态，所属骑乘兵种: {self.session.job_name(mt_jid)} ({mt_jid})"
            )
            partner = mt_jid
        else:
            self._dismount_status_lbl.configure(text="无关联下马/骑乘形态")
            self.dismount_diff_text.insert("1.0", "当前兵种没有关联的骑乘/下马形态。")
            self.dismount_diff_text.configure(state="disabled")
            return

        r1 = self.session.find_job_row(jid)
        r2 = self.session.find_job_row(partner)
        if r1 and r2:
            diffs: list[str] = []
            for fdef in self.session.field_defs():
                u = fdef.unique_name
                v1, v2 = r1.values.get(u), r2.values.get(u)
                if v1 != v2:
                    diffs.append(f"{jc.FIELD_LABELS_ZH.get(u, u)} ({u}): {v1} ↔ {v2}")
            self.dismount_diff_text.insert(
                "1.0",
                "\n".join(diffs[:40]) if diffs else "当前形态与对应形态所有字段完全一致。",
            )
        self.dismount_diff_text.configure(state="disabled")

    def _switch_to_dismount_partner(self) -> None:
        if not self.session or not self._cur_jid:
            return
        dm, _ = self.session.dismount_of(self._cur_jid)
        partner = dm or self.session.mounted_of(self._cur_jid)
        if not partner:
            messagebox.showinfo("提示", "当前兵种没有关联的骑乘或下马形态。", parent=self)
            return
        self.select_job_by_id(partner)

    # Tab 7: Raw 134 fields & reverse refs
    def _refresh_raw_tree(self) -> None:
        self.raw_tree.delete(*self.raw_tree.get_children())
        if not self.session or not self._cur_jid:
            return
        q = self._raw_search.get().strip().lower()
        only_ch = self._raw_only_changed.get()
        for item in self.session.field_comparison(self._cur_jid):
            if only_ch and not (item["changed_from_van"] or item["changed_from_mod"]):
                continue
            u = item["unique_name"]
            zh = item["zh_label"]
            if q and q not in f"{u} {item['orig_name']} {zh} {item['cur_val']}".lower():
                continue
            tags = []
            if item["changed_from_van"] or item["changed_from_mod"]:
                tags.append("changed")
            elif item["inferred"]:
                tags.append("inferred")
            self.raw_tree.insert(
                "", "end", iid=u, text=u,
                values=(zh, item["ftype"], _fmt_short(item["van_val"]), _fmt_short(item["mod_val"]), _fmt_short(item["cur_val"])),
                tags=tuple(tags),
            )

    def _edit_selected_raw_field(self) -> None:
        if not self.session or not self._cur_jid:
            return
        sel = self.raw_tree.selection()
        if not sel:
            return
        uname = sel[0]
        if not self._guard_overlapping_draft([uname], f"编辑原始字段 {uname}"):
            return
        fdef = self.session.field_def(uname)
        row = self.session.find_job_row(self._cur_jid)
        assert row is not None
        cur_val = row.values.get(uname)
        init_txt = json.dumps(cur_val, ensure_ascii=False) if isinstance(cur_val, list) else str(cur_val)
        raw = simpledialog.askstring(
            "编辑原始字段",
            f"字段: {uname} ({jc.FIELD_LABELS_ZH.get(uname, uname)})\n类型: {fdef.ftype}\n（数组请使用 JSON 格式如 [\"A\"] 或 [[\"A\",\"B\"]]）",
            initialvalue=init_txt,
            parent=self,
        )
        if raw is None:
            return
        try:
            parsed: Any = raw
            if fdef.ftype.endswith("[]") or fdef.ftype.endswith("[,]"):
                parsed = json.loads(raw) if raw.strip() else []
            self.session.update_job_fields(self._cur_jid, {uname: parsed})
            self._sync_fields_to_widgets([uname])
        except Exception as exc:
            messagebox.showerror("字段编辑失败", str(exc), parent=self)

    def _restore_selected_raw_field(self) -> None:
        sel = self.raw_tree.selection()
        if sel:
            self._restore_single_field(sel[0])

    def _refresh_refs_tree(self, *, char_links: dict[str, list[tuple[str, str]]] | None = None) -> None:
        self.refs_tree.delete(*self.refs_tree.get_children())
        self._refs_cache = []
        if not self.session or not self._cur_jid:
            return
        self._refs_cache = self.session.find_job_references(self._cur_jid, char_links=char_links)
        for idx, hit in enumerate(self._refs_cache):
            self.refs_tree.insert(
                "", "end", iid=f"REF:{idx}",
                text=hit["file"],
                values=(hit["table"], hit["key"], hit["field"], hit["detail"]),
            )

    def _jump_selected_ref(self) -> None:
        sel = self.refs_tree.selection()
        if not sel:
            return
        idx = int(sel[0].split(":")[1])
        if not (0 <= idx < len(self._refs_cache)):
            return
        hit = self._refs_cache[idx]
        if hit["target_mode"] == "job_edit":
            self.select_job_by_id(hit["key"])
        elif hit["target_mode"] == "person_edit" and self._on_open_person is not None and hit["key"].startswith("PID_"):
            self._on_open_person(hit["key"])

    # ------------------------------------------------------------------
    # Save & Export actions
    # ------------------------------------------------------------------
    def _save_to_mod(self) -> None:
        if not self.session:
            return
        if self._cur_jid:
            if not self._apply_current_form():
                return
        if not self.session.has_unsaved_changes():
            messagebox.showinfo("提示", "当前没有未保存的兵种修改。", parent=self)
            return
        try:
            rep = self.session.save_to_mod_dir()
            self._refresh_job_list(keep_jid=self._cur_jid)
            self._notify_changed()
            msg = f"已保存 {len(rep['files'])} 个文件到当前 Mod 目录。"
            if rep["g0_synced"]:
                msg += "\n已同步更新 G0 .plan 与 resources.bin。"
            messagebox.showinfo("保存成功", msg, parent=self)
            self._set_status("兵种修改已保存回当前 Mod 目录")
        except g0_plan.G0NativeCompatibilityError as exc:
            messagebox.showwarning("G0 原生 DLL 兼容性拦截", str(exc), parent=self)
        except Exception as exc:
            messagebox.showerror("保存失败", str(exc), parent=self)

    def _export_project(self) -> None:
        if not self.session:
            return
        if self._cur_jid:
            if not self._apply_current_form():
                return
        dest = filedialog.askdirectory(title="选择补丁工程输出目录", parent=self)
        if not dest:
            return
        try:
            man = self.session.export_project(Path(dest))
            messagebox.showinfo(
                "补丁工程导出成功",
                f"已导出补丁工程 '{man['name']}' 到:\n{dest}",
                parent=self,
            )
            self._set_status(f"已导出兵种补丁工程 -> {dest}")
        except Exception as exc:
            messagebox.showerror("导出补丁工程失败", str(exc), parent=self)

    def _export_romfs(self) -> None:
        if not self.session:
            return
        if self._cur_jid:
            if not self._apply_current_form():
                return
        dest = filedialog.askdirectory(title="选择 RomFS Mod 输出目录", parent=self)
        if not dest:
            return
        try:
            counts = self.session.export_romfs(Path(dest))
            rm_note = f", 已清理={counts['removed']}" if counts.get("removed") else ""
            messagebox.showinfo(
                "RomFS Mod 导出成功",
                f"已导出 RomFS Mod 到:\n{dest}\nGameData={counts['gamedata']}, Msg={counts['msg']}{rm_note}",
                parent=self,
            )
            self._set_status(f"已导出兵种 RomFS Mod -> {dest}")
        except Exception as exc:
            messagebox.showerror("导出 RomFS Mod 失败", str(exc), parent=self)
