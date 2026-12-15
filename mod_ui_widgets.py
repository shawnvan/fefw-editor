"""mod_ui_widgets.py - Shared searchable picker dialogs & small UI helpers for Mod Workbench.

Consolidates the modal pickers previously scattered across map_config_ui,
item_config_ui, person_config_ui, and job_config_ui so editor panels never need
cross-UI imports from each other.
"""
from __future__ import annotations

from pathlib import Path
import re
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from typing import Any, Callable

import game_assets as ga
from mod_ui_theme import ScrolledTreeview, SectionCard, build_fonts, style_text_widget

_DERIVED_ITEM_RE = re.compile(r"(＋[０-９0-9]+|_チュートリアル|_SC\d+|_SCXX)")
_INTERNAL_PICKER_SKILL_RE = re.compile(r"(^SID_\[e\]|^SID_>|^SID_SC\d+|_SC\d+|^SID_テスト)")

ITEM_FILTER_OPTIONS: tuple[str, ...] = (
    "常用战斗道具",
    "全部",
    "剑",
    "枪",
    "斧",
    "弓",
    "拳套",
    "黑魔法",
    "白魔法",
    "盾牌/饰品",
    "消耗品/钥匙/金块",
    "炼成材料",
    "魔物/特殊",
    "食材/礼物/任务",
)
_COMMON_COMBAT_GROUPS: set[str] = {
    "剑", "枪", "斧", "弓", "拳套", "黑魔法", "白魔法", "盾牌/饰品", "消耗品/钥匙/金块",
}

_JOB_RANK_LABELS: dict[int, str] = {
    0: "0-特殊/无职",
    1: "1-初阶",
    2: "2-中阶",
    3: "3-高阶",
    4: "4-最上级",
    5: "5-专属",
}
_JOB_SEX_LABELS: dict[int, str] = {0: "通用", 1: "仅男", 2: "仅女"}


def _has_cjk(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


def parse_code_combo(val: str) -> int:
    head = val.strip().split(" - ", 1)[0].strip()
    return int(head, 0)


def format_code_combo(code: int, mapping: dict[int, str]) -> str:
    label = mapping.get(code)
    return f"{code} - {label}" if label else str(code)


class SearchablePickerDialog(tk.Toplevel):
    """Configurable searchable/filterable modal Treeview picker base class."""

    def __init__(
        self,
        parent: tk.Misc,
        title: str,
        palette: dict[str, str],
        *,
        geometry: str = "760x580",
        minsize: tuple[int, int] = (600, 440),
        search_label: str = "搜索名称 / ID:",
        tree_heading: str = "名称",
        tree_width: int = 240,
        tree_minwidth: int = 140,
        columns: list[tuple[str, str, int, int, bool]] | None = None,
        combo_label: str | None = None,
        combo_values: tuple[str, ...] | list[str] = (),
        combo_width: int = 16,
        initial_combo: str = "",
        checkbox_text: str | None = None,
        initial_checkbox: bool = False,
        detail_placeholder: str | None = None,
        detail_wraplength: int = 880,
        clear_button_text: str | None = None,
        target_iid: str | None = None,
        max_rows: int | None = 500,
        locate_delay_ms: int | None = 30,
        show_count: bool = True,
    ) -> None:
        super().__init__(parent)
        self.title(title)
        self.geometry(geometry)
        self.minsize(*minsize)
        self.configure(bg=palette["bg"])
        self.transient(parent)
        self.grab_set()

        self.result: str | None = None
        self._target_iid: str | None = target_iid
        self._initial_locate: bool = target_iid is not None
        self._locate_after_id: str | None = None
        self._max_rows: int | None = max_rows
        self._locate_delay_ms: int | None = locate_delay_ms

        top = ttk.Frame(self, style="Card.TFrame", padding=12)
        top.pack(fill="x")

        r1 = ttk.Frame(top, style="Card.TFrame")
        r1.pack(fill="x")
        ttk.Label(r1, text=search_label, style="Card.TLabel").pack(side="left")
        self._q = tk.StringVar()
        self._q.trace_add("write", lambda *_a: self._refresh())
        ent = ttk.Entry(r1, textvariable=self._q)
        ent.pack(side="left", fill="x", expand=True, padx=(8, 10 if (combo_label or show_count) else 0))
        ent.focus_set()

        self._combo_var: tk.StringVar | None = None
        if combo_label is not None:
            ttk.Label(r1, text=combo_label, style="Card.TLabel").pack(side="left")
            self._combo_var = tk.StringVar(value=initial_combo)
            cb = ttk.Combobox(
                r1,
                textvariable=self._combo_var,
                state="readonly",
                width=combo_width,
                values=combo_values,
            )
            cb.pack(side="left", padx=(6, 0))
            cb.bind("<<ComboboxSelected>>", lambda _e: self._refresh())

        self._check_var: tk.BooleanVar | None = None
        self._count_lbl: ttk.Label | None = None
        if checkbox_text is not None:
            r2 = ttk.Frame(top, style="Card.TFrame")
            r2.pack(fill="x", pady=(8, 0))
            self._check_var = tk.BooleanVar(value=initial_checkbox)
            ttk.Checkbutton(
                r2,
                text=checkbox_text,
                variable=self._check_var,
                command=self._refresh,
            ).pack(side="left")
            if show_count:
                self._count_lbl = ttk.Label(r2, text="", style="Muted.TLabel")
                self._count_lbl.pack(side="right")
        elif show_count:
            self._count_lbl = ttk.Label(r1, text="", style="Muted.TLabel")
            self._count_lbl.pack(side="right")

        col_specs = columns or []
        col_ids = tuple(c[0] for c in col_specs)
        wrap = ScrolledTreeview(self, columns=col_ids, show="tree headings", selectmode="browse")
        wrap.pack(fill="both", expand=True, padx=12, pady=(8, 4))
        self.tree = wrap.tree
        self.tree.heading("#0", text=tree_heading, anchor="w")
        self.tree.column("#0", width=tree_width, minwidth=tree_minwidth)
        for cid, heading, width, minw, stretch in col_specs:
            self.tree.heading(cid, text=heading, anchor="w")
            self.tree.column(cid, width=width, minwidth=minw, stretch=stretch)
        self.tree.bind("<Double-1>", lambda _e: self._accept())

        self._detail_lbl: ttk.Label | None = None
        if detail_placeholder is not None:
            self.tree.bind("<<TreeviewSelect>>", self._on_select)
            detail_box = ttk.Frame(self, style="Card.TFrame", padding=(12, 8))
            detail_box.pack(fill="x", padx=12, pady=(0, 4))
            self._detail_lbl = ttk.Label(
                detail_box,
                text=detail_placeholder,
                style="Muted.TLabel",
                wraplength=detail_wraplength,
                justify="left",
            )
            self._detail_lbl.pack(anchor="w")

        btns = ttk.Frame(self, style="Card.TFrame", padding=12)
        btns.pack(fill="x")
        self._build_bottom_left(btns, clear_button_text)
        ttk.Button(btns, text="取消", command=self.destroy).pack(side="right", padx=(6, 0))
        ttk.Button(btns, text="确定", style="Accent.TButton", command=self._accept).pack(side="right")

        self._refresh()

    def _build_bottom_left(self, btns: ttk.Frame, clear_button_text: str | None) -> None:
        if clear_button_text:
            ttk.Button(btns, text=clear_button_text, command=self._clear).pack(side="left")

    def _filtered_rows(
        self, query: str, combo_val: str, check_val: bool
    ) -> tuple[list[tuple[str, str, tuple[Any, ...]]], int]:
        raise NotImplementedError

    def _format_count(self, matched: int, total: int, limit: int | None) -> str:
        suffix = f"（仅显示前 {limit} 条）" if (limit is not None and matched > limit) else ""
        return f"共 {matched} 项{suffix}"

    def _format_detail(self, iid: str) -> str | None:
        return None

    def _on_select(self, _e: tk.Event) -> None:
        if self._detail_lbl is None:
            return
        sel = self.tree.selection()
        if not sel:
            return
        text = self._format_detail(sel[0])
        if text is not None:
            self._detail_lbl.configure(text=text)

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

    def _scroll_to_iid(self, iid: str) -> None:
        self._locate_after_id = None
        try:
            if self.winfo_exists() and self.tree.winfo_exists() and self.tree.exists(iid):
                self.tree.selection_set(iid)
                self.tree.focus(iid)
                self.tree.see(iid)
                if self._detail_lbl is not None:
                    self._on_select(tk.Event())
        except tk.TclError:
            pass

    def _refresh(self) -> None:
        self.tree.delete(*self.tree.get_children())
        query = self._q.get().strip().lower()
        combo_val = self._combo_var.get() if self._combo_var is not None else ""
        check_val = bool(self._check_var.get()) if self._check_var is not None else False
        rows, total = self._filtered_rows(query, combo_val, check_val)

        matched = len(rows)
        limit = self._max_rows
        if limit is not None and self._initial_locate and self._target_iid:
            target_pos = next((i for i, r in enumerate(rows) if r[0] == self._target_iid), None)
            if target_pos is not None:
                limit = max(limit, target_pos + 80)

        shown_rows = rows[:limit] if limit is not None else rows
        for iid, text, vals in shown_rows:
            self.tree.insert("", "end", iid=iid, text=text, values=vals)

        if self._count_lbl is not None:
            self._count_lbl.configure(text=self._format_count(matched, total, limit))

        if self._initial_locate and self._target_iid and self.tree.exists(self._target_iid):
            self._initial_locate = False
            self._cancel_pending_locate()
            iid = self._target_iid
            if self._locate_delay_ms is None:
                self._locate_after_id = self.after_idle(lambda t=iid: self._scroll_to_iid(t))
            else:
                self._scroll_to_iid(iid)
                self._locate_after_id = self.after(
                    self._locate_delay_ms, lambda t=iid: self._scroll_to_iid(t)
                )

    def _on_cleared(self) -> None:
        pass

    def _on_accepted(self, iid: str) -> None:
        pass

    def _clear(self) -> None:
        self.result = ""
        self._on_cleared()
        self.destroy()

    def _accept(self) -> None:
        sel = self.tree.selection()
        if not sel:
            return
        self.result = sel[0]
        self._on_accepted(sel[0])
        self.destroy()

    def _confirm(self) -> None:
        self._accept()


class SimpleListPickerDialog(SearchablePickerDialog):
    """Generic searchable 2-column picker for `(key, label)` entries (e.g. PID_* / JID_*)."""

    def __init__(
        self,
        parent: tk.Misc,
        title: str,
        entries: list[tuple[str, str]],
        palette: dict[str, str],
        *,
        initial_value: str | None = None,
    ) -> None:
        self._entries = entries
        init_key = initial_value.strip() if initial_value else ""
        target = init_key if any(k == init_key for k, _nm in entries) else None
        super().__init__(
            parent,
            title,
            palette,
            geometry="620x480",
            minsize=(480, 360),
            search_label="搜索名称 / ID:",
            tree_heading="名称",
            tree_width=260,
            tree_minwidth=140,
            columns=[("id", "内部编号", 260, 140, True)],
            target_iid=target,
            max_rows=None,
            show_count=False,
        )

    def _filtered_rows(
        self, query: str, combo_val: str, check_val: bool
    ) -> tuple[list[tuple[str, str, tuple[Any, ...]]], int]:
        rows: list[tuple[str, str, tuple[Any, ...]]] = []
        for key, name in self._entries:
            if query and query not in f"{name} {key}".lower():
                continue
            rows.append((key, name, (key,)))
        return rows, len(self._entries)


class ItemPickerDialog(SearchablePickerDialog):
    """Searchable & filterable modal picker for IID_* items."""

    def __init__(
        self,
        parent: tk.Misc,
        title: str,
        entries: list[tuple[str, str, str, str]],
        palette: dict[str, str],
        *,
        initial_value: str | None = None,
    ) -> None:
        self._entries = entries
        init_key = initial_value.strip() if initial_value else ""
        matched = next((e for e in entries if e[0] == init_key), None)
        init_cat = "常用战斗道具"
        init_hide_derived = True
        if matched is not None:
            key, _zh, fg, _kl = matched
            if _DERIVED_ITEM_RE.search(key):
                init_hide_derived = False
            if fg not in _COMMON_COMBAT_GROUPS:
                init_cat = fg if fg in ITEM_FILTER_OPTIONS else "全部"

        super().__init__(
            parent,
            title,
            palette,
            geometry="760x580",
            minsize=(600, 440),
            search_label="搜索名称或编号:",
            tree_heading="道具名称",
            tree_width=240,
            tree_minwidth=140,
            columns=[
                ("cat", "类型", 105, 75, False),
                ("key", "内部编号 (IID)", 310, 160, True),
            ],
            combo_label="分类:",
            combo_values=ITEM_FILTER_OPTIONS,
            combo_width=16,
            initial_combo=init_cat,
            checkbox_text="隐藏锻造(+1~+9)、教程与关卡衍生条目",
            initial_checkbox=init_hide_derived,
            clear_button_text="清空槽位",
            target_iid=init_key if matched is not None else None,
            max_rows=500,
            locate_delay_ms=30,
        )
        self._cat = self._combo_var
        self._hide_derived = self._check_var

    def _filtered_rows(
        self, query: str, combo_val: str, check_val: bool
    ) -> tuple[list[tuple[str, str, tuple[Any, ...]]], int]:
        rows: list[tuple[str, str, tuple[Any, ...]]] = []
        for key, zh, fg, kl in self._entries:
            if check_val and _DERIVED_ITEM_RE.search(key):
                continue
            if combo_val == "常用战斗道具":
                if fg not in _COMMON_COMBAT_GROUPS:
                    continue
            elif combo_val != "全部" and fg != combo_val:
                continue
            if query and query not in key.lower() and query not in zh.lower() and query not in kl.lower():
                continue
            rows.append((key, zh, (kl, key)))
        return rows, len(self._entries)


class SkillPickerDialog(SearchablePickerDialog):
    """Searchable modal picker for SID_* skills with Chinese names & effect details."""

    def __init__(
        self,
        parent: tk.Misc,
        title: str,
        skills: list[tuple[str, str, str]],
        palette: dict[str, str],
        *,
        initial_value: str | None = None,
    ) -> None:
        self._skills = skills
        self._skill_by_sid = {sid: (zh, summary) for sid, zh, summary in skills}
        target_sid: str | None = None
        if initial_value:
            for tok in re.split(r"[,，&]+", initial_value):
                t = tok.strip()
                if t in self._skill_by_sid:
                    target_sid = t
                    break
        init_hide_internal = True
        if target_sid:
            zh, summary = self._skill_by_sid[target_sid]
            if self._is_internal_or_empty(target_sid, zh, summary):
                init_hide_internal = False

        super().__init__(
            parent,
            title,
            palette,
            geometry="940x640",
            minsize=(720, 480),
            search_label="搜索特技名称 / 效果 / 编号:",
            tree_heading="特技名称",
            tree_width=190,
            tree_minwidth=120,
            columns=[
                ("summary", "效果与数值说明", 450, 180, True),
                ("sid", "内部编号", 230, 140, True),
            ],
            checkbox_text="隐藏内部演出([e])/无效果说明标记",
            initial_checkbox=init_hide_internal,
            detail_placeholder="请在上方列表中选择一个特技以查看完整效果说明",
            detail_wraplength=880,
            clear_button_text="清空",
            target_iid=target_sid,
            max_rows=500,
            locate_delay_ms=30,
        )
        self._target_sid = target_sid
        self._hide_internal = self._check_var

    @staticmethod
    def _is_internal_or_empty(sid: str, zh: str, summary: str) -> bool:
        if _INTERNAL_PICKER_SKILL_RE.search(sid):
            return True
        return not summary or summary == "武器/特技内部条件标记"

    def _format_detail(self, iid: str) -> str | None:
        zh, summary = self._skill_by_sid.get(iid, (iid, ""))
        return f"{zh} ({iid})：{summary or '无额外效果说明'}"

    def _format_count(self, matched: int, total: int, limit: int | None) -> str:
        suffix = f"（仅显示前 {limit} 条）" if (limit is not None and matched > limit) else ""
        return f"{matched} 项{suffix}"

    def _filtered_rows(
        self, query: str, combo_val: str, check_val: bool
    ) -> tuple[list[tuple[str, str, tuple[Any, ...]]], int]:
        filtered: list[tuple[str, str, str]] = []
        for sid, zh, summary in self._skills:
            if check_val and self._is_internal_or_empty(sid, zh, summary):
                continue
            if query and query not in sid.lower() and query not in zh.lower() and query not in summary.lower():
                continue
            filtered.append((sid, zh, summary))
        filtered.sort(
            key=lambda item: (
                1 if self._is_internal_or_empty(*item) else 0,
                0 if _has_cjk(item[1]) else 1,
            )
        )
        return [(sid, zh, (summary, sid)) for sid, zh, summary in filtered], len(self._skills)


class JobPickerDialog(SearchablePickerDialog):
    """Searchable & rank-filterable modal picker for JID_* jobs."""

    def __init__(
        self,
        parent: tk.Misc,
        title: str,
        entries: list[dict[str, Any]],
        palette: dict[str, str],
        *,
        initial_value: str | None = None,
        show_dismount_option: bool = False,
    ) -> None:
        self._entries = entries
        self.include_dismount: bool = False
        self._show_dismount_option = show_dismount_option

        init_jid = ""
        if initial_value:
            cand = initial_value.split(" — ", 1)[0].strip()
            init_jid = cand if cand.startswith("JID_") else f"JID_{cand}"
        matched = next((e for e in entries if e["jid"] == init_jid), None)
        init_hide_extra = True
        if matched is not None and (
            matched["is_dismount"]
            or (matched["rank"] == 0 and matched["jid"] not in ("JID_無職", "JID_無し"))
        ):
            init_hide_extra = False

        rank_opts = ["全部阶位"] + [_JOB_RANK_LABELS[k] for k in sorted(_JOB_RANK_LABELS)]
        super().__init__(
            parent,
            title,
            palette,
            geometry="820x580",
            minsize=(640, 440),
            search_label="搜索兵种名称 / JID:",
            tree_heading="兵种名称",
            tree_width=180,
            tree_minwidth=110,
            columns=[
                ("rank", "阶位", 95, 70, False),
                ("sex", "性别", 65, 50, False),
                ("mount", "坐骑/下马形态", 170, 110, True),
                ("jid", "内部编号 (JID)", 210, 130, True),
            ],
            combo_label="阶位:",
            combo_values=rank_opts,
            combo_width=13,
            initial_combo="全部阶位",
            checkbox_text="隐藏魔兽/敌人专用与「下馬」衍生条目",
            initial_checkbox=init_hide_extra,
            clear_button_text=None if show_dismount_option else "清空",
            target_iid=init_jid if matched is not None else None,
            max_rows=None,
            locate_delay_ms=None,
        )
        self._target_jid = init_jid if matched is not None else None
        self._rank_var = self._combo_var
        self._hide_extra = self._check_var

    def _build_bottom_left(self, btns: ttk.Frame, clear_button_text: str | None) -> None:
        self._add_dismount_var = tk.BooleanVar(master=self, value=True)
        if self._show_dismount_option:
            ttk.Checkbutton(
                btns,
                text="若含骑乘/飞行形态，自动附带对应「下馬」兵种",
                variable=self._add_dismount_var,
            ).pack(side="left")
        else:
            super()._build_bottom_left(btns, clear_button_text)

    def _format_count(self, matched: int, total: int, limit: int | None) -> str:
        return f"显示 {matched} / {total} 个兵种"

    def _filtered_rows(
        self, query: str, combo_val: str, check_val: bool
    ) -> tuple[list[tuple[str, str, tuple[Any, ...]]], int]:
        want_rank: int | None = None
        for rk, lbl in _JOB_RANK_LABELS.items():
            if lbl == combo_val:
                want_rank = rk
                break
        rows: list[tuple[str, str, tuple[Any, ...]]] = []
        for e in self._entries:
            jid = e["jid"]
            if check_val:
                if e["is_dismount"]:
                    continue
                if e["rank"] == 0 and jid not in ("JID_無職", "JID_無し"):
                    continue
            if want_rank is not None and e["rank"] != want_rank:
                continue
            if query and query not in jid.lower() and query not in e["name"].lower():
                continue
            rk_lbl = _JOB_RANK_LABELS.get(e["rank"], str(e["rank"]))
            sx_lbl = _JOB_SEX_LABELS.get(e["sex"], str(e["sex"]))
            if e["dismount_jid"]:
                m_lbl = f"有下马 ({e['dismount_jid'].removeprefix('JID_')})"
            elif e["is_dismount"]:
                m_lbl = "下马形态"
            elif e["mount"]:
                m_lbl = e["mount"]
            else:
                m_lbl = "-"
            rows.append((jid, e["name"], (rk_lbl, sx_lbl, m_lbl, jid)))
        return rows, len(self._entries)

    def _on_cleared(self) -> None:
        self.include_dismount = False

    def _on_accepted(self, iid: str) -> None:
        self.include_dismount = bool(self._add_dismount_var.get())


class TreeThumbHydrator:
    """Async batched Treeview thumbnail loader with PhotoImage ref cache & timer cleanup."""

    def __init__(
        self,
        owner: tk.Misc,
        get_tree: Callable[[], ttk.Treeview | None],
        load_thumb: Callable[[Any], tk.PhotoImage | None],
        *,
        is_active: Callable[[], bool] | None = None,
        batch_size: int = 32,
        delay_ms: int = 14,
    ) -> None:
        self._owner = owner
        self._get_tree = get_tree
        self._load_thumb = load_thumb
        self._is_active = is_active
        self._batch_size = batch_size
        self._delay_ms = delay_ms
        self.refs: dict[Any, tk.PhotoImage] = {}
        self._queue: list[Any] = []
        self._after_id: str | None = None

    def cancel(self) -> None:
        if self._after_id is not None:
            try:
                self._owner.after_cancel(self._after_id)
            except tk.TclError:
                pass
            self._after_id = None
        self._queue.clear()

    def clear_refs(self) -> None:
        self.refs.clear()

    def get_or_load(self, key: Any, loader: Callable[[], tk.PhotoImage | None]) -> tk.PhotoImage | None:
        cached = self.refs.get(key)
        if cached is not None:
            return cached
        img = loader()
        if img is not None:
            self.refs[key] = img
        return img

    def enqueue(self, items: list[Any]) -> None:
        self.cancel()
        if not items:
            return
        self._queue = list(items)
        self._after_id = self._owner.after(self._delay_ms, self._step)

    def _step(self) -> None:
        self._after_id = None
        if not self._queue or (self._is_active is not None and not self._is_active()):
            return
        tree = self._get_tree()
        if tree is None:
            return
        batch = self._queue[: self._batch_size]
        del self._queue[: self._batch_size]
        for entry in batch:
            tree_iid, disp_name = entry[0], entry[1]
            if not tree.exists(tree_iid):
                continue
            thumb = self._load_thumb(entry)
            if thumb is not None:
                try:
                    tree.item(tree_iid, image=thumb, text=f" {disp_name}")
                except tk.TclError:
                    pass
        if self._queue:
            self._after_id = self._owner.after(self._delay_ms, self._step)


def draw_icon_backdrop(canvas: tk.Canvas, palette: dict[str, str], w: int = 48, h: int = 48) -> None:
    canvas.delete("all")
    bg = palette.get("raised", palette.get("canvas_bg", palette["card"]))
    canvas.create_rectangle(0, 0, w, h, fill=bg, outline="")


def render_icon_preview(
    canvas: tk.Canvas,
    meta_lbl: ttk.Label,
    palette: dict[str, str],
    res: Any,
    *,
    arc_available: bool,
    arc_filename: str,
    explicit_name: str,
    row_key: str,
    auto_tag: str = "自动匹配",
    canvas_size: int = 48,
    icon_size: int = 42,
) -> tk.PhotoImage | None:
    """Render an in-game icon (or diagnostic fallback text) onto a preview canvas + label."""
    draw_icon_backdrop(canvas, palette, canvas_size, canvas_size)
    half = canvas_size // 2
    if res is not None and res.pil_image is not None:
        photo = ga.pil_to_tk_photo(
            res.pil_image, icon_size, icon_size, upscale_pixel_art=(res.width <= 32 and res.height <= 32)
        )
        canvas.create_image(half, half, image=photo, anchor="center")
        if res.match_mode == "explicit_fallback":
            meta_lbl.configure(
                text=f"⚠ 指定图标「{res.missing_explicit}」不存在，当前显示默认图标: {res.note} ({res.width}×{res.height})",
                foreground=palette["modified"],
            )
        else:
            src_tag = "显式指定" if res.match_mode == "explicit" else auto_tag
            meta_lbl.configure(
                text=f"游戏内图标: {res.note} ({res.width}×{res.height} · {src_tag} · {res.source_label})",
                foreground=palette["muted"],
            )
        return photo
    canvas.create_text(half, half, text="—", fill=palette["faint"])
    if not ga.can_decode_bntx():
        meta_lbl.configure(
            text=f"游戏内图标: 缺少解码库 ({', '.join(ga.missing_decode_deps())})",
            foreground=palette["muted"],
        )
    elif not arc_available:
        meta_lbl.configure(
            text=f"游戏内图标: 未找到 {arc_filename}（可点右侧「指定 RomFS…」）",
            foreground=palette["muted"],
        )
    elif explicit_name:
        meta_lbl.configure(
            text=f"⚠ 指定图标「{explicit_name}」不存在且无默认回退图标",
            foreground=palette["danger"],
        )
    else:
        meta_lbl.configure(
            text=f"游戏内图标: 无匹配贴图 ({row_key})",
            foreground=palette["muted"],
        )
    return None


class BaseModEditorFrame(ttk.Frame):
    """Shared base class for Mod Workbench editor panels (lifecycle, export bar, RomFS picker, theming)."""

    _managed_after_attrs: tuple[str, ...] = ()

    def __init__(
        self,
        master: tk.Misc,
        palette: dict[str, str],
        status_cb: Callable[[str], None],
        *,
        on_session_saved: Callable[[], None] | None = None,
        on_romfs_change: Callable[[Path | None], None] | None = None,
    ) -> None:
        super().__init__(master)
        self.p = palette
        self._set_status = status_cb
        self._on_session_saved = on_session_saved
        self._on_romfs_change = on_romfs_change
        self.session: Any = None
        self._thumb_hydrators: list[TreeThumbHydrator] = []

    def _register_hydrator(self, hydrator: TreeThumbHydrator) -> TreeThumbHydrator:
        self._thumb_hydrators.append(hydrator)
        return hydrator

    def _cancel_after_attr(self, attr: str) -> None:
        aid = getattr(self, attr, None)
        if aid is not None:
            try:
                self.after_cancel(aid)
            except tk.TclError:
                pass
            setattr(self, attr, None)

    def _cancel_pending_timers(self) -> None:
        for attr in self._managed_after_attrs:
            self._cancel_after_attr(attr)
        for hydrator in self._thumb_hydrators:
            hydrator.cancel()

    def destroy(self) -> None:
        self._cancel_pending_timers()
        super().destroy()

    def _restyle_canvases(self, *canvases: tk.Canvas | None) -> None:
        bg = self.p.get("canvas_bg", self.p["card"])
        border = self.p["border"]
        for cv in canvases:
            if cv is None:
                continue
            try:
                cv.configure(bg=bg, highlightbackground=border)
            except tk.TclError:
                pass

    def _build_export_bar(
        self,
        parent: tk.Misc | None = None,
        *,
        style: str = "Section.TFrame",
        padding: tuple[int, ...] = (12, 8),
        pack_pady: tuple[int, int] | int = (8, 0),
        initial_text: str = "未改动",
        include_save: bool = True,
        project_btn_style: str | None = None,
        extra_buttons: tuple[tuple[str, Callable[[], None]], ...] = (),
    ) -> ttk.Frame:
        exp = ttk.Frame(parent or self, style=style, padding=padding)
        exp.pack(fill="x", pady=pack_pady)
        self.dirty_lbl = ttk.Label(exp, text=initial_text, style="Muted.TLabel")
        self.dirty_lbl.pack(side="left")
        ttk.Button(exp, text="导出 romfs/ Mod…", style="Accent.TButton", command=self._export_romfs).pack(side="right")
        proj_kw: dict[str, Any] = {"text": "保存补丁工程…", "command": self._export_project}
        if project_btn_style:
            proj_kw["style"] = project_btn_style
        ttk.Button(exp, **proj_kw).pack(side="right", padx=(0, 8))
        if include_save:
            ttk.Button(exp, text="保存回当前 Mod 目录…", command=self._save_to_mod).pack(side="right", padx=(0, 8))
        for label, cmd in extra_buttons:
            ttk.Button(exp, text=label, command=cmd).pack(side="right", padx=(0, 8))
        return exp

    def _pick_romfs_dir_dialog(self, title: str) -> None:
        picked = filedialog.askdirectory(title=title, parent=self)
        if not picked:
            return
        self.set_romfs_dir(Path(picked))  # type: ignore[attr-defined]
        self._set_status(f"已设置素材 RomFS: {picked}")

    def _show_result_modal(
        self,
        ok_title: str,
        warn_title: str,
        body: str,
        warnings: list[str] | None = None,
    ) -> None:
        if warnings:
            body += "\n\n⚠ 注意：\n" + "\n".join(f"• {w}" for w in warnings[:6])
            messagebox.showwarning(warn_title, body, parent=self)
        else:
            messagebox.showinfo(ok_title, body, parent=self)

    def _run_save_to_mod(
        self,
        *,
        format_msg: Callable[[dict[str, Any]], str],
        pre_check: Callable[[], bool] | None = None,
        require_mod_root: bool = False,
        confirm_note_fn: Callable[[], str] | None = None,
        require_unsaved_msg: str | None = None,
        on_saved: Callable[[dict[str, Any]], None] | None = None,
        ok_title: str = "保存成功",
        warn_title: str = "保存完成（含素材提示）",
        status_msg_fn: Callable[[dict[str, Any]], str] | None = None,
        warn_exc_types: tuple[tuple[type[BaseException], str], ...] = (),
    ) -> None:
        if not self.session:
            return
        if pre_check is not None and not pre_check():
            return
        if require_mod_root and getattr(self.session, "mod_data_root", None) is None:
            messagebox.showinfo("提示", "当前未加载 Mod 目录，请使用「导出 romfs/ Mod…」。", parent=self)
            return
        if require_unsaved_msg and not self.session.has_unsaved_changes():
            messagebox.showinfo("提示", require_unsaved_msg, parent=self)
            return
        if confirm_note_fn is not None:
            target = self.session.mod_data_root
            if not messagebox.askyesno("确认保存回 Mod 目录", f"将保存修改到：\n{target}{confirm_note_fn()}", parent=self):
                return
        try:
            res = self.session.save_to_mod_dir()
        except Exception as exc:
            for exc_cls, title in warn_exc_types:
                if isinstance(exc, exc_cls):
                    messagebox.showwarning(title, str(exc), parent=self)
                    return
            messagebox.showerror("保存失败", str(exc), parent=self)
            return
        if on_saved is not None:
            on_saved(res)
        if status_msg_fn is not None:
            self._set_status(status_msg_fn(res))
        self._show_result_modal(ok_title, warn_title, format_msg(res), res.get("warnings"))

    def _run_export_project(
        self,
        *,
        format_msg: Callable[[dict[str, Any], Path], str],
        pre_check: Callable[[], bool] | None = None,
        dialog_title: str = "选择补丁工程保存目录",
        ok_title: str = "导出成功",
        warn_title: str = "导出完成（含素材提示）",
        err_title: str = "导出补丁工程失败",
        status_prefix: str = "已导出补丁工程",
    ) -> None:
        if not self.session:
            return
        if pre_check is not None and not pre_check():
            return
        dest = filedialog.askdirectory(title=dialog_title, parent=self)
        if not dest:
            return
        dest_path = Path(dest)
        try:
            manifest = self.session.export_project(dest_path)
        except Exception as exc:
            self._set_status(f"{err_title}：{exc}")
            messagebox.showerror(err_title, str(exc), parent=self)
            return
        self._set_status(f"{status_prefix} -> {dest}")
        self._show_result_modal(ok_title, warn_title, format_msg(manifest, dest_path), manifest.get("warnings"))

    def _run_export_romfs(
        self,
        *,
        format_msg: Callable[[dict[str, Any], Path], str],
        pre_check: Callable[[], bool] | None = None,
        dialog_title: str = "选择导出 romfs/ Mod 目录",
        append_romfs: bool = True,
        export_kwargs: dict[str, Any] | None = None,
        ok_title: str = "导出成功",
        warn_title: str = "导出完成（含素材提示）",
        err_title: str = "导出 romfs Mod 失败",
        status_prefix: str = "已导出 romfs Mod",
    ) -> None:
        if not self.session:
            return
        if pre_check is not None and not pre_check():
            return
        dest = filedialog.askdirectory(title=dialog_title, parent=self)
        if not dest:
            return
        out_dir = Path(dest)
        if append_romfs and out_dir.name != "romfs":
            out_dir = out_dir / "romfs"
        try:
            counts = self.session.export_romfs(out_dir, **(export_kwargs or {}))
        except Exception as exc:
            self._set_status(f"{err_title}：{exc}")
            messagebox.showerror(err_title, str(exc), parent=self)
            return
        self._set_status(f"{status_prefix} -> {out_dir}")
        self._show_result_modal(ok_title, warn_title, format_msg(counts, out_dir), counts.get("warnings"))


# ---------------------------------------------------------------------------
# Lightweight declarative form & raw-fields UI helpers
# ---------------------------------------------------------------------------

def build_entry_grid(
    parent: tk.Misc,
    specs: list[tuple[Any, ...]] | tuple[tuple[Any, ...], ...],
    var_fn: Callable[[str], tk.StringVar],
    *,
    cols: int = 3,
    entry_width: int = 7,
    pad_x: tuple[int, int] = (4, 10),
    pady: int = 4,
    pack_pady: tuple[int, int] | int = 0,
    label_first: bool = False,
) -> ttk.Frame:
    """Build a responsive multi-column Label+Entry grid from `(field_name, label, ...)` specs."""
    grid = ttk.Frame(parent, style="Card.TFrame")
    grid.pack(fill="x", pady=pack_pady)
    for idx, spec in enumerate(specs):
        lbl_raw, fname = (spec[0], spec[1]) if label_first else (spec[1], spec[0])
        lbl_txt = lbl_raw if str(lbl_raw).endswith((":", "：")) else f"{lbl_raw}:"
        r, c = divmod(idx, cols)
        ttk.Label(grid, text=lbl_txt, style="Muted.TLabel").grid(row=r, column=c * 2, sticky="w", pady=pady)
        ttk.Entry(grid, textvariable=var_fn(fname), width=entry_width).grid(
            row=r, column=c * 2 + 1, sticky="we", padx=pad_x, pady=pady
        )
    for c in range(cols):
        grid.columnconfigure(c * 2 + 1, weight=1)
    return grid


def build_ref_and_raw_tab(
    notebook: Any,
    tab_title: str,
    palette: dict[str, str],
    raw_q_var: tk.StringVar,
    *,
    ref_subtitle: str,
    raw_title: str,
    raw_subtitle: str = "支持按字段名或数值过滤",
) -> tuple[tk.Text, ttk.Treeview]:
    """Build a standard split tab with cross-reference preview text + filterable raw-fields Treeview."""
    tab = ttk.Frame(notebook, style="TFrame", padding=8)
    notebook.add(tab, text=tab_title)

    pw = ttk.PanedWindow(tab, orient="vertical")
    pw.pack(fill="both", expand=True)

    ref_card = SectionCard(pw, "跨表关联引用", subtitle=ref_subtitle)
    pw.add(ref_card, weight=1)
    ref_in = ref_card.content
    ref_in.columnconfigure(0, weight=1)
    ref_in.rowconfigure(0, weight=1)
    fonts = build_fonts()
    ref_text = tk.Text(ref_in, height=5, width=20, wrap="word")
    style_text_widget(ref_text, palette, fonts.small)
    rsb = ttk.Scrollbar(ref_in, orient="vertical", command=ref_text.yview)
    ref_text.configure(yscrollcommand=rsb.set)
    ref_text.grid(row=0, column=0, sticky="nsew")
    rsb.grid(row=0, column=1, sticky="ns")

    fld_card = SectionCard(pw, raw_title, subtitle=raw_subtitle)
    pw.add(fld_card, weight=3)
    fld_in = fld_card.content

    fbar = ttk.Frame(fld_in, style="Card.TFrame")
    fbar.pack(fill="x", pady=(0, 6))
    ttk.Label(fbar, text="过滤字段:", style="Muted.TLabel").pack(side="left")
    ttk.Entry(fbar, textvariable=raw_q_var).pack(side="left", fill="x", expand=True, padx=(6, 0))

    raw_wrap = ScrolledTreeview(
        fld_in, columns=("ftype", "vanilla", "current"), show="tree headings", selectmode="browse"
    )
    raw_wrap.pack(fill="both", expand=True)
    raw_tree = raw_wrap.tree
    raw_tree.heading("#0", text="字段名", anchor="w")
    raw_tree.heading("ftype", text="类型", anchor="w")
    raw_tree.heading("vanilla", text="原版值", anchor="w")
    raw_tree.heading("current", text="当前值", anchor="w")
    raw_tree.column("#0", width=180, minwidth=120)
    raw_tree.column("ftype", width=78, minwidth=60, stretch=False)
    raw_tree.column("vanilla", width=220, minwidth=120)
    raw_tree.column("current", width=240, minwidth=140)
    raw_tree.tag_configure("changed", foreground=palette["modified"])
    return ref_text, raw_tree


def filter_raw_fields_tree(
    tree: ttk.Treeview,
    query_var: tk.StringVar,
    cache: list[tuple[str, str, str, str, bool]],
    *,
    use_key_as_iid: bool = False,
) -> None:
    """Populate a 4-column raw-fields Treeview from `(label, ftype, col2, col3, changed)` cache."""
    tree.delete(*tree.get_children())
    q = query_var.get().strip().lower()
    for flabel, ftype, col2, col3, changed in cache:
        if q and q not in flabel.lower() and q not in col2.lower() and q not in col3.lower():
            continue
        kw: dict[str, Any] = {
            "text": flabel,
            "values": (ftype, col2, col3),
            "tags": ("changed",) if changed else (),
        }
        if use_key_as_iid:
            kw["iid"] = flabel
        tree.insert("", "end", **kw)
