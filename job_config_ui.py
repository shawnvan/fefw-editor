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

import mod_ref_ui as guard_ui

import json
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk
from typing import Any, Callable

import g0_plan
import game_assets as ga
import job_config as jc
import mod_ref_index as mri
from mod_ui_theme import ModernTabs, ScrollablePanel, ScrolledTreeview, SectionCard, style_text_widget
from mod_ui_widgets import (
    BaseModEditorFrame,
    ItemPickerDialog,
    JobPickerDialog,
    SimpleListPickerDialog,
    SkillPickerDialog,
    TreeThumbHydrator,
    draw_icon_backdrop,
    render_icon_preview,
)


def _fmt_short(val: Any) -> str:
    if val is None:
        return "—"
    if isinstance(val, list):
        return json.dumps(val, ensure_ascii=False)
    return str(val)


class _SimpleListPickerDialog(SimpleListPickerDialog):
    """Generic searchable picker for PID_* characters or JID_* jobs."""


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


class _MultiJobPickerDialog(tk.Toplevel):
    """Searchable multi-select checklist dialog for selecting arbitrary JID_* targets."""

    def __init__(
        self,
        parent: tk.Misc,
        session: jc.JobConfigSession,
        palette: dict[str, str],
        *,
        initial_jids: list[str] | None = None,
    ) -> None:
        super().__init__(parent)
        self.title("自定义多选兵种")
        self.geometry("680x500")
        self.minsize(560, 400)
        self.configure(bg=palette["bg"])
        self.transient(parent)
        self.grab_set()
        self.result: list[str] | None = None
        self._session = session
        self._statuses = [st for st in session.all_job_statuses() if st.category != "placeholder"]
        self._checked: set[str] = set(initial_jids or ())

        top = ttk.Frame(self, style="Card.TFrame", padding=(12, 10))
        top.pack(fill="x")
        r1 = ttk.Frame(top, style="Card.TFrame")
        r1.pack(fill="x", pady=(0, 6))
        ttk.Label(r1, text="搜索兵种名称 / JID:", style="Card.TLabel").pack(side="left")
        self._q = tk.StringVar()
        self._q.trace_add("write", lambda *_a: self._refresh())
        ent = ttk.Entry(r1, textvariable=self._q)
        ent.pack(side="left", fill="x", expand=True, padx=(8, 8))
        ent.focus_set()
        self._count_lbl = ttk.Label(r1, text="", style="Muted.TLabel")
        self._count_lbl.pack(side="right")

        r2 = ttk.Frame(top, style="Card.TFrame")
        r2.pack(fill="x")
        self._inc_dm = tk.BooleanVar(value=False)
        self._inc_en = tk.BooleanVar(value=False)
        ttk.Checkbutton(r2, text="显示下马形态", variable=self._inc_dm, command=self._refresh).pack(side="left")
        ttk.Checkbutton(r2, text="显示敌方/魔兽", variable=self._inc_en, command=self._refresh).pack(side="left", padx=(8, 12))
        ttk.Button(r2, text="全选当前列表", style="Small.TButton", command=self._select_all_visible).pack(side="left", padx=(0, 4))
        ttk.Button(r2, text="清空勾选", style="Small.TButton", command=self._clear_all).pack(side="left")

        wrap = ScrolledTreeview(self, columns=("rank", "cat", "jid"), show="tree headings", selectmode="browse")
        wrap.pack(fill="both", expand=True, padx=12, pady=(4, 6))
        self.tree = wrap.tree
        self.tree.heading("#0", text="选择 / 兵种名称", anchor="w")
        self.tree.heading("rank", text="阶位", anchor="w")
        self.tree.heading("cat", text="分类", anchor="w")
        self.tree.heading("jid", text="JID", anchor="w")
        self.tree.column("#0", width=220, minwidth=140)
        self.tree.column("rank", width=80, stretch=False)
        self.tree.column("cat", width=80, stretch=False)
        self.tree.column("jid", width=210, minwidth=130)
        self.tree.bind("<ButtonRelease-1>", self._toggle_selected)
        self.tree.bind("<space>", self._toggle_selected)

        btns = ttk.Frame(self, style="Card.TFrame", padding=(12, 8))
        btns.pack(fill="x")
        ttk.Label(btns, text="提示：点击任意行即可勾选 / 取消勾选", style="Muted.TLabel").pack(side="left")
        ttk.Button(btns, text="取消", command=self.destroy).pack(side="right", padx=(6, 0))
        ttk.Button(btns, text="确定", style="Accent.TButton", command=self._confirm).pack(side="right")

        self._refresh()

    def _refresh(self) -> None:
        self.tree.delete(*self.tree.get_children())
        q = self._q.get().strip().lower()
        inc_dm = self._inc_dm.get()
        inc_en = self._inc_en.get()
        cat_zh = {"playable": "可用", "dismount": "下马", "enemy": "敌方"}
        for st in self._statuses:
            if st.category == "dismount" and not inc_dm and st.jid not in self._checked:
                continue
            if st.category == "enemy" and not inc_en and st.jid not in self._checked:
                continue
            if q and q not in f"{st.zh_name} {st.jid}".lower():
                continue
            mark = "[✓]" if st.jid in self._checked else "[ ]"
            self.tree.insert(
                "",
                "end",
                iid=st.jid,
                text=f"{mark} {st.zh_name}",
                values=(jc.RANK_LABELS.get(st.rank, str(st.rank)), cat_zh.get(st.category, st.category), st.jid),
            )
        self._count_lbl.configure(text=f"已选 {len(self._checked)} 个兵种")

    def _toggle_selected(self, _e=None) -> None:
        sel = self.tree.selection()
        if not sel:
            return
        jid = sel[0]
        if jid in self._checked:
            self._checked.remove(jid)
        else:
            self._checked.add(jid)
        st = next((s for s in self._statuses if s.jid == jid), None)
        if st is not None:
            mark = "[✓]" if jid in self._checked else "[ ]"
            self.tree.item(jid, text=f"{mark} {st.zh_name}")
        self._count_lbl.configure(text=f"已选 {len(self._checked)} 个兵种")

    def _select_all_visible(self) -> None:
        for jid in self.tree.get_children():
            self._checked.add(jid)
        self._refresh()

    def _clear_all(self) -> None:
        self._checked.clear()
        self._refresh()

    def _confirm(self) -> None:
        order = [st.jid for st in self._statuses]
        self.result = [jid for jid in order if jid in self._checked]
        self.destroy()


class _BatchEditJobsDialog(tk.Toplevel):
    """Modal batch editor for Job.bin supporting scopes, presets, dry-run preview, and atomic apply."""

    _SCOPE_OPTIONS: tuple[tuple[str, str], ...] = (
        ("playable", "全部正常可用兵种"),
        ("filtered", "当前左侧筛选结果"),
        ("current", "当前选中兵种"),
        ("all", "全部兵种（不含占位）"),
        ("custom", "自定义多选兵种"),
    )

    _OP_OPTIONS: tuple[tuple[str, str], ...] = (
        ("stat_group", "能力与成长（基础/补正/上限/成长率等）"),
        ("move", "移动力（总移动 / 移動#2 / 移動 / 上限）"),
        ("sex", "性别限制 (性別)"),
        ("weapon", "武器与魔法资质"),
        ("skill", "技能与战技"),
        ("cc_cond", "转职条件 (CC必要/秘匿条件)"),
        ("cc_item", "转职道具 (CC必要アイテム)"),
        ("cc_banned", "禁止转职角色 (CC禁止キャラ)"),
    )

    def __init__(
        self,
        parent: tk.Misc,
        session: jc.JobConfigSession,
        palette: dict[str, str],
        *,
        current_jid: str | None = None,
        filtered_jids: list[str] | None = None,
        initial_op: str | None = None,
    ) -> None:
        super().__init__(parent)
        self.title("兵种批量修改")
        self.geometry("760x660")
        self.minsize(660, 560)
        self.configure(bg=palette["bg"])
        self.transient(parent)
        self.grab_set()
        self.p = palette
        self.session = session
        self._current_jid = current_jid
        self._filtered_jids = list(filtered_jids or ())
        self._custom_jids: list[str] = [current_jid] if current_jid else []
        self.result: dict[str, Any] | None = None

        self._scope_label_to_key = {lbl: k for k, lbl in self._SCOPE_OPTIONS}
        self._scope_key_to_label = dict(self._SCOPE_OPTIONS)
        self._op_label_to_key = {lbl: k for k, lbl in self._OP_OPTIONS}
        self._op_key_to_label = dict(self._OP_OPTIONS)
        self._preset_by_label = {pr["label"]: pr for pr in jc.BATCH_PRESETS}
        self._cond_disp_to_tok: dict[str, str] = {}

        # Main scrollable body + fixed footer buttons
        self._scroll = ScrollablePanel(self, style="Card.TFrame", padding=12, palette=palette)
        self._scroll.pack(fill="both", expand=True)
        body = self._scroll.body

        # Section 1: Scope
        c_scope = SectionCard(body, title="1. 作用范围")
        c_scope.pack(fill="x", pady=(0, 8))
        sb = c_scope.content
        sr1 = ttk.Frame(sb, style="Card.TFrame")
        sr1.pack(fill="x", pady=(0, 4))
        ttk.Label(sr1, text="目标范围:", style="Muted.TLabel").pack(side="left")
        self._scope_var = tk.StringVar(value=self._scope_key_to_label["playable"])
        self.scope_cb = ttk.Combobox(
            sr1, textvariable=self._scope_var, state="readonly", width=24,
            values=[lbl for _k, lbl in self._SCOPE_OPTIONS],
        )
        self.scope_cb.pack(side="left", padx=(6, 8))
        self.scope_cb.bind("<<ComboboxSelected>>", self._on_scope_changed)
        self._custom_btn = ttk.Button(
            sr1, text="勾选兵种…", style="Small.TButton", command=self._pick_custom_jobs, state="disabled"
        )
        self._custom_btn.pack(side="left")

        sr2 = ttk.Frame(sb, style="Card.TFrame")
        sr2.pack(fill="x", pady=(0, 4))
        self._inc_dismount_var = tk.BooleanVar(value=False)
        self._inc_enemy_var = tk.BooleanVar(value=False)
        self._clamp_var = tk.BooleanVar(value=True)
        self._chk_dm = ttk.Checkbutton(
            sr2, text="包含下马形态", variable=self._inc_dismount_var, command=self._update_scope_summary
        )
        self._chk_dm.pack(side="left")
        self._chk_en = ttk.Checkbutton(
            sr2, text="包含敌方/魔兽专用兵种", variable=self._inc_enemy_var, command=self._update_scope_summary
        )
        self._chk_en.pack(side="left", padx=(10, 10))
        ttk.Checkbutton(sr2, text="数值越界时自动钳位至合法范围", variable=self._clamp_var).pack(side="left")

        self._scope_summary_lbl = ttk.Label(sb, text="", style="Muted.TLabel", wraplength=660, justify="left")
        self._scope_summary_lbl.pack(anchor="w")

        # Section 2: Presets
        c_pre = SectionCard(body, title="2. 常用预设方案（一键填入下方参数，可继续微调）")
        c_pre.pack(fill="x", pady=(0, 8))
        pr_row = c_pre.content
        self._preset_var = tk.StringVar(value=jc.BATCH_PRESETS[0]["label"])
        self.preset_cb = ttk.Combobox(
            pr_row, textvariable=self._preset_var, state="readonly", width=34,
            values=[pr["label"] for pr in jc.BATCH_PRESETS],
        )
        self.preset_cb.pack(side="left", fill="x", expand=True, padx=(0, 8))
        ttk.Button(pr_row, text="填入预设并预览", style="Small.TButton", command=self._apply_selected_preset).pack(side="left")

        # Section 3: Operation & dynamic parameter panel
        c_op = SectionCard(body, title="3. 批量修改项目与参数")
        c_op.pack(fill="x", pady=(0, 8))
        ob = c_op.content
        or1 = ttk.Frame(ob, style="Card.TFrame")
        or1.pack(fill="x", pady=(0, 8))
        ttk.Label(or1, text="修改分类:", style="Muted.TLabel").pack(side="left")
        init_op_key = initial_op if initial_op in self._op_key_to_label else "stat_group"
        self._op_var = tk.StringVar(value=self._op_key_to_label[init_op_key])
        self.op_cb = ttk.Combobox(
            or1, textvariable=self._op_var, state="readonly", width=34,
            values=[lbl for _k, lbl in self._OP_OPTIONS],
        )
        self.op_cb.pack(side="left", padx=(6, 0))
        self.op_cb.bind("<<ComboboxSelected>>", lambda _e: self._rebuild_param_panel())

        self._param_host = ttk.Frame(ob, style="Card.TFrame")
        self._param_host.pack(fill="x")

        # Parameter variables (persistent across rebuilds)
        self._stat_grp_var = tk.StringVar(value=jc.STAT_GROUPS[2][1])  # Default: 能力上限
        self._stat_mode_var = tk.StringVar(value="增加/减少 (+N)")
        self._stat_val_var = tk.StringVar(value="20")
        self._stat_extra_var = tk.BooleanVar(value=False)

        self._move_field_options: list[tuple[str, str]] = [
            ("total", "总移动力（通过调整 移動#2 达成，推荐）"),
            ("移動#2", "移动补正 (移動#2，兵种额外移动加成)"),
            ("移動", "基础移动力 (移動，原版多为 4)"),
            ("移動#3", "移动力上限 (移動#3，原版为 99)"),
        ]
        self._move_field_var = tk.StringVar(value=self._move_field_options[0][1])
        self._move_mode_var = tk.StringVar(value="增加/减少 (+N)")
        self._move_val_var = tk.StringVar(value="1")

        self._sex_val_var = tk.StringVar(value=f"0: {jc.SEX_LABELS[0]}")

        self._wp_target_options: list[tuple[str, str]] = [
            ("phys", "全部物理武器（剑/枪/斧/弓/格斗）"),
            ("magic", "黑魔法与白魔法"),
            ("all", "全部武器与魔法"),
            *((jp, f"单项：{zh} ({jp})") for _i, jp, zh, _c in jc.WEAPON_APTITUDE_FIELDS),
        ]
        self._wp_target_var = tk.StringVar(value=self._wp_target_options[0][1])
        self._wp_mode_var = tk.StringVar(value="开放使用（-1 改为 0）")
        self._wp_val_var = tk.StringVar(value="0")

        self._sk_field_options: list[tuple[str, str]] = [(sf, f"{zh} ({sf})") for sf, zh in jc.SKILL_ARRAY_FIELDS]
        self._sk_field_var = tk.StringVar(value=self._sk_field_options[0][1])
        self._sk_mode_var = tk.StringVar(value="添加技能")
        self._sk_sid_var = tk.StringVar()
        self._sk_old_sid_var = tk.StringVar()
        self._sk_sid_raw: str = ""
        self._sk_old_sid_raw: str = ""

        self._cc_cond_mode_var = tk.StringVar(value="清空全部必要与隐藏条件")
        self._cc_cond_tok_var = tk.StringVar()

        self._cc_item_mode_var = tk.StringVar(value="取消转职道具需求（清空）")
        self._cc_item_iid_var = tk.StringVar()
        self._cc_item_iid_raw: str = ""

        self._cc_ban_mode_var = tk.StringVar(value="清空禁止转职角色列表")
        self._cc_ban_pid_var = tk.StringVar()
        self._cc_ban_pid_raw: str = ""

        # Section 4: Dry-run preview
        c_prev = SectionCard(body, title="4. 变更预览（执行前先确认影响范围，不修改数据）")
        c_prev.pack(fill="x")
        pb = c_prev.content
        pbar = ttk.Frame(pb, style="Card.TFrame")
        pbar.pack(fill="x", pady=(0, 4))
        ttk.Button(pbar, text="刷新变更预览", style="Small.TButton", command=self._refresh_preview).pack(side="left")
        self._prev_summary_lbl = ttk.Label(pbar, text="点击「刷新变更预览」查看即将修改的兵种", style="Muted.TLabel")
        self._prev_summary_lbl.pack(side="left", padx=(10, 0))
        self.preview_text = tk.Text(pb, height=7, width=40, wrap="word", state="disabled")
        self.preview_text.pack(fill="x")
        style_text_widget(self.preview_text, palette, ("TkDefaultFont", 10))

        # Footer action bar
        foot = ttk.Frame(self, style="Card.TFrame", padding=(12, 8))
        foot.pack(fill="x")
        ttk.Button(foot, text="取消", command=self.destroy).pack(side="right", padx=(6, 0))
        ttk.Button(foot, text="执行批量修改", style="Accent.TButton", command=self._execute).pack(side="right")

        self._last_preview_sig: tuple[Any, ...] | None = None
        for v in (
            self._scope_var,
            self._inc_dismount_var,
            self._inc_enemy_var,
            self._clamp_var,
            self._op_var,
            self._stat_grp_var,
            self._stat_mode_var,
            self._stat_val_var,
            self._stat_extra_var,
            self._move_field_var,
            self._move_mode_var,
            self._move_val_var,
            self._sex_val_var,
            self._wp_target_var,
            self._wp_mode_var,
            self._wp_val_var,
            self._sk_field_var,
            self._sk_mode_var,
            self._sk_sid_var,
            self._sk_old_sid_var,
            self._cc_cond_mode_var,
            self._cc_cond_tok_var,
            self._cc_item_mode_var,
            self._cc_item_iid_var,
            self._cc_ban_mode_var,
            self._cc_ban_pid_var,
        ):
            v.trace_add("write", self._invalidate_preview)

        self._rebuild_param_panel()
        self._update_scope_summary()

    def _invalidate_preview(self, *_args: Any) -> None:
        if self._last_preview_sig is not None:
            self._last_preview_sig = None
            self._prev_summary_lbl.configure(
                text="⚠ 范围或参数已变化，请点击「刷新变更预览」（直接执行前会弹窗确认）"
            )

    def _current_scope_key(self) -> str:
        return self._scope_label_to_key.get(self._scope_var.get(), "playable")

    def _current_op_key(self) -> str:
        return self._op_label_to_key.get(self._op_var.get(), "stat_group")

    def _on_scope_changed(self, _e=None) -> None:
        sk = self._current_scope_key()
        if sk == "all":
            self._inc_dismount_var.set(True)
            self._inc_enemy_var.set(True)
        elif sk == "playable":
            self._inc_enemy_var.set(False)
        self._custom_btn.configure(state="normal" if sk == "custom" else "disabled")
        self._chk_dm.configure(state="disabled" if sk == "custom" else "normal")
        self._chk_en.configure(state="normal" if sk in ("playable", "all") else "disabled")
        self._update_scope_summary()

    def _run_sub_dialog(self, dlg: tk.Toplevel) -> None:
        """Wait for a modal sub-picker and restore grab/focus back to this batch dialog."""
        self.wait_window(dlg)
        try:
            if self.winfo_exists():
                self.grab_set()
                self.lift()
        except tk.TclError:
            pass

    def _pick_custom_jobs(self) -> None:
        dlg = _MultiJobPickerDialog(self, self.session, self.p, initial_jids=self._custom_jids)
        self._run_sub_dialog(dlg)
        if dlg.result is not None:
            self._custom_jids = dlg.result
            self._invalidate_preview()
            self._update_scope_summary()

    def _resolve_targets(self) -> list[str]:
        return self.session.resolve_batch_target_jids(
            self._current_scope_key(),
            current_jid=self._current_jid,
            filtered_jids=self._filtered_jids,
            custom_jids=self._custom_jids,
            include_dismount=self._inc_dismount_var.get(),
            include_enemy=self._inc_enemy_var.get(),
        )

    def _update_scope_summary(self) -> None:
        jids = self._resolve_targets()
        if not jids:
            self._scope_summary_lbl.configure(text="当前范围未匹配到任何兵种（请调整范围或勾选兵种）。")
            return
        names = "、".join(self.session.job_name(j) for j in jids[:8])
        more = f" 等共 {len(jids)} 个兵种" if len(jids) > 8 else f"（共 {len(jids)} 个兵种）"
        self._scope_summary_lbl.configure(text=f"将作用于 {names}{more}")

    def _apply_selected_preset(self) -> None:
        pr = self._preset_by_label.get(self._preset_var.get())
        if not pr:
            return
        op = pr["op_type"]
        p = pr["params"]
        self._op_var.set(self._op_key_to_label[op])
        if op == "stat_group":
            grp = next((g for g in jc.STAT_GROUPS if g[0] == p["group_suffix"]), jc.STAT_GROUPS[0])
            self._stat_grp_var.set(grp[1])
            m_map = {"delta": "增加/减少 (+N)", "scale": "倍率调整 (×倍率)", "set": "统一设值 (=N)"}
            self._stat_mode_var.set(m_map[p["mode"]])
            self._stat_val_var.set(str(p["value"]))
            self._stat_extra_var.set(bool(p.get("include_extra", False)))
        elif op == "move":
            f_lbl = dict(self._move_field_options).get(p.get("field", "total"), self._move_field_options[0][1])
            self._move_field_var.set(f_lbl)
            mm_map = {"delta": "增加/减少 (+N)", "set": "统一设值 (=N)", "min": "最低保底 (不低于 N)"}
            self._move_mode_var.set(mm_map.get(p["mode"], "增加/减少 (+N)"))
            self._move_val_var.set(str(p["value"]))
        elif op == "sex":
            sv = int(p.get("value", 0))
            self._sex_val_var.set(f"{sv}: {jc.SEX_LABELS.get(sv, '未知')}")
        elif op == "weapon":
            tgt_lbl = dict(self._wp_target_options).get(p.get("target", "phys"), self._wp_target_options[0][1])
            self._wp_target_var.set(tgt_lbl)
            wm_map = {"unlock": "开放使用（-1 改为 0）", "set": "统一设值 (-1~5)", "clear_cc": "清空转职资质要求"}
            self._wp_mode_var.set(wm_map[p["mode"]])
        elif op == "cc_cond":
            cm_map = {
                "clear_both": "清空全部必要与隐藏条件",
                "clear_req": "仅清空必要条件 (CC必要条件)",
                "clear_hid": "仅清空隐藏条件 (CC秘匿条件)",
                "remove_token": "移除指定条件标记",
            }
            self._cc_cond_mode_var.set(cm_map[p["mode"]])
        elif op == "cc_item":
            self._cc_item_mode_var.set("取消转职道具需求（清空）" if p["mode"] == "clear" else "统一设为指定道具")
        elif op == "cc_banned":
            self._cc_ban_mode_var.set("清空禁止转职角色列表" if p["mode"] == "clear" else "移除指定禁止角色")
        self._rebuild_param_panel()
        self._refresh_preview()

    def _rebuild_param_panel(self) -> None:
        for ch in self._param_host.winfo_children():
            ch.destroy()
        op = self._current_op_key()
        f = self._param_host

        if op == "stat_group":
            r1 = ttk.Frame(f, style="Card.TFrame")
            r1.pack(fill="x", pady=(0, 4))
            ttk.Label(r1, text="目标能力组:", style="Muted.TLabel").pack(side="left")
            ttk.Combobox(
                r1, textvariable=self._stat_grp_var, state="readonly", width=22,
                values=[g[1] for g in jc.STAT_GROUPS],
            ).pack(side="left", padx=(6, 12))
            ttk.Label(r1, text="方式:", style="Muted.TLabel").pack(side="left")
            ttk.Combobox(
                r1, textvariable=self._stat_mode_var, state="readonly", width=16,
                values=("增加/减少 (+N)", "倍率调整 (×倍率)", "统一设值 (=N)"),
            ).pack(side="left", padx=(6, 0))
            r2 = ttk.Frame(f, style="Card.TFrame")
            r2.pack(fill="x")
            ttk.Label(r2, text="数值 / 倍率:", style="Muted.TLabel").pack(side="left")
            ttk.Entry(r2, textvariable=self._stat_val_var, width=10).pack(side="left", padx=(6, 14))
            ttk.Checkbutton(r2, text="包含视野与移动力（默认仅调整 9 项战斗属性）", variable=self._stat_extra_var).pack(side="left")

        elif op == "move":
            r1 = ttk.Frame(f, style="Card.TFrame")
            r1.pack(fill="x", pady=(0, 4))
            ttk.Label(r1, text="目标字段:", style="Muted.TLabel").pack(side="left")
            ttk.Combobox(
                r1, textvariable=self._move_field_var, state="readonly", width=34,
                values=[lbl for _k, lbl in self._move_field_options],
            ).pack(side="left", padx=(6, 0))
            r2 = ttk.Frame(f, style="Card.TFrame")
            r2.pack(fill="x", pady=(0, 4))
            ttk.Label(r2, text="调整方式:", style="Muted.TLabel").pack(side="left")
            ttk.Combobox(
                r2, textvariable=self._move_mode_var, state="readonly", width=18,
                values=("增加/减少 (+N)", "统一设值 (=N)", "最低保底 (不低于 N)"),
            ).pack(side="left", padx=(6, 12))
            ttk.Label(r2, text="数值:", style="Muted.TLabel").pack(side="left")
            ttk.Entry(r2, textvariable=self._move_val_var, width=10).pack(side="left", padx=(6, 0))
            ttk.Label(
                f,
                text="说明：游戏面板总移动力 = 基础移动力(移動) + 移动补正(移動#2)；推荐优先调整「总移动力 / 移動#2」。",
                style="Muted.TLabel",
            ).pack(anchor="w")

        elif op == "sex":
            r1 = ttk.Frame(f, style="Card.TFrame")
            r1.pack(fill="x")
            ttk.Label(r1, text="统一设为性别限制:", style="Muted.TLabel").pack(side="left")
            ttk.Combobox(
                r1, textvariable=self._sex_val_var, state="readonly", width=18,
                values=[f"{k}: {v}" for k, v in jc.SEX_LABELS.items()],
            ).pack(side="left", padx=(6, 0))

        elif op == "weapon":
            r1 = ttk.Frame(f, style="Card.TFrame")
            r1.pack(fill="x", pady=(0, 4))
            ttk.Label(r1, text="操作方式:", style="Muted.TLabel").pack(side="left")
            cb_wm = ttk.Combobox(
                r1, textvariable=self._wp_mode_var, state="readonly", width=22,
                values=("开放使用（-1 改为 0）", "统一设值 (-1~5)", "清空转职资质要求"),
            )
            cb_wm.pack(side="left", padx=(6, 12))
            cb_wm.bind("<<ComboboxSelected>>", lambda _e: self._rebuild_param_panel())
            if self._wp_mode_var.get() != "清空转职资质要求":
                ttk.Label(r1, text="目标资质:", style="Muted.TLabel").pack(side="left")
                ttk.Combobox(
                    r1, textvariable=self._wp_target_var, state="readonly", width=24,
                    values=[lbl for _k, lbl in self._wp_target_options],
                ).pack(side="left", padx=(6, 0))
            if self._wp_mode_var.get() == "统一设值 (-1~5)":
                r2 = ttk.Frame(f, style="Card.TFrame")
                r2.pack(fill="x")
                ttk.Label(r2, text="设为数值 (-1=不可用, 0~5=可用及经验加成):", style="Muted.TLabel").pack(side="left")
                ttk.Entry(r2, textvariable=self._wp_val_var, width=8).pack(side="left", padx=(6, 0))

        elif op == "skill":
            r1 = ttk.Frame(f, style="Card.TFrame")
            r1.pack(fill="x", pady=(0, 4))
            ttk.Label(r1, text="技能分类:", style="Muted.TLabel").pack(side="left")
            ttk.Combobox(
                r1, textvariable=self._sk_field_var, state="readonly", width=22,
                values=[lbl for _k, lbl in self._sk_field_options],
            ).pack(side="left", padx=(6, 12))
            ttk.Label(r1, text="操作:", style="Muted.TLabel").pack(side="left")
            cb_sm = ttk.Combobox(
                r1, textvariable=self._sk_mode_var, state="readonly", width=12,
                values=("添加技能", "删除技能", "替换技能"),
            )
            cb_sm.pack(side="left", padx=(6, 0))
            cb_sm.bind("<<ComboboxSelected>>", lambda _e: self._rebuild_param_panel())

            if self._sk_mode_var.get() == "替换技能":
                r_old = ttk.Frame(f, style="Card.TFrame")
                r_old.pack(fill="x", pady=(0, 4))
                ttk.Label(r_old, text="原技能:", style="Muted.TLabel").pack(side="left")
                ttk.Entry(r_old, textvariable=self._sk_old_sid_var, state="readonly").pack(
                    side="left", fill="x", expand=True, padx=(6, 6)
                )
                ttk.Button(
                    r_old, text="选择原技能…", style="Small.TButton",
                    command=lambda: self._pick_skill_into(self._sk_old_sid_var),
                ).pack(side="left")

            r2 = ttk.Frame(f, style="Card.TFrame")
            r2.pack(fill="x")
            lbl_txt = "替换为技能:" if self._sk_mode_var.get() == "替换技能" else "目标技能:"
            ttk.Label(r2, text=lbl_txt, style="Muted.TLabel").pack(side="left")
            ttk.Entry(r2, textvariable=self._sk_sid_var, state="readonly").pack(
                side="left", fill="x", expand=True, padx=(6, 6)
            )
            ttk.Button(
                r2, text="选择技能…", style="Small.TButton",
                command=lambda: self._pick_skill_into(self._sk_sid_var),
            ).pack(side="left")

        elif op == "cc_cond":
            r1 = ttk.Frame(f, style="Card.TFrame")
            r1.pack(fill="x", pady=(0, 4))
            ttk.Label(r1, text="操作:", style="Muted.TLabel").pack(side="left")
            cb_cm = ttk.Combobox(
                r1, textvariable=self._cc_cond_mode_var, state="readonly", width=26,
                values=(
                    "清空全部必要与隐藏条件",
                    "仅清空必要条件 (CC必要条件)",
                    "仅清空隐藏条件 (CC秘匿条件)",
                    "移除指定条件标记",
                ),
            )
            cb_cm.pack(side="left", padx=(6, 0))
            cb_cm.bind("<<ComboboxSelected>>", lambda _e: self._rebuild_param_panel())
            if self._cc_cond_mode_var.get() == "移除指定条件标记":
                r2 = ttk.Frame(f, style="Card.TFrame")
                r2.pack(fill="x")
                ttk.Label(r2, text="移除条件:", style="Muted.TLabel").pack(side="left")
                opts = self.session.cc_condition_options("CC必要条件")
                self._cond_disp_to_tok.clear()
                vals: list[str] = []
                for tok, zh, _cat in opts:
                    disp = f"{zh} ({tok})" if zh and zh != tok else tok
                    self._cond_disp_to_tok[disp] = tok
                    vals.append(disp)
                if vals and self._cc_cond_tok_var.get() not in self._cond_disp_to_tok:
                    self._cc_cond_tok_var.set(vals[0])
                ttk.Combobox(
                    r2, textvariable=self._cc_cond_tok_var, state="readonly", values=vals
                ).pack(side="left", fill="x", expand=True, padx=(6, 0))

        elif op == "cc_item":
            r1 = ttk.Frame(f, style="Card.TFrame")
            r1.pack(fill="x", pady=(0, 4))
            ttk.Label(r1, text="操作:", style="Muted.TLabel").pack(side="left")
            cb_im = ttk.Combobox(
                r1, textvariable=self._cc_item_mode_var, state="readonly", width=24,
                values=("取消转职道具需求（清空）", "统一设为指定道具"),
            )
            cb_im.pack(side="left", padx=(6, 0))
            cb_im.bind("<<ComboboxSelected>>", lambda _e: self._rebuild_param_panel())
            if self._cc_item_mode_var.get() == "统一设为指定道具":
                r2 = ttk.Frame(f, style="Card.TFrame")
                r2.pack(fill="x")
                ttk.Label(r2, text="目标道具:", style="Muted.TLabel").pack(side="left")
                ttk.Entry(r2, textvariable=self._cc_item_iid_var, state="readonly").pack(
                    side="left", fill="x", expand=True, padx=(6, 6)
                )
                ttk.Button(r2, text="选择道具…", style="Small.TButton", command=self._pick_item_for_batch).pack(side="left")

        elif op == "cc_banned":
            r1 = ttk.Frame(f, style="Card.TFrame")
            r1.pack(fill="x", pady=(0, 4))
            ttk.Label(r1, text="操作:", style="Muted.TLabel").pack(side="left")
            cb_bm = ttk.Combobox(
                r1, textvariable=self._cc_ban_mode_var, state="readonly", width=24,
                values=("清空禁止转职角色列表", "移除指定禁止角色"),
            )
            cb_bm.pack(side="left", padx=(6, 0))
            cb_bm.bind("<<ComboboxSelected>>", lambda _e: self._rebuild_param_panel())
            if self._cc_ban_mode_var.get() == "移除指定禁止角色":
                r2 = ttk.Frame(f, style="Card.TFrame")
                r2.pack(fill="x")
                ttk.Label(r2, text="目标角色:", style="Muted.TLabel").pack(side="left")
                ttk.Entry(r2, textvariable=self._cc_ban_pid_var, state="readonly").pack(
                    side="left", fill="x", expand=True, padx=(6, 6)
                )
                ttk.Button(r2, text="选择角色…", style="Small.TButton", command=self._pick_person_for_batch).pack(side="left")

    def _pick_skill_into(self, var: tk.StringVar) -> None:
        is_old = var is self._sk_old_sid_var
        cur_raw = self._sk_old_sid_raw if is_old else self._sk_sid_raw
        init_sid = cur_raw or JobConfigEditorFrame._parse_ref_id(var.get()) or None
        dlg = SkillPickerDialog(self, "选择技能", self.session.skill_picker_entries(), self.p, initial_value=init_sid)
        self._run_sub_dialog(dlg)
        if dlg.result is not None:
            raw_id = str(dlg.result)
            if is_old:
                self._sk_old_sid_raw = raw_id
            else:
                self._sk_sid_raw = raw_id
            var.set(f"{self.session.skill_name(raw_id)} ({raw_id})" if raw_id else "")

    def _pick_item_for_batch(self) -> None:
        init_iid = self._cc_item_iid_raw or JobConfigEditorFrame._parse_ref_id(self._cc_item_iid_var.get()) or None
        dlg = ItemPickerDialog(self, "选择转职道具", self.session.item_picker_entries(), self.p, initial_value=init_iid)
        self._run_sub_dialog(dlg)
        if dlg.result is not None:
            raw_id = str(dlg.result)
            self._cc_item_iid_raw = raw_id
            self._cc_item_iid_var.set(f"{self.session.item_name(raw_id)} ({raw_id})" if raw_id else "")

    def _pick_person_for_batch(self) -> None:
        dlg = _SimpleListPickerDialog(self, "选择要移除的禁止角色", self.session.person_picker_entries(), self.p)
        self._run_sub_dialog(dlg)
        if dlg.result is not None:
            raw_id = str(dlg.result)
            self._cc_ban_pid_raw = raw_id
            self._cc_ban_pid_var.set(f"{self.session.person_name(raw_id)} ({raw_id})" if raw_id else "")

    def _collect_op_and_params(self) -> tuple[str, dict[str, Any]]:
        op = self._current_op_key()
        if op == "stat_group":
            grp = next((g for g in jc.STAT_GROUPS if g[1] == self._stat_grp_var.get()), jc.STAT_GROUPS[0])
            mode_map = {"增加/减少 (+N)": "delta", "倍率调整 (×倍率)": "scale", "统一设值 (=N)": "set"}
            return op, {
                "group_suffix": grp[0],
                "mode": mode_map[self._stat_mode_var.get()],
                "value": self._stat_val_var.get().strip(),
                "include_extra": self._stat_extra_var.get(),
            }
        if op == "move":
            rev_mf = {lbl: k for k, lbl in self._move_field_options}
            mm_map = {"增加/减少 (+N)": "delta", "统一设值 (=N)": "set", "最低保底 (不低于 N)": "min"}
            return op, {
                "field": rev_mf.get(self._move_field_var.get(), "total"),
                "mode": mm_map.get(self._move_mode_var.get(), "delta"),
                "value": self._move_val_var.get().strip(),
            }
        if op == "sex":
            return op, {"value": jc.parse_enum_choice(self._sex_val_var.get())}
        if op == "weapon":
            wm_map = {"开放使用（-1 改为 0）": "unlock", "统一设值 (-1~5)": "set", "清空转职资质要求": "clear_cc"}
            mode = wm_map[self._wp_mode_var.get()]
            rev_wp = {lbl: k for k, lbl in self._wp_target_options}
            params: dict[str, Any] = {"mode": mode, "target": rev_wp.get(self._wp_target_var.get(), "phys")}
            if mode == "set":
                params["value"] = self._wp_val_var.get().strip()
            return op, params
        if op == "skill":
            rev_sk = {lbl: k for k, lbl in self._sk_field_options}
            sm_map = {"添加技能": "add", "删除技能": "remove", "替换技能": "replace"}
            sid_disp = self._sk_sid_var.get()
            old_disp = self._sk_old_sid_var.get()
            sid_val = (
                self._sk_sid_raw
                if (self._sk_sid_raw and sid_disp.endswith(f"({self._sk_sid_raw})"))
                else JobConfigEditorFrame._parse_ref_id(sid_disp)
            )
            old_val = (
                self._sk_old_sid_raw
                if (self._sk_old_sid_raw and old_disp.endswith(f"({self._sk_old_sid_raw})"))
                else JobConfigEditorFrame._parse_ref_id(old_disp)
            )
            return op, {
                "field": rev_sk[self._sk_field_var.get()],
                "mode": sm_map[self._sk_mode_var.get()],
                "sid": sid_val,
                "old_sid": old_val,
            }
        if op == "cc_cond":
            cm_map = {
                "清空全部必要与隐藏条件": "clear_both",
                "仅清空必要条件 (CC必要条件)": "clear_req",
                "仅清空隐藏条件 (CC秘匿条件)": "clear_hid",
                "移除指定条件标记": "remove_token",
            }
            mode = cm_map[self._cc_cond_mode_var.get()]
            return op, {"mode": mode, "token": self._cond_disp_to_tok.get(self._cc_cond_tok_var.get(), "")}
        if op == "cc_item":
            mode = "clear" if self._cc_item_mode_var.get().startswith("取消") else "set"
            item_disp = self._cc_item_iid_var.get()
            iid_val = (
                self._cc_item_iid_raw
                if (self._cc_item_iid_raw and item_disp.endswith(f"({self._cc_item_iid_raw})"))
                else JobConfigEditorFrame._parse_ref_id(item_disp)
            )
            return op, {"mode": mode, "iid": iid_val}
        if op == "cc_banned":
            mode = "clear" if self._cc_ban_mode_var.get().startswith("清空") else "remove_pid"
            ban_disp = self._cc_ban_pid_var.get()
            pid_val = (
                self._cc_ban_pid_raw
                if (self._cc_ban_pid_raw and ban_disp.endswith(f"({self._cc_ban_pid_raw})"))
                else JobConfigEditorFrame._parse_ref_id(ban_disp)
            )
            return op, {"mode": mode, "pid": pid_val}
        raise ValueError(f"未知操作类型: {op}")

    def _set_preview_text(self, text: str) -> None:
        self.preview_text.configure(state="normal")
        self.preview_text.delete("1.0", "end")
        self.preview_text.insert("1.0", text)
        self.preview_text.configure(state="disabled")

    def _preview_signature(self, targets: list[str], op: str, params: dict[str, Any]) -> tuple[Any, ...]:
        return (
            tuple(targets),
            op,
            json.dumps(params, sort_keys=True, ensure_ascii=False),
            bool(self._clamp_var.get()),
            int(self.session._edit_seq),
            int(self.session._session_rev),
        )

    def _render_preview_report(self, rep: dict[str, Any]) -> None:
        clamp_note = f" · 钳位 {rep['clamped_count']} 项" if rep["clamped_count"] else ""
        self._prev_summary_lbl.configure(
            text=f"目标 {rep['target_count']} 个兵种 · 实际修改 {rep['changed_jobs']} 个（{rep['changed_fields']} 项字段{clamp_note}）"
        )
        if rep["sample_diffs"]:
            more = f"\n…（其余 {rep['changed_jobs'] - len(rep['sample_diffs'])} 个兵种省略）" if rep["changed_jobs"] > len(rep["sample_diffs"]) else ""
            self._set_preview_text("\n".join(rep["sample_diffs"]) + more)
        else:
            self._set_preview_text("当前参数下没有任何兵种字段会发生变化。")

    def _refresh_preview(self) -> dict[str, Any] | None:
        try:
            targets = self._resolve_targets()
            op, params = self._collect_op_and_params()
            rep = self.session.batch_edit_jobs(targets, op, params, clamp=self._clamp_var.get(), dry_run=True)
        except Exception as exc:
            self._last_preview_sig = None
            self._prev_summary_lbl.configure(text=f"参数校验未通过：{exc}")
            self._set_preview_text(str(exc))
            return None
        self._render_preview_report(rep)
        self._last_preview_sig = self._preview_signature(targets, op, params)
        return rep

    def _execute(self) -> None:
        try:
            targets = self._resolve_targets()
            if not targets:
                messagebox.showinfo("提示", "当前作用范围未匹配到任何兵种。", parent=self)
                return
            op, params = self._collect_op_and_params()
            sig = self._preview_signature(targets, op, params)
            preview = self.session.batch_edit_jobs(targets, op, params, clamp=self._clamp_var.get(), dry_run=True)
            if preview["changed_jobs"] == 0:
                self._render_preview_report(preview)
                self._last_preview_sig = sig
                messagebox.showinfo("无变化", "当前参数下没有需要修改的兵种字段。", parent=self)
                return
            if sig != self._last_preview_sig:
                self._render_preview_report(preview)
                self._last_preview_sig = sig
                clamp_note = f"（含 {preview['clamped_count']} 项钳位）" if preview["clamped_count"] else ""
                sample = "\n".join(preview["sample_diffs"][:6])
                more = f"\n…（共 {preview['changed_jobs']} 个兵种）" if preview["changed_jobs"] > 6 else ""
                if not messagebox.askyesno(
                    "确认执行批量修改",
                    f"范围或参数尚未预览或已变更。\n"
                    f"最新预览将修改 {preview['changed_jobs']} / {preview['target_count']} 个兵种"
                    f"（{preview['changed_fields']} 项字段{clamp_note}）：\n\n{sample}{more}\n\n确认执行？",
                    parent=self,
                ):
                    return
            outcome = guard_ui.guarded_edit(self.master, tuple(targets), lambda trial: trial.batch_edit_jobs(
                targets, op, params, clamp=self._clamp_var.get(), dry_run=False)) if hasattr(
                    self.master, "impact_guard_host") else guard_ui.EditOutcome(self.session.batch_edit_jobs(
                        targets, op, params, clamp=self._clamp_var.get(), dry_run=False))
            if outcome is None:
                return
            rep = outcome.value
        except Exception as exc:
            messagebox.showerror("批量修改失败", str(exc), parent=self)
            return
        self.result = rep
        self.destroy()


class JobConfigEditorFrame(BaseModEditorFrame):
    """Main Tkinter editor panel for `Job.bin` & `Job.msbt.zst`."""

    _managed_after_attrs = ("_filter_after_id", "_raw_search_after_id")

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
        on_romfs_change: Callable[[Path | None], None] | None = None,
        on_open_global_ref: Callable[[str], None] | None = None,
        on_jump_ref: Callable[[mri.RefJumpTarget], Any] | None = None,
    ) -> None:
        super().__init__(parent, palette, set_status, on_romfs_change=on_romfs_change)
        self._on_open_skill = on_open_skill
        self._on_open_item = on_open_item
        self._on_open_person = on_open_person
        self._on_job_changed = on_job_changed
        self._on_open_global_ref = on_open_global_ref
        self._on_jump_ref = on_jump_ref

        self.session: jc.JobConfigSession | None = None
        self._cur_jid: str | None = None
        self._rendered_rev = -1
        self._rendered_companion_rev: Any = None
        self._populating = False
        self._form_dirty = False
        self._suppress_select_guard = False
        self._suppress_filter_trace = False
        self._filter_after_id: str | None = None
        self._raw_search_after_id: str | None = None
        self._raw_tab_loaded_key: Any = None
        self._appearance_tab_loaded_key: Any = None
        self._growth_tab_loaded_key: Any = None
        self._last_char_links: dict[str, list[tuple[str, str]]] | None = None
        self._growth_learn_cache: dict[str, Any] | None = None
        self._job_icon_photo: tk.PhotoImage | None = None
        self._header_icon_photo: tk.PhotoImage | None = None
        self.asset_resolver = ga.GameAssetResolver(romfs_root=romfs_dir)
        self._job_thumb_hydrator = self._register_hydrator(
            TreeThumbHydrator(
                self,
                get_tree=lambda: getattr(self, "job_tree", None),
                load_thumb=self._load_job_row_thumb,
                is_active=lambda: bool(self.session),
                batch_size=24,
                delay_ms=10,
            )
        )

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
        self._growth_learn_mode = tk.StringVar(value="当前兵种可用资质 (LID_汎用)")
        self._cc_vars: dict[str, tk.StringVar] = {}
        self._mount_vars: dict[str, tk.StringVar] = {}
        self._cur_ride_id: str = ""
        self._ride_dirty: bool = False
        self._ride_populating: bool = False
        self._ride_sel_var = tk.StringVar()
        self._ride_scalar_vars: dict[str, tk.StringVar] = {}
        self._ride_tier_var = tk.StringVar(value="Lv1")
        self._ride_cur_tier: int = 1
        self._ride_stat_vars: dict[str, tk.StringVar] = {}
        self._ride_stat_entries: dict[str, ttk.Entry] = {}
        self._ride_scalar_widgets: list[tk.Widget] = []
        self._sup_bind_var = tk.StringVar()
        self._sup_group_var = tk.StringVar()
        self._sup_cell_vars: list[dict[str, tk.StringVar]] = []
        self._sup_cell_entries: list[dict[str, ttk.Entry]] = []
        self._cur_support_group: str = ""
        self._support_dirty: bool = False
        self._support_populating: bool = False
        self._raw_search = tk.StringVar()
        self._raw_only_changed = tk.BooleanVar(value=False)

        self._build_ui()
        self.apply_theme(palette)

    # ------------------------------------------------------------------
    # Lifecycle & external API
    # ------------------------------------------------------------------
    def set_romfs_dir(self, path: Path | None, *, notify_parent: bool = True) -> None:
        norm = ga.resolve_romfs_root(path)
        self.asset_resolver.set_roots(
            vanilla_root=self.session.van_base_root if self.session else None,
            mod_root=self.session.mod_data_root if self.session else None,
            romfs_root=norm,
        )
        if self.session is not None:
            self.session.set_romfs_root(norm)
        if notify_parent and self._on_romfs_change is not None:
            self._on_romfs_change(norm)
        self._appearance_tab_loaded_key = None
        self._job_thumb_hydrator.cancel()
        self._job_thumb_hydrator.clear_refs()
        if self.session:
            self._refresh_job_list(keep_jid=self._cur_jid)
        if self.session and self._cur_jid:
            row = self.session.find_job_row(self._cur_jid)
            if row is not None:
                self._refresh_header_icon(self._cur_jid, str(row.values.get("アイコン名", "") or ""))
            self._refresh_appearance_tab_if_active(force=True)

    def _pick_romfs_dir(self) -> None:
        self._pick_romfs_dir_dialog("选择解包后的完整游戏 RomFS 目录（含 Layout/Textures/*.arc.zst）")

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
        self._rendered_companion_rev = None
        self._form_dirty = False
        self._cur_support_group = ""
        self._support_dirty = False
        self._cur_ride_id = ""
        self._ride_dirty = False
        self._job_thumb_hydrator.cancel()
        self._job_thumb_hydrator.clear_refs()
        self._raw_tab_loaded_key = None
        self._appearance_tab_loaded_key = None
        self._growth_tab_loaded_key = None
        self._last_char_links = None
        self._growth_learn_cache = None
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
        return bool(
            self.session
            and (
                (self._cur_jid and self._form_dirty)
                or (self._cur_support_group and self._support_dirty)
                or (self._cur_ride_id and self._ride_dirty)
            )
        )

    def has_unsaved_changes(self) -> bool:
        return bool((self.session and self.session.has_unsaved_changes()) or self.has_unapplied_draft())

    def _refresh_companion_readonly_views(self) -> None:
        if not self.session:
            return
        if self._filter_skill.get().strip():
            self._refresh_job_list(keep_jid=self._cur_jid)
        if not self._cur_jid or self.session.find_job_row(self._cur_jid) is None:
            return
        self._refresh_dedicated_equip_tree()
        self._refresh_skill_tree()
        self._refresh_banned_tree()
        self._refresh_char_link_tree()
        self._refresh_mount_detail()
        if self._cur_ride_id:
            self._refresh_ride_skill_trees(self._cur_ride_id)
        self._growth_tab_loaded_key = None
        self._refresh_growth_learn_if_active(force=True)
        self._appearance_tab_loaded_key = None
        self._refresh_appearance_tab_if_active(force=True)
        self._raw_tab_loaded_key = None
        self._refresh_raw_tab_if_active(force=True)

    def refresh_all_views(self, *, force: bool = False) -> None:
        if not self.session:
            return
        cur_rev = self.session._session_rev
        comp_rev = (self.session._person_companion_rev(), self.session._item_skill_companion_rev())
        if not force and self._rendered_rev == cur_rev:
            if self._rendered_companion_rev != comp_rev:
                self._rendered_companion_rev = comp_rev
                self._refresh_companion_readonly_views()
            self._update_dirty_lbl()
            return
        if not force and self.has_unapplied_draft() and self._cur_jid and self.session.find_job_row(self._cur_jid) is not None:
            # Never overwrite an active unapplied form/support draft on cross-editor return
            self._rendered_rev = cur_rev
            self._rendered_companion_rev = comp_rev
            self._refresh_job_list(keep_jid=self._cur_jid)
            self._refresh_companion_readonly_views()
            self._update_dirty_lbl()
            return
        self._rendered_rev = cur_rev
        self._rendered_companion_rev = comp_rev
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
        if hasattr(self, "_app_icon_canvas"):
            if self.session and self._cur_jid and self._is_appearance_tab_active():
                self._refresh_appearance_tab_if_active(force=True)
            else:
                draw_icon_backdrop(self._app_icon_canvas, palette, 72, 72)
                self._appearance_tab_loaded_key = None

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
        ttk.Button(btns, text="恢复原版", style="Small.TButton", command=self._restore_current_vanilla).pack(
            side="left", padx=(0, 10)
        )
        ttk.Button(btns, text="批量修改…", style="Small.TButton", command=self._open_batch_edit_dialog).pack(side="left")
        if self._on_open_global_ref is not None:
            ttk.Button(btns, text="查全局引用", style="Small.TButton", command=self._on_click_global_ref).pack(
                side="left", padx=(10, 0)
            )

        # 9 Tabs (keeping 全部字段与引用 as the rightmost tab)
        self.tabs = ModernTabs(parent, style="Card.TFrame")
        self.tabs.pack(fill="both", expand=True)

        self._tab_basic = self._make_scroll_tab("基础信息")
        self._tab_basic_panel = self._scroll_panels[-1]
        self._tab_stats = self._make_scroll_tab("能力与成长")
        self._tab_weapons = self._make_scroll_tab("武器与资质")
        self._tab_skills = ttk.Frame(self.tabs, style="Card.TFrame")
        self.tabs.add(self._tab_skills, text="技能与战技")
        self._tab_cc = self._make_scroll_tab("转职与限制")
        self._tab_mount = self._make_scroll_tab("坐骑与移动")
        self._tab_mount_panel = self._scroll_panels[-1]
        self._tab_support = self._make_scroll_tab("支援效果")
        self._tab_support_panel = self._scroll_panels[-1]
        self._tab_appearance = self._make_scroll_tab("外观与资源")
        self._tab_appearance_panel = self._scroll_panels[-1]
        self._tab_raw = ttk.Frame(self.tabs, style="Card.TFrame")
        self.tabs.add(self._tab_raw, text="全部字段与引用")

        self._build_basic_tab(self._tab_basic)
        self._build_stats_tab(self._tab_stats)
        self._build_weapons_tab(self._tab_weapons)
        self._build_skills_tab(self._tab_skills)
        self._build_cc_tab(self._tab_cc)
        self._build_mount_tab(self._tab_mount)
        self._build_support_tab(self._tab_support)
        self._build_appearance_tab(self._tab_appearance)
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
        """Restore all form widgets (and support/ride drafts) back to the session's applied state."""
        if self.session and self._cur_support_group and self._support_dirty:
            self._populate_support_group(self._cur_support_group)
        self._support_dirty = False
        if self.session and self._cur_ride_id and self._ride_dirty:
            self._populate_ride_editor(self._cur_ride_id)
        self._ride_dirty = False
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
        """Prompt when unapplied form, support-matrix, or ride edits exist. Returns `(proceed, applied_now)`."""
        if not self.has_unapplied_draft():
            return (True, False)
        parts: list[str] = []
        if self._cur_jid and self._form_dirty:
            parts.append(f"兵种表单 ({self._cur_jid})")
        if self._cur_support_group and self._support_dirty:
            parts.append(f"支援效果分组 ({self._cur_support_group})")
        if self._cur_ride_id and self._ride_dirty:
            parts.append(f"坐骑配置 ({self._cur_ride_id})")
        ans = messagebox.askyesnocancel(
            "存在未应用的表单修改",
            f"当前{'、'.join(parts)}有尚未应用的修改。\n"
            f"在「{action_label}」前是否先应用这些修改？\n\n"
            "• 是：先应用当前修改再继续\n"
            "• 否：放弃当前草稿并继续\n"
            "• 取消：留在当前页面",
            parent=self,
        )
        if ans is None:
            return (False, False)
        if ans is True:
            applied_any = False
            if self._cur_support_group and self._support_dirty:
                if not self._apply_support_group_edits():
                    return (False, False)
                applied_any = True
            if self._cur_ride_id and self._ride_dirty:
                if not self._apply_ride_edits():
                    return (False, False)
                applied_any = True
            if self._cur_jid and self._form_dirty:
                if not self._apply_current_form(refresh_ui=refresh_on_apply):
                    return (False, False)
                applied_any = True
            return (True, applied_any)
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
            return int(self.tabs.index("current")) == int(self.tabs.index(self._tab_raw))
        except Exception:
            return False

    def _is_appearance_tab_active(self) -> bool:
        try:
            return int(self.tabs.index("current")) == int(self.tabs.index(self._tab_appearance_panel))
        except Exception:
            return False

    def _is_skills_tab_active(self) -> bool:
        try:
            return int(self.tabs.index("current")) == int(self.tabs.index(self._tab_skills))
        except Exception:
            return False

    def _on_tab_changed(self, _e=None) -> None:
        if self._is_raw_tab_active():
            self._refresh_raw_tab_if_active(force=False)
        elif self._is_appearance_tab_active():
            self._refresh_appearance_tab_if_active(force=False)
        elif self._is_skills_tab_active():
            self._refresh_growth_learn_if_active(force=False)

    def _job_icon_params(self, jid: str) -> tuple[int, tuple[int, int, int]]:
        if not self.session:
            return 0, (82, 160, 255)
        row = self.session.find_job_row(jid)
        sex = int(row.values.get("性別", 0) or 0) if row is not None else 0
        st = self.session.job_status(jid)
        tint = (230, 92, 92) if st.category == "enemy" else (82, 160, 255)
        return sex, tint

    def _refresh_header_icon(self, jid: str, icon_name: str) -> None:
        sex, tint = self._job_icon_params(jid)
        img = self.asset_resolver.load_job_icon(jid, icon_name=icon_name, sex=sex, tint_rgb=tint)
        if img is not None and img.pil_image is not None:
            photo = ga.pil_to_tk_photo(img.pil_image, 32, 32, fit_square=True)
            self._header_icon_photo = photo
            self.icon_slot_lbl.configure(
                image=photo,
                compound="left",
                text=f" {icon_name or img.note}",
            )
        else:
            self._header_icon_photo = None
            self.icon_slot_lbl.configure(
                image="",
                compound="none",
                text=f"[图标预留位 · {icon_name or '无'}]",
            )

    def _refresh_appearance_tab_if_active(
        self,
        *,
        force: bool = False,
        use_live_draft: bool = False,
    ) -> None:
        if not self.session or not self._cur_jid:
            return
        if not self._is_appearance_tab_active():
            self._appearance_tab_loaded_key = None
            return
        jid = self._cur_jid
        row = self.session.find_job_row(jid)
        if row is None:
            return
        applied_icon = str(row.values.get("アイコン名", "") or "").strip()
        applied_aid = str(row.values.get("アセットフラグ", "") or "").strip()
        eff_icon = self._basic_vars["アイコン名"].get().strip() if use_live_draft else applied_icon
        eff_aid = self._basic_vars["アセットフラグ"].get().strip() if use_live_draft else applied_aid
        key = (
            jid,
            self.session._session_rev,
            self.session._edit_seq,
            self.session._person_companion_rev(),
            self.session._item_skill_companion_rev(),
            eff_icon,
            eff_aid,
        )
        if not force and self._appearance_tab_loaded_key == key:
            return
        self._populate_appearance_tab(
            jid,
            icon_name_override=eff_icon,
            asset_flag_override=eff_aid,
            is_draft_preview=bool(use_live_draft and (eff_icon != applied_icon or eff_aid != applied_aid)),
        )
        self._appearance_tab_loaded_key = key

    def _refresh_raw_tab_if_active(self, *, force: bool = False) -> None:
        if not self.session or not self._cur_jid:
            return
        if not self._is_raw_tab_active():
            self._raw_tab_loaded_key = None
            return
        key = (
            self._cur_jid,
            self.session._session_rev,
            self.session._edit_seq,
            self.session._person_companion_rev(),
            self.session._item_skill_companion_rev(),
        )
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
                    sup_v = str(row.values.get("支援効果", "") or "")
                    self._basic_vars["支援効果"].set(sup_v)
                    self._sup_bind_var.set(sup_v)
                    self._update_support_hint()
                    if self._cur_support_group:
                        self._refresh_support_users_tree(self._cur_support_group)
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
            weapon_or_shared = (
                {jp for _i, jp, _z, _c in jc.WEAPON_APTITUDE_FIELDS}
                | {f"{jp}#2" for _i, jp, _z, _c in jc.WEAPON_APTITUDE_FIELDS}
                | set(jc.SHARED_CHOICE_FIELDS)
            )
            if fset & weapon_or_shared:
                self._growth_tab_loaded_key = None
                self._refresh_growth_learn_if_active(force=True)
            if fset & {"アイコン名", "アセットフラグ", "性別", "配備", "成長経験", "下馬先"} or (fset & skill_fields):
                self._refresh_header_icon(jid, str(row.values.get("アイコン名", "") or ""))
                self._appearance_tab_loaded_key = None
                self._refresh_appearance_tab_if_active(force=True)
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

        # Support group + shared preview + quick jump to Support tab
        ttk.Label(m, text="支援效果 (支援効果):", style="Muted.TLabel").grid(row=3, column=0, sticky="w", pady=3)
        self._basic_vars["支援効果"] = tk.StringVar()
        sup_cell = ttk.Frame(m, style="Card.TFrame")
        sup_cell.grid(row=3, column=1, sticky="ew", padx=(6, 0), pady=3)
        sup_cell.columnconfigure(0, weight=1)
        self._support_cb = ttk.Combobox(sup_cell, textvariable=self._basic_vars["支援効果"], width=10, state="readonly")
        self._support_cb.grid(row=0, column=0, sticky="ew")
        self._support_cb.bind("<<ComboboxSelected>>", lambda _e: self._update_support_hint())
        ttk.Button(
            sup_cell,
            text="编辑→",
            style="Small.TButton",
            width=5,
            command=self._open_support_tab_for_current_job,
        ).grid(row=0, column=1, padx=(4, 0))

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
    # Tab 4: 技能与战技 (all 8 skill arrays + Growth.bin 技能習得 linkage)
    # ------------------------------------------------------------------
    def _build_skills_tab(self, parent: ttk.Frame) -> None:
        pw = ttk.PanedWindow(parent, orient="vertical")
        pw.pack(fill="both", expand=True)

        top_pane = ttk.Frame(pw, style="Card.TFrame")
        pw.add(top_pane, weight=3)

        top = ttk.Frame(top_pane, style="Card.TFrame", padding=(8, 8))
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

        bar = ttk.Frame(top_pane, style="Card.TFrame", padding=(8, 4))
        bar.pack(fill="x")
        self._skill_cat_lbl = ttk.Label(bar, text="持有技能 (所持スキル)", style="SectionTitle.TLabel")
        self._skill_cat_lbl.pack(side="left")

        ops = ttk.Frame(top_pane, style="Card.TFrame", padding=(8, 2))
        ops.pack(fill="x")
        ttk.Button(ops, text="添加技能…", style="Accent.TButton", command=self._add_skill).pack(side="left", padx=(0, 4))
        ttk.Button(ops, text="替换…", style="Small.TButton", command=self._replace_skill).pack(side="left", padx=(0, 4))
        ttk.Button(ops, text="删除", style="Small.TButton", command=self._remove_skill).pack(side="left", padx=(0, 4))
        ttk.Button(ops, text="上移", style="Small.TButton", command=lambda: self._move_skill(-1)).pack(side="left", padx=(0, 4))
        ttk.Button(ops, text="下移", style="Small.TButton", command=lambda: self._move_skill(1)).pack(side="left", padx=(0, 8))
        ttk.Button(ops, text="清空本类", style="Small.TButton", command=self._clear_skill_cat).pack(side="left")

        ops2 = ttk.Frame(top_pane, style="Card.TFrame", padding=(8, 2))
        ops2.pack(fill="x")
        ttk.Button(ops2, text="我方→敌方", style="Small.TButton", command=lambda: self._copy_ally_enemy_skills(True)).pack(side="left", padx=(0, 4))
        ttk.Button(ops2, text="敌方→我方", style="Small.TButton", command=lambda: self._copy_ally_enemy_skills(False)).pack(side="left", padx=(0, 4))
        ttk.Button(ops2, text="从他兵种复制…", style="Small.TButton", command=lambda: self._copy_from_other_job(("skills",))).pack(side="left", padx=(0, 4))
        ttk.Button(ops2, text="同步下马/骑乘", style="Small.TButton", command=lambda: self._sync_dismount_sections(("skills",))).pack(side="left", padx=(0, 4))
        ttk.Button(ops2, text="跳转特技编辑器 →", style="Small.TButton", command=self._jump_selected_skill).pack(side="right")

        swrap = ScrolledTreeview(top_pane, columns=("sid", "help"), show="tree headings", selectmode="browse")
        swrap.pack(fill="both", expand=True, padx=8, pady=(4, 6))
        self.skill_tree = swrap.tree
        self.skill_tree.heading("#0", text="技能名称", anchor="w")
        self.skill_tree.heading("sid", text="SID", anchor="w")
        self.skill_tree.heading("help", text="效果说明", anchor="w")
        self.skill_tree.column("#0", width=160)
        self.skill_tree.column("sid", width=180)
        self.skill_tree.column("help", width=360)
        self.skill_tree.bind("<Double-1>", lambda _e: self._jump_selected_skill())

        # Bottom pane: Growth.bin :: 技能習得 linkage (read-only)
        bot_card = SectionCard(
            pw,
            title="技能习得联动（Growth.bin :: 技能習得，只读）",
            subtitle="本作 Growth.bin 按通用资质组 LID_汎用 与角色专属组 LID_* 组织；双击任意条目可跳转特技编辑器",
        )
        pw.add(bot_card, weight=2)
        gb_in = bot_card.content

        gbar = ttk.Frame(gb_in, style="Card.TFrame")
        gbar.pack(fill="x", pady=(0, 4))
        ttk.Label(gbar, text="筛选范围:", style="Muted.TLabel").pack(side="left")
        mode_cb = ttk.Combobox(
            gbar,
            textvariable=self._growth_learn_mode,
            state="readonly",
            width=28,
            values=(
                "当前兵种可用资质 (LID_汎用)",
                "仅擅长加成/转职资质 (LID_汎用)",
                "关联角色专属 (LID_*)",
                "全部相关 (可用通用+角色)",
                "全部通用资质 (LID_汎用)",
            ),
        )
        mode_cb.pack(side="left", padx=(6, 8))
        mode_cb.bind("<<ComboboxSelected>>", lambda _e: self._refresh_growth_learn_if_active(force=False))
        ttk.Button(
            gbar, text="跳转特技编辑器 →", style="Small.TButton", command=self._jump_selected_growth_skill
        ).pack(side="right")

        self._growth_learn_summary_lbl = ttk.Label(gb_in, text="", style="Muted.TLabel", wraplength=760, justify="left")
        self._growth_learn_summary_lbl.pack(anchor="w", pady=(0, 4))

        gwrap = ScrolledTreeview(
            gb_in,
            columns=("sid", "group", "req", "help"),
            show="tree headings",
            selectmode="browse",
        )
        gwrap.pack(fill="both", expand=True)
        self.growth_learn_tree = gwrap.tree
        self.growth_learn_tree.configure(height=6)
        self.growth_learn_tree.heading("#0", text="习得技能", anchor="w")
        self.growth_learn_tree.heading("sid", text="SID", anchor="w")
        self.growth_learn_tree.heading("group", text="来源分组", anchor="w")
        self.growth_learn_tree.heading("req", text="习得条件", anchor="w")
        self.growth_learn_tree.heading("help", text="效果说明", anchor="w")
        self.growth_learn_tree.column("#0", width=130, minwidth=90)
        self.growth_learn_tree.column("sid", width=165, minwidth=110)
        self.growth_learn_tree.column("group", width=145, minwidth=100)
        self.growth_learn_tree.column("req", width=135, minwidth=95)
        self.growth_learn_tree.column("help", width=260, minwidth=140)
        self.growth_learn_tree.bind("<Double-1>", lambda _e: self._jump_selected_growth_skill())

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
        ).pack(side="left", padx=(0, 6))
        ttk.Button(
            pbar, text="批量修改移动力…", style="Small.TButton",
            command=lambda: self._open_batch_edit_dialog(initial_op="move"),
        ).pack(side="left")

        c2 = SectionCard(parent, title="坐骑详细信息（当前兵种关联的 Job.bin :: 乗り物）")
        c2.pack(fill="x", pady=(0, 8))
        self.mount_detail_text = tk.Text(c2.content, height=4, width=28, wrap="word", state="disabled")
        self.mount_detail_text.pack(fill="x")

        # Card 2b: Lightweight 乗り物 (28 rides) editor
        c2b = SectionCard(
            parent,
            title="坐骑配置编辑（Job.bin :: 乗り物 · 28 条现有坐骑参数、骑乘技能与 Lv1~10 补正）",
            subtitle="不新增/删除坐骑行，直接修改现有坐骑参数并安全导出；多兵种共享同一坐骑时修改会同时生效",
        )
        c2b.pack(fill="x", pady=(0, 8))
        rb = c2b.content

        rsel = ttk.Frame(rb, style="Card.TFrame")
        rsel.pack(fill="x", pady=(0, 4))
        ttk.Label(rsel, text="编辑坐骑:", style="Muted.TLabel").pack(side="left")
        self._ride_sel_cb = ttk.Combobox(rsel, textvariable=self._ride_sel_var, state="readonly", width=26)
        self._ride_sel_cb.pack(side="left", padx=(6, 6))
        self._ride_sel_cb.bind("<<ComboboxSelected>>", self._on_ride_selected)
        ttk.Button(rsel, text="定位当前兵种坐骑", style="Small.TButton", command=self._locate_current_job_ride).pack(
            side="left", padx=(0, 8)
        )
        self._ride_origin_lbl = ttk.Label(rsel, text="", style="Muted.TLabel")
        self._ride_origin_lbl.pack(side="left")

        rtop_ops = ttk.Frame(rb, style="Card.TFrame")
        rtop_ops.pack(fill="x", pady=(0, 4))
        self._ride_undo_btn = ttk.Button(rtop_ops, text="撤销本坐骑修改", style="Small.TButton", command=self._undo_current_ride)
        self._ride_undo_btn.pack(side="left", padx=(0, 6))
        self._ride_restore_btn = ttk.Button(rtop_ops, text="恢复本坐骑原版", style="Small.TButton", command=self._restore_current_ride_vanilla)
        self._ride_restore_btn.pack(side="left")

        self._ride_share_lbl = ttk.Label(rb, text="", style="Muted.TLabel", wraplength=740, justify="left")
        self._ride_share_lbl.pack(anchor="w", pady=(0, 6))

        # Scalar params grid
        sgrid = ttk.Frame(rb, style="Card.TFrame")
        sgrid.pack(fill="x", pady=(0, 6))
        self._ride_scalar_widgets = []
        for idx, (fname, zh, _ft) in enumerate(jc.RIDE_SCALAR_FIELDS):
            rr_i, cc_i = divmod(idx, 3)
            ttk.Label(sgrid, text=f"{zh}:", style="Muted.TLabel").grid(
                row=rr_i, column=cc_i * 2, sticky="w", pady=2, padx=(8 if cc_i else 0, 4)
            )
            v = tk.StringVar()
            v.trace_add("write", self._mark_ride_dirty)
            self._ride_scalar_vars[fname] = v
            if fname == "種類":
                w = ttk.Combobox(
                    sgrid,
                    textvariable=v,
                    width=13,
                    state="readonly",
                    values=[f"{k}: {t}" for k, t in jc.RIDE_KIND_LABELS.items()],
                )
            else:
                w = ttk.Entry(sgrid, textvariable=v, width=10)
            w.grid(row=rr_i, column=cc_i * 2 + 1, sticky="ew", pady=2)
            self._ride_scalar_widgets.append(w)
        for ci in range(3):
            sgrid.columnconfigure(ci * 2 + 1, weight=1)

        # Riding skills (Stage 1 & Stage 2)
        sk_box = ttk.Frame(rb, style="Card.TFrame")
        sk_box.pack(fill="x", pady=(2, 6))
        self._ride_skill_trees: dict[str, ttk.Treeview] = {}
        self._ride_skill_btns: list[ttk.Button] = []
        for col_idx, (sf, slbl) in enumerate(jc.RIDE_SKILL_ARRAY_FIELDS):
            sub_f = ttk.Frame(sk_box, style="Card.TFrame")
            sub_f.grid(row=0, column=col_idx, sticky="nsew", padx=(0 if col_idx == 0 else 8, 0))
            sk_box.columnconfigure(col_idx, weight=1)
            hdr_s = ttk.Frame(sub_f, style="Card.TFrame")
            hdr_s.pack(fill="x", pady=(0, 2))
            ttk.Label(hdr_s, text=slbl, style="CardBold.TLabel").pack(side="left")
            b_add = ttk.Button(hdr_s, text="+添加", style="Small.TButton", command=lambda f=sf: self._add_ride_skill(f))
            b_del = ttk.Button(hdr_s, text="删除", style="Small.TButton", command=lambda f=sf: self._remove_ride_skill(f))
            b_jmp = ttk.Button(hdr_s, text="跳转→", style="Small.TButton", command=lambda f=sf: self._jump_ride_skill(f))
            b_jmp.pack(side="right")
            b_del.pack(side="right", padx=(0, 4))
            b_add.pack(side="right", padx=(0, 4))
            self._ride_skill_btns.extend((b_add, b_del))
            sw = ScrolledTreeview(sub_f, columns=("sid",), show="tree headings", selectmode="browse")
            sw.pack(fill="x")
            tr = sw.tree
            tr.configure(height=3)
            tr.heading("#0", text="技能名称", anchor="w")
            tr.heading("sid", text="SID", anchor="w")
            tr.column("#0", width=110, minwidth=70)
            tr.column("sid", width=140, minwidth=90)
            tr.bind("<Double-1>", lambda _e, f=sf: self._jump_ride_skill(f))
            self._ride_skill_trees[sf] = tr

        # Lv1~10 stat bonus overview Treeview + single-tier 11-stat editor
        ttk.Label(
            rb,
            text="Lv1~Lv10 坐骑属性补正（-99~99，点击任意阶段行载入下方编辑）:",
            style="Muted.TLabel",
        ).pack(anchor="w", pady=(2, 2))
        stat_cols = tuple(jp for jp, _ in jc.STAT_FIELDS)
        twrap = ScrolledTreeview(rb, columns=stat_cols, show="tree headings", selectmode="browse")
        twrap.pack(fill="x", pady=(0, 6))
        self.ride_tiers_tree = twrap.tree
        self.ride_tiers_tree.configure(height=5)
        self.ride_tiers_tree.heading("#0", text="阶段", anchor="w")
        self.ride_tiers_tree.column("#0", width=52, minwidth=46, stretch=False)
        for jp, zh in jc.STAT_FIELDS:
            self.ride_tiers_tree.heading(jp, text=zh[:2], anchor="center")
            self.ride_tiers_tree.column(jp, width=42, minwidth=34, anchor="center")
        self.ride_tiers_tree.bind("<<TreeviewSelect>>", self._on_ride_tier_tree_select)

        tbar = ttk.Frame(rb, style="Card.TFrame")
        tbar.pack(fill="x", pady=(0, 4))
        ttk.Label(tbar, text="当前编辑阶段:", style="Muted.TLabel").pack(side="left")
        self._ride_tier_cb = ttk.Combobox(
            tbar,
            textvariable=self._ride_tier_var,
            state="readonly",
            width=7,
            values=[f"Lv{i}" for i in range(1, jc.RIDE_STAT_TIERS + 1)],
        )
        self._ride_tier_cb.pack(side="left", padx=(6, 10))
        self._ride_tier_cb.bind("<<ComboboxSelected>>", self._on_ride_tier_combo_select)

        rstat_grid = ttk.Frame(rb, style="Card.TFrame")
        rstat_grid.pack(fill="x", pady=(0, 6))
        self._ride_stat_vars = {}
        self._ride_stat_entries = {}
        for idx, (jp, zh) in enumerate(jc.STAT_FIELDS):
            ttk.Label(rstat_grid, text=zh[:2], style="Muted.TLabel").grid(row=0, column=idx, padx=2)
            sv = tk.StringVar()
            sv.trace_add("write", self._mark_ride_dirty)
            ent = ttk.Entry(rstat_grid, textvariable=sv, width=4, justify="center")
            ent.grid(row=1, column=idx, sticky="ew", padx=2, pady=2)
            rstat_grid.columnconfigure(idx, weight=1)
            self._ride_stat_vars[jp] = sv
            self._ride_stat_entries[jp] = ent

        rapply = ttk.Frame(rb, style="Card.TFrame")
        rapply.pack(fill="x")
        self._ride_apply_btn = ttk.Button(
            rapply, text="应用坐骑修改", style="Accent.TButton", command=self._apply_ride_edits
        )
        self._ride_apply_btn.pack(side="left", padx=(0, 6))
        self._ride_delta_btn = ttk.Button(
            rapply, text="Lv1~10 战斗属性 +N", style="Small.TButton", command=self._quick_ride_all_tiers_delta
        )
        self._ride_delta_btn.pack(side="left")

        c3 = SectionCard(parent, title="骑乘与下马形态属性差异对比")
        c3.pack(fill="x")
        self.dismount_diff_text = tk.Text(c3.content, height=6, width=28, wrap="word", state="disabled")
        self.dismount_diff_text.pack(fill="x")

    # ------------------------------------------------------------------
    # Tab 7: 支援效果 (Job.bin :: 支援効果)
    # ------------------------------------------------------------------
    def _build_support_tab(self, parent: ttk.Frame) -> None:
        # Card 1: Current job binding
        c1 = SectionCard(parent, title="当前兵种关联的支援效果（兵種.支援効果）")
        c1.pack(fill="x", pady=(0, 8))
        b1 = c1.content
        r1 = ttk.Frame(b1, style="Card.TFrame")
        r1.pack(fill="x", pady=(0, 4))
        ttk.Label(r1, text="当前兵种支援组:", style="Muted.TLabel").pack(side="left")
        self._sup_bind_cb = ttk.Combobox(r1, textvariable=self._sup_bind_var, state="readonly", width=18)
        self._sup_bind_cb.pack(side="left", padx=(6, 6))
        ttk.Button(r1, text="应用绑定", style="Accent.TButton", command=self._apply_job_support_binding).pack(
            side="left", padx=(0, 6)
        )
        ttk.Button(r1, text="定位至当前组", style="Small.TButton", command=self._locate_current_job_support_group).pack(
            side="left"
        )

        r1b = ttk.Frame(b1, style="Card.TFrame")
        r1b.pack(fill="x")
        ttk.Button(
            r1b,
            text="克隆为当前兵种独立分组…",
            style="Small.TButton",
            command=lambda: self._clone_support_group_dialog(assign_current_job=True),
        ).pack(side="left", padx=(0, 8))
        self._sup_bind_hint_lbl = ttk.Label(r1b, text="", style="Muted.TLabel")
        self._sup_bind_hint_lbl.pack(side="left")

        # Card 2: Support group 5x9 editor
        c2 = SectionCard(parent, title="支援效果分组数值编辑（Job.bin :: 支援効果，s16 整数）")
        c2.pack(fill="x", pady=(0, 8))
        b2 = c2.content

        sel_row = ttk.Frame(b2, style="Card.TFrame")
        sel_row.pack(fill="x", pady=(0, 4))
        ttk.Label(sel_row, text="编辑分组:", style="Muted.TLabel").pack(side="left")
        self._sup_group_cb = ttk.Combobox(sel_row, textvariable=self._sup_group_var, state="readonly", width=22)
        self._sup_group_cb.pack(side="left", padx=(6, 8))
        self._sup_group_cb.bind("<<ComboboxSelected>>", self._on_support_group_selected)
        self._sup_origin_lbl = ttk.Label(sel_row, text="", style="Muted.TLabel")
        self._sup_origin_lbl.pack(side="left")

        op_row = ttk.Frame(b2, style="Card.TFrame")
        op_row.pack(fill="x", pady=(0, 6))
        ttk.Button(
            op_row,
            text="克隆当前组…",
            style="Small.TButton",
            command=lambda: self._clone_support_group_dialog(assign_current_job=False),
        ).pack(side="left", padx=(0, 4))
        self._sup_del_btn = ttk.Button(
            op_row, text="删除新增组", style="Small.TButton", command=self._delete_current_support_group
        )
        self._sup_del_btn.pack(side="left", padx=(0, 4))
        ttk.Button(op_row, text="撤销本组修改", style="Small.TButton", command=self._undo_current_support_group).pack(
            side="left", padx=(0, 4)
        )
        ttk.Button(
            op_row, text="恢复本组原版", style="Small.TButton", command=self._restore_current_support_group_vanilla
        ).pack(side="left")

        self._sup_share_lbl = ttk.Label(b2, text="", style="Muted.TLabel", wraplength=540, justify="left")
        self._sup_share_lbl.pack(anchor="w", pady=(0, 6))

        # 5 stages x 9 stats fixed-width compact matrix
        grid_f = ttk.Frame(b2, style="Card.TFrame")
        grid_f.pack(fill="x", pady=(0, 6))
        ttk.Label(grid_f, text="阶段", style="SectionTitle.TLabel").grid(row=0, column=0, sticky="w", padx=(0, 6), pady=3)
        for ci, (jp, zh) in enumerate(jc.SUPPORT_STAT_FIELDS, start=1):
            grid_f.columnconfigure(ci, minsize=46)
            short_zh = {"物理攻击": "物攻", "魔法攻击": "魔攻", "物理防御": "物防", "魔法防御": "魔防", "攻击速度": "攻速"}.get(zh, zh)
            ttk.Label(grid_f, text=short_zh, style="Card.TLabel", justify="center").grid(
                row=0, column=ci, sticky="n", padx=2, pady=3
            )

        self._sup_cell_vars = []
        self._sup_cell_entries = []
        for ri, st_lbl in enumerate(jc.SUPPORT_STAGE_LABELS):
            ttk.Label(grid_f, text=st_lbl, style="Muted.TLabel").grid(row=ri + 1, column=0, sticky="w", padx=(0, 6), pady=1)
            row_vars: dict[str, tk.StringVar] = {}
            row_ents: dict[str, ttk.Entry] = {}
            for ci, (jp, _zh) in enumerate(jc.SUPPORT_STAT_FIELDS, start=1):
                sv = tk.StringVar(value="0")
                sv.trace_add("write", self._mark_support_dirty)
                ent = ttk.Entry(grid_f, textvariable=sv, width=4, justify="right", style="Stat.TEntry")
                ent.grid(row=ri + 1, column=ci, sticky="", padx=2, pady=1)
                row_vars[jp] = sv
                row_ents[jp] = ent
            self._sup_cell_vars.append(row_vars)
            self._sup_cell_entries.append(row_ents)

        apply_row = ttk.Frame(b2, style="Card.TFrame")
        apply_row.pack(fill="x")
        self._sup_apply_btn = ttk.Button(
            apply_row, text="应用本组数值修改", style="Accent.TButton", command=self._apply_support_group_edits
        )
        self._sup_apply_btn.pack(side="left", padx=(0, 6))
        self._sup_delta_btn = ttk.Button(
            apply_row, text="Lv1~4 全项 +N", style="Small.TButton", command=self._quick_support_delta
        )
        self._sup_delta_btn.pack(side="left", padx=(0, 6))
        self._sup_copy_btn = ttk.Button(
            apply_row, text="从其他分组复制数值…", style="Small.TButton", command=self._copy_support_from_other
        )
        self._sup_copy_btn.pack(side="left")

        # Card 3: Jobs sharing this support group
        c3 = SectionCard(parent, title="关联同一支援效果组的兵种（双击或点按钮跳转）")
        c3.pack(fill="x")
        b3 = c3.content
        bar3 = ttk.Frame(b3, style="Card.TFrame")
        bar3.pack(fill="x", pady=(0, 4))
        self._sup_users_count_lbl = ttk.Label(bar3, text="0 个关联兵种", style="Muted.TLabel")
        self._sup_users_count_lbl.pack(side="left")
        ttk.Button(bar3, text="跳转选中兵种 →", style="Small.TButton", command=self._jump_support_user_job).pack(side="right")

        uwrap = ScrolledTreeview(b3, columns=("rank", "origin", "jid"), show="tree headings", selectmode="browse")
        uwrap.pack(fill="x")
        self.sup_users_tree = uwrap.tree
        self.sup_users_tree.configure(height=5)
        self.sup_users_tree.heading("#0", text="兵种名称", anchor="w")
        self.sup_users_tree.heading("rank", text="阶位", anchor="w")
        self.sup_users_tree.heading("origin", text="来源", anchor="w")
        self.sup_users_tree.heading("jid", text="JID", anchor="w")
        self.sup_users_tree.column("#0", width=150)
        self.sup_users_tree.column("rank", width=70, stretch=False)
        self.sup_users_tree.column("origin", width=90, stretch=False)
        self.sup_users_tree.column("jid", width=180)
        self.sup_users_tree.bind("<Double-1>", lambda _e: self._jump_support_user_job())

    # ------------------------------------------------------------------
    # Tab 8: 外观与资源 (Stage 1: icon preview + AssetTable / AnimSet / Costume)
    # ------------------------------------------------------------------
    def _build_appearance_tab(self, parent: ttk.Frame) -> None:
        # Card 1: Icon preview + synced アイコン名 / アセットフラグ + resource completeness summary
        c1 = SectionCard(
            parent,
            title="图标预览与资源标记（与「基础信息」实时同步）",
            subtitle="修改图标名称或资源标记后需点击顶部「应用当前修改」写入会话；可点「刷新匹配预览」提前查看匹配结果",
        )
        c1.pack(fill="x", pady=(0, 8))
        b1 = c1.content

        top_row = ttk.Frame(b1, style="Card.TFrame")
        top_row.pack(fill="x", pady=(0, 6))

        icon_box = ttk.Frame(top_row, style="Card.TFrame")
        icon_box.pack(side="left", anchor="n", padx=(0, 12))
        self._app_icon_canvas = tk.Canvas(
            icon_box, width=72, height=72, highlightthickness=1, highlightbackground=self.p.get("border", "#3a4252")
        )
        self._app_icon_canvas.pack()
        draw_icon_backdrop(self._app_icon_canvas, self.p, 72, 72)

        form = ttk.Frame(top_row, style="Card.TFrame")
        form.pack(side="left", fill="x", expand=True)
        form.columnconfigure(1, weight=1)
        form.columnconfigure(3, weight=1)

        ttk.Label(form, text="图标名称 (アイコン名):", style="Muted.TLabel").grid(row=0, column=0, sticky="w", pady=3)
        ttk.Entry(form, textvariable=self._basic_vars["アイコン名"], width=18).grid(
            row=0, column=1, sticky="ew", padx=(6, 10), pady=3
        )
        ttk.Label(form, text="资源标记 (アセットフラグ):", style="Muted.TLabel").grid(row=0, column=2, sticky="w", pady=3)
        ttk.Entry(form, textvariable=self._basic_vars["アセットフラグ"], width=20).grid(
            row=0, column=3, sticky="ew", padx=(6, 0), pady=3
        )

        self._app_icon_meta_lbl = ttk.Label(form, text="游戏内图标: 等待加载", style="Muted.TLabel", wraplength=600, justify="left")
        self._app_icon_meta_lbl.grid(row=1, column=0, columnspan=4, sticky="w", pady=(4, 4))

        btn_row = ttk.Frame(form, style="Card.TFrame")
        btn_row.grid(row=2, column=0, columnspan=4, sticky="w", pady=(2, 0))
        ttk.Button(
            btn_row,
            text="从其他兵种复制外观引用…",
            style="Small.TButton",
            command=lambda: self._copy_from_other_job(("appearance",)),
        ).pack(side="left", padx=(0, 6))
        ttk.Button(
            btn_row,
            text="刷新匹配预览",
            style="Small.TButton",
            command=lambda: self._refresh_appearance_tab_if_active(force=True, use_live_draft=True),
        ).pack(side="left", padx=(0, 6))
        ttk.Button(
            btn_row,
            text="指定 RomFS…",
            style="Small.TButton",
            command=self._pick_romfs_dir,
        ).pack(side="left")

        self._app_summary_lbl = ttk.Label(b1, text="", style="SectionTitle.TLabel", wraplength=740, justify="left")
        self._app_summary_lbl.pack(anchor="w", pady=(2, 2))
        self._app_warn_lbl = ttk.Label(b1, text="", style="Muted.TLabel", wraplength=740, justify="left")
        self._app_warn_lbl.pack(anchor="w")

        # Card 2: AssetTable.bin matched rules
        c2 = SectionCard(parent, title="AssetTable.bin 模型与外观匹配规则（只读）")
        c2.pack(fill="x", pady=(0, 8))
        awrap = ScrolledTreeview(
            c2.content,
            columns=("cond", "body", "horse", "anim", "extra"),
            show="tree headings",
            selectmode="browse",
        )
        awrap.pack(fill="x")
        self.app_asset_tree = awrap.tree
        self.app_asset_tree.configure(height=7)
        self.app_asset_tree.heading("#0", text="匹配依据", anchor="w")
        self.app_asset_tree.heading("cond", text="触发条件", anchor="w")
        self.app_asset_tree.heading("body", text="体モデル / 体格", anchor="w")
        self.app_asset_tree.heading("horse", text="坐骑 / 马装", anchor="w")
        self.app_asset_tree.heading("anim", text="动画标记 (アニメ)", anchor="w")
        self.app_asset_tree.heading("extra", text="头 / 发 / 武器 / 饰品摘要", anchor="w")
        self.app_asset_tree.column("#0", width=95, minwidth=70, stretch=False)
        self.app_asset_tree.column("cond", width=185, minwidth=120)
        self.app_asset_tree.column("body", width=120, minwidth=90)
        self.app_asset_tree.column("horse", width=110, minwidth=80)
        self.app_asset_tree.column("anim", width=145, minwidth=100)
        self.app_asset_tree.column("extra", width=210, minwidth=120)

        # Card 3: AnimSet.bin battle animation sets
        c3 = SectionCard(parent, title="AnimSet.bin 战斗动作关联（AnimSet(バトル用)，只读）")
        c3.pack(fill="x", pady=(0, 8))
        anwrap = ScrolledTreeview(
            c3.content,
            columns=("via", "slots", "pfx", "sample"),
            show="tree headings",
            selectmode="browse",
        )
        anwrap.pack(fill="x")
        self.app_anim_tree = anwrap.tree
        self.app_anim_tree.configure(height=6)
        self.app_anim_tree.heading("#0", text="动作集名称 (兵種名)", anchor="w")
        self.app_anim_tree.heading("via", text="关联方式", anchor="w")
        self.app_anim_tree.heading("slots", text="动作槽", anchor="center")
        self.app_anim_tree.heading("pfx", text="AB 前缀", anchor="w")
        self.app_anim_tree.heading("sample", text="代表动作片段", anchor="w")
        self.app_anim_tree.column("#0", width=175, minwidth=120)
        self.app_anim_tree.column("via", width=130, minwidth=95)
        self.app_anim_tree.column("slots", width=60, minwidth=50, stretch=False)
        self.app_anim_tree.column("pfx", width=120, minwidth=85)
        self.app_anim_tree.column("sample", width=260, minwidth=140)

        # Card 4: Costume.bin costume restrictions
        c4 = SectionCard(parent, title="Costume.bin 服装限制关联（衣装制限，只读）")
        c4.pack(fill="x")
        cwrap = ScrolledTreeview(
            c4.content,
            columns=("char", "skill", "cond"),
            show="tree headings",
            selectmode="browse",
        )
        cwrap.pack(fill="x")
        self.app_costume_tree = cwrap.tree
        self.app_costume_tree.configure(height=4)
        self.app_costume_tree.heading("#0", text="关联方式", anchor="w")
        self.app_costume_tree.heading("char", text="受限角色", anchor="w")
        self.app_costume_tree.heading("skill", text="关联技能", anchor="w")
        self.app_costume_tree.heading("cond", text="生效条件", anchor="w")
        self.app_costume_tree.column("#0", width=135, minwidth=95)
        self.app_costume_tree.column("char", width=180, minwidth=120)
        self.app_costume_tree.column("skill", width=180, minwidth=120)
        self.app_costume_tree.column("cond", width=160, minwidth=100)

    # ------------------------------------------------------------------
    # Tab 9: 全部字段与引用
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
        ttk.Label(lbar, text="反向引用查询（双击可跳转兵种/角色/只读表）", style="SectionTitle.TLabel").pack(side="left")
        ttk.Button(lbar, text="刷新引用", style="Small.TButton", command=self._refresh_refs_tree).pack(side="right")
        if self._on_open_global_ref is not None:
            ttk.Button(lbar, text="在全局引用中打开", style="Small.TButton", command=self._on_click_global_ref).pack(
                side="right", padx=(0, 6)
            )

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
        prefixes = ("JID_", "IID_", "RID_", "SID_", "PID_")
        starts_prefixed = any(s.startswith(p) for p in prefixes)
        if s.endswith(")"):
            depth = 0
            for idx in range(len(s) - 1, -1, -1):
                ch = s[idx]
                if ch == ")":
                    depth += 1
                elif ch == "(":
                    depth -= 1
                    if depth == 0:
                        inner = s[idx + 1 : -1].strip()
                        before = s[:idx].strip()
                        has_sep = idx == 0 or s[idx - 1].isspace()
                        # Standard "中文名 (PREFIX_...)" — outermost balanced trailing parens preserve nested prefixed IDs
                        if inner and any(inner.startswith(p) for p in prefixes):
                            if has_sep or not starts_prefixed:
                                return inner
                        # Legacy "PREFIX_... (中文名)" separated by whitespace
                        if has_sep and before and any(before.startswith(p) for p in prefixes):
                            return before
                        # Non-prefixed fallback "显示名 (custom_id)"
                        if has_sep and before and inner and not starts_prefixed:
                            return inner
                        break
        return s

    def _refresh_static_comboboxes(self) -> None:
        if not self.session:
            return
        sup_names = self.session.support_group_names()
        self._support_cb.configure(values=sup_names)
        self._sup_bind_cb.configure(values=sup_names)
        self._sup_group_cb.configure(values=sup_names)
        ride_vals = [""] + [self._fmt_ride_ref(rid) for rid in self.session.all_ride_ids()]
        self._ride_cb.configure(values=ride_vals)
        self._ride_sel_cb.configure(values=[self._fmt_ride_ref(rid) for rid in self.session.all_ride_ids()])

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

    def _load_job_row_thumb(self, entry: tuple[str, str, str, int, tuple[int, int, int]]) -> tk.PhotoImage | None:
        jid, _disp, icon_name, sex, tint = entry
        return self._job_thumb_hydrator.get_or_load(
            (jid, icon_name, sex, tint),
            lambda: self.asset_resolver.load_job_icon_tk(jid, icon_name=icon_name, sex=sex, tint_rgb=tint, size=20),
        )

    def _refresh_job_list(self, keep_jid: str | None = None) -> None:
        if not self.session:
            return
        self._job_thumb_hydrator.cancel()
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
        thumb_queue: list[tuple[str, str, str, int, tuple[int, int, int]]] = []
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
            r_row = self.session.find_job_row(st.jid)
            ico_nm = str(r_row.values.get("アイコン名", "") or "") if r_row is not None else ""
            tint = (230, 92, 92) if st.category == "enemy" else (82, 160, 255)
            thumb_queue.append((st.jid, st.zh_name, ico_nm, st.sex, tint))
            shown += 1

        self._count_lbl.configure(text=f"显示 {shown} / {len(statuses)} 条")
        self._job_thumb_hydrator.enqueue(thumb_queue)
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
        guard_ui.show_shared(self, jid)
        self._populating = True
        try:
            self._cur_jid = jid
            st = self.session.job_status(jid)
            self.job_title_lbl.configure(text=f"{st.zh_name}  ({jid})")
            self.job_sub_lbl.configure(
                text=f"分类: {st.category} · 来源: {st.origin_status} · 阶位: {jc.RANK_LABELS.get(st.rank, st.rank)} · 移动力: {st.move_total}"
            )
            icon_name = str(row.values.get("アイコン名", "") or "")
            self._refresh_header_icon(jid, icon_name)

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

            # Tab 4: Skills + Growth.bin 技能習得 linkage (Growth tree lazy-loaded when active)
            self._refresh_skill_cat_buttons()
            self._refresh_skill_tree()
            self._growth_tab_loaded_key = None
            if self._is_skills_tab_active():
                self._refresh_growth_learn_if_active(force=True)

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
            if not self._ride_dirty:
                target_rid = rid if (rid and self.session.find_ride_row(rid) is not None) else (
                    self._cur_ride_id
                    if (self._cur_ride_id and self.session.find_ride_row(self._cur_ride_id) is not None)
                    else next((x for x in self.session.all_ride_ids() if x != "RID_無し"), "")
                )
                if target_rid:
                    self._populate_ride_editor(target_rid)

            # Tab 7: Support effects
            cur_sup = str(row.values.get("支援効果", "") or "")
            self._sup_bind_var.set(cur_sup)
            self._update_support_bind_hint(cur_sup)
            if not self._support_dirty:
                target_grp = cur_sup if cur_sup in self.session.support_group_names() else (
                    self.session.support_group_names()[0] if self.session.support_group_names() else ""
                )
                if target_grp:
                    self._populate_support_group(target_grp)

            # Tab 8: Appearance & resources (lazy-loaded when active)
            self._appearance_tab_loaded_key = None
            if self._is_appearance_tab_active():
                self._refresh_appearance_tab_if_active(force=True)

            # Tab 9: Raw fields & reverse refs (lazy-loaded on demand when active)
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
        preview = self.session.support_group_max_preview(gname)
        self._support_hint_lbl.configure(
            text=f"支援组「{gname or '無し'}」被 {len(users)} 个兵种共享 · 满级加成: {preview}"
        )
        self._update_support_bind_hint(gname)

    def _update_support_bind_hint(self, gname: str) -> None:
        if not self.session:
            return
        users = self.session.jobs_using_support(gname)
        preview = self.session.support_group_max_preview(gname)
        self._sup_bind_hint_lbl.configure(text=f"满级加成: {preview} · 共 {len(users)} 个兵种使用")

    def _open_support_tab_for_current_job(self) -> None:
        if not self.session:
            return
        gname = self._basic_vars["支援効果"].get().strip()
        self.tabs.select(self._tab_support_panel)
        if gname and gname in self.session.support_group_names() and gname != self._cur_support_group:
            if self._guard_support_draft(f"切换到支援组 {gname}"):
                self._populate_support_group(gname)

    def _mark_support_dirty(self, *_args: Any) -> None:
        if self._support_populating or not self.session or not self._cur_support_group:
            return
        if not self._support_dirty:
            self._support_dirty = True
            self._update_dirty_lbl()

    def _guard_support_draft(self, action_label: str) -> bool:
        if not self._support_dirty or not self._cur_support_group:
            return True
        ans = messagebox.askyesnocancel(
            "存在未应用的支援效果修改",
            f"当前支援效果分组「{self._cur_support_group}」有尚未应用的数值修改。\n"
            f"在「{action_label}」前是否先应用这些修改？\n\n"
            "• 是：先应用当前修改再继续\n"
            "• 否：放弃当前草稿并继续\n"
            "• 取消：留在当前分组",
            parent=self,
        )
        if ans is None:
            return False
        if ans is True:
            return self._apply_support_group_edits()
        self._support_dirty = False
        self._populate_support_group(self._cur_support_group)
        self._update_dirty_lbl()
        return True

    def _populate_support_group(self, group_name: str) -> None:
        if not self.session or not group_name:
            return
        self._support_populating = True
        try:
            self._cur_support_group = group_name
            self._sup_group_var.set(group_name)
            origin_map = {
                "vanilla": "原版",
                "mod_modified": "Mod 修改",
                "mod_added": "Mod 新增",
                "session_edited": "本次修改",
                "session_added": "本次新增",
            }
            orig = self.session.support_group_origin(group_name)
            editable = self.session.support_group_is_editable(group_name)
            is_van = self.session.support_group_is_vanilla(group_name)
            self._sup_origin_lbl.configure(text=f"状态: {origin_map.get(orig, orig)}")
            self._sup_del_btn.configure(state="disabled" if is_van else "normal")
            self._sup_apply_btn.configure(state="normal" if editable else "disabled")
            self._sup_delta_btn.configure(state="normal" if editable else "disabled")
            self._sup_copy_btn.configure(state="normal" if editable else "disabled")

            rows = self.session.support_group_summary(group_name)
            for ri, row_vars in enumerate(self._sup_cell_vars):
                for jp, sv in row_vars.items():
                    ent = self._sup_cell_entries[ri][jp]
                    if editable and ri < len(rows):
                        sv.set(str(rows[ri].get(jp, 0)))
                        ent.configure(state="normal")
                    else:
                        sv.set("-")
                        ent.configure(state="disabled")

            self._refresh_support_share_banner(group_name)
            self._refresh_support_users_tree(group_name)
            self._support_dirty = False
        finally:
            self._support_populating = False
        self._update_dirty_lbl()

    def _refresh_support_share_banner(self, group_name: str) -> None:
        if not self.session or not group_name:
            return
        editable = self.session.support_group_is_editable(group_name)
        rows = self.session.support_group_summary(group_name)
        users = self.session.jobs_using_support(group_name)
        if not editable:
            if group_name != jc.SUPPORT_EMPTY_GROUP and len(rows) != len(jc.SUPPORT_STAGE_LABELS):
                self._sup_share_lbl.configure(
                    text=(
                        f"⚠ 分组「{group_name}」包含异常阶段行数（当前 {len(rows)} 行，正常应为 "
                        f"{len(jc.SUPPORT_STAGE_LABELS)} 行），已禁止编辑；请恢复原版或检查源 Job.bin。"
                    ),
                    foreground=self.p.get("removed", "#e06c75"),
                )
            else:
                self._sup_share_lbl.configure(
                    text=f"「{group_name}」为原版 0 行空占位分组，不可编辑数值；如需为当前兵种配置支援加成，请先在上方切换分组或克隆已有分组。",
                    foreground=self.p["muted"],
                )
        elif len(users) >= 2:
            names_preview = "、".join(self.session.job_name(j) for j in users[:6])
            more = f" 等 {len(users)} 个兵种" if len(users) > 6 else f"（共 {len(users)} 个兵种）"
            self._sup_share_lbl.configure(
                text=f"⚠ 当前分组「{group_name}」由 {names_preview}{more} 共享，直接修改将同时影响全部关联兵种；如需仅修改当前兵种，请点击「克隆为当前兵种独立分组…」。",
                foreground=self.p.get("modified", "#e0a94f"),
            )
        elif len(users) == 1:
            self._sup_share_lbl.configure(
                text=f"当前分组「{group_name}」仅被 {self.session.job_name(users[0])} ({users[0]}) 独占使用，可安全独立编辑。",
                foreground=self.p.get("added", "#4caf7d"),
            )
        else:
            self._sup_share_lbl.configure(
                text=f"当前分组「{group_name}」暂未被任何兵种引用。",
                foreground=self.p["muted"],
            )

    def _refresh_support_users_tree(self, group_name: str) -> None:
        self.sup_users_tree.delete(*self.sup_users_tree.get_children())
        if not self.session or not group_name:
            self._sup_users_count_lbl.configure(text="0 个关联兵种")
            return
        users = self.session.jobs_using_support(group_name)
        self._sup_users_count_lbl.configure(text=f"共 {len(users)} 个兵种使用分组「{group_name}」")
        for jid in users:
            st = self.session.job_status(jid)
            self.sup_users_tree.insert(
                "",
                "end",
                iid=jid,
                text=st.zh_name,
                values=(jc.RANK_LABELS.get(st.rank, str(st.rank)), st.origin_status, jid),
            )

    def _on_support_group_selected(self, _e=None) -> None:
        if not self.session:
            return
        want = self._sup_group_var.get().strip()
        if not want or want == self._cur_support_group:
            return
        if not self._guard_support_draft(f"切换到支援组 {want}"):
            self._sup_group_var.set(self._cur_support_group)
            return
        self._populate_support_group(want)

    def _locate_current_job_support_group(self) -> None:
        if not self.session or not self._cur_jid:
            return
        row = self.session.find_job_row(self._cur_jid)
        if row is None:
            return
        gname = str(row.values.get("支援効果", "") or "")
        if gname and gname in self.session.support_group_names() and gname != self._cur_support_group:
            if not self._guard_support_draft(f"定位至支援组 {gname}"):
                return
            self._populate_support_group(gname)

    def _apply_job_support_binding(self) -> None:
        if not self.session or not self._cur_jid:
            return
        new_grp = self._sup_bind_var.get().strip()
        if not new_grp:
            return
        if not self._guard_overlapping_draft(["支援効果"], "修改当前兵种支援效果组"):
            return
        try:
            outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.update_job_fields(self._cur_jid, {'支援効果': new_grp}))
            if outcome is None:
                return False
            self._sync_fields_to_widgets(["支援効果"])
            self._sup_bind_var.set(new_grp)
            self._update_support_bind_hint(new_grp)
            if self._cur_support_group:
                # Preserve any unapplied 5x9 matrix draft; only refresh share warning & users list
                self._refresh_support_share_banner(self._cur_support_group)
                self._refresh_support_users_tree(self._cur_support_group)
            self._set_status(f"已将 {self._cur_jid} 支援效果组绑定为「{new_grp}」")
        except Exception as exc:
            messagebox.showerror("绑定支援组失败", str(exc), parent=self)

    def _confirm_shared_support_edit(self, group_name: str, action_desc: str) -> bool:
        assert self.session is not None
        users = self.session.jobs_using_support(group_name)
        if len(users) < 2:
            return True
        preview = "、".join(f"{self.session.job_name(j)}({j})" for j in users[:8])
        more = f" 等共 {len(users)} 个兵种" if len(users) > 8 else f"（共 {len(users)} 个兵种）"
        return bool(
            messagebox.askyesno(
                "确认修改共享支援效果组",
                f"支援效果分组「{group_name}」当前被多个兵种共享：\n{preview}{more}\n\n"
                f"继续执行「{action_desc}」将同时影响上述全部兵种。\n"
                "如果只想修改当前兵种，请点「否」后改用「克隆为当前兵种独立分组…」。\n\n确认继续？",
                parent=self,
            )
        )

    def _apply_support_group_edits(self) -> bool:
        if not self.session or not self._cur_support_group:
            return False
        gname = self._cur_support_group
        if not self.session.support_group_is_editable(gname):
            return False
        cur_rows = self.session.support_group_summary(gname)
        new_rows: list[dict[str, str]] = []
        for ri in range(len(cur_rows)):
            new_rows.append({jp: self._sup_cell_vars[ri][jp].get().strip() for jp, _ in jc.SUPPORT_STAT_FIELDS})
        # Check if anything actually changed before prompting for shared-group confirmation
        try:
            changed_preview = False
            for ri, rdict in enumerate(new_rows):
                for jp, zh in jc.SUPPORT_STAT_FIELDS:
                    iv = self.session._coerce_support_s16(f"Lv{ri}.{zh}", rdict[jp])
                    if iv != cur_rows[ri].get(jp, 0):
                        changed_preview = True
        except Exception as exc:
            messagebox.showerror("支援效果数值校验失败", str(exc), parent=self)
            return False

        if not changed_preview:
            self._support_dirty = False
            self._update_dirty_lbl()
            return True
        if not getattr(self, "impact_guard_host", None) and not self._confirm_shared_support_edit(gname, f"保存分组「{gname}」数值修改"):
            return False
        try:
            outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.update_support_group_rows(gname, new_rows),
                template=guard_ui.guard.template_key("job_support", gname))
            if outcome is None:
                return False
            gname = outcome.binding or gname
            changed = outcome.value
            self._support_dirty = False
            self._populate_support_group(gname)
            self._update_support_hint()
            self._notify_changed()
            self._set_status(f"已更新支援效果组「{gname}」（{len(changed)} 项数值变化）")
            return True
        except Exception as exc:
            messagebox.showerror("应用支援效果修改失败", str(exc), parent=self)
            return False

    def _quick_support_delta(self) -> None:
        if not self.session or not self._cur_support_group:
            return
        gname = self._cur_support_group
        if not self.session.support_group_is_editable(gname):
            return
        if not self._guard_support_draft("全项增减"):
            return
        delta = simpledialog.askinteger(
            "Lv1~4 全项增减",
            f"对支援组「{gname}」的 Lv1~Lv4 全部 9 项属性增减多少？（可填负数）",
            parent=self,
        )
        if delta is None or delta == 0:
            return
        if not getattr(self, "impact_guard_host", None) and not self._confirm_shared_support_edit(gname, f"Lv1~4 全项 {delta:+d}"):
            return
        try:
            outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.apply_support_group_delta(gname, delta, include_lv0=False),
                template=guard_ui.guard.template_key("job_support", gname))
            if outcome is None:
                return False
            gname = outcome.binding or gname
            changed = outcome.value
            self._populate_support_group(gname)
            self._update_support_hint()
            self._notify_changed()
            self._set_status(f"已对支援组「{gname}」应用 {delta:+d}（{len(changed)} 项变化）")
        except Exception as exc:
            messagebox.showerror("快捷调整失败", str(exc), parent=self)

    def _copy_support_from_other(self) -> None:
        if not self.session or not self._cur_support_group:
            return
        gname = self._cur_support_group
        if not self.session.support_group_is_editable(gname):
            return
        if not self._guard_support_draft("从其他分组复制数值"):
            return
        entries = [
            (st["name"], f"{st['name']}（满级: {st['preview']}）")
            for st in self.session.all_support_group_statuses()
            if st["is_editable"] and st["name"] != gname
        ]
        if not entries:
            return
        dlg = _SimpleListPickerDialog(self, "选择源支援效果分组", entries, self.p)
        self.wait_window(dlg)
        if not dlg.result:
            return
        if not getattr(self, "impact_guard_host", None) and not self._confirm_shared_support_edit(gname, f"从「{dlg.result}」复制全部数值"):
            return
        try:
            outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.copy_support_group_values(gname, dlg.result),
                template=guard_ui.guard.template_key("job_support", gname))
            if outcome is None:
                return False
            gname = outcome.binding or gname
            changed = outcome.value
            self._populate_support_group(gname)
            self._update_support_hint()
            self._notify_changed()
            self._set_status(f"已从「{dlg.result}」复制支援数值到「{gname}」（{len(changed)} 项变化）")
        except Exception as exc:
            messagebox.showerror("复制失败", str(exc), parent=self)

    def _clone_support_group_dialog(self, *, assign_current_job: bool) -> None:
        if not self.session:
            return
        if not self._guard_support_draft("克隆独立支援效果组"):
            return
        if assign_current_job and not self._cur_jid:
            return
        if assign_current_job and not self._guard_overlapping_draft(["支援効果"], "克隆并绑定独立支援效果组"):
            return

        # Pick source group: prefer current job's group (when assign_current_job) or active editor group;
        # fall back to first editable group if current is empty 0-row 無し.
        src = ""
        if assign_current_job and self._cur_jid:
            row = self.session.find_job_row(self._cur_jid)
            if row is not None:
                cand = str(row.values.get("支援効果", "") or "")
                if self.session.support_group_is_editable(cand):
                    src = cand
        if not src and self._cur_support_group and self.session.support_group_is_editable(self._cur_support_group):
            src = self._cur_support_group
        if not src:
            editable = [st["name"] for st in self.session.all_support_group_statuses() if st["is_editable"]]
            if not editable:
                messagebox.showerror("无法克隆", "未找到有效的非空支援效果分组作为模板。", parent=self)
                return
            src = editable[0]

        base_sug = f"{self.session.job_name(self._cur_jid)}専用" if (assign_current_job and self._cur_jid) else f"{src}_独立"
        existing = set(self.session.support_group_names())
        sug = base_sug
        idx = 2
        while sug in existing:
            sug = f"{base_sug}{idx}"
            idx += 1

        new_name = simpledialog.askstring(
            "克隆独立支援效果组",
            f"基于模板分组「{src}」创建新支援效果分组。\n"
            + (f"创建后将自动绑定到当前兵种 {self.session.job_name(self._cur_jid)} ({self._cur_jid})。\n" if (assign_current_job and self._cur_jid) else "")
            + "请输入新分组名称：",
            initialvalue=sug,
            parent=self,
        )
        if not new_name:
            return
        try:
            outcome = guard_ui.guarded_edit(self, self._cur_jid if assign_current_job else "", lambda trial: trial.clone_support_group(src, new_name, assign_to_jid=self._cur_jid if assign_current_job else None))
            if outcome is None:
                return False
            created = outcome.value
            self._refresh_static_comboboxes()
            if assign_current_job and self._cur_jid:
                self._sync_fields_to_widgets(["支援効果"])
                self._sup_bind_var.set(created)
                self._update_support_bind_hint(created)
            self._populate_support_group(created)
            self._update_support_hint()
            self._notify_changed()
            self._set_status(f"已克隆独立支援效果组「{created}」（模板: {src}）")
        except Exception as exc:
            messagebox.showerror("克隆支援效果组失败", str(exc), parent=self)

    def _undo_current_support_group(self) -> None:
        if not self.session or not self._cur_support_group:
            return
        gname = self._cur_support_group
        had_draft = self._support_dirty
        if (getattr(self, "impact_guard_host", None)
                and self.session._find_support_group(self.session.base_job, gname) is None):
            return self._delete_current_support_group()
        try:
            outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.undo_support_group(gname),
                template=guard_ui.guard.template_key("job_support", gname))
            if outcome is None:
                return False
            gname = outcome.binding or gname
            undone = outcome.value
        except Exception as exc:
            messagebox.showerror("撤销支援组失败", str(exc), parent=self)
            return
        if undone or had_draft:
            self._support_dirty = False
            self._refresh_static_comboboxes()
            names = self.session.support_group_names()
            next_g = gname if gname in names else (names[0] if names else "")
            if next_g:
                self._populate_support_group(next_g)
            self._update_support_hint()
            self._notify_changed()
            self._set_status(f"已撤销支援效果组「{gname}」的本次修改")

    def _restore_current_support_group_vanilla(self) -> None:
        if not self.session or not self._cur_support_group:
            return
        gname = self._cur_support_group
        if not self.session.support_group_is_vanilla(gname):
            messagebox.showinfo("提示", f"「{gname}」为新增分组，无原版数据；如需移除请使用「删除新增组」。", parent=self)
            return
        if not getattr(self, "impact_guard_host", None) and not self._confirm_shared_support_edit(gname, f"恢复分组「{gname}」为原版数值"):
            return
        try:
            outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.restore_support_group_vanilla(gname),
                template=guard_ui.guard.template_key("job_support", gname))
            if outcome is None:
                return False
            gname = outcome.binding or gname
            restored = outcome.value
            if restored or self._support_dirty:
                self._support_dirty = False
                self._populate_support_group(gname)
                self._update_support_hint()
                self._notify_changed()
                self._set_status(f"已将支援效果组「{gname}」恢复为原版数值")
        except Exception as exc:
            messagebox.showerror("恢复原版失败", str(exc), parent=self)

    def _delete_current_support_group(self) -> None:
        if not self.session or not self._cur_support_group:
            return
        gname = self._cur_support_group
        if self.session.support_group_is_vanilla(gname):
            messagebox.showinfo("提示", f"原版支援效果分组「{gname}」不允许删除。", parent=self)
            return
        if not messagebox.askyesno("确认删除新增支援组", f"确定删除自定义支援效果分组「{gname}」？", parent=self):
            return
        try:
            if not guard_ui.guarded_delete(self, gname, "delete_added_support_group", gname):
                return
            self._support_dirty = False
            self._refresh_static_comboboxes()
            names = self.session.support_group_names()
            next_g = names[1] if len(names) > 1 else (names[0] if names else "")
            if next_g:
                self._populate_support_group(next_g)
            self._update_support_hint()
            self._notify_changed()
            self._set_status(f"已删除新增支援效果组「{gname}」")
        except Exception as exc:
            messagebox.showerror("删除失败", str(exc), parent=self)

    def _jump_support_user_job(self) -> None:
        if not self.session:
            return
        sel = self.sup_users_tree.selection()
        if not sel:
            messagebox.showinfo("提示", "请先在下方列表中选中一个兵种。", parent=self)
            return
        target_jid = sel[0]
        if self.select_job_by_id(target_jid):
            self.tabs.select(self._tab_basic_panel)
            self._set_status(f"已跳转至兵种：{self.session.job_name(target_jid)} ({target_jid})")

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
            outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.apply_job_form_edits(jid, changes, name_text=new_name, help_text=new_help))
            if outcome is None:
                return False
            applied = outcome.value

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
            outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.fork_job_text_label(jid, field, initial_text=typed_text))
            if outcome is None:
                return False
            new_lbl = outcome.value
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
        try:
            outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.undo_job(self._cur_jid))
            if outcome is None:
                return False
            undone = outcome.value
        except Exception as exc:
            messagebox.showerror("撤销失败", str(exc), parent=self)
            return
        if undone or had_draft:
            self._form_dirty = False
            self._refresh_static_comboboxes()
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
        try:
            outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.restore_job_vanilla(self._cur_jid))
            if outcome is None:
                return False
            restored = outcome.value
        except Exception as exc:
            messagebox.showerror("恢复原版失败", str(exc), parent=self)
            return
        if restored or had_draft:
            self._form_dirty = False
            self._refresh_static_comboboxes()
            self._refresh_job_list(keep_jid=self._cur_jid)
            self._populate_job(self._cur_jid)
            self._notify_changed()
            self._set_status(f"已将 {self._cur_jid} 恢复为原版")

    def _open_batch_edit_dialog(self, *, initial_op: str | None = None) -> None:
        if not self.session:
            return
        if not self._guard_unapplied_draft("打开批量修改"):
            return
        filtered = list(self.job_tree.get_children())
        dlg = _BatchEditJobsDialog(
            self,
            self.session,
            self.p,
            current_jid=self._cur_jid,
            filtered_jids=filtered,
            initial_op=initial_op,
        )
        self.wait_window(dlg)
        if not dlg.result:
            return
        rep = dlg.result
        self._refresh_job_list(keep_jid=self._cur_jid)
        if self._cur_jid and self.session.find_job_row(self._cur_jid) is not None:
            self._populate_job(self._cur_jid)
        self._refresh_raw_tab_if_active(force=True)
        self._notify_changed()
        clamp_note = f"，钳位 {rep['clamped_count']} 项" if rep.get("clamped_count") else ""
        self._set_status(
            f"批量修改完成：共修改 {rep['changed_jobs']} 个兵种（{rep['changed_fields']} 项字段{clamp_note}）"
        )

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
                outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.apply_stat_group_op(self._cur_jid, suf, delta=val))
                if outcome is None:
                    return False
                applied = outcome.value
            elif kind == "scale":
                val = simpledialog.askfloat("全属性倍率", f"对「{lbl}」的 9 项战斗属性乘以倍率（如 1.2）：", parent=self)
                if val is None:
                    return
                outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.apply_stat_group_op(self._cur_jid, suf, scale=val))
                if outcome is None:
                    return False
                applied = outcome.value
            elif kind == "set":
                val = simpledialog.askinteger("统一设值", f"将「{lbl}」的 9 项战斗属性统一设为：", parent=self)
                if val is None:
                    return
                outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.apply_stat_group_op(self._cur_jid, suf, set_value=val))
                if outcome is None:
                    return False
                applied = outcome.value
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
            elif sec == "appearance":
                affected.extend(("アイコン名", "アセットフラグ"))
        if not self._guard_overlapping_draft(affected, "从其他兵种复制配置"):
            return
        entries = [(jid, self.session.job_name(jid)) for jid in self.session.all_job_ids() if jid != self._cur_jid]
        dlg = _SimpleListPickerDialog(self, "选择源兵种进行复制", entries, self.p)
        self.wait_window(dlg)
        if not dlg.result:
            return
        try:
            outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.copy_from_job(self._cur_jid, dlg.result, sections=sections))
            if outcome is None:
                return False
            applied = outcome.value
            self._sync_fields_to_widgets(applied or affected)
            if applied:
                self._refresh_raw_tab_if_active(force=True)
                self._notify_changed()
            self._set_status(f"已从 {dlg.result} 复制配置到 {self._cur_jid}")
        except Exception as exc:
            messagebox.showerror("复制失败", str(exc), parent=self)

    def _sync_dismount_sections(self, sections: tuple[str, ...]) -> None:
        if not self.session or not self._cur_jid:
            return
        if not self._guard_unapplied_draft("同步至对应下马/骑乘形态"):
            return
        try:
            partner = self.session.dismount_of(self._cur_jid)[0] or self.session.mounted_of(self._cur_jid)
            outcome = guard_ui.guarded_edit(self, partner, lambda trial: trial.sync_with_dismount_partner(
                self._cur_jid, sections=sections))
            if outcome is None:
                return
            partner, applied = outcome.value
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
            outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.update_job_fields(self._cur_jid, changes))
            if outcome is None:
                return False
            applied = outcome.value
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
            outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.update_job_fields(self._cur_jid, {'専用装備': cur}))
            if outcome is None:
                return False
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
            outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.update_job_fields(self._cur_jid, {'専用装備': cur}))
            if outcome is None:
                return False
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
        outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.update_job_fields(self._cur_jid, {sf: cur}))
        if outcome is None:
            return False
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
        outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.update_job_fields(self._cur_jid, {sf: cur}))
        if outcome is None:
            return False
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
            outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.update_job_fields(self._cur_jid, {sf: cur}))
            if outcome is None:
                return False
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
        outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.update_job_fields(self._cur_jid, {sf: cur}))
        if outcome is None:
            return False
        self._refresh_skill_tree()
        self.skill_tree.selection_set(f"SK:{ni}")
        self._notify_changed()

    def _clear_skill_cat(self) -> None:
        if not self.session or not self._cur_jid:
            return
        sf = self._active_skill_cat.get()
        outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.update_job_fields(self._cur_jid, {sf: []}))
        if outcome is None:
            return False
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
        outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.update_job_fields(self._cur_jid, changes))
        if outcome is None:
            return False
        self._refresh_skill_cat_buttons()
        self._refresh_skill_tree()
        self._refresh_raw_tab_if_active(force=True)
        self._notify_changed()

    def _jump_selected_skill(self) -> None:
        sel = self.skill_tree.selection()
        if not sel:
            messagebox.showinfo("提示", "请先在技能列表中选择一个技能。", parent=self)
            return
        if self._on_open_skill is None:
            return
        vals = self.skill_tree.item(sel[0], "values")
        if vals and vals[0]:
            self._on_open_skill(vals[0])

    def _refresh_growth_learn_if_active(self, *, force: bool = False) -> None:
        if not self.session or not self._cur_jid:
            self._growth_learn_cache = None
            self._growth_tab_loaded_key = None
            self.growth_learn_tree.delete(*self.growth_learn_tree.get_children())
            self._growth_learn_summary_lbl.configure(text="")
            return
        if not self._is_skills_tab_active():
            self._growth_tab_loaded_key = None
            return
        mode = self._growth_learn_mode.get()
        key = (
            self._cur_jid,
            self.session._session_rev,
            self.session._edit_seq,
            self.session._person_companion_rev(),
            self.session._item_skill_companion_rev(),
            mode,
        )
        if not force and self._growth_tab_loaded_key == key:
            return
        need_char = mode.startswith("关联角色专属") or mode.startswith("全部相关")
        need_all = mode.startswith("全部通用资质")
        self._growth_learn_cache = self.session.job_skill_learning_links(
            self._cur_jid,
            include_char_entries=need_char,
            include_generic_all=need_all,
        )
        self._growth_learn_summary_lbl.configure(text=self._growth_learn_cache["summary"])
        self._render_growth_learn_tree()
        self._growth_tab_loaded_key = key

    def _refresh_growth_learn_tree(self) -> None:
        self._growth_tab_loaded_key = None
        if self._is_skills_tab_active():
            self._refresh_growth_learn_if_active(force=True)

    def _render_growth_learn_tree(self) -> None:
        self.growth_learn_tree.delete(*self.growth_learn_tree.get_children())
        data = self._growth_learn_cache
        if not data:
            return
        mode = self._growth_learn_mode.get()
        if mode.startswith("仅擅长加成"):
            rows = data["generic_specialty"]
        elif mode.startswith("关联角色专属"):
            rows = data["char_entries"]
        elif mode.startswith("全部相关"):
            rows = list(data["generic_matched"]) + list(data["char_entries"])
        elif mode.startswith("全部通用资质"):
            rows = data["generic_all"]
        else:
            rows = data["generic_matched"]
        for idx, it in enumerate(rows):
            self.growth_learn_tree.insert(
                "",
                "end",
                iid=f"gl_{idx}",
                text=it["skill_name"],
                values=(it["sid"], it["source_label"], it["req_text"], it["skill_help"]),
            )

    def _jump_selected_growth_skill(self) -> None:
        sel = self.growth_learn_tree.selection()
        if not sel:
            messagebox.showinfo("提示", "请先在技能习得列表中选择一个技能。", parent=self)
            return
        if self._on_open_skill is None:
            return
        vals = self.growth_learn_tree.item(sel[0], "values")
        if vals and vals[0]:
            self._on_open_skill(vals[0])

    def _populate_appearance_tab(
        self,
        jid: str,
        *,
        icon_name_override: str | None = None,
        asset_flag_override: str | None = None,
        is_draft_preview: bool = False,
    ) -> None:
        if not self.session:
            return
        info = self.session.job_appearance_summary(
            jid,
            icon_name_override=icon_name_override,
            asset_flag_override=asset_flag_override,
        )
        icon_name = info["icon_name"]
        sex, tint = self._job_icon_params(jid)
        job_arc = self.asset_resolver.detect_job_icon_arc()
        res = self.asset_resolver.load_job_icon(jid, icon_name=icon_name, sex=sex, arc_rel=job_arc, tint_rgb=tint)
        self._job_icon_photo = render_icon_preview(
            self._app_icon_canvas,
            self._app_icon_meta_lbl,
            self.p,
            res,
            arc_available=bool(job_arc),
            arc_filename=job_arc or "兵种图标图集",
            explicit_name=icon_name,
            row_key=jid,
            canvas_size=72,
            icon_size=64,
        )
        if res is None and not job_arc and ga.can_decode_bntx():
            if self.asset_resolver.romfs_root:
                self._app_icon_meta_lbl.configure(
                    text=(
                        f"游戏内图标: 已指定 RomFS ({self.asset_resolver.romfs_root.name})，"
                        "但在 Layout/Textures/*.arc.zst 中未发现匹配兵种图标贴图（也可在 icons/jobs/ 放同名 PNG）"
                    ),
                    foreground=self.p.get("muted", "#9099aa"),
                )
            else:
                self._app_icon_meta_lbl.configure(
                    text=(
                        "游戏内图标: 当前目录/主 Mod 仅含道具与技能图标，不含兵种图标图集；"
                        "请点下方「指定 RomFS…」选择完整游戏 romfs 目录（或在 icons/jobs/ 放同名 PNG）"
                    ),
                    foreground=self.p.get("muted", "#9099aa"),
                )

        draft_tag = "  [草稿预览 · 尚未应用]" if is_draft_preview else ""
        partner_txt = ""
        if info["partner"]:
            p_jid, p_nm = info["partner"]
            partner_txt = f" · 骑乘/下马对应: {p_nm} ({p_jid})"
        self._app_summary_lbl.configure(text=info["summary_line"] + partner_txt + draft_tag)

        diag_warnings = list(info["warnings"])
        if job_arc:
            if res is None and icon_name:
                diag_warnings.append(f"图标「{icon_name}」在 {job_arc} 中未命中")
            elif res is not None and res.match_mode == "explicit_fallback":
                diag_warnings.append(f"图标「{res.missing_explicit}」未命中，已回退显示 {res.note}")

        if diag_warnings:
            self._app_warn_lbl.configure(
                text="提示: " + "；".join(diag_warnings),
                foreground=self.p.get("modified", "#e0a958"),
            )
        else:
            extra_ai = (
                f" · 命中アセット情報: {', '.join(info['asset_info_hits'][:4])}"
                if info["asset_info_hits"]
                else ""
            )
            self._app_warn_lbl.configure(
                text=(
                    f"已找到相关资源规则（AssetTable: JID {info['jid_rule_count']} 条 / "
                    f"资源标记 {info['aid_rule_count']} 条）{extra_ai}"
                ),
                foreground=self.p.get("muted", "#9099aa"),
            )

        self.app_asset_tree.delete(*self.app_asset_tree.get_children())
        for i, r in enumerate(info["asset_rules"]):
            body_txt = r["body_model"] + (f" (体格{r['physique']})" if r["physique"] else "")
            horse_txt = r["horse_model"]
            if r["horse_equip"]:
                horse_txt = f"{horse_txt} [{r['horse_equip']}]" if horse_txt else r["horse_equip"]
            self.app_asset_tree.insert(
                "",
                "end",
                iid=f"at_{i}",
                text=r["match_via"],
                values=(
                    r["cond_summary"],
                    body_txt or "—",
                    horse_txt or "—",
                    ", ".join(r["anims"]) or "—",
                    r["extra_summary"] or "—",
                ),
            )

        self.app_anim_tree.delete(*self.app_anim_tree.get_children())
        for i, r in enumerate(info["anim_sets"]):
            self.app_anim_tree.insert(
                "",
                "end",
                iid=f"an_{i}",
                text=r["name"],
                values=(
                    r["match_via"],
                    str(r["slots"]),
                    ", ".join(r["ab_prefixes"][:3]) or "—",
                    r["sample_motions"],
                ),
            )

        self.app_costume_tree.delete(*self.app_costume_tree.get_children())
        for i, r in enumerate(info["costume_rules"]):
            self.app_costume_tree.insert(
                "",
                "end",
                iid=f"cs_{i}",
                text=r["match_via"],
                values=(r["person_label"], r["skill_label"], r["cond_text"]),
            )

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
            outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.update_job_fields(self._cur_jid, {'性別': 0}))
            if outcome is None:
                return False
        elif what == "banned":
            outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.update_job_fields(self._cur_jid, {'CC禁止キャラ': []}))
            if outcome is None:
                return False
        elif what in ("CC必要条件", "CC秘匿条件"):
            outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.update_job_fields(self._cur_jid, {what: []}))
            if outcome is None:
                return False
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
        outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.update_job_fields(self._cur_jid, {cfld: cur}))
        if outcome is None:
            return False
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
        outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.update_job_fields(self._cur_jid, {cfld: cur}))
        if outcome is None:
            return False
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
            outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.update_job_fields(self._cur_jid, {cfld: cur}))
            if outcome is None:
                return False
            self._refresh_cond_trees()
            self._refresh_raw_tab_if_active(force=True)
            self._notify_changed()

    def _restore_single_field(self, field: str) -> None:
        if not self.session or not self._cur_jid:
            return
        if not self._guard_overlapping_draft([field], f"恢复字段 {field}"):
            return
        outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.restore_field_vanilla(self._cur_jid, field))
        if outcome and outcome.value:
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
            outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.update_job_fields(self._cur_jid, {'CC禁止キャラ': cur}))
            if outcome is None:
                return False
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
            outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.update_job_fields(self._cur_jid, {'CC禁止キャラ': cur}))
            if outcome is None:
                return False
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

    # 乗り物 (28 rides) lightweight editor handlers
    def _mark_ride_dirty(self, *_args: Any) -> None:
        if self._ride_populating or not self.session or not self._cur_ride_id:
            return
        if not self.session.ride_is_editable(self._cur_ride_id):
            return
        if not self._ride_dirty:
            self._ride_dirty = True
            self._update_dirty_lbl()

    def _guard_ride_draft(self, action_label: str) -> bool:
        if not (self.session and self._cur_ride_id and self._ride_dirty):
            return True
        ans = messagebox.askyesnocancel(
            "坐骑配置有未应用修改",
            f"当前坐骑「{self.session.ride_name(self._cur_ride_id)} ({self._cur_ride_id})」有尚未应用的修改。\n"
            f"在「{action_label}」前是否先应用这些修改？",
            parent=self,
        )
        if ans is None:
            return False
        if ans is True:
            return self._apply_ride_edits()
        self._ride_dirty = False
        self._populate_ride_editor(self._cur_ride_id)
        self._update_dirty_lbl()
        return True

    def _confirm_shared_ride_edit(self, rid: str, action_desc: str) -> bool:
        assert self.session is not None
        users = self.session.jobs_using_ride(rid)
        if len(users) < 2:
            return True
        preview = "、".join(f"{self.session.job_name(j)}({j})" for j in users[:8])
        more = f" 等共 {len(users)} 个兵种" if len(users) > 8 else f"（共 {len(users)} 个兵种）"
        return bool(
            messagebox.askyesno(
                "确认修改共享坐骑配置",
                f"坐骑「{self.session.ride_name(rid)} ({rid})」当前被多个兵种共享：\n{preview}{more}\n\n"
                f"继续执行「{action_desc}」将同时影响上述全部兵种。确认继续？",
                parent=self,
            )
        )

    def _populate_ride_editor(self, rid: str, *, tier: int | None = None) -> None:
        if not self.session:
            return
        row = self.session.find_ride_row(rid)
        if row is None:
            return
        self._ride_populating = True
        try:
            self._cur_ride_id = rid
            self._ride_sel_var.set(self._fmt_ride_ref(rid))
            editable = self.session.ride_is_editable(rid)
            st_lbl = {
                "vanilla": "来源: 原版",
                "mod_modified": "来源: Mod修改",
                "session_modified": "来源: 本次修改",
            }.get(self.session.ride_status(rid), "")
            self._ride_origin_lbl.configure(text=st_lbl)

            users = self.session.jobs_using_ride(rid)
            if not editable:
                self._ride_share_lbl.configure(
                    text="ℹ 占位坐骑 RID_無し 为只读项，请选择其他坐骑进行编辑。",
                    foreground=self.p.get("muted", "#9099aa"),
                )
            elif len(users) >= 2:
                names = "、".join(self.session.job_name(j) for j in users[:6])
                more = f" 等 {len(users)} 个兵种" if len(users) > 6 else f"（{len(users)} 个兵种）"
                self._ride_share_lbl.configure(
                    text=f"⚠ 当前坐骑被 {names}{more} 共享，修改将同时影响全部关联兵种。",
                    foreground=self.p.get("modified", "#e0a958"),
                )
            elif len(users) == 1:
                self._ride_share_lbl.configure(
                    text=f"当前坐骑由 {self.session.job_name(users[0])} ({users[0]}) 独占使用。",
                    foreground=self.p.get("muted", "#9099aa"),
                )
            else:
                self._ride_share_lbl.configure(
                    text="当前坐骑未被兵种表设为默认坐骑（通常为玩家可获取/成长坐骑）。",
                    foreground=self.p.get("muted", "#9099aa"),
                )

            for fname, _zh, _ft in jc.RIDE_SCALAR_FIELDS:
                val = int(row.values.get(fname, 0) or 0)
                if fname == "種類":
                    self._ride_scalar_vars[fname].set(f"{val}: {jc.RIDE_KIND_LABELS.get(val, '未知')}")
                else:
                    self._ride_scalar_vars[fname].set(str(val))

            w_state = "normal" if editable else "disabled"
            cb_state = "readonly" if editable else "disabled"
            for idx, w in enumerate(self._ride_scalar_widgets):
                fname = jc.RIDE_SCALAR_FIELDS[idx][0]
                w.configure(state=cb_state if fname == "種類" else w_state)
            for b in self._ride_skill_btns:
                b.configure(state=w_state)
            for ent in self._ride_stat_entries.values():
                ent.configure(state=w_state)
            for btn in (self._ride_apply_btn, self._ride_delta_btn, self._ride_undo_btn, self._ride_restore_btn):
                btn.configure(state=w_state)

            self._refresh_ride_skill_trees(rid)
            self._refresh_ride_tiers_tree(rid)
            use_tier = tier if (tier is not None and 1 <= tier <= jc.RIDE_STAT_TIERS) else self._ride_cur_tier
            self._load_ride_tier_into_entries(rid, use_tier)
            self._ride_dirty = False
        finally:
            self._ride_populating = False
        self._update_dirty_lbl()

    def _refresh_ride_skill_trees(self, rid: str) -> None:
        assert self.session is not None
        row = self.session.find_ride_row(rid)
        for sf, _lbl in jc.RIDE_SKILL_ARRAY_FIELDS:
            tr = self._ride_skill_trees[sf]
            tr.delete(*tr.get_children())
            if row is None:
                continue
            for idx, sid in enumerate(row.values.get(sf, []) or []):
                tr.insert("", "end", iid=f"{sf}:{idx}", text=self.session.skill_name(sid), values=(sid,))

    def _refresh_ride_tiers_tree(self, rid: str) -> None:
        assert self.session is not None
        self.ride_tiers_tree.delete(*self.ride_tiers_tree.get_children())
        for t in range(1, jc.RIDE_STAT_TIERS + 1):
            st_map = self.session.ride_tier_stats(rid, t)
            vals = tuple(str(st_map[jp]) for jp, _ in jc.STAT_FIELDS)
            self.ride_tiers_tree.insert("", "end", iid=f"T:{t}", text=f"Lv{t}", values=vals)

    def _load_ride_tier_into_entries(self, rid: str, tier: int) -> None:
        assert self.session is not None
        prev_pop = self._ride_populating
        self._ride_populating = True
        try:
            self._ride_cur_tier = tier
            self._ride_tier_var.set(f"Lv{tier}")
            st_map = self.session.ride_tier_stats(rid, tier)
            for jp, _ in jc.STAT_FIELDS:
                self._ride_stat_vars[jp].set(str(st_map[jp]))
            tid = f"T:{tier}"
            if self.ride_tiers_tree.exists(tid):
                self.ride_tiers_tree.selection_set(tid)
                self.ride_tiers_tree.see(tid)
        finally:
            self._ride_populating = prev_pop

    def _on_ride_selected(self, _e=None) -> None:
        if not self.session:
            return
        want = self._parse_ref_id(self._ride_sel_var.get())
        if not want or want == self._cur_ride_id:
            return
        if not self._guard_ride_draft(f"切换至坐骑 {want}"):
            self._ride_sel_var.set(self._fmt_ride_ref(self._cur_ride_id))
            return
        self._populate_ride_editor(want)

    def _locate_current_job_ride(self) -> None:
        if not self.session or not self._cur_jid:
            return
        row = self.session.find_job_row(self._cur_jid)
        if row is None:
            return
        rid = str(row.values.get("乗り物", "") or "")
        if not rid or self.session.find_ride_row(rid) is None:
            messagebox.showinfo("提示", "当前兵种未关联默认坐骑。", parent=self)
            return
        if rid != self._cur_ride_id:
            if not self._guard_ride_draft(f"定位至坐骑 {rid}"):
                return
            self._populate_ride_editor(rid)

    def _on_ride_tier_tree_select(self, _e=None) -> None:
        if self._ride_populating or not self.session or not self._cur_ride_id:
            return
        sel = self.ride_tiers_tree.selection()
        if not sel:
            return
        try:
            want_t = int(sel[0].split(":")[1])
        except (IndexError, ValueError):
            return
        if want_t == self._ride_cur_tier:
            return
        if not self._guard_ride_draft(f"切换至坐骑成长阶段 Lv{want_t}"):
            tid = f"T:{self._ride_cur_tier}"
            if self.ride_tiers_tree.exists(tid):
                self._ride_populating = True
                try:
                    self.ride_tiers_tree.selection_set(tid)
                finally:
                    self._ride_populating = False
            return
        self._load_ride_tier_into_entries(self._cur_ride_id, want_t)

    def _on_ride_tier_combo_select(self, _e=None) -> None:
        if self._ride_populating or not self.session or not self._cur_ride_id:
            return
        raw = self._ride_tier_var.get().strip()
        try:
            want_t = int(raw.removeprefix("Lv"))
        except ValueError:
            return
        if want_t == self._ride_cur_tier:
            return
        if not self._guard_ride_draft(f"切换至坐骑成长阶段 Lv{want_t}"):
            self._ride_populating = True
            try:
                self._ride_tier_var.set(f"Lv{self._ride_cur_tier}")
            finally:
                self._ride_populating = False
            return
        self._load_ride_tier_into_entries(self._cur_ride_id, want_t)

    def _apply_ride_edits(self) -> bool:
        if not self.session or not self._cur_ride_id:
            return False
        rid = self._cur_ride_id
        if not self.session.ride_is_editable(rid):
            return False
        updates: dict[str, Any] = {}
        try:
            for fname, _zh, _ft in jc.RIDE_SCALAR_FIELDS:
                raw = self._ride_scalar_vars[fname].get().strip()
                updates[fname] = jc.parse_enum_choice(raw) if fname == "種類" else raw
            suf = "" if self._ride_cur_tier == 1 else f"#{self._ride_cur_tier}"
            for jp, _ in jc.STAT_FIELDS:
                updates[f"{jp}{suf}"] = self._ride_stat_vars[jp].get().strip()
            rt = self.session.ride_table()
            row = self.session.find_ride_row(rid)
            assert rt is not None and row is not None
            fmap = {f.unique_name: f for f in rt.fields}
            has_diff = False
            for k, v in updates.items():
                cv = self.session._coerce_ride_field(fmap[k], v, existing_val=row.values.get(k))
                if jc._norm_val(row.values.get(k)) != jc._norm_val(cv):
                    has_diff = True
        except Exception as exc:
            messagebox.showerror("坐骑参数校验失败", str(exc), parent=self)
            return False

        if not has_diff:
            self._ride_dirty = False
            self._update_dirty_lbl()
            return True
        if not getattr(self, "impact_guard_host", None) and not self._confirm_shared_ride_edit(rid, f"保存坐骑「{self.session.ride_name(rid)}」修改"):
            return False
        try:
            outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.update_ride_fields(rid, updates),
                template=guard_ui.guard.template_key("job_ride", rid))
            if outcome is None:
                return False
            changed = outcome.value
            self._ride_dirty = False
            self._populate_ride_editor(rid, tier=self._ride_cur_tier)
            self._refresh_mount_detail()
            self._notify_changed()
            self._set_status(f"已更新坐骑 {rid}（{len(changed)} 项变化）")
            return True
        except Exception as exc:
            messagebox.showerror("应用坐骑修改失败", str(exc), parent=self)
            return False

    def _quick_ride_all_tiers_delta(self) -> None:
        if not self.session or not self._cur_ride_id or not self.session.ride_is_editable(self._cur_ride_id):
            return
        rid = self._cur_ride_id
        if not self._guard_ride_draft("调整 Lv1~10 战斗属性"):
            return
        val = simpledialog.askinteger(
            "坐骑全阶段属性调整",
            f"将坐骑「{self.session.ride_name(rid)}」的 Lv1~Lv10 全部 9 项战斗属性统一增减多少？（可填负数）",
            parent=self,
        )
        if val is None or val == 0:
            return
        if not getattr(self, "impact_guard_host", None) and not self._confirm_shared_ride_edit(rid, f"Lv1~10 战斗属性 {val:+d}"):
            return
        try:
            outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.apply_ride_all_tiers_delta(rid, val),
                template=guard_ui.guard.template_key("job_ride", rid))
            if outcome is None:
                return False
            changed = outcome.value
            self._populate_ride_editor(rid, tier=self._ride_cur_tier)
            self._refresh_mount_detail()
            self._notify_changed()
            self._set_status(f"已调整坐骑 {rid} Lv1~10 战斗属性 {val:+d}（{len(changed)} 项变化）")
        except Exception as exc:
            messagebox.showerror("调整坐骑属性失败", str(exc), parent=self)

    def _add_ride_skill(self, field: str) -> None:
        if not self.session or not self._cur_ride_id or not self.session.ride_is_editable(self._cur_ride_id):
            return
        rid = self._cur_ride_id
        if not self._guard_ride_draft(f"添加坐骑技能 ({field})"):
            return
        dlg = SkillPickerDialog(self, f"选择坐骑技能 ({field})", self.session.skill_picker_entries(), self.p)
        self.wait_window(dlg)
        if not dlg.result:
            return
        row = self.session.find_ride_row(rid)
        assert row is not None
        cur = list(row.values.get(field, []) or [])
        if dlg.result in cur:
            return
        if not getattr(self, "impact_guard_host", None) and not self._confirm_shared_ride_edit(rid, f"添加骑乘技能 {dlg.result}"):
            return
        cur.append(dlg.result)
        outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.update_ride_fields(rid, {field: cur}),
            template=guard_ui.guard.template_key("job_ride", rid))
        if outcome is None:
            return False
        self._populate_ride_editor(rid, tier=self._ride_cur_tier)
        self._refresh_mount_detail()
        self._notify_changed()

    def _remove_ride_skill(self, field: str) -> None:
        if not self.session or not self._cur_ride_id or not self.session.ride_is_editable(self._cur_ride_id):
            return
        rid = self._cur_ride_id
        tr = self._ride_skill_trees[field]
        sel = tr.selection()
        if not sel:
            messagebox.showinfo("提示", "请先选中要删除的骑乘技能。", parent=self)
            return
        if not self._guard_ride_draft(f"删除坐骑技能 ({field})"):
            return
        idx = int(sel[0].split(":")[1])
        row = self.session.find_ride_row(rid)
        assert row is not None
        cur = list(row.values.get(field, []) or [])
        if not (0 <= idx < len(cur)):
            return
        removed = cur[idx]
        if not getattr(self, "impact_guard_host", None) and not self._confirm_shared_ride_edit(rid, f"删除骑乘技能 {removed}"):
            return
        cur.pop(idx)
        outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.update_ride_fields(rid, {field: cur}),
            template=guard_ui.guard.template_key("job_ride", rid))
        if outcome is None:
            return False
        self._populate_ride_editor(rid, tier=self._ride_cur_tier)
        self._refresh_mount_detail()
        self._notify_changed()

    def _jump_ride_skill(self, field: str) -> None:
        tr = self._ride_skill_trees[field]
        sel = tr.selection()
        if not sel:
            messagebox.showinfo("提示", "请先选中一条骑乘技能。", parent=self)
            return
        if self._on_open_skill is None:
            return
        vals = tr.item(sel[0], "values")
        if vals and vals[0]:
            self._on_open_skill(vals[0])

    def _undo_current_ride(self) -> None:
        if not self.session or not self._cur_ride_id or not self.session.ride_is_editable(self._cur_ride_id):
            return
        rid = self._cur_ride_id
        had_draft = self._ride_dirty
        outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.undo_ride(rid),
            template=guard_ui.guard.template_key("job_ride", rid))
        if outcome is None:
            return False
        undone = outcome.value
        if undone or had_draft:
            self._ride_dirty = False
            self._populate_ride_editor(rid, tier=self._ride_cur_tier)
            self._refresh_mount_detail()
            self._notify_changed()
            self._set_status(f"已撤销坐骑 {rid} 的本次修改")

    def _restore_current_ride_vanilla(self) -> None:
        if not self.session or not self._cur_ride_id or not self.session.ride_is_editable(self._cur_ride_id):
            return
        rid = self._cur_ride_id
        if not messagebox.askyesno("确认恢复坐骑原版", f"将坐骑「{self.session.ride_name(rid)} ({rid})」恢复为原版参数，确认继续？", parent=self):
            return
        had_draft = self._ride_dirty
        outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.restore_ride_vanilla(rid),
            template=guard_ui.guard.template_key("job_ride", rid))
        if outcome is None:
            return False
        restored = outcome.value
        if restored or had_draft:
            self._ride_dirty = False
            self._populate_ride_editor(rid, tier=self._ride_cur_tier)
            self._refresh_mount_detail()
            self._notify_changed()
            self._set_status(f"已将坐骑 {rid} 恢复为原版")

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
            outcome = guard_ui.guarded_edit(self, self._cur_jid, lambda trial: trial.update_job_fields(self._cur_jid, {uname: parsed}))
            if outcome is None:
                return False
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

    def _on_click_global_ref(self) -> None:
        if self._on_open_global_ref is None:
            return
        if not self._cur_jid:
            messagebox.showinfo("提示", "请先选中一个兵种后再查询全局引用。", parent=self)
            return
        self._on_open_global_ref(self._cur_jid)

    def select_ride_by_id(self, rid: str) -> bool:
        if not self.session or not rid or self.session.find_ride_row(rid) is None:
            return False
        if rid == self._cur_ride_id:
            self.tabs.select(self._tab_mount_panel)
            return True
        if not self._guard_ride_draft(f"定位至坐骑 {rid}"):
            return False
        self.tabs.select(self._tab_mount_panel)
        self._populate_ride_editor(rid)
        return True

    def select_support_group(self, group_name: str) -> bool:
        if not self.session or not group_name or group_name not in self.session.support_group_names():
            return False
        if group_name == self._cur_support_group:
            self.tabs.select(self._tab_support_panel)
            return True
        if not self._guard_support_draft(f"定位至支援组 {group_name}"):
            return False
        self.tabs.select(self._tab_support_panel)
        self._populate_support_group(group_name)
        return True

    def _jump_selected_ref(self) -> None:
        sel = self.refs_tree.selection()
        if not sel:
            return
        idx = int(sel[0].split(":")[1])
        if not (0 <= idx < len(self._refs_cache)):
            return
        hit = self._refs_cache[idx]
        tmode = hit.get("target_mode", "")
        if tmode == "job_edit":
            self.select_job_by_id(hit["key"])
        elif tmode == "person_edit":
            if hit["file"] == "Growth.bin" and hit["table"] == "成長リスト" and self._on_jump_ref is not None:
                self._on_jump_ref(mri.RefJumpTarget(
                    mode="person_edit",
                    subview="growth",
                    entity_id=hit["key"],
                    file_rel=hit["file"],
                    table=hit["table"],
                    group=hit["key"],
                    row_key=hit["key"],
                    field=hit.get("field", ""),
                ))
            elif self._on_open_person is not None and hit["key"].startswith("PID_"):
                self._on_open_person(hit["key"])
        elif tmode == "browse" and self._on_jump_ref is not None:
            self._on_jump_ref(mri.RefJumpTarget(
                mode="browse",
                subview="",
                entity_id="",
                file_rel=hit["file"],
                table=hit["table"],
                group="",
                row_key=hit["key"],
                field=hit.get("field", ""),
            ))

    # ------------------------------------------------------------------
    # Save & Export actions
    # ------------------------------------------------------------------
    def _ensure_form_applied(self) -> bool:
        if self._support_dirty and not self._apply_support_group_edits():
            return False
        if self._ride_dirty and not self._apply_ride_edits():
            return False
        return (not self._cur_jid) or bool(self._apply_current_form())

    def _save_to_mod(self) -> None:
        def _after_save(_rep: dict[str, Any]) -> None:
            if self.session is not None:
                self._rendered_rev = self.session._session_rev
                self._rendered_companion_rev = (
                    self.session._person_companion_rev(),
                    self.session._item_skill_companion_rev(),
                )
            self._refresh_job_list(keep_jid=self._cur_jid)
            if self.session is not None and self._cur_jid and self.session.find_job_row(self._cur_jid) is not None:
                st = self.session.job_status(self._cur_jid)
                self.job_title_lbl.configure(text=f"{st.zh_name}  ({self._cur_jid})")
                self.job_sub_lbl.configure(
                    text=f"分类: {st.category} · 来源: {st.origin_status} · 阶位: {jc.RANK_LABELS.get(st.rank, st.rank)} · 移动力: {st.move_total}"
                )
                self._raw_tab_loaded_key = None
                self._refresh_raw_tab_if_active(force=True)
                self._appearance_tab_loaded_key = None
                self._refresh_appearance_tab_if_active(force=True)
                self._growth_tab_loaded_key = None
                self._refresh_growth_learn_if_active(force=True)
                self._update_support_hint()
                if self._cur_support_group:
                    self._refresh_support_users_tree(self._cur_support_group)
                if self._cur_ride_id and not self._ride_dirty:
                    self._populate_ride_editor(self._cur_ride_id, tier=self._ride_cur_tier)
            self._update_dirty_lbl()
            self._notify_changed()

        def _fmt(rep: dict[str, Any]) -> str:
            msg = f"已保存 {len(rep['files'])} 个文件到当前 Mod 目录。"
            if rep["g0_synced"]:
                msg += "\n已同步更新 G0 .plan 与 resources.bin。"
            return msg

        self._run_save_to_mod(
            pre_check=self._ensure_form_applied,
            require_unsaved_msg="当前没有未保存的兵种修改。",
            on_saved=_after_save,
            status_msg_fn=lambda _rep: "兵种修改已保存回当前 Mod 目录",
            warn_exc_types=((g0_plan.G0NativeCompatibilityError, "G0 原生 DLL 兼容性拦截"),),
            format_msg=_fmt,
        )

    def _export_project(self) -> None:
        self._run_export_project(
            pre_check=self._ensure_form_applied,
            dialog_title="选择补丁工程输出目录",
            ok_title="补丁工程导出成功",
            status_prefix="已导出兵种补丁工程",
            format_msg=lambda man, dest: f"已导出补丁工程 '{man['name']}' 到:\n{dest}",
        )

    def _export_romfs(self) -> None:
        def _fmt(counts: dict[str, Any], dest: Path) -> str:
            rm_note = f", 已清理={counts['removed']}" if counts.get("removed") else ""
            return f"已导出 RomFS Mod 到:\n{dest}\nGameData={counts['gamedata']}, Msg={counts['msg']}{rm_note}"

        self._run_export_romfs(
            pre_check=self._ensure_form_applied,
            dialog_title="选择 RomFS Mod 输出目录",
            append_romfs=False,
            ok_title="RomFS Mod 导出成功",
            err_title="导出 RomFS Mod 失败",
            status_prefix="已导出兵种 RomFS Mod",
            format_msg=_fmt,
        )
