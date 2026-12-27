"""mod_merge_fingerprint.py - Layer 0 plan exceptions, canonical hasher, and semantic fingerprints.

Depends only on stdlib, `mod_merge_models`, and leaf format engines.
"""
from __future__ import annotations

from decimal import Decimal
import hashlib
import math
from pathlib import PurePosixPath
import re
import struct
from typing import Any

import mod_merge_dispos as mmd
import mod_merge_face as mmf
import mod_merge_icon as mmi
import mod_merge_models as mm_models
import mod_merge_msbt as mmm
import mod_merge_terrain as mmt

FINGERPRINT_VERSION = 1
MAX_LOCATOR_STR_LEN = 512
MAX_REL_PATH_LEN = 512
MAX_CONFLICT_ID_LEN = 1024

CONFLICT_KIND_BIN_FIELD = "bin_field"
CONFLICT_KIND_BIN_STRUCT_ROW = "bin_struct_row"
CONFLICT_KIND_BIN_STRUCT_GROUP = "bin_struct_group"
CONFLICT_KIND_MSBT = "msbt"
CONFLICT_KIND_TERRAIN = "terrain"
CONFLICT_KIND_FACE = "face"
CONFLICT_KIND_ICON = "icon"
CONFLICT_KIND_DISPOS = "dispos"
CONFLICT_KIND_RESOURCE = "resource"

VALID_CONFLICT_KINDS = frozenset({
    CONFLICT_KIND_BIN_FIELD,
    CONFLICT_KIND_BIN_STRUCT_ROW,
    CONFLICT_KIND_BIN_STRUCT_GROUP,
    CONFLICT_KIND_MSBT,
    CONFLICT_KIND_TERRAIN,
    CONFLICT_KIND_FACE,
    CONFLICT_KIND_ICON,
    CONFLICT_KIND_DISPOS,
    CONFLICT_KIND_RESOURCE,
})

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:")


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------

class MergePlanError(mm_models.MergeError):
    """Base error for merge plan save, load, validation, or reuse."""


class MergePlanFormatError(MergePlanError):
    """Malformed, corrupted, or schema-invalid merge plan JSON."""


class MergePlanVersionError(MergePlanFormatError):
    """Unsupported merge plan schema or fingerprint rule version."""


class MergePlanLimitError(MergePlanFormatError):
    """Merge plan exceeds configured safety bounds (size, conflicts, or manifest entries)."""


class MergePlanPathError(MergePlanError, mm_models.MergePathError):
    """Unsafe or protected plan save/load path (symlink, source Mod, vanilla, RomFS, export, G0)."""


class MergePlanStaleError(MergePlanError, mm_models.MergeStaleInputError):
    """Disk inputs drifted before saving the plan; refusing to endorse stale decisions."""


def _validate_rel_path(rel: Any, *, field_name: str = "rel_path") -> str:
    if not isinstance(rel, str) or not rel:
        raise MergePlanFormatError(f"字段 {field_name} 必须为非空字符串")
    if len(rel) > MAX_REL_PATH_LEN:
        raise MergePlanLimitError(f"相对路径过长（>{MAX_REL_PATH_LEN}）：{rel[:64]}…")
    if "\x00" in rel or any(ord(ch) < 32 for ch in rel):
        raise MergePlanFormatError(f"相对路径包含控制字符：{rel!r}")
    if "\\" in rel or rel.startswith("/") or _WIN_DRIVE_RE.match(rel):
        raise MergePlanFormatError(f"方案中禁止使用绝对路径或反斜杠路径：{rel!r}")
    pp = PurePosixPath(rel)
    if pp.is_absolute():
        raise MergePlanFormatError(f"方案中禁止使用绝对路径：{rel!r}")
    parts = rel.split("/")
    if any(seg in ("", ".", "..") for seg in parts):
        raise MergePlanFormatError(f"方案中包含越界或非法相对路径：{rel!r}")
    return rel


def _validate_sha256(val: Any, *, field_name: str = "sha256", allow_empty: bool = False) -> str:
    if not isinstance(val, str):
        raise MergePlanFormatError(f"摘要字段 {field_name} 必须为字符串")
    if allow_empty and val == "":
        return ""
    if not _SHA256_RE.match(val):
        raise MergePlanFormatError(f"摘要字段 {field_name} 不是合法的 64 位小写 SHA-256：{val!r}")
    return val


# ---------------------------------------------------------------------------
# Deterministic Tagged Binary Hasher (Cross-Process & PYTHONHASHSEED-Safe)
# ---------------------------------------------------------------------------

class _CanonicalHasher:
    """Self-delimiting, type-tagged, length-prefixed SHA-256 builder."""

    def __init__(self, domain: str, *, version: int = FINGERPRINT_VERSION) -> None:
        self._h = hashlib.sha256()
        self._h.update(b"FEFW_FP")
        self._h.update(struct.pack(">I", version))
        self.write_str(domain)

    def _u64(self, n: int) -> None:
        self._h.update(struct.pack(">Q", n))

    def write_tag(self, tag: bytes) -> None:
        self._h.update(tag)

    def write_none(self) -> None:
        self._h.update(b"N")

    def write_absent(self) -> None:
        self._h.update(b"X")

    def write_deleted(self) -> None:
        self._h.update(b"D")

    def write_bool(self, val: bool) -> None:
        self._h.update(b"B\x01" if val else b"B\x00")

    def write_int(self, val: int) -> None:
        if isinstance(val, bool) or not isinstance(val, int):
            raise TypeError(f"Expected strict int, got {type(val).__name__}")
        raw = str(val).encode("ascii")
        self._h.update(b"I")
        self._u64(len(raw))
        self._h.update(raw)

    def write_f32(self, val: float) -> None:
        if not math.isfinite(val):
            self._h.update(b"FN")
            self._h.update(struct.pack("<d", val))
            return
        try:
            packed = struct.pack("<f", val)
        except OverflowError:
            self._h.update(b"FO")
            self._h.update(struct.pack("<d", val))
            return
        self._h.update(b"F")
        self._h.update(packed)

    def write_decimal(self, val: Decimal) -> None:
        if not val.is_finite():
            raw = repr(val).encode("utf-8")
            self._h.update(b"MN")
            self._u64(len(raw))
            self._h.update(raw)
            return
        # Lossless context-independent canonicalization directly via as_tuple()
        # (NEVER calls Decimal.normalize(), which rounds to decimal.getcontext().prec!).
        tup = val.as_tuple()
        sign = 1 if tup.sign else 0
        digits = tup.digits
        exp = int(tup.exponent)
        start = 0
        n_digits = len(digits)
        while start < n_digits and digits[start] == 0:
            start += 1
        if start == n_digits:
            # Canonical zero: preserve sign (-0.0 != +0.0), collapse exponent to 0.
            digits_b = b"\x00"
            exp_b = b"0"
        else:
            end = n_digits
            while end > start and digits[end - 1] == 0:
                end -= 1
            canon_exp = exp + (n_digits - end)
            digits_b = bytes(digits[start:end])
            exp_b = str(canon_exp).encode("ascii")
        self._h.update(b"M")
        self._h.update(bytes((sign,)))
        self._u64(len(digits_b))
        self._h.update(digits_b)
        self._u64(len(exp_b))
        self._h.update(exp_b)

    def write_str(self, val: str) -> None:
        raw = val.encode("utf-8", errors="surrogatepass")
        self._h.update(b"S")
        self._u64(len(raw))
        self._h.update(raw)

    def write_bytes(self, val: bytes) -> None:
        self._h.update(b"Y")
        self._u64(len(val))
        self._h.update(val)

    def write_opt_bytes(self, val: bytes | None) -> None:
        if val is None:
            self.write_none()
        else:
            self.write_bytes(val)

    def write_opt_int(self, val: int | None) -> None:
        if val is None:
            self.write_none()
        else:
            self.write_int(val)

    def write_bin_value(self, val: Any) -> None:
        """Encode a BIN typed value matching `mod_merge_bin_structure.exact_value_token`."""
        if val is None:
            self.write_none()
        elif isinstance(val, bool):
            self.write_bool(val)
        elif isinstance(val, int):
            self.write_int(val)
        elif isinstance(val, float):
            self.write_f32(val)
        elif isinstance(val, str):
            self.write_str(val)
        elif isinstance(val, list):
            self._h.update(b"L")
            self._u64(len(val))
            for elem in val:
                self.write_bin_value(elem)
        elif isinstance(val, tuple):
            self._h.update(b"T")
            self._u64(len(val))
            for elem in val:
                self.write_bin_value(elem)
        elif isinstance(val, dict):
            self._h.update(b"K")
            items = sorted(((str(k), v) for k, v in val.items()), key=lambda kv: kv[0])
            self._u64(len(items))
            for k, v in items:
                self.write_str(k)
                self.write_bin_value(v)
        else:
            self._h.update(b"O")
            self.write_str(type(val).__qualname__)
            self.write_str(repr(val))

    def write_json_strict_value(self, val: Any) -> None:
        """Encode a Terrain JSON value matching `mod_merge_terrain.json_strict_equal`."""
        if val is None:
            self.write_none()
        elif isinstance(val, bool):
            self.write_bool(val)
        elif isinstance(val, int):
            self.write_int(val)
        elif isinstance(val, Decimal):
            self.write_decimal(val)
        elif isinstance(val, float):
            if math.isnan(val):
                self._h.update(b"JN")
            else:
                self._h.update(b"JF")
                self._h.update(struct.pack("<d", val))
        elif isinstance(val, str):
            self.write_str(val)
        elif isinstance(val, list):
            self._h.update(b"L")
            self._u64(len(val))
            for elem in val:
                self.write_json_strict_value(elem)
        elif isinstance(val, dict):
            self._h.update(b"K")
            items = sorted(((str(k), v) for k, v in val.items()), key=lambda kv: kv[0])
            self._u64(len(items))
            for k, v in items:
                self.write_str(k)
                self.write_json_strict_value(v)
        else:
            self._h.update(b"O")
            self.write_str(type(val).__qualname__)
            self.write_str(repr(val))

    def hexdigest(self) -> str:
        return self._h.hexdigest()


# ---------------------------------------------------------------------------
# Pure Per-Conflict-Type Semantic Fingerprinting (Called at Analysis Time)
# ---------------------------------------------------------------------------

def _truncate_locator(text: str, max_len: int = MAX_LOCATOR_STR_LEN) -> str:
    s = str(text or "")
    if len(s) <= max_len:
        return s
    return s[:max_len]


def _classify_bin_field_identity(
    row_id: str,
    field: str,
    table: str,
    group: str,
    identity_anchor: dict[str, Any] | None,
) -> tuple[bool, str]:
    """Return `(identity_reliable, note)` for a BIN field conflict identity."""
    if isinstance(identity_anchor, dict) and "reliable" in identity_anchor:
        rel = bool(identity_anchor["reliable"])
        note = str(identity_anchor.get("note") or "")
        if not rel and not note:
            kind = str(identity_anchor.get("kind") or "positional")
            if kind == "shop_er":
                note = "商店行号身份缺少稳定道具锚点，无法证明与历史行同一对象"
            elif kind == "stage":
                note = "位置阶段身份无法证明与历史阶段一致"
            else:
                note = "位置型行身份无法证明与历史对象一致，需人工确认"
        return rel, note

    if row_id.startswith(("key:", "cat:", "matrix:")):
        return True, ""
    if row_id.startswith("stage:"):
        if table == "支援効果":
            return True, ""
        return False, "非固定阶段表的位置型阶段身份，无法可靠证明对象一致"
    if row_id.startswith("shop_er:"):
        return False, "商店行号身份缺少锚点信息，无法证明与历史行一致"
    return False, "位置型或未知行身份，无法证明与历史对象一致，需人工确认"


def compute_bin_field_semantic_fp(
    rel_path: str,
    table: str,
    group: str,
    row_id: str,
    field: str,
    *,
    field_type: str = "",
    base_val: Any = None,
    a_val: Any = None,
    b_val: Any = None,
    identity_anchor: dict[str, Any] | None = None,
    row_key: str = "",
) -> dict[str, Any]:
    """Compute frozen 3-way semantic fingerprints for one BIN field conflict."""
    reliable, id_note = _classify_bin_field_identity(row_id, field, table, group, identity_anchor)
    anchor_kind = str(identity_anchor.get("kind") or "") if isinstance(identity_anchor, dict) else ""

    def _side_fp(side_key: str, val: Any) -> str:
        h = _CanonicalHasher("bin_field")
        h.write_str(rel_path)
        h.write_str(table)
        h.write_str(group)
        h.write_str(row_id)
        h.write_str(field)
        h.write_str(str(field_type or ""))
        if isinstance(identity_anchor, dict) and anchor_kind == "shop_er":
            h.write_str("anchor:shop_er")
            h.write_int(int(identity_anchor.get("excel_row", -1)))
            h.write_str(str(identity_anchor.get(f"{side_key}_key", "")))
            h.write_bin_value(identity_anchor.get(f"{side_key}_item"))
        elif isinstance(identity_anchor, dict) and anchor_kind == "stage":
            h.write_str("anchor:stage")
            h.write_int(int(identity_anchor.get("stage_index", -1)))
            h.write_int(int(identity_anchor.get(f"{side_key}_stage_count", identity_anchor.get("stage_count", -1))))
            h.write_str(str(identity_anchor.get(f"{side_key}_key", "")))
        else:
            h.write_str("anchor:direct")
        h.write_bin_value(val)
        return h.hexdigest()

    locator = {
        "rel_path": _truncate_locator(rel_path, MAX_REL_PATH_LEN),
        "table": _truncate_locator(table),
        "group": _truncate_locator(group),
        "row_id": _truncate_locator(row_id),
        "row_key": _truncate_locator(row_key or row_id),
        "field": _truncate_locator(field),
    }
    if id_note:
        locator["identity_note"] = _truncate_locator(id_note)

    return {
        "kind": CONFLICT_KIND_BIN_FIELD,
        "fp_version": FINGERPRINT_VERSION,
        "base": _side_fp("base", base_val),
        "a": _side_fp("a", a_val),
        "b": _side_fp("b", b_val),
        "identity_reliable": reliable,
        "identity_note": id_note,
        "locator": locator,
    }


def _hash_struct_row_snapshot(
    h: _CanonicalHasher,
    snap: dict[str, Any] | None,
    *,
    is_base: bool,
    is_grouped: bool,
    field_types: list[tuple[str, str]],
) -> None:
    if snap is None:
        if is_base:
            h.write_absent()
        else:
            h.write_deleted()
        return
    h.write_tag(b"P")
    meta = snap.get("metadata") or {}
    h.write_str(str(snap.get("key", meta.get("key", ""))))
    # Strictly exclude recalculatable container `idx`; hash all effective serialized row metadata.
    h.write_int(int(meta.get("kind_flag", 0)))
    h.write_int(int(meta.get("sub_flag", 0)))
    h.write_int(int(meta.get("excel_row", 0)))
    h.write_int(int(meta.get("extra_q3", 0)))
    if not is_grouped:
        h.write_bool(bool(meta.get("in_sheet_tbl", False)))

    vals = snap.get("values") or {}
    schema_fnames = [fn for fn, _ft in field_types]
    all_fnames = list(dict.fromkeys([*schema_fnames, *sorted(k for k in vals if k not in schema_fnames)]))
    ftype_map = dict(field_types)
    h.write_int(len(all_fnames))
    for fn in all_fnames:
        h.write_str(fn)
        h.write_str(ftype_map.get(fn, ""))
        if fn in vals:
            h.write_tag(b"V")
            h.write_bin_value(vals[fn])
        else:
            h.write_absent()


def compute_bin_struct_semantic_fp(
    rel_path: str,
    table: str,
    group: str,
    raw_key: str,
    struct_meta: dict[str, Any],
) -> dict[str, Any]:
    """Compute frozen 3-way semantic fingerprints for a BIN structural whole-row or whole-group conflict."""
    obj_kind = str(struct_meta.get("object_kind") or "row")
    kind = CONFLICT_KIND_BIN_STRUCT_GROUP if obj_kind == "group" else CONFLICT_KIND_BIN_STRUCT_ROW
    raw_ftypes = struct_meta.get("field_types") or ()
    field_types: list[tuple[str, str]] = [(str(fn), str(ft)) for fn, ft in raw_ftypes]
    subtype = str(struct_meta.get("conflict_subtype") or "")

    def _side_fp(snap: dict[str, Any] | None, *, is_base: bool) -> str:
        # Note: intentionally excludes side-asymmetric `conflict_subtype` so A<->B swap is symmetric.
        h = _CanonicalHasher(kind)
        h.write_str(rel_path)
        h.write_str(table)
        h.write_str(group)
        h.write_str(raw_key)
        h.write_str(obj_kind)
        h.write_int(len(field_types))
        for fn, ft in field_types:
            h.write_str(fn)
            h.write_str(ft)

        if obj_kind == "row":
            _hash_struct_row_snapshot(h, snap, is_base=is_base, is_grouped=False, field_types=field_types)
        else:
            if snap is None:
                if is_base:
                    h.write_absent()
                else:
                    h.write_deleted()
            else:
                h.write_tag(b"G")
                gmeta = snap.get("metadata") or {}
                h.write_str(str(snap.get("name", gmeta.get("name", raw_key))))
                # Strictly exclude container `idx`; hash all effective serialized group header metadata.
                h.write_int(int(gmeta.get("sub_flag", 0)))
                h.write_int(int(gmeta.get("excel_row", 0)))
                h.write_int(int(gmeta.get("extra_q3", 0)))
                stages = snap.get("stages") or []
                h.write_int(len(stages))
                for idx_pos, st in enumerate(stages):
                    h.write_int(int(st.get("stage", idx_pos)))
                    _hash_struct_row_snapshot(
                        h,
                        st.get("row"),
                        is_base=is_base,
                        is_grouped=True,
                        field_types=field_types,
                    )
        return h.hexdigest()

    locator = {
        "rel_path": _truncate_locator(rel_path, MAX_REL_PATH_LEN),
        "table": _truncate_locator(table),
        "group": _truncate_locator(group),
        "row_id": _truncate_locator(f"struct_{obj_kind}:{raw_key}"),
        "row_key": _truncate_locator(raw_key),
        "object_kind": _truncate_locator(obj_kind),
        "conflict_subtype": _truncate_locator(subtype),
    }

    return {
        "kind": kind,
        "fp_version": FINGERPRINT_VERSION,
        "base": _side_fp(struct_meta.get("base_snapshot"), is_base=True),
        "a": _side_fp(struct_meta.get("a_snapshot"), is_base=False),
        "b": _side_fp(struct_meta.get("b_snapshot"), is_base=False),
        "identity_reliable": True,
        "identity_note": "",
        "locator": locator,
    }


def compute_msbt_semantic_fp(
    rel_path: str,
    lang: str,
    label: str,
    *,
    encoding: int,
    base_blob: bytes | None,
    a_blob: bytes | None,
    b_blob: bytes | None,
    base_aux: mmm.AuxEntry | None,
    a_aux: mmm.AuxEntry | None,
    b_aux: mmm.AuxEntry | None,
) -> dict[str, Any]:
    """Compute frozen 3-way semantic fingerprints for one MSBT label conflict from raw TXT2 & AuxEntry."""
    base_existed = base_blob is not None

    def _side_fp(blob: bytes | None, aux: mmm.AuxEntry | None, *, is_base: bool) -> str:
        h = _CanonicalHasher("msbt")
        h.write_str(rel_path)
        h.write_str(lang)
        h.write_str(label)
        h.write_int(int(encoding))
        if blob is None:
            if is_base or not base_existed:
                h.write_absent()
            else:
                h.write_deleted()
            return h.hexdigest()
        h.write_tag(b"P")
        h.write_bytes(blob)
        if aux is None:
            h.write_none()
        else:
            h.write_tag(b"A")
            h.write_opt_bytes(aux.atr_fixed)
            h.write_int(len(aux.atr_strings))
            for sb in aux.atr_strings:
                h.write_bytes(sb)
            h.write_opt_bytes(aux.tsy)
            h.write_opt_int(aux.aocm)
        return h.hexdigest()

    locator = {
        "rel_path": _truncate_locator(rel_path, MAX_REL_PATH_LEN),
        "table": "MSBT",
        "lang": _truncate_locator(lang),
        "group": _truncate_locator(lang),
        "row_id": _truncate_locator(label),
        "row_key": _truncate_locator(label),
        "field": "text",
    }

    return {
        "kind": CONFLICT_KIND_MSBT,
        "fp_version": FINGERPRINT_VERSION,
        "base": _side_fp(base_blob, base_aux, is_base=True),
        "a": _side_fp(a_blob, a_aux, is_base=False),
        "b": _side_fp(b_blob, b_aux, is_base=False),
        "identity_reliable": True,
        "identity_note": "",
        "locator": locator,
    }


def compute_terrain_semantic_fp(
    rel_path: str,
    semantic_raw: dict[str, Any],
) -> dict[str, Any]:
    """Compute frozen 3-way semantic fingerprints for one Terrain base or submap conflict."""
    t_kind = str(semantic_raw["kind"])  # "base" | "submap"
    scope_gk = str(semantic_raw["scope_group_key"])
    layer = str(semantic_raw["layer"])
    row_id = str(semantic_raw["row_id"])
    layout = str(semantic_raw["layout"])
    width = int(semantic_raw["width"])
    height = int(semantic_raw["height"])
    stride = int(semantic_raw["stride"])

    if t_kind == "base":
        arr_len = int(semantic_raw["arr_len"])

        def _base_side_fp(tid: str) -> str:
            h = _CanonicalHasher("terrain_base")
            h.write_str(rel_path)
            h.write_str(scope_gk)
            h.write_str(layer)
            h.write_str(row_id)
            h.write_str(layout)
            h.write_int(width)
            h.write_int(height)
            h.write_int(stride)
            h.write_int(arr_len)
            h.write_str(tid)
            return h.hexdigest()

        fp_base = _base_side_fp(str(semantic_raw["base_tid"]))
        fp_a = _base_side_fp(str(semantic_raw["a_tid"]))
        fp_b = _base_side_fp(str(semantic_raw["b_tid"]))
    else:
        ox, oz, sx, sz = semantic_raw["submap_bounds"]
        base_absent = bool(semantic_raw["base_absent"])

        def _sub_side_fp(rec: Any, *, is_base: bool) -> str:
            h = _CanonicalHasher("terrain_submap")
            h.write_str(rel_path)
            h.write_str(scope_gk)
            h.write_str(layer)
            h.write_str(row_id)
            h.write_str(layout)
            h.write_int(width)
            h.write_int(height)
            h.write_int(stride)
            h.write_int(int(ox))
            h.write_int(int(oz))
            h.write_int(int(sx))
            h.write_int(int(sz))
            if rec is None or isinstance(rec, mmt._AbsentType):
                if is_base or base_absent:
                    h.write_absent()
                else:
                    h.write_deleted()
                return h.hexdigest()
            assert isinstance(rec, dict)
            h.write_tag(b"P")
            h.write_str(str(rec["tid"]))
            extras = {k: v for k, v in rec.items() if k not in ("x", "z", "tid")}
            h.write_json_strict_value(extras)
            return h.hexdigest()

        fp_base = _sub_side_fp(semantic_raw["base_rec"], is_base=True)
        fp_a = _sub_side_fp(semantic_raw["a_rec"], is_base=False)
        fp_b = _sub_side_fp(semantic_raw["b_rec"], is_base=False)

    locator = {
        "rel_path": _truncate_locator(rel_path, MAX_REL_PATH_LEN),
        "table": "Terrain",
        "scope_group_key": _truncate_locator(scope_gk),
        "group": _truncate_locator(scope_gk),
        "row_id": _truncate_locator(row_id),
        "row_key": _truncate_locator(str(semantic_raw.get("row_key") or row_id)),
        "field": _truncate_locator(layer),
    }

    return {
        "kind": CONFLICT_KIND_TERRAIN,
        "fp_version": FINGERPRINT_VERSION,
        "base": fp_base,
        "a": fp_a,
        "b": fp_b,
        "identity_reliable": True,
        "identity_note": "",
        "locator": locator,
    }


def compute_face_semantic_fp(
    rel_path: str,
    sarc_entry: str,
    texture_name: str,
    *,
    base_summary: mmf.FaceTextureSummary | None,
    a_summary: mmf.FaceTextureSummary | None,
    b_summary: mmf.FaceTextureSummary | None,
) -> dict[str, Any]:
    """Compute frozen 3-way semantic fingerprints for one Face portrait conflict without pixel decoding."""

    def _side_fp(sm: mmf.FaceTextureSummary | None, *, is_base: bool) -> str:
        h = _CanonicalHasher("face")
        h.write_str(rel_path)
        h.write_str(sarc_entry)
        h.write_str(texture_name)
        if sm is None:
            h.write_absent()
            return h.hexdigest()
        eff_state = sm.state
        if eff_state == "inherited_vanilla":
            eff_state = "present"
        if not sm.has_texture:
            if eff_state == "deleted":
                h.write_deleted()
            else:
                h.write_absent()
            h.write_str(eff_state if not is_base else ("absent_vanilla" if eff_state != "present" else "present"))
            return h.hexdigest()

        h.write_tag(b"P")
        h.write_str(sm.name)
        h.write_int(sm.width)
        h.write_int(sm.height)
        h.write_int(sm.depth)
        h.write_int(sm.array_len)
        h.write_int(sm.dim)
        h.write_int(sm.tex_dim)
        h.write_int(sm.fmt)
        h.write_int(sm.comp_sel)
        h.write_int(sm.tile_mode)
        h.write_int(sm.swizzle)
        h.write_int(sm.mip_cnt)
        h.write_int(sm.multisample)
        h.write_int(sm.blk_height_log2)
        h.write_int(sm.flags)
        h.write_int(sm.access_flags)
        h.write_int(sm.alignment)
        h.write_int(sm.image_size)
        h.write_int(len(sm.rel_mips))
        for rm in sm.rel_mips:
            h.write_int(rm)
        h.write_int(sm.data_len)
        h.write_str(sm.data_sha256)
        h.write_str(sm.attr_sha256)
        h.write_str(sm.nx_magic)
        h.write_int(sm.extra_brti_len)
        h.write_str(sm.extra_brti_sha256)
        return h.hexdigest()

    locator = {
        "rel_path": _truncate_locator(rel_path, MAX_REL_PATH_LEN),
        "table": "Face",
        "sarc_entry": _truncate_locator(sarc_entry),
        "texture_name": _truncate_locator(texture_name),
        "group": _truncate_locator(mmf.face_pack_stem(rel_path)),
        "row_id": _truncate_locator(texture_name),
        "row_key": _truncate_locator(texture_name),
        "field": "texture",
    }

    return {
        "kind": CONFLICT_KIND_FACE,
        "fp_version": FINGERPRINT_VERSION,
        "base": _side_fp(base_summary, is_base=True),
        "a": _side_fp(a_summary, is_base=False),
        "b": _side_fp(b_summary, is_base=False),
        "identity_reliable": True,
        "identity_note": "",
        "locator": locator,
    }


def compute_icon_semantic_fp(
    rel_path: str,
    sarc_entry: str,
    texture_name: str,
    *,
    base_summary: mmf.FaceTextureSummary | None,
    a_summary: mmf.FaceTextureSummary | None,
    b_summary: mmf.FaceTextureSummary | None,
) -> dict[str, Any]:
    """Compute frozen 3-way semantic fingerprints for one Icon texture conflict.

    Hashes strictly THIS texture's identity, existence, full payload SHA-256, and effective
    attributes — deliberately independent of any paired `_Clr`/base layer so changing one
    layer only invalidates that layer's saved choice.
    """

    def _side_fp(sm: mmf.FaceTextureSummary | None, *, is_base: bool) -> str:
        h = _CanonicalHasher("icon")
        h.write_str(rel_path)
        h.write_str(sarc_entry)
        h.write_str(texture_name)
        if sm is None:
            h.write_absent()
            return h.hexdigest()
        eff_state = sm.state
        if eff_state == "inherited_vanilla":
            eff_state = "present"
        if not sm.has_texture:
            if eff_state == "deleted":
                h.write_deleted()
            else:
                h.write_absent()
            h.write_str(eff_state if not is_base else ("absent_vanilla" if eff_state != "present" else "present"))
            return h.hexdigest()

        h.write_tag(b"P")
        h.write_str(sm.name)
        h.write_int(sm.width)
        h.write_int(sm.height)
        h.write_int(sm.depth)
        h.write_int(sm.array_len)
        h.write_int(sm.dim)
        h.write_int(sm.tex_dim)
        h.write_int(sm.fmt)
        h.write_int(sm.comp_sel)
        h.write_int(sm.tile_mode)
        h.write_int(sm.swizzle)
        h.write_int(sm.mip_cnt)
        h.write_int(sm.multisample)
        h.write_int(sm.blk_height_log2)
        h.write_int(sm.flags)
        h.write_int(sm.access_flags)
        h.write_int(sm.alignment)
        h.write_int(sm.image_size)
        h.write_int(len(sm.rel_mips))
        for rm in sm.rel_mips:
            h.write_int(rm)
        h.write_int(sm.data_len)
        h.write_str(sm.data_sha256)
        h.write_str(sm.attr_sha256)
        h.write_str(sm.nx_magic)
        h.write_int(sm.extra_brti_len)
        h.write_str(sm.extra_brti_sha256)
        return h.hexdigest()

    locator = {
        "rel_path": _truncate_locator(rel_path, MAX_REL_PATH_LEN),
        "table": "Icon",
        "sarc_entry": _truncate_locator(sarc_entry),
        "texture_name": _truncate_locator(texture_name),
        "group": _truncate_locator(mmi.icon_pack_stem(rel_path)),
        "row_id": _truncate_locator(texture_name),
        "row_key": _truncate_locator(texture_name),
        "field": "texture",
    }

    return {
        "kind": CONFLICT_KIND_ICON,
        "fp_version": FINGERPRINT_VERSION,
        "base": _side_fp(base_summary, is_base=True),
        "a": _side_fp(a_summary, is_base=False),
        "b": _side_fp(b_summary, is_base=False),
        "identity_reliable": True,
        "identity_note": "",
        "locator": locator,
    }


def compute_dispos_semantic_fp(
    rel_path: str,
    group_name: str,
    dispos_meta: dict[str, Any],
) -> dict[str, Any]:
    """Compute frozen 3-way semantic fingerprints for one Phase 3G Dispos decision unit.

    Covers:
    - Schema signature (all 42 field defs)
    - Vanilla row identity anchor (excel_row, kind_flag, sub_flag, extra_q3, pid, pos_x, pos_z)
    - Unit kind/id and full member typed values (or full row snapshot + effective metadata for row conflicts)
    - Explicit presence/absent/deleted state
    - Never depends on container `idx`, Chinese display names, or unrelated fields on the same/other rows.
    """
    er = int(dispos_meta.get("excel_row") or 0)
    ukind = str(dispos_meta.get("unit_kind") or mmd.DISPOS_UNIT_SCALAR)
    uid = str(dispos_meta.get("unit_id") or "")
    mfields = tuple(dispos_meta.get("member_fields") or ())
    mtypes = dict(dispos_meta.get("member_types") or ())
    schema_sig = dispos_meta.get("schema_sig") or ()
    base_state = str(dispos_meta.get("base_state") or "present")
    base_anchor = dispos_meta.get("base_anchor")

    def _side_fp(side_key: str) -> str:
        h = _CanonicalHasher("dispos")
        h.write_str(rel_path)
        h.write_str(mmd.DISPOS_TABLE_NAME)
        h.write_str(group_name)
        h.write_int(er)
        h.write_str(ukind)
        h.write_str(uid)
        h.write_int(len(schema_sig))
        for fd in schema_sig:
            h.write_str(str(fd[0]))
            h.write_str(str(fd[1]))
            h.write_str(str(fd[2]))
            h.write_int(int(fd[3]))
            h.write_int(int(fd[4]))
            h.write_int(int(fd[5]))
        if base_state == "absent" or not isinstance(base_anchor, dict):
            h.write_str("anchor:added_slot")
            h.write_int(er)
            gap_anc = dispos_meta.get(f"{side_key}_gap_anchor")
            if isinstance(gap_anc, dict):
                h.write_str("gap:v1")
                p_er = gap_anc.get("prev_er")
                n_er = gap_anc.get("next_er")
                h.write_int(-1 if p_er is None else int(p_er))
                h.write_int(-1 if n_er is None else int(n_er))
                del_bet = tuple(int(x) for x in (gap_anc.get("deleted_between") or ()))
                h.write_int(len(del_bet))
                for dx in del_bet:
                    h.write_int(dx)
            else:
                h.write_str("gap:unknown")
        else:
            h.write_str("anchor:vanilla_row")
            h.write_int(int(base_anchor.get("excel_row", -1)))
            h.write_int(int(base_anchor.get("kind_flag", -1)))
            h.write_int(int(base_anchor.get("sub_flag", -1)))
            h.write_int(int(base_anchor.get("extra_q3", -1)))
            h.write_str(str(base_anchor.get("pid", "")))
            h.write_bin_value(base_anchor.get("pos_x"))
            h.write_bin_value(base_anchor.get("pos_z"))

        st = str(dispos_meta.get(f"{side_key}_state") or "present")
        if st == "absent":
            h.write_absent()
            return h.hexdigest()
        if st == "deleted":
            h.write_deleted()
            return h.hexdigest()
        h.write_tag(b"P")
        if ukind == mmd.DISPOS_UNIT_ROW:
            snap = dispos_meta.get(f"{side_key}_snapshot")
            if not isinstance(snap, dict):
                h.write_absent()
                return h.hexdigest()
            meta = dict(snap.get("metadata") or {})
            meta.pop("idx", None)
            h.write_str(str(meta.get("key", "")))
            h.write_int(int(meta.get("kind_flag", 0)))
            h.write_int(int(meta.get("sub_flag", 0)))
            h.write_int(int(meta.get("excel_row", 0)))
            h.write_int(int(meta.get("extra_q3", 0)))
            vals = snap.get("values") or {}
            h.write_int(len(vals))
            for fn in sorted(vals.keys()):
                h.write_str(fn)
                h.write_str(str(mtypes.get(fn, "")))
                h.write_bin_value(vals.get(fn))
        else:
            side_pid = str(dispos_meta.get(f"{side_key}_pid") or "")
            h.write_str(side_pid)
            vdict = dispos_meta.get(f"{side_key}_values") or {}
            h.write_int(len(mfields))
            for fn in mfields:
                h.write_str(fn)
                h.write_str(str(mtypes.get(fn, "")))
                h.write_bin_value(vdict.get(fn))
        return h.hexdigest()

    reliable = er > 0 and bool(group_name)
    locator = {
        "rel_path": _truncate_locator(rel_path, MAX_REL_PATH_LEN),
        "table": _truncate_locator(mmd.DISPOS_TABLE_NAME),
        "group": _truncate_locator(group_name),
        "row_id": _truncate_locator(f"er:{er}"),
        "row_key": _truncate_locator(
            str(dispos_meta.get("base_pid") or dispos_meta.get("a_pid") or dispos_meta.get("b_pid") or mmd.DISPOS_EMPTY_SLOT_LABEL)
        ),
        "field": _truncate_locator(uid if ukind != mmd.DISPOS_UNIT_ROW else mmd.DISPOS_FIELD_ROW_DISPLAY),
        "unit_kind": _truncate_locator(ukind),
        "unit_label": _truncate_locator(str(dispos_meta.get("unit_label") or uid or mmd.DISPOS_FIELD_ROW_DISPLAY)),
        "excel_row": str(er),
    }
    return {
        "kind": CONFLICT_KIND_DISPOS,
        "fp_version": FINGERPRINT_VERSION,
        "base": _side_fp("base"),
        "a": _side_fp("a"),
        "b": _side_fp("b"),
        "identity_reliable": reliable,
        "identity_note": "" if reliable else "Dispos 行号身份不可靠，无法自动恢复",
        "locator": locator,
    }


def compute_resource_semantic_fp(
    rel_path: str,
    *,
    base_digest: mm_models.FileDigest | None,
    a_digest: mm_models.FileDigest | None,
    b_digest: mm_models.FileDigest | None,
) -> dict[str, Any]:
    """Compute frozen 3-way semantic fingerprints for one whole-file plain RomFS resource conflict."""
    rel_clean = _validate_rel_path(rel_path, field_name="rel_path")

    def _side_fp(dig: mm_models.FileDigest | None) -> str:
        h = _CanonicalHasher("resource")
        h.write_str(rel_clean)
        if dig is None:
            h.write_absent()
            return h.hexdigest()
        if not isinstance(dig, mm_models.FileDigest):
            raise MergePlanError(f"普通资源指纹需要 FileDigest：{rel_clean}")
        if isinstance(dig.size, bool) or not isinstance(dig.size, int) or dig.size < 0:
            raise MergePlanError(f"普通资源文件长度非法：{rel_clean} ({dig.size!r})")
        sha = _validate_sha256(dig.sha256, field_name="resource.sha256")
        h.write_tag(b"P")
        h.write_int(dig.size)
        h.write_str(sha)
        return h.hexdigest()

    locator = {
        "rel_path": _truncate_locator(rel_clean, MAX_REL_PATH_LEN),
        "table": mm_models.RESOURCE_TABLE_NAME,
        "row_id": _truncate_locator(rel_clean, MAX_REL_PATH_LEN),
        "row_key": _truncate_locator(PurePosixPath(rel_clean).name),
        "field": mm_models.RESOURCE_FIELD_NAME,
    }
    return {
        "kind": CONFLICT_KIND_RESOURCE,
        "fp_version": FINGERPRINT_VERSION,
        "base": _side_fp(base_digest),
        "a": _side_fp(a_digest),
        "b": _side_fp(b_digest),
        "identity_reliable": True,
        "identity_note": "",
        "locator": locator,
    }
