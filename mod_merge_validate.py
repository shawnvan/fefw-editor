"""mod_merge_validate.py - Layer 2 standalone content and cross-table reference validation.

Depends only on stdlib, leaf/core modules, Layer 0 (`mod_merge_models`, `mod_merge_diagnostics`),
and Layer 1 (`mod_merge_inputs`). Internal control flow is preserved verbatim.
"""
from __future__ import annotations

import collections
from pathlib import Path
from typing import Any

import fefw_schema as schema
import gamedata_bin as gb
import gamedata_verify as gv
import job_config as jc
import map_config as mc
import merge_adapters as ma
import mod_global_save as mgs
import mod_merge_diagnostics as mmpf
import mod_merge_dispos as mmd
import mod_merge_icon as mmi
import mod_merge_inputs as mm_inputs
import mod_merge_terrain as mmt
from mod_merge_models import (
    MergePlan,
    MergeValidationError,
    RESOURCE_TABLE_NAME,
    _CONFIRMED_REF_SPECS,
    _DEF_CATALOG_FILES,
    _DISPOS_AI_ARG_SPECS,
    _FIELD_ZH_LABELS,
    _PERSON_SENTINELS,
    _RELIANCE_COL,
    _aggregate_unknown_tid_warnings,
    _find_rel_by_lower,
    _is_dispos_bin,
    _target_kind_touched_files,
)

def _check_person_reliance_post_integrity(
    van_p_bf: gb.BinFile,
    merged_p_bytes: bytes,
    van_r_bf: gb.BinFile | None,
    merged_r_bytes: bytes | None,
    *,
    person_conflict_fields: set[tuple[str, str]],
) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """Verify readback integrity and Person<->Reliance consistency.

    Returns `(person_blockers, reliance_blockers)` as lists of `(row_key, reason)`.
    """
    p_blockers: list[tuple[str, str]] = []
    r_blockers: list[tuple[str, str]] = []

    try:
        gv.verify_raw_bin_bytes(merged_p_bytes)
        mp_bf = gb.read_bin(merged_p_bytes)
    except Exception as exc:
        p_blockers.append(("Person.bin", f"合并后 Person.bin 回读校验失败：{exc}"))
        return p_blockers, r_blockers

    vp_tbl = van_p_bf.table("個人")
    mp_tbl = mp_bf.table("個人")
    if vp_tbl is None or mp_tbl is None:
        p_blockers.append(("Person.bin", "Person.bin 缺少 '個人' 表"))
        return p_blockers, r_blockers

    # Check FNV-1 64-bit / low-32-bit PID hash collisions across all merged PIDs
    seen64: dict[int, str] = {}
    seen32: dict[int, str] = {}
    van_pids = {r.key for r in vp_tbl.rows if r.key}
    for r in mp_tbl.rows:
        if not r.key:
            continue
        h64 = ma.fnv1_64(r.key)
        h32 = h64 & 0xFFFFFFFF
        if h64 in seen64 and seen64[h64] != r.key:
            if r.key not in van_pids or seen64[h64] not in van_pids:
                p_blockers.append((r.key, f"角色 PID 64 位哈希冲突：{r.key} 与 {seen64[h64]}"))
        elif h32 in seen32 and seen32[h32] != r.key:
            if r.key not in van_pids or seen32[h32] not in van_pids:
                p_blockers.append((r.key, f"角色 PID 低 32 位哈希冲突 (0x{h32:08X})：{r.key} 与 {seen32[h32]}"))
        seen64.setdefault(h64, r.key)
        seen32.setdefault(h32, r.key)

    # Check newly introduced duplicate non-zero 通し番号
    van_serial_holders: dict[int, set[str]] = {}
    for r in vp_tbl.rows:
        ser = int(r.values.get("通し番号", 0) or 0)
        if ser > 0 and r.key:
            van_serial_holders.setdefault(ser, set()).add(r.key)
    merged_serial_holders: dict[int, list[str]] = {}
    for r in mp_tbl.rows:
        ser = int(r.values.get("通し番号", 0) or 0)
        if ser > 0 and r.key:
            merged_serial_holders.setdefault(ser, []).append(r.key)
    for ser, holders in sorted(merged_serial_holders.items()):
        if len(holders) > 1:
            van_h = van_serial_holders.get(ser, set())
            if set(holders) != van_h:
                # Skip only if every involved row has an unresolved conflict on 通し番号
                if not all((pid, "通し番号") in person_conflict_fields for pid in holders):
                    p_blockers.append((
                        ", ".join(holders[:3]),
                        f"合并后角色通行编号（通し番号={ser}）发生碰撞：{', '.join(holders[:5])}",
                    ))

    # Reliance readback & square matrix check
    mr_bf: gb.BinFile | None = None
    if merged_r_bytes is not None:
        try:
            gv.verify_raw_bin_bytes(merged_r_bytes)
            mr_bf = gb.read_bin(merged_r_bytes)
        except Exception as exc:
            r_blockers.append(("Reliance.bin", f"合并后 Reliance.bin 回读校验失败：{exc}"))
            return p_blockers, r_blockers
        sup = mr_bf.table("支援一覧")
        if sup is None:
            r_blockers.append(("Reliance.bin", "合并后 Reliance.bin 缺少 '支援一覧' 表"))
            return p_blockers, r_blockers
        keys = [r.key for r in sup.rows]
        dim = len(keys)
        if any(not k for k in keys) or len(set(keys)) != dim:
            r_blockers.append(("支援一覧", "合并后 Reliance.bin::支援一覧 存在空键或重复 RID"))
        for r in sup.rows:
            vec = r.values.get(_RELIANCE_COL)
            if not isinstance(vec, list) or len(vec) != dim:
                r_blockers.append((
                    r.key or "支援一覧",
                    f"合并后 Reliance.bin::支援一覧 矩阵维度不一致（行 {r.key} 长度 {len(vec) if isinstance(vec, list) else '无效'} != {dim}）",
                ))
                break

    # Cross-check Person.支援関係 against final Reliance.支援一覧
    eff_r_bf = mr_bf if mr_bf is not None else van_r_bf
    if eff_r_bf is not None and van_r_bf is not None:
        eff_sup = eff_r_bf.table("支援一覧")
        van_sup = van_r_bf.table("支援一覧")
        if eff_sup is not None and van_sup is not None:
            final_rids = {r.key for r in eff_sup.rows if r.key}
            van_rids = {r.key for r in van_sup.rows if r.key}
            van_p_by_key = {r.key: r for r in vp_tbl.rows if r.key}
            for r in mp_tbl.rows:
                if not r.key:
                    continue
                if (r.key, "支援関係") in person_conflict_fields:
                    continue
                rel_id = str(r.values.get("支援関係", "") or "")
                if not rel_id or rel_id == "RID_無し":
                    continue
                vr = van_p_by_key.get(r.key)
                van_rel_id = str(vr.values.get("支援関係", "") or "") if vr is not None else ""
                was_preexisting_invalid = (vr is not None and van_rel_id == rel_id and rel_id not in van_rids)
                if rel_id not in final_rids and not was_preexisting_invalid:
                    p_blockers.append((
                        r.key,
                        f"角色 {r.key} 的支援关系 {rel_id} 在合并后的 Reliance.bin::支援一覧 中不存在，无法确认对应关系",
                    ))

    return p_blockers, r_blockers


class _MergedLayeredView:
    """Session-free layered view resolving `GameData/*.bin` in priority order: merged > vanilla."""

    def __init__(
        self,
        van_base: Path,
        van_gd: Path,
        final_bins: dict[str, gb.BinFile],
        *,
        van_index: mm_inputs._VanillaPathIndex | None = None,
        preloaded_vanilla_bins: dict[str, gb.BinFile] | None = None,
    ) -> None:
        self.van_base = van_base
        self.van_gd = van_gd
        self.final_bins = final_bins
        self._final_by_low: dict[str, gb.BinFile] = {k.lower(): v for k, v in final_bins.items()}
        self._van_index = van_index if van_index is not None else mm_inputs._VanillaPathIndex(van_base, van_gd)
        self._van_cache: dict[str, gb.BinFile | None] = {}
        if preloaded_vanilla_bins:
            for k, bf in preloaded_vanilla_bins.items():
                low = k.lower()
                if low.startswith("gamedata/"):
                    self._van_cache[low[len("gamedata/"):]] = bf
                else:
                    self._van_cache[low] = bf

    def resolve_vanilla_bin(self, gd_rel: str) -> gb.BinFile | None:
        key = gd_rel.lower()
        if key not in self._van_cache:
            vp = mm_inputs.find_vanilla_file(self.van_base, self.van_gd, f"GameData/{gd_rel}", van_index=self._van_index)
            if vp is not None and vp.is_file():
                try:
                    self._van_cache[key] = gb.read_bin(vp)
                except Exception:
                    self._van_cache[key] = None
            else:
                self._van_cache[key] = None
        return self._van_cache[key]

    def resolve_vanilla_bin_strict(self, gd_rel: str) -> gb.BinFile | None:
        """Strictly load vanilla `GameData/<gd_rel>`: returns None only if absent, raises on read/parse error."""
        key = gd_rel.lower()
        if key in self._van_cache and self._van_cache[key] is not None:
            return self._van_cache[key]
        vp = mm_inputs.find_vanilla_file(self.van_base, self.van_gd, f"GameData/{gd_rel}", van_index=self._van_index)
        if vp is None:
            return None
        try:
            bf = gb.read_bin(vp)
        except Exception as exc:
            raise MergeValidationError(
                f"校验阶段读取或解析原版 GameData/{gd_rel} 失败，无法确认定义是否被删除：{exc}"
            ) from exc
        self._van_cache[key] = bf
        return bf

    def resolve_final_bin(self, gd_rel: str) -> gb.BinFile | None:
        rel_low = f"gamedata/{gd_rel}".lower()
        if rel_low in self._final_by_low:
            return self._final_by_low[rel_low]
        return self.resolve_vanilla_bin(gd_rel)

    def resolve_table_ids(
        self,
        filenames: tuple[str, ...],
        table_name: str,
        *,
        vanilla_only: bool = False,
    ) -> set[str] | None:
        ids: set[str] = set()
        found = False
        for fn in filenames:
            bf = self.resolve_vanilla_bin(fn) if vanilla_only else self.resolve_final_bin(fn)
            if bf is None:
                continue
            found = True
            tbl = bf.table(table_name)
            if tbl is not None:
                ids.update(r.key for r in tbl.rows if r.key)
        return ids if found else None


def _validate_job_bin_standalone(
    cand_bf: gb.BinFile,
    van_bf: gb.BinFile | None,
    *,
    final_sids: set[str] | None,
    van_sids: set[str] | None,
    final_iids: set[str] | None,
    van_iids: set[str] | None,
    final_pids: set[str] | None,
    van_pids: set[str] | None,
    diag_records_out: list[dict[str, Any]] | None = None,
) -> tuple[list[str], list[str]]:
    """Standalone session-free Job.bin structural and reference validation."""
    errors: list[str] = []
    warnings: list[str] = []
    rel = "GameData/Job.bin"

    def _emit_job_err(
        msg: str,
        *,
        category: str,
        table: str = "",
        group: str = "",
        row_key: str = "",
        excel_row: int = 0,
        obj_display: str = "",
        field: str = "",
        token: str = "",
        target_kind: str = "",
        row_id: str = "",
    ) -> None:
        errors.append(msg)
        if diag_records_out is not None:
            diag_records_out.append({
                "severity": mmpf.SEV_ERROR,
                "category": category,
                "rel_path": rel,
                "table": table,
                "group": group,
                "row_key": row_key,
                "excel_row": excel_row,
                "obj_display": obj_display or row_key,
                "field": field,
                "token": token,
                "target_kind": target_kind,
                "row_id": row_id,
                "message": msg,
            })

    def _emit_job_warn(
        msg: str,
        *,
        table: str = "",
        group: str = "",
        row_key: str = "",
        excel_row: int = 0,
        obj_display: str = "",
        field: str = "",
        token: str = "",
        target_kind: str = "",
    ) -> None:
        warnings.append(msg)
        if diag_records_out is not None:
            diag_records_out.append({
                "severity": mmpf.SEV_WARNING,
                "category": mmpf.CAT_HISTORICAL_WARNING,
                "rel_path": rel,
                "table": table,
                "group": group,
                "row_key": row_key,
                "excel_row": excel_row,
                "obj_display": obj_display or row_key,
                "field": field,
                "token": token,
                "target_kind": target_kind,
                "message": msg,
            })

    jt = cand_bf.table("兵種")
    if jt is None:
        _emit_job_err(
            f"{rel}: 缺少 '兵種' 表，无法验证结构",
            category=mmpf.CAT_JOB_STRUCTURE,
            table="兵種",
        )
        return errors, warnings
    van_jt = van_bf.table("兵種") if van_bf is not None else None
    van_jmap = {r.key: r for r in van_jt.rows if r.key} if van_jt is not None else {}

    seen_jids: set[str] = set()
    valid_jids: set[str] = set()
    for idx, r in enumerate(jt.rows):
        er = int(getattr(r, "excel_row", 0) or 0)
        if not r.key:
            _emit_job_err(
                f"{rel} [兵種/#{idx}] 缺少兵种 JID",
                category=mmpf.CAT_JOB_STRUCTURE,
                table="兵種",
                row_key="",
                excel_row=er,
                obj_display=f"兵種/#{idx}",
            )
        elif r.key in seen_jids:
            _emit_job_err(
                f"{rel} [兵種/{r.key}] 存在重复兵种 JID: {r.key}",
                category=mmpf.CAT_JOB_STRUCTURE,
                table="兵種",
                row_key=r.key,
                excel_row=er,
                obj_display=f"兵種/{r.key}",
                token=r.key,
                target_kind="JID",
            )
        else:
            seen_jids.add(r.key)
            valid_jids.add(r.key)
    van_jids = {r.key for r in van_jt.rows if r.key} if van_jt is not None else set()

    rt = cand_bf.table("乗り物")
    van_rt = van_bf.table("乗り物") if van_bf is not None else None
    valid_rids = {r.key for r in rt.rows if r.key} if rt is not None else set()
    van_rids = {r.key for r in van_rt.rows if r.key} if van_rt is not None else set()

    st = cand_bf.table("支援効果")
    van_st = van_bf.table("支援効果") if van_bf is not None else None
    valid_supports: set[str] = set()
    van_supports = {g.name for g in van_st.groups if g.name} if van_st is not None else set()
    if st is not None:
        lo16, hi16 = jc.SCALAR_TYPE_BOUNDS["s16"]
        for gi, g in enumerate(st.groups):
            if not g.name:
                _emit_job_err(
                    f"{rel} [支援効果/#{gi}] 分组名称为空",
                    category=mmpf.CAT_JOB_STRUCTURE,
                    table="支援効果",
                    obj_display=f"支援効果/#{gi}",
                )
                continue
            if g.name in valid_supports:
                _emit_job_err(
                    f"{rel} [支援効果/{g.name}] 存在重复分组名称",
                    category=mmpf.CAT_JOB_STRUCTURE,
                    table="支援効果",
                    group=g.name,
                    row_key=g.name,
                    obj_display=f"支援効果/{g.name}",
                    token=g.name,
                    target_kind="SUPPORT",
                )
            valid_supports.add(g.name)
            if g.name == jc.SUPPORT_EMPTY_GROUP:
                if len(g.rows) != 0:
                    _emit_job_err(
                        f"{rel} [支援効果/{g.name}] 空占位分组应为 0 行，实际 {len(g.rows)} 行",
                        category=mmpf.CAT_JOB_STRUCTURE,
                        table="支援効果",
                        group=g.name,
                        row_key=g.name,
                        obj_display=f"支援効果/{g.name}",
                        target_kind="SUPPORT",
                    )
            elif len(g.rows) != len(jc.SUPPORT_STAGE_LABELS):
                _emit_job_err(
                    f"{rel} [支援効果/{g.name}] 应固定为 {len(jc.SUPPORT_STAGE_LABELS)} 个阶段行，实际 {len(g.rows)} 行",
                    category=mmpf.CAT_JOB_STRUCTURE,
                    table="支援効果",
                    group=g.name,
                    row_key=g.name,
                    obj_display=f"支援効果/{g.name}",
                    target_kind="SUPPORT",
                )
            for ri, sr in enumerate(g.rows):
                for sk, _szh in jc.SUPPORT_STAT_FIELDS:
                    sv = sr.values.get(sk, 0)
                    if isinstance(sv, bool) or not isinstance(sv, int) or sv < lo16 or sv > hi16:
                        _emit_job_err(
                            f"{rel} [支援効果/{g.name}[Lv{ri}]] 字段「{sk}」值 {sv!r} 超出 s16 范围",
                            category=mmpf.CAT_JOB_STRUCTURE,
                            table="支援効果",
                            group=g.name,
                            row_key=g.name,
                            excel_row=int(getattr(sr, "excel_row", 0) or 0),
                            obj_display=f"支援効果/{g.name}[Lv{ri}]",
                            field=sk,
                            row_id=f"stage:{ri}",
                        )

    van_field_allow: dict[tuple[str, str], collections.Counter[str]] = {}

    def _get_van_field_counter(obj_lbl: str, van_row: gb.Row | None, field_name: str) -> collections.Counter[str]:
        ck = (obj_lbl, field_name)
        if ck not in van_field_allow:
            cnt: collections.Counter[str] = collections.Counter()
            if van_row is not None:
                vv = van_row.values.get(field_name)
                if isinstance(vv, (list, tuple)):
                    for elem in vv:
                        es = str(elem or "")
                        if es:
                            cnt[es] += 1
                elif vv:
                    cnt[str(vv)] += 1
            van_field_allow[ck] = cnt
        return van_field_allow[ck]

    def _check_ref(
        table_name: str,
        row_key: str,
        excel_row: int,
        obj_lbl: str,
        van_row: gb.Row | None,
        field_name: str,
        token: str,
        kind_lbl: str,
        target_kind: str,
        valid_set: set[str] | None,
        van_valid_set: set[str] | None,
        sentinels: frozenset[str] = frozenset({""}),
    ) -> None:
        if not token or token in sentinels or valid_set is None:
            return
        if token in valid_set:
            return
        was_valid_in_van = bool(van_valid_set is not None and token in van_valid_set)
        if not was_valid_in_van:
            vcnt = _get_van_field_counter(obj_lbl, van_row, field_name)
            if vcnt[token] > 0:
                vcnt[token] -= 1
                _emit_job_warn(
                    f"[原版原有] {rel} [{obj_lbl}] 字段「{field_name}」缺少{kind_lbl} {token}",
                    table=table_name,
                    row_key=row_key,
                    excel_row=excel_row,
                    obj_display=obj_lbl,
                    field=field_name,
                    token=token,
                    target_kind=target_kind,
                )
                return
        cat = mmpf.CAT_DELETED_REF if was_valid_in_van else mmpf.CAT_MISSING_REF
        _emit_job_err(
            f"{rel} [{obj_lbl}] 字段「{field_name}」引用了不存在的{kind_lbl}：{token}",
            category=cat,
            table=table_name,
            row_key=row_key,
            excel_row=excel_row,
            obj_display=obj_lbl,
            field=field_name,
            token=token,
            target_kind=target_kind,
        )

    for r in jt.rows:
        if not r.key:
            continue
        vr = van_jmap.get(r.key)
        er = int(getattr(r, "excel_row", 0) or 0)
        obj_lbl = f"兵種/{r.key}"
        for rf in jc.REF_FIELDS:
            val = r.values.get(rf)
            if not isinstance(val, str):
                _emit_job_err(
                    f"{rel} [{obj_lbl}] 字段「{rf}」引用值必须为字符串（收到 {val!r}）",
                    category=mmpf.CAT_JOB_STRUCTURE,
                    table="兵種",
                    row_key=r.key,
                    excel_row=er,
                    obj_display=obj_lbl,
                    field=rf,
                    target_kind="JID",
                )
            else:
                _check_ref("兵種", r.key, er, obj_lbl, vr, rf, val, "兵种 JID", "JID", valid_jids, van_jids, schema.JOB_SENTINELS)
        _check_ref(
            "兵種", r.key, er, obj_lbl, vr, "乗り物", str(r.values.get("乗り物", "") or ""),
            "坐骑 RID", "RID", valid_rids, van_rids, schema.RIDE_SENTINELS,
        )
        _check_ref(
            "兵種", r.key, er, obj_lbl, vr, "支援効果", str(r.values.get("支援効果", "") or ""),
            "支援效果分组", "SUPPORT", valid_supports, van_supports,
        )
        for iid_f in ("CC必要アイテム", "CC表示武器"):
            _check_ref(
                "兵種", r.key, er, obj_lbl, vr, iid_f, str(r.values.get(iid_f, "") or ""),
                "道具 IID", "IID", final_iids, van_iids, schema.ITEM_SENTINELS,
            )
        for iid in (r.values.get("専用装備", []) or []):
            _check_ref(
                "兵種", r.key, er, obj_lbl, vr, "専用装備", str(iid or ""),
                "专用装备 IID", "IID", final_iids, van_iids, schema.ITEM_SENTINELS,
            )
        for sf, _slbl in jc.SKILL_ARRAY_FIELDS:
            for sid in (r.values.get(sf, []) or []):
                _check_ref(
                    "兵種", r.key, er, obj_lbl, vr, sf, str(sid or ""),
                    "特技 SID", "SID", final_sids, van_sids, schema.SKILL_SENTINELS,
                )
        for pid in (r.values.get("CC禁止キャラ", []) or []):
            _check_ref(
                "兵種", r.key, er, obj_lbl, vr, "CC禁止キャラ", str(pid or ""),
                "角色 PID", "PID", final_pids, van_pids,
            )

    if rt is not None:
        van_rmap = {r.key: r for r in van_rt.rows if r.key} if van_rt is not None else {}
        for rr in rt.rows:
            if not rr.key:
                continue
            vrr = van_rmap.get(rr.key)
            er = int(getattr(rr, "excel_row", 0) or 0)
            obj_lbl = f"乗り物/{rr.key}"
            _check_ref(
                "乗り物", rr.key, er, obj_lbl, vrr, "重複変換", str(rr.values.get("重複変換", "") or ""),
                "坐骑 RID", "RID", valid_rids, van_rids, schema.RIDE_SENTINELS,
            )
            for rsf, _rslbl in jc.RIDE_SKILL_ARRAY_FIELDS:
                for sid in (rr.values.get(rsf, []) or []):
                    _check_ref(
                        "乗り物", rr.key, er, obj_lbl, vrr, rsf, str(sid or ""),
                        "特技 SID", "SID", final_sids, van_sids, schema.SKILL_SENTINELS,
                    )

    return errors, warnings


def _conflict_hint_for_id(
    plan: MergePlan,
    choices: dict[str, str] | None,
    target_id: str,
) -> str:
    """Return an actionable hint naming re-selectable conflict(s) related to `target_id`."""
    if not target_id or not plan.conflicts:
        return ""
    hits: list[str] = []
    ch_map = choices or {}
    for cid, citem in plan.conflicts.items():
        if citem.table == RESOURCE_TABLE_NAME or citem.resource_meta is not None:
            continue
        matched = False
        if citem.row_key == target_id or citem.group == target_id:
            matched = True
        elif isinstance(citem.struct_meta, dict) and citem.struct_meta.get("raw_key") == target_id:
            matched = True
        elif isinstance(citem.dispos_meta, dict):
            dmeta = citem.dispos_meta
            for vdict in (dmeta.get("base_values"), dmeta.get("a_values"), dmeta.get("b_values")):
                if not isinstance(vdict, dict):
                    continue
                for fv in vdict.values():
                    if fv == target_id:
                        matched = True
                        break
                    if isinstance(fv, str) and target_id in [p.strip() for p in fv.split(",")]:
                        matched = True
                        break
                if matched:
                    break
            if not matched and dmeta.get("unit_kind") == mmd.DISPOS_UNIT_ROW:
                for skey in ("base_snapshot", "a_snapshot", "b_snapshot"):
                    snap = dmeta.get(skey)
                    if not isinstance(snap, dict):
                        continue
                    for fv in (snap.get("values") or {}).values():
                        if fv == target_id or (
                            isinstance(fv, str) and target_id in [p.strip() for p in fv.split(",")]
                        ):
                            matched = True
                            break
                    if matched:
                        break
        else:
            for v in (citem.base_val, citem.a_val, citem.b_val):
                if v == target_id or (isinstance(v, (list, tuple)) and target_id in v):
                    matched = True
                    break
                if isinstance(v, str) and target_id in [p.strip() for p in v.split(",")]:
                    matched = True
                    break
        if matched:
            cur = ch_map.get(cid, "未选")
            loc = f"{citem.rel_path} [{citem.table}/{citem.group or citem.row_key}]"
            if isinstance(citem.dispos_meta, dict):
                loc = f"{citem.rel_path} [{citem.table}/{citem.group}/行{citem.dispos_meta.get('excel_row')}]"
            if citem.field_display:
                loc += f"({citem.field_display})"
            hits.append(f"{loc}, 当前选择={cur}")
            if len(hits) >= 2:
                break
    if not hits:
        return ""
    return "（可改选冲突：" + "；".join(hits) + "）"


def _iter_dispos_ai_arg_refs_detailed(row: gb.Row) -> list[tuple[str, str, str, int, str, str]]:
    """Extract confirmed `(action_field, behavior_name, arg_field, slot_idx, target_kind, token)` refs."""
    out: list[tuple[str, str, str, int, str, str]] = []
    for act_f, arg_f in (("攻撃", "攻撃引数"), ("移動", "移動引数")):
        act = str(row.values.get(act_f, "") or "").strip()
        arg = str(row.values.get(arg_f, "") or "").strip()
        if not act or not arg:
            continue
        spec = _DISPOS_AI_ARG_SPECS.get((act_f, arg_f, act))
        if spec is None:
            continue
        target_kind, slot_idx = spec
        parts = [p.strip() for p in arg.split(",")]
        if slot_idx < len(parts):
            tok = parts[slot_idx]
            if not tok:
                continue
            if target_kind == "PID" and tok in _PERSON_SENTINELS:
                continue
            if target_kind == "IID" and tok in schema.ITEM_SENTINELS:
                continue
            if target_kind == "SID" and tok in schema.SKILL_SENTINELS:
                continue
            out.append((act_f, act, arg_f, slot_idx, target_kind, tok))
    return out


def _iter_dispos_ai_arg_refs(row: gb.Row) -> list[tuple[str, str, str]]:
    """Extract confirmed `(arg_field, target_kind, token)` refs from a `Dispos/*.bin::配置` row."""
    return [(arg_f, tk, tok) for _af, _an, arg_f, _si, tk, tok in _iter_dispos_ai_arg_refs_detailed(row)]




def _iter_str_tokens(val: Any) -> list[str]:
    """Recursively extract non-empty string tokens from scalar, 1D, or 2D list/tuple values."""
    out: list[str] = []
    if isinstance(val, str):
        if val:
            out.append(val)
    elif isinstance(val, (list, tuple)):
        for elem in val:
            out.extend(_iter_str_tokens(elem))
    return out


def _iter_table_row_ref_entries_structured(
    tbl: gb.Table,
    fields: tuple[str, ...],
    sentinels: frozenset[str],
    *,
    ignore_self_key: bool = False,
) -> list[tuple[str, str, str, int, str, str, str, str, tuple[str, ...]]]:
    """Return `[(table_name, group_name, row_key, excel_row, obj_label, field, token, scope, allowance_key), ...]`."""
    out: list[tuple[str, str, str, int, str, str, str, str, tuple[str, ...]]] = []

    def _rows_have_unique_keys(rows: list[gb.Row]) -> bool:
        keys = [r.key for r in rows]
        return bool(keys) and all(bool(k) for k in keys) and len(set(keys)) == len(keys)

    def _rows_have_unique_erows(rows: list[gb.Row]) -> bool:
        erows = [int(getattr(r, "excel_row", 0) or 0) for r in rows]
        return bool(erows) and all(e > 0 for e in erows) and len(set(erows)) == len(erows)

    def _emit_rows(scope: str, group_name: str, rows: list[gb.Row], is_grouped: bool) -> None:
        use_key = (not is_grouped) and _rows_have_unique_keys(rows)
        use_erow = (not use_key) and _rows_have_unique_erows(rows)
        for idx, r in enumerate(rows):
            obj = f"{scope}[#{idx}]" if is_grouped else f"{scope}/{r.key or f'#{idx}'}"
            er_val = int(getattr(r, "excel_row", 0) or 0)
            if use_key:
                apfx: tuple[str, ...] = ("key", scope, r.key)
            elif use_erow:
                apfx = ("erow", scope, str(er_val))
            else:
                apfx = ("scope", scope)
            self_k = r.key if ignore_self_key else ""
            for fld in fields:
                for tok_s in _iter_str_tokens(r.values.get(fld)):
                    if tok_s not in sentinels and (not self_k or tok_s != self_k):
                        out.append((tbl.name, group_name, str(r.key or ""), er_val, obj, fld, tok_s, scope, apfx + (fld, tok_s)))

    if tbl.kind == 2:
        for grp in tbl.groups:
            _emit_rows(f"{tbl.name}/{grp.name}", grp.name, grp.rows, True)
    else:
        _emit_rows(tbl.name, "", tbl.rows, False)
    return out


def _iter_table_row_ref_entries(
    tbl: gb.Table,
    fields: tuple[str, ...],
    sentinels: frozenset[str],
    *,
    ignore_self_key: bool = False,
) -> list[tuple[str, str, str, str, tuple[str, ...]]]:
    """Return `[(obj_label, field, token, scope, allowance_key), ...]` for a flat or grouped table."""
    return [
        (obj, fld, tok_s, scope, ak)
        for _tn, _gn, _rk, _er, obj, fld, tok_s, scope, ak in _iter_table_row_ref_entries_structured(
            tbl, fields, sentinels, ignore_self_key=ignore_self_key
        )
    ]


def _collect_terrain_tid_refs_structured(
    expected: mmt.ExpectedTerrain,
    *,
    modified_out_of_view_slots: tuple[tuple[str, int], ...] = (),
    include_all_out_of_view: bool = False,
) -> list[tuple[str, str, str, str, str]]:
    """Return `[(scope_group_key, row_id, layer, location_label, tid), ...]` without regex parsing."""
    refs: list[tuple[str, str, str, str, str]] = []
    mod_oov_set = set(modified_out_of_view_slots)
    w, h, stride = expected.width, expected.height, expected.stride

    for layer in mmt._LAYERS:
        layer_disp = mmt._LAYER_LABELS[layer]
        arr = expected.layer_array(layer)
        for idx, tid in enumerate(arr):
            if not tid:
                continue
            if mmt._is_visible_index(idx, w, h, stride):
                x, z = idx % stride, idx // stride
                refs.append(("base", f"cell:{x},{z}", layer, f"基础图 ({x},{z}) {layer_disp}", tid))
            elif include_all_out_of_view or (layer, idx) in mod_oov_set:
                refs.append(("base", f"slot:{idx}", layer, f"基础图 显示区外槽位 #{idx} {layer_disp}", tid))

    for sm_name in sorted(expected.submaps):
        sm = expected.submaps[sm_name]
        for layer in mmt._LAYERS:
            layer_disp = mmt._LAYER_LABELS[layer]
            lmap = sm.layer_map(layer)
            for coord in sorted(lmap, key=lambda c: (c[1], c[0])):
                tid = str(lmap[coord]["tid"])
                if tid:
                    x, z = coord[0], coord[1]
                    refs.append((f"sub:{sm_name}", f"cell:{x},{z}", layer, f"子地图 {sm_name} ({x},{z}) {layer_disp}", tid))
    return refs


def _resolve_system_icon_tex_names_best_effort(
    plan: MergePlan,
    staged_bytes: dict[str, bytes] | None = None,
) -> tuple[frozenset[str] | None, frozenset[str] | None, str | None]:
    """Lookup vanilla & final `Layout/Textures/Icon_System.arc.zst` names; never mask a corrupt override with vanilla."""
    van_sys_names: frozenset[str] | None = None
    van_sys_p = mm_inputs.find_vanilla_file(
        plan.vanilla_root,
        plan.vanilla_gamedata,
        mmi.ICON_SYSTEM_ARC_REL,
    )
    if (van_sys_p is None or not van_sys_p.is_file()) and plan.romfs_root is not None:
        cand = Path(plan.romfs_root) / mmi.ICON_SYSTEM_ARC_REL
        if cand.is_file():
            van_sys_p = cand
    if van_sys_p is not None and van_sys_p.is_file():
        try:
            van_sys_names = frozenset(
                mmi.build_tex_names_from_archive(
                    van_sys_p.read_bytes(), mmi.ICON_SYSTEM_ARC_REL, "原版系统图标"
                )
            )
        except Exception:
            van_sys_names = None

    fin_sys_names = van_sys_names
    fin_sys_error: str | None = None
    if staged_bytes:
        sys_key = _find_rel_by_lower(staged_bytes, mmi.ICON_SYSTEM_ARC_REL.lower())
        if sys_key is not None:
            try:
                fin_sys_names = frozenset(
                    mmi.build_tex_names_from_archive(
                        staged_bytes[sys_key], mmi.ICON_SYSTEM_ARC_REL, "最终系统图标"
                    )
                )
            except Exception as exc:
                fin_sys_names = None
                fin_sys_error = (
                    f"{sys_key} 最终覆盖的系统图标包解析失败（{exc}），无法继续作为技能图标回退集"
                )

    return van_sys_names, fin_sys_names, fin_sys_error


def validate_merged_outputs_standalone(
    plan: MergePlan,
    final_bins: dict[str, tuple[bytes, gb.BinFile]],
    *,
    staged_terrains: dict[str, tuple[mmt.TerrainBuildResult, Path | None]] | None = None,
    staged_icons: dict[str, tuple[mmi.IconBuildResult, Path | None]] | None = None,
    staged_bytes: dict[str, bytes] | None = None,
    msbt_warnings: list[tuple[str, str]] | None = None,
    warning_details_out: list[str] | None = None,
    vanilla_bins: dict[str, gb.BinFile] | None = None,
    choices: dict[str, str] | None = None,
    abandoned_ids: dict[str, set[str]] | None = None,
    unserializable_bins: dict[str, tuple[gb.BinFile, str]] | None = None,
    diagnostics_out: list[mmpf.PreflightIssue] | None = None,
    raise_on_error: bool = True,
) -> list[str]:
    """Validate final merged `.bin` files and cross-file references with zero open editor sessions."""
    errors: list[str] = []
    warnings: list[str] = []
    abandoned = abandoned_ids or {}
    unser_map = unserializable_bins or {}
    ch_map = choices or {}
    c_index = mmpf.PlanConflictIndex(plan)
    diag_seq = [0]

    def _emit_diag(
        *,
        category: str,
        severity: str,
        rel_path: str,
        reason: str,
        table: str = "",
        group: str = "",
        object_key: str = "",
        object_display: str = "",
        field: str = "",
        field_display: str = "",
        raw_ref_value: str = "",
        target_kind: str = "",
        suggestion: str = "",
        candidate_conflict_ids: tuple[str, ...] = (),
        locate_file_path: str = "",
        inherited_source: bool = False,
        inherited_note: str = "",
        export_line: str = "",
    ) -> None:
        if diagnostics_out is None:
            return
        diag_seq[0] += 1
        valid_cids = tuple(cid for cid in candidate_conflict_ids if cid in plan.conflicts)
        diagnostics_out.append(
            mmpf.PreflightIssue(
                issue_id=f"val:{diag_seq[0]}:{category}",
                category=category,
                severity=severity,
                stage=mmpf.STAGE_VALIDATION,
                rel_path=rel_path,
                reason=reason,
                table=table,
                group=group,
                object_key=object_key,
                object_display=object_display or object_key,
                field=field,
                field_display=field_display or _FIELD_ZH_LABELS.get(field, field),
                raw_ref_value=raw_ref_value,
                target_kind=target_kind,
                suggestion=suggestion,
                candidate_conflict_ids=valid_cids,
                locate_file_path=locate_file_path or rel_path,
                inherited_source=inherited_source,
                inherited_note=inherited_note,
                current_choices=c_index.choices_snapshot(valid_cids, ch_map),
                export_line=export_line or reason,
            )
        )

    def _hint_for_cids(cids: tuple[str, ...]) -> str:
        return mmpf.format_conflict_hint(cids, plan, ch_map)

    def _hint(tid: str) -> str:
        return _conflict_hint_for_id(plan, ch_map, tid)

    def _sugg_for_cids(cids: tuple[str, ...], *, inherited: bool = False, target_kind: str = "") -> str:
        if cids:
            if len(cids) > 1:
                return f"存在 {len(cids)} 个可改选冲突候选，请在定位时逐一选择并核对。"
            return "可点击「定位」跳回对应冲突改选其他来源或恢复原版后重检。"
        if inherited:
            return "此引用位于未在本批修改的原版继承文件中，请核对被删除/放弃定义的决策或源 Mod。"
        if target_kind:
            return f"请确认目标 {target_kind} 定义在最终合并结果中存在，或修正源 Mod 中的引用。"
        return "请检查对应源文件或冲突决策后重新预检。"

    # 1. Binary container & scalar range verification
    parsed_map: dict[str, gb.BinFile] = {}
    for rel_path, (blob, bf) in sorted(final_bins.items()):
        try:
            gv.verify_raw_bin_bytes(blob)
            reparsed = gb.read_bin(blob)
        except Exception as exc:
            line = f"{rel_path} 二进制格式校验失败：{exc}"
            errors.append(line)
            _emit_diag(
                category=mmpf.CAT_BIN_FORMAT,
                severity=mmpf.SEV_ERROR,
                rel_path=rel_path,
                reason=line,
                suggestion="请检查源 Mod 对应 BIN 文件是否损坏或包含非法指针。",
                export_line=line,
            )
            continue
        parsed_map[rel_path] = reparsed
        r_viol = mgs._describe_bin_range_violation(reparsed, rel_path)
        if r_viol:
            errors.append(r_viol)
            _emit_diag(
                category=mmpf.CAT_BIN_RANGE,
                severity=mmpf.SEV_ERROR,
                rel_path=rel_path,
                reason=r_viol,
                suggestion="请检查数值字段是否超出二进制存储范围。",
                export_line=r_viol,
            )

    for rel_path, (cand_bf, _werr) in sorted(unser_map.items()):
        if rel_path not in parsed_map:
            parsed_map[rel_path] = cand_bf

    # 2. Growth.bin duplicate category check (case-insensitive logical path match)
    growth_rel_key = _find_rel_by_lower(parsed_map, "gamedata/growth.bin")
    growth_bf = parsed_map.get(growth_rel_key) if growth_rel_key is not None else None
    if growth_bf is not None and growth_rel_key is not None:
        g_dups = ma.validate_growth_list_categories(growth_bf)
        for d in g_dups:
            grp_name = str(d.get("group") or "")
            row_val = str(d.get("row") or "")
            line = (
                f"{growth_rel_key} [成長リスト/{grp_name}] 字段「カテゴリ」存在重复类别：{row_val} (x{d['count']})"
            )
            errors.append(line)
            cids = c_index.find_bin_group_field_conflicts(growth_rel_key, "成長リスト", grp_name, "カテゴリ", cat_val=row_val)
            _emit_diag(
                category=mmpf.CAT_GROWTH_DUPLICATE,
                severity=mmpf.SEV_ERROR,
                rel_path=growth_rel_key,
                table="成長リスト",
                group=grp_name,
                object_key=row_val,
                object_display=f"成長リスト/{grp_name}",
                field="カテゴリ",
                raw_ref_value=row_val,
                reason=line,
                candidate_conflict_ids=cids,
                suggestion=_sugg_for_cids(cids),
                export_line=line,
            )

    # 3. Person.bin + Reliance.bin coordinated post-merge integrity (with all conflicts resolved)
    view = _MergedLayeredView(
        plan.vanilla_root,
        plan.vanilla_gamedata,
        parsed_map,
        preloaded_vanilla_bins=vanilla_bins,
    )

    def _resolve_effective_strict(gd_rel: str, *, context: str) -> gb.BinFile | None:
        rel_low = f"gamedata/{gd_rel}".lower()
        if rel_low in view._final_by_low:
            return view._final_by_low[rel_low]
        try:
            return view.resolve_vanilla_bin_strict(gd_rel)
        except MergeValidationError as exc:
            line = f"{context}失败：{exc}"
            errors.append(line)
            _emit_diag(
                category=mmpf.CAT_COMPANION_DEP,
                severity=mmpf.SEV_ERROR,
                rel_path=f"GameData/{gd_rel}",
                reason=line,
                suggestion="请检查依赖 BIN 文件是否存在或可正常解析。",
                export_line=line,
            )
            return None

    def _resolve_vanilla_strict(gd_rel: str, *, context: str) -> gb.BinFile | None:
        try:
            return view.resolve_vanilla_bin_strict(gd_rel)
        except MergeValidationError as exc:
            line = f"{context}失败：{exc}"
            errors.append(line)
            _emit_diag(
                category=mmpf.CAT_COMPANION_DEP,
                severity=mmpf.SEV_ERROR,
                rel_path=f"GameData/{gd_rel}",
                reason=line,
                suggestion="请检查原版基线依赖 BIN 文件是否完整。",
                export_line=line,
            )
            return None

    def _resolve_table_ids_strict(
        filenames: tuple[str, ...],
        table_name: str,
        *,
        vanilla_only: bool = False,
        context: str = "",
    ) -> set[str] | None:
        ids: set[str] = set()
        found = False
        for fn in filenames:
            bf = (
                _resolve_vanilla_strict(fn, context=context)
                if vanilla_only
                else _resolve_effective_strict(fn, context=context)
            )
            if bf is None:
                continue
            found = True
            tbl = bf.table(table_name)
            if tbl is not None:
                ids.update(r.key for r in tbl.rows if r.key)
        return ids if found else None

    p_parsed_key = _find_rel_by_lower(parsed_map, "gamedata/person.bin")
    r_parsed_key = _find_rel_by_lower(parsed_map, "gamedata/reliance.bin")
    if p_parsed_key is not None or r_parsed_key is not None:
        van_p_bf = _resolve_vanilla_strict("Person.bin", context="校验 Person.bin 原版基线")
        van_r_bf = _resolve_vanilla_strict("Reliance.bin", context="校验 Reliance.bin 原版基线")
        if van_p_bf is not None:
            if p_parsed_key is not None and p_parsed_key in final_bins:
                p_blob = final_bins[p_parsed_key][0]
            else:
                vp_disk = mm_inputs.find_vanilla_file(
                    plan.vanilla_root, plan.vanilla_gamedata, "GameData/Person.bin", van_index=view._van_index
                )
                p_blob = vp_disk.read_bytes() if (vp_disk is not None and vp_disk.is_file()) else gb.write_bin(van_p_bf)
            r_blob = (
                final_bins[r_parsed_key][0]
                if (r_parsed_key is not None and r_parsed_key in final_bins)
                else None
            )
            p_err_rel = p_parsed_key or "GameData/Person.bin"
            r_err_rel = r_parsed_key or "GameData/Reliance.bin"
            pb_list, rb_list = _check_person_reliance_post_integrity(
                van_p_bf,
                p_blob,
                van_r_bf,
                r_blob,
                person_conflict_fields=set(),
            )
            for rkey, reason in pb_list:
                cids = c_index.find_bin_ref_conflicts(p_err_rel, "個人", "", rkey, 0, "", target_kind="PID", raw_ref=rkey)
                if not cids:
                    cids = c_index.find_def_catalog_conflicts("PID", rkey)
                hint_s = _hint_for_cids(cids) if cids else _hint(rkey)
                line = f"{p_err_rel} [{rkey}] {reason}{hint_s}"
                errors.append(line)
                _emit_diag(
                    category=mmpf.CAT_PERSON_RELIANCE,
                    severity=mmpf.SEV_ERROR,
                    rel_path=p_err_rel,
                    table="個人",
                    object_key=rkey,
                    object_display=f"個人/{rkey}",
                    raw_ref_value=rkey,
                    target_kind="PID",
                    reason=reason,
                    candidate_conflict_ids=cids,
                    suggestion=_sugg_for_cids(cids),
                    export_line=line,
                )
            for rkey, reason in rb_list:
                cids = c_index.find_bin_ref_conflicts(r_err_rel, "支援一覧", "", rkey, 0, "", target_kind="REL_RID", raw_ref=rkey)
                if not cids:
                    cids = c_index.find_def_catalog_conflicts("REL_RID", rkey)
                hint_s = _hint_for_cids(cids) if cids else _hint(rkey)
                line = f"{r_err_rel} [{rkey}] {reason}{hint_s}"
                errors.append(line)
                _emit_diag(
                    category=mmpf.CAT_PERSON_RELIANCE,
                    severity=mmpf.SEV_ERROR,
                    rel_path=r_err_rel,
                    table="支援一覧",
                    object_key=rkey,
                    object_display=f"支援一覧/{rkey}",
                    raw_ref_value=rkey,
                    target_kind="REL_RID",
                    reason=reason,
                    candidate_conflict_ids=cids,
                    suggestion=_sugg_for_cids(cids),
                    export_line=line,
                )

    # 4. Layered final vs vanilla ID catalogs (derived from unified ref registry; strict on corrupt present files)
    plan_lower = {k.lower() for k in plan.files}
    parsed_lower_init = {k.lower() for k in parsed_map}
    touched_lower = plan_lower | parsed_lower_init
    dispos_touched = any(mmd.is_dispos_rel_path(k) for k in touched_lower)
    dispos_ref_touched = any(_is_dispos_bin(k) for k in touched_lower)

    if dispos_touched:
        for comp_rel, req_tbls in mm_inputs._DISPOS_COMPANION_SPECS:
            vp_chk, dep_err = mm_inputs._resolve_companion_vanilla_strict(
                plan.vanilla_root, plan.vanilla_gamedata, comp_rel
            )
            if dep_err is not None:
                line = f"核验 Dispos 引用依赖失败：{dep_err}"
                errors.append(line)
                _emit_diag(
                    category=mmpf.CAT_COMPANION_DEP,
                    severity=mmpf.SEV_ERROR,
                    rel_path=comp_rel,
                    reason=line,
                    suggestion="请确认原版基线中的 Dispos 伴随依赖文件完整且路径合法。",
                    export_line=line,
                )
                continue
            comp_name = Path(comp_rel).name
            eff_c_bf = _resolve_effective_strict(comp_name, context=f"校验 Dispos 有效依赖 {comp_rel}")
            if eff_c_bf is not None:
                miss_eff = [tn for tn in req_tbls if eff_c_bf.table(tn) is None]
                if miss_eff:
                    line = f"Dispos 有效依赖 {comp_rel} 缺少必要定义表：{miss_eff}"
                    errors.append(line)
                    _emit_diag(
                        category=mmpf.CAT_COMPANION_DEP,
                        severity=mmpf.SEV_ERROR,
                        rel_path=comp_rel,
                        reason=line,
                        suggestion="请检查合并结果或源 Mod 中对应依赖表的结构。",
                        export_line=line,
                    )
            if vp_chk is not None:
                van_c_bf = _resolve_vanilla_strict(comp_name, context=f"校验 Dispos 原版依赖 {comp_rel}")
                if van_c_bf is not None:
                    miss_van = [tn for tn in req_tbls if van_c_bf.table(tn) is None]
                    if miss_van:
                        line = f"Dispos 原版依赖 {comp_rel} 缺少必要定义表：{miss_van}"
                        errors.append(line)
                        _emit_diag(
                            category=mmpf.CAT_COMPANION_DEP,
                            severity=mmpf.SEV_ERROR,
                            rel_path=comp_rel,
                            reason=line,
                            suggestion="请检查原版基线中对应依赖表的结构。",
                            export_line=line,
                        )

    need_sids = bool(touched_lower & _target_kind_touched_files("SID")) or dispos_ref_touched or bool(abandoned.get("SID"))
    need_iids = bool(touched_lower & _target_kind_touched_files("IID")) or dispos_ref_touched or bool(abandoned.get("IID"))
    need_pids = bool(touched_lower & _target_kind_touched_files("PID")) or dispos_ref_touched or bool(abandoned.get("PID"))
    need_jids = bool(touched_lower & _target_kind_touched_files("JID")) or bool(abandoned.get("JID")) or bool(abandoned.get("SUPPORT"))

    final_sids = _resolve_table_ids_strict(
        _DEF_CATALOG_FILES["SID"], "スキル", context="读取有效特技定义"
    ) if need_sids else view.resolve_table_ids(_DEF_CATALOG_FILES["SID"], "スキル")
    van_sids = _resolve_table_ids_strict(
        _DEF_CATALOG_FILES["SID"], "スキル", vanilla_only=True, context="读取原版特技定义"
    ) if need_sids else view.resolve_table_ids(_DEF_CATALOG_FILES["SID"], "スキル", vanilla_only=True)

    final_iids = _resolve_table_ids_strict(
        _DEF_CATALOG_FILES["IID"], "アイテム", context="读取有效道具定义"
    ) if need_iids else view.resolve_table_ids(_DEF_CATALOG_FILES["IID"], "アイテム")
    van_iids = _resolve_table_ids_strict(
        _DEF_CATALOG_FILES["IID"], "アイテム", vanilla_only=True, context="读取原版道具定义"
    ) if need_iids else view.resolve_table_ids(_DEF_CATALOG_FILES["IID"], "アイテム", vanilla_only=True)

    final_pids = _resolve_table_ids_strict(
        _DEF_CATALOG_FILES["PID"], "個人", context="读取有效角色定义"
    ) if need_pids else view.resolve_table_ids(_DEF_CATALOG_FILES["PID"], "個人")
    van_pids = _resolve_table_ids_strict(
        _DEF_CATALOG_FILES["PID"], "個人", vanilla_only=True, context="读取原版角色定义"
    ) if need_pids else view.resolve_table_ids(_DEF_CATALOG_FILES["PID"], "個人", vanilla_only=True)

    final_jids = _resolve_table_ids_strict(
        _DEF_CATALOG_FILES["JID"], "兵種", context="读取有效兵种定义"
    ) if need_jids else view.resolve_table_ids(_DEF_CATALOG_FILES["JID"], "兵種")
    van_jids = _resolve_table_ids_strict(
        _DEF_CATALOG_FILES["JID"], "兵種", vanilla_only=True, context="读取原版兵种定义"
    ) if need_jids else view.resolve_table_ids(_DEF_CATALOG_FILES["JID"], "兵種", vanilla_only=True)

    final_rids = _resolve_table_ids_strict(
        ("Job.bin",), "乗り物", context="读取有效坐骑定义"
    ) if dispos_touched else view.resolve_table_ids(("Job.bin",), "乗り物")
    van_rids = _resolve_table_ids_strict(
        ("Job.bin",), "乗り物", vanilla_only=True, context="读取原版坐骑定义"
    ) if dispos_touched else view.resolve_table_ids(("Job.bin",), "乗り物", vanilla_only=True)
    final_legion_ids = _resolve_table_ids_strict(
        ("Legion.bin",), "軍団兵", context="读取有效军团兵定义"
    ) if dispos_touched else view.resolve_table_ids(("Legion.bin",), "軍団兵")
    van_legion_ids = _resolve_table_ids_strict(
        ("Legion.bin",), "軍団兵", vanilla_only=True, context="读取原版军团兵定义"
    ) if dispos_touched else view.resolve_table_ids(("Legion.bin",), "軍団兵", vanilla_only=True)
    final_rel_rids = view.resolve_table_ids(("Reliance.bin",), "支援一覧")
    van_rel_rids = view.resolve_table_ids(("Reliance.bin",), "支援一覧", vanilla_only=True)

    deleted_pids = (van_pids - final_pids) if (van_pids is not None and final_pids is not None) else set()
    deleted_iids = (van_iids - final_iids) if (van_iids is not None and final_iids is not None) else set()
    deleted_jids = (van_jids - final_jids) if (van_jids is not None and final_jids is not None) else set()
    deleted_sids = (van_sids - final_sids) if (van_sids is not None and final_sids is not None) else set()
    deleted_rids = (van_rids - final_rids) if (van_rids is not None and final_rids is not None) else set()
    deleted_lids = (van_legion_ids - final_legion_ids) if (van_legion_ids is not None and final_legion_ids is not None) else set()
    deleted_rel_rids = (van_rel_rids - final_rel_rids) if (van_rel_rids is not None and final_rel_rids is not None) else set()

    # 5. Standalone Job.bin validation (triggers on Job/catalog touch OR deleted/abandoned refs)
    job_related_changed = bool(touched_lower & {
        "gamedata/job.bin", "gamedata/skill.bin", "gamedata/skill_p0.bin", "gamedata/skill_p1.bin",
        "gamedata/item.bin", "gamedata/item_p0.bin", "gamedata/item_p1.bin", "gamedata/person.bin",
    }) or bool(
        deleted_sids or deleted_iids or deleted_pids or deleted_jids
        or abandoned.get("SID") or abandoned.get("IID") or abandoned.get("PID") or abandoned.get("JID") or abandoned.get("SUPPORT")
    )
    if job_related_changed:
        final_job_bf = _resolve_effective_strict("Job.bin", context="校验 Job.bin 引用完整性")
        van_job_bf = _resolve_vanilla_strict("Job.bin", context="读取原版 Job.bin")
        if final_job_bf is not None:
            job_inherited = "gamedata/job.bin" not in parsed_lower_init
            j_diags: list[dict[str, Any]] = []
            j_errs, j_warns = _validate_job_bin_standalone(
                final_job_bf,
                van_job_bf,
                final_sids=final_sids,
                van_sids=van_sids,
                final_iids=final_iids,
                van_iids=van_iids,
                final_pids=final_pids,
                van_pids=van_pids,
                diag_records_out=j_diags,
            )
            for jd in j_diags:
                je = str(jd["message"])
                tok = str(jd["token"] or "")
                tkind = str(jd["target_kind"] or "")
                if jd["severity"] == mmpf.SEV_WARNING:
                    _emit_diag(
                        category=str(jd["category"]),
                        severity=mmpf.SEV_WARNING,
                        rel_path=str(jd["rel_path"]),
                        table=str(jd["table"]),
                        group=str(jd["group"]),
                        object_key=str(jd["row_key"]),
                        object_display=str(jd["obj_display"]),
                        field=str(jd["field"]),
                        raw_ref_value=tok,
                        target_kind=tkind,
                        reason=je,
                        inherited_source=job_inherited,
                        inherited_note="原版 Job.bin 已存在的历史缺失引用（不阻断导出）。",
                        suggestion="原版原有缺失引用，仅作提示。",
                        export_line=je,
                    )
                    continue
                cids = c_index.find_bin_ref_conflicts(
                    str(jd["rel_path"]),
                    str(jd["table"]),
                    str(jd["group"]),
                    str(jd["row_key"]),
                    int(jd["excel_row"] or 0),
                    str(jd["field"]),
                    row_id=str(jd.get("row_id") or ""),
                    target_kind=tkind,
                    raw_ref=tok,
                )
                hint_s = _hint_for_cids(cids) if cids else ""
                line = f"{je}{hint_s}"
                errors.append(line)
                _emit_diag(
                    category=str(jd["category"]),
                    severity=mmpf.SEV_ERROR,
                    rel_path=str(jd["rel_path"]),
                    table=str(jd["table"]),
                    group=str(jd["group"]),
                    object_key=str(jd["row_key"]),
                    object_display=str(jd["obj_display"]),
                    field=str(jd["field"]),
                    raw_ref_value=tok,
                    target_kind=tkind,
                    reason=je,
                    candidate_conflict_ids=cids,
                    inherited_source=job_inherited,
                    inherited_note=("引用来自未在本批修改的原版 Job.bin。" if job_inherited else ""),
                    suggestion=_sugg_for_cids(cids, inherited=job_inherited, target_kind=tkind),
                    export_line=line,
                )
            warnings.extend(j_warns)

    # If a BIN failed write_bin due to unresolvable ref (e.g. Job.bin ref field), keep fallback error if none emitted
    for rel_path, (_cand_bf, werr) in sorted(unser_map.items()):
        if not any(rel_path in e for e in errors):
            line = f"{rel_path} 内部指针引用无效，无法序列化：{werr}"
            errors.append(line)
            _emit_diag(
                category=mmpf.CAT_BIN_SERIALIZE,
                severity=mmpf.SEV_ERROR,
                rel_path=rel_path,
                reason=line,
                suggestion="请检查该文件内被删除或无效的内部引用。",
                export_line=line,
            )

    # 6. Unified confirmed cross-file reference validation (Item*, Person, Reliance, Skill*, Legion, Costume, Growth)
    _catalog_by_kind: dict[str, tuple[set[str] | None, set[str] | None, set[str], frozenset[str], str]] = {
        "SID": (final_sids, van_sids, deleted_sids, schema.SKILL_SENTINELS, "特技 SID"),
        "IID": (final_iids, van_iids, deleted_iids, schema.ITEM_SENTINELS, "道具 IID"),
        "PID": (final_pids, van_pids, deleted_pids, _PERSON_SENTINELS, "角色 PID"),
        "JID": (final_jids, van_jids, deleted_jids, schema.JOB_SENTINELS, "兵种 JID"),
        "RID": (final_rids, van_rids, deleted_rids, schema.RIDE_SENTINELS, "坐骑 RID"),
        "REL_RID": (final_rel_rids, van_rel_rids, deleted_rel_rids, schema.RIDE_SENTINELS, "支援矩阵 RID"),
    }

    eff_bin_cache: dict[str, gb.BinFile | None] = {}
    van_bin_cache: dict[str, gb.BinFile | None] = {}

    def _get_eff_cached(fname: str) -> gb.BinFile | None:
        if fname not in eff_bin_cache:
            eff_bin_cache[fname] = _resolve_effective_strict(fname, context=f"校验 {fname} 引用完整性")
        return eff_bin_cache[fname]

    def _get_van_cached(fname: str) -> gb.BinFile | None:
        if fname not in van_bin_cache:
            van_bin_cache[fname] = _resolve_vanilla_strict(fname, context=f"读取原版 {fname}")
        return van_bin_cache[fname]

    def _validate_confirmed_table_refs(
        fname: str,
        table_name: str,
        fields: tuple[str, ...],
        *,
        valid_ids: set[str] | None,
        van_ids: set[str] | None,
        target_kind: str,
        sentinels: frozenset[str],
        target_label: str,
        ignore_self_key: bool = False,
    ) -> None:
        if valid_ids is None:
            return
        eff_bf = _get_eff_cached(fname)
        if eff_bf is None:
            return
        tbl = eff_bf.table(table_name)
        if tbl is None:
            return
        van_bf = _get_van_cached(fname)
        vtbl = van_bf.table(table_name) if van_bf is not None else None
        van_exact: collections.Counter[tuple[str, ...]] = collections.Counter()
        van_scope: collections.Counter[tuple[str, str, str]] = collections.Counter()
        if vtbl is not None:
            for _tn, _gn, _rk, _er, _o, vf, vtok, vscope, vak in _iter_table_row_ref_entries_structured(
                vtbl, fields, sentinels, ignore_self_key=ignore_self_key
            ):
                if van_ids is None or vtok not in van_ids:
                    van_exact[vak] += 1
                    van_scope[(vscope, vf, vtok)] += 1
        van_exact_scopes = {ak[1] for ak in van_exact if ak and ak[0] in ("key", "erow")}
        parsed_match = _find_rel_by_lower(parsed_map, f"gamedata/{fname}".lower())
        err_rel = parsed_match or f"GameData/{fname}"
        is_inherited = parsed_match is None
        for tn, gn, rkey, er_num, obj, fn, tok, scope, ak in _iter_table_row_ref_entries_structured(
            tbl, fields, sentinels, ignore_self_key=ignore_self_key
        ):
            if tok in valid_ids:
                continue
            if van_ids is None or tok not in van_ids:
                if ak[0] in ("key", "erow") and ak[1] in van_exact_scopes:
                    if van_exact[ak] > 0:
                        van_exact[ak] -= 1
                        continue
                elif van_scope[(scope, fn, tok)] > 0:
                    van_scope[(scope, fn, tok)] -= 1
                    continue
            was_in_van = bool(van_ids is not None and tok in van_ids)
            is_anon_or_group_key = (not rkey) or rkey == ">" or rkey == gn
            if is_anon_or_group_key and er_num > 0:
                diag_obj_key = f"shop_er:{er_num}" if tn == "店" else f"er:{er_num}"
                diag_row_id = diag_obj_key
            else:
                diag_obj_key = rkey or (f"er:{er_num}" if er_num > 0 else obj)
                diag_row_id = ""
            cids = c_index.find_bin_ref_conflicts(
                err_rel, tn, gn, rkey, er_num, fn,
                row_id=diag_row_id, target_kind=target_kind, raw_ref=tok,
            )
            hint_s = _hint_for_cids(cids) if cids else ""
            base_msg = f"{err_rel} [{obj}] 字段「{fn}」引用了不存在的{target_label}：{tok}"
            line = f"{base_msg}{hint_s}"
            errors.append(line)
            _emit_diag(
                category=(mmpf.CAT_DELETED_REF if was_in_van else mmpf.CAT_MISSING_REF),
                severity=mmpf.SEV_ERROR,
                rel_path=err_rel,
                table=tn,
                group=gn,
                object_key=diag_obj_key,
                object_display=obj,
                field=fn,
                raw_ref_value=tok,
                target_kind=target_kind,
                reason=base_msg,
                candidate_conflict_ids=cids,
                inherited_source=is_inherited,
                inherited_note=(f"引用来自未在本批修改的原版继承文件 {err_rel}。" if is_inherited else ""),
                suggestion=_sugg_for_cids(cids, inherited=is_inherited, target_kind=target_kind),
                export_line=line,
            )

    for ref_fnames, tbl_name, ref_flds, target_kind, ign_self in _CONFIRMED_REF_SPECS:
        if "Job.bin" in ref_fnames:
            continue
        valid_ids, van_ids, del_set, sentinels, tgt_label = _catalog_by_kind[target_kind]
        if valid_ids is None:
            continue
        abandoned_set = (abandoned.get(target_kind, set()) - valid_ids)
        need_reverse = bool(del_set) or bool(abandoned_set)
        for fn in ref_fnames:
            fn_low = f"gamedata/{fn}".lower()
            if fn_low in touched_lower or need_reverse:
                _validate_confirmed_table_refs(
                    fn,
                    tbl_name,
                    ref_flds,
                    valid_ids=valid_ids,
                    van_ids=van_ids,
                    target_kind=target_kind,
                    sentinels=sentinels,
                    target_label=tgt_label,
                    ignore_self_key=ign_self,
                )

    # 9. Dispos/*.bin (and GameData/Dispos/sub/*.bin generic ref check) newly-introduced missing refs
    def _emit_dispos_ref_err(
        rel_path: str,
        grp_name: str,
        er_num: int,
        obj: str,
        field_name: str,
        tgt_kind: str,
        tgt_label: str,
        tok: str,
        *,
        is_ai: bool,
        is_deleted: bool,
        inherited: bool,
        ai_behavior: str = "",
        ai_slot: int = 0,
    ) -> None:
        is_direct = mmd.is_dispos_rel_path(rel_path)
        if is_direct:
            cids = c_index.find_dispos_conflicts(
                rel_path, grp_name, er_num, field_name, target_kind=tgt_kind, raw_ref=tok
            )
        else:
            cids = c_index.find_bin_ref_conflicts(
                rel_path, "配置", grp_name, "", er_num, field_name, target_kind=tgt_kind, raw_ref=tok
            )
        hint_s = _hint_for_cids(cids) if cids else ""
        verb = "已删除" if is_deleted else "不存在"
        base_msg = f"{rel_path} [{obj}] 字段「{field_name}」引用了{verb}的{tgt_label}：{tok}"
        line = f"{base_msg}{hint_s}"
        errors.append(line)
        extra_note = ""
        if inherited:
            extra_note = f"引用来自未在本批修改的原版继承文件 {rel_path}。"
        if is_ai and ai_behavior:
            ai_note = f"（AI 行为 {ai_behavior} 参数槽 #{ai_slot}）"
            extra_note = f"{extra_note} {ai_note}".strip()
        _emit_diag(
            category=(mmpf.CAT_DISPOS_AI_REF if is_ai else (mmpf.CAT_DELETED_REF if is_deleted else mmpf.CAT_DISPOS_REF)),
            severity=mmpf.SEV_ERROR,
            rel_path=rel_path,
            table="配置",
            group=grp_name,
            object_key=(f"er:{er_num}" if er_num > 0 else obj),
            object_display=obj,
            field=field_name,
            raw_ref_value=tok,
            target_kind=tgt_kind,
            reason=f"{base_msg}{' ' + ai_note if (is_ai and ai_behavior) else ''}",
            candidate_conflict_ids=cids,
            inherited_source=inherited,
            inherited_note=extra_note,
            suggestion=_sugg_for_cids(cids, inherited=inherited, target_kind=tgt_kind),
            export_line=line,
        )

    if (
        final_pids is not None
        or final_iids is not None
        or final_rids is not None
        or final_legion_ids is not None
        or final_sids is not None
    ):
        for rel_path, bf in sorted(parsed_map.items()):
            if not _is_dispos_bin(rel_path):
                continue
            dt = bf.table("配置")
            if dt is None:
                continue
            van_bf = view.resolve_vanilla_bin(rel_path[len("GameData/"):])
            vdt = van_bf.table("配置") if van_bf is not None else None
            van_gmap = {g.name: g for g in vdt.groups} if vdt is not None else {}
            for grp in dt.groups:
                vgrp = van_gmap.get(grp.name)
                vgrp_rows = vgrp.rows if vgrp is not None else []
                v_erows = [int(getattr(vr, "excel_row", 0) or 0) for vr in vgrp_rows]
                g_erows = [int(getattr(gr, "excel_row", 0) or 0) for gr in grp.rows]
                use_erow_identity = (
                    bool(v_erows) and all(e > 0 for e in v_erows) and len(set(v_erows)) == len(v_erows)
                    and bool(g_erows) and all(e > 0 for e in g_erows) and len(set(g_erows)) == len(g_erows)
                )
                vrow_by_erow: dict[int, gb.Row] | None = (
                    {int(vr.excel_row): vr for vr in vgrp_rows} if use_erow_identity else None
                )
                for idx, row in enumerate(grp.rows):
                    vrow = vrow_by_erow.get(int(row.excel_row)) if vrow_by_erow is not None else None
                    er_num = int(getattr(row, "excel_row", 0) or 0)
                    obj = f"配置/{grp.name}[行{er_num}]" if er_num > 0 else f"配置/{grp.name}[#{idx}]"
                    if final_pids is not None:
                        cur_pid = str(row.values.get("個人", "") or "")
                        van_pid = str(vrow.values.get("個人", "") or "") if vrow is not None else ""
                        if cur_pid and cur_pid not in _PERSON_SENTINELS and cur_pid not in final_pids:
                            if not (vrow is not None and cur_pid == van_pid and (van_pids is None or cur_pid not in van_pids)):
                                _emit_dispos_ref_err(rel_path, grp.name, er_num, obj, "個人", "PID", "角色 PID", cur_pid, is_ai=False, is_deleted=False, inherited=False)
                    if final_iids is not None:
                        for ik, _dk in mc.ITEM_SLOTS:
                            cur_it = str(row.values.get(ik, "") or "")
                            van_it = str(vrow.values.get(ik, "") or "") if vrow is not None else ""
                            if cur_it and cur_it not in schema.ITEM_SENTINELS and cur_it not in final_iids:
                                if not (vrow is not None and cur_it == van_it and (van_iids is None or cur_it not in van_iids)):
                                    _emit_dispos_ref_err(rel_path, grp.name, er_num, obj, ik, "IID", "道具 IID", cur_it, is_ai=False, is_deleted=False, inherited=False)
                    if final_rids is not None:
                        cur_rid = str(row.values.get("乗り物", "") or "")
                        van_rid = str(vrow.values.get("乗り物", "") or "") if vrow is not None else ""
                        if cur_rid and cur_rid not in schema.RIDE_SENTINELS and cur_rid not in final_rids:
                            if not (vrow is not None and cur_rid == van_rid and (van_rids is None or cur_rid not in van_rids)):
                                _emit_dispos_ref_err(rel_path, grp.name, er_num, obj, "乗り物", "RID", "坐骑 RID", cur_rid, is_ai=False, is_deleted=False, inherited=False)
                    if final_legion_ids is not None:
                        cur_lid = str(row.values.get("軍団兵", "") or "")
                        van_lid = str(vrow.values.get("軍団兵", "") or "") if vrow is not None else ""
                        if cur_lid and cur_lid not in schema.LEGION_SENTINELS and cur_lid not in final_legion_ids:
                            if not (vrow is not None and cur_lid == van_lid and (van_legion_ids is None or cur_lid not in van_legion_ids)):
                                _emit_dispos_ref_err(rel_path, grp.name, er_num, obj, "軍団兵", "LID", "军团兵 LID", cur_lid, is_ai=False, is_deleted=False, inherited=False)
                    vrow_ai_allow: collections.Counter[tuple[str, str, str, int, str, str]] = collections.Counter()
                    if vrow is not None:
                        for v_actf, v_actn, v_af, v_si, v_tk, v_tok in _iter_dispos_ai_arg_refs_detailed(vrow):
                            v_cat = _catalog_by_kind[v_tk][1]
                            if v_cat is None or v_tok not in v_cat:
                                vrow_ai_allow[(v_actf, v_actn, v_af, v_si, v_tk, v_tok)] += 1
                    for act_f, act_n, arg_f, slot_i, tk, tok in _iter_dispos_ai_arg_refs_detailed(row):
                        valid_ids, van_ids, _del, _sent, tgt_label = _catalog_by_kind[tk]
                        if valid_ids is None or tok in valid_ids:
                            continue
                        if van_ids is None or tok not in van_ids:
                            allow_key = (act_f, act_n, arg_f, slot_i, tk, tok)
                            if vrow_ai_allow[allow_key] > 0:
                                vrow_ai_allow[allow_key] -= 1
                                continue
                        _emit_dispos_ref_err(
                            rel_path, grp.name, er_num, obj, arg_f, tk, tgt_label, tok,
                            is_ai=True, is_deleted=False, inherited=False,
                            ai_behavior=act_n, ai_slot=slot_i,
                        )

        # 9b. When vanilla PIDs / IIDs / RIDs / LIDs / SIDs were deleted, strictly verify ALL unmodified vanilla Dispos/*.bin
        if deleted_pids or deleted_iids or deleted_rids or deleted_lids or deleted_sids:
            parsed_lower = {k.lower() for k in parsed_map}
            seen_d_scan_err: set[str] = set()
            for scan_err in list(plan.vanilla_dispos_scan_errors) + view._van_index.dispos_scan_issues():
                if scan_err not in seen_d_scan_err:
                    seen_d_scan_err.add(scan_err)
                    line = f"核验已删除定义的出击配置反向引用失败：{scan_err}"
                    errors.append(line)
                    _emit_diag(
                        category=mmpf.CAT_COMPANION_DEP,
                        severity=mmpf.SEV_ERROR,
                        rel_path="GameData/Dispos",
                        reason=line,
                        inherited_source=True,
                        export_line=line,
                    )

            live_dispos = dict(view._van_index.iter_matching(_is_dispos_bin))
            all_dispos_rels = sorted(set(live_dispos) | set(plan.vanilla_dispos_rels))
            for rel_path in all_dispos_rels:
                if rel_path.lower() in parsed_lower:
                    continue
                dp = live_dispos.get(rel_path)
                if dp is None:
                    dp = mm_inputs.find_vanilla_file(
                        plan.vanilla_root, plan.vanilla_gamedata, rel_path, van_index=view._van_index
                    )
                if dp is None or not dp.is_file():
                    line = f"{rel_path} 在核验已删除定义的反向引用时缺失或无法访问"
                    errors.append(line)
                    _emit_diag(
                        category=mmpf.CAT_COMPANION_DEP,
                        severity=mmpf.SEV_ERROR,
                        rel_path=rel_path,
                        reason=line,
                        inherited_source=True,
                        export_line=line,
                    )
                    continue
                try:
                    vbf = gb.read_bin(dp)
                except Exception as exc:
                    line = f"{rel_path} 在核验已删除定义的反向引用时读取或解析失败：{exc}"
                    errors.append(line)
                    _emit_diag(
                        category=mmpf.CAT_BIN_FORMAT,
                        severity=mmpf.SEV_ERROR,
                        rel_path=rel_path,
                        reason=line,
                        inherited_source=True,
                        export_line=line,
                    )
                    continue
                vdt = vbf.table("配置")
                if vdt is None:
                    continue
                for grp in vdt.groups:
                    for idx, row in enumerate(grp.rows):
                        er_num = int(getattr(row, "excel_row", 0) or 0)
                        obj = f"配置/{grp.name}[行{er_num}]" if er_num > 0 else f"配置/{grp.name}[#{idx}]"
                        if deleted_pids:
                            pid = str(row.values.get("個人", "") or "")
                            if pid in deleted_pids:
                                _emit_dispos_ref_err(rel_path, grp.name, er_num, obj, "個人", "PID", "角色 PID", pid, is_ai=False, is_deleted=True, inherited=True)
                        if deleted_iids:
                            for ik, _dk in mc.ITEM_SLOTS:
                                it = str(row.values.get(ik, "") or "")
                                if it in deleted_iids:
                                    _emit_dispos_ref_err(rel_path, grp.name, er_num, obj, ik, "IID", "道具 IID", it, is_ai=False, is_deleted=True, inherited=True)
                        if deleted_rids:
                            rid = str(row.values.get("乗り物", "") or "")
                            if rid in deleted_rids:
                                _emit_dispos_ref_err(rel_path, grp.name, er_num, obj, "乗り物", "RID", "坐骑 RID", rid, is_ai=False, is_deleted=True, inherited=True)
                        if deleted_lids:
                            lid = str(row.values.get("軍団兵", "") or "")
                            if lid in deleted_lids:
                                _emit_dispos_ref_err(rel_path, grp.name, er_num, obj, "軍団兵", "LID", "军团兵 LID", lid, is_ai=False, is_deleted=True, inherited=True)
                        for act_f, act_n, arg_f, slot_i, tk, tok in _iter_dispos_ai_arg_refs_detailed(row):
                            if tk == "PID" and tok in deleted_pids:
                                _emit_dispos_ref_err(rel_path, grp.name, er_num, obj, arg_f, "PID", "角色 PID", tok, is_ai=True, is_deleted=True, inherited=True, ai_behavior=act_n, ai_slot=slot_i)
                            elif tk == "IID" and tok in deleted_iids:
                                _emit_dispos_ref_err(rel_path, grp.name, er_num, obj, arg_f, "IID", "道具 IID", tok, is_ai=True, is_deleted=True, inherited=True, ai_behavior=act_n, ai_slot=slot_i)
                            elif tk == "SID" and tok in deleted_sids:
                                _emit_dispos_ref_err(rel_path, grp.name, er_num, obj, arg_f, "SID", "特技 SID", tok, is_ai=True, is_deleted=True, inherited=True, ai_behavior=act_n, ai_slot=slot_i)

    # 10. Terrain TID reference validation against final effective Terrain.bin
    parsed_lower_all = {k.lower() for k in parsed_map}
    tbin_modified = "gamedata/terrain.bin" in parsed_lower_all
    if staged_terrains or tbin_modified:
        final_tids = view.resolve_table_ids(("Terrain.bin",), "地形属性")
        van_tids: set[str] | None = None
        if tbin_modified:
            tbin_plan = next((fp for k, fp in plan.files.items() if k.lower() == "gamedata/terrain.bin"), None)
            try:
                van_tbin_bf = view.resolve_vanilla_bin_strict("Terrain.bin")
            except MergeValidationError as exc:
                line = str(exc)
                errors.append(line)
                _emit_diag(
                    category=mmpf.CAT_COMPANION_DEP,
                    severity=mmpf.SEV_ERROR,
                    rel_path="GameData/Terrain.bin",
                    reason=line,
                    export_line=line,
                )
                van_tbin_bf = None
            else:
                if van_tbin_bf is not None:
                    vtbl = van_tbin_bf.table("地形属性")
                    van_tids = {r.key for r in vtbl.rows if r.key} if vtbl is not None else None
                    if vtbl is None:
                        line = "原版 Terrain.bin 缺少「地形属性」定义表，无法确认地形定义是否被删除"
                        errors.append(line)
                        _emit_diag(
                            category=mmpf.CAT_COMPANION_DEP,
                            severity=mmpf.SEV_ERROR,
                            rel_path="GameData/Terrain.bin",
                            table="地形属性",
                            reason=line,
                            export_line=line,
                        )
                elif tbin_plan is not None and tbin_plan.in_vanilla:
                    line = "原版 Terrain.bin 已缺失或无法访问，无法确认地形定义是否被删除"
                    errors.append(line)
                    _emit_diag(
                        category=mmpf.CAT_COMPANION_DEP,
                        severity=mmpf.SEV_ERROR,
                        rel_path="GameData/Terrain.bin",
                        table="地形属性",
                        reason=line,
                        export_line=line,
                    )
            if final_tids is None and (tbin_plan is not None and tbin_plan.in_vanilla):
                line = "合并后的 Terrain.bin 缺少「地形属性」定义表，无法完成地形引用完整性校验"
                errors.append(line)
                _emit_diag(
                    category=mmpf.CAT_COMPANION_DEP,
                    severity=mmpf.SEV_ERROR,
                    rel_path="GameData/Terrain.bin",
                    table="地形属性",
                    reason=line,
                    export_line=line,
                )
        else:
            van_tids = view.resolve_table_ids(("Terrain.bin",), "地形属性", vanilla_only=True)
        deleted_tids = (van_tids - final_tids) if (van_tids is not None and final_tids is not None) else set()

        def _record_deleted_tid_refs(
            rel_path: str,
            refs_struct: list[tuple[str, str, str, str, str]],
            *,
            inherited: bool,
        ) -> None:
            per_tid_first: dict[str, tuple[str, str, str, str]] = {}
            per_tid_cnt: dict[str, int] = {}
            per_tid_cids: dict[str, list[str]] = {}
            for scope_gk, row_id, layer, loc_str, tid in refs_struct:
                if tid in deleted_tids:
                    per_tid_first.setdefault(tid, (scope_gk, row_id, layer, loc_str))
                    per_tid_cnt[tid] = per_tid_cnt.get(tid, 0) + 1
                    cell_cids = c_index.find_terrain_conflicts(rel_path, scope_gk, row_id, layer, tid=tid)
                    if cell_cids:
                        bucket = per_tid_cids.setdefault(tid, [])
                        for cid in cell_cids:
                            if cid not in bucket:
                                bucket.append(cid)
            for tid in sorted(per_tid_first):
                cnt = per_tid_cnt[tid]
                scope_gk, row_id, layer, first_loc = per_tid_first[tid]
                if cnt == 1:
                    line = (
                        f"{rel_path} [{first_loc}] 引用了已在 Terrain.bin「地形属性」表中删除的地形 ID：{tid}"
                    )
                else:
                    line = (
                        f"{rel_path} [{first_loc}] 等共 {cnt} 处引用了已在 Terrain.bin「地形属性」表中删除的地形 ID：{tid}"
                    )
                errors.append(line)
                cids = tuple(per_tid_cids.get(tid, ()))
                _emit_diag(
                    category=mmpf.CAT_TERRAIN_DELETED_TID,
                    severity=mmpf.SEV_ERROR,
                    rel_path=rel_path,
                    table="地形",
                    group=scope_gk,
                    object_key=row_id,
                    object_display=first_loc,
                    field=layer,
                    field_display=mmt._LAYER_LABELS.get(layer, layer),
                    raw_ref_value=tid,
                    target_kind="TID",
                    reason=line,
                    candidate_conflict_ids=cids,
                    inherited_source=inherited,
                    inherited_note=(f"引用来自未在本批修改的原版地形文件 {rel_path}。" if inherited else ""),
                    suggestion=_sugg_for_cids(cids, inherited=inherited, target_kind="TID"),
                    export_line=line,
                )

        unk_export_entries: list[tuple[str, str, str]] = []
        unk_struct_locs: dict[tuple[str, str], list[tuple[str, str, str, str]]] = {}
        staged_terr_map = staged_terrains or {}
        for rel_path, (build_res, _vp) in sorted(staged_terr_map.items()):
            refs_s_cached: list[tuple[str, str, str, str, str]] | None = None
            if deleted_tids:
                refs_s_cached = _collect_terrain_tid_refs_structured(
                    build_res.expected_doc,
                    modified_out_of_view_slots=build_res.modified_out_of_view_slots,
                    include_all_out_of_view=build_res.is_new_file,
                )
                _record_deleted_tid_refs(rel_path, refs_s_cached, inherited=False)
            if final_tids is not None and build_res.introduced_tids:
                intro_set = {
                    (loc_s, tid) for loc_s, tid in build_res.introduced_tids
                    if tid and tid not in final_tids and tid not in deleted_tids
                }
                if intro_set:
                    if refs_s_cached is None:
                        refs_s_cached = _collect_terrain_tid_refs_structured(
                            build_res.expected_doc,
                            modified_out_of_view_slots=build_res.modified_out_of_view_slots,
                            include_all_out_of_view=build_res.is_new_file,
                        )
                    struct_by_loc_tid: dict[tuple[str, str], tuple[str, str, str, str]] = {}
                    for sgk, rid, lyr, ls, t_val in refs_s_cached:
                        struct_by_loc_tid.setdefault((ls, t_val), (sgk, rid, lyr, ls))
                    for loc_str, tid in build_res.introduced_tids:
                        if not tid or tid in final_tids or tid in deleted_tids:
                            continue
                        unk_export_entries.append((rel_path, loc_str, tid))
                        hit_s = struct_by_loc_tid.get((loc_str, tid))
                        if hit_s is not None:
                            unk_struct_locs.setdefault((rel_path, tid), []).append(hit_s)

        if unk_export_entries:
            agg_w, det_w, _by_f = _aggregate_unknown_tid_warnings(unk_export_entries, verb="使用了")
            warnings.extend(agg_w)
            if warning_details_out is not None:
                warning_details_out.extend(det_w)
            unk_keys_sorted = sorted({(rp, tid) for rp, _ls, tid in unk_export_entries})
            for (rel_w, tid_w), aw in zip(unk_keys_sorted, agg_w):
                locs_w = unk_struct_locs.get((rel_w, tid_w), ())
                w_cids_list: list[str] = []
                for sgk, rid, lyr, _ls in locs_w:
                    for cid in c_index.find_terrain_conflicts(rel_w, sgk, rid, lyr, tid=tid_w):
                        if cid not in w_cids_list:
                            w_cids_list.append(cid)
                first_sgk, first_rid, first_lyr, first_loc = locs_w[0] if locs_w else ("", "", "", "")
                _emit_diag(
                    category=mmpf.CAT_TERRAIN_UNKNOWN_TID,
                    severity=mmpf.SEV_WARNING,
                    rel_path=rel_w,
                    table="地形",
                    group=first_sgk,
                    object_key=first_rid,
                    object_display=first_loc,
                    field=first_lyr,
                    field_display=mmt._LAYER_LABELS.get(first_lyr, first_lyr) if first_lyr else "",
                    raw_ref_value=tid_w,
                    target_kind="TID",
                    reason=aw,
                    candidate_conflict_ids=tuple(w_cids_list),
                    suggestion="如为自定义地形请确认已在 Terrain.bin 收录；若非预期可检查对应 Mod 地形修改。",
                    export_line=aw,
                )

        # 10b. When vanilla TIDs were deleted from Terrain.bin, strictly verify all unchanged & inherited vanilla terrains
        if deleted_tids:
            staged_lower = {k.lower() for k in staged_terr_map}
            del_preview = ", ".join(sorted(deleted_tids)[:3])

            seen_scan_err: set[str] = set()
            for scan_err in list(plan.vanilla_terrain_scan_errors) + view._van_index.terrain_scan_issues():
                if scan_err not in seen_scan_err:
                    seen_scan_err.add(scan_err)
                    line = f"核验已删除地形定义（{del_preview}）的反向引用失败：{scan_err}"
                    errors.append(line)
                    _emit_diag(
                        category=mmpf.CAT_COMPANION_DEP,
                        severity=mmpf.SEV_ERROR,
                        rel_path="GameData/Terrains",
                        reason=line,
                        inherited_source=True,
                        export_line=line,
                    )

            live_vanilla_terrains = dict(view._van_index.iter_matching(mmt.is_terrain_rel_path))
            all_check_rels = sorted(set(live_vanilla_terrains) | set(plan.vanilla_terrain_rels))
            for rel_path in all_check_rels:
                if rel_path.lower() in staged_lower:
                    continue
                tp = live_vanilla_terrains.get(rel_path)
                if tp is None:
                    tp = mm_inputs.find_vanilla_file(
                        plan.vanilla_root, plan.vanilla_gamedata, rel_path, van_index=view._van_index
                    )
                if tp is None or not tp.is_file():
                    line = f"{rel_path} 在核验已删除地形定义（{del_preview}）的反向引用时缺失或无法访问"
                    errors.append(line)
                    _emit_diag(
                        category=mmpf.CAT_COMPANION_DEP,
                        severity=mmpf.SEV_ERROR,
                        rel_path=rel_path,
                        reason=line,
                        inherited_source=True,
                        export_line=line,
                    )
                    continue
                try:
                    raw_bytes = tp.read_bytes()
                except OSError as exc:
                    line = f"{rel_path} 在核验已删除地形定义（{del_preview}）的反向引用时读取失败：{exc}"
                    errors.append(line)
                    _emit_diag(
                        category=mmpf.CAT_COMPANION_DEP,
                        severity=mmpf.SEV_ERROR,
                        rel_path=rel_path,
                        reason=line,
                        inherited_source=True,
                        export_line=line,
                    )
                    continue
                try:
                    vdoc = mmt.parse_terrain_strict(raw_bytes, rel_path=rel_path, side_label="原版地形")
                except mmt.TerrainBlockError as exc:
                    line = f"{rel_path} 在核验已删除地形定义（{del_preview}）的反向引用时解析失败：{exc.reason}"
                    errors.append(line)
                    _emit_diag(
                        category=mmpf.CAT_COMPANION_DEP,
                        severity=mmpf.SEV_ERROR,
                        rel_path=rel_path,
                        reason=line,
                        inherited_source=True,
                        export_line=line,
                    )
                    continue
                except Exception as exc:
                    line = f"{rel_path} 在核验已删除地形定义（{del_preview}）的反向引用时校验失败：{exc}"
                    errors.append(line)
                    _emit_diag(
                        category=mmpf.CAT_COMPANION_DEP,
                        severity=mmpf.SEV_ERROR,
                        rel_path=rel_path,
                        reason=line,
                        inherited_source=True,
                        export_line=line,
                    )
                    continue
                vrefs_s = _collect_terrain_tid_refs_structured(mmt._parsed_to_expected(vdoc))
                _record_deleted_tid_refs(rel_path, vrefs_s, inherited=True)

    # 11. Icon pack post-choice validation: Job `_Clr` layer integrity & final effective BIN reference integrity
    icon_targets: set[str] = set()
    if staged_icons:
        icon_targets.update(staged_icons.keys())
    if plan.icon_baseline_records:
        icon_targets.update(plan.icon_baseline_records.keys())

    if plan.icon_job_pairs and any(mmi.icon_pack_kind(r) == "job" for r in icon_targets):
        j_issues = mmi.evaluate_job_layer_integrity(plan.icon_job_pairs, ch_map)
        job_arc_rel = next((r for r in sorted(icon_targets) if mmi.icon_pack_kind(r) == "job"), mmi.ICON_JOB_ARC_REL)
        for ji in j_issues:
            valid_cids = tuple(cid for cid in ji.conflict_ids if cid in plan.conflicts)
            if ji.severity == "blocker":
                errors.append(ji.message)
                _emit_diag(
                    category=mmpf.CAT_ICON_JOB_LAYER,
                    severity=mmpf.SEV_ERROR,
                    rel_path=job_arc_rel,
                    table="图标",
                    group="Icon_Job",
                    object_key=ji.clr_name or ji.base_name,
                    object_display=f"{ji.base_name} / {ji.clr_name}",
                    field="texture",
                    raw_ref_value=ji.clr_name or ji.base_name,
                    reason=ji.message,
                    candidate_conflict_ids=valid_cids,
                    suggestion=_sugg_for_cids(valid_cids),
                    export_line=ji.message,
                )
            else:
                warnings.append(ji.message)
                if warning_details_out is not None:
                    warning_details_out.append(ji.message)
                _emit_diag(
                    category=mmpf.CAT_ICON_WARNING,
                    severity=mmpf.SEV_WARNING,
                    rel_path=job_arc_rel,
                    table="图标",
                    group="Icon_Job",
                    object_key=ji.clr_name or ji.base_name,
                    object_display=f"{ji.base_name} / {ji.clr_name}",
                    field="texture",
                    raw_ref_value=ji.clr_name or ji.base_name,
                    reason=ji.message,
                    candidate_conflict_ids=valid_cids,
                    suggestion="请在图标对比预览中确认合成效果。",
                    export_line=ji.message,
                )

    for irel in sorted(icon_targets):
        pkind = mmi.icon_pack_kind(irel)
        if not pkind:
            continue
        van_tex_names: frozenset[str] | None = None
        fin_tex_names: frozenset[str] | None = None
        if staged_icons and irel in staged_icons:
            i_res, vp = staged_icons[irel]
            fin_tex_names = frozenset(i_res.expected_arc.textures.keys())
            if vp is not None:
                try:
                    van_arc = mmi.parse_icon_arc_strict(
                        vp.read_bytes(), rel_path=irel, side_label="原版图标校验"
                    )
                    van_tex_names = frozenset(van_arc.bntx.texture_by_name.keys())
                except Exception as exc:
                    line = f"{irel} 原版基线图标包读取失败，无法完成引用核验：{exc}"
                    errors.append(line)
                    _emit_diag(
                        category=mmpf.CAT_COMPANION_DEP,
                        severity=mmpf.SEV_ERROR,
                        rel_path=irel,
                        table="图标",
                        reason=line,
                        export_line=line,
                    )
                    continue
        else:
            rec = plan.icon_baseline_records.get(irel)
            if rec is None:
                continue
            if rec.tier == "error":
                line = rec.error or f"{irel} 图标基线来源异常"
                errors.append(line)
                _emit_diag(
                    category=mmpf.CAT_COMPANION_DEP,
                    severity=mmpf.SEV_ERROR,
                    rel_path=irel,
                    table="图标",
                    reason=line,
                    export_line=line,
                )
                continue
            if not rec.exists or rec.resolved_path is None:
                continue
            try:
                van_arc = mmi.parse_icon_arc_strict(
                    rec.resolved_path.read_bytes(), rel_path=irel, side_label="原版图标校验"
                )
                van_tex_names = frozenset(van_arc.bntx.texture_by_name.keys())
                fin_tex_names = van_tex_names
            except Exception as exc:
                line = f"{irel} 原版基线图标包读取失败，无法完成引用核验：{exc}"
                errors.append(line)
                _emit_diag(
                    category=mmpf.CAT_COMPANION_DEP,
                    severity=mmpf.SEV_ERROR,
                    rel_path=irel,
                    table="图标",
                    reason=line,
                    export_line=line,
                )
                continue

        if fin_tex_names is None:
            continue

        def _icon_conflict_hint_exact(key_lbl: str, _irel: str = irel) -> str:
            if not key_lbl:
                return ""
            exact_cids = c_index.find_icon_texture_conflicts(_irel, (key_lbl,))
            return mmpf.format_icon_conflict_hint_exact(exact_cids, plan, ch_map)

        bin_pairs: list[tuple[str, str, bool, gb.BinFile | None, gb.BinFile | None]] = []
        for comp_rel, tbl_name, is_dlc in mmi.icon_companion_bins_for_rel(irel):
            gd_name = Path(comp_rel).name
            _vp_chk, dep_err = mm_inputs._resolve_icon_companion_vanilla_strict(
                plan.vanilla_root, plan.vanilla_gamedata, comp_rel
            )
            if dep_err is not None:
                errors.append(dep_err)
                _emit_diag(
                    category=mmpf.CAT_COMPANION_DEP,
                    severity=mmpf.SEV_ERROR,
                    rel_path=comp_rel,
                    reason=dep_err,
                    export_line=dep_err,
                )
                continue
            van_bf = _resolve_vanilla_strict(gd_name, context=f"核验 {irel} 依赖表 {comp_rel}")
            fin_key = _find_rel_by_lower(parsed_map, comp_rel.lower())
            fin_bf = parsed_map.get(fin_key) if fin_key is not None else van_bf
            if van_bf is not None or fin_bf is not None:
                bin_pairs.append((comp_rel, tbl_name, is_dlc, van_bf, fin_bf))

        if bin_pairs:
            van_fb_map: dict[str, frozenset[str]] | None = None
            fin_fb_map: dict[str, frozenset[str]] | None = None
            fin_sys_err: str | None = None
            if pkind == "skill":
                van_sys_names, fin_sys_names, fin_sys_err = _resolve_system_icon_tex_names_best_effort(
                    plan, staged_bytes
                )
                if van_sys_names:
                    van_fb_map = {mmi.ICON_SYSTEM_ARC_REL: van_sys_names}
                if fin_sys_names:
                    fin_fb_map = {mmi.ICON_SYSTEM_ARC_REL: fin_sys_names}

            i_errs, i_warns, i_wdets = mmi.validate_icon_bin_references(
                pkind,
                irel,
                van_tex_names,
                fin_tex_names,
                bin_pairs,
                conflict_hint_fn=_icon_conflict_hint_exact,
                van_fallback_arc_textures=van_fb_map,
                final_fallback_arc_textures=fin_fb_map,
            )
            if fin_sys_err and i_errs:
                errors.append(fin_sys_err)
                if diagnostics_out is not None:
                    _emit_diag(
                        category=mmpf.CAT_ICON_EXPLICIT_REF,
                        severity=mmpf.SEV_ERROR,
                        rel_path=mmi.ICON_SYSTEM_ARC_REL,
                        table="图标",
                        reason=fin_sys_err,
                        suggestion="请检查最终覆盖的 Layout/Textures/Icon_System.arc.zst 是否损坏，或改选有效版本。",
                        export_line=fin_sys_err,
                    )
            errors.extend(i_errs)
            warnings.extend(i_warns)
            if warning_details_out is not None:
                warning_details_out.extend(i_wdets)
            if diagnostics_out is not None:
                for iw in i_warns:
                    _emit_diag(
                        category=mmpf.CAT_ICON_WARNING,
                        severity=mmpf.SEV_WARNING,
                        rel_path=irel,
                        table="图标",
                        reason=iw,
                        export_line=iw,
                    )
                if i_errs:
                    # Collect exact structured diagnostics directly via mod_merge_icon resolver APIs (no regex)
                    emitted_icon_struct = 0
                    van_res_s = (
                        mmi._IsolatedIconArcResolver(
                            irel, van_tex_names, fallback_arc_textures=van_fb_map
                        )
                        if van_tex_names is not None
                        else None
                    )
                    fin_res_s = mmi._IsolatedIconArcResolver(
                        irel, fin_tex_names, fallback_arc_textures=fin_fb_map
                    )
                    exp_field_name = "表示アイコン" if pkind == "skill" else "アイコン名"

                    def _resolve_one_icon(
                        res_s: mmi._IsolatedIconArcResolver,
                        rid_s: str,
                        vals_s: dict[str, Any],
                    ) -> tuple[str | None, str, str]:
                        if pkind == "item":
                            return res_s.resolve_item_icon_detail(
                                rid_s,
                                icon_name=str(vals_s.get("アイコン名") or ""),
                                kind=int(vals_s.get("種類", 15)),
                                use=int(vals_s.get("用途", 0)),
                                category=int(vals_s.get("カテゴリ", 0)),
                                rarity=int(vals_s.get("レア度", 0)),
                            )
                        if pkind == "skill":
                            return res_s.resolve_skill_icon_detail(
                                rid_s,
                                disp_icon=str(vals_s.get("表示アイコン") or ""),
                                state_icon=str(vals_s.get("状態アイコン") or ""),
                            )
                        return res_s.resolve_job_icon_detail(
                            rid_s,
                            icon_name=str(vals_s.get("アイコン名") or ""),
                            sex=int(vals_s.get("性別", 0)),
                            arc_rel=mmi.ICON_JOB_ARC_REL,
                        )
                    for src_bin, tbl_name, is_dlc, v_bf, f_bf in bin_pairs:
                        if v_bf is None and f_bf is None:
                            continue
                        if v_bf is not None:
                            vt_c = v_bf.table(tbl_name)
                            if vt_c is None:
                                dlc_tag = "[DLC]" if is_dlc else ""
                                msg_s = f"{src_bin}{dlc_tag} 原版依赖表已存在但缺少目标表「{tbl_name}」，无法完整校验图标引用"
                                emitted_icon_struct += 1
                                _emit_diag(
                                    category=mmpf.CAT_COMPANION_DEP,
                                    severity=mmpf.SEV_ERROR,
                                    rel_path=src_bin,
                                    table=tbl_name,
                                    reason=msg_s,
                                    export_line=msg_s,
                                )
                                continue
                            v_sch_errs = mmi.validate_icon_table_schema(pkind, vt_c, src_bin, is_dlc=is_dlc, stage_label="原版")
                            if v_sch_errs:
                                for se in v_sch_errs:
                                    emitted_icon_struct += 1
                                    _emit_diag(
                                        category=mmpf.CAT_COMPANION_DEP,
                                        severity=mmpf.SEV_ERROR,
                                        rel_path=src_bin,
                                        table=tbl_name,
                                        reason=se,
                                        export_line=se,
                                    )
                                continue
                        if f_bf is None:
                            dlc_tag = "[DLC]" if is_dlc else ""
                            msg_s = f"{src_bin}{dlc_tag} 原版依赖表存在但无法取得最终有效表，无法完整校验图标引用"
                            emitted_icon_struct += 1
                            _emit_diag(
                                category=mmpf.CAT_COMPANION_DEP,
                                severity=mmpf.SEV_ERROR,
                                rel_path=src_bin,
                                table=tbl_name,
                                reason=msg_s,
                                export_line=msg_s,
                            )
                            continue
                        ft_c = f_bf.table(tbl_name)
                        if ft_c is None:
                            dlc_tag = "[DLC]" if is_dlc else ""
                            msg_s = f"{src_bin}{dlc_tag} 最终依赖表已存在但缺少目标表「{tbl_name}」，无法完整校验图标引用"
                            emitted_icon_struct += 1
                            _emit_diag(
                                category=mmpf.CAT_COMPANION_DEP,
                                severity=mmpf.SEV_ERROR,
                                rel_path=src_bin,
                                table=tbl_name,
                                reason=msg_s,
                                export_line=msg_s,
                            )
                            continue
                        f_sch_errs = mmi.validate_icon_table_schema(pkind, ft_c, src_bin, is_dlc=is_dlc, stage_label="最终")
                        if f_sch_errs:
                            for se in f_sch_errs:
                                emitted_icon_struct += 1
                                _emit_diag(
                                    category=mmpf.CAT_COMPANION_DEP,
                                    severity=mmpf.SEV_ERROR,
                                    rel_path=src_bin,
                                    table=tbl_name,
                                    reason=se,
                                    export_line=se,
                                )
                            continue
                        v_rows_map = {str(vr.key): vr.values for vr in v_bf.table(tbl_name).rows if vr.key} if v_bf is not None else {}
                        is_inh = _find_rel_by_lower(parsed_map, src_bin.lower()) is None
                        for row in ft_c.rows:
                            rid = str(row.key or "")
                            if not rid:
                                continue
                            f_tex, f_mode, f_miss = _resolve_one_icon(fin_res_s, rid, row.values)
                            f_exp_tok = mmi._row_explicit_token(pkind, row.values)
                            vvals = v_rows_map.get(rid)
                            if vvals is not None:
                                v_exp_tok = mmi._row_explicit_token(pkind, vvals)
                                v_tex, v_mode, _vm = (
                                    _resolve_one_icon(van_res_s, rid, vvals)
                                    if van_res_s is not None
                                    else (None, "", "")
                                )
                            else:
                                v_tex, v_mode, v_exp_tok = None, "", ""
                            if f_mode in ("missing_explicit", "explicit_fallback"):
                                is_new_broken = (
                                    vvals is None
                                    or v_mode == "explicit"
                                    or f_exp_tok != v_exp_tok
                                )
                                if is_new_broken:
                                    exact_names = tuple(dict.fromkeys(x for x in (v_tex, f_miss, f_exp_tok) if x))
                                    cids = c_index.find_icon_ref_conflicts(
                                        src_bin, tbl_name, rid, int(getattr(row, "excel_row", 0) or 0), exp_field_name, irel, exact_names
                                    )
                                    key_lbl = v_tex or f_miss or f_exp_tok
                                    hint_i = _icon_conflict_hint_exact(key_lbl)
                                    dlc_tag = "[DLC]" if is_dlc else ""
                                    if vvals is None:
                                        rtag = "新增行"
                                    elif v_mode == "explicit":
                                        rtag = f"原版显式命中 {v_tex} 已失效"
                                    else:
                                        rtag = f"显式字段变更 ({v_exp_tok or '空'} → {f_exp_tok})"
                                    fb_note = f"（虽自动回退至 {f_tex}，仍不可掩盖显式引用缺失）" if f_mode == "explicit_fallback" else ""
                                    msg_i = (
                                        f"{src_bin}{dlc_tag} [{tbl_name}/{rid}] 悬空显式图标引用：{f_miss or f_exp_tok}"
                                        f"（{rtag}）{fb_note}{f'；{hint_i}' if hint_i else ''}"
                                    )
                                    emitted_icon_struct += 1
                                    _emit_diag(
                                        category=mmpf.CAT_ICON_EXPLICIT_REF,
                                        severity=mmpf.SEV_ERROR,
                                        rel_path=src_bin,
                                        table=tbl_name,
                                        object_key=rid,
                                        object_display=f"{tbl_name}/{rid}",
                                        field=exp_field_name,
                                        raw_ref_value=f_miss or f_exp_tok,
                                        target_kind="ICON",
                                        reason=msg_i,
                                        candidate_conflict_ids=cids,
                                        inherited_source=is_inh,
                                        inherited_note=(f"图标引用来自未在本批修改的原版表 {src_bin}。" if is_inh else ""),
                                        suggestion=_sugg_for_cids(cids, inherited=is_inh, target_kind="ICON"),
                                        export_line=msg_i,
                                    )
                    if emitted_icon_struct == 0:
                        for ie in i_errs:
                            _emit_diag(
                                category=mmpf.CAT_ICON_EXPLICIT_REF,
                                severity=mmpf.SEV_ERROR,
                                rel_path=irel,
                                table="图标",
                                reason=ie,
                                export_line=ie,
                            )

    if msbt_warnings:
        mw_msgs = [wmsg for _rp, wmsg in msbt_warnings]
        preview = "；".join(mw_msgs[:5])
        suffix = f"…等共 {len(mw_msgs)} 项" if len(mw_msgs) > 5 else ""
        warnings.append(
            f"新增 MSBT 辅助区段校验已降级告警并原样透传（{len(mw_msgs)} 项，不阻断导出）：{preview}{suffix}"
        )
        if warning_details_out is not None:
            warning_details_out.extend(mw_msgs)
        if diagnostics_out is not None:
            for rel_p, wmsg in msbt_warnings:
                _emit_diag(
                    category=mmpf.CAT_MSBT_WARNING,
                    severity=mmpf.SEV_WARNING,
                    rel_path=rel_p,
                    table="MSBT",
                    reason=wmsg,
                    suggestion="该新增 MSBT 文件已原样透传；如游戏内出现异常请检查其 ATR1/辅助区段。",
                    export_line=wmsg,
                )

    if errors and raise_on_error:
        raise MergeValidationError(mmpf.format_validation_error_summary(errors, limit=12))

    return warnings
