"""mod_merge_terrain.py - Headless (no-Tk) coordinate-level Terrain JSON three-way merge and readback verification.

Handles `GameData/Terrains/*.txt` files for two-Mod merging:
- Strict UTF-8 JSON parsing & validation (rejects duplicate keys at any depth, non-finite numbers,
  booleans as integers, invalid types/dimensions/layouts, empty/duplicate submap names, invalid
  submap bounds, duplicate coordinates within the same submap & layer, and main-map out-of-bounds
  coordinates)
- Fixed-32 stride (`len == 1024`) and compact (`len == width * height`) layout handling, preserving
  and independently three-way merging out-of-view slots when modified
- Submap matching by raw `name` with main-map absolute `(x, z)` coordinates (never shifting by
  `offsetX`/`offsetZ` and never clipping against the submap rectangle)
- Independent three-way merging for base map, existing submaps, newly added submaps, `unders` vs
  `uppers`, sparse record extra properties, and root/submap unknown JSON fields
- Lossless rebuilding / whole-source fast-path / vanilla-equivalent omission
- Independent disk readback verification covering dimensions, layout, every slot of both layers,
  all submaps & bounds, all sparse records, unmodified data, and unknown fields
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
import json
import math
from pathlib import Path
from typing import Any, Callable

CHOICE_A = "A"
CHOICE_B = "B"
CHOICE_BASE = "BASE"
VALID_CHOICES = frozenset({CHOICE_A, CHOICE_B, CHOICE_BASE})

TERRAIN_NO_OVERRIDE_DISPLAY = "（无覆盖）"
TERRAIN_REMOVED_OVERRIDE_DISPLAY = "（移除覆盖）"
TERRAIN_DROP_ADDED_DISPLAY = "（不保留新增覆盖）"
TERRAIN_EMPTY_STR_DISPLAY = "（空字符串）"
TERRAIN_ABSENT_FIELD_DISPLAY = "（不存在）"
TERRAIN_DELETED_FIELD_DISPLAY = "（已删除）"

_SYSTEM_TERRAIN_MARKERS = frozenset({
    TERRAIN_NO_OVERRIDE_DISPLAY,
    TERRAIN_REMOVED_OVERRIDE_DISPLAY,
    TERRAIN_DROP_ADDED_DISPLAY,
    TERRAIN_EMPTY_STR_DISPLAY,
    TERRAIN_ABSENT_FIELD_DISPLAY,
    TERRAIN_DELETED_FIELD_DISPLAY,
})

_KNOWN_ROOT_KEYS = frozenset({"width", "height", "unders", "uppers", "submaps"})
_KNOWN_SUBMAP_KEYS = frozenset({"name", "offsetX", "offsetZ", "sizeX", "sizeZ", "unders", "uppers"})
_KNOWN_RECORD_KEYS = frozenset({"tid", "x", "z"})
_LAYERS = ("unders", "uppers")
_LAYER_LABELS = {
    "unders": "下层 (unders)",
    "uppers": "上层 (uppers)",
}


class _AbsentType:
    """Dedicated sentinel distinguishing missing submap records / unknown fields from None or ''."""

    def __repr__(self) -> str:
        return "<ABSENT>"


_ABSENT = _AbsentType()


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------

class TerrainBlockError(ValueError):
    """Raised when a terrain input or merge operation cannot be performed safely."""

    def __init__(
        self,
        reason: str,
        *,
        scope: str = "",
        field_name: str = "",
        location: str = "",
    ) -> None:
        super().__init__(reason)
        self.reason = reason
        self.scope = scope
        self.field_name = field_name
        self.location = location


class TerrainUnresolvedConflictError(ValueError):
    """Raised during export when a terrain coordinate conflict lacks a valid choice."""


class TerrainReadbackError(ValueError):
    """Raised when staged terrain readback does not match the merged plan."""


# ---------------------------------------------------------------------------
# Path, Conflict ID & Strict Type/JSON Helpers
# ---------------------------------------------------------------------------

def is_terrain_rel_path(rel_posix: str) -> bool:
    """Return True if canonical RomFS relative path is `GameData/Terrains/*.txt`."""
    parts = Path(rel_posix).parts
    return (
        len(parts) == 3
        and parts[0].lower() == "gamedata"
        and parts[1].lower() == "terrains"
        and parts[2].lower().endswith(".txt")
    )


def make_terrain_conflict_id(
    rel_path: str,
    group_key: str,
    row_id: str,
    field_name: str,
) -> str:
    """Canonical conflict ID matching `mod_merge.make_conflict_id(rel_path, 'Terrain', group_key, row_id, field_name)`."""
    return json.dumps(
        [rel_path, "Terrain", group_key, row_id, field_name],
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _is_strict_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def json_strict_equal(a: Any, b: Any) -> bool:
    """Deep JSON equality distinguishing missing sentinel, None, bool, int, Decimal/float, str, list, dict."""
    if a is _ABSENT or b is _ABSENT:
        return a is _ABSENT and b is _ABSENT
    if type(a) is not type(b):
        return False
    if a is None or isinstance(a, (bool, int, str)):
        return a == b
    if isinstance(a, Decimal):
        if not a.is_finite() or not b.is_finite():
            return False
        if a == 0 and b == 0:
            return a.is_signed() == b.is_signed()
        return a == b
    if isinstance(a, float):
        if math.isnan(a) or math.isnan(b):
            return False
        return a == b and math.copysign(1.0, a) == math.copysign(1.0, b)
    if isinstance(a, list):
        return len(a) == len(b) and all(json_strict_equal(x, y) for x, y in zip(a, b))
    if isinstance(a, dict):
        if a.keys() != b.keys():
            return False
        return all(json_strict_equal(a[k], b[k]) for k in a)
    return a == b


def _dumps_json_exact(
    val: Any,
    *,
    indent: int | None = None,
    sort_keys: bool = False,
    _level: int = 0,
) -> str:
    """Serialize JSON losslessly (preserving Decimal precision verbatim) with strict finite & UTF-8 checks."""
    if val is None:
        return "null"
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, int):
        return str(val)
    if isinstance(val, Decimal):
        if not val.is_finite():
            raise ValueError(f"Non-finite Decimal value: {val!r}")
        s = str(val)
        if "." not in s and "e" not in s.lower():
            s += ".0"
        return s
    if isinstance(val, float):
        if not math.isfinite(val):
            raise ValueError(f"Non-finite float value: {val!r}")
        return json.dumps(val, allow_nan=False)
    if isinstance(val, str):
        try:
            val.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise ValueError(f"String contains lone Unicode surrogate: {exc}") from exc
        return json.dumps(val, ensure_ascii=False, allow_nan=False)
    if isinstance(val, list):
        if not val:
            return "[]"
        if indent is None:
            return "[" + ", ".join(_dumps_json_exact(item, indent=None, sort_keys=sort_keys) for item in val) + "]"
        pad = " " * (indent * (_level + 1))
        close_pad = " " * (indent * _level)
        inner = ",\n".join(
            f"{pad}{_dumps_json_exact(item, indent=indent, sort_keys=sort_keys, _level=_level + 1)}"
            for item in val
        )
        return f"[\n{inner}\n{close_pad}]"
    if isinstance(val, dict):
        if not val:
            return "{}"
        keys = sorted(val.keys()) if sort_keys else list(val.keys())
        if indent is None:
            pairs = ", ".join(
                f"{_dumps_json_exact(str(k), indent=None, sort_keys=sort_keys)}: "
                f"{_dumps_json_exact(val[k], indent=None, sort_keys=sort_keys)}"
                for k in keys
            )
            return "{" + pairs + "}"
        pad = " " * (indent * (_level + 1))
        close_pad = " " * (indent * _level)
        pairs = ",\n".join(
            f"{pad}{_dumps_json_exact(str(k), indent=indent, sort_keys=sort_keys, _level=_level + 1)}: "
            f"{_dumps_json_exact(val[k], indent=indent, sort_keys=sort_keys, _level=_level + 1)}"
            for k in keys
        )
        return f"{{\n{pairs}\n{close_pad}}}"
    return json.dumps(val, ensure_ascii=False, allow_nan=False)


def _disambiguate_literal_tid(tid: str) -> str:
    if tid in _SYSTEM_TERRAIN_MARKERS:
        return f"「{tid}」（字面 TID）"
    return tid


def format_terrain_tid(
    tid: str,
    tid_zh_lookup: Callable[[str], str | None] | None = None,
) -> str:
    """Format a raw TID string with Chinese name (if available) while always preserving raw TID."""
    if tid == "":
        return TERRAIN_EMPTY_STR_DISPLAY
    safe_tid = _disambiguate_literal_tid(tid)
    zh = tid_zh_lookup(tid) if tid_zh_lookup is not None else None
    if zh and zh != tid:
        return f"{zh} ({safe_tid})"
    return safe_tid


def _record_extra_fields(rec: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in rec.items() if k not in _KNOWN_RECORD_KEYS}


def format_submap_record_display(
    rec: dict[str, Any] | _AbsentType,
    *,
    existed_in_base: bool,
    tid_zh_lookup: Callable[[str], str | None] | None = None,
) -> str:
    """Format a submap sparse record (or absence sentinel) unambiguously for UI preview."""
    if isinstance(rec, _AbsentType):
        return TERRAIN_REMOVED_OVERRIDE_DISPLAY if existed_in_base else TERRAIN_NO_OVERRIDE_DISPLAY
    base_str = format_terrain_tid(str(rec["tid"]), tid_zh_lookup)
    extras = _record_extra_fields(rec)
    if extras:
        extra_txt = _dumps_json_exact(extras, indent=None, sort_keys=True)
        return f"{base_str} [附加属性: {extra_txt}]"
    return base_str


def format_unknown_field_display(
    val: Any,
    *,
    existed_in_base: bool,
) -> str:
    """Format an unknown JSON field value (or absence sentinel) unambiguously."""
    if isinstance(val, _AbsentType):
        return TERRAIN_DELETED_FIELD_DISPLAY if existed_in_base else TERRAIN_ABSENT_FIELD_DISPLAY
    return _dumps_json_exact(val, indent=None, sort_keys=True)


def _format_extra_attr_diff(
    b_rec: dict[str, Any] | _AbsentType,
    a_rec: dict[str, Any] | _AbsentType,
    o_rec: dict[str, Any] | _AbsentType,
) -> str:
    """Build a concise explanation when submap conflict involves extra unknown record attributes."""
    b_ex = _record_extra_fields(b_rec) if isinstance(b_rec, dict) else {}
    a_ex = _record_extra_fields(a_rec) if isinstance(a_rec, dict) else {}
    o_ex = _record_extra_fields(o_rec) if isinstance(o_rec, dict) else {}
    if not (b_ex or a_ex or o_ex):
        return ""
    if json_strict_equal(b_ex, a_ex) and json_strict_equal(b_ex, o_ex):
        return ""

    def _fmt(r: dict[str, Any] | _AbsentType, ex: dict[str, Any]) -> str:
        if isinstance(r, _AbsentType):
            return "无记录"
        return _dumps_json_exact(ex, indent=None, sort_keys=True) if ex else "无附加属性"

    return f"包含稀疏记录附加属性差异（原版={_fmt(b_rec, b_ex)}；Mod A={_fmt(a_rec, a_ex)}；Mod B={_fmt(o_rec, o_ex)}），选择时将采用对应完整记录。"


# ---------------------------------------------------------------------------
# Data Models
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ParsedSubmap:
    """Strictly validated submap entry inside a terrain JSON file."""

    name: str
    offset_x: int
    offset_z: int
    size_x: int
    size_z: int
    unders: dict[tuple[int, int], dict[str, Any]]
    uppers: dict[tuple[int, int], dict[str, Any]]
    unders_order: tuple[tuple[int, int], ...]
    uppers_order: tuple[tuple[int, int], ...]
    unknown: dict[str, Any]
    raw_obj: dict[str, Any]

    @property
    def bounds(self) -> tuple[int, int, int, int]:
        return (self.offset_x, self.offset_z, self.size_x, self.size_z)

    def layer_map(self, layer: str) -> dict[tuple[int, int], dict[str, Any]]:
        return self.unders if layer == "unders" else self.uppers

    def layer_order(self, layer: str) -> tuple[tuple[int, int], ...]:
        return self.unders_order if layer == "unders" else self.uppers_order


@dataclass
class ParsedTerrain:
    """Strictly validated terrain JSON document."""

    raw_bytes: bytes
    raw_obj: dict[str, Any]
    width: int
    height: int
    layout: str  # "fixed32" | "compact"
    stride: int
    arr_len: int
    unders: tuple[str, ...]
    uppers: tuple[str, ...]
    has_submaps_key: bool
    submaps: dict[str, ParsedSubmap]
    submap_order: tuple[str, ...]
    root_unknown: dict[str, Any]

    def layer_array(self, layer: str) -> tuple[str, ...]:
        return self.unders if layer == "unders" else self.uppers


@dataclass(frozen=True)
class ExpectedSubmap:
    """Expected semantic state of a single submap after applying merge plan & choices."""

    name: str
    offset_x: int
    offset_z: int
    size_x: int
    size_z: int
    unders: dict[tuple[int, int], dict[str, Any]]
    uppers: dict[tuple[int, int], dict[str, Any]]
    unknown: dict[str, Any]

    @property
    def bounds(self) -> tuple[int, int, int, int]:
        return (self.offset_x, self.offset_z, self.size_x, self.size_z)

    def layer_map(self, layer: str) -> dict[tuple[int, int], dict[str, Any]]:
        return self.unders if layer == "unders" else self.uppers


@dataclass(frozen=True)
class ExpectedTerrain:
    """Expected semantic state of a terrain file after applying merge plan & choices."""

    width: int
    height: int
    layout: str
    stride: int
    arr_len: int
    unders: tuple[str, ...]
    uppers: tuple[str, ...]
    submaps: dict[str, ExpectedSubmap]
    root_unknown: dict[str, Any]

    def layer_array(self, layer: str) -> tuple[str, ...]:
        return self.unders if layer == "unders" else self.uppers


@dataclass
class TerrainEntryRecord:
    """Single preview/blocker/conflict record produced by terrain merge analysis."""

    kind: str  # "auto" | "conflict" | "blocker"
    scope_group_key: str  # "base" | "sub:<name>" | "file"
    scope_display: str  # "基础图" | "子地图 <name>" | ""
    row_id: str
    row_key: str
    row_display: str
    field: str
    field_display: str
    base_display: str
    a_display: str
    b_display: str
    auto_result_display: str | None
    status: str
    reason: str = ""
    conflict_id: str | None = None
    base_absent: bool = False
    sort_key: tuple[Any, ...] = field(default_factory=tuple)
    semantic_raw: dict[str, Any] | None = None


@dataclass
class TerrainAnalysisResult:
    """Analysis result for a single `GameData/Terrains/*.txt` file."""

    rel_path: str
    in_vanilla: bool
    in_a: bool
    in_b: bool
    unchanged: bool
    strategy: str  # "skip_unchanged" | "copy_a" | "copy_b" | "copy_same" | "merge_terrain" | "blocked"
    records: list[TerrainEntryRecord] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    introduced_preview_tids: list[tuple[str, str]] = field(default_factory=list)


@dataclass
class TerrainBuildResult:
    """Built terrain JSON payload and full expected semantic structure for disk readback."""

    rel_path: str
    omitted: bool
    json_bytes: bytes | None
    used_source_fast_path: str | None  # None | "A" | "B"
    expected_doc: ExpectedTerrain
    introduced_tids: list[tuple[str, str]] = field(default_factory=list)
    modified_out_of_view_slots: tuple[tuple[str, int], ...] = ()
    is_new_file: bool = False


# ---------------------------------------------------------------------------
# Strict JSON Parsing & Structural Validation
# ---------------------------------------------------------------------------

def _parse_json_strict(raw_bytes: bytes, *, rel_path: str, side_label: str) -> Any:
    if not raw_bytes:
        raise TerrainBlockError(
            f"{side_label} 的 {rel_path} 文件为空，不是有效的 UTF-8 JSON 地形文件",
            field_name="root",
        )
    if raw_bytes.startswith(b"\xef\xbb\xbf"):
        raise TerrainBlockError(
            f"{side_label} 的 {rel_path} 包含 UTF-8 BOM 头，不符合严格 JSON 地形格式要求",
            field_name="root",
        )
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise TerrainBlockError(
            f"{side_label} 的 {rel_path} 不是有效的 UTF-8 编码：{exc}",
            field_name="root",
        ) from exc

    def _reject_dup_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for k, v in pairs:
            if k in out:
                raise TerrainBlockError(
                    f"{side_label} 的 {rel_path} JSON 对象存在重复键 {k!r}",
                    field_name=k,
                )
            out[k] = v
        return out

    def _reject_non_finite(token: str) -> Any:
        raise TerrainBlockError(
            f"{side_label} 的 {rel_path} 包含非有限 JSON 数值常量 {token!r}",
            field_name="number",
        )

    def _parse_exact_float(token: str) -> Decimal:
        try:
            d = Decimal(token)
        except (InvalidOperation, ValueError) as exc:
            raise TerrainBlockError(
                f"{side_label} 的 {rel_path} 包含无法精确表示的 JSON 浮点数值 {token!r}：{exc}",
                field_name="number",
            ) from exc
        if not d.is_finite():
            raise TerrainBlockError(
                f"{side_label} 的 {rel_path} 包含非有限 JSON 浮点数值 {token!r}",
                field_name="number",
            )
        # Reject IEEE-754 double overflow (e.g. 1e400 -> inf in standard JSON readers)
        try:
            fv = float(token)
        except OverflowError as exc:
            raise TerrainBlockError(
                f"{side_label} 的 {rel_path} 包含超出有限浮点范围的 JSON 数值 {token!r}",
                field_name="number",
            ) from exc
        if not math.isfinite(fv):
            raise TerrainBlockError(
                f"{side_label} 的 {rel_path} 包含超出有限浮点范围（溢出为非有限数）的 JSON 数值 {token!r}",
                field_name="number",
            )
        # Guard against extreme Decimal underflow losing non-zero mantissa digits
        mantissa = token.split("e", 1)[0].split("E", 1)[0]
        if d == 0 and any(ch in "123456789" for ch in mantissa):
            raise TerrainBlockError(
                f"{side_label} 的 {rel_path} 包含下溢无法精确表示的 JSON 数值 {token!r}",
                field_name="number",
            )
        return d

    try:
        parsed = json.loads(
            text,
            object_pairs_hook=_reject_dup_keys,
            parse_constant=_reject_non_finite,
            parse_float=_parse_exact_float,
        )
    except TerrainBlockError:
        raise
    except json.JSONDecodeError as exc:
        raise TerrainBlockError(
            f"{side_label} 的 {rel_path} JSON 语法错误（第 {exc.lineno} 行第 {exc.colno} 列）：{exc.msg}",
            field_name="json",
        ) from exc
    except ValueError as exc:
        raise TerrainBlockError(
            f"{side_label} 的 {rel_path} 包含无法安全解析的 JSON 数值：{exc}",
            field_name="number",
        ) from exc

    _validate_no_surrogates(parsed, rel_path=rel_path, side_label=side_label)
    return parsed


def _validate_no_surrogates(
    val: Any,
    *,
    rel_path: str,
    side_label: str,
    json_path: str = "root",
) -> None:
    """Recursively reject lone UTF-16 surrogate code points across all JSON strings and keys."""
    if isinstance(val, str):
        try:
            val.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise TerrainBlockError(
                f"{side_label} 的 {rel_path} 在 {json_path} 处包含非法 Unicode 孤立代理字符（无法编码为 UTF-8）：{exc}",
                field_name=json_path,
            ) from exc
        return
    if isinstance(val, list):
        for idx, item in enumerate(val):
            _validate_no_surrogates(item, rel_path=rel_path, side_label=side_label, json_path=f"{json_path}[{idx}]")
        return
    if isinstance(val, dict):
        for k, v in val.items():
            try:
                k.encode("utf-8")
            except UnicodeEncodeError as exc:
                raise TerrainBlockError(
                    f"{side_label} 的 {rel_path} 在 {json_path} 处包含非法 Unicode 孤立代理对象键：{exc}",
                    field_name=json_path,
                ) from exc
            _validate_no_surrogates(v, rel_path=rel_path, side_label=side_label, json_path=f"{json_path}.{k}")


def parse_terrain_strict(
    raw_bytes: bytes,
    *,
    rel_path: str,
    side_label: str,
) -> ParsedTerrain:
    """Strictly parse and validate a `GameData/Terrains/*.txt` UTF-8 JSON file."""
    obj = _parse_json_strict(raw_bytes, rel_path=rel_path, side_label=side_label)
    if not isinstance(obj, dict):
        raise TerrainBlockError(
            f"{side_label} 的 {rel_path} 根节点必须是 JSON 对象（实际为 {type(obj).__name__}）",
            field_name="root",
        )

    # Required root dimensions
    for dim_key in ("width", "height"):
        if dim_key not in obj:
            raise TerrainBlockError(
                f"{side_label} 的 {rel_path} 缺少必需字段 {dim_key}",
                scope="base",
                field_name=dim_key,
            )
        val = obj[dim_key]
        if not _is_strict_int(val) or val <= 0:
            raise TerrainBlockError(
                f"{side_label} 的 {rel_path} 字段 {dim_key} 必须为正整数（实际为 {val!r}）",
                scope="base",
                field_name=dim_key,
            )
    width = int(obj["width"])
    height = int(obj["height"])

    # Required base layers
    layer_tuples: dict[str, tuple[str, ...]] = {}
    for layer in _LAYERS:
        if layer not in obj:
            raise TerrainBlockError(
                f"{side_label} 的 {rel_path} 缺少必需基础层数组 {layer}",
                scope="base",
                field_name=layer,
            )
        arr = obj[layer]
        if not isinstance(arr, list):
            raise TerrainBlockError(
                f"{side_label} 的 {rel_path} 基础层 {layer} 必须为字符串数组（实际为 {type(arr).__name__}）",
                scope="base",
                field_name=layer,
            )
        for idx, item in enumerate(arr):
            if not isinstance(item, str):
                raise TerrainBlockError(
                    f"{side_label} 的 {rel_path} 基础层 {layer} 下标 #{idx} 元素必须为字符串（实际为 {item!r}）",
                    scope="base",
                    field_name=layer,
                    location=f"#{idx}",
                )
        layer_tuples[layer] = tuple(arr)

    len_u = len(layer_tuples["unders"])
    len_p = len(layer_tuples["uppers"])
    if len_u != len_p:
        raise TerrainBlockError(
            f"{side_label} 的 {rel_path} 基础层数组长度不一致（unders={len_u}，uppers={len_p}）",
            scope="base",
            field_name="unders/uppers",
        )
    arr_len = len_u

    # Determine layout & stride strictly matching existing reader semantics
    if arr_len == 1024:
        layout = "fixed32"
        stride = 32
        if width > 32 or height > 32:
            raise TerrainBlockError(
                f"{side_label} 的 {rel_path} 使用 1024 槽（32 步长）存储布局，但主图尺寸 {width}x{height} 无法容纳在 32x32 网格内",
                scope="base",
                field_name="width/height",
            )
    elif arr_len == width * height and arr_len > 0:
        layout = "compact"
        stride = width
    else:
        raise TerrainBlockError(
            f"{side_label} 的 {rel_path} 基础层数组长度 {arr_len} 非法（尺寸 {width}x{height} 仅支持 1024 或 {width * height}）",
            scope="base",
            field_name="unders/uppers",
        )

    # Optional submaps
    has_submaps_key = "submaps" in obj
    submaps: dict[str, ParsedSubmap] = {}
    submap_order: list[str] = []
    if has_submaps_key:
        raw_submaps = obj["submaps"]
        if not isinstance(raw_submaps, list):
            raise TerrainBlockError(
                f"{side_label} 的 {rel_path} 字段 submaps 必须为数组（实际为 {type(raw_submaps).__name__}）",
                scope="submaps",
                field_name="submaps",
            )
        for sm_idx, sm in enumerate(raw_submaps):
            if not isinstance(sm, dict):
                raise TerrainBlockError(
                    f"{side_label} 的 {rel_path} submaps[#{sm_idx}] 必须为对象（实际为 {type(sm).__name__}）",
                    scope="submaps",
                    field_name="submaps",
                    location=f"#{sm_idx}",
                )
            if "name" not in sm:
                raise TerrainBlockError(
                    f"{side_label} 的 {rel_path} submaps[#{sm_idx}] 缺少必需字段 name",
                    scope="submaps",
                    field_name="name",
                    location=f"#{sm_idx}",
                )
            sm_name = sm["name"]
            if not isinstance(sm_name, str) or not sm_name.strip():
                raise TerrainBlockError(
                    f"{side_label} 的 {rel_path} submaps[#{sm_idx}] 字段 name 必须为非空字符串（实际为 {sm_name!r}）",
                    scope="submaps",
                    field_name="name",
                    location=f"#{sm_idx}",
                )
            if sm_name in submaps:
                raise TerrainBlockError(
                    f"{side_label} 的 {rel_path} 存在重复子地图名 {sm_name!r}（submaps[#{sm_idx}]）",
                    scope=f"sub:{sm_name}",
                    field_name="name",
                    location=f"#{sm_idx}",
                )

            # Submap bounds
            for bkey in ("offsetX", "offsetZ", "sizeX", "sizeZ"):
                if bkey not in sm:
                    raise TerrainBlockError(
                        f"{side_label} 的 {rel_path} 子地图 {sm_name} (submaps[#{sm_idx}]) 缺少必需字段 {bkey}",
                        scope=f"sub:{sm_name}",
                        field_name=bkey,
                    )
                bval = sm[bkey]
                if not _is_strict_int(bval):
                    raise TerrainBlockError(
                        f"{side_label} 的 {rel_path} 子地图 {sm_name} 字段 {bkey} 必须为整数（实际为 {bval!r}）",
                        scope=f"sub:{sm_name}",
                        field_name=bkey,
                    )
            ox = int(sm["offsetX"])
            oz = int(sm["offsetZ"])
            sx = int(sm["sizeX"])
            sz = int(sm["sizeZ"])
            if ox < 0 or oz < 0:
                raise TerrainBlockError(
                    f"{side_label} 的 {rel_path} 子地图 {sm_name} 偏移不能为负数（offsetX={ox}, offsetZ={oz}）",
                    scope=f"sub:{sm_name}",
                    field_name="offsetX/offsetZ",
                )
            if sx <= 0 or sz <= 0:
                raise TerrainBlockError(
                    f"{side_label} 的 {rel_path} 子地图 {sm_name} 尺寸必须为正整数（sizeX={sx}, sizeZ={sz}）",
                    scope=f"sub:{sm_name}",
                    field_name="sizeX/sizeZ",
                )
            if ox + sx > width or oz + sz > height:
                raise TerrainBlockError(
                    f"{side_label} 的 {rel_path} 子地图 {sm_name} 边界 ({ox},{oz})+{sx}x{sz} 超出主图尺寸 {width}x{height}",
                    scope=f"sub:{sm_name}",
                    field_name="bounds",
                )

            sm_layers: dict[str, dict[tuple[int, int], dict[str, Any]]] = {}
            sm_orders: dict[str, tuple[tuple[int, int], ...]] = {}
            for layer in _LAYERS:
                if layer not in sm:
                    raise TerrainBlockError(
                        f"{side_label} 的 {rel_path} 子地图 {sm_name} 缺少必需层数组 {layer}",
                        scope=f"sub:{sm_name}",
                        field_name=layer,
                    )
                raw_recs = sm[layer]
                if not isinstance(raw_recs, list):
                    raise TerrainBlockError(
                        f"{side_label} 的 {rel_path} 子地图 {sm_name} 层 {layer} 必须为数组（实际为 {type(raw_recs).__name__}）",
                        scope=f"sub:{sm_name}",
                        field_name=layer,
                    )
                coord_map: dict[tuple[int, int], dict[str, Any]] = {}
                coord_order: list[tuple[int, int]] = []
                for r_idx, rec in enumerate(raw_recs):
                    if not isinstance(rec, dict):
                        raise TerrainBlockError(
                            f"{side_label} 的 {rel_path} 子地图 {sm_name} 层 {layer}[#{r_idx}] 必须为对象（实际为 {type(rec).__name__}）",
                            scope=f"sub:{sm_name}",
                            field_name=layer,
                            location=f"#{r_idx}",
                        )
                    if "tid" not in rec or not isinstance(rec["tid"], str):
                        raise TerrainBlockError(
                            f"{side_label} 的 {rel_path} 子地图 {sm_name} 层 {layer}[#{r_idx}] 字段 tid 缺失或不是字符串（实际为 {rec.get('tid')!r}）",
                            scope=f"sub:{sm_name}",
                            field_name=f"{layer}.tid",
                            location=f"#{r_idx}",
                        )
                    for ck in ("x", "z"):
                        if ck not in rec or not _is_strict_int(rec[ck]):
                            raise TerrainBlockError(
                                f"{side_label} 的 {rel_path} 子地图 {sm_name} 层 {layer}[#{r_idx}] 字段 {ck} 缺失或不是整数（实际为 {rec.get(ck)!r}）",
                                scope=f"sub:{sm_name}",
                                field_name=f"{layer}.{ck}",
                                location=f"#{r_idx}",
                            )
                    rx = int(rec["x"])
                    rz = int(rec["z"])
                    if not (0 <= rx < width and 0 <= rz < height):
                        raise TerrainBlockError(
                            f"{side_label} 的 {rel_path} 子地图 {sm_name} 层 {layer}[#{r_idx}] 坐标 ({rx},{rz}) 超出主图范围 {width}x{height}",
                            scope=f"sub:{sm_name}",
                            field_name=layer,
                            location=f"({rx},{rz}) #{r_idx}",
                        )
                    coord = (rx, rz)
                    if coord in coord_map:
                        raise TerrainBlockError(
                            f"{side_label} 的 {rel_path} 子地图 {sm_name} 层 {layer} 存在重复坐标 ({rx},{rz})（下标 #{r_idx}）",
                            scope=f"sub:{sm_name}",
                            field_name=layer,
                            location=f"({rx},{rz}) #{r_idx}",
                        )
                    coord_map[coord] = copy.deepcopy(rec)
                    coord_order.append(coord)
                sm_layers[layer] = coord_map
                sm_orders[layer] = tuple(coord_order)

            sm_unknown = {k: copy.deepcopy(v) for k, v in sm.items() if k not in _KNOWN_SUBMAP_KEYS}
            submaps[sm_name] = ParsedSubmap(
                name=sm_name,
                offset_x=ox,
                offset_z=oz,
                size_x=sx,
                size_z=sz,
                unders=sm_layers["unders"],
                uppers=sm_layers["uppers"],
                unders_order=sm_orders["unders"],
                uppers_order=sm_orders["uppers"],
                unknown=sm_unknown,
                raw_obj=sm,
            )
            submap_order.append(sm_name)

    root_unknown = {k: copy.deepcopy(v) for k, v in obj.items() if k not in _KNOWN_ROOT_KEYS}
    return ParsedTerrain(
        raw_bytes=raw_bytes,
        raw_obj=obj,
        width=width,
        height=height,
        layout=layout,
        stride=stride,
        arr_len=arr_len,
        unders=layer_tuples["unders"],
        uppers=layer_tuples["uppers"],
        has_submaps_key=has_submaps_key,
        submaps=submaps,
        submap_order=tuple(submap_order),
        root_unknown=root_unknown,
    )


# ---------------------------------------------------------------------------
# Semantic Comparison Helpers
# ---------------------------------------------------------------------------

def _submap_to_expected(sm: ParsedSubmap) -> ExpectedSubmap:
    return ExpectedSubmap(
        name=sm.name,
        offset_x=sm.offset_x,
        offset_z=sm.offset_z,
        size_x=sm.size_x,
        size_z=sm.size_z,
        unders=copy.deepcopy(sm.unders),
        uppers=copy.deepcopy(sm.uppers),
        unknown=copy.deepcopy(sm.unknown),
    )


def _parsed_to_expected(doc: ParsedTerrain) -> ExpectedTerrain:
    return ExpectedTerrain(
        width=doc.width,
        height=doc.height,
        layout=doc.layout,
        stride=doc.stride,
        arr_len=doc.arr_len,
        unders=doc.unders,
        uppers=doc.uppers,
        submaps={nm: _submap_to_expected(sm) for nm, sm in doc.submaps.items()},
        root_unknown=copy.deepcopy(doc.root_unknown),
    )


def _submaps_semantically_equal(
    sm1: ParsedSubmap | ExpectedSubmap,
    sm2: ParsedSubmap | ExpectedSubmap,
) -> bool:
    if sm1.name != sm2.name or sm1.bounds != sm2.bounds:
        return False
    if not json_strict_equal(sm1.unknown, sm2.unknown):
        return False
    for layer in _LAYERS:
        m1 = sm1.layer_map(layer)
        m2 = sm2.layer_map(layer)
        if m1.keys() != m2.keys():
            return False
        for coord, rec1 in m1.items():
            if not json_strict_equal(rec1, m2[coord]):
                return False
    return True


def _docs_semantically_equal(
    d1: ParsedTerrain | ExpectedTerrain,
    d2: ParsedTerrain | ExpectedTerrain,
) -> bool:
    if (
        d1.width != d2.width
        or d1.height != d2.height
        or d1.layout != d2.layout
        or d1.stride != d2.stride
        or d1.arr_len != d2.arr_len
    ):
        return False
    if d1.unders != d2.unders or d1.uppers != d2.uppers:
        return False
    if not json_strict_equal(d1.root_unknown, d2.root_unknown):
        return False
    if d1.submaps.keys() != d2.submaps.keys():
        return False
    for nm, sm1 in d1.submaps.items():
        if not _submaps_semantically_equal(sm1, d2.submaps[nm]):
            return False
    return True


def _is_visible_index(idx: int, width: int, height: int, stride: int) -> bool:
    x = idx % stride
    z = idx // stride
    return 0 <= x < width and 0 <= z < height


# ---------------------------------------------------------------------------
# Shared Three-Way Planning Core (used by both Analyze & Build)
# ---------------------------------------------------------------------------

@dataclass
class _TerrainPlanCore:
    van_doc: ParsedTerrain | None
    a_doc: ParsedTerrain | None
    b_doc: ParsedTerrain | None
    records: list[TerrainEntryRecord] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    # Resolved auto state & conflicts for building
    base_auto: dict[tuple[str, int], str] = field(default_factory=dict)
    base_conflicts: dict[tuple[str, int], tuple[str, str, str, str]] = field(default_factory=dict)
    # (layer, idx) -> (cid, base_tid, a_tid, b_tid)
    root_unknown_auto: dict[str, Any] = field(default_factory=dict)  # only surviving keys
    submap_meta: dict[str, tuple[int, int, int, int, dict[str, Any], bool]] = field(default_factory=dict)
    # sm_name -> (ox, oz, sx, sz, unknown_dict, is_new_submap)
    sub_auto: dict[tuple[str, str, tuple[int, int]], dict[str, Any] | _AbsentType] = field(default_factory=dict)
    sub_conflicts: dict[
        tuple[str, str, tuple[int, int]],
        tuple[str, dict[str, Any] | _AbsentType, dict[str, Any] | _AbsentType, dict[str, Any] | _AbsentType],
    ] = field(default_factory=dict)
    # No-vanilla whole-file decision
    no_vanilla_source: str | None = None  # "A" | "B" | "SAME"
    # Preview introduced TIDs: [(location_label, tid)]
    introduced_preview_tids: list[tuple[str, str]] = field(default_factory=list)


def _make_blocker_record(
    reason: str,
    *,
    scope_group_key: str = "file",
    scope_display: str = "",
    row_id: str = "meta",
    row_key: str = "",
    row_display: str = "",
    field_name: str = "meta",
    field_display: str = "地形结构",
    base_display: str = "—",
    a_display: str = "—",
    b_display: str = "—",
    sort_key: tuple[Any, ...] = (0, "", 0, 0, 0, 0, 0),
) -> TerrainEntryRecord:
    return TerrainEntryRecord(
        kind="blocker",
        scope_group_key=scope_group_key,
        scope_display=scope_display,
        row_id=row_id,
        row_key=row_key,
        row_display=row_display,
        field=field_name,
        field_display=field_display,
        base_display=base_display,
        a_display=a_display,
        b_display=b_display,
        auto_result_display=None,
        status="blocker",
        reason=reason,
        conflict_id=None,
        base_absent=False,
        sort_key=sort_key,
    )


def _plan_terrain_core(
    rel_path: str,
    van_bytes: bytes | None,
    a_bytes: bytes | None,
    b_bytes: bytes | None,
    *,
    tid_zh_lookup: Callable[[str], str | None] | None = None,
) -> _TerrainPlanCore:
    fname = Path(rel_path).name
    van_doc: ParsedTerrain | None = None
    a_doc: ParsedTerrain | None = None
    b_doc: ParsedTerrain | None = None
    parse_blockers: list[TerrainEntryRecord] = []

    if van_bytes is not None:
        try:
            van_doc = parse_terrain_strict(van_bytes, rel_path=rel_path, side_label="原版")
        except TerrainBlockError as exc:
            parse_blockers.append(
                _make_blocker_record(
                    exc.reason,
                    row_key=fname,
                    row_display=fname,
                    field_name=exc.field_name or "meta",
                    base_display="解析失败",
                    sort_key=(0, "", 0, 0, 0, 0, 0),
                )
            )
    if a_bytes is not None:
        try:
            a_doc = parse_terrain_strict(a_bytes, rel_path=rel_path, side_label="Mod A")
        except TerrainBlockError as exc:
            parse_blockers.append(
                _make_blocker_record(
                    exc.reason,
                    row_key=fname,
                    row_display=fname,
                    field_name=exc.field_name or "meta",
                    a_display="解析失败",
                    sort_key=(0, "", 0, 0, 0, 0, 1),
                )
            )
    if b_bytes is not None:
        try:
            b_doc = parse_terrain_strict(b_bytes, rel_path=rel_path, side_label="Mod B")
        except TerrainBlockError as exc:
            parse_blockers.append(
                _make_blocker_record(
                    exc.reason,
                    row_key=fname,
                    row_display=fname,
                    field_name=exc.field_name or "meta",
                    b_display="解析失败",
                    sort_key=(0, "", 0, 0, 0, 0, 2),
                )
            )

    core = _TerrainPlanCore(van_doc=van_doc, a_doc=a_doc, b_doc=b_doc)
    if parse_blockers:
        core.records.extend(parse_blockers)
        return core

    # Case 1: No vanilla baseline file
    if van_doc is None:
        if a_doc is not None and b_doc is None:
            core.no_vanilla_source = CHOICE_A
            core.notes.append("原版无此地形文件，保留 Mod A 新增的完整地形文件")
            core.records.append(
                TerrainEntryRecord(
                    kind="auto",
                    scope_group_key="file",
                    scope_display="基础图",
                    row_id=f"file:{fname}",
                    row_key=fname,
                    row_display=fname,
                    field="file",
                    field_display="新增地形文件",
                    base_display="（无原版）",
                    a_display=f"{a_doc.width}x{a_doc.height}（{len(a_doc.submaps)} 个子地图）",
                    b_display="（无）",
                    auto_result_display=f"保留 Mod A 新增（{a_doc.width}x{a_doc.height}）",
                    status="auto_a",
                    reason="原版不存在该地形文件，仅 Mod A 新增且结构校验通过。",
                    base_absent=True,
                    sort_key=(0, "", 0, 0, 0, 0, 0),
                )
            )
            core.introduced_preview_tids.extend(collect_terrain_tid_references(_parsed_to_expected(a_doc), include_all_out_of_view=True))
            return core

        if b_doc is not None and a_doc is None:
            core.no_vanilla_source = CHOICE_B
            core.notes.append("原版无此地形文件，保留 Mod B 新增的完整地形文件")
            core.records.append(
                TerrainEntryRecord(
                    kind="auto",
                    scope_group_key="file",
                    scope_display="基础图",
                    row_id=f"file:{fname}",
                    row_key=fname,
                    row_display=fname,
                    field="file",
                    field_display="新增地形文件",
                    base_display="（无原版）",
                    a_display="（无）",
                    b_display=f"{b_doc.width}x{b_doc.height}（{len(b_doc.submaps)} 个子地图）",
                    auto_result_display=f"保留 Mod B 新增（{b_doc.width}x{b_doc.height}）",
                    status="auto_b",
                    reason="原版不存在该地形文件，仅 Mod B 新增且结构校验通过。",
                    base_absent=True,
                    sort_key=(0, "", 0, 0, 0, 0, 0),
                )
            )
            core.introduced_preview_tids.extend(collect_terrain_tid_references(_parsed_to_expected(b_doc), include_all_out_of_view=True))
            return core

        assert a_doc is not None and b_doc is not None
        if _docs_semantically_equal(a_doc, b_doc):
            core.no_vanilla_source = "SAME"
            core.notes.append("原版无此地形文件，Mod A 与 Mod B 新增地形语义完全一致，保留一份")
            core.records.append(
                TerrainEntryRecord(
                    kind="auto",
                    scope_group_key="file",
                    scope_display="基础图",
                    row_id=f"file:{fname}",
                    row_key=fname,
                    row_display=fname,
                    field="file",
                    field_display="新增地形文件",
                    base_display="（无原版）",
                    a_display=f"{a_doc.width}x{a_doc.height}（{len(a_doc.submaps)} 个子地图）",
                    b_display=f"{b_doc.width}x{b_doc.height}（{len(b_doc.submaps)} 个子地图）",
                    auto_result_display=f"两侧语义一致，保留一份（{a_doc.width}x{a_doc.height}）",
                    status="auto_same",
                    reason="原版不存在该地形文件，Mod A 与 Mod B 语义等价且结构校验通过。",
                    base_absent=True,
                    sort_key=(0, "", 0, 0, 0, 0, 0),
                )
            )
            core.introduced_preview_tids.extend(collect_terrain_tid_references(_parsed_to_expected(a_doc), include_all_out_of_view=True))
            return core

        core.records.append(
            _make_blocker_record(
                f"{rel_path} 原版基线缺少可比的基础图，且 Mod A 与 Mod B 均新增了该地形但内容不同，无法按坐标安全合并，已阻断",
                scope_group_key="file",
                scope_display="基础图",
                row_id=f"file:{fname}",
                row_key=fname,
                row_display=fname,
                field_name="file",
                field_display="新增地形文件",
                base_display="（无原版）",
                a_display=f"{a_doc.width}x{a_doc.height}（{len(a_doc.submaps)} 个子地图）",
                b_display=f"{b_doc.width}x{b_doc.height}（{len(b_doc.submaps)} 个子地图）",
                sort_key=(0, "", 0, 0, 0, 0, 0),
            )
        )
        return core

    # Case 2: Vanilla exists -> missing side inherits vanilla
    eff_a = a_doc if a_doc is not None else van_doc
    eff_b = b_doc if b_doc is not None else van_doc

    # Structural compatibility checks (dimensions, layout, existing submaps & bounds)
    struct_blockers: list[TerrainEntryRecord] = []

    def _layout_desc(d: ParsedTerrain) -> str:
        return f"{d.width}x{d.height} ({d.layout}, len={d.arr_len}, stride={d.stride})"

    a_dim_diff = (
        eff_a.width != van_doc.width
        or eff_a.height != van_doc.height
        or eff_a.layout != van_doc.layout
        or eff_a.arr_len != van_doc.arr_len
        or eff_a.stride != van_doc.stride
    )
    b_dim_diff = (
        eff_b.width != van_doc.width
        or eff_b.height != van_doc.height
        or eff_b.layout != van_doc.layout
        or eff_b.arr_len != van_doc.arr_len
        or eff_b.stride != van_doc.stride
    )
    if a_dim_diff or b_dim_diff:
        changed_sides = []
        if a_dim_diff:
            changed_sides.append(f"Mod A={_layout_desc(eff_a)}")
        if b_dim_diff:
            changed_sides.append(f"Mod B={_layout_desc(eff_b)}")
        struct_blockers.append(
            _make_blocker_record(
                f"{rel_path} 主图尺寸或存储布局发生变化（原版={_layout_desc(van_doc)}；{'；'.join(changed_sides)}），已阻断",
                scope_group_key="base",
                scope_display="基础图",
                row_id="meta:layout",
                row_key="主图尺寸与布局",
                row_display="主图尺寸与布局",
                field_name="meta",
                field_display="主图尺寸与布局",
                base_display=_layout_desc(van_doc),
                a_display=_layout_desc(eff_a),
                b_display=_layout_desc(eff_b),
                sort_key=(0, "", 1, 0, 0, 0, 0),
            )
        )

    a_new_sm_names = sorted(set(eff_a.submaps) - set(van_doc.submaps))
    b_new_sm_names = sorted(set(eff_b.submaps) - set(van_doc.submaps))

    for sm_name in sorted(van_doc.submaps):
        van_sm = van_doc.submaps[sm_name]
        a_sm = eff_a.submaps.get(sm_name)
        b_sm = eff_b.submaps.get(sm_name)
        if a_sm is None or b_sm is None:
            missing_parts = []
            if a_sm is None:
                hint = f"（疑似改名为 {', '.join(a_new_sm_names[:3])}）" if a_new_sm_names else ""
                missing_parts.append(f"Mod A 缺失{hint}")
            if b_sm is None:
                hint = f"（疑似改名为 {', '.join(b_new_sm_names[:3])}）" if b_new_sm_names else ""
                missing_parts.append(f"Mod B 缺失{hint}")
            struct_blockers.append(
                _make_blocker_record(
                    f"{rel_path} 原版已有子地图 {sm_name} 消失（{'；'.join(missing_parts)}），不支持删除或改名已有子地图，已阻断",
                    scope_group_key=f"sub:{sm_name}",
                    scope_display=f"子地图 {sm_name}",
                    row_id=f"meta:submap:{sm_name}",
                    row_key=sm_name,
                    row_display=sm_name,
                    field_name="submap",
                    field_display="子地图结构",
                    base_display=f"bounds={van_sm.bounds}",
                    a_display="（缺失）" if a_sm is None else f"bounds={a_sm.bounds}",
                    b_display="（缺失）" if b_sm is None else f"bounds={b_sm.bounds}",
                    sort_key=(0, sm_name, 2, 0, 0, 0, 0),
                )
            )
            continue

        if a_sm.bounds != van_sm.bounds or b_sm.bounds != van_sm.bounds:
            struct_blockers.append(
                _make_blocker_record(
                    f"{rel_path} 已有子地图 {sm_name} 边界发生变化（原版={van_sm.bounds}；Mod A={a_sm.bounds}；Mod B={b_sm.bounds}），已阻断",
                    scope_group_key=f"sub:{sm_name}",
                    scope_display=f"子地图 {sm_name}",
                    row_id=f"meta:submap_bounds:{sm_name}",
                    row_key=sm_name,
                    row_display=sm_name,
                    field_name="bounds",
                    field_display="子地图边界",
                    base_display=str(van_sm.bounds),
                    a_display=str(a_sm.bounds),
                    b_display=str(b_sm.bounds),
                    sort_key=(0, sm_name, 3, 0, 0, 0, 0),
                )
            )

    if struct_blockers:
        core.records.extend(struct_blockers)
        return core

    width = van_doc.width
    height = van_doc.height
    stride = van_doc.stride
    arr_len = van_doc.arr_len

    # 1. Root unknown fields (3-way per field, block on conflict)
    all_root_unknown_keys = sorted(
        set(van_doc.root_unknown) | set(eff_a.root_unknown) | set(eff_b.root_unknown)
    )
    for k in all_root_unknown_keys:
        bv = van_doc.root_unknown.get(k, _ABSENT)
        av = eff_a.root_unknown.get(k, _ABSENT)
        ov = eff_b.root_unknown.get(k, _ABSENT)
        in_base = not isinstance(bv, _AbsentType)
        b_disp = format_unknown_field_display(bv, existed_in_base=False)
        a_disp = format_unknown_field_display(av, existed_in_base=in_base)
        o_disp = format_unknown_field_display(ov, existed_in_base=in_base)

        if json_strict_equal(av, bv) and json_strict_equal(ov, bv):
            if in_base:
                core.root_unknown_auto[k] = copy.deepcopy(bv)
            continue
        if json_strict_equal(av, ov):
            chosen, st = av, "auto_same"
            res_disp = format_unknown_field_display(chosen, existed_in_base=in_base)
        elif json_strict_equal(av, bv):
            chosen, st = ov, "auto_b"
            res_disp = format_unknown_field_display(chosen, existed_in_base=in_base)
        elif json_strict_equal(ov, bv):
            chosen, st = av, "auto_a"
            res_disp = format_unknown_field_display(chosen, existed_in_base=in_base)
        else:
            core.records.append(
                _make_blocker_record(
                    f"{rel_path} 根对象未知字段 {k!r} 在 Mod A 与 Mod B 存在不同改动，无法自动确定唯一来源，已阻断",
                    scope_group_key="base",
                    scope_display="基础图",
                    row_id=f"unknown:{k}",
                    row_key=f"未知字段 {k}",
                    row_display=f"未知字段 {k}",
                    field_name=f"unknown:{k}",
                    field_display=f"未知字段 ({k})",
                    base_display=b_disp,
                    a_display=a_disp,
                    b_display=o_disp,
                    sort_key=(1, "", 0, 0, 0, 0, k),
                )
            )
            continue

        if not isinstance(chosen, _AbsentType):
            core.root_unknown_auto[k] = copy.deepcopy(chosen)
        core.records.append(
            TerrainEntryRecord(
                kind="auto",
                scope_group_key="base",
                scope_display="基础图",
                row_id=f"unknown:{k}",
                row_key=f"未知字段 {k}",
                row_display=f"未知字段 {k}",
                field=f"unknown:{k}",
                field_display=f"未知字段 ({k})",
                base_display=b_disp,
                a_display=a_disp,
                b_display=o_disp,
                auto_result_display=res_disp,
                status=st,
                reason=f"根对象未知字段 {k!r} 按完整 JSON 值自动三路保留。",
                base_absent=not in_base,
                sort_key=(1, "", 0, 0, 0, 0, k),
            )
        )

    # 2. Base map arrays (unders & uppers): visible cells + out-of-view slots
    # Track base changes on visible coords for overlay cross-notes with submaps
    base_vis_status: dict[tuple[str, int, int], tuple[str, str]] = {}
    # (layer, x, z) -> (kind: "auto"|"conflict", summary_display)
    base_vis_rec_map: dict[tuple[str, int, int], TerrainEntryRecord] = {}

    for layer_idx, layer in enumerate(_LAYERS):
        van_arr = van_doc.layer_array(layer)
        a_arr = eff_a.layer_array(layer)
        b_arr = eff_b.layer_array(layer)
        layer_disp = _LAYER_LABELS[layer]

        for idx in range(arr_len):
            bv = van_arr[idx]
            av = a_arr[idx]
            ov = b_arr[idx]
            is_vis = _is_visible_index(idx, width, height, stride)
            x = idx % stride
            z = idx // stride

            if av == bv and ov == bv:
                core.base_auto[(layer, idx)] = bv
                continue

            b_disp = format_terrain_tid(bv, tid_zh_lookup)
            a_disp = format_terrain_tid(av, tid_zh_lookup)
            o_disp = format_terrain_tid(ov, tid_zh_lookup)

            if is_vis:
                row_id = f"cell:{x},{z}"
                row_disp = f"({x},{z})"
                sort_k: tuple[Any, ...] = (2, "", 0, layer_idx, z, x, idx)
                loc_str = f"基础图 ({x},{z}) {layer_disp}"
            else:
                row_id = f"slot:{idx}"
                row_disp = f"显示区外槽位 #{idx}"
                sort_k = (2, "", 1, layer_idx, 0, 0, idx)
                loc_str = f"基础图 显示区外槽位 #{idx} {layer_disp}"

            if av == ov:
                chosen, st = av, "auto_same"
                core.base_auto[(layer, idx)] = chosen
                res_disp = format_terrain_tid(chosen, tid_zh_lookup)
                rec = TerrainEntryRecord(
                    kind="auto",
                    scope_group_key="base",
                    scope_display="基础图",
                    row_id=row_id,
                    row_key=row_disp,
                    row_display=row_disp,
                    field=layer,
                    field_display=layer_disp,
                    base_display=b_disp,
                    a_display=a_disp,
                    b_display=o_disp,
                    auto_result_display=res_disp,
                    status=st,
                    reason="" if is_vis else f"显示区外存储槽位 #{idx}（原始下标 {idx}），两侧修改一致。",
                    sort_key=sort_k,
                )
                core.records.append(rec)
                if chosen and chosen != bv:
                    core.introduced_preview_tids.append((loc_str, chosen))
                if is_vis:
                    base_vis_status[(layer, x, z)] = ("auto", res_disp)
                    base_vis_rec_map[(layer, x, z)] = rec
            elif av == bv:
                chosen, st = ov, "auto_b"
                core.base_auto[(layer, idx)] = chosen
                res_disp = format_terrain_tid(chosen, tid_zh_lookup)
                rec = TerrainEntryRecord(
                    kind="auto",
                    scope_group_key="base",
                    scope_display="基础图",
                    row_id=row_id,
                    row_key=row_disp,
                    row_display=row_disp,
                    field=layer,
                    field_display=layer_disp,
                    base_display=b_disp,
                    a_display=a_disp,
                    b_display=o_disp,
                    auto_result_display=res_disp,
                    status=st,
                    reason="" if is_vis else f"显示区外存储槽位 #{idx}（原始下标 {idx}），仅 Mod B 修改。",
                    sort_key=sort_k,
                )
                core.records.append(rec)
                if chosen and chosen != bv:
                    core.introduced_preview_tids.append((loc_str, chosen))
                if is_vis:
                    base_vis_status[(layer, x, z)] = ("auto", res_disp)
                    base_vis_rec_map[(layer, x, z)] = rec
            elif ov == bv:
                chosen, st = av, "auto_a"
                core.base_auto[(layer, idx)] = chosen
                res_disp = format_terrain_tid(chosen, tid_zh_lookup)
                rec = TerrainEntryRecord(
                    kind="auto",
                    scope_group_key="base",
                    scope_display="基础图",
                    row_id=row_id,
                    row_key=row_disp,
                    row_display=row_disp,
                    field=layer,
                    field_display=layer_disp,
                    base_display=b_disp,
                    a_display=a_disp,
                    b_display=o_disp,
                    auto_result_display=res_disp,
                    status=st,
                    reason="" if is_vis else f"显示区外存储槽位 #{idx}（原始下标 {idx}），仅 Mod A 修改。",
                    sort_key=sort_k,
                )
                core.records.append(rec)
                if chosen and chosen != bv:
                    core.introduced_preview_tids.append((loc_str, chosen))
                if is_vis:
                    base_vis_status[(layer, x, z)] = ("auto", res_disp)
                    base_vis_rec_map[(layer, x, z)] = rec
            else:
                cid = make_terrain_conflict_id(rel_path, "base", row_id, layer)
                core.base_conflicts[(layer, idx)] = (cid, bv, av, ov)
                reason = (
                    f"基础图 {row_disp} {layer_disp} 在 Mod A 与 Mod B 中被修改为不同地形。"
                    if is_vis
                    else f"基础图显示区外槽位 #{idx}（原始下标 {idx}）{layer_disp} 在 Mod A 与 Mod B 中被修改为不同值。"
                )
                rec = TerrainEntryRecord(
                    kind="conflict",
                    scope_group_key="base",
                    scope_display="基础图",
                    row_id=row_id,
                    row_key=row_disp,
                    row_display=row_disp,
                    field=layer,
                    field_display=layer_disp,
                    base_display=b_disp,
                    a_display=a_disp,
                    b_display=o_disp,
                    auto_result_display=None,
                    status="conflict",
                    reason=reason,
                    conflict_id=cid,
                    base_absent=False,
                    sort_key=sort_k,
                    semantic_raw={
                        "kind": "base",
                        "scope_group_key": "base",
                        "layer": layer,
                        "row_id": row_id,
                        "row_key": row_disp,
                        "layout": van_doc.layout,
                        "width": width,
                        "height": height,
                        "stride": stride,
                        "arr_len": arr_len,
                        "base_tid": bv,
                        "a_tid": av,
                        "b_tid": ov,
                    },
                )
                core.records.append(rec)
                if av and av != bv:
                    core.introduced_preview_tids.append((loc_str + " (Mod A)", av))
                if ov and ov != bv:
                    core.introduced_preview_tids.append((loc_str + " (Mod B)", ov))
                if is_vis:
                    base_vis_status[(layer, x, z)] = ("conflict", "")
                    base_vis_rec_map[(layer, x, z)] = rec

    # Track which submaps touched which (layer, x, z) so base items can display overlay notes
    submap_touched_coords: dict[tuple[str, int, int], list[str]] = {}

    def _base_inherit_note(layer: str, x: int, z: int) -> str:
        st_info = base_vis_status.get((layer, x, z))
        if st_info is None:
            idx = z * stride + x
            van_tid = van_doc.layer_array(layer)[idx]
            return f"该格将沿用合并后的基础层（基础层未改动，当前为 {format_terrain_tid(van_tid, tid_zh_lookup)}）。"
        kind, summary = st_info
        if kind == "auto":
            return f"该格将沿用合并后的基础层（基础层同格已自动合并为 {summary}）。"
        return "该格将沿用合并后的基础层（基础层同格也存在冲突，最终结果取决于基础层冲突选择）。"

    def _merge_submap_cells(
        sm_name: str,
        van_unders: dict[tuple[int, int], dict[str, Any]],
        van_uppers: dict[tuple[int, int], dict[str, Any]],
        a_sm: ParsedSubmap | None,
        b_sm: ParsedSubmap | None,
    ) -> None:
        scope_gk = f"sub:{sm_name}"
        scope_disp = f"子地图 {sm_name}"
        for layer_idx, layer in enumerate(_LAYERS):
            base_map = van_unders if layer == "unders" else van_uppers
            a_map = a_sm.layer_map(layer) if a_sm is not None else {}
            b_map = b_sm.layer_map(layer) if b_sm is not None else {}
            layer_disp = _LAYER_LABELS[layer]
            all_coords = sorted(
                set(base_map) | set(a_map) | set(b_map),
                key=lambda c: (c[1], c[0]),
            )

            for coord in all_coords:
                x, z = coord
                br = base_map.get(coord, _ABSENT)
                ar = a_map.get(coord, _ABSENT)
                orr = b_map.get(coord, _ABSENT)
                in_base = not isinstance(br, _AbsentType)

                if json_strict_equal(ar, br) and json_strict_equal(orr, br):
                    core.sub_auto[(sm_name, layer, coord)] = copy.deepcopy(br) if isinstance(br, dict) else _ABSENT
                    continue

                submap_touched_coords.setdefault((layer, x, z), []).append(sm_name)

                b_disp = format_submap_record_display(br, existed_in_base=False, tid_zh_lookup=tid_zh_lookup)
                a_disp = format_submap_record_display(ar, existed_in_base=in_base, tid_zh_lookup=tid_zh_lookup)
                o_disp = format_submap_record_display(orr, existed_in_base=in_base, tid_zh_lookup=tid_zh_lookup)
                row_id = f"cell:{x},{z}"
                row_disp = f"({x},{z})"
                sort_k: tuple[Any, ...] = (3, sm_name, 2, layer_idx, z, x, 0)
                loc_str = f"子地图 {sm_name} ({x},{z}) {layer_disp}"

                reason_parts: list[str] = []
                base_st = base_vis_status.get((layer, x, z))

                if json_strict_equal(ar, orr):
                    chosen = ar
                    core.sub_auto[(sm_name, layer, coord)] = copy.deepcopy(chosen) if isinstance(chosen, dict) else _ABSENT
                    if isinstance(chosen, _AbsentType):
                        st = "terrain_del_same"
                        res_disp = TERRAIN_REMOVED_OVERRIDE_DISPLAY
                        reason_parts.append(f"两侧均移除子地图覆盖；{_base_inherit_note(layer, x, z)}")
                    elif not in_base:
                        st = "terrain_add_same"
                        res_disp = format_submap_record_display(chosen, existed_in_base=False, tid_zh_lookup=tid_zh_lookup)
                    else:
                        st = "auto_same"
                        res_disp = format_submap_record_display(chosen, existed_in_base=True, tid_zh_lookup=tid_zh_lookup)
                    if base_st is not None and not isinstance(chosen, _AbsentType):
                        b_info = f"自动合并为 {base_st[1]}" if base_st[0] == "auto" else "存在冲突"
                        reason_parts.append(
                            f"注意：基础图同层 ({x},{z}) 同时有改动（{b_info}）；子地图存在覆盖时优先采用子地图值，二者分层独立合并，不构成冲突。"
                        )
                    core.records.append(
                        TerrainEntryRecord(
                            kind="auto",
                            scope_group_key=scope_gk,
                            scope_display=scope_disp,
                            row_id=row_id,
                            row_key=row_disp,
                            row_display=row_disp,
                            field=layer,
                            field_display=layer_disp,
                            base_display=b_disp,
                            a_display=a_disp,
                            b_display=o_disp,
                            auto_result_display=res_disp,
                            status=st,
                            reason=" ".join(reason_parts),
                            base_absent=not in_base,
                            sort_key=sort_k,
                        )
                    )
                    if isinstance(chosen, dict):
                        ctid = str(chosen["tid"])
                        btid = str(br["tid"]) if isinstance(br, dict) else None
                        if ctid and ctid != btid:
                            core.introduced_preview_tids.append((loc_str, ctid))
                elif json_strict_equal(ar, br):
                    chosen = orr
                    core.sub_auto[(sm_name, layer, coord)] = copy.deepcopy(chosen) if isinstance(chosen, dict) else _ABSENT
                    if isinstance(chosen, _AbsentType):
                        st = "terrain_del_b"
                        res_disp = TERRAIN_REMOVED_OVERRIDE_DISPLAY
                        reason_parts.append(f"Mod B 移除子地图覆盖；{_base_inherit_note(layer, x, z)}")
                    elif not in_base:
                        st = "terrain_add_b"
                        res_disp = format_submap_record_display(chosen, existed_in_base=False, tid_zh_lookup=tid_zh_lookup)
                    else:
                        st = "auto_b"
                        res_disp = format_submap_record_display(chosen, existed_in_base=True, tid_zh_lookup=tid_zh_lookup)
                    if base_st is not None and not isinstance(chosen, _AbsentType):
                        b_info = f"自动合并为 {base_st[1]}" if base_st[0] == "auto" else "存在冲突"
                        reason_parts.append(
                            f"注意：基础图同层 ({x},{z}) 同时有改动（{b_info}）；子地图存在覆盖时优先采用子地图值，二者分层独立合并，不构成冲突。"
                        )
                    core.records.append(
                        TerrainEntryRecord(
                            kind="auto",
                            scope_group_key=scope_gk,
                            scope_display=scope_disp,
                            row_id=row_id,
                            row_key=row_disp,
                            row_display=row_disp,
                            field=layer,
                            field_display=layer_disp,
                            base_display=b_disp,
                            a_display=a_disp,
                            b_display=o_disp,
                            auto_result_display=res_disp,
                            status=st,
                            reason=" ".join(reason_parts),
                            base_absent=not in_base,
                            sort_key=sort_k,
                        )
                    )
                    if isinstance(chosen, dict):
                        ctid = str(chosen["tid"])
                        btid = str(br["tid"]) if isinstance(br, dict) else None
                        if ctid and ctid != btid:
                            core.introduced_preview_tids.append((loc_str, ctid))
                elif json_strict_equal(orr, br):
                    chosen = ar
                    core.sub_auto[(sm_name, layer, coord)] = copy.deepcopy(chosen) if isinstance(chosen, dict) else _ABSENT
                    if isinstance(chosen, _AbsentType):
                        st = "terrain_del_a"
                        res_disp = TERRAIN_REMOVED_OVERRIDE_DISPLAY
                        reason_parts.append(f"Mod A 移除子地图覆盖；{_base_inherit_note(layer, x, z)}")
                    elif not in_base:
                        st = "terrain_add_a"
                        res_disp = format_submap_record_display(chosen, existed_in_base=False, tid_zh_lookup=tid_zh_lookup)
                    else:
                        st = "auto_a"
                        res_disp = format_submap_record_display(chosen, existed_in_base=True, tid_zh_lookup=tid_zh_lookup)
                    if base_st is not None and not isinstance(chosen, _AbsentType):
                        b_info = f"自动合并为 {base_st[1]}" if base_st[0] == "auto" else "存在冲突"
                        reason_parts.append(
                            f"注意：基础图同层 ({x},{z}) 同时有改动（{b_info}）；子地图存在覆盖时优先采用子地图值，二者分层独立合并，不构成冲突。"
                        )
                    core.records.append(
                        TerrainEntryRecord(
                            kind="auto",
                            scope_group_key=scope_gk,
                            scope_display=scope_disp,
                            row_id=row_id,
                            row_key=row_disp,
                            row_display=row_disp,
                            field=layer,
                            field_display=layer_disp,
                            base_display=b_disp,
                            a_display=a_disp,
                            b_display=o_disp,
                            auto_result_display=res_disp,
                            status=st,
                            reason=" ".join(reason_parts),
                            base_absent=not in_base,
                            sort_key=sort_k,
                        )
                    )
                    if isinstance(chosen, dict):
                        ctid = str(chosen["tid"])
                        btid = str(br["tid"]) if isinstance(br, dict) else None
                        if ctid and ctid != btid:
                            core.introduced_preview_tids.append((loc_str, ctid))
                else:
                    cid = make_terrain_conflict_id(rel_path, scope_gk, row_id, layer)
                    core.sub_conflicts[(sm_name, layer, coord)] = (
                        cid,
                        copy.deepcopy(br) if isinstance(br, dict) else _ABSENT,
                        copy.deepcopy(ar) if isinstance(ar, dict) else _ABSENT,
                        copy.deepcopy(orr) if isinstance(orr, dict) else _ABSENT,
                    )
                    if not in_base:
                        reason_parts.append(
                            f"子地图 {sm_name} ({x},{z}) {layer_disp} 两侧均新增了不同覆盖；选「恢复原版」将不保留新增覆盖，{_base_inherit_note(layer, x, z)}"
                        )
                    elif isinstance(ar, _AbsentType) or isinstance(orr, _AbsentType):
                        del_side = "Mod A" if isinstance(ar, _AbsentType) else "Mod B"
                        mod_side = "Mod B" if isinstance(ar, _AbsentType) else "Mod A"
                        reason_parts.append(
                            f"{del_side} 移除了覆盖而 {mod_side} 修改了覆盖；若选择移除覆盖，{_base_inherit_note(layer, x, z)}"
                        )
                    else:
                        reason_parts.append(
                            f"子地图 {sm_name} ({x},{z}) {layer_disp} 在 Mod A 与 Mod B 中修改为不同覆盖。"
                        )
                    extra_diff = _format_extra_attr_diff(br, ar, orr)
                    if extra_diff:
                        reason_parts.append(extra_diff)
                    if base_st is not None:
                        b_info = f"自动合并为 {base_st[1]}" if base_st[0] == "auto" else "存在冲突"
                        reason_parts.append(
                            f"注意：基础图同层 ({x},{z}) 同时有改动（{b_info}）；存在子地图覆盖时优先采用子地图值，移除覆盖后沿用合并后的基础层。"
                        )
                    core.records.append(
                        TerrainEntryRecord(
                            kind="conflict",
                            scope_group_key=scope_gk,
                            scope_display=scope_disp,
                            row_id=row_id,
                            row_key=row_disp,
                            row_display=row_disp,
                            field=layer,
                            field_display=layer_disp,
                            base_display=b_disp,
                            a_display=a_disp,
                            b_display=o_disp,
                            auto_result_display=None,
                            status="conflict",
                            reason=" ".join(reason_parts),
                            conflict_id=cid,
                            base_absent=not in_base,
                            sort_key=sort_k,
                            semantic_raw={
                                "kind": "submap",
                                "scope_group_key": scope_gk,
                                "layer": layer,
                                "row_id": row_id,
                                "row_key": row_disp,
                                "layout": van_doc.layout,
                                "width": width,
                                "height": height,
                                "stride": stride,
                                "submap_bounds": core.submap_meta[sm_name][:4],
                                "base_absent": not in_base,
                                "base_rec": copy.deepcopy(br) if isinstance(br, dict) else None,
                                "a_rec": copy.deepcopy(ar) if isinstance(ar, dict) else None,
                                "b_rec": copy.deepcopy(orr) if isinstance(orr, dict) else None,
                            },
                        )
                    )
                    btid = str(br["tid"]) if isinstance(br, dict) else None
                    if isinstance(ar, dict) and str(ar["tid"]) and str(ar["tid"]) != btid:
                        core.introduced_preview_tids.append((loc_str + " (Mod A)", str(ar["tid"])))
                    if isinstance(orr, dict) and str(orr["tid"]) and str(orr["tid"]) != btid:
                        core.introduced_preview_tids.append((loc_str + " (Mod B)", str(orr["tid"])))

    # 3. Existing submaps
    for sm_name in sorted(van_doc.submaps):
        van_sm = van_doc.submaps[sm_name]
        a_sm = eff_a.submaps[sm_name]
        b_sm = eff_b.submaps[sm_name]

        # Existing submap unknown fields (3-way per field, block on conflict)
        sm_unknown_auto: dict[str, Any] = {}
        all_sm_ukeys = sorted(set(van_sm.unknown) | set(a_sm.unknown) | set(b_sm.unknown))
        for k in all_sm_ukeys:
            bv = van_sm.unknown.get(k, _ABSENT)
            av = a_sm.unknown.get(k, _ABSENT)
            ov = b_sm.unknown.get(k, _ABSENT)
            in_base = not isinstance(bv, _AbsentType)
            b_disp = format_unknown_field_display(bv, existed_in_base=False)
            a_disp = format_unknown_field_display(av, existed_in_base=in_base)
            o_disp = format_unknown_field_display(ov, existed_in_base=in_base)

            if json_strict_equal(av, bv) and json_strict_equal(ov, bv):
                if in_base:
                    sm_unknown_auto[k] = copy.deepcopy(bv)
                continue
            if json_strict_equal(av, ov):
                chosen, st = av, "auto_same"
            elif json_strict_equal(av, bv):
                chosen, st = ov, "auto_b"
            elif json_strict_equal(ov, bv):
                chosen, st = av, "auto_a"
            else:
                core.records.append(
                    _make_blocker_record(
                        f"{rel_path} 子地图 {sm_name} 未知字段 {k!r} 在 Mod A 与 Mod B 存在不同改动，无法自动确定唯一来源，已阻断",
                        scope_group_key=f"sub:{sm_name}",
                        scope_display=f"子地图 {sm_name}",
                        row_id=f"unknown:{k}",
                        row_key=f"未知字段 {k}",
                        row_display=f"未知字段 {k}",
                        field_name=f"unknown:{k}",
                        field_display=f"未知字段 ({k})",
                        base_display=b_disp,
                        a_display=a_disp,
                        b_display=o_disp,
                        sort_key=(3, sm_name, 1, 0, 0, 0, k),
                    )
                )
                continue

            if not isinstance(chosen, _AbsentType):
                sm_unknown_auto[k] = copy.deepcopy(chosen)
            core.records.append(
                TerrainEntryRecord(
                    kind="auto",
                    scope_group_key=f"sub:{sm_name}",
                    scope_display=f"子地图 {sm_name}",
                    row_id=f"unknown:{k}",
                    row_key=f"未知字段 {k}",
                    row_display=f"未知字段 {k}",
                    field=f"unknown:{k}",
                    field_display=f"未知字段 ({k})",
                    base_display=b_disp,
                    a_display=a_disp,
                    b_display=o_disp,
                    auto_result_display=format_unknown_field_display(chosen, existed_in_base=in_base),
                    status=st,
                    reason=f"子地图 {sm_name} 未知字段 {k!r} 按完整 JSON 值自动三路保留。",
                    base_absent=not in_base,
                    sort_key=(3, sm_name, 1, 0, 0, 0, k),
                )
            )

        core.submap_meta[sm_name] = (
            van_sm.offset_x,
            van_sm.offset_z,
            van_sm.size_x,
            van_sm.size_z,
            sm_unknown_auto,
            False,
        )
        _merge_submap_cells(sm_name, van_sm.unders, van_sm.uppers, a_sm, b_sm)

    # 4. Newly added submaps (present in A and/or B, absent in vanilla)
    all_new_sm_names = sorted(set(a_new_sm_names) | set(b_new_sm_names))
    for sm_name in all_new_sm_names:
        a_sm = eff_a.submaps.get(sm_name)
        b_sm = eff_b.submaps.get(sm_name)
        scope_gk = f"sub:{sm_name}"
        scope_disp = f"子地图 {sm_name}"

        if a_sm is not None and b_sm is not None:
            if a_sm.bounds != b_sm.bounds or not json_strict_equal(a_sm.unknown, b_sm.unknown):
                diff_detail = []
                if a_sm.bounds != b_sm.bounds:
                    diff_detail.append(f"边界不同（Mod A={a_sm.bounds}，Mod B={b_sm.bounds}）")
                if not json_strict_equal(a_sm.unknown, b_sm.unknown):
                    diff_detail.append(
                        f"附加元数据不同（Mod A={_dumps_json_exact(a_sm.unknown, indent=None, sort_keys=True)}，"
                        f"Mod B={_dumps_json_exact(b_sm.unknown, indent=None, sort_keys=True)}）"
                    )
                core.records.append(
                    _make_blocker_record(
                        f"{rel_path} 两侧均新增同名子地图 {sm_name}，但元数据不一致（{'；'.join(diff_detail)}），已阻断",
                        scope_group_key=scope_gk,
                        scope_display=scope_disp,
                        row_id=f"submap:{sm_name}",
                        row_key=sm_name,
                        row_display=sm_name,
                        field_name="submap",
                        field_display="新增子地图",
                        base_display="（无）",
                        a_display=f"bounds={a_sm.bounds}",
                        b_display=f"bounds={b_sm.bounds}",
                        sort_key=(3, sm_name, 0, 0, 0, 0, 0),
                    )
                )
                continue

            meta_src = a_sm
            st = "terrain_submap_add_same"
            a_disp = f"bounds={a_sm.bounds}"
            b_disp = f"bounds={b_sm.bounds}"
            res_disp = f"新增子地图 {sm_name} (bounds={a_sm.bounds})"
            note = "两侧新增同名子地图且元数据一致，以空覆盖为基线逐格合并；即使覆盖均被放弃也保留该子地图。"
        elif a_sm is not None:
            meta_src = a_sm
            st = "terrain_submap_add_a"
            a_disp = f"bounds={a_sm.bounds}"
            b_disp = "（无）"
            res_disp = f"新增子地图 {sm_name} (bounds={a_sm.bounds})"
            note = "仅 Mod A 新增该子地图。"
        else:
            assert b_sm is not None
            meta_src = b_sm
            st = "terrain_submap_add_b"
            a_disp = "（无）"
            b_disp = f"bounds={b_sm.bounds}"
            res_disp = f"新增子地图 {sm_name} (bounds={b_sm.bounds})"
            note = "仅 Mod B 新增该子地图。"

        if meta_src.unknown:
            extra_s = _dumps_json_exact(meta_src.unknown, indent=None, sort_keys=True)
            res_disp += f" [附加字段: {extra_s}]"

        core.submap_meta[sm_name] = (
            meta_src.offset_x,
            meta_src.offset_z,
            meta_src.size_x,
            meta_src.size_z,
            copy.deepcopy(meta_src.unknown),
            True,
        )
        core.records.append(
            TerrainEntryRecord(
                kind="auto",
                scope_group_key=scope_gk,
                scope_display=scope_disp,
                row_id=f"submap:{sm_name}",
                row_key=sm_name,
                row_display=sm_name,
                field="submap",
                field_display="新增子地图",
                base_display="（无）",
                a_display=a_disp,
                b_display=b_disp,
                auto_result_display=res_disp,
                status=st,
                reason=note,
                base_absent=True,
                sort_key=(3, sm_name, 0, 0, 0, 0, 0),
            )
        )
        _merge_submap_cells(sm_name, {}, {}, a_sm, b_sm)

    # 5. Cross-annotate base map items when a submap also modified the same (layer, x, z)
    for (layer, x, z), sm_list in submap_touched_coords.items():
        base_rec = base_vis_rec_map.get((layer, x, z))
        if base_rec is not None:
            names_txt = "、".join(sorted(set(sm_list)))
            overlay_note = (
                f"注意：子地图 {names_txt} 同层 ({x},{z}) 也有覆盖改动；基础图与子地图分层独立合并，不构成冲突。"
            )
            base_rec.reason = f"{base_rec.reason} {overlay_note}".strip()

    # 6. Stable sort by scope -> submap name -> subrank -> layer -> z -> x -> slot/key
    core.records.sort(key=lambda r: r.sort_key)
    return core


# ---------------------------------------------------------------------------
# Public API: Analyze, Build, Readback & Reference Collector
# ---------------------------------------------------------------------------

def _build_expected_from_core(
    core: _TerrainPlanCore,
    rel_path: str,
    choices: dict[str, str] | None,
) -> tuple[ExpectedTerrain, list[tuple[str, str]], tuple[tuple[str, int], ...]]:
    """Construct `ExpectedTerrain` from `_TerrainPlanCore` and optional `choices`."""
    van_doc = core.van_doc
    a_doc = core.a_doc
    b_doc = core.b_doc

    if van_doc is None:
        if core.no_vanilla_source == CHOICE_A or core.no_vanilla_source == "SAME":
            assert a_doc is not None
            exp = _parsed_to_expected(a_doc)
            return exp, collect_terrain_tid_references(exp, include_all_out_of_view=True), ()
        if core.no_vanilla_source == CHOICE_B:
            assert b_doc is not None
            exp = _parsed_to_expected(b_doc)
            return exp, collect_terrain_tid_references(exp, include_all_out_of_view=True), ()
        raise TerrainBlockError(f"{rel_path} 缺少原版基线且无法确定输出")

    width = van_doc.width
    height = van_doc.height
    stride = van_doc.stride
    arr_len = van_doc.arr_len

    out_arrays: dict[str, list[str]] = {
        "unders": list(van_doc.unders),
        "uppers": list(van_doc.uppers),
    }
    introduced: list[tuple[str, str]] = []
    mod_out_of_view: list[tuple[str, int]] = []

    for layer in _LAYERS:
        van_arr = van_doc.layer_array(layer)
        layer_disp = _LAYER_LABELS[layer]
        for idx in range(arr_len):
            key = (layer, idx)
            if key in core.base_auto:
                val = core.base_auto[key]
            elif key in core.base_conflicts:
                cid, bv, av, ov = core.base_conflicts[key]
                ch = choices.get(cid) if choices is not None else None
                if ch not in VALID_CHOICES:
                    raise TerrainUnresolvedConflictError(
                        f"{rel_path} 基础图 {layer} #{idx} 冲突未选择或选择值非法（{ch!r}）"
                    )
                val = av if ch == CHOICE_A else (ov if ch == CHOICE_B else bv)
            else:
                val = van_arr[idx]
            out_arrays[layer][idx] = val
            if val != van_arr[idx]:
                is_vis = _is_visible_index(idx, width, height, stride)
                if not is_vis:
                    mod_out_of_view.append((layer, idx))
                if val:
                    if is_vis:
                        x, z = idx % stride, idx // stride
                        loc = f"基础图 ({x},{z}) {layer_disp}"
                    else:
                        loc = f"基础图 显示区外槽位 #{idx} {layer_disp}"
                    introduced.append((loc, val))

    out_submaps: dict[str, ExpectedSubmap] = {}
    for sm_name, (ox, oz, sx, sz, sm_unk, _is_new) in sorted(core.submap_meta.items()):
        van_sm = van_doc.submaps.get(sm_name)
        sm_layers: dict[str, dict[tuple[int, int], dict[str, Any]]] = {"unders": {}, "uppers": {}}
        for layer in _LAYERS:
            layer_disp = _LAYER_LABELS[layer]
            van_lmap = van_sm.layer_map(layer) if van_sm is not None else {}
            coords_for_sm = {
                coord
                for (sn, ly, coord) in core.sub_auto
                if sn == sm_name and ly == layer
            } | {
                coord
                for (sn, ly, coord) in core.sub_conflicts
                if sn == sm_name and ly == layer
            }
            for coord in sorted(coords_for_sm, key=lambda c: (c[1], c[0])):
                ckey = (sm_name, layer, coord)
                if ckey in core.sub_auto:
                    rec = core.sub_auto[ckey]
                else:
                    cid, br, ar, orr = core.sub_conflicts[ckey]
                    ch = choices.get(cid) if choices is not None else None
                    if ch not in VALID_CHOICES:
                        raise TerrainUnresolvedConflictError(
                            f"{rel_path} 子地图 {sm_name} ({coord[0]},{coord[1]}) {layer} 冲突未选择或选择值非法（{ch!r}）"
                        )
                    rec = ar if ch == CHOICE_A else (orr if ch == CHOICE_B else br)
                if isinstance(rec, dict):
                    sm_layers[layer][coord] = copy.deepcopy(rec)
                    van_rec = van_lmap.get(coord)
                    ctid = str(rec["tid"])
                    vtid = str(van_rec["tid"]) if van_rec is not None else None
                    if ctid and ctid != vtid:
                        introduced.append((f"子地图 {sm_name} ({coord[0]},{coord[1]}) {layer_disp}", ctid))

        out_submaps[sm_name] = ExpectedSubmap(
            name=sm_name,
            offset_x=ox,
            offset_z=oz,
            size_x=sx,
            size_z=sz,
            unders=sm_layers["unders"],
            uppers=sm_layers["uppers"],
            unknown=copy.deepcopy(sm_unk),
        )

    expected = ExpectedTerrain(
        width=width,
        height=height,
        layout=van_doc.layout,
        stride=stride,
        arr_len=arr_len,
        unders=tuple(out_arrays["unders"]),
        uppers=tuple(out_arrays["uppers"]),
        submaps=out_submaps,
        root_unknown=copy.deepcopy(core.root_unknown_auto),
    )
    return expected, introduced, tuple(mod_out_of_view)


def analyze_terrain_merge(
    rel_path: str,
    van_bytes: bytes | None,
    a_bytes: bytes | None,
    b_bytes: bytes | None,
    *,
    tid_zh_lookup: Callable[[str], str | None] | None = None,
) -> TerrainAnalysisResult:
    """Analyze a single `GameData/Terrains/*.txt` file without modifying disk."""
    in_van = van_bytes is not None
    in_a = a_bytes is not None
    in_b = b_bytes is not None

    core = _plan_terrain_core(
        rel_path,
        van_bytes,
        a_bytes,
        b_bytes,
        tid_zh_lookup=tid_zh_lookup,
    )
    van_doc, a_doc, b_doc, records = core.van_doc, core.a_doc, core.b_doc, core.records

    if any(r.kind == "blocker" for r in records):
        return TerrainAnalysisResult(
            rel_path=rel_path,
            in_vanilla=in_van,
            in_a=in_a,
            in_b=in_b,
            unchanged=False,
            strategy="blocked",
            records=records,
            notes=list(core.notes),
        )

    if van_doc is not None and not records:
        a_eq = a_doc is None or _docs_semantically_equal(van_doc, a_doc)
        b_eq = b_doc is None or _docs_semantically_equal(van_doc, b_doc)
        if a_eq and b_eq:
            return TerrainAnalysisResult(
                rel_path=rel_path,
                in_vanilla=True,
                in_a=in_a,
                in_b=in_b,
                unchanged=True,
                strategy="skip_unchanged",
                records=[],
                notes=list(core.notes),
            )

    if van_doc is None:
        if core.no_vanilla_source == "SAME":
            strat = "copy_same"
        elif core.no_vanilla_source == CHOICE_A:
            strat = "copy_a"
        elif core.no_vanilla_source == CHOICE_B:
            strat = "copy_b"
        else:
            strat = "blocked"
        return TerrainAnalysisResult(
            rel_path=rel_path,
            in_vanilla=False,
            in_a=in_a,
            in_b=in_b,
            unchanged=False,
            strategy=strat,
            records=records,
            notes=list(core.notes),
            introduced_preview_tids=list(core.introduced_preview_tids),
        )

    if core.base_conflicts or core.sub_conflicts:
        strat = "merge_terrain"
    else:
        exp, _intro, _oov = _build_expected_from_core(core, rel_path, choices={})
        matches_a = a_doc is not None and _docs_semantically_equal(a_doc, exp)
        matches_b = b_doc is not None and _docs_semantically_equal(b_doc, exp)
        if matches_a and matches_b:
            strat = "copy_same"
        elif matches_a:
            strat = "copy_a"
        elif matches_b:
            strat = "copy_b"
        else:
            strat = "merge_terrain"

    return TerrainAnalysisResult(
        rel_path=rel_path,
        in_vanilla=in_van,
        in_a=in_a,
        in_b=in_b,
        unchanged=False,
        strategy=strat,
        records=records,
        notes=list(core.notes),
        introduced_preview_tids=list(core.introduced_preview_tids),
    )


def _rebuild_terrain_json_bytes(
    van_doc: ParsedTerrain,
    expected: ExpectedTerrain,
) -> bytes:
    """Rebuild terrain JSON from vanilla deep copy while preserving untouched ordering and unknown fields."""
    root = copy.deepcopy(van_doc.raw_obj)
    root["width"] = expected.width
    root["height"] = expected.height
    root["unders"] = list(expected.unders)
    root["uppers"] = list(expected.uppers)

    # Sync root unknown fields: remove deleted, update surviving in place, append new sorted
    for k in list(root.keys()):
        if k not in _KNOWN_ROOT_KEYS:
            if k in expected.root_unknown:
                root[k] = copy.deepcopy(expected.root_unknown[k])
            else:
                del root[k]
    for k in sorted(expected.root_unknown):
        if k not in root:
            root[k] = copy.deepcopy(expected.root_unknown[k])

    # Rebuild submaps keeping vanilla submap order & surviving record order
    if van_doc.has_submaps_key or expected.submaps:
        out_submaps: list[dict[str, Any]] = []
        handled_sm: set[str] = set()

        for sm_name in van_doc.submap_order:
            if sm_name not in expected.submaps:
                continue
            handled_sm.add(sm_name)
            van_sm = van_doc.submaps[sm_name]
            exp_sm = expected.submaps[sm_name]
            sm_obj = copy.deepcopy(van_sm.raw_obj)
            sm_obj["name"] = exp_sm.name
            sm_obj["offsetX"] = exp_sm.offset_x
            sm_obj["offsetZ"] = exp_sm.offset_z
            sm_obj["sizeX"] = exp_sm.size_x
            sm_obj["sizeZ"] = exp_sm.size_z

            # Sync submap unknown fields
            for k in list(sm_obj.keys()):
                if k not in _KNOWN_SUBMAP_KEYS:
                    if k in exp_sm.unknown:
                        sm_obj[k] = copy.deepcopy(exp_sm.unknown[k])
                    else:
                        del sm_obj[k]
            for k in sorted(exp_sm.unknown):
                if k not in sm_obj:
                    sm_obj[k] = copy.deepcopy(exp_sm.unknown[k])

            for layer in _LAYERS:
                exp_lmap = exp_sm.layer_map(layer)
                van_lmap = van_sm.layer_map(layer)
                out_recs: list[dict[str, Any]] = []
                seen_coords: set[tuple[int, int]] = set()
                # Preserve surviving vanilla record order
                for coord in van_sm.layer_order(layer):
                    if coord in exp_lmap:
                        seen_coords.add(coord)
                        exp_rec = exp_lmap[coord]
                        van_rec = van_lmap[coord]
                        if json_strict_equal(exp_rec, van_rec):
                            out_recs.append(copy.deepcopy(van_rec))
                        else:
                            out_recs.append(copy.deepcopy(exp_rec))
                # Append newly added records sorted by (z, x)
                new_coords = sorted(
                    (c for c in exp_lmap if c not in seen_coords),
                    key=lambda c: (c[1], c[0]),
                )
                for coord in new_coords:
                    out_recs.append(copy.deepcopy(exp_lmap[coord]))
                sm_obj[layer] = out_recs

            out_submaps.append(sm_obj)

        # Append newly added submaps sorted by name
        for sm_name in sorted(n for n in expected.submaps if n not in handled_sm):
            exp_sm = expected.submaps[sm_name]
            sm_obj = {
                "name": exp_sm.name,
                "offsetX": exp_sm.offset_x,
                "offsetZ": exp_sm.offset_z,
                "sizeX": exp_sm.size_x,
                "sizeZ": exp_sm.size_z,
                "unders": [
                    copy.deepcopy(exp_sm.unders[c])
                    for c in sorted(exp_sm.unders, key=lambda c: (c[1], c[0]))
                ],
                "uppers": [
                    copy.deepcopy(exp_sm.uppers[c])
                    for c in sorted(exp_sm.uppers, key=lambda c: (c[1], c[0]))
                ],
            }
            for k in sorted(exp_sm.unknown):
                sm_obj[k] = copy.deepcopy(exp_sm.unknown[k])
            out_submaps.append(sm_obj)

        root["submaps"] = out_submaps

    return _dumps_json_exact(root, indent=4).encode("utf-8")


def build_merged_terrain(
    rel_path: str,
    van_bytes: bytes | None,
    a_bytes: bytes | None,
    b_bytes: bytes | None,
    choices: dict[str, str],
    *,
    tid_zh_lookup: Callable[[str], str | None] | None = None,
) -> TerrainBuildResult:
    """Build final terrain UTF-8 JSON bytes applying user conflict choices."""
    core = _plan_terrain_core(
        rel_path,
        van_bytes,
        a_bytes,
        b_bytes,
        tid_zh_lookup=tid_zh_lookup,
    )
    blockers = [r for r in core.records if r.kind == "blocker"]
    if blockers:
        raise TerrainBlockError(
            blockers[0].reason,
            scope=blockers[0].scope_group_key,
            field_name=blockers[0].field,
            location=blockers[0].row_display,
        )

    van_doc, a_doc, b_doc = core.van_doc, core.a_doc, core.b_doc
    expected_doc, introduced_tids, mod_out_of_view = _build_expected_from_core(core, rel_path, choices)

    is_new_file = van_doc is None

    # Omission rule: semantically equivalent to vanilla
    if van_doc is not None and _docs_semantically_equal(van_doc, expected_doc):
        return TerrainBuildResult(
            rel_path=rel_path,
            omitted=True,
            json_bytes=None,
            used_source_fast_path=None,
            expected_doc=expected_doc,
            introduced_tids=introduced_tids,
            modified_out_of_view_slots=mod_out_of_view,
            is_new_file=False,
        )

    # Fast-path: preserve original source bytes verbatim if semantically identical to expected
    if a_doc is not None and _docs_semantically_equal(a_doc, expected_doc):
        return TerrainBuildResult(
            rel_path=rel_path,
            omitted=False,
            json_bytes=a_doc.raw_bytes,
            used_source_fast_path=CHOICE_A,
            expected_doc=expected_doc,
            introduced_tids=introduced_tids,
            modified_out_of_view_slots=mod_out_of_view,
            is_new_file=is_new_file,
        )
    if b_doc is not None and _docs_semantically_equal(b_doc, expected_doc):
        return TerrainBuildResult(
            rel_path=rel_path,
            omitted=False,
            json_bytes=b_doc.raw_bytes,
            used_source_fast_path=CHOICE_B,
            expected_doc=expected_doc,
            introduced_tids=introduced_tids,
            modified_out_of_view_slots=mod_out_of_view,
            is_new_file=is_new_file,
        )

    assert van_doc is not None
    rebuilt_bytes = _rebuild_terrain_json_bytes(van_doc, expected_doc)
    return TerrainBuildResult(
        rel_path=rel_path,
        omitted=False,
        json_bytes=rebuilt_bytes,
        used_source_fast_path=None,
        expected_doc=expected_doc,
        introduced_tids=introduced_tids,
        modified_out_of_view_slots=mod_out_of_view,
        is_new_file=False,
    )


def _verify_parsed_matches_expected(
    rel_path: str,
    rb_doc: ParsedTerrain,
    exp: ExpectedTerrain,
) -> None:
    """Compare EVERY field of a parsed terrain document against `ExpectedTerrain`."""
    if (
        rb_doc.width != exp.width
        or rb_doc.height != exp.height
        or rb_doc.layout != exp.layout
        or rb_doc.stride != exp.stride
        or rb_doc.arr_len != exp.arr_len
    ):
        raise TerrainReadbackError(
            f"地形回读核对失败：{rel_path} 尺寸或存储布局与计划不一致"
            f"（预期 {exp.width}x{exp.height}/{exp.layout}/len={exp.arr_len}，"
            f"实际 {rb_doc.width}x{rb_doc.height}/{rb_doc.layout}/len={rb_doc.arr_len}）"
        )

    for layer in _LAYERS:
        rb_arr = rb_doc.layer_array(layer)
        exp_arr = exp.layer_array(layer)
        if len(rb_arr) != len(exp_arr):
            raise TerrainReadbackError(
                f"地形回读核对失败：{rel_path} 基础层 {layer} 长度不一致（预期 {len(exp_arr)}，实际 {len(rb_arr)}）"
            )
        for idx, (act_tid, exp_tid) in enumerate(zip(rb_arr, exp_arr)):
            if act_tid != exp_tid:
                if _is_visible_index(idx, exp.width, exp.height, exp.stride):
                    loc = f"({idx % exp.stride},{idx // exp.stride})"
                else:
                    loc = f"显示区外槽位 #{idx}"
                raise TerrainReadbackError(
                    f"地形回读核对失败：{rel_path} 基础图 {loc} {layer} 不一致（预期 {exp_tid!r}，实际 {act_tid!r}）"
                )

    if not json_strict_equal(rb_doc.root_unknown, exp.root_unknown):
        raise TerrainReadbackError(
            f"地形回读核对失败：{rel_path} 根对象未知字段与计划不一致"
        )

    exp_sm_names = set(exp.submaps)
    act_sm_names = set(rb_doc.submaps)
    if act_sm_names != exp_sm_names:
        missing = sorted(exp_sm_names - act_sm_names)
        extra = sorted(act_sm_names - exp_sm_names)
        parts: list[str] = []
        if missing:
            parts.append(f"缺失子地图 {missing[:5]}")
        if extra:
            parts.append(f"多余子地图 {extra[:5]}")
        raise TerrainReadbackError(
            f"地形回读核对失败：{rel_path} 子地图集合与计划不符（{'；'.join(parts)}）"
        )

    for sm_name in sorted(exp_sm_names):
        rb_sm = rb_doc.submaps[sm_name]
        exp_sm = exp.submaps[sm_name]
        if rb_sm.bounds != exp_sm.bounds:
            raise TerrainReadbackError(
                f"地形回读核对失败：{rel_path} 子地图 {sm_name} 边界与计划不一致"
                f"（预期 {exp_sm.bounds}，实际 {rb_sm.bounds}）"
            )
        if not json_strict_equal(rb_sm.unknown, exp_sm.unknown):
            raise TerrainReadbackError(
                f"地形回读核对失败：{rel_path} 子地图 {sm_name} 未知字段与计划不一致"
            )
        for layer in _LAYERS:
            rb_lmap = rb_sm.layer_map(layer)
            exp_lmap = exp_sm.layer_map(layer)
            if rb_lmap.keys() != exp_lmap.keys():
                missing_c = sorted(set(exp_lmap) - set(rb_lmap), key=lambda c: (c[1], c[0]))
                extra_c = sorted(set(rb_lmap) - set(exp_lmap), key=lambda c: (c[1], c[0]))
                parts = []
                if missing_c:
                    parts.append(f"缺失坐标 {missing_c[:5]}")
                if extra_c:
                    parts.append(f"多余坐标 {extra_c[:5]}")
                raise TerrainReadbackError(
                    f"地形回读核对失败：{rel_path} 子地图 {sm_name} {layer} 覆盖坐标集合不符（{'；'.join(parts)}）"
                )
            for coord in sorted(exp_lmap, key=lambda c: (c[1], c[0])):
                if not json_strict_equal(rb_lmap[coord], exp_lmap[coord]):
                    raise TerrainReadbackError(
                        f"地形回读核对失败：{rel_path} 子地图 {sm_name} ({coord[0]},{coord[1]}) {layer} "
                        f"记录不一致（预期 {exp_lmap[coord]!r}，实际 {rb_lmap[coord]!r}）"
                    )


def verify_terrain_readback(
    rel_path: str,
    staged_path: Path | None,
    expected: TerrainBuildResult,
    *,
    van_path: Path | None = None,
) -> None:
    """Independently re-parse staged terrain from disk and verify EVERY slot, submap, record, and unknown field."""
    if expected.omitted:
        if staged_path is not None and staged_path.exists():
            raise TerrainReadbackError(
                f"地形回读核对失败：{rel_path} 应省略未输出，但暂存目录中存在该文件"
            )
        if van_path is None or not van_path.is_file():
            raise TerrainReadbackError(
                f"地形回读核对失败：{rel_path} 被省略输出，但找不到对应原版文件核验等价性"
            )
        try:
            rb_van = parse_terrain_strict(van_path.read_bytes(), rel_path=rel_path, side_label="原版回读")
        except TerrainBlockError as exc:
            raise TerrainReadbackError(f"地形回读核对失败（原版校验异常）：{exc.reason}") from exc
        _verify_parsed_matches_expected(rel_path, rb_van, expected.expected_doc)
        return

    if staged_path is None or not staged_path.is_file():
        raise TerrainReadbackError(f"地形回读核对失败：暂存目录缺少预期文件 {rel_path}")

    disk_bytes = staged_path.read_bytes()
    try:
        rb_doc = parse_terrain_strict(disk_bytes, rel_path=rel_path, side_label="导出回读")
    except TerrainBlockError as exc:
        raise TerrainReadbackError(f"地形回读核对失败：{exc.reason}") from exc

    _verify_parsed_matches_expected(rel_path, rb_doc, expected.expected_doc)


def collect_terrain_tid_references(
    expected: ExpectedTerrain,
    *,
    modified_out_of_view_slots: tuple[tuple[str, int], ...] = (),
    include_all_out_of_view: bool = False,
) -> list[tuple[str, str]]:
    """Collect `(location_label, non_empty_tid)` across visible base cells, submap overrides, and selected out-of-view slots."""
    refs: list[tuple[str, str]] = []
    mod_oov_set = set(modified_out_of_view_slots)
    w, h, stride = expected.width, expected.height, expected.stride

    for layer in _LAYERS:
        layer_disp = _LAYER_LABELS[layer]
        arr = expected.layer_array(layer)
        for idx, tid in enumerate(arr):
            if not tid:
                continue
            if _is_visible_index(idx, w, h, stride):
                x, z = idx % stride, idx // stride
                refs.append((f"基础图 ({x},{z}) {layer_disp}", tid))
            elif include_all_out_of_view or (layer, idx) in mod_oov_set:
                refs.append((f"基础图 显示区外槽位 #{idx} {layer_disp}", tid))

    for sm_name in sorted(expected.submaps):
        sm = expected.submaps[sm_name]
        for layer in _LAYERS:
            layer_disp = _LAYER_LABELS[layer]
            lmap = sm.layer_map(layer)
            for coord in sorted(lmap, key=lambda c: (c[1], c[0])):
                tid = str(lmap[coord]["tid"])
                if tid:
                    refs.append((f"子地图 {sm_name} ({coord[0]},{coord[1]}) {layer_disp}", tid))

    return refs
