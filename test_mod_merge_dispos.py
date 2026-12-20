"""test_mod_merge_dispos.py - Phase 3G Dispos 3-way merge acceptance & regression tests."""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import shutil
import tempfile
import threading
import time
import unittest
from unittest import mock

import gamedata_bin as gb
import map_config as mc
import mod_merge as mm
import mod_merge_bin_structure as mmbs
import mod_merge_dispos as mmd
import mod_merge_plan as mmp

ROOT = Path(__file__).resolve().parent
VAN_GD = ROOT / "GameData"
DISPOS_DIR = VAN_GD / "Dispos"


def _sha256_tree(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            out[p.relative_to(root).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def _write_bin(mod_root: Path, gd_rel: str, bf: gb.BinFile) -> Path:
    dest = mod_root / "GameData" / gd_rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(gb.write_bin(bf))
    return dest


def _get_group(bf: gb.BinFile, gname: str) -> gb.Group:
    tbl = bf.table("配置")
    assert tbl is not None
    return next(g for g in tbl.groups if g.name == gname)


def _get_row_er(grp: gb.Group, excel_row: int) -> gb.Row:
    return next(r for r in grp.rows if r.excel_row == excel_row)


def _make_mini_vanilla(van_root: Path, gd_rels: tuple[str, ...]) -> None:
    for rel in gd_rels:
        src = VAN_GD / rel
        if not src.is_file():
            continue
        dst = van_root / "GameData" / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)


def _clone_flat_row(tbl: gb.Table, src_key: str, new_key: str, *, idx: int, excel_row: int) -> gb.Row:
    src = next(r for r in tbl.rows if r.key == src_key)
    row = copy.deepcopy(src)
    row.key = new_key
    row.idx = idx
    row.excel_row = excel_row
    return row


def _clone_dispos_row(src: gb.Row, *, new_excel_row: int, new_idx: int) -> gb.Row:
    row = copy.deepcopy(src)
    row.excel_row = new_excel_row
    row.idx = new_idx
    return row


class TestModMergeDispos(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.has_vanilla = (DISPOS_DIR / "SC13_11.bin").is_file() and (VAN_GD / "Person.bin").is_file()

    def _require_vanilla(self) -> None:
        if not self.has_vanilla:
            self.skipTest("Local vanilla GameData/Dispos fixtures not present")

    # ------------------------------------------------------------------
    # Group 1: Main example, twice readback, swap, revert, MapConfigSession, 171 vanilla scan
    # ------------------------------------------------------------------
    def test_01_main_example_twice_readback_swap_revert_and_map_config(self) -> None:
        self._require_vanilla()
        orig_bf = gb.read_bin(DISPOS_DIR / "SC13_11.bin")

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            mod_a = t / "ModA"
            mod_b = t / "ModB"
            ba = copy.deepcopy(orig_bf)
            bb = copy.deepcopy(orig_bf)
            ea = _get_group(ba, "Enemy")
            eb = _get_group(bb, "Enemy")
            _get_row_er(ea, 23).values["レベル"] = 12
            _get_row_er(ea, 27).values["レベル"] = 13
            _get_row_er(eb, 24).values["向き"] = 2
            _get_row_er(eb, 27).values["レベル"] = 15
            _write_bin(mod_a, "Dispos/SC13_11.bin", ba)
            _write_bin(mod_b, "Dispos/SC13_11.bin", bb)

            # Build manual expected BinFiles independently
            exp_b_bf = copy.deepcopy(orig_bf)
            eb_exp = _get_group(exp_b_bf, "Enemy")
            _get_row_er(eb_exp, 23).values["レベル"] = 12
            _get_row_er(eb_exp, 24).values["向き"] = 2
            _get_row_er(eb_exp, 27).values["レベル"] = 15
            exp_base_bf = copy.deepcopy(exp_b_bf)
            _get_row_er(_get_group(exp_base_bf, "Enemy"), 27).values["レベル"] = 0

            digest_a_before = _sha256_tree(mod_a)
            digest_b_before = _sha256_tree(mod_b)

            plan = mm.analyze_merge(ROOT, mod_a, mod_b)
            self.assertEqual((plan.auto_count, plan.conflict_count, plan.blocker_count), (2, 1, 0))
            cid = next(iter(plan.conflicts))
            self.assertTrue(mmd.is_dispos_conflict_id(cid))
            self.assertIn("er:27", cid)
            self.assertIn("Enemy", cid)
            self.assertNotIn("idx", cid)

            # Unresolved choice must block export
            out_empty = t / "out_empty"
            out_empty.mkdir()
            with self.assertRaises(mm.MergeConflictUnresolvedError):
                mm.export_merge(plan, {}, out_empty)
            self.assertEqual(list(out_empty.iterdir()), [])

            # Export choosing B then re-export choosing BASE using the same plan
            out_b = t / "out_b"
            out_base = t / "out_base"
            out_b.mkdir()
            out_base.mkdir()
            res_b = mm.export_merge(plan, {cid: mm.CHOICE_B}, out_b)
            res_base = mm.export_merge(plan, {cid: mm.CHOICE_BASE}, out_base)
            self.assertEqual(res_b["written_count"], 1)
            self.assertEqual(res_base["written_count"], 1)

            rb_b = gb.read_bin(out_b / "romfs/GameData/Dispos/SC13_11.bin")
            rb_base = gb.read_bin(out_base / "romfs/GameData/Dispos/SC13_11.bin")
            self.assertTrue(mmbs.bins_structurally_equal_exact(exp_b_bf, rb_b))
            self.assertTrue(mmbs.bins_structurally_equal_exact(exp_base_bf, rb_base))

            # Verify 8 groups, 6 Enemy rows, and ONLY row 27 レベル differs between the two outputs
            self.assertEqual(len(rb_b.table("配置").groups), 8)
            self.assertEqual(len(_get_group(rb_b, "Enemy").rows), 6)
            diff_fields = []
            for gb1, gb2 in zip(rb_b.table("配置").groups, rb_base.table("配置").groups):
                self.assertEqual(gb1.name, gb2.name)
                for r1, r2 in zip(gb1.rows, gb2.rows):
                    for fn in mmd.ALL_DISPOS_FIELDS:
                        if not mmbs.values_equal_exact(r1.values.get(fn), r2.values.get(fn)):
                            diff_fields.append((gb1.name, r1.excel_row, fn, r1.values.get(fn), r2.values.get(fn)))
            self.assertEqual(diff_fields, [("Enemy", 27, "レベル", 15, 0)])

            # MapConfigSession reload check via BattleField.bin::戦場 配置名 == SC13_11
            for out_dir, exp_lv27 in ((out_b, 15), (out_base, 0)):
                sess = mc.MapConfigSession(ROOT, out_dir / "romfs")
                stage = next(s for s in sess.stages() if s.dispos_name == "SC13_11")
                grps = sess.dispos_groups(stage)
                self.assertEqual(len(grps), 8)
                e_grp = next(g for g in grps if g.name == "Enemy")
                self.assertEqual(len(e_grp.rows), 6)
                self.assertEqual(_get_row_er(e_grp, 23).values["レベル"], 12)
                self.assertEqual(_get_row_er(e_grp, 24).values["向き"], 2)
                self.assertEqual(_get_row_er(e_grp, 27).values["レベル"], exp_lv27)

            # A/B swap yields identical conflict ID & semantic result when choices are swapped
            plan_sw = mm.analyze_merge(ROOT, mod_b, mod_a)
            self.assertEqual((plan_sw.auto_count, plan_sw.conflict_count, plan_sw.blocker_count), (2, 1, 0))
            cid_sw = next(iter(plan_sw.conflicts))
            self.assertEqual(cid_sw, cid)
            out_sw_a = t / "out_sw_a"
            out_sw_a.mkdir()
            mm.export_merge(plan_sw, {cid_sw: mm.CHOICE_A}, out_sw_a)
            rb_sw_a = gb.read_bin(out_sw_a / "romfs/GameData/Dispos/SC13_11.bin")
            self.assertTrue(mmbs.bins_structurally_equal_exact(exp_b_bf, rb_sw_a))

            # Conflict-only on row 27, choosing BASE -> omitted & reverted_paths
            ca = t / "OnlyA"
            cb = t / "OnlyB"
            ba2 = copy.deepcopy(orig_bf)
            bb2 = copy.deepcopy(orig_bf)
            _get_row_er(_get_group(ba2, "Enemy"), 27).values["レベル"] = 13
            _get_row_er(_get_group(bb2, "Enemy"), 27).values["レベル"] = 15
            _write_bin(ca, "Dispos/SC13_11.bin", ba2)
            _write_bin(cb, "Dispos/SC13_11.bin", bb2)
            plan_only = mm.analyze_merge(ROOT, ca, cb)
            self.assertEqual((plan_only.auto_count, plan_only.conflict_count, plan_only.blocker_count), (0, 1, 0))
            cid_only = next(iter(plan_only.conflicts))
            out_rev = t / "out_rev"
            out_rev.mkdir()
            res_rev = mm.export_merge(plan_only, {cid_only: mm.CHOICE_BASE}, out_rev)
            self.assertEqual(res_rev["reverted_paths"], ["GameData/Dispos/SC13_11.bin"])
            self.assertFalse((out_rev / "romfs/GameData/Dispos/SC13_11.bin").exists())

            # Input directories SHA-256 unchanged
            self.assertEqual(_sha256_tree(mod_a), digest_a_before)
            self.assertEqual(_sha256_tree(mod_b), digest_b_before)

    def test_02_all_171_vanilla_dispos_identity_and_fidelity(self) -> None:
        self._require_vanilla()
        files = sorted(DISPOS_DIR.glob("*.bin"))
        self.assertEqual(len(files), 171)
        total_groups = total_rows = empty_groups = empty_pid_rows = dup_pid_groups = 0
        # Check exact 42-field partition
        self.assertEqual(len(mmd.ALL_DISPOS_FIELDS), 42)
        seen_f: list[str] = []
        for _uid, _uk, _ul, mfields in mmd.DISPOS_DECISION_UNITS:
            seen_f.extend(mfields)
        self.assertEqual(len(seen_f), 42)
        self.assertEqual(len(set(seen_f)), 42)

        for f in files:
            bf = gb.read_bin(f)
            tbl, blks = mmd.validate_dispos_bin_structure(bf, "原版", f"GameData/Dispos/{f.name}")
            self.assertIsNotNone(tbl, f.name)
            self.assertEqual(blks, [], f"{f.name}: {blks}")
            self.assertTrue(mmd.dispos_indices_valid(bf), f.name)
            assert tbl is not None
            for g in tbl.groups:
                total_groups += 1
                if not g.rows:
                    empty_groups += 1
                pids = []
                for r in g.rows:
                    total_rows += 1
                    pid = r.values.get("個人", "")
                    pids.append(pid)
                    if not pid:
                        empty_pid_rows += 1
                if len(pids) != len(set(pids)):
                    dup_pid_groups += 1

        self.assertEqual(total_groups, 1415)
        self.assertEqual(total_rows, 6715)
        self.assertEqual(empty_groups, 15)
        self.assertEqual(empty_pid_rows, 875)
        self.assertEqual(dup_pid_groups, 743)

        # Verify self-merge preserves empty groups, dup PIDs, and empty PIDs verbatim
        empty_grp_file = next(
            f for f in files if any(not g.rows for g in gb.read_bin(f).table("配置").groups)
        )
        ebf = gb.read_bin(empty_grp_file)
        blob, info = mmd.merge_dispos_three_way(
            ebf, ebf, ebf, rel_path=f"GameData/Dispos/{empty_grp_file.name}", return_bin_file=True
        )
        self.assertEqual(info["conflicts"], [])
        self.assertTrue(info["omitted"])
        self.assertIsNotNone(blob)
        self.assertTrue(mmbs.bins_structurally_equal_exact(ebf, gb.read_bin(blob)))

    # ------------------------------------------------------------------
    # Group 2: Duplicate PID, composite units, AI compound args, PID replace
    # ------------------------------------------------------------------
    def test_03_sc00_04_duplicate_pid_independent_merge_and_shift(self) -> None:
        self._require_vanilla()
        src = DISPOS_DIR / "SC00_04.bin"
        if not src.is_file():
            self.skipTest("SC00_04.bin not present")
        orig = gb.read_bin(src)

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            # 1. Separate edits on duplicate-PID rows 25 and 26 -> auto-preserved
            ma1, mb1 = t / "a1", t / "b1"
            ba, bb = copy.deepcopy(orig), copy.deepcopy(orig)
            _get_row_er(_get_group(ba, "Reinforcement1_1"), 25).values["レベル"] = 7
            _get_row_er(_get_group(bb, "Reinforcement1_1"), 26).values["レベル"] = 9
            _write_bin(ma1, "Dispos/SC00_04.bin", ba)
            _write_bin(mb1, "Dispos/SC00_04.bin", bb)
            plan1 = mm.analyze_merge(ROOT, ma1, mb1)
            self.assertEqual((plan1.auto_count, plan1.conflict_count, plan1.blocker_count), (2, 0, 0))
            out1 = t / "out1"
            out1.mkdir()
            mm.export_merge(plan1, {}, out1)
            rb1 = _get_group(gb.read_bin(out1 / "romfs/GameData/Dispos/SC00_04.bin"), "Reinforcement1_1")
            self.assertEqual(_get_row_er(rb1, 25).values["レベル"], 7)
            self.assertEqual(_get_row_er(rb1, 26).values["レベル"], 9)

            # 2. Divergent edits on BOTH rows -> 2 independent conflicts, pick A for 25 and B for 26
            ma2, mb2 = t / "a2", t / "b2"
            ba2, bb2 = copy.deepcopy(orig), copy.deepcopy(orig)
            _get_row_er(_get_group(ba2, "Reinforcement1_1"), 25).values["レベル"] = 11
            _get_row_er(_get_group(bb2, "Reinforcement1_1"), 25).values["レベル"] = 12
            _get_row_er(_get_group(ba2, "Reinforcement1_1"), 26).values["レベル"] = 13
            _get_row_er(_get_group(bb2, "Reinforcement1_1"), 26).values["レベル"] = 14
            _write_bin(ma2, "Dispos/SC00_04.bin", ba2)
            _write_bin(mb2, "Dispos/SC00_04.bin", bb2)
            plan2 = mm.analyze_merge(ROOT, ma2, mb2)
            self.assertEqual((plan2.auto_count, plan2.conflict_count, plan2.blocker_count), (0, 2, 0))
            cid25 = mmd.make_dispos_conflict_id("GameData/Dispos/SC00_04.bin", "Reinforcement1_1", 25, "scalar", "レベル")
            cid26 = mmd.make_dispos_conflict_id("GameData/Dispos/SC00_04.bin", "Reinforcement1_1", 26, "scalar", "レベル")
            self.assertIn("(14,12)", plan2.conflicts[cid25].row_display)
            self.assertIn("(15,12)", plan2.conflicts[cid26].row_display)
            self.assertIn("行25", plan2.conflicts[cid25].row_display)
            self.assertIn("行26", plan2.conflicts[cid26].row_display)
            out2 = t / "out2"
            out2.mkdir()
            mm.export_merge(plan2, {cid25: mm.CHOICE_A, cid26: mm.CHOICE_B}, out2)
            rb2 = _get_group(gb.read_bin(out2 / "romfs/GameData/Dispos/SC00_04.bin"), "Reinforcement1_1")
            self.assertEqual(_get_row_er(rb2, 25).values["レベル"], 11)
            self.assertEqual(_get_row_er(rb2, 26).values["レベル"], 14)

            # 3. Delete row 25 on A (row 26 idx shifts 2->1) while B modifies row 26 level -> row 26 preserved!
            ma3, mb3 = t / "a3", t / "b3"
            ba3, bb3 = copy.deepcopy(orig), copy.deepcopy(orig)
            ga3 = _get_group(ba3, "Reinforcement1_1")
            ga3.rows = [r for r in ga3.rows if r.excel_row != 25]
            for i, r in enumerate(ga3.rows):
                r.idx = i
            _get_row_er(_get_group(bb3, "Reinforcement1_1"), 26).values["レベル"] = 18
            _write_bin(ma3, "Dispos/SC00_04.bin", ba3)
            _write_bin(mb3, "Dispos/SC00_04.bin", bb3)
            plan3 = mm.analyze_merge(ROOT, ma3, mb3)
            self.assertEqual((plan3.auto_count, plan3.conflict_count, plan3.blocker_count), (2, 0, 0))
            out3 = t / "out3"
            out3.mkdir()
            mm.export_merge(plan3, {}, out3)
            rb3 = _get_group(gb.read_bin(out3 / "romfs/GameData/Dispos/SC00_04.bin"), "Reinforcement1_1")
            self.assertEqual([r.excel_row for r in rb3.rows], [23, 26, 27, 29])
            self.assertEqual(_get_row_er(rb3, 26).values["レベル"], 18)
            self.assertEqual(_get_row_er(rb3, 26).idx, 1)

            # 4. Append new same-PID row (er=30) on A while B modifies row 26 -> both preserved!
            ma4, mb4 = t / "a4", t / "b4"
            ba4, bb4 = copy.deepcopy(orig), copy.deepcopy(orig)
            ga4 = _get_group(ba4, "Reinforcement1_1")
            new_r = _clone_dispos_row(_get_row_er(ga4, 26), new_excel_row=30, new_idx=len(ga4.rows))
            new_r.values["配置X"] = 20
            ga4.rows.append(new_r)
            _get_row_er(_get_group(bb4, "Reinforcement1_1"), 26).values["レベル"] = 21
            _write_bin(ma4, "Dispos/SC00_04.bin", ba4)
            _write_bin(mb4, "Dispos/SC00_04.bin", bb4)
            plan4 = mm.analyze_merge(ROOT, ma4, mb4)
            self.assertEqual((plan4.auto_count, plan4.conflict_count, plan4.blocker_count), (2, 0, 0))
            out4 = t / "out4"
            out4.mkdir()
            mm.export_merge(plan4, {}, out4)
            rb4 = _get_group(gb.read_bin(out4 / "romfs/GameData/Dispos/SC00_04.bin"), "Reinforcement1_1")
            self.assertEqual([r.excel_row for r in rb4.rows], [23, 25, 26, 27, 29, 30])
            self.assertEqual(_get_row_er(rb4, 26).values["レベル"], 21)
            self.assertEqual(_get_row_er(rb4, 30).values["配置X"], 20)

            # 5. Empty PID slot row displays "空位" and merges cleanly
            empty_src = next(
                f for f in sorted(DISPOS_DIR.glob("*.bin"))
                if any(not str(r.values.get("個人", "")) for g in gb.read_bin(f).table("配置").groups for r in g.rows)
            )
            eorig = gb.read_bin(empty_src)
            eg_name, er_num = next(
                (g.name, r.excel_row)
                for g in eorig.table("配置").groups
                for r in g.rows
                if not str(r.values.get("個人", ""))
            )
            ea_e, eb_e = copy.deepcopy(eorig), copy.deepcopy(eorig)
            _get_row_er(_get_group(ea_e, eg_name), er_num).values["レベル"] = 3
            _get_row_er(_get_group(eb_e, eg_name), er_num).values["レベル"] = 5
            ma5, mb5 = t / "a5", t / "b5"
            _write_bin(ma5, f"Dispos/{empty_src.name}", ea_e)
            _write_bin(mb5, f"Dispos/{empty_src.name}", eb_e)
            plan5 = mm.analyze_merge(ROOT, ma5, mb5)
            self.assertEqual(plan5.conflict_count, 1)
            ci5 = next(iter(plan5.conflicts.values()))
            self.assertIn("空位", ci5.row_display)

    def test_04_composite_units_and_ai_compound_args(self) -> None:
        self._require_vanilla()
        orig = gb.read_bin(DISPOS_DIR / "SC13_11.bin")

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            # 1. Real AI attack composite conflict on SC13_11 Enemy row 23
            ba, bb = copy.deepcopy(orig), copy.deepcopy(orig)
            ra = _get_row_er(_get_group(ba, "Enemy"), 23)
            rb = _get_row_er(_get_group(bb, "Enemy"), 23)
            ra.values["攻撃"] = "AI_AT_Attack"
            ra.values["攻撃引数"] = ""
            rb.values["攻撃引数"] = "IID_鉄の剣"
            ma, mb = t / "ma", t / "mb"
            _write_bin(ma, "Dispos/SC13_11.bin", ba)
            _write_bin(mb, "Dispos/SC13_11.bin", bb)

            plan = mm.analyze_merge(ROOT, ma, mb)
            self.assertEqual((plan.auto_count, plan.conflict_count, plan.blocker_count), (0, 1, 0))
            cid = mmd.make_dispos_conflict_id("GameData/Dispos/SC13_11.bin", "Enemy", 23, "group_unit", "ai_attack")
            self.assertIn(cid, plan.conflicts)
            for ch, expected in (
                (mm.CHOICE_A, ("AI_AT_Attack", "")),
                (mm.CHOICE_B, ("AI_AT_ItemHolder", "IID_鉄の剣")),
                (mm.CHOICE_BASE, ("AI_AT_ItemHolder", "IID_競技用宝_SC13_11")),
            ):
                od = t / f"out_{ch}"
                od.mkdir()
                mm.export_merge(plan, {cid: ch}, od)
                if ch == mm.CHOICE_BASE:
                    self.assertFalse((od / "romfs/GameData/Dispos/SC13_11.bin").exists())
                else:
                    r_out = _get_row_er(_get_group(gb.read_bin(od / "romfs/GameData/Dispos/SC13_11.bin"), "Enemy"), 23)
                    self.assertEqual((r_out.values["攻撃"], r_out.values["攻撃引数"]), expected)

            # 2. Split-side edits across pos_deploy, pos_appear, item_slot_1, item_slot_2 (independent!), ai_cond, ai_action, ai_move, ai_rush
            ba2, bb2 = copy.deepcopy(orig), copy.deepcopy(orig)
            r2a = _get_row_er(_get_group(ba2, "Enemy"), 24)
            r2b = _get_row_er(_get_group(bb2, "Enemy"), 24)
            r2a.values["配置X"] = 1
            r2b.values["配置Z"] = 2
            r2a.values["出現X"] = 3
            r2b.values["出現Z"] = 4
            r2a.values["アイテム１"] = "IID_鉄の剣"
            r2b.values["落下１"] = 1
            r2a.values["アイテム２"] = "IID_銀の剣"  # independent slot 2!
            r2a.values["条件"] = "AI_CD_TestA"
            r2b.values["条件引数"] = "1"
            r2a.values["行動"] = "AI_AC_TestA"
            r2b.values["行動引数"] = "2"
            r2a.values["移動"] = "AI_MV_Normal"
            r2b.values["移動引数"] = "5"
            r2a.values["猛撃処理"] = 1
            r2b.values["猛撃処理引数"] = "rush_arg"
            # Also verify same-value composite dedup (item_slot_3)
            r2a.values["アイテム３"] = "IID_鉄の槍"
            r2b.values["アイテム３"] = "IID_鉄の槍"
            ma2, mb2 = t / "ma2", t / "mb2"
            _write_bin(ma2, "Dispos/SC13_11.bin", ba2)
            _write_bin(mb2, "Dispos/SC13_11.bin", bb2)
            plan2 = mm.analyze_merge(ROOT, ma2, mb2)
            # item_slot_2 (auto_a) + item_slot_3 (auto_same) = 2 autos; 7 composite conflicts
            self.assertEqual((plan2.auto_count, plan2.conflict_count, plan2.blocker_count), (2, 7, 0))
            choices2 = {c: mm.CHOICE_A for c in plan2.conflicts}
            out2 = t / "out2"
            out2.mkdir()
            mm.export_merge(plan2, choices2, out2)
            r2_out = _get_row_er(_get_group(gb.read_bin(out2 / "romfs/GameData/Dispos/SC13_11.bin"), "Enemy"), 24)
            self.assertEqual(r2_out.values["アイテム２"], "IID_銀の剣")
            self.assertEqual(r2_out.values["アイテム３"], "IID_鉄の槍")
            self.assertEqual((r2_out.values["配置X"], r2_out.values["配置Z"]), (1, r2a.values["配置Z"]))
            self.assertEqual((r2_out.values["アイテム１"], r2_out.values["落下１"]), ("IID_鉄の剣", r2a.values["落下１"]))
            self.assertEqual((r2_out.values["猛撃処理"], r2_out.values["猛撃処理引数"]), (1, r2a.values["猛撃処理引数"]))

            # 3. Compound AI argument verbatim preservation check (SCXX_04 & SC00_12)
            if (DISPOS_DIR / "SCXX_04.bin").is_file() and (DISPOS_DIR / "SC00_12.bin").is_file():
                bx = gb.read_bin(DISPOS_DIR / "SCXX_04.bin")
                rx = _get_row_er(_get_group(bx, "Enemy"), 21)
                self.assertEqual(rx.values["移動引数"], "PID_SCXX_04_巨人_1,3")
                bx_a = copy.deepcopy(bx)
                _get_row_er(_get_group(bx_a, "Enemy"), 21).values["レベル"] = 5
                ma_x, mb_x = t / "ma_x", t / "mb_x"
                mb_x.mkdir()
                _write_bin(ma_x, "Dispos/SCXX_04.bin", bx_a)
                out_x = t / "out_x"
                out_x.mkdir()
                px = mm.analyze_merge(ROOT, ma_x, mb_x)
                mm.export_merge(px, {}, out_x)
                rx_out = _get_row_er(_get_group(gb.read_bin(out_x / "romfs/GameData/Dispos/SCXX_04.bin"), "Enemy"), 21)
                self.assertEqual(rx_out.values["移動引数"], "PID_SCXX_04_巨人_1,3")

                b12 = gb.read_bin(DISPOS_DIR / "SC00_12.bin")
                r12 = _get_row_er(_get_group(b12, "Enemy"), 31)
                self.assertEqual(r12.values["攻撃引数"], "2, 2, SID_雷星")
                b12_a = copy.deepcopy(b12)
                _get_row_er(_get_group(b12_a, "Enemy"), 31).values["レベル"] = 6
                ma_12, mb_12 = t / "ma_12", t / "mb_12"
                mb_12.mkdir()
                _write_bin(ma_12, "Dispos/SC00_12.bin", b12_a)
                out_12 = t / "out_12"
                out_12.mkdir()
                p12 = mm.analyze_merge(ROOT, ma_12, mb_12)
                mm.export_merge(p12, {}, out_12)
                r12_out = _get_row_er(_get_group(gb.read_bin(out_12 / "romfs/GameData/Dispos/SC00_12.bin"), "Enemy"), 31)
                self.assertEqual(r12_out.values["攻撃引数"], "2, 2, SID_雷星")

    def test_05_pid_replace_vs_modify_and_same_new_pid(self) -> None:
        self._require_vanilla()
        orig = gb.read_bin(DISPOS_DIR / "SC13_11.bin")
        valid_pid = _get_row_er(_get_group(orig, "Enemy"), 24).values["個人"]

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            # 1. A replaces PID on row 23, B changes level & item on row 23 -> whole-row conflict (no leak!)
            ba, bb = copy.deepcopy(orig), copy.deepcopy(orig)
            _get_row_er(_get_group(ba, "Enemy"), 23).values["個人"] = valid_pid
            rb = _get_row_er(_get_group(bb, "Enemy"), 23)
            rb.values["レベル"] = 99
            rb.values["アイテム１"] = "IID_銀の剣"
            ma, mb = t / "a1", t / "b1"
            _write_bin(ma, "Dispos/SC13_11.bin", ba)
            _write_bin(mb, "Dispos/SC13_11.bin", bb)
            plan = mm.analyze_merge(ROOT, ma, mb)
            self.assertEqual((plan.auto_count, plan.conflict_count, plan.blocker_count), (0, 1, 0))
            cid = next(iter(plan.conflicts))
            self.assertEqual(plan.conflicts[cid].dispos_meta["unit_kind"], "row")
            self.assertEqual(plan.conflicts[cid].dispos_meta["conflict_subtype"], "pid_replace_vs_mod")
            out_a = t / "out_a"
            out_a.mkdir()
            mm.export_merge(plan, {cid: mm.CHOICE_A}, out_a)
            ro_a = _get_row_er(_get_group(gb.read_bin(out_a / "romfs/GameData/Dispos/SC13_11.bin"), "Enemy"), 23)
            self.assertEqual(ro_a.values["個人"], valid_pid)
            self.assertEqual(ro_a.values["レベル"], 0)  # B's level did NOT leak onto A's new unit!

            # 2. Both change PID to SAME new PID while editing different independent stats -> merged cleanly!
            ba2, bb2 = copy.deepcopy(orig), copy.deepcopy(orig)
            r2a = _get_row_er(_get_group(ba2, "Enemy"), 23)
            r2b = _get_row_er(_get_group(bb2, "Enemy"), 23)
            r2a.values["個人"] = valid_pid
            r2a.values["レベル"] = 10
            r2b.values["個人"] = valid_pid
            r2b.values["向き"] = 3
            ma2, mb2 = t / "a2", t / "b2"
            _write_bin(ma2, "Dispos/SC13_11.bin", ba2)
            _write_bin(mb2, "Dispos/SC13_11.bin", bb2)
            plan2 = mm.analyze_merge(ROOT, ma2, mb2)
            self.assertEqual((plan2.auto_count, plan2.conflict_count, plan2.blocker_count), (3, 0, 0))
            out2 = t / "out2"
            out2.mkdir()
            mm.export_merge(plan2, {}, out2)
            ro2 = _get_row_er(_get_group(gb.read_bin(out2 / "romfs/GameData/Dispos/SC13_11.bin"), "Enemy"), 23)
            self.assertEqual(ro2.values["個人"], valid_pid)
            self.assertEqual(ro2.values["レベル"], 10)
            self.assertEqual(ro2.values["向き"], 3)

    # ------------------------------------------------------------------
    # Group 3: Row add/delete, order, empty groups, ambiguity & blockers
    # ------------------------------------------------------------------
    def test_06_row_add_delete_order_and_empty_groups(self) -> None:
        self._require_vanilla()
        orig = gb.read_bin(DISPOS_DIR / "SC13_11.bin")

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            # 1. Delete vs modify -> 1 whole-row conflict, all 3 choices verified
            ba, bb = copy.deepcopy(orig), copy.deepcopy(orig)
            ga = _get_group(ba, "Enemy")
            ga.rows = [r for r in ga.rows if r.excel_row != 27]
            for i, r in enumerate(ga.rows):
                r.idx = i
            _get_row_er(_get_group(bb, "Enemy"), 27).values["レベル"] = 22
            ma, mb = t / "d_a", t / "d_b"
            _write_bin(ma, "Dispos/SC13_11.bin", ba)
            _write_bin(mb, "Dispos/SC13_11.bin", bb)
            plan = mm.analyze_merge(ROOT, ma, mb)
            self.assertEqual((plan.auto_count, plan.conflict_count, plan.blocker_count), (0, 1, 0))
            cid = next(iter(plan.conflicts))
            oa, ob, obase = t / "oa", t / "ob", t / "obase"
            for d in (oa, ob, obase):
                d.mkdir()
            mm.export_merge(plan, {cid: mm.CHOICE_A}, oa)
            mm.export_merge(plan, {cid: mm.CHOICE_B}, ob)
            res_base = mm.export_merge(plan, {cid: mm.CHOICE_BASE}, obase)
            self.assertEqual(len(_get_group(gb.read_bin(oa / "romfs/GameData/Dispos/SC13_11.bin"), "Enemy").rows), 5)
            self.assertEqual(_get_row_er(_get_group(gb.read_bin(ob / "romfs/GameData/Dispos/SC13_11.bin"), "Enemy"), 27).values["レベル"], 22)
            self.assertEqual(res_base["reverted_paths"], ["GameData/Dispos/SC13_11.bin"])

            # 2. Same new excel_row diff content -> conflict with warning, BASE drops both
            ba2, bb2 = copy.deepcopy(orig), copy.deepcopy(orig)
            ga2, gb2 = _get_group(ba2, "Enemy"), _get_group(bb2, "Enemy")
            na = _clone_dispos_row(ga2.rows[-1], new_excel_row=99, new_idx=len(ga2.rows))
            na.values["レベル"] = 10
            nb = _clone_dispos_row(gb2.rows[-1], new_excel_row=99, new_idx=len(gb2.rows))
            nb.values["レベル"] = 20
            ga2.rows.append(na)
            gb2.rows.append(nb)
            ma2, mb2 = t / "sa_a", t / "sa_b"
            _write_bin(ma2, "Dispos/SC13_11.bin", ba2)
            _write_bin(mb2, "Dispos/SC13_11.bin", bb2)
            plan2 = mm.analyze_merge(ROOT, ma2, mb2)
            self.assertEqual((plan2.auto_count, plan2.conflict_count, plan2.blocker_count), (0, 1, 0))
            cid2 = next(iter(plan2.conflicts))
            self.assertTrue(plan2.conflicts[cid2].dispos_meta["same_add_warning"])
            out2 = t / "out2"
            out2.mkdir()
            res2 = mm.export_merge(plan2, {cid2: mm.CHOICE_BASE}, out2)
            self.assertEqual(res2["reverted_paths"], ["GameData/Dispos/SC13_11.bin"])

            # 3. Different new excel_row identical content -> both kept
            ba3, bb3 = copy.deepcopy(orig), copy.deepcopy(orig)
            ga3, gb3 = _get_group(ba3, "Enemy"), _get_group(bb3, "Enemy")
            ga3.rows.append(_clone_dispos_row(ga3.rows[-1], new_excel_row=91, new_idx=len(ga3.rows)))
            gb3.rows.append(_clone_dispos_row(gb3.rows[-1], new_excel_row=92, new_idx=len(gb3.rows)))
            ma3, mb3 = t / "df_a", t / "df_b"
            _write_bin(ma3, "Dispos/SC13_11.bin", ba3)
            _write_bin(mb3, "Dispos/SC13_11.bin", bb3)
            plan3 = mm.analyze_merge(ROOT, ma3, mb3)
            self.assertEqual((plan3.auto_count, plan3.conflict_count, plan3.blocker_count), (2, 0, 0))
            out3 = t / "out3"
            out3.mkdir()
            mm.export_merge(plan3, {}, out3)
            self.assertEqual(
                [r.excel_row for r in _get_group(gb.read_bin(out3 / "romfs/GameData/Dispos/SC13_11.bin"), "Enemy").rows],
                [23, 24, 27, 28, 29, 30, 91, 92],
            )

            # 4. Empty group append & delete-to-empty preserving group header
            empty_f = next(
                f for f in sorted(DISPOS_DIR.glob("*.bin"))
                if any(not g.rows for g in gb.read_bin(f).table("配置").groups)
            )
            ef_orig = gb.read_bin(empty_f)
            eg_name = next(g.name for g in ef_orig.table("配置").groups if not g.rows)
            sample_row = next(r for g in ef_orig.table("配置").groups for r in g.rows)
            ef_a = copy.deepcopy(ef_orig)
            ar_new = _clone_dispos_row(sample_row, new_excel_row=500, new_idx=0)
            ar_new.key = eg_name
            _get_group(ef_a, eg_name).rows.append(ar_new)
            ma4, mb4 = t / "eg_a", t / "eg_b"
            _write_bin(ma4, f"Dispos/{empty_f.name}", ef_a)
            mb4.mkdir()
            plan4 = mm.analyze_merge(ROOT, ma4, mb4)
            self.assertEqual(plan4.blocker_count, 0)
            out4 = t / "out4"
            out4.mkdir()
            mm.export_merge(plan4, {}, out4)
            out_eg = _get_group(gb.read_bin(out4 / f"romfs/GameData/Dispos/{empty_f.name}"), eg_name)
            self.assertEqual(len(out_eg.rows), 1)
            self.assertEqual(out_eg.rows[0].excel_row, 500)
            self.assertEqual(out_eg.excel_row, _get_group(ef_orig, eg_name).excel_row)

            # 5. Same gap conflicting cycle order -> blocked
            ba5, bb5 = copy.deepcopy(orig), copy.deepcopy(orig)
            ga5, gb5 = _get_group(ba5, "Enemy"), _get_group(bb5, "Enemy")
            r51 = _clone_dispos_row(ga5.rows[-1], new_excel_row=51, new_idx=0)
            r52 = _clone_dispos_row(ga5.rows[-1], new_excel_row=52, new_idx=0)
            ga5.rows.extend([copy.deepcopy(r51), copy.deepcopy(r52)])
            gb5.rows.extend([copy.deepcopy(r52), copy.deepcopy(r51)])
            for g_ in (ga5, gb5):
                for i, r in enumerate(g_.rows):
                    r.idx = i
            ma5, mb5 = t / "cy_a", t / "cy_b"
            _write_bin(ma5, "Dispos/SC13_11.bin", ba5)
            _write_bin(mb5, "Dispos/SC13_11.bin", bb5)
            plan5 = mm.analyze_merge(ROOT, ma5, mb5)
            self.assertGreater(plan5.blocker_count, 0)

            # 6. Both delete, same-content add dedup, mod_a_del_b, delete-to-empty group, and header_extra divergence
            ba6, bb6 = copy.deepcopy(orig), copy.deepcopy(orig)
            ga6, gb6 = _get_group(ba6, "Enemy"), _get_group(bb6, "Enemy")
            ga6.rows = [r for r in ga6.rows if r.excel_row != 28]
            gb6.rows = [r for r in gb6.rows if r.excel_row != 28]
            add_same = _clone_dispos_row(ga6.rows[-1], new_excel_row=88, new_idx=0)
            ga6.rows.append(copy.deepcopy(add_same))
            gb6.rows.append(copy.deepcopy(add_same))
            _get_row_er(ga6, 29).values["レベル"] = 17
            gb6.rows = [r for r in gb6.rows if r.excel_row != 29]
            for g_ in (ga6, gb6):
                for i, r in enumerate(g_.rows):
                    r.idx = i
            ma6, mb6 = t / "m6_a", t / "m6_b"
            _write_bin(ma6, "Dispos/SC13_11.bin", ba6)
            _write_bin(mb6, "Dispos/SC13_11.bin", bb6)
            plan6 = mm.analyze_merge(ROOT, ma6, mb6)
            self.assertEqual((plan6.auto_count, plan6.conflict_count, plan6.blocker_count), (2, 1, 0))
            cid6 = next(iter(plan6.conflicts))
            out6 = t / "out6"
            out6.mkdir()
            mm.export_merge(plan6, {cid6: mm.CHOICE_B}, out6)
            og6 = _get_group(gb.read_bin(out6 / "romfs/GameData/Dispos/SC13_11.bin"), "Enemy")
            ers6 = [r.excel_row for r in og6.rows]
            self.assertNotIn(28, ers6)
            self.assertNotIn(29, ers6)
            self.assertEqual(ers6.count(88), 1)

            # Delete all rows in a 1-row group -> leaves empty group preserving header
            ba7 = copy.deepcopy(orig)
            _get_group(ba7, "Enemy_Lourdija").rows.clear()
            ma7, mb7 = t / "m7_a", t / "m7_b"
            mb7.mkdir()
            _write_bin(ma7, "Dispos/SC13_11.bin", ba7)
            plan7 = mm.analyze_merge(ROOT, ma7, mb7)
            self.assertEqual(plan7.blocker_count, 0)
            out7 = t / "out7"
            out7.mkdir()
            mm.export_merge(plan7, {}, out7)
            og7 = _get_group(gb.read_bin(out7 / "romfs/GameData/Dispos/SC13_11.bin"), "Enemy_Lourdija")
            self.assertEqual(og7.rows, [])
            self.assertEqual(og7.excel_row, _get_group(orig, "Enemy_Lourdija").excel_row)

            # Divergent header_extra -> blocked
            ba8, bb8 = copy.deepcopy(orig), copy.deepcopy(orig)
            ba8.header_extra = (0, 1, 1, 0)
            bb8.header_extra = (0, 1, 2, 0)
            ma8, mb8 = t / "m8_a", t / "m8_b"
            _write_bin(ma8, "Dispos/SC13_11.bin", ba8)
            _write_bin(mb8, "Dispos/SC13_11.bin", bb8)
            self.assertGreater(mm.analyze_merge(ROOT, ma8, mb8).blocker_count, 0)

    def test_07_identity_ambiguity_and_structure_blockers(self) -> None:
        self._require_vanilla()
        orig = gb.read_bin(DISPOS_DIR / "SC13_11.bin")

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)

            def _check_blocked(label: str, bf_a: gb.BinFile, bf_b: gb.BinFile | None = None) -> None:
                ma, mb = t / f"blk_{label}_a", t / f"blk_{label}_b"
                _write_bin(ma, "Dispos/SC13_11.bin", bf_a)
                if bf_b is not None:
                    _write_bin(mb, "Dispos/SC13_11.bin", bf_b)
                else:
                    mb.mkdir(exist_ok=True)
                p = mm.analyze_merge(ROOT, ma, mb)
                self.assertGreater(p.blocker_count, 0, f"{label} should be blocked")

            # 1. Bulk shift reusing original row numbers (23->24, 24->27, 27->28)
            bs = copy.deepcopy(orig)
            gs = _get_group(bs, "Enemy")
            r23, r24, r27 = copy.deepcopy(gs.rows[0]), copy.deepcopy(gs.rows[1]), copy.deepcopy(gs.rows[2])
            r23.excel_row, r24.excel_row, r27.excel_row = 24, 27, 28
            gs.rows = [r23, r24, r27, *gs.rows[3:]]
            _check_blocked("bulk_shift", bs)

            # 2. Swap two original units and renumber
            bw = copy.deepcopy(orig)
            gw = _get_group(bw, "Enemy")
            p0, p1 = gw.rows[0].values["個人"], gw.rows[1].values["個人"]
            gw.rows[0].values["個人"], gw.rows[1].values["個人"] = p1, p0
            _check_blocked("swap_pid", bw)

            # 3. Cross-group move (put Player row's excel_row into Enemy)
            bc = copy.deepcopy(orig)
            pl_r = _get_group(bc, "Player").rows.pop(0)
            pl_r.key = "Enemy"
            _get_group(bc, "Enemy").rows.append(pl_r)
            _check_blocked("cross_group", bc)

            # 4. Reorder surviving vanilla rows
            br = copy.deepcopy(orig)
            gr = _get_group(br, "Enemy")
            gr.rows[0], gr.rows[1] = gr.rows[1], gr.rows[0]
            _check_blocked("reorder", br)

            # 5. Duplicate excel_row
            bd = copy.deepcopy(orig)
            gd = _get_group(bd, "Enemy")
            dup_r = copy.deepcopy(gd.rows[0])
            gd.rows.append(dup_r)
            _check_blocked("dup_er", bd)

            # 6. Group rename
            bg_ren = copy.deepcopy(orig)
            bg_ren.table("配置").groups[0].name = "Player_Renamed"
            _check_blocked("group_rename", bg_ren)

            # 7. Multi-table Dispos
            bm = copy.deepcopy(orig)
            bm.tables.append(copy.deepcopy(bm.tables[0]))
            _check_blocked("multi_table", bm)

            # 8. Deleted anchor ambiguity (A deletes 24 and inserts 25 between 23 and 27; B modifies 24)
            ba_anc, bb_anc = copy.deepcopy(orig), copy.deepcopy(orig)
            ga_anc = _get_group(ba_anc, "Enemy")
            r_ins = _clone_dispos_row(ga_anc.rows[0], new_excel_row=25, new_idx=1)
            ga_anc.rows = [ga_anc.rows[0], r_ins, *ga_anc.rows[2:]]
            _get_row_er(_get_group(bb_anc, "Enemy"), 24).values["レベル"] = 4
            _check_blocked("anchor_ambig", ba_anc, bb_anc)

            # 9. Non-Dispos path isolation
            self.assertFalse(mmd.is_dispos_rel_path("GameData/HubDispos/SC00_01.bin"))
            self.assertFalse(mmd.is_dispos_rel_path("GameData/GmapEvent.bin"))
            self.assertFalse(mmd.is_dispos_rel_path("GameData/Chapter.bin"))
            self.assertFalse(mmd.is_dispos_rel_path("Other/Dispos/SC13_11.bin"))
            self.assertTrue(mmd.is_dispos_rel_path("GameData/Dispos/SC13_11.bin"))

    # ------------------------------------------------------------------
    # Group 4: Reference integrity, historical exemption fix, drift, cancel, tamper
    # ------------------------------------------------------------------
    def test_08_historical_invalid_ref_no_idx_leak_and_ai_refs(self) -> None:
        self._require_vanilla()
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            van_t = t / "van"
            _make_mini_vanilla(van_t, ("Dispos/SC13_11.bin", "Person.bin", "Item.bin", "Skill.bin", "Job.bin", "Legion.bin"))
            vbf = gb.read_bin(van_t / "GameData/Dispos/SC13_11.bin")
            # Inject historical invalid PID & AI arg on row 23 (idx=0) ONLY
            r23 = _get_row_er(_get_group(vbf, "Enemy"), 23)
            r23.values["個人"] = "PID_HIST_BAD_23"
            r23.values["攻撃"] = "AI_AT_ItemHolder"
            r23.values["攻撃引数"] = "IID_HIST_BAD_23"
            (van_t / "GameData/Dispos/SC13_11.bin").write_bytes(gb.write_bin(vbf))

            # 1. Delete row 23, row 24 shifts to idx=0 and introduces PID_HIST_BAD_23 -> MUST BE REJECTED!
            ma, mb = t / "h1_a", t / "h1_b"
            mb.mkdir()
            ba = copy.deepcopy(vbf)
            ga = _get_group(ba, "Enemy")
            ga.rows = [r for r in ga.rows if r.excel_row != 23]
            _get_row_er(ga, 24).values["個人"] = "PID_HIST_BAD_23"
            for i, r in enumerate(ga.rows):
                r.idx = i
            _write_bin(ma, "Dispos/SC13_11.bin", ba)
            plan1 = mm.analyze_merge(van_t, ma, mb)
            out1 = t / "out1"
            out1.mkdir()
            with self.assertRaises(mm.MergeValidationError) as ctx1:
                mm.export_merge(plan1, {}, out1)
            self.assertIn("行24", str(ctx1.exception))
            self.assertIn("PID_HIST_BAD_23", str(ctx1.exception))
            self.assertEqual(list(out1.iterdir()), [])

            # 2. Delete row 23, append NEW row 99 with PID_HIST_BAD_23 -> MUST BE REJECTED!
            ma2, mb2 = t / "h2_a", t / "h2_b"
            mb2.mkdir()
            ba2 = copy.deepcopy(vbf)
            ga2 = _get_group(ba2, "Enemy")
            old23 = copy.deepcopy(ga2.rows[0])
            ga2.rows = [r for r in ga2.rows if r.excel_row != 23]
            old23.excel_row = 99
            ga2.rows.append(old23)
            for i, r in enumerate(ga2.rows):
                r.idx = i
            _write_bin(ma2, "Dispos/SC13_11.bin", ba2)
            plan2 = mm.analyze_merge(van_t, ma2, mb2)
            out2 = t / "out2"
            out2.mkdir()
            with self.assertRaises(mm.MergeValidationError) as ctx2:
                mm.export_merge(plan2, {}, out2)
            self.assertIn("行99", str(ctx2.exception))

            # 3. Row 24 shifts idx forward while row 23 keeps its own historical invalid ref -> ALLOWED!
            #    (Delete row 24, keep row 23; then test deleting a row BEFORE historical row 27)
            vbf3 = gb.read_bin(DISPOS_DIR / "SC13_11.bin")
            r27 = _get_row_er(_get_group(vbf3, "Enemy"), 27)
            r27.values["個人"] = "PID_HIST_BAD_27"
            r27.values["攻撃"] = "AI_AT_ItemHolder"
            r27.values["攻撃引数"] = "IID_HIST_BAD_27"
            van_t3 = t / "van3"
            _make_mini_vanilla(van_t3, ("Person.bin", "Item.bin", "Skill.bin", "Job.bin", "Legion.bin"))
            (van_t3 / "GameData/Dispos").mkdir(parents=True, exist_ok=True)
            (van_t3 / "GameData/Dispos/SC13_11.bin").write_bytes(gb.write_bin(vbf3))
            ma3, mb3 = t / "h3_a", t / "h3_b"
            mb3.mkdir()
            ba3 = copy.deepcopy(vbf3)
            ga3 = _get_group(ba3, "Enemy")
            ga3.rows = [r for r in ga3.rows if r.excel_row != 23]  # row 27 idx shifts 2 -> 1
            for i, r in enumerate(ga3.rows):
                r.idx = i
            _write_bin(ma3, "Dispos/SC13_11.bin", ba3)
            plan3 = mm.analyze_merge(van_t3, ma3, mb3)
            out3 = t / "out3"
            out3.mkdir()
            res3 = mm.export_merge(plan3, {}, out3)
            self.assertEqual(res3["written_count"], 1)

            # 4. Selected AI behavior determines which arg slots are validated + re-select succeeds!
            ba4, bb4 = copy.deepcopy(vbf), copy.deepcopy(vbf)
            _get_row_er(_get_group(ba4, "Enemy"), 24).values["攻撃"] = "AI_AT_ItemHolder"
            _get_row_er(_get_group(ba4, "Enemy"), 24).values["攻撃引数"] = "IID_DOES_NOT_EXIST"
            _get_row_er(_get_group(bb4, "Enemy"), 24).values["攻撃"] = "AI_AT_Attack"
            _get_row_er(_get_group(bb4, "Enemy"), 24).values["攻撃引数"] = "IID_DOES_NOT_EXIST"
            ma4, mb4 = t / "ai_a", t / "ai_b"
            _write_bin(ma4, "Dispos/SC13_11.bin", ba4)
            _write_bin(mb4, "Dispos/SC13_11.bin", bb4)
            plan4 = mm.analyze_merge(van_t, ma4, mb4)
            cid4 = mmd.make_dispos_conflict_id("GameData/Dispos/SC13_11.bin", "Enemy", 24, "group_unit", "ai_attack")
            out4 = t / "out4"
            out4.mkdir()
            with self.assertRaises(mm.MergeValidationError) as ctx4:
                mm.export_merge(plan4, {cid4: mm.CHOICE_A}, out4)
            self.assertIn("IID_DOES_NOT_EXIST", str(ctx4.exception))
            self.assertIn("可改选冲突", str(ctx4.exception))
            # Re-select B (AI_AT_Attack does not validate 攻撃引数 as IID!) -> succeeds!
            res4 = mm.export_merge(plan4, {cid4: mm.CHOICE_B}, out4)
            self.assertEqual(res4["written_count"], 1)

    def test_09_drift_cancellation_and_readback_tamper(self) -> None:
        self._require_vanilla()
        orig = gb.read_bin(DISPOS_DIR / "SC13_11.bin")

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            # 1. Dependency drift (corrupt/modify companion Item.bin after analysis)
            van_t = t / "van"
            _make_mini_vanilla(van_t, ("Dispos/SC13_11.bin", "Person.bin", "Item.bin", "Skill.bin", "Job.bin", "Legion.bin"))
            ba = copy.deepcopy(orig)
            _get_row_er(_get_group(ba, "Enemy"), 23).values["レベル"] = 8
            ma, mb = t / "ma", t / "mb"
            mb.mkdir()
            _write_bin(ma, "Dispos/SC13_11.bin", ba)
            plan = mm.analyze_merge(van_t, ma, mb)
            (van_t / "GameData/Item.bin").write_bytes(b"corrupted")
            out_d = t / "out_d"
            out_d.mkdir()
            with self.assertRaises(mm.MergeStaleInputError):
                mm.export_merge(plan, {}, out_d)
            self.assertEqual(list(out_d.iterdir()), [])

            # 2. Cancel event -> zero delivery
            van_t2 = t / "van2"
            _make_mini_vanilla(van_t2, ("Dispos/SC13_11.bin", "Person.bin", "Item.bin", "Skill.bin", "Job.bin", "Legion.bin"))
            plan2 = mm.analyze_merge(van_t2, ma, mb)
            ev = threading.Event()
            ev.set()
            out_c = t / "out_c"
            out_c.mkdir()
            with self.assertRaises(mm.MergeCancelledError):
                mm.export_merge(plan2, {}, out_c, cancel_event=ev)
            self.assertEqual(list(out_c.iterdir()), [])

            # 3. Tamper detection: single member of composite tuple altered
            ba3, bb3 = copy.deepcopy(orig), copy.deepcopy(orig)
            _get_row_er(_get_group(ba3, "Enemy"), 23).values["攻撃"] = "AI_AT_Attack"
            _get_row_er(_get_group(ba3, "Enemy"), 23).values["攻撃引数"] = ""
            _get_row_er(_get_group(bb3, "Enemy"), 23).values["攻撃引数"] = "IID_鉄の剣"
            ma3, mb3 = t / "ta", t / "tb"
            _write_bin(ma3, "Dispos/SC13_11.bin", ba3)
            _write_bin(mb3, "Dispos/SC13_11.bin", bb3)
            plan3 = mm.analyze_merge(ROOT, ma3, mb3)
            cid3 = next(iter(plan3.conflicts))
            tampered_bf = copy.deepcopy(orig)
            _get_row_er(_get_group(tampered_bf, "Enemy"), 23).values["攻撃"] = "AI_AT_Attack"
            _get_row_er(_get_group(tampered_bf, "Enemy"), 23).values["攻撃引数"] = "IID_鉄の剣"
            with self.assertRaises(mmd.DisposReadbackError):
                mmd.verify_dispos_choices_readback(
                    plan3.conflicts,
                    {cid3: mm.CHOICE_A},
                    {"GameData/Dispos/SC13_11.bin": tampered_bf},
                    lambda _r: orig,
                )

            # 4. Tamper detection: deleted row resurrected
            with self.assertRaises(mmd.DisposReadbackError):
                mmd.verify_dispos_file_absent_rows(
                    "GameData/Dispos/SC13_11.bin", orig, {"Enemy": {27}}
                )

            # 5. Tamper detection: idx shifted
            bad_idx = copy.deepcopy(orig)
            _get_group(bad_idx, "Enemy").rows[0].idx = 99
            with self.assertRaises(mmd.DisposReadbackError):
                mmd.verify_dispos_file_absent_rows("GameData/Dispos/SC13_11.bin", bad_idx, {})

            # 6. Tamper detection: omitted reverted file left on disk
            man_omit = mmbs.BinBuildManifest(
                rel_path="GameData/Dispos/SC13_11.bin",
                omitted=True,
                expected_bf=orig,
                structural_tables={"配置"},
            )
            fake_p = t / "fake_leftover.bin"
            fake_p.write_bytes(b"leftover")
            with self.assertRaises(mmbs.BinReadbackError):
                mmbs.verify_bin_readback("GameData/Dispos/SC13_11.bin", fake_p, man_omit, van_path=DISPOS_DIR / "SC13_11.bin")

    # ------------------------------------------------------------------
    # Group 5: Phase 3E Plan save/load/swap/reuse & Tk GUI smoke
    # ------------------------------------------------------------------
    def test_10_phase3e_plan_save_load_swap_and_reuse(self) -> None:
        self._require_vanilla()
        orig = gb.read_bin(DISPOS_DIR / "SC13_11.bin")

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            # Round 1: row 27 level conflict (chosen B) + row 23 ai_attack conflict (chosen A)
            ba1, bb1 = copy.deepcopy(orig), copy.deepcopy(orig)
            _get_row_er(_get_group(ba1, "Enemy"), 27).values["レベル"] = 13
            _get_row_er(_get_group(bb1, "Enemy"), 27).values["レベル"] = 15
            _get_row_er(_get_group(ba1, "Enemy"), 23).values["攻撃"] = "AI_AT_Attack"
            _get_row_er(_get_group(ba1, "Enemy"), 23).values["攻撃引数"] = ""
            _get_row_er(_get_group(bb1, "Enemy"), 23).values["攻撃引数"] = "IID_鉄の剣"
            ma1, mb1 = t / "r1_a", t / "r1_b"
            _write_bin(ma1, "Dispos/SC13_11.bin", ba1)
            _write_bin(mb1, "Dispos/SC13_11.bin", bb1)
            plan1 = mm.analyze_merge(ROOT, ma1, mb1)
            cid_lv27 = mmd.make_dispos_conflict_id("GameData/Dispos/SC13_11.bin", "Enemy", 27, "scalar", "レベル")
            cid_atk23 = mmd.make_dispos_conflict_id("GameData/Dispos/SC13_11.bin", "Enemy", 23, "group_unit", "ai_attack")
            plan_file = t / "saved_plan.json"
            mmp.save_merge_plan_file(plan1, {cid_lv27: mm.CHOICE_B, cid_atk23: mm.CHOICE_A}, plan_file)

            # Verify no raw payloads leaked into JSON
            raw_json = plan_file.read_text(encoding="utf-8")
            self.assertNotIn("IID_競技用宝_SC13_11", raw_json)
            loaded = mmp.load_merge_plan_file(plan_file)
            self.assertEqual(loaded.schema_version, 1)

            # Round 2: delete row 24 (shifts row 27 idx!), edit unrelated field on row 27 (向き),
            # AND unselected side B on row 23 changes one member (攻撃引数 -> IID_銀の剣)
            ba2, bb2 = copy.deepcopy(ba1), copy.deepcopy(bb1)
            for grp_s in (_get_group(ba2, "Enemy"), _get_group(bb2, "Enemy")):
                grp_s.rows = [r for r in grp_s.rows if r.excel_row != 24]
                for i, r in enumerate(grp_s.rows):
                    r.idx = i
            _get_row_er(_get_group(ba2, "Enemy"), 27).values["向き"] = 3
            _get_row_er(_get_group(bb2, "Enemy"), 23).values["攻撃引数"] = "IID_銀の剣"
            ma2, mb2 = t / "r2_a", t / "r2_b"
            _write_bin(ma2, "Dispos/SC13_11.bin", ba2)
            _write_bin(mb2, "Dispos/SC13_11.bin", bb2)
            plan2 = mm.analyze_merge(ROOT, ma2, mb2)
            rep2 = mmp.match_merge_plan(loaded, plan2, direction=mmp.DIRECTION_DIRECT)
            self.assertEqual(rep2.restored_choices.get(cid_lv27), mm.CHOICE_B)  # survived idx shift & unrelated field!
            self.assertNotIn(cid_atk23, rep2.restored_choices)  # unselected side changed 1 member -> invalidated!
            self.assertEqual(rep2.get_entry(cid_atk23).status, mmp.REUSE_CHANGED)

            # Round 3: A/B swap of Round 1 -> reverse direction swaps choices cleanly!
            plan_sw = mm.analyze_merge(ROOT, mb1, ma1)
            rep_sw = mmp.match_merge_plan(loaded, plan_sw, direction=mmp.DIRECTION_AUTO)
            self.assertEqual(rep_sw.applied_direction, mmp.DIRECTION_SWAPPED)
            self.assertEqual(rep_sw.restored_choices.get(cid_lv27), mm.CHOICE_A)
            self.assertEqual(rep_sw.restored_choices.get(cid_atk23), mm.CHOICE_B)

            # Round 4: baseline identity change (different PID at row 27) -> NOT auto-restored!
            van_id = t / "van_id"
            _make_mini_vanilla(van_id, ("Dispos/SC13_11.bin", "Person.bin", "Item.bin", "Skill.bin", "Job.bin", "Legion.bin"))
            vb_id = gb.read_bin(van_id / "GameData/Dispos/SC13_11.bin")
            alt_pid = _get_row_er(_get_group(vb_id, "Enemy"), 24).values["個人"]
            _get_row_er(_get_group(vb_id, "Enemy"), 27).values["個人"] = alt_pid
            (van_id / "GameData/Dispos/SC13_11.bin").write_bytes(gb.write_bin(vb_id))
            ba4, bb4 = copy.deepcopy(vb_id), copy.deepcopy(vb_id)
            _get_row_er(_get_group(ba4, "Enemy"), 27).values["レベル"] = 13
            _get_row_er(_get_group(bb4, "Enemy"), 27).values["レベル"] = 15
            ma4, mb4 = t / "r4_a", t / "r4_b"
            _write_bin(ma4, "Dispos/SC13_11.bin", ba4)
            _write_bin(mb4, "Dispos/SC13_11.bin", bb4)
            plan4 = mm.analyze_merge(van_id, ma4, mb4)
            rep4 = mmp.match_merge_plan(loaded, plan4, direction=mmp.DIRECTION_DIRECT)
            self.assertNotIn(cid_lv27, rep4.restored_choices)

            # Round 5: legacy invalid Dispos conflict_id rejected on load
            bad_doc = json.loads(raw_json)
            bad_doc["conflicts"][0]["conflict_id"] = '["dispos","GameData/Dispos/SC13_11.bin","配置","Enemy","idx:2","scalar","レベル"]'
            bad_file = t / "bad_plan.json"
            bad_file.write_text(json.dumps(bad_doc, ensure_ascii=False), encoding="utf-8")
            with self.assertRaises(mmp.MergePlanFormatError):
                mmp.load_merge_plan_file(bad_file)

    def test_11_gui_smoke_mixed_batch_and_perf(self) -> None:
        self._require_vanilla()
        try:
            import tkinter as tk
            import mod_merge_ui as mmui
            root = tk.Tk()
            root.withdraw()
        except Exception as exc:
            self.skipTest(f"Tk GUI unavailable: {exc}")

        try:
            orig = gb.read_bin(DISPOS_DIR / "SC13_11.bin")
            item_orig = gb.read_bin(VAN_GD / "Item.bin")
            with tempfile.TemporaryDirectory() as tmp:
                t = Path(tmp)
                ma, mb = t / "g_a", t / "g_b"
                # 1) Dispos (SC13_11.bin)
                ba, bb = copy.deepcopy(orig), copy.deepcopy(orig)
                _get_row_er(_get_group(ba, "Enemy"), 23).values["レベル"] = 12
                _get_row_er(_get_group(bb, "Enemy"), 24).values["向き"] = 2
                _get_row_er(_get_group(ba, "Enemy"), 27).values["レベル"] = 13
                _get_row_er(_get_group(bb, "Enemy"), 27).values["レベル"] = 15
                _get_row_er(_get_group(ba, "Enemy"), 23).values["攻撃"] = "AI_AT_Attack"
                _get_row_er(_get_group(ba, "Enemy"), 23).values["攻撃引数"] = ""
                _get_row_er(_get_group(bb, "Enemy"), 23).values["攻撃引数"] = "IID_鉄の剣"
                _write_bin(ma, "Dispos/SC13_11.bin", ba)
                _write_bin(mb, "Dispos/SC13_11.bin", bb)

                # 2) Ordinary BIN (Item.bin)
                ia = copy.deepcopy(item_orig)
                next(r for r in ia.table("アイテム").rows if r.key == "IID_鉄の剣").values["威力"] = 11
                _write_bin(ma, "Item.bin", ia)
                exp_auto = 3  # 2 Dispos autos + 1 Item.bin auto
                exp_conf = 2  # 2 Dispos conflicts

                # 3) MSBT
                cnzh_dir = ROOT / "CNzh"
                sample_msbt = next(iter(sorted(cnzh_dir.glob("*.msbt.zst"))), None) if cnzh_dir.is_dir() else None
                if sample_msbt is not None:
                    import msbt as _msbt
                    import mod_session_base as _msb
                    doc_a = _msbt.load_doc_bytes(sample_msbt.read_bytes(), compressed=True)
                    lbl0 = sorted(doc_a.labels)[0]
                    doc_a.txt_entries[doc_a.labels[lbl0]] = "Phase3G文本A".encode("utf-8") + b"\x00"
                    (ma / "Msg" / "CNzh").mkdir(parents=True, exist_ok=True)
                    (ma / "Msg" / "CNzh" / sample_msbt.name).write_bytes(_msb.compress_msbt_doc(doc_a, level=1))
                    exp_auto += 1

                # 4) Terrain
                terr_dir = VAN_GD / "Terrains"
                sample_terr = next(iter(sorted(terr_dir.glob("*.txt"))), None) if terr_dir.is_dir() else None
                if sample_terr is not None:
                    td_a = json.loads(sample_terr.read_text(encoding="utf-8"))
                    td_a["unders"][0] = "TID_森" if td_a["unders"][0] != "TID_森" else "TID_平地"
                    (ma / "GameData" / "Terrains").mkdir(parents=True, exist_ok=True)
                    (ma / "GameData" / "Terrains" / sample_terr.name).write_text(
                        json.dumps(td_a, ensure_ascii=False), encoding="utf-8"
                    )
                    exp_auto += 1

                # 5) Face portrait (Face0.arc.zst)
                face0_p = ROOT / "Layout" / "Textures" / "Face0.arc.zst"
                if face0_p.is_file():
                    import mod_merge_face as _mmf
                    from dataclasses import replace as _dc_replace
                    f_van = _mmf.parse_face_arc_strict(
                        face0_p.read_bytes(), rel_path="Layout/Textures/Face0.arc.zst", side_label="原版"
                    )
                    if len(f_van.bntx.texture_order) >= 2:
                        t0_n, t1_n = f_van.bntx.texture_order[:2]
                        ff = dict(f_van.bntx.texture_by_name)
                        fa_list = [_dc_replace(ff[t1_n], name=t0_n) if n == t0_n else ff[n] for n in f_van.bntx.texture_order]
                        bntx_f = _mmf.build_bntx_lossless(f_van.bntx, fa_list, rel_path="Layout/Textures/Face0.arc.zst")
                        ents_f = dict(f_van.other_entries)
                        ents_f[_mmf.TARGET_BNTX_ENTRY] = bntx_f
                        sarc_f = _mmf.build_sarc_lossless(
                            ents_f, align=f_van.sarc_align, sarc_version=f_van.sarc_version, hash_key=f_van.sarc_hash_key
                        )
                        (ma / "Layout" / "Textures").mkdir(parents=True, exist_ok=True)
                        (ma / "Layout" / "Textures" / "Face0.arc.zst").write_bytes(_mmf._compress_zstd(sarc_f, level=1))
                        exp_auto += 1

                # 6) Icon pack (Icon_Skill.arc.zst)
                icon_p = ROOT / "Layout" / "Textures" / "Icon_Skill.arc.zst"
                if icon_p.is_file():
                    import mod_merge_icon as _mmi
                    import mod_merge_face as _mmf
                    from dataclasses import replace as _dc_replace
                    i_van = _mmi.parse_icon_arc_strict(
                        icon_p.read_bytes(), rel_path=_mmi.ICON_SKILL_ARC_REL, side_label="原版"
                    )
                    if len(i_van.bntx.texture_order) >= 2:
                        it0, it1 = i_van.bntx.texture_order[:2]
                        ifi = dict(i_van.bntx.texture_by_name)
                        ia_list = [_dc_replace(ifi[it1], name=it0) if n == it0 else ifi[n] for n in i_van.bntx.texture_order]
                        bntx_i = _mmf.build_bntx_lossless(i_van.bntx, ia_list, rel_path=_mmi.ICON_SKILL_ARC_REL)
                        ents_i = dict(i_van.other_entries)
                        ents_i[_mmi.TARGET_BNTX_ENTRY] = bntx_i
                        sarc_i = _mmf.build_sarc_lossless(
                            ents_i, align=i_van.sarc_align, sarc_version=i_van.sarc_version, hash_key=i_van.sarc_hash_key
                        )
                        (ma / "Layout" / "Textures").mkdir(parents=True, exist_ok=True)
                        (ma / "Layout" / "Textures" / "Icon_Skill.arc.zst").write_bytes(_mmf._compress_zstd(sarc_i, level=1))
                        exp_auto += 1

                # 7) Plain resource
                (ma / "UI").mkdir(parents=True, exist_ok=True)
                (ma / "UI/note.txt").write_bytes(b"hello")
                exp_auto += 1

                t0 = time.perf_counter()
                plan = mm.analyze_merge(ROOT, ma, mb)
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                self.assertEqual((plan.auto_count, plan.conflict_count, plan.blocker_count), (exp_auto, exp_conf, 0))
                print(f"[perf] mixed 7-type (Dispos+BIN+MSBT+Terrain+Face+Icon+res) analyze_merge: {elapsed_ms:.1f} ms")

                from mod_ui_theme import THEMES, apply_mod_theme
                apply_mod_theme(root, "dark")
                frame = mmui.ModMergeFrame(
                    root, THEMES["dark"], lambda _m: None, vanilla_dir=ROOT,
                    get_unsaved_parts=lambda: ["Person.bin (模拟未保存草稿)"],
                )
                frame.pack()
                frame._plan = plan
                frame._choices.clear()
                frame._choice_undo_stack.clear()
                frame._refresh_summary_and_views()
                root.update_idletasks()

                # Search by AI behavior ID
                frame._keyword_var.set("AI_AT_ItemHolder")
                frame._refresh_item_tree()
                self.assertEqual(len(frame.item_tree.get_children()), 1)
                cid_atk = next(iter(frame.item_tree.get_children()))
                frame.item_tree.selection_set(cid_atk)
                frame._on_item_select()
                detail = frame.detail_text.get("1.0", "end")
                self.assertIn("组合成员明细", detail)
                self.assertIn("IID_競技用宝_SC13_11", detail)

                # Search by row number, Chinese name, coords, and group
                for q_tok in ("行27", "Enemy", "IID_競技用宝_SC13_11", "(10,17)"):
                    frame._keyword_var.set(q_tok)
                    frame._refresh_item_tree()
                    self.assertGreaterEqual(len(frame.item_tree.get_children()), 1, f"search failed for {q_tok!r}")

                # Re-select composite conflict
                frame._keyword_var.set("AI_AT_ItemHolder")
                frame._refresh_item_tree()
                frame.item_tree.selection_set(cid_atk)
                frame._on_item_select()

                # Full value dialog shows 42-field snapshot
                fwin = frame._open_full_value_dialog()
                self.assertIsNotNone(fwin)
                ftxt = fwin._detail_text.get("1.0", "end")
                self.assertIn("完整 42 字段快照", ftxt)
                fwin.destroy()

                # Selected-only batch choose B on visible item only
                frame.apply_choice_to_selection(mm.CHOICE_B)
                self.assertEqual(frame._choices.get(cid_atk), mm.CHOICE_B)
                self.assertEqual(plan.unresolved_count(frame._choices), 1)
                # Export button stays disabled while hidden conflict remains unresolved
                self.assertEqual(str(frame._export_btn.cget("state")), "disabled")

                # Save & reload plan -> restores 1 choice, keeps 1 unresolved
                plan_path = t / "gui_mixed_plan.json"
                mmp.save_merge_plan_file(plan, dict(frame._choices), plan_path)
                loaded_p = mmp.load_merge_plan_file(plan_path)
                rep_gui = mmp.match_merge_plan(loaded_p, plan, direction=mmp.DIRECTION_DIRECT)
                self.assertEqual(rep_gui.restored_choices, {cid_atk: mm.CHOICE_B})
                frame._choices = dict(rep_gui.restored_choices)
                frame._reuse_report = rep_gui
                frame._refresh_summary_and_views()
                self.assertEqual(plan.unresolved_count(frame._choices), 1)
                self.assertEqual(str(frame._export_btn.cget("state")), "disabled")

                # Undo restores unresolved state (after fresh batch action)
                frame.apply_choice_to_selection(mm.CHOICE_A)
                self.assertTrue(frame.undo_last_choice())
                self.assertEqual(frame._choices.get(cid_atk), mm.CHOICE_B)
                # Unsaved draft getter untouched
                self.assertEqual(frame._get_unsaved_parts(), ["Person.bin (模拟未保存草稿)"])
        finally:
            root.destroy()

    def test_12_codex_round1_p1_p2_regressions(self) -> None:
        """Codex Round 1 Review: P1-01 dup-PID ambiguity, P1-02 companion strict paths, P1-03 independent 3-way readback, P2-01 AI behavior-bound history."""
        self._require_vanilla()
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)

            # --- P1-01: Duplicate PID identity ambiguity (SC00_04 / Reinforcement1_1) ---
            sc00_p = DISPOS_DIR / "SC00_04.bin"
            if sc00_p.is_file():
                s04 = gb.read_bin(sc00_p)
                # Scenario 1: A deletes row 25 and renumbers original row 26 -> 25; B modifies row 25 回復率A=49 -> MUST BLOCK
                a_s1, b_s1 = copy.deepcopy(s04), copy.deepcopy(s04)
                ga_s1 = _get_group(a_s1, "Reinforcement1_1")
                r26_orig = copy.deepcopy(_get_row_er(ga_s1, 26))
                r26_orig.excel_row = 25
                ga_s1.rows = [r26_orig if r.excel_row == 25 else r for r in ga_s1.rows if r.excel_row != 26]
                for i, r in enumerate(ga_s1.rows):
                    r.idx = i
                _get_row_er(_get_group(b_s1, "Reinforcement1_1"), 25).values["回復率A"] = 49
                ma_s1, mb_s1 = t / "p1_01_s1_a", t / "p1_01_s1_b"
                _write_bin(ma_s1, "Dispos/SC00_04.bin", a_s1)
                _write_bin(mb_s1, "Dispos/SC00_04.bin", b_s1)
                p_s1 = mm.analyze_merge(ROOT, ma_s1, mb_s1)
                self.assertGreater(p_s1.blocker_count, 0, "P1-01 scenario 1 (del 25 + renumber 26->25) must block")

                # Scenario 2: A swaps ALL fields of rows 25 & 26 AND edits row 23 level; B modifies row 25 回復率A=49 -> MUST BLOCK
                a_s2, b_s2 = copy.deepcopy(s04), copy.deepcopy(s04)
                ga_s2 = _get_group(a_s2, "Reinforcement1_1")
                r25_vals = copy.deepcopy(_get_row_er(ga_s2, 25).values)
                r26_vals = copy.deepcopy(_get_row_er(ga_s2, 26).values)
                _get_row_er(ga_s2, 25).values = r26_vals
                _get_row_er(ga_s2, 26).values = r25_vals
                _get_row_er(ga_s2, 23).values["レベル"] = 7
                _get_row_er(_get_group(b_s2, "Reinforcement1_1"), 25).values["回復率A"] = 49
                ma_s2, mb_s2 = t / "p1_01_s2_a", t / "p1_01_s2_b"
                _write_bin(ma_s2, "Dispos/SC00_04.bin", a_s2)
                _write_bin(mb_s2, "Dispos/SC00_04.bin", b_s2)
                p_s2 = mm.analyze_merge(ROOT, ma_s2, mb_s2)
                self.assertGreater(p_s2.blocker_count, 0, "P1-01 scenario 2 (swap 25/26 + edit row 23) must block")

                # Control: legitimate delete 25 + edit row 26 level (keeping row 26 coords) still merges cleanly!
                a_ok, b_ok = copy.deepcopy(s04), copy.deepcopy(s04)
                ga_ok = _get_group(a_ok, "Reinforcement1_1")
                ga_ok.rows = [r for r in ga_ok.rows if r.excel_row != 25]
                _get_row_er(ga_ok, 26).values["レベル"] = 9
                for i, r in enumerate(ga_ok.rows):
                    r.idx = i
                _get_row_er(_get_group(b_ok, "Reinforcement1_1"), 26).values["回復率A"] = 49
                ma_ok, mb_ok = t / "p1_01_ok_a", t / "p1_01_ok_b"
                _write_bin(ma_ok, "Dispos/SC00_04.bin", a_ok)
                _write_bin(mb_ok, "Dispos/SC00_04.bin", b_ok)
                p_ok = mm.analyze_merge(ROOT, ma_ok, mb_ok)
                self.assertEqual((p_ok.auto_count, p_ok.conflict_count, p_ok.blocker_count), (3, 0, 0))

            # --- P1-02: Dispos companion BIN abnormal path checks ---
            sc13 = gb.read_bin(DISPOS_DIR / "SC13_11.bin")
            bad_lid = copy.deepcopy(sc13)
            _get_row_er(_get_group(bad_lid, "Enemy"), 23).values["軍団兵"] = "LID_BAD_PROBE"
            ma_l, mb_l = t / "p1_02_a", t / "p1_02_b"
            mb_l.mkdir()
            _write_bin(ma_l, "Dispos/SC13_11.bin", bad_lid)

            # 2a) Same-name directory GameData/Legion.bin/ -> blocked at analysis
            van_dir = t / "p1_02_van_dir"
            _make_mini_vanilla(van_dir, ("Dispos/SC13_11.bin", "Person.bin", "Item.bin", "Skill.bin", "Job.bin"))
            (van_dir / "GameData/Legion.bin").mkdir(parents=True, exist_ok=True)
            p_dir = mm.analyze_merge(van_dir, ma_l, mb_l)
            self.assertGreater(p_dir.blocker_count, 0)
            self.assertIn("Legion.bin", " ".join(b.reason for b in p_dir.blockers))

            # 2b) Dangling symlink GameData/Legion.bin -> blocked at analysis
            van_sym = t / "p1_02_van_sym"
            _make_mini_vanilla(van_sym, ("Dispos/SC13_11.bin", "Person.bin", "Item.bin", "Skill.bin", "Job.bin"))
            (van_sym / "GameData/Legion.bin").symlink_to(t / "nonexistent_legion.bin")
            p_sym = mm.analyze_merge(van_sym, ma_l, mb_l)
            self.assertGreater(p_sym.blocker_count, 0)
            self.assertIn("符号链接", " ".join(b.reason for b in p_sym.blockers))

            # 2c) Genuinely absent at analysis, then dangling symlink added before plan-save / export -> drift caught!
            van_abs = t / "p1_02_van_abs"
            _make_mini_vanilla(van_abs, ("Dispos/SC13_11.bin", "Person.bin", "Item.bin", "Skill.bin", "Job.bin"))
            p_abs = mm.analyze_merge(van_abs, ma_l, mb_l)
            self.assertEqual(p_abs.blocker_count, 0)  # genuinely absent companion preserves legacy compat
            (van_abs / "GameData/Legion.bin").symlink_to(t / "nonexistent_legion2.bin")
            drifts = mm.verify_inputs_unchanged(p_abs)
            self.assertTrue(drifts, "Post-analysis dangling Legion.bin symlink must trigger drift")
            with self.assertRaises(mmp.MergePlanStaleError):
                mmp.save_merge_plan_file(p_abs, {}, t / "p1_02_stale_plan.json")
            out_p102 = t / "p1_02_out"
            out_p102.mkdir()
            with self.assertRaises(mm.MergeStaleInputError):
                mm.export_merge(p_abs, {}, out_p102)
            self.assertEqual(list(out_p102.iterdir()), [])

            # 2d) Missing required table in Legion.bin -> blocked at analysis
            van_mt = t / "p1_02_van_mt"
            _make_mini_vanilla(van_mt, ("Dispos/SC13_11.bin", "Person.bin", "Item.bin", "Skill.bin", "Job.bin"))
            (van_mt / "GameData/Legion.bin").write_bytes((VAN_GD / "Item.bin").read_bytes())
            p_mt = mm.analyze_merge(van_mt, ma_l, mb_l)
            self.assertGreater(p_mt.blocker_count, 0)
            self.assertIn("軍団兵", " ".join(b.reason for b in p_mt.blockers))

            # 2e) Case ambiguity (simulated for case-insensitive FS) -> blocked at analysis
            van_ca = t / "p1_02_van_ca"
            _make_mini_vanilla(van_ca, ("Dispos/SC13_11.bin", "Person.bin", "Item.bin", "Skill.bin", "Job.bin", "Legion.bin"))
            real_iterdir = Path.iterdir
            def _fake_iterdir(self_p: Path):
                items = list(real_iterdir(self_p))
                if self_p == van_ca / "GameData":
                    items.append(van_ca / "GameData" / "legion.bin")
                return iter(items)
            with mock.patch.object(Path, "iterdir", _fake_iterdir):
                p_ca = mm.analyze_merge(van_ca, ma_l, mb_l)
            self.assertGreater(p_ca.blocker_count, 0)
            self.assertIn("大小写歧义", " ".join(b.reason for b in p_ca.blockers))

            # --- P1-03: Fault injection corrupting BOTH `bin_file` AND `blob` returned by `merge_dispos_three_way` ---
            ba_m, bb_m = copy.deepcopy(sc13), copy.deepcopy(sc13)
            _get_row_er(_get_group(ba_m, "Enemy"), 23).values["レベル"] = 12
            _get_row_er(_get_group(ba_m, "Enemy"), 27).values["レベル"] = 13
            _get_row_er(_get_group(bb_m, "Enemy"), 24).values["向き"] = 2
            _get_row_er(_get_group(bb_m, "Enemy"), 27).values["レベル"] = 15
            ma_m, mb_m = t / "p1_03_a", t / "p1_03_b"
            _write_bin(ma_m, "Dispos/SC13_11.bin", ba_m)
            _write_bin(mb_m, "Dispos/SC13_11.bin", bb_m)
            plan_m = mm.analyze_merge(ROOT, ma_m, mb_m)
            cid_m = next(iter(plan_m.conflicts))

            real_merge_fn = mmd.merge_dispos_three_way

            def _tampered_merge(*args, **kwargs):
                blob, info = real_merge_fn(*args, **kwargs)
                if kwargs.get("return_bin_file") and kwargs.get("conflict_resolver") is not None and blob is not None:
                    t_bf = copy.deepcopy(info["bin_file"])
                    eg = _get_group(t_bf, "Enemy")
                    _get_row_er(eg, 23).values["レベル"] = 0    # corrupt auto row 23 (12 -> 0)
                    _get_row_er(eg, 28).values["レベル"] = 66   # corrupt unmodified row 28 (0 -> 66)
                    info["bin_file"] = t_bf
                    blob = gb.write_bin(t_bf)
                return blob, info

            out_tamper = t / "p1_03_out"
            out_tamper.mkdir()
            with mock.patch.object(mmd, "merge_dispos_three_way", side_effect=_tampered_merge):
                with self.assertRaises(mm.MergeValidationError) as ctx_t:
                    mm.export_merge(plan_m, {cid_m: mm.CHOICE_B}, out_tamper)
            self.assertIn("独立三方回读失败", str(ctx_t.exception))
            self.assertEqual(list(out_tamper.iterdir()), [])

            # --- P2-01: AI historical invalid ref exemption must bind to behavior name ---
            van_p2 = t / "p2_01_van"
            _make_mini_vanilla(van_p2, ("Person.bin", "Item.bin", "Skill.bin", "Job.bin", "Legion.bin"))
            v_p2_bf = copy.deepcopy(sc13)
            r23_v = _get_row_er(_get_group(v_p2_bf, "Enemy"), 23)
            r23_v.values["攻撃"] = "AI_AT_ItemHolder"
            r23_v.values["攻撃引数"] = "IID_HIST_BAD_23"
            (van_p2 / "GameData/Dispos").mkdir(parents=True, exist_ok=True)
            (van_p2 / "GameData/Dispos/SC13_11.bin").write_bytes(gb.write_bin(v_p2_bf))

            # Same behavior (AI_AT_ItemHolder) + same invalid IID -> exempted (compat)
            a_keep = copy.deepcopy(v_p2_bf)
            _get_row_er(_get_group(a_keep, "Enemy"), 23).values["レベル"] = 5
            ma_k, mb_k = t / "p2_01_ka", t / "p2_01_kb"
            mb_k.mkdir()
            _write_bin(ma_k, "Dispos/SC13_11.bin", a_keep)
            p_keep = mm.analyze_merge(van_p2, ma_k, mb_k)
            out_keep = t / "p2_01_out_k"
            out_keep.mkdir()
            mm.export_merge(p_keep, {}, out_keep)
            self.assertTrue((out_keep / "romfs/GameData/Dispos/SC13_11.bin").is_file())

            # Changed behavior (AI_AT_ItemUseToAttack) + same invalid IID -> MUST REJECT!
            a_chg = copy.deepcopy(v_p2_bf)
            _get_row_er(_get_group(a_chg, "Enemy"), 23).values["攻撃"] = "AI_AT_ItemUseToAttack"
            ma_c, mb_c = t / "p2_01_ca", t / "p2_01_cb"
            mb_c.mkdir()
            _write_bin(ma_c, "Dispos/SC13_11.bin", a_chg)
            p_chg = mm.analyze_merge(van_p2, ma_c, mb_c)
            out_chg = t / "p2_01_out_c"
            out_chg.mkdir()
            with self.assertRaises(mm.MergeValidationError) as ctx_p2:
                mm.export_merge(p_chg, {}, out_chg)
            self.assertIn("IID_HIST_BAD_23", str(ctx_p2.exception))
            self.assertEqual(list(out_chg.iterdir()), [])

    def test_13_codex_round2_p1_p2_regressions(self) -> None:
        """Codex Round 2 Review: P1-01 merged-gap ordering & cycle, P1-02 no-baseline Dispos validation, P2-01 immutable 3-way bytes, P2-02 added-row gap anchor reuse."""
        self._require_vanilla()
        sc13 = gb.read_bin(DISPOS_DIR / "SC13_11.bin")
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)

            # --- P1-01 Scenario 1: Deleted anchor 24 merges gaps; order 99->100 MUST be preserved (and swap-invariant!) ---
            tmpl99 = _clone_dispos_row(_get_row_er(_get_group(sc13, "Enemy"), 23), new_excel_row=99, new_idx=0)
            tmpl100 = _clone_dispos_row(_get_row_er(_get_group(sc13, "Enemy"), 23), new_excel_row=100, new_idx=0)
            tmpl100.values["配置X"] = int(tmpl100.values["配置X"]) + 1
            a1, b1 = copy.deepcopy(sc13), copy.deepcopy(sc13)
            ga1, gb1 = _get_group(a1, "Enemy"), _get_group(b1, "Enemy")
            # A: [23, 99, 100, 27, 28, 29, 30]
            ga1.rows = [ga1.rows[0], copy.deepcopy(tmpl99), copy.deepcopy(tmpl100), *ga1.rows[2:]]
            # B: [23, 24, 99, 27, 28, 29, 30]
            gb1.rows = [gb1.rows[0], gb1.rows[1], copy.deepcopy(tmpl99), *gb1.rows[2:]]
            for grp_s in (ga1, gb1):
                for i, r in enumerate(grp_s.rows):
                    r.idx = i
            ma1, mb1 = t / "r2_p1_01_s1_a", t / "r2_p1_01_s1_b"
            _write_bin(ma1, "Dispos/SC13_11.bin", a1)
            _write_bin(mb1, "Dispos/SC13_11.bin", b1)
            for label, src_a, src_b in (("direct", ma1, mb1), ("swapped", mb1, ma1)):
                p1 = mm.analyze_merge(ROOT, src_a, src_b)
                self.assertEqual((p1.auto_count, p1.conflict_count, p1.blocker_count), (3, 0, 0), label)
                od1 = t / f"r2_p1_01_s1_out_{label}"
                od1.mkdir()
                mm.export_merge(p1, {}, od1)
                rb1 = _get_group(gb.read_bin(od1 / "romfs/GameData/Dispos/SC13_11.bin"), "Enemy")
                self.assertEqual([r.excel_row for r in rb1.rows], [23, 99, 100, 27, 28, 29, 30], label)

            # --- P1-01 Scenario 2: Cross-gap cycle (A: 99->100, B: 100->99 across deleted 24) MUST block! ---
            a2, b2 = copy.deepcopy(sc13), copy.deepcopy(sc13)
            ga2, gb2 = _get_group(a2, "Enemy"), _get_group(b2, "Enemy")
            ga2.rows = [ga2.rows[0], copy.deepcopy(tmpl99), copy.deepcopy(tmpl100), *ga2.rows[2:]]
            gb2.rows = [gb2.rows[0], copy.deepcopy(tmpl100), gb2.rows[1], copy.deepcopy(tmpl99), *gb2.rows[2:]]
            for grp_s in (ga2, gb2):
                for i, r in enumerate(grp_s.rows):
                    r.idx = i
            ma2, mb2 = t / "r2_p1_01_s2_a", t / "r2_p1_01_s2_b"
            _write_bin(ma2, "Dispos/SC13_11.bin", a2)
            _write_bin(mb2, "Dispos/SC13_11.bin", b2)
            for label, src_a, src_b in (("direct", ma2, mb2), ("swapped", mb2, ma2)):
                p2 = mm.analyze_merge(ROOT, src_a, src_b)
                self.assertGreater(p2.blocker_count, 0, f"P1-01 cycle ({label}) must block")

            # --- P1-01 Multi-row delete + consecutive adds across merged gap ---
            tmpl101 = _clone_dispos_row(_get_row_er(_get_group(sc13, "Enemy"), 23), new_excel_row=101, new_idx=0)
            a3, b3 = copy.deepcopy(sc13), copy.deepcopy(sc13)
            ga3, gb3 = _get_group(a3, "Enemy"), _get_group(b3, "Enemy")
            # A deletes 24 & 27, inserts 99, 100 between 23 and 28
            ga3.rows = [ga3.rows[0], copy.deepcopy(tmpl99), copy.deepcopy(tmpl100), *ga3.rows[3:]]
            # B keeps 24 & 27, inserts 100 between 24 and 27, 101 between 27 and 28
            gb3.rows = [gb3.rows[0], gb3.rows[1], copy.deepcopy(tmpl100), gb3.rows[2], copy.deepcopy(tmpl101), *gb3.rows[3:]]
            for grp_s in (ga3, gb3):
                for i, r in enumerate(grp_s.rows):
                    r.idx = i
            ma3, mb3 = t / "r2_p1_01_multi_a", t / "r2_p1_01_multi_b"
            _write_bin(ma3, "Dispos/SC13_11.bin", a3)
            _write_bin(mb3, "Dispos/SC13_11.bin", b3)
            p3 = mm.analyze_merge(ROOT, ma3, mb3)
            self.assertEqual((p3.conflict_count, p3.blocker_count), (0, 0))
            od3 = t / "r2_p1_01_multi_out"
            od3.mkdir()
            mm.export_merge(p3, {}, od3)
            rb3 = _get_group(gb.read_bin(od3 / "romfs/GameData/Dispos/SC13_11.bin"), "Enemy")
            self.assertEqual([r.excel_row for r in rb3.rows], [23, 99, 100, 101, 28, 29, 30])

            # Direct check: independent relative order verifier catches reversed order even without gap math
            with self.assertRaises(mmd.DisposReadbackError):
                mmd._verify_relative_order_constraints(
                    "GameData/Dispos/SC13_11.bin", "Enemy",
                    [23, 100, 99, 27, 28, 29, 30], ga1.rows, "Mod A",
                )

            # --- P1-02: No-baseline Dispos/New.bin MUST run Dispos structure & index validation ---
            def _make_bad_variants() -> dict[str, gb.BinFile]:
                b_dup_er = copy.deepcopy(sc13)
                _get_group(b_dup_er, "Enemy").rows[1].excel_row = 23
                b_dup_idx = copy.deepcopy(sc13)
                _get_group(b_dup_idx, "Enemy").rows[1].idx = 0
                b_bad_key = copy.deepcopy(sc13)
                _get_group(b_bad_key, "Enemy").rows[1].key = "Bogus"
                return {"dup_er": b_dup_er, "dup_idx": b_dup_idx, "bad_key": b_bad_key}

            for vname, bad_bf in _make_bad_variants().items():
                for mode in ("only_a", "only_b", "both_same"):
                    ma_n, mb_n = t / f"r2_p1_02_{vname}_{mode}_a", t / f"r2_p1_02_{vname}_{mode}_b"
                    ma_n.mkdir()
                    mb_n.mkdir()
                    if mode in ("only_a", "both_same"):
                        _write_bin(ma_n, "Dispos/New.bin", bad_bf)
                    if mode in ("only_b", "both_same"):
                        _write_bin(mb_n, "Dispos/New.bin", bad_bf)
                    pn = mm.analyze_merge(ROOT, ma_n, mb_n)
                    self.assertGreater(pn.blocker_count, 0, f"New.bin {vname}/{mode} must block")
                    odn = t / f"r2_p1_02_{vname}_{mode}_out"
                    odn.mkdir()
                    with self.assertRaises(mm.MergeBlockedError):
                        mm.export_merge(pn, {}, odn)
                    self.assertEqual(list(odn.iterdir()), [])

            # Legal no-baseline Dispos/New.bin still copies safely
            ma_ok_n, mb_ok_n = t / "r2_p1_02_ok_a", t / "r2_p1_02_ok_b"
            mb_ok_n.mkdir()
            _write_bin(ma_ok_n, "Dispos/New.bin", sc13)
            p_ok_n = mm.analyze_merge(ROOT, ma_ok_n, mb_ok_n)
            self.assertEqual((p_ok_n.auto_count, p_ok_n.conflict_count, p_ok_n.blocker_count), (1, 0, 0))
            od_ok_n = t / "r2_p1_02_ok_out"
            od_ok_n.mkdir()
            mm.export_merge(p_ok_n, {}, od_ok_n)
            self.assertTrue((od_ok_n / "romfs/GameData/Dispos/New.bin").is_file())

            # --- P2-01: Fault injection mutating builder's input `a_bf` (12 -> 88) & single-side inherited `van_bf` MUST be caught! ---
            ba_m, bb_m = copy.deepcopy(sc13), copy.deepcopy(sc13)
            _get_row_er(_get_group(ba_m, "Enemy"), 23).values["レベル"] = 12
            _get_row_er(_get_group(ba_m, "Enemy"), 27).values["レベル"] = 13
            _get_row_er(_get_group(bb_m, "Enemy"), 24).values["向き"] = 2
            _get_row_er(_get_group(bb_m, "Enemy"), 27).values["レベル"] = 15
            ma_m, mb_m = t / "r2_p2_01_a", t / "r2_p2_01_b"
            _write_bin(ma_m, "Dispos/SC13_11.bin", ba_m)
            _write_bin(mb_m, "Dispos/SC13_11.bin", bb_m)
            plan_m = mm.analyze_merge(ROOT, ma_m, mb_m)
            cid_m = next(iter(plan_m.conflicts))

            real_merge_fn = mmd.merge_dispos_three_way

            def _mutating_input_merge(*args, **kwargs):
                if kwargs.get("return_bin_file") and kwargs.get("conflict_resolver") is not None:
                    _get_row_er(_get_group(args[1], "Enemy"), 23).values["レベル"] = 88
                return real_merge_fn(*args, **kwargs)

            out_mut = t / "r2_p2_01_out"
            out_mut.mkdir()
            with mock.patch.object(mmd, "merge_dispos_three_way", side_effect=_mutating_input_merge):
                with self.assertRaises(mm.MergeValidationError) as ctx_mut:
                    mm.export_merge(plan_m, {cid_m: mm.CHOICE_B}, out_mut)
            self.assertIn("独立三方回读失败", str(ctx_mut.exception))
            self.assertEqual(list(out_mut.iterdir()), [])

            # Also verify single-side missing file (no aliasing between van_bf and inherited side!)
            ba_single = copy.deepcopy(sc13)
            _get_row_er(_get_group(ba_single, "Enemy"), 23).values["レベル"] = 12
            _get_group(ba_single, "Enemy").rows[0].idx = 9  # force non-fast-path merge
            ma_sg, mb_sg = t / "r2_p2_01_sg_a", t / "r2_p2_01_sg_b"
            mb_sg.mkdir()
            _write_bin(ma_sg, "Dispos/SC13_11.bin", ba_single)
            plan_sg = mm.analyze_merge(ROOT, ma_sg, mb_sg)
            self.assertEqual(plan_sg.blocker_count, 0)

            def _mutating_van_merge(*args, **kwargs):
                if kwargs.get("return_bin_file") and kwargs.get("conflict_resolver") is not None:
                    self.assertIsNot(args[0], args[1])
                    self.assertIsNot(args[0], args[2])
                    # Mutating `a_bf` row 28 (0 -> 77) must be caught against immutable `van_bytes`!
                    _get_row_er(_get_group(args[1], "Enemy"), 28).values["レベル"] = 77
                return real_merge_fn(*args, **kwargs)

            out_sg = t / "r2_p2_01_sg_out"
            out_sg.mkdir()
            with mock.patch.object(mmd, "merge_dispos_three_way", side_effect=_mutating_van_merge):
                with self.assertRaises(mm.MergeValidationError) as ctx_sg:
                    mm.export_merge(plan_sg, {}, out_sg)
            self.assertIn("独立三方回读失败", str(ctx_sg.exception))
            self.assertEqual(list(out_sg.iterdir()), [])

            # --- P2-02: Added-row cross-gap move MUST invalidate saved Phase 3E plan ---
            na_r = _clone_dispos_row(_get_row_er(_get_group(sc13, "Enemy"), 23), new_excel_row=99, new_idx=0)
            na_r.values["レベル"] = 14
            nb_r = copy.deepcopy(na_r)
            nb_r.values["レベル"] = 15

            # Round 1: both add row 99 at END of Enemy (after row 30), choose A
            r1_a, r1_b = copy.deepcopy(sc13), copy.deepcopy(sc13)
            _get_group(r1_a, "Enemy").rows.append(copy.deepcopy(na_r))
            _get_group(r1_b, "Enemy").rows.append(copy.deepcopy(nb_r))
            for grp_s in (_get_group(r1_a, "Enemy"), _get_group(r1_b, "Enemy")):
                for i, r in enumerate(grp_s.rows):
                    r.idx = i
            mr1_a, mr1_b = t / "r2_p2_02_r1_a", t / "r2_p2_02_r1_b"
            _write_bin(mr1_a, "Dispos/SC13_11.bin", r1_a)
            _write_bin(mr1_b, "Dispos/SC13_11.bin", r1_b)
            pr1 = mm.analyze_merge(ROOT, mr1_a, mr1_b)
            cid99 = mmd.make_dispos_conflict_id("GameData/Dispos/SC13_11.bin", "Enemy", 99, "row", "")
            self.assertIn(cid99, pr1.conflicts)
            pfile = t / "r2_p2_02_plan.json"
            mmp.save_merge_plan_file(pr1, {cid99: mm.CHOICE_A}, pfile)
            loaded_r2 = mmp.load_merge_plan_file(pfile)

            # Round 2a: unrelated row 88 inserted BEFORE row 99 at tail (idx shifts, gap anchor unchanged) -> RESTORES!
            r2a_a, r2a_b = copy.deepcopy(sc13), copy.deepcopy(sc13)
            u88 = _clone_dispos_row(_get_row_er(_get_group(sc13, "Enemy"), 23), new_excel_row=88, new_idx=0)
            _get_group(r2a_a, "Enemy").rows.extend([copy.deepcopy(u88), copy.deepcopy(na_r)])
            _get_group(r2a_b, "Enemy").rows.extend([copy.deepcopy(u88), copy.deepcopy(nb_r)])
            for grp_s in (_get_group(r2a_a, "Enemy"), _get_group(r2a_b, "Enemy")):
                for i, r in enumerate(grp_s.rows):
                    r.idx = i
            mr2a_a, mr2a_b = t / "r2_p2_02_r2a_a", t / "r2_p2_02_r2a_b"
            _write_bin(mr2a_a, "Dispos/SC13_11.bin", r2a_a)
            _write_bin(mr2a_b, "Dispos/SC13_11.bin", r2a_b)
            pr2a = mm.analyze_merge(ROOT, mr2a_a, mr2a_b)
            rep2a = mmp.match_merge_plan(loaded_r2, pr2a, direction=mmp.DIRECTION_DIRECT)
            self.assertEqual(rep2a.restored_choices.get(cid99), mm.CHOICE_A)

            # Round 2b: same row 99 moved between original rows 23 and 24 -> MUST NOT auto-restore!
            r2b_a, r2b_b = copy.deepcopy(sc13), copy.deepcopy(sc13)
            ga2b, gb2b = _get_group(r2b_a, "Enemy"), _get_group(r2b_b, "Enemy")
            ga2b.rows = [ga2b.rows[0], copy.deepcopy(na_r), *ga2b.rows[1:]]
            gb2b.rows = [gb2b.rows[0], copy.deepcopy(nb_r), *gb2b.rows[1:]]
            for grp_s in (ga2b, gb2b):
                for i, r in enumerate(grp_s.rows):
                    r.idx = i
            mr2b_a, mr2b_b = t / "r2_p2_02_r2b_a", t / "r2_p2_02_r2b_b"
            _write_bin(mr2b_a, "Dispos/SC13_11.bin", r2b_a)
            _write_bin(mr2b_b, "Dispos/SC13_11.bin", r2b_b)
            pr2b = mm.analyze_merge(ROOT, mr2b_a, mr2b_b)
            rep2b = mmp.match_merge_plan(loaded_r2, pr2b, direction=mmp.DIRECTION_DIRECT)
            self.assertNotIn(cid99, rep2b.restored_choices)
            self.assertEqual(rep2b.get_entry(cid99).status, mmp.REUSE_CHANGED)

            # Round 2c: A/B swap of Round 1 -> reverse direction still swaps A<->B cleanly!
            pr_sw = mm.analyze_merge(ROOT, mr1_b, mr1_a)
            rep_sw = mmp.match_merge_plan(loaded_r2, pr_sw, direction=mmp.DIRECTION_AUTO)
            self.assertEqual(rep_sw.applied_direction, mmp.DIRECTION_SWAPPED)
            self.assertEqual(rep_sw.restored_choices.get(cid99), mm.CHOICE_B)

    def test_14_codex_round3_p1_p2_regressions(self) -> None:
        """Codex Round 3 Review: P1-01 no-baseline schema contract, P2-01 BASE-dropped added row order, P2-02 non-target path isolation."""
        self._require_vanilla()
        sc13 = gb.read_bin(DISPOS_DIR / "SC13_11.bin")
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)

            # --- P1-01: No-baseline Dispos/New.bin with bad field type/size or swapped field order MUST block ---
            bad_type = copy.deepcopy(sc13)
            bt_tbl = bad_type.table("配置")
            assert bt_tbl is not None
            bt_tbl.fields[0].ftype = "u8"
            bt_tbl.fields[0].size = 1
            for g in bt_tbl.groups:
                for r in g.rows:
                    r.values["個人"] = 0

            bad_order = copy.deepcopy(sc13)
            bo_tbl = bad_order.table("配置")
            assert bo_tbl is not None
            i_ax = next(i for i, f in enumerate(bo_tbl.fields) if f.unique_name == "出現X")
            i_az = next(i for i, f in enumerate(bo_tbl.fields) if f.unique_name == "出現Z")
            bo_tbl.fields[i_ax], bo_tbl.fields[i_az] = bo_tbl.fields[i_az], bo_tbl.fields[i_ax]

            for vname, bad_bf in (("bad_type", bad_type), ("bad_order", bad_order)):
                for mode in ("only_a", "only_b", "both_same"):
                    ma_s, mb_s = t / f"r3_p1_{vname}_{mode}_a", t / f"r3_p1_{vname}_{mode}_b"
                    ma_s.mkdir()
                    mb_s.mkdir()
                    if mode in ("only_a", "both_same"):
                        _write_bin(ma_s, "Dispos/New.bin", bad_bf)
                    if mode in ("only_b", "both_same"):
                        _write_bin(mb_s, "Dispos/New.bin", bad_bf)
                    ps = mm.analyze_merge(ROOT, ma_s, mb_s)
                    self.assertGreater(ps.blocker_count, 0, f"P1-01 {vname}/{mode} must block")
                    ods = t / f"r3_p1_{vname}_{mode}_out"
                    ods.mkdir()
                    with self.assertRaises(mm.MergeBlockedError):
                        mm.export_merge(ps, {}, ods)
                    self.assertEqual(list(ods.iterdir()), [])

            # Legal control group: valid New.bin still copies safely
            ma_ok, mb_ok = t / "r3_p1_ok_a", t / "r3_p1_ok_b"
            mb_ok.mkdir()
            _write_bin(ma_ok, "Dispos/New.bin", sc13)
            p_ok = mm.analyze_merge(ROOT, ma_ok, mb_ok)
            self.assertEqual((p_ok.auto_count, p_ok.conflict_count, p_ok.blocker_count), (1, 0, 0))
            od_ok = t / "r3_p1_ok_out"
            od_ok.mkdir()
            mm.export_merge(p_ok, {}, od_ok)
            self.assertTrue((od_ok / "romfs/GameData/Dispos/New.bin").is_file())

            # --- P2-01: Dropping added conflict row 102 (BASE) removes its ordering constraint ---
            # A adds [101, 102]; B adds [102, 99] (102 differs -> same_key_diff_add conflict)
            base_row = _get_row_er(_get_group(sc13, "Enemy"), 23)
            r99 = _clone_dispos_row(base_row, new_excel_row=99, new_idx=0)
            r101 = _clone_dispos_row(base_row, new_excel_row=101, new_idx=0)
            r102a = _clone_dispos_row(base_row, new_excel_row=102, new_idx=0)
            r102a.values["レベル"] = 14
            r102b = _clone_dispos_row(base_row, new_excel_row=102, new_idx=0)
            r102b.values["レベル"] = 15

            a_p2, b_p2 = copy.deepcopy(sc13), copy.deepcopy(sc13)
            _get_group(a_p2, "Enemy").rows.extend([copy.deepcopy(r101), copy.deepcopy(r102a)])
            _get_group(b_p2, "Enemy").rows.extend([copy.deepcopy(r102b), copy.deepcopy(r99)])
            for g_ in (_get_group(a_p2, "Enemy"), _get_group(b_p2, "Enemy")):
                for i, r in enumerate(g_.rows):
                    r.idx = i
            ma_p2, mb_p2 = t / "r3_p2_01_a", t / "r3_p2_01_b"
            _write_bin(ma_p2, "Dispos/SC13_11.bin", a_p2)
            _write_bin(mb_p2, "Dispos/SC13_11.bin", b_p2)
            cid102 = mmd.make_dispos_conflict_id("GameData/Dispos/SC13_11.bin", "Enemy", 102, "row", "")

            for label, src_a, src_b, ch_map in (
                ("direct", ma_p2, mb_p2, {mm.CHOICE_BASE: [23, 24, 27, 28, 29, 30, 99, 101], mm.CHOICE_A: [23, 24, 27, 28, 29, 30, 101, 102, 99], mm.CHOICE_B: [23, 24, 27, 28, 29, 30, 101, 102, 99]}),
                ("swapped", mb_p2, ma_p2, {mm.CHOICE_BASE: [23, 24, 27, 28, 29, 30, 99, 101], mm.CHOICE_A: [23, 24, 27, 28, 29, 30, 101, 102, 99], mm.CHOICE_B: [23, 24, 27, 28, 29, 30, 101, 102, 99]}),
            ):
                p_ord = mm.analyze_merge(ROOT, src_a, src_b)
                self.assertEqual((p_ord.auto_count, p_ord.conflict_count, p_ord.blocker_count), (2, 1, 0), label)
                self.assertIn(cid102, p_ord.conflicts, label)
                for ch, exp_ers in ch_map.items():
                    od_o = t / f"r3_p2_01_{label}_{ch}"
                    od_o.mkdir()
                    mm.export_merge(p_ord, {cid102: ch}, od_o)
                    got_ers = [r.excel_row for r in _get_group(gb.read_bin(od_o / "romfs/GameData/Dispos/SC13_11.bin"), "Enemy").rows]
                    self.assertEqual(got_ers, exp_ers, f"{label}/{ch}")

            # Explicit cycle among added rows MUST still block at analysis time
            a_cyc, b_cyc = copy.deepcopy(sc13), copy.deepcopy(sc13)
            _get_group(a_cyc, "Enemy").rows.extend([copy.deepcopy(r101), copy.deepcopy(r102a)])
            _get_group(b_cyc, "Enemy").rows.extend([copy.deepcopy(r102a), copy.deepcopy(r101)])
            for g_ in (_get_group(a_cyc, "Enemy"), _get_group(b_cyc, "Enemy")):
                for i, r in enumerate(g_.rows):
                    r.idx = i
            ma_cy, mb_cy = t / "r3_p2_01_cyc_a", t / "r3_p2_01_cyc_b"
            _write_bin(ma_cy, "Dispos/SC13_11.bin", a_cyc)
            _write_bin(mb_cy, "Dispos/SC13_11.bin", b_cyc)
            self.assertGreater(mm.analyze_merge(ROOT, ma_cy, mb_cy).blocker_count, 0)

            # --- P2-02: Non-target files under Dispos/ or HubDispos/ must NOT trigger Dispos strict dependency checks ---
            van_iso = t / "r3_p2_02_van"
            _make_mini_vanilla(van_iso, ("Person.bin", "Item.bin", "Skill.bin", "Job.bin"))
            # Valid parseable Legion.bin missing the `軍団兵` table
            (van_iso / "GameData/Legion.bin").write_bytes((VAN_GD / "Item.bin").read_bytes())

            # Prepare a subdirectory BIN payload with no LID refs (legal against `van_iso` whose Legion.bin lacks `軍団兵`)
            sub_no_lid = copy.deepcopy(sc13)
            for _g in sub_no_lid.table("配置").groups:
                for _r in _g.rows:
                    _r.values["軍団兵"] = ""

            for label, rel_p, payload in (
                ("plain_txt", "GameData/Dispos/note.txt", b"hello"),
                ("subdir_bin", "GameData/Dispos/sub/extra.bin", gb.write_bin(sub_no_lid)),
                ("hubdispos_bin", "GameData/HubDispos/SC00_01.bin", gb.write_bin(sc13)),
            ):
                ma_i, mb_i = t / f"r3_p2_02_{label}_a", t / f"r3_p2_02_{label}_b"
                mb_i.mkdir()
                dest = ma_i / rel_p
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(payload)
                pi = mm.analyze_merge(van_iso, ma_i, mb_i)
                self.assertEqual((pi.auto_count, pi.conflict_count, pi.blocker_count), (1, 0, 0), label)
                odi = t / f"r3_p2_02_{label}_out"
                odi.mkdir()
                res_i = mm.export_merge(pi, {}, odi)
                self.assertEqual(res_i["written_count"], 1, label)
                self.assertTrue((odi / "romfs" / rel_p).is_file(), label)

            # --- Subdirectory Dispos BIN generic reference integrity (Section 9 & 9b parity via _is_dispos_bin) ---
            # 1) Deleted LID referenced by modified GameData/Dispos/sub/extra.bin MUST block; unlinking succeeds!
            van_sub = t / "r3_sub_van"
            _make_mini_vanilla(van_sub, ("Person.bin", "Item.bin", "Skill.bin", "Job.bin", "Legion.bin"))
            sub_orig_p = van_sub / "GameData/Dispos/sub/extra.bin"
            sub_orig_p.parent.mkdir(parents=True, exist_ok=True)
            sub_orig_p.write_bytes(gb.write_bin(sc13))
            target_lid = str(_get_row_er(_get_group(sc13, "Enemy"), 23).values.get("軍団兵", ""))
            self.assertTrue(target_lid)
            leg_del = gb.read_bin(van_sub / "GameData/Legion.bin")
            leg_tbl = leg_del.table("軍団兵")
            assert leg_tbl is not None
            leg_tbl.rows = [r for r in leg_tbl.rows if r.key != target_lid]
            for i, r in enumerate(leg_tbl.rows):
                r.idx = i

            sub_mod = copy.deepcopy(sc13)
            _get_row_er(_get_group(sub_mod, "Enemy"), 23).values["レベル"] = 12
            ma_sd, mb_sd = t / "r3_sd_a", t / "r3_sd_b"
            _write_bin(ma_sd, "Legion.bin", leg_del)
            _write_bin(mb_sd, "Dispos/sub/extra.bin", sub_mod)
            p_sd = mm.analyze_merge(van_sub, ma_sd, mb_sd)
            self.assertEqual(p_sd.blocker_count, 0)
            od_sd = t / "r3_sd_out"
            od_sd.mkdir()
            with self.assertRaises(mm.MergeValidationError) as ctx_sd:
                mm.export_merge(p_sd, {}, od_sd)
            self.assertIn("Dispos/sub/extra.bin", str(ctx_sd.exception))
            self.assertIn(target_lid, str(ctx_sd.exception))
            self.assertEqual(list(od_sd.iterdir()), [])

            # Control: same-batch unlink of target_lid in extra.bin -> succeeds!
            sub_unlink = copy.deepcopy(sub_mod)
            _get_row_er(_get_group(sub_unlink, "Enemy"), 23).values["軍団兵"] = ""
            _write_bin(mb_sd, "Dispos/sub/extra.bin", sub_unlink)
            p_sd_ok = mm.analyze_merge(van_sub, ma_sd, mb_sd)
            od_sd_ok = t / "r3_sd_ok_out"
            od_sd_ok.mkdir()
            res_sd_ok = mm.export_merge(p_sd_ok, {}, od_sd_ok)
            self.assertEqual(res_sd_ok["written_count"], 2)

            # 2) Newly-added GameData/Dispos/sub/extra.bin with missing PID_R3_MISSING MUST block!
            sub_bad_pid = copy.deepcopy(sc13)
            _get_row_er(_get_group(sub_bad_pid, "Enemy"), 23).values["個人"] = "PID_R3_MISSING"
            ma_sp, mb_sp = t / "r3_sp_a", t / "r3_sp_b"
            mb_sp.mkdir()
            _write_bin(ma_sp, "Dispos/sub/extra.bin", sub_bad_pid)
            p_sp = mm.analyze_merge(ROOT, ma_sp, mb_sp)
            self.assertEqual(p_sp.blocker_count, 0)
            od_sp = t / "r3_sp_out"
            od_sp.mkdir()
            with self.assertRaises(mm.MergeValidationError) as ctx_sp:
                mm.export_merge(p_sp, {}, od_sp)
            self.assertIn("Dispos/sub/extra.bin", str(ctx_sp.exception))
            self.assertIn("PID_R3_MISSING", str(ctx_sp.exception))
            self.assertEqual(list(od_sp.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
