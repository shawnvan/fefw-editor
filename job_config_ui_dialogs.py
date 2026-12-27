"""job_config_ui_dialogs.py - Shared dialogs and pure ref/format helpers for the Job editor UI."""
from __future__ import annotations

import json
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Any, Callable

import job_config as jc
import mod_ref_ui as guard_ui
from mod_ui_theme import ScrollablePanel, ScrolledTreeview, SectionCard, style_text_widget
from mod_ui_widgets import ItemPickerDialog, SimpleListPickerDialog, SkillPickerDialog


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
        init_sid = cur_raw or _parse_ref_id(var.get()) or None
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
        init_iid = self._cc_item_iid_raw or _parse_ref_id(self._cc_item_iid_var.get()) or None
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
                else _parse_ref_id(sid_disp)
            )
            old_val = (
                self._sk_old_sid_raw
                if (self._sk_old_sid_raw and old_disp.endswith(f"({self._sk_old_sid_raw})"))
                else _parse_ref_id(old_disp)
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
                else _parse_ref_id(item_disp)
            )
            return op, {"mode": mode, "iid": iid_val}
        if op == "cc_banned":
            mode = "clear" if self._cc_ban_mode_var.get().startswith("清空") else "remove_pid"
            ban_disp = self._cc_ban_pid_var.get()
            pid_val = (
                self._cc_ban_pid_raw
                if (self._cc_ban_pid_raw and ban_disp.endswith(f"({self._cc_ban_pid_raw})"))
                else _parse_ref_id(ban_disp)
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
