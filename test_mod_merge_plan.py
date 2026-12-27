"""test_mod_merge_plan.py - Comprehensive automated & real-Tk GUI tests for Phase 3E merge plans.

Covers GOAL_MOD_MERGE_PLAN.md Section 5 (Groups 1..6):
1. Real local Item.bin two-round main acceptance case, partial draft, cross-instance restore,
   updated reuse report, disk readback, manual control comparison, and immutable input digests.
2. Mixed BIN field / BIN struct row / BIN struct group / MSBT / Terrain / Face / plain resource,
   same-display-different-raw-value, unchosen side edit, stage metadata change, mip/attr change,
   compression/layout invariance, BASE drop/delete choices, and Face comparison without decoders.
3. Complete A/B swap, relocated paths, unknown upgraded direction, same folder names, partial
   baseline changes, source ambiguity, inspect-only mode, unreliable positional identities, and
   cross-process determinism across distinct PYTHONHASHSEED values.
4. Post-restore Person serial remaps, cross-file reference blocking & retry, post-load input drift,
   hidden conflicts, blockers, readback error & cancellation zero-delivery, and idempotent reload.
5. Corrupted/malformed JSON, unknown versions, duplicate keys/IDs, illegal choices/paths, limits,
   symlinks/hardlinks, protected targets, atomic write failure rollback, and zero-payload audit.
6. Real Tk ModMergeFrame GUI smoke tests covering save, destroy/recreate, load-without-plan,
   modal confirmation, report filters, batch/undo, live counts, cancel/close/stale callbacks,
   workbench draft isolation, and mixed-batch plan size & load latency measurements.
"""
from __future__ import annotations

import copy
from dataclasses import replace as dc_replace
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

import gamedata_bin as gb
import mod_merge as mm
import mod_merge_bin_structure as mmbs
import mod_merge_face as mmf
import mod_merge_msbt as mmm
import mod_merge_plan as mmp
import mod_merge_terrain as mmt
import mod_session_base as msb
import msbt
import zstandard

ROOT = Path(__file__).resolve().parent


# ---------------------------------------------------------------------------
# Shared Helpers (all writes strictly inside caller's temporary directory)
# ---------------------------------------------------------------------------

def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _dir_digests(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not root.exists():
        return out
    for p in sorted(root.rglob("*")):
        if p.is_file():
            out[p.relative_to(root).as_posix()] = _sha256_file(p)
    return out


def _write_bytes(path: Path, data: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _make_item_mod(
    dst_mod: Path,
    edits: dict[str, dict[str, object]],
    *,
    base_item_path: Path | None = None,
    use_romfs_subdir: bool = True,
) -> Path:
    src = base_item_path or (ROOT / "GameData" / "Item.bin")
    bf = gb.read_bin(src)
    tbl = bf.table("アイテム")
    assert tbl is not None
    by_key = {r.key: r for r in tbl.rows if r.key}
    for key, flds in edits.items():
        row = by_key[key]
        for fn, val in flds.items():
            row.values[fn] = val
    sub = (dst_mod / "romfs" / "GameData") if use_romfs_subdir else (dst_mod / "GameData")
    _write_bytes(sub / "Item.bin", gb.write_bin(bf))
    return dst_mod


def _make_minimal_vanilla(
    dest: Path,
    *,
    bins: tuple[str, ...] = ("Item.bin", "Job.bin", "Person.bin", "Reliance.bin", "Skill.bin", "Terrain.bin"),
    msbts: tuple[str, ...] = ("Item.msbt.zst",),
    terrains: tuple[str, ...] = ("M000.txt",),
    faces: tuple[str, ...] = (),
) -> Path:
    for bname in bins:
        src = ROOT / "GameData" / bname
        if src.is_file():
            _write_bytes(dest / "GameData" / bname, src.read_bytes())
    for mname in msbts:
        src = ROOT / "CNzh" / mname
        if src.is_file():
            _write_bytes(dest / "Msg" / "CNzh" / mname, src.read_bytes())
    for tname in terrains:
        src = ROOT / "GameData" / "Terrains" / tname
        if src.is_file():
            _write_bytes(dest / "GameData" / "Terrains" / tname, src.read_bytes())
    for fname in faces:
        src = ROOT / "Layout" / "Textures" / fname
        if src.is_file():
            _write_bytes(dest / "Layout" / "Textures" / fname, src.read_bytes())
    return dest


def _build_small_face_arc_bytes(
    *,
    textures: list[mmf.ParsedTexture],
    template: mmf.ParsedFaceArc,
    zstd_level: int = 1,
    rel_path: str = "Layout/Textures/Face0.arc.zst",
) -> bytes:
    bntx = mmf.build_bntx_lossless(template.bntx, textures, rel_path=rel_path)
    ents = dict(template.other_entries)
    ents[mmf.TARGET_BNTX_ENTRY] = bntx
    sarc = mmf.build_sarc_lossless(
        ents,
        align=template.sarc_align,
        sarc_version=template.sarc_version,
        hash_key=template.sarc_hash_key,
    )
    return mmf._compress_zstd(sarc, level=zstd_level)


def _make_dual_mip_tex(
    template_bntx: mmf.ParsedBntx,
    src_t: mmf.ParsedTexture,
    name: str,
    mip0_bytes: bytes,
    mip1_bytes: bytes,
    *,
    comp_sel: int | None = None,
    rel_path: str = "Layout/Textures/Face0.arc.zst",
) -> mmf.ParsedTexture:
    """Create a strictly valid 2-mip 15x8 RGBA8 pitch-linear texture (mip0=480B, mip1=112B)."""
    raw_brti = bytearray(src_t.brti_canonical)
    raw_brti.extend(bytes(8))
    struct.pack_into("<H", raw_brti, 0x12, 1)  # tile_mode = pitch-linear
    struct.pack_into("<H", raw_brti, 0x16, 2)  # mip_cnt = 2
    struct.pack_into("<I", raw_brti, 0x1C, 0x0B01)  # RGBA8_UNORM
    struct.pack_into("<IIIII", raw_brti, 0x24, 15, 8, 1, 1, 0)
    data = mip0_bytes + mip1_bytes
    struct.pack_into("<II", raw_brti, 0x50, len(data), 16)
    if comp_sel is not None:
        struct.pack_into("<I", raw_brti, 0x58, comp_sel)
    cand = dc_replace(
        src_t,
        name=name,
        tile_mode=1,
        mip_cnt=2,
        fmt=0x0B01,
        fmt_name="RGBA8_UNORM",
        width=15,
        height=8,
        depth=1,
        array_len=1,
        blk_height_log2=0,
        image_size=len(data),
        alignment=16,
        comp_sel=src_t.comp_sel if comp_sel is None else comp_sel,
        rel_mips=(0, len(mip0_bytes)),
        brti_canonical=bytes(raw_brti),
        data=data,
        data_sha256=hashlib.sha256(data).hexdigest(),
    )
    bntx_b = mmf.build_bntx_lossless(template_bntx, [cand], rel_path=rel_path)
    return mmf.parse_bntx_strict(
        bntx_b,
        rel_path=rel_path,
        side_label="synth",
        require_resdic_lookup=True,
        require_canonical_rlt=True,
    ).textures[0]


_CACHED_SMALL_FACE_TEMPLATE: tuple[mmf.ParsedFaceArc, list[mmf.ParsedTexture]] | None = None


def _make_small_face_template() -> tuple[mmf.ParsedFaceArc, list[mmf.ParsedTexture]]:
    """Build a tiny fast 3-texture Face0.arc.zst template from local Face0.arc.zst (cached read-only)."""
    global _CACHED_SMALL_FACE_TEMPLATE
    if _CACHED_SMALL_FACE_TEMPLATE is not None:
        return _CACHED_SMALL_FACE_TEMPLATE
    face0_p = ROOT / "Layout" / "Textures" / "Face0.arc.zst"
    full_arc = mmf.parse_face_arc_strict(
        face0_p.read_bytes(), rel_path="Layout/Textures/Face0.arc.zst", side_label="原版"
    )
    base_src = full_arc.bntx.textures[0]
    mip0_r = bytes([200, 30, 30, 255]) * (15 * 8)
    mip0_g = bytes([30, 200, 30, 255]) * (15 * 8)
    mip0_b = bytes([30, 30, 200, 255]) * (15 * 8)
    mip1_a = bytes([10, 20, 30, 255]) * (7 * 4)
    t_keep = _make_dual_mip_tex(full_arc.bntx, base_src, "FID_P3E_KEEP", mip0_r, mip1_a)
    t_mod = _make_dual_mip_tex(full_arc.bntx, base_src, "FID_P3E_MOD", mip0_g, mip1_a)
    t_del = _make_dual_mip_tex(full_arc.bntx, base_src, "FID_P3E_DEL", mip0_b, mip1_a)
    van_bytes = _build_small_face_arc_bytes(textures=[t_keep, t_mod, t_del], template=full_arc)
    small_arc = mmf.parse_face_arc_strict(
        van_bytes, rel_path="Layout/Textures/Face0.arc.zst", side_label="原版"
    )
    _CACHED_SMALL_FACE_TEMPLATE = (small_arc, [t_keep, t_mod, t_del])
    return _CACHED_SMALL_FACE_TEMPLATE


def _make_msbt_with_edits(
    base_zst: bytes,
    *,
    set_entries: dict[str, bytes] | None = None,
    add_entries: dict[str, bytes] | None = None,
    delete_labels: set[str] | None = None,
    zstd_level: int = 3,
) -> bytes:
    base_parsed = mmm.parse_msbt_strict(base_zst, rel_path="Msg/CNzh/Item.msbt.zst", side_label="base")
    out_doc = copy.deepcopy(base_parsed.doc)
    for lbl, blob in (set_entries or {}).items():
        out_doc._set_blob(lbl, blob)
    for lbl in (delete_labels or ()):
        out_doc.remove_label(lbl)
    for lbl, blob in (add_entries or {}).items():
        out_doc._set_blob(lbl, blob)
    raw_out = out_doc.to_bytes()
    return zstandard.ZstdCompressor(level=zstd_level).compress(raw_out)


def _build_mixed_batch_workspace(
    td: Path,
    *,
    round_num: int = 1,
    recompress_only: bool = False,
    mutate_unchosen_side: bool = False,
    mutate_stage_meta: bool = False,
    mutate_face_mip1: bool = False,
    mutate_face_attr: bool = False,
    mutate_f32_bits: bool = False,
    mutate_terrain_extra_type: bool = False,
    mutate_msbt_ctrl: bool = False,
    shift_bin_idx: bool = False,
) -> dict[str, object]:
    """Construct a complete mixed workspace with BIN field, BIN struct row, BIN struct group,
    MSBT, Terrain (base + submap + out-of-view slot), Face (external RomFS baseline), and plain resource.
    """
    van = _make_minimal_vanilla(
        td / "vanilla",
        bins=("Item.bin", "Job.bin", "Person.bin", "Reliance.bin", "Skill.bin", "Terrain.bin"),
        msbts=("Item.msbt.zst",),
        terrains=("M000.txt",),
        faces=(),
    )
    romfs = td / "ext_romfs"
    small_arc, base_texs = _make_small_face_template()
    van_face_bytes = _build_small_face_arc_bytes(textures=base_texs, template=small_arc, zstd_level=1)
    _write_bytes(romfs / "Layout" / "Textures" / "Face0.arc.zst", van_face_bytes)

    mod_a = td / f"mod_a_r{round_num}"
    mod_b = td / f"mod_b_r{round_num}"

    # 1) Item.bin: BIN field conflict (IID_鉄の剣 威力 & 耐久) + BIN struct row (same_key_diff_add IID_P3E_Add, del_a_mod_b IID_鋼の剣)
    item_van = gb.read_bin(van / "GameData" / "Item.bin")
    item_a = copy.deepcopy(item_van)
    item_b = copy.deepcopy(item_van)
    ta, tb = item_a.table("アイテム"), item_b.table("アイテム")
    assert ta is not None and tb is not None
    # Pick a float field if available on アイテム, else check Skill/Job
    float_field_name = next((f.unique_name for f in ta.fields if f.ftype == "f32"), None)

    ra_iron = next(r for r in ta.rows if r.key == "IID_鉄の剣")
    rb_iron = next(r for r in tb.rows if r.key == "IID_鉄の剣")
    ra_iron.values["威力"] = 10
    rb_iron.values["威力"] = 12 if mutate_unchosen_side else 11
    ra_iron.values["耐久"] = 22
    rb_iron.values["耐久"] = 23

    # Add same_key_diff_add row IID_P3E_Add (clone BEFORE mutating sibling field on ra_iron)
    add_a = copy.deepcopy(ra_iron)
    add_a.key = "IID_P3E_Add"
    add_a.values["威力"] = 30
    add_b = copy.deepcopy(ra_iron)
    add_b.key = "IID_P3E_Add"
    add_b.values["威力"] = 35
    if shift_bin_idx:
        # Insert an unrelated A-only row before IID_P3E_Add to shift container `idx`,
        # AND change an independent sibling field (`価格`) on IID_鉄の剣 (must NOT invalidate 威力/耐久!).
        pad_r = copy.deepcopy(ra_iron)
        pad_r.key = "IID_P3E_PadShift"
        ta.rows.insert(1, pad_r)
        ra_iron.values["価格"] = int(ra_iron.values.get("価格", 500)) + 100
    ta.rows.append(add_a)
    tb.rows.append(add_b)

    # del_a_mod_b on an unreferenced item row
    del_key = "IID_P3E_TargetDel"
    van_del_row = copy.deepcopy(rb_iron)
    van_del_row.key = del_key
    van_del_row.values["威力"] = 15
    van_del_row.values["耐久"] = 20
    van_t = item_van.table("アイテム")
    assert van_t is not None
    van_t.rows.append(van_del_row)
    _write_bytes(van / "GameData" / "Item.bin", gb.write_bin(item_van))
    # B modifies del_key, A deletes it (not in ta.rows)
    b_del_mod = copy.deepcopy(van_del_row)
    b_del_mod.values["威力"] = 17
    tb.rows.append(b_del_mod)

    _write_bytes(mod_a / "romfs" / "GameData" / "Item.bin", gb.write_bin(item_a))
    _write_bytes(mod_b / "romfs" / "GameData" / "Item.bin", gb.write_bin(item_b))

    # 2) Job.bin: BIN struct group conflict (支援効果 same_key_diff_add) + float f32 field conflict on 兵種
    job_van = gb.read_bin(van / "GameData" / "Job.bin")
    job_a = copy.deepcopy(job_van)
    job_b = copy.deepcopy(job_van)
    sup_a = job_a.table("支援効果")
    sup_b = job_b.table("支援効果")
    assert sup_a is not None and sup_b is not None
    g_tpl = copy.deepcopy(next(g for g in sup_a.groups if len(g.rows) >= 2))
    ga = copy.deepcopy(g_tpl)
    gb_ = copy.deepcopy(g_tpl)
    ga.name = "P3E支援组"
    gb_.name = "P3E支援组"
    ga.rows[0].values["物攻"] = 3
    gb_.rows[0].values["物攻"] = 5
    if mutate_stage_meta:
        # Change ONLY stage 1 row effective metadata (sub_flag) while keeping all field values identical!
        gb_.rows[1].sub_flag = int(gb_.rows[1].sub_flag) + 1
    if shift_bin_idx:
        # Insert an unrelated A-only group after the index-0 placeholder group to shift container `grp.idx`!
        g_pad = copy.deepcopy(g_tpl)
        g_pad.name = "P3E_PadGroup"
        sup_a.groups.insert(1, g_pad)
    sup_a.groups.append(ga)
    sup_b.groups.append(gb_)

    _write_bytes(mod_a / "romfs" / "GameData" / "Job.bin", gb.write_bin(job_a))
    _write_bytes(mod_b / "romfs" / "GameData" / "Job.bin", gb.write_bin(job_b))

    # 2b) Terrain.bin: real f32 field conflict (`高さ`) with identical short display ("1") but distinct IEEE-754 f32 bits!
    tbin_van = gb.read_bin(van / "GameData" / "Terrain.bin")
    tbin_a = copy.deepcopy(tbin_van)
    tbin_b = copy.deepcopy(tbin_van)
    tt_a = tbin_a.table("地形属性")
    tt_b = tbin_b.table("地形属性")
    assert tt_a is not None and tt_b is not None
    f32_fld = "高さ"
    f32_row_key = next(r.key for r in tt_a.rows if r.key and r.key != "TID_無し")
    # Distinct f32 values (differ at 6th decimal place) that ALL format identically as "1" via format_value_short (.6g)!
    f32_a = struct.unpack("<f", struct.pack("<f", 1.000002))[0]
    f32_b1 = struct.unpack("<f", struct.pack("<f", 1.000003))[0]
    f32_b2 = struct.unpack("<f", struct.pack("<f", 1.000004))[0]
    next(r for r in tt_a.rows if r.key == f32_row_key).values[f32_fld] = f32_a
    next(r for r in tt_b.rows if r.key == f32_row_key).values[f32_fld] = (
        f32_b2 if mutate_f32_bits else f32_b1
    )
    _write_bytes(mod_a / "romfs" / "GameData" / "Terrain.bin", gb.write_bin(tbin_a))
    _write_bytes(mod_b / "romfs" / "GameData" / "Terrain.bin", gb.write_bin(tbin_b))

    # 3) MSBT: existing label conflict + same-label-diff-add conflict + del-vs-mod conflict
    van_msbt_zst = (van / "Msg" / "CNzh" / "Item.msbt.zst").read_bytes()
    van_m = mmm.parse_msbt_strict(van_msbt_zst, rel_path="Msg/CNzh/Item.msbt.zst", side_label="原版")
    lbl_mod = sorted(van_m.label_to_idx.keys())[0]
    lbl_del = sorted(van_m.label_to_idx.keys())[1]
    enc_utf16 = van_m.utf16

    def _enc_txt(s: str) -> bytes:
        return (s + "\x00").encode("utf-16-le" if enc_utf16 else "utf-8")

    ctrl_seq = (b"\x0e\x00\x01\x00\x02\x00\x00\x00" if enc_utf16 else b"\x0e\x01\x00\x00\x00\x00\x00")
    a_mod_blob = _enc_txt("A铁剑文本")
    if mutate_msbt_ctrl:
        b_mod_blob = "B铁剑".encode("utf-16-le" if enc_utf16 else "utf-8") + ctrl_seq + _enc_txt("")
    else:
        b_mod_blob = _enc_txt("B铁剑{0}")
    a_add_blob = _enc_txt("A新增文本")
    b_add_blob = _enc_txt("B新增文本")
    b_del_mod_blob = _enc_txt("B保留修改文本")

    z_lvl = 12 if recompress_only else 3
    a_msbt = _make_msbt_with_edits(
        van_msbt_zst,
        set_entries={lbl_mod: a_mod_blob},
        add_entries={"MID_P3E_ADD": a_add_blob},
        delete_labels={lbl_del},
        zstd_level=z_lvl,
    )
    b_msbt = _make_msbt_with_edits(
        van_msbt_zst,
        set_entries={lbl_mod: b_mod_blob, lbl_del: b_del_mod_blob},
        add_entries={"MID_P3E_ADD": b_add_blob},
        zstd_level=z_lvl,
    )
    _write_bytes(mod_a / "romfs" / "Msg" / "CNzh" / "Item.msbt.zst", a_msbt)
    _write_bytes(mod_b / "romfs" / "Msg" / "CNzh" / "Item.msbt.zst", b_msbt)

    # 4) Terrain: base visible cell conflict + out-of-view slot conflict + submap cell conflict (with extra attr!)
    van_t_raw = (van / "GameData" / "Terrains" / "M000.txt").read_bytes()
    t_obj_van = json.loads(van_t_raw.decode("utf-8"))
    t_obj_a = copy.deepcopy(t_obj_van)
    t_obj_b = copy.deepcopy(t_obj_van)
    # Visible cell (0, 0) unders
    t_obj_a["unders"][0] = "TID_森"
    t_obj_b["unders"][0] = "TID_無し"
    # Out-of-view slot (if fixed32, pick index outside visible width*height, e.g. last slot)
    # Give vanilla a non-empty baseline TID so A="" vs B="TID_無し" is a genuine 3-way conflict!
    oov_idx = len(t_obj_van["unders"]) - 1
    t_obj_van["unders"][oov_idx] = "TID_平地"
    _write_bytes(
        van / "GameData" / "Terrains" / "M000.txt",
        (json.dumps(t_obj_van, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
    )
    t_obj_a["unders"][oov_idx] = ""
    t_obj_b["unders"][oov_idx] = "TID_無し"
    # Submap cell conflict (add same submap on both sides, or modify first existing submap)
    sm_name = "P3E_Sub"
    sm_a = {
        "name": sm_name,
        "offsetX": 0,
        "offsetZ": 0,
        "sizeX": 4,
        "sizeZ": 4,
        "unders": [{"x": 1, "z": 1, "tid": "TID_森", "p3e_extra": 1}],
        "uppers": [],
    }
    sm_b = {
        "name": sm_name,
        "offsetX": 0,
        "offsetZ": 0,
        "sizeX": 4,
        "sizeZ": 4,
        "unders": [{"x": 1, "z": 1, "tid": "TID_平地", "p3e_extra": 1.0 if mutate_terrain_extra_type else 2}],
        "uppers": [],
    }
    t_obj_a.setdefault("submaps", []).append(sm_a)
    t_obj_b.setdefault("submaps", []).append(sm_b)

    if recompress_only:
        t_a_bytes = json.dumps(t_obj_a, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
        t_b_bytes = json.dumps(t_obj_b, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
    else:
        t_a_bytes = (json.dumps(t_obj_a, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        t_b_bytes = (json.dumps(t_obj_b, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    _write_bytes(mod_a / "romfs" / "GameData" / "Terrains" / "M000.txt", t_a_bytes)
    _write_bytes(mod_b / "romfs" / "GameData" / "Terrains" / "M000.txt", t_b_bytes)

    # 5) Face: FID_P3E_MOD modified differently (mip0 same, mip1 / comp_sel tunable),
    #          FID_P3E_DEL deleted in A & modified in B, FID_P3E_ADD added differently
    t_keep, t_mod, t_del = base_texs
    mip0_same = bytes([120, 120, 120, 255]) * (15 * 8)
    mip1_a = bytes([11, 22, 33, 255]) * (7 * 4)
    mip1_b = bytes([44, 55, 66, 255]) * (7 * 4)
    mip1_b_mut = bytes([99, 55, 66, 255]) * (7 * 4)

    fa_mod = _make_dual_mip_tex(small_arc.bntx, t_mod, "FID_P3E_MOD", mip0_same, mip1_a)
    fb_mod = _make_dual_mip_tex(
        small_arc.bntx,
        t_mod,
        "FID_P3E_MOD",
        mip0_same,
        mip1_b_mut if mutate_face_mip1 else mip1_b,
        comp_sel=0x03020100 if mutate_face_attr else None,
    )
    fb_del_mod = _make_dual_mip_tex(small_arc.bntx, t_del, "FID_P3E_DEL", mip0_same, mip1_b)
    fa_add = _make_dual_mip_tex(small_arc.bntx, t_keep, "FID_P3E_ADD", mip0_same, mip1_a)
    fb_add = _make_dual_mip_tex(small_arc.bntx, t_keep, "FID_P3E_ADD", mip0_same, mip1_b)

    fz_lvl = 10 if recompress_only else 1
    fa_arc = _build_small_face_arc_bytes(textures=[t_keep, fa_mod, fa_add], template=small_arc, zstd_level=fz_lvl)
    fb_arc = _build_small_face_arc_bytes(textures=[t_keep, fb_mod, fb_del_mod, fb_add], template=small_arc, zstd_level=fz_lvl)
    _write_bytes(mod_a / "romfs" / "Layout" / "Textures" / "Face0.arc.zst", fa_arc)
    _write_bytes(mod_b / "romfs" / "Layout" / "Textures" / "Face0.arc.zst", fb_arc)

    # 6) Plain resource (A-only auto)
    _write_bytes(mod_a / "romfs" / "UI" / "p3e_plain.txt", b"plain_resource_a")

    cids = {
        "bin_field_atk": mm.make_conflict_id("GameData/Item.bin", "アイテム", "", "key:IID_鉄の剣", "威力"),
        "bin_field_dur": mm.make_conflict_id("GameData/Item.bin", "アイテム", "", "key:IID_鉄の剣", "耐久"),
        "bin_field_f32": mm.make_conflict_id(
            "GameData/Terrain.bin", "地形属性", "", f"key:{f32_row_key}", f32_fld
        ),
        "bin_struct_row_add": mmbs.make_struct_conflict_id("GameData/Item.bin", "アイテム", "", "row", "IID_P3E_Add"),
        "bin_struct_row_del": mmbs.make_struct_conflict_id("GameData/Item.bin", "アイテム", "", "row", del_key),
        "bin_struct_grp_add": mmbs.make_struct_conflict_id("GameData/Job.bin", "支援効果", "P3E支援组", "group", "P3E支援组"),
        "msbt_mod": mmm.make_msbt_conflict_id("Msg/CNzh/Item.msbt.zst", lbl_mod),
        "msbt_add": mmm.make_msbt_conflict_id("Msg/CNzh/Item.msbt.zst", "MID_P3E_ADD"),
        "msbt_del": mmm.make_msbt_conflict_id("Msg/CNzh/Item.msbt.zst", lbl_del),
        "terrain_base": mmt.make_terrain_conflict_id("GameData/Terrains/M000.txt", "base", "cell:0,0", "unders"),
        "terrain_oov": mmt.make_terrain_conflict_id("GameData/Terrains/M000.txt", "base", f"slot:{oov_idx}", "unders"),
        "terrain_sub": mmt.make_terrain_conflict_id("GameData/Terrains/M000.txt", f"sub:{sm_name}", "cell:1,1", "unders"),
        "face_mod": mmf.make_face_conflict_id("Layout/Textures/Face0.arc.zst", mmf.TARGET_BNTX_ENTRY, "FID_P3E_MOD"),
        "face_del": mmf.make_face_conflict_id("Layout/Textures/Face0.arc.zst", mmf.TARGET_BNTX_ENTRY, "FID_P3E_DEL"),
        "face_add": mmf.make_face_conflict_id("Layout/Textures/Face0.arc.zst", mmf.TARGET_BNTX_ENTRY, "FID_P3E_ADD"),
    }
    return {
        "vanilla": van,
        "romfs": romfs,
        "mod_a": mod_a,
        "mod_b": mod_b,
        "cids": cids,
        "lbl_mod": lbl_mod,
        "lbl_del": lbl_del,
        "del_key": del_key,
        "small_arc": small_arc,
        "base_texs": base_texs,
    }


# ---------------------------------------------------------------------------
# Group 1: Real Local Item.bin Two-Round Main Acceptance Case
# ---------------------------------------------------------------------------

class TestGroup1MainAcceptanceCase(unittest.TestCase):
    def test_01_two_round_main_case_with_manual_control_and_readback(self) -> None:
        item_path = ROOT / "GameData" / "Item.bin"
        self.assertTrue(item_path.is_file(), "Requires real local GameData/Item.bin")

        # Verify vanilla baseline values & row count (1356)
        van_bf = gb.read_bin(item_path)
        van_tbl = van_bf.table("アイテム")
        assert van_tbl is not None
        self.assertEqual(len(van_tbl.rows), 1356)
        van_item_sha_before = _sha256_file(item_path)

        cid_iron_atk = mm.make_conflict_id("GameData/Item.bin", "アイテム", "", "key:IID_鉄の剣", "威力")
        cid_iron_dur = mm.make_conflict_id("GameData/Item.bin", "アイテム", "", "key:IID_鉄の剣", "耐久")
        cid_silv_atk = mm.make_conflict_id("GameData/Item.bin", "アイテム", "", "key:IID_銀の剣", "威力")
        cid_silv_dur = mm.make_conflict_id("GameData/Item.bin", "アイテム", "", "key:IID_銀の剣", "耐久")

        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            plans_dir = tdp / "plans"
            plans_dir.mkdir()

            # ---- Round 1 ----
            a1 = _make_item_mod(tdp / "a1", {"IID_鉄の剣": {"威力": 10, "耐久": 22}, "IID_銀の剣": {"威力": 19}})
            b1 = _make_item_mod(tdp / "b1", {"IID_鉄の剣": {"威力": 11, "耐久": 23}, "IID_銀の剣": {"威力": 21}})
            a1_dig_before = _dir_digests(a1)
            b1_dig_before = _dir_digests(b1)

            plan1 = mm.analyze_merge(ROOT, a1, b1)
            self.assertEqual((plan1.auto_count, plan1.conflict_count, plan1.blocker_count), (0, 3, 0))

            # Partial draft: choose ONLY IID_鉄の剣 威力 = A
            draft_path = plans_dir / "r1_draft.json"
            save_d = mmp.save_merge_plan_file(plan1, {cid_iron_atk: mm.CHOICE_A}, draft_path)
            self.assertEqual((save_d["conflict_count"], save_d["chosen_count"]), (3, 1))

            # Cross-instance reload of draft: 1 restored, 2 unselected (NOT added!)
            _ld_d, plan1_re, rep_d = mmp.load_and_analyze_merge_plan(draft_path, ROOT, a1, b1)
            self.assertEqual(rep_d.direction_result.status, mmp.DIRECTION_DIRECT)
            self.assertEqual(rep_d.restored_count, 1)
            self.assertEqual(rep_d.unselected_count, 2)
            self.assertEqual(rep_d.added_count, 0)
            self.assertEqual(rep_d.changed_count, 0)
            self.assertEqual(rep_d.obsolete_count, 0)
            self.assertEqual(rep_d.restored_choices, {cid_iron_atk: mm.CHOICE_A})
            self.assertFalse(plan1_re.can_export(rep_d.restored_choices))

            # Complete all 3 choices and save as complete Round 1 plan
            choices_r1 = dict(rep_d.restored_choices)
            choices_r1[cid_iron_dur] = mm.CHOICE_B
            choices_r1[cid_silv_atk] = mm.CHOICE_BASE
            full_r1_path = plans_dir / "r1_full.json"
            mmp.save_merge_plan_file(plan1_re, choices_r1, full_r1_path)

            # Reload complete plan -> restores all 3
            _ld_f, plan1_final, rep_f = mmp.load_and_analyze_merge_plan(full_r1_path, ROOT, a1, b1)
            self.assertEqual(rep_f.restored_count, 3)
            self.assertEqual(rep_f.unresolved_count(), 0)
            self.assertEqual(rep_f.restored_choices, choices_r1)
            self.assertTrue(plan1_final.can_export(rep_f.restored_choices))

            # Export Round 1 via restored plan AND via fresh manual control
            out_r1_plan = tdp / "out_r1_plan"
            out_r1_manual = tdp / "out_r1_manual"
            res_r1_plan = mm.export_merge(plan1_final, rep_f.restored_choices, out_r1_plan)
            res_r1_manual = mm.export_merge(mm.analyze_merge(ROOT, a1, b1), choices_r1, out_r1_manual)

            bf_r1 = gb.read_bin(out_r1_plan / "romfs" / "GameData" / "Item.bin")
            bf_r1_ctrl = gb.read_bin(out_r1_manual / "romfs" / "GameData" / "Item.bin")
            t_r1 = bf_r1.table("アイテム")
            assert t_r1 is not None
            iron1 = next(r for r in t_r1.rows if r.key == "IID_鉄の剣")
            silv1 = next(r for r in t_r1.rows if r.key == "IID_銀の剣")
            self.assertEqual((iron1.values["威力"], iron1.values["耐久"]), (10, 23))
            self.assertEqual((silv1.values["威力"], silv1.values["耐久"]), (18, 20))
            self.assertTrue(mmbs.bins_structurally_equal_exact(bf_r1, bf_r1_ctrl))
            self.assertEqual(sorted(_dir_digests(out_r1_plan).keys()), sorted(_dir_digests(out_r1_manual).keys()))
            self.assertEqual(res_r1_plan["reverted_paths"], res_r1_manual["reverted_paths"])
            self.assertEqual(res_r1_plan["warnings"], res_r1_manual["warnings"])

            # ---- Round 2 ----
            a2 = _make_item_mod(tdp / "a2", {"IID_鉄の剣": {"威力": 10, "耐久": 22}, "IID_銀の剣": {"威力": 19, "耐久": 25}})
            b2 = _make_item_mod(tdp / "b2", {"IID_鉄の剣": {"威力": 11, "耐久": 24}, "IID_銀の剣": {"威力": 18, "耐久": 27}})
            a2_dig_before = _dir_digests(a2)
            b2_dig_before = _dir_digests(b2)

            # Auto direction MUST be unknown (both Item.bin digests changed) and restore 0
            ld_r2, plan2, rep_r2_auto = mmp.load_and_analyze_merge_plan(
                full_r1_path, ROOT, a2, b2, direction=mmp.DIRECTION_AUTO
            )
            self.assertEqual(rep_r2_auto.direction_result.status, "unknown")
            self.assertTrue(rep_r2_auto.direction_result.requires_confirmation)
            self.assertEqual(rep_r2_auto.restored_count, 0)
            self.assertEqual(rep_r2_auto.restored_choices, {})

            # Explicit direct confirmation: A->A, B->B
            rep_r2 = mmp.match_merge_plan(ld_r2, plan2, direction=mmp.DIRECTION_DIRECT)
            self.assertEqual(rep_r2.saved_conflict_count, 3)
            self.assertEqual(rep_r2.saved_chosen_count, 3)
            self.assertEqual(rep_r2.restored_count, 1)
            self.assertEqual(rep_r2.changed_count, 1)
            self.assertEqual(rep_r2.unselected_count, 0)
            self.assertEqual(rep_r2.obsolete_count, 1)
            self.assertEqual(rep_r2.added_count, 1)
            self.assertEqual(rep_r2.current_auto_count, 1)
            self.assertEqual(rep_r2.current_conflict_count, 3)
            self.assertEqual(rep_r2.unresolved_count(), 2)
            self.assertEqual(rep_r2.current_blocker_count, 0)
            self.assertEqual(rep_r2.restored_choices, {cid_iron_atk: mm.CHOICE_A})
            self.assertNotIn(cid_silv_atk, rep_r2.restored_choices)
            # Check changed item details (historical B, diff side B)
            ch_entry = rep_r2.entry_by_conflict_id()[cid_iron_dur]
            self.assertEqual(ch_entry.status, mmp.REUSE_CHANGED)
            self.assertEqual(ch_entry.historical_choice, mm.CHOICE_B)
            self.assertEqual(ch_entry.diff_sides, ("B",))
            # Check obsolete item details (historical BASE, now auto A)
            self.assertEqual(len(rep_r2.obsolete_entries), 1)
            self.assertEqual(rep_r2.obsolete_entries[0].conflict_id, cid_silv_atk)
            self.assertEqual(rep_r2.obsolete_entries[0].historical_choice, mm.CHOICE_BASE)
            self.assertIn("自动合并", rep_r2.obsolete_entries[0].reason)

            # Unresolved conflicts MUST block export
            self.assertFalse(plan2.can_export(rep_r2.restored_choices))
            with self.assertRaises(mm.MergeConflictUnresolvedError):
                mm.export_merge(plan2, rep_r2.restored_choices, tdp / "out_r2_blocked")

            # Confirm iron durability = B, silver durability = BASE, export & readback
            choices_r2 = dict(rep_r2.restored_choices)
            choices_r2[cid_iron_dur] = mm.CHOICE_B
            choices_r2[cid_silv_dur] = mm.CHOICE_BASE

            out_r2_plan = tdp / "out_r2_plan"
            out_r2_manual = tdp / "out_r2_manual"
            res_r2_plan = mm.export_merge(plan2, choices_r2, out_r2_plan)
            res_r2_manual = mm.export_merge(mm.analyze_merge(ROOT, a2, b2), choices_r2, out_r2_manual)

            bf_r2 = gb.read_bin(out_r2_plan / "romfs" / "GameData" / "Item.bin")
            bf_r2_ctrl = gb.read_bin(out_r2_manual / "romfs" / "GameData" / "Item.bin")
            t_r2 = bf_r2.table("アイテム")
            assert t_r2 is not None
            iron2 = next(r for r in t_r2.rows if r.key == "IID_鉄の剣")
            silv2 = next(r for r in t_r2.rows if r.key == "IID_銀の剣")
            self.assertEqual((iron2.values["威力"], iron2.values["耐久"]), (10, 24))
            self.assertEqual((silv2.values["威力"], silv2.values["耐久"]), (19, 20))
            self.assertTrue(mmbs.bins_structurally_equal_exact(bf_r2, bf_r2_ctrl))
            self.assertEqual(sorted(_dir_digests(out_r2_plan).keys()), sorted(_dir_digests(out_r2_manual).keys()))
            self.assertEqual(res_r2_plan["reverted_paths"], res_r2_manual["reverted_paths"])
            self.assertEqual(res_r2_plan["warnings"], res_r2_manual["warnings"])

            # Re-save Round 2 plan, reload -> restores current 3 items, obsolete does NOT resurrect!
            full_r2_path = plans_dir / "r2_full.json"
            mmp.save_merge_plan_file(plan2, choices_r2, full_r2_path)
            ld_r2_re, _p2_re, rep_r2_re = mmp.load_and_analyze_merge_plan(full_r2_path, ROOT, a2, b2)
            self.assertEqual(ld_r2_re.conflict_count, 3)
            self.assertNotIn((mmp.CONFLICT_KIND_BIN_FIELD, cid_silv_atk), ld_r2_re.conflict_map)
            self.assertEqual(rep_r2_re.restored_count, 3)
            self.assertEqual(rep_r2_re.obsolete_count, 0)
            self.assertEqual(rep_r2_re.restored_choices, choices_r2)

            # Input immutability check across entire run
            self.assertEqual(_sha256_file(item_path), van_item_sha_before)
            self.assertEqual(_dir_digests(a1), a1_dig_before)
            self.assertEqual(_dir_digests(b1), b1_dig_before)
            self.assertEqual(_dir_digests(a2), a2_dig_before)
            self.assertEqual(_dir_digests(b2), b2_dig_before)


# ---------------------------------------------------------------------------
# Group 2: Mixed Types & Semantic Fingerprint Precision
# ---------------------------------------------------------------------------

class TestGroup2MixedTypesAndSemanticFingerprints(unittest.TestCase):
    def test_01_mixed_batch_exact_restore_drop_delete_and_compression_invariance(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            ws1 = _build_mixed_batch_workspace(tdp / "ws1", round_num=1)
            van, romfs, mod_a, mod_b = ws1["vanilla"], ws1["romfs"], ws1["mod_a"], ws1["mod_b"]
            cids: dict[str, str | None] = ws1["cids"]  # type: ignore[assignment]

            plan1 = mm.analyze_merge(van, mod_a, mod_b, romfs_root=romfs)  # type: ignore[arg-type]
            self.assertEqual(plan1.blocker_count, 0, f"Unexpected blockers: {[b.reason for b in plan1.blockers]}")
            for k, cid in cids.items():
                if cid is not None:
                    self.assertIn(cid, plan1.conflicts, f"Missing expected conflict {k}: {cid}")

            # Include BASE drop-add AND deletion choices across all types!
            choices: dict[str, str] = {}
            for cid in plan1.conflicts:
                choices[cid] = mm.CHOICE_A
            choices[cids["bin_struct_row_add"]] = mm.CHOICE_BASE  # drop added row
            choices[cids["bin_struct_row_del"]] = mm.CHOICE_A     # delete row (A deleted)
            choices[cids["bin_struct_grp_add"]] = mm.CHOICE_BASE  # drop added group
            choices[cids["msbt_add"]] = mm.CHOICE_BASE            # drop added MSBT label
            choices[cids["msbt_del"]] = mm.CHOICE_A               # delete MSBT label
            choices[cids["terrain_sub"]] = mm.CHOICE_BASE         # drop added submap override
            choices[cids["face_add"]] = mm.CHOICE_BASE            # drop added face texture
            choices[cids["face_del"]] = mm.CHOICE_A               # delete face texture

            plan_path = tdp / "mixed_plan.json"
            mmp.save_merge_plan_file(plan1, choices, plan_path, romfs_root=romfs)  # type: ignore[arg-type]

            # Exact reload -> restores EVERY single conflict cleanly
            _ld, plan1_re, rep_exact = mmp.load_and_analyze_merge_plan(
                plan_path, van, mod_a, mod_b, romfs_root=romfs  # type: ignore[arg-type]
            )
            self.assertEqual(rep_exact.direction_result.status, mmp.DIRECTION_DIRECT)
            self.assertEqual(rep_exact.restored_count, len(plan1.conflicts))
            self.assertEqual(rep_exact.changed_count, 0)
            self.assertEqual(rep_exact.obsolete_count, 0)
            self.assertEqual(rep_exact.restored_choices, choices)

            # Export and verify BASE drops, deletions, and plain resource on disk!
            out_dir = tdp / "mixed_out"
            res = mm.export_merge(plan1_re, rep_exact.restored_choices, out_dir, romfs_root=romfs)  # type: ignore[arg-type]
            self.assertGreater(res["written_count"], 0)
            out_item = gb.read_bin(out_dir / "romfs" / "GameData" / "Item.bin").table("アイテム")
            assert out_item is not None
            item_keys = {r.key for r in out_item.rows}
            self.assertNotIn("IID_P3E_Add", item_keys)
            self.assertNotIn(ws1["del_key"], item_keys)
            # Job.bin had ONLY the added group P3E支援组, which was dropped via BASE -> reverted & omitted!
            self.assertIn("GameData/Job.bin", res["reverted_paths"])
            self.assertFalse((out_dir / "romfs" / "GameData" / "Job.bin").exists())
            out_msbt = mmm.parse_msbt_strict(
                (out_dir / "romfs" / "Msg" / "CNzh" / "Item.msbt.zst").read_bytes(),
                rel_path="Msg/CNzh/Item.msbt.zst",
                side_label="out",
            )
            self.assertNotIn("MID_P3E_ADD", out_msbt.label_to_idx)
            self.assertNotIn(ws1["lbl_del"], out_msbt.label_to_idx)
            out_face = mmf.parse_face_arc_strict(
                (out_dir / "romfs" / "Layout" / "Textures" / "Face0.arc.zst").read_bytes(),
                rel_path="Layout/Textures/Face0.arc.zst",
                side_label="out",
            )
            self.assertNotIn("FID_P3E_ADD", out_face.bntx.texture_by_name)
            self.assertNotIn("FID_P3E_DEL", out_face.bntx.texture_by_name)
            self.assertEqual((out_dir / "romfs" / "UI" / "p3e_plain.txt").read_bytes(), b"plain_resource_a")

            # Compression / JSON layout / BIN idx-shift / sibling-field invariance!
            ws_recomp = _build_mixed_batch_workspace(
                tdp / "ws_recomp", round_num=2, recompress_only=True, shift_bin_idx=True
            )
            ld_rc, plan_rc, _ = mmp.load_and_analyze_merge_plan(
                plan_path, ws_recomp["vanilla"], ws_recomp["mod_a"], ws_recomp["mod_b"], romfs_root=ws_recomp["romfs"]  # type: ignore[arg-type]
            )
            rep_rc = mmp.match_merge_plan(ld_rc, plan_rc, direction=mmp.DIRECTION_DIRECT)
            self.assertEqual(rep_rc.restored_count, len(plan1.conflicts))
            self.assertEqual(rep_rc.changed_count, 0)

    def test_02_subtle_semantic_changes_and_face_without_decoders(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            ws1 = _build_mixed_batch_workspace(tdp / "ws_base", round_num=1)
            plan1 = mm.analyze_merge(ws1["vanilla"], ws1["mod_a"], ws1["mod_b"], romfs_root=ws1["romfs"])  # type: ignore[arg-type]
            cids: dict[str, str | None] = ws1["cids"]  # type: ignore[assignment]
            choices = {cid: mm.CHOICE_A for cid in plan1.conflicts}
            # Deliberately choose BASE on bin_field_atk to prove unchosen side edit invalidates BASE too!
            choices[cids["bin_field_atk"]] = mm.CHOICE_BASE
            plan_path = tdp / "base_plan.json"
            mmp.save_merge_plan_file(plan1, choices, plan_path, romfs_root=ws1["romfs"])  # type: ignore[arg-type]

            # 1) Unchosen side edit (B changes 威力 11->12 even though BASE was chosen!),
            #    stage metadata-only change on whole group, f32 bit change (same display "1"),
            #    MSBT control code change, Terrain submap extra attr int->Decimal change,
            #    Face mip1-only change (mip0 identical!)
            ws_mut = _build_mixed_batch_workspace(
                tdp / "ws_mut",
                round_num=2,
                mutate_unchosen_side=True,
                mutate_stage_meta=True,
                mutate_face_mip1=True,
                mutate_f32_bits=True,
                mutate_terrain_extra_type=True,
                mutate_msbt_ctrl=True,
            )
            ld_m, plan_m, _ = mmp.load_and_analyze_merge_plan(
                plan_path, ws_mut["vanilla"], ws_mut["mod_a"], ws_mut["mod_b"], romfs_root=ws_mut["romfs"]  # type: ignore[arg-type]
            )
            rep_m = mmp.match_merge_plan(ld_m, plan_m, direction=mmp.DIRECTION_DIRECT)
            entries_m = rep_m.entry_by_conflict_id()

            for expected_changed in (
                "bin_field_atk",
                "bin_struct_grp_add",
                "msbt_mod",
                "terrain_sub",
                "face_mod",
            ):
                cid = cids[expected_changed]
                assert cid is not None
                self.assertEqual(entries_m[cid].status, mmp.REUSE_CHANGED, f"{expected_changed} must require confirm")
                self.assertNotIn(cid, rep_m.restored_choices)
                self.assertEqual(entries_m[cid].diff_sides, ("B",))
            if cids["bin_field_f32"] is not None:
                cid_f32 = cids["bin_field_f32"]
                # Confirm display formatting is indeed identical ("1") while raw f32 bits differ!
                self.assertEqual(
                    mm.format_value_short(plan1.conflicts[cid_f32].b_val),
                    mm.format_value_short(plan_m.conflicts[cid_f32].b_val),
                )
                self.assertEqual(entries_m[cid_f32].status, mmp.REUSE_CHANGED)

            # Unchanged conflicts in the same batch MUST still restore!
            for expected_restored in ("bin_field_dur", "bin_struct_row_add", "terrain_base", "terrain_oov", "face_add"):
                cid = cids[expected_restored]
                assert cid is not None
                self.assertEqual(entries_m[cid].status, mmp.REUSE_RESTORED, f"{expected_restored} should restore")

            # 2) Face comp_sel attribute-only change + Face comparison with decoding libs DISABLED!
            ws_attr = _build_mixed_batch_workspace(tdp / "ws_attr", round_num=3, mutate_face_attr=True)
            with mock.patch("mod_merge_face.can_decode_face_textures", return_value=False):
                ld_a, plan_a, _ = mmp.load_and_analyze_merge_plan(
                    plan_path, ws_attr["vanilla"], ws_attr["mod_a"], ws_attr["mod_b"], romfs_root=ws_attr["romfs"]  # type: ignore[arg-type]
                )
                rep_a = mmp.match_merge_plan(ld_a, plan_a, direction=mmp.DIRECTION_DIRECT)
            self.assertEqual(rep_a.entry_by_conflict_id()[cids["face_mod"]].status, mmp.REUSE_CHANGED)
            self.assertEqual(rep_a.entry_by_conflict_id()[cids["face_add"]].status, mmp.REUSE_RESTORED)

            # 3) Terrain localization display change MUST NOT invalidate terrain fingerprint!
            with mock.patch.object(mm.MergeNameResolver, "resolve_terrain_zh", return_value="完全不同的中文译名"):
                _ld_zh, _p_zh, rep_zh = mmp.load_and_analyze_merge_plan(
                    plan_path, ws1["vanilla"], ws1["mod_a"], ws1["mod_b"], romfs_root=ws1["romfs"]  # type: ignore[arg-type]
                )
            self.assertEqual(rep_zh.restored_count, len(plan1.conflicts))
            self.assertEqual(rep_zh.changed_count, 0)

    def test_03_bin_field_type_bool_int_array_order_and_empty_vs_tid_nashi(self) -> None:
        # Unit-level precision assertions on canonical semantic fingerprints
        fp_bool = mmp.compute_bin_field_semantic_fp(
            "GameData/Item.bin", "アイテム", "", "key:K1", "F", field_type="bool", base_val=False, a_val=True, b_val=False
        )
        fp_int = mmp.compute_bin_field_semantic_fp(
            "GameData/Item.bin", "アイテム", "", "key:K1", "F", field_type="bool", base_val=0, a_val=1, b_val=0
        )
        self.assertNotEqual(fp_bool["a"], fp_int["a"])
        self.assertNotEqual(fp_bool["base"], fp_int["base"])

        # Exact IEEE-754 f32 1-ULP and signed-zero bit distinction
        f_ulp1 = struct.unpack("<f", struct.pack("<I", 0x3F800001))[0]
        f_ulp2 = struct.unpack("<f", struct.pack("<I", 0x3F800002))[0]
        fp_f1 = mmp.compute_bin_field_semantic_fp(
            "GameData/Terrain.bin", "地形属性", "", "key:TID_壁", "高さ", field_type="f32",
            base_val=0.0, a_val=f_ulp1, b_val=1.0
        )
        fp_f2 = mmp.compute_bin_field_semantic_fp(
            "GameData/Terrain.bin", "地形属性", "", "key:TID_壁", "高さ", field_type="f32",
            base_val=-0.0, a_val=f_ulp2, b_val=1.0
        )
        self.assertNotEqual(fp_f1["a"], fp_f2["a"])
        self.assertNotEqual(fp_f1["base"], fp_f2["base"])

        fp_arr1 = mmp.compute_bin_field_semantic_fp(
            "GameData/Item.bin", "アイテム", "", "key:K1", "所持スキル", field_type="str[]",
            base_val=[], a_val=["SID_A", "SID_B"], b_val=["SID_C"]
        )
        fp_arr2 = mmp.compute_bin_field_semantic_fp(
            "GameData/Item.bin", "アイテム", "", "key:K1", "所持スキル", field_type="str[]",
            base_val=[], a_val=["SID_B", "SID_A"], b_val=["SID_C"]
        )
        self.assertNotEqual(fp_arr1["a"], fp_arr2["a"])

        # Terrain "" vs "TID_無し" vs absent vs deleted
        fp_t_empty = mmp.compute_terrain_semantic_fp(
            "GameData/Terrains/M000.txt",
            {
                "kind": "submap", "scope_group_key": "sub:S", "layer": "unders", "row_id": "cell:0,0",
                "layout": "fixed32", "width": 8, "height": 8, "stride": 32, "submap_bounds": (0, 0, 4, 4),
                "base_absent": False, "base_rec": {"x": 0, "z": 0, "tid": "TID_平地"},
                "a_rec": {"x": 0, "z": 0, "tid": ""}, "b_rec": None,
            },
        )
        fp_t_nashi = mmp.compute_terrain_semantic_fp(
            "GameData/Terrains/M000.txt",
            {
                "kind": "submap", "scope_group_key": "sub:S", "layer": "unders", "row_id": "cell:0,0",
                "layout": "fixed32", "width": 8, "height": 8, "stride": 32, "submap_bounds": (0, 0, 4, 4),
                "base_absent": False, "base_rec": {"x": 0, "z": 0, "tid": "TID_平地"},
                "a_rec": {"x": 0, "z": 0, "tid": "TID_無し"}, "b_rec": None,
            },
        )
        self.assertNotEqual(fp_t_empty["a"], fp_t_nashi["a"])
        self.assertNotEqual(fp_t_empty["a"], fp_t_empty["b"])  # "" vs deleted!


# ---------------------------------------------------------------------------
# Group 3: Source Direction, Relocation, Baseline Change, Positional Identity & Determinism
# ---------------------------------------------------------------------------

class TestGroup3DirectionIdentityAndDeterminism(unittest.TestCase):
    def test_01_swap_relocate_same_dirname_ambiguity_partial_baseline_and_inspect_only(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            ws = _build_mixed_batch_workspace(tdp / "orig", round_num=1)
            van: Path = ws["vanilla"]  # type: ignore[assignment]
            romfs: Path = ws["romfs"]  # type: ignore[assignment]
            mod_a: Path = ws["mod_a"]  # type: ignore[assignment]
            mod_b: Path = ws["mod_b"]  # type: ignore[assignment]
            cids: dict[str, str | None] = ws["cids"]  # type: ignore[assignment]

            plan1 = mm.analyze_merge(van, mod_a, mod_b, romfs_root=romfs)
            choices1 = {
                cid: (mm.CHOICE_BASE if i % 3 == 0 else (mm.CHOICE_A if i % 3 == 1 else mm.CHOICE_B))
                for i, cid in enumerate(sorted(plan1.conflicts))
            }
            plan_path = tdp / "plan.json"
            mmp.save_merge_plan_file(plan1, choices1, plan_path, romfs_root=romfs)

            # 1) Complete A/B swap -> auto-detected "swapped", restores ALL with A<->B flipped & BASE preserved!
            _ld_sw, plan_sw, rep_sw = mmp.load_and_analyze_merge_plan(
                plan_path, van, mod_b, mod_a, romfs_root=romfs
            )
            self.assertEqual(rep_sw.direction_result.status, mmp.DIRECTION_SWAPPED)
            self.assertFalse(rep_sw.direction_result.requires_confirmation)
            self.assertEqual(rep_sw.applied_direction, mmp.DIRECTION_SWAPPED)
            self.assertEqual(rep_sw.restored_count, len(plan1.conflicts))
            self.assertEqual(rep_sw.changed_count, 0)
            for cid, old_ch in choices1.items():
                expected = mm.CHOICE_B if old_ch == mm.CHOICE_A else (mm.CHOICE_A if old_ch == mm.CHOICE_B else mm.CHOICE_BASE)
                self.assertEqual(rep_sw.restored_choices[cid], expected)

            # 2) Relocated to completely new directories with different folder names -> auto-detected "direct"!
            reloc_a = tdp / "moved_elsewhere" / "renamed_alpha"
            reloc_b = tdp / "another_place" / "renamed_beta"
            shutil.copytree(mod_a, reloc_a)
            shutil.copytree(mod_b, reloc_b)
            _ld_rel, _p_rel, rep_rel = mmp.load_and_analyze_merge_plan(
                plan_path, van, reloc_a, reloc_b, romfs_root=romfs
            )
            self.assertEqual(rep_rel.direction_result.status, mmp.DIRECTION_DIRECT)
            self.assertEqual(rep_rel.restored_count, len(plan1.conflicts))
            self.assertEqual(rep_rel.restored_choices, choices1)

            # 3) Same folder names with modified content -> MUST NOT guess from folder names!
            same_name_root = tdp / "same_names"
            sn_a = same_name_root / mod_a.name
            sn_b = same_name_root / mod_b.name
            shutil.copytree(mod_a, sn_a)
            shutil.copytree(mod_b, sn_b)
            _write_bytes(sn_b / "romfs" / "UI" / "extra_v2.txt", b"v2_change")
            ld_sn, p_sn, rep_sn_auto = mmp.load_and_analyze_merge_plan(
                plan_path, van, sn_a, sn_b, romfs_root=romfs, direction=mmp.DIRECTION_AUTO
            )
            self.assertEqual(rep_sn_auto.direction_result.status, "unknown")
            self.assertTrue(rep_sn_auto.direction_result.requires_confirmation)
            self.assertEqual(rep_sn_auto.restored_choices, {})

            # 4) Inspect-only mode -> restores ZERO choices even when direction is direct!
            rep_insp = mmp.match_merge_plan(ld_sn, p_sn, direction=mmp.DIRECTION_INSPECT_ONLY)
            self.assertTrue(rep_insp.inspect_only)
            self.assertEqual(rep_insp.restored_count, 0)
            self.assertEqual(rep_insp.restored_choices, {})

            # 5) Partial vanilla baseline change: modify ONLY IID_鉄の剣 威力 base value (9 -> 8) in a copied vanilla
            van_partial = tdp / "van_partial"
            shutil.copytree(van, van_partial)
            vp_bf = gb.read_bin(van_partial / "GameData" / "Item.bin")
            vp_t = vp_bf.table("アイテム")
            assert vp_t is not None
            next(r for r in vp_t.rows if r.key == "IID_鉄の剣").values["威力"] = 8
            _write_bytes(van_partial / "GameData" / "Item.bin", gb.write_bin(vp_bf))
            _ld_vp, _p_vp, rep_vp = mmp.load_and_analyze_merge_plan(
                plan_path, van_partial, mod_a, mod_b, romfs_root=romfs
            )
            self.assertEqual(rep_vp.direction_result.vanilla_status, "partial_change")
            self.assertEqual(rep_vp.entry_by_conflict_id()[cids["bin_field_atk"]].status, mmp.REUSE_CHANGED)
            self.assertEqual(rep_vp.entry_by_conflict_id()[cids["bin_field_atk"]].diff_sides, ("BASE",))
            # Unrelated conflicts in the same file MUST still restore!
            self.assertEqual(rep_vp.entry_by_conflict_id()[cids["bin_field_dur"]].status, mmp.REUSE_RESTORED)

            # 6) Source ambiguity (identical A == B manifests)
            amb_a = tdp / "amb_a"
            amb_b = tdp / "amb_b"
            shutil.copytree(mod_a, amb_a)
            shutil.copytree(mod_a, amb_b)
            p_amb = mm.analyze_merge(van, amb_a, amb_b, romfs_root=romfs)
            amb_plan_p = tdp / "amb_plan.json"
            mmp.save_merge_plan_file(p_amb, {}, amb_plan_p, romfs_root=romfs)
            _ld_amb, _p_amb2, rep_amb = mmp.load_and_analyze_merge_plan(
                amb_plan_p, van, amb_a, amb_b, romfs_root=romfs
            )
            self.assertEqual(rep_amb.direction_result.status, "ambiguous")
            self.assertTrue(rep_amb.direction_result.requires_confirmation)

    def test_02_unreliable_positional_identities_never_auto_restore(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            a1 = _make_item_mod(tdp / "a1", {"IID_鉄の剣": {"威力": 10}})
            b1 = _make_item_mod(tdp / "b1", {"IID_鉄の剣": {"威力": 11}})
            plan1 = mm.analyze_merge(ROOT, a1, b1)
            plan2 = mm.analyze_merge(ROOT, a1, b1)

            # Inject synthetic positional idx:0 conflict AND shop_er with changed item anchor
            cid_pos = mm.make_conflict_id("GameData/Item.bin", "アイテム", "", "idx:0", "威力")
            sfp_pos = mmp.compute_bin_field_semantic_fp(
                "GameData/Item.bin", "アイテム", "", "idx:0", "威力",
                field_type="u8", base_val=9, a_val=10, b_val=11,
                identity_anchor={"kind": "positional", "reliable": False},
            )
            self.assertFalse(sfp_pos["identity_reliable"])

            cid_shop = mm.make_conflict_id("GameData/Shop.bin", "店", "Weapon", "shop_er:12", "価格")
            sfp_shop_v1 = mmp.compute_bin_field_semantic_fp(
                "GameData/Shop.bin", "店", "Weapon", "shop_er:12", "価格",
                field_type="u32", base_val=500, a_val=400, b_val=450,
                identity_anchor={
                    "kind": "shop_er", "excel_row": 12,
                    "base_key": "", "base_item": "IID_鉄の剣",
                    "a_key": "", "a_item": "IID_鉄の剣",
                    "b_key": "", "b_item": "IID_鉄の剣",
                    "reliable": True,
                },
            )
            sfp_shop_v2 = mmp.compute_bin_field_semantic_fp(
                "GameData/Shop.bin", "店", "Weapon", "shop_er:12", "価格",
                field_type="u32", base_val=500, a_val=400, b_val=450,
                identity_anchor={
                    "kind": "shop_er", "excel_row": 12,
                    "base_key": "", "base_item": "IID_銀の剣",  # anchor item changed!
                    "a_key": "", "a_item": "IID_銀の剣",
                    "b_key": "", "b_item": "IID_銀の剣",
                    "reliable": True,
                },
            )
            self.assertTrue(sfp_shop_v1["identity_reliable"])
            self.assertNotEqual(sfp_shop_v1["base"], sfp_shop_v2["base"])

            for p, s_shop in ((plan1, sfp_shop_v1), (plan2, sfp_shop_v2)):
                p.conflicts[cid_pos] = mm.MergeItem(
                    item_id=cid_pos, kind="conflict", rel_path="GameData/Item.bin",
                    table="アイテム", group="", row_id="idx:0", row_key="#0", row_display="#0",
                    field="威力", field_display="威力", base_val=9, a_val=10, b_val=11,
                    auto_result=None, status="conflict", status_label="待解决冲突",
                    conflict_id=cid_pos, semantic_fp=sfp_pos,
                )
                p.conflicts[cid_shop] = mm.MergeItem(
                    item_id=cid_shop, kind="conflict", rel_path="GameData/Shop.bin",
                    table="店", group="Weapon", row_id="shop_er:12", row_key="excel_row=12", row_display="excel_row=12",
                    field="価格", field_display="价格", base_val=500, a_val=400, b_val=450,
                    auto_result=None, status="conflict", status_label="待解决冲突",
                    conflict_id=cid_shop, semantic_fp=s_shop,
                )

            plan_bytes = mmp.serialize_merge_plan(
                plan1, {cid_pos: mm.CHOICE_A, cid_shop: mm.CHOICE_B}
            )
            loaded = mmp.parse_merge_plan_bytes(plan_bytes)
            rep = mmp.match_merge_plan(loaded, plan2, direction=mmp.DIRECTION_DIRECT)
            entries = rep.entry_by_conflict_id()
            # Positional idx:0 MUST NEVER auto-restore even with identical values!
            self.assertEqual(entries[cid_pos].status, mmp.REUSE_CHANGED)
            self.assertEqual(entries[cid_pos].diff_sides, ("identity",))
            self.assertNotIn(cid_pos, rep.restored_choices)
            # shop_er whose item anchor changed MUST NOT auto-restore!
            self.assertEqual(entries[cid_shop].status, mmp.REUSE_CHANGED)
            self.assertNotIn(cid_shop, rep.restored_choices)

    def test_03_cross_process_determinism_different_hash_seeds(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            a1 = _make_item_mod(tdp / "a1", {"IID_鉄の剣": {"威力": 10, "耐久": 22}})
            b1 = _make_item_mod(tdp / "b1", {"IID_鉄の剣": {"威力": 11, "耐久": 23}})
            script = (
                "import sys; from pathlib import Path; "
                "import mod_merge as mm, mod_merge_plan as mmp; "
                "p = mm.analyze_merge(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])); "
                "ch = {cid: 'A' for cid in sorted(p.conflicts)}; "
                "b = mmp.serialize_merge_plan(p, ch, saved_at='2026-01-01T00:00:00Z'); "
                "sys.stdout.buffer.write(b)"
            )
            outs = []
            for seed in ("1", "987654321"):
                env = dict(os.environ, PYTHONHASHSEED=seed)
                cp = subprocess.run(
                    [sys.executable, "-c", script, str(ROOT), str(a1), str(b1)],
                    cwd=str(ROOT),
                    env=env,
                    capture_output=True,
                    check=True,
                )
                outs.append(cp.stdout)
            self.assertEqual(outs[0], outs[1])


# ---------------------------------------------------------------------------
# Group 4: Post-Restore Remap, Reference Integrity, Drift, Blockers & Cancellation
# ---------------------------------------------------------------------------

class TestGroup4IntegrityDriftBlockersAndCancel(unittest.TestCase):
    def test_01_person_serial_remap_and_dangling_reference_block_then_retry(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            van = _make_minimal_vanilla(
                tdp / "van",
                bins=("Item.bin", "Job.bin", "Person.bin", "Reliance.bin", "Skill.bin"),
                msbts=(),
                terrains=(),
            )
            # Create Person.bin with two newly added characters colliding on serial slot AND
            # a structural row conflict on PID_P3E_Hero where choice A references a skill later removed!
            p_van = gb.read_bin(van / "GameData" / "Person.bin")
            pt_van = p_van.table("個人")
            assert pt_van is not None
            template_row = next(r for r in pt_van.rows if r.key and int(r.values.get("通し番号", 0) or 0) > 0)
            used_serials = {int(r.values.get("通し番号", 0) or 0) for r in pt_van.rows}
            free_slot = next(s for s in range(1, 2000) if s not in used_serials)

            sk_van = gb.read_bin(van / "GameData" / "Skill.bin")
            sk_t = sk_van.table("スキル")
            assert sk_t is not None
            valid_sid = next(r.key for r in sk_t.rows if r.key and r.key.startswith("SID_"))
            custom_sid = "SID_P3E_TempSkill"
            sk_custom = copy.deepcopy(next(r for r in sk_t.rows if r.key == valid_sid))
            sk_custom.key = custom_sid
            sk_t.rows.append(sk_custom)
            _write_bytes(van / "GameData" / "Skill.bin", gb.write_bin(sk_van))

            p_a = copy.deepcopy(p_van)
            p_b = copy.deepcopy(p_van)
            pt_a, pt_b = p_a.table("個人"), p_b.table("個人")
            assert pt_a is not None and pt_b is not None

            # A adds PID_P3E_A_Only at free_slot; B adds PID_P3E_B_Only at SAME free_slot -> triggers dynamic remap!
            r_ao = copy.deepcopy(template_row)
            r_ao.key = "PID_P3E_A_Only"
            r_ao.values["通し番号"] = free_slot
            r_ao.values["強制スキル"] = [valid_sid]
            r_bo = copy.deepcopy(template_row)
            r_bo.key = "PID_P3E_B_Only"
            r_bo.values["通し番号"] = free_slot
            r_bo.values["強制スキル"] = [valid_sid]

            # Both add PID_P3E_Conflict (A uses custom_sid, B uses valid_sid)
            r_ca = copy.deepcopy(template_row)
            r_ca.key = "PID_P3E_Conflict"
            r_ca.values["通し番号"] = free_slot + 1
            r_ca.values["強制スキル"] = [custom_sid]
            r_cb = copy.deepcopy(template_row)
            r_cb.key = "PID_P3E_Conflict"
            r_cb.values["通し番号"] = free_slot + 1
            r_cb.values["強制スキル"] = [valid_sid]

            pt_a.rows.extend([r_ao, r_ca])
            pt_b.rows.extend([r_bo, r_cb])

            mod_a = tdp / "mod_a"
            mod_b = tdp / "mod_b"
            _write_bytes(mod_a / "romfs" / "GameData" / "Person.bin", gb.write_bin(p_a))
            _write_bytes(mod_b / "romfs" / "GameData" / "Person.bin", gb.write_bin(p_b))

            plan1 = mm.analyze_merge(van, mod_a, mod_b)
            self.assertEqual(plan1.blocker_count, 0)
            cid_hero = mmbs.make_struct_conflict_id("GameData/Person.bin", "個人", "", "row", "PID_P3E_Conflict")
            self.assertIn(cid_hero, plan1.conflicts)

            # Save plan choosing A (uses custom_sid)
            plan_path = tdp / "person_plan.json"
            mmp.save_merge_plan_file(plan1, {cid_hero: mm.CHOICE_A}, plan_path)

            # Now update Mod B to remove custom_sid in Skill.bin -> restored choice A becomes a dangling ref!
            sk_b = copy.deepcopy(sk_van)
            sk_bt = sk_b.table("スキル")
            assert sk_bt is not None
            sk_bt.rows = [r for r in sk_bt.rows if r.key != custom_sid]
            _write_bytes(mod_b / "romfs" / "GameData" / "Skill.bin", gb.write_bin(sk_b))

            ld2, plan2, _ = mmp.load_and_analyze_merge_plan(plan_path, van, mod_a, mod_b)
            rep2 = mmp.match_merge_plan(ld2, plan2, direction=mmp.DIRECTION_DIRECT)
            self.assertEqual(rep2.restored_choices, {cid_hero: mm.CHOICE_A})

            # Dynamic person slot remap MUST be recalculated from choices!
            remaps = mm.compute_effective_person_slot_remaps(plan2, rep2.restored_choices)
            self.assertTrue(len(remaps) >= 1)

            # Export with restored choice A MUST fail cross-file reference validation (zero delivery)!
            out_fail = tdp / "out_fail"
            with self.assertRaises(mm.MergeValidationError) as ctx:
                mm.export_merge(plan2, rep2.restored_choices, out_fail)
            self.assertIn(custom_sid, str(ctx.exception))
            self.assertFalse(out_fail.exists())

            # Fix choice to B (valid_sid) -> export succeeds and remaps cleanly!
            fixed_choices = dict(rep2.restored_choices)
            fixed_choices[cid_hero] = mm.CHOICE_B
            out_ok = tdp / "out_ok"
            res_ok = mm.export_merge(plan2, fixed_choices, out_ok)
            self.assertGreater(res_ok["written_count"], 0)
            self.assertTrue(len(res_ok["person_slot_remaps"]) >= 1)

    def test_02_post_load_drift_blocker_readback_failure_and_cancel_zero_delivery(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            a1 = _make_item_mod(tdp / "a1", {"IID_鉄の剣": {"威力": 10}})
            b1 = _make_item_mod(tdp / "b1", {"IID_鉄の剣": {"威力": 11}})
            cid = mm.make_conflict_id("GameData/Item.bin", "アイテム", "", "key:IID_鉄の剣", "威力")

            plan1 = mm.analyze_merge(ROOT, a1, b1)
            plan_path = tdp / "p.json"
            mmp.save_merge_plan_file(plan1, {cid: mm.CHOICE_A}, plan_path)

            # Reload twice -> counts NEVER accumulate!
            _ld1, p_re1, rep1 = mmp.load_and_analyze_merge_plan(plan_path, ROOT, a1, b1)
            _ld2, p_re2, rep2 = mmp.load_and_analyze_merge_plan(plan_path, ROOT, a1, b1)
            self.assertEqual(rep1.restored_count, 1)
            self.assertEqual(rep2.restored_count, 1)

            # Cancel before delivery -> MergeCancelledError and zero delivery
            ev = threading.Event()
            ev.set()
            out_cancel = tdp / "out_cancel"
            with self.assertRaises(mm.MergeCancelledError):
                mm.export_merge(p_re1, rep1.restored_choices, out_cancel, cancel_event=ev)
            self.assertFalse(out_cancel.exists())

            # Readback error during export -> zero delivery
            out_rb = tdp / "out_rb"
            with mock.patch("mod_merge_bin_structure.verify_bin_readback", side_effect=mmbs.BinReadbackError("simulated readback mismatch")):
                with self.assertRaises(mm.MergeValidationError):
                    mm.export_merge(p_re1, rep1.restored_choices, out_rb)
            self.assertFalse(out_rb.exists())

            # Input drift after loading plan -> export blocked AND save blocked!
            _write_bytes(a1 / "romfs" / "UI" / "drift.txt", b"changed_after_load")
            with self.assertRaises(mm.MergeStaleInputError):
                mm.export_merge(p_re1, rep1.restored_choices, tdp / "out_drift")
            with self.assertRaises(mmp.MergePlanStaleError):
                mmp.save_merge_plan_file(p_re1, rep1.restored_choices, tdp / "stale_save.json")

            # Conflicting plain resource -> restores old choice, keeps new resource unresolved & blocks export
            _write_bytes(a1 / "romfs" / "UI" / "conflict_res.bin", b"aaa")
            _write_bytes(b1 / "romfs" / "UI" / "conflict_res.bin", b"bbb")
            ld_res, p_res, _ = mmp.load_and_analyze_merge_plan(plan_path, ROOT, a1, b1)
            rep_res = mmp.match_merge_plan(ld_res, p_res, direction=mmp.DIRECTION_DIRECT)
            res_cid = mm.make_resource_conflict_id("UI/conflict_res.bin")
            self.assertEqual(rep_res.restored_count, 1)
            self.assertEqual(rep_res.added_count, 1)
            self.assertEqual(p_res.blocker_count, 0)
            self.assertIn(res_cid, p_res.conflicts)
            self.assertNotIn(res_cid, rep_res.restored_choices)
            self.assertFalse(p_res.can_export(rep_res.restored_choices))
            with self.assertRaises(mm.MergeConflictUnresolvedError):
                mm.export_merge(p_res, rep_res.restored_choices, tdp / "out_res_unresolved")

            # Current plan with real blocker (GameData/Data.bin) -> restores choice but STILL cannot bypass blocker!
            _write_bytes(a1 / "romfs" / "GameData" / "Data.bin", b"DATA_BIN_BLOCKER")
            ld_blk, p_blk, _ = mmp.load_and_analyze_merge_plan(plan_path, ROOT, a1, b1)
            rep_blk = mmp.match_merge_plan(ld_blk, p_blk, direction=mmp.DIRECTION_DIRECT)
            self.assertEqual(rep_blk.restored_count, 1)
            self.assertGreater(p_blk.blocker_count, 0)
            blk_choices = dict(rep_blk.restored_choices)
            blk_choices[res_cid] = mm.CHOICE_A
            self.assertFalse(p_blk.can_export(rep_blk.restored_choices))
            self.assertFalse(p_blk.can_export(blk_choices))
            with self.assertRaises(mm.MergeBlockedError):
                mm.export_merge(p_blk, blk_choices, tdp / "out_blk")


# ---------------------------------------------------------------------------
# Group 5: Security Validation, Limits, Path Protection, Atomicity & Payload Audit
# ---------------------------------------------------------------------------

class TestGroup5SecurityLimitsAndAtomicity(unittest.TestCase):
    def _make_valid_payload(self) -> dict[str, object]:
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            a1 = _make_item_mod(tdp / "a1", {"IID_鉄の剣": {"威力": 10}})
            b1 = _make_item_mod(tdp / "b1", {"IID_鉄の剣": {"威力": 11}})
            cid = mm.make_conflict_id("GameData/Item.bin", "アイテム", "", "key:IID_鉄の剣", "威力")
            plan = mm.analyze_merge(ROOT, a1, b1)
            return mmp.build_plan_payload(plan, {cid: mm.CHOICE_A}, saved_at="2026-01-01T00:00:00Z")

    def test_01_malformed_versions_duplicates_illegal_values_limits_and_disappeared_id(self) -> None:
        base = self._make_valid_payload()
        raw_ok = json.dumps(base, ensure_ascii=False).encode("utf-8")
        self.assertEqual(mmp.parse_merge_plan_bytes(raw_ok).conflict_count, 1)

        # Malformed JSON, NUL byte, bad UTF-8
        for bad_bytes in (b"{not json", b"[]", b"\xff\xfe", raw_ok + b"\x00"):
            with self.assertRaises(mmp.MergePlanFormatError):
                mmp.parse_merge_plan_bytes(bad_bytes)

        # Duplicate JSON keys
        dup_json = b'{"format":"fefw_mod_merge_plan","format":"fefw_mod_merge_plan"}'
        with self.assertRaises(mmp.MergePlanFormatError):
            mmp.parse_merge_plan_bytes(dup_json)

        # Non-finite numbers (NaN / Infinity)
        nan_payload = copy.deepcopy(base)
        nan_text = json.dumps(nan_payload).replace('"schema_version": 1', '"schema_version": NaN')
        with self.assertRaises(mmp.MergePlanFormatError):
            mmp.parse_merge_plan_bytes(nan_text.encode("utf-8"))

        # Unknown format / schema version / fingerprint version
        for mutate_fn, exc_cls in (
            (lambda d: d.__setitem__("format", "other"), mmp.MergePlanFormatError),
            (lambda d: d.__setitem__("schema_version", 99), mmp.MergePlanVersionError),
            (lambda d: d.__setitem__("schema_version", True), mmp.MergePlanVersionError),
            (lambda d: d.__setitem__("fingerprint_version", 99), mmp.MergePlanVersionError),
            (lambda d: d.__setitem__("extra_smuggled_key", "payload"), mmp.MergePlanFormatError),
        ):
            d = copy.deepcopy(base)
            mutate_fn(d)
            with self.assertRaises(exc_cls):
                mmp.parse_merge_plan_bytes(json.dumps(d).encode("utf-8"))

        # Duplicate conflict_id
        d_dup_c = copy.deepcopy(base)
        d_dup_c["conflicts"].append(copy.deepcopy(d_dup_c["conflicts"][0]))  # type: ignore[index,attr-defined]
        d_dup_c["summary"]["conflict_count"] = 2  # type: ignore[index]
        d_dup_c["summary"]["chosen_count"] = 2  # type: ignore[index]
        with self.assertRaises(mmp.MergePlanFormatError):
            mmp.parse_merge_plan_bytes(json.dumps(d_dup_c).encode("utf-8"))

        # Illegal choice, bad SHA-256, path traversal, absolute path
        for mutate_fn in (
            lambda d: d["conflicts"][0].__setitem__("choice", "INVALID"),
            lambda d: d["conflicts"][0]["fingerprints"].__setitem__("a", "NOT_A_SHA256"),
            lambda d: d["conflicts"][0]["locator"].__setitem__("rel_path", "../escape.bin"),
            lambda d: d["conflicts"][0]["locator"].__setitem__("rel_path", "/etc/passwd"),
            lambda d: d["sources"]["mod_a"].__setitem__("display_name", "/abs/mod_a"),
            lambda d: d["sources"]["mod_a"]["files"][0].__setitem__("sha256", "0" * 63),
        ):
            d = copy.deepcopy(base)
            mutate_fn(d)
            with self.assertRaises(mmp.MergePlanFormatError):
                mmp.parse_merge_plan_bytes(json.dumps(d).encode("utf-8"))

        # Limits: file size, conflict count, locator string length
        with mock.patch("mod_merge_plan.MAX_PLAN_FILE_BYTES", 64):
            with self.assertRaises(mmp.MergePlanLimitError):
                mmp.parse_merge_plan_bytes(raw_ok)
        with mock.patch("mod_merge_plan.MAX_PLAN_CONFLICTS", 0):
            with self.assertRaises(mmp.MergePlanLimitError):
                mmp.parse_merge_plan_bytes(raw_ok)
        d_long = copy.deepcopy(base)
        d_long["conflicts"][0]["locator"]["row_key"] = "X" * (mmp.MAX_LOCATOR_STR_LEN + 10)  # type: ignore[index]
        with self.assertRaises(mmp.MergePlanLimitError):
            mmp.parse_merge_plan_bytes(json.dumps(d_long).encode("utf-8"))

        # Structurally valid disappeared historical ID loads cleanly -> obsolete, NEVER enters choices!
        d_hist = copy.deepcopy(base)
        ghost_cid = mm.make_conflict_id("GameData/Item.bin", "アイテム", "", "key:IID_GhostHistorical", "威力")
        d_hist["conflicts"][0]["conflict_id"] = ghost_cid  # type: ignore[index]
        d_hist["conflicts"][0]["locator"]["row_id"] = "key:IID_GhostHistorical"  # type: ignore[index]
        d_hist["conflicts"][0]["locator"]["row_key"] = "IID_GhostHistorical"  # type: ignore[index]
        loaded_ghost = mmp.parse_merge_plan_bytes(json.dumps(d_hist).encode("utf-8"))
        self.assertEqual(loaded_ghost.conflict_count, 1)
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            a1 = _make_item_mod(tdp / "a1", {"IID_鉄の剣": {"威力": 10}})
            b1 = _make_item_mod(tdp / "b1", {"IID_鉄の剣": {"威力": 11}})
            cur_p = mm.analyze_merge(ROOT, a1, b1)
            rep_g = mmp.match_merge_plan(loaded_ghost, cur_p, direction=mmp.DIRECTION_DIRECT)
            self.assertEqual(rep_g.obsolete_count, 1)
            self.assertEqual(rep_g.added_count, 1)
            self.assertNotIn(ghost_cid, rep_g.restored_choices)

    def test_02_path_protection_symlinks_hardlinks_atomic_rollback_and_payload_audit(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            ws = _build_mixed_batch_workspace(tdp / "ws", round_num=1)
            van: Path = ws["vanilla"]  # type: ignore[assignment]
            romfs: Path = ws["romfs"]  # type: ignore[assignment]
            mod_a: Path = ws["mod_a"]  # type: ignore[assignment]
            mod_b: Path = ws["mod_b"]  # type: ignore[assignment]
            exp_dir = tdp / "exported_romfs"
            exp_dir.mkdir()
            g0_dir = tdp / "g0_mod"
            _write_bytes(g0_dir / "resources.bin", b"g0")

            plan = mm.analyze_merge(van, mod_a, mod_b, romfs_root=romfs)
            choices = {cid: mm.CHOICE_A for cid in plan.conflicts}

            # Symlink target & symlink parent dir
            sibling_ok = tdp / "plans_sibling"
            sibling_ok.mkdir()
            sym_file = sibling_ok / "sym_plan.json"
            os.symlink(str(sibling_ok / "real.json"), str(sym_file))
            sym_dir_to_moda = tdp / "sym_to_moda"
            os.symlink(str(mod_a), str(sym_dir_to_moda))
            # Hardlink to Mod A file
            hl_target = sibling_ok / "hardlink_to_moda.json"
            os.link(str(mod_a / "romfs" / "UI" / "p3e_plain.txt"), str(hl_target))

            forbidden_paths = [
                van / "GameData" / "plan.json",
                van / "plan.json",
                romfs / "plan.json",
                mod_a / "plan.json",
                mod_a / "romfs" / "plan.json",
                mod_b / "plan.json",
                exp_dir / "plan.json",
                g0_dir / "plan.json",
                sym_file,
                sym_dir_to_moda / "plan.json",
                sym_dir_to_moda / "romfs" / "plan.json",
                hl_target,
            ]
            for fp in forbidden_paths:
                with self.assertRaises(mmp.MergePlanPathError, msg=f"Must forbid saving to {fp}"):
                    mmp.save_merge_plan_file(
                        plan, choices, fp, romfs_root=romfs, forbidden_dirs=(exp_dir,)
                    )

            # Symlink loading MUST also be rejected
            real_plan = sibling_ok / "valid.json"
            mmp.save_merge_plan_file(plan, choices, real_plan, romfs_root=romfs, forbidden_dirs=(exp_dir,))
            sym_load = sibling_ok / "sym_load.json"
            os.symlink(str(real_plan), str(sym_load))
            with self.assertRaises(mmp.MergePlanPathError):
                mmp.load_merge_plan_file(sym_load)

            # Atomic replace failure: existing plan untouched & zero temp files left behind!
            old_bytes = real_plan.read_bytes()
            with mock.patch("mod_merge_plan.os.replace", side_effect=OSError("disk full simulated")):
                with self.assertRaises(OSError):
                    mmp.save_merge_plan_file(plan, {}, real_plan, romfs_root=romfs)
            self.assertEqual(real_plan.read_bytes(), old_bytes)
            leftovers = [p for p in sibling_ok.iterdir() if p.name.endswith(".tmp")]
            self.assertEqual(leftovers, [])

            # Payload audit: ZERO absolute paths, ZERO game text / snapshots / images / raw blobs!
            txt = old_bytes.decode("utf-8")
            self.assertNotIn(str(tdp), txt)
            self.assertNotIn(str(ROOT), txt)
            self.assertNotIn("A铁剑文本", txt)
            self.assertNotIn("B铁剑文本", txt)
            self.assertNotIn("base_snapshot", txt)
            self.assertNotIn("a_snapshot", txt)
            self.assertNotIn("data_blob", txt)


# ---------------------------------------------------------------------------
# Group 6: Real Tk GUI Smoke Tests & Mixed-Batch Size / Latency Metrics
# ---------------------------------------------------------------------------

class TestGroup6GuiSmokeAndMetrics(unittest.TestCase):
    _tk_root: object | None = None

    @classmethod
    def setUpClass(cls) -> None:
        import tkinter as tk
        try:
            root = tk.Tk()
            root.withdraw()
            cls._tk_root = root
        except tk.TclError as exc:
            raise unittest.SkipTest(f"Tk display unavailable: {exc}") from exc

    @classmethod
    def tearDownClass(cls) -> None:
        if cls._tk_root is not None:
            try:
                cls._tk_root.destroy()  # type: ignore[attr-defined]
            except Exception:
                pass
            cls._tk_root = None

    def _get_root(self):
        assert self._tk_root is not None
        return self._tk_root

    @staticmethod
    def _fail_unexpected_modal(name: str):
        def _boom(*args, **kwargs):
            raise AssertionError(f"Unexpected modal dialog {name}: args={args!r}, kwargs={kwargs!r}")
        return _boom

    @staticmethod
    def _pump(root, secs: float = 0.05) -> None:
        deadline = time.monotonic() + secs
        while time.monotonic() < deadline:
            root.update()
            time.sleep(0.01)

    @staticmethod
    def _wait_idle(root, frame, timeout: float = 40.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            root.update()
            if not frame._is_busy():
                return
            time.sleep(0.02)
        raise TimeoutError("ModMergeFrame stayed busy past timeout")

    def test_01_gui_main_case_save_reopen_load_without_plan_report_filters_batch_undo_and_drafts(self) -> None:
        from mod_merge_ui import ModMergeFrame
        from mod_ui_theme import THEMES, apply_mod_theme

        root = self._get_root()
        cid_iron_atk = mm.make_conflict_id("GameData/Item.bin", "アイテム", "", "key:IID_鉄の剣", "威力")
        cid_iron_dur = mm.make_conflict_id("GameData/Item.bin", "アイテム", "", "key:IID_鉄の剣", "耐久")
        cid_silv_atk = mm.make_conflict_id("GameData/Item.bin", "アイテム", "", "key:IID_銀の剣", "威力")
        cid_silv_dur = mm.make_conflict_id("GameData/Item.bin", "アイテム", "", "key:IID_銀の剣", "耐久")

        if True:
            with tempfile.TemporaryDirectory() as td:
                tdp = Path(td)
                plans_dir = tdp / "plans"
                plans_dir.mkdir()
                a1 = _make_item_mod(tdp / "a1", {"IID_鉄の剣": {"威力": 10, "耐久": 22}, "IID_銀の剣": {"威力": 19}})
                b1 = _make_item_mod(tdp / "b1", {"IID_鉄の剣": {"威力": 11, "耐久": 23}, "IID_銀の剣": {"威力": 21}})
                a2 = _make_item_mod(tdp / "a2", {"IID_鉄の剣": {"威力": 10, "耐久": 22}, "IID_銀の剣": {"威力": 19, "耐久": 25}})
                b2 = _make_item_mod(tdp / "b2", {"IID_鉄の剣": {"威力": 11, "耐久": 24}, "IID_銀の剣": {"威力": 18, "耐久": 27}})

                unsaved_drafts = ["道具编辑页（未保存草稿）", "角色编辑页（未保存草稿）"]
                apply_mod_theme(root, "dark")

                def _new_frame(ma_dir: Path, mb_dir: Path) -> ModMergeFrame:
                    fr = ModMergeFrame(
                        root,
                        THEMES["dark"],
                        lambda _m: None,
                        vanilla_dir=ROOT,
                        active_mod_dir=ma_dir,
                        get_unsaved_parts=lambda: list(unsaved_drafts),
                    )
                    fr.pack(fill="both", expand=True)
                    fr.on_shown()
                    fr.set_mod_a(ma_dir)
                    fr.set_mod_b(mb_dir)
                    return fr

                errors: list[str] = []
                infos: list[str] = []

                with (
                    mock.patch("mod_merge_ui.messagebox.showerror", side_effect=lambda t, m, **kw: errors.append(str(m))),
                    mock.patch("mod_merge_ui.messagebox.showinfo", side_effect=lambda t, m, **kw: infos.append(str(m))),
                    mock.patch("mod_merge_ui.messagebox.showwarning", side_effect=self._fail_unexpected_modal("showwarning")),
                    mock.patch("mod_merge_ui.messagebox.askokcancel", return_value=True),
                    mock.patch("mod_merge_ui.filedialog.askdirectory", side_effect=self._fail_unexpected_modal("askdirectory")),
                    mock.patch("mod_merge_ui.filedialog.askopenfilename", side_effect=self._fail_unexpected_modal("askopenfilename")),
                    mock.patch("mod_merge_ui.filedialog.asksaveasfilename", side_effect=self._fail_unexpected_modal("asksaveasfilename")),
                ):
                    # --- Frame 1: analyze Round 1, cannot save before plan exists ---
                    f1 = _new_frame(a1, b1)
                    try:
                        self.assertEqual(str(f1._save_plan_btn["state"]), "disabled")
                        self.assertEqual(str(f1._load_plan_btn["state"]), "normal")  # allowed before analysis!
                        self.assertTrue(f1.start_analysis())
                        self._wait_idle(root, f1)
                        self.assertEqual(errors, [])
                        self.assertEqual(str(f1._save_plan_btn["state"]), "normal")

                        # Choose ONLY iron atk = A, save draft
                        f1.item_tree.selection_set((cid_iron_atk,))
                        f1.apply_choice_to_selection(mm.CHOICE_A)
                        draft_p = plans_dir / "gui_draft.json"
                        self.assertTrue(f1.save_merge_plan(draft_p))
                        self.assertTrue(draft_p.is_file())

                        # Overwrite cancel MUST preserve old file bytes!
                        old_draft_bytes = draft_p.read_bytes()
                        f1.item_tree.selection_set((cid_iron_dur,))
                        f1.apply_choice_to_selection(mm.CHOICE_B)
                        with mock.patch("mod_merge_ui.messagebox.askyesno", return_value=False):
                            self.assertFalse(f1.save_merge_plan(draft_p, confirm_overwrite=True))
                        self.assertEqual(draft_p.read_bytes(), old_draft_bytes)
                    finally:
                        f1.destroy()

                    # --- Frame 2: fresh instance, NO prior analysis, load draft via REAL modal dialog! ---
                    f2 = _new_frame(a1, b1)
                    try:
                        self.assertIsNone(f2._plan)

                        # Schedule auto-click on the real modal confirmation dialog's Confirm button
                        def _click_confirm_modal():
                            dlg = f2._active_load_dialog
                            if dlg is None or not dlg.winfo_exists():
                                root.after(20, _click_confirm_modal)
                                return
                            # Find "确认加载" button and invoke
                            def _find_btn(w):
                                for ch in w.winfo_children():
                                    if hasattr(ch, "cget"):
                                        try:
                                            if ch.cget("text") == "确认加载":
                                                return ch
                                        except Exception:
                                            pass
                                    found = _find_btn(ch)
                                    if found is not None:
                                        return found
                                return None
                            btn = _find_btn(dlg)
                            assert btn is not None
                            self.assertEqual(str(btn["state"]), "normal")  # direct auto-preselected!
                            btn.invoke()

                        root.after(40, _click_confirm_modal)
                        self.assertTrue(f2.load_merge_plan(draft_p, run_async=True))
                        self._wait_idle(root, f2)
                        self.assertEqual(errors, [])
                        self.assertIsNotNone(f2._plan)
                        self.assertEqual(f2._choices, {cid_iron_atk: mm.CHOICE_A})
                        assert f2._reuse_report is not None
                        self.assertEqual(f2._reuse_report.restored_count, 1)
                        self.assertEqual(f2._reuse_report.unselected_count, 2)
                        self.assertEqual(f2._reuse_report.added_count, 0)

                        # Complete choices, save full R1 plan
                        f2.item_tree.selection_set((cid_iron_dur,))
                        f2.apply_choice_to_selection(mm.CHOICE_B)
                        f2.item_tree.selection_set((cid_silv_atk,))
                        f2.apply_choice_to_selection(mm.CHOICE_BASE)
                        full_r1_p = plans_dir / "gui_r1_full.json"
                        self.assertTrue(f2.save_merge_plan(full_r1_p))

                        # Corrupted plan load MUST keep existing plan, choices & undo stack intact!
                        bad_p = plans_dir / "corrupt.json"
                        bad_p.write_text("{corrupt", encoding="utf-8")
                        old_plan = f2._plan
                        old_choices = dict(f2._choices)
                        old_undo_len = len(f2._choice_undo_stack)
                        self.assertFalse(f2.load_merge_plan(bad_p, run_async=False))
                        self.assertEqual(len(errors), 1)
                        self.assertIs(f2._plan, old_plan)
                        self.assertEqual(f2._choices, old_choices)
                        self.assertEqual(len(f2._choice_undo_stack), old_undo_len)
                        errors.clear()

                        # Stale old plan + cancelled load -> preserves old plan/choices AND export STILL blocks on stale input!
                        _write_bytes(a1 / "romfs" / "UI" / "gui_drift.txt", b"drift_after_analyze")
                        self.assertFalse(
                            f2.load_merge_plan(full_r1_p, run_async=False, direction_confirm_cb=lambda *a: None)
                        )
                        self.assertIs(f2._plan, old_plan)
                        stale_out = tdp / "gui_stale_out"
                        stale_out.mkdir()
                        self.assertFalse(f2.export_merged_romfs(target_dir=stale_out, run_async=False))
                        self.assertEqual(len(errors), 1)
                        self.assertIn("变化", errors[0])
                        self.assertEqual(list(stale_out.iterdir()), [])
                        errors.clear()
                    finally:
                        f2.destroy()

                    # --- Frame 3: Round 2 inputs, load R1 full plan, verify report, filters, batch, undo & live counts! ---
                    f3 = _new_frame(a2, b2)
                    try:
                        # Push an undo entry on R2 first to verify confirmed load clears old undo stack!
                        self.assertTrue(f3.start_analysis())
                        self._wait_idle(root, f3)
                        f3.item_tree.selection_set((cid_iron_atk,))
                        f3.apply_choice_to_selection(mm.CHOICE_B)
                        self.assertEqual(len(f3._choice_undo_stack), 1)

                        self.assertTrue(
                            f3.load_merge_plan(
                                full_r1_p,
                                run_async=True,
                                direction_confirm_cb=lambda _l, _p, _d: mmp.DIRECTION_DIRECT,
                            )
                        )
                        self._wait_idle(root, f3)
                        self.assertEqual(errors, [])
                        self.assertEqual(len(f3._choice_undo_stack), 0)  # cleared on confirmed load!
                        self.assertEqual(f3._choices, {cid_iron_atk: mm.CHOICE_A})
                        assert f3._reuse_report is not None
                        self.assertEqual(
                            (
                                f3._reuse_report.saved_chosen_count,
                                f3._reuse_report.restored_count,
                                f3._reuse_report.changed_count,
                                f3._reuse_report.obsolete_count,
                                f3._reuse_report.added_count,
                            ),
                            (3, 1, 1, 1, 1),
                        )
                        self.assertEqual(str(f3._export_btn["state"]), "disabled")

                        # Verify "曾选 B" appears in main table & detail for changed item!
                        f3.item_tree.selection_set((cid_iron_dur,))
                        f3._on_item_select()
                        row_vals = f3.item_tree.item(cid_iron_dur, "values")
                        self.assertIn("曾选 B", row_vals[8])
                        self.assertIn("历史选择：B", f3.detail_text.get("1.0", "end"))

                        # Filter main table by reuse status -> hidden unresolved conflict STILL disables export!
                        f3._reuse_filter_var.set("已恢复")
                        f3._refresh_item_tree()
                        self.assertEqual(list(f3.item_tree.get_children()), [cid_iron_atk])
                        self.assertEqual(str(f3._export_btn["state"]), "disabled")

                        f3._reuse_filter_var.set("内容变化")
                        f3._refresh_item_tree()
                        self.assertEqual(list(f3.item_tree.get_children()), [cid_iron_dur])

                        f3._reuse_filter_var.set("新增")
                        f3._refresh_item_tree()
                        self.assertEqual(list(f3.item_tree.get_children()), [cid_silv_dur])

                        f3._reuse_filter_var.set("待确认")
                        f3._refresh_item_tree()
                        self.assertEqual(set(f3.item_tree.get_children()), {cid_iron_dur, cid_silv_dur})

                        # Open Reuse Report dialog & verify live dynamic counts update on batch & undo!
                        rep_win = f3.open_reuse_report_dialog()
                        self.assertIsNotNone(rep_win)
                        w = f3._reuse_report_widgets
                        self.assertEqual(len(w["obs_tree"].get_children()), 1)
                        self.assertIn("待解决 2", w["live_lbl"].cget("text"))

                        # Test report dialog filters
                        w["filter_var"].set("内容变化")
                        f3._refresh_reuse_report_dialog()
                        self.assertEqual(list(w["cur_tree"].get_children()), [cid_iron_dur])
                        w["filter_var"].set("全部项")
                        f3._refresh_reuse_report_dialog()
                        self.assertEqual(len(w["cur_tree"].get_children()), 3)

                        # Batch apply ONLY on selected (cid_iron_dur) -> live unresolved drops 2 -> 1!
                        f3._reuse_filter_var.set("全部项")
                        f3._refresh_item_tree()
                        f3.item_tree.selection_set((cid_iron_dur,))
                        f3.apply_choice_to_selection(mm.CHOICE_B)
                        self.assertIn("待解决 1", w["live_lbl"].cget("text"))
                        self.assertIn("待解决冲突：1 / 3", f3._sum_conflict_lbl.cget("text"))

                        # Undo last choice -> live unresolved returns 1 -> 2!
                        self.assertTrue(f3.undo_last_choice())
                        self.assertIn("待解决 2", w["live_lbl"].cget("text"))
                        self.assertNotIn(cid_iron_dur, f3._choices)

                        # Resolve both remaining, clear one via clear_choice_on_selection, then resolve again
                        f3.item_tree.selection_set((cid_iron_dur,))
                        f3.apply_choice_to_selection(mm.CHOICE_B)
                        f3.item_tree.selection_set((cid_silv_dur,))
                        f3.apply_choice_to_selection(mm.CHOICE_BASE)
                        self.assertEqual(str(f3._export_btn["state"]), "normal")
                        self.assertIn("待解决 0", w["live_lbl"].cget("text"))

                        f3.item_tree.selection_set((cid_silv_dur,))
                        f3.clear_choice_on_selection()
                        self.assertEqual(str(f3._export_btn["state"]), "disabled")
                        self.assertIn("待解决 1", w["live_lbl"].cget("text"))

                        # Reloading same plan twice does NOT accumulate counts!
                        self.assertTrue(
                            f3.load_merge_plan(
                                full_r1_p,
                                run_async=False,
                                direction_confirm_cb=lambda _l, _p, _d: mmp.DIRECTION_DIRECT,
                            )
                        )
                        self.assertEqual(f3._reuse_report.restored_count, 1)
                        self.assertEqual(f3._reuse_report.obsolete_count, 1)

                        # Manual re-analysis MUST clear reuse report (no silent reuse!)
                        self.assertTrue(f3.start_analysis())
                        self._wait_idle(root, f3)
                        self.assertIsNone(f3._reuse_report)
                        self.assertEqual(f3._choices, {})

                        # Workbench unsaved drafts completely untouched!
                        self.assertEqual(unsaved_drafts, ["道具编辑页（未保存草稿）", "角色编辑页（未保存草稿）"])
                    finally:
                        f3.destroy()

    def test_02_gui_cancel_in_flight_stale_callback_and_mixed_metrics(self) -> None:
        from mod_merge_ui import ModMergeFrame
        from mod_ui_theme import THEMES, apply_mod_theme

        root = self._get_root()
        if True:
            with tempfile.TemporaryDirectory() as td:
                tdp = Path(td)
                ws = _build_mixed_batch_workspace(tdp / "mixed", round_num=1)
                van: Path = ws["vanilla"]  # type: ignore[assignment]
                romfs: Path = ws["romfs"]  # type: ignore[assignment]
                mod_a: Path = ws["mod_a"]  # type: ignore[assignment]
                mod_b: Path = ws["mod_b"]  # type: ignore[assignment]

                # Measure real mixed-batch plan size & load+analyze+match latency!
                plan_m = mm.analyze_merge(van, mod_a, mod_b, romfs_root=romfs)
                choices_m = {cid: mm.CHOICE_A for cid in plan_m.conflicts}
                mixed_plan_path = tdp / "mixed_metrics.json"
                save_res = mmp.save_merge_plan_file(plan_m, choices_m, mixed_plan_path, romfs_root=romfs)
                t0 = time.perf_counter()
                _ld, _p_loaded, rep_m = mmp.load_and_analyze_merge_plan(
                    mixed_plan_path, van, mod_a, mod_b, romfs_root=romfs
                )
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                self.assertEqual(rep_m.restored_count, len(plan_m.conflicts))
                self.assertLess(save_res["bytes"], 256 * 1024)
                print(
                    f"\n[Phase 3E Metrics] mixed conflicts={save_res['conflict_count']}, "
                    f"plan_bytes={save_res['bytes']} B, load+analyze+match={elapsed_ms:.1f} ms"
                )

                # Test cancelling in-flight load & dropping stale callback
                apply_mod_theme(root, "dark")
                fr = ModMergeFrame(
                    root,
                    THEMES["dark"],
                    lambda _m: None,
                    vanilla_dir=van,
                    active_mod_dir=mod_a,
                    romfs_dir=romfs,
                )
                fr.pack(fill="both", expand=True)
                fr.on_shown()
                fr.set_mod_a(mod_a)
                fr.set_mod_b(mod_b)
                gate = threading.Event()
                orig_analyze = mm.analyze_merge

                def _slow_analyze(*args, **kwargs):
                    gate.wait(timeout=5.0)
                    return orig_analyze(*args, **kwargs)

                try:
                    with (
                        mock.patch("mod_merge_ui.messagebox.showerror", side_effect=self._fail_unexpected_modal("showerror")),
                        mock.patch("mod_merge_ui.messagebox.showinfo", side_effect=self._fail_unexpected_modal("showinfo")),
                    ):
                        # Establish existing plan & choice first
                        self.assertTrue(fr.start_analysis())
                        self._wait_idle(root, fr)
                        first_cid = next(iter(fr._plan.conflicts))
                        fr.item_tree.selection_set((first_cid,))
                        fr.apply_choice_to_selection(mm.CHOICE_B)
                        orig_plan = fr._plan
                        orig_choices = dict(fr._choices)

                        # Start async plan load blocked on gate, then cancel via on_hidden()!
                        with mock.patch("mod_merge_analyze.analyze_merge", side_effect=_slow_analyze):
                            self.assertTrue(
                                fr.load_merge_plan(
                                    mixed_plan_path,
                                    run_async=True,
                                    direction_confirm_cb=lambda *a: self.fail("Stale callback must NOT fire"),
                                )
                            )
                            self.assertTrue(fr.is_loading_plan())
                            self.assertEqual(str(fr._analyze_btn["state"]), "disabled")
                            fr.on_hidden()
                            self.assertFalse(fr.is_loading_plan())
                            gate.set()
                            self._pump(root, 0.15)

                        # Existing plan and choices MUST remain completely untouched!
                        self.assertIs(fr._plan, orig_plan)
                        self.assertEqual(fr._choices, orig_choices)
                        self.assertIsNone(fr._reuse_report)
                finally:
                    gate.set()
                    fr.destroy()

    def test_03_gui_p1_02_consecutive_exports_and_p2_01_modal_exception_cleanup(self) -> None:
        from mod_merge_ui import ModMergeFrame
        from mod_ui_theme import THEMES, apply_mod_theme

        root = self._get_root()
        cid_iron_atk = mm.make_conflict_id("GameData/Item.bin", "アイテム", "", "key:IID_鉄の剣", "威力")
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            a1 = _make_item_mod(tdp / "a1", {"IID_鉄の剣": {"威力": 10}})
            b1 = _make_item_mod(tdp / "b1", {"IID_鉄の剣": {"威力": 11}})
            out1 = tdp / "exp_out_1"
            out2 = tdp / "exp_out_2"
            out1.mkdir()
            out2.mkdir()
            plans_dir = tdp / "plans"
            plans_dir.mkdir()

            apply_mod_theme(root, "dark")
            errors: list[str] = []
            infos: list[str] = []
            fr = ModMergeFrame(
                root,
                THEMES["dark"],
                lambda _m: None,
                vanilla_dir=ROOT,
                active_mod_dir=a1,
            )
            fr.pack(fill="both", expand=True)
            fr.on_shown()
            fr.set_mod_a(a1)
            fr.set_mod_b(b1)
            try:
                with (
                    mock.patch("mod_merge_ui.messagebox.showerror", side_effect=lambda t, m, **kw: errors.append(str(m))),
                    mock.patch("mod_merge_ui.messagebox.showinfo", side_effect=lambda t, m, **kw: infos.append(str(m))),
                    mock.patch("mod_merge_ui.messagebox.askokcancel", return_value=True),
                    mock.patch("mod_merge_ui.messagebox.showwarning", side_effect=self._fail_unexpected_modal("showwarning")),
                ):
                    self.assertTrue(fr.start_analysis())
                    self._wait_idle(root, fr)
                    fr.item_tree.selection_set((cid_iron_atk,))
                    fr.apply_choice_to_selection(mm.CHOICE_A)

                    # Consecutive exports to out1 AND out2
                    self.assertTrue(fr.export_merged_romfs(target_dir=out1, run_async=False))
                    self.assertTrue(fr.export_merged_romfs(target_dir=out2, run_async=False))

                    # P1-02: BOTH historical out1 AND recent out2 MUST be protected from plan saves!
                    for bad_dest in (
                        out1 / "plan.json",
                        out1 / "romfs" / "plan.json",
                        out1 / "romfs" / "GameData" / "plan.json",
                        out2 / "plan.json",
                        out2 / "romfs" / "plan.json",
                        plans_dir / "not_json.bin",
                    ):
                        errors.clear()
                        self.assertFalse(fr.save_merge_plan(bad_dest, confirm_overwrite=False))
                        self.assertEqual(len(errors), 1, f"Expected save rejection for {bad_dest}")
                        self.assertFalse(bad_dest.exists())

                    # Valid sibling .json save succeeds
                    good_plan = plans_dir / "valid_plan.json"
                    errors.clear()
                    self.assertTrue(fr.save_merge_plan(good_plan))
                    self.assertEqual(errors, [])

                    # P2-01: Modal confirmation exception MUST destroy dialog, release grab, and preserve state!
                    old_plan = fr._plan
                    old_choices = dict(fr._choices)
                    old_undo_len = len(fr._choice_undo_stack)
                    errors.clear()
                    with mock.patch("mod_merge_plan.match_merge_plan", side_effect=RuntimeError("boom in preview")):
                        self.assertFalse(fr.load_merge_plan(good_plan, run_async=False))
                    self.assertEqual(len(errors), 1)
                    self.assertIn("boom in preview", errors[0])
                    self.assertIsNone(fr._active_load_dialog)
                    self.assertIsNone(root.grab_current())
                    self.assertIs(fr._plan, old_plan)
                    self.assertEqual(fr._choices, old_choices)
                    self.assertEqual(len(fr._choice_undo_stack), old_undo_len)
            finally:
                fr.destroy()

    def test_04_gui_r2_p2_01_direct_romfs_export_preserves_sibling_plans_dir(self) -> None:
        from mod_merge_ui import ModMergeFrame
        from mod_ui_theme import THEMES, apply_mod_theme

        root = self._get_root()
        cid_iron_atk = mm.make_conflict_id("GameData/Item.bin", "アイテム", "", "key:IID_鉄の剣", "威力")
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            a1 = _make_item_mod(tdp / "a1", {"IID_鉄の剣": {"威力": 10}})
            b1 = _make_item_mod(tdp / "b1", {"IID_鉄の剣": {"威力": 11}})

            desktop = tdp / "Desktop"
            desktop_romfs = desktop / "romfs"
            desktop_romfs.mkdir(parents=True)
            desktop_plans = desktop / "plans"
            desktop_plans.mkdir(parents=True)
            outer_export = desktop / "merged_out"
            outer_export.mkdir(parents=True)
            alias_romfs = desktop / "alias_romfs"
            os.symlink(str(desktop_romfs), str(alias_romfs))

            desktop_async = tdp / "DesktopAsync"
            desktop_async_romfs = desktop_async / "romfs"
            desktop_async_romfs.mkdir(parents=True)
            desktop_async_plans = desktop_async / "plans"
            desktop_async_plans.mkdir(parents=True)

            apply_mod_theme(root, "dark")
            errors: list[str] = []
            infos: list[str] = []
            fr = ModMergeFrame(
                root,
                THEMES["dark"],
                lambda _m: None,
                vanilla_dir=ROOT,
                active_mod_dir=a1,
            )
            fr.pack(fill="both", expand=True)
            fr.on_shown()
            fr.set_mod_a(a1)
            fr.set_mod_b(b1)
            try:
                with (
                    mock.patch("mod_merge_ui.messagebox.showerror", side_effect=lambda t, m, **kw: errors.append(str(m))),
                    mock.patch("mod_merge_ui.messagebox.showinfo", side_effect=lambda t, m, **kw: infos.append(str(m))),
                    mock.patch("mod_merge_ui.messagebox.askokcancel", return_value=True),
                    mock.patch("mod_merge_ui.messagebox.showwarning", side_effect=self._fail_unexpected_modal("showwarning")),
                ):
                    self.assertTrue(fr.start_analysis())
                    self._wait_idle(root, fr)
                    fr.item_tree.selection_set((cid_iron_atk,))
                    fr.apply_choice_to_selection(mm.CHOICE_A)

                    # 1. Direct export to Desktop/romfs (sync)
                    self.assertTrue(fr.export_merged_romfs(target_dir=desktop_romfs, run_async=False))
                    self.assertTrue((desktop_romfs / "GameData" / "Item.bin").is_file())
                    self.assertNotIn(desktop, fr._exported_target_dirs)
                    self.assertIn(desktop_romfs, fr._exported_target_dirs)

                    # Independent sibling Desktop/plans/my_plan.json MUST succeed!
                    sib_plan = desktop_plans / "my_plan.json"
                    errors.clear()
                    self.assertTrue(fr.save_merge_plan(sib_plan))
                    self.assertEqual(errors, [])
                    self.assertTrue(sib_plan.is_file())

                    # Desktop/romfs and its symlink alias MUST still be protected!
                    for bad_dest in (
                        desktop_romfs / "plan.json",
                        desktop_romfs / "GameData" / "plan.json",
                        alias_romfs / "plan.json",
                        alias_romfs / "GameData" / "plan.json",
                    ):
                        errors.clear()
                        self.assertFalse(fr.save_merge_plan(bad_dest, confirm_overwrite=False))
                        self.assertEqual(len(errors), 1, f"Must reject {bad_dest}")
                        self.assertFalse(bad_dest.exists())

                    # 2. Direct export to DesktopAsync/romfs (async) must also keep sibling plans writable
                    self.assertTrue(fr.export_merged_romfs(target_dir=desktop_async_romfs, run_async=True))
                    self._wait_idle(root, fr)
                    self.assertTrue((desktop_async_romfs / "GameData" / "Item.bin").is_file())
                    self.assertNotIn(desktop_async, fr._exported_target_dirs)
                    errors.clear()
                    self.assertTrue(fr.save_merge_plan(desktop_async_plans / "async_sib.json"))
                    self.assertEqual(errors, [])

                    # 3. Subsequent outer-dir export to Desktop/merged_out MUST protect outer dir + its romfs
                    #    while preserving Desktop/plans and historical Desktop/romfs protection!
                    self.assertTrue(fr.export_merged_romfs(target_dir=outer_export, run_async=False))
                    self.assertTrue((outer_export / "romfs" / "GameData" / "Item.bin").is_file())
                    for bad_dest in (
                        outer_export / "plan.json",
                        outer_export / "notes" / "plan.json",
                        outer_export / "romfs" / "plan.json",
                        desktop_romfs / "plan2.json",
                        desktop_async_romfs / "plan2.json",
                    ):
                        errors.clear()
                        self.assertFalse(fr.save_merge_plan(bad_dest, confirm_overwrite=False))
                        self.assertEqual(len(errors), 1, f"Must reject {bad_dest}")
                        self.assertFalse(bad_dest.exists())

                    errors.clear()
                    self.assertTrue(fr.save_merge_plan(desktop_plans / "after_outer.json"))
                    self.assertEqual(errors, [])
            finally:
                fr.destroy()


# ---------------------------------------------------------------------------
# Codex Review Round 1 Regressions (P1-01, P1-02, P2-01, P2-02)
# ---------------------------------------------------------------------------

class TestCodexReviewRound1Regressions(unittest.TestCase):
    def test_01_p1_01_high_precision_decimal_terrain_no_fingerprint_collision(self) -> None:
        """P1-01: >28-digit Decimals must NEVER collide via Decimal.normalize() context rounding."""
        import decimal

        d1 = decimal.Decimal("1.0000000000000000000000000000000001")  # 35 significant digits
        d2 = decimal.Decimal("1.0000000000000000000000000000000002")
        d1_trail = decimal.Decimal("1.0000000000000000000000000000000001000")

        # Even under artificially tiny Decimal context precision (prec=5), fingerprints stay lossless!
        with decimal.localcontext() as ctx:
            ctx.prec = 5
            h1 = mmp._CanonicalHasher("dec_test")
            h1.write_decimal(d1)
            h2 = mmp._CanonicalHasher("dec_test")
            h2.write_decimal(d2)
            h1t = mmp._CanonicalHasher("dec_test")
            h1t.write_decimal(d1_trail)
            hz_pos = mmp._CanonicalHasher("dec_test")
            hz_pos.write_decimal(decimal.Decimal("0.00"))
            hz_neg = mmp._CanonicalHasher("dec_test")
            hz_neg.write_decimal(decimal.Decimal("-0.000"))

        self.assertNotEqual(h1.hexdigest(), h2.hexdigest())
        self.assertEqual(h1.hexdigest(), h1t.hexdigest())
        self.assertNotEqual(hz_pos.hexdigest(), hz_neg.hexdigest())

        # End-to-end real Terrain file (M000.txt) save -> load -> match -> export verification!
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            van = _make_minimal_vanilla(tdp / "van", bins=("Terrain.bin",), msbts=(), terrains=("M000.txt",))
            base_t = json.loads((van / "GameData" / "Terrains" / "M000.txt").read_text(encoding="utf-8"))

            def _write_terrain_mod(mod_dir: Path, extra_num_literal: str, tid: str) -> None:
                obj = copy.deepcopy(base_t)
                obj.setdefault("submaps", []).append({
                    "name": "P1_01_Sub",
                    "offsetX": 0,
                    "offsetZ": 0,
                    "sizeX": 4,
                    "sizeZ": 4,
                    "unders": [{"x": 1, "z": 1, "tid": tid, "hp_dec": "__DEC_PLACEHOLDER__"}],
                    "uppers": [],
                })
                raw_txt = json.dumps(obj, ensure_ascii=False, indent=2).replace(
                    '"__DEC_PLACEHOLDER__"', extra_num_literal
                )
                _write_bytes(mod_dir / "romfs" / "GameData" / "Terrains" / "M000.txt", (raw_txt + "\n").encode("utf-8"))

            dec_a = "1.00000000000000000000000000000001"  # 33 digits
            dec_b1 = "1.00000000000000000000000000000002"
            dec_b2 = "1.00000000000000000000000000000003"

            a1, b1 = tdp / "a1", tdp / "b1"
            _write_terrain_mod(a1, dec_a, "TID_森")
            _write_terrain_mod(b1, dec_b1, "TID_平地")

            cid_sub = mmt.make_terrain_conflict_id("GameData/Terrains/M000.txt", "sub:P1_01_Sub", "cell:1,1", "unders")
            plan1 = mm.analyze_merge(van, a1, b1)
            self.assertIn(cid_sub, plan1.conflicts)

            plan_path = tdp / "plans" / "dec_plan.json"
            mmp.save_merge_plan_file(plan1, {cid_sub: mm.CHOICE_B}, plan_path)

            # Round 1 reload + export preserves exact 33-digit Decimal!
            _ld1, plan1_re, rep1 = mmp.load_and_analyze_merge_plan(plan_path, van, a1, b1)
            self.assertEqual(rep1.restored_choices, {cid_sub: mm.CHOICE_B})
            out1 = tdp / "out1"
            mm.export_merge(plan1_re, rep1.restored_choices, out1)
            out1_txt = (out1 / "romfs" / "GameData" / "Terrains" / "M000.txt").read_text(encoding="utf-8")
            self.assertIn(dec_b1, out1_txt)

            # Round 2: B changes ONLY the 33rd digit (dec_b1 -> dec_b2) -> MUST NOT auto-restore!
            b2 = tdp / "b2"
            _write_terrain_mod(b2, dec_b2, "TID_平地")
            ld2, plan2, _ = mmp.load_and_analyze_merge_plan(plan_path, van, a1, b2)
            rep2 = mmp.match_merge_plan(ld2, plan2, direction=mmp.DIRECTION_DIRECT)
            self.assertEqual(rep2.restored_count, 0)
            self.assertEqual(rep2.changed_count, 1)
            self.assertEqual(rep2.restored_choices, {})
            entry2 = rep2.get_entry(cid_sub)
            assert entry2 is not None
            self.assertEqual(entry2.status, mmp.REUSE_CHANGED)
            self.assertEqual(entry2.diff_sides, ("B",))
            self.assertEqual(entry2.historical_choice, mm.CHOICE_B)

            # Confirm B and export -> disk output contains exact dec_b2!
            out2 = tdp / "out2"
            mm.export_merge(plan2, {cid_sub: mm.CHOICE_B}, out2)
            out2_txt = (out2 / "romfs" / "GameData" / "Terrains" / "M000.txt").read_text(encoding="utf-8")
            self.assertIn(dec_b2, out2_txt)

    def test_02_p1_02_json_extension_restart_romfs_trees_aliases_and_old_resource_overwrite(self) -> None:
        """P1-02: Enforce .json, protect historical exports, pre-existing RomFS trees after restart, aliases & old files."""
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            a1 = _make_item_mod(tdp / "a1", {"IID_鉄の剣": {"威力": 10}})
            b1 = _make_item_mod(tdp / "b1", {"IID_鉄の剣": {"威力": 11}})
            cid = mm.make_conflict_id("GameData/Item.bin", "アイテム", "", "key:IID_鉄の剣", "威力")
            plan = mm.analyze_merge(ROOT, a1, b1)
            choices = {cid: mm.CHOICE_A}

            # Real consecutive exports
            out1 = tdp / "export_1"
            out2 = tdp / "export_2"
            mm.export_merge(plan, choices, out1)
            mm.export_merge(plan, choices, out2)

            # Pre-existing flat RomFS resource tree (e.g. from another export/tool, no romfs/ wrapper)
            flat_romfs = tdp / "flat_romfs"
            _write_bytes(flat_romfs / "GameData" / "Item.bin", b"fake_bin")
            # Pre-existing G0 dir with nested subdir
            g0_dir = tdp / "g0_mod"
            _write_bytes(g0_dir / "resources.bin", b"g0")
            (g0_dir / "nested").mkdir(parents=True)
            # Symlink aliases pointing to out1 & flat_romfs
            alias_out1 = tdp / "alias_out1"
            os.symlink(str(out1), str(alias_out1))
            alias_flat = tdp / "alias_flat"
            os.symlink(str(flat_romfs), str(alias_flat))

            sibling_plans = tdp / "sibling_plans"
            sibling_plans.mkdir()
            # Pre-existing non-plan JSON resource in sibling dir
            old_non_plan_json = sibling_plans / "old_resource.json"
            old_non_plan_json.write_text('{"width": 32, "unders": []}\n', encoding="utf-8")
            # Hardlink to exported Item.bin disguised as .json
            hl_export = sibling_plans / "hl_export.json"
            os.link(str(out1 / "romfs" / "GameData" / "Item.bin"), str(hl_export))

            # Even with forbidden_dirs=() (simulating workbench restart!), ALL of these MUST be rejected!
            must_reject = [
                # Non-.json extensions & reserved names
                sibling_plans / "plan.txt",
                sibling_plans / "Item.bin",
                sibling_plans / "plan",
                sibling_plans / ".json",
                sibling_plans / "mod.json",
                sibling_plans / "resource-manifest.json",
                sibling_plans / "editor_settings.json",
                # Existing non-plan JSON resource & hardlink to exported resource
                old_non_plan_json,
                hl_export,
                # Pre-existing exported RomFS trees (after restart, forbidden_dirs=())
                out1 / "plan.json",
                out1 / "romfs" / "plan.json",
                out1 / "romfs" / "GameData" / "plan.json",
                out2 / "plan.json",
                out2 / "romfs" / "plan.json",
                flat_romfs / "plan.json",
                flat_romfs / "GameData" / "plan.json",
                g0_dir / "nested" / "plan.json",
                # Path aliases (symlink direct & symlink ancestor with non-existent leaf dir)
                alias_out1 / "plan.json",
                alias_out1 / "romfs" / "plan.json",
                alias_out1 / "romfs" / "GameData" / "new_sub" / "plan.json",
                alias_flat / "GameData" / "plan.json",
            ]
            for bad_p in must_reject:
                with self.assertRaises(mmp.MergePlanPathError, msg=f"Must reject {bad_p}"):
                    mmp.save_merge_plan_file(plan, choices, bad_p, forbidden_dirs=())
            # Old non-plan resource bytes untouched!
            self.assertEqual(old_non_plan_json.read_text(encoding="utf-8"), '{"width": 32, "unders": []}\n')

            # Independent sibling directory (even alongside a sibling `romfs/` dir!) MUST still be allowed!
            _write_bytes(tdp / "romfs" / "GameData" / "Item.bin", b"sibling_romfs")
            ok_plan = sibling_plans / "ok_plan.json"
            mmp.save_merge_plan_file(plan, choices, ok_plan, forbidden_dirs=(out1, out2))
            self.assertTrue(ok_plan.is_file())
            # Overwriting an existing valid merge plan file IS allowed!
            mmp.save_merge_plan_file(plan, {}, ok_plan, forbidden_dirs=(out1, out2))
            self.assertEqual(mmp.load_merge_plan_file(ok_plan).chosen_count, 0)

    def test_03_p2_01_reject_all_lone_unicode_surrogates_including_nested_conflict_id(self) -> None:
        """P2-01: Reject lone Unicode surrogates anywhere in plan JSON, including nested conflict_id."""
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            a1 = _make_item_mod(tdp / "a1", {"IID_鉄の剣": {"威力": 10}})
            b1 = _make_item_mod(tdp / "b1", {"IID_鉄の剣": {"威力": 11}})
            cid = mm.make_conflict_id("GameData/Item.bin", "アイテム", "", "key:IID_鉄の剣", "威力")
            plan = mm.analyze_merge(ROOT, a1, b1)
            base_json = mmp.serialize_merge_plan(
                plan, {cid: mm.CHOICE_A}, saved_at="2026-01-01T00:00:00Z"
            ).decode("utf-8")

        cases = [
            # Lone surrogate in saved_at
            base_json.replace("2026-01-01T00:00:00Z", "2026-01-01\\uD800"),
            # Lone surrogate in display_name
            base_json.replace('"a1"', '"a1\\uDC00"'),
            # Lone surrogate in locator string
            base_json.replace('"IID_鉄の剣"', '"IID_\\uD83D"'),
            # Lone surrogate directly inside outer conflict_id JSON string
            base_json.replace('\\"威力\\"', '\\"威\\uD800力\\"'),
            # Double-escaped lone surrogate decoded ONLY when inner json.loads(conflict_id) runs!
            base_json.replace('\\"威力\\"', '\\"威\\\\uD800力\\"'),
        ]
        for idx, mutated in enumerate(cases):
            with self.assertRaises(mmp.MergePlanFormatError, msg=f"Surrogate case {idx} must be rejected"):
                mmp.parse_merge_plan_bytes(mutated.encode("utf-8"))

    def test_04_p2_02_ten_thousand_conflicts_linear_reuse_and_obsolete_diagnosis(self) -> None:
        """P2-02: 10,000+ conflicts & 5,000 obsolete items must match and lookup in linear O(n) time."""
        n_shared = 5000
        n_added = 5000
        n_obsolete = 5000
        rel = "GameData/Item.bin"

        saved_entries: list[mmp.SavedConflictEntry] = []
        saved_map: dict[tuple[str, str], mmp.SavedConflictEntry] = {}
        cur_conflicts: dict[str, mm.MergeItem] = {}
        cur_items: list[mm.MergeItem] = []

        def _fp_hex(seed: str) -> str:
            return hashlib.sha256(seed.encode("ascii")).hexdigest()

        # 5,000 matched current conflicts
        for i in range(n_shared):
            rk = f"IID_MATCH_{i:05d}"
            cid = mm.make_conflict_id(rel, "アイテム", "", f"key:{rk}", "威力")
            fb, fa, fbb = _fp_hex(f"b:{i}"), _fp_hex(f"a:{i}"), _fp_hex(f"o:{i}")
            loc = {"rel_path": rel, "table": "アイテム", "group": "", "row_id": f"key:{rk}", "row_key": rk, "field": "威力"}
            se = mmp.SavedConflictEntry(
                kind=mmp.CONFLICT_KIND_BIN_FIELD, conflict_id=cid, choice=mm.CHOICE_A,
                identity_reliable=True, base_fp=fb, a_fp=fa, b_fp=fbb, locator=loc,
            )
            saved_entries.append(se)
            saved_map[se.identity_key] = se
            it = mm.MergeItem(
                item_id=cid, kind="conflict", rel_path=rel, table="アイテム", group="",
                row_id=f"key:{rk}", row_key=rk, row_display=rk, field="威力", field_display="威力",
                base_val=1, a_val=2, b_val=3, auto_result=None, status="conflict", status_label="待解决冲突",
                conflict_id=cid,
                semantic_fp={
                    "kind": mmp.CONFLICT_KIND_BIN_FIELD, "fp_version": mmp.FINGERPRINT_VERSION,
                    "base": fb, "a": fa, "b": fbb, "identity_reliable": True, "identity_note": "", "locator": loc,
                },
            )
            cur_conflicts[cid] = it
            cur_items.append(it)

        # 5,000 added current conflicts
        for i in range(n_added):
            rk = f"IID_ADDED_{i:05d}"
            cid = mm.make_conflict_id(rel, "アイテム", "", f"key:{rk}", "威力")
            fb, fa, fbb = _fp_hex(f"ab:{i}"), _fp_hex(f"aa:{i}"), _fp_hex(f"ao:{i}")
            loc = {"rel_path": rel, "table": "アイテム", "group": "", "row_id": f"key:{rk}", "row_key": rk, "field": "威力"}
            it = mm.MergeItem(
                item_id=cid, kind="conflict", rel_path=rel, table="アイテム", group="",
                row_id=f"key:{rk}", row_key=rk, row_display=rk, field="威力", field_display="威力",
                base_val=1, a_val=4, b_val=5, auto_result=None, status="conflict", status_label="待解决冲突",
                conflict_id=cid,
                semantic_fp={
                    "kind": mmp.CONFLICT_KIND_BIN_FIELD, "fp_version": mmp.FINGERPRINT_VERSION,
                    "base": fb, "a": fa, "b": fbb, "identity_reliable": True, "identity_note": "", "locator": loc,
                },
            )
            cur_conflicts[cid] = it
            cur_items.append(it)

        # 5,000 obsolete saved conflicts that turned into auto_a items in the SAME file!
        for i in range(n_obsolete):
            rk = f"IID_OBS_{i:05d}"
            cid = mm.make_conflict_id(rel, "アイテム", "", f"key:{rk}", "威力")
            fb, fa, fbb = _fp_hex(f"ob:{i}"), _fp_hex(f"oa:{i}"), _fp_hex(f"oo:{i}")
            loc = {"rel_path": rel, "table": "アイテム", "group": "", "row_id": f"key:{rk}", "row_key": rk, "field": "威力"}
            se = mmp.SavedConflictEntry(
                kind=mmp.CONFLICT_KIND_BIN_FIELD, conflict_id=cid, choice=mm.CHOICE_B,
                identity_reliable=True, base_fp=fb, a_fp=fa, b_fp=fbb, locator=loc,
            )
            saved_entries.append(se)
            saved_map[se.identity_key] = se
            cur_items.append(
                mm.MergeItem(
                    item_id=f"auto:{i}", kind="auto", rel_path=rel, table="アイテム", group="",
                    row_id=f"key:{rk}", row_key=rk, row_display=rk, field="威力", field_display="威力",
                    base_val=1, a_val=2, b_val=1, auto_result=2, status="auto_a", status_label="采用 A",
                    conflict_id=None,
                )
            )

        fake_sha = _fp_hex("file_a")
        fake_shb = _fp_hex("file_b")
        fake_shv = _fp_hex("file_v")
        m_v = mmp.PlanSourceManifest("van", mmp._compute_manifest_sha256([mmp.PlanFileManifestEntry(rel, 100, fake_shv)]), (mmp.PlanFileManifestEntry(rel, 100, fake_shv),))
        m_a = mmp.PlanSourceManifest("mod_a", mmp._compute_manifest_sha256([mmp.PlanFileManifestEntry(rel, 100, fake_sha)]), (mmp.PlanFileManifestEntry(rel, 100, fake_sha),))
        m_b = mmp.PlanSourceManifest("mod_b", mmp._compute_manifest_sha256([mmp.PlanFileManifestEntry(rel, 100, fake_shb)]), (mmp.PlanFileManifestEntry(rel, 100, fake_shb),))

        loaded = mmp.LoadedMergePlan(
            format_id=mmp.PLAN_FORMAT_ID,
            schema_version=mmp.PLAN_SCHEMA_VERSION,
            fingerprint_version=mmp.FINGERPRINT_VERSION,
            saved_at="2026-01-01T00:00:00Z",
            vanilla=m_v, mod_a=m_a, mod_b=m_b,
            conflicts=tuple(saved_entries), conflict_map=saved_map,
        )
        cur_fp = mm.FilePlan(
            rel_path=rel, category="bin", in_vanilla=True, in_a=True, in_b=True, strategy="merge_bin",
            auto_count=n_obsolete, conflict_count=n_shared + n_added, blocker_count=0, items=cur_items,
        )
        cur_plan = mm.MergePlan(
            vanilla_root=Path("/tmp/v"), vanilla_gamedata=Path("/tmp/v/GameData"),
            mod_a_raw=Path("/tmp/a"), mod_a_root=Path("/tmp/a"),
            mod_b_raw=Path("/tmp/b"), mod_b_root=Path("/tmp/b"),
            romfs_root=None,
            mod_a_files={rel: mm.FileDigest(rel, 100, fake_sha)},
            mod_b_files={rel: mm.FileDigest(rel, 100, fake_shb)},
            vanilla_files={rel: mm.FileDigest(rel, 100, fake_shv)},
            files={rel: cur_fp}, unchanged_files=[], items=cur_items,
            conflicts=cur_conflicts, blockers=[], baseline_notices=[],
        )

        t0 = time.perf_counter()
        rep = mmp.match_merge_plan(loaded, cur_plan, direction=mmp.DIRECTION_DIRECT)
        t_match = time.perf_counter() - t0

        # Simulate rendering all 10,000 rows calling entry_by_conflict_id().get(cid) / get_entry(cid) per row!
        t1 = time.perf_counter()
        hit_cnt = 0
        for cid in cur_conflicts:
            e = rep.entry_by_conflict_id().get(cid)
            if e is not None and rep.get_entry(cid) is e:
                hit_cnt += 1
        t_lookup = time.perf_counter() - t1

        self.assertEqual(hit_cnt, n_shared + n_added)
        self.assertEqual(rep.restored_count, n_shared)
        self.assertEqual(rep.added_count, n_added)
        self.assertEqual(rep.obsolete_count, n_obsolete)
        self.assertTrue(all("采用 A" in oe.reason for oe in rep.obsolete_entries))
        self.assertLess(t_match, 5.0, f"10k match_merge_plan too slow ({t_match:.3f}s)")
        self.assertLess(t_lookup, 1.0, f"10k per-row lookup too slow ({t_lookup:.3f}s)")
        print(
            f"\n[P2-02 10k Perf] 10k current + 5k obsolete: match={t_match*1000:.1f} ms, "
            f"10k per-row lookups={t_lookup*1000:.1f} ms"
        )


# ---------------------------------------------------------------------------
# Codex Review Round 2 Regressions (P1-01, P2-01)
# ---------------------------------------------------------------------------

class TestCodexReviewRound2Regressions(unittest.TestCase):
    def test_01_r2_p1_01_plain_resource_only_romfs_restart_and_zero_byte_json_protection(self) -> None:
        """R2 P1-01: Plain-resource-only RomFS must stay protected after restart, and 0-byte non-plan JSON cannot be overwritten."""
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            mod_a = tdp / "mod_a"
            mod_b = tdp / "mod_b"

            # Exact plain-resource-only layout from Codex reproduction (non-overlapping across A & B so export_merge succeeds)
            _write_bytes(mod_a / "romfs" / "UI" / "Other" / "icon.bntx.zst", b"BNTX_A_V1")
            _write_bytes(mod_a / "romfs" / "Layout" / "Battle" / "data.zst", b"LAYOUT_BATTLE_DATA")
            _write_bytes(mod_a / "romfs" / "UI" / "Other" / "index.json", b"")  # zero-byte existing JSON resource!
            _write_bytes(mod_b / "romfs" / "GameData" / "Other" / "file.txt", b"plain_gamedata_text\n")

            plan = mm.analyze_merge(ROOT, mod_a, mod_b)
            self.assertEqual(plan.blocker_count, 0)
            self.assertEqual(plan.conflict_count, 0)
            choices: dict[str, str] = {}

            # Export via public export_merge (both outer-dir and direct-romfs modes)
            out_outer = tdp / "exported_plain_outer"
            out_outer.mkdir()
            mm.export_merge(plan, choices, out_outer)

            direct_parent = tdp / "exported_plain_direct"
            direct_romfs = direct_parent / "romfs"
            direct_romfs.mkdir(parents=True)
            mm.export_merge(plan, choices, direct_romfs)

            for root_r in (out_outer / "romfs", direct_romfs):
                self.assertEqual((root_r / "UI" / "Other" / "icon.bntx.zst").read_bytes(), b"BNTX_A_V1")
                self.assertEqual((root_r / "Layout" / "Battle" / "data.zst").read_bytes(), b"LAYOUT_BATTLE_DATA")
                self.assertEqual((root_r / "GameData" / "Other" / "file.txt").read_bytes(), b"plain_gamedata_text\n")
                self.assertTrue((root_r / "UI" / "Other" / "index.json").is_file())
                self.assertEqual((root_r / "UI" / "Other" / "index.json").stat().st_size, 0)

            # Symlink aliases to exported romfs
            alias_outer_romfs = tdp / "alias_plain_romfs"
            os.symlink(str(out_outer / "romfs"), str(alias_outer_romfs))

            # Empty directory explicitly named `romfs` (must be protected directly without content whitelist)
            empty_romfs = tdp / "empty_wrapper" / "romfs"
            empty_romfs.mkdir(parents=True)

            # Flat RomFS tree (not named `romfs`) with the same plain resources
            flat_plain = tdp / "flat_plain_mod"
            _write_bytes(flat_plain / "UI" / "Other" / "icon.bntx.zst", b"BNTX_FLAT")
            _write_bytes(flat_plain / "Layout" / "Battle" / "data.zst", b"LAYOUT_FLAT")
            _write_bytes(flat_plain / "GameData" / "Other" / "file.txt", b"FLAT_TEXT")
            _write_bytes(flat_plain / "UI" / "Other" / "index.json", b"")

            # Standalone zero-byte JSON file in an independent directory
            plans_dir = tdp / "plans"
            plans_dir.mkdir()
            zero_existing = plans_dir / "zero_existing.json"
            _write_bytes(zero_existing, b"")

            # Simulate workbench restart: forbidden_dirs=()!
            must_reject = [
                # Outer export wrapper + romfs + all plain-resource subdirs + 0-byte index.json
                out_outer / "plan.json",
                out_outer / "romfs" / "plan.json",
                out_outer / "romfs" / "UI" / "Other" / "plan.json",
                out_outer / "romfs" / "UI" / "Other" / "index.json",
                out_outer / "romfs" / "Layout" / "Battle" / "plan.json",
                out_outer / "romfs" / "GameData" / "Other" / "plan.json",
                out_outer / "romfs" / "CustomNewDir" / "plan.json",
                # Direct romfs export + descendants + 0-byte index.json
                direct_romfs / "plan.json",
                direct_romfs / "UI" / "Other" / "plan.json",
                direct_romfs / "UI" / "Other" / "index.json",
                # Symlink alias to plain-resource romfs
                alias_outer_romfs / "plan.json",
                alias_outer_romfs / "UI" / "Other" / "plan.json",
                alias_outer_romfs / "UI" / "Other" / "index.json",
                # Empty explicit `romfs` dir & descendant (no whitelist dependency)
                empty_romfs / "plan.json",
                empty_romfs / "sub" / "plan.json",
                # Flat RomFS tree containing plain resources
                flat_plain / "plan.json",
                flat_plain / "UI" / "Other" / "plan.json",
                flat_plain / "UI" / "Other" / "index.json",
                flat_plain / "Layout" / "Battle" / "plan.json",
                flat_plain / "GameData" / "Other" / "plan.json",
                # Zero-byte existing non-plan JSON file even in an independent folder!
                zero_existing,
            ]
            for bad_p in must_reject:
                with self.assertRaises(mmp.MergePlanPathError, msg=f"Must reject {bad_p}"):
                    mmp.save_merge_plan_file(plan, choices, bad_p, forbidden_dirs=())

            # Zero-byte files remain intact (0 bytes)
            self.assertEqual((out_outer / "romfs" / "UI" / "Other" / "index.json").stat().st_size, 0)
            self.assertEqual((direct_romfs / "UI" / "Other" / "index.json").stat().st_size, 0)
            self.assertEqual(zero_existing.stat().st_size, 0)

            # Independent sibling directory (even next to direct_parent/romfs) MUST succeed!
            sib_plan = direct_parent / "plans" / "valid_plan.json"
            mmp.save_merge_plan_file(plan, choices, sib_plan, forbidden_dirs=())
            self.assertTrue(sib_plan.is_file())
            # Overwriting an existing valid merge plan file IS still allowed
            mmp.save_merge_plan_file(plan, {}, sib_plan, forbidden_dirs=())
            self.assertEqual(mmp.load_merge_plan_file(sib_plan).chosen_count, 0)

    def test_02_r2_p2_01_direct_romfs_export_vs_outer_dir_and_sibling_plans(self) -> None:
        """R2 P2-01: Direct Desktop/romfs export must NOT widen protection to Desktop, keeping Desktop/plans writable."""
        import mod_global_save as mgs

        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            desktop = tdp / "Desktop"
            desktop_romfs = desktop / "romfs"
            desktop_romfs.mkdir(parents=True)
            outer_export = desktop / "outer_export"
            outer_export.mkdir(parents=True)
            desktop_plans = desktop / "plans"
            desktop_plans.mkdir(parents=True)

            # Also verify a source Mod directly passed as `.../romfs` does not widen to its parent!
            mod_a_holder = tdp / "ModAHolder"
            mod_a_direct_romfs = mod_a_holder / "romfs"
            _write_bytes(mod_a_direct_romfs / "UI" / "Other" / "a.txt", b"a1")
            mod_a = _make_item_mod(mod_a_direct_romfs, {"IID_鉄の剣": {"威力": 10}}, use_romfs_subdir=False)
            mod_b = _make_item_mod(tdp / "mod_b", {"IID_鉄の剣": {"威力": 11}})

            plan = mm.analyze_merge(ROOT, mod_a, mod_b)
            cid = mm.make_conflict_id("GameData/Item.bin", "アイテム", "", "key:IID_鉄の剣", "威力")
            choices = {cid: mm.CHOICE_A}

            # Verify resolve_export_romfs_target distinguishes direct `romfs` vs outer directory
            raw_d, out_d, in_place_d = mgs.resolve_export_romfs_target(desktop_romfs)
            self.assertTrue(in_place_d)
            self.assertEqual((raw_d, out_d), (desktop_romfs, desktop_romfs))

            raw_o, out_o, in_place_o = mgs.resolve_export_romfs_target(outer_export)
            self.assertFalse(in_place_o)
            self.assertEqual((raw_o, out_o), (outer_export, outer_export / "romfs"))

            # Export directly to Desktop/romfs AND to outer Desktop/outer_export
            mm.export_merge(plan, choices, desktop_romfs)
            mm.export_merge(plan, choices, outer_export)
            self.assertTrue((desktop_romfs / "GameData" / "Item.bin").is_file())
            self.assertTrue((outer_export / "romfs" / "GameData" / "Item.bin").is_file())

            alias_desktop_romfs = desktop / "alias_romfs"
            os.symlink(str(desktop_romfs), str(alias_desktop_romfs))
            alias_outer = desktop / "alias_outer"
            os.symlink(str(outer_export), str(alias_outer))

            # 1. With forbidden_dirs=(desktop_romfs,): Desktop/plans/my_plan.json MUST succeed!
            my_plan = desktop_plans / "my_plan.json"
            mmp.save_merge_plan_file(plan, choices, my_plan, forbidden_dirs=(desktop_romfs,))
            self.assertTrue(my_plan.is_file())

            # Sibling plans dir next to direct-romfs source Mod A MUST also succeed!
            mod_a_sib_plan = mod_a_holder / "plans" / "sib_of_moda.json"
            mmp.save_merge_plan_file(plan, choices, mod_a_sib_plan, forbidden_dirs=(desktop_romfs,))
            self.assertTrue(mod_a_sib_plan.is_file())

            # 2. With BOTH historical exports in forbidden_dirs:
            #    - Desktop/plans still succeeds
            #    - Desktop/romfs, Desktop/outer_export (and its non-romfs subdirs), and aliases are ALL blocked!
            mmp.save_merge_plan_file(
                plan,
                choices,
                desktop_plans / "nested" / "my_plan_2.json",
                forbidden_dirs=(desktop_romfs, outer_export),
            )
            self.assertTrue((desktop_plans / "nested" / "my_plan_2.json").is_file())

            for bad_p in (
                desktop_romfs / "plan.json",
                desktop_romfs / "GameData" / "plan.json",
                alias_desktop_romfs / "plan.json",
                alias_desktop_romfs / "GameData" / "plan.json",
                outer_export / "plan.json",
                outer_export / "notes" / "plan.json",
                outer_export / "romfs" / "plan.json",
                alias_outer / "plan.json",
                alias_outer / "notes" / "plan.json",
                alias_outer / "romfs" / "plan.json",
                mod_a_direct_romfs / "plan.json",
            ):
                with self.assertRaises(mmp.MergePlanPathError, msg=f"Must reject {bad_p}"):
                    mmp.save_merge_plan_file(plan, choices, bad_p, forbidden_dirs=(desktop_romfs, outer_export))


if __name__ == "__main__":
    unittest.main()
