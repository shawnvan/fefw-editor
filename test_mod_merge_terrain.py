"""test_mod_merge_terrain.py - End-to-end tests for Phase 3B coordinate-level Terrain three-way merge."""
from __future__ import annotations

import copy
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
import time
import tkinter as tk
import unittest
from unittest import mock

import gamedata_bin as gb
import map_config as mc
import mod_merge as mm
import mod_merge_msbt as mmm
import mod_merge_terrain as mmt
import mod_session_base as msb
import mod_viewer as mv
import msbt

REPO_ROOT = Path(__file__).resolve().parent


def _has_terrain_fixtures() -> bool:
    return (
        (REPO_ROOT / "GameData" / "Terrains" / "Tr005.txt").is_file()
        and (REPO_ROOT / "GameData" / "Terrains" / "Tr004.txt").is_file()
        and (REPO_ROOT / "GameData" / "Terrains" / "Tr002x.txt").is_file()
        and (REPO_ROOT / "GameData" / "Terrain.bin").is_file()
        and (REPO_ROOT / "GameData" / "BattleField.bin").is_file()
        and (REPO_ROOT / "CNzh" / "Terrain.msbt.zst").is_file()
    )


def _snapshot_dir_digests(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not root.exists():
        return out
    for p in sorted(root.rglob("*")):
        if p.is_file():
            out[p.relative_to(root).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def _write_bytes(root: Path, rel: str, data: bytes) -> Path:
    dest = root / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    return dest


def _write_json(root: Path, rel: str, obj: dict, *, indent: int | None = 4) -> Path:
    raw = json.dumps(obj, ensure_ascii=False, indent=indent).encode("utf-8")
    return _write_bytes(root, rel, raw)


def _make_custom_vanilla(
    van_dir: Path,
    *,
    terrains: tuple[str, ...] = ("Tr005.txt",),
    bins: tuple[str, ...] = ("Job.bin", "Item.bin", "Skill.bin", "Person.bin", "Terrain.bin", "BattleField.bin"),
    cn_msgs: tuple[str, ...] = ("Terrain.msbt.zst", "Job.msbt.zst", "BattleTitle.msbt.zst"),
    include_dispos: tuple[str, ...] = (),
) -> Path:
    (van_dir / "GameData" / "Terrains").mkdir(parents=True, exist_ok=True)
    for fn in bins:
        src = REPO_ROOT / "GameData" / fn
        if src.is_file():
            shutil.copy2(src, van_dir / "GameData" / fn)
    for tn in terrains:
        src = REPO_ROOT / "GameData" / "Terrains" / tn
        if src.is_file():
            shutil.copy2(src, van_dir / "GameData" / "Terrains" / tn)
    if include_dispos:
        (van_dir / "GameData" / "Dispos").mkdir(parents=True, exist_ok=True)
        for dn in include_dispos:
            src = REPO_ROOT / "GameData" / "Dispos" / dn
            if src.is_file():
                shutil.copy2(src, van_dir / "GameData" / "Dispos" / dn)
    if cn_msgs:
        (van_dir / "Msg" / "CNzh").mkdir(parents=True, exist_ok=True)
        for fn in cn_msgs:
            src = REPO_ROOT / "CNzh" / fn
            if src.is_file():
                shutil.copy2(src, van_dir / "Msg" / "CNzh" / fn)
    return van_dir


def _set_submap_record(obj: dict, sm_name: str, layer: str, x: int, z: int, tid: str, **extra) -> None:
    sm = next(s for s in obj["submaps"] if s["name"] == sm_name)
    recs = sm[layer]
    new_rec = {"tid": tid, "x": x, "z": z, **extra}
    for i, r in enumerate(recs):
        if r["x"] == x and r["z"] == z:
            recs[i] = new_rec
            return
    recs.append(new_rec)


def _remove_submap_record(obj: dict, sm_name: str, layer: str, x: int, z: int) -> None:
    sm = next(s for s in obj["submaps"] if s["name"] == sm_name)
    sm[layer] = [r for r in sm[layer] if not (r["x"] == x and r["z"] == z)]


def _make_compact_terrain(width: int = 6, height: int = 4, fill: str = "TID_平地") -> dict:
    return {
        "width": width,
        "height": height,
        "unders": [fill] * (width * height),
        "uppers": [""] * (width * height),
        "submaps": [
            {
                "name": "SUB_A",
                "offsetX": 0,
                "offsetZ": 0,
                "sizeX": width,
                "sizeZ": height,
                "unders": [],
                "uppers": [],
            }
        ],
    }


def _swap_choices(choices: dict[str, str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for k, v in choices.items():
        if v == mm.CHOICE_A:
            out[k] = mm.CHOICE_B
        elif v == mm.CHOICE_B:
            out[k] = mm.CHOICE_A
        else:
            out[k] = v
    return out


class TerrainMergeEngineTests(unittest.TestCase):
    def setUp(self) -> None:
        if not _has_terrain_fixtures():
            self.skipTest("Local vanilla GameData/Terrains or Terrain.bin/MSBT fixtures missing")

    def test_01_section1_acceptance_swap_resave_revert_and_mixed_batch_immutability(self) -> None:
        """GOAL §1 main example, MapConfigSession readback, A/B swap, re-save, full revert omission, mixed batch."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            # Determine dispos file for SC11_07 so MapConfigSession.stage_by_id("SC11_07") finds it
            bf_van = gb.read_bin(REPO_ROOT / "GameData" / "BattleField.bin")
            sc11_row = next(r for r in bf_van.table("戦場").rows if r.key == "SC11_07")
            sc11_dispos = f"{sc11_row.values['配置名']}.bin"

            van_dir = _make_custom_vanilla(
                t / "vanilla",
                terrains=("Tr005.txt",),
                include_dispos=(sc11_dispos,),
            )
            rel_tr = "GameData/Terrains/Tr005.txt"
            rel_bin = "GameData/Job.bin"
            rel_msbt = "Msg/CNzh/Job.msbt.zst"
            rel_asset = "UI/custom_icon.bin"

            van_tr = json.loads((van_dir / rel_tr).read_text(encoding="utf-8"))
            self.assertEqual(van_tr["unders"][14 * 32 + 5], "TID_平地")
            self.assertEqual(van_tr["unders"][14 * 32 + 6], "TID_平地")
            orig_sc11 = next(s for s in van_tr["submaps"] if s["name"] == "SC11_07")
            self.assertEqual(len(orig_sc11["uppers"]), 6)
            orig_uppers_copy = copy.deepcopy(orig_sc11["uppers"])

            mod_a = t / "mod_a" / "romfs"
            mod_b = t / "mod_b" / "romfs"

            tr_a = copy.deepcopy(van_tr)
            tr_a["unders"][14 * 32 + 5] = "TID_森"
            _set_submap_record(tr_a, "SC11_07", "unders", 2, 15, "TID_宝箱_左")
            # Also test case-insensitive disk path on Mod A
            _write_json(mod_a, "gamedata/terrains/tr005.txt", tr_a)

            tr_b = copy.deepcopy(van_tr)
            _set_submap_record(tr_b, "SC11_07", "unders", 6, 14, "TID_宝箱_上")
            _set_submap_record(tr_b, "SC11_07", "unders", 2, 15, "TID_宝箱_下")
            _write_json(mod_b, rel_tr, tr_b)

            # Snapshot before analysis
            snap_van_before = _snapshot_dir_digests(van_dir)
            snap_a_before = _snapshot_dir_digests(mod_a)
            snap_b_before = _snapshot_dir_digests(mod_b)

            plan = mm.analyze_merge(van_dir, t / "mod_a", t / "mod_b")
            self.assertEqual(plan.auto_count, 2)
            self.assertEqual(plan.conflict_count, 1)
            self.assertEqual(plan.blocker_count, 0)
            self.assertIn(rel_tr, plan.files)
            self.assertEqual(plan.files[rel_tr].category, "terrain")

            # Verify display labels & sorting: Base (5,14) -> SC11_07 (6,14) -> SC11_07 (2,15)
            items = plan.files[rel_tr].items
            self.assertEqual([(it.table, it.group, it.row_display, it.field_display) for it in items], [
                ("地形", "基础图", "(5,14)", "下层 (unders)"),
                ("地形", "子地图 SC11_07", "(6,14)", "下层 (unders)"),
                ("地形", "子地图 SC11_07", "(2,15)", "下层 (unders)"),
            ])
            # Verify Chinese names + raw TID preserved (4 chests distinguishable!)
            cid = mm.make_conflict_id(rel_tr, "Terrain", "sub:SC11_07", "cell:2,15", "unders")
            self.assertIn(cid, plan.conflicts)
            citem = plan.conflicts[cid]
            self.assertEqual(citem.base_val, "宝箱 (TID_宝箱_右)")
            self.assertEqual(citem.a_val, "宝箱 (TID_宝箱_左)")
            self.assertEqual(citem.b_val, "宝箱 (TID_宝箱_下)")
            self.assertEqual(items[0].base_val, "地面 (TID_平地)")
            self.assertEqual(items[0].a_val, "森林 (TID_森)")
            self.assertEqual(items[1].base_val, mmt.TERRAIN_NO_OVERRIDE_DISPLAY)
            self.assertEqual(items[1].b_val, "宝箱 (TID_宝箱_上)")

            # Export 1: choose B
            out_b = t / "out_b"
            out_b.mkdir()
            res_b = mm.export_merge(plan, {cid: mm.CHOICE_B}, out_b)
            self.assertIn(rel_tr, res_b["rel_paths"])
            self.assertEqual(res_b["reverted_paths"], [])

            rb_b = json.loads((out_b / "romfs" / rel_tr).read_text(encoding="utf-8"))
            self.assertEqual(rb_b["unders"][14 * 32 + 5], "TID_森")
            self.assertEqual(rb_b["unders"][14 * 32 + 6], "TID_平地")
            sm_b = next(s for s in rb_b["submaps"] if s["name"] == "SC11_07")
            sm_b_unders = {(r["x"], r["z"]): r["tid"] for r in sm_b["unders"]}
            self.assertEqual(sm_b_unders[(6, 14)], "TID_宝箱_上")
            self.assertEqual(sm_b_unders[(2, 15)], "TID_宝箱_下")
            self.assertEqual(sm_b["uppers"], orig_uppers_copy)

            # Export 2 (re-save): choose BASE ("恢复原版") -> ONLY (2,15) reverts to TID_宝箱_右
            out_base = t / "out_base"
            out_base.mkdir()
            res_base = mm.export_merge(plan, {cid: mm.CHOICE_BASE}, out_base)
            self.assertIn(rel_tr, res_base["rel_paths"])

            rb_base = json.loads((out_base / "romfs" / rel_tr).read_text(encoding="utf-8"))
            self.assertEqual(rb_base["unders"][14 * 32 + 5], "TID_森")
            self.assertEqual(rb_base["unders"][14 * 32 + 6], "TID_平地")
            sm_base = next(s for s in rb_base["submaps"] if s["name"] == "SC11_07")
            sm_base_unders = {(r["x"], r["z"]): r["tid"] for r in sm_base["unders"]}
            self.assertEqual(sm_base_unders[(6, 14)], "TID_宝箱_上")
            self.assertEqual(sm_base_unders[(2, 15)], "TID_宝箱_右")
            self.assertEqual(sm_base["uppers"], orig_uppers_copy)

            # Verify BOTH outputs with fresh MapConfigSession
            for out_dir, exp_chest_2_15 in ((out_b, "TID_宝箱_下"), (out_base, "TID_宝箱_右")):
                sess = mc.MapConfigSession(van_dir, out_dir / "romfs")
                stage = sess.stage_by_id("SC11_07")
                self.assertIsNotNone(stage)
                assert stage is not None
                grid = sess.stage_terrain_grid(stage)
                self.assertIsNotNone(grid)
                assert grid is not None
                self.assertEqual(grid["unders"][14][5], "TID_森")
                self.assertEqual(grid["unders"][14][6], "TID_宝箱_上")
                self.assertEqual(grid["unders"][15][2], exp_chest_2_15)
                sub_chests, _base_chests = sess.stage_chests(stage)
                chest_map = {(c["x"], c["z"]): c["tid"] for c in sub_chests}
                self.assertEqual(chest_map[(6, 14)], "TID_宝箱_上")
                self.assertEqual(chest_map[(2, 15)], exp_chest_2_15)

            # A/B swap & equivalent choices -> identical auto counts, conflict IDs, and semantic output!
            plan_swap = mm.analyze_merge(van_dir, t / "mod_b", t / "mod_a")
            self.assertEqual(plan_swap.auto_count, 2)
            self.assertEqual(plan_swap.conflict_count, 1)
            self.assertEqual(plan_swap.blocker_count, 0)
            self.assertEqual(set(plan_swap.conflicts), set(plan.conflicts))

            out_b_swap = t / "out_b_swap"
            out_b_swap.mkdir()
            mm.export_merge(plan_swap, _swap_choices({cid: mm.CHOICE_B}), out_b_swap)
            p1 = mmt.parse_terrain_strict((out_b / "romfs" / rel_tr).read_bytes(), rel_path=rel_tr, side_label="1")
            p2 = mmt.parse_terrain_strict((out_b_swap / "romfs" / rel_tr).read_bytes(), rel_path=rel_tr, side_label="2")
            self.assertTrue(mmt._docs_semantically_equal(p1, p2))

            # Mixed batch: add BIN + MSBT + plain asset alongside terrain
            van_job = gb.read_bin(van_dir / rel_bin)
            ja = copy.deepcopy(van_job)
            jb = copy.deepcopy(van_job)
            ja.table("兵種").rows[0].values["移動"] = int(van_job.table("兵種").rows[0].values["移動"]) + 1
            jb.table("兵種").rows[1].values["移動"] = int(van_job.table("兵種").rows[1].values["移動"]) + 1
            _write_bytes(mod_a, rel_bin, gb.write_bin(ja))
            _write_bytes(mod_b, rel_bin, gb.write_bin(jb))

            van_msbt = msbt.load_doc_bytes((van_dir / rel_msbt).read_bytes(), compressed=True)
            lbl0 = sorted(van_msbt.labels)[0]
            ma_doc = copy.deepcopy(van_msbt)
            ma_doc.txt_entries[ma_doc.labels[lbl0]] = "合并测试职业".encode("utf-8") + b"\x00"
            _write_bytes(mod_a, rel_msbt, msb.compress_msbt_doc(ma_doc))
            _write_bytes(mod_b, rel_asset, b"\x89PNG_DUMMY_ASSET")

            snap_a_mix = _snapshot_dir_digests(mod_a)
            snap_b_mix = _snapshot_dir_digests(mod_b)

            plan_mix = mm.analyze_merge(van_dir, t / "mod_a", t / "mod_b")
            self.assertEqual(plan_mix.blocker_count, 0)
            self.assertEqual(plan_mix.conflict_count, 1)
            out_mix = t / "out_mix"
            out_mix.mkdir()
            res_mix = mm.export_merge(plan_mix, {cid: mm.CHOICE_B}, out_mix)
            for rp in (rel_tr, rel_bin, rel_msbt, rel_asset):
                self.assertIn(rp, res_mix["rel_paths"])
                self.assertTrue((out_mix / "romfs" / rp).is_file())
            self.assertEqual(_snapshot_dir_digests(van_dir), snap_van_before)
            self.assertEqual(_snapshot_dir_digests(mod_a), snap_a_mix)
            self.assertEqual(_snapshot_dir_digests(mod_b), snap_b_mix)

            # Full revert to vanilla -> terrain omitted & recorded in reverted_paths
            mod_a_rev = t / "mod_a_rev" / "romfs"
            mod_b_rev = t / "mod_b_rev" / "romfs"
            tr_ra = copy.deepcopy(van_tr)
            tr_rb = copy.deepcopy(van_tr)
            _set_submap_record(tr_ra, "SC11_07", "unders", 2, 15, "TID_宝箱_左")
            _set_submap_record(tr_rb, "SC11_07", "unders", 2, 15, "TID_宝箱_下")
            _write_json(mod_a_rev, rel_tr, tr_ra)
            _write_json(mod_b_rev, rel_tr, tr_rb)

            plan_rev = mm.analyze_merge(van_dir, t / "mod_a_rev", t / "mod_b_rev")
            self.assertEqual(plan_rev.auto_count, 0)
            self.assertEqual(plan_rev.conflict_count, 1)
            out_rev = t / "out_rev"
            out_rev.mkdir()
            res_rev = mm.export_merge(plan_rev, {cid: mm.CHOICE_BASE}, out_rev)
            self.assertEqual(res_rev["reverted_paths"], [rel_tr])
            self.assertFalse((out_rev / "romfs" / rel_tr).exists())

            # Check initial snapshot immutability for original vanilla
            self.assertEqual(_snapshot_dir_digests(van_dir), snap_van_before)
            self.assertTrue(snap_a_before and snap_b_before)

    def test_02_vanilla_scan_tr004_stride_compact_and_out_of_view_slots(self) -> None:
        """Scan all 54 vanilla terrains; verify Tr004 stride=32 indices 66/594 vs 44/396; compact layout; out-of-view slots."""
        terr_files = sorted((REPO_ROOT / "GameData" / "Terrains").glob("*.txt"))
        self.assertGreaterEqual(len(terr_files), 54)
        parsed_count = 0
        width_lt_32 = 0
        total_submaps = 0
        out_of_sub_rect = 0
        out_of_view_nonempty = 0
        for p in terr_files:
            doc = mmt.parse_terrain_strict(
                p.read_bytes(),
                rel_path=f"GameData/Terrains/{p.name}",
                side_label="原版全量扫描",
            )
            parsed_count += 1
            if doc.width < 32:
                width_lt_32 += 1
            for layer in ("unders", "uppers"):
                arr = doc.layer_array(layer)
                for idx, tid in enumerate(arr):
                    if tid and not mmt._is_visible_index(idx, doc.width, doc.height, doc.stride):
                        out_of_view_nonempty += 1
            for sm in doc.submaps.values():
                total_submaps += 1
                for layer in ("unders", "uppers"):
                    for (rx, rz) in sm.layer_map(layer):
                        if not (sm.offset_x <= rx < sm.offset_x + sm.size_x and sm.offset_z <= rz < sm.offset_z + sm.size_z):
                            out_of_sub_rect += 1
        self.assertEqual(parsed_count, len(terr_files))
        self.assertEqual(width_lt_32, 28)
        self.assertEqual(total_submaps, 186)
        self.assertEqual(out_of_sub_rect, 91)
        self.assertGreater(out_of_view_nonempty, 0)

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            van_dir = _make_custom_vanilla(t / "vanilla", terrains=("Tr004.txt", "Tr009.txt"))
            rel_tr4 = "GameData/Terrains/Tr004.txt"
            van_tr4 = json.loads((van_dir / rel_tr4).read_text(encoding="utf-8"))
            self.assertEqual(van_tr4["width"], 21)
            self.assertEqual(van_tr4["height"], 21)
            self.assertEqual(len(van_tr4["unders"]), 1024)
            self.assertEqual(van_tr4["unders"][66], "TID_宝箱_下")
            self.assertEqual(van_tr4["unders"][594], "TID_宝箱_上")
            orig_44 = van_tr4["unders"][44]
            orig_396 = van_tr4["unders"][396]

            # Modify (2,2) [idx 66] in A, (18,18) [idx 594] in B, plus out-of-view slot #21 (conflict) & #22 (auto A)
            tr4_a = copy.deepcopy(van_tr4)
            tr4_b = copy.deepcopy(van_tr4)
            tr4_a["unders"][66] = "TID_宝箱_左"
            tr4_a["unders"][21] = "TID_壁"
            tr4_a["unders"][22] = "TID_森"
            tr4_b["unders"][594] = "TID_宝箱_右"
            tr4_b["unders"][21] = "TID_山"

            mod_a = t / "mod_a" / "romfs"
            mod_b = t / "mod_b" / "romfs"
            _write_json(mod_a, rel_tr4, tr4_a)
            _write_json(mod_b, rel_tr4, tr4_b)

            # Also verify compact layout (6x4 = 24 slots, stride=6)
            rel_cmp = "GameData/Terrains/CompactTest.txt"
            van_cmp = _make_compact_terrain(6, 4)
            _write_json(van_dir, rel_cmp, van_cmp)
            cmp_a = copy.deepcopy(van_cmp)
            cmp_b = copy.deepcopy(van_cmp)
            cmp_a["unders"][2 * 6 + 3] = "TID_森"  # (3,2)
            cmp_b["uppers"][1 * 6 + 4] = "TID_壁"  # (4,1)
            _write_json(mod_a, rel_cmp, cmp_a)
            _write_json(mod_b, rel_cmp, cmp_b)

            # Also verify Tr009 untouched non-empty out-of-view slots stay preserved when a visible cell changes
            rel_tr9 = "GameData/Terrains/Tr009.txt"
            van_tr9 = json.loads((van_dir / rel_tr9).read_text(encoding="utf-8"))
            self.assertEqual(van_tr9["unders"][20], "TID_平地")  # out-of-view non-empty
            tr9_a = copy.deepcopy(van_tr9)
            tr9_a["unders"][0] = "TID_森"
            _write_json(mod_a, rel_tr9, tr9_a)

            plan = mm.analyze_merge(van_dir, t / "mod_a", t / "mod_b")
            self.assertEqual(plan.blocker_count, 0)
            cid_slot21 = mm.make_conflict_id(rel_tr4, "Terrain", "base", "slot:21", "unders")
            self.assertIn(cid_slot21, plan.conflicts)
            self.assertEqual(plan.conflicts[cid_slot21].row_display, "显示区外槽位 #21")
            # Visible items for Tr004 must show (2,2) and (18,18)
            tr4_rows = [it.row_display for it in plan.files[rel_tr4].items]
            self.assertIn("(2,2)", tr4_rows)
            self.assertIn("(18,18)", tr4_rows)
            self.assertIn("显示区外槽位 #21", tr4_rows)
            self.assertIn("显示区外槽位 #22", tr4_rows)

            out_dir = t / "out"
            out_dir.mkdir()
            mm.export_merge(plan, {cid_slot21: mm.CHOICE_B}, out_dir)

            rb4 = json.loads((out_dir / "romfs" / rel_tr4).read_text(encoding="utf-8"))
            self.assertEqual(len(rb4["unders"]), 1024)
            self.assertEqual(rb4["unders"][66], "TID_宝箱_左")
            self.assertEqual(rb4["unders"][594], "TID_宝箱_右")
            self.assertEqual(rb4["unders"][21], "TID_山")
            self.assertEqual(rb4["unders"][22], "TID_森")
            self.assertEqual(rb4["unders"][44], orig_44)
            self.assertEqual(rb4["unders"][396], orig_396)
            for idx in range(1024):
                if idx not in (21, 22, 66, 594):
                    self.assertEqual(rb4["unders"][idx], van_tr4["unders"][idx])

            rb_cmp = json.loads((out_dir / "romfs" / rel_cmp).read_text(encoding="utf-8"))
            self.assertEqual(len(rb_cmp["unders"]), 24)
            self.assertEqual(rb_cmp["unders"][2 * 6 + 3], "TID_森")
            self.assertEqual(rb_cmp["uppers"][1 * 6 + 4], "TID_壁")

            rb9 = json.loads((out_dir / "romfs" / rel_tr9).read_text(encoding="utf-8"))
            self.assertEqual(rb9["unders"][0], "TID_森")
            self.assertEqual(rb9["unders"][20], "TID_平地")

    def test_03_cross_scope_layer_independence_base_overlay_tr002x_empty_and_nashi(self) -> None:
        """Same coords across files/submaps/layers independent; base edit + override removal; Tr002x out-of-rect; '' vs TID_無し vs absent."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            van_dir = _make_custom_vanilla(t / "vanilla", terrains=("Tr002x.txt", "Tr005.txt"))
            rel_2x = "GameData/Terrains/Tr002x.txt"
            rel_5 = "GameData/Terrains/Tr005.txt"
            van_2x = json.loads((van_dir / rel_2x).read_text(encoding="utf-8"))
            van_5 = json.loads((van_dir / rel_5).read_text(encoding="utf-8"))

            mod_a = t / "mod_a" / "romfs"
            mod_b = t / "mod_b" / "romfs"

            # On Tr002x:
            # 1) SC00_00 unders (12,3) is outside SC00_00 rect (offsetX=13) but valid in 32x32 -> conflict!
            # 2) Same coord (12,3) on SC00_00 uppers -> independent conflict!
            # 3) Same coord (12,3) on another submap (second submap) unders -> independent conflict!
            # 4) Base unders (5,5) changed by A to TID_森, while SC00_00 unders (5,5) existed in vanilla? Let's use an existing SC00_00 coord!
            sc0 = next(s for s in van_2x["submaps"] if s["name"] == "SC00_00")
            other_sm_name = next(s["name"] for s in van_2x["submaps"] if s["name"] != "SC00_00")
            # Find another existing SC00_00 under coord besides (12,3)
            ex_rec = next(r for r in sc0["unders"] if (r["x"], r["z"]) != (12, 3))
            ex_x, ex_z = ex_rec["x"], ex_rec["z"]

            tr2x_a = copy.deepcopy(van_2x)
            tr2x_b = copy.deepcopy(van_2x)

            # Conflict 1: SC00_00 unders (12,3)
            _set_submap_record(tr2x_a, "SC00_00", "unders", 12, 3, "TID_森")
            _set_submap_record(tr2x_b, "SC00_00", "unders", 12, 3, "TID_壁")
            # Conflict 2: SC00_00 uppers (12,3)
            _set_submap_record(tr2x_a, "SC00_00", "uppers", 12, 3, "")
            _set_submap_record(tr2x_b, "SC00_00", "uppers", 12, 3, "TID_無し")
            # Conflict 3: other submap unders (12,3)
            _set_submap_record(tr2x_a, other_sm_name, "unders", 12, 3, "TID_宝箱_上")
            _set_submap_record(tr2x_b, other_sm_name, "unders", 12, 3, "TID_宝箱_下")
            # Base change + submap override removal at (ex_x, ex_z): A changes base to TID_森, B removes SC00_00 override
            tr2x_a["unders"][ex_z * 32 + ex_x] = "TID_森"
            _remove_submap_record(tr2x_b, "SC00_00", "unders", ex_x, ex_z)
            # Explicit override matching base TID (must NOT be dropped as absent!)
            same_base_tid = van_2x["unders"][0 * 32 + 0]
            _set_submap_record(tr2x_a, "SC00_00", "unders", 0, 0, same_base_tid)

            # On Tr005: same coord (12,3) on base unders -> independent conflict across files!
            tr5_a = copy.deepcopy(van_5)
            tr5_b = copy.deepcopy(van_5)
            tr5_a["unders"][3 * 32 + 12] = ""
            tr5_b["unders"][3 * 32 + 12] = "TID_無し"

            _write_json(mod_a, rel_2x, tr2x_a)
            _write_json(mod_b, rel_2x, tr2x_b)
            _write_json(mod_a, rel_5, tr5_a)
            _write_json(mod_b, rel_5, tr5_b)

            plan = mm.analyze_merge(van_dir, t / "mod_a", t / "mod_b")
            self.assertEqual(plan.blocker_count, 0)

            cid1 = mm.make_conflict_id(rel_2x, "Terrain", "sub:SC00_00", "cell:12,3", "unders")
            cid2 = mm.make_conflict_id(rel_2x, "Terrain", "sub:SC00_00", "cell:12,3", "uppers")
            cid3 = mm.make_conflict_id(rel_2x, "Terrain", f"sub:{other_sm_name}", "cell:12,3", "unders")
            cid4 = mm.make_conflict_id(rel_5, "Terrain", "base", "cell:12,3", "unders")
            self.assertEqual(set(plan.conflicts), {cid1, cid2, cid3, cid4})

            # Distinguish empty string vs TID_無し vs no override
            self.assertEqual(plan.conflicts[cid2].base_val, mmt.TERRAIN_NO_OVERRIDE_DISPLAY)
            self.assertEqual(plan.conflicts[cid2].a_val, mmt.TERRAIN_EMPTY_STR_DISPLAY)
            self.assertEqual(plan.conflicts[cid2].b_val, "TID_無し")
            self.assertTrue(plan.conflicts[cid2].base_absent)

            # Check base-layer inheritance & overlay notes on (ex_x, ex_z)
            ex_sub_item = next(
                it for it in plan.files[rel_2x].items
                if it.group == "子地图 SC00_00" and it.row_display == f"({ex_x},{ex_z})"
            )
            self.assertEqual(ex_sub_item.auto_result, mmt.TERRAIN_REMOVED_OVERRIDE_DISPLAY)
            self.assertIn("沿用合并后的基础层", ex_sub_item.reason)
            self.assertIn("TID_森", ex_sub_item.reason)
            ex_base_item = next(
                it for it in plan.files[rel_2x].items
                if it.group == "基础图" and it.row_display == f"({ex_x},{ex_z})"
            )
            self.assertIn("SC00_00", ex_base_item.reason)
            self.assertIn("不构成冲突", ex_base_item.reason)

            # Export with distinct choices on every conflict
            out_dir = t / "out"
            out_dir.mkdir()
            mm.export_merge(
                plan,
                {cid1: mm.CHOICE_A, cid2: mm.CHOICE_B, cid3: mm.CHOICE_B, cid4: mm.CHOICE_A},
                out_dir,
            )
            rb2x = json.loads((out_dir / "romfs" / rel_2x).read_text(encoding="utf-8"))
            rb5 = json.loads((out_dir / "romfs" / rel_5).read_text(encoding="utf-8"))
            self.assertEqual(rb2x["unders"][ex_z * 32 + ex_x], "TID_森")
            rb_sc0 = next(s for s in rb2x["submaps"] if s["name"] == "SC00_00")
            rb_sc0_u = {(r["x"], r["z"]): r["tid"] for r in rb_sc0["unders"]}
            rb_sc0_p = {(r["x"], r["z"]): r["tid"] for r in rb_sc0["uppers"]}
            self.assertEqual(rb_sc0_u[(12, 3)], "TID_森")
            self.assertEqual(rb_sc0_p[(12, 3)], "TID_無し")
            self.assertNotIn((ex_x, ex_z), rb_sc0_u)  # override removed -> falls back to new base TID_森
            self.assertEqual(rb_sc0_u[(0, 0)], same_base_tid)  # explicit same-as-base override preserved!
            rb_other = next(s for s in rb2x["submaps"] if s["name"] == other_sm_name)
            self.assertEqual({(r["x"], r["z"]): r["tid"] for r in rb_other["unders"]}[(12, 3)], "TID_宝箱_下")
            self.assertEqual(rb5["unders"][3 * 32 + 12], "")

    def test_04_lifecycle_new_files_submaps_dedup_clear_reorder_unknown_fields_and_blockers(self) -> None:
        """Single-side missing, new files, new submaps, dedup, BASE drop, delete-vs-mod, clear all, reorder-only, unknown fields, blockers."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            van_dir = _make_custom_vanilla(t / "vanilla", terrains=("Tr005.txt", "Template.txt"))
            rel_tr = "GameData/Terrains/Tr005.txt"
            van_tr = json.loads((van_dir / rel_tr).read_text(encoding="utf-8"))
            # Add an unknown root field, unknown submap field, and extra sparse record attribute into vanilla copy
            van_tr["customRoot"] = {"ver": 1, "flag": False}
            sc11_van = next(s for s in van_tr["submaps"] if s["name"] == "SC11_07")
            sc11_van["subTag"] = 10
            sc11_van["unders"][0]["extraAttr"] = 1
            _write_json(van_dir, rel_tr, van_tr)

            # 4A. Reorder-only / reformat-only -> unchanged (skip_unchanged)
            mod_a = t / "a_reord" / "romfs"
            mod_b = t / "b_reord" / "romfs"
            mod_b.mkdir(parents=True, exist_ok=True)
            tr_reord = {
                "submaps": list(reversed(copy.deepcopy(van_tr["submaps"]))),
                "uppers": list(van_tr["uppers"]),
                "unders": list(van_tr["unders"]),
                "height": van_tr["height"],
                "width": van_tr["width"],
                "customRoot": {"flag": False, "ver": 1},
            }
            for sm in tr_reord["submaps"]:
                sm["uppers"] = list(reversed(sm["uppers"]))
            _write_json(mod_a, rel_tr, tr_reord, indent=None)  # minified, reordered!
            plan_reord = mm.analyze_merge(van_dir, t / "a_reord", t / "b_reord")
            self.assertEqual(plan_reord.total_files_count, 0)
            self.assertIn(rel_tr, plan_reord.unchanged_files)

            # 4B. Rich merge: new submaps (single-side + both-sides same meta w/ conflict dropped to BASE -> empty submap kept!),
            # same-value dedup, delete-vs-modify, both-sides removal, all-cleared layer, unknown fields + sparse extra attrs
            ma2 = t / "a_rich" / "romfs"
            mb2 = t / "b_rich" / "romfs"
            tr_a = copy.deepcopy(van_tr)
            tr_b = copy.deepcopy(van_tr)

            # Root unknown field: A changes customRoot (B keeps vanilla) -> auto keep A; B adds newRootMeta -> auto keep B
            tr_a["customRoot"] = {"ver": 2, "flag": True}
            tr_b["newRootMeta"] = None  # None distinct from absent!
            # Existing submap unknown field: A updates subTag from 10 to 20
            next(s for s in tr_a["submaps"] if s["name"] == "SC11_07")["subTag"] = 20

            # Sparse record extra attr conflict on existing SC11_07 (2,15) [same TID, different extraAttr!]
            _set_submap_record(tr_a, "SC11_07", "unders", 2, 15, "TID_宝箱_右", extraAttr=100)
            _set_submap_record(tr_b, "SC11_07", "unders", 2, 15, "TID_宝箱_右", extraAttr=200)

            # Clear ALL 6 uppers on SC11_07 in A (and B deletes first 1 -> both-del dedup; B modifies second -> del-vs-mod conflict!)
            sc_u_orig = copy.deepcopy(next(s for s in van_tr["submaps"] if s["name"] == "SC11_07")["uppers"])
            next(s for s in tr_a["submaps"] if s["name"] == "SC11_07")["uppers"] = []
            # On B: remove sc_u_orig[0] (both remove -> dedup), modify sc_u_orig[1] (del vs mod conflict)
            _remove_submap_record(tr_b, "SC11_07", "uppers", sc_u_orig[0]["x"], sc_u_orig[0]["z"])
            _set_submap_record(tr_b, "SC11_07", "uppers", sc_u_orig[1]["x"], sc_u_orig[1]["z"], "TID_森")

            # Same-value dedup on base (1,1)
            tr_a["unders"][1 * 32 + 1] = "TID_山"
            tr_b["unders"][1 * 32 + 1] = "TID_山"

            # New submap only in A ("NEW_A"), only in B ("NEW_B"), and in BOTH with same meta ("NEW_SHARED")
            tr_a["submaps"].append({
                "name": "NEW_A", "offsetX": 0, "offsetZ": 0, "sizeX": 10, "sizeZ": 10,
                "unders": [{"tid": "TID_森", "x": 1, "z": 1}], "uppers": [],
            })
            tr_b["submaps"].append({
                "name": "NEW_B", "offsetX": 2, "offsetZ": 2, "sizeX": 8, "sizeZ": 8,
                "unders": [], "uppers": [{"tid": "TID_壁", "x": 3, "z": 3}],
            })
            tr_a["submaps"].append({
                "name": "NEW_SHARED", "offsetX": 0, "offsetZ": 0, "sizeX": 32, "sizeZ": 32,
                "unders": [{"tid": "TID_宝箱_左", "x": 4, "z": 4}], "uppers": [],
            })
            tr_b["submaps"].append({
                "name": "NEW_SHARED", "offsetX": 0, "offsetZ": 0, "sizeX": 32, "sizeZ": 32,
                "unders": [{"tid": "TID_宝箱_右", "x": 4, "z": 4}], "uppers": [],
            })

            _write_json(ma2, rel_tr, tr_a)
            _write_json(mb2, rel_tr, tr_b)

            # Brand-new terrain file (no vanilla): single-side A, and both-sides semantically identical
            rel_new_a = "GameData/Terrains/BrandNewA.txt"
            rel_new_same = "GameData/Terrains/BrandNewSame.txt"
            _write_json(ma2, rel_new_a, _make_compact_terrain(4, 4))
            ns = _make_compact_terrain(5, 5)
            _write_json(ma2, rel_new_same, ns, indent=4)
            _write_json(mb2, rel_new_same, dict(reversed(list(ns.items()))), indent=None)

            plan2 = mm.analyze_merge(van_dir, t / "a_rich", t / "b_rich")
            self.assertEqual(plan2.blocker_count, 0)

            cid_extra = mm.make_conflict_id(rel_tr, "Terrain", "sub:SC11_07", "cell:2,15", "unders")
            cid_del_mod = mm.make_conflict_id(
                rel_tr, "Terrain", "sub:SC11_07", f"cell:{sc_u_orig[1]['x']},{sc_u_orig[1]['z']}", "uppers"
            )
            cid_new_shared = mm.make_conflict_id(rel_tr, "Terrain", "sub:NEW_SHARED", "cell:4,4", "unders")
            self.assertEqual(set(plan2.conflicts), {cid_extra, cid_del_mod, cid_new_shared})
            self.assertIn("附加属性差异", plan2.conflicts[cid_extra].reason)
            self.assertTrue(plan2.conflicts[cid_new_shared].base_absent)

            # Choose: extra -> B (extraAttr=200), del-vs-mod -> A (remove -> all SC11_07 uppers empty!), new_shared -> BASE (drop override, keep empty submap!)
            out2 = t / "out_rich"
            out2.mkdir()
            mm.export_merge(
                plan2,
                {cid_extra: mm.CHOICE_B, cid_del_mod: mm.CHOICE_A, cid_new_shared: mm.CHOICE_BASE},
                out2,
            )
            rb2 = json.loads((out2 / "romfs" / rel_tr).read_text(encoding="utf-8"))
            self.assertEqual(rb2["customRoot"], {"ver": 2, "flag": True})
            self.assertIn("newRootMeta", rb2)
            self.assertIsNone(rb2["newRootMeta"])
            rb_sc11 = next(s for s in rb2["submaps"] if s["name"] == "SC11_07")
            self.assertEqual(rb_sc11["subTag"], 20)
            self.assertEqual(rb2["unders"][1 * 32 + 1], "TID_山")
            rec_2_15 = next(r for r in rb_sc11["unders"] if (r["x"], r["z"]) == (2, 15))
            self.assertEqual(rec_2_15["extraAttr"], 200)
            self.assertEqual(rb_sc11["uppers"], [])  # all cleared, empty array retained!
            # New submaps appended sorted by name: NEW_A, NEW_B, NEW_SHARED
            new_names = [s["name"] for s in rb2["submaps"][len(van_tr["submaps"]):]]
            self.assertEqual(new_names, ["NEW_A", "NEW_B", "NEW_SHARED"])
            rb_ns = next(s for s in rb2["submaps"] if s["name"] == "NEW_SHARED")
            self.assertEqual(rb_ns["unders"], [])  # override dropped, empty submap STILL kept!
            self.assertTrue((out2 / "romfs" / rel_new_a).is_file())
            self.assertTrue((out2 / "romfs" / rel_new_same).is_file())

            # 4C. Blockers: new file different in A & B; new submap metadata mismatch; existing submap deleted/renamed;
            # existing submap bounds changed; conflicting unknown field (including True vs 1 distinction!)
            def _assert_blocked(a_obj: dict, b_obj: dict, rel_p: str, substr: str) -> None:
                with tempfile.TemporaryDirectory() as bt:
                    bp = Path(bt)
                    _write_json(bp / "a" / "romfs", rel_p, a_obj)
                    _write_json(bp / "b" / "romfs", rel_p, b_obj)
                    pl = mm.analyze_merge(van_dir, bp / "a", bp / "b")
                    self.assertGreater(pl.blocker_count, 0, f"Expected blocker for {substr}")
                    self.assertTrue(
                        any(substr in blk.reason for blk in pl.blockers),
                        f"Expected {substr!r} in {[b.reason for b in pl.blockers]}",
                    )

            # Brand-new file different content -> block (no fabricated blank map)
            nf_a = _make_compact_terrain(4, 4, "TID_平地")
            nf_b = _make_compact_terrain(4, 4, "TID_森")
            _assert_blocked(nf_a, nf_b, "GameData/Terrains/NoVanDiff.txt", "缺少可比的基础图")

            # New submap metadata mismatch
            smm_a = copy.deepcopy(van_tr)
            smm_b = copy.deepcopy(van_tr)
            smm_a["submaps"].append({"name": "SAME_NEW", "offsetX": 0, "offsetZ": 0, "sizeX": 10, "sizeZ": 10, "unders": [], "uppers": []})
            smm_b["submaps"].append({"name": "SAME_NEW", "offsetX": 1, "offsetZ": 0, "sizeX": 10, "sizeZ": 10, "unders": [], "uppers": []})
            _assert_blocked(smm_a, smm_b, rel_tr, "元数据不一致")

            # Existing submap vanished / suspected rename
            del_a = copy.deepcopy(van_tr)
            del_a["submaps"][0]["name"] = "SC11_07_RENAMED"
            _assert_blocked(del_a, van_tr, rel_tr, "疑似改名")

            # Existing submap bounds changed
            bnd_a = copy.deepcopy(van_tr)
            bnd_a["submaps"][0]["sizeX"] -= 1
            _assert_blocked(bnd_a, van_tr, rel_tr, "边界发生变化")

            # Root unknown field type-strict conflict: True vs 1 (in Python True == 1, must NOT merge!)
            typ_a = copy.deepcopy(van_tr)
            typ_b = copy.deepcopy(van_tr)
            typ_a["customRoot"] = True
            typ_b["customRoot"] = 1
            _assert_blocked(typ_a, typ_b, rel_tr, "未知字段")

    def test_05_strict_validation_terrain_bin_refs_and_tampered_readback_abort(self) -> None:
        """Malformed JSON/schema blockers; Terrain.bin add/delete/unrecognized/pre-existing; tampered build readback abort."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            van_dir = _make_custom_vanilla(t / "vanilla", terrains=("Tr005.txt",))
            rel_tr = "GameData/Terrains/Tr005.txt"
            van_tr = json.loads((van_dir / rel_tr).read_text(encoding="utf-8"))

            def _check_malformed(raw_bytes: bytes, expect_substr: str) -> None:
                with tempfile.TemporaryDirectory() as mt_dir:
                    mp_t = Path(mt_dir)
                    _write_bytes(mp_t / "a" / "romfs", rel_tr, raw_bytes)
                    (mp_t / "b" / "romfs").mkdir(parents=True, exist_ok=True)
                    pl = mm.analyze_merge(van_dir, mp_t / "a", mp_t / "b")
                    self.assertGreater(pl.blocker_count, 0, f"Expected blocker for {expect_substr}")
                    self.assertTrue(
                        any(expect_substr in b.reason for b in pl.blockers),
                        f"Expected {expect_substr!r} in {[b.reason for b in pl.blockers]}",
                    )

            # 1) Syntax error, duplicate key, non-finite number
            _check_malformed(b"{not valid json", "JSON 语法错误")
            _check_malformed(b'{"width": 32, "width": 32}', "重复键")
            _check_malformed(b'{"width": 32, "height": 32, "unders": [], "uppers": [], "x": NaN}', "非有限")

            # 2) Duplicate submap name & empty submap name
            bad_dup_sm = copy.deepcopy(van_tr)
            bad_dup_sm["submaps"].append(copy.deepcopy(bad_dup_sm["submaps"][0]))
            _check_malformed(json.dumps(bad_dup_sm).encode("utf-8"), "重复子地图名")

            bad_empty_sm = copy.deepcopy(van_tr)
            bad_empty_sm["submaps"][0]["name"] = ""
            _check_malformed(json.dumps(bad_empty_sm).encode("utf-8"), "非空字符串")

            # 3) Duplicate coords in same submap & layer
            bad_dup_coord = copy.deepcopy(van_tr)
            sc_dup = next(s for s in bad_dup_coord["submaps"] if s["name"] == "SC11_07")
            sc_dup["unders"].append(copy.deepcopy(sc_dup["unders"][0]))
            _check_malformed(json.dumps(bad_dup_coord).encode("utf-8"), "重复坐标")

            # 4) Boolean as integer & non-string array element & main-map OOB coord
            bad_bool_x = copy.deepcopy(van_tr)
            next(s for s in bad_bool_x["submaps"] if s["name"] == "SC11_07")["unders"][0]["x"] = True
            _check_malformed(json.dumps(bad_bool_x).encode("utf-8"), "整数")

            bad_oob = copy.deepcopy(van_tr)
            next(s for s in bad_oob["submaps"] if s["name"] == "SC11_07")["unders"][0]["x"] = 32
            _check_malformed(json.dumps(bad_oob).encode("utf-8"), "超出主图范围")

            # 5) Layout / dimension mismatch (len=1024 with 64x16 cannot fit stride 32; layout changed to compact)
            bad_64x16 = {"width": 64, "height": 16, "unders": ["TID_平地"] * 1024, "uppers": [""] * 1024}
            _check_malformed(json.dumps(bad_64x16).encode("utf-8"), "无法容纳")

            bad_layout = copy.deepcopy(van_tr)
            bad_layout["width"] = 16
            bad_layout["height"] = 16
            bad_layout["unders"] = ["TID_平地"] * 256
            bad_layout["uppers"] = [""] * 256
            bad_layout["submaps"] = []
            _check_malformed(json.dumps(bad_layout).encode("utf-8"), "主图尺寸或存储布局发生变化")

            # 6) Invalid submap bounds
            bad_sm_bounds = copy.deepcopy(van_tr)
            bad_sm_bounds["submaps"][0]["offsetX"] = 30
            bad_sm_bounds["submaps"][0]["sizeX"] = 5
            _check_malformed(json.dumps(bad_sm_bounds).encode("utf-8"), "超出主图尺寸")

            # 7) Terrain.bin interaction:
            # 7a) Newly introduced unrecognized TID -> warning, NOT blocked; pre-existing unknown TID -> 0 warnings
            ma_warn = t / "a_warn" / "romfs"
            mb_warn = t / "b_warn" / "romfs"
            mb_warn.mkdir(parents=True, exist_ok=True)
            tr_unk = copy.deepcopy(van_tr)
            tr_unk["unders"][0] = "TID_自定义_未收录_999"
            _write_json(ma_warn, rel_tr, tr_unk)

            pl_warn = mm.analyze_merge(van_dir, t / "a_warn", t / "b_warn")
            self.assertEqual(pl_warn.blocker_count, 0)
            self.assertTrue(any("TID_自定义_未收录_999" in w for w in pl_warn.warnings))
            out_warn = t / "out_warn"
            out_warn.mkdir()
            res_warn = mm.export_merge(pl_warn, {}, out_warn)
            self.assertTrue(any("TID_自定义_未收录_999" in w for w in res_warn["warnings"]))
            self.assertTrue((out_warn / "romfs" / rel_tr).is_file())

            # 7b) Same batch ALSO adds TID_自定义_未收录_999 to Terrain.bin -> 0 warnings!
            tbin_van = gb.read_bin(van_dir / "GameData" / "Terrain.bin")
            tbin_add = copy.deepcopy(tbin_van)
            t_tbl = tbin_add.table("地形属性")
            new_row = copy.deepcopy(t_tbl.rows[0])
            new_row.key = "TID_自定义_未收录_999"
            t_tbl.rows.append(new_row)
            _write_bytes(mb_warn, "GameData/Terrain.bin", gb.write_bin(tbin_add))

            pl_ok_add = mm.analyze_merge(van_dir, t / "a_warn", t / "b_warn")
            self.assertFalse(any("TID_自定义_未收录_999" in w for w in pl_ok_add.warnings))
            out_ok_add = t / "out_ok_add"
            out_ok_add.mkdir()
            res_ok_add = mm.export_merge(pl_ok_add, {}, out_ok_add)
            self.assertFalse(any("TID_自定义_未收录_999" in w for w in res_ok_add["warnings"]))

            # 7c) Same batch DELETES vanilla TID_森 from Terrain.bin while Tr005.txt references TID_森 -> BLOCK export!
            ma_del = t / "a_del" / "romfs"
            mb_del = t / "b_del" / "romfs"
            tr_use_mori = copy.deepcopy(van_tr)
            tr_use_mori["unders"][14 * 32 + 5] = "TID_森"
            _write_json(ma_del, rel_tr, tr_use_mori)

            tbin_del = copy.deepcopy(tbin_van)
            t_tbl_d = tbin_del.table("地形属性")
            t_tbl_d.rows = [r for r in t_tbl_d.rows if r.key != "TID_森"]
            _write_bytes(mb_del, "GameData/Terrain.bin", gb.write_bin(tbin_del))

            pl_del = mm.analyze_merge(van_dir, t / "a_del", t / "b_del")
            out_del = t / "out_del"
            out_del.mkdir()
            with self.assertRaises(mm.MergeValidationError) as ctx_del:
                mm.export_merge(pl_del, {}, out_del)
            self.assertIn("TID_森", str(ctx_del.exception))
            self.assertEqual(list(out_del.iterdir()), [])

            # 7d) Pre-existing vanilla unrecognized TID (among the 41, e.g. TID__不可 in M000/etc.) preserved with 0 warnings!
            # Find a vanilla terrain file containing a TID not in Terrain.bin
            tbin_keys = {r.key for r in tbin_van.table("地形属性").rows if r.key}
            pre_unk_file = None
            pre_unk_tid = None
            for p in sorted((REPO_ROOT / "GameData" / "Terrains").glob("*.txt")):
                obj_p = json.loads(p.read_text(encoding="utf-8"))
                w_p, h_p = obj_p["width"], obj_p["height"]
                for idx_p, tid_p in enumerate(obj_p["unders"]):
                    if tid_p and tid_p not in tbin_keys and (idx_p % 32 < w_p and idx_p // 32 < h_p):
                        pre_unk_file, pre_unk_tid = p.name, tid_p
                        break
                if pre_unk_file:
                    break
            self.assertIsNotNone(pre_unk_file)
            assert pre_unk_file is not None and pre_unk_tid is not None
            rel_pre = f"GameData/Terrains/{pre_unk_file}"
            shutil.copy2(REPO_ROOT / "GameData" / "Terrains" / pre_unk_file, van_dir / rel_pre)
            van_pre = json.loads((van_dir / rel_pre).read_text(encoding="utf-8"))
            pre_mod_a = copy.deepcopy(van_pre)
            # Modify a DIFFERENT cell (to valid TID_森) leaving pre_unk_tid untouched!
            for idx_p, tid_p in enumerate(pre_mod_a["unders"]):
                if tid_p != pre_unk_tid and tid_p != "TID_森" and (idx_p % 32 < van_pre["width"] and idx_p // 32 < van_pre["height"]):
                    pre_mod_a["unders"][idx_p] = "TID_森"
                    break
            ma_pre = t / "a_pre" / "romfs"
            mb_pre = t / "b_pre" / "romfs"
            mb_pre.mkdir(parents=True, exist_ok=True)
            _write_json(ma_pre, rel_pre, pre_mod_a)
            pl_pre = mm.analyze_merge(van_dir, t / "a_pre", t / "b_pre")
            self.assertEqual(pl_pre.blocker_count, 0)
            self.assertFalse(any(pre_unk_tid in w for w in pl_pre.warnings))
            out_pre = t / "out_pre"
            out_pre.mkdir()
            res_pre = mm.export_merge(pl_pre, {}, out_pre)
            self.assertFalse(any(pre_unk_tid in w for w in res_pre["warnings"]))
            self.assertIn(pre_unk_tid, json.loads((out_pre / "romfs" / rel_pre).read_text(encoding="utf-8"))["unders"])

            # 7e) Missing Terrain.bin & Terrain.msbt in minimal vanilla -> raw TID fallback, NOT blocked!
            min_van = _make_custom_vanilla(t / "min_van", terrains=("Tr005.txt",), bins=("Job.bin",), cn_msgs=())
            b_empty = t / "b_empty"
            (b_empty / "romfs").mkdir(parents=True, exist_ok=True)
            pl_min = mm.analyze_merge(min_van, t / "a_del", b_empty)
            self.assertEqual(pl_min.blocker_count, 0)
            self.assertEqual(pl_min.files[rel_tr].items[0].a_val, "TID_森")
            out_min = t / "out_min"
            out_min.mkdir()
            mm.export_merge(pl_min, {}, out_min)
            self.assertTrue((out_min / "romfs" / rel_tr).is_file())

            # 8) Tampered build readback abort: untouched cell & metadata tampering BOTH fail readback and deliver NOTHING!
            orig_build = mmt.build_merged_terrain

            def _tamper_untouched_cell(rp, vb, ab, bb, ch, **kw):
                r = orig_build(rp, vb, ab, bb, ch, **kw)
                if rp == rel_tr and not r.omitted and r.json_bytes is not None:
                    obj = json.loads(r.json_bytes.decode("utf-8"))
                    obj["unders"][0] = "TID_篡改_未修改格"
                    r.json_bytes = json.dumps(obj, ensure_ascii=False, indent=4).encode("utf-8")
                return r

            def _tamper_metadata(rp, vb, ab, bb, ch, **kw):
                r = orig_build(rp, vb, ab, bb, ch, **kw)
                if rp == rel_tr and not r.omitted and r.json_bytes is not None:
                    obj = json.loads(r.json_bytes.decode("utf-8"))
                    obj["submaps"][0]["sizeX"] -= 1
                    r.json_bytes = json.dumps(obj, ensure_ascii=False, indent=4).encode("utf-8")
                return r

            pl_clean = mm.analyze_merge(van_dir, t / "a_del", t / "b_empty")
            for patch_fn, expect_msg in (
                (_tamper_untouched_cell, "地形回读核对失败"),
                (_tamper_metadata, "边界与计划不一致"),
            ):
                out_bad = t / f"out_bad_{patch_fn.__name__}"
                out_bad.mkdir()
                with mock.patch("mod_merge_terrain.build_merged_terrain", side_effect=patch_fn):
                    with self.assertRaises(mm.MergeValidationError) as ctx_rb:
                        mm.export_merge(pl_clean, {}, out_bad)
                self.assertIn(expect_msg, str(ctx_rb.exception))
                self.assertEqual(list(out_bad.iterdir()), [])

    def test_06_review_r1_p1_deleted_tid_unchanged_vanilla_and_new_map_oov(self) -> None:
        """Review R1 P1-01: deleting vanilla Terrain.bin TID blocks unchanged, inherited vanilla, and new-map OOB slots."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            van_dir = _make_custom_vanilla(t / "vanilla", terrains=("Tr005.txt",))
            rel_tr = "GameData/Terrains/Tr005.txt"
            rel_tbin = "GameData/Terrain.bin"
            van_tr = json.loads((van_dir / rel_tr).read_text(encoding="utf-8"))
            tbin_van = gb.read_bin(van_dir / rel_tbin)

            # Build Terrain.bin with TID_平地 deleted
            tbin_no_ground = copy.deepcopy(tbin_van)
            tbl = tbin_no_ground.table("地形属性")
            tbl.rows = [r for r in tbl.rows if r.key != "TID_平地"]
            tbin_no_ground_bytes = gb.write_bin(tbin_no_ground)

            # Case 1: Mod A contains completely unchanged Tr005.txt, Mod B deletes TID_平地 -> MUST BLOCK
            a1 = t / "a1" / "romfs"
            b1 = t / "b1" / "romfs"
            _write_json(a1, rel_tr, van_tr)
            _write_bytes(b1, rel_tbin, tbin_no_ground_bytes)
            pl1 = mm.analyze_merge(van_dir, t / "a1", t / "b1")
            out1 = t / "out1"
            out1.mkdir()
            with self.assertRaises(mm.MergeValidationError) as ctx1:
                mm.export_merge(pl1, {}, out1)
            self.assertIn("TID_平地", str(ctx1.exception))
            self.assertEqual(list(out1.iterdir()), [])

            # Case 2: Mod A has unchanged Tr005.txt + a brand-new map, Mod B deletes TID_平地 -> MUST BLOCK
            _write_json(a1, "GameData/Terrains/ExtraNew.txt", _make_compact_terrain(4, 4, "TID_壁"))
            pl2 = mm.analyze_merge(van_dir, t / "a1", t / "b1")
            out2 = t / "out2"
            out2.mkdir()
            with self.assertRaises(mm.MergeValidationError) as ctx2:
                mm.export_merge(pl2, {}, out2)
            self.assertIn("TID_平地", str(ctx2.exception))
            self.assertEqual(list(out2.iterdir()), [])

            # Case 3: Only Terrain.bin modified (terrains inherited from vanilla) -> MUST BLOCK
            a3 = t / "a3" / "romfs"
            a3.mkdir(parents=True, exist_ok=True)
            pl3 = mm.analyze_merge(van_dir, t / "a3", t / "b1")
            out3 = t / "out3"
            out3.mkdir()
            with self.assertRaises(mm.MergeValidationError) as ctx3:
                mm.export_merge(pl3, {}, out3)
            self.assertIn("TID_平地", str(ctx3.exception))
            self.assertEqual(list(out3.iterdir()), [])

            # Case 4: Merged terrain REMOVES all references to a deleted TID -> takes priority over vanilla, MUST SUCCEED!
            van_custom = _make_custom_vanilla(t / "van_custom", terrains=("Tr005.txt",))
            tbin_c = gb.read_bin(van_custom / rel_tbin)
            tbl_c = tbin_c.table("地形属性")
            rare_row = copy.deepcopy(tbl_c.rows[0])
            rare_row.key = "TID_稀少可删"
            tbl_c.rows.append(rare_row)
            (van_custom / rel_tbin).write_bytes(gb.write_bin(tbin_c))
            tr_rare_van = copy.deepcopy(van_tr)
            tr_rare_van["unders"][0] = "TID_稀少可删"
            _write_json(van_custom, rel_tr, tr_rare_van)

            a4 = t / "a4" / "romfs"
            b4 = t / "b4" / "romfs"
            tr_rare_cleaned = copy.deepcopy(tr_rare_van)
            tr_rare_cleaned["unders"][0] = "TID_平地"
            _write_json(a4, rel_tr, tr_rare_cleaned)
            tbin_c_del = copy.deepcopy(tbin_c)
            tbin_c_del.table("地形属性").rows = [r for r in tbin_c_del.table("地形属性").rows if r.key != "TID_稀少可删"]
            _write_bytes(b4, rel_tbin, gb.write_bin(tbin_c_del))

            pl4 = mm.analyze_merge(van_custom, t / "a4", t / "b4")
            out4 = t / "out4"
            out4.mkdir()
            res4 = mm.export_merge(pl4, {}, out4)
            self.assertIn(rel_tr, res4["rel_paths"])
            self.assertIn(rel_tbin, res4["rel_paths"])

            # Case 5: Brand-new map puts deleted TID in out-of-view slot unders[1023] -> MUST BLOCK!
            a5 = t / "a5" / "romfs"
            b5 = t / "b5" / "romfs"
            new_oov_map = {
                "width": 16,
                "height": 16,
                "unders": ["TID_壁"] * 1024,
                "uppers": [""] * 1024,
                "submaps": [],
            }
            new_oov_map["unders"][1023] = "TID_稀少可删"
            _write_json(a5, "GameData/Terrains/NewWithOov.txt", new_oov_map)
            # Also clean Tr005 so only NewWithOov.txt references TID_稀少可删
            _write_json(a5, rel_tr, tr_rare_cleaned)
            _write_bytes(b5, rel_tbin, gb.write_bin(tbin_c_del))
            pl5 = mm.analyze_merge(van_custom, t / "a5", t / "b5")
            out5 = t / "out5"
            out5.mkdir()
            with self.assertRaises(mm.MergeValidationError) as ctx5:
                mm.export_merge(pl5, {}, out5)
            self.assertIn("显示区外槽位 #1023", str(ctx5.exception))
            self.assertIn("TID_稀少可删", str(ctx5.exception))
            self.assertEqual(list(out5.iterdir()), [])

    def test_07_review_r1_p2_exact_json_numbers_root_submap_and_record(self) -> None:
        """Review R1 P2-01: reject 1e400 overflow; preserve exact Decimal precision & distinctions across root/submap/record."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            van_dir = _make_custom_vanilla(t / "vanilla", terrains=("Tr005.txt",))
            rel_tr = "GameData/Terrains/Tr005.txt"
            van_tr = json.loads((van_dir / rel_tr).read_text(encoding="utf-8"))
            van_tr["rootNum"] = 0.0
            sc_v = next(s for s in van_tr["submaps"] if s["name"] == "SC11_07")
            sc_v["subNum"] = 0.0
            sc_v["unders"][0]["recNum"] = 0.0
            _write_json(van_dir, rel_tr, van_tr)

            # 1) 1e400 in root / submap / sparse record -> MUST BLOCK in analysis!
            for scope_name, raw_patch in (
                ("root", '"rootNum": 1e400'),
                ("submap", '"subNum": 1e400'),
                ("record", '"recNum": 1e400'),
            ):
                base_txt = (van_dir / rel_tr).read_text(encoding="utf-8")
                bad_txt = base_txt.replace(raw_patch.split(":")[0] + ": 0.0", raw_patch, 1)
                self.assertNotEqual(bad_txt, base_txt)
                ma = t / f"ovf_a_{scope_name}" / "romfs"
                mb = t / f"ovf_b_{scope_name}" / "romfs"
                mb.mkdir(parents=True, exist_ok=True)
                _write_bytes(ma, rel_tr, bad_txt.encode("utf-8"))
                pl = mm.analyze_merge(van_dir, t / f"ovf_a_{scope_name}", t / f"ovf_b_{scope_name}")
                self.assertGreater(pl.blocker_count, 0, f"1e400 in {scope_name} must block")
                self.assertTrue(any("超出有限浮点范围" in b.reason for b in pl.blockers))

            # 2) 0.0 -> 1e-500 is detected as change (NOT unchanged) and preserved losslessly!
            base_txt = (van_dir / rel_tr).read_text(encoding="utf-8")
            tiny_txt = base_txt.replace('"rootNum": 0.0', '"rootNum": 1e-500', 1)
            ma_tiny = t / "tiny_a" / "romfs"
            mb_tiny = t / "tiny_b" / "romfs"
            mb_tiny.mkdir(parents=True, exist_ok=True)
            _write_bytes(ma_tiny, rel_tr, tiny_txt.encode("utf-8"))
            pl_tiny = mm.analyze_merge(van_dir, t / "tiny_a", t / "tiny_b")
            self.assertEqual(pl_tiny.blocker_count, 0)
            self.assertEqual(pl_tiny.auto_count, 1)
            self.assertIn(rel_tr, pl_tiny.files)

            # 3) 1.00000000000000001 vs 1.00000000000000002 must NOT be deduplicated!
            # Root & submap unknown fields -> BLOCK; sparse record extra attr -> CONFLICT!
            for scope_key in ('"rootNum"', '"subNum"'):
                ta = base_txt.replace(f"{scope_key}: 0.0", f"{scope_key}: 1.00000000000000001", 1)
                tb = base_txt.replace(f"{scope_key}: 0.0", f"{scope_key}: 1.00000000000000002", 1)
                tag = scope_key.strip('"')
                _write_bytes(t / f"dup_a_{tag}" / "romfs", rel_tr, ta.encode("utf-8"))
                _write_bytes(t / f"dup_b_{tag}" / "romfs", rel_tr, tb.encode("utf-8"))
                pl_d = mm.analyze_merge(van_dir, t / f"dup_a_{tag}", t / f"dup_b_{tag}")
                self.assertGreater(pl_d.blocker_count, 0, f"High-precision diff on {tag} must block, not deduplicate")

            # On sparse record extra attr: 1.00000000000000001 vs 1.00000000000000002 -> CONFLICT + lossless export!
            rec_a = base_txt.replace('"recNum": 0.0', '"recNum": 1.00000000000000001', 1)
            rec_b = base_txt.replace('"recNum": 0.0', '"recNum": 1.00000000000000002', 1)
            _write_bytes(t / "rec_a" / "romfs", rel_tr, rec_a.encode("utf-8"))
            _write_bytes(t / "rec_b" / "romfs", rel_tr, rec_b.encode("utf-8"))
            pl_rec = mm.analyze_merge(van_dir, t / "rec_a", t / "rec_b")
            self.assertEqual(pl_rec.blocker_count, 0)
            self.assertEqual(pl_rec.conflict_count, 1)
            cid_rec = mm.make_conflict_id(rel_tr, "Terrain", "sub:SC11_07", "cell:2,15", "unders")
            out_rec = t / "out_rec"
            out_rec.mkdir()
            mm.export_merge(pl_rec, {cid_rec: mm.CHOICE_B}, out_rec)
            self.assertIn("1.00000000000000002", (out_rec / "romfs" / rel_tr).read_text(encoding="utf-8"))

            # 4) Cross-source rebuild preserves 0.1234567890123456789 losslessly across root, submap & record;
            # tampering to float-truncated 0.12345678901234568 MUST fail disk readback!
            hp_val = "0.1234567890123456789"
            hp_a = (
                base_txt
                .replace('"rootNum": 0.0', f'"rootNum": {hp_val}', 1)
                .replace('"subNum": 0.0', f'"subNum": {hp_val}', 1)
                .replace('"recNum": 0.0', f'"recNum": {hp_val}', 1)
            )
            hp_b_obj = copy.deepcopy(van_tr)
            hp_b_obj["unders"][14 * 32 + 5] = "TID_森"
            _write_bytes(t / "hp_a" / "romfs", rel_tr, hp_a.encode("utf-8"))
            _write_json(t / "hp_b" / "romfs", rel_tr, hp_b_obj)

            pl_hp = mm.analyze_merge(van_dir, t / "hp_a", t / "hp_b")
            self.assertEqual(pl_hp.blocker_count, 0)
            self.assertEqual(pl_hp.conflict_count, 0)
            out_hp = t / "out_hp"
            out_hp.mkdir()
            mm.export_merge(pl_hp, {}, out_hp)
            out_hp_txt = (out_hp / "romfs" / rel_tr).read_text(encoding="utf-8")
            self.assertEqual(out_hp_txt.count(hp_val), 3)
            rb_hp = mmt.parse_terrain_strict(out_hp_txt.encode("utf-8"), rel_path=rel_tr, side_label="rb")
            self.assertEqual(rb_hp.root_unknown["rootNum"], Decimal(hp_val))
            self.assertEqual(rb_hp.submaps["SC11_07"].unknown["subNum"], Decimal(hp_val))
            self.assertEqual(rb_hp.submaps["SC11_07"].unders[(2, 15)]["recNum"], Decimal(hp_val))

            # Tamper built bytes by truncating hp_val to IEEE-754 float -> readback MUST catch precision loss!
            orig_build = mmt.build_merged_terrain

            def _tamper_precision(rp, vb, ab, bb, ch, **kw):
                r = orig_build(rp, vb, ab, bb, ch, **kw)
                if rp == rel_tr and r.json_bytes is not None:
                    r.json_bytes = r.json_bytes.decode("utf-8").replace(hp_val, "0.12345678901234568", 1).encode("utf-8")
                return r

            out_hp_bad = t / "out_hp_bad"
            out_hp_bad.mkdir()
            with mock.patch("mod_merge_terrain.build_merged_terrain", side_effect=_tamper_precision):
                with self.assertRaises(mm.MergeValidationError) as ctx_hp:
                    mm.export_merge(pl_hp, {}, out_hp_bad)
            self.assertIn("地形回读核对失败", str(ctx_hp.exception))
            self.assertEqual(list(out_hp_bad.iterdir()), [])

    def test_08_review_r1_p2_lone_surrogates_and_valid_supplementary_unicode(self) -> None:
        """Review R1 P2-03: reject lone UTF-16 surrogates anywhere in JSON; preserve valid supplementary Unicode."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            van_dir = _make_custom_vanilla(t / "vanilla", terrains=("Tr005.txt",))
            rel_tr = "GameData/Terrains/Tr005.txt"
            van_txt = (van_dir / rel_tr).read_text(encoding="utf-8")

            # Lone surrogates in TID, unknown value, unknown key, and submap name -> ALL blocked at analysis
            surrogate_cases = [
                ("tid", van_txt.replace('"TID_平地"', '"TID_\\ud800"', 1)),
                ("submap_name", van_txt.replace('"SC11_07"', '"SC_\\ud800"', 1)),
                ("unknown_val", van_txt[:-1] + ', "note": "bad_\\udc00"}'),
                ("unknown_key", van_txt[:-1] + ', "key_\\ud800": 1}'),
            ]
            for tag, raw_txt in surrogate_cases:
                ma = t / f"sur_a_{tag}" / "romfs"
                mb = t / f"sur_b_{tag}" / "romfs"
                mb.mkdir(parents=True, exist_ok=True)
                _write_bytes(ma, rel_tr, raw_txt.encode("utf-8"))
                pl = mm.analyze_merge(van_dir, t / f"sur_a_{tag}", t / f"sur_b_{tag}")
                self.assertGreater(pl.blocker_count, 0, f"Lone surrogate in {tag} must block")
                self.assertTrue(any("孤立代理" in b.reason for b in pl.blockers))

            # Valid supplementary Unicode (direct UTF-8 + valid surrogate pair \ud83d\udd25 -> 🔥) preserved across rebuild!
            ok_a_txt = van_txt[:-1] + ', "emojiTag": "𠮷\\ud83d\\udd25"}'
            van_obj = json.loads(van_txt)
            ok_b_obj = copy.deepcopy(van_obj)
            ok_b_obj["unders"][14 * 32 + 5] = "TID_森"
            _write_bytes(t / "uni_a" / "romfs", rel_tr, ok_a_txt.encode("utf-8"))
            _write_json(t / "uni_b" / "romfs", rel_tr, ok_b_obj)
            pl_uni = mm.analyze_merge(van_dir, t / "uni_a", t / "uni_b")
            self.assertEqual(pl_uni.blocker_count, 0)
            out_uni = t / "out_uni"
            out_uni.mkdir()
            mm.export_merge(pl_uni, {}, out_uni)
            rb_uni = json.loads((out_uni / "romfs" / rel_tr).read_text(encoding="utf-8"))
            self.assertEqual(rb_uni["emojiTag"], "𠮷🔥")
            self.assertEqual(rb_uni["unders"][14 * 32 + 5], "TID_森")

    def test_09_review_r1_p2_large_unknown_tid_warning_aggregation(self) -> None:
        """Review R1 P2-02: 1,024 unknown TID cells aggregate into 1 summary warning while keeping full coordinate details."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            van_dir = _make_custom_vanilla(t / "vanilla", terrains=("Tr005.txt",))
            ma = t / "a_bulk" / "romfs"
            mb = t / "b_bulk" / "romfs"
            mb.mkdir(parents=True, exist_ok=True)
            rel_new = "GameData/Terrains/BulkUnknown.txt"
            bulk_map = {
                "width": 32,
                "height": 32,
                "unders": ["TID_BULK_UNKNOWN_ONLY"] * 1024,
                "uppers": [""] * 1024,
                "submaps": [],
            }
            _write_json(ma, rel_new, bulk_map)

            pl = mm.analyze_merge(van_dir, t / "a_bulk", t / "b_bulk")
            self.assertEqual(pl.blocker_count, 0)
            self.assertEqual(len(pl.warnings), 1)
            self.assertIn("1024 处坐标", pl.warnings[0])
            self.assertIn("TID_BULK_UNKNOWN_ONLY", pl.warnings[0])
            self.assertLess(len(pl.warnings[0]), 260)
            self.assertEqual(len(pl.warning_details), 1024)

            out_bulk = t / "out_bulk"
            out_bulk.mkdir()
            res = mm.export_merge(pl, {}, out_bulk)
            self.assertEqual(len(res["warnings"]), 1)
            self.assertIn("1024 处坐标", res["warnings"][0])
            self.assertEqual(len(res["warning_details"]), 1024)

    def test_10_review_r2_p1_mixed_case_terrain_bin_and_terrains_dir(self) -> None:
        """Review R2 P1-01: lowercase/mixed-case vanilla Terrain.bin and Terrains dir cannot bypass deleted-TID checks."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            van_dir = t / "van_mixed"
            van_gd = van_dir / "GameData"
            van_tdir = van_gd / "teRRains"
            van_tdir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(REPO_ROOT / "GameData" / "Job.bin", van_gd / "Job.bin")
            shutil.copy2(REPO_ROOT / "GameData" / "Terrain.bin", van_gd / "terrain.bin")
            shutil.copy2(REPO_ROOT / "GameData" / "Terrains" / "Tr005.txt", van_tdir / "tr005.TXT")

            tbin_van = gb.read_bin(van_gd / "terrain.bin")
            tbin_del = copy.deepcopy(tbin_van)
            tbin_del.table("地形属性").rows = [r for r in tbin_del.table("地形属性").rows if r.key != "TID_平地"]
            tbin_del_bytes = gb.write_bin(tbin_del)

            # Case 1: Mod B deletes TID_平地 using uppercase path gamedata/TERRAIN.BIN, no terrain edits -> MUST BLOCK
            a1 = t / "mc_a1" / "romfs"
            b1 = t / "mc_b1" / "romfs"
            a1.mkdir(parents=True, exist_ok=True)
            _write_bytes(b1, "gamedata/TERRAIN.BIN", tbin_del_bytes)
            pl1 = mm.analyze_merge(van_dir, t / "mc_a1", t / "mc_b1")
            out1 = t / "mc_out1"
            out1.mkdir()
            with self.assertRaises(mm.MergeValidationError) as ctx1:
                mm.export_merge(pl1, {}, out1)
            self.assertIn("TID_平地", str(ctx1.exception))
            self.assertEqual(list(out1.iterdir()), [])

            # Case 2: Mod B deletes TID_平地 in terrain.bin AND Mod A edits another coord of Tr005 -> MUST BLOCK
            tr_a = json.loads((van_tdir / "tr005.TXT").read_text(encoding="utf-8"))
            tr_a["unders"][14 * 32 + 5] = "TID_森"
            _write_json(a1, "gamedata/terrains/Tr005.txt", tr_a)
            pl2 = mm.analyze_merge(van_dir, t / "mc_a1", t / "mc_b1")
            out2 = t / "mc_out2"
            out2.mkdir()
            with self.assertRaises(mm.MergeValidationError) as ctx2:
                mm.export_merge(pl2, {}, out2)
            self.assertIn("TID_平地", str(ctx2.exception))
            self.assertEqual(list(out2.iterdir()), [])

    def test_11_review_r2_p1_reverse_scan_errors_and_vanilla_terrain_drift(self) -> None:
        """Review R2 P1-02: reverse scan blocks on corrupt/unreadable vanilla terrain & detects vanilla terrain drift."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            van_dir = _make_custom_vanilla(t / "vanilla", terrains=("Tr005.txt",))
            rel_tr = "GameData/Terrains/Tr005.txt"
            rel_tbin = "GameData/Terrain.bin"

            tbin_van = gb.read_bin(van_dir / rel_tbin)
            tbin_del = copy.deepcopy(tbin_van)
            tbin_del.table("地形属性").rows = [r for r in tbin_del.table("地形属性").rows if r.key != "TID_平地"]
            tbin_del_bytes = gb.write_bin(tbin_del)

            a_empty = t / "a_empty" / "romfs"
            a_empty.mkdir(parents=True, exist_ok=True)
            b_del = t / "b_del" / "romfs"
            _write_bytes(b_del, rel_tbin, tbin_del_bytes)

            # Case 1: Vanilla Tr005 deleted AFTER analyze_merge -> verify_inputs_unchanged raises MergeStaleInputError!
            pl_drift = mm.analyze_merge(van_dir, t / "a_empty", t / "b_del")
            self.assertTrue(pl_drift.track_vanilla_terrains)
            self.assertIn(rel_tr, pl_drift.vanilla_files)
            orig_tr_bytes = (van_dir / rel_tr).read_bytes()
            (van_dir / rel_tr).unlink()
            out_d1 = t / "out_d1"
            out_d1.mkdir()
            try:
                with self.assertRaises(mm.MergeStaleInputError) as ctx_d1:
                    mm.export_merge(pl_drift, {}, out_d1)
                self.assertIn("Tr005.txt", str(ctx_d1.exception))
                self.assertEqual(list(out_d1.iterdir()), [])
            finally:
                (van_dir / rel_tr).write_bytes(orig_tr_bytes)

            # Case 2: New vanilla terrain added AFTER analyze_merge -> raises MergeStaleInputError!
            pl_drift2 = mm.analyze_merge(van_dir, t / "a_empty", t / "b_del")
            extra_van_tr = van_dir / "GameData" / "Terrains" / "Tr999Added.txt"
            _write_json(van_dir, "GameData/Terrains/Tr999Added.txt", _make_compact_terrain(4, 4, "TID_壁"))
            out_d2 = t / "out_d2"
            out_d2.mkdir()
            try:
                with self.assertRaises(mm.MergeStaleInputError) as ctx_d2:
                    mm.export_merge(pl_drift2, {}, out_d2)
                self.assertIn("Tr999Added.txt", str(ctx_d2.exception))
                self.assertEqual(list(out_d2.iterdir()), [])
            finally:
                extra_van_tr.unlink(missing_ok=True)

            # Case 3: Vanilla Tr005 has invalid submap size -> reverse scan MUST block (not silently skip)!
            bad_tr = json.loads(orig_tr_bytes.decode("utf-8"))
            bad_tr["submaps"][0]["sizeX"] = 999
            (van_dir / rel_tr).write_text(json.dumps(bad_tr, ensure_ascii=False, indent=4), encoding="utf-8")
            pl_corrupt = mm.analyze_merge(van_dir, t / "a_empty", t / "b_del")
            out_corrupt = t / "out_corrupt"
            out_corrupt.mkdir()
            try:
                with self.assertRaises(mm.MergeValidationError) as ctx_c:
                    mm.export_merge(pl_corrupt, {}, out_corrupt)
                self.assertIn("Tr005.txt", str(ctx_c.exception))
                self.assertIn("解析失败", str(ctx_c.exception))
                self.assertEqual(list(out_corrupt.iterdir()), [])
            finally:
                (van_dir / rel_tr).write_bytes(orig_tr_bytes)

            # Case 4: Simulated I/O error reading vanilla Tr005 during validation -> MUST block!
            pl_io = mm.analyze_merge(van_dir, t / "a_empty", t / "b_del")
            orig_read_bytes = Path.read_bytes
            call_seen = {"hit": False}

            def _flaky_read_bytes(self_p: Path) -> bytes:
                # Fail only on the second read (inside validate_merged_outputs_standalone, after verify_inputs_unchanged)
                if self_p.name == "Tr005.txt" and self_p.parent.parent.parent == van_dir:
                    if call_seen["hit"]:
                        raise OSError("Simulated disk I/O error")
                    call_seen["hit"] = True
                return orig_read_bytes(self_p)

            out_io = t / "out_io"
            out_io.mkdir()
            with mock.patch.object(Path, "read_bytes", _flaky_read_bytes):
                with self.assertRaises(mm.MergeValidationError) as ctx_io:
                    mm.export_merge(pl_io, {}, out_io)
            self.assertIn("Tr005.txt", str(ctx_io.exception))
            self.assertIn("读取失败", str(ctx_io.exception))
            self.assertEqual(list(out_io.iterdir()), [])

            # Case 5: Unrelated corrupt vanilla terrain when NO TID is deleted -> normal terrain merge still succeeds!
            broken_other = van_dir / "GameData" / "Terrains" / "BrokenOther.txt"
            broken_other.write_bytes(b"{corrupt json")
            a_ok = t / "a_ok" / "romfs"
            b_ok = t / "b_ok" / "romfs"
            b_ok.mkdir(parents=True, exist_ok=True)
            tr_ok = json.loads(orig_tr_bytes.decode("utf-8"))
            tr_ok["unders"][14 * 32 + 5] = "TID_森"
            _write_json(a_ok, rel_tr, tr_ok)
            try:
                pl_ok = mm.analyze_merge(van_dir, t / "a_ok", t / "b_ok")
                out_ok = t / "out_ok"
                out_ok.mkdir()
                res_ok = mm.export_merge(pl_ok, {}, out_ok)
                self.assertIn(rel_tr, res_ok["rel_paths"])
            finally:
                broken_other.unlink(missing_ok=True)

    def test_12_review_r2_p2_decimal_scientific_notation_and_neg_zero_rebuild(self) -> None:
        """Review R2 P2-01: 1e0, 1.2e1, -0e0, 0e0, 1e-500 preserve Decimal type across cross-source rebuild & readback."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            van_dir = _make_custom_vanilla(t / "vanilla", terrains=("Tr005.txt",))
            rel_tr = "GameData/Terrains/Tr005.txt"
            van_tr = json.loads((van_dir / rel_tr).read_text(encoding="utf-8"))
            van_tr["rootSci"] = 0.5
            sc_v = next(s for s in van_tr["submaps"] if s["name"] == "SC11_07")
            sc_v["subSci"] = 0.5
            sc_v["unders"][0]["recSci"] = 0.5
            _write_json(van_dir, rel_tr, van_tr)
            base_txt = (van_dir / rel_tr).read_text(encoding="utf-8")

            # Mod B edits another coord so every case forces cross-source rebuild
            b_obj = copy.deepcopy(van_tr)
            b_obj["unders"][14 * 32 + 5] = "TID_森"
            _write_json(t / "sci_b" / "romfs", rel_tr, b_obj)

            for idx, (tok, exp_dec, exp_signed) in enumerate((
                ("1e0", Decimal("1.0"), False),
                ("1.2e1", Decimal("12.0"), False),
                ("-0e0", Decimal("-0.0"), True),
                ("0e0", Decimal("0.0"), False),
                ("1e-500", Decimal("1E-500"), False),
            )):
                a_txt = (
                    base_txt
                    .replace('"rootSci": 0.5', f'"rootSci": {tok}', 1)
                    .replace('"subSci": 0.5', f'"subSci": {tok}', 1)
                    .replace('"recSci": 0.5', f'"recSci": {tok}', 1)
                )
                a_dir = t / f"sci_a_{idx}"
                _write_bytes(a_dir / "romfs", rel_tr, a_txt.encode("utf-8"))
                pl = mm.analyze_merge(van_dir, a_dir, t / "sci_b")
                self.assertEqual(pl.blocker_count, 0, f"Failed for {tok}: {[b.reason for b in pl.blockers]}")
                self.assertEqual(pl.conflict_count, 0)
                out_d = t / f"sci_out_{idx}"
                out_d.mkdir()
                mm.export_merge(pl, {}, out_d)
                rb = mmt.parse_terrain_strict((out_d / "romfs" / rel_tr).read_bytes(), rel_path=rel_tr, side_label="rb")
                for got in (
                    rb.root_unknown["rootSci"],
                    rb.submaps["SC11_07"].unknown["subSci"],
                    rb.submaps["SC11_07"].unders[(2, 15)]["recSci"],
                ):
                    self.assertIsInstance(got, Decimal, f"Type lost for {tok}: got {type(got)}")
                    self.assertEqual(got, exp_dec)
                    self.assertEqual(got.is_signed(), exp_signed)
                self.assertEqual(rb.unders[14 * 32 + 5], "TID_森")

    def test_13_review_r3_p1_terrain_dir_walk_errors_symlinks_and_strict_tbin_read(self) -> None:
        """Review R3 P1-01 & P1-02: Terrains/ walk error, symlink dir, and vanilla Terrain.bin read error must block."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            van_dir = _make_custom_vanilla(t / "vanilla", terrains=("Tr005.txt",))
            rel_tbin = "GameData/Terrain.bin"
            tbin_van = gb.read_bin(van_dir / rel_tbin)
            tbin_del = copy.deepcopy(tbin_van)
            tbin_del.table("地形属性").rows = [r for r in tbin_del.table("地形属性").rows if r.key != "TID_平地"]
            tbin_del_bytes = gb.write_bin(tbin_del)

            a_empty = t / "r3_a_empty" / "romfs"
            a_empty.mkdir(parents=True, exist_ok=True)
            b_del = t / "r3_b_del" / "romfs"
            _write_bytes(b_del, rel_tbin, tbin_del_bytes)

            # P1-01 Case A: Analysis-stage Terrains/ directory unreadable -> export MUST BLOCK!
            terr_dir = van_dir / "GameData" / "Terrains"
            orig_mode = terr_dir.stat().st_mode
            if os.geteuid() != 0:
                try:
                    os.chmod(terr_dir, 0o000)
                    pl_unreadable = mm.analyze_merge(van_dir, t / "r3_a_empty", t / "r3_b_del")
                    self.assertTrue(pl_unreadable.vanilla_terrain_scan_errors)
                    out_u1 = t / "r3_out_u1"
                    out_u1.mkdir()
                    with self.assertRaises(mm.MergeValidationError) as ctx_u1:
                        mm.export_merge(pl_unreadable, {}, out_u1)
                    self.assertIn("无法遍历", str(ctx_u1.exception))
                    self.assertEqual(list(out_u1.iterdir()), [])
                finally:
                    os.chmod(terr_dir, orig_mode)

            # P1-01 Case B: Validation-stage-only Terrains/ directory walk error -> MUST BLOCK!
            pl_norm = mm.analyze_merge(van_dir, t / "r3_a_empty", t / "r3_b_del")
            orig_walk = os.walk
            walk_calls = {"n": 0}

            def _failing_walk(top, *args, **kwargs):
                if Path(top) == van_dir / "GameData":
                    walk_calls["n"] += 1
                    # First two walks: verify_inputs_unchanged + export_merge van_index; 3rd walk: inside _MergedLayeredView
                    if walk_calls["n"] >= 3:
                        onerror = kwargs.get("onerror")
                        if onerror is not None:
                            err = PermissionError(13, "Permission denied", str(van_dir / "GameData" / "Terrains"))
                            onerror(err)
                        yield (str(top), [], ["Terrain.bin", "Job.bin"])
                        return
                yield from orig_walk(top, *args, **kwargs)

            out_u2 = t / "r3_out_u2"
            out_u2.mkdir()
            with mock.patch("mod_merge.os.walk", side_effect=_failing_walk):
                with self.assertRaises(mm.MergeValidationError) as ctx_u2:
                    mm.export_merge(pl_norm, {}, out_u2)
            self.assertIn("无法遍历", str(ctx_u2.exception))
            self.assertEqual(list(out_u2.iterdir()), [])

            # P1-01 Case C: Vanilla Terrains/ is a valid symlink + delete TID_平地 -> MUST BLOCK!
            van_sym = _make_custom_vanilla(t / "van_sym", terrains=())
            real_terr = t / "external_terrains"
            real_terr.mkdir()
            shutil.copy2(REPO_ROOT / "GameData" / "Terrains" / "Tr005.txt", real_terr / "Tr005.txt")
            shutil.rmtree(van_sym / "GameData" / "Terrains")
            os.symlink(real_terr, van_sym / "GameData" / "Terrains")

            pl_sym = mm.analyze_merge(van_sym, t / "r3_a_empty", t / "r3_b_del")
            self.assertTrue(any("符号链接" in e for e in pl_sym.vanilla_terrain_scan_errors))
            out_sym = t / "r3_out_sym"
            out_sym.mkdir()
            with self.assertRaises(mm.MergeValidationError) as ctx_sym:
                mm.export_merge(pl_sym, {}, out_sym)
            self.assertIn("符号链接", str(ctx_sym.exception))
            self.assertEqual(list(out_sym.iterdir()), [])

            # P1-01 Case D: Non-deleting Terrain.bin edit with symlinked Terrains/ -> STILL SUCCEEDS!
            tbin_stat = copy.deepcopy(tbin_van)
            tbin_stat.table("地形属性").rows[0].values["R"] = (int(tbin_stat.table("地形属性").rows[0].values["R"]) + 1) % 256
            b_stat = t / "r3_b_stat" / "romfs"
            _write_bytes(b_stat, rel_tbin, gb.write_bin(tbin_stat))
            pl_stat = mm.analyze_merge(van_sym, t / "r3_a_empty", t / "r3_b_stat")
            out_stat = t / "r3_out_stat"
            out_stat.mkdir()
            res_stat = mm.export_merge(pl_stat, {}, out_stat)
            self.assertIn(rel_tbin, res_stat["rel_paths"])

            # P1-02 Case E1: Vanilla Terrain.bin read fails ONLY during final validation in export_merge ->
            # build-stage preloaded van_bf still catches TID_平地 deletion and blocks!
            orig_read_bin = gb.read_bin
            van_tbin_path = van_dir / rel_tbin
            tbin_reads = {"n": 0}

            def _fail_late_tbin_read(src):
                if isinstance(src, Path) and src.resolve() == van_tbin_path.resolve():
                    tbin_reads["n"] += 1
                    raise OSError("Simulated late Terrain.bin I/O error")
                return orig_read_bin(src)

            out_p102_a = t / "r3_out_p102_a"
            out_p102_a.mkdir()
            with mock.patch("mod_merge.gb.read_bin", side_effect=_fail_late_tbin_read):
                with self.assertRaises(mm.MergeValidationError) as ctx_p102_a:
                    mm.export_merge(pl_norm, {}, out_p102_a)
            self.assertIn("TID_平地", str(ctx_p102_a.exception))
            self.assertEqual(list(out_p102_a.iterdir()), [])

            # P1-02 Case E2: Direct validate_merged_outputs_standalone (no preloaded vanilla_bins) when
            # reading vanilla Terrain.bin raises OSError -> MUST fail closed (NOT silently skip)!
            with mock.patch("mod_merge.gb.read_bin", side_effect=_fail_late_tbin_read):
                with self.assertRaises(mm.MergeValidationError) as ctx_p102_b:
                    mm.validate_merged_outputs_standalone(
                        pl_norm,
                        {rel_tbin: (tbin_del_bytes, tbin_del)},
                    )
            self.assertIn("读取或解析原版 GameData/Terrain.bin 失败", str(ctx_p102_b.exception))


class TerrainMergeGuiSmokeTests(unittest.TestCase):
    def setUp(self) -> None:
        if not _has_terrain_fixtures():
            self.skipTest("Local vanilla GameData/Terrains or Terrain.bin/MSBT fixtures missing")

    def _fail_unexpected_modal(self, name: str):
        def _boom(*args, **kwargs):
            raise AssertionError(f"Unexpected modal dialog {name} called with args={args!r}")
        return _boom

    def _pump_tk(self, app: tk.Misc) -> None:
        # Use non-blocking Tcl dooneevent(DONT_WAIT) so consecutive Tk roots on macOS never block in AppKit.
        flags = tk._tkinter.ALL_EVENTS | tk._tkinter.DONT_WAIT
        for _ in range(64):
            if not app.tk.dooneevent(flags):
                break

    def _wait_idle(self, app: tk.Misc, frame, timeout: float = 20.0) -> None:
        deadline = time.monotonic() + timeout
        while frame._is_busy():
            if time.monotonic() > deadline:
                raise AssertionError("Timed out waiting for background analysis/export worker")
            self._pump_tk(app)
            time.sleep(0.02)
        self._pump_tk(app)

    def test_gui_mixed_bin_msbt_terrain_workflow_filters_batch_undo_blocker_stale_and_draft_safety(self) -> None:
        """GUI smoke: mixed BIN+MSBT+Terrain, search/filter, batch+undo, hidden conflict & blocker, stale guard, draft safety."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            bf_van = gb.read_bin(REPO_ROOT / "GameData" / "BattleField.bin")
            sc11_row = next(r for r in bf_van.table("戦場").rows if r.key == "SC11_07")
            sc11_dispos = f"{sc11_row.values['配置名']}.bin"

            van_dir = _make_custom_vanilla(
                t / "vanilla",
                terrains=("Tr005.txt",),
                include_dispos=(sc11_dispos,),
            )
            rel_tr = "GameData/Terrains/Tr005.txt"
            rel_bin = "GameData/Job.bin"
            rel_msbt = "Msg/CNzh/Job.msbt.zst"

            van_tr = json.loads((van_dir / rel_tr).read_text(encoding="utf-8"))
            van_job = gb.read_bin(van_dir / rel_bin)
            j1 = van_job.table("兵種").rows[0].key
            base_mov = int(van_job.table("兵種").rows[0].values["移動"])
            van_msbt = msbt.load_doc_bytes((van_dir / rel_msbt).read_bytes(), compressed=True)
            lbl0 = sorted(van_msbt.labels)[0]

            active_mod = t / "active_mod" / "romfs"
            _write_json(active_mod, rel_tr, van_tr)

            mod_a = t / "mod_a" / "romfs"
            mod_b = t / "mod_b" / "romfs"

            # BIN conflict
            ja = copy.deepcopy(van_job)
            jb = copy.deepcopy(van_job)
            ja.table("兵種").rows[0].values["移動"] = base_mov + 1
            jb.table("兵種").rows[0].values["移動"] = base_mov + 2
            _write_bytes(mod_a, rel_bin, gb.write_bin(ja))
            _write_bytes(mod_b, rel_bin, gb.write_bin(jb))

            # MSBT conflict
            ma_m = copy.deepcopy(van_msbt)
            mb_m = copy.deepcopy(van_msbt)
            ma_m.txt_entries[ma_m.labels[lbl0]] = "职业A".encode("utf-8") + b"\x00"
            mb_m.txt_entries[mb_m.labels[lbl0]] = "职业B".encode("utf-8") + b"\x00"
            _write_bytes(mod_a, rel_msbt, msb.compress_msbt_doc(ma_m))
            _write_bytes(mod_b, rel_msbt, msb.compress_msbt_doc(mb_m))

            # Terrain: 2 auto + 2 conflicts (existing (2,15) AND newly added override (6,14) to test 不保留新增覆盖!)
            tr_a = copy.deepcopy(van_tr)
            tr_b = copy.deepcopy(van_tr)
            tr_a["unders"][14 * 32 + 5] = "TID_森"
            _set_submap_record(tr_a, "SC11_07", "unders", 2, 15, "TID_宝箱_左")
            _set_submap_record(tr_a, "SC11_07", "unders", 6, 14, "TID_宝箱_上")
            _set_submap_record(tr_b, "SC11_07", "unders", 2, 15, "TID_宝箱_下")
            _set_submap_record(tr_b, "SC11_07", "unders", 6, 14, "TID_宝箱_右")
            tr_b["unders"][14 * 32 + 7] = "TID_壁"
            _write_json(mod_a, rel_tr, tr_a)
            _write_json(mod_b, rel_tr, tr_b)

            try:
                app = mv.ModViewerApp(vanilla_dir=van_dir, mod_dir=active_mod, initial_mode="map_edit")
            except tk.TclError as exc:
                self.skipTest(f"Tk display unavailable: {exc}")

            try:
                app.withdraw()
                app.update_idletasks()
                # Make unsaved draft edit in MapConfig editor (must remain untouched!)
                assert app._map_editor is not None and app._map_editor.session is not None
                sc11 = app._map_editor.session.stage_by_id("SC11_07")
                self.assertIsNotNone(sc11)
                assert sc11 is not None
                app._map_editor.session.add_chest(sc11, 10, 14, "TID_宝箱_上")
                self.assertTrue(app._map_editor.session.has_unsaved_changes())

                app._select_mode("merge")
                app.update_idletasks()
                frame = app._merge_frame
                assert frame is not None

                frame.set_mod_a(t / "mod_a")
                frame.set_mod_b(t / "mod_b")
                with mock.patch("mod_merge_ui.messagebox.showerror", side_effect=self._fail_unexpected_modal("showerror")):
                    self.assertTrue(frame.start_analysis())
                    self._wait_idle(app, frame)

                assert frame._plan is not None
                # 1 BIN + 1 MSBT + 2 Terrain = 4 conflicts, 2 auto terrain
                self.assertEqual(frame._plan.conflict_count, 4)
                self.assertEqual(frame._plan.auto_count, 2)
                self.assertIn("4 / 4", str(frame._sum_conflict_lbl.cget("text")))
                self.assertEqual(str(frame._export_btn.cget("state")), "disabled")

                cid_bin = mm.make_conflict_id(rel_bin, "兵種", "", f"key:{j1}", "移動")
                cid_msbt = mm.make_conflict_id(rel_msbt, "MSBT", "", lbl0, "text")
                cid_tr_exist = mm.make_conflict_id(rel_tr, "Terrain", "sub:SC11_07", "cell:2,15", "unders")
                cid_tr_add = mm.make_conflict_id(rel_tr, "Terrain", "sub:SC11_07", "cell:6,14", "unders")

                # Verify keyword searches: submap raw name, coord, Chinese name, raw TID
                for kw, must_contain in (
                    ("SC11_07", cid_tr_exist),
                    ("(2,15)", cid_tr_exist),
                    ("宝箱", cid_tr_exist),
                    ("TID_宝箱_下", cid_tr_exist),
                ):
                    frame._keyword_var.set(kw)
                    frame._refresh_item_tree()
                    self.assertIn(must_contain, frame.item_tree.get_children())

                # Filter only conflicts + keyword "TID_宝箱_下" -> only cid_tr_exist visible
                frame._only_conflicts_var.set(True)
                frame._keyword_var.set("TID_宝箱_下")
                frame._refresh_item_tree()
                self.assertEqual(list(frame.item_tree.get_children()), [cid_tr_exist])

                # Apply B to cid_tr_exist -> hidden conflicts keep export disabled!
                frame.item_tree.selection_set((cid_tr_exist,))
                frame._on_item_select()
                self.assertEqual(frame.apply_choice_to_selection(mm.CHOICE_B), 1)
                self.assertEqual(str(frame._export_btn.cget("state")), "disabled")
                self.assertIn("3 / 4", str(frame._sum_conflict_lbl.cget("text")))

                # Clear filter, batch-select cid_tr_add + cid_msbt -> apply BASE
                frame._keyword_var.set("")
                frame._only_conflicts_var.set(False)
                frame._refresh_item_tree()
                frame.item_tree.selection_set((cid_tr_add, cid_msbt))
                frame._on_item_select()
                self.assertEqual(frame.apply_choice_to_selection(mm.CHOICE_BASE), 2)
                # Terrain added-override BASE choice shows 不保留新增覆盖 (NOT MSBT wording!)
                tr_add_vals = frame.item_tree.item(cid_tr_add, "values")
                self.assertEqual(tr_add_vals[8], mmt.TERRAIN_DROP_ADDED_DISPLAY)

                # Detail panel on cid_tr_add shows 不保留新增覆盖 + base inheritance explanation
                frame.item_tree.selection_set((cid_tr_add,))
                frame._on_item_select()
                det_add = frame.detail_text.get("1.0", "end")
                self.assertIn(mmt.TERRAIN_DROP_ADDED_DISPLAY, det_add)
                self.assertIn("沿用合并后的基础层", det_add)

                # Resolve BIN conflict -> export enabled, then undo BIN -> disabled again
                frame.item_tree.selection_set((cid_bin,))
                frame._on_item_select()
                frame.apply_choice_to_selection(mm.CHOICE_A)
                self.assertEqual(str(frame._export_btn.cget("state")), "normal")
                frame.clear_choice_on_selection()
                self.assertEqual(str(frame._export_btn.cget("state")), "disabled")
                frame.apply_choice_to_selection(mm.CHOICE_A)
                self.assertEqual(str(frame._export_btn.cget("state")), "normal")

                # Stale source terrain modification -> export fails, requires re-analysis, preserves choices!
                tr_a_stale = copy.deepcopy(tr_a)
                tr_a_stale["unders"][0] = "TID_山"
                _write_json(mod_a, rel_tr, tr_a_stale)

                out_stale = t / "gui_out_stale"
                out_stale.mkdir()
                errs: list[tuple[str, str]] = []
                with (
                    mock.patch("mod_merge_ui.filedialog.askdirectory", return_value=str(out_stale)),
                    mock.patch("mod_merge_ui.messagebox.askokcancel", return_value=True),
                    mock.patch("mod_merge_ui.messagebox.showerror", side_effect=lambda title, msg, **_kw: errs.append((title, msg))),
                    mock.patch("mod_merge_ui.messagebox.showinfo", side_effect=self._fail_unexpected_modal("showinfo")),
                ):
                    self.assertTrue(frame.export_merged_romfs())
                    self._wait_idle(app, frame)
                self.assertEqual(len(errs), 1)
                self.assertIn("重新点击「分析」", errs[0][1])
                self.assertEqual(list(out_stale.iterdir()), [])
                self.assertEqual(
                    frame._choices,
                    {
                        cid_tr_exist: mm.CHOICE_B,
                        cid_tr_add: mm.CHOICE_BASE,
                        cid_msbt: mm.CHOICE_BASE,
                        cid_bin: mm.CHOICE_A,
                    },
                )

                # Re-analyze and export cleanly!
                with mock.patch("mod_merge_ui.messagebox.showerror", side_effect=self._fail_unexpected_modal("showerror")):
                    self.assertTrue(frame.start_analysis())
                    self._wait_idle(app, frame)
                frame.item_tree.selection_set((cid_tr_exist,))
                frame._on_item_select()
                frame.apply_choice_to_selection(mm.CHOICE_B)
                frame.item_tree.selection_set((cid_tr_add, cid_msbt))
                frame._on_item_select()
                frame.apply_choice_to_selection(mm.CHOICE_BASE)
                frame.item_tree.selection_set((cid_bin,))
                frame._on_item_select()
                frame.apply_choice_to_selection(mm.CHOICE_A)

                out_ok = t / "gui_out_ok"
                out_ok.mkdir()
                infos: list[tuple[str, str]] = []
                with (
                    mock.patch("mod_merge_ui.filedialog.askdirectory", return_value=str(out_ok)),
                    mock.patch("mod_merge_ui.messagebox.askokcancel", return_value=True),
                    mock.patch("mod_merge_ui.messagebox.showinfo", side_effect=lambda title, msg, **_kw: infos.append((title, msg))),
                    mock.patch("mod_merge_ui.messagebox.showerror", side_effect=self._fail_unexpected_modal("showerror")),
                ):
                    self.assertTrue(frame.export_merged_romfs())
                    self._wait_idle(app, frame)
                self.assertEqual(len(infos), 1)
                rb_tr = json.loads((out_ok / "romfs" / rel_tr).read_text(encoding="utf-8"))
                self.assertEqual(rb_tr["unders"][0], "TID_山")
                self.assertEqual(rb_tr["unders"][14 * 32 + 5], "TID_森")
                self.assertEqual(rb_tr["unders"][14 * 32 + 7], "TID_壁")
                rb_sc = next(s for s in rb_tr["submaps"] if s["name"] == "SC11_07")
                rb_sc_u = {(r["x"], r["z"]): r["tid"] for r in rb_sc["unders"]}
                self.assertEqual(rb_sc_u[(2, 15)], "TID_宝箱_下")
                self.assertNotIn((6, 14), rb_sc_u)

                # Blocker disables export even when all conflicts are resolved
                _write_bytes(mod_a, "GameData/Terrains/Bad.txt", b"{broken")
                with mock.patch("mod_merge_ui.messagebox.showerror", side_effect=self._fail_unexpected_modal("showerror")):
                    self.assertTrue(frame.start_analysis())
                    self._wait_idle(app, frame)
                assert frame._plan is not None
                self.assertGreater(frame._plan.blocker_count, 0)
                self.assertEqual(str(frame._export_btn.cget("state")), "disabled")

                # Unsaved MapConfig editor draft completely untouched!
                self.assertTrue(app._map_editor.session.has_unsaved_changes())
                draft_chests, _ = app._map_editor.session.stage_chests(sc11)
                self.assertTrue(any((c["x"], c["z"]) == (10, 14) for c in draft_chests))

                # Review R1 P2-02 GUI check: 8 distinct unknown TIDs + 1,024 cells -> compact banner,
                # scrollable warnings dialog, and export notice showing total count & omitted count!
                (mod_a / "GameData" / "Terrains" / "Bad.txt").unlink()
                bulk_tids = [f"TID_GUI_UNK_{i % 8}" for i in range(1024)]
                _write_json(
                    mod_a,
                    "GameData/Terrains/GuiBulkWarn.txt",
                    {"width": 32, "height": 32, "unders": bulk_tids, "uppers": [""] * 1024, "submaps": []},
                )
                with mock.patch("mod_merge_ui.messagebox.showerror", side_effect=self._fail_unexpected_modal("showerror")):
                    self.assertTrue(frame.start_analysis())
                    self._wait_idle(app, frame)
                assert frame._plan is not None
                self.assertEqual(len(frame._plan.warnings), 8)
                self.assertEqual(len(frame._plan.warning_details), 1024)
                banner_txt = str(frame._baseline_notice_lbl.cget("text"))
                self.assertLess(len(banner_txt), 700)
                self.assertIn("共 8 项", banner_txt)
                self.assertTrue(bool(frame._btn_view_warnings.winfo_manager()))

                # Open scrollable warnings dialog & verify full details
                before_w = set(frame.winfo_children())
                frame._open_warnings_dialog()
                app.update_idletasks()
                popups = [w for w in frame.winfo_children() if w not in before_w and isinstance(w, tk.Toplevel)]
                self.assertEqual(len(popups), 1)
                p_texts = [w for w in popups[0].winfo_children() if isinstance(w, tk.Text)]
                self.assertEqual(len(p_texts), 1)
                w_content = p_texts[0].get("1.0", "end")
                self.assertIn("共 8 项", w_content)
                self.assertIn("共 1024 条", w_content)
                popups[0].withdraw()
                popups[0].destroy()
                app.update_idletasks()

                # Resolve conflicts and verify export completion notice shows total warning count (8) & omitted count (2)
                frame.item_tree.selection_set((cid_tr_exist,))
                frame._on_item_select()
                frame.apply_choice_to_selection(mm.CHOICE_B)
                frame.item_tree.selection_set((cid_tr_add, cid_msbt))
                frame._on_item_select()
                frame.apply_choice_to_selection(mm.CHOICE_BASE)
                frame.item_tree.selection_set((cid_bin,))
                frame._on_item_select()
                frame.apply_choice_to_selection(mm.CHOICE_A)

                out_warn_gui = t / "gui_out_bulk_warn"
                out_warn_gui.mkdir()
                infos2: list[tuple[str, str]] = []
                with (
                    mock.patch("mod_merge_ui.filedialog.askdirectory", return_value=str(out_warn_gui)),
                    mock.patch("mod_merge_ui.messagebox.askokcancel", return_value=True),
                    mock.patch("mod_merge_ui.messagebox.showinfo", side_effect=lambda title, msg, **_kw: infos2.append((title, msg))),
                    mock.patch("mod_merge_ui.messagebox.showerror", side_effect=self._fail_unexpected_modal("showerror")),
                ):
                    self.assertTrue(frame.export_merged_romfs())
                    self._wait_idle(app, frame)
                self.assertEqual(len(infos2), 1)
                self.assertIn("共 8 条", infos2[0][1])
                self.assertIn("其余 2 条警告已省略", infos2[0][1])
                # Review R3 P3-01: after exporting the same 8 warnings, banner & button MUST NOT double-count to 16!
                self.assertIn("查看全部警告 (8)", str(frame._btn_view_warnings.cget("text")))
                banner_after_bulk = str(frame._baseline_notice_lbl.cget("text"))
                self.assertIn("最近导出警告（共 8 项", banner_after_bulk)
                self.assertNotIn("共 16 项", banner_after_bulk)

                # Review R3 P3-01: unknown-TID conflict resolved to BASE -> analysis=1 warning, export=0 warnings!
                (mod_a / "GameData" / "Terrains" / "GuiBulkWarn.txt").unlink()
                tr_unk_a = copy.deepcopy(tr_a_stale)
                tr_unk_b = copy.deepcopy(tr_b)
                tr_unk_a["unders"][1] = "TID_CONFLICT_UNK_ONLY_A"
                tr_unk_b["unders"][1] = "TID_森"
                _write_json(mod_a, rel_tr, tr_unk_a)
                _write_json(mod_b, rel_tr, tr_unk_b)
                with mock.patch("mod_merge_ui.messagebox.showerror", side_effect=self._fail_unexpected_modal("showerror")):
                    self.assertTrue(frame.start_analysis())
                    self._wait_idle(app, frame)
                assert frame._plan is not None
                self.assertEqual(len(frame._plan.warnings), 1)
                self.assertIn("查看全部警告 (1)", str(frame._btn_view_warnings.cget("text")))
                cid_unk = mm.make_conflict_id(rel_tr, "Terrain", "base", "cell:1,0", "unders")
                frame.item_tree.selection_set((cid_tr_exist,))
                frame._on_item_select()
                frame.apply_choice_to_selection(mm.CHOICE_B)
                frame.item_tree.selection_set((cid_tr_add, cid_msbt, cid_unk))
                frame._on_item_select()
                frame.apply_choice_to_selection(mm.CHOICE_BASE)
                frame.item_tree.selection_set((cid_bin,))
                frame._on_item_select()
                frame.apply_choice_to_selection(mm.CHOICE_A)

                out_resolved_unk = t / "gui_out_resolved_unk"
                out_resolved_unk.mkdir()
                infos_runk: list[tuple[str, str]] = []
                with (
                    mock.patch("mod_merge_ui.filedialog.askdirectory", return_value=str(out_resolved_unk)),
                    mock.patch("mod_merge_ui.messagebox.askokcancel", return_value=True),
                    mock.patch("mod_merge_ui.messagebox.showinfo", side_effect=lambda title, msg, **_kw: infos_runk.append((title, msg))),
                    mock.patch("mod_merge_ui.messagebox.showerror", side_effect=self._fail_unexpected_modal("showerror")),
                ):
                    self.assertTrue(frame.export_merged_romfs())
                    self._wait_idle(app, frame)
                self.assertEqual(len(infos_runk), 1)
                self.assertIn("最近导出 0 项警告", str(frame._baseline_notice_lbl.cget("text")))

                # Restore clean tr_a_stale / tr_b for export-only warnings test
                _write_json(mod_a, rel_tr, tr_a_stale)
                _write_json(mod_b, rel_tr, tr_b)

                # Review R2 P3-01: export-only warnings (0 analysis warnings, 8 export warnings) MUST show button,
                # open dialog with export warnings, and clear stale export warnings on re-analysis!
                with mock.patch("mod_merge_ui.messagebox.showerror", side_effect=self._fail_unexpected_modal("showerror")):
                    self.assertTrue(frame.start_analysis())
                    self._wait_idle(app, frame)
                assert frame._plan is not None
                self.assertEqual(frame._plan.warnings, [])
                self.assertIsNone(frame._last_export_result)
                self.assertFalse(bool(frame._btn_view_warnings.winfo_manager()))

                frame.item_tree.selection_set((cid_tr_exist,))
                frame._on_item_select()
                frame.apply_choice_to_selection(mm.CHOICE_B)
                frame.item_tree.selection_set((cid_tr_add, cid_msbt))
                frame._on_item_select()
                frame.apply_choice_to_selection(mm.CHOICE_BASE)
                frame.item_tree.selection_set((cid_bin,))
                frame._on_item_select()
                frame.apply_choice_to_selection(mm.CHOICE_A)

                export_only_warns = [f"历史缺失引用警告 #{i}" for i in range(1, 9)]
                out_exp_w = t / "gui_out_exp_only_warns"
                out_exp_w.mkdir()
                infos3: list[tuple[str, str]] = []
                with (
                    mock.patch("mod_merge_validate.validate_merged_outputs_standalone", return_value=export_only_warns),
                    mock.patch("mod_merge_ui.filedialog.askdirectory", return_value=str(out_exp_w)),
                    mock.patch("mod_merge_ui.messagebox.askokcancel", return_value=True),
                    mock.patch("mod_merge_ui.messagebox.showinfo", side_effect=lambda title, msg, **_kw: infos3.append((title, msg))),
                    mock.patch("mod_merge_ui.messagebox.showerror", side_effect=self._fail_unexpected_modal("showerror")),
                ):
                    self.assertTrue(frame.export_merged_romfs())
                    self._wait_idle(app, frame)
                self.assertEqual(len(infos3), 1)
                self.assertIn("共 8 条", infos3[0][1])
                self.assertTrue(bool(frame._btn_view_warnings.winfo_manager()))
                self.assertIn("查看全部警告 (8)", str(frame._btn_view_warnings.cget("text")))

                # Re-analyze clears stale _last_export_result & hides button!
                with mock.patch("mod_merge_ui.messagebox.showerror", side_effect=self._fail_unexpected_modal("showerror")):
                    self.assertTrue(frame.start_analysis())
                    self._wait_idle(app, frame)
                self.assertIsNone(frame._last_export_result)
                self.assertFalse(bool(frame._btn_view_warnings.winfo_manager()))
            finally:
                try:
                    if app.winfo_exists():
                        app.destroy()
                except tk.TclError:
                    pass


if __name__ == "__main__":
    unittest.main()
