"""mod_merge_ui_preview_panel.py - Mixin for portrait/icon preview decoding, rendering, and item detail dialogs."""
from __future__ import annotations

import io
from pathlib import Path
import queue
import threading
import tkinter as tk
from tkinter import ttk
from typing import Any

import mod_merge as mm
import mod_merge_bin_structure as mmbs
import mod_merge_dispos as mmd
import mod_merge_face as mmf
import mod_merge_icon as mmi
import mod_merge_msbt as mmm
import mod_merge_terrain as mmt
from mod_ui_theme import style_text_widget


class ModMergePreviewPanelMixin:
    """Texture preview worker/cache, 3-slot rendering, zoom dialog, and item detail formatting."""

    def _cancel_face_preview_poll(self) -> None:
        if self._face_preview_poll_after_id is not None:
            try:
                self.after_cancel(self._face_preview_poll_after_id)
            except tk.TclError:
                pass
            self._face_preview_poll_after_id = None

    def _clear_face_preview_state(
        self,
        *,
        clear_cache: bool = True,
        close_zooms: bool = False,
        stop_worker: bool = False,
    ) -> None:
        self._face_preview_req_seq += 1
        self._face_preview_loading = False
        self._face_preview_item_iid = None
        self._cancel_face_preview_poll()
        with self._face_preview_cond:
            self._face_preview_pending_job = None
            if stop_worker:
                self._face_preview_stop = True
            self._face_preview_cond.notify_all()
        while True:
            try:
                self._face_preview_queue.get_nowait()
            except queue.Empty:
                break
        for k in ("base", "a", "b"):
            self._face_preview_results[k] = None
            self._face_preview_photos[k] = None
        for jk in ("job_base", "job_clr"):
            self._face_preview_results.pop(jk, None)
        self._hide_job_composite_strip()
        if clear_cache:
            self._face_preview_cache.clear()
        if close_zooms:
            for win in list(self._face_zoom_windows):
                try:
                    if win.winfo_exists():
                        win.destroy()
                except tk.TclError:
                    pass
            self._face_zoom_windows.clear()

    def _ensure_face_preview_worker(self) -> None:
        with self._face_preview_cond:
            if self._face_preview_stop:
                return
            if self._face_preview_worker_thread is not None and self._face_preview_worker_thread.is_alive():
                return
            t = threading.Thread(target=self._face_preview_worker_loop, daemon=True)
            self._face_preview_worker_thread = t
            self._face_preview_worker_starts += 1
            t.start()

    def _face_preview_worker_loop(self) -> None:
        while True:
            with self._face_preview_cond:
                while not self._face_preview_stop and self._face_preview_pending_job is None:
                    self._face_preview_cond.wait()
                if self._face_preview_stop:
                    return
                job = self._face_preview_pending_job
                self._face_preview_pending_job = None
            if job is None:
                continue
            gen, req_seq, iid, rel_path, sarc_entry, tex_name, side_jobs = job
            out: dict[str, tuple[tuple[Any, ...] | None, mmf.DecodedFacePreview | None]] = {}
            aborted = False
            for side, job_spec in side_jobs.items():
                if self._face_preview_stop or gen != self._analysis_gen or req_seq != self._face_preview_req_seq:
                    aborted = True
                    break
                if len(job_spec) == 5:
                    ckey, arc_p, slbl, exp_sha, j_tex_name = job_spec
                else:
                    ckey, arc_p, slbl, exp_sha = job_spec
                    j_tex_name = tex_name
                res = mmf.decode_face_texture_from_disk(
                    arc_p,
                    sarc_entry,
                    j_tex_name,
                    rel_path=rel_path,
                    side_label=slbl,
                    expected_file_sha256=exp_sha or None,
                )
                out[side] = (ckey, res)
            if not aborted and not self._face_preview_stop and gen == self._analysis_gen and req_seq == self._face_preview_req_seq:
                self._face_preview_queue.put((gen, req_seq, iid, out))

    def is_face_preview_loading(self) -> bool:
        return self._face_preview_loading

    def _format_item_detail(self, item: mm.MergeItem, *, include_full_snapshot: bool = False) -> str:
        if isinstance(item.dispos_meta, dict):
            ch = self._choices.get(item.conflict_id) if item.conflict_id else None
            txt = mmd.format_dispos_detail(
                rel_path=item.rel_path,
                group=item.group,
                row_display=item.row_display or item.row_key,
                field_display=item.field_display or item.field,
                dispos_meta=item.dispos_meta,
                choice=ch,
                reason=item.reason,
                include_full_snapshot=include_full_snapshot,
            )
            extra_reuse = self._format_item_reuse_lines(item)
            return f"{txt}\n{extra_reuse}" if extra_reuse else txt
        if isinstance(item.struct_meta, dict):
            ch = self._choices.get(item.conflict_id) if item.conflict_id else None
            txt = mmbs.format_struct_detail(
                rel_path=item.rel_path,
                table=item.table,
                group=item.group,
                row_display=item.row_display or item.row_key,
                field_display=item.field_display or item.field,
                struct_meta=item.struct_meta,
                choice=ch,
                a_val=item.a_val,
                b_val=item.b_val,
                base_val=item.base_val,
                reason=item.reason,
                include_full_snapshot=include_full_snapshot,
            )
            extra_reuse = self._format_item_reuse_lines(item)
            return f"{txt}\n{extra_reuse}" if extra_reuse else txt
        if item.table == mm.RESOURCE_TABLE_NAME and isinstance(item.resource_meta, dict):
            _res_short, status_txt, _tag = self._effective_item_result_and_status(item)
            rmeta = item.resource_meta
            base_d = rmeta.get("base_digest")
            a_d = rmeta.get("a_digest")
            b_d = rmeta.get("b_digest")

            def _fmt_dig_full(dig: Any, absent_txt: str) -> str:
                if isinstance(dig, mm.FileDigest):
                    return f"{dig.size} B  |  SHA-256: {dig.sha256}"
                return absent_txt

            absent_mod_lbl = "沿用原版" if isinstance(base_d, mm.FileDigest) else "（无）"
            ch = self._choices.get(item.conflict_id) if item.conflict_id else None
            if item.kind == "conflict":
                if ch == mm.CHOICE_A:
                    impact = f"采用 A（导出写入：{_fmt_dig_full(a_d, absent_mod_lbl)}）"
                elif ch == mm.CHOICE_B:
                    impact = f"采用 B（导出写入：{_fmt_dig_full(b_d, absent_mod_lbl)}）"
                elif ch == mm.CHOICE_BASE:
                    if item.base_absent:
                        impact = f"{mm.RESOURCE_DROP_ADDED_DISPLAY}（放弃新增，不复制原版，不写入删除标记，记录到 reverted_paths）"
                    else:
                        impact = f"{mm.RESOURCE_REVERT_BASE_DISPLAY}（不复制原版，不写入删除标记，记录到 reverted_paths）"
                else:
                    impact = "（待选择）"
            elif item.kind == "auto":
                impact = str(item.auto_result or "")
            else:
                impact = _res_short

            lines = [
                f"文件：{item.rel_path}    状态：{status_txt}",
                f"类型：{mm.RESOURCE_TABLE_NAME} / {mm.RESOURCE_FIELD_DISPLAY}",
                f"相对路径：{item.rel_path}  |  文件名：{item.row_key}",
                f"【原版】{_fmt_dig_full(base_d, '（无原版）')}",
                f"【Mod A】{_fmt_dig_full(a_d, absent_mod_lbl)}",
                f"【Mod B】{_fmt_dig_full(b_d, absent_mod_lbl)}",
                f"选择结果与导出影响：{impact}",
                "风险提示：普通资源按整个文件覆盖处理（原样保留所选来源的全部字节，不解压、转码、重压缩或拼接），工具不检查内部格式与兼容性。",
            ]
            if item.reason:
                lines.append(f"说明/原因：{item.reason}")
            extra_reuse = self._format_item_reuse_lines(item)
            if extra_reuse:
                lines.append(extra_reuse)
            return "\n".join(lines)
        res_txt, status_txt, _tag = self._effective_item_result_and_status(item)
        if item.kind == "conflict" and item.conflict_id:
            ch = self._choices.get(item.conflict_id)
            if ch == mm.CHOICE_A:
                res_full = mm.format_value_full(item.a_val)
            elif ch == mm.CHOICE_B:
                res_full = mm.format_value_full(item.b_val)
            elif ch == mm.CHOICE_BASE:
                if item.table == "MSBT" and item.base_absent:
                    res_full = mmm.MSBT_DROP_ADDED_DISPLAY
                elif item.table == "地形" and item.base_absent:
                    res_full = mmt.TERRAIN_DROP_ADDED_DISPLAY
                elif item.table == "头像" and item.base_absent:
                    res_full = mmf.FACE_DROP_ADDED_DISPLAY
                elif item.table == "图标" and item.base_absent:
                    res_full = mmi.ICON_DROP_ADDED_DISPLAY
                else:
                    res_full = mm.format_value_full(item.base_val)
            else:
                res_full = "（待选择）"
        elif item.kind == "auto":
            res_full = mm.format_value_full(item.auto_result)
        else:
            res_full = res_txt

        lines = [
            f"文件：{item.rel_path}    状态：{status_txt}",
            f"定位：表={item.table or '—'}  |  分组={item.group or '—'}  |  对象={item.row_display or item.row_key or '—'}  |  字段={item.field_display or item.field or '—'}",
        ]
        fmeta = item.face_meta if item.table == "头像" else None
        imeta = item.icon_meta if item.table == "图标" else None
        if fmeta and (fmeta.get("base_summary") or fmeta.get("a_summary") or fmeta.get("b_summary")):
            b_src_lbl = str(fmeta.get("baseline_source_label") or "无原版头像包")
            lines.append(f"基线来源：{b_src_lbl}  |  内部条目：{fmeta.get('sarc_entry') or mmf.TARGET_BNTX_ENTRY}")
            diff_attrs = fmeta.get("diff_attrs") or ()
            if diff_attrs:
                lines.append(f"差异属性：{'、'.join(diff_attrs)}")
            for lbl, key in (("原版", "base_summary"), ("Mod A", "a_summary"), ("Mod B", "b_summary")):
                sm = fmeta.get(key)
                if isinstance(sm, mmf.FaceTextureSummary):
                    lines.append(f"【{lbl}】{sm.full_display()}")
                else:
                    raw_v = item.base_val if key == "base_summary" else (item.a_val if key == "a_summary" else item.b_val)
                    lines.append(f"【{lbl}】{mm.format_value_full(raw_v)}")
            lines.append(f"结果：{res_full}")
            if mmf.FACE_DELETED_DISPLAY in res_full or item.status in ("face_del_a", "face_del_b", "face_del_same"):
                lines.append("删除提示：删除仅从此指定头像包移除该贴图，不承诺游戏中的显示或回退结果。")
        elif imeta and (imeta.get("base_summary") or imeta.get("a_summary") or imeta.get("b_summary")):
            b_src_lbl = str(imeta.get("baseline_source_label") or "无原版图标包")
            pack_lbl = str(imeta.get("pack_label") or "图标")
            lines.append(
                f"分类：{pack_lbl}  |  基线来源：{b_src_lbl}  |  内部条目：{imeta.get('sarc_entry') or mmi.TARGET_BNTX_ENTRY}"
            )
            role = str(imeta.get("layer_role") or "")
            partner_name = str(imeta.get("partner_name") or "")
            if role:
                lines.append(f"兵种分层：{mmi.job_layer_role_label(role)}  |  对应层：{partner_name or '无'}")
            diff_attrs = imeta.get("diff_attrs") or ()
            if diff_attrs:
                lines.append(f"差异属性：{'、'.join(diff_attrs)}")
            for lbl, key in (("原版", "base_summary"), ("Mod A", "a_summary"), ("Mod B", "b_summary")):
                sm = imeta.get(key)
                if isinstance(sm, mmf.FaceTextureSummary):
                    lines.append(f"【{lbl}】{sm.full_display()}")
                else:
                    raw_v = item.base_val if key == "base_summary" else (item.a_val if key == "a_summary" else item.b_val)
                    lines.append(f"【{lbl}】{mm.format_value_full(raw_v)}")
            lines.append(f"结果：{res_full}")
            if mmi.ICON_DELETED_DISPLAY in res_full or item.status in ("icon_del_a", "icon_del_b", "icon_del_same"):
                lines.append("删除提示：删除仅从此指定图标包移除该贴图，不承诺游戏中的显示或回退结果。")
            lines.extend(
                mmi.format_icon_refs_detail(
                    list(imeta.get("refs") or ()),
                    max_items=(None if include_full_snapshot else 80),
                )
            )
        else:
            lines.extend([
                f"原版：{mm.format_value_full(item.base_val)}",
                f"Mod A：{mm.format_value_full(item.a_val)}",
                f"Mod B：{mm.format_value_full(item.b_val)}",
                f"结果：{res_full}",
            ])
        if item.reason:
            lines.append(f"说明/原因：{item.reason}")
        extra_reuse = self._format_item_reuse_lines(item)
        if extra_reuse:
            lines.append(extra_reuse)
        return "\n".join(lines)

    def _hide_face_preview_panel(self) -> None:
        self._hide_job_composite_strip()
        if self._face_preview_frame.winfo_manager():
            self._face_preview_frame.pack_forget()

    def _show_face_preview_panel(self) -> None:
        if not self._face_preview_frame.winfo_manager():
            self._face_preview_frame.pack(fill="x", pady=(6, 0), before=self._det_hdr_frame)

    def _pil_to_tk_photo_main(
        self,
        pil_img: Any,
        max_w: int,
        max_h: int,
        *,
        upscale_icon: bool = False,
        checkerboard: bool = False,
    ) -> tk.PhotoImage:
        from PIL import Image as _PILImage

        img = pil_img
        if img.mode != "RGBA":
            img = img.convert("RGBA")
        w, h = img.size
        if max_w > 0 and max_h > 0:
            if upscale_icon and w <= 64 and h <= 64:
                scale = max(1, min(max_w // max(1, w), max_h // max(1, h)))
                nw = max(1, w * scale)
                nh = max(1, h * scale)
                if (nw, nh) != (w, h):
                    img = img.resize((nw, nh), _PILImage.Resampling.NEAREST)
            else:
                scale = min(max_w / max(1, w), max_h / max(1, h), 1.0)
                nw = max(1, int(round(w * scale)))
                nh = max(1, int(round(h * scale)))
                if (nw, nh) != (w, h):
                    img = img.resize((nw, nh), _PILImage.Resampling.LANCZOS)
        if checkerboard:
            cw, ch = img.size
            bg = _PILImage.new("RGBA", (cw, ch), (225, 225, 225, 255))
            cell = 8
            dark = (182, 182, 182, 255)
            for yy in range(0, ch, cell):
                for xx in range(0, cw, cell):
                    if ((xx // cell) + (yy // cell)) % 2 == 1:
                        bg.paste(dark, (xx, yy, min(cw, xx + cell), min(ch, yy + cell)))
            img = _PILImage.alpha_composite(bg, img)
        buf = io.BytesIO()
        img.save(buf, format="PNG", compress_level=1)
        return tk.PhotoImage(data=buf.getvalue())

    def _on_toggle_preview_checker(self) -> None:
        iid = self._face_preview_item_iid
        item = self._item_by_iid.get(iid) if iid is not None else None
        if item is not None and self._plan is not None:
            self._update_face_preview_for_item(iid, item)

    @staticmethod
    def _preview_meta_for_item(item: mm.MergeItem) -> tuple[dict[str, Any] | None, str, bool]:
        if item.table == "头像" and isinstance(item.face_meta, dict):
            return item.face_meta, "头像", False
        if item.table == "图标" and isinstance(item.icon_meta, dict):
            return item.icon_meta, str(item.icon_meta.get("pack_label") or "图标"), True
        return None, "", False

    def _put_face_cache(self, key: tuple[Any, ...], val: mmf.DecodedFacePreview) -> None:
        self._face_preview_cache[key] = val
        self._face_preview_cache.move_to_end(key)
        while len(self._face_preview_cache) > self._face_preview_cache_max:
            self._face_preview_cache.popitem(last=False)

    def _resolve_face_side_spec(
        self,
        item: mm.MergeItem,
        side: str,
    ) -> tuple[str, mmf.FaceTextureSummary | None, Path | None, str]:
        """Return `(source_badge, summary, arc_disk_path_to_decode, file_sha256)` for one side."""
        plan = self._plan
        pmeta, _plbl, _is_icon = self._preview_meta_for_item(item)
        fmeta = pmeta or {}
        if side == "base":
            sm = fmeta.get("base_summary")
            tier = str(fmeta.get("baseline_tier") or "none")
            bp = fmeta.get("baseline_path")
            bsha = str(fmeta.get("baseline_sha256") or "")
            if tier == "romfs":
                badge = "来源：外置只读 RomFS"
            elif tier == "vanilla":
                badge = "来源：原版基线"
            else:
                badge = "来源：无原版包"
            return badge, sm, (Path(bp) if bp is not None else None), bsha

        assert plan is not None
        is_a = side == "a"
        sm = fmeta.get("a_summary" if is_a else "b_summary")
        fmap = plan.mod_a_files if is_a else plan.mod_b_files
        mroot = plan.mod_a_root if is_a else plan.mod_b_root
        mlbl = "Mod A" if is_a else "Mod B"
        if isinstance(sm, mmf.FaceTextureSummary) and sm.state == "inherited_vanilla":
            bp = fmeta.get("baseline_path")
            bsha = str(fmeta.get("baseline_sha256") or "")
            return f"来源：{mlbl}（未提供包，沿用原版）", sm, (Path(bp) if bp is not None else None), bsha
        dig = fmap.get(item.rel_path)
        if dig is None:
            return f"来源：{mlbl}（未提供包）", sm, None, ""
        return f"来源：{mlbl}（{dig.source_rel}）", sm, (mroot / dig.source_rel), dig.sha256

    def _resolve_job_layer_disk_source(
        self,
        item: mm.MergeItem,
        src_tag: str,
    ) -> tuple[Path | None, str]:
        """Return `(arc_disk_path, sha256)` for one decided job layer source (`van`/`a`/`b`/`same`)."""
        plan = self._plan
        if plan is None:
            return None, ""
        pmeta = item.icon_meta or {}
        if src_tag == "van":
            bp = pmeta.get("baseline_path")
            bsha = str(pmeta.get("baseline_sha256") or "")
            return (Path(bp) if bp is not None else None), bsha
        is_a = src_tag in ("a", "same")
        fmap = plan.mod_a_files if is_a else plan.mod_b_files
        mroot = plan.mod_a_root if is_a else plan.mod_b_root
        dig = fmap.get(item.rel_path)
        if dig is None:
            # Whole-pack absent side inherits vanilla
            bp = pmeta.get("baseline_path")
            bsha = str(pmeta.get("baseline_sha256") or "")
            return (Path(bp) if bp is not None else None), bsha
        return mroot / dig.source_rel, dig.sha256

    def _hide_job_composite_strip(self) -> None:
        self._job_comp_photo = None
        if self._job_comp_frame.winfo_manager():
            self._job_comp_frame.pack_forget()

    def _update_job_composite_strip(self, item: mm.MergeItem, *, loading: bool = False) -> None:
        plan = self._plan
        imeta = item.icon_meta if item.table == "图标" else None
        if (
            plan is None
            or not isinstance(imeta, dict)
            or imeta.get("pack_kind") != "job"
            or not imeta.get("texture_name")
        ):
            self._hide_job_composite_strip()
            return
        tname = str(imeta["texture_name"])
        base_name = mmi.job_pair_base_name(tname)
        snap = plan.icon_job_pairs.get(base_name)
        if snap is None:
            self._hide_job_composite_strip()
            return
        if not self._job_comp_frame.winfo_manager():
            self._job_comp_frame.pack(fill="x", pady=(0, 4))

        b_eff, b_src, b_unres = mmi._pick_summary_for_decision(
            snap.base_decision_kind, snap.base_conflict_id,
            snap.base_vanilla, snap.base_a, snap.base_b, self._choices,
        )
        c_eff, c_src, c_unres = mmi._pick_summary_for_decision(
            snap.clr_decision_kind, snap.clr_conflict_id,
            snap.clr_vanilla, snap.clr_a, snap.clr_b, self._choices,
        )
        src_lbl = {"van": "原版", "a": "Mod A", "b": "Mod B", "same": "两侧一致", "del": "已删除", "unresolved": "待选"}
        info = f"当前决策合成预览（tint=(82,160,255)）｜ 主图 {base_name}：{src_lbl.get(b_src, b_src)}  |  着色层 {snap.clr_name}：{src_lbl.get(c_src, c_src)}"
        if b_unres or c_unres:
            self._job_comp_photo = None
            self._job_comp_img_lbl.configure(image="", text=mmi.ICON_PENDING_LAYER_DISPLAY, width=14, height=4)
            self._job_comp_info_lbl.configure(text=info + "  （未解决关联层，暂不合成）")
            return
        if b_eff is None or not b_eff.has_texture:
            self._job_comp_photo = None
            lbl_txt = mmi.ICON_MISSING_LAYER_DISPLAY if (c_eff is not None and c_eff.has_texture) else mmi.ICON_DELETED_DISPLAY
            self._job_comp_img_lbl.configure(image="", text=lbl_txt, width=14, height=4)
            self._job_comp_info_lbl.configure(text=info)
            return
        if loading:
            self._job_comp_photo = None
            self._job_comp_img_lbl.configure(image="", text="正在合成…", width=14, height=4)
            self._job_comp_info_lbl.configure(text=info)
            return
        b_dec = self._face_preview_results.get("job_base")
        c_dec = self._face_preview_results.get("job_clr")
        if b_dec is None or not b_dec.ok or b_dec.pil_image is None:
            self._job_comp_photo = None
            self._job_comp_img_lbl.configure(image="", text=mmi.ICON_UNDECODABLE_DISPLAY, width=14, height=4)
            self._job_comp_info_lbl.configure(text=info + (f"  （{b_dec.error_reason}）" if b_dec else ""))
            return
        clr_pil = (c_dec.pil_image if (c_eff and c_eff.has_texture and c_dec and c_dec.ok) else None)
        if c_eff and c_eff.has_texture and clr_pil is None:
            self._job_comp_photo = None
            self._job_comp_img_lbl.configure(image="", text=mmi.ICON_UNDECODABLE_DISPLAY, width=14, height=4)
            self._job_comp_info_lbl.configure(text=info + "  （着色层解码失败，无法合成）")
            return
        try:
            comp_img = mmi.composite_job_icon_preview(b_dec.pil_image, clr_pil, tint_rgb=(82, 160, 255))
            photo = self._pil_to_tk_photo_main(
                comp_img, 96, 96, upscale_icon=True, checkerboard=self._preview_checker_var.get()
            )
            self._job_comp_photo = photo
            self._job_comp_img_lbl.configure(image=photo, text="", width=100, height=100)
            note = "（无着色层，仅显示主图）" if clr_pil is None else ""
            if {b_src, c_src} == {"a", "b"}:
                note = "（跨来源混合）"
            self._job_comp_info_lbl.configure(text=f"{info} {note}".strip())
        except Exception as exc:
            self._job_comp_photo = None
            self._job_comp_img_lbl.configure(image="", text=f"{mmi.ICON_UNDECODABLE_DISPLAY}\n{exc}", width=14, height=4)
            self._job_comp_info_lbl.configure(text=info)

    def _render_face_slot(
        self,
        side: str,
        badge: str,
        summary: mmf.FaceTextureSummary | None,
        decoded: mmf.DecodedFacePreview | None,
        *,
        loading: bool = False,
        is_icon: bool = False,
    ) -> None:
        slot = self._face_slots[side]
        slot["source"].configure(text=badge)
        img_lbl: tk.Label = slot["image"]
        meta_lbl: ttk.Label = slot["meta"]
        zoom_btn: ttk.Button = slot["zoom_btn"]

        if summary is None:
            self._face_preview_photos[side] = None
            img_lbl.configure(image="", text="无贴图预览", width=22, height=7)
            meta_lbl.configure(text="")
            zoom_btn.configure(state="disabled")
            return

        if not summary.has_texture:
            self._face_preview_photos[side] = None
            if summary.state == "absent_vanilla":
                ph = mmf.FACE_ABSENT_VANILLA_DISPLAY
            elif summary.state == "deleted":
                ph = f"{mmf.FACE_DELETED_DISPLAY}\n（仅从此包移除）"
            else:
                ph = mmf.FACE_ABSENT_SIDE_DISPLAY
            img_lbl.configure(image="", text=ph, width=22, height=7)
            meta_lbl.configure(text=summary.short_display())
            zoom_btn.configure(state="disabled")
            return

        short_meta = (
            f"{summary.width}×{summary.height} · {summary.fmt_name} · mip={summary.mip_cnt}\n"
            f"数据:{summary.data_sha256[:10]}  属性:{summary.attr_sha256[:8]}"
        )
        meta_lbl.configure(text=short_meta)

        if loading:
            self._face_preview_photos[side] = None
            img_lbl.configure(image="", text="正在解码缩略图…", width=22, height=7)
            zoom_btn.configure(state="disabled")
            return

        if decoded is None:
            self._face_preview_photos[side] = None
            img_lbl.configure(image="", text=mmf.FACE_UNDECODABLE_DISPLAY, width=22, height=7)
            zoom_btn.configure(state="disabled")
            return

        if decoded.ok and decoded.pil_image is not None:
            try:
                photo = self._pil_to_tk_photo_main(
                    decoded.pil_image,
                    112,
                    112,
                    upscale_icon=is_icon,
                    checkerboard=self._preview_checker_var.get() if is_icon else False,
                )
                self._face_preview_photos[side] = photo
                img_lbl.configure(image=photo, text="", width=116, height=116)
                zoom_btn.configure(state="normal")
                return
            except Exception as exc:
                self._face_preview_photos[side] = None
                img_lbl.configure(
                    image="",
                    text=f"{mmf.FACE_UNDECODABLE_DISPLAY}\n{exc}",
                    width=22,
                    height=7,
                )
                zoom_btn.configure(state="disabled")
                return

        self._face_preview_photos[side] = None
        err_msg = decoded.error_reason or "解码失败"
        if decoded.stale:
            disp_msg = err_msg
        else:
            disp_msg = f"{mmf.FACE_UNDECODABLE_DISPLAY}\n{err_msg}"
        img_lbl.configure(
            image="",
            text=disp_msg,
            width=22,
            height=7,
        )
        zoom_btn.configure(state="disabled")

    def _update_face_result_banner(self, item: mm.MergeItem) -> None:
        res_txt, status_txt, _tag = self._effective_item_result_and_status(item)
        pmeta, plbl, is_icon = self._preview_meta_for_item(item)
        fmeta = pmeta or {}
        diffs = fmeta.get("diff_attrs") or ()
        diff_note = f"  |  差异属性：{'、'.join(diffs)}" if diffs else ""
        extra_note = ""
        if item.kind == "conflict" and item.conflict_id:
            ch = self._choices.get(item.conflict_id)
            if ch == mm.CHOICE_A:
                adopt = "当前结果：采用 Mod A"
            elif ch == mm.CHOICE_B:
                adopt = "当前结果：采用 Mod B"
            elif ch == mm.CHOICE_BASE:
                drop_lbl = mmi.ICON_DROP_ADDED_DISPLAY if is_icon else mmf.FACE_DROP_ADDED_DISPLAY
                adopt = f"当前结果：恢复原版（{drop_lbl}）" if item.base_absent else "当前结果：恢复原版"
            else:
                adopt = "当前结果：待选择（请在上方选择 采用 A / 采用 B / 恢复原版）"
        else:
            adopt = f"当前结果：{status_txt}（{res_txt}）"
        if (
            mmf.FACE_DELETED_DISPLAY in res_txt
            or item.status in ("face_del_a", "face_del_b", "face_del_same", "icon_del_a", "icon_del_b", "icon_del_same")
        ):
            extra_note = "  |  提示：删除仅从本包移除，不承诺游戏内回退效果"
        if is_icon and fmeta.get("refs_summary"):
            extra_note += f"  |  {fmeta['refs_summary']}"
        self._face_result_lbl.configure(text=f"{adopt}{diff_note}{extra_note}")

    def _update_face_preview_for_item(self, iid: str, item: mm.MergeItem) -> None:
        pmeta, plbl, is_icon = self._preview_meta_for_item(item)
        if (
            self._plan is None
            or not pmeta
            or pmeta.get("sarc_entry") != mmf.TARGET_BNTX_ENTRY
            or not pmeta.get("texture_name")
            or (pmeta.get("base_summary") is None and pmeta.get("a_summary") is None and pmeta.get("b_summary") is None)
        ):
            self._clear_face_preview_state(clear_cache=False, close_zooms=False)
            self._hide_job_composite_strip()
            self._hide_face_preview_panel()
            return

        self._face_preview_title_lbl.configure(text=f"{plbl}贴图三图对比（点击缩略图可放大）")
        self._show_face_preview_panel()
        self._update_face_result_banner(item)

        self._face_preview_req_seq += 1
        req_seq = self._face_preview_req_seq
        gen = self._analysis_gen
        self._face_preview_item_iid = iid
        self._cancel_face_preview_poll()

        sarc_entry = str(pmeta.get("sarc_entry") or mmf.TARGET_BNTX_ENTRY)
        tex_name = str(pmeta.get("texture_name") or "")
        rel_path = item.rel_path

        jobs: dict[str, tuple[Any, ...]] = {}
        side_specs: dict[str, tuple[str, mmf.FaceTextureSummary | None, Path | None, str]] = {}
        for side in ("base", "a", "b"):
            badge, sm, arc_p, fsha = self._resolve_face_side_spec(item, side)
            side_specs[side] = (badge, sm, arc_p, fsha)
            if sm is None or not sm.has_texture or arc_p is None:
                self._face_preview_results[side] = None
                self._render_face_slot(side, badge, sm, None, loading=False, is_icon=is_icon)
                continue
            cache_key = (gen, side, str(arc_p), fsha, sarc_entry, tex_name)
            cached = self._face_preview_cache.get(cache_key)
            if cached is not None:
                self._face_preview_cache.move_to_end(cache_key)
                self._face_preview_results[side] = cached
                self._render_face_slot(side, badge, sm, cached, loading=False, is_icon=is_icon)
            else:
                self._face_preview_results[side] = None
                self._render_face_slot(side, badge, sm, None, loading=True, is_icon=is_icon)
                jobs[side] = (cache_key, arc_p, f"{side}:{rel_path}", fsha, tex_name)

        # For Job icons, also queue decided base + _Clr layers for composite preview
        comp_loading = False
        if is_icon and pmeta.get("pack_kind") == "job" and self._plan is not None:
            base_name = mmi.job_pair_base_name(tex_name)
            snap = self._plan.icon_job_pairs.get(base_name)
            if snap is not None:
                for slot_k, l_name, dk, l_cid, sv, sa, sb in (
                    ("job_base", base_name, snap.base_decision_kind, snap.base_conflict_id, snap.base_vanilla, snap.base_a, snap.base_b),
                    ("job_clr", snap.clr_name, snap.clr_decision_kind, snap.clr_conflict_id, snap.clr_vanilla, snap.clr_a, snap.clr_b),
                ):
                    eff_sm, eff_src, is_unres = mmi._pick_summary_for_decision(dk, l_cid, sv, sa, sb, self._choices)
                    if is_unres or eff_sm is None or not eff_sm.has_texture:
                        self._face_preview_results.pop(slot_k, None)
                        continue
                    arc_p, fsha = self._resolve_job_layer_disk_source(item, eff_src)
                    if arc_p is None:
                        self._face_preview_results.pop(slot_k, None)
                        continue
                    ck = (gen, eff_src, str(arc_p), fsha, sarc_entry, l_name)
                    cached = self._face_preview_cache.get(ck)
                    if cached is not None:
                        self._face_preview_cache.move_to_end(ck)
                        self._face_preview_results[slot_k] = cached
                    else:
                        self._face_preview_results.pop(slot_k, None)
                        jobs[slot_k] = (ck, arc_p, f"{eff_src}:{rel_path}", fsha, l_name)
                        comp_loading = True
        self._update_job_composite_strip(item, loading=comp_loading)

        has_any_ok = any(
            res is not None and res.ok and res.pil_image is not None
            for s_k, res in self._face_preview_results.items()
            if s_k in ("base", "a", "b")
        )
        self._face_zoom_all_btn.configure(state="normal" if has_any_ok else "disabled")

        if not jobs:
            self._face_preview_loading = False
            with self._face_preview_cond:
                self._face_preview_pending_job = None
            return

        self._face_preview_loading = True
        self._ensure_face_preview_worker()
        with self._face_preview_cond:
            self._face_preview_pending_job = (gen, req_seq, iid, rel_path, sarc_entry, tex_name, jobs)
            self._face_preview_cond.notify()
        self._face_preview_poll_after_id = self.after(25, self._poll_face_preview_worker)

    def _poll_face_preview_worker(self) -> None:
        self._face_preview_poll_after_id = None
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return

        drained: list[
            tuple[int, int, str, dict[str, tuple[tuple[Any, ...] | None, mmf.DecodedFacePreview | None]]]
        ] = []
        while True:
            try:
                drained.append(self._face_preview_queue.get_nowait())
            except queue.Empty:
                break

        matched = None
        for entry in drained:
            if entry[0] == self._analysis_gen and entry[1] == self._face_preview_req_seq:
                matched = entry

        if matched is None:
            if self._face_preview_loading:
                self._face_preview_poll_after_id = self.after(25, self._poll_face_preview_worker)
            return

        self._face_preview_loading = False
        _gen, _req_seq, iid, out = matched
        if iid != self._face_preview_item_iid:
            return
        item = self._item_by_iid.get(iid)
        if item is None or self._plan is None:
            return
        _pmeta, _plbl, is_icon = self._preview_meta_for_item(item)

        for side, (ckey, res) in out.items():
            if ckey is not None and res is not None and not res.stale:
                self._put_face_cache(ckey, res)
            self._face_preview_results[side] = res
            if side in ("base", "a", "b"):
                badge, sm, _arc_p, _fsha = self._resolve_face_side_spec(item, side)
                self._render_face_slot(side, badge, sm, res, loading=False, is_icon=is_icon)
        if is_icon:
            self._update_job_composite_strip(item, loading=False)

        has_any_ok = any(
            res is not None and res.ok and res.pil_image is not None
            for s_k, res in self._face_preview_results.items()
            if s_k in ("base", "a", "b")
        )
        self._face_zoom_all_btn.configure(state="normal" if has_any_ok else "disabled")

    def open_face_zoom_dialog(self, side: str | None = None) -> tk.Toplevel | None:
        """Open a large-size portrait/icon comparison/inspection window for one side or all available sides."""
        iid = self._face_preview_item_iid
        item = self._item_by_iid.get(iid) if iid is not None else None
        pmeta, plbl, is_icon = self._preview_meta_for_item(item) if item is not None else (None, "", False)
        if item is None or self._plan is None or pmeta is None:
            return None

        sides = [side] if side in ("base", "a", "b") else ["base", "a", "b"]
        valid_sides = [
            s for s in sides
            if self._face_preview_results.get(s) is not None
            and self._face_preview_results[s].ok  # type: ignore[union-attr]
            and self._face_preview_results[s].pil_image is not None  # type: ignore[union-attr]
        ]
        if not valid_sides:
            return None

        win = tk.Toplevel(self)
        win.title(f"{plbl}放大预览 · {item.group} / {item.row_display or item.row_key}")
        win.transient(self.winfo_toplevel())
        self._face_zoom_windows.append(win)

        def _on_close() -> None:
            if win in self._face_zoom_windows:
                self._face_zoom_windows.remove(win)
            try:
                win.destroy()
            except tk.TclError:
                pass

        win.protocol("WM_DELETE_WINDOW", _on_close)
        body = ttk.Frame(win, style="Card.TFrame", padding=10)
        body.pack(fill="both", expand=True)

        photos: list[tk.PhotoImage] = []
        win._zoom_photos = photos  # type: ignore[attr-defined]
        titles = {"base": "原版", "a": "Mod A", "b": "Mod B"}
        max_dim = 350 if len(valid_sides) == 1 else 280
        for col_i, s in enumerate(valid_sides):
            res = self._face_preview_results[s]
            assert res is not None and res.pil_image is not None
            badge, sm, _arc_p, _fsha = self._resolve_face_side_spec(item, s)
            col_f = ttk.Frame(body, style="Card.TFrame", padding=6)
            col_f.grid(row=0, column=col_i, sticky="n", padx=(0 if col_i == 0 else 8, 0))
            ttk.Label(col_f, text=f"{titles[s]} · {badge}", style="SectionTitle.TLabel").pack(anchor="w")
            photo = self._pil_to_tk_photo_main(
                res.pil_image,
                max_dim,
                max_dim,
                upscale_icon=is_icon,
                checkerboard=self._preview_checker_var.get() if is_icon else False,
            )
            photos.append(photo)
            tk.Label(col_f, image=photo, relief="solid", borderwidth=1).pack(pady=6)
            if sm is not None:
                ttk.Label(
                    col_f,
                    text=sm.full_display(),
                    style="Muted.TLabel",
                    wraplength=max_dim + 40,
                    justify="left",
                ).pack(anchor="w")

        ttk.Button(body, text="关闭", style="Small.TButton", command=_on_close).grid(
            row=1, column=0, columnspan=len(valid_sides), sticky="e", pady=(8, 0)
        )
        return win

    def _open_full_value_dialog(self) -> tk.Toplevel | None:
        sel = self.item_tree.selection()
        if not sel:
            return None
        item = self._item_by_iid.get(sel[0])
        if item is None:
            return None
        win = tk.Toplevel(self)
        win.title(f"完整内容 · {item.rel_path}")
        win.geometry("760x520")
        win.transient(self.winfo_toplevel())
        txt = tk.Text(win, wrap="word")
        style_text_widget(txt, self.palette, ("TkFixedFont", 12))
        ysb = ttk.Scrollbar(win, orient="vertical", command=txt.yview)
        txt.configure(yscrollcommand=ysb.set)
        txt.pack(side="left", fill="both", expand=True, padx=(8, 0), pady=8)
        ysb.pack(side="left", fill="y", pady=8, padx=(0, 8))
        txt.insert("1.0", self._format_item_detail(item, include_full_snapshot=True))
        txt.configure(state="disabled")
        win._detail_text = txt  # type: ignore[attr-defined]
        return win

    def _open_warnings_dialog(self) -> None:
        plan = self._plan
        if plan is None:
            return
        warn_list = list(plan.warnings)
        detail_list = list(getattr(plan, "warning_details", []) or [])
        last_res = self._last_export_result or {}
        exp_warns = list(last_res.get("warnings") or [])
        exp_details = list(last_res.get("warning_details") or [])

        lines: list[str] = []
        if warn_list:
            lines.append(f"=== 分析阶段警告汇总（共 {len(warn_list)} 项）===")
            lines.extend(f"{i}. {w}" for i, w in enumerate(warn_list, 1))
        if detail_list:
            lines.append("")
            lines.append(f"=== 分析阶段完整坐标明细（共 {len(detail_list)} 条）===")
            lines.extend(f"• {d}" for d in detail_list)
        if exp_warns:
            lines.append("")
            lines.append(f"=== 最近一次导出警告汇总（共 {len(exp_warns)} 项）===")
            lines.extend(f"{i}. {w}" for i, w in enumerate(exp_warns, 1))
        if exp_details:
            lines.append("")
            lines.append(f"=== 最近一次导出完整坐标明细（共 {len(exp_details)} 条）===")
            lines.extend(f"• {d}" for d in exp_details)
        if not lines:
            lines.append("当前无警告。")

        win = tk.Toplevel(self)
        win.title("全部警告与坐标明细")
        win.geometry("820x520")
        win.transient(self.winfo_toplevel())
        txt = tk.Text(win, wrap="word")
        style_text_widget(txt, self.palette, ("TkFixedFont", 12))
        ysb = ttk.Scrollbar(win, orient="vertical", command=txt.yview)
        txt.configure(yscrollcommand=ysb.set)
        txt.pack(side="left", fill="both", expand=True, padx=(8, 0), pady=8)
        ysb.pack(side="left", fill="y", pady=8, padx=(0, 8))
        txt.insert("1.0", "\n".join(lines))
        txt.configure(state="disabled")
