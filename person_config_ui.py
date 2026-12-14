"""person_config_ui.py - Route B Character Mod Editor UI embedded in ModViewerApp."""
from __future__ import annotations

from pathlib import Path
import tkinter as tk
from tkinter import colorchooser, filedialog, messagebox, simpledialog, ttk
from typing import Any

import game_assets as ga
import gamedata_bin as gb
from item_config_ui import SkillPickerDialog
from map_config_ui import ItemPickerDialog
import merge_adapters as ma
from mod_ui_theme import (
    ModernTabs,
    ScrollablePanel,
    ScrolledTreeview,
    SectionCard,
)
import person_config as pc


class _ClonePersonDialog(tk.Toplevel):
    """Modal wizard to clone/create a Route B character with FNV-1 hash & Spine validation."""

    def __init__(
        self,
        parent: tk.Misc,
        session: pc.PersonConfigSession,
        template_pid: str,
        palette: dict[str, str],
    ) -> None:
        super().__init__(parent)
        self.title("新建 / 克隆角色 (路线 B)")
        self.geometry("620x440")
        self.minsize(540, 390)
        self.configure(bg=palette["bg"])
        self.transient(parent)
        self.grab_set()

        self.session = session
        self.result: dict[str, Any] | None = None

        frm = ttk.Frame(self, style="Card.TFrame", padding=16)
        frm.pack(fill="both", expand=True)
        frm.columnconfigure(1, weight=1)

        tpl_name = session.person_name(template_pid)
        ttk.Label(frm, text="模板角色:", style="Muted.TLabel").grid(row=0, column=0, sticky="w", pady=4)
        ttk.Label(frm, text=f"{tpl_name} ({template_pid})", style="Card.TLabel").grid(row=0, column=1, sticky="w", pady=4)

        self._pid_var = tk.StringVar(value="PID_CustomHero")
        self._name_var = tk.StringVar(value="新角色")
        self._ident_var = tk.StringVar(value="Hero")
        self._face_var = tk.StringVar(value="CustomPort")
        self._voice_var = tk.StringVar(value=session.linked_asset_summary(template_pid)["voice"] or "Kai0")
        self._alloc_serial = tk.BooleanVar(value=True)
        self._spine_var = tk.StringVar(value="")

        rows = [
            ("新角色 PID:", self._pid_var),
            ("中文显示名:", self._name_var),
            ("短标识符 (識別子):", self._ident_var),
            ("2D 立绘 ID (フェイス):", self._face_var),
        ]
        for r_i, (lbl, var) in enumerate(rows, start=1):
            ttk.Label(frm, text=lbl, style="Muted.TLabel").grid(row=r_i, column=0, sticky="w", pady=4)
            ttk.Entry(frm, textvariable=var).grid(row=r_i, column=1, columnspan=2, sticky="ew", padx=(8, 0), pady=4)

        ttk.Label(frm, text="语音前缀 (ボイス):", style="Muted.TLabel").grid(row=5, column=0, sticky="w", pady=4)
        vhints = session.model_owner_hints().get("voice", {})
        vlist = [f"{v} — {vhints[v]}" if v in vhints else v for v in session.available_model_catalog()["voices"]]
        ttk.Combobox(frm, textvariable=self._voice_var, values=vlist).grid(
            row=5, column=1, columnspan=2, sticky="ew", padx=(8, 0), pady=4
        )

        self._hash_lbl = ttk.Label(frm, text="", style="Muted.TLabel")
        self._hash_lbl.grid(row=6, column=1, columnspan=2, sticky="w", padx=(8, 0), pady=(0, 4))
        self._pid_var.trace_add("write", lambda *_a: self._check_pid())
        self._ident_var.trace_add("write", lambda *_a: self._check_pid())
        self._check_pid()

        slots = ma.available_serial_slots(session.cur_bins["person"])
        slot_hint = f"（将自动分配空位: {slots[0]}）" if slots else "（当前无可用空位）"
        ttk.Checkbutton(
            frm,
            text=f"分配独立 通し番号 并扩展 Reliance 支援矩阵 {slot_hint}",
            variable=self._alloc_serial,
        ).grid(row=7, column=0, columnspan=3, sticky="w", pady=6)

        ttk.Label(frm, text="Spine 立绘目录(可选):", style="Muted.TLabel").grid(row=8, column=0, sticky="w", pady=4)
        ttk.Entry(frm, textvariable=self._spine_var).grid(row=8, column=1, sticky="ew", padx=(8, 6), pady=4)
        ttk.Button(frm, text="浏览…", style="Small.TButton", command=self._pick_spine).grid(row=8, column=2, pady=4)

        btns = ttk.Frame(frm, style="Card.TFrame")
        btns.grid(row=9, column=0, columnspan=3, sticky="e", pady=(16, 0))
        ttk.Button(btns, text="取消", command=self.destroy).pack(side="right")
        ttk.Button(btns, text="创建角色", style="Accent.TButton", command=self._submit).pack(side="right", padx=(0, 8))

    def _check_pid(self) -> None:
        pid = self._pid_var.get().strip()
        short = self._ident_var.get().strip() or pid.removeprefix("PID_")
        errs = self.session.validate_new_character_identifiers(
            pid,
            short,
            allocate_serial=bool(self._alloc_serial.get()),
        )
        if errs:
            self._hash_lbl.configure(text=f"校验未通过: {errs[0]}")
        else:
            h64 = ma.fnv1_64(pid)
            self._hash_lbl.configure(text=f"FNV-1 & 标识校验通过 (low32=0x{h64 & 0xFFFFFFFF:08X})")

    def _pick_spine(self) -> None:
        picked = filedialog.askdirectory(title="选择 Spine 立绘目录 (含 .skel/.atlas/.bntx/.spdb)", parent=self)
        if picked:
            self._spine_var.set(picked)
            detected = self.session.detect_spine_dir_face_id(Path(picked))
            if not self._face_var.get().strip() or self._face_var.get() == "CustomPort":
                self._face_var.set(detected)

    def _submit(self) -> None:
        pid = self._pid_var.get().strip()
        short = self._ident_var.get().strip() or pid.removeprefix("PID_")
        errs = self.session.validate_new_character_identifiers(
            pid,
            short,
            allocate_serial=bool(self._alloc_serial.get()),
        )
        if errs:
            messagebox.showerror("角色标识无效", "\n".join(errs), parent=self)
            return
        sp = self._spine_var.get().strip()
        spine_path = Path(sp) if sp else None
        raw_face = self._face_var.get().split(" — ", 1)[0].strip()
        allow_shared = False
        if spine_path is not None:
            detected = self.session.detect_spine_dir_face_id(spine_path)
            if not raw_face:
                raw_face = detected
                spine_stage_id = detected
            elif raw_face == detected or raw_face.startswith(f"{detected}_"):
                spine_stage_id = detected
            else:
                spine_stage_id = raw_face
            try:
                ma.validate_spine_portrait_dir(spine_path, expected_face_id=spine_stage_id)
            except Exception as exc:
                messagebox.showerror("Spine 立绘校验失败", str(exc), parent=self)
                return
            sharers = self.session.find_persons_using_face_prefix(spine_stage_id)
            if sharers:
                sample_names = "、".join(f"{self.session.person_name(p)}({p})" for p in sharers[:5])
                more = f" 等共 {len(sharers)} 名角色" if len(sharers) > 5 else f"（共 {len(sharers)} 名）"
                clean_suffix = pid.removeprefix("PID_").replace("_", "") or "Custom"
                ok = messagebox.askyesno(
                    "检测到共享 Spine 立绘前缀",
                    f"所选立绘目录前缀「{spine_stage_id}」正被现有角色共享：\n{sample_names}{more}。\n\n"
                    f"因 .atlas.zst 内部绑定了前缀名，继续导入将同时替换上述全部角色的立绘。\n"
                    f"• 如需「仅用于新建角色」，请点「否」并使用独立前缀（如 {clean_suffix}Port）导出 Spine 目录后再导入；\n"
                    f"• 如确需「替换全部共享角色」，请点「是」继续。",
                    default="no",
                    parent=self,
                )
                if not ok:
                    return
                allow_shared = True
        self.result = {
            "new_pid": pid,
            "name_zh": self._name_var.get().strip() or pid.removeprefix("PID_"),
            "short_ident": self._ident_var.get().strip() or pid.removeprefix("PID_"),
            "allocate_serial": bool(self._alloc_serial.get()),
            "face_id": raw_face or None,
            "voice_id": self._voice_var.get().split(" — ", 1)[0].strip() or None,
            "spine_dir": spine_path,
            "allow_shared_spine_overwrite": allow_shared,
        }
        self.destroy()


_SEX_LABELS: dict[int, str] = {0: "通用", 1: "仅男", 2: "仅女"}


class JobPickerDialog(tk.Toplevel):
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
        super().__init__(parent)
        self.title(title)
        self.geometry("820x580")
        self.minsize(640, 440)
        self.configure(bg=palette["bg"])
        self.transient(parent)
        self.grab_set()
        self.result: str | None = None
        self.include_dismount: bool = False
        self._entries = entries

        init_jid = ""
        if initial_value:
            cand = initial_value.split(" — ", 1)[0].strip()
            init_jid = cand if cand.startswith("JID_") else f"JID_{cand}"
        matched = next((e for e in entries if e["jid"] == init_jid), None)
        self._target_jid: str | None = init_jid if matched is not None else None
        self._initial_locate = self._target_jid is not None
        self._locate_after_id: str | None = None

        init_hide_extra = True
        if matched is not None and (matched["is_dismount"] or (matched["rank"] == 0 and matched["jid"] not in ("JID_無職", "JID_無し"))):
            init_hide_extra = False

        top = ttk.Frame(self, style="Card.TFrame", padding=12)
        top.pack(fill="x")

        r1 = ttk.Frame(top, style="Card.TFrame")
        r1.pack(fill="x")
        ttk.Label(r1, text="搜索兵种名称 / JID:", style="Card.TLabel").pack(side="left")
        self._q = tk.StringVar()
        self._q.trace_add("write", lambda *_a: self._refresh())
        ent = ttk.Entry(r1, textvariable=self._q)
        ent.pack(side="left", fill="x", expand=True, padx=(8, 12))
        ent.focus_set()

        ttk.Label(r1, text="阶位:", style="Card.TLabel").pack(side="left")
        self._rank_var = tk.StringVar(value="全部阶位")
        rank_opts = ["全部阶位"] + [pc.JOB_RANK_LABELS[k] for k in sorted(pc.JOB_RANK_LABELS)]
        rcb = ttk.Combobox(r1, textvariable=self._rank_var, state="readonly", width=13, values=rank_opts)
        rcb.pack(side="left", padx=(6, 0))
        rcb.bind("<<ComboboxSelected>>", lambda _e: self._refresh())

        r2 = ttk.Frame(top, style="Card.TFrame")
        r2.pack(fill="x", pady=(8, 0))
        self._hide_extra = tk.BooleanVar(value=init_hide_extra)
        ttk.Checkbutton(
            r2,
            text="隐藏魔兽/敌人专用与「下馬」衍生条目",
            variable=self._hide_extra,
            command=self._refresh,
        ).pack(side="left")
        self._count_lbl = ttk.Label(r2, text="", style="Muted.TLabel")
        self._count_lbl.pack(side="right")

        wrap = ScrolledTreeview(self, columns=("rank", "sex", "mount", "jid"), show="tree headings", selectmode="browse")
        wrap.pack(fill="both", expand=True, padx=12, pady=(8, 4))
        self.tree = wrap.tree
        self.tree.heading("#0", text="兵种名称", anchor="w")
        self.tree.heading("rank", text="阶位", anchor="w")
        self.tree.heading("sex", text="性别", anchor="w")
        self.tree.heading("mount", text="坐骑/下马形态", anchor="w")
        self.tree.heading("jid", text="内部编号 (JID)", anchor="w")
        self.tree.column("#0", width=180, minwidth=110)
        self.tree.column("rank", width=95, minwidth=70, stretch=False)
        self.tree.column("sex", width=65, minwidth=50, stretch=False)
        self.tree.column("mount", width=170, minwidth=110)
        self.tree.column("jid", width=210, minwidth=130)
        self.tree.bind("<Double-1>", lambda _e: self._accept())

        btns = ttk.Frame(self, style="Card.TFrame", padding=12)
        btns.pack(fill="x")
        self._add_dismount_var = tk.BooleanVar(value=True)
        if show_dismount_option:
            ttk.Checkbutton(
                btns,
                text="若含骑乘/飞行形态，自动附带对应「下馬」兵种",
                variable=self._add_dismount_var,
            ).pack(side="left")
        else:
            ttk.Button(btns, text="清空", command=self._clear).pack(side="left")
        ttk.Button(btns, text="取消", command=self.destroy).pack(side="right", padx=(6, 0))
        ttk.Button(btns, text="确定", style="Accent.TButton", command=self._accept).pack(side="right")

        self._refresh()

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

    def _scroll_to_jid(self, jid: str) -> None:
        self._locate_after_id = None
        try:
            if self.winfo_exists() and self.tree.winfo_exists() and self.tree.exists(jid):
                self.tree.selection_set(jid)
                self.tree.focus(jid)
                self.tree.see(jid)
        except tk.TclError:
            pass

    def _refresh(self) -> None:
        self.tree.delete(*self.tree.get_children())
        q = self._q.get().strip().lower()
        want_rank_lbl = self._rank_var.get()
        want_rank: int | None = None
        for rk, lbl in pc.JOB_RANK_LABELS.items():
            if lbl == want_rank_lbl:
                want_rank = rk
                break
        hide_extra = self._hide_extra.get()
        shown = 0
        for e in self._entries:
            jid = e["jid"]
            if hide_extra:
                if e["is_dismount"]:
                    continue
                if e["rank"] == 0 and jid not in ("JID_無職", "JID_無し"):
                    continue
            if want_rank is not None and e["rank"] != want_rank:
                continue
            if q and q not in jid.lower() and q not in e["name"].lower():
                continue
            rk_lbl = pc.JOB_RANK_LABELS.get(e["rank"], str(e["rank"]))
            sx_lbl = _SEX_LABELS.get(e["sex"], str(e["sex"]))
            if e["dismount_jid"]:
                m_lbl = f"有下马 ({e['dismount_jid'].removeprefix('JID_')})"
            elif e["is_dismount"]:
                m_lbl = "下马形态"
            elif e["mount"]:
                m_lbl = e["mount"]
            else:
                m_lbl = "-"
            self.tree.insert("", "end", iid=jid, text=e["name"], values=(rk_lbl, sx_lbl, m_lbl, jid))
            shown += 1
        self._count_lbl.configure(text=f"显示 {shown} / {len(self._entries)} 个兵种")
        if self._initial_locate and self._target_jid and self.tree.exists(self._target_jid):
            self._initial_locate = False
            self._cancel_pending_locate()
            self._locate_after_id = self.after_idle(lambda j=self._target_jid: self._scroll_to_jid(j))

    def _clear(self) -> None:
        self.result = ""
        self.include_dismount = False
        self.destroy()

    def _accept(self) -> None:
        sel = self.tree.selection()
        if not sel:
            return
        self.result = sel[0]
        self.include_dismount = bool(self._add_dismount_var.get())
        self.destroy()


class GrowthListStepDialog(tk.Toplevel):
    """Modal editor for adding/updating one level entry in Growth.bin -> 成長リスト."""

    def __init__(
        self,
        parent: tk.Misc,
        session: pc.PersonConfigSession,
        glid: str,
        palette: dict[str, str],
        *,
        category: int = 0,
        level_col: str = "1",
        initial_token: str = "",
        lock_category: bool = False,
    ) -> None:
        super().__init__(parent)
        self.title(f"编辑成長リスト节点 — {glid}")
        self.geometry("620x320")
        self.minsize(520, 280)
        self.configure(bg=palette["bg"])
        self.transient(parent)
        self.grab_set()
        self.session = session
        self.palette = palette
        self.result: tuple[int, str, str] | None = None

        frm = ttk.Frame(self, style="Card.TFrame", padding=16)
        frm.pack(fill="both", expand=True)
        frm.columnconfigure(1, weight=1)

        self._cat_map = {lbl: cid for cid, lbl in pc.GROWTH_LIST_CATEGORY_LABELS.items()}
        init_cat_lbl = pc.GROWTH_LIST_CATEGORY_LABELS.get(category, pc.GROWTH_LIST_CATEGORY_LABELS[0])
        self._cat_var = tk.StringVar(value=init_cat_lbl)
        self._lvl_var = tk.StringVar(value=level_col if level_col in pc.GROWTH_LIST_LEVELS else "1")
        self._val_var = tk.StringVar(value=initial_token)

        ttk.Label(frm, text="成长表分组:", style="Muted.TLabel").grid(row=0, column=0, sticky="w", pady=4)
        ttk.Label(frm, text=glid, style="Card.TLabel").grid(row=0, column=1, columnspan=2, sticky="w", padx=(8, 0), pady=4)

        ttk.Label(frm, text="条目类别 (カテゴリ):", style="Muted.TLabel").grid(row=1, column=0, sticky="w", pady=4)
        cat_cb = ttk.Combobox(
            frm,
            textvariable=self._cat_var,
            state="disabled" if lock_category else "readonly",
            values=list(pc.GROWTH_LIST_CATEGORY_LABELS.values()),
        )
        cat_cb.grid(row=1, column=1, columnspan=2, sticky="ew", padx=(8, 0), pady=4)
        cat_cb.bind("<<ComboboxSelected>>", lambda _e: self._refresh_preview())

        ttk.Label(frm, text="触发等级 (Lv):", style="Muted.TLabel").grid(row=2, column=0, sticky="w", pady=4)
        lvl_row = ttk.Frame(frm, style="Card.TFrame")
        lvl_row.grid(row=2, column=1, columnspan=2, sticky="ew", padx=(8, 0), pady=4)
        ttk.Combobox(lvl_row, textvariable=self._lvl_var, values=pc.GROWTH_LIST_LEVELS, width=8).pack(side="left")
        for preset in ("1", "5", "20", "35", "45", "55", "80～"):
            ttk.Button(
                lvl_row,
                text=f"Lv.{preset}" if preset != "80～" else "80～",
                style="Small.TButton",
                command=lambda p=preset: self._lvl_var.set(p),
            ).pack(side="left", padx=(4, 0))

        ttk.Label(frm, text="目标内容 (无前缀):", style="Muted.TLabel").grid(row=3, column=0, sticky="w", pady=4)
        ttk.Entry(frm, textvariable=self._val_var).grid(row=3, column=1, sticky="ew", padx=(8, 6), pady=4)
        act_btn_box = ttk.Frame(frm, style="Card.TFrame")
        act_btn_box.grid(row=3, column=2, sticky="e", pady=4)
        self._pick_btn = ttk.Button(act_btn_box, text="选择…", style="Small.TButton", command=self._pick_target)
        self._pick_btn.pack(side="left")
        self._clear_tok_btn = ttk.Button(
            act_btn_box, text="设为 なし", style="Small.TButton", command=lambda: self._val_var.set("なし")
        )
        self._clear_tok_btn.pack(side="left", padx=(4, 0))

        self._preview_lbl = ttk.Label(frm, text="", style="Muted.TLabel", wraplength=540, justify="left")
        self._preview_lbl.grid(row=4, column=1, columnspan=2, sticky="w", padx=(8, 0), pady=(4, 8))
        self._val_var.trace_add("write", lambda *_a: self._refresh_preview())

        btns = ttk.Frame(frm, style="Card.TFrame")
        btns.grid(row=5, column=0, columnspan=3, sticky="e", pady=(12, 0))
        ttk.Button(btns, text="取消", command=self.destroy).pack(side="right")
        ttk.Button(btns, text="保存节点", style="Accent.TButton", command=self._submit).pack(side="right", padx=(0, 8))
        self._refresh_preview()

    def _cur_cat(self) -> int:
        return self._cat_map.get(self._cat_var.get(), 0)

    def _pick_target(self) -> None:
        cat = self._cur_cat()
        cur = self._val_var.get().strip()
        if cat == 0:
            dlg = JobPickerDialog(
                self,
                "选择成长路线兵种",
                self.session.job_picker_entries(),
                self.palette,
                initial_value=pc.growth_token_to_jid(cur) if cur else None,
                show_dismount_option=False,
            )
            self.wait_window(dlg)
            if dlg.result:
                self._val_var.set(pc.jid_to_growth_token(dlg.result))
        elif cat in (4, 5, 6, 7, 8):
            dlg = ItemPickerDialog(
                self,
                "选择自动装备/携带物品",
                self.session.item_picker_entries(),
                self.palette,
                initial_value=pc.growth_token_to_iid(cur) if cur and cur != "なし" else None,
            )
            self.wait_window(dlg)
            if dlg.result:
                self._val_var.set(pc.iid_to_growth_token(dlg.result))

    def _refresh_preview(self) -> None:
        cat = self._cur_cat()
        tok = self._val_var.get().strip()
        if cat == 0:
            self._pick_btn.configure(state="normal", text="选兵种…")
            self._clear_tok_btn.pack_forget()
            if not tok:
                self._preview_lbl.configure(text="Growth.bin 兵种字段存储无 JID_ 前缀（如 飛駝兵）")
            else:
                jid = pc.growth_token_to_jid(tok)
                meta = self.session.job_meta(jid)
                rk = pc.JOB_RANK_LABELS.get(meta["rank"], str(meta["rank"]))
                self._preview_lbl.configure(text=f"兵种预览: {meta['name']} ({jid}) · {rk}")
        elif cat in (4, 5, 6, 7, 8):
            self._pick_btn.configure(state="normal", text="选物品…")
            if not self._clear_tok_btn.winfo_ismapped():
                self._clear_tok_btn.pack(side="left", padx=(4, 0))
            if tok == "なし":
                self._preview_lbl.configure(text="预览: なし — 自动成长至此等级时清空该装备槽")
            elif not tok:
                self._preview_lbl.configure(text="Growth.bin 物品字段存储无 IID_ 前缀（如 鉄の剣、傷薬）")
            else:
                iid = pc.growth_token_to_iid(tok)
                d = self.session.describe_item(iid)
                self._preview_lbl.configure(text=f"物品预览: {d['name']} ({iid}) — {d['summary']}")
        elif cat == 2:
            self._pick_btn.configure(state="disabled", text="选择…")
            self._clear_tok_btn.pack_forget()
            self._preview_lbl.configure(text="坐骑成长阶段：通常填写 1 ~ 5（仅 GLID_乗り物種類_* 使用）")
        else:
            self._pick_btn.configure(state="disabled", text="选择…")
            self._clear_tok_btn.pack_forget()
            self._preview_lbl.configure(text="预留/通用字符串槽位")

    def _submit(self) -> None:
        lvl = self._lvl_var.get().strip()
        if lvl not in pc.GROWTH_LIST_LEVELS:
            messagebox.showerror("等级无效", "触发等级必须为 1~79 或 80～", parent=self)
            return
        tok = self._val_var.get().strip()
        if not tok:
            messagebox.showerror("内容为空", "请填写或选择目标内容", parent=self)
            return
        self.result = (self._cur_cat(), lvl, tok)
        self.destroy()


class PersonConfigEditorFrame(ttk.Frame):
    """Route B character editor frame embedded inside ModViewerApp."""

    def __init__(
        self,
        master: tk.Misc,
        palette: dict[str, str],
        status_cb,
        *,
        romfs_dir: Path | None = None,
        on_romfs_change=None,
    ) -> None:
        super().__init__(master)
        self.p = palette
        self._set_status = status_cb
        self._on_romfs_change = on_romfs_change
        self.session: pc.PersonConfigSession | None = None
        self.asset_resolver = ga.GameAssetResolver(romfs_root=romfs_dir)

        self._cur_pid: str | None = None
        self._rendered_rev: int = -1
        self._search_after_id: str | None = None
        self._thumb_hydrate_after_id: str | None = None
        self._thumb_hydrate_queue: list[tuple[str, str, str]] = []
        self._suppress_trace = False
        self._suppress_auto_sync = False
        self._suppress_preview_trace = False
        self._raw_cache: list[tuple[str, str, str, bool]] = []
        self._raw_q = tk.StringVar()
        self._raw_q.trace_add("write", lambda *_a: self._filter_raw_fields())

        self.p_vars: dict[str, tk.StringVar] = {}
        self.a_vars: dict[str, tk.StringVar] = {}
        self.prf_vars: dict[str, tk.StringVar] = {}
        self._roster_vars: dict[str, tk.StringVar] = {}
        self._auto_skill_vars: dict[int, tk.BooleanVar] = {}
        self._loaded_asset_fields: dict[str, str] = {}
        self._loaded_profile_id: str = ""
        self._model_owner_pids: dict[str, dict[str, list[tuple[str, str, str]]]] = {}

        # Visual preview state & Tk PhotoImage references (kept alive to prevent GC)
        self._face_expr_var = tk.StringVar(value="Face1")
        self._show_anchors_var = tk.BooleanVar(value=True)
        self._cur_fid_key: str = ""
        self._cur_fallback_fid: str = ""
        self._cur_anchors: dict[str, tuple[float, float]] = {}
        self._header_avatar_photo: tk.PhotoImage | None = None
        self._face_preview_photo: tk.PhotoImage | None = None
        self._spine_preview_photo: tk.PhotoImage | None = None
        self._proto_photos: dict[str, tk.PhotoImage | None] = {}
        self._tree_thumb_refs: dict[tuple[str, str], tk.PhotoImage] = {}
        self._color_swatches: dict[str, tk.Canvas] = {}
        self._expr_buttons: dict[str, ttk.Button] = {}
        self._proto_widgets: dict[str, tuple[tk.Label, ttk.Label, ttk.Label]] = {}

        self._build_ui()

    def destroy(self) -> None:
        self._cancel_pending_timers()
        super().destroy()

    def _cancel_pending_timers(self) -> None:
        for attr in ("_search_after_id", "_thumb_hydrate_after_id"):
            aid = getattr(self, attr, None)
            if aid is not None:
                try:
                    self.after_cancel(aid)
                except tk.TclError:
                    pass
                setattr(self, attr, None)

    def set_romfs_dir(self, romfs_dir: Path | None, *, notify_parent: bool = True) -> None:
        norm = ga.resolve_romfs_root(romfs_dir)
        van_root = self.session.van_root if self.session else None
        mod_root = self.session.mod_data_root if self.session else None
        staged = self.session.staged_portraits if self.session else {}
        self.asset_resolver.set_roots(
            vanilla_root=van_root,
            mod_root=mod_root,
            romfs_root=norm,
            staged_portraits=staged,
        )
        if self.session is not None:
            self.session.set_romfs_root(norm)
        self._tree_thumb_refs.clear()
        self._update_asset_source_bar()
        if notify_parent and self._on_romfs_change is not None:
            self._on_romfs_change(norm)
        if self.session:
            self._refresh_person_list(keep_pid=self._cur_pid)
            if self._cur_pid:
                self._refresh_visual_previews()

    def load_session(
        self,
        vanilla_root: Path,
        mod_root: Path | None = None,
        *,
        item_skill_session=None,
        job_session=None,
    ) -> None:
        self.set_session(
            pc.PersonConfigSession(
                vanilla_root,
                mod_root,
                item_skill_session=item_skill_session,
                job_session=job_session,
            )
        )

    def set_session(self, session: pc.PersonConfigSession) -> None:
        self.session = session
        self._cur_pid = None
        self._rendered_rev = -1
        self.asset_resolver.set_roots(
            vanilla_root=session.van_root,
            mod_root=session.mod_data_root,
            romfs_root=self.asset_resolver.romfs_root,
            staged_portraits=session.staged_portraits,
        )
        session.set_romfs_root(self.asset_resolver.romfs_root)
        self._tree_thumb_refs.clear()
        n_rows = len(session.person_table().rows)
        src = str(session.mod_gd / "Person.bin") if (session.mod_gd and (session.mod_gd / "Person.bin").is_file()) else str(session.van_gd / "Person.bin")
        self.source_lbl.configure(text=f"数据源: {src} · 共 {n_rows} 名角色")
        self._update_asset_source_bar()
        self._refresh_combobox_catalogs()
        self.refresh_all_views(force=True)
        self._set_status(f"角色编辑器就绪：共 {n_rows} 名角色")

    def has_unsaved_changes(self) -> bool:
        return bool(self.session and self.session.has_unsaved_changes())

    def refresh_all_views(self, *, force: bool = False) -> None:
        if not self.session:
            return
        cur_rev = self.session._session_rev
        if not force and self._rendered_rev == cur_rev:
            self._update_dirty_lbl()
            return
        self._rendered_rev = cur_rev
        self._refresh_person_list(keep_pid=self._cur_pid)
        if self._cur_pid and self.session.find_person_row(self._cur_pid) is not None:
            self._populate_person_form(self._cur_pid)
        self._update_dirty_lbl()

    def refresh_item_skill_references(self) -> None:
        """Refresh linked item/skill previews & trees without overwriting unsaved form drafts."""
        if not self.session:
            return
        self.session._absorb_live_skill_keys()
        if not self._cur_pid or self.session.find_person_row(self._cur_pid) is None:
            self._update_dirty_lbl()
            return
        for k in self._item_skill_previews:
            self._refresh_single_token_preview(k)
        self._refresh_learnset_tree()
        self._refresh_growth_list_tree()
        self._refresh_costume_tree(self._cur_pid)
        self._refresh_raw_cache_for_current()
        self._update_dirty_lbl()

    def refresh_job_references(self) -> None:
        """Refresh linked job names & metadata from live JobConfigSession without discarding unsaved drafts."""
        if not self.session:
            return
        self.session.refresh_job_references()
        self._refresh_person_list(keep_pid=self._cur_pid)
        if self._cur_pid and self.session.find_person_row(self._cur_pid) is not None:
            for k in self._item_skill_previews:
                self._refresh_single_token_preview(k)
            self._refresh_growth_list_tree()
            self._refresh_costume_tree(self._cur_pid)
        self._update_dirty_lbl()

    def select_person_by_id(self, pid: str) -> bool:
        """Locate and select a person row by PID (clearing filters if hidden)."""
        if not self.session or not pid or self.session.find_person_row(pid) is None:
            return False
        if not self.person_tree.exists(pid):
            self._filter_cat.set("全部")
            self._search_var.set("")
            self._refresh_person_list(keep_pid=pid)
        if not self.person_tree.exists(pid):
            return False
        self.person_tree.selection_set(pid)
        self.person_tree.focus(pid)
        self.person_tree.see(pid)
        self._cur_pid = pid
        self._populate_person_form(pid)
        return True

    def apply_theme(self, palette: dict[str, str]) -> None:
        self.p = palette
        self.person_tree.tag_configure("mod_added", foreground=self.p["added"])
        self.person_tree.tag_configure("mod_modified", foreground=self.p["modified"])
        self.person_tree.tag_configure("edited", foreground=self.p.get("edited", "#68b5ff"))
        self.raw_tree.tag_configure("changed", foreground=self.p["modified"])
        if hasattr(self, "pre_jobs_tree"):
            self.pre_jobs_tree.tag_configure("dismount", foreground=self.p["muted"])
        if hasattr(self, "post_jobs_tree"):
            self.post_jobs_tree.tag_configure("dismount", foreground=self.p["muted"])
        if hasattr(self, "growth_tree"):
            self.growth_tree.tag_configure("cat0", foreground=self.p["accent"])
            self.growth_tree.tag_configure("item", foreground=self.p["text"])
        if hasattr(self, "_header_avatar_lbl"):
            self._header_avatar_lbl.configure(bg=self.p["card"], fg=self.p["muted"])
        for canvas_attr in ("_face_canvas", "_spine_canvas"):
            c = getattr(self, canvas_attr, None)
            if c is not None:
                c.configure(bg=self.p["canvas_bg"], highlightbackground=self.p["border"])
        for img_lbl, _code_lbl, _own_lbl in self._proto_widgets.values():
            img_lbl.configure(bg=self.p["raised"], fg=self.p["muted"])
        self._refresh_all_color_swatches()
        if self._cur_pid and self.session:
            self._refresh_visual_previews()

    # ------------------------------------------------------------------ UI Build
    def _build_ui(self) -> None:
        top = ttk.Frame(self, style="Section.TFrame", padding=(12, 8))
        top.pack(fill="x")
        ttk.Label(top, text="角色与立绘编辑器（路线 B）", style="SectionTitle.TLabel").pack(side="left")
        self.source_lbl = ttk.Label(top, text="未加载 Person.bin", style="Muted.TLabel")
        self.source_lbl.pack(side="right")

        self._paned = ttk.PanedWindow(self, orient="horizontal")
        self._paned.pack(fill="both", expand=True, pady=(8, 0))
        self._sash_set = False
        self._paned.bind("<Configure>", self._init_sash, add="+")

        # Left Pane: Person List
        left = ttk.Frame(self._paned, style="Section.TFrame", padding=10)
        self._paned.add(left, weight=3)

        f1 = ttk.Frame(left, style="Card.TFrame")
        f1.pack(fill="x")
        ttk.Label(f1, text="搜索:", style="Muted.TLabel").pack(side="left")
        self._search_var = tk.StringVar()
        self._search_var.trace_add("write", lambda *_a: self._schedule_refresh())
        ttk.Entry(f1, textvariable=self._search_var).pack(side="left", fill="x", expand=True, padx=(6, 8))

        self._filter_cat = tk.StringVar(value="全部")
        cb = ttk.Combobox(
            f1,
            textvariable=self._filter_cat,
            state="readonly",
            width=16,
            values=pc.PERSON_FILTER_CATEGORIES,
        )
        cb.pack(side="left")
        cb.bind("<<ComboboxSelected>>", lambda _e: self._refresh_person_list())

        f2 = ttk.Frame(left, style="Card.TFrame")
        f2.pack(fill="x", pady=(6, 6))
        self._count_lbl = ttk.Label(f2, text="", style="Muted.TLabel")
        self._count_lbl.pack(side="left")
        ttk.Button(f2, text="新建/克隆角色…", style="Accent.TButton", command=self._clone_person).pack(side="right")

        twrap = ScrolledTreeview(
            left,
            columns=("job", "serial", "status", "pid"),
            show="tree headings",
            selectmode="browse",
        )
        twrap.pack(fill="both", expand=True)
        self.person_tree = twrap.tree
        self.person_tree.heading("#0", text="角色名", anchor="w")
        self.person_tree.heading("job", text="默认兵种", anchor="w")
        self.person_tree.heading("serial", text="编号", anchor="e")
        self.person_tree.heading("status", text="状态", anchor="w")
        self.person_tree.heading("pid", text="PID", anchor="w")
        self.person_tree.column("#0", width=115, minwidth=80)
        self.person_tree.column("job", width=88, minwidth=65, stretch=False)
        self.person_tree.column("serial", width=44, minwidth=36, anchor="e", stretch=False)
        self.person_tree.column("status", width=56, minwidth=46, stretch=False)
        self.person_tree.column("pid", width=140, minwidth=95)
        self.person_tree.tag_configure("mod_added", foreground=self.p["added"])
        self.person_tree.tag_configure("mod_modified", foreground=self.p["modified"])
        self.person_tree.tag_configure("edited", foreground=self.p.get("edited", "#68b5ff"))
        self.person_tree.bind("<<TreeviewSelect>>", self._on_person_select)

        # Right Pane: Detail Notebook
        right = ttk.Frame(self._paned, style="Section.TFrame", padding=10)
        self._paned.add(right, weight=5)

        hdr = ttk.Frame(right, style="Card.TFrame")
        hdr.pack(fill="x", pady=(0, 6))
        self._header_avatar_lbl = tk.Label(
            hdr,
            text="?",
            width=44,
            height=44,
            bg=self.p["card"],
            fg=self.p["muted"],
            relief="flat",
        )
        # Keep empty placeholder compact until an image is assigned
        self._header_avatar_lbl.configure(width=5, height=2)
        self._header_avatar_lbl.pack(side="left", padx=(0, 10))
        self.title_lbl = ttk.Label(hdr, text="请在左侧选择一位角色", style="Title.TLabel")
        self.title_lbl.pack(side="left")

        act = ttk.Frame(right, style="Card.TFrame")
        act.pack(fill="x", pady=(0, 8))
        ttk.Button(act, text="应用修改", style="Accent.TButton", command=self._apply_edits).pack(side="left")
        ttk.Button(act, text="还原当前角色", style="Small.TButton", command=self._revert_person).pack(side="left", padx=(6, 0))
        ttk.Button(act, text="删除新增角色", style="Small.TButton", command=self._delete_person).pack(side="right")

        self.nb = ModernTabs(right)
        self.nb.pack(fill="both", expand=True)

        self._build_identity_asset_tab()
        self._build_stats_growth_tab()
        self._build_class_growth_tab()
        self._build_skills_learn_tab()
        self._build_profile_support_tab()
        self._build_raw_tab()

        # Bottom Export & Merge Bar
        exp = ttk.Frame(self, style="Section.TFrame", padding=(12, 8))
        exp.pack(fill="x", pady=(8, 0))
        self.dirty_lbl = ttk.Label(exp, text="未改动", style="Muted.TLabel")
        self.dirty_lbl.pack(side="left")
        ttk.Button(exp, text="导出 romfs/ Mod…", style="Accent.TButton", command=self._export_romfs).pack(side="right")
        ttk.Button(exp, text="保存补丁工程…", command=self._export_project).pack(side="right", padx=(0, 8))
        ttk.Button(exp, text="保存回当前 Mod 目录…", command=self._save_to_mod).pack(side="right", padx=(0, 8))
        ttk.Button(exp, text="三路合并其他 Mod…", command=self._merge_other_mod).pack(side="right", padx=(0, 8))

    def _init_sash(self, event: tk.Event) -> None:
        if not self._sash_set and event.width > 600:
            self._sash_set = True
            try:
                self._paned.sashpos(0, max(360, int(event.width * 0.36)))
            except tk.TclError:
                pass

    def _pvar(self, key: str, default: str = "") -> tk.StringVar:
        if key not in self.p_vars:
            self.p_vars[key] = tk.StringVar(value=default)
        return self.p_vars[key]

    def _avar(self, key: str, default: str = "") -> tk.StringVar:
        if key not in self.a_vars:
            self.a_vars[key] = tk.StringVar(value=default)
        return self.a_vars[key]

    def _build_identity_asset_tab(self) -> None:
        sp = ScrollablePanel(self.nb)
        self.nb.add(sp, text="身份与外观 (路线B)")
        f = sp.body

        # Visual Preview Card (Face.arc / Spine 2D / Model Prototype Thumbnails)
        c0 = SectionCard(f, "游戏内素材预览 (半身像 / Spine 2D 立绘 / 模型原型)")
        c0.pack(fill="x", pady=(0, 8))
        b0 = c0.content

        src_bar = ttk.Frame(b0, style="Card.TFrame")
        src_bar.pack(fill="x", pady=(0, 6))
        self._asset_src_lbl = ttk.Label(src_bar, text="素材源: 准备中…", style="Muted.TLabel")
        self._asset_src_lbl.pack(side="left")
        self._clear_romfs_btn = ttk.Button(
            src_bar, text="清除 RomFS", style="Small.TButton", command=self._clear_romfs_dir
        )
        self._clear_romfs_btn.pack(side="right", padx=(6, 0))
        ttk.Button(
            src_bar, text="指定游戏 RomFS…", style="Small.TButton", command=self._pick_romfs_dir
        ).pack(side="right")

        pv_row = ttk.Frame(b0, style="Card.TFrame")
        pv_row.pack(fill="x")
        pv_row.columnconfigure(2, weight=1)

        # Col 0: Static Portrait (Face*.arc.zst / Bundled Fallback)
        col_face = ttk.Frame(pv_row, style="Card.TFrame")
        col_face.grid(row=0, column=0, sticky="nw", padx=(0, 12))
        ttk.Label(col_face, text="半身像 / 表情差分 (Face.arc)", style="Muted.TLabel").pack(anchor="w", pady=(0, 3))
        self._face_canvas = tk.Canvas(
            col_face,
            width=184,
            height=184,
            bg=self.p["canvas_bg"],
            highlightthickness=1,
            highlightbackground=self.p["border"],
            bd=0,
        )
        self._face_canvas.pack()
        expr_bar = ttk.Frame(col_face, style="Card.TFrame")
        expr_bar.pack(fill="x", pady=(4, 2))
        for stem, label in ga.FACE_EXPRESSION_ARCS:
            btn = ttk.Button(
                expr_bar,
                text=label,
                style="Small.TButton",
                command=lambda s=stem: self._select_face_expr(s),
            )
            btn.pack(side="left", padx=(0, 3))
            self._expr_buttons[stem] = btn
        self._face_meta_lbl = ttk.Label(col_face, text="未选择角色", style="Muted.TLabel", wraplength=192)
        self._face_meta_lbl.pack(anchor="w")

        # Col 1: Route B Spine 2D Portrait (UI/Face/<prefix>/<prefix>.bntx.zst)
        col_spine = ttk.Frame(pv_row, style="Card.TFrame")
        col_spine.grid(row=0, column=1, sticky="nw", padx=(0, 12))
        ttk.Label(col_spine, text="路线 B 2D Spine 立绘 (UI/Face)", style="Muted.TLabel").pack(anchor="w", pady=(0, 3))
        self._spine_canvas = tk.Canvas(
            col_spine,
            width=196,
            height=184,
            bg=self.p["canvas_bg"],
            highlightthickness=1,
            highlightbackground=self.p["border"],
            bd=0,
        )
        self._spine_canvas.pack()
        sp_ctl = ttk.Frame(col_spine, style="Card.TFrame")
        sp_ctl.pack(fill="x", pady=(4, 2))
        ttk.Checkbutton(
            sp_ctl,
            text="显示 Eye/Face 锚点",
            variable=self._show_anchors_var,
            command=self._render_spine_preview,
        ).pack(side="left")
        ttk.Button(sp_ctl, text="导入…", style="Small.TButton", command=self._import_spine_dir).pack(side="right")
        self._spine_meta_lbl = ttk.Label(col_spine, text="未选择角色", style="Muted.TLabel", wraplength=204)
        self._spine_meta_lbl.pack(anchor="w")

        # Col 2: Body / Head / Hair Prototype Thumbnails + Anchor Coordinates
        col_proto = ttk.Frame(pv_row, style="Card.TFrame")
        col_proto.grid(row=0, column=2, sticky="nsew")
        ttk.Label(col_proto, text="体 / 头 / 发 模型原型参考", style="Muted.TLabel").pack(anchor="w", pady=(0, 4))
        for ak, role_lbl in (("体モデル", "体模"), ("頭モデル", "头模"), ("髪モデル", "发模")):
            row_f = ttk.Frame(col_proto, style="Card.TFrame")
            row_f.pack(fill="x", pady=3)
            img_lbl = tk.Label(
                row_f,
                text=role_lbl,
                width=5,
                height=2,
                bg=self.p["raised"],
                fg=self.p["muted"],
                relief="flat",
            )
            img_lbl.pack(side="left", padx=(0, 8))
            txt_f = ttk.Frame(row_f, style="Card.TFrame")
            txt_f.pack(side="left", fill="x", expand=True)
            code_lbl = ttk.Label(txt_f, text=f"{role_lbl}: -", style="Card.TLabel")
            code_lbl.pack(anchor="w")
            own_lbl = ttk.Label(txt_f, text="原型角色: -", style="Muted.TLabel")
            own_lbl.pack(anchor="w")
            self._proto_widgets[ak] = (img_lbl, code_lbl, own_lbl)
        self._anchor_info_lbl = ttk.Label(col_proto, text="", style="Muted.TLabel", wraplength=260, justify="left")
        self._anchor_info_lbl.pack(anchor="w", pady=(6, 0))

        c1 = SectionCard(f, "基础身份与支援槽位")
        c1.pack(fill="x", pady=(0, 8))
        b1 = c1.content
        b1.columnconfigure(1, weight=1)
        b1.columnconfigure(3, weight=1)

        self._name_zh_var = tk.StringVar()
        self._hash_info_lbl = ttk.Label(b1, text="", style="Muted.TLabel")

        ttk.Label(b1, text="中文名称:", style="Muted.TLabel").grid(row=0, column=0, sticky="w", pady=3)
        ttk.Entry(b1, textvariable=self._name_zh_var).grid(row=0, column=1, sticky="ew", padx=(6, 12), pady=3)
        ttk.Label(b1, text="短标识符 (識別子):", style="Muted.TLabel").grid(row=0, column=2, sticky="w", pady=3)
        ttk.Entry(b1, textvariable=self._pvar("識別子")).grid(row=0, column=3, sticky="ew", padx=(6, 0), pady=3)

        ttk.Label(b1, text="性别 (0无/1男/2女):", style="Muted.TLabel").grid(row=1, column=0, sticky="w", pady=3)
        ttk.Entry(b1, textvariable=self._pvar("性別"), width=10).grid(row=1, column=1, sticky="w", padx=(6, 12), pady=3)
        ttk.Label(b1, text="初始兵种 (兵種):", style="Muted.TLabel").grid(row=1, column=2, sticky="w", pady=3)
        job_frm = ttk.Frame(b1, style="Card.TFrame")
        job_frm.grid(row=1, column=3, sticky="ew", padx=(6, 0), pady=3)
        self._job_combo = ttk.Combobox(job_frm, textvariable=self._pvar("兵種"))
        self._job_combo.pack(side="left", fill="x", expand=True)
        ttk.Button(job_frm, text="选…", style="Small.TButton", command=self._pick_start_job).pack(side="left", padx=(6, 0))

        ttk.Label(b1, text="通し番号 (0=无支援):", style="Muted.TLabel").grid(row=2, column=0, sticky="w", pady=3)
        ser_frm = ttk.Frame(b1, style="Card.TFrame")
        ser_frm.grid(row=2, column=1, sticky="ew", padx=(6, 12), pady=3)
        ttk.Entry(ser_frm, textvariable=self._pvar("通し番号"), width=8).pack(side="left")
        ttk.Button(ser_frm, text="分配空位", style="Small.TButton", command=self._assign_free_serial).pack(side="left", padx=(6, 0))
        ttk.Label(b1, text="支援关系 (支援関係):", style="Muted.TLabel").grid(row=2, column=2, sticky="w", pady=3)
        ttk.Entry(b1, textvariable=self._pvar("支援関係")).grid(row=2, column=3, sticky="ew", padx=(6, 0), pady=3)

        ttk.Label(b1, text="成长表 (成長リスト):", style="Muted.TLabel").grid(row=3, column=0, sticky="w", pady=3)
        glid_frm = ttk.Frame(b1, style="Card.TFrame")
        glid_frm.grid(row=3, column=1, sticky="ew", padx=(6, 12), pady=3)
        self._glid_combo = ttk.Combobox(glid_frm, textvariable=self._pvar("成長リスト"))
        self._glid_combo.pack(side="left", fill="x", expand=True)
        ttk.Button(glid_frm, text="编辑成长表 →", style="Small.TButton", command=self._jump_to_growth_tab).pack(side="left", padx=(6, 0))
        ttk.Label(b1, text="名册 (プロフィール):", style="Muted.TLabel").grid(row=3, column=2, sticky="w", pady=3)
        ttk.Entry(b1, textvariable=self._pvar("プロフィール")).grid(row=3, column=3, sticky="ew", padx=(6, 0), pady=3)

        ttk.Label(b1, text="所属 (BID_*):", style="Muted.TLabel").grid(row=4, column=0, sticky="w", pady=3)
        ttk.Entry(b1, textvariable=self._pvar("所属")).grid(row=4, column=1, sticky="ew", padx=(6, 12), pady=3)
        ttk.Label(b1, text="外观标记 (アセットフラグ):", style="Muted.TLabel").grid(row=4, column=2, sticky="w", pady=3)
        ttk.Entry(b1, textvariable=self._pvar("アセットフラグ")).grid(row=4, column=3, sticky="ew", padx=(6, 0), pady=3)

        self._identity_hint_lbl = ttk.Label(b1, text="", style="Muted.TLabel", wraplength=680, justify="left")
        self._identity_hint_lbl.grid(row=5, column=0, columnspan=4, sticky="w", pady=(4, 0))
        self._hash_info_lbl.grid(row=6, column=0, columnspan=4, sticky="w", pady=(2, 0))
        for fld in ("兵種", "所属", "成長リスト", "性別"):
            self._pvar(fld).trace_add("write", lambda *_a: self._refresh_identity_hints())

        # Appearance & Spine Portrait Card
        c2 = SectionCard(f, "外观基底与路线 B 2D 立绘 (AssetTable / 容姿情報 / Spine)")
        c2.pack(fill="x", pady=(0, 8))
        b2 = c2.content
        b2.columnconfigure(1, weight=1)
        b2.columnconfigure(3, weight=1)

        self._body_combo = ttk.Combobox(b2, textvariable=self._avar("体モデル"))
        self._head_combo = ttk.Combobox(b2, textvariable=self._avar("頭モデル"))
        self._hair_combo = ttk.Combobox(b2, textvariable=self._avar("髪モデル"))
        self._voice_combo = ttk.Combobox(b2, textvariable=self._avar("ボイス"))
        self._face_combo = ttk.Combobox(b2, textvariable=self._avar("フェイス"))

        grid_items = [
            ("体模型 (体モデル):", self._body_combo, "头模型 (頭モデル):", self._head_combo),
            ("发模型 (髪モデル):", self._hair_combo, "语音前缀 (ボイス):", self._voice_combo),
            ("2D 立绘 (フェイス):", self._face_combo, "表情动画:", ttk.Entry(b2, textvariable=self._avar("表情アニメ"))),
        ]
        for r_i, (l1, w1, l2, w2) in enumerate(grid_items):
            ttk.Label(b2, text=l1, style="Muted.TLabel").grid(row=r_i, column=0, sticky="w", pady=3)
            w1.grid(row=r_i, column=1, sticky="ew", padx=(6, 12), pady=3)
            ttk.Label(b2, text=l2, style="Muted.TLabel").grid(row=r_i, column=2, sticky="w", pady=3)
            w2.grid(row=r_i, column=3, sticky="ew", padx=(6, 0), pady=3)

        ttk.Label(b2, text="全身缩放:", style="Muted.TLabel").grid(row=3, column=0, sticky="w", pady=3)
        ttk.Entry(b2, textvariable=self._avar("全身")).grid(row=3, column=1, sticky="ew", padx=(6, 12), pady=3)
        ttk.Label(b2, text="头缩放:", style="Muted.TLabel").grid(row=3, column=2, sticky="w", pady=3)
        ttk.Entry(b2, textvariable=self._avar("頭")).grid(row=3, column=3, sticky="ew", padx=(6, 0), pady=3)

        color_rows = [
            ("肤色 (ABGR):", "肌カラー", "发色 (ABGR):", "髪カラー"),
            ("瞳色 (ABGR):", "目基本色", "掩码0 (ABGR):", "マスク０"),
            ("掩码1 (ABGR):", "マスク１", "掩码2 (ABGR):", "マスク２"),
        ]
        for idx, (l1, k1, l2, k2) in enumerate(color_rows, start=4):
            ttk.Label(b2, text=l1, style="Muted.TLabel").grid(row=idx, column=0, sticky="w", pady=3)
            self._make_color_picker_widget(b2, k1).grid(row=idx, column=1, sticky="ew", padx=(6, 12), pady=3)
            ttk.Label(b2, text=l2, style="Muted.TLabel").grid(row=idx, column=2, sticky="w", pady=3)
            self._make_color_picker_widget(b2, k2).grid(row=idx, column=3, sticky="ew", padx=(6, 0), pady=3)

        self._asset_hint_lbl = ttk.Label(b2, text="", style="Muted.TLabel", wraplength=680, justify="left")
        self._asset_hint_lbl.grid(row=7, column=0, columnspan=4, sticky="w", pady=(6, 0))
        for ak in ("体モデル", "頭モデル", "髪モデル", "ボイス", "フェイス"):
            self._avar(ak).trace_add("write", lambda *_a, _k=ak: self._on_asset_field_changed(_k))

        sp_row = ttk.Frame(b2, style="Card.TFrame")
        sp_row.grid(row=8, column=0, columnspan=4, sticky="ew", pady=(6, 0))
        self._spine_status_lbl = ttk.Label(sp_row, text="Spine 立绘: 未配置独立目录", style="Muted.TLabel")
        self._spine_status_lbl.pack(side="left")
        ttk.Button(sp_row, text="导入 Spine 立绘目录…", style="Small.TButton", command=self._import_spine_dir).pack(side="right")

    def _build_stats_growth_tab(self) -> None:
        sp = ScrollablePanel(self.nb)
        self.nb.add(sp, text="能力、成长与资质")
        f = sp.body

        def _grid_card(title: str, pairs: tuple[tuple[str, str], ...], cols: int = 4) -> None:
            card = SectionCard(f, title)
            card.pack(fill="x", pady=(0, 8))
            b = card.content
            for i, (k, lbl) in enumerate(pairs):
                r, c = divmod(i, cols)
                ttk.Label(b, text=lbl + ":", style="Muted.TLabel").grid(row=r, column=c * 2, sticky="w", pady=3, padx=(0, 4))
                ttk.Entry(b, textvariable=self._pvar(k), width=8).grid(row=r, column=c * 2 + 1, sticky="w", pady=3, padx=(0, 12))

        _grid_card("基础能力值", pc.PERSON_STAT_KEYS)
        _grid_card("个人成长率 (%)", pc.PERSON_GROWTH_KEYS, cols=3)
        _grid_card("属性上限值", pc.PERSON_CAP_KEYS)
        _grid_card("武器与兵种初始熟练度", pc.PERSON_APT_KEYS)
        _grid_card("技能资质补正 (+得意 / -苦手)", pc.PERSON_APT_MOD_KEYS)

    def _build_class_growth_tab(self) -> None:
        sp = ScrollablePanel(self.nb)
        self.nb.add(sp, text="转职与自动成长")
        self._class_growth_tab = sp
        f = sp.body

        # Card 1: Pre/Post default jobs
        c1 = SectionCard(
            f,
            "默认可转职兵种 (Person.前期/後期デフォルト兵種)",
            subtitle="控制前/后期默认解锁的可转职池；骑乘兵种需成对包含下馬形态",
        )
        c1.pack(fill="x", pady=(0, 8))
        b1 = c1.content
        b1.columnconfigure(0, weight=1)
        b1.columnconfigure(1, weight=1)

        def _make_job_pane(col_idx: int, slot: str, title: str) -> ttk.Treeview:
            pane = ttk.Frame(b1, style="Card.TFrame")
            pane.grid(row=0, column=col_idx, sticky="nsew", padx=(0, 8) if col_idx == 0 else (8, 0))
            hdr = ttk.Frame(pane, style="Card.TFrame")
            hdr.pack(fill="x", pady=(0, 4))
            ttk.Label(hdr, text=title, style="Card.TLabel").pack(side="left")

            tbar = ttk.Frame(pane, style="Card.TFrame")
            tbar.pack(fill="x", pady=(0, 4))
            ttk.Button(tbar, text="添加…", style="Small.TButton", command=lambda s=slot: self._add_default_job(s)).pack(side="left")
            ttk.Button(tbar, text="移除", style="Small.TButton", command=lambda s=slot: self._remove_default_job(s)).pack(side="left", padx=(4, 0))
            ttk.Button(tbar, text="↑", style="Small.TButton", width=2, command=lambda s=slot: self._move_default_job(s, -1)).pack(side="left", padx=(6, 0))
            ttk.Button(tbar, text="↓", style="Small.TButton", width=2, command=lambda s=slot: self._move_default_job(s, 1)).pack(side="left", padx=(2, 0))
            ttk.Button(tbar, text="补全下马", style="Small.TButton", command=lambda s=slot: self._fill_default_job_dismounts(s)).pack(side="right")
            if slot == "post":
                ttk.Button(tbar, text="复制前期", style="Small.TButton", command=self._copy_pre_to_post_jobs).pack(side="right", padx=(0, 4))

            wrap = ScrolledTreeview(pane, columns=("rank", "sex", "jid"), show="tree headings", selectmode="browse")
            wrap.pack(fill="both", expand=True)
            tr = wrap.tree
            tr.configure(height=5)
            tr.heading("#0", text="兵种名称", anchor="w")
            tr.heading("rank", text="阶位", anchor="w")
            tr.heading("sex", text="性别", anchor="w")
            tr.heading("jid", text="JID", anchor="w")
            tr.column("#0", width=110, minwidth=80)
            tr.column("rank", width=72, minwidth=56, stretch=False)
            tr.column("sex", width=46, minwidth=40, stretch=False)
            tr.column("jid", width=135, minwidth=90)
            tr.tag_configure("dismount", foreground=self.p["muted"])
            return tr

        self.pre_jobs_tree = _make_job_pane(0, "pre", "前期默认兵种 (前期デフォルト兵種)")
        self.post_jobs_tree = _make_job_pane(1, "post", "后期默认兵种 (後期デフォルト兵種)")

        sync_bar = ttk.Frame(b1, style="Card.TFrame")
        sync_bar.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        self._sync_pre_lvl_var = tk.StringVar(value="10")
        self._sync_post_lvl_var = tk.StringVar(value="35")
        self._sync_inc_start_var = tk.BooleanVar(value=True)
        self._sync_inc_dismount_var = tk.BooleanVar(value=True)
        ttk.Label(sync_bar, text="前期≤Lv.", style="Muted.TLabel").pack(side="left")
        ttk.Entry(sync_bar, textvariable=self._sync_pre_lvl_var, width=4).pack(side="left", padx=(2, 8))
        ttk.Label(sync_bar, text="后期≤Lv.", style="Muted.TLabel").pack(side="left")
        ttk.Entry(sync_bar, textvariable=self._sync_post_lvl_var, width=4).pack(side="left", padx=(2, 8))
        ttk.Checkbutton(sync_bar, text="含起始兵种", variable=self._sync_inc_start_var).pack(side="left", padx=(0, 6))
        ttk.Checkbutton(sync_bar, text="附带下马", variable=self._sync_inc_dismount_var).pack(side="left", padx=(0, 8))
        ttk.Button(
            sync_bar,
            text="从当前 成長リスト (类别0) 一键同步前/后期兵种",
            style="Accent.TButton",
            command=self._sync_default_jobs_from_growth,
        ).pack(side="right")

        # Card 2: Auto-growth parameters & skill bitmask
        c2 = SectionCard(f, "自动成长控制参数 (Person.成長リスト / 自動成長適用技能)")
        c2.pack(fill="x", pady=(0, 8))
        b2 = c2.content
        b2.columnconfigure(1, weight=1)

        gl_row = ttk.Frame(b2, style="Card.TFrame")
        gl_row.grid(row=0, column=0, columnspan=4, sticky="ew", pady=(0, 4))
        gl_row.columnconfigure(1, weight=1)
        ttk.Label(gl_row, text="关联成长表 (成長リスト):", style="Muted.TLabel").grid(row=0, column=0, sticky="w")
        self._growth_glid_combo = ttk.Combobox(gl_row, textvariable=self._pvar("成長リスト"))
        self._growth_glid_combo.grid(row=0, column=1, sticky="ew", padx=(6, 6))
        ttk.Button(gl_row, text="新建/克隆独立 GLID…", style="Small.TButton", command=self._clone_growth_list_dialog).grid(row=0, column=2, padx=(0, 4))
        ttk.Button(gl_row, text="还原当前 GLID", style="Small.TButton", command=self._revert_growth_list).grid(row=0, column=3)

        self._glid_owner_lbl = ttk.Label(b2, text="", style="Muted.TLabel", wraplength=700, justify="left")
        self._glid_owner_lbl.grid(row=1, column=0, columnspan=4, sticky="w", pady=(0, 6))

        p_row = ttk.Frame(b2, style="Card.TFrame")
        p_row.grid(row=2, column=0, columnspan=4, sticky="ew", pady=(0, 6))
        for idx, (k, lbl, w) in enumerate(
            (("固定成長", "固定成长:", 6), ("相対成長", "相对成长:", 6), ("最低成長", "最低成长:", 6), ("自動騎乗", "自动骑乘:", 18))
        ):
            ttk.Label(p_row, text=lbl, style="Muted.TLabel").pack(side="left", padx=(0 if idx == 0 else 10, 4))
            ttk.Entry(p_row, textvariable=self._pvar(k), width=w).pack(side="left")

        sk_hdr = ttk.Frame(b2, style="Card.TFrame")
        sk_hdr.grid(row=3, column=0, columnspan=4, sticky="ew", pady=(2, 2))
        ttk.Label(sk_hdr, text="自动成长适用技能 (自動成長適用技能 位掩码):", style="Muted.TLabel").pack(side="left")
        self._auto_skill_mask_lbl = ttk.Label(sk_hdr, text="掩码: 0 (0x0000)", style="Muted.TLabel")
        self._auto_skill_mask_lbl.pack(side="left", padx=(10, 0))
        ttk.Button(sk_hdr, text="按当前资质(>0)自动勾选", style="Small.TButton", command=self._auto_check_skills_from_apt).pack(side="right")

        sk_grid = ttk.Frame(b2, style="Card.TFrame")
        sk_grid.grid(row=4, column=0, columnspan=4, sticky="ew")
        for bit_idx, _k, zh_lbl in pc.AUTO_GROWTH_SKILL_BITS:
            bvar = tk.BooleanVar(value=False)
            self._auto_skill_vars[bit_idx] = bvar
            r_i, c_i = divmod(bit_idx, 7)
            ttk.Checkbutton(
                sk_grid,
                text=zh_lbl,
                variable=bvar,
                command=self._on_auto_skill_check_toggle,
            ).grid(row=r_i, column=c_i, sticky="w", padx=(0, 12), pady=2)

        # Card 3: Growth.bin 成長リスト step table
        c3 = SectionCard(f, "Growth.bin 成長リスト 职业与装备成长表 (Lv.1 ~ Lv.80～)")
        c3.pack(fill="both", expand=True)
        b3 = c3.content

        gbar = ttk.Frame(b3, style="Card.TFrame")
        gbar.pack(fill="x", pady=(0, 6))
        ttk.Label(gbar, text="显示类别:", style="Muted.TLabel").pack(side="left")
        self._growth_cat_filter = tk.StringVar(value="全部非空节点")
        cat_opts = ["全部非空节点"] + [pc.GROWTH_LIST_CATEGORY_LABELS[k] for k in sorted(pc.GROWTH_LIST_CATEGORY_LABELS)]
        self._growth_cat_combo = ttk.Combobox(gbar, textvariable=self._growth_cat_filter, state="readonly", width=25, values=cat_opts)
        self._growth_cat_combo.pack(side="left", padx=(6, 8))
        self._growth_cat_combo.bind("<<ComboboxSelected>>", lambda _e: self._refresh_growth_list_tree())
        ttk.Button(gbar, text="新增/修改节点…", style="Accent.TButton", command=self._add_growth_list_step).pack(side="left")
        ttk.Button(gbar, text="编辑选中…", style="Small.TButton", command=self._edit_growth_list_step).pack(side="left", padx=(6, 0))
        ttk.Button(gbar, text="删除选中", style="Small.TButton", command=self._remove_growth_list_step).pack(side="right")

        self._growth_summary_lbl = ttk.Label(b3, text="", style="Muted.TLabel", wraplength=700, justify="left")
        self._growth_summary_lbl.pack(anchor="w", pady=(0, 6))

        gwrap = ScrolledTreeview(b3, columns=("level", "cat", "cname", "detail", "token"), show="headings", selectmode="browse")
        gwrap.pack(fill="both", expand=True)
        self.growth_tree = gwrap.tree
        self.growth_tree.configure(height=9)
        for cid, txt, w in (
            ("level", "触发等级", 68),
            ("cat", "类别", 135),
            ("cname", "中文名称", 135),
            ("detail", "阶位 / 物品详情", 240),
            ("token", "原始值 (无前缀)", 130),
        ):
            self.growth_tree.heading(cid, text=txt, anchor="w")
            self.growth_tree.column(cid, width=w, minwidth=50)
        self.growth_tree.tag_configure("cat0", foreground=self.p["accent"])
        self.growth_tree.tag_configure("item", foreground=self.p["text"])
        self.growth_tree.bind("<Double-1>", lambda _e: self._edit_growth_list_step())

        self._pvar("成長リスト").trace_add("write", lambda *_a: self._on_glid_var_changed())
        self._pvar("自動成長適用技能").trace_add("write", lambda *_a: self._sync_auto_skill_checks_from_var())
        for dfld in ("前期デフォルト兵種", "後期デフォルト兵種"):
            self._pvar(dfld).trace_add(
                "write",
                lambda *_a: None if self._suppress_auto_sync else self._refresh_default_job_trees(),
            )

    def _build_skills_learn_tab(self) -> None:
        sp = ScrollablePanel(self.nb)
        self.nb.add(sp, text="技能、物品与学习表")
        f = sp.body

        self._item_skill_previews: dict[str, tuple[str, ttk.Label]] = {}
        c1 = SectionCard(f, "初始携带与强制技能/魔法 (逗号分隔)")
        c1.pack(fill="x", pady=(0, 8))
        b1 = c1.content
        b1.columnconfigure(1, weight=1)

        item_fields = [
            ("初期アイテム", "初始物品:", "item"),
            ("強制スキル", "强制特技:", "skill"),
            ("除外スキル", "除外特技:", "skill"),
            ("強制魔法", "强制魔法:", "item"),
            ("強制戦技", "强制战技:", "skill"),
            ("技能習得", "学习分组 (LID):", "lid"),
        ]
        for idx, (k, lbl, kind) in enumerate(item_fields):
            base_r = idx * 2
            ttk.Label(b1, text=lbl, style="Muted.TLabel").grid(row=base_r, column=0, sticky="w", pady=(4, 1))
            var = self._pvar(k)
            ttk.Entry(b1, textvariable=var).grid(row=base_r, column=1, sticky="ew", padx=(6, 6), pady=(4, 1))
            if kind in ("item", "skill"):
                ttk.Button(
                    b1,
                    text="添加…",
                    style="Small.TButton",
                    command=lambda fld=k, kd=kind: self._append_picker_token(fld, kd),
                ).grid(row=base_r, column=2, pady=(4, 1))
            plbl = ttk.Label(b1, text="", style="Muted.TLabel", wraplength=680, justify="left")
            plbl.grid(row=base_r + 1, column=1, columnspan=2, sticky="w", padx=(6, 0), pady=(0, 5))
            self._item_skill_previews[k] = (kind, plbl)
            var.trace_add("write", lambda *_a, fld=k: self._refresh_single_token_preview(fld))

        c2 = SectionCard(f, "Growth.bin 技能习得明细 (当前角色关联 LID 分组)")
        c2.pack(fill="both", expand=True)
        b2 = c2.content

        lbar = ttk.Frame(b2, style="Card.TFrame")
        lbar.pack(fill="x", pady=(0, 6))
        self._cur_lid_var = tk.StringVar()
        self._lid_combo = ttk.Combobox(lbar, textvariable=self._cur_lid_var, state="readonly", width=22)
        self._lid_combo.pack(side="left")
        self._lid_combo.bind("<<ComboboxSelected>>", lambda _e: self._refresh_learnset_tree())
        ttk.Button(lbar, text="新增习得条目…", style="Small.TButton", command=self._add_learnset_row).pack(side="left", padx=(8, 0))
        ttk.Button(lbar, text="删除选中条目", style="Small.TButton", command=self._remove_learnset_row).pack(side="right")

        lwrap = ScrolledTreeview(b2, columns=("lvl", "ptype", "plvl", "sname", "effect", "sid"), show="headings")
        lwrap.pack(fill="both", expand=True)
        self.learn_tree = lwrap.tree
        self.learn_tree.configure(height=9)
        for cid, txt, w in (
            ("lvl", "等级", 46),
            ("ptype", "技能类型", 92),
            ("plvl", "技能等级", 64),
            ("sname", "技能名称", 130),
            ("effect", "具体效果 / 说明", 280),
            ("sid", "技能 ID", 150),
        ):
            self.learn_tree.heading(cid, text=txt, anchor="w")
            self.learn_tree.column(cid, width=w, minwidth=40)

    def _build_profile_support_tab(self) -> None:
        sp = ScrollablePanel(self.nb)
        self.nb.add(sp, text="名册、着装限制与支援")
        f = sp.body

        c1 = SectionCard(f, "Profile.bin 名册与 Roster.msbt.zst")
        c1.pack(fill="x", pady=(0, 8))
        b1 = c1.content
        b1.columnconfigure(1, weight=1)
        b1.columnconfigure(3, weight=1)

        p_num_fields = [
            ("年", "生年:"),
            ("月", "生月:"),
            ("日", "生日:"),
            ("身長(cm)", "身高(cm):"),
        ]
        for idx, (k, lbl) in enumerate(p_num_fields):
            r, c = divmod(idx, 2)
            ttk.Label(b1, text=lbl, style="Muted.TLabel").grid(row=r, column=c * 2, sticky="w", pady=3)
            var = tk.StringVar()
            self.prf_vars[k] = var
            ttk.Entry(b1, textvariable=var, width=14).grid(row=r, column=c * 2 + 1, sticky="w", padx=(6, 12), pady=3)

        self._roster_keys_order = ("肩書", "趣味", "好きなもの", "嫌いなもの", "経歴1")
        for idx, (rk, lbl) in enumerate(
            (("肩書", "称号:"), ("趣味", "兴趣:"), ("好きなもの", "喜欢:"), ("嫌いなもの", "讨厌:"), ("経歴1", "经历1:")),
            start=2,
        ):
            ttk.Label(b1, text=lbl, style="Muted.TLabel").grid(row=idx, column=0, sticky="w", pady=3)
            var = tk.StringVar()
            self._roster_vars[rk] = var
            ttk.Entry(b1, textvariable=var).grid(row=idx, column=1, columnspan=3, sticky="ew", padx=(6, 0), pady=3)

        c2 = SectionCard(f, "Costume.bin 着装限制 (禁止骑乘/兵种/特技)")
        c2.pack(fill="x", pady=(0, 8))
        b2 = c2.content
        cbar = ttk.Frame(b2, style="Card.TFrame")
        cbar.pack(fill="x", pady=(0, 6))
        ttk.Button(cbar, text="新增着装限制…", style="Small.TButton", command=self._add_costume_rule).pack(side="left")
        ttk.Button(cbar, text="移除选中限制", style="Small.TButton", command=self._remove_costume_rule).pack(side="right")

        cwrap = ScrolledTreeview(b2, columns=("job", "skill", "effect"), show="headings")
        cwrap.pack(fill="x")
        self.costume_tree = cwrap.tree
        self.costume_tree.configure(height=4)
        self.costume_tree.heading("job", text="禁止兵种", anchor="w")
        self.costume_tree.heading("skill", text="禁止特技", anchor="w")
        self.costume_tree.heading("effect", text="说明 / 特技效果", anchor="w")
        self.costume_tree.column("job", width=160)
        self.costume_tree.column("skill", width=180)
        self.costume_tree.column("effect", width=300)

        c3 = SectionCard(f, "Reliance.bin 支援矩阵与对话概览")
        c3.pack(fill="x")
        self.reliance_summary_lbl = ttk.Label(c3.content, text="", style="Card.TLabel", justify="left", wraplength=680)
        self.reliance_summary_lbl.pack(anchor="w")

    def _build_raw_tab(self) -> None:
        frm = ttk.Frame(self.nb, style="Card.TFrame", padding=8)
        self.nb.add(frm, text="全字段 (Raw)")
        bar = ttk.Frame(frm, style="Card.TFrame")
        bar.pack(fill="x", pady=(0, 6))
        ttk.Label(bar, text="过滤字段:", style="Muted.TLabel").pack(side="left")
        ttk.Entry(bar, textvariable=self._raw_q).pack(side="left", fill="x", expand=True, padx=(6, 8))
        ttk.Button(bar, text="编辑选中字段…", style="Small.TButton", command=self._edit_raw_field).pack(side="right")

        rwrap = ScrolledTreeview(frm, columns=("ftype", "val", "hint"), show="tree headings", selectmode="browse")
        rwrap.pack(fill="both", expand=True)
        self.raw_tree = rwrap.tree
        self.raw_tree.heading("#0", text="字段名", anchor="w")
        self.raw_tree.heading("ftype", text="类型", anchor="w")
        self.raw_tree.heading("val", text="当前值", anchor="w")
        self.raw_tree.heading("hint", text="中文名称 / 效果说明", anchor="w")
        self.raw_tree.column("#0", width=155)
        self.raw_tree.column("ftype", width=72, stretch=False)
        self.raw_tree.column("val", width=220)
        self.raw_tree.column("hint", width=280)
        self.raw_tree.tag_configure("changed", foreground=self.p["modified"])
        self.raw_tree.bind("<Double-1>", lambda _e: self._edit_raw_field())

    # ------------------------------------------------------------------ Population & Refresh
    def _refresh_combobox_catalogs(self) -> None:
        if not self.session:
            return
        self._job_combo.configure(
            values=[f"{jid} — {self.session.job_name(jid)}" for jid in self.session.all_job_ids()]
        )
        self._refresh_glid_combobox()
        cat = self.session.available_model_catalog()
        self._model_owner_pids = self.session.model_owner_pids()
        self._model_hints = {
            bucket: {
                code: "/".join(dict.fromkeys(pname for _pid, pname, _fid in entries))
                for code, entries in mp_dict.items()
            }
            for bucket, mp_dict in self._model_owner_pids.items()
        }

        def _fmt(bucket: str, items: list[str]) -> list[str]:
            hmap = self._model_hints.get(bucket, {})
            return [f"{k} — {hmap[k]}" if k in hmap else k for k in items]

        self._body_combo.configure(values=_fmt("body", cat["bodies"]))
        self._head_combo.configure(values=_fmt("head", cat["heads"]))
        self._hair_combo.configure(values=_fmt("hair", cat["hairs"]))
        self._voice_combo.configure(values=_fmt("voice", cat["voices"]))
        self._face_combo.configure(values=_fmt("face", cat["faces"]))

    def _refresh_glid_combobox(self) -> None:
        if not self.session:
            return
        glids = self.session.all_growth_list_ids()
        if hasattr(self, "_glid_combo"):
            self._glid_combo.configure(values=glids)
        if hasattr(self, "_growth_glid_combo"):
            self._growth_glid_combo.configure(values=glids)

    def _schedule_refresh(self) -> None:
        if self._suppress_trace:
            return
        if self._search_after_id is not None:
            self.after_cancel(self._search_after_id)
        self._search_after_id = self.after(120, self._refresh_person_list)

    def _refresh_person_list(self, keep_pid: str | None = None) -> None:
        if self._search_after_id is not None:
            try:
                self.after_cancel(self._search_after_id)
            except tk.TclError:
                pass
            self._search_after_id = None
        if self._thumb_hydrate_after_id is not None:
            try:
                self.after_cancel(self._thumb_hydrate_after_id)
            except tk.TclError:
                pass
            self._thumb_hydrate_after_id = None
        self._thumb_hydrate_queue.clear()
        if not self.session:
            return
        entries = self.session.person_picker_entries(self._filter_cat.get(), self._search_var.get())
        fid_map = self.session.person_fid_map()
        self.person_tree.delete(*self.person_tree.get_children())
        pending: list[tuple[str, str, str]] = []
        for idx, ent in enumerate(entries):
            pid = ent["pid"]
            st = ent["status"]
            tag = "edited" if st.unsaved else (st.origin_status if st.origin_status != "vanilla" else "")
            st_lbl = "未保存" if st.unsaved else (
                "新增" if st.origin_status == "mod_added" else ("修改" if st.origin_status == "mod_modified" else "原版")
            )
            fid_real = fid_map.get(pid) or f"FID_{pid.removeprefix('PID_')}"
            thumb = self._tree_thumb_refs.get((pid, fid_real))
            if thumb is None and idx < 28:
                thumb = self._load_tree_thumb(pid, ent["name"], fid_real)
            elif thumb is None:
                pending.append((pid, ent["name"], fid_real))
            kw: dict[str, Any] = {
                "iid": pid,
                "text": f" {ent['name']}" if thumb is not None else ent["name"],
                "values": (ent["job_name"], ent["serial"] if ent["serial"] else "-", st_lbl, pid),
                "tags": (tag,) if tag else (),
            }
            if thumb is not None:
                kw["image"] = thumb
            self.person_tree.insert("", "end", **kw)
        self._count_lbl.configure(text=f"显示 {len(entries)} 名")
        target = keep_pid or self._cur_pid
        if target and self.person_tree.exists(target):
            self.person_tree.selection_set(target)
            self.person_tree.see(target)
        if pending:
            self._thumb_hydrate_queue = pending
            self._thumb_hydrate_after_id = self.after(16, self._hydrate_tree_thumbs_step)

    def _load_tree_thumb(self, pid: str, name_zh: str, fid_key: str) -> tk.PhotoImage | None:
        fallback_fid = self.session.resolve_face_arc_fallback_fid(pid, fid_key) if self.session else ""
        cache_key = (pid, fid_key)
        if cache_key in self._tree_thumb_refs:
            return self._tree_thumb_refs[cache_key]
        img = self.asset_resolver.load_unit_thumb_tk(
            pid=pid,
            fid_key=fid_key,
            fallback_fid=fallback_fid,
            name_zh=name_zh,
            size=20,
            prefer_game_arc=True,
        )
        if img is not None:
            self._tree_thumb_refs[cache_key] = img
        return img

    def _hydrate_tree_thumbs_step(self) -> None:
        self._thumb_hydrate_after_id = None
        if not self.session or not self._thumb_hydrate_queue:
            return
        batch = self._thumb_hydrate_queue[:24]
        del self._thumb_hydrate_queue[:24]
        for pid, name_zh, fid_key in batch:
            if not self.person_tree.exists(pid):
                continue
            thumb = self._load_tree_thumb(pid, name_zh, fid_key)
            if thumb is not None:
                try:
                    self.person_tree.item(pid, image=thumb, text=f" {name_zh}")
                except tk.TclError:
                    pass
        if self._thumb_hydrate_queue:
            self._thumb_hydrate_after_id = self.after(16, self._hydrate_tree_thumbs_step)

    def _on_person_select(self, _e: tk.Event) -> None:
        sel = self.person_tree.selection()
        if not sel:
            return
        pid = sel[0]
        if pid != self._cur_pid:
            self._cur_pid = pid
            self._populate_person_form(pid)

    def _populate_person_form(self, pid: str) -> None:
        if not self.session:
            return
        row = self.session.find_person_row(pid)
        if row is None:
            return
        cname = self.session.person_name(pid)
        st = self.session.person_status(pid)
        self.title_lbl.configure(text=f"{cname} — {pid} [{'原版' if st.origin_status == 'vanilla' else st.origin_status}]")
        self._name_zh_var.set(cname)

        self._suppress_auto_sync = True
        try:
            for k, var in self.p_vars.items():
                val = row.values.get(k, "")
                if isinstance(val, list):
                    var.set(", ".join(str(x) for x in val))
                else:
                    var.set("" if val is None else str(val))
        finally:
            self._suppress_auto_sync = False

        h64 = ma.fnv1_64(pid)
        self._hash_info_lbl.configure(
            text=f"PID FNV-1: 64bit=0x{h64:016X} · 存档低32位=0x{h64 & 0xFFFFFFFF:08X} · 番号={row.values.get('通し番号', 0)}"
        )

        # Appearance & Spine
        asum = self.session.linked_asset_summary(pid)
        self._cur_fid_key = asum["fid_key"]
        self._cur_fallback_fid = asum["fallback_fid"]
        self._cur_anchors = {
            "EyeLevel": asum["eye_level"],
            "EyeCenter": asum["eye_center"],
            "FaceCenter": asum["face_center"],
        }
        self._suppress_preview_trace = True
        try:
            self._avar("体モデル").set(asum["body_model"])
            self._avar("頭モデル").set(asum["head_model"])
            self._avar("髪モデル").set(asum["hair_model"])
            self._avar("ボイス").set(asum["voice"])
            self._avar("フェイス").set(asum["face_id"])
            self._avar("表情アニメ").set(asum["face_anime"])
            self._avar("全身").set(f"{asum['body_scale']:.3g}")
            self._avar("頭").set(f"{asum['head_scale']:.3g}")
            for ck, key_name in (
                ("肌カラー", "skin_color"),
                ("髪カラー", "hair_color"),
                ("目基本色", "eye_color"),
                ("マスク０", "mask0"),
                ("マスク１", "mask1"),
                ("マスク２", "mask2"),
            ):
                self._avar(ck).set(pc.format_rgba_hex(asum[key_name]))
        finally:
            self._suppress_preview_trace = False
        self._refresh_all_color_swatches()
        self._face_expr_var.set("Face1")
        self._loaded_asset_fields = {
            ak: self._avar(ak).get().split(" — ", 1)[0].strip()
            for ak in (
                "体モデル", "頭モデル", "髪モデル", "表情アニメ", "全身", "頭",
                "肌カラー", "髪カラー", "目基本色", "マスク０", "マスク１", "マスク２",
                "ボイス", "フェイス",
            )
        }
        if asum["spine_dir"]:
            tag = "（待保存）" if asum["spine_staged"] else "（已在 Mod 中）"
            self._spine_status_lbl.configure(text=f"Spine 立绘{tag}: {asum['spine_dir']}")
        else:
            self._spine_status_lbl.configure(text="Spine 立绘: 未配置独立目录（使用游戏原版或无）")

        for k in self._item_skill_previews:
            self._refresh_single_token_preview(k)

        # Learnset groups
        lids = list(row.values.get("技能習得") or [])
        self._lid_combo.configure(values=lids)
        if lids:
            preferred = next((x for x in lids if x != "LID_汎用"), lids[0])
            self._cur_lid_var.set(preferred)
        else:
            self._cur_lid_var.set("")
        self._refresh_learnset_tree()

        # Profile & Roster
        prf = self.session.find_profile_row(pid)
        self._loaded_profile_id = prf.key if prf is not None else ""
        for k, var in self.prf_vars.items():
            var.set(str(prf.values.get(k, "")) if prf else "")
        if prf:
            self._roster_vars["肩書"].set(self.session.msg_text("roster", str(prf.values.get("肩書", ""))))
            self._roster_vars["趣味"].set(self.session.msg_text("roster", str(prf.values.get("趣味", ""))))
            self._roster_vars["好きなもの"].set(self.session.msg_text("roster", str(prf.values.get("好きなもの", ""))))
            self._roster_vars["嫌いなもの"].set(self.session.msg_text("roster", str(prf.values.get("嫌いなもの", ""))))
            careers = prf.values.get("経歴") or []
            self._roster_vars["経歴1"].set(self.session.msg_text("roster", str(careers[0])) if careers else "")
        else:
            for var in self._roster_vars.values():
                var.set("")

        # Costume restrictions
        self._refresh_costume_tree(pid)

        # Reliance summary
        rid = str(row.values.get("支援関係", ""))
        mat = self.session.reliance_matrix_table()
        convs = self.session.find_support_conversations(pid)
        conv_partners = sorted({
            (r.values.get("対象２") if r.values.get("対象１") == pid else r.values.get("対象１"))
            for r in convs
        })
        partner_disp = [f"{self.session.person_name(p)} ({p})" for p in conv_partners if p]
        self.reliance_summary_lbl.configure(
            text=(
                f"支援关系 ID: {rid or '无'} · 支援一覧矩阵维度: {len(mat.rows)} x {len(mat.rows)}\n"
                f"已有支援对话条数: {len(convs)} 条 · 涉及对象: {', '.join(partner_disp) or '无'}"
            )
        )

        # Raw fields cache
        self._refresh_raw_cache_for_current()
        self._refresh_identity_hints()
        self._refresh_asset_hints()
        self._refresh_visual_previews()
        self._refresh_default_job_trees()
        self._sync_auto_skill_checks_from_var()
        self._refresh_growth_list_tree()

    def _refresh_identity_hints(self) -> None:
        if not self.session or not hasattr(self, "_identity_hint_lbl"):
            return
        bits: list[str] = []
        jid = self._pvar("兵種").get().split(" — ", 1)[0].strip()
        if jid:
            bits.append(f"兵种: {self.session.job_name(jid)}")
        bid = self._pvar("所属").get().split(" — ", 1)[0].strip()
        if bid:
            bits.append(f"所属: {self.session.clan_name(bid)}")
        glid = self._pvar("成長リスト").get().strip()
        if glid:
            bits.append(self.session.describe_growth_list(glid))
        self._identity_hint_lbl.configure(text=" · ".join(bits))

    def _refresh_asset_hints(self) -> None:
        if not self.session or not hasattr(self, "_asset_hint_lbl"):
            return
        hints_map = getattr(self, "_model_hints", None) or self.session.model_owner_hints()
        bits: list[str] = []
        for ak, bucket, lbl in (
            ("体モデル", "body", "体"),
            ("頭モデル", "head", "头"),
            ("髪モデル", "hair", "发"),
            ("ボイス", "voice", "语音"),
            ("フェイス", "face", "立绘"),
        ):
            code = self._avar(ak).get().split(" — ", 1)[0].strip()
            if code and code in hints_map.get(bucket, {}):
                bits.append(f"{lbl}: {hints_map[bucket][code]}")
        self._asset_hint_lbl.configure(text=("参考原型角色 — " + " · ".join(bits)) if bits else "")

    # ------------------------------------------------------------------ Visual Asset Previews & Color Swatches
    def _make_color_picker_widget(self, parent: tk.Misc, key: str) -> ttk.Frame:
        wrap = ttk.Frame(parent, style="Card.TFrame")
        sw = tk.Canvas(
            wrap,
            width=28,
            height=20,
            bg=self.p["canvas_bg"],
            highlightthickness=1,
            highlightbackground=self.p["border"],
            bd=0,
            cursor="hand2",
        )
        sw.pack(side="left", padx=(0, 6))
        sw.bind("<Button-1>", lambda _e, k=key: self._pick_color_swatch(k))
        self._color_swatches[key] = sw
        var = self._avar(key)
        ttk.Entry(wrap, textvariable=var).pack(side="left", fill="x", expand=True)
        var.trace_add("write", lambda *_a, k=key: self._update_color_swatch(k))
        return wrap

    def _update_color_swatch(self, key: str) -> None:
        sw = self._color_swatches.get(key)
        if sw is None:
            return
        sw.delete("all")
        raw = self._avar(key).get().strip()
        try:
            u = pc.parse_rgba_hex(raw) if raw else 0
        except ValueError:
            sw.configure(bg=self.p["canvas_bg"], highlightbackground=self.p["danger"])
            sw.create_text(14, 10, text="?", fill=self.p["danger"], font=("Helvetica", 10, "bold"))
            return
        sw.configure(highlightbackground=self.p["border"])
        if u == 0:
            sw.configure(bg=self.p["canvas_bg"])
            sw.create_line(2, 18, 26, 2, fill=self.p["faint"], width=1)
            return
        rgb_hex = pc.abgr_u32_to_rgb_hex(u)
        sw.configure(bg=rgb_hex)

    def _refresh_all_color_swatches(self) -> None:
        for k in self._color_swatches:
            self._update_color_swatch(k)

    def _pick_color_swatch(self, key: str) -> None:
        raw = self._avar(key).get().strip()
        try:
            cur_u = pc.parse_rgba_hex(raw) if raw else 0
        except ValueError:
            cur_u = 0
        r, g, b, a = pc.abgr_u32_to_rgba(cur_u)
        init_hex = f"#{r:02X}{g:02X}{b:02X}" if cur_u else "#FFFFFF"
        rgb, hex_str = colorchooser.askcolor(color=init_hex, title=f"选择颜色 ({key})", parent=self)
        if not rgb or not hex_str:
            return
        nr, ng, nb = int(round(rgb[0])), int(round(rgb[1])), int(round(rgb[2]))
        na = a if cur_u != 0 and a > 0 else 255
        self._avar(key).set(pc.format_rgba_hex(pc.rgba_to_abgr_u32(nr, ng, nb, na)))

    def _on_asset_field_changed(self, key: str) -> None:
        self._refresh_asset_hints()
        if self._suppress_preview_trace or not self.session:
            return
        if key in ("体モデル", "頭モデル", "髪モデル"):
            self._render_model_prototypes()
        elif key == "フェイス":
            self._render_spine_preview()

    def _update_asset_source_bar(self) -> None:
        if not hasattr(self, "_asset_src_lbl"):
            return
        summary = self.asset_resolver.source_status_summary()
        self._asset_src_lbl.configure(text=f"素材源: {summary}")
        if hasattr(self, "_clear_romfs_btn"):
            state = "normal" if self.asset_resolver.romfs_root is not None else "disabled"
            self._clear_romfs_btn.configure(state=state)

    def _pick_romfs_dir(self) -> None:
        picked = filedialog.askdirectory(
            title="选择游戏完整 RomFS 目录（含 Layout/Textures、UI/Face 等）",
            parent=self,
        )
        if not picked:
            return
        self.set_romfs_dir(Path(picked))
        self._set_status(f"已设置素材 RomFS: {picked}")

    def _clear_romfs_dir(self) -> None:
        self.set_romfs_dir(None)
        self._set_status("已清除自定义游戏 RomFS 路径")

    def _select_face_expr(self, expr_stem: str) -> None:
        self._face_expr_var.set(expr_stem)
        self._render_face_preview()

    def _draw_checkerboard(self, canvas: tk.Canvas, w: int, h: int, cell: int = 12) -> None:
        canvas.delete("all")
        is_light = self.p["bg"].lower().startswith(("#f", "#e", "#d"))
        c1 = "#eef2f8" if is_light else "#232936"
        c2 = "#ffffff" if is_light else "#2b3242"
        canvas.create_rectangle(0, 0, w, h, fill=c1, outline="")
        for y in range(0, h, cell):
            row_odd = (y // cell) & 1
            for x in range(cell if row_odd else 0, w, cell * 2):
                canvas.create_rectangle(x, y, min(w, x + cell), min(h, y + cell), fill=c2, outline="")

    def _result_to_tk(self, res: ga.AssetImageResult, max_w: int, max_h: int) -> tk.PhotoImage | None:
        if res.pil_image is not None:
            return ga.pil_to_tk_photo(res.pil_image, max_w, max_h)
        if res.png_path is not None:
            return ga.png_file_to_tk_photo(res.png_path, max_w, max_h)
        return None

    def _refresh_visual_previews(self) -> None:
        if not self.session or not self._cur_pid:
            return
        self._update_asset_source_bar()
        self._render_face_preview()
        self._render_spine_preview()
        self._render_model_prototypes()

    def _render_face_preview(self) -> None:
        if not self.session or not self._cur_pid or not hasattr(self, "_face_canvas"):
            return
        pid = self._cur_pid
        cname = self.session.person_name(pid)
        fid = self._cur_fid_key
        fb_fid = self._cur_fallback_fid

        avail = self.asset_resolver.available_face_expressions(fid, fallback_fid=fb_fid)
        avail_stems = {s for s, _lbl in avail}
        cur_expr = self._face_expr_var.get()
        if avail_stems and cur_expr not in avail_stems:
            cur_expr = avail[0][0]
            self._face_expr_var.set(cur_expr)

        for stem, btn in self._expr_buttons.items():
            enabled = stem in avail_stems
            btn.configure(
                state="normal" if enabled else "disabled",
                style="Accent.TButton" if (enabled and stem == cur_expr) else "Small.TButton",
            )

        res = self.asset_resolver.load_face_portrait(
            fid, expr=cur_expr, pid=pid, name_zh=cname, fallback_fid=fb_fid
        )
        cw, ch = 184, 184
        self._draw_checkerboard(self._face_canvas, cw, ch)
        if res is not None:
            photo = self._result_to_tk(res, cw - 8, ch - 8)
            self._face_preview_photo = photo
            if photo is not None:
                self._face_canvas.create_image(cw // 2, ch // 2, image=photo, anchor="center")
            self._face_meta_lbl.configure(
                text=f"{res.width}×{res.height} · {res.format_str}\n{res.source_label} ({res.note})"
            )
            # Also sync right-header 44x44 avatar
            hdr_photo = self._result_to_tk(res, 44, 44)
            self._header_avatar_photo = hdr_photo
            if hdr_photo is not None:
                self._header_avatar_lbl.configure(image=hdr_photo, text="", width=46, height=46)
            else:
                self._header_avatar_lbl.configure(image="", text=cname[:1] or "?", width=5, height=2)
        else:
            self._face_preview_photo = None
            self._header_avatar_photo = None
            self._header_avatar_lbl.configure(image="", text=cname[:1] or "?", width=5, height=2)
            hint = f"未找到 {fid or pid}\n半身像资源"
            if not ga.can_decode_bntx():
                hint += f"\n(缺少 {', '.join(ga.missing_decode_deps())})"
            self._face_canvas.create_text(cw // 2, ch // 2, text=hint, fill=self.p["muted"], justify="center")
            self._face_meta_lbl.configure(text=f"无可用半身像 ({fid or '-'})")

    def _render_spine_preview(self) -> None:
        if not self.session or not self._cur_pid or not hasattr(self, "_spine_canvas"):
            return
        face_id = self._avar("フェイス").get().split(" — ", 1)[0].strip()
        cw, ch = 196, 184
        self._draw_checkerboard(self._spine_canvas, cw, ch)

        # Format anchor coordinate summary
        anc_bits: list[str] = []
        for ak, short_lbl in (("EyeLevel", "视线"), ("EyeCenter", "瞳心"), ("FaceCenter", "面心")):
            ax, ay = self._cur_anchors.get(ak, (-1.0, -1.0))
            if 0.0 <= ax <= 1.0 and 0.0 <= ay <= 1.0:
                anc_bits.append(f"{short_lbl}({ax:.2f},{ay:.2f})")
        if hasattr(self, "_anchor_info_lbl"):
            self._anchor_info_lbl.configure(
                text=("容姿锚点: " + " · ".join(anc_bits)) if anc_bits else "容姿锚点: 未定义"
            )

        if not face_id or face_id == "NoFace":
            self._spine_preview_photo = None
            self._spine_canvas.create_text(cw // 2, ch // 2, text="未配置 2D 立绘\n(フェイス = NoFace)", fill=self.p["muted"], justify="center")
            self._spine_meta_lbl.configure(text="无 Spine 立绘配置")
            return

        if not ga.can_decode_bntx():
            self._spine_preview_photo = None
            deps = ", ".join(ga.missing_decode_deps())
            self._spine_canvas.create_text(
                cw // 2, ch // 2,
                text=f"需要安装解码库:\npip install {deps}",
                fill=self.p["muted"], justify="center",
            )
            self._spine_meta_lbl.configure(text=f"フェイス={face_id} (缺少 {deps})")
            return

        try:
            res = self.asset_resolver.load_spine_portrait(face_id)
        except Exception as exc:
            self._spine_preview_photo = None
            self._spine_canvas.create_text(cw // 2, ch // 2, text=f"立绘解码失败:\n{exc}", fill=self.p["danger"], justify="center", width=cw - 16)
            self._spine_meta_lbl.configure(text=f"解码失败: {face_id}")
            return

        if res is None:
            self._spine_preview_photo = None
            prefix = face_id.partition("_")[0]
            self._spine_canvas.create_text(
                cw // 2,
                ch // 2,
                text=f"未找到 UI/Face/{prefix}/\n可点击「指定游戏 RomFS」\n或「导入…」加载立绘",
                fill=self.p["muted"],
                justify="center",
            )
            self._spine_meta_lbl.configure(text=f"フェイス={face_id} · 本地无 .bntx")
            return

        photo = self._result_to_tk(res, cw - 8, ch - 8)
        self._spine_preview_photo = photo
        if photo is not None:
            dw, dh = photo.width(), photo.height()
            ox = (cw - dw) // 2
            oy = (ch - dh) // 2
            self._spine_canvas.create_image(cw // 2, ch // 2, image=photo, anchor="center")
            if self._show_anchors_var.get() and not res.is_atlas_sheet:
                anchor_styles = (
                    ("EyeLevel", "#00b4d8", "EyeL"),
                    ("EyeCenter", "#2ec4b6", "EyeC"),
                    ("FaceCenter", "#ff9f1c", "Face"),
                )
                for ak, color, tag_txt in anchor_styles:
                    ax, ay = self._cur_anchors.get(ak, (-1.0, -1.0))
                    if 0.0 <= ax <= 1.0 and 0.0 <= ay <= 1.0:
                        px = ox + ax * dw
                        py = oy + ay * dh
                        self._spine_canvas.create_line(px - 8, py, px + 8, py, fill=color, width=2)
                        self._spine_canvas.create_line(px, py - 8, px, py + 8, fill=color, width=2)
                        self._spine_canvas.create_text(
                            px + 10, py - 6, text=tag_txt, fill=color, anchor="w", font=("Helvetica", 9, "bold")
                        )
        meta_line = f"{res.width}×{res.height} · {res.format_str}"
        if res.note:
            meta_line += f"\n{res.source_label} · {res.note}"
        else:
            meta_line += f"\n{res.source_label}"
        self._spine_meta_lbl.configure(text=meta_line)

    def _render_model_prototypes(self) -> None:
        if not self.session or not self._proto_widgets:
            return
        for ak, bucket, role_lbl in (("体モデル", "body", "体模"), ("頭モデル", "head", "头模"), ("髪モデル", "hair", "发模")):
            img_lbl, code_lbl, own_lbl = self._proto_widgets[ak]
            code = self._avar(ak).get().split(" — ", 1)[0].strip()
            code_lbl.configure(text=f"{role_lbl}: {code or '未设置'}")
            owners = self._model_owner_pids.get(bucket, {}).get(code, []) if code else []
            if owners:
                names = "/".join(dict.fromkeys(pname for _p, pname, _f in owners))
                own_lbl.configure(text=f"原型: {names}")
                rep_pid, rep_name, rep_fid = owners[0]
                thumb = self.asset_resolver.load_unit_thumb_tk(
                    pid=rep_pid,
                    fid_key=rep_fid,
                    name_zh=rep_name,
                    size=40,
                    prefer_game_arc=True,
                )
                self._proto_photos[ak] = thumb
                if thumb is not None:
                    img_lbl.configure(image=thumb, text="", width=42, height=42)
                else:
                    img_lbl.configure(image="", text=rep_name[:2] or role_lbl, width=5, height=2)
            else:
                own_lbl.configure(text="原型: 无匹配角色" if code else "原型: -")
                self._proto_photos[ak] = None
                img_lbl.configure(image="", text=role_lbl, width=5, height=2)

    def _refresh_single_token_preview(self, field_name: str) -> None:
        if not self.session or field_name not in self._item_skill_previews:
            return
        kind, lbl = self._item_skill_previews[field_name]
        raw = self._pvar(field_name).get().strip()
        if not raw:
            lbl.configure(text="")
            return
        tokens = [t.strip() for t in raw.replace("，", ",").split(",") if t.strip()]
        lines: list[str] = []
        for tok in tokens:
            if kind == "item":
                d = self.session.describe_item(tok)
                lines.append(f"• {d['name']} ({tok}) — {d['summary']}")
            elif kind == "skill":
                d = self.session.describe_skill(tok)
                if d:
                    lines.append(f"• {d['name']} ({tok})：{d['summary']}")
                else:
                    lines.append(f"• {self.session.skill_name(tok)} ({tok})")
            else:
                lines.append(f"• {self.session.describe_learnset_group(tok)}")
        lbl.configure(text="\n".join(lines))

    def _refresh_costume_tree(self, pid: str) -> None:
        if not self.session or not hasattr(self, "costume_tree"):
            return
        self.costume_tree.delete(*self.costume_tree.get_children())
        for r_idx, cr in self.session.find_costume_restrictions(pid):
            jid = str(cr.values.get("禁止兵種", ""))
            sid = str(cr.values.get("禁止スキル", ""))
            j_disp = f"{self.session.job_name(jid)} ({jid})" if jid else "-"
            if sid:
                sdesc = self.session.describe_skill(sid)
                s_disp = f"{sdesc['name']} ({sid})" if sdesc else f"{self.session.skill_name(sid)} ({sid})"
                eff_disp = sdesc["summary"] if sdesc else ""
            else:
                s_disp, eff_disp = "-", ""
            self.costume_tree.insert("", "end", iid=str(r_idx), values=(j_disp, s_disp, eff_disp))

    def _refresh_learnset_tree(self) -> None:
        self.learn_tree.delete(*self.learn_tree.get_children())
        if not self.session:
            return
        lid = self._cur_lid_var.get().strip()
        if not lid:
            return
        grp = next((g for g in self.session.growth_learn_table().groups if g.name == lid), None)
        if grp is None:
            return
        for idx, r in enumerate(grp.rows):
            sid = str(r.values.get("スキル", ""))
            pt = int(r.values.get("技能タイプ", 0))
            desc = self.session.describe_skill(sid)
            sname = desc["name"] if desc else self.session.skill_name(sid)
            seff = desc["summary"] if desc else ""
            self.learn_tree.insert(
                "",
                "end",
                iid=str(idx),
                values=(
                    r.values.get("レベル", 0),
                    pc.PROFICIENCY_TYPE_LABELS.get(pt, str(pt)),
                    r.values.get("技能レベル", 0),
                    sname,
                    seff,
                    sid,
                ),
            )

    def _filter_raw_fields(self) -> None:
        q = self._raw_q.get().strip().lower()
        self.raw_tree.delete(*self.raw_tree.get_children())
        for fname, ftype, val_str, hint, changed in self._raw_cache:
            if q and q not in fname.lower() and q not in val_str.lower() and q not in hint.lower():
                continue
            self.raw_tree.insert(
                "",
                "end",
                iid=fname,
                text=fname,
                values=(ftype, val_str, hint),
                tags=("changed",) if changed else (),
            )

    def _update_dirty_lbl(self) -> None:
        if not self.session:
            self.dirty_lbl.configure(text="未加载")
            return
        items = self.session.unsaved_summary()
        self.dirty_lbl.configure(text=("待保存: " + ", ".join(items)) if items else "已同步 / 无未保存改动")

    # ------------------------------------------------------------------ Actions
    def _assign_free_serial(self) -> None:
        if not self.session:
            return
        slots = ma.available_serial_slots(self.session.cur_bins["person"])
        if not slots:
            messagebox.showwarning("无可用空位", "Person.通し番号 已无空闲槽位", parent=self)
            return
        self._pvar("通し番号").set(str(slots[0]))
        if self._cur_pid and not self._pvar("支援関係").get().strip():
            self._pvar("支援関係").set(f"RID_{self._cur_pid.removeprefix('PID_')}")

    def _import_spine_dir(self) -> None:
        if not self.session or not self._cur_pid:
            return
        cur_face_id = self._avar("フェイス").get().split(" — ", 1)[0].strip().partition("_")[0]
        picked = filedialog.askdirectory(
            title=f"选择 Spine 立绘目录 (含 <前缀>.skel/.atlas/.bntx/.spdb，当前: {cur_face_id or '未设置'})",
            parent=self,
        )
        if not picked:
            return
        picked_path = Path(picked)
        bundle_face_id = self.session.detect_spine_dir_face_id(picked_path)
        sharers = [p for p in self.session.find_persons_using_face_prefix(bundle_face_id) if p != self._cur_pid]
        allow_shared = False
        if sharers:
            sample_names = "、".join(f"{self.session.person_name(p)}({p})" for p in sharers[:5])
            more = f" 等共 {len(sharers)} 名角色" if len(sharers) > 5 else f"（共 {len(sharers)} 名）"
            clean_suffix = self._cur_pid.removeprefix("PID_").replace("_", "")
            suggested = f"{clean_suffix}Port"
            ok = messagebox.askyesno(
                "检测到共享 Spine 立绘前缀",
                f"所选立绘目录前缀「{bundle_face_id}」正被其他角色共享：\n{sample_names}{more}。\n\n"
                f"因 .atlas.zst 内部绑定了前缀名，直接导入将同时替换上述全部角色的立绘。\n"
                f"• 如需「仅替换当前角色」，请点「否」并使用独立前缀（如 {suggested}）导出 Spine 目录后再导入；\n"
                f"• 如确需「替换全部共享角色」，请点「是」继续。",
                default="no",
                parent=self,
            )
            if not ok:
                return
            allow_shared = True
        try:
            info = self.session.import_spine_portrait_for_person(
                self._cur_pid,
                picked_path,
                face_id=bundle_face_id,
                allow_shared_overwrite=allow_shared,
            )
            self.asset_resolver.update_staged_portraits(self.session.staged_portraits)
            asum = self.session.linked_asset_summary(self._cur_pid)
            self._cur_fallback_fid = asum["fallback_fid"]
            new_face_val = asum["face_id"] or bundle_face_id
            self._avar("フェイス").set(new_face_val)
            self._loaded_asset_fields["フェイス"] = new_face_val
            self._refresh_person_list(keep_pid=self._cur_pid)
            self._refresh_visual_previews()
            self._update_dirty_lbl()
            self._set_status(f"已校验并暂存 Spine 立绘 {bundle_face_id} (Spine {info['spine_version']})")
        except Exception as exc:
            messagebox.showerror("Spine 立绘导入失败", str(exc), parent=self)

    def _append_picker_token(self, field_name: str, kind: str) -> None:
        if not self.session:
            return
        cur_txt = self._pvar(field_name).get().strip()
        picked: str | None = None
        if kind == "item":
            entries = self.session.item_picker_entries()
            dlg = ItemPickerDialog(self, f"选择 {field_name}", entries, self.p)
            self.wait_window(dlg)
            picked = dlg.result
        else:
            skills = self.session.skill_picker_entries()
            dlg = SkillPickerDialog(self, f"选择 {field_name}", skills, self.p)
            self.wait_window(dlg)
            picked = dlg.result
        if picked:
            tokens = [t.strip() for t in cur_txt.split(",") if t.strip()]
            tokens.append(picked)
            self._pvar(field_name).set(", ".join(tokens))

    def _add_learnset_row(self) -> None:
        if not self.session:
            return
        lid = self._cur_lid_var.get().strip()
        if not lid:
            messagebox.showinfo("提示", "当前角色未关联技能学习分组 (LID_*)", parent=self)
            return
        skills = self.session.skill_picker_entries()
        dlg = SkillPickerDialog(self, f"为 {lid} 添加习得技能", skills, self.p)
        self.wait_window(dlg)
        if not dlg.result:
            return
        lvl = simpledialog.askinteger("习得等级", "请输入习得等级 (1~99):", initialvalue=1, minvalue=1, maxvalue=99, parent=self)
        if lvl is None:
            return
        self.session.add_learnset_entry(lid, level=lvl, prof_type=0, prof_level=0, skill_id=dlg.result)
        self._refresh_learnset_tree()
        self._update_dirty_lbl()

    def _remove_learnset_row(self) -> None:
        if not self.session:
            return
        sel = self.learn_tree.selection()
        lid = self._cur_lid_var.get().strip()
        if not sel or not lid:
            return
        self.session.remove_learnset_entry(lid, int(sel[0]))
        self._refresh_learnset_tree()
        self._update_dirty_lbl()

    # ------------------------------------------------------------------ Class & Auto-Growth Helpers

    def _jump_to_growth_tab(self) -> None:
        if hasattr(self, "_class_growth_tab"):
            self.nb.select(self._class_growth_tab)

    def _pick_start_job(self) -> None:
        if not self.session:
            return
        cur = self._pvar("兵種").get().split(" — ", 1)[0].strip()
        dlg = JobPickerDialog(
            self,
            "选择初始兵种 (兵種)",
            self.session.job_picker_entries(),
            self.p,
            initial_value=cur or None,
            show_dismount_option=False,
        )
        self.wait_window(dlg)
        if dlg.result is not None:
            self._pvar("兵種").set(dlg.result)

    @staticmethod
    def _parse_token_list(raw: str) -> list[str]:
        return [t.strip() for t in raw.replace("，", ",").split(",") if t.strip()]

    def _job_list_for_slot(self, slot: str) -> list[str]:
        fld = "前期デフォルト兵種" if slot == "pre" else "後期デフォルト兵種"
        return self._parse_token_list(self._pvar(fld).get())

    def _commit_job_list_slot(self, slot: str, jobs: list[str]) -> None:
        if not self.session or not self._cur_pid:
            return
        kw = {"pre_jobs": jobs} if slot == "pre" else {"post_jobs": jobs}
        res = self.session.update_person_default_jobs(self._cur_pid, **kw)
        fld = "前期デフォルト兵種" if slot == "pre" else "後期デフォルト兵種"
        updated = res["pre"] if slot == "pre" else res["post"]
        self._suppress_auto_sync = True
        try:
            self._pvar(fld).set(", ".join(updated))
        finally:
            self._suppress_auto_sync = False
        self._refresh_default_job_trees()
        self._refresh_raw_cache_for_current()
        self._refresh_person_list(keep_pid=self._cur_pid)
        self._update_dirty_lbl()

    def _refresh_default_job_trees(self) -> None:
        if not self.session or not hasattr(self, "pre_jobs_tree"):
            return
        for slot, tr in (("pre", self.pre_jobs_tree), ("post", self.post_jobs_tree)):
            tr.delete(*tr.get_children())
            for idx, jid in enumerate(self._job_list_for_slot(slot)):
                meta = self.session.job_meta(jid)
                rk = pc.JOB_RANK_LABELS.get(meta["rank"], str(meta["rank"]))
                sx = _SEX_LABELS.get(meta["sex"], str(meta["sex"]))
                tag = ("dismount",) if meta["is_dismount"] else ()
                tr.insert("", "end", iid=f"{slot}:{idx}", text=meta["name"], values=(rk, sx, jid), tags=tag)

    def _add_default_job(self, slot: str) -> None:
        if not self.session or not self._cur_pid:
            return
        dlg = JobPickerDialog(
            self,
            "添加前期默认兵种" if slot == "pre" else "添加后期默认兵种",
            self.session.job_picker_entries(),
            self.p,
            show_dismount_option=True,
        )
        self.wait_window(dlg)
        if not dlg.result:
            return
        cur = self._job_list_for_slot(slot)
        if dlg.result not in cur:
            cur.append(dlg.result)
        if dlg.include_dismount:
            dm = self.session.dismount_pair(dlg.result)
            if dm and dm not in cur:
                cur.append(dm)
        self._commit_job_list_slot(slot, cur)

    def _remove_default_job(self, slot: str) -> None:
        if not self.session or not self._cur_pid:
            return
        tr = self.pre_jobs_tree if slot == "pre" else self.post_jobs_tree
        sel = tr.selection()
        if not sel:
            return
        idx = int(sel[0].split(":", 1)[1])
        cur = self._job_list_for_slot(slot)
        if 0 <= idx < len(cur):
            cur.pop(idx)
            self._commit_job_list_slot(slot, cur)

    def _move_default_job(self, slot: str, delta: int) -> None:
        if not self.session or not self._cur_pid:
            return
        tr = self.pre_jobs_tree if slot == "pre" else self.post_jobs_tree
        sel = tr.selection()
        if not sel:
            return
        idx = int(sel[0].split(":", 1)[1])
        cur = self._job_list_for_slot(slot)
        nxt = idx + delta
        if not (0 <= idx < len(cur) and 0 <= nxt < len(cur)):
            return
        cur[idx], cur[nxt] = cur[nxt], cur[idx]
        self._commit_job_list_slot(slot, cur)
        new_iid = f"{slot}:{nxt}"
        if tr.exists(new_iid):
            tr.selection_set(new_iid)

    def _fill_default_job_dismounts(self, slot: str) -> None:
        if not self.session or not self._cur_pid:
            return
        cur = self._job_list_for_slot(slot)
        expanded = self.session.expand_jobs_with_dismounts(cur)
        self._commit_job_list_slot(slot, expanded)

    def _copy_pre_to_post_jobs(self) -> None:
        if not self.session or not self._cur_pid:
            return
        pre = self._job_list_for_slot("pre")
        post = self._job_list_for_slot("post")
        merged = list(dict.fromkeys(pre + post))
        self._commit_job_list_slot("post", merged)

    def _sync_default_jobs_from_growth(self) -> None:
        if not self.session or not self._cur_pid:
            return
        try:
            pre_lvl = int(self._sync_pre_lvl_var.get().strip() or "10")
            post_lvl = int(self._sync_post_lvl_var.get().strip() or "35")
        except ValueError:
            messagebox.showerror("等级格式错误", "前期/后期同步等级上限必须为整数", parent=self)
            return
        # Ensure current GLID & start job from form are synced to Person row first
        cur_glid = self._pvar("成長リスト").get().strip()
        cur_job = self._pvar("兵種").get().split(" — ", 1)[0].strip()
        self.session.update_person_row(self._cur_pid, {"成長リスト": cur_glid, "兵種": cur_job})
        res = self.session.sync_default_jobs_from_growth(
            self._cur_pid,
            pre_max_level=pre_lvl,
            post_max_level=post_lvl,
            include_dismount=bool(self._sync_inc_dismount_var.get()),
            include_start_job=bool(self._sync_inc_start_var.get()),
        )
        self._suppress_auto_sync = True
        try:
            self._pvar("前期デフォルト兵種").set(", ".join(res["pre"]))
            self._pvar("後期デフォルト兵種").set(", ".join(res["post"]))
        finally:
            self._suppress_auto_sync = False
        self._refresh_default_job_trees()
        self._refresh_raw_cache_for_current()
        self._refresh_person_list(keep_pid=self._cur_pid)
        self._update_dirty_lbl()
        self._set_status(f"已从 {cur_glid or '成长表'} 同步前/后期默认兵种")

    def _sync_auto_skill_checks_from_var(self) -> None:
        if not hasattr(self, "_auto_skill_mask_lbl") or not self._auto_skill_vars:
            return
        raw = self._pvar("自動成長適用技能").get().strip()
        try:
            mask = int(raw or "0")
        except ValueError:
            mask = 0
        for bit_idx, bvar in self._auto_skill_vars.items():
            want = bool((mask >> bit_idx) & 1)
            if bvar.get() != want:
                bvar.set(want)
        self._auto_skill_mask_lbl.configure(text=f"掩码: {mask} (0x{mask:04X})")

    def _on_auto_skill_check_toggle(self) -> None:
        if self._suppress_auto_sync:
            return
        mask = sum((1 << bit_idx) for bit_idx, bvar in self._auto_skill_vars.items() if bvar.get())
        self._pvar("自動成長適用技能").set(str(mask))
        self._auto_skill_mask_lbl.configure(text=f"掩码: {mask} (0x{mask:04X})")

    def _auto_check_skills_from_apt(self) -> None:
        mask = 0
        for bit_idx, field_key, _zh in pc.AUTO_GROWTH_SKILL_BITS:
            raw = self._pvar(field_key).get().strip()
            try:
                val = int(raw or "0")
            except ValueError:
                val = 0
            if val > 0:
                mask |= (1 << bit_idx)
        self._pvar("自動成長適用技能").set(str(mask))
        self._sync_auto_skill_checks_from_var()

    def _on_glid_var_changed(self) -> None:
        if self._suppress_auto_sync:
            return
        self._refresh_growth_list_tree()

    def _selected_growth_category(self) -> int | None:
        lbl = self._growth_cat_filter.get()
        for cid, clbl in pc.GROWTH_LIST_CATEGORY_LABELS.items():
            if clbl == lbl:
                return cid
        return None

    def _refresh_growth_list_tree(self) -> None:
        if not self.session or not hasattr(self, "growth_tree"):
            return
        self.growth_tree.delete(*self.growth_tree.get_children())
        glid = self._pvar("成長リスト").get().strip()
        if not glid:
            self._glid_owner_lbl.configure(text="当前角色未设置 成長リスト")
            self._growth_summary_lbl.configure(text="")
            return

        grp = self.session.find_growth_list_group(glid)
        owners = self.session.growth_list_owners(glid)
        st = self.session.growth_list_status(glid)
        st_lbl = {"vanilla": "原版", "mod_added": "Mod新增", "mod_modified": "Mod已改", "unsaved": "未保存改动", "missing": "不存在"}.get(st, st)
        if grp is None:
            self._glid_owner_lbl.configure(text=f"成长表 {glid} 尚不存在于 Growth.bin 中，可点击「新建/克隆独立 GLID…」创建")
            self._growth_summary_lbl.configure(text="")
            return

        owner_names = [f"{self.session.person_name(p)}({p})" for p in owners[:4]]
        more = f" 等共 {len(owners)} 名角色" if len(owners) > 4 else ""
        share_txt = "仅当前角色独享" if len(owners) <= 1 else f"由 {', '.join(owner_names)}{more} 共用（修改将同步生效；若需独立请点右侧克隆）"
        self._glid_owner_lbl.configure(text=f"状态: [{st_lbl}] · 归属: {share_txt}")
        self._growth_summary_lbl.configure(text=self.session.describe_growth_list(glid))

        cat_filter = self._selected_growth_category()
        steps = self.session.growth_list_steps(glid, category=cat_filter)
        for s in steps:
            cat = s["category"]
            cat_lbl = pc.GROWTH_LIST_CATEGORY_LABELS.get(cat, str(cat))
            iid = f"{cat}:{s['level']}"
            tag = ("cat0",) if cat == 0 else ("item",)
            self.growth_tree.insert(
                "",
                "end",
                iid=iid,
                values=(f"Lv.{s['level']}" if s["level"] != "80～" else "Lv.80～", cat_lbl, s["cname"], s["detail"], s["token"]),
                tags=tag,
            )

    def _clone_growth_list_dialog(self) -> None:
        if not self.session or not self._cur_pid:
            return
        cur_glid = self._pvar("成長リスト").get().strip() or "GLID_カイ"
        suffix = self._cur_pid.removeprefix("PID_")
        suggestion = f"GLID_{suffix}"
        if self.session.find_growth_list_group(suggestion) is not None:
            suggestion = f"{suggestion}_Custom"
        new_glid = simpledialog.askstring(
            "新建 / 克隆独立 成長リスト",
            f"基于 {cur_glid} 克隆为新的成长表 ID (GLID_*):",
            initialvalue=suggestion,
            parent=self,
        )
        if not new_glid:
            return
        try:
            grp = self.session.clone_growth_list_group(cur_glid, new_glid, assign_to_pid=self._cur_pid)
            self._refresh_glid_combobox()
            self._suppress_auto_sync = True
            try:
                self._pvar("成長リスト").set(grp.name)
            finally:
                self._suppress_auto_sync = False
            self._refresh_identity_hints()
            self._refresh_growth_list_tree()
            self._refresh_raw_cache_for_current()
            self._refresh_person_list(keep_pid=self._cur_pid)
            self._update_dirty_lbl()
            self._set_status(f"已为 {self._cur_pid} 创建并绑定独立成长表 {grp.name}")
        except Exception as exc:
            messagebox.showerror("创建成长表失败", str(exc), parent=self)

    def _revert_growth_list(self) -> None:
        if not self.session:
            return
        glid = self._pvar("成長リスト").get().strip()
        if not glid:
            return
        try:
            self.session.revert_growth_list_group(glid)
            self._refresh_glid_combobox()
            self._refresh_identity_hints()
            self._refresh_growth_list_tree()
            self._update_dirty_lbl()
            self._set_status(f"已还原成长表 {glid}")
        except Exception as exc:
            messagebox.showerror("还原成长表失败", str(exc), parent=self)

    def _add_growth_list_step(self) -> None:
        if not self.session:
            return
        glid = self._pvar("成長リスト").get().strip()
        if not glid:
            messagebox.showinfo("提示", "请先填写或克隆一个 成長リスト (GLID_*)", parent=self)
            return
        if self.session.find_growth_list_group(glid) is None:
            if not messagebox.askyesno("创建成长表", f"成长表 {glid} 尚不存在，是否先创建空白成长表？", parent=self):
                return
            self.session.ensure_growth_list_group(glid)
            self._refresh_glid_combobox()
        init_cat = self._selected_growth_category()
        if init_cat is None:
            init_cat = 0
        dlg = GrowthListStepDialog(self, self.session, glid, self.p, category=init_cat, level_col="1", initial_token="")
        self.wait_window(dlg)
        if not dlg.result:
            return
        cat, lvl_col, tok = dlg.result
        try:
            self.session.set_growth_list_step(glid, cat, lvl_col, tok)
            self._refresh_identity_hints()
            self._refresh_growth_list_tree()
            self._update_dirty_lbl()
        except Exception as exc:
            messagebox.showerror("添加节点失败", str(exc), parent=self)

    def _edit_growth_list_step(self) -> None:
        if not self.session:
            return
        sel = self.growth_tree.selection()
        glid = self._pvar("成長リスト").get().strip()
        if not sel or not glid:
            return
        old_cat_s, old_lvl = sel[0].split(":", 1)
        old_cat = int(old_cat_s)
        vals = self.growth_tree.item(sel[0], "values")
        old_tok = str(vals[4]) if len(vals) > 4 else ""
        dlg = GrowthListStepDialog(
            self,
            self.session,
            glid,
            self.p,
            category=old_cat,
            level_col=old_lvl,
            initial_token=old_tok,
            lock_category=True,
        )
        self.wait_window(dlg)
        if not dlg.result:
            return
        new_cat, new_lvl, new_tok = dlg.result
        try:
            if new_lvl != old_lvl or new_cat != old_cat:
                self.session.remove_growth_list_step(glid, old_cat, old_lvl)
            self.session.set_growth_list_step(glid, new_cat, new_lvl, new_tok)
            self._refresh_identity_hints()
            self._refresh_growth_list_tree()
            self._update_dirty_lbl()
        except Exception as exc:
            messagebox.showerror("修改节点失败", str(exc), parent=self)

    def _remove_growth_list_step(self) -> None:
        if not self.session:
            return
        sel = self.growth_tree.selection()
        glid = self._pvar("成長リスト").get().strip()
        if not sel or not glid:
            return
        cat_s, lvl_col = sel[0].split(":", 1)
        self.session.remove_growth_list_step(glid, int(cat_s), lvl_col)
        self._refresh_identity_hints()
        self._refresh_growth_list_tree()
        self._update_dirty_lbl()

    def _refresh_raw_cache_for_current(self) -> None:
        if not self.session or not self._cur_pid:
            return
        row = self.session.find_person_row(self._cur_pid)
        if row is None:
            return
        van_vals = self.session._van_person_map.get(self._cur_pid, {})
        self._raw_cache = []
        for fdef in self.session.person_table().fields:
            cur_v = row.values.get(fdef.unique_name)
            changed = cur_v != van_vals.get(fdef.unique_name) if van_vals else True
            hint = self.session.resolve_value_hint(fdef.unique_name, cur_v)
            self._raw_cache.append((fdef.unique_name, fdef.ftype, repr(cur_v), hint, changed))
        self._filter_raw_fields()

    def _add_costume_rule(self) -> None:
        if not self.session or not self._cur_pid:
            return
        # Pick prohibited job (optional) + prohibited skill via SkillPickerDialog
        dlg_win = tk.Toplevel(self)
        dlg_win.title("新增着装限制")
        dlg_win.geometry("560x210")
        dlg_win.configure(bg=self.p["bg"])
        dlg_win.transient(self)
        dlg_win.grab_set()
        frm = ttk.Frame(dlg_win, style="Card.TFrame", padding=14)
        frm.pack(fill="both", expand=True)
        frm.columnconfigure(1, weight=1)

        job_var = tk.StringVar()
        skill_var = tk.StringVar()
        skill_desc_lbl = ttk.Label(frm, text="", style="Muted.TLabel", wraplength=440, justify="left")

        ttk.Label(frm, text="禁止兵种 (可选):", style="Muted.TLabel").grid(row=0, column=0, sticky="w", pady=4)
        jcb = ttk.Combobox(
            frm,
            textvariable=job_var,
            values=[""] + [f"{jid} — {self.session.job_name(jid)}" for jid in self.session.all_job_ids()],
        )
        jcb.grid(row=0, column=1, columnspan=2, sticky="ew", padx=(6, 0), pady=4)

        ttk.Label(frm, text="禁止特技 (可选):", style="Muted.TLabel").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Entry(frm, textvariable=skill_var).grid(row=1, column=1, sticky="ew", padx=(6, 6), pady=4)

        def _pick_s() -> None:
            sdlg = SkillPickerDialog(dlg_win, "选择禁止特技", self.session.skill_picker_entries(), self.p)
            dlg_win.wait_window(sdlg)
            if sdlg.result:
                skill_var.set(sdlg.result)
                d = self.session.describe_skill(sdlg.result)
                skill_desc_lbl.configure(text=f"{d['name']}：{d['summary']}" if d else self.session.skill_name(sdlg.result))

        ttk.Button(frm, text="选择…", style="Small.TButton", command=_pick_s).grid(row=1, column=2, pady=4)
        skill_desc_lbl.grid(row=2, column=1, columnspan=2, sticky="w", padx=(6, 0), pady=(0, 6))

        res_box: dict[str, str] = {}

        def _ok() -> None:
            j_raw = job_var.get().split(" — ", 1)[0].strip()
            s_raw = skill_var.get().split(" — ", 1)[0].strip()
            if j_raw or s_raw:
                res_box["job"] = j_raw
                res_box["skill"] = s_raw
            dlg_win.destroy()

        bbar = ttk.Frame(frm, style="Card.TFrame")
        bbar.grid(row=3, column=0, columnspan=3, sticky="e", pady=(8, 0))
        ttk.Button(bbar, text="取消", command=dlg_win.destroy).pack(side="right")
        ttk.Button(bbar, text="添加限制", style="Accent.TButton", command=_ok).pack(side="right", padx=(0, 8))
        self.wait_window(dlg_win)

        if not res_box:
            return
        self.session.add_costume_restriction(
            self._cur_pid,
            job_id=res_box.get("job", ""),
            skill_id=res_box.get("skill", ""),
        )
        self._populate_person_form(self._cur_pid)
        self._update_dirty_lbl()

    def _remove_costume_rule(self) -> None:
        if not self.session or not self._cur_pid:
            return
        sel = self.costume_tree.selection()
        if not sel:
            return
        self.session.remove_costume_restriction(int(sel[0]))
        self._populate_person_form(self._cur_pid)
        self._update_dirty_lbl()

    def _edit_raw_field(self) -> None:
        if not self.session or not self._cur_pid:
            return
        sel = self.raw_tree.selection()
        if not sel:
            return
        fname = sel[0]
        row = self.session.find_person_row(self._cur_pid)
        if row is None:
            return
        cur_val = row.values.get(fname)
        init = ", ".join(str(x) for x in cur_val) if isinstance(cur_val, list) else str(cur_val)
        new_val = simpledialog.askstring("编辑原生字段", f"{fname}:", initialvalue=init, parent=self)
        if new_val is None:
            return
        try:
            self.session.update_person_row(self._cur_pid, {fname: new_val})
            self._populate_person_form(self._cur_pid)
            self._refresh_person_list(keep_pid=self._cur_pid)
            self._update_dirty_lbl()
        except Exception as exc:
            messagebox.showerror("字段赋值失败", str(exc), parent=self)

    def _apply_edits(self) -> None:
        if not self.session or not self._cur_pid:
            return
        pid = self._cur_pid
        try:
            p_updates = {k: var.get() for k, var in self.p_vars.items()}
            rid = self._pvar("支援関係").get().strip()
            ser_raw = self._pvar("通し番号").get().strip() or "0"
            ser = int(ser_raw)
            append_rid = rid if (ser > 0 and rid) else None

            rule_keys = ("体モデル", "頭モデル", "髪モデル", "表情アニメ", "全身", "頭", "肌カラー", "髪カラー", "目基本色", "マスク０", "マスク１", "マスク２")
            app_keys = ("ボイス", "フェイス")
            rule_updates = {}
            for k in rule_keys:
                cur_val = self._avar(k).get().split(" — ", 1)[0].strip()
                if cur_val != self._loaded_asset_fields.get(k, ""):
                    rule_updates[k] = cur_val
            app_updates = {}
            for k in app_keys:
                cur_val = self._avar(k).get().split(" — ", 1)[0].strip()
                if cur_val != self._loaded_asset_fields.get(k, ""):
                    app_updates[k] = cur_val

            target_prfid = p_updates.get("プロフィール", "").split(" — ", 1)[0].strip()
            prf = (
                next((r for r in self.session.profile_table().rows if r.key == target_prfid), None)
                if target_prfid
                else None
            )
            prf_updates: dict[str, Any] = {}
            roster_texts: dict[str, str] = {}
            if prf is not None and prf.key == self._loaded_profile_id:
                prf_updates = {k: var.get() for k, var in self.prf_vars.items()}
                for rk, lbl_key in (("肩書", "肩書"), ("趣味", "趣味"), ("好きなもの", "好きなもの"), ("嫌いなもの", "嫌いなもの")):
                    lbl = str(prf.values.get(lbl_key, ""))
                    if lbl:
                        roster_texts[lbl] = self._roster_vars[rk].get()
                careers = prf.values.get("経歴") or []
                if careers:
                    roster_texts[str(careers[0])] = self._roster_vars["経歴1"].get()

            self.session.apply_person_bundle_edits(
                pid,
                person_updates=p_updates,
                name_zh=self._name_zh_var.get().strip(),
                append_reliance_rid=append_rid,
                rule_updates=rule_updates,
                app_updates=app_updates,
                profile_updates=prf_updates,
                roster_texts=roster_texts,
            )

            self._refresh_person_list(keep_pid=pid)
            self._populate_person_form(pid)
            self._rendered_rev = self.session._session_rev
            self._update_dirty_lbl()
            self._set_status(f"已应用角色 {pid} 的修改")
        except Exception as exc:
            messagebox.showerror("应用修改失败", str(exc), parent=self)

    def _clone_person(self) -> None:
        if not self.session:
            return
        tpl_pid = self._cur_pid or "PID_カイ"
        if self.session.find_person_row(tpl_pid) is None:
            tpl_pid = self.session.person_table().rows[0].key
        dlg = _ClonePersonDialog(self, self.session, tpl_pid, self.p)
        self.wait_window(dlg)
        if not dlg.result:
            return
        try:
            res = self.session.clone_or_create_person(tpl_pid, **dlg.result)
            self.asset_resolver.update_staged_portraits(self.session.staged_portraits)
            self._cur_pid = res["pid"]
            self._refresh_combobox_catalogs()
            self._refresh_person_list(keep_pid=self._cur_pid)
            self._populate_person_form(self._cur_pid)
            self._update_dirty_lbl()
            self._set_status(f"已新建角色 {res['pid']} (通し番号={res['serial']})")
        except Exception as exc:
            messagebox.showerror("新建角色失败", str(exc), parent=self)

    def _revert_person(self) -> None:
        if not self.session or not self._cur_pid:
            return
        try:
            self.session.revert_person(self._cur_pid)
            self.asset_resolver.update_staged_portraits(self.session.staged_portraits)
            self._refresh_person_list(keep_pid=self._cur_pid)
            self._populate_person_form(self._cur_pid)
            self._update_dirty_lbl()
        except Exception as exc:
            messagebox.showerror("还原失败", str(exc), parent=self)

    def _delete_person(self) -> None:
        if not self.session or not self._cur_pid:
            return
        pid = self._cur_pid
        if not messagebox.askyesno("确认删除", f"确定删除新增角色 {pid} 吗？", parent=self):
            return
        try:
            self.session.delete_added_person(pid)
            self._cur_pid = None
            self._refresh_person_list()
            self._update_dirty_lbl()
        except Exception as exc:
            messagebox.showerror("删除失败", str(exc), parent=self)

    def _save_to_mod(self) -> None:
        if not self.session:
            return
        try:
            res = self.session.save_to_mod_dir()
            self.asset_resolver.update_staged_portraits(self.session.staged_portraits)
            self.asset_resolver.clear_caches()
            self._rendered_rev = self.session._session_rev
            self._refresh_person_list(keep_pid=self._cur_pid)
            self._refresh_raw_cache_for_current()
            if self._cur_pid:
                self._refresh_visual_previews()
            self._update_dirty_lbl()
            msg = (
                f"已保存 {len(res['files'])} 个文件。\n"
                f"G0 增量同步: {'是' if res['g0_synced'] else '否'}"
            )
            if res.get("face_arcs"):
                msg += f"\n补齐头像包 (Face*.arc): {res['face_arcs']} 个"
            warns = res.get("warnings") or []
            if warns:
                msg += "\n\n⚠ 注意：\n" + "\n".join(f"• {w}" for w in warns[:6])
                messagebox.showwarning("保存完成（含素材提示）", msg, parent=self)
            else:
                messagebox.showinfo("保存完成", msg, parent=self)
        except Exception as exc:
            messagebox.showerror("保存失败", str(exc), parent=self)

    def _export_project(self) -> None:
        if not self.session:
            return
        dest = filedialog.askdirectory(title="选择补丁工程保存目录", parent=self)
        if not dest:
            return
        try:
            man = self.session.export_project(Path(dest))
            msg = (
                f"工程 '{man['name']}' 已导出：\n"
                f"• GameData 补丁: {len(man['gamedata_patches'])} 个\n"
                f"• 文本补丁: {len(man['msg_patches'])} 个\n"
                f"• 资产文件: {man['asset_files_count']} 个"
            )
            if man.get("face_arcs"):
                msg += f"\n• 补齐/保留头像包 (Face*.arc): {man['face_arcs']} 个"
            warns = man.get("warnings") or []
            if warns:
                msg += "\n\n⚠ 注意：\n" + "\n".join(f"• {w}" for w in warns[:6])
                messagebox.showwarning("导出完成（含素材提示）", msg, parent=self)
            else:
                messagebox.showinfo("导出完成", msg, parent=self)
        except Exception as exc:
            messagebox.showerror("导出工程失败", str(exc), parent=self)

    def _export_romfs(self) -> None:
        if not self.session:
            return
        dest = filedialog.askdirectory(title="选择导出 romfs/ 输出目录", parent=self)
        if not dest:
            return
        try:
            cnt = self.session.export_romfs(Path(dest))
            msg = (
                f"已导出 romfs/ 到 {dest}：\n"
                f"• GameData: {cnt['gamedata']} 个\n"
                f"• Msg: {cnt['msg']} 个\n"
                f"• 立绘资产: {cnt['assets']} 个"
            )
            if cnt.get("face_arcs"):
                msg += f"\n• 补齐头像包 (Face*.arc): {cnt['face_arcs']} 个"
            warns = cnt.get("warnings") or []
            if warns:
                msg += "\n\n⚠ 注意：\n" + "\n".join(f"• {w}" for w in warns[:6])
                messagebox.showwarning("导出完成（含素材提示）", msg, parent=self)
            else:
                messagebox.showinfo("导出完成", msg, parent=self)
        except Exception as exc:
            messagebox.showerror("导出 romfs 失败", str(exc), parent=self)

    def _merge_other_mod(self) -> None:
        if not self.session:
            return
        other = filedialog.askdirectory(title="选择要合并进来的第三方 Mod 目录", parent=self)
        if not other:
            return
        out = filedialog.askdirectory(title="选择三路合并输出 romfs/ 目录", parent=self)
        if not out:
            return
        try:
            rep = self.session.merge_external_mod(Path(other), Path(out))
            msg = (
                f"三路合并完成：\n"
                f"• 协同合并表: {len(rep['merged_files'])} 个\n"
                f"• 合并文本: {len(rep.get('msg_merged', []))} 个\n"
                f"• 通し番号重映射: {rep.get('slot_remaps') or '无'}\n"
                f"• 支援矩阵新维度: {rep.get('reliance_matrix_dim') or '未改动'}\n"
                f"• 冲突数: {len(rep['conflicts'])}"
            )
            if rep["conflicts"]:
                preview = "\n".join(str(c) for c in rep["conflicts"][:8])
                messagebox.showwarning("合并完成（存在冲突）", msg + "\n\n前几项冲突：\n" + preview, parent=self)
            else:
                messagebox.showinfo("合并完成", msg, parent=self)
        except Exception as exc:
            messagebox.showerror("三路合并失败", str(exc), parent=self)
