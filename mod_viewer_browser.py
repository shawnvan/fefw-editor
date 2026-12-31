"""mod_viewer_browser.py - Read-only GameData/Terrain browser and Mod diff viewer mixin."""
from __future__ import annotations

import json
from pathlib import Path
import queue
import threading
import tkinter as tk
from tkinter import messagebox
from typing import Any

import gamedata_bin as gb
from mod_viewer_models import FILE_DESCRIPTIONS, HERE, _fmt_val, _norm
import msbt


class ModViewerBrowserMixin:
    """Three-pane GameData/Terrain browser, background diff worker, caches, and detail rendering."""

    def _on_detail_view_change(self) -> None:
        if self._detail_view.get() == "json":
            self._tab_fields.pack_forget()
            self._tab_json.pack(fill="both", expand=True)
        else:
            self._tab_json.pack_forget()
            self._tab_fields.pack(fill="both", expand=True)

    def _resolve_browse_bin_path(self, file_rel: str) -> tuple[Path | None, bool]:
        if self.mod_dir is not None:
            mod_p = self.mod_dir / file_rel
            if mod_p.is_file():
                return mod_p, True
        van_p = self.vanilla_dir / file_rel
        if van_p.is_file():
            return van_p, False
        return None, False

    def open_in_browser(
        self,
        file_rel: str,
        *,
        table_name: str | None = None,
        group_name: str | None = None,
        row_key: str | None = None,
        row_idx: int | None = None,
        field_name: str | None = None,
    ) -> bool:
        """Open a `.bin` file in `browse` mode (preferring active Mod version) and locate row/field."""
        rel = Path(file_rel).as_posix()
        resolved_path, is_mod = self._resolve_browse_bin_path(rel)
        if resolved_path is None:
            self.status_var.set(f"未在当前基线或 Mod 目录找到文件：{rel}")
            return False

        self._mode.set("browse")
        self._on_mode_change()
        if self.file_search.get():
            self.file_search.delete(0, "end")
        self._search_var.set("")
        self._filter_status.set("全部")
        self._refresh_file_tree()

        target_tree_iid = f"bin:{rel}"
        if self.file_tree.exists(target_tree_iid):
            self.file_tree.selection_set(target_tree_iid)
            self.file_tree.focus(target_tree_iid)
            self.file_tree.see(target_tree_iid)

        self._open_bin_file(resolved_path, file_rel=rel, is_mod_effective=is_mod, refresh_entries=False)

        # Match entry index
        want_specific_row = bool(row_key) or (row_idx is not None)
        match_idx: int | None = None
        for idx, ent in enumerate(self._current_entries):
            if table_name and ent.get("table") != table_name:
                continue
            if group_name is not None and group_name != "" and ent.get("group") != group_name:
                continue
            if row_idx is not None and ent.get("row_idx") == row_idx:
                if not row_key or ent.get("raw_key", ent.get("key")) == row_key:
                    match_idx = idx
                    break
            if row_key and (ent.get("raw_key") == row_key or ent.get("key") == row_key):
                match_idx = idx
                break
        if match_idx is None and not want_specific_row and table_name:
            for idx, ent in enumerate(self._current_entries):
                if ent.get("table") == table_name and (not group_name or ent.get("group") == group_name):
                    match_idx = idx
                    break

        self._refresh_entry_tree(ensure_entry_idx=match_idx)
        if want_specific_row and match_idx is None:
            self.status_var.set(f"已打开 {rel}，但未找到目标记录 ({table_name or ''}/{row_key or row_idx})")
            return False
        if match_idx is not None:
            eiid = f"E:{match_idx}"
            if self.entry_tree.exists(eiid):
                self.entry_tree.selection_set(eiid)
                self.entry_tree.focus(eiid)
                self.entry_tree.see(eiid)
                self._selected_entry = self._entry_by_iid.get(eiid)
                self._render_selected_entry()
                if field_name:
                    for fiid in self.field_tree.get_children():
                        if self.field_tree.item(fiid, "text") == field_name:
                            self.field_tree.selection_set(fiid)
                            self.field_tree.focus(fiid)
                            self.field_tree.see(fiid)
                            break
        return True

    def _reload(self) -> None:
        if self._loading:
            return
        mode = self._mode.get()
        if mode == "map_edit":
            if not self._confirm_discard_unsaved("重新解析", editors=("map_edit",)):
                return
            self._load_map_editor()
            return
        if mode in ("item_edit", "skill_edit"):
            if not self._confirm_discard_unsaved("重新解析", editors=("item_edit", "skill_edit")):
                return
            self._reload_item_skill_editors()
            return
        if mode == "job_edit":
            if not self._confirm_discard_unsaved("重新解析", editors=("job_edit",)):
                return
            self._load_job_editor()
            return
        if mode == "person_edit":
            if not self._confirm_discard_unsaved("重新解析", editors=("person_edit",)):
                return
            self._load_person_editor()
            return
        if mode == "merge":
            if self._merge_frame is not None:
                self._merge_frame.refresh_unsaved_notice()
                if self._merge_frame._mod_a_dir is not None and self._merge_frame._mod_b_dir is not None:
                    self._merge_frame.start_analysis()
            return
        if mode == "ref_query":
            self.request_ref_index_build(force_full=True)
            return
        if mode == "diff" and self.mod_dir and self.mod_dir.is_dir():
            self._loading = True
            self.status_var.set("正在解析并对比 Mod 与原版 GameData/*.bin …")

            def worker() -> None:
                results: dict[str, dict[str, Any]] = {}
                loaded_bins: dict[Path, gb.BinFile] = {}
                mod_bins = sorted(p for p in self.mod_dir.rglob("*.bin") if p.name != "Data.bin")
                for mp in mod_bins:
                    rel = mp.relative_to(self.mod_dir).as_posix()
                    vp = self.vanilla_dir / rel
                    if not vp.is_file():
                        results[rel] = {"status": "new_file", "tables": {}}
                        continue
                    try:
                        vbf = gb.read_bin(vp)
                        mbf = gb.read_bin(mp)
                        loaded_bins[vp] = vbf
                        loaded_bins[mp] = mbf
                        diff = gb.diff_bins(vbf, mbf)
                        results[rel] = {"status": "ok", **diff}
                    except Exception as exc:
                        results[rel] = {"status": "error", "error": str(exc), "tables": {}}
                self._worker_queue.put((results, loaded_bins))

            threading.Thread(target=worker, daemon=True).start()
            self._cancel_after_id("_poll_after_id")
            self._poll_after_id = self.after(50, self._poll_worker)
        else:
            self._refresh_file_tree()

    def _poll_worker(self) -> None:
        self._poll_after_id = None
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return
        try:
            results, loaded_bins = self._worker_queue.get_nowait()
        except queue.Empty:
            if self._loading:
                self._poll_after_id = self.after(50, self._poll_worker)
            return
        self._bin_cache.update(loaded_bins)
        for p in loaded_bins:
            try:
                st = p.stat()
                self._bin_cache_sig[p] = (st.st_mtime_ns, st.st_size)
            except OSError:
                self._bin_cache_sig.pop(p, None)
        self._on_diff_loaded(results)

    def _on_diff_loaded(self, results: dict[str, dict[str, Any]]) -> None:
        self._diff_cache = results
        self._loading = False
        changed = sum(1 for r in results.values() if r.get("tables") or r.get("status") == "new_file")
        self.status_var.set(f"Mod 差分解析完成：共扫描 {len(results)} 个 .bin，其中 {changed} 个有变动")
        self._refresh_file_tree()

    def _get_bin(self, path: Path, *, force_reload: bool = False) -> gb.BinFile:
        sig: tuple[int, int] | None = None
        try:
            st = path.stat()
            sig = (st.st_mtime_ns, st.st_size)
        except OSError:
            pass
        if (
            force_reload
            or path not in self._bin_cache
            or (sig is not None and self._bin_cache_sig.get(path) != sig)
        ):
            self._bin_cache[path] = gb.read_bin(path)
            if sig is not None:
                self._bin_cache_sig[path] = sig
            else:
                self._bin_cache_sig.pop(path, None)
        return self._bin_cache[path]

    def _ensure_battle_titles(self) -> None:
        if self._title_index_dir == self.vanilla_dir:
            return
        self._title_index_dir = self.vanilla_dir
        self._dispos_titles = {}
        self._terrain_titles = {}
        bf_path = self.vanilla_dir / "BattleField.bin"
        if not bf_path.is_file():
            return
        bt_path = HERE / "CNzh" / "BattleTitle.msbt.zst"
        titles = msbt.read(str(bt_path)) if bt_path.is_file() else {}
        try:
            bf = self._get_bin(bf_path)
        except Exception:
            return
        tbl = bf.table("戦場")
        if not tbl:
            return
        for row in tbl.rows:
            tkey = row.values.get("タイトル名", "")
            title = titles.get(tkey, "") or row.key
            disp = row.values.get("配置名", "")
            disp_open = row.values.get("開示配置", "")
            terr = row.values.get("地形名", "")
            if disp and title:
                self._dispos_titles.setdefault(disp, title)
            if disp_open and title:
                self._dispos_titles.setdefault(disp_open, f"{title}（开示预览）")
            if terr and title:
                lst = self._terrain_titles.setdefault(terr, [])
                if title not in lst:
                    lst.append(title)

    def _describe_file(self, rel: str) -> str:
        if rel in FILE_DESCRIPTIONS:
            return FILE_DESCRIPTIONS[rel]
        self._ensure_battle_titles()
        if rel.startswith("Dispos/"):
            stem = Path(rel).stem
            if stem in self._dispos_titles:
                return f"关卡单位配置：{self._dispos_titles[stem]}"
            if stem.startswith("DB_"):
                return f"指挥模拟战配置（{stem}）"
            if stem.startswith("KL_"):
                return f"斗技场/特殊战配置（{stem}）"
            if stem.startswith("GraphicCheck_"):
                return "美术/模型检查用单位配置"
            if stem == "Dummy":
                return "占位空单位配置"
            if stem.endswith("_Display"):
                return "开示预览用单位配置"
            if stem.startswith("Tr") and "E_" in stem:
                return f"遭遇战单位配置（{stem}）"
            return "战斗地图单位配置（出战/敌人/增援/道具/掉落）"
        if rel.startswith("HubDispos/"):
            stem = Path(rel).stem
            if stem.startswith("Hub_000"):
                return "主据点达格西翁角色/NPC 配置"
            if stem.startswith("Dng_"):
                return f"迷宫探索点位与敌人配置（{stem}）"
            if stem.startswith("Hub_Btl_"):
                return f"据点战斗区域配置（{stem}）"
            if stem.startswith("Hub_Temple_"):
                return f"神殿区域角色配置（{stem}）"
            if stem == "HubTemplate":
                return "据点配置格式模板"
            return f"据点场景配置（{stem}）"
        if rel.startswith("Terrains/"):
            stem = Path(rel).stem
            tlist = self._terrain_titles.get(stem, [])
            if tlist:
                head = "、".join(tlist[:2])
                if len(tlist) > 2:
                    head += f" 等{len(tlist)}场"
                return f"地图地形/宝箱：{head}"
            if stem == "Template":
                return "地形 JSON 模板"
            return "地图地形网格与子图宝箱配置"
        return ""

    def _refresh_file_tree(self) -> None:
        self.file_tree.delete(*self.file_tree.get_children())
        self.entry_tree.delete(*self.entry_tree.get_children())
        self.field_tree.delete(*self.field_tree.get_children())
        self.json_text.delete("1.0", "end")
        q = self.file_search.get().strip().lower()
        mode = self._mode.get()

        if mode == "diff":
            for rel, info in sorted(self._diff_cache.items()):
                file_desc = self._describe_file(rel)
                if q and q not in rel.lower() and q not in file_desc.lower():
                    continue
                tables = info.get("tables", {})
                if info.get("status") == "error":
                    desc = "解析失败"
                elif info.get("status") == "new_file":
                    desc = "新增文件"
                elif not tables:
                    desc = "无变动"
                else:
                    desc = f"{len(tables)} 张表改动"
                self.file_tree.insert("", "end", iid=f"diff:{rel}", text=rel, values=(file_desc, desc))
        elif mode == "browse":
            self._current_file_rel = None
            files_map: dict[str, tuple[Path, bool]] = {}
            base = self.vanilla_dir
            if base.is_dir():
                for p in sorted(base.rglob("*.bin")):
                    if p.name == "Data.bin":
                        continue
                    rel = p.relative_to(base).as_posix()
                    files_map[rel] = (p, False)
            if self.mod_dir and self.mod_dir.is_dir():
                for p in sorted(self.mod_dir.rglob("*.bin")):
                    if p.name == "Data.bin":
                        continue
                    rel = p.relative_to(self.mod_dir).as_posix()
                    files_map[rel] = (p, True)
            for rel in sorted(files_map.keys()):
                p, is_mod = files_map[rel]
                file_desc = self._describe_file(rel)
                if q and q not in rel.lower() and q not in file_desc.lower():
                    continue
                sz = f"{p.stat().st_size // 1024} KB"
                if is_mod:
                    sz = f"[Mod生效] {sz}"
                self.file_tree.insert("", "end", iid=f"bin:{rel}", text=rel, values=(file_desc, sz))
        else:
            tdir = self.vanilla_dir / "Terrains"
            if tdir.is_dir():
                for p in sorted(tdir.glob("*.txt")):
                    file_desc = self._describe_file(f"Terrains/{p.name}")
                    if q and q not in p.stem.lower() and q not in file_desc.lower():
                        continue
                    self.file_tree.insert("", "end", iid=f"txt:{p}", text=p.name,
                                          values=(file_desc, f"{p.stat().st_size // 1024} KB"))

    def _on_file_select(self, _event=None) -> None:
        sel = self.file_tree.selection()
        if not sel:
            return
        iid = sel[0]
        if iid.startswith("diff:"):
            self._open_diff_file(iid[5:])
        elif iid.startswith("bin:"):
            rel = iid[4:]
            if self._mode.get() == "browse" and self._current_file_rel == rel:
                return
            resolved, is_mod = self._resolve_browse_bin_path(rel)
            if resolved is not None:
                self._open_bin_file(resolved, file_rel=rel, is_mod_effective=is_mod)
            elif Path(rel).is_file():
                self._open_bin_file(Path(rel))
        elif iid.startswith("txt:"):
            self._open_terrain_file(Path(iid[4:]))

    def _open_diff_file(self, rel: str) -> None:
        self._current_file_rel = rel
        info = self._diff_cache.get(rel, {})
        if info.get("status") == "error":
            messagebox.showerror("解析失败", info.get("error", ""))
            return
        vp = self.vanilla_dir / rel
        mp = self.mod_dir / rel
        vbf = self._get_bin(vp) if vp.is_file() else None
        mbf = self._get_bin(mp) if mp.is_file() else None
        v_tables = {t.name: t for t in vbf.tables} if vbf else {}
        m_tables = {t.name: t for t in mbf.tables} if mbf else {}

        entries: list[dict[str, Any]] = []
        for tname, tdiff in info.get("tables", {}).items():
            mt = m_tables.get(tname)
            vt = v_tables.get(tname)
            fields = (mt or vt).fields if (mt or vt) else []
            if "groups" in tdiff:
                vg_map = {g.name: g for g in vt.groups} if vt else {}
                mg_map = {g.name: g for g in mt.groups} if mt else {}
                for gname, gd in tdiff["groups"].items():
                    if gd.get("status") == "added_group":
                        for idx, row in enumerate(mg_map[gname].rows):
                            entries.append({
                                "table": tname, "group": gname, "status": "新增", "tag": "added",
                                "key": row.key or f"#{idx}", "summary": f"新增分组 {gname}",
                                "fields": fields, "v_row": None, "m_row": row, "diff": None,
                            })
                    elif gd.get("status") == "removed_group":
                        entries.append({
                            "table": tname, "group": gname, "status": "删除", "tag": "removed",
                            "key": gname, "summary": "整组删除",
                            "fields": fields, "v_row": None, "m_row": None, "diff": gd,
                        })
                    else:
                        vg_rows = vg_map[gname].rows if gname in vg_map else []
                        mg_rows = mg_map[gname].rows if gname in mg_map else []
                        self._collect_row_diffs(entries, tname, gname, fields, vg_rows, mg_rows, gd)
            else:
                v_rows = vt.rows if vt else []
                m_rows = mt.rows if mt else []
                self._collect_row_diffs(entries, tname, "", fields, v_rows, m_rows, tdiff)

        self._current_entries = entries
        self._refresh_entry_tree()
        self.status_var.set(f"{rel}：{len(entries)} 条变更记录")

    def _collect_row_diffs(
        self, entries: list[dict[str, Any]], tname: str, gname: str,
        fields: list[gb.FieldDef], v_rows: list[gb.Row], m_rows: list[gb.Row], tdiff: dict[str, Any],
    ) -> None:
        for item in tdiff.get("added", []):
            idx = item["index"]
            mr = m_rows[idx]
            entries.append({
                "table": tname, "group": gname, "status": "新增", "tag": "added",
                "key": mr.key or f"[{idx}]", "summary": f"行 {idx}",
                "fields": fields, "v_row": None, "m_row": mr, "diff": None,
            })
        for item in tdiff.get("modified", []):
            mi, vi = item["index"], item["vanilla_index"]
            mr, vr = m_rows[mi], v_rows[vi]
            ch = item["changes"]
            preview = ", ".join(list(ch.keys())[:3])
            if len(ch) > 3:
                preview += f" 等{len(ch)}项"
            entries.append({
                "table": tname, "group": gname, "status": "修改", "tag": "modified",
                "key": mr.key or f"[{mi}]", "summary": preview,
                "fields": fields, "v_row": vr, "m_row": mr, "diff": ch,
            })
        for item in tdiff.get("removed", []):
            vi = item["index"]
            vr = v_rows[vi]
            entries.append({
                "table": tname, "group": gname, "status": "删除", "tag": "removed",
                "key": vr.key or f"[{vi}]", "summary": f"原索引 {vi}",
                "fields": fields, "v_row": vr, "m_row": None, "diff": None,
            })

    def _open_bin_file(
        self,
        path: Path,
        *,
        file_rel: str | None = None,
        is_mod_effective: bool = False,
        refresh_entries: bool = True,
    ) -> None:
        self._current_file_rel = file_rel or path.name
        self._current_bin_is_mod = is_mod_effective
        self.status_var.set(f"正在读取 {self._current_file_rel} …")
        self.update_idletasks()
        bf = self._get_bin(path)
        entries: list[dict[str, Any]] = []
        for t in bf.tables:
            if t.kind == 1:
                for i, r in enumerate(t.rows):
                    entries.append({
                        "table": t.name, "group": "", "status": "数据", "tag": "",
                        "key": r.key or f"[{i}]", "raw_key": r.key or "", "row_idx": i,
                        "summary": self._row_hint(r),
                        "fields": t.fields, "v_row": None, "m_row": r, "diff": None,
                    })
            else:
                for g in t.groups:
                    for i, r in enumerate(g.rows):
                        entries.append({
                            "table": t.name, "group": g.name, "status": "数据", "tag": "",
                            "key": f"{r.key or g.name}[{i}]", "raw_key": r.key or "", "row_idx": i,
                            "summary": self._row_hint(r),
                            "fields": t.fields, "v_row": None, "m_row": r, "diff": None,
                        })
        self._current_entries = entries
        if refresh_entries:
            self._refresh_entry_tree()
        mod_tag = " [Mod生效版本]" if is_mod_effective else ""
        self.status_var.set(f"{self._current_file_rel}{mod_tag}：共 {len(bf.tables)} 张表，{len(entries)} 条记录")

    def _open_terrain_file(self, path: Path) -> None:
        data = json.loads(path.read_text(encoding="utf-8"))
        entries: list[dict[str, Any]] = []
        w, h = data.get("width", 0), data.get("height", 0)
        raw_unders = data.get("unders", [])
        stride = 32 if len(raw_unders) == 1024 else w
        chests_base = [
            (idx % stride, idx // stride, tid)
            for idx, tid in enumerate(raw_unders)
            if "宝箱" in tid and stride > 0 and (idx % stride) < w and (idx // stride) < h
        ]
        entries.append({
            "table": path.stem, "group": "基础地图", "status": "地形", "tag": "",
            "key": f"{w}x{h} (基础宝箱 {len(chests_base)})",
            "summary": ", ".join(f"({x},{z}) {t}" for x, z, t in chests_base[:3]),
            "terrain_obj": {"width": w, "height": h, "base_chests": chests_base},
        })
        for sm in data.get("submaps", []):
            sm_chests = [u for u in sm.get("unders", []) if "宝箱" in u.get("tid", "")]
            entries.append({
                "table": path.stem, "group": "子图 submaps", "status": "地形", "tag": "added" if sm_chests else "",
                "key": sm.get("name", "?"),
                "summary": f"{sm.get('sizeX')}x{sm.get('sizeZ')} · 宝箱 {len(sm_chests)} · 覆写 {len(sm.get('unders', []))+len(sm.get('uppers', []))}",
                "terrain_obj": sm,
            })
        self._current_entries = entries
        self._refresh_entry_tree()
        self.status_var.set(f"{path.name}：{w}x{h}，{len(data.get('submaps', []))} 个子图")

    @staticmethod
    def _row_hint(r: gb.Row) -> str:
        for k in ("個人", "名前", "地形名", "配置名", "兵種", "アイテム１"):
            v = r.values.get(k)
            if v:
                return str(v)
        for v in r.values.values():
            if isinstance(v, str) and v:
                return v[:36]
        return ""

    def _refresh_entry_tree(self, *, ensure_entry_idx: int | None = None) -> None:
        self.entry_tree.delete(*self.entry_tree.get_children())
        self._entry_by_iid.clear()
        q = self._search_var.get().strip().lower()
        want_status = self._filter_status.get()
        mode = self._mode.get()

        parent_nodes: dict[tuple[str, str], str] = {}
        shown = 0
        ensured_inserted = False

        def _insert_one(idx: int, ent: dict[str, Any]) -> None:
            t_key = (ent["table"], "")
            if t_key not in parent_nodes:
                tiid = f"T:{len(parent_nodes)}"
                parent_nodes[t_key] = tiid
                self.entry_tree.insert("", "end", iid=tiid, text=ent["table"], open=True)
            p_iid = parent_nodes[t_key]
            if ent["group"]:
                g_key = (ent["table"], ent["group"])
                if g_key not in parent_nodes:
                    giid = f"G:{len(parent_nodes)}"
                    parent_nodes[g_key] = giid
                    self.entry_tree.insert(p_iid, "end", iid=giid, text=ent["group"], open=True)
                p_iid = parent_nodes[g_key]

            iid = f"E:{idx}"
            self._entry_by_iid[iid] = ent
            tags = (ent["tag"],) if ent.get("tag") else ()
            self.entry_tree.insert(
                p_iid, "end", iid=iid, text=ent["key"],
                values=(ent["status"], ent["summary"]), tags=tags,
            )

        for idx, ent in enumerate(self._current_entries):
            if mode == "diff" and want_status != "全部" and ent["status"] != want_status:
                continue
            if q and idx != ensure_entry_idx:
                hay = f"{ent['table']} {ent['group']} {ent['key']} {ent['summary']}".lower()
                if q not in hay:
                    m_row = ent.get("m_row")
                    if not (m_row and any(q in str(v).lower() for v in m_row.values.values())):
                        continue
            if mode == "browse" and shown >= 2000:
                if ensure_entry_idx is not None and not ensured_inserted and idx == ensure_entry_idx:
                    _insert_one(idx, ent)
                    shown += 1
                    ensured_inserted = True
                continue
            _insert_one(idx, ent)
            shown += 1
            if idx == ensure_entry_idx:
                ensured_inserted = True
        self.entry_count_lbl.configure(text=f"显示 {shown} / {len(self._current_entries)} 条")

    def _on_entry_select(self, _event=None) -> None:
        sel = self.entry_tree.selection()
        if not sel:
            return
        ent = self._entry_by_iid.get(sel[0])
        if ent is None or ent is self._selected_entry:
            return
        self._selected_entry = ent
        self._render_selected_entry()

    def _render_selected_entry(self) -> None:
        self.field_tree.delete(*self.field_tree.get_children())
        self.json_text.delete("1.0", "end")
        ent = self._selected_entry
        if not ent:
            return

        if "terrain_obj" in ent:
            obj = ent["terrain_obj"]
            self.detail_title.configure(text=f"{ent['table']} · {ent['key']}")
            if "base_chests" in obj:
                self.field_tree.insert("", "end", text="尺寸", values=("info", "—", f"{obj['width']} x {obj['height']}"))
                for x, z, tid in obj["base_chests"]:
                    self.field_tree.insert("", "end", text=f"基础宝箱 ({x}, {z})", values=("tid", "—", tid), tags=("added",))
            else:
                self.field_tree.insert("", "end", text="偏移 / 尺寸", values=(
                    "info", f"offset=({obj.get('offsetX', 0)}, {obj.get('offsetZ', 0)})",
                    f"{obj.get('sizeX', 0)} x {obj.get('sizeZ', 0)}",
                ))
                for u in obj.get("unders", []):
                    tag = ("added",) if "宝箱" in u.get("tid", "") else ()
                    self.field_tree.insert(
                        "", "end", text=f"under ({u.get('x')}, {u.get('z')})",
                        values=("tid", "—", u.get("tid", "")), tags=tag,
                    )
                for u in obj.get("uppers", []):
                    self.field_tree.insert(
                        "", "end", text=f"upper ({u.get('x')}, {u.get('z')})",
                        values=("tid", "—", u.get("tid", "")),
                    )
            self.json_text.insert("1.0", json.dumps(obj, ensure_ascii=False, indent=2))
            return

        mod_suffix = "  [Mod生效版本]" if (self._mode.get() == "browse" and self._current_bin_is_mod) else ""
        title = f"{ent['table']}  /  {ent['group'] + ' / ' if ent['group'] else ''}{ent['key']}  [{ent['status']}]{mod_suffix}"
        self.detail_title.configure(text=title)
        v_row: gb.Row | None = ent.get("v_row")
        m_row: gb.Row | None = ent.get("m_row")
        fields: list[gb.FieldDef] = ent.get("fields", [])
        only_changed = self._only_changed_fields.get()

        for fdef in fields:
            uname = fdef.unique_name
            vv = _norm(v_row.values.get(uname)) if v_row else None
            mv = _norm(m_row.values.get(uname)) if m_row else None
            changed = v_row is not None and m_row is not None and vv != mv
            if only_changed and not changed and ent["status"] == "修改":
                continue
            tag = ("changed",) if changed else (("added",) if ent["status"] == "新增" else ())
            self.field_tree.insert(
                "", "end", text=uname,
                values=(fdef.ftype, _fmt_val(vv) if v_row else "—", _fmt_val(mv) if m_row else "—"),
                tags=tag,
            )

        payload: dict[str, Any] = {"table": ent["table"], "group": ent["group"], "status": ent["status"], "key": ent["key"]}
        if ent.get("diff"):
            payload["changes"] = ent["diff"]
        if m_row:
            payload["data"] = gb.row_to_dict(m_row)
        elif v_row:
            payload["vanilla_data"] = gb.row_to_dict(v_row)
        self.json_text.insert("1.0", json.dumps(payload, ensure_ascii=False, indent=2))
