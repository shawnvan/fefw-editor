"""merge_adapters.py - Three-way merge & asset adapters for FEFW character mods.

Complements g0_plan.py (G0TP v3) with character-mod-specific adapters:
1. FNV-1 64/32-bit PID collision checks & Person serial slot (`通し番号`) allocation.
2. Extended three-way `.bin` table merge (`merge_bin_three_way`) supporting:
   - Middle insertions / non-prefix row orderings (AssetTable, Recall, Variable)
   - Anonymous / duplicate-key rows via content signatures (Costume, Ending, Situation, Reliance)
3. Coordinated `Person.bin` + `Reliance.bin` (`支援一覧` N x N matrix) merge adapter.
4. `SARC` + `BNTX` texture atlas parser & three-way merger (`Face*.arc.zst`, `Icon_Skill.arc.zst`)
   including `_STR`, `_DIC` (ResDic Patricia trie), `BRTD`, and `_RLT` relocation rebuild.
5. `UI/Face/<Name>/` Spine 4.1.x portrait validator & asset stager for Route B character mods.
"""
from __future__ import annotations

import collections
import copy
import difflib
import hashlib
import json
from pathlib import Path
import re
import struct
from typing import Any, Callable

import gamedata_bin as gb
import mod_merge_bin_structure as mmbs

try:
    import zstandard as _zstd
except ImportError:  # pragma: no cover - optional only in stripped environments
    _zstd = None


FNV1_64_OFFSET = 0xCBF29CE484222325
FNV1_64_PRIME = 0x100000001B3

# Safe vanilla gaps in Person.通し番号 (1..75 lacks 42..49; 76..99 are unused before 100..105)
PREFERRED_SERIAL_SLOTS: tuple[int, ...] = (
    *range(42, 50),
    *range(76, 100),
    *range(106, 255),
)


def fnv1_64(text: str) -> int:
    """Compute FEFW's 64-bit FNV-1 hash (multiply-then-xor) over UTF-8 text."""
    h = FNV1_64_OFFSET
    for b in text.encode("utf-8"):
        h = ((h * FNV1_64_PRIME) & 0xFFFFFFFFFFFFFFFF) ^ b
    return h


def check_pid_hash_collisions(
    person_bf: gb.BinFile,
    candidate_pid: str,
    *,
    ignore_pid: str | None = None,
    require_ascii: bool = True,
) -> list[str]:
    """Return human-readable collision errors if candidate_pid is invalid or collides in FNV-1 hash."""
    if not candidate_pid or not candidate_pid.startswith("PID_"):
        return ["角色 PID 必须以 'PID_' 开头且非空"]
    if require_ascii:
        if not re.fullmatch(r"PID_[A-Za-z0-9_-]+", candidate_pid):
            return [
                f"新建角色 PID 仅支持 ASCII 字母、数字、下划线和连字符（MSBT 标签需为 ASCII 编码）: {candidate_pid!r}"
            ]
    elif not re.fullmatch(r"PID_[A-Za-z0-9_\u3000-\u9FFF\uFF00-\uFFEF-]+", candidate_pid):
        return [f"PID 含有不支持的控制字符或空白: {candidate_pid!r}"]
    tbl = person_bf.table("個人")
    if tbl is None:
        return ["Person.bin 缺少 '個人' 表"]
    cand64 = fnv1_64(candidate_pid)
    cand32 = cand64 & 0xFFFFFFFF
    errs: list[str] = []
    for r in tbl.rows:
        if not r.key or r.key == ignore_pid:
            continue
        if r.key == candidate_pid:
            errs.append(f"PID 已存在: {candidate_pid}")
            continue
        h64 = fnv1_64(r.key)
        if h64 == cand64:
            errs.append(f"PID 64 位 FNV-1 哈希冲突: {candidate_pid} == {r.key}")
        elif (h64 & 0xFFFFFFFF) == cand32:
            errs.append(f"PID 低 32 位存档哈希冲突 (0x{cand32:08X}): {candidate_pid} vs {r.key}")
    return errs


def available_serial_slots(person_bf: gb.BinFile) -> list[int]:
    """Return unused Person.通し番号 slots ordered by vanilla safety."""
    tbl = person_bf.table("個人")
    used = {int(r.values.get("通し番号", 0)) for r in tbl.rows} if tbl is not None else set()
    return [s for s in PREFERRED_SERIAL_SLOTS if s not in used]


# ---------------------------------------------------------------------------
# Extended Three-Way GameData/*.bin Adapter (Middle Inserts + Anonymous Rows)
# ---------------------------------------------------------------------------

def _norm_json(val: Any) -> Any:
    if isinstance(val, float):
        return round(val, 6)
    if isinstance(val, list):
        return [_norm_json(x) for x in val]
    if isinstance(val, dict):
        return {k: _norm_json(v) for k, v in val.items()}
    return val


def _row_content_sig(row: gb.Row) -> str:
    payload = {
        "key": row.key,
        "kind_flag": row.kind_flag,
        "sub_flag": row.sub_flag,
        "values": _norm_json(row.values),
    }
    blob = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def _is_named_unique(rows: list[gb.Row], group_name: str = "") -> dict[str, int]:
    return {
        k: c
        for k, c in collections.Counter(
            r.key for r in rows if r.key and r.key != ">" and r.key != group_name
        ).items()
    }


def _row_identity(
    row: gb.Row,
    *,
    table_name: str = "",
    group_name: str = "",
    allowed_shop_ers: set[int] | None = None,
) -> tuple[str, str] | None:
    if table_name == "成長リスト" and "カテゴリ" in row.values:
        return ("cat", str(row.values.get("カテゴリ")))
    if table_name == "店" and allowed_shop_ers is not None and row.excel_row in allowed_shop_ers:
        return ("shop_er", str(row.excel_row))
    if row.key and row.key != ">" and row.key != group_name:
        return ("key", row.key)
    return None


def _format_row_identity(ident: tuple[str, str]) -> str:
    kind, val = ident
    if kind == "cat":
        return f"カテゴリ={val}"
    if kind == "shop_er":
        return f"excel_row={val}"
    return val


def _row_identity_counts(
    rows: list[gb.Row],
    *,
    table_name: str = "",
    group_name: str = "",
    allowed_shop_ers: set[int] | None = None,
) -> dict[tuple[str, str], int]:
    counts: dict[tuple[str, str], int] = collections.Counter()
    for r in rows:
        ident = _row_identity(
            r,
            table_name=table_name,
            group_name=group_name,
            allowed_shop_ers=allowed_shop_ers,
        )
        if ident is not None:
            counts[ident] += 1
    return counts


def _shop_safe_excel_rows(
    group_name: str,
    base_rows: list[gb.Row],
    inc_rows: list[gb.Row],
    ours_rows: list[gb.Row],
    conflicts: list[dict[str, Any]] | None = None,
    *,
    reused_elsewhere_inc: set[int] = frozenset(),
    reused_elsewhere_ours: set[int] = frozenset(),
) -> set[int]:
    """Identify baseline `店` rows whose unique, un-reused `excel_row` supports 3-way merge."""
    b_counts = collections.Counter(r.excel_row for r in base_rows if r.excel_row > 0)
    i_counts = collections.Counter(r.excel_row for r in inc_rows if r.excel_row > 0)
    o_counts = collections.Counter(r.excel_row for r in ours_rows if r.excel_row > 0)

    b_by_er = {r.excel_row: r for r in base_rows if r.excel_row > 0 and b_counts[r.excel_row] == 1}
    i_by_er = {r.excel_row: r for r in inc_rows if r.excel_row > 0 and i_counts[r.excel_row] == 1}
    o_by_er = {r.excel_row: r for r in ours_rows if r.excel_row > 0 and o_counts[r.excel_row] == 1}

    safe_ers: set[int] = set()
    for er, b_cnt in sorted(b_counts.items()):
        if b_cnt > 1:
            b_sigs = sorted(_row_content_sig(r) for r in base_rows if r.excel_row == er)
            i_sigs = sorted(_row_content_sig(r) for r in inc_rows if r.excel_row == er)
            o_sigs = sorted(_row_content_sig(r) for r in ours_rows if r.excel_row == er)
            if conflicts is not None and i_sigs != b_sigs and o_sigs != b_sigs:
                conflicts.append({
                    "table": "店",
                    "group": group_name,
                    "row": f"excel_row={er}",
                    "reason": f"ambiguous duplicate baseline excel_row={er} in 店",
                })
            continue

        if i_counts[er] > 1 or o_counts[er] > 1:
            if conflicts is not None:
                conflicts.append({
                    "table": "店",
                    "group": group_name,
                    "row": f"excel_row={er}",
                    "reason": f"ambiguous duplicate excel_row={er} in 店",
                })
            continue

        b_row = b_by_er[er]
        i_row = i_by_er.get(er)
        o_row = o_by_er.get(er)
        i_touched = (i_row is None) or (_row_content_sig(i_row) != _row_content_sig(b_row))
        o_touched = (o_row is None) or (_row_content_sig(o_row) != _row_content_sig(b_row))

        if (i_row is None and er in reused_elsewhere_inc and o_touched) or (
            o_row is None and er in reused_elsewhere_ours and i_touched
        ):
            if conflicts is not None:
                conflicts.append({
                    "table": "店",
                    "group": group_name,
                    "row": f"excel_row={er}",
                    "reason": f"reused excel_row={er} across 店 groups",
                })
            continue

        i_item_diff = i_row is not None and (
            _norm_json(i_row.values.get("アイテム")) != _norm_json(b_row.values.get("アイテム"))
            or i_row.key != b_row.key
        )
        o_item_diff = o_row is not None and (
            _norm_json(o_row.values.get("アイテム")) != _norm_json(b_row.values.get("アイテム"))
            or o_row.key != b_row.key
        )
        if (i_item_diff and o_touched) or (o_item_diff and i_touched):
            if conflicts is not None:
                conflicts.append({
                    "table": "店",
                    "group": group_name,
                    "row": f"excel_row={er}",
                    "reason": f"ambiguous or reused shop row for excel_row={er}",
                })
            continue

        safe_ers.add(er)

    return safe_ers


def _align_rows(
    base_rows: list[gb.Row],
    target_rows: list[gb.Row],
    *,
    table_name: str = "",
    group_name: str = "",
    allowed_shop_ers: set[int] | None = None,
) -> list[tuple[int, int]]:
    """Align base_rows -> target_rows returning matched (base_idx, target_idx) pairs.

    Uses unique key (or `カテゴリ` for `成長リスト`, or verified `excel_row` for `店`)
    exact matches first, then SequenceMatcher over row tokens for remaining rows.
    """
    b_counts = _row_identity_counts(
        base_rows, table_name=table_name, group_name=group_name, allowed_shop_ers=allowed_shop_ers,
    )
    t_counts = _row_identity_counts(
        target_rows, table_name=table_name, group_name=group_name, allowed_shop_ers=allowed_shop_ers,
    )
    b_tokens: list[str] = []
    t_tokens: list[str] = []
    for r in base_rows:
        ident = _row_identity(
            r, table_name=table_name, group_name=group_name, allowed_shop_ers=allowed_shop_ers,
        )
        if ident is not None and b_counts.get(ident, 0) == 1 and t_counts.get(ident, 0) == 1:
            b_tokens.append(f"{ident[0]}:{ident[1]}")
        else:
            b_tokens.append("H:" + _row_content_sig(r))
    for r in target_rows:
        ident = _row_identity(
            r, table_name=table_name, group_name=group_name, allowed_shop_ers=allowed_shop_ers,
        )
        if ident is not None and b_counts.get(ident, 0) == 1 and t_counts.get(ident, 0) == 1:
            t_tokens.append(f"{ident[0]}:{ident[1]}")
        else:
            t_tokens.append("H:" + _row_content_sig(r))

    sm = difflib.SequenceMatcher(None, b_tokens, t_tokens, autojunk=False)
    matches: list[tuple[int, int]] = []
    matched_b: set[int] = set()
    matched_t: set[int] = set()
    for b_i, t_i, size in sm.get_matching_blocks():
        for k in range(size):
            matches.append((b_i + k, t_i + k))
            matched_b.add(b_i + k)
            matched_t.add(t_i + k)

    # Second pass: match remaining unique-identity rows even if moved out of sequence
    t_by_unique_ident = {
        ident: idx
        for idx, r in enumerate(target_rows)
        if idx not in matched_t
        for ident in (
            _row_identity(
                r, table_name=table_name, group_name=group_name, allowed_shop_ers=allowed_shop_ers,
            ),
        )
        if ident is not None and t_counts.get(ident, 0) == 1
    }
    for b_i, r in enumerate(base_rows):
        if b_i in matched_b:
            continue
        ident = _row_identity(
            r, table_name=table_name, group_name=group_name, allowed_shop_ers=allowed_shop_ers,
        )
        if ident is None or b_counts.get(ident, 0) != 1:
            continue
        t_i = t_by_unique_ident.get(ident)
        if t_i is not None and t_i not in matched_t:
            matches.append((b_i, t_i))
            matched_b.add(b_i)
            matched_t.add(t_i)

    matches.sort(key=lambda pair: pair[0])
    return matches


def _merge_positional_rows_three_way(
    table_name: str,
    group_name: str,
    base_rows: list[gb.Row],
    inc_rows: list[gb.Row],
    ours_rows: list[gb.Row],
    conflicts: list[dict[str, Any]],
    *,
    conflict_resolver: Callable[[dict[str, Any]], str | None] | None = None,
    events: list[dict[str, Any]] | None = None,
    field_types: dict[str, str] | None = None,
) -> list[gb.Row]:
    """Positional stage-index 3-way merge for fixed-stage grouped tables like `支援効果`."""
    if len(base_rows) != len(inc_rows) or len(base_rows) != len(ours_rows):
        conflicts.append({
            "table": table_name,
            "group": group_name,
            "row": group_name,
            "resolvable": False,
            "reason": (
                f"fixed-stage row count mismatch: base={len(base_rows)}, "
                f"incoming={len(inc_rows)}, ours={len(ours_rows)}"
            ),
        })
        return [copy.deepcopy(r) for r in inc_rows]

    out_rows: list[gb.Row] = []
    for ri in range(len(base_rows)):
        br, ir, or_ = base_rows[ri], inc_rows[ri], ours_rows[ri]
        merged = copy.deepcopy(ir)
        row_label = f"{group_name}[Lv{ri}]"
        row_id = f"stage:{ri}"
        all_fields = list(dict.fromkeys([*br.values.keys(), *ir.values.keys(), *or_.values.keys()]))
        for fn in all_fields:
            bv = br.values.get(fn)
            iv = ir.values.get(fn)
            ov = or_.values.get(fn)
            bn, in_, on = _norm_json(bv), _norm_json(iv), _norm_json(ov)
            if in_ == bn and on == bn:
                continue
            if on == bn:
                if events is not None:
                    events.append({
                        "table": table_name,
                        "group": group_name,
                        "row": row_label,
                        "row_id": row_id,
                        "field": fn,
                        "base": bv,
                        "incoming": iv,
                        "ours": ov,
                        "result": iv,
                        "status": "auto_a",
                    })
                continue
            if in_ == bn:
                merged.values[fn] = copy.deepcopy(ov)
                if events is not None:
                    events.append({
                        "table": table_name,
                        "group": group_name,
                        "row": row_label,
                        "row_id": row_id,
                        "field": fn,
                        "base": bv,
                        "incoming": iv,
                        "ours": ov,
                        "result": ov,
                        "status": "auto_b",
                    })
            elif in_ == on:
                merged.values[fn] = copy.deepcopy(ov)
                if events is not None:
                    events.append({
                        "table": table_name,
                        "group": group_name,
                        "row": row_label,
                        "row_id": row_id,
                        "field": fn,
                        "base": bv,
                        "incoming": iv,
                        "ours": ov,
                        "result": ov,
                        "status": "auto_same",
                    })
            else:
                cdict = {
                    "table": table_name,
                    "group": group_name,
                    "row": row_label,
                    "row_id": row_id,
                    "field": fn,
                    "field_type": (field_types or {}).get(fn, ""),
                    "identity_anchor": {
                        "kind": "stage",
                        "stage_index": ri,
                        "stage_count": len(base_rows),
                        "base_stage_count": len(base_rows),
                        "a_stage_count": len(inc_rows),
                        "b_stage_count": len(ours_rows),
                        "base_key": br.key,
                        "a_key": ir.key,
                        "b_key": or_.key,
                        "reliable": (
                            table_name == "支援効果"
                            and len(base_rows) == len(inc_rows) == len(ours_rows)
                            and len(base_rows) > 0
                        ),
                    },
                    "base": bv,
                    "incoming": iv,
                    "ours": ov,
                    "reason": "both sides modified same field",
                    "resolvable": True,
                }
                if conflict_resolver is not None:
                    choice = conflict_resolver(cdict)
                    if choice == "A":
                        merged.values[fn] = copy.deepcopy(iv)
                    elif choice == "B":
                        merged.values[fn] = copy.deepcopy(ov)
                    elif choice == "BASE":
                        merged.values[fn] = copy.deepcopy(bv)
                    else:
                        conflicts.append(cdict)
                else:
                    conflicts.append(cdict)
        merged.idx = ri
        out_rows.append(merged)
    return out_rows


def _merge_row_list_three_way(
    table_name: str,
    group_name: str,
    base_rows: list[gb.Row],
    inc_rows: list[gb.Row],
    ours_rows: list[gb.Row],
    conflicts: list[dict[str, Any]],
    *,
    reused_elsewhere_inc: set[int] = frozenset(),
    reused_elsewhere_ours: set[int] = frozenset(),
    conflict_resolver: Callable[[dict[str, Any]], str | None] | None = None,
    events: list[dict[str, Any]] | None = None,
    strict_identity: bool = False,
    field_types: dict[str, str] | None = None,
) -> list[gb.Row]:
    allowed_shop_ers: set[int] | None = None
    if table_name == "店":
        allowed_shop_ers = _shop_safe_excel_rows(
            group_name,
            base_rows,
            inc_rows,
            ours_rows,
            conflicts,
            reused_elsewhere_inc=reused_elsewhere_inc,
            reused_elsewhere_ours=reused_elsewhere_ours,
        )

    inc_id_counts = _row_identity_counts(
        inc_rows, table_name=table_name, group_name=group_name, allowed_shop_ers=allowed_shop_ers,
    )
    ours_id_counts = _row_identity_counts(
        ours_rows, table_name=table_name, group_name=group_name, allowed_shop_ers=allowed_shop_ers,
    )
    base_id_counts = _row_identity_counts(
        base_rows, table_name=table_name, group_name=group_name, allowed_shop_ers=allowed_shop_ers,
    )

    if table_name == "成長リスト":
        for side_lbl, counts in (("incoming", inc_id_counts), ("ours", ours_id_counts), ("base", base_id_counts)):
            for ident, cnt in counts.items():
                if ident[0] == "cat" and cnt > 1:
                    conflicts.append({
                        "table": table_name,
                        "group": group_name,
                        "row": _format_row_identity(ident),
                        "resolvable": False,
                        "reason": f"duplicate カテゴリ in 成長リスト ({side_lbl})",
                    })

    inc_matches = _align_rows(
        base_rows, inc_rows, table_name=table_name, group_name=group_name, allowed_shop_ers=allowed_shop_ers,
    )
    ours_matches = _align_rows(
        base_rows, ours_rows, table_name=table_name, group_name=group_name, allowed_shop_ers=allowed_shop_ers,
    )

    b2i = {b_i: i_i for b_i, i_i in inc_matches}
    b2o = {b_i: o_i for b_i, o_i in ours_matches}
    matched_i = {i_i for _, i_i in inc_matches}
    matched_o = {o_i for _, o_i in ours_matches}

    if strict_identity:
        # Detect ambiguous concurrent edits on anonymous rows or duplicate-key rows
        base_anon_sigs = [
            _row_content_sig(r)
            for r in base_rows
            if _row_identity(r, table_name=table_name, group_name=group_name, allowed_shop_ers=allowed_shop_ers) is None
        ]
        inc_anon_sigs = [
            _row_content_sig(r)
            for r in inc_rows
            if _row_identity(r, table_name=table_name, group_name=group_name, allowed_shop_ers=allowed_shop_ers) is None
        ]
        ours_anon_sigs = [
            _row_content_sig(r)
            for r in ours_rows
            if _row_identity(r, table_name=table_name, group_name=group_name, allowed_shop_ers=allowed_shop_ers) is None
        ]
        if inc_anon_sigs != base_anon_sigs and ours_anon_sigs != base_anon_sigs:
            unmatched_base_anon = any(
                (b_i not in b2i or b_i not in b2o)
                for b_i, r in enumerate(base_rows)
                if _row_identity(r, table_name=table_name, group_name=group_name, allowed_shop_ers=allowed_shop_ers)
                is None
            )
            if unmatched_base_anon:
                conflicts.append({
                    "table": table_name,
                    "group": group_name,
                    "row": group_name or table_name,
                    "resolvable": False,
                    "reason": "ambiguous row identity: anonymous rows modified or removed on both sides",
                })

        all_idents = set(base_id_counts) | set(inc_id_counts) | set(ours_id_counts)
        for ident in sorted(all_idents):
            if base_id_counts.get(ident, 0) <= 1 and inc_id_counts.get(ident, 0) <= 1 and ours_id_counts.get(ident, 0) <= 1:
                continue
            b_sub = [_row_content_sig(r) for r in base_rows if _row_identity(r, table_name=table_name, group_name=group_name, allowed_shop_ers=allowed_shop_ers) == ident]
            i_sub = [_row_content_sig(r) for r in inc_rows if _row_identity(r, table_name=table_name, group_name=group_name, allowed_shop_ers=allowed_shop_ers) == ident]
            o_sub = [_row_content_sig(r) for r in ours_rows if _row_identity(r, table_name=table_name, group_name=group_name, allowed_shop_ers=allowed_shop_ers) == ident]
            if (i_sub != b_sub and o_sub != b_sub and i_sub != o_sub) or (
                base_id_counts.get(ident, 0) <= 1 and (inc_id_counts.get(ident, 0) > 1 or ours_id_counts.get(ident, 0) > 1)
                and (i_sub != b_sub and o_sub != b_sub)
            ):
                conflicts.append({
                    "table": table_name,
                    "group": group_name,
                    "row": _format_row_identity(ident),
                    "resolvable": False,
                    "reason": f"ambiguous duplicate row identity ({_format_row_identity(ident)}) modified on both sides",
                })

    # Group unmatched insertions in ours by the base index they precede (or len(base_rows) for tail)
    ours_inserts_before: dict[int, list[gb.Row]] = collections.defaultdict(list)
    o_cursor = 0
    for b_i, o_i in sorted(ours_matches, key=lambda pair: pair[1]):
        while o_cursor < o_i:
            if o_cursor not in matched_o:
                ours_inserts_before[b_i].append(ours_rows[o_cursor])
            o_cursor += 1
        o_cursor = max(o_cursor, o_i + 1)
    while o_cursor < len(ours_rows):
        if o_cursor not in matched_o:
            ours_inserts_before[len(base_rows)].append(ours_rows[o_cursor])
        o_cursor += 1

    # Also locate incoming unmatched rows and map them before their next matched base anchor
    inc_inserts_before: dict[int, list[gb.Row]] = collections.defaultdict(list)
    i_cursor = 0
    for b_i, i_i in sorted(inc_matches, key=lambda pair: pair[1]):
        while i_cursor < i_i:
            if i_cursor not in matched_i:
                inc_inserts_before[b_i].append(inc_rows[i_cursor])
            i_cursor += 1
        i_cursor = max(i_cursor, i_i + 1)
    while i_cursor < len(inc_rows):
        if i_cursor not in matched_i:
            inc_inserts_before[len(base_rows)].append(inc_rows[i_cursor])
        i_cursor += 1

    inc_unique_ids = {
        ident for ident, c in inc_id_counts.items()
        if c == 1 and base_id_counts.get(ident, 0) <= 1 and ours_id_counts.get(ident, 0) <= 1
    }
    inc_sig_counts = collections.Counter(_row_content_sig(r) for r in inc_rows)
    base_sig_counts = collections.Counter(_row_content_sig(r) for r in base_rows)
    ours_extra_sigs = collections.Counter(_row_content_sig(r) for rows_l in ours_inserts_before.values() for r in rows_l)
    both_same_unique_ids: set[tuple[str, str]] = set()
    if events is not None:
        ours_unmatched_by_ident = {
            ident: r
            for rows_l in ours_inserts_before.values()
            for r in rows_l
            for ident in (_row_identity(r, table_name=table_name, group_name=group_name, allowed_shop_ers=allowed_shop_ers),)
            if ident is not None and ours_id_counts.get(ident, 0) == 1
        }
        for rows_l in inc_inserts_before.values():
            for r in rows_l:
                ident = _row_identity(r, table_name=table_name, group_name=group_name, allowed_shop_ers=allowed_shop_ers)
                if ident is not None and ident in inc_unique_ids and ident in ours_unmatched_by_ident:
                    if _row_content_sig(r) == _row_content_sig(ours_unmatched_by_ident[ident]):
                        both_same_unique_ids.add(ident)

    def _emit_row_event(row: gb.Row, status: str, *, base_idx: int | None = None) -> None:
        if events is None:
            return
        ident = _row_identity(row, table_name=table_name, group_name=group_name, allowed_shop_ers=allowed_shop_ers)
        row_lbl = _format_row_identity(ident) if ident is not None else (row.key or (f"#{base_idx}" if base_idx is not None else "(匿名行)"))
        row_id = f"{ident[0]}:{ident[1]}" if ident is not None else (f"idx:{base_idx}" if base_idx is not None else f"anon:{_row_content_sig(row)[:12]}")
        if status.startswith("row_add"):
            base_v = "（无）"
            a_v = "新增行" if status in ("row_add_a", "row_add_same") else "（无）"
            b_v = "新增行" if status in ("row_add_b", "row_add_same") else "（无）"
            res_v = "保留新增行"
        else:
            base_v = "原版行"
            a_v = "已删除" if status in ("row_del_a", "row_del_same") else "未改动"
            b_v = "已删除" if status in ("row_del_b", "row_del_same") else "未改动"
            res_v = "删除行"
        events.append({
            "table": table_name,
            "group": group_name,
            "row": row_lbl,
            "row_id": row_id,
            "field": "",
            "base": base_v,
            "incoming": a_v,
            "ours": b_v,
            "result": res_v,
            "status": status,
        })

    def _dedup_and_clone_ours_insert(row: gb.Row) -> gb.Row | None:
        ident = _row_identity(
            row, table_name=table_name, group_name=group_name, allowed_shop_ers=allowed_shop_ers,
        )
        is_unique = (
            ident is not None
            and ours_id_counts.get(ident, 0) == 1
            and inc_id_counts.get(ident, 0) <= 1
            and base_id_counts.get(ident, 0) <= 1
        )
        if is_unique and ident in inc_unique_ids:
            # Same unique record already added/present in incoming -> skip duplicate or flag conflict
            inc_row = next(
                (r for r in inc_rows if _row_identity(r, table_name=table_name, group_name=group_name, allowed_shop_ers=allowed_shop_ers) == ident),
                None,
            )
            if inc_row is not None and _row_content_sig(inc_row) != _row_content_sig(row):
                conflicts.append({
                    "table": table_name,
                    "group": group_name,
                    "row": _format_row_identity(ident),
                    "resolvable": False,
                    "reason": "both mods added same key with different contents",
                })
            return None
        sig = _row_content_sig(row)
        # If incoming already contains an extra identical anonymous/non-unique row beyond base, deduplicate
        if (not is_unique) and inc_sig_counts[sig] > base_sig_counts[sig]:
            inc_sig_counts[sig] -= 1
            return None
        if is_unique and ident is not None:
            inc_unique_ids.add(ident)
        _emit_row_event(row, "row_add_b")
        return copy.deepcopy(row)

    def _clone_inc_insert(row: gb.Row) -> gb.Row:
        if events is not None:
            ident = _row_identity(row, table_name=table_name, group_name=group_name, allowed_shop_ers=allowed_shop_ers)
            if ident is not None and ident in both_same_unique_ids:
                _emit_row_event(row, "row_add_same")
            else:
                sig = _row_content_sig(row)
                if ident is None and ours_extra_sigs[sig] > 0:
                    ours_extra_sigs[sig] -= 1
                    _emit_row_event(row, "row_add_same")
                else:
                    _emit_row_event(row, "row_add_a")
        return copy.deepcopy(row)

    out: list[gb.Row] = []
    for b_i, b_row in enumerate(base_rows):
        for r in inc_inserts_before.get(b_i, ()):
            out.append(_clone_inc_insert(r))
        for r in ours_inserts_before.get(b_i, ()):
            cloned = _dedup_and_clone_ours_insert(r)
            if cloned is not None:
                out.append(cloned)

        i_i = b2i.get(b_i)
        o_i = b2o.get(b_i)
        if i_i is None and o_i is None:
            _emit_row_event(b_row, "row_del_same", base_idx=b_i)
            continue  # deleted in both
        if i_i is None:
            # Deleted in incoming; keep only if ours modified it (record conflict)
            o_row = ours_rows[o_i]
            if _norm_json(o_row.values) != _norm_json(b_row.values):
                conflicts.append({
                    "table": table_name,
                    "group": group_name,
                    "row": b_row.key or f"#{b_i}",
                    "resolvable": False,
                    "reason": "deleted in incoming, modified in ours",
                })
            else:
                _emit_row_event(b_row, "row_del_a", base_idx=b_i)
            continue
        if o_i is None:
            # Deleted in ours; drop unless incoming modified it
            i_row = inc_rows[i_i]
            if _norm_json(i_row.values) != _norm_json(b_row.values):
                conflicts.append({
                    "table": table_name,
                    "group": group_name,
                    "row": b_row.key or f"#{b_i}",
                    "resolvable": False,
                    "reason": "modified in incoming, deleted in ours",
                })
                out.append(copy.deepcopy(i_row))
            else:
                _emit_row_event(b_row, "row_del_b", base_idx=b_i)
            continue

        # Present in base, incoming, and ours -> field-level 3-way merge
        i_row = inc_rows[i_i]
        o_row = ours_rows[o_i]
        merged = copy.deepcopy(i_row)
        b_ident = _row_identity(
            b_row, table_name=table_name, group_name=group_name, allowed_shop_ers=allowed_shop_ers,
        )
        unique_ident = (
            b_ident
            if (
                b_ident is not None
                and base_id_counts.get(b_ident, 0) == 1
                and inc_id_counts.get(b_ident, 0) == 1
                and ours_id_counts.get(b_ident, 0) == 1
            )
            else None
        )
        row_lbl = _format_row_identity(unique_ident) if unique_ident is not None else (b_row.key or f"#{b_i}")
        row_id = f"{unique_ident[0]}:{unique_ident[1]}" if unique_ident is not None else f"idx:{b_i}"
        for fname in b_row.values:
            raw_bv = b_row.values.get(fname)
            raw_iv = i_row.values.get(fname)
            raw_ov = o_row.values.get(fname)
            bv = _norm_json(raw_bv)
            iv = _norm_json(raw_iv)
            ov = _norm_json(raw_ov)
            if iv == bv and ov == bv:
                continue
            if ov == bv:
                if events is not None:
                    events.append({
                        "table": table_name,
                        "group": group_name,
                        "row": row_lbl,
                        "row_id": row_id,
                        "field": fname,
                        "base": raw_bv,
                        "incoming": raw_iv,
                        "ours": raw_ov,
                        "result": raw_iv,
                        "status": "auto_a",
                    })
                continue
            if ov == iv:
                if events is not None:
                    events.append({
                        "table": table_name,
                        "group": group_name,
                        "row": row_lbl,
                        "row_id": row_id,
                        "field": fname,
                        "base": raw_bv,
                        "incoming": raw_iv,
                        "ours": raw_ov,
                        "result": raw_iv,
                        "status": "auto_same",
                    })
                continue
            if iv == bv:
                merged.values[fname] = copy.deepcopy(raw_ov)
                if events is not None:
                    events.append({
                        "table": table_name,
                        "group": group_name,
                        "row": row_lbl,
                        "row_id": row_id,
                        "field": fname,
                        "base": raw_bv,
                        "incoming": raw_iv,
                        "ours": raw_ov,
                        "result": raw_ov,
                        "status": "auto_b",
                    })
            else:
                if strict_identity and unique_ident is None:
                    conflicts.append({
                        "table": table_name,
                        "group": group_name,
                        "row": row_lbl,
                        "row_id": row_id,
                        "field": fname,
                        "base": raw_bv,
                        "incoming": raw_iv,
                        "ours": raw_ov,
                        "resolvable": False,
                        "reason": "ambiguous row identity for field conflict",
                    })
                else:
                    if unique_ident is None:
                        id_anchor: dict[str, Any] = {
                            "kind": "positional",
                            "reliable": False,
                            "note": "位置型行索引身份无法证明与历史对象一致，需人工确认",
                        }
                    elif unique_ident[0] == "shop_er":
                        b_item = b_row.values.get("アイテム")
                        i_item = i_row.values.get("アイテム")
                        o_item = o_row.values.get("アイテム")
                        shop_ok = (
                            bool(b_item)
                            and fname != "アイテム"
                            and _norm_json(b_item) == _norm_json(i_item) == _norm_json(o_item)
                            and b_row.key == i_row.key == o_row.key
                        )
                        id_anchor = {
                            "kind": "shop_er",
                            "excel_row": int(b_row.excel_row),
                            "base_key": b_row.key,
                            "base_item": b_item,
                            "a_key": i_row.key,
                            "a_item": i_item,
                            "b_key": o_row.key,
                            "b_item": o_item,
                            "reliable": shop_ok,
                            "note": "" if shop_ok else "商店行号身份缺少一致的道具锚点，无法证明与历史行同一对象",
                        }
                    else:
                        id_anchor = {"kind": unique_ident[0], "reliable": True}
                    cdict = {
                        "table": table_name,
                        "group": group_name,
                        "row": row_lbl,
                        "row_id": row_id,
                        "field": fname,
                        "field_type": (field_types or {}).get(fname, ""),
                        "identity_anchor": id_anchor,
                        "base": raw_bv,
                        "incoming": raw_iv,
                        "ours": raw_ov,
                        "resolvable": unique_ident is not None or not strict_identity,
                        "reason": "both mods modified same field differently",
                    }
                    if conflict_resolver is not None and cdict["resolvable"]:
                        choice = conflict_resolver(cdict)
                        if choice == "A":
                            merged.values[fname] = copy.deepcopy(raw_iv)
                        elif choice == "B":
                            merged.values[fname] = copy.deepcopy(raw_ov)
                        elif choice == "BASE":
                            merged.values[fname] = copy.deepcopy(raw_bv)
                        else:
                            conflicts.append(cdict)
                    else:
                        conflicts.append(cdict)
        out.append(merged)

    for r in inc_inserts_before.get(len(base_rows), ()):
        out.append(_clone_inc_insert(r))
    for r in ours_inserts_before.get(len(base_rows), ()):
        cloned = _dedup_and_clone_ours_insert(r)
        if cloned is not None:
            out.append(cloned)

    for idx, r in enumerate(out):
        r.idx = idx
    return out


def validate_growth_list_categories(bf: gb.BinFile) -> list[dict[str, Any]]:
    """Return conflict dicts for any `成長リスト` group containing duplicate `カテゴリ` values."""
    tbl = bf.table("成長リスト")
    if tbl is None:
        return []
    dups: list[dict[str, Any]] = []
    for g in tbl.groups:
        seen_cats: dict[Any, int] = collections.Counter(
            r.values.get("カテゴリ") for r in g.rows if "カテゴリ" in r.values
        )
        for cat, cnt in sorted(seen_cats.items(), key=lambda kv: str(kv[0])):
            if cnt > 1:
                dups.append({
                    "table": tbl.name,
                    "group": g.name,
                    "row": f"カテゴリ={cat}",
                    "count": cnt,
                    "reason": f"duplicate カテゴリ in 成長リスト group {g.name} ({cnt} rows)",
                })
    return dups


def _table_schema_sig(t: gb.Table) -> tuple[int, list[tuple[str, str]]]:
    """Return canonical structural signature `(kind, [(unique_name, ftype), ...])` for a table."""
    return (t.kind, [(f.unique_name, f.ftype) for f in t.fields])


def _merge_tables_three_way(
    base_bf: gb.BinFile,
    inc_bf: gb.BinFile,
    ours_bf: gb.BinFile,
    out_bf: gb.BinFile,
    conflicts: list[dict[str, Any]],
    *,
    skip_tables: frozenset[str] = frozenset(),
    conflict_resolver: Callable[[dict[str, Any]], str | None] | None = None,
    events: list[dict[str, Any]] | None = None,
    strict_identity: bool = False,
    reject_new_tables: bool = False,
    enable_structural_conflicts: bool = False,
    rel_path: str = "",
    format_field_fn: Callable[[str], str] | None = None,
    a_file_present: bool = True,
    b_file_present: bool = True,
    pre_blocked_row_keys: dict[str, dict[str, str]] | None = None,
    struct_summary_out: dict[str, Any] | None = None,
) -> int:
    """Shared three-way table schema validator and merger for regular `.bin` and `Reliance.bin` sub-tables."""
    base_map = {t.name: t for t in base_bf.tables}
    inc_map = {t.name: t for t in inc_bf.tables}
    ours_map = {t.name: t for t in ours_bf.tables}
    added_rows = 0

    if strict_identity:
        for side_lbl, bf_side, tmap in (("原版", base_bf, base_map), ("Mod A", inc_bf, inc_map), ("Mod B", ours_bf, ours_map)):
            if len(bf_side.tables) != len(tmap):
                conflicts.append({
                    "table": "",
                    "group": "",
                    "row": "",
                    "resolvable": False,
                    "reason": f"{side_lbl} 存在重复的数据表名（表结构不兼容）",
                })
        # Check for tables removed from base on either side
        for bname in base_map:
            if bname in skip_tables:
                continue
            in_i = bname in inc_map
            in_o = bname in ours_map
            if not in_i or not in_o:
                missing_sides = "Mod A 与 Mod B" if (not in_i and not in_o) else ("Mod A" if not in_i else "Mod B")
                conflicts.append({
                    "table": bname,
                    "group": "",
                    "row": bname,
                    "resolvable": False,
                    "reason": f"table {bname} missing from {missing_sides} (incompatible schema)",
                })

    for tbl in out_bf.tables:
        if tbl.name in skip_tables:
            continue
        bt = base_map.get(tbl.name)
        ot = ours_map.get(tbl.name)
        it = inc_map[tbl.name]
        if bt is None:
            if strict_identity and reject_new_tables:
                conflicts.append({
                    "table": tbl.name,
                    "group": "",
                    "row": tbl.name,
                    "resolvable": False,
                    "reason": f"unsupported newly added sub-table {tbl.name} (incompatible schema)",
                })
                continue
            if strict_identity and ot is not None:
                # Both A and B added the same new table
                if _table_schema_sig(tbl) != _table_schema_sig(ot) or [_row_content_sig(r) for r in it.rows] != [_row_content_sig(r) for r in ot.rows]:
                    conflicts.append({
                        "table": tbl.name,
                        "group": "",
                        "row": tbl.name,
                        "resolvable": False,
                        "reason": "both mods added same table with different contents",
                    })
                elif events is not None:
                    events.append({
                        "table": tbl.name,
                        "group": "",
                        "row": tbl.name,
                        "row_id": f"table:{tbl.name}",
                        "field": "",
                        "base": "（无）",
                        "incoming": "新增表",
                        "ours": "新增表",
                        "result": "保留新增表",
                        "status": "auto_same",
                    })
            elif events is not None and ot is None:
                events.append({
                    "table": tbl.name,
                    "group": "",
                    "row": tbl.name,
                    "row_id": f"table:{tbl.name}",
                    "field": "",
                    "base": "（无）",
                    "incoming": "新增表",
                    "ours": "（无）",
                    "result": "保留新增表",
                    "status": "auto_a",
                })
            continue
        if ot is None:
            continue
        if tbl.kind != ot.kind or [f.unique_name for f in tbl.fields] != [f.unique_name for f in ot.fields]:
            raise ValueError(f"表 {tbl.name} 的字段结构与基线不一致，无法合并")
        if strict_identity and (_table_schema_sig(tbl) != _table_schema_sig(bt) or _table_schema_sig(ot) != _table_schema_sig(bt)):
            raise ValueError(f"表 {tbl.name} 的字段结构与原版基线不一致，无法合并")

        if tbl.kind == 1:
            before_n = len(it.rows)
            if enable_structural_conflicts and rel_path and mmbs.is_struct_row_scope(rel_path, tbl.name):
                abs_keys: set[str] = set()
                tbl.rows = mmbs.merge_structural_flat_table(
                    rel_path,
                    bt,
                    it,
                    ot,
                    conflicts,
                    conflict_resolver=conflict_resolver,
                    events=events,
                    format_field_fn=format_field_fn,
                    a_file_present=a_file_present,
                    b_file_present=b_file_present,
                    pre_blocked_keys=(pre_blocked_row_keys or {}).get(tbl.name),
                    absent_keys_out=abs_keys,
                )
                if struct_summary_out is not None:
                    struct_summary_out.setdefault("structural_tables", set()).add(tbl.name)
                    if abs_keys:
                        struct_summary_out.setdefault("absent_row_keys", {})[tbl.name] = abs_keys
            else:
                ft_map = {f.unique_name: f.ftype for f in bt.fields}
                tbl.rows = _merge_row_list_three_way(
                    tbl.name,
                    "",
                    bt.rows,
                    it.rows,
                    ot.rows,
                    conflicts,
                    conflict_resolver=conflict_resolver,
                    events=events,
                    strict_identity=strict_identity,
                    field_types=ft_map,
                )
            added_rows += max(0, len(tbl.rows) - before_n)
        else:
            if enable_structural_conflicts and rel_path and mmbs.is_struct_group_scope(rel_path, tbl.name):
                before_n = sum(len(g.rows) for g in it.groups)
                abs_groups: set[str] = set()
                tbl.groups = mmbs.merge_structural_support_table(
                    rel_path,
                    bt,
                    it,
                    ot,
                    conflicts,
                    conflict_resolver=conflict_resolver,
                    events=events,
                    format_field_fn=format_field_fn,
                    a_file_present=a_file_present,
                    b_file_present=b_file_present,
                    absent_groups_out=abs_groups,
                )
                flat: list[gb.Row] = []
                for gi, g in enumerate(tbl.groups):
                    g.idx = gi
                    for ri, r in enumerate(g.rows):
                        r.idx = ri
                        flat.append(r)
                tbl.rows = flat
                added_rows += max(0, len(flat) - before_n)
                if struct_summary_out is not None:
                    struct_summary_out.setdefault("structural_tables", set()).add(tbl.name)
                    if abs_groups:
                        struct_summary_out.setdefault("absent_group_names", {})[tbl.name] = abs_groups
                continue
            bg_map = {g.name: g for g in bt.groups}
            ig_map = {g.name: g for g in it.groups}
            og_map = {g.name: g for g in ot.groups}
            new_groups: list[gb.Group] = []
            for g in tbl.groups:
                bg = bg_map.get(g.name)
                og = og_map.get(g.name)
                if bg is not None and og is not None:
                    before_n = len(g.rows)
                    reused_inc: set[int] = set()
                    reused_ours: set[int] = set()
                    if tbl.name == "店":
                        reused_inc = (
                            {r.excel_row for gg in it.groups if gg.name != g.name for r in gg.rows if r.excel_row > 0}
                            - {r.excel_row for gg in bt.groups if gg.name != g.name for r in gg.rows if r.excel_row > 0}
                        )
                        reused_ours = (
                            {r.excel_row for gg in ot.groups if gg.name != g.name for r in gg.rows if r.excel_row > 0}
                            - {r.excel_row for gg in bt.groups if gg.name != g.name for r in gg.rows if r.excel_row > 0}
                        )
                    ft_map = {f.unique_name: f.ftype for f in bt.fields}
                    if tbl.name == "支援効果":
                        g.rows = _merge_positional_rows_three_way(
                            tbl.name,
                            g.name,
                            bg.rows,
                            g.rows,
                            og.rows,
                            conflicts,
                            conflict_resolver=conflict_resolver,
                            events=events,
                            field_types=ft_map,
                        )
                    else:
                        g.rows = _merge_row_list_three_way(
                            tbl.name,
                            g.name,
                            bg.rows,
                            g.rows,
                            og.rows,
                            conflicts,
                            reused_elsewhere_inc=reused_inc,
                            reused_elsewhere_ours=reused_ours,
                            conflict_resolver=conflict_resolver,
                            events=events,
                            strict_identity=strict_identity,
                            field_types=ft_map,
                        )
                    added_rows += max(0, len(g.rows) - before_n)
                elif bg is not None and og is None:
                    # Deleted in ours; drop unless incoming modified the group
                    if [_row_content_sig(r) for r in g.rows] != [_row_content_sig(r) for r in bg.rows]:
                        conflicts.append({
                            "table": tbl.name,
                            "group": g.name,
                            "resolvable": False,
                            "reason": "modified in incoming, deleted in ours",
                        })
                        new_groups.append(g)
                    else:
                        if events is not None:
                            events.append({
                                "table": tbl.name,
                                "group": g.name,
                                "row": g.name,
                                "row_id": f"group:{g.name}",
                                "field": "",
                                "base": f"原版分组({len(bg.rows)}行)",
                                "incoming": "未改动",
                                "ours": "已删除",
                                "result": "删除分组",
                                "status": "auto_b",
                            })
                    continue
                elif og is not None and bg is None:
                    # Both mods added the same group name
                    if [_row_content_sig(r) for r in g.rows] != [_row_content_sig(r) for r in og.rows]:
                        conflicts.append({
                            "table": tbl.name,
                            "group": g.name,
                            "resolvable": False,
                            "reason": "both mods added same group with different contents",
                        })
                    elif events is not None:
                        events.append({
                            "table": tbl.name,
                            "group": g.name,
                            "row": g.name,
                            "row_id": f"group:{g.name}",
                            "field": "",
                            "base": "（无）",
                            "incoming": f"新增分组({len(g.rows)}行)",
                            "ours": f"新增分组({len(og.rows)}行)",
                            "result": f"保留新增分组({len(g.rows)}行)",
                            "status": "auto_same",
                        })
                elif og is None and bg is None:
                    if events is not None:
                        events.append({
                            "table": tbl.name,
                            "group": g.name,
                            "row": g.name,
                            "row_id": f"group:{g.name}",
                            "field": "",
                            "base": "（无）",
                            "incoming": f"新增分组({len(g.rows)}行)",
                            "ours": "（无）",
                            "result": f"保留新增分组({len(g.rows)}行)",
                            "status": "auto_a",
                        })
                new_groups.append(g)

            for og in ot.groups:
                if og.name in ig_map:
                    continue
                bg = bg_map.get(og.name)
                if bg is None:
                    cloned_g = copy.deepcopy(og)
                    cloned_g.idx = len(new_groups)
                    new_groups.append(cloned_g)
                    added_rows += len(cloned_g.rows)
                    if events is not None:
                        events.append({
                            "table": tbl.name,
                            "group": og.name,
                            "row": og.name,
                            "row_id": f"group:{og.name}",
                            "field": "",
                            "base": "（无）",
                            "incoming": "（无）",
                            "ours": f"新增分组({len(og.rows)}行)",
                            "result": f"保留新增分组({len(og.rows)}行)",
                            "status": "auto_b",
                        })
                elif [_row_content_sig(r) for r in og.rows] != [_row_content_sig(r) for r in bg.rows]:
                    conflicts.append({
                        "table": tbl.name,
                        "group": og.name,
                        "resolvable": False,
                        "reason": "deleted in incoming, modified in ours",
                    })
                elif events is not None:
                    events.append({
                        "table": tbl.name,
                        "group": og.name,
                        "row": og.name,
                        "row_id": f"group:{og.name}",
                        "field": "",
                        "base": f"原版分组({len(bg.rows)}行)",
                        "incoming": "已删除",
                        "ours": "未改动",
                        "result": "删除分组",
                        "status": "auto_a",
                    })

            if events is not None:
                for bg in bt.groups:
                    if bg.name not in ig_map and bg.name not in og_map:
                        events.append({
                            "table": tbl.name,
                            "group": bg.name,
                            "row": bg.name,
                            "row_id": f"group:{bg.name}",
                            "field": "",
                            "base": f"原版分组({len(bg.rows)}行)",
                            "incoming": "已删除",
                            "ours": "已删除",
                            "result": "删除分组",
                            "status": "auto_same",
                        })

            tbl.groups = new_groups
            if tbl.name == "店":
                seen_shop_ers: set[int] = set()
                max_shop_er = max(
                    (r.excel_row for gg in tbl.groups for r in gg.rows if r.excel_row > 0),
                    default=0,
                )
                for gg in tbl.groups:
                    for r in gg.rows:
                        if r.excel_row > 0 and r.excel_row in seen_shop_ers:
                            max_shop_er += 1
                            r.excel_row = max_shop_er
                        if r.excel_row > 0:
                            seen_shop_ers.add(r.excel_row)
            flat: list[gb.Row] = []
            for gi, g in enumerate(tbl.groups):
                g.idx = gi
                for ri, r in enumerate(g.rows):
                    r.idx = ri
                    flat.append(r)
            tbl.rows = flat

    # Also carry over any brand-new tables added only in ours
    inc_table_names = {t.name for t in out_bf.tables}
    for ot in ours_bf.tables:
        if ot.name in skip_tables:
            continue
        if ot.name not in inc_table_names and ot.name not in base_map:
            if strict_identity and reject_new_tables:
                conflicts.append({
                    "table": ot.name,
                    "group": "",
                    "row": ot.name,
                    "resolvable": False,
                    "reason": f"unsupported newly added sub-table {ot.name} (incompatible schema)",
                })
                continue
            out_bf.tables.append(copy.deepcopy(ot))
            added_rows += len(ot.rows)
            if events is not None:
                events.append({
                    "table": ot.name,
                    "group": "",
                    "row": ot.name,
                    "row_id": f"table:{ot.name}",
                    "field": "",
                    "base": "（无）",
                    "incoming": "（无）",
                    "ours": "新增表",
                    "result": "保留新增表",
                    "status": "auto_b",
                })

    return added_rows


def _resolve_bin_header_extra_three_way(
    base_bf: gb.BinFile,
    inc_bf: gb.BinFile,
    ours_bf: gb.BinFile,
    out_bf: gb.BinFile,
    conflicts: list[dict[str, Any]],
    *,
    events: list[dict[str, Any]] | None = None,
    rel_path: str = "",
) -> None:
    """Shared three-way `header_extra` check for both regular BINs and Reliance.bin.

    - Same A/B: keep; emit `auto_same` when changed vs base.
    - Single-side change (other side equals base exactly): preserve changed side symmetrically and emit `auto_a`/`auto_b`.
    - Cross-source divergence: emit non-resolvable blocker instead of silently inheriting A.
    """
    b_hdr = tuple(base_bf.header_extra)
    i_hdr = tuple(inc_bf.header_extra)
    o_hdr = tuple(ours_bf.header_extra)
    lbl = rel_path or "BIN"
    if i_hdr == o_hdr:
        out_bf.header_extra = i_hdr
        if i_hdr != b_hdr and events is not None:
            events.append({
                "table": "",
                "group": "",
                "row": lbl,
                "row_id": "header_extra",
                "field": "header_extra",
                "base": b_hdr,
                "incoming": i_hdr,
                "ours": o_hdr,
                "result": i_hdr,
                "status": "auto_same",
            })
        return
    if i_hdr == b_hdr and mmbs.bins_structurally_equal_exact(base_bf, inc_bf):
        out_bf.header_extra = o_hdr
        if events is not None:
            events.append({
                "table": "",
                "group": "",
                "row": lbl,
                "row_id": "header_extra",
                "field": "header_extra",
                "base": b_hdr,
                "incoming": i_hdr,
                "ours": o_hdr,
                "result": o_hdr,
                "status": "auto_b",
            })
        return
    if o_hdr == b_hdr and mmbs.bins_structurally_equal_exact(base_bf, ours_bf):
        out_bf.header_extra = i_hdr
        if events is not None:
            events.append({
                "table": "",
                "group": "",
                "row": lbl,
                "row_id": "header_extra",
                "field": "header_extra",
                "base": b_hdr,
                "incoming": i_hdr,
                "ours": o_hdr,
                "result": i_hdr,
                "status": "auto_a",
            })
        return
    conflicts.append({
        "table": "",
        "group": "",
        "row": lbl,
        "resolvable": False,
        "reason": (
            f"BIN 文件头附加字段 header_extra 不兼容（原版={b_hdr}，Mod A={i_hdr}，Mod B={o_hdr}），"
            "无法安全跨来源重建，已阻断"
        ),
    })


def merge_bin_three_way(
    base_data: bytes | Path | gb.BinFile,
    incoming_data: bytes | Path | gb.BinFile,
    ours_data: bytes | Path | gb.BinFile,
    *,
    conflict_resolver: Callable[[dict[str, Any]], str | None] | None = None,
    events: list[dict[str, Any]] | None = None,
    strict_identity: bool = False,
    enable_structural_conflicts: bool = False,
    rel_path: str = "",
    format_field_fn: Callable[[str], str] | None = None,
    a_file_present: bool = True,
    b_file_present: bool = True,
    pre_blocked_row_keys: dict[str, dict[str, str]] | None = None,
    return_bin_file: bool = False,
) -> tuple[bytes, dict[str, Any]]:
    """Three-way merge two modded `.bin` files against vanilla using structural alignment.

    Handles:
    - Middle insertions & reordered rows (AssetTable, Recall, Variable)
    - Anonymous / duplicate-key rows (Costume, Ending, Situation, Reliance sub-tables)
    - Group additions & per-group 3-way row merges for `kind == 2` tables
    - Optional Phase 3D structural conflict resolution (opt-in via `enable_structural_conflicts=True`)
    """
    base_bf = base_data if isinstance(base_data, gb.BinFile) else gb.read_bin(base_data)
    inc_bf = incoming_data if isinstance(incoming_data, gb.BinFile) else gb.read_bin(incoming_data)
    ours_bf = ours_data if isinstance(ours_data, gb.BinFile) else gb.read_bin(ours_data)

    out_bf = copy.deepcopy(inc_bf)
    conflicts: list[dict[str, Any]] = []
    if enable_structural_conflicts and strict_identity:
        _resolve_bin_header_extra_three_way(
            base_bf,
            inc_bf,
            ours_bf,
            out_bf,
            conflicts,
            events=events,
            rel_path=rel_path,
        )
    struct_summary: dict[str, Any] = {
        "structural_tables": set(),
        "absent_row_keys": {},
        "absent_group_names": {},
    }
    added_rows = _merge_tables_three_way(
        base_bf,
        inc_bf,
        ours_bf,
        out_bf,
        conflicts,
        conflict_resolver=conflict_resolver,
        events=events,
        strict_identity=strict_identity,
        enable_structural_conflicts=enable_structural_conflicts,
        rel_path=rel_path,
        format_field_fn=format_field_fn,
        a_file_present=a_file_present,
        b_file_present=b_file_present,
        pre_blocked_row_keys=pre_blocked_row_keys,
        struct_summary_out=struct_summary if enable_structural_conflicts else None,
    )

    seen_conflict_keys = {
        (c.get("table"), c.get("group"), c.get("row"))
        for c in conflicts
    }
    for d in validate_growth_list_categories(out_bf):
        ckey = (d.get("table"), d.get("group"), d.get("row"))
        if ckey not in seen_conflict_keys:
            seen_conflict_keys.add(ckey)
            d.setdefault("resolvable", False)
            conflicts.append(d)

    info: dict[str, Any] = {"added": added_rows, "conflicts": conflicts}
    if enable_structural_conflicts:
        info["structural"] = struct_summary
    if return_bin_file:
        info["bin_file"] = out_bf

    has_struct_conflicts = any(c.get("conflict_kind") == "bin_struct" for c in conflicts)
    has_blockers = any(not c.get("resolvable", True) for c in conflicts)
    try:
        out_bytes = gb.write_bin(out_bf)
    except ValueError as exc:
        if enable_structural_conflicts:
            if conflict_resolver is None and (has_struct_conflicts or has_blockers):
                info["preview_write_skipped"] = True
                return b"", info
            if return_bin_file and "Unresolvable ref target" in str(exc):
                info["write_error"] = str(exc)
                return b"", info
        raise
    return out_bytes, info


def _reconcile_row_list_baseline(
    van_rows: list[gb.Row],
    disk_rows: list[gb.Row],
    base_rows: list[gb.Row],
    *,
    table_name: str = "",
    group_name: str = "",
) -> list[gb.Row]:
    """Build a per-field/per-row baseline `prev` for first-time project export."""
    if table_name == "支援効果" and len(van_rows) == len(disk_rows) == len(base_rows):
        out_rows: list[gb.Row] = []
        for ri in range(len(van_rows)):
            v_row, d_row, b_row = van_rows[ri], disk_rows[ri], base_rows[ri]
            p_row = copy.deepcopy(v_row)
            for fname in v_row.values:
                vv = _norm_json(v_row.values.get(fname))
                dv = _norm_json(d_row.values.get(fname))
                bv = _norm_json(b_row.values.get(fname))
                if bv != vv and dv == bv:
                    p_row.values[fname] = copy.deepcopy(b_row.values[fname])
            p_row.idx = ri
            out_rows.append(p_row)
        return out_rows
    allowed_shop_ers: set[int] | None = None
    if table_name == "店":
        allowed_shop_ers = _shop_safe_excel_rows(group_name, van_rows, disk_rows, base_rows)
    inc_matches = _align_rows(
        van_rows, disk_rows, table_name=table_name, group_name=group_name, allowed_shop_ers=allowed_shop_ers,
    )
    base_matches = _align_rows(
        van_rows, base_rows, table_name=table_name, group_name=group_name, allowed_shop_ers=allowed_shop_ers,
    )
    v2d = {v_i: d_i for v_i, d_i in inc_matches}
    v2b = {v_i: b_i for v_i, b_i in base_matches}
    matched_d = {d_i for _, d_i in inc_matches}
    matched_b = {b_i for _, b_i in base_matches}

    d_counts = _row_identity_counts(
        disk_rows, table_name=table_name, group_name=group_name, allowed_shop_ers=allowed_shop_ers,
    )
    b_counts = _row_identity_counts(
        base_rows, table_name=table_name, group_name=group_name, allowed_shop_ers=allowed_shop_ers,
    )
    unmatched_d_unique: dict[tuple[str, str], gb.Row] = {
        ident: disk_rows[d_i]
        for d_i in range(len(disk_rows))
        if d_i not in matched_d
        for ident in (
            _row_identity(
                disk_rows[d_i], table_name=table_name, group_name=group_name, allowed_shop_ers=allowed_shop_ers,
            ),
        )
        if ident is not None
        and d_counts.get(ident, 0) == 1
        and b_counts.get(ident, 0) == 1
    }

    base_inserts_before: dict[int, list[gb.Row]] = collections.defaultdict(list)
    b_cursor = 0
    for v_i, b_i in sorted(base_matches, key=lambda pair: pair[1]):
        while b_cursor < b_i:
            if b_cursor not in matched_b:
                base_inserts_before[v_i].append(base_rows[b_cursor])
            b_cursor += 1
        b_cursor = max(b_cursor, b_i + 1)
    while b_cursor < len(base_rows):
        if b_cursor not in matched_b:
            base_inserts_before[len(van_rows)].append(base_rows[b_cursor])
        b_cursor += 1

    def _matched_extra_inserts(anchor_idx: int) -> list[gb.Row]:
        out_ins: list[gb.Row] = []
        for b_row in base_inserts_before.get(anchor_idx, ()):
            ident = _row_identity(
                b_row, table_name=table_name, group_name=group_name, allowed_shop_ers=allowed_shop_ers,
            )
            d_row = unmatched_d_unique.get(ident) if ident is not None else None
            if d_row is not None and _row_content_sig(d_row) == _row_content_sig(b_row):
                out_ins.append(copy.deepcopy(b_row))
        return out_ins

    prev_rows: list[gb.Row] = []
    for v_i, v_row in enumerate(van_rows):
        prev_rows.extend(_matched_extra_inserts(v_i))
        d_i = v2d.get(v_i)
        b_i = v2b.get(v_i)
        if d_i is None and b_i is None:
            continue
        if d_i is not None and b_i is not None:
            p_row = copy.deepcopy(v_row)
            d_row = disk_rows[d_i]
            b_row = base_rows[b_i]
            for fname in p_row.values:
                vv = _norm_json(p_row.values.get(fname))
                dv = _norm_json(d_row.values.get(fname))
                bv = _norm_json(b_row.values.get(fname))
                if bv != vv and dv == bv:
                    p_row.values[fname] = copy.deepcopy(b_row.values[fname])
            prev_rows.append(p_row)
        else:
            prev_rows.append(copy.deepcopy(v_row))

    prev_rows.extend(_matched_extra_inserts(len(van_rows)))
    for idx, r in enumerate(prev_rows):
        r.idx = idx
    return prev_rows


def reconcile_first_export_bin_baseline(
    van_bf: gb.BinFile,
    disk_bf: gb.BinFile,
    base_bf: gb.BinFile,
) -> gb.BinFile:
    """Reconcile a first-export baseline per-field/row between vanilla, disk project, and loaded mod.

    For each vanilla row/field (and added unique row/group) whose loaded mod (`base_bf`) change
    is already identically present in `disk_bf`, advance `prev` to `base_bf`'s value while keeping
    un-exported `base_bf` edits anchored at vanilla.
    """
    prev_bf = copy.deepcopy(van_bf)
    disk_map = {t.name: t for t in disk_bf.tables}
    base_map = {t.name: t for t in base_bf.tables}

    for tbl in prev_bf.tables:
        dt = disk_map.get(tbl.name)
        bt = base_map.get(tbl.name)
        if dt is None or bt is None:
            continue
        if tbl.kind != bt.kind or [f.unique_name for f in tbl.fields] != [f.unique_name for f in bt.fields]:
            continue
        if tbl.kind == 1:
            tbl.rows = _reconcile_row_list_baseline(tbl.rows, dt.rows, bt.rows, table_name=tbl.name)
        else:
            vg_map = {g.name: g for g in tbl.groups}
            dg_map = {g.name: g for g in dt.groups}
            bg_map = {g.name: g for g in bt.groups}
            new_groups: list[gb.Group] = []
            for vg in tbl.groups:
                dg = dg_map.get(vg.name)
                bg = bg_map.get(vg.name)
                if dg is None and bg is None:
                    continue
                if dg is not None and bg is not None:
                    vg.rows = _reconcile_row_list_baseline(
                        vg.rows, dg.rows, bg.rows, table_name=tbl.name, group_name=vg.name,
                    )
                new_groups.append(vg)
            for bg in bt.groups:
                if bg.name in vg_map or bg.name not in dg_map:
                    continue
                dg = dg_map[bg.name]
                if [_row_content_sig(r) for r in dg.rows] == [_row_content_sig(r) for r in bg.rows]:
                    new_groups.append(copy.deepcopy(bg))
            tbl.groups = new_groups
            flat: list[gb.Row] = []
            for gi, g in enumerate(tbl.groups):
                g.idx = gi
                for ri, r in enumerate(g.rows):
                    r.idx = ri
                    flat.append(r)
            tbl.rows = flat

    return prev_bf


# ---------------------------------------------------------------------------
# Person.bin + Reliance.bin Coordinated Adapter
# ---------------------------------------------------------------------------

def _assign_unique_serial(used_slots: set[int]) -> int:
    for cand in PREFERRED_SERIAL_SLOTS:
        if cand not in used_slots:
            used_slots.add(cand)
            return cand
    raise ValueError("Person.通し番号 已无可用空槽位 (1..254)")


def merge_person_and_reliance(
    base_person_bytes: bytes | Path,
    incoming_person_bytes: bytes | Path,
    ours_person_bytes: bytes | Path,
    base_reliance_bytes: bytes | Path | None = None,
    incoming_reliance_bytes: bytes | Path | None = None,
    ours_reliance_bytes: bytes | Path | None = None,
    *,
    person_conflict_resolver: Callable[[dict[str, Any]], str | None] | None = None,
    reliance_conflict_resolver: Callable[[dict[str, Any]], str | None] | None = None,
    person_events: list[dict[str, Any]] | None = None,
    reliance_events: list[dict[str, Any]] | None = None,
    strict_identity: bool = False,
    enable_structural_conflicts: bool = False,
    format_field_fn: Callable[[str], str] | None = None,
    a_person_present: bool = True,
    b_person_present: bool = True,
    return_bin_files: bool = False,
    person_rel_path: str = "GameData/Person.bin",
    reliance_rel_path: str = "GameData/Reliance.bin",
) -> tuple[bytes, bytes | None, dict[str, Any]]:
    """Coordinated 3-way merge for Person.bin and Reliance.bin (`支援一覧` N x N matrix).

    - Checks FNV-1 64-bit / low-32-bit PID hash collisions across merged rows.
    - Automatically resolves `通し番号` collisions between incoming-added and ours-added characters.
    - Expands & aligns `Reliance.bin::支援一覧` matrix (`N x N` -> `(N+A+B) x (N+A+B)`),
      and merges `特殊支援`, `支援会話`, `スカウト`, `支援援護`, `連携掛合`, `トビヤススカウト`.
    - When `enable_structural_conflicts=True` (opt-in for Mod Merge page), resolves Person.bin
      structural choices FIRST so abandoned PIDs never occupy serial slots or trigger remaps.
    """
    bp = gb.read_bin(base_person_bytes)
    ip = gb.read_bin(incoming_person_bytes)
    op = gb.read_bin(ours_person_bytes)

    bp_tbl = bp.table("個人")
    ip_tbl = ip.table("個人")
    op_tbl = op.table("個人")
    if bp_tbl is None or ip_tbl is None or op_tbl is None:
        raise ValueError("Person.bin 缺少 '個人' 表，无法合并")

    if enable_structural_conflicts:
        return _merge_person_and_reliance_structural(
            bp,
            ip,
            op,
            base_reliance_bytes,
            incoming_reliance_bytes,
            ours_reliance_bytes,
            person_conflict_resolver=person_conflict_resolver,
            reliance_conflict_resolver=reliance_conflict_resolver,
            person_events=person_events,
            reliance_events=reliance_events,
            strict_identity=strict_identity,
            format_field_fn=format_field_fn,
            a_person_present=a_person_present,
            b_person_present=b_person_present,
            return_bin_files=return_bin_files,
            person_rel_path=person_rel_path,
            reliance_rel_path=reliance_rel_path,
        )

    bp_rows = bp_tbl.rows
    ip_rows = ip_tbl.rows
    op_rows = op_tbl.rows

    base_pids = {r.key for r in bp_rows if r.key}
    inc_pids = {r.key for r in ip_rows if r.key}
    ours_new_rows = [r for r in op_rows if r.key and r.key not in base_pids and r.key not in inc_pids]

    # Check incoming used serials & FNV-1 hashes before merging
    inc_used_serials = {int(r.values.get("通し番号", 0)) for r in ip_rows if int(r.values.get("通し番号", 0)) > 0}
    inc_hashes64 = {fnv1_64(r.key): r.key for r in ip_rows if r.key}
    inc_hashes32 = {h & 0xFFFFFFFF: k for h, k in inc_hashes64.items()}

    op_remapped = copy.deepcopy(op)
    slot_remaps: dict[str, dict[str, int]] = {}
    hash_errors: list[str] = []

    for r in op_remapped.table("個人").rows:
        if r.key not in {nr.key for nr in ours_new_rows}:
            continue
        h64 = fnv1_64(r.key)
        h32 = h64 & 0xFFFFFFFF
        if h64 in inc_hashes64:
            hash_errors.append(f"PID 64位哈希与已有角色冲突: {r.key} vs {inc_hashes64[h64]}")
        elif h32 in inc_hashes32:
            hash_errors.append(f"PID 低32位哈希与已有角色冲突 (0x{h32:08X}): {r.key} vs {inc_hashes32[h32]}")
        inc_hashes64[h64] = r.key
        inc_hashes32[h32] = r.key

        ser = int(r.values.get("通し番号", 0))
        if ser > 0:
            if ser in inc_used_serials:
                new_ser = _assign_unique_serial(inc_used_serials)
                slot_remaps[r.key] = {"from": ser, "to": new_ser}
                r.values["通し番号"] = new_ser
            else:
                inc_used_serials.add(ser)

    if hash_errors:
        raise ValueError("; ".join(hash_errors))

    merged_person_bytes, p_info = merge_bin_three_way(
        bp,
        ip,
        op_remapped,
        conflict_resolver=person_conflict_resolver,
        events=person_events,
        strict_identity=strict_identity,
    )

    merged_reliance_bytes: bytes | None = None
    reliance_info: dict[str, Any] = {}
    if base_reliance_bytes is not None and incoming_reliance_bytes is not None and ours_reliance_bytes is not None:
        br = gb.read_bin(base_reliance_bytes)
        ir = gb.read_bin(incoming_reliance_bytes)
        or_ = gb.read_bin(ours_reliance_bytes)

        merged_r, r_conflicts, matrix_dim = _merge_reliance_matrix_and_tables(
            br,
            ir,
            or_,
            conflict_resolver=reliance_conflict_resolver,
            events=reliance_events,
            strict_identity=strict_identity,
        )
        merged_reliance_bytes = gb.write_bin(merged_r)
        reliance_info = {
            "matrix_dim": matrix_dim,
            "conflicts": r_conflicts,
        }

    return merged_person_bytes, merged_reliance_bytes, {
        "person": p_info,
        "slot_remaps": slot_remaps,
        "reliance": reliance_info,
    }


def _merge_person_and_reliance_structural(
    bp: gb.BinFile,
    ip: gb.BinFile,
    op: gb.BinFile,
    base_reliance_bytes: bytes | Path | None,
    incoming_reliance_bytes: bytes | Path | None,
    ours_reliance_bytes: bytes | Path | None,
    *,
    person_conflict_resolver: Callable[[dict[str, Any]], str | None] | None,
    reliance_conflict_resolver: Callable[[dict[str, Any]], str | None] | None,
    person_events: list[dict[str, Any]] | None,
    reliance_events: list[dict[str, Any]] | None,
    strict_identity: bool,
    format_field_fn: Callable[[str], str] | None,
    a_person_present: bool,
    b_person_present: bool,
    return_bin_files: bool,
    person_rel_path: str = "GameData/Person.bin",
    reliance_rel_path: str = "GameData/Reliance.bin",
) -> tuple[bytes, bytes | None, dict[str, Any]]:
    """Phase 3D Person+Reliance merge: decide surviving PIDs first, then allocate serials & verify hashes."""
    bp_tbl = bp.table("個人")
    ip_tbl = ip.table("個人")
    op_tbl = op.table("個人")
    assert bp_tbl is not None and ip_tbl is not None and op_tbl is not None

    # 1. Inspect Reliance.bin matrix changes (if provided) to block ONLY PIDs coupled to added/deleted matrix RIDs
    br: gb.BinFile | None = None
    ir: gb.BinFile | None = None
    or_: gb.BinFile | None = None
    mutated_matrix_rids: set[str] = set()
    if base_reliance_bytes is not None and incoming_reliance_bytes is not None and ours_reliance_bytes is not None:
        br = gb.read_bin(base_reliance_bytes)
        ir = gb.read_bin(incoming_reliance_bytes)
        or_ = gb.read_bin(ours_reliance_bytes)
        b_sup = br.table("支援一覧")
        i_sup = ir.table("支援一覧")
        o_sup = or_.table("支援一覧")
        if b_sup is not None and i_sup is not None and o_sup is not None:
            van_rids = {r.key for r in b_sup.rows if r.key}
            inc_rids = {r.key for r in i_sup.rows if r.key}
            ours_rids = {r.key for r in o_sup.rows if r.key}
            mutated_matrix_rids = (inc_rids ^ van_rids) | (ours_rids ^ van_rids)

    pre_blocked_pids: dict[str, str] = {}
    if mutated_matrix_rids:
        b_cnt = collections.Counter(r.key for r in bp_tbl.rows if r.key)
        i_cnt = collections.Counter(r.key for r in ip_tbl.rows if r.key)
        o_cnt = collections.Counter(r.key for r in op_tbl.rows if r.key)
        b_by_k = {r.key: r for r in bp_tbl.rows if r.key and b_cnt[r.key] == 1}
        i_by_k = {r.key: r for r in ip_tbl.rows if r.key and i_cnt[r.key] == 1}
        o_by_k = {r.key: r for r in op_tbl.rows if r.key and o_cnt[r.key] == 1}
        for k in sorted(set(b_by_k) | set(i_by_k) | set(o_by_k)):
            br_r, ir_r, or_r = b_by_k.get(k), i_by_k.get(k), o_by_k.get(k)
            is_struct_cand = False
            if br_r is None and ir_r is not None and or_r is not None:
                is_struct_cand = not mmbs.row_equal_exact(ir_r, or_r, bp_tbl.fields, is_grouped=False)
            elif br_r is not None and ir_r is None and or_r is not None:
                is_struct_cand = not mmbs.row_equal_exact(br_r, or_r, bp_tbl.fields, is_grouped=False)
            elif br_r is not None and ir_r is not None and or_r is None:
                is_struct_cand = not mmbs.row_equal_exact(br_r, ir_r, bp_tbl.fields, is_grouped=False)
            if not is_struct_cand:
                continue
            rids_k = sorted({
                str(r.values.get("支援関係", "") or "")
                for r in (br_r, ir_r, or_r)
                if r is not None
            } - {"", "RID_無し"})
            coupled = [rid for rid in rids_k if rid in mutated_matrix_rids]
            if coupled:
                pre_blocked_pids[k] = (
                    f"角色 {k} 的结构选择涉及支援矩阵（Reliance.bin::支援一覧）中新增或删除的 RID"
                    f"（{', '.join(coupled)}，字段「支援関係」），无法自动推断或增删矩阵行列，已阻断"
                )

    # Track structural choices made for Person.bin so serial allocation knows each surviving new PID's source
    struct_choices_used: dict[str, str] = {}

    def _tracking_person_resolver(cdict: dict[str, Any]) -> str | None:
        if person_conflict_resolver is None:
            return None
        ch = person_conflict_resolver(cdict)
        if cdict.get("conflict_kind") == "bin_struct" and cdict.get("object_kind") == "row" and ch in mmbs.VALID_CHOICES:
            struct_choices_used[str(cdict.get("row", ""))] = ch
        return ch

    # 2. Merge Person.bin FIRST (deciding surviving PIDs & full contents before serial allocation)
    merged_person_bytes, p_info = merge_bin_three_way(
        bp,
        ip,
        op,
        conflict_resolver=_tracking_person_resolver if person_conflict_resolver is not None else None,
        events=person_events,
        strict_identity=strict_identity,
        enable_structural_conflicts=True,
        rel_path=person_rel_path,
        format_field_fn=format_field_fn,
        a_file_present=a_person_present,
        b_file_present=b_person_present,
        pre_blocked_row_keys={"個人": pre_blocked_pids} if pre_blocked_pids else None,
        return_bin_file=True,
    )

    merged_p_bf: gb.BinFile = p_info["bin_file"]
    mp_tbl = merged_p_bf.table("個人")
    has_p_blocker = any(not c.get("resolvable", True) for c in p_info.get("conflicts", []))

    slot_remaps: dict[str, dict[str, int]] = {}
    if mp_tbl is not None and not has_p_blocker:
        base_pids = {r.key for r in bp_tbl.rows if r.key}
        inc_pids = {r.key for r in ip_tbl.rows if r.key}
        ours_pids = {r.key for r in op_tbl.rows if r.key}

        vanilla_used_serials: set[int] = set()
        new_entries: list[tuple[str, int, str, bool]] = []
        row_by_pid: dict[str, gb.Row] = {}
        for r in mp_tbl.rows:
            if not r.key:
                continue
            row_by_pid[r.key] = r
            ser = int(r.values.get("通し番号", 0) or 0)
            if r.key in base_pids:
                if ser > 0:
                    vanilla_used_serials.add(ser)
                continue
            ch = struct_choices_used.get(r.key)
            if ch == mmbs.CHOICE_A:
                origin = "A"
                is_chosen = True
            elif ch == mmbs.CHOICE_B:
                origin = "B"
                is_chosen = True
            else:
                is_chosen = False
                if r.key in inc_pids and r.key in ours_pids:
                    origin = "BOTH"
                elif r.key in inc_pids:
                    origin = "A"
                else:
                    origin = "B"
            new_entries.append((r.key, ser, origin, is_chosen))

        slot_remaps = mmbs.allocate_person_serial_slots(
            new_entries,
            vanilla_used_serials,
            PREFERRED_SERIAL_SLOTS,
        )
        remapped_any = False
        for pid, rm in slot_remaps.items():
            row_by_pid[pid].values["通し番号"] = rm["to"]
            remapped_any = True

        # Check FNV-1 64-bit / low-32-bit PID hash collisions across surviving rows
        seen64: dict[int, str] = {}
        seen32: dict[int, str] = {}
        hash_errors: list[str] = []
        for r in mp_tbl.rows:
            if not r.key:
                continue
            h64 = fnv1_64(r.key)
            h32 = h64 & 0xFFFFFFFF
            if h64 in seen64 and seen64[h64] != r.key:
                if r.key not in base_pids or seen64[h64] not in base_pids:
                    hash_errors.append(f"PID 64位哈希与已有角色冲突: {r.key} vs {seen64[h64]}")
            elif h32 in seen32 and seen32[h32] != r.key:
                if r.key not in base_pids or seen32[h32] not in base_pids:
                    hash_errors.append(f"PID 低32位哈希与已有角色冲突 (0x{h32:08X}): {r.key} vs {seen32[h32]}")
            seen64.setdefault(h64, r.key)
            seen32.setdefault(h32, r.key)
        if hash_errors:
            raise ValueError("; ".join(hash_errors))

        if remapped_any:
            merged_person_bytes = gb.write_bin(merged_p_bf)

    # 3. Merge Reliance.bin if provided
    merged_reliance_bytes: bytes | None = None
    reliance_info: dict[str, Any] = {}
    merged_r_bf: gb.BinFile | None = None
    if br is not None and ir is not None and or_ is not None:
        merged_r_bf, r_conflicts, matrix_dim = _merge_reliance_matrix_and_tables(
            br,
            ir,
            or_,
            conflict_resolver=reliance_conflict_resolver,
            events=reliance_events,
            strict_identity=strict_identity,
            rel_path=reliance_rel_path,
        )
        merged_reliance_bytes = gb.write_bin(merged_r_bf)
        reliance_info = {
            "matrix_dim": matrix_dim,
            "conflicts": r_conflicts,
        }
        if return_bin_files:
            reliance_info["bin_file"] = merged_r_bf

    if not return_bin_files:
        p_info.pop("bin_file", None)

    return merged_person_bytes, merged_reliance_bytes, {
        "person": p_info,
        "slot_remaps": slot_remaps,
        "reliance": reliance_info,
    }


def _merge_reliance_matrix_and_tables(
    br: gb.BinFile,
    ir: gb.BinFile,
    or_: gb.BinFile,
    *,
    conflict_resolver: Callable[[dict[str, Any]], str | None] | None = None,
    events: list[dict[str, Any]] | None = None,
    strict_identity: bool = False,
    rel_path: str = "GameData/Reliance.bin",
) -> tuple[gb.BinFile, list[dict[str, Any]], int]:
    out_r = copy.deepcopy(ir)
    conflicts: list[dict[str, Any]] = []
    if strict_identity:
        _resolve_bin_header_extra_three_way(
            br,
            ir,
            or_,
            out_r,
            conflicts,
            events=events,
            rel_path=rel_path,
        )

    b_sup = br.table("支援一覧")
    i_sup = ir.table("支援一覧")
    o_sup = or_.table("支援一覧")
    m_sup = out_r.table("支援一覧")
    if b_sup is None or i_sup is None or o_sup is None or m_sup is None:
        raise ValueError("Reliance.bin 缺少 '支援一覧' 表，无法合并")
    if strict_identity and (
        _table_schema_sig(i_sup) != _table_schema_sig(b_sup)
        or _table_schema_sig(o_sup) != _table_schema_sig(b_sup)
    ):
        raise ValueError("Reliance.bin 的 '支援一覧' 表字段结构与原版基线不一致，无法合并")

    col_name = "相性(縦軸と横軸の並び、数を揃える)"
    b_keys = [r.key for r in b_sup.rows]
    i_keys = [r.key for r in i_sup.rows]
    o_keys = [r.key for r in o_sup.rows]

    if strict_identity:
        for side_lbl, sup_tbl, keys in (("原版", b_sup, b_keys), ("Mod A", i_sup, i_keys), ("Mod B", o_sup, o_keys)):
            if any(not k for k in keys) or len(set(keys)) != len(keys):
                conflicts.append({
                    "table": "支援一覧",
                    "group": "",
                    "row": "支援一覧",
                    "resolvable": False,
                    "reason": f"{side_lbl} 的 支援一覧 存在空键或重复 RID",
                })
            for r in sup_tbl.rows:
                vec = r.values.get(col_name)
                if not isinstance(vec, list) or len(vec) != len(keys):
                    conflicts.append({
                        "table": "支援一覧",
                        "group": "",
                        "row": r.key or "支援一覧",
                        "resolvable": False,
                        "reason": f"{side_lbl} 的 支援一覧 矩阵维度不一致（行 {r.key} 长度 {len(vec) if isinstance(vec, list) else '无效'} != {len(keys)}）",
                    })
                    break

    b_idx = {k: idx for idx, k in enumerate(b_keys)}
    i_idx = {k: idx for idx, k in enumerate(i_keys)}
    o_idx = {k: idx for idx, k in enumerate(o_keys)}

    if strict_identity:
        for bk in b_keys:
            if bk not in i_idx or bk not in o_idx:
                conflicts.append({
                    "table": "支援一覧",
                    "group": "",
                    "row": bk,
                    "resolvable": False,
                    "reason": f"支援一覧 删除了原版条目 {bk}，首版不支持缩减支援矩阵",
                })

    # Preserve incoming RID order, then append ours-only RIDs
    merged_keys = list(i_keys)
    for k in o_keys:
        if k not in i_idx:
            merged_keys.append(k)

    dim = len(merged_keys)

    b_rows_by_k = {r.key: r for r in b_sup.rows}
    i_rows_by_k = {r.key: r for r in i_sup.rows}
    o_rows_by_k = {r.key: r for r in o_sup.rows}

    if strict_identity:
        for rk in merged_keys:
            if rk not in b_idx and rk in i_idx and rk in o_idx:
                # Both A and B added the same new RID -> ensure identical compatibility values
                i_map = {ck: int(i_rows_by_k[rk].values[col_name][i_idx[ck]]) for ck in i_keys if ck in i_idx and len(i_rows_by_k[rk].values.get(col_name, [])) == len(i_keys)}
                o_map = {ck: int(o_rows_by_k[rk].values[col_name][o_idx[ck]]) for ck in o_keys if ck in o_idx and len(o_rows_by_k[rk].values.get(col_name, [])) == len(o_keys)}
                if i_map != o_map:
                    conflicts.append({
                        "table": "支援一覧",
                        "group": "",
                        "row": rk,
                        "resolvable": False,
                        "reason": f"A 与 B 均新增了相同的支援矩阵键 {rk} 且相性内容不同",
                    })

    if events is not None:
        for rk in merged_keys:
            if rk not in b_idx:
                if rk in i_idx and rk in o_idx:
                    st = "auto_same"
                    a_s, b_s = "新增矩阵行", "新增矩阵行"
                elif rk in i_idx:
                    st = "auto_a"
                    a_s, b_s = "新增矩阵行", "（无）"
                else:
                    st = "auto_b"
                    a_s, b_s = "（无）", "新增矩阵行"
                events.append({
                    "table": "支援一覧",
                    "group": "",
                    "row": rk,
                    "row_id": f"matrix_row:{rk}",
                    "field": "",
                    "base": "（无）",
                    "incoming": a_s,
                    "ours": b_s,
                    "result": f"扩展矩阵至 {dim}x{dim}",
                    "status": st,
                })

    if not any(not c.get("resolvable", True) for c in conflicts):
        new_sup_rows: list[gb.Row] = []
        for r_i, rk in enumerate(merged_keys):
            template = copy.deepcopy(i_rows_by_k.get(rk) or o_rows_by_k[rk])
            template.idx = r_i
            vec: list[int] = []
            for ck in merged_keys:
                if rk in b_idx and ck in b_idx and rk in i_idx and ck in i_idx and rk in o_idx and ck in o_idx:
                    bv = int(b_rows_by_k[rk].values[col_name][b_idx[ck]])
                    iv = int(i_rows_by_k[rk].values[col_name][i_idx[ck]])
                    ov = int(o_rows_by_k[rk].values[col_name][o_idx[ck]])
                    if iv == bv and ov == bv:
                        vec.append(iv)
                    elif ov == bv:
                        vec.append(iv)
                        if events is not None:
                            events.append({
                                "table": "支援一覧",
                                "group": "",
                                "row": f"{rk} <-> {ck}",
                                "row_id": f"matrix:{rk}::{ck}",
                                "field": col_name,
                                "base": bv,
                                "incoming": iv,
                                "ours": ov,
                                "result": iv,
                                "status": "auto_a",
                            })
                    elif ov == iv:
                        vec.append(iv)
                        if events is not None:
                            events.append({
                                "table": "支援一覧",
                                "group": "",
                                "row": f"{rk} <-> {ck}",
                                "row_id": f"matrix:{rk}::{ck}",
                                "field": col_name,
                                "base": bv,
                                "incoming": iv,
                                "ours": ov,
                                "result": iv,
                                "status": "auto_same",
                            })
                    elif iv == bv:
                        vec.append(ov)
                        if events is not None:
                            events.append({
                                "table": "支援一覧",
                                "group": "",
                                "row": f"{rk} <-> {ck}",
                                "row_id": f"matrix:{rk}::{ck}",
                                "field": col_name,
                                "base": bv,
                                "incoming": iv,
                                "ours": ov,
                                "result": ov,
                                "status": "auto_b",
                            })
                    else:
                        cdict = {
                            "table": "支援一覧",
                            "group": "",
                            "row": f"{rk} <-> {ck}",
                            "row_id": f"matrix:{rk}::{ck}",
                            "field": col_name,
                            "field_type": "matrix_u8",
                            "identity_anchor": {"kind": "matrix", "reliable": True},
                            "base": bv,
                            "incoming": iv,
                            "ours": ov,
                            "resolvable": True,
                            "reason": "both mods changed compatibility value",
                        }
                        if conflict_resolver is not None:
                            choice = conflict_resolver(cdict)
                            if choice == "A":
                                vec.append(iv)
                            elif choice == "B":
                                vec.append(ov)
                            elif choice == "BASE":
                                vec.append(bv)
                            else:
                                conflicts.append(cdict)
                                vec.append(iv)
                        else:
                            conflicts.append(cdict)
                            vec.append(iv)
                elif rk in i_idx and ck in i_idx:
                    vec.append(int(i_rows_by_k[rk].values[col_name][i_idx[ck]]))
                elif rk in o_idx and ck in o_idx:
                    vec.append(int(o_rows_by_k[rk].values[col_name][o_idx[ck]]))
                else:
                    vec.append(0)
            template.values[col_name] = vec
            new_sup_rows.append(template)

        m_sup.rows = new_sup_rows

    # Merge and validate all remaining sub-tables in Reliance.bin with the shared 3-way table validator/merger
    _merge_tables_three_way(
        br,
        ir,
        or_,
        out_r,
        conflicts,
        skip_tables=frozenset({"支援一覧"}),
        conflict_resolver=conflict_resolver,
        events=events,
        strict_identity=strict_identity,
        reject_new_tables=strict_identity,
    )
    return out_r, conflicts, dim


def merge_gamedata_dirs(
    vanilla_gamedata_dir: Path,
    incoming_gamedata_dir: Path,
    ours_gamedata_dir: Path,
    out_gamedata_dir: Path,
) -> dict[str, Any]:
    """Merge all GameData/*.bin files from two mods against a vanilla baseline.

    Automatically invokes `merge_person_and_reliance` when Person/Reliance are
    involved and `merge_bin_three_way` for all other tables (supporting middle
    insertions & anonymous rows).
    """
    out_gamedata_dir.mkdir(parents=True, exist_ok=True)
    inc_bins = {
        p.relative_to(incoming_gamedata_dir).as_posix(): p
        for p in sorted(incoming_gamedata_dir.rglob("*.bin"))
        if p.name != "Data.bin"
    }
    ours_bins = {
        p.relative_to(ours_gamedata_dir).as_posix(): p
        for p in sorted(ours_gamedata_dir.rglob("*.bin"))
        if p.name != "Data.bin"
    }
    all_rels = sorted(set(inc_bins) | set(ours_bins))

    report: dict[str, Any] = {
        "merged_files": [],
        "copied_from_incoming": [],
        "copied_from_ours": [],
        "slot_remaps": {},
        "reliance_matrix_dim": None,
        "conflicts": [],
    }

    handled: set[str] = set()
    # Coordinated Person.bin + Reliance.bin merge
    if "Person.bin" in inc_bins and "Person.bin" in ours_bins:
        vp = vanilla_gamedata_dir / "Person.bin"
        vr = vanilla_gamedata_dir / "Reliance.bin"
        ir_p = inc_bins.get("Reliance.bin")
        or_p = ours_bins.get("Reliance.bin")
        if ir_p is not None and or_p is not None and vr.is_file():
            mp_bytes, mr_bytes, pr_info = merge_person_and_reliance(
                vp.read_bytes(),
                inc_bins["Person.bin"].read_bytes(),
                ours_bins["Person.bin"].read_bytes(),
                vr.read_bytes(),
                ir_p.read_bytes(),
                or_p.read_bytes(),
            )
            (out_gamedata_dir / "Person.bin").write_bytes(mp_bytes)
            assert mr_bytes is not None
            (out_gamedata_dir / "Reliance.bin").write_bytes(mr_bytes)
            report["merged_files"].extend(["Person.bin", "Reliance.bin"])
            report["slot_remaps"] = pr_info.get("slot_remaps", {})
            report["reliance_matrix_dim"] = pr_info.get("reliance", {}).get("matrix_dim")
            for c in pr_info.get("person", {}).get("conflicts", []):
                report["conflicts"].append({"file": "Person.bin", **c})
            for c in pr_info.get("reliance", {}).get("conflicts", []):
                report["conflicts"].append({"file": "Reliance.bin", **c})
            handled.update({"Person.bin", "Reliance.bin"})
        elif vp.is_file():
            mp_bytes, _mr, pr_info = merge_person_and_reliance(
                vp.read_bytes(),
                inc_bins["Person.bin"].read_bytes(),
                ours_bins["Person.bin"].read_bytes(),
            )
            (out_gamedata_dir / "Person.bin").write_bytes(mp_bytes)
            report["merged_files"].append("Person.bin")
            report["slot_remaps"] = pr_info.get("slot_remaps", {})
            for c in pr_info.get("person", {}).get("conflicts", []):
                report["conflicts"].append({"file": "Person.bin", **c})
            handled.add("Person.bin")

    for rel in all_rels:
        if rel in handled:
            continue
        dest = out_gamedata_dir / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        ip = inc_bins.get(rel)
        op = ours_bins.get(rel)
        vp = vanilla_gamedata_dir / rel
        if ip is not None and op is not None and vp.is_file():
            m_bytes, info = merge_bin_three_way(vp.read_bytes(), ip.read_bytes(), op.read_bytes())
            dest.write_bytes(m_bytes)
            report["merged_files"].append(rel)
            for c in info.get("conflicts", []):
                report["conflicts"].append({"file": rel, **c})
        elif ip is not None:
            dest.write_bytes(ip.read_bytes())
            report["copied_from_incoming"].append(rel)
        elif op is not None:
            dest.write_bytes(op.read_bytes())
            report["copied_from_ours"].append(rel)

    return report


# ---------------------------------------------------------------------------
# SARC + BNTX Texture Atlas Adapter (Layout/Textures/Face*.arc.zst & Icon_*.arc.zst)
# ---------------------------------------------------------------------------

def _hash_sarc_name(name: str, key: int = 0x65) -> int:
    h = 0
    for b in name.encode("utf-8"):
        h = (h * key + b) & 0xFFFFFFFF
    return h


def parse_sarc(raw: bytes) -> dict[str, bytes]:
    """Parse an uncompressed SARC archive into `{entry_name: entry_bytes}`."""
    if len(raw) < 0x20 or raw[:4] != b"SARC":
        raise ValueError("无效的 SARC 文件头")
    hdr_len, bom, _fsz, data_off, _unk = struct.unpack_from("<HHIII", raw, 4)
    if bom != 0xFEFF or hdr_len != 0x14:
        raise ValueError("不支持的 SARC 字节序或文件头长度")
    sfat_off = 0x14
    if raw[sfat_off:sfat_off + 4] != b"SFAT":
        raise ValueError("SARC 缺少 SFAT 节")
    sfat_hdr, node_cnt, hash_key = struct.unpack_from("<HHI", raw, sfat_off + 4)
    nodes_off = sfat_off + sfat_hdr
    sfnt_off = nodes_off + node_cnt * 16
    if raw[sfnt_off:sfnt_off + 4] != b"SFNT":
        raise ValueError("SARC 缺少 SFNT 节")
    sfnt_hdr = struct.unpack_from("<H", raw, sfnt_off + 4)[0]
    str_base = sfnt_off + sfnt_hdr

    entries: dict[str, bytes] = {}
    for i in range(node_cnt):
        nh, attr, start, end = struct.unpack_from("<IIII", raw, nodes_off + i * 16)
        if attr & 0x01000000:
            noff = str_base + (attr & 0xFFFF) * 4
            nend = raw.find(b"\0", noff)
            name = raw[noff:nend].decode("utf-8")
        else:
            name = f"hash_{nh:08x}"
        entries[name] = raw[data_off + start : data_off + end]
    return entries


def build_sarc(entries: dict[str, bytes], *, align: int = 0x1000) -> bytes:
    """Build a valid SARC archive from `{entry_name: entry_bytes}`."""
    items = sorted(entries.items(), key=lambda kv: _hash_sarc_name(kv[0]))
    sfat_nodes: list[tuple[int, int, int, int]] = []
    sfnt_bytes = bytearray()
    data_bytes = bytearray()

    for idx, (name, blob) in enumerate(items):
        # String table entries are 4-byte aligned
        name_off_words = len(sfnt_bytes) // 4
        sfnt_bytes.extend(name.encode("utf-8") + b"\0")
        sfnt_bytes.extend(b"\0" * ((-len(sfnt_bytes)) % 4))

        pad = (-len(data_bytes)) % align
        data_bytes.extend(b"\0" * pad)
        start = len(data_bytes)
        data_bytes.extend(blob)
        end = len(data_bytes)

        attr = 0x01000000 | name_off_words
        sfat_nodes.append((_hash_sarc_name(name), attr, start, end))

    hdr_total = 0x14 + 0x0C + len(sfat_nodes) * 16 + 0x08 + len(sfnt_bytes)
    data_off = (hdr_total + align - 1) & ~(align - 1)
    file_size = data_off + len(data_bytes)

    out = bytearray()
    out.extend(struct.pack("<4sHHIII", b"SARC", 0x14, 0xFEFF, file_size, data_off, 0x100))
    out.extend(struct.pack("<4sHHI", b"SFAT", 0x0C, len(sfat_nodes), 0x65))
    for nh, attr, start, end in sfat_nodes:
        out.extend(struct.pack("<IIII", nh, attr, start, end))
    out.extend(struct.pack("<4sHH", b"SFNT", 0x08, 0))
    out.extend(sfnt_bytes)
    out.extend(b"\0" * (data_off - len(out)))
    out.extend(data_bytes)
    return bytes(out)


def _resdic_bit(key: bytes, ref_bit: int) -> int:
    byte_idx = ref_bit >> 3
    if byte_idx >= len(key):
        return 0
    return (key[len(key) - 1 - byte_idx] >> (ref_bit & 7)) & 1


def _build_resdic_nodes(keys: list[bytes]) -> list[tuple[int, int, int, bytes]]:
    """Build Nintendo nn::util::ResDic Patricia trie nodes for a list of unique UTF-8 keys.

    Returns a list of `len(keys) + 1` nodes: `(ref_bit, left_idx, right_idx, key_bytes)`.
    Node 0 is the sentinel root (`ref_bit = -1`).
    """
    nodes: list[list[Any]] = [[-1, 0, 0, b""]]
    if not keys:
        return [tuple(nodes[0])]  # type: ignore[list-item]

    for idx, key in enumerate(keys, start=1):
        nodes.append([0, idx, idx, key])
        cur = nodes[0][1]
        prev = 0
        while nodes[cur][0] > nodes[prev][0]:
            prev = cur
            cur = nodes[cur][2] if _resdic_bit(key, nodes[cur][0]) else nodes[cur][1]
        existing = nodes[cur][3]
        if existing == key:
            raise ValueError(f"Duplicate BNTX texture name: {key!r}")
        max_bits = max(len(key), len(existing), 1) * 8
        diff_bit = 0
        while diff_bit < max_bits and _resdic_bit(key, diff_bit) == _resdic_bit(existing, diff_bit):
            diff_bit += 1
        nodes[idx][0] = diff_bit

        # Find insertion parent where ref_bit < diff_bit
        cur = nodes[0][1]
        parent = 0
        while nodes[cur][0] > nodes[parent][0] and nodes[cur][0] < diff_bit:
            parent = cur
            cur = nodes[cur][2] if _resdic_bit(key, nodes[cur][0]) else nodes[cur][1]

        if _resdic_bit(key, diff_bit):
            nodes[idx][1] = cur
            nodes[idx][2] = idx
        else:
            nodes[idx][1] = idx
            nodes[idx][2] = cur

        if parent == 0:
            nodes[0][1] = idx
        elif _resdic_bit(key, nodes[parent][0]):
            nodes[parent][2] = idx
        else:
            nodes[parent][1] = idx

    return [(n[0], n[1], n[2], n[3]) for n in nodes]


def parse_bntx(bntx: bytes) -> dict[str, Any]:
    """Parse a Nintendo Switch BNTX binary into container metadata + per-texture BRTI & pixel blobs."""
    if len(bntx) < 0x40 or bntx[:4] != b"BNTX":
        raise ValueError("无效的 BNTX 文件头")
    version, bom, align_log, target_addr = struct.unpack_from("<IHBB", bntx, 8)
    fname_off, flag, str_blk_off, rlt_off, file_size = struct.unpack_from("<IHHII", bntx, 0x10)
    nx_magic, tex_cnt, info_ptrs_off, data_blk_off, dict_off, str_sz = struct.unpack_from("<4sIQQQI", bntx, 0x20)

    fname_len = struct.unpack_from("<H", bntx, fname_off - 2)[0]
    container_name = bntx[fname_off : fname_off + fname_len].decode("utf-8")
    brtd_sz = struct.unpack_from("<Q", bntx, data_blk_off + 8)[0]
    brtd_end = data_blk_off + brtd_sz

    raw_items: list[dict[str, Any]] = []
    for i in range(tex_cnt):
        bo = struct.unpack_from("<Q", bntx, info_ptrs_off + i * 8)[0]
        if bntx[bo:bo + 4] != b"BRTI":
            raise ValueError(f"纹理 {i} 缺少 BRTI 头")
        blk_sz = struct.unpack_from("<I", bntx, bo + 4)[0]
        next_blk = struct.unpack_from("<Q", bntx, bo + 8)[0]
        image_size, alignment = struct.unpack_from("<II", bntx, bo + 0x50)
        name_off = struct.unpack_from("<Q", bntx, bo + 0x60)[0]
        nlen = struct.unpack_from("<H", bntx, name_off)[0]
        tname = bntx[name_off + 2 : name_off + 2 + nlen].decode("utf-8")
        mip_cnt = struct.unpack_from("<I", bntx, bo + 0x30)[0]
        mip_arr_off = struct.unpack_from("<Q", bntx, bo + 0x70)[0]
        mips = list(struct.unpack_from("<" + "Q" * mip_cnt, bntx, mip_arr_off))
        raw_items.append({
            "index": i,
            "name": tname,
            "bo": bo,
            "blk_sz": blk_sz,
            "next_blk": next_blk,
            "image_size": image_size,
            "alignment": max(1, alignment),
            "mip_cnt": mip_cnt,
            "mips": mips,
        })

    # Compute exact byte span of each texture's mip payload inside BRTD
    sorted_by_mip = sorted(raw_items, key=lambda x: x["mips"][0])
    for pos, item in enumerate(sorted_by_mip):
        start = item["mips"][0]
        end = sorted_by_mip[pos + 1]["mips"][0] if pos + 1 < len(sorted_by_mip) else brtd_end
        if item["image_size"] > 0 and start + item["image_size"] <= end:
            span = item["image_size"]
        else:
            span = end - start
        item["rel_mips"] = [m - start for m in item["mips"]]
        item["data"] = bntx[start : start + span]
        bo = item["bo"]
        # Store exact BRTI block bytes (680 + mip table + user/view buffers up to blk_sz or next_blk)
        brti_end = bo + (item["next_blk"] if item["next_blk"] else item["blk_sz"])
        item["brti_raw"] = bntx[bo : brti_end]

    return {
        "version": version,
        "bom": bom,
        "align_log": align_log,
        "target_addr": target_addr,
        "flag": flag,
        "nx_magic": nx_magic,
        "container_name": container_name,
        "prefix_header": bntx[0x40:info_ptrs_off],
        "textures": raw_items,
    }


def build_bntx(parsed: dict[str, Any]) -> bytes:
    """Rebuild a valid BNTX binary (including _STR, _DIC, BRTI, BRTD, _RLT) from parsed textures."""
    textures = parsed["textures"]
    tex_cnt = len(textures)
    info_ptrs_off = 0x40 + len(parsed["prefix_header"])

    # 1. Build _STR pool: empty string for sentinel, container name, and unique texture names
    str_pool = bytearray()
    str_offsets: dict[str, int] = {}

    def _intern_str(s: str, *, include_empty: bool = False) -> int:
        if s in str_offsets and not (include_empty and s == ""):
            return str_offsets[s]
        raw = s.encode("utf-8")
        str_pool.extend(b"\0" * ((-len(str_pool)) % 2))
        pos = len(str_pool)
        str_pool.extend(struct.pack("<H", len(raw)) + raw + b"\0")
        str_offsets[s] = pos
        return pos

    _intern_str("", include_empty=True)
    cname_rel = _intern_str(parsed["container_name"])
    tname_rels = [_intern_str(t["name"]) for t in textures]
    str_pool.extend(b"\0" * ((-len(str_pool)) % 8))

    str_blk_off = info_ptrs_off + tex_cnt * 8
    str_hdr_size = 0x18
    str_total_blk = str_hdr_size + len(str_pool)
    str_data_base = str_blk_off + str_hdr_size

    # 2. Build _DIC immediately after _STR
    dict_off = str_blk_off + str_total_blk
    dict_nodes = _build_resdic_nodes([t["name"].encode("utf-8") for t in textures])
    dict_sz = 8 + len(dict_nodes) * 16

    # 3. Place BRTI blocks (8-byte aligned after _DIC)
    brti_cursor = (dict_off + dict_sz + 7) & ~7
    brti_offsets: list[int] = []
    for t in textures:
        brti_offsets.append(brti_cursor)
        brti_cursor = (brti_cursor + len(t["brti_raw"]) + 7) & ~7

    # 4. Place BRTD block aligned so first texture's pixels start at 4KB boundary
    data_blk_off = ((brti_cursor + 0x10 + 0xFFF) & ~0xFFF) - 0x10
    if data_blk_off < brti_cursor:
        data_blk_off += 0x1000

    brtd_buf = bytearray(b"BRTD" + bytes(12))
    mip_abs_lists: list[list[int]] = []
    for t in textures:
        align = max(16, int(t.get("alignment", 512)))
        cur_abs = data_blk_off + len(brtd_buf)
        pad = (-cur_abs) % align
        brtd_buf.extend(bytes(pad))
        tex_start = data_blk_off + len(brtd_buf)
        brtd_buf.extend(t["data"])
        mip_abs_lists.append([tex_start + rm for rm in t["rel_mips"]])
    # Pad BRTD to 4KB boundary before _RLT
    tail_pad = (-(data_blk_off + len(brtd_buf))) % 0x1000
    brtd_buf.extend(bytes(tail_pad))
    struct.pack_into("<Q", brtd_buf, 8, len(brtd_buf))

    rlt_off = data_blk_off + len(brtd_buf)

    # 5. Assemble section 0 buffer [0 .. data_blk_off)
    out = bytearray(rlt_off)
    out[0x40:info_ptrs_off] = parsed["prefix_header"]
    struct.pack_into(
        "<4sIIHBB",
        out,
        0,
        b"BNTX",
        0,
        parsed["version"],
        parsed["bom"],
        parsed["align_log"],
        parsed["target_addr"],
    )
    struct.pack_into(
        "<IHHII",
        out,
        0x10,
        str_data_base + cname_rel + 2,
        parsed["flag"],
        str_blk_off,
        rlt_off,
        0,  # filled after _RLT
    )
    struct.pack_into(
        "<4sIQQQI",
        out,
        0x20,
        parsed["nx_magic"],
        tex_cnt,
        info_ptrs_off,
        data_blk_off,
        dict_off,
        0x58,
    )

    for i, bo in enumerate(brti_offsets):
        struct.pack_into("<Q", out, info_ptrs_off + i * 8, bo)

    # Write _STR header & pool
    struct.pack_into("<4sIIQQ", out, str_blk_off, b"_STR", str_total_blk, str_total_blk, len(str_offsets) - 1, 0)
    out[str_data_base : str_data_base + len(str_pool)] = str_pool

    # Write _DIC
    struct.pack_into("<4sI", out, dict_off, b"_DIC", tex_cnt)
    for ni, (ref, left, right, key_b) in enumerate(dict_nodes):
        s_rel = str_offsets[key_b.decode("utf-8")]
        struct.pack_into("<iHHQ", out, dict_off + 8 + ni * 16, ref, left, right, str_data_base + s_rel)

    # Write BRTI blocks & relocate internal pointers
    for i, t in enumerate(textures):
        bo = brti_offsets[i]
        raw = bytearray(t["brti_raw"])
        next_blk = (brti_offsets[i + 1] - bo) if i + 1 < tex_cnt else 0
        struct.pack_into("<IQ", raw, 4, len(raw), next_blk)
        struct.pack_into("<Q", raw, 0x60, str_data_base + tname_rels[i])
        struct.pack_into("<Q", raw, 0x68, 0x20)
        struct.pack_into("<Q", raw, 0x70, bo + 0x2A0)
        struct.pack_into("<Q", raw, 0x80, bo + 0xA0)
        struct.pack_into("<Q", raw, 0x88, bo + 0x1A0)
        for mi, m_abs in enumerate(mip_abs_lists[i]):
            struct.pack_into("<Q", raw, 0x2A0 + mi * 8, m_abs)
        out[bo : bo + len(raw)] = raw

    out[data_blk_off : data_blk_off + len(brtd_buf)] = brtd_buf

    # 6. Build _RLT entries (grouped into contiguous runs with step=1, count<=255)
    sec0_ptrs: list[int] = [
        0x28, 0x30, 0x38,  # info_ptrs, data_blk, dict_off
    ]
    sec0_ptrs.extend(info_ptrs_off + i * 8 for i in range(tex_cnt))
    sec0_ptrs.extend(dict_off + 8 + ni * 16 + 8 for ni in range(len(dict_nodes)))
    for bo in brti_offsets:
        sec0_ptrs.extend([bo + 0x60, bo + 0x68, bo + 0x70, bo + 0x80, bo + 0x88])
    sec0_ptrs.sort()

    sec1_ptrs: list[int] = [0x10]  # 0x10 is fname_off? Wait: sec1 covers BRTD offsets in mip tables
    sec1_ptrs = []
    for i, bo in enumerate(brti_offsets):
        for mi in range(len(mip_abs_lists[i])):
            sec1_ptrs.append(bo + 0x2A0 + mi * 8)
    sec1_ptrs.sort()

    def _pack_rlt_runs(ptrs: list[int]) -> list[tuple[int, int, int, int]]:
        if not ptrs:
            return []
        runs: list[tuple[int, int, int, int]] = []
        idx = 0
        while idx < len(ptrs):
            start = ptrs[idx]
            cnt = 1
            while idx + cnt < len(ptrs) and cnt < 255 and ptrs[idx + cnt] == ptrs[idx + cnt - 1] + 8:
                cnt += 1
            runs.append((start, 1, cnt, 0))
            idx += cnt
        return runs

    rlt_e0 = _pack_rlt_runs(sec0_ptrs)
    rlt_e1 = _pack_rlt_runs(sec1_ptrs)
    all_runs = rlt_e0 + rlt_e1

    rlt_buf = bytearray()
    rlt_buf.extend(struct.pack("<4sII", b"_RLT", rlt_off, 2))
    rlt_buf.extend(bytes(4))
    rlt_buf.extend(struct.pack("<QIIII", 0, 0, data_blk_off, 0, len(rlt_e0)))
    rlt_buf.extend(struct.pack("<QIIII", 0, data_blk_off, len(brtd_buf), len(rlt_e0), len(rlt_e1)))
    for pos, scnt, ocnt, pad in all_runs:
        rlt_buf.extend(struct.pack("<IHBB", pos, scnt, ocnt, pad))

    out.extend(rlt_buf)
    struct.pack_into("<I", out, 0x1C, len(out))
    return bytes(out)


def merge_bntx(
    base_bntx: bytes | None,
    incoming_bntx: bytes,
    ours_bntx: bytes,
) -> tuple[bytes, dict[str, Any]]:
    """Three-way merge `ours_bntx` textures onto `incoming_bntx`."""
    inc_p = parse_bntx(incoming_bntx)
    ours_p = parse_bntx(ours_bntx)
    base_map: dict[str, bytes] = {}
    if base_bntx is not None:
        base_p = parse_bntx(base_bntx)
        base_map = {t["name"]: hashlib.sha256(t["data"]).digest() for t in base_p["textures"]}

    inc_by_name = {t["name"]: i for i, t in enumerate(inc_p["textures"])}
    merged_textures = copy.deepcopy(inc_p["textures"])
    added: list[str] = []
    updated: list[str] = []
    conflicts: list[str] = []

    for ot in ours_p["textures"]:
        name = ot["name"]
        o_hash = hashlib.sha256(ot["data"]).digest()
        b_hash = base_map.get(name)
        if name not in inc_by_name:
            if b_hash is None:
                merged_textures.append(copy.deepcopy(ot))
                added.append(name)
            continue
        i_idx = inc_by_name[name]
        i_hash = hashlib.sha256(merged_textures[i_idx]["data"]).digest()
        if o_hash == i_hash or (b_hash is not None and o_hash == b_hash):
            continue
        if b_hash is not None and i_hash == b_hash:
            merged_textures[i_idx] = copy.deepcopy(ot)
            updated.append(name)
        else:
            conflicts.append(name)

    inc_p["textures"] = merged_textures
    rebuilt = build_bntx(inc_p)
    return rebuilt, {"added": added, "updated": updated, "conflicts": conflicts}


def merge_sarc_bntx(
    base_arc_bytes: bytes | None,
    incoming_arc_bytes: bytes,
    ours_arc_bytes: bytes,
    *,
    compressed: bool = True,
) -> tuple[bytes, dict[str, Any]]:
    """Merge `Layout/Textures/Face*.arc.zst` or `Icon_*.arc.zst` SARC+BNTX archives."""
    def _dec(raw: bytes) -> bytes:
        if not compressed:
            return raw
        if _zstd is None:
            raise RuntimeError("缺少 zstandard 依赖，无法解压 .arc.zst")
        return _zstd.ZstdDecompressor().decompress(raw)

    base_entries = parse_sarc(_dec(base_arc_bytes)) if base_arc_bytes is not None else {}
    inc_entries = parse_sarc(_dec(incoming_arc_bytes))
    ours_entries = parse_sarc(_dec(ours_arc_bytes))

    out_entries = dict(inc_entries)
    summary: dict[str, Any] = {"bntx": {}, "added_entries": [], "conflicts": []}
    for ename, oblob in ours_entries.items():
        if ename not in out_entries:
            out_entries[ename] = oblob
            summary["added_entries"].append(ename)
        elif ename.endswith(".bntx"):
            merged_bntx, info = merge_bntx(base_entries.get(ename), out_entries[ename], oblob)
            out_entries[ename] = merged_bntx
            summary["bntx"][ename] = info
            summary["conflicts"].extend(info["conflicts"])

    sarc_bytes = build_sarc(out_entries)
    if compressed:
        if _zstd is None:
            raise RuntimeError("缺少 zstandard 依赖，无法压缩 .arc.zst")
        sarc_bytes = _zstd.ZstdCompressor(level=12).compress(sarc_bytes)
    return sarc_bytes, summary


# ---------------------------------------------------------------------------
# Route B Spine Portrait Validator & Stager (`UI/Face/<FaceId>/`)
# ---------------------------------------------------------------------------

def validate_spine_portrait_dir(face_dir: Path, expected_face_id: str | None = None) -> dict[str, Any]:
    """Validate a `UI/Face/<Name>/` Spine portrait directory (compressed or uncompressed)."""
    if not face_dir.is_dir():
        raise FileNotFoundError(f"立绘目录不存在: {face_dir}")
    face_id = expected_face_id or face_dir.name
    files = {p.name: p for p in face_dir.iterdir() if p.is_file() and not p.name.startswith("._")}

    def _find_ext(*cands: str) -> Path | None:
        for c in cands:
            if c in files:
                return files[c]
        return None

    skel = _find_ext(f"{face_id}.skel.zst", f"{face_id}.skel")
    atlas = _find_ext(f"{face_id}.atlas.zst", f"{face_id}.atlas")
    bntx = _find_ext(f"{face_id}.bntx.zst", f"{face_id}.bntx")
    spdb = _find_ext(f"{face_id}.spdb")

    missing = [
        lbl
        for lbl, p in (("skel", skel), ("atlas", atlas), ("bntx", bntx), ("spdb", spdb))
        if p is None
    ]
    if missing:
        raise ValueError(f"立绘目录 {face_dir.name} 缺少必需文件 ({face_id}.*): {', '.join(missing)}")

    assert skel is not None and atlas is not None and bntx is not None and spdb is not None
    # Check Spine version string inside skel if zstd/raw readable
    spine_ver = ""
    skel_raw = skel.read_bytes()
    if skel.name.endswith(".zst") and _zstd is not None:
        skel_raw = _zstd.ZstdDecompressor().decompress(skel_raw)
    m_ver = re.search(rb"(\d+\.\d+\.\d+)", skel_raw[:64])
    if m_ver:
        spine_ver = m_ver.group(1).decode("ascii", "replace")

    spdb_raw = spdb.read_bytes()
    spdb_ok = face_id.encode("utf-8") in spdb_raw

    return {
        "face_id": face_id,
        "spine_version": spine_ver or "unknown",
        "spdb_matched": spdb_ok,
        "files": {
            "skel": skel,
            "atlas": atlas,
            "bntx": bntx,
            "spdb": spdb,
        },
    }


def stage_spine_portrait(
    src_dir: Path,
    dest_romfs_root: Path,
    face_id: str,
) -> list[Path]:
    """Validate and copy/compress a Spine portrait bundle into `<dest_romfs_root>/UI/Face/<face_id>/`."""
    info = validate_spine_portrait_dir(src_dir, expected_face_id=face_id)
    out_dir = dest_romfs_root / "UI" / "Face" / face_id
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for kind, src_path in info["files"].items():
        raw = src_path.read_bytes()
        if kind == "spdb":
            target = out_dir / f"{face_id}.spdb"
            target.write_bytes(raw)
        else:
            target = out_dir / f"{face_id}.{kind}.zst"
            if src_path.name.endswith(".zst"):
                target.write_bytes(raw)
            else:
                if _zstd is None:
                    raise RuntimeError("缺少 zstandard 依赖，无法压缩 Spine 资产")
                target.write_bytes(_zstd.ZstdCompressor(level=12).compress(raw))
        written.append(target)
    return written
