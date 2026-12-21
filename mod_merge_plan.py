"""mod_merge_plan.py - Headless (no-Tk) merge plan persistence, validation, and incremental reuse.

Phase 3E:
- Saves conflict resolution decisions and lossless semantic fingerprints to an independent UTF-8 JSON file.
- Never stores raw game text, images, thumbnails, BIN row snapshots, archives, caches, or absolute paths.
- Reloading always re-analyzes current disk inputs via `mod_merge.analyze_merge` and verifies source
  direction globally plus every conflict's 3-way semantic fingerprints individually.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import struct
import tempfile
from types import MappingProxyType
from typing import Any, Mapping

import mod_global_save as mgs
import mod_merge as mm
import mod_merge_bin_structure as mmbs
import mod_merge_dispos as mmd
import mod_merge_face as mmf
import mod_merge_icon as mmi
import mod_merge_msbt as mmm
import mod_merge_terrain as mmt
import mod_session_base as msb

# ---------------------------------------------------------------------------
# Format Constants & Security Limits
# ---------------------------------------------------------------------------

PLAN_FORMAT_ID = "fefw_mod_merge_plan"
PLAN_SCHEMA_VERSION = 1
FINGERPRINT_VERSION = 1

MAX_PLAN_FILE_BYTES = 16 * 1024 * 1024  # 16 MiB
MAX_PLAN_CONFLICTS = 50_000
MAX_MANIFEST_FILES_PER_SOURCE = 20_000
MAX_FACE_BASELINES = 256
MAX_ICON_BASELINES = 32
MAX_LOCATOR_STR_LEN = 512
MAX_SOURCE_LABEL_LEN = 256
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

DIRECTION_AUTO = "auto"
DIRECTION_DIRECT = "direct"
DIRECTION_SWAPPED = "swapped"
DIRECTION_INSPECT_ONLY = "inspect_only"
VALID_DIRECTIONS = frozenset({
    DIRECTION_AUTO,
    DIRECTION_DIRECT,
    DIRECTION_SWAPPED,
    DIRECTION_INSPECT_ONLY,
})

REUSE_RESTORED = "restored"
REUSE_CHANGED = "changed"
REUSE_UNSELECTED = "unselected"
REUSE_ADDED = "added"
REUSE_OBSOLETE = "obsolete"

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_ALLOWED_TOP_KEYS = frozenset({
    "format",
    "schema_version",
    "fingerprint_version",
    "saved_at",
    "sources",
    "summary",
    "conflicts",
})
_ALLOWED_SOURCES_KEYS = frozenset({"vanilla", "mod_a", "mod_b"})
_ALLOWED_MOD_SOURCE_KEYS = frozenset({"display_name", "manifest_sha256", "file_count", "files"})
_ALLOWED_VANILLA_SOURCE_KEYS = frozenset({
    "display_name",
    "manifest_sha256",
    "file_count",
    "files",
    "face_baselines",
    "icon_baselines",
    "has_romfs",
    "romfs_display_name",
    "read_error_rels",
})
_ALLOWED_FILE_ENTRY_KEYS = frozenset({"rel_path", "size", "sha256"})
_ALLOWED_FACE_BASELINE_KEYS = frozenset({"rel_path", "tier", "exists", "size", "sha256"})
_ALLOWED_SUMMARY_KEYS = frozenset({"conflict_count", "chosen_count"})
_ALLOWED_CONFLICT_KEYS = frozenset({
    "kind",
    "conflict_id",
    "choice",
    "identity_reliable",
    "fingerprints",
    "locator",
})
_ALLOWED_FP_KEYS = frozenset({"base", "a", "b"})
_ALLOWED_LOCATOR_KEYS = frozenset({
    "rel_path",
    "table",
    "group",
    "row_id",
    "row_key",
    "field",
    "object_kind",
    "conflict_subtype",
    "sarc_entry",
    "texture_name",
    "scope_group_key",
    "lang",
    "identity_note",
})
_ALLOWED_FACE_TIERS = frozenset({"romfs", "vanilla", "none", "error"})
_RESERVED_NON_PLAN_JSON_NAMES = frozenset({
    "mod.json",
    "resource-manifest.json",
    "editor_settings.json",
    "chinese_names.json",
    "money_sig.json",
})
_ROMFS_MARKER_SUBDIRS = frozenset({"gamedata", "msg", "layout", "ui", "cnzh", "jpja"})
_UI_ROMFS_SUBDIRS = frozenset({"3dui", "bmap", "common", "face", "gmap"})


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------

class MergePlanError(mm.MergeError):
    """Base error for merge plan save, load, validation, or reuse."""


class MergePlanFormatError(MergePlanError):
    """Malformed, corrupted, or schema-invalid merge plan JSON."""


class MergePlanVersionError(MergePlanFormatError):
    """Unsupported merge plan schema or fingerprint rule version."""


class MergePlanLimitError(MergePlanFormatError):
    """Merge plan exceeds configured safety bounds (size, conflicts, or manifest entries)."""


class MergePlanPathError(MergePlanError, mm.MergePathError):
    """Unsafe or protected plan save/load path (symlink, source Mod, vanilla, RomFS, export, G0)."""


class MergePlanStaleError(MergePlanError, mm.MergeStaleInputError):
    """Disk inputs drifted before saving the plan; refusing to endorse stale decisions."""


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


# ---------------------------------------------------------------------------
# Data Models
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class PlanFileManifestEntry:
    rel_path: str
    size: int
    sha256: str


@dataclass(frozen=True)
class PlanFaceBaselineEntry:
    rel_path: str
    tier: str
    exists: bool
    size: int
    sha256: str


@dataclass(frozen=True)
class PlanSourceManifest:
    display_name: str
    manifest_sha256: str
    files: tuple[PlanFileManifestEntry, ...]
    face_baselines: tuple[PlanFaceBaselineEntry, ...] = ()
    icon_baselines: tuple[PlanFaceBaselineEntry, ...] = ()
    has_romfs: bool = False
    romfs_display_name: str | None = None
    read_error_rels: tuple[str, ...] = ()

    def file_map(self) -> dict[str, tuple[int, str]]:
        return {f.rel_path: (f.size, f.sha256) for f in self.files}

    def face_baseline_map(self) -> dict[str, PlanFaceBaselineEntry]:
        return {fb.rel_path: fb for fb in self.face_baselines}

    def icon_baseline_map(self) -> dict[str, PlanFaceBaselineEntry]:
        return {ib.rel_path: ib for ib in self.icon_baselines}


@dataclass(frozen=True)
class SavedConflictEntry:
    kind: str
    conflict_id: str
    choice: str | None
    identity_reliable: bool
    base_fp: str
    a_fp: str
    b_fp: str
    locator: dict[str, str]
    identity_note: str = ""

    @property
    def identity_key(self) -> tuple[str, str]:
        return (self.kind, self.conflict_id)


@dataclass(frozen=True)
class LoadedMergePlan:
    format_id: str
    schema_version: int
    fingerprint_version: int
    saved_at: str
    vanilla: PlanSourceManifest
    mod_a: PlanSourceManifest
    mod_b: PlanSourceManifest
    conflicts: tuple[SavedConflictEntry, ...]
    conflict_map: dict[tuple[str, str], SavedConflictEntry]
    source_path: Path | None = None

    @property
    def conflict_count(self) -> int:
        return len(self.conflicts)

    @property
    def chosen_count(self) -> int:
        return sum(1 for c in self.conflicts if c.choice is not None)


@dataclass(frozen=True)
class SourceDirectionResult:
    status: str  # "direct" | "swapped" | "unknown" | "ambiguous"
    auto_direction: str | None  # "direct" | "swapped" | None
    requires_confirmation: bool
    reason: str
    saved_vanilla_name: str
    current_vanilla_name: str
    saved_a_name: str
    saved_b_name: str
    current_a_name: str
    current_b_name: str
    vanilla_status: str  # "exact_match" | "partial_change"
    vanilla_diffs: tuple[str, ...]
    face_baseline_diffs: tuple[str, ...]
    direct_file_matches: tuple[int, int]  # (a->a matched, b->b matched)
    swapped_file_matches: tuple[int, int]  # (a->b matched, b->a matched)
    saved_a_count: int
    saved_b_count: int
    current_a_count: int
    current_b_count: int
    icon_baseline_diffs: tuple[str, ...] = ()


@dataclass(frozen=True)
class ReuseReportEntry:
    status: str  # restored | changed | unselected | added | obsolete
    kind: str
    conflict_id: str
    rel_path: str
    object_label: str
    field_label: str
    historical_choice: str | None
    mapped_choice: str | None
    diff_sides: tuple[str, ...]
    reason: str
    locator: dict[str, str]


@dataclass(frozen=True)
class ReuseReport:
    plan_path: Path | None
    saved_at: str
    direction_result: SourceDirectionResult
    applied_direction: str | None  # "direct" | "swapped" | None
    inspect_only: bool
    saved_conflict_count: int
    saved_chosen_count: int
    current_conflict_count: int
    current_auto_count: int
    current_blocker_count: int
    restored_count: int
    changed_count: int
    unselected_count: int
    added_count: int
    obsolete_count: int
    restored_choices: dict[str, str]
    current_entries: tuple[ReuseReportEntry, ...]
    obsolete_entries: tuple[ReuseReportEntry, ...]
    notices: tuple[str, ...]
    _entry_index: Mapping[str, ReuseReportEntry] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "_entry_index",
            MappingProxyType({e.conflict_id: e for e in self.current_entries}),
        )

    def get_entry(self, conflict_id: str) -> ReuseReportEntry | None:
        return self._entry_index.get(conflict_id)

    def unresolved_count(self, choices: dict[str, str] | None = None) -> int:
        eff = self.restored_choices if choices is None else choices
        return sum(
            1
            for e in self.current_entries
            if eff.get(e.conflict_id) not in mm.VALID_CHOICES
        )

    def entry_by_conflict_id(self) -> Mapping[str, ReuseReportEntry]:
        return self._entry_index

    def filter_current_entries(
        self,
        mode: str = "all",
        choices: dict[str, str] | None = None,
    ) -> list[ReuseReportEntry]:
        if mode == "all":
            return list(self.current_entries)
        if mode in (REUSE_RESTORED, REUSE_CHANGED, REUSE_UNSELECTED, REUSE_ADDED):
            return [e for e in self.current_entries if e.status == mode]
        if mode == "pending_confirm":
            if choices is None:
                return [e for e in self.current_entries if e.status != REUSE_RESTORED]
            return [
                e
                for e in self.current_entries
                if e.status != REUSE_RESTORED or choices.get(e.conflict_id) not in mm.VALID_CHOICES
            ]
        return list(self.current_entries)

    def summary_text(self, choices: dict[str, str] | None = None) -> str:
        unres = self.unresolved_count(choices)
        dir_lbl = (
            "仅查看不恢复"
            if self.inspect_only
            else ("正向 (A→A, B→B)" if self.applied_direction == DIRECTION_DIRECT else (
                "对调 (A↔B)" if self.applied_direction == DIRECTION_SWAPPED else "来源未确认"
            ))
        )
        return (
            f"方案复用（{dir_lbl}）：历史冲突 {self.saved_conflict_count}（已选 {self.saved_chosen_count}） · "
            f"恢复 {self.restored_count} · 变化 {self.changed_count} · "
            f"历史未选 {self.unselected_count} · 新增 {self.added_count} · 失效 {self.obsolete_count} · "
            f"当前待解决 {unres}"
        )


# ---------------------------------------------------------------------------
# Path & Manifest Helpers
# ---------------------------------------------------------------------------

def _safe_display_name(raw_path: Path | None, fallback: str) -> str:
    """Extract a safe relative display label without ever exposing absolute paths."""
    if raw_path is None:
        return fallback
    p = Path(raw_path)
    parts = [seg for seg in p.parts if seg not in ("", "/", "\\") and not _WIN_DRIVE_RE.match(seg)]
    if not parts:
        return fallback
    if len(parts) >= 2 and parts[-1].lower() in ("romfs", "gamedata"):
        lbl = f"{parts[-2]}/{parts[-1]}"
    else:
        lbl = parts[-1]
    lbl = lbl.replace("\\", "/").strip()
    if not lbl or lbl in (".", ".."):
        return fallback
    return lbl[:MAX_SOURCE_LABEL_LEN]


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


def _validate_strict_int(val: Any, *, field_name: str, min_val: int = 0) -> int:
    if isinstance(val, bool) or not isinstance(val, int):
        raise MergePlanFormatError(f"整数字段 {field_name} 类型错误：{val!r}")
    if val < min_val:
        raise MergePlanFormatError(f"整数字段 {field_name} 不能小于 {min_val}：{val}")
    return val


def _validate_display_name(val: Any, *, field_name: str) -> str:
    if not isinstance(val, str) or not val.strip():
        raise MergePlanFormatError(f"显示名字段 {field_name} 必须为非空字符串")
    if len(val) > MAX_SOURCE_LABEL_LEN:
        raise MergePlanLimitError(f"显示名字段 {field_name} 超过上限 {MAX_SOURCE_LABEL_LEN}")
    if "\x00" in val or any(ord(ch) < 32 for ch in val):
        raise MergePlanFormatError(f"显示名字段 {field_name} 包含非法控制字符")
    if val.startswith("/") or "\\" in val or _WIN_DRIVE_RE.match(val) or ".." in val.split("/"):
        raise MergePlanFormatError(f"显示名字段 {field_name} 不允许包含绝对或越界路径：{val!r}")
    return val


def _compute_manifest_sha256(
    files: tuple[PlanFileManifestEntry, ...] | list[PlanFileManifestEntry],
) -> str:
    h = _CanonicalHasher("source_manifest")
    ordered = sorted(files, key=lambda e: e.rel_path)
    h.write_int(len(ordered))
    for entry in ordered:
        h.write_str(entry.rel_path)
        h.write_int(entry.size)
        h.write_str(entry.sha256)
    return h.hexdigest()


def _source_manifest_from_files(
    display_name: str,
    files_map: dict[str, mm.FileDigest],
    *,
    face_baseline_records: dict[str, mm.FaceBaselineRecord] | None = None,
    icon_baseline_records: dict[str, mm.FaceBaselineRecord] | None = None,
    has_romfs: bool = False,
    romfs_display_name: str | None = None,
) -> PlanSourceManifest:
    entries: list[PlanFileManifestEntry] = []
    read_errors: list[str] = []
    for rel in sorted(files_map):
        dig = files_map[rel]
        if dig.sha256 == "__READ_ERROR__" or dig.size < 0:
            read_errors.append(rel)
            continue
        entries.append(PlanFileManifestEntry(rel_path=rel, size=int(dig.size), sha256=dig.sha256))
    t_entries = tuple(entries)

    def _pack_baselines(recs: dict[str, mm.FaceBaselineRecord] | None) -> tuple[PlanFaceBaselineEntry, ...]:
        out: list[PlanFaceBaselineEntry] = []
        if recs:
            for rel in sorted(recs):
                rec = recs[rel]
                out.append(
                    PlanFaceBaselineEntry(
                        rel_path=rel,
                        tier=rec.tier,
                        exists=bool(rec.exists),
                        size=max(0, int(rec.size)) if rec.exists else 0,
                        sha256=rec.sha256 if (rec.exists and _SHA256_RE.match(rec.sha256 or "")) else "",
                    )
                )
        return tuple(out)

    return PlanSourceManifest(
        display_name=display_name,
        manifest_sha256=_compute_manifest_sha256(t_entries),
        files=t_entries,
        face_baselines=_pack_baselines(face_baseline_records),
        icon_baselines=_pack_baselines(icon_baseline_records),
        has_romfs=has_romfs,
        romfs_display_name=romfs_display_name,
        read_error_rels=tuple(sorted(read_errors)),
    )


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
    base_digest: mm.FileDigest | None,
    a_digest: mm.FileDigest | None,
    b_digest: mm.FileDigest | None,
) -> dict[str, Any]:
    """Compute frozen 3-way semantic fingerprints for one whole-file plain RomFS resource conflict."""
    rel_clean = _validate_rel_path(rel_path, field_name="rel_path")

    def _side_fp(dig: mm.FileDigest | None) -> str:
        h = _CanonicalHasher("resource")
        h.write_str(rel_clean)
        if dig is None:
            h.write_absent()
            return h.hexdigest()
        if not isinstance(dig, mm.FileDigest):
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
        "table": mm.RESOURCE_TABLE_NAME,
        "row_id": _truncate_locator(rel_clean, MAX_REL_PATH_LEN),
        "row_key": _truncate_locator(PurePosixPath(rel_clean).name),
        "field": mm.RESOURCE_FIELD_NAME,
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


def _extract_item_semantic_fp(item: mm.MergeItem) -> dict[str, Any]:
    """Return frozen semantic fingerprint dict from `MergeItem`, failing closed if unavailable."""
    sfp = getattr(item, "semantic_fp", None)
    if isinstance(sfp, dict) and sfp.get("kind") in VALID_CONFLICT_KINDS:
        return sfp
    # Fallback for structurally constructed items (e.g. direct unit tests):
    # - `bin_struct` has complete snapshots in `struct_meta`
    # - `face` has complete `FaceTextureSummary` in `face_meta`
    # - `bin_field` has raw typed `base_val`/`a_val`/`b_val` (with strict identity check)
    # - `msbt` / `terrain` MUST come from raw analysis objects (never from display strings)
    if isinstance(item.dispos_meta, dict):
        return compute_dispos_semantic_fp(
            item.rel_path,
            item.group,
            item.dispos_meta,
        )
    if isinstance(item.struct_meta, dict):
        return compute_bin_struct_semantic_fp(
            item.rel_path,
            item.table,
            item.group,
            item.row_key or item.group,
            item.struct_meta,
        )
    if item.table == "头像" and isinstance(item.face_meta, dict):
        return compute_face_semantic_fp(
            item.rel_path,
            str(item.face_meta.get("sarc_entry") or mmf.TARGET_BNTX_ENTRY),
            str(item.face_meta.get("texture_name") or item.row_key),
            base_summary=item.face_meta.get("base_summary"),
            a_summary=item.face_meta.get("a_summary"),
            b_summary=item.face_meta.get("b_summary"),
        )
    if item.table == "图标" and isinstance(item.icon_meta, dict):
        return compute_icon_semantic_fp(
            item.rel_path,
            str(item.icon_meta.get("sarc_entry") or mmi.TARGET_BNTX_ENTRY),
            str(item.icon_meta.get("texture_name") or item.row_key),
            base_summary=item.icon_meta.get("base_summary"),
            a_summary=item.icon_meta.get("a_summary"),
            b_summary=item.icon_meta.get("b_summary"),
        )
    if item.table == mm.RESOURCE_TABLE_NAME and isinstance(item.resource_meta, dict):
        return compute_resource_semantic_fp(
            item.rel_path,
            base_digest=item.resource_meta.get("base_digest"),
            a_digest=item.resource_meta.get("a_digest"),
            b_digest=item.resource_meta.get("b_digest"),
        )
    if item.table not in ("MSBT", "地形", "头像", "图标", mm.RESOURCE_TABLE_NAME) and item.field:
        return compute_bin_field_semantic_fp(
            item.rel_path,
            item.table,
            item.group,
            item.row_id,
            item.field,
            field_type="",
            base_val=item.base_val,
            a_val=item.a_val,
            b_val=item.b_val,
            identity_anchor=None,
            row_key=item.row_key,
        )
    raise MergePlanError(
        f"冲突项缺少原始语义指纹，拒绝使用展示文本兜底：{item.rel_path} / {item.conflict_id}"
    )


# ---------------------------------------------------------------------------
# Save Path Protection & Atomic Persistence
# ---------------------------------------------------------------------------

def _is_within_or_same_resolved(cand_res: Path, base_res: Path) -> bool:
    return cand_res == base_res or base_res in cand_res.parents


def _has_lone_surrogate(text: str) -> bool:
    return any(0xD800 <= ord(ch) <= 0xDFFF for ch in text)


def _validate_no_surrogates(obj: Any, *, loc: str = "$") -> None:
    if isinstance(obj, str):
        if _has_lone_surrogate(obj):
            raise MergePlanFormatError(f"方案 JSON 包含非法孤立 Unicode 代理字符（{loc}）")
        return
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(k, str) and _has_lone_surrogate(k):
                raise MergePlanFormatError(f"方案 JSON 键包含非法孤立 Unicode 代理字符（{loc}）")
            _validate_no_surrogates(v, loc=f"{loc}.{k}")
        return
    if isinstance(obj, (list, tuple)):
        for idx, item in enumerate(obj):
            _validate_no_surrogates(item, loc=f"{loc}[{idx}]")


_FLAT_ROMFS_LAYOUT_SUFFIXES = (".zst", ".arc", ".bntx", ".bflyt", ".bflan", ".szs")
_FLAT_ROMFS_UI_SUFFIXES = (".zst", ".bntx", ".arc", ".bin", ".bflyt", ".szs")


def _dir_has_non_hidden_entry(d: Path) -> bool:
    try:
        for p in d.iterdir():
            if not p.name.startswith("."):
                return True
    except OSError:
        return True
    return False


def _dir_has_suffix_within_depth2(d: Path, suffixes: tuple[str, ...]) -> bool:
    try:
        for p in d.iterdir():
            if p.name.startswith("."):
                continue
            if p.is_file() and p.name.lower().endswith(suffixes):
                return True
            if p.is_dir():
                try:
                    for sub in p.iterdir():
                        if sub.name.startswith("."):
                            continue
                        if sub.is_file() and sub.name.lower().endswith(suffixes):
                            return True
                except OSError:
                    return True
    except OSError:
        return True
    return False


def _dir_has_romfs_contents(d: Path) -> bool:
    """Return True if `d` looks like a populated flat FEFW RomFS resource root.

    Directories explicitly named `romfs` are protected directly by name without relying on
    this content heuristic.
    """
    if not d.is_dir():
        return False
    try:
        children = list(d.iterdir())
    except OSError:
        return False
    for ch in children:
        if ch.name.startswith(".") or not ch.is_dir():
            continue
        low = ch.name.lower()
        if low == "gamedata":
            if _dir_has_non_hidden_entry(ch):
                return True
        elif low == "msg":
            try:
                if any(
                    p.is_dir() or p.name.lower().endswith(".msbt.zst")
                    for p in ch.iterdir()
                    if not p.name.startswith(".")
                ):
                    return True
            except OSError:
                return True
        elif low in ("cnzh", "jpja"):
            try:
                if any(p.name.lower().endswith(".msbt.zst") for p in ch.iterdir()):
                    return True
            except OSError:
                return True
        elif low == "layout":
            if (ch / "Textures").is_dir() or _dir_has_suffix_within_depth2(ch, _FLAT_ROMFS_LAYOUT_SUFFIXES):
                return True
        elif low == "ui":
            try:
                for sub in ch.iterdir():
                    if sub.name.startswith("."):
                        continue
                    if sub.is_dir() and sub.name.lower() in _UI_ROMFS_SUBDIRS:
                        return True
            except OSError:
                return True
            if _dir_has_suffix_within_depth2(ch, _FLAT_ROMFS_UI_SUFFIXES):
                return True
    return False


def _find_existing_romfs_tree_ancestor(dir_res: Path) -> tuple[Path, str] | None:
    """Walk `dir_res` and its ancestors to detect `romfs` directories, flat RomFS trees, Mod roots, or G0 dirs.

    - Directly protects any directory explicitly named `romfs` and all of its descendants without relying on an
      internal resource-type whitelist.
    - Blocks writing directly into a Mod wrapper containing a `romfs/` subdirectory or a populated flat RomFS root,
      and blocks descending into flat RomFS resource subtrees (`GameData/`, `Msg/`, `Layout/`, `UI/`, `CNzh/`, `JPja/`),
      while allowing independent sibling directories alongside them (e.g. `Desktop/plans/` next to `Desktop/romfs/`).
    """
    prev_child_name: str | None = None
    cur = dir_res
    while True:
        if cur.parent == cur:
            break  # filesystem root
        if cur.name.lower() == "romfs":
            return cur, "RomFS 资源目录"
        if cur.is_dir():
            g0_state, _g0_pack, g0_reason = msb.classify_g0_dir(cur, cur / "romfs")
            if g0_state != "none":
                extra = f"（{g0_reason}）" if g0_reason else ""
                return cur, f"G0 Mod 目录{extra}"
            if (cur / "mod.json").is_file():
                return cur, "补丁工程目录（mod.json）"
            if prev_child_name is None:
                # Immediate target directory: block writing directly into a Mod wrapper (`romfs/`) or flat RomFS root
                try:
                    for ch in cur.iterdir():
                        if ch.is_dir() and ch.name.lower() == "romfs":
                            return cur, "包含 romfs 子目录的 Mod / 导出目录"
                except OSError:
                    pass
                if _dir_has_romfs_contents(cur):
                    return cur, "已存在的 RomFS 资源树"
            else:
                # Strict ancestor: block only when descending through a flat RomFS resource subtree
                if prev_child_name.lower() in _ROMFS_MARKER_SUBDIRS:
                    if _dir_has_romfs_contents(cur):
                        return cur, "已存在的 RomFS 资源树"
        prev_child_name = cur.name
        cur = cur.parent
    return None


def validate_plan_save_path(
    plan: mm.MergePlan,
    target_path: Path,
    *,
    romfs_root: Path | None = None,
    forbidden_dirs: tuple[Path, ...] = (),
) -> Path:
    """Validate that `target_path` is an independent writable `.json` path not overlapping protected/source/export/RomFS trees."""
    raw_target = Path(target_path)
    if not str(raw_target).strip():
        raise MergePlanPathError("方案保存路径不能为空")
    if raw_target.is_symlink():
        raise MergePlanPathError(f"禁止向符号链接写入合并方案：{raw_target}")
    if raw_target.exists() and raw_target.is_dir():
        raise MergePlanPathError(f"方案保存路径不能是目录：{raw_target}")
    if raw_target.suffix.lower() != ".json" or not raw_target.stem or raw_target.name.lower() == ".json":
        raise MergePlanPathError(
            f"合并方案必须保存为独立 .json 文件（禁止覆盖其他类型资源文件）：{raw_target.name!r}"
        )
    if raw_target.name.lower() in _RESERVED_NON_PLAN_JSON_NAMES:
        raise MergePlanPathError(
            f"禁止将合并方案保存为受保留的工程/配置文件名：{raw_target.name!r}"
        )

    parent_raw = raw_target.parent
    if parent_raw.is_symlink():
        raise MergePlanPathError(f"禁止通过符号链接目录保存合并方案：{parent_raw}")

    # Resolve all existing symlink segments (including symlink ancestors even when leaf dirs do not exist yet)
    parent_res = Path(os.path.realpath(str(parent_raw)))
    target_res = parent_res / raw_target.name
    eff_romfs = Path(romfs_root) if romfs_root is not None else plan.romfs_root

    # 1. Repository vanilla & read-only RomFS protection (allows independent sibling directories)
    try:
        msb.ensure_not_protected_dir(
            parent_res,
            "保存 Mod 合并方案",
            plan.vanilla_root,
            plan.vanilla_gamedata,
            eff_romfs,
            protect_romfs=True,
            forbid_ancestor=False,
        )
    except ValueError as exc:
        raise MergePlanPathError(str(exc)) from exc

    # Also protect vanilla baseline root subdirectories and face baseline directories
    protected_dirs: list[tuple[str, Path]] = [
        ("原版基线目录", plan.vanilla_root),
        ("原版 GameData 目录", plan.vanilla_gamedata),
    ]
    if eff_romfs is not None:
        protected_dirs.append(("只读 RomFS 目录", eff_romfs))
    for base_dir in mm._vanilla_face_candidate_roots(
        plan.vanilla_root, plan.vanilla_gamedata, plan.vanilla_raw
    ):
        for sub in ("GameData", "CNzh", "JPja", "Msg", "Layout", "UI"):
            bdir = base_dir / sub
            if bdir.is_dir():
                protected_dirs.append(("原版受保护目录", bdir))
    for domain_lbl, rec_map in (
        ("头像", plan.face_baseline_records),
        ("图标", plan.icon_baseline_records),
    ):
        for rec in rec_map.values():
            if rec.exists and rec.resolved_path is not None:
                fdir = rec.resolved_path.parent
                if fdir.is_dir():
                    protected_dirs.append((f"已解析原版{domain_lbl}资源目录", fdir))
                    if fdir.name.lower() == "textures" and fdir.parent.name.lower() == "layout":
                        protected_dirs.append((f"已解析原版{domain_lbl}资源目录", fdir.parent))

    # 2. Protect Mod A & Mod B (raw path and resolved root; never unconditionally widen `romfs` to its parent)
    for lbl, raw_p, res_p in (
        ("源 Mod A", plan.mod_a_raw, plan.mod_a_root),
        ("源 Mod B", plan.mod_b_raw, plan.mod_b_root),
    ):
        protected_dirs.append((lbl, raw_p))
        protected_dirs.append((lbl, res_p))

    # 3. Protect all explicit forbidden directories (including historical & consecutive export targets).
    #    Reuse `resolve_export_romfs_target`: outer directory protects both outer dir and its `romfs/` child,
    #    whereas direct `romfs` directory selection protects ONLY that `romfs` directory (never its parent).
    for fdir in forbidden_dirs:
        raw_f, out_romfs_f, deliver_in_place = mgs.resolve_export_romfs_target(Path(fdir))
        if deliver_in_place:
            protected_dirs.append(("导出 RomFS 目录", out_romfs_f))
        else:
            protected_dirs.append(("导出 RomFS 目录", raw_f))
            protected_dirs.append(("导出 RomFS 目录", out_romfs_f))

    for lbl, pdir in protected_dirs:
        pdir_res = Path(os.path.realpath(str(pdir)))
        if _is_within_or_same_resolved(parent_res, pdir_res) or _is_within_or_same_resolved(target_res, pdir_res):
            raise MergePlanPathError(f"禁止将合并方案写入{lbl}或其子目录：{raw_target} <-> {pdir}")
        if msb.is_same_or_within_fs(parent_res, pdir):
            raise MergePlanPathError(f"禁止将合并方案写入{lbl}或其子目录：{raw_target} <-> {pdir}")

    # 4. Reject saving anywhere inside a G0 Mod directory, patch project, or pre-existing RomFS resource tree
    #    (protects previously exported RomFS trees even across workbench restarts or via symlink aliases)
    romfs_hit = _find_existing_romfs_tree_ancestor(parent_res)
    if romfs_hit is not None:
        hit_dir, hit_lbl = romfs_hit
        raise MergePlanPathError(f"禁止将合并方案写入{hit_lbl}或其子目录：{raw_target} <-> {hit_dir}")

    # 5. Reject overwriting an existing hardlink to any protected/source/export file
    #    OR overwriting an existing non-plan resource file on disk
    if raw_target.exists():
        try:
            st = os.stat(raw_target)
            target_inode = (st.st_dev, st.st_ino)
        except OSError as exc:
            raise MergePlanPathError(f"无法检查方案目标文件状态：{exc}") from exc
        prot_roots = [pdir for _lbl, pdir in protected_dirs if pdir.is_dir()]
        prot_inodes = msb.collect_file_inodes(prot_roots)
        if target_inode in prot_inodes:
            raise MergePlanPathError(f"禁止通过硬链接覆盖受保护文件或源 Mod 文件：{raw_target}")
        if not _is_existing_merge_plan_file(raw_target):
            raise MergePlanPathError(
                f"目标文件已存在且不是 Mod 合并方案，为避免覆盖旧资源文件已拒绝写入：{raw_target}"
            )

    return raw_target


def _is_existing_merge_plan_file(path: Path) -> bool:
    """Return True iff `path` is a readable UTF-8 JSON object whose `format` equals `PLAN_FORMAT_ID`."""
    try:
        st = os.stat(path)
        if st.st_size > MAX_PLAN_FILE_BYTES:
            return False
        raw = path.read_bytes()
        if b"\x00" in raw:
            return False
        obj = json.loads(raw.decode("utf-8"))
        return isinstance(obj, dict) and obj.get("format") == PLAN_FORMAT_ID
    except Exception:
        return False


def build_plan_payload(
    plan: mm.MergePlan,
    choices: dict[str, str],
    *,
    saved_at: str | None = None,
) -> dict[str, Any]:
    """Build a strictly structured, payload-free JSON-serializable plan dict."""
    ts = saved_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    van_disp = _safe_display_name(plan.vanilla_raw or plan.vanilla_root, "vanilla")
    romfs_disp = _safe_display_name(plan.romfs_root, "romfs") if plan.romfs_root is not None else None
    a_disp = _safe_display_name(plan.mod_a_raw, "ModA")
    b_disp = _safe_display_name(plan.mod_b_raw, "ModB")

    van_m = _source_manifest_from_files(
        van_disp,
        plan.vanilla_files,
        face_baseline_records=plan.face_baseline_records,
        icon_baseline_records=plan.icon_baseline_records,
        has_romfs=plan.romfs_root is not None,
        romfs_display_name=romfs_disp,
    )
    a_m = _source_manifest_from_files(a_disp, plan.mod_a_files)
    b_m = _source_manifest_from_files(b_disp, plan.mod_b_files)

    if len(plan.conflicts) > MAX_PLAN_CONFLICTS:
        raise MergePlanLimitError(f"冲突条目数 {len(plan.conflicts)} 超过上限 {MAX_PLAN_CONFLICTS}")
    for lbl, src_m in (("vanilla", van_m), ("mod_a", a_m), ("mod_b", b_m)):
        if len(src_m.files) > MAX_MANIFEST_FILES_PER_SOURCE:
            raise MergePlanLimitError(
                f"来源 {lbl} 文件清单数 {len(src_m.files)} 超过上限 {MAX_MANIFEST_FILES_PER_SOURCE}"
            )

    conflict_entries: list[dict[str, Any]] = []
    chosen_cnt = 0
    for cid in sorted(plan.conflicts.keys()):
        item = plan.conflicts[cid]
        sfp = _extract_item_semantic_fp(item)
        raw_ch = choices.get(cid)
        if raw_ch is None:
            ch_val: str | None = None
        elif raw_ch in mm.VALID_CHOICES:
            ch_val = str(raw_ch)
            chosen_cnt += 1
        else:
            raise MergePlanFormatError(f"冲突 {cid} 存在非法选择值：{raw_ch!r}")

        locator_clean: dict[str, str] = {}
        raw_loc = sfp.get("locator") or {}
        for lk in sorted(raw_loc):
            if lk in _ALLOWED_LOCATOR_KEYS and raw_loc[lk] is not None:
                val_s = _truncate_locator(str(raw_loc[lk]))
                if val_s != "" or lk in ("rel_path",):
                    locator_clean[lk] = val_s
        if "rel_path" not in locator_clean:
            locator_clean["rel_path"] = _truncate_locator(item.rel_path, MAX_REL_PATH_LEN)

        conflict_entries.append({
            "kind": str(sfp["kind"]),
            "conflict_id": cid,
            "choice": ch_val,
            "identity_reliable": bool(sfp.get("identity_reliable", False)),
            "fingerprints": {
                "base": str(sfp["base"]),
                "a": str(sfp["a"]),
                "b": str(sfp["b"]),
            },
            "locator": locator_clean,
        })

    def _dump_source(sm: PlanSourceManifest, *, is_vanilla: bool) -> dict[str, Any]:
        out: dict[str, Any] = {
            "display_name": sm.display_name,
            "manifest_sha256": sm.manifest_sha256,
            "file_count": len(sm.files),
            "files": [
                {"rel_path": f.rel_path, "size": f.size, "sha256": f.sha256}
                for f in sm.files
            ],
        }
        if is_vanilla:
            out["face_baselines"] = [
                {
                    "rel_path": fb.rel_path,
                    "tier": fb.tier,
                    "exists": fb.exists,
                    "size": fb.size,
                    "sha256": fb.sha256,
                }
                for fb in sm.face_baselines
            ]
            if sm.icon_baselines:
                out["icon_baselines"] = [
                    {
                        "rel_path": ib.rel_path,
                        "tier": ib.tier,
                        "exists": ib.exists,
                        "size": ib.size,
                        "sha256": ib.sha256,
                    }
                    for ib in sm.icon_baselines
                ]
            out["has_romfs"] = sm.has_romfs
            out["romfs_display_name"] = sm.romfs_display_name
            if sm.read_error_rels:
                out["read_error_rels"] = list(sm.read_error_rels)
        return out

    return {
        "format": PLAN_FORMAT_ID,
        "schema_version": PLAN_SCHEMA_VERSION,
        "fingerprint_version": FINGERPRINT_VERSION,
        "saved_at": ts,
        "sources": {
            "vanilla": _dump_source(van_m, is_vanilla=True),
            "mod_a": _dump_source(a_m, is_vanilla=False),
            "mod_b": _dump_source(b_m, is_vanilla=False),
        },
        "summary": {
            "conflict_count": len(conflict_entries),
            "chosen_count": chosen_cnt,
        },
        "conflicts": conflict_entries,
    }


def serialize_merge_plan(
    plan: mm.MergePlan,
    choices: dict[str, str],
    *,
    saved_at: str | None = None,
) -> bytes:
    """Serialize plan payload to deterministic UTF-8 JSON bytes and self-validate."""
    payload = build_plan_payload(plan, choices, saved_at=saved_at)
    text = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    data = text.encode("utf-8")
    if len(data) > MAX_PLAN_FILE_BYTES:
        raise MergePlanLimitError(
            f"序列化后的方案大小 {len(data)} B 超出上限 {MAX_PLAN_FILE_BYTES} B"
        )
    # Self-verify round-trip parse before writing anywhere
    parse_merge_plan_bytes(data)
    return data


def save_merge_plan_file(
    plan: mm.MergePlan,
    choices: dict[str, str],
    target_path: Path,
    *,
    romfs_root: Path | None = None,
    forbidden_dirs: tuple[Path, ...] = (),
    saved_at: str | None = None,
    verify_inputs: bool = True,
) -> dict[str, Any]:
    """Verify disk inputs have not drifted, validate path protection, and atomically write plan JSON."""
    if verify_inputs:
        drifts = mm.verify_inputs_unchanged(plan)
        if drifts:
            sample = "；".join(drifts[:3])
            more = f"（共 {len(drifts)} 处变更）" if len(drifts) > 3 else ""
            raise MergePlanStaleError(
                f"输入文件自分析以来已在磁盘上发生变化，禁止用新磁盘摘要为旧选择背书：{sample}{more}。请重新分析后再保存。"
            )

    dest = validate_plan_save_path(
        plan,
        Path(target_path),
        romfs_root=romfs_root,
        forbidden_dirs=forbidden_dirs,
    )
    data = serialize_merge_plan(plan, choices, saved_at=saved_at)

    dest.parent.mkdir(parents=True, exist_ok=True)
    # Re-verify path after parent creation in case of race/symlink
    validate_plan_save_path(
        plan,
        dest,
        romfs_root=romfs_root,
        forbidden_dirs=forbidden_dirs,
    )

    tmp_path: Path | None = None
    try:
        fd, tmp_str = tempfile.mkstemp(
            prefix=f".{dest.name}.",
            suffix=".tmp",
            dir=str(dest.parent),
        )
        tmp_path = Path(tmp_str)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
        except BaseException:
            raise

        # Independent readback validation on temp file before atomic replace
        rb_bytes = tmp_path.read_bytes()
        if rb_bytes != data:
            raise MergePlanError("方案临时文件回读字节不一致，已中止保存")
        parsed = parse_merge_plan_bytes(rb_bytes, source_path=dest)

        os.replace(tmp_path, dest)
        tmp_path = None
    except BaseException:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
        raise

    return {
        "path": dest,
        "bytes": len(data),
        "conflict_count": parsed.conflict_count,
        "chosen_count": parsed.chosen_count,
        "saved_at": parsed.saved_at,
    }


# ---------------------------------------------------------------------------
# Strict Read-Only JSON Parsing & Schema Validation
# ---------------------------------------------------------------------------

def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for k, v in pairs:
        if k in obj:
            raise MergePlanFormatError(f"方案 JSON 包含重复键：{k!r}")
        obj[k] = v
    return obj


def _reject_nonfinite_constant(token: str) -> Any:
    raise MergePlanFormatError(f"方案 JSON 包含非法非有限数字常量：{token!r}")


def _validate_conflict_id_format(kind: str, cid: str) -> None:
    if not isinstance(cid, str) or not cid:
        raise MergePlanFormatError("conflict_id 必须为非空字符串")
    if len(cid) > MAX_CONFLICT_ID_LEN:
        raise MergePlanLimitError(f"conflict_id 长度超出上限 {MAX_CONFLICT_ID_LEN}")
    if "\x00" in cid:
        raise MergePlanFormatError("conflict_id 包含非法 NUL 字符")
    if _has_lone_surrogate(cid):
        raise MergePlanFormatError("conflict_id 包含非法孤立 Unicode 代理字符")
    try:
        parsed = json.loads(cid)
    except Exception as exc:
        raise MergePlanFormatError(f"conflict_id 不是合法的规范 JSON 标识：{cid!r}") from exc
    if not isinstance(parsed, list) or not all(isinstance(x, str) for x in parsed):
        raise MergePlanFormatError(f"conflict_id 结构非法：{cid!r}")
    _validate_no_surrogates(parsed, loc="conflict_id")
    if any("\x00" in x for x in parsed):
        raise MergePlanFormatError("conflict_id 内部字段包含非法 NUL 字符")
    if kind == CONFLICT_KIND_RESOURCE:
        if len(parsed) != 2 or parsed[0] != "resource":
            raise MergePlanFormatError(f"普通资源 conflict_id 与类型 {kind} 不匹配：{cid!r}")
        res_rel = _validate_rel_path(parsed[1], field_name="conflict_id.rel_path")
        expected_cid = mm.make_resource_conflict_id(res_rel)
        if cid != expected_cid:
            raise MergePlanFormatError(f"普通资源 conflict_id 不是规范紧凑 JSON：{cid!r}")
    elif kind == CONFLICT_KIND_DISPOS:
        parsed_d = mmd.parse_dispos_conflict_id(cid)
        if parsed_d is None:
            raise MergePlanFormatError(f"Dispos conflict_id 格式非法：{cid!r}")
        _validate_rel_path(parsed_d[0], field_name="conflict_id.rel_path")
        if not mmd.is_dispos_rel_path(parsed_d[0]):
            raise MergePlanFormatError(f"Dispos conflict_id 路径不在 GameData/Dispos/*.bin 范围内：{cid!r}")
    elif kind in (CONFLICT_KIND_BIN_STRUCT_ROW, CONFLICT_KIND_BIN_STRUCT_GROUP):
        if len(parsed) != 6 or parsed[0] != "bin_struct":
            raise MergePlanFormatError(f"结构冲突 conflict_id 与类型 {kind} 不匹配：{cid!r}")
        expected_obj = "group" if kind == CONFLICT_KIND_BIN_STRUCT_GROUP else "row"
        if parsed[4] != expected_obj:
            raise MergePlanFormatError(f"结构冲突 object_kind 与类型 {kind} 不匹配：{cid!r}")
        _validate_rel_path(parsed[1], field_name="conflict_id.rel_path")
    else:
        if len(parsed) != 5:
            raise MergePlanFormatError(f"conflict_id 字段数非法：{cid!r}")
        _validate_rel_path(parsed[0], field_name="conflict_id.rel_path")
        if kind == CONFLICT_KIND_MSBT and parsed[1] != "MSBT":
            raise MergePlanFormatError(f"MSBT conflict_id 标记不匹配：{cid!r}")
        if kind == CONFLICT_KIND_TERRAIN and parsed[1] != "Terrain":
            raise MergePlanFormatError(f"地形 conflict_id 标记不匹配：{cid!r}")
        if kind == CONFLICT_KIND_FACE and parsed[1] != "Face":
            raise MergePlanFormatError(f"头像 conflict_id 标记不匹配：{cid!r}")
        if kind == CONFLICT_KIND_ICON and parsed[1] != "Icon":
            raise MergePlanFormatError(f"图标 conflict_id 标记不匹配：{cid!r}")


def _parse_source_manifest(
    raw: Any,
    *,
    source_name: str,
    is_vanilla: bool,
) -> PlanSourceManifest:
    if not isinstance(raw, dict):
        raise MergePlanFormatError(f"sources.{source_name} 必须为 JSON 对象")
    allowed = _ALLOWED_VANILLA_SOURCE_KEYS if is_vanilla else _ALLOWED_MOD_SOURCE_KEYS
    unknown = set(raw.keys()) - allowed
    if unknown:
        raise MergePlanFormatError(f"sources.{source_name} 包含未知字段：{sorted(unknown)}")

    disp = _validate_display_name(raw.get("display_name"), field_name=f"sources.{source_name}.display_name")
    m_sha = _validate_sha256(raw.get("manifest_sha256"), field_name=f"sources.{source_name}.manifest_sha256")
    raw_files = raw.get("files")
    if not isinstance(raw_files, list):
        raise MergePlanFormatError(f"sources.{source_name}.files 必须为数组")
    if len(raw_files) > MAX_MANIFEST_FILES_PER_SOURCE:
        raise MergePlanLimitError(
            f"sources.{source_name}.files 数量 {len(raw_files)} 超出上限 {MAX_MANIFEST_FILES_PER_SOURCE}"
        )
    file_count = _validate_strict_int(raw.get("file_count"), field_name=f"sources.{source_name}.file_count")
    if file_count != len(raw_files):
        raise MergePlanFormatError(
            f"sources.{source_name}.file_count ({file_count}) 与 files 长度 ({len(raw_files)}) 不一致"
        )

    entries: list[PlanFileManifestEntry] = []
    seen_rels: set[str] = set()
    for idx, fe in enumerate(raw_files):
        if not isinstance(fe, dict):
            raise MergePlanFormatError(f"sources.{source_name}.files[{idx}] 必须为对象")
        unk_fe = set(fe.keys()) - _ALLOWED_FILE_ENTRY_KEYS
        if unk_fe:
            raise MergePlanFormatError(f"sources.{source_name}.files[{idx}] 包含未知字段：{sorted(unk_fe)}")
        rel = _validate_rel_path(fe.get("rel_path"), field_name=f"sources.{source_name}.files[{idx}].rel_path")
        if rel in seen_rels:
            raise MergePlanFormatError(f"sources.{source_name}.files 存在重复路径：{rel!r}")
        seen_rels.add(rel)
        sz = _validate_strict_int(fe.get("size"), field_name=f"sources.{source_name}.files[{idx}].size")
        sha = _validate_sha256(fe.get("sha256"), field_name=f"sources.{source_name}.files[{idx}].sha256")
        entries.append(PlanFileManifestEntry(rel_path=rel, size=sz, sha256=sha))

    expected_m_sha = _compute_manifest_sha256(entries)
    if expected_m_sha != m_sha:
        raise MergePlanFormatError(
            f"sources.{source_name}.manifest_sha256 校验不匹配（文件可能被篡改或损坏）"
        )

    fb_list: list[PlanFaceBaselineEntry] = []
    has_romfs = False
    romfs_disp: str | None = None
    read_err_rels: list[str] = []

    ib_list: list[PlanFaceBaselineEntry] = []
    if is_vanilla:
        def _parse_baseline_list(field_name: str, max_count: int) -> list[PlanFaceBaselineEntry]:
            raw_bs = raw.get(field_name, [])
            if not isinstance(raw_bs, list):
                raise MergePlanFormatError(f"sources.vanilla.{field_name} 必须为数组")
            if len(raw_bs) > max_count:
                raise MergePlanLimitError(f"{field_name} 数量超出上限 {max_count}")
            out_bs: list[PlanFaceBaselineEntry] = []
            seen_bs: set[str] = set()
            for idx, fb in enumerate(raw_bs):
                if not isinstance(fb, dict):
                    raise MergePlanFormatError(f"{field_name}[{idx}] 必须为对象")
                unk_fb = set(fb.keys()) - _ALLOWED_FACE_BASELINE_KEYS
                if unk_fb:
                    raise MergePlanFormatError(f"{field_name}[{idx}] 包含未知字段：{sorted(unk_fb)}")
                rel = _validate_rel_path(fb.get("rel_path"), field_name=f"{field_name}[{idx}].rel_path")
                if rel in seen_bs:
                    raise MergePlanFormatError(f"{field_name} 存在重复路径：{rel!r}")
                seen_bs.add(rel)
                tier = fb.get("tier")
                if not isinstance(tier, str) or tier not in _ALLOWED_FACE_TIERS:
                    raise MergePlanFormatError(f"{field_name}[{idx}].tier 非法：{tier!r}")
                exists = fb.get("exists")
                if not isinstance(exists, bool):
                    raise MergePlanFormatError(f"{field_name}[{idx}].exists 必须为布尔值")
                sz = _validate_strict_int(fb.get("size"), field_name=f"{field_name}[{idx}].size")
                sha = _validate_sha256(
                    fb.get("sha256"),
                    field_name=f"{field_name}[{idx}].sha256",
                    allow_empty=not exists,
                )
                out_bs.append(PlanFaceBaselineEntry(rel_path=rel, tier=tier, exists=exists, size=sz, sha256=sha))
            return out_bs

        fb_list = _parse_baseline_list("face_baselines", MAX_FACE_BASELINES)
        ib_list = _parse_baseline_list("icon_baselines", MAX_ICON_BASELINES)

        hr = raw.get("has_romfs", False)
        if not isinstance(hr, bool):
            raise MergePlanFormatError("sources.vanilla.has_romfs 必须为布尔值")
        has_romfs = hr
        rd = raw.get("romfs_display_name")
        if rd is not None:
            romfs_disp = _validate_display_name(rd, field_name="sources.vanilla.romfs_display_name")
        raw_re = raw.get("read_error_rels", [])
        if not isinstance(raw_re, list):
            raise MergePlanFormatError("sources.vanilla.read_error_rels 必须为数组")
        for idx, rr in enumerate(raw_re):
            read_err_rels.append(_validate_rel_path(rr, field_name=f"read_error_rels[{idx}]"))

    return PlanSourceManifest(
        display_name=disp,
        manifest_sha256=m_sha,
        files=tuple(entries),
        face_baselines=tuple(fb_list),
        icon_baselines=tuple(ib_list),
        has_romfs=has_romfs,
        romfs_display_name=romfs_disp,
        read_error_rels=tuple(read_err_rels),
    )


def parse_merge_plan_bytes(
    data: bytes,
    *,
    source_path: Path | None = None,
) -> LoadedMergePlan:
    """Strictly parse and validate UTF-8 JSON merge plan bytes."""
    if not isinstance(data, (bytes, bytearray)):
        raise MergePlanFormatError("方案内容必须为字节序列")
    if len(data) > MAX_PLAN_FILE_BYTES:
        raise MergePlanLimitError(f"方案文件大小 {len(data)} B 超出上限 {MAX_PLAN_FILE_BYTES} B")
    if b"\x00" in data:
        raise MergePlanFormatError("方案文件包含非法 NUL 字节")
    try:
        text = bytes(data).decode("utf-8")
    except UnicodeDecodeError as exc:
        raise MergePlanFormatError(f"方案文件不是合法的 UTF-8 编码：{exc}") from exc

    try:
        root = json.loads(
            text,
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_nonfinite_constant,
        )
    except MergePlanError:
        raise
    except Exception as exc:
        raise MergePlanFormatError(f"方案 JSON 解析失败：{exc}") from exc

    if not isinstance(root, dict):
        raise MergePlanFormatError("方案根节点必须为 JSON 对象")
    _validate_no_surrogates(root, loc="$")
    unk_top = set(root.keys()) - _ALLOWED_TOP_KEYS
    if unk_top:
        raise MergePlanFormatError(f"方案包含未知顶级字段：{sorted(unk_top)}")

    fmt_id = root.get("format")
    if fmt_id != PLAN_FORMAT_ID:
        raise MergePlanFormatError(f"不是合法的 Mod 合并方案格式标识：{fmt_id!r}")

    schema_ver = root.get("schema_version")
    if isinstance(schema_ver, bool) or not isinstance(schema_ver, int):
        raise MergePlanVersionError(f"方案 schema_version 类型非法：{schema_ver!r}")
    if schema_ver != PLAN_SCHEMA_VERSION:
        raise MergePlanVersionError(
            f"不支持的方案 schema 版本：{schema_ver}（当前仅支持版本 {PLAN_SCHEMA_VERSION}）"
        )

    fp_ver = root.get("fingerprint_version")
    if isinstance(fp_ver, bool) or not isinstance(fp_ver, int) or fp_ver <= 0:
        raise MergePlanVersionError(f"方案 fingerprint_version 类型非法：{fp_ver!r}")
    if fp_ver > FINGERPRINT_VERSION:
        raise MergePlanVersionError(
            f"不支持的指纹规则版本：{fp_ver}（当前支持最高版本 {FINGERPRINT_VERSION}）"
        )

    saved_at = root.get("saved_at")
    if not isinstance(saved_at, str) or not saved_at.strip() or len(saved_at) > 64:
        raise MergePlanFormatError(f"saved_at 字段非法：{saved_at!r}")

    sources = root.get("sources")
    if not isinstance(sources, dict):
        raise MergePlanFormatError("sources 必须为 JSON 对象")
    if set(sources.keys()) != _ALLOWED_SOURCES_KEYS:
        raise MergePlanFormatError(f"sources 键集合非法：{sorted(sources.keys())}")

    van_m = _parse_source_manifest(sources["vanilla"], source_name="vanilla", is_vanilla=True)
    a_m = _parse_source_manifest(sources["mod_a"], source_name="mod_a", is_vanilla=False)
    b_m = _parse_source_manifest(sources["mod_b"], source_name="mod_b", is_vanilla=False)

    raw_conflicts = root.get("conflicts")
    if not isinstance(raw_conflicts, list):
        raise MergePlanFormatError("conflicts 必须为数组")
    if len(raw_conflicts) > MAX_PLAN_CONFLICTS:
        raise MergePlanLimitError(
            f"方案冲突条目数 {len(raw_conflicts)} 超出上限 {MAX_PLAN_CONFLICTS}"
        )

    parsed_conflicts: list[SavedConflictEntry] = []
    conflict_map: dict[tuple[str, str], SavedConflictEntry] = {}
    seen_cids: set[str] = set()
    chosen_cnt = 0

    for idx, rc in enumerate(raw_conflicts):
        if not isinstance(rc, dict):
            raise MergePlanFormatError(f"conflicts[{idx}] 必须为 JSON 对象")
        unk_c = set(rc.keys()) - _ALLOWED_CONFLICT_KEYS
        if unk_c:
            raise MergePlanFormatError(f"conflicts[{idx}] 包含未知字段：{sorted(unk_c)}")
        kind = rc.get("kind")
        if not isinstance(kind, str) or kind not in VALID_CONFLICT_KINDS:
            raise MergePlanFormatError(f"conflicts[{idx}].kind 非法：{kind!r}")
        cid = rc.get("conflict_id")
        if not isinstance(cid, str):
            raise MergePlanFormatError(f"conflicts[{idx}].conflict_id 必须为字符串")
        _validate_conflict_id_format(kind, cid)
        if cid in seen_cids or (kind, cid) in conflict_map:
            raise MergePlanFormatError(f"方案包含重复的冲突身份：{cid!r}")
        seen_cids.add(cid)

        ch = rc.get("choice")
        if ch is not None:
            if not isinstance(ch, str) or ch not in mm.VALID_CHOICES:
                raise MergePlanFormatError(f"conflicts[{idx}].choice 非法：{ch!r}")
            chosen_cnt += 1

        id_rel = rc.get("identity_reliable")
        if not isinstance(id_rel, bool):
            raise MergePlanFormatError(f"conflicts[{idx}].identity_reliable 必须为布尔值")

        fps = rc.get("fingerprints")
        if not isinstance(fps, dict) or set(fps.keys()) != _ALLOWED_FP_KEYS:
            raise MergePlanFormatError(f"conflicts[{idx}].fingerprints 结构非法")
        fp_base = _validate_sha256(fps.get("base"), field_name=f"conflicts[{idx}].fingerprints.base")
        fp_a = _validate_sha256(fps.get("a"), field_name=f"conflicts[{idx}].fingerprints.a")
        fp_b = _validate_sha256(fps.get("b"), field_name=f"conflicts[{idx}].fingerprints.b")

        raw_loc = rc.get("locator")
        if not isinstance(raw_loc, dict):
            raise MergePlanFormatError(f"conflicts[{idx}].locator 必须为 JSON 对象")
        unk_loc = set(raw_loc.keys()) - _ALLOWED_LOCATOR_KEYS
        if unk_loc:
            raise MergePlanFormatError(f"conflicts[{idx}].locator 包含未知字段：{sorted(unk_loc)}")
        loc_clean: dict[str, str] = {}
        for lk, lv in raw_loc.items():
            if not isinstance(lv, str):
                raise MergePlanFormatError(f"conflicts[{idx}].locator.{lk} 必须为字符串")
            if len(lv) > MAX_LOCATOR_STR_LEN:
                raise MergePlanLimitError(
                    f"conflicts[{idx}].locator.{lk} 长度超出上限 {MAX_LOCATOR_STR_LEN}"
                )
            if "\x00" in lv:
                raise MergePlanFormatError(f"conflicts[{idx}].locator.{lk} 包含非法 NUL 字符")
            if lk == "rel_path":
                _validate_rel_path(lv, field_name=f"conflicts[{idx}].locator.rel_path")
            loc_clean[lk] = lv
        if "rel_path" not in loc_clean:
            raise MergePlanFormatError(f"conflicts[{idx}].locator 缺少 rel_path")
        if kind == CONFLICT_KIND_RESOURCE:
            res_rel = json.loads(cid)[1]
            if loc_clean["rel_path"] != res_rel:
                raise MergePlanFormatError(
                    f"conflicts[{idx}] 普通资源 locator.rel_path 与 conflict_id 不一致：{loc_clean['rel_path']!r} != {res_rel!r}"
                )
            if "table" in loc_clean and loc_clean["table"] != mm.RESOURCE_TABLE_NAME:
                raise MergePlanFormatError(
                    f"conflicts[{idx}] 普通资源 locator.table 非法：{loc_clean['table']!r}"
                )
            if "field" in loc_clean and loc_clean["field"] != mm.RESOURCE_FIELD_NAME:
                raise MergePlanFormatError(
                    f"conflicts[{idx}] 普通资源 locator.field 非法：{loc_clean['field']!r}"
                )
            if "row_id" in loc_clean and loc_clean["row_id"] != res_rel:
                raise MergePlanFormatError(
                    f"conflicts[{idx}] 普通资源 locator.row_id 与路径不一致：{loc_clean['row_id']!r} != {res_rel!r}"
                )

        entry = SavedConflictEntry(
            kind=kind,
            conflict_id=cid,
            choice=ch,
            identity_reliable=id_rel,
            base_fp=fp_base,
            a_fp=fp_a,
            b_fp=fp_b,
            locator=loc_clean,
            identity_note=loc_clean.get("identity_note", ""),
        )
        parsed_conflicts.append(entry)
        conflict_map[entry.identity_key] = entry

    summary = root.get("summary")
    if summary is not None:
        if not isinstance(summary, dict):
            raise MergePlanFormatError("summary 必须为 JSON 对象")
        unk_s = set(summary.keys()) - _ALLOWED_SUMMARY_KEYS
        if unk_s:
            raise MergePlanFormatError(f"summary 包含未知字段：{sorted(unk_s)}")
        sc = _validate_strict_int(summary.get("conflict_count"), field_name="summary.conflict_count")
        cc = _validate_strict_int(summary.get("chosen_count"), field_name="summary.chosen_count")
        if sc != len(parsed_conflicts) or cc != chosen_cnt:
            raise MergePlanFormatError(
                f"summary 计数与 conflicts 不一致（声明 {sc}/{cc}，实际 {len(parsed_conflicts)}/{chosen_cnt}）"
            )

    return LoadedMergePlan(
        format_id=fmt_id,
        schema_version=schema_ver,
        fingerprint_version=fp_ver,
        saved_at=saved_at,
        vanilla=van_m,
        mod_a=a_m,
        mod_b=b_m,
        conflicts=tuple(parsed_conflicts),
        conflict_map=conflict_map,
        source_path=source_path,
    )


def load_merge_plan_file(plan_path: Path) -> LoadedMergePlan:
    """Strictly read and validate a merge plan JSON file from disk (read-only)."""
    p = Path(plan_path)
    if p.is_symlink():
        raise MergePlanPathError(f"出于安全限制，禁止加载符号链接方案文件：{p}")
    if not p.exists():
        raise MergePlanFormatError(f"方案文件不存在：{p}")
    if not p.is_file():
        raise MergePlanFormatError(f"方案路径不是普通文件：{p}")
    try:
        st = os.stat(p)
    except OSError as exc:
        raise MergePlanFormatError(f"无法读取方案文件属性：{exc}") from exc
    if st.st_size > MAX_PLAN_FILE_BYTES:
        raise MergePlanLimitError(
            f"方案文件大小 {st.st_size} B 超出上限 {MAX_PLAN_FILE_BYTES} B"
        )
    try:
        data = p.read_bytes()
    except OSError as exc:
        raise MergePlanFormatError(f"读取方案文件失败：{exc}") from exc
    return parse_merge_plan_bytes(data, source_path=p)


# ---------------------------------------------------------------------------
# Global Source Direction Detection & Per-Conflict Incremental Matching
# ---------------------------------------------------------------------------

def _invert_choice(choice: str | None) -> str | None:
    if choice == mm.CHOICE_A:
        return mm.CHOICE_B
    if choice == mm.CHOICE_B:
        return mm.CHOICE_A
    return choice


def detect_source_direction(
    saved_plan: LoadedMergePlan,
    current_plan: mm.MergePlan,
) -> SourceDirectionResult:
    """Determine global Mod A / Mod B direction strictly by complete, unique file-manifest SHA-256 matching.

    Never guesses direction from folder names, single-item values, or per-conflict heuristics.
    """
    cur_van_disp = _safe_display_name(current_plan.vanilla_raw or current_plan.vanilla_root, "vanilla")
    cur_a_disp = _safe_display_name(current_plan.mod_a_raw, "ModA")
    cur_b_disp = _safe_display_name(current_plan.mod_b_raw, "ModB")

    cur_van_m = _source_manifest_from_files(
        cur_van_disp,
        current_plan.vanilla_files,
        face_baseline_records=current_plan.face_baseline_records,
        icon_baseline_records=current_plan.icon_baseline_records,
        has_romfs=current_plan.romfs_root is not None,
        romfs_display_name=(
            _safe_display_name(current_plan.romfs_root, "romfs")
            if current_plan.romfs_root is not None
            else None
        ),
    )
    cur_a_m = _source_manifest_from_files(cur_a_disp, current_plan.mod_a_files)
    cur_b_m = _source_manifest_from_files(cur_b_disp, current_plan.mod_b_files)

    sa_map = saved_plan.mod_a.file_map()
    sb_map = saved_plan.mod_b.file_map()
    ca_map = cur_a_m.file_map()
    cb_map = cur_b_m.file_map()

    direct_match = (sa_map == ca_map) and (sb_map == cb_map)
    swapped_match = (sa_map == cb_map) and (sb_map == ca_map)

    aa_cnt = sum(1 for k, v in sa_map.items() if ca_map.get(k) == v)
    bb_cnt = sum(1 for k, v in sb_map.items() if cb_map.get(k) == v)
    ab_cnt = sum(1 for k, v in sa_map.items() if cb_map.get(k) == v)
    ba_cnt = sum(1 for k, v in sb_map.items() if ca_map.get(k) == v)

    # Compare vanilla baseline manifests & face baselines
    s_van_map = saved_plan.vanilla.file_map()
    c_van_map = cur_van_m.file_map()
    van_diffs: list[str] = []
    for rel in sorted(set(s_van_map) | set(c_van_map)):
        sv = s_van_map.get(rel)
        cv = c_van_map.get(rel)
        if sv != cv:
            if sv is None:
                van_diffs.append(f"原版新增依赖文件：{rel}")
            elif cv is None:
                van_diffs.append(f"原版不再依赖文件：{rel}")
            else:
                van_diffs.append(f"原版基线文件内容变化：{rel}")

    s_fb_map = saved_plan.vanilla.face_baseline_map()
    c_fb_map = cur_van_m.face_baseline_map()
    fb_diffs: list[str] = []
    for rel in sorted(set(s_fb_map) | set(c_fb_map)):
        sfb = s_fb_map.get(rel)
        cfb = c_fb_map.get(rel)
        if sfb != cfb:
            if sfb is None:
                fb_diffs.append(f"当前新增头像基线核对：{rel}（{cfb.tier}）")  # type: ignore[union-attr]
            elif cfb is None:
                fb_diffs.append(f"当前不再涉及头像基线：{rel}")
            else:
                fb_diffs.append(
                    f"头像基线变化：{rel}（原 {sfb.tier}/{'有' if sfb.exists else '无'} -> 现 {cfb.tier}/{'有' if cfb.exists else '无'}）"
                )
    s_ib_map = saved_plan.vanilla.icon_baseline_map()
    c_ib_map = cur_van_m.icon_baseline_map()
    ib_diffs: list[str] = []
    for rel in sorted(set(s_ib_map) | set(c_ib_map)):
        sib = s_ib_map.get(rel)
        cib = c_ib_map.get(rel)
        if sib != cib:
            if sib is None:
                ib_diffs.append(f"当前新增图标基线核对：{rel}（{cib.tier}）")  # type: ignore[union-attr]
            elif cib is None:
                ib_diffs.append(f"当前不再涉及图标基线：{rel}")
            else:
                ib_diffs.append(
                    f"图标基线变化：{rel}（原 {sib.tier}/{'有' if sib.exists else '无'} -> 现 {cib.tier}/{'有' if cib.exists else '无'}）"
                )
    van_status = "exact_match" if (not van_diffs and not fb_diffs and not ib_diffs) else "partial_change"

    if direct_match and not swapped_match:
        status = DIRECTION_DIRECT
        auto_dir: str | None = DIRECTION_DIRECT
        req_conf = False
        reason = "来源清单完整且唯一正向匹配（原 Mod A → 当前 Mod A，原 Mod B → 当前 Mod B）。"
    elif swapped_match and not direct_match:
        status = DIRECTION_SWAPPED
        auto_dir = DIRECTION_SWAPPED
        req_conf = False
        reason = "来源清单完整且唯一反向匹配（原 Mod A ↔ 当前 Mod B 对调）；将自动统一指纹方向并反转 A↔B 选择（BASE 保持）。"
    elif direct_match and swapped_match:
        status = "ambiguous"
        auto_dir = None
        req_conf = True
        reason = "Mod A 与 Mod B 文件清单完全相同，正向与对调方向等价/存在歧义，无法唯一自动确定方向，请明确选择或仅查看。"
    else:
        status = "unknown"
        auto_dir = None
        req_conf = True
        reason = (
            "至少一侧 Mod 文件清单或内容摘要已变化，无法自动确定来源方向（不会凭目录名或单条值猜测）；"
            "请明确指定原 A/B 与当前 A/B 的对应关系，或选择仅查看不恢复。"
        )

    return SourceDirectionResult(
        status=status,
        auto_direction=auto_dir,
        requires_confirmation=req_conf,
        reason=reason,
        saved_vanilla_name=saved_plan.vanilla.display_name,
        current_vanilla_name=cur_van_disp,
        saved_a_name=saved_plan.mod_a.display_name,
        saved_b_name=saved_plan.mod_b.display_name,
        current_a_name=cur_a_disp,
        current_b_name=cur_b_disp,
        vanilla_status=van_status,
        vanilla_diffs=tuple(van_diffs),
        face_baseline_diffs=tuple(fb_diffs),
        direct_file_matches=(aa_cnt, bb_cnt),
        swapped_file_matches=(ab_cnt, ba_cnt),
        saved_a_count=len(sa_map),
        saved_b_count=len(sb_map),
        current_a_count=len(ca_map),
        current_b_count=len(cb_map),
        icon_baseline_diffs=tuple(ib_diffs),
    )


def _format_locator_object_and_field(loc: dict[str, str], kind: str) -> tuple[str, str]:
    tbl = loc.get("table", "")
    grp = loc.get("group", "")
    rk = loc.get("row_key") or loc.get("row_id") or loc.get("texture_name") or ""
    fld = loc.get("field", "")
    if kind == CONFLICT_KIND_BIN_STRUCT_GROUP:
        obj = f"{tbl} / {grp or rk}" if tbl else (grp or rk)
        return obj, "整组结构"
    if kind == CONFLICT_KIND_BIN_STRUCT_ROW:
        obj = f"{tbl} / {rk}" if tbl else rk
        return obj, "整行结构"
    if kind == CONFLICT_KIND_MSBT:
        return f"[{loc.get('lang', grp)}] {rk}" if (loc.get("lang") or grp) else rk, fld or "text"
    if kind == CONFLICT_KIND_TERRAIN:
        scope = loc.get("scope_group_key") or grp
        return f"{scope} {rk}".strip(), fld
    if kind == CONFLICT_KIND_FACE:
        sarc = loc.get("sarc_entry", "")
        tex = loc.get("texture_name") or rk
        return f"{sarc} / {tex}" if sarc else tex, fld or "texture"
    if kind == CONFLICT_KIND_DISPOS:
        er_s = loc.get("excel_row", "")
        er_lbl = f"行{er_s}" if er_s else loc.get("row_id", "")
        obj = " / ".join(p for p in (tbl, grp, er_lbl, rk) if p) or loc.get("rel_path", "")
        return obj, loc.get("unit_label") or fld or mmd.DISPOS_FIELD_ROW_DISPLAY
    if kind == CONFLICT_KIND_ICON:
        sarc = loc.get("sarc_entry", "")
        tex = loc.get("texture_name") or rk
        return f"{sarc} / {tex}" if sarc else tex, fld or "texture"
    if kind == CONFLICT_KIND_RESOURCE:
        return f"{mm.RESOURCE_TABLE_NAME} / {loc.get('rel_path', '') or rk}", mm.RESOURCE_FIELD_DISPLAY
    parts = [p for p in (tbl, grp, rk) if p]
    return " / ".join(parts) or loc.get("rel_path", ""), fld


def _format_item_object_and_field(item: mm.MergeItem) -> tuple[str, str]:
    parts = [p for p in (item.table, item.group, item.row_display or item.row_key) if p]
    obj = " / ".join(parts) or item.rel_path
    fld = item.field_display or item.field or (
        "整组结构"
        if isinstance(item.struct_meta, dict) and item.struct_meta.get("object_kind") == "group"
        else ("整行结构" if isinstance(item.struct_meta, dict) else "")
    )
    return obj, fld


class _ObsoleteDiagIndex:
    """Prebuilt O(1) lookup index for diagnosing obsolete historical conflicts without O(n^2) scans."""

    def __init__(self, current_plan: mm.MergePlan) -> None:
        self.unchanged_set: frozenset[str] = frozenset(current_plan.unchanged_files)
        self.files = current_plan.files
        self.file_blockers: dict[str, str] = {}
        self.row_blockers: dict[tuple[str, str, str], str] = {}
        self.any_tbl_row_blockers: dict[tuple[str, str], str] = {}
        self.group_blockers: dict[tuple[str, str, str], str] = {}
        self.auto_bin_field: dict[tuple[str, str, str, str, str], str] = {}
        self.auto_struct_row_rk: dict[tuple[str, str, str], str] = {}
        self.auto_struct_row_id: dict[tuple[str, str, str], str] = {}
        self.auto_struct_grp_g: dict[tuple[str, str, str], str] = {}
        self.auto_struct_grp_rk: dict[tuple[str, str, str], str] = {}
        self.auto_msbt: dict[tuple[str, str], str] = {}
        self.auto_terrain: dict[tuple[str, str, str, str], str] = {}
        self.auto_face: dict[tuple[str, str], str] = {}
        self.auto_icon: dict[tuple[str, str], str] = {}
        self.auto_dispos_unit: dict[tuple[str, str, str, str], str] = {}
        self.auto_dispos_row: dict[tuple[str, str, str], str] = {}
        self.auto_resource: dict[str, str] = {}

        for rel, fp in current_plan.files.items():
            for it in fp.items:
                if it.kind == "blocker":
                    if not it.row_key and not it.table:
                        self.file_blockers.setdefault(rel, it.reason)
                    if it.row_key:
                        self.row_blockers.setdefault((rel, it.table, it.row_key), it.reason)
                        self.any_tbl_row_blockers.setdefault((rel, it.row_key), it.reason)
                    if it.group and it.table:
                        self.group_blockers.setdefault((rel, it.table, it.group), it.reason)
                elif it.kind == "auto":
                    lbl = it.status_label
                    self.auto_bin_field.setdefault((rel, it.table, it.group, it.row_id, it.field), lbl)
                    if it.row_key:
                        self.auto_struct_row_rk.setdefault((rel, it.table, it.row_key), lbl)
                        self.auto_struct_grp_rk.setdefault((rel, it.table, it.row_key), lbl)
                    if it.row_id:
                        self.auto_struct_row_id.setdefault((rel, it.table, it.row_id), lbl)
                    if it.group:
                        self.auto_struct_grp_g.setdefault((rel, it.table, it.group), lbl)
                    if it.table == "MSBT":
                        self.auto_msbt.setdefault((rel, it.row_key), lbl)
                    elif it.table == "地形":
                        self.auto_terrain.setdefault((rel, it.group, it.row_id, it.field), lbl)
                    elif it.table == "头像":
                        self.auto_face.setdefault((rel, it.row_key), lbl)
                    elif it.table == "图标":
                        self.auto_icon.setdefault((rel, it.row_key), lbl)
                    elif fp.category == "resource":
                        self.auto_resource.setdefault(rel, lbl)
                    elif it.table == mmd.DISPOS_TABLE_NAME and it.row_id.startswith("er:"):
                        if it.field:
                            self.auto_dispos_unit.setdefault((rel, it.group, it.row_id, it.field), lbl)
                        else:
                            self.auto_dispos_row.setdefault((rel, it.group, it.row_id), lbl)

    def diagnose(self, saved_entry: SavedConflictEntry) -> str:
        rel = saved_entry.locator.get("rel_path", "")
        if rel in self.unchanged_set:
            return "原冲突已失效（所在文件当前相对原版无改动）"
        fp = self.files.get(rel)
        if fp is None:
            return "原冲突已失效（所在文件在当前分析中未涉及或已移除）"

        s_tbl = saved_entry.locator.get("table", "")
        s_grp = saved_entry.locator.get("group", "")
        s_rid = saved_entry.locator.get("row_id", "")
        s_rk = saved_entry.locator.get("row_key", "")
        s_fld = saved_entry.locator.get("field", "")

        blk = self.file_blockers.get(rel)
        if blk is None and s_rk:
            blk = (
                self.row_blockers.get((rel, s_tbl, s_rk))
                if s_tbl
                else self.any_tbl_row_blockers.get((rel, s_rk))
            )
        if blk is None and saved_entry.kind == CONFLICT_KIND_BIN_STRUCT_GROUP and s_grp and s_tbl:
            blk = self.group_blockers.get((rel, s_tbl, s_grp))
        if blk is not None:
            return f"原冲突已转为阻断项（{blk}）"

        kind = saved_entry.kind
        if kind == CONFLICT_KIND_BIN_FIELD:
            st = self.auto_bin_field.get((rel, s_tbl, s_grp, s_rid, s_fld))
            if st is not None:
                return f"原冲突已转为自动合并（{st}）"
        elif kind == CONFLICT_KIND_BIN_STRUCT_ROW:
            st = self.auto_struct_row_rk.get((rel, s_tbl, s_rk)) or self.auto_struct_row_id.get(
                (rel, s_tbl, f"key:{s_rk}")
            )
            if st is not None:
                return f"原结构冲突已转为自动合并（{st}）"
        elif kind == CONFLICT_KIND_BIN_STRUCT_GROUP:
            st = self.auto_struct_grp_g.get((rel, s_tbl, s_grp)) or self.auto_struct_grp_rk.get(
                (rel, s_tbl, s_rk)
            )
            if st is not None:
                return f"原分组冲突已转为自动合并（{st}）"
        elif kind == CONFLICT_KIND_MSBT:
            st = self.auto_msbt.get((rel, s_rk))
            if st is not None:
                return f"原标签冲突已转为自动合并（{st}）"
        elif kind == CONFLICT_KIND_TERRAIN:
            scope_gk = saved_entry.locator.get("scope_group_key", "")
            exp_grp = "基础图" if scope_gk == "base" else (f"子地图 {scope_gk[4:]}" if scope_gk.startswith("sub:") else "")
            if exp_grp:
                st = self.auto_terrain.get((rel, exp_grp, s_rid, s_fld))
                if st is not None:
                    return f"原地形冲突已转为自动合并（{st}）"
        elif kind == CONFLICT_KIND_FACE:
            tex_k = saved_entry.locator.get("texture_name", s_rk)
            st = self.auto_face.get((rel, tex_k))
            if st is not None:
                return f"原头像冲突已转为自动合并（{st}）"
        elif kind == CONFLICT_KIND_DISPOS:
            st = (
                self.auto_dispos_unit.get((rel, s_grp, s_rid, s_fld))
                if s_fld and s_fld != mmd.DISPOS_FIELD_ROW_DISPLAY
                else self.auto_dispos_row.get((rel, s_grp, s_rid))
            )
            if st is not None:
                return f"原出击配置冲突已转为自动合并（{st}）"
        elif kind == CONFLICT_KIND_ICON:
            tex_k = saved_entry.locator.get("texture_name", s_rk)
            st = self.auto_icon.get((rel, tex_k))
            if st is not None:
                return f"原图标冲突已转为自动合并（{st}）"
        elif kind == CONFLICT_KIND_RESOURCE:
            st = self.auto_resource.get(rel)
            if st is not None:
                return f"原普通资源冲突已转为自动合并（{st}）"

        if fp.blocker_count > 0:
            return "原冲突已失效（所在文件当前存在阻断项）"
        return "原冲突已失效（当前不再构成冲突）"


def _diagnose_obsolete_reason(saved_entry: SavedConflictEntry, current_plan: mm.MergePlan) -> str:
    return _ObsoleteDiagIndex(current_plan).diagnose(saved_entry)


def match_merge_plan(
    saved_plan: LoadedMergePlan,
    current_plan: mm.MergePlan,
    *,
    direction: str = DIRECTION_AUTO,
) -> ReuseReport:
    """Match a loaded merge plan against a freshly analyzed `MergePlan` with strict 3-way semantic verification."""
    if direction not in VALID_DIRECTIONS:
        raise MergePlanError(f"无效的来源方向参数：{direction!r}")

    dir_res = detect_source_direction(saved_plan, current_plan)
    notices: list[str] = []

    if direction == DIRECTION_INSPECT_ONLY:
        applied_dir: str | None = None
        inspect_only = True
        notices.append("当前以「仅查看不恢复」模式加载方案：不自动写入任何历史选择，请逐项人工确认。")
    elif direction == DIRECTION_AUTO:
        if dir_res.auto_direction is not None:
            applied_dir = dir_res.auto_direction
            inspect_only = False
        else:
            applied_dir = None
            inspect_only = True
            notices.append(
                "缺乏可靠的全局来源对应关系，未自动恢复任何选择；请明确指定来源方向（正向/对调）或人工逐项确认。"
            )
    else:
        applied_dir = direction
        inspect_only = False

    if dir_res.vanilla_status == "partial_change":
        notices.append(
            f"原版或头像基线存在局部变动（原版文件差异 {len(dir_res.vanilla_diffs)} 处，头像基线差异 {len(dir_res.face_baseline_diffs)} 处）；仅受影响的冲突需重新确认。"
        )
    if current_plan.blocker_count > 0:
        notices.append(
            f"当前新分析结果存在 {current_plan.blocker_count} 个阻断项，无论恢复多少历史选择均禁止导出。"
        )
    fp_compatible = saved_plan.fingerprint_version == FINGERPRINT_VERSION
    if not fp_compatible:
        notices.append(
            f"历史方案指纹规则版本（v{saved_plan.fingerprint_version}）与当前规则（v{FINGERPRINT_VERSION}）不兼容，所有历史选择均需重新确认。"
        )

    # Extract current conflicts with frozen semantic fingerprints
    current_by_key: dict[tuple[str, str], tuple[mm.MergeItem, dict[str, Any]]] = {}
    for cid in sorted(current_plan.conflicts.keys()):
        item = current_plan.conflicts[cid]
        sfp = _extract_item_semantic_fp(item)
        key = (str(sfp["kind"]), cid)
        current_by_key[key] = (item, sfp)

    restored_choices: dict[str, str] = {}
    current_entries: list[ReuseReportEntry] = []
    obsolete_entries: list[ReuseReportEntry] = []

    restored_cnt = 0
    changed_cnt = 0
    unselected_cnt = 0
    added_cnt = 0

    matched_saved_keys: set[tuple[str, str]] = set()

    for key in sorted(current_by_key.keys(), key=lambda k: (current_by_key[k][0].rel_path, k[1])):
        item, sfp = current_by_key[key]
        cid = item.conflict_id
        assert cid is not None
        kind = str(sfp["kind"])
        obj_lbl, fld_lbl = _format_item_object_and_field(item)
        cur_loc = dict(sfp.get("locator") or {"rel_path": item.rel_path})
        cur_reliable = bool(sfp.get("identity_reliable", False))
        cur_id_note = str(sfp.get("identity_note") or "")

        saved = saved_plan.conflict_map.get(key)
        if saved is None:
            added_cnt += 1
            current_entries.append(
                ReuseReportEntry(
                    status=REUSE_ADDED,
                    kind=kind,
                    conflict_id=cid,
                    rel_path=item.rel_path,
                    object_label=obj_lbl,
                    field_label=fld_lbl,
                    historical_choice=None,
                    mapped_choice=None,
                    diff_sides=(),
                    reason="当前分析新增的冲突（历史方案中不存在）",
                    locator=cur_loc,
                )
            )
            continue

        matched_saved_keys.add(key)

        if not fp_compatible:
            changed_cnt += 1
            current_entries.append(
                ReuseReportEntry(
                    status=REUSE_CHANGED,
                    kind=kind,
                    conflict_id=cid,
                    rel_path=item.rel_path,
                    object_label=obj_lbl,
                    field_label=fld_lbl,
                    historical_choice=saved.choice,
                    mapped_choice=None,
                    diff_sides=("rule_version",),
                    reason=f"指纹规则版本不兼容（历史 v{saved_plan.fingerprint_version} vs 当前 v{FINGERPRINT_VERSION}），需重新确认",
                    locator=cur_loc,
                )
            )
            continue

        if not cur_reliable or not saved.identity_reliable:
            changed_cnt += 1
            note = cur_id_note or saved.identity_note or "位置型或不可靠身份无法证明与历史对象一致，需人工确认"
            current_entries.append(
                ReuseReportEntry(
                    status=REUSE_CHANGED,
                    kind=kind,
                    conflict_id=cid,
                    rel_path=item.rel_path,
                    object_label=obj_lbl,
                    field_label=fld_lbl,
                    historical_choice=saved.choice,
                    mapped_choice=None,
                    diff_sides=("identity",),
                    reason=note,
                    locator=cur_loc,
                )
            )
            continue

        if inspect_only or applied_dir is None:
            base_diff = saved.base_fp != str(sfp["base"])
            if saved.choice is None and not base_diff:
                unselected_cnt += 1
                current_entries.append(
                    ReuseReportEntry(
                        status=REUSE_UNSELECTED,
                        kind=kind,
                        conflict_id=cid,
                        rel_path=item.rel_path,
                        object_label=obj_lbl,
                        field_label=fld_lbl,
                        historical_choice=None,
                        mapped_choice=None,
                        diff_sides=("direction",),
                        reason="历史方案中未选择（当前来源方向未确认 / 仅查看模式）",
                        locator=cur_loc,
                    )
                )
            else:
                changed_cnt += 1
                d_sides = ("BASE", "direction") if base_diff else ("direction",)
                current_entries.append(
                    ReuseReportEntry(
                        status=REUSE_CHANGED,
                        kind=kind,
                        conflict_id=cid,
                        rel_path=item.rel_path,
                        object_label=obj_lbl,
                        field_label=fld_lbl,
                        historical_choice=saved.choice,
                        mapped_choice=None,
                        diff_sides=d_sides,
                        reason=(
                            "原版基线已变化且来源方向未确认，未自动恢复"
                            if base_diff
                            else "来源方向未确认或处于仅查看模式，未自动恢复历史选择"
                        ),
                        locator=cur_loc,
                    )
                )
            continue

        # Align saved A/B fingerprints to current A/B coordinates before comparing
        base_ok = saved.base_fp == str(sfp["base"])
        if applied_dir == DIRECTION_DIRECT:
            a_ok = saved.a_fp == str(sfp["a"])
            b_ok = saved.b_fp == str(sfp["b"])
            mapped_ch = saved.choice
        else:  # DIRECTION_SWAPPED: saved A -> cur B, saved B -> cur A
            a_ok = saved.b_fp == str(sfp["a"])
            b_ok = saved.a_fp == str(sfp["b"])
            mapped_ch = _invert_choice(saved.choice)

        diffs: list[str] = []
        if not base_ok:
            diffs.append("BASE")
        if not a_ok:
            diffs.append("A")
        if not b_ok:
            diffs.append("B")

        if diffs:
            changed_cnt += 1
            diff_txt = "、".join(diffs)
            hist_note = f"（曾选 {saved.choice}）" if saved.choice is not None else "（历史未选）"
            current_entries.append(
                ReuseReportEntry(
                    status=REUSE_CHANGED,
                    kind=kind,
                    conflict_id=cid,
                    rel_path=item.rel_path,
                    object_label=obj_lbl,
                    field_label=fld_lbl,
                    historical_choice=saved.choice,
                    mapped_choice=None,
                    diff_sides=tuple(diffs),
                    reason=f"{diff_txt} 侧有效语义内容已变化{hist_note}，已留空等待重新确认",
                    locator=cur_loc,
                )
            )
            continue

        # All 3 sides match semantically!
        if saved.choice is None:
            unselected_cnt += 1
            current_entries.append(
                ReuseReportEntry(
                    status=REUSE_UNSELECTED,
                    kind=kind,
                    conflict_id=cid,
                    rel_path=item.rel_path,
                    object_label=obj_lbl,
                    field_label=fld_lbl,
                    historical_choice=None,
                    mapped_choice=None,
                    diff_sides=(),
                    reason="三方语义未变化，历史方案中尚未选择（仍待选择）",
                    locator=cur_loc,
                )
            )
            continue

        assert mapped_ch in mm.VALID_CHOICES
        restored_cnt += 1
        restored_choices[cid] = mapped_ch
        if applied_dir == DIRECTION_SWAPPED and saved.choice in (mm.CHOICE_A, mm.CHOICE_B):
            r_reason = f"三方语义完全匹配（A↔B 对调），已将历史选择 {saved.choice} 映射恢复为 {mapped_ch}"
        else:
            r_reason = f"三方语义完全匹配，已自动恢复选择 {mapped_ch}"
        current_entries.append(
            ReuseReportEntry(
                status=REUSE_RESTORED,
                kind=kind,
                conflict_id=cid,
                rel_path=item.rel_path,
                object_label=obj_lbl,
                field_label=fld_lbl,
                historical_choice=saved.choice,
                mapped_choice=mapped_ch,
                diff_sides=(),
                reason=r_reason,
                locator=cur_loc,
            )
        )

    # Historical-only conflicts -> obsolete list (NEVER written back to choices!)
    obsolete_candidates = [
        saved for saved in saved_plan.conflicts if saved.identity_key not in matched_saved_keys
    ]
    if obsolete_candidates:
        obs_diag_index = _ObsoleteDiagIndex(current_plan)
        for saved in sorted(obsolete_candidates, key=lambda e: (e.locator.get("rel_path", ""), e.conflict_id)):
            obj_lbl, fld_lbl = _format_locator_object_and_field(saved.locator, saved.kind)
            obsolete_entries.append(
                ReuseReportEntry(
                    status=REUSE_OBSOLETE,
                    kind=saved.kind,
                    conflict_id=saved.conflict_id,
                    rel_path=saved.locator.get("rel_path", ""),
                    object_label=obj_lbl,
                    field_label=fld_lbl,
                    historical_choice=saved.choice,
                    mapped_choice=None,
                    diff_sides=(),
                    reason=obs_diag_index.diagnose(saved),
                    locator=dict(saved.locator),
                )
            )

    eff_items, _eff_f, _eff_r = mm.build_effective_items_for_choices(current_plan, restored_choices)
    cur_auto_cnt = sum(1 for it in eff_items if it.kind == "auto")

    return ReuseReport(
        plan_path=saved_plan.source_path,
        saved_at=saved_plan.saved_at,
        direction_result=dir_res,
        applied_direction=applied_dir,
        inspect_only=inspect_only,
        saved_conflict_count=saved_plan.conflict_count,
        saved_chosen_count=saved_plan.chosen_count,
        current_conflict_count=current_plan.conflict_count,
        current_auto_count=cur_auto_cnt,
        current_blocker_count=current_plan.blocker_count,
        restored_count=restored_cnt,
        changed_count=changed_cnt,
        unselected_count=unselected_cnt,
        added_count=added_cnt,
        obsolete_count=len(obsolete_entries),
        restored_choices=restored_choices,
        current_entries=tuple(current_entries),
        obsolete_entries=tuple(obsolete_entries),
        notices=tuple(notices),
    )


def load_and_analyze_merge_plan(
    plan_path: Path,
    vanilla: Path,
    mod_a: Path,
    mod_b: Path,
    *,
    romfs_root: Path | None = None,
    direction: str = DIRECTION_AUTO,
) -> tuple[LoadedMergePlan, mm.MergePlan, ReuseReport]:
    """Strictly load plan JSON, freshly analyze current inputs on disk, and compute incremental reuse report."""
    loaded = load_merge_plan_file(Path(plan_path))
    fresh_plan = mm.analyze_merge(
        Path(vanilla),
        Path(mod_a),
        Path(mod_b),
        romfs_root=Path(romfs_root) if romfs_root is not None else None,
    )
    report = match_merge_plan(loaded, fresh_plan, direction=direction)
    return loaded, fresh_plan, report
