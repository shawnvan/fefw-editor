"""item_config_ui.py - Interactive Tkinter Item.bin browser & editor frame."""
from __future__ import annotations

from pathlib import Path
import re
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk
from typing import Any

import gamedata_bin as gb
import item_config as ic
from map_config_ui import ItemPickerDialog

_DERIVED_ITEM_RE = re.compile(r"(＋[０-９0-9]+|_チュートリアル|_SC\d+|_SCXX|_P\d+$)")


class SkillPickerDialog(tk.Toplevel):
    """Searchable modal picker for SID_* skills with Chinese names & effect details."""

    def __init__(
        self,
        parent: tk.Misc,
        title: str,
        skills: list[tuple[str, str, str]],
        palette: dict[str, str],
    ):
        super().__init__(parent)
        self.title(title)
        self.geometry("860x560")
        self.configure(bg=palette["bg"])
        self.transient(parent)
        self.grab_set()
        self.result: str | None = None
        self._skills = skills

        top = ttk.Frame(self, style="Card.TFrame", padding=10)
        top.pack(fill="x")
        ttk.Label(top, text="搜索特技名称 / 效果 / 编号:", style="Card.TLabel").pack(side="left")
        self._q = tk.StringVar()
        self._q.trace_add("write", lambda *_a: self._refresh())
        ent = ttk.Entry(top, textvariable=self._q)
        ent.pack(side="left", fill="x", expand=True, padx=(8, 8))
        ent.focus_set()
        self._count_lbl = ttk.Label(top, text="", style="Muted.TLabel")
        self._count_lbl.pack(side="right")

        wrap = ttk.Frame(self, style="Card.TFrame", padding=(10, 4))
        wrap.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(wrap, columns=("summary", "sid"), show="tree headings", selectmode="browse")
        self.tree.heading("#0", text="特技名称", anchor="w")
        self.tree.heading("summary", text="效果与数值说明", anchor="w")
        self.tree.heading("sid", text="内部编号", anchor="w")
        self.tree.column("#0", width=185)
        self.tree.column("summary", width=415)
        self.tree.column("sid", width=210)
        sb = ttk.Scrollbar(wrap, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.tree.bind("<Double-1>", lambda _e: self._accept())

        btns = ttk.Frame(self, style="Card.TFrame", padding=10)
        btns.pack(fill="x")
        ttk.Button(btns, text="清空", command=self._clear).pack(side="left")
        ttk.Button(btns, text="取消", command=self.destroy).pack(side="right", padx=(6, 0))
        ttk.Button(btns, text="确定", style="Accent.TButton", command=self._accept).pack(side="right")

        self._refresh()

    def _refresh(self) -> None:
        self.tree.delete(*self.tree.get_children())
        q = self._q.get().strip().lower()
        matched = 0
        for sid, zh, summary in self._skills:
            if q and q not in sid.lower() and q not in zh.lower() and q not in summary.lower():
                continue
            matched += 1
            if matched <= 500:
                self.tree.insert("", "end", iid=sid, text=zh, values=(summary, sid))
        suffix = "（仅显示前 500 条）" if matched > 500 else ""
        self._count_lbl.configure(text=f"{matched} 项{suffix}")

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

    def __init__(self, master: tk.Misc, palette: dict[str, str], status_cb):
        super().__init__(master)
        self.p = palette
        self._set_status = status_cb
        self.session: ic.ItemConfigSession | None = None

        self._subview = tk.StringVar(value="items")
        self._cur_item_idx: int | None = None
        self._cur_shop_group: str | None = None
        self._cur_shop_idx: int | None = None
        self._cur_lot_group: str | None = None
        self._cur_lot_idx: int | None = None
        self._cur_val_idx: int | None = None

        self._syncing_flags = False
        self._build_ui()

    def load_session(self, vanilla_root: Path, mod_root: Path | None = None) -> None:
        self.session = ic.ItemConfigSession(vanilla_root, mod_root)
        self._cur_item_idx = None
        self._cur_shop_group = None
        self._cur_shop_idx = None
        self._cur_lot_group = None
        self._cur_lot_idx = None
        self._cur_val_idx = None

        src_label = str(self.session.mod_item_path or self.session.van_item_path)
        g0_tag = " [g0-data 增量校验模式]" if self.session.is_g0_mod() else ""
        n_rows = len(self.session.items_table().rows)
        self.source_lbl.configure(text=f"数据源: {src_label}{g0_tag} · 共 {n_rows} 条道具")

        self._refresh_item_list()
        self._refresh_shop_groups()
        self._refresh_lottery_groups()
        self._refresh_value_and_category()
        self._update_dirty_lbl()
        self._set_status(f"Item.bin 编辑器就绪：共 {n_rows} 条道具")

    def has_unsaved_changes(self) -> bool:
        return bool(self.session and self.session.has_unsaved_changes())

    # ------------------------------------------------------------------ UI Build
    def _build_ui(self) -> None:
        top = ttk.Frame(self, style="Card.TFrame", padding=(10, 6))
        top.pack(fill="x")

        sub_bar = ttk.Frame(top, style="Card.TFrame")
        sub_bar.pack(side="left")
        for val, lbl in (
            ("items", "道具主表"),
            ("shops", "商店货架"),
            ("lottery", "抽奖掉落池"),
            ("meta", "因果价值与分类标签"),
        ):
            ttk.Radiobutton(
                sub_bar, text=lbl, value=val, variable=self._subview,
                command=self._on_subview_change,
            ).pack(side="left", padx=(0, 12))

        self.source_lbl = ttk.Label(top, text="未加载 Item.bin", style="Muted.TLabel")
        self.source_lbl.pack(side="right")

        self._stack = ttk.Frame(self)
        self._stack.pack(fill="both", expand=True, pady=(4, 0))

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
        exp = ttk.Frame(self, style="Card.TFrame", padding=(10, 8))
        exp.pack(fill="x", pady=(4, 0))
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
        left = ttk.Frame(self._items_pane, style="Card.TFrame", padding=8)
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
        f2.pack(fill="x", pady=(6, 6))
        self._hide_derived = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            f2, text="隐藏锻造(+1~+9)/教程/关卡衍生", variable=self._hide_derived,
            command=self._refresh_item_list,
        ).pack(side="left")
        self._item_count_lbl = ttk.Label(f2, text="", style="Muted.TLabel")
        self._item_count_lbl.pack(side="right")

        twrap = ttk.Frame(left, style="Card.TFrame")
        twrap.pack(fill="both", expand=True)
        self.item_tree = ttk.Treeview(
            twrap, columns=("kind", "stats", "status", "iid"), show="tree headings", selectmode="browse"
        )
        self.item_tree.heading("#0", text="道具名称", anchor="w")
        self.item_tree.heading("kind", text="类型", anchor="w")
        self.item_tree.heading("stats", text="威/耐/价", anchor="w")
        self.item_tree.heading("status", text="来源", anchor="w")
        self.item_tree.heading("iid", text="内部编号", anchor="w")
        self.item_tree.column("#0", width=175)
        self.item_tree.column("kind", width=78, stretch=False)
        self.item_tree.column("stats", width=105, stretch=False)
        self.item_tree.column("status", width=68, stretch=False)
        self.item_tree.column("iid", width=200)
        self.item_tree.tag_configure("mod_added", foreground=self.p["added"])
        self.item_tree.tag_configure("mod_modified", foreground=self.p["modified"])
        self.item_tree.tag_configure("edited", foreground="#68b5ff")
        sb = ttk.Scrollbar(twrap, orient="vertical", command=self.item_tree.yview)
        self.item_tree.configure(yscrollcommand=sb.set)
        self.item_tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.item_tree.bind("<<TreeviewSelect>>", self._on_item_select)

        # Right: editor
        right = ttk.Frame(self._items_pane, style="Card.TFrame", padding=8)
        self._items_pane.add(right, weight=5)

        hdr = ttk.Frame(right, style="Card.TFrame")
        hdr.pack(fill="x", pady=(0, 6))
        self.i_title = ttk.Label(hdr, text="请在左侧选择一条道具记录", style="Title.TLabel")
        self.i_title.pack(side="left")

        act = ttk.Frame(right, style="Card.TFrame")
        act.pack(fill="x", pady=(0, 8))
        ttk.Button(act, text="应用当前道具修改", style="Accent.TButton", command=self._apply_item_edit).pack(side="left")
        ttk.Button(act, text="复制为新道具…", command=self._clone_item).pack(side="left", padx=(8, 0))
        ttk.Button(act, text="撤销本次修改", command=lambda: self._revert_item(False)).pack(side="left", padx=(8, 0))
        ttk.Button(act, text="恢复原版数值", command=lambda: self._revert_item(True)).pack(side="left", padx=(8, 0))
        ttk.Button(act, text="删除新增道具", command=self._delete_item).pack(side="right")

        self.i_nb = ttk.Notebook(right)
        self.i_nb.pack(fill="both", expand=True)

        self.i_vars: dict[str, tk.StringVar] = {}
        self.i_flag_vars: dict[int, tk.BooleanVar] = {}
        self._cur_legion_lid: str | None = None
        self._legion_vars: dict[str, tk.StringVar] = {}
        self._cur_art_sid: str | None = None
        self._art_vars: dict[str, tk.StringVar] = {}
        self._build_item_basic_tab()
        self._build_item_combat_tab()
        self._build_item_skills_forge_tab()
        self._build_item_linked_tab()
        self._build_item_raw_tab()

    def _var(self, name: str, default: str = "") -> tk.StringVar:
        if name not in self.i_vars:
            self.i_vars[name] = tk.StringVar(value=default)
        return self.i_vars[name]

    def _build_item_basic_tab(self) -> None:
        tab = ttk.Frame(self.i_nb, style="Card.TFrame", padding=10)
        self.i_nb.add(tab, text="基础与文本")

        # Text & MSBT section
        txt_box = ttk.Frame(tab, style="Card.TFrame")
        txt_box.pack(fill="x", pady=(0, 8))
        ttk.Label(txt_box, text="名称文本键:", style="Muted.TLabel", width=15).grid(row=0, column=0, sticky="w", pady=3)
        ttk.Entry(txt_box, textvariable=self._var("名前"), width=28).grid(row=0, column=1, sticky="w", padx=(4, 12), pady=3)
        ttk.Label(txt_box, text="中文名称 (文本):", style="Muted.TLabel").grid(row=0, column=2, sticky="w", pady=3)
        self._name_zh_var = tk.StringVar()
        ttk.Entry(txt_box, textvariable=self._name_zh_var, width=26).grid(row=0, column=3, sticky="we", padx=(4, 0), pady=3)

        ttk.Label(txt_box, text="说明文本键:", style="Muted.TLabel", width=15).grid(row=1, column=0, sticky="w", pady=3)
        ttk.Entry(txt_box, textvariable=self._var("ヘルプ"), width=28).grid(row=1, column=1, sticky="w", padx=(4, 12), pady=3)
        ttk.Label(txt_box, text="名称参数:", style="Muted.TLabel").grid(row=1, column=2, sticky="w", pady=3)
        ttk.Entry(txt_box, textvariable=self._var("引数"), width=26).grid(row=1, column=3, sticky="we", padx=(4, 0), pady=3)

        ttk.Label(txt_box, text="说明参数 (逗号):", style="Muted.TLabel", width=15).grid(row=2, column=0, sticky="w", pady=3)
        ttk.Entry(txt_box, textvariable=self._var("引数0")).grid(row=2, column=1, columnspan=3, sticky="we", padx=(4, 0), pady=3)
        txt_box.columnconfigure(3, weight=1)

        ttk.Label(tab, text="中文说明文本 (支持 {0} 占位符):", style="Muted.TLabel").pack(anchor="w", pady=(2, 2))
        self._help_zh_text = tk.Text(
            tab, height=3, wrap="word", bg=self.p["card"], fg=self.p["text"],
            insertbackground=self.p["text"], font=("PingFang SC", 11), relief="flat",
        )
        self._help_zh_text.pack(fill="x")
        self._help_preview_lbl = ttk.Label(tab, text="", style="Muted.TLabel", wraplength=660, justify="left")
        self._help_preview_lbl.pack(anchor="w", pady=(3, 8))

        ttk.Separator(tab, orient="horizontal").pack(fill="x", pady=6)

        # Classification & Economy
        grid = ttk.Frame(tab, style="Card.TFrame")
        grid.pack(fill="x")

        kind_vals = [_format_code_combo(k, ic.ITEM_KIND_LABELS) for k in sorted(ic.ITEM_KIND_LABELS)]
        use_vals = [_format_code_combo(k, ic.ITEM_USE_LABELS) for k in sorted(ic.ITEM_USE_LABELS)]

        ttk.Label(grid, text="主分类:", style="Muted.TLabel").grid(row=0, column=0, sticky="w", pady=4)
        ttk.Combobox(grid, textvariable=self._var("種類"), values=kind_vals, width=20).grid(
            row=0, column=1, sticky="w", padx=(4, 14), pady=4
        )
        ttk.Label(grid, text="用途:", style="Muted.TLabel").grid(row=0, column=2, sticky="w", pady=4)
        ttk.Combobox(grid, textvariable=self._var("用途"), values=use_vals, width=22).grid(
            row=0, column=3, sticky="w", padx=(4, 14), pady=4
        )
        ttk.Label(grid, text="作用对象:", style="Muted.TLabel").grid(row=0, column=4, sticky="w", pady=4)
        ttk.Entry(grid, textvariable=self._var("対象"), width=7).grid(row=0, column=5, sticky="w", padx=4, pady=4)

        econ_specs = [
            ("买价 (金币):", "値段", 1, 0),
            ("卖价 (金币):", "売値", 1, 2),
            ("因果价值等级:", "価値", 1, 4),
            ("基础经验:", "基礎経験", 2, 0),
            ("固定经验:", "固定経験", 2, 2),
            ("支援点数:", "支援スコア", 2, 4),
            ("污染值:", "汚染値", 3, 0),
            ("品阶等级:", "グレード", 3, 2),
            ("图标分组编号:", "カテゴリ", 3, 4),
            ("稀有度:", "レア度", 4, 0),
            ("素材类型:", "素材", 4, 2),
            ("风味值:", "味", 4, 4),
        ]
        for lbl, key, r, c in econ_specs:
            ttk.Label(grid, text=lbl, style="Muted.TLabel").grid(row=r, column=c, sticky="w", pady=4)
            ttk.Entry(grid, textvariable=self._var(key), width=10).grid(
                row=r, column=c + 1, sticky="w", padx=(4, 14), pady=4
            )

        cls_row = ttk.Frame(tab, style="Card.TFrame")
        cls_row.pack(fill="x", pady=(8, 0))
        ttk.Label(cls_row, text="分类标签 (内部键逗号分隔):", style="Muted.TLabel").pack(side="left")
        ttk.Entry(cls_row, textvariable=self._var("分類")).pack(side="left", fill="x", expand=True, padx=(6, 0))

    def _build_item_combat_tab(self) -> None:
        tab = ttk.Frame(self.i_nb, style="Card.TFrame", padding=10)
        self.i_nb.add(tab, text="战斗数值与熟练度")

        self._combat_hint_lbl = ttk.Label(tab, text="", style="Muted.TLabel", wraplength=660, justify="left")
        self._combat_hint_lbl.pack(anchor="w", pady=(0, 4))

        ttk.Label(tab, text="核心战斗数值", style="Card.TLabel").pack(anchor="w", pady=(0, 4))
        core_g = ttk.Frame(tab, style="Card.TFrame")
        core_g.pack(fill="x", pady=(0, 10))
        for idx, (fname, lbl, _ft) in enumerate(ic.CORE_WEAPON_FIELDS):
            r, c = divmod(idx, 3)
            ttk.Label(core_g, text=f"{lbl}:", style="Muted.TLabel", width=11).grid(row=r, column=c * 2, sticky="w", pady=3)
            ttk.Entry(core_g, textvariable=self._var(fname), width=10).grid(
                row=r, column=c * 2 + 1, sticky="w", padx=(2, 16), pady=3
            )

        ttk.Separator(tab, orient="horizontal").pack(fill="x", pady=6)
        ttk.Label(tab, text="装备 / 持有能力补正 (s16)", style="Card.TLabel").pack(anchor="w", pady=(0, 4))
        bon_g = ttk.Frame(tab, style="Card.TFrame")
        bon_g.pack(fill="x", pady=(0, 10))
        for idx, (fname, lbl) in enumerate(ic.EQUIP_BONUS_FIELDS):
            r, c = divmod(idx, 4)
            ttk.Label(bon_g, text=f"{lbl}:", style="Muted.TLabel", width=9).grid(row=r, column=c * 2, sticky="w", pady=3)
            ttk.Entry(bon_g, textvariable=self._var(fname), width=8).grid(
                row=r, column=c * 2 + 1, sticky="w", padx=(2, 12), pady=3
            )

        ttk.Separator(tab, orient="horizontal").pack(fill="x", pady=6)
        ttk.Label(tab, text="所需武器 / 魔法熟练度 (u8)", style="Card.TLabel").pack(anchor="w", pady=(0, 4))
        prof_g = ttk.Frame(tab, style="Card.TFrame")
        prof_g.pack(fill="x")
        for idx, (fname, lbl) in enumerate(ic.PROF_FIELDS):
            r, c = divmod(idx, 4)
            ttk.Label(prof_g, text=f"{lbl}:", style="Muted.TLabel", width=9).grid(row=r, column=c * 2, sticky="w", pady=3)
            ttk.Entry(prof_g, textvariable=self._var(fname), width=8).grid(
                row=r, column=c * 2 + 1, sticky="w", padx=(2, 12), pady=3
            )

    def _build_item_skills_forge_tab(self) -> None:
        tab = ttk.Frame(self.i_nb, style="Card.TFrame", padding=8)
        self.i_nb.add(tab, text="特技 / 锻造 / 标记")

        canvas = tk.Canvas(tab, bg=self.p["surface"], highlightthickness=0)
        sb = ttk.Scrollbar(tab, orient="vertical", command=canvas.yview)
        inner = ttk.Frame(canvas, style="Card.TFrame", padding=4)
        inner.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
        win_id = canvas.create_window((0, 0), window=inner, anchor="nw")
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(win_id, width=e.width))
        canvas.configure(yscrollcommand=sb.set)
        canvas.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        ttk.Label(inner, text="关联特技与战技", style="Card.TLabel").pack(anchor="w", pady=(0, 4))
        self._skill_previews: dict[str, ttk.Label] = {}

        # Single skill: 使用スキル
        row_u = ttk.Frame(inner, style="Card.TFrame")
        row_u.pack(fill="x", pady=2)
        ttk.Label(row_u, text="使用战技:", style="Muted.TLabel", width=18).pack(side="left")
        ttk.Entry(row_u, textvariable=self._var("使用スキル"), width=28).pack(side="left", padx=(4, 6))
        ttk.Button(row_u, text="选特技…", command=lambda: self._pick_skill("使用スキル", multi=False)).pack(side="left")
        ulbl = ttk.Label(inner, text="", style="Muted.TLabel", wraplength=640, justify="left")
        ulbl.pack(anchor="w", padx=(140, 0), pady=(0, 3))
        self._skill_previews["使用スキル"] = ulbl

        for fname, lbl in ic.SKILL_ARRAY_FIELDS:
            rf = ttk.Frame(inner, style="Card.TFrame")
            rf.pack(fill="x", pady=2)
            ttk.Label(rf, text=f"{lbl}:", style="Muted.TLabel", width=18).pack(side="left")
            ttk.Entry(rf, textvariable=self._var(fname)).pack(side="left", fill="x", expand=True, padx=(4, 6))
            ttk.Button(rf, text="+ 选特技…", command=lambda f=fname: self._pick_skill(f, multi=True)).pack(side="left")
            plbl = ttk.Label(inner, text="", style="Muted.TLabel", wraplength=640, justify="left")
            plbl.pack(anchor="w", padx=(140, 0), pady=(0, 3))
            self._skill_previews[fname] = plbl

        ttk.Separator(inner, orient="horizontal").pack(fill="x", pady=8)
        ttk.Label(inner, text="修理、炼成锻造与转换", style="Card.TLabel").pack(anchor="w", pady=(0, 4))

        fg = ttk.Frame(inner, style="Card.TFrame")
        fg.pack(fill="x")
        self._item_ref_labels: dict[str, ttk.Label] = {}

        def _add_item_ref_row(r: int, label: str, field: str, extra_fields: list[tuple[str, str]]) -> None:
            ttk.Label(fg, text=label, style="Muted.TLabel", width=13).grid(row=r, column=0, sticky="w", pady=3)
            ttk.Entry(fg, textvariable=self._var(field), width=24).grid(row=r, column=1, sticky="w", padx=4, pady=3)
            ttk.Button(fg, text="选…", width=4, command=lambda f=field: self._pick_ref_item(f)).grid(
                row=r, column=2, sticky="w", padx=(0, 6), pady=3
            )
            ilbl = ttk.Label(fg, text="", style="Muted.TLabel", width=16)
            ilbl.grid(row=r, column=3, sticky="w", padx=(0, 8), pady=3)
            self._item_ref_labels[field] = ilbl
            col = 4
            for elbl, ef in extra_fields:
                ttk.Label(fg, text=elbl, style="Muted.TLabel").grid(row=r, column=col, sticky="w", pady=3)
                ttk.Entry(fg, textvariable=self._var(ef), width=9).grid(
                    row=r, column=col + 1, sticky="w", padx=(4, 10), pady=3
                )
                col += 2

        _add_item_ref_row(0, "修理素材:", "修理素材", [("数量:", "素材数"), ("费用:", "費用")])
        _add_item_ref_row(1, "锻造目标:", "錬成先", [("条件:", "条件")])
        _add_item_ref_row(2, "锻造素材:", "錬成素材", [("数量:", "素材数#2"), ("费用:", "費用#2")])
        _add_item_ref_row(3, "转换目标:", "変換先", [("转换数:", "変換数")])

        lg = ttk.Frame(inner, style="Card.TFrame")
        lg.pack(fill="x", pady=(4, 0))
        ttk.Label(lg, text="抽奖池分组:", style="Muted.TLabel", width=13).pack(side="left")
        ttk.Entry(lg, textvariable=self._var("抽選グループ"), width=28).pack(side="left", padx=4)

        ttk.Separator(inner, orient="horizontal").pack(fill="x", pady=8)
        fhead = ttk.Frame(inner, style="Card.TFrame")
        fhead.pack(fill="x")
        ttk.Label(fhead, text="标志位掩码 (32位):", style="Card.TLabel").pack(side="left")
        flag_var = self._var("フラグ", "0x00000000")
        flag_ent = ttk.Entry(fhead, textvariable=flag_var, width=14)
        flag_ent.pack(side="left", padx=(8, 0))
        flag_ent.bind("<FocusOut>", lambda _e: self._sync_flag_checks_from_entry())

        fgrid = ttk.Frame(inner, style="Card.TFrame")
        fgrid.pack(fill="x", pady=(4, 8))
        for idx, (bit, blbl) in enumerate(ic.FLAG_BITS):
            bv = tk.BooleanVar(value=False)
            self.i_flag_vars[bit] = bv
            r, c = divmod(idx, 3)
            ttk.Checkbutton(
                fgrid, text=blbl, variable=bv, command=self._sync_flag_entry_from_checks
            ).grid(row=r, column=c, sticky="w", padx=(0, 12), pady=2)

        ttk.Separator(inner, orient="horizontal").pack(fill="x", pady=6)
        ttk.Label(inner, text="特效与图标资源", style="Card.TLabel").pack(anchor="w", pady=(0, 4))
        ef_g = ttk.Frame(inner, style="Card.TFrame")
        ef_g.pack(fill="x")
        for idx, (fname, lbl) in enumerate(ic.EFFECT_FIELDS):
            r, c = divmod(idx, 2)
            ttk.Label(ef_g, text=f"{lbl}:", style="Muted.TLabel", width=14).grid(row=r, column=c * 2, sticky="w", pady=2)
            ttk.Entry(ef_g, textvariable=self._var(fname), width=28).grid(
                row=r, column=c * 2 + 1, sticky="we", padx=(4, 12), pady=2
            )

    def _build_item_linked_tab(self) -> None:
        tab = ttk.Frame(self.i_nb, style="Card.TFrame", padding=8)
        self.i_nb.add(tab, text="关联与共鸣 (军团/战技/纹章)")

        self._linked_banner = ttk.Label(
            tab,
            text="展示并直接编辑跨文件关联数据：军团契约(Legion.bin)、专属战技与纹章共鸣条件(Skill.bin)、抽奖池与招募角色。",
            style="Muted.TLabel", wraplength=680, justify="left",
        )
        self._linked_banner.pack(anchor="w", pady=(0, 6))

        # Embedded Skill.bin & Crest-Gate editor (packed when weapon has 使用スキル / 纹章门控 / 反噬)
        self._crest_edit_box = ttk.Frame(tab, style="Card.TFrame", padding=(6, 6))
        self._crest_hdr_lbl = ttk.Label(self._crest_edit_box, text="专属战技与纹章共鸣设置 (Skill.bin)", style="Title.TLabel")
        self._crest_hdr_lbl.pack(anchor="w", pady=(0, 4))

        self._crest_summary_lbl = ttk.Label(self._crest_edit_box, text="", style="Muted.TLabel", wraplength=660, justify="left")
        self._crest_summary_lbl.pack(anchor="w", pady=(0, 6))

        for k in ("物攻", "魔攻", "命中", "必殺", "耐久消費", "内射程", "外射程", "引数１", "必要スキル"):
            self._art_vars[k] = tk.StringVar()

        ag1 = ttk.Frame(self._crest_edit_box, style="Card.TFrame")
        ag1.pack(fill="x", pady=(0, 4))
        for idx, (lbl, key) in enumerate([
            ("物攻:", "物攻"), ("魔攻:", "魔攻"), ("命中:", "命中"),
            ("必杀:", "必殺"), ("耐久消耗:", "耐久消費"), ("内射程:", "内射程"), ("外射程:", "外射程"),
        ]):
            r, c = divmod(idx, 4)
            ttk.Label(ag1, text=lbl, style="Muted.TLabel").grid(row=r, column=c * 2, sticky="w", pady=2)
            ttk.Entry(ag1, textvariable=self._art_vars[key], width=7).grid(
                row=r, column=c * 2 + 1, sticky="w", padx=(3, 12), pady=2
            )

        ag2 = ttk.Frame(self._crest_edit_box, style="Card.TFrame")
        ag2.pack(fill="x", pady=(0, 6))
        crest_opts = ["0 - 无纹章限制"] + [f"{cid} - {nm}" for cid, (_sid, nm) in sorted(ic.CREST_CONDITION_MAP.items())]
        ttk.Label(ag2, text="战技纹章条件:", style="Muted.TLabel", width=13).grid(row=0, column=0, sticky="w", pady=2)
        ttk.Combobox(ag2, textvariable=self._art_vars["引数１"], values=crest_opts, width=28).grid(
            row=0, column=1, sticky="w", padx=4, pady=2
        )
        ttk.Label(ag2, text="武器门控 (必要スキル):", style="Muted.TLabel").grid(row=0, column=2, sticky="w", padx=(10, 4), pady=2)
        ttk.Entry(ag2, textvariable=self._art_vars["必要スキル"], width=26).grid(row=0, column=3, sticky="we", pady=2)
        ag2.columnconfigure(3, weight=1)

        ag_btns = ttk.Frame(self._crest_edit_box, style="Card.TFrame")
        ag_btns.pack(fill="x", pady=(2, 4))
        ttk.Button(
            ag_btns, text="应用战技与纹章修改 (Skill.bin)", style="Accent.TButton",
            command=self._apply_art_edit,
        ).pack(side="left")
        ttk.Button(
            ag_btns, text="解除战技纹章限制", command=self._unlock_art_crest,
        ).pack(side="left", padx=(8, 0))
        self._btn_toggle_creator = ttk.Button(
            ag_btns, text="切换天帝剑无纹章1~2射程", command=self._toggle_creator_range,
        )
        self._btn_toggle_creator.pack(side="left", padx=(8, 0))
        self._btn_toggle_recoil = ttk.Button(
            ag_btns, text="移除/恢复无纹章反噬(-10HP)", command=self._toggle_recoil,
        )
        self._btn_toggle_recoil.pack(side="left", padx=(8, 0))

        # Embedded Legion.bin editor (packed only when IID_G0_Legion_* is selected)
        self._legion_edit_box = ttk.Frame(tab, style="Card.TFrame", padding=(6, 6))
        self._legion_hdr_lbl = ttk.Label(self._legion_edit_box, text="关联军团编辑 (Legion.bin)", style="Title.TLabel")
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
            ttk.Label(lg1, text=lbl, style="Muted.TLabel").grid(row=r, column=c, sticky="w", pady=2)
            ttk.Entry(lg1, textvariable=self._legion_vars[key], width=8).grid(
                row=r, column=c + 1, sticky="w", padx=(3, 10), pady=2
            )

        lg2 = ttk.Frame(self._legion_edit_box, style="Card.TFrame")
        lg2.pack(fill="x", pady=(0, 6))
        ttk.Label(lg2, text="计略:", style="Muted.TLabel", width=13).grid(row=0, column=0, sticky="w", pady=2)
        ttk.Entry(lg2, textvariable=self._legion_vars["計略"], width=34).grid(row=0, column=1, sticky="we", padx=4, pady=2)
        ttk.Button(lg2, text="选特技…", command=self._pick_legion_gambit).grid(row=0, column=2, padx=4, pady=2)
        ttk.Label(lg2, text="配备武器:", style="Muted.TLabel", width=13).grid(row=1, column=0, sticky="w", pady=2)
        ttk.Entry(lg2, textvariable=self._legion_vars["装備"]).grid(row=1, column=1, columnspan=2, sticky="we", padx=4, pady=2)
        ttk.Label(lg2, text="追加特技:", style="Muted.TLabel", width=13).grid(row=2, column=0, sticky="w", pady=2)
        ttk.Entry(lg2, textvariable=self._legion_vars["追加スキル"]).grid(row=2, column=1, columnspan=2, sticky="we", padx=4, pady=2)
        lg2.columnconfigure(1, weight=1)

        lg3 = ttk.Frame(self._legion_edit_box, style="Card.TFrame")
        lg3.pack(fill="x", pady=(0, 6))
        stat_keys = [
            ("HP", "HP"), ("力", "力量"), ("魔力", "魔力"), ("技", "技巧"),
            ("速さ", "速度"), ("幸運", "幸运"), ("守備", "物防"), ("魔防", "魔防"),
            ("魅力", "魅力"), ("視界", "视界"), ("移動", "移动"),
        ]
        for idx, (sk, slbl) in enumerate(stat_keys):
            r, c = divmod(idx, 6)
            ttk.Label(lg3, text=f"{slbl}:", style="Muted.TLabel").grid(row=r, column=c * 2, sticky="w", pady=2)
            ttk.Entry(lg3, textvariable=self._legion_vars[sk], width=6).grid(
                row=r, column=c * 2 + 1, sticky="w", padx=(2, 8), pady=2
            )

        ttk.Button(
            self._legion_edit_box, text="应用关联军团修改 (Legion.bin)", style="Accent.TButton",
            command=self._apply_legion_edit,
        ).pack(anchor="w", pady=(2, 6))

        self.linked_text = tk.Text(
            tab, wrap="word", bg=self.p["card"], fg=self.p["text"],
            font=("PingFang SC", 11), relief="flat",
        )
        sb = ttk.Scrollbar(tab, orient="vertical", command=self.linked_text.yview)
        self.linked_text.configure(yscrollcommand=sb.set)
        self.linked_text.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

    def _build_item_raw_tab(self) -> None:
        tab = ttk.Frame(self.i_nb, style="Card.TFrame", padding=8)
        self.i_nb.add(tab, text="全部字段 & 关联引用")

        pw = ttk.PanedWindow(tab, orient="vertical")
        pw.pack(fill="both", expand=True)

        ref_f = ttk.Frame(pw, style="Card.TFrame")
        pw.add(ref_f, weight=1)
        ttk.Label(ref_f, text="跨表关联引用（商店 / 抽奖池 / 炼成 / 修理 / 转换）", style="Muted.TLabel").pack(anchor="w")
        self.ref_text = tk.Text(
            ref_f, height=5, wrap="word", bg=self.p["card"], fg=self.p["text"],
            font=("PingFang SC", 10), relief="flat",
        )
        self.ref_text.pack(fill="both", expand=True, pady=(2, 0))

        fld_f = ttk.Frame(pw, style="Card.TFrame")
        pw.add(fld_f, weight=3)
        self.raw_field_tree = ttk.Treeview(
            fld_f, columns=("ftype", "vanilla", "current"), show="tree headings", selectmode="browse"
        )
        self.raw_field_tree.heading("#0", text="字段名", anchor="w")
        self.raw_field_tree.heading("ftype", text="类型", anchor="w")
        self.raw_field_tree.heading("vanilla", text="原版值", anchor="w")
        self.raw_field_tree.heading("current", text="当前值", anchor="w")
        self.raw_field_tree.column("#0", width=155)
        self.raw_field_tree.column("ftype", width=70, stretch=False)
        self.raw_field_tree.column("vanilla", width=200)
        self.raw_field_tree.column("current", width=230)
        self.raw_field_tree.tag_configure("changed", foreground=self.p["modified"])
        sb = ttk.Scrollbar(fld_f, orient="vertical", command=self.raw_field_tree.yview)
        self.raw_field_tree.configure(yscrollcommand=sb.set)
        self.raw_field_tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

    # ------------------------------------------------------------------ Shops Pane
    def _build_shops_pane(self) -> None:
        left = ttk.Frame(self._shops_pane, style="Card.TFrame", padding=8)
        self._shops_pane.add(left, weight=2)
        ttk.Label(left, text="商店列表", style="Card.TLabel").pack(anchor="w")
        self._shop_q = tk.StringVar()
        self._shop_q.trace_add("write", lambda *_a: self._refresh_shop_groups())
        ttk.Entry(left, textvariable=self._shop_q).pack(fill="x", pady=(6, 6))

        sw = ttk.Frame(left, style="Card.TFrame")
        sw.pack(fill="both", expand=True)
        self.shop_grp_tree = ttk.Treeview(sw, columns=("cnt",), show="tree headings", selectmode="browse")
        self.shop_grp_tree.heading("#0", text="商店名称", anchor="w")
        self.shop_grp_tree.heading("cnt", text="条目", anchor="w")
        self.shop_grp_tree.column("#0", width=200)
        self.shop_grp_tree.column("cnt", width=55, stretch=False)
        ssb = ttk.Scrollbar(sw, orient="vertical", command=self.shop_grp_tree.yview)
        self.shop_grp_tree.configure(yscrollcommand=ssb.set)
        self.shop_grp_tree.pack(side="left", fill="both", expand=True)
        ssb.pack(side="right", fill="y")
        self.shop_grp_tree.bind("<<TreeviewSelect>>", self._on_shop_group_select)

        mid = ttk.Frame(self._shops_pane, style="Card.TFrame", padding=8)
        self._shops_pane.add(mid, weight=3)
        mtop = ttk.Frame(mid, style="Card.TFrame")
        mtop.pack(fill="x", pady=(0, 6))
        self.shop_grp_lbl = ttk.Label(mtop, text="选择左侧商店", style="Card.TLabel")
        self.shop_grp_lbl.pack(side="left")
        ttk.Button(mtop, text="删除选中", command=self._remove_shop_item).pack(side="right")
        ttk.Button(mtop, text="添加商品…", style="Accent.TButton", command=self._add_shop_item).pack(side="right", padx=(0, 6))

        siw = ttk.Frame(mid, style="Card.TFrame")
        siw.pack(fill="both", expand=True)
        self.shop_item_tree = ttk.Treeview(
            siw, columns=("price", "stock", "iid"), show="tree headings", selectmode="browse"
        )
        self.shop_item_tree.heading("#0", text="道具名称", anchor="w")
        self.shop_item_tree.heading("price", text="价格", anchor="w")
        self.shop_item_tree.heading("stock", text="库存", anchor="w")
        self.shop_item_tree.heading("iid", text="内部编号", anchor="w")
        self.shop_item_tree.column("#0", width=165)
        self.shop_item_tree.column("price", width=65, stretch=False)
        self.shop_item_tree.column("stock", width=55, stretch=False)
        self.shop_item_tree.column("iid", width=190)
        sisb = ttk.Scrollbar(siw, orient="vertical", command=self.shop_item_tree.yview)
        self.shop_item_tree.configure(yscrollcommand=sisb.set)
        self.shop_item_tree.pack(side="left", fill="both", expand=True)
        sisb.pack(side="right", fill="y")
        self.shop_item_tree.bind("<<TreeviewSelect>>", self._on_shop_item_select)

        right = ttk.Frame(self._shops_pane, style="Card.TFrame", padding=10)
        self._shops_pane.add(right, weight=3)
        self.s_title = ttk.Label(right, text="选中一条商品记录以编辑", style="Title.TLabel")
        self.s_title.pack(anchor="w", pady=(0, 10))
        self.s_vars = {
            k: tk.StringVar()
            for k in ("名前", "アイテム", "販売条件", "交換対象", "交換個数", "値段", "割引率", "在庫数", "章補給")
        }
        sg = ttk.Frame(right, style="Card.TFrame")
        sg.pack(fill="x")
        ttk.Label(sg, text="商品道具:", style="Muted.TLabel").grid(row=0, column=0, sticky="w", pady=4)
        ttk.Entry(sg, textvariable=self.s_vars["アイテム"], width=28).grid(row=0, column=1, sticky="w", padx=4, pady=4)
        ttk.Button(sg, text="选道具…", command=self._pick_shop_item).grid(row=0, column=2, sticky="w", padx=4, pady=4)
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
            ttk.Label(sg, text=lbl, style="Muted.TLabel").grid(row=r, column=0, sticky="w", pady=4)
            ttk.Entry(sg, textvariable=self.s_vars[k], width=32).grid(
                row=r, column=1, columnspan=2, sticky="we", padx=4, pady=4
            )
        sg.columnconfigure(1, weight=1)
        ttk.Button(right, text="应用商店商品修改", style="Accent.TButton", command=self._apply_shop_edit).pack(
            anchor="w", pady=(12, 0)
        )

    # ------------------------------------------------------------------ Lottery Pane
    def _build_lottery_pane(self) -> None:
        left = ttk.Frame(self._lottery_pane, style="Card.TFrame", padding=8)
        self._lottery_pane.add(left, weight=2)
        ttk.Label(left, text="抽奖池列表", style="Card.TLabel").pack(anchor="w")
        self._lot_q = tk.StringVar()
        self._lot_q.trace_add("write", lambda *_a: self._refresh_lottery_groups())
        ttk.Entry(left, textvariable=self._lot_q).pack(fill="x", pady=(6, 6))

        lw = ttk.Frame(left, style="Card.TFrame")
        lw.pack(fill="both", expand=True)
        self.lot_grp_tree = ttk.Treeview(lw, columns=("cnt",), show="tree headings", selectmode="browse")
        self.lot_grp_tree.heading("#0", text="抽奖池名称", anchor="w")
        self.lot_grp_tree.heading("cnt", text="条目", anchor="w")
        self.lot_grp_tree.column("#0", width=200)
        self.lot_grp_tree.column("cnt", width=55, stretch=False)
        lsb = ttk.Scrollbar(lw, orient="vertical", command=self.lot_grp_tree.yview)
        self.lot_grp_tree.configure(yscrollcommand=lsb.set)
        self.lot_grp_tree.pack(side="left", fill="both", expand=True)
        lsb.pack(side="right", fill="y")
        self.lot_grp_tree.bind("<<TreeviewSelect>>", self._on_lottery_group_select)

        mid = ttk.Frame(self._lottery_pane, style="Card.TFrame", padding=8)
        self._lottery_pane.add(mid, weight=3)
        mtop = ttk.Frame(mid, style="Card.TFrame")
        mtop.pack(fill="x", pady=(0, 6))
        self.lot_grp_lbl = ttk.Label(mtop, text="选择左侧抽奖池", style="Card.TLabel")
        self.lot_grp_lbl.pack(side="left")
        ttk.Button(mtop, text="删除选中", command=self._remove_lottery_item).pack(side="right")
        ttk.Button(mtop, text="添加条目…", style="Accent.TButton", command=self._add_lottery_item).pack(
            side="right", padx=(0, 6)
        )

        liw = ttk.Frame(mid, style="Card.TFrame")
        liw.pack(fill="both", expand=True)
        self.lot_item_tree = ttk.Treeview(
            liw, columns=("weight", "iid", "cond"), show="tree headings", selectmode="browse"
        )
        self.lot_item_tree.heading("#0", text="道具名称", anchor="w")
        self.lot_item_tree.heading("weight", text="比重", anchor="w")
        self.lot_item_tree.heading("iid", text="内部编号", anchor="w")
        self.lot_item_tree.heading("cond", text="条件", anchor="w")
        self.lot_item_tree.column("#0", width=160)
        self.lot_item_tree.column("weight", width=60, stretch=False)
        self.lot_item_tree.column("iid", width=180)
        self.lot_item_tree.column("cond", width=110)
        lisb = ttk.Scrollbar(liw, orient="vertical", command=self.lot_item_tree.yview)
        self.lot_item_tree.configure(yscrollcommand=lisb.set)
        self.lot_item_tree.pack(side="left", fill="both", expand=True)
        lisb.pack(side="right", fill="y")
        self.lot_item_tree.bind("<<TreeviewSelect>>", self._on_lottery_item_select)

        right = ttk.Frame(self._lottery_pane, style="Card.TFrame", padding=10)
        self._lottery_pane.add(right, weight=3)
        self.l_title = ttk.Label(right, text="选中一条抽奖条目以编辑", style="Title.TLabel")
        self.l_title.pack(anchor="w", pady=(0, 10))
        self.l_vars = {k: tk.StringVar() for k in ("アイテム", "比重", "条件")}
        lg = ttk.Frame(right, style="Card.TFrame")
        lg.pack(fill="x")
        ttk.Label(lg, text="抽奖道具:", style="Muted.TLabel").grid(row=0, column=0, sticky="w", pady=4)
        ttk.Entry(lg, textvariable=self.l_vars["アイテム"], width=28).grid(row=0, column=1, sticky="w", padx=4, pady=4)
        ttk.Button(lg, text="选道具…", command=self._pick_lottery_item).grid(row=0, column=2, sticky="w", padx=4, pady=4)
        self.l_item_lbl = ttk.Label(lg, text="", style="Muted.TLabel")
        self.l_item_lbl.grid(row=1, column=1, columnspan=2, sticky="w", padx=4)
        ttk.Label(lg, text="权重比重:", style="Muted.TLabel").grid(row=2, column=0, sticky="w", pady=4)
        ttk.Entry(lg, textvariable=self.l_vars["比重"], width=12).grid(row=2, column=1, sticky="w", padx=4, pady=4)
        ttk.Label(lg, text="抽取条件 (逗号):", style="Muted.TLabel").grid(row=3, column=0, sticky="w", pady=4)
        ttk.Entry(lg, textvariable=self.l_vars["条件"], width=32).grid(
            row=3, column=1, columnspan=2, sticky="we", padx=4, pady=4
        )
        ttk.Button(right, text="应用抽奖条目修改", style="Accent.TButton", command=self._apply_lottery_edit).pack(
            anchor="w", pady=(12, 0)
        )

    # ------------------------------------------------------------------ Value & Category Pane
    def _build_meta_pane(self) -> None:
        left = ttk.Frame(self._meta_pane, style="Card.TFrame", padding=10)
        self._meta_pane.add(left, weight=3)
        ttk.Label(left, text="因果价值兑换表", style="Title.TLabel").pack(anchor="w", pady=(0, 6))
        self.val_tree = ttk.Treeview(left, columns=("req", "scrap"), show="tree headings", selectmode="browse")
        self.val_tree.heading("#0", text="价值等级", anchor="w")
        self.val_tree.heading("req", text="合成所需因果值", anchor="w")
        self.val_tree.heading("scrap", text="分解返还因果值", anchor="w")
        self.val_tree.column("#0", width=150)
        self.val_tree.column("req", width=120)
        self.val_tree.column("scrap", width=120)
        self.val_tree.pack(fill="both", expand=True)
        self.val_tree.bind("<<TreeviewSelect>>", self._on_val_select)

        vf = ttk.Frame(left, style="Card.TFrame", padding=(0, 8, 0, 0))
        vf.pack(fill="x")
        self.v_req = tk.StringVar()
        self.v_scrap = tk.StringVar()
        ttk.Label(vf, text="所需因果值:", style="Muted.TLabel").pack(side="left")
        ttk.Entry(vf, textvariable=self.v_req, width=10).pack(side="left", padx=(4, 12))
        ttk.Label(vf, text="返还因果值:", style="Muted.TLabel").pack(side="left")
        ttk.Entry(vf, textvariable=self.v_scrap, width=10).pack(side="left", padx=(4, 12))
        ttk.Button(vf, text="应用修改", style="Accent.TButton", command=self._apply_val_edit).pack(side="left")

        right = ttk.Frame(self._meta_pane, style="Card.TFrame", padding=10)
        self._meta_pane.add(right, weight=2)
        ttk.Label(right, text="道具分类标签列表", style="Title.TLabel").pack(anchor="w", pady=(0, 6))
        self.cat_tree = ttk.Treeview(right, columns=("raw", "idx"), show="tree headings", selectmode="browse")
        self.cat_tree.heading("#0", text="中文名称", anchor="w")
        self.cat_tree.heading("raw", text="原始键", anchor="w")
        self.cat_tree.heading("idx", text="索引", anchor="w")
        self.cat_tree.column("#0", width=130)
        self.cat_tree.column("raw", width=110)
        self.cat_tree.column("idx", width=60, stretch=False)
        self.cat_tree.pack(fill="both", expand=True)

    # ------------------------------------------------------------------ Items Refresh & Actions
    def _refresh_item_list(self, keep_iid: str | None = None) -> None:
        self.item_tree.delete(*self.item_tree.get_children())
        if not self.session:
            return
        q = self._item_q.get().strip().lower()
        want_cat = self._item_cat.get()
        hide_derived = self._hide_derived.get()
        tbl = self.session.items_table()
        shown = 0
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
            self.item_tree.insert(
                "", "end", iid=iid, text=st.zh_name or row.key,
                values=(st.kind_label, stat_str, status_txt, row.key), tags=tag,
            )
            shown += 1

        self._item_count_lbl.configure(text=f"显示 {shown} / {len(tbl.rows)} 条")
        if keep_iid and self.item_tree.exists(keep_iid):
            self.item_tree.selection_set(keep_iid)
            self.item_tree.see(keep_iid)

    def _on_item_select(self, _e=None) -> None:
        sel = self.item_tree.selection()
        if not sel or not self.session:
            return
        idx = int(sel[0][2:])
        self._cur_item_idx = idx
        self._populate_item_form(idx)

    def _populate_item_form(self, idx: int) -> None:
        if not self.session:
            return
        tbl = self.session.items_table()
        row = tbl.rows[idx]
        st = self.session.row_status(idx)
        self.i_title.configure(text=f"#{idx} · {st.zh_name or row.key} ({row.key})")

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

        self._sync_flag_checks_from_entry()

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
        self.raw_field_tree.delete(*self.raw_field_tree.get_children())
        v_row = self.session.vanilla_row_for(row.key)
        for fdef in tbl.fields:
            uname = fdef.unique_name
            vv = v_row.values.get(uname) if v_row else "—"
            cv = row.values.get(uname)
            changed = v_row is not None and gb._norm_val(vv) != gb._norm_val(cv)
            flabel = self.session.field_label(uname)
            self.raw_field_tree.insert(
                "", "end", text=flabel,
                values=(fdef.ftype, str(vv), str(cv)),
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
            self._crest_edit_box.pack(fill="x", before=self.linked_text)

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
            self._legion_edit_box.pack(fill="x", before=self.linked_text)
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
        dlg = SkillPickerDialog(self, "选择军团计略 (SID_*)", self.session.all_skills, self.p)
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
        dlg = SkillPickerDialog(self, f"选择特技 -> {field_name}", self.session.all_skills, self.p)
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
        dlg = ItemPickerDialog(self, f"选择道具 -> {field_name}", self.session.item_picker_entries(), self.p)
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
        dlg = ItemPickerDialog(self, "选择商店出售道具", self.session.item_picker_entries(), self.p)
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
        dlg = ItemPickerDialog(self, "选择抽奖道具", self.session.item_picker_entries(), self.p)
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
        if msg_dirty:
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
