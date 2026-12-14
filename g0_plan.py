"""g0_plan.py - Trusted self-contained G0 table/message plan encoder and validator.

Bundles the G0TP v3 (.bin.plan) and G0MP v1 (.msbt.zst.plan) planning, encoding,
merge verification, and resources.bin patching logic directly within fefw-editor so
saving a G0 mod never adds mod-supplied directories to sys.path or executes code
from an untrusted mod folder.
"""
from __future__ import annotations

import bisect
import collections
import hashlib
from pathlib import Path
import struct
from typing import Any

MARKER = b"\x01\x12\x25\x20"
MAX_TABLE_BYTES = 32 * 1024 * 1024
RESOURCES_MAGIC = b"G0RP\x01\x00\x00\x00"


def _u16(data: bytes, at: int) -> int:
    return struct.unpack_from("<H", data, at)[0]


def _u32(data: bytes, at: int) -> int:
    return struct.unpack_from("<I", data, at)[0]


def _u64(data: bytes, at: int) -> int:
    return struct.unpack_from("<Q", data, at)[0]


class G0NativeCompatibilityError(ValueError):
    """Raised when a G0 table plan contains edits/additions unsupported by the native DLL merger."""


def _require(value: Any, message: str) -> None:
    if not value:
        raise ValueError(message)


# ---------------------------------------------------------------------------
# FEFW GameData container & table plan (G0TP v3)
# ---------------------------------------------------------------------------

def parse_container(data: bytes) -> dict[str, Any]:
    _require(32 < len(data) <= MAX_TABLE_BYTES and _u32(data, 0) == len(data), "Table size/header invalid")
    p = 32 + _u32(data, 4)
    n = p + 8 * _u32(data, 8)
    s = n + 8 * _u32(data, 12)
    _require(32 < p < n < s <= len(data), "Table directory bounds invalid")
    if s == len(data):
        raise ValueError("Table string pool empty / truncated")
    pointers = list(struct.unpack_from("<" + "Q" * _u32(data, 8), data, p))
    _require(len(pointers) == len(set(pointers)), "Duplicate relocation source")
    for off in pointers:
        _require(off % 8 == 0 and 32 <= off + 32 and off + 40 <= p, "Relocation source invalid")
        target = _u64(data, off + 32) + 32
        _require(target < p or s <= target < len(data), "Relocation target outside semantic/string regions")
    names = [struct.unpack_from("<II", data, n + i * 8) for i in range(_u32(data, 12))]
    _require(len({r for r, _ in names}) == len(names), "Duplicate named record")
    for r, t in names:
        _require(r + 64 <= p and s + t < len(data), "Name directory bounds invalid")
        _require(_u64(data, r + 40) + 32 == s + t, "Name directory and row ID disagree")
    return {"pointer_at": p, "name_at": n, "strings_at": s, "pointers": pointers, "names": names}


def _read_table_string(data: bytes, pointer: int) -> str:
    if pointer == 0:
        return ""
    start = pointer + 0x20
    if not 0x20 <= start < len(data):
        raise ValueError("String pointer outside table")
    end = data.find(b"\0", start, min(start + 65536, len(data)))
    if end < 0:
        raise ValueError("Unterminated table string")
    return data[start:end].decode("utf-8")


class _MergeTable:
    def __init__(self, data: bytes, at: int, bound: int, relocs: set[int] | None = None):
        self.data = data
        self.metadata = at
        self.relocs = relocs
        self.format, self.name = (
            struct.unpack_from("<I", data, at + 4)[0],
            self.string(_u64(data, at + 8)),
        )
        self.stride, n = struct.unpack_from("<II", data, at + 16)
        fields = _u64(data, at + 24) + 32
        start = _u64(data, at + 72) + 32
        count = _u16(data, at + 50)
        if self.format not in (1, 2) or not 32 <= self.stride <= 8192 or not 0 <= n <= 1024 or fields + n * 32 > at:
            raise ValueError("Invalid table schema")
        self.fields: list[dict[str, Any]] = []
        for i in range(n):
            name, kind, _, size, offset = struct.unpack_from("<QQQII", data, fields + i * 32)
            if offset + size > self.stride:
                raise ValueError("Field exceeds row")
            self.fields.append({"name": self.string(name), "type": self.string(kind), "size": size, "offset": offset})
        self.groups: list[dict[str, Any]] = []
        if self.format == 1:
            self.groups.append({"name": "", "start": start, "count": count, "header": None})
        else:
            if start + count * 48 > bound:
                raise ValueError("Group headers out of bounds")
            for i in range(count):
                h = start + i * 48
                self.groups.append({
                    "name": self.string(_u64(data, h + 8)),
                    "start": _u64(data, h + 32) + 32,
                    "count": _u16(data, h + 18),
                    "header": h,
                })
        self.rows: list[dict[str, Any]] = []
        for g in self.groups:
            if g["start"] < 32 or g["start"] + g["count"] * self.stride > bound:
                raise ValueError("Group rows out of bounds")
            g["rows"] = []
            for i in range(g["count"]):
                off = g["start"] + i * self.stride
                if off < at + 80 and off + self.stride > at:
                    raise ValueError("Rows overlap live metadata")
                row = {
                    "index": len(self.rows),
                    "group": g["name"],
                    "group_index": i,
                    "offset": off,
                    "id": self.string(_u64(data, off + 8)),
                }
                self.rows.append(row)
                g["rows"].append(row)
        self.row_by_offset: dict[int, dict[str, Any]] = {r["offset"]: r for r in self.rows}

    def string(self, pointer: int) -> str:
        return _read_table_string(self.data, pointer)

    def ref_target_id(self, at: int, pointer: int) -> str:
        if pointer == 0:
            if self.relocs is not None and at in self.relocs:
                raise ValueError(
                    f"Null ref pointer at 0x{at:x} is unexpectedly registered in relocs in table {self.name!r}"
                )
            return ""
        if self.relocs is not None and at not in self.relocs:
            raise ValueError(f"Unrelocated ref pointer at 0x{at:x} in table {self.name!r}")
        target_off = pointer + 32
        row = self.row_by_offset.get(target_off)
        if row is None or not row["id"]:
            raise ValueError(
                f"Invalid ref target 0x{pointer:x} (not a same-table row start) in table {self.name!r}"
            )
        return row["id"]

    def validate_refs(self) -> None:
        if self.name == "兵種":
            seen_ids: set[str] = set()
            for row in self.rows:
                rid = row["id"]
                if not rid:
                    raise ValueError(f"Empty row ID at index {row['index']} in table {self.name!r}")
                if rid in seen_ids:
                    raise ValueError(f"Duplicate row ID {rid!r} in table {self.name!r}")
                seen_ids.add(rid)
        ref_fields = [f for f in self.fields if f["type"] == "ref"]
        if not ref_fields:
            return
        for row in self.rows:
            base_off = row["offset"]
            for f in ref_fields:
                at = base_off + f["offset"]
                self.ref_target_id(at, _u64(self.data, at))


def _validate_tables_refs(tables: dict[str, _MergeTable]) -> None:
    for tab in tables.values():
        tab.validate_refs()


def _find_conflicted_ref(
    src: _MergeTable,
    ours: bytes,
    src_row: dict[str, Any],
    ref_fields: list[dict[str, Any]],
    conflicted_ids: set[str],
) -> tuple[str, str] | None:
    for f in ref_fields:
        at = src_row["offset"] + f["offset"]
        tgt = src.ref_target_id(at, _u64(ours, at))
        if tgt and tgt in conflicted_ids:
            return (f["name"], tgt)
    return None


def _tables(data: bytes) -> dict[str, _MergeTable]:
    result: list[_MergeTable] = []
    at = 0x20
    c = parse_container(data)
    bound = c["pointer_at"]
    relocs = {p + 32 for p in c["pointers"]}
    while (at := data.find(MARKER, at, bound)) >= 0:
        result.append(_MergeTable(data, at, bound, relocs=relocs))
        at += 4
    return {t.name: t for t in result}


def _canonical(t: _MergeTable, at: int, kind: str, size: int) -> bytes:
    if kind.endswith("[]") or kind.endswith("[,]"):
        count, stride = struct.unpack_from("<HH", t.data, at)
        elem = kind[:-2] if kind.endswith("[]") else kind[:-3] + "[]"
        if not count:
            return b"A" + struct.pack("<I", 0)
        begin = _u64(t.data, at + 8) + 32
        if not stride or stride > 8192 or begin + count * stride > len(t.data):
            raise ValueError("Bad array")
        return b"A" + struct.pack("<I", count) + b"".join(
            _canonical(t, begin + i * stride, elem, stride) for i in range(count)
        )
    if kind == "ref":
        value = t.ref_target_id(at, _u64(t.data, at)).encode("utf-8")
        return b"R" + struct.pack("<I", len(value)) + value + t.data[at + 8:at + size]
    if kind in ("string", "data"):
        value = t.string(_u64(t.data, at)).encode("utf-8")
        return b"S" + struct.pack("<I", len(value)) + value + t.data[at + 8:at + size]
    return b"B" + struct.pack("<I", size) + t.data[at:at + size]


def _row_hash(t: _MergeTable, row: dict[str, Any]) -> str:
    return hashlib.sha256(
        b"".join(_canonical(t, row["offset"] + f["offset"], f["type"], f["size"]) for f in t.fields)
    ).hexdigest()


def _group_hash(t: _MergeTable, g: dict[str, Any]) -> str:
    b = bytearray(struct.pack("<I", len(g["rows"])))
    for r in g["rows"]:
        name = r["id"].encode("utf-8")
        b.extend(struct.pack("<I", len(name)) + name)
        for f in t.fields:
            b.extend(_canonical(t, r["offset"] + f["offset"], f["type"], f["size"]))
    return hashlib.sha256(b).hexdigest()


def _group_key_fields(t: _MergeTable) -> list[int]:
    refs = [f["offset"] for f in t.fields if f["type"] in ("data", "ref")]
    if refs:
        return refs
    text = [f["offset"] for f in t.fields if f["type"] == "string"]
    return text[:1]


def _group_row_key(t: _MergeTable, r: dict[str, Any], offsets: list[int]) -> str:
    fields = {f["offset"]: f for f in t.fields}
    values = []
    for off in offsets:
        f = fields[off]
        values.append(_canonical(t, r["offset"] + off, f["type"], f["size"]))
    return hashlib.sha256(b"".join(values)).hexdigest()


def _group_delta(old: _MergeTable, tab: _MergeTable, bg: dict[str, Any], g: dict[str, Any]) -> dict[str, Any] | None:
    keys = _group_key_fields(tab)
    if not keys or len(g["rows"]) < len(bg["rows"]):
        return None
    before = [_group_row_key(old, r, keys) for r in bg["rows"]]
    after = [_group_row_key(tab, r, keys) for r in g["rows"]]
    if before != after[:len(before)]:
        return None
    counts = collections.Counter(before)
    seen: collections.Counter[str] = collections.Counter()
    edits = []
    for i, r in enumerate(bg["rows"]):
        key = before[i]
        occ = seen[key]
        seen[key] += 1
        for f in tab.fields:
            a = _canonical(old, r["offset"] + f["offset"], f["type"], f["size"])
            z = _canonical(tab, g["rows"][i]["offset"] + f["offset"], f["type"], f["size"])
            if a != z:
                edits.append({
                    "index": i,
                    "offset": f["offset"],
                    "key": key,
                    "occurrence": occ,
                    "count": counts[key],
                    "base": a.hex(),
                })
    return {"keys": keys, "adds": list(range(len(before), len(after))), "edits": edits}


def _resolve_group(t: _MergeTable, g: dict[str, Any], delta: dict[str, Any], src: _MergeTable | None = None, sg: dict[str, Any] | None = None):
    lookup: dict[str, list[int]] = collections.defaultdict(list)
    skip = collections.Counter(_row_hash(src, sg["rows"][i]) for i in delta["adds"]) if src is not None and sg is not None else collections.Counter()
    if src is not None and sg is not None:
        original = collections.Counter(_row_hash(src, r) for r in sg["rows"])
        original.subtract(skip)
        present = collections.Counter(_row_hash(t, r) for r in g["rows"])
        skip = collections.Counter({h: min(n, max(0, present[h] - original[h])) for h, n in skip.items()})
    excluded: set[int] = set()
    for i in reversed(range(len(g["rows"]))):
        h = _row_hash(t, g["rows"][i])
        if skip[h]:
            excluded.add(i)
            skip[h] -= 1
    for i, r in enumerate(g["rows"]):
        if i not in excluded:
            lookup[_group_row_key(t, r, delta["keys"])].append(i)

    def resolve(e: dict[str, Any]) -> int | None:
        rows = lookup[e["key"]]
        return rows[e["occurrence"]] if len(rows) == e["count"] else None

    return resolve


def _selectors(t: _MergeTable) -> list[dict[str, Any]]:
    counts = collections.Counter(r["id"] for r in t.rows)
    hashes: dict[str, list[int]] = collections.defaultdict(list)
    for r in t.rows:
        if not r["id"] or counts[r["id"]] != 1 or r["id"] == ">":
            hashes[_row_hash(t, r)].append(r["index"])
    result = []
    for r in t.rows:
        if r["id"] and counts[r["id"]] == 1 and r["id"] != ">":
            result.append({"id": r["id"]})
            continue
        h = _row_hash(t, r)
        indices = hashes[h]
        result.append({"hash": h, "occurrence": indices.index(r["index"]), "count": len(indices)})
    return result


def _resolve_selectors(t: _MergeTable, patch: dict[str, Any]):
    named: dict[str, list[int]] = collections.defaultdict(list)
    anonymous: dict[str, list[int]] = collections.defaultdict(list)
    for r in t.rows:
        named[r["id"]].append(r["index"])
    if any("hash" in e["selector"] for e in patch["edits"]):
        for r in t.rows:
            if not r["id"] or r["id"] == ">" or len(named[r["id"]]) != 1:
                anonymous[_row_hash(t, r)].append(r["index"])

    def resolve(sel: dict[str, Any]) -> int | None:
        if "id" in sel:
            ids = named[sel["id"]]
            return ids[0] if len(ids) == 1 else None
        ids = anonymous[sel["hash"]]
        if len(ids) == sel["count"]:
            return ids[sel["occurrence"]]
        return resolve(sel["after"]) if "after" in sel else None

    return resolve


def plan_table(base: bytes, ours: bytes) -> list[dict[str, Any]]:
    b = _tables(base)
    o = _tables(ours)
    _validate_tables_refs(b)
    _validate_tables_refs(o)
    out: list[dict[str, Any]] = []
    if b.keys() != o.keys():
        raise ValueError("Changed sheet set requires an explicit adapter")
    for name, tab in o.items():
        old = b[name]
        if tab.format != old.format or tab.fields != old.fields:
            raise ValueError("Requires same schema")
        ref_fields = {f["offset"]: f["name"] for f in tab.fields if f["type"] == "ref"}
        if tab.format == 2:
            previous = {g["name"]: g for g in old.groups}
            present = {g["name"] for g in tab.groups}
            if len(previous) != len(old.groups) or len(present) != len(tab.groups) or not previous.keys() <= present:
                raise ValueError("Group deletion/ambiguous names requires an adapter")
            groups = []
            compat_issues: list[str] = []
            for g in tab.groups:
                before = _group_hash(old, previous[g["name"]]) if g["name"] in previous else None
                if before != _group_hash(tab, g):
                    change: dict[str, Any] = {"name": g["name"], "base": before}
                    if before is not None:
                        delta = _group_delta(old, tab, previous[g["name"]], g)
                        if delta is not None:
                            change["delta"] = delta
                    else:
                        change["delta"] = {
                            "keys": _group_key_fields(tab) or [tab.fields[0]["offset"]],
                            "adds": list(range(len(g["rows"]))),
                            "edits": [],
                        }
                    if ref_fields:
                        d = change.get("delta")
                        if d is None or d["adds"] or any(e["offset"] in ref_fields for e in d["edits"]):
                            compat_issues.append(
                                f"表「{name}」分组「{g['name']}」包含 ref 字段修改或新增行（原生 DLL G0 合并器尚未支持 ref 指针）"
                            )
                    groups.append(change)
            entry: dict[str, Any] = {
                "name": name, "stride": tab.stride, "base_count": len(old.rows),
                "adds": [], "edits": [], "groups": groups,
            }
            if compat_issues:
                entry["_native_compat_issues"] = compat_issues
            out.append(entry)
            continue
        if len(tab.rows) < len(old.rows) or any(r["id"] != tab.rows[i]["id"] for i, r in enumerate(old.rows)):
            raise ValueError("Original row deletion/reordering requires an explicit adapter")
        adds = []
        seen_adds: set[str] = set()
        old_ids = {r["id"] for r in old.rows if r["id"]}
        edits = []
        select = _selectors(old)
        after_select = _selectors(tab)
        for i, sel in enumerate(select):
            if "hash" in sel and sel != after_select[i]:
                sel["after"] = after_select[i]
        for row in tab.rows:
            if row["index"] >= len(old.rows):
                if not row["id"] or row["id"] == ">":
                    raise ValueError("Added anonymous group requires explicit grouping")
                if row["id"] in seen_adds or row["id"] in old_ids:
                    raise ValueError(f"Duplicate added row ID {row['id']!r} in table {name!r}")
                seen_adds.add(row["id"])
                adds.append(row["id"])
                continue
            previous = old.rows[row["index"]]
            for f in tab.fields:
                before = _canonical(old, previous["offset"] + f["offset"], f["type"], f["size"])
                after = _canonical(tab, row["offset"] + f["offset"], f["type"], f["size"])
                if before != after:
                    edits.append({
                        "id": row["id"],
                        "index": row["index"],
                        "selector": select[row["index"]],
                        "offset": f["offset"],
                        "base": before.hex(),
                    })
        compat_issues = []
        if ref_fields:
            ref_edits = [f"{e['id']}.{ref_fields[e['offset']]}" for e in edits if e["offset"] in ref_fields]
            if ref_edits:
                preview = "、".join(ref_edits[:6]) + (f" 等 {len(ref_edits)} 处" if len(ref_edits) > 6 else "")
                compat_issues.append(
                    f"表「{name}」修改了行指针 ref 字段（{preview}），原生 DLL G0 合并器尚未支持 ref 字段修改"
                )
        if adds and (ref_fields or name == "兵種"):
            preview = "、".join(adds[:6]) + (f" 等 {len(adds)} 条" if len(adds) > 6 else "")
            compat_issues.append(
                f"表「{name}」新增了记录（{preview}），原生 DLL G0 合并器尚未确认支持兵种扩行与 ref 指针克隆"
            )
        entry = {"name": name, "stride": tab.stride, "base_count": len(old.rows), "adds": adds, "edits": edits}
        if compat_issues:
            entry["_native_compat_issues"] = compat_issues
        out.append(entry)
    return out


def check_plan_native_compatibility(plan: list[dict[str, Any]]) -> list[str]:
    """Return blocking G0 native-DLL compatibility issues recorded on a table plan."""
    issues: list[str] = []
    for p in plan:
        for msg in p.get("_native_compat_issues", ()):
            issues.append(str(msg))
    return issues


def check_g0_native_compatibility(
    base: bytes,
    ours: bytes,
    plan: list[dict[str, Any]] | None = None,
    *,
    rel_path: str = "",
) -> list[str]:
    """Inspect a base->ours table diff and return blocking native-DLL G0 compatibility issues."""
    o = _tables(ours)
    if plan is None:
        plan = plan_table(base, ours)
    issues: list[str] = []
    prefix = f"[{rel_path}] " if rel_path else ""
    for p in plan:
        name = p["name"]
        tab = o.get(name)
        ref_fields = {f["offset"]: f["name"] for f in tab.fields if f["type"] == "ref"} if tab else {}
        if tab is not None and tab.format == 2:
            if ref_fields:
                for g in p.get("groups", []):
                    d = g.get("delta")
                    if d is None or d.get("adds") or any(e["offset"] in ref_fields for e in d.get("edits", [])):
                        issues.append(
                            f"{prefix}表「{name}」分组「{g['name']}」包含 ref 字段修改或新增行（原生 DLL G0 合并器尚未支持 ref 指针）"
                        )
            continue
        if ref_fields:
            ref_edits = [f"{e['id']}.{ref_fields[e['offset']]}" for e in p.get("edits", []) if e["offset"] in ref_fields]
            if ref_edits:
                preview = "、".join(ref_edits[:6]) + (f" 等 {len(ref_edits)} 处" if len(ref_edits) > 6 else "")
                issues.append(
                    f"{prefix}表「{name}」修改了行指针 ref 字段（{preview}），原生 DLL G0 合并器尚未支持 ref 字段修改"
                )
        adds = p.get("adds", [])
        if adds and (ref_fields or name == "兵種"):
            preview = "、".join(adds[:6]) + (f" 等 {len(adds)} 条" if len(adds) > 6 else "")
            issues.append(
                f"{prefix}表「{name}」新增了记录（{preview}），原生 DLL G0 合并器尚未确认支持兵种扩行与 ref 指针克隆"
            )
    return issues


def _raise_native_compat_error(issues: list[str]) -> None:
    detail = "\n".join(f"- {item}" for item in issues)
    raise G0NativeCompatibilityError(
        "已拦截不兼容的 G0 导出操作（首版未修改原生 DLL 合并器）：\n"
        f"{detail}\n"
        "请改用「RomFS 整包导出」方式输出，或撤销上述兵种 ref 修改 / 新增兵种后再进行 G0 导出。"
    )


def ensure_g0_native_compatible(
    base: bytes,
    ours: bytes,
    plan: list[dict[str, Any]] | None = None,
    *,
    rel_path: str = "",
) -> list[dict[str, Any]]:
    """Validate G0 native-DLL compatibility or raise G0NativeCompatibilityError advising RomFS export."""
    if plan is None:
        plan = plan_table(base, ours)
    issues = check_g0_native_compatibility(base, ours, plan, rel_path=rel_path)
    if issues:
        _raise_native_compat_error(issues)
    return plan


def encode_table_plan(plan: list[dict[str, Any]], *, enforce_native_compat: bool = True) -> bytes:
    if enforce_native_compat:
        issues = check_plan_native_compatibility(plan)
        if issues:
            _raise_native_compat_error(issues)
    data = bytearray(b"G0TP\x03\x00\x00\x00")

    def number(n: int) -> None:
        data.extend(struct.pack("<I", n))

    def blob(b: bytes) -> None:
        number(len(b))
        data.extend(b)

    def text(s: str) -> None:
        blob(s.encode("utf-8"))

    def selector(s: dict[str, Any]) -> None:
        number(0 if "id" in s else 1)
        if "id" in s:
            text(s["id"])
            return
        blob(bytes.fromhex(s["hash"]))
        number(s["occurrence"])
        number(s["count"])
        number(1 if "after" in s else 0)
        if "after" in s:
            selector(s["after"])

    number(len(plan))
    for p in plan:
        text(p["name"])
        number(p["stride"])
        number(len(p["adds"]))
        number(len(p["edits"]))
        for value in p["adds"]:
            text(value)
        for e in p["edits"]:
            number(e["index"])
            number(e["offset"])
            selector(e["selector"])
            blob(bytes.fromhex(e["base"]))
        number(len(p.get("groups", [])))
        for g in p.get("groups", []):
            text(g["name"])
            number(1 if g["base"] is not None else 0)
            if g["base"] is not None:
                blob(bytes.fromhex(g["base"]))
            d = g.get("delta")
            number(1 if d is not None else 0)
            if d is not None:
                number(len(d["keys"]))
                for k in d["keys"]:
                    number(k)
                number(len(d["adds"]))
                for i in d["adds"]:
                    number(i)
                number(len(d["edits"]))
                for e in d["edits"]:
                    number(e["index"])
                    number(e["offset"])
                    blob(bytes.fromhex(e["key"]))
                    number(e["occurrence"])
                    number(e["count"])
                    blob(bytes.fromhex(e["base"]))
    return bytes(data)


def merge_table(incoming: bytes, ours: bytes, patch: list[dict[str, Any]]) -> tuple[bytes, dict[str, Any]]:
    incoming = bytes(incoming)
    ours = bytes(ours)
    it = _tables(incoming)
    ot = _tables(ours)
    _validate_tables_refs(it)
    _validate_tables_refs(ot)
    has_any_ref_table = any(any(f["type"] == "ref" for f in t.fields) for t in it.values())
    c = parse_container(incoming)
    oc = parse_container(ours)
    source_pointers = sorted(p + 32 for p in oc["pointers"])
    insertions: list[tuple[int, int]] = []
    added: list[tuple[Any, ...]] = []
    conflicts: list[tuple[Any, ...]] = []
    conflicted_add_ids: dict[str, set[str]] = {}
    group_actions: list[tuple[Any, ...]] = []
    group_deltas: list[tuple[Any, ...]] = []
    for p in patch:
        dst = it[p["name"]]
        src = ot[p["name"]]
        if dst.format != src.format or dst.fields != src.fields or dst.stride != p["stride"]:
            raise ValueError("Incoming schema differs")
        if dst.format == 2:
            old = {g["name"]: g for g in dst.groups}
            source = {g["name"]: g for g in src.groups}
            if len(old) != len(dst.groups) or len(source) != len(src.groups):
                raise ValueError("Ambiguous group name")
            fresh = []
            for e in p.get("groups", []):
                sg = source[e["name"]]
                dg = old.get(e["name"])
                if dg and _group_hash(dst, dg) == _group_hash(src, sg):
                    continue
                if dg and "delta" in e:
                    delta = e["delta"]
                    present = collections.Counter(_row_hash(dst, r) for r in dg["rows"])
                    fresh_rows = []
                    needed = collections.Counter(_row_hash(src, r) for r in sg["rows"])
                    for i in delta["adds"]:
                        r = sg["rows"][i]
                        h = _row_hash(src, r)
                        if present[h] < needed[h]:
                            fresh_rows.append(r)
                            present[h] += 1
                    group_deltas.append((dst, src, dg, sg, delta, fresh_rows))
                    continue
                if (dg and (e["base"] is None or _group_hash(dst, dg) != e["base"])) or (not dg and e["base"] is not None):
                    conflicts.append((p["name"], e["name"], "group also changed by another mod"))
                    continue
                group_actions.append((dst, src, dg, sg))
                if dg is None:
                    fresh.append(sg)
            if fresh:
                cut = _u64(incoming, dst.metadata + 72) + 32 + 48 * len(dst.groups)
                insertions.append((cut, len(fresh) * 48))
                added.append((dst, src, fresh, cut))
            continue
        dst_rows_by_id: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
        for r in dst.rows:
            dst_rows_by_id[r["id"]].append(r)
        source_rows_by_id: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
        for r in src.rows:
            source_rows_by_id[r["id"]].append(r)
        seen_patch_adds: set[str] = set()
        fresh_flat: list[dict[str, Any]] = []
        reused_flat: list[dict[str, Any]] = []
        conflicted_for_table: set[str] = set()
        for row_id in p["adds"]:
            if row_id in seen_patch_adds:
                raise ValueError(f"Duplicate added row ID {row_id!r} in patch for table {p['name']!r}")
            seen_patch_adds.add(row_id)
            src_matches = source_rows_by_id.get(row_id, [])
            if len(src_matches) != 1:
                raise ValueError(
                    f"Added row ID {row_id!r} in table {p['name']!r} must exist uniquely in source (found {len(src_matches)})"
                )
            src_row = src_matches[0]
            existing = dst_rows_by_id.get(row_id)
            if not existing:
                fresh_flat.append(src_row)
                continue
            src_h = _row_hash(src, src_row)
            if any(_row_hash(dst, er) == src_h for er in existing):
                reused_flat.append(src_row)
                continue
            conflicts.append((p["name"], row_id, "added row ID already exists with different content"))
            conflicted_for_table.add(row_id)
        if conflicted_for_table:
            ref_fields_src = [f for f in src.fields if f["type"] == "ref"]
            if ref_fields_src:
                changed = True
                while changed and (fresh_flat or reused_flat):
                    changed = False
                    kept_fresh = []
                    for src_row in fresh_flat:
                        bad_ref = _find_conflicted_ref(src, ours, src_row, ref_fields_src, conflicted_for_table)
                        if bad_ref is not None:
                            conflicts.append((
                                p["name"],
                                src_row["id"],
                                f"ref {bad_ref[0]} targets conflicted added row {bad_ref[1]}",
                            ))
                            conflicted_for_table.add(src_row["id"])
                            changed = True
                        else:
                            kept_fresh.append(src_row)
                    fresh_flat = kept_fresh

                    kept_reused = []
                    for src_row in reused_flat:
                        bad_ref = _find_conflicted_ref(src, ours, src_row, ref_fields_src, conflicted_for_table)
                        if bad_ref is not None:
                            conflicts.append((
                                p["name"],
                                src_row["id"],
                                f"reused row ref {bad_ref[0]} targets conflicted added row {bad_ref[1]}",
                            ))
                            conflicted_for_table.add(src_row["id"])
                            changed = True
                        else:
                            kept_reused.append(src_row)
                    reused_flat = kept_reused
            conflicted_add_ids[p["name"]] = conflicted_for_table
        if fresh_flat:
            cut = dst.rows[-1]["offset"] + dst.stride
            if len(dst.rows) + len(fresh_flat) > 65535:
                raise ValueError("Row count overflow")
            insertions.append((cut, len(fresh_flat) * dst.stride))
            added.append((dst, src, fresh_flat, cut))
    insertions.sort()
    if len({x[0] for x in insertions}) != len(insertions):
        raise ValueError("Overlapping insertion")

    def move(x: int) -> int:
        return x + sum(n for at, n in insertions if at <= x)

    data = bytearray()
    cursor = 0
    for at, n in insertions:
        data.extend(incoming[cursor:at])
        data.extend(bytes(n))
        cursor = at
    data.extend(incoming[cursor:c["pointer_at"]])
    refs: dict[int, tuple[str, int]] = {move(p + 32): ("old", _u64(incoming, p + 32) + 32) for p in c["pointers"]}
    names: list[tuple[int, int]] = [(move(r + 32) - 32, s) for r, s in c["names"]]
    strings = bytearray(incoming[c["strings_at"]:])
    string_cache: dict[bytes, int] = {}
    serial = max(
        _u16(incoming, a + 22)
        for t in it.values()
        for a in [*[r["offset"] for r in t.rows], *[g["header"] for g in t.groups if g["header"] is not None]]
    ) + 1

    merged_row_offsets: dict[str, dict[str, int]] = {}
    merged_dup_ids: dict[str, set[str]] = {}
    for tname, dst in it.items():
        if dst.format != 1:
            continue
        rmap: dict[str, int] = {}
        dups: set[str] = set()
        for r in dst.rows:
            if r["id"]:
                if r["id"] in rmap:
                    dups.add(r["id"])
                else:
                    rmap[r["id"]] = move(r["offset"])
        merged_row_offsets[tname] = rmap
        merged_dup_ids[tname] = dups
    for dst, src, fresh, cut in added:
        if dst.format != 1:
            continue
        start = move(cut) - len(fresh) * dst.stride
        rmap = merged_row_offsets.setdefault(dst.name, {})
        dups = merged_dup_ids.setdefault(dst.name, set())
        for i, row in enumerate(fresh):
            if row["id"]:
                if row["id"] in rmap:
                    dups.add(row["id"])
                else:
                    rmap[row["id"]] = start + i * dst.stride

    pending_group_refs: list[tuple[str, int, str]] = []
    group_final_row_offsets: dict[str, dict[str, int]] = {}
    group_final_dup_ids: dict[str, set[str]] = {}

    def _register_group_row(tname: str, row_id: str, off: int) -> None:
        if not row_id:
            return
        rmap = group_final_row_offsets.setdefault(tname, {})
        dups = group_final_dup_ids.setdefault(tname, set())
        if row_id in rmap:
            dups.add(row_id)
        else:
            rmap[row_id] = off

    def write_string(at: int, src_pointer: int) -> None:
        refs.pop(at, None)
        data[at:at + 8] = bytes(8)
        if not src_pointer:
            return
        raw = ours[src_pointer + 32:].split(b"\0", 1)[0] + b"\0"
        if raw not in string_cache:
            string_cache[raw] = len(strings)
            strings.extend(raw)
        refs[at] = ("str", string_cache[raw])

    def clone(
        at: int,
        src_at: int,
        kind: str,
        size: int,
        *,
        src_table: _MergeTable | None = None,
        dst_table_name: str = "",
    ) -> None:
        data[at:at + size] = ours[src_at:src_at + size]
        for p_off in range((at + 7) & ~7, at + size, 8):
            refs.pop(p_off, None)
        if kind.endswith("[]") or kind.endswith("[,]"):
            count, stride = struct.unpack_from("<HH", ours, src_at)
            elem = kind[:-2] if kind.endswith("[]") else kind[:-3] + "[]"
            if not count:
                data[at + 8:at + 16] = bytes(8)
                return
            start = _u64(ours, src_at + 8) + 32
            if not stride or stride > 8192 or count * stride > 8 * 1024 * 1024 or start + count * stride > oc["pointer_at"]:
                raise ValueError("Array outside semantic region")
            data.extend(bytes((-len(data)) % 8))
            dest = len(data)
            data.extend(bytes(count * stride))
            refs[at + 8] = ("new", dest)
            for i in range(count):
                clone(
                    dest + i * stride,
                    start + i * stride,
                    elem,
                    stride,
                    src_table=src_table,
                    dst_table_name=dst_table_name,
                )
        elif kind == "ref":
            data[at:at + 8] = bytes(8)
            refs.pop(at, None)
            src_ptr = _u64(ours, src_at)
            if not src_ptr:
                return
            if src_table is None:
                raise ValueError("Missing source table context for ref field")
            target_id = src_table.ref_target_id(src_at, src_ptr)
            if target_id in conflicted_add_ids.get(dst_table_name, set()):
                raise ValueError(
                    f"Ref target {target_id!r} in table {dst_table_name!r} is a conflicted added row"
                )
            if src_table.format == 2:
                pending_group_refs.append((dst_table_name, at, target_id))
                return
            if target_id in merged_dup_ids.get(dst_table_name, set()):
                raise ValueError(f"Ambiguous ref target {target_id!r} in merged table {dst_table_name!r}")
            rmap = merged_row_offsets.get(dst_table_name, {})
            if target_id not in rmap:
                raise ValueError(f"Unresolvable ref target {target_id!r} in merged table {dst_table_name!r}")
            refs[at] = ("new", rmap[target_id])
        elif kind in ("string", "data"):
            write_string(at, _u64(ours, src_at))
        else:
            p_pos = bisect.bisect_left(source_pointers, src_at)
            if p_pos < len(source_pointers) and source_pointers[p_pos] < src_at + size:
                raise ValueError(f"Unrecognised pointer field: {kind}")

    group_headers: dict[tuple[str, str], int] = {}
    for dst, src, fresh, cut in added:
        if dst.format == 2:
            start = move(cut) - len(fresh) * 48
            if len(dst.groups) + len(fresh) > 65535:
                raise ValueError("Group count overflow")
            struct.pack_into("<H", data, move(dst.metadata) + 50, len(dst.groups) + len(fresh))
            for i, g in enumerate(fresh):
                at = start + i * 48
                s = g["header"]
                data[at:at + 48] = ours[s:s + 48]
                write_string(at + 8, _u64(ours, s + 8))
                data[at:at + 8] = bytes(8)
                if serial >= 65536:
                    raise ValueError("Record serial overflow")
                struct.pack_into("<H", data, at + 16, len(dst.groups) + i)
                struct.pack_into("<H", data, at + 22, serial)
                serial += 1
                names.append((at - 32, refs[at + 8][1]))
                group_headers[(dst.name, g["name"])] = at
                pos = bisect.bisect_left(source_pointers, s)
                while pos < len(source_pointers) and source_pointers[pos] < s + 48:
                    if source_pointers[pos] not in (s + 8, s + 32):
                        raise ValueError("Unknown group header pointers")
                    pos += 1
            continue
        start = move(cut) - len(fresh) * dst.stride
        struct.pack_into("<H", data, move(dst.metadata) + 50, len(dst.rows) + len(fresh))
        for i, row in enumerate(fresh):
            at = start + i * dst.stride
            s = row["offset"]
            data[at:at + dst.stride] = ours[s:s + dst.stride]
            write_string(at + 8, _u64(ours, s + 8))
            data[at:at + 8] = bytes(8)
            struct.pack_into("<H", data, at + 16, len(dst.rows) + i)
            if serial >= 65536:
                raise ValueError("Record serial overflow")
            struct.pack_into("<H", data, at + 22, serial)
            serial += 1
            names.append((at - 32, refs[at + 8][1]))
            for f in src.fields:
                clone(at + f["offset"], s + f["offset"], f["type"], f["size"], src_table=src, dst_table_name=dst.name)

    group_added = 0
    for dst, src, dg, sg, delta, fresh in group_deltas:
        locations = [move(r["offset"]) for r in dg["rows"]]
        if fresh:
            count = len(dg["rows"]) + len(fresh)
            if count > 65535:
                raise ValueError("Group row count overflow")
            data.extend(bytes((-len(data)) % 8))
            start = len(data)
            data.extend(bytes(count * src.stride))
            refs[move(dg["header"]) + 32] = ("new", start)
            struct.pack_into("<H", data, move(dg["header"]) + 18, count)
            destinations = {move(r["offset"]): start + i * src.stride for i, r in enumerate(dg["rows"])}
            for i, r in enumerate(dg["rows"]):
                old_at = move(r["offset"])
                at = start + i * src.stride
                data[at:at + src.stride] = data[old_at:old_at + src.stride]
                for p_off, v in list(refs.items()):
                    if old_at <= p_off < old_at + src.stride:
                        refs[at + p_off - old_at] = v
                locations[i] = at
            names = [(destinations.get(r + 32, r + 32) - 32, s) for r, s in names]
            for i, r in enumerate(fresh, len(dg["rows"])):
                at = start + i * src.stride
                s = r["offset"]
                data[at:at + src.stride] = ours[s:s + src.stride]
                write_string(at + 8, _u64(ours, s + 8))
                data[at:at + 8] = bytes(8)
                if serial >= 65536:
                    raise ValueError("Record serial overflow")
                struct.pack_into("<H", data, at + 16, i)
                struct.pack_into("<H", data, at + 22, serial)
                serial += 1
                if _u64(ours, s + 8):
                    names.append((at - 32, refs[at + 8][1]))
                for f in src.fields:
                    clone(at + f["offset"], s + f["offset"], f["type"], f["size"], src_table=src, dst_table_name=dst.name)
            group_added += len(fresh)
        resolve = _resolve_group(dst, dg, delta, src, sg)
        fields = {f["offset"]: f for f in src.fields}
        for e in delta["edits"]:
            i = resolve(e)
            if i is None:
                conflicts.append((dst.name, dg["name"], "ambiguous row identity"))
                continue
            f = fields[e["offset"]]
            d = dg["rows"][i]["offset"] + f["offset"]
            s = sg["rows"][e["index"]]["offset"] + f["offset"]
            current = _canonical(dst, d, f["type"], f["size"])
            wanted = _canonical(src, s, f["type"], f["size"])
            if current == wanted:
                continue
            if current.hex() != e["base"]:
                conflicts.append((dst.name, dg["name"], f["name"]))
                continue
            if f["type"] == "ref":
                wanted_tgt = src.ref_target_id(s, _u64(ours, s))
                if wanted_tgt and wanted_tgt in conflicted_add_ids.get(dst.name, set()):
                    conflicts.append((dst.name, dg["name"], f["name"]))
                    continue
            clone(locations[i] + f["offset"], s, f["type"], f["size"], src_table=src, dst_table_name=dst.name)

    for dst, src, dg, sg in group_actions:
        head = move(dg["header"]) if dg else group_headers[(dst.name, sg["name"])]
        data.extend(bytes((-len(data)) % 8))
        start = len(data)
        data.extend(bytes(len(sg["rows"]) * src.stride))
        refs[head + 32] = ("new", start)
        struct.pack_into("<H", data, head + 18, len(sg["rows"]))
        if dg:
            obsolete = {move(r["offset"]) - 32 for r in dg["rows"]}
            names = [v for v in names if v[0] not in obsolete]
        for i, r in enumerate(sg["rows"]):
            at = start + i * src.stride
            s = r["offset"]
            data[at:at + src.stride] = ours[s:s + src.stride]
            write_string(at + 8, _u64(ours, s + 8))
            data[at:at + 8] = bytes(8)
            if serial >= 65536:
                raise ValueError("Record serial overflow")
            struct.pack_into("<H", data, at + 16, i)
            struct.pack_into("<H", data, at + 22, serial)
            serial += 1
            if _u64(ours, s + 8):
                names.append((at - 32, refs[at + 8][1]))
            for f in src.fields:
                clone(at + f["offset"], s + f["offset"], f["type"], f["size"], src_table=src, dst_table_name=dst.name)
        group_added += max(0, len(sg["rows"]) - (len(dg["rows"]) if dg else 0))

    for p in patch:
        dst = it[p["name"]]
        src = ot[p["name"]]
        if dst.format == 2:
            continue
        fields = {f["offset"]: f for f in src.fields}
        resolve = _resolve_selectors(dst, p)
        for e in p["edits"]:
            index = resolve(e["selector"])
            if index is None:
                conflicts.append((p["name"], e["id"], "ambiguous or changed anonymous row"))
                continue
            f = fields[e["offset"]]
            d = dst.rows[index]["offset"] + f["offset"]
            s = src.rows[e["index"]]["offset"] + f["offset"]
            current = _canonical(dst, d, f["type"], f["size"])
            ours_value = _canonical(src, s, f["type"], f["size"])
            if current == ours_value:
                continue
            if current.hex() != e["base"]:
                conflicts.append((p["name"], e["id"], f["name"]))
                continue
            if f["type"] == "ref":
                wanted_tgt = src.ref_target_id(s, _u64(ours, s))
                if wanted_tgt and wanted_tgt in conflicted_add_ids.get(dst.name, set()):
                    conflicts.append((p["name"], e["id"], f["name"]))
                    continue
            clone(move(d), s, f["type"], f["size"], src_table=src, dst_table_name=dst.name)

    if pending_group_refs:
        replaced_groups = {(dst.name, dg["name"]) for dst, _src, dg, _sg in group_actions if dg}
        delta_groups = {(dst.name, dg["name"]): (dg, fresh) for dst, _src, dg, _sg, _d, fresh in group_deltas}
        for tname, dst in it.items():
            if dst.format != 2:
                continue
            for g in dst.groups:
                if (tname, g["name"]) in replaced_groups or (tname, g["name"]) in delta_groups:
                    continue
                for r in g["rows"]:
                    _register_group_row(tname, r["id"], move(r["offset"]))
        for dst, _src, dg, sg in group_actions:
            head = move(dg["header"]) if dg else group_headers[(dst.name, sg["name"])]
            _, start = refs[head + 32]
            for i, r in enumerate(sg["rows"]):
                _register_group_row(dst.name, r["id"], start + i * dst.stride)
        for dst, _src, dg, _sg, _delta, fresh in group_deltas:
            if fresh:
                _, start = refs[move(dg["header"]) + 32]
                for i, r in enumerate(dg["rows"]):
                    _register_group_row(dst.name, r["id"], start + i * dst.stride)
                for i, r in enumerate(fresh, len(dg["rows"])):
                    _register_group_row(dst.name, r["id"], start + i * dst.stride)
            else:
                for r in dg["rows"]:
                    _register_group_row(dst.name, r["id"], move(r["offset"]))
        for tname, at, target_id in pending_group_refs:
            if target_id in group_final_dup_ids.get(tname, set()):
                raise ValueError(f"Ambiguous ref target {target_id!r} in merged table {tname!r}")
            rmap = group_final_row_offsets.get(tname, {})
            if target_id not in rmap:
                raise ValueError(f"Unresolvable ref target {target_id!r} in merged table {tname!r}")
            refs[at] = ("new", rmap[target_id])

    data.extend(bytes((-len(data)) % 8))
    pointer_at = len(data)
    string_at = pointer_at + 8 * len(refs) + 8 * len(names)
    for at, (kind, target) in refs.items():
        value = (
            target
            if kind == "new"
            else string_at + target
            if kind == "str"
            else (string_at + target - c["strings_at"] if target >= c["strings_at"] else move(target))
        )
        struct.pack_into("<Q", data, at, value - 32)
    data.extend(b"".join(struct.pack("<Q", p_off - 32) for p_off in sorted(refs)))
    data.extend(b"".join(struct.pack("<II", *row) for row in sorted(names)))
    data.extend(strings)
    struct.pack_into("<4I", data, 0, len(data), pointer_at - 32, len(refs), len(names))
    result = bytes(data)
    parse_container(result)
    if has_any_ref_table:
        _validate_tables_refs(_tables(result))
    return result, {"added": group_added + sum(len(rows) for t, _, rows, _ in added if t.format == 1), "conflicts": conflicts}


# ---------------------------------------------------------------------------
# MSBT message plan (G0MP v1)
# ---------------------------------------------------------------------------

def _hash_label(s: str, buckets: int) -> int:
    h = 0
    for c in s.encode("ascii"):
        h = (h * 0x492 + c) & 0xFFFFFFFF
    return h % buckets


def parse_msbt(source: bytes) -> tuple[dict[bytes, bytes], list[bytes], dict[str, int], list[bytes], int]:
    _require(source[:8] == b"MsgStdBn" and source[8:10] == b"\xff\xfe" and source[12] == 0, "MSBT encoding")
    _require(_u32(source, 18) == len(source), "MSBT size")
    sections: dict[bytes, bytes] = {}
    order: list[bytes] = []
    p = 32
    for _ in range(_u16(source, 14)):
        tag = source[p:p + 4]
        size = _u32(source, p + 4)
        _require(p + 16 + size <= len(source), "Truncated section")
        sections[tag] = source[p + 16:p + 16 + size]
        order.append(tag)
        p = (p + 16 + size + 15) & ~15
    _require(set(order) == {b"LBL1", b"ATO1", b"ATR1", b"TSY1", b"TXT2", b"AOCM"}, "Unexpected sections")
    lbl = sections[b"LBL1"]
    labels: dict[str, int] = {}
    buckets = _u32(lbl, 0)
    for b in range(buckets):
        count, p = struct.unpack_from("<II", lbl, 4 + b * 8)
        for _ in range(count):
            z = lbl[p]
            key = lbl[p + 1:p + 1 + z].decode("ascii")
            index = _u32(lbl, p + 1 + z)
            p += z + 5
            _require(_hash_label(key, buckets) == b, "Unexpected MSBT label hash")
            _require(key not in labels, "Duplicate label")
            labels[key] = index
    txt = sections[b"TXT2"]
    count = _u32(txt, 0)
    offsets = [_u32(txt, 4 + i * 4) for i in range(count)]
    _require(all(4 + count * 4 <= x < len(txt) for x in offsets), "TXT offsets outside text")
    text = [txt[pt:offsets[i + 1] if i + 1 < count else len(txt)] for i, pt in enumerate(offsets)]
    _require(all(i < count for i in labels.values()), "Label index outside text")
    return sections, order, labels, text, buckets


def plan_message(base: bytes, ours: bytes) -> list[dict[str, Any]]:
    _, _, bl, bt, _ = parse_msbt(base)
    _, _, ol, ot, _ = parse_msbt(ours)
    return [
        {"label": k, "source": i, "base": bt[bl[k]].hex() if k in bl else None}
        for k, i in ol.items()
        if k not in bl or ot[i] != bt[bl[k]]
    ]


def encode_message_plan(patch: list[dict[str, Any]]) -> bytes:
    out = bytearray(b"G0MP\x01\x00\x00\x00" + struct.pack("<I", len(patch)))
    for e in patch:
        lb = e["label"].encode("ascii")
        out.extend(struct.pack("<I", len(lb)))
        out.extend(lb)
        out.extend(struct.pack("<II", e["source"], 1 if e["base"] is not None else 0))
        if e["base"] is not None:
            raw = bytes.fromhex(e["base"])
            out.extend(struct.pack("<I", len(raw)))
            out.extend(raw)
    return bytes(out)


def _msbt_attributes(sections: dict[bytes, bytes], count: int) -> tuple[int, int, list[int]]:
    attr = sections[b"ATR1"]
    stride = _u32(attr, 4)
    tail = 8 + count * stride
    if _u32(attr, 0) != count or tail > len(attr):
        raise ValueError("Invalid attribute rows")
    offsets = [x for x in struct.unpack("<" + "I" * (len(sections[b"ATO1"]) // 4), sections[b"ATO1"]) if x != 0xFFFFFFFF]
    if sorted(set(offsets)) != offsets or not offsets or offsets[-1] >= stride:
        raise ValueError("Invalid attribute layout")
    pointers = []
    for lo, hi in zip(offsets, offsets[1:] + [stride]):
        if hi - lo == 4:
            if not all(tail <= _u32(attr, 8 + i * stride + lo) < len(attr) for i in range(count)):
                raise ValueError("Unknown four-byte attribute field")
            pointers.append(lo)
    if len(sections[b"TSY1"]) != count * 4 or len(sections[b"AOCM"]) != 2 + count or _u16(sections[b"AOCM"], 0) != count:
        raise ValueError("Invalid message style count")
    return stride, tail, pointers


def merge_message(incoming: bytes, ours: bytes, patch: list[dict[str, Any]]) -> tuple[bytes, dict[str, Any]]:
    ins, order, labels, text, buckets = parse_msbt(incoming)
    src, _, own_labels, own_text, _ = parse_msbt(ours)
    n = len(text)
    stride, tail, pointers = _msbt_attributes(ins, n)
    ss, st, sp = _msbt_attributes(src, len(own_text))
    if stride != ss or pointers != sp or ins[b"ATO1"] != src[b"ATO1"]:
        raise ValueError("Different message attribute schema")
    labels = dict(labels)
    text = list(text)
    added: list[int] = []
    conflicts: list[str] = []
    for e in patch:
        name = e["label"]
        index = e["source"]
        if own_labels.get(name) != index:
            raise ValueError("Message delta identity changed")
        desired = own_text[index]
        if name in labels:
            current = text[labels[name]]
            if current == desired:
                continue
            if e["base"] is None or current.hex() != e["base"]:
                conflicts.append(name)
                continue
            text[labels[name]] = desired
        else:
            if e["base"] is not None:
                conflicts.append(name)
                continue
            labels[name] = len(text)
            text.append(desired)
            added.append(index)
    if len(text) > 65535:
        raise ValueError("Message count exceeds bound")
    out_sections = dict(ins)
    groups: list[list[tuple[str, int]]] = [[] for _ in range(buckets)]
    for name, index in labels.items():
        groups[_hash_label(name, buckets)].append((name, index))
    lb = bytearray(struct.pack("<I", buckets) + bytes(buckets * 8))
    for i, rows in enumerate(groups):
        struct.pack_into("<II", lb, 4 + i * 8, len(rows), len(lb))
        for name, index in rows:
            raw = name.encode("ascii")
            if not 0 < len(raw) <= 255:
                raise ValueError("Label outside bound")
            lb.extend(bytes((len(raw),)) + raw + struct.pack("<I", index))
    out_sections[b"LBL1"] = bytes(lb)
    txt = bytearray(struct.pack("<I", len(text)) + bytes(len(text) * 4))
    for i, value in enumerate(text):
        struct.pack_into("<I", txt, 4 + i * 4, len(txt))
        txt.extend(value)
    out_sections[b"TXT2"] = bytes(txt)
    if added:
        new_tail = 8 + len(text) * stride
        old = ins[b"ATR1"]
        other = src[b"ATR1"]
        rows_b = bytearray(old[8:tail])
        for i in range(n):
            for f in pointers:
                struct.pack_into("<I", rows_b, i * stride + f, _u32(old, 8 + i * stride + f) + len(added) * stride)
        for index in added:
            row_b = bytearray(other[8 + index * stride:8 + (index + 1) * stride])
            for f in pointers:
                struct.pack_into("<I", row_b, f, new_tail + len(old) - tail + _u32(row_b, f) - st)
            rows_b.extend(row_b)
        out_sections[b"ATR1"] = struct.pack("<II", len(text), stride) + rows_b + old[tail:] + other[st:]
        out_sections[b"TSY1"] = ins[b"TSY1"] + b"".join(src[b"TSY1"][i * 4:i * 4 + 4] for i in added)
        out_sections[b"AOCM"] = struct.pack("<H", len(text)) + ins[b"AOCM"][2:] + bytes(src[b"AOCM"][i + 2] for i in added)
    out = bytearray(incoming[:32])
    for tag in order:
        value = out_sections[tag]
        out.extend(tag + struct.pack("<I", len(value)) + bytes(8))
        out.extend(value)
        out.extend(b"\xab" * ((-len(out)) % 16))
    struct.pack_into("<I", out, 18, len(out))
    parse_msbt(bytes(out))
    return bytes(out), {"added": len(added), "conflicts": conflicts}


# ---------------------------------------------------------------------------
# resources.bin patching with strict bounds checks
# ---------------------------------------------------------------------------

def patch_resources_bin(
    raw: bytes,
    updated_hashes: dict[str, bytes],
    expected_base_hashes: dict[str, bytes] | None = None,
    expected_paths: dict[str, tuple[str, str]] | None = None,
) -> tuple[bytes, set[str]]:
    """Validate base hashes & paths and update `ours_sha256` entries inside G0 `resources.bin`."""
    if len(raw) < 12 or raw[:8] != RESOURCES_MAGIC:
        raise ValueError("resources.bin 格式无效或文件头损坏")
    cnt = struct.unpack_from("<I", raw, 8)[0]
    out = bytearray(raw[:12])
    at = 12
    matched: set[str] = set()
    for rec_i in range(cnt):
        rec_start = at
        if at + 8 > len(raw):
            raise ValueError(f"resources.bin 第 {rec_i} 条记录截断")
        at += 8
        vpath = ""
        source_rel = ""
        plan_rel = ""
        for idx in range(3):
            if at + 4 > len(raw):
                raise ValueError(f"resources.bin 第 {rec_i} 条字符串长度截断")
            sz = struct.unpack_from("<I", raw, at)[0]
            at += 4
            if at + sz > len(raw):
                raise ValueError(f"resources.bin 第 {rec_i} 条字符串内容截断")
            s = raw[at:at + sz].decode("utf-8")
            if idx == 0:
                vpath = s
            elif idx == 1:
                source_rel = s
            elif idx == 2:
                plan_rel = s
            at += sz
        if at + 64 > len(raw):
            raise ValueError(f"resources.bin 第 {rec_i} 条校验哈希截断 ({vpath})")
        base_h = raw[at:at + 32]
        at += 64
        if vpath in updated_hashes:
            if expected_paths and vpath in expected_paths:
                exp_src, exp_plan = expected_paths[vpath]
                norm_src = source_rel.replace("\\", "/")
                norm_plan = plan_rel.replace("\\", "/")
                if norm_src != exp_src or norm_plan != exp_plan:
                    raise ValueError(
                        f"G0 索引 resources.bin 路径与写入目标不一致 ({vpath})："
                        f"索引 source={source_rel!r}, plan={plan_rel!r}；"
                        f"实际写入 source={exp_src!r}, plan={exp_plan!r}"
                    )
            if expected_base_hashes and vpath in expected_base_hashes:
                exp_base = expected_base_hashes[vpath]
                if base_h != exp_base:
                    raise ValueError(
                        f"所选原版基线与 G0 索引 resources.bin 不匹配 ({vpath})："
                        f"索引基线={base_h.hex()[:16]}…，当前所选基线={exp_base.hex()[:16]}…"
                    )
            digest = updated_hashes[vpath]
            if len(digest) != 32:
                raise ValueError(f"Invalid sha256 digest length for {vpath}")
            out.extend(raw[rec_start:at - 64])
            out.extend(base_h)
            out.extend(digest)
            matched.add(vpath)
        else:
            out.extend(raw[rec_start:at])
    if at != len(raw):
        raise ValueError(f"resources.bin 尾部存在未解析字节 ({len(raw) - at} bytes)")
    return bytes(out), matched
