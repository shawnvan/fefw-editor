"""test_mod_merge_bin_structure.py - Comprehensive Phase 3D BIN structural conflict acceptance tests.

Covers GOAL_MOD_MERGE_BIN_STRUCTURE.md Section 1 & Section 5:
1. Main acceptance example (`Item.bin::アイテム` `IID_Phase3D`): counts, 3 exports, full readback,
   A/B swap invariance, pure conflict BASE omission (`reverted_paths`), input digest invariance,
   unresolved/invalid/unknown choice rejection.
2. Row & order rules: same-key same-value dedup, different-key same-gap A/B-independent order,
   different insertion anchors (head vs tail), missing-file vanilla inheritance, both-delete,
   delete-vs-modify both directions & all 3 choices, unreferenced deletion without index shift,
   IID/JID/SID/arrays/effective metadata diffs, coexistence with field conflicts, unresolvable order blocker.
3. Support Effect (`Job.bin::支援効果`) groups: clone-clash 3 choices + BASE omit, delete-vs-modify,
   3-way existing group stage-by-stage merge preservation, same-name same-value dedup,
   duplicate group name, invalid stage count, and empty placeholder `無し` protection.
4. Person + Reliance coordination: valid PID structural conflicts + BASE recovery, serial slot
   collision with another new PID (abandoned PID never occupies slot or triggers remap), coexistence
   with valid Reliance matrix expansion, coupled matrix RID blocker, real 32-bit FNV-1 hash collision,
   invalid matrix dimension blocker.
5. Reference integrity & re-selection: real `IID_鉄の剣` delete-vs-mod catching `ヴァンダル商会`,
   `良質な武具箱`, and vanilla `Person.bin` initial item; isolated fixtures for shop/lottery/forge/repair/
   job-equip/job-ref/person-item/skill/support-group/dispos; abandoned new IID/group failure &
   re-select or same-batch unlink recovery; pre-existing invalid reference tolerance; unreadable
   reverse-ref dependency failure; post-analysis dependency drift.
6. Failure protection: duplicate keys, anonymous ambiguity, Growth dup, missing table, Data.bin,
   resource clash, non-scoped table with IID_-like keys; 5 simulated staged readback tamperings
   (untouched field, chosen record, resurrected deletion, tampered support stage, omitted file residue);
   source drift, target overlap, cancellation & clean retry; decision accounting; legacy adapters unchanged.
7. GUI & mixed batch: real `ModMergeFrame` with whole-row + whole-group + field + MSBT + terrain +
   face + resource; detail/full-value dialog, search, filter, counts, batch-on-selection-only, undo,
   hidden conflict export block, reference error preserving choices for re-select & retry, workbench
   drafts untouched.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
import threading
import time
import unittest
from unittest import mock

import gamedata_bin as gb
import job_config as jc
import map_config as mc
import merge_adapters as ma
import mod_merge as mm
import mod_merge_bin_structure as mmbs
import mod_merge_face as mmf
import mod_merge_msbt as mmm
import mod_merge_terrain as mmt
import mod_session_base as msb
import msbt

ROOT = Path(__file__).resolve().parent
VAN_GD = ROOT / "GameData"

# Real low-32-bit FNV-1 colliding PID pair (0x5ef46241)
COLLIDING_PID_1 = "PID_a1dd9267e7"
COLLIDING_PID_2 = "PID_c9591e48b0"


def _has_core_fixtures() -> bool:
    return all(
        (VAN_GD / name).is_file()
        for name in ("Item.bin", "Job.bin", "Skill.bin", "Person.bin", "Reliance.bin")
    )


def _write_bin_to(mod_root: Path, rel_gd: str, bf: gb.BinFile) -> Path:
    dest = mod_root / "GameData" / rel_gd
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(gb.write_bin(bf))
    return dest


def _snapshot_dir_digests(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not root.is_dir():
        return out
    for p in sorted(root.rglob("*")):
        if p.is_file():
            out[p.relative_to(root).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def _make_custom_vanilla(dst: Path, bin_names: tuple[str, ...]) -> Path:
    gd = dst / "GameData"
    gd.mkdir(parents=True, exist_ok=True)
    for rel in bin_names:
        src = VAN_GD / rel
        if src.is_file():
            target = gd / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, target)
    return dst


def _clone_flat_row(tbl: gb.Table, src_key: str, new_key: str, *, idx: int, excel_row: int) -> gb.Row:
    src = next(r for r in tbl.rows if r.key == src_key)
    row = copy.deepcopy(src)
    row.key = new_key
    row.idx = idx
    row.excel_row = excel_row
    return row


def _first_dispos_rel() -> str | None:
    d_dir = VAN_GD / "Dispos"
    if not d_dir.is_dir():
        return None
    for p in sorted(d_dir.rglob("*.bin")):
        return f"Dispos/{p.relative_to(d_dir).as_posix()}"
    return None


@unittest.skipUnless(_has_core_fixtures(), "Local GameData/*.bin vanilla fixtures required")
class BinStructureHeadlessTests(unittest.TestCase):
    """Headless acceptance tests covering GOAL Sections 1, 3, 4 & 5."""

    def test_01_section1_main_acceptance_case_item_phase3d(self) -> None:
        """Section 1 & 5.1: Main case counts, 3 exports, full readback, swap, pure BASE omit, digest invariance."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            mod_a = t / "mod_a" / "romfs"
            mod_b = t / "mod_b" / "romfs"

            van_item = gb.read_bin(VAN_GD / "Item.bin")
            van_tbl = van_item.table("アイテム")
            assert van_tbl is not None
            self.assertEqual(len(van_tbl.rows), 1356)
            max_er = max(r.excel_row for r in van_tbl.rows)

            fa = copy.deepcopy(van_item)
            fb = copy.deepcopy(van_item)
            ta = fa.table("アイテム")
            tb = fb.table("アイテム")
            assert ta is not None and tb is not None

            # Mod A: Iron Sword 威力 9 -> 10, append IID_Phase3D (威力 14, 耐久 30)
            next(r for r in ta.rows if r.key == "IID_鉄の剣").values["威力"] = 10
            ra = _clone_flat_row(van_tbl, "IID_鉄の剣", "IID_Phase3D", idx=len(van_tbl.rows), excel_row=max_er + 1)
            ra.values["威力"] = 14
            ra.values["耐久"] = 30
            ta.rows.append(ra)
            _write_bin_to(mod_a, "Item.bin", fa)

            # Mod B: Silver Sword 耐久 20 -> 25, append IID_Phase3D (威力 18, 耐久 15)
            next(r for r in tb.rows if r.key == "IID_銀の剣").values["耐久"] = 25
            rb = _clone_flat_row(van_tbl, "IID_鉄の剣", "IID_Phase3D", idx=len(van_tbl.rows), excel_row=max_er + 1)
            rb.values["威力"] = 18
            rb.values["耐久"] = 15
            tb.rows.append(rb)
            _write_bin_to(mod_b, "Item.bin", fb)

            dig_a_before = _snapshot_dir_digests(mod_a)
            dig_b_before = _snapshot_dir_digests(mod_b)

            plan = mm.analyze_merge(ROOT, mod_a, mod_b)
            self.assertEqual(plan.auto_count, 2)
            self.assertEqual(plan.conflict_count, 1)
            self.assertEqual(plan.blocker_count, 0)

            phase3d_items = [it for it in plan.items if it.row_key == "IID_Phase3D"]
            self.assertEqual(len(phase3d_items), 1)
            citem = phase3d_items[0]
            self.assertEqual(citem.kind, "conflict")
            self.assertEqual(citem.field_display, "整条记录")
            self.assertTrue(citem.base_absent)
            self.assertIsNotNone(citem.struct_meta)
            cid = citem.conflict_id
            assert cid is not None
            self.assertTrue(mmbs.is_struct_conflict_id(cid))

            # Unresolved, invalid, unknown, and cleared choices cannot export
            out_fail = t / "out_fail"
            out_fail.mkdir()
            with self.assertRaises(mm.MergeConflictUnresolvedError):
                mm.export_merge(plan, {}, out_fail)
            with self.assertRaises(mm.MergeConflictUnresolvedError):
                mm.export_merge(plan, {cid: "INVALID"}, out_fail)
            with self.assertRaises(mm.MergeConflictUnresolvedError):
                mm.export_merge(plan, {cid: mm.CHOICE_A, "unknown_cid": mm.CHOICE_A}, out_fail)
            self.assertEqual(list(out_fail.iterdir()), [])

            def _verify_untouched_rows_and_other_tables(rb_bf: gb.BinFile) -> None:
                rb_tbl = rb_bf.table("アイテム")
                assert rb_tbl is not None
                rb_by_k = {r.key: r for r in rb_tbl.rows}
                for vr in van_tbl.rows:
                    if vr.key in ("IID_鉄の剣", "IID_銀の剣"):
                        continue
                    self.assertIn(vr.key, rb_by_k)
                    self.assertTrue(
                        mmbs.row_equal_exact(vr, rb_by_k[vr.key], van_tbl.fields, is_grouped=False),
                        f"Unmodified vanilla row {vr.key} altered",
                    )
                for other_t in van_item.tables:
                    if other_t.name == "アイテム":
                        continue
                    rt = rb_bf.table(other_t.name)
                    self.assertIsNotNone(rt)
                    assert rt is not None
                    self.assertEqual(mmbs.table_schema_exact_sig(other_t), mmbs.table_schema_exact_sig(rt))
                    if other_t.kind == 1:
                        self.assertEqual(len(other_t.rows), len(rt.rows))
                        for vr, rr in zip(other_t.rows, rt.rows):
                            self.assertTrue(mmbs.row_equal_exact(vr, rr, other_t.fields, is_grouped=False))
                    else:
                        self.assertEqual(len(other_t.groups), len(rt.groups))
                        for vg, rg in zip(other_t.groups, rt.groups):
                            self.assertTrue(mmbs.group_equal_exact(vg, rg, other_t.fields))

            # Export 1: First choose B
            out_b = t / "out_b"
            out_b.mkdir()
            res_b = mm.export_merge(plan, {cid: mm.CHOICE_B}, out_b)
            self.assertEqual(res_b["written_count"], 1)
            rb_b = gb.read_bin(out_b / "romfs" / "GameData" / "Item.bin")
            tbl_b = rb_b.table("アイテム")
            assert tbl_b is not None
            self.assertEqual(len(tbl_b.rows), 1357)
            self.assertEqual(next(r for r in tbl_b.rows if r.key == "IID_鉄の剣").values["威力"], 10)
            self.assertEqual(next(r for r in tbl_b.rows if r.key == "IID_鉄の剣").values["耐久"], 20)
            self.assertEqual(next(r for r in tbl_b.rows if r.key == "IID_銀の剣").values["威力"], 18)
            self.assertEqual(next(r for r in tbl_b.rows if r.key == "IID_銀の剣").values["耐久"], 25)
            p3d_b = next(r for r in tbl_b.rows if r.key == "IID_Phase3D")
            self.assertTrue(mmbs.row_equal_exact(p3d_b, rb, van_tbl.fields, is_grouped=False))
            self.assertEqual(p3d_b.idx, 1356)
            _verify_untouched_rows_and_other_tables(rb_b)

            # Export 2: Reuse same plan, switch to BASE
            out_base = t / "out_base"
            out_base.mkdir()
            res_base = mm.export_merge(plan, {cid: mm.CHOICE_BASE}, out_base)
            self.assertEqual(res_base["written_count"], 1)
            rb_base = gb.read_bin(out_base / "romfs" / "GameData" / "Item.bin")
            tbl_base = rb_base.table("アイテム")
            assert tbl_base is not None
            self.assertEqual(len(tbl_base.rows), 1356)
            self.assertFalse(any(r.key == "IID_Phase3D" for r in tbl_base.rows))
            self.assertEqual(next(r for r in tbl_base.rows if r.key == "IID_鉄の剣").values["威力"], 10)
            self.assertEqual(next(r for r in tbl_base.rows if r.key == "IID_銀の剣").values["耐久"], 25)
            _verify_untouched_rows_and_other_tables(rb_base)

            # Export 3: Reuse same plan, switch to A
            out_a = t / "out_a"
            out_a.mkdir()
            res_a = mm.export_merge(plan, {cid: mm.CHOICE_A}, out_a)
            self.assertEqual(res_a["written_count"], 1)
            rb_a = gb.read_bin(out_a / "romfs" / "GameData" / "Item.bin")
            tbl_a = rb_a.table("アイテム")
            assert tbl_a is not None
            self.assertEqual(len(tbl_a.rows), 1357)
            p3d_a = next(r for r in tbl_a.rows if r.key == "IID_Phase3D")
            self.assertTrue(mmbs.row_equal_exact(p3d_a, ra, van_tbl.fields, is_grouped=False))
            self.assertEqual(p3d_a.idx, 1356)
            _verify_untouched_rows_and_other_tables(rb_a)

            # Swap A/B & swap choices -> identical conflict ID and semantically identical outputs
            plan_swap = mm.analyze_merge(ROOT, mod_b, mod_a)
            self.assertEqual((plan_swap.auto_count, plan_swap.conflict_count, plan_swap.blocker_count), (2, 1, 0))
            self.assertIn(cid, plan_swap.conflicts)
            out_swap = t / "out_swap"
            out_swap.mkdir()
            mm.export_merge(plan_swap, {cid: mm.CHOICE_A}, out_swap)
            rb_swap = gb.read_bin(out_swap / "romfs" / "GameData" / "Item.bin")
            self.assertTrue(mmbs.bins_structurally_equal_exact(rb_b, rb_swap))

            # Pure add conflict with BASE -> omit entire file & record in reverted_paths
            pure_a = t / "pure_a" / "romfs"
            pure_b = t / "pure_b" / "romfs"
            pfa = copy.deepcopy(van_item)
            pfb = copy.deepcopy(van_item)
            pfa.table("アイテム").rows.append(copy.deepcopy(ra))
            pfb.table("アイテム").rows.append(copy.deepcopy(rb))
            _write_bin_to(pure_a, "Item.bin", pfa)
            _write_bin_to(pure_b, "Item.bin", pfb)
            plan_pure = mm.analyze_merge(ROOT, pure_a, pure_b)
            self.assertEqual((plan_pure.auto_count, plan_pure.conflict_count, plan_pure.blocker_count), (0, 1, 0))
            out_pure = t / "out_pure"
            out_pure.mkdir()
            res_pure = mm.export_merge(plan_pure, {cid: mm.CHOICE_BASE}, out_pure)
            self.assertEqual(res_pure["written_count"], 0)
            self.assertIn("GameData/Item.bin", res_pure["reverted_paths"])
            self.assertFalse((out_pure / "romfs" / "GameData" / "Item.bin").exists())

            # Source Mod A / B digests untouched
            self.assertEqual(_snapshot_dir_digests(mod_a), dig_a_before)
            self.assertEqual(_snapshot_dir_digests(mod_b), dig_b_before)

    def test_02_rows_order_anchors_metadata_arrays_and_coexistence(self) -> None:
        """Section 5.2: dedup, shared-gap swap-invariant order, different anchors, missing file, del-vs-mod, JID/SID/arrays/meta."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            # Custom vanilla with an unreferenced Item, Job, and Skill row so deletion is legally allowed
            van_dir = _make_custom_vanilla(t / "van", ("Item.bin", "Job.bin", "Skill.bin"))
            v_item = gb.read_bin(van_dir / "GameData" / "Item.bin")
            v_it_tbl = v_item.table("アイテム")
            assert v_it_tbl is not None
            max_er = max(r.excel_row for r in v_it_tbl.rows)
            unre_item = _clone_flat_row(v_it_tbl, "IID_鉄の剣", "IID_UNREF_BASE", idx=len(v_it_tbl.rows), excel_row=max_er + 1)
            unre_item.values["錬成先"] = ""
            unre_item.values["錬成素材"] = ""
            unre_item.values["修理素材"] = ""
            unre_item.values["変換先"] = ""
            # Insert unreferenced item in the MIDDLE (index 10) to verify adjacent rows don't shift wrong!
            anchor_before = v_it_tbl.rows[9].key
            anchor_after = v_it_tbl.rows[10].key
            v_it_tbl.rows.insert(10, unre_item)
            for idx, r in enumerate(v_it_tbl.rows):
                r.idx = idx
            (van_dir / "GameData" / "Item.bin").write_bytes(gb.write_bin(v_item))

            # 1) Same-key same-value dedup + different-key same-gap order (swap-invariant!) +
            #    different anchor (head vs tail) + metadata-only diff + array-order diff + field conflict coexistence
            mod_a = t / "r_a" / "romfs"
            mod_b = t / "r_b" / "romfs"
            ia = copy.deepcopy(v_item)
            ib = copy.deepcopy(v_item)
            ta = ia.table("アイテム")
            tb = ib.table("アイテム")
            assert ta is not None and tb is not None

            # Ordinary field conflict on existing row IID_鉄の剣.威力
            next(r for r in ta.rows if r.key == "IID_鉄の剣").values["威力"] = 11
            next(r for r in tb.rows if r.key == "IID_鉄の剣").values["威力"] = 12

            # Same-key same-value add at tail (auto dedup!)
            same_r = _clone_flat_row(v_it_tbl, "IID_鉄の剣", "IID_SAME_DEDUP", idx=0, excel_row=max_er + 10)
            same_r.values["威力"] = 22
            ta.rows.append(copy.deepcopy(same_r))
            tb.rows.append(copy.deepcopy(same_r))

            # Different keys in same tail gap -> must be A/B-naming-independent (sorted by raw key!)
            only_a_r = _clone_flat_row(v_it_tbl, "IID_鉄の剣", "IID_GAP_ZETA", idx=0, excel_row=max_er + 11)
            only_b_r = _clone_flat_row(v_it_tbl, "IID_鉄の剣", "IID_GAP_ALPHA", idx=0, excel_row=max_er + 12)
            ta.rows.append(only_a_r)
            tb.rows.append(only_b_r)

            # Different insertion anchors for same-key diff-add: A inserts at HEAD (idx 0), B appends at TAIL
            anch_a = _clone_flat_row(v_it_tbl, "IID_鉄の剣", "IID_ANCHOR_DIFF", idx=0, excel_row=max_er + 13)
            anch_a.values["威力"] = 31
            anch_b = _clone_flat_row(v_it_tbl, "IID_鉄の剣", "IID_ANCHOR_DIFF", idx=0, excel_row=max_er + 13)
            anch_b.values["威力"] = 32
            ta.rows.insert(0, anch_a)
            tb.rows.append(anch_b)

            # Metadata-only diff (sub_flag & extra_q3 & in_sheet_tbl differ, all values identical!)
            meta_a = _clone_flat_row(v_it_tbl, "IID_鉄の剣", "IID_META_ONLY", idx=0, excel_row=max_er + 14)
            meta_a.sub_flag = 3
            meta_a.extra_q3 = 99
            meta_a.in_sheet_tbl = False
            meta_b = _clone_flat_row(v_it_tbl, "IID_鉄の剣", "IID_META_ONLY", idx=0, excel_row=max_er + 14)
            meta_b.sub_flag = 0
            meta_b.extra_q3 = 0
            meta_b.in_sheet_tbl = True
            ta.rows.append(meta_a)
            tb.rows.append(meta_b)

            # Array-order-only diff on Job.bin/兵種 + Skill.bin/スキル (valid SIDs)
            v_job = gb.read_bin(van_dir / "GameData" / "Job.bin")
            v_skill = gb.read_bin(van_dir / "GameData" / "Skill.bin")
            valid_sids = [r.key for r in v_skill.table("スキル").rows if r.key and r.key != "SID_無し"][:2]
            ja, jb = copy.deepcopy(v_job), copy.deepcopy(v_job)
            j_er = max(r.excel_row for r in v_job.table("兵種").rows)
            ja_r = _clone_flat_row(v_job.table("兵種"), "JID_闘士", "JID_ARR_DIFF", idx=0, excel_row=j_er + 1)
            jb_r = _clone_flat_row(v_job.table("兵種"), "JID_闘士", "JID_ARR_DIFF", idx=0, excel_row=j_er + 1)
            ja_r.values["所持スキル"] = [valid_sids[0], valid_sids[1]]
            jb_r.values["所持スキル"] = [valid_sids[1], valid_sids[0]]
            ja.table("兵種").rows.append(ja_r)
            jb.table("兵種").rows.append(jb_r)

            # Skill.bin: only Mod A provides Skill.bin (Mod B missing file -> inherits vanilla, NOT delete!)
            sa = copy.deepcopy(v_skill)
            s_er = max(r.excel_row for r in v_skill.table("スキル").rows)
            sa_r = _clone_flat_row(v_skill.table("スキル"), valid_sids[0], "SID_ONLY_A_NEW", idx=len(v_skill.table("スキル").rows), excel_row=s_er + 1)
            sa.table("スキル").rows.append(sa_r)

            _write_bin_to(mod_a, "Item.bin", ia)
            _write_bin_to(mod_b, "Item.bin", ib)
            _write_bin_to(mod_a, "Job.bin", ja)
            _write_bin_to(mod_b, "Job.bin", jb)
            _write_bin_to(mod_a, "Skill.bin", sa)

            plan = mm.analyze_merge(van_dir, mod_a, mod_b)
            self.assertEqual(plan.blocker_count, 0)

            cid_field = mm.make_conflict_id("GameData/Item.bin", "アイテム", "", "key:IID_鉄の剣", "威力")
            cid_anch = mmbs.make_struct_conflict_id("GameData/Item.bin", "アイテム", "", "row", "IID_ANCHOR_DIFF")
            cid_meta = mmbs.make_struct_conflict_id("GameData/Item.bin", "アイテム", "", "row", "IID_META_ONLY")
            cid_jarr = mmbs.make_struct_conflict_id("GameData/Job.bin", "兵種", "", "row", "JID_ARR_DIFF")
            self.assertEqual(set(plan.conflicts.keys()), {cid_field, cid_anch, cid_meta, cid_jarr})
            # Verify metadata-only conflict actually lists metadata diffs
            meta_diffs = [d["field"] for d in plan.conflicts[cid_meta].struct_meta["diff_fields"]]
            self.assertIn("sub_flag", meta_diffs)
            self.assertIn("extra_q3", meta_diffs)
            self.assertIn("in_sheet_tbl", meta_diffs)

            # Export picking A for anchor (HEAD!), A for meta (sub_flag=3, extra_q3=99, in_sheet_tbl=False), B for field & JID array
            out1 = t / "out1"
            out1.mkdir()
            mm.export_merge(
                plan,
                {cid_field: mm.CHOICE_B, cid_anch: mm.CHOICE_A, cid_meta: mm.CHOICE_A, cid_jarr: mm.CHOICE_B},
                out1,
            )
            rb_it1 = gb.read_bin(out1 / "romfs" / "GameData" / "Item.bin").table("アイテム")
            assert rb_it1 is not None
            keys1 = [r.key for r in rb_it1.rows]
            self.assertEqual(keys1[0], "IID_ANCHOR_DIFF")  # placed at HEAD per A's anchor!
            self.assertEqual(keys1.count("IID_SAME_DEDUP"), 1)
            self.assertLess(keys1.index("IID_GAP_ALPHA"), keys1.index("IID_GAP_ZETA"))
            m_row1 = next(r for r in rb_it1.rows if r.key == "IID_META_ONLY")
            self.assertEqual((m_row1.sub_flag, m_row1.extra_q3, m_row1.in_sheet_tbl), (3, 99, False))
            self.assertEqual(next(r for r in rb_it1.rows if r.key == "IID_鉄の剣").values["威力"], 12)

            rb_j1 = gb.read_bin(out1 / "romfs" / "GameData" / "Job.bin").table("兵種")
            self.assertEqual(next(r for r in rb_j1.rows if r.key == "JID_ARR_DIFF").values["所持スキル"], [valid_sids[1], valid_sids[0]])
            rb_s1 = gb.read_bin(out1 / "romfs" / "GameData" / "Skill.bin").table("スキル")
            self.assertTrue(any(r.key == "SID_ONLY_A_NEW" for r in rb_s1.rows))
            self.assertEqual(len(rb_s1.rows), len(v_skill.table("スキル").rows) + 1)

            # Export picking B for anchor -> placed at TAIL!
            out2 = t / "out2"
            out2.mkdir()
            mm.export_merge(
                plan,
                {cid_field: mm.CHOICE_A, cid_anch: mm.CHOICE_B, cid_meta: mm.CHOICE_B, cid_jarr: mm.CHOICE_A},
                out2,
            )
            rb_it2 = gb.read_bin(out2 / "romfs" / "GameData" / "Item.bin").table("アイテム")
            assert rb_it2 is not None
            keys2 = [r.key for r in rb_it2.rows]
            self.assertNotEqual(keys2[0], "IID_ANCHOR_DIFF")
            self.assertGreater(keys2.index("IID_ANCHOR_DIFF"), keys2.index(v_it_tbl.rows[-1].key))

            # Swap A/B and verify shared-gap order (`IID_GAP_ALPHA` before `IID_GAP_ZETA`) is identical!
            plan_sw = mm.analyze_merge(van_dir, mod_b, mod_a)
            out_sw = t / "out_sw"
            out_sw.mkdir()
            mm.export_merge(
                plan_sw,
                {cid_field: mm.CHOICE_A, cid_anch: mm.CHOICE_B, cid_meta: mm.CHOICE_B, cid_jarr: mm.CHOICE_A},
                out_sw,
            )
            rb_sw = gb.read_bin(out_sw / "romfs" / "GameData" / "Item.bin").table("アイテム")
            self.assertEqual([r.key for r in rb_sw.rows], keys1)

            # 2) Delete-vs-modify both directions + both-delete on unreferenced middle row IID_UNREF_BASE
            dm_a = t / "dm_a" / "romfs"
            dm_b = t / "dm_b" / "romfs"
            d_ia = copy.deepcopy(v_item)
            d_ib = copy.deepcopy(v_item)
            d_ia.table("アイテム").rows = [r for r in d_ia.table("アイテム").rows if r.key != "IID_UNREF_BASE"]
            next(r for r in d_ib.table("アイテム").rows if r.key == "IID_UNREF_BASE").values["威力"] = 55
            _write_bin_to(dm_a, "Item.bin", d_ia)
            _write_bin_to(dm_b, "Item.bin", d_ib)

            cid_dm = mmbs.make_struct_conflict_id("GameData/Item.bin", "アイテム", "", "row", "IID_UNREF_BASE")
            for direction, ma_p, mb_p, del_choice, mod_choice in (
                ("del_a_mod_b", dm_a, dm_b, mm.CHOICE_A, mm.CHOICE_B),
                ("mod_a_del_b", dm_b, dm_a, mm.CHOICE_B, mm.CHOICE_A),
            ):
                p_dm = mm.analyze_merge(van_dir, ma_p, mb_p)
                self.assertEqual((p_dm.auto_count, p_dm.conflict_count, p_dm.blocker_count), (0, 1, 0))
                self.assertEqual(p_dm.conflicts[cid_dm].struct_meta["conflict_subtype"], direction)

                # Choose delete -> absent, adjacent rows remain consecutive, idx sequential!
                od = t / f"out_{direction}_del"
                od.mkdir()
                mm.export_merge(p_dm, {cid_dm: del_choice}, od)
                rt_d = gb.read_bin(od / "romfs" / "GameData" / "Item.bin").table("アイテム")
                k_d = [r.key for r in rt_d.rows]
                self.assertNotIn("IID_UNREF_BASE", k_d)
                self.assertEqual(k_d.index(anchor_before) + 1, k_d.index(anchor_after))
                self.assertEqual([r.idx for r in rt_d.rows], list(range(len(rt_d.rows))))

                # Choose modified -> present at original position with 威力=55
                om = t / f"out_{direction}_mod"
                om.mkdir()
                mm.export_merge(p_dm, {cid_dm: mod_choice}, om)
                rt_m = gb.read_bin(om / "romfs" / "GameData" / "Item.bin").table("アイテム")
                k_m = [r.key for r in rt_m.rows]
                self.assertEqual(k_m.index("IID_UNREF_BASE"), k_m.index(anchor_before) + 1)
                self.assertEqual(next(r for r in rt_m.rows if r.key == "IID_UNREF_BASE").values["威力"], 55)

                # Choose BASE -> omitted & recorded in reverted_paths
                ob = t / f"out_{direction}_base"
                ob.mkdir()
                res_ob = mm.export_merge(p_dm, {cid_dm: mm.CHOICE_BASE}, ob)
                self.assertEqual(res_ob["written_count"], 0)
                self.assertIn("GameData/Item.bin", res_ob["reverted_paths"])

            # Both sides delete IID_UNREF_BASE -> auto delete once
            bd_a = t / "bd_a" / "romfs"
            bd_b = t / "bd_b" / "romfs"
            _write_bin_to(bd_a, "Item.bin", d_ia)
            _write_bin_to(bd_b, "Item.bin", d_ia)
            p_bd = mm.analyze_merge(van_dir, bd_a, bd_b)
            self.assertEqual((p_bd.auto_count, p_bd.conflict_count, p_bd.blocker_count), (1, 0, 0))
            out_bd = t / "out_bd"
            out_bd.mkdir()
            mm.export_merge(p_bd, {}, out_bd)
            self.assertFalse(any(r.key == "IID_UNREF_BASE" for r in gb.read_bin(out_bd / "romfs" / "GameData" / "Item.bin").table("アイテム").rows))

            # 3) Unresolvable order constraint: same-key identical add at HEAD vs TAIL -> blocked!
            cy_a = t / "cy_a" / "romfs"
            cy_b = t / "cy_b" / "romfs"
            ca_bf, cb_bf = copy.deepcopy(v_item), copy.deepcopy(v_item)
            cy_r = _clone_flat_row(v_it_tbl, "IID_鉄の剣", "IID_CYCLE_SAME", idx=0, excel_row=max_er + 20)
            ca_bf.table("アイテム").rows.insert(0, copy.deepcopy(cy_r))
            cb_bf.table("アイテム").rows.append(copy.deepcopy(cy_r))
            _write_bin_to(cy_a, "Item.bin", ca_bf)
            _write_bin_to(cy_b, "Item.bin", cb_bf)
            p_cy = mm.analyze_merge(van_dir, cy_a, cy_b)
            self.assertGreater(p_cy.blocker_count, 0)
            self.assertTrue(any("顺序约束" in b.reason for b in p_cy.blockers))

    def test_03_support_effect_groups_lifecycle_and_protections(self) -> None:
        """Section 5.3: 支援効果 clone clash, del-vs-mod, 3-way stage merge, dedup, dup-name, bad-stage, 無し protection."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            van_dir = _make_custom_vanilla(t / "van", ("Job.bin", "Item.bin", "Skill.bin", "Person.bin"))
            v_job = gb.read_bin(van_dir / "GameData" / "Job.bin")
            v_st = v_job.table("支援効果")
            assert v_st is not None
            src_engo = next(g for g in v_st.groups if g.name == "援護")

            # Add an unreferenced cloned group to custom vanilla for delete-vs-mod test
            unref_g = copy.deepcopy(src_engo)
            unref_g.name = "旧测试支援"
            for r in unref_g.rows:
                r.key = "旧测试支援"
            v_st.groups.append(unref_g)
            (van_dir / "GameData" / "Job.bin").write_bytes(gb.write_bin(v_job))

            # A. Clone 援護 -> Phase3D支援 (clash) + same-name same-value dedup + 3-way stage merge on existing 援護
            ma_dir = t / "ga" / "romfs"
            mb_dir = t / "gb" / "romfs"
            ja, jb = copy.deepcopy(v_job), copy.deepcopy(v_job)
            sta, stb = ja.table("支援効果"), jb.table("支援効果")
            assert sta is not None and stb is not None

            # Existing 援護 edited in all 3 sides (Lv0 物攻 by A, Lv2 命中 by B, Lv3 回避 conflict)
            next(g for g in sta.groups if g.name == "援護").rows[0].values["物攻"] = 9
            next(g for g in stb.groups if g.name == "援護").rows[2].values["命中"] = 25
            next(g for g in sta.groups if g.name == "援護").rows[3].values["回避"] = 31
            next(g for g in stb.groups if g.name == "援護").rows[3].values["回避"] = 32

            # Same-name same-value new group -> auto dedup once
            dedup_g = copy.deepcopy(src_engo)
            dedup_g.name = "同值新增支援"
            for r in dedup_g.rows:
                r.key = "同值新增支援"
            dedup_g.rows[0].values["物防"] = 4
            sta.groups.append(copy.deepcopy(dedup_g))
            stb.groups.append(copy.deepcopy(dedup_g))

            # Clash new group Phase3D支援: A sets Lv0 物攻=5 & Lv1 命中=11; B sets Lv0 物攻=8 & Lv2 回避=13
            g_a = copy.deepcopy(src_engo)
            g_a.name = "Phase3D支援"
            for r in g_a.rows:
                r.key = "Phase3D支援"
            g_a.rows[0].values["物攻"] = 5
            g_a.rows[1].values["命中"] = 11
            g_b = copy.deepcopy(src_engo)
            g_b.name = "Phase3D支援"
            for r in g_b.rows:
                r.key = "Phase3D支援"
            g_b.rows[0].values["物攻"] = 8
            g_b.rows[2].values["回避"] = 13
            sta.groups.append(g_a)
            stb.groups.append(g_b)

            # Delete vs modify on unreferenced group 旧测试支援 (A deletes, B modifies Lv4 魔攻)
            sta.groups = [g for g in sta.groups if g.name != "旧测试支援"]
            next(g for g in stb.groups if g.name == "旧测试支援").rows[4].values["魔攻"] = 19

            _write_bin_to(ma_dir, "Job.bin", ja)
            _write_bin_to(mb_dir, "Job.bin", jb)

            plan = mm.analyze_merge(van_dir, ma_dir, mb_dir)
            self.assertEqual(plan.blocker_count, 0)

            cid_stage = mm.make_conflict_id("GameData/Job.bin", "支援効果", "援護", "stage:3", "回避")
            cid_newg = mmbs.make_struct_conflict_id("GameData/Job.bin", "支援効果", "Phase3D支援", "group", "Phase3D支援")
            cid_delg = mmbs.make_struct_conflict_id("GameData/Job.bin", "支援効果", "旧测试支援", "group", "旧测试支援")
            self.assertEqual(set(plan.conflicts.keys()), {cid_stage, cid_newg, cid_delg})
            # Existing 援護 did NOT degrade to whole-group conflict (stays stage-level field conflict!)
            self.assertEqual(plan.conflicts[cid_stage].field, "回避")
            self.assertEqual(plan.conflicts[cid_newg].field_display, "整个分组")
            self.assertEqual(plan.conflicts[cid_delg].field_display, "整个分组")

            # Export 1: newg=A, delg=A (delete), stage=B
            out1 = t / "g_out1"
            out1.mkdir()
            mm.export_merge(plan, {cid_stage: mm.CHOICE_B, cid_newg: mm.CHOICE_A, cid_delg: mm.CHOICE_A}, out1)
            st1 = gb.read_bin(out1 / "romfs" / "GameData" / "Job.bin").table("支援効果")
            assert st1 is not None
            self.assertEqual(st1.groups[0].name, "無し")
            self.assertEqual(len(st1.groups[0].rows), 0)
            self.assertEqual([g.name for g in st1.groups].count("同值新增支援"), 1)
            self.assertFalse(any(g.name == "旧测试支援" for g in st1.groups))
            p3d_1 = next(g for g in st1.groups if g.name == "Phase3D支援")
            self.assertTrue(mmbs.group_equal_exact(p3d_1, g_a, st1.fields))
            engo_1 = next(g for g in st1.groups if g.name == "援護")
            self.assertEqual(engo_1.rows[0].values["物攻"], 9)
            self.assertEqual(engo_1.rows[2].values["命中"], 25)
            self.assertEqual(engo_1.rows[3].values["回避"], 32)

            # Export 2: newg=B, delg=B (keep modified), stage=A
            out2 = t / "g_out2"
            out2.mkdir()
            mm.export_merge(plan, {cid_stage: mm.CHOICE_A, cid_newg: mm.CHOICE_B, cid_delg: mm.CHOICE_B}, out2)
            st2 = gb.read_bin(out2 / "romfs" / "GameData" / "Job.bin").table("支援効果")
            p3d_2 = next(g for g in st2.groups if g.name == "Phase3D支援")
            self.assertTrue(mmbs.group_equal_exact(p3d_2, g_b, st2.fields))
            old_2 = next(g for g in st2.groups if g.name == "旧测试支援")
            self.assertEqual(old_2.rows[4].values["魔攻"], 19)

            # Export 3: newg=BASE (dropped), delg=BASE (restored)
            out3 = t / "g_out3"
            out3.mkdir()
            mm.export_merge(plan, {cid_stage: mm.CHOICE_BASE, cid_newg: mm.CHOICE_BASE, cid_delg: mm.CHOICE_BASE}, out3)
            st3 = gb.read_bin(out3 / "romfs" / "GameData" / "Job.bin").table("支援効果")
            self.assertFalse(any(g.name == "Phase3D支援" for g in st3.groups))
            old_3 = next(g for g in st3.groups if g.name == "旧测试支援")
            self.assertTrue(mmbs.group_equal_exact(old_3, unref_g, st3.fields))

            # B. Blockers: duplicate group name, invalid stage count (4 rows), empty placeholder 無し mutated
            for tag, mutator in (
                ("dup_group", lambda st: st.groups.append(copy.deepcopy(st.groups[1]))),
                ("bad_stages", lambda st: st.groups.append(gb.Group("坏阶段", 0, 0, 100, 0, copy.deepcopy(src_engo.rows[:4])))),
                ("empty_mutated", lambda st: st.groups[0].rows.append(copy.deepcopy(src_engo.rows[0]))),
                ("empty_deleted", lambda st: st.groups.pop(0)),
            ):
                ba_d, bb_d = t / f"blk_{tag}_a" / "romfs", t / f"blk_{tag}_b" / "romfs"
                j_bad = copy.deepcopy(v_job)
                mutator(j_bad.table("支援効果"))
                _write_bin_to(ba_d, "Job.bin", j_bad)
                (bb_d / "UI").mkdir(parents=True, exist_ok=True)
                (bb_d / "UI" / "x.txt").write_bytes(b"x")
                p_bad = mm.analyze_merge(van_dir, ba_d, bb_d)
                self.assertEqual(p_bad.files["GameData/Job.bin"].strategy, "blocked", f"{tag} should block")
                self.assertGreater(p_bad.blocker_count, 0, f"{tag} should report blocker")

    def test_04_person_reliance_coordination_serials_hashes_and_blockers(self) -> None:
        """Section 5.4: Person PID conflicts, abandoned PID never steals serial, Reliance coexistence, hash & matrix blockers."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            van_dir = _make_custom_vanilla(t / "van", ("Person.bin", "Reliance.bin", "Job.bin", "Item.bin", "Skill.bin"))
            vp = gb.read_bin(van_dir / "GameData" / "Person.bin")
            vr = gb.read_bin(van_dir / "GameData" / "Reliance.bin")
            pt_v = vp.table("個人")
            assert pt_v is not None
            max_er = max(r.excel_row for r in pt_v.rows)

            # Add an unreferenced vanilla PID for delete-vs-mod testing
            unref_p = _clone_flat_row(pt_v, "PID_カイ", "PID_UNREF_BASE", idx=len(pt_v.rows), excel_row=max_er + 1)
            unref_p.values["通し番号"] = 0
            unref_p.values["支援関係"] = "RID_無し"
            pt_v.rows.append(unref_p)
            (van_dir / "GameData" / "Person.bin").write_bytes(gb.write_bin(vp))

            # Pick free serial slots from vanilla
            free_slots = ma.available_serial_slots(vp)
            s_a, s_b, s_helper = free_slots[0], free_slots[1], free_slots[2]

            # 1) Same-key diff-add PID_P3D_CLASH (A serial=s_a, B serial=s_b, 支援関係=RID_無し)
            #    + B also adds PID_EXTRA_B (serial=s_a, 支援関係=RID_無し)
            #    + A also adds PID_HELPER_A (serial=s_helper, 支援関係=RID_HELPER_A) WITH valid Reliance matrix expansion!
            #    + Delete-vs-mod on PID_UNREF_BASE (A deletes, B changes 初期HP)
            pa, pb = copy.deepcopy(vp), copy.deepcopy(vp)
            ra, rb = copy.deepcopy(vr), copy.deepcopy(vr)

            p_clash_a = _clone_flat_row(pt_v, "PID_カイ", "PID_P3D_CLASH", idx=0, excel_row=max_er + 2)
            p_clash_a.values["通し番号"] = s_a
            p_clash_a.values["支援関係"] = "RID_無し"
            p_clash_a.values["HP"] = 28
            p_clash_b = _clone_flat_row(pt_v, "PID_カイ", "PID_P3D_CLASH", idx=0, excel_row=max_er + 2)
            p_clash_b.values["通し番号"] = s_b
            p_clash_b.values["支援関係"] = "RID_無し"
            p_clash_b.values["HP"] = 35
            pa.table("個人").rows.append(p_clash_a)
            pb.table("個人").rows.append(p_clash_b)

            p_extra_b = _clone_flat_row(pt_v, "PID_カイ", "PID_EXTRA_B", idx=0, excel_row=max_er + 3)
            p_extra_b.values["通し番号"] = s_a
            p_extra_b.values["支援関係"] = "RID_無し"
            pb.table("個人").rows.append(p_extra_b)

            # Valid unrelated Reliance matrix expansion in Mod A (must NOT block PID_P3D_CLASH!)
            p_helper_a = _clone_flat_row(pt_v, "PID_カイ", "PID_HELPER_A", idx=0, excel_row=max_er + 4)
            p_helper_a.values["通し番号"] = s_helper
            p_helper_a.values["支援関係"] = "RID_HELPER_A"
            pa.table("個人").rows.append(p_helper_a)
            sup_a = ra.table("支援一覧")
            col_name = mm._RELIANCE_COL
            for sr in sup_a.rows:
                sr.values[col_name].append(0)
            new_sup_r = copy.deepcopy(sup_a.rows[0])
            new_sup_r.key = "RID_HELPER_A"
            new_sup_r.idx = len(sup_a.rows)
            new_sup_r.values[col_name] = [0] * (len(sup_a.rows) + 1)
            sup_a.rows.append(new_sup_r)

            # Delete-vs-mod on PID_UNREF_BASE
            pa.table("個人").rows = [r for r in pa.table("個人").rows if r.key != "PID_UNREF_BASE"]
            next(r for r in pb.table("個人").rows if r.key == "PID_UNREF_BASE").values["HP"] = 41

            ma_d, mb_d = t / "p_a" / "romfs", t / "p_b" / "romfs"
            _write_bin_to(ma_d, "Person.bin", pa)
            _write_bin_to(mb_d, "Person.bin", pb)
            _write_bin_to(ma_d, "Reliance.bin", ra)
            _write_bin_to(mb_d, "Reliance.bin", rb)

            plan = mm.analyze_merge(van_dir, ma_d, mb_d)
            self.assertEqual(plan.blocker_count, 0)
            # Abandoned/unresolved PID_P3D_CLASH MUST NOT trigger a false remap preview on PID_EXTRA_B!
            self.assertNotIn("PID_EXTRA_B", plan.person_slot_remaps)

            cid_clash = mmbs.make_struct_conflict_id("GameData/Person.bin", "個人", "", "row", "PID_P3D_CLASH")
            cid_unref = mmbs.make_struct_conflict_id("GameData/Person.bin", "個人", "", "row", "PID_UNREF_BASE")
            self.assertEqual(set(plan.conflicts.keys()), {cid_clash, cid_unref})

            # Case 1a: Choose BASE on PID_P3D_CLASH (dropped!) & A on PID_UNREF_BASE (deleted)
            # -> PID_EXTRA_B keeps its original serial s_a (NO remap!), Reliance expanded cleanly!
            out_base = t / "p_out_base"
            out_base.mkdir()
            mm.export_merge(plan, {cid_clash: mm.CHOICE_BASE, cid_unref: mm.CHOICE_A}, out_base)
            mp_base = gb.read_bin(out_base / "romfs" / "GameData" / "Person.bin").table("個人")
            self.assertFalse(any(r.key == "PID_P3D_CLASH" for r in mp_base.rows))
            self.assertFalse(any(r.key == "PID_UNREF_BASE" for r in mp_base.rows))
            self.assertEqual(next(r for r in mp_base.rows if r.key == "PID_EXTRA_B").values["通し番号"], s_a)
            mr_base = gb.read_bin(out_base / "romfs" / "GameData" / "Reliance.bin").table("支援一覧")
            self.assertIn("RID_HELPER_A", [r.key for r in mr_base.rows])

            # Case 1b: Choose B on PID_P3D_CLASH (serial s_b) & BASE on PID_UNREF_BASE (restored)
            # -> PID_EXTRA_B keeps s_a (NO remap!), PID_P3D_CLASH has s_b & HP=35
            out_b = t / "p_out_b"
            out_b.mkdir()
            mm.export_merge(plan, {cid_clash: mm.CHOICE_B, cid_unref: mm.CHOICE_BASE}, out_b)
            mp_b = gb.read_bin(out_b / "romfs" / "GameData" / "Person.bin").table("個人")
            self.assertEqual(next(r for r in mp_b.rows if r.key == "PID_P3D_CLASH").values["通し番号"], s_b)
            self.assertEqual(next(r for r in mp_b.rows if r.key == "PID_P3D_CLASH").values["HP"], 35)
            self.assertEqual(next(r for r in mp_b.rows if r.key == "PID_EXTRA_B").values["通し番号"], s_a)
            self.assertTrue(any(r.key == "PID_UNREF_BASE" for r in mp_b.rows))

            # Case 1c: Choose A on PID_P3D_CLASH (serial s_a) -> collides with PID_EXTRA_B (s_a) -> PID_EXTRA_B legally remapped!
            out_a = t / "p_out_a"
            out_a.mkdir()
            mm.export_merge(plan, {cid_clash: mm.CHOICE_A, cid_unref: mm.CHOICE_B}, out_a)
            mp_a = gb.read_bin(out_a / "romfs" / "GameData" / "Person.bin").table("個人")
            self.assertEqual(next(r for r in mp_a.rows if r.key == "PID_P3D_CLASH").values["通し番号"], s_a)
            extra_ser = next(r for r in mp_a.rows if r.key == "PID_EXTRA_B").values["通し番号"]
            self.assertNotEqual(extra_ser, s_a)
            self.assertNotEqual(extra_ser, s_helper)
            self.assertEqual(next(r for r in mp_a.rows if r.key == "PID_UNREF_BASE").values["HP"], 41)

            # 2) Blocker: PID structural conflict coupled to newly added Reliance matrix RID -> blocked naming PID & RID!
            ca_d, cb_d = t / "pc_a" / "romfs", t / "pc_b" / "romfs"
            pca, pcb = copy.deepcopy(vp), copy.deepcopy(vp)
            rca = copy.deepcopy(vr)
            p_c1 = _clone_flat_row(pt_v, "PID_カイ", "PID_COUPLED_X", idx=0, excel_row=max_er + 10)
            p_c1.values["通し番号"] = 0
            p_c1.values["支援関係"] = "RID_COUPLED_NEW"
            p_c2 = _clone_flat_row(pt_v, "PID_カイ", "PID_COUPLED_X", idx=0, excel_row=max_er + 10)
            p_c2.values["通し番号"] = 0
            p_c2.values["支援関係"] = "RID_無し"
            pca.table("個人").rows.append(p_c1)
            pcb.table("個人").rows.append(p_c2)
            sup_c = rca.table("支援一覧")
            for sr in sup_c.rows:
                sr.values[col_name].append(0)
            nr_c = copy.deepcopy(sup_c.rows[0])
            nr_c.key = "RID_COUPLED_NEW"
            nr_c.values[col_name] = [0] * (len(sup_c.rows) + 1)
            sup_c.rows.append(nr_c)
            _write_bin_to(ca_d, "Person.bin", pca)
            _write_bin_to(cb_d, "Person.bin", pcb)
            _write_bin_to(ca_d, "Reliance.bin", rca)
            p_coup = mm.analyze_merge(van_dir, ca_d, cb_d)
            self.assertGreater(p_coup.blocker_count, 0)
            self.assertTrue(
                any("PID_COUPLED_X" in b.reason and "RID_COUPLED_NEW" in b.reason for b in p_coup.blockers)
            )

            # 3) Real 32-bit FNV-1 hash collision: COLLIDING_PID_1 (A-only) vs COLLIDING_PID_2 (clash A/B)
            ha_d, hb_d = t / "ph_a" / "romfs", t / "ph_b" / "romfs"
            pha, phb = copy.deepcopy(vp), copy.deepcopy(vp)
            r_h1 = _clone_flat_row(pt_v, "PID_カイ", COLLIDING_PID_1, idx=0, excel_row=max_er + 20)
            r_h1.values["通し番号"] = 0
            r_h1.values["支援関係"] = "RID_無し"
            pha.table("個人").rows.append(r_h1)
            r_h2a = _clone_flat_row(pt_v, "PID_カイ", COLLIDING_PID_2, idx=0, excel_row=max_er + 21)
            r_h2a.values["通し番号"] = 0
            r_h2a.values["支援関係"] = "RID_無し"
            r_h2a.values["HP"] = 20
            r_h2b = copy.deepcopy(r_h2a)
            r_h2b.values["HP"] = 25
            pha.table("個人").rows.append(r_h2a)
            phb.table("個人").rows.append(r_h2b)
            _write_bin_to(ha_d, "Person.bin", pha)
            _write_bin_to(hb_d, "Person.bin", phb)
            p_hash = mm.analyze_merge(van_dir, ha_d, hb_d)
            cid_h2 = mmbs.make_struct_conflict_id("GameData/Person.bin", "個人", "", "row", COLLIDING_PID_2)
            self.assertIn(cid_h2, p_hash.conflicts)
            # Picking A or B keeps COLLIDING_PID_2 -> real low-32-bit FNV-1 collision MUST fail!
            out_hf = t / "out_hf"
            out_hf.mkdir()
            with self.assertRaises(mm.MergeValidationError) as ctx_h:
                mm.export_merge(p_hash, {cid_h2: mm.CHOICE_A}, out_hf)
            self.assertIn("哈希", str(ctx_h.exception))
            self.assertEqual(list(out_hf.iterdir()), [])
            # Picking BASE drops COLLIDING_PID_2 -> no collision -> succeeds!
            res_hok = mm.export_merge(p_hash, {cid_h2: mm.CHOICE_BASE}, out_hf)
            self.assertEqual(res_hok["written_count"], 1)

            # 4) Invalid Reliance matrix dimension -> blocked
            ma_bad_r, mb_bad_r = t / "br_a" / "romfs", t / "br_b" / "romfs"
            r_bad = copy.deepcopy(vr)
            r_bad.table("支援一覧").rows[0].values[col_name].pop()
            _write_bin_to(ma_bad_r, "Reliance.bin", r_bad)
            _write_bin_to(mb_bad_r, "Reliance.bin", vr)
            p_br = mm.analyze_merge(van_dir, ma_bad_r, mb_bad_r)
            self.assertEqual(p_br.files["GameData/Reliance.bin"].strategy, "blocked")

    def test_05_reference_integrity_isolated_and_reselection(self) -> None:
        """Section 5.5: Iron Sword real refs, isolated per-category refs, abandoned new IDs, pre-existing, unreadable, drift."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)

            # A. Real vanilla Iron Sword delete-vs-mod: catches ヴァンダル商会, 良質な武具箱, and vanilla Person initial item
            van_item = gb.read_bin(VAN_GD / "Item.bin")
            ma_i, mb_i = t / "iron_a" / "romfs", t / "iron_b" / "romfs"
            ia, ib = copy.deepcopy(van_item), copy.deepcopy(van_item)
            ia.table("アイテム").rows = [r for r in ia.table("アイテム").rows if r.key != "IID_鉄の剣"]
            next(r for r in ib.table("アイテム").rows if r.key == "IID_鉄の剣").values["威力"] = 13
            _write_bin_to(ma_i, "Item.bin", ia)
            _write_bin_to(mb_i, "Item.bin", ib)
            plan_iron = mm.analyze_merge(ROOT, ma_i, mb_i)
            self.assertEqual((plan_iron.auto_count, plan_iron.conflict_count, plan_iron.blocker_count), (0, 1, 0))
            cid_iron = mmbs.make_struct_conflict_id("GameData/Item.bin", "アイテム", "", "row", "IID_鉄の剣")

            out_iron = t / "out_iron"
            out_iron.mkdir()
            with self.assertRaises(mm.MergeValidationError) as ctx_iron:
                mm.export_merge(plan_iron, {cid_iron: mm.CHOICE_A}, out_iron)
            msg_iron = str(ctx_iron.exception)
            self.assertIn("ヴァンダル商会", msg_iron)
            self.assertIn("良質な武具箱", msg_iron)
            self.assertIn("GameData/Person.bin", msg_iron)
            self.assertIn("初期アイテム", msg_iron)
            self.assertIn("IID_鉄の剣", msg_iron)
            self.assertIn("可改选冲突", msg_iron)
            self.assertEqual(list(out_iron.iterdir()), [])

            # Also verify 良質な武具箱 (抽選) and Person.bin 初期アイテム specifically in isolated check
            # (error preview caps at 12 lines so isolate lottery & person below!)
            # Re-selecting B (keep modified Iron Sword) succeeds cleanly!
            res_iron_ok = mm.export_merge(plan_iron, {cid_iron: mm.CHOICE_B}, out_iron)
            self.assertEqual(res_iron_ok["written_count"], 1)
            self.assertEqual(
                next(r for r in gb.read_bin(out_iron / "romfs" / "GameData" / "Item.bin").table("アイテム").rows if r.key == "IID_鉄の剣").values["威力"],
                13,
            )

            # B. Isolated reference fixtures so no single blocker masks another!
            # Helper to build a minimal isolated vanilla with a dedicated target IID/JID/SID/PID/SupportGroup
            def _assert_isolated_ref_blocked(case_name: str, setup_fn) -> None:
                v_sub = t / f"iso_{case_name}_van"
                a_sub = t / f"iso_{case_name}_a" / "romfs"
                b_sub = t / f"iso_{case_name}_b" / "romfs"
                cid_k, expect_tokens = setup_fn(v_sub, a_sub, b_sub)
                pl = mm.analyze_merge(v_sub, a_sub, b_sub)
                self.assertEqual(pl.blocker_count, 0, f"{case_name}: unexpected blockers {pl.blockers}")
                self.assertIn(cid_k, pl.conflicts, f"{case_name}: missing conflict {cid_k}")
                out_f = t / f"iso_{case_name}_out"
                out_f.mkdir()
                with self.assertRaises(mm.MergeValidationError, msg=f"{case_name} should fail ref check") as cx:
                    mm.export_merge(pl, {cid_k: mm.CHOICE_A}, out_f)
                em = str(cx.exception)
                for tok in expect_tokens:
                    self.assertIn(tok, em, f"{case_name}: missing token {tok!r} in {em}")
                self.assertEqual(list(out_f.iterdir()), [])
                # Re-select B -> succeeds!
                mm.export_merge(pl, {cid_k: mm.CHOICE_B}, out_f)

            # 1) Isolated Shop (`店` アイテム & 交換対象)
            def _iso_shop(v_d: Path, a_d: Path, b_d: Path):
                _make_custom_vanilla(v_d, ("Item.bin",))
                bf = gb.read_bin(v_d / "GameData" / "Item.bin")
                it_t = bf.table("アイテム")
                er = max(r.excel_row for r in it_t.rows) + 1
                nr = _clone_flat_row(it_t, "IID_鉄の剣", "IID_ISO_SHOP", idx=len(it_t.rows), excel_row=er)
                nr.values["錬成先"] = nr.values["錬成素材"] = nr.values["修理素材"] = nr.values["変換先"] = ""
                it_t.rows.append(nr)
                shop_g = bf.table("店").groups[0]
                shop_g.rows[0].values["交換対象"] = ["IID_ISO_SHOP"]
                (v_d / "GameData" / "Item.bin").write_bytes(gb.write_bin(bf))
                fa, fb = copy.deepcopy(bf), copy.deepcopy(bf)
                fa.table("アイテム").rows = [r for r in fa.table("アイテム").rows if r.key != "IID_ISO_SHOP"]
                next(r for r in fb.table("アイテム").rows if r.key == "IID_ISO_SHOP").values["威力"] = 77
                _write_bin_to(a_d, "Item.bin", fa)
                _write_bin_to(b_d, "Item.bin", fb)
                return mmbs.make_struct_conflict_id("GameData/Item.bin", "アイテム", "", "row", "IID_ISO_SHOP"), ("店", "交換対象", "IID_ISO_SHOP")

            # 2) Isolated Lottery (`抽選` アイテム)
            def _iso_lottery(v_d: Path, a_d: Path, b_d: Path):
                _make_custom_vanilla(v_d, ("Item.bin",))
                bf = gb.read_bin(v_d / "GameData" / "Item.bin")
                it_t = bf.table("アイテム")
                er = max(r.excel_row for r in it_t.rows) + 1
                nr = _clone_flat_row(it_t, "IID_鉄の剣", "IID_ISO_LOT", idx=len(it_t.rows), excel_row=er)
                nr.values["錬成先"] = nr.values["錬成素材"] = nr.values["修理素材"] = nr.values["変換先"] = ""
                it_t.rows.append(nr)
                lot_g = next(g for g in bf.table("抽選").groups if g.name == "良質な武具箱")
                lot_g.rows[0].values["アイテム"] = "IID_ISO_LOT"
                (v_d / "GameData" / "Item.bin").write_bytes(gb.write_bin(bf))
                fa, fb = copy.deepcopy(bf), copy.deepcopy(bf)
                fa.table("アイテム").rows = [r for r in fa.table("アイテム").rows if r.key != "IID_ISO_LOT"]
                next(r for r in fb.table("アイテム").rows if r.key == "IID_ISO_LOT").values["威力"] = 78
                _write_bin_to(a_d, "Item.bin", fa)
                _write_bin_to(b_d, "Item.bin", fb)
                return mmbs.make_struct_conflict_id("GameData/Item.bin", "アイテム", "", "row", "IID_ISO_LOT"), ("抽選", "良質な武具箱", "IID_ISO_LOT")

            # 3) Isolated Forge/Repair (`アイテム` 錬成先 / 修理素材)
            def _iso_forge(v_d: Path, a_d: Path, b_d: Path):
                _make_custom_vanilla(v_d, ("Item.bin",))
                bf = gb.read_bin(v_d / "GameData" / "Item.bin")
                it_t = bf.table("アイテム")
                er = max(r.excel_row for r in it_t.rows) + 1
                nr = _clone_flat_row(it_t, "IID_鉄の剣", "IID_ISO_FORGE", idx=len(it_t.rows), excel_row=er)
                nr.values["錬成先"] = nr.values["錬成素材"] = nr.values["修理素材"] = nr.values["変換先"] = ""
                it_t.rows.append(nr)
                next(r for r in it_t.rows if r.key == "IID_木製の剣").values["修理素材"] = "IID_ISO_FORGE"
                (v_d / "GameData" / "Item.bin").write_bytes(gb.write_bin(bf))
                fa, fb = copy.deepcopy(bf), copy.deepcopy(bf)
                fa.table("アイテム").rows = [r for r in fa.table("アイテム").rows if r.key != "IID_ISO_FORGE"]
                next(r for r in fb.table("アイテム").rows if r.key == "IID_ISO_FORGE").values["威力"] = 79
                _write_bin_to(a_d, "Item.bin", fa)
                _write_bin_to(b_d, "Item.bin", fb)
                return mmbs.make_struct_conflict_id("GameData/Item.bin", "アイテム", "", "row", "IID_ISO_FORGE"), ("アイテム/IID_木製の剣", "修理素材", "IID_ISO_FORGE")

            # 4) Isolated Job equipment (`Job.bin` 専用装備)
            def _iso_job_equip(v_d: Path, a_d: Path, b_d: Path):
                _make_custom_vanilla(v_d, ("Item.bin", "Job.bin"))
                bf = gb.read_bin(v_d / "GameData" / "Item.bin")
                it_t = bf.table("アイテム")
                er = max(r.excel_row for r in it_t.rows) + 1
                nr = _clone_flat_row(it_t, "IID_鉄の剣", "IID_ISO_JEQ", idx=len(it_t.rows), excel_row=er)
                nr.values["錬成先"] = nr.values["錬成素材"] = nr.values["修理素材"] = nr.values["変換先"] = ""
                it_t.rows.append(nr)
                (v_d / "GameData" / "Item.bin").write_bytes(gb.write_bin(bf))
                jbf = gb.read_bin(v_d / "GameData" / "Job.bin")
                next(r for r in jbf.table("兵種").rows if r.key == "JID_闘士").values["専用装備"] = ["IID_ISO_JEQ"]
                (v_d / "GameData" / "Job.bin").write_bytes(gb.write_bin(jbf))
                fa, fb = copy.deepcopy(bf), copy.deepcopy(bf)
                fa.table("アイテム").rows = [r for r in fa.table("アイテム").rows if r.key != "IID_ISO_JEQ"]
                next(r for r in fb.table("アイテム").rows if r.key == "IID_ISO_JEQ").values["威力"] = 80
                _write_bin_to(a_d, "Item.bin", fa)
                _write_bin_to(b_d, "Item.bin", fb)
                return mmbs.make_struct_conflict_id("GameData/Item.bin", "アイテム", "", "row", "IID_ISO_JEQ"), ("GameData/Job.bin", "専用装備", "IID_ISO_JEQ")

            # 5) Isolated Person drop item (`Person.bin` 落下アイテム)
            def _iso_person_drop(v_d: Path, a_d: Path, b_d: Path):
                _make_custom_vanilla(v_d, ("Item.bin", "Person.bin"))
                bf = gb.read_bin(v_d / "GameData" / "Item.bin")
                it_t = bf.table("アイテム")
                er = max(r.excel_row for r in it_t.rows) + 1
                nr = _clone_flat_row(it_t, "IID_鉄の剣", "IID_ISO_PDROP", idx=len(it_t.rows), excel_row=er)
                nr.values["錬成先"] = nr.values["錬成素材"] = nr.values["修理素材"] = nr.values["変換先"] = ""
                it_t.rows.append(nr)
                (v_d / "GameData" / "Item.bin").write_bytes(gb.write_bin(bf))
                pbf = gb.read_bin(v_d / "GameData" / "Person.bin")
                next(r for r in pbf.table("個人").rows if r.key == "PID_カイ").values["落下アイテム"] = ["IID_ISO_PDROP"]
                (v_d / "GameData" / "Person.bin").write_bytes(gb.write_bin(pbf))
                fa, fb = copy.deepcopy(bf), copy.deepcopy(bf)
                fa.table("アイテム").rows = [r for r in fa.table("アイテム").rows if r.key != "IID_ISO_PDROP"]
                next(r for r in fb.table("アイテム").rows if r.key == "IID_ISO_PDROP").values["威力"] = 81
                _write_bin_to(a_d, "Item.bin", fa)
                _write_bin_to(b_d, "Item.bin", fb)
                return mmbs.make_struct_conflict_id("GameData/Item.bin", "アイテム", "", "row", "IID_ISO_PDROP"), ("GameData/Person.bin", "落下アイテム", "IID_ISO_PDROP")

            # 6) Isolated Skill (`Skill.bin` deleted SID referenced by Item.bin)
            def _iso_skill(v_d: Path, a_d: Path, b_d: Path):
                _make_custom_vanilla(v_d, ("Skill.bin", "Item.bin"))
                sbf = gb.read_bin(v_d / "GameData" / "Skill.bin")
                st = sbf.table("スキル")
                er = max(r.excel_row for r in st.rows) + 1
                sr = _clone_flat_row(st, st.rows[2].key, "SID_ISO_REF", idx=len(st.rows), excel_row=er)
                st.rows.append(sr)
                (v_d / "GameData" / "Skill.bin").write_bytes(gb.write_bin(sbf))
                ibf = gb.read_bin(v_d / "GameData" / "Item.bin")
                next(r for r in ibf.table("アイテム").rows if r.key == "IID_鉄の剣").values["所持スキル"] = ["SID_ISO_REF"]
                (v_d / "GameData" / "Item.bin").write_bytes(gb.write_bin(ibf))
                fa, fb = copy.deepcopy(sbf), copy.deepcopy(sbf)
                fa.table("スキル").rows = [r for r in fa.table("スキル").rows if r.key != "SID_ISO_REF"]
                next(r for r in fb.table("スキル").rows if r.key == "SID_ISO_REF").values["名前"] = "MSID_CHANGED"
                _write_bin_to(a_d, "Skill.bin", fa)
                _write_bin_to(b_d, "Skill.bin", fb)
                return mmbs.make_struct_conflict_id("GameData/Skill.bin", "スキル", "", "row", "SID_ISO_REF"), ("Item.bin", "SID_ISO_REF")

            # 7) Isolated Support Group (`Job.bin::支援効果` referenced by `Job.bin::兵種`)
            def _iso_support(v_d: Path, a_d: Path, b_d: Path):
                _make_custom_vanilla(v_d, ("Job.bin",))
                jbf = gb.read_bin(v_d / "GameData" / "Job.bin")
                sg = copy.deepcopy(next(g for g in jbf.table("支援効果").groups if g.name == "援護"))
                sg.name = "隔离支援组"
                for r in sg.rows:
                    r.key = "隔离支援组"
                jbf.table("支援効果").groups.append(sg)
                next(r for r in jbf.table("兵種").rows if r.key == "JID_闘士").values["支援効果"] = "隔离支援组"
                (v_d / "GameData" / "Job.bin").write_bytes(gb.write_bin(jbf))
                fa, fb = copy.deepcopy(jbf), copy.deepcopy(jbf)
                fa.table("支援効果").groups = [g for g in fa.table("支援効果").groups if g.name != "隔离支援组"]
                next(g for g in fb.table("支援効果").groups if g.name == "隔离支援组").rows[0].values["物攻"] = 12
                _write_bin_to(a_d, "Job.bin", fa)
                _write_bin_to(b_d, "Job.bin", fb)
                return mmbs.make_struct_conflict_id("GameData/Job.bin", "支援効果", "隔离支援组", "group", "隔离支援组"), ("GameData/Job.bin", "支援効果", "隔离支援组")

            # 8) Isolated Job `ref` field (`Job.bin::兵種` 下級職/上級職):
            #    Vanilla has JID_ISO_REF (unreferenced); Mod A deletes JID_ISO_REF;
            #    Mod B modifies JID_ISO_REF AND sets JID_闘士.上級職 = JID_ISO_REF (both inputs valid BINs!)
            def _iso_job_ref(v_d: Path, a_d: Path, b_d: Path):
                _make_custom_vanilla(v_d, ("Job.bin",))
                jbf = gb.read_bin(v_d / "GameData" / "Job.bin")
                jt = jbf.table("兵種")
                er = max(r.excel_row for r in jt.rows) + 1
                jr = _clone_flat_row(jt, "JID_闘士", "JID_ISO_REF", idx=len(jt.rows), excel_row=er)
                jr.values["下級職"] = jr.values["上級職"] = jr.values["下馬先"] = ""
                jt.rows.append(jr)
                (v_d / "GameData" / "Job.bin").write_bytes(gb.write_bin(jbf))
                fa, fb = copy.deepcopy(jbf), copy.deepcopy(jbf)
                fa.table("兵種").rows = [r for r in fa.table("兵種").rows if r.key != "JID_ISO_REF"]
                next(r for r in fb.table("兵種").rows if r.key == "JID_闘士").values["上級職"] = "JID_ISO_REF"
                next(r for r in fb.table("兵種").rows if r.key == "JID_ISO_REF").values["力"] = 33
                _write_bin_to(a_d, "Job.bin", fa)
                _write_bin_to(b_d, "Job.bin", fb)
                return mmbs.make_struct_conflict_id("GameData/Job.bin", "兵種", "", "row", "JID_ISO_REF"), ("GameData/Job.bin", "上級職", "JID_ISO_REF")

            # 9) Isolated Dispos (`Dispos/*.bin` unmodified vanilla file referencing deleted IID)
            dispos_rel = _first_dispos_rel()
            def _iso_dispos(v_d: Path, a_d: Path, b_d: Path):
                assert dispos_rel is not None
                _make_custom_vanilla(v_d, ("Item.bin", dispos_rel))
                ibf = gb.read_bin(v_d / "GameData" / "Item.bin")
                it_t = ibf.table("アイテム")
                er = max(r.excel_row for r in it_t.rows) + 1
                nr = _clone_flat_row(it_t, "IID_鉄の剣", "IID_ISO_DISP", idx=len(it_t.rows), excel_row=er)
                nr.values["錬成先"] = nr.values["錬成素材"] = nr.values["修理素材"] = nr.values["変換先"] = ""
                it_t.rows.append(nr)
                (v_d / "GameData" / "Item.bin").write_bytes(gb.write_bin(ibf))
                dbf = gb.read_bin(v_d / "GameData" / dispos_rel)
                first_grp = next(g for g in dbf.table("配置").groups if g.rows)
                first_grp.rows[0].values[mc.ITEM_SLOTS[0][0]] = "IID_ISO_DISP"
                (v_d / "GameData" / dispos_rel).write_bytes(gb.write_bin(dbf))
                fa, fb = copy.deepcopy(ibf), copy.deepcopy(ibf)
                fa.table("アイテム").rows = [r for r in fa.table("アイテム").rows if r.key != "IID_ISO_DISP"]
                next(r for r in fb.table("アイテム").rows if r.key == "IID_ISO_DISP").values["威力"] = 82
                _write_bin_to(a_d, "Item.bin", fa)
                _write_bin_to(b_d, "Item.bin", fb)
                return mmbs.make_struct_conflict_id("GameData/Item.bin", "アイテム", "", "row", "IID_ISO_DISP"), (f"GameData/{dispos_rel}", "IID_ISO_DISP")

            for name, fn in (
                ("shop", _iso_shop),
                ("lottery", _iso_lottery),
                ("forge", _iso_forge),
                ("job_equip", _iso_job_equip),
                ("person_drop", _iso_person_drop),
                ("skill", _iso_skill),
                ("support", _iso_support),
                ("job_ref", _iso_job_ref),
            ):
                _assert_isolated_ref_blocked(name, fn)
            if dispos_rel is not None:
                _assert_isolated_ref_blocked("dispos", _iso_dispos)

            # C. Abandoned NEW IID (not in vanilla!) referenced by Mod A's Person.bin -> BASE fails;
            #    re-selecting keep OR unlinking in same batch succeeds!
            v_ab = _make_custom_vanilla(t / "ab_van", ("Item.bin", "Person.bin"))
            v_it_ab = gb.read_bin(v_ab / "GameData" / "Item.bin")
            v_p_ab = gb.read_bin(v_ab / "GameData" / "Person.bin")
            # Also inject a pre-existing invalid IID on another person to verify historical tolerance!
            next(r for r in v_p_ab.table("個人").rows if r.key == "PID_ティアラ").values["初期アイテム"] = ["IID_HISTORICAL_MISSING"]
            (v_ab / "GameData" / "Person.bin").write_bytes(gb.write_bin(v_p_ab))

            ab_a, ab_b = t / "ab_a" / "romfs", t / "ab_b" / "romfs"
            ia1, ib1 = copy.deepcopy(v_it_ab), copy.deepcopy(v_it_ab)
            er1 = max(r.excel_row for r in v_it_ab.table("アイテム").rows) + 1
            rn1 = _clone_flat_row(v_it_ab.table("アイテム"), "IID_鉄の剣", "IID_ABANDON_NEW", idx=0, excel_row=er1)
            rn1.values["威力"] = 14
            rn2 = copy.deepcopy(rn1)
            rn2.values["威力"] = 19
            ia1.table("アイテム").rows.append(rn1)
            ib1.table("アイテム").rows.append(rn2)
            pa1 = copy.deepcopy(v_p_ab)
            next(r for r in pa1.table("個人").rows if r.key == "PID_カイ").values["初期アイテム"] = ["IID_ABANDON_NEW"]
            _write_bin_to(ab_a, "Item.bin", ia1)
            _write_bin_to(ab_b, "Item.bin", ib1)
            _write_bin_to(ab_a, "Person.bin", pa1)

            pl_ab = mm.analyze_merge(v_ab, ab_a, ab_b)
            cid_ab = mmbs.make_struct_conflict_id("GameData/Item.bin", "アイテム", "", "row", "IID_ABANDON_NEW")
            out_ab = t / "out_ab"
            out_ab.mkdir()
            with self.assertRaises(mm.MergeValidationError) as ctx_ab:
                mm.export_merge(pl_ab, {cid_ab: mm.CHOICE_BASE}, out_ab)
            self.assertIn("IID_ABANDON_NEW", str(ctx_ab.exception))
            self.assertNotIn("IID_HISTORICAL_MISSING", str(ctx_ab.exception))
            # Re-select A (keep IID_ABANDON_NEW) -> succeeds AND tolerates IID_HISTORICAL_MISSING!
            res_ab = mm.export_merge(pl_ab, {cid_ab: mm.CHOICE_A}, out_ab)
            self.assertEqual(res_ab["written_count"], 2)

            # Same-batch unlink: Mod B clears the reference to IID_ABANDON_NEW via field conflict -> BASE succeeds!
            pb1 = copy.deepcopy(v_p_ab)
            next(r for r in pb1.table("個人").rows if r.key == "PID_カイ").values["初期アイテム"] = ["IID_鉄の剣"]
            _write_bin_to(ab_b, "Person.bin", pb1)
            pl_ab2 = mm.analyze_merge(v_ab, ab_a, ab_b)
            cid_p_init = mm.make_conflict_id("GameData/Person.bin", "個人", "", "key:PID_カイ", "初期アイテム")
            out_ab2 = t / "out_ab2"
            out_ab2.mkdir()
            mm.export_merge(pl_ab2, {cid_ab: mm.CHOICE_BASE, cid_p_init: mm.CHOICE_B}, out_ab2)
            self.assertFalse((out_ab2 / "romfs" / "GameData" / "Item.bin").exists())

            # D. Unreadable / corrupt necessary reverse-ref dependency MUST fail closed (not skip!)
            v_corrupt = _make_custom_vanilla(t / "cor_van", ("Item.bin", "Job.bin"))
            c_it = gb.read_bin(v_corrupt / "GameData" / "Item.bin")
            c_t = c_it.table("アイテム")
            c_nr = _clone_flat_row(c_t, "IID_鉄の剣", "IID_COR_TEST", idx=len(c_t.rows), excel_row=max(r.excel_row for r in c_t.rows) + 1)
            c_nr.values["錬成先"] = c_nr.values["錬成素材"] = c_nr.values["修理素材"] = c_nr.values["変換先"] = ""
            c_t.rows.append(c_nr)
            (v_corrupt / "GameData" / "Item.bin").write_bytes(gb.write_bin(c_it))
            # Corrupt companion Job.bin so reverse-ref check cannot read it
            (v_corrupt / "GameData" / "Job.bin").write_bytes(b"NOT_A_VALID_BIN")
            ca_dir, cb_dir = t / "cor_a" / "romfs", t / "cor_b" / "romfs"
            cfa, cfb = copy.deepcopy(c_it), copy.deepcopy(c_it)
            cfa.table("アイテム").rows = [r for r in cfa.table("アイテム").rows if r.key != "IID_COR_TEST"]
            next(r for r in cfb.table("アイテム").rows if r.key == "IID_COR_TEST").values["威力"] = 50
            _write_bin_to(ca_dir, "Item.bin", cfa)
            _write_bin_to(cb_dir, "Item.bin", cfb)
            pl_cor = mm.analyze_merge(v_corrupt, ca_dir, cb_dir)
            cid_cor = mmbs.make_struct_conflict_id("GameData/Item.bin", "アイテム", "", "row", "IID_COR_TEST")
            out_cor = t / "out_cor"
            out_cor.mkdir()
            with self.assertRaises(mm.MergeValidationError) as ctx_cor:
                mm.export_merge(pl_cor, {cid_cor: mm.CHOICE_A}, out_cor)
            self.assertIn("Job.bin", str(ctx_cor.exception))
            self.assertEqual(list(out_cor.iterdir()), [])

            # E. Post-analysis dependency drift: companion/Dispos added or modified after analyze_merge -> MergeStaleInputError
            v_drift = _make_custom_vanilla(t / "dr_van", ("Item.bin",))
            d_it = gb.read_bin(v_drift / "GameData" / "Item.bin")
            d_t = d_it.table("アイテム")
            d_nr = _clone_flat_row(d_t, "IID_鉄の剣", "IID_DRIFT_TEST", idx=len(d_t.rows), excel_row=max(r.excel_row for r in d_t.rows) + 1)
            d_nr.values["錬成先"] = d_nr.values["錬成素材"] = d_nr.values["修理素材"] = d_nr.values["変換先"] = ""
            d_t.rows.append(d_nr)
            (v_drift / "GameData" / "Item.bin").write_bytes(gb.write_bin(d_it))
            da_dir, db_dir = t / "dr_a" / "romfs", t / "dr_b" / "romfs"
            dfa, dfb = copy.deepcopy(d_it), copy.deepcopy(d_it)
            dfa.table("アイテム").rows = [r for r in dfa.table("アイテム").rows if r.key != "IID_DRIFT_TEST"]
            next(r for r in dfb.table("アイテム").rows if r.key == "IID_DRIFT_TEST").values["威力"] = 51
            _write_bin_to(da_dir, "Item.bin", dfa)
            _write_bin_to(db_dir, "Item.bin", dfb)
            pl_dr = mm.analyze_merge(v_drift, da_dir, db_dir)
            cid_dr = mmbs.make_struct_conflict_id("GameData/Item.bin", "アイテム", "", "row", "IID_DRIFT_TEST")
            # Now add Person.bin to vanilla AFTER analysis!
            shutil.copy2(VAN_GD / "Person.bin", v_drift / "GameData" / "Person.bin")
            out_dr = t / "out_dr"
            out_dr.mkdir()
            with self.assertRaises(mm.MergeStaleInputError):
                mm.export_merge(pl_dr, {cid_dr: mm.CHOICE_A}, out_dr)

    def test_06_failure_protection_tamper_readback_cancel_and_legacy_callers(self) -> None:
        """Section 5.6: 5 staged readback tamperings, non-scoped IID_ blocker, drift/overlap/cancel/retry, legacy adapters."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            van_dir = _make_custom_vanilla(t / "van", ("Item.bin", "Job.bin"))
            v_item = gb.read_bin(van_dir / "GameData" / "Item.bin")
            v_job = gb.read_bin(van_dir / "GameData" / "Job.bin")
            v_it_tbl = v_item.table("アイテム")
            max_er = max(r.excel_row for r in v_it_tbl.rows)

            mod_a = t / "tm_a" / "romfs"
            mod_b = t / "tm_b" / "romfs"
            fa, fb = copy.deepcopy(v_item), copy.deepcopy(v_item)
            ra = _clone_flat_row(v_it_tbl, "IID_鉄の剣", "IID_TAMPER", idx=len(v_it_tbl.rows), excel_row=max_er + 1)
            ra.values["威力"] = 14
            rb = copy.deepcopy(ra)
            rb.values["威力"] = 18
            fa.table("アイテム").rows.append(ra)
            fb.table("アイテム").rows.append(rb)
            next(r for r in fa.table("アイテム").rows if r.key == "IID_鉄の剣").values["威力"] = 10

            # Also add Support Effect group clash on Job.bin
            ja, jb = copy.deepcopy(v_job), copy.deepcopy(v_job)
            sg = next(g for g in v_job.table("支援効果").groups if g.name == "援護")
            ga = copy.deepcopy(sg)
            ga.name = "Tamper支援"
            ga.rows[0].values["物攻"] = 5
            gb_ = copy.deepcopy(sg)
            gb_.name = "Tamper支援"
            gb_.rows[0].values["物攻"] = 9
            ja.table("支援効果").groups.append(ga)
            jb.table("支援効果").groups.append(gb_)

            _write_bin_to(mod_a, "Item.bin", fa)
            _write_bin_to(mod_b, "Item.bin", fb)
            _write_bin_to(mod_a, "Job.bin", ja)
            _write_bin_to(mod_b, "Job.bin", jb)

            plan = mm.analyze_merge(van_dir, mod_a, mod_b)
            cid_it = mmbs.make_struct_conflict_id("GameData/Item.bin", "アイテム", "", "row", "IID_TAMPER")
            cid_sg = mmbs.make_struct_conflict_id("GameData/Job.bin", "支援効果", "Tamper支援", "group", "Tamper支援")
            self.assertEqual(set(plan.conflicts.keys()), {cid_it, cid_sg})

            orig_build = mm._build_merged_bin_for_export

            def _run_tamper_case(target_rel: str, mutator, choices_map: dict[str, str], expect_sub: str, tag: str) -> None:
                def _wrapped(rel_posix, *args, **kwargs):
                    blob, bf, manifest, werr = orig_build(rel_posix, *args, **kwargs)
                    if rel_posix == target_rel and werr is None and not manifest.omitted:
                        t_bf = gb.read_bin(blob)
                        mutator(t_bf)
                        blob = gb.write_bin(t_bf)
                        bf = gb.read_bin(blob)
                    return blob, bf, manifest, werr

                out_d = t / f"out_tamper_{tag}"
                out_d.mkdir()
                with mock.patch("mod_merge_export._build_merged_bin_for_export", side_effect=_wrapped):
                    with self.assertRaises(mm.MergeValidationError, msg=f"Tamper {tag} must fail") as cx:
                        mm.export_merge(plan, choices_map, out_d)
                self.assertIn(expect_sub, str(cx.exception))
                self.assertEqual(list(out_d.iterdir()), [])

            # Tamper 1: untouched vanilla field mutated
            _run_tamper_case(
                "GameData/Item.bin",
                lambda bf: next(r for r in bf.table("アイテム").rows if r.key == "IID_銀の剣").values.__setitem__("威力", 99),
                {cid_it: mm.CHOICE_A, cid_sg: mm.CHOICE_A},
                "回读核对失败",
                "untouched_field",
            )
            # Tamper 2: chosen structural record mutated
            _run_tamper_case(
                "GameData/Item.bin",
                lambda bf: next(r for r in bf.table("アイテム").rows if r.key == "IID_TAMPER").values.__setitem__("威力", 77),
                {cid_it: mm.CHOICE_A, cid_sg: mm.CHOICE_A},
                "IID_TAMPER",
                "chosen_record",
            )
            # Tamper 3: BASE-dropped (absent) record resurrected on disk
            _run_tamper_case(
                "GameData/Item.bin",
                lambda bf: bf.table("アイテム").rows.append(copy.deepcopy(ra)),
                {cid_it: mm.CHOICE_BASE, cid_sg: mm.CHOICE_A},
                "复活",
                "resurrect_dropped",
            )
            # Tamper 4: stage inside Support Effect group mutated
            _run_tamper_case(
                "GameData/Job.bin",
                lambda bf: next(g for g in bf.table("支援効果").groups if g.name == "Tamper支援").rows[3].values.__setitem__("物攻", 42),
                {cid_it: mm.CHOICE_A, cid_sg: mm.CHOICE_A},
                "Tamper支援",
                "support_stage",
            )

            # Tamper 5: Residual file on disk for omitted (reverted_paths) Job.bin (when sg=BASE)
            orig_write_staged = mm._write_staged_blob

            def _inject_omitted_residue(dest: Path, blob: bytes) -> None:
                orig_write_staged(dest, blob)
                if dest.name == "Item.bin":
                    stray = dest.parent / "Job.bin"
                    stray.write_bytes(gb.write_bin(v_job))

            out_res = t / "out_tamper_residue"
            out_res.mkdir()
            with mock.patch("mod_merge_export._write_staged_blob", side_effect=_inject_omitted_residue):
                with self.assertRaises(mm.MergeValidationError) as cx_res:
                    mm.export_merge(plan, {cid_it: mm.CHOICE_A, cid_sg: mm.CHOICE_BASE}, out_res)
            self.assertIn("残留", str(cx_res.exception))
            self.assertEqual(list(out_res.iterdir()), [])

            # Non-scoped table with IID_-like key MUST NOT open structural conflict resolution
            v_ns = _make_custom_vanilla(t / "ns_van", ("Item.bin",))
            ns_bf = gb.read_bin(v_ns / "GameData" / "Item.bin")
            # Modify `価値` table (kind=1, NOT in Phase 3D whitelist!) with IID_-prefixed keys
            vt_val = ns_bf.table("価値")
            ns_a_bf, ns_b_bf = copy.deepcopy(ns_bf), copy.deepcopy(ns_bf)
            vr_a = copy.deepcopy(vt_val.rows[0])
            vr_a.key = "IID_FAKE_VAL_CLASH"
            vr_a.values[vt_val.fields[0].unique_name] = 111
            vr_b = copy.deepcopy(vt_val.rows[0])
            vr_b.key = "IID_FAKE_VAL_CLASH"
            vr_b.values[vt_val.fields[0].unique_name] = 222
            ns_a_bf.table("価値").rows.append(vr_a)
            ns_b_bf.table("価値").rows.append(vr_b)
            nsa, nsb = t / "ns_a" / "romfs", t / "ns_b" / "romfs"
            _write_bin_to(nsa, "Item.bin", ns_a_bf)
            _write_bin_to(nsb, "Item.bin", ns_b_bf)
            p_ns = mm.analyze_merge(v_ns, nsa, nsb)
            self.assertEqual(p_ns.files["GameData/Item.bin"].strategy, "blocked")
            self.assertEqual(p_ns.conflict_count, 0)

            # Target overlap, cancellation & clean retry
            with self.assertRaises(mm.MergePathError):
                mm.export_merge(plan, {cid_it: mm.CHOICE_A, cid_sg: mm.CHOICE_A}, mod_a)
            cancel_ev = threading.Event()
            cancel_ev.set()
            out_can = t / "out_cancel"
            out_can.mkdir()
            with self.assertRaises(mm.MergeCancelledError):
                mm.export_merge(plan, {cid_it: mm.CHOICE_A, cid_sg: mm.CHOICE_A}, out_can, cancel_event=cancel_ev)
            self.assertEqual(list(out_can.iterdir()), [])
            # Clean retry into same empty dir succeeds
            res_ok = mm.export_merge(plan, {cid_it: mm.CHOICE_A, cid_sg: mm.CHOICE_BASE}, out_can)
            self.assertEqual(res_ok["written_count"], 1)
            self.assertIn("GameData/Job.bin", res_ok["reverted_paths"])

            # Legacy adapter default calls do NOT enable structural conflicts
            _, leg_info = ma.merge_bin_three_way(v_item, fa, fb, strict_identity=True)
            self.assertTrue(any(not c.get("resolvable", True) for c in leg_info["conflicts"]))

    def test_08_review_round1_p1_integrity_regressions(self) -> None:
        """Codex Round 1 Review P1-01..P1-04 regressions: case-variant Person, magic/asset/skill refs, DLC skill refs, multiset history."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)

            # --- P1-01: Lowercase vanilla `GameData/person.bin` must NOT bypass Person/Reliance coordination & serial dedup ---
            van_case = t / "p101_van"
            _make_custom_vanilla(van_case, ("Person.bin", "Reliance.bin"))
            p_orig = van_case / "GameData" / "Person.bin"
            p_tmp = van_case / "GameData" / "_tmp_person.bin"
            p_low = van_case / "GameData" / "person.bin"
            p_orig.rename(p_tmp)
            p_tmp.rename(p_low)

            vp = gb.read_bin(p_low)
            pa, pb = copy.deepcopy(vp), copy.deepcopy(vp)
            pt_a, pt_b = pa.table("個人"), pb.table("個人")
            er_p = max(r.excel_row for r in pt_a.rows) + 1
            r_ca = _clone_flat_row(pt_a, "PID_カイ", "PID_CLASH", idx=len(pt_a.rows), excel_row=er_p)
            r_ca.values["通し番号"] = 42
            r_ca.values["支援関係"] = "RID_無し"
            r_ca.values["HP"] = 30
            r_cb = copy.deepcopy(r_ca)
            r_cb.values["HP"] = 35
            r_cb.values["通し番号"] = 43
            r_ex = _clone_flat_row(pt_b, "PID_カイ", "PID_EXTRA", idx=len(pt_b.rows) + 1, excel_row=er_p + 1)
            r_ex.values["通し番号"] = 42
            r_ex.values["支援関係"] = "RID_無し"
            pt_a.rows.append(r_ca)
            pt_b.rows.append(r_cb)
            pt_b.rows.append(r_ex)

            ma_c, mb_c = t / "p101_a" / "romfs", t / "p101_b" / "romfs"
            _write_bin_to(ma_c, "Person.bin", pa)
            _write_bin_to(mb_c, "Person.bin", pb)

            plan_c = mm.analyze_merge(van_case, ma_c, mb_c)
            p_canon = next((k for k in plan_c.files if k.lower() == "gamedata/person.bin"), None)
            self.assertIsNotNone(p_canon)
            self.assertEqual(plan_c.files[p_canon].category, "person_reliance")
            self.assertEqual(plan_c.blocker_count, 0)
            cid_clash = mmbs.make_struct_conflict_id(p_canon, "個人", "", "row", "PID_CLASH")
            self.assertIn(cid_clash, plan_c.conflicts)

            out_c = t / "p101_out"
            out_c.mkdir()
            res_c = mm.export_merge(plan_c, {cid_clash: mm.CHOICE_A}, out_c)
            self.assertEqual(res_c["person_slot_remaps"], {"PID_EXTRA": {"from": 42, "to": 43}})
            rb_p = gb.read_bin(out_c / "romfs" / p_canon)
            ser_map = {r.key: r.values["通し番号"] for r in rb_p.table("個人").rows if r.key in ("PID_CLASH", "PID_EXTRA")}
            self.assertEqual(ser_map, {"PID_CLASH": 42, "PID_EXTRA": 43})

            # --- P1-02: Abandoned new IID/PID referenced by 強制魔法/除外魔法, アセット流用/オリジナル, Skill 強制装備/召喚対象 ---
            van_p102 = t / "p102_van"
            _make_custom_vanilla(van_p102, ("Item.bin", "Person.bin", "Skill.bin"))
            vi = gb.read_bin(van_p102 / "GameData" / "Item.bin")
            vp2 = gb.read_bin(van_p102 / "GameData" / "Person.bin")
            vs2 = gb.read_bin(van_p102 / "GameData" / "Skill.bin")

            ia2, ib2 = copy.deepcopy(vi), copy.deepcopy(vi)
            er_i = max(r.excel_row for r in ia2.table("アイテム").rows) + 1
            ri_a = _clone_flat_row(ia2.table("アイテム"), "IID_鉄の剣", "IID_P3D_MAGIC", idx=len(ia2.table("アイテム").rows), excel_row=er_i)
            ri_a.values["威力"] = 11
            ri_b = copy.deepcopy(ri_a)
            ri_b.values["威力"] = 22
            ia2.table("アイテム").rows.append(ri_a)
            ib2.table("アイテム").rows.append(ri_b)

            pa2, pb2 = copy.deepcopy(vp2), copy.deepcopy(vp2)
            kai_a = next(r for r in pa2.table("個人").rows if r.key == "PID_カイ")
            kai_a.values["強制魔法"] = ["IID_P3D_MAGIC"]
            kai_a.values["除外魔法"] = ["IID_P3D_MAGIC"]
            er_p2 = max(r.excel_row for r in pa2.table("個人").rows) + 1
            rp_a = _clone_flat_row(pa2.table("個人"), "PID_カイ", "PID_P3D_ASSET", idx=len(pa2.table("個人").rows), excel_row=er_p2)
            rp_a.values["通し番号"] = 0
            rp_a.values["支援関係"] = "RID_無し"
            rp_a.values["HP"] = 18
            rp_b = copy.deepcopy(rp_a)
            rp_b.values["HP"] = 24
            pa2.table("個人").rows.append(rp_a)
            pb2.table("個人").rows.append(rp_b)
            kai_a.values["アセット流用"] = "PID_P3D_ASSET"

            sa2 = copy.deepcopy(vs2)
            sa2.table("スキル").rows[2].values["強制装備"] = "IID_P3D_MAGIC"
            sa2.table("スキル").rows[2].values["召喚対象"] = "PID_P3D_ASSET"

            ma2, mb2 = t / "p102_a" / "romfs", t / "p102_b" / "romfs"
            _write_bin_to(ma2, "Item.bin", ia2)
            _write_bin_to(mb2, "Item.bin", ib2)
            _write_bin_to(ma2, "Person.bin", pa2)
            _write_bin_to(mb2, "Person.bin", pb2)
            _write_bin_to(ma2, "Skill.bin", sa2)

            plan_102 = mm.analyze_merge(van_p102, ma2, mb2)
            cid_mag = mmbs.make_struct_conflict_id("GameData/Item.bin", "アイテム", "", "row", "IID_P3D_MAGIC")
            cid_ast = mmbs.make_struct_conflict_id("GameData/Person.bin", "個人", "", "row", "PID_P3D_ASSET")
            self.assertIn(cid_mag, plan_102.conflicts)
            self.assertIn(cid_ast, plan_102.conflicts)

            out_102 = t / "p102_out"
            out_102.mkdir()
            with self.assertRaises(mm.MergeValidationError) as ctx_102:
                mm.export_merge(plan_102, {cid_mag: mm.CHOICE_BASE, cid_ast: mm.CHOICE_BASE}, out_102)
            msg_102 = str(ctx_102.exception)
            self.assertIn("強制魔法", msg_102)
            self.assertIn("除外魔法", msg_102)
            self.assertIn("アセット流用", msg_102)
            self.assertIn("強制装備", msg_102)
            self.assertIn("召喚対象", msg_102)
            self.assertEqual(list(out_102.iterdir()), [])
            res_102_ok = mm.export_merge(plan_102, {cid_mag: mm.CHOICE_A, cid_ast: mm.CHOICE_A}, out_102)
            self.assertEqual(res_102_ok["written_count"], 3)

            # --- P1-03: DLC Item_P0.bin & Skill_P0.bin must NOT bypass skill reverse-reference validation ---
            if (VAN_GD / "Item_P0.bin").is_file() and (VAN_GD / "Skill_P0.bin").is_file():
                van_p103 = t / "p103_van"
                _make_custom_vanilla(van_p103, ("Skill.bin", "Skill_P0.bin", "Item.bin", "Item_P0.bin"))
                vs3 = gb.read_bin(van_p103 / "GameData" / "Skill.bin")
                vip0 = gb.read_bin(van_p103 / "GameData" / "Item_P0.bin")
                vsp0 = gb.read_bin(van_p103 / "GameData" / "Skill_P0.bin")

                sa3, sb3 = copy.deepcopy(vs3), copy.deepcopy(vs3)
                er_s = max(r.excel_row for r in sa3.table("スキル").rows) + 1
                rs_a = _clone_flat_row(sa3.table("スキル"), sa3.table("スキル").rows[2].key, "SID_P3D_DLC", idx=len(sa3.table("スキル").rows), excel_row=er_s)
                rs_a.values["習得優先"] = 11
                rs_b = copy.deepcopy(rs_a)
                rs_b.values["習得優先"] = 22
                sa3.table("スキル").rows.append(rs_a)
                sb3.table("スキル").rows.append(rs_b)

                ip0_a = copy.deepcopy(vip0)
                ip0_a.table("アイテム").rows[0].values["装備スキル"] = ["SID_P3D_DLC"]
                sp0_a = copy.deepcopy(vsp0)
                sp0_a.table("スキル").rows[0].values["必要スキル"] = [["SID_P3D_DLC"]]

                ma3, mb3 = t / "p103_a" / "romfs", t / "p103_b" / "romfs"
                _write_bin_to(ma3, "Skill.bin", sa3)
                _write_bin_to(mb3, "Skill.bin", sb3)
                _write_bin_to(ma3, "Item_P0.bin", ip0_a)
                _write_bin_to(ma3, "Skill_P0.bin", sp0_a)

                plan_103 = mm.analyze_merge(van_p103, ma3, mb3)
                cid_dlc = mmbs.make_struct_conflict_id("GameData/Skill.bin", "スキル", "", "row", "SID_P3D_DLC")
                self.assertIn(cid_dlc, plan_103.conflicts)
                out_103 = t / "p103_out"
                out_103.mkdir()
                with self.assertRaises(mm.MergeValidationError) as ctx_103:
                    mm.export_merge(plan_103, {cid_dlc: mm.CHOICE_BASE}, out_103)
                msg_103 = str(ctx_103.exception)
                self.assertIn("Item_P0.bin", msg_103)
                self.assertIn("Skill_P0.bin", msg_103)
                self.assertIn("SID_P3D_DLC", msg_103)
                self.assertEqual(list(out_103.iterdir()), [])
                res_103_ok = mm.export_merge(plan_103, {cid_dlc: mm.CHOICE_A}, out_103)
                self.assertEqual(res_103_ok["written_count"], 3)

            # --- P1-04: Historical invalid reference exemption must NOT cover newly added duplicate invalid refs ---
            van_p104 = t / "p104_van"
            _make_custom_vanilla(van_p104, ("Item.bin", "Person.bin", "Reliance.bin"))
            vi4 = gb.read_bin(van_p104 / "GameData" / "Item.bin")
            shop_g = vi4.table("店").groups[0]
            self.assertGreaterEqual(len(shop_g.rows), 2)
            shop_g.rows[0].values["アイテム"] = "IID_HIST_X"
            (van_p104 / "GameData" / "Item.bin").write_bytes(gb.write_bin(vi4))

            vr4 = gb.read_bin(van_p104 / "GameData" / "Reliance.bin")
            sp_tbl = vr4.table("特殊支援")
            self.assertGreaterEqual(len(sp_tbl.rows), 2)
            sp_tbl.rows[0].values["対象１"] = "PID_HIST_BAD"
            (van_p104 / "GameData" / "Reliance.bin").write_bytes(gb.write_bin(vr4))

            ia4, ib4 = copy.deepcopy(vi4), copy.deepcopy(vi4)
            er_i4 = max(r.excel_row for r in ia4.table("アイテム").rows) + 1
            rx_a = _clone_flat_row(ia4.table("アイテム"), "IID_鉄の剣", "IID_HIST_X", idx=len(ia4.table("アイテム").rows), excel_row=er_i4)
            rx_a.values["威力"] = 10
            rx_b = copy.deepcopy(rx_a)
            rx_b.values["威力"] = 20
            ia4.table("アイテム").rows.append(rx_a)
            ib4.table("アイテム").rows.append(rx_b)
            ib4.table("店").groups[0].rows[1].values["アイテム"] = "IID_HIST_X"

            ma4, mb4 = t / "p104_a" / "romfs", t / "p104_b" / "romfs"
            _write_bin_to(ma4, "Item.bin", ia4)
            _write_bin_to(mb4, "Item.bin", ib4)

            plan_104 = mm.analyze_merge(van_p104, ma4, mb4)
            cid_hx = mmbs.make_struct_conflict_id("GameData/Item.bin", "アイテム", "", "row", "IID_HIST_X")
            self.assertIn(cid_hx, plan_104.conflicts)
            out_104 = t / "p104_out"
            out_104.mkdir()
            with self.assertRaises(mm.MergeValidationError) as ctx_104:
                mm.export_merge(plan_104, {cid_hx: mm.CHOICE_BASE}, out_104)
            self.assertIn("IID_HIST_X", str(ctx_104.exception))
            self.assertEqual(list(out_104.iterdir()), [])

            rb4 = copy.deepcopy(vr4)
            rb4.table("特殊支援").rows[1].values["対象１"] = "PID_HIST_BAD"
            ma4r, mb4r = t / "p104r_a" / "romfs", t / "p104r_b" / "romfs"
            _write_bin_to(mb4r, "Reliance.bin", rb4)
            ma4r.mkdir(parents=True, exist_ok=True)
            plan_104r = mm.analyze_merge(van_p104, ma4r, mb4r)
            out_104r = t / "p104r_out"
            out_104r.mkdir()
            with self.assertRaises(mm.MergeValidationError) as ctx_104r:
                mm.export_merge(plan_104r, {}, out_104r)
            self.assertIn("PID_HIST_BAD", str(ctx_104r.exception))
            self.assertEqual(list(out_104r.iterdir()), [])

    def test_09_review_round1_p2_p3_regressions(self) -> None:
        """Codex Round 1 Review P2-01..P2-04 & P3-01 regressions: serial swap-invariance + preview, independent readback, copy idx guard, header_extra, support meta events."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)

            # --- P2-01: Person serial allocation is A/B-swap-invariant, updates live preview, and returns export details ---
            van_p201 = t / "p201_van"
            _make_custom_vanilla(van_p201, ("Person.bin", "Reliance.bin"))
            vp = gb.read_bin(van_p201 / "GameData" / "Person.bin")
            pa, pb = copy.deepcopy(vp), copy.deepcopy(vp)
            er_p = max(r.excel_row for r in pa.table("個人").rows) + 1
            r_ca = _clone_flat_row(pa.table("個人"), "PID_カイ", "PID_CLASH", idx=len(pa.table("個人").rows), excel_row=er_p)
            r_ca.values["通し番号"] = 42
            r_ca.values["支援関係"] = "RID_無し"
            r_ca.values["HP"] = 30
            r_cb = copy.deepcopy(r_ca)
            r_cb.values["通し番号"] = 43
            r_cb.values["HP"] = 35
            r_ex = _clone_flat_row(pb.table("個人"), "PID_カイ", "PID_EXTRA", idx=len(pb.table("個人").rows) + 1, excel_row=er_p + 1)
            r_ex.values["通し番号"] = 42
            r_ex.values["支援関係"] = "RID_無し"
            pa.table("個人").rows.append(r_ca)
            pb.table("個人").rows.append(r_cb)
            pb.table("個人").rows.append(r_ex)

            ma_1, mb_1 = t / "p201_a" / "romfs", t / "p201_b" / "romfs"
            _write_bin_to(ma_1, "Person.bin", pa)
            _write_bin_to(mb_1, "Person.bin", pb)

            plan_ab = mm.analyze_merge(van_p201, ma_1, mb_1)
            plan_ba = mm.analyze_merge(van_p201, mb_1, ma_1)
            cid_p = mmbs.make_struct_conflict_id("GameData/Person.bin", "個人", "", "row", "PID_CLASH")
            self.assertEqual(mm.compute_effective_person_slot_remaps(plan_ab, {}), {})
            self.assertEqual(
                mm.compute_effective_person_slot_remaps(plan_ab, {cid_p: mm.CHOICE_A}),
                {"PID_EXTRA": {"from": 42, "to": 43}},
            )
            self.assertEqual(mm.compute_effective_person_slot_remaps(plan_ab, {cid_p: mm.CHOICE_BASE}), {})
            self.assertEqual(
                mm.compute_effective_person_slot_remaps(plan_ba, {cid_p: mm.CHOICE_B}),
                {"PID_EXTRA": {"from": 42, "to": 43}},
            )

            out_ab, out_ba = t / "p201_out_ab", t / "p201_out_ba"
            out_ab.mkdir()
            out_ba.mkdir()
            res_ab = mm.export_merge(plan_ab, {cid_p: mm.CHOICE_A}, out_ab)
            res_ba = mm.export_merge(plan_ba, {cid_p: mm.CHOICE_B}, out_ba)
            self.assertEqual(res_ab["person_slot_remaps"], {"PID_EXTRA": {"from": 42, "to": 43}})
            self.assertEqual(res_ba["person_slot_remaps"], {"PID_EXTRA": {"from": 42, "to": 43}})
            for out_d in (out_ab, out_ba):
                rb = gb.read_bin(out_d / "romfs" / "GameData" / "Person.bin")
                smap = {r.key: r.values["通し番号"] for r in rb.table("個人").rows if r.key in ("PID_CLASH", "PID_EXTRA")}
                self.assertEqual(smap, {"PID_CLASH": 42, "PID_EXTRA": 43})

            # --- P2-02: Fault-inject builder to pick wrong source BEFORE BinBuildManifest -> independent readback MUST catch ---
            van_item = gb.read_bin(VAN_GD / "Item.bin")
            ia_f, ib_f = copy.deepcopy(van_item), copy.deepcopy(van_item)
            er_f = max(r.excel_row for r in ia_f.table("アイテム").rows) + 1
            rf_a = _clone_flat_row(ia_f.table("アイテム"), "IID_鉄の剣", "IID_FAULT_TEST", idx=len(ia_f.table("アイテム").rows), excel_row=er_f)
            rf_a.values["威力"] = 10
            rf_b = copy.deepcopy(rf_a)
            rf_b.values["威力"] = 20
            ia_f.table("アイテム").rows.append(rf_a)
            ib_f.table("アイテム").rows.append(rf_b)
            ma_f, mb_f = t / "p202_a" / "romfs", t / "p202_b" / "romfs"
            _write_bin_to(ma_f, "Item.bin", ia_f)
            _write_bin_to(mb_f, "Item.bin", ib_f)
            plan_f = mm.analyze_merge(ROOT, ma_f, mb_f)
            cid_f = mmbs.make_struct_conflict_id("GameData/Item.bin", "アイテム", "", "row", "IID_FAULT_TEST")

            orig_flat_merge = mmbs.merge_structural_flat_table

            def _faulty_flat_merge(*args, **kwargs):
                res = orig_flat_merge(*args, **kwargs)
                for row in res:
                    if row.key == "IID_FAULT_TEST":
                        row.values["威力"] = 20
                return res

            out_f = t / "p202_out"
            out_f.mkdir()
            with mock.patch.object(mmbs, "merge_structural_flat_table", side_effect=_faulty_flat_merge):
                with self.assertRaises(mm.MergeValidationError) as ctx_f:
                    mm.export_merge(plan_f, {cid_f: mm.CHOICE_A}, out_f)
            self.assertIn("独立决策回读核对失败", str(ctx_f.exception))
            self.assertEqual(list(out_f.iterdir()), [])

            # --- P2-03: Single-side copy fast-path MUST rebuild & renumber duplicate container idx ---
            ia_idx = copy.deepcopy(van_item)
            iron_row = next(r for r in ia_idx.table("アイテム").rows if r.key == "IID_鉄の剣")
            bad_row = copy.deepcopy(iron_row)
            bad_row.key = "IID_BADIDX"
            bad_row.values["ID"] = "IID_BADIDX"
            bad_row.idx = iron_row.idx
            bad_row.excel_row = max(r.excel_row for r in ia_idx.table("アイテム").rows) + 1
            ia_idx.table("アイテム").rows.append(bad_row)

            ma_idx, mb_idx = t / "p203_a" / "romfs", t / "p203_b" / "romfs"
            _write_bin_to(ma_idx, "Item.bin", ia_idx)
            mb_idx.mkdir(parents=True, exist_ok=True)
            plan_idx = mm.analyze_merge(ROOT, ma_idx, mb_idx)
            self.assertEqual((plan_idx.conflict_count, plan_idx.blocker_count), (0, 0))
            out_idx = t / "p203_out"
            out_idx.mkdir()
            mm.export_merge(plan_idx, {}, out_idx)
            rb_idx = gb.read_bin(out_idx / "romfs" / "GameData" / "Item.bin")
            rows_idx = rb_idx.table("アイテム").rows
            self.assertEqual([r.idx for r in rows_idx], list(range(len(rows_idx))))
            self.assertNotEqual(
                next(r.idx for r in rows_idx if r.key == "IID_鉄の剣"),
                next(r.idx for r in rows_idx if r.key == "IID_BADIDX"),
            )

            # --- P2-04: BIN header_extra divergence across sources MUST block symmetrically (no silent drop) ---
            van_job = gb.read_bin(VAN_GD / "Job.bin")
            ja_h, jb_h = copy.deepcopy(van_job), copy.deepcopy(van_job)
            er_j = max(r.excel_row for r in ja_h.table("兵種").rows) + 1
            rj_a = _clone_flat_row(ja_h.table("兵種"), "JID_闘士", "JID_HDR_CLASH", idx=len(ja_h.table("兵種").rows), excel_row=er_j)
            rj_a.values["下級職"] = rj_a.values["上級職"] = rj_a.values["下馬先"] = ""
            rj_a.values["最大HP"] = 40
            rj_b = copy.deepcopy(rj_a)
            rj_b.values["最大HP"] = 50
            ja_h.table("兵種").rows.append(rj_a)
            jb_h.table("兵種").rows.append(rj_b)
            jb_h.header_extra = (0, 1, 0, 88)

            ma_h, mb_h = t / "p204_a" / "romfs", t / "p204_b" / "romfs"
            _write_bin_to(ma_h, "Job.bin", ja_h)
            _write_bin_to(mb_h, "Job.bin", jb_h)
            p_hab = mm.analyze_merge(ROOT, ma_h, mb_h)
            p_hba = mm.analyze_merge(ROOT, mb_h, ma_h)
            self.assertGreaterEqual(p_hab.blocker_count, 1)
            self.assertGreaterEqual(p_hba.blocker_count, 1)
            self.assertTrue(any("文件头附加字段" in b.reason for b in p_hab.blockers))
            self.assertTrue(any("文件头附加字段" in b.reason for b in p_hba.blockers))

            # --- P3-01: Support effect metadata-only changes (excel_row) MUST emit auto-merge preview items ---
            ja_m = copy.deepcopy(van_job)
            st_m = ja_m.table("支援効果")
            target_grp = next(g for g in st_m.groups if g.name != "無し" and g.rows)
            orig_g_erow = target_grp.excel_row
            orig_r_erow = target_grp.rows[0].excel_row
            target_grp.excel_row = orig_g_erow + 100
            target_grp.rows[0].excel_row = orig_r_erow + 100

            ma_m, mb_m = t / "p301_a" / "romfs", t / "p301_b" / "romfs"
            _write_bin_to(ma_m, "Job.bin", ja_m)
            mb_m.mkdir(parents=True, exist_ok=True)
            plan_m = mm.analyze_merge(ROOT, ma_m, mb_m)
            self.assertEqual((plan_m.conflict_count, plan_m.blocker_count), (0, 0))
            self.assertGreaterEqual(plan_m.auto_count, 2)
            meta_fields = {it.field for it in plan_m.items if it.kind == "auto" and it.table == "支援効果"}
            self.assertTrue(any("excel_row" in f for f in meta_fields), f"missing support meta events: {meta_fields}")
            out_m = t / "p301_out"
            out_m.mkdir()
            res_m = mm.export_merge(plan_m, {}, out_m)
            self.assertEqual(res_m["written_count"], 1)
            rb_m = gb.read_bin(out_m / "romfs" / "GameData" / "Job.bin")
            rb_g = next(g for g in rb_m.table("支援効果").groups if g.name == target_grp.name)
            self.assertEqual(rb_g.excel_row, orig_g_erow + 100)
            self.assertEqual(rb_g.rows[0].excel_row, orig_r_erow + 100)

    def test_10_review_round2_p1_p2_regressions(self) -> None:
        """Codex Round 2 Review P1-01..P1-02 & P2-01..P2-05 regressions."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)

            # --- P1-01: Reliance.bin スカウト.必要アイテム & トビヤススカウト.渡す飲み物 IID checks ---
            van_r1 = t / "r2_p101_van"
            _make_custom_vanilla(van_r1, ("Item.bin", "Person.bin", "Reliance.bin"))
            vi1 = gb.read_bin(van_r1 / "GameData" / "Item.bin")
            vr1 = gb.read_bin(van_r1 / "GameData" / "Reliance.bin")

            ia1, ib1 = copy.deepcopy(vi1), copy.deepcopy(vi1)
            er_i1 = max(r.excel_row for r in ia1.table("アイテム").rows) + 1
            ri_a = _clone_flat_row(ia1.table("アイテム"), "IID_鉄の剣", "IID_P3D_SCOUT", idx=len(ia1.table("アイテム").rows), excel_row=er_i1)
            ri_a.values["威力"] = 10
            ri_b = copy.deepcopy(ri_a)
            ri_b.values["威力"] = 20
            ia1.table("アイテム").rows.append(ri_a)
            ib1.table("アイテム").rows.append(ri_b)

            ra1 = copy.deepcopy(vr1)
            ra1.table("スカウト").rows[0].values["必要アイテム"] = "IID_P3D_SCOUT"
            ra1.table("トビヤススカウト").rows[0].values["渡す飲み物"] = ["IID_P3D_SCOUT"]

            ma1, mb1 = t / "r2_p101_a" / "romfs", t / "r2_p101_b" / "romfs"
            _write_bin_to(ma1, "Item.bin", ia1)
            _write_bin_to(mb1, "Item.bin", ib1)
            _write_bin_to(ma1, "Reliance.bin", ra1)

            plan_r1 = mm.analyze_merge(van_r1, ma1, mb1)
            cid_sc = mmbs.make_struct_conflict_id("GameData/Item.bin", "アイテム", "", "row", "IID_P3D_SCOUT")
            self.assertIn(cid_sc, plan_r1.conflicts)
            out_r1 = t / "r2_p101_out"
            out_r1.mkdir()
            with self.assertRaises(mm.MergeValidationError) as ctx_r1:
                mm.export_merge(plan_r1, {cid_sc: mm.CHOICE_BASE}, out_r1)
            msg_r1 = str(ctx_r1.exception)
            self.assertIn("スカウト", msg_r1)
            self.assertIn("必要アイテム", msg_r1)
            self.assertIn("トビヤススカウト", msg_r1)
            self.assertIn("渡す飲み物", msg_r1)
            self.assertIn("IID_P3D_SCOUT", msg_r1)
            self.assertEqual(list(out_r1.iterdir()), [])
            # Re-select A -> succeeds
            res_r1_ok = mm.export_merge(plan_r1, {cid_sc: mm.CHOICE_A}, out_r1)
            self.assertEqual(res_r1_ok["written_count"], 2)

            # Deleted vanilla IID referenced by unmodified Reliance.bin (スカウト.必要アイテム) -> blocked!
            # Same-batch unlink in Reliance.bin -> succeeds!
            van_r1d = t / "r2_p101d_van"
            _make_custom_vanilla(van_r1d, ("Item.bin", "Person.bin", "Reliance.bin"))
            vi1d = gb.read_bin(van_r1d / "GameData" / "Item.bin")
            vr1d = gb.read_bin(van_r1d / "GameData" / "Reliance.bin")
            iso_iid = "IID_ISO_RELIANCE_DEL"
            nr_d = _clone_flat_row(vi1d.table("アイテム"), "IID_鉄の剣", iso_iid, idx=len(vi1d.table("アイテム").rows), excel_row=max(r.excel_row for r in vi1d.table("アイテム").rows) + 1)
            nr_d.values["錬成先"] = nr_d.values["錬成素材"] = nr_d.values["修理素材"] = nr_d.values["変換先"] = ""
            vi1d.table("アイテム").rows.append(nr_d)
            (van_r1d / "GameData" / "Item.bin").write_bytes(gb.write_bin(vi1d))
            vr1d.table("スカウト").rows[0].values["必要アイテム"] = iso_iid
            (van_r1d / "GameData" / "Reliance.bin").write_bytes(gb.write_bin(vr1d))

            ia1d = copy.deepcopy(vi1d)
            ia1d.table("アイテム").rows = [r for r in ia1d.table("アイテム").rows if r.key != iso_iid]
            ma1d, mb1d = t / "r2_p101d_a" / "romfs", t / "r2_p101d_b" / "romfs"
            _write_bin_to(ma1d, "Item.bin", ia1d)
            mb1d.mkdir(parents=True, exist_ok=True)
            plan_r1d = mm.analyze_merge(van_r1d, ma1d, mb1d)
            out_r1d = t / "r2_p101d_out"
            out_r1d.mkdir()
            with self.assertRaises(mm.MergeValidationError) as ctx_r1d:
                mm.export_merge(plan_r1d, {}, out_r1d)
            self.assertIn("Reliance.bin", str(ctx_r1d.exception))
            self.assertIn(iso_iid, str(ctx_r1d.exception))
            # Unlink in same batch -> succeeds!
            ra1d = copy.deepcopy(vr1d)
            ra1d.table("スカウト").rows[0].values["必要アイテム"] = ""
            _write_bin_to(ma1d, "Reliance.bin", ra1d)
            plan_r1d_ok = mm.analyze_merge(van_r1d, ma1d, mb1d)
            res_r1d_ok = mm.export_merge(plan_r1d_ok, {}, out_r1d)
            self.assertEqual(res_r1d_ok["written_count"], 2)

            # --- P1-02: Job.bin array historical invalid ref must use multiset count (2nd duplicate MUST fail) ---
            van_j2 = t / "r2_p102_van"
            _make_custom_vanilla(van_j2, ("Item.bin", "Job.bin", "Skill.bin", "Person.bin"))
            vj2 = gb.read_bin(van_j2 / "GameData" / "Job.bin")
            vi2 = gb.read_bin(van_j2 / "GameData" / "Item.bin")
            job0 = next(r for r in vj2.table("兵種").rows if r.key == "JID_無職")
            job0.values["専用装備"] = ["IID_JOB_HIST"]
            job0.values["所持スキル"] = ["SID_JOB_HIST"]
            job0.values["CC禁止キャラ"] = ["PID_JOB_HIST"]
            (van_j2 / "GameData" / "Job.bin").write_bytes(gb.write_bin(vj2))

            ia2, ib2 = copy.deepcopy(vi2), copy.deepcopy(vi2)
            er_i2 = max(r.excel_row for r in ia2.table("アイテム").rows) + 1
            rj_ia = _clone_flat_row(ia2.table("アイテム"), "IID_鉄の剣", "IID_JOB_HIST", idx=len(ia2.table("アイテム").rows), excel_row=er_i2)
            rj_ia.values["威力"] = 10
            rj_ib = copy.deepcopy(rj_ia)
            rj_ib.values["威力"] = 20
            ia2.table("アイテム").rows.append(rj_ia)
            ib2.table("アイテム").rows.append(rj_ib)

            ja2 = copy.deepcopy(vj2)
            ja2_row = next(r for r in ja2.table("兵種").rows if r.key == "JID_無職")
            ja2_row.values["専用装備"] = ["IID_JOB_HIST", "IID_JOB_HIST"]
            ja2_row.values["所持スキル"] = ["SID_JOB_HIST", "SID_JOB_HIST"]
            ja2_row.values["CC禁止キャラ"] = ["PID_JOB_HIST", "PID_JOB_HIST"]

            ma2, mb2 = t / "r2_p102_a" / "romfs", t / "r2_p102_b" / "romfs"
            _write_bin_to(ma2, "Item.bin", ia2)
            _write_bin_to(mb2, "Item.bin", ib2)
            _write_bin_to(ma2, "Job.bin", ja2)

            plan_j2 = mm.analyze_merge(van_j2, ma2, mb2)
            cid_jh = mmbs.make_struct_conflict_id("GameData/Item.bin", "アイテム", "", "row", "IID_JOB_HIST")
            out_j2 = t / "r2_p102_out"
            out_j2.mkdir()
            with self.assertRaises(mm.MergeValidationError) as ctx_j2:
                mm.export_merge(plan_j2, {cid_jh: mm.CHOICE_BASE}, out_j2)
            msg_j2 = str(ctx_j2.exception)
            self.assertIn("専用装備", msg_j2)
            self.assertIn("所持スキル", msg_j2)
            self.assertIn("CC禁止キャラ", msg_j2)
            self.assertEqual(list(out_j2.iterdir()), [])

            # --- P2-01: Reliance.bin header_extra symmetric single-side preservation + cross-source block ---
            van_rh = t / "r2_p201_van"
            _make_custom_vanilla(van_rh, ("Person.bin", "Reliance.bin"))
            vrh = gb.read_bin(van_rh / "GameData" / "Reliance.bin")
            vrh_mod = copy.deepcopy(vrh)
            vrh_mod.header_extra = (0, 1, 0, 88)
            ma_rh, mb_rh = t / "r2_p201_a" / "romfs", t / "r2_p201_b" / "romfs"
            _write_bin_to(ma_rh, "Reliance.bin", vrh)
            _write_bin_to(mb_rh, "Reliance.bin", vrh_mod)

            for order_name, da, db in (("ab", ma_rh, mb_rh), ("ba", mb_rh, ma_rh)):
                pl_rh = mm.analyze_merge(van_rh, da, db)
                self.assertEqual((pl_rh.conflict_count, pl_rh.blocker_count), (0, 0), order_name)
                self.assertGreaterEqual(pl_rh.auto_count, 1, order_name)
                out_rh = t / f"r2_p201_out_{order_name}"
                out_rh.mkdir()
                res_rh = mm.export_merge(pl_rh, {}, out_rh)
                self.assertEqual(res_rh["written_count"], 1, order_name)
                rb_rh = gb.read_bin(out_rh / "romfs" / "GameData" / "Reliance.bin")
                self.assertEqual(tuple(rb_rh.header_extra), (0, 1, 0, 88), order_name)

            # Cross-source Reliance.bin divergence (A edits row, B edits header_extra) -> block both orders!
            vrh_a2 = copy.deepcopy(vrh)
            sp_r = vrh_a2.table("特殊支援").rows[0]
            for k, v in sp_r.values.items():
                if isinstance(v, int) and not isinstance(v, bool):
                    sp_r.values[k] = v + 1
                    break
            ma_rh2, mb_rh2 = t / "r2_p201x_a" / "romfs", t / "r2_p201x_b" / "romfs"
            _write_bin_to(ma_rh2, "Reliance.bin", vrh_a2)
            _write_bin_to(mb_rh2, "Reliance.bin", vrh_mod)
            p_rhx_ab = mm.analyze_merge(van_rh, ma_rh2, mb_rh2)
            p_rhx_ba = mm.analyze_merge(van_rh, mb_rh2, ma_rh2)
            self.assertGreaterEqual(p_rhx_ab.blocker_count, 1)
            self.assertGreaterEqual(p_rhx_ba.blocker_count, 1)
            self.assertTrue(any("header_extra" in b.reason for b in p_rhx_ab.blockers))
            self.assertTrue(any("header_extra" in b.reason for b in p_rhx_ba.blockers))

            # --- P2-02: Same-value BOTH-added PID_C=42 + A-added PID_D=42 MUST NOT mask Mod A's duplicate 42 ---
            van_p202 = t / "r2_p202_van"
            _make_custom_vanilla(van_p202, ("Person.bin", "Reliance.bin"))
            vp202 = gb.read_bin(van_p202 / "GameData" / "Person.bin")
            pa202, pb202 = copy.deepcopy(vp202), copy.deepcopy(vp202)
            er_p202 = max(r.excel_row for r in pa202.table("個人").rows) + 1
            rc = _clone_flat_row(pa202.table("個人"), "PID_カイ", "PID_C_BOTH", idx=len(pa202.table("個人").rows), excel_row=er_p202)
            rc.values["通し番号"] = 42
            rc.values["支援関係"] = "RID_無し"
            rd = _clone_flat_row(pa202.table("個人"), "PID_カイ", "PID_D_ONLY_A", idx=len(pa202.table("個人").rows) + 1, excel_row=er_p202 + 1)
            rd.values["通し番号"] = 42
            rd.values["支援関係"] = "RID_無し"
            pa202.table("個人").rows.append(copy.deepcopy(rc))
            pa202.table("個人").rows.append(rd)
            pb202.table("個人").rows.append(copy.deepcopy(rc))
            ma202, mb202 = t / "r2_p202_a" / "romfs", t / "r2_p202_b" / "romfs"
            _write_bin_to(ma202, "Person.bin", pa202)
            _write_bin_to(mb202, "Person.bin", pb202)
            plan_202 = mm.analyze_merge(van_p202, ma202, mb202)
            self.assertGreaterEqual(plan_202.blocker_count, 1)
            self.assertEqual(plan_202.person_slot_remaps, {})

            # --- P2-03: Job.bin tracks absent DLC Item_P0.bin / Skill_P0.bin so post-analysis addition triggers stale drift ---
            if (VAN_GD / "Item_P0.bin").is_file():
                van_p203 = t / "r2_p203_van"
                _make_custom_vanilla(van_p203, ("Job.bin", "Item.bin"))
                vj3 = gb.read_bin(van_p203 / "GameData" / "Job.bin")
                ja3 = copy.deepcopy(vj3)
                next(r for r in ja3.table("兵種").rows if r.key == "JID_闘士").values["専用装備"] = ["IID_NEW_P0"]
                ma3, mb3 = t / "r2_p203_a" / "romfs", t / "r2_p203_b" / "romfs"
                _write_bin_to(ma3, "Job.bin", ja3)
                mb3.mkdir(parents=True, exist_ok=True)
                plan_203 = mm.analyze_merge(van_p203, ma3, mb3)
                self.assertIn("GameData/Item_P0.bin", plan_203.tracked_absent_companions)
                self.assertIn("GameData/Skill_P0.bin", plan_203.tracked_absent_companions)
                # Add Item_P0.bin after analysis -> MUST report drift & raise MergeStaleInputError!
                ip0 = gb.read_bin(VAN_GD / "Item_P0.bin")
                nr_p0 = _clone_flat_row(ip0.table("アイテム"), ip0.table("アイテム").rows[0].key, "IID_NEW_P0", idx=len(ip0.table("アイテム").rows), excel_row=max(r.excel_row for r in ip0.table("アイテム").rows) + 1)
                ip0.table("アイテム").rows.append(nr_p0)
                (van_p203 / "GameData" / "Item_P0.bin").write_bytes(gb.write_bin(ip0))
                drifts_203 = mm.verify_inputs_unchanged(plan_203)
                self.assertTrue(any("Item_P0.bin" in d for d in drifts_203), drifts_203)
                out_203 = t / "r2_p203_out"
                out_203.mkdir()
                with self.assertRaises(mm.MergeStaleInputError):
                    mm.export_merge(plan_203, {}, out_203)

            # --- P2-04: Abandoning new SID must NOT false-block vanilla historical invalid SID OR plain text `名前` ---
            van_p204 = t / "r2_p204_van"
            _make_custom_vanilla(van_p204, ("Skill.bin", "Item.bin"))
            vi4 = gb.read_bin(van_p204 / "GameData" / "Item.bin")
            vs4 = gb.read_bin(van_p204 / "GameData" / "Skill.bin")
            vi4.table("アイテム").rows[0].values["装備スキル"] = ["SID_HIST_VAN"]
            vi4.table("アイテム").rows[1].values["名前"] = "SID_PLAIN_TEXT_LABEL"
            (van_p204 / "GameData" / "Item.bin").write_bytes(gb.write_bin(vi4))

            sa4, sb4 = copy.deepcopy(vs4), copy.deepcopy(vs4)
            er_s4 = max(r.excel_row for r in sa4.table("スキル").rows) + 1
            for offset, sid_name in enumerate(("SID_HIST_VAN", "SID_PLAIN_TEXT_LABEL")):
                rs_a = _clone_flat_row(sa4.table("スキル"), sa4.table("スキル").rows[2].key, sid_name, idx=len(sa4.table("スキル").rows) + offset, excel_row=er_s4 + offset)
                rs_a.values["習得優先"] = 10
                rs_b = copy.deepcopy(rs_a)
                rs_b.values["習得優先"] = 20
                sa4.table("スキル").rows.append(rs_a)
                sb4.table("スキル").rows.append(rs_b)

            ma4, mb4 = t / "r2_p204_a" / "romfs", t / "r2_p204_b" / "romfs"
            _write_bin_to(ma4, "Skill.bin", sa4)
            _write_bin_to(mb4, "Skill.bin", sb4)
            plan_204 = mm.analyze_merge(van_p204, ma4, mb4)
            cid_sh = mmbs.make_struct_conflict_id("GameData/Skill.bin", "スキル", "", "row", "SID_HIST_VAN")
            cid_st = mmbs.make_struct_conflict_id("GameData/Skill.bin", "スキル", "", "row", "SID_PLAIN_TEXT_LABEL")
            out_204 = t / "r2_p204_out"
            out_204.mkdir()
            res_204 = mm.export_merge(plan_204, {cid_sh: mm.CHOICE_BASE, cid_st: mm.CHOICE_BASE}, out_204)
            self.assertEqual(res_204["written_count"], 0)
            self.assertIn("GameData/Skill.bin", res_204["reverted_paths"])

            # --- P2-05: Effective auto_remap items track live choices identically to export ---
            van_p205 = t / "r2_p205_van"
            _make_custom_vanilla(van_p205, ("Person.bin", "Reliance.bin"))
            vp5 = gb.read_bin(van_p205 / "GameData" / "Person.bin")
            pa5, pb5 = copy.deepcopy(vp5), copy.deepcopy(vp5)
            er_p5 = max(r.excel_row for r in pa5.table("個人").rows) + 1
            ra1 = _clone_flat_row(pa5.table("個人"), "PID_カイ", "PID_AUTO1", idx=len(pa5.table("個人").rows), excel_row=er_p5)
            ra1.values["通し番号"] = 42
            ra1.values["支援関係"] = "RID_無し"
            ra2 = _clone_flat_row(pb5.table("個人"), "PID_カイ", "PID_AUTO2", idx=len(pb5.table("個人").rows), excel_row=er_p5 + 1)
            ra2.values["通し番号"] = 42
            ra2.values["支援関係"] = "RID_無し"
            rc_a = _clone_flat_row(pa5.table("個人"), "PID_カイ", "PID_CLASH_43", idx=len(pa5.table("個人").rows) + 1, excel_row=er_p5 + 2)
            rc_a.values["通し番号"] = 43
            rc_a.values["支援関係"] = "RID_無し"
            rc_a.values["HP"] = 30
            rc_b = copy.deepcopy(rc_a)
            rc_b.values["通し番号"] = 0
            rc_b.values["HP"] = 35
            pa5.table("個人").rows.extend([ra1, rc_a])
            pb5.table("個人").rows.extend([ra2, rc_b])
            ma5, mb5 = t / "r2_p205_a" / "romfs", t / "r2_p205_b" / "romfs"
            _write_bin_to(ma5, "Person.bin", pa5)
            _write_bin_to(mb5, "Person.bin", pb5)

            plan_205 = mm.analyze_merge(van_p205, ma5, mb5)
            cid_c43 = mmbs.make_struct_conflict_id("GameData/Person.bin", "個人", "", "row", "PID_CLASH_43")
            items_init, _f_init, rm_init = mm.build_effective_items_for_choices(plan_205, {})
            self.assertEqual(rm_init, {"PID_AUTO2": {"from": 42, "to": 43}})
            self.assertEqual(
                [it.auto_result for it in items_init if it.status == "auto_remap"],
                [43],
            )
            items_a, _f_a, rm_a = mm.build_effective_items_for_choices(plan_205, {cid_c43: mm.CHOICE_A})
            self.assertEqual(rm_a, {"PID_AUTO2": {"from": 42, "to": 44}})
            self.assertEqual(
                [it.auto_result for it in items_a if it.status == "auto_remap"],
                [44],
            )
            out_205 = t / "r2_p205_out"
            out_205.mkdir()
            res_205 = mm.export_merge(plan_205, {cid_c43: mm.CHOICE_A}, out_205)
            self.assertEqual(res_205["person_slot_remaps"], {"PID_AUTO2": {"from": 42, "to": 44}})
            rb_205 = gb.read_bin(out_205 / "romfs" / "GameData" / "Person.bin")
            smap_205 = {
                r.key: r.values["通し番号"]
                for r in rb_205.table("個人").rows
                if r.key in ("PID_AUTO1", "PID_AUTO2", "PID_CLASH_43")
            }
            self.assertEqual(smap_205, {"PID_AUTO1": 42, "PID_CLASH_43": 43, "PID_AUTO2": 44})

    def test_11_review_round3_dispos_ai_and_header_preview(self) -> None:
        """Codex Round 3 Review P1-01 (Dispos AI PID/IID/SID args + compound + history + non-ref) & P3-01 (header_extra A/B preview)."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)

            # --- P1-01: Dispos/*.bin AI behavior argument references (IID, PID, SID, compound, unmodified, unlink, history, non-ref) ---
            sc13 = VAN_GD / "Dispos" / "SC13_11.bin"
            scxx = VAN_GD / "Dispos" / "SCXX_04.bin"
            sc00 = VAN_GD / "Dispos" / "SC00_12.bin"
            if sc13.is_file() and scxx.is_file() and sc00.is_file():
                # 1) Abandoned new IID_Probe referenced by SC13_11.bin AI_AT_ItemHolder & AI_MV_ItemHolder -> blocked, re-select A succeeds!
                van_d1 = t / "r3_d1_van"
                _make_custom_vanilla(van_d1, ("Item.bin", "Dispos/SC13_11.bin"))
                vi = gb.read_bin(van_d1 / "GameData" / "Item.bin")
                vd = gb.read_bin(van_d1 / "GameData" / "Dispos" / "SC13_11.bin")

                ia, ib = copy.deepcopy(vi), copy.deepcopy(vi)
                er_i = max(r.excel_row for r in ia.table("アイテム").rows) + 1
                ri_a = _clone_flat_row(ia.table("アイテム"), "IID_鉄の剣", "IID_Probe", idx=len(ia.table("アイテム").rows), excel_row=er_i)
                ri_a.values["威力"] = 10
                ri_b = copy.deepcopy(ri_a)
                ri_b.values["威力"] = 20
                ia.table("アイテム").rows.append(ri_a)
                ib.table("アイテム").rows.append(ri_b)

                da = copy.deepcopy(vd)
                r0 = da.table("配置").groups[0].rows[0]
                r0.values["攻撃"] = "AI_AT_ItemHolder"
                r0.values["攻撃引数"] = "IID_Probe"
                r0.values["移動"] = "AI_MV_ItemHolder"
                r0.values["移動引数"] = "IID_Probe"
                # Also put a non-ref behavior row holding "IID_Probe" text to verify non-ref args are NOT false-blocked
                if len(da.table("配置").groups[0].rows) >= 2:
                    r1 = da.table("配置").groups[0].rows[1]
                    r1.values["攻撃"] = "AI_AT_Attack"
                    r1.values["攻撃引数"] = "IID_Probe"

                ma1, mb1 = t / "r3_d1_a" / "romfs", t / "r3_d1_b" / "romfs"
                _write_bin_to(ma1, "Item.bin", ia)
                _write_bin_to(mb1, "Item.bin", ib)
                _write_bin_to(ma1, "Dispos/SC13_11.bin", da)

                plan_d1 = mm.analyze_merge(van_d1, ma1, mb1)
                cid_i = mmbs.make_struct_conflict_id("GameData/Item.bin", "アイテム", "", "row", "IID_Probe")
                out_d1 = t / "r3_d1_out"
                out_d1.mkdir()
                with self.assertRaises(mm.MergeValidationError) as ctx_d1:
                    mm.export_merge(plan_d1, {cid_i: mm.CHOICE_BASE}, out_d1)
                msg_d1 = str(ctx_d1.exception)
                self.assertIn("攻撃引数", msg_d1)
                self.assertIn("移動引数", msg_d1)
                self.assertIn("IID_Probe", msg_d1)
                self.assertEqual(list(out_d1.iterdir()), [])
                # Re-select A -> succeeds!
                res_d1_ok = mm.export_merge(plan_d1, {cid_i: mm.CHOICE_A}, out_d1)
                self.assertEqual(res_d1_ok["written_count"], 2)

                # Same-batch unlink (clear AI args on r0 while keeping non-ref r1) + BASE -> succeeds!
                da_un = copy.deepcopy(da)
                da_un.table("配置").groups[0].rows[0].values["攻撃"] = ""
                da_un.table("配置").groups[0].rows[0].values["攻撃引数"] = ""
                da_un.table("配置").groups[0].rows[0].values["移動"] = ""
                da_un.table("配置").groups[0].rows[0].values["移動引数"] = ""
                _write_bin_to(ma1, "Dispos/SC13_11.bin", da_un)
                plan_d1_un = mm.analyze_merge(van_d1, ma1, mb1)
                out_d1_un = t / "r3_d1_un_out"
                out_d1_un.mkdir()
                res_d1_un = mm.export_merge(plan_d1_un, {cid_i: mm.CHOICE_BASE}, out_d1_un)
                self.assertIn("GameData/Item.bin", res_d1_un["reverted_paths"])

                # 2) Abandoned new PID_Probe referenced by SCXX_04.bin AI_AT_ExcludePerson & compound AI_MV_Person_SCXX_04 ("PID_Probe,3")
                van_d2 = t / "r3_d2_van"
                _make_custom_vanilla(van_d2, ("Person.bin", "Reliance.bin", "Dispos/SCXX_04.bin"))
                vp = gb.read_bin(van_d2 / "GameData" / "Person.bin")
                vdx = gb.read_bin(van_d2 / "GameData" / "Dispos" / "SCXX_04.bin")
                pa, pb = copy.deepcopy(vp), copy.deepcopy(vp)
                er_p = max(r.excel_row for r in pa.table("個人").rows) + 1
                rp_a = _clone_flat_row(pa.table("個人"), "PID_カイ", "PID_Probe", idx=len(pa.table("個人").rows), excel_row=er_p)
                rp_a.values["通し番号"] = 0
                rp_a.values["支援関係"] = "RID_無し"
                rp_a.values["HP"] = 20
                rp_b = copy.deepcopy(rp_a)
                rp_b.values["HP"] = 25
                pa.table("個人").rows.append(rp_a)
                pb.table("個人").rows.append(rp_b)

                dx_a = copy.deepcopy(vdx)
                rx0 = dx_a.table("配置").groups[0].rows[0]
                rx0.values["攻撃"] = "AI_AT_ExcludePerson"
                rx0.values["攻撃引数"] = "PID_Probe"
                rx0.values["移動"] = "AI_MV_Person_SCXX_04"
                rx0.values["移動引数"] = "PID_Probe,3"

                ma2, mb2 = t / "r3_d2_a" / "romfs", t / "r3_d2_b" / "romfs"
                _write_bin_to(ma2, "Person.bin", pa)
                _write_bin_to(mb2, "Person.bin", pb)
                _write_bin_to(ma2, "Dispos/SCXX_04.bin", dx_a)

                plan_d2 = mm.analyze_merge(van_d2, ma2, mb2)
                cid_p = mmbs.make_struct_conflict_id("GameData/Person.bin", "個人", "", "row", "PID_Probe")
                out_d2 = t / "r3_d2_out"
                out_d2.mkdir()
                with self.assertRaises(mm.MergeValidationError) as ctx_d2:
                    mm.export_merge(plan_d2, {cid_p: mm.CHOICE_BASE}, out_d2)
                msg_d2 = str(ctx_d2.exception)
                self.assertIn("攻撃引数", msg_d2)
                self.assertIn("移動引数", msg_d2)
                self.assertIn("PID_Probe", msg_d2)
                self.assertEqual(list(out_d2.iterdir()), [])
                res_d2_ok = mm.export_merge(plan_d2, {cid_p: mm.CHOICE_A}, out_d2)
                self.assertEqual(res_d2_ok["written_count"], 2)

                # 3) Deleted vanilla IID / PID / SID referenced ONLY by unmodified vanilla Dispos/*.bin AI args (including compound!)
                van_d3 = t / "r3_d3_van"
                _make_custom_vanilla(
                    van_d3,
                    ("Item.bin", "Person.bin", "Reliance.bin", "Skill.bin", "Dispos/SC13_11.bin", "Dispos/SCXX_04.bin", "Dispos/SC00_12.bin"),
                )
                vi3 = gb.read_bin(van_d3 / "GameData" / "Item.bin")
                vp3 = gb.read_bin(van_d3 / "GameData" / "Person.bin")
                vs3 = gb.read_bin(van_d3 / "GameData" / "Skill.bin")
                vd_i = gb.read_bin(van_d3 / "GameData" / "Dispos" / "SC13_11.bin")
                vd_p = gb.read_bin(van_d3 / "GameData" / "Dispos" / "SCXX_04.bin")
                vd_s = gb.read_bin(van_d3 / "GameData" / "Dispos" / "SC00_12.bin")

                iso_i, iso_p, iso_s = "IID_ISO_AI_DEL", "PID_ISO_AI_DEL", "SID_ISO_AI_DEL"
                ni3 = _clone_flat_row(vi3.table("アイテム"), "IID_鉄の剣", iso_i, idx=len(vi3.table("アイテム").rows), excel_row=max(r.excel_row for r in vi3.table("アイテム").rows) + 1)
                ni3.values["錬成先"] = ni3.values["錬成素材"] = ni3.values["修理素材"] = ni3.values["変換先"] = ""
                vi3.table("アイテム").rows.append(ni3)
                np3 = _clone_flat_row(vp3.table("個人"), "PID_カイ", iso_p, idx=len(vp3.table("個人").rows), excel_row=max(r.excel_row for r in vp3.table("個人").rows) + 1)
                np3.values["通し番号"] = 0
                np3.values["支援関係"] = "RID_無し"
                vp3.table("個人").rows.append(np3)
                ns3 = _clone_flat_row(vs3.table("スキル"), vs3.table("スキル").rows[2].key, iso_s, idx=len(vs3.table("スキル").rows), excel_row=max(r.excel_row for r in vs3.table("スキル").rows) + 1)
                vs3.table("スキル").rows.append(ns3)
                (van_d3 / "GameData" / "Item.bin").write_bytes(gb.write_bin(vi3))
                (van_d3 / "GameData" / "Person.bin").write_bytes(gb.write_bin(vp3))
                (van_d3 / "GameData" / "Skill.bin").write_bytes(gb.write_bin(vs3))

                vd_i.table("配置").groups[0].rows[0].values["攻撃"] = "AI_AT_ItemHolder"
                vd_i.table("配置").groups[0].rows[0].values["攻撃引数"] = iso_i
                vd_p.table("配置").groups[0].rows[0].values["移動"] = "AI_MV_Person_SCXX_04"
                vd_p.table("配置").groups[0].rows[0].values["移動引数"] = f"{iso_p},3"
                vd_s.table("配置").groups[0].rows[0].values["攻撃"] = "AI_AT_LedaArtsAttack"
                vd_s.table("配置").groups[0].rows[0].values["攻撃引数"] = f"2, 2, {iso_s}"
                (van_d3 / "GameData" / "Dispos" / "SC13_11.bin").write_bytes(gb.write_bin(vd_i))
                (van_d3 / "GameData" / "Dispos" / "SCXX_04.bin").write_bytes(gb.write_bin(vd_p))
                (van_d3 / "GameData" / "Dispos" / "SC00_12.bin").write_bytes(gb.write_bin(vd_s))

                ia3 = copy.deepcopy(vi3)
                ia3.table("アイテム").rows = [r for r in ia3.table("アイテム").rows if r.key != iso_i]
                pa3 = copy.deepcopy(vp3)
                pa3.table("個人").rows = [r for r in pa3.table("個人").rows if r.key != iso_p]
                sa3 = copy.deepcopy(vs3)
                sa3.table("スキル").rows = [r for r in sa3.table("スキル").rows if r.key != iso_s]

                ma3, mb3 = t / "r3_d3_a" / "romfs", t / "r3_d3_b" / "romfs"
                _write_bin_to(ma3, "Item.bin", ia3)
                _write_bin_to(ma3, "Person.bin", pa3)
                _write_bin_to(ma3, "Skill.bin", sa3)
                mb3.mkdir(parents=True, exist_ok=True)
                plan_d3 = mm.analyze_merge(van_d3, ma3, mb3)
                out_d3 = t / "r3_d3_out"
                out_d3.mkdir()
                with self.assertRaises(mm.MergeValidationError) as ctx_d3:
                    mm.export_merge(plan_d3, {}, out_d3)
                msg_d3 = str(ctx_d3.exception)
                self.assertIn(iso_i, msg_d3)
                self.assertIn(iso_p, msg_d3)
                self.assertIn(iso_s, msg_d3)
                self.assertEqual(list(out_d3.iterdir()), [])

                # 4) Historical invalid AI arg preserved when reverting abandoned new PID to BASE
                van_d4 = t / "r3_d4_van"
                _make_custom_vanilla(van_d4, ("Person.bin", "Reliance.bin", "Dispos/SCXX_04.bin"))
                vd4 = gb.read_bin(van_d4 / "GameData" / "Dispos" / "SCXX_04.bin")
                vd4.table("配置").groups[0].rows[0].values["攻撃"] = "AI_AT_ExcludePerson"
                vd4.table("配置").groups[0].rows[0].values["攻撃引数"] = "PID_HIST_AI"
                (van_d4 / "GameData" / "Dispos" / "SCXX_04.bin").write_bytes(gb.write_bin(vd4))
                vp4 = gb.read_bin(van_d4 / "GameData" / "Person.bin")
                pa4, pb4 = copy.deepcopy(vp4), copy.deepcopy(vp4)
                er4 = max(r.excel_row for r in pa4.table("個人").rows) + 1
                r4a = _clone_flat_row(pa4.table("個人"), "PID_カイ", "PID_HIST_AI", idx=len(pa4.table("個人").rows), excel_row=er4)
                r4a.values["通し番号"] = 0
                r4a.values["支援関係"] = "RID_無し"
                r4a.values["HP"] = 10
                r4b = copy.deepcopy(r4a)
                r4b.values["HP"] = 20
                pa4.table("個人").rows.append(r4a)
                pb4.table("個人").rows.append(r4b)
                ma4, mb4 = t / "r3_d4_a" / "romfs", t / "r3_d4_b" / "romfs"
                _write_bin_to(ma4, "Person.bin", pa4)
                _write_bin_to(mb4, "Person.bin", pb4)
                # Touch Dispos row 1 harmlessly so SCXX_04.bin goes through Step 9 modified Dispos validation
                vd4_a = copy.deepcopy(vd4)
                vd4_a.table("配置").groups[0].rows[0].values["レベル"] = int(vd4_a.table("配置").groups[0].rows[0].values["レベル"]) + 1
                _write_bin_to(ma4, "Dispos/SCXX_04.bin", vd4_a)
                plan_d4 = mm.analyze_merge(van_d4, ma4, mb4)
                cid_h4 = mmbs.make_struct_conflict_id("GameData/Person.bin", "個人", "", "row", "PID_HIST_AI")
                out_d4 = t / "r3_d4_out"
                out_d4.mkdir()
                res_d4 = mm.export_merge(plan_d4, {cid_h4: mm.CHOICE_BASE}, out_d4)
                self.assertEqual(res_d4["written_count"], 1)

            # --- P3-01: header_extra single-side A, single-side B, and both-same events populate a_val & b_val ---
            van_h = t / "r3_p301_van"
            _make_custom_vanilla(van_h, ("Person.bin", "Reliance.bin"))
            vrh = gb.read_bin(van_h / "GameData" / "Reliance.bin")
            orig_hdr = tuple(vrh.header_extra)
            mod_hdr = (0, 1, 0, 88)
            vrh_m = copy.deepcopy(vrh)
            vrh_m.header_extra = mod_hdr

            for case_name, a_bf, b_bf, exp_a, exp_b in (
                ("only_b", vrh, vrh_m, orig_hdr, mod_hdr),
                ("only_a", vrh_m, vrh, mod_hdr, orig_hdr),
                ("both_same", vrh_m, vrh_m, mod_hdr, mod_hdr),
            ):
                da_h, db_h = t / f"r3_h_{case_name}_a" / "romfs", t / f"r3_h_{case_name}_b" / "romfs"
                _write_bin_to(da_h, "Reliance.bin", a_bf)
                _write_bin_to(db_h, "Reliance.bin", b_bf)
                pl_h = mm.analyze_merge(van_h, da_h, db_h)
                hdr_items = [it for it in pl_h.items if it.field == "header_extra"]
                self.assertEqual(len(hdr_items), 1, case_name)
                hi = hdr_items[0]
                self.assertEqual(hi.base_val, orig_hdr, case_name)
                self.assertEqual(hi.a_val, exp_a, case_name)
                self.assertEqual(hi.b_val, exp_b, case_name)
                self.assertEqual(hi.auto_result, mod_hdr, case_name)


@unittest.skipUnless(_has_core_fixtures(), "Local GameData/*.bin vanilla fixtures required")
class BinStructureGuiTests(unittest.TestCase):
    """Section 5.7: Real ModMergeFrame GUI mixed-batch test with whole-row, whole-group, field, MSBT, terrain, face & retry."""

    def setUp(self) -> None:
        try:
            import tkinter as tk
            self._tk = tk
        except Exception as exc:
            self.skipTest(f"Tkinter unavailable: {exc}")

    def _fail_unexpected_modal(self, name: str):
        def _boom(*args, **kwargs):
            raise AssertionError(f"Unexpected modal dialog {name}: args={args}, kwargs={kwargs}")
        return _boom

    def _pump(self, root, secs: float = 0.05) -> None:
        flags = self._tk._tkinter.ALL_EVENTS | self._tk._tkinter.DONT_WAIT
        deadline = time.monotonic() + secs
        while time.monotonic() < deadline:
            for _ in range(32):
                if not root.tk.dooneevent(flags):
                    break
            time.sleep(0.01)

    def _wait_idle(self, root, frame, timeout: float = 30.0) -> None:
        flags = self._tk._tkinter.ALL_EVENTS | self._tk._tkinter.DONT_WAIT
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for _ in range(64):
                if not root.tk.dooneevent(flags):
                    break
            if not frame._analyzing and not frame._exporting:
                return
            time.sleep(0.02)
        self.fail("ModMergeFrame stayed busy past timeout")

    def test_07_gui_mixed_batch_structural_msbt_terrain_face_and_retry(self) -> None:
        """Mixed batch GUI: row + group + field + MSBT + terrain + resource, search, full-value, batch, ref error & retry."""
        try:
            root = self._tk.Tk()
            root.withdraw()
        except Exception as exc:
            self.skipTest(f"Tk display unavailable: {exc}")

        from mod_merge_ui import ModMergeFrame
        from mod_ui_theme import THEMES, apply_mod_theme

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            mod_a = t / "gui_a" / "romfs"
            mod_b = t / "gui_b" / "romfs"

            # 1) Item.bin: IID_Phase3D (same-key diff-add) + IID_鉄の剣 (del-vs-mod -> fails ref check if A chosen!)
            van_item = gb.read_bin(VAN_GD / "Item.bin")
            vt_it = van_item.table("アイテム")
            max_er = max(r.excel_row for r in vt_it.rows)
            ia, ib = copy.deepcopy(van_item), copy.deepcopy(van_item)
            ia.table("アイテム").rows = [r for r in ia.table("アイテム").rows if r.key != "IID_鉄の剣"]
            next(r for r in ib.table("アイテム").rows if r.key == "IID_鉄の剣").values["威力"] = 13
            ra = _clone_flat_row(vt_it, "IID_銀の剣", "IID_Phase3D", idx=len(vt_it.rows), excel_row=max_er + 1)
            ra.values["威力"] = 14
            rb = copy.deepcopy(ra)
            rb.values["威力"] = 18
            ia.table("アイテム").rows.append(ra)
            ib.table("アイテム").rows.append(rb)
            _write_bin_to(mod_a, "Item.bin", ia)
            _write_bin_to(mod_b, "Item.bin", ib)

            # 2) Job.bin: whole-group Phase3D支援 + ordinary field conflict on JID_闘士.移動
            van_job = gb.read_bin(VAN_GD / "Job.bin")
            ja, jb = copy.deepcopy(van_job), copy.deepcopy(van_job)
            next(r for r in ja.table("兵種").rows if r.key == "JID_闘士").values["移動"] = 6
            next(r for r in jb.table("兵種").rows if r.key == "JID_闘士").values["移動"] = 7
            sg = next(g for g in van_job.table("支援効果").groups if g.name == "援護")
            ga = copy.deepcopy(sg)
            ga.name = "Phase3D支援"
            ga.rows[0].values["物攻"] = 5
            gb_ = copy.deepcopy(sg)
            gb_.name = "Phase3D支援"
            gb_.rows[0].values["物攻"] = 8
            ja.table("支援効果").groups.append(ga)
            jb.table("支援効果").groups.append(gb_)
            _write_bin_to(mod_a, "Job.bin", ja)
            _write_bin_to(mod_b, "Job.bin", jb)

            # 3) MSBT conflict (if CNzh fixture exists)
            cnzh_dir = ROOT / "CNzh"
            sample_msbt = next(sorted(cnzh_dir.glob("*.msbt.zst")).__iter__(), None) if cnzh_dir.is_dir() else None
            if sample_msbt is not None:
                doc_a = msbt.load_doc_bytes(sample_msbt.read_bytes(), compressed=True)
                doc_b = msbt.load_doc_bytes(sample_msbt.read_bytes(), compressed=True)
                lbl0 = sorted(doc_a.labels)[0]
                doc_a.txt_entries[doc_a.labels[lbl0]] = "Phase3D文本A".encode("utf-8") + b"\x00"
                doc_b.txt_entries[doc_b.labels[lbl0]] = "Phase3D文本B".encode("utf-8") + b"\x00"
                (mod_a / "Msg" / "CNzh").mkdir(parents=True, exist_ok=True)
                (mod_b / "Msg" / "CNzh").mkdir(parents=True, exist_ok=True)
                (mod_a / "Msg" / "CNzh" / sample_msbt.name).write_bytes(msb.compress_msbt_doc(doc_a, level=3))
                (mod_b / "Msg" / "CNzh" / sample_msbt.name).write_bytes(msb.compress_msbt_doc(doc_b, level=3))

            # 4) Terrain conflict (if GameData/Terrains/*.txt fixture exists)
            terr_dir = VAN_GD / "Terrains"
            sample_terr = next(sorted(terr_dir.glob("*.txt")).__iter__(), None) if terr_dir.is_dir() else None
            if sample_terr is not None:
                td_a = json.loads(sample_terr.read_text(encoding="utf-8"))
                td_b = json.loads(sample_terr.read_text(encoding="utf-8"))
                td_a["unders"][0] = "TID_平地"
                td_b["unders"][0] = "TID_森"
                (mod_a / "GameData" / "Terrains").mkdir(parents=True, exist_ok=True)
                (mod_b / "GameData" / "Terrains").mkdir(parents=True, exist_ok=True)
                (mod_a / "GameData" / "Terrains" / sample_terr.name).write_text(json.dumps(td_a, ensure_ascii=False), encoding="utf-8")
                (mod_b / "GameData" / "Terrains" / sample_terr.name).write_text(json.dumps(td_b, ensure_ascii=False), encoding="utf-8")

            # 5) Face portrait conflict (if Layout/Textures/Face0.arc.zst exists)
            face0_p = ROOT / "Layout" / "Textures" / "Face0.arc.zst"
            if face0_p.is_file():
                f_van = mmf.parse_face_arc_strict(
                    face0_p.read_bytes(), rel_path="Layout/Textures/Face0.arc.zst", side_label="原版"
                )
                if len(f_van.bntx.texture_order) >= 3:
                    t0_n, t1_n, t2_n = f_van.bntx.texture_order[:3]
                    frozen_f = dict(f_van.bntx.texture_by_name)
                    from dataclasses import replace as _dc_replace
                    def _rebind(src_t: mmf.ParsedTexture, new_name: str) -> mmf.ParsedTexture:
                        return _dc_replace(src_t, name=new_name)
                    def _pack_f(t_list: list[mmf.ParsedTexture]) -> bytes:
                        bntx = mmf.build_bntx_lossless(f_van.bntx, t_list, rel_path="Layout/Textures/Face0.arc.zst")
                        ents = dict(f_van.other_entries)
                        ents[mmf.TARGET_BNTX_ENTRY] = bntx
                        sarc = mmf.build_sarc_lossless(
                            ents, align=f_van.sarc_align, sarc_version=f_van.sarc_version, hash_key=f_van.sarc_hash_key
                        )
                        return mmf._compress_zstd(sarc, level=1)
                    fa_list = [_rebind(frozen_f[t1_n], t0_n) if n == t0_n else frozen_f[n] for n in f_van.bntx.texture_order]
                    fb_list = [_rebind(frozen_f[t2_n], t0_n) if n == t0_n else frozen_f[n] for n in f_van.bntx.texture_order]
                    (mod_a / "Layout" / "Textures").mkdir(parents=True, exist_ok=True)
                    (mod_b / "Layout" / "Textures").mkdir(parents=True, exist_ok=True)
                    (mod_a / "Layout" / "Textures" / "Face0.arc.zst").write_bytes(_pack_f(fa_list))
                    (mod_b / "Layout" / "Textures" / "Face0.arc.zst").write_bytes(_pack_f(fb_list))

            # 6) Plain resource (A-only)
            (mod_a / "UI").mkdir(parents=True, exist_ok=True)
            (mod_a / "UI" / "phase3d_note.txt").write_bytes(b"hello_phase3d")

            # Simulate existing unsaved drafts in workbench (must stay untouched!)
            unsaved_drafts = ["道具编辑页（未保存草稿）"]
            apply_mod_theme(root, "dark")
            frame = ModMergeFrame(
                root,
                THEMES["dark"],
                lambda _msg: None,
                vanilla_dir=ROOT,
                active_mod_dir=mod_a,
                get_unsaved_parts=lambda: list(unsaved_drafts),
            )
            frame.pack(fill="both", expand=True)
            frame.on_shown()
            frame.set_mod_a(mod_a)
            frame.set_mod_b(mod_b)

            captured_errors: list[str] = []
            captured_infos: list[str] = []

            try:
                with (
                    mock.patch("mod_merge_ui.messagebox.showerror", side_effect=lambda title, msg, **kw: captured_errors.append(str(msg))),
                    mock.patch("mod_merge_ui.messagebox.showinfo", side_effect=lambda title, msg, **kw: captured_infos.append(str(msg))),
                    mock.patch("mod_merge_ui.messagebox.askokcancel", return_value=True),
                    mock.patch("mod_merge_ui.messagebox.askyesno", side_effect=self._fail_unexpected_modal("askyesno")),
                    mock.patch("mod_merge_ui.messagebox.showwarning", side_effect=self._fail_unexpected_modal("showwarning")),
                    mock.patch("mod_merge_ui.filedialog.askdirectory", side_effect=self._fail_unexpected_modal("askdirectory")),
                ):
                    self.assertTrue(frame.start_analysis())
                    self._wait_idle(root, frame, timeout=40.0)
                    self.assertEqual(captured_errors, [])
                    assert frame._plan is not None
                    self.assertEqual(frame._plan.blocker_count, 0)

                    cid_p3d = mmbs.make_struct_conflict_id("GameData/Item.bin", "アイテム", "", "row", "IID_Phase3D")
                    cid_iron = mmbs.make_struct_conflict_id("GameData/Item.bin", "アイテム", "", "row", "IID_鉄の剣")
                    cid_grp = mmbs.make_struct_conflict_id("GameData/Job.bin", "支援効果", "Phase3D支援", "group", "Phase3D支援")
                    self.assertIn(cid_p3d, frame._plan.conflicts)
                    self.assertIn(cid_iron, frame._plan.conflicts)
                    self.assertIn(cid_grp, frame._plan.conflicts)

                    # Search by conflict type "同 ID 异值新增" and "整个分组"
                    frame._keyword_var.set("同 ID 异值新增")
                    self._pump(root, 0.05)
                    self.assertIn(cid_p3d, frame.item_tree.get_children())
                    self.assertNotIn(cid_grp, frame.item_tree.get_children())

                    frame._keyword_var.set("整个分组")
                    self._pump(root, 0.05)
                    self.assertIn(cid_grp, frame.item_tree.get_children())
                    self.assertNotIn(cid_p3d, frame.item_tree.get_children())

                    # Select group conflict -> check inline detail & full-value popup
                    frame.item_tree.selection_set((cid_grp,))
                    frame._on_item_select()
                    det_txt = frame.detail_text.get("1.0", "end")
                    self.assertIn("同名分组异值新增", det_txt)
                    self.assertIn("选择影响预览", det_txt)
                    self.assertIn("物攻", det_txt)
                    full_win = frame._open_full_value_dialog()
                    self.assertIsNotNone(full_win)
                    assert full_win is not None
                    full_txt = full_win._detail_text.get("1.0", "end")
                    self.assertIn("完整记录与有效元数据", full_txt)
                    self.assertIn("excel_row", full_txt)
                    full_win.destroy()

                    # Clear search, enable 仅看冲突, resolve ONLY selected items (batch isolation!)
                    frame._keyword_var.set("")
                    frame._only_conflicts_var.set(True)
                    frame._refresh_item_tree()
                    self._pump(root, 0.05)

                    # Select cid_p3d and cid_grp ONLY -> apply CHOICE_B -> other conflicts remain unresolved!
                    frame.item_tree.selection_set((cid_p3d, cid_grp))
                    frame.apply_choice_to_selection(mm.CHOICE_B)
                    self.assertEqual(frame._choices.get(cid_p3d), mm.CHOICE_B)
                    self.assertEqual(frame._choices.get(cid_grp), mm.CHOICE_B)
                    self.assertNotIn(cid_iron, frame._choices)
                    self.assertEqual(str(frame._export_btn["state"]), "disabled")

                    # Undo selection clears only selected
                    frame.item_tree.selection_set((cid_p3d,))
                    frame.clear_choice_on_selection()
                    self.assertNotIn(cid_p3d, frame._choices)
                    self.assertEqual(frame._choices.get(cid_grp), mm.CHOICE_B)

                    # Filter to Job.bin so Item.bin conflicts are HIDDEN -> export button MUST stay disabled!
                    frame._selected_file_filter = "GameData/Job.bin"
                    frame._refresh_item_tree()
                    for cid_j in list(frame.item_tree.get_children()):
                        frame.item_tree.selection_set((cid_j,))
                        frame.apply_choice_to_selection(mm.CHOICE_B)
                    self.assertEqual(str(frame._export_btn["state"]), "disabled")

                    # Show all files & resolve remaining conflicts, deliberately choosing A (delete!) on IID_鉄の剣
                    frame._selected_file_filter = None
                    frame._refresh_item_tree()
                    for cid_all in list(frame._plan.conflicts):
                        if cid_all not in frame._choices:
                            frame.item_tree.selection_set((cid_all,))
                            ch = mm.CHOICE_A if cid_all == cid_iron else mm.CHOICE_B
                            frame.apply_choice_to_selection(ch)
                    self.assertEqual(str(frame._export_btn["state"]), "normal")

                    # Export 1: fails due to Iron Sword references -> choices MUST be preserved!
                    out_gui = t / "gui_out"
                    out_gui.mkdir()
                    with mock.patch("mod_merge_ui.filedialog.askdirectory", return_value=str(out_gui)):
                        self.assertTrue(frame.export_merged_romfs())
                    self._wait_idle(root, frame, timeout=40.0)
                    self.assertEqual(len(captured_errors), 1)
                    self.assertIn("IID_鉄の剣", captured_errors[0])
                    self.assertEqual(list(out_gui.iterdir()), [])
                    # All choices preserved for correction!
                    self.assertEqual(frame._choices.get(cid_iron), mm.CHOICE_A)
                    self.assertEqual(frame._choices.get(cid_p3d), mm.CHOICE_B)

                    # Fix ONLY IID_鉄の剣 to B (keep modified) and retry export -> succeeds!
                    frame.item_tree.selection_set((cid_iron,))
                    frame.apply_choice_to_selection(mm.CHOICE_B)
                    with mock.patch("mod_merge_ui.filedialog.askdirectory", return_value=str(out_gui)):
                        self.assertTrue(frame.export_merged_romfs())
                    self._wait_idle(root, frame, timeout=40.0)
                    self.assertEqual(len(captured_infos), 1)
                    self.assertTrue((out_gui / "romfs" / "GameData" / "Item.bin").is_file())
                    self.assertTrue((out_gui / "romfs" / "GameData" / "Job.bin").is_file())
                    self.assertTrue((out_gui / "romfs" / "UI" / "phase3d_note.txt").is_file())
                    # Workbench unsaved drafts untouched
                    self.assertEqual(unsaved_drafts, ["道具编辑页（未保存草稿）"])
            finally:
                frame.destroy()
                root.destroy()

    def test_08_gui_live_person_remap_sync(self) -> None:
        """Codex Round 2 P2-05 GUI: main table, detail pane, notice bar, and auto count stay in sync on choice/undo."""
        from mod_merge_ui import ModMergeFrame
        from mod_viewer import THEMES, apply_mod_theme

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            van_d = t / "gui_p205_van"
            _make_custom_vanilla(van_d, ("Person.bin", "Reliance.bin"))
            vp = gb.read_bin(van_d / "GameData" / "Person.bin")
            pa, pb = copy.deepcopy(vp), copy.deepcopy(vp)
            er = max(r.excel_row for r in pa.table("個人").rows) + 1
            ra1 = _clone_flat_row(pa.table("個人"), "PID_カイ", "PID_AUTO1", idx=len(pa.table("個人").rows), excel_row=er)
            ra1.values["通し番号"] = 42
            ra1.values["支援関係"] = "RID_無し"
            ra2 = _clone_flat_row(pb.table("個人"), "PID_カイ", "PID_AUTO2", idx=len(pb.table("個人").rows), excel_row=er + 1)
            ra2.values["通し番号"] = 42
            ra2.values["支援関係"] = "RID_無し"
            rc_a = _clone_flat_row(pa.table("個人"), "PID_カイ", "PID_CLASH_43", idx=len(pa.table("個人").rows) + 1, excel_row=er + 2)
            rc_a.values["通し番号"] = 43
            rc_a.values["支援関係"] = "RID_無し"
            rc_a.values["HP"] = 30
            rc_b = copy.deepcopy(rc_a)
            rc_b.values["通し番号"] = 0
            rc_b.values["HP"] = 35
            pa.table("個人").rows.extend([ra1, rc_a])
            pb.table("個人").rows.extend([ra2, rc_b])

            ma_d, mb_d = t / "gui_p205_a" / "romfs", t / "gui_p205_b" / "romfs"
            _write_bin_to(ma_d, "Person.bin", pa)
            _write_bin_to(mb_d, "Person.bin", pb)

            root = self._tk.Tk()
            root.withdraw()
            apply_mod_theme(root, "dark")
            frame = ModMergeFrame(
                root,
                THEMES["dark"],
                lambda _msg: None,
                vanilla_dir=van_d,
                active_mod_dir=ma_d,
            )
            frame.pack(fill="both", expand=True)
            frame.on_shown()
            frame.set_mod_a(ma_d)
            frame.set_mod_b(mb_d)
            try:
                with (
                    mock.patch("mod_merge_ui.messagebox.showerror", side_effect=self._fail_unexpected_modal("showerror")),
                    mock.patch("mod_merge_ui.messagebox.showinfo", side_effect=self._fail_unexpected_modal("showinfo")),
                    mock.patch("mod_merge_ui.messagebox.askyesno", side_effect=self._fail_unexpected_modal("askyesno")),
                    mock.patch("mod_merge_ui.messagebox.askokcancel", side_effect=self._fail_unexpected_modal("askokcancel")),
                    mock.patch("mod_merge_ui.messagebox.showwarning", side_effect=self._fail_unexpected_modal("showwarning")),
                    mock.patch("mod_merge_ui.filedialog.askdirectory", side_effect=self._fail_unexpected_modal("askdirectory")),
                ):
                    self.assertTrue(frame.start_analysis())
                    self._wait_idle(root, frame, timeout=40.0)
                    assert frame._plan is not None
                    cid_c43 = mmbs.make_struct_conflict_id("GameData/Person.bin", "個人", "", "row", "PID_CLASH_43")
                    remap_iid = json.dumps(["remap", "GameData/Person.bin", "PID_AUTO2"], ensure_ascii=False, separators=(",", ":"))

                    # Initially PID_AUTO2 remaps 42 -> 43 in main tree & notice bar
                    self.assertTrue(frame.item_tree.exists(remap_iid))
                    self.assertEqual(frame.item_tree.item(remap_iid, "values")[8], "43")
                    self.assertIn("42 → 43", str(frame._baseline_notice_lbl.cget("text")))

                    # Choose A for PID_CLASH_43 (serial 43) -> PID_AUTO2 immediately updates to 42 -> 44 everywhere!
                    frame.item_tree.selection_set((cid_c43,))
                    frame.apply_choice_to_selection(mm.CHOICE_A)
                    self._pump(root, 0.05)
                    self.assertEqual(frame.item_tree.item(remap_iid, "values")[8], "44")
                    self.assertIn("42 → 44", str(frame._baseline_notice_lbl.cget("text")))
                    frame.item_tree.selection_set((remap_iid,))
                    frame._on_item_select()
                    self.assertIn("44", frame.detail_text.get("1.0", "end"))

                    # Undo choice -> PID_AUTO2 reverts to 42 -> 43 immediately!
                    frame.item_tree.selection_set((cid_c43,))
                    frame.clear_choice_on_selection()
                    self._pump(root, 0.05)
                    self.assertEqual(frame.item_tree.item(remap_iid, "values")[8], "43")
                    self.assertIn("42 → 43", str(frame._baseline_notice_lbl.cget("text")))

                    # P3-02: Verify export confirm dialog uses dynamic auto_count (NOT stale plan.auto_count!)
                    # Build a 2nd scenario where initial plan has 0 remaps, choosing A triggers 1 new remap (+1 auto item)
                    pa2, pb2 = copy.deepcopy(vp), copy.deepcopy(vp)
                    r_a0 = _clone_flat_row(pa2.table("個人"), "PID_カイ", "PID_SOLO_42", idx=len(pa2.table("個人").rows), excel_row=er)
                    r_a0.values["通し番号"] = 42
                    r_a0.values["支援関係"] = "RID_無し"
                    r_c2a = _clone_flat_row(pa2.table("個人"), "PID_カイ", "PID_CLASH_42", idx=len(pa2.table("個人").rows) + 1, excel_row=er + 1)
                    r_c2a.values["通し番号"] = 0
                    r_c2a.values["支援関係"] = "RID_無し"
                    r_c2a.values["HP"] = 30
                    r_c2b = copy.deepcopy(r_c2a)
                    r_c2b.values["通し番号"] = 42
                    r_c2b.values["HP"] = 35
                    pa2.table("個人").rows.extend([r_a0, r_c2a])
                    pb2.table("個人").rows.append(r_c2b)
                    ma2, mb2 = t / "gui_p302_a" / "romfs", t / "gui_p302_b" / "romfs"
                    _write_bin_to(ma2, "Person.bin", pa2)
                    _write_bin_to(mb2, "Person.bin", pb2)

                    frame.set_mod_a(ma2)
                    frame.set_mod_b(mb2)
                    self.assertTrue(frame.start_analysis())
                    self._wait_idle(root, frame, timeout=40.0)
                    assert frame._plan is not None
                    base_auto = frame._plan.auto_count
                    cid_c42 = mmbs.make_struct_conflict_id("GameData/Person.bin", "個人", "", "row", "PID_CLASH_42")
                    frame.item_tree.selection_set((cid_c42,))
                    frame.apply_choice_to_selection(mm.CHOICE_B)  # Triggers PID_SOLO_42 remap 42 -> 43 (+1 auto item!)
                    self._pump(root, 0.05)
                    self.assertEqual(str(frame._sum_auto_lbl.cget("text")), f"自动合并项：{base_auto + 1}")

                    confirm_msgs: list[str] = []
                    out_confirm = t / "gui_p302_out"
                    out_confirm.mkdir()
                    with mock.patch(
                        "mod_merge_ui.messagebox.askokcancel",
                        side_effect=lambda title, msg, **kw: (confirm_msgs.append(str(msg)), False)[1],
                    ):
                        self.assertFalse(frame.export_merged_romfs(target_dir=out_confirm, run_async=False))
                    self.assertEqual(len(confirm_msgs), 1)
                    self.assertIn(f"自动合并 {base_auto + 1} 项", confirm_msgs[0])
            finally:
                frame.destroy()
                root.destroy()


if __name__ == "__main__":
    unittest.main()
