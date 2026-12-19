"""mod_merge_face.py - Headless (no-Tk) per-texture three-way merge for Face*.arc.zst portrait packs.

Handles the five Switch/Switch2 character portrait archives under `Layout/Textures/`:
- `Layout/Textures/Face.arc.zst`
- `Layout/Textures/Face0.arc.zst`
- `Layout/Textures/Face1.arc.zst`
- `Layout/Textures/Face2.arc.zst`
- `Layout/Textures/Face3.arc.zst`

Key guarantees:
- Zero Tkinter / GUI / editor-session dependencies.
- Strict Zstd frame, SARC header/SFAT/SFNT/hash/bounds, BNTX header/_STR/_DIC/BRTI/BRTD/_RLT validation.
- Preserves vanilla ResDic structural acceptance (node-to-texture order correspondence, index bounds,
  acyclic DFS reachability, valid termination, RLT coverage) without falsely rejecting vanilla packs
  whose Japanese-named `_DIC` uses non-UTF-8 split keys, while enforcing 100% standard `_resdic_bit`
  lookup and canonical two-section `_RLT` on every rebuilt BNTX.
- Full raw texture payload SHA-256 + full canonical BRTI attribute comparison (ignoring only provable
  compression/layout/absolute-pointer/zero-alignment-padding differences, preserving unknown non-layout
  attributes losslessly with the chosen record).
- Whole-source verbatim reuse when semantically identical; vanilla-equivalence omission (`reverted_paths`)
  without ever resurrecting vanilla when deletions leave an archive empty.
- Independent disk readback verification before delivery covering SARC membership, non-target entries,
  texture set/order, every texture's full raw data & attributes (including unmodified entries), `_DIC`,
  and `_RLT`.
- Strict on-demand single-texture decoding for UI preview (no cross-pack/cross-FID/PNG fallback).
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
import struct
from typing import Any, Callable

try:
    import zstandard as _zstd
except ImportError:
    _zstd = None  # type: ignore[assignment]

try:
    from PIL import Image as _PILImage
except ImportError:
    _PILImage = None  # type: ignore[assignment]

try:
    import texture2ddecoder as _texdec
except ImportError:
    _texdec = None  # type: ignore[assignment]

CHOICE_A = "A"
CHOICE_B = "B"
CHOICE_BASE = "BASE"
VALID_CHOICES = frozenset({CHOICE_A, CHOICE_B, CHOICE_BASE})

TARGET_BNTX_ENTRY = "timg/__Combined.bntx"

FACE_ARC_CANONICAL_NAMES: dict[str, str] = {
    "face.arc.zst": "Face.arc.zst",
    "face0.arc.zst": "Face0.arc.zst",
    "face1.arc.zst": "Face1.arc.zst",
    "face2.arc.zst": "Face2.arc.zst",
    "face3.arc.zst": "Face3.arc.zst",
}

FACE_ARC_CANONICAL_RELS: tuple[str, ...] = (
    "Layout/Textures/Face.arc.zst",
    "Layout/Textures/Face0.arc.zst",
    "Layout/Textures/Face1.arc.zst",
    "Layout/Textures/Face2.arc.zst",
    "Layout/Textures/Face3.arc.zst",
)

# Distinct UI / table status markers (GOAL Section 2)
FACE_INHERIT_VANILLA_DISPLAY = "（该侧未提供包，沿用原版）"
FACE_ABSENT_VANILLA_DISPLAY = "（原版不存在）"
FACE_ABSENT_SIDE_DISPLAY = "（不存在）"
FACE_DELETED_DISPLAY = "（已删除）"
FACE_DROP_ADDED_DISPLAY = "（不保留新增）"
FACE_UNDECODABLE_DISPLAY = "（无法解码）"

# BNTX surface format high byte -> (label, block_w, block_h, bytes_per_block, decoder_kind)
_BNTX_FORMAT_TABLE: dict[int, tuple[str, int, int, int, str]] = {
    0x0B: ("RGBA8", 1, 1, 4, "rgba8"),
    0x1A: ("BC1", 4, 4, 8, "bc1"),
    0x1B: ("BC2", 4, 4, 16, "bc2"),
    0x1C: ("BC3", 4, 4, 16, "bc3"),
    0x1D: ("BC4", 4, 4, 8, "bc4"),
    0x1E: ("BC5", 4, 4, 16, "bc5"),
    0x20: ("BC7", 4, 4, 16, "bc7"),
    0x2D: ("ASTC_4x4", 4, 4, 16, "astc"),
    0x2E: ("ASTC_5x4", 5, 4, 16, "astc"),
    0x2F: ("ASTC_5x5", 5, 5, 16, "astc"),
    0x30: ("ASTC_6x5", 6, 5, 16, "astc"),
    0x31: ("ASTC_6x6", 6, 6, 16, "astc"),
    0x32: ("ASTC_8x5", 8, 5, 16, "astc"),
    0x33: ("ASTC_8x6", 8, 6, 16, "astc"),
    0x34: ("ASTC_8x8", 8, 8, 16, "astc"),
    0x35: ("ASTC_10x5", 10, 5, 16, "astc"),
    0x36: ("ASTC_10x6", 10, 6, 16, "astc"),
    0x37: ("ASTC_10x8", 10, 8, 16, "astc"),
    0x38: ("ASTC_10x10", 10, 10, 16, "astc"),
    0x39: ("ASTC_12x10", 12, 10, 16, "astc"),
    0x3A: ("ASTC_12x12", 12, 12, 16, "astc"),
}

_CHANNEL_MAP = {0: "0", 1: "1", 2: "R", 3: "G", 4: "B", 5: "A"}
_DIM_LABELS = {1: "1D", 2: "2D", 3: "3D"}
_TEX_DIM_LABELS = {
    0: "1D",
    1: "2D",
    2: "3D",
    3: "Cube",
    4: "1DArray",
    5: "2DArray",
    6: "2DMS",
    7: "2DMSArray",
    8: "CubeArray",
}

MAX_TEX_DIM = 16384
MAX_TEX_DEPTH = 2048
MAX_TEX_ARRAY = 2048
MAX_TEX_MIPS = 16
MAX_TEX_ALIGNMENT = 65536
MAX_DECODE_PIXELS = 4096 * 4096


class _AbsentType:
    """Dedicated sentinel distinguishing missing textures/entries from empty data."""

    def __repr__(self) -> str:
        return "<ABSENT>"


_ABSENT = _AbsentType()


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------

class FaceBlockError(ValueError):
    """Raised when a Face*.arc.zst input or merge operation cannot be performed safely."""

    def __init__(
        self,
        reason: str,
        *,
        source_label: str = "",
        rel_path: str = "",
        sarc_entry: str = "",
        texture_name: str = "",
        detail: str = "",
    ) -> None:
        super().__init__(reason)
        self.reason = reason
        self.source_label = source_label
        self.rel_path = rel_path
        self.sarc_entry = sarc_entry
        self.texture_name = texture_name
        self.detail = detail


class FaceUnresolvedConflictError(ValueError):
    """Raised during export when a face texture conflict lacks a valid choice."""


class FaceReadbackError(ValueError):
    """Raised when staged Face*.arc.zst disk readback does not match the merged plan."""


# ---------------------------------------------------------------------------
# Path, Conflict ID & Formatting Helpers
# ---------------------------------------------------------------------------

def is_face_arc_rel_path(rel_posix: str) -> bool:
    """Return True strictly for `Layout/Textures/Face{,0,1,2,3}.arc.zst` (case-insensitive)."""
    parts = Path(rel_posix).parts
    return (
        len(parts) == 3
        and parts[0].lower() == "layout"
        and parts[1].lower() == "textures"
        and parts[2].lower() in FACE_ARC_CANONICAL_NAMES
    )


def canonical_face_arc_rel(rel_posix: str) -> str:
    """Normalize a matching face archive path to `Layout/Textures/Face{,0,1,2,3}.arc.zst`."""
    parts = Path(rel_posix).parts
    if len(parts) == 3 and parts[0].lower() == "layout" and parts[1].lower() == "textures":
        cname = FACE_ARC_CANONICAL_NAMES.get(parts[2].lower())
        if cname is not None:
            return f"Layout/Textures/{cname}"
    return rel_posix


def face_pack_stem(rel_posix: str) -> str:
    """Return short pack stem like `Face`, `Face0`, `Face1`, `Face2`, `Face3`."""
    name = Path(canonical_face_arc_rel(rel_posix)).name
    if name.endswith(".arc.zst"):
        return name[: -len(".arc.zst")]
    return Path(name).stem


def make_face_conflict_id(
    rel_path: str,
    sarc_entry: str,
    raw_texture_name: str,
) -> str:
    """Canonical conflict ID matching `mod_merge.make_conflict_id(rel_path, 'Face', sarc_entry, raw_name, 'texture')`."""
    return json.dumps(
        [rel_path, "Face", sarc_entry, raw_texture_name, "texture"],
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _allowed_bntx_format_types(fmt_hi: int) -> frozenset[int]:
    if fmt_hi == 0x0B:  # RGBA8
        return frozenset({0x01, 0x02, 0x03, 0x04, 0x06})
    if fmt_hi in (0x1D, 0x1E):  # BC4, BC5
        return frozenset({0x01, 0x02})
    if fmt_hi in _BNTX_FORMAT_TABLE:  # BC1/2/3/7 & ASTC_*
        return frozenset({0x01, 0x06})
    return frozenset()


def format_bntx_format(fmt: int) -> tuple[str, int, int, int, str]:
    if (fmt >> 16) != 0:
        return f"0x{fmt:08X}", 4, 4, 16, "unknown"
    fmt_hi = (fmt >> 8) & 0xFF
    fmt_lo = fmt & 0xFF
    entry = _BNTX_FORMAT_TABLE.get(fmt_hi)
    if entry is not None and fmt_lo in _allowed_bntx_format_types(fmt_hi):
        base_name, blk_w, blk_h, bpp, kind = entry
        if fmt_lo == 0x06:
            suffix = "_SRGB"
        elif fmt_lo == 0x01:
            suffix = "_UNORM"
        elif fmt_lo == 0x02:
            suffix = "_SNORM"
        elif fmt_lo == 0x03:
            suffix = "_UINT"
        elif fmt_lo == 0x04:
            suffix = "_SINT"
        else:
            suffix = f"_0x{fmt_lo:02X}"
        return f"{base_name}{suffix}", blk_w, blk_h, bpp, kind
    return f"0x{fmt:04X}", 4, 4, 16, "unknown"


def format_comp_sel(comp_sel: int) -> str:
    chans = [
        _CHANNEL_MAP.get((comp_sel >> (8 * i)) & 0xFF, f"0x{(comp_sel >> (8 * i)) & 0xFF:02X}")
        for i in range(4)
    ]
    return "".join(chans)


def can_decode_face_textures() -> bool:
    return _zstd is not None and _PILImage is not None and _texdec is not None


def missing_face_decode_deps() -> list[str]:
    missing: list[str] = []
    if _zstd is None:
        missing.append("zstandard")
    if _PILImage is None:
        missing.append("pillow")
    if _texdec is None:
        missing.append("texture2ddecoder")
    return missing


# ---------------------------------------------------------------------------
# Data Models (lightweight summaries vs transient parsed records)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class FaceTextureSummary:
    """Memory-light immutable summary of one texture on one side (never holds pixel blobs)."""

    state: str  # "present" | "inherited_vanilla" | "absent_vanilla" | "absent_side" | "deleted"
    name: str = ""
    width: int = 0
    height: int = 0
    depth: int = 0
    array_len: int = 0
    dim: int = 0
    tex_dim: int = 0
    fmt: int = 0
    fmt_name: str = ""
    comp_sel: int = 0
    comp_sel_str: str = ""
    tile_mode: int = 0
    swizzle: int = 0
    mip_cnt: int = 0
    multisample: int = 0
    blk_height_log2: int = 0
    flags: int = 0
    access_flags: int = 0
    alignment: int = 0
    image_size: int = 0
    rel_mips: tuple[int, ...] = ()
    data_len: int = 0
    data_sha256: str = ""
    attr_sha256: str = ""
    nx_magic: str = ""
    extra_brti_len: int = 0
    extra_brti_sha256: str = ""

    @property
    def has_texture(self) -> bool:
        return self.state in ("present", "inherited_vanilla") and bool(self.data_sha256)

    def short_display(self) -> str:
        if self.state == "absent_vanilla":
            return FACE_ABSENT_VANILLA_DISPLAY
        if self.state == "absent_side":
            return FACE_ABSENT_SIDE_DISPLAY
        if self.state == "deleted":
            return FACE_DELETED_DISPLAY
        prefix = "沿用原版 · " if self.state == "inherited_vanilla" else ""
        return (
            f"{prefix}{self.width}×{self.height} {self.fmt_name} "
            f"mip={self.mip_cnt} ({self.data_sha256[:8]}/{self.attr_sha256[:6]})"
        )

    def full_display(self) -> str:
        if self.state == "absent_vanilla":
            return FACE_ABSENT_VANILLA_DISPLAY
        if self.state == "absent_side":
            return FACE_ABSENT_SIDE_DISPLAY
        if self.state == "deleted":
            return FACE_DELETED_DISPLAY
        lines = []
        if self.state == "inherited_vanilla":
            lines.append(FACE_INHERIT_VANILLA_DISPLAY)
        dim_lbl = _DIM_LABELS.get(self.dim, str(self.dim))
        tdim_lbl = _TEX_DIM_LABELS.get(self.tex_dim, str(self.tex_dim))
        lines.append(
            f"{self.width}×{self.height}×{self.depth} | 格式={self.fmt_name}(0x{self.fmt:04X}) | "
            f"通道={self.comp_sel_str}(0x{self.comp_sel:08X}) | 类型={dim_lbl}/{tdim_lbl} | 层数={self.array_len}"
        )
        lines.append(
            f"mip={self.mip_cnt} rel_mips={list(self.rel_mips)} | tile={self.tile_mode} swizzle={self.swizzle} "
            f"bh_log2={self.blk_height_log2} ms={self.multisample} align={self.alignment} flags=0x{self.flags:02X} "
            f"access=0x{self.access_flags:X} target={self.nx_magic}"
        )
        lines.append(
            f"数据长度={self.data_len} B | 数据SHA-256={self.data_sha256} | 属性SHA-256={self.attr_sha256}"
        )
        if self.extra_brti_len:
            lines.append(f"附加BRTI数据={self.extra_brti_len} B (SHA-256={self.extra_brti_sha256})")
        return "\n".join(lines)


@dataclass(frozen=True)
class ParsedTexture:
    """Strictly validated BNTX texture entry with separated semantic attributes & raw data."""

    index: int
    name: str
    flags: int
    dim: int
    tile_mode: int
    swizzle: int
    mip_cnt: int
    multisample: int
    fmt: int
    fmt_name: str
    access_flags: int
    width: int
    height: int
    depth: int
    array_len: int
    blk_height_log2: int
    image_size: int
    alignment: int
    comp_sel: int
    tex_dim: int
    mip_rel: int
    tex_rel: int
    view_rel: int
    rel_mips: tuple[int, ...]
    brti_canonical: bytes
    semantic_brti_bytes: bytes
    extra_brti_tail: bytes
    data: bytes
    data_sha256: str
    attr_sha256: str
    nx_magic: bytes

    @property
    def semantic_attr_key(self) -> tuple[Any, ...]:
        return (
            self.flags,
            self.dim,
            self.tile_mode,
            self.swizzle,
            self.mip_cnt,
            self.multisample,
            self.fmt,
            self.access_flags,
            self.width,
            self.height,
            self.depth,
            self.array_len,
            self.blk_height_log2,
            self.image_size,
            self.alignment,
            self.comp_sel,
            self.tex_dim,
            self.mip_rel,
            self.tex_rel,
            self.view_rel,
            self.rel_mips,
            self.semantic_brti_bytes,
            self.extra_brti_tail,
        )

    def to_summary(self, *, state: str = "present") -> FaceTextureSummary:
        return FaceTextureSummary(
            state=state,
            name=self.name,
            width=self.width,
            height=self.height,
            depth=self.depth,
            array_len=self.array_len,
            dim=self.dim,
            tex_dim=self.tex_dim,
            fmt=self.fmt,
            fmt_name=self.fmt_name,
            comp_sel=self.comp_sel,
            comp_sel_str=format_comp_sel(self.comp_sel),
            tile_mode=self.tile_mode,
            swizzle=self.swizzle,
            mip_cnt=self.mip_cnt,
            multisample=self.multisample,
            blk_height_log2=self.blk_height_log2,
            flags=self.flags,
            access_flags=self.access_flags,
            alignment=self.alignment,
            image_size=self.image_size,
            rel_mips=self.rel_mips,
            data_len=len(self.data),
            data_sha256=self.data_sha256,
            attr_sha256=self.attr_sha256,
            nx_magic=self.nx_magic.decode("ascii", "replace"),
            extra_brti_len=len(self.extra_brti_tail),
            extra_brti_sha256=hashlib.sha256(self.extra_brti_tail).hexdigest() if self.extra_brti_tail else "",
        )


@dataclass
class ParsedBntx:
    """Strictly validated BNTX container."""

    version: int
    bom: int
    align_log: int
    target_addr: int
    flag: int
    nx_magic: bytes
    container_name: str
    mem_pool_off: int
    prefix_header: bytes
    textures: list[ParsedTexture]
    texture_by_name: dict[str, ParsedTexture]
    texture_order: tuple[str, ...]
    resdic_node_count: int
    resdic_lookup_hits: int
    rlt_section_count: int
    rlt_canonical: bool
    str_count: int = 0
    str_pool_strings: tuple[str, ...] = ()

    @property
    def container_sig(self) -> tuple[Any, ...]:
        return (
            self.version,
            self.bom,
            self.align_log,
            self.target_addr,
            self.flag,
            self.nx_magic,
            self.container_name,
            self.mem_pool_off,
            self.prefix_header,
        )


@dataclass
class ParsedFaceArc:
    """Strictly validated `Face*.arc.zst` archive."""

    sarc_version: int
    sarc_hash_key: int
    sarc_align: int
    sarc_entries: dict[str, bytes]
    sarc_order: tuple[str, ...]
    other_entries: dict[str, bytes]
    bntx: ParsedBntx


@dataclass(frozen=True)
class ExpectedTexture:
    """Expected semantic texture state for independent readback verification (zero pixel blobs)."""

    name: str
    data_len: int
    data_sha256: str
    attr_sha256: str
    semantic_attr_key: tuple[Any, ...]


@dataclass(frozen=True)
class ExpectedFaceArc:
    """Expected semantic archive state for independent disk readback verification."""

    other_entries_digests: dict[str, tuple[int, str]]
    bntx_container_sig: tuple[Any, ...]
    texture_order: tuple[str, ...]
    textures: dict[str, ExpectedTexture]
    expected_str_count: int | None = None
    expected_str_set: frozenset[str] | None = None


@dataclass
class FaceEntryRecord:
    """Single preview / conflict / blocker record produced by face archive analysis (memory-light)."""

    kind: str  # "auto" | "conflict" | "blocker"
    sarc_entry: str
    texture_name: str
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
    base_summary: FaceTextureSummary | None = None
    a_summary: FaceTextureSummary | None = None
    b_summary: FaceTextureSummary | None = None
    diff_attrs: tuple[str, ...] = ()
    sort_key: tuple[Any, ...] = field(default_factory=tuple)


@dataclass
class FaceAnalysisResult:
    """Analysis result for a single `Layout/Textures/Face*.arc.zst` file."""

    rel_path: str
    in_vanilla: bool
    in_a: bool
    in_b: bool
    unchanged: bool
    strategy: str  # "skip_unchanged" | "copy_a" | "copy_b" | "copy_same" | "merge_face" | "blocked"
    records: list[FaceEntryRecord] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    vanilla_tex_count: int = 0
    a_tex_count: int = 0
    b_tex_count: int = 0


@dataclass
class FaceBuildResult:
    """Built Face*.arc.zst payload + independent expected manifest for disk readback."""

    rel_path: str
    omitted: bool
    zst_bytes: bytes | None
    used_source_fast_path: str | None  # None | "A" | "B"
    expected_arc: ExpectedFaceArc
    texture_count: int
    is_new_file: bool = False


# ---------------------------------------------------------------------------
# Strict Zstd / SARC / ResDic / BNTX / RLT Parsing & Validation
# ---------------------------------------------------------------------------

def _hash_sarc_name(name: str, key: int = 0x65) -> int:
    h = 0
    for b in name.encode("utf-8"):
        h = (h * key + b) & 0xFFFFFFFF
    return h


def _resdic_bit(key: bytes, ref_bit: int) -> int:
    if ref_bit < 0:
        return 0
    byte_idx = ref_bit >> 3
    if byte_idx >= len(key):
        return 0
    return (key[len(key) - 1 - byte_idx] >> (ref_bit & 7)) & 1


def _build_resdic_nodes(keys: list[bytes]) -> list[tuple[int, int, int, bytes]]:
    """Build standard Nintendo `nn::util::ResDic` Patricia trie nodes for unique UTF-8 keys."""
    nodes: list[list[Any]] = [[-1, 0, 0, b""]]
    if not keys:
        return [(-1, 0, 0, b"")]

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
        if diff_bit >= max_bits:
            raise ValueError(f"Cannot distinguish ResDic keys {key!r} and {existing!r}")
        nodes[idx][0] = diff_bit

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

    return [(int(n[0]), int(n[1]), int(n[2]), bytes(n[3])) for n in nodes]


def _decompress_zstd_strict(raw_zst: bytes, *, rel_path: str, side_label: str) -> bytes:
    """Decompress a single complete Zstd frame and reject truncated frames or trailing garbage."""
    if _zstd is None:
        raise FaceBlockError(
            f"缺少 zstandard 依赖，无法解析 {side_label} 的 {rel_path}",
            source_label=side_label,
            rel_path=rel_path,
        )
    if not raw_zst:
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} 文件为空，不是有效的 Zstd 压缩数据",
            source_label=side_label,
            rel_path=rel_path,
        )
    if len(raw_zst) < 4 or raw_zst[:4] != b"\x28\xb5\x2f\xfd":
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} 缺少有效 Zstd 魔数",
            source_label=side_label,
            rel_path=rel_path,
        )
    try:
        dobj = _zstd.ZstdDecompressor().decompressobj()
        raw = dobj.decompress(raw_zst)
        tail = dobj.flush()
        if tail:
            raw += tail
    except Exception as exc:
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} Zstd 解压失败：{exc}",
            source_label=side_label,
            rel_path=rel_path,
        ) from exc
    if not dobj.eof:
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} Zstd 压缩帧不完整或已被截断",
            source_label=side_label,
            rel_path=rel_path,
        )
    if dobj.unused_data:
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} Zstd 压缩帧末尾存在多余未消费数据（{len(dobj.unused_data)} B）",
            source_label=side_label,
            rel_path=rel_path,
        )
    return raw


def _validate_sarc_entry_name(name: str, *, rel_path: str, side_label: str, idx: int) -> None:
    if not name:
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} SARC 条目 #{idx} 名称为空",
            source_label=side_label,
            rel_path=rel_path,
        )
    if "\x00" in name or "\\" in name or name.startswith("/"):
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} SARC 条目 #{idx} 包含非法路径字符：{name!r}",
            source_label=side_label,
            rel_path=rel_path,
            sarc_entry=name,
        )
    segs = name.split("/")
    if any(seg in ("", ".", "..") for seg in segs):
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} SARC 条目 #{idx} 包含非法路径段：{name!r}",
            source_label=side_label,
            rel_path=rel_path,
            sarc_entry=name,
        )


def parse_sarc_strict(
    raw: bytes,
    *,
    rel_path: str,
    side_label: str,
) -> tuple[dict[str, bytes], tuple[str, ...], int, int, int]:
    """Strictly validate and parse an uncompressed SARC archive.

    Returns `(entries, entry_order, sarc_version, hash_key, sarc_align)`.
    """
    if len(raw) < 0x20 or raw[:4] != b"SARC":
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} 不是有效的 SARC 容器（头部魔数或长度异常）",
            source_label=side_label,
            rel_path=rel_path,
        )
    hdr_len, bom, file_size, data_off, sarc_ver = struct.unpack_from("<HHIII", raw, 4)
    if hdr_len != 0x14 or bom != 0xFEFF:
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} 不支持的 SARC 头长度(0x{hdr_len:X})或字节序(0x{bom:X})",
            source_label=side_label,
            rel_path=rel_path,
        )
    if file_size != len(raw):
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} SARC 声明长度({file_size})与实际解压长度({len(raw)})不一致",
            source_label=side_label,
            rel_path=rel_path,
        )
    if data_off < 0x28 or data_off > file_size:
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} SARC data_off(0x{data_off:X}) 越界",
            source_label=side_label,
            rel_path=rel_path,
        )

    sfat_off = 0x14
    if raw[sfat_off : sfat_off + 4] != b"SFAT":
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} SARC 缺少 SFAT 节",
            source_label=side_label,
            rel_path=rel_path,
        )
    sfat_hdr, node_cnt, hash_key = struct.unpack_from("<HHI", raw, sfat_off + 4)
    if sfat_hdr != 0x0C:
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} 不支持的 SFAT 头长度(0x{sfat_hdr:X})",
            source_label=side_label,
            rel_path=rel_path,
        )
    if hash_key != 0x65:
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} 不支持的 SARC 哈希乘子(0x{hash_key:X})",
            source_label=side_label,
            rel_path=rel_path,
        )
    nodes_off = sfat_off + sfat_hdr
    sfnt_off = nodes_off + node_cnt * 16
    if sfnt_off + 8 > data_off or raw[sfnt_off : sfnt_off + 4] != b"SFNT":
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} SARC 缺少有效 SFNT 节或节点表越界",
            source_label=side_label,
            rel_path=rel_path,
        )
    sfnt_hdr = struct.unpack_from("<H", raw, sfnt_off + 4)[0]
    if sfnt_hdr != 0x08:
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} 不支持的 SFNT 头长度(0x{sfnt_hdr:X})",
            source_label=side_label,
            rel_path=rel_path,
        )
    str_base = sfnt_off + sfnt_hdr
    if str_base > data_off:
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} SFNT 字符串区超出 data_off",
            source_label=side_label,
            rel_path=rel_path,
        )

    entries: dict[str, bytes] = {}
    order: list[str] = []
    prev_hash = -1
    for i in range(node_cnt):
        nh, attr, start, end = struct.unpack_from("<IIII", raw, nodes_off + i * 16)
        if not (attr & 0x01000000):
            raise FaceBlockError(
                f"{side_label} 的 {rel_path} SARC 节点 #{i} 缺少文件名表标志（仅哈希条目不支持安全合并）",
                source_label=side_label,
                rel_path=rel_path,
            )
        noff = str_base + (attr & 0xFFFF) * 4
        if noff >= data_off:
            raise FaceBlockError(
                f"{side_label} 的 {rel_path} SARC 节点 #{i} 名称偏移越界(0x{noff:X})",
                source_label=side_label,
                rel_path=rel_path,
            )
        nend = raw.find(b"\x00", noff, data_off)
        if nend < 0:
            raise FaceBlockError(
                f"{side_label} 的 {rel_path} SARC 节点 #{i} 名称缺少 NUL 终止符",
                source_label=side_label,
                rel_path=rel_path,
            )
        try:
            name = raw[noff:nend].decode("utf-8")
        except UnicodeDecodeError as exc:
            raise FaceBlockError(
                f"{side_label} 的 {rel_path} SARC 节点 #{i} 名称不是有效 UTF-8：{exc}",
                source_label=side_label,
                rel_path=rel_path,
            ) from exc
        _validate_sarc_entry_name(name, rel_path=rel_path, side_label=side_label, idx=i)
        expected_hash = _hash_sarc_name(name, hash_key)
        if nh != expected_hash:
            raise FaceBlockError(
                f"{side_label} 的 {rel_path} SARC 节点 #{i} ({name}) 名称哈希校验失败："
                f"文件=0x{nh:08X}，计算=0x{expected_hash:08X}",
                source_label=side_label,
                rel_path=rel_path,
                sarc_entry=name,
            )
        if nh < prev_hash:
            raise FaceBlockError(
                f"{side_label} 的 {rel_path} SARC SFAT 节点未按名称哈希有序排列（节点 #{i}：{name}）",
                source_label=side_label,
                rel_path=rel_path,
                sarc_entry=name,
            )
        prev_hash = nh
        if name in entries:
            raise FaceBlockError(
                f"{side_label} 的 {rel_path} SARC 包含重复内部路径：{name}",
                source_label=side_label,
                rel_path=rel_path,
                sarc_entry=name,
            )
        if start > end or data_off + end > file_size:
            raise FaceBlockError(
                f"{side_label} 的 {rel_path} SARC 条目 {name} 数据范围越界（{start}..{end}，data_off=0x{data_off:X}）",
                source_label=side_label,
                rel_path=rel_path,
                sarc_entry=name,
            )
        entries[name] = raw[data_off + start : data_off + end]
        order.append(name)

    sarc_align = 0x1000 if (data_off % 0x1000 == 0) else 0x100
    return entries, tuple(order), sarc_ver, hash_key, sarc_align


def _validate_str_pool_strict(
    bntx: bytes,
    str_data_start: int,
    str_data_end: int,
    decl_cnt: int,
    *,
    rel_path: str,
    side_label: str,
    sarc_entry: str,
) -> tuple[set[int], tuple[str, ...]]:
    """Walk the BNTX `_STR` pool strictly, verifying sentinel, record alignment, NUL termination, UTF-8, and count."""
    pool_len = str_data_end - str_data_start
    if decl_cnt < 1 or decl_cnt > (pool_len // 4):
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} [{sarc_entry}] _STR 声明字符串数量非法（count={decl_cnt}, pool={pool_len} B）",
            source_label=side_label,
            rel_path=rel_path,
            sarc_entry=sarc_entry,
        )
    valid_starts: set[int] = set()
    str_values: list[str] = []
    cur = str_data_start
    for rec_idx in range(decl_cnt + 1):
        if cur % 2 != 0:
            raise FaceBlockError(
                f"{side_label} 的 {rel_path} [{sarc_entry}] _STR 字符串记录 #{rec_idx} 未按 2 字节对齐（0x{cur:X}）",
                source_label=side_label,
                rel_path=rel_path,
                sarc_entry=sarc_entry,
            )
        if cur + 3 > str_data_end:
            raise FaceBlockError(
                f"{side_label} 的 {rel_path} [{sarc_entry}] _STR 字符串数量({decl_cnt})超出字符串池边界（记录 #{rec_idx}）",
                source_label=side_label,
                rel_path=rel_path,
                sarc_entry=sarc_entry,
            )
        slen = struct.unpack_from("<H", bntx, cur)[0]
        if rec_idx == 0 and slen != 0:
            raise FaceBlockError(
                f"{side_label} 的 {rel_path} [{sarc_entry}] _STR 首条哨兵空字符串长度非 0（len={slen}）",
                source_label=side_label,
                rel_path=rel_path,
                sarc_entry=sarc_entry,
            )
        if rec_idx > 0 and slen == 0:
            raise FaceBlockError(
                f"{side_label} 的 {rel_path} [{sarc_entry}] _STR 记录 #{rec_idx} 为非法空字符串"
                f"（可能因声明数量 {decl_cnt} 多于实际字符串数并将尾部对齐填充误计入，ptr=0x{cur:X}）",
                source_label=side_label,
                rel_path=rel_path,
                sarc_entry=sarc_entry,
            )
        s_start = cur + 2
        s_end = s_start + slen
        if s_end >= str_data_end:
            raise FaceBlockError(
                f"{side_label} 的 {rel_path} [{sarc_entry}] _STR 记录 #{rec_idx} 长度越界（ptr=0x{cur:X}, len={slen}）",
                source_label=side_label,
                rel_path=rel_path,
                sarc_entry=sarc_entry,
            )
        if bntx[s_end] != 0:
            raise FaceBlockError(
                f"{side_label} 的 {rel_path} [{sarc_entry}] _STR 记录 #{rec_idx} 缺少 NUL 终止符（ptr=0x{cur:X}）",
                source_label=side_label,
                rel_path=rel_path,
                sarc_entry=sarc_entry,
            )
        try:
            decoded_s = bntx[s_start:s_end].decode("utf-8")
        except UnicodeDecodeError as exc:
            raise FaceBlockError(
                f"{side_label} 的 {rel_path} [{sarc_entry}] _STR 记录 #{rec_idx} 不是有效 UTF-8：{exc}",
                source_label=side_label,
                rel_path=rel_path,
                sarc_entry=sarc_entry,
            ) from exc
        if rec_idx > 0:
            str_values.append(decoded_s)
        valid_starts.add(cur)
        cur = s_end + 1
        if cur % 2 != 0:
            if cur >= str_data_end or bntx[cur] != 0:
                raise FaceBlockError(
                    f"{side_label} 的 {rel_path} [{sarc_entry}] _STR 记录 #{rec_idx} 对齐填充异常（0x{cur:X}）",
                    source_label=side_label,
                    rel_path=rel_path,
                    sarc_entry=sarc_entry,
                )
            cur += 1

    if any(b != 0 for b in bntx[cur:str_data_end]):
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} [{sarc_entry}] _STR 字符串数量({decl_cnt})与实际池内容不符（末尾存在未计入的非零数据）",
            source_label=side_label,
            rel_path=rel_path,
            sarc_entry=sarc_entry,
        )
    return valid_starts, tuple(str_values)


def _read_bntx_string(
    bntx: bytes,
    ptr: int,
    str_data_start: int,
    str_data_end: int,
    *,
    rel_path: str,
    side_label: str,
    sarc_entry: str,
    what: str,
    valid_str_starts: set[int] | None = None,
) -> tuple[str, bytes]:
    if ptr < str_data_start or ptr + 3 > str_data_end:
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} [{sarc_entry}] {what} 字符串指针越界（0x{ptr:X}）",
            source_label=side_label,
            rel_path=rel_path,
            sarc_entry=sarc_entry,
        )
    if valid_str_starts is not None and ptr not in valid_str_starts:
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} [{sarc_entry}] {what} 字符串指针未指向合法 _STR 记录起点（0x{ptr:X}）",
            source_label=side_label,
            rel_path=rel_path,
            sarc_entry=sarc_entry,
        )
    slen = struct.unpack_from("<H", bntx, ptr)[0]
    s_start = ptr + 2
    s_end = s_start + slen
    if s_end >= str_data_end:
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} [{sarc_entry}] {what} 字符串长度越界（ptr=0x{ptr:X}, len={slen}）",
            source_label=side_label,
            rel_path=rel_path,
            sarc_entry=sarc_entry,
        )
    if bntx[s_end] != 0:
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} [{sarc_entry}] {what} 字符串缺少 NUL 终止符（ptr=0x{ptr:X}）",
            source_label=side_label,
            rel_path=rel_path,
            sarc_entry=sarc_entry,
        )
    raw_b = bntx[s_start:s_end]
    try:
        text = raw_b.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} [{sarc_entry}] {what} 不是有效 UTF-8：{exc}",
            source_label=side_label,
            rel_path=rel_path,
            sarc_entry=sarc_entry,
        ) from exc
    return text, raw_b


def _encode_base36_upper(n: int) -> bytes:
    chars = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    if n == 0:
        return b"0"
    out: list[str] = []
    cur = n
    while cur:
        out.append(chars[cur % 36])
        cur //= 36
    return "".join(reversed(out)).encode("ascii")


def _build_vanilla_placeholder_keys(raw_keys: list[bytes]) -> list[bytes] | None:
    """Construct the exact per-length base-36 placeholder keys observed in vanilla Switch 2 Face/Icon BNTX `_DIC`."""
    len_counters: dict[int, int] = {}
    out: list[bytes] = []
    for raw_k in raw_keys:
        length = len(raw_k)
        cnt = len_counters.get(length, 0)
        len_counters[length] = cnt + 1
        suffix = _encode_base36_upper(cnt)
        if length < 1 + len(suffix):
            return None
        out.append(b"a" + b"\x00" * (length - 1 - len(suffix)) + suffix)
    return out


def _validate_resdic_strict(
    bntx: bytes,
    dict_off: int,
    expected_names: list[str],
    str_data_start: int,
    str_data_end: int,
    data_blk_off: int,
    *,
    rel_path: str,
    side_label: str,
    sarc_entry: str,
    require_resdic_lookup: bool = False,
    valid_str_starts: set[int] | None = None,
) -> tuple[int, int]:
    """Validate BNTX `_DIC` structure, order correspondence, reachability, empty-key lookup, and key lookup.

    Accepts:
    - Standard UTF-8 `nn::util::ResDic` (100% `_resdic_bit` lookup hit across all `cnt` names), OR
    - When `require_resdic_lookup=False` (read-only inputs), exact vanilla placeholder-key ResDic layout
      (bit-for-bit match of every `(ref_bit, left, right)` node + 100% placeholder lookup hits).
    Rejects any broken links, swapped children, or unrecognized abnormal trees on ALL paths including
    single-side whole-pack reuse.
    """
    if dict_off < 0x40 or dict_off + 8 > data_blk_off:
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} [{sarc_entry}] _DIC 偏移越界（0x{dict_off:X}）",
            source_label=side_label,
            rel_path=rel_path,
            sarc_entry=sarc_entry,
        )
    if bntx[dict_off : dict_off + 4] != b"_DIC":
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} [{sarc_entry}] 缺少有效 _DIC 节魔数",
            source_label=side_label,
            rel_path=rel_path,
            sarc_entry=sarc_entry,
        )
    cnt = struct.unpack_from("<I", bntx, dict_off + 4)[0]
    if cnt != len(expected_names):
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} [{sarc_entry}] _DIC 条目数({cnt})与纹理数({len(expected_names)})不一致",
            source_label=side_label,
            rel_path=rel_path,
            sarc_entry=sarc_entry,
        )
    dict_end = dict_off + 8 + (cnt + 1) * 16
    if dict_end > data_blk_off:
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} [{sarc_entry}] _DIC 节点表超出数据块边界",
            source_label=side_label,
            rel_path=rel_path,
            sarc_entry=sarc_entry,
        )

    nodes: list[tuple[int, int, int, str, bytes]] = []
    for ni in range(cnt + 1):
        ref, left, right, nptr = struct.unpack_from("<iHHQ", bntx, dict_off + 8 + ni * 16)
        if left > cnt or right > cnt:
            raise FaceBlockError(
                f"{side_label} 的 {rel_path} [{sarc_entry}] _DIC 节点 #{ni} 子索引越界（L={left}, R={right}, cnt={cnt}）",
                source_label=side_label,
                rel_path=rel_path,
                sarc_entry=sarc_entry,
            )
        name_s, name_b = _read_bntx_string(
            bntx,
            nptr,
            str_data_start,
            str_data_end,
            rel_path=rel_path,
            side_label=side_label,
            sarc_entry=sarc_entry,
            what=f"_DIC 节点 #{ni}",
            valid_str_starts=valid_str_starts,
        )
        nodes.append((ref, left, right, name_s, name_b))

    root_ref, root_left, root_right, root_name, _ = nodes[0]
    if root_ref != -1 or root_name != "":
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} [{sarc_entry}] _DIC 哨兵根节点异常（ref={root_ref}, name={root_name!r}）",
            source_label=side_label,
            rel_path=rel_path,
            sarc_entry=sarc_entry,
        )
    if root_right != 0:
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} [{sarc_entry}] _DIC 哨兵根节点右索引非 0（R={root_right}）",
            source_label=side_label,
            rel_path=rel_path,
            sarc_entry=sarc_entry,
        )
    if cnt == 0:
        if root_left != 0:
            raise FaceBlockError(
                f"{side_label} 的 {rel_path} [{sarc_entry}] 空 _DIC 哨兵根节点左索引非 0（L={root_left}）",
                source_label=side_label,
                rel_path=rel_path,
                sarc_entry=sarc_entry,
            )
        return 0, 0

    if root_left == 0:
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} [{sarc_entry}] 非空 _DIC 哨兵根节点左索引指向 0",
            source_label=side_label,
            rel_path=rel_path,
            sarc_entry=sarc_entry,
        )

    for ni in range(1, cnt + 1):
        ref, _l, _r, nname, _nb = nodes[ni]
        if ref < 0:
            raise FaceBlockError(
                f"{side_label} 的 {rel_path} [{sarc_entry}] _DIC 节点 #{ni} ({nname}) ref_bit 为负({ref})",
                source_label=side_label,
                rel_path=rel_path,
                sarc_entry=sarc_entry,
                texture_name=nname,
            )
        if nname != expected_names[ni - 1]:
            raise FaceBlockError(
                f"{side_label} 的 {rel_path} [{sarc_entry}] _DIC 节点 #{ni} 名称({nname!r})与纹理表第 {ni - 1} 项({expected_names[ni - 1]!r})不一致",
                source_label=side_label,
                rel_path=rel_path,
                sarc_entry=sarc_entry,
                texture_name=expected_names[ni - 1],
            )

    # Full DFS reachability & termination validation (strictly increasing ref_bit down edges)
    reached_leaves: set[int] = set()
    visited_internal: set[int] = set()
    active_path: set[int] = set()
    dfs_frames: list[tuple[int, int, int]] = [(root_left, root_ref, 0)]
    while dfs_frames:
        u, parent_ref, phase = dfs_frames.pop()
        ref, left, right, _ns, _nb = nodes[u]
        if phase == 0:
            if ref <= parent_ref:
                reached_leaves.add(u)
                continue
            if u in active_path:
                raise FaceBlockError(
                    f"{side_label} 的 {rel_path} [{sarc_entry}] _DIC 树存在环路（节点 #{u}）",
                    source_label=side_label,
                    rel_path=rel_path,
                    sarc_entry=sarc_entry,
                )
            if u in visited_internal:
                raise FaceBlockError(
                    f"{side_label} 的 {rel_path} [{sarc_entry}] _DIC 树存在非法共享内部节点（节点 #{u}）",
                    source_label=side_label,
                    rel_path=rel_path,
                    sarc_entry=sarc_entry,
                )
            visited_internal.add(u)
            active_path.add(u)
            dfs_frames.append((u, parent_ref, 1))
            dfs_frames.append((right, ref, 0))
            dfs_frames.append((left, ref, 0))
        else:
            active_path.discard(u)

    missing_nodes = set(range(cnt + 1)) - reached_leaves
    if missing_nodes:
        sample = sorted(missing_nodes)[:5]
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} [{sarc_entry}] _DIC 树存在不可达节点：{sample}",
            source_label=side_label,
            rel_path=rel_path,
            sarc_entry=sarc_entry,
        )

    # Mandatory empty-key lookup: must always land on sentinel node 0
    cur_empty = root_left
    prev_empty = 0
    steps_empty = 0
    while nodes[cur_empty][0] > nodes[prev_empty][0]:
        steps_empty += 1
        if steps_empty > cnt + 2:
            raise FaceBlockError(
                f"{side_label} 的 {rel_path} [{sarc_entry}] _DIC 空键查找未能在有限步内终止",
                source_label=side_label,
                rel_path=rel_path,
                sarc_entry=sarc_entry,
            )
        prev_empty = cur_empty
        cur_empty = nodes[cur_empty][1]
    if cur_empty != 0:
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} [{sarc_entry}] _DIC 按名查找失败（空键错链：应返回哨兵节点 #0，实际落入节点 #{cur_empty}）",
            source_label=side_label,
            rel_path=rel_path,
            sarc_entry=sarc_entry,
        )

    # Evaluate standard UTF-8 `_resdic_bit` lookup across all `cnt` entries
    hits = 0
    first_miss: tuple[int, int] | None = None
    for idx in range(1, cnt + 1):
        tgt = nodes[idx][4]
        cur = root_left
        prev = 0
        steps = 0
        while nodes[cur][0] > nodes[prev][0]:
            steps += 1
            if steps > cnt + 2:
                raise FaceBlockError(
                    f"{side_label} 的 {rel_path} [{sarc_entry}] _DIC 查找未能在有限步内终止（纹理 {nodes[idx][3]}）",
                    source_label=side_label,
                    rel_path=rel_path,
                    sarc_entry=sarc_entry,
                    texture_name=nodes[idx][3],
                )
            prev = cur
            cur = nodes[cur][2] if _resdic_bit(tgt, nodes[cur][0]) else nodes[cur][1]
        if cur == idx:
            hits += 1
        elif first_miss is None:
            first_miss = (idx, cur)

    if hits == cnt:
        return cnt, hits

    if not require_resdic_lookup:
        # Check exact match against the verified vanilla per-length base-36 placeholder ResDic layout
        raw_keys = [nodes[idx][4] for idx in range(1, cnt + 1)]
        placeholder_keys = _build_vanilla_placeholder_keys(raw_keys)
        if placeholder_keys is not None:
            expected_van_nodes = [
                (ref, left, right)
                for ref, left, right, _k in _build_resdic_nodes(placeholder_keys)
            ]
            actual_nodes = [(n[0], n[1], n[2]) for n in nodes]
            if actual_nodes == expected_van_nodes:
                ph_hits = 0
                for idx, pkey in enumerate(placeholder_keys, start=1):
                    cur = root_left
                    prev = 0
                    while nodes[cur][0] > nodes[prev][0]:
                        prev = cur
                        cur = nodes[cur][2] if _resdic_bit(pkey, nodes[cur][0]) else nodes[cur][1]
                    if cur == idx:
                        ph_hits += 1
                if ph_hits == cnt:
                    return cnt, hits

    assert first_miss is not None
    miss_idx, landed = first_miss
    raise FaceBlockError(
        f"{side_label} 的 {rel_path} [{sarc_entry}] _DIC 按名查找失败（命中 {hits}/{cnt}，且不匹配已知原版字典结构）："
        f"纹理 {nodes[miss_idx][3]!r}（索引 {miss_idx}）错误落入节点 #{landed}（{nodes[landed][3]!r}）",
        source_label=side_label,
        rel_path=rel_path,
        sarc_entry=sarc_entry,
        texture_name=nodes[miss_idx][3],
    )


def _validate_rlt_strict(
    bntx: bytes,
    rlt_off: int,
    data_blk_off: int,
    brtd_sz: int,
    info_ptrs_off: int,
    dict_off: int,
    mem_pool_off: int,
    tex_cnt: int,
    brti_infos: list[tuple[int, int, int, int, int]],
    *,
    rel_path: str,
    side_label: str,
    sarc_entry: str,
    is_legacy_ma_bntx: bool = False,
    require_canonical_rlt: bool = False,
) -> tuple[int, bool]:
    """Strictly validate BNTX `_RLT` relocation table boundaries, entry ranges, and layout consistency.

    `brti_infos`: list of `(bo, mip_rel, mip_cnt, tex_rel, view_rel)`.
    Returns `(sec_cnt, is_canonical_two_section)`.
    """
    file_size = len(bntx)
    if rlt_off < data_blk_off + 0x10 or rlt_off + 0x10 > file_size:
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} [{sarc_entry}] _RLT 偏移越界（0x{rlt_off:X}）",
            source_label=side_label,
            rel_path=rel_path,
            sarc_entry=sarc_entry,
        )
    rlt_magic, rlt_self, sec_cnt = struct.unpack_from("<4sII", bntx, rlt_off)
    if rlt_magic != b"_RLT" or rlt_self != rlt_off or sec_cnt != 2:
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} [{sarc_entry}] _RLT 头部无效或不支持的节数（magic={rlt_magic!r}, self=0x{rlt_self:X}, secs={sec_cnt}）",
            source_label=side_label,
            rel_path=rel_path,
            sarc_entry=sarc_entry,
        )
    sec_hdr_end = rlt_off + 0x10 + sec_cnt * 24
    if sec_hdr_end > file_size:
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} [{sarc_entry}] _RLT 节头表超出文件边界",
            source_label=side_label,
            rel_path=rel_path,
            sarc_entry=sarc_entry,
        )

    sections: list[tuple[int, int, int, int, int]] = []
    for si in range(sec_cnt):
        base_ptr, sec_off, sec_sz, eidx, ecnt = struct.unpack_from("<QIIII", bntx, rlt_off + 0x10 + si * 24)
        if base_ptr != 0:
            raise FaceBlockError(
                f"{side_label} 的 {rel_path} [{sarc_entry}] _RLT 节 #{si} 非零运行时基址（0x{base_ptr:X}）",
                source_label=side_label,
                rel_path=rel_path,
                sarc_entry=sarc_entry,
            )
        if sec_sz == 0 or sec_off + sec_sz > rlt_off:
            raise FaceBlockError(
                f"{side_label} 的 {rel_path} [{sarc_entry}] _RLT 节 #{si} 范围非法（off=0x{sec_off:X}, sz=0x{sec_sz:X}, rlt=0x{rlt_off:X}）",
                source_label=side_label,
                rel_path=rel_path,
                sarc_entry=sarc_entry,
            )
        sections.append((base_ptr, sec_off, sec_sz, eidx, ecnt))

    _bp0, sec0_off, sec0_sz, eidx0, ecnt0 = sections[0]
    _bp1, sec1_off, sec1_sz, eidx1, ecnt1 = sections[1]

    # Strict non-overlapping section boundary validation
    if sec0_off != 0 or sec0_sz > data_blk_off:
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} [{sarc_entry}] _RLT section 0 范围非法或与 section 1 重叠："
            f"sec0=(0x{sec0_off:X},0x{sec0_sz:X}), data_blk=0x{data_blk_off:X}",
            source_label=side_label,
            rel_path=rel_path,
            sarc_entry=sarc_entry,
        )
    if sec1_off != data_blk_off or sec1_sz < brtd_sz or sec1_off + sec1_sz > rlt_off:
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} [{sarc_entry}] _RLT section 1 范围非法："
            f"sec1=(0x{sec1_off:X},0x{sec1_sz:X}), data_blk=0x{data_blk_off:X}, brtd_sz=0x{brtd_sz:X}",
            source_label=side_label,
            rel_path=rel_path,
            sarc_entry=sarc_entry,
        )

    # Strict contiguous entry range validation with zero trailing garbage
    if eidx0 != 0 or eidx1 != ecnt0:
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} [{sarc_entry}] _RLT 条目索引范围不连续或重叠："
            f"sec0=({eidx0},+{ecnt0}), sec1=({eidx1},+{ecnt1})",
            source_label=side_label,
            rel_path=rel_path,
            sarc_entry=sarc_entry,
        )
    entries_end = sec_hdr_end + (ecnt0 + ecnt1) * 8
    if entries_end != file_size:
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} [{sarc_entry}] _RLT 重定位条目结束偏移(0x{entries_end:X})与文件大小(0x{file_size:X})不一致",
            source_label=side_label,
            rel_path=rel_path,
            sarc_entry=sarc_entry,
        )

    allow_legacy = is_legacy_ma_bntx and not require_canonical_rlt
    sec_relocs: list[set[int]] = [set() for _ in range(sec_cnt)]
    all_relocs: set[int] = set()
    for si, (_bp, soff, ssz, eidx, ecnt) in enumerate(sections):
        for ei in range(eidx, eidx + ecnt):
            pos, scnt, ocnt, pad = struct.unpack_from("<IHBB", bntx, sec_hdr_end + ei * 8)
            if scnt == 0 or ocnt == 0:
                raise FaceBlockError(
                    f"{side_label} 的 {rel_path} [{sarc_entry}] _RLT 节 #{si} 条目 #{ei} 存在空计数（scnt={scnt}, ocnt={ocnt}）",
                    source_label=side_label,
                    rel_path=rel_path,
                    sarc_entry=sarc_entry,
                )
            cur = pos
            for _s in range(scnt):
                for _o in range(ocnt):
                    if cur % 8 != 0 or cur + 8 > rlt_off:
                        raise FaceBlockError(
                            f"{side_label} 的 {rel_path} [{sarc_entry}] _RLT 节 #{si} 重定位位置越界或未对齐（0x{cur:X}）",
                            source_label=side_label,
                            rel_path=rel_path,
                            sarc_entry=sarc_entry,
                        )
                    if cur in all_relocs:
                        raise FaceBlockError(
                            f"{side_label} 的 {rel_path} [{sarc_entry}] _RLT 存在重复重定位指针（0x{cur:X}）",
                            source_label=side_label,
                            rel_path=rel_path,
                            sarc_entry=sarc_entry,
                        )
                    val = struct.unpack_from("<Q", bntx, cur)[0]
                    if val != 0:
                        in_sec = soff <= val < soff + ssz
                        is_legacy_0x30 = (allow_legacy and si == 0 and cur == 0x30 and val == data_blk_off)
                        if not in_sec and not is_legacy_0x30:
                            raise FaceBlockError(
                                f"{side_label} 的 {rel_path} [{sarc_entry}] _RLT 节 #{si} 指针 0x{cur:X} 目标 0x{val:X} "
                                f"不在节范围 [0x{soff:X}, 0x{soff + ssz:X}) 内",
                                source_label=side_label,
                                rel_path=rel_path,
                                sarc_entry=sarc_entry,
                            )
                    sec_relocs[si].add(cur)
                    all_relocs.add(cur)
                    cur += 8
                cur += pad * 8

    # Required section 0 pointers
    req_sec0: set[int] = {0x28, 0x38}
    for i in range(tex_cnt):
        req_sec0.add(info_ptrs_off + i * 8)
    for ni in range(tex_cnt + 1):
        req_sec0.add(dict_off + 8 + ni * 16 + 8)
    for bo, _mip_rel, _mip_cnt, _tex_rel, _view_rel in brti_infos:
        req_sec0.update((bo + 0x60, bo + 0x68, bo + 0x70, bo + 0x80, bo + 0x88))

    req_sec1: set[int] = set()
    for bo, mip_rel, mip_cnt, _tex_rel, _view_rel in brti_infos:
        for mi in range(mip_cnt):
            req_sec1.add(bo + mip_rel + mi * 8)

    missing_sec0 = req_sec0 - sec_relocs[0]
    if missing_sec0:
        sample = [hex(x) for x in sorted(missing_sec0)[:6]]
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} [{sarc_entry}] _RLT section 0 缺少必需重定位项：{sample}",
            source_label=side_label,
            rel_path=rel_path,
            sarc_entry=sarc_entry,
        )
    missing_sec1 = req_sec1 - sec_relocs[1]
    if missing_sec1:
        sample = [hex(x) for x in sorted(missing_sec1)[:6]]
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} [{sarc_entry}] _RLT section 1 缺少必需 mip 重定位项：{sample}",
            source_label=side_label,
            rel_path=rel_path,
            sarc_entry=sarc_entry,
        )

    # Cohesive layout check: EITHER complete canonical layout OR complete legacy merge_adapters layout (no mixed/corrupt!)
    has_0x30_in_sec0 = 0x30 in sec_relocs[0]
    has_0x30_in_sec1 = 0x30 in sec_relocs[1]
    has_0x40_in_sec0 = 0x40 in sec_relocs[0]

    if allow_legacy:
        # Legacy merge_adapters.build_bntx puts 0x30 in sec0, omits 0x40, sets sec0_sz == data_blk_off
        if not (has_0x30_in_sec0 and not has_0x30_in_sec1 and not has_0x40_in_sec0 and sec0_sz == data_blk_off):
            raise FaceBlockError(
                f"{side_label} 的 {rel_path} [{sarc_entry}] 历史构建器 BNTX 的 _RLT 布局混合异常"
                f"（0x30_sec0={has_0x30_in_sec0}, 0x30_sec1={has_0x30_in_sec1}, 0x40_sec0={has_0x40_in_sec0}）",
                source_label=side_label,
                rel_path=rel_path,
                sarc_entry=sarc_entry,
            )
        is_canonical = False
    else:
        if not (has_0x30_in_sec1 and not has_0x30_in_sec0):
            raise FaceBlockError(
                f"{side_label} 的 {rel_path} [{sarc_entry}] _RLT 的 data_blk_off(0x30) 必须位于 section 1",
                source_label=side_label,
                rel_path=rel_path,
                sarc_entry=sarc_entry,
            )
        if mem_pool_off != 0 and not has_0x40_in_sec0:
            raise FaceBlockError(
                f"{side_label} 的 {rel_path} [{sarc_entry}] _RLT section 0 缺少 mem_pool_off(0x40) 重定位项",
                source_label=side_label,
                rel_path=rel_path,
                sarc_entry=sarc_entry,
            )
        if mem_pool_off == 0 and has_0x40_in_sec0:
            raise FaceBlockError(
                f"{side_label} 的 {rel_path} [{sarc_entry}] _RLT section 0 包含空 mem_pool_off(0x40) 异常重定位项",
                source_label=side_label,
                rel_path=rel_path,
                sarc_entry=sarc_entry,
            )
        is_canonical = True

    if require_canonical_rlt and not is_canonical:
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} [{sarc_entry}] 重建 BNTX 的 _RLT 未满足标准双节重定位要求",
            source_label=side_label,
            rel_path=rel_path,
            sarc_entry=sarc_entry,
        )

    # Ensure there are no unexpected/unhandled relocations inside any BRTI or header
    expected_all = set(req_sec0) | set(req_sec1) | {0x30}
    if mem_pool_off != 0 and not allow_legacy:
        expected_all.add(0x40)
    unknown_relocs = all_relocs - expected_all
    if unknown_relocs:
        sample = [hex(x) for x in sorted(unknown_relocs)[:6]]
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} [{sarc_entry}] 包含无法安全重定位的未知指针项：{sample}",
            source_label=side_label,
            rel_path=rel_path,
            sarc_entry=sarc_entry,
        )
    return sec_cnt, is_canonical


def _min_mip_data_bytes(
    width: int,
    height: int,
    depth: int,
    mip_level: int,
    blk_w: int,
    blk_h: int,
    bpp: int,
    tile_mode: int,
    blk_height_log2: int,
) -> int:
    """Compute provable minimum byte capacity required for one array slice of `mip_level`."""
    mw = max(1, width >> mip_level)
    mh = max(1, height >> mip_level)
    md = max(1, depth >> mip_level)
    w_blks = (mw + blk_w - 1) // blk_w
    h_blks = (mh + blk_h - 1) // blk_h
    if tile_mode == 0:
        row_bytes = w_blks * bpp
        width_gobs = (row_bytes + 63) // 64
        eff_bh = _effective_block_height_gobs(h_blks, blk_height_log2)
        height_gobs = ((h_blks + 7) // 8 + eff_bh - 1) // eff_bh * eff_bh
        return width_gobs * height_gobs * 512 * md
    return w_blks * h_blks * bpp * md


def parse_bntx_strict(
    bntx: bytes,
    *,
    rel_path: str,
    side_label: str,
    sarc_entry: str = TARGET_BNTX_ENTRY,
    require_resdic_lookup: bool = False,
    require_canonical_rlt: bool = False,
) -> ParsedBntx:
    """Strictly parse and validate a Switch/Switch2 BNTX container."""
    if len(bntx) < 0x58 or bntx[:4] != b"BNTX" or bntx[4:8] != b"\x00\x00\x00\x00":
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} [{sarc_entry}] 不是有效的 BNTX 贴图容器",
            source_label=side_label,
            rel_path=rel_path,
            sarc_entry=sarc_entry,
        )

    version, bom, align_log, target_addr = struct.unpack_from("<IHBB", bntx, 8)
    if bom != 0xFEFF:
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} [{sarc_entry}] 不支持的 BNTX 字节序(0x{bom:X})",
            source_label=side_label,
            rel_path=rel_path,
            sarc_entry=sarc_entry,
        )
    if target_addr != 64:
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} [{sarc_entry}] 不支持的 BNTX 指针位宽({target_addr})",
            source_label=side_label,
            rel_path=rel_path,
            sarc_entry=sarc_entry,
        )

    fname_off, flag, str_blk_off, rlt_off, file_size = struct.unpack_from("<IHHII", bntx, 0x10)
    if file_size != len(bntx):
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} [{sarc_entry}] BNTX 声明长度({file_size})与实际长度({len(bntx)})不一致",
            source_label=side_label,
            rel_path=rel_path,
            sarc_entry=sarc_entry,
        )

    nx_magic, tex_cnt, info_ptrs_off, data_blk_off, dict_off, mem_pool_off = struct.unpack_from(
        "<4sIQQQQ", bntx, 0x20
    )
    if nx_magic not in (b"Ounc", b"NX  "):
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} [{sarc_entry}] 不支持的 BNTX 平台标识({nx_magic!r})",
            source_label=side_label,
            rel_path=rel_path,
            sarc_entry=sarc_entry,
        )
    if info_ptrs_off < 0x48 or info_ptrs_off + tex_cnt * 8 > data_blk_off:
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} [{sarc_entry}] 纹理指针表越界（off=0x{info_ptrs_off:X}, cnt={tex_cnt}）",
            source_label=side_label,
            rel_path=rel_path,
            sarc_entry=sarc_entry,
        )
    if data_blk_off < 0x58 or data_blk_off + 0x10 > rlt_off or rlt_off >= file_size:
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} [{sarc_entry}] BRTD/RLT 偏移越界（data=0x{data_blk_off:X}, rlt=0x{rlt_off:X}）",
            source_label=side_label,
            rel_path=rel_path,
            sarc_entry=sarc_entry,
        )
    if bntx[data_blk_off : data_blk_off + 4] != b"BRTD":
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} [{sarc_entry}] 缺少有效 BRTD 数据块头",
            source_label=side_label,
            rel_path=rel_path,
            sarc_entry=sarc_entry,
        )
    brtd_next, brtd_sz = struct.unpack_from("<IQ", bntx, data_blk_off + 4)
    if brtd_next != 0 or brtd_sz < 0x10 or data_blk_off + brtd_sz > rlt_off:
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} [{sarc_entry}] BRTD 头异常（next=0x{brtd_next:X}, sz=0x{brtd_sz:X}）",
            source_label=side_label,
            rel_path=rel_path,
            sarc_entry=sarc_entry,
        )
    brtd_end = data_blk_off + brtd_sz
    if any(b != 0 for b in bntx[brtd_end:rlt_off]):
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} [{sarc_entry}] BRTD 与 _RLT 之间存在非零未知数据",
            source_label=side_label,
            rel_path=rel_path,
            sarc_entry=sarc_entry,
        )

    # Read texture info pointer array early so _STR and block-chain bounds can be verified cohesively
    tex_brti_offs = [struct.unpack_from("<Q", bntx, info_ptrs_off + i * 8)[0] for i in range(tex_cnt)]
    first_next_blk_off = tex_brti_offs[0] if tex_cnt > 0 else data_blk_off

    # Validate _STR block (header is 0x14 bytes: magic[4], next_blk[4], blk_sz[8], count[4]; empty sentinel starts at +0x14)
    if str_blk_off < 0x40 or str_blk_off + 0x14 > data_blk_off or bntx[str_blk_off : str_blk_off + 4] != b"_STR":
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} [{sarc_entry}] 缺少有效 _STR 字符串池（off=0x{str_blk_off:X}）",
            source_label=side_label,
            rel_path=rel_path,
            sarc_entry=sarc_entry,
        )
    str_next, str_blk_sz, str_cnt_hdr = struct.unpack_from("<IQI", bntx, str_blk_off + 4)
    # Detect cohesive legacy `merge_adapters.build_bntx()` layout (wrote `<4sIIQQ` into _STR and 0x30 into RLT sec0)
    legacy_sz_lo = str_blk_sz & 0xFFFFFFFF
    legacy_sz_hi = (str_blk_sz >> 32) & 0xFFFFFFFF
    is_legacy_ma_bntx = (
        not require_canonical_rlt
        and str_blk_off < dict_off <= data_blk_off
        and str_next == (dict_off - str_blk_off)
        and legacy_sz_lo == str_next
        and legacy_sz_hi >= 1
        and str_cnt_hdr == 0
    )

    if is_legacy_ma_bntx:
        if str_next < 0x18:
            raise FaceBlockError(
                f"{side_label} 的 {rel_path} [{sarc_entry}] 历史构建器 _STR 跨度非法（0x{str_next:X}）",
                source_label=side_label,
                rel_path=rel_path,
                sarc_entry=sarc_entry,
            )
        str_data_start = str_blk_off + 0x18
        str_data_end = dict_off
        decl_str_cnt = legacy_sz_hi
    else:
        expected_str_span = first_next_blk_off - str_blk_off
        if (
            expected_str_span < 0x14
            or str_next != expected_str_span
            or str_blk_sz != expected_str_span
            or not (str_blk_off + 0x14 <= dict_off < first_next_blk_off <= data_blk_off)
        ):
            raise FaceBlockError(
                f"{side_label} 的 {rel_path} [{sarc_entry}] _STR 块链长度错误："
                f"next=0x{str_next:X}, sz=0x{str_blk_sz:X}，预期衔接至下一块偏移 0x{first_next_blk_off:X}（跨度 0x{expected_str_span:X}）",
                source_label=side_label,
                rel_path=rel_path,
                sarc_entry=sarc_entry,
            )
        str_data_start = str_blk_off + 0x14
        str_data_end = dict_off
        decl_str_cnt = str_cnt_hdr

    valid_str_starts, str_pool_strings = _validate_str_pool_strict(
        bntx,
        str_data_start,
        str_data_end,
        decl_str_cnt,
        rel_path=rel_path,
        side_label=side_label,
        sarc_entry=sarc_entry,
    )

    if fname_off < 2:
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} [{sarc_entry}] 容器名偏移无效（0x{fname_off:X}）",
            source_label=side_label,
            rel_path=rel_path,
            sarc_entry=sarc_entry,
        )
    container_name, _ = _read_bntx_string(
        bntx,
        fname_off - 2,
        str_data_start,
        str_data_end,
        rel_path=rel_path,
        side_label=side_label,
        sarc_entry=sarc_entry,
        what="BNTX 容器名",
        valid_str_starts=valid_str_starts,
    )

    if mem_pool_off not in (0, 0x58):
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} [{sarc_entry}] 不支持的 mem_pool_off（0x{mem_pool_off:X}）",
            source_label=side_label,
            rel_path=rel_path,
            sarc_entry=sarc_entry,
        )

    prefix_header = bntx[0x40:info_ptrs_off]

    # Parse every BRTI strictly
    textures: list[ParsedTexture] = []
    tex_by_name: dict[str, ParsedTexture] = {}
    brti_spans: list[tuple[int, int, str]] = []
    data_spans: list[tuple[int, int, str]] = []
    brti_infos: list[tuple[int, int, int, int, int]] = []

    for i in range(tex_cnt):
        bo = tex_brti_offs[i]
        if bo < 0x40 or bo + 0xA0 > data_blk_off or bntx[bo : bo + 4] != b"BRTI":
            raise FaceBlockError(
                f"{side_label} 的 {rel_path} [{sarc_entry}] 纹理 #{i} BRTI 头越界或魔数无效（bo=0x{bo:X}）",
                source_label=side_label,
                rel_path=rel_path,
                sarc_entry=sarc_entry,
            )
        blk_sz, next_blk = struct.unpack_from("<IQ", bntx, bo + 4)
        exp_next_off = tex_brti_offs[i + 1] if i + 1 < tex_cnt else data_blk_off
        if is_legacy_ma_bntx:
            if i + 1 < tex_cnt:
                exp_step = exp_next_off - bo
                if next_blk != exp_step or blk_sz < 0xA0 or blk_sz > next_blk or (next_blk - blk_sz) >= 8:
                    raise FaceBlockError(
                        f"{side_label} 的 {rel_path} [{sarc_entry}] 历史构建器纹理 #{i} BRTI 长度异常"
                        f"（blk_sz=0x{blk_sz:X}, next=0x{next_blk:X}, exp=0x{exp_step:X}）",
                        source_label=side_label,
                        rel_path=rel_path,
                        sarc_entry=sarc_entry,
                    )
                span = next_blk
            else:
                if next_blk != 0 or blk_sz < 0xA0 or bo + blk_sz > data_blk_off:
                    raise FaceBlockError(
                        f"{side_label} 的 {rel_path} [{sarc_entry}] 历史构建器末项纹理 #{i} BRTI 长度异常"
                        f"（blk_sz=0x{blk_sz:X}, next=0x{next_blk:X}）",
                        source_label=side_label,
                        rel_path=rel_path,
                        sarc_entry=sarc_entry,
                    )
                span = blk_sz
        else:
            exp_step = exp_next_off - bo
            if blk_sz != next_blk or next_blk != exp_step or next_blk < 0xA0 or bo + next_blk > data_blk_off:
                raise FaceBlockError(
                    f"{side_label} 的 {rel_path} [{sarc_entry}] 纹理 #{i} BRTI 块头长度不一致或链断裂"
                    f"（bo=0x{bo:X}, blk_sz=0x{blk_sz:X}, next_blk=0x{next_blk:X}, exp=0x{exp_step:X}）",
                    source_label=side_label,
                    rel_path=rel_path,
                    sarc_entry=sarc_entry,
                )
            span = next_blk

        flags, dim, tile_mode, swizzle, mip_cnt, multisample, _res1a = struct.unpack_from(
            "<BBHHHHH", bntx, bo + 0x10
        )
        fmt, access_flags, width, height, depth, array_len, blk_height_log2 = struct.unpack_from(
            "<IIIIIII", bntx, bo + 0x1C
        )
        image_size, alignment, comp_sel, tex_dim = struct.unpack_from("<IIII", bntx, bo + 0x50)
        name_p, parent_p, mip_p, ud_p, tex_p, view_p, desc_slot_p, ud_dic_p = struct.unpack_from(
            "<QQQQQQQQ", bntx, bo + 0x60
        )

        tname, _ = _read_bntx_string(
            bntx,
            name_p,
            str_data_start,
            str_data_end,
            rel_path=rel_path,
            side_label=side_label,
            sarc_entry=sarc_entry,
            what=f"纹理 #{i} 名称",
            valid_str_starts=valid_str_starts,
        )
        if not tname:
            raise FaceBlockError(
                f"{side_label} 的 {rel_path} [{sarc_entry}] 纹理 #{i} 名称为空",
                source_label=side_label,
                rel_path=rel_path,
                sarc_entry=sarc_entry,
            )
        if tname in tex_by_name:
            raise FaceBlockError(
                f"{side_label} 的 {rel_path} [{sarc_entry}] 检测到重复贴图名：{tname}（索引 #{i}）",
                source_label=side_label,
                rel_path=rel_path,
                sarc_entry=sarc_entry,
                texture_name=tname,
            )
        if (
            width <= 0
            or width > MAX_TEX_DIM
            or height <= 0
            or height > MAX_TEX_DIM
            or depth <= 0
            or depth > MAX_TEX_DEPTH
            or array_len <= 0
            or array_len > MAX_TEX_ARRAY
            or mip_cnt <= 0
            or mip_cnt > MAX_TEX_MIPS
        ):
            raise FaceBlockError(
                f"{side_label} 的 {rel_path} [{sarc_entry}] 纹理 {tname} 尺寸/层数/mip数非法或超出安全上限"
                f"（{width}×{height}×{depth}, arr={array_len}, mip={mip_cnt}）",
                source_label=side_label,
                rel_path=rel_path,
                sarc_entry=sarc_entry,
                texture_name=tname,
            )
        if dim not in (1, 2, 3) or tile_mode not in (0, 1) or blk_height_log2 > 5:
            raise FaceBlockError(
                f"{side_label} 的 {rel_path} [{sarc_entry}] 纹理 {tname} 包含无法确定数据布局的参数"
                f"（dim={dim}, tile_mode={tile_mode}, bh_log2={blk_height_log2}）",
                source_label=side_label,
                rel_path=rel_path,
                sarc_entry=sarc_entry,
                texture_name=tname,
            )
        if tex_dim not in _TEX_DIM_LABELS:
            raise FaceBlockError(
                f"{side_label} 的 {rel_path} [{sarc_entry}] 纹理 {tname} 使用非法纹理维度类型（tex_dim=0x{tex_dim:X}）",
                source_label=side_label,
                rel_path=rel_path,
                sarc_entry=sarc_entry,
                texture_name=tname,
            )
        if tex_dim in (6, 7) or multisample in (2, 4, 8, 16):
            raise FaceBlockError(
                f"{side_label} 的 {rel_path} [{sarc_entry}] 纹理 {tname} 为多重采样布局"
                f"（tex_dim={tex_dim}, multisample={multisample}），当前头像合并暂不支持多重采样纹理",
                source_label=side_label,
                rel_path=rel_path,
                sarc_entry=sarc_entry,
                texture_name=tname,
            )
        valid_dim_combo = (
            (tex_dim == 0 and dim == 1 and height == 1 and depth == 1 and array_len == 1 and multisample == 1)
            or (tex_dim == 1 and dim == 2 and depth == 1 and array_len == 1 and multisample == 1)
            or (tex_dim == 2 and dim == 3 and array_len == 1 and multisample == 1)
            or (tex_dim == 3 and dim == 2 and depth == 1 and array_len == 6 and multisample == 1)
            or (tex_dim == 4 and dim == 1 and height == 1 and depth == 1 and multisample == 1)
            or (tex_dim == 5 and dim == 2 and depth == 1 and multisample == 1)
            or (tex_dim == 8 and dim == 2 and depth == 1 and array_len % 6 == 0 and multisample == 1)
        )
        if not valid_dim_combo:
            raise FaceBlockError(
                f"{side_label} 的 {rel_path} [{sarc_entry}] 纹理 {tname} 维度/采样/层数组合非法"
                f"（dim={dim}, tex_dim={tex_dim}, {width}×{height}×{depth}, arr={array_len}, ms={multisample}）",
                source_label=side_label,
                rel_path=rel_path,
                sarc_entry=sarc_entry,
                texture_name=tname,
            )
        fmt_hi = (fmt >> 8) & 0xFF
        fmt_lo = fmt & 0xFF
        if (fmt >> 16) != 0 or fmt_hi not in _BNTX_FORMAT_TABLE or fmt_lo not in _allowed_bntx_format_types(fmt_hi):
            raise FaceBlockError(
                f"{side_label} 的 {rel_path} [{sarc_entry}] 纹理 {tname} 使用非法或未知像素格式(0x{fmt:08X})",
                source_label=side_label,
                rel_path=rel_path,
                sarc_entry=sarc_entry,
                texture_name=tname,
            )
        if image_size <= 0 or alignment <= 0 or alignment > MAX_TEX_ALIGNMENT or (alignment & (alignment - 1)) != 0:
            raise FaceBlockError(
                f"{side_label} 的 {rel_path} [{sarc_entry}] 纹理 {tname} image_size({image_size}) 或 alignment({alignment}) 非法",
                source_label=side_label,
                rel_path=rel_path,
                sarc_entry=sarc_entry,
                texture_name=tname,
            )
        if parent_p != 0x20:
            raise FaceBlockError(
                f"{side_label} 的 {rel_path} [{sarc_entry}] 纹理 {tname} 不支持的 parent_ptr（0x{parent_p:X}）",
                source_label=side_label,
                rel_path=rel_path,
                sarc_entry=sarc_entry,
                texture_name=tname,
            )
        if ud_p != 0 or desc_slot_p != 0 or ud_dic_p != 0:
            raise FaceBlockError(
                f"{side_label} 的 {rel_path} [{sarc_entry}] 纹理 {tname} 包含未支持的扩展 user_data/descriptor 指针"
                f"（ud=0x{ud_p:X}, slot=0x{desc_slot_p:X}, ud_dic=0x{ud_dic_p:X}）",
                source_label=side_label,
                rel_path=rel_path,
                sarc_entry=sarc_entry,
                texture_name=tname,
            )
        if not (bo + 0xA0 <= tex_p < bo + span and bo + 0xA0 <= view_p < bo + span):
            raise FaceBlockError(
                f"{side_label} 的 {rel_path} [{sarc_entry}] 纹理 {tname} 内部 tex/view 指针越界",
                source_label=side_label,
                rel_path=rel_path,
                sarc_entry=sarc_entry,
                texture_name=tname,
            )
        if not (bo + 0xA0 <= mip_p and mip_p + mip_cnt * 8 <= bo + span):
            raise FaceBlockError(
                f"{side_label} 的 {rel_path} [{sarc_entry}] 纹理 {tname} mip 指针表越界",
                source_label=side_label,
                rel_path=rel_path,
                sarc_entry=sarc_entry,
                texture_name=tname,
            )
        tex_rel = tex_p - bo
        view_rel = view_p - bo
        mip_rel = mip_p - bo
        if (tex_rel % 8) != 0 or (view_rel % 8) != 0 or (mip_rel % 8) != 0:
            raise FaceBlockError(
                f"{side_label} 的 {rel_path} [{sarc_entry}] 纹理 {tname} 内部 tex/view/mip 偏移未按 8 字节对齐"
                f"（tex=0x{tex_rel:X}, view=0x{view_rel:X}, mip=0x{mip_rel:X}）",
                source_label=side_label,
                rel_path=rel_path,
                sarc_entry=sarc_entry,
                texture_name=tname,
            )
        if tex_rel + 0x100 > span or view_rel + 0x100 > span:
            raise FaceBlockError(
                f"{side_label} 的 {rel_path} [{sarc_entry}] 纹理 {tname} 内部运行时对象区域越界",
                source_label=side_label,
                rel_path=rel_path,
                sarc_entry=sarc_entry,
                texture_name=tname,
            )
        brti_regions = sorted(
            (
                (tex_rel, tex_rel + 0x100, "Texture"),
                (view_rel, view_rel + 0x100, "TextureView"),
                (mip_rel, mip_rel + mip_cnt * 8, "mip指针表"),
            ),
            key=lambda r: (r[0], r[1]),
        )
        for ri in range(1, len(brti_regions)):
            prev_s, prev_e, prev_lbl = brti_regions[ri - 1]
            cur_s, cur_e, cur_lbl = brti_regions[ri]
            if cur_s < prev_e:
                raise FaceBlockError(
                    f"{side_label} 的 {rel_path} [{sarc_entry}] 纹理 {tname} BRTI 内部区域重叠："
                    f"{prev_lbl}[0x{prev_s:X},0x{prev_e:X}) 与 {cur_lbl}[0x{cur_s:X},0x{cur_e:X})",
                    source_label=side_label,
                    rel_path=rel_path,
                    sarc_entry=sarc_entry,
                    texture_name=tname,
                )

        mips = list(struct.unpack_from("<" + "Q" * mip_cnt, bntx, mip_p))
        for mi, m_off in enumerate(mips):
            if m_off < data_blk_off + 0x10 or m_off >= brtd_end:
                raise FaceBlockError(
                    f"{side_label} 的 {rel_path} [{sarc_entry}] 纹理 {tname} mip[{mi}] 偏移越界（0x{m_off:X}）",
                    source_label=side_label,
                    rel_path=rel_path,
                    sarc_entry=sarc_entry,
                    texture_name=tname,
                )
            if mi > 0 and m_off <= mips[mi - 1]:
                raise FaceBlockError(
                    f"{side_label} 的 {rel_path} [{sarc_entry}] 纹理 {tname} mip[{mi}] 偏移重复或未严格递增"
                    f"（0x{m_off:X} <= 0x{mips[mi - 1]:X}）",
                    source_label=side_label,
                    rel_path=rel_path,
                    sarc_entry=sarc_entry,
                    texture_name=tname,
                )
        mip0 = mips[0]
        if mip0 % alignment != 0:
            raise FaceBlockError(
                f"{side_label} 的 {rel_path} [{sarc_entry}] 纹理 {tname} mip0 偏移 0x{mip0:X} 未满足对齐要求({alignment})",
                source_label=side_label,
                rel_path=rel_path,
                sarc_entry=sarc_entry,
                texture_name=tname,
            )
        if mip0 + image_size > brtd_end:
            raise FaceBlockError(
                f"{side_label} 的 {rel_path} [{sarc_entry}] 纹理 {tname} 数据区超出 BRTD 边界"
                f"（start=0x{mip0:X}, size={image_size}, brtd_end=0x{brtd_end:X}）",
                source_label=side_label,
                rel_path=rel_path,
                sarc_entry=sarc_entry,
                texture_name=tname,
            )
        if mips[-1] >= mip0 + image_size:
            raise FaceBlockError(
                f"{side_label} 的 {rel_path} [{sarc_entry}] 纹理 {tname} 末级 mip 超出 image_size 范围",
                source_label=side_label,
                rel_path=rel_path,
                sarc_entry=sarc_entry,
                texture_name=tname,
            )

        # Correlate format, dimensions, depth, array layers, tile layout, and mip levels with actual data capacity
        fmt_name, blk_w, blk_h, bpp, _kind = format_bntx_format(fmt)
        mip_mins = [
            _min_mip_data_bytes(width, height, depth, mi, blk_w, blk_h, bpp, tile_mode, blk_height_log2)
            for mi in range(mip_cnt)
        ]
        min_total_bytes = sum(mip_mins) * array_len
        if image_size < min_total_bytes:
            raise FaceBlockError(
                f"{side_label} 的 {rel_path} [{sarc_entry}] 纹理 {tname} 数据容量不足："
                f"声明 {width}×{height}×{depth} {fmt_name} arr={array_len} mip={mip_cnt} 至少需要 {min_total_bytes} B，"
                f"实际 image_size 仅 {image_size} B",
                source_label=side_label,
                rel_path=rel_path,
                sarc_entry=sarc_entry,
                texture_name=tname,
            )
        slice_end = mip0 + (image_size // array_len)
        for mi in range(mip_cnt):
            next_m_off = mips[mi + 1] if mi + 1 < mip_cnt else slice_end
            if next_m_off > slice_end or (next_m_off - mips[mi]) < mip_mins[mi]:
                raise FaceBlockError(
                    f"{side_label} 的 {rel_path} [{sarc_entry}] 纹理 {tname} mip[{mi}] 可用区间不足"
                    f"（可用 {max(0, next_m_off - mips[mi])} B < 最低需要 {mip_mins[mi]} B）",
                    source_label=side_label,
                    rel_path=rel_path,
                    sarc_entry=sarc_entry,
                    texture_name=tname,
                )

        rel_mips = tuple(m - mip0 for m in mips)
        data_blob = bntx[mip0 : mip0 + image_size]

        # Canonical BRTI length: strip provable zero alignment padding after logical end (e.g. last BRTI 1896/3896 -> 680)
        logical_end = max(0xA0, tex_rel + 0x100, view_rel + 0x100, mip_rel + mip_cnt * 8)
        logical_end = (logical_end + 7) & ~7
        if logical_end > span:
            raise FaceBlockError(
                f"{side_label} 的 {rel_path} [{sarc_entry}] 纹理 {tname} BRTI 逻辑长度超出块跨度",
                source_label=side_label,
                rel_path=rel_path,
                sarc_entry=sarc_entry,
                texture_name=tname,
            )
        raw_tail = bntx[bo + logical_end : bo + span]
        if any(b != 0 for b in raw_tail):
            # Preserve unknown non-zero trailing payload up to 8-byte aligned last non-zero byte
            last_nz = len(raw_tail) - 1
            while last_nz >= 0 and raw_tail[last_nz] == 0:
                last_nz -= 1
            keep_tail_len = ((last_nz + 1) + 7) & ~7
            extra_brti_tail = raw_tail[:keep_tail_len]
        else:
            extra_brti_tail = b""

        brti_canonical = bntx[bo : bo + logical_end] + extra_brti_tail

        # Build semantic BRTI view by zeroing ONLY provable layout/absolute-pointer slots
        sem_buf = bytearray(brti_canonical)
        sem_buf[0x04:0x10] = b"\x00" * 12  # blk_sz, next_blk
        sem_buf[0x60:0x78] = b"\x00" * 24  # name_p, parent_p, mip_p
        sem_buf[0x80:0x90] = b"\x00" * 16  # tex_p, view_p
        sem_buf[mip_rel : mip_rel + mip_cnt * 8] = b"\x00" * (mip_cnt * 8)  # absolute mip ptrs
        semantic_brti_bytes = bytes(sem_buf)

        fmt_name, _bw, _bh, _bpp, _kind = format_bntx_format(fmt)
        data_sha = hashlib.sha256(data_blob).hexdigest()
        attr_hasher = hashlib.sha256()
        attr_hasher.update(semantic_brti_bytes)
        attr_hasher.update(struct.pack("<III", tex_rel, view_rel, mip_rel))
        for rm in rel_mips:
            attr_hasher.update(struct.pack("<Q", rm))
        attr_sha = attr_hasher.hexdigest()

        ptex = ParsedTexture(
            index=i,
            name=tname,
            flags=flags,
            dim=dim,
            tile_mode=tile_mode,
            swizzle=swizzle,
            mip_cnt=mip_cnt,
            multisample=multisample,
            fmt=fmt,
            fmt_name=fmt_name,
            access_flags=access_flags,
            width=width,
            height=height,
            depth=depth,
            array_len=array_len,
            blk_height_log2=blk_height_log2,
            image_size=image_size,
            alignment=alignment,
            comp_sel=comp_sel,
            tex_dim=tex_dim,
            mip_rel=mip_rel,
            tex_rel=tex_rel,
            view_rel=view_rel,
            rel_mips=rel_mips,
            brti_canonical=brti_canonical,
            semantic_brti_bytes=semantic_brti_bytes,
            extra_brti_tail=extra_brti_tail,
            data=data_blob,
            data_sha256=data_sha,
            attr_sha256=attr_sha,
            nx_magic=nx_magic,
        )
        textures.append(ptex)
        tex_by_name[tname] = ptex
        brti_spans.append((bo, bo + span, tname))
        data_spans.append((mip0, mip0 + image_size, tname))
        brti_infos.append((bo, mip_rel, mip_cnt, tex_rel, view_rel))

    # Reject overlapping BRTI spans or overlapping BRTD pixel ranges
    brti_spans.sort()
    for idx_s in range(1, len(brti_spans)):
        if brti_spans[idx_s][0] < brti_spans[idx_s - 1][1]:
            raise FaceBlockError(
                f"{side_label} 的 {rel_path} [{sarc_entry}] BRTI 块区间重叠："
                f"{brti_spans[idx_s - 1][2]} 与 {brti_spans[idx_s][2]}",
                source_label=side_label,
                rel_path=rel_path,
                sarc_entry=sarc_entry,
            )
    data_spans.sort()
    for idx_s in range(1, len(data_spans)):
        if data_spans[idx_s][0] < data_spans[idx_s - 1][1]:
            raise FaceBlockError(
                f"{side_label} 的 {rel_path} [{sarc_entry}] BRTD 贴图数据区重叠："
                f"{data_spans[idx_s - 1][2]} 与 {data_spans[idx_s][2]}",
                source_label=side_label,
                rel_path=rel_path,
                sarc_entry=sarc_entry,
            )

    # Independent block-chain traversal for canonical BNTX: _STR -> BRTI[0] -> ... -> BRTI[n-1] -> BRTD
    if not is_legacy_ma_bntx:
        walk_pos = str_blk_off
        visited_blocks: list[tuple[bytes, int]] = []
        expected_chain: list[tuple[bytes, int]] = [(b"_STR", str_blk_off)]
        expected_chain.extend((b"BRTI", bo) for bo in tex_brti_offs)
        expected_chain.append((b"BRTD", data_blk_off))
        for step_idx in range(len(expected_chain)):
            if walk_pos + 16 > rlt_off:
                raise FaceBlockError(
                    f"{side_label} 的 {rel_path} [{sarc_entry}] BNTX 块链第 {step_idx} 步越界（pos=0x{walk_pos:X}）",
                    source_label=side_label,
                    rel_path=rel_path,
                    sarc_entry=sarc_entry,
                )
            b_magic = bntx[walk_pos : walk_pos + 4]
            b_next, b_sz = struct.unpack_from("<IQ", bntx, walk_pos + 4)
            visited_blocks.append((b_magic, walk_pos))
            if (b_magic, walk_pos) != expected_chain[step_idx]:
                exp_m, exp_p = expected_chain[step_idx]
                raise FaceBlockError(
                    f"{side_label} 的 {rel_path} [{sarc_entry}] BNTX 块链第 {step_idx} 步不匹配："
                    f"实际=({b_magic!r}@0x{walk_pos:X})，预期=({exp_m!r}@0x{exp_p:X})",
                    source_label=side_label,
                    rel_path=rel_path,
                    sarc_entry=sarc_entry,
                )
            if b_magic == b"BRTD":
                if b_next != 0 or walk_pos + b_sz > rlt_off:
                    raise FaceBlockError(
                        f"{side_label} 的 {rel_path} [{sarc_entry}] BNTX 块链末块 BRTD 终止异常",
                        source_label=side_label,
                        rel_path=rel_path,
                        sarc_entry=sarc_entry,
                    )
                break
            if b_next == 0 or b_next != b_sz:
                raise FaceBlockError(
                    f"{side_label} 的 {rel_path} [{sarc_entry}] BNTX 块链节点 {b_magic!r}@0x{walk_pos:X} 长度异常"
                    f"（next=0x{b_next:X}, sz=0x{b_sz:X}）",
                    source_label=side_label,
                    rel_path=rel_path,
                    sarc_entry=sarc_entry,
                )
            walk_pos += b_next
        if visited_blocks != expected_chain:
            raise FaceBlockError(
                f"{side_label} 的 {rel_path} [{sarc_entry}] BNTX 块链遍历结果不完整"
                f"（访问 {len(visited_blocks)} 块，预期 {len(expected_chain)} 块）",
                source_label=side_label,
                rel_path=rel_path,
                sarc_entry=sarc_entry,
            )

    tex_names = [t.name for t in textures]
    dic_cnt, dic_hits = _validate_resdic_strict(
        bntx,
        dict_off,
        tex_names,
        str_data_start,
        str_data_end,
        data_blk_off,
        rel_path=rel_path,
        side_label=side_label,
        sarc_entry=sarc_entry,
        require_resdic_lookup=require_resdic_lookup,
        valid_str_starts=valid_str_starts,
    )
    rlt_secs, rlt_canonical = _validate_rlt_strict(
        bntx,
        rlt_off,
        data_blk_off,
        brtd_sz,
        info_ptrs_off,
        dict_off,
        mem_pool_off,
        tex_cnt,
        brti_infos,
        rel_path=rel_path,
        side_label=side_label,
        sarc_entry=sarc_entry,
        is_legacy_ma_bntx=is_legacy_ma_bntx,
        require_canonical_rlt=require_canonical_rlt,
    )

    return ParsedBntx(
        version=version,
        bom=bom,
        align_log=align_log,
        target_addr=target_addr,
        flag=flag,
        nx_magic=nx_magic,
        container_name=container_name,
        mem_pool_off=mem_pool_off,
        prefix_header=prefix_header,
        textures=textures,
        texture_by_name=tex_by_name,
        texture_order=tuple(tex_names),
        resdic_node_count=dic_cnt,
        resdic_lookup_hits=dic_hits,
        rlt_section_count=rlt_secs,
        rlt_canonical=rlt_canonical,
        str_count=decl_str_cnt,
        str_pool_strings=str_pool_strings,
    )


def parse_face_arc_strict(
    raw_zst: bytes,
    *,
    rel_path: str,
    side_label: str,
    require_resdic_lookup: bool = False,
    require_canonical_rlt: bool = False,
) -> ParsedFaceArc:
    """Strictly decompress and parse a `Layout/Textures/Face*.arc.zst` archive."""
    sarc_raw = _decompress_zstd_strict(raw_zst, rel_path=rel_path, side_label=side_label)
    entries, order, sarc_ver, hash_key, sarc_align = parse_sarc_strict(
        sarc_raw,
        rel_path=rel_path,
        side_label=side_label,
    )
    if TARGET_BNTX_ENTRY not in entries:
        raise FaceBlockError(
            f"{side_label} 的 {rel_path} 缺少主贴图容器 {TARGET_BNTX_ENTRY}",
            source_label=side_label,
            rel_path=rel_path,
            sarc_entry=TARGET_BNTX_ENTRY,
        )
    bntx = parse_bntx_strict(
        entries[TARGET_BNTX_ENTRY],
        rel_path=rel_path,
        side_label=side_label,
        sarc_entry=TARGET_BNTX_ENTRY,
        require_resdic_lookup=require_resdic_lookup,
        require_canonical_rlt=require_canonical_rlt,
    )
    other_entries = {k: v for k, v in entries.items() if k != TARGET_BNTX_ENTRY}
    return ParsedFaceArc(
        sarc_version=sarc_ver,
        sarc_hash_key=hash_key,
        sarc_align=sarc_align,
        sarc_entries=entries,
        sarc_order=order,
        other_entries=other_entries,
        bntx=bntx,
    )


# ---------------------------------------------------------------------------
# Semantic Comparison & Attribute Diff Descriptions
# ---------------------------------------------------------------------------

def textures_semantically_equal(a: ParsedTexture | _AbsentType, b: ParsedTexture | _AbsentType) -> bool:
    if a is _ABSENT or b is _ABSENT:
        return a is _ABSENT and b is _ABSENT
    assert isinstance(a, ParsedTexture) and isinstance(b, ParsedTexture)
    return (
        a.semantic_attr_key == b.semantic_attr_key
        and a.data_sha256 == b.data_sha256
        and len(a.data) == len(b.data)
        and a.data == b.data
    )


def describe_texture_diffs(
    base_tex: ParsedTexture | _AbsentType,
    a_tex: ParsedTexture | _AbsentType,
    b_tex: ParsedTexture | _AbsentType,
) -> tuple[str, ...]:
    """Identify specific data/attribute dimensions that differ across present versions."""
    present = [t for t in (base_tex, a_tex, b_tex) if isinstance(t, ParsedTexture)]
    if len(present) < 2:
        return ()
    ref = present[0]
    diffs: list[str] = []
    if any(t.data_sha256 != ref.data_sha256 or len(t.data) != len(ref.data) for t in present[1:]):
        diffs.append("原始纹理数据")
    if any((t.width, t.height, t.depth) != (ref.width, ref.height, ref.depth) for t in present[1:]):
        diffs.append("尺寸")
    if any(t.fmt != ref.fmt for t in present[1:]):
        diffs.append("像素格式")
    if any(t.comp_sel != ref.comp_sel for t in present[1:]):
        diffs.append("通道映射")
    if any((t.dim, t.tex_dim) != (ref.dim, ref.tex_dim) for t in present[1:]):
        diffs.append("纹理类型")
    if any(t.array_len != ref.array_len for t in present[1:]):
        diffs.append("层数")
    if any((t.tile_mode, t.swizzle, t.blk_height_log2) != (ref.tile_mode, ref.swizzle, ref.blk_height_log2) for t in present[1:]):
        diffs.append("布局/平铺")
    if any((t.mip_cnt, t.rel_mips) != (ref.mip_cnt, ref.rel_mips) for t in present[1:]):
        diffs.append("mip数/偏移")
    if any((t.alignment, t.multisample, t.flags, t.access_flags) != (ref.alignment, ref.multisample, ref.flags, ref.access_flags) for t in present[1:]):
        diffs.append("标志/对齐")
    if any(t.semantic_brti_bytes != ref.semantic_brti_bytes or t.extra_brti_tail != ref.extra_brti_tail for t in present[1:]):
        if len(diffs) == 0 or (len(diffs) == 1 and diffs[0] == "原始纹理数据"):
            diffs.append("其他BRTI属性字节")
    return tuple(diffs)


def _parsed_arc_to_expected(arc: ParsedFaceArc) -> ExpectedFaceArc:
    other_digests = {
        k: (len(v), hashlib.sha256(v).hexdigest())
        for k, v in arc.other_entries.items()
    }
    exp_texs = {
        t.name: ExpectedTexture(
            name=t.name,
            data_len=len(t.data),
            data_sha256=t.data_sha256,
            attr_sha256=t.attr_sha256,
            semantic_attr_key=t.semantic_attr_key,
        )
        for t in arc.bntx.textures
    }
    return ExpectedFaceArc(
        other_entries_digests=other_digests,
        bntx_container_sig=arc.bntx.container_sig,
        texture_order=arc.bntx.texture_order,
        textures=exp_texs,
        expected_str_count=arc.bntx.str_count,
        expected_str_set=frozenset(arc.bntx.str_pool_strings),
    )


def arcs_semantically_equal(a: ParsedFaceArc, b: ParsedFaceArc) -> bool:
    """Compare two Face archives purely by semantic contents (ignores compression/layout/order of BRTI)."""
    if a.other_entries.keys() != b.other_entries.keys():
        return False
    for k in a.other_entries:
        if a.other_entries[k] != b.other_entries[k]:
            return False
    if a.bntx.container_sig != b.bntx.container_sig:
        return False
    if a.bntx.texture_by_name.keys() != b.bntx.texture_by_name.keys():
        return False
    for name, ta in a.bntx.texture_by_name.items():
        if not textures_semantically_equal(ta, b.bntx.texture_by_name[name]):
            return False
    return True


def _arc_matches_expected(
    arc: ParsedFaceArc,
    expected: ExpectedFaceArc,
    *,
    strict_order: bool = False,
) -> bool:
    if set(arc.other_entries.keys()) != set(expected.other_entries_digests.keys()):
        return False
    for k, (elen, esha) in expected.other_entries_digests.items():
        blob = arc.other_entries[k]
        if len(blob) != elen or hashlib.sha256(blob).hexdigest() != esha:
            return False
    if arc.bntx.container_sig != expected.bntx_container_sig:
        return False
    if strict_order and arc.bntx.texture_order != expected.texture_order:
        return False
    if set(arc.bntx.texture_by_name.keys()) != set(expected.textures.keys()):
        return False
    for name, etex in expected.textures.items():
        atex = arc.bntx.texture_by_name[name]
        if (
            len(atex.data) != etex.data_len
            or atex.data_sha256 != etex.data_sha256
            or atex.attr_sha256 != etex.attr_sha256
            or atex.semantic_attr_key != etex.semantic_attr_key
        ):
            return False
    return True


# ---------------------------------------------------------------------------
# Lossless BNTX + SARC Builders
# ---------------------------------------------------------------------------

def _pack_rlt_runs(ptrs: list[int]) -> list[tuple[int, int, int, int]]:
    if not ptrs:
        return []
    ordered = sorted(ptrs)
    runs: list[tuple[int, int, int, int]] = []
    idx = 0
    while idx < len(ordered):
        start = ordered[idx]
        cnt = 1
        while idx + cnt < len(ordered) and cnt < 255 and ordered[idx + cnt] == ordered[idx + cnt - 1] + 8:
            cnt += 1
        runs.append((start, 1, cnt, 0))
        idx += cnt
    return runs


def build_bntx_lossless(
    template: ParsedBntx,
    textures: list[ParsedTexture],
    *,
    rel_path: str = "",
) -> bytes:
    """Rebuild a Switch/Switch2 BNTX binary with canonical `_STR`, `_DIC`, `BRTI`, `BRTD`, and 2-section `_RLT`."""
    tex_cnt = len(textures)
    info_ptrs_off = 0x40 + len(template.prefix_header)

    # 1. Build _STR pool: sentinel "", container name, and unique texture names
    str_pool = bytearray()
    str_offsets: dict[str, int] = {}

    def _intern_str(s: str, *, include_empty: bool = False) -> int:
        if s in str_offsets and not (include_empty and s == ""):
            return str_offsets[s]
        raw = s.encode("utf-8")
        if len(raw) > 0xFFFF:
            raise FaceBlockError(
                f"{rel_path} 贴图名称过长（{len(raw)} 字节），超出 BNTX 字符串长度上限",
                rel_path=rel_path,
                texture_name=s,
            )
        str_pool.extend(b"\x00" * ((-len(str_pool)) % 2))
        pos = len(str_pool)
        str_pool.extend(struct.pack("<H", len(raw)) + raw + b"\x00")
        str_offsets[s] = pos
        return pos

    _intern_str("", include_empty=True)
    cname_rel = _intern_str(template.container_name)
    seen_names: set[str] = set()
    tname_rels: list[int] = []
    for t in textures:
        if t.name in seen_names:
            raise FaceBlockError(
                f"{rel_path} 构建 BNTX 时检测到重复贴图名：{t.name}",
                rel_path=rel_path,
                texture_name=t.name,
            )
        seen_names.add(t.name)
        tname_rels.append(_intern_str(t.name))
    str_blk_off = info_ptrs_off + tex_cnt * 8
    if str_blk_off > 0xFFFF:
        raise FaceBlockError(
            f"{rel_path} 纹理数量({tex_cnt})导致 BNTX _STR 偏移(0x{str_blk_off:X})超出 uint16 上限",
            rel_path=rel_path,
        )
    str_hdr_size = 0x14
    str_data_base = str_blk_off + str_hdr_size
    str_pool.extend(b"\x00" * ((-(str_data_base + len(str_pool))) % 8))
    str_total_blk = str_hdr_size + len(str_pool)

    # 2. Build _DIC immediately after _STR
    dict_off = str_blk_off + str_total_blk
    dict_nodes = _build_resdic_nodes([t.name.encode("utf-8") for t in textures])
    dict_sz = 8 + len(dict_nodes) * 16

    # 3. Place canonical BRTI blocks (8-byte aligned after _DIC)
    brti_cursor = (dict_off + dict_sz + 7) & ~7
    brti_offsets: list[int] = []
    for t in textures:
        brti_offsets.append(brti_cursor)
        brti_cursor = (brti_cursor + len(t.brti_canonical) + 7) & ~7
    sec0_logical_end = brti_cursor

    # 4. Place BRTD aligned so BRTD + 0x10 is 4KB aligned (matching vanilla & FEFW-Veyle)
    data_blk_off = ((brti_cursor + 0x10 + 0xFFF) & ~0xFFF) - 0x10
    if data_blk_off < brti_cursor:
        data_blk_off += 0x1000

    brtd_buf = bytearray(b"BRTD" + bytes(12))
    mip_abs_lists: list[list[int]] = []
    for t in textures:
        align = max(16, int(t.alignment or 512))
        cur_abs = data_blk_off + len(brtd_buf)
        pad = (-cur_abs) % align
        brtd_buf.extend(bytes(pad))
        tex_start = data_blk_off + len(brtd_buf)
        brtd_buf.extend(t.data)
        mip_abs_lists.append([tex_start + rm for rm in t.rel_mips])
    tail_pad = (-(data_blk_off + len(brtd_buf))) % 0x1000
    brtd_buf.extend(bytes(tail_pad))
    struct.pack_into("<Q", brtd_buf, 8, len(brtd_buf))

    rlt_off = data_blk_off + len(brtd_buf)

    # 5. Compute canonical _STR block-chain span: spans _STR + _DIC + alignment up to first BRTI (or BRTD when 0 textures)
    first_next_blk_off = brti_offsets[0] if tex_cnt > 0 else data_blk_off
    str_chain_span = first_next_blk_off - str_blk_off

    # Assemble [0 .. rlt_off)
    out = bytearray(rlt_off)
    out[0x40:info_ptrs_off] = template.prefix_header
    struct.pack_into(
        "<4sIIHBB",
        out,
        0,
        b"BNTX",
        0,
        template.version,
        template.bom,
        template.align_log,
        template.target_addr,
    )
    struct.pack_into(
        "<IHHII",
        out,
        0x10,
        str_data_base + cname_rel + 2,
        template.flag,
        str_blk_off,
        rlt_off,
        0,  # filled after _RLT
    )
    struct.pack_into(
        "<4sIQQQQ",
        out,
        0x20,
        template.nx_magic,
        tex_cnt,
        info_ptrs_off,
        data_blk_off,
        dict_off,
        template.mem_pool_off,
    )

    for i, bo in enumerate(brti_offsets):
        struct.pack_into("<Q", out, info_ptrs_off + i * 8, bo)

    struct.pack_into(
        "<4sIQI",
        out,
        str_blk_off,
        b"_STR",
        str_chain_span,
        str_chain_span,
        len(str_offsets) - 1,
    )
    out[str_data_base : str_data_base + len(str_pool)] = str_pool

    struct.pack_into("<4sI", out, dict_off, b"_DIC", tex_cnt)
    for ni, (ref, left, right, key_b) in enumerate(dict_nodes):
        s_rel = str_offsets[key_b.decode("utf-8")]
        struct.pack_into("<iHHQ", out, dict_off + 8 + ni * 16, ref, left, right, str_data_base + s_rel)

    # Write BRTI blocks & relocate all internal pointers; chain last BRTI cleanly to data_blk_off
    for i, t in enumerate(textures):
        bo = brti_offsets[i]
        raw = bytearray(t.brti_canonical)
        next_blk = (brti_offsets[i + 1] - bo) if i + 1 < tex_cnt else (data_blk_off - bo)
        struct.pack_into("<IQ", raw, 4, next_blk, next_blk)
        struct.pack_into("<Q", raw, 0x60, str_data_base + tname_rels[i])
        struct.pack_into("<Q", raw, 0x68, 0x20)
        struct.pack_into("<Q", raw, 0x70, bo + t.mip_rel)
        struct.pack_into("<Q", raw, 0x80, bo + t.tex_rel)
        struct.pack_into("<Q", raw, 0x88, bo + t.view_rel)
        for mi, m_abs in enumerate(mip_abs_lists[i]):
            struct.pack_into("<Q", raw, t.mip_rel + mi * 8, m_abs)
        out[bo : bo + len(raw)] = raw

    out[data_blk_off : data_blk_off + len(brtd_buf)] = brtd_buf

    # 6. Build canonical vanilla-matching 2-section _RLT (0x30 in sec1, 0x40 in sec0 when mem_pool_off != 0)
    sec0_ptrs: list[int] = [0x28, 0x38]
    if template.mem_pool_off != 0:
        sec0_ptrs.append(0x40)
    sec0_ptrs.extend(info_ptrs_off + i * 8 for i in range(tex_cnt))
    sec0_ptrs.extend(dict_off + 8 + ni * 16 + 8 for ni in range(len(dict_nodes)))
    for bo in brti_offsets:
        sec0_ptrs.extend((bo + 0x60, bo + 0x68, bo + 0x70, bo + 0x80, bo + 0x88))

    sec1_ptrs: list[int] = [0x30]
    for i, bo in enumerate(brti_offsets):
        t = textures[i]
        for mi in range(len(mip_abs_lists[i])):
            sec1_ptrs.append(bo + t.mip_rel + mi * 8)

    rlt_e0 = _pack_rlt_runs(sec0_ptrs)
    rlt_e1 = _pack_rlt_runs(sec1_ptrs)
    all_runs = rlt_e0 + rlt_e1

    rlt_buf = bytearray()
    rlt_buf.extend(struct.pack("<4sII", b"_RLT", rlt_off, 2))
    rlt_buf.extend(bytes(4))
    rlt_buf.extend(struct.pack("<QIIII", 0, 0, sec0_logical_end, 0, len(rlt_e0)))
    rlt_buf.extend(struct.pack("<QIIII", 0, data_blk_off, len(brtd_buf), len(rlt_e0), len(rlt_e1)))
    for pos, scnt, ocnt, pad in all_runs:
        rlt_buf.extend(struct.pack("<IHBB", pos, scnt, ocnt, pad))

    out.extend(rlt_buf)
    if len(out) > 0xFFFFFFFF:
        raise FaceBlockError(f"{rel_path} 重建 BNTX 文件大小超过 4GB 上限", rel_path=rel_path)
    struct.pack_into("<I", out, 0x1C, len(out))
    return bytes(out)


def build_sarc_lossless(
    entries: dict[str, bytes],
    *,
    align: int = 0x1000,
    sarc_version: int = 0x100,
    hash_key: int = 0x65,
) -> bytes:
    """Build a valid SARC archive sorted by name hash with exact alignment."""
    items = sorted(entries.items(), key=lambda kv: (_hash_sarc_name(kv[0], hash_key), kv[0]))
    sfat_nodes: list[tuple[int, int, int, int]] = []
    sfnt_bytes = bytearray()
    data_bytes = bytearray()

    for name, blob in items:
        name_off_words = len(sfnt_bytes) // 4
        if name_off_words > 0xFFFF:
            raise FaceBlockError(f"SARC 字符串表溢出：{name}")
        sfnt_bytes.extend(name.encode("utf-8") + b"\x00")
        sfnt_bytes.extend(b"\x00" * ((-len(sfnt_bytes)) % 4))

        pad = (-len(data_bytes)) % align
        data_bytes.extend(b"\x00" * pad)
        start = len(data_bytes)
        data_bytes.extend(blob)
        end = len(data_bytes)

        attr = 0x01000000 | name_off_words
        sfat_nodes.append((_hash_sarc_name(name, hash_key), attr, start, end))

    hdr_total = 0x14 + 0x0C + len(sfat_nodes) * 16 + 0x08 + len(sfnt_bytes)
    data_off = (hdr_total + align - 1) & ~(align - 1)
    file_size = data_off + len(data_bytes)

    out = bytearray()
    out.extend(struct.pack("<4sHHIII", b"SARC", 0x14, 0xFEFF, file_size, data_off, sarc_version))
    out.extend(struct.pack("<4sHHI", b"SFAT", 0x0C, len(sfat_nodes), hash_key))
    for nh, attr, start, end in sfat_nodes:
        out.extend(struct.pack("<IIII", nh, attr, start, end))
    out.extend(struct.pack("<4sHH", b"SFNT", 0x08, 0))
    out.extend(sfnt_bytes)
    out.extend(b"\x00" * (data_off - len(out)))
    out.extend(data_bytes)
    return bytes(out)


def _compress_zstd(raw: bytes, *, level: int = 3) -> bytes:
    if _zstd is None:
        raise FaceBlockError("缺少 zstandard 依赖，无法压缩 .arc.zst")
    return _zstd.ZstdCompressor(level=level).compress(raw)


# ---------------------------------------------------------------------------
# Core Three-Way Planner (shared by analyze & build)
# ---------------------------------------------------------------------------

def _format_fid_display(raw_name: str, fid_zh_lookup: Callable[[str], str | None] | None) -> str:
    if fid_zh_lookup is not None:
        zh = fid_zh_lookup(raw_name)
        if zh and zh != raw_name:
            return f"{zh}（{raw_name}）"
    return raw_name


def _blob_summary(blob: bytes | _AbsentType, *, absent_label: str) -> str:
    if blob is _ABSENT:
        return absent_label
    assert isinstance(blob, bytes)
    return f"{len(blob)} B ({hashlib.sha256(blob).hexdigest()[:8]})"


@dataclass
class _PlannedFaceCore:
    """Internal shared plan produced from parsed vanilla/A/B archives."""

    rel_path: str
    in_vanilla: bool
    in_a: bool
    in_b: bool
    van_arc: ParsedFaceArc | None
    a_arc: ParsedFaceArc | None
    b_arc: ParsedFaceArc | None
    a_raw: bytes | None
    b_raw: bytes | None
    records: list[FaceEntryRecord]
    notes: list[str]
    other_decisions: dict[str, bytes | _AbsentType]
    # For each texture name: ("fixed", ParsedTexture | _ABSENT) or ("conflict", cid, van_t, a_t, b_t)
    tex_decisions: dict[str, tuple[Any, ...]]
    template_arc: ParsedFaceArc | None
    unchanged: bool
    strategy: str


def _plan_face_core(
    rel_path: str,
    van_bytes: bytes | None,
    a_bytes: bytes | None,
    b_bytes: bytes | None,
    *,
    fid_zh_lookup: Callable[[str], str | None] | None = None,
    conflict_id_fn: Callable[[str, str, str], str] = make_face_conflict_id,
    pack_stem_fn: Callable[[str], str] = face_pack_stem,
    domain_label: str = "头像",
    status_prefix: str = "face",
    merge_strategy: str = "merge_face",
    row_display_fn: Callable[[str], str] | None = None,
) -> _PlannedFaceCore:
    in_van = van_bytes is not None
    in_a = a_bytes is not None
    in_b = b_bytes is not None
    notes: list[str] = []
    records: list[FaceEntryRecord] = []
    pack_label = f"{domain_label}包"
    resource_label = f"{domain_label}资源包"
    st_add_a = f"{status_prefix}_add_a"
    st_add_b = f"{status_prefix}_add_b"
    st_add_same = f"{status_prefix}_add_same"
    st_del_a = f"{status_prefix}_del_a"
    st_del_b = f"{status_prefix}_del_b"
    st_del_same = f"{status_prefix}_del_same"

    def _make_blk(exc: FaceBlockError) -> _PlannedFaceCore:
        rec = FaceEntryRecord(
            kind="blocker",
            sarc_entry=exc.sarc_entry or TARGET_BNTX_ENTRY,
            texture_name=exc.texture_name or Path(rel_path).name,
            row_id=exc.texture_name or Path(rel_path).name,
            row_key=exc.texture_name or Path(rel_path).name,
            row_display=exc.texture_name or Path(rel_path).name,
            field="texture",
            field_display=resource_label,
            base_display=FACE_ABSENT_VANILLA_DISPLAY if not in_van else f"原版{pack_label}",
            a_display=FACE_INHERIT_VANILLA_DISPLAY if (not in_a and in_van) else (f"Mod A {pack_label}" if in_a else FACE_ABSENT_SIDE_DISPLAY),
            b_display=FACE_INHERIT_VANILLA_DISPLAY if (not in_b and in_van) else (f"Mod B {pack_label}" if in_b else FACE_ABSENT_SIDE_DISPLAY),
            auto_result_display=None,
            status="blocker",
            reason=exc.reason,
            sort_key=(rel_path, exc.sarc_entry or "", exc.texture_name or ""),
        )
        return _PlannedFaceCore(
            rel_path=rel_path,
            in_vanilla=in_van,
            in_a=in_a,
            in_b=in_b,
            van_arc=None,
            a_arc=None,
            b_arc=None,
            a_raw=a_bytes,
            b_raw=b_bytes,
            records=[rec],
            notes=notes,
            other_decisions={},
            tex_decisions={},
            template_arc=None,
            unchanged=False,
            strategy="blocked",
        )

    # 1. Strictly parse all present archives (even on single-side / whole-pack reuse!)
    van_arc: ParsedFaceArc | None = None
    a_arc: ParsedFaceArc | None = None
    b_arc: ParsedFaceArc | None = None
    try:
        if van_bytes is not None:
            van_arc = parse_face_arc_strict(van_bytes, rel_path=rel_path, side_label="原版基线")
        if a_bytes is not None:
            a_arc = parse_face_arc_strict(a_bytes, rel_path=rel_path, side_label="Mod A")
        if b_bytes is not None:
            b_arc = parse_face_arc_strict(b_bytes, rel_path=rel_path, side_label="Mod B")
    except FaceBlockError as exc:
        return _make_blk(exc)

    # 2. Case: No vanilla baseline archive exists
    if van_arc is None:
        if a_arc is not None and b_arc is None:
            tex_dec = {t.name: ("fixed", t) for t in a_arc.bntx.textures}
            other_dec: dict[str, bytes | _AbsentType] = dict(a_arc.other_entries)
            rec = FaceEntryRecord(
                kind="auto",
                sarc_entry=TARGET_BNTX_ENTRY,
                texture_name="",
                row_id="pack_new_a",
                row_key=Path(rel_path).name,
                row_display=f"{pack_stem_fn(rel_path)}（新增整包，{len(a_arc.bntx.textures)} 张贴图）",
                field="pack",
                field_display=pack_label,
                base_display=FACE_ABSENT_VANILLA_DISPLAY,
                a_display=f"新增整包（{len(a_arc.bntx.textures)} 张）",
                b_display=FACE_ABSENT_SIDE_DISPLAY,
                auto_result_display=f"保留 Mod A 整包（{len(a_arc.bntx.textures)} 张）",
                status=st_add_a,
                reason=f"原版不存在此{pack_label}，仅 Mod A 提供且结构校验通过，整包保留。",
                base_absent=True,
                sort_key=(rel_path, TARGET_BNTX_ENTRY, ""),
            )
            return _PlannedFaceCore(
                rel_path=rel_path,
                in_vanilla=False,
                in_a=True,
                in_b=False,
                van_arc=None,
                a_arc=a_arc,
                b_arc=None,
                a_raw=a_bytes,
                b_raw=None,
                records=[rec],
                notes=notes,
                other_decisions=other_dec,
                tex_decisions=tex_dec,
                template_arc=a_arc,
                unchanged=False,
                strategy="copy_a",
            )
        if b_arc is not None and a_arc is None:
            tex_dec = {t.name: ("fixed", t) for t in b_arc.bntx.textures}
            other_dec = dict(b_arc.other_entries)
            rec = FaceEntryRecord(
                kind="auto",
                sarc_entry=TARGET_BNTX_ENTRY,
                texture_name="",
                row_id="pack_new_b",
                row_key=Path(rel_path).name,
                row_display=f"{pack_stem_fn(rel_path)}（新增整包，{len(b_arc.bntx.textures)} 张贴图）",
                field="pack",
                field_display=pack_label,
                base_display=FACE_ABSENT_VANILLA_DISPLAY,
                a_display=FACE_ABSENT_SIDE_DISPLAY,
                b_display=f"新增整包（{len(b_arc.bntx.textures)} 张）",
                auto_result_display=f"保留 Mod B 整包（{len(b_arc.bntx.textures)} 张）",
                status=st_add_b,
                reason=f"原版不存在此{pack_label}，仅 Mod B 提供且结构校验通过，整包保留。",
                base_absent=True,
                sort_key=(rel_path, TARGET_BNTX_ENTRY, ""),
            )
            return _PlannedFaceCore(
                rel_path=rel_path,
                in_vanilla=False,
                in_a=False,
                in_b=True,
                van_arc=None,
                a_arc=None,
                b_arc=b_arc,
                a_raw=None,
                b_raw=b_bytes,
                records=[rec],
                notes=notes,
                other_decisions=other_dec,
                tex_decisions=tex_dec,
                template_arc=b_arc,
                unchanged=False,
                strategy="copy_b",
            )
        assert a_arc is not None and b_arc is not None
        if arcs_semantically_equal(a_arc, b_arc):
            tex_dec = {t.name: ("fixed", t) for t in a_arc.bntx.textures}
            other_dec = dict(a_arc.other_entries)
            rec = FaceEntryRecord(
                kind="auto",
                sarc_entry=TARGET_BNTX_ENTRY,
                texture_name="",
                row_id="pack_new_same",
                row_key=Path(rel_path).name,
                row_display=f"{pack_stem_fn(rel_path)}（两侧同新增整包，{len(a_arc.bntx.textures)} 张贴图）",
                field="pack",
                field_display=pack_label,
                base_display=FACE_ABSENT_VANILLA_DISPLAY,
                a_display=f"新增整包（{len(a_arc.bntx.textures)} 张）",
                b_display=f"新增整包（{len(b_arc.bntx.textures)} 张）",
                auto_result_display=f"两侧语义一致，保留一份（{len(a_arc.bntx.textures)} 张）",
                status=st_add_same,
                reason=f"原版不存在此{pack_label}，Mod A 与 Mod B 语义完全一致且结构校验通过，保留一份。",
                base_absent=True,
                sort_key=(rel_path, TARGET_BNTX_ENTRY, ""),
            )
            return _PlannedFaceCore(
                rel_path=rel_path,
                in_vanilla=False,
                in_a=True,
                in_b=True,
                van_arc=None,
                a_arc=a_arc,
                b_arc=b_arc,
                a_raw=a_bytes,
                b_raw=b_bytes,
                records=[rec],
                notes=notes,
                other_decisions=other_dec,
                tex_decisions=tex_dec,
                template_arc=a_arc,
                unchanged=False,
                strategy="copy_same",
            )
        # Both present without vanilla and semantically different -> BLOCK
        return _make_blk(
            FaceBlockError(
                f"未找到原版{pack_label} {rel_path}，且 Mod A（{len(a_arc.bntx.textures)} 张）与 "
                f"Mod B（{len(b_arc.bntx.textures)} 张）内容不同；请在「设置游戏素材目录 (RomFS)…」"
                f"指定包含该原版{pack_label}的只读 RomFS 目录后重新分析，避免将两份完整替换包误判为纯新增集合。",
                rel_path=rel_path,
                sarc_entry=TARGET_BNTX_ENTRY,
            )
        )

    # 3. Vanilla archive is present; whole-pack absent side inherits vanilla
    eff_a = a_arc if a_arc is not None else van_arc
    eff_b = b_arc if b_arc is not None else van_arc

    # Validate container compatibility across present sides
    for side_lbl, side_arc in (("Mod A", a_arc), ("Mod B", b_arc)):
        if side_arc is not None and side_arc.bntx.container_sig != van_arc.bntx.container_sig:
            return _make_blk(
                FaceBlockError(
                    f"{side_lbl} 的 {rel_path} [{TARGET_BNTX_ENTRY}] BNTX 容器头与原版不兼容"
                    f"（版本/平台/容器名或头结构不一致），已阻断合并",
                    source_label=side_lbl,
                    rel_path=rel_path,
                    sarc_entry=TARGET_BNTX_ENTRY,
                )
            )
        if side_arc is not None and (
            side_arc.sarc_version != van_arc.sarc_version or side_arc.sarc_hash_key != van_arc.sarc_hash_key
        ):
            return _make_blk(
                FaceBlockError(
                    f"{side_lbl} 的 {rel_path} SARC 容器版本或哈希乘子与原版不兼容，已阻断合并",
                    source_label=side_lbl,
                    rel_path=rel_path,
                )
            )

    # 4. Three-way compare non-target SARC members by exact internal path
    other_names = sorted(
        set(van_arc.other_entries) | set(eff_a.other_entries) | set(eff_b.other_entries)
    )
    other_decisions: dict[str, bytes | _AbsentType] = {}
    has_blocker = False

    for ename in other_names:
        vb: bytes | _AbsentType = van_arc.other_entries.get(ename, _ABSENT)
        ab: bytes | _AbsentType = eff_a.other_entries.get(ename, _ABSENT)
        bb: bytes | _AbsentType = eff_b.other_entries.get(ename, _ABSENT)

        a_eq_v = ab == vb
        b_eq_v = bb == vb
        a_eq_b = ab == bb

        if a_eq_v and b_eq_v:
            other_decisions[ename] = vb
            continue

        a_abs_lbl = FACE_INHERIT_VANILLA_DISPLAY if not in_a else (FACE_DELETED_DISPLAY if vb is not _ABSENT else FACE_ABSENT_SIDE_DISPLAY)
        b_abs_lbl = FACE_INHERIT_VANILLA_DISPLAY if not in_b else (FACE_DELETED_DISPLAY if vb is not _ABSENT else FACE_ABSENT_SIDE_DISPLAY)
        base_disp = _blob_summary(vb, absent_label=FACE_ABSENT_VANILLA_DISPLAY)
        a_disp = FACE_INHERIT_VANILLA_DISPLAY if not in_a else _blob_summary(ab, absent_label=a_abs_lbl)
        b_disp = FACE_INHERIT_VANILLA_DISPLAY if not in_b else _blob_summary(bb, absent_label=b_abs_lbl)

        if a_eq_b:
            other_decisions[ename] = ab
            st = st_add_same if vb is _ABSENT else (st_del_same if ab is _ABSENT else "auto_same")
            res_disp = FACE_DELETED_DISPLAY if ab is _ABSENT else f"两侧一致：{_blob_summary(ab, absent_label='')}"
            records.append(
                FaceEntryRecord(
                    kind="auto",
                    sarc_entry=ename,
                    texture_name=ename,
                    row_id=f"sarc_entry:{ename}",
                    row_key=ename,
                    row_display=f"附加成员：{ename}",
                    field="sarc_entry",
                    field_display="SARC 成员",
                    base_display=base_disp,
                    a_display=a_disp,
                    b_display=b_disp,
                    auto_result_display=res_disp,
                    status=st,
                    reason=f"SARC 附加成员 {ename} 在 Mod A 与 Mod B 变更一致。",
                    base_absent=(vb is _ABSENT),
                    sort_key=(rel_path, ename, ""),
                )
            )
        elif a_eq_v:
            other_decisions[ename] = bb
            st = st_add_b if vb is _ABSENT else (st_del_b if bb is _ABSENT else "auto_b")
            res_disp = FACE_DELETED_DISPLAY if bb is _ABSENT else f"采用 B：{_blob_summary(bb, absent_label='')}"
            records.append(
                FaceEntryRecord(
                    kind="auto",
                    sarc_entry=ename,
                    texture_name=ename,
                    row_id=f"sarc_entry:{ename}",
                    row_key=ename,
                    row_display=f"附加成员：{ename}",
                    field="sarc_entry",
                    field_display="SARC 成员",
                    base_display=base_disp,
                    a_display=a_disp,
                    b_display=b_disp,
                    auto_result_display=res_disp,
                    status=st,
                    reason=f"SARC 附加成员 {ename} 仅 Mod B 有变更。",
                    base_absent=(vb is _ABSENT),
                    sort_key=(rel_path, ename, ""),
                )
            )
        elif b_eq_v:
            other_decisions[ename] = ab
            st = st_add_a if vb is _ABSENT else (st_del_a if ab is _ABSENT else "auto_a")
            res_disp = FACE_DELETED_DISPLAY if ab is _ABSENT else f"采用 A：{_blob_summary(ab, absent_label='')}"
            records.append(
                FaceEntryRecord(
                    kind="auto",
                    sarc_entry=ename,
                    texture_name=ename,
                    row_id=f"sarc_entry:{ename}",
                    row_key=ename,
                    row_display=f"附加成员：{ename}",
                    field="sarc_entry",
                    field_display="SARC 成员",
                    base_display=base_disp,
                    a_display=a_disp,
                    b_display=b_disp,
                    auto_result_display=res_disp,
                    status=st,
                    reason=f"SARC 附加成员 {ename} 仅 Mod A 有变更。",
                    base_absent=(vb is _ABSENT),
                    sort_key=(rel_path, ename, ""),
                )
            )
        else:
            has_blocker = True
            records.append(
                FaceEntryRecord(
                    kind="blocker",
                    sarc_entry=ename,
                    texture_name=ename,
                    row_id=f"sarc_entry:{ename}",
                    row_key=ename,
                    row_display=f"附加成员：{ename}",
                    field="sarc_entry",
                    field_display="SARC 成员",
                    base_display=base_disp,
                    a_display=a_disp,
                    b_display=b_disp,
                    auto_result_display=None,
                    status="blocker",
                    reason=(
                        f"{rel_path} 内的非目标 SARC 成员 {ename} 在 Mod A 与 Mod B 中变更冲突，"
                        f"{domain_label}合并仅支持对主贴图容器逐贴图处理，已阻断导出。"
                    ),
                    base_absent=(vb is _ABSENT),
                    sort_key=(rel_path, ename, ""),
                )
            )

    # 5. Per-texture three-way comparison in `timg/__Combined.bntx`
    all_tex_names = sorted(
        set(van_arc.bntx.texture_by_name)
        | set(eff_a.bntx.texture_by_name)
        | set(eff_b.bntx.texture_by_name)
    )
    tex_decisions: dict[str, tuple[Any, ...]] = {}

    for tname in all_tex_names:
        vt: ParsedTexture | _AbsentType = van_arc.bntx.texture_by_name.get(tname, _ABSENT)
        at: ParsedTexture | _AbsentType = eff_a.bntx.texture_by_name.get(tname, _ABSENT)
        bt: ParsedTexture | _AbsentType = eff_b.bntx.texture_by_name.get(tname, _ABSENT)

        a_eq_v = textures_semantically_equal(at, vt)
        b_eq_v = textures_semantically_equal(bt, vt)
        a_eq_b = textures_semantically_equal(at, bt)

        if a_eq_v and b_eq_v:
            tex_decisions[tname] = ("fixed", vt)
            continue

        # Build lightweight summaries for UI & detail text (zero pixel blobs retained)
        base_sum = (
            vt.to_summary(state="present")
            if isinstance(vt, ParsedTexture)
            else FaceTextureSummary(state="absent_vanilla", name=tname)
        )
        if not in_a:
            a_sum = (
                vt.to_summary(state="inherited_vanilla")
                if isinstance(vt, ParsedTexture)
                else FaceTextureSummary(state="absent_side", name=tname)
            )
        elif isinstance(at, ParsedTexture):
            a_sum = at.to_summary(state="present")
        else:
            a_sum = FaceTextureSummary(
                state="deleted" if isinstance(vt, ParsedTexture) else "absent_side",
                name=tname,
            )

        if not in_b:
            b_sum = (
                vt.to_summary(state="inherited_vanilla")
                if isinstance(vt, ParsedTexture)
                else FaceTextureSummary(state="absent_side", name=tname)
            )
        elif isinstance(bt, ParsedTexture):
            b_sum = bt.to_summary(state="present")
        else:
            b_sum = FaceTextureSummary(
                state="deleted" if isinstance(vt, ParsedTexture) else "absent_side",
                name=tname,
            )

        diffs = describe_texture_diffs(vt, at, bt)
        row_disp = row_display_fn(tname) if row_display_fn is not None else _format_fid_display(tname, fid_zh_lookup)

        if a_eq_b:
            tex_decisions[tname] = ("fixed", at)
            if vt is _ABSENT:
                st = st_add_same
                res_disp = f"两侧同新增：{a_sum.short_display()}"
                reason = f"Mod A 与 Mod B 均新增了相同内容的贴图 {tname}。"
            elif at is _ABSENT:
                st = st_del_same
                res_disp = FACE_DELETED_DISPLAY
                reason = f"Mod A 与 Mod B 均从此{pack_label}删除了贴图 {tname}。"
            else:
                st = "auto_same"
                res_disp = f"两侧一致：{a_sum.short_display()}"
                reason = f"Mod A 与 Mod B 对贴图 {tname} 做出了完全一致的修改。"
            records.append(
                FaceEntryRecord(
                    kind="auto",
                    sarc_entry=TARGET_BNTX_ENTRY,
                    texture_name=tname,
                    row_id=tname,
                    row_key=tname,
                    row_display=row_disp,
                    field="texture",
                    field_display="贴图",
                    base_display=base_sum.short_display(),
                    a_display=a_sum.short_display(),
                    b_display=b_sum.short_display(),
                    auto_result_display=res_disp,
                    status=st,
                    reason=reason,
                    base_absent=(vt is _ABSENT),
                    base_summary=base_sum,
                    a_summary=a_sum,
                    b_summary=b_sum,
                    diff_attrs=diffs,
                    sort_key=(rel_path, TARGET_BNTX_ENTRY, tname),
                )
            )
        elif a_eq_v:
            tex_decisions[tname] = ("fixed", bt)
            if vt is _ABSENT:
                st = st_add_b
                res_disp = f"新增(B)：{b_sum.short_display()}"
                reason = f"仅 Mod B 新增了贴图 {tname}。"
            elif bt is _ABSENT:
                st = st_del_b
                res_disp = FACE_DELETED_DISPLAY
                reason = f"仅 Mod B 从此{pack_label}删除了贴图 {tname}。"
            else:
                st = "auto_b"
                res_disp = f"采用 B：{b_sum.short_display()}"
                reason = f"仅 Mod B 修改了贴图 {tname}。"
            records.append(
                FaceEntryRecord(
                    kind="auto",
                    sarc_entry=TARGET_BNTX_ENTRY,
                    texture_name=tname,
                    row_id=tname,
                    row_key=tname,
                    row_display=row_disp,
                    field="texture",
                    field_display="贴图",
                    base_display=base_sum.short_display(),
                    a_display=a_sum.short_display(),
                    b_display=b_sum.short_display(),
                    auto_result_display=res_disp,
                    status=st,
                    reason=reason,
                    base_absent=(vt is _ABSENT),
                    base_summary=base_sum,
                    a_summary=a_sum,
                    b_summary=b_sum,
                    diff_attrs=diffs,
                    sort_key=(rel_path, TARGET_BNTX_ENTRY, tname),
                )
            )
        elif b_eq_v:
            tex_decisions[tname] = ("fixed", at)
            if vt is _ABSENT:
                st = st_add_a
                res_disp = f"新增(A)：{a_sum.short_display()}"
                reason = f"仅 Mod A 新增了贴图 {tname}。"
            elif at is _ABSENT:
                st = st_del_a
                res_disp = FACE_DELETED_DISPLAY
                reason = f"仅 Mod A 从此{pack_label}删除了贴图 {tname}。"
            else:
                st = "auto_a"
                res_disp = f"采用 A：{a_sum.short_display()}"
                reason = f"仅 Mod A 修改了贴图 {tname}。"
            records.append(
                FaceEntryRecord(
                    kind="auto",
                    sarc_entry=TARGET_BNTX_ENTRY,
                    texture_name=tname,
                    row_id=tname,
                    row_key=tname,
                    row_display=row_disp,
                    field="texture",
                    field_display="贴图",
                    base_display=base_sum.short_display(),
                    a_display=a_sum.short_display(),
                    b_display=b_sum.short_display(),
                    auto_result_display=res_disp,
                    status=st,
                    reason=reason,
                    base_absent=(vt is _ABSENT),
                    base_summary=base_sum,
                    a_summary=a_sum,
                    b_summary=b_sum,
                    diff_attrs=diffs,
                    sort_key=(rel_path, TARGET_BNTX_ENTRY, tname),
                )
            )
        else:
            cid = conflict_id_fn(rel_path, TARGET_BNTX_ENTRY, tname)
            tex_decisions[tname] = ("conflict", cid, vt, at, bt)
            if vt is _ABSENT:
                reason = f"Mod A 与 Mod B 均新增了同名贴图 {tname}，但内容或属性不同。"
            elif at is _ABSENT:
                reason = f"Mod A 从此{pack_label}删除了贴图 {tname}，而 Mod B 修改了该贴图。"
            elif bt is _ABSENT:
                reason = f"Mod A 修改了贴图 {tname}，而 Mod B 从此{pack_label}删除了该贴图。"
            else:
                diff_txt = f"（差异：{'、'.join(diffs)}）" if diffs else ""
                reason = f"Mod A 与 Mod B 对贴图 {tname} 做出了不同修改{diff_txt}。"
            records.append(
                FaceEntryRecord(
                    kind="conflict",
                    sarc_entry=TARGET_BNTX_ENTRY,
                    texture_name=tname,
                    row_id=tname,
                    row_key=tname,
                    row_display=row_disp,
                    field="texture",
                    field_display="贴图",
                    base_display=base_sum.short_display(),
                    a_display=a_sum.short_display(),
                    b_display=b_sum.short_display(),
                    auto_result_display=None,
                    status="conflict",
                    reason=reason,
                    conflict_id=cid,
                    base_absent=(vt is _ABSENT),
                    base_summary=base_sum,
                    a_summary=a_sum,
                    b_summary=b_sum,
                    diff_attrs=diffs,
                    sort_key=(rel_path, TARGET_BNTX_ENTRY, tname),
                )
            )

    records.sort(key=lambda r: r.sort_key)

    if not records:
        return _PlannedFaceCore(
            rel_path=rel_path,
            in_vanilla=True,
            in_a=in_a,
            in_b=in_b,
            van_arc=van_arc,
            a_arc=a_arc,
            b_arc=b_arc,
            a_raw=a_bytes,
            b_raw=b_bytes,
            records=[],
            notes=notes,
            other_decisions=other_decisions,
            tex_decisions=tex_decisions,
            template_arc=van_arc,
            unchanged=True,
            strategy="skip_unchanged",
        )

    if has_blocker:
        strat = "blocked"
    else:
        has_conf = any(r.kind == "conflict" for r in records)
        if not has_conf:
            # Determine if auto result matches a single whole source semantically
            exp_preview = _resolve_expected_from_core(
                van_arc, other_decisions, tex_decisions, {}
            )
            if a_arc is not None and _arc_matches_expected(a_arc, exp_preview):
                strat = "copy_same" if (b_arc is not None and _arc_matches_expected(b_arc, exp_preview)) else "copy_a"
            elif b_arc is not None and _arc_matches_expected(b_arc, exp_preview):
                strat = "copy_b"
            else:
                strat = merge_strategy
        else:
            strat = merge_strategy

    return _PlannedFaceCore(
        rel_path=rel_path,
        in_vanilla=True,
        in_a=in_a,
        in_b=in_b,
        van_arc=van_arc,
        a_arc=a_arc,
        b_arc=b_arc,
        a_raw=a_bytes,
        b_raw=b_bytes,
        records=records,
        notes=notes,
        other_decisions=other_decisions,
        tex_decisions=tex_decisions,
        template_arc=van_arc,
        unchanged=False,
        strategy=strat,
    )


def _resolve_textures_and_expected(
    template_arc: ParsedFaceArc,
    other_decisions: dict[str, bytes | _AbsentType],
    tex_decisions: dict[str, tuple[Any, ...]],
    choices: dict[str, str],
    *,
    rel_path: str = "",
) -> tuple[dict[str, bytes], list[ParsedTexture], ExpectedFaceArc]:
    """Apply user choices to core decisions and produce `(final_other_entries, final_textures, expected_arc)`."""
    final_other: dict[str, bytes] = {
        k: v for k, v in other_decisions.items() if isinstance(v, bytes)
    }

    chosen_by_name: dict[str, ParsedTexture] = {}
    for tname, dec in tex_decisions.items():
        tag = dec[0]
        if tag == "fixed":
            tex = dec[1]
            if isinstance(tex, ParsedTexture):
                chosen_by_name[tname] = tex
        else:
            _, cid, vt, at, bt = dec
            ch = choices.get(cid)
            if ch not in VALID_CHOICES:
                raise FaceUnresolvedConflictError(
                    f"{rel_path} 贴图冲突 {tname} 缺少有效选择（当前={ch!r}）"
                )
            picked = at if ch == CHOICE_A else (bt if ch == CHOICE_B else vt)
            if isinstance(picked, ParsedTexture):
                chosen_by_name[tname] = picked

    # Preserve vanilla relative order for surviving textures; append newly added sorted by raw texture name
    final_textures: list[ParsedTexture] = []
    seen: set[str] = set()
    for orig_name in template_arc.bntx.texture_order:
        if orig_name in chosen_by_name:
            final_textures.append(chosen_by_name[orig_name])
            seen.add(orig_name)
    for added_name in sorted(chosen_by_name):
        if added_name not in seen:
            final_textures.append(chosen_by_name[added_name])
            seen.add(added_name)

    other_digests = {
        k: (len(v), hashlib.sha256(v).hexdigest())
        for k, v in final_other.items()
    }
    exp_textures = {
        t.name: ExpectedTexture(
            name=t.name,
            data_len=len(t.data),
            data_sha256=t.data_sha256,
            attr_sha256=t.attr_sha256,
            semantic_attr_key=t.semantic_attr_key,
        )
        for t in final_textures
    }
    exp_str_set = frozenset(
        s for s in (template_arc.bntx.container_name, *(t.name for t in final_textures)) if s != ""
    )
    expected_arc = ExpectedFaceArc(
        other_entries_digests=other_digests,
        bntx_container_sig=template_arc.bntx.container_sig,
        texture_order=tuple(t.name for t in final_textures),
        textures=exp_textures,
        expected_str_count=len(exp_str_set),
        expected_str_set=exp_str_set,
    )
    return final_other, final_textures, expected_arc


def _resolve_expected_from_core(
    template_arc: ParsedFaceArc,
    other_decisions: dict[str, bytes | _AbsentType],
    tex_decisions: dict[str, tuple[Any, ...]],
    choices: dict[str, str],
) -> ExpectedFaceArc:
    _fo, _ft, exp = _resolve_textures_and_expected(
        template_arc, other_decisions, tex_decisions, choices
    )
    return exp


# ---------------------------------------------------------------------------
# Public Entry Points: Analyze, Build, Readback Verify, On-Demand Decode
# ---------------------------------------------------------------------------

def analyze_face_merge(
    rel_path: str,
    van_bytes: bytes | None,
    a_bytes: bytes | None,
    b_bytes: bytes | None,
    *,
    fid_zh_lookup: Callable[[str], str | None] | None = None,
) -> FaceAnalysisResult:
    """Analyze a single `Layout/Textures/Face*.arc.zst` archive without retaining pixel blobs."""
    core = _plan_face_core(
        rel_path,
        van_bytes,
        a_bytes,
        b_bytes,
        fid_zh_lookup=fid_zh_lookup,
    )
    return FaceAnalysisResult(
        rel_path=rel_path,
        in_vanilla=core.in_vanilla,
        in_a=core.in_a,
        in_b=core.in_b,
        unchanged=core.unchanged,
        strategy=core.strategy,
        records=core.records,
        notes=core.notes,
        vanilla_tex_count=len(core.van_arc.bntx.textures) if core.van_arc is not None else 0,
        a_tex_count=len(core.a_arc.bntx.textures) if core.a_arc is not None else 0,
        b_tex_count=len(core.b_arc.bntx.textures) if core.b_arc is not None else 0,
    )


def _build_merged_arc_from_core(
    core: _PlannedFaceCore,
    choices: dict[str, str],
) -> FaceBuildResult:
    """Apply user conflict choices to a planned `_PlannedFaceCore` and build/reuse the archive."""
    rel_path = core.rel_path
    if core.strategy == "blocked":
        reasons = "; ".join(r.reason for r in core.records if r.kind == "blocker")
        raise FaceBlockError(reasons or f"{rel_path} 存在阻断项，无法构建", rel_path=rel_path)
    assert core.template_arc is not None

    final_other, final_textures, expected_arc = _resolve_textures_and_expected(
        core.template_arc,
        core.other_decisions,
        core.tex_decisions,
        choices,
        rel_path=rel_path,
    )

    # 1. Vanilla-equivalence omission (never resurrect vanilla if deletions changed or emptied the pack!)
    if core.van_arc is not None and _arc_matches_expected(core.van_arc, expected_arc):
        return FaceBuildResult(
            rel_path=rel_path,
            omitted=True,
            zst_bytes=None,
            used_source_fast_path=None,
            expected_arc=expected_arc,
            texture_count=len(final_textures),
            is_new_file=False,
        )

    # 2. Whole-source verbatim reuse when semantically identical to Mod A or Mod B
    if core.a_arc is not None and core.a_raw is not None and _arc_matches_expected(core.a_arc, expected_arc):
        return FaceBuildResult(
            rel_path=rel_path,
            omitted=False,
            zst_bytes=core.a_raw,
            used_source_fast_path="A",
            expected_arc=_parsed_arc_to_expected(core.a_arc),
            texture_count=len(core.a_arc.bntx.textures),
            is_new_file=(core.van_arc is None),
        )
    if core.b_arc is not None and core.b_raw is not None and _arc_matches_expected(core.b_arc, expected_arc):
        return FaceBuildResult(
            rel_path=rel_path,
            omitted=False,
            zst_bytes=core.b_raw,
            used_source_fast_path="B",
            expected_arc=_parsed_arc_to_expected(core.b_arc),
            texture_count=len(core.b_arc.bntx.textures),
            is_new_file=(core.van_arc is None),
        )

    # 3. Cross-source lossless rebuild using vanilla/template container metadata
    rebuilt_bntx = build_bntx_lossless(
        core.template_arc.bntx,
        final_textures,
        rel_path=rel_path,
    )
    out_entries = dict(final_other)
    out_entries[TARGET_BNTX_ENTRY] = rebuilt_bntx
    rebuilt_sarc = build_sarc_lossless(
        out_entries,
        align=core.template_arc.sarc_align,
        sarc_version=core.template_arc.sarc_version,
        hash_key=core.template_arc.sarc_hash_key,
    )
    rebuilt_zst = _compress_zstd(rebuilt_sarc, level=3)

    return FaceBuildResult(
        rel_path=rel_path,
        omitted=False,
        zst_bytes=rebuilt_zst,
        used_source_fast_path=None,
        expected_arc=expected_arc,
        texture_count=len(final_textures),
        is_new_file=(core.van_arc is None),
    )


def build_merged_face_arc(
    rel_path: str,
    van_bytes: bytes | None,
    a_bytes: bytes | None,
    b_bytes: bytes | None,
    choices: dict[str, str],
) -> FaceBuildResult:
    """Apply user conflict choices and build the merged `Face*.arc.zst` archive + expected manifest."""
    core = _plan_face_core(rel_path, van_bytes, a_bytes, b_bytes)
    return _build_merged_arc_from_core(core, choices)


def verify_face_arc_readback(
    rel_path: str,
    staged_path: Path | None,
    build_res: FaceBuildResult,
    *,
    van_path: Path | None = None,
    label: str = "头像",
) -> None:
    """Independently re-read and verify a staged Face/Icon `*.arc.zst` (or omitted vanilla baseline) from disk."""
    expected = build_res.expected_arc
    if build_res.omitted:
        if staged_path is not None and staged_path.exists():
            raise FaceReadbackError(
                f"{label}回读核对失败：{rel_path} 预期恢复为原版并省略写出，但暂存路径存在文件：{staged_path}"
            )
        if van_path is None or not van_path.is_file():
            raise FaceReadbackError(
                f"{label}回读核对失败：{rel_path} 省略写出时缺少有效的原版基线文件用于核对"
            )
        try:
            van_parsed = parse_face_arc_strict(
                van_path.read_bytes(),
                rel_path=rel_path,
                side_label="原版回读",
            )
        except FaceBlockError as exc:
            raise FaceReadbackError(f"{label}回读核对失败（原版解析错误）：{exc.reason}") from exc
        if not _arc_matches_expected(van_parsed, expected):
            raise FaceReadbackError(
                f"{label}回读核对失败：{rel_path} 省略写出后原版基线内容与预期合并结果不一致"
            )
        return

    if staged_path is None or not staged_path.is_file():
        raise FaceReadbackError(f"{label}回读核对失败：暂存目录缺少预期输出的 {rel_path}")

    rebuilt = build_res.used_source_fast_path is None
    try:
        disk_raw = staged_path.read_bytes()
        parsed = parse_face_arc_strict(
            disk_raw,
            rel_path=rel_path,
            side_label="暂存输出回读",
            require_resdic_lookup=rebuilt,
            require_canonical_rlt=rebuilt,
        )
    except FaceBlockError as exc:
        raise FaceReadbackError(f"{label}回读核对失败（结构/索引/重定位校验未通过）：{exc.reason}") from exc

    # Verify exact SARC member set & non-target member contents
    actual_others = set(parsed.other_entries.keys())
    exp_others = set(expected.other_entries_digests.keys())
    if actual_others != exp_others:
        raise FaceReadbackError(
            f"{label}回读核对失败：{rel_path} 非目标 SARC 成员集合不符："
            f"预期={sorted(exp_others)}，实际={sorted(actual_others)}"
        )
    for ename, (elen, esha) in expected.other_entries_digests.items():
        blob = parsed.other_entries[ename]
        if len(blob) != elen or hashlib.sha256(blob).hexdigest() != esha:
            raise FaceReadbackError(
                f"{label}回读核对失败：{rel_path} 非目标 SARC 成员 {ename} 内容被篡改或不一致"
            )

    if parsed.bntx.container_sig != expected.bntx_container_sig:
        raise FaceReadbackError(f"{label}回读核对失败：{rel_path} BNTX 容器头元数据与预期不一致")

    if rebuilt and parsed.bntx.texture_order != expected.texture_order:
        raise FaceReadbackError(
            f"{label}回读核对失败：{rel_path} 重建 BNTX 贴图顺序与预期不一致"
            f"（预期 {len(expected.texture_order)} 张，实际 {len(parsed.bntx.texture_order)} 张）"
        )
    if expected.expected_str_count is not None and parsed.bntx.str_count != expected.expected_str_count:
        raise FaceReadbackError(
            f"{label}回读核对失败：{rel_path} BNTX _STR 字符串数量与预期不一致"
            f"（预期 {expected.expected_str_count}，实际 {parsed.bntx.str_count}）"
        )
    if expected.expected_str_set is not None:
        actual_str_set = frozenset(parsed.bntx.str_pool_strings)
        if actual_str_set != expected.expected_str_set:
            raise FaceReadbackError(
                f"{label}回读核对失败：{rel_path} BNTX _STR 字符串集合与预期不一致"
                f"（预期 {len(expected.expected_str_set)} 项，实际 {len(actual_str_set)} 项）"
            )

    actual_names = set(parsed.bntx.texture_by_name.keys())
    exp_names = set(expected.textures.keys())
    if actual_names != exp_names:
        missing = sorted(exp_names - actual_names)[:5]
        extra = sorted(actual_names - exp_names)[:5]
        raise FaceReadbackError(
            f"{label}回读核对失败：{rel_path} 贴图名集合不符（缺少={missing}，多余={extra}）"
        )

    for tname, etex in expected.textures.items():
        atex = parsed.bntx.texture_by_name[tname]
        if len(atex.data) != etex.data_len or atex.data_sha256 != etex.data_sha256:
            raise FaceReadbackError(
                f"{label}回读核对失败：{rel_path} 贴图 {tname} 原始纹理数据不一致"
                f"（预期 {etex.data_len}B/{etex.data_sha256[:12]}，实际 {len(atex.data)}B/{atex.data_sha256[:12]}）"
            )
        if atex.attr_sha256 != etex.attr_sha256 or atex.semantic_attr_key != etex.semantic_attr_key:
            raise FaceReadbackError(
                f"{label}回读核对失败：{rel_path} 贴图 {tname} 有效属性不一致"
                f"（预期 {etex.attr_sha256[:12]}，实际 {atex.attr_sha256[:12]}）"
            )


# ---------------------------------------------------------------------------
# Headless On-Demand Single-Texture Decoder (Zero Tk, Zero Fallback)
# ---------------------------------------------------------------------------

def _effective_block_height_gobs(height_blks: int, blk_height_log2: int) -> int:
    bh = 1 << max(0, min(blk_height_log2, 5))
    while bh > 1 and (bh // 2) * 8 >= height_blks:
        bh //= 2
    return bh


def _deswizzle_tegra_block_linear(
    data: bytes,
    width_blks: int,
    height_blks: int,
    bpp: int,
    blk_height_log2: int,
    *,
    tile_mode: int = 0,
    switch2: bool = True,
) -> bytes:
    row_bytes = width_blks * bpp
    if tile_mode not in (0, 1):
        raise ValueError(f"不支持的 BNTX 平铺布局 tile_mode={tile_mode}")

    if tile_mode == 1:
        pitch = (row_bytes + 63) & ~63
        if pitch * height_blks > len(data):
            pitch = row_bytes
        if pitch * height_blks > len(data):
            raise ValueError(
                f"纹理线性数据长度不足：需要至少 {pitch * height_blks} B，实际 {len(data)} B"
            )
        out = bytearray(row_bytes * height_blks)
        for y in range(height_blks):
            s = y * pitch
            d = y * row_bytes
            out[d : d + row_bytes] = data[s : s + row_bytes]
        return bytes(out)

    width_gobs = (row_bytes + 63) // 64
    bh_gobs = _effective_block_height_gobs(height_blks, blk_height_log2)
    declared_bh = 1 << max(0, min(blk_height_log2, 5))
    height_gobs_decl = ((height_blks + 7) // 8 + declared_bh - 1) // declared_bh * declared_bh
    if width_gobs * height_gobs_decl * 512 <= len(data):
        bh_gobs = declared_bh
    height_gobs_eff = ((height_blks + 7) // 8 + bh_gobs - 1) // bh_gobs * bh_gobs
    min_required = width_gobs * height_gobs_eff * 512
    if len(data) < min_required:
        raise ValueError(
            f"纹理 Tegra 块数据长度不足：需要至少 {min_required} B，实际 {len(data)} B"
        )

    out = bytearray(row_bytes * height_blks)
    data_len = len(data)
    mv_src = memoryview(data)
    mv_dst = memoryview(out)

    if bpp == 16:
        x_gob_off = [((x * 16) >> 6) * bh_gobs * 512 for x in range(width_blks)]
        if switch2:
            x_in_gob = [(((x * 16) & 0x20) << 3) | (((x * 16) & 0x10) << 2) for x in range(width_blks)]
        else:
            x_in_gob = [(((x * 16) & 0x20) << 3) | (((x * 16) & 0x10) << 1) for x in range(width_blks)]
        for y in range(height_blks):
            gob_y = y >> 3
            block_y = gob_y // bh_gobs
            gob_in_blk = gob_y - block_y * bh_gobs
            y_base = (block_y * width_gobs * bh_gobs + gob_in_blk) * 512
            if switch2:
                y_in_gob = ((y & 0x04) << 5) | ((y & 0x03) << 4)
            else:
                y_in_gob = ((y & 0x06) << 5) | ((y & 0x01) << 4)
            row_base = y_base + y_in_gob
            dst_row = y * row_bytes
            for x in range(width_blks):
                src_off = row_base + x_gob_off[x] + x_in_gob[x]
                if src_off + 16 > data_len:
                    raise ValueError(
                        f"纹理解平铺越界（x={x}, y={y}, src_off=0x{src_off:X}, data_len={data_len}）"
                    )
                d = dst_row + x * 16
                mv_dst[d : d + 16] = mv_src[src_off : src_off + 16]
        return bytes(out)

    for y in range(height_blks):
        gob_y = y >> 3
        block_y = gob_y // bh_gobs
        gob_in_blk = gob_y - block_y * bh_gobs
        y_base = (block_y * width_gobs * bh_gobs + gob_in_blk) * 512
        if switch2:
            y_in_gob = ((y & 0x04) << 5) | ((y & 0x03) << 4)
        else:
            y_in_gob = ((y & 0x06) << 5) | ((y & 0x01) << 4)
        dst_row = y * row_bytes
        for x in range(width_blks):
            xb = x * bpp
            x_bit4 = ((xb & 0x10) << 2) if switch2 else ((xb & 0x10) << 1)
            src_off = (
                y_base
                + (xb >> 6) * bh_gobs * 512
                + (((xb & 0x20) << 3) | y_in_gob | x_bit4 | (xb & 0x0F))
            )
            if src_off + bpp > data_len:
                raise ValueError(
                    f"纹理解平铺越界（x={x}, y={y}, src_off=0x{src_off:X}, data_len={data_len}）"
                )
            d = dst_row + xb
            mv_dst[d : d + bpp] = mv_src[src_off : src_off + bpp]
    return bytes(out)


def _apply_comp_sel_to_pil(img: Any, comp_sel: int) -> Any:
    """Apply BNTX `comp_sel` RGBA channel swizzle / constant 0/1 mapping to an RGBA PIL Image."""
    c0 = comp_sel & 0xFF
    c1 = (comp_sel >> 8) & 0xFF
    c2 = (comp_sel >> 16) & 0xFF
    c3 = (comp_sel >> 24) & 0xFF
    sels = (c0, c1, c2, c3)
    if sels == (2, 3, 4, 5):
        return img
    if any(s not in (0, 1, 2, 3, 4, 5) for s in sels):
        raise ValueError(f"暂不支持预览未知通道映射 comp_sel=0x{comp_sel:08X}")
    assert _PILImage is not None
    rgba = img if img.mode == "RGBA" else img.convert("RGBA")
    r_b, g_b, b_b, a_b = rgba.split()
    zero_b: Any | None = None
    one_b: Any | None = None
    out_bands: list[Any] = []
    for s in sels:
        if s == 0:
            if zero_b is None:
                zero_b = _PILImage.new("L", rgba.size, 0)
            out_bands.append(zero_b)
        elif s == 1:
            if one_b is None:
                one_b = _PILImage.new("L", rgba.size, 255)
            out_bands.append(one_b)
        elif s == 2:
            out_bands.append(r_b)
        elif s == 3:
            out_bands.append(g_b)
        elif s == 4:
            out_bands.append(b_b)
        else:
            out_bands.append(a_b)
    return _PILImage.merge("RGBA", tuple(out_bands))


def decode_parsed_texture_to_pil(tex: ParsedTexture) -> Any:
    """Decode one `ParsedTexture` (strictly mip 0 of layer 0) into a `PIL.Image.Image` (RGBA)."""
    if _PILImage is None or _texdec is None:
        raise RuntimeError(f"缺少纹理解码依赖: {', '.join(missing_face_decode_deps())}")
    fmt_name, blk_w, blk_h, bpp, kind = format_bntx_format(tex.fmt)
    if kind == "unknown":
        raise ValueError(f"暂不支持解码 BNTX 纹理格式: {fmt_name}")
    w, h = tex.width, tex.height
    if w <= 0 or h <= 0 or w > MAX_TEX_DIM or h > MAX_TEX_DIM or (w * h) > MAX_DECODE_PIXELS:
        raise ValueError(f"纹理尺寸超出安全解码范围: {w}×{h}")
    if tex.dim == 3 or tex.depth != 1:
        raise ValueError(f"暂不支持预览 3D 纹理（depth={tex.depth}）")
    if tex.multisample != 1:
        raise ValueError(f"暂不支持预览多重采样纹理（multisample={tex.multisample}）")
    if tex.tile_mode not in (0, 1):
        raise ValueError(f"不支持的纹理平铺布局: tile_mode={tex.tile_mode}")
    if tex.array_len <= 0 or tex.mip_cnt <= 0:
        raise ValueError(f"无效纹理层数/mip数: arr={tex.array_len}, mip={tex.mip_cnt}")

    slice_span = len(tex.data) // tex.array_len
    if tex.mip_cnt > 1:
        if len(tex.rel_mips) < 2 or tex.rel_mips[0] != 0 or tex.rel_mips[1] <= 0 or tex.rel_mips[1] > slice_span:
            raise ValueError(f"无法确定首级 mip 有效数据边界: rel_mips={tex.rel_mips}, slice_span={slice_span}")
        mip0_end = tex.rel_mips[1]
    else:
        mip0_end = slice_span
    if mip0_end <= 0 or mip0_end > len(tex.data):
        raise ValueError(f"首级 mip 有效数据长度非法: mip0_end={mip0_end}")
    mip0_data = tex.data[:mip0_end]

    width_blks = (w + blk_w - 1) // blk_w
    height_blks = (h + blk_h - 1) // blk_h
    switch2 = tex.nx_magic == b"Ounc"
    linear = _deswizzle_tegra_block_linear(
        mip0_data,
        width_blks,
        height_blks,
        bpp,
        tex.blk_height_log2 & 0x07,
        tile_mode=tex.tile_mode,
        switch2=switch2,
    )
    if kind == "rgba8":
        img = _PILImage.frombytes("RGBA", (w, h), linear)
        return _apply_comp_sel_to_pil(img, tex.comp_sel)
    if kind == "bc7":
        bgra = _texdec.decode_bc7(linear, w, h)
    elif kind == "bc1":
        bgra = _texdec.decode_bc1(linear, w, h)
    elif kind == "bc3":
        bgra = _texdec.decode_bc3(linear, w, h)
    elif kind == "bc4":
        bgra = _texdec.decode_bc4(linear, w, h)
    elif kind == "bc5":
        bgra = _texdec.decode_bc5(linear, w, h)
    elif kind == "astc":
        bgra = _texdec.decode_astc(linear, w, h, blk_w, blk_h)
    else:
        raise ValueError(f"暂不支持解码 BNTX 纹理格式: {fmt_name}")
    img = _PILImage.frombytes("RGBA", (w, h), bgra, "raw", "BGRA")
    return _apply_comp_sel_to_pil(img, tex.comp_sel)


@dataclass(frozen=True)
class DecodedFacePreview:
    """Result of strict on-demand single-texture preview decode (never falls back across packs/FIDs)."""

    ok: bool
    pil_image: Any | None = None
    summary: FaceTextureSummary | None = None
    error_reason: str = ""
    missing_deps: tuple[str, ...] = ()
    stale: bool = False


def decode_face_texture_from_disk(
    arc_path: Path,
    sarc_entry: str,
    raw_texture_name: str,
    *,
    rel_path: str = "",
    side_label: str = "",
    expected_file_sha256: str | None = None,
    label: str = "头像",
) -> DecodedFacePreview:
    """Strictly read ONE texture from ONE archive on disk and decode it to PIL RGBA.

    Verifies `expected_file_sha256` on the exact bytes read before parsing (eliminating TOCTOU drift).
    Never borrows from another expression pack, another FID, bundled PNGs, or editor caches.
    """
    if not arc_path.is_file():
        if expected_file_sha256:
            return DecodedFacePreview(
                ok=False,
                error_reason="来源文件已变化（文件不存在），请重新分析",
                stale=True,
            )
        return DecodedFacePreview(ok=False, error_reason=f"文件不存在：{arc_path}")
    if sarc_entry != TARGET_BNTX_ENTRY:
        return DecodedFacePreview(ok=False, error_reason=f"非主贴图容器条目：{sarc_entry}")
    try:
        raw_bytes = arc_path.read_bytes()
    except OSError as exc:
        return DecodedFacePreview(ok=False, error_reason=f"读取{label}包失败：{exc}")

    if expected_file_sha256:
        actual_sha = hashlib.sha256(raw_bytes).hexdigest()
        if actual_sha != expected_file_sha256:
            return DecodedFacePreview(
                ok=False,
                error_reason=(
                    f"来源文件已变化，请重新分析"
                    f"（预期 {expected_file_sha256[:10]}，实际 {actual_sha[:10]}）"
                ),
                stale=True,
            )

    try:
        arc = parse_face_arc_strict(
            raw_bytes,
            rel_path=rel_path or arc_path.name,
            side_label=side_label or arc_path.name,
        )
    except Exception as exc:
        return DecodedFacePreview(ok=False, error_reason=f"解析{label}包失败：{exc}")

    tex = arc.bntx.texture_by_name.get(raw_texture_name)
    if tex is None:
        return DecodedFacePreview(ok=False, error_reason=f"包内不存在贴图：{raw_texture_name}")

    summary = tex.to_summary(state="present")
    missing = tuple(missing_face_decode_deps())
    if missing:
        return DecodedFacePreview(
            ok=False,
            summary=summary,
            error_reason=f"缺少可选纹理解码依赖：{', '.join(missing)}",
            missing_deps=missing,
        )
    try:
        img = decode_parsed_texture_to_pil(tex)
    except Exception as exc:
        return DecodedFacePreview(
            ok=False,
            summary=summary,
            error_reason=f"纹理解码失败：{exc}",
        )
    return DecodedFacePreview(ok=True, pil_image=img, summary=summary)
