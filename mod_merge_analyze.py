"""mod_merge_analyze.py - Layer 3 read-only Phase 1 merge analysis engine.

Depends only on stdlib, leaf/core modules, Layer 0 (`mod_merge_models`, `mod_merge_fingerprint`),
Layer 1 (`mod_merge_inputs`), and Layer 2 (`mod_merge_validate`). No dependency on `mod_merge_export`
or `mod_merge_plan`.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import gamedata_bin as gb
import gamedata_verify as gv
import merge_adapters as ma
import mod_merge_bin_structure as mmbs
import mod_merge_dispos as mmd
import mod_merge_face as mmf
import mod_merge_fingerprint as mm_fp
import mod_merge_icon as mmi
import mod_merge_inputs as mm_inputs
import mod_merge_msbt as mmm
import mod_merge_terrain as mmt
import mod_merge_validate as mm_validate
import mod_session_base as msb
from mod_merge_models import (
    FaceBaselineRecord,
    FileDigest,
    FilePlan,
    MergeInputError,
    MergeItem,
    MergePlan,
    RESOURCE_FIELD_DISPLAY,
    RESOURCE_FIELD_NAME,
    RESOURCE_TABLE_NAME,
    _STATUS_LABELS,
    _aggregate_unknown_tid_warnings,
    _bins_structurally_equal,
    _build_companion_dep_map,
    _find_rel_by_lower,
    _is_dispos_bin,
    _is_gamedata_bin,
    _is_special_data_bin,
    _make_person_remap_item,
    make_conflict_id,
    make_resource_conflict_id,
)

def _make_blocker_item(
    rel_path: str,
    reason: str,
    *,
    table: str = "",
    group: str = "",
    row_key: str = "",
    row_display: str = "",
    field_name: str = "",
    field_display: str = "",
    base_val: Any = None,
    a_val: Any = None,
    b_val: Any = None,
    seq: int = 0,
) -> MergeItem:
    bid = json.dumps(
        ["blocker", rel_path, table, group, row_key, field_name, seq],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return MergeItem(
        item_id=bid,
        kind="blocker",
        rel_path=rel_path,
        table=table,
        group=group,
        row_id="",
        row_key=row_key,
        row_display=row_display or row_key,
        field=field_name,
        field_display=field_display or field_name,
        base_val=base_val,
        a_val=a_val,
        b_val=b_val,
        auto_result=None,
        status="blocker",
        status_label=_STATUS_LABELS["blocker"],
        reason=reason,
        conflict_id=None,
    )


def _event_to_merge_item(
    rel_path: str,
    ev: dict[str, Any],
    resolver: mm_inputs.MergeNameResolver,
    seq: int,
) -> MergeItem:
    table = str(ev.get("table", ""))
    group = str(ev.get("group", ""))
    row_key = str(ev.get("row", ""))
    row_id = str(ev.get("row_id", ""))
    fname = str(ev.get("field", ""))
    status = str(ev.get("status", "auto_a"))
    iid = json.dumps(
        ["auto", rel_path, table, group, row_id or row_key, fname, seq],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return MergeItem(
        item_id=iid,
        kind="auto",
        rel_path=rel_path,
        table=table,
        group=group,
        row_id=row_id,
        row_key=row_key,
        row_display=resolver.format_object(row_key) if row_key else "",
        field=fname,
        field_display=str(ev.get("field_display") or (resolver.format_field(fname) if fname else "")),
        base_val=ev.get("base"),
        a_val=ev.get("incoming"),
        b_val=ev.get("ours"),
        auto_result=ev.get("result"),
        status=status,
        status_label=_STATUS_LABELS.get(status, status),
        reason=str(ev.get("reason", "")),
        conflict_id=None,
        base_absent=bool(ev.get("base_absent", False)),
    )


def _conflict_dict_to_merge_item(
    rel_path: str,
    c: dict[str, Any],
    resolver: mm_inputs.MergeNameResolver,
    seen_cids: set[str],
    seq: int,
) -> MergeItem:
    table = str(c.get("table", ""))
    group = str(c.get("group", ""))
    row_key = str(c.get("row", ""))
    row_id = str(c.get("row_id", ""))
    fname = str(c.get("field", ""))
    reason = str(c.get("reason", "结构冲突"))

    # Explicit Phase 3D structural conflict branch (typed, never matched by reason string or fake field)
    if c.get("conflict_kind") == "bin_struct":
        obj_kind = str(c.get("object_kind") or "row")
        raw_key = row_key or group
        cid = str(c.get("conflict_id") or mmbs.make_struct_conflict_id(rel_path, table, group, obj_kind, raw_key))
        row_disp = resolver.format_object(raw_key) if obj_kind == "row" else (group or raw_key)
        field_disp = str(
            c.get("field_display")
            or (mmbs.BIN_FIELD_GROUP_DISPLAY if obj_kind == "group" else mmbs.BIN_FIELD_ROW_DISPLAY)
        )
        smeta = c.get("struct_meta")
        if not bool(c.get("resolvable")) or not raw_key or not isinstance(smeta, dict):
            return _make_blocker_item(
                rel_path,
                reason,
                table=table,
                group=group,
                row_key=raw_key,
                row_display=row_disp,
                field_name="",
                field_display=field_disp,
                base_val=c.get("base"),
                a_val=c.get("incoming"),
                b_val=c.get("ours"),
                seq=seq,
            )
        if cid in seen_cids:
            return _make_blocker_item(
                rel_path,
                f"检测到无法唯一定位的重复结构冲突标识：{table}/{group or raw_key}",
                table=table,
                group=group,
                row_key=raw_key,
                row_display=row_disp,
                field_name="",
                field_display=field_disp,
                base_val=c.get("base"),
                a_val=c.get("incoming"),
                b_val=c.get("ours"),
                seq=seq,
            )
        seen_cids.add(cid)
        type_lbl = str(smeta.get("conflict_type_label") or "结构冲突")
        sfp = mm_fp.compute_bin_struct_semantic_fp(
            rel_path, table, group, raw_key, smeta
        )
        return MergeItem(
            item_id=cid,
            kind="conflict",
            rel_path=rel_path,
            table=table,
            group=group,
            row_id=row_id or (f"struct_group:{raw_key}" if obj_kind == "group" else f"struct_row:{raw_key}"),
            row_key=raw_key,
            row_display=row_disp,
            field="",
            field_display=field_disp,
            base_val=c.get("base"),
            a_val=c.get("incoming"),
            b_val=c.get("ours"),
            auto_result=None,
            status="conflict",
            status_label=f"待解决：{type_lbl}",
            reason=reason,
            conflict_id=cid,
            base_absent=bool(c.get("base_absent", False)),
            struct_meta=smeta,
            semantic_fp=sfp,
        )

    # Explicit Phase 3G Dispos unit / composite / whole-row conflict branch
    if c.get("conflict_kind") == "dispos":
        dmeta = c.get("dispos_meta")
        cid = str(c.get("conflict_id") or "")
        if not bool(c.get("resolvable")) or not cid or not isinstance(dmeta, dict):
            return _make_blocker_item(
                rel_path,
                reason,
                table=table,
                group=group,
                row_key=row_key,
                row_display=row_key or group,
                field_name=fname,
                field_display=str(c.get("field_display") or fname),
                base_val=c.get("base"),
                a_val=c.get("incoming"),
                b_val=c.get("ours"),
                seq=seq,
            )
        if cid in seen_cids:
            return _make_blocker_item(
                rel_path,
                f"检测到无法唯一定位的重复 Dispos 冲突标识：{group}/行{dmeta.get('excel_row')}",
                table=table,
                group=group,
                row_key=row_key,
                row_display=row_key or group,
                field_name=fname,
                field_display=str(c.get("field_display") or fname),
                base_val=c.get("base"),
                a_val=c.get("incoming"),
                b_val=c.get("ours"),
                seq=seq,
            )
        seen_cids.add(cid)
        row_disp = mmd.format_dispos_row_display_from_meta(
            dmeta, person_name_fn=resolver.resolve_id_zh
        )
        field_disp = str(c.get("field_display") or dmeta.get("unit_label") or fname)
        type_lbl = str(dmeta.get("conflict_type_label") or "配置冲突")
        sfp = mm_fp.compute_dispos_semantic_fp(rel_path, group, dmeta)
        return MergeItem(
            item_id=cid,
            kind="conflict",
            rel_path=rel_path,
            table=table,
            group=group,
            row_id=row_id or f"er:{int(dmeta.get('excel_row') or 0)}",
            row_key=row_key or row_disp,
            row_display=row_disp,
            field=fname,
            field_display=field_disp,
            base_val=c.get("base"),
            a_val=c.get("incoming"),
            b_val=c.get("ours"),
            auto_result=None,
            status="conflict",
            status_label=f"待解决：{type_lbl}",
            reason=reason,
            conflict_id=cid,
            base_absent=bool(c.get("base_absent", False)),
            dispos_meta=dmeta,
            semantic_fp=sfp,
        )

    resolvable = bool(c.get("resolvable")) and bool(fname) and bool(row_id)

    row_disp = resolver.format_object(row_key) if row_key else (group or table)
    field_disp = resolver.format_field(fname) if fname else ""

    if resolvable:
        cid = make_conflict_id(rel_path, table, group, row_id, fname)
        if cid in seen_cids:
            # Ambiguous duplicate conflict identity -> block rather than overwrite
            return _make_blocker_item(
                rel_path,
                f"检测到无法唯一定位的重复冲突标识：{table}/{group}/{row_key}.{fname}",
                table=table,
                group=group,
                row_key=row_key,
                row_display=row_disp,
                field_name=fname,
                field_display=field_disp,
                base_val=c.get("base"),
                a_val=c.get("incoming"),
                b_val=c.get("ours"),
                seq=seq,
            )
        seen_cids.add(cid)
        sfp = mm_fp.compute_bin_field_semantic_fp(
            rel_path,
            table,
            group,
            row_id,
            fname,
            field_type=str(c.get("field_type") or ""),
            base_val=c.get("base"),
            a_val=c.get("incoming"),
            b_val=c.get("ours"),
            identity_anchor=c.get("identity_anchor"),
            row_key=row_key,
        )
        return MergeItem(
            item_id=cid,
            kind="conflict",
            rel_path=rel_path,
            table=table,
            group=group,
            row_id=row_id,
            row_key=row_key,
            row_display=row_disp,
            field=fname,
            field_display=field_disp,
            base_val=c.get("base"),
            a_val=c.get("incoming"),
            b_val=c.get("ours"),
            auto_result=None,
            status="conflict",
            status_label=_STATUS_LABELS["conflict"],
            reason="A 与 B 将同一字段修改为不同值，请选择采用 A、采用 B 或恢复原版",
            conflict_id=cid,
            semantic_fp=sfp,
        )

    return _make_blocker_item(
        rel_path,
        _translate_conflict_reason(reason),
        table=table,
        group=group,
        row_key=row_key,
        row_display=row_disp,
        field_name=fname,
        field_display=field_disp,
        base_val=c.get("base"),
        a_val=c.get("incoming"),
        b_val=c.get("ours"),
        seq=seq,
    )


def _translate_conflict_reason(reason: str) -> str:
    """Make internal merge_adapters conflict reasons clear in Chinese while preserving details."""
    mapping = {
        "both mods added same key with different contents": "A 与 B 新增了相同键但内容不同，首版不提供结构修复",
        "deleted in incoming, modified in ours": "A 删除了该记录而 B 修改了该记录（删除与修改冲突）",
        "modified in incoming, deleted in ours": "A 修改了该记录而 B 删除了该记录（删除与修改冲突）",
        "both mods added same group with different contents": "A 与 B 新增了同名分组但内容不同",
        "ambiguous row identity for field conflict": "行身份不明确，无法唯一定位冲突字段",
        "ambiguous row identity: anonymous rows modified or removed on both sides": "行身份不明确：匿名行在 A 与 B 中均有改动或删除，无法唯一对齐",
    }
    if reason in mapping:
        return mapping[reason]
    if reason.startswith("ambiguous duplicate row identity"):
        return f"行身份不明确（重复键行在 A 与 B 中均有改动）：{reason}"
    if reason.startswith("fixed-stage row count mismatch"):
        return f"固定阶段表行数不兼容：{reason}"
    if reason.startswith("duplicate カテゴリ in 成長リスト"):
        return f"成长表存在重复类别：{reason}"
    if reason.startswith("ambiguous") or reason.startswith("reused excel_row"):
        return f"商店行身份不明确：{reason}"
    if reason.startswith("table ") and "missing from" in reason:
        return f"表结构不兼容：{reason}"
    if reason.startswith("unsupported newly added sub-table "):
        return f"表结构不兼容（不支持新增子表）：{reason}"
    if reason == "both mods added same table with different contents":
        return "A 与 B 新增了同名数据表但内容不同"
    return reason






def _analyze_person_and_reliance(
    van_base: Path,
    van_gd: Path,
    mod_a_root: Path,
    mod_b_root: Path,
    a_files: dict[str, FileDigest],
    b_files: dict[str, FileDigest],
    vanilla_files: dict[str, FileDigest],
    resolver: mm_inputs.MergeNameResolver,
    seen_cids: set[str],
    seq_box: list[int],
    *,
    p_rel: str = "GameData/Person.bin",
    r_rel: str = "GameData/Reliance.bin",
    van_index: mm_inputs._VanillaPathIndex | None = None,
) -> tuple[dict[str, FilePlan], list[str], dict[str, dict[str, int]], dict[str, Any] | None]:
    """Analyze coordinated `GameData/Person.bin` + `GameData/Reliance.bin` merge."""
    in_a_p = p_rel in a_files
    in_b_p = p_rel in b_files
    in_a_r = r_rel in a_files
    in_b_r = r_rel in b_files

    vp_path = mm_inputs.find_vanilla_file(van_base, van_gd, p_rel, van_index=van_index)
    vr_path = mm_inputs.find_vanilla_file(van_base, van_gd, r_rel, van_index=van_index)
    if vp_path is not None:
        vanilla_files.setdefault(p_rel, mm_inputs._digest_file(vp_path, p_rel))
    if vr_path is not None:
        vanilla_files.setdefault(r_rel, mm_inputs._digest_file(vr_path, r_rel))

    file_plans: dict[str, FilePlan] = {}
    unchanged: list[str] = []
    slot_remaps: dict[str, dict[str, int]] = {}
    person_serial_ctx: dict[str, Any] | None = None

    def _next_seq() -> int:
        seq_box[0] += 1
        return seq_box[0]

    # Missing vanilla Person.bin or Reliance.bin when needed
    if (in_a_p or in_b_p or in_a_r or in_b_r) and vp_path is None:
        if in_a_p or in_b_p:
            file_plans[p_rel] = FilePlan(
                rel_path=p_rel,
                category="person_reliance",
                in_vanilla=False,
                in_a=in_a_p,
                in_b=in_b_p,
                strategy="blocked",
                blocker_count=1,
                items=[_make_blocker_item(p_rel, "原版基线缺少 GameData/Person.bin，无法执行角色合并", seq=_next_seq())],
            )
        if in_a_r or in_b_r:
            file_plans[r_rel] = FilePlan(
                rel_path=r_rel,
                category="person_reliance",
                in_vanilla=vr_path is not None,
                in_a=in_a_r,
                in_b=in_b_r,
                strategy="blocked",
                blocker_count=1,
                items=[_make_blocker_item(r_rel, "因缺少原版 Person.bin，无法验证角色与支援矩阵联动关系", seq=_next_seq())],
            )
        return file_plans, unchanged, slot_remaps, person_serial_ctx

    if (in_a_r or in_b_r) and vr_path is None:
        fp = FilePlan(
            rel_path=r_rel,
            category="person_reliance",
            in_vanilla=False,
            in_a=in_a_r,
            in_b=in_b_r,
            strategy="blocked",
            blocker_count=1,
            items=[_make_blocker_item(r_rel, "原版基线缺少 GameData/Reliance.bin，无法执行支援矩阵合并", seq=_next_seq())],
        )
        file_plans[r_rel] = fp
        if in_a_p or in_b_p:
            file_plans[p_rel] = FilePlan(
                rel_path=p_rel,
                category="person_reliance",
                in_vanilla=vp_path is not None,
                in_a=in_a_p,
                in_b=in_b_p,
                strategy="blocked",
                blocker_count=1,
                items=[_make_blocker_item(p_rel, "因缺少原版 Reliance.bin，无法验证角色与支援矩阵联动关系", seq=_next_seq())],
            )
        return file_plans, unchanged, slot_remaps, person_serial_ctx

    # Read and pre-verify raw bin bytes
    assert vp_path is not None
    van_p_bytes = vp_path.read_bytes()
    a_p_bytes = mm_inputs._mod_disk_path(mod_a_root, a_files, p_rel).read_bytes() if in_a_p else van_p_bytes
    b_p_bytes = mm_inputs._mod_disk_path(mod_b_root, b_files, p_rel).read_bytes() if in_b_p else van_p_bytes

    involve_reliance = in_a_r or in_b_r
    van_r_bytes = vr_path.read_bytes() if vr_path is not None else None
    a_r_bytes = mm_inputs._mod_disk_path(mod_a_root, a_files, r_rel).read_bytes() if in_a_r else van_r_bytes
    b_r_bytes = mm_inputs._mod_disk_path(mod_b_root, b_files, r_rel).read_bytes() if in_b_r else van_r_bytes

    parse_blockers: dict[str, list[MergeItem]] = {p_rel: [], r_rel: []}
    for rel, side, raw in (
        (p_rel, "原版", van_p_bytes),
        (p_rel, "Mod A", a_p_bytes if in_a_p else None),
        (p_rel, "Mod B", b_p_bytes if in_b_p else None),
        (r_rel, "原版", van_r_bytes if involve_reliance else None),
        (r_rel, "Mod A", a_r_bytes if in_a_r else None),
        (r_rel, "Mod B", b_r_bytes if in_b_r else None),
    ):
        if raw is None:
            continue
        try:
            gv.verify_raw_bin_bytes(raw)
            gb.read_bin(raw)
        except Exception as exc:
            parse_blockers[rel].append(
                _make_blocker_item(rel, f"{side} 的 {rel} 解析或二进制校验失败：{exc}", seq=_next_seq())
            )

    if parse_blockers[p_rel] or parse_blockers[r_rel]:
        if in_a_p or in_b_p:
            items_p = parse_blockers[p_rel] or [
                _make_blocker_item(p_rel, "关联文件 Reliance.bin 无法解析，已阻断角色联动合并", seq=_next_seq())
            ]
            file_plans[p_rel] = FilePlan(
                rel_path=p_rel,
                category="person_reliance",
                in_vanilla=True,
                in_a=in_a_p,
                in_b=in_b_p,
                strategy="blocked",
                blocker_count=len(items_p),
                items=items_p,
            )
        if involve_reliance:
            items_r = parse_blockers[r_rel] or [
                _make_blocker_item(r_rel, "关联文件 Person.bin 无法解析，已阻断支援矩阵联动合并", seq=_next_seq())
            ]
            file_plans[r_rel] = FilePlan(
                rel_path=r_rel,
                category="person_reliance",
                in_vanilla=vr_path is not None,
                in_a=in_a_r,
                in_b=in_b_r,
                strategy="blocked",
                blocker_count=len(items_r),
                items=items_r,
            )
        return file_plans, unchanged, slot_remaps, person_serial_ctx

    van_p_bf = gb.read_bin(van_p_bytes)
    a_p_bf = gb.read_bin(a_p_bytes)
    b_p_bf = gb.read_bin(b_p_bytes)
    van_r_bf = gb.read_bin(van_r_bytes) if van_r_bytes is not None else None
    a_r_bf = gb.read_bin(a_r_bytes) if (involve_reliance and a_r_bytes is not None) else None
    b_r_bf = gb.read_bin(b_r_bytes) if (involve_reliance and b_r_bytes is not None) else None

    p_changed_a = in_a_p and not _bins_structurally_equal(van_p_bf, a_p_bf)
    p_changed_b = in_b_p and not _bins_structurally_equal(van_p_bf, b_p_bf)
    r_changed_a = in_a_r and van_r_bf is not None and a_r_bf is not None and not _bins_structurally_equal(van_r_bf, a_r_bf)
    r_changed_b = in_b_r and van_r_bf is not None and b_r_bf is not None and not _bins_structurally_equal(van_r_bf, b_r_bf)

    if not (p_changed_a or p_changed_b or r_changed_a or r_changed_b):
        if in_a_p or in_b_p:
            unchanged.append(p_rel)
        if involve_reliance:
            unchanged.append(r_rel)
        return file_plans, unchanged, slot_remaps, person_serial_ctx

    p_events: list[dict[str, Any]] = []
    r_events: list[dict[str, Any]] = []
    try:
        merged_p_bytes, merged_r_bytes, info = ma.merge_person_and_reliance(
            van_p_bytes,
            a_p_bytes,
            b_p_bytes,
            van_r_bytes if involve_reliance else None,
            a_r_bytes if involve_reliance else None,
            b_r_bytes if involve_reliance else None,
            person_events=p_events,
            reliance_events=r_events,
            strict_identity=True,
            enable_structural_conflicts=True,
            format_field_fn=resolver.format_field,
            a_person_present=in_a_p,
            b_person_present=in_b_p,
            person_rel_path=p_rel,
            reliance_rel_path=r_rel,
        )
    except Exception as exc:
        if p_changed_a or p_changed_b:
            file_plans[p_rel] = FilePlan(
                rel_path=p_rel,
                category="person_reliance",
                in_vanilla=True,
                in_a=in_a_p,
                in_b=in_b_p,
                strategy="blocked",
                blocker_count=1,
                items=[_make_blocker_item(p_rel, f"角色与支援联合合并失败：{exc}", seq=_next_seq())],
            )
        if r_changed_a or r_changed_b:
            file_plans[r_rel] = FilePlan(
                rel_path=r_rel,
                category="person_reliance",
                in_vanilla=vr_path is not None,
                in_a=in_a_r,
                in_b=in_b_r,
                strategy="blocked",
                blocker_count=1,
                items=[_make_blocker_item(r_rel, f"角色与支援联合合并失败：{exc}", seq=_next_seq())],
            )
        return file_plans, unchanged, slot_remaps, person_serial_ctx

    slot_remaps = dict(info.get("slot_remaps") or {})
    p_items: list[MergeItem] = []
    r_items: list[MergeItem] = []

    for pid, remap in sorted(slot_remaps.items()):
        p_items.append(
            _make_person_remap_item(
                p_rel,
                pid,
                remap,
                row_display=resolver.format_object(pid),
                field_display=resolver.format_field("通し番号"),
            )
        )

    for ev in p_events:
        p_items.append(_event_to_merge_item(p_rel, ev, resolver, _next_seq()))
    for c in info.get("person", {}).get("conflicts", []):
        p_items.append(_conflict_dict_to_merge_item(p_rel, c, resolver, seen_cids, _next_seq()))

    for ev in r_events:
        r_items.append(_event_to_merge_item(r_rel, ev, resolver, _next_seq()))
    for c in info.get("reliance", {}).get("conflicts", []):
        r_items.append(_conflict_dict_to_merge_item(r_rel, c, resolver, seen_cids, _next_seq()))

    person_conflict_fields = {
        (it.row_key, it.field)
        for it in p_items
        if it.kind == "conflict" and it.row_key and it.field
    }
    has_struct_blocker = any(it.kind == "blocker" for it in p_items + r_items)
    if not has_struct_blocker:
        pb_list, rb_list = mm_validate._check_person_reliance_post_integrity(
            van_p_bf,
            merged_p_bytes,
            van_r_bf,
            merged_r_bytes,
            person_conflict_fields=person_conflict_fields,
        )
        for rkey, reason in pb_list:
            p_items.append(
                _make_blocker_item(
                    p_rel,
                    reason,
                    table="個人",
                    row_key=rkey,
                    row_display=resolver.format_object(rkey),
                    seq=_next_seq(),
                )
            )
        for rkey, reason in rb_list:
            r_items.append(
                _make_blocker_item(
                    r_rel,
                    reason,
                    table="支援一覧",
                    row_key=rkey,
                    row_display=resolver.format_object(rkey),
                    seq=_next_seq(),
                )
            )

    if p_changed_a or p_changed_b or p_items:
        p_auto = sum(1 for it in p_items if it.kind == "auto")
        p_conf = sum(1 for it in p_items if it.kind == "conflict")
        p_blk = sum(1 for it in p_items if it.kind == "blocker")
        if p_blk:
            p_strat = "blocked"
        elif p_changed_a and not p_changed_b:
            p_strat = "copy_a"
        elif p_changed_b and not p_changed_a:
            p_strat = "copy_b"
        else:
            p_strat = "merge_person_reliance"
        notes: list[str] = []
        if slot_remaps:
            notes.append(f"自动重排 {len(slot_remaps)} 个新增角色通行编号")
        file_plans[p_rel] = FilePlan(
            rel_path=p_rel,
            category="person_reliance",
            in_vanilla=True,
            in_a=in_a_p,
            in_b=in_b_p,
            strategy=p_strat,
            auto_count=p_auto,
            conflict_count=p_conf,
            blocker_count=p_blk,
            items=p_items,
            notes=notes,
        )
    elif in_a_p or in_b_p:
        unchanged.append(p_rel)

    if r_changed_a or r_changed_b or r_items:
        r_auto = sum(1 for it in r_items if it.kind == "auto")
        r_conf = sum(1 for it in r_items if it.kind == "conflict")
        r_blk = sum(1 for it in r_items if it.kind == "blocker")
        if r_blk:
            r_strat = "blocked"
        elif r_changed_a and not r_changed_b:
            r_strat = "copy_a"
        elif r_changed_b and not r_changed_a:
            r_strat = "copy_b"
        else:
            r_strat = "merge_person_reliance"
        r_notes: list[str] = []
        dim = info.get("reliance", {}).get("matrix_dim")
        if dim is not None:
            r_notes.append(f"支援矩阵维度：{dim} x {dim}")
        file_plans[r_rel] = FilePlan(
            rel_path=r_rel,
            category="person_reliance",
            in_vanilla=vr_path is not None,
            in_a=in_a_r,
            in_b=in_b_r,
            strategy=r_strat,
            auto_count=r_auto,
            conflict_count=r_conf,
            blocker_count=r_blk,
            items=r_items,
            notes=r_notes,
        )
    elif involve_reliance:
        unchanged.append(r_rel)

    if not has_struct_blocker and merged_p_bytes and p_rel in file_plans and file_plans[p_rel].blocker_count == 0:
        van_pt = van_p_bf.table("個人")
        a_pt = a_p_bf.table("個人")
        b_pt = b_p_bf.table("個人")
        mp_bf = gb.read_bin(merged_p_bytes)
        mp_tbl = mp_bf.table("個人")
        if van_pt is not None and a_pt is not None and b_pt is not None and mp_tbl is not None:
            base_pmap = {r.key: r for r in van_pt.rows if r.key}
            a_pmap = {r.key: r for r in a_pt.rows if r.key}
            b_pmap = {r.key: r for r in b_pt.rows if r.key}
            mp_map = {r.key: r for r in mp_tbl.rows if r.key}
            struct_cids = {
                it.row_key: it.conflict_id
                for it in p_items
                if it.kind == "conflict" and it.table == "個人" and it.struct_meta is not None and it.conflict_id
            }
            serial_fcids = {
                it.row_key: it.conflict_id
                for it in p_items
                if it.kind == "conflict" and it.table == "個人" and it.struct_meta is None and it.field == "通し番号" and it.conflict_id
            }
            base_fixed_serials: set[int] = set()
            existing_conflict_rows: list[dict[str, Any]] = []
            for pid, br in base_pmap.items():
                scid = struct_cids.get(pid)
                fcid = serial_fcids.get(pid)
                if scid or fcid:
                    existing_conflict_rows.append({
                        "pid": pid,
                        "struct_cid": scid,
                        "field_cid": fcid,
                        "base_serial": int(br.values.get("通し番号", 0) or 0),
                        "a_serial": int(a_pmap[pid].values.get("通し番号", 0) or 0) if pid in a_pmap else None,
                        "b_serial": int(b_pmap[pid].values.get("通し番号", 0) or 0) if pid in b_pmap else None,
                    })
                elif pid in mp_map:
                    ser = int(mp_map[pid].values.get("通し番号", 0) or 0)
                    if ser > 0:
                        base_fixed_serials.add(ser)
            new_entries_ctx: list[dict[str, Any]] = []
            for pid in sorted((set(a_pmap) | set(b_pmap)) - set(base_pmap)):
                scid = struct_cids.get(pid)
                if scid:
                    new_entries_ctx.append({
                        "pid": pid,
                        "cid": scid,
                        "a_serial": int(a_pmap[pid].values.get("通し番号", 0) or 0) if pid in a_pmap else 0,
                        "b_serial": int(b_pmap[pid].values.get("通し番号", 0) or 0) if pid in b_pmap else 0,
                    })
                elif pid in a_pmap and pid in b_pmap:
                    new_entries_ctx.append({
                        "pid": pid,
                        "cid": None,
                        "serial": int(a_pmap[pid].values.get("通し番号", 0) or 0),
                        "origin": "BOTH",
                    })
                elif pid in a_pmap:
                    new_entries_ctx.append({
                        "pid": pid,
                        "cid": None,
                        "serial": int(a_pmap[pid].values.get("通し番号", 0) or 0),
                        "origin": "A",
                    })
                elif pid in b_pmap:
                    new_entries_ctx.append({
                        "pid": pid,
                        "cid": None,
                        "serial": int(b_pmap[pid].values.get("通し番号", 0) or 0),
                        "origin": "B",
                    })
            person_serial_ctx = {
                "p_rel": p_rel,
                "base_fixed_serials": sorted(base_fixed_serials),
                "existing_conflict_rows": existing_conflict_rows,
                "new_entries": new_entries_ctx,
                "pid_displays": {
                    pid: resolver.format_object(pid)
                    for pid in (set(a_pmap) | set(b_pmap)) - set(base_pmap)
                },
                "field_display": resolver.format_field("通し番号"),
            }

    return file_plans, unchanged, slot_remaps, person_serial_ctx


def _analyze_regular_bin(
    rel_posix: str,
    van_path: Path | None,
    a_path: Path | None,
    b_path: Path | None,
    vanilla_files: dict[str, FileDigest],
    resolver: mm_inputs.MergeNameResolver,
    seen_cids: set[str],
    seq_box: list[int],
) -> tuple[FilePlan | None, bool]:
    """Analyze a single regular `GameData/**/*.bin` file.

    Returns `(file_plan_or_none, is_unchanged)`.
    """
    def _next_seq() -> int:
        seq_box[0] += 1
        return seq_box[0]

    in_a = a_path is not None
    in_b = b_path is not None

    if van_path is not None:
        vanilla_files.setdefault(rel_posix, mm_inputs._digest_file(van_path, rel_posix))

    # Special file Data.bin
    if _is_special_data_bin(rel_posix):
        van_bytes = van_path.read_bytes() if van_path is not None else None
        a_bytes = a_path.read_bytes() if a_path is not None else None
        b_bytes = b_path.read_bytes() if b_path is not None else None
        if van_bytes is not None and (a_bytes is None or a_bytes == van_bytes) and (b_bytes is None or b_bytes == van_bytes):
            return None, True
        blk = _make_blocker_item(
            rel_posix,
            f"特殊文件 {rel_posix} 无法由现有数据表解析器安全解析或合并，已阻断导出",
            base_val="原版存在" if van_bytes is not None else "（无）",
            a_val=f"{len(a_bytes)} B" if a_bytes is not None else "沿用原版",
            b_val=f"{len(b_bytes)} B" if b_bytes is not None else "沿用原版",
            seq=_next_seq(),
        )
        return (
            FilePlan(
                rel_path=rel_posix,
                category="special",
                in_vanilla=van_bytes is not None,
                in_a=in_a,
                in_b=in_b,
                strategy="blocked",
                blocker_count=1,
                items=[blk],
            ),
            False,
        )

    # New .bin file without vanilla baseline
    if van_path is None:
        a_bytes = a_path.read_bytes() if a_path is not None else None
        b_bytes = b_path.read_bytes() if b_path is not None else None
        if a_bytes is not None and b_bytes is not None and a_bytes != b_bytes:
            blk = _make_blocker_item(
                rel_posix,
                f"无原版基线可对比的新增数据表文件 {rel_posix} 在 A 与 B 中内容不同，无法安全合并",
                base_val="（无原版）",
                a_val=f"{len(a_bytes)} B",
                b_val=f"{len(b_bytes)} B",
                seq=_next_seq(),
            )
            return (
                FilePlan(
                    rel_path=rel_posix,
                    category="special",
                    in_vanilla=False,
                    in_a=True,
                    in_b=True,
                    strategy="blocked",
                    blocker_count=1,
                    items=[blk],
                ),
                False,
            )
        chosen_bytes = a_bytes if a_bytes is not None else b_bytes
        assert chosen_bytes is not None
        try:
            gv.verify_raw_bin_bytes(chosen_bytes)
            new_bf = gb.read_bin(chosen_bytes)
        except Exception as exc:
            blk = _make_blocker_item(
                rel_posix,
                f"无原版基线的新增数据表文件 {rel_posix} 无法安全解析或校验：{exc}",
                base_val="（无原版）",
                a_val=f"{len(a_bytes)} B" if a_bytes is not None else "（无）",
                b_val=f"{len(b_bytes)} B" if b_bytes is not None else "（无）",
                seq=_next_seq(),
            )
            return (
                FilePlan(
                    rel_path=rel_posix,
                    category="special",
                    in_vanilla=False,
                    in_a=in_a,
                    in_b=in_b,
                    strategy="blocked",
                    blocker_count=1,
                    items=[blk],
                ),
                False,
            )
        if mmd.is_dispos_rel_path(rel_posix):
            disp_tbl, disp_blks = mmd.validate_dispos_bin_structure(new_bf, "新增文件", rel_posix)
            blk_items: list[MergeItem] = []
            for db in disp_blks:
                blk_items.append(_make_blocker_item(
                    rel_posix,
                    str(db.get("reason") or "新增 Dispos 文件结构无效"),
                    table=mmd.DISPOS_TABLE_NAME,
                    group=str(db.get("group") or ""),
                    row_key=str(db.get("row") or ""),
                    seq=_next_seq(),
                ))
            if disp_tbl is not None and not disp_blks and not mmd.dispos_indices_valid(new_bf):
                blk_items.append(_make_blocker_item(
                    rel_posix,
                    f"新增 Dispos 文件 {rel_posix} 存在非法或重复的分组/行容器索引 idx，已阻断",
                    table=mmd.DISPOS_TABLE_NAME,
                    seq=_next_seq(),
                ))
            if blk_items:
                return (
                    FilePlan(
                        rel_path=rel_posix,
                        category="special",
                        in_vanilla=False,
                        in_a=in_a,
                        in_b=in_b,
                        strategy="blocked",
                        blocker_count=len(blk_items),
                        items=blk_items,
                    ),
                    False,
                )
        if a_bytes is not None and b_bytes is not None:
            st, strat = "auto_same", "copy_same"
        elif a_bytes is not None:
            st, strat = "auto_a", "copy_a"
        else:
            st, strat = "auto_b", "copy_b"
        item = MergeItem(
            item_id=json.dumps(["newbin", rel_posix, _next_seq()], ensure_ascii=False, separators=(",", ":")),
            kind="auto",
            rel_path=rel_posix,
            table="",
            group="",
            row_id="file:new_bin",
            row_key=Path(rel_posix).name,
            row_display=Path(rel_posix).name,
            field="",
            field_display="新增数据表文件",
            base_val="（无原版）",
            a_val=f"新增 ({len(a_bytes)} B)" if a_bytes is not None else "（无）",
            b_val=f"新增 ({len(b_bytes)} B)" if b_bytes is not None else "（无）",
            auto_result=f"保留 ({len(chosen_bytes)} B)",
            status=st,
            status_label=_STATUS_LABELS[st],
        )
        return (
            FilePlan(
                rel_path=rel_posix,
                category="bin",
                in_vanilla=False,
                in_a=in_a,
                in_b=in_b,
                strategy=strat,
                auto_count=1,
                items=[item],
            ),
            False,
        )

    # Regular .bin with vanilla counterpart
    van_bytes = van_path.read_bytes()
    a_bytes = a_path.read_bytes() if a_path is not None else None
    b_bytes = b_path.read_bytes() if b_path is not None else None

    blockers: list[MergeItem] = []
    van_bf: gb.BinFile | None = None
    a_bf: gb.BinFile | None = None
    b_bf: gb.BinFile | None = None
    try:
        van_bf = gb.read_bin(van_bytes)
    except Exception as exc:
        blockers.append(_make_blocker_item(rel_posix, f"原版 {rel_posix} 无法解析：{exc}", seq=_next_seq()))
    if a_bytes is not None:
        try:
            gv.verify_raw_bin_bytes(a_bytes)
            a_bf = gb.read_bin(a_bytes)
        except Exception as exc:
            blockers.append(_make_blocker_item(rel_posix, f"Mod A 的 {rel_posix} 无法安全解析或校验：{exc}", seq=_next_seq()))
    if b_bytes is not None:
        try:
            gv.verify_raw_bin_bytes(b_bytes)
            b_bf = gb.read_bin(b_bytes)
        except Exception as exc:
            blockers.append(_make_blocker_item(rel_posix, f"Mod B 的 {rel_posix} 无法安全解析或校验：{exc}", seq=_next_seq()))

    if blockers:
        return (
            FilePlan(
                rel_path=rel_posix,
                category="bin",
                in_vanilla=True,
                in_a=in_a,
                in_b=in_b,
                strategy="blocked",
                blocker_count=len(blockers),
                items=blockers,
            ),
            False,
        )

    assert van_bf is not None
    a_changed = a_bf is not None and not _bins_structurally_equal(van_bf, a_bf)
    b_changed = b_bf is not None and not _bins_structurally_equal(van_bf, b_bf)
    if not a_changed and not b_changed:
        return None, True

    events: list[dict[str, Any]] = []
    try:
        if mmd.is_dispos_rel_path(rel_posix):
            merged_bytes, info = mmd.merge_dispos_three_way(
                van_bf,
                a_bf if a_bf is not None else van_bf,
                b_bf if b_bf is not None else van_bf,
                rel_path=rel_posix,
                a_file_present=in_a,
                b_file_present=in_b,
                events=events,
                person_name_fn=resolver.resolve_id_zh,
            )
        else:
            merged_bytes, info = ma.merge_bin_three_way(
                van_bf,
                a_bf if a_bf is not None else van_bf,
                b_bf if b_bf is not None else van_bf,
                events=events,
                strict_identity=True,
                enable_structural_conflicts=True,
                rel_path=rel_posix,
                format_field_fn=resolver.format_field,
                a_file_present=in_a,
                b_file_present=in_b,
            )
    except Exception as exc:
        blk = _make_blocker_item(rel_posix, f"合并 {rel_posix} 失败（结构不兼容或解析异常）：{exc}", seq=_next_seq())
        return (
            FilePlan(
                rel_path=rel_posix,
                category="bin",
                in_vanilla=True,
                in_a=in_a,
                in_b=in_b,
                strategy="blocked",
                blocker_count=1,
                items=[blk],
            ),
            False,
        )

    items: list[MergeItem] = []
    for ev in events:
        items.append(_event_to_merge_item(rel_posix, ev, resolver, _next_seq()))
    for c in info.get("conflicts", []):
        items.append(_conflict_dict_to_merge_item(rel_posix, c, resolver, seen_cids, _next_seq()))

    # Verify candidate container sanity when no structural blockers already exist
    if not any(it.kind == "blocker" for it in items) and merged_bytes and not info.get("preview_write_skipped"):
        try:
            gv.verify_raw_bin_bytes(merged_bytes)
        except Exception as exc:
            items.append(_make_blocker_item(rel_posix, f"合并候选二进制校验失败：{exc}", seq=_next_seq()))

    auto_cnt = sum(1 for it in items if it.kind == "auto")
    conf_cnt = sum(1 for it in items if it.kind == "conflict")
    blk_cnt = sum(1 for it in items if it.kind == "blocker")

    if blk_cnt:
        strat = "blocked"
    elif a_changed and not b_changed:
        strat = "copy_a"
    elif b_changed and not a_changed:
        strat = "copy_b"
    elif a_bytes is not None and b_bytes is not None and a_bytes == b_bytes and conf_cnt == 0:
        strat = "copy_same"
    else:
        strat = "merge_bin"

    return (
        FilePlan(
            rel_path=rel_posix,
            category="bin",
            in_vanilla=True,
            in_a=in_a,
            in_b=in_b,
            strategy=strat,
            auto_count=auto_cnt,
            conflict_count=conf_cnt,
            blocker_count=blk_cnt,
            items=items,
        ),
        False,
    )


def _analyze_msbt_file(
    rel_posix: str,
    van_path: Path | None,
    a_path: Path | None,
    b_path: Path | None,
    vanilla_files: dict[str, FileDigest],
    seen_cids: set[str],
    seq_box: list[int],
) -> tuple[FilePlan | None, bool, list[str]]:
    """Analyze a `Msg/<lang>/*.msbt.zst` file at message-label granularity."""
    def _next_seq() -> int:
        seq_box[0] += 1
        return seq_box[0]

    van_bytes = van_path.read_bytes() if van_path is not None else None
    if van_path is not None:
        vanilla_files.setdefault(rel_posix, mm_inputs._digest_file(van_path, rel_posix))
    a_bytes = a_path.read_bytes() if a_path is not None else None
    b_bytes = b_path.read_bytes() if b_path is not None else None

    ana = mmm.analyze_msbt_merge(rel_posix, van_bytes, a_bytes, b_bytes)
    if ana.unchanged:
        return None, True, []

    items: list[MergeItem] = []
    for rec in ana.records:
        row_key = rec.label
        row_disp = rec.label or Path(rel_posix).name
        if rec.kind == "blocker":
            items.append(
                _make_blocker_item(
                    rel_posix,
                    rec.reason,
                    table="MSBT",
                    group=ana.lang,
                    row_key=row_key,
                    row_display=row_disp,
                    field_name=rec.field,
                    field_display=rec.field_display,
                    base_val=rec.base_display,
                    a_val=rec.a_display,
                    b_val=rec.b_display,
                    seq=_next_seq(),
                )
            )
            continue

        if rec.kind == "conflict":
            cid = rec.conflict_id or make_conflict_id(rel_posix, "MSBT", "", row_key, "text")
            if cid in seen_cids:
                items.append(
                    _make_blocker_item(
                        rel_posix,
                        f"检测到无法唯一定位的重复 MSBT 冲突标识：{rel_posix}::{row_key}",
                        table="MSBT",
                        group=ana.lang,
                        row_key=row_key,
                        row_display=row_disp,
                        field_name=rec.field,
                        field_display=rec.field_display,
                        base_val=rec.base_display,
                        a_val=rec.a_display,
                        b_val=rec.b_display,
                        seq=_next_seq(),
                    )
                )
                continue
            seen_cids.add(cid)
            sfp = mm_fp.compute_msbt_semantic_fp(
                rel_posix,
                ana.lang,
                row_key,
                encoding=ana.encoding,
                base_blob=rec.base_blob,
                a_blob=rec.a_blob,
                b_blob=rec.b_blob,
                base_aux=rec.base_aux,
                a_aux=rec.a_aux,
                b_aux=rec.b_aux,
            )
            items.append(
                MergeItem(
                    item_id=cid,
                    kind="conflict",
                    rel_path=rel_posix,
                    table="MSBT",
                    group=ana.lang,
                    row_id=row_key,
                    row_key=row_key,
                    row_display=row_disp,
                    field=rec.field,
                    field_display=rec.field_display,
                    base_val=rec.base_display,
                    a_val=rec.a_display,
                    b_val=rec.b_display,
                    auto_result=None,
                    status="conflict",
                    status_label=_STATUS_LABELS["conflict"],
                    reason=rec.reason,
                    conflict_id=cid,
                    base_absent=(rec.base_blob is None),
                    semantic_fp=sfp,
                )
            )
            continue

        iid = json.dumps(
            ["msbt_auto", rel_posix, ana.lang, row_key, rec.field, _next_seq()],
            ensure_ascii=False,
            separators=(",", ":"),
        )
        items.append(
            MergeItem(
                item_id=iid,
                kind="auto",
                rel_path=rel_posix,
                table="MSBT",
                group=ana.lang,
                row_id=row_key,
                row_key=row_key,
                row_display=row_disp,
                field=rec.field,
                field_display=rec.field_display,
                base_val=rec.base_display,
                a_val=rec.a_display,
                b_val=rec.b_display,
                auto_result=rec.auto_result_display,
                status=rec.status,
                status_label=_STATUS_LABELS.get(rec.status, rec.status),
                reason=rec.reason,
                conflict_id=None,
                base_absent=(rec.base_blob is None),
            )
        )

    auto_cnt = sum(1 for it in items if it.kind == "auto")
    conf_cnt = sum(1 for it in items if it.kind == "conflict")
    blk_cnt = sum(1 for it in items if it.kind == "blocker")
    strat = "blocked" if blk_cnt else ana.strategy
    return (
        FilePlan(
            rel_path=rel_posix,
            category="msbt",
            in_vanilla=ana.in_vanilla,
            in_a=ana.in_a,
            in_b=ana.in_b,
            strategy=strat,
            auto_count=auto_cnt,
            conflict_count=conf_cnt,
            blocker_count=blk_cnt,
            items=items,
            notes=list(ana.notes),
        ),
        False,
        list(ana.warnings),
    )


def _analyze_terrain_file(
    rel_posix: str,
    van_path: Path | None,
    a_path: Path | None,
    b_path: Path | None,
    vanilla_files: dict[str, FileDigest],
    resolver: mm_inputs.MergeNameResolver,
    seen_cids: set[str],
    seq_box: list[int],
) -> tuple[FilePlan | None, bool, list[tuple[str, str]]]:
    """Analyze a `GameData/Terrains/*.txt` file at coordinate/layer granularity."""
    def _next_seq() -> int:
        seq_box[0] += 1
        return seq_box[0]

    van_bytes = van_path.read_bytes() if van_path is not None else None
    if van_path is not None:
        vanilla_files.setdefault(rel_posix, mm_inputs._digest_file(van_path, rel_posix))
    a_bytes = a_path.read_bytes() if a_path is not None else None
    b_bytes = b_path.read_bytes() if b_path is not None else None

    ana = mmt.analyze_terrain_merge(
        rel_posix,
        van_bytes,
        a_bytes,
        b_bytes,
        tid_zh_lookup=resolver.resolve_terrain_zh,
    )
    if ana.unchanged:
        return None, True, []

    items: list[MergeItem] = []
    for rec in ana.records:
        if rec.kind == "blocker":
            items.append(
                _make_blocker_item(
                    rel_posix,
                    rec.reason,
                    table="地形",
                    group=rec.scope_display,
                    row_key=rec.row_key,
                    row_display=rec.row_display or Path(rel_posix).name,
                    field_name=rec.field,
                    field_display=rec.field_display,
                    base_val=rec.base_display,
                    a_val=rec.a_display,
                    b_val=rec.b_display,
                    seq=_next_seq(),
                )
            )
            continue

        if rec.kind == "conflict":
            cid = rec.conflict_id or make_conflict_id(
                rel_posix,
                "Terrain",
                rec.scope_group_key,
                rec.row_id,
                rec.field,
            )
            if cid in seen_cids:
                items.append(
                    _make_blocker_item(
                        rel_posix,
                        f"检测到无法唯一定位的重复地形冲突标识：{rel_posix}::{rec.scope_group_key}::{rec.row_id}::{rec.field}",
                        table="地形",
                        group=rec.scope_display,
                        row_key=rec.row_key,
                        row_display=rec.row_display,
                        field_name=rec.field,
                        field_display=rec.field_display,
                        base_val=rec.base_display,
                        a_val=rec.a_display,
                        b_val=rec.b_display,
                        seq=_next_seq(),
                    )
                )
                continue
            seen_cids.add(cid)
            sfp = (
                mm_fp.compute_terrain_semantic_fp(rel_posix, rec.semantic_raw)
                if isinstance(rec.semantic_raw, dict)
                else None
            )
            items.append(
                MergeItem(
                    item_id=cid,
                    kind="conflict",
                    rel_path=rel_posix,
                    table="地形",
                    group=rec.scope_display,
                    row_id=rec.row_id,
                    row_key=rec.row_key,
                    row_display=rec.row_display,
                    field=rec.field,
                    field_display=rec.field_display,
                    base_val=rec.base_display,
                    a_val=rec.a_display,
                    b_val=rec.b_display,
                    auto_result=None,
                    status="conflict",
                    status_label=_STATUS_LABELS["conflict"],
                    reason=rec.reason,
                    conflict_id=cid,
                    base_absent=rec.base_absent,
                    semantic_fp=sfp,
                )
            )
            continue

        iid = json.dumps(
            ["terrain_auto", rel_posix, rec.scope_group_key, rec.row_id, rec.field, _next_seq()],
            ensure_ascii=False,
            separators=(",", ":"),
        )
        items.append(
            MergeItem(
                item_id=iid,
                kind="auto",
                rel_path=rel_posix,
                table="地形",
                group=rec.scope_display,
                row_id=rec.row_id,
                row_key=rec.row_key,
                row_display=rec.row_display,
                field=rec.field,
                field_display=rec.field_display,
                base_val=rec.base_display,
                a_val=rec.a_display,
                b_val=rec.b_display,
                auto_result=rec.auto_result_display,
                status=rec.status,
                status_label=_STATUS_LABELS.get(rec.status, rec.status),
                reason=rec.reason,
                conflict_id=None,
                base_absent=rec.base_absent,
            )
        )

    auto_cnt = sum(1 for it in items if it.kind == "auto")
    conf_cnt = sum(1 for it in items if it.kind == "conflict")
    blk_cnt = sum(1 for it in items if it.kind == "blocker")
    strat = "blocked" if blk_cnt else ana.strategy
    return (
        FilePlan(
            rel_path=rel_posix,
            category="terrain",
            in_vanilla=ana.in_vanilla,
            in_a=ana.in_a,
            in_b=ana.in_b,
            strategy=strat,
            auto_count=auto_cnt,
            conflict_count=conf_cnt,
            blocker_count=blk_cnt,
            items=items,
            notes=list(ana.notes),
        ),
        False,
        list(ana.introduced_preview_tids),
    )


def _analyze_face_file(
    rel_posix: str,
    base_rec: FaceBaselineRecord,
    a_path: Path | None,
    b_path: Path | None,
    resolver: mm_inputs.MergeNameResolver,
    seen_cids: set[str],
    seq_box: list[int],
) -> tuple[FilePlan | None, bool]:
    """Analyze a `Layout/Textures/Face{,0,1,2,3}.arc.zst` archive at per-texture granularity."""
    def _next_seq() -> int:
        seq_box[0] += 1
        return seq_box[0]

    pack_stem = mmf.face_pack_stem(rel_posix)
    if base_rec.tier == "error":
        blk = _make_blocker_item(
            rel_posix,
            base_rec.error or f"解析 {rel_posix} 原版基线来源失败",
            table="头像",
            group=pack_stem,
            row_key=Path(rel_posix).name,
            row_display=Path(rel_posix).name,
            field_name="texture",
            field_display="头像基线",
            base_val=base_rec.source_label,
            a_val="Mod A 头像包" if a_path is not None else mmf.FACE_ABSENT_SIDE_DISPLAY,
            b_val="Mod B 头像包" if b_path is not None else mmf.FACE_ABSENT_SIDE_DISPLAY,
            seq=_next_seq(),
        )
        return (
            FilePlan(
                rel_path=rel_posix,
                category="face",
                in_vanilla=base_rec.exists,
                in_a=a_path is not None,
                in_b=b_path is not None,
                strategy="blocked",
                blocker_count=1,
                items=[blk],
                notes=[f"基线来源：{base_rec.source_label}"],
            ),
            False,
        )

    van_bytes = base_rec.resolved_path.read_bytes() if (base_rec.exists and base_rec.resolved_path is not None) else None
    a_bytes = a_path.read_bytes() if a_path is not None else None
    b_bytes = b_path.read_bytes() if b_path is not None else None

    ana = mmf.analyze_face_merge(
        rel_posix,
        van_bytes,
        a_bytes,
        b_bytes,
        fid_zh_lookup=resolver.resolve_face_fid_zh,
    )
    if ana.unchanged:
        return None, True

    items: list[MergeItem] = []
    for rec in ana.records:
        fmeta: dict[str, Any] = {
            "sarc_entry": rec.sarc_entry,
            "texture_name": rec.texture_name,
            "pack_stem": pack_stem,
            "base_summary": rec.base_summary,
            "a_summary": rec.a_summary,
            "b_summary": rec.b_summary,
            "diff_attrs": rec.diff_attrs,
            "baseline_tier": base_rec.tier,
            "baseline_source_label": base_rec.source_label,
            "baseline_path": base_rec.resolved_path,
            "baseline_sha256": base_rec.sha256,
        }
        if rec.kind == "blocker":
            blk = _make_blocker_item(
                rel_posix,
                rec.reason,
                table="头像",
                group=pack_stem,
                row_key=rec.row_key,
                row_display=rec.row_display or Path(rel_posix).name,
                field_name=rec.field,
                field_display=rec.field_display,
                base_val=rec.base_display,
                a_val=rec.a_display,
                b_val=rec.b_display,
                seq=_next_seq(),
            )
            blk.face_meta = fmeta
            items.append(blk)
            continue

        if rec.kind == "conflict":
            cid = rec.conflict_id or make_conflict_id(
                rel_posix,
                "Face",
                rec.sarc_entry,
                rec.texture_name,
                "texture",
            )
            if cid in seen_cids:
                blk = _make_blocker_item(
                    rel_posix,
                    f"检测到无法唯一定位的重复头像冲突标识：{rel_posix}::{rec.sarc_entry}::{rec.texture_name}",
                    table="头像",
                    group=pack_stem,
                    row_key=rec.row_key,
                    row_display=rec.row_display,
                    field_name=rec.field,
                    field_display=rec.field_display,
                    base_val=rec.base_display,
                    a_val=rec.a_display,
                    b_val=rec.b_display,
                    seq=_next_seq(),
                )
                blk.face_meta = fmeta
                items.append(blk)
                continue
            seen_cids.add(cid)
            sfp = mm_fp.compute_face_semantic_fp(
                rel_posix,
                rec.sarc_entry,
                rec.texture_name,
                base_summary=rec.base_summary,
                a_summary=rec.a_summary,
                b_summary=rec.b_summary,
            )
            items.append(
                MergeItem(
                    item_id=cid,
                    kind="conflict",
                    rel_path=rel_posix,
                    table="头像",
                    group=pack_stem,
                    row_id=rec.row_id,
                    row_key=rec.row_key,
                    row_display=rec.row_display,
                    field=rec.field,
                    field_display=rec.field_display,
                    base_val=rec.base_display,
                    a_val=rec.a_display,
                    b_val=rec.b_display,
                    auto_result=None,
                    status="conflict",
                    status_label=_STATUS_LABELS["conflict"],
                    reason=rec.reason,
                    conflict_id=cid,
                    base_absent=rec.base_absent,
                    face_meta=fmeta,
                    semantic_fp=sfp,
                )
            )
            continue

        iid = json.dumps(
            ["face_auto", rel_posix, rec.sarc_entry, rec.row_id, rec.field, _next_seq()],
            ensure_ascii=False,
            separators=(",", ":"),
        )
        items.append(
            MergeItem(
                item_id=iid,
                kind="auto",
                rel_path=rel_posix,
                table="头像",
                group=pack_stem,
                row_id=rec.row_id,
                row_key=rec.row_key,
                row_display=rec.row_display,
                field=rec.field,
                field_display=rec.field_display,
                base_val=rec.base_display,
                a_val=rec.a_display,
                b_val=rec.b_display,
                auto_result=rec.auto_result_display,
                status=rec.status,
                status_label=_STATUS_LABELS.get(rec.status, rec.status),
                reason=rec.reason,
                conflict_id=None,
                base_absent=rec.base_absent,
                face_meta=fmeta,
            )
        )

    auto_cnt = sum(1 for it in items if it.kind == "auto")
    conf_cnt = sum(1 for it in items if it.kind == "conflict")
    blk_cnt = sum(1 for it in items if it.kind == "blocker")
    strat = "blocked" if blk_cnt else ana.strategy
    notes = [f"基线来源：{base_rec.source_label}", *ana.notes]
    return (
        FilePlan(
            rel_path=rel_posix,
            category="face",
            in_vanilla=ana.in_vanilla,
            in_a=ana.in_a,
            in_b=ana.in_b,
            strategy=strat,
            auto_count=auto_cnt,
            conflict_count=conf_cnt,
            blocker_count=blk_cnt,
            items=items,
            notes=notes,
        ),
        False,
    )


def _load_icon_companion_bins_for_analysis(
    rel_posix: str,
    van_base: Path,
    van_gd: Path,
    van_index: mm_inputs._VanillaPathIndex,
    mod_a_root: Path,
    a_files: dict[str, FileDigest],
    mod_b_root: Path,
    b_files: dict[str, FileDigest],
    vanilla_files: dict[str, FileDigest],
    absent_companions_out: set[str],
) -> tuple[list[tuple[str, str, str, bool, gb.BinFile]], list[str], list[tuple[str, str]]]:
    """Load available companion BINs for icon reference association, drift digests & anomaly blockers."""
    side_bin_sources: list[tuple[str, str, str, bool, gb.BinFile]] = []
    notes: list[str] = []
    dep_blockers: list[tuple[str, str]] = []
    pack_kind = mmi.icon_pack_kind(rel_posix)
    a_by_low = {k.lower(): k for k in a_files}
    b_by_low = {k.lower(): k for k in b_files}
    for comp_rel, table_name, is_dlc in mmi.icon_companion_bins_for_rel(rel_posix):
        van_bf: gb.BinFile | None = None
        vp, dep_err = mm_inputs._resolve_icon_companion_vanilla_strict(van_base, van_gd, comp_rel)
        if dep_err is not None:
            dep_blockers.append((comp_rel, dep_err))
            notes.append(dep_err)
            vanilla_files[comp_rel] = FileDigest(
                rel_path=comp_rel, size=-1, sha256="__READ_ERROR__", disk_rel=comp_rel
            )
        elif vp is not None and vp.is_file():
            if comp_rel not in vanilla_files:
                try:
                    vanilla_files[comp_rel] = mm_inputs._digest_file(vp, comp_rel)
                except OSError as exc:
                    vanilla_files[comp_rel] = FileDigest(
                        rel_path=comp_rel, size=-1, sha256="__READ_ERROR__", disk_rel=comp_rel
                    )
                    dep_blockers.append((comp_rel, f"无法读取原版依赖文件 {comp_rel}：{exc}"))
            try:
                van_bf = gb.read_bin(vp)
                vtbl_c = van_bf.table(table_name)
                if vtbl_c is None:
                    notes.append(f"依赖表 {comp_rel} 缺少目标表「{table_name}」（导出校验将拦截）")
                else:
                    s_errs = mmi.validate_icon_table_schema(
                        pack_kind, vtbl_c, comp_rel, is_dlc=is_dlc, stage_label="原版"
                    )
                    if s_errs:
                        notes.append(f"{s_errs[0]}（导出校验将拦截）")
                    else:
                        side_bin_sources.append(("原版", comp_rel, table_name, is_dlc, van_bf))
            except Exception as exc:
                notes.append(f"依赖表 {comp_rel} 读取失败（导出校验将拦截）：{exc}")
                dep_blockers.append((comp_rel, f"无法解析原版依赖表 {comp_rel}：{exc}"))
        else:
            absent_companions_out.add(comp_rel)
        # Resolve effective BIN for Mod A and Mod B (explicit mod override, or inherit vanilla BIN)
        for side_lbl, mroot, fmap, low_map in (
            ("Mod A", mod_a_root, a_files, a_by_low),
            ("Mod B", mod_b_root, b_files, b_by_low),
        ):
            mkey = low_map.get(comp_rel.lower())
            if mkey is not None:
                mp_p = mm_inputs._mod_disk_path(mroot, fmap, mkey)
                if mp_p.is_file():
                    try:
                        mbf = gb.read_bin(mp_p)
                        mtbl_c = mbf.table(table_name)
                        if mtbl_c is None:
                            notes.append(f"{side_lbl} 的 {comp_rel} 缺少目标表「{table_name}」（导出校验将拦截）")
                        else:
                            ms_errs = mmi.validate_icon_table_schema(
                                pack_kind, mtbl_c, comp_rel, is_dlc=is_dlc, stage_label=side_lbl
                            )
                            if ms_errs:
                                notes.append(f"{ms_errs[0]}（导出校验将拦截）")
                            else:
                                side_bin_sources.append((side_lbl, comp_rel, table_name, is_dlc, mbf))
                    except Exception:
                        pass
            elif van_bf is not None:
                vtbl_c2 = van_bf.table(table_name)
                if vtbl_c2 is not None and not mmi.validate_icon_table_schema(
                    pack_kind, vtbl_c2, comp_rel, is_dlc=is_dlc, stage_label="原版"
                ):
                    side_bin_sources.append((side_lbl, comp_rel, table_name, is_dlc, van_bf))
    return side_bin_sources, notes, dep_blockers


def _analyze_icon_file(
    rel_posix: str,
    base_rec: FaceBaselineRecord,
    a_path: Path | None,
    b_path: Path | None,
    resolver: mm_inputs.MergeNameResolver,
    seen_cids: set[str],
    seq_box: list[int],
    *,
    van_base: Path,
    van_gd: Path,
    van_index: mm_inputs._VanillaPathIndex,
    mod_a_root: Path,
    a_files: dict[str, FileDigest],
    mod_b_root: Path,
    b_files: dict[str, FileDigest],
    vanilla_files: dict[str, FileDigest],
    absent_companions_out: set[str],
) -> tuple[FilePlan | None, bool, dict[str, Any], list[str], list[str]]:
    """Analyze a `Layout/Textures/Icon_{Item,Skill,Job}.arc.zst` archive at per-texture granularity."""
    def _next_seq() -> int:
        seq_box[0] += 1
        return seq_box[0]

    pack_stem = mmi.icon_pack_stem(rel_posix)
    pack_kind = mmi.icon_pack_kind(rel_posix)
    pack_lbl = mmi.icon_pack_label(rel_posix)
    if base_rec.tier == "error":
        blk = _make_blocker_item(
            rel_posix,
            base_rec.error or f"解析 {rel_posix} 原版基线来源失败",
            table="图标",
            group=pack_stem,
            row_key=Path(rel_posix).name,
            row_display=Path(rel_posix).name,
            field_name="texture",
            field_display=f"{pack_lbl}基线",
            base_val=base_rec.source_label,
            a_val=f"Mod A {pack_lbl}包" if a_path is not None else mmi.ICON_ABSENT_SIDE_DISPLAY,
            b_val=f"Mod B {pack_lbl}包" if b_path is not None else mmi.ICON_ABSENT_SIDE_DISPLAY,
            seq=_next_seq(),
        )
        return (
            FilePlan(
                rel_path=rel_posix,
                category="icon",
                in_vanilla=base_rec.exists,
                in_a=a_path is not None,
                in_b=b_path is not None,
                strategy="blocked",
                blocker_count=1,
                items=[blk],
                notes=[f"基线来源：{base_rec.source_label}"],
            ),
            False,
            {},
            [],
            [],
        )

    van_bytes = base_rec.resolved_path.read_bytes() if (base_rec.exists and base_rec.resolved_path is not None) else None
    a_bytes = a_path.read_bytes() if a_path is not None else None
    b_bytes = b_path.read_bytes() if b_path is not None else None

    ana = mmi.analyze_icon_merge(rel_posix, van_bytes, a_bytes, b_bytes)
    if ana.unchanged:
        return None, True, {}, [], []

    bin_sources, dep_notes, dep_blockers = _load_icon_companion_bins_for_analysis(
        rel_posix,
        van_base,
        van_gd,
        van_index,
        mod_a_root,
        a_files,
        mod_b_root,
        b_files,
        vanilla_files,
        absent_companions_out,
    )
    # Build deduplicated 3-way association map: each side resolves against its OWN effective texture set
    all_lookup_names = ana.vanilla_tex_names | ana.a_tex_names | ana.b_tex_names
    eff_a_names = ana.a_tex_names if ana.in_a else ana.vanilla_tex_names
    eff_b_names = ana.b_tex_names if ana.in_b else ana.vanilla_tex_names
    refs_by_tex: dict[str, list[mmi.IconRefTarget]] = {}
    if bin_sources and all_lookup_names:
        refs_by_tex = mmi.merge_icon_refs_three_way(
            pack_kind,
            ana.vanilla_tex_names,
            eff_a_names,
            eff_b_names,
            bin_sources,
            zh_lookup=resolver.resolve_id_zh,
        )

    items: list[MergeItem] = []
    warn_msgs: list[str] = []
    warn_dets: list[str] = []

    for rec in ana.records:
        tname = rec.texture_name
        t_refs = refs_by_tex.get(tname)
        # For job _Clr layer, also show parent base sprite's associated jobs
        if not t_refs and pack_kind == "job" and mmi.is_job_clr_texture_name(tname):
            t_refs = refs_by_tex.get(mmi.job_pair_base_name(tname))
        # Deduplicate refs by (base source bin without side tag? No, keep per-source distinct!)
        ref_tuple = tuple(t_refs) if t_refs else ()
        role = ""
        partner_name = ""
        if pack_kind == "job" and rec.field == "texture" and tname:
            partner_name = mmi.job_pair_partner_name(tname)
            p_exists = partner_name in all_lookup_names
            role = mmi.job_layer_role(tname, partner_exists=p_exists)
        row_disp = (
            mmi.format_icon_row_display(tname, pack_kind, list(ref_tuple))
            if (rec.field == "texture" and tname)
            else (rec.row_display or Path(rel_posix).name)
        )
        field_disp = rec.field_display
        if pack_kind == "job" and rec.field == "texture" and role:
            field_disp = f"贴图 · {mmi.job_layer_role_label(role)}"
        elif rec.field == "texture":
            field_disp = f"{pack_lbl}贴图"

        imeta: dict[str, Any] = {
            "sarc_entry": rec.sarc_entry,
            "texture_name": tname,
            "pack_stem": pack_stem,
            "pack_kind": pack_kind,
            "pack_label": pack_lbl,
            "base_summary": rec.base_summary,
            "a_summary": rec.a_summary,
            "b_summary": rec.b_summary,
            "diff_attrs": rec.diff_attrs,
            "baseline_tier": base_rec.tier,
            "baseline_source_label": base_rec.source_label,
            "baseline_path": base_rec.resolved_path,
            "baseline_sha256": base_rec.sha256,
            "refs": ref_tuple,
            "refs_summary": mmi.format_icon_refs_summary(list(ref_tuple)) if rec.field == "texture" else "",
            "layer_role": role,
            "partner_name": partner_name,
        }
        if rec.kind == "blocker":
            blk = _make_blocker_item(
                rel_posix,
                rec.reason,
                table="图标",
                group=pack_stem,
                row_key=rec.row_key,
                row_display=row_disp,
                field_name=rec.field,
                field_display=field_disp,
                base_val=rec.base_display,
                a_val=rec.a_display,
                b_val=rec.b_display,
                seq=_next_seq(),
            )
            blk.icon_meta = imeta
            items.append(blk)
            continue

        if rec.kind == "conflict":
            cid = rec.conflict_id or make_conflict_id(
                rel_posix,
                "Icon",
                rec.sarc_entry,
                tname,
                "texture",
            )
            if cid in seen_cids:
                blk = _make_blocker_item(
                    rel_posix,
                    f"检测到无法唯一定位的重复图标冲突标识：{rel_posix}::{rec.sarc_entry}::{tname}",
                    table="图标",
                    group=pack_stem,
                    row_key=rec.row_key,
                    row_display=row_disp,
                    field_name=rec.field,
                    field_display=field_disp,
                    base_val=rec.base_display,
                    a_val=rec.a_display,
                    b_val=rec.b_display,
                    seq=_next_seq(),
                )
                blk.icon_meta = imeta
                items.append(blk)
                continue
            seen_cids.add(cid)
            sfp = mm_fp.compute_icon_semantic_fp(
                rel_posix,
                rec.sarc_entry,
                tname,
                base_summary=rec.base_summary,
                a_summary=rec.a_summary,
                b_summary=rec.b_summary,
            )
            items.append(
                MergeItem(
                    item_id=cid,
                    kind="conflict",
                    rel_path=rel_posix,
                    table="图标",
                    group=pack_stem,
                    row_id=rec.row_id,
                    row_key=rec.row_key,
                    row_display=row_disp,
                    field=rec.field,
                    field_display=field_disp,
                    base_val=rec.base_display,
                    a_val=rec.a_display,
                    b_val=rec.b_display,
                    auto_result=None,
                    status="conflict",
                    status_label=_STATUS_LABELS["conflict"],
                    reason=rec.reason,
                    conflict_id=cid,
                    base_absent=rec.base_absent,
                    icon_meta=imeta,
                    semantic_fp=sfp,
                )
            )
            continue

        iid = json.dumps(
            ["icon_auto", rel_posix, rec.sarc_entry, rec.row_id, rec.field, _next_seq()],
            ensure_ascii=False,
            separators=(",", ":"),
        )
        items.append(
            MergeItem(
                item_id=iid,
                kind="auto",
                rel_path=rel_posix,
                table="图标",
                group=pack_stem,
                row_id=rec.row_id,
                row_key=rec.row_key,
                row_display=row_disp,
                field=rec.field,
                field_display=field_disp,
                base_val=rec.base_display,
                a_val=rec.a_display,
                b_val=rec.b_display,
                auto_result=rec.auto_result_display,
                status=rec.status,
                status_label=_STATUS_LABELS.get(rec.status, rec.status),
                reason=rec.reason,
                conflict_id=None,
                base_absent=rec.base_absent,
                icon_meta=imeta,
            )
        )

    # Surface Job layer issues (non-resolvable blockers block at analysis; warnings & resolvable issues notify)
    for jissue in ana.job_issues:
        if jissue.severity == "blocker" and not jissue.resolvable_by_choice:
            blk = _make_blocker_item(
                rel_posix,
                jissue.message,
                table="图标",
                group=pack_stem,
                row_key=jissue.base_name,
                row_display=f"{jissue.base_name} / {jissue.clr_name}",
                field_name="job_layer",
                field_display="兵种分层校验",
                base_val="原版分层",
                a_val="见子项",
                b_val="见子项",
                seq=_next_seq(),
            )
            blk.icon_meta = {
                "sarc_entry": mmi.TARGET_BNTX_ENTRY,
                "texture_name": jissue.base_name,
                "pack_stem": pack_stem,
                "pack_kind": pack_kind,
                "pack_label": pack_lbl,
                "layer_role": "pair_issue",
                "partner_name": jissue.clr_name,
                "baseline_tier": base_rec.tier,
                "baseline_source_label": base_rec.source_label,
                "baseline_path": base_rec.resolved_path,
                "baseline_sha256": base_rec.sha256,
            }
            items.append(blk)
        else:
            warn_msgs.append(jissue.message)
            warn_dets.append(jissue.message)

    # Surface companion BIN path/read anomalies as explicit blockers
    for dep_rel, dep_msg in dep_blockers:
        blk = _make_blocker_item(
            rel_posix,
            dep_msg,
            table="图标",
            group=pack_stem,
            row_key=Path(dep_rel).name,
            row_display=dep_rel,
            field_name="companion_bin",
            field_display="依赖表校验",
            base_val="异常/不可读",
            a_val="—",
            b_val="—",
            seq=_next_seq(),
        )
        blk.icon_meta = {
            "sarc_entry": mmi.TARGET_BNTX_ENTRY,
            "texture_name": "",
            "pack_stem": pack_stem,
            "pack_kind": pack_kind,
            "pack_label": pack_lbl,
            "baseline_tier": base_rec.tier,
            "baseline_source_label": base_rec.source_label,
            "baseline_path": base_rec.resolved_path,
            "baseline_sha256": base_rec.sha256,
        }
        items.append(blk)

    auto_cnt = sum(1 for it in items if it.kind == "auto")
    conf_cnt = sum(1 for it in items if it.kind == "conflict")
    blk_cnt = sum(1 for it in items if it.kind == "blocker")
    strat = "blocked" if blk_cnt else ana.strategy
    notes = [f"基线来源：{base_rec.source_label}", *dep_notes, *ana.notes]
    if pack_kind == "job" and ana.in_vanilla:
        notes.append(f"原版兵种分层：{ana.job_pair_count_vanilla} 组配对 + {ana.job_standalone_count_vanilla} 张独立图")
    return (
        FilePlan(
            rel_path=rel_posix,
            category="icon",
            in_vanilla=ana.in_vanilla,
            in_a=ana.in_a,
            in_b=ana.in_b,
            strategy=strat,
            auto_count=auto_cnt,
            conflict_count=conf_cnt,
            blocker_count=blk_cnt,
            items=items,
            notes=notes,
        ),
        False,
        ana.job_pairs,
        warn_msgs,
        warn_dets,
    )


def _analyze_resource_file(
    rel_posix: str,
    van_base: Path,
    van_gd: Path,
    a_path: Path | None,
    b_path: Path | None,
    vanilla_files: dict[str, FileDigest],
    seq_box: list[int],
    *,
    van_index: mm_inputs._VanillaPathIndex | None = None,
    a_dig: FileDigest | None = None,
    b_dig: FileDigest | None = None,
    seen_cids: set[str] | None = None,
    absent_resources_out: set[str] | None = None,
) -> tuple[FilePlan | None, bool]:
    """Analyze a plain RomFS resource file with strict baseline checks and whole-file A/B/BASE conflict resolution."""
    def _next_seq() -> int:
        seq_box[0] += 1
        return seq_box[0]

    def _size_lbl(dig: FileDigest | None, absent_lbl: str) -> str:
        if dig is None:
            return absent_lbl
        return f"{dig.size} B ({dig.sha256[:8]})"

    def _blocked_plan(reason: str, *, in_van: bool, in_a: bool, in_b: bool, van_d: FileDigest | None = None, a_d: FileDigest | None = None, b_d: FileDigest | None = None) -> tuple[FilePlan, bool]:
        absent_m = "沿用原版" if in_van else "（无）"
        blk = _make_blocker_item(
            rel_posix,
            reason,
            row_key=Path(rel_posix).name,
            row_display=rel_posix,
            field_display=RESOURCE_FIELD_DISPLAY,
            base_val=_size_lbl(van_d, "（无原版）"),
            a_val=_size_lbl(a_d, absent_m),
            b_val=_size_lbl(b_d, absent_m),
            seq=_next_seq(),
        )
        return (
            FilePlan(
                rel_path=rel_posix,
                category="resource",
                in_vanilla=in_van,
                in_a=in_a,
                in_b=in_b,
                strategy="blocked",
                blocker_count=1,
                items=[blk],
            ),
            False,
        )

    v_state, van_path, v_err = mm_inputs._probe_vanilla_file_strict(
        van_base, van_gd, rel_posix, van_index=van_index
    )
    if v_state == "error":
        vanilla_files[rel_posix] = FileDigest(
            rel_path=rel_posix, size=-1, sha256="__READ_ERROR__", disk_rel=rel_posix
        )
        return _blocked_plan(
            f"原版普通资源 {rel_posix} 路径异常或无法读取：{v_err}",
            in_van=False,
            in_a=(a_path is not None),
            in_b=(b_path is not None),
            a_d=a_dig,
            b_d=b_dig,
        )

    van_bytes: bytes | None = None
    van_dig: FileDigest | None = None
    if v_state == "present" and van_path is not None:
        try:
            van_bytes = van_path.read_bytes()
        except OSError as exc:
            vanilla_files[rel_posix] = FileDigest(
                rel_path=rel_posix, size=-1, sha256="__READ_ERROR__", disk_rel=rel_posix
            )
            return _blocked_plan(
                f"读取原版普通资源 {rel_posix} 失败：{exc}",
                in_van=True,
                in_a=(a_path is not None),
                in_b=(b_path is not None),
                a_d=a_dig,
                b_d=b_dig,
            )
        van_dig = FileDigest(
            rel_path=rel_posix,
            size=len(van_bytes),
            sha256=hashlib.sha256(van_bytes).hexdigest(),
            disk_rel=rel_posix,
        )
        vanilla_files.setdefault(rel_posix, van_dig)
    elif absent_resources_out is not None:
        absent_resources_out.add(rel_posix)

    def _same_digest(d1: FileDigest | None, d2: FileDigest | None) -> bool:
        return d1 is not None and d2 is not None and d1.size == d2.size and d1.sha256 == d2.sha256

    def _is_valid_digest(dig: FileDigest | None) -> bool:
        return (
            isinstance(dig, FileDigest)
            and not isinstance(dig.size, bool)
            and isinstance(dig.size, int)
            and dig.size >= 0
            and isinstance(dig.sha256, str)
            and len(dig.sha256) == 64
            and dig.sha256 != "__READ_ERROR__"
        )

    a_dig_eff: FileDigest | None = None
    if a_path is not None:
        if a_dig is not None:
            if not _is_valid_digest(a_dig):
                return _blocked_plan(
                    f"Mod A 普通资源 {rel_posix} 的扫描摘要无效或读取失败",
                    in_van=(van_dig is not None),
                    in_a=True,
                    in_b=(b_path is not None),
                    van_d=van_dig,
                    b_d=b_dig,
                )
            a_dig_eff = a_dig
        else:
            try:
                a_bytes = a_path.read_bytes()
            except OSError as exc:
                return _blocked_plan(
                    f"读取 Mod A 普通资源 {rel_posix} 失败：{exc}",
                    in_van=(van_dig is not None),
                    in_a=True,
                    in_b=(b_path is not None),
                    van_d=van_dig,
                    b_d=b_dig,
                )
            a_dig_eff = FileDigest(
                rel_path=rel_posix,
                size=len(a_bytes),
                sha256=hashlib.sha256(a_bytes).hexdigest(),
                disk_rel=rel_posix,
            )

    b_dig_eff: FileDigest | None = None
    if b_path is not None:
        if b_dig is not None:
            if not _is_valid_digest(b_dig):
                return _blocked_plan(
                    f"Mod B 普通资源 {rel_posix} 的扫描摘要无效或读取失败",
                    in_van=(van_dig is not None),
                    in_a=(a_dig_eff is not None),
                    in_b=True,
                    van_d=van_dig,
                    a_d=a_dig_eff,
                )
            b_dig_eff = b_dig
        else:
            try:
                b_bytes = b_path.read_bytes()
            except OSError as exc:
                return _blocked_plan(
                    f"读取 Mod B 普通资源 {rel_posix} 失败：{exc}",
                    in_van=(van_dig is not None),
                    in_a=(a_dig_eff is not None),
                    in_b=True,
                    van_d=van_dig,
                    a_d=a_dig_eff,
                )
            b_dig_eff = FileDigest(
                rel_path=rel_posix,
                size=len(b_bytes),
                sha256=hashlib.sha256(b_bytes).hexdigest(),
                disk_rel=rel_posix,
            )

    in_van = van_dig is not None
    in_a = a_dig_eff is not None
    in_b = b_dig_eff is not None
    absent_mod = "沿用原版" if in_van else "（无）"
    res_meta: dict[str, Any] = {
        "rel_path": rel_posix,
        "base_digest": van_dig,
        "a_digest": a_dig_eff,
        "b_digest": b_dig_eff,
    }

    if in_a and not in_b:
        if in_van and _same_digest(a_dig_eff, van_dig):
            return None, True
        status, strat, res_lbl = "auto_a", "copy_a", "保留 A 资源"
    elif in_b and not in_a:
        if in_van and _same_digest(b_dig_eff, van_dig):
            return None, True
        status, strat, res_lbl = "auto_b", "copy_b", "保留 B 资源"
    elif _same_digest(a_dig_eff, b_dig_eff):
        if in_van and _same_digest(a_dig_eff, van_dig):
            return None, True
        status, strat, res_lbl = "auto_same", "copy_same", "两侧一致，保留一份"
    else:
        # Both A and B present with different digests
        if in_van and _same_digest(a_dig_eff, van_dig):
            status, strat, res_lbl = "auto_b", "copy_b", "A 与原版相同，采用 B"
        elif in_van and _same_digest(b_dig_eff, van_dig):
            status, strat, res_lbl = "auto_a", "copy_a", "B 与原版相同，采用 A"
        else:
            cid = make_resource_conflict_id(rel_posix)
            if len(cid) > mm_fp.MAX_CONFLICT_ID_LEN:
                return _blocked_plan(
                    f"普通资源冲突路径过长（冲突标识超过上限 {mm_fp.MAX_CONFLICT_ID_LEN}），无法进入人工选边：{rel_posix[:96]}…",
                    in_van=in_van,
                    in_a=True,
                    in_b=True,
                    van_d=van_dig,
                    a_d=a_dig_eff,
                    b_d=b_dig_eff,
                )
            try:
                sfp = mm_fp.compute_resource_semantic_fp(
                    rel_posix,
                    base_digest=van_dig,
                    a_digest=a_dig_eff,
                    b_digest=b_dig_eff,
                )
            except mm_fp.MergePlanError as exc:
                return _blocked_plan(
                    f"普通资源路径不符合方案安全规范，已作为文件级阻断处理：{exc}",
                    in_van=in_van,
                    in_a=True,
                    in_b=True,
                    van_d=van_dig,
                    a_d=a_dig_eff,
                    b_d=b_dig_eff,
                )
            if seen_cids is not None:
                if cid in seen_cids:
                    return _blocked_plan(
                        f"普通资源冲突 ID 重复：{cid}",
                        in_van=in_van,
                        in_a=True,
                        in_b=True,
                        van_d=van_dig,
                        a_d=a_dig_eff,
                        b_d=b_dig_eff,
                    )
                seen_cids.add(cid)
            reason = (
                f"普通资源 {rel_posix} 在 A 与 B 中内容不同"
                + ("（且均不同于原版）" if in_van else "（且无原版可比）")
                + "；请按整个文件选择 采用 A、采用 B 或 "
                + ("恢复原版" if in_van else "不保留新增")
                + "。导出将原样保留所选来源的全部字节，不检查内部格式与兼容性。"
            )
            citem = MergeItem(
                item_id=cid,
                kind="conflict",
                rel_path=rel_posix,
                table=RESOURCE_TABLE_NAME,
                group="",
                row_id=rel_posix,
                row_key=Path(rel_posix).name,
                row_display=rel_posix,
                field=RESOURCE_FIELD_NAME,
                field_display=RESOURCE_FIELD_DISPLAY,
                base_val=_size_lbl(van_dig, "（无原版）"),
                a_val=_size_lbl(a_dig_eff, absent_mod),
                b_val=_size_lbl(b_dig_eff, absent_mod),
                auto_result=None,
                status="conflict",
                status_label=_STATUS_LABELS["conflict"],
                reason=reason,
                conflict_id=cid,
                base_absent=(not in_van),
                resource_meta=res_meta,
                semantic_fp=sfp,
            )
            return (
                FilePlan(
                    rel_path=rel_posix,
                    category="resource",
                    in_vanilla=in_van,
                    in_a=True,
                    in_b=True,
                    strategy="choose_resource",
                    conflict_count=1,
                    items=[citem],
                ),
                False,
            )

    item = MergeItem(
        item_id=json.dumps(["res", rel_posix, _next_seq()], ensure_ascii=False, separators=(",", ":")),
        kind="auto",
        rel_path=rel_posix,
        table=RESOURCE_TABLE_NAME,
        group="",
        row_id=rel_posix,
        row_key=Path(rel_posix).name,
        row_display=rel_posix,
        field=RESOURCE_FIELD_NAME,
        field_display=RESOURCE_FIELD_DISPLAY,
        base_val=_size_lbl(van_dig, "（无原版）"),
        a_val=_size_lbl(a_dig_eff, absent_mod),
        b_val=_size_lbl(b_dig_eff, absent_mod),
        auto_result=res_lbl,
        status=status,
        status_label=_STATUS_LABELS[status],
        base_absent=(not in_van),
        resource_meta=res_meta,
    )
    return (
        FilePlan(
            rel_path=rel_posix,
            category="resource",
            in_vanilla=in_van,
            in_a=in_a,
            in_b=in_b,
            strategy=strat,
            auto_count=1,
            items=[item],
        ),
        False,
    )




def analyze_merge(
    vanilla: Path,
    mod_a: Path,
    mod_b: Path,
    *,
    romfs_root: Path | None = None,
) -> MergePlan:
    """Perform pure read-only 3-way analysis of two plain RomFS Mods against vanilla.

    Never writes to disk and never requires an export target path.
    Convention: Mod A = `incoming`, Mod B = `ours`, vanilla = `base`.
    """
    van_raw = Path(vanilla)
    van_base, van_gd = mm_inputs.resolve_and_validate_vanilla(van_raw)
    mod_a_raw = Path(mod_a)
    mod_b_raw = Path(mod_b)
    mod_a_root = mm_inputs.resolve_and_validate_mod_input(mod_a_raw, "Mod A", van_base, van_gd)
    mod_b_root = mm_inputs.resolve_and_validate_mod_input(mod_b_raw, "Mod B", van_base, van_gd)

    romfs_path: Path | None = Path(romfs_root) if romfs_root is not None else None
    if romfs_path is not None:
        if romfs_path.is_symlink():
            raise MergeInputError(f"只读 RomFS 目录不能是符号链接：{romfs_path}")
        if not romfs_path.exists() or not romfs_path.is_dir():
            raise MergeInputError(f"只读 RomFS 目录不存在或不是目录：{romfs_path}")
        for mlbl, mroot in (("Mod A", mod_a_root), ("Mod B", mod_b_root)):
            if mm_inputs._paths_overlap(romfs_path, mroot):
                raise MergeInputError(
                    f"只读 RomFS 目录不能与源 {mlbl} 目录重叠或混用：{romfs_path} <-> {mroot}"
                )

    a_raw_files, a_scan_issues = mm_inputs._scan_mod_root(mod_a_root, "Mod A")
    b_raw_files, b_scan_issues = mm_inputs._scan_mod_root(mod_b_root, "Mod B")

    van_index = mm_inputs._VanillaPathIndex(van_base, van_gd)
    resolver = mm_inputs.MergeNameResolver(van_base, van_gd)
    vanilla_files: dict[str, FileDigest] = {}
    face_baseline_records: dict[str, FaceBaselineRecord] = {}
    icon_baseline_records: dict[str, FaceBaselineRecord] = {}
    icon_job_pairs: dict[str, Any] = {}
    icon_absent_companions: set[str] = set()
    absent_resources: set[str] = set()
    icon_extra_warnings: list[str] = []
    icon_extra_warning_details: list[str] = []
    msbt_extra_warnings: list[str] = []
    file_plans: dict[str, FilePlan] = {}
    unchanged_files: list[str] = []
    seen_cids: set[str] = set()
    seq_box = [0]

    def _next_seq() -> int:
        seq_box[0] += 1
        return seq_box[0]

    # Record scan-level issues (symlinks, read failures, within-mod case collisions) as blockers
    for rel_posix, reason in a_scan_issues + b_scan_issues:
        blk = _make_blocker_item(rel_posix, reason, seq=_next_seq())
        fp = file_plans.get(rel_posix)
        if fp is None:
            file_plans[rel_posix] = FilePlan(
                rel_path=rel_posix,
                category="special",
                in_vanilla=mm_inputs.find_vanilla_file(van_base, van_gd, rel_posix, van_index=van_index) is not None,
                in_a=rel_posix in a_raw_files,
                in_b=rel_posix in b_raw_files,
                strategy="blocked",
                blocker_count=1,
                items=[blk],
            )
        else:
            fp.items.append(blk)
            fp.blocker_count += 1
            fp.strategy = "blocked"

    # Build canonicalized file maps & case-insensitive union across A and B
    a_by_low = {rel.lower(): dig for rel, dig in a_raw_files.items()}
    b_by_low = {rel.lower(): dig for rel, dig in b_raw_files.items()}
    all_low_keys = sorted(set(a_by_low) | set(b_by_low))
    a_files: dict[str, FileDigest] = {}
    b_files: dict[str, FileDigest] = {}
    cross_case_blocked: set[str] = set()
    union_rels: list[str] = []

    for lkey in all_low_keys:
        da = a_by_low.get(lkey)
        db = b_by_low.get(lkey)
        sample_rel = da.rel_path if da is not None else db.rel_path  # type: ignore[union-attr]
        if mmf.is_face_arc_rel_path(sample_rel):
            canon_rel = mmf.canonical_face_arc_rel(sample_rel)
            if da is not None:
                a_files[canon_rel] = FileDigest(
                    rel_path=canon_rel, size=da.size, sha256=da.sha256, disk_rel=da.source_rel
                )
            if db is not None:
                b_files[canon_rel] = FileDigest(
                    rel_path=canon_rel, size=db.size, sha256=db.sha256, disk_rel=db.source_rel
                )
            if canon_rel not in file_plans:
                union_rels.append(canon_rel)
            continue

        van_canon, _van_p, ambig_err = van_index.resolve(sample_rel)

        if ambig_err is not None:
            cross_case_blocked.add(lkey)
            blk = _make_blocker_item(
                sample_rel,
                ambig_err,
                a_val=da.rel_path if da else None,
                b_val=db.rel_path if db else None,
                seq=_next_seq(),
            )
            file_plans[sample_rel] = FilePlan(
                rel_path=sample_rel,
                category="special",
                in_vanilla=True,
                in_a=da is not None,
                in_b=db is not None,
                strategy="blocked",
                blocker_count=1,
                items=[blk],
            )
            if da is not None:
                a_files[da.rel_path] = da
            if db is not None:
                b_files[db.rel_path] = db
            continue

        if van_canon is not None:
            canon_rel = van_canon
            if da is not None:
                a_files[canon_rel] = FileDigest(
                    rel_path=canon_rel, size=da.size, sha256=da.sha256, disk_rel=da.source_rel
                )
            if db is not None:
                b_files[canon_rel] = FileDigest(
                    rel_path=canon_rel, size=db.size, sha256=db.sha256, disk_rel=db.source_rel
                )
            if canon_rel not in file_plans:
                union_rels.append(canon_rel)
            continue

        # No vanilla match: if both sides present with differing casing, block as cross-mod case collision
        if da is not None and db is not None and da.rel_path != db.rel_path:
            cross_case_blocked.add(lkey)
            blk = _make_blocker_item(
                da.rel_path,
                f"检测到跨 Mod 大小写冲突路径：Mod A 的 {da.rel_path!r} 与 Mod B 的 {db.rel_path!r}",
                a_val=da.rel_path,
                b_val=db.rel_path,
                seq=_next_seq(),
            )
            file_plans[da.rel_path] = FilePlan(
                rel_path=da.rel_path,
                category="special",
                in_vanilla=False,
                in_a=True,
                in_b=True,
                strategy="blocked",
                blocker_count=1,
                items=[blk],
            )
            a_files[da.rel_path] = da
            b_files[db.rel_path] = db
            continue

        canon_rel = mm_inputs._normalize_new_romfs_rel(sample_rel)
        if da is not None:
            a_files[canon_rel] = FileDigest(
                rel_path=canon_rel, size=da.size, sha256=da.sha256, disk_rel=da.source_rel
            )
        if db is not None:
            b_files[canon_rel] = FileDigest(
                rel_path=canon_rel, size=db.size, sha256=db.sha256, disk_rel=db.source_rel
            )
        if canon_rel not in file_plans:
            union_rels.append(canon_rel)

    # Record companion vanilla bin digests needed for standalone reference checks in Phase 2
    _companion_bins = (
        "GameData/Skill.bin",
        "GameData/Skill_P0.bin",
        "GameData/Skill_P1.bin",
        "GameData/Item.bin",
        "GameData/Item_P0.bin",
        "GameData/Item_P1.bin",
        "GameData/Job.bin",
        "GameData/Person.bin",
        "GameData/Reliance.bin",
        "GameData/Legion.bin",
        "GameData/Growth.bin",
        "GameData/Costume.bin",
        "GameData/Terrain.bin",
    )
    absent_companion_candidates: set[str] = set()
    for comp in _companion_bins:
        van_canon, vp_idx, ambig = van_index.resolve(comp)
        vp = vp_idx if (ambig is None and vp_idx is not None and vp_idx.is_file()) else mm_inputs.find_vanilla_file(
            van_base, van_gd, comp, van_index=van_index
        )
        if vp is not None:
            canon_key = van_canon or comp
            if canon_key not in vanilla_files:
                try:
                    vanilla_files[canon_key] = mm_inputs._digest_file(vp, canon_key)
                except OSError:
                    vanilla_files[canon_key] = FileDigest(
                        rel_path=canon_key, size=-1, sha256="__READ_ERROR__", disk_rel=canon_key
                    )
        else:
            absent_companion_candidates.add(comp)

    handled: set[str] = set()
    slot_remaps: dict[str, dict[str, int]] = {}
    person_serial_ctx: dict[str, Any] | None = None

    # Coordinated Person.bin + Reliance.bin analysis (case-insensitive logical path match)
    p_rel = _find_rel_by_lower(union_rels, "gamedata/person.bin") or "GameData/Person.bin"
    r_rel = _find_rel_by_lower(union_rels, "gamedata/reliance.bin") or "GameData/Reliance.bin"
    if (p_rel in union_rels or r_rel in union_rels) and (
        "gamedata/person.bin" not in cross_case_blocked and "gamedata/reliance.bin" not in cross_case_blocked
    ):
        pr_plans, pr_unchanged, slot_remaps, person_serial_ctx = _analyze_person_and_reliance(
            van_base,
            van_gd,
            mod_a_root,
            mod_b_root,
            a_files,
            b_files,
            vanilla_files,
            resolver,
            seen_cids,
            seq_box,
            p_rel=p_rel,
            r_rel=r_rel,
            van_index=van_index,
        )
        file_plans.update(pr_plans)
        unchanged_files.extend(pr_unchanged)
        if p_rel in union_rels:
            handled.add(p_rel)
        if r_rel in union_rels:
            handled.add(r_rel)

    # All remaining files in sorted canonical order
    terrain_preview_introduced: list[tuple[str, str, str]] = []
    for rel_posix in sorted(union_rels):
        if rel_posix in handled:
            continue
        van_path = mm_inputs.find_vanilla_file(van_base, van_gd, rel_posix, van_index=van_index)
        a_path = mm_inputs._mod_disk_path(mod_a_root, a_files, rel_posix) if rel_posix in a_files else None
        b_path = mm_inputs._mod_disk_path(mod_b_root, b_files, rel_posix) if rel_posix in b_files else None

        if _is_gamedata_bin(rel_posix):
            fp, is_unch = _analyze_regular_bin(
                rel_posix,
                van_path,
                a_path,
                b_path,
                vanilla_files,
                resolver,
                seen_cids,
                seq_box,
            )
        elif mmm.is_msbt_rel_path(rel_posix):
            fp, is_unch, mw_msgs = _analyze_msbt_file(
                rel_posix,
                van_path,
                a_path,
                b_path,
                vanilla_files,
                seen_cids,
                seq_box,
            )
            if mw_msgs:
                msbt_extra_warnings.extend(mw_msgs)
        elif mmt.is_terrain_rel_path(rel_posix):
            fp, is_unch, intro_tids = _analyze_terrain_file(
                rel_posix,
                van_path,
                a_path,
                b_path,
                vanilla_files,
                resolver,
                seen_cids,
                seq_box,
            )
            for loc_str, tid in intro_tids:
                terrain_preview_introduced.append((rel_posix, loc_str, tid))
        elif mmf.is_face_arc_rel_path(rel_posix):
            base_rec = mm_inputs.resolve_face_baseline_pack(
                rel_posix,
                van_base,
                van_gd,
                romfs_path,
                vanilla_raw=van_raw,
                mod_a_root=mod_a_root,
                mod_b_root=mod_b_root,
                mod_a_disk_path=a_path,
                mod_b_disk_path=b_path,
            )
            face_baseline_records[rel_posix] = base_rec
            fp, is_unch = _analyze_face_file(
                rel_posix,
                base_rec,
                a_path,
                b_path,
                resolver,
                seen_cids,
                seq_box,
            )
        elif mmi.is_icon_arc_rel_path(rel_posix):
            base_rec = mm_inputs.resolve_icon_baseline_pack(
                rel_posix,
                van_base,
                van_gd,
                romfs_path,
                vanilla_raw=van_raw,
                mod_a_root=mod_a_root,
                mod_b_root=mod_b_root,
                mod_a_disk_path=a_path,
                mod_b_disk_path=b_path,
            )
            icon_baseline_records[rel_posix] = base_rec
            fp, is_unch, jp_map, iw_msgs, iw_dets = _analyze_icon_file(
                rel_posix,
                base_rec,
                a_path,
                b_path,
                resolver,
                seen_cids,
                seq_box,
                van_base=van_base,
                van_gd=van_gd,
                van_index=van_index,
                mod_a_root=mod_a_root,
                a_files=a_files,
                mod_b_root=mod_b_root,
                b_files=b_files,
                vanilla_files=vanilla_files,
                absent_companions_out=icon_absent_companions,
            )
            if jp_map:
                icon_job_pairs.update(jp_map)
            icon_extra_warnings.extend(iw_msgs)
            icon_extra_warning_details.extend(iw_dets)
        else:
            fp, is_unch = _analyze_resource_file(
                rel_posix,
                van_base,
                van_gd,
                a_path,
                b_path,
                vanilla_files,
                seq_box,
                van_index=van_index,
                a_dig=a_files.get(rel_posix),
                b_dig=b_files.get(rel_posix),
                seen_cids=seen_cids,
                absent_resources_out=absent_resources,
            )
        if is_unch:
            unchanged_files.append(rel_posix)
        elif fp is not None:
            file_plans[rel_posix] = fp

    sorted_files = dict(sorted(file_plans.items(), key=lambda kv: kv[0]))
    all_items: list[MergeItem] = []
    conflicts_map: dict[str, MergeItem] = {}
    blockers_list: list[MergeItem] = []
    for fp in sorted_files.values():
        for it in fp.items:
            all_items.append(it)
            if it.kind == "conflict" and it.conflict_id is not None:
                conflicts_map[it.conflict_id] = it
            elif it.kind == "blocker":
                blockers_list.append(it)

    baseline_notices = [
        "源 Mod A 与 Mod B 未提供游戏版本清单，工具未验证二者与原版基线的版本一致性；请确认二者均基于当前选定的原版基线。"
    ]
    if face_baseline_records:
        src_parts = [
            f"{mmf.face_pack_stem(rel)}={rec.source_label}"
            for rel, rec in sorted(face_baseline_records.items())
        ]
        baseline_notices.append("头像包原版来源：" + "；".join(src_parts))
    # If an icon companion BIN changed icon-relevant fields/rows without touching the icon pack itself,
    # track the corresponding baseline icon pack so export validates explicit refs and detects drift.
    _icon_field_names = frozenset({"アイコン名", "表示アイコン", "状態アイコン", "性別"})
    _icon_struct_statuses = frozenset({
        "row_add_a", "row_add_b", "row_add_same",
        "row_del_a", "row_del_b", "row_del_same",
    })
    _bin_to_icon_rel = {
        "gamedata/item.bin": mmi.ICON_ITEM_ARC_REL,
        "gamedata/item_p0.bin": mmi.ICON_ITEM_ARC_REL,
        "gamedata/item_p1.bin": mmi.ICON_ITEM_ARC_REL,
        "gamedata/skill.bin": mmi.ICON_SKILL_ARC_REL,
        "gamedata/skill_p0.bin": mmi.ICON_SKILL_ARC_REL,
        "gamedata/skill_p1.bin": mmi.ICON_SKILL_ARC_REL,
        "gamedata/job.bin": mmi.ICON_JOB_ARC_REL,
    }
    for rel_k, fp_k in sorted_files.items():
        irel = _bin_to_icon_rel.get(rel_k.lower())
        if irel is None or irel in icon_baseline_records:
            continue
        touched_icon_field = (not fp_k.in_vanilla) or any(
            (it.field in _icon_field_names)
            or (it.struct_meta is not None)
            or (it.status in _icon_struct_statuses)
            for it in fp_k.items
        )
        if not touched_icon_field:
            continue
        brec = mm_inputs.resolve_icon_baseline_pack(
            irel,
            van_base,
            van_gd,
            romfs_path,
            vanilla_raw=van_raw,
            mod_a_root=mod_a_root,
            mod_b_root=mod_b_root,
        )
        # Always record baseline state including tier="none" so newly appearing packs trigger drift
        icon_baseline_records[irel] = brec
    if icon_baseline_records:
        src_parts = [
            f"{mmi.icon_pack_stem(rel)}={rec.source_label}"
            for rel, rec in sorted(icon_baseline_records.items())
        ]
        baseline_notices.append("图标包原版来源：" + "；".join(src_parts))
    warnings: list[str] = list(icon_extra_warnings)
    warning_details: list[str] = list(icon_extra_warning_details)
    if msbt_extra_warnings:
        preview = "；".join(msbt_extra_warnings[:5])
        suffix = f"…等共 {len(msbt_extra_warnings)} 项" if len(msbt_extra_warnings) > 5 else ""
        warnings.append(
            f"新增 MSBT 辅助区段校验已降级告警并原样透传（{len(msbt_extra_warnings)} 项，不阻断导出）：{preview}{suffix}"
        )
        warning_details.extend(msbt_extra_warnings)
    if msb.same_fs_entry(mod_a_root, mod_b_root):
        warnings.append("Mod A 与 Mod B 指向同一目录，所有差异项将按两侧一致处理。")
    if not a_files and not b_files:
        warnings.append("Mod A 与 Mod B 均未包含可合并的有效文件。")

    if terrain_preview_introduced:
        known_tids: set[str] | None = None
        a_tbin_key = next((k for k in a_files if k.lower() == "gamedata/terrain.bin"), None)
        b_tbin_key = next((k for k in b_files if k.lower() == "gamedata/terrain.bin"), None)
        for cand_p in (
            mm_inputs.find_vanilla_file(van_base, van_gd, "GameData/Terrain.bin", van_index=van_index),
            mm_inputs._mod_disk_path(mod_a_root, a_files, a_tbin_key) if a_tbin_key is not None else None,
            mm_inputs._mod_disk_path(mod_b_root, b_files, b_tbin_key) if b_tbin_key is not None else None,
        ):
            if cand_p is None or not cand_p.is_file():
                continue
            try:
                t_tbl = gb.read_bin(cand_p).table("地形属性")
            except Exception:
                continue
            if t_tbl is not None:
                if known_tids is None:
                    known_tids = set()
                known_tids.update(r.key for r in t_tbl.rows if r.key)
        if known_tids is not None:
            unk_entries = [
                (rel_p, loc_s, tid)
                for rel_p, loc_s, tid in terrain_preview_introduced
                if tid not in known_tids
            ]
            agg_warns, det_warns, by_file = _aggregate_unknown_tid_warnings(unk_entries, verb="引入了")
            warnings.extend(agg_warns)
            warning_details.extend(det_warns)
            for rel_p, f_warns in by_file.items():
                if rel_p in sorted_files:
                    sorted_files[rel_p].notes.extend(f_warns)

    # Track all vanilla terrain files in input digests when Terrain.bin is modified in this batch
    track_vanilla_terrains = any(k.lower() == "gamedata/terrain.bin" for k in sorted_files)
    vanilla_terrain_rels: list[str] = []
    vanilla_terrain_scan_errors: list[str] = []
    if track_vanilla_terrains:
        vanilla_terrain_scan_errors = van_index.terrain_scan_issues()
        for t_rel, t_path in van_index.iter_matching(mmt.is_terrain_rel_path):
            vanilla_terrain_rels.append(t_rel)
            if t_rel not in vanilla_files:
                try:
                    vanilla_files[t_rel] = mm_inputs._digest_file(t_path, t_rel)
                except OSError:
                    vanilla_files[t_rel] = FileDigest(
                        rel_path=t_rel, size=-1, sha256="__READ_ERROR__", disk_rel=t_rel
                    )

    # Track vanilla Dispos/*.bin when a definition file could delete vanilla entries (auto deletion or delete-vs-mod conflict)
    _dispos_def_lows = frozenset({
        "gamedata/item.bin",
        "gamedata/item_p0.bin",
        "gamedata/item_p1.bin",
        "gamedata/job.bin",
        "gamedata/skill.bin",
        "gamedata/skill_p0.bin",
        "gamedata/skill_p1.bin",
        "gamedata/person.bin",
        "gamedata/legion.bin",
    })
    track_vanilla_dispos = False
    for rel_k, fp_k in sorted_files.items():
        if rel_k.lower() not in _dispos_def_lows:
            continue
        for it in fp_k.items:
            if it.status in ("row_del_a", "row_del_b", "row_del_same"):
                track_vanilla_dispos = True
                break
            if isinstance(it.struct_meta, dict) and it.struct_meta.get("conflict_subtype") in ("del_a_mod_b", "mod_a_del_b"):
                track_vanilla_dispos = True
                break
        if track_vanilla_dispos:
            break

    vanilla_dispos_rels: list[str] = []
    vanilla_dispos_scan_errors: list[str] = []
    if track_vanilla_dispos:
        vanilla_dispos_scan_errors = van_index.dispos_scan_issues()
        for d_rel, d_path in van_index.iter_matching(_is_dispos_bin):
            vanilla_dispos_rels.append(d_rel)
            if d_rel not in vanilla_files:
                try:
                    vanilla_files[d_rel] = mm_inputs._digest_file(d_path, d_rel)
                except OSError:
                    vanilla_files[d_rel] = FileDigest(
                        rel_path=d_rel, size=-1, sha256="__READ_ERROR__", disk_rel=d_rel
                    )

    # Track absent companion bins ONLY when directly relevant to files in this batch (derived from unified ref registry)
    _comp_dep_map = _build_companion_dep_map()
    relevant_absent_companions: set[str] = set(icon_absent_companions)
    dispos_plan_rels = [rel_k for rel_k in sorted_files if mmd.is_dispos_rel_path(rel_k)]
    if dispos_plan_rels:
        anchor_disp_fp = sorted_files[dispos_plan_rels[0]]
        for comp_rel, req_tbls in mm_inputs._DISPOS_COMPANION_SPECS:
            vp_c, dep_err = mm_inputs._resolve_companion_vanilla_strict(van_base, van_gd, comp_rel)
            if dep_err is not None:
                vanilla_files[comp_rel] = FileDigest(
                    rel_path=comp_rel, size=-1, sha256="__READ_ERROR__", disk_rel=comp_rel
                )
                blk_c = _make_blocker_item(
                    anchor_disp_fp.rel_path,
                    f"核验 Dispos 引用依赖失败：{dep_err}",
                    row_key=Path(comp_rel).name,
                    seq=_next_seq(),
                )
                anchor_disp_fp.items.append(blk_c)
                anchor_disp_fp.blocker_count += 1
                anchor_disp_fp.strategy = "blocked"
                blockers_list.append(blk_c)
                all_items.append(blk_c)
            elif vp_c is not None:
                if comp_rel not in vanilla_files:
                    try:
                        vanilla_files[comp_rel] = mm_inputs._digest_file(vp_c, comp_rel)
                    except OSError as exc:
                        vanilla_files[comp_rel] = FileDigest(
                            rel_path=comp_rel, size=-1, sha256="__READ_ERROR__", disk_rel=comp_rel
                        )
                        blk_c = _make_blocker_item(
                            anchor_disp_fp.rel_path,
                            f"无法读取原版 Dispos 引用依赖 {comp_rel}：{exc}",
                            row_key=Path(comp_rel).name,
                            seq=_next_seq(),
                        )
                        anchor_disp_fp.items.append(blk_c)
                        anchor_disp_fp.blocker_count += 1
                        anchor_disp_fp.strategy = "blocked"
                        blockers_list.append(blk_c)
                        all_items.append(blk_c)
                        continue
                try:
                    c_bf = gb.read_bin(vp_c)
                except Exception as exc:
                    blk_c = _make_blocker_item(
                        anchor_disp_fp.rel_path,
                        f"原版 Dispos 引用依赖 {comp_rel} 无法解析：{exc}",
                        row_key=Path(comp_rel).name,
                        seq=_next_seq(),
                    )
                    anchor_disp_fp.items.append(blk_c)
                    anchor_disp_fp.blocker_count += 1
                    anchor_disp_fp.strategy = "blocked"
                    blockers_list.append(blk_c)
                    all_items.append(blk_c)
                else:
                    missing_tbls = [tn for tn in req_tbls if c_bf.table(tn) is None]
                    if missing_tbls:
                        blk_c = _make_blocker_item(
                            anchor_disp_fp.rel_path,
                            f"原版 Dispos 引用依赖 {comp_rel} 缺少必要定义表：{missing_tbls}",
                            row_key=Path(comp_rel).name,
                            seq=_next_seq(),
                        )
                        anchor_disp_fp.items.append(blk_c)
                        anchor_disp_fp.blocker_count += 1
                        anchor_disp_fp.strategy = "blocked"
                        blockers_list.append(blk_c)
                        all_items.append(blk_c)
            else:
                relevant_absent_companions.add(comp_rel)
    for rel_k in sorted_files:
        for dep in _comp_dep_map.get(rel_k.lower(), ()):
            if dep in absent_companion_candidates:
                relevant_absent_companions.add(dep)

    return MergePlan(
        vanilla_root=van_base,
        vanilla_gamedata=van_gd,
        mod_a_raw=mod_a_raw,
        mod_a_root=mod_a_root,
        mod_b_raw=mod_b_raw,
        mod_b_root=mod_b_root,
        romfs_root=romfs_path,
        mod_a_files=a_files,
        mod_b_files=b_files,
        vanilla_files=vanilla_files,
        files=sorted_files,
        unchanged_files=sorted(unchanged_files),
        items=all_items,
        conflicts=conflicts_map,
        blockers=blockers_list,
        baseline_notices=baseline_notices,
        baseline_version_verified=False,
        warnings=warnings,
        warning_details=warning_details,
        person_slot_remaps=slot_remaps,
        person_serial_context=person_serial_ctx,
        track_vanilla_terrains=track_vanilla_terrains,
        vanilla_terrain_rels=tuple(vanilla_terrain_rels),
        vanilla_terrain_scan_errors=tuple(vanilla_terrain_scan_errors),
        track_vanilla_dispos=track_vanilla_dispos,
        vanilla_dispos_rels=tuple(vanilla_dispos_rels),
        vanilla_dispos_scan_errors=tuple(vanilla_dispos_scan_errors),
        tracked_absent_companions=tuple(sorted(relevant_absent_companions)),
        tracked_absent_resources=tuple(sorted(absent_resources)),
        face_baseline_records=face_baseline_records,
        icon_baseline_records=icon_baseline_records,
        icon_job_pairs=icon_job_pairs,
        vanilla_raw=van_raw,
    )
