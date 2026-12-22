"""mod_merge_msbt.py - Headless (no-Tk) label-level MSBT three-way merge and readback verification.

Handles `Msg/<lang>/*.msbt.zst` files for two-Mod merging:
- Strict parsing & validation (complete Zstd frame / EOF & unused data, duplicate labels before
  dict overwrite, LBL1 hash bucket membership, out-of-range indices, per-entry TXT2 NUL/UTF-8/
  UTF-16LE/control-tag bounds, auxiliary section alignment & pointer bounds)
- Label-level three-way comparison on raw TXT2 entry bytes (preserving control codes,
  indexed arguments, literal `{0}`, tildes, newlines, fullwidth chars, unlabeled entries,
  shared-index aliases, and per-entry ATR1/TSY1/AOCM attributes)
- Readable display formatting strictly separated from raw binary payloads
- Lossless rebuilding / whole-source fast-path / vanilla-equivalent omission
- Full disk readback verification covering encoding, version, section/aux schema, every label
  (modified and unmodified), unlabeled entries, and unmapped ATR1/unknown sections
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
import struct

import mod_session_base as msb
import msbt

CHOICE_A = "A"
CHOICE_B = "B"
CHOICE_BASE = "BASE"
VALID_CHOICES = frozenset({CHOICE_A, CHOICE_B, CHOICE_BASE})

MSBT_ABSENT_DISPLAY = "（不存在）"
MSBT_DELETED_DISPLAY = "（已删除）"
MSBT_EMPTY_DISPLAY = "（空文本）"
MSBT_DROP_ADDED_DISPLAY = "（不保留新增）"

_PASSTHROUGH_AUX_SECTIONS = frozenset({"ATO1", "ATR1", "TSY1", "AOCM"})

_SYSTEM_STATUS_MARKERS = frozenset({
    MSBT_ABSENT_DISPLAY,
    MSBT_DELETED_DISPLAY,
    MSBT_EMPTY_DISPLAY,
    MSBT_DROP_ADDED_DISPLAY,
})

_KNOWN_SECTIONS = frozenset({"LBL1", "ATO1", "ATR1", "TSY1", "TXT2", "AOCM"})
_AOCM_MAX_ENTRIES = 65535
_UNMAPPED_ATO1_MSG = "ATO1 指针表缺失或无法确定完整的字符串指针布局"


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------

class MsbtBlockError(ValueError):
    """Raised when an MSBT input or merge operation cannot be performed losslessly."""

    def __init__(self, reason: str, *, section: str = "", label: str = "") -> None:
        super().__init__(reason)
        self.reason = reason
        self.section = section
        self.label = label


class MsbtAuxCompatError(MsbtBlockError):
    """Raised ONLY in Phase 2 auxiliary-section checks after Phase 1 core MSBT validation passed."""


class MsbtUnresolvedConflictError(ValueError):
    """Raised during export when an MSBT label conflict lacks a valid choice."""


class MsbtReadbackError(ValueError):
    """Raised when staged MSBT readback does not match the merged plan."""


# ---------------------------------------------------------------------------
# Path & Conflict ID Helpers
# ---------------------------------------------------------------------------

def is_msbt_rel_path(rel_posix: str) -> bool:
    """Return True if canonical RomFS relative path is `Msg/<lang>/*.msbt.zst`."""
    parts = Path(rel_posix).parts
    return len(parts) >= 3 and parts[0].lower() == "msg" and rel_posix.lower().endswith(".msbt.zst")


def msbt_lang_from_rel(rel_posix: str) -> str:
    """Extract the language directory segment from `Msg/<lang>/...`."""
    parts = Path(rel_posix).parts
    return parts[1] if len(parts) >= 3 and parts[0].lower() == "msg" else ""


def make_msbt_conflict_id(rel_path: str, label: str) -> str:
    """Canonical conflict ID matching `mod_merge.make_conflict_id(rel_path, 'MSBT', '', label, 'text')`."""
    return json.dumps(
        [rel_path, "MSBT", "", label, "text"],
        ensure_ascii=False,
        separators=(",", ":"),
    )


# ---------------------------------------------------------------------------
# Display Formatting (strictly separated from raw bytes)
# ---------------------------------------------------------------------------

def _decode_utf8_chunk_lossless_display(chunk: bytes) -> str:
    """Decode UTF-8 text chunk for display; show invalid byte sequences explicitly."""
    if not chunk:
        return ""
    try:
        s = chunk.decode("utf-8")
    except UnicodeDecodeError:
        out: list[str] = []
        i = 0
        n = len(chunk)
        while i < n:
            end = i + 1
            while end <= n:
                try:
                    chunk[i:end].decode("utf-8")
                    break
                except UnicodeDecodeError:
                    if end - i >= 4 or end == n:
                        end = -1
                        break
                    end += 1
            if end == -1:
                out.append(f"⟦字节:{chunk[i]:02x}⟧")
                i += 1
            else:
                out.append(chunk[i:end].decode("utf-8"))
                i = end
        s = "".join(out)
    return s.replace("\ue201", "～⟦U+E201⟧")


def _format_ctrl_tag(group: int, tag_type: int, params: bytes) -> str:
    if group == 1 and len(params) == 0:
        return f"⟦参数:{tag_type}⟧"
    if group == 0 and tag_type == 3 and len(params) == 2:
        cid = struct.unpack_from("<H", params, 0)[0]
        if cid in (0x00FF, 0xFFFF):
            return f"⟦颜色:重置({cid:04x})⟧"
        return f"⟦颜色:{cid}⟧"
    if group == 0 and tag_type == 0:
        return f"⟦注音:{params.hex()}⟧"
    if not params:
        return f"⟦控制:g{group}:t{tag_type}⟧"
    return f"⟦控制:g{group}:t{tag_type}:{params.hex()}⟧"


def _disambiguate_literal_marker(text: str) -> str:
    if text in _SYSTEM_STATUS_MARKERS:
        return f"「{text}」（字面文本）"
    return text


def _format_utf8_blob(blob: bytes, *, show_raw_note: bool = False) -> str:
    n = len(blob)
    nul_pos = -1
    parts: list[str] = []

    try_fast = True
    i = 0
    while i < n:
        b = blob[i]
        if b == 0:
            nul_pos = i
            break
        if b == 0x0E:
            if (
                i + 7 <= n
                and blob[i : i + 3] == b"\x0e\x01\x00"
                and blob[i + 4 : i + 7] == b"\x00\x00\x00"
            ):
                i += 7
                continue
            try_fast = False
            break
        if b == 0x0F:
            try_fast = False
            break
        i += 1

    if try_fast and nul_pos >= 0:
        try:
            segs = msbt.split_utf8_arg_segments(blob[: nul_pos + 1])
            if msbt.encode_utf8_arg_segments(segs) == blob[: nul_pos + 1]:
                for seg in segs:
                    if isinstance(seg, int) and not isinstance(seg, bool):
                        parts.append(f"⟦参数:{seg}⟧")
                    else:
                        parts.append(str(seg).replace("\ue201", "～⟦U+E201⟧"))
            else:
                try_fast = False
        except ValueError:
            try_fast = False
    else:
        try_fast = False

    if not try_fast:
        parts.clear()
        nul_pos = -1
        i = 0
        start = 0
        while i < n:
            b = blob[i]
            if b == 0:
                if i > start:
                    parts.append(_decode_utf8_chunk_lossless_display(blob[start:i]))
                nul_pos = i
                break
            if b == 0x0E:
                if i > start:
                    parts.append(_decode_utf8_chunk_lossless_display(blob[start:i]))
                if i + 7 <= n:
                    g, t, psz = struct.unpack_from("<HHH", blob, i + 1)
                    if i + 7 + psz <= n:
                        parts.append(_format_ctrl_tag(g, t, blob[i + 7 : i + 7 + psz]))
                        i += 7 + psz
                        start = i
                        continue
                parts.append(f"⟦控制原始:{blob[i:].hex()}⟧")
                start = n
                i = n
                break
            if b == 0x0F:
                if i > start:
                    parts.append(_decode_utf8_chunk_lossless_display(blob[start:i]))
                if i + 5 <= n:
                    g, t = struct.unpack_from("<HH", blob, i + 1)
                    parts.append(f"⟦结束控制:g{g}:t{t}⟧")
                    i += 5
                    start = i
                    continue
                parts.append(f"⟦控制原始:{blob[i:].hex()}⟧")
                start = n
                i = n
                break
            i += 1
        else:
            if start < n:
                parts.append(_decode_utf8_chunk_lossless_display(blob[start:n]))

    raw_disp = "".join(parts)
    if not raw_disp:
        base_disp = MSBT_EMPTY_DISPLAY
    else:
        base_disp = _disambiguate_literal_marker(raw_disp)

    if nul_pos >= 0:
        tail = blob[nul_pos + 1 :]
        if tail:
            if any(x != 0 for x in tail):
                base_disp += f"⟦尾随字节:{tail.hex()}⟧"
            elif show_raw_note:
                base_disp += f"⟦尾随00×{len(tail)}⟧"
    elif show_raw_note:
        base_disp += "⟦无NUL终止⟧"

    return base_disp


def _format_utf16_blob(blob: bytes, *, show_raw_note: bool = False) -> str:
    n = len(blob)
    parts: list[str] = []
    nul_pos = -1
    i = 0
    start = 0
    while i + 2 <= n:
        code = struct.unpack_from("<H", blob, i)[0]
        if code == 0:
            if i > start:
                parts.append(blob[start:i].decode("utf-16-le", "replace").replace("\ue201", "～⟦U+E201⟧"))
            nul_pos = i
            break
        if code == 0x000E:
            if i > start:
                parts.append(blob[start:i].decode("utf-16-le", "replace").replace("\ue201", "～⟦U+E201⟧"))
            if i + 8 <= n:
                g, t, psz = struct.unpack_from("<HHH", blob, i + 2)
                if i + 8 + psz <= n:
                    parts.append(_format_ctrl_tag(g, t, blob[i + 8 : i + 8 + psz]))
                    i += 8 + psz
                    start = i
                    continue
            parts.append(f"⟦控制原始:{blob[i:].hex()}⟧")
            start = n
            i = n
            break
        if code == 0x000F:
            if i > start:
                parts.append(blob[start:i].decode("utf-16-le", "replace").replace("\ue201", "～⟦U+E201⟧"))
            if i + 6 <= n:
                g, t = struct.unpack_from("<HH", blob, i + 2)
                parts.append(f"⟦结束控制:g{g}:t{t}⟧")
                i += 6
                start = i
                continue
            parts.append(f"⟦控制原始:{blob[i:].hex()}⟧")
            start = n
            i = n
            break
        i += 2
    else:
        if start < n:
            even_end = start + ((n - start) & ~1)
            if even_end > start:
                parts.append(blob[start:even_end].decode("utf-16-le", "replace").replace("\ue201", "～⟦U+E201⟧"))
            if even_end < n:
                parts.append(f"⟦残余字节:{blob[even_end:].hex()}⟧")

    raw_disp = "".join(parts)
    if not raw_disp:
        base_disp = MSBT_EMPTY_DISPLAY
    else:
        base_disp = _disambiguate_literal_marker(raw_disp)

    if nul_pos >= 0:
        tail = blob[nul_pos + 2 :]
        if tail:
            if any(x != 0 for x in tail):
                base_disp += f"⟦尾随字节:{tail.hex()}⟧"
            elif show_raw_note:
                base_disp += f"⟦尾随00×{len(tail)}⟧"
    elif show_raw_note:
        base_disp += "⟦无NUL终止⟧"

    return base_disp


def format_msbt_blob_display(
    blob: bytes | None,
    *,
    utf16: bool = False,
    existed_in_base: bool = False,
    show_raw_note: bool = False,
) -> str:
    """Format raw TXT2 entry bytes into an unambiguous human-readable display string."""
    if blob is None:
        return MSBT_DELETED_DISPLAY if existed_in_base else MSBT_ABSENT_DISPLAY
    if utf16:
        return _format_utf16_blob(blob, show_raw_note=show_raw_note)
    return _format_utf8_blob(blob, show_raw_note=show_raw_note)


def _format_triple_displays(
    b_blob: bytes | None,
    a_blob: bytes | None,
    o_blob: bytes | None,
    *,
    utf16: bool,
) -> tuple[str, str, str]:
    """Format (base, A, B) display strings, adding raw byte notes if distinct blobs look identical."""
    in_base = b_blob is not None
    b_disp = format_msbt_blob_display(b_blob, utf16=utf16, existed_in_base=False)
    a_disp = format_msbt_blob_display(a_blob, utf16=utf16, existed_in_base=in_base)
    o_disp = format_msbt_blob_display(o_blob, utf16=utf16, existed_in_base=in_base)

    def _has_visual_collision(bd: str, ad: str, od: str) -> bool:
        pairs = (
            (b_blob, a_blob, bd, ad),
            (b_blob, o_blob, bd, od),
            (a_blob, o_blob, ad, od),
        )
        return any(x is not None and y is not None and x != y and dx == dy for x, y, dx, dy in pairs)

    if _has_visual_collision(b_disp, a_disp, o_disp):
        b_disp = format_msbt_blob_display(b_blob, utf16=utf16, existed_in_base=False, show_raw_note=True)
        a_disp = format_msbt_blob_display(a_blob, utf16=utf16, existed_in_base=in_base, show_raw_note=True)
        o_disp = format_msbt_blob_display(o_blob, utf16=utf16, existed_in_base=in_base, show_raw_note=True)
    if _has_visual_collision(b_disp, a_disp, o_disp):
        if b_blob is not None:
            b_disp += f" [sha256:{hashlib.sha256(b_blob).hexdigest()[:8]}]"
        if a_blob is not None:
            a_disp += f" [sha256:{hashlib.sha256(a_blob).hexdigest()[:8]}]"
        if o_blob is not None:
            o_disp += f" [sha256:{hashlib.sha256(o_blob).hexdigest()[:8]}]"
    return b_disp, a_disp, o_disp


# ---------------------------------------------------------------------------
# Strict MSBT Parsing & Auxiliary Section Models
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class AuxSchema:
    """Structural layout of auxiliary MSBT sections for cross-source compatibility & readback checks."""

    section_order: tuple[str, ...]
    has_ato1: bool
    ato1_bytes: bytes | None
    has_atr1: bool
    atr_attr_sz: int
    atr_str_offs: tuple[int, ...]
    atr_has_unmapped_tail: bool
    has_tsy1: bool
    has_aocm: bool
    unknown_section_tags: tuple[str, ...]


@dataclass(frozen=True)
class AuxEntry:
    """Normalized, offset-independent auxiliary attributes for a single TXT2 index."""

    atr_fixed: bytes | None
    atr_strings: tuple[bytes, ...]
    tsy: bytes | None
    aocm: int | None

    def diff_sections(self, other: AuxEntry) -> list[str]:
        diffs: list[str] = []
        if self.atr_fixed != other.atr_fixed or self.atr_strings != other.atr_strings:
            diffs.append("ATR1")
        if self.tsy != other.tsy:
            diffs.append("TSY1")
        if self.aocm != other.aocm:
            diffs.append("AOCM")
        return diffs


@dataclass
class ParsedMsbt:
    """Strictly validated MSBT document loaded via `msbt.load_doc_bytes`."""

    raw_zst: bytes
    raw_msbt: bytes
    doc: msbt.MsbtDocument
    encoding: int  # 0 = UTF-8, 1 = UTF-16LE
    version: int
    aux_schema: AuxSchema
    aux_entries: list[AuxEntry]
    atr1_raw: bytes | None
    unknown_sections: dict[str, bytes]
    label_to_idx: dict[str, int]
    idx_to_labels: dict[int, list[str]]
    unlabeled_indices: tuple[int, ...]

    @property
    def utf16(self) -> bool:
        return self.encoding == 1

    def has_label(self, label: str) -> bool:
        return label in self.label_to_idx

    def blob(self, label: str) -> bytes | None:
        idx = self.label_to_idx.get(label)
        return self.doc.txt_entries[idx] if idx is not None else None

    def aux(self, label: str) -> AuxEntry | None:
        idx = self.label_to_idx.get(label)
        return self.aux_entries[idx] if idx is not None else None

    def unlabeled_snapshot(self) -> dict[int, tuple[bytes, AuxEntry]]:
        return {idx: (self.doc.txt_entries[idx], self.aux_entries[idx]) for idx in self.unlabeled_indices}


def _find_utf16_nul(buf: bytes, start: int) -> int:
    pos = start
    end = len(buf)
    while pos + 2 <= end:
        if buf[pos] == 0 and buf[pos + 1] == 0:
            return pos
        pos += 2
    return -1


def _decompress_zstd_strict(raw_zst: bytes, *, rel_path: str, side_label: str) -> bytes:
    """Decompress a single complete Zstd frame and reject truncated frames or trailing garbage."""
    import zstandard

    if not raw_zst:
        raise MsbtBlockError(f"{side_label} 的 {rel_path} 文件为空，不是有效的 Zstd 压缩数据", section="ZSTD")
    try:
        dobj = zstandard.ZstdDecompressor().decompressobj()
        raw = dobj.decompress(raw_zst)
        tail = dobj.flush()
        if tail:
            raw += tail
    except Exception as exc:
        raise MsbtBlockError(f"{side_label} 的 {rel_path} Zstd 解压失败：{exc}", section="ZSTD") from exc
    if not dobj.eof:
        raise MsbtBlockError(
            f"{side_label} 的 {rel_path} Zstd 压缩帧不完整或已被截断（未到达帧尾 / 校验缺失）",
            section="ZSTD",
        )
    if dobj.unused_data:
        raise MsbtBlockError(
            f"{side_label} 的 {rel_path} Zstd 压缩帧末尾存在多余未消费数据（{len(dobj.unused_data)} B）",
            section="ZSTD",
        )
    return raw


def _validate_txt2_entry_strict(
    blob: bytes,
    *,
    entry_idx: int,
    encoding: int,
    rel_path: str,
    side_label: str,
    label_hint: str,
) -> None:
    """Validate TXT2 entry non-emptiness, NUL terminator, text encoding, and control tag bounds."""
    loc = f"标签 {label_hint} (TXT2 #{entry_idx})" if label_hint else f"无标签条目 TXT2 #{entry_idx}"
    n = len(blob)
    if n == 0:
        raise MsbtBlockError(
            f"{side_label} 的 {rel_path} [TXT2] {loc} 长度为 0，缺少有效文本及终止符",
            section="TXT2",
            label=label_hint,
        )

    if encoding == 0:
        i = 0
        start = 0
        found_nul = False
        while i < n:
            b = blob[i]
            if b == 0:
                try:
                    blob[start:i].decode("utf-8")
                except UnicodeDecodeError as exc:
                    raise MsbtBlockError(
                        f"{side_label} 的 {rel_path} [TXT2] {loc} 包含非法 UTF-8 字节：{exc}",
                        section="TXT2",
                        label=label_hint,
                    ) from exc
                found_nul = True
                break
            if b == 0x0E:
                try:
                    blob[start:i].decode("utf-8")
                except UnicodeDecodeError as exc:
                    raise MsbtBlockError(
                        f"{side_label} 的 {rel_path} [TXT2] {loc} 控制码前包含非法 UTF-8 字节：{exc}",
                        section="TXT2",
                        label=label_hint,
                    ) from exc
                if i + 7 > n:
                    raise MsbtBlockError(
                        f"{side_label} 的 {rel_path} [TXT2] {loc} 在偏移 {i} 处存在截断的 0x0E 控制码头",
                        section="TXT2",
                        label=label_hint,
                    )
                _g, _t, psz = struct.unpack_from("<HHH", blob, i + 1)
                if i + 7 + psz > n:
                    raise MsbtBlockError(
                        f"{side_label} 的 {rel_path} [TXT2] {loc} 在偏移 {i} 处控制码声明参数长度 {psz} B 超出条目边界（剩余 {n - i - 7} B）",
                        section="TXT2",
                        label=label_hint,
                    )
                i += 7 + psz
                start = i
                continue
            if b == 0x0F:
                try:
                    blob[start:i].decode("utf-8")
                except UnicodeDecodeError as exc:
                    raise MsbtBlockError(
                        f"{side_label} 的 {rel_path} [TXT2] {loc} 结束控制码前包含非法 UTF-8 字节：{exc}",
                        section="TXT2",
                        label=label_hint,
                    ) from exc
                if i + 5 > n:
                    raise MsbtBlockError(
                        f"{side_label} 的 {rel_path} [TXT2] {loc} 在偏移 {i} 处存在截断的 0x0F 结束控制码",
                        section="TXT2",
                        label=label_hint,
                    )
                i += 5
                start = i
                continue
            i += 1
        if not found_nul:
            raise MsbtBlockError(
                f"{side_label} 的 {rel_path} [TXT2] {loc} 缺少 NUL (0x00) 终止符",
                section="TXT2",
                label=label_hint,
            )
        return

    # UTF-16LE validation
    if n < 2 or (n % 2) != 0:
        raise MsbtBlockError(
            f"{side_label} 的 {rel_path} [TXT2] {loc} UTF-16LE 字节长度 ({n} B) 非法",
            section="TXT2",
            label=label_hint,
        )
    i = 0
    start = 0
    found_nul = False
    while i + 2 <= n:
        code = struct.unpack_from("<H", blob, i)[0]
        if code == 0:
            try:
                blob[start:i].decode("utf-16-le")
            except UnicodeDecodeError as exc:
                raise MsbtBlockError(
                    f"{side_label} 的 {rel_path} [TXT2] {loc} 包含非法 UTF-16LE 代理对：{exc}",
                    section="TXT2",
                    label=label_hint,
                ) from exc
            found_nul = True
            break
        if code == 0x000E:
            try:
                blob[start:i].decode("utf-16-le")
            except UnicodeDecodeError as exc:
                raise MsbtBlockError(
                    f"{side_label} 的 {rel_path} [TXT2] {loc} 控制码前包含非法 UTF-16LE 代理对：{exc}",
                    section="TXT2",
                    label=label_hint,
                ) from exc
            if i + 8 > n:
                raise MsbtBlockError(
                    f"{side_label} 的 {rel_path} [TXT2] {loc} 在偏移 {i} 处存在截断的 UTF-16 0x000E 控制码头",
                    section="TXT2",
                    label=label_hint,
                )
            _g, _t, psz = struct.unpack_from("<HHH", blob, i + 2)
            if (psz % 2) != 0 or i + 8 + psz > n:
                raise MsbtBlockError(
                    f"{side_label} 的 {rel_path} [TXT2] {loc} 在偏移 {i} 处 UTF-16 控制码参数长度 {psz} B 越界或未对齐",
                    section="TXT2",
                    label=label_hint,
                )
            i += 8 + psz
            start = i
            continue
        if code == 0x000F:
            try:
                blob[start:i].decode("utf-16-le")
            except UnicodeDecodeError as exc:
                raise MsbtBlockError(
                    f"{side_label} 的 {rel_path} [TXT2] {loc} 结束控制码前包含非法 UTF-16LE 代理对：{exc}",
                    section="TXT2",
                    label=label_hint,
                ) from exc
            if i + 6 > n:
                raise MsbtBlockError(
                    f"{side_label} 的 {rel_path} [TXT2] {loc} 在偏移 {i} 处存在截断的 UTF-16 0x000F 结束控制码",
                    section="TXT2",
                    label=label_hint,
                )
            i += 6
            start = i
            continue
        i += 2
    if not found_nul:
        raise MsbtBlockError(
            f"{side_label} 的 {rel_path} [TXT2] {loc} 缺少 UTF-16LE NUL (0x0000) 终止符",
            section="TXT2",
            label=label_hint,
        )


def parse_msbt_strict(
    raw_zst: bytes,
    *,
    rel_path: str,
    side_label: str,
) -> ParsedMsbt:
    """Decompress and strictly validate a `.msbt.zst` payload before loading via `msbt.load_doc_bytes`."""
    raw = _decompress_zstd_strict(raw_zst, rel_path=rel_path, side_label=side_label)

    if len(raw) < 32 or raw[:8] != b"MsgStdBn":
        raise MsbtBlockError(
            f"{side_label} 的 {rel_path} 不是有效的 MSBT 二进制（缺少 MsgStdBn 文件头或长度不足）",
            section="HEADER",
        )

    bom = raw[0x08:0x0A]
    if bom != b"\xff\xfe":
        raise MsbtBlockError(
            f"{side_label} 的 {rel_path} 使用了不支持的字节序标记 {bom.hex()}（仅支持小端序 ff fe）",
            section="HEADER",
        )

    encoding = raw[0x0C]
    if encoding not in (0, 1):
        raise MsbtBlockError(
            f"{side_label} 的 {rel_path} 使用了不支持的字符编码类型 {encoding}（仅支持 UTF-8 / UTF-16LE）",
            section="HEADER",
        )
    version = raw[0x0D]
    sec_cnt = struct.unpack_from("<H", raw, 14)[0]
    declared_size = struct.unpack_from("<I", raw, 18)[0]
    if declared_size != len(raw):
        raise MsbtBlockError(
            f"{side_label} 的 {rel_path} 文件头声明大小 ({declared_size} B) 与实际解压大小 ({len(raw)} B) 不一致",
            section="HEADER",
        )

    sec_order: list[str] = []
    sec_map: dict[str, bytes] = {}
    pos = 32
    last_data_end = 32
    for sec_idx in range(sec_cnt):
        if pos + 16 > len(raw):
            raise MsbtBlockError(
                f"{side_label} 的 {rel_path} 第 {sec_idx} 个区段头越界或文件被截断",
                section="SECTION",
            )
        try:
            tag = raw[pos : pos + 4].decode("ascii")
        except UnicodeDecodeError as exc:
            raise MsbtBlockError(
                f"{side_label} 的 {rel_path} 第 {sec_idx} 个区段标识包含非 ASCII 字节",
                section="SECTION",
            ) from exc
        if tag in sec_map:
            raise MsbtBlockError(
                f"{side_label} 的 {rel_path} 存在重复区段 [{tag}]",
                section=tag,
            )
        ssz = struct.unpack_from("<I", raw, pos + 4)[0]
        data_start = pos + 16
        data_end = data_start + ssz
        if data_end > len(raw):
            raise MsbtBlockError(
                f"{side_label} 的 {rel_path} 区段 [{tag}] 长度越界（声明 {ssz} B，超出文件末尾）",
                section=tag,
            )
        sec_order.append(tag)
        sec_map[tag] = raw[data_start:data_end]
        last_data_end = data_end
        pos = data_start + ((ssz + 15) & ~15)
        if sec_idx + 1 < sec_cnt and pos > len(raw):
            raise MsbtBlockError(
                f"{side_label} 的 {rel_path} 区段 [{tag}] 16 字节对齐填充越界",
                section=tag,
            )

    if pos < len(raw):
        raise MsbtBlockError(
            f"{side_label} 的 {rel_path} 区段数量声明与文件长度不符（遍历 {sec_cnt} 个区段结束于 {pos} B，"
            f"文件实际 {len(raw)} B，存在 {len(raw) - pos} B 未声明的尾部区段或残余数据）",
            section="HEADER",
        )
    if len(raw) != pos and len(raw) != last_data_end:
        raise MsbtBlockError(
            f"{side_label} 的 {rel_path} 末尾对齐填充不完整（末区段结束于 {last_data_end} B，对齐位置 {pos} B，实际 {len(raw)} B）",
            section="HEADER",
        )
    if len(raw) > last_data_end:
        tail_pad = raw[last_data_end : len(raw)]
        if any(b not in (0xAB, 0x00) for b in tail_pad):
            raise MsbtBlockError(
                f"{side_label} 的 {rel_path} 末尾对齐区存在非填充字节（{tail_pad.hex()}）",
                section="HEADER",
            )

    if "LBL1" not in sec_map:
        raise MsbtBlockError(f"{side_label} 的 {rel_path} 缺少必需区段 [LBL1]", section="LBL1")
    if "TXT2" not in sec_map:
        raise MsbtBlockError(f"{side_label} 的 {rel_path} 缺少必需区段 [TXT2]", section="TXT2")

    # Validate TXT2 offset table strictly
    txt = sec_map["TXT2"]
    if len(txt) < 4:
        raise MsbtBlockError(f"{side_label} 的 {rel_path} [TXT2] 区段过短", section="TXT2")
    txt_cnt = struct.unpack_from("<I", txt, 0)[0]
    txt_hdr_end = 4 + 4 * txt_cnt
    if txt_hdr_end > len(txt):
        raise MsbtBlockError(
            f"{side_label} 的 {rel_path} [TXT2] 偏移表越界（声明 {txt_cnt} 条）",
            section="TXT2",
        )
    txt_offs = [struct.unpack_from("<I", txt, 4 + 4 * k)[0] for k in range(txt_cnt)]
    for k, off in enumerate(txt_offs):
        if off < txt_hdr_end or off > len(txt):
            raise MsbtBlockError(
                f"{side_label} 的 {rel_path} [TXT2] 第 {k} 条文本偏移越界（offset={off}, len={len(txt)}）",
                section="TXT2",
            )
        if k > 0 and off < txt_offs[k - 1]:
            raise MsbtBlockError(
                f"{side_label} 的 {rel_path} [TXT2] 偏移表非单调递增（条目 {k - 1}->{k}: {txt_offs[k - 1]} > {off}）",
                section="TXT2",
            )

    # Validate LBL1 strictly BEFORE dictionary insertion (duplicates, hash bucket membership, index bounds)
    lbl = sec_map["LBL1"]
    if len(lbl) < 4:
        raise MsbtBlockError(f"{side_label} 的 {rel_path} [LBL1] 区段过短", section="LBL1")
    num_buckets = struct.unpack_from("<I", lbl, 0)[0]
    lbl_hdr_end = 4 + 8 * num_buckets
    if num_buckets == 0 or lbl_hdr_end > len(lbl):
        raise MsbtBlockError(
            f"{side_label} 的 {rel_path} [LBL1] 哈希桶表无效（num_buckets={num_buckets}）",
            section="LBL1",
        )
    seen_labels: dict[str, int] = {}
    idx_to_labels: dict[int, list[str]] = {}
    for bucket in range(num_buckets):
        cnt, off = struct.unpack_from("<II", lbl, 4 + 8 * bucket)
        if cnt > 0 and (off < lbl_hdr_end or off >= len(lbl)):
            raise MsbtBlockError(
                f"{side_label} 的 {rel_path} [LBL1] 桶 {bucket} 偏移越界（offset={off}）",
                section="LBL1",
            )
        at = off
        for _ in range(cnt):
            if at >= len(lbl):
                raise MsbtBlockError(
                    f"{side_label} 的 {rel_path} [LBL1] 桶 {bucket} 标签条目越界",
                    section="LBL1",
                )
            ln = lbl[at]
            if ln == 0:
                raise MsbtBlockError(
                    f"{side_label} 的 {rel_path} [LBL1] 桶 {bucket} 存在空标签名",
                    section="LBL1",
                )
            if at + 1 + ln + 4 > len(lbl):
                raise MsbtBlockError(
                    f"{side_label} 的 {rel_path} [LBL1] 桶 {bucket} 标签条目被截断",
                    section="LBL1",
                )
            try:
                name = lbl[at + 1 : at + 1 + ln].decode("ascii")
            except UnicodeDecodeError as exc:
                raise MsbtBlockError(
                    f"{side_label} 的 {rel_path} [LBL1] 桶 {bucket} 包含非 ASCII 标签字节",
                    section="LBL1",
                ) from exc
            idx = struct.unpack_from("<I", lbl, at + 1 + ln)[0]
            if name in seen_labels:
                raise MsbtBlockError(
                    f"{side_label} 的 {rel_path} [LBL1] 存在重复标签：{name}",
                    section="LBL1",
                    label=name,
                )
            expected_bucket = msbt._lbl1_hash(name, num_buckets)
            if expected_bucket != bucket:
                raise MsbtBlockError(
                    f"{side_label} 的 {rel_path} [LBL1] 标签 {name} 所在哈希桶错误（位于桶 {bucket}，应为桶 {expected_bucket}）",
                    section="LBL1",
                    label=name,
                )
            if idx >= txt_cnt:
                raise MsbtBlockError(
                    f"{side_label} 的 {rel_path} [LBL1] 标签 {name} 的 TXT2 索引越界：{idx} >= {txt_cnt}",
                    section="LBL1",
                    label=name,
                )
            seen_labels[name] = idx
            idx_to_labels.setdefault(idx, []).append(name)
            at += 1 + ln + 4

    # Validate every TXT2 entry's internal payload (non-empty, NUL terminator, UTF-8/UTF-16LE, control tag bounds)
    txt_ends = txt_offs[1:] + [len(txt)]
    for k in range(txt_cnt):
        lbl_hint = idx_to_labels[k][0] if k in idx_to_labels else ""
        _validate_txt2_entry_strict(
            txt[txt_offs[k] : txt_ends[k]],
            entry_idx=k,
            encoding=encoding,
            rel_path=rel_path,
            side_label=side_label,
            label_hint=lbl_hint,
        )

    # Validate auxiliary sections: ATO1, ATR1, TSY1, AOCM
    has_ato1 = "ATO1" in sec_map
    ato1_bytes = sec_map.get("ATO1")
    has_atr1 = "ATR1" in sec_map
    atr1_raw = sec_map.get("ATR1")
    atr_attr_sz = 0
    atr_str_offs: tuple[int, ...] = ()
    atr_has_unmapped_tail = False
    atr_fixed_list: list[bytes | None] = [None] * txt_cnt
    atr_str_list: list[tuple[bytes, ...]] = [() for _ in range(txt_cnt)]

    if has_ato1:
        assert ato1_bytes is not None
        if len(ato1_bytes) % 4 != 0:
            raise MsbtAuxCompatError(
                f"{side_label} 的 {rel_path} [ATO1] 长度不是 4 字节对齐（{len(ato1_bytes)} B）",
                section="ATO1",
            )

    if has_atr1:
        assert atr1_raw is not None
        atr = atr1_raw
        if len(atr) < 8:
            raise MsbtAuxCompatError(f"{side_label} 的 {rel_path} [ATR1] 区段过短", section="ATR1")
        atr_cnt, atr_attr_sz = struct.unpack_from("<II", atr, 0)
        if atr_cnt != txt_cnt:
            raise MsbtAuxCompatError(
                f"{side_label} 的 {rel_path} [ATR1] 条目数 ({atr_cnt}) 与 TXT2 ({txt_cnt}) 不一致",
                section="ATR1",
            )
        table_end = 8 + atr_cnt * atr_attr_sz
        if table_end > len(atr):
            raise MsbtAuxCompatError(
                f"{side_label} 的 {rel_path} [ATR1] 记录表越界（需要 {table_end} B，实际 {len(atr)} B）",
                section="ATR1",
            )

        str_offs: list[int] = []
        ato_vals: list[int] = []
        ato_covers_all_gaps = False
        if has_ato1 and atr_attr_sz > 0:
            assert ato1_bytes is not None
            ato_vals = [
                v
                for v in struct.unpack_from(f"<{len(ato1_bytes) // 4}I", ato1_bytes, 0)
                if v != 0xFFFFFFFF
            ]
            if sorted(set(ato_vals)) != ato_vals or (ato_vals and ato_vals[-1] >= atr_attr_sz):
                raise MsbtAuxCompatError(
                    f"{side_label} 的 {rel_path} [ATO1] 字段偏移定义无效或超出 ATR1 记录宽度 ({atr_attr_sz})",
                    section="ATO1",
                )
            ato_covers_all_gaps = bool(ato_vals) and ato_vals[0] == 0
            for idx_o, foff in enumerate(ato_vals):
                nxt = ato_vals[idx_o + 1] if idx_o + 1 < len(ato_vals) else atr_attr_sz
                if nxt - foff > 4:
                    ato_covers_all_gaps = False
                if nxt - foff == 4 and foff + 4 <= atr_attr_sz:
                    if atr_cnt == 0:
                        str_offs.append(foff)
                    else:
                        vals = [struct.unpack_from("<I", atr, 8 + r * atr_attr_sz + foff)[0] for r in range(atr_cnt)]
                        in_tail = [table_end <= v < len(atr) for v in vals]
                        if all(in_tail):
                            str_offs.append(foff)
                        elif any(in_tail):
                            raise MsbtAuxCompatError(
                                f"{side_label} 的 {rel_path} [ATR1] 偏移 +{foff} 处存在部分越界的字符串池指针",
                                section="ATR1",
                            )

        if len(atr) > table_end:
            # A tail pool exists; treat as unmapped whenever ATO1 is absent, empty, lacks valid
            # string pointers, leaves unmapped record gaps, or there are 0 rows to anchor pointers.
            if (
                not has_ato1
                or atr_attr_sz == 0
                or atr_cnt == 0
                or not str_offs
                or not ato_covers_all_gaps
            ):
                atr_has_unmapped_tail = True
                str_offs = []

        atr_str_offs = tuple(str_offs)
        for r in range(atr_cnt):
            rec = bytearray(atr[8 + r * atr_attr_sz : 8 + (r + 1) * atr_attr_sz])
            resolved_strs: list[bytes] = []
            for foff in atr_str_offs:
                ptr = struct.unpack_from("<I", rec, foff)[0]
                if not (table_end <= ptr < len(atr)):
                    raise MsbtAuxCompatError(
                        f"{side_label} 的 {rel_path} [ATR1] 第 {r} 条记录偏移 +{foff} 指针越界（ptr={ptr}）",
                        section="ATR1",
                    )
                if encoding == 1:
                    nul = _find_utf16_nul(atr, ptr)
                    if nul < 0:
                        raise MsbtAuxCompatError(
                            f"{side_label} 的 {rel_path} [ATR1] 第 {r} 条 UTF-16 字符串缺少终止符",
                            section="ATR1",
                        )
                    resolved_strs.append(bytes(atr[ptr : nul + 2]))
                else:
                    nul = atr.find(b"\x00", ptr)
                    if nul < 0:
                        raise MsbtAuxCompatError(
                            f"{side_label} 的 {rel_path} [ATR1] 第 {r} 条字符串缺少 NUL 终止符",
                            section="ATR1",
                        )
                    resolved_strs.append(bytes(atr[ptr : nul + 1]))
                rec[foff : foff + 4] = b"\x00\x00\x00\x00"
            atr_fixed_list[r] = bytes(rec)
            atr_str_list[r] = tuple(resolved_strs)

    has_tsy1 = "TSY1" in sec_map
    tsy_list: list[bytes | None] = [None] * txt_cnt
    if has_tsy1:
        tsy = sec_map["TSY1"]
        if len(tsy) != txt_cnt * 4:
            raise MsbtAuxCompatError(
                f"{side_label} 的 {rel_path} [TSY1] 长度 ({len(tsy)} B) 与 TXT2 条目数 ({txt_cnt}×4) 不一致",
                section="TSY1",
            )
        for r in range(txt_cnt):
            tsy_list[r] = bytes(tsy[r * 4 : (r + 1) * 4])

    has_aocm = "AOCM" in sec_map
    aocm_list: list[int | None] = [None] * txt_cnt
    if has_aocm:
        aocm = sec_map["AOCM"]
        if len(aocm) < 2:
            raise MsbtAuxCompatError(f"{side_label} 的 {rel_path} [AOCM] 区段过短", section="AOCM")
        mcnt = struct.unpack_from("<H", aocm, 0)[0]
        if mcnt != txt_cnt or len(aocm) != 2 + txt_cnt:
            raise MsbtAuxCompatError(
                f"{side_label} 的 {rel_path} [AOCM] 条目数 ({mcnt}, len={len(aocm)}) 与 TXT2 ({txt_cnt}) 不一致",
                section="AOCM",
            )
        for r in range(txt_cnt):
            aocm_list[r] = int(aocm[2 + r])

    unknown_secs = {tag: sec_map[tag] for tag in sec_order if tag not in _KNOWN_SECTIONS}
    aux_entries = [
        AuxEntry(
            atr_fixed=atr_fixed_list[r],
            atr_strings=atr_str_list[r],
            tsy=tsy_list[r],
            aocm=aocm_list[r],
        )
        for r in range(txt_cnt)
    ]
    aux_schema = AuxSchema(
        section_order=tuple(sec_order),
        has_ato1=has_ato1,
        ato1_bytes=ato1_bytes,
        has_atr1=has_atr1,
        atr_attr_sz=atr_attr_sz,
        atr_str_offs=atr_str_offs,
        atr_has_unmapped_tail=atr_has_unmapped_tail,
        has_tsy1=has_tsy1,
        has_aocm=has_aocm,
        unknown_section_tags=tuple(sorted(unknown_secs)),
    )

    try:
        doc = msbt.load_doc_bytes(raw_zst, compressed=True)
    except Exception as exc:
        raise MsbtBlockError(f"{side_label} 的 {rel_path} MSBT 解析失败：{exc}") from exc

    unlabeled = tuple(i for i in range(txt_cnt) if i not in idx_to_labels)
    return ParsedMsbt(
        raw_zst=raw_zst,
        raw_msbt=raw,
        doc=doc,
        encoding=encoding,
        version=version,
        aux_schema=aux_schema,
        aux_entries=aux_entries,
        atr1_raw=atr1_raw,
        unknown_sections=unknown_secs,
        label_to_idx=seen_labels,
        idx_to_labels=idx_to_labels,
        unlabeled_indices=unlabeled,
    )


# ---------------------------------------------------------------------------
# Compatibility & Semantic Comparison Helpers
# ---------------------------------------------------------------------------

def _schemas_compatible(a: AuxSchema, b: AuxSchema) -> bool:
    return (
        set(a.section_order) == set(b.section_order)
        and a.has_ato1 == b.has_ato1
        and a.ato1_bytes == b.ato1_bytes
        and a.has_atr1 == b.has_atr1
        and a.atr_attr_sz == b.atr_attr_sz
        and a.atr_str_offs == b.atr_str_offs
        and a.atr_has_unmapped_tail == b.atr_has_unmapped_tail
        and a.has_tsy1 == b.has_tsy1
        and a.has_aocm == b.has_aocm
    )


def _check_docs_compatible(
    rel_path: str,
    named_docs: list[tuple[str, ParsedMsbt]],
) -> list[MsbtBlockError]:
    if len(named_docs) <= 1:
        return []
    ref_lbl, ref = named_docs[0]
    errs: list[MsbtBlockError] = []
    for side_lbl, doc in named_docs[1:]:
        if doc.encoding != ref.encoding:
            errs.append(
                MsbtBlockError(
                    f"{rel_path} 字符编码不兼容：{ref_lbl} 为 {'UTF-16LE' if ref.utf16 else 'UTF-8'}，"
                    f"{side_lbl} 为 {'UTF-16LE' if doc.utf16 else 'UTF-8'}",
                    section="HEADER",
                )
            )
        if doc.version != ref.version:
            errs.append(
                MsbtBlockError(
                    f"{rel_path} MSBT 版本号不兼容：{ref_lbl}=v{ref.version}，{side_lbl}=v{doc.version}",
                    section="HEADER",
                )
            )
        ref_sec_set = set(ref.aux_schema.section_order)
        doc_sec_set = set(doc.aux_schema.section_order)
        if ref_sec_set != doc_sec_set:
            diff = sorted(ref_sec_set ^ doc_sec_set)
            errs.append(
                MsbtBlockError(
                    f"{rel_path} 区段结构不兼容（{ref_lbl} 与 {side_lbl} 差异区段：{', '.join(diff)}）",
                    section=diff[0] if diff else "SECTION",
                )
            )
            continue
        if doc.aux_schema.ato1_bytes != ref.aux_schema.ato1_bytes:
            errs.append(
                MsbtBlockError(
                    f"{rel_path} [ATO1] 属性布局定义在 {ref_lbl} 与 {side_lbl} 中不一致",
                    section="ATO1",
                )
            )
        if doc.aux_schema.has_atr1 and (
            doc.aux_schema.atr_attr_sz != ref.aux_schema.atr_attr_sz
            or doc.aux_schema.atr_str_offs != ref.aux_schema.atr_str_offs
            or doc.aux_schema.atr_has_unmapped_tail != ref.aux_schema.atr_has_unmapped_tail
        ):
            errs.append(
                MsbtBlockError(
                    f"{rel_path} [ATR1] 记录结构不兼容（记录宽度 {ref.aux_schema.atr_attr_sz} vs {doc.aux_schema.atr_attr_sz}）",
                    section="ATR1",
                )
            )
    return errs


def _orig_unlabeled_snapshot(
    doc: ParsedMsbt,
    orig_indices: tuple[int, ...],
) -> dict[int, tuple[bytes, AuxEntry] | None]:
    """Snapshot ONLY the original unlabeled indices (ignoring orphan slots created by label removal)."""
    out: dict[int, tuple[bytes, AuxEntry] | None] = {}
    for idx in orig_indices:
        if idx < len(doc.doc.txt_entries) and idx not in doc.idx_to_labels:
            out[idx] = (doc.doc.txt_entries[idx], doc.aux_entries[idx])
        else:
            out[idx] = None
    return out


def _extract_added_unlabeled(
    van_doc: ParsedMsbt,
    mod_doc: ParsedMsbt,
) -> dict[int, tuple[bytes, AuxEntry]]:
    """Detect unlabeled TXT2 entries newly added (or altered while unlabeled) by `mod_doc`.

    Orphan slots left intact at an index that was previously labeled in `van_doc` (when a label
    was removed or detached) are excluded so normal label deletion never creates false entries.
    """
    orig_u_set = set(van_doc.unlabeled_indices)
    out: dict[int, tuple[bytes, AuxEntry]] = {}
    for idx in mod_doc.unlabeled_indices:
        if idx in orig_u_set:
            continue
        if idx in van_doc.idx_to_labels:
            is_intact_orphan = (
                mod_doc.doc.txt_entries[idx] == van_doc.doc.txt_entries[idx]
                and mod_doc.aux_entries[idx] == van_doc.aux_entries[idx]
                and any(
                    mod_doc.label_to_idx.get(vl) != idx
                    for vl in van_doc.idx_to_labels[idx]
                )
            )
            if is_intact_orphan:
                continue
        out[idx] = (mod_doc.doc.txt_entries[idx], mod_doc.aux_entries[idx])
    return out


def _doc_preserves_unlabeled(
    doc: ParsedMsbt,
    expected_unlabeled: dict[int, tuple[bytes, AuxEntry]],
) -> bool:
    for idx, exp in expected_unlabeled.items():
        if idx >= len(doc.doc.txt_entries) or idx in doc.idx_to_labels:
            return False
        if (doc.doc.txt_entries[idx], doc.aux_entries[idx]) != exp:
            return False
    return True


def _docs_semantically_equal(base: ParsedMsbt, other: ParsedMsbt) -> bool:
    """Return True iff two compatible MSBT documents have identical labels, texts, aux, and unlabeled entries."""
    if base.encoding != other.encoding or base.version != other.version:
        return False
    if not _schemas_compatible(base.aux_schema, other.aux_schema):
        return False
    if base.unknown_sections != other.unknown_sections:
        return False
    if base.aux_schema.atr_has_unmapped_tail or other.aux_schema.atr_has_unmapped_tail:
        if base.atr1_raw != other.atr1_raw:
            return False
    if set(base.label_to_idx) != set(other.label_to_idx):
        return False
    for lbl in base.label_to_idx:
        if base.blob(lbl) != other.blob(lbl):
            return False
        if base.aux(lbl) != other.aux(lbl):
            return False
    if not _doc_preserves_unlabeled(other, base.unlabeled_snapshot()):
        return False
    if _extract_added_unlabeled(base, other):
        return False
    return True


def _doc_matches_expected(
    doc: ParsedMsbt,
    expected_labels: dict[str, bytes],
    expected_aux: dict[str, AuxEntry],
    expected_unlabeled: dict[int, tuple[bytes, AuxEntry]],
    expected_added_unlabeled: dict[int, tuple[bytes, AuxEntry]],
    expected_unknown: dict[str, bytes],
    expected_unmapped_atr1: bytes | None,
    *,
    van_doc: ParsedMsbt | None = None,
) -> bool:
    if doc.unknown_sections != expected_unknown:
        return False
    if expected_unmapped_atr1 is not None and doc.atr1_raw != expected_unmapped_atr1:
        return False
    if set(doc.label_to_idx) != set(expected_labels):
        return False
    for lbl, exp_blob in expected_labels.items():
        if doc.blob(lbl) != exp_blob:
            return False
        if doc.aux(lbl) != expected_aux[lbl]:
            return False
    if not _doc_preserves_unlabeled(doc, expected_unlabeled):
        return False
    if not _doc_preserves_unlabeled(doc, expected_added_unlabeled):
        return False
    if van_doc is not None:
        if _extract_added_unlabeled(van_doc, doc) != expected_added_unlabeled:
            return False
    return True


# ---------------------------------------------------------------------------
# Analysis Data Structures & Core Three-Way Planner
# ---------------------------------------------------------------------------

@dataclass
class MsbtEntryRecord:
    """Single analyzed label (or file-level aux/blocker record) ready for UI display or export."""

    kind: str  # "auto" | "conflict" | "blocker"
    label: str
    status: str
    base_display: str
    a_display: str
    b_display: str
    auto_result_display: str | None
    reason: str = ""
    section: str = ""
    field: str = "text"
    field_display: str = "文本 (text)"
    conflict_id: str | None = None
    # Raw binary payloads (never derived from display text)
    base_blob: bytes | None = None
    a_blob: bytes | None = None
    b_blob: bytes | None = None
    base_aux: AuxEntry | None = None
    a_aux: AuxEntry | None = None
    b_aux: AuxEntry | None = None
    degradable_aux: bool = False


@dataclass
class MsbtAnalysisResult:
    """Complete headless three-way analysis result for one MSBT file."""

    rel_path: str
    lang: str
    in_vanilla: bool
    in_a: bool
    in_b: bool
    unchanged: bool
    strategy: str  # "skip_unchanged" | "copy_a" | "copy_b" | "copy_same" | "merge_msbt" | "blocked"
    records: list[MsbtEntryRecord] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    encoding: int = 0


@dataclass
class MsbtBuildResult:
    """Built merged MSBT payload together with complete expected state for readback verification."""

    rel_path: str
    omitted: bool
    zst_bytes: bytes | None
    used_source_fast_path: str | None  # None | "A" | "B"
    expected_labels: dict[str, bytes]
    expected_aux: dict[str, AuxEntry]
    expected_unlabeled: dict[int, tuple[bytes, AuxEntry]]
    expected_added_unlabeled: dict[int, tuple[bytes, AuxEntry]]
    expected_unknown: dict[str, bytes]
    expected_unmapped_atr1: bytes | None
    expected_encoding: int
    expected_version: int
    expected_aux_schema: AuxSchema
    utf16: bool
    raw_passthrough: bool = False
    expected_raw_sha256: str = ""
    passthrough_warnings: tuple[str, ...] = ()


@dataclass
class _MsbtPlanCore:
    van_doc: ParsedMsbt | None
    a_doc: ParsedMsbt | None
    b_doc: ParsedMsbt | None
    records: list[MsbtEntryRecord]
    resolved_auto_map: dict[str, tuple[bytes | None, AuxEntry | None, str]]
    conflict_raw_map: dict[
        str,
        tuple[bytes | None, AuxEntry | None, bytes | None, AuxEntry | None, bytes | None, AuxEntry | None],
    ]
    all_labels: set[str]
    expected_unlabeled: dict[int, tuple[bytes, AuxEntry]]
    expected_added_unlabeled: dict[int, tuple[bytes, AuxEntry]]
    expected_unknown: dict[str, bytes]
    expected_unmapped_atr1: bytes | None


def _plan_msbt_core(
    rel_path: str,
    van_bytes: bytes | None,
    a_bytes: bytes | None,
    b_bytes: bytes | None,
) -> _MsbtPlanCore:
    """Shared deterministic analysis core used by BOTH `analyze_msbt_merge` and `build_merged_msbt`."""
    records: list[MsbtEntryRecord] = []
    van_doc: ParsedMsbt | None = None
    a_doc: ParsedMsbt | None = None
    b_doc: ParsedMsbt | None = None

    for side_lbl, raw in (("原版", van_bytes), ("Mod A", a_bytes), ("Mod B", b_bytes)):
        if raw is None:
            continue
        try:
            parsed = parse_msbt_strict(raw, rel_path=rel_path, side_label=side_lbl)
        except MsbtBlockError as exc:
            records.append(
                MsbtEntryRecord(
                    kind="blocker",
                    label=exc.label,
                    status="blocker",
                    base_display="原版存在" if van_bytes is not None else MSBT_ABSENT_DISPLAY,
                    a_display="已提供" if a_bytes is not None else ("沿用原版" if van_bytes is not None else MSBT_ABSENT_DISPLAY),
                    b_display="已提供" if b_bytes is not None else ("沿用原版" if van_bytes is not None else MSBT_ABSENT_DISPLAY),
                    auto_result_display=None,
                    reason=exc.reason,
                    section=exc.section,
                    field="text",
                    field_display=f"区段 ({exc.section})" if exc.section else "MSBT 结构",
                    degradable_aux=isinstance(exc, MsbtAuxCompatError),
                )
            )
            continue
        if side_lbl == "原版":
            van_doc = parsed
        elif side_lbl == "Mod A":
            a_doc = parsed
        else:
            b_doc = parsed

    if records:
        return _MsbtPlanCore(van_doc, a_doc, b_doc, records, {}, {}, set(), {}, {}, {}, None)

    named_docs: list[tuple[str, ParsedMsbt]] = []
    if van_doc is not None:
        named_docs.append(("原版", van_doc))
    if a_doc is not None:
        named_docs.append(("Mod A", a_doc))
    if b_doc is not None:
        named_docs.append(("Mod B", b_doc))

    compat_errs = _check_docs_compatible(rel_path, named_docs)
    if compat_errs:
        for exc in compat_errs:
            records.append(
                MsbtEntryRecord(
                    kind="blocker",
                    label=exc.label,
                    status="blocker",
                    base_display="原版存在" if van_doc is not None else MSBT_ABSENT_DISPLAY,
                    a_display="已提供" if a_doc is not None else "沿用原版",
                    b_display="已提供" if b_doc is not None else "沿用原版",
                    auto_result_display=None,
                    reason=exc.reason,
                    section=exc.section,
                    field="text",
                    field_display=f"区段 ({exc.section})" if exc.section else "MSBT 结构",
                )
            )
        return _MsbtPlanCore(van_doc, a_doc, b_doc, records, {}, {}, set(), {}, {}, {}, None)

    if van_doc is not None:
        template = van_doc
    elif a_doc is not None and b_doc is not None:
        template = b_doc if len(b_doc.label_to_idx) > len(a_doc.label_to_idx) else a_doc
    else:
        template = a_doc if a_doc is not None else b_doc
    assert template is not None
    utf16 = template.utf16

    # 1. Check unknown sections across sides (emit auto record for single/same-side updates, block on conflict)
    expected_unknown: dict[str, bytes] = dict(template.unknown_sections)
    for tag in sorted(expected_unknown):
        v_sec = van_doc.unknown_sections[tag] if van_doc is not None else None
        a_sec = a_doc.unknown_sections[tag] if a_doc is not None else v_sec
        b_sec = b_doc.unknown_sections[tag] if b_doc is not None else v_sec
        if van_doc is not None:
            assert v_sec is not None
            if a_sec != v_sec and b_sec != v_sec and a_sec != b_sec:
                records.append(
                    MsbtEntryRecord(
                        kind="blocker",
                        label="",
                        status="blocker",
                        base_display=f"[{tag}] {len(v_sec)} B",
                        a_display=f"[{tag}] {len(a_sec)} B" if a_sec is not None else "—",
                        b_display=f"[{tag}] {len(b_sec)} B" if b_sec is not None else "—",
                        auto_result_display=None,
                        reason=f"{rel_path} 未知辅助区段 [{tag}] 在 A 与 B 中均有不同修改，无法无损合并",
                        section=tag,
                        field="aux",
                        field_display=f"未知区段 ({tag})",
                    )
                )
            elif a_sec != v_sec or b_sec != v_sec:
                if a_sec == b_sec and a_sec is not None:
                    expected_unknown[tag] = a_sec
                    st, res_lbl = "auto_same", f"两侧一致，保留 [{tag}] ({len(a_sec)} B)"
                elif a_sec != v_sec and a_sec is not None:
                    expected_unknown[tag] = a_sec
                    st, res_lbl = "auto_a", f"采用 A 的 [{tag}] ({len(a_sec)} B)"
                else:
                    assert b_sec is not None
                    expected_unknown[tag] = b_sec
                    st, res_lbl = "auto_b", f"采用 B 的 [{tag}] ({len(b_sec)} B)"
                records.append(
                    MsbtEntryRecord(
                        kind="auto",
                        label="",
                        status=st,
                        base_display=f"[{tag}] {len(v_sec)} B",
                        a_display=f"[{tag}] {len(a_sec)} B（已修改）" if a_sec != v_sec and a_sec is not None else "未变",
                        b_display=f"[{tag}] {len(b_sec)} B（已修改）" if b_sec != v_sec and b_sec is not None else "未变",
                        auto_result_display=res_lbl,
                        reason=f"未知辅助区段 [{tag}] 发生单侧或同值修改",
                        section=tag,
                        field="aux",
                        field_display=f"未知区段 ({tag})",
                        base_blob=v_sec,
                        a_blob=a_sec,
                        b_blob=b_sec,
                    )
                )
        else:
            if a_sec is not None and b_sec is not None and a_sec != b_sec:
                records.append(
                    MsbtEntryRecord(
                        kind="blocker",
                        label="",
                        status="blocker",
                        base_display=MSBT_ABSENT_DISPLAY,
                        a_display=f"[{tag}] {len(a_sec)} B",
                        b_display=f"[{tag}] {len(b_sec)} B",
                        auto_result_display=None,
                        reason=f"{rel_path} 无原版基线的新增文件中未知区段 [{tag}] 在 A 与 B 中内容不同，无法安全合并",
                        section=tag,
                        field="aux",
                        field_display=f"未知区段 ({tag})",
                    )
                )

    # 2. Check unmapped ATR1 tail pool (when ATR1 has a tail pool without ATO1)
    expected_unmapped_atr1: bytes | None = None
    if template.aux_schema.atr_has_unmapped_tail:
        v_atr = van_doc.atr1_raw if van_doc is not None else None
        a_atr = a_doc.atr1_raw if a_doc is not None else v_atr
        b_atr = b_doc.atr1_raw if b_doc is not None else v_atr
        if van_doc is not None:
            assert v_atr is not None
            if a_atr != v_atr and b_atr != v_atr and a_atr != b_atr:
                records.append(
                    MsbtEntryRecord(
                        kind="blocker",
                        label="",
                        status="blocker",
                        base_display=f"[ATR1] {len(v_atr)} B",
                        a_display=f"[ATR1] {len(a_atr)} B" if a_atr is not None else "—",
                        b_display=f"[ATR1] {len(b_atr)} B" if b_atr is not None else "—",
                        auto_result_display=None,
                        reason=f"{rel_path} [ATR1] {_UNMAPPED_ATO1_MSG}，且 A 与 B 对 ATR1 字符串尾池/记录区做了不同修改，无法无损合并",
                        section="ATR1",
                        field="aux",
                        field_display="辅助数据 (ATR1)",
                    )
                )
            elif a_atr != v_atr or b_atr != v_atr:
                if a_atr == b_atr and a_atr is not None:
                    expected_unmapped_atr1 = a_atr
                    st, res_lbl = "auto_same", f"两侧一致，保留 ATR1 ({len(a_atr)} B)"
                elif a_atr != v_atr and a_atr is not None:
                    expected_unmapped_atr1 = a_atr
                    st, res_lbl = "auto_a", f"采用 A 的 ATR1 ({len(a_atr)} B)"
                else:
                    assert b_atr is not None
                    expected_unmapped_atr1 = b_atr
                    st, res_lbl = "auto_b", f"采用 B 的 ATR1 ({len(b_atr)} B)"
                records.append(
                    MsbtEntryRecord(
                        kind="auto",
                        label="",
                        status=st,
                        base_display=f"[ATR1] {len(v_atr)} B",
                        a_display=f"[ATR1] {len(a_atr)} B（已修改）" if a_atr != v_atr and a_atr is not None else "未变",
                        b_display=f"[ATR1] {len(b_atr)} B（已修改）" if b_atr != v_atr and b_atr is not None else "未变",
                        auto_result_display=res_lbl,
                        reason=f"ATR1 字符串尾池发生单侧或同值修改（{_UNMAPPED_ATO1_MSG}）",
                        section="ATR1",
                        field="aux",
                        field_display="辅助数据 (ATR1)",
                        base_blob=v_atr,
                        a_blob=a_atr,
                        b_blob=b_atr,
                    )
                )
            else:
                expected_unmapped_atr1 = v_atr
        else:
            if a_doc is not None and b_doc is not None and a_atr != b_atr:
                records.append(
                    MsbtEntryRecord(
                        kind="blocker",
                        label="",
                        status="blocker",
                        base_display=MSBT_ABSENT_DISPLAY,
                        a_display=f"[ATR1] {len(a_atr)} B" if a_atr is not None else "—",
                        b_display=f"[ATR1] {len(b_atr)} B" if b_atr is not None else "—",
                        auto_result_display=None,
                        reason=f"{rel_path} [ATR1] 无原版基线的新增文件{_UNMAPPED_ATO1_MSG}，且两侧 ATR1 内容不同，无法安全合并",
                        section="ATR1",
                        field="aux",
                        field_display="辅助数据 (ATR1)",
                    )
                )
            else:
                expected_unmapped_atr1 = a_atr if a_doc is not None else b_atr

    # 3. Check original unlabeled TXT2 entries AND newly added unlabeled entries
    expected_unlabeled: dict[int, tuple[bytes, AuxEntry]] = {}
    expected_added_unlabeled: dict[int, tuple[bytes, AuxEntry]] = {}
    if van_doc is not None:
        orig_u_indices = van_doc.unlabeled_indices
        if orig_u_indices:
            v_unlab = _orig_unlabeled_snapshot(van_doc, orig_u_indices)
            a_unlab = _orig_unlabeled_snapshot(a_doc, orig_u_indices) if a_doc is not None else v_unlab
            b_unlab = _orig_unlabeled_snapshot(b_doc, orig_u_indices) if b_doc is not None else v_unlab
            for idx in orig_u_indices:
                vv, av, bv = v_unlab[idx], a_unlab[idx], b_unlab[idx]
                assert vv is not None
                if av == vv and bv == vv:
                    expected_unlabeled[idx] = vv
                elif av == bv and av is not None:
                    expected_unlabeled[idx] = av
                    records.append(
                        MsbtEntryRecord(
                            kind="auto",
                            label="",
                            status="auto_same",
                            base_display=f"无标签条目 #{idx} ({format_msbt_blob_display(vv[0], utf16=utf16)})",
                            a_display=format_msbt_blob_display(av[0], utf16=utf16),
                            b_display=format_msbt_blob_display(bv[0], utf16=utf16),
                            auto_result_display=format_msbt_blob_display(av[0], utf16=utf16),
                            reason=f"两侧对原有无标签条目 TXT2 #{idx} 做了相同修改",
                            section="TXT2",
                            field="aux",
                            field_display=f"无标签条目 (#{idx})",
                            base_blob=vv[0],
                            a_blob=av[0],
                            b_blob=bv[0],
                        )
                    )
                elif av == vv and bv is not None:
                    expected_unlabeled[idx] = bv
                    records.append(
                        MsbtEntryRecord(
                            kind="auto",
                            label="",
                            status="auto_b",
                            base_display=f"无标签条目 #{idx} ({format_msbt_blob_display(vv[0], utf16=utf16)})",
                            a_display="未变",
                            b_display=format_msbt_blob_display(bv[0], utf16=utf16),
                            auto_result_display=format_msbt_blob_display(bv[0], utf16=utf16),
                            reason=f"仅 B 修改了原有无标签条目 TXT2 #{idx}",
                            section="TXT2",
                            field="aux",
                            field_display=f"无标签条目 (#{idx})",
                            base_blob=vv[0],
                            a_blob=av[0],
                            b_blob=bv[0],
                        )
                    )
                elif bv == vv and av is not None:
                    expected_unlabeled[idx] = av
                    records.append(
                        MsbtEntryRecord(
                            kind="auto",
                            label="",
                            status="auto_a",
                            base_display=f"无标签条目 #{idx} ({format_msbt_blob_display(vv[0], utf16=utf16)})",
                            a_display=format_msbt_blob_display(av[0], utf16=utf16),
                            b_display="未变",
                            auto_result_display=format_msbt_blob_display(av[0], utf16=utf16),
                            reason=f"仅 A 修改了原有无标签条目 TXT2 #{idx}",
                            section="TXT2",
                            field="aux",
                            field_display=f"无标签条目 (#{idx})",
                            base_blob=vv[0],
                            a_blob=av[0],
                            b_blob=bv[0],
                        )
                    )
                else:
                    records.append(
                        MsbtEntryRecord(
                            kind="blocker",
                            label="",
                            status="blocker",
                            base_display=f"无标签条目 #{idx}",
                            a_display="已修改/移除" if av != vv else "未变",
                            b_display="已修改/移除" if bv != vv else "未变",
                            auto_result_display=None,
                            reason=f"{rel_path} [TXT2] 原有无标签条目 #{idx} 无法按标签安全合并或已被移除",
                            section="TXT2",
                            field="aux",
                            field_display="无标签条目 (TXT2)",
                        )
                    )
                    break

        a_added_u = _extract_added_unlabeled(van_doc, a_doc) if a_doc is not None else {}
        b_added_u = _extract_added_unlabeled(van_doc, b_doc) if b_doc is not None else {}
        if a_added_u or b_added_u:
            if a_added_u == b_added_u:
                expected_added_unlabeled = a_added_u
                idxs = sorted(a_added_u)
                records.append(
                    MsbtEntryRecord(
                        kind="auto",
                        label="",
                        status="auto_same",
                        base_display=MSBT_ABSENT_DISPLAY,
                        a_display=f"新增 {len(idxs)} 条无标签条目 ({idxs[:4]})",
                        b_display=f"新增 {len(idxs)} 条无标签条目 ({idxs[:4]})",
                        auto_result_display=f"两侧一致，保留 {len(idxs)} 条无标签条目",
                        reason=f"A 与 B 新增了相同的无标签条目（TXT2 索引 {idxs[:4]}）",
                        section="TXT2",
                        field="aux",
                        field_display="新增无标签条目 (TXT2)",
                    )
                )
            elif not b_added_u:
                expected_added_unlabeled = a_added_u
                idxs = sorted(a_added_u)
                records.append(
                    MsbtEntryRecord(
                        kind="auto",
                        label="",
                        status="auto_a",
                        base_display=MSBT_ABSENT_DISPLAY,
                        a_display=f"新增 {len(idxs)} 条无标签条目 ({idxs[:4]})",
                        b_display=MSBT_ABSENT_DISPLAY,
                        auto_result_display=f"保留 A 新增的 {len(idxs)} 条无标签条目",
                        reason=f"仅 A 新增了无标签条目（TXT2 索引 {idxs[:4]}）",
                        section="TXT2",
                        field="aux",
                        field_display="新增无标签条目 (TXT2)",
                    )
                )
            elif not a_added_u:
                expected_added_unlabeled = b_added_u
                idxs = sorted(b_added_u)
                records.append(
                    MsbtEntryRecord(
                        kind="auto",
                        label="",
                        status="auto_b",
                        base_display=MSBT_ABSENT_DISPLAY,
                        a_display=MSBT_ABSENT_DISPLAY,
                        b_display=f"新增 {len(idxs)} 条无标签条目 ({idxs[:4]})",
                        auto_result_display=f"保留 B 新增的 {len(idxs)} 条无标签条目",
                        reason=f"仅 B 新增了无标签条目（TXT2 索引 {idxs[:4]}）",
                        section="TXT2",
                        field="aux",
                        field_display="新增无标签条目 (TXT2)",
                    )
                )
            else:
                records.append(
                    MsbtEntryRecord(
                        kind="blocker",
                        label="",
                        status="blocker",
                        base_display=MSBT_ABSENT_DISPLAY,
                        a_display=f"新增 {len(a_added_u)} 条无标签条目 ({sorted(a_added_u)[:4]})",
                        b_display=f"新增 {len(b_added_u)} 条无标签条目 ({sorted(b_added_u)[:4]})",
                        auto_result_display=None,
                        reason=f"{rel_path} [TXT2] A 与 B 均新增了不同的无标签条目，无法按标签安全合并",
                        section="TXT2",
                        field="aux",
                        field_display="新增无标签条目 (TXT2)",
                    )
                )
    else:
        a_u = a_doc.unlabeled_snapshot() if a_doc is not None else {}
        b_u = b_doc.unlabeled_snapshot() if b_doc is not None else {}
        if a_doc is not None and b_doc is not None and a_u != b_u:
            records.append(
                MsbtEntryRecord(
                    kind="blocker",
                    label="",
                    status="blocker",
                    base_display=MSBT_ABSENT_DISPLAY,
                    a_display=f"{len(a_u)} 条无标签条目",
                    b_display=f"{len(b_u)} 条无标签条目",
                    auto_result_display=None,
                    reason=f"{rel_path} [TXT2] 无原版基线的新增文件在 A 与 B 中的无标签条目不一致，无法安全合并",
                    section="TXT2",
                    field="aux",
                    field_display="无标签条目 (TXT2)",
                )
            )
        else:
            expected_unlabeled = a_u if a_doc is not None else b_u

    if any(r.kind == "blocker" for r in records):
        return _MsbtPlanCore(
            van_doc, a_doc, b_doc, records, {}, {}, set(),
            expected_unlabeled, expected_added_unlabeled, expected_unknown, expected_unmapped_atr1,
        )

    # 4. Per-label three-way comparison
    all_labels_set: set[str] = set()
    if van_doc is not None:
        all_labels_set.update(van_doc.label_to_idx)
    if a_doc is not None:
        all_labels_set.update(a_doc.label_to_idx)
    if b_doc is not None:
        all_labels_set.update(b_doc.label_to_idx)

    resolved_auto_map: dict[str, tuple[bytes | None, AuxEntry | None, str]] = {}
    conflict_raw_map: dict[
        str,
        tuple[bytes | None, AuxEntry | None, bytes | None, AuxEntry | None, bytes | None, AuxEntry | None],
    ] = {}

    for lbl in sorted(all_labels_set):
        b_blob = van_doc.blob(lbl) if van_doc is not None else None
        b_aux = van_doc.aux(lbl) if van_doc is not None else None

        if a_doc is not None:
            a_blob = a_doc.blob(lbl)
            a_aux = a_doc.aux(lbl)
        else:
            a_blob, a_aux = b_blob, b_aux

        if b_doc is not None:
            o_blob = b_doc.blob(lbl)
            o_aux = b_doc.aux(lbl)
        else:
            o_blob, o_aux = b_blob, b_aux

        # Case 1: Both A and B texts equal base
        if a_blob == b_blob and o_blob == b_blob:
            if a_aux == b_aux and o_aux == b_aux:
                resolved_auto_map[lbl] = (b_blob, b_aux, CHOICE_BASE)
                continue
            if a_aux == o_aux:
                resolved_auto_map[lbl] = (b_blob, a_aux, "SAME")
                diffs = b_aux.diff_sections(a_aux) if (b_aux and a_aux) else ["AUX"]
                b_disp = format_msbt_blob_display(b_blob, utf16=utf16, existed_in_base=False)
                records.append(
                    MsbtEntryRecord(
                        kind="auto",
                        label=lbl,
                        status="auto_same",
                        base_display=b_disp,
                        a_display=f"{b_disp} [更新 {', '.join(diffs)}]",
                        b_display=f"{b_disp} [更新 {', '.join(diffs)}]",
                        auto_result_display=f"{b_disp} [保留 {', '.join(diffs)}]",
                        reason=f"文本未变，两侧对辅助区段 {', '.join(diffs)} 做了相同修改",
                        section=diffs[0] if diffs else "",
                        field="aux",
                        field_display=f"辅助数据 ({','.join(diffs)})",
                        base_blob=b_blob,
                        a_blob=a_blob,
                        b_blob=o_blob,
                        base_aux=b_aux,
                        a_aux=a_aux,
                        b_aux=o_aux,
                    )
                )
            elif a_aux == b_aux:
                resolved_auto_map[lbl] = (b_blob, o_aux, CHOICE_B)
                diffs = b_aux.diff_sections(o_aux) if (b_aux and o_aux) else ["AUX"]
                b_disp = format_msbt_blob_display(b_blob, utf16=utf16, existed_in_base=False)
                records.append(
                    MsbtEntryRecord(
                        kind="auto",
                        label=lbl,
                        status="auto_b",
                        base_display=b_disp,
                        a_display=b_disp,
                        b_display=f"{b_disp} [更新 {', '.join(diffs)}]",
                        auto_result_display=f"{b_disp} [采用 B 的 {', '.join(diffs)}]",
                        reason=f"文本未变，仅 B 修改了辅助区段 {', '.join(diffs)}",
                        section=diffs[0] if diffs else "",
                        field="aux",
                        field_display=f"辅助数据 ({','.join(diffs)})",
                        base_blob=b_blob,
                        a_blob=a_blob,
                        b_blob=o_blob,
                        base_aux=b_aux,
                        a_aux=a_aux,
                        b_aux=o_aux,
                    )
                )
            elif o_aux == b_aux:
                resolved_auto_map[lbl] = (b_blob, a_aux, CHOICE_A)
                diffs = b_aux.diff_sections(a_aux) if (b_aux and a_aux) else ["AUX"]
                b_disp = format_msbt_blob_display(b_blob, utf16=utf16, existed_in_base=False)
                records.append(
                    MsbtEntryRecord(
                        kind="auto",
                        label=lbl,
                        status="auto_a",
                        base_display=b_disp,
                        a_display=f"{b_disp} [更新 {', '.join(diffs)}]",
                        b_display=b_disp,
                        auto_result_display=f"{b_disp} [采用 A 的 {', '.join(diffs)}]",
                        reason=f"文本未变，仅 A 修改了辅助区段 {', '.join(diffs)}",
                        section=diffs[0] if diffs else "",
                        field="aux",
                        field_display=f"辅助数据 ({','.join(diffs)})",
                        base_blob=b_blob,
                        a_blob=a_blob,
                        b_blob=o_blob,
                        base_aux=b_aux,
                        a_aux=a_aux,
                        b_aux=o_aux,
                    )
                )
            else:
                diffs = a_aux.diff_sections(o_aux) if (a_aux and o_aux) else ["AUX"]
                b_disp = format_msbt_blob_display(b_blob, utf16=utf16, existed_in_base=False)
                records.append(
                    MsbtEntryRecord(
                        kind="blocker",
                        label=lbl,
                        status="blocker",
                        base_display=b_disp,
                        a_display=f"{b_disp} [A 修改了 {', '.join(diffs)}]",
                        b_display=f"{b_disp} [B 修改了 {', '.join(diffs)}]",
                        auto_result_display=None,
                        reason=(
                            f"{rel_path} 标签 {lbl} 文本相同，但辅助区段 {', '.join(diffs)} 在 A 与 B 中存在不同修改，"
                            "无法无损合并"
                        ),
                        section=diffs[0] if diffs else "AUX",
                        field="aux",
                        field_display=f"辅助数据 ({','.join(diffs)})",
                    )
                )
            continue

        b_disp, a_disp, o_disp = _format_triple_displays(b_blob, a_blob, o_blob, utf16=utf16)

        # Case 2: A == B (!= base) -> adopt once
        if a_blob == o_blob:
            if a_blob is not None and a_aux != o_aux:
                diffs = a_aux.diff_sections(o_aux) if (a_aux and o_aux) else ["AUX"]
                records.append(
                    MsbtEntryRecord(
                        kind="blocker",
                        label=lbl,
                        status="blocker",
                        base_display=b_disp,
                        a_display=f"{a_disp} [A: {', '.join(diffs)}]",
                        b_display=f"{o_disp} [B: {', '.join(diffs)}]",
                        auto_result_display=None,
                        reason=(
                            f"{rel_path} 标签 {lbl} 文本在 A 与 B 中一致，但辅助区段 {', '.join(diffs)} 属性不同，"
                            "无法无损合并"
                        ),
                        section=diffs[0] if diffs else "AUX",
                        field="aux",
                        field_display=f"辅助数据 ({','.join(diffs)})",
                    )
                )
                continue
            if b_blob is None and a_blob is not None:
                st = "msbt_add_same"
                res_disp = a_disp
                reason = "A 与 B 新增了相同标签且原始文本与辅助属性一致，自动去重保留一份"
            elif b_blob is not None and a_blob is None:
                st = "msbt_del_same"
                res_disp = MSBT_DELETED_DISPLAY
                reason = "A 与 B 均删除了该标签，自动保留删除结果"
            else:
                st = "auto_same"
                res_disp = a_disp
                reason = "A 与 B 对该标签做了完全相同的修改，自动保留一份"
            resolved_auto_map[lbl] = (a_blob, a_aux, "SAME")
            records.append(
                MsbtEntryRecord(
                    kind="auto",
                    label=lbl,
                    status=st,
                    base_display=b_disp,
                    a_display=a_disp,
                    b_display=o_disp,
                    auto_result_display=res_disp,
                    reason=reason,
                    base_blob=b_blob,
                    a_blob=a_blob,
                    b_blob=o_blob,
                    base_aux=b_aux,
                    a_aux=a_aux,
                    b_aux=o_aux,
                )
            )
            continue

        # Case 3: A == base, B changed -> adopt B
        if a_blob == b_blob:
            if b_blob is not None and a_aux != b_aux:
                diffs = b_aux.diff_sections(a_aux) if (b_aux and a_aux) else ["AUX"]
                records.append(
                    MsbtEntryRecord(
                        kind="blocker",
                        label=lbl,
                        status="blocker",
                        base_display=b_disp,
                        a_display=f"{a_disp} [A 修改了 {', '.join(diffs)}]",
                        b_display=o_disp,
                        auto_result_display=None,
                        reason=(
                            f"{rel_path} 标签 {lbl} 在 A 中修改了辅助区段 {', '.join(diffs)}，同时在 B 中修改/删除了文本，"
                            "无法无损合并"
                        ),
                        section=diffs[0] if diffs else "AUX",
                        field="aux",
                        field_display=f"辅助数据 ({','.join(diffs)})",
                    )
                )
                continue
            if b_blob is None:
                st = "msbt_add_b"
                res_disp = o_disp
                reason = "仅 B 新增该标签，自动采用 B（保留其原始文本及辅助属性）"
            elif o_blob is None:
                st = "msbt_del_b"
                res_disp = MSBT_DELETED_DISPLAY
                reason = "仅 B 删除该标签，自动采用删除结果"
            else:
                st = "auto_b"
                res_disp = o_disp
                reason = "A 未修改，自动采用 B"
            resolved_auto_map[lbl] = (o_blob, o_aux, CHOICE_B)
            records.append(
                MsbtEntryRecord(
                    kind="auto",
                    label=lbl,
                    status=st,
                    base_display=b_disp,
                    a_display=a_disp,
                    b_display=o_disp,
                    auto_result_display=res_disp,
                    reason=reason,
                    base_blob=b_blob,
                    a_blob=a_blob,
                    b_blob=o_blob,
                    base_aux=b_aux,
                    a_aux=a_aux,
                    b_aux=o_aux,
                )
            )
            continue

        # Case 4: B == base, A changed -> adopt A
        if o_blob == b_blob:
            if b_blob is not None and o_aux != b_aux:
                diffs = b_aux.diff_sections(o_aux) if (b_aux and o_aux) else ["AUX"]
                records.append(
                    MsbtEntryRecord(
                        kind="blocker",
                        label=lbl,
                        status="blocker",
                        base_display=b_disp,
                        a_display=a_disp,
                        b_display=f"{o_disp} [B 修改了 {', '.join(diffs)}]",
                        auto_result_display=None,
                        reason=(
                            f"{rel_path} 标签 {lbl} 在 B 中修改了辅助区段 {', '.join(diffs)}，同时在 A 中修改/删除了文本，"
                            "无法无损合并"
                        ),
                        section=diffs[0] if diffs else "AUX",
                        field="aux",
                        field_display=f"辅助数据 ({','.join(diffs)})",
                    )
                )
                continue
            if b_blob is None:
                st = "msbt_add_a"
                res_disp = a_disp
                reason = "仅 A 新增该标签，自动采用 A（保留其原始文本及辅助属性）"
            elif a_blob is None:
                st = "msbt_del_a"
                res_disp = MSBT_DELETED_DISPLAY
                reason = "仅 A 删除该标签，自动采用删除结果"
            else:
                st = "auto_a"
                res_disp = a_disp
                reason = "B 未修改，自动采用 A"
            resolved_auto_map[lbl] = (a_blob, a_aux, CHOICE_A)
            records.append(
                MsbtEntryRecord(
                    kind="auto",
                    label=lbl,
                    status=st,
                    base_display=b_disp,
                    a_display=a_disp,
                    b_display=o_disp,
                    auto_result_display=res_disp,
                    reason=reason,
                    base_blob=b_blob,
                    a_blob=a_blob,
                    b_blob=o_blob,
                    base_aux=b_aux,
                    a_aux=a_aux,
                    b_aux=o_aux,
                )
            )
            continue

        # Case 5: Resolvable conflict (diff modify / diff add / delete vs modify)
        cid = make_msbt_conflict_id(rel_path, lbl)
        if b_blob is None:
            reason = "A 与 B 新增了同名标签但内容不同；选择「恢复原版」将不保留该新增标签"
        elif a_blob is None:
            reason = "A 删除了该标签而 B 修改了该标签；选择「采用 A」将删除该标签，选择「采用 B」或「恢复原版」将保留对应文本"
        elif o_blob is None:
            reason = "A 修改了该标签而 B 删除了该标签；选择「采用 B」将删除该标签，选择「采用 A」或「恢复原版」将保留对应文本"
        else:
            reason = "A 与 B 将同一标签修改为不同文本（或不同控制码），请选择采用 A、采用 B 或恢复原版"

        conflict_raw_map[lbl] = (b_blob, b_aux, a_blob, a_aux, o_blob, o_aux)
        records.append(
            MsbtEntryRecord(
                kind="conflict",
                label=lbl,
                status="conflict",
                base_display=b_disp,
                a_display=a_disp,
                b_display=o_disp,
                auto_result_display=None,
                reason=reason,
                conflict_id=cid,
                base_blob=b_blob,
                a_blob=a_blob,
                b_blob=o_blob,
                base_aux=b_aux,
                a_aux=a_aux,
                b_aux=o_aux,
            )
        )

    core = _MsbtPlanCore(
        van_doc,
        a_doc,
        b_doc,
        records,
        resolved_auto_map,
        conflict_raw_map,
        all_labels_set,
        expected_unlabeled,
        expected_added_unlabeled,
        expected_unknown,
        expected_unmapped_atr1,
    )

    if not any(r.kind == "blocker" for r in records):
        _check_rebuild_constraints(rel_path, template, core)

    return core


def _source_could_whole_match(
    src_doc: ParsedMsbt | None,
    core: _MsbtPlanCore,
) -> bool:
    """Return True if `src_doc` agrees with all non-conflict auto items and auxiliary/unlabeled expectations."""
    if src_doc is None:
        return False
    if src_doc.unknown_sections != core.expected_unknown:
        return False
    if core.expected_unmapped_atr1 is not None and src_doc.atr1_raw != core.expected_unmapped_atr1:
        return False
    if not _doc_preserves_unlabeled(src_doc, core.expected_unlabeled):
        return False
    if not _doc_preserves_unlabeled(src_doc, core.expected_added_unlabeled):
        return False
    if core.van_doc is not None and _extract_added_unlabeled(core.van_doc, src_doc) != core.expected_added_unlabeled:
        return False
    for lbl, (blob, aux, _src) in core.resolved_auto_map.items():
        if src_doc.blob(lbl) != blob:
            return False
        if blob is not None and src_doc.aux(lbl) != aux:
            return False
    return True


def _evaluate_template_candidate(
    cand: ParsedMsbt,
    target_labels: dict[str, bytes],
    target_aux: dict[str, AuxEntry],
    expected_unmapped_atr1: bytes | None,
) -> tuple[bool, int, int, int]:
    """Evaluate whether `cand` can be rebuilt losslessly for `(target_labels, target_aux)`.

    Returns `(feasible, append_new, detach_cnt, total_entries_after)`.
    """
    append_new = sum(1 for lbl in target_labels if lbl not in cand.label_to_idx)
    by_idx: dict[int, list[str]] = {}
    for lbl in target_labels:
        idx = cand.label_to_idx.get(lbl)
        if idx is not None:
            by_idx.setdefault(idx, []).append(lbl)

    detach_cnt = 0
    for idx, lbls in by_idx.items():
        if len(lbls) < 2:
            continue
        group_sizes: dict[tuple[bytes, AuxEntry], int] = {}
        for l in lbls:
            key = (target_labels[l], target_aux[l])
            group_sizes[key] = group_sizes.get(key, 0) + 1
        if len(group_sizes) > 1:
            detach_cnt += len(lbls) - max(group_sizes.values())

    needs_append = (append_new > 0) or (detach_cnt > 0)
    total_after = len(cand.doc.txt_entries) + append_new + detach_cnt
    feasible = True
    if cand.aux_schema.atr_has_unmapped_tail:
        if expected_unmapped_atr1 is not None and expected_unmapped_atr1 != cand.atr1_raw:
            feasible = False
        if needs_append:
            feasible = False
    if needs_append and cand.unknown_sections:
        feasible = False
    if cand.aux_schema.has_aocm and total_after > _AOCM_MAX_ENTRIES:
        feasible = False
    return feasible, append_new, detach_cnt, total_after


def _select_best_template(
    van_doc: ParsedMsbt | None,
    a_doc: ParsedMsbt | None,
    b_doc: ParsedMsbt | None,
    target_labels: dict[str, bytes],
    target_aux: dict[str, AuxEntry],
    expected_unmapped_atr1: bytes | None,
) -> ParsedMsbt:
    """Pick vanilla when present, or the candidate source doc that best supports lossless rebuild."""
    if van_doc is not None:
        return van_doc
    cands = [d for d in (a_doc, b_doc) if d is not None]
    assert cands
    if len(cands) == 1:
        return cands[0]

    def _rank(cand: ParsedMsbt) -> tuple[int, int, int, int, int]:
        feasible, app_new, det_cnt, total_after = _evaluate_template_candidate(
            cand, target_labels, target_aux, expected_unmapped_atr1
        )
        return (0 if feasible else 1, app_new + det_cnt, app_new, det_cnt, total_after)

    return min(cands, key=_rank)


def _check_rebuild_constraints(
    rel_path: str,
    template: ParsedMsbt,
    core: _MsbtPlanCore,
) -> None:
    """Check definite structural constraints without falsely blocking valid conflict/deletion resolutions."""
    has_conflicts = bool(core.conflict_raw_map)
    exp_auto_labels = {lbl: blob for lbl, (blob, _aux, _src) in core.resolved_auto_map.items() if blob is not None}
    exp_auto_aux = {lbl: aux for lbl, (blob, aux, _src) in core.resolved_auto_map.items() if blob is not None and aux is not None}

    if not has_conflicts:
        for cand in (core.a_doc, core.b_doc, core.van_doc):
            if cand is not None and _doc_matches_expected(
                cand,
                exp_auto_labels,
                exp_auto_aux,
                core.expected_unlabeled,
                core.expected_added_unlabeled,
                core.expected_unknown,
                core.expected_unmapped_atr1,
                van_doc=core.van_doc,
            ):
                return

    can_whole_a = _source_could_whole_match(core.a_doc, core)
    can_whole_b = _source_could_whole_match(core.b_doc, core)

    # When conflicts exist and at least one complete source can still satisfy every non-conflict
    # auto expectation, defer rebuild-only constraints (unmapped tail, added unlabeled, appends,
    # alias detaches, unknown sections, AOCM cap) to `build_merged_msbt()` after choices are applied.
    if has_conflicts and (can_whole_a or can_whole_b):
        return

    # Select the most feasible candidate template (evaluates both A and B when vanilla is absent)
    eff_template = _select_best_template(
        core.van_doc,
        core.a_doc,
        core.b_doc,
        exp_auto_labels,
        exp_auto_aux,
        core.expected_unmapped_atr1,
    )

    # 1. Unmapped ATR1 tail modified while no single whole source can satisfy the merge
    if (
        eff_template.aux_schema.atr_has_unmapped_tail
        and core.expected_unmapped_atr1 is not None
        and core.expected_unmapped_atr1 != eff_template.atr1_raw
        and not (can_whole_a or can_whole_b)
    ):
        core.records.append(
            MsbtEntryRecord(
                kind="blocker",
                label="",
                status="blocker",
                base_display=_UNMAPPED_ATO1_MSG,
                a_display="跨来源重建",
                b_display="跨来源重建",
                auto_result_display=None,
                reason=(
                    f"{rel_path} [ATR1] {_UNMAPPED_ATO1_MSG}，且存在尾池修改，跨来源重建无法确定尾池引用归属，已阻断"
                ),
                section="ATR1",
                field="aux",
                field_display="区段 (ATR1)",
            )
        )
        return

    # 2. Newly added unlabeled entries while cross-source rebuild is unavoidable
    if core.expected_added_unlabeled and not (can_whole_a or can_whole_b):
        idxs = sorted(core.expected_added_unlabeled)
        core.records.append(
            MsbtEntryRecord(
                kind="blocker",
                label="",
                status="blocker",
                base_display=MSBT_ABSENT_DISPLAY,
                a_display=f"新增无标签条目 ({idxs[:4]})",
                b_display="跨来源重建",
                auto_result_display=None,
                reason=(
                    f"{rel_path} [TXT2] 存在新增无标签条目（索引 {idxs[:4]}），跨来源重建无法保证其索引归属与保留，已阻断"
                ),
                section="TXT2",
                field="aux",
                field_display="新增无标签条目 (TXT2)",
            )
        )
        return

    # 3. Definite new labels & definite shared-index alias detaches against the best candidate template
    definite_new_labels = [
        lbl
        for lbl in exp_auto_labels
        if lbl not in eff_template.label_to_idx
    ]
    definite_detaches: list[tuple[int, list[str], int]] = []
    for idx, lbls in eff_template.idx_to_labels.items():
        if len(lbls) < 2:
            continue
        surviving_auto = [lbl for lbl in lbls if lbl in exp_auto_labels]
        if len(surviving_auto) < 2:
            continue
        group_sizes: dict[tuple[bytes, AuxEntry], int] = {}
        for lbl in surviving_auto:
            k = (exp_auto_labels[lbl], exp_auto_aux[lbl])
            group_sizes[k] = group_sizes.get(k, 0) + 1
        if len(group_sizes) > 1:
            definite_detaches.append((idx, surviving_auto, len(surviving_auto) - max(group_sizes.values())))

    definite_needs_append = bool(definite_new_labels) or bool(definite_detaches)

    if definite_needs_append and eff_template.aux_schema.atr_has_unmapped_tail:
        alias_hint = (
            f"（涉及共享索引标签：{', '.join(definite_detaches[0][1][:4])}）" if definite_detaches else ""
        )
        core.records.append(
            MsbtEntryRecord(
                kind="blocker",
                label=definite_detaches[0][1][0] if definite_detaches else definite_new_labels[0],
                status="blocker",
                base_display=_UNMAPPED_ATO1_MSG,
                a_display="需要追加条目",
                b_display="需要追加条目",
                auto_result_display=None,
                reason=(
                    f"{rel_path} [ATR1] 包含字符串尾池但{_UNMAPPED_ATO1_MSG}，无法在追加新条目或拆分共享索引时"
                    f"安全重定位属性指针{alias_hint}"
                ),
                section="ATR1",
                field="aux",
                field_display="区段 (ATR1)",
            )
        )
        return

    if definite_needs_append and eff_template.unknown_sections:
        utags = ", ".join(sorted(eff_template.unknown_sections))
        core.records.append(
            MsbtEntryRecord(
                kind="blocker",
                label="",
                status="blocker",
                base_display=f"未知区段 [{utags}]",
                a_display="需要追加条目",
                b_display="需要追加条目",
                auto_result_display=None,
                reason=(
                    f"{rel_path} 包含未知辅助区段 [{utags}]，追加或拆分 TXT2 条目时无法保证该区段索引对齐，已阻断"
                ),
                section=sorted(eff_template.unknown_sections)[0],
                field="aux",
                field_display=f"未知区段 ({utags})",
            )
        )
        return

    if eff_template.aux_schema.has_aocm:
        min_detaches = sum(d for _idx, _lbls, d in definite_detaches)
        min_total = len(eff_template.doc.txt_entries) + len(definite_new_labels) + min_detaches
        if min_total > _AOCM_MAX_ENTRIES:
            core.records.append(
                MsbtEntryRecord(
                    kind="blocker",
                    label="",
                    status="blocker",
                    base_display=f"{len(eff_template.doc.txt_entries)} 条",
                    a_display="超限",
                    b_display="超限",
                    auto_result_display=None,
                    reason=(
                        f"{rel_path} [AOCM] 条目总数上限为 {_AOCM_MAX_ENTRIES}，合并后至少需要 {min_total} 条，已阻断"
                    ),
                    section="AOCM",
                    field="aux",
                    field_display="区段 (AOCM)",
                )
            )


# ---------------------------------------------------------------------------
# Public API: Analyze, Build & Readback-Verify
# ---------------------------------------------------------------------------

def _try_new_msbt_aux_passthrough(
    rel_path: str,
    van_bytes: bytes | None,
    a_bytes: bytes | None,
    b_bytes: bytes | None,
    parse_errors: list[MsbtEntryRecord],
) -> tuple[str, bytes, msbt.MsbtDocument, MsbtEntryRecord, str] | None:
    """Allow verbatim passthrough with warning when a single-side (or byte-identical) new MSBT only fails aux checks."""
    if van_bytes is not None or not parse_errors:
        return None
    if not all(r.degradable_aux for r in parse_errors):
        return None
    if a_bytes is not None and b_bytes is None:
        side_mode, src_bytes = "A", a_bytes
    elif b_bytes is not None and a_bytes is None:
        side_mode, src_bytes = "B", b_bytes
    elif a_bytes is not None and b_bytes is not None and a_bytes == b_bytes:
        side_mode, src_bytes = "SAME", a_bytes
    else:
        return None
    try:
        doc = msbt.load_doc_bytes(src_bytes, compressed=True)
    except Exception:
        return None
    first_rec = parse_errors[0]
    if side_mode == "SAME":
        warn_msg = (
            f"{rel_path} 两侧字节一致的新增 MSBT 辅助区段校验告警（已降级告警并原样透传）："
            f"{first_rec.reason}"
        )
    else:
        warn_msg = (
            f"{rel_path} 单边新增 MSBT 辅助区段校验告警（已降级告警并原样透传 Mod {side_mode}）："
            f"{first_rec.reason}"
        )
    return side_mode, src_bytes, doc, first_rec, warn_msg


def analyze_msbt_merge(
    rel_path: str,
    van_bytes: bytes | None,
    a_bytes: bytes | None,
    b_bytes: bytes | None,
) -> MsbtAnalysisResult:
    """Analyze a single `Msg/<lang>/*.msbt.zst` file without modifying disk."""
    lang = msbt_lang_from_rel(rel_path)
    in_van = van_bytes is not None
    in_a = a_bytes is not None
    in_b = b_bytes is not None

    core = _plan_msbt_core(rel_path, van_bytes, a_bytes, b_bytes)
    van_doc, a_doc, b_doc, records = core.van_doc, core.a_doc, core.b_doc, core.records

    blk_recs = [r for r in records if r.kind == "blocker"]
    if blk_recs:
        pt = _try_new_msbt_aux_passthrough(rel_path, van_bytes, a_bytes, b_bytes, blk_recs)
        if pt is not None:
            side_mode, _src_bytes, doc, first_rec, warn_msg = pt
            if side_mode == "SAME":
                st, strat, res_disp = "auto_same", "copy_same", "原样透传（两侧一致，含辅助区段告警）"
            elif side_mode == "A":
                st, strat, res_disp = "auto_a", "copy_a", "原样透传 Mod A（含辅助区段告警）"
            else:
                st, strat, res_disp = "auto_b", "copy_b", "原样透传 Mod B（含辅助区段告警）"
            auto_rec = MsbtEntryRecord(
                kind="auto",
                label="",
                status=st,
                base_display=MSBT_ABSENT_DISPLAY,
                a_display=f"新增透传（{len(doc.labels)} 条标签）" if in_a else MSBT_ABSENT_DISPLAY,
                b_display=f"新增透传（{len(doc.labels)} 条标签）" if in_b else MSBT_ABSENT_DISPLAY,
                auto_result_display=res_disp,
                reason=warn_msg,
                section=first_rec.section,
                field="aux",
                field_display=f"透传新增 MSBT ({first_rec.section})",
            )
            return MsbtAnalysisResult(
                rel_path=rel_path,
                lang=lang,
                in_vanilla=False,
                in_a=in_a,
                in_b=in_b,
                unchanged=False,
                strategy=strat,
                records=[auto_rec],
                notes=["原版无此消息文件且仅辅助区段触发严格校验，已降级告警并原样透传"],
                warnings=[warn_msg],
                encoding=doc.header[0x0C],
            )
        return MsbtAnalysisResult(
            rel_path=rel_path,
            lang=lang,
            in_vanilla=in_van,
            in_a=in_a,
            in_b=in_b,
            unchanged=False,
            strategy="blocked",
            records=records,
        )

    if van_doc is not None and not records:
        a_eq = a_doc is None or _docs_semantically_equal(van_doc, a_doc)
        b_eq = b_doc is None or _docs_semantically_equal(van_doc, b_doc)
        if a_eq and b_eq:
            return MsbtAnalysisResult(
                rel_path=rel_path,
                lang=lang,
                in_vanilla=True,
                in_a=in_a,
                in_b=in_b,
                unchanged=True,
                strategy="skip_unchanged",
                records=[],
            )

    if van_doc is None and not records:
        if not core.expected_unlabeled:
            return MsbtAnalysisResult(
                rel_path=rel_path,
                lang=lang,
                in_vanilla=False,
                in_a=in_a,
                in_b=in_b,
                unchanged=True,
                strategy="skip_unchanged",
                records=[],
            )
        st = "auto_same" if (in_a and in_b) else ("auto_a" if in_a else "auto_b")
        strat = "copy_same" if (in_a and in_b) else ("copy_a" if in_a else "copy_b")
        records.append(
            MsbtEntryRecord(
                kind="auto",
                label="",
                status=st,
                base_display=MSBT_ABSENT_DISPLAY,
                a_display=f"{len(core.expected_unlabeled)} 条无标签条目" if in_a else MSBT_ABSENT_DISPLAY,
                b_display=f"{len(core.expected_unlabeled)} 条无标签条目" if in_b else MSBT_ABSENT_DISPLAY,
                auto_result_display=f"保留 {len(core.expected_unlabeled)} 条无标签条目",
                field="aux",
                field_display="无标签条目 (TXT2)",
            )
        )
        return MsbtAnalysisResult(
            rel_path=rel_path,
            lang=lang,
            in_vanilla=False,
            in_a=in_a,
            in_b=in_b,
            unchanged=False,
            strategy=strat,
            records=records,
        )

    if core.conflict_raw_map:
        strat = "merge_msbt"
    else:
        exp_labels = {lbl: blob for lbl, (blob, _aux, _src) in core.resolved_auto_map.items() if blob is not None}
        exp_aux = {lbl: aux for lbl, (blob, aux, _src) in core.resolved_auto_map.items() if blob is not None and aux is not None}
        matches_a = a_doc is not None and _doc_matches_expected(
            a_doc,
            exp_labels,
            exp_aux,
            core.expected_unlabeled,
            core.expected_added_unlabeled,
            core.expected_unknown,
            core.expected_unmapped_atr1,
            van_doc=van_doc,
        )
        matches_b = b_doc is not None and _doc_matches_expected(
            b_doc,
            exp_labels,
            exp_aux,
            core.expected_unlabeled,
            core.expected_added_unlabeled,
            core.expected_unknown,
            core.expected_unmapped_atr1,
            van_doc=van_doc,
        )
        if matches_a and matches_b:
            strat = "copy_same"
        elif matches_a:
            strat = "copy_a"
        elif matches_b:
            strat = "copy_b"
        else:
            strat = "merge_msbt"

    notes: list[str] = []
    if not in_van:
        notes.append("原版无此消息文件，按空标签基线合并")
    tpl_doc = van_doc or a_doc or b_doc
    return MsbtAnalysisResult(
        rel_path=rel_path,
        lang=lang,
        in_vanilla=in_van,
        in_a=in_a,
        in_b=in_b,
        unchanged=False,
        strategy=strat,
        records=records,
        notes=notes,
        encoding=tpl_doc.encoding if tpl_doc is not None else 0,
    )


def _rebuild_aux_sections(
    out_doc: msbt.MsbtDocument,
    template: ParsedMsbt,
    out_aux: list[AuxEntry],
) -> None:
    """Rebuild ATR1, TSY1, and AOCM cleanly to match `out_doc.txt_entries` and `out_aux`."""
    schema = template.aux_schema
    new_cnt = len(out_aux)
    old_cnt = len(template.aux_entries)

    sec_map = {tag: buf for tag, buf in out_doc.sections}

    if schema.has_atr1:
        orig_atr = bytes(sec_map["ATR1"])
        attr_sz = schema.atr_attr_sz
        old_table_end = 8 + old_cnt * attr_sz
        new_table_end = 8 + new_cnt * attr_sz
        delta = (new_cnt - old_cnt) * attr_sz
        new_tail = bytearray(orig_atr[old_table_end:])
        new_records = bytearray()

        for i in range(new_cnt):
            if i < old_cnt and out_aux[i] == template.aux_entries[i]:
                rec = bytearray(orig_atr[8 + i * attr_sz : 8 + (i + 1) * attr_sz])
                if delta != 0:
                    for foff in schema.atr_str_offs:
                        old_ptr = struct.unpack_from("<I", rec, foff)[0]
                        struct.pack_into("<I", rec, foff, old_ptr + delta)
                new_records.extend(rec)
            else:
                aux_i = out_aux[i]
                assert aux_i.atr_fixed is not None
                rec = bytearray(aux_i.atr_fixed)
                for foff, s_bytes in zip(schema.atr_str_offs, aux_i.atr_strings):
                    off_in_tail = len(new_tail)
                    new_tail.extend(s_bytes)
                    struct.pack_into("<I", rec, foff, new_table_end + off_in_tail)
                new_records.extend(rec)

        sec_map["ATR1"][:] = struct.pack("<II", new_cnt, attr_sz) + bytes(new_records) + bytes(new_tail)

    if schema.has_tsy1:
        tsy_buf = bytearray()
        for aux_i in out_aux:
            assert aux_i.tsy is not None
            tsy_buf.extend(aux_i.tsy)
        sec_map["TSY1"][:] = bytes(tsy_buf)

    if schema.has_aocm:
        if new_cnt > _AOCM_MAX_ENTRIES:
            raise MsbtBlockError(
                f"[AOCM] 条目数 {new_cnt} 超出 16 位上限 ({_AOCM_MAX_ENTRIES})",
                section="AOCM",
            )
        aocm_buf = bytearray(struct.pack("<H", new_cnt))
        for aux_i in out_aux:
            assert aux_i.aocm is not None
            aocm_buf.append(aux_i.aocm & 0xFF)
        sec_map["AOCM"][:] = bytes(aocm_buf)


def build_merged_msbt(
    rel_path: str,
    van_bytes: bytes | None,
    a_bytes: bytes | None,
    b_bytes: bytes | None,
    choices: dict[str, str],
) -> MsbtBuildResult:
    """Build the final `.msbt.zst` payload for export applying user conflict choices."""
    core = _plan_msbt_core(rel_path, van_bytes, a_bytes, b_bytes)
    van_doc, a_doc, b_doc = core.van_doc, core.a_doc, core.b_doc

    blockers = [r for r in core.records if r.kind == "blocker"]
    if blockers:
        pt = _try_new_msbt_aux_passthrough(rel_path, van_bytes, a_bytes, b_bytes, blockers)
        if pt is not None:
            side_mode, src_bytes, doc, _first_rec, warn_msg = pt
            return MsbtBuildResult(
                rel_path=rel_path,
                omitted=False,
                zst_bytes=src_bytes,
                used_source_fast_path=(CHOICE_A if side_mode in ("A", "SAME") else CHOICE_B),
                expected_labels={},
                expected_aux={},
                expected_unlabeled={},
                expected_added_unlabeled={},
                expected_unknown={},
                expected_unmapped_atr1=None,
                expected_encoding=doc.header[0x0C],
                expected_version=doc.header[0x0D],
                expected_aux_schema=AuxSchema(
                    section_order=tuple(t for t, _ in doc.sections),
                    has_ato1=False,
                    ato1_bytes=None,
                    has_atr1=False,
                    atr_attr_sz=0,
                    atr_str_offs=(),
                    atr_has_unmapped_tail=False,
                    has_tsy1=False,
                    has_aocm=False,
                    unknown_section_tags=(),
                ),
                utf16=doc.utf16,
                raw_passthrough=True,
                expected_raw_sha256=hashlib.sha256(src_bytes).hexdigest(),
                passthrough_warnings=(warn_msg,),
            )
        raise MsbtBlockError(blockers[0].reason, section=blockers[0].section, label=blockers[0].label)

    expected_labels: dict[str, bytes] = {}
    expected_aux: dict[str, AuxEntry] = {}

    for lbl, (blob, aux, _src) in core.resolved_auto_map.items():
        if blob is not None:
            assert aux is not None
            expected_labels[lbl] = blob
            expected_aux[lbl] = aux

    for lbl, (b_blob, b_aux, a_blob, a_aux, o_blob, o_aux) in sorted(core.conflict_raw_map.items()):
        cid = make_msbt_conflict_id(rel_path, lbl)
        ch = choices.get(cid)
        if ch not in VALID_CHOICES:
            raise MsbtUnresolvedConflictError(
                f"{rel_path} 标签 {lbl} 冲突未选择或选择值非法（{ch!r}）"
            )
        if ch == CHOICE_A:
            chosen_blob, chosen_aux = a_blob, a_aux
        elif ch == CHOICE_B:
            chosen_blob, chosen_aux = o_blob, o_aux
        else:
            chosen_blob, chosen_aux = b_blob, b_aux
        if chosen_blob is not None:
            assert chosen_aux is not None
            expected_labels[lbl] = chosen_blob
            expected_aux[lbl] = chosen_aux

    template = _select_best_template(
        van_doc,
        a_doc,
        b_doc,
        expected_labels,
        expected_aux,
        core.expected_unmapped_atr1,
    )

    def _make_result(*, omitted: bool, zst_bytes: bytes | None, fast_path: str | None) -> MsbtBuildResult:
        return MsbtBuildResult(
            rel_path=rel_path,
            omitted=omitted,
            zst_bytes=zst_bytes,
            used_source_fast_path=fast_path,
            expected_labels=expected_labels,
            expected_aux=expected_aux,
            expected_unlabeled=core.expected_unlabeled,
            expected_added_unlabeled=core.expected_added_unlabeled,
            expected_unknown=core.expected_unknown,
            expected_unmapped_atr1=core.expected_unmapped_atr1,
            expected_encoding=template.encoding,
            expected_version=template.version,
            expected_aux_schema=template.aux_schema,
            utf16=template.utf16,
        )

    # Omission rule 1: equivalent to vanilla (when vanilla exists)
    if van_doc is not None and _doc_matches_expected(
        van_doc,
        expected_labels,
        expected_aux,
        core.expected_unlabeled,
        core.expected_added_unlabeled,
        core.expected_unknown,
        core.expected_unmapped_atr1,
        van_doc=van_doc,
    ):
        return _make_result(omitted=True, zst_bytes=None, fast_path=None)

    # Omission rule 2: no vanilla file and all added labels abandoned (or 0-label file with no unlabeled entries)
    if van_doc is None and not expected_labels and (bool(core.all_labels) or not core.expected_unlabeled):
        return _make_result(omitted=True, zst_bytes=None, fast_path=None)

    # Fast-path: preserve original source file bytes verbatim when it matches full expected state
    if a_doc is not None and _doc_matches_expected(
        a_doc,
        expected_labels,
        expected_aux,
        core.expected_unlabeled,
        core.expected_added_unlabeled,
        core.expected_unknown,
        core.expected_unmapped_atr1,
        van_doc=van_doc,
    ):
        return _make_result(omitted=False, zst_bytes=a_doc.raw_zst, fast_path=CHOICE_A)
    if b_doc is not None and _doc_matches_expected(
        b_doc,
        expected_labels,
        expected_aux,
        core.expected_unlabeled,
        core.expected_added_unlabeled,
        core.expected_unknown,
        core.expected_unmapped_atr1,
        van_doc=van_doc,
    ):
        return _make_result(omitted=False, zst_bytes=b_doc.raw_zst, fast_path=CHOICE_B)

    # Cross-source rebuild safety guards for structures that cannot be merged across sources
    if (
        template.aux_schema.atr_has_unmapped_tail
        and core.expected_unmapped_atr1 is not None
        and core.expected_unmapped_atr1 != template.atr1_raw
    ):
        raise MsbtBlockError(
            f"{rel_path} [ATR1] {_UNMAPPED_ATO1_MSG}，且存在尾池修改，当前决策需要跨来源重建，无法确定尾池引用归属，已阻断",
            section="ATR1",
        )
    if core.expected_added_unlabeled:
        idxs = sorted(core.expected_added_unlabeled)
        raise MsbtBlockError(
            f"{rel_path} [TXT2] 存在新增无标签条目（索引 {idxs[:4]}），当前决策需要跨来源重建，无法保证索引归属，已阻断",
            section="TXT2",
        )

    # Rebuild cleanly from template document
    out_doc = copy.deepcopy(template.doc)
    out_aux = list(template.aux_entries)
    aux_dirty = False

    # 1. Remove deleted labels (keep txt_entries indices stable for surviving & unlabeled entries)
    for lbl in list(out_doc.labels):
        if lbl not in expected_labels:
            out_doc.remove_label(lbl)

    # Track surviving label -> index sharing; when a shared index has conflicting targets,
    # keep the largest target group at the original index and detach only the remaining labels.
    idx_users: dict[int, list[str]] = {}
    for lbl, idx in sorted(out_doc.labels.items()):
        idx_users.setdefault(idx, []).append(lbl)

    for idx in sorted(idx_users):
        lbls = idx_users[idx]
        groups: dict[tuple[bytes, AuxEntry], list[str]] = {}
        for lbl in lbls:
            groups.setdefault((expected_labels[lbl], expected_aux[lbl]), []).append(lbl)

        if len(groups) == 1:
            (want_blob, want_aux), _glbls = next(iter(groups.items()))
            if out_doc.txt_entries[idx] != want_blob:
                out_doc.txt_entries[idx] = want_blob
            if out_aux[idx] != want_aux:
                out_aux[idx] = want_aux
                aux_dirty = True
            continue

        # Keep the largest group (preferring original untouched content on tie) at `idx`
        orig_key = (out_doc.txt_entries[idx], out_aux[idx])
        keep_key = max(
            groups.keys(),
            key=lambda k: (len(groups[k]), 1 if k == orig_key else 0),
        )
        keep_blob, keep_aux = keep_key
        if out_doc.txt_entries[idx] != keep_blob:
            out_doc.txt_entries[idx] = keep_blob
        if out_aux[idx] != keep_aux:
            out_aux[idx] = keep_aux
            aux_dirty = True

        detach_lbls = sorted(lbl for k, glbls in groups.items() if k != keep_key for lbl in glbls)
        for lbl in detach_lbls:
            if template.aux_schema.atr_has_unmapped_tail:
                raise MsbtBlockError(
                    f"{rel_path} [ATR1] 拆分共享索引标签 {lbl} 时{_UNMAPPED_ATO1_MSG}，无法安全追加条目",
                    section="ATR1",
                    label=lbl,
                )
            if template.unknown_sections:
                utags = ", ".join(sorted(template.unknown_sections))
                raise MsbtBlockError(
                    f"{rel_path} 拆分共享索引标签 {lbl} 时存在未知辅助区段 [{utags}]，无法保证该区段索引对齐，已阻断",
                    section=sorted(template.unknown_sections)[0],
                    label=lbl,
                )
            new_idx = len(out_doc.txt_entries)
            out_doc.txt_entries.append(expected_labels[lbl])
            out_aux.append(expected_aux[lbl])
            out_doc.labels[lbl] = new_idx
            aux_dirty = True

    # 3. Append newly added labels in stable sorted order
    new_labels = sorted(lbl for lbl in expected_labels if lbl not in out_doc.labels)
    if new_labels:
        if template.aux_schema.atr_has_unmapped_tail:
            raise MsbtBlockError(
                f"{rel_path} [ATR1] 追加新标签 {new_labels[0]} 时{_UNMAPPED_ATO1_MSG}，无法安全重定位指针",
                section="ATR1",
                label=new_labels[0],
            )
        if template.unknown_sections:
            utags = ", ".join(sorted(template.unknown_sections))
            raise MsbtBlockError(
                f"{rel_path} 追加新标签 {new_labels[0]} 时存在未知辅助区段 [{utags}]，无法保证该区段索引对齐，已阻断",
                section=sorted(template.unknown_sections)[0],
                label=new_labels[0],
            )
        for lbl in new_labels:
            new_idx = len(out_doc.txt_entries)
            out_doc.txt_entries.append(expected_labels[lbl])
            out_aux.append(expected_aux[lbl])
            out_doc.labels[lbl] = new_idx
        aux_dirty = True

    # 4. Sync original unlabeled entries if a single side updated them
    for u_idx, (u_blob, u_aux) in sorted(core.expected_unlabeled.items()):
        if u_idx < len(out_doc.txt_entries):
            if out_doc.txt_entries[u_idx] != u_blob:
                out_doc.txt_entries[u_idx] = u_blob
            if out_aux[u_idx] != u_aux:
                out_aux[u_idx] = u_aux
                aux_dirty = True

    # 5. Update unknown sections if unchanged-count single-side update
    if core.expected_unknown:
        sec_map = {tag: buf for tag, buf in out_doc.sections}
        for tag, u_bytes in core.expected_unknown.items():
            if bytes(sec_map[tag]) != u_bytes:
                sec_map[tag][:] = u_bytes

    # 6. Rebuild ATR1 / TSY1 / AOCM when needed
    if aux_dirty or len(out_aux) != len(template.aux_entries):
        _rebuild_aux_sections(out_doc, template, out_aux)

    # 7. Serialize and compress
    zst_bytes = msb.compress_msbt_doc(out_doc, level=19)
    return _make_result(omitted=False, zst_bytes=zst_bytes, fast_path=None)


def verify_msbt_readback(
    rel_path: str,
    staged_path: Path | None,
    expected: MsbtBuildResult,
    *,
    van_path: Path | None = None,
) -> None:
    """Re-parse the staged MSBT file from disk and verify header, schema, EVERY label, aux, and unlabeled entries."""
    if expected.raw_passthrough:
        if staged_path is None or staged_path.is_symlink() or not staged_path.is_file():
            raise MsbtReadbackError(f"MSBT 透传回读核对失败：暂存文件缺失或非法 ({rel_path})")
        disk_bytes = staged_path.read_bytes()
        if disk_bytes != expected.zst_bytes:
            raise MsbtReadbackError(f"MSBT 透传回读核对失败：{rel_path} 字节内容与原始源文件不一致")
        if hashlib.sha256(disk_bytes).hexdigest() != expected.expected_raw_sha256:
            raise MsbtReadbackError(f"MSBT 透传回读核对失败：{rel_path} SHA256 与原始源文件不一致")
        try:
            _decompress_zstd_strict(disk_bytes, rel_path=rel_path, side_label="透传回读")
            msbt.load_doc_bytes(disk_bytes, compressed=True)
        except Exception as exc:
            raise MsbtReadbackError(f"MSBT 透传回读核对失败：{rel_path} 解压或加载失败：{exc}") from exc
        return

    if expected.omitted:
        if staged_path is not None and staged_path.exists():
            raise MsbtReadbackError(f"MSBT 回读核对失败：{rel_path} 应省略未输出，但暂存目录中存在该文件")
        if van_path is not None:
            try:
                rb_van = parse_msbt_strict(van_path.read_bytes(), rel_path=rel_path, side_label="原版回读")
            except MsbtBlockError as exc:
                raise MsbtReadbackError(f"MSBT 回读核对失败（原版校验异常）：{exc.reason}") from exc
            if (
                rb_van.encoding != expected.expected_encoding
                or rb_van.version != expected.expected_version
                or not _schemas_compatible(rb_van.aux_schema, expected.expected_aux_schema)
                or not _doc_matches_expected(
                    rb_van,
                    expected.expected_labels,
                    expected.expected_aux,
                    expected.expected_unlabeled,
                    expected.expected_added_unlabeled,
                    expected.expected_unknown,
                    expected.expected_unmapped_atr1,
                    van_doc=rb_van,
                )
            ):
                raise MsbtReadbackError(f"MSBT 回读核对失败：{rel_path} 被省略输出，但预期结果与原版不等价")
        elif expected.expected_labels:
            raise MsbtReadbackError(f"MSBT 回读核对失败：{rel_path} 无原版文件且存在待输出标签，却未生成文件")
        return

    if staged_path is None or not staged_path.is_file():
        raise MsbtReadbackError(f"MSBT 回读核对失败：暂存目录缺少预期文件 {rel_path}")

    disk_bytes = staged_path.read_bytes()
    try:
        rb_doc = parse_msbt_strict(disk_bytes, rel_path=rel_path, side_label="导出回读")
    except MsbtBlockError as exc:
        raise MsbtReadbackError(f"MSBT 回读核对失败：{exc.reason}") from exc

    # Verify encoding, version, section set, ATO1, ATR1/TSY1/AOCM schema, and unmapped ATR1 raw bytes
    if rb_doc.encoding != expected.expected_encoding:
        raise MsbtReadbackError(
            f"MSBT 回读核对失败：{rel_path} 字符编码与计划不一致（预期 {expected.expected_encoding}，实际 {rb_doc.encoding}）"
        )
    if rb_doc.version != expected.expected_version:
        raise MsbtReadbackError(
            f"MSBT 回读核对失败：{rel_path} 版本号与计划不一致（预期 v{expected.expected_version}，实际 v{rb_doc.version}）"
        )
    if not _schemas_compatible(rb_doc.aux_schema, expected.expected_aux_schema):
        raise MsbtReadbackError(
            f"MSBT 回读核对失败：{rel_path} 区段集合或辅助区段布局（ATO1/ATR1/TSY1/AOCM）与计划不一致"
        )
    if expected.expected_unmapped_atr1 is not None and rb_doc.atr1_raw != expected.expected_unmapped_atr1:
        raise MsbtReadbackError(
            f"MSBT 回读核对失败：{rel_path} 原始 ATR1 尾池数据与计划不一致（{_UNMAPPED_ATO1_MSG}）"
        )

    exp_keys = set(expected.expected_labels)
    act_keys = set(rb_doc.label_to_idx)
    if act_keys != exp_keys:
        missing = sorted(exp_keys - act_keys)
        extra = sorted(act_keys - exp_keys)
        details: list[str] = []
        if missing:
            details.append(f"缺失标签 {missing[:5]}")
        if extra:
            details.append(f"多余标签 {extra[:5]}")
        raise MsbtReadbackError(
            f"MSBT 回读核对失败：{rel_path} 标签集合与计划不符（{'；'.join(details)}）"
        )

    for lbl in sorted(exp_keys):
        exp_blob = expected.expected_labels[lbl]
        act_blob = rb_doc.blob(lbl)
        if act_blob != exp_blob:
            raise MsbtReadbackError(
                f"MSBT 回读核对失败：{rel_path} 标签 {lbl} 原始 TXT2 字节与计划不一致"
            )
        exp_aux = expected.expected_aux[lbl]
        act_aux = rb_doc.aux(lbl)
        if act_aux != exp_aux:
            diffs = exp_aux.diff_sections(act_aux) if act_aux is not None else ["AUX"]
            raise MsbtReadbackError(
                f"MSBT 回读核对失败：{rel_path} 标签 {lbl} 辅助区段 {', '.join(diffs)} 与计划不一致"
            )

    if not _doc_preserves_unlabeled(rb_doc, expected.expected_unlabeled):
        raise MsbtReadbackError(f"MSBT 回读核对失败：{rel_path} 原有无标签条目未按计划保留")

    if not _doc_preserves_unlabeled(rb_doc, expected.expected_added_unlabeled):
        raise MsbtReadbackError(f"MSBT 回读核对失败：{rel_path} 新增无标签条目未按计划保留")

    if rb_doc.unknown_sections != expected.expected_unknown:
        raise MsbtReadbackError(f"MSBT 回读核对失败：{rel_path} 未知辅助区段未按计划保留")
