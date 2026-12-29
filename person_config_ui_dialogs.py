"""person_config_ui_dialogs.py - Standalone modal dialogs for the Route B character editor."""
from __future__ import annotations

from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from typing import Any

import merge_adapters as ma
from mod_ui_widgets import ItemPickerDialog, JobPickerDialog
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
