"""test_mod_merge.py - Comprehensive automated verification for two-Mod merge (Phase 1, Phase 2 & GUI)."""
from __future__ import annotations

import copy
import hashlib
from pathlib import Path
import shutil
import tempfile
import threading
import time
import tkinter as tk
import unittest
from unittest import mock

import gamedata_bin as gb
import merge_adapters as ma
import mod_merge as mm
import mod_viewer as mv
import person_config as pc

ROOT = Path(__file__).resolve().parent
VAN_GD = ROOT / "GameData"


def _has_core_fixtures() -> bool:
    return (
        (VAN_GD / "Job.bin").is_file()
        and (VAN_GD / "Person.bin").is_file()
        and (VAN_GD / "Reliance.bin").is_file()
        and (VAN_GD / "Item.bin").is_file()
        and (VAN_GD / "Skill.bin").is_file()
        and (VAN_GD / "Growth.bin").is_file()
        and (VAN_GD / "Costume.bin").is_file()
    )


def _write_bin_to(mod_romfs: Path, rel_gd: str, bf: gb.BinFile) -> Path:
    dest = mod_romfs / "GameData" / rel_gd
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(gb.write_bin(bf))
    return dest


def _snapshot_dir_digests(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            out[p.relative_to(root).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def _make_custom_vanilla(base_dir: Path, seed_bins: tuple[str, ...] = ("Job.bin", "Skill.bin", "Item.bin", "Person.bin")) -> Path:
    gd = base_dir / "GameData"
    gd.mkdir(parents=True, exist_ok=True)
    for fn in seed_bins:
        src = VAN_GD / fn
        if src.is_file():
            shutil.copy2(src, gd / fn)
    return base_dir


class ModMergeHeadlessTests(unittest.TestCase):
    def setUp(self) -> None:
        if not _has_core_fixtures():
            self.skipTest("Local vanilla GameData fixtures missing")

    def test_01_section1_acceptance_example_choices_reexport_undo_swap_and_assets(self) -> None:
        """Exact Section 1 example: base (10,8,4), A (14,8,5), B (10,12,6) -> B=(14,12,6), BASE=(14,12,4), swap & assets."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            van_dir = _make_custom_vanilla(t / "vanilla")
            van_job = gb.read_bin(van_dir / "GameData" / "Job.bin")
            jt = van_job.table("兵種")
            assert jt is not None
            target_row = next(r for r in jt.rows if r.key)
            jid = target_row.key

            # Set exact baseline values from Section 1 example: 力=10, 速さ=8, 移動=4
            target_row.values["力"] = 10
            target_row.values["速さ"] = 8
            target_row.values["移動"] = 4
            base_def = int(target_row.values["守備"])
            (van_dir / "GameData" / "Job.bin").write_bytes(gb.write_bin(van_job))

            # Pick a second valid job to test same-value merge & array-field whole-value conflict
            second_row = next(r for r in jt.rows if r.key and r.key != jid)
            jid2 = second_row.key
            valid_skills = [r.key for r in gb.read_bin(van_dir / "GameData" / "Skill.bin").table("スキル").rows if r.key]
            sid_a, sid_b = valid_skills[0], valid_skills[1]

            mod_a = t / "mod_a" / "romfs"
            mod_b = t / "mod_b" / "romfs"

            bf_a = copy.deepcopy(van_job)
            ra = next(r for r in bf_a.table("兵種").rows if r.key == jid)
            ra.values["力"] = 14
            ra.values["移動"] = 5
            ra.values["守備"] = base_def + 2  # same-value change on both A and B
            ra2 = next(r for r in bf_a.table("兵種").rows if r.key == jid2)
            ra2.values["所持スキル"] = [sid_a]
            _write_bin_to(mod_a, "Job.bin", bf_a)

            bf_b = copy.deepcopy(van_job)
            rb = next(r for r in bf_b.table("兵種").rows if r.key == jid)
            rb.values["速さ"] = 12
            rb.values["移動"] = 6
            rb.values["守備"] = base_def + 2  # same-value change
            rb2 = next(r for r in bf_b.table("兵種").rows if r.key == jid2)
            rb2.values["所持スキル"] = [sid_b]
            _write_bin_to(mod_b, "Job.bin", bf_b)

            # Unique assets, identical asset, and backup/temp files to be excluded
            (mod_a / "UI" / "Face").mkdir(parents=True, exist_ok=True)
            (mod_a / "UI" / "Face" / "only_a.png").write_bytes(b"PNG_A")
            (mod_a / "UI" / "Face" / "shared.png").write_bytes(b"PNG_SHARED")
            (mod_a / "GameData" / "Job.bin.bak").write_bytes(b"IGNORED_BAK")
            (mod_a / "GameData" / "temp.tmp").write_bytes(b"IGNORED_TMP")
            (mod_a / ".DS_Store").write_bytes(b"MAC_META")

            (mod_b / "UI" / "Face").mkdir(parents=True, exist_ok=True)
            (mod_b / "UI" / "Face" / "only_b.png").write_bytes(b"PNG_B")
            (mod_b / "UI" / "Face" / "shared.png").write_bytes(b"PNG_SHARED")

            dig_a_before = _snapshot_dir_digests(t / "mod_a")
            dig_b_before = _snapshot_dir_digests(t / "mod_b")
            dig_v_before = _snapshot_dir_digests(van_dir)

            plan = mm.analyze_merge(van_dir, t / "mod_a", t / "mod_b")
            self.assertEqual(plan.blocker_count, 0)
            self.assertEqual(plan.conflict_count, 2)
            self.assertEqual(plan.files["GameData/Job.bin"].auto_count, 3)  # 力(A), 速さ(B), 守備(same)
            self.assertFalse(plan.baseline_version_verified)

            cid_mov = mm.make_conflict_id("GameData/Job.bin", "兵種", "", f"key:{jid}", "移動")
            cid_sk = mm.make_conflict_id("GameData/Job.bin", "兵種", "", f"key:{jid2}", "所持スキル")
            self.assertIn(cid_mov, plan.conflicts)
            self.assertIn(cid_sk, plan.conflicts)
            # Array field is compared as a whole value (not concatenated)
            self.assertEqual(plan.conflicts[cid_sk].a_val, [sid_a])
            self.assertEqual(plan.conflicts[cid_sk].b_val, [sid_b])

            # Unresolved conflicts block export
            self.assertFalse(plan.can_export({cid_mov: mm.CHOICE_B}))
            with self.assertRaises(mm.MergeConflictUnresolvedError):
                mm.export_merge(plan, {cid_mov: mm.CHOICE_B}, t / "out_incomplete")

            # Export 1: choose B for 移動 (6), A for array field 所持スキル ([sid_a])
            out1 = t / "out_pick_b"
            out1.mkdir()
            res1 = mm.export_merge(plan, {cid_mov: mm.CHOICE_B, cid_sk: mm.CHOICE_A}, out1)
            self.assertEqual(res1["target"], out1 / "romfs")
            rb1 = gb.read_bin(out1 / "romfs" / "GameData" / "Job.bin")
            r1 = next(r for r in rb1.table("兵種").rows if r.key == jid)
            r1_2 = next(r for r in rb1.table("兵種").rows if r.key == jid2)
            self.assertEqual((r1.values["力"], r1.values["速さ"], r1.values["移動"]), (14, 12, 6))
            self.assertEqual(r1.values["守備"], base_def + 2)
            self.assertEqual(r1_2.values["所持スキル"], [sid_a])  # NOT concatenated with sid_b
            self.assertEqual((out1 / "romfs" / "UI" / "Face" / "only_a.png").read_bytes(), b"PNG_A")
            self.assertEqual((out1 / "romfs" / "UI" / "Face" / "only_b.png").read_bytes(), b"PNG_B")
            self.assertEqual((out1 / "romfs" / "UI" / "Face" / "shared.png").read_bytes(), b"PNG_SHARED")
            self.assertFalse((out1 / "romfs" / "GameData" / "Job.bin.bak").exists())
            self.assertFalse((out1 / "romfs" / "GameData" / "temp.tmp").exists())
            self.assertFalse((out1 / "romfs" / ".DS_Store").exists())

            # Export 2: change 移動 to BASE (4) and 所持スキル to B ([sid_b]); deliver into dir named `romfs` (no romfs/romfs!)
            out2_romfs = t / "out_pick_base" / "romfs"
            out2_romfs.mkdir(parents=True)
            res2 = mm.export_merge(plan, {cid_mov: mm.CHOICE_BASE, cid_sk: mm.CHOICE_B}, out2_romfs)
            self.assertEqual(res2["target"], out2_romfs)
            self.assertFalse((out2_romfs / "romfs").exists())
            rb2 = gb.read_bin(out2_romfs / "GameData" / "Job.bin")
            r2 = next(r for r in rb2.table("兵種").rows if r.key == jid)
            r2_2 = next(r for r in rb2.table("兵種").rows if r.key == jid2)
            self.assertEqual((r2.values["力"], r2.values["速さ"], r2.values["移動"]), (14, 12, 4))
            self.assertEqual(r2_2.values["所持スキル"], [sid_b])
            self.assertTrue((out2_romfs / "UI" / "Face" / "only_a.png").is_file())
            self.assertTrue((out2_romfs / "UI" / "Face" / "only_b.png").is_file())

            # Swap A/B: auto results must match identically
            plan_swap = mm.analyze_merge(van_dir, t / "mod_b", t / "mod_a")
            auto_ab = {
                (it.row_id, it.field): it.auto_result
                for it in plan.files["GameData/Job.bin"].items
                if it.kind == "auto"
            }
            auto_ba = {
                (it.row_id, it.field): it.auto_result
                for it in plan_swap.files["GameData/Job.bin"].items
                if it.kind == "auto"
            }
            self.assertEqual(auto_ab, auto_ba)
            out_swap = t / "out_swap"
            out_swap.mkdir()
            # Choosing A in swapped (B, A) corresponds to B in (A, B) -> 移動=6
            mm.export_merge(plan_swap, {cid_mov: mm.CHOICE_A, cid_sk: mm.CHOICE_B}, out_swap)
            r_sw = next(r for r in gb.read_bin(out_swap / "romfs" / "GameData" / "Job.bin").table("兵種").rows if r.key == jid)
            self.assertEqual((r_sw.values["力"], r_sw.values["速さ"], r_sw.values["移動"]), (14, 12, 6))

            # Source A, Source B, and Vanilla must be byte-for-byte untouched
            self.assertEqual(_snapshot_dir_digests(t / "mod_a"), dig_a_before)
            self.assertEqual(_snapshot_dir_digests(t / "mod_b"), dig_b_before)
            self.assertEqual(_snapshot_dir_digests(van_dir), dig_v_before)

            # Pure revert-to-vanilla case: only one conflicting field, choosing BASE omits the unchanged .bin from output
            rev_a = t / "rev_a" / "romfs"
            rev_b = t / "rev_b" / "romfs"
            rja = copy.deepcopy(van_job)
            rjb = copy.deepcopy(van_job)
            next(r for r in rja.table("兵種").rows if r.key == jid).values["移動"] = 5
            next(r for r in rjb.table("兵種").rows if r.key == jid).values["移動"] = 6
            _write_bin_to(rev_a, "Job.bin", rja)
            _write_bin_to(rev_b, "Job.bin", rjb)
            plan_rev = mm.analyze_merge(van_dir, rev_a, rev_b)
            out_rev = t / "out_rev"
            out_rev.mkdir()
            res_rev = mm.export_merge(plan_rev, {cid_mov: mm.CHOICE_BASE}, out_rev)
            self.assertEqual(res_rev["written_count"], 0)
            self.assertIn("GameData/Job.bin", res_rev["reverted_paths"])
            self.assertFalse((out_rev / "romfs" / "GameData" / "Job.bin").exists())

    def test_02_independent_same_name_fields_across_files_groups_and_support_stages(self) -> None:
        """Same-named fields across files (`力`), groups, and support levels (`命中` Lv0/Lv1) resolve independently."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            van_job = gb.read_bin(VAN_GD / "Job.bin")
            van_person = gb.read_bin(VAN_GD / "Person.bin")

            jid = next(r.key for r in van_job.table("兵種").rows if r.key)
            pid = next(r.key for r in van_person.table("個人").rows if r.key)
            sup_groups = [g for g in van_job.table("支援効果").groups if len(g.rows) >= 2]
            self.assertGreaterEqual(len(sup_groups), 2)
            g1_name, g2_name = sup_groups[0].name, sup_groups[1].name

            mod_a = t / "a" / "romfs"
            mod_b = t / "b" / "romfs"

            ja = copy.deepcopy(van_job)
            jb = copy.deepcopy(van_job)
            ja_r = next(r for r in ja.table("兵種").rows if r.key == jid)
            jb_r = next(r for r in jb.table("兵種").rows if r.key == jid)
            base_j_str = int(ja_r.values["力"])
            ja_r.values["力"] = base_j_str + 3
            jb_r.values["力"] = base_j_str + 5

            ga1 = next(g for g in ja.table("支援効果").groups if g.name == g1_name)
            gb1 = next(g for g in jb.table("支援効果").groups if g.name == g1_name)
            ga2 = next(g for g in ja.table("支援効果").groups if g.name == g2_name)
            gb2 = next(g for g in jb.table("支援効果").groups if g.name == g2_name)

            base_g1_lv0 = int(ga1.rows[0].values["命中"])
            base_g1_lv1 = int(ga1.rows[1].values["命中"])
            base_g2_lv0 = int(ga2.rows[0].values["命中"])

            ga1.rows[0].values["命中"] = base_g1_lv0 + 10
            gb1.rows[0].values["命中"] = base_g1_lv0 + 20
            ga1.rows[1].values["命中"] = base_g1_lv1 + 11
            gb1.rows[1].values["命中"] = base_g1_lv1 + 21
            ga2.rows[0].values["命中"] = base_g2_lv0 + 12
            gb2.rows[0].values["命中"] = base_g2_lv0 + 22
            _write_bin_to(mod_a, "Job.bin", ja)
            _write_bin_to(mod_b, "Job.bin", jb)

            pa = copy.deepcopy(van_person)
            pb = copy.deepcopy(van_person)
            pa_r = next(r for r in pa.table("個人").rows if r.key == pid)
            pb_r = next(r for r in pb.table("個人").rows if r.key == pid)
            base_p_str = int(pa_r.values["力"])
            pa_r.values["力"] = base_p_str + 7
            pb_r.values["力"] = base_p_str + 9
            _write_bin_to(mod_a, "Person.bin", pa)
            _write_bin_to(mod_b, "Person.bin", pb)

            plan = mm.analyze_merge(ROOT, mod_a, mod_b)
            self.assertEqual(plan.blocker_count, 0)
            self.assertEqual(plan.conflict_count, 5)

            cid_j_str = mm.make_conflict_id("GameData/Job.bin", "兵種", "", f"key:{jid}", "力")
            cid_p_str = mm.make_conflict_id("GameData/Person.bin", "個人", "", f"key:{pid}", "力")
            cid_g1_0 = mm.make_conflict_id("GameData/Job.bin", "支援効果", g1_name, "stage:0", "命中")
            cid_g1_1 = mm.make_conflict_id("GameData/Job.bin", "支援効果", g1_name, "stage:1", "命中")
            cid_g2_0 = mm.make_conflict_id("GameData/Job.bin", "支援効果", g2_name, "stage:0", "命中")
            self.assertEqual(set(plan.conflicts.keys()), {cid_j_str, cid_p_str, cid_g1_0, cid_g1_1, cid_g2_0})

            out = t / "out_indep"
            out.mkdir()
            mm.export_merge(
                plan,
                {
                    cid_j_str: mm.CHOICE_A,
                    cid_p_str: mm.CHOICE_B,
                    cid_g1_0: mm.CHOICE_A,
                    cid_g1_1: mm.CHOICE_B,
                    cid_g2_0: mm.CHOICE_BASE,
                },
                out,
            )

            rb_job = gb.read_bin(out / "romfs" / "GameData" / "Job.bin")
            rb_per = gb.read_bin(out / "romfs" / "GameData" / "Person.bin")
            self.assertEqual(next(r for r in rb_job.table("兵種").rows if r.key == jid).values["力"], base_j_str + 3)
            self.assertEqual(next(r for r in rb_per.table("個人").rows if r.key == pid).values["力"], base_p_str + 9)
            rg1 = next(g for g in rb_job.table("支援効果").groups if g.name == g1_name)
            rg2 = next(g for g in rb_job.table("支援効果").groups if g.name == g2_name)
            self.assertEqual(rg1.rows[0].values["命中"], base_g1_lv0 + 10)
            self.assertEqual(rg1.rows[1].values["命中"], base_g1_lv1 + 21)
            self.assertEqual(rg2.rows[0].values["命中"], base_g2_lv0)

    def test_03_person_reliance_coordinated_merge_and_broken_link_blocker(self) -> None:
        """Coordinated Person+Reliance merge handles serial slot remap, matrix expansion, and field conflicts; blocks broken links."""
        if not (ROOT / "CNzh" / "Person.msbt.zst").is_file():
            self.skipTest("CNzh/Person.msbt.zst missing")
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            sa = pc.PersonConfigSession(ROOT)
            ra = sa.clone_or_create_person(
                "PID_カイ", "PID_MergeA_Hero", name_zh="合并甲", short_ident="MergeA", allocate_serial=True
            )
            sb = pc.PersonConfigSession(ROOT)
            rb = sb.clone_or_create_person(
                "PID_セオドラ", "PID_MergeB_Hero", name_zh="合并乙", short_ident="MergeB", allocate_serial=True
            )
            self.assertEqual(ra["serial"], 42)
            self.assertEqual(rb["serial"], 42)

            # Add an ordinary stat conflict on PID_カイ alongside the new characters
            kai_a = sa.find_person_row("PID_カイ")
            kai_b = sb.find_person_row("PID_カイ")
            assert kai_a and kai_b
            base_kai_str = int(kai_a.values["力"])
            kai_a.values["力"] = base_kai_str + 2
            kai_b.values["力"] = base_kai_str + 5

            # Add a Reliance matrix compatibility conflict between two vanilla RIDs
            sup_a = sa.cur_bins["reliance"].table("支援一覧")
            sup_b = sb.cur_bins["reliance"].table("支援一覧")
            rk0, ck1 = sup_a.rows[0].key, sup_a.rows[1].key
            base_compat = int(sup_a.rows[0].values[mm._RELIANCE_COL][1])
            sup_a.rows[0].values[mm._RELIANCE_COL][1] = (base_compat + 1) % 5 + 1
            sup_b.rows[0].values[mm._RELIANCE_COL][1] = (base_compat + 2) % 5 + 1
            exp_compat_a = sup_a.rows[0].values[mm._RELIANCE_COL][1]

            mod_a = t / "pa" / "romfs"
            mod_b = t / "pb" / "romfs"
            _write_bin_to(mod_a, "Person.bin", sa.cur_bins["person"])
            _write_bin_to(mod_a, "Reliance.bin", sa.cur_bins["reliance"])
            _write_bin_to(mod_b, "Person.bin", sb.cur_bins["person"])
            _write_bin_to(mod_b, "Reliance.bin", sb.cur_bins["reliance"])

            plan = mm.analyze_merge(ROOT, mod_a, mod_b)
            self.assertEqual(plan.blocker_count, 0)
            self.assertEqual(plan.person_slot_remaps, {"PID_MergeB_Hero": {"from": 42, "to": 43}})
            cid_kai = mm.make_conflict_id("GameData/Person.bin", "個人", "", "key:PID_カイ", "力")
            cid_rel = mm.make_conflict_id("GameData/Reliance.bin", "支援一覧", "", f"matrix:{rk0}::{ck1}", mm._RELIANCE_COL)
            self.assertIn(cid_kai, plan.conflicts)
            self.assertIn(cid_rel, plan.conflicts)

            out = t / "out_pr"
            out.mkdir()
            mm.export_merge(plan, {cid_kai: mm.CHOICE_B, cid_rel: mm.CHOICE_A}, out)

            mp_bf = gb.read_bin(out / "romfs" / "GameData" / "Person.bin")
            mr_bf = gb.read_bin(out / "romfs" / "GameData" / "Reliance.bin")
            pmap = {r.key: r for r in mp_bf.table("個人").rows if r.key}
            self.assertEqual(pmap["PID_MergeA_Hero"].values["通し番号"], 42)
            self.assertEqual(pmap["PID_MergeB_Hero"].values["通し番号"], 43)
            self.assertEqual(pmap["PID_カイ"].values["力"], base_kai_str + 5)
            sup = mr_bf.table("支援一覧")
            self.assertEqual(len(sup.rows), 75)
            self.assertTrue(all(len(r.values[mm._RELIANCE_COL]) == 75 for r in sup.rows))
            self.assertEqual(sup.rows[0].values[mm._RELIANCE_COL][1], exp_compat_a)

            # Broken correspondence: Person references RID that is NOT in Reliance.bin -> blocked
            bad_b = t / "pb_bad" / "romfs"
            bad_p = copy.deepcopy(sb.cur_bins["person"])
            bad_row = next(r for r in bad_p.table("個人").rows if r.key == "PID_MergeB_Hero")
            bad_row.values["支援関係"] = "RID_NONEXISTENT_999"
            _write_bin_to(bad_b, "Person.bin", bad_p)
            plan_bad = mm.analyze_merge(ROOT, mod_a, bad_b)
            self.assertGreater(plan_bad.blocker_count, 0)
            self.assertTrue(any("RID_NONEXISTENT_999" in b.reason for b in plan_bad.blockers))

    def test_04_structural_resource_and_standalone_missing_reference_validation(self) -> None:
        """Cover anonymous-row ambiguity, same-key diff-add, resource rules, Growth dup, and standalone ref checks."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)

            # A. Phase 3D resolvable whole-row conflict (JID_CLASH_NEW) + real blockers:
            #    anonymous-row ambiguity, Data.bin, resource clash, case collision, Growth dup, missing table
            mod_a = t / "sa" / "romfs"
            mod_b = t / "sb" / "romfs"
            van_job = gb.read_bin(VAN_GD / "Job.bin")
            ja = copy.deepcopy(van_job)
            jb = copy.deepcopy(van_job)
            add_a = copy.deepcopy(ja.table("兵種").rows[0])
            add_a.key = "JID_CLASH_NEW"
            add_a.values["力"] = 10
            ja.table("兵種").rows.append(add_a)
            add_b = copy.deepcopy(jb.table("兵種").rows[0])
            add_b.key = "JID_CLASH_NEW"
            add_b.values["力"] = 20
            jb.table("兵種").rows.append(add_b)
            _write_bin_to(mod_a, "Job.bin", ja)
            _write_bin_to(mod_b, "Job.bin", jb)

            # Legacy adapter default behavior (enable_structural_conflicts=False) MUST remain non-resolvable
            _, legacy_j_info = ma.merge_bin_three_way(van_job, ja, jb, strict_identity=True)
            self.assertTrue(any(not c.get("resolvable", True) for c in legacy_j_info["conflicts"]))

            # Ambiguous anonymous row edit on both sides in Costume.bin
            van_cos = gb.read_bin(VAN_GD / "Costume.bin")
            ca = copy.deepcopy(van_cos)
            cb = copy.deepcopy(van_cos)
            anon_idx = next(
                (i for i, r in enumerate(van_cos.table("衣装制限").rows) if not r.key or r.key == ">"),
                None,
            )
            if anon_idx is not None:
                # Modify a string/int field differently on both sides for same anonymous row
                f0 = van_cos.table("衣装制限").fields[0].unique_name
                ca.table("衣装制限").rows[anon_idx].values[f0] = "PID_FAKE_A"
                cb.table("衣装制限").rows[anon_idx].values[f0] = "PID_FAKE_B"
                _write_bin_to(mod_a, "Costume.bin", ca)
                _write_bin_to(mod_b, "Costume.bin", cb)

            # Resource: A matches vanilla, B changed -> auto-adopts B; plus another resource clashing -> blocked
            van_res = ROOT / "Layout" / "Battle.arc.zst"
            if van_res.is_file():
                (mod_a / "Layout").mkdir(parents=True, exist_ok=True)
                (mod_b / "Layout").mkdir(parents=True, exist_ok=True)
                (mod_a / "Layout" / "Battle.arc.zst").write_bytes(van_res.read_bytes())
                (mod_b / "Layout" / "Battle.arc.zst").write_bytes(b"MODIFIED_BY_B_ONLY")

            (mod_a / "UI" / "Face").mkdir(parents=True, exist_ok=True)
            (mod_b / "UI" / "Face").mkdir(parents=True, exist_ok=True)
            (mod_a / "UI" / "Face" / "clash.png").write_bytes(b"IMG_A")
            (mod_b / "UI" / "Face" / "clash.png").write_bytes(b"IMG_B")
            (mod_a / "GameData" / "Data.bin").write_bytes(b"DATA_BIN_SPECIAL")

            # Cross-mod case collision
            (mod_a / "UI" / "CaseTest.txt").write_bytes(b"1")
            (mod_b / "UI" / "casetest.txt").write_bytes(b"2")

            # Duplicate カテゴリ in Growth.bin -> blocker
            van_growth = gb.read_bin(VAN_GD / "Growth.bin")
            ga = copy.deepcopy(van_growth)
            gl_grp = next(g for g in ga.table("成長リスト").groups if g.rows)
            gl_grp.rows.append(copy.deepcopy(gl_grp.rows[0]))
            _write_bin_to(mod_a, "Growth.bin", ga)

            # Incompatible table schema (missing table) in Item.bin -> blocker
            van_item = gb.read_bin(VAN_GD / "Item.bin")
            ia = copy.deepcopy(van_item)
            ia.tables = ia.tables[:1]
            _write_bin_to(mod_a, "Item.bin", ia)

            plan = mm.analyze_merge(ROOT, mod_a, mod_b)
            job_fp = plan.files["GameData/Job.bin"]
            self.assertEqual(job_fp.strategy, "merge_bin")
            self.assertEqual(job_fp.conflict_count, 1)
            self.assertEqual(job_fp.blocker_count, 0)
            job_conf = next(it for it in job_fp.items if it.kind == "conflict")
            self.assertEqual(job_conf.row_key, "JID_CLASH_NEW")
            self.assertEqual(job_conf.field_display, "整条记录")

            self.assertEqual(plan.files["GameData/Data.bin"].strategy, "blocked")
            self.assertEqual(plan.files["GameData/Growth.bin"].strategy, "blocked")
            self.assertEqual(plan.files["GameData/Item.bin"].strategy, "blocked")
            clash_fp = plan.files["UI/Face/clash.png"]
            clash_cid = mm.make_resource_conflict_id("UI/Face/clash.png")
            self.assertEqual(clash_fp.category, "resource")
            self.assertEqual(clash_fp.strategy, "choose_resource")
            self.assertEqual(clash_fp.conflict_count, 1)
            self.assertEqual(clash_fp.blocker_count, 0)
            self.assertIn(clash_cid, plan.conflicts)
            self.assertTrue(any("大小写冲突" in b.reason for b in plan.blockers))
            if anon_idx is not None:
                self.assertEqual(plan.files["GameData/Costume.bin"].strategy, "blocked")
            if van_res.is_file():
                self.assertEqual(plan.files["Layout/Battle.arc.zst"].strategy, "copy_b")
            self.assertFalse(plan.can_export({job_conf.conflict_id: mm.CHOICE_A, clash_cid: mm.CHOICE_A}))
            with self.assertRaises(mm.MergeBlockedError):
                mm.export_merge(plan, {job_conf.conflict_id: mm.CHOICE_A, clash_cid: mm.CHOICE_A}, t / "out_still_blocked")

            # Duplicate JID in Job.bin MUST still be blocked (cannot upgrade to structural choice),
            # and on-disk duplicate key in Item.bin MUST also be blocked by analyze_merge.
            ja_dup = copy.deepcopy(van_job)
            ja_dup.table("兵種").rows.append(copy.deepcopy(ja_dup.table("兵種").rows[1]))
            _, dup_j_info = ma.merge_bin_three_way(
                van_job,
                ja_dup,
                van_job,
                strict_identity=True,
                enable_structural_conflicts=True,
                rel_path="GameData/Job.bin",
            )
            self.assertTrue(any(not c.get("resolvable", True) for c in dup_j_info["conflicts"]))
            self.assertFalse(any(c.get("resolvable", False) for c in dup_j_info["conflicts"]))

            dup_a = t / "dup_ia" / "romfs"
            dup_b = t / "dup_ib" / "romfs"
            ia_dup = copy.deepcopy(van_item)
            ia_dup.table("アイテム").rows.append(copy.deepcopy(ia_dup.table("アイテム").rows[1]))
            _write_bin_to(dup_a, "Item.bin", ia_dup)
            (dup_b / "UI").mkdir(parents=True, exist_ok=True)
            (dup_b / "UI" / "ok.txt").write_bytes(b"ok")
            plan_dup_i = mm.analyze_merge(ROOT, dup_a, dup_b)
            self.assertEqual(plan_dup_i.files["GameData/Item.bin"].strategy, "blocked")
            self.assertGreater(plan_dup_i.blocker_count, 0)

            # B. Standalone missing-reference validation (NO editor sessions open!)
            ref_a = t / "ref_a" / "romfs"
            ref_b = t / "ref_b" / "romfs"
            j_bad = copy.deepcopy(van_job)
            j_ok = copy.deepcopy(van_job)
            jid = next(r.key for r in j_bad.table("兵種").rows if r.key)
            valid_sid = next(r.key for r in gb.read_bin(VAN_GD / "Skill.bin").table("スキル").rows if r.key)
            next(r for r in j_bad.table("兵種").rows if r.key == jid).values["所持スキル"] = ["SID_MISSING_MERGE_999"]
            next(r for r in j_ok.table("兵種").rows if r.key == jid).values["所持スキル"] = [valid_sid]
            _write_bin_to(ref_a, "Job.bin", j_bad)
            _write_bin_to(ref_b, "Job.bin", j_ok)

            plan_ref = mm.analyze_merge(ROOT, ref_a, ref_b)
            self.assertEqual(plan_ref.blocker_count, 0)
            cid = mm.make_conflict_id("GameData/Job.bin", "兵種", "", f"key:{jid}", "所持スキル")
            self.assertIn(cid, plan_ref.conflicts)

            # Picking A introduces missing skill -> MergeValidationError with file, object, field, ID!
            out_fail = t / "out_ref_fail"
            out_fail.mkdir()
            with self.assertRaises(mm.MergeValidationError) as ctx:
                mm.export_merge(plan_ref, {cid: mm.CHOICE_A}, out_fail)
            err_msg = str(ctx.exception)
            self.assertIn("GameData/Job.bin", err_msg)
            self.assertIn(jid, err_msg)
            self.assertIn("所持スキル", err_msg)
            self.assertIn("SID_MISSING_MERGE_999", err_msg)
            self.assertEqual(list(out_fail.iterdir()), [])  # nothing written

            # Switching to B (valid skill) succeeds cleanly
            res_ok = mm.export_merge(plan_ref, {cid: mm.CHOICE_B}, out_fail)
            self.assertEqual(res_ok["written_count"], 1)

            # C. Deleted vanilla skill still referenced by Job.bin -> blocked by standalone validation
            del_a = t / "del_a" / "romfs"
            del_b = t / "del_b" / "romfs"
            van_sk = gb.read_bin(VAN_GD / "Skill.bin")
            # Find a skill referenced by vanilla Job.bin
            job_ref_sid = next(
                sid
                for r in van_job.table("兵種").rows
                for sid in (r.values.get("所持スキル") or [])
                if sid and sid != "SID_無し"
            )
            sk_del = copy.deepcopy(van_sk)
            sk_del.table("スキル").rows = [r for r in sk_del.table("スキル").rows if r.key != job_ref_sid]
            _write_bin_to(del_a, "Skill.bin", sk_del)
            (del_b / "UI").mkdir(parents=True)
            (del_b / "UI" / "b.txt").write_bytes(b"ok")
            plan_del = mm.analyze_merge(ROOT, del_a, del_b)
            out_del = t / "out_del_fail"
            out_del.mkdir()
            with self.assertRaises(mm.MergeValidationError) as ctx_del:
                mm.export_merge(plan_del, {}, out_del)
            self.assertIn(job_ref_sid, str(ctx_del.exception))

    def test_05_stale_input_g0_nonempty_overlap_symlink_and_second_write_failure(self) -> None:
        """Verify input drift detection, G0/patch rejection, non-empty target, symlink overlap, and 2nd-file failure cleanup."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            mod_a = t / "mod_a" / "romfs"
            mod_b = t / "mod_b" / "romfs"
            (mod_a / "UI").mkdir(parents=True)
            (mod_b / "UI").mkdir(parents=True)
            fa = mod_a / "UI" / "01_a.txt"
            fb = mod_b / "UI" / "02_b.txt"
            fa.write_bytes(b"AAA")
            fb.write_bytes(b"BBB")

            plan = mm.analyze_merge(ROOT, t / "mod_a", t / "mod_b")

            # 1. Non-empty target rejected without touching existing contents
            non_empty = t / "non_empty"
            non_empty.mkdir()
            (non_empty / "keep.txt").write_bytes(b"KEEP")
            with self.assertRaises(mm.MergePathError):
                mm.export_merge(plan, {}, non_empty)
            self.assertEqual((non_empty / "keep.txt").read_bytes(), b"KEEP")

            # 2. Overlap with Mod A, Mod B, vanilla, read-only romfs_root, and symlink to Mod A
            ro_romfs = t / "ro_romfs"
            ro_romfs.mkdir()
            sym_to_a = t / "symlink_a"
            sym_to_a.symlink_to(t / "mod_a")
            for bad_target in (t / "mod_a", mod_a, t / "mod_b", ROOT, VAN_GD, ro_romfs, sym_to_a):
                with self.assertRaises(mm.MergePathError):
                    mm.validate_merge_export_target(plan, bad_target, romfs_root=ro_romfs)

            # 3. Simulated 2nd file write failure: cleans temp staging, preserves empty user dir, inputs untouched
            fail_out = t / "fail_out"
            fail_out.mkdir()
            dig_a = _snapshot_dir_digests(t / "mod_a")
            dig_b = _snapshot_dir_digests(t / "mod_b")
            orig_write = mm._write_staged_blob
            call_count = [0]

            def _boom_on_second(dest: Path, blob: bytes) -> None:
                call_count[0] += 1
                if call_count[0] == 2:
                    raise OSError("simulated disk full on second file")
                orig_write(dest, blob)

            with mock.patch("mod_merge_export._write_staged_blob", side_effect=_boom_on_second):
                with self.assertRaises(OSError):
                    mm.export_merge(plan, {}, fail_out)
            self.assertTrue(fail_out.is_dir())
            self.assertEqual(list(fail_out.iterdir()), [])
            self.assertFalse(any(p.name.startswith(".fefw-merge-") for p in t.iterdir()))
            self.assertEqual(_snapshot_dir_digests(t / "mod_a"), dig_a)
            self.assertEqual(_snapshot_dir_digests(t / "mod_b"), dig_b)

            # 4. Input changed after analysis -> MergeStaleInputError
            fa.write_bytes(b"AAA_MODIFIED")
            stale_out = t / "stale_out"
            stale_out.mkdir()
            with self.assertRaises(mm.MergeStaleInputError):
                mm.export_merge(plan, {}, stale_out)
            self.assertEqual(list(stale_out.iterdir()), [])

    def test_06_review_p1_concurrent_user_file_in_romfs_target_preserved(self) -> None:
        """P1 #1: File added to empty `romfs` target during staging must abort delivery and remain intact."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            mod_a = t / "a" / "romfs"
            mod_b = t / "b" / "romfs"
            (mod_a / "UI").mkdir(parents=True)
            (mod_b / "UI").mkdir(parents=True)
            (mod_a / "UI" / "a.txt").write_bytes(b"FROM_A")
            (mod_b / "UI" / "b.txt").write_bytes(b"FROM_B")

            plan = mm.analyze_merge(ROOT, t / "a", t / "b")

            # Case 1: Empty dir named `romfs` receives `userfile.txt` during staging
            target_romfs = t / "romfs"
            target_romfs.mkdir()
            orig_write = mm._write_staged_blob
            injected = [False]

            def _inject_userfile(dest: Path, blob: bytes) -> None:
                orig_write(dest, blob)
                if not injected[0]:
                    injected[0] = True
                    (target_romfs / "userfile.txt").write_bytes(b"USER_DO_NOT_DELETE")

            with mock.patch("mod_merge_export._write_staged_blob", side_effect=_inject_userfile):
                with self.assertRaises(mm.MergePathError):
                    mm.export_merge(plan, {}, target_romfs)

            # userfile.txt MUST survive untouched, no merged files left behind, no temp staging dirs
            self.assertEqual((target_romfs / "userfile.txt").read_bytes(), b"USER_DO_NOT_DELETE")
            self.assertEqual([p.name for p in target_romfs.iterdir()], ["userfile.txt"])
            self.assertFalse(any(p.name.startswith(".fefw-merge-") for p in t.iterdir()))

            # Case 2: Non-romfs empty parent dir receives `userfile.txt` during staging
            target_parent = t / "export_parent"
            target_parent.mkdir()
            injected2 = [False]

            def _inject_parent_file(dest: Path, blob: bytes) -> None:
                orig_write(dest, blob)
                if not injected2[0]:
                    injected2[0] = True
                    (target_parent / "userfile.txt").write_bytes(b"PARENT_KEEP")

            with mock.patch("mod_merge_export._write_staged_blob", side_effect=_inject_parent_file):
                with self.assertRaises(mm.MergePathError):
                    mm.export_merge(plan, {}, target_parent)

            self.assertEqual((target_parent / "userfile.txt").read_bytes(), b"PARENT_KEEP")
            self.assertFalse((target_parent / "romfs").exists())

    def test_07_review_p1_reliance_missing_subtable_and_schema_blocked_both_directions(self) -> None:
        """P1 #2: Removing/altering a Reliance.bin non-matrix sub-table must block in BOTH A/B orders."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            van_rel = gb.read_bin(VAN_GD / "Reliance.bin")
            self.assertIsNotNone(van_rel.table("トビヤススカウト"))

            mod_van = t / "mod_van" / "romfs"
            mod_missing = t / "mod_missing" / "romfs"
            _write_bin_to(mod_van, "Reliance.bin", van_rel)

            rel_missing = copy.deepcopy(van_rel)
            rel_missing.tables = [tb for tb in rel_missing.tables if tb.name != "トビヤススカウト"]
            _write_bin_to(mod_missing, "Reliance.bin", rel_missing)

            # Both (A=vanilla, B=missing) AND (A=missing, B=vanilla) must block symmetrically
            for label, dir_a, dir_b in (
                ("A=van, B=missing", mod_van, mod_missing),
                ("A=missing, B=van", mod_missing, mod_van),
            ):
                plan = mm.analyze_merge(ROOT, dir_a, dir_b)
                self.assertGreater(plan.blocker_count, 0, msg=f"Expected blocker for {label}")
                self.assertIn("GameData/Reliance.bin", plan.files, msg=f"Missing Reliance plan for {label}")
                self.assertEqual(plan.files["GameData/Reliance.bin"].strategy, "blocked", msg=label)
                with self.assertRaises(mm.MergeBlockedError):
                    mm.export_merge(plan, {}, t / f"out_{label.replace(' ', '_').replace(',', '').replace('=', '_')}")

            # Also verify unsupported newly added sub-table in Reliance.bin blocks in both directions
            mod_extra = t / "mod_extra" / "romfs"
            rel_extra = copy.deepcopy(van_rel)
            extra_tbl = copy.deepcopy(rel_extra.table("トビヤススカウト"))
            extra_tbl.name = "未知子表"
            rel_extra.tables.append(extra_tbl)
            _write_bin_to(mod_extra, "Reliance.bin", rel_extra)
            for dir_a, dir_b in ((mod_van, mod_extra), (mod_extra, mod_van)):
                plan_ex = mm.analyze_merge(ROOT, dir_a, dir_b)
                self.assertGreater(plan_ex.blocker_count, 0)
                self.assertEqual(plan_ex.files["GameData/Reliance.bin"].strategy, "blocked")

    def test_08_review_p2_dispos_missing_pid_and_deleted_refs_in_unmodified_dispos(self) -> None:
        """P2 #3: Dispos/*.bin invalid PID must be blocked; deleting vanilla PID/IID referenced by unmodified Dispos must be blocked."""
        dispos_dir = VAN_GD / "Dispos"
        if not dispos_dir.is_dir():
            self.skipTest("Vanilla Dispos directory missing")

        # Pick SC11_07.bin if available, otherwise first Dispos bin with a valid Person PID and Item IID
        cand_path = dispos_dir / "SC11_07.bin"
        if not cand_path.is_file():
            cand_path = next(sorted(dispos_dir.glob("*.bin")), None)  # type: ignore[arg-type]
        if cand_path is None:
            self.skipTest("No Dispos/*.bin files found")

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            van_disp_bf = gb.read_bin(cand_path)
            dt = van_disp_bf.table("配置")
            assert dt is not None
            sample_grp = next(g for g in dt.groups if g.rows)

            # 1. Modified Dispos referencing nonexistent PID_MISSING_987
            mod_a = t / "da" / "romfs"
            mod_b = t / "db" / "romfs"
            bad_disp = copy.deepcopy(van_disp_bf)
            bad_grp = next(g for g in bad_disp.table("配置").groups if g.name == sample_grp.name)
            bad_grp.rows[0].values["個人"] = "PID_MISSING_987"
            _write_bin_to(mod_a, f"Dispos/{cand_path.name}", bad_disp)
            (mod_b / "UI").mkdir(parents=True)
            (mod_b / "UI" / "b.txt").write_bytes(b"ok")

            plan = mm.analyze_merge(ROOT, mod_a, mod_b)
            self.assertEqual(plan.blocker_count, 0)
            out1 = t / "out_bad_pid"
            out1.mkdir()
            with self.assertRaises(mm.MergeValidationError) as ctx:
                mm.export_merge(plan, {}, out1)
            msg = str(ctx.exception)
            self.assertIn(f"GameData/Dispos/{cand_path.name}", msg)
            self.assertIn(sample_grp.name, msg)
            self.assertIn("個人", msg)
            self.assertIn("PID_MISSING_987", msg)
            self.assertEqual(list(out1.iterdir()), [])

            # 2. Deleting a vanilla PID still referenced by an UNMODIFIED vanilla Dispos file
            van_pids = {r.key for r in gb.read_bin(VAN_GD / "Person.bin").table("個人").rows if r.key}
            ref_pid = next(
                (
                    str(r.values.get("個人", ""))
                    for g in dt.groups
                    for r in g.rows
                    if str(r.values.get("個人", "")) in van_pids
                ),
                None,
            )
            self.assertIsNotNone(ref_pid)
            del_a = t / "del_pid_a" / "romfs"
            del_b = t / "del_pid_b" / "romfs"
            p_del = gb.read_bin(VAN_GD / "Person.bin")
            p_del.table("個人").rows = [r for r in p_del.table("個人").rows if r.key != ref_pid]
            _write_bin_to(del_a, "Person.bin", p_del)
            (del_b / "UI").mkdir(parents=True)
            (del_b / "UI" / "b.txt").write_bytes(b"ok")
            plan_del = mm.analyze_merge(ROOT, del_a, del_b)
            out2 = t / "out_del_pid"
            out2.mkdir()
            with self.assertRaises(mm.MergeValidationError) as ctx2:
                mm.export_merge(plan_del, {}, out2)
            self.assertIn("GameData/Dispos/", str(ctx2.exception))
            self.assertIn(str(ref_pid), str(ctx2.exception))

    def test_09_review_p2_lowercase_and_mixed_case_filenames_cannot_bypass_validation(self) -> None:
        """P2 #4: `GameData/job.bin`, `gamedata/Job.bin`, and `GameData/person.bin` must canonicalize and run full validation."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            van_job = gb.read_bin(VAN_GD / "Job.bin")
            van_per = gb.read_bin(VAN_GD / "Person.bin")
            jid = next(r.key for r in van_job.table("兵種").rows if r.key)
            pid = next(r.key for r in van_per.table("個人").rows if r.key)

            # 1. `GameData/job.bin` with missing skill SID_MISSING_987
            bad_job = copy.deepcopy(van_job)
            next(r for r in bad_job.table("兵種").rows if r.key == jid).values["所持スキル"] = ["SID_MISSING_987"]
            for idx, rel_variant in enumerate(("GameData/job.bin", "gamedata/Job.bin")):
                ma_dir = t / f"case_a_{idx}" / "romfs"
                mb_dir = t / f"case_b_{idx}" / "romfs"
                dest = ma_dir / rel_variant
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(gb.write_bin(bad_job))
                (mb_dir / "UI").mkdir(parents=True)
                (mb_dir / "UI" / "b.txt").write_bytes(b"ok")

                plan = mm.analyze_merge(ROOT, ma_dir, mb_dir)
                self.assertIn("GameData/Job.bin", plan.files)
                out = t / f"out_case_{idx}"
                out.mkdir()
                with self.assertRaises(mm.MergeValidationError) as ctx:
                    mm.export_merge(plan, {}, out)
                self.assertIn("GameData/Job.bin", str(ctx.exception))
                self.assertIn("SID_MISSING_987", str(ctx.exception))

            # 2. `GameData/person.bin` with missing job JID_MISSING_987
            bad_per = copy.deepcopy(van_per)
            next(r for r in bad_per.table("個人").rows if r.key == pid).values["兵種"] = "JID_MISSING_987"
            pa_dir = t / "case_pa" / "romfs"
            pb_dir = t / "case_pb" / "romfs"
            pdest = pa_dir / "GameData" / "person.bin"
            pdest.parent.mkdir(parents=True, exist_ok=True)
            pdest.write_bytes(gb.write_bin(bad_per))
            (pb_dir / "UI").mkdir(parents=True)
            (pb_dir / "UI" / "b.txt").write_bytes(b"ok")

            plan_p = mm.analyze_merge(ROOT, pa_dir, pb_dir)
            self.assertIn("GameData/Person.bin", plan_p.files)
            out_p = t / "out_case_p"
            out_p.mkdir()
            with self.assertRaises(mm.MergeValidationError) as ctx_p:
                mm.export_merge(plan_p, {}, out_p)
            self.assertIn("GameData/Person.bin", str(ctx_p.exception))
            self.assertIn("JID_MISSING_987", str(ctx_p.exception))

            # 3. Valid lowercase `GameData/job.bin` exports to canonical `GameData/Job.bin`
            ok_job = copy.deepcopy(van_job)
            r_ok = next(r for r in ok_job.table("兵種").rows if r.key == jid)
            r_ok.values["力"] = int(r_ok.values["力"]) + 1
            oka = t / "ok_case_a" / "romfs"
            okb = t / "ok_case_b" / "romfs"
            (oka / "GameData").mkdir(parents=True)
            (oka / "GameData" / "job.bin").write_bytes(gb.write_bin(ok_job))
            (okb / "UI").mkdir(parents=True)
            (okb / "UI" / "b.txt").write_bytes(b"ok")
            plan_ok = mm.analyze_merge(ROOT, oka, okb)
            out_ok = t / "out_ok_case"
            out_ok.mkdir()
            res_ok = mm.export_merge(plan_ok, {}, out_ok)
            self.assertIn("GameData/Job.bin", res_ok["rel_paths"])
            self.assertTrue((out_ok / "romfs" / "GameData" / "Job.bin").is_file())

    def test_10_review_p2_directory_and_file_symlinks_in_source_mod_blocked(self) -> None:
        """P2 #5: Directory symlinks and file symlinks inside source Mods must be blocked, never silently skipped."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            ext_layout = t / "external_layout"
            ext_layout.mkdir()
            (ext_layout / "icon.png").write_bytes(b"ICON_BYTES")
            ext_file = t / "external_file.png"
            ext_file.write_bytes(b"FILE_BYTES")

            # Case A: Directory symlink `Layout` in Mod A
            mod_a = t / "sym_dir_a" / "romfs"
            mod_b = t / "sym_dir_b" / "romfs"
            mod_a.mkdir(parents=True)
            (mod_b / "UI").mkdir(parents=True)
            (mod_b / "UI" / "b.txt").write_bytes(b"ok")
            (mod_a / "Layout").symlink_to(ext_layout, target_is_directory=True)

            plan_dir = mm.analyze_merge(ROOT, t / "sym_dir_a", t / "sym_dir_b")
            self.assertGreater(plan_dir.blocker_count, 0)
            self.assertTrue(any("Layout" in b.rel_path and "目录符号链接" in b.reason for b in plan_dir.blockers))
            with self.assertRaises(mm.MergeBlockedError):
                mm.export_merge(plan_dir, {}, t / "out_sym_dir")

            # Case B: File symlink `UI/Face/link.png` in Mod B
            mod_a2 = t / "sym_file_a" / "romfs"
            mod_b2 = t / "sym_file_b" / "romfs"
            (mod_a2 / "UI").mkdir(parents=True)
            (mod_a2 / "UI" / "a.txt").write_bytes(b"ok")
            (mod_b2 / "UI" / "Face").mkdir(parents=True)
            (mod_b2 / "UI" / "Face" / "link.png").symlink_to(ext_file)

            plan_file = mm.analyze_merge(ROOT, t / "sym_file_a", t / "sym_file_b")
            self.assertGreater(plan_file.blocker_count, 0)
            self.assertTrue(any("UI/Face/link.png" in b.rel_path and "文件符号链接" in b.reason for b in plan_file.blockers))
            with self.assertRaises(mm.MergeBlockedError):
                mm.export_merge(plan_file, {}, t / "out_sym_file")


class ModMergeGuiSmokeTests(unittest.TestCase):
    def setUp(self) -> None:
        if not _has_core_fixtures():
            self.skipTest("Local vanilla GameData fixtures missing")

    def _fail_unexpected_modal(self, name: str):
        def _boom(*args, **kwargs):
            raise AssertionError(f"Unexpected modal dialog {name}: args={args} kwargs={kwargs}")
        return _boom

    def _pump_tk(self, app: mv.ModViewerApp) -> None:
        # Use non-blocking Tcl dooneevent(DONT_WAIT) so consecutive Tk roots on macOS never block in AppKit.
        flags = tk._tkinter.ALL_EVENTS | tk._tkinter.DONT_WAIT
        for _ in range(64):
            if not app.tk.dooneevent(flags):
                break

    def _wait_idle(self, app: mv.ModViewerApp, frame, timeout: float = 15.0) -> None:
        deadline = time.monotonic() + timeout
        while frame._is_busy():
            if time.monotonic() > deadline:
                raise AssertionError("Timed out waiting for background merge worker")
            self._pump_tk(app)
            time.sleep(0.02)
        self._pump_tk(app)

    def test_gui_navigation_analysis_filter_batch_resolve_cancel_export_baseline_and_close(self) -> None:
        """Full GUI smoke test with strict modal mocking, hidden-conflict guard, batch isolation, and unsaved workbench preservation."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            van_dir = _make_custom_vanilla(t / "vanilla")
            van_job = gb.read_bin(van_dir / "GameData" / "Job.bin")
            jt = van_job.table("兵種")
            assert jt is not None
            j1, j2 = jt.rows[0].key, jt.rows[1].key
            jt.rows[0].values["力"] = 10
            jt.rows[0].values["速さ"] = 8
            jt.rows[0].values["移動"] = 4
            jt.rows[1].values["移動"] = 5
            (van_dir / "GameData" / "Job.bin").write_bytes(gb.write_bin(van_job))

            # Workbench active Mod (separate from Mod A / Mod B to verify choosing A/B does NOT switch active Mod!)
            active_mod = t / "active_mod" / "romfs"
            _write_bin_to(active_mod, "Job.bin", van_job)

            mod_a = t / "mod_a" / "romfs"
            ja = copy.deepcopy(van_job)
            ja.table("兵種").rows[0].values["力"] = 14
            ja.table("兵種").rows[0].values["移動"] = 5
            ja.table("兵種").rows[1].values["移動"] = 6
            _write_bin_to(mod_a, "Job.bin", ja)
            (mod_a / "UI" / "a_only.txt").parent.mkdir(parents=True, exist_ok=True)
            (mod_a / "UI" / "a_only.txt").write_bytes(b"ONLY_A")

            mod_b = t / "mod_b" / "romfs"
            jb = copy.deepcopy(van_job)
            jb.table("兵種").rows[0].values["速さ"] = 12
            jb.table("兵種").rows[0].values["移動"] = 6
            jb.table("兵種").rows[1].values["移動"] = 7
            _write_bin_to(mod_b, "Job.bin", jb)
            (mod_b / "UI" / "b_only.txt").parent.mkdir(parents=True, exist_ok=True)
            (mod_b / "UI" / "b_only.txt").write_bytes(b"ONLY_B")

            try:
                app = mv.ModViewerApp(vanilla_dir=van_dir, mod_dir=active_mod, initial_mode="job_edit")
            except tk.TclError as exc:
                self.skipTest(f"Tk display unavailable: {exc}")

            try:
                app.withdraw()
                app.update_idletasks()

                # Make an unsaved edit in Job editor (must remain untouched throughout merge workflow!)
                assert app._job_editor is not None and app._job_editor.session is not None
                app._job_editor.session.update_job_fields(j1, {"力": 99})
                self.assertTrue(app._job_editor.has_unsaved_changes())

                # Navigate to "merge" (next to "diff")
                self.assertIn("merge", app._nav_buttons)
                app._select_mode("merge")
                app.update_idletasks()
                frame = app._merge_frame
                assert frame is not None

                # Default Mod A filled with active Mod; unsaved reminder banner visible
                self.assertEqual(frame._mod_a_dir, active_mod)
                self.assertTrue(bool(frame._unsaved_banner.winfo_manager()))
                orig_active_mod_dir = app.mod_dir

                # Pick Mod A & Mod B via mocked dialogs -> must NOT switch workbench active Mod
                with (
                    mock.patch("mod_merge_ui.filedialog.askdirectory", side_effect=[str(t / "mod_a"), str(t / "mod_b")]),
                    mock.patch("mod_merge_ui.messagebox.showerror", side_effect=self._fail_unexpected_modal("showerror")),
                ):
                    frame._pick_mod_a()
                    frame._pick_mod_b()
                self.assertEqual(app.mod_dir, orig_active_mod_dir)

                # Run background analysis
                with mock.patch("mod_merge_ui.messagebox.showerror", side_effect=self._fail_unexpected_modal("showerror")):
                    self.assertTrue(frame.start_analysis())
                    self._wait_idle(app, frame)

                assert frame._plan is not None
                self.assertEqual(frame._plan.conflict_count, 2)
                self.assertEqual(str(frame._export_btn.cget("state")), "disabled")

                # Filter to only conflicts + keyword matching ONLY j1 -> j2 is hidden!
                cid1 = mm.make_conflict_id("GameData/Job.bin", "兵種", "", f"key:{j1}", "移動")
                cid2 = mm.make_conflict_id("GameData/Job.bin", "兵種", "", f"key:{j2}", "移動")
                frame._only_conflicts_var.set(True)
                frame._keyword_var.set(j1)
                frame._refresh_item_tree()
                self.assertEqual(list(frame.item_tree.get_children()), [cid1])

                # Batch-select ONLY cid1 and choose B -> cid2 must remain untouched & hidden unresolved conflict keeps export disabled!
                frame.item_tree.selection_set((cid1,))
                frame._on_item_select()
                self.assertEqual(frame.apply_choice_to_selection(mm.CHOICE_B), 1)
                self.assertEqual(frame._choices.get(cid1), mm.CHOICE_B)
                self.assertNotIn(cid2, frame._choices)
                self.assertEqual(str(frame._export_btn.cget("state")), "disabled")

                # Clear filter -> cid1 choice preserved!
                frame._keyword_var.set("")
                frame._only_conflicts_var.set(False)
                frame._refresh_item_tree()
                self.assertEqual(frame._choices.get(cid1), mm.CHOICE_B)

                # Resolve cid2 with A -> export button becomes enabled!
                frame.item_tree.selection_set((cid2,))
                frame._on_item_select()
                self.assertEqual(frame.apply_choice_to_selection(mm.CHOICE_A), 1)
                self.assertEqual(str(frame._export_btn.cget("state")), "normal")

                # Undo choice on cid2 -> export button disables again, cid1 stays chosen!
                frame.item_tree.selection_set((cid2,))
                frame._on_item_select()
                self.assertEqual(frame.clear_choice_on_selection(), 1)
                self.assertNotIn(cid2, frame._choices)
                self.assertEqual(frame._choices.get(cid1), mm.CHOICE_B)
                self.assertEqual(str(frame._export_btn.cget("state")), "disabled")
                # Re-select A on cid2
                frame.item_tree.selection_set((cid2,))
                frame._on_item_select()
                self.assertEqual(frame.apply_choice_to_selection(mm.CHOICE_A), 1)
                self.assertEqual(str(frame._export_btn.cget("state")), "normal")

                # Cancel export on confirm box -> choices preserved & target remains empty
                out_dir = t / "gui_out"
                out_dir.mkdir()
                with (
                    mock.patch("mod_merge_ui.filedialog.askdirectory", return_value=str(out_dir)),
                    mock.patch("mod_merge_ui.messagebox.askokcancel", return_value=False),
                    mock.patch("mod_merge_ui.messagebox.showerror", side_effect=self._fail_unexpected_modal("showerror")),
                    mock.patch("mod_merge_ui.messagebox.showinfo", side_effect=self._fail_unexpected_modal("showinfo")),
                ):
                    self.assertFalse(frame.export_merged_romfs())
                self.assertEqual(frame._choices, {cid1: mm.CHOICE_B, cid2: mm.CHOICE_A})
                self.assertEqual(list(out_dir.iterdir()), [])

                # Confirm export -> writes romfs/, readback matches (14, 12, 6) and j2=6 + unique assets
                infos: list[tuple[str, str]] = []
                with (
                    mock.patch("mod_merge_ui.filedialog.askdirectory", return_value=str(out_dir)),
                    mock.patch("mod_merge_ui.messagebox.askokcancel", return_value=True),
                    mock.patch("mod_merge_ui.messagebox.showinfo", side_effect=lambda title, msg, **_kw: infos.append((title, msg))),
                    mock.patch("mod_merge_ui.messagebox.showerror", side_effect=self._fail_unexpected_modal("showerror")),
                ):
                    self.assertTrue(frame.export_merged_romfs())
                    self._wait_idle(app, frame)
                self.assertEqual(len(infos), 1)
                self.assertIn(str(out_dir / "romfs"), infos[0][1])

                rb = gb.read_bin(out_dir / "romfs" / "GameData" / "Job.bin")
                self.assertEqual((rb.table("兵種").rows[0].values["力"], rb.table("兵種").rows[0].values["速さ"], rb.table("兵種").rows[0].values["移動"]), (14, 12, 6))
                self.assertEqual(rb.table("兵種").rows[1].values["移動"], 6)
                self.assertTrue((out_dir / "romfs" / "UI" / "a_only.txt").is_file())
                self.assertTrue((out_dir / "romfs" / "UI" / "b_only.txt").is_file())

                # Workbench unsaved Job edit is still intact (not overwritten or saved!)
                self.assertTrue(app._job_editor.has_unsaved_changes())
                self.assertEqual(app._job_editor.session.find_job_row(j1).values["力"], 99)

                # Switch vanilla baseline (confirming discard of job editor unsaved edit) -> clears old merge plan & choices
                van_dir2 = _make_custom_vanilla(t / "vanilla2")
                with mock.patch("mod_viewer.messagebox.askyesno", return_value=True):
                    self.assertTrue(app.set_vanilla_dir(van_dir2))
                self.assertIsNone(frame._plan)
                self.assertEqual(frame._choices, {})
                self.assertEqual(str(frame._export_btn.cget("state")), "disabled")

                # Close window cleanly via _on_close()
                with mock.patch("mod_viewer.messagebox.askyesno", side_effect=self._fail_unexpected_modal("askyesno")):
                    app._on_close()
                destroyed = False
                try:
                    destroyed = not bool(app.winfo_exists())
                except tk.TclError:
                    destroyed = True
                self.assertTrue(destroyed)
            finally:
                try:
                    if app.winfo_exists():
                        app.destroy()
                except tk.TclError:
                    pass

    def test_gui_review_p3_background_export_survives_tab_switch_and_delivers_deferred_notice(self) -> None:
        """P3 #6 & R2 P2: Background export survives tab switch, blocks switching active Mod mid-export, and allows switching after finish."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            van_dir = _make_custom_vanilla(t / "vanilla")
            van_job = gb.read_bin(van_dir / "GameData" / "Job.bin")
            jid = next(r.key for r in van_job.table("兵種").rows if r.key)
            base_mov = int(next(r for r in van_job.table("兵種").rows if r.key == jid).values["移動"])

            mod_a = t / "a" / "romfs"
            ja = copy.deepcopy(van_job)
            next(r for r in ja.table("兵種").rows if r.key == jid).values["移動"] = base_mov + 1
            _write_bin_to(mod_a, "Job.bin", ja)

            mod_b = t / "b" / "romfs"
            jb = copy.deepcopy(van_job)
            next(r for r in jb.table("兵種").rows if r.key == jid).values["移動"] = base_mov + 2
            _write_bin_to(mod_b, "Job.bin", jb)

            mod_c = t / "c" / "romfs"
            _write_bin_to(mod_c, "Job.bin", van_job)

            try:
                app = mv.ModViewerApp(vanilla_dir=van_dir, mod_dir=mod_a, initial_mode="merge")
            except tk.TclError as exc:
                self.skipTest(f"Tk display unavailable: {exc}")

            try:
                app.withdraw()
                app.update_idletasks()
                frame = app._merge_frame
                assert frame is not None
                # Keep Mod A as default active Mod (_mod_a_user_overridden == False), choose Mod B separately
                self.assertEqual(frame._mod_a_dir, mod_a)
                frame.set_mod_b(t / "b")
                with mock.patch("mod_merge_ui.messagebox.showerror", side_effect=self._fail_unexpected_modal("showerror")):
                    self.assertTrue(frame.start_analysis())
                    self._wait_idle(app, frame)

                cid = mm.make_conflict_id("GameData/Job.bin", "兵種", "", f"key:{jid}", "移動")
                frame.item_tree.selection_set((cid,))
                frame._on_item_select()
                self.assertEqual(frame.apply_choice_to_selection(mm.CHOICE_B), 1)

                out_dir = t / "tab_out"
                out_dir.mkdir()
                entered = threading.Event()
                release = threading.Event()
                orig_export = mm.export_merge

                def _gated_export(*args, **kwargs):
                    entered.set()
                    release.wait(timeout=10.0)
                    return orig_export(*args, **kwargs)

                infos: list[tuple[str, str]] = []
                with (
                    mock.patch("mod_merge.export_merge", side_effect=_gated_export),
                    mock.patch("mod_merge_ui.filedialog.askdirectory", return_value=str(out_dir)),
                    mock.patch("mod_merge_ui.messagebox.askokcancel", return_value=True),
                    mock.patch("tkinter.messagebox.showinfo", side_effect=lambda title, msg, **_kw: infos.append((title, msg))),
                    mock.patch("tkinter.messagebox.showerror", side_effect=self._fail_unexpected_modal("showerror")),
                ):
                    self.assertTrue(frame.export_merged_romfs())
                    self.assertTrue(entered.wait(timeout=5.0))

                    # R2 P2: Switching workbench active Mod mid-export must be blocked and keep Mod A, plan & choices intact
                    self.assertFalse(app.set_mod_dir(mod_c))
                    self.assertEqual(len(infos), 1)
                    self.assertIn("导出", infos[0][1])
                    self.assertEqual(frame._mod_a_dir, mod_a)
                    self.assertIsNotNone(frame._plan)
                    self.assertEqual(frame._choices.get(cid), mm.CHOICE_B)
                    infos.clear()

                    # Switch away from merge tab while export is running
                    app._select_mode("browse")
                    self._pump_tk(app)
                    self.assertTrue(frame.is_exporting())

                    # Return while export still running: button stays disabled, duplicate export rejected
                    app._select_mode("merge")
                    self._pump_tk(app)
                    self.assertTrue(frame.is_exporting())
                    self.assertEqual(str(frame._export_btn.cget("state")), "disabled")
                    self.assertFalse(frame.export_merged_romfs())

                    # Switch away again and let export finish while hidden
                    app._select_mode("browse")
                    self._pump_tk(app)
                    release.set()
                    self._wait_idle(app, frame)
                    self.assertFalse(frame.is_exporting())
                    self.assertEqual(infos, [])  # deferred while hidden
                    self.assertIsNotNone(frame._pending_export_notice)

                    # Return to merge tab -> deferred completion dialog shown cleanly
                    app._select_mode("merge")
                    self._pump_tk(app)
                    self.assertEqual(len(infos), 1)
                    self.assertIn(str(out_dir / "romfs"), infos[0][1])
                    self.assertIsNone(frame._pending_export_notice)

                    # After export finishes, switching workbench Mod to Mod C succeeds and clears old plan & choices
                    self.assertTrue(app.set_mod_dir(mod_c))
                    self.assertEqual(frame._mod_a_dir, mod_c)
                    self.assertIsNone(frame._plan)
                    self.assertEqual(frame._choices, {})
            finally:
                try:
                    if app.winfo_exists():
                        app.destroy()
                except tk.TclError:
                    pass


if __name__ == "__main__":
    unittest.main()
