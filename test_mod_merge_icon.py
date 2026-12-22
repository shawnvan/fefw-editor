"""test_mod_merge_icon.py - Comprehensive tests for Phase 3F Icon_Item/Skill/Job per-texture merge."""
from __future__ import annotations

import copy
import dataclasses
import hashlib
import json
from pathlib import Path
import struct
import tempfile
import threading
import time
import unittest
from unittest import mock

import game_assets as ga
import gamedata_bin as gb
import mod_merge as mm
import mod_merge_face as mmf
import mod_merge_icon as mmi
import mod_merge_plan as mmp
import mod_merge_terrain as mmt
import msbt

HERE = Path(__file__).resolve().parent
VAN_ITEM_ARC = HERE / mmi.ICON_ITEM_ARC_REL
VAN_SKILL_ARC = HERE / mmi.ICON_SKILL_ARC_REL
VAN_JOB_ARC = HERE / mmi.ICON_JOB_ARC_REL
VAN_FACE_ARC = HERE / "Layout" / "Textures" / "Face.arc.zst"
VAN_GD = HERE / "GameData"
VAN_CN = HERE / "CNzh"

HAS_REAL_ICONS = VAN_ITEM_ARC.is_file() and VAN_SKILL_ARC.is_file() and VAN_JOB_ARC.is_file()
HAS_REAL_BINS = (
    (VAN_GD / "Item.bin").is_file()
    and (VAN_GD / "Skill.bin").is_file()
    and (VAN_GD / "Job.bin").is_file()
)
HAS_DECODE = mmi.can_decode_icon_textures()


def _write_bytes(root: Path, rel: str, data: bytes) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return p


def _dir_sha256_manifest(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            rel = p.relative_to(root).as_posix()
            out[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def _clone_tex(src: mmf.ParsedTexture, new_name: str, **overrides) -> mmf.ParsedTexture:
    return dataclasses.replace(src, name=new_name, **overrides)


def _patch_brti_u32(src: mmf.ParsedTexture, offset: int, value: int, *, field_name: str = "") -> mmf.ParsedTexture:
    """Patch a real u32 inside `brti_canonical` so `build_bntx_lossless` emits genuinely modified bytes."""
    buf = bytearray(src.brti_canonical)
    struct.pack_into("<I", buf, offset, value)
    patched = bytes(buf)
    kw: dict = {"brti_canonical": patched}
    if field_name:
        kw[field_name] = value
    return dataclasses.replace(src, **kw)


def _rebuild_arc_bytes(
    template_arc: mmf.ParsedFaceArc,
    textures: list[mmf.ParsedTexture],
    *,
    other_entries: dict[str, bytes] | None = None,
    zstd_level: int = 3,
) -> bytes:
    bntx = mmf.build_bntx_lossless(template_arc.bntx, textures, rel_path="test.arc.zst")
    entries = dict(template_arc.other_entries if other_entries is None else other_entries)
    entries[mmi.TARGET_BNTX_ENTRY] = bntx
    sarc = mmf.build_sarc_lossless(
        entries,
        align=template_arc.sarc_align,
        sarc_version=template_arc.sarc_version,
        hash_key=template_arc.sarc_hash_key,
    )
    return mmf._compress_zstd(sarc, level=zstd_level)


def _build_main_example_variants(van_raw: bytes) -> tuple[mmf.ParsedFaceArc, bytes, bytes, dict[str, mmf.ParsedTexture]]:
    van_arc = mmi.parse_icon_arc_strict(
        van_raw, rel_path=mmi.ICON_SKILL_ARC_REL, side_label="vanilla"
    )
    frozen = {t.name: t for t in van_arc.bntx.textures}
    order = list(van_arc.bntx.texture_order)
    pfx = "IconSkill_SID_"

    def _make(edits: dict[str, str], additions: list[tuple[str, str]]) -> bytes:
        texs = [
            _clone_tex(frozen[edits[n]], n) if n in edits else frozen[n]
            for n in order
        ]
        for new_name, src_name in additions:
            texs.append(_clone_tex(frozen[src_name], new_name))
        return _rebuild_arc_bytes(van_arc, texs)

    a_bytes = _make(
        {pfx + "すり抜け": pfx + "ぶち抜き", pfx + "気分屋": pfx + "はやぶさ"},
        [(pfx + "Phase3F_A", pfx + "なんかいい感じ＋")],
    )
    b_bytes = _make(
        {pfx + "なんかいい感じ": pfx + "なんかいい感じ＋", pfx + "気分屋": pfx + "ぶち抜き＋"},
        [(pfx + "Phase3F_B", pfx + "ぶち抜き")],
    )
    return van_arc, a_bytes, b_bytes, frozen


def _make_mini_vanilla(root: Path, *, include_bins: bool = False, include_skill_dlc: bool = False) -> Path:
    van = root / "vanilla"
    (van / "GameData").mkdir(parents=True, exist_ok=True)
    # Ensure resolve_and_validate_vanilla recognizes this temp dir as a valid vanilla GameData root
    if not include_bins:
        _write_bytes(van, "GameData/_dummy.bin", b"DUMMY")
    if HAS_REAL_ICONS:
        _write_bytes(van, mmi.ICON_ITEM_ARC_REL, VAN_ITEM_ARC.read_bytes())
        _write_bytes(van, mmi.ICON_SKILL_ARC_REL, VAN_SKILL_ARC.read_bytes())
        _write_bytes(van, mmi.ICON_JOB_ARC_REL, VAN_JOB_ARC.read_bytes())
    if include_bins and HAS_REAL_BINS:
        for fn in ("Item.bin", "Skill.bin", "Job.bin"):
            _write_bytes(van, f"GameData/{fn}", (VAN_GD / fn).read_bytes())
        if include_skill_dlc:
            for fn in ("Skill_P0.bin", "Skill_P1.bin", "Item_P0.bin", "Item_P1.bin"):
                p = VAN_GD / fn
                if p.is_file():
                    _write_bytes(van, f"GameData/{fn}", p.read_bytes())
    return van


class TestIconMergeUnitHelpers(unittest.TestCase):
    """Pure unit tests that do not require private game data."""

    def test_whitelist_and_conflict_id_isolation(self) -> None:
        self.assertTrue(mmi.is_icon_arc_rel_path("Layout/Textures/Icon_Item.arc.zst"))
        self.assertTrue(mmi.is_icon_arc_rel_path("layout/textures/icon_skill.arc.zst"))
        self.assertTrue(mmi.is_icon_arc_rel_path("LAYOUT/TEXTURES/ICON_JOB.ARC.ZST"))
        self.assertEqual(
            mmi.canonical_icon_arc_rel("layout/textures/icon_skill.arc.zst"),
            "Layout/Textures/Icon_Skill.arc.zst",
        )
        for non_wl in (
            "Layout/Textures/Icon_MiniMap.arc.zst",
            "Layout/Textures/Icon_Symbol.arc.zst",
            "Layout/Textures/Icon_Symbol_Large.arc.zst",
            "Layout/Textures/Icon_System.arc.zst",
            "Layout/Textures/Icon_SkillExtra.arc.zst",
            "OtherDir/Icon_Skill.arc.zst",
            "Layout/Textures/Face.arc.zst",
        ):
            self.assertFalse(mmi.is_icon_arc_rel_path(non_wl), non_wl)
            self.assertFalse(mmf.is_face_arc_rel_path(mmi.ICON_SKILL_ARC_REL))

        cid = mmi.make_icon_conflict_id(mmi.ICON_SKILL_ARC_REL, mmi.TARGET_BNTX_ENTRY, "IconSkill_SID_気分屋")
        self.assertEqual(
            cid,
            mm.make_conflict_id(mmi.ICON_SKILL_ARC_REL, "Icon", mmi.TARGET_BNTX_ENTRY, "IconSkill_SID_気分屋", "texture"),
        )
        self.assertNotEqual(
            cid,
            mmf.make_face_conflict_id(mmi.ICON_SKILL_ARC_REL, mmi.TARGET_BNTX_ENTRY, "IconSkill_SID_気分屋"),
        )

    def test_job_clr_naming_rules(self) -> None:
        self.assertTrue(mmi.is_job_clr_texture_name("JID_アトラスベア_Clr"))
        self.assertFalse(mmi.is_job_clr_texture_name("_Clr"))
        self.assertFalse(mmi.is_job_clr_texture_name("JID_アトラスベア_clr"))
        self.assertFalse(mmi.is_job_clr_texture_name("JID_アトラスベア"))
        self.assertEqual(mmi.job_pair_base_name("JID_アトラスベア_Clr"), "JID_アトラスベア")
        self.assertEqual(mmi.job_pair_partner_name("JID_アトラスベア"), "JID_アトラスベア_Clr")
        self.assertEqual(mmi.job_pair_partner_name("JID_アトラスベア_Clr"), "JID_アトラスベア")


@unittest.skipUnless(HAS_REAL_ICONS, "Local real Icon_*.arc.zst fixtures not present")
class TestIconMergeGroup1And2(unittest.TestCase):
    """GOAL Section 5 Groups 1 & 2: Main example, 966-texture rebuild, multi-pack & edge cases."""

    def test_all_966_vanilla_textures_lossless_rebuild(self) -> None:
        total = 0
        expected_counts = {
            mmi.ICON_ITEM_ARC_REL: 84,
            mmi.ICON_SKILL_ARC_REL: 549,
            mmi.ICON_JOB_ARC_REL: 333,
        }
        for rel, path in (
            (mmi.ICON_ITEM_ARC_REL, VAN_ITEM_ARC),
            (mmi.ICON_SKILL_ARC_REL, VAN_SKILL_ARC),
            (mmi.ICON_JOB_ARC_REL, VAN_JOB_ARC),
        ):
            raw = path.read_bytes()
            arc = mmi.parse_icon_arc_strict(raw, rel_path=rel, side_label="vanilla")
            self.assertEqual(len(arc.bntx.textures), expected_counts[rel], rel)
            total += len(arc.bntx.textures)
            if rel == mmi.ICON_SKILL_ARC_REL:
                self.assertEqual((arc.bntx.texture_by_name["IconSkill_SID_格闘命中＋７"].width,
                                  arc.bntx.texture_by_name["IconSkill_SID_格闘命中＋７"].height), (41, 40))
                self.assertEqual((arc.bntx.texture_by_name["IconSkill_SID_格闘回避＋７"].width,
                                  arc.bntx.texture_by_name["IconSkill_SID_格闘回避＋７"].height), (40, 41))
            if rel == mmi.ICON_JOB_ARC_REL:
                self.assertTrue(all(t.fmt == 0x0B06 for t in arc.bntx.textures))
            rebuilt = _rebuild_arc_bytes(arc, list(arc.bntx.textures))
            rb_arc = mmi.parse_icon_arc_strict(
                rebuilt,
                rel_path=rel,
                side_label="rebuilt",
                require_resdic_lookup=True,
                require_canonical_rlt=True,
            )
            self.assertTrue(mmf.arcs_semantically_equal(arc, rb_arc), rel)
            self.assertEqual(rb_arc.bntx.texture_order, arc.bntx.texture_order, rel)
        self.assertEqual(total, 966)

    def test_main_example_two_exports_swap_and_omission(self) -> None:
        pfx = "IconSkill_SID_"
        van_raw = VAN_SKILL_ARC.read_bytes()
        van_arc, a_bytes, b_bytes, frozen = _build_main_example_variants(van_raw)

        # Verify exact full SHA-256 and GOAL §1.3 12-char prefixes
        self.assertTrue(frozen[pfx + "気分屋"].data_sha256.startswith("1897d666e5f9"))
        self.assertTrue(frozen[pfx + "はやぶさ"].data_sha256.startswith("18b33846d24c"))
        self.assertTrue(frozen[pfx + "ぶち抜き＋"].data_sha256.startswith("833401e1ee7c"))

        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            van_dir = _make_mini_vanilla(t, include_bins=False)
            mod_a = t / "mod_a"
            mod_b = t / "mod_b"
            _write_bytes(mod_a, mmi.ICON_SKILL_ARC_REL, a_bytes)
            _write_bytes(mod_b, mmi.ICON_SKILL_ARC_REL, b_bytes)
            in_digests_before = {
                "van": _dir_sha256_manifest(van_dir),
                "a": _dir_sha256_manifest(mod_a),
                "b": _dir_sha256_manifest(mod_b),
            }

            plan = mm.analyze_merge(van_dir, mod_a, mod_b)
            self.assertEqual(plan.auto_count, 4)
            self.assertEqual(plan.conflict_count, 1)
            self.assertEqual(plan.blocker_count, 0)
            self.assertEqual(plan.files[mmi.ICON_SKILL_ARC_REL].category, "icon")
            cid = mmi.make_icon_conflict_id(mmi.ICON_SKILL_ARC_REL, mmi.TARGET_BNTX_ENTRY, pfx + "気分屋")
            self.assertIn(cid, plan.conflicts)

            # Unselected export must fail
            with self.assertRaises(mm.MergeConflictUnresolvedError):
                mm.export_merge(plan, {}, t / "out_unselected")

            # Export 1: choose B
            out_b = t / "out_b"
            res_b = mm.export_merge(plan, {cid: mm.CHOICE_B}, out_b)
            self.assertIn("图标", res_b["validation_summary"])
            disk_b = mmi.parse_icon_arc_strict(
                (out_b / "romfs" / mmi.ICON_SKILL_ARC_REL).read_bytes(),
                rel_path=mmi.ICON_SKILL_ARC_REL,
                side_label="disk_b",
                require_resdic_lookup=True,
                require_canonical_rlt=True,
            )
            self.assertEqual(len(disk_b.bntx.textures), 551)

            # Export 2: choose BASE
            out_base = t / "out_base"
            mm.export_merge(plan, {cid: mm.CHOICE_BASE}, out_base)
            disk_base = mmi.parse_icon_arc_strict(
                (out_base / "romfs" / mmi.ICON_SKILL_ARC_REL).read_bytes(),
                rel_path=mmi.ICON_SKILL_ARC_REL,
                side_label="disk_base",
                require_resdic_lookup=True,
                require_canonical_rlt=True,
            )
            self.assertEqual(len(disk_base.bntx.textures), 551)

            expected_b_src = {
                pfx + "すり抜け": pfx + "ぶち抜き",
                pfx + "なんかいい感じ": pfx + "なんかいい感じ＋",
                pfx + "気分屋": pfx + "ぶち抜き＋",
                pfx + "Phase3F_A": pfx + "なんかいい感じ＋",
                pfx + "Phase3F_B": pfx + "ぶち抜き",
            }
            expected_base_src = dict(expected_b_src)
            expected_base_src[pfx + "気分屋"] = pfx + "気分屋"

            for target_name, exp_src in expected_b_src.items():
                self.assertEqual(disk_b.bntx.texture_by_name[target_name].data, frozen[exp_src].data)
                self.assertEqual(
                    disk_b.bntx.texture_by_name[target_name].semantic_attr_key,
                    frozen[exp_src].semantic_attr_key,
                )
            for target_name, exp_src in expected_base_src.items():
                self.assertEqual(disk_base.bntx.texture_by_name[target_name].data, frozen[exp_src].data)
                self.assertEqual(
                    disk_base.bntx.texture_by_name[target_name].semantic_attr_key,
                    frozen[exp_src].semantic_attr_key,
                )
            # Untouched 546 vanilla textures identical
            touched = set(expected_b_src)
            untouched_names = [n for n in van_arc.bntx.texture_order if n not in touched]
            self.assertEqual(len(untouched_names), 546)
            for n in untouched_names:
                self.assertTrue(mmf.textures_semantically_equal(disk_b.bntx.texture_by_name[n], frozen[n]))
                self.assertTrue(mmf.textures_semantically_equal(disk_base.bntx.texture_by_name[n], frozen[n]))

            # Only 気分屋 differs between disk_b and disk_base
            diffs = [
                n for n in disk_b.bntx.texture_order
                if not mmf.textures_semantically_equal(disk_b.bntx.texture_by_name[n], disk_base.bntx.texture_by_name[n])
            ]
            self.assertEqual(diffs, [pfx + "気分屋"])

            # Verify isolated resolver (zero vanilla / PNG fallback) hits Phase3F_A/B
            iso = mmi._IsolatedIconArcResolver(
                mmi.ICON_SKILL_ARC_REL, frozenset(disk_b.bntx.texture_by_name.keys())
            )
            self.assertEqual(iso.resolve_skill_icon_detail("SID_Phase3F_A"), (pfx + "Phase3F_A", "auto", ""))
            self.assertEqual(iso.resolve_skill_icon_detail("SID_Phase3F_B"), (pfx + "Phase3F_B", "auto", ""))

            # Swapped A/B with swapped choice (A) produces semantically identical archive to disk_b
            plan_sw = mm.analyze_merge(van_dir, mod_b, mod_a)
            out_sw = t / "out_sw"
            mm.export_merge(plan_sw, {cid: mm.CHOICE_A}, out_sw)
            disk_sw = mmi.parse_icon_arc_strict(
                (out_sw / "romfs" / mmi.ICON_SKILL_ARC_REL).read_bytes(),
                rel_path=mmi.ICON_SKILL_ARC_REL,
                side_label="disk_sw",
                require_resdic_lookup=True,
                require_canonical_rlt=True,
            )
            self.assertTrue(mmf.arcs_semantically_equal(disk_b, disk_sw))

            # Input directories completely untouched
            self.assertEqual(_dir_sha256_manifest(van_dir), in_digests_before["van"])
            self.assertEqual(_dir_sha256_manifest(mod_a), in_digests_before["a"])
            self.assertEqual(_dir_sha256_manifest(mod_b), in_digests_before["b"])

            # Pure revert to BASE omits archive and records in reverted_paths
            a_only_k = _rebuild_arc_bytes(
                van_arc,
                [_clone_tex(frozen[pfx + "はやぶさ"], n) if n == pfx + "気分屋" else frozen[n] for n in van_arc.bntx.texture_order],
            )
            b_only_k = _rebuild_arc_bytes(
                van_arc,
                [_clone_tex(frozen[pfx + "ぶち抜き＋"], n) if n == pfx + "気分屋" else frozen[n] for n in van_arc.bntx.texture_order],
            )
            _write_bytes(t / "rev_a", mmi.ICON_SKILL_ARC_REL, a_only_k)
            _write_bytes(t / "rev_b", mmi.ICON_SKILL_ARC_REL, b_only_k)
            plan_rev = mm.analyze_merge(van_dir, t / "rev_a", t / "rev_b")
            res_rev = mm.export_merge(plan_rev, {cid: mm.CHOICE_BASE}, t / "out_rev")
            self.assertIn(mmi.ICON_SKILL_ARC_REL, res_rev["reverted_paths"])
            self.assertFalse((t / "out_rev" / "romfs" / mmi.ICON_SKILL_ARC_REL).exists())

    def test_three_packs_mixed_cross_pack_same_name_and_dedup(self) -> None:
        item_arc = mmi.parse_icon_arc_strict(VAN_ITEM_ARC.read_bytes(), rel_path=mmi.ICON_ITEM_ARC_REL, side_label="v_item")
        skill_arc = mmi.parse_icon_arc_strict(VAN_SKILL_ARC.read_bytes(), rel_path=mmi.ICON_SKILL_ARC_REL, side_label="v_skill")
        job_arc = mmi.parse_icon_arc_strict(VAN_JOB_ARC.read_bytes(), rel_path=mmi.ICON_JOB_ARC_REL, side_label="v_job")

        it_texs = list(item_arc.bntx.textures)
        sk_texs = list(skill_arc.bntx.textures)
        jb_texs = list(job_arc.bntx.textures)
        # Same texture name added with different content in Icon_Item and Icon_Skill
        shared_new = "Shared_Phase3F_Dup"
        it_a = _rebuild_arc_bytes(item_arc, [*it_texs, _clone_tex(it_texs[0], shared_new), _clone_tex(it_texs[1], "SameAdd")])
        it_b = _rebuild_arc_bytes(item_arc, [*it_texs, _clone_tex(it_texs[2], shared_new), _clone_tex(it_texs[1], "SameAdd")])
        sk_a = _rebuild_arc_bytes(skill_arc, [*sk_texs, _clone_tex(sk_texs[0], shared_new)])
        sk_b = _rebuild_arc_bytes(skill_arc, [*sk_texs, _clone_tex(sk_texs[1], shared_new)])
        # Different compression level on unchanged job pack -> zero change
        jb_same = _rebuild_arc_bytes(job_arc, jb_texs, zstd_level=1)

        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            van = _make_mini_vanilla(t)
            _write_bytes(t / "a", mmi.ICON_ITEM_ARC_REL, it_a)
            _write_bytes(t / "b", mmi.ICON_ITEM_ARC_REL, it_b)
            _write_bytes(t / "a", mmi.ICON_SKILL_ARC_REL, sk_a)
            _write_bytes(t / "b", mmi.ICON_SKILL_ARC_REL, sk_b)
            _write_bytes(t / "a", mmi.ICON_JOB_ARC_REL, jb_same)
            _write_bytes(t / "b", mmi.ICON_JOB_ARC_REL, jb_same)

            plan = mm.analyze_merge(van, t / "a", t / "b")
            self.assertEqual(plan.blocker_count, 0)
            self.assertEqual(plan.conflict_count, 2)
            self.assertEqual(plan.auto_count, 1)  # SameAdd deduped once
            self.assertIn(mmi.ICON_JOB_ARC_REL, plan.unchanged_files)
            cid_it = mmi.make_icon_conflict_id(mmi.ICON_ITEM_ARC_REL, mmi.TARGET_BNTX_ENTRY, shared_new)
            cid_sk = mmi.make_icon_conflict_id(mmi.ICON_SKILL_ARC_REL, mmi.TARGET_BNTX_ENTRY, shared_new)
            self.assertNotEqual(cid_it, cid_sk)

            out = t / "out"
            mm.export_merge(plan, {cid_it: mm.CHOICE_A, cid_sk: mm.CHOICE_B}, out)
            rb_it = mmi.parse_icon_arc_strict((out / "romfs" / mmi.ICON_ITEM_ARC_REL).read_bytes(), rel_path=mmi.ICON_ITEM_ARC_REL, side_label="rb_it")
            rb_sk = mmi.parse_icon_arc_strict((out / "romfs" / mmi.ICON_SKILL_ARC_REL).read_bytes(), rel_path=mmi.ICON_SKILL_ARC_REL, side_label="rb_sk")
            self.assertEqual(rb_it.bntx.texture_by_name[shared_new].data, it_texs[0].data)
            self.assertEqual(rb_sk.bntx.texture_by_name[shared_new].data, sk_texs[1].data)

    def test_delete_vs_mod_drop_add_empty_pack_no_baseline_and_extra_sarc(self) -> None:
        item_arc = mmi.parse_icon_arc_strict(VAN_ITEM_ARC.read_bytes(), rel_path=mmi.ICON_ITEM_ARC_REL, side_label="v_item")
        it_texs = list(item_arc.bntx.textures)
        t_last = it_texs[-1]
        t_del_mod = it_texs[0]

        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            van = _make_mini_vanilla(t)

            # 1. Delete vs modify (all 3 choices), conflicting add dropped via BASE, extra SARC member preserved
            a_texs = [_clone_tex(it_texs[1], t_last.name) if x.name == t_last.name else x for x in it_texs if x.name != t_del_mod.name]
            a_texs.append(_clone_tex(it_texs[2], "NewConflict"))
            b_texs = [_clone_tex(it_texs[3], t_del_mod.name) if x.name == t_del_mod.name else x for x in it_texs]
            b_texs.append(_clone_tex(it_texs[4], "NewConflict"))
            _write_bytes(t / "a", mmi.ICON_ITEM_ARC_REL, _rebuild_arc_bytes(item_arc, a_texs, other_entries={"extra_a.bin": b"hello"}))
            _write_bytes(t / "b", mmi.ICON_ITEM_ARC_REL, _rebuild_arc_bytes(item_arc, b_texs))
            plan = mm.analyze_merge(van, t / "a", t / "b")
            cid_dm = mmi.make_icon_conflict_id(mmi.ICON_ITEM_ARC_REL, mmi.TARGET_BNTX_ENTRY, t_del_mod.name)
            cid_nc = mmi.make_icon_conflict_id(mmi.ICON_ITEM_ARC_REL, mmi.TARGET_BNTX_ENTRY, "NewConflict")

            # Choose A (delete) + BASE (drop NewConflict)
            out1 = t / "out1"
            mm.export_merge(plan, {cid_dm: mm.CHOICE_A, cid_nc: mm.CHOICE_BASE}, out1)
            rb1 = mmi.parse_icon_arc_strict((out1 / "romfs" / mmi.ICON_ITEM_ARC_REL).read_bytes(), rel_path=mmi.ICON_ITEM_ARC_REL, side_label="rb1")
            self.assertNotIn(t_del_mod.name, rb1.bntx.texture_by_name)
            self.assertNotIn("NewConflict", rb1.bntx.texture_by_name)
            self.assertEqual(rb1.other_entries.get("extra_a.bin"), b"hello")

            # Choose B (keep mod) + A (NewConflict)
            out2 = t / "out2"
            mm.export_merge(plan, {cid_dm: mm.CHOICE_B, cid_nc: mm.CHOICE_A}, out2)
            rb2 = mmi.parse_icon_arc_strict((out2 / "romfs" / mmi.ICON_ITEM_ARC_REL).read_bytes(), rel_path=mmi.ICON_ITEM_ARC_REL, side_label="rb2")
            self.assertEqual(rb2.bntx.texture_by_name[t_del_mod.name].data, it_texs[3].data)
            self.assertEqual(rb2.bntx.texture_by_name["NewConflict"].data, it_texs[2].data)

            # Choose BASE (restore vanilla) + B (NewConflict)
            out3 = t / "out3"
            mm.export_merge(plan, {cid_dm: mm.CHOICE_BASE, cid_nc: mm.CHOICE_B}, out3)
            rb3 = mmi.parse_icon_arc_strict((out3 / "romfs" / mmi.ICON_ITEM_ARC_REL).read_bytes(), rel_path=mmi.ICON_ITEM_ARC_REL, side_label="rb3")
            self.assertEqual(rb3.bntx.texture_by_name[t_del_mod.name].data, t_del_mod.data)
            self.assertEqual(rb3.bntx.texture_by_name["NewConflict"].data, it_texs[4].data)

            # 2. Extra SARC member conflict -> blocked
            _write_bytes(t / "ea", mmi.ICON_ITEM_ARC_REL, _rebuild_arc_bytes(item_arc, it_texs, other_entries={"x.bin": b"A"}))
            _write_bytes(t / "eb", mmi.ICON_ITEM_ARC_REL, _rebuild_arc_bytes(item_arc, it_texs, other_entries={"x.bin": b"B"}))
            plan_e = mm.analyze_merge(van, t / "ea", t / "eb")
            self.assertGreater(plan_e.blocker_count, 0)

            # 3. Attribute-only diff (comp_sel) detected as conflict
            t0_mod_a = _patch_brti_u32(it_texs[0], 0x58, 0x05020304, field_name="comp_sel")
            t0_mod_b = _patch_brti_u32(it_texs[0], 0x58, 0x05040203, field_name="comp_sel")
            _write_bytes(t / "aa", mmi.ICON_ITEM_ARC_REL, _rebuild_arc_bytes(item_arc, [t0_mod_a, *it_texs[1:]]))
            _write_bytes(t / "ab", mmi.ICON_ITEM_ARC_REL, _rebuild_arc_bytes(item_arc, [t0_mod_b, *it_texs[1:]]))
            plan_a = mm.analyze_merge(van, t / "aa", t / "ab")
            self.assertEqual(plan_a.conflict_count, 1)

            # 4. Empty output pack (deleting all textures from a 2-texture synthetic vanilla)
            van2 = t / "van2"
            _write_bytes(van2, "GameData/_dummy.bin", b"DUMMY")
            two_raw = _rebuild_arc_bytes(item_arc, it_texs[:2])
            _write_bytes(van2, mmi.ICON_ITEM_ARC_REL, two_raw)
            _write_bytes(t / "emp_a", mmi.ICON_ITEM_ARC_REL, _rebuild_arc_bytes(item_arc, it_texs[:1]))
            _write_bytes(t / "emp_b", mmi.ICON_ITEM_ARC_REL, _rebuild_arc_bytes(item_arc, it_texs[1:2]))
            plan_emp = mm.analyze_merge(van2, t / "emp_a", t / "emp_b")
            self.assertEqual(plan_emp.auto_count, 2)
            out_emp = t / "out_emp"
            res_emp = mm.export_merge(plan_emp, {}, out_emp)
            self.assertNotIn(mmi.ICON_ITEM_ARC_REL, res_emp["reverted_paths"])
            rb_emp = mmi.parse_icon_arc_strict(
                (out_emp / "romfs" / mmi.ICON_ITEM_ARC_REL).read_bytes(),
                rel_path=mmi.ICON_ITEM_ARC_REL,
                side_label="emp",
                require_resdic_lookup=True,
                require_canonical_rlt=True,
            )
            self.assertEqual(len(rb_emp.bntx.textures), 0)

            # 5. No vanilla baseline: single-side add passes, identical passes, differing blocks
            empty_van = t / "empty_van"
            _write_bytes(empty_van, "GameData/_dummy.bin", b"DUMMY")
            _write_bytes(t / "nb_a", mmi.ICON_ITEM_ARC_REL, two_raw)
            (t / "nb_b").mkdir()
            self.assertEqual(mm.analyze_merge(empty_van, t / "nb_a", t / "nb_b").blocker_count, 0)
            _write_bytes(t / "nb_b", mmi.ICON_ITEM_ARC_REL, _rebuild_arc_bytes(item_arc, it_texs[:2], zstd_level=1))
            self.assertEqual(mm.analyze_merge(empty_van, t / "nb_a", t / "nb_b").blocker_count, 0)
            _write_bytes(t / "nb_b", mmi.ICON_ITEM_ARC_REL, _rebuild_arc_bytes(item_arc, it_texs[1:3]))
            self.assertGreater(mm.analyze_merge(empty_van, t / "nb_a", t / "nb_b").blocker_count, 0)

    def test_corrupt_icon_skill_blocks_and_non_whitelist_stays_resource(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            van = _make_mini_vanilla(t)
            _write_bytes(t / "a", mmi.ICON_SKILL_ARC_REL, b"CORRUPT_NOT_ZSTD")
            _write_bytes(t / "b", mmi.ICON_SKILL_ARC_REL, VAN_SKILL_ARC.read_bytes())
            plan_bad = mm.analyze_merge(van, t / "a", t / "b")
            self.assertEqual(plan_bad.files[mmi.ICON_SKILL_ARC_REL].category, "icon")
            self.assertEqual(plan_bad.blocker_count, 1)

            # Non-whitelist packages stay on generic resource rule
            for nwl in (
                "Layout/Textures/Icon_MiniMap.arc.zst",
                "Layout/Textures/Icon_Symbol.arc.zst",
                "Layout/Textures/Icon_Symbol_Large.arc.zst",
                "Layout/Textures/Icon_System.arc.zst",
                "Layout/Textures/Icon_SkillExtra.arc.zst",
                "OtherDir/Icon_Skill.arc.zst",
            ):
                _write_bytes(t / "nwl_a", nwl, b"AAA")
                _write_bytes(t / "nwl_b", nwl, b"BBB")
            plan_nwl = mm.analyze_merge(van, t / "nwl_a", t / "nwl_b")
            self.assertEqual(plan_nwl.blocker_count, 0)
            for nwl in (
                "Layout/Textures/Icon_MiniMap.arc.zst",
                "Layout/Textures/Icon_Symbol.arc.zst",
                "Layout/Textures/Icon_Symbol_Large.arc.zst",
                "Layout/Textures/Icon_System.arc.zst",
                "Layout/Textures/Icon_SkillExtra.arc.zst",
                "OtherDir/Icon_Skill.arc.zst",
            ):
                nwl_fp = plan_nwl.files[nwl]
                nwl_cid = mm.make_resource_conflict_id(nwl)
                self.assertEqual(nwl_fp.category, "resource", nwl)
                self.assertEqual(nwl_fp.strategy, "choose_resource", nwl)
                self.assertEqual(nwl_fp.conflict_count, 1, nwl)
                self.assertEqual(nwl_fp.blocker_count, 0, nwl)
                self.assertIn(nwl_cid, plan_nwl.conflicts, nwl)
                self.assertNotIn(nwl, plan_nwl.icon_baseline_records, nwl)


@unittest.skipUnless(HAS_REAL_ICONS and HAS_REAL_BINS, "Local real Icon_*.arc.zst or GameData/*.bin fixtures not present")
class TestIconMergeGroup3And4(unittest.TestCase):
    """GOAL Section 5 Groups 3 & 4: Shared refs, Job layering, BIN validation, Plan reuse & fault injection."""

    def test_shared_object_counts_base_and_dlc(self) -> None:
        it_names = mmi.build_tex_names_from_archive(VAN_ITEM_ARC.read_bytes(), mmi.ICON_ITEM_ARC_REL, "v")
        sk_names = mmi.build_tex_names_from_archive(VAN_SKILL_ARC.read_bytes(), mmi.ICON_SKILL_ARC_REL, "v")
        jb_names = mmi.build_tex_names_from_archive(VAN_JOB_ARC.read_bytes(), mmi.ICON_JOB_ARC_REL, "v")

        it_refs = mmi.collect_icon_refs_from_bins(
            "item", it_names, [("GameData/Item.bin", "アイテム", False, gb.read_bin(VAN_GD / "Item.bin"))]
        )
        self.assertEqual(len(it_refs["IconItem_特殊"]), 144)

        sk_refs = mmi.collect_icon_refs_from_bins(
            "skill", sk_names, [("GameData/Skill.bin", "スキル", False, gb.read_bin(VAN_GD / "Skill.bin"))]
        )
        k_refs = sk_refs["IconSkill_SID_気分屋"]
        self.assertEqual(len(k_refs), 15)
        self.assertIn("SID_気分屋", {r.row_id for r in k_refs})
        self.assertIn("SID_気分屋＋", {r.row_id for r in k_refs})

        jb_refs = mmi.collect_icon_refs_from_bins(
            "job", jb_names, [("GameData/Job.bin", "兵種", False, gb.read_bin(VAN_GD / "Job.bin"))]
        )
        camel_ids = {r.row_id for r in jb_refs["JID_騎甲駝兵男"]}
        self.assertIn("JID_騎甲駝兵", camel_ids)
        self.assertIn("JID_騎甲駝兵下馬", camel_ids)

    def test_job_layer_atlas_bear_split_composite_and_rules(self) -> None:
        jb_arc = mmi.parse_icon_arc_strict(VAN_JOB_ARC.read_bytes(), rel_path=mmi.ICON_JOB_ARC_REL, side_label="v_job")
        frozen = {t.name: t for t in jb_arc.bntx.textures}
        order = list(jb_arc.bntx.texture_order)
        base_n = "JID_アトラスベア"
        clr_n = "JID_アトラスベア_Clr"
        # Pick distinct same-size, same-format donor textures
        donor_base = next(t for t in jb_arc.bntx.textures if not mmi.is_job_clr_texture_name(t.name) and t.name != base_n and t.data_sha256 != frozen[base_n].data_sha256)
        donor_clr = next(t for t in jb_arc.bntx.textures if mmi.is_job_clr_texture_name(t.name) and t.name != clr_n and t.data_sha256 != frozen[clr_n].data_sha256)

        a_texs = [_clone_tex(donor_base, base_n) if n == base_n else frozen[n] for n in order]
        b_texs = [_clone_tex(donor_clr, clr_n) if n == clr_n else frozen[n] for n in order]

        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            van = _make_mini_vanilla(t, include_bins=True)
            _write_bytes(t / "a", mmi.ICON_JOB_ARC_REL, _rebuild_arc_bytes(jb_arc, a_texs))
            _write_bytes(t / "b", mmi.ICON_JOB_ARC_REL, _rebuild_arc_bytes(jb_arc, b_texs))

            plan = mm.analyze_merge(van, t / "a", t / "b")
            self.assertEqual(plan.auto_count, 2)
            self.assertEqual(plan.conflict_count, 0)
            self.assertEqual(plan.blocker_count, 0)
            self.assertTrue(any("跨来源混合" in w for w in plan.warnings))

            out = t / "out"
            mm.export_merge(plan, {}, out)
            rb = mmi.parse_icon_arc_strict(
                (out / "romfs" / mmi.ICON_JOB_ARC_REL).read_bytes(),
                rel_path=mmi.ICON_JOB_ARC_REL,
                side_label="rb_job",
                require_resdic_lookup=True,
                require_canonical_rlt=True,
            )
            self.assertEqual(rb.bntx.texture_by_name[base_n].data, donor_base.data)
            self.assertEqual(rb.bntx.texture_by_name[clr_n].data, donor_clr.data)

            if HAS_DECODE:
                b_img = mmf.decode_parsed_texture_to_pil(rb.bntx.texture_by_name[base_n])
                c_img = mmf.decode_parsed_texture_to_pil(rb.bntx.texture_by_name[clr_n])
                comp1 = mmi.composite_job_icon_preview(b_img, c_img, tint_rgb=(82, 160, 255))
                comp2 = ga.GameAssetResolver._composite_job_clr_layer(b_img, c_img, (82, 160, 255))
                self.assertEqual(comp1.tobytes(), comp2.tobytes())

            # Deleting _Clr of existing pair -> warning (NOT blocker)
            _write_bytes(t / "dc_a", mmi.ICON_JOB_ARC_REL, _rebuild_arc_bytes(jb_arc, [frozen[n] for n in order if n != clr_n]))
            (t / "dc_b").mkdir()
            plan_dc = mm.analyze_merge(van, t / "dc_a", t / "dc_b")
            self.assertEqual(plan_dc.blocker_count, 0)
            self.assertTrue(any("着色层被删除" in w for w in plan_dc.warnings))

            # New orphan _Clr -> blocker!
            _write_bytes(t / "or_a", mmi.ICON_JOB_ARC_REL, _rebuild_arc_bytes(jb_arc, [*jb_arc.bntx.textures, _clone_tex(donor_clr, "JID_NewOrphan_Clr")]))
            (t / "or_b").mkdir()
            plan_or = mm.analyze_merge(van, t / "or_a", t / "or_b")
            self.assertGreater(plan_or.blocker_count, 0)
            self.assertTrue(any("孤立着色层" in b.reason for b in plan_or.blockers))

            # Pair dimension mismatch -> blocker!
            bad_dim_clr = _patch_brti_u32(
                _patch_brti_u32(_clone_tex(donor_clr, clr_n), 0x24, 16, field_name="width"),
                0x28,
                16,
                field_name="height",
            )
            _write_bytes(t / "dm_a", mmi.ICON_JOB_ARC_REL, _rebuild_arc_bytes(jb_arc, [bad_dim_clr if n == clr_n else frozen[n] for n in order]))
            (t / "dm_b").mkdir()
            plan_dm = mm.analyze_merge(van, t / "dm_a", t / "dm_b")
            self.assertGreater(plan_dm.blocker_count, 0)
            self.assertTrue(any("尺寸不兼容" in b.reason for b in plan_dm.blockers))

            # Pure new standalone base sprite -> passes silently!
            _write_bytes(t / "st_a", mmi.ICON_JOB_ARC_REL, _rebuild_arc_bytes(jb_arc, [*jb_arc.bntx.textures, _clone_tex(donor_base, "JID_NewStandalone")]))
            (t / "st_b").mkdir()
            plan_st = mm.analyze_merge(van, t / "st_a", t / "st_b")
            self.assertEqual(plan_st.blocker_count, 0)

    def test_bin_reference_integrity_explicit_block_and_retry(self) -> None:
        sk_arc = mmi.parse_icon_arc_strict(VAN_SKILL_ARC.read_bytes(), rel_path=mmi.ICON_SKILL_ARC_REL, side_label="v_sk")
        frozen = {t.name: t for t in sk_arc.bntx.textures}
        order = list(sk_arc.bntx.texture_order)
        target_tex = "IconSkill_SID_気分屋"  # Explicitly hit by 14 rows in Skill.bin!

        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            van = _make_mini_vanilla(t, include_bins=True)

            # A modifies target_tex, B deletes target_tex -> choosing B MUST block export!
            donor = frozen["IconSkill_SID_はやぶさ"]
            _write_bytes(t / "a", mmi.ICON_SKILL_ARC_REL, _rebuild_arc_bytes(sk_arc, [_clone_tex(donor, target_tex) if n == target_tex else frozen[n] for n in order]))
            _write_bytes(t / "b", mmi.ICON_SKILL_ARC_REL, _rebuild_arc_bytes(sk_arc, [frozen[n] for n in order if n != target_tex]))
            plan = mm.analyze_merge(van, t / "a", t / "b")
            cid = mmi.make_icon_conflict_id(mmi.ICON_SKILL_ARC_REL, mmi.TARGET_BNTX_ENTRY, target_tex)
            with self.assertRaises(mm.MergeValidationError) as ctx:
                mm.export_merge(plan, {cid: mm.CHOICE_B}, t / "out_fail")
            self.assertIn("悬空显式图标引用", str(ctx.exception))

            # Retry with A -> succeeds!
            res = mm.export_merge(plan, {cid: mm.CHOICE_A}, t / "out_ok")
            self.assertEqual(res["written_count"], 1)

            # Same-batch new row referencing newly added explicit icon -> abandoned via BASE blocks, A succeeds
            s_van_bf = gb.read_bin(VAN_GD / "Skill.bin")
            s_a_bf = copy.deepcopy(s_van_bf)
            stbl = s_a_bf.table("スキル")
            new_row = copy.deepcopy(stbl.rows[0])
            new_row.key = "SID_Phase3F_NewRef"
            new_row.values["表示アイコン"] = "IconSkill_Phase3F_NewTex"
            stbl.rows.append(new_row)
            _write_bytes(t / "nb_a", "GameData/Skill.bin", gb.write_bin(s_a_bf))
            _write_bytes(t / "nb_a", mmi.ICON_SKILL_ARC_REL, _rebuild_arc_bytes(sk_arc, [*sk_arc.bntx.textures, _clone_tex(donor, "IconSkill_Phase3F_NewTex")]))
            _write_bytes(t / "nb_b", mmi.ICON_SKILL_ARC_REL, _rebuild_arc_bytes(sk_arc, [*sk_arc.bntx.textures, _clone_tex(frozen["IconSkill_SID_ぶち抜き"], "IconSkill_Phase3F_NewTex")]))
            plan_nb = mm.analyze_merge(van, t / "nb_a", t / "nb_b")
            cid_new = mmi.make_icon_conflict_id(mmi.ICON_SKILL_ARC_REL, mmi.TARGET_BNTX_ENTRY, "IconSkill_Phase3F_NewTex")
            with self.assertRaises(mm.MergeValidationError):
                mm.export_merge(plan_nb, {cid_new: mm.CHOICE_BASE}, t / "out_nb_fail")
            res_nb = mm.export_merge(plan_nb, {cid_new: mm.CHOICE_A}, t / "out_nb_ok")
            self.assertGreaterEqual(res_nb["written_count"], 2)

            # Corrupt companion BIN blocks immediately at analysis & export
            van_bad = _make_mini_vanilla(t / "bad_van", include_bins=True)
            _write_bytes(van_bad, "GameData/Skill.bin", b"CORRUPT_BIN")
            plan_cb = mm.analyze_merge(van_bad, t / "a", t / "b")
            self.assertGreater(plan_cb.blocker_count, 0)
            with self.assertRaises(mm.MergeBlockedError) as ctx_cb:
                mm.export_merge(plan_cb, {cid: mm.CHOICE_A}, t / "out_cb")
            self.assertIn("无法解析原版依赖表", str(ctx_cb.exception))

    def test_plan_save_reload_partial_change_swap_v1_compat_and_job_layers(self) -> None:
        pfx = "IconSkill_SID_"
        van_raw = VAN_SKILL_ARC.read_bytes()
        van_arc, a_bytes, b_bytes, frozen = _build_main_example_variants(van_raw)
        order = list(van_arc.bntx.texture_order)
        cid = mmi.make_icon_conflict_id(mmi.ICON_SKILL_ARC_REL, mmi.TARGET_BNTX_ENTRY, pfx + "気分屋")

        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            van = _make_mini_vanilla(t, include_bins=False)
            mod_a = t / "mod_a"
            mod_b = t / "mod_b"
            _write_bytes(mod_a, mmi.ICON_SKILL_ARC_REL, a_bytes)
            _write_bytes(mod_b, mmi.ICON_SKILL_ARC_REL, b_bytes)

            plan1 = mm.analyze_merge(van, mod_a, mod_b)
            plan_path = t / "plans" / "icon_p3f.json"
            mmp.save_merge_plan_file(plan1, {cid: mm.CHOICE_B}, plan_path)

            # Ensure no raw resource payload inside saved JSON
            plan_text = plan_path.read_text(encoding="utf-8")
            self.assertLess(len(plan_text), 50_000)
            self.assertNotIn("BNTX", plan_text)
            self.assertNotIn("SARC", plan_text)

            # Exact reload restores B
            loaded = mmp.load_merge_plan_file(plan_path)
            rep_same = mmp.match_merge_plan(loaded, plan1)
            self.assertEqual(rep_same.restored_choices.get(cid), mm.CHOICE_B)

            # Swapped A/B auto-inverts B -> A
            plan_sw = mm.analyze_merge(van, mod_b, mod_a)
            rep_sw = mmp.match_merge_plan(loaded, plan_sw)
            self.assertEqual(rep_sw.applied_direction, mmp.DIRECTION_SWAPPED)
            self.assertEqual(rep_sw.restored_choices.get(cid), mm.CHOICE_A)

            # Round 2a: Change ONLY A's 気分屋 source -> must leave blank (changed)
            a_chg = _rebuild_arc_bytes(
                van_arc,
                [
                    _clone_tex(frozen[pfx + "ぶち抜き"], n) if n == pfx + "すり抜け"
                    else (_clone_tex(frozen[pfx + "すり抜け"], n) if n == pfx + "気分屋" else frozen[n])
                    for n in order
                ] + [_clone_tex(frozen[pfx + "なんかいい感じ＋"], pfx + "Phase3F_A")],
            )
            _write_bytes(t / "mod_a2", mmi.ICON_SKILL_ARC_REL, a_chg)
            plan2 = mm.analyze_merge(van, t / "mod_a2", mod_b)
            rep2 = mmp.match_merge_plan(loaded, plan2, direction=mmp.DIRECTION_DIRECT)
            self.assertNotIn(cid, rep2.restored_choices)
            self.assertEqual(rep2.changed_count, 1)
            self.assertEqual(rep2.get_entry(cid).historical_choice, mm.CHOICE_B)

            # Round 2b: Change ONLY another independent texture in A -> original conflict still restores B
            a_other = _rebuild_arc_bytes(
                van_arc,
                [
                    _clone_tex(frozen[pfx + "ぶち抜き＋"], n) if n == pfx + "すり抜け"
                    else (_clone_tex(frozen[pfx + "はやぶさ"], n) if n == pfx + "気分屋" else frozen[n])
                    for n in order
                ] + [_clone_tex(frozen[pfx + "なんかいい感じ＋"], pfx + "Phase3F_A")],
            )
            _write_bytes(t / "mod_a3", mmi.ICON_SKILL_ARC_REL, a_other)
            plan3 = mm.analyze_merge(van, t / "mod_a3", mod_b)
            rep3 = mmp.match_merge_plan(loaded, plan3, direction=mmp.DIRECTION_DIRECT)
            self.assertEqual(rep3.restored_choices.get(cid), mm.CHOICE_B)

            # Job dual-layer independent invalidation: change only _Clr -> base still recovers
            jb_arc = mmi.parse_icon_arc_strict(VAN_JOB_ARC.read_bytes(), rel_path=mmi.ICON_JOB_ARC_REL, side_label="vj")
            jf = {x.name: x for x in jb_arc.bntx.textures}
            jo = list(jb_arc.bntx.texture_order)
            bn, cn = "JID_アトラスベア", "JID_アトラスベア_Clr"
            db1 = next(x for x in jb_arc.bntx.textures if not mmi.is_job_clr_texture_name(x.name) and x.name != bn)
            db2 = next(x for x in jb_arc.bntx.textures if not mmi.is_job_clr_texture_name(x.name) and x.name not in (bn, db1.name))
            dc1 = next(x for x in jb_arc.bntx.textures if mmi.is_job_clr_texture_name(x.name) and x.name != cn)
            dc2 = next(x for x in jb_arc.bntx.textures if mmi.is_job_clr_texture_name(x.name) and x.name not in (cn, dc1.name))
            dc3 = next(x for x in jb_arc.bntx.textures if mmi.is_job_clr_texture_name(x.name) and x.name not in (cn, dc1.name, dc2.name))

            ja1 = _rebuild_arc_bytes(jb_arc, [_clone_tex(db1, bn) if n == bn else (_clone_tex(dc1, cn) if n == cn else jf[n]) for n in jo])
            jb1 = _rebuild_arc_bytes(jb_arc, [_clone_tex(db2, bn) if n == bn else (_clone_tex(dc2, cn) if n == cn else jf[n]) for n in jo])
            ja2 = _rebuild_arc_bytes(jb_arc, [_clone_tex(db1, bn) if n == bn else (_clone_tex(dc3, cn) if n == cn else jf[n]) for n in jo])
            _write_bytes(t / "ja1", mmi.ICON_JOB_ARC_REL, ja1)
            _write_bytes(t / "jb1", mmi.ICON_JOB_ARC_REL, jb1)
            _write_bytes(t / "ja2", mmi.ICON_JOB_ARC_REL, ja2)
            jplan1 = mm.analyze_merge(van, t / "ja1", t / "jb1")
            cid_jb = mmi.make_icon_conflict_id(mmi.ICON_JOB_ARC_REL, mmi.TARGET_BNTX_ENTRY, bn)
            cid_jc = mmi.make_icon_conflict_id(mmi.ICON_JOB_ARC_REL, mmi.TARGET_BNTX_ENTRY, cn)
            jplan_p = t / "plans" / "job_layers.json"
            mmp.save_merge_plan_file(jplan1, {cid_jb: mm.CHOICE_A, cid_jc: mm.CHOICE_B}, jplan_p)
            jplan2 = mm.analyze_merge(van, t / "ja2", t / "jb1")
            jrep = mmp.match_merge_plan(mmp.load_merge_plan_file(jplan_p), jplan2, direction=mmp.DIRECTION_DIRECT)
            self.assertEqual(jrep.restored_choices.get(cid_jb), mm.CHOICE_A)
            self.assertNotIn(cid_jc, jrep.restored_choices)

            # v1 plan compatibility (JSON without icon_baselines key loads cleanly)
            v1_obj = json.loads(plan_text)
            v1_obj["sources"]["vanilla"].pop("icon_baselines", None)
            v1_obj["conflicts"] = []
            v1_obj["summary"] = {"conflict_count": 0, "chosen_count": 0}
            v1_loaded = mmp.parse_merge_plan_bytes(json.dumps(v1_obj).encode("utf-8"))
            self.assertEqual(v1_loaded.schema_version, 1)
            self.assertEqual(v1_loaded.vanilla.icon_baselines, ())

            # Mismatched kind vs conflict_id marker rejected
            bad_obj = json.loads(plan_text)
            bad_obj["conflicts"][0]["kind"] = "face"
            with self.assertRaises(mmp.MergePlanFormatError):
                mmp.parse_merge_plan_bytes(json.dumps(bad_obj).encode("utf-8"))

    def test_baseline_drift_overlap_cancel_and_readback_faults(self) -> None:
        van_raw = VAN_SKILL_ARC.read_bytes()
        van_arc, a_bytes, b_bytes, frozen = _build_main_example_variants(van_raw)
        cid = mmi.make_icon_conflict_id(mmi.ICON_SKILL_ARC_REL, mmi.TARGET_BNTX_ENTRY, "IconSkill_SID_気分屋")

        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            van_empty = t / "van_empty"
            _write_bytes(van_empty, "GameData/_dummy.bin", b"DUMMY")
            ext = t / "ext_romfs"
            _write_bytes(ext, mmi.ICON_SKILL_ARC_REL, van_raw)
            _write_bytes(t / "a", mmi.ICON_SKILL_ARC_REL, a_bytes)
            _write_bytes(t / "b", mmi.ICON_SKILL_ARC_REL, b_bytes)

            plan = mm.analyze_merge(van_empty, t / "a", t / "b", romfs_root=ext)
            self.assertEqual(plan.icon_baseline_records[mmi.ICON_SKILL_ARC_REL].tier, "romfs")

            # Overlap with resolved icon baseline dir rejected
            with self.assertRaises(mm.MergePathError):
                mm.validate_merge_export_target(plan, ext / "Layout" / "Textures")

            # Symlinked icon archive rejected as baseline error
            sym_ext = t / "sym_ext"
            sym_target = t / "sym_target.arc.zst"
            sym_target.write_bytes(van_raw)
            (sym_ext / "Layout" / "Textures").mkdir(parents=True)
            sym_path = sym_ext / mmi.ICON_SKILL_ARC_REL
            try:
                sym_path.symlink_to(sym_target)
                sym_plan = mm.analyze_merge(van_empty, t / "a", t / "b", romfs_root=sym_ext)
                self.assertEqual(sym_plan.blocker_count, 1)
                self.assertIn("符号链接", sym_plan.blockers[0].reason)
            except OSError:
                pass

            # Same-priority ambiguity (both ext/Layout/Textures and ext/romfs/Layout/Textures) rejected
            amb_ext = t / "amb_ext"
            _write_bytes(amb_ext, mmi.ICON_SKILL_ARC_REL, van_raw)
            _write_bytes(amb_ext / "romfs", mmi.ICON_SKILL_ARC_REL, _rebuild_arc_bytes(van_arc, list(van_arc.bntx.textures), zstd_level=1))
            amb_plan = mm.analyze_merge(van_empty, t / "a", t / "b", romfs_root=amb_ext)
            self.assertEqual(amb_plan.blocker_count, 1)
            self.assertIn("歧义", amb_plan.blockers[0].reason)

            # Cancel token aborts cleanly with zero delivery
            ev = threading.Event()
            ev.set()
            with self.assertRaises(mm.MergeCancelledError):
                mm.export_merge(plan, {cid: mm.CHOICE_B}, t / "out_cancel", cancel_event=ev)
            self.assertFalse((t / "out_cancel").exists())

            # External RomFS changed -> drift error
            ext_copy = _rebuild_arc_bytes(van_arc, list(van_arc.bntx.textures), zstd_level=1)
            _write_bytes(ext, mmi.ICON_SKILL_ARC_REL, ext_copy)
            with self.assertRaises(mm.MergeStaleInputError):
                mm.export_merge(plan, {cid: mm.CHOICE_B}, t / "out_stale")

            # Restore and test readback fault injection
            _write_bytes(ext, mmi.ICON_SKILL_ARC_REL, van_raw)
            build_res = mmi.build_merged_icon_arc(mmi.ICON_SKILL_ARC_REL, van_raw, a_bytes, b_bytes, {cid: mm.CHOICE_B})
            staged_p = t / "staged.arc.zst"
            assert build_res.zst_bytes is not None
            staged_p.write_bytes(build_res.zst_bytes)
            mmi.verify_icon_arc_readback(mmi.ICON_SKILL_ARC_REL, staged_p, build_res, van_path=ext / mmi.ICON_SKILL_ARC_REL)

            # Tamper omitted path
            omit_res = dataclasses.replace(build_res, omitted=True, zst_bytes=None)
            with self.assertRaises(mmi.IconReadbackError):
                mmi.verify_icon_arc_readback(mmi.ICON_SKILL_ARC_REL, staged_p, omit_res, van_path=ext / mmi.ICON_SKILL_ARC_REL)

            # Tamper texture attribute
            parsed_ok = mmi.parse_icon_arc_strict(build_res.zst_bytes, rel_path=mmi.ICON_SKILL_ARC_REL, side_label="ok")
            t_list = list(parsed_ok.bntx.textures)
            t_list[0] = _patch_brti_u32(t_list[0], 0x58, 0x05020304, field_name="comp_sel")
            staged_p.write_bytes(_rebuild_arc_bytes(parsed_ok, t_list))
            with self.assertRaises(mmi.IconReadbackError):
                mmi.verify_icon_arc_readback(mmi.ICON_SKILL_ARC_REL, staged_p, build_res)

            # Tamper extra SARC member
            staged_p.write_bytes(_rebuild_arc_bytes(parsed_ok, list(parsed_ok.bntx.textures), other_entries={"evil.bin": b"123"}))
            with self.assertRaises(mmi.IconReadbackError):
                mmi.verify_icon_arc_readback(mmi.ICON_SKILL_ARC_REL, staged_p, build_res)


@unittest.skipUnless(HAS_REAL_ICONS and HAS_REAL_BINS, "Local real fixtures required for Tk smoke test")
class TestIconMergeGroup5TkSmoke(unittest.TestCase):
    """GOAL Section 5 Group 5: Real Tk GUI smoke test across mixed categories & performance check."""

    def test_tk_gui_mixed_smoke_and_perf(self) -> None:
        import tkinter as tk
        import mod_merge_ui as mmui

        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk display unavailable: {exc}")
        root.withdraw()

        try:
            with tempfile.TemporaryDirectory() as td:
                t = Path(td)
                van = _make_mini_vanilla(t, include_bins=True)
                if VAN_FACE_ARC.is_file():
                    _write_bytes(van, "Layout/Textures/Face.arc.zst", VAN_FACE_ARC.read_bytes())

                # Build Skill icon main example + Job split mix + Face + Item.bin edit
                van_sk_raw = VAN_SKILL_ARC.read_bytes()
                _sk_arc, sk_a, sk_b, _sk_f = _build_main_example_variants(van_sk_raw)
                jb_arc = mmi.parse_icon_arc_strict(VAN_JOB_ARC.read_bytes(), rel_path=mmi.ICON_JOB_ARC_REL, side_label="vj")
                jf = {x.name: x for x in jb_arc.bntx.textures}
                jo = list(jb_arc.bntx.texture_order)
                db = next(x for x in jb_arc.bntx.textures if not mmi.is_job_clr_texture_name(x.name) and x.name != "JID_アトラスベア")
                dc = next(x for x in jb_arc.bntx.textures if mmi.is_job_clr_texture_name(x.name) and x.name != "JID_アトラスベア_Clr")
                _write_bytes(t / "a", mmi.ICON_SKILL_ARC_REL, sk_a)
                _write_bytes(t / "b", mmi.ICON_SKILL_ARC_REL, sk_b)
                _write_bytes(t / "a", mmi.ICON_JOB_ARC_REL, _rebuild_arc_bytes(jb_arc, [_clone_tex(db, "JID_アトラスベア") if n == "JID_アトラスベア" else jf[n] for n in jo]))
                _write_bytes(t / "b", mmi.ICON_JOB_ARC_REL, _rebuild_arc_bytes(jb_arc, [_clone_tex(dc, "JID_アトラスベア_Clr") if n == "JID_アトラスベア_Clr" else jf[n] for n in jo]))

                it_van = gb.read_bin(VAN_GD / "Item.bin")
                it_a = copy.deepcopy(it_van)
                it_a.table("アイテム").rows[0].values["威力"] = int(it_a.table("アイテム").rows[0].values["威力"]) + 1
                _write_bytes(t / "a", "GameData/Item.bin", gb.write_bin(it_a))

                t0 = time.perf_counter()
                plan = mm.analyze_merge(van, t / "a", t / "b")
                analyze_ms = (time.perf_counter() - t0) * 1000.0
                print(f"\n[perf] mixed analyze_merge: {analyze_ms:.1f} ms")

                import mod_ui_theme as mut
                frame = mmui.ModMergeFrame(
                    root,
                    mut.THEMES["light"],
                    lambda _msg: None,
                    vanilla_dir=van,
                    get_unsaved_parts=lambda: ["Role"],
                )
                frame.pack(fill="both", expand=True)
                frame.set_vanilla_dir(van)
                frame.set_mod_a(t / "a")
                frame.set_mod_b(t / "b")
                frame._plan = plan
                frame._choices = {}
                frame._refresh_summary_and_views()
                root.update_idletasks()

                # Keyword search by shared SID
                frame._keyword_var.set("SID_気分屋＋")
                frame._refresh_item_tree()
                cid_k = mmi.make_icon_conflict_id(mmi.ICON_SKILL_ARC_REL, mmi.TARGET_BNTX_ENTRY, "IconSkill_SID_気分屋")
                self.assertIn(cid_k, frame._item_by_iid)

                # Hide conflicts via non-matching keyword -> export button still disabled!
                frame._keyword_var.set("___NO_MATCH___")
                frame._refresh_item_tree()
                self.assertEqual(str(frame._export_btn.cget("state")), "disabled")

                # Reset filter, select conflict, apply B, undo, reapply B
                frame._keyword_var.set("")
                frame._only_conflicts_var.set(True)
                frame._refresh_item_tree()
                frame.item_tree.selection_set([cid_k])
                frame._on_item_select()
                t1 = time.perf_counter()
                deadline = t1 + 5.0
                while frame.is_face_preview_loading() and time.perf_counter() < deadline:
                    root.update()
                    time.sleep(0.02)
                preview_ms = (time.perf_counter() - t1) * 1000.0
                print(f"[perf] icon 3-way preview decode: {preview_ms:.1f} ms")

                if HAS_DECODE:
                    zoom_win = frame.open_face_zoom_dialog(None)
                    self.assertIsNotNone(zoom_win)
                    if zoom_win is not None:
                        zoom_win.destroy()

                # Missing decode deps fallback still shows summary & enables selection
                with mock.patch("mod_merge_face.missing_face_decode_deps", return_value=["texture2ddecoder"]):
                    frame._face_preview_cache.clear()
                    frame._update_face_preview_for_item(cid_k, frame._item_by_iid[cid_k])
                    deadline2 = time.perf_counter() + 5.0
                    while frame.is_face_preview_loading() and time.perf_counter() < deadline2:
                        root.update()
                        time.sleep(0.02)
                    self.assertIn("IconSkill_SID_気分屋", frame.detail_text.get("1.0", "end"))

                frame.apply_choice_to_selection(mm.CHOICE_B)
                self.assertEqual(frame._choices.get(cid_k), mm.CHOICE_B)
                frame.undo_last_choice()
                self.assertNotIn(cid_k, frame._choices)
                frame.apply_choice_to_selection(mm.CHOICE_B)
                self.assertEqual(str(frame._export_btn.cget("state")), "normal")

                # Rapid switch to Job item -> composite strip shown
                frame._only_conflicts_var.set(False)
                frame._refresh_item_tree()
                job_iid = next(
                    iid for iid, it in frame._item_by_iid.items()
                    if it.rel_path == mmi.ICON_JOB_ARC_REL and it.row_key == "JID_アトラスベア"
                )
                frame.item_tree.selection_set([job_iid])
                frame._on_item_select()
                deadline3 = time.perf_counter() + 5.0
                while frame.is_face_preview_loading() and time.perf_counter() < deadline3:
                    root.update()
                    time.sleep(0.02)
                self.assertTrue(frame._job_comp_frame.winfo_manager())

                # R1 P2-02 real Tk full-value dialog check: IconItem_特殊 shared by 144 unique items (no truncation)
                it_arc = mmi.parse_icon_arc_strict(VAN_ITEM_ARC.read_bytes(), rel_path=mmi.ICON_ITEM_ARC_REL, side_label="vi")
                it_f = {x.name: x for x in it_arc.bntx.textures}
                it_o = list(it_arc.bntx.texture_order)
                it_tgt = "IconItem_特殊"
                it_da = next(x for x in it_arc.bntx.textures if x.name != it_tgt and x.data_sha256 != it_f[it_tgt].data_sha256)
                it_db = next(x for x in it_arc.bntx.textures if x.name not in (it_tgt, it_da.name) and x.data_sha256 != it_f[it_tgt].data_sha256)
                it_bin_bytes = (VAN_GD / "Item.bin").read_bytes()
                _write_bytes(t / "fv_a", "GameData/Item.bin", it_bin_bytes)
                _write_bytes(t / "fv_b", "GameData/Item.bin", it_bin_bytes)
                _write_bytes(t / "fv_a", mmi.ICON_ITEM_ARC_REL, _rebuild_arc_bytes(it_arc, [_clone_tex(it_da, it_tgt) if n == it_tgt else it_f[n] for n in it_o]))
                _write_bytes(t / "fv_b", mmi.ICON_ITEM_ARC_REL, _rebuild_arc_bytes(it_arc, [_clone_tex(it_db, it_tgt) if n == it_tgt else it_f[n] for n in it_o]))
                fv_plan = mm.analyze_merge(van, t / "fv_a", t / "fv_b")
                fv_cid = mmi.make_icon_conflict_id(mmi.ICON_ITEM_ARC_REL, mmi.TARGET_BNTX_ENTRY, it_tgt)
                fv_refs = list(fv_plan.conflicts[fv_cid].icon_meta["refs"])
                self.assertEqual(len(fv_refs), 144)
                frame._plan = fv_plan
                frame._choices = {}
                frame._refresh_summary_and_views()
                frame.item_tree.selection_set([fv_cid])
                frame._on_item_select()
                fv_win = frame._open_full_value_dialog()
                self.assertIsNotNone(fv_win)
                assert fv_win is not None
                fv_txt = fv_win._detail_text.get("1.0", "end")  # type: ignore[attr-defined]
                self.assertNotIn("…其余", fv_txt)
                self.assertIn("共 144 项", fv_txt)
                for rf in fv_refs:
                    self.assertIn(rf.row_id, fv_txt)
                fv_win.destroy()
                deadline4 = time.perf_counter() + 5.0
                while frame.is_face_preview_loading() and time.perf_counter() < deadline4:
                    root.update()
                    time.sleep(0.02)

                # Cleanup
                frame.destroy()
                root.update_idletasks()
        finally:
            try:
                root.destroy()
            except tk.TclError:
                pass


@unittest.skipUnless(HAS_REAL_ICONS and HAS_REAL_BINS, "Local real fixtures required for Codex Review R1 regressions")
class TestIconMergeCodexReviewR1(unittest.TestCase):
    """Regression tests for all 6 Phase 3F Codex Review Round 1 findings (P1-01..04, P2-01..02)."""

    def test_r1_p1_01_auto_row_add_checks_explicit_refs_without_icon_pack_change(self) -> None:
        cases = [
            ("GameData/Item.bin", "アイテム", "IID_R1_BadItem", "アイコン名", "IconItem_NonExistent_R1"),
            ("GameData/Skill.bin", "スキル", "SID_R1_BadSkill", "表示アイコン", "IconSkill_NonExistent_R1"),
            ("GameData/Job.bin", "兵種", "JID_R1_BadJob", "アイコン名", "NonExistentJob_R1"),
        ]
        for dlc_rel, tbl, new_k, fld, bad_tok in (
            ("GameData/Item_P0.bin", "アイテム", "IID_R1_BadItemDLC", "アイコン名", "IconItem_NonExistent_DLC"),
            ("GameData/Skill_P0.bin", "スキル", "SID_R1_BadSkillDLC", "表示アイコン", "IconSkill_NonExistent_DLC"),
        ):
            if (VAN_GD / Path(dlc_rel).name).is_file():
                cases.append((dlc_rel, tbl, new_k, fld, bad_tok))

        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            van = _make_mini_vanilla(t, include_bins=True, include_skill_dlc=True)
            for idx, (bin_rel, tbl_name, new_key, field_name, bad_token) in enumerate(cases):
                with self.subTest(bin_rel=bin_rel):
                    bf_van = gb.read_bin(van / bin_rel)
                    bf_a = copy.deepcopy(bf_van)
                    tbl = bf_a.table(tbl_name)
                    assert tbl is not None
                    row_new = copy.deepcopy(tbl.rows[0])
                    row_new.key = new_key
                    row_new.values[field_name] = bad_token
                    tbl.rows.append(row_new)
                    mod_a = t / f"mod_a_{idx}"
                    mod_b = t / f"mod_b_{idx}"
                    mod_b.mkdir(parents=True, exist_ok=True)
                    _write_bytes(mod_a, bin_rel, gb.write_bin(bf_a))

                    plan = mm.analyze_merge(van, mod_a, mod_b)
                    # Confirm this is a single-side auto row_add_a without struct_meta
                    fp = plan.files[bin_rel]
                    self.assertTrue(
                        any(it.status == "row_add_a" and it.struct_meta is None for it in fp.items),
                        f"Expected row_add_a without struct_meta in {bin_rel}",
                    )
                    with self.assertRaises(mm.MergeValidationError) as ctx:
                        mm.export_merge(plan, {}, t / f"out_{idx}")
                    self.assertIn("悬空显式图标引用", str(ctx.exception))
                    self.assertIn(bad_token, str(ctx.exception))

    def test_r1_p1_02_missing_icon_pack_baseline_tracked_as_none_triggers_drift(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            van = t / "van_no_icon"
            _write_bytes(van, "GameData/Item.bin", (VAN_GD / "Item.bin").read_bytes())
            bf_a = gb.read_bin(van / "GameData/Item.bin")
            tbl = bf_a.table("アイテム")
            assert tbl is not None
            rnew = copy.deepcopy(tbl.rows[0])
            rnew.key = "IID_R1_TrackNone"
            rnew.values["アイコン名"] = "IconItem_FutureAppearance"
            tbl.rows.append(rnew)
            mod_a = t / "mod_a"
            mod_b = t / "mod_b"
            mod_b.mkdir(parents=True, exist_ok=True)
            _write_bytes(mod_a, "GameData/Item.bin", gb.write_bin(bf_a))

            plan = mm.analyze_merge(van, mod_a, mod_b)
            self.assertIn(mmi.ICON_ITEM_ARC_REL, plan.icon_baseline_records)
            rec = plan.icon_baseline_records[mmi.ICON_ITEM_ARC_REL]
            self.assertEqual(rec.tier, "none")
            self.assertFalse(rec.exists)

            # Before drift: saving plan succeeds and records tier="none"
            plan_p = t / "plans" / "p1_02.json"
            mmp.save_merge_plan_file(plan, {}, plan_p)
            loaded = mmp.load_merge_plan_file(plan_p)
            self.assertEqual(loaded.vanilla.icon_baseline_map()[mmi.ICON_ITEM_ARC_REL].tier, "none")

            # Now a high-priority Icon_Item.arc.zst appears in vanilla -> BOTH save & export must reject!
            _write_bytes(van, mmi.ICON_ITEM_ARC_REL, VAN_ITEM_ARC.read_bytes())
            with self.assertRaises(mmp.MergePlanStaleError):
                mmp.save_merge_plan_file(plan, {}, t / "plans" / "p1_02_after.json")
            with self.assertRaises(mm.MergeStaleInputError):
                mm.export_merge(plan, {}, t / "out_stale")

    def test_r1_p1_03_no_vanilla_job_pack_validates_orphan_clr_and_dim_mismatch(self) -> None:
        jb_arc = mmi.parse_icon_arc_strict(VAN_JOB_ARC.read_bytes(), rel_path=mmi.ICON_JOB_ARC_REL, side_label="vj")
        donor_base = next(t for t in jb_arc.bntx.textures if not mmi.is_job_clr_texture_name(t.name))
        donor_clr = next(t for t in jb_arc.bntx.textures if mmi.is_job_clr_texture_name(t.name))

        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            van = t / "van_no_job_arc"
            _write_bytes(van, "GameData/_dummy.bin", b"DUMMY")

            # 1. Single-side new pack with orphan _Clr -> MUST block
            orphan_raw = _rebuild_arc_bytes(jb_arc, [donor_base, _clone_tex(donor_clr, "JID_NewOrphan_Clr")])
            _write_bytes(t / "or_a", mmi.ICON_JOB_ARC_REL, orphan_raw)
            (t / "or_b").mkdir()
            plan_or = mm.analyze_merge(van, t / "or_a", t / "or_b")
            self.assertGreater(plan_or.blocker_count, 0)
            self.assertTrue(any("孤立着色层" in b.reason for b in plan_or.blockers))

            # 2. Both-side identical new pack with orphan _Clr -> MUST block
            _write_bytes(t / "or_b", mmi.ICON_JOB_ARC_REL, orphan_raw)
            plan_or_same = mm.analyze_merge(van, t / "or_a", t / "or_b")
            self.assertGreater(plan_or_same.blocker_count, 0)
            self.assertTrue(any("孤立着色层" in b.reason for b in plan_or_same.blockers))

            # 3. Single-side new pack with paired dimension mismatch -> MUST block
            bad_clr = _patch_brti_u32(
                _patch_brti_u32(_clone_tex(donor_clr, "JID_BadPair_Clr"), 0x24, 16, field_name="width"),
                0x28,
                16,
                field_name="height",
            )
            dim_raw = _rebuild_arc_bytes(jb_arc, [_clone_tex(donor_base, "JID_BadPair"), bad_clr])
            _write_bytes(t / "dm_a", mmi.ICON_JOB_ARC_REL, dim_raw)
            (t / "dm_b").mkdir()
            plan_dm = mm.analyze_merge(van, t / "dm_a", t / "dm_b")
            self.assertGreater(plan_dm.blocker_count, 0)
            self.assertTrue(any("尺寸不兼容" in b.reason for b in plan_dm.blockers))

            # 4. Single-side new pack with valid standalone base + valid matching pair -> PASSES
            good_raw = _rebuild_arc_bytes(
                jb_arc,
                [
                    _clone_tex(donor_base, "JID_ValidStandalone"),
                    _clone_tex(donor_base, "JID_ValidPair"),
                    _clone_tex(donor_clr, "JID_ValidPair_Clr"),
                ],
            )
            _write_bytes(t / "ok_a", mmi.ICON_JOB_ARC_REL, good_raw)
            (t / "ok_b").mkdir()
            plan_ok = mm.analyze_merge(van, t / "ok_a", t / "ok_b")
            self.assertEqual(plan_ok.blocker_count, 0)
            res = mm.export_merge(plan_ok, {}, t / "out_ok")
            self.assertEqual(res["written_count"], 1)

    def test_r1_p1_04_companion_bin_missing_target_table_blocks(self) -> None:
        sk_arc = mmi.parse_icon_arc_strict(VAN_SKILL_ARC.read_bytes(), rel_path=mmi.ICON_SKILL_ARC_REL, side_label="vs")
        sk_texs = list(sk_arc.bntx.textures)
        sk_a_raw = _rebuild_arc_bytes(sk_arc, [*sk_texs, _clone_tex(sk_texs[0], "IconSkill_R1_Extra")])

        # Build a valid BinFile that does NOT contain the target table (use Job.bin bytes as Skill.bin / Item.bin!)
        wrong_tbl_bin_bytes = (VAN_GD / "Job.bin").read_bytes()

        with tempfile.TemporaryDirectory() as td:
            t = Path(td)

            # 1. Vanilla Skill.bin exists and parses cleanly, but lacks 「スキル」 table -> BLOCK
            van1 = _make_mini_vanilla(t / "v1", include_bins=False)
            _write_bytes(van1, "GameData/Skill.bin", wrong_tbl_bin_bytes)
            _write_bytes(t / "m1a", mmi.ICON_SKILL_ARC_REL, sk_a_raw)
            (t / "m1b").mkdir()
            plan1 = mm.analyze_merge(van1, t / "m1a", t / "m1b")
            with self.assertRaises(mm.MergeValidationError) as ctx1:
                mm.export_merge(plan1, {}, t / "out1")
            self.assertIn("缺少目标表", str(ctx1.exception))
            self.assertIn("スキル", str(ctx1.exception))

            # 2. Final merged DLC Skill_P0.bin exists in Mod A and lacks 「スキル」 table -> BLOCK
            van2 = _make_mini_vanilla(t / "v2", include_bins=True, include_skill_dlc=False)
            _write_bytes(t / "m2a", mmi.ICON_SKILL_ARC_REL, sk_a_raw)
            _write_bytes(t / "m2a", "GameData/Skill_P0.bin", wrong_tbl_bin_bytes)
            (t / "m2b").mkdir()
            plan2 = mm.analyze_merge(van2, t / "m2a", t / "m2b")
            with self.assertRaises(mm.MergeValidationError) as ctx2:
                mm.export_merge(plan2, {}, t / "out2")
            self.assertIn("缺少目标表", str(ctx2.exception))
            self.assertIn("Skill_P0.bin", str(ctx2.exception))

            # 3. Direct validate_icon_bin_references catches missing table on final_bf even when van_bf is valid
            it_bf = gb.read_bin(VAN_GD / "Item.bin")
            job_bf = gb.read_bin(VAN_GD / "Job.bin")
            errs, _w, _wd = mmi.validate_icon_bin_references(
                "item",
                mmi.ICON_ITEM_ARC_REL,
                frozenset(),
                frozenset(),
                [("GameData/Item.bin", "アイテム", False, it_bf, job_bf)],
            )
            self.assertTrue(any("缺少目标表" in e and "アイテム" in e for e in errs))

    def test_r1_p2_01_real_icon_job_single_side_new_pack_with_unmodified_real_job_bin(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            van = t / "van_job_bin_only"
            _write_bytes(van, "GameData/Job.bin", (VAN_GD / "Job.bin").read_bytes())
            # Mod A adds full real Icon_Job.arc.zst (333 textures); Job.bin is unmodified (has 16 historical missing explicit rows)
            _write_bytes(t / "a", mmi.ICON_JOB_ARC_REL, VAN_JOB_ARC.read_bytes())
            (t / "b").mkdir()

            plan = mm.analyze_merge(van, t / "a", t / "b")
            self.assertEqual(plan.blocker_count, 0)
            res = mm.export_merge(plan, {}, t / "out_ok")
            self.assertEqual(res["written_count"], 1)

            # Negative guard: modifying an explicit field to a nonexistent token MUST still block!
            jb_bf = gb.read_bin(van / "GameData/Job.bin")
            jb_tbl = jb_bf.table("兵種")
            assert jb_tbl is not None
            for r in jb_tbl.rows:
                if str(r.values.get("アイコン名") or "").strip():
                    r.values["アイコン名"] = "NoSuchJobIcon_R1"
                    break
            _write_bytes(t / "a_bad", mmi.ICON_JOB_ARC_REL, VAN_JOB_ARC.read_bytes())
            _write_bytes(t / "a_bad", "GameData/Job.bin", gb.write_bin(jb_bf))
            plan_bad = mm.analyze_merge(van, t / "a_bad", t / "b")
            with self.assertRaises(mm.MergeValidationError) as ctx:
                mm.export_merge(plan_bad, {}, t / "out_bad")
            self.assertIn("NoSuchJobIcon_R1", str(ctx.exception))

    def test_r1_p2_02_shared_refs_dedup_144_per_side_and_full_value_dialog(self) -> None:
        it_arc = mmi.parse_icon_arc_strict(VAN_ITEM_ARC.read_bytes(), rel_path=mmi.ICON_ITEM_ARC_REL, side_label="vi")
        frozen = {x.name: x for x in it_arc.bntx.textures}
        order = list(it_arc.bntx.texture_order)
        target_tex = "IconItem_特殊"
        donor_a = next(x for x in it_arc.bntx.textures if x.name != target_tex and x.data_sha256 != frozen[target_tex].data_sha256)
        donor_b = next(x for x in it_arc.bntx.textures if x.name not in (target_tex, donor_a.name) and x.data_sha256 != frozen[target_tex].data_sha256)

        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            van = _make_mini_vanilla(t, include_bins=True)
            item_bin_bytes = (VAN_GD / "Item.bin").read_bytes()
            # Put identical GameData/Item.bin in vanilla, Mod A, AND Mod B!
            _write_bytes(t / "a", "GameData/Item.bin", item_bin_bytes)
            _write_bytes(t / "b", "GameData/Item.bin", item_bin_bytes)
            _write_bytes(t / "a", mmi.ICON_ITEM_ARC_REL, _rebuild_arc_bytes(it_arc, [_clone_tex(donor_a, target_tex) if n == target_tex else frozen[n] for n in order]))
            _write_bytes(t / "b", mmi.ICON_ITEM_ARC_REL, _rebuild_arc_bytes(it_arc, [_clone_tex(donor_b, target_tex) if n == target_tex else frozen[n] for n in order]))

            plan = mm.analyze_merge(van, t / "a", t / "b")
            cid = mmi.make_icon_conflict_id(mmi.ICON_ITEM_ARC_REL, mmi.TARGET_BNTX_ENTRY, target_tex)
            item = plan.conflicts[cid]
            refs = list(item.icon_meta["refs"])
            self.assertEqual(len(refs), 144)
            self.assertIn("共 144 项", item.icon_meta["refs_summary"])
            self.assertIn("共享 144 项", item.row_display)
            self.assertTrue(all(len(rf.side_details) == 3 for rf in refs))

            # Full detail helper without truncation lists all 144 unique IDs (Tk dialog verified in Group5)
            full_lines = "\n".join(mmi.format_icon_refs_detail(refs, max_items=None))
            self.assertNotIn("…其余", full_lines)
            for rf in refs:
                self.assertIn(rf.row_id, full_lines)
            compact_lines = "\n".join(mmi.format_icon_refs_detail(refs, max_items=80))
            self.assertIn("…其余 64 项", compact_lines)

            # Verify per-side resolution: when Mod A deletes IconItem_特殊 while Mod B keeps it
            _write_bytes(t / "a_del", "GameData/Item.bin", item_bin_bytes)
            _write_bytes(t / "b_keep", "GameData/Item.bin", item_bin_bytes)
            _write_bytes(t / "a_del", mmi.ICON_ITEM_ARC_REL, _rebuild_arc_bytes(it_arc, [frozen[n] for n in order if n != target_tex]))
            _write_bytes(t / "b_keep", mmi.ICON_ITEM_ARC_REL, _rebuild_arc_bytes(it_arc, [_clone_tex(donor_b, target_tex) if n == target_tex else frozen[n] for n in order]))
            plan_del = mm.analyze_merge(van, t / "a_del", t / "b_keep")
            refs_del = list(plan_del.conflicts[cid].icon_meta["refs"])
            self.assertEqual(len(refs_del), 144)
            sides_seen = {s for rf in refs_del for s, _m, _e, _v in rf.side_details}
            self.assertEqual(sides_seen, {"原版", "Mod B"})


@unittest.skipUnless(HAS_REAL_ICONS and HAS_REAL_BINS, "Local real fixtures required for Codex Review R2 regressions")
class TestIconMergeCodexReviewR2(unittest.TestCase):
    """Regression tests for all 3 Phase 3F Codex Review Round 2 findings (P1-01, P1-02, P2-01)."""

    def test_r2_p1_01_missing_or_wrong_type_required_icon_field_blocks(self) -> None:
        sk_arc = mmi.parse_icon_arc_strict(VAN_SKILL_ARC.read_bytes(), rel_path=mmi.ICON_SKILL_ARC_REL, side_label="vs")
        frozen = {x.name: x for x in sk_arc.bntx.textures}
        order = list(sk_arc.bntx.texture_order)
        # Delete IconSkill_SID_気分屋
        del_k_raw = _rebuild_arc_bytes(sk_arc, [frozen[n] for n in order if n != "IconSkill_SID_気分屋"])

        # Reproduce exact Codex fixture: replace UTF-8 `表示アイコン` with equal-length `未知アイコン`
        orig_skill_bytes = (VAN_GD / "Skill.bin").read_bytes()
        old_tok = "表示アイコン".encode("utf-8")
        new_tok = "未知アイコン".encode("utf-8")
        self.assertEqual(len(old_tok), len(new_tok))
        self.assertIn(old_tok, orig_skill_bytes)
        renamed_skill_bytes = orig_skill_bytes.replace(old_tok, new_tok)
        # Confirm it still parses cleanly as a BinFile with a 「スキル」 table lacking 表示アイコン
        parsed_ren = gb.read_bin(renamed_skill_bytes)
        self.assertIsNotNone(parsed_ren.table("スキル"))
        self.assertNotIn("表示アイコン", [f.name for f in parsed_ren.table("スキル").fields])

        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            # 1. Renamed field in vanilla Skill.bin + delete IconSkill_SID_気分屋 -> BLOCK
            van = _make_mini_vanilla(t / "van", include_bins=False)
            _write_bytes(van, "GameData/Skill.bin", renamed_skill_bytes)
            _write_bytes(t / "a", mmi.ICON_SKILL_ARC_REL, del_k_raw)
            (t / "b").mkdir()
            plan = mm.analyze_merge(van, t / "a", t / "b")
            with self.assertRaises(mm.MergeValidationError) as ctx:
                mm.export_merge(plan, {}, t / "out1")
            self.assertIn("缺少必要图标字段", str(ctx.exception))
            self.assertIn("表示アイコン", str(ctx.exception))

            # 2. Renamed field in DLC Skill_P0.bin -> BLOCK
            if (VAN_GD / "Skill_P0.bin").is_file():
                dlc_bytes = (VAN_GD / "Skill_P0.bin").read_bytes()
                self.assertIn(old_tok, dlc_bytes)
                van_dlc = _make_mini_vanilla(t / "van_dlc", include_bins=True, include_skill_dlc=False)
                _write_bytes(van_dlc, "GameData/Skill_P0.bin", dlc_bytes.replace(old_tok, new_tok))
                plan_dlc = mm.analyze_merge(van_dlc, t / "a", t / "b")
                with self.assertRaises(mm.MergeValidationError) as ctx_dlc:
                    mm.export_merge(plan_dlc, {}, t / "out_dlc")
                self.assertIn("Skill_P0.bin", str(ctx_dlc.exception))
                self.assertIn("表示アイコン", str(ctx_dlc.exception))

            # 3. Direct schema validation for Item / Job missing field & wrong field/value type
            it_bf = gb.read_bin(VAN_GD / "Item.bin")
            it_tbl_bad = copy.deepcopy(it_bf.table("アイテム"))
            it_tbl_bad.fields = [f for f in it_tbl_bad.fields if f.name != "アイコン名"]
            self.assertTrue(
                any("アイコン名" in e for e in mmi.validate_icon_table_schema("item", it_tbl_bad, "GameData/Item.bin"))
            )
            jb_bf = gb.read_bin(VAN_GD / "Job.bin")
            jb_tbl_type = copy.deepcopy(jb_bf.table("兵種"))
            jb_tbl_type.rows[0].values["性別"] = "wrong_type"
            self.assertTrue(
                any("类型非法" in e for e in mmi.validate_icon_table_schema("job", jb_tbl_type, "GameData/Job.bin"))
            )

    def test_r2_p1_02_abnormal_companion_bin_paths_and_post_analysis_drift(self) -> None:
        sk_arc = mmi.parse_icon_arc_strict(VAN_SKILL_ARC.read_bytes(), rel_path=mmi.ICON_SKILL_ARC_REL, side_label="vs")
        frozen = {x.name: x for x in sk_arc.bntx.textures}
        order = list(sk_arc.bntx.texture_order)
        del_k_raw = _rebuild_arc_bytes(sk_arc, [frozen[n] for n in order if n != "IconSkill_SID_気分屋"])

        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            _write_bytes(t / "a", mmi.ICON_SKILL_ARC_REL, del_k_raw)
            (t / "b").mkdir()

            # 1. Vanilla GameData/Skill.bin replaced by a directory -> BLOCK at analysis & export
            van_dir = _make_mini_vanilla(t / "van_dir", include_bins=False)
            (van_dir / "GameData" / "Skill.bin").mkdir(parents=True)
            plan_dir = mm.analyze_merge(van_dir, t / "a", t / "b")
            self.assertGreater(plan_dir.blocker_count, 0)
            self.assertTrue(any("同名目录" in b.reason for b in plan_dir.blockers))
            with self.assertRaises(mm.MergeBlockedError):
                mm.export_merge(plan_dir, {}, t / "out_dir")

            # 2. Vanilla GameData/Skill.bin replaced by a dangling symlink -> BLOCK at analysis & export
            van_sym = _make_mini_vanilla(t / "van_sym", include_bins=False)
            sym_p = van_sym / "GameData" / "Skill.bin"
            try:
                sym_p.symlink_to(t / "nonexistent_skill_target.bin")
            except OSError:
                self.skipTest("Symlinks unsupported in this environment")
            plan_sym = mm.analyze_merge(van_sym, t / "a", t / "b")
            self.assertGreater(plan_sym.blocker_count, 0)
            self.assertTrue(any("符号链接" in b.reason for b in plan_sym.blockers))
            with self.assertRaises(mm.MergeBlockedError):
                mm.export_merge(plan_sym, {}, t / "out_sym")

            # 3. Post-analysis drift: valid Skill.bin replaced by directory -> stale error on save & export
            van_dr = _make_mini_vanilla(t / "van_dr", include_bins=True, include_skill_dlc=False)
            plan_dr = mm.analyze_merge(van_dr, t / "a", t / "b")
            (van_dr / "GameData" / "Skill.bin").unlink()
            (van_dr / "GameData" / "Skill.bin").mkdir()
            with self.assertRaises(mmp.MergePlanStaleError):
                mmp.save_merge_plan_file(plan_dr, {}, t / "plans" / "dr.json")
            with self.assertRaises(mm.MergeStaleInputError):
                mm.export_merge(plan_dr, {}, t / "out_dr")

            # 4. Absent DLC Skill_P0.bin replaced by dangling symlink after analysis -> drift detected
            van_dr2 = _make_mini_vanilla(t / "van_dr2", include_bins=True, include_skill_dlc=False)
            plan_dr2 = mm.analyze_merge(van_dr2, t / "a", t / "b")
            (van_dr2 / "GameData" / "Skill_P0.bin").symlink_to(t / "missing_dlc.bin")
            drifts2 = mm.verify_inputs_unchanged(plan_dr2)
            self.assertTrue(any("Skill_P0.bin" in d and "符号链接" in d for d in drifts2))

    def test_r2_p2_01_job_explicit_variant_shift_warns_without_blocking(self) -> None:
        jb_arc = mmi.parse_icon_arc_strict(VAN_JOB_ARC.read_bytes(), rel_path=mmi.ICON_JOB_ARC_REL, side_label="vj")
        order = list(jb_arc.bntx.texture_order)
        frozen = {x.name: x for x in jb_arc.bntx.textures}
        # Exact Codex reproduction: delete BOTH JID_闘士男 and JID_闘士男_Clr
        drop_set = {"JID_闘士男", "JID_闘士男_Clr"}
        a_raw = _rebuild_arc_bytes(jb_arc, [frozen[n] for n in order if n not in drop_set])

        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            van = _make_mini_vanilla(t, include_bins=True)
            _write_bytes(t / "a", mmi.ICON_JOB_ARC_REL, a_raw)
            (t / "b").mkdir()

            plan = mm.analyze_merge(van, t / "a", t / "b")
            self.assertEqual(plan.blocker_count, 0)
            res = mm.export_merge(plan, {}, t / "out_ok")
            all_warns = list(res["warnings"]) + list(res["warning_details"])
            self.assertTrue(
                any(
                    ("JID_闘士" in w) and ("JID_闘士男" in w) and ("JID_闘士女" in w) and ("男→女" in w)
                    for w in all_warns
                ),
                f"Expected explicit variant shift warning for JID_闘士 (男→女), got: {all_warns}",
            )

        # Direct unit check covering 「小」 variant shift
        jb_bf = gb.read_bin(VAN_GD / "Job.bin")
        mini_jb = copy.deepcopy(jb_bf)
        jt = mini_jb.table("兵種")
        row0 = copy.deepcopy(jt.rows[0])
        row0.key = "JID_VarTest"
        row0.values["アイコン名"] = "VarTest"
        row0.values["性別"] = 0
        jt.rows = [row0]
        errs, warns, wdets = mmi.validate_icon_bin_references(
            "job",
            mmi.ICON_JOB_ARC_REL,
            frozenset({"JID_VarTest男", "JID_VarTest小"}),
            frozenset({"JID_VarTest小"}),
            [("GameData/Job.bin", "兵種", False, mini_jb, mini_jb)],
        )
        self.assertEqual(errs, [])
        self.assertTrue(any("JID_VarTest" in w and "男→小" in w for w in warns + wdets))

    def test_icon_system_q_suffix_skill_fallback_and_nonexistent_still_blocks(self) -> None:
        """Icon_System.arc.zst + ^q fallback resolves skill icons while genuinely missing tokens still block."""
        sys_arc_p = HERE / "Layout" / "Textures" / "Icon_System.arc.zst"
        if not sys_arc_p.is_file():
            self.skipTest("Icon_System.arc.zst not present")

        # 1. Direct GameAssetResolver lookup & decode from Icon_System.arc.zst with ^q suffix
        resolver = ga.GameAssetResolver(vanilla_root=HERE)
        tex, mode, miss = resolver.resolve_skill_icon_detail(
            "SID_[e]DraconicHex", disp_icon="OnMap_IconBadStatus_Debuff"
        )
        self.assertEqual(tex, "OnMap_IconBadStatus_Debuff^q")
        self.assertEqual(mode, "explicit")
        self.assertEqual(miss, "")
        img_res = resolver.load_skill_icon(
            "SID_[e]DraconicHex", disp_icon="OnMap_IconBadStatus_Debuff"
        )
        self.assertIsNotNone(img_res)
        self.assertEqual(img_res.match_mode, "explicit")

        # 2. Isolated validator: passes with Icon_System fallback, blocks without fallback or for nonexistent icon
        sys_names = frozenset(
            mmi.build_tex_names_from_archive(sys_arc_p.read_bytes(), mmi.ICON_SYSTEM_ARC_REL, "sys")
        )
        sk_bf = gb.read_bin(VAN_GD / "Skill.bin")
        van_sk = copy.deepcopy(sk_bf)
        fin_sk = copy.deepcopy(sk_bf)
        st_fin = fin_sk.table("スキル")
        new_ok = copy.deepcopy(st_fin.rows[0])
        new_ok.key = "SID_Test_SysFallback_OK"
        new_ok.values["表示アイコン"] = "OnMap_IconBadStatus_Debuff"
        st_fin.rows.append(new_ok)

        errs_no_fb, _w0, _d0 = mmi.validate_icon_bin_references(
            "skill",
            mmi.ICON_SKILL_ARC_REL,
            frozenset(),
            frozenset(),
            [("GameData/Skill.bin", "スキル", False, van_sk, fin_sk)],
        )
        self.assertEqual(len(errs_no_fb), 1)
        self.assertIn("OnMap_IconBadStatus_Debuff", errs_no_fb[0])

        errs_with_fb, _w1, _d1 = mmi.validate_icon_bin_references(
            "skill",
            mmi.ICON_SKILL_ARC_REL,
            frozenset(),
            frozenset(),
            [("GameData/Skill.bin", "スキル", False, van_sk, fin_sk)],
            van_fallback_arc_textures={mmi.ICON_SYSTEM_ARC_REL: sys_names},
            final_fallback_arc_textures={mmi.ICON_SYSTEM_ARC_REL: sys_names},
        )
        self.assertEqual(errs_with_fb, [])

        # Genuinely nonexistent token MUST still block even with Icon_System fallback enabled
        new_bad = copy.deepcopy(st_fin.rows[0])
        new_bad.key = "SID_Test_SysFallback_MISSING"
        new_bad.values["表示アイコン"] = "Totally_Nonexistent_Skill_Icon_XYZ"
        st_fin.rows.append(new_bad)
        errs_bad, _w2, _d2 = mmi.validate_icon_bin_references(
            "skill",
            mmi.ICON_SKILL_ARC_REL,
            frozenset(),
            frozenset(),
            [("GameData/Skill.bin", "スキル", False, van_sk, fin_sk)],
            van_fallback_arc_textures={mmi.ICON_SYSTEM_ARC_REL: sys_names},
            final_fallback_arc_textures={mmi.ICON_SYSTEM_ARC_REL: sys_names},
        )
        self.assertEqual(len(errs_bad), 1)
        self.assertIn("Totally_Nonexistent_Skill_Icon_XYZ", errs_bad[0])

    def test_r1_p2_03_corrupt_final_icon_system_never_falls_back_to_vanilla(self) -> None:
        """Round 1 P2-03: Corrupt overridden Icon_System.arc.zst must block fallback-dependent skill refs."""
        import mod_merge_preflight as mmpf

        sys_arc_p = HERE / "Layout" / "Textures" / "Icon_System.arc.zst"
        if not sys_arc_p.is_file():
            self.skipTest("Icon_System.arc.zst not present")

        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            van = _make_mini_vanilla(t, include_bins=True)
            _write_bytes(van, mmi.ICON_SYSTEM_ARC_REL, sys_arc_p.read_bytes())

            # Mod A overrides Icon_System with corrupt bytes AND adds a skill depending on Icon_System ^q
            sk_bf = gb.read_bin(VAN_GD / "Skill.bin")
            st = sk_bf.table("スキル")
            new_row = copy.deepcopy(st.rows[0])
            new_row.key = "SID_R1_P203_SysFallback"
            new_row.values["表示アイコン"] = "OnMap_IconBadStatus_Debuff"
            st.rows.append(new_row)
            _write_bytes(t / "a", "GameData/Skill.bin", gb.write_bin(sk_bf))
            _write_bytes(t / "a", mmi.ICON_SYSTEM_ARC_REL, b"CORRUPT_SYS_ARCHIVE")
            (t / "b").mkdir()

            plan = mm.analyze_merge(van, t / "a", t / "b")
            self.assertEqual(plan.files[mmi.ICON_SYSTEM_ARC_REL].category, "resource")
            self.assertEqual(plan.blocker_count, 0)

            van_names, fin_names, fin_err = mm._resolve_system_icon_tex_names_best_effort(
                plan, {mmi.ICON_SYSTEM_ARC_REL: b"CORRUPT_SYS_ARCHIVE"}
            )
            self.assertIsNotNone(van_names)
            self.assertIsNone(fin_names)
            self.assertTrue(fin_err and "Icon_System.arc.zst" in fin_err)

            rep = mmpf.preflight_merge(plan, {})
            self.assertEqual(rep.status, mmpf.STATUS_VALIDATION_FAILED)
            fatal_msgs = [i.reason for i in rep.issues if i.severity in (mmpf.SEV_BLOCKER, mmpf.SEV_ERROR)]
            self.assertTrue(any("Icon_System.arc.zst" in m for m in fatal_msgs), fatal_msgs)
            self.assertTrue(any("OnMap_IconBadStatus_Debuff" in m for m in fatal_msgs), fatal_msgs)

            with self.assertRaises(mm.MergeValidationError):
                mm.export_merge(plan, {}, t / "out_bad")


if __name__ == "__main__":
    unittest.main()
