"""Phase 0 regression tests for Job.bin `ref` row-pointer handling across:
- gamedata_bin.py (read, write, strict validation, relocation, row expansion)
- g0_plan.py (ref canonicalization, diffing, merging, native DLL compatibility gate)
- mod_tool.py (independent raw-binary structural & ref verifier)
- merge_adapters.py (3-way merge of Job.bin with refs, groups, and added rows)
- mod_project.py (patch project extract & rebuild with Job.bin ref edits/additions)
"""
from __future__ import annotations

import copy
from pathlib import Path
import struct
import tempfile
import unittest

import g0_plan
import gamedata_bin as gb
import merge_adapters as ma
import mod_project as mp
import mod_tool as mt

HERE = Path(__file__).resolve().parent
GAMEDATA = HERE / "GameData"
VAN_JOB = GAMEDATA / "Job.bin"
MYMOD_ROOT = HERE / "myMod" / "mods" / "我画猪猪-主Mod"
MYMOD_JOB = MYMOD_ROOT / "g0-data" / "GameData" / "Job.bin"
MYMOD_JOB_PLAN = MYMOD_ROOT / "g0-data" / "GameData" / "Job.bin.plan"


def _find_job_table_raw_layout(raw: bytes) -> tuple[int, int, int, int, int]:
    """Return (rows_ptr, row_size, row_cnt, data_size, ptr_tbl_pos) for Job.bin :: 兵種."""
    _fs, ds, pc, sc = struct.unpack_from("<4I", raw, 0)
    ptr_tbl_pos = 32 + ds
    st = ptr_tbl_pos + pc * 8
    for s in range(sc):
        doff = struct.unpack_from("<I", raw, st + s * 8)[0]
        if doff < 32 or doff + 48 > ds:
            continue
        q4, q5 = struct.unpack_from("<QQ", raw, 32 + doff + 32)
        if q4 == doff - 32 and q4 + 32 <= ds:
            _kv, name_ptr, row_size, _fcnt, _fptr = struct.unpack_from("<QQIIQ", raw, 32 + q4)
            end = raw.find(b"\x00", 32 + name_ptr)
            if raw[32 + name_ptr:end].decode("utf-8") == "兵種":
                cnt = struct.unpack_from("<H", raw, 32 + doff + 18)[0]
                return q5, row_size, cnt, ds, ptr_tbl_pos
    raise AssertionError("Could not locate 兵種 table in raw Job.bin")


def _clone_job_row(
    tbl: gb.Table,
    template_key: str,
    new_key: str,
    *,
    overrides: dict | None = None,
) -> gb.Row:
    tmpl = next(r for r in tbl.rows if r.key == template_key)
    row = copy.deepcopy(tmpl)
    row.key = new_key
    row.idx = len(tbl.rows)
    row.excel_row = max(r.excel_row for r in tbl.rows) + 1
    if overrides:
        row.values.update(overrides)
    return row


@unittest.skipUnless(VAN_JOB.is_file(), "GameData/Job.bin not present")
class TestJobRefPhase0(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.van_raw = VAN_JOB.read_bytes()
        cls.van_meta = mt.verify_raw_bin_bytes(cls.van_raw)
        cls.van_bf = gb.read_bin(cls.van_raw)

    # ------------------------------------------------------------------
    # 1. Vanilla & myMod baseline + lossless 84/64/22 refs, 8 groups, 28 rides
    # ------------------------------------------------------------------
    def test_vanilla_job_roundtrip_preserves_all_refs_support_and_mounts(self) -> None:
        raw_tbl = self.van_meta["tables"]["兵種"]
        self.assertEqual(raw_tbl["row_count"], 137)
        self.assertEqual(raw_tbl["field_count"], 134)
        self.assertEqual(raw_tbl["ref_counts"], {"下級職": 84, "上級職": 64, "下馬先": 22})
        self.assertEqual(self.van_meta["tables"]["支援効果"]["group_count"], 8)
        self.assertEqual(self.van_meta["tables"]["乗り物"]["row_count"], 28)

        rt_raw = gb.write_bin(self.van_bf)
        self.assertEqual(mt.verify_bin_bytes(self.van_raw), [])
        self.assertEqual(mt.compare_raw_bin_structure(self.van_raw, rt_raw), [])

        rt_bf = gb.read_bin(rt_raw)
        self.assertEqual(gb.diff_bins(self.van_bf, rt_bf)["tables"], {})

        # Verify every single (source_jid, field) -> target_jid matches raw parser
        jt = rt_bf.table("兵種")
        assert jt is not None
        parsed_refs = {
            (r.key, fname): r.values[fname]
            for r in jt.rows
            for fname in ("下級職", "上級職", "下馬先")
            if r.values[fname]
        }
        self.assertEqual(parsed_refs, raw_tbl["refs"])

        # Verify 支援効果 (8 groups) and 乗り物 (28 rows) are intact
        st_van = self.van_bf.table("支援効果")
        st_rt = rt_bf.table("支援効果")
        assert st_van is not None and st_rt is not None
        self.assertEqual([g.name for g in st_rt.groups], [g.name for g in st_van.groups])
        self.assertEqual([len(g.rows) for g in st_rt.groups], [len(g.rows) for g in st_van.groups])

        rd_van = self.van_bf.table("乗り物")
        rd_rt = rt_bf.table("乗り物")
        assert rd_van is not None and rd_rt is not None
        self.assertEqual([r.key for r in rd_rt.rows], [r.key for r in rd_van.rows])

    @unittest.skipUnless(MYMOD_JOB.is_file() and MYMOD_JOB_PLAN.is_file(), "myMod Job.bin not present")
    def test_mymod_job_roundtrip_and_plan_compatibility(self) -> None:
        mod_raw = MYMOD_JOB.read_bytes()
        mod_meta = mt.verify_raw_bin_bytes(mod_raw)
        self.assertEqual(
            mod_meta["tables"]["兵種"]["ref_counts"],
            {"下級職": 84, "上級職": 64, "下馬先": 22},
        )
        self.assertEqual(mod_meta["tables"]["兵種"]["refs"], self.van_meta["tables"]["兵種"]["refs"])
        self.assertEqual(mt.verify_bin_bytes(mod_raw), [])

        mod_bf = gb.read_bin(mod_raw)
        diff = gb.diff_bins(self.van_bf, mod_bf)
        self.assertEqual(list(diff["tables"].keys()), ["兵種"])
        mods = diff["tables"]["兵種"]["modified"]
        self.assertEqual(len(mods), 7)
        for item in mods:
            self.assertEqual(item["changes"], {"不合格係数": {"from": 0, "to": -1}})

        # Scalar-only Job.bin edits pass G0 native compatibility and match existing Job.bin.plan byte-for-byte
        plan = g0_plan.plan_table(self.van_raw, mod_raw)
        self.assertEqual(g0_plan.check_g0_native_compatibility(self.van_raw, mod_raw, plan), [])
        encoded = g0_plan.encode_table_plan(plan)
        self.assertEqual(encoded, MYMOD_JOB_PLAN.read_bytes())

        merged_raw, info = g0_plan.merge_table(self.van_raw, mod_raw, plan)
        self.assertEqual(info["conflicts"], [])
        self.assertEqual(mt.compare_raw_bin_structure(mod_raw, merged_raw), [])
        self.assertEqual(gb.diff_bins(mod_bf, gb.read_bin(merged_raw))["tables"], {})

    # ------------------------------------------------------------------
    # 2. Normal edits, standalone ref edits, null ref, asymmetric refs, unknown enums
    # ------------------------------------------------------------------
    def test_normal_attribute_edit_preserves_all_refs(self) -> None:
        bf = copy.deepcopy(self.van_bf)
        jt = bf.table("兵種")
        st = bf.table("支援効果")
        rd = bf.table("乗り物")
        assert jt is not None and st is not None and rd is not None
        fighter = next(r for r in jt.rows if r.key == "JID_闘士")
        fighter.values["HP"] += 5
        fighter.values["移動#2"] = 2
        fighter.values["所持スキル"] = list(fighter.values["所持スキル"]) + ["SID_剣術ＬＶ１"]
        st.groups[1].rows[1].values["物攻"] = 9
        rd.rows[1].values["HP"] = 77

        out_raw = gb.write_bin(bf)
        meta = mt.verify_raw_bin_bytes(out_raw)
        self.assertEqual(meta["tables"]["兵種"]["refs"], self.van_meta["tables"]["兵種"]["refs"])
        self.assertEqual(gb.diff_bins(bf, gb.read_bin(out_raw))["tables"], {})

    def test_standalone_ref_edit_and_null_ref_and_asymmetric_preservation(self) -> None:
        bf = copy.deepcopy(self.van_bf)
        jt = bf.table("兵種")
        assert jt is not None
        fighter = next(r for r in jt.rows if r.key == "JID_闘士")
        soldier = next(r for r in jt.rows if r.key == "JID_兵士")
        light_cav = next(r for r in jt.rows if r.key == "JID_軽騎兵")

        # Record partner row's original back-link to verify no forced bidirectional sync
        soldier_orig_hi = soldier.values["上級職"]
        self.assertNotEqual(soldier_orig_hi, "JID_闘士")

        # Edit ONLY ref fields: change one, clear one to null "", point one to another class
        fighter.values["下級職"] = "JID_兵士"      # asymmetric: JID_兵士.上級職 stays unchanged
        fighter.values["上級職"] = ""             # clear ref -> null pointer (0)
        light_cav.values["下馬先"] = "JID_闘士"   # repoint dismount ref

        out_raw = gb.write_bin(bf)
        meta = mt.verify_raw_bin_bytes(out_raw)
        self.assertEqual(meta["tables"]["兵種"]["ref_counts"], {"下級職": 84, "上級職": 63, "下馬先": 22})
        self.assertEqual(meta["tables"]["兵種"]["refs"][("JID_闘士", "下級職")], "JID_兵士")
        self.assertNotIn(("JID_闘士", "上級職"), meta["tables"]["兵種"]["refs"])
        self.assertEqual(meta["tables"]["兵種"]["refs"][("JID_軽騎兵", "下馬先")], "JID_闘士")

        rt_bf = gb.read_bin(out_raw)
        rt_jt = rt_bf.table("兵種")
        assert rt_jt is not None
        rt_soldier = next(r for r in rt_jt.rows if r.key == "JID_兵士")
        self.assertEqual(rt_soldier.values["上級職"], soldier_orig_hi)

        # g0_plan detects ONLY those 3 ref edits
        plan = g0_plan.plan_table(self.van_raw, out_raw)
        job_plan = next(p for p in plan if p["name"] == "兵種")
        self.assertEqual(len(job_plan["edits"]), 3)
        self.assertEqual(
            {(e["id"], e["offset"]) for e in job_plan["edits"]},
            {("JID_闘士", 0x48), ("JID_闘士", 0x50), ("JID_軽騎兵", 0x58)},
        )

        # Merging the ref-only plan onto vanilla produces the exact same ref graph & null reloc removal
        merged_raw, info = g0_plan.merge_table(self.van_raw, out_raw, plan)
        self.assertEqual(info["conflicts"], [])
        self.assertEqual(mt.compare_raw_bin_structure(out_raw, merged_raw), [])
        self.assertEqual(gb.diff_bins(bf, gb.read_bin(merged_raw))["tables"], {})

    def test_unknown_enums_and_inferred_fields_preserved(self) -> None:
        bf = copy.deepcopy(self.van_bf)
        jt = bf.table("兵種")
        assert jt is not None
        row = next(r for r in jt.rows if r.key == "JID_闘士")
        row.values["移動タイプ"] = 250
        row.values["系統"] = 77
        row.values["配備"] = 9
        row.values["返還試験"] = 4
        row.values["不合格係数"] = -5
        row.values["HP#4"] = 88
        row.values["HP#6"] = 33

        out_raw = gb.write_bin(bf)
        self.assertEqual(mt.verify_bin_bytes(out_raw), [])
        rt_row = next(r for r in gb.read_bin(out_raw).table("兵種").rows if r.key == "JID_闘士")
        for k, expected in (
            ("移動タイプ", 250), ("系統", 77), ("配備", 9),
            ("返還試験", 4), ("不合格係数", -5), ("HP#4", 88), ("HP#6", 33),
        ):
            self.assertEqual(rt_row.values[k], expected)

    # ------------------------------------------------------------------
    # 3. Illegal / corrupted refs must ALWAYS fail (never silently cleared)
    # ------------------------------------------------------------------
    def test_write_bin_rejects_unresolvable_nonstring_and_ambiguous_refs(self) -> None:
        # Non-existent target key
        bf1 = copy.deepcopy(self.van_bf)
        bf1.table("兵種").rows[2].values["下級職"] = "JID_NON_EXISTENT_999"
        with self.assertRaisesRegex(ValueError, "Unresolvable ref target"):
            gb.write_bin(bf1)

        # Non-string ref value (int, list, None)
        bf2 = copy.deepcopy(self.van_bf)
        bf2.table("兵種").rows[2].values["下級職"] = 12345
        with self.assertRaisesRegex(ValueError, "Invalid ref value"):
            gb.write_bin(bf2)

        bf2_list = copy.deepcopy(self.van_bf)
        bf2_list.table("兵種").rows[2].values["下級職"] = ["JID_無職"]
        with self.assertRaisesRegex(ValueError, "Invalid ref value"):
            gb.write_bin(bf2_list)

        bf2_none = copy.deepcopy(self.van_bf)
        bf2_none.table("兵種").rows[2].values["下級職"] = None
        with self.assertRaisesRegex(ValueError, "Invalid ref value None"):
            gb.write_bin(bf2_none)

        # Missing ref field key in row.values
        bf2_missing = copy.deepcopy(self.van_bf)
        del bf2_missing.table("兵種").rows[2].values["下級職"]
        with self.assertRaisesRegex(ValueError, "Missing ref field '下級職'"):
            gb.write_bin(bf2_missing)

        # Explicit empty string "" clears ref cleanly
        bf2_empty = copy.deepcopy(self.van_bf)
        bf2_empty.table("兵種").rows[2].values["下級職"] = ""
        cleared_raw = gb.write_bin(bf2_empty)
        self.assertEqual(mt.verify_bin_bytes(cleared_raw), [])
        self.assertEqual(gb.read_bin(cleared_raw).table("兵種").rows[2].values["下級職"], "")

        # Duplicate key in 兵種 (both referenced JID_無職 and unreferenced JID_DUP_X) + empty key
        bf3 = copy.deepcopy(self.van_bf)
        jt3 = bf3.table("兵種")
        dup = copy.deepcopy(next(r for r in jt3.rows if r.key == "JID_無職"))
        dup.idx = len(jt3.rows)
        jt3.rows.append(dup)
        with self.assertRaisesRegex(ValueError, "Duplicate row key 'JID_無職'"):
            gb.write_bin(bf3)

        bf3_unref = copy.deepcopy(self.van_bf)
        jt3u = bf3_unref.table("兵種")
        jt3u.rows.append(_clone_job_row(jt3u, "JID_闘士", "JID_DUP_X", overrides={"HP": 42}))
        jt3u.rows.append(_clone_job_row(jt3u, "JID_闘士", "JID_DUP_X", overrides={"HP": 64}))
        with self.assertRaisesRegex(ValueError, "Duplicate row key 'JID_DUP_X'"):
            gb.write_bin(bf3_unref)

        bf3_empty = copy.deepcopy(self.van_bf)
        jt3e = bf3_empty.table("兵種")
        empty_row = _clone_job_row(jt3e, "JID_闘士", "")
        jt3e.rows.append(empty_row)
        with self.assertRaisesRegex(ValueError, "Empty row key"):
            gb.write_bin(bf3_empty)

    def test_raw_corruption_detection_in_reader_g0_and_mod_tool(self) -> None:
        rows_ptr, row_size, row_cnt, ds, ptr_tbl_pos = _find_job_table_raw_layout(self.van_raw)
        # Find JID_闘士 (row index 2, 下級職 at 0x48 is non-zero)
        fighter_idx = next(i for i, r in enumerate(self.van_bf.table("兵種").rows) if r.key == "JID_闘士")
        field_doff = rows_ptr + fighter_idx * row_size + 0x48
        orig_target = struct.unpack_from("<Q", self.van_raw, 32 + field_doff)[0]
        self.assertNotEqual(orig_target, 0)

        # Case A: mid-row ref pointer (target + 8)
        corrupt_mid = bytearray(self.van_raw)
        struct.pack_into("<Q", corrupt_mid, 32 + field_doff, orig_target + 8)
        with self.assertRaisesRegex(ValueError, "not a same-table row start"):
            gb.read_bin(bytes(corrupt_mid))
        with self.assertRaisesRegex(ValueError, "not a same-table row start"):
            g0_plan.plan_table(self.van_raw, bytes(corrupt_mid))
        with self.assertRaisesRegex(ValueError, "not a same-table row start"):
            mt.verify_raw_bin_bytes(bytes(corrupt_mid))

        # Case B: ref pointing into string pool (simulates old string-serialization bug)
        _fs, _ds, pc, sc = struct.unpack_from("<4I", self.van_raw, 0)
        str_pool_rel32 = ds + pc * 8 + sc * 8
        corrupt_str = bytearray(self.van_raw)
        struct.pack_into("<Q", corrupt_str, 32 + field_doff, str_pool_rel32)
        with self.assertRaisesRegex(ValueError, "not a same-table row start"):
            gb.read_bin(bytes(corrupt_str))
        with self.assertRaisesRegex(ValueError, "not a same-table row start"):
            mt.verify_raw_bin_bytes(bytes(corrupt_str))

        # Case C: non-zero ref missing from relocation table
        corrupt_unreloc = bytearray(self.van_raw)
        relocs = list(struct.unpack_from(f"<{pc}Q", self.van_raw, ptr_tbl_pos))
        relocs.remove(field_doff)
        # Re-pack with 1 fewer relocation entry (adjust header & shift sheet_tbl + str_pool not needed if we replace reloc entry with duplicate/other? Better: rebuild cleanly!)
        # Actually, simpler: overwrite an empty ref field (JID_無職.下級職 at row 1, 0x48) with a valid row offset WITHOUT adding a relocation!
        none_idx = next(i for i, r in enumerate(self.van_bf.table("兵種").rows) if r.key == "JID_無職")
        empty_field_doff = rows_ptr + none_idx * row_size + 0x48
        self.assertEqual(struct.unpack_from("<Q", self.van_raw, 32 + empty_field_doff)[0], 0)
        struct.pack_into("<Q", corrupt_unreloc, 32 + empty_field_doff, orig_target)
        with self.assertRaisesRegex(ValueError, "Unrelocated ref"):
            gb.read_bin(bytes(corrupt_unreloc))
        with self.assertRaisesRegex(ValueError, "Unrelocated ref"):
            g0_plan.plan_table(self.van_raw, bytes(corrupt_unreloc))
        with self.assertRaisesRegex(ValueError, "missing relocation"):
            mt.verify_raw_bin_bytes(bytes(corrupt_unreloc))

        # Case D: simulate old bug where all 170 refs were silently zeroed out
        zeroed_bf = copy.deepcopy(self.van_bf)
        for r in zeroed_bf.table("兵種").rows:
            r.values["下級職"] = ""
            r.values["上級職"] = ""
            r.values["下馬先"] = ""
        zeroed_raw = gb.write_bin(zeroed_bf)
        errs = mt.compare_raw_bin_structure(self.van_raw, zeroed_raw)
        self.assertTrue(errs, "compare_raw_bin_structure must fail when all 170 refs are dropped")
        self.assertIn("raw ref mismatch", errs[0])
        self.assertIn("missing=170", errs[0])

        # Case E: null ref (0) that is STILL registered in the relocation table
        corrupt_null_reloc = bytearray(self.van_raw)
        struct.pack_into("<Q", corrupt_null_reloc, 32 + field_doff, 0)
        with self.assertRaisesRegex(ValueError, "Null ref pointer.*relocs"):
            gb.read_bin(bytes(corrupt_null_reloc))
        with self.assertRaisesRegex(ValueError, "Null ref pointer.*relocs"):
            g0_plan.plan_table(self.van_raw, bytes(corrupt_null_reloc))
        with self.assertRaisesRegex(ValueError, "null ref registered in relocs"):
            mt.verify_raw_bin_bytes(bytes(corrupt_null_reloc))

    def test_g0_merge_rejects_unmodified_corrupt_refs_in_incoming_and_ours(self) -> None:
        # Prepare a valid scalar-only edit (like myMod: edit 不合格係数 on JID_鎧兵, untouched JID_闘士)
        bf_scalar = copy.deepcopy(self.van_bf)
        next(r for r in bf_scalar.table("兵種").rows if r.key == "JID_鎧兵").values["不合格係数"] = -1
        scalar_raw = gb.write_bin(bf_scalar)
        scalar_plan = g0_plan.plan_table(self.van_raw, scalar_raw)

        rows_ptr, row_size, _row_cnt, _ds, _ptr_tbl_pos = _find_job_table_raw_layout(self.van_raw)
        fighter_idx = next(i for i, r in enumerate(self.van_bf.table("兵種").rows) if r.key == "JID_闘士")
        unmodified_ref_doff = rows_ptr + fighter_idx * row_size + 0x48
        orig_target = struct.unpack_from("<Q", self.van_raw, 32 + unmodified_ref_doff)[0]
        self.assertNotEqual(orig_target, 0)

        # 1. Incoming has an UNMODIFIED mid-row ref (+8) -> merge_table must reject!
        bad_inc_mid = bytearray(self.van_raw)
        struct.pack_into("<Q", bad_inc_mid, 32 + unmodified_ref_doff, orig_target + 8)
        with self.assertRaisesRegex(ValueError, "not a same-table row start"):
            g0_plan.merge_table(bytes(bad_inc_mid), scalar_raw, scalar_plan)

        # 2. Incoming has an UNMODIFIED null ref (0) still registered in relocs -> merge_table must reject!
        bad_inc_null = bytearray(self.van_raw)
        struct.pack_into("<Q", bad_inc_null, 32 + unmodified_ref_doff, 0)
        with self.assertRaisesRegex(ValueError, "Null ref pointer.*relocs"):
            g0_plan.merge_table(bytes(bad_inc_null), scalar_raw, scalar_plan)

        # 3. Ours has an UNMODIFIED mid-row ref (+8) -> merge_table must reject!
        s_rows_ptr, s_row_size, _, _, _ = _find_job_table_raw_layout(scalar_raw)
        s_doff = s_rows_ptr + fighter_idx * s_row_size + 0x48
        s_target = struct.unpack_from("<Q", scalar_raw, 32 + s_doff)[0]
        bad_ours_mid = bytearray(scalar_raw)
        struct.pack_into("<Q", bad_ours_mid, 32 + s_doff, s_target + 8)
        with self.assertRaisesRegex(ValueError, "not a same-table row start"):
            g0_plan.merge_table(self.van_raw, bytes(bad_ours_mid), scalar_plan)

    def test_g0_merge_same_jid_added_idempotent_vs_conflict_blocks_wrong_ref_binding(self) -> None:
        # Case 1: Two mods add the SAME JID_NEW with IDENTICAL content -> idempotent (0 conflicts, ref binds cleanly)
        bf_a_same = copy.deepcopy(self.van_bf)
        jt_a = bf_a_same.table("兵種")
        jt_a.rows.append(_clone_job_row(jt_a, "JID_闘士", "JID_NEW", overrides={"HP": 55}))
        raw_a_same = gb.write_bin(bf_a_same)

        bf_b_same = copy.deepcopy(self.van_bf)
        jt_b = bf_b_same.table("兵種")
        jt_b.rows.append(_clone_job_row(jt_b, "JID_闘士", "JID_NEW", overrides={"HP": 55}))
        next(r for r in jt_b.rows if r.key == "JID_闘士").values["下級職"] = "JID_NEW"
        raw_b_same = gb.write_bin(bf_b_same)

        plan_b_same = g0_plan.plan_table(self.van_raw, raw_b_same)
        merged_same, info_same = g0_plan.merge_table(raw_a_same, raw_b_same, plan_b_same)
        self.assertEqual(info_same["added"], 0)
        self.assertEqual(info_same["conflicts"], [])
        meta_same = mt.verify_raw_bin_bytes(merged_same)
        self.assertEqual(meta_same["tables"]["兵種"]["row_count"], 138)
        self.assertEqual(meta_same["tables"]["兵種"]["refs"][("JID_闘士", "下級職")], "JID_NEW")

        # Case 2: Two mods add the SAME JID_NEW with DIFFERENT content (HP 55 vs HP 44)
        # Mod B also edits JID_闘士.下級職 -> JID_NEW AND adds JID_NEW_MOUNTED.下馬先 -> JID_NEW.
        # Both must report conflicts and NEITHER may silently bind to Mod A's JID_NEW!
        bf_b_diff = copy.deepcopy(self.van_bf)
        jt_bd = bf_b_diff.table("兵種")
        jt_bd.rows.append(_clone_job_row(jt_bd, "JID_闘士", "JID_NEW", overrides={"HP": 44}))
        jt_bd.rows.append(_clone_job_row(jt_bd, "JID_軽騎兵", "JID_NEW_MOUNTED", overrides={"下馬先": "JID_NEW"}))
        next(r for r in jt_bd.rows if r.key == "JID_闘士").values["下級職"] = "JID_NEW"
        raw_b_diff = gb.write_bin(bf_b_diff)

        plan_b_diff = g0_plan.plan_table(self.van_raw, raw_b_diff)
        merged_diff, info_diff = g0_plan.merge_table(raw_a_same, raw_b_diff, plan_b_diff)
        self.assertEqual(info_diff["added"], 0)
        conflict_targets = {(c[0], c[1]) for c in info_diff["conflicts"]}
        self.assertIn(("兵種", "JID_NEW"), conflict_targets)
        self.assertIn(("兵種", "JID_闘士"), conflict_targets)
        self.assertIn(("兵種", "JID_NEW_MOUNTED"), conflict_targets)

        # Output must remain fully valid and keep Mod A's JID_NEW (HP=55) and JID_闘士.下級職 == JID_無職!
        meta_diff = mt.verify_raw_bin_bytes(merged_diff)
        self.assertEqual(meta_diff["tables"]["兵種"]["row_count"], 138)
        self.assertEqual(meta_diff["tables"]["兵種"]["refs"][("JID_闘士", "下級職")], "JID_無職")
        bf_diff_out = gb.read_bin(merged_diff)
        self.assertEqual(next(r for r in bf_diff_out.table("兵種").rows if r.key == "JID_NEW").values["HP"], 55)
        self.assertFalse(any(r.key == "JID_NEW_MOUNTED" for r in bf_diff_out.table("兵種").rows))

    def test_g0_plan_and_merge_reject_duplicate_added_job_ids(self) -> None:
        # Build a valid single-add Job.bin, then test patch-level duplicate adds in merge_table,
        # AND build a raw binary containing duplicate JID_X rows by bypassing 兵種 check via raw patch
        # (renaming an added row's key pointer to match another added row).
        bf_two = copy.deepcopy(self.van_bf)
        jt = bf_two.table("兵種")
        jt.rows.append(_clone_job_row(jt, "JID_闘士", "JID_DUP_A", overrides={"HP": 42}))
        jt.rows.append(_clone_job_row(jt, "JID_闘士", "JID_DUP_B", overrides={"HP": 64}))
        raw_two = gb.write_bin(bf_two)
        plan_two = g0_plan.plan_table(self.van_raw, raw_two)

        # Duplicate ID inside patch["adds"] must be rejected by merge_table
        bad_patch = copy.deepcopy(plan_two)
        bad_patch[0]["adds"] = ["JID_DUP_A", "JID_DUP_A"]
        with self.assertRaisesRegex(ValueError, "Duplicate added row ID 'JID_DUP_A'"):
            g0_plan.merge_table(self.van_raw, raw_two, bad_patch)

        # Raw binary where two rows in 兵種 share the exact same JID key pointer -> rejected by plan_table & merge_table
        rows_ptr, row_size, row_cnt, ds, _ptr_tbl_pos = _find_job_table_raw_layout(raw_two)
        dup_raw = bytearray(raw_two)
        r_a_off = rows_ptr + (row_cnt - 2) * row_size
        r_b_off = rows_ptr + (row_cnt - 1) * row_size
        kp_a = struct.unpack_from("<Q", raw_two, 32 + r_a_off + 8)[0]
        struct.pack_into("<Q", dup_raw, 32 + r_b_off + 8, kp_a)
        # Also update sheet_tbl entry for r_b_off so parse_container passes and reaches table uniqueness validation
        _fs, _ds, pc, sc = struct.unpack_from("<4I", raw_two, 0)
        st_pos = 32 + ds + pc * 8
        str_base_rel32 = ds + pc * 8 + sc * 8
        soff_a = kp_a - str_base_rel32
        for s in range(sc):
            doff, _soff = struct.unpack_from("<II", raw_two, st_pos + s * 8)
            if doff == r_b_off:
                struct.pack_into("<II", dup_raw, st_pos + s * 8, doff, soff_a)
                break
        with self.assertRaisesRegex(ValueError, "Duplicate row ID 'JID_DUP_A'"):
            g0_plan.plan_table(self.van_raw, bytes(dup_raw))
        with self.assertRaisesRegex(ValueError, "Duplicate row ID 'JID_DUP_A'"):
            g0_plan.merge_table(self.van_raw, bytes(dup_raw), plan_two)

    def test_g0_merge_transitive_conflict_through_reused_row_and_cyclic_convergence(self) -> None:
        # Part A: Multi-hop propagation through identical-content reused intermediate row JID_Y
        # Mod A: JID_X (HP=55), JID_Y (下級職=JID_X)
        # Mod B: JID_X (HP=44), JID_Y (下級職=JID_X, identical fields!), JID_Z (下級職=JID_Y), 闘士.下級職=JID_Y
        bf_a = copy.deepcopy(self.van_bf)
        jt_a = bf_a.table("兵種")
        jt_a.rows.append(_clone_job_row(jt_a, "JID_闘士", "JID_X", overrides={"HP": 55}))
        jt_a.rows.append(_clone_job_row(jt_a, "JID_闘士", "JID_Y", overrides={"下級職": "JID_X"}))
        raw_a = gb.write_bin(bf_a)

        bf_b = copy.deepcopy(self.van_bf)
        jt_b = bf_b.table("兵種")
        jt_b.rows.append(_clone_job_row(jt_b, "JID_闘士", "JID_X", overrides={"HP": 44}))
        jt_b.rows.append(_clone_job_row(jt_b, "JID_闘士", "JID_Y", overrides={"下級職": "JID_X"}))
        jt_b.rows.append(_clone_job_row(jt_b, "JID_闘士", "JID_Z", overrides={"下級職": "JID_Y"}))
        next(r for r in jt_b.rows if r.key == "JID_闘士").values["下級職"] = "JID_Y"
        raw_b = gb.write_bin(bf_b)

        plan_b = g0_plan.plan_table(self.van_raw, raw_b)
        merged_ab, info_ab = g0_plan.merge_table(raw_a, raw_b, plan_b)
        self.assertEqual(info_ab["added"], 0)
        ct = {(c[0], c[1]) for c in info_ab["conflicts"]}
        self.assertIn(("兵種", "JID_X"), ct)
        self.assertIn(("兵種", "JID_Y"), ct)
        self.assertIn(("兵種", "JID_Z"), ct)
        self.assertIn(("兵種", "JID_闘士"), ct)

        meta_ab = mt.verify_raw_bin_bytes(merged_ab)
        self.assertEqual(meta_ab["tables"]["兵種"]["row_count"], 139)  # 137 + JID_X + JID_Y (no JID_Z)
        self.assertEqual(meta_ab["tables"]["兵種"]["refs"][("JID_闘士", "下級職")], "JID_無職")
        self.assertEqual(meta_ab["tables"]["兵種"]["refs"][("JID_Y", "下級職")], "JID_X")
        bf_out = gb.read_bin(merged_ab)
        self.assertEqual(next(r for r in bf_out.table("兵種").rows if r.key == "JID_X").values["HP"], 55)
        self.assertFalse(any(r.key == "JID_Z" for r in bf_out.table("兵種").rows))

        # Part B: Cyclic refs attached to a conflicted row must converge without infinite loop
        bf_cyc_a = copy.deepcopy(self.van_bf)
        jt_ca = bf_cyc_a.table("兵種")
        jt_ca.rows.append(_clone_job_row(jt_ca, "JID_闘士", "JID_X", overrides={"HP": 55}))
        jt_ca.rows.append(_clone_job_row(jt_ca, "JID_闘士", "JID_C1", overrides={"下級職": "JID_X", "上級職": "JID_C2"}))
        jt_ca.rows.append(_clone_job_row(jt_ca, "JID_闘士", "JID_C2", overrides={"下級職": "JID_C1", "上級職": ""}))
        raw_cyc_a = gb.write_bin(bf_cyc_a)

        bf_cyc_b = copy.deepcopy(self.van_bf)
        jt_cb = bf_cyc_b.table("兵種")
        jt_cb.rows.append(_clone_job_row(jt_cb, "JID_闘士", "JID_X", overrides={"HP": 44}))
        jt_cb.rows.append(_clone_job_row(jt_cb, "JID_闘士", "JID_C1", overrides={"下級職": "JID_X", "上級職": "JID_C2"}))
        jt_cb.rows.append(_clone_job_row(jt_cb, "JID_闘士", "JID_C2", overrides={"下級職": "JID_C1", "上級職": ""}))
        next(r for r in jt_cb.rows if r.key == "JID_闘士").values["下級職"] = "JID_C2"
        raw_cyc_b = gb.write_bin(bf_cyc_b)

        plan_cb = g0_plan.plan_table(self.van_raw, raw_cyc_b)
        merged_cyc, info_cyc = g0_plan.merge_table(raw_cyc_a, raw_cyc_b, plan_cb)
        self.assertEqual(info_cyc["added"], 0)
        ct_cyc = {(c[0], c[1]) for c in info_cyc["conflicts"]}
        self.assertTrue({("兵種", "JID_X"), ("兵種", "JID_C1"), ("兵種", "JID_C2"), ("兵種", "JID_闘士")} <= ct_cyc)
        self.assertEqual(mt.verify_raw_bin_bytes(merged_cyc)["tables"]["兵種"]["refs"][("JID_闘士", "下級職")], "JID_無職")

        # Part C: Clean cycle with NO conflict converges and merges cleanly
        bf_clean = copy.deepcopy(self.van_bf)
        jt_cl = bf_clean.table("兵種")
        jt_cl.rows.append(_clone_job_row(jt_cl, "JID_闘士", "JID_CYC_A", overrides={"上級職": "JID_CYC_B"}))
        jt_cl.rows.append(_clone_job_row(jt_cl, "JID_闘士", "JID_CYC_B", overrides={"下級職": "JID_CYC_A", "上級職": ""}))
        raw_clean = gb.write_bin(bf_clean)
        plan_clean = g0_plan.plan_table(self.van_raw, raw_clean)
        merged_cl, info_cl = g0_plan.merge_table(self.van_raw, raw_clean, plan_clean)
        self.assertEqual(info_cl["added"], 2)
        self.assertEqual(info_cl["conflicts"], [])
        meta_cl = mt.verify_raw_bin_bytes(merged_cl)
        self.assertEqual(meta_cl["tables"]["兵種"]["refs"][("JID_CYC_A", "上級職")], "JID_CYC_B")
        self.assertEqual(meta_cl["tables"]["兵種"]["refs"][("JID_CYC_B", "下級職")], "JID_CYC_A")

    # ------------------------------------------------------------------
    # 4. Row expansion & row relocation (middle insertion + reordering)
    # ------------------------------------------------------------------
    def test_row_expansion_and_relocation_remap_all_refs(self) -> None:
        # Part A: Expand with new mounted + dismounted pair + cross-ref from existing row
        bf = copy.deepcopy(self.van_bf)
        jt = bf.table("兵種")
        assert jt is not None
        new_dm = _clone_job_row(
            jt,
            "JID_軽騎兵下馬",
            "JID_テスト騎兵下馬",
            overrides={"下級職": "JID_兵士", "上級職": "JID_バーディンガー", "下馬先": ""},
        )
        new_mt = _clone_job_row(
            jt,
            "JID_軽騎兵",
            "JID_テスト騎兵",
            overrides={"下級職": "JID_兵士", "上級職": "JID_バーディンガー", "下馬先": "JID_テスト騎兵下馬"},
        )
        jt.rows.append(new_mt)
        jt.rows.append(new_dm)
        next(r for r in jt.rows if r.key == "JID_無職").values["上級職"] = "JID_テスト騎兵"

        exp_raw = gb.write_bin(bf)
        exp_meta = mt.verify_raw_bin_bytes(exp_raw)
        self.assertEqual(exp_meta["tables"]["兵種"]["row_count"], 139)
        self.assertEqual(exp_meta["tables"]["兵種"]["refs"][("JID_テスト騎兵", "下馬先")], "JID_テスト騎兵下馬")
        self.assertEqual(exp_meta["tables"]["兵種"]["refs"][("JID_無職", "上級職")], "JID_テスト騎兵")
        self.assertEqual(gb.diff_bins(bf, gb.read_bin(exp_raw))["tables"], {})

        # Part B: Row relocation (insert at index 1 + reverse playable slice -> shifts all row offsets!)
        bf_reloc = copy.deepcopy(self.van_bf)
        jt_r = bf_reloc.table("兵種")
        assert jt_r is not None
        inserted = _clone_job_row(
            jt_r,
            "JID_闘士",
            "JID_先頭挿入テスト",
            overrides={"下級職": "JID_無職", "上級職": "JID_ブリガンド", "下馬先": ""},
        )
        jt_r.rows.insert(1, inserted)
        # Swap positions of two referenced rows to stress-test non-monotonic offsets
        jt_r.rows[2], jt_r.rows[10] = jt_r.rows[10], jt_r.rows[2]

        reloc_raw = gb.write_bin(bf_reloc)
        reloc_meta = mt.verify_raw_bin_bytes(reloc_raw)
        self.assertEqual(reloc_meta["tables"]["兵種"]["row_count"], 138)
        # Every original ref source->target must still match exactly despite shifted offsets!
        for k, v in self.van_meta["tables"]["兵種"]["refs"].items():
            self.assertEqual(reloc_meta["tables"]["兵種"]["refs"][k], v)
        self.assertEqual(reloc_meta["tables"]["兵種"]["refs"][("JID_先頭挿入テスト", "下級職")], "JID_無職")
        self.assertEqual(reloc_meta["tables"]["兵種"]["refs"][("JID_先頭挿入テスト", "上級職")], "JID_ブリガンド")

    # ------------------------------------------------------------------
    # 5. G0 compatibility gate (Requirement #3) + G0 ref merge (Requirement #2)
    # ------------------------------------------------------------------
    def test_g0_native_compat_gate_blocks_ref_edits_and_job_additions(self) -> None:
        # Case 1: Ref-only edit -> blocked by encode_table_plan & ensure_g0_native_compatible
        bf_ref = copy.deepcopy(self.van_bf)
        next(r for r in bf_ref.table("兵種").rows if r.key == "JID_闘士").values["下級職"] = "JID_兵士"
        ref_raw = gb.write_bin(bf_ref)
        plan_ref = g0_plan.plan_table(self.van_raw, ref_raw)

        issues_ref = g0_plan.check_g0_native_compatibility(self.van_raw, ref_raw, plan_ref, rel_path="GameData/Job.bin")
        self.assertTrue(issues_ref)
        self.assertIn("下級職", issues_ref[0])
        with self.assertRaises(g0_plan.G0NativeCompatibilityError) as ctx1:
            g0_plan.encode_table_plan(plan_ref)
        self.assertIn("RomFS", str(ctx1.exception))
        with self.assertRaises(g0_plan.G0NativeCompatibilityError):
            g0_plan.ensure_g0_native_compatible(self.van_raw, ref_raw, plan_ref)

        # Explicit override allows raw G0TP v3 encoding for testing
        raw_plan_bytes = g0_plan.encode_table_plan(plan_ref, enforce_native_compat=False)
        self.assertTrue(raw_plan_bytes.startswith(b"G0TP\x03\x00\x00\x00"))

        # Case 2: Adding a new job row -> blocked by encode_table_plan & ensure_g0_native_compatible
        bf_add = copy.deepcopy(self.van_bf)
        jt_add = bf_add.table("兵種")
        new_dm = _clone_job_row(jt_add, "JID_軽騎兵下馬", "JID_G0新騎兵下馬", overrides={"下馬先": ""})
        new_mt = _clone_job_row(jt_add, "JID_軽騎兵", "JID_G0新騎兵", overrides={"下馬先": "JID_G0新騎兵下馬"})
        jt_add.rows.extend([new_mt, new_dm])
        add_raw = gb.write_bin(bf_add)
        plan_add = g0_plan.plan_table(self.van_raw, add_raw)

        with self.assertRaises(g0_plan.G0NativeCompatibilityError) as ctx2:
            g0_plan.encode_table_plan(plan_add)
        self.assertIn("RomFS", str(ctx2.exception))
        self.assertIn("JID_G0新騎兵", str(ctx2.exception))

        # Yet g0_plan.merge_table accurately merges added jobs + refs onto an incoming modded Job.bin!
        bf_inc = copy.deepcopy(self.van_bf)
        next(r for r in bf_inc.table("兵種").rows if r.key == "JID_鎧兵").values["不合格係数"] = -1
        inc_raw = gb.write_bin(bf_inc)

        merged_raw, info = g0_plan.merge_table(inc_raw, add_raw, plan_add)
        self.assertEqual(info["conflicts"], [])
        self.assertEqual(info["added"], 2)
        m_meta = mt.verify_raw_bin_bytes(merged_raw)
        self.assertEqual(m_meta["tables"]["兵種"]["row_count"], 139)
        self.assertEqual(m_meta["tables"]["兵種"]["refs"][("JID_G0新騎兵", "下馬先")], "JID_G0新騎兵下馬")
        self.assertEqual(m_meta["tables"]["兵種"]["refs"][("JID_G0新騎兵", "下級職")], "JID_兵士")
        merged_bf = gb.read_bin(merged_raw)
        self.assertEqual(next(r for r in merged_bf.table("兵種").rows if r.key == "JID_鎧兵").values["不合格係数"], -1)

    def test_g0_merge_detects_ref_conflict(self) -> None:
        bf_a = copy.deepcopy(self.van_bf)
        next(r for r in bf_a.table("兵種").rows if r.key == "JID_闘士").values["下級職"] = "JID_兵士"
        raw_a = gb.write_bin(bf_a)

        bf_b = copy.deepcopy(self.van_bf)
        next(r for r in bf_b.table("兵種").rows if r.key == "JID_闘士").values["下級職"] = "JID_猟兵"
        raw_b = gb.write_bin(bf_b)

        plan_b = g0_plan.plan_table(self.van_raw, raw_b)
        merged_raw, info = g0_plan.merge_table(raw_a, raw_b, plan_b)
        self.assertEqual(len(info["conflicts"]), 1)
        self.assertEqual(info["conflicts"][0], ("兵種", "JID_闘士", "下級職"))
        self.assertEqual(mt.verify_raw_bin_bytes(merged_raw)["tables"]["兵種"]["refs"][("JID_闘士", "下級職")], "JID_兵士")

    # ------------------------------------------------------------------
    # 6. Three-way merge (merge_adapters.merge_bin_three_way)
    # ------------------------------------------------------------------
    def test_three_way_merge_job_bin_nonconflicting_and_conflicting_and_dangling(self) -> None:
        # Mod A: scalar edits (like myMod) + 乗り物 edit
        bf_a = copy.deepcopy(self.van_bf)
        next(r for r in bf_a.table("兵種").rows if r.key == "JID_鎧兵").values["不合格係数"] = -1
        bf_a.table("乗り物").rows[1].values["HP"] = 55
        raw_a = gb.write_bin(bf_a)

        # Mod B: ref edit + 支援効果 edit + added mounted/dismounted job pair
        bf_b = copy.deepcopy(self.van_bf)
        jt_b = bf_b.table("兵種")
        next(r for r in jt_b.rows if r.key == "JID_闘士").values["下級職"] = "JID_兵士"
        bf_b.table("支援効果").groups[2].rows[2].values["物攻"] = 7
        new_dm = _clone_job_row(jt_b, "JID_軽騎兵下馬", "JID_3WAY新騎兵下馬", overrides={"下馬先": ""})
        new_mt = _clone_job_row(jt_b, "JID_軽騎兵", "JID_3WAY新騎兵", overrides={"下馬先": "JID_3WAY新騎兵下馬"})
        jt_b.rows.extend([new_mt, new_dm])
        raw_b = gb.write_bin(bf_b)

        merged_raw, rep = ma.merge_bin_three_way(self.van_raw, raw_a, raw_b)
        self.assertEqual(rep["conflicts"], [])
        self.assertEqual(rep["added"], 2)
        m_meta = mt.verify_raw_bin_bytes(merged_raw)
        self.assertEqual(m_meta["tables"]["兵種"]["row_count"], 139)
        self.assertEqual(m_meta["tables"]["兵種"]["refs"][("JID_闘士", "下級職")], "JID_兵士")
        self.assertEqual(m_meta["tables"]["兵種"]["refs"][("JID_3WAY新騎兵", "下馬先")], "JID_3WAY新騎兵下馬")
        m_bf = gb.read_bin(merged_raw)
        self.assertEqual(next(r for r in m_bf.table("兵種").rows if r.key == "JID_鎧兵").values["不合格係数"], -1)
        self.assertEqual(m_bf.table("支援効果").groups[2].rows[2].values["物攻"], 7)
        self.assertEqual(m_bf.table("乗り物").rows[1].values["HP"], 55)

        # Conflicting ref merge
        bf_c = copy.deepcopy(self.van_bf)
        next(r for r in bf_c.table("兵種").rows if r.key == "JID_闘士").values["下級職"] = "JID_猟兵"
        raw_c = gb.write_bin(bf_c)
        _m2, rep2 = ma.merge_bin_three_way(self.van_raw, raw_c, raw_b)
        self.assertTrue(any(c.get("row") == "JID_闘士" and c.get("field") == "下級職" for c in rep2["conflicts"]))

        # Dangling ref after merge (Mod A deletes unreferenced JID_マミー, Mod B points a ref to JID_マミー)
        bf_del = copy.deepcopy(self.van_bf)
        bf_del.table("兵種").rows = [r for r in bf_del.table("兵種").rows if r.key != "JID_マミー"]
        raw_del = gb.write_bin(bf_del)
        bf_point = copy.deepcopy(self.van_bf)
        next(r for r in bf_point.table("兵種").rows if r.key == "JID_闘士").values["上級職"] = "JID_マミー"
        raw_point = gb.write_bin(bf_point)
        with self.assertRaisesRegex(ValueError, "Unresolvable ref target"):
            ma.merge_bin_three_way(self.van_raw, raw_del, raw_point)

    # ------------------------------------------------------------------
    # 7. Patch project extract & rebuild (mod_project.py)
    # ------------------------------------------------------------------
    def test_mod_project_extract_and_rebuild_job_bin_with_refs(self) -> None:
        bf_mod = copy.deepcopy(self.van_bf)
        jt = bf_mod.table("兵種")
        assert jt is not None
        next(r for r in jt.rows if r.key == "JID_鎧兵").values["不合格係数"] = -1
        next(r for r in jt.rows if r.key == "JID_闘士").values["下級職"] = "JID_兵士"
        next(r for r in jt.rows if r.key == "JID_闘士").values["上級職"] = ""
        new_dm = _clone_job_row(jt, "JID_軽騎兵下馬", "JID_工程新騎兵下馬", overrides={"下馬先": ""})
        new_mt = _clone_job_row(jt, "JID_軽騎兵", "JID_工程新騎兵", overrides={"下馬先": "JID_工程新騎兵下馬"})
        jt.rows.extend([new_mt, new_dm])
        bf_mod.table("支援効果").groups[1].rows[1].values["命中"] = 12
        mod_raw = gb.write_bin(bf_mod)

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            mod_dir = tmp / "source_mod"
            (mod_dir / "romfs" / "GameData").mkdir(parents=True)
            (mod_dir / "romfs" / "GameData" / "Job.bin").write_bytes(mod_raw)

            proj_dir = tmp / "project"
            out_romfs = tmp / "rebuilt_romfs"

            manifest = mp.extract_mod_project(HERE, mod_dir, proj_dir, name="job-ref-test")
            self.assertIn("Job.bin", manifest["gamedata_patches"])

            counts = mp.build_mod(HERE, proj_dir, out_romfs)
            self.assertEqual(counts["gamedata"], 1)

            rebuilt_raw = (out_romfs / "GameData" / "Job.bin").read_bytes()
            self.assertEqual(mt.compare_raw_bin_structure(mod_raw, rebuilt_raw), [])
            self.assertEqual(gb.diff_bins(bf_mod, gb.read_bin(rebuilt_raw))["tables"], {})


if __name__ == "__main__":
    unittest.main()
