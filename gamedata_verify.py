"""gamedata_verify.py - Independent raw binary validator for FEFW GameData .bin files.

Depends only on the Python standard library so core modules can validate raw bytes
without importing gamedata_bin.py (shared-bug isolation) or the mod_tool.py CLI.
"""
from __future__ import annotations

import struct
from typing import Any


_RAW_VERSIONS = (0x20220209, 0x20251201)


def _raw_cstr_in_pool(raw: bytes, ptr: int, str_pool_start: int, *, context: str) -> str:
    if ptr == 0:
        return ""
    abs_pos = 32 + ptr
    if abs_pos < str_pool_start or abs_pos >= len(raw):
        raise ValueError(f"{context}: string pointer 0x{ptr:x} outside string pool [0x{str_pool_start:x}, 0x{len(raw):x})")
    end = raw.find(b"\x00", abs_pos)
    if end < 0:
        raise ValueError(f"{context}: unterminated string at 0x{abs_pos:x}")
    return raw[abs_pos:end].decode("utf-8", "replace")


def verify_raw_bin_bytes(raw: bytes) -> dict[str, Any]:
    """Independently parse and validate raw GameData .bin bytes without gamedata_bin.

    Verifies container bounds, relocation table integrity, sheet directory consistency,
    and every `ref` field pointer (must be relocated and land on an exact same-table row start).
    """
    if len(raw) < 32:
        raise ValueError(f"File too small ({len(raw)} bytes) for GameData bin")
    file_size, data_size, ptr_cnt, sheet_cnt = struct.unpack_from("<4I", raw, 0)
    if file_size != len(raw):
        raise ValueError(f"Header file_size {file_size} != actual {len(raw)}")
    data_end = 32 + data_size
    ptr_end = data_end + ptr_cnt * 8
    sheet_end = ptr_end + sheet_cnt * 8
    if not (32 < data_end <= ptr_end <= sheet_end <= len(raw)):
        raise ValueError(
            f"Invalid section bounds: data_end={data_end}, ptr_end={ptr_end}, sheet_end={sheet_end}, len={len(raw)}"
        )

    relocs = struct.unpack_from(f"<{ptr_cnt}Q", raw, data_end) if ptr_cnt else ()
    reloc_set = set(relocs)
    if len(reloc_set) != len(relocs):
        raise ValueError("Duplicate relocation offset in pointer table")
    for off in relocs:
        if off % 8 != 0 or off + 8 > data_size:
            raise ValueError(f"Invalid relocation source offset 0x{off:x} (data_size=0x{data_size:x})")
        target = struct.unpack_from("<Q", raw, 32 + off)[0]
        abs_target = 32 + target
        if not (32 <= abs_target < data_end or sheet_end <= abs_target < len(raw)):
            raise ValueError(
                f"Relocation at 0x{off:x} target 0x{abs_target:x} outside data/string regions"
            )

    table_metas: list[tuple[int, int, int, str, int, int, int, int]] = []
    seen_sheet_doffs: set[int] = set()
    for s in range(sheet_cnt):
        doff, soff = struct.unpack_from("<II", raw, ptr_end + s * 8)
        if doff in seen_sheet_doffs:
            raise ValueError(f"Duplicate sheet directory entry at data offset 0x{doff:x}")
        seen_sheet_doffs.add(doff)
        if doff + 48 > data_size or sheet_end + soff >= len(raw):
            raise ValueError(f"Sheet directory entry {s} out of bounds (doff=0x{doff:x}, soff=0x{soff:x})")
        s_end = raw.find(b"\x00", sheet_end + soff)
        if s_end < 0:
            raise ValueError(f"Unterminated sheet directory name at index {s}")
        sheet_name = raw[sheet_end + soff:s_end].decode("utf-8", "replace")
        rec_name_ptr = struct.unpack_from("<Q", raw, 32 + doff + 8)[0]
        rec_name = _raw_cstr_in_pool(raw, rec_name_ptr, sheet_end, context=f"sheet[{s}]")
        if rec_name != sheet_name:
            raise ValueError(f"Sheet directory entry {s} name mismatch: dir={sheet_name!r} != record={rec_name!r}")

        if doff < 32:
            continue
        q4, q5 = struct.unpack_from("<QQ", raw, 32 + doff + 32)
        if q4 == doff - 32 and q4 + 32 <= data_size:
            kv, tname_ptr, row_size, field_cnt, fields_ptr = struct.unpack_from("<QQIIQ", raw, 32 + q4)
            kind = kv >> 32
            ver = kv & 0xFFFFFFFF
            if kind in (1, 2) and ver in _RAW_VERSIONS:
                tname = _raw_cstr_in_pool(raw, tname_ptr, sheet_end, context=f"table_desc@0x{q4:x}")
                table_metas.append((doff, ver, kind, tname, row_size, field_cnt, fields_ptr, q5))

    table_metas.sort(key=lambda x: x[0])
    tables_summary: dict[str, Any] = {}
    for doff, ver, kind, tname, row_size, field_cnt, fields_ptr, rows_ptr in table_metas:
        if fields_ptr + field_cnt * 32 > data_size:
            raise ValueError(f"Table {tname!r} field descriptors out of bounds")
        seen_names: set[str] = set()
        ref_fields: list[tuple[str, int, int]] = []
        min_field_off: int | None = None
        for k in range(field_cnt):
            np_, tp, _extra, fsz, foff = struct.unpack_from("<QQQII", raw, 32 + fields_ptr + k * 32)
            fname = _raw_cstr_in_pool(raw, np_, sheet_end, context=f"{tname}.field[{k}].name")
            ftype = _raw_cstr_in_pool(raw, tp, sheet_end, context=f"{tname}.field[{k}].type")
            if foff + fsz > row_size:
                raise ValueError(f"Table {tname!r} field {fname!r} exceeds row_size {row_size}")
            if min_field_off is None or foff < min_field_off:
                min_field_off = foff
            uname = fname
            occ = 2
            while uname in seen_names:
                uname = f"{fname}#{occ}"
                occ += 1
            seen_names.add(uname)
            if ftype == "ref":
                if fsz != 8:
                    raise ValueError(f"Table {tname!r} ref field {uname!r} has unexpected size {fsz}")
                ref_fields.append((uname, foff, fsz))
        has_row_header = (min_field_off is None) or (min_field_off >= 32)

        count = struct.unpack_from("<H", raw, 32 + doff + 18)[0]
        refs_map: dict[tuple[str, str], str] = {}
        ref_counts: dict[str, int] = {uname: 0 for uname, _, _ in ref_fields}
        row_count = 0
        group_count = 0

        if kind == 1:
            row_count = count
            if count > 0 and rows_ptr + count * row_size > data_size:
                raise ValueError(f"Table {tname!r} rows out of bounds")
            valid_row_starts: dict[int, str] = {}
            for r in range(count):
                roff = rows_ptr + r * row_size
                if has_row_header:
                    kp = struct.unpack_from("<Q", raw, 32 + roff + 8)[0]
                    rkey = _raw_cstr_in_pool(raw, kp, sheet_end, context=f"{tname}.row[{r}].key")
                else:
                    rkey = ""
                valid_row_starts[roff] = rkey
            for r in range(count):
                roff = rows_ptr + r * row_size
                rkey = valid_row_starts[roff]
                for uname, foff, _fsz in ref_fields:
                    field_doff = roff + foff
                    raw_ptr = struct.unpack_from("<Q", raw, 32 + field_doff)[0]
                    if raw_ptr == 0:
                        if field_doff in reloc_set:
                            raise ValueError(
                                f"Table {tname!r} row {rkey!r} field {uname!r} has null ref registered in relocs"
                            )
                        continue
                    if field_doff not in reloc_set:
                        raise ValueError(
                            f"Table {tname!r} row {rkey!r} field {uname!r} non-zero ref 0x{raw_ptr:x} missing relocation"
                        )
                    if raw_ptr not in valid_row_starts:
                        raise ValueError(
                            f"Table {tname!r} row {rkey!r} field {uname!r} ref 0x{raw_ptr:x} is not a same-table row start"
                        )
                    target_key = valid_row_starts[raw_ptr]
                    if not target_key:
                        raise ValueError(
                            f"Table {tname!r} row {rkey!r} field {uname!r} ref 0x{raw_ptr:x} targets empty-key row"
                        )
                    refs_map[(rkey or f"#{r}", uname)] = target_key
                    ref_counts[uname] += 1
        else:
            group_count = count
            ghdr_sz = 48 if ver == 0x20251201 else 40
            if count > 0 and rows_ptr + count * ghdr_sz > data_size:
                raise ValueError(f"Table {tname!r} group headers out of bounds")
            valid_row_starts = {}
            group_spans: list[tuple[str, int, int]] = []
            for g in range(count):
                goff = rows_ptr + g * ghdr_sz
                gname_ptr = struct.unpack_from("<Q", raw, 32 + goff + 8)[0]
                gname = _raw_cstr_in_pool(raw, gname_ptr, sheet_end, context=f"{tname}.group[{g}].name")
                sub_cnt = struct.unpack_from("<H", raw, 32 + goff + 18)[0]
                sub_ptr = struct.unpack_from("<Q", raw, 32 + goff + 32)[0]
                row_count += sub_cnt
                if sub_cnt > 0:
                    if sub_ptr == 0 or sub_ptr + sub_cnt * row_size > data_size:
                        raise ValueError(f"Table {tname!r} group {gname!r} rows out of bounds")
                    group_spans.append((gname, sub_ptr, sub_cnt))
                    for r in range(sub_cnt):
                        roff = sub_ptr + r * row_size
                        if has_row_header:
                            kp = struct.unpack_from("<Q", raw, 32 + roff + 8)[0]
                            valid_row_starts[roff] = _raw_cstr_in_pool(
                                raw, kp, sheet_end, context=f"{tname}.{gname}[{r}].key"
                            )
                        else:
                            valid_row_starts[roff] = ""
            if ref_fields:
                for gname, sub_ptr, sub_cnt in group_spans:
                    for r in range(sub_cnt):
                        roff = sub_ptr + r * row_size
                        rkey = valid_row_starts[roff]
                        for uname, foff, _fsz in ref_fields:
                            field_doff = roff + foff
                            raw_ptr = struct.unpack_from("<Q", raw, 32 + field_doff)[0]
                            if raw_ptr == 0:
                                if field_doff in reloc_set:
                                    raise ValueError(
                                        f"Table {tname!r} group {gname!r} row {rkey!r} field {uname!r} null ref in relocs"
                                    )
                                continue
                            if field_doff not in reloc_set:
                                raise ValueError(
                                    f"Table {tname!r} group {gname!r} row {rkey!r} field {uname!r} ref missing relocation"
                                )
                            if raw_ptr not in valid_row_starts:
                                raise ValueError(
                                    f"Table {tname!r} group {gname!r} row {rkey!r} field {uname!r} ref 0x{raw_ptr:x} invalid"
                                )
                            target_key = valid_row_starts[raw_ptr]
                            if not target_key:
                                raise ValueError(
                                    f"Table {tname!r} group {gname!r} row {rkey!r} field {uname!r} ref targets empty key"
                                )
                            refs_map[(f"{gname}:{rkey or f'#{r}'}", uname)] = target_key
                            ref_counts[uname] += 1

        tables_summary[tname] = {
            "kind": kind,
            "version": ver,
            "row_size": row_size,
            "field_count": field_cnt,
            "row_count": row_count,
            "group_count": group_count,
            "refs": refs_map,
            "ref_counts": ref_counts,
        }

    return {
        "file_size": file_size,
        "data_size": data_size,
        "ptr_cnt": ptr_cnt,
        "sheet_cnt": sheet_cnt,
        "tables": tables_summary,
    }
