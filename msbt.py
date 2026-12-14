"""msbt.py - read the game's message files (Msg/<lang>/*.msbt.zst).

An MSBT file has a label table (LBL1) and a text table (TXT2).  Each label is
stored as [u8 length][name][u32 index]; the index says which text in TXT2 it
names.  Labels are kept in hash-bucket order, not text order, so the index has
to be read rather than assumed from position.
"""
from __future__ import annotations

import re
import struct

_ARG_TAG_RE = re.compile(r"\{(\d+)\}")


def has_utf8_arg_tags(blob: bytes) -> bool:
    """Return True if UTF-8 MSBT entry bytes contain an indexed FEFW argument control tag."""
    i = 0
    while i < len(blob) and blob[i]:
        if (blob[i:i + 3] == b"\x0e\x01\x00" and i + 7 <= len(blob)
                and blob[i + 4:i + 7] == b"\x00\x00\x00"):
            return True
        i += 1
    return False


def _raw(path: str) -> bytes:
    with open(path, "rb") as fh:
        data = fh.read()
    if path.endswith(".zst"):
        import zstandard
        data = zstandard.ZstdDecompressor().decompressobj().decompress(data)
    return data


def strip_tags(s: str) -> str:
    """UTF-16 message text with its control tags removed, text around them kept.

    A tag is \\x0e, group, type, parameter size in bytes, then the parameters;
    a closing tag is \\x0f, group, type.  Furigana is a tag (group 0, type 0)
    placed in front of the kanji it reads.
    """
    out, i = [], 0
    while i < len(s):
        c = s[i]
        if c == "\x0e" and i + 3 < len(s):
            i += 4 + ord(s[i + 3]) // 2
            continue
        if c == "\x0f":
            i += 3
            continue
        out.append(c)
        i += 1
    return "".join(out)


def _utf8_argument_template(blob: bytes) -> str:
    """Decode an item-help entry, preserving indexed FEFW argument tags."""
    parts = []
    start = i = 0
    while i < len(blob) and blob[i]:
        if (blob[i:i + 3] == b"\x0e\x01\x00" and i + 7 <= len(blob)
                and blob[i + 4:i + 7] == b"\x00\x00\x00"):
            parts.append(blob[start:i].decode("utf-8", "replace"))
            parts.append("{%d}" % blob[i + 3])
            i += 7
            start = i
        elif blob[i] in (0x0e, 0x0f):
            raise ValueError(f"Unsupported item-help tag at byte {i}")
        else:
            i += 1
    parts.append(blob[start:i].decode("utf-8", "replace"))
    return "".join(parts)


def split_utf8_arg_segments(blob: bytes) -> list[str | int]:
    """Split UTF-8 MSBT entry bytes into literal text pieces and integer argument tag IDs."""
    segments: list[str | int] = []
    start = i = 0
    while i < len(blob) and blob[i]:
        if (blob[i:i + 3] == b"\x0e\x01\x00" and i + 7 <= len(blob)
                and blob[i + 4:i + 7] == b"\x00\x00\x00"):
            if i > start:
                segments.append(blob[start:i].decode("utf-8", "replace"))
            segments.append(int(blob[i + 3]))
            i += 7
            start = i
        elif blob[i] in (0x0e, 0x0f):
            raise ValueError(f"Unsupported item-help tag at byte {i}")
        else:
            i += 1
    if i > start or not segments:
        segments.append(blob[start:i].decode("utf-8", "replace"))
    return segments


def encode_utf8_arg_segments(segments: list[str | int]) -> bytes:
    """Encode segment list (str literal text, int arg ID) directly into UTF-8 MSBT bytes."""
    out = bytearray()
    for seg in segments:
        if isinstance(seg, bool) or not isinstance(seg, (str, int)):
            raise ValueError(f"Invalid MSBT segment: {seg!r}")
        if isinstance(seg, int):
            out.extend(b"\x0e\x01\x00" + bytes([seg & 0xFF]) + b"\x00\x00\x00")
        else:
            out.extend(seg.encode("utf-8"))
    out.append(0)
    return bytes(out)


def read(path: str, *, argument_labels: set[str] | None = None) -> dict[str, str]:
    """Read messages, optionally retaining indexed arguments for selected UTF-8 labels."""
    raw = _raw(path)
    utf16 = raw[0x0C:0x0E] == b"\xff\xfe"
    lbl = raw.find(b"LBL1")
    txt = raw.find(b"TXT2")
    if lbl < 0 or txt < 0:
        return {}
    body = lbl + 16
    labels: dict[str, int] = {}
    for k in range(struct.unpack_from("<I", raw, body)[0]):
        cnt, off = struct.unpack_from("<II", raw, body + 4 + 8 * k)
        at = body + off
        for _ in range(cnt):
            ln = raw[at]
            name = raw[at + 1:at + 1 + ln].decode("ascii", "replace")
            labels[name] = struct.unpack_from("<I", raw, at + 1 + ln)[0]
            at += 1 + ln + 4
    tbody = txt + 16
    count = struct.unpack_from("<I", raw, tbody)[0]
    offs = [struct.unpack_from("<I", raw, tbody + 4 + 4 * k)[0] for k in range(count)]
    # A text runs to where the next one starts.  Scanning for 00 00 instead
    # stops inside the first tag (its group/type are often 0), so a name that
    # opens with furigana came back empty and never matched.
    ends = offs[1:] + [struct.unpack_from("<I", raw, txt + 4)[0]]
    argument_indices = {labels[label] for label in argument_labels or () if label in labels}
    texts = []
    for k in range(count):
        at = tbody + offs[k]
        if k in argument_indices:
            if utf16:
                raise ValueError("Item-help argument parsing requires UTF-8 messages")
            s = _utf8_argument_template(raw[at:tbody + ends[k]])
        elif utf16:
            s = raw[at:tbody + ends[k]].decode("utf-16-le", "replace")
            s = strip_tags(s).split("\x00")[0]
        else:
            end = raw.find(b"\x00", at)
            s = raw[at:end if end >= 0 else len(raw)].decode("utf-8", "replace")
            s = s.split("\x0e")[0]
        texts.append(s.strip())
    return {name: texts[i] for name, i in labels.items() if 0 <= i < len(texts)}


def jp_to_en(jp_path: str, en_path: str, skip=("_H_",)) -> dict[str, str]:
    """Japanese text -> English text, matched by label (help texts skipped)."""
    jp, en = read(jp_path), read(en_path)
    out: dict[str, str] = {}
    for label, jtext in jp.items():
        if any(s in label for s in skip):
            continue
        etext = en.get(label, "")
        if jtext and etext:
            out.setdefault(jtext, etext)
    return out


def english_dir(msg_dir: str) -> str:
    """The English message folder: EUen in some dumps, USen in others."""
    import os
    for name in ("EUen", "USen"):
        if os.path.isdir(os.path.join(msg_dir, name)):
            return os.path.join(msg_dir, name)
    return os.path.join(msg_dir, "EUen")


# ---------------------------------------------------------------------------
# Lossless MSBT parser / patcher / writer (supports LBL1, ATO1, ATR1, TSY1, TXT2, AOCM)
# ---------------------------------------------------------------------------
def _lbl1_hash(label: str, num_buckets: int) -> int:
    h = 0
    for b in label.encode("ascii"):
        h = (h * 0x492 + b) & 0xFFFFFFFF
    return h % num_buckets


class MsbtDocument:
    """Lossless in-memory MSBT document supporting adding/updating/removing labeled texts."""

    def __init__(self, raw: bytes):
        if raw[:8] != b"MsgStdBn":
            raise ValueError("Not a valid MSBT binary")
        self.header = bytearray(raw[:32])
        self.utf16 = raw[0x0C] == 1
        sec_cnt = struct.unpack_from("<H", raw, 14)[0]
        self.sections: list[tuple[str, bytearray]] = []
        pos = 32
        for _ in range(sec_cnt):
            tag = raw[pos:pos + 4].decode("ascii")
            ssz = struct.unpack_from("<I", raw, pos + 4)[0]
            self.sections.append((tag, bytearray(raw[pos + 16:pos + 16 + ssz])))
            pos += 16 + ((ssz + 15) & ~15)

        sec_map = {t: b for t, b in self.sections}
        # Parse LBL1
        lbl = sec_map["LBL1"]
        self.num_buckets = struct.unpack_from("<I", lbl, 0)[0]
        self.labels: dict[str, int] = {}
        for k in range(self.num_buckets):
            cnt, off = struct.unpack_from("<II", lbl, 4 + 8 * k)
            at = off
            for _ in range(cnt):
                ln = lbl[at]
                name = lbl[at + 1:at + 1 + ln].decode("ascii")
                idx = struct.unpack_from("<I", lbl, at + 1 + ln)[0]
                self.labels[name] = idx
                at += 1 + ln + 4

        # Parse TXT2 as raw entry byte slices to preserve control tags in untouched lines
        txt = sec_map["TXT2"]
        cnt = struct.unpack_from("<I", txt, 0)[0]
        offs = [struct.unpack_from("<I", txt, 4 + 4 * k)[0] for k in range(cnt)]
        ends = offs[1:] + [len(txt)]
        self.txt_entries: list[bytes] = [bytes(txt[offs[k]:ends[k]]) for k in range(cnt)]

    def _encode_text(self, text: str, *, encode_args: bool = False) -> bytes:
        if self.utf16:
            return text.encode("utf-16-le") + b"\x00\x00"
        if encode_args and _ARG_TAG_RE.search(text):
            out = bytearray()
            last = 0
            for m in _ARG_TAG_RE.finditer(text):
                out.extend(text[last:m.start()].encode("utf-8"))
                out.extend(b"\x0e\x01\x00" + bytes([int(m.group(1)) & 0xFF]) + b"\x00\x00\x00")
                last = m.end()
            out.extend(text[last:].encode("utf-8"))
            out.append(0)
            return bytes(out)
        return text.encode("utf-8") + b"\x00"

    def _decode_entry(self, blob: bytes, *, preserve_args: bool = False) -> str:
        if self.utf16:
            return strip_tags(blob.decode("utf-16-le", "replace")).split("\x00")[0].strip()
        if preserve_args:
            try:
                return _utf8_argument_template(blob).strip()
            except ValueError:
                pass
        end = blob.find(b"\x00")
        s = blob[:end if end >= 0 else len(blob)].decode("utf-8", "replace")
        return s.split("\x0e")[0].strip()

    def get_texts(self, *, preserve_args: bool = False) -> dict[str, str]:
        return {
            name: self._decode_entry(self.txt_entries[idx], preserve_args=preserve_args)
            for name, idx in self.labels.items()
            if 0 <= idx < len(self.txt_entries)
        }

    def label_has_arg_tag(self, label: str) -> bool:
        if self.utf16 or label not in self.labels:
            return False
        idx = self.labels[label]
        if not (0 <= idx < len(self.txt_entries)):
            return False
        return has_utf8_arg_tags(self.txt_entries[idx])

    def arg_labels(self) -> set[str]:
        return {lbl for lbl in self.labels if self.label_has_arg_tag(lbl)}

    def _set_blob(self, label: str, blob: bytes) -> None:
        if label in self.labels:
            self.txt_entries[self.labels[label]] = blob
            return
        new_idx = len(self.txt_entries)
        self.txt_entries.append(blob)
        self.labels[label] = new_idx
        self._append_auxiliary_entry()

    def set_text(self, label: str, text: str, *, encode_args: bool = False) -> None:
        blob = self._encode_text(text, encode_args=encode_args)
        self._set_blob(label, blob)

    def set_segments(self, label: str, segments: list[str | int]) -> None:
        if self.utf16:
            text = "".join(f"{{{s}}}" if isinstance(s, int) else s for s in segments)
            self.set_text(label, text, encode_args=False)
            return
        self._set_blob(label, encode_utf8_arg_segments(segments))

    def remove_label(self, label: str) -> bool:
        if label not in self.labels:
            return False
        del self.labels[label]
        return True

    def _append_auxiliary_entry(self) -> None:
        """Keep ATR1, TSY1, and AOCM counts aligned with TXT2 when adding a new message."""
        sec_map = {t: b for t, b in self.sections}
        if "ATR1" in sec_map:
            atr = sec_map["ATR1"]
            cnt, attr_sz = struct.unpack_from("<II", atr, 0)
            old_table_end = 8 + cnt * attr_sz
            tail = bytes(atr[old_table_end:])
            # Determine string-offset fields inside each attribute record from ATO1 (if present)
            str_field_offs: list[int] = []
            if "ATO1" in sec_map and attr_sz > 0:
                ato = sec_map["ATO1"]
                vals = [v for v in struct.unpack_from(f"<{len(ato) // 4}I", ato, 0) if v != 0xFFFFFFFF]
                for i, off in enumerate(vals):
                    nxt = vals[i + 1] if i + 1 < len(vals) else attr_sz
                    if nxt - off == 4 and off + 4 <= attr_sz:
                        str_field_offs.append(off)
            # Shift existing records' trailing-pool offsets by +attr_sz
            new_records = bytearray(atr[8:old_table_end])
            for r in range(cnt):
                rbase = r * attr_sz
                for foff in str_field_offs:
                    val = struct.unpack_from("<I", new_records, rbase + foff)[0]
                    if val >= old_table_end:
                        struct.pack_into("<I", new_records, rbase + foff, val + attr_sz)
            # Append a clean record pointing string offsets at an empty NUL in tail (or cloned defaults)
            new_rec = bytearray(attr_sz)
            if attr_sz > 0:
                nul_pos = tail.find(b"\x00")
                if nul_pos < 0:
                    tail += b"\x00"
                    nul_pos = len(tail) - 1
                new_tail_off = 8 + (cnt + 1) * attr_sz + nul_pos
                for foff in str_field_offs:
                    struct.pack_into("<I", new_rec, foff, new_tail_off)
            sec_map["ATR1"][:] = struct.pack("<II", cnt + 1, attr_sz) + new_records + new_rec + tail

        if "TSY1" in sec_map:
            tsy = sec_map["TSY1"]
            default_style = tsy[-4:] if len(tsy) >= 4 else b"\x00\x00\x00\x00"
            tsy.extend(default_style)

        if "AOCM" in sec_map:
            aocm = sec_map["AOCM"]
            if len(aocm) >= 2:
                cnt = struct.unpack_from("<H", aocm, 0)[0]
                struct.pack_into("<H", aocm, 0, cnt + 1)
                aocm.append(0xFF)

    def to_bytes(self) -> bytes:
        # Rebuild LBL1
        buckets: list[list[tuple[str, int]]] = [[] for _ in range(self.num_buckets)]
        for label, idx in self.labels.items():
            buckets[_lbl1_hash(label, self.num_buckets)].append((label, idx))
        lbl_hdr = bytearray(4 + 8 * self.num_buckets)
        struct.pack_into("<I", lbl_hdr, 0, self.num_buckets)
        lbl_body = bytearray()
        for k, entries in enumerate(buckets):
            struct.pack_into("<II", lbl_hdr, 4 + 8 * k, len(entries), len(lbl_hdr) + len(lbl_body))
            for label, idx in entries:
                enc = label.encode("ascii")
                lbl_body.append(len(enc))
                lbl_body.extend(enc)
                lbl_body.extend(struct.pack("<I", idx))

        # Rebuild TXT2
        n_txt = len(self.txt_entries)
        txt_hdr = bytearray(4 + 4 * n_txt)
        struct.pack_into("<I", txt_hdr, 0, n_txt)
        txt_body = bytearray()
        for k, blob in enumerate(self.txt_entries):
            struct.pack_into("<I", txt_hdr, 4 + 4 * k, len(txt_hdr) + len(txt_body))
            txt_body.extend(blob)

        out_secs = []
        for tag, buf in self.sections:
            if tag == "LBL1":
                sec_bytes = bytes(lbl_hdr) + bytes(lbl_body)
            elif tag == "TXT2":
                sec_bytes = bytes(txt_hdr) + bytes(txt_body)
            else:
                sec_bytes = bytes(buf)
            out_secs.append((tag, sec_bytes))

        body = bytearray()
        for tag, sec_bytes in out_secs:
            body.extend(tag.encode("ascii"))
            body.extend(struct.pack("<I", len(sec_bytes)))
            body.extend(b"\x00" * 8)
            body.extend(sec_bytes)
            rem = len(sec_bytes) & 15
            if rem:
                body.extend(b"\xab" * (16 - rem))

        hdr = bytearray(self.header)
        struct.pack_into("<H", hdr, 14, len(out_secs))
        struct.pack_into("<I", hdr, 18, 32 + len(body))
        return bytes(hdr) + bytes(body)


def load_doc(path: str) -> MsbtDocument:
    return MsbtDocument(_raw(path))


def load_doc_bytes(data: bytes, *, compressed: bool = False) -> MsbtDocument:
    if compressed:
        import zstandard
        data = zstandard.ZstdDecompressor().decompressobj().decompress(data)
    return MsbtDocument(data)


def save_doc(doc: MsbtDocument, path: str, *, level: int = 19) -> None:
    raw = doc.to_bytes()
    if path.endswith(".zst"):
        import zstandard
        raw = zstandard.ZstdCompressor(level=level).compress(raw)
    with open(path, "wb") as fh:
        fh.write(raw)


def _decode_doc_arg_entry(doc: MsbtDocument, label: str, *, replace_tilde: bool = False) -> str:
    if not label or label not in doc.labels:
        return ""
    idx = doc.labels[label]
    if not (0 <= idx < len(doc.txt_entries)):
        return ""
    blob = doc.txt_entries[idx]
    if doc.utf16:
        res = doc._decode_entry(blob)
    else:
        try:
            res = _utf8_argument_template(blob).strip()
        except ValueError:
            res = doc._decode_entry(blob)
    return res.replace("\ue201", "～") if replace_tilde else res


def read_doc_arg_data(
    doc: MsbtDocument,
    *,
    replace_tilde: bool = False,
) -> tuple[dict[str, str], set[str], dict[str, list[str | int]]]:
    """Read decoded argument texts, arg-tagged labels, and exact UTF-8 byte segments."""
    texts: dict[str, str] = {}
    arg_lbls: set[str] = set()
    arg_segs: dict[str, list[str | int]] = {}
    for label in doc.labels:
        texts[label] = _decode_doc_arg_entry(doc, label, replace_tilde=replace_tilde)
        if doc.label_has_arg_tag(label):
            arg_lbls.add(label)
            idx = doc.labels[label]
            try:
                arg_segs[label] = split_utf8_arg_segments(doc.txt_entries[idx])
            except ValueError:
                pass
    return texts, arg_lbls, arg_segs


def update_segments_for_edited_text(
    orig_segs: list[str | int],
    new_text: str,
    *,
    default_encode_new_tags: bool,
) -> list[str | int]:
    """Update edited MSBT text while preserving literal `{n}` tokens vs real argument slots.

    Uses full-text context alignment so deleting/editing around same-ID literal & arg placeholders
    preserves the exact surviving placeholder kind, and raises `ValueError` on genuinely ambiguous edits.
    """
    import difflib

    orig_parts: list[str] = []
    orig_tokens: list[tuple[int, int, str, int]] = []  # (start, end, "arg"|"lit", tid)
    lit_ids: set[int] = set()
    arg_ids: set[int] = set()
    pos = 0
    for seg in orig_segs:
        if isinstance(seg, int) and not isinstance(seg, bool):
            tok = f"{{{seg}}}"
            orig_tokens.append((pos, pos + len(tok), "arg", seg))
            arg_ids.add(seg)
            orig_parts.append(tok)
            pos += len(tok)
        else:
            s = str(seg)
            for m in _ARG_TAG_RE.finditer(s):
                tid = int(m.group(1))
                orig_tokens.append((pos + m.start(), pos + m.end(), "lit", tid))
                lit_ids.add(tid)
            orig_parts.append(s)
            pos += len(s)
    orig_text = "".join(orig_parts)

    new_matches = list(_ARG_TAG_RE.finditer(new_text))
    if not new_matches:
        return [new_text]

    is_arg_flags: list[bool | None] = [None] * len(new_matches)
    span_to_tok: dict[tuple[int, int], tuple[int, str, int]] = {
        (s, e): (idx, kind, tid)
        for idx, (s, e, kind, tid) in enumerate(orig_tokens)
    }
    consumed_orig: set[int] = set()

    # Pass 1: Context-anchored alignment on full text (preserves surviving placeholder even when count changes)
    sm = difflib.SequenceMatcher(None, orig_text, new_text, autojunk=False)
    for block in sm.get_matching_blocks():
        if block.size <= 0:
            continue
        b_start, b_end = block.b, block.b + block.size
        for j, m in enumerate(new_matches):
            if is_arg_flags[j] is not None:
                continue
            if b_start <= m.start() and m.end() <= b_end:
                oa = block.a + (m.start() - b_start)
                oe = block.a + (m.end() - b_start)
                hit = span_to_tok.get((oa, oe))
                if hit is None:
                    continue
                orig_idx, kind, tid = hit
                if orig_idx in consumed_orig:
                    continue
                is_mixed_id = (tid in arg_ids and tid in lit_ids)
                # For mixed same-ID placeholders, require at least 1 char of unchanged flanking context
                if is_mixed_id and block.size <= (m.end() - m.start()):
                    continue
                is_arg_flags[j] = (kind == "arg")
                consumed_orig.add(orig_idx)

    # Pass 2: Resolve any remaining tokens excluding already-consumed originals
    if any(f is None for f in is_arg_flags):
        same_id_seq = (
            not consumed_orig
            and len(new_matches) == len(orig_tokens)
            and [int(m.group(1)) for m in new_matches] == [t[3] for t in orig_tokens]
        )
        if same_id_seq:
            for j in range(len(new_matches)):
                if is_arg_flags[j] is None:
                    is_arg_flags[j] = (orig_tokens[j][2] == "arg")
                    consumed_orig.add(j)
        else:
            for j, m in enumerate(new_matches):
                if is_arg_flags[j] is not None:
                    continue
                tid = int(m.group(1))
                if tid in arg_ids and tid not in lit_ids:
                    is_arg_flags[j] = True
                elif tid in lit_ids and tid not in arg_ids:
                    is_arg_flags[j] = False
                elif tid not in arg_ids and tid not in lit_ids:
                    is_arg_flags[j] = default_encode_new_tags
                else:
                    # Mixed same-ID token: only consume from remaining unconsumed original tokens
                    rem_indices = [
                        idx
                        for idx, (_s, _e, _kind, otid) in enumerate(orig_tokens)
                        if otid == tid and idx not in consumed_orig
                    ]
                    rem_kinds = {orig_tokens[idx][2] for idx in rem_indices}
                    if len(rem_kinds) == 1:
                        chosen_idx = rem_indices[0]
                        is_arg_flags[j] = (orig_tokens[chosen_idx][2] == "arg")
                        consumed_orig.add(chosen_idx)
                    else:
                        raise ValueError(
                            f"混合文本中同时存在字面 {{{tid}}} 与真实参数 {{{tid}}}，当前编辑改动了上下文或占位符分布，"
                            f"无法自动判断应保留字面文本还是参数标签；请保留相邻原上下文后再编辑。"
                        )

    out: list[str | int] = []
    buf: list[str] = []
    last = 0
    for j, m in enumerate(new_matches):
        if m.start() > last:
            buf.append(new_text[last:m.start()])
        if is_arg_flags[j]:
            if buf:
                out.append("".join(buf))
                buf.clear()
            out.append(int(m.group(1)))
        else:
            buf.append(m.group(0))
        last = m.end()
    if last < len(new_text):
        buf.append(new_text[last:])
    if buf or not out:
        out.append("".join(buf))
    return out


def build_arg_diff_patch(
    van_texts: dict[str, str],
    van_arg_labels: set[str],
    van_arg_segments: dict[str, list[str | int]],
    cur_texts: dict[str, str],
    cur_arg_labels: set[str],
    cur_arg_segments: dict[str, list[str | int]],
) -> dict | None:
    """Build a structured per-entry MSBT patch preserving literal braces and argument tags."""
    added = {k: v for k, v in cur_texts.items() if k not in van_texts}
    modified = {
        k: v for k, v in cur_texts.items()
        if k in van_texts and (
            van_texts[k] != v
            or (k in cur_arg_labels) != (k in van_arg_labels)
            or cur_arg_segments.get(k) != van_arg_segments.get(k)
        )
    }
    removed = [k for k in van_texts if k not in cur_texts]
    if not (added or modified or removed):
        return None
    rel_keys = set(added) | set(modified)
    patch_arg_labels = sorted(k for k in rel_keys if k in cur_arg_labels)
    patch_arg_segments = {
        k: cur_arg_segments[k]
        for k in patch_arg_labels
        if k in cur_arg_segments
    }
    return {
        "arg_labels": patch_arg_labels,
        "arg_segments": patch_arg_segments,
        "added": added,
        "modified": modified,
        "removed": removed,
    }


def diff_msbt(
    vanilla_path: str,
    mod_path: str,
    *,
    preserve_args: bool = False,
    replace_tilde: bool = False,
) -> dict:
    if preserve_args:
        van_doc = load_doc(vanilla_path) if vanilla_path else None
        mod_doc = load_doc(mod_path)
        if van_doc is not None:
            van_t, van_a, van_s = read_doc_arg_data(van_doc, replace_tilde=replace_tilde)
        else:
            van_t, van_a, van_s = {}, set(), {}
        mod_t, mod_a, mod_s = read_doc_arg_data(mod_doc, replace_tilde=replace_tilde)
        return build_arg_diff_patch(van_t, van_a, van_s, mod_t, mod_a, mod_s) or {}

    van = read(vanilla_path) if vanilla_path else {}
    mod = read(mod_path)
    added = {k: v for k, v in mod.items() if k not in van}
    modified = {k: v for k, v in mod.items() if k in van and van[k] != v}
    removed = [k for k in van if k not in mod]
    out: dict = {}
    if added:
        out["added"] = added
    if modified:
        out["modified"] = modified
    if removed:
        out["removed"] = removed
    return out

