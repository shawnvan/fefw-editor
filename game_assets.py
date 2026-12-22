"""game_assets.py - Switch SARC/BNTX/Tegra Block-Linear texture decoder and multi-tier asset resolver.

Decodes Nintendo Switch FEFW 2D visual assets for the Mod Workbench:
- `Layout/Textures/Face{,0,1,2,3}.arc.zst` (350x350 character portraits & 4 expression variants, BC7_SRGB)
- `UI/Face/<Name>/<Name>.bntx[.zst]` (Route B Spine 2D dialogue portraits, BC7_UNORM/SRGB)
- `Layout/Textures/Icon_{Skill,Item}.arc.zst` (skill & item icons, BC7_SRGB)
- Graceful fallback to bundled `icons/units/*.png` when RomFS/Mod textures or optional decode libs are absent.
"""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, replace
from fractions import Fraction
import io
import json
from pathlib import Path
import re
import struct
import tkinter as tk
from typing import Any

import merge_adapters as ma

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

HERE = Path(__file__).resolve().parent
BUNDLED_UNIT_ICONS_DIR = HERE / "icons" / "units"

HAS_ZSTD = _zstd is not None
HAS_PILLOW = _PILImage is not None
HAS_TEXDEC = _texdec is not None

# BNTX surface format high byte -> (label, block_w, block_h, bytes_per_block, decoder_kind)
BNTX_FORMAT_TABLE: dict[int, tuple[str, int, int, int, str]] = {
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

FACE_EXPRESSION_ARCS: tuple[tuple[str, str], ...] = (
    ("Face1", "默认(1)"),
    ("Face0", "表情 0"),
    ("Face2", "表情 2"),
    ("Face3", "表情 3"),
)


ICON_SKILL_ARC_REL = "Layout/Textures/Icon_Skill.arc.zst"
ICON_SYSTEM_ARC_REL = "Layout/Textures/Icon_System.arc.zst"
ICON_ITEM_ARC_REL = "Layout/Textures/Icon_Item.arc.zst"
ICON_JOB_ARC_REL = "Layout/Textures/Icon_Job.arc.zst"
BUNDLED_JOB_ICONS_DIR = HERE / "icons" / "jobs"
ICON_JOB_ARC_CANDIDATES: tuple[str, ...] = (
    ICON_JOB_ARC_REL,
    "Layout/Textures/JobIcon.arc.zst",
    "Layout/Textures/Icon_Class.arc.zst",
    "Layout/Textures/Icon_Unit.arc.zst",
    "Layout/Textures/Icon_MapUnit.arc.zst",
    "Layout/Textures/UnitIcon.arc.zst",
)
_JOB_ICON_PROBE_TOKENS: tuple[str, ...] = (
    "闘士", "剣士", "兵士", "呪い師", "軽騎兵", "ヴァルキュリウム", "戦象兵",
)

ITEM_KIND_BASE_ICON: dict[int, str] = {
    0: "IconItem_剣",
    1: "IconItem_槍",
    2: "IconItem_斧",
    3: "IconItem_弓",
    4: "IconItem_格闘",
    5: "IconItem_黒魔",
    6: "IconItem_白魔",
    7: "IconItem_特殊",
}

ITEM_RARITY_ICON_BASES: frozenset[str] = frozenset({
    "IconItem_鉱石",
    "IconItem_転職",
    "IconItem_贈答",
    "IconItem_肉",
    "IconItem_魚",
    "IconItem_野菜",
    "IconItem_金塊",
})


def can_decode_bntx() -> bool:
    """Return True when zstandard, Pillow, and texture2ddecoder are all available."""
    return HAS_ZSTD and HAS_PILLOW and HAS_TEXDEC


def missing_decode_deps() -> list[str]:
    """Return names of missing packages needed for Switch BNTX texture decoding."""
    missing: list[str] = []
    if not HAS_ZSTD:
        missing.append("zstandard")
    if not HAS_PILLOW:
        missing.append("pillow")
    if not HAS_TEXDEC:
        missing.append("texture2ddecoder")
    return missing


def resolve_romfs_root(path: Path | str | None) -> Path | None:
    """Normalize a user-selected directory to the folder containing `Layout/`, `UI/`, `GameData/`."""
    if not path:
        return None
    p = Path(path)
    if not p.is_dir():
        return None
    for cand in (p, p / "romfs", p / "g0-data"):
        if cand.is_dir() and any((cand / sub).is_dir() for sub in ("Layout", "UI", "Character", "GameData")):
            return cand
    return p


@dataclass(frozen=True)
class AssetImageResult:
    """Decoded game visual asset ready for preview rendering."""

    pil_image: Any | None          # PIL.Image.Image (RGBA) when Pillow is installed
    png_path: Path | None          # Direct PNG file path for zero-Pillow fallback
    width: int
    height: int
    source_kind: str               # "staged_spine" | "mod_spine" | "romfs_spine" | "mod_face_arc" | "romfs_face_arc" | "bundled_icon"
    source_label: str              # Short Chinese badge label for UI
    format_str: str                # e.g. "BC7_SRGB", "BC7_UNORM", "PNG"
    note: str = ""                 # Optional extra info (e.g. Spine version / atlas hint)
    is_atlas_sheet: bool = False   # Heuristic: True if Spine .skel looks like multi-part vanilla atlas
    match_mode: str = ""           # "explicit" | "explicit_fallback" | "auto"
    missing_explicit: str = ""     # Non-empty when explicit icon name did not exist in archive


def extract_bntx_tex_meta(tex_entry: dict[str, Any]) -> dict[str, Any]:
    """Parse width/height/format/swizzle metadata from a parsed BNTX BRTI block."""
    raw = tex_entry["brti_raw"]
    tile_mode = struct.unpack_from("<H", raw, 0x12)[0]
    mip_cnt = struct.unpack_from("<H", raw, 0x16)[0]
    fmt = struct.unpack_from("<I", raw, 0x1C)[0]
    width = struct.unpack_from("<I", raw, 0x24)[0]
    height = struct.unpack_from("<I", raw, 0x28)[0]
    depth = struct.unpack_from("<I", raw, 0x2C)[0]
    blk_height_log2 = raw[0x34] & 0x07

    fmt_hi = (fmt >> 8) & 0xFF
    fmt_lo = fmt & 0xFF
    fmt_entry = BNTX_FORMAT_TABLE.get(fmt_hi)
    if fmt_entry is not None:
        base_name, blk_w, blk_h, bpp, kind = fmt_entry
        suffix = "_SRGB" if fmt_lo == 0x06 else ("_UNORM" if fmt_lo == 0x01 else f"_0x{fmt_lo:02X}")
        fmt_name = f"{base_name}{suffix}"
    else:
        blk_w, blk_h, bpp, kind = 4, 4, 16, "unknown"
        fmt_name = f"0x{fmt:04X}"

    return {
        "name": tex_entry["name"],
        "width": width,
        "height": height,
        "depth": depth,
        "mip_cnt": mip_cnt,
        "tile_mode": tile_mode,
        "fmt": fmt,
        "fmt_hi": fmt_hi,
        "fmt_lo": fmt_lo,
        "fmt_name": fmt_name,
        "blk_w": blk_w,
        "blk_h": blk_h,
        "bpp": bpp,
        "kind": kind,
        "blk_height_log2": blk_height_log2,
    }


def _effective_block_height_gobs(height_blks: int, blk_height_log2: int) -> int:
    bh = 1 << max(0, min(blk_height_log2, 5))
    while bh > 1 and (bh // 2) * 8 >= height_blks:
        bh //= 2
    return bh


def deswizzle_tegra_block_linear(
    data: bytes,
    width_blks: int,
    height_blks: int,
    bpp: int,
    blk_height_log2: int,
    *,
    tile_mode: int = 0,
    switch2: bool = True,
) -> bytes:
    """Convert Nintendo Switch / Switch 2 (Ounce) Tegra block-linear mip0 data to linear blocks.

    Switch 2 (`BNTX` target `b"Ounc"`, Ampere/T239) uses the Turing/Ampere 64B×8 GOB byte order:
        (piece >> 1) * 256 + (ly >> 2) * 128 + (piece & 1) * 64 + ((ly >> 1) & 1) * 32 + (ly & 1) * 16
    Switch 1 (`BNTX` target `b"NX  "`, Maxwell/T210) uses the Maxwell 64B×8 GOB byte order:
        (piece >> 1) * 256 + (ly >> 1) * 64 + (piece & 1) * 32 + (ly & 1) * 16
    """
    row_bytes = width_blks * bpp
    out = bytearray(row_bytes * height_blks)

    if tile_mode != 0:
        # Pitch-linear (rows aligned to 64B or tight)
        pitch = (row_bytes + 63) & ~63
        if pitch * height_blks > len(data):
            pitch = row_bytes
        for y in range(height_blks):
            s = y * pitch
            d = y * row_bytes
            out[d : d + row_bytes] = data[s : s + row_bytes]
        return bytes(out)

    width_gobs = (row_bytes + 63) // 64
    bh_gobs = _effective_block_height_gobs(height_blks, blk_height_log2)
    # Check if declared block height fits cleanly (BNTX mip0 usually uses full declared bh_gobs)
    declared_bh = 1 << max(0, min(blk_height_log2, 5))
    height_gobs_decl = ((height_blks + 7) // 8 + declared_bh - 1) // declared_bh * declared_bh
    if width_gobs * height_gobs_decl * 512 <= len(data):
        bh_gobs = declared_bh

    data_len = len(data)
    mv_src = memoryview(data)
    mv_dst = memoryview(out)

    if bpp == 16:
        # Fast path: 16-byte blocks (BC2/BC3/BC5/BC7/ASTC) align on 16-byte GOB sub-units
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
                if src_off + 16 <= data_len:
                    d = dst_row + x * 16
                    mv_dst[d : d + 16] = mv_src[src_off : src_off + 16]
        return bytes(out)

    # General path for 4B (RGBA8) and 8B (BC1/BC4)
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
            if src_off + bpp <= data_len:
                d = dst_row + xb
                mv_dst[d : d + bpp] = mv_src[src_off : src_off + bpp]
    return bytes(out)


def decode_bntx_texture_to_pil(
    tex_entry: dict[str, Any],
    *,
    switch2: bool | None = None,
) -> tuple[Any, dict[str, Any]]:
    """Decode a parsed BNTX texture entry into a `(PIL.Image.Image[RGBA], meta)` pair."""
    if not HAS_PILLOW or not HAS_TEXDEC:
        raise RuntimeError(f"缺少纹理解码依赖: {', '.join(missing_decode_deps())}")
    assert _PILImage is not None and _texdec is not None

    meta = extract_bntx_tex_meta(tex_entry)
    w, h = meta["width"], meta["height"]
    blk_w, blk_h, bpp = meta["blk_w"], meta["blk_h"], meta["bpp"]
    kind = meta["kind"]
    if w <= 0 or h <= 0:
        raise ValueError(f"无效纹理尺寸: {w}x{h}")

    if switch2 is None:
        nx_magic = tex_entry.get("nx_magic", b"Ounc")
        switch2 = nx_magic == b"Ounc"

    width_blks = (w + blk_w - 1) // blk_w
    height_blks = (h + blk_h - 1) // blk_h
    linear = deswizzle_tegra_block_linear(
        tex_entry["data"],
        width_blks,
        height_blks,
        bpp,
        meta["blk_height_log2"],
        tile_mode=meta["tile_mode"],
        switch2=switch2,
    )

    if kind == "rgba8":
        img = _PILImage.frombytes("RGBA", (w, h), linear)
        return img, meta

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
        raise ValueError(f"暂不支持的 BNTX 纹理格式: {meta['fmt_name']}")

    img = _PILImage.frombytes("RGBA", (w, h), bgra, "raw", "BGRA")
    return img, meta


def pil_to_tk_photo(
    pil_img: Any,
    max_w: int,
    max_h: int,
    *,
    fit_square: bool = False,
    upscale_pixel_art: bool = False,
) -> tk.PhotoImage:
    """Resize a PIL RGBA image and convert to `tk.PhotoImage` via fast in-memory PNG (zero ImageTk C-ABI issues)."""
    assert _PILImage is not None
    img = pil_img
    if img.mode != "RGBA":
        img = img.convert("RGBA")
    w, h = img.size
    if max_w > 0 and max_h > 0:
        if upscale_pixel_art and w <= 32 and h <= 32 and max_w >= w * 2 and max_h >= h * 2:
            factor = max(1, min(max_w // max(1, w), max_h // max(1, h)))
            if factor > 1:
                img = img.resize((w * factor, h * factor), _PILImage.Resampling.NEAREST)
        else:
            scale = min(max_w / max(1, w), max_h / max(1, h), 1.0)
            nw = max(1, int(round(w * scale)))
            nh = max(1, int(round(h * scale)))
            if (nw, nh) != (w, h):
                img = img.resize((nw, nh), _PILImage.Resampling.LANCZOS)
    if fit_square and max_w > 0 and max_h > 0 and img.size != (max_w, max_h):
        canvas = _PILImage.new("RGBA", (max_w, max_h), (0, 0, 0, 0))
        ox = (max_w - img.width) // 2
        oy = (max_h - img.height) // 2
        canvas.paste(img, (ox, oy), img)
        img = canvas
    buf = io.BytesIO()
    img.save(buf, format="PNG", compress_level=1)
    return tk.PhotoImage(data=buf.getvalue())


def png_file_to_tk_photo(path: Path, max_w: int, max_h: int, *, fit_square: bool = False) -> tk.PhotoImage | None:
    """Load a local PNG into `tk.PhotoImage`, using Pillow when available or native Tk subsample fallback."""
    if HAS_PILLOW and _PILImage is not None:
        try:
            with _PILImage.open(path) as im:
                return pil_to_tk_photo(im.convert("RGBA"), max_w, max_h, fit_square=fit_square)
        except Exception:
            return None
    try:
        img = tk.PhotoImage(file=str(path))
    except tk.TclError:
        return None
    side = max(img.width(), img.height())
    target = max(1, min(max_w, max_h))
    if side > target:
        if side % target == 0:
            img = img.subsample(side // target, side // target)
        else:
            frac = Fraction(target, side).limit_denominator(max(6, (side + target - 1) // target))
            if frac.numerator == 0:
                factor = max(1, round(side / target))
                img = img.subsample(factor, factor)
            else:
                if frac.numerator > 1:
                    img = img.zoom(frac.numerator, frac.numerator)
                if frac.denominator > 1:
                    img = img.subsample(frac.denominator, frac.denominator)
    return img


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")


def _unit_base_pid(pid: str) -> str:
    if not pid:
        return ""
    return re.sub(r"^PID_(?:(?:SC|BD)[0-9X]+_[0-9X]+_|(?:WD|DN)_)", "PID_", pid)


def _fnv1a_32_fefw(s: str) -> int:
    """Match fefw_core.id_hash (FNV-1 32-bit lower / or delegate to fefw_core if importable)."""
    try:
        import fefw_core
        return int(fefw_core.id_hash(s))
    except Exception:
        return int(ma.fnv1_64(s) & 0xFFFFFFFF)


class GameAssetResolver:
    """Multi-tier game visual asset resolver with lazy SARC/BNTX indexing and bounded LRU caches."""

    def __init__(
        self,
        *,
        vanilla_root: Path | None = None,
        mod_root: Path | None = None,
        romfs_root: Path | None = None,
        staged_portraits: dict[str, Path] | None = None,
        icons_dir: Path | None = None,
    ) -> None:
        self.vanilla_root = resolve_romfs_root(vanilla_root)
        self.mod_root = resolve_romfs_root(mod_root)
        self.romfs_root = resolve_romfs_root(romfs_root)
        self.staged_portraits: dict[str, Path] = dict(staged_portraits or {})
        self.icons_dir = icons_dir or BUNDLED_UNIT_ICONS_DIR

        # Lazy caches
        # arc_rel -> list[(source_kind, source_label, {tex_name: tex_entry})] in priority order
        self._arc_layers_cache: dict[str, list[tuple[str, str, dict[str, dict[str, Any]]]]] = {}
        self._pil_cache: OrderedDict[tuple[Any, ...], AssetImageResult] = OrderedDict()
        self._tk_thumb_cache: OrderedDict[tuple[Any, ...], tk.PhotoImage | None] = OrderedDict()
        self._unit_meta_by_hash: dict[int, dict[str, Any]] | None = None
        self._icon_files_lower: dict[str, Path] | None = None
        self._job_icon_arc_cache: str | None = None
        self._job_icon_pngs_lower: dict[str, Path] | None = None

    def set_roots(
        self,
        *,
        vanilla_root: Path | None = None,
        mod_root: Path | None = None,
        romfs_root: Path | None = None,
        staged_portraits: dict[str, Path] | None = None,
    ) -> None:
        self.vanilla_root = resolve_romfs_root(vanilla_root)
        self.mod_root = resolve_romfs_root(mod_root)
        self.romfs_root = resolve_romfs_root(romfs_root)
        self.staged_portraits = dict(staged_portraits or {})
        self.clear_caches()

    def update_staged_portraits(self, staged_portraits: dict[str, Path]) -> None:
        self.staged_portraits = dict(staged_portraits)
        # Drop spine cache entries so newly imported portraits appear immediately
        for k in [k for k in self._pil_cache if k and k[0] == "spine"]:
            self._pil_cache.pop(k, None)

    def clear_caches(self) -> None:
        self._arc_layers_cache.clear()
        self._pil_cache.clear()
        self._tk_thumb_cache.clear()
        self._job_icon_arc_cache = None
        self._job_icon_pngs_lower = None

    def _search_roots(self) -> list[tuple[str, str, Path]]:
        """Ordered `(source_kind_prefix, label, root_path)` list, deduplicated by resolved path."""
        raw: list[tuple[str, str, Path | None]] = [
            ("mod", "当前 Mod", self.mod_root),
            ("romfs", "游戏 RomFS", self.romfs_root),
            ("vanilla", "基线目录", self.vanilla_root),
        ]
        out: list[tuple[str, str, Path]] = []
        seen: set[Path] = set()
        for kind, lbl, p in raw:
            if p is None or not p.is_dir():
                continue
            try:
                rp = p.resolve()
            except OSError:
                rp = p
            if rp in seen:
                continue
            seen.add(rp)
            out.append((kind, lbl, p))
        return out

    def source_status_summary(self) -> str:
        """One-line status describing which game texture sources are currently active."""
        parts: list[str] = []
        face_layers = self._load_arc_layers("Layout/Textures/Face.arc.zst")
        if face_layers:
            total = len({n for _k, _l, mp in face_layers for n in mp})
            src_names = "+".join(lbl for _k, lbl, _mp in face_layers)
            parts.append(f"Face.arc({total}张 · {src_names})")
        elif self.icons_dir.is_dir():
            parts.append("内置头像回退")
        if self.romfs_root:
            parts.append(f"RomFS: {self.romfs_root.name}")
        if not can_decode_bntx():
            parts.append(f"缺少解码库: {', '.join(missing_decode_deps())}")
        return " · ".join(parts) if parts else "仅内置图标"

    # ------------------------------------------------------------------ SARC/BNTX Archive Index
    def _load_arc_layers(self, arc_rel: str) -> list[tuple[str, str, dict[str, dict[str, Any]]]]:
        if arc_rel in self._arc_layers_cache:
            return self._arc_layers_cache[arc_rel]
        layers: list[tuple[str, str, dict[str, dict[str, Any]]]] = []
        if not HAS_ZSTD or _zstd is None:
            self._arc_layers_cache[arc_rel] = layers
            return layers

        dctx = _zstd.ZstdDecompressor()
        for kind, lbl, root in self._search_roots():
            p = root / arc_rel
            if not p.is_file():
                continue
            try:
                raw = p.read_bytes()
                sarc_raw = dctx.decompress(raw) if p.name.endswith(".zst") else raw
                entries = ma.parse_sarc(sarc_raw)
                bntx_blob = entries.get("timg/__Combined.bntx")
                if bntx_blob is None:
                    bntx_blob = next((v for k, v in entries.items() if k.endswith(".bntx")), None)
                if bntx_blob is None:
                    continue
                parsed = ma.parse_bntx(bntx_blob)
                nx_magic = parsed.get("nx_magic", b"Ounc")
                tex_map = {}
                for t in parsed["textures"]:
                    t["nx_magic"] = nx_magic
                    tex_map[t["name"]] = t
                layers.append((f"{kind}_face_arc", lbl, tex_map))
            except Exception:
                continue

        self._arc_layers_cache[arc_rel] = layers
        return layers

    def _find_in_arc(self, arc_rel: str, tex_name: str) -> tuple[str, str, dict[str, Any]] | None:
        if not tex_name:
            return None
        for kind, lbl, tex_map in self._load_arc_layers(arc_rel):
            entry = tex_map.get(tex_name)
            if entry is not None:
                return kind, lbl, entry
        return None

    def available_face_expressions(self, fid_key: str, *, fallback_fid: str = "") -> list[tuple[str, str]]:
        """Return expression variants `(arc_stem, label)` available for `fid_key` (or `fallback_fid`)."""
        if not can_decode_bntx():
            return []
        for cand_fid in (fid_key, fallback_fid):
            if not cand_fid:
                continue
            fid_norm = cand_fid if cand_fid.startswith("FID_") else f"FID_{cand_fid}"
            avail: list[tuple[str, str]] = []
            for stem, label in FACE_EXPRESSION_ARCS:
                if self._find_in_arc(f"Layout/Textures/{stem}.arc.zst", fid_norm) is not None:
                    avail.append((stem, label))
            if not avail and self._find_in_arc("Layout/Textures/Face.arc.zst", fid_norm) is not None:
                avail.append(("Face", "默认"))
            if avail:
                return avail
        return []

    def _put_pil_cache(self, key: tuple[Any, ...], val: AssetImageResult, max_items: int = 96) -> None:
        self._pil_cache[key] = val
        self._pil_cache.move_to_end(key)
        while len(self._pil_cache) > max_items:
            self._pil_cache.popitem(last=False)

    # ------------------------------------------------------------------ Face.arc + Bundled Fallback
    def load_face_portrait(
        self,
        fid_key: str,
        *,
        expr: str = "Face1",
        pid: str = "",
        name_zh: str = "",
        fallback_fid: str = "",
    ) -> AssetImageResult | None:
        """Load 350x350 character portrait from `Face*.arc.zst`, falling back to `fallback_fid` then `icons/units/*.png`."""
        fid_norm = fid_key if (not fid_key or fid_key.startswith("FID_")) else f"FID_{fid_key}"
        fb_norm = fallback_fid if (not fallback_fid or fallback_fid.startswith("FID_")) else f"FID_{fallback_fid}"
        if can_decode_bntx():
            arc_cands = [expr]
            for fb in ("Face1", "Face", "Face0"):
                if fb not in arc_cands:
                    arc_cands.append(fb)
            fid_tries = [(fid_norm, False)] if fid_norm else []
            if fb_norm and fb_norm != fid_norm:
                fid_tries.append((fb_norm, True))
            for try_fid, is_inherited in fid_tries:
                for stem in arc_cands:
                    cache_key = ("face_arc", stem, try_fid)
                    cached_res = self._pil_cache.get(cache_key)
                    if cached_res is not None:
                        self._pil_cache.move_to_end(cache_key)
                        if is_inherited:
                            return replace(cached_res, note=f"{fid_norm} → 继承 {try_fid}")
                        return cached_res
                    found = self._find_in_arc(f"Layout/Textures/{stem}.arc.zst", try_fid)
                    if found is not None:
                        kind, lbl, entry = found
                        try:
                            pil_img, meta = decode_bntx_texture_to_pil(entry)
                            res = AssetImageResult(
                                pil_image=pil_img,
                                png_path=None,
                                width=meta["width"],
                                height=meta["height"],
                                source_kind=kind,
                                source_label=f"{lbl} · {stem}.arc",
                                format_str=meta["fmt_name"],
                                note=try_fid,
                            )
                            self._put_pil_cache(cache_key, res)
                            if is_inherited:
                                return replace(res, note=f"{fid_norm} → 继承 {try_fid}")
                            return res
                        except Exception:
                            pass

        # Fallback to bundled `icons/units/*.png`
        png = self.find_bundled_unit_icon(pid=pid, name_zh=name_zh)
        if png is not None:
            cache_key = ("bundled_png", str(png))
            if cache_key in self._pil_cache:
                self._pil_cache.move_to_end(cache_key)
                return self._pil_cache[cache_key]
            pil_img = None
            w, h = 120, 120
            if HAS_PILLOW and _PILImage is not None:
                try:
                    with _PILImage.open(png) as im:
                        pil_img = im.convert("RGBA")
                        w, h = pil_img.size
                except Exception:
                    pil_img = None
            res = AssetImageResult(
                pil_image=pil_img,
                png_path=png,
                width=w,
                height=h,
                source_kind="bundled_icon",
                source_label="内置 Wiki 头像",
                format_str="PNG",
                note=png.name,
            )
            self._put_pil_cache(cache_key, res)
            return res
        return None

    # ------------------------------------------------------------------ Spine 2D Portrait Loader
    def find_spine_dir(self, face_id: str) -> tuple[str, str, Path] | None:
        """Locate `UI/Face/<prefix>/` across staged portraits, Mod dir, RomFS dir, and vanilla dir."""
        raw = str(face_id or "").strip()
        if not raw or raw == "NoFace":
            return None
        prefix = raw.partition("_")[0].strip()
        cands = [raw] if (not prefix or prefix == raw) else [raw, prefix]
        for cand_name in cands:
            if cand_name in self.staged_portraits and self.staged_portraits[cand_name].is_dir():
                return "staged_spine", "已暂存 Spine", self.staged_portraits[cand_name]
        for kind, lbl, root in self._search_roots():
            for cand_name in cands:
                cand = root / "UI" / "Face" / cand_name
                if cand.is_dir():
                    return f"{kind}_spine", f"{lbl} · UI/Face", cand
        return None

    def load_spine_portrait(self, face_id: str) -> AssetImageResult | None:
        """Decode `UI/Face/<prefix>/<prefix>.bntx[.zst]` for Route B Spine portrait preview."""
        if not can_decode_bntx():
            return None
        loc = self.find_spine_dir(face_id)
        if loc is None:
            return None
        kind, lbl, sp_dir = loc
        bundle_name = sp_dir.name
        cache_key = ("spine", str(sp_dir), bundle_name)
        if cache_key in self._pil_cache:
            self._pil_cache.move_to_end(cache_key)
            return self._pil_cache[cache_key]

        bntx_path = None
        for cand_name in (f"{bundle_name}.bntx.zst", f"{bundle_name}.bntx"):
            p = sp_dir / cand_name
            if p.is_file():
                bntx_path = p
                break
        if bntx_path is None:
            bntx_files = sorted(sp_dir.glob("*.bntx*"))
            bntx_path = bntx_files[0] if bntx_files else None
        if bntx_path is None:
            return None

        assert _zstd is not None
        dctx = _zstd.ZstdDecompressor()
        raw = bntx_path.read_bytes()
        bntx_bytes = dctx.decompress(raw) if bntx_path.name.endswith(".zst") else raw
        parsed = ma.parse_bntx(bntx_bytes)
        if not parsed["textures"]:
            return None
        first_tex = parsed["textures"][0]
        first_tex["nx_magic"] = parsed.get("nx_magic", b"Ounc")
        pil_img, meta = decode_bntx_texture_to_pil(first_tex)

        # Inspect .skel for Spine version & single-portrait vs multi-part atlas heuristic
        spine_ver = ""
        is_atlas = False
        for sk_name in (f"{bundle_name}.skel.zst", f"{bundle_name}.skel"):
            sk_p = sp_dir / sk_name
            if sk_p.is_file():
                try:
                    sk_raw = sk_p.read_bytes()
                    if sk_p.name.endswith(".zst"):
                        sk_raw = dctx.decompress(sk_raw)
                    m_ver = re.search(rb"(\d+\.\d+\.\d+)", sk_raw[:64])
                    if m_ver:
                        spine_ver = m_ver.group(1).decode("ascii", "replace")
                    # Single-image Route B custom portraits (like VeylePort) have tiny .skel (~0.5-4 KB);
                    # vanilla multi-part Spine rigs have complex bone/mesh hierarchies (tens to hundreds of KB).
                    is_atlas = len(sk_raw) > 8192
                except Exception:
                    pass
                break

        note_bits: list[str] = []
        if spine_ver:
            note_bits.append(f"Spine {spine_ver}")
        note_bits.append("部件图集(原版多部件)" if is_atlas else "单图立绘")
        if len(parsed["textures"]) > 1:
            note_bits.append(f"共 {len(parsed['textures'])} 张贴图")

        res = AssetImageResult(
            pil_image=pil_img,
            png_path=None,
            width=meta["width"],
            height=meta["height"],
            source_kind=kind,
            source_label=lbl,
            format_str=meta["fmt_name"],
            note=" · ".join(note_bits),
            is_atlas_sheet=is_atlas,
        )
        self._put_pil_cache(cache_key, res)
        return res

    # ------------------------------------------------------------------ Skill / Item Icon Reuse
    def list_arc_texture_names(self, arc_rel: str) -> list[str]:
        """Return sorted unique texture names across all loaded layers of `arc_rel`."""
        names: set[str] = set()
        for _kind, _lbl, tex_map in self._load_arc_layers(arc_rel):
            names.update(tex_map.keys())
        return sorted(names)

    def arc_status_summary(self, arc_rel: str, label: str) -> str:
        """One-line status for a specific texture archive (e.g. Icon_Skill / Icon_Item)."""
        layers = self._load_arc_layers(arc_rel)
        parts: list[str] = []
        if layers:
            total = len({n for _k, _l, mp in layers for n in mp})
            srcs = "+".join(lbl for _k, lbl, _mp in layers)
            parts.append(f"{label}({total}张 · {srcs})")
        else:
            parts.append(f"未找到 {label}")
        if self.romfs_root:
            parts.append(f"RomFS: {self.romfs_root.name}")
        if not can_decode_bntx():
            parts.append(f"缺少解码库: {', '.join(missing_decode_deps())}")
        return " · ".join(parts)

    def load_icon_from_arc(self, arc_rel: str, tex_name: str) -> AssetImageResult | None:
        """Decode an icon texture from `Layout/Textures/Icon_{Skill,Item}.arc.zst`."""
        if not tex_name or not can_decode_bntx():
            return None
        cache_key = ("icon_arc", arc_rel, tex_name)
        if cache_key in self._pil_cache:
            self._pil_cache.move_to_end(cache_key)
            return self._pil_cache[cache_key]
        found = self._find_in_arc(arc_rel, tex_name)
        if found is None:
            return None
        kind, lbl, entry = found
        try:
            pil_img, meta = decode_bntx_texture_to_pil(entry)
        except Exception:
            return None
        res = AssetImageResult(
            pil_image=pil_img,
            png_path=None,
            width=meta["width"],
            height=meta["height"],
            source_kind=kind,
            source_label=lbl,
            format_str=meta["fmt_name"],
            note=tex_name,
        )
        self._put_pil_cache(cache_key, res, max_items=256)
        return res

    def resolve_skill_icon_detail(
        self,
        sid: str,
        *,
        disp_icon: str = "",
        state_icon: str = "",
    ) -> tuple[str | None, str, str]:
        """Resolve a Skill.bin row to `(tex_name, match_mode, missing_explicit)` in `Icon_Skill` / `Icon_System`."""
        skill_layers = self._load_arc_layers(ICON_SKILL_ARC_REL)
        sys_layers = self._load_arc_layers(ICON_SYSTEM_ARC_REL)
        if not skill_layers and not sys_layers:
            return None, "", ""

        def _has_in(layers_list: list[tuple[str, str, dict[str, Any]]], name: str) -> bool:
            return any(name in mp for _k, _l, mp in layers_list)

        def _match_token_in(
            layers_list: list[tuple[str, str, dict[str, Any]]],
            raw: str,
            *,
            allow_q_suffix: bool = False,
        ) -> str | None:
            if not layers_list:
                return None
            tok = str(raw or "").strip()
            if not tok:
                return None
            cands: list[str] = [tok]
            for pfx in ("IconSkill_", "IconBlood_", "IconLegion_"):
                cands.append(pfx + tok)
                if not tok.startswith("SID_"):
                    cands.append(pfx + "SID_" + tok)
            for cand in cands:
                if _has_in(layers_list, cand):
                    return cand
            if allow_q_suffix:
                for cand in cands:
                    if not cand.endswith("^q"):
                        q_cand = cand + "^q"
                        if _has_in(layers_list, q_cand):
                            return q_cand
            return None

        disp_tok = str(disp_icon or "").strip()
        if disp_tok:
            hit = _match_token_in(skill_layers, disp_tok, allow_q_suffix=True)
            if hit is not None:
                return hit, "explicit", ""
            hit = _match_token_in(sys_layers, disp_tok, allow_q_suffix=True)
            if hit is not None:
                return hit, "explicit", ""

        for fallback_tok in (sid, state_icon):
            hit = _match_token_in(skill_layers, fallback_tok, allow_q_suffix=True)
            if hit is None:
                hit = _match_token_in(sys_layers, fallback_tok, allow_q_suffix=True)
            if hit is not None:
                if disp_tok:
                    return hit, "explicit_fallback", disp_tok
                return hit, "auto", ""

        if disp_tok:
            return None, "missing_explicit", disp_tok
        return None, "", ""

    def resolve_skill_icon_name(
        self,
        sid: str,
        *,
        disp_icon: str = "",
        state_icon: str = "",
    ) -> str | None:
        """Resolve a Skill.bin row to its best matching texture name in `Icon_Skill` / `Icon_System`."""
        tex, _mode, _miss = self.resolve_skill_icon_detail(sid, disp_icon=disp_icon, state_icon=state_icon)
        return tex

    def load_skill_icon(
        self,
        sid: str,
        *,
        disp_icon: str = "",
        state_icon: str = "",
    ) -> AssetImageResult | None:
        """Decode the game icon for a skill from `Icon_Skill.arc.zst` (falling back to `Icon_System.arc.zst`)."""
        tex, mode, miss = self.resolve_skill_icon_detail(sid, disp_icon=disp_icon, state_icon=state_icon)
        if not tex:
            return None
        res = self.load_icon_from_arc(ICON_SKILL_ARC_REL, tex)
        if res is None:
            res = self.load_icon_from_arc(ICON_SYSTEM_ARC_REL, tex)
        if res is None:
            return None
        return replace(res, match_mode=mode, missing_explicit=miss)

    def load_skill_icon_tk(
        self,
        sid: str,
        *,
        disp_icon: str = "",
        state_icon: str = "",
        size: int = 20,
    ) -> tk.PhotoImage | None:
        """Load a cached small `tk.PhotoImage` for a skill row."""
        tex = self.resolve_skill_icon_name(sid, disp_icon=disp_icon, state_icon=state_icon)
        if not tex:
            return None
        key = ("skill_icon_tk", tex, size)
        if key in self._tk_thumb_cache:
            self._tk_thumb_cache.move_to_end(key)
            return self._tk_thumb_cache[key]
        res = self.load_icon_from_arc(ICON_SKILL_ARC_REL, tex)
        if res is None:
            res = self.load_icon_from_arc(ICON_SYSTEM_ARC_REL, tex)
        photo = pil_to_tk_photo(res.pil_image, size, size, fit_square=True) if (res and res.pil_image is not None) else None
        self._tk_thumb_cache[key] = photo
        self._tk_thumb_cache.move_to_end(key)
        while len(self._tk_thumb_cache) > 640:
            self._tk_thumb_cache.popitem(last=False)
        return photo

    def resolve_item_icon_detail(
        self,
        iid: str,
        *,
        icon_name: str = "",
        kind: int = 15,
        use: int = 0,
        category: int = 0,
        rarity: int = 0,
    ) -> tuple[str | None, str, str]:
        """Resolve an Item.bin row to `(tex_name, match_mode, missing_explicit)` in `Icon_Item.arc.zst`."""
        layers = self._load_arc_layers(ICON_ITEM_ARC_REL)
        if not layers:
            return None, "", ""

        def _has(name: str) -> bool:
            return any(name in mp for _k, _l, mp in layers)

        # 1. Explicit アイコン名 (covers consumables, relics, G0 books, custom icons)
        icon_tok = str(icon_name or "").strip()
        if icon_tok:
            for cand in (icon_tok, f"IconItem_{icon_tok}", f"IconAnimal_{icon_tok}"):
                if _has(cand):
                    return cand, "explicit", ""

        def _ret_auto(tex: str) -> tuple[str, str, str]:
            if icon_tok:
                return tex, "explicit_fallback", icon_tok
            return tex, "auto", ""

        # 2. Exact IID suffix match
        suffix = str(iid or "").removeprefix("IID_").strip()
        if suffix:
            for cand in (f"IconItem_{suffix}", f"IconAnimal_{suffix}"):
                if _has(cand):
                    return _ret_auto(cand)

        # 3. Standard (種類, 用途, カテゴリ, レア度) icon resolution
        base: str | None = None
        if kind in ITEM_KIND_BASE_ICON:
            base = ITEM_KIND_BASE_ICON[kind]
            if "遺骸" in suffix and _has(f"{base}_遺骸"):
                return _ret_auto(f"{base}_遺骸")
            if ("黒" in suffix or "闇" in suffix) and _has(f"{base}_黒"):
                return _ret_auto(f"{base}_黒")
        elif kind == 13:
            if use == 26 or category == 48:
                base = "IconItem_盾"
            elif use == 27 or category == 49:
                base = "IconItem_杖"
            elif "仮面" in suffix:
                base = "IconItem_仮面"
            else:
                base = "IconItem_装飾"
            if "遺骸" in suffix and _has(f"{base}_遺骸"):
                return _ret_auto(f"{base}_遺骸")
        elif kind == 14:
            if use == 2:
                base = "IconItem_回復"
            elif use == 12:
                base = "IconItem_宝鍵"
            elif use == 13:
                base = "IconItem_鉱石"
            elif use == 14:
                base = "IconItem_転職"
            elif use == 15:
                base = "IconItem_習得" if category == 54 else "IconItem_成長"
            elif use == 16:
                base = "IconItem_復興資材"
            elif use == 17:
                base = "IconItem_乱箱"
            elif use == 18:
                base = "IconItem_金塊"
            elif use == 19:
                base = "IconItem_贈答"
            elif use == 20:
                if 20 <= category <= 23:
                    base = "IconItem_肉"
                elif 24 <= category <= 32:
                    base = "IconItem_魚"
                else:
                    base = "IconItem_野菜"
            elif use in (22, 24, 25):
                base = "IconItem_金塊" if category == 59 else "IconItem_クエスト"
            else:
                base = "IconItem_道具"

        if base:
            if base in ITEM_RARITY_ICON_BASES and rarity > 0:
                r_suf = "_レア2" if rarity >= 2 else "_レア1"
                if _has(base + r_suf):
                    return _ret_auto(base + r_suf)
            if _has(base):
                return _ret_auto(base)
        if icon_tok:
            return None, "missing_explicit", icon_tok
        return None, "", ""

    def resolve_item_icon_name(
        self,
        iid: str,
        *,
        icon_name: str = "",
        kind: int = 15,
        use: int = 0,
        category: int = 0,
        rarity: int = 0,
    ) -> str | None:
        """Resolve an Item.bin row to its best matching texture name in `Icon_Item.arc.zst`."""
        tex, _mode, _miss = self.resolve_item_icon_detail(
            iid, icon_name=icon_name, kind=kind, use=use, category=category, rarity=rarity
        )
        return tex

    def load_item_icon(
        self,
        iid: str,
        *,
        icon_name: str = "",
        kind: int = 15,
        use: int = 0,
        category: int = 0,
        rarity: int = 0,
    ) -> AssetImageResult | None:
        """Decode the game icon for an item from `Layout/Textures/Icon_Item.arc.zst`."""
        tex, mode, miss = self.resolve_item_icon_detail(
            iid, icon_name=icon_name, kind=kind, use=use, category=category, rarity=rarity
        )
        if not tex:
            return None
        res = self.load_icon_from_arc(ICON_ITEM_ARC_REL, tex)
        if res is None:
            return None
        return replace(res, match_mode=mode, missing_explicit=miss)

    def load_item_icon_tk(
        self,
        iid: str,
        *,
        icon_name: str = "",
        kind: int = 15,
        use: int = 0,
        category: int = 0,
        rarity: int = 0,
        size: int = 20,
    ) -> tk.PhotoImage | None:
        """Load a cached small `tk.PhotoImage` for an item row."""
        tex = self.resolve_item_icon_name(
            iid, icon_name=icon_name, kind=kind, use=use, category=category, rarity=rarity
        )
        if not tex:
            return None
        key = ("item_icon_tk", tex, size)
        if key in self._tk_thumb_cache:
            self._tk_thumb_cache.move_to_end(key)
            return self._tk_thumb_cache[key]
        res = self.load_icon_from_arc(ICON_ITEM_ARC_REL, tex)
        photo = pil_to_tk_photo(res.pil_image, size, size, fit_square=True) if (res and res.pil_image is not None) else None
        self._tk_thumb_cache[key] = photo
        self._tk_thumb_cache.move_to_end(key)
        while len(self._tk_thumb_cache) > 640:
            self._tk_thumb_cache.popitem(last=False)
        return photo

    # ------------------------------------------------------------------ Job Icon Interface (Phase 2)
    def detect_job_icon_arc(self) -> str:
        """Auto-detect the job icon archive under `Layout/Textures/*.arc.zst` in configured RomFS/Mod/Vanilla roots."""
        if self._job_icon_arc_cache is not None:
            return self._job_icon_arc_cache
        for cand in ICON_JOB_ARC_CANDIDATES:
            if self._load_arc_layers(cand):
                self._job_icon_arc_cache = cand
                return cand
        # Fallback: scan other Layout/Textures/*.arc.zst archives for textures matching Job.bin icon tokens
        skip = {"face.arc.zst", "face0.arc.zst", "face1.arc.zst", "face2.arc.zst", "face3.arc.zst", "icon_skill.arc.zst", "icon_item.arc.zst"}
        seen_rel: set[str] = set()
        for _kind, _lbl, root in self._search_roots():
            tex_dir = root / "Layout" / "Textures"
            if not tex_dir.is_dir():
                continue
            for p in sorted(tex_dir.glob("*.arc.zst")):
                if p.name.lower() in skip:
                    continue
                rel = f"Layout/Textures/{p.name}"
                if rel in seen_rel:
                    continue
                seen_rel.add(rel)
                layers = self._load_arc_layers(rel)
                for _lk, _ll, mp in layers:
                    if any(any(pt in tname for pt in _JOB_ICON_PROBE_TOKENS) for tname in mp):
                        self._job_icon_arc_cache = rel
                        return rel
        self._job_icon_arc_cache = ""
        return ""

    def _find_bundled_job_icon_png(
        self, jid: str, icon_name: str = ""
    ) -> tuple[Path | None, str, str]:
        if self._job_icon_pngs_lower is None:
            self._job_icon_pngs_lower = {}
            if BUNDLED_JOB_ICONS_DIR.is_dir():
                for p in BUNDLED_JOB_ICONS_DIR.glob("*.png"):
                    self._job_icon_pngs_lower[p.stem] = p
                    self._job_icon_pngs_lower[p.stem.lower()] = p
        if not self._job_icon_pngs_lower:
            return None, "", ""

        def _lookup(name: str) -> Path | None:
            if not name:
                return None
            return self._job_icon_pngs_lower.get(name) or self._job_icon_pngs_lower.get(name.lower())  # type: ignore[union-attr]

        tok = str(icon_name or "").strip()
        if tok:
            hit = _lookup(tok)
            if hit is not None:
                return hit, "explicit", ""
            if tok.endswith("下馬") and len(tok) > 2:
                hit_dm = _lookup(tok[:-2])
                if hit_dm is not None:
                    return hit_dm, "auto", ""

        fallback_cands: list[str] = []
        j_clean = str(jid or "").strip()
        if j_clean:
            fallback_cands.append(j_clean)
            j_short = j_clean.removeprefix("JID_").strip()
            if j_short and j_short not in fallback_cands:
                fallback_cands.append(j_short)
            if j_short.endswith("下馬") and len(j_short) > 2:
                j_base = j_short[:-2]
                if j_base not in fallback_cands:
                    fallback_cands.append(j_base)

        for cand in fallback_cands:
            hit = _lookup(cand)
            if hit is not None:
                if tok:
                    return hit, "explicit_fallback", tok
                return hit, "auto", ""
        return None, "missing_explicit" if tok else "", tok

    @staticmethod
    def _composite_job_clr_layer(base_img: Any, clr_img: Any, tint_rgb: tuple[int, int, int]) -> Any:
        """Overlay FEFW's grayscale `*_Clr` faction mask onto the base 32x32 job sprite."""
        if _PILImage is None:
            return base_img
        base = base_img.convert("RGBA")
        clr = clr_img.convert("RGBA")
        if clr.size != base.size:
            clr = clr.resize(base.size, _PILImage.Resampling.NEAREST)
        tr, tg, tb = tint_rgb
        r_ch, g_ch, b_ch, a_ch = clr.split()
        r_ch = r_ch.point(lambda v: (v * tr) // 255)
        g_ch = g_ch.point(lambda v: (v * tg) // 255)
        b_ch = b_ch.point(lambda v: (v * tb) // 255)
        tinted = _PILImage.merge("RGBA", (r_ch, g_ch, b_ch, a_ch))
        return _PILImage.alpha_composite(base, tinted)

    def resolve_job_icon_detail(
        self,
        jid: str,
        *,
        icon_name: str = "",
        sex: int = 0,
        arc_rel: str = "",
    ) -> tuple[str | None, str, str]:
        """Resolve a Job.bin row to `(tex_name, match_mode, missing_explicit)` in `Icon_Job.arc.zst`.

        In FEFW `Layout/Textures/Icon_Job.arc.zst`, class sprites are named `JID_<アイコン名>男`,
        `JID_<アイコン名>女`, or `JID_<アイコン名>` (plus optional `*_Clr` faction tint masks).
        Dismounted classes (`*下馬`) fall back cleanly to their mounted class sprite.
        """
        tok = str(icon_name or "").strip()
        target_arc = str(arc_rel or "").strip() or self.detect_job_icon_arc()
        if not target_arc:
            return None, "unconfigured", tok
        layers = self._load_arc_layers(target_arc)
        if not layers:
            return None, "", tok

        def _has(name: str) -> bool:
            return any(name in mp for _k, _l, mp in layers)

        def _variants(base_tok: str) -> list[str]:
            if not base_tok:
                return []
            jid_form = base_tok if base_tok.startswith("JID_") else f"JID_{base_tok}"
            out: list[str] = []
            if sex == 2:
                suffixes = ("女", "", "男", "小")
            elif sex == 1:
                suffixes = ("男", "", "女", "小")
            else:
                suffixes = ("男", "女", "", "小")
            for suf in suffixes:
                cand = f"{jid_form}{suf}"
                if cand not in out:
                    out.append(cand)
            for extra in (base_tok, f"IconJob_{base_tok}", f"JobIcon_{base_tok}"):
                if extra not in out:
                    out.append(extra)
            return out

        # 1. Explicit アイコン名 match
        if tok:
            for cand in _variants(tok):
                if _has(cand):
                    return cand, "explicit", ""
            # 2. Explicit dismount icon (*下馬 -> mounted base) BEFORE falling back to target job's own JID
            if tok.endswith("下馬") and len(tok) > 2:
                for cand in _variants(tok[:-2]):
                    if _has(cand):
                        return cand, "auto", ""

        # 3 & 4. Auto fallback: current job's JID, then current job's mounted base (*下馬)
        fallback_bases: list[str] = []
        if jid:
            fallback_bases.append(jid)
            if jid.endswith("下馬") and len(jid) > 2:
                stripped_jid = jid[:-2]
                if stripped_jid not in fallback_bases:
                    fallback_bases.append(stripped_jid)
        for fb in fallback_bases:
            for cand in _variants(fb):
                if _has(cand):
                    if tok:
                        return cand, "explicit_fallback", tok
                    return cand, "auto", ""

        return None, "missing_explicit" if tok else "", tok

    def load_job_icon(
        self,
        jid: str,
        *,
        icon_name: str = "",
        sex: int = 0,
        arc_rel: str = "",
        tint_rgb: tuple[int, int, int] = (82, 160, 255),
    ) -> AssetImageResult | None:
        """Decode & composite a Job.bin sprite (`base` + `*_Clr` tint layer) from `Icon_Job.arc.zst`."""
        target_arc = str(arc_rel or "").strip() or self.detect_job_icon_arc()
        if target_arc:
            tex, mode, miss = self.resolve_job_icon_detail(jid, icon_name=icon_name, sex=sex, arc_rel=target_arc)
            if tex:
                cache_key = ("job_icon_comp", target_arc, tex, mode, miss, tint_rgb)
                if cache_key in self._pil_cache:
                    self._pil_cache.move_to_end(cache_key)
                    return self._pil_cache[cache_key]
                res = self.load_icon_from_arc(target_arc, tex)
                if res is not None and res.pil_image is not None:
                    pil_img = res.pil_image
                    clr_res = self.load_icon_from_arc(target_arc, f"{tex}_Clr")
                    if clr_res is not None and clr_res.pil_image is not None:
                        pil_img = self._composite_job_clr_layer(pil_img, clr_res.pil_image, tint_rgb)
                    # Note if both male/female variants exist
                    note_txt = tex
                    if tex.endswith(("男", "女")):
                        opp = tex[:-1] + ("女" if tex.endswith("男") else "男")
                        if self._find_in_arc(target_arc, opp) is not None:
                            note_txt = f"{tex}（含男/女版）"
                    out = replace(res, pil_image=pil_img, note=note_txt, match_mode=mode, missing_explicit=miss)
                    self._put_pil_cache(cache_key, out, max_items=256)
                    return out
        png, png_mode, png_miss = self._find_bundled_job_icon_png(jid, icon_name=icon_name)
        if png is not None and HAS_PILLOW and _PILImage is not None:
            try:
                pil_img = _PILImage.open(png).convert("RGBA")
                return AssetImageResult(
                    pil_image=pil_img,
                    png_path=png,
                    width=pil_img.width,
                    height=pil_img.height,
                    source_kind="bundled",
                    source_label="本地 icons/jobs",
                    format_str="PNG",
                    note=png.name,
                    match_mode=png_mode,
                    missing_explicit=png_miss,
                )
            except Exception:
                return None
        return None

    def load_job_icon_tk(
        self,
        jid: str,
        *,
        icon_name: str = "",
        sex: int = 0,
        tint_rgb: tuple[int, int, int] = (82, 160, 255),
        size: int = 20,
    ) -> tk.PhotoImage | None:
        """Load a cached small `tk.PhotoImage` thumbnail for a job row in Treeview lists."""
        if not can_decode_bntx():
            return None
        key = ("job_icon_tk", jid, icon_name, sex, tint_rgb, size)
        if key in self._tk_thumb_cache:
            self._tk_thumb_cache.move_to_end(key)
            return self._tk_thumb_cache[key]
        res = self.load_job_icon(jid, icon_name=icon_name, sex=sex, tint_rgb=tint_rgb)
        photo = (
            pil_to_tk_photo(res.pil_image, size, size, fit_square=True)
            if (res is not None and res.pil_image is not None)
            else None
        )
        self._tk_thumb_cache[key] = photo
        self._tk_thumb_cache.move_to_end(key)
        while len(self._tk_thumb_cache) > 512:
            self._tk_thumb_cache.popitem(last=False)
        return photo

    # ------------------------------------------------------------------ Bundled Icon Lookup + Thumbnails
    def _ensure_bundled_index(self) -> None:
        if self._icon_files_lower is None:
            self._icon_files_lower = {}
            if self.icons_dir.is_dir():
                for p in self.icons_dir.glob("*.png"):
                    self._icon_files_lower[p.stem.lower()] = p
                    self._icon_files_lower[p.stem] = p
        if self._unit_meta_by_hash is None:
            self._unit_meta_by_hash = {}
            uid_path = HERE / "unit_ids.json"
            if uid_path.is_file():
                try:
                    raw = json.loads(uid_path.read_text(encoding="utf-8"))
                    for k_hex, meta in raw.items():
                        try:
                            self._unit_meta_by_hash[int(k_hex, 16)] = meta
                        except ValueError:
                            pass
                except Exception:
                    pass

    def find_bundled_unit_icon(self, *, pid: str = "", name_zh: str = "", name_en: str = "") -> Path | None:
        """Match a unit to `icons/units/*.png` using `unit_ids.json`, PID, English slug, or Chinese name."""
        self._ensure_bundled_index()
        assert self._icon_files_lower is not None and self._unit_meta_by_hash is not None
        if not self._icon_files_lower:
            return None

        base_pid = _unit_base_pid(pid)
        uid_hex = ""
        if pid:
            for cand_pid in (pid, base_pid) if base_pid != pid else (pid,):
                h = _fnv1a_32_fefw(cand_pid)
                if not uid_hex:
                    uid_hex = f"{h:08x}"
                meta = self._unit_meta_by_hash.get(h)
                if meta:
                    if not name_en:
                        name_en = meta.get("name_en") or meta.get("name") or ""
                    break

        cands: list[str] = []
        for raw in (
            uid_hex,
            name_en,
            _slug(name_en),
            name_zh,
            _slug(name_zh),
            pid,
            pid[4:] if pid.startswith("PID_") else "",
            base_pid,
            base_pid[4:] if base_pid.startswith("PID_") else "",
        ):
            if raw and raw not in cands:
                cands.append(raw)
        for stem in cands:
            hit = self._icon_files_lower.get(stem) or self._icon_files_lower.get(stem.lower())
            if hit is not None:
                return hit
        return None

    def load_unit_thumb_tk(
        self,
        *,
        pid: str = "",
        fid_key: str = "",
        fallback_fid: str = "",
        name_zh: str = "",
        size: int = 24,
        prefer_game_arc: bool = True,
    ) -> tk.PhotoImage | None:
        """Load a cached small `tk.PhotoImage` thumbnail for Treeview rows or model prototype cards."""
        key = ("thumb", pid, fid_key, fallback_fid, size, prefer_game_arc)
        if key in self._tk_thumb_cache:
            self._tk_thumb_cache.move_to_end(key)
            return self._tk_thumb_cache[key]

        photo: tk.PhotoImage | None = None
        if prefer_game_arc and (fid_key or fallback_fid) and can_decode_bntx():
            res = self.load_face_portrait(
                fid_key, expr="Face1", pid=pid, name_zh=name_zh, fallback_fid=fallback_fid
            )
            if res is not None:
                if res.pil_image is not None:
                    photo = pil_to_tk_photo(res.pil_image, size, size, fit_square=True)
                elif res.png_path is not None:
                    photo = png_file_to_tk_photo(res.png_path, size, size, fit_square=True)
        else:
            png = self.find_bundled_unit_icon(pid=pid, name_zh=name_zh)
            if png is not None:
                photo = png_file_to_tk_photo(png, size, size, fit_square=True)

        self._tk_thumb_cache[key] = photo
        self._tk_thumb_cache.move_to_end(key)
        while len(self._tk_thumb_cache) > 512:
            self._tk_thumb_cache.popitem(last=False)
        return photo
