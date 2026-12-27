"""test_mod_merge_face.py - Comprehensive Phase 3C Face*.arc.zst three-way merge & GUI acceptance tests."""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import shutil
import struct
import tempfile
import threading
import time
import tkinter as tk
import unittest
from unittest import mock

import gamedata_bin as gb
import game_assets as ga
import merge_adapters as ma
import mod_merge as mm
import mod_merge_face as mmf
import mod_merge_ui as mmui
import mod_session_base as msb
import mod_viewer as mv
import msbt
import person_config as pc

REPO_ROOT = Path(__file__).resolve().parent


def _has_face_fixtures() -> bool:
    return (
        all((REPO_ROOT / rel).is_file() for rel in mmf.FACE_ARC_CANONICAL_RELS)
        and (REPO_ROOT / "GameData" / "Person.bin").is_file()
        and (REPO_ROOT / "GameData" / "AssetTable.bin").is_file()
    )


def _snapshot_dir_digests(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            out[p.relative_to(root).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def _write_bytes(root: Path, rel: str, blob: bytes) -> Path:
    dest = root / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(blob)
    return dest


def _make_minimal_vanilla(
    dest: Path,
    *,
    include_faces: tuple[str, ...] = ("Face.arc.zst",),
    include_bins: tuple[str, ...] = ("Person.bin", "AssetTable.bin", "Reliance.bin", "Job.bin", "Terrain.bin"),
    include_msbt: tuple[str, ...] = ("Person.msbt.zst", "Terrain.msbt.zst"),
    include_terrains: tuple[str, ...] = (),
) -> Path:
    """Create a self-contained temporary vanilla baseline copy (optionally without Face*.arc.zst)."""
    gd = dest / "GameData"
    gd.mkdir(parents=True, exist_ok=True)
    for bname in include_bins:
        src = REPO_ROOT / "GameData" / bname
        if src.is_file():
            shutil.copy2(src, gd / bname)
    for tname in include_terrains:
        src = REPO_ROOT / "GameData" / "Terrains" / tname
        if src.is_file():
            t_dst = gd / "Terrains" / tname
            t_dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, t_dst)
    for mname in include_msbt:
        src = REPO_ROOT / "CNzh" / mname
        if src.is_file():
            m_dst = dest / "Msg" / "CNzh" / mname
            m_dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, m_dst)
    for fname in include_faces:
        src = REPO_ROOT / "Layout" / "Textures" / fname
        if src.is_file():
            f_dst = dest / "Layout" / "Textures" / fname
            f_dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, f_dst)
    return dest


def _clone_parsed_tex(src: mmf.ParsedTexture, new_name: str) -> mmf.ParsedTexture:
    """Clone a frozen vanilla `ParsedTexture` under `new_name` keeping exact pixel data & effective attributes."""
    return mmf.ParsedTexture(
        index=src.index,
        name=new_name,
        flags=src.flags,
        dim=src.dim,
        tile_mode=src.tile_mode,
        swizzle=src.swizzle,
        mip_cnt=src.mip_cnt,
        multisample=src.multisample,
        fmt=src.fmt,
        fmt_name=src.fmt_name,
        access_flags=src.access_flags,
        width=src.width,
        height=src.height,
        depth=src.depth,
        array_len=src.array_len,
        blk_height_log2=src.blk_height_log2,
        image_size=src.image_size,
        alignment=src.alignment,
        comp_sel=src.comp_sel,
        tex_dim=src.tex_dim,
        mip_rel=src.mip_rel,
        tex_rel=src.tex_rel,
        view_rel=src.view_rel,
        rel_mips=src.rel_mips,
        brti_canonical=src.brti_canonical,
        semantic_brti_bytes=src.semantic_brti_bytes,
        extra_brti_tail=src.extra_brti_tail,
        data=src.data,
        data_sha256=src.data_sha256,
        attr_sha256=src.attr_sha256,
        nx_magic=src.nx_magic,
    )


def _pack_face_arc(
    template: mmf.ParsedFaceArc,
    textures: list[mmf.ParsedTexture],
    *,
    other_entries: dict[str, bytes] | None = None,
    zstd_level: int = 3,
    rel_path: str = "Layout/Textures/Face.arc.zst",
) -> bytes:
    bntx = mmf.build_bntx_lossless(template.bntx, textures, rel_path=rel_path)
    entries = dict(template.other_entries if other_entries is None else other_entries)
    entries[mmf.TARGET_BNTX_ENTRY] = bntx
    sarc = mmf.build_sarc_lossless(
        entries,
        align=template.sarc_align,
        sarc_version=template.sarc_version,
        hash_key=template.sarc_hash_key,
    )
    return mmf._compress_zstd(sarc, level=zstd_level)


def _build_section1_mods(
    van_arc: mmf.ParsedFaceArc,
) -> tuple[bytes, bytes, dict[str, mmf.ParsedTexture]]:
    """Build exact GOAL Section 1 Mod A and Mod B Face.arc.zst from a frozen vanilla texture dictionary."""
    frozen: dict[str, mmf.ParsedTexture] = dict(van_arc.bntx.texture_by_name)

    # Mod A: FID_カイ <- FID_アナトリア, FID_アスワン <- FID_カイ, +FID_Phase3C_A <- FID_アナトリア
    a_list: list[mmf.ParsedTexture] = []
    for name in van_arc.bntx.texture_order:
        if name == "FID_カイ":
            a_list.append(_clone_parsed_tex(frozen["FID_アナトリア"], "FID_カイ"))
        elif name == "FID_アスワン":
            a_list.append(_clone_parsed_tex(frozen["FID_カイ"], "FID_アスワン"))
        else:
            a_list.append(frozen[name])
    a_list.append(_clone_parsed_tex(frozen["FID_アナトリア"], "FID_Phase3C_A"))

    # Mod B: FID_イオ <- FID_アレキサンドラ, FID_アスワン <- FID_イオ, +FID_Phase3C_B <- FID_アレキサンドラ
    b_list: list[mmf.ParsedTexture] = []
    for name in van_arc.bntx.texture_order:
        if name == "FID_イオ":
            b_list.append(_clone_parsed_tex(frozen["FID_アレキサンドラ"], "FID_イオ"))
        elif name == "FID_アスワン":
            b_list.append(_clone_parsed_tex(frozen["FID_イオ"], "FID_アスワン"))
        else:
            b_list.append(frozen[name])
    b_list.append(_clone_parsed_tex(frozen["FID_アレキサンドラ"], "FID_Phase3C_B"))

    a_bytes = _pack_face_arc(van_arc, a_list, zstd_level=3)
    b_bytes = _pack_face_arc(van_arc, b_list, zstd_level=3)
    return a_bytes, b_bytes, frozen


def _mutate_tex_brti_field(
    src: mmf.ParsedTexture,
    *,
    offset: int,
    fmt: str,
    new_val: int,
) -> mmf.ParsedTexture:
    """Create a texture copy with one BRTI attribute byte/word altered while keeping raw pixel data identical."""
    raw = bytearray(src.brti_canonical)
    struct.pack_into(fmt, raw, offset, new_val)
    tmp_bntx = mmf.build_bntx_lossless(
        mmf.ParsedBntx(
            version=0x40101,
            bom=0xFEFF,
            align_log=12,
            target_addr=64,
            flag=0,
            nx_magic=src.nx_magic,
            container_name="__Combined",
            mem_pool_off=0x58,
            prefix_header=struct.pack("<Q", 0x58) + bytes(0x150),
            textures=[],
            texture_by_name={},
            texture_order=(),
            resdic_node_count=0,
            resdic_lookup_hits=0,
            rlt_section_count=2,
            rlt_canonical=True,
        ),
        [
            mmf.ParsedTexture(
                **{
                    **src.__dict__,
                    "brti_canonical": bytes(raw),
                }
            )
        ],
    )
    reparsed = mmf.parse_bntx_strict(tmp_bntx, rel_path="tmp.arc.zst", side_label="mut")
    return reparsed.textures[0]


class FaceMergeEngineTests(unittest.TestCase):
    def setUp(self) -> None:
        if not _has_face_fixtures():
            self.skipTest("Local vanilla Face*.arc.zst or GameData fixtures missing")

    def test_01_section1_primary_case_swap_resave_revert_and_immutability(self) -> None:
        """GOAL Section 1 & 5.1: primary example, disk readback of 5 + 203 FIDs, A/B swap, revert omit, resave, immutability."""
        rel = "Layout/Textures/Face.arc.zst"
        van_raw = (REPO_ROOT / rel).read_bytes()
        van_arc = mmf.parse_face_arc_strict(van_raw, rel_path=rel, side_label="vanilla")
        self.assertEqual(len(van_arc.bntx.textures), 206)

        a_bytes, b_bytes, frozen = _build_section1_mods(van_arc)

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            van_dir = _make_minimal_vanilla(t / "vanilla", include_faces=("Face.arc.zst",))
            mod_a = t / "mod_a" / "romfs"
            mod_b = t / "mod_b" / "romfs"
            _write_bytes(mod_a, rel, a_bytes)
            _write_bytes(mod_b, rel, b_bytes)

            van_snap = _snapshot_dir_digests(van_dir)
            a_snap = _snapshot_dir_digests(mod_a)
            b_snap = _snapshot_dir_digests(mod_b)

            plan = mm.analyze_merge(van_dir, t / "mod_a", t / "mod_b")
            self.assertEqual(plan.total_files_count, 1)
            self.assertEqual(plan.auto_count, 4)
            self.assertEqual(plan.conflict_count, 1)
            self.assertEqual(plan.blocker_count, 0)
            self.assertEqual(plan.files[rel].category, "face")

            cid = mmf.make_face_conflict_id(rel, mmf.TARGET_BNTX_ENTRY, "FID_アスワン")
            self.assertIn(cid, plan.conflicts)
            self.assertEqual(plan.conflicts[cid].table, "头像")
            self.assertEqual(plan.conflicts[cid].group, "Face")
            self.assertIn("FID_アスワン", plan.conflicts[cid].row_display)
            self.assertIn("亚丝望", plan.conflicts[cid].row_display)

            # Export 1: choose B for FID_アスワン
            out_b = t / "out_choose_b"
            res_b = mm.export_merge(plan, {cid: mm.CHOICE_B}, out_b)
            self.assertEqual(res_b["written_count"], 1)
            self.assertEqual(res_b["reverted_paths"], [])
            disk_b = out_b / "romfs" / rel
            self.assertTrue(disk_b.is_file())
            parsed_b = mmf.parse_face_arc_strict(
                disk_b.read_bytes(),
                rel_path=rel,
                side_label="out_b",
                require_resdic_lookup=True,
                require_canonical_rlt=True,
            )
            self.assertEqual(len(parsed_b.bntx.textures), 208)
            self.assertEqual(parsed_b.bntx.resdic_lookup_hits, 208)
            self.assertTrue(parsed_b.bntx.rlt_canonical)

            expected_b_map = {
                "FID_カイ": frozen["FID_アナトリア"],
                "FID_イオ": frozen["FID_アレキサンドラ"],
                "FID_アスワン": frozen["FID_イオ"],
                "FID_Phase3C_A": frozen["FID_アナトリア"],
                "FID_Phase3C_B": frozen["FID_アレキサンドラ"],
            }
            for fid, src_tex in expected_b_map.items():
                got = parsed_b.bntx.texture_by_name[fid]
                self.assertEqual(got.data_sha256, src_tex.data_sha256, fid)
                self.assertEqual(got.semantic_attr_key, src_tex.semantic_attr_key, fid)
            unmod_fids = [n for n in van_arc.bntx.texture_order if n not in expected_b_map]
            self.assertEqual(len(unmod_fids), 203)
            for fid in unmod_fids:
                got = parsed_b.bntx.texture_by_name[fid]
                self.assertEqual(got.data_sha256, frozen[fid].data_sha256, fid)
                self.assertEqual(got.semantic_attr_key, frozen[fid].semantic_attr_key, fid)

            # Export 2: re-save same plan after switching choice to BASE
            out_base = t / "out_choose_base"
            res_base = mm.export_merge(plan, {cid: mm.CHOICE_BASE}, out_base)
            self.assertEqual(res_base["written_count"], 1)
            parsed_base = mmf.parse_face_arc_strict(
                (out_base / "romfs" / rel).read_bytes(),
                rel_path=rel,
                side_label="out_base",
                require_resdic_lookup=True,
                require_canonical_rlt=True,
            )
            self.assertEqual(len(parsed_base.bntx.textures), 208)
            diff_between_runs = [
                n for n in parsed_b.bntx.texture_by_name
                if not mmf.textures_semantically_equal(
                    parsed_b.bntx.texture_by_name[n],
                    parsed_base.bntx.texture_by_name[n],
                )
            ]
            self.assertEqual(diff_between_runs, ["FID_アスワン"])
            self.assertEqual(
                parsed_base.bntx.texture_by_name["FID_アスワン"].data_sha256,
                frozen["FID_アスワン"].data_sha256,
            )
            self.assertEqual(
                parsed_base.bntx.texture_by_name["FID_アスワン"].semantic_attr_key,
                frozen["FID_アスワン"].semantic_attr_key,
            )

            # Swap Mod A and Mod B and invert choices -> semantically identical results
            plan_swapped = mm.analyze_merge(van_dir, t / "mod_b", t / "mod_a")
            self.assertEqual(plan_swapped.auto_count, 4)
            self.assertEqual(plan_swapped.conflict_count, 1)
            out_swap_a = t / "out_swap_a"
            mm.export_merge(plan_swapped, {cid: mm.CHOICE_A}, out_swap_a)
            parsed_swap_a = mmf.parse_face_arc_strict(
                (out_swap_a / "romfs" / rel).read_bytes(),
                rel_path=rel,
                side_label="swap_a",
                require_resdic_lookup=True,
                require_canonical_rlt=True,
            )
            self.assertTrue(mmf.arcs_semantically_equal(parsed_b, parsed_swap_a))

            out_swap_base = t / "out_swap_base"
            mm.export_merge(plan_swapped, {cid: mm.CHOICE_BASE}, out_swap_base)
            parsed_swap_base = mmf.parse_face_arc_strict(
                (out_swap_base / "romfs" / rel).read_bytes(),
                rel_path=rel,
                side_label="swap_base",
                require_resdic_lookup=True,
                require_canonical_rlt=True,
            )
            self.assertTrue(mmf.arcs_semantically_equal(parsed_base, parsed_swap_base))

            # Conflict-only revert to BASE -> omitted & recorded in reverted_paths
            only_c_a = [
                _clone_parsed_tex(frozen["FID_カイ"], "FID_アスワン") if n == "FID_アスワン" else frozen[n]
                for n in van_arc.bntx.texture_order
            ]
            only_c_b = [
                _clone_parsed_tex(frozen["FID_イオ"], "FID_アスワン") if n == "FID_アスワン" else frozen[n]
                for n in van_arc.bntx.texture_order
            ]
            _write_bytes(t / "rev_a" / "romfs", rel, _pack_face_arc(van_arc, only_c_a))
            _write_bytes(t / "rev_b" / "romfs", rel, _pack_face_arc(van_arc, only_c_b))
            rev_plan = mm.analyze_merge(van_dir, t / "rev_a", t / "rev_b")
            self.assertEqual(rev_plan.auto_count, 0)
            self.assertEqual(rev_plan.conflict_count, 1)
            out_rev = t / "out_rev"
            rev_res = mm.export_merge(rev_plan, {cid: mm.CHOICE_BASE}, out_rev)
            self.assertEqual(rev_res["written_count"], 0)
            self.assertEqual(rev_res["reverted_paths"], [rel])
            self.assertFalse((out_rev / "romfs" / rel).exists())

            # Input directories remained 100% immutable
            self.assertEqual(_snapshot_dir_digests(van_dir), van_snap)
            self.assertEqual(_snapshot_dir_digests(mod_a), a_snap)
            self.assertEqual(_snapshot_dir_digests(mod_b), b_snap)

    def test_02_five_packs_compression_layout_last_brti_cross_pack_and_fresh_resolver(self) -> None:
        """GOAL Section 4 & 5.2: all 5 packs, no false diff on compression/layout, last-BRTI ops, cross-pack independence, fresh GameAssetResolver."""
        expected_counts = {
            "Layout/Textures/Face.arc.zst": 206,
            "Layout/Textures/Face0.arc.zst": 130,
            "Layout/Textures/Face1.arc.zst": 206,
            "Layout/Textures/Face2.arc.zst": 130,
            "Layout/Textures/Face3.arc.zst": 130,
        }
        all_fids: set[str] = set()
        common_fids: set[str] | None = None
        parsed_van: dict[str, mmf.ParsedFaceArc] = {}

        for rel, exp_cnt in expected_counts.items():
            raw = (REPO_ROOT / rel).read_bytes()
            arc = mmf.parse_face_arc_strict(raw, rel_path=rel, side_label="vanilla")
            self.assertEqual(len(arc.bntx.textures), exp_cnt)
            self.assertEqual(arc.bntx.nx_magic, b"Ounc")
            names = set(arc.bntx.texture_order)
            all_fids.update(names)
            common_fids = names if common_fids is None else (common_fids & names)
            for t in arc.bntx.textures:
                self.assertEqual((t.width, t.height), (350, 350))
                self.assertEqual(t.fmt_name, "BC7_SRGB")
                self.assertEqual(t.mip_cnt, 1)
                self.assertEqual(t.extra_brti_tail, b"")
            parsed_van[rel] = arc

        self.assertEqual(sum(len(a.bntx.textures) for a in parsed_van.values()), 802)
        self.assertEqual(len(all_fids), 206)
        self.assertEqual(len(common_fids or set()), 130)

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            van_dir = _make_minimal_vanilla(
                t / "vanilla",
                include_faces=("Face.arc.zst", "Face0.arc.zst", "Face1.arc.zst", "Face2.arc.zst", "Face3.arc.zst"),
            )
            mod_a = t / "mod_a" / "romfs"
            mod_b = t / "mod_b" / "romfs"

            # 1. Pure compression + texture reorder (moving last BRTI to front!) -> 0 false diffs on Face0
            arc0 = parsed_van["Layout/Textures/Face0.arc.zst"]
            reordered0 = [arc0.bntx.textures[-1], *arc0.bntx.textures[:-1]]
            _write_bytes(mod_a, "Layout/Textures/Face0.arc.zst", _pack_face_arc(arc0, reordered0, zstd_level=1))
            _write_bytes(mod_b, "Layout/Textures/Face0.arc.zst", _pack_face_arc(arc0, list(arc0.bntx.textures), zstd_level=9))

            # 2. Same FID (FID_アスワン) conflicting in BOTH Face1 and Face2 -> independent choices A vs B!
            rel1 = "Layout/Textures/Face1.arc.zst"
            rel2 = "Layout/Textures/Face2.arc.zst"
            arc1 = parsed_van[rel1]
            arc2 = parsed_van[rel2]
            f1_a = [_clone_parsed_tex(arc1.bntx.texture_by_name["FID_カイ"], "FID_アスワン") if x.name == "FID_アスワン" else x for x in arc1.bntx.textures]
            f1_b = [_clone_parsed_tex(arc1.bntx.texture_by_name["FID_イオ"], "FID_アスワン") if x.name == "FID_アスワン" else x for x in arc1.bntx.textures]
            f2_a = [_clone_parsed_tex(arc2.bntx.texture_by_name["FID_カイ"], "FID_アスワン") if x.name == "FID_アスワン" else x for x in arc2.bntx.textures]
            f2_b = [_clone_parsed_tex(arc2.bntx.texture_by_name["FID_イオ"], "FID_アスワン") if x.name == "FID_アスワン" else x for x in arc2.bntx.textures]
            _write_bytes(mod_a, rel1, _pack_face_arc(arc1, f1_a))
            _write_bytes(mod_b, rel1, _pack_face_arc(arc1, f1_b))
            _write_bytes(mod_a, rel2, _pack_face_arc(arc2, f2_a))
            _write_bytes(mod_b, rel2, _pack_face_arc(arc2, f2_b))

            # 3. Last-BRTI delete (A deletes last texture) + append (B appends a new texture) on Face3
            rel3 = "Layout/Textures/Face3.arc.zst"
            arc3 = parsed_van[rel3]
            last_name3 = arc3.bntx.textures[-1].name
            f3_a = list(arc3.bntx.textures[:-1])
            f3_b = [*arc3.bntx.textures, _clone_parsed_tex(arc3.bntx.texture_by_name["FID_カイ"], "FID_Phase3C_Tail")]
            _write_bytes(mod_a, rel3, _pack_face_arc(arc3, f3_a))
            _write_bytes(mod_b, rel3, _pack_face_arc(arc3, f3_b))

            plan = mm.analyze_merge(van_dir, t / "mod_a", t / "mod_b")
            self.assertIn("Layout/Textures/Face0.arc.zst", plan.unchanged_files)
            self.assertNotIn("Layout/Textures/Face0.arc.zst", plan.files)
            self.assertEqual(plan.conflict_count, 2)
            self.assertEqual(plan.auto_count, 2)  # delete last + append tail on Face3

            cid1 = mmf.make_face_conflict_id(rel1, mmf.TARGET_BNTX_ENTRY, "FID_アスワン")
            cid2 = mmf.make_face_conflict_id(rel2, mmf.TARGET_BNTX_ENTRY, "FID_アスワン")
            out_dir = t / "out_multi"
            mm.export_merge(plan, {cid1: mm.CHOICE_A, cid2: mm.CHOICE_B}, out_dir)
            out_romfs = out_dir / "romfs"

            # Verify Face3 has last_name3 removed, FID_Phase3C_Tail appended, and all 129 untouched intact
            p3 = mmf.parse_face_arc_strict(
                (out_romfs / rel3).read_bytes(),
                rel_path=rel3,
                side_label="out3",
                require_resdic_lookup=True,
                require_canonical_rlt=True,
            )
            self.assertNotIn(last_name3, p3.bntx.texture_by_name)
            self.assertIn("FID_Phase3C_Tail", p3.bntx.texture_by_name)
            self.assertEqual(len(p3.bntx.textures), 130)

            # Verify via a brand-new GameAssetResolver with NO vanilla face packs (eliminates fallback hit!)
            gd_only = _make_minimal_vanilla(t / "gd_only", include_faces=())
            resolver = ga.GameAssetResolver(vanilla_root=gd_only, mod_root=out_romfs, romfs_root=None)
            img_f1 = resolver.load_face_portrait("FID_アスワン", expr="Face1")
            img_f2 = resolver.load_face_portrait("FID_アスワン", expr="Face2")
            self.assertIsNotNone(img_f1)
            self.assertIsNotNone(img_f2)
            assert img_f1 is not None and img_f2 is not None
            self.assertEqual(img_f1.source_kind, "mod_face_arc")
            self.assertIn("Face1.arc", img_f1.source_label)
            self.assertEqual(img_f2.source_kind, "mod_face_arc")
            self.assertIn("Face2.arc", img_f2.source_label)
            if ga.can_decode_bntx():
                ref_f1_kai = mmf.decode_parsed_texture_to_pil(arc1.bntx.texture_by_name["FID_カイ"])
                ref_f2_io = mmf.decode_parsed_texture_to_pil(arc2.bntx.texture_by_name["FID_イオ"])
                self.assertEqual(img_f1.pil_image.tobytes(), ref_f1_kai.tobytes())
                self.assertEqual(img_f2.pil_image.tobytes(), ref_f2_io.tobytes())
                self.assertNotEqual(img_f1.pil_image.tobytes(), img_f2.pil_image.tobytes())

    def test_03_add_delete_attributes_extra_sarc_empty_pack_and_person_editor_clone(self) -> None:
        """GOAL Section 5.3: missing side, no vanilla, adds/deletes, delete-vs-modify, empty pack, attr diff, extra SARC, PersonConfig clone."""
        rel = "Layout/Textures/Face.arc.zst"
        van_arc = mmf.parse_face_arc_strict((REPO_ROOT / rel).read_bytes(), rel_path=rel, side_label="vanilla")
        frozen = van_arc.bntx.texture_by_name

        # Small 4-texture custom vanilla archive for fast edge-case combinations
        small_texs = [frozen["FID_カイ"], frozen["FID_イオ"], frozen["FID_アスワン"], frozen["FID_アナトリア"]]
        small_van_bytes = _pack_face_arc(
            van_arc,
            small_texs,
            other_entries={"meta/keep.bin": b"KEEP_ME", "meta/side_a.bin": b"ORIG"},
        )
        small_van = mmf.parse_face_arc_strict(small_van_bytes, rel_path=rel, side_label="small_van")

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            van_dir = _make_minimal_vanilla(t / "vanilla", include_faces=())
            _write_bytes(van_dir, rel, small_van_bytes)

            # (A) Single-sided missing pack: only A has Face.arc.zst (B omits -> inherits vanilla)
            mod_a1 = t / "a1" / "romfs"
            mod_b1 = t / "b1" / "romfs"
            mod_b1.mkdir(parents=True, exist_ok=True)
            _write_bytes(mod_a1, rel, _pack_face_arc(small_van, [*small_texs, _clone_parsed_tex(frozen["FID_アレキサンドラ"], "FID_OnlyA")]))
            p1 = mm.analyze_merge(van_dir, t / "a1", t / "b1")
            self.assertEqual(p1.auto_count, 1)
            self.assertEqual(p1.conflict_count, 0)
            mm.export_merge(p1, {}, t / "out_a1")
            rp1 = mmf.parse_face_arc_strict((t / "out_a1" / "romfs" / rel).read_bytes(), rel_path=rel, side_label="o1")
            self.assertIn("FID_OnlyA", rp1.bntx.texture_by_name)

            # (B) No vanilla pack: single-side ok, both-same ok, both-different BLOCKED
            van_no_face = _make_minimal_vanilla(t / "van_no_face", include_faces=())
            nb_a = _pack_face_arc(small_van, small_texs, zstd_level=1)
            nb_b_same = _pack_face_arc(small_van, small_texs, zstd_level=9)
            nb_b_diff = _pack_face_arc(small_van, small_texs[:3], zstd_level=3)
            _write_bytes(t / "nv_a" / "romfs", rel, nb_a)
            _write_bytes(t / "nv_empty" / "romfs", "GameData/dummy.txt", b"x")
            _write_bytes(t / "nv_b_same" / "romfs", rel, nb_b_same)
            _write_bytes(t / "nv_b_diff" / "romfs", rel, nb_b_diff)

            p_nv_single = mm.analyze_merge(van_no_face, t / "nv_a", t / "nv_empty")
            self.assertEqual(p_nv_single.blocker_count, 0)
            p_nv_same = mm.analyze_merge(van_no_face, t / "nv_a", t / "nv_b_same")
            self.assertEqual(p_nv_same.blocker_count, 0)
            self.assertEqual(p_nv_same.files[rel].strategy, "copy_same")
            p_nv_diff = mm.analyze_merge(van_no_face, t / "nv_a", t / "nv_b_diff")
            self.assertEqual(p_nv_diff.blocker_count, 1)
            self.assertIn("RomFS", p_nv_diff.blockers[0].reason)

            # (C) Same-value add, diff-value add (BASE drops!), single/both delete, delete-vs-modify (A/B/BASE),
            #     same pixel bytes with different comp_sel attribute, and extra SARC preservation!
            # Change comp_sel (offset 0x58) on FID_アナトリア from 0x05040302 (RGBA) to 0x05020304 (BGRA)
            ana_diff_attr = _mutate_tex_brti_field(frozen["FID_アナトリア"], offset=0x58, fmt="<I", new_val=0x05020304)
            self.assertEqual(ana_diff_attr.data_sha256, frozen["FID_アナトリア"].data_sha256)
            self.assertNotEqual(ana_diff_attr.attr_sha256, frozen["FID_アナトリア"].attr_sha256)

            # Mod A:
            # - FID_カイ: deleted (both delete -> auto)
            # - FID_イオ: deleted (vs B modified -> conflict!)
            # - FID_アスワン: unchanged
            # - FID_アナトリア: attr-only modified (comp_sel changed -> auto_a!)
            # - FID_SameAdd: added (same in A & B)
            # - FID_DiffAdd: added (A=カイ, B=イオ -> conflict, BASE drops!)
            # - extra SARC: meta/keep.bin unchanged, meta/side_a.bin modified by A
            a_c_texs = [
                frozen["FID_アスワン"],
                ana_diff_attr,
                _clone_parsed_tex(frozen["FID_アレキサンドラ"], "FID_SameAdd"),
                _clone_parsed_tex(frozen["FID_カイ"], "FID_DiffAdd"),
            ]
            b_c_texs = [
                _clone_parsed_tex(frozen["FID_アレキサンドラ"], "FID_イオ"),
                frozen["FID_アスワン"],
                frozen["FID_アナトリア"],
                _clone_parsed_tex(frozen["FID_アレキサンドラ"], "FID_SameAdd"),
                _clone_parsed_tex(frozen["FID_イオ"], "FID_DiffAdd"),
            ]
            _write_bytes(
                t / "mc_a" / "romfs",
                rel,
                _pack_face_arc(small_van, a_c_texs, other_entries={"meta/keep.bin": b"KEEP_ME", "meta/side_a.bin": b"A_EDIT"}),
            )
            _write_bytes(
                t / "mc_b" / "romfs",
                rel,
                _pack_face_arc(small_van, b_c_texs, other_entries={"meta/keep.bin": b"KEEP_ME", "meta/side_a.bin": b"ORIG"}),
            )

            pc_plan = mm.analyze_merge(van_dir, t / "mc_a", t / "mc_b")
            self.assertEqual(pc_plan.blocker_count, 0)
            cid_io = mmf.make_face_conflict_id(rel, mmf.TARGET_BNTX_ENTRY, "FID_イオ")
            cid_add = mmf.make_face_conflict_id(rel, mmf.TARGET_BNTX_ENTRY, "FID_DiffAdd")
            self.assertEqual(set(pc_plan.conflicts), {cid_io, cid_add})
            self.assertTrue(pc_plan.conflicts[cid_add].base_absent)
            self.assertFalse(pc_plan.conflicts[cid_io].base_absent)

            # Check attr-only diff is detected on FID_アナトリア
            ana_item = next(it for it in pc_plan.items if it.row_key == "FID_アナトリア")
            self.assertIn("通道映射", (ana_item.face_meta or {}).get("diff_attrs", ()))

            # Test delete-vs-modify = A (delete), DiffAdd = BASE (drop!)
            mm.export_merge(pc_plan, {cid_io: mm.CHOICE_A, cid_add: mm.CHOICE_BASE}, t / "out_mc1")
            rp_mc1 = mmf.parse_face_arc_strict(
                (t / "out_mc1" / "romfs" / rel).read_bytes(),
                rel_path=rel,
                side_label="mc1",
                require_resdic_lookup=True,
                require_canonical_rlt=True,
            )
            self.assertNotIn("FID_カイ", rp_mc1.bntx.texture_by_name)
            self.assertNotIn("FID_イオ", rp_mc1.bntx.texture_by_name)
            self.assertNotIn("FID_DiffAdd", rp_mc1.bntx.texture_by_name)
            self.assertIn("FID_SameAdd", rp_mc1.bntx.texture_by_name)
            self.assertEqual(rp_mc1.bntx.texture_by_name["FID_アナトリア"].comp_sel, 0x05020304)
            self.assertEqual(rp_mc1.other_entries["meta/keep.bin"], b"KEEP_ME")
            self.assertEqual(rp_mc1.other_entries["meta/side_a.bin"], b"A_EDIT")

            # Test delete-vs-modify = B (keep B's mod) and BASE (restore vanilla)
            mm.export_merge(pc_plan, {cid_io: mm.CHOICE_B, cid_add: mm.CHOICE_A}, t / "out_mc2")
            rp_mc2 = mmf.parse_face_arc_strict((t / "out_mc2" / "romfs" / rel).read_bytes(), rel_path=rel, side_label="mc2")
            self.assertEqual(rp_mc2.bntx.texture_by_name["FID_イオ"].data_sha256, frozen["FID_アレキサンドラ"].data_sha256)
            self.assertEqual(rp_mc2.bntx.texture_by_name["FID_DiffAdd"].data_sha256, frozen["FID_カイ"].data_sha256)

            mm.export_merge(pc_plan, {cid_io: mm.CHOICE_BASE, cid_add: mm.CHOICE_B}, t / "out_mc3")
            rp_mc3 = mmf.parse_face_arc_strict((t / "out_mc3" / "romfs" / rel).read_bytes(), rel_path=rel, side_label="mc3")
            self.assertEqual(rp_mc3.bntx.texture_by_name["FID_イオ"].data_sha256, frozen["FID_イオ"].data_sha256)
            self.assertEqual(rp_mc3.bntx.texture_by_name["FID_DiffAdd"].data_sha256, frozen["FID_イオ"].data_sha256)

            # (D) Extra SARC conflict -> BLOCKED
            _write_bytes(
                t / "ex_b" / "romfs",
                rel,
                _pack_face_arc(small_van, small_texs, other_entries={"meta/keep.bin": b"KEEP_ME", "meta/side_a.bin": b"B_EDIT"}),
            )
            p_ex = mm.analyze_merge(van_dir, t / "mc_a", t / "ex_b")
            self.assertGreater(p_ex.blocker_count, 0)
            self.assertTrue(any("meta/side_a.bin" in b.reason for b in p_ex.blockers))

            # (E) Deletion emptying archive completely -> builds valid 0-texture BNTX, NEVER omits/resurrects vanilla!
            two_van_bytes = _pack_face_arc(van_arc, [frozen["FID_カイ"], frozen["FID_イオ"]], other_entries={})
            van_two = _make_minimal_vanilla(t / "van_two", include_faces=())
            _write_bytes(van_two, rel, two_van_bytes)
            two_parsed = mmf.parse_face_arc_strict(two_van_bytes, rel_path=rel, side_label="two")
            _write_bytes(t / "emp_a" / "romfs", rel, _pack_face_arc(two_parsed, [frozen["FID_イオ"]], other_entries={}))
            _write_bytes(t / "emp_b" / "romfs", rel, _pack_face_arc(two_parsed, [frozen["FID_カイ"]], other_entries={}))
            p_emp = mm.analyze_merge(van_two, t / "emp_a", t / "emp_b")
            self.assertEqual(p_emp.blocker_count, 0)
            self.assertEqual(p_emp.auto_count, 2)
            emp_res = mm.export_merge(p_emp, {}, t / "out_emp")
            self.assertEqual(emp_res["written_count"], 1)
            self.assertEqual(emp_res["reverted_paths"], [])
            rp_emp = mmf.parse_face_arc_strict(
                (t / "out_emp" / "romfs" / rel).read_bytes(),
                rel_path=rel,
                side_label="emp_out",
                require_resdic_lookup=True,
                require_canonical_rlt=True,
            )
            self.assertEqual(len(rp_emp.bntx.textures), 0)

            # (F) PersonConfigSession cloned FID coexists cleanly with Mod B's added FID!
            van_full = _make_minimal_vanilla(
                t / "van_full",
                include_faces=("Face.arc.zst",),
                include_bins=("Person.bin", "Growth.bin", "AssetTable.bin", "Profile.bin", "Reliance.bin", "Costume.bin", "Job.bin", "Terrain.bin"),
            )
            sess = pc.PersonConfigSession(van_full, romfs_root=van_full)
            sess.forked_fid_sources["FID_ClonedHero"] = "FID_カイ"
            # Add appearance row so _build_forked_face_arc_writes considers it active
            app_tbl = sess.asset_appearance_table()
            src_app = next(r for r in app_tbl.rows if r.key == "FID_カイ")
            cloned_app = copy.deepcopy(src_app)
            cloned_app.key = "FID_ClonedHero"
            cloned_app.idx = len(app_tbl.rows)
            app_tbl.rows.append(cloned_app)
            pe_mod_a = t / "pe_mod_a" / "romfs"
            writes, _cnt, _warns = sess._build_forked_face_arc_writes(pe_mod_a)
            for wp, wblob in writes:
                wp.parent.mkdir(parents=True, exist_ok=True)
                wp.write_bytes(wblob)
            self.assertTrue((pe_mod_a / rel).is_file())

            pe_mod_b = t / "pe_mod_b" / "romfs"
            _write_bytes(
                pe_mod_b,
                rel,
                _pack_face_arc(van_arc, [*van_arc.bntx.textures, _clone_parsed_tex(frozen["FID_イオ"], "FID_OtherModAdd")]),
            )
            p_pe = mm.analyze_merge(van_full, t / "pe_mod_a", t / "pe_mod_b")
            self.assertEqual(p_pe.blocker_count, 0)
            self.assertEqual(p_pe.conflict_count, 0)
            self.assertEqual(p_pe.auto_count, 2)
            mm.export_merge(p_pe, {}, t / "out_pe")
            rp_pe = mmf.parse_face_arc_strict(
                (t / "out_pe" / "romfs" / rel).read_bytes(),
                rel_path=rel,
                side_label="pe_out",
                require_resdic_lookup=True,
                require_canonical_rlt=True,
            )
            self.assertIn("FID_ClonedHero", rp_pe.bntx.texture_by_name)
            self.assertIn("FID_OtherModAdd", rp_pe.bntx.texture_by_name)
            self.assertEqual(len(rp_pe.bntx.textures), 208)

    def test_04_baseline_romfs_casing_drift_and_mixed_export(self) -> None:
        """GOAL Section 5.4: GameData-only + external RomFS (outer & inner), case variants, baseline drift/swap guard, mixed export."""
        rel = "Layout/Textures/Face.arc.zst"
        van_arc = mmf.parse_face_arc_strict((REPO_ROOT / rel).read_bytes(), rel_path=rel, side_label="vanilla")
        a_bytes, b_bytes, frozen = _build_section1_mods(van_arc)

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            # GameData-only vanilla (NO Face.arc.zst inside vanilla!)
            van_gd_only = _make_minimal_vanilla(
                t / "van_gd_only",
                include_faces=(),
                include_terrains=("Tr005.txt",),
            )
            # External read-only RomFS with outer/romfs/Layout/Textures/Face.arc.zst
            ext_outer = t / "ext_romfs_outer"
            ext_inner = ext_outer / "romfs"
            _write_bytes(ext_inner, rel, (REPO_ROOT / rel).read_bytes())

            # Case variants in Mod A and Mod B
            _write_bytes(t / "case_a" / "romfs", "layout/textures/face.arc.zst", a_bytes)
            _write_bytes(t / "case_b" / "romfs", "Layout/TEXTURES/FACE.ARC.ZST", b_bytes)

            # Works with BOTH outer dir and inner romfs dir
            for romfs_arg in (ext_outer, ext_inner):
                plan = mm.analyze_merge(van_gd_only, t / "case_a", t / "case_b", romfs_root=romfs_arg)
                self.assertEqual(plan.blocker_count, 0)
                self.assertEqual(plan.auto_count, 4)
                self.assertEqual(plan.conflict_count, 1)
                self.assertEqual(plan.face_baseline_records[rel].tier, "romfs")

            # Guard: export_merge must NOT silently swap romfs_root
            plan_ext = mm.analyze_merge(van_gd_only, t / "case_a", t / "case_b", romfs_root=ext_outer)
            cid = mmf.make_face_conflict_id(rel, mmf.TARGET_BNTX_ENTRY, "FID_アスワン")
            other_romfs = t / "other_romfs"
            other_romfs.mkdir()
            with self.assertRaises(mm.MergeStaleInputError):
                mm.export_merge(plan_ext, {cid: mm.CHOICE_B}, t / "out_swap_fail", romfs_root=other_romfs)

            # Guard: romfs_root overlapping Mod A -> MergeInputError
            with self.assertRaises(mm.MergeInputError):
                mm.analyze_merge(van_gd_only, t / "case_a", t / "case_b", romfs_root=t / "case_a")

            # Guard: source ambiguity (two distinct files in ext_outer and ext_outer/romfs) -> blocker
            ambig_outer = t / "ambig_romfs"
            _write_bytes(ambig_outer, rel, (REPO_ROOT / rel).read_bytes())
            _write_bytes(ambig_outer / "romfs", rel, a_bytes)
            p_ambig = mm.analyze_merge(van_gd_only, t / "case_a", t / "case_b", romfs_root=ambig_outer)
            self.assertEqual(p_ambig.blocker_count, 1)
            self.assertIn("来源歧义", p_ambig.blockers[0].reason)

            # Guard: newly appearing higher-priority pack in romfs_root after analysis -> MergeStaleInputError
            van_with_face = _make_minimal_vanilla(t / "van_with_face", include_faces=("Face.arc.zst",))
            empty_romfs = t / "empty_romfs"
            empty_romfs.mkdir()
            plan_low = mm.analyze_merge(van_with_face, t / "case_a", t / "case_b", romfs_root=empty_romfs)
            self.assertEqual(plan_low.face_baseline_records[rel].tier, "vanilla")
            # Now drop a higher-priority Face.arc.zst into empty_romfs
            _write_bytes(empty_romfs, rel, (REPO_ROOT / rel).read_bytes())
            with self.assertRaises(mm.MergeStaleInputError):
                mm.export_merge(plan_low, {cid: mm.CHOICE_B}, t / "out_prio_drift")

            # Guard: modifying baseline pack in romfs_root after analysis -> MergeStaleInputError
            _write_bytes(ext_inner, rel, a_bytes)
            with self.assertRaises(mm.MergeStaleInputError):
                mm.export_merge(plan_ext, {cid: mm.CHOICE_B}, t / "out_mut_drift")
            # Restore ext_inner
            _write_bytes(ext_inner, rel, (REPO_ROOT / rel).read_bytes())

            # Verify exporting from case-variant Mod A/B writes canonical Layout/Textures/Face.arc.zst
            out_case = t / "out_case_export"
            case_res = mm.export_merge(plan_ext, {cid: mm.CHOICE_B}, out_case)
            self.assertEqual(case_res["written_count"], 1)
            self.assertTrue((out_case / "romfs" / rel).is_file())

            # Mixed export: Person.bin + AssetTable.bin + MSBT + Terrain + Face + non-target resources
            mix_a = t / "mix_a" / "romfs"
            mix_b = t / "mix_b" / "romfs"

            # Person.bin (A edits HP of row 0, B edits 力 of row 0 -> auto merge)
            p_van = gb.read_bin(van_gd_only / "GameData" / "Person.bin")
            p_a = copy.deepcopy(p_van)
            p_b = copy.deepcopy(p_van)
            p_a.table("個人").rows[0].values["HP"] = int(p_van.table("個人").rows[0].values["HP"]) + 3
            p_b.table("個人").rows[0].values["力"] = int(p_van.table("個人").rows[0].values["力"]) + 2
            _write_bytes(mix_a, "GameData/Person.bin", gb.write_bin(p_a))
            _write_bytes(mix_b, "GameData/Person.bin", gb.write_bin(p_b))

            # AssetTable.bin (A edits EyeLevelX on row 1, B edits EyeLevelY on row 1 -> auto merge)
            at_van = gb.read_bin(van_gd_only / "GameData" / "AssetTable.bin")
            at_a = copy.deepcopy(at_van)
            at_b = copy.deepcopy(at_van)
            app_a = at_a.table("容姿情報").rows[1]
            app_b = at_b.table("容姿情報").rows[1]
            app_a.values["EyeLevelX"] = float(app_a.values["EyeLevelX"]) + 0.5
            app_b.values["EyeLevelY"] = float(app_b.values["EyeLevelY"]) + 0.5
            _write_bytes(mix_a, "GameData/AssetTable.bin", gb.write_bin(at_a))
            _write_bytes(mix_b, "GameData/AssetTable.bin", gb.write_bin(at_b))

            # MSBT (A edits label 0, B edits label 1)
            m_rel = "Msg/CNzh/Person.msbt.zst"
            m_van = msbt.load_doc_bytes((van_gd_only / m_rel).read_bytes(), compressed=True)
            m_lbls = sorted(m_van.labels)
            m_a = copy.deepcopy(m_van)
            m_b = copy.deepcopy(m_van)
            m_a.txt_entries[m_a.labels[m_lbls[0]]] = "混合A".encode("utf-8") + b"\x00"
            m_b.txt_entries[m_b.labels[m_lbls[1]]] = "混合B".encode("utf-8") + b"\x00"
            _write_bytes(mix_a, m_rel, msb.compress_msbt_doc(m_a))
            _write_bytes(mix_b, m_rel, msb.compress_msbt_doc(m_b))

            # Terrain (A edits slot 0, B edits slot 1)
            tr_rel = "GameData/Terrains/Tr005.txt"
            tr_van = json.loads((van_gd_only / tr_rel).read_text(encoding="utf-8"))
            tr_a = copy.deepcopy(tr_van)
            tr_b = copy.deepcopy(tr_van)
            tr_a["unders"][14 * 32 + 5] = "TID_森"
            tr_b["unders"][14 * 32 + 7] = "TID_壁"
            _write_bytes(mix_a, tr_rel, json.dumps(tr_a, ensure_ascii=False).encode("utf-8"))
            _write_bytes(mix_b, tr_rel, json.dumps(tr_b, ensure_ascii=False).encode("utf-8"))

            # Face + non-target single-side resources (FaceExtra, Icon_System, UI/Face, other dir Face.arc.zst stay on generic resource rule)
            _write_bytes(mix_a, rel, a_bytes)
            _write_bytes(mix_b, rel, b_bytes)
            _write_bytes(mix_a, "Layout/Textures/FaceExtra.arc.zst", b"EXTRA_A")
            _write_bytes(mix_a, "Layout/Textures/Icon_System.arc.zst", b"ICON_A")
            _write_bytes(mix_a, "UI/Face/000/000.bntx.zst", b"SPINE_A")
            _write_bytes(mix_a, "OtherDir/Face.arc.zst", b"OTHER_A")

            mix_plan = mm.analyze_merge(van_gd_only, t / "mix_a", t / "mix_b", romfs_root=ext_outer)
            self.assertEqual(mix_plan.blocker_count, 0)
            for non_target_rel in (
                "Layout/Textures/FaceExtra.arc.zst",
                "Layout/Textures/Icon_System.arc.zst",
                "UI/Face/000/000.bntx.zst",
                "OtherDir/Face.arc.zst",
            ):
                self.assertEqual(mix_plan.files[non_target_rel].category, "resource", non_target_rel)
            self.assertEqual(mix_plan.files[rel].category, "face")
            out_mix = t / "out_mix"
            mix_res = mm.export_merge(mix_plan, {cid: mm.CHOICE_B}, out_mix)
            self.assertIn("头像", mix_res["validation_summary"])
            out_romfs_mix = out_mix / "romfs"
            self.assertEqual((out_romfs_mix / "Layout/Textures/FaceExtra.arc.zst").read_bytes(), b"EXTRA_A")
            self.assertTrue((out_romfs_mix / rel).is_file())
            # Verify every mixed category retained both A and B edits on disk
            out_p_bf = gb.read_bin(out_romfs_mix / "GameData/Person.bin")
            self.assertEqual(int(out_p_bf.table("個人").rows[0].values["HP"]), int(p_van.table("個人").rows[0].values["HP"]) + 3)
            self.assertEqual(int(out_p_bf.table("個人").rows[0].values["力"]), int(p_van.table("個人").rows[0].values["力"]) + 2)
            out_at_bf = gb.read_bin(out_romfs_mix / "GameData/AssetTable.bin")
            self.assertAlmostEqual(float(out_at_bf.table("容姿情報").rows[1].values["EyeLevelX"]), float(at_van.table("容姿情報").rows[1].values["EyeLevelX"]) + 0.5)
            self.assertAlmostEqual(float(out_at_bf.table("容姿情報").rows[1].values["EyeLevelY"]), float(at_van.table("容姿情報").rows[1].values["EyeLevelY"]) + 0.5)
            out_m_doc = msbt.load_doc_bytes((out_romfs_mix / m_rel).read_bytes(), compressed=True)
            self.assertEqual(out_m_doc.txt_entries[out_m_doc.labels[m_lbls[0]]], "混合A".encode("utf-8") + b"\x00")
            self.assertEqual(out_m_doc.txt_entries[out_m_doc.labels[m_lbls[1]]], "混合B".encode("utf-8") + b"\x00")
            out_tr_obj = json.loads((out_romfs_mix / tr_rel).read_text(encoding="utf-8"))
            self.assertEqual(out_tr_obj["unders"][14 * 32 + 5], "TID_森")
            self.assertEqual(out_tr_obj["unders"][14 * 32 + 7], "TID_壁")
            out_face_parsed = mmf.parse_face_arc_strict(
                (out_romfs_mix / rel).read_bytes(),
                rel_path=rel,
                side_label="mix_face",
                require_resdic_lookup=True,
                require_canonical_rlt=True,
            )
            self.assertEqual(len(out_face_parsed.bntx.textures), 208)
            self.assertEqual(out_face_parsed.bntx.texture_by_name["FID_アスワン"].data_sha256, frozen["FID_イオ"].data_sha256)

            # Conflicting non-target resource (FaceExtra.arc.zst different in A & B) becomes a plain resource conflict (no Face takeover)
            _write_bytes(mix_b, "Layout/Textures/FaceExtra.arc.zst", b"EXTRA_B")
            mix_blk_plan = mm.analyze_merge(van_gd_only, t / "mix_a", t / "mix_b", romfs_root=ext_outer)
            self.assertEqual(mix_blk_plan.blocker_count, 0)
            extra_fp = mix_blk_plan.files["Layout/Textures/FaceExtra.arc.zst"]
            extra_cid = mm.make_resource_conflict_id("Layout/Textures/FaceExtra.arc.zst")
            self.assertEqual(extra_fp.category, "resource")
            self.assertEqual(extra_fp.strategy, "choose_resource")
            self.assertEqual(extra_fp.conflict_count, 1)
            self.assertEqual(extra_fp.blocker_count, 0)
            self.assertIn(extra_cid, mix_blk_plan.conflicts)
            self.assertNotIn("Layout/Textures/FaceExtra.arc.zst", mix_blk_plan.face_baseline_records)

    def test_05_strict_validation_broken_resdic_readback_tamper_and_cancel_retry(self) -> None:
        """GOAL Section 5.5: corrupt inputs, broken ResDic, tamper abort on readback, read-only overlap, cancel & retry."""
        rel = "Layout/Textures/Face.arc.zst"
        van_raw = (REPO_ROOT / rel).read_bytes()
        van_arc = mmf.parse_face_arc_strict(van_raw, rel_path=rel, side_label="vanilla")
        small_texs = list(van_arc.bntx.textures[:4])
        small_van_zst = _pack_face_arc(van_arc, small_texs, other_entries={"extra/info.bin": b"INFO_V1"})
        small_van = mmf.parse_face_arc_strict(small_van_zst, rel_path=rel, side_label="small_van")

        # 1. Truncated Zstd frame
        with self.assertRaises(mmf.FaceBlockError) as c1:
            mmf.parse_face_arc_strict(small_van_zst[:-10], rel_path=rel, side_label="Mod A")
        self.assertIn("Mod A", c1.exception.reason)

        # 2. Trailing garbage after Zstd frame
        with self.assertRaises(mmf.FaceBlockError):
            mmf.parse_face_arc_strict(small_van_zst + b"JUNK", rel_path=rel, side_label="Mod A")

        # 3. Duplicate SARC entry name (hand-craft SFAT with 2 identical name offsets)
        sarc_raw = bytearray(mmf._decompress_zstd_strict(small_van_zst, rel_path=rel, side_label="t"))
        # Build 2-node SARC with identical name "timg/__Combined.bntx"
        bntx_blob = small_van.sarc_entries[mmf.TARGET_BNTX_ENTRY]
        dup_sarc = bytearray()
        sfnt = mmf.TARGET_BNTX_ENTRY.encode("utf-8") + b"\x00"
        sfnt += b"\x00" * ((-len(sfnt)) % 4)
        nh = mmf._hash_sarc_name(mmf.TARGET_BNTX_ENTRY)
        data_off = 0x1000
        dup_sarc.extend(struct.pack("<4sHHIII", b"SARC", 0x14, 0xFEFF, data_off + len(bntx_blob), data_off, 0x100))
        dup_sarc.extend(struct.pack("<4sHHI", b"SFAT", 0x0C, 2, 0x65))
        dup_sarc.extend(struct.pack("<IIII", nh, 0x01000000, 0, len(bntx_blob)))
        dup_sarc.extend(struct.pack("<IIII", nh, 0x01000000, 0, len(bntx_blob)))
        dup_sarc.extend(struct.pack("<4sHH", b"SFNT", 0x08, 0))
        dup_sarc.extend(sfnt)
        dup_sarc.extend(b"\x00" * (data_off - len(dup_sarc)))
        dup_sarc.extend(bntx_blob)
        with self.assertRaises(mmf.FaceBlockError) as c3:
            mmf.parse_sarc_strict(bytes(dup_sarc), rel_path=rel, side_label="Mod A")
        self.assertIn("重复内部路径", c3.exception.reason)

        # 4. Duplicate texture name inside BNTX (patch tex[1].name_p to equal tex[0].name_p)
        b_dup = bytearray(bntx_blob)
        info_off = struct.unpack_from("<Q", b_dup, 0x28)[0]
        bo0 = struct.unpack_from("<Q", b_dup, info_off)[0]
        bo1 = struct.unpack_from("<Q", b_dup, info_off + 8)[0]
        name0 = struct.unpack_from("<Q", b_dup, bo0 + 0x60)[0]
        struct.pack_into("<Q", b_dup, bo1 + 0x60, name0)
        with self.assertRaises(mmf.FaceBlockError) as c4:
            mmf.parse_bntx_strict(bytes(b_dup), rel_path=rel, side_label="Mod A")
        self.assertIn("重复贴图名", c4.exception.reason)

        # 5. Out-of-bounds image_size
        b_oob = bytearray(bntx_blob)
        struct.pack_into("<I", b_oob, bo0 + 0x50, 0x3FFFFFFF)
        with self.assertRaises(mmf.FaceBlockError) as c5:
            mmf.parse_bntx_strict(bytes(b_oob), rel_path=rel, side_label="Mod A")
        self.assertIn("BRTD 边界", c5.exception.reason)

        # 6. Broken _DIC link (swap left/right of root child -> lookup fails on rebuilt BNTX!)
        b_dic = bytearray(bntx_blob)
        dict_off = struct.unpack_from("<Q", b_dic, 0x38)[0]
        root_l = struct.unpack_from("<H", b_dic, dict_off + 8 + 4)[0]
        node_off = dict_off + 8 + root_l * 16
        rref, rl, rr = struct.unpack_from("<iHH", b_dic, node_off)
        struct.pack_into("<iHH", b_dic, node_off, rref, rr, rl)
        with self.assertRaises(mmf.FaceBlockError) as c6:
            mmf.parse_bntx_strict(bytes(b_dic), rel_path=rel, side_label="rebuilt", require_resdic_lookup=True)
        self.assertIn("_DIC 按名查找失败", c6.exception.reason)

        # 7. Broken _DIC unreachable node (set left=right=0 on root child)
        b_unreach = bytearray(bntx_blob)
        struct.pack_into("<iHH", b_unreach, node_off, rref, 0, 0)
        with self.assertRaises(mmf.FaceBlockError) as c7:
            mmf.parse_bntx_strict(bytes(b_unreach), rel_path=rel, side_label="Mod A")
        self.assertIn("不可达", c7.exception.reason)

        # 8. Corrupted _RLT (zero out entry_cnt of sec 0)
        b_rlt = bytearray(bntx_blob)
        rlt_off = struct.unpack_from("<I", b_rlt, 0x18)[0]
        struct.pack_into("<I", b_rlt, rlt_off + 0x10 + 20, 0)
        with self.assertRaises(mmf.FaceBlockError) as c8:
            mmf.parse_bntx_strict(bytes(b_rlt), rel_path=rel, side_label="Mod A")
        self.assertIn("_RLT", c8.exception.reason)

        # 9. Invalid input rejected even on single-sided whole-pack reuse
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            van_no_face = _make_minimal_vanilla(t / "van_nf", include_faces=())
            _write_bytes(t / "bad_a" / "romfs", rel, small_van_zst[:-15])
            (t / "ok_b" / "romfs").mkdir(parents=True)
            p_bad = mm.analyze_merge(van_no_face, t / "bad_a", t / "ok_b")
            self.assertEqual(p_bad.blocker_count, 1)

            # 10. Tamper tests on independent disk readback (unmodified tex, effective attr, _DIC, extra SARC member)
            van_dir = _make_minimal_vanilla(t / "van_s", include_faces=())
            _write_bytes(van_dir, rel, small_van_zst)
            a_t = [small_texs[0], small_texs[1], small_texs[2], _clone_parsed_tex(small_texs[0], small_texs[3].name)]
            b_t = [small_texs[0], small_texs[1], _clone_parsed_tex(small_texs[1], small_texs[2].name), small_texs[3]]
            _write_bytes(t / "ta" / "romfs", rel, _pack_face_arc(small_van, a_t))
            _write_bytes(t / "tb" / "romfs", rel, _pack_face_arc(small_van, b_t))
            plan = mm.analyze_merge(van_dir, t / "ta", t / "tb")
            self.assertEqual(plan.blocker_count, 0)
            self.assertEqual(plan.conflict_count, 0)

            orig_build = mmf.build_merged_face_arc

            def _tamper_case(mutator, expect_substr: str, out_name: str) -> None:
                def _fake_build(*args, **kwargs):
                    res = orig_build(*args, **kwargs)
                    assert res.zst_bytes is not None
                    res.zst_bytes = mutator(res.zst_bytes)
                    return res

                out_p = t / out_name
                with mock.patch("mod_merge_face.build_merged_face_arc", side_effect=_fake_build):
                    with self.assertRaises(mm.MergeValidationError) as ctx:
                        mm.export_merge(plan, {}, out_p)
                self.assertIn(expect_substr, str(ctx.exception))
                self.assertFalse(out_p.exists())

            def _tamper_unmod_pixel(zst_b: bytes) -> bytes:
                arc = mmf.parse_face_arc_strict(zst_b, rel_path=rel, side_label="tamper")
                t0 = arc.bntx.textures[0]
                bad_data = bytes([t0.data[0] ^ 0xFF]) + t0.data[1:]
                bad_t0 = mmf.ParsedTexture(**{**t0.__dict__, "data": bad_data, "data_sha256": hashlib.sha256(bad_data).hexdigest()})
                return _pack_face_arc(arc, [bad_t0, *arc.bntx.textures[1:]])

            def _tamper_attr(zst_b: bytes) -> bytes:
                arc = mmf.parse_face_arc_strict(zst_b, rel_path=rel, side_label="tamper")
                t0 = _mutate_tex_brti_field(arc.bntx.textures[0], offset=0x58, fmt="<I", new_val=0x05020304)
                return _pack_face_arc(arc, [t0, *arc.bntx.textures[1:]])

            def _tamper_dic(zst_b: bytes) -> bytes:
                sarc_raw_b = mmf._decompress_zstd_strict(zst_b, rel_path=rel, side_label="tamper")
                ents, _ord, sv, hk, al = mmf.parse_sarc_strict(sarc_raw_b, rel_path=rel, side_label="tamper")
                b_arr = bytearray(ents[mmf.TARGET_BNTX_ENTRY])
                doff = struct.unpack_from("<Q", b_arr, 0x38)[0]
                rl0 = struct.unpack_from("<H", b_arr, doff + 12)[0]
                noff = doff + 8 + rl0 * 16
                rr0, l0, r0 = struct.unpack_from("<iHH", b_arr, noff)
                struct.pack_into("<iHH", b_arr, noff, rr0, r0, l0)
                ents[mmf.TARGET_BNTX_ENTRY] = bytes(b_arr)
                return mmf._compress_zstd(mmf.build_sarc_lossless(ents, align=al, sarc_version=sv, hash_key=hk))

            def _tamper_extra(zst_b: bytes) -> bytes:
                arc = mmf.parse_face_arc_strict(zst_b, rel_path=rel, side_label="tamper")
                return _pack_face_arc(arc, arc.bntx.textures, other_entries={"extra/info.bin": b"TAMPERED"})

            _tamper_case(_tamper_unmod_pixel, "原始纹理数据不一致", "out_t_pix")
            _tamper_case(_tamper_attr, "有效属性不一致", "out_t_attr")
            _tamper_case(_tamper_dic, "_DIC 按名查找失败", "out_t_dic")
            _tamper_case(_tamper_extra, "非目标 SARC 成员", "out_t_extra")

            # 11. Read-only RomFS dir overlap, cancel before delivery, failure keeps choices & retries cleanly
            ro_dir = t / "ro_romfs"
            _write_bytes(ro_dir, rel, small_van_zst)
            plan_ro = mm.analyze_merge(van_no_face, t / "ta", t / "tb", romfs_root=ro_dir)
            with self.assertRaises(mm.MergePathError):
                mm.export_merge(plan_ro, {}, ro_dir / "nested_out")

            ev = threading.Event()
            ev.set()
            out_cancel = t / "out_cancel"
            with self.assertRaises(mm.MergeCancelledError):
                mm.export_merge(plan_ro, {}, out_cancel, cancel_event=ev)
            self.assertFalse(out_cancel.exists())

            # Clean retry succeeds
            out_ok = t / "out_retry_ok"
            res_ok = mm.export_merge(plan_ro, {}, out_ok)
            self.assertEqual(res_ok["written_count"], 1)
            self.assertTrue((out_ok / "romfs" / rel).is_file())

    def test_06_review_r1_p1_block_chain_capacity_and_resdic_whole_reuse(self) -> None:
        """Review R1 P1-01, P1-02, P1-03: _STR block chain, texture capacity/mips, and _DIC broken links via public API."""
        rel = "Layout/Textures/Face.arc.zst"
        van_raw = (REPO_ROOT / rel).read_bytes()
        van_arc = mmf.parse_face_arc_strict(van_raw, rel_path=rel, side_label="vanilla")
        small_texs = list(van_arc.bntx.textures[:4])
        small_van_zst = _pack_face_arc(van_arc, small_texs, other_entries={})
        small_van = mmf.parse_face_arc_strict(small_van_zst, rel_path=rel, side_label="small_van")
        base_bntx = small_van.sarc_entries[mmf.TARGET_BNTX_ENTRY]

        def _wrap_bntx(bntx_bytes: bytes) -> bytes:
            sarc = mmf.build_sarc_lossless({mmf.TARGET_BNTX_ENTRY: bntx_bytes}, align=small_van.sarc_align)
            return mmf._compress_zstd(sarc, level=3)

        # --- P1-01: Independent block-chain walk on rebuilt 208-texture Face.arc.zst AND 0-texture empty BNTX ---
        a_bytes, b_bytes, _frozen = _build_section1_mods(van_arc)
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            van_full = _make_minimal_vanilla(t / "van_full", include_faces=("Face.arc.zst",))
            _write_bytes(t / "s1_a" / "romfs", rel, a_bytes)
            _write_bytes(t / "s1_b" / "romfs", rel, b_bytes)
            s1_plan = mm.analyze_merge(van_full, t / "s1_a", t / "s1_b")
            cid = mmf.make_face_conflict_id(rel, mmf.TARGET_BNTX_ENTRY, "FID_アスワン")
            out_s1 = t / "out_s1"
            mm.export_merge(s1_plan, {cid: mm.CHOICE_B}, out_s1)
            rebuilt_sarc = mmf._decompress_zstd_strict((out_s1 / "romfs" / rel).read_bytes(), rel_path=rel, side_label="s1")
            rebuilt_bntx = mmf.parse_sarc_strict(rebuilt_sarc, rel_path=rel, side_label="s1")[0][mmf.TARGET_BNTX_ENTRY]

            str_off = struct.unpack_from("<H", rebuilt_bntx, 0x16)[0]
            rlt_off = struct.unpack_from("<I", rebuilt_bntx, 0x18)[0]
            data_off = struct.unpack_from("<Q", rebuilt_bntx, 0x30)[0]
            info_off = struct.unpack_from("<Q", rebuilt_bntx, 0x28)[0]
            bo0 = struct.unpack_from("<Q", rebuilt_bntx, info_off)[0]
            str_next, str_sz = struct.unpack_from("<IQ", rebuilt_bntx, str_off + 4)
            self.assertEqual(str_next, bo0 - str_off)
            self.assertEqual(str_sz, bo0 - str_off)

            # Walk block chain independently: must visit _STR + 208 BRTI + BRTD = 210 blocks
            pos = str_off
            walked: list[bytes] = []
            while pos < rlt_off and len(walked) < 220:
                mag = rebuilt_bntx[pos : pos + 4]
                nxt, sz = struct.unpack_from("<IQ", rebuilt_bntx, pos + 4)
                walked.append(mag)
                if mag == b"BRTD":
                    self.assertEqual(nxt, 0)
                    self.assertEqual(pos, data_off)
                    break
                self.assertEqual(nxt, sz)
                self.assertGreater(nxt, 0)
                pos += nxt
            self.assertEqual(len(walked), 210)
            self.assertEqual(walked[0], b"_STR")
            self.assertTrue(all(m == b"BRTI" for m in walked[1:-1]))
            self.assertEqual(walked[-1], b"BRTD")

            # Empty 0-texture BNTX block chain: _STR -> BRTD (2 blocks)
            emp_bntx = mmf.build_bntx_lossless(van_arc.bntx, [], rel_path=rel)
            e_str = struct.unpack_from("<H", emp_bntx, 0x16)[0]
            e_data = struct.unpack_from("<Q", emp_bntx, 0x30)[0]
            e_next, e_sz = struct.unpack_from("<IQ", emp_bntx, e_str + 4)
            self.assertEqual(e_next, e_data - e_str)
            self.assertEqual(e_sz, e_data - e_str)
            self.assertEqual(emp_bntx[e_str + e_next : e_str + e_next + 4], b"BRTD")

            # Prepare small vanilla & empty Mod B for public analyze_merge() single-side tests
            van_small = _make_minimal_vanilla(t / "van_small", include_faces=())
            _write_bytes(van_small, rel, small_van_zst)
            empty_b = t / "empty_b" / "romfs"
            empty_b.mkdir(parents=True)

            def _assert_public_blocked(mod_zst: bytes, case_name: str, expect_substr: str) -> None:
                case_a = t / f"case_{case_name}" / "romfs"
                _write_bytes(case_a, rel, mod_zst)
                p = mm.analyze_merge(van_small, t / f"case_{case_name}", t / "empty_b")
                self.assertGreater(p.blocker_count, 0, f"{case_name} should be blocked")
                self.assertTrue(
                    any(expect_substr in b.reason for b in p.blockers),
                    f"{case_name} blockers={ [b.reason for b in p.blockers] } missing {expect_substr!r}",
                )
                with self.assertRaises(mm.MergeBlockedError):
                    mm.export_merge(p, {}, t / f"out_{case_name}")

            # P1-01a: _STR next_blk stops at _DIC instead of BRTI[0] -> blocked via public API
            b_bad_str = bytearray(base_bntx)
            s_off = struct.unpack_from("<H", b_bad_str, 0x16)[0]
            d_off = struct.unpack_from("<Q", b_bad_str, 0x38)[0]
            struct.pack_into("<IQ", b_bad_str, s_off + 4, d_off - s_off, d_off - s_off)
            _assert_public_blocked(_wrap_bntx(bytes(b_bad_str)), "p101_str_dic", "_STR 块链长度错误")

            # P1-01b: First BRTI +0x04 blk_sz set to 0x7FFFFFFF -> blocked via public API
            b_bad_brti = bytearray(base_bntx)
            i_off = struct.unpack_from("<Q", b_bad_brti, 0x28)[0]
            bo_first = struct.unpack_from("<Q", b_bad_brti, i_off)[0]
            struct.pack_into("<I", b_bad_brti, bo_first + 4, 0x7FFFFFFF)
            _assert_public_blocked(_wrap_bntx(bytes(b_bad_brti)), "p101_brti_sz", "BRTI 块头长度不一致")

            # --- P1-02: Corrupted width / image_size / unknown format / tile_mode / mip offset via public API ---
            # Width changed 350 -> 512 with same 180224 B data -> blocked!
            b_bad_w = bytearray(base_bntx)
            struct.pack_into("<I", b_bad_w, bo_first + 0x24, 512)
            _assert_public_blocked(_wrap_bntx(bytes(b_bad_w)), "p102_width_512", "数据容量不足")

            # image_size changed to 16 bytes -> blocked!
            b_bad_sz = bytearray(base_bntx)
            struct.pack_into("<I", b_bad_sz, bo_first + 0x50, 16)
            _assert_public_blocked(_wrap_bntx(bytes(b_bad_sz)), "p102_img_16", "数据容量不足")

            # Unknown format 0x7F06 -> blocked!
            b_bad_fmt = bytearray(base_bntx)
            struct.pack_into("<I", b_bad_fmt, bo_first + 0x1C, 0x7F06)
            _assert_public_blocked(_wrap_bntx(bytes(b_bad_fmt)), "p102_unk_fmt", "未知像素格式")

            # Unknown tile_mode=2 -> blocked!
            b_bad_tile = bytearray(base_bntx)
            struct.pack_into("<H", b_bad_tile, bo_first + 0x12, 2)
            _assert_public_blocked(_wrap_bntx(bytes(b_bad_tile)), "p102_unk_tile", "无法确定数据布局")

            # Non-power-of-2 alignment=300 -> blocked!
            b_bad_align = bytearray(base_bntx)
            struct.pack_into("<I", b_bad_align, bo_first + 0x54, 300)
            _assert_public_blocked(_wrap_bntx(bytes(b_bad_align)), "p102_bad_align", "alignment")

            # Decode guard rejects short buffer & oversized dimensions without silent zero-fill
            short_tex = mmf.ParsedTexture(**{**small_texs[0].__dict__, "data": small_texs[0].data[:64]})
            with self.assertRaises(ValueError):
                mmf.decode_parsed_texture_to_pil(short_tex)
            huge_tex = mmf.ParsedTexture(**{**small_texs[0].__dict__, "width": 8192, "height": 8192})
            with self.assertRaises(ValueError):
                mmf.decode_parsed_texture_to_pil(huge_tex)

            # --- P1-03: Broken _DIC links blocked via public analyze_merge() even on single-side whole-pack reuse ---
            # 1) Swap root child L/R on modified 4-texture pack -> blocked (empty key lands on non-0 + lookup fails)
            mod_texs = [_clone_parsed_tex(small_texs[1], small_texs[0].name), *small_texs[1:]]
            mod_zst = _pack_face_arc(small_van, mod_texs)
            mod_bntx = mmf.parse_sarc_strict(
                mmf._decompress_zstd_strict(mod_zst, rel_path=rel, side_label="m"),
                rel_path=rel,
                side_label="m",
            )[0][mmf.TARGET_BNTX_ENTRY]
            b_dic_root = bytearray(mod_bntx)
            doff = struct.unpack_from("<Q", b_dic_root, 0x38)[0]
            root_l = struct.unpack_from("<H", b_dic_root, doff + 8 + 4)[0]
            noff = doff + 8 + root_l * 16
            rref, rl, rr = struct.unpack_from("<iHH", b_dic_root, noff)
            struct.pack_into("<iHH", b_dic_root, noff, rref, rr, rl)
            _assert_public_blocked(_wrap_bntx(bytes(b_dic_root)), "p103_dic_root", "_DIC")

            # 2) Swap a NON-root internal node L/R (empty key still lands on 0!) -> STILL blocked via public API!
            b_dic_inner = bytearray(mod_bntx)
            inner_idx = None
            for ni in range(1, 5):
                if ni == root_l:
                    continue
                nr, nl, nrr = struct.unpack_from("<iHH", b_dic_inner, doff + 8 + ni * 16)
                # Pick a node whose L/R swap does not break empty-key left-spine if possible, or any non-root internal
                if nl != nrr and nr > rref:
                    inner_idx = ni
                    break
            self.assertIsNotNone(inner_idx)
            assert inner_idx is not None
            ioff = doff + 8 + inner_idx * 16
            ir, il, irr = struct.unpack_from("<iHH", b_dic_inner, ioff)
            struct.pack_into("<iHH", b_dic_inner, ioff, ir, irr, il)
            _assert_public_blocked(_wrap_bntx(bytes(b_dic_inner)), "p103_dic_inner", "_DIC")

            # 3) Corrupt vanilla Face.arc.zst _DIC (swap root child L/R) -> blocked via public API!
            van_bntx_bad = bytearray(van_arc.sarc_entries[mmf.TARGET_BNTX_ENTRY])
            v_doff = struct.unpack_from("<Q", van_bntx_bad, 0x38)[0]
            v_rl = struct.unpack_from("<H", van_bntx_bad, v_doff + 12)[0]
            v_noff = v_doff + 8 + v_rl * 16
            vr, vl, vrr = struct.unpack_from("<iHH", van_bntx_bad, v_noff)
            struct.pack_into("<iHH", van_bntx_bad, v_noff, vr, vrr, vl)
            van_bad_dir = _make_minimal_vanilla(t / "van_bad_dic", include_faces=())
            _write_bytes(van_bad_dir, rel, _wrap_bntx(bytes(van_bntx_bad)))
            p_van_bad = mm.analyze_merge(van_bad_dir, t / "s1_a", t / "empty_b")
            self.assertGreater(p_van_bad.blocker_count, 0)
            self.assertTrue(any("_DIC" in b.reason for b in p_van_bad.blockers))

    def test_07_review_r1_p2_rlt_omitted_stray_file_stale_preview_and_comp_sel(self) -> None:
        """Review R1 P2-01, P2-02, P2-04, P2-05: _RLT bounds/mixed-legacy, omitted stray file, stale preview digest, comp_sel."""
        rel = "Layout/Textures/Face.arc.zst"
        van_arc = mmf.parse_face_arc_strict((REPO_ROOT / rel).read_bytes(), rel_path=rel, side_label="vanilla")
        small_texs = list(van_arc.bntx.textures[:4])
        small_van_zst = _pack_face_arc(van_arc, small_texs, other_entries={})
        small_van = mmf.parse_face_arc_strict(small_van_zst, rel_path=rel, side_label="small_van")
        base_bntx = small_van.sarc_entries[mmf.TARGET_BNTX_ENTRY]

        def _wrap_bntx(bntx_bytes: bytes) -> bytes:
            return mmf._compress_zstd(mmf.build_sarc_lossless({mmf.TARGET_BNTX_ENTRY: bntx_bytes}, align=small_van.sarc_align), level=3)

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            van_small = _make_minimal_vanilla(t / "van_small", include_faces=())
            _write_bytes(van_small, rel, small_van_zst)
            empty_b = t / "empty_b" / "romfs"
            empty_b.mkdir(parents=True)

            # --- P2-01a: Expand _RLT section 0 so it overlaps section 1 -> blocked via public API ---
            b_rlt_ov = bytearray(base_bntx)
            rlt_off = struct.unpack_from("<I", b_rlt_ov, 0x18)[0]
            struct.pack_into("<I", b_rlt_ov, rlt_off + 0x10 + 12, rlt_off)  # sec0_sz = rlt_off > data_blk_off!
            _write_bytes(t / "rlt_ov" / "romfs", rel, _wrap_bntx(bytes(b_rlt_ov)))
            p_ov = mm.analyze_merge(van_small, t / "rlt_ov", t / "empty_b")
            self.assertGreater(p_ov.blocker_count, 0)
            self.assertTrue(any("重叠" in b.reason or "section 0" in b.reason for b in p_ov.blockers))

            # --- P2-01b: Keep 0x30 in sec1, delete ONLY 0x40 from sec0 -> blocked via public API! ---
            b_no40 = bytearray(base_bntx)
            rlt_off2 = struct.unpack_from("<I", b_no40, 0x18)[0]
            sec_hdr_end = rlt_off2 + 0x10 + 48
            _bp0, _so0, _sz0, eidx0, ecnt0 = struct.unpack_from("<QIIII", b_no40, rlt_off2 + 0x10)
            _bp1, _so1, _sz1, eidx1, ecnt1 = struct.unpack_from("<QIIII", b_no40, rlt_off2 + 0x10 + 24)
            # Find run containing 0x40 in sec0 and shrink it (0x38, 0x40 is a 2-ptr run -> set ocnt=1 so 0x40 is dropped)
            patched_40 = False
            for ei in range(eidx0, eidx0 + ecnt0):
                epos, scnt, ocnt, pad = struct.unpack_from("<IHBB", b_no40, sec_hdr_end + ei * 8)
                if epos == 0x38 and ocnt == 2:
                    struct.pack_into("<IHBB", b_no40, sec_hdr_end + ei * 8, epos, scnt, 1, pad)
                    patched_40 = True
                    break
                if epos == 0x40 and ocnt == 1:
                    # Remove this entry by shifting remaining entries left and decrementing ecnt0/eidx1
                    del b_no40[sec_hdr_end + ei * 8 : sec_hdr_end + (ei + 1) * 8]
                    struct.pack_into("<I", b_no40, rlt_off2 + 0x10 + 20, ecnt0 - 1)
                    struct.pack_into("<I", b_no40, rlt_off2 + 0x10 + 24 + 16, eidx1 - 1)
                    struct.pack_into("<I", b_no40, 0x1C, len(b_no40))
                    patched_40 = True
                    break
            self.assertTrue(patched_40)
            _write_bytes(t / "rlt_no40" / "romfs", rel, _wrap_bntx(bytes(b_no40)))
            p_no40 = mm.analyze_merge(van_small, t / "rlt_no40", t / "empty_b")
            self.assertGreater(p_no40.blocker_count, 0)
            self.assertTrue(any("0x40" in b.reason for b in p_no40.blockers))

            # --- P2-02: Omitted Face (and MSBT) revert aborts if a stray staged file exists in stage_romfs ---
            rev_a = t / "p202_a" / "romfs"
            rev_b = t / "p202_b" / "romfs"
            _write_bytes(rev_a, rel, _pack_face_arc(small_van, [_clone_parsed_tex(small_texs[1], small_texs[0].name), *small_texs[1:]]))
            _write_bytes(rev_b, rel, _pack_face_arc(small_van, [_clone_parsed_tex(small_texs[2], small_texs[0].name), *small_texs[1:]]))
            _write_bytes(rev_a, "Layout/Textures/FaceExtra.arc.zst", b"KEEP_EXTRA")
            p_rev = mm.analyze_merge(van_small, t / "p202_a", t / "p202_b")
            cid_t0 = mmf.make_face_conflict_id(rel, mmf.TARGET_BNTX_ENTRY, small_texs[0].name)
            self.assertIn(cid_t0, p_rev.conflicts)

            orig_write_staged = mm._write_staged_blob

            def _inject_stray_face(dest: Path, blob: bytes) -> None:
                orig_write_staged(dest, blob)
                if dest.name == "FaceExtra.arc.zst":
                    stray = dest.parent / "Face.arc.zst"
                    stray.write_bytes(small_van_zst)

            out_stray = t / "out_stray_face"
            with mock.patch("mod_merge_export._write_staged_blob", side_effect=_inject_stray_face):
                with self.assertRaises(mm.MergeValidationError) as ctx_stray:
                    mm.export_merge(p_rev, {cid_t0: mm.CHOICE_BASE}, out_stray)
            self.assertIn("省略写出", str(ctx_stray.exception))
            self.assertFalse(out_stray.exists())

            # --- P2-04: decode_face_texture_from_disk detects file SHA-256 mismatch on same read ---
            arc_file = t / "p202_a" / "romfs" / rel
            good_sha = hashlib.sha256(arc_file.read_bytes()).hexdigest()
            ok_prev = mmf.decode_face_texture_from_disk(
                arc_file, mmf.TARGET_BNTX_ENTRY, small_texs[0].name, expected_file_sha256=good_sha
            )
            self.assertFalse(ok_prev.stale)
            if mmf.can_decode_face_textures():
                self.assertTrue(ok_prev.ok)
            stale_prev = mmf.decode_face_texture_from_disk(
                arc_file, mmf.TARGET_BNTX_ENTRY, small_texs[0].name, expected_file_sha256="0" * 64
            )
            self.assertFalse(stale_prev.ok)
            self.assertTrue(stale_prev.stale)
            self.assertIn("来源文件已变化", stale_prev.error_reason)

            # --- P2-05: comp_sel channel swizzle & constants in decode_parsed_texture_to_pil ---
            if mmf.can_decode_face_textures():
                src_t = small_texs[0]
                img_rgba = mmf.decode_parsed_texture_to_pil(src_t)
                img_bgra = mmf.decode_parsed_texture_to_pil(
                    mmf.ParsedTexture(**{**src_t.__dict__, "comp_sel": 0x05020304})
                )
                img_const = mmf.decode_parsed_texture_to_pil(
                    mmf.ParsedTexture(**{**src_t.__dict__, "comp_sel": 0x01040300})
                )
                self.assertNotEqual(img_rgba.tobytes(), img_bgra.tobytes())
                for pt in ((100, 100), (175, 175), (220, 150)):
                    r, g, b, a = img_rgba.getpixel(pt)
                    self.assertEqual(img_bgra.getpixel(pt), (b, g, r, a))
                    self.assertEqual(img_const.getpixel(pt), (0, g, b, 255))
                with self.assertRaises(ValueError):
                    mmf.decode_parsed_texture_to_pil(
                        mmf.ParsedTexture(**{**src_t.__dict__, "comp_sel": 0x05040309})
                    )

    def test_08_review_r2_p1_outer_vanilla_walk_error_and_brti_overlap(self) -> None:
        """Review R2 P1-01, P1-02, P1-03: outer vanilla ambiguity/drift, Mod walk PermissionError, and BRTI region overlap."""
        rel = "Layout/Textures/Face.arc.zst"
        van_arc = mmf.parse_face_arc_strict((REPO_ROOT / rel).read_bytes(), rel_path=rel, side_label="vanilla")
        small_texs = list(van_arc.bntx.textures[:4])
        small_van_zst = _pack_face_arc(van_arc, small_texs, other_entries={})
        small_van = mmf.parse_face_arc_strict(small_van_zst, rel_path=rel, side_label="small_van")

        mod_a_zst = _pack_face_arc(small_van, [_clone_parsed_tex(small_texs[1], small_texs[0].name), *small_texs[1:]])
        mod_b_zst = _pack_face_arc(small_van, [small_texs[0], _clone_parsed_tex(small_texs[2], small_texs[1].name), *small_texs[2:]])

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)

            # --- P1-01: User selects outer `van_outer` containing `romfs/GameData/...` ---
            van_outer = t / "van_outer"
            _make_minimal_vanilla(van_outer / "romfs", include_faces=())
            _write_bytes(t / "mod_a" / "romfs", rel, mod_a_zst)
            _write_bytes(t / "mod_b" / "romfs", rel, mod_b_zst)

            # Case 1: Only outer `van_outer/Layout/Textures/Face.arc.zst` exists -> uses V and merges A+B cleanly!
            _write_bytes(van_outer, rel, small_van_zst)
            p_outer_only = mm.analyze_merge(van_outer, t / "mod_a", t / "mod_b")
            self.assertEqual(p_outer_only.blocker_count, 0)
            self.assertEqual(p_outer_only.auto_count, 2)
            out_outer = t / "out_outer_only"
            mm.export_merge(p_outer_only, {}, out_outer)
            rp_outer = mmf.parse_face_arc_strict(
                (out_outer / "romfs" / rel).read_bytes(),
                rel_path=rel,
                side_label="out_outer",
                require_resdic_lookup=True,
                require_canonical_rlt=True,
            )
            self.assertEqual(rp_outer.bntx.texture_by_name[small_texs[0].name].data_sha256, small_texs[1].data_sha256)
            self.assertEqual(rp_outer.bntx.texture_by_name[small_texs[1].name].data_sha256, small_texs[2].data_sha256)

            # Case 2: Both outer V AND inner romfs A exist -> source ambiguity MUST BLOCK!
            _write_bytes(van_outer / "romfs", rel, mod_a_zst)
            p_ambig = mm.analyze_merge(van_outer, t / "mod_a", t / "mod_b")
            self.assertEqual(p_ambig.blocker_count, 1)
            self.assertIn("来源歧义", p_ambig.blockers[0].reason)
            with self.assertRaises(mm.MergeBlockedError):
                mm.export_merge(p_ambig, {}, t / "out_ambig_blocked")

            # Case 3: Only inner V existed during analysis, then outer A appears before export -> MergeStaleInputError!
            (van_outer / rel).unlink()
            _write_bytes(van_outer / "romfs", rel, small_van_zst)
            p_inner = mm.analyze_merge(van_outer, t / "mod_a", t / "mod_b")
            self.assertEqual(p_inner.blocker_count, 0)
            _write_bytes(van_outer, rel, mod_a_zst)
            with self.assertRaises(mm.MergeStaleInputError):
                mm.export_merge(p_inner, {}, t / "out_outer_appeared")

            # --- P1-02: os.walk PermissionError in Mod A or Mod B MUST block (never silently drop edits) ---
            van_clean = _make_minimal_vanilla(t / "van_clean", include_faces=())
            _write_bytes(van_clean, rel, small_van_zst)
            orig_walk = mm.os.walk

            def _make_failing_walk(bad_dir: Path):
                bad_resolved = bad_dir.resolve()

                def _walk_wrap(top, *args, **kwargs):
                    onerror = kwargs.get("onerror")
                    for dp, dns, fns in orig_walk(top, *args, **kwargs):
                        cur_p = Path(dp)
                        if cur_p.resolve() == bad_resolved:
                            if onerror is not None:
                                err = PermissionError(13, "Permission denied", str(cur_p))
                                onerror(err)
                            dns[:] = []
                            continue
                        yield dp, dns, fns

                return _walk_wrap

            # Persistent PermissionError on Mod A's Layout/Textures -> blocked
            bad_a_dir = t / "mod_a" / "romfs" / "Layout" / "Textures"
            with mock.patch("mod_merge.os.walk", side_effect=_make_failing_walk(bad_a_dir)):
                p_walk_a = mm.analyze_merge(van_clean, t / "mod_a", t / "mod_b")
                self.assertGreater(p_walk_a.blocker_count, 0)
                self.assertTrue(any("无法遍历 Mod A 目录" in b.reason for b in p_walk_a.blockers))
                with self.assertRaises(mm.MergeBlockedError):
                    mm.export_merge(p_walk_a, {}, t / "out_walk_a")

            # Swapped: Persistent PermissionError on Mod B's Layout/Textures -> blocked
            bad_b_dir = t / "mod_b" / "romfs" / "Layout" / "Textures"
            with mock.patch("mod_merge.os.walk", side_effect=_make_failing_walk(bad_b_dir)):
                p_walk_b = mm.analyze_merge(van_clean, t / "mod_a", t / "mod_b")
                self.assertGreater(p_walk_b.blocker_count, 0)
                self.assertTrue(any("无法遍历 Mod B 目录" in b.reason for b in p_walk_b.blockers))

            # Readable during analysis, unreadable during export -> MergeStaleInputError; after recovery -> succeeds!
            p_ok = mm.analyze_merge(van_clean, t / "mod_a", t / "mod_b")
            self.assertEqual(p_ok.blocker_count, 0)
            with mock.patch("mod_merge.os.walk", side_effect=_make_failing_walk(bad_a_dir)):
                with self.assertRaises(mm.MergeStaleInputError):
                    mm.export_merge(p_ok, {}, t / "out_walk_stale")
            out_recovered = t / "out_walk_recovered"
            res_rec = mm.export_merge(p_ok, {}, out_recovered)
            self.assertEqual(res_rec["written_count"], 1)

            # --- P1-03: BRTI internal Texture / TextureView / mip pointer table overlap -> BLOCKED ---
            base_bntx = small_van.sarc_entries[mmf.TARGET_BNTX_ENTRY]
            info_off = struct.unpack_from("<Q", base_bntx, 0x28)[0]
            bo0 = struct.unpack_from("<Q", base_bntx, info_off)[0]
            tex_p = struct.unpack_from("<Q", base_bntx, bo0 + 0x80)[0]
            view_p = struct.unpack_from("<Q", base_bntx, bo0 + 0x88)[0]

            def _wrap(bx: bytes) -> bytes:
                return mmf._compress_zstd(mmf.build_sarc_lossless({mmf.TARGET_BNTX_ENTRY: bx}, align=small_van.sarc_align), level=3)

            empty_b = t / "empty_b" / "romfs"
            empty_b.mkdir(parents=True)

            # 1) view_p == tex_p
            b_ov1 = bytearray(base_bntx)
            struct.pack_into("<Q", b_ov1, bo0 + 0x88, tex_p)
            _write_bytes(t / "brti_ov1" / "romfs", rel, _wrap(bytes(b_ov1)))
            p_ov1 = mm.analyze_merge(van_clean, t / "brti_ov1", t / "empty_b")
            self.assertGreater(p_ov1.blocker_count, 0)
            self.assertTrue(any("BRTI 内部区域重叠" in b.reason for b in p_ov1.blockers))

            # 2) view_p shifted +8 bytes into mip pointer table
            b_ov2 = bytearray(base_bntx)
            struct.pack_into("<Q", b_ov2, bo0 + 0x88, view_p + 8)
            _write_bytes(t / "brti_ov2" / "romfs", rel, _wrap(bytes(b_ov2)))
            p_ov2 = mm.analyze_merge(van_clean, t / "brti_ov2", t / "empty_b")
            self.assertGreater(p_ov2.blocker_count, 0)
            self.assertTrue(any("BRTI 内部区域重叠" in b.reason for b in p_ov2.blockers))

            # 3) Tampered view_p on rebuilt archive caught by verify_face_arc_readback()
            build_res = mmf.build_merged_face_arc(rel, small_van_zst, mod_a_zst, mod_b_zst, {})
            assert build_res.zst_bytes is not None
            rb_sarc = mmf._decompress_zstd_strict(build_res.zst_bytes, rel_path=rel, side_label="rb")
            rb_ents, _o, sv, hk, al = mmf.parse_sarc_strict(rb_sarc, rel_path=rel, side_label="rb")
            tampered_b = bytearray(rb_ents[mmf.TARGET_BNTX_ENTRY])
            t_ioff = struct.unpack_from("<Q", tampered_b, 0x28)[0]
            t_bo0 = struct.unpack_from("<Q", tampered_b, t_ioff)[0]
            t_texp = struct.unpack_from("<Q", tampered_b, t_bo0 + 0x80)[0]
            struct.pack_into("<Q", tampered_b, t_bo0 + 0x88, t_texp)
            rb_ents[mmf.TARGET_BNTX_ENTRY] = bytes(tampered_b)
            tampered_file = t / "tampered_brti_ov.arc.zst"
            tampered_file.write_bytes(mmf._compress_zstd(mmf.build_sarc_lossless(rb_ents, align=al, sarc_version=sv, hash_key=hk)))
            with self.assertRaises(mmf.FaceReadbackError):
                mmf.verify_face_arc_readback(rel, tampered_file, build_res)

    def test_09_review_r2_p2_str_count_full_format_and_multimip_preview(self) -> None:
        """Review R2 P2-01, P2-02, P2-03: _STR count/bounds, full fmt/tex_dim/multisample checks, and multi-mip mip0 preview isolation."""
        rel = "Layout/Textures/Face.arc.zst"
        van_arc = mmf.parse_face_arc_strict((REPO_ROOT / rel).read_bytes(), rel_path=rel, side_label="vanilla")
        small_texs = list(van_arc.bntx.textures[:4])
        small_van_zst = _pack_face_arc(van_arc, small_texs, other_entries={})
        small_van = mmf.parse_face_arc_strict(small_van_zst, rel_path=rel, side_label="small_van")
        base_bntx = small_van.sarc_entries[mmf.TARGET_BNTX_ENTRY]
        info_off = struct.unpack_from("<Q", base_bntx, 0x28)[0]
        bo0 = struct.unpack_from("<Q", base_bntx, info_off)[0]

        def _wrap(bx: bytes) -> bytes:
            return mmf._compress_zstd(mmf.build_sarc_lossless({mmf.TARGET_BNTX_ENTRY: bx}, align=small_van.sarc_align), level=3)

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            van_small = _make_minimal_vanilla(t / "van_small", include_faces=())
            _write_bytes(van_small, rel, small_van_zst)
            empty_b = t / "empty_b" / "romfs"
            empty_b.mkdir(parents=True)

            def _assert_blocked(bntx_mut: bytes, name: str, substr: str) -> None:
                _write_bytes(t / name / "romfs", rel, _wrap(bntx_mut))
                p = mm.analyze_merge(van_small, t / name, t / "empty_b")
                self.assertGreater(p.blocker_count, 0, f"{name} must be blocked")
                self.assertTrue(
                    any(substr in b.reason for b in p.blockers),
                    f"{name} reasons={[b.reason for b in p.blockers]} missing {substr!r}",
                )

            # --- P2-01: _STR count set to 0xFFFFFFFF and to 2 (too small) -> blocked + readback fails ---
            str_off = struct.unpack_from("<H", base_bntx, 0x16)[0]
            b_str_max = bytearray(base_bntx)
            struct.pack_into("<I", b_str_max, str_off + 16, 0xFFFFFFFF)
            _assert_blocked(bytes(b_str_max), "p201_str_max", "_STR 声明字符串数量非法")

            b_str_small = bytearray(base_bntx)
            struct.pack_into("<I", b_str_small, str_off + 16, 2)
            _assert_blocked(bytes(b_str_small), "p201_str_small", "_STR 字符串数量")

            # Verify readback also catches tampered _STR count on a built archive
            mod_a_zst = _pack_face_arc(small_van, [_clone_parsed_tex(small_texs[1], small_texs[0].name), *small_texs[1:]])
            mod_b_zst = _pack_face_arc(small_van, [small_texs[0], _clone_parsed_tex(small_texs[2], small_texs[1].name), *small_texs[2:]])
            bres = mmf.build_merged_face_arc(rel, small_van_zst, mod_a_zst, mod_b_zst, {})
            assert bres.zst_bytes is not None
            rb_ents, _o, sv, hk, al = mmf.parse_sarc_strict(
                mmf._decompress_zstd_strict(bres.zst_bytes, rel_path=rel, side_label="rb"),
                rel_path=rel,
                side_label="rb",
            )
            tb_str = bytearray(rb_ents[mmf.TARGET_BNTX_ENTRY])
            t_soff = struct.unpack_from("<H", tb_str, 0x16)[0]
            struct.pack_into("<I", tb_str, t_soff + 16, 0xFFFFFFFF)
            rb_ents[mmf.TARGET_BNTX_ENTRY] = bytes(tb_str)
            tf_str = t / "tampered_str_cnt.arc.zst"
            tf_str.write_bytes(mmf._compress_zstd(mmf.build_sarc_lossless(rb_ents, align=al, sarc_version=sv, hash_key=hk)))
            with self.assertRaises(mmf.FaceReadbackError):
                mmf.verify_face_arc_readback(rel, tf_str, bres)

            # --- P2-02: Full fmt (0x20FF, 0xDEAD2006), tex_dim (0xFFFFFFFF), multisample (0xFFFF) -> BLOCKED ---
            for cname, off, pack_fmt, val, expect in (
                ("p202_fmt_20ff", bo0 + 0x1C, "<I", 0x20FF, "像素格式"),
                ("p202_fmt_dead", bo0 + 0x1C, "<I", 0xDEAD2006, "像素格式"),
                ("p202_tex_dim_ff", bo0 + 0x5C, "<I", 0xFFFFFFFF, "纹理维度类型"),
                ("p202_ms_ffff", bo0 + 0x18, "<H", 0xFFFF, "维度/采样/层数组合非法"),
            ):
                bm = bytearray(base_bntx)
                struct.pack_into(pack_fmt, bm, off, val)
                _assert_blocked(bytes(bm), cname, expect)

            # --- P2-03: Dual-mip 15x8 RGBA8 pitch-linear texture preview must NEVER read mip 1 ---
            if mmf.can_decode_face_textures():
                # 15x8 RGBA8 mip0 = 480 bytes (all red); 7x4 RGBA8 mip1 = 112 bytes (green vs blue)
                mip0_red = bytes([255, 0, 0, 255]) * (15 * 8)
                mip1_green = bytes([0, 255, 0, 255]) * (7 * 4)
                mip1_blue = bytes([0, 0, 255, 255]) * (7 * 4)

                def _make_dual_mip_tex(src_t: mmf.ParsedTexture, name: str, mip1_bytes: bytes) -> mmf.ParsedTexture:
                    raw_brti = bytearray(src_t.brti_canonical)
                    # Extend BRTI by 8 bytes so 2 mip slots fit cleanly at 0x2A0..0x2B0
                    raw_brti.extend(bytes(8))
                    # tile_mode=1 (pitch-linear), mip_cnt=2, fmt=0x0B01 (RGBA8_UNORM), w=15, h=8, d=1, arr=1, bh=0
                    struct.pack_into("<H", raw_brti, 0x12, 1)
                    struct.pack_into("<H", raw_brti, 0x16, 2)
                    struct.pack_into("<I", raw_brti, 0x1C, 0x0B01)
                    struct.pack_into("<IIIII", raw_brti, 0x24, 15, 8, 1, 1, 0)
                    data = mip0_red + mip1_bytes
                    struct.pack_into("<II", raw_brti, 0x50, len(data), 16)
                    cand = mmf.ParsedTexture(
                        **{
                            **src_t.__dict__,
                            "name": name,
                            "tile_mode": 1,
                            "mip_cnt": 2,
                            "fmt": 0x0B01,
                            "fmt_name": "RGBA8_UNORM",
                            "width": 15,
                            "height": 8,
                            "depth": 1,
                            "array_len": 1,
                            "blk_height_log2": 0,
                            "image_size": len(data),
                            "alignment": 16,
                            "rel_mips": (0, 480),
                            "brti_canonical": bytes(raw_brti),
                            "data": data,
                            "data_sha256": hashlib.sha256(data).hexdigest(),
                        }
                    )
                    bntx_b = mmf.build_bntx_lossless(small_van.bntx, [cand], rel_path=rel)
                    return mmf.parse_bntx_strict(
                        bntx_b,
                        rel_path=rel,
                        side_label="dual_mip",
                        require_resdic_lookup=True,
                        require_canonical_rlt=True,
                    ).textures[0]

                tex_a = _make_dual_mip_tex(small_texs[0], "FID_DualMip", mip1_green)
                tex_b = _make_dual_mip_tex(small_texs[0], "FID_DualMip", mip1_blue)
                # Semantic comparison still detects mip1 difference
                self.assertFalse(mmf.textures_semantically_equal(tex_a, tex_b))

                img_a = mmf.decode_parsed_texture_to_pil(tex_a)
                img_b = mmf.decode_parsed_texture_to_pil(tex_b)
                self.assertEqual(img_a.size, (15, 8))
                self.assertEqual(img_b.size, (15, 8))
                self.assertEqual(img_a.tobytes(), img_b.tobytes())
                self.assertEqual(img_a.getpixel((14, 7)), (255, 0, 0, 255))
                self.assertEqual(img_b.getpixel((14, 7)), (255, 0, 0, 255))

    def test_10_review_r3_p1_and_p2_regressions(self) -> None:
        """Review R3 P1-01 (headless workbench entry), P2-01 (inner face dir export protection), P2-02 (multisample block), P2-03 (_STR padding/+1 count & readback)."""
        rel = "Layout/Textures/Face.arc.zst"
        van_arc = mmf.parse_face_arc_strict((REPO_ROOT / rel).read_bytes(), rel_path=rel, side_label="vanilla")
        small_texs = list(van_arc.bntx.textures[:4])
        small_van_zst = _pack_face_arc(van_arc, small_texs, other_entries={})
        small_van = mmf.parse_face_arc_strict(small_van_zst, rel_path=rel, side_label="small_van")
        mod_a_zst = _pack_face_arc(
            small_van,
            [_clone_parsed_tex(small_texs[1], small_texs[0].name), *small_texs[1:]],
        )
        mod_b_zst = _pack_face_arc(
            small_van,
            [small_texs[0], _clone_parsed_tex(small_texs[2], small_texs[1].name), *small_texs[2:]],
        )
        base_bntx = small_van.sarc_entries[mmf.TARGET_BNTX_ENTRY]
        info_off = struct.unpack_from("<Q", base_bntx, 0x28)[0]
        bo0 = struct.unpack_from("<Q", base_bntx, info_off)[0]

        def _wrap(bx: bytes) -> bytes:
            return mmf._compress_zstd(
                mmf.build_sarc_lossless({mmf.TARGET_BNTX_ENTRY: bx}, align=small_van.sarc_align),
                level=3,
            )

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            _write_bytes(t / "mod_a" / "romfs", rel, mod_a_zst)
            _write_bytes(t / "mod_b" / "romfs", rel, mod_b_zst)
            empty_b = t / "empty_b" / "romfs"
            empty_b.mkdir(parents=True)

            # --- R3 P1-01 (headless verification of real ModViewerApp.set_vanilla_dir & ModMergeFrame.set_vanilla_dir) ---
            van_outer = t / "van_r3_outer"
            _make_minimal_vanilla(van_outer / "romfs", include_faces=())
            _write_bytes(van_outer, rel, small_van_zst)  # outer V only

            class _FakeLabel:
                def configure(self, **kwargs):
                    pass

            class _FakeButton:
                def pack(self, **kwargs):
                    pass

                def pack_forget(self):
                    pass

            class _FakeVar:
                def __init__(self, val: str):
                    self._v = val

                def get(self) -> str:
                    return self._v

            # Minimal headless ModMergeFrame stub running real set_vanilla_dir() + analyze_merge()
            fake_frame = object.__new__(mmui.ModMergeFrame)
            fake_frame._exporting = False
            fake_frame._vanilla_dir = van_outer
            fake_frame._mod_a_dir = t / "mod_a"
            fake_frame._mod_b_dir = t / "mod_b"
            fake_frame._romfs_dir = None
            fake_frame._plan = None
            clear_calls: list[int] = []
            fake_frame.clear_plan = lambda: (clear_calls.append(1), setattr(fake_frame, "_plan", None))  # type: ignore[assignment]
            fake_frame._refresh_source_labels = lambda: None  # type: ignore[assignment]

            # Minimal headless ModViewerApp running real set_vanilla_dir()
            fake_app = object.__new__(mv.ModViewerApp)
            fake_app._vanilla_raw_dir = van_outer
            fake_app.vanilla_dir = mv.mp._find_vanilla_gamedata(van_outer)
            fake_app.mod_dir = None
            fake_app._merge_frame = fake_frame
            fake_app._map_editor = None
            fake_app._item_editor = None
            fake_app._skill_editor = None
            fake_app._job_editor = None
            fake_app._person_editor = None
            fake_app._lazy_map_session = None
            fake_app._lazy_job_session = None
            fake_app._lazy_person_session = None
            fake_app._shared_item_skill_session = None
            fake_app._bin_cache = {}
            fake_app._bin_cache_sig = {}
            fake_app._diff_cache = {}
            fake_app.van_lbl = _FakeLabel()
            fake_app.restore_impact_btn = _FakeButton()
            fake_app._ref_asset_resolver = None
            fake_app._ref_index_mgr = None
            fake_app._mode = _FakeVar("merge")
            fake_app._stage_editor_sessions = lambda vg, md: []  # type: ignore[assignment]
            fake_app._commit_editor_sessions = lambda st: None  # type: ignore[assignment]
            fake_app._sync_global_action_buttons = lambda: None  # type: ignore[assignment]
            fake_app._reload = lambda: None  # type: ignore[assignment]

            # 1) Outer V only -> analyze via fake_frame._vanilla_dir succeeds with 2 auto, 0 blockers
            p_h1 = mm.analyze_merge(fake_frame._vanilla_dir, fake_frame._mod_a_dir, fake_frame._mod_b_dir)
            fake_frame._plan = p_h1
            self.assertEqual(p_h1.blocker_count, 0)
            self.assertEqual(p_h1.auto_count, 2)
            self.assertEqual(p_h1.vanilla_raw, van_outer)

            # 2) Add conflicting inner A alongside outer V -> ambiguity blocker!
            _write_bytes(van_outer / "romfs", rel, mod_a_zst)
            p_h2 = mm.analyze_merge(fake_frame._vanilla_dir, fake_frame._mod_a_dir, fake_frame._mod_b_dir)
            fake_frame._plan = p_h2
            self.assertGreater(p_h2.blocker_count, 0)
            self.assertTrue(any("同名头像包" in b.reason for b in p_h2.blockers))
            with self.assertRaises(mm.MergeBlockedError):
                mm.export_merge(p_h2, {}, t / "out_r3_ambig")

            # 3) Switch app.set_vanilla_dir(van_outer / "romfs") — same GameData! Must clear_plan & update raw dir!
            self.assertTrue(mv.ModViewerApp.set_vanilla_dir(fake_app, van_outer / "romfs"))
            self.assertEqual(fake_app._vanilla_raw_dir, van_outer / "romfs")
            self.assertEqual(fake_app.vanilla_dir, van_outer / "romfs" / "GameData")
            self.assertEqual(fake_frame._vanilla_dir, van_outer / "romfs")
            self.assertEqual(len(clear_calls), 1)
            self.assertIsNone(fake_frame._plan)
            # Re-analyze now resolves inner romfs cleanly without ambiguity
            p_h3 = mm.analyze_merge(fake_frame._vanilla_dir, fake_frame._mod_a_dir, fake_frame._mod_b_dir)
            self.assertEqual(p_h3.blocker_count, 0)

            # --- R3 P2-01: Outer GameData + inner romfs/Layout/Textures/Face.arc.zst -> export target inside inner Layout/Textures is BLOCKED ---
            van_p201 = _make_minimal_vanilla(t / "van_p201", include_faces=())
            _write_bytes(van_p201 / "romfs", rel, small_van_zst)
            p_p201 = mm.analyze_merge(van_p201, t / "mod_a", t / "mod_b")
            self.assertEqual(p_p201.blocker_count, 0)
            self.assertEqual(p_p201.auto_count, 2)
            bad_export_1 = van_p201 / "romfs" / "Layout" / "Textures" / "export"
            bad_export_2 = van_p201 / "romfs" / "Layout" / "export"
            with self.assertRaises(mm.MergePathError):
                mm.export_merge(p_p201, {}, bad_export_1)
            self.assertFalse(bad_export_1.exists())
            with self.assertRaises(mm.MergePathError):
                mm.export_merge(p_p201, {}, bad_export_2)
            self.assertFalse(bad_export_2.exists())
            # Unrelated sibling directory under van_p201 remains allowed!
            ok_sibling_out = van_p201 / "merged_output_ok"
            res_sib = mm.export_merge(p_p201, {}, ok_sibling_out)
            self.assertEqual(res_sib["written_count"], 1)

            # --- R3 P2-02: Multisample textures (2DMS RGBA8 192x192 ms=4 AND BC7 ms=4) -> conservatively BLOCKED ---
            van_clean = _make_minimal_vanilla(t / "van_clean", include_faces=())
            _write_bytes(van_clean, rel, small_van_zst)

            # 1) RGBA8_UNORM 192x192 2DMS (tex_dim=6, multisample=4) with 180224 B data
            b_ms_rgba = bytearray(base_bntx)
            struct.pack_into("<H", b_ms_rgba, bo0 + 0x18, 4)  # multisample = 4
            struct.pack_into("<I", b_ms_rgba, bo0 + 0x1C, 0x0B01)  # RGBA8_UNORM
            struct.pack_into("<II", b_ms_rgba, bo0 + 0x24, 192, 192)
            struct.pack_into("<I", b_ms_rgba, bo0 + 0x5C, 6)  # tex_dim = 2DMS
            _write_bytes(t / "ms_2dms" / "romfs", rel, _wrap(bytes(b_ms_rgba)))
            p_ms1 = mm.analyze_merge(van_clean, t / "ms_2dms", t / "empty_b")
            self.assertGreater(p_ms1.blocker_count, 0)
            self.assertTrue(any("多重采样" in b.reason for b in p_ms1.blockers))
            with self.assertRaises(mm.MergeBlockedError):
                mm.export_merge(p_ms1, {}, t / "out_ms1")

            # 2) BC7_SRGB 350x350 declared with multisample=4
            b_ms_bc7 = bytearray(base_bntx)
            struct.pack_into("<H", b_ms_bc7, bo0 + 0x18, 4)
            _write_bytes(t / "ms_bc7" / "romfs", rel, _wrap(bytes(b_ms_bc7)))
            p_ms2 = mm.analyze_merge(van_clean, t / "ms_bc7", t / "empty_b")
            self.assertGreater(p_ms2.blocker_count, 0)
            self.assertTrue(any("多重采样" in b.reason for b in p_ms2.blockers))
            with self.assertRaises(mm.MergeBlockedError):
                mm.export_merge(p_ms2, {}, t / "out_ms2")

            # --- R3 P2-03: _STR count +1 into trailing zero alignment padding -> BLOCKED & caught by readback ---
            # Use original 4-tex pack which has >=4B zero alignment padding before _DIC
            pad_texs = list(small_texs)
            pad_zst = small_van_zst
            pad_arc = small_van
            pad_bntx = pad_arc.sarc_entries[mmf.TARGET_BNTX_ENTRY]
            str_off = struct.unpack_from("<H", pad_bntx, 0x16)[0]
            orig_cnt = struct.unpack_from("<I", pad_bntx, str_off + 16)[0]
            self.assertEqual(orig_cnt, 5)
            # Increment _STR count by +1 (5 -> 6)
            b_plus1 = bytearray(pad_bntx)
            struct.pack_into("<I", b_plus1, str_off + 16, orig_cnt + 1)
            _write_bytes(t / "str_plus1" / "romfs", rel, _wrap(bytes(b_plus1)))
            p_s1 = mm.analyze_merge(van_clean, t / "str_plus1", t / "empty_b")
            self.assertGreater(p_s1.blocker_count, 0)
            self.assertTrue(any("_STR" in b.reason for b in p_s1.blockers))
            with self.assertRaises(mm.MergeBlockedError):
                mm.export_merge(p_s1, {}, t / "out_str_plus1")

            # Cross-source rebuild: tamper _STR count +1 (5 -> 6) -> verify_face_arc_readback MUST fail
            pad_a_zst = _pack_face_arc(pad_arc, [_clone_parsed_tex(pad_texs[1], pad_texs[0].name), *pad_texs[1:]])
            pad_b_zst = _pack_face_arc(pad_arc, [pad_texs[0], _clone_parsed_tex(pad_texs[2], pad_texs[1].name), *pad_texs[2:]])
            bres = mmf.build_merged_face_arc(rel, pad_zst, pad_a_zst, pad_b_zst, {})
            assert bres.zst_bytes is not None
            rb_ents, _o, sv, hk, al = mmf.parse_sarc_strict(
                mmf._decompress_zstd_strict(bres.zst_bytes, rel_path=rel, side_label="rb"),
                rel_path=rel,
                side_label="rb",
            )
            rb_b = bytearray(rb_ents[mmf.TARGET_BNTX_ENTRY])
            rb_soff = struct.unpack_from("<H", rb_b, 0x16)[0]
            rb_cnt = struct.unpack_from("<I", rb_b, rb_soff + 16)[0]
            self.assertEqual(rb_cnt, 5)
            struct.pack_into("<I", rb_b, rb_soff + 16, rb_cnt + 1)
            rb_ents_t1 = dict(rb_ents)
            rb_ents_t1[mmf.TARGET_BNTX_ENTRY] = bytes(rb_b)
            tf1 = t / "tampered_str_plus1.arc.zst"
            tf1.write_bytes(mmf._compress_zstd(mmf.build_sarc_lossless(rb_ents_t1, align=al, sarc_version=sv, hash_key=hk)))
            with self.assertRaises(mmf.FaceReadbackError):
                mmf.verify_face_arc_readback(rel, tf1, bres)

            # Even if attacker writes a valid non-empty extra string "X" into trailing zero padding (so _STR syntax is valid),
            # readback MUST still fail via expected_str_count / expected_str_set check!
            rb_dict_off = struct.unpack_from("<Q", rb_b, 0x38)[0]
            # Find end of the 5 real records
            cur = rb_soff + 0x14
            for _ in range(rb_cnt + 1):
                sl = struct.unpack_from("<H", rb_b, cur)[0]
                cur = cur + 2 + sl + 1
                if cur % 2 != 0:
                    cur += 1
            self.assertGreaterEqual(rb_dict_off - cur, 4)
            struct.pack_into("<HBB", rb_b, cur, 1, ord("X"), 0)
            rb_ents_t2 = dict(rb_ents)
            rb_ents_t2[mmf.TARGET_BNTX_ENTRY] = bytes(rb_b)
            tf2 = t / "tampered_str_extra_real.arc.zst"
            tf2.write_bytes(mmf._compress_zstd(mmf.build_sarc_lossless(rb_ents_t2, align=al, sarc_version=sv, hash_key=hk)))
            # Strict parser alone would see a syntactically valid 6th string, so readback manifest MUST catch it!
            parsed_extra = mmf.parse_face_arc_strict(tf2.read_bytes(), rel_path=rel, side_label="extra_s", require_resdic_lookup=True, require_canonical_rlt=True)
            self.assertEqual(parsed_extra.bntx.str_count, 6)
            with self.assertRaises(mmf.FaceReadbackError):
                mmf.verify_face_arc_readback(rel, tf2, bres)

            # FEFW-Veyle (has 14B zero tail padding before _DIC): count 208 -> 209 MUST fail strict parsing!
            veyle_face = REPO_ROOT / "FEFW-Veyle" / "romfs" / rel
            if veyle_face.is_file():
                va = mmf.parse_face_arc_strict(veyle_face.read_bytes(), rel_path=rel, side_label="veyle")
                vb = bytearray(va.sarc_entries[mmf.TARGET_BNTX_ENTRY])
                vs = struct.unpack_from("<H", vb, 0x16)[0]
                vc = struct.unpack_from("<I", vb, vs + 16)[0]
                self.assertEqual(vc, 208)
                struct.pack_into("<I", vb, vs + 16, vc + 1)
                with self.assertRaises(mmf.FaceBlockError):
                    mmf.parse_bntx_strict(bytes(vb), rel_path=rel, side_label="veyle_plus1")


class FaceMergeGuiSmokeTests(unittest.TestCase):
    def setUp(self) -> None:
        if not _has_face_fixtures():
            self.skipTest("Local vanilla Face*.arc.zst or GameData fixtures missing")

    def _fail_unexpected_modal(self, name: str):
        def _boom(*args, **kwargs):
            raise AssertionError(f"Unexpected modal dialog {name} called with args={args!r}")
        return _boom

    def _pump_tk(self, app: tk.Misc) -> None:
        flags = tk._tkinter.ALL_EVENTS | tk._tkinter.DONT_WAIT
        for _ in range(64):
            if not app.tk.dooneevent(flags):
                break

    def _wait_idle(self, app: tk.Misc, frame: mmui.ModMergeFrame, timeout: float = 20.0) -> None:
        deadline = time.monotonic() + timeout
        while frame._is_busy() or frame.is_face_preview_loading():
            if time.monotonic() > deadline:
                raise AssertionError("Timed out waiting for background analysis/export/preview worker")
            self._pump_tk(app)
            time.sleep(0.02)
        self._pump_tk(app)

    def test_gui_three_way_preview_zoom_states_degradation_filters_batch_stale_and_cleanup(self) -> None:
        """GOAL Section 5.6: 3-image match, zoom, missing/deleted/no-deps, search/filter/batch/undo, rapid switch, romfs change, clean destroy."""
        rel = "Layout/Textures/Face.arc.zst"
        van_arc = mmf.parse_face_arc_strict((REPO_ROOT / rel).read_bytes(), rel_path=rel, side_label="vanilla")
        a_bytes, b_bytes, frozen = _build_section1_mods(van_arc)
        # Also add a deleted texture in Mod A (FID_アンナ) to verify deleted placeholder in GUI
        a_arc = mmf.parse_face_arc_strict(a_bytes, rel_path=rel, side_label="a")
        a_with_del = _pack_face_arc(van_arc, [t for t in a_arc.bntx.textures if t.name != "FID_アンナ"])

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            van_dir = _make_minimal_vanilla(t / "vanilla", include_faces=("Face.arc.zst",))
            _write_bytes(t / "mod_a" / "romfs", rel, a_with_del)
            _write_bytes(t / "mod_b" / "romfs", rel, b_bytes)

            # Secondary face pack only in Mod A (tests "该侧未提供包，沿用原版" in GUI!)
            rel1 = "Layout/Textures/Face1.arc.zst"
            shutil.copy2(REPO_ROOT / rel1, van_dir / rel1)
            arc1 = mmf.parse_face_arc_strict((REPO_ROOT / rel1).read_bytes(), rel_path=rel1, side_label="van1")
            f1_a = [_clone_parsed_tex(arc1.bntx.texture_by_name["FID_カイ"], "FID_アスワン") if x.name == "FID_アスワン" else x for x in arc1.bntx.textures]
            _write_bytes(t / "mod_a" / "romfs", rel1, _pack_face_arc(arc1, f1_a))

            try:
                root = tk.Tk()
            except tk.TclError as exc:
                self.skipTest(f"Tk display unavailable: {exc}")

            try:
                root.withdraw()
                palette = dict(mv.THEMES["dark"])
                statuses: list[str] = []
                frame = mmui.ModMergeFrame(
                    root,
                    palette,
                    statuses.append,
                    vanilla_dir=van_dir,
                    active_mod_dir=None,
                    romfs_dir=None,
                )
                frame.pack(fill="both", expand=True)
                frame.on_shown()
                frame.set_mod_a(t / "mod_a")
                frame.set_mod_b(t / "mod_b")

                with mock.patch("mod_merge_ui.messagebox.showerror", side_effect=self._fail_unexpected_modal("showerror")):
                    self.assertTrue(frame.start_analysis())
                    self._wait_idle(root, frame)

                assert frame._plan is not None
                cid = mmf.make_face_conflict_id(rel, mmf.TARGET_BNTX_ENTRY, "FID_アスワン")
                self.assertIn(cid, frame._plan.conflicts)
                self.assertEqual(str(frame._export_btn.cget("state")), "disabled")

                # 1. Select conflict FID_アスワン -> verify 3 decoded images match exact Section 1 sources!
                frame.item_tree.selection_set(cid)
                frame._on_item_select()
                self._wait_idle(root, frame)

                self.assertTrue(bool(frame._face_preview_frame.winfo_manager()))
                if mmf.can_decode_face_textures():
                    ref_base = mmf.decode_parsed_texture_to_pil(frozen["FID_アスワン"]).tobytes()
                    ref_a = mmf.decode_parsed_texture_to_pil(frozen["FID_カイ"]).tobytes()
                    ref_b = mmf.decode_parsed_texture_to_pil(frozen["FID_イオ"]).tobytes()
                    self.assertIsNotNone(frame._face_preview_results["base"])
                    self.assertIsNotNone(frame._face_preview_results["a"])
                    self.assertIsNotNone(frame._face_preview_results["b"])
                    assert frame._face_preview_results["base"] is not None
                    assert frame._face_preview_results["a"] is not None
                    assert frame._face_preview_results["b"] is not None
                    self.assertEqual(frame._face_preview_results["base"].pil_image.tobytes(), ref_base)
                    self.assertEqual(frame._face_preview_results["a"].pil_image.tobytes(), ref_a)
                    self.assertEqual(frame._face_preview_results["b"].pil_image.tobytes(), ref_b)

                    # 2. Zoom dialog opens and closes cleanly
                    zwin = frame.open_face_zoom_dialog(None)
                    self.assertIsNotNone(zwin)
                    assert zwin is not None
                    self._pump_tk(root)
                    self.assertEqual(len(getattr(zwin, "_zoom_photos", [])), 3)
                    zwin.destroy()
                    self._pump_tk(root)

                # 3. Inspect missing/added/deleted/inherit-vanilla placeholders via rapid row switches
                iid_added_a = next(iid for iid, it in frame._item_by_iid.items() if it.row_key == "FID_Phase3C_A")
                iid_del_a = next(iid for iid, it in frame._item_by_iid.items() if it.row_key == "FID_アンナ")
                iid_f1_inherit = next(iid for iid, it in frame._item_by_iid.items() if it.rel_path == rel1 and it.row_key == "FID_アスワン")

                # Rapid switch: select added -> deleted -> inherit-vanilla -> added
                for target_iid in (iid_added_a, iid_del_a, iid_f1_inherit):
                    frame.item_tree.selection_set(target_iid)
                    frame._on_item_select()
                self._wait_idle(root, frame)
                # Must settle on iid_f1_inherit (no stale wrong image!)
                self.assertEqual(frame._face_preview_item_iid, iid_f1_inherit)
                self.assertIn("沿用原版", str(frame._face_slots["b"]["source"].cget("text")))

                frame.item_tree.selection_set(iid_added_a)
                frame._on_item_select()
                self._wait_idle(root, frame)
                self.assertIn("原版不存在", str(frame._face_slots["base"]["image"].cget("text")))
                self.assertIn("不存在", str(frame._face_slots["b"]["image"].cget("text")))

                frame.item_tree.selection_set(iid_del_a)
                frame._on_item_select()
                self._wait_idle(root, frame)
                self.assertIn("已删除", str(frame._face_slots["a"]["image"].cget("text")))

                # 4. Graceful degradation when optional decode deps are unavailable
                frame._face_preview_cache.clear()
                with mock.patch("mod_merge_face.missing_face_decode_deps", return_value=["texture2ddecoder"]):
                    frame.item_tree.selection_set(cid)
                    frame._on_item_select()
                    self._wait_idle(root, frame)
                self.assertIn("无法解码", str(frame._face_slots["base"]["image"].cget("text")))
                self.assertIn("texture2ddecoder", str(frame._face_slots["base"]["image"].cget("text")))
                self.assertIn("350×350", str(frame._face_slots["base"]["meta"].cget("text")))

                # 5. Search by Chinese name ("亚丝望"), pack name ("Face1"), filter "仅看冲突", hidden conflict guard
                frame._keyword_var.set("Face1")
                self._pump_tk(root)
                # Conflict in Face.arc.zst is now hidden by keyword filter -> export MUST still be disabled!
                self.assertEqual(str(frame._export_btn.cget("state")), "disabled")
                self.assertEqual(len(frame.item_tree.get_children()), 1)

                frame._keyword_var.set("亚丝望")
                frame._only_conflicts_var.set(True)
                frame._refresh_item_tree()
                self._pump_tk(root)
                self.assertEqual(list(frame.item_tree.get_children()), [cid])

                # 6. Batch apply choice & undo & re-apply & export works even without decode deps
                frame.item_tree.selection_set(cid)
                frame._on_item_select()
                self.assertEqual(frame.apply_choice_to_selection(mm.CHOICE_B), 1)
                self.assertEqual(str(frame._export_btn.cget("state")), "normal")
                self.assertEqual(frame.clear_choice_on_selection(), 1)
                self.assertEqual(str(frame._export_btn.cget("state")), "disabled")
                self.assertEqual(frame.apply_choice_to_selection(mm.CHOICE_B), 1)

                out_gui = t / "out_gui"
                with (
                    mock.patch("mod_merge_ui.messagebox.askokcancel", return_value=True),
                    mock.patch("mod_merge_ui.messagebox.showinfo"),
                    mock.patch("mod_merge_ui.messagebox.showerror", side_effect=self._fail_unexpected_modal("showerror")),
                    mock.patch("mod_merge_face.missing_face_decode_deps", return_value=["texture2ddecoder"]),
                ):
                    self.assertTrue(frame.export_merged_romfs(target_dir=out_gui, run_async=False))
                self.assertTrue((out_gui / "romfs" / rel).is_file())

                # 7. set_romfs_dir() change invalidates plan & cache cleanly
                alt_romfs = t / "alt_romfs"
                alt_romfs.mkdir()
                frame.set_romfs_dir(alt_romfs)
                self._pump_tk(root)
                self.assertIsNone(frame._plan)
                self.assertEqual(len(frame._face_preview_cache), 0)
                self.assertIn("只读 RomFS", str(frame._van_lbl.cget("text")))

                # 8. Destroy leaves zero dangling Tk after callbacks
                frame.destroy()
                self._pump_tk(root)
                self.assertIsNone(frame._poll_after_id)
                self.assertIsNone(frame._export_poll_after_id)
                self.assertIsNone(frame._face_preview_poll_after_id)
            finally:
                try:
                    root.destroy()
                except tk.TclError:
                    pass

    def test_gui_workbench_draft_untouched_and_romfs_dir_propagation(self) -> None:
        """Verify ModViewerApp set_romfs_dir propagates to ModMergeFrame and Person editor draft stays untouched after Face export."""
        rel = "Layout/Textures/Face.arc.zst"
        van_arc = mmf.parse_face_arc_strict((REPO_ROOT / rel).read_bytes(), rel_path=rel, side_label="vanilla")
        a_bytes, b_bytes, _frozen = _build_section1_mods(van_arc)

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            van_dir = _make_minimal_vanilla(
                t / "vanilla",
                include_faces=(),
                include_bins=tuple(
                    p.name for p in sorted((REPO_ROOT / "GameData").glob("*.bin"))
                ),
            )
            ext_romfs = t / "ext_romfs"
            _write_bytes(ext_romfs / "romfs", rel, (REPO_ROOT / rel).read_bytes())
            _write_bytes(t / "mod_a" / "romfs", rel, a_bytes)
            _write_bytes(t / "mod_b" / "romfs", rel, b_bytes)

            try:
                app = mv.ModViewerApp(vanilla_dir=van_dir, mod_dir=None, initial_mode="person_edit")
            except tk.TclError as exc:
                self.skipTest(f"Tk display unavailable: {exc}")

            try:
                app.withdraw()
                app.update_idletasks()
                assert app._person_editor is not None and app._person_editor.session is not None
                p_row = app._person_editor.session.person_table().rows[0]
                orig_hp = int(p_row.values["HP"])
                p_row.values["HP"] = orig_hp + 7
                app._person_editor.session.dirty_bins["person"] = True
                self.assertTrue(app._person_editor.session.has_unsaved_changes())

                app._select_mode("merge")
                app.update_idletasks()
                frame = app._merge_frame
                assert frame is not None

                with mock.patch("mod_viewer.save_ui_settings"):
                    app.set_romfs_dir(ext_romfs)
                self.assertEqual(frame._romfs_dir, ext_romfs)

                frame.set_mod_a(t / "mod_a")
                frame.set_mod_b(t / "mod_b")
                with mock.patch("mod_merge_ui.messagebox.showerror", side_effect=self._fail_unexpected_modal("showerror")):
                    self.assertTrue(frame.start_analysis())
                    self._wait_idle(app, frame)

                assert frame._plan is not None
                cid = mmf.make_face_conflict_id(rel, mmf.TARGET_BNTX_ENTRY, "FID_アスワン")
                self.assertEqual(frame._plan.auto_count, 4)
                self.assertEqual(frame._plan.conflict_count, 1)
                frame.item_tree.selection_set(cid)
                frame._on_item_select()
                frame.apply_choice_to_selection(mm.CHOICE_B)

                out_dir = t / "out_app"
                with (
                    mock.patch("mod_merge_ui.messagebox.askokcancel", return_value=True),
                    mock.patch("mod_merge_ui.messagebox.showinfo"),
                    mock.patch("mod_merge_ui.messagebox.showerror", side_effect=self._fail_unexpected_modal("showerror")),
                ):
                    self.assertTrue(frame.export_merged_romfs(target_dir=out_dir, run_async=False))

                # Person editor unsaved draft must remain completely untouched
                self.assertTrue(app._person_editor.session.has_unsaved_changes())
                self.assertEqual(int(app._person_editor.session.person_table().rows[0].values["HP"]), orig_hp + 7)
            finally:
                try:
                    app.destroy()
                except tk.TclError:
                    pass

    def test_gui_review_r1_p2_romfs_export_sync_stale_preview_and_bounded_worker(self) -> None:
        """Review R1 P2-03, P2-04, P2-06: RomFS switch blocked & rolled back during export, stale preview check, bounded 1 worker on 30 switches."""
        rel = "Layout/Textures/Face.arc.zst"
        van_arc = mmf.parse_face_arc_strict((REPO_ROOT / rel).read_bytes(), rel_path=rel, side_label="vanilla")
        frozen = van_arc.bntx.texture_by_name

        # Build 32 modified textures in Mod A so we can rapidly switch across 30+ uncached rows!
        target_fids = list(van_arc.bntx.texture_order[:32])
        donor = frozen["FID_アレキサンドラ"]
        a_32 = [
            _clone_parsed_tex(donor if n != "FID_アレキサンドラ" else frozen["FID_カイ"], n) if n in target_fids else frozen[n]
            for n in van_arc.bntx.texture_order
        ]
        a_32_zst = _pack_face_arc(van_arc, a_32)
        b_alt_zst = _pack_face_arc(
            van_arc,
            [_clone_parsed_tex(frozen["FID_イオ"], target_fids[0]) if n == target_fids[0] else frozen[n] for n in van_arc.bntx.texture_order],
        )

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            van_dir = _make_minimal_vanilla(
                t / "vanilla",
                include_faces=(),
                include_bins=tuple(p.name for p in sorted((REPO_ROOT / "GameData").glob("*.bin"))),
            )
            romfs_1 = t / "romfs_1"
            romfs_2 = t / "romfs_2"
            _write_bytes(romfs_1 / "romfs", rel, (REPO_ROOT / rel).read_bytes())
            _write_bytes(romfs_2 / "romfs", rel, (REPO_ROOT / rel).read_bytes())
            _write_bytes(t / "mod_a" / "romfs", rel, a_32_zst)
            _write_bytes(t / "mod_b" / "romfs", rel, b_alt_zst)

            try:
                app = mv.ModViewerApp(vanilla_dir=van_dir, mod_dir=None, initial_mode="person_edit")
            except tk.TclError as exc:
                self.skipTest(f"Tk display unavailable: {exc}")

            try:
                app.withdraw()
                app.update_idletasks()
                with mock.patch("mod_viewer.save_ui_settings"):
                    self.assertTrue(app.set_romfs_dir(romfs_1))
                app._select_mode("merge")
                app.update_idletasks()
                frame = app._merge_frame
                assert frame is not None
                assert app._person_editor is not None

                frame.set_mod_a(t / "mod_a")
                frame.set_mod_b(t / "mod_b")
                with mock.patch("mod_merge_ui.messagebox.showerror", side_effect=self._fail_unexpected_modal("showerror")):
                    self.assertTrue(frame.start_analysis())
                    self._wait_idle(app, frame)

                assert frame._plan is not None
                iids = list(frame.item_tree.get_children())
                self.assertGreaterEqual(len(iids), 30)

                # --- P2-06: Rapidly select 30 distinct uncached items -> max 1 bounded worker thread started ---
                for iid in iids[:30]:
                    frame.item_tree.selection_set(iid)
                    frame._on_item_select()
                self._wait_idle(app, frame)
                self.assertLessEqual(frame._face_preview_worker_starts, 1)
                self.assertEqual(frame._face_preview_item_iid, iids[29])
                if mmf.can_decode_face_textures():
                    self.assertIsNotNone(frame._face_preview_results["a"])
                    assert frame._face_preview_results["a"] is not None
                    self.assertTrue(frame._face_preview_results["a"].ok)

                # --- P2-04: Replace Mod A file on disk after analysis -> uncached preview detects stale & does not cache ---
                stale_iid = iids[30]
                _write_bytes(t / "mod_a" / "romfs", rel, b_alt_zst)
                cache_before = len(frame._face_preview_cache)
                frame.item_tree.selection_set(stale_iid)
                frame._on_item_select()
                self._wait_idle(app, frame)
                res_a = frame._face_preview_results["a"]
                self.assertIsNotNone(res_a)
                assert res_a is not None
                self.assertFalse(res_a.ok)
                self.assertTrue(res_a.stale)
                self.assertIn("来源文件已变化", str(frame._face_slots["a"]["image"].cget("text")))
                # Stale Mod A entry must NOT be cached under the old digest
                stale_item = frame._item_by_iid[stale_iid]
                self.assertFalse(
                    any(k[1] == "a" and k[5] == stale_item.row_key for k in frame._face_preview_cache)
                )
                # Restore Mod A for export test
                _write_bytes(t / "mod_a" / "romfs", rel, a_32_zst)

                # --- P2-03: While background export is active, ModViewerApp & sub-editor RomFS switch is refused & rolled back ---
                cid0 = mmf.make_face_conflict_id(rel, mmf.TARGET_BNTX_ENTRY, target_fids[0])
                frame.item_tree.selection_set(cid0)
                frame._on_item_select()
                frame.apply_choice_to_selection(mm.CHOICE_B)

                gate = threading.Event()
                started = threading.Event()
                orig_export = mm.export_merge

                def _gated_export(*args, **kwargs):
                    started.set()
                    gate.wait(timeout=10.0)
                    return orig_export(*args, **kwargs)

                out_bg = t / "out_bg_romfs_guard"
                with (
                    mock.patch("mod_merge.export_merge", side_effect=_gated_export),
                    mock.patch("mod_merge_ui.messagebox.askokcancel", return_value=True),
                    mock.patch("mod_merge_ui.messagebox.showinfo"),
                    mock.patch("mod_viewer.messagebox.showinfo") as mock_vw_info,
                    mock.patch("mod_viewer.save_ui_settings") as mock_save_cfg,
                ):
                    self.assertTrue(frame.export_merged_romfs(target_dir=out_bg, run_async=True))
                    self.assertTrue(started.wait(timeout=5.0))
                    self.assertTrue(frame.is_exporting())

                    # Attempt switching RomFS via app directly AND via sub-editor callback!
                    self.assertFalse(app.set_romfs_dir(romfs_2))
                    app._person_editor.set_romfs_dir(romfs_2, notify_parent=True)

                    self.assertGreaterEqual(mock_vw_info.call_count, 2)
                    self.assertEqual(mock_save_cfg.call_count, 0)
                    self.assertEqual(app._romfs_dir, romfs_1)
                    self.assertEqual(frame._romfs_dir, romfs_1)
                    self.assertEqual(app._person_editor.session.romfs_root, romfs_1 / "romfs")

                    # Direct call on ModMergeFrame during export queues pending sync applied upon completion
                    frame.set_romfs_dir(romfs_2)
                    self.assertEqual(frame._romfs_dir, romfs_1)

                    gate.set()
                    self._wait_idle(app, frame)
                    self.assertFalse(frame.is_exporting())
                    self.assertEqual(frame._romfs_dir, romfs_2)
                    self.assertIsNone(frame._plan)

                # After export completes, app.set_romfs_dir succeeds and syncs everywhere
                with mock.patch("mod_viewer.save_ui_settings"):
                    self.assertTrue(app.set_romfs_dir(romfs_2))
                self.assertEqual(app._romfs_dir, romfs_2)
                self.assertEqual(frame._romfs_dir, romfs_2)
                self.assertEqual(app._person_editor.session.romfs_root, romfs_2 / "romfs")
            finally:
                try:
                    app.destroy()
                except tk.TclError:
                    pass

    def test_gui_review_r3_workbench_vanilla_raw_dir_and_switch(self) -> None:
        """Review R3 P1-01 (live Tk ModViewerApp): preserve outer vanilla_dir across init, merge analysis, ambiguity blocking, and set_vanilla_dir switch."""
        rel = "Layout/Textures/Face.arc.zst"
        van_arc = mmf.parse_face_arc_strict((REPO_ROOT / rel).read_bytes(), rel_path=rel, side_label="vanilla")
        small_texs = list(van_arc.bntx.textures[:4])
        small_van_zst = _pack_face_arc(van_arc, small_texs, other_entries={})
        small_van = mmf.parse_face_arc_strict(small_van_zst, rel_path=rel, side_label="small_van")
        mod_a_zst = _pack_face_arc(small_van, [_clone_parsed_tex(small_texs[1], small_texs[0].name), *small_texs[1:]])
        mod_b_zst = _pack_face_arc(small_van, [small_texs[0], _clone_parsed_tex(small_texs[2], small_texs[1].name), *small_texs[2:]])

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            van_outer = t / "van_outer"
            _make_minimal_vanilla(van_outer / "romfs", include_faces=())
            _write_bytes(van_outer, rel, small_van_zst)  # outer V only
            _write_bytes(t / "mod_a" / "romfs", rel, mod_a_zst)
            _write_bytes(t / "mod_b" / "romfs", rel, mod_b_zst)

            try:
                app = mv.ModViewerApp(vanilla_dir=van_outer, mod_dir=None, initial_mode="merge")
            except tk.TclError as exc:
                self.skipTest(f"Tk display unavailable: {exc}")

            try:
                app.withdraw()
                app.update_idletasks()
                frame = app._merge_frame
                assert frame is not None
                # Ensure no stray saved romfs_dir interferes with vanilla-only resolution
                with mock.patch("mod_viewer.save_ui_settings"):
                    app.set_romfs_dir(None)
                self.assertEqual(app._vanilla_raw_dir, van_outer)
                self.assertEqual(app.vanilla_dir, van_outer / "romfs" / "GameData")
                self.assertEqual(frame._vanilla_dir, van_outer)

                frame.set_mod_a(t / "mod_a")
                frame.set_mod_b(t / "mod_b")

                # 1) Outer Face V only -> resolves cleanly via workbench (2 auto, 0 blockers)
                with mock.patch("mod_merge_ui.messagebox.showerror", side_effect=self._fail_unexpected_modal("showerror")):
                    self.assertTrue(frame.start_analysis())
                    self._wait_idle(app, frame)
                assert frame._plan is not None
                self.assertEqual(frame._plan.vanilla_raw, van_outer)
                self.assertEqual(frame._plan.blocker_count, 0)
                self.assertEqual(frame._plan.auto_count, 2)
                self.assertEqual(str(frame._export_btn.cget("state")), "normal")

                # 2) Place conflicting inner A alongside outer V -> workbench blocks export!
                _write_bytes(van_outer / "romfs", rel, mod_a_zst)
                with mock.patch("mod_merge_ui.messagebox.showerror", side_effect=self._fail_unexpected_modal("showerror")):
                    self.assertTrue(frame.start_analysis())
                    self._wait_idle(app, frame)
                assert frame._plan is not None
                self.assertGreater(frame._plan.blocker_count, 0)
                self.assertTrue(any("同名头像包" in b.reason for b in frame._plan.blockers))
                self.assertEqual(str(frame._export_btn.cget("state")), "disabled")

                # 3) Switch app.set_vanilla_dir(van_outer / "romfs") (same GameData!) -> clears plan & updates merge_frame!
                self.assertTrue(app.set_vanilla_dir(van_outer / "romfs"))
                self.assertEqual(app._vanilla_raw_dir, van_outer / "romfs")
                self.assertEqual(app.vanilla_dir, van_outer / "romfs" / "GameData")
                self.assertEqual(frame._vanilla_dir, van_outer / "romfs")
                self.assertIsNone(frame._plan)

                # Re-analyze with inner romfs -> no ambiguity, succeeds
                with mock.patch("mod_merge_ui.messagebox.showerror", side_effect=self._fail_unexpected_modal("showerror")):
                    self.assertTrue(frame.start_analysis())
                    self._wait_idle(app, frame)
                assert frame._plan is not None
                self.assertEqual(frame._plan.blocker_count, 0)

                # 4) Failed set_vanilla_dir (editor load failure) leaves raw dir, gamedata dir, and merge_frame intact
                bad_dir = t / "nonexistent_vanilla"
                with mock.patch.object(app, "_stage_editor_sessions", side_effect=RuntimeError("boom")):
                    with self.assertRaises(RuntimeError):
                        app.set_vanilla_dir(bad_dir)
                self.assertEqual(app._vanilla_raw_dir, van_outer / "romfs")
                self.assertEqual(app.vanilla_dir, van_outer / "romfs" / "GameData")
                self.assertEqual(frame._vanilla_dir, van_outer / "romfs")
                self.assertIsNotNone(frame._plan)
            finally:
                try:
                    app.destroy()
                except tk.TclError:
                    pass


if __name__ == "__main__":
    unittest.main()
