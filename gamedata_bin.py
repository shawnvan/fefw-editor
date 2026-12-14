"""gamedata_bin.py - generic parser, serializer, and differ for FEFW GameData/*.bin tables.

Binary layout (file offsets; all internal pointers are relative to byte 32):
  0x00  u32 file_size
  0x04  u32 data_size
  0x08  u32 ptr_cnt
  0x0C  u32 sheet_cnt
  0x10  4 x u32 reserved (0, 1, 0, 0)
  0x20  data section (data_size bytes, padded to 8 bytes)
        For each table in the file:
          - FieldDef[field_cnt] (32 bytes each):
              u64 name_ptr, u64 type_ptr, u64 extra, u32 size, u32 offset
          - For kind == 1 (flat table):
              Row[row_cnt] (row_size bytes each, header 32B + field payload)
              plus out-of-line 1D/2D array buffers
          - For kind == 2 (grouped table, e.g. Dispos / Growth):
              GroupHeader[group_cnt] (48 bytes for v0x20251201, 40 bytes for v0x20220209)
              followed by each group's Row[sub_row_cnt] and array buffers
          - TableDesc (32 bytes):
              u64 (kind << 32) | version, u64 name_ptr, u32 row_size, u32 field_cnt, u64 fields_ptr
          - SheetHeader (48 bytes):
              u64 0, u64 name_ptr, u16 0, u16 count, u16 0, u16 0, u64 0, u64 table_desc_ptr, u64 rows_ptr
  +data_size          ptr_cnt x u64 relocation offsets (offsets in data that store pointers)
  +ptr_cnt * 8        sheet_cnt x (u32 data_off, u32 str_pool_off)
  +sheet_cnt * 8      UTF-8 NUL-terminated string pool
"""
from __future__ import annotations

from dataclasses import dataclass, field
import struct
from pathlib import Path
from typing import Any

VERSIONS = (0x20220209, 0x20251201)


@dataclass
class FieldDef:
    name: str
    unique_name: str
    ftype: str
    extra: int
    size: int
    offset: int


@dataclass
class Row:
    key: str
    idx: int
    kind_flag: int
    sub_flag: int
    excel_row: int
    extra_q3: int
    values: dict[str, Any]
    in_sheet_tbl: bool = True


@dataclass
class Group:
    name: str
    idx: int
    sub_flag: int
    excel_row: int
    extra_q3: int
    rows: list[Row] = field(default_factory=list)


@dataclass
class Table:
    name: str
    version: int
    kind: int
    row_size: int
    fields: list[FieldDef]
    rows: list[Row] = field(default_factory=list)
    groups: list[Group] = field(default_factory=list)


@dataclass
class BinFile:
    tables: list[Table]
    header_extra: tuple[int, int, int, int] = (0, 1, 0, 0)

    def table(self, name: str) -> Table | None:
        for t in self.tables:
            if t.name == name:
                return t
        return None


def _cstr(buf: bytes, ptr: int) -> str:
    if not ptr:
        return ""
    at = 32 + ptr
    end = buf.find(b"\x00", at)
    if end < 0:
        end = len(buf)
    return buf[at:end].decode("utf-8", "replace")


def _read_scalar(buf: bytes, pos: int, ftype: str) -> Any:
    if ftype in ("u8", "b8"):
        return buf[pos]
    if ftype == "bool":
        return bool(buf[pos])
    if ftype == "s8":
        return struct.unpack_from("<b", buf, pos)[0]
    if ftype in ("u16", "b16"):
        return struct.unpack_from("<H", buf, pos)[0]
    if ftype == "s16":
        return struct.unpack_from("<h", buf, pos)[0]
    if ftype in ("u32", "b32", "color"):
        return struct.unpack_from("<I", buf, pos)[0]
    if ftype in ("s32", "int"):
        return struct.unpack_from("<i", buf, pos)[0]
    if ftype == "s64":
        return struct.unpack_from("<q", buf, pos)[0]
    if ftype in ("f32", "float"):
        return struct.unpack_from("<f", buf, pos)[0]
    raise ValueError(f"Unsupported scalar field type: {ftype}")


def _write_scalar(buf: bytearray, pos: int, ftype: str, val: Any) -> None:
    if ftype in ("u8", "b8"):
        buf[pos] = int(val) & 0xFF
    elif ftype == "bool":
        buf[pos] = 1 if val else 0
    elif ftype == "s8":
        struct.pack_into("<b", buf, pos, int(val))
    elif ftype in ("u16", "b16"):
        struct.pack_into("<H", buf, pos, int(val) & 0xFFFF)
    elif ftype == "s16":
        struct.pack_into("<h", buf, pos, int(val))
    elif ftype in ("u32", "b32", "color"):
        struct.pack_into("<I", buf, pos, int(val) & 0xFFFFFFFF)
    elif ftype in ("s32", "int"):
        struct.pack_into("<i", buf, pos, int(val))
    elif ftype == "s64":
        struct.pack_into("<q", buf, pos, int(val))
    elif ftype in ("f32", "float"):
        struct.pack_into("<f", buf, pos, float(val))
    else:
        raise ValueError(f"Unsupported scalar field type: {ftype}")


def _read_1d_array(buf: bytes, pos: int, ftype: str) -> list[Any]:
    cnt, stride, _, ptr = struct.unpack_from("<HHIQ", buf, pos)
    if cnt == 0 or ptr == 0:
        return []
    base = 32 + ptr
    if ftype == "u8[]":
        return [buf[base + i * stride] for i in range(cnt)]
    if ftype == "s8[]":
        return [struct.unpack_from("<b", buf, base + i * stride)[0] for i in range(cnt)]
    if ftype == "s16[]":
        return [struct.unpack_from("<h", buf, base + i * stride)[0] for i in range(cnt)]
    if ftype == "int[]":
        return [struct.unpack_from("<i", buf, base + i * stride)[0] for i in range(cnt)]
    if ftype in ("f32[]", "float[]"):
        return [struct.unpack_from("<f", buf, base + i * stride)[0] for i in range(cnt)]
    if ftype in ("string[]", "data[]"):
        return [_cstr(buf, struct.unpack_from("<Q", buf, base + i * stride)[0]) for i in range(cnt)]
    raise ValueError(f"Unsupported 1D array type: {ftype}")


def _read_field(
    buf: bytes,
    row_pos: int,
    fdef: FieldDef,
    *,
    ref_targets: dict[int, str] | None = None,
    reloc_set: set[int] | None = None,
    table_name: str = "",
    row_key: str = "",
) -> Any:
    pos = row_pos + fdef.offset
    ft = fdef.ftype
    if ft == "ref":
        ptr = struct.unpack_from("<Q", buf, pos)[0]
        data_off = pos - 32
        if ptr == 0:
            if reloc_set is not None and data_off in reloc_set:
                raise ValueError(
                    f"Null ref pointer at data offset 0x{data_off:x} is unexpectedly registered in relocs "
                    f"in table {table_name!r} row {row_key!r} field {fdef.unique_name!r}"
                )
            return ""
        if reloc_set is not None and data_off not in reloc_set:
            raise ValueError(
                f"Unrelocated ref pointer at data offset 0x{data_off:x} "
                f"in table {table_name!r} row {row_key!r} field {fdef.unique_name!r}"
            )
        if ref_targets is None or ptr not in ref_targets:
            raise ValueError(
                f"Invalid ref target 0x{ptr:x} (not a same-table row start) "
                f"in table {table_name!r} row {row_key!r} field {fdef.unique_name!r}"
            )
        target_key = ref_targets[ptr]
        if not target_key:
            raise ValueError(
                f"Ref target at 0x{ptr:x} has empty key "
                f"in table {table_name!r} row {row_key!r} field {fdef.unique_name!r}"
            )
        return target_key
    if ft in ("string", "data"):
        return _cstr(buf, struct.unpack_from("<Q", buf, pos)[0])
    if ft.endswith("[]"):
        return _read_1d_array(buf, pos, ft)
    if ft in ("string[,]", "data[,]"):
        cnt1, stride, _, ptr = struct.unpack_from("<HHIQ", buf, pos)
        if cnt1 == 0 or ptr == 0:
            return []
        inner_ft = "string[]" if ft == "string[,]" else "data[]"
        base = 32 + ptr
        return [_read_1d_array(buf, base + i * stride, inner_ft) for i in range(cnt1)]
    return _read_scalar(buf, pos, ft)


def _read_row(
    buf: bytes,
    data_off: int,
    fields: list[FieldDef],
    in_st: set[int] | None = None,
    *,
    ref_targets: dict[int, str] | None = None,
    reloc_set: set[int] | None = None,
    table_name: str = "",
) -> Row:
    pos = 32 + data_off
    _, key_ptr = struct.unpack_from("<QQ", buf, pos)
    idx, kind_flag, sub_flag, excel_row = struct.unpack_from("<4H", buf, pos + 16)
    extra_q3 = struct.unpack_from("<Q", buf, pos + 24)[0]
    key = _cstr(buf, key_ptr)
    values = {
        fdef.unique_name: _read_field(
            buf,
            pos,
            fdef,
            ref_targets=ref_targets,
            reloc_set=reloc_set,
            table_name=table_name,
            row_key=key,
        )
        for fdef in fields
    }
    return Row(
        key=key,
        idx=idx,
        kind_flag=kind_flag,
        sub_flag=sub_flag,
        excel_row=excel_row,
        extra_q3=extra_q3,
        values=values,
        in_sheet_tbl=(data_off in in_st) if in_st is not None else bool(key),
    )


def read_bin(source: bytes | bytearray | str | Path) -> BinFile:
    buf = Path(source).read_bytes() if isinstance(source, (str, Path)) else bytes(source)
    if len(buf) < 32:
        raise ValueError("File too small for GameData bin")
    fs, ds, pc, sc = struct.unpack_from("<4I", buf, 0)
    if fs != len(buf):
        raise ValueError(f"Header file_size {fs} != actual {len(buf)}")
    header_extra = struct.unpack_from("<4I", buf, 16)
    ptr_tbl_pos = 32 + ds
    st = ptr_tbl_pos + pc * 8
    str_pool_start = st + sc * 8
    reloc_set = set(struct.unpack_from(f"<{pc}Q", buf, ptr_tbl_pos)) if pc else set()

    # Locate every table descriptor via its 48-byte SheetHeader in sheet_tbl
    in_st: set[int] = set()
    table_metas = []
    for s in range(sc):
        doff = struct.unpack_from("<I", buf, st + s * 8)[0]
        in_st.add(doff)
        if doff < 32 or doff + 48 > ds:
            continue
        _, _, _, _, q4, q5 = struct.unpack_from("<6Q", buf, 32 + doff)
        if q4 == doff - 32 and q4 < ds:
            td = struct.unpack_from("<QQIIQ", buf, 32 + q4)
            kind = td[0] >> 32
            ver = td[0] & 0xFFFFFFFF
            if kind in (1, 2) and ver in VERSIONS:
                table_metas.append((doff, ver, kind, _cstr(buf, td[1]), td[2], td[3], td[4], q5))

    table_metas.sort(key=lambda x: x[0])
    tables: list[Table] = []
    for doff, ver, kind, tname, row_size, f_cnt, f_ptr, rows_ptr in table_metas:
        fields: list[FieldDef] = []
        seen_names: set[str] = set()
        for k in range(f_cnt):
            np_, tp, extra, sz, foff = struct.unpack_from("<QQQII", buf, 32 + f_ptr + k * 32)
            fname = _cstr(buf, np_)
            uname = fname
            occ = 2
            while uname in seen_names:
                uname = f"{fname}#{occ}"
                occ += 1
            seen_names.add(uname)
            fields.append(FieldDef(fname, uname, _cstr(buf, tp), extra, sz, foff))

        count = struct.unpack_from("<H", buf, 32 + doff + 18)[0]
        has_ref = any(f.ftype == "ref" for f in fields)
        if kind == 1:
            ref_targets: dict[int, str] | None = None
            if has_ref:
                ref_targets = {}
                for r in range(count):
                    roff = rows_ptr + r * row_size
                    if roff + row_size > ds:
                        raise ValueError(f"Row {r} out of bounds in table {tname!r}")
                    kp = struct.unpack_from("<Q", buf, 32 + roff + 8)[0]
                    if kp and (32 + kp < str_pool_start or 32 + kp >= len(buf)):
                        raise ValueError(
                            f"Row {r} key pointer 0x{kp:x} outside string pool in table {tname!r}"
                        )
                    ref_targets[roff] = _cstr(buf, kp)
            rows = [
                _read_row(
                    buf,
                    rows_ptr + r * row_size,
                    fields,
                    in_st,
                    ref_targets=ref_targets,
                    reloc_set=reloc_set,
                    table_name=tname,
                )
                for r in range(count)
            ]
            tables.append(Table(tname, ver, kind, row_size, fields, rows=rows))
        else:
            ghdr_sz = 48 if ver == 0x20251201 else 40
            group_metas: list[tuple[str, int, int, int, int, int, int]] = []
            ref_targets = {} if has_ref else None
            for g in range(count):
                goff = 32 + rows_ptr + g * ghdr_sz
                _, gname_ptr = struct.unpack_from("<QQ", buf, goff)
                gidx, sub_cnt, gsub_flag, gexcel = struct.unpack_from("<4H", buf, goff + 16)
                gextra = struct.unpack_from("<Q", buf, goff + 24)[0]
                sub_ptr = struct.unpack_from("<Q", buf, goff + 32)[0]
                gname = _cstr(buf, gname_ptr)
                group_metas.append((gname, gidx, sub_cnt, gsub_flag, gexcel, gextra, sub_ptr))
                if ref_targets is not None and sub_cnt > 0 and sub_ptr > 0:
                    for r in range(sub_cnt):
                        roff = sub_ptr + r * row_size
                        if roff + row_size > ds:
                            raise ValueError(f"Group {gname!r} row {r} out of bounds in table {tname!r}")
                        kp = struct.unpack_from("<Q", buf, 32 + roff + 8)[0]
                        if kp and (32 + kp < str_pool_start or 32 + kp >= len(buf)):
                            raise ValueError(
                                f"Group {gname!r} row {r} key pointer 0x{kp:x} outside string pool in table {tname!r}"
                            )
                        ref_targets[roff] = _cstr(buf, kp)
            groups: list[Group] = []
            for gname, gidx, sub_cnt, gsub_flag, gexcel, gextra, sub_ptr in group_metas:
                grows = (
                    [
                        _read_row(
                            buf,
                            sub_ptr + r * row_size,
                            fields,
                            ref_targets=ref_targets,
                            reloc_set=reloc_set,
                            table_name=tname,
                        )
                        for r in range(sub_cnt)
                    ]
                    if sub_cnt > 0 and sub_ptr > 0 else []
                )
                groups.append(Group(gname, gidx, gsub_flag, gexcel, gextra, grows))
            tables.append(Table(tname, ver, kind, row_size, fields, groups=groups))

    return BinFile(tables=tables, header_extra=header_extra)


# ---------------------------------------------------------------------------
# Serialization
# ---------------------------------------------------------------------------
_1D_STRIDE = {
    "u8[]": 1, "s8[]": 1, "s16[]": 2, "int[]": 4, "f32[]": 4, "float[]": 4,
    "string[]": 8, "data[]": 16,
}


class _Builder:
    def __init__(self) -> None:
        self.data = bytearray()
        self.relocs: list[int] = []
        self.str_patches: list[tuple[int, str]] = []  # (data_off, text)
        self.sheet_entries: list[tuple[int, str]] = []  # (data_off, sheet_name)
        self.array_cache: dict[tuple, int] = {}

    def pad8(self) -> int:
        rem = len(self.data) & 7
        if rem:
            self.data.extend(b"\x00" * (8 - rem))
        return len(self.data)

    def alloc(self, size: int) -> int:
        off = self.pad8()
        self.data.extend(b"\x00" * size)
        return off

    def set_ptr(self, at: int, target: int) -> None:
        struct.pack_into("<Q", self.data, at, target)
        self.relocs.append(at)

    def set_str(self, at: int, text: str) -> None:
        if not text:
            return
        self.relocs.append(at)
        self.str_patches.append((at, text))

    def emit_1d_array(self, pos: int, ftype: str, items: list[Any]) -> None:
        stride = _1D_STRIDE[ftype]
        cnt = len(items)
        struct.pack_into("<HHI", self.data, pos, cnt, stride, 0)
        if cnt == 0:
            return
        if ftype in ("f32[]", "float[]"):
            norm_items = tuple(float(v) for v in items)
        elif ftype in ("string[]", "data[]"):
            norm_items = tuple(str(v) for v in items)
        else:
            norm_items = tuple(int(v) for v in items)
        ckey = (ftype, norm_items)
        if ckey in self.array_cache:
            self.set_ptr(pos + 8, self.array_cache[ckey])
            return
        buf_off = self.alloc(cnt * stride)
        self.array_cache[ckey] = buf_off
        self.set_ptr(pos + 8, buf_off)
        if ftype == "u8[]":
            for i, v in enumerate(norm_items):
                self.data[buf_off + i * stride] = v & 0xFF
        elif ftype == "s8[]":
            for i, v in enumerate(norm_items):
                struct.pack_into("<b", self.data, buf_off + i * stride, v)
        elif ftype == "s16[]":
            for i, v in enumerate(norm_items):
                struct.pack_into("<h", self.data, buf_off + i * stride, v)
        elif ftype == "int[]":
            for i, v in enumerate(norm_items):
                struct.pack_into("<i", self.data, buf_off + i * stride, v)
        elif ftype in ("f32[]", "float[]"):
            for i, v in enumerate(norm_items):
                struct.pack_into("<f", self.data, buf_off + i * stride, v)
        elif ftype in ("string[]", "data[]"):
            for i, v in enumerate(norm_items):
                self.set_str(buf_off + i * stride, v)
        else:
            raise ValueError(f"Unsupported 1D array type: {ftype}")

    def emit_field(
        self,
        row_off: int,
        fdef: FieldDef,
        val: Any,
        *,
        ref_offsets: dict[str, int] | None = None,
        ref_dup_keys: set[str] | None = None,
        table_name: str = "",
        row_key: str = "",
    ) -> None:
        pos = row_off + fdef.offset
        ft = fdef.ftype
        if ft == "ref":
            if not isinstance(val, str):
                raise ValueError(
                    f"Invalid ref value {val!r} (expected str, use '' to clear) "
                    f"in table {table_name!r} row {row_key!r} field {fdef.unique_name!r}"
                )
            if val == "":
                return
            if ref_dup_keys and val in ref_dup_keys:
                raise ValueError(
                    f"Ambiguous ref target {val!r} (duplicate row key) "
                    f"in table {table_name!r} row {row_key!r} field {fdef.unique_name!r}"
                )
            if ref_offsets is None or val not in ref_offsets:
                raise ValueError(
                    f"Unresolvable ref target {val!r} "
                    f"in table {table_name!r} row {row_key!r} field {fdef.unique_name!r}"
                )
            self.set_ptr(pos, ref_offsets[val])
        elif ft in ("string", "data"):
            if val:
                self.set_str(pos, str(val))
        elif ft in _1D_STRIDE:
            self.emit_1d_array(pos, ft, list(val or ()))
        elif ft in ("string[,]", "data[,]"):
            outer = list(val or ())
            cnt1 = len(outer)
            struct.pack_into("<HHI", self.data, pos, cnt1, 16, 0)
            if cnt1 == 0:
                return
            outer_off = self.alloc(cnt1 * 16)
            self.set_ptr(pos + 8, outer_off)
            inner_ft = "string[]" if ft == "string[,]" else "data[]"
            for i, sub in enumerate(outer):
                self.emit_1d_array(outer_off + i * 16, inner_ft, list(sub or ()))
        else:
            _write_scalar(self.data, pos, ft, val)

    def emit_row_into(
        self,
        row_off: int,
        row: Row,
        fields: list[FieldDef],
        *,
        ref_offsets: dict[str, int] | None = None,
        ref_dup_keys: set[str] | None = None,
        table_name: str = "",
    ) -> None:
        if row.key:
            self.set_str(row_off + 8, row.key)
        struct.pack_into("<4H", self.data, row_off + 16,
                         row.idx, row.kind_flag, row.sub_flag, row.excel_row)
        struct.pack_into("<Q", self.data, row_off + 24, row.extra_q3)
        for fdef in fields:
            if fdef.ftype == "ref":
                if fdef.unique_name not in row.values:
                    raise ValueError(
                        f"Missing ref field {fdef.unique_name!r} "
                        f"in table {table_name!r} row {row.key!r}"
                    )
                self.emit_field(
                    row_off,
                    fdef,
                    row.values[fdef.unique_name],
                    ref_offsets=ref_offsets,
                    ref_dup_keys=ref_dup_keys,
                    table_name=table_name,
                    row_key=row.key,
                )
                continue
            val = row.values.get(fdef.unique_name)
            if val is not None:
                self.emit_field(
                    row_off,
                    fdef,
                    val,
                    ref_offsets=ref_offsets,
                    ref_dup_keys=ref_dup_keys,
                    table_name=table_name,
                    row_key=row.key,
                )


def write_bin(bf: BinFile) -> bytes:
    b = _Builder()

    for table in bf.tables:
        # 1. Field descriptors
        fields_off = b.alloc(len(table.fields) * 32)
        for i, fdef in enumerate(table.fields):
            fo = fields_off + i * 32
            b.set_str(fo, fdef.name)
            b.set_str(fo + 8, fdef.ftype)
            struct.pack_into("<QII", b.data, fo + 16, fdef.extra, fdef.size, fdef.offset)

        # 2. Rows or groups
        has_ref = any(f.ftype == "ref" for f in table.fields)
        if table.kind == 1:
            cnt = len(table.rows)
            rows_off = b.alloc(cnt * table.row_size) if cnt > 0 else len(b.data)
            ref_offsets: dict[str, int] | None = None
            ref_dup_keys: set[str] | None = None
            if has_ref or table.name == "兵種":
                ref_offsets = {}
                ref_dup_keys = set()
                for i, row in enumerate(table.rows):
                    if table.name == "兵種" and not row.key:
                        raise ValueError(f"Empty row key at index {i} in table {table.name!r}")
                    if row.key:
                        if row.key in ref_offsets:
                            if table.name == "兵種":
                                raise ValueError(
                                    f"Duplicate row key {row.key!r} in table {table.name!r}"
                                )
                            ref_dup_keys.add(row.key)
                        else:
                            ref_offsets[row.key] = rows_off + i * table.row_size
            for i, row in enumerate(table.rows):
                ro = rows_off + i * table.row_size
                b.emit_row_into(
                    ro,
                    row,
                    table.fields,
                    ref_offsets=ref_offsets,
                    ref_dup_keys=ref_dup_keys,
                    table_name=table.name,
                )
                if row.key and row.in_sheet_tbl:
                    b.sheet_entries.append((ro, row.key))
        else:
            cnt = len(table.groups)
            ghdr_sz = 48 if table.version == 0x20251201 else 40
            rows_off = b.alloc(cnt * ghdr_sz) if cnt > 0 else len(b.data)
            if has_ref:
                ref_offsets = {}
                ref_dup_keys = set()
                group_sub_offs: list[int | None] = []
                for g_idx, grp in enumerate(table.groups):
                    go = rows_off + g_idx * ghdr_sz
                    b.set_str(go + 8, grp.name)
                    struct.pack_into("<4H", b.data, go + 16,
                                     grp.idx, len(grp.rows), grp.sub_flag, grp.excel_row)
                    struct.pack_into("<Q", b.data, go + 24, grp.extra_q3)
                    if grp.rows:
                        sub_off = b.alloc(len(grp.rows) * table.row_size)
                        b.set_ptr(go + 32, sub_off)
                        group_sub_offs.append(sub_off)
                        for r_idx, row in enumerate(grp.rows):
                            if row.key:
                                if row.key in ref_offsets:
                                    ref_dup_keys.add(row.key)
                                else:
                                    ref_offsets[row.key] = sub_off + r_idx * table.row_size
                    else:
                        group_sub_offs.append(None)
                        if table.version == 0x20220209:
                            struct.pack_into("<Q", b.data, go + 32, b.pad8())
                    b.sheet_entries.append((rows_off + g_idx * ghdr_sz, grp.name))
                for grp, sub_off in zip(table.groups, group_sub_offs):
                    if sub_off is None:
                        continue
                    for r_idx, row in enumerate(grp.rows):
                        b.emit_row_into(
                            sub_off + r_idx * table.row_size,
                            row,
                            table.fields,
                            ref_offsets=ref_offsets,
                            ref_dup_keys=ref_dup_keys,
                            table_name=table.name,
                        )
            else:
                for g_idx, grp in enumerate(table.groups):
                    go = rows_off + g_idx * ghdr_sz
                    b.set_str(go + 8, grp.name)
                    struct.pack_into("<4H", b.data, go + 16,
                                     grp.idx, len(grp.rows), grp.sub_flag, grp.excel_row)
                    struct.pack_into("<Q", b.data, go + 24, grp.extra_q3)
                    if grp.rows:
                        sub_off = b.alloc(len(grp.rows) * table.row_size)
                        b.set_ptr(go + 32, sub_off)
                        for r_idx, row in enumerate(grp.rows):
                            b.emit_row_into(sub_off + r_idx * table.row_size, row, table.fields, table_name=table.name)
                    elif table.version == 0x20220209:
                        # Older schema writes the current cursor without reloc when empty
                        struct.pack_into("<Q", b.data, go + 32, b.pad8())
                    b.sheet_entries.append((rows_off + g_idx * ghdr_sz, grp.name))

        # 3. TableDesc (32B) + SheetHeader (48B)
        td_off = b.alloc(32)
        struct.pack_into("<Q", b.data, td_off, (table.kind << 32) | table.version)
        b.set_str(td_off + 8, table.name)
        struct.pack_into("<II", b.data, td_off + 16, table.row_size, len(table.fields))
        b.set_ptr(td_off + 24, fields_off)

        sh_off = b.alloc(48)
        b.set_str(sh_off + 8, table.name)
        struct.pack_into("<4H", b.data, sh_off + 16, 0, cnt, 0, 0)
        b.set_ptr(sh_off + 32, td_off)
        if cnt > 0:
            b.set_ptr(sh_off + 40, rows_off)
        b.sheet_entries.append((sh_off, table.name))

    b.pad8()
    data_size = len(b.data)
    ptr_cnt = len(b.relocs)
    sheet_cnt = len(b.sheet_entries)
    str_base_rel32 = data_size + ptr_cnt * 8 + sheet_cnt * 8

    # Build deduplicated string pool
    str_pool = bytearray()
    str_offsets: dict[str, int] = {}

    def intern(s: str) -> int:
        if s not in str_offsets:
            str_offsets[s] = len(str_pool)
            str_pool.extend(s.encode("utf-8") + b"\x00")
        return str_offsets[s]

    sheet_tbl = bytearray()
    for doff, sname in b.sheet_entries:
        soff = intern(sname)
        sheet_tbl.extend(struct.pack("<II", doff, soff))

    for at, text in b.str_patches:
        soff = intern(text)
        struct.pack_into("<Q", b.data, at, str_base_rel32 + soff)

    ptr_tbl = struct.pack(f"<{ptr_cnt}Q", *b.relocs) if ptr_cnt else b""
    file_size = 32 + data_size + len(ptr_tbl) + len(sheet_tbl) + len(str_pool)
    header = struct.pack("<8I", file_size, data_size, ptr_cnt, sheet_cnt, *bf.header_extra)
    return header + bytes(b.data) + ptr_tbl + bytes(sheet_tbl) + bytes(str_pool)


# ---------------------------------------------------------------------------
# Diffing & JSON export helpers
# ---------------------------------------------------------------------------
def _norm_val(v: Any) -> Any:
    if isinstance(v, float):
        return round(v, 6)
    if isinstance(v, list):
        return [_norm_val(x) for x in v]
    return v


def row_to_dict(row: Row) -> dict[str, Any]:
    return {
        "key": row.key,
        "values": {k: _norm_val(v) for k, v in row.values.items()},
    }


def _row_diff(old: Row, new: Row) -> dict[str, tuple[Any, Any]]:
    changes: dict[str, tuple[Any, Any]] = {}
    keys = list(dict.fromkeys(list(old.values) + list(new.values)))
    for k in keys:
        vo = _norm_val(old.values.get(k))
        vn = _norm_val(new.values.get(k))
        if vo != vn:
            changes[k] = (vo, vn)
    return changes


def diff_bins(vanilla: BinFile, modded: BinFile) -> dict[str, Any]:
    """Produce a structured semantic diff between two BinFile instances."""
    v_tables = {t.name: t for t in vanilla.tables}
    m_tables = {t.name: t for t in modded.tables}
    table_diffs: dict[str, Any] = {}

    for tname, mt in m_tables.items():
        vt = v_tables.get(tname)
        if vt is None:
            table_diffs[tname] = {"status": "added_table"}
            continue
        if mt.kind == 1:
            t_out = _diff_row_list(vt.rows, mt.rows)
            if t_out:
                table_diffs[tname] = t_out
        else:
            v_grps = {g.name: g for g in vt.groups}
            m_grps = {g.name: g for g in mt.groups}
            g_diffs: dict[str, Any] = {}
            for gname, mg in m_grps.items():
                vg = v_grps.get(gname)
                if vg is None:
                    g_diffs[gname] = {
                        "status": "added_group",
                        "rows": [row_to_dict(r) for r in mg.rows],
                    }
                else:
                    gd = _diff_row_list(vg.rows, mg.rows)
                    if gd:
                        g_diffs[gname] = gd
            for gname in v_grps:
                if gname not in m_grps:
                    g_diffs[gname] = {"status": "removed_group"}
            if g_diffs:
                table_diffs[tname] = {"groups": g_diffs}

    return {"tables": table_diffs}


def _row_tag(r: Row, pos: int) -> str:
    if r.key:
        return f"k:{r.key}"
    for v in r.values.values():
        if isinstance(v, str) and v:
            return f"s:{v}"
    return f"i:{pos}"


def _diff_row_list(v_rows: list[Row], m_rows: list[Row]) -> dict[str, Any]:
    # Keyed rows are matched by key; unkeyed rows are matched by their first
    # non-empty string field (falling back to positional index when all blank).
    v_by_key: dict[str, list[tuple[int, Row]]] = {}
    m_by_key: dict[str, list[tuple[int, Row]]] = {}
    for i, r in enumerate(v_rows):
        v_by_key.setdefault(_row_tag(r, i), []).append((i, r))
    for i, r in enumerate(m_rows):
        m_by_key.setdefault(_row_tag(r, i), []).append((i, r))

    added, removed, modified = [], [], []
    for tag, m_list in m_by_key.items():
        v_list = v_by_key.get(tag, [])
        for occ, (mi, mr) in enumerate(m_list):
            if occ >= len(v_list):
                added.append({"index": mi, **row_to_dict(mr)})
            else:
                vi, vr = v_list[occ]
                ch = _row_diff(vr, mr)
                if ch:
                    modified.append({
                        "index": mi,
                        "vanilla_index": vi,
                        "key": mr.key,
                        "changes": {k: {"from": o, "to": n} for k, (o, n) in ch.items()},
                    })
    for tag, v_list in v_by_key.items():
        m_list = m_by_key.get(tag, [])
        if len(v_list) > len(m_list):
            for vi, vr in v_list[len(m_list):]:
                removed.append({"index": vi, "key": vr.key})

    out: dict[str, Any] = {}
    if added:
        out["added"] = added
    if removed:
        out["removed"] = removed
    if modified:
        out["modified"] = modified
    return out
