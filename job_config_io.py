"""job_config_io.py - Mixin for export validation, path protection, save, patch-project, and RomFS export."""
from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path
from typing import Any

import g0_plan
import gamedata_bin as gb
import gamedata_verify as gv
import merge_adapters as ma
import mod_project as mp
import mod_session_base as msb
import msbt
from job_config_models import (
    REF_FIELDS,
    RIDE_SCALAR_FIELDS,
    RIDE_SKILL_ARRAY_FIELDS,
    RIDE_STAT_TIERS,
    SCALAR_TYPE_BOUNDS,
    SKILL_ARRAY_FIELDS,
    STAT_FIELDS,
    SUPPORT_EMPTY_GROUP,
    SUPPORT_STAGE_LABELS,
    SUPPORT_STAT_FIELDS,
    _copy_msg_entry,
    _copy_msg_state,
    _dir_fs_id,
    _effective_int_bounds,
    _msg_entry_sig,
    _msg_states_equal,
    _norm_val,
    _read_msg_state,
    _read_table_ids_cached,
    _unrepresentable_control_tag_keys,
)


class JobExportIoMixin:
    """Target-aware validation, vanilla/G0/RomFS path guards, save, incremental project & RomFS export."""

    def _live_companion_skill_ids(self) -> set[str]:
        if self._item_skill_session is not None:
            st = self._item_skill_session.skill_table()
            if st is not None:
                ids = {r.key for r in st.rows if r.key}
                if hasattr(self._item_skill_session, "all_skills"):
                    ids.update(s[0] for s in self._item_skill_session.all_skills if s and s[0])
                return ids
        return set(self._ensure_fallback_skills().keys())

    def _live_companion_item_ids(self) -> set[str]:
        if self._item_skill_session is not None:
            it = self._item_skill_session.items_table()
            if it is not None:
                return {r.key for r in it.rows if r.key}
        return set(self._ensure_fallback_items().keys())

    def _live_companion_person_ids(self) -> set[str]:
        if self._person_session is not None:
            pt = self._person_session.person_table()
            if pt is not None:
                return {r.key for r in pt.rows if r.key}
        return set(self._ensure_fallback_persons().keys())

    def _read_effective_table_ids_from_dir(
        self,
        gd_dir: Path | None,
        filenames: tuple[str, ...],
        table_name: str,
    ) -> set[str] | None:
        out: set[str] = set()
        found_any = False
        for fn in filenames:
            p = (gd_dir / fn) if (gd_dir is not None and (gd_dir / fn).is_file()) else (self.van_gd / fn)
            if not p.is_file():
                continue
            found_any = True
            out.update(_read_table_ids_cached(p, table_name))
        return out if found_any else None

    def _resolve_target_ids_for_gamedata_dir(
        self,
        gd_dir: Path | None,
    ) -> tuple[set[str] | None, set[str] | None, set[str] | None]:
        sids = self._read_effective_table_ids_from_dir(gd_dir, ("Skill.bin", "Skill_P0.bin", "Skill_P1.bin"), "スキル")
        iids = self._read_effective_table_ids_from_dir(gd_dir, ("Item.bin", "Item_P0.bin", "Item_P1.bin"), "アイテム")
        pids = self._read_effective_table_ids_from_dir(gd_dir, ("Person.bin",), "個人")
        return sids, iids, pids

    def _resolve_target_ids_for_project(
        self,
        project_dir: Path,
    ) -> tuple[set[str] | None, set[str] | None, set[str] | None]:
        sids: set[str] = set()
        found_s = False
        for fn in ("Skill.bin", "Skill_P0.bin", "Skill_P1.bin"):
            bf = mp.resolve_project_gamedata_bin(project_dir, self.van_gd, fn)
            if bf is not None:
                found_s = True
                tbl = bf.table("スキル")
                if tbl is not None:
                    sids.update(r.key for r in tbl.rows if r.key)
        iids: set[str] = set()
        found_i = False
        for fn in ("Item.bin", "Item_P0.bin", "Item_P1.bin"):
            bf = mp.resolve_project_gamedata_bin(project_dir, self.van_gd, fn)
            if bf is not None:
                found_i = True
                tbl = bf.table("アイテム")
                if tbl is not None:
                    iids.update(r.key for r in tbl.rows if r.key)
        pids: set[str] = set()
        found_p = False
        pbf = mp.resolve_project_gamedata_bin(project_dir, self.van_gd, "Person.bin")
        if pbf is not None:
            found_p = True
            pt = pbf.table("個人")
            if pt is not None:
                pids.update(r.key for r in pt.rows if r.key)
        return (sids if found_s else None), (iids if found_i else None), (pids if found_p else None)

    def validate_for_export(
        self,
        *,
        target_is_g0: bool = False,
        candidate_job: gb.BinFile | None = None,
        before_job: gb.BinFile | None = None,
        target_skill_ids: set[str] | None = None,
        target_item_ids: set[str] | None = None,
        target_person_ids: set[str] | None = None,
        target_msg_texts: dict[str, str] | None = None,
    ) -> dict[str, list[str]]:
        """Validate Job.bin & Job.msbt.zst against effective target directory dependencies."""
        errors: list[str] = []
        warnings: list[str] = []
        historical_warnings: list[str] = []
        g0_blockers: list[str] = []

        cand_bf = candidate_job if candidate_job is not None else self.cur_job
        jt = cand_bf.table("兵種")
        assert jt is not None
        before_bf = before_job if before_job is not None else self.base_job
        before_jt = before_bf.table("兵種")
        before_map = {r.key: r for r in before_jt.rows if r.key} if before_jt is not None else {}

        seen_jids: set[str] = set()
        valid_jids: set[str] = set()
        for idx, r in enumerate(jt.rows):
            if not r.key:
                errors.append(f"兵種表第 {idx} 行缺少 JID")
            elif r.key in seen_jids:
                errors.append(f"兵種表存在重复 JID: {r.key}")
            else:
                seen_jids.add(r.key)
                valid_jids.add(r.key)

        # Export-stage checks use target directory IDs; edit-stage falls back to live companions.
        # Distinguish "target set explicitly resolved (even if empty)" from "table absent in fixture".
        valid_sids = target_skill_ids if target_skill_ids is not None else self._live_companion_skill_ids()
        valid_iids = target_item_ids if target_item_ids is not None else self._live_companion_item_ids()
        valid_pids = target_person_ids if target_person_ids is not None else self._live_companion_person_ids()
        check_sids = (
            target_skill_ids is not None
            or bool(valid_sids)
            or (self._item_skill_session is not None and self._item_skill_session.skill_table() is not None)
        )
        check_iids = (
            target_item_ids is not None
            or bool(valid_iids)
            or (self._item_skill_session is not None and self._item_skill_session.items_table() is not None)
        )
        check_pids = (
            target_person_ids is not None
            or bool(valid_pids)
            or (self._person_session is not None and self._person_session.person_table() is not None)
        )
        live_sids = self._live_companion_skill_ids()
        live_iids = self._live_companion_item_ids()
        live_pids = self._live_companion_person_ids()

        rt = cand_bf.table("乗り物")
        valid_rids = {r.key for r in rt.rows if r.key} if rt is not None else set()
        st = cand_bf.table("支援効果")
        valid_supports: set[str] = set()
        if st is not None:
            lo16, hi16 = SCALAR_TYPE_BOUNDS["s16"]
            seen_sup_idxs: set[int] = set()
            for gi, g in enumerate(st.groups):
                if not g.name:
                    errors.append("支援効果 表包含空名称分组")
                    continue
                if g.name in valid_supports:
                    errors.append(f"支援効果 表包含重复分组名称: {g.name!r}")
                valid_supports.add(g.name)
                if g.idx != gi or g.idx in seen_sup_idxs:
                    errors.append(f"支援効果 分组「{g.name}」索引异常（idx={g.idx}，预期={gi}）")
                seen_sup_idxs.add(g.idx)
                if g.name == SUPPORT_EMPTY_GROUP:
                    if len(g.rows) != 0:
                        errors.append(f"支援効果 空占位分组「{g.name}」应为 0 行，实际为 {len(g.rows)} 行")
                elif len(g.rows) != len(SUPPORT_STAGE_LABELS):
                    errors.append(
                        f"支援効果 分组「{g.name}」应固定为 {len(SUPPORT_STAGE_LABELS)} 个阶段行，实际为 {len(g.rows)} 行"
                    )
                for ri, sr in enumerate(g.rows):
                    for sk, szh in SUPPORT_STAT_FIELDS:
                        sv = sr.values.get(sk, 0)
                        if isinstance(sv, bool) or not isinstance(sv, int) or sv < lo16 or sv > hi16:
                            errors.append(f"支援効果.{g.name}[Lv{ri}].{szh} 超出 s16 范围: {sv!r}")
        before_st = before_bf.table("支援効果") if before_bf is not None else None
        prior_supports: frozenset[str] = (
            frozenset(g.name for g in before_st.groups if g.name) if before_st is not None else frozenset()
        )
        before_rt = before_bf.table("乗り物") if before_bf is not None else None
        prior_rids: frozenset[str] = (
            frozenset(r.key for r in before_rt.rows if r.key) if before_rt is not None else frozenset()
        )
        eff_msgs = target_msg_texts if target_msg_texts is not None else self._cur_msg_texts()
        # Use the independent dependency baseline captured at load/save time (immune to UI cache warmup order)
        prior_sids: frozenset[str] = self._baseline_skill_ids
        prior_iids: frozenset[str] = self._baseline_item_ids
        prior_pids: frozenset[str] = self._baseline_person_ids
        prior_msgs: frozenset[str] = self._baseline_msg_keys

        def _report_ref_issue(
            jid: str,
            field: str,
            token: str,
            kind_lbl: str,
            *,
            live_set: set[str] | None = None,
            prior_valid_set: set[str] | frozenset[str] | None = None,
        ) -> None:
            before_r = before_map.get(jid)
            was_present = False
            if before_r is not None:
                bv = before_r.values.get(field)
                if isinstance(bv, list):
                    was_present = token in bv
                else:
                    was_present = str(bv or "") == token
            in_unsaved_companion = bool(live_set and token in live_set)
            was_valid_at_load = bool(prior_valid_set and token in prior_valid_set)
            # Only classify as historical if it was ALREADY invalid on baseline at load time
            # AND unchanged AND not an unsaved companion addition.
            if was_present and not in_unsaved_companion and not was_valid_at_load:
                historical_warnings.append(f"[底稿原有] {jid}.{field}: 找不到{kind_lbl} {token!r}")
                return
            hint = "（属于其他编辑器未保存的新增条目，请先保存或导出关联模块）" if in_unsaved_companion else ""
            errors.append(f"{jid}.{field}: 目标目录中缺少{kind_lbl} {token!r}{hint}")

        for r in jt.rows:
            if not r.key:
                continue
            for rf in REF_FIELDS:
                val = r.values.get(rf)
                if not isinstance(val, str):
                    errors.append(f"{r.key}.{rf}: 引用值必须为字符串（收到 {val!r}）")
                elif val and val not in valid_jids:
                    errors.append(f"{r.key}.{rf}: 引用目标兵种不存在 {val!r}")
            rid = str(r.values.get("乗り物", "") or "")
            if rid and rid not in valid_rids:
                _report_ref_issue(r.key, "乗り物", rid, "坐骑 RID", prior_valid_set=prior_rids)
            sup = str(r.values.get("支援効果", "") or "")
            if sup and sup not in valid_supports:
                _report_ref_issue(r.key, "支援効果", sup, "支援效果分组", prior_valid_set=prior_supports)
            for iid_field in ("CC必要アイテム", "CC表示武器"):
                iid = str(r.values.get(iid_field, "") or "")
                if iid and check_iids and iid not in valid_iids:
                    _report_ref_issue(r.key, iid_field, iid, "道具 IID", live_set=live_iids, prior_valid_set=prior_iids)
            for iid in (r.values.get("専用装備", []) or []):
                if iid and check_iids and iid not in valid_iids:
                    _report_ref_issue(r.key, "専用装備", iid, "专用装备 IID", live_set=live_iids, prior_valid_set=prior_iids)
            for sf, _slbl in SKILL_ARRAY_FIELDS:
                for sid in (r.values.get(sf, []) or []):
                    if sid and check_sids and sid not in valid_sids:
                        _report_ref_issue(r.key, sf, sid, "特技 SID", live_set=live_sids, prior_valid_set=prior_sids)
            for pid in (r.values.get("CC禁止キャラ", []) or []):
                if pid and check_pids and pid not in valid_pids:
                    _report_ref_issue(r.key, "CC禁止キャラ", pid, "角色 PID", live_set=live_pids, prior_valid_set=prior_pids)
            if self.cur_msg_doc is not None:
                for tfield in ("名前", "ヘルプ"):
                    lbl = str(r.values.get(tfield, "") or "")
                    if lbl and lbl not in eff_msgs:
                        _report_ref_issue(r.key, tfield, lbl, "MSBT 文本键", prior_valid_set=prior_msgs)

        # Validate 乗り物 table scalars, declared extra bounds, skill refs, and duplicate conversion RID refs
        if rt is not None:
            before_ride_map = {r.key: r for r in before_rt.rows if r.key} if before_rt is not None else {}
            base_rt = self.base_job.table("乗り物")
            base_ride_map = {r.key: r for r in base_rt.rows if r.key} if base_rt is not None else {}
            rt_fdefs = {f.unique_name: f for f in rt.fields}
            lo8, hi8 = SCALAR_TYPE_BOUNDS["s8"]
            lo_u8, hi_u8 = SCALAR_TYPE_BOUNDS["u8"]
            for rr in rt.rows:
                if not rr.key:
                    continue
                before_rr = before_ride_map.get(rr.key)
                base_rr = base_ride_map.get(rr.key)
                for sf, szh, ft in RIDE_SCALAR_FIELDS:
                    rv = rr.values.get(sf, 0)
                    lo_b, hi_b = (lo_u8, hi_u8) if ft == "u8" else (lo8, hi8)
                    if isinstance(rv, bool) or not isinstance(rv, int) or rv < lo_b or rv > hi_b:
                        errors.append(f"乗り物.{rr.key}.{szh} 超出 {ft} 范围: {rv!r}")
                        continue
                    fdef = rt_fdefs.get(sf)
                    if fdef is not None:
                        elo, ehi = _effective_int_bounds(fdef)
                        if rv < elo or rv > ehi:
                            is_preexisting = (
                                (before_rr is not None and before_rr.values.get(sf) == rv)
                                or (base_rr is not None and base_rr.values.get(sf) == rv)
                            )
                            if is_preexisting:
                                warnings.append(
                                    f"[底稿原有] 乗り物.{rr.key}.{szh} 超出表内声明范围 [{elo}, {ehi}]: {rv}"
                                )
                            else:
                                errors.append(
                                    f"乗り物.{rr.key}.{szh} 超出表内声明范围 [{elo}, {ehi}]: {rv}"
                                )
                for tier in range(1, RIDE_STAT_TIERS + 1):
                    suf = "" if tier == 1 else f"#{tier}"
                    for jp, _ in STAT_FIELDS:
                        k = f"{jp}{suf}"
                        rv = rr.values.get(k, 0)
                        if isinstance(rv, bool) or not isinstance(rv, int) or rv < lo8 or rv > hi8:
                            errors.append(f"乗り物.{rr.key}.{k} 超出 s8 范围: {rv!r}")
                            continue
                        fdef = rt_fdefs.get(k)
                        if fdef is not None:
                            elo, ehi = _effective_int_bounds(fdef)
                            if rv < elo or rv > ehi:
                                is_preexisting = (
                                    (before_rr is not None and before_rr.values.get(k) == rv)
                                    or (base_rr is not None and base_rr.values.get(k) == rv)
                                )
                                if is_preexisting:
                                    warnings.append(
                                        f"[底稿原有] 乗り物.{rr.key}.{k} 超出表内声明范围 [{elo}, {ehi}]: {rv}"
                                    )
                                else:
                                    errors.append(
                                        f"乗り物.{rr.key}.{k} 超出表内声明范围 [{elo}, {ehi}]: {rv}"
                                    )
                dup_rid = str(rr.values.get("重複変換", "") or "")
                if dup_rid and dup_rid not in valid_rids:
                    was_p = before_rr is not None and str(before_rr.values.get("重複変換", "") or "") == dup_rid
                    if was_p and dup_rid not in prior_rids:
                        historical_warnings.append(f"[底稿原有] 乗り物.{rr.key}.重複変換: 找不到坐骑 RID {dup_rid!r}")
                    else:
                        errors.append(f"乗り物.{rr.key}.重複変換: 目标目录中缺少坐骑 RID {dup_rid!r}")
                for rsf, _rslbl in RIDE_SKILL_ARRAY_FIELDS:
                    for sid in (rr.values.get(rsf, []) or []):
                        if sid and check_sids and sid not in valid_sids:
                            was_p = before_rr is not None and sid in (before_rr.values.get(rsf, []) or [])
                            in_live = bool(live_sids and sid in live_sids)
                            was_v = bool(prior_sids and sid in prior_sids)
                            if was_p and not in_live and not was_v:
                                historical_warnings.append(f"[底稿原有] 乗り物.{rr.key}.{rsf}: 找不到特技 SID {sid!r}")
                            else:
                                hint = "（属于其他编辑器未保存的新增条目，请先保存或导出关联模块）" if in_live else ""
                                errors.append(f"乗り物.{rr.key}.{rsf}: 目标目录中缺少特技 SID {sid!r}{hint}")

        if not errors:
            try:
                blob = gb.write_bin(cand_bf)
                gv.verify_raw_bin_bytes(blob)
                if target_is_g0:
                    van_bytes = (self.van_gd / "Job.bin").read_bytes()
                    g0_blockers = g0_plan.check_g0_native_compatibility(
                        van_bytes, blob, rel_path="GameData/Job.bin"
                    )
            except Exception as exc:
                errors.append(f"二进制预序列化或校验失败: {exc}")

        return {
            "errors": errors,
            "warnings": warnings,
            "historical_warnings": historical_warnings,
            "g0_blockers": g0_blockers,
        }

    def _classify_g0_dir(self, *paths: Path) -> tuple[str, Path | None, str]:
        return msb.classify_g0_dir(*paths, plan_names=("Job.bin.plan", "Job.msbt.zst.plan"))

    def _detect_mod_pack_root(self, data_root: Path) -> Path | None:
        return msb.detect_mod_pack_root(
            data_root,
            extra_probe=data_root / "GameData" / "Job.bin",
            plan_names=("Job.bin.plan", "Job.msbt.zst.plan"),
        )

    def _is_g0_target_dir(self, *paths: Path) -> bool:
        return msb.is_g0_target_dir(*paths, plan_names=("Job.bin.plan", "Job.msbt.zst.plan"))

    def is_g0_mod(self) -> bool:
        return self.mod_data_root is not None and self._detect_mod_pack_root(self.mod_data_root) is not None

    def _protected_roots(self, *, protect_romfs: bool = True) -> list[Path]:
        return msb.protected_roots(
            self.van_base_root,
            self.van_gd,
            self._romfs_root,
            protect_romfs=protect_romfs,
            include_romfs_root=True,
        )

    def _vanilla_file_inodes(self, *, include_romfs: bool = True) -> set[tuple[int, int]]:
        return msb.collect_file_inodes(self._protected_roots(protect_romfs=include_romfs))

    def _ensure_not_protected_dir(
        self,
        target_dir: Path,
        label: str,
        *,
        protect_romfs: bool = True,
        forbid_ancestor: bool = False,
    ) -> None:
        msb.ensure_not_protected_dir(
            target_dir,
            label,
            self.van_base_root,
            self.van_gd,
            self._romfs_root,
            protect_romfs=protect_romfs,
            forbid_ancestor=forbid_ancestor,
        )

    def _ensure_not_vanilla_file(
        self,
        dest: Path,
        label: str,
        van_inodes: set[tuple[int, int]],
        *,
        protect_romfs: bool = True,
    ) -> None:
        msb.ensure_not_vanilla_file(
            dest,
            label,
            van_inodes,
            self.van_base_root,
            self.van_gd,
            self._romfs_root,
            protect_romfs=protect_romfs,
        )

    def _commit_staged_files(self, staged: list[tuple[Path, bytes]]) -> None:
        msb.commit_staged_files_with_backup(staged)

    def save_to_mod_dir(self, target_dir: Path | None = None) -> dict[str, Any]:
        """Atomically save modified Job.bin & Job.msbt.zst back to the active Mod directory."""
        base_target = Path(target_dir) if target_dir is not None else self.mod_data_root
        if base_target is None:
            raise ValueError("当前未加载 Mod 目录，请改用「导出 RomFS Mod」或「保存补丁工程」")
        data_root = mp.resolve_mod_data_root(base_target)
        self._ensure_not_protected_dir(data_root, "保存回 Mod 目录", protect_romfs=True)
        van_inodes = self._vanilla_file_inodes(include_romfs=True)
        gd_dir = data_root / "GameData"
        msg_dest = data_root / "Msg" / "CNzh" / "Job.msbt.zst"
        g0_state, pack_root, g0_reason = self._classify_g0_dir(
            base_target, data_root, gd_dir, gd_dir / "Job.bin", msg_dest.parent, msg_dest
        )
        if g0_state == "incomplete":
            raise ValueError(g0_reason)
        is_g0 = g0_state == "complete" and pack_root is not None
        if is_g0:
            # Ensure target GameData isn't symlinked into a DIFFERENT G0 pack than data_root
            assert pack_root is not None
            expected_g0_data = (pack_root / "g0-data").resolve()
            if data_root.resolve() != expected_g0_data:
                raise ValueError(
                    f"目标目录通过符号链接或嵌套路径指向 G0 数据目录 ({expected_g0_data})，请直接打开该 G0 Mod 根目录后保存。"
                )

        res_bin = data_root / "resources.bin"
        if is_g0 and not res_bin.is_file():
            raise FileNotFoundError(f"G0 Mod 缺少索引文件 resources.bin: {res_bin}")

        with self._export_lock, mp.project_export_lock(data_root):
            t_sids, t_iids, t_pids = self._resolve_target_ids_for_gamedata_dir(gd_dir)
            if self.cur_msg_doc is not None and self.dirty_msg:
                eff_target_msg_texts: dict[str, str] | None = self._cur_msg_texts()
            elif self.cur_msg_doc is not None:
                disk_msg_p = self._find_msg_file(data_root, "Job.msbt.zst")
                if disk_msg_p is not None and disk_msg_p.is_file():
                    eff_target_msg_texts = _read_msg_state(msbt.load_doc(str(disk_msg_p)))["texts"]
                else:
                    eff_target_msg_texts = dict(self._van_msg_texts)
            else:
                eff_target_msg_texts = None
            val = self.validate_for_export(
                target_is_g0=is_g0,
                target_skill_ids=t_sids,
                target_item_ids=t_iids,
                target_person_ids=t_pids,
                target_msg_texts=eff_target_msg_texts,
            )
            if val["errors"]:
                raise ValueError("导出校验失败：\n" + "\n".join(f"- {e}" for e in val["errors"][:10]))

            staged: list[tuple[Path, bytes]] = []
            updated_files: list[str] = []
            g0_bins: list[tuple[str, Path, Path, bytes]] = []
            g0_msgs: list[tuple[str, Path | None, Path, bytes, bytes | None]] = []

            if self.dirty_bin:
                blob = gb.write_bin(self.cur_job)
                gv.verify_raw_bin_bytes(blob)
                dest = gd_dir / "Job.bin"
                staged.append((dest, blob))
                updated_files.append(str(dest))
                if is_g0:
                    g0_bins.append(("GameData/Job.bin", self.van_gd / "Job.bin", dest, blob))

            if self.dirty_msg and self.cur_msg_doc is not None:
                raw_msbt = self.cur_msg_doc.to_bytes()
                zblob = msb.compress_msbt_bytes(raw_msbt, level=19)
                dest = data_root / "Msg" / "CNzh" / "Job.msbt.zst"
                staged.append((dest, zblob))
                updated_files.append(str(dest))
                if is_g0:
                    g0_msgs.append(("Msg/CNzh/Job.msbt.zst", self.van_msg_path, dest, zblob, raw_msbt))

            g0_synced = False
            if is_g0 and (g0_bins or g0_msgs):
                assert pack_root is not None
                staged.extend(
                    msb.stage_g0_metadata(
                        pack_root,
                        data_root,
                        bin_entries=g0_bins,
                        msg_entries=g0_msgs,
                        enforce_native_compat=True,
                        verify_manifest_paths=False,
                        missing_res_hint="请改用「导出 RomFS Mod」或「保存补丁工程」",
                    )
                )
                g0_synced = True

            for dest, _blob in staged:
                self._ensure_not_vanilla_file(dest, "保存回 Mod 目录", van_inodes, protect_romfs=True)
            if staged:
                self._commit_staged_files(staged)

        if target_dir is None or (
            self.mod_data_root is not None and data_root.resolve() == self.mod_data_root.resolve()
        ):
            self.base_job = copy.deepcopy(self.cur_job)
            if self.cur_msg_doc is not None:
                self.base_msg_doc = copy.deepcopy(self.cur_msg_doc)
            self._created_msg_labels.clear()
            self._edited_msg_labels.clear()
            self._rebuild_baseline_maps()
            self._snapshot_dependency_baseline()
            self._recompute_dirty_flags()
            self._session_rev += 1

        return {
            "files": updated_files,
            "g0_synced": g0_synced,
            "warnings": val["warnings"],
            "historical_warnings": val["historical_warnings"],
        }

    def _three_way_merge_msg_states(
        self,
        prev_s: dict[str, Any],
        disk_s: dict[str, Any],
        cur_s: dict[str, Any],
    ) -> dict[str, Any]:
        merged: dict[str, Any] = {"texts": {}, "arg_labels": set(), "arg_segments": {}, "raw_blobs": {}}
        conflicts: list[str] = []
        all_keys = sorted(set(prev_s["texts"]) | set(disk_s["texts"]) | set(cur_s["texts"]))
        for k in all_keys:
            bs = _msg_entry_sig(prev_s, k)
            ds = _msg_entry_sig(disk_s, k)
            cs = _msg_entry_sig(cur_s, k)
            if cs == bs:
                if ds is not None:
                    _copy_msg_entry(merged, disk_s, k)
            elif ds == bs or ds == cs:
                if cs is not None:
                    _copy_msg_entry(merged, cur_s, k)
            else:
                conflicts.append(k)
        if conflicts:
            raise ValueError(f"导出文本补丁冲突 (Job.msbt.zst): {', '.join(conflicts[:5])}")
        return merged

    def _build_owned_bin_baseline(
        self,
        base_0: gb.BinFile,
        last_cur: gb.BinFile,
        owned_fields: set[tuple[str, Any, str]],
    ) -> gb.BinFile:
        """Construct the 3-way merge baseline containing ONLY field/group edits actually owned by this session."""
        out = copy.deepcopy(base_0)
        if not owned_fields:
            return out
        by_table: dict[str, dict[Any, set[str]]] = {}
        for tname, rkey, fname in owned_fields:
            by_table.setdefault(tname, {}).setdefault(rkey, set()).add(fname)
        for tname, row_fields in by_table.items():
            t_out = out.table(tname)
            t_cur = last_cur.table(tname)
            if t_out is None or t_cur is None:
                continue
            if t_out.kind == 2:
                # 1. Remove any baseline groups whose deletion was owned & exported by this session
                deleted_groups = {
                    rkey[1]
                    for rkey, fns in row_fields.items()
                    if isinstance(rkey, tuple) and len(rkey) == 2 and rkey[0] == "group_del" and "__group__" in fns
                }
                if deleted_groups:
                    t_out.groups = [g for g in t_out.groups if g.name not in deleted_groups]
                out_gmap = {g.name: g for g in t_out.groups if g.name}
                cur_gmap = {g.name: g for g in t_cur.groups if g.name}
                # 2. Restore any session-owned added groups into the merge baseline
                for rkey, fns in row_fields.items():
                    if isinstance(rkey, tuple) and len(rkey) == 2 and rkey[0] == "group_add" and "__group__" in fns:
                        gname = rkey[1]
                        if gname not in out_gmap and gname in cur_gmap:
                            copied = copy.deepcopy(cur_gmap[gname])
                            t_out.groups.append(copied)
                            out_gmap[gname] = copied
                # 3. Restore per-row cell edits on owned groups using structured (kind, gname, row_idx) keys
                for rkey, fns in row_fields.items():
                    if not (isinstance(rkey, tuple) and len(rkey) == 3 and rkey[0] == "group_cell"):
                        continue
                    _tag, gname, ri = rkey
                    g_out = out_gmap.get(gname)
                    g_cur = cur_gmap.get(gname)
                    if g_out is None or g_cur is None:
                        continue
                    if ri >= len(g_out.rows) or ri >= len(g_cur.rows):
                        continue
                    for fn in fns:
                        if fn in g_cur.rows[ri].values:
                            g_out.rows[ri].values[fn] = copy.deepcopy(g_cur.rows[ri].values[fn])
                self._reindex_support_groups(t_out)
                continue
            cur_map = {r.key: r for r in t_cur.rows if r.key}
            for r_out in t_out.rows:
                if r_out.key not in row_fields:
                    continue
                r_cur = cur_map.get(r_out.key)
                if r_cur is None:
                    continue
                for fn in row_fields[r_out.key]:
                    if fn in r_cur.values:
                        r_out.values[fn] = copy.deepcopy(r_cur.values[fn])
        return out

    def _update_owned_bin_fields(
        self,
        owned_fields: set[tuple[str, Any, str]],
        prev_bf: gb.BinFile,
        cur_bf: gb.BinFile,
        final_bf: gb.BinFile,
        initial_disk_bf: gb.BinFile,
    ) -> set[tuple[str, Any, str]]:
        """Update session-owned Job.bin fields/groups: only items whose merged output differs from initial disk are owned."""
        next_owned = set(owned_fields)
        for t_prev in prev_bf.tables:
            tname = t_prev.name
            t_cur = cur_bf.table(tname)
            t_fin = final_bf.table(tname)
            t_ini = initial_disk_bf.table(tname)
            if t_cur is None or t_fin is None or t_ini is None:
                continue
            if t_prev.kind == 2:
                prev_gmap = {g.name: g for g in t_prev.groups if g.name}
                cur_gmap = {g.name: g for g in t_cur.groups if g.name}
                fin_gmap = {g.name: g for g in t_fin.groups if g.name}
                ini_gmap = {g.name: g for g in t_ini.groups if g.name}

                def _discard_group_cells(target_gname: str) -> None:
                    nonlocal next_owned
                    next_owned = {
                        item for item in next_owned
                        if not (
                            item[0] == tname
                            and isinstance(item[1], tuple)
                            and len(item[1]) == 3
                            and item[1][0] == "group_cell"
                            and item[1][1] == target_gname
                        )
                    }

                for gname in set(prev_gmap) | set(cur_gmap):
                    gp = prev_gmap.get(gname)
                    gc = cur_gmap.get(gname)
                    gf = fin_gmap.get(gname)
                    gi = ini_gmap.get(gname)
                    add_key = (tname, ("group_add", gname), "__group__")
                    del_key = (tname, ("group_del", gname), "__group__")
                    if gp is None and gc is not None:
                        next_owned.discard(del_key)
                        if gf is not None and gi is None:
                            next_owned.add(add_key)
                        else:
                            next_owned.discard(add_key)
                            _discard_group_cells(gname)
                            if gf is not None and gi is not None:
                                n_rows = min(len(gf.rows), len(gi.rows))
                                for ri in range(n_rows):
                                    rf, ri_row = gf.rows[ri], gi.rows[ri]
                                    for fn in set(rf.values) | set(ri_row.values):
                                        if _norm_val(rf.values.get(fn)) != _norm_val(ri_row.values.get(fn)):
                                            next_owned.add((tname, ("group_cell", gname, ri), fn))
                        continue
                    if gp is not None and gc is None:
                        next_owned.discard(add_key)
                        _discard_group_cells(gname)
                        if gf is None and gi is not None:
                            next_owned.add(del_key)
                        else:
                            next_owned.discard(del_key)
                        continue
                    if gp is None or gc is None or gf is None or gi is None:
                        continue
                    n_rows = min(len(gp.rows), len(gc.rows), len(gf.rows), len(gi.rows))
                    for ri in range(n_rows):
                        rp, rc, rf, ri_row = gp.rows[ri], gc.rows[ri], gf.rows[ri], gi.rows[ri]
                        for fn in set(rp.values) | set(rc.values):
                            if _norm_val(rp.values.get(fn)) == _norm_val(rc.values.get(fn)):
                                continue
                            key = (tname, ("group_cell", gname, ri), fn)
                            if _norm_val(rf.values.get(fn)) != _norm_val(ri_row.values.get(fn)):
                                next_owned.add(key)
                            else:
                                next_owned.discard(key)
                continue
            prev_map = {r.key: r for r in t_prev.rows if r.key}
            cur_map = {r.key: r for r in t_cur.rows if r.key}
            fin_map = {r.key: r for r in t_fin.rows if r.key}
            ini_map = {r.key: r for r in t_ini.rows if r.key}
            for rkey in set(prev_map) | set(cur_map):
                rp = prev_map.get(rkey)
                rc = cur_map.get(rkey)
                rf = fin_map.get(rkey)
                ri = ini_map.get(rkey)
                if rp is None or rc is None or rf is None or ri is None:
                    continue
                for fn in set(rp.values) | set(rc.values):
                    if _norm_val(rp.values.get(fn)) == _norm_val(rc.values.get(fn)):
                        continue
                    key = (tname, rkey, fn)
                    if _norm_val(rf.values.get(fn)) != _norm_val(ri.values.get(fn)):
                        next_owned.add(key)
                    else:
                        next_owned.discard(key)
        return next_owned

    def _build_initial_msg_base(self, initial_disk_s: dict[str, Any]) -> dict[str, Any]:
        base_0: dict[str, Any] = {"texts": {}, "arg_labels": set(), "arg_segments": {}, "raw_blobs": {}}
        all_keys = set(self._van_msg_state["texts"]) | set(self._base_msg_state["texts"]) | set(initial_disk_s["texts"])
        for k in all_keys:
            if (
                _msg_entry_sig(initial_disk_s, k) == _msg_entry_sig(self._base_msg_state, k)
                and k in self._base_msg_state["texts"]
            ):
                _copy_msg_entry(base_0, self._base_msg_state, k)
            elif k in self._van_msg_state["texts"]:
                _copy_msg_entry(base_0, self._van_msg_state, k)
        return base_0

    def _build_owned_msg_baseline(
        self,
        base_0: dict[str, Any],
        last_cur: dict[str, Any],
        owned_keys: set[str],
    ) -> dict[str, Any]:
        prev_s = _copy_msg_state(base_0)
        for k in owned_keys:
            _copy_msg_entry(prev_s, last_cur, k)
        return prev_s

    def _update_owned_msg_keys(
        self,
        owned_keys: set[str],
        prev_s: dict[str, Any],
        cur_s: dict[str, Any],
        merged_s: dict[str, Any],
        initial_disk_s: dict[str, Any],
    ) -> set[str]:
        next_owned = set(owned_keys)
        for k in set(prev_s["texts"]) | set(cur_s["texts"]):
            if _msg_entry_sig(prev_s, k) == _msg_entry_sig(cur_s, k):
                continue
            if _msg_entry_sig(merged_s, k) != _msg_entry_sig(initial_disk_s, k):
                next_owned.add(k)
            else:
                next_owned.discard(k)
        return next_owned

    def export_project(self, project_dir: Path, name: str | None = None) -> dict[str, Any]:
        """Incrementally export Job.bin & Job.msbt.zst patches into a `mod_project` directory."""
        out_dir = Path(project_dir)
        self._ensure_not_protected_dir(out_dir, "保存补丁工程", protect_romfs=True, forbid_ancestor=True)
        if self._is_g0_target_dir(
            out_dir,
            out_dir / "patches" / "gamedata",
            out_dir / "assets" / "romfs" / "GameData",
            out_dir / "assets" / "romfs" / "Msg" / "CNzh",
        ):
            raise ValueError("目标目录属于或指向 G0 Mod 目录，不能作为补丁工程输出目录，请选择空目录或已有补丁工程目录。")
        manifest_path = out_dir / "mod.json"
        if out_dir.exists():
            if not out_dir.is_dir():
                raise ValueError(f"目标路径不是目录：{out_dir}")
            non_meta = [p for p in out_dir.iterdir() if not mp.is_macos_metadata(p.name)]
            if non_meta and not manifest_path.is_file():
                raise ValueError(
                    f"目标目录非空且不是有效的补丁工程（缺少 mod.json）：{out_dir}\n"
                    "为防止误删已有文件，请选择空目录或已有补丁工程目录。"
                )

        van_inodes = self._vanilla_file_inodes(include_romfs=True)
        out_dir.mkdir(parents=True, exist_ok=True)
        proj_fs_id = _dir_fs_id(out_dir)

        with self._export_lock, mp.project_export_lock(out_dir):
            manifest_raw = manifest_path.read_bytes() if manifest_path.is_file() else None
            existing = mp.load_and_validate_manifest(manifest_path)
            snap = self._exported_project_snapshots.get(proj_fs_id)

            writes: list[tuple[Path, bytes]] = []
            unlinks: list[Path] = []
            expected_originals: dict[Path, bytes | None] = {manifest_path: manifest_raw}
            gd_patches = list(existing.get("gamedata_patches", []))
            msg_patches = list(existing.get("msg_patches", []))

            # 1. Incremental Job.bin.patch.json (respecting full-asset priority: patch > assets/romfs > vanilla)
            job_patch_dest = out_dir / "patches" / "gamedata" / "Job.bin.patch.json"
            disk_job_raw = job_patch_dest.read_bytes() if job_patch_dest.is_file() else None
            asset_job_path = out_dir / "assets" / "romfs" / "GameData" / "Job.bin"
            asset_job_bf = gb.read_bin(asset_job_path) if asset_job_path.is_file() else None
            fallback_job_bf = asset_job_bf if asset_job_bf is not None else self.van_job
            eff_disk_job_bf = mp.resolve_project_gamedata_bin(out_dir, self.van_gd, "Job.bin")
            if eff_disk_job_bf is None:
                eff_disk_job_bf = self.van_job

            if snap is not None:
                initial_disk_job_bf = snap["initial_disk_job_bf"]
                base_0_job_bf = snap["base_0_job_bf"]
                owned_job_fields: set[tuple[str, str, str]] = set(snap["owned_job_fields"])
                prev_job_bf = self._build_owned_bin_baseline(
                    base_0_job_bf, snap["last_cur_job_bf"], owned_job_fields
                )
            else:
                initial_disk_job_bf = copy.deepcopy(eff_disk_job_bf)
                base_0_job_bf = ma.reconcile_first_export_bin_baseline(
                    self.van_job, initial_disk_job_bf, self.base_job
                )
                owned_job_fields = set()
                prev_job_bf = base_0_job_bf

            if gb.diff_bins(prev_job_bf, self.cur_job).get("tables"):
                expected_originals[job_patch_dest] = disk_job_raw
                merged_bytes, m_info = ma.merge_bin_three_way(prev_job_bf, eff_disk_job_bf, self.cur_job)
                if m_info.get("conflicts"):
                    raise ValueError(f"导出补丁冲突 (Job.bin): {m_info['conflicts'][:3]}")
                gv.verify_raw_bin_bytes(merged_bytes)
                final_job_bf = gb.read_bin(merged_bytes)
                owned_job_fields = self._update_owned_bin_fields(
                    owned_job_fields, prev_job_bf, self.cur_job, final_job_bf, initial_disk_job_bf
                )
                if gb.diff_bins(fallback_job_bf, final_job_bf).get("tables"):
                    final_patch = mp.build_bin_patch(self.van_job, final_job_bf)
                    writes.append((job_patch_dest, json.dumps(final_patch, ensure_ascii=False, indent=2).encode("utf-8")))
                    if "Job.bin" not in gd_patches:
                        gd_patches.append("Job.bin")
                else:
                    if disk_job_raw is not None:
                        unlinks.append(job_patch_dest)
                    gd_patches = [p for p in gd_patches if p != "Job.bin"]
            else:
                final_job_bf = eff_disk_job_bf

            # 2. Incremental Job.msbt.zst.json (full arg_labels/arg_segments/raw_blobs, template control tags & asset priority)
            msg_patch_dest = out_dir / "patches" / "msg" / "CNzh" / "Job.msbt.zst.json"
            tpl_rel = "templates/Msg/CNzh/Job.msbt.zst"
            tpl_dest = out_dir / tpl_rel
            disk_msg_raw = msg_patch_dest.read_bytes() if msg_patch_dest.is_file() else None
            disk_msg_obj = json.loads(disk_msg_raw.decode("utf-8")) if disk_msg_raw is not None else None
            asset_msg_path = out_dir / "assets" / "romfs" / "Msg" / "CNzh" / "Job.msbt.zst"
            asset_msg_doc = msbt.load_doc(str(asset_msg_path)) if asset_msg_path.is_file() else None
            asset_msg_state = _read_msg_state(asset_msg_doc) if asset_msg_doc is not None else None
            fallback_msg_state = asset_msg_state if asset_msg_state is not None else self._van_msg_state
            merged_msg_state = _copy_msg_state(fallback_msg_state)
            initial_disk_msg = _copy_msg_state(fallback_msg_state)
            base_0_msg = _copy_msg_state(self._van_msg_state)
            owned_msg_keys: set[str] = set()

            if self.cur_msg_doc is not None:
                cur_s = self._cur_msg_state()
                disk_s = _copy_msg_state(fallback_msg_state)
                disk_doc: msbt.MsbtDocument | None = asset_msg_doc
                if isinstance(disk_msg_obj, dict) and self.van_msg_doc is not None:
                    disk_doc = mp.load_msg_patch_doc(
                        disk_msg_obj,
                        lang="CNzh",
                        fname="Job.msbt.zst",
                        vanilla_root=self.van_base_root,
                        project_dir=out_dir,
                        base_van_doc=self.van_msg_doc,
                    )
                    disk_s = _read_msg_state(disk_doc)

                if snap is not None:
                    initial_disk_msg = snap["initial_disk_msg"]
                    base_0_msg = snap["base_0_msg"]
                    owned_msg_keys = set(snap["owned_msg_keys"])
                    prev_s = self._build_owned_msg_baseline(base_0_msg, snap["last_cur_msg"], owned_msg_keys)
                else:
                    initial_disk_msg = _copy_msg_state(disk_s)
                    base_0_msg = self._build_initial_msg_base(initial_disk_msg)
                    owned_msg_keys = set()
                    prev_s = base_0_msg

                if not _msg_states_equal(cur_s, prev_s):
                    expected_originals[msg_patch_dest] = disk_msg_raw
                    merged_msg_state = self._three_way_merge_msg_states(prev_s, disk_s, cur_s)
                    owned_msg_keys = self._update_owned_msg_keys(
                        owned_msg_keys, prev_s, cur_s, merged_msg_state, initial_disk_msg
                    )
                    mrel = "CNzh/Job.msbt.zst"
                    old_tpl_rel = (
                        str(disk_msg_obj.get("template"))
                        if isinstance(disk_msg_obj, dict) and isinstance(disk_msg_obj.get("template"), str)
                        else None
                    )
                    expected_managed_tpl = out_dir.resolve() / "templates" / "Msg" / "CNzh" / "Job.msbt.zst"

                    def _assert_managed_tpl_safe(action_label: str) -> None:
                        """Reject symlink redirection anywhere along the managed template path."""
                        for part in (
                            out_dir / "templates",
                            out_dir / "templates" / "Msg",
                            out_dir / "templates" / "Msg" / "CNzh",
                            tpl_dest,
                        ):
                            if part.is_symlink():
                                raise ValueError(
                                    f"检测到补丁工程模板路径存在符号链接重定向（{action_label}）：{part}，"
                                    "已拒绝操作以保护原有资产。"
                                )
                        if tpl_dest.resolve() != expected_managed_tpl:
                            raise ValueError(
                                f"补丁工程模板真实路径与标准位置不一致（{action_label}）："
                                f"{tpl_dest.resolve()} != {expected_managed_tpl}，已拒绝操作以保护原有资产。"
                            )

                    def _maybe_unlink_managed_template() -> None:
                        """Only unlink the verified standard module-managed template; reject symlinked templates."""
                        if not old_tpl_rel:
                            return
                        old_tpl_p = out_dir / old_tpl_rel
                        norm_parts = Path(os.path.normpath(old_tpl_rel)).parts
                        points_under_templates = bool(norm_parts and norm_parts[0] == "templates")
                        if points_under_templates or (out_dir / "templates").is_symlink():
                            _assert_managed_tpl_safe("清理旧模板")
                        if (
                            old_tpl_p.resolve() == expected_managed_tpl
                            and tpl_dest.resolve() == expected_managed_tpl
                            and tpl_dest.is_file()
                        ):
                            expected_originals[tpl_dest] = tpl_dest.read_bytes()
                            unlinks.append(tpl_dest)

                    if not _msg_states_equal(merged_msg_state, fallback_msg_state):
                        unrep_keys = _unrepresentable_control_tag_keys(merged_msg_state, self._van_msg_state)
                        cand_tpl_bytes: bytes | None = None
                        cand_tpl_rel: str | None = None
                        if unrep_keys:
                            # Validate managed template path before writing (blocks symlinked templates -> assets)
                            _assert_managed_tpl_safe("写入模板")
                            # Use template MSBT patch to preserve raw non-arg \x0e control tags bit-for-bit
                            cand_tpl_rel = tpl_rel
                            cand_tpl_bytes = self._build_msbt_bytes_from_state(
                                merged_msg_state,
                                base_doc=disk_doc if disk_doc is not None else self.van_msg_doc,
                            )
                            payload: dict[str, Any] = {
                                "template": cand_tpl_rel,
                                "arg_labels": sorted(merged_msg_state["arg_labels"]),
                                "arg_segments": {
                                    k: merged_msg_state["arg_segments"][k]
                                    for k in sorted(merged_msg_state["arg_labels"])
                                    if k in merged_msg_state["arg_segments"]
                                },
                                "texts": dict(merged_msg_state["texts"]),
                            }
                            expected_originals[tpl_dest] = tpl_dest.read_bytes() if tpl_dest.is_file() else None
                            writes.append((tpl_dest, cand_tpl_bytes))
                        else:
                            delta_payload = msbt.build_arg_diff_patch(
                                self._van_msg_texts,
                                self._van_arg_labels,
                                self._van_arg_segments,
                                merged_msg_state["texts"],
                                merged_msg_state["arg_labels"],
                                merged_msg_state["arg_segments"],
                            )
                            if delta_payload is None:
                                # merged_msg_state == vanilla while asset_msg_state != vanilla: emit empty override patch
                                delta_payload = {"added": {}, "modified": {}, "removed": []}
                            payload = delta_payload
                            _maybe_unlink_managed_template()

                        # Pre-commit roundtrip verification: ensure rebuilt MSBT matches merged_msg_state losslessly
                        rebuilt_doc = mp.load_msg_patch_doc(
                            payload,
                            lang="CNzh",
                            fname="Job.msbt.zst",
                            vanilla_root=self.van_base_root,
                            tpl_bytes=cand_tpl_bytes,
                            tpl_rel=cand_tpl_rel,
                            base_van_doc=self.van_msg_doc,
                        )
                        rebuilt_state = _read_msg_state(rebuilt_doc)
                        if not _msg_states_equal(rebuilt_state, merged_msg_state) or any(
                            rebuilt_state["raw_blobs"].get(k) != merged_msg_state["raw_blobs"].get(k)
                            for k in unrep_keys
                        ):
                            raise ValueError(
                                "导出补丁工程校验失败：Job.msbt.zst 包含无法在补丁工程中无损重建的控制标签，"
                                "请改用「导出 RomFS Mod」。"
                            )

                        writes.append((msg_patch_dest, json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")))
                        if mrel not in msg_patches:
                            msg_patches.append(mrel)
                    else:
                        if disk_msg_raw is not None:
                            unlinks.append(msg_patch_dest)
                        _maybe_unlink_managed_template()
                        msg_patches = [p for p in msg_patches if p != mrel]
                else:
                    merged_msg_state = disk_s
            merged_msg_texts = merged_msg_state["texts"]

            # 3. Validate final merged Job.bin against target project's effective Skill/Item/Person bins (P1-3)
            if gb.diff_bins(self.van_job, final_job_bf).get("tables"):
                t_sids, t_iids, t_pids = self._resolve_target_ids_for_project(out_dir)
                val = self.validate_for_export(
                    target_is_g0=False,
                    candidate_job=final_job_bf,
                    before_job=eff_disk_job_bf,
                    target_skill_ids=t_sids,
                    target_item_ids=t_iids,
                    target_person_ids=t_pids,
                    target_msg_texts=merged_msg_texts,
                )
                if val["errors"]:
                    raise ValueError("导出补丁工程校验失败：\n" + "\n".join(f"- {e}" for e in val["errors"][:10]))

            # 4. Merge manifest preserving all other modules' patches & assets
            existing_assets = msb.list_project_assets(out_dir)
            manifest = msb.build_updated_manifest(
                existing,
                name=name or existing.get("name", out_dir.name),
                default_name=out_dir.name,
                gd_patches=gd_patches,
                msg_patches=msg_patches,
                asset_files=existing_assets,
                sort_patches=True,
            )
            writes.append((manifest_path, json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")))

            for dest, _b in writes:
                self._ensure_not_vanilla_file(dest, "保存补丁工程", van_inodes, protect_romfs=True)
            for dest in unlinks:
                self._ensure_not_vanilla_file(dest, "保存补丁工程", van_inodes, protect_romfs=True)
            write_resolved = {dest.resolve() for dest, _b in writes}
            overlap = [str(dest) for dest in unlinks if dest.resolve() in write_resolved]
            if overlap:
                raise RuntimeError(f"原子提交内部冲突：同一文件同时处于写入与删除列表: {', '.join(overlap)}")

            mp.atomic_commit_files(writes, unlinks, expected_originals=expected_originals)

            self._exported_project_snapshots[proj_fs_id] = {
                "initial_disk_job_bf": initial_disk_job_bf,
                "base_0_job_bf": base_0_job_bf,
                "owned_job_fields": owned_job_fields,
                "last_cur_job_bf": copy.deepcopy(self.cur_job),
                "initial_disk_msg": initial_disk_msg,
                "base_0_msg": base_0_msg,
                "owned_msg_keys": owned_msg_keys,
                "last_cur_msg": _copy_msg_state(self._cur_msg_state()),
            }
            return manifest

    def _build_msbt_bytes_from_state(
        self,
        merged_state: dict[str, Any],
        *,
        base_doc: msbt.MsbtDocument | None = None,
    ) -> bytes:
        src_doc = base_doc if base_doc is not None else self.van_msg_doc
        assert src_doc is not None
        return msb.build_msbt_bytes_from_state(merged_state, src_doc)

    def export_romfs(self, out_romfs_dir: Path) -> dict[str, int]:
        """Export RomFS mod (`GameData/Job.bin` + `Msg/CNzh/Job.msbt.zst`) with full safety & repeat tracking."""
        raw_dir = Path(out_romfs_dir)
        # Derive final data_root BEFORE path protection checks!
        if raw_dir.name.lower() == "romfs" or (raw_dir / "GameData").is_dir():
            data_root = raw_dir
        else:
            data_root = raw_dir / "romfs"

        dest_bin = data_root / "GameData" / "Job.bin"
        dest_msg = data_root / "Msg" / "CNzh" / "Job.msbt.zst"

        if self._is_g0_target_dir(raw_dir, data_root, dest_bin.parent, dest_bin, dest_msg.parent, dest_msg):
            raise ValueError(
                "禁止使用「导出 RomFS Mod」直接写入 G0 Mod 目录（含通过符号链接指向 G0 的目录，会破坏 .plan 与 resources.bin 一致性）；"
                "请使用「保存回当前 Mod」，或选择独立的 RomFS 输出目录。"
            )
        self._ensure_not_protected_dir(raw_dir, "导出 RomFS Mod", protect_romfs=True, forbid_ancestor=False)
        self._ensure_not_protected_dir(data_root, "导出 RomFS Mod", protect_romfs=True, forbid_ancestor=True)

        van_inodes = self._vanilla_file_inodes(include_romfs=True)
        self._ensure_not_vanilla_file(dest_bin, "导出 RomFS Mod", van_inodes, protect_romfs=True)
        self._ensure_not_vanilla_file(dest_msg, "导出 RomFS Mod", van_inodes, protect_romfs=True)

        data_root.mkdir(parents=True, exist_ok=True)
        dir_id = _dir_fs_id(data_root)

        with self._export_lock, mp.project_export_lock(data_root):
            snap = self._exported_romfs_snapshots.get(dir_id)
            writes: list[tuple[Path, bytes]] = []
            unlinks: list[Path] = []
            expected_originals: dict[Path, bytes | None] = {}
            counts = {"gamedata": 0, "msg": 0, "removed": 0}

            # 1. Job.bin: ownership-aware 3-way merge; never clobber pre-existing identical edits on undo
            disk_bin_raw = dest_bin.read_bytes() if dest_bin.is_file() else None
            disk_bin_bf: gb.BinFile | None = gb.read_bin(disk_bin_raw) if disk_bin_raw is not None else None
            eff_disk_job_bf = disk_bin_bf if disk_bin_bf is not None else self.van_job

            if snap is not None:
                initial_disk_job_bf = snap["initial_disk_job_bf"]
                base_0_job_bf = snap["base_0_job_bf"]
                owned_job_fields: set[tuple[str, str, str]] = set(snap["owned_job_fields"])
                prev_bf = self._build_owned_bin_baseline(
                    base_0_job_bf, snap["last_cur_job_bf"], owned_job_fields
                )
            else:
                initial_disk_job_bf = copy.deepcopy(eff_disk_job_bf)
                base_0_job_bf = ma.reconcile_first_export_bin_baseline(
                    self.van_job, initial_disk_job_bf, self.base_job
                )
                owned_job_fields = set()
                prev_bf = base_0_job_bf

            has_bin_change = bool(gb.diff_bins(prev_bf, self.cur_job).get("tables"))
            if has_bin_change:
                if disk_bin_bf is not None:
                    merged_bytes, m_info = ma.merge_bin_three_way(prev_bf, disk_bin_bf, self.cur_job)
                    if m_info.get("conflicts"):
                        raise ValueError(f"导出 RomFS 合并冲突 (Job.bin): {m_info['conflicts'][:3]}")
                    gv.verify_raw_bin_bytes(merged_bytes)
                    final_job_bf = gb.read_bin(merged_bytes)
                else:
                    final_job_bf = self.cur_job
                owned_job_fields = self._update_owned_bin_fields(
                    owned_job_fields, prev_bf, self.cur_job, final_job_bf, initial_disk_job_bf
                )
            else:
                final_job_bf = eff_disk_job_bf

            job_has_diff = bool(gb.diff_bins(self.van_job, final_job_bf).get("tables"))
            new_job_sha: str | None = snap.get("job_sha") if snap is not None else None
            if has_bin_change:
                if job_has_diff:
                    blob = gb.write_bin(final_job_bf)
                    gv.verify_raw_bin_bytes(blob)
                    expected_originals[dest_bin] = disk_bin_raw
                    writes.append((dest_bin, blob))
                    new_job_sha = hashlib.sha256(blob).hexdigest()
                    counts["gamedata"] = 1
                elif disk_bin_raw is not None:
                    expected_originals[dest_bin] = disk_bin_raw
                    unlinks.append(dest_bin)
                    new_job_sha = None
                    counts["removed"] += 1

            # 2. Job.msbt.zst: ownership-aware 3-way merge preserving arg tags, literal braces, and raw blobs
            disk_msg_raw = dest_msg.read_bytes() if dest_msg.is_file() else None
            disk_msg_doc = msbt.load_doc(str(dest_msg)) if disk_msg_raw is not None else None
            merged_msg_state = _copy_msg_state(self._van_msg_state)
            initial_disk_msg = _copy_msg_state(self._van_msg_state)
            base_0_msg = _copy_msg_state(self._van_msg_state)
            owned_msg_keys: set[str] = set()
            new_msg_sha: str | None = snap.get("msg_sha") if snap is not None else None

            if self.cur_msg_doc is not None:
                cur_s = self._cur_msg_state()
                disk_s = (
                    _read_msg_state(disk_msg_doc)
                    if disk_msg_doc is not None
                    else _copy_msg_state(self._van_msg_state)
                )
                if snap is not None:
                    initial_disk_msg = snap["initial_disk_msg"]
                    base_0_msg = snap["base_0_msg"]
                    owned_msg_keys = set(snap["owned_msg_keys"])
                    prev_s = self._build_owned_msg_baseline(base_0_msg, snap["last_cur_msg"], owned_msg_keys)
                else:
                    initial_disk_msg = _copy_msg_state(disk_s)
                    base_0_msg = self._build_initial_msg_base(initial_disk_msg)
                    owned_msg_keys = set()
                    prev_s = base_0_msg

                has_msg_change = not _msg_states_equal(cur_s, prev_s)
                if has_msg_change:
                    merged_msg_state = self._three_way_merge_msg_states(prev_s, disk_s, cur_s)
                    owned_msg_keys = self._update_owned_msg_keys(
                        owned_msg_keys, prev_s, cur_s, merged_msg_state, initial_disk_msg
                    )
                    if not _msg_states_equal(merged_msg_state, self._van_msg_state):
                        zblob = self._build_msbt_bytes_from_state(
                            merged_msg_state,
                            base_doc=disk_msg_doc if disk_msg_doc is not None else self.van_msg_doc,
                        )
                        expected_originals[dest_msg] = disk_msg_raw
                        writes.append((dest_msg, zblob))
                        new_msg_sha = hashlib.sha256(zblob).hexdigest()
                        counts["msg"] = 1
                    elif disk_msg_raw is not None:
                        expected_originals[dest_msg] = disk_msg_raw
                        unlinks.append(dest_msg)
                        new_msg_sha = None
                        counts["removed"] += 1
                else:
                    merged_msg_state = disk_s
            merged_msg_texts = merged_msg_state["texts"]

            # 3. Validate final Job.bin against target RomFS directory's effective Skill/Item/Person bins (P1-3)
            if job_has_diff and has_bin_change:
                t_sids, t_iids, t_pids = self._resolve_target_ids_for_gamedata_dir(data_root / "GameData")
                val = self.validate_for_export(
                    target_is_g0=False,
                    candidate_job=final_job_bf,
                    before_job=eff_disk_job_bf,
                    target_skill_ids=t_sids,
                    target_item_ids=t_iids,
                    target_person_ids=t_pids,
                    target_msg_texts=merged_msg_texts,
                )
                if val["errors"]:
                    raise ValueError("导出 RomFS 校验失败：\n" + "\n".join(f"- {e}" for e in val["errors"][:10]))

            for dest, _b in writes:
                self._ensure_not_vanilla_file(dest, "导出 RomFS Mod", van_inodes, protect_romfs=True)
            for dest in unlinks:
                self._ensure_not_vanilla_file(dest, "导出 RomFS Mod", van_inodes, protect_romfs=True)

            if writes or unlinks:
                mp.atomic_commit_files(writes, unlinks, expected_originals=expected_originals)

            self._exported_romfs_snapshots[dir_id] = {
                "initial_disk_job_bf": initial_disk_job_bf,
                "base_0_job_bf": base_0_job_bf,
                "owned_job_fields": owned_job_fields,
                "last_cur_job_bf": copy.deepcopy(self.cur_job),
                "job_sha": new_job_sha,
                "initial_disk_msg": initial_disk_msg,
                "base_0_msg": base_0_msg,
                "owned_msg_keys": owned_msg_keys,
                "last_cur_msg": _copy_msg_state(self._cur_msg_state()),
                "msg_sha": new_msg_sha,
            }
            return counts
