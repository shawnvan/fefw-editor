"""Phase 3I acceptance & regression tests: plain RomFS resource conflict resolution.

Covers all 6 acceptance groups from GOAL_MOD_MERGE_RESOURCE.md Section 5:
1. Main example states, consecutive exports, dual-BASE empty export, A/B swap & immutability.
2. Full auto-rules matrix, zero-byte vs absent, NUL/space/Unicode paths, opaque .arc.zst,
   external romfs isolation, corrupt exclusive-engine blockers & mixed-batch independence.
3. Phase 3E draft persistence, cross-instance reload, old v1 compatibility, A/B swap mapping,
   unselected-side 1-byte change, absent vanilla becoming present, conflict->auto & added,
   malformed ID/path rejection, payload & absolute-path audit.
4. Preflight localization, invalid/unknown choices, decision consumption, source drift
   (including unreadable vanilla dir/file distinguished from absent), path protection,
   cancel/retry, real file/dir collision, and synthetic output-set filtering with BASE omit.
5. Fault injection (choose A build B, staged tamper, BASE residue, physical manifest walk error),
   zero-write preflight, clean empty target on failure & retry with same plan.
6. Real Tk GUI smoke test with strict modal mocking, details/full SHA-256, no-baseline BASE
   wording, filtering & localization, selection-only batch, hidden conflict guard, undo,
   stale preflight report, plan save/reload, mixed export readback & unsaved draft preservation.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path
import platform
import tempfile
import threading
import time
import tkinter as tk
import unittest
from unittest import mock

import gamedata_bin as gb
import mod_merge as mm
import mod_merge_face as mmf
import mod_merge_icon as mmi
import mod_merge_plan as mmp
import mod_merge_preflight as mmpf
import mod_merge_ui as mmui
import mod_ui_theme as mut

REPO_ROOT = Path(__file__).resolve().parent
VAN_GD = REPO_ROOT / "GameData"
VAN_FACE_ARC = REPO_ROOT / "Layout" / "Textures" / "Face.arc.zst"
VAN_ICON_SKILL_ARC = REPO_ROOT / "Layout" / "Textures" / "Icon_Skill.arc.zst"


def _write_bytes(root: Path, rel: str, data: bytes) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return p


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _snapshot_tree(root: Path) -> dict[str, tuple[int, str]]:
    snap: dict[str, tuple[int, str]] = {}
    if not root.exists():
        return snap
    for dirpath, _dirnames, filenames in os.walk(root):
        cur = Path(dirpath)
        for fname in sorted(filenames):
            fp = cur / fname
            rel = fp.relative_to(root).as_posix()
            raw = fp.read_bytes()
            snap[rel] = (len(raw), _sha256_bytes(raw))
    return dict(sorted(snap.items()))


def _enumerate_disk_bytes(root: Path) -> dict[str, bytes]:
    out: dict[str, bytes] = {}
    if not root.exists():
        return out
    for dirpath, _dirnames, filenames in os.walk(root):
        cur = Path(dirpath)
        for fname in sorted(filenames):
            fp = cur / fname
            rel = fp.relative_to(root).as_posix()
            out[rel] = fp.read_bytes()
    return dict(sorted(out.items()))


def _make_section1_fixture(base: Path, *, include_note: bool = True) -> tuple[Path, Path, Path]:
    van = base / "vanilla"
    mod_a = base / "A"
    mod_b = base / "B"
    _write_bytes(van, "romfs/GameData/Dummy.bin", b"\x00" * 16)
    _write_bytes(van, "romfs/UI/Other/theme.dat", b"orig")
    _write_bytes(mod_a, "romfs/UI/Other/theme.dat", b"modA")
    _write_bytes(mod_a, "romfs/UI/Face/clash.png", b"IMG_A")
    _write_bytes(mod_b, "romfs/UI/Other/theme.dat", b"modB")
    _write_bytes(mod_b, "romfs/UI/Face/clash.png", b"IMG_B")
    if include_note:
        _write_bytes(mod_b, "romfs/UI/note.txt", b"note")
    return van, mod_a, mod_b


def _make_real_bin_vanilla(dst: Path, bin_names: tuple[str, ...]) -> Path:
    gd = dst / "romfs" / "GameData"
    gd.mkdir(parents=True, exist_ok=True)
    for name in bin_names:
        (gd / name).write_bytes((VAN_GD / name).read_bytes())
    return dst


def _has_real_bins(*names: str) -> bool:
    return all((VAN_GD / n).is_file() for n in names)


# ---------------------------------------------------------------------------
# Group 1: Main Acceptance Example, Consecutive Exports, Swap & Immutability
# ---------------------------------------------------------------------------

class TestGroup1MainExample(unittest.TestCase):
    def test_01_main_example_states_exports_swap_and_immutability(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            van, mod_a, mod_b = _make_section1_fixture(root, include_note=True)
            van_snap = _snapshot_tree(van)
            a_snap = _snapshot_tree(mod_a)
            b_snap = _snapshot_tree(mod_b)

            plan = mm.analyze_merge(van, mod_a, mod_b)
            self.assertEqual(
                (plan.auto_count, plan.conflict_count, plan.blocker_count),
                (1, 2, 0),
            )
            cid_theme = mm.make_resource_conflict_id("UI/Other/theme.dat")
            cid_clash = mm.make_resource_conflict_id("UI/Face/clash.png")
            self.assertEqual(cid_theme, '["resource","UI/Other/theme.dat"]')
            self.assertEqual(cid_clash, '["resource","UI/Face/clash.png"]')
            self.assertEqual(set(plan.conflicts.keys()), {cid_theme, cid_clash})
            self.assertEqual(plan.files["UI/Other/theme.dat"].strategy, "choose_resource")
            self.assertEqual(plan.files["UI/Face/clash.png"].strategy, "choose_resource")
            self.assertEqual(plan.files["UI/note.txt"].strategy, "copy_b")
            self.assertFalse(plan.conflicts[cid_theme].base_absent)
            self.assertTrue(plan.conflicts[cid_clash].base_absent)
            self.assertEqual(plan.conflicts[cid_theme].table, mm.RESOURCE_TABLE_NAME)
            self.assertEqual(plan.conflicts[cid_theme].field_display, mm.RESOURCE_FIELD_DISPLAY)
            self.assertEqual(plan.conflicts[cid_theme].auto_result, None)
            self.assertEqual(plan.conflicts[cid_clash].auto_result, None)
            self.assertIn("UI/Face/clash.png", plan.tracked_absent_resources)

            plan_items_snapshot = [
                (it.item_id, it.kind, it.rel_path, it.status, it.conflict_id)
                for it in plan.items
            ]

            # Unselected & partial selection -> preflight unresolved locating ALL unresolved items, export refused
            for idx_u, ch_u in enumerate(({}, {cid_theme: mm.CHOICE_A})):
                ch_copy = dict(ch_u)
                rep_u = mmpf.preflight_merge(plan, ch_u)
                self.assertEqual(rep_u.status, mmpf.STATUS_UNRESOLVED)
                self.assertFalse(rep_u.completed)
                expected_missing = {cid_theme, cid_clash} - set(ch_u.keys())
                self.assertEqual(rep_u.unresolved_count, len(expected_missing))
                found_cids = {
                    cid for iss in rep_u.issues for cid in iss.candidate_conflict_ids
                }
                self.assertEqual(found_cids, expected_missing)
                out_u = root / f"out_unres_{idx_u}"
                with self.assertRaises(mm.MergeConflictUnresolvedError):
                    mm.export_merge(plan, ch_u, out_u)
                self.assertFalse(out_u.exists())
                self.assertEqual(ch_u, ch_copy)

            # Consecutive exports reusing the exact same `plan`
            cases = [
                (
                    "ab",
                    {cid_theme: mm.CHOICE_A, cid_clash: mm.CHOICE_B},
                    {
                        "UI/Other/theme.dat": b"modA",
                        "UI/Face/clash.png": b"IMG_B",
                        "UI/note.txt": b"note",
                    },
                    [],
                ),
                (
                    "ba",
                    {cid_theme: mm.CHOICE_B, cid_clash: mm.CHOICE_A},
                    {
                        "UI/Other/theme.dat": b"modB",
                        "UI/Face/clash.png": b"IMG_A",
                        "UI/note.txt": b"note",
                    },
                    [],
                ),
                (
                    "base_base",
                    {cid_theme: mm.CHOICE_BASE, cid_clash: mm.CHOICE_BASE},
                    {
                        "UI/note.txt": b"note",
                    },
                    ["UI/Face/clash.png", "UI/Other/theme.dat"],
                ),
            ]
            for label, choices, expected_disk, expected_reverted in cases:
                ch_before = dict(choices)
                rep = mmpf.preflight_merge(plan, choices)
                self.assertEqual(rep.status, mmpf.STATUS_PASSED, label)
                self.assertTrue(rep.completed, label)
                self.assertEqual(rep.written_count, len(expected_disk), label)
                self.assertEqual(list(rep.rel_paths or ()), sorted(expected_disk.keys()), label)
                self.assertEqual(list(rep.reverted_paths or ()), sorted(expected_reverted), label)
                self.assertEqual(rep.auto_merged, 1, label)
                self.assertEqual(rep.resolved_conflicts, 2, label)

                out_dir = root / f"out_{label}"
                out_dir.mkdir()
                res = mm.export_merge(plan, choices, out_dir)
                self.assertEqual(res["written_count"], len(expected_disk), label)
                self.assertEqual(res["rel_paths"], sorted(expected_disk.keys()), label)
                self.assertEqual(res["reverted_paths"], sorted(expected_reverted), label)
                self.assertEqual(res["auto_merged"], 1, label)
                self.assertEqual(res["resolved_conflicts"], 2, label)
                actual_disk = _enumerate_disk_bytes(out_dir / "romfs")
                self.assertEqual(actual_disk, expected_disk, label)
                # Ensure no vanilla file copied and no delete markers emitted
                self.assertNotIn("GameData/Dummy.bin", actual_disk)
                self.assertEqual(choices, ch_before)

            # A/B swap with equivalent choices -> identical conflict IDs, rel paths, and disk bytes
            plan_swap = mm.analyze_merge(van, mod_b, mod_a)
            self.assertEqual(set(plan_swap.conflicts.keys()), {cid_theme, cid_clash})
            swap_choices = {cid_theme: mm.CHOICE_B, cid_clash: mm.CHOICE_A}
            swap_out = root / "out_swap_ab"
            swap_out.mkdir()
            res_swap = mm.export_merge(plan_swap, swap_choices, swap_out)
            self.assertEqual(res_swap["rel_paths"], sorted([
                "UI/Face/clash.png", "UI/Other/theme.dat", "UI/note.txt"
            ]))
            self.assertEqual(
                _enumerate_disk_bytes(swap_out / "romfs"),
                {
                    "UI/Other/theme.dat": b"modA",
                    "UI/Face/clash.png": b"IMG_B",
                    "UI/note.txt": b"note",
                },
            )

            # Original input trees and plan completely untouched
            self.assertEqual(_snapshot_tree(van), van_snap)
            self.assertEqual(_snapshot_tree(mod_a), a_snap)
            self.assertEqual(_snapshot_tree(mod_b), b_snap)
            self.assertEqual(
                [(it.item_id, it.kind, it.rel_path, it.status, it.conflict_id) for it in plan.items],
                plan_items_snapshot,
            )

    def test_02_without_note_dual_base_exports_zero_files(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            van, mod_a, mod_b = _make_section1_fixture(root, include_note=False)
            plan = mm.analyze_merge(van, mod_a, mod_b)
            self.assertEqual((plan.auto_count, plan.conflict_count, plan.blocker_count), (0, 2, 0))
            choices = {
                mm.make_resource_conflict_id("UI/Other/theme.dat"): mm.CHOICE_BASE,
                mm.make_resource_conflict_id("UI/Face/clash.png"): mm.CHOICE_BASE,
            }
            rep = mmpf.preflight_merge(plan, choices)
            self.assertEqual(rep.status, mmpf.STATUS_PASSED)
            self.assertEqual(rep.written_count, 0)
            self.assertEqual(list(rep.rel_paths or ()), [])
            self.assertEqual(
                list(rep.reverted_paths or ()),
                ["UI/Face/clash.png", "UI/Other/theme.dat"],
            )
            out_empty = root / "out_zero"
            out_empty.mkdir()
            res = mm.export_merge(plan, choices, out_empty)
            self.assertEqual(res["written_count"], 0)
            self.assertEqual(res["rel_paths"], [])
            self.assertEqual(res["reverted_paths"], ["UI/Face/clash.png", "UI/Other/theme.dat"])
            self.assertEqual(_enumerate_disk_bytes(out_empty / "romfs"), {})


# ---------------------------------------------------------------------------
# Group 2: Auto Rules Matrix, Edge Cases, Opaque Assets & Engine Isolation
# ---------------------------------------------------------------------------

class TestGroup2AutoMatrixAndIsolation(unittest.TestCase):
    def test_01_auto_matrix_zero_byte_nul_unicode_opaque_and_external_romfs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            van = root / "vanilla"
            mod_a = root / "A"
            mod_b = root / "B"
            ext_romfs = root / "ext_romfs"
            _write_bytes(van, "romfs/GameData/Dummy.bin", b"\x00" * 16)

            # External romfs must NOT override plain resources
            _write_bytes(ext_romfs, "romfs/UI/ext_ignored.dat", b"EXT_ONLY")
            _write_bytes(mod_a, "romfs/UI/ext_ignored.dat", b"A_DATA")
            _write_bytes(mod_b, "romfs/UI/ext_ignored.dat", b"B_DATA")

            # Vanilla present matrix
            _write_bytes(van, "romfs/UI/same_as_van.dat", b"V")
            _write_bytes(mod_a, "romfs/UI/same_as_van.dat", b"V")
            _write_bytes(mod_b, "romfs/UI/same_as_van.dat", b"V")

            _write_bytes(van, "romfs/UI/a_only_same_van.dat", b"V")
            _write_bytes(mod_a, "romfs/UI/a_only_same_van.dat", b"V")

            _write_bytes(van, "romfs/UI/b_only_same_van.dat", b"V")
            _write_bytes(mod_b, "romfs/UI/b_only_same_van.dat", b"V")

            _write_bytes(van, "romfs/UI/a_only_mod.dat", b"V")
            _write_bytes(mod_a, "romfs/UI/a_only_mod.dat", b"A1")

            _write_bytes(van, "romfs/UI/b_only_mod.dat", b"V")
            _write_bytes(mod_b, "romfs/UI/b_only_mod.dat", b"B1")

            _write_bytes(van, "romfs/UI/both_same_mod.dat", b"V")
            _write_bytes(mod_a, "romfs/UI/both_same_mod.dat", b"SAME")
            _write_bytes(mod_b, "romfs/UI/both_same_mod.dat", b"SAME")

            _write_bytes(van, "romfs/UI/a_eq_van_b_mod.dat", b"V")
            _write_bytes(mod_a, "romfs/UI/a_eq_van_b_mod.dat", b"V")
            _write_bytes(mod_b, "romfs/UI/a_eq_van_b_mod.dat", b"B2")

            _write_bytes(van, "romfs/UI/b_eq_van_a_mod.dat", b"V")
            _write_bytes(mod_a, "romfs/UI/b_eq_van_a_mod.dat", b"A2")
            _write_bytes(mod_b, "romfs/UI/b_eq_van_a_mod.dat", b"V")

            # Zero-byte edge cases (valid file distinct from absent!)
            _write_bytes(van, "romfs/UI/zero_vs_nonempty_clash.bin", b"")
            _write_bytes(mod_a, "romfs/UI/zero_vs_nonempty_clash.bin", b"X")
            _write_bytes(mod_b, "romfs/UI/zero_vs_nonempty_clash.bin", b"Y")

            _write_bytes(van, "romfs/UI/nonempty_to_zero_a.bin", b"ORIG")
            _write_bytes(mod_a, "romfs/UI/nonempty_to_zero_a.bin", b"")

            _write_bytes(mod_a, "romfs/UI/absent_van_zero_vs_data.bin", b"")
            _write_bytes(mod_b, "romfs/UI/absent_van_zero_vs_data.bin", b"\x00")

            # Same-length different-byte, NUL bytes, spaces & Chinese, same filename in different dirs
            _write_bytes(mod_a, "romfs/UI/same_len.bin", b"ABCD")
            _write_bytes(mod_b, "romfs/UI/same_len.bin", b"ABCE")

            nul_a = b"\x00\x01\xff\x00RAW_A\x00"
            nul_b = b"\x00\x01\xfe\x00RAW_B\x00"
            _write_bytes(mod_a, "romfs/UI/带空格 目录/测试 文件.bin", nul_a)
            _write_bytes(mod_b, "romfs/UI/带空格 目录/测试 文件.bin", nul_b)

            _write_bytes(mod_a, "romfs/UI/dir1/common.dat", b"D1A")
            _write_bytes(mod_b, "romfs/UI/dir1/common.dat", b"D1B")
            _write_bytes(mod_a, "romfs/UI/dir2/common.dat", b"D2A")
            _write_bytes(mod_b, "romfs/UI/dir2/common.dat", b"D2B")

            # Opaque non-whitelist .arc.zst bytes (must NOT decompress/recompress/parse!)
            arc_a = b"NOT_EVEN_ZSTD_A\x00\x01\x02"
            arc_b = b"NOT_EVEN_ZSTD_B\x00\x03\x04"
            _write_bytes(mod_a, "romfs/Layout/CustomPack.arc.zst", arc_a)
            _write_bytes(mod_b, "romfs/Layout/CustomPack.arc.zst", arc_b)

            plan = mm.analyze_merge(van, mod_a, mod_b, romfs_root=ext_romfs)
            self.assertEqual(plan.blocker_count, 0)

            # Unchanged files omitted from plan.files
            for u in ("UI/same_as_van.dat", "UI/a_only_same_van.dat", "UI/b_only_same_van.dat"):
                self.assertIn(u, plan.unchanged_files)
                self.assertNotIn(u, plan.files)

            # Auto rules verified
            self.assertEqual(plan.files["UI/a_only_mod.dat"].strategy, "copy_a")
            self.assertEqual(plan.files["UI/b_only_mod.dat"].strategy, "copy_b")
            self.assertEqual(plan.files["UI/both_same_mod.dat"].strategy, "copy_same")
            self.assertEqual(plan.files["UI/a_eq_van_b_mod.dat"].strategy, "copy_b")
            self.assertEqual(plan.files["UI/b_eq_van_a_mod.dat"].strategy, "copy_a")
            self.assertEqual(plan.files["UI/nonempty_to_zero_a.bin"].strategy, "copy_a")

            # External romfs did not establish baseline for plain resource
            ext_cid = mm.make_resource_conflict_id("UI/ext_ignored.dat")
            self.assertTrue(plan.conflicts[ext_cid].base_absent)

            # Conflict set exact check (8 conflicts)
            expected_conflict_paths = {
                "UI/ext_ignored.dat",
                "UI/zero_vs_nonempty_clash.bin",
                "UI/absent_van_zero_vs_data.bin",
                "UI/same_len.bin",
                "UI/带空格 目录/测试 文件.bin",
                "UI/dir1/common.dat",
                "UI/dir2/common.dat",
                "Layout/CustomPack.arc.zst",
            }
            self.assertEqual(
                set(plan.conflicts.keys()),
                {mm.make_resource_conflict_id(p) for p in expected_conflict_paths},
            )
            self.assertFalse(plan.conflicts[mm.make_resource_conflict_id("UI/zero_vs_nonempty_clash.bin")].base_absent)
            self.assertTrue(plan.conflicts[mm.make_resource_conflict_id("UI/absent_van_zero_vs_data.bin")].base_absent)

            # Verify zero-byte & opaque bytes round-trip verbatim
            choices = {
                mm.make_resource_conflict_id("UI/ext_ignored.dat"): mm.CHOICE_A,
                mm.make_resource_conflict_id("UI/zero_vs_nonempty_clash.bin"): mm.CHOICE_BASE,
                mm.make_resource_conflict_id("UI/absent_van_zero_vs_data.bin"): mm.CHOICE_A,
                mm.make_resource_conflict_id("UI/same_len.bin"): mm.CHOICE_B,
                mm.make_resource_conflict_id("UI/带空格 目录/测试 文件.bin"): mm.CHOICE_A,
                mm.make_resource_conflict_id("UI/dir1/common.dat"): mm.CHOICE_A,
                mm.make_resource_conflict_id("UI/dir2/common.dat"): mm.CHOICE_B,
                mm.make_resource_conflict_id("Layout/CustomPack.arc.zst"): mm.CHOICE_B,
            }
            out_dir = root / "out_matrix"
            out_dir.mkdir()
            res = mm.export_merge(plan, choices, out_dir)
            disk = _enumerate_disk_bytes(out_dir / "romfs")
            self.assertEqual(disk["UI/nonempty_to_zero_a.bin"], b"")
            self.assertEqual(disk["UI/absent_van_zero_vs_data.bin"], b"")
            self.assertEqual(disk["UI/same_len.bin"], b"ABCE")
            self.assertEqual(disk["UI/带空格 目录/测试 文件.bin"], nul_a)
            self.assertEqual(disk["UI/dir1/common.dat"], b"D1A")
            self.assertEqual(disk["UI/dir2/common.dat"], b"D2B")
            self.assertEqual(disk["Layout/CustomPack.arc.zst"], arc_b)
            self.assertNotIn("UI/zero_vs_nonempty_clash.bin", disk)
            self.assertIn("UI/zero_vs_nonempty_clash.bin", res["reverted_paths"])

    def test_02_corrupt_exclusive_engines_never_downgrade_to_resource(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            van = root / "vanilla"
            mod_a = root / "A"
            mod_b = root / "B"
            _write_bytes(van, "romfs/GameData/Dummy.bin", b"\x00" * 16)
            _write_bytes(mod_a, "romfs/GameData/Data.bin", b"CORRUPT_DATA_A")
            _write_bytes(mod_b, "romfs/GameData/Data.bin", b"CORRUPT_DATA_B")
            _write_bytes(mod_a, "romfs/GameData/Item.bin", b"CORRUPT_ITEM_A")
            _write_bytes(mod_b, "romfs/GameData/Item.bin", b"CORRUPT_ITEM_B")
            _write_bytes(mod_a, "romfs/Msg/CNzh/test.msbt.zst", b"CORRUPT_MSBT_A")
            _write_bytes(mod_b, "romfs/Msg/CNzh/test.msbt.zst", b"CORRUPT_MSBT_B")
            _write_bytes(mod_a, "romfs/GameData/Terrains/Tr001.txt", b"{CORRUPT_A")
            _write_bytes(mod_b, "romfs/GameData/Terrains/Tr001.txt", b"{CORRUPT_B")
            _write_bytes(mod_a, "romfs/Layout/Textures/Face.arc.zst", b"CORRUPT_FACE_A")
            _write_bytes(mod_b, "romfs/Layout/Textures/Face.arc.zst", b"CORRUPT_FACE_B")
            _write_bytes(mod_a, "romfs/Layout/Textures/Icon_Skill.arc.zst", b"CORRUPT_ICON_A")
            _write_bytes(mod_b, "romfs/Layout/Textures/Icon_Skill.arc.zst", b"CORRUPT_ICON_B")
            # Plain resources on the same batch stay resolvable
            _write_bytes(mod_a, "romfs/Layout/Textures/FaceExtra.arc.zst", b"EX_A")
            _write_bytes(mod_b, "romfs/Layout/Textures/FaceExtra.arc.zst", b"EX_B")
            _write_bytes(mod_a, "romfs/Layout/Textures/Icon_SkillExtra.arc.zst", b"IX_A")
            _write_bytes(mod_b, "romfs/Layout/Textures/Icon_SkillExtra.arc.zst", b"IX_B")

            plan = mm.analyze_merge(van, mod_a, mod_b)
            for excl_rel in (
                "GameData/Data.bin",
                "GameData/Item.bin",
                "Msg/CNzh/test.msbt.zst",
                "GameData/Terrains/Tr001.txt",
                "Layout/Textures/Face.arc.zst",
                "Layout/Textures/Icon_Skill.arc.zst",
            ):
                self.assertEqual(plan.files[excl_rel].strategy, "blocked", excl_rel)
                self.assertNotIn(mm.make_resource_conflict_id(excl_rel), plan.conflicts, excl_rel)
            for plain_rel in (
                "Layout/Textures/FaceExtra.arc.zst",
                "Layout/Textures/Icon_SkillExtra.arc.zst",
            ):
                self.assertEqual(plan.files[plain_rel].category, "resource", plain_rel)
                self.assertEqual(plan.files[plain_rel].strategy, "choose_resource", plain_rel)
                self.assertIn(mm.make_resource_conflict_id(plain_rel), plan.conflicts, plain_rel)
            self.assertGreaterEqual(plan.blocker_count, 6)

    @unittest.skipUnless(_has_real_bins("Item.bin"), "Local Item.bin fixture missing")
    def test_03_mixed_batch_plain_resource_bin_field_and_exclusive_resource(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            van = _make_real_bin_vanilla(root / "vanilla", ("Item.bin",))
            mod_a = root / "A"
            mod_b = root / "B"

            van_item = gb.read_bin(van / "romfs" / "GameData" / "Item.bin")
            ia = copy.deepcopy(van_item)
            ib = copy.deepcopy(van_item)
            row_key = next(r.key for r in van_item.table("アイテム").rows if r.key)
            base_pow = int(next(r for r in van_item.table("アイテム").rows if r.key == row_key).values["威力"])
            next(r for r in ia.table("アイテム").rows if r.key == row_key).values["威力"] = base_pow + 5
            next(r for r in ib.table("アイテム").rows if r.key == row_key).values["威力"] = base_pow + 9
            _write_bytes(mod_a, "romfs/GameData/Item.bin", gb.write_bin(ia))
            _write_bytes(mod_b, "romfs/GameData/Item.bin", gb.write_bin(ib))

            # Plain resource conflict
            _write_bytes(van, "romfs/UI/Other/theme.dat", b"orig")
            _write_bytes(mod_a, "romfs/UI/Other/theme.dat", b"modA")
            _write_bytes(mod_b, "romfs/UI/Other/theme.dat", b"modB")

            # Exclusive Face resource (if available)
            has_face = VAN_FACE_ARC.is_file()
            if has_face:
                raw_face = VAN_FACE_ARC.read_bytes()
                _write_bytes(van, "romfs/Layout/Textures/Face.arc.zst", raw_face)
                _write_bytes(mod_a, "romfs/Layout/Textures/Face.arc.zst", raw_face)

            plan = mm.analyze_merge(van, mod_a, mod_b)
            self.assertEqual(plan.blocker_count, 0)
            bin_cid = mm.make_conflict_id("GameData/Item.bin", "アイテム", "", f"key:{row_key}", "威力")
            res_cid = mm.make_resource_conflict_id("UI/Other/theme.dat")
            self.assertEqual(set(plan.conflicts.keys()), {bin_cid, res_cid})

            # Pick A for BIN, B for plain resource -> independent
            choices = {bin_cid: mm.CHOICE_A, res_cid: mm.CHOICE_B}
            rep = mmpf.preflight_merge(plan, choices)
            self.assertEqual(rep.status, mmpf.STATUS_PASSED)
            out_dir = root / "out_mix"
            out_dir.mkdir()
            mm.export_merge(plan, choices, out_dir)
            out_item = gb.read_bin(out_dir / "romfs" / "GameData" / "Item.bin")
            self.assertEqual(
                int(next(r for r in out_item.table("アイテム").rows if r.key == row_key).values["威力"]),
                base_pow + 5,
            )
            self.assertEqual((out_dir / "romfs" / "UI/Other/theme.dat").read_bytes(), b"modB")
            if has_face:
                self.assertFalse((out_dir / "romfs" / "Layout/Textures/Face.arc.zst").exists())


# ---------------------------------------------------------------------------
# Group 3: Phase 3E Plan Persistence, Compatibility & Reuse Semantics
# ---------------------------------------------------------------------------

class TestGroup3PlanPersistenceAndReuse(unittest.TestCase):
    def test_01_draft_reload_old_v1_swap_drift_vs_reanalysis_and_validation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            van, mod_a, mod_b = _make_section1_fixture(root, include_note=True)
            cid_theme = mm.make_resource_conflict_id("UI/Other/theme.dat")
            cid_clash = mm.make_resource_conflict_id("UI/Face/clash.png")

            plan = mm.analyze_merge(van, mod_a, mod_b)
            # Save partial draft (theme chosen A, clash unselected)
            draft_path = root / "plans" / "draft.json"
            mmp.save_merge_plan_file(plan, {cid_theme: mm.CHOICE_A}, draft_path)

            # Audit: no raw payloads and no absolute paths inside saved JSON
            raw_json_bytes = draft_path.read_bytes()
            raw_json_text = raw_json_bytes.decode("utf-8")
            for forbidden in ("modA", "modB", "IMG_A", "IMG_B", str(root), "/tmp/", "/var/"):
                self.assertNotIn(forbidden, raw_json_text)

            # Cross-instance reload (direct)
            loaded, fresh_plan, rep = mmp.load_and_analyze_merge_plan(draft_path, van, mod_a, mod_b)
            self.assertEqual(loaded.schema_version, 1)
            self.assertEqual(rep.applied_direction, mmp.DIRECTION_DIRECT)
            self.assertEqual(rep.restored_count, 1)
            self.assertEqual(rep.unselected_count, 1)
            self.assertEqual(rep.restored_choices, {cid_theme: mm.CHOICE_A})
            self.assertEqual(
                [e.status for e in rep.current_entries if e.conflict_id == cid_clash],
                [mmp.REUSE_UNSELECTED],
            )

            # Swap A/B with both chosen (theme=A, clash=BASE) -> theme flips to B, BASE stays BASE
            full_path = root / "plans" / "full.json"
            mmp.save_merge_plan_file(
                plan, {cid_theme: mm.CHOICE_A, cid_clash: mm.CHOICE_BASE}, full_path
            )
            _ld_sw, _p_sw, rep_sw = mmp.load_and_analyze_merge_plan(full_path, van, mod_b, mod_a)
            self.assertEqual(rep_sw.applied_direction, mmp.DIRECTION_SWAPPED)
            self.assertEqual(rep_sw.restored_count, 2)
            self.assertEqual(
                rep_sw.restored_choices,
                {cid_theme: mm.CHOICE_B, cid_clash: mm.CHOICE_BASE},
            )

            # Unselected-side same-length 1-byte change (user chose A for theme, B changes modB->modC)
            _write_bytes(mod_b, "romfs/UI/Other/theme.dat", b"modC")
            # 1) Old plan detects drift and refuses export/save
            with self.assertRaises(mm.MergeStaleInputError):
                mm.export_merge(plan, {cid_theme: mm.CHOICE_A, cid_clash: mm.CHOICE_BASE}, root / "out_stale")
            with self.assertRaises(mmp.MergePlanStaleError):
                mmp.save_merge_plan_file(plan, {cid_theme: mm.CHOICE_A}, root / "plans" / "stale.json")
            # 2) Fresh analysis invalidates theme choice because B fingerprint changed
            _ld_c, p_c, rep_c = mmp.load_and_analyze_merge_plan(
                full_path, van, mod_a, mod_b, direction=mmp.DIRECTION_DIRECT
            )
            self.assertEqual(rep_c.get_entry(cid_theme).status, mmp.REUSE_CHANGED)
            self.assertIn("B", rep_c.get_entry(cid_theme).diff_sides)
            self.assertNotIn(cid_theme, rep_c.restored_choices)
            self.assertEqual(rep_c.restored_choices.get(cid_clash), mm.CHOICE_BASE)

            # Absent vanilla becoming present (clash.png appears in vanilla with value IMG_A):
            # 1) Old plan catches absent-baseline drift on preflight & export
            _write_bytes(van, "romfs/UI/Face/clash.png", b"IMG_A")
            rep_drift = mmpf.preflight_merge(
                p_c, {cid_theme: mm.CHOICE_A, cid_clash: mm.CHOICE_BASE}
            )
            self.assertEqual(rep_drift.status, mmpf.STATUS_INPUT_DRIFT)
            self.assertTrue(any(i.rel_path == "UI/Face/clash.png" for i in rep_drift.issues))
            with self.assertRaises(mm.MergeStaleInputError):
                mm.export_merge(p_c, {cid_theme: mm.CHOICE_A, cid_clash: mm.CHOICE_BASE}, root / "out_van_drift")
            # 2) Fresh analysis turns clash into auto (A == vanilla -> adopt B), saved clash becomes obsolete!
            _ld_obs, p_obs, rep_obs = mmp.load_and_analyze_merge_plan(
                full_path, van, mod_a, mod_b, direction=mmp.DIRECTION_DIRECT
            )
            self.assertNotIn(cid_clash, p_obs.conflicts)
            self.assertEqual(p_obs.files["UI/Face/clash.png"].strategy, "copy_b")
            obs_entry = next(e for e in rep_obs.obsolete_entries if e.conflict_id == cid_clash)
            self.assertEqual(obs_entry.status, mmp.REUSE_OBSOLETE)
            self.assertIn("自动合并", obs_entry.reason)

            # Vanilla becoming present with different value (IMG_V) -> still conflict, BASE fingerprint changed!
            _write_bytes(van, "romfs/UI/Face/clash.png", b"IMG_V")
            _ld_bv, _p_bv, rep_bv = mmp.load_and_analyze_merge_plan(
                full_path, van, mod_a, mod_b, direction=mmp.DIRECTION_DIRECT
            )
            e_clash = rep_bv.get_entry(cid_clash)
            self.assertEqual(e_clash.status, mmp.REUSE_CHANGED)
            self.assertIn("BASE", e_clash.diff_sides)
            self.assertNotIn(cid_clash, rep_bv.restored_choices)

            # Newly added resource conflict -> classified as REUSE_ADDED
            _write_bytes(mod_a, "romfs/UI/new_clash.bin", b"NA")
            _write_bytes(mod_b, "romfs/UI/new_clash.bin", b"NB")
            _ld_add, _p_add, rep_add = mmp.load_and_analyze_merge_plan(
                full_path, van, mod_a, mod_b, direction=mmp.DIRECTION_DIRECT
            )
            cid_new = mm.make_resource_conflict_id("UI/new_clash.bin")
            self.assertEqual(rep_add.get_entry(cid_new).status, mmp.REUSE_ADDED)

            # Old v1 plan JSON (without resource conflicts) parses cleanly
            v1_obj = json.loads(raw_json_text)
            v1_obj["conflicts"] = []
            v1_obj["summary"] = {"conflict_count": 0, "chosen_count": 0}
            old_parsed = mmp.parse_merge_plan_bytes(json.dumps(v1_obj, ensure_ascii=False).encode("utf-8"))
            self.assertEqual(old_parsed.conflict_count, 0)

            # Strict rejection of malformed resource IDs/paths/locators
            bad_cases = [
                ("non_compact", '["resource", "UI/Other/theme.dat"]', None),
                ("abs_path", '["resource","/etc/passwd"]', None),
                ("traversal", '["resource","UI/../secret.bin"]', None),
                ("wrong_tag", '["res","UI/Other/theme.dat"]', None),
                ("extra_elem", '["resource","UI/Other/theme.dat","extra"]', None),
                ("loc_mismatch", cid_theme, {"rel_path": "UI/Other/other.dat", "table": mm.RESOURCE_TABLE_NAME, "field": "file"}),
                ("bad_table", cid_theme, {"rel_path": "UI/Other/theme.dat", "table": "Item", "field": "file"}),
                ("bad_field", cid_theme, {"rel_path": "UI/Other/theme.dat", "table": mm.RESOURCE_TABLE_NAME, "field": "bytes"}),
            ]
            base_payload = json.loads(raw_json_text)
            for lbl, bad_cid, bad_loc in bad_cases:
                mut = copy.deepcopy(base_payload)
                mut["conflicts"][0]["conflict_id"] = bad_cid
                if bad_loc is not None:
                    mut["conflicts"][0]["locator"] = bad_loc
                with self.assertRaises(mmp.MergePlanFormatError, msg=lbl):
                    mmp.parse_merge_plan_bytes(json.dumps(mut, ensure_ascii=False).encode("utf-8"))


# ---------------------------------------------------------------------------
# Group 4: Preflight, Drift, Path Protection, Cancel & Output-Set Filtering
# ---------------------------------------------------------------------------

class TestGroup4PreflightDriftPathAndOutputFilter(unittest.TestCase):
    def test_01_invalid_unknown_choices_drift_unreadable_cancel_and_retry(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            van, mod_a, mod_b = _make_section1_fixture(root, include_note=True)
            cid_theme = mm.make_resource_conflict_id("UI/Other/theme.dat")
            cid_clash = mm.make_resource_conflict_id("UI/Face/clash.png")
            plan = mm.analyze_merge(van, mod_a, mod_b)

            # Invalid choice + unknown ID
            rep_bad = mmpf.preflight_merge(
                plan, {cid_theme: "INVALID", cid_clash: mm.CHOICE_A, "unknown_id": mm.CHOICE_A}
            )
            self.assertEqual(rep_bad.status, mmpf.STATUS_UNRESOLVED)
            cats = {i.category for i in rep_bad.issues}
            self.assertIn(mmpf.CAT_INVALID_CHOICE, cats)
            self.assertIn(mmpf.CAT_UNKNOWN_CONFLICT_ID, cats)

            # Decision consumption guard: unconsumed resource conflict ID rejected
            with mock.patch("mod_merge_export._build_resource_for_export", return_value=(b"modA", False)):
                rep_uncons = mmpf.preflight_merge(
                    plan, {cid_theme: mm.CHOICE_A, cid_clash: mm.CHOICE_B}
                )
            self.assertEqual(rep_uncons.status, mmpf.STATUS_VALIDATION_FAILED)
            self.assertIn("未被消费", rep_uncons.short_error_summary)

            # Cancel preflight & export, then clean retry succeeds
            ev = threading.Event()
            ev.set()
            with self.assertRaises(mm.MergeCancelledError):
                mmpf.preflight_merge(plan, {cid_theme: mm.CHOICE_A, cid_clash: mm.CHOICE_B}, cancel_event=ev)
            out_can = root / "out_cancel"
            out_can.mkdir()
            with self.assertRaises(mm.MergeCancelledError):
                mm.export_merge(plan, {cid_theme: mm.CHOICE_A, cid_clash: mm.CHOICE_B}, out_can, cancel_event=ev)
            self.assertEqual(list(out_can.iterdir()), [])
            res_retry = mm.export_merge(plan, {cid_theme: mm.CHOICE_A, cid_clash: mm.CHOICE_B}, out_can)
            self.assertEqual(res_retry["written_count"], 3)

            # Unreadable vanilla dir distinguished from absent (`read_error` instead of `removed`)
            if os.geteuid() != 0:
                other_dir = van / "romfs" / "UI" / "Other"
                try:
                    other_dir.chmod(0o000)
                    rep_perm = mmpf.preflight_merge(
                        plan, {cid_theme: mm.CHOICE_A, cid_clash: mm.CHOICE_B}
                    )
                    self.assertEqual(rep_perm.status, mmpf.STATUS_INPUT_DRIFT)
                    theme_issues = [i for i in rep_perm.issues if i.rel_path == "UI/Other/theme.dat"]
                    self.assertTrue(theme_issues)
                    self.assertEqual(theme_issues[0].drift_kind, "read_error")
                finally:
                    other_dir.chmod(0o755)

            # Path protection: export into source Mod A refused
            with self.assertRaises(mm.MergePathError):
                mm.export_merge(plan, {cid_theme: mm.CHOICE_A, cid_clash: mm.CHOICE_B}, mod_a)

    def test_02_real_file_dir_collision_and_synthetic_base_omit_filter(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            van = root / "vanilla"
            mod_a = root / "A"
            mod_b = root / "B"
            _write_bytes(van, "romfs/GameData/Dummy.bin", b"\x00" * 16)
            # Real two-Mod file/dir collision: Mod A has UI/Other file, Mod B has UI/Other/note.txt
            _write_bytes(mod_a, "romfs/UI/Other", b"FILE_A")
            _write_bytes(mod_b, "romfs/UI/Other/note.txt", b"CHILD_B")
            plan_col = mm.analyze_merge(van, mod_a, mod_b)
            rep_col = mmpf.preflight_merge(plan_col, {})
            self.assertEqual(rep_col.status, mmpf.STATUS_VALIDATION_FAILED)
            self.assertTrue(any(i.category == mmpf.CAT_PATH_COLLISION for i in rep_col.issues))
            with self.assertRaises(mm.MergePathError):
                mm.export_merge(plan_col, {}, root / "out_col")

            # Synthetic build-layer plan: conflict file `UI/Other` (stored via non-colliding disk_rel)
            # alongside auto child `UI/Other/note.txt`:
            # - choosing A/B collides (file vs dir) and locates the conflict ID
            # - choosing BASE omits `UI/Other`, so `UI/Other/note.txt` writes cleanly without false residue error!
            syn_van = root / "syn_van"
            syn_a = root / "syn_a"
            syn_b = root / "syn_b"
            _write_bytes(syn_van, "romfs/GameData/Dummy.bin", b"\x00" * 16)
            _write_bytes(syn_van, "romfs/syn/other_base.dat", b"ORIG")
            _write_bytes(syn_a, "romfs/syn/other_a.dat", b"OTHER_A")
            _write_bytes(syn_b, "romfs/syn/other_b.dat", b"OTHER_B")
            _write_bytes(syn_b, "romfs/UI/Other/note.txt", b"CHILD_OK")

            van_d = mm.FileDigest("UI/Other", 4, _sha256_bytes(b"ORIG"), disk_rel="syn/other_base.dat")
            a_d = mm.FileDigest("UI/Other", 7, _sha256_bytes(b"OTHER_A"), disk_rel="syn/other_a.dat")
            b_d = mm.FileDigest("UI/Other", 7, _sha256_bytes(b"OTHER_B"), disk_rel="syn/other_b.dat")
            child_d = mm.FileDigest("UI/Other/note.txt", 8, _sha256_bytes(b"CHILD_OK"), disk_rel="UI/Other/note.txt")

            cid_other = mm.make_resource_conflict_id("UI/Other")
            citem = mm.MergeItem(
                item_id=cid_other,
                kind="conflict",
                rel_path="UI/Other",
                table=mm.RESOURCE_TABLE_NAME,
                group="",
                row_id="UI/Other",
                row_key="Other",
                row_display="UI/Other",
                field=mm.RESOURCE_FIELD_NAME,
                field_display=mm.RESOURCE_FIELD_DISPLAY,
                base_val=f"4 B ({van_d.sha256[:8]})",
                a_val=f"7 B ({a_d.sha256[:8]})",
                b_val=f"7 B ({b_d.sha256[:8]})",
                auto_result=None,
                status="conflict",
                status_label="待解决冲突",
                conflict_id=cid_other,
                base_absent=False,
                resource_meta={"rel_path": "UI/Other", "base_digest": van_d, "a_digest": a_d, "b_digest": b_d},
            )
            child_item = mm.MergeItem(
                item_id='["res","UI/Other/note.txt",1]',
                kind="auto",
                rel_path="UI/Other/note.txt",
                table=mm.RESOURCE_TABLE_NAME,
                group="",
                row_id="UI/Other/note.txt",
                row_key="note.txt",
                row_display="UI/Other/note.txt",
                field=mm.RESOURCE_FIELD_NAME,
                field_display=mm.RESOURCE_FIELD_DISPLAY,
                base_val="（无原版）",
                a_val="（无）",
                b_val=f"8 B ({child_d.sha256[:8]})",
                auto_result="保留 B 资源",
                status="auto_b",
                status_label="采用 B",
                base_absent=True,
                resource_meta={"rel_path": "UI/Other/note.txt", "base_digest": None, "a_digest": None, "b_digest": child_d},
            )
            syn_plan = mm.MergePlan(
                vanilla_root=syn_van,
                vanilla_gamedata=syn_van / "romfs" / "GameData",
                mod_a_raw=syn_a,
                mod_a_root=syn_a / "romfs",
                mod_b_raw=syn_b,
                mod_b_root=syn_b / "romfs",
                romfs_root=None,
                mod_a_files={"UI/Other": a_d},
                mod_b_files={"UI/Other": b_d, "UI/Other/note.txt": child_d},
                vanilla_files={},
                files={
                    "UI/Other": mm.FilePlan("UI/Other", "resource", True, True, True, "choose_resource", conflict_count=1, items=[citem]),
                    "UI/Other/note.txt": mm.FilePlan("UI/Other/note.txt", "resource", False, False, True, "copy_b", auto_count=1, items=[child_item]),
                },
                unchanged_files=[],
                items=[citem, child_item],
                conflicts={cid_other: citem},
                blockers=[],
                baseline_notices=[],
            )
            with mock.patch("mod_merge_inputs._verify_inputs_unchanged_structured", return_value=[]):
                rep_syn_a = mmpf.preflight_merge(syn_plan, {cid_other: mm.CHOICE_A})
                self.assertEqual(rep_syn_a.status, mmpf.STATUS_VALIDATION_FAILED)
                p_issues = [i for i in rep_syn_a.issues if i.category == mmpf.CAT_PATH_COLLISION]
                self.assertTrue(p_issues)
                self.assertIn(cid_other, p_issues[0].candidate_conflict_ids)

                # Selecting BASE omits UI/Other so UI/Other/note.txt succeeds and passes readback!
                rep_syn_base = mmpf.preflight_merge(syn_plan, {cid_other: mm.CHOICE_BASE})
                self.assertEqual(rep_syn_base.status, mmpf.STATUS_PASSED)
                self.assertEqual(list(rep_syn_base.rel_paths or ()), ["UI/Other/note.txt"])
                self.assertEqual(list(rep_syn_base.reverted_paths or ()), ["UI/Other"])
                out_syn = root / "out_syn_base"
                out_syn.mkdir()
                with mock.patch("mod_merge_inputs.verify_inputs_unchanged", return_value=[]):
                    res_syn = mm.export_merge(syn_plan, {cid_other: mm.CHOICE_BASE}, out_syn)
                self.assertEqual(res_syn["rel_paths"], ["UI/Other/note.txt"])
                self.assertEqual(res_syn["reverted_paths"], ["UI/Other"])
                self.assertEqual(
                    _enumerate_disk_bytes(out_syn / "romfs"),
                    {"UI/Other/note.txt": b"CHILD_OK"},
                )

            # Top-level `romfs` & Unicode NFC/NFD collisions remain blocked
            self.assertEqual(mm._detect_illegal_top_level_romfs_paths(["romfs/a.txt", "UI/romfs.txt"]), ["romfs/a.txt"])
            nfc = "UI/caf\u00e9.txt"
            nfd = "UI/cafe\u0301.txt"
            self.assertTrue(mm._detect_staged_output_path_collisions([nfc, nfd]))


# ---------------------------------------------------------------------------
# Group 5: Fault Injection & Zero-Write Preflight
# ---------------------------------------------------------------------------

class TestGroup5FaultInjectionAndZeroWritePreflight(unittest.TestCase):
    def test_01_fault_injection_and_zero_write_preflight_then_retry(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            van, mod_a, mod_b = _make_section1_fixture(root, include_note=True)
            cid_theme = mm.make_resource_conflict_id("UI/Other/theme.dat")
            cid_clash = mm.make_resource_conflict_id("UI/Face/clash.png")
            plan = mm.analyze_merge(van, mod_a, mod_b)
            ch_ab = {cid_theme: mm.CHOICE_A, cid_clash: mm.CHOICE_B}
            ch_base = {cid_theme: mm.CHOICE_BASE, cid_clash: mm.CHOICE_BASE}

            # Preflight never calls tempfile.mkdtemp or writes anything
            with mock.patch("tempfile.mkdtemp", side_effect=AssertionError("preflight must not create temp dirs")):
                rep = mmpf.preflight_merge(plan, ch_ab)
            self.assertEqual(rep.status, mmpf.STATUS_PASSED)

            # Fault 1: User chose A for theme, builder returns B bytes
            orig_build = mm._build_resource_for_export

            def _wrong_build(rel_posix, fp, pl, ch, van_idx, consumed):
                if rel_posix == "UI/Other/theme.dat":
                    consumed.add(cid_theme)
                    return b"modB", False
                return orig_build(rel_posix, fp, pl, ch, van_idx, consumed)

            out_f1 = root / "out_f1"
            out_f1.mkdir()
            with mock.patch("mod_merge_export._build_resource_for_export", side_effect=_wrong_build):
                with self.assertRaises(mm.MergeValidationError) as ctx1:
                    mm.export_merge(plan, ch_ab, out_f1)
            self.assertIn("UI/Other/theme.dat", str(ctx1.exception))
            self.assertEqual(list(out_f1.iterdir()), [])

            # Fault 2: Staged file byte tampering after write
            orig_write = mm._write_staged_blob

            def _tamper_write(dest: Path, blob: bytes) -> None:
                if dest.name == "clash.png":
                    orig_write(dest, b"TAMPR")
                else:
                    orig_write(dest, blob)

            out_f2 = root / "out_f2"
            out_f2.mkdir()
            with mock.patch("mod_merge_export._write_staged_blob", side_effect=_tamper_write):
                with self.assertRaises(mm.MergeValidationError):
                    mm.export_merge(plan, ch_ab, out_f2)
            self.assertEqual(list(out_f2.iterdir()), [])

            # Fault 3: Residual file on disk for BASE-omitted resource
            def _inject_base_residue(dest: Path, blob: bytes) -> None:
                orig_write(dest, blob)
                if dest.name == "note.txt":
                    res_p = dest.parent / "Other" / "theme.dat"
                    res_p.parent.mkdir(parents=True, exist_ok=True)
                    res_p.write_bytes(b"orig")

            out_f3 = root / "out_f3"
            out_f3.mkdir()
            with mock.patch("mod_merge_export._write_staged_blob", side_effect=_inject_base_residue):
                with self.assertRaises(mm.MergeValidationError) as ctx3:
                    mm.export_merge(plan, ch_base, out_f3)
            self.assertIn("残留", str(ctx3.exception))
            self.assertEqual(list(out_f3.iterdir()), [])

            # Fault 4: Physical manifest walk failure
            out_f4 = root / "out_f4"
            out_f4.mkdir()
            real_walk = os.walk

            def _fail_stage_walk(top, *args, **kwargs):
                if ".fefw-merge-" in str(top) and "onerror" in kwargs and kwargs["onerror"] is not None:
                    err = OSError("simulated walk error")
                    err.filename = str(top)
                    kwargs["onerror"](err)
                    return iter(())
                return real_walk(top, *args, **kwargs)

            with mock.patch("os.walk", side_effect=_fail_stage_walk):
                with self.assertRaises(mm.MergePathError):
                    mm.export_merge(plan, ch_ab, out_f4)
            self.assertEqual(list(out_f4.iterdir()), [])

            # Retry with the exact same `plan` succeeds cleanly
            res_ok = mm.export_merge(plan, ch_ab, out_f1)
            self.assertEqual(res_ok["written_count"], 3)
            self.assertEqual(
                _enumerate_disk_bytes(out_f1 / "romfs"),
                {
                    "UI/Other/theme.dat": b"modA",
                    "UI/Face/clash.png": b"IMG_B",
                    "UI/note.txt": b"note",
                },
            )


# ---------------------------------------------------------------------------
# Group 6: Real Tk GUI Smoke Test (single root window per process)
# ---------------------------------------------------------------------------

class TestGroup6TkGuiSmoke(unittest.TestCase):
    def _fail_modal(self, name: str):
        def _boom(*args, **kwargs):
            raise AssertionError(f"Unexpected modal dialog {name}: args={args} kwargs={kwargs}")
        return _boom

    def _pump(self, root: tk.Misc) -> None:
        flags = tk._tkinter.ALL_EVENTS | tk._tkinter.DONT_WAIT
        for _ in range(64):
            if not root.tk.dooneevent(flags):
                break

    def _wait_idle(self, root: tk.Misc, frame: mmui.ModMergeFrame, timeout: float = 15.0) -> None:
        deadline = time.monotonic() + timeout
        while frame._is_busy():
            if time.monotonic() > deadline:
                raise AssertionError("Timed out waiting for ModMergeFrame background worker")
            self._pump(root)
            time.sleep(0.02)
        self._pump(root)

    def test_01_gui_smoke_main_example_and_mixed_export(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root_dir = Path(td)
            van, mod_a, mod_b = _make_section1_fixture(root_dir, include_note=True)
            # Add a 0 B conflict file for explicit 0 B vs absent display verification
            _write_bytes(mod_a, "romfs/UI/zero.dat", b"")
            _write_bytes(mod_b, "romfs/UI/zero.dat", b"NONEMPTY")

            # Add a BIN field conflict when local Item.bin fixture is present for real mixed-batch GUI timing & export
            has_item = _has_real_bins("Item.bin")
            bin_cid: str | None = None
            item_key: str | None = None
            item_exp_pow: int | None = None
            if has_item:
                van_item_bytes = (VAN_GD / "Item.bin").read_bytes()
                _write_bytes(van, "romfs/GameData/Item.bin", van_item_bytes)
                van_item = gb.read_bin(van_item_bytes)
                ia = copy.deepcopy(van_item)
                ib = copy.deepcopy(van_item)
                item_key = next(r.key for r in van_item.table("アイテム").rows if r.key)
                base_pow = int(next(r for r in van_item.table("アイテム").rows if r.key == item_key).values["威力"])
                item_exp_pow = base_pow + 3
                next(r for r in ia.table("アイテム").rows if r.key == item_key).values["威力"] = item_exp_pow
                next(r for r in ib.table("アイテム").rows if r.key == item_key).values["威力"] = base_pow + 7
                _write_bytes(mod_a, "romfs/GameData/Item.bin", gb.write_bin(ia))
                _write_bytes(mod_b, "romfs/GameData/Item.bin", gb.write_bin(ib))
                bin_cid = mm.make_conflict_id("GameData/Item.bin", "アイテム", "", f"key:{item_key}", "威力")

            t0 = time.perf_counter()
            pre_plan = mm.analyze_merge(van, mod_a, mod_b)
            t_analyze_ms = (time.perf_counter() - t0) * 1000.0
            timing_choices = {
                mm.make_resource_conflict_id("UI/Other/theme.dat"): mm.CHOICE_A,
                mm.make_resource_conflict_id("UI/Face/clash.png"): mm.CHOICE_B,
                mm.make_resource_conflict_id("UI/zero.dat"): mm.CHOICE_A,
            }
            if bin_cid is not None:
                timing_choices[bin_cid] = mm.CHOICE_A
            rep_timing = mmpf.preflight_merge(pre_plan, timing_choices)
            print(
                f"\n[Phase 3I Smoke] platform={platform.platform()} mixed_bin={has_item} "
                f"analyze={t_analyze_ms:.1f}ms preflight={rep_timing.elapsed_ms:.1f}ms"
            )

            unsaved_draft = ["Item.bin（未保存草稿）"]
            tk_root = tk.Tk()
            tk_root.withdraw()
            try:
                frame = mmui.ModMergeFrame(
                    tk_root,
                    mut.THEMES["light"],
                    lambda _msg: None,
                    vanilla_dir=van,
                    active_mod_dir=None,
                    get_unsaved_parts=lambda: list(unsaved_draft),
                )
                frame.pack(fill="both", expand=True)
                frame.set_mod_a(mod_a)
                frame.set_mod_b(mod_b)

                with (
                    mock.patch("tkinter.messagebox.showinfo", return_value="ok"),
                    mock.patch("tkinter.messagebox.askokcancel", return_value=True),
                    mock.patch("tkinter.messagebox.askyesno", return_value=True),
                    mock.patch("tkinter.messagebox.showerror", side_effect=self._fail_modal("showerror")),
                ):
                    self.assertTrue(frame.start_analysis())
                    self._wait_idle(tk_root, frame)
                    self.assertIsNotNone(frame._plan)
                    self.assertEqual(frame._plan.conflict_count, 4 if has_item else 3)

                    cid_theme = mm.make_resource_conflict_id("UI/Other/theme.dat")
                    cid_clash = mm.make_resource_conflict_id("UI/Face/clash.png")
                    cid_zero = mm.make_resource_conflict_id("UI/zero.dat")

                    # Detail text shows full SHA-256, whole-file warning & 0 B vs （无原版）
                    frame.item_tree.selection_set(cid_zero)
                    frame._on_item_select()
                    det_zero = frame.detail_text.get("1.0", "end")
                    self.assertIn("普通资源 / 整个文件", det_zero)
                    self.assertIn("0 B", det_zero)
                    self.assertIn("（无原版）", det_zero)
                    self.assertIn(_sha256_bytes(b""), det_zero)
                    self.assertIn("不检查内部格式与兼容性", det_zero)

                    # Full-value dialog opens with full SHA-256
                    fwin = frame._open_full_value_dialog()
                    self.assertIsNotNone(fwin)
                    fdet = fwin._detail_text.get("1.0", "end")  # type: ignore[attr-defined]
                    self.assertIn(_sha256_bytes(b"NONEMPTY"), fdet)
                    fwin.destroy()

                    # Filter by keyword & only_conflicts; hidden conflict still blocks export
                    frame._only_conflicts_var.set(True)
                    frame._keyword_var.set("clash.png")
                    self._pump(tk_root)
                    self.assertEqual(list(frame.item_tree.get_children()), [cid_clash])
                    frame.item_tree.selection_set(cid_clash)
                    self.assertEqual(frame.apply_choice_to_selection(mm.CHOICE_BASE), 1)
                    det_clash = frame.detail_text.get("1.0", "end")
                    self.assertIn("不保留新增", det_clash)
                    self.assertEqual(str(frame._export_btn.cget("state")), "disabled")

                    # Clear filter -> verify batch operates ONLY on selected rows
                    frame._keyword_var.set("")
                    self._pump(tk_root)
                    frame.item_tree.selection_set((cid_theme, cid_zero))
                    self.assertEqual(frame.apply_choice_to_selection(mm.CHOICE_A), 2)
                    self.assertEqual(frame._choices[cid_clash], mm.CHOICE_BASE)
                    self.assertEqual(frame._choices[cid_theme], mm.CHOICE_A)
                    self.assertEqual(frame._choices[cid_zero], mm.CHOICE_A)

                    # Undo restores previous state
                    self.assertTrue(frame.undo_last_choice())
                    self.assertNotIn(cid_theme, frame._choices)
                    self.assertEqual(frame._choices[cid_clash], mm.CHOICE_BASE)

                    # Preflight & locate unresolved item, then changing choice marks report stale
                    frame.start_preflight(run_async=False, open_dialog=False)
                    self.assertIsNotNone(frame._preflight_report)
                    self.assertEqual(frame._preflight_report.status, mmpf.STATUS_UNRESOLVED)
                    loc_res = frame.locate_preflight_issue(
                        next(i for i in frame._preflight_report.issues if cid_theme in i.candidate_conflict_ids)
                    )
                    self.assertTrue(loc_res["located"])
                    self.assertEqual(loc_res["conflict_id"], cid_theme)

                    # Apply remaining choices -> old preflight report marked stale
                    frame.item_tree.selection_set(cid_theme)
                    frame.apply_choice_to_selection(mm.CHOICE_A)
                    self.assertTrue(frame._preflight_stale)
                    # Reset file filter introduced by locate_preflight_issue so all conflicts are visible
                    frame.restore_saved_filters()
                    self._pump(tk_root)
                    frame.item_tree.selection_set(cid_zero)
                    frame.apply_choice_to_selection(mm.CHOICE_B)
                    expected_choices = {cid_theme: mm.CHOICE_A, cid_clash: mm.CHOICE_BASE, cid_zero: mm.CHOICE_B}
                    if bin_cid is not None:
                        frame.item_tree.selection_set(bin_cid)
                        frame.apply_choice_to_selection(mm.CHOICE_A)
                        expected_choices[bin_cid] = mm.CHOICE_A

                    # Save & reload plan via UI (mock direction confirmation dialog explicitly)
                    plan_file = root_dir / "ui_plan.json"
                    self.assertTrue(frame.save_merge_plan(plan_path=plan_file))
                    self.assertTrue(
                        frame.load_merge_plan(
                            plan_path=plan_file,
                            run_async=False,
                            direction_confirm_cb=lambda _ld, _fp, dr: dr.auto_direction,
                        )
                    )
                    self.assertEqual(frame._choices, expected_choices)

                    # Export & verify real disk readback (mixed plain resources + BIN field)
                    out_ui = root_dir / "out_ui"
                    out_ui.mkdir()
                    self.assertTrue(frame.export_merged_romfs(out_ui, run_async=False))
                    disk_ui = _enumerate_disk_bytes(out_ui / "romfs")
                    self.assertEqual(disk_ui["UI/Other/theme.dat"], b"modA")
                    self.assertEqual(disk_ui["UI/note.txt"], b"note")
                    self.assertEqual(disk_ui["UI/zero.dat"], b"NONEMPTY")
                    self.assertNotIn("UI/Face/clash.png", disk_ui)
                    if has_item and item_key is not None and item_exp_pow is not None:
                        out_ibf = gb.read_bin(disk_ui["GameData/Item.bin"])
                        self.assertEqual(
                            int(next(r for r in out_ibf.table("アイテム").rows if r.key == item_key).values["威力"]),
                            item_exp_pow,
                        )
                    # Unsaved editor draft untouched
                    self.assertEqual(unsaved_draft, ["Item.bin（未保存草稿）"])
                frame.destroy()
            finally:
                tk_root.destroy()


class TestCodexReviewRound1Regressions(unittest.TestCase):
    """Targeted regression tests for Codex Review Round 1 findings (P1-01, P1-02, P2-01)."""

    def test_r1_p1_01_reuse_scan_digest_prevents_toctou_misclassification_and_plan_mismatch(self) -> None:
        for transient_payload in (b"bb", b"cc"):
            with self.subTest(transient=transient_payload):
                with tempfile.TemporaryDirectory() as td:
                    root = Path(td)
                    van = root / "van"
                    mod_a = root / "A"
                    mod_b = root / "B"
                    _write_bytes(van, "romfs/GameData/Dummy.bin", b"\x00" * 16)
                    pa = _write_bytes(mod_a, "romfs/UI/res.bin", b"aa")
                    _write_bytes(mod_b, "romfs/UI/res.bin", b"bb")

                    orig_read = Path.read_bytes
                    calls = {"n": 0}

                    def _fake_read(self: Path) -> bytes:
                        if self == pa:
                            calls["n"] += 1
                            if calls["n"] == 2:
                                return transient_payload
                        return orig_read(self)

                    with mock.patch.object(Path, "read_bytes", _fake_read):
                        plan = mm.analyze_merge(van, mod_a, mod_b)

                    self.assertEqual(calls["n"], 1)
                    self.assertEqual(
                        (plan.auto_count, plan.conflict_count, plan.blocker_count),
                        (0, 1, 0),
                    )
                    fp = plan.files["UI/res.bin"]
                    self.assertEqual(fp.strategy, "choose_resource")
                    cid = mm.make_resource_conflict_id("UI/res.bin")
                    citem = plan.conflicts[cid]
                    self.assertEqual(citem.resource_meta["a_digest"].sha256, _sha256_bytes(b"aa"))
                    self.assertEqual(citem.resource_meta["b_digest"].sha256, _sha256_bytes(b"bb"))
                    self.assertEqual(
                        citem.resource_meta["a_digest"].sha256,
                        plan.mod_a_files["UI/res.bin"].sha256,
                    )

                    plan_path = root / "plan.json"
                    mmp.save_merge_plan_file(plan, {cid: mm.CHOICE_A}, plan_path)
                    _ld, _p2, rep = mmp.load_and_analyze_merge_plan(plan_path, van, mod_a, mod_b)
                    self.assertEqual(rep.restored_count, 1)
                    self.assertEqual(rep.restored_choices, {cid: mm.CHOICE_A})

    def test_r1_p1_02_auto_resource_never_silently_omitted_on_vanilla_drift_or_builder_bug(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            van = root / "van"
            mod_a = root / "A"
            mod_b = root / "B"
            _write_bytes(van, "romfs/GameData/Dummy.bin", b"\x00" * 16)
            pv = _write_bytes(van, "romfs/UI/auto.bin", b"vv")
            _write_bytes(mod_a, "romfs/UI/auto.bin", b"aa")
            _write_bytes(mod_b, "romfs/UI/other.bin", b"oo")

            plan = mm.analyze_merge(van, mod_a, mod_b)
            self.assertEqual(plan.files["UI/auto.bin"].strategy, "copy_a")

            # Fault 1: vanilla transiently flips to `aa` during export build (after verify_inputs_unchanged)
            orig_read = Path.read_bytes
            v_calls = {"n": 0}

            def _fake_van_read(self: Path) -> bytes:
                if self == pv:
                    v_calls["n"] += 1
                    if v_calls["n"] == 2:
                        return b"aa"
                return orig_read(self)

            out1 = root / "out1"
            out1.mkdir()
            with mock.patch.object(Path, "read_bytes", _fake_van_read):
                with self.assertRaises(mm.MergeStaleInputError):
                    mm.export_merge(plan, {}, out1)
            self.assertEqual(list(out1.iterdir()), [])

            # Fault 2: auto-copy builder wrongly returns (None, True)
            orig_build = mm._build_resource_for_export

            def _bad_build(rel_posix, fp, pl, ch, van_idx, consumed):
                if rel_posix == "UI/auto.bin":
                    return None, True
                return orig_build(rel_posix, fp, pl, ch, van_idx, consumed)

            out2 = root / "out2"
            out2.mkdir()
            with mock.patch("mod_merge_export._build_resource_for_export", side_effect=_bad_build):
                with self.assertRaises(mm.MergeValidationError) as ctx2:
                    mm.export_merge(plan, {}, out2)
            self.assertIn("UI/auto.bin", str(ctx2.exception))
            self.assertEqual(list(out2.iterdir()), [])

            # Clean retry with the exact same `plan` succeeds and preserves both files
            res_ok = mm.export_merge(plan, {}, out1)
            self.assertEqual(res_ok["rel_paths"], ["UI/auto.bin", "UI/other.bin"])
            self.assertEqual(
                _enumerate_disk_bytes(out1 / "romfs"),
                {"UI/auto.bin": b"aa", "UI/other.bin": b"oo"},
            )

    def test_r1_p2_01_control_char_and_overlong_paths_become_file_blockers_preserving_other_files(self) -> None:
        long_rel = "UI/" + "/".join(["d" * 60 for _ in range(9)]) + "/file.bin"
        self.assertGreater(len(long_rel), mmp.MAX_REL_PATH_LEN)

        cases = [
            ("control_char", "UI/bad\x01name.bin"),
            ("overlong_path", long_rel),
        ]
        for label, bad_rel in cases:
            with self.subTest(case=label):
                with tempfile.TemporaryDirectory() as td:
                    root = Path(td)
                    van = root / "van"
                    mod_a = root / "A"
                    mod_b = root / "B"
                    _write_bytes(van, "romfs/GameData/Dummy.bin", b"\x00" * 16)
                    _write_bytes(mod_a, "romfs/UI/good.txt", b"okA")
                    _write_bytes(mod_b, "romfs/UI/good.txt", b"okB")
                    _write_bytes(mod_a, f"romfs/{bad_rel}", b"a")
                    _write_bytes(mod_b, f"romfs/{bad_rel}", b"b")

                    plan = mm.analyze_merge(van, mod_a, mod_b)
                    good_cid = mm.make_resource_conflict_id("UI/good.txt")
                    self.assertIn(good_cid, plan.conflicts)
                    self.assertEqual(plan.files["UI/good.txt"].strategy, "choose_resource")
                    self.assertEqual(plan.files["UI/good.txt"].conflict_count, 1)

                    bad_fp = plan.files[bad_rel]
                    self.assertEqual(bad_fp.category, "resource")
                    self.assertEqual(bad_fp.strategy, "blocked")
                    self.assertEqual(bad_fp.blocker_count, 1)
                    self.assertEqual(bad_fp.conflict_count, 0)
                    self.assertNotIn(mm.make_resource_conflict_id(bad_rel), plan.conflicts)

                    rep = mmpf.preflight_merge(plan, {good_cid: mm.CHOICE_A})
                    self.assertEqual(rep.status, mmpf.STATUS_BLOCKED)
                    with self.assertRaises(mm.MergeBlockedError):
                        mm.export_merge(plan, {good_cid: mm.CHOICE_A}, root / "out_blk")

                # Security limits in mod_merge_plan MUST remain strictly enforced
                d_a = mm.FileDigest(bad_rel, 1, _sha256_bytes(b"a"), disk_rel=bad_rel)
                d_b = mm.FileDigest(bad_rel, 1, _sha256_bytes(b"b"), disk_rel=bad_rel)
                with self.assertRaises(mmp.MergePlanFormatError):
                    mmp.compute_resource_semantic_fp(bad_rel, base_digest=None, a_digest=d_a, b_digest=d_b)


if __name__ == "__main__":
    unittest.main()
