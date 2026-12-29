"""person_config_ui.py - Route B Character Mod Editor UI embedded in ModViewerApp."""
from __future__ import annotations

import mod_ref_ui as guard_ui

from pathlib import Path
import tkinter as tk
from tkinter import colorchooser, filedialog, messagebox, simpledialog, ttk
from typing import Any

import game_assets as ga
import merge_adapters as ma
from mod_ui_theme import (
    ModernTabs,
    ScrolledTreeview,
)
from mod_ui_widgets import (
    BaseModEditorFrame,
    ItemPickerDialog,
    JobPickerDialog,
    SkillPickerDialog,
    TreeThumbHydrator,
)
import person_config as pc
from person_config_ui_details import PersonDetailsUiMixin
from person_config_ui_dialogs import (
    GrowthListStepDialog,
    _ClonePersonDialog,
    _SEX_LABELS,
)
from person_config_ui_growth import PersonGrowthUiMixin
from person_config_ui_preview import PersonPreviewUiMixin


class PersonConfigEditorFrame(
    PersonPreviewUiMixin,
    PersonGrowthUiMixin,
    PersonDetailsUiMixin,
    BaseModEditorFrame,
):
    """Route B character editor frame embedded inside ModViewerApp."""

    _managed_after_attrs = ("_search_after_id",)

    def __init__(
        self,
        master: tk.Misc,
        palette: dict[str, str],
        status_cb,
        *,
        romfs_dir: Path | None = None,
        on_romfs_change=None,
        on_open_global_ref=None,
        on_data_changed=None,
    ) -> None:
        super().__init__(master, palette, status_cb, on_romfs_change=on_romfs_change)
        self._on_open_global_ref = on_open_global_ref
        self._on_data_changed = on_data_changed
        self.session: pc.PersonConfigSession | None = None
        self.asset_resolver = ga.GameAssetResolver(romfs_root=romfs_dir)

        self._cur_pid: str | None = None
        self._rendered_rev: int = -1
        self._search_after_id: str | None = None
        self._thumb_hydrator = self._register_hydrator(
            TreeThumbHydrator(
                self,
                lambda: self.person_tree,
                lambda e: self._load_tree_thumb(e[0], e[1], e[2]),
                is_active=lambda: self.session is not None,
                batch_size=24,
                delay_ms=16,
            )
        )
        self._suppress_trace = False
        self._suppress_auto_sync = False
        self._suppress_preview_trace = False
        self._suppress_select_guard = False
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
        self._person_form_snapshot: tuple[Any, ...] | None = None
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
        self._tree_thumb_refs: dict[tuple[str, str], tk.PhotoImage] = self._thumb_hydrator.refs
        self._color_swatches: dict[str, tk.Canvas] = {}
        self._expr_buttons: dict[str, ttk.Button] = {}
        self._proto_widgets: dict[str, tuple[tk.Label, ttk.Label, ttk.Label]] = {}

        self._build_ui()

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
        self._person_form_snapshot = None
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

    def _snapshot_person_form(self) -> tuple[Any, ...]:
        return (
            self._name_zh_var.get(),
            tuple(sorted((k, v.get()) for k, v in self.p_vars.items())),
            tuple(sorted((k, v.get()) for k, v in self.a_vars.items())),
            tuple(sorted((k, v.get()) for k, v in self.prf_vars.items())),
            tuple(sorted((k, v.get()) for k, v in self._roster_vars.items())),
        )

    def sync_person_field_snapshot(self, field: str, value: str) -> None:
        if self._person_form_snapshot is None:
            return
        name_zh, p_items, a_items, prf_items, r_items = self._person_form_snapshot
        p_dict = dict(p_items)
        if field in p_dict:
            p_dict[field] = value
            self._person_form_snapshot = (
                name_zh,
                tuple(sorted(p_dict.items())),
                a_items,
                prf_items,
                r_items,
            )

    def has_unapplied_draft(self) -> bool:
        if not self.session or not self._cur_pid or self._person_form_snapshot is None:
            return False
        return self._snapshot_person_form() != self._person_form_snapshot

    def has_unsaved_changes(self) -> bool:
        return bool((self.session and self.session.has_unsaved_changes()) or self.has_unapplied_draft())

    def refresh_all_views(self, *, force: bool = False) -> None:
        if not self.session:
            return
        cur_rev = self.session._session_rev
        if not force and self._rendered_rev == cur_rev:
            self._update_dirty_lbl()
            return
        if not force and self.has_unapplied_draft():
            self._rendered_rev = cur_rev
            self._refresh_person_list(keep_pid=self._cur_pid)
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

    def _guard_person_switch_draft(self, action_label: str) -> bool:
        if not self.has_unapplied_draft():
            return True
        ans = messagebox.askyesnocancel(
            "存在未应用的表单修改",
            f"当前角色表单 ({self._cur_pid}) 有尚未应用的修改。\n"
            f"在「{action_label}」前是否先应用这些修改？\n\n"
            "• 是：先应用当前修改再继续\n"
            "• 否：放弃当前草稿并继续\n"
            "• 取消：留在当前角色",
            parent=self,
        )
        if ans is None:
            return False
        if ans is True and not self._apply_edits():
            return False
        return True

    def select_person_by_id(self, pid: str) -> bool:
        """Locate and select a person row by PID (clearing filters if hidden)."""
        if not self.session or not pid or self.session.find_person_row(pid) is None:
            return False
        if self._cur_pid == pid:
            if not self.person_tree.exists(pid):
                self._filter_cat.set("全部")
                self._search_var.set("")
                self._refresh_person_list(keep_pid=pid)
            if not self.person_tree.exists(pid):
                return False
            self._suppress_select_guard = True
            try:
                self.person_tree.selection_set(pid)
                self.person_tree.focus(pid)
                self.person_tree.see(pid)
            finally:
                self._suppress_select_guard = False
            return True
        if not self._guard_person_switch_draft(f"切换至角色 {pid}"):
            return False
        if not self.person_tree.exists(pid):
            self._filter_cat.set("全部")
            self._search_var.set("")
            self._refresh_person_list(keep_pid=pid)
        if not self.person_tree.exists(pid):
            return False
        self._suppress_select_guard = True
        try:
            self.person_tree.selection_set(pid)
            self.person_tree.focus(pid)
            self.person_tree.see(pid)
        finally:
            self._suppress_select_guard = False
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
        self._restyle_canvases(getattr(self, "_face_canvas", None), getattr(self, "_spine_canvas", None))
        for img_lbl, _code_lbl, _own_lbl in self._proto_widgets.values():
            img_lbl.configure(bg=self.p["raised"], fg=self.p["muted"])
        self._refresh_all_color_swatches()
        if self._cur_pid and self.session:
            self._refresh_visual_previews()

    def _notify_data_changed(self) -> None:
        if callable(self._on_data_changed):
            self._on_data_changed()

    def _on_click_global_ref(self) -> None:
        if self._on_open_global_ref is None:
            return
        if not self._cur_pid:
            messagebox.showinfo("提示", "请先选中一个角色后再查询全局引用。", parent=self)
            return
        self._on_open_global_ref(self._cur_pid)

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
        if self._on_open_global_ref is not None:
            ttk.Button(act, text="查全局引用", style="Small.TButton", command=self._on_click_global_ref).pack(
                side="left", padx=(8, 0)
            )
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
        self._build_export_bar(extra_buttons=(("三路合并其他 Mod…", self._merge_other_mod),))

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

    def _schedule_refresh(self) -> None:
        if self._suppress_trace:
            return
        if self._search_after_id is not None:
            self.after_cancel(self._search_after_id)
        self._search_after_id = self.after(120, self._refresh_person_list)

    def _refresh_person_list(self, keep_pid: str | None = None) -> None:
        self._cancel_after_attr("_search_after_id")
        self._thumb_hydrator.cancel()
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
            self._suppress_select_guard = True
            try:
                self.person_tree.selection_set(target)
                self.person_tree.see(target)
            finally:
                self._suppress_select_guard = False
        if pending:
            self._thumb_hydrator.enqueue(pending)

    def _load_tree_thumb(self, pid: str, name_zh: str, fid_key: str) -> tk.PhotoImage | None:
        fallback_fid = self.session.resolve_face_arc_fallback_fid(pid, fid_key) if self.session else ""
        return self._thumb_hydrator.get_or_load(
            (pid, fid_key),
            lambda: self.asset_resolver.load_unit_thumb_tk(
                pid=pid,
                fid_key=fid_key,
                fallback_fid=fallback_fid,
                name_zh=name_zh,
                size=20,
                prefer_game_arc=True,
            ),
        )

    def _on_person_select(self, _e: tk.Event) -> None:
        if self._suppress_select_guard:
            return
        sel = self.person_tree.selection()
        if not sel:
            return
        pid = sel[0]
        if pid == self._cur_pid:
            return
        if not self._guard_person_switch_draft(f"切换至角色 {pid}"):
            self._suppress_select_guard = True
            try:
                if self._cur_pid and self.person_tree.exists(self._cur_pid):
                    self.person_tree.selection_set(self._cur_pid)
                    self.person_tree.focus(self._cur_pid)
                    self.person_tree.see(self._cur_pid)
                else:
                    self.person_tree.selection_remove(*self.person_tree.selection())
            finally:
                self._suppress_select_guard = False
            return
        self._cur_pid = pid
        if self.person_tree.exists(pid):
            self._suppress_select_guard = True
            try:
                self.person_tree.selection_set(pid)
                self.person_tree.focus(pid)
                self.person_tree.see(pid)
            finally:
                self._suppress_select_guard = False
        self._populate_person_form(pid)

    def _populate_person_form(self, pid: str) -> None:
        if not self.session:
            return
        row = self.session.find_person_row(pid)
        if row is None:
            return
        guard_ui.show_shared(self, pid)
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
        self._person_form_snapshot = self._snapshot_person_form()

    def _update_dirty_lbl(self) -> None:
        if not self.session:
            self.dirty_lbl.configure(text="未加载")
            return
        items = self.session.unsaved_summary()
        self.dirty_lbl.configure(text=("待保存: " + ", ".join(items)) if items else "已同步 / 无未保存改动")

    def _apply_edits(self) -> bool:
        if not self.session or not self._cur_pid:
            return False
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

            old_label = self.session.find_person_row(pid).values.get("名前")
            name_edit = self._name_zh_var.get().strip() if p_updates.get("名前", old_label) == old_label else None
            outcome = guard_ui.guarded_edit(self, self._cur_pid, lambda trial: trial.apply_person_bundle_edits(pid, person_updates=p_updates, name_zh=name_edit, append_reliance_rid=append_rid, rule_updates=rule_updates, app_updates=app_updates, profile_updates=prf_updates, roster_texts=roster_texts))
            if outcome is None:
                return False

            self._refresh_person_list(keep_pid=pid)
            self._populate_person_form(pid)
            self._rendered_rev = self.session._session_rev
            self._update_dirty_lbl()
            self._set_status(f"已应用角色 {pid} 的修改")
            self._notify_data_changed()
            return True
        except Exception as exc:
            messagebox.showerror("应用修改失败", str(exc), parent=self)
            return False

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
            self._notify_data_changed()
        except Exception as exc:
            messagebox.showerror("新建角色失败", str(exc), parent=self)

    def _revert_person(self) -> None:
        if not self.session or not self._cur_pid:
            return
        try:
            outcome = guard_ui.guarded_edit(self, self._cur_pid, lambda trial: trial.revert_person(self._cur_pid))
            if outcome is None:
                return False
            self.asset_resolver.update_staged_portraits(self.session.staged_portraits)
            self._refresh_person_list(keep_pid=self._cur_pid)
            self._populate_person_form(self._cur_pid)
            self._update_dirty_lbl()
            self._notify_data_changed()
        except Exception as exc:
            messagebox.showerror("还原失败", str(exc), parent=self)

    def _delete_person(self) -> None:
        if not self.session or not self._cur_pid:
            return
        pid = self._cur_pid
        if not messagebox.askyesno("确认删除", f"确定删除新增角色 {pid} 吗？", parent=self):
            return
        try:
            if not guard_ui.guarded_delete(self, pid, "delete_added_person", pid):
                return
            self._cur_pid = None
            self._person_form_snapshot = None
            self._refresh_person_list()
            self._update_dirty_lbl()
            self._notify_data_changed()
        except Exception as exc:
            messagebox.showerror("删除失败", str(exc), parent=self)

    def _save_to_mod(self) -> None:
        def _after_save(_res: dict[str, Any]) -> None:
            self.asset_resolver.update_staged_portraits(self.session.staged_portraits)
            self.asset_resolver.clear_caches()
            self._rendered_rev = self.session._session_rev
            self._refresh_person_list(keep_pid=self._cur_pid)
            self._refresh_raw_cache_for_current()
            if self._cur_pid:
                self._refresh_visual_previews()
            self._update_dirty_lbl()
            self._notify_data_changed()

        def _fmt(res: dict[str, Any]) -> str:
            msg = (
                f"已保存 {len(res['files'])} 个文件。\n"
                f"G0 增量同步: {'是' if res['g0_synced'] else '否'}"
            )
            if res.get("face_arcs"):
                msg += f"\n补齐头像包 (Face*.arc): {res['face_arcs']} 个"
            return msg

        self._run_save_to_mod(on_saved=_after_save, ok_title="保存完成", format_msg=_fmt)

    def _export_project(self) -> None:
        def _fmt(man: dict[str, Any], _dest: Path) -> str:
            msg = (
                f"工程 '{man['name']}' 已导出：\n"
                f"• GameData 补丁: {len(man['gamedata_patches'])} 个\n"
                f"• 文本补丁: {len(man['msg_patches'])} 个\n"
                f"• 资产文件: {man['asset_files_count']} 个"
            )
            if man.get("face_arcs"):
                msg += f"\n• 补齐/保留头像包 (Face*.arc): {man['face_arcs']} 个"
            return msg

        self._run_export_project(ok_title="导出完成", err_title="导出工程失败", format_msg=_fmt)

    def _export_romfs(self) -> None:
        def _fmt(cnt: dict[str, Any], dest: Path) -> str:
            msg = (
                f"已导出 romfs/ 到 {dest}：\n"
                f"• GameData: {cnt['gamedata']} 个\n"
                f"• Msg: {cnt['msg']} 个\n"
                f"• 立绘资产: {cnt['assets']} 个"
            )
            if cnt.get("face_arcs"):
                msg += f"\n• 补齐头像包 (Face*.arc): {cnt['face_arcs']} 个"
            return msg

        self._run_export_romfs(
            dialog_title="选择导出 romfs/ 输出目录",
            append_romfs=False,
            ok_title="导出完成",
            err_title="导出 romfs 失败",
            format_msg=_fmt,
        )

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
