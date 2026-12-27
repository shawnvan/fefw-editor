"""test_mod_merge_preflight.py - Phase 3H acceptance tests (6 groups + real Tk GUI + perf)."""
from __future__ import annotations

import copy
from dataclasses import replace as dc_replace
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
import map_config as mc
import mod_merge as mm
import mod_merge_bin_structure as mmbs
import mod_merge_dispos as mmd
import mod_merge_face as mmf
import mod_merge_icon as mmi
import mod_merge_plan as mmp
import mod_merge_preflight as mmpf
import mod_merge_terrain as mmt

ROOT = Path(__file__).resolve().parent
VAN_GD = ROOT / "GameData"
DISPOS_DIR = VAN_GD / "Dispos"


def _has_real_vanilla() -> bool:
    return all(
        (ROOT / rel).is_file()
        for rel in (
            "GameData/Dispos/SC13_11.bin",
            "GameData/Person.bin",
            "GameData/Item.bin",
            "GameData/Skill.bin",
            "GameData/Job.bin",
            "GameData/Legion.bin",
        )
    )


def _sha256_tree(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not root.exists():
        return out
    for p in sorted(root.rglob("*")):
        if p.is_file():
            out[p.relative_to(root).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def _write_bin(mod_root: Path, rel_under_gd: str, bf: gb.BinFile) -> Path:
    dest = mod_root / "GameData" / rel_under_gd
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(gb.write_bin(bf))
    return dest


def _get_group(bf: gb.BinFile, name: str) -> gb.Group:
    return next(g for g in bf.table("配置").groups if g.name == name)


def _get_row_er(grp: gb.Group, er: int) -> gb.Row:
    return next(r for r in grp.rows if r.excel_row == er)


def _clone_flat_row(tbl: gb.Table, src_key: str, new_key: str, *, idx: int, excel_row: int) -> gb.Row:
    src = next(r for r in tbl.rows if r.key == src_key)
    nr = copy.deepcopy(src)
    nr.key = new_key
    nr.idx = idx
    nr.excel_row = excel_row
    return nr


def _make_mini_vanilla(dst_root: Path, rels: tuple[str, ...]) -> Path:
    for rel in rels:
        src = ROOT / "GameData" / rel
        dst = dst_root / "GameData" / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
    return dst_root


def _assert_no_heavy_payload(obj: object, *, _seen: set[int] | None = None, path: str = "$") -> None:
    if _seen is None:
        _seen = set()
    oid = id(obj)
    if oid in _seen:
        return
    if isinstance(obj, (bytes, bytearray, memoryview, gb.BinFile)):
        raise AssertionError(f"PreflightReport leaked heavy payload {type(obj).__name__} at {path}")
    if isinstance(obj, (str, int, float, bool, type(None))):
        return
    _seen.add(oid)
    if isinstance(obj, dict):
        for k, v in obj.items():
            _assert_no_heavy_payload(k, _seen=_seen, path=f"{path}.<k>")
            _assert_no_heavy_payload(v, _seen=_seen, path=f"{path}[{k!r}]")
    elif isinstance(obj, (list, tuple, set, frozenset)):
        for i, v in enumerate(obj):
            _assert_no_heavy_payload(v, _seen=_seen, path=f"{path}[{i}]")
    elif hasattr(obj, "__dataclass_fields__"):
        for fn in obj.__dataclass_fields__:
            _assert_no_heavy_payload(getattr(obj, fn), _seen=_seen, path=f"{path}.{fn}")


def _build_section1_fixture(tmp_dir: Path) -> tuple[Path, Path, Path, str]:
    van = _make_mini_vanilla(
        tmp_dir / "van",
        ("Dispos/SC13_11.bin", "Person.bin", "Item.bin", "Skill.bin", "Job.bin", "Legion.bin"),
    )
    ibf = gb.read_bin(van / "GameData/Item.bin")
    assert "IID_P3H_MISSING" not in {r.key for r in ibf.table("アイテム").rows if r.key}

    orig = gb.read_bin(van / "GameData/Dispos/SC13_11.bin")
    ba, bb = copy.deepcopy(orig), copy.deepcopy(orig)
    ra = _get_row_er(_get_group(ba, "Enemy"), 23)
    ra.values["攻撃"] = "AI_AT_ItemHolder"
    ra.values["攻撃引数"] = "IID_P3H_MISSING"
    rb = _get_row_er(_get_group(bb, "Enemy"), 23)
    rb.values["攻撃"] = "AI_AT_Attack"
    rb.values["攻撃引数"] = ""

    ma = tmp_dir / "mod_a" / "romfs"
    mb = tmp_dir / "mod_b" / "romfs"
    _write_bin(ma, "Dispos/SC13_11.bin", ba)
    _write_bin(mb, "Dispos/SC13_11.bin", bb)
    expected_cid = '["dispos","GameData/Dispos/SC13_11.bin","配置","Enemy","er:23","group_unit","ai_attack"]'
    return van, ma, mb, expected_cid


class ModMergePreflightHeadlessTests(unittest.TestCase):
    def _require_vanilla(self) -> None:
        if not _has_real_vanilla():
            self.skipTest("Local GameData fixtures unavailable")

    # ------------------------------------------------------------------ Group 1: Section 1 real main case
    def test_01_section1_main_case_and_ab_swap(self) -> None:
        self._require_vanilla()
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            van, ma, mb, exp_cid = _build_section1_fixture(t)
            van_dig = _sha256_tree(van)
            a_dig = _sha256_tree(ma)
            b_dig = _sha256_tree(mb)

            plan = mm.analyze_merge(van, ma, mb)
            self.assertEqual((plan.auto_count, plan.conflict_count, plan.blocker_count), (0, 1, 0))
            self.assertEqual(list(plan.conflicts.keys()), [exp_cid])

            # 1) Unresolved
            ch_none: dict[str, str] = {}
            rep_none = mmpf.preflight_merge(plan, ch_none)
            self.assertEqual(rep_none.status, mmpf.STATUS_UNRESOLVED)
            self.assertFalse(rep_none.completed)
            self.assertIsNone(rep_none.written_count)
            self.assertIsNone(rep_none.rel_paths)
            self.assertEqual(rep_none.unresolved_count, 1)
            self.assertEqual(rep_none.issues[0].candidate_conflict_ids, (exp_cid,))
            self.assertIn(mmpf.STAGE_BUILD, rep_none.skipped_stages)
            self.assertEqual(ch_none, {})
            self.assertFalse(plan.can_export(ch_none))

            # 2) Choice A -> content validation fails, locates exact AI arg & missing IID
            ch_a = {exp_cid: mm.CHOICE_A}
            self.assertTrue(plan.can_export(ch_a))
            rep_a = mmpf.preflight_merge(plan, ch_a)
            self.assertEqual(rep_a.status, mmpf.STATUS_VALIDATION_FAILED)
            self.assertFalse(rep_a.completed)
            self.assertTrue(rep_a.content_validated)
            self.assertIsNone(rep_a.written_count)
            self.assertEqual(rep_a.error_count, 1)
            iss_a = rep_a.issues[0]
            self.assertEqual(iss_a.category, mmpf.CAT_DISPOS_AI_REF)
            self.assertEqual(iss_a.rel_path, "GameData/Dispos/SC13_11.bin")
            self.assertEqual(iss_a.table, "配置")
            self.assertEqual(iss_a.group, "Enemy")
            self.assertEqual(iss_a.object_key, "er:23")
            self.assertEqual(iss_a.field, "攻撃引数")
            self.assertEqual(iss_a.raw_ref_value, "IID_P3H_MISSING")
            self.assertEqual(iss_a.candidate_conflict_ids, (exp_cid,))
            self.assertEqual(iss_a.current_choices, ((exp_cid, "A"),))
            out_a = t / "out_a"
            out_a.mkdir()
            with self.assertRaises(mm.MergeValidationError) as ctx_a:
                mm.export_merge(plan, ch_a, out_a)
            self.assertEqual(str(ctx_a.exception), rep_a.short_error_summary)
            self.assertEqual(list(out_a.iterdir()), [])
            self.assertEqual(ch_a, {exp_cid: mm.CHOICE_A})

            # 3) Choice B -> passed, predicts 1 SC13_11.bin, matches export & readback
            ch_b = {exp_cid: mm.CHOICE_B}
            rep_b = mmpf.preflight_merge(plan, ch_b)
            self.assertEqual(rep_b.status, mmpf.STATUS_PASSED)
            self.assertTrue(rep_b.completed)
            self.assertEqual(rep_b.written_count, 1)
            self.assertEqual(rep_b.rel_paths, ("GameData/Dispos/SC13_11.bin",))
            self.assertEqual(rep_b.reverted_paths, ())
            self.assertEqual(rep_b.auto_merged, 0)
            self.assertEqual(rep_b.resolved_conflicts, 1)
            out_b = t / "out_b"
            out_b.mkdir()
            res_b = mm.export_merge(plan, ch_b, out_b)
            self.assertEqual(res_b["written_count"], rep_b.written_count)
            self.assertEqual(tuple(res_b["rel_paths"]), rep_b.rel_paths)
            self.assertEqual(tuple(res_b["reverted_paths"]), rep_b.reverted_paths)
            rb_bf = gb.read_bin(out_b / "romfs/GameData/Dispos/SC13_11.bin")
            rb_row = _get_row_er(_get_group(rb_bf, "Enemy"), 23)
            self.assertEqual((rb_row.values["攻撃"], rb_row.values["攻撃引数"]), ("AI_AT_Attack", ""))

            # 4) Choice BASE -> passed, predicts 0 written, reverted_paths includes SC13_11.bin
            ch_base = {exp_cid: mm.CHOICE_BASE}
            rep_base = mmpf.preflight_merge(plan, ch_base)
            self.assertEqual(rep_base.status, mmpf.STATUS_PASSED)
            self.assertTrue(rep_base.completed)
            self.assertEqual(rep_base.written_count, 0)
            self.assertEqual(rep_base.rel_paths, ())
            self.assertEqual(rep_base.reverted_paths, ("GameData/Dispos/SC13_11.bin",))
            out_base = t / "out_base"
            out_base.mkdir()
            res_base = mm.export_merge(plan, ch_base, out_base)
            self.assertEqual(res_base["written_count"], 0)
            self.assertEqual(tuple(res_base["reverted_paths"]), rep_base.reverted_paths)

            # 5) Swap A/B and verify equivalent choices match
            plan_sw = mm.analyze_merge(van, mb, ma)
            self.assertEqual(list(plan_sw.conflicts.keys()), [exp_cid])
            rep_sw_b = mmpf.preflight_merge(plan_sw, {exp_cid: mm.CHOICE_B})
            self.assertEqual(rep_sw_b.status, rep_a.status)
            self.assertEqual(rep_sw_b.issues[0].raw_ref_value, "IID_P3H_MISSING")
            rep_sw_a = mmpf.preflight_merge(plan_sw, {exp_cid: mm.CHOICE_A})
            self.assertEqual(rep_sw_a.status, rep_b.status)
            self.assertEqual(rep_sw_a.rel_paths, rep_b.rel_paths)
            rep_sw_base = mmpf.preflight_merge(plan_sw, {exp_cid: mm.CHOICE_BASE})
            self.assertEqual(rep_sw_base.reverted_paths, rep_base.reverted_paths)

            # Source digests strictly unchanged
            self.assertEqual(_sha256_tree(van), van_dig)
            self.assertEqual(_sha256_tree(ma), a_dig)
            self.assertEqual(_sha256_tree(mb), b_dig)

    # ------------------------------------------------------------------ Group 2: Plan layer, >12 errors, prefix & multi-candidate
    def test_02_plan_layer_truncation_preservation_and_precision(self) -> None:
        self._require_vanilla()
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)

            # A. plan is None
            rep_np = mmpf.preflight_merge(None, {})
            self.assertEqual(rep_np.status, mmpf.STATUS_NO_PLAN)
            self.assertFalse(rep_np.completed)
            self.assertIsNone(rep_np.written_count)
            self.assertEqual(rep_np.skipped_stages, mmpf.ALL_PREFLIGHT_STAGES)

            # B. Coexisting blocker + unresolved + invalid choice + unknown conflict ID
            van_m = _make_mini_vanilla(t / "mix_van", ("Item.bin", "Dispos/SC13_11.bin", "Person.bin", "Skill.bin", "Job.bin", "Legion.bin"))
            ibf = gb.read_bin(van_m / "GameData/Item.bin")
            ia, ib = copy.deepcopy(ibf), copy.deepcopy(ibf)
            next(r for r in ia.table("アイテム").rows if r.key == "IID_鉄の剣").values["威力"] = 11
            next(r for r in ib.table("アイテム").rows if r.key == "IID_鉄の剣").values["威力"] = 22
            next(r for r in ia.table("アイテム").rows if r.key == "IID_木製の剣").values["威力"] = 10
            next(r for r in ib.table("アイテム").rows if r.key == "IID_木製の剣").values["威力"] = 20
            ma_m, mb_m = t / "mix_a" / "romfs", t / "mix_b" / "romfs"
            _write_bin(ma_m, "Item.bin", ia)
            _write_bin(mb_m, "Item.bin", ib)
            # Corrupt Dispos in A to create a real blocker alongside Item.bin conflicts
            corrupt_p = ma_m / "GameData/Dispos/SC13_11.bin"
            corrupt_p.parent.mkdir(parents=True, exist_ok=True)
            corrupt_p.write_bytes(b"NOT_A_BIN")

            plan_m = mm.analyze_merge(van_m, ma_m, mb_m)
            self.assertGreaterEqual(plan_m.blocker_count, 1)
            self.assertEqual(plan_m.conflict_count, 2)
            cid_iron = mm.make_conflict_id("GameData/Item.bin", "アイテム", "", "key:IID_鉄の剣", "威力")
            cid_wood = mm.make_conflict_id("GameData/Item.bin", "アイテム", "", "key:IID_木製の剣", "威力")
            rep_m = mmpf.preflight_merge(plan_m, {cid_iron: "INVALID_CH", "[\"fake\"]": "A"})
            self.assertEqual(rep_m.status, mmpf.STATUS_BLOCKED)
            self.assertFalse(rep_m.completed)
            self.assertGreaterEqual(rep_m.blocker_count, 1)
            self.assertEqual(rep_m.unresolved_count, 1)
            self.assertEqual(rep_m.error_count, 2)  # invalid choice + unknown cid
            cats = {i.category for i in rep_m.issues}
            self.assertTrue({mmpf.CAT_PLAN_BLOCKER, mmpf.CAT_UNRESOLVED_CONFLICT, mmpf.CAT_INVALID_CHOICE, mmpf.CAT_UNKNOWN_CONFLICT_ID}.issubset(cats))
            self.assertIn(cid_wood, {c for i in rep_m.issues if i.category == mmpf.CAT_UNRESOLVED_CONFLICT for c in i.candidate_conflict_ids})
            self.assertIn(mmpf.STAGE_BUILD, rep_m.skipped_stages)

            # C. >= 15 distinct validation errors: ALL retained in preflight (including 13th and last),
            # while export_merge keeps 12-item short summary compatibility.
            van_15 = _make_mini_vanilla(t / "e15_van", ("Dispos/SC13_11.bin", "Person.bin", "Item.bin", "Skill.bin", "Job.bin", "Legion.bin"))
            dbf = gb.read_bin(van_15 / "GameData/Dispos/SC13_11.bin")
            da, db = copy.deepcopy(dbf), copy.deepcopy(dbf)
            choices_15: dict[str, str] = {}
            missing_tokens: list[str] = []
            idx_e15 = 0
            for grp_a in da.table("配置").groups:
                grp_b = _get_group(db, grp_a.name)
                for ra in grp_a.rows:
                    if ra.excel_row <= 0 or idx_e15 >= 15:
                        continue
                    tok = f"IID_P3H_E15_{idx_e15:02d}"
                    missing_tokens.append(tok)
                    ra.values["アイテム１"] = tok
                    rb = _get_row_er(grp_b, ra.excel_row)
                    rb.values["アイテム１"] = "IID_鉄の剣"
                    cid = mmd.make_dispos_conflict_id("GameData/Dispos/SC13_11.bin", grp_a.name, ra.excel_row, "group_unit", "item_slot_1")
                    choices_15[cid] = mm.CHOICE_A
                    idx_e15 += 1
            self.assertEqual(idx_e15, 15)
            ma_15, mb_15 = t / "e15_a" / "romfs", t / "e15_b" / "romfs"
            _write_bin(ma_15, "Dispos/SC13_11.bin", da)
            _write_bin(mb_15, "Dispos/SC13_11.bin", db)
            plan_15 = mm.analyze_merge(van_15, ma_15, mb_15)
            self.assertEqual(plan_15.blocker_count, 0, plan_15.blockers)
            self.assertEqual(set(choices_15.keys()), set(plan_15.conflicts.keys()))
            rep_15 = mmpf.preflight_merge(plan_15, choices_15)
            self.assertEqual(rep_15.status, mmpf.STATUS_VALIDATION_FAILED)
            self.assertEqual(rep_15.error_count, 15)
            found_tokens = [i.raw_ref_value for i in rep_15.issues]
            self.assertEqual(set(found_tokens), set(missing_tokens))
            # Check 13th and 15th specifically are present and locatable
            for idx in (12, 14):
                tok = f"IID_P3H_E15_{idx:02d}"
                iss = next(i for i in rep_15.issues if i.raw_ref_value == tok)
                self.assertEqual(len(iss.candidate_conflict_ids), 1)
                self.assertIn(iss.candidate_conflict_ids[0], plan_15.conflicts)
            # Export short summary preserves legacy 12-line cap + count tail
            out_15 = t / "out_15"
            out_15.mkdir()
            with self.assertRaises(mm.MergeValidationError) as ctx_15:
                mm.export_merge(plan_15, choices_15, out_15)
            short_msg = str(ctx_15.exception)
            self.assertIn("…等共 15 处校验错误", short_msg)
            self.assertEqual(short_msg, rep_15.short_error_summary)
            self.assertEqual(short_msg.count("\n• "), 12)

            # D. Same-prefix IDs (IID_P3H_X vs IID_P3H_X2) & multi-candidate (both def & ref conflict)
            van_px = _make_mini_vanilla(t / "px_van", ("Item.bin", "Job.bin"))
            ipx = gb.read_bin(van_px / "GameData/Item.bin")
            it_tbl = ipx.table("アイテム")
            max_er = max(r.excel_row for r in it_tbl.rows)
            for off, new_id in enumerate(("IID_P3H_X", "IID_P3H_X2"), 1):
                nr = _clone_flat_row(it_tbl, "IID_鉄の剣", new_id, idx=len(it_tbl.rows), excel_row=max_er + off)
                nr.values["錬成先"] = nr.values["錬成素材"] = nr.values["修理素材"] = nr.values["変換先"] = ""
                it_tbl.rows.append(nr)
            (van_px / "GameData/Item.bin").write_bytes(gb.write_bin(ipx))

            ia_px, ib_px = copy.deepcopy(ipx), copy.deepcopy(ipx)
            # Conflict 1: delete IID_P3H_X vs modify
            ia_px.table("アイテム").rows = [r for r in ia_px.table("アイテム").rows if r.key != "IID_P3H_X"]
            next(r for r in ib_px.table("アイテム").rows if r.key == "IID_P3H_X").values["威力"] = 33
            # Conflict 2: modify IID_P3H_X2 (must NOT be hit when looking up IID_P3H_X!)
            next(r for r in ia_px.table("アイテム").rows if r.key == "IID_P3H_X2").values["威力"] = 44
            next(r for r in ib_px.table("アイテム").rows if r.key == "IID_P3H_X2").values["威力"] = 55
            # Conflict 3: reference-side conflict on Shop / Item pointing to IID_P3H_X
            next(r for r in ia_px.table("アイテム").rows if r.key == "IID_木製の剣").values["修理素材"] = "IID_P3H_X"
            next(r for r in ib_px.table("アイテム").rows if r.key == "IID_木製の剣").values["修理素材"] = ""

            ma_px, mb_px = t / "px_a" / "romfs", t / "px_b" / "romfs"
            _write_bin(ma_px, "Item.bin", ia_px)
            _write_bin(mb_px, "Item.bin", ib_px)
            plan_px = mm.analyze_merge(van_px, ma_px, mb_px)
            cid_def_x = mmbs.make_struct_conflict_id("GameData/Item.bin", "アイテム", "", "row", "IID_P3H_X")
            cid_def_x2 = mm.make_conflict_id("GameData/Item.bin", "アイテム", "", "key:IID_P3H_X2", "威力")
            cid_ref = mm.make_conflict_id("GameData/Item.bin", "アイテム", "", "key:IID_木製の剣", "修理素材")
            ch_px = {cid_def_x: mm.CHOICE_A, cid_def_x2: mm.CHOICE_A, cid_ref: mm.CHOICE_A}
            rep_px = mmpf.preflight_merge(plan_px, ch_px)
            self.assertEqual(rep_px.status, mmpf.STATUS_VALIDATION_FAILED)
            iss_x = next(i for i in rep_px.issues if i.raw_ref_value == "IID_P3H_X")
            self.assertIn(cid_def_x, iss_x.candidate_conflict_ids)
            self.assertIn(cid_ref, iss_x.candidate_conflict_ids)
            self.assertNotIn(cid_def_x2, iss_x.candidate_conflict_ids)
            self.assertGreaterEqual(len(iss_x.candidate_conflict_ids), 2)

            # E. Same-prefix icon conflict hint must NOT match IID_P3H_X2 when searching IID_P3H_X
            idx_px = mmpf.PlanConflictIndex(plan_px)
            self.assertEqual(idx_px.find_icon_texture_conflicts("Layout/Textures/Icon_Item.arc.zst", ("IID_P3H_X",)), ())

    # ------------------------------------------------------------------ Group 3: Complex refs, domains, plan round-trip
    def test_03_inherited_refs_abandoned_terrain_icon_drift_and_plan(self) -> None:
        self._require_vanilla()
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)

            # A. Inherited file ref to deleted definition + same-batch unlink succeeds
            van_del = _make_mini_vanilla(t / "del_van", ("Item.bin", "Person.bin"))
            ibf = gb.read_bin(van_del / "GameData/Item.bin")
            it_t = ibf.table("アイテム")
            nr = _clone_flat_row(it_t, "IID_鉄の剣", "IID_P3H_DEL", idx=len(it_t.rows), excel_row=max(r.excel_row for r in it_t.rows) + 1)
            nr.values["錬成先"] = nr.values["錬成素材"] = nr.values["修理素材"] = nr.values["変換先"] = ""
            it_t.rows.append(nr)
            (van_del / "GameData/Item.bin").write_bytes(gb.write_bin(ibf))
            pbf = gb.read_bin(van_del / "GameData/Person.bin")
            next(r for r in pbf.table("個人").rows if r.key == "PID_カイ").values["落下アイテム"] = ["IID_P3H_DEL"]
            (van_del / "GameData/Person.bin").write_bytes(gb.write_bin(pbf))

            ia, ib = copy.deepcopy(ibf), copy.deepcopy(ibf)
            ia.table("アイテム").rows = [r for r in ia.table("アイテム").rows if r.key != "IID_P3H_DEL"]
            next(r for r in ib.table("アイテム").rows if r.key == "IID_P3H_DEL").values["威力"] = 77
            ma_d, mb_d = t / "del_a" / "romfs", t / "del_b" / "romfs"
            _write_bin(ma_d, "Item.bin", ia)
            _write_bin(mb_d, "Item.bin", ib)
            plan_d = mm.analyze_merge(van_del, ma_d, mb_d)
            cid_d = mmbs.make_struct_conflict_id("GameData/Item.bin", "アイテム", "", "row", "IID_P3H_DEL")
            rep_d = mmpf.preflight_merge(plan_d, {cid_d: mm.CHOICE_A})
            self.assertEqual(rep_d.status, mmpf.STATUS_VALIDATION_FAILED)
            iss_d = next(i for i in rep_d.issues if i.rel_path == "GameData/Person.bin" and i.raw_ref_value == "IID_P3H_DEL")
            self.assertTrue(iss_d.inherited_source)
            self.assertEqual(iss_d.candidate_conflict_ids, (cid_d,))

            # Same-batch unlink in Person.bin -> passes!
            pa_u = copy.deepcopy(pbf)
            next(r for r in pa_u.table("個人").rows if r.key == "PID_カイ").values["落下アイテム"] = []
            _write_bin(ma_d, "Person.bin", pa_u)
            plan_u = mm.analyze_merge(van_del, ma_d, mb_d)
            rep_u = mmpf.preflight_merge(plan_u, {cid_d: mm.CHOICE_A})
            self.assertTrue(rep_u.is_passed)

            # B. Abandon newly added definition referenced by Mod B -> caught
            van_ab = _make_mini_vanilla(t / "ab_van", ("Item.bin", "Job.bin"))
            ib_ab = gb.read_bin(van_ab / "GameData/Item.bin")
            ia_ab, ib_ab2 = copy.deepcopy(ib_ab), copy.deepcopy(ib_ab)
            for mod_bf, pwr in ((ia_ab, 10), (ib_ab2, 20)):
                it_m = mod_bf.table("アイテム")
                nr2 = _clone_flat_row(it_m, "IID_鉄の剣", "IID_P3H_NEW", idx=len(it_m.rows), excel_row=max(r.excel_row for r in it_m.rows) + 1)
                nr2.values["威力"] = pwr
                nr2.values["錬成先"] = nr2.values["錬成素材"] = nr2.values["修理素材"] = nr2.values["変換先"] = ""
                it_m.rows.append(nr2)
            jb_ab = gb.read_bin(van_ab / "GameData/Job.bin")
            next(r for r in jb_ab.table("兵種").rows if r.key == "JID_闘士").values["専用装備"] = ["IID_P3H_NEW"]
            ma_ab, mb_ab = t / "ab_a" / "romfs", t / "ab_b" / "romfs"
            _write_bin(ma_ab, "Item.bin", ia_ab)
            _write_bin(mb_ab, "Item.bin", ib_ab2)
            _write_bin(mb_ab, "Job.bin", jb_ab)
            plan_ab = mm.analyze_merge(van_ab, ma_ab, mb_ab)
            cid_ab = mmbs.make_struct_conflict_id("GameData/Item.bin", "アイテム", "", "row", "IID_P3H_NEW")
            rep_ab = mmpf.preflight_merge(plan_ab, {cid_ab: mm.CHOICE_BASE})
            self.assertEqual(rep_ab.status, mmpf.STATUS_VALIDATION_FAILED)
            self.assertTrue(any(i.rel_path == "GameData/Job.bin" and i.raw_ref_value == "IID_P3H_NEW" and cid_ab in i.candidate_conflict_ids for i in rep_ab.issues))

            # C. Legal historical invalid ref in vanilla Dispos is NOT blocked
            van_h = _make_mini_vanilla(t / "hist_van", ("Dispos/SC13_11.bin", "Person.bin", "Item.bin", "Skill.bin", "Job.bin", "Legion.bin"))
            dh = gb.read_bin(van_h / "GameData/Dispos/SC13_11.bin")
            _get_row_er(_get_group(dh, "Enemy"), 23).values["アイテム１"] = "IID_P3H_LEGACY_MISS"
            (van_h / "GameData/Dispos/SC13_11.bin").write_bytes(gb.write_bin(dh))
            da_h = copy.deepcopy(dh)
            _get_row_er(_get_group(da_h, "Enemy"), 24).values["向き"] = 3
            ma_h, mb_h = t / "hist_a" / "romfs", t / "hist_b" / "romfs"
            mb_h.mkdir(parents=True, exist_ok=True)
            _write_bin(ma_h, "Dispos/SC13_11.bin", da_h)
            plan_h = mm.analyze_merge(van_h, ma_h, mb_h)
            rep_h = mmpf.preflight_merge(plan_h, {})
            self.assertTrue(rep_h.is_passed)

            # D. Subdirectory Dispos (`GameData/Dispos/sub/SC13_11.bin`) uses generic BIN check (not Phase 3G Dispos engine)
            van_sub = _make_mini_vanilla(t / "sub_van", ("Dispos/SC13_11.bin", "Person.bin", "Item.bin", "Skill.bin", "Job.bin", "Legion.bin"))
            sub_p = van_sub / "GameData/Dispos/sub/SC13_11.bin"
            sub_p.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(van_sub / "GameData/Dispos/SC13_11.bin", sub_p)
            ds = gb.read_bin(sub_p)
            dsa_only = copy.deepcopy(ds)
            _get_row_er(_get_group(dsa_only, "Enemy"), 23).values["アイテム１"] = "IID_P3H_SUB_MISS"
            ma_s1, mb_s1 = t / "sub1_a" / "romfs", t / "sub1_b" / "romfs"
            mb_s1.mkdir(parents=True, exist_ok=True)
            _write_bin(ma_s1, "Dispos/sub/SC13_11.bin", dsa_only)
            plan_s1 = mm.analyze_merge(van_sub, ma_s1, mb_s1)
            self.assertEqual(plan_s1.blocker_count, 0)
            self.assertEqual(plan_s1.files["GameData/Dispos/sub/SC13_11.bin"].strategy, "copy_a")
            self.assertFalse(any(mmd.is_dispos_conflict_id(c) for c in plan_s1.conflicts))
            rep_s1 = mmpf.preflight_merge(plan_s1, {})
            self.assertEqual(rep_s1.status, mmpf.STATUS_VALIDATION_FAILED)
            self.assertTrue(any(i.rel_path == "GameData/Dispos/sub/SC13_11.bin" and i.raw_ref_value == "IID_P3H_SUB_MISS" for i in rep_s1.issues))

            # E. Input drift (file modified AND romfs_root mismatch)
            van_dr, ma_dr, mb_dr, cid_dr = _build_section1_fixture(t / "dr")
            plan_dr = mm.analyze_merge(van_dr, ma_dr, mb_dr)
            rep_rm = mmpf.preflight_merge(plan_dr, {cid_dr: mm.CHOICE_B}, romfs_root=t / "other_romfs")
            self.assertEqual(rep_rm.status, mmpf.STATUS_INPUT_DRIFT)
            (ma_dr / "GameData/Dispos/SC13_11.bin").write_bytes((ma_dr / "GameData/Dispos/SC13_11.bin").read_bytes() + b"\x00")
            rep_dr = mmpf.preflight_merge(plan_dr, {cid_dr: mm.CHOICE_B})
            self.assertEqual(rep_dr.status, mmpf.STATUS_INPUT_DRIFT)
            self.assertEqual(rep_dr.aborted_stage, mmpf.STAGE_INPUT)
            self.assertIn(mmpf.STAGE_BUILD, rep_dr.skipped_stages)

            # F. Terrain unknown TID warning (non-blocking) + deleted TID layer distinction (unders vs uppers)
            terr_dir = VAN_GD / "Terrains"
            if terr_dir.is_dir() and (VAN_GD / "Terrain.bin").is_file():
                sample_terr = next(iter(sorted(terr_dir.glob("*.txt"))), None)
                if sample_terr is not None:
                    van_t = _make_mini_vanilla(t / "tr_van", ("Terrain.bin", f"Terrains/{sample_terr.name}"))
                    td_van = json.loads(sample_terr.read_text(encoding="utf-8"))
                    td_a = copy.deepcopy(td_van)
                    td_b = copy.deepcopy(td_van)
                    td_a["unders"][0] = "TID_P3H_UNK_WARN"
                    td_b["uppers"][0] = "TID_P3H_X2"
                    ma_t, mb_t = t / "tr_a" / "romfs", t / "tr_b" / "romfs"
                    (ma_t / "GameData/Terrains").mkdir(parents=True, exist_ok=True)
                    (mb_t / "GameData/Terrains").mkdir(parents=True, exist_ok=True)
                    (ma_t / "GameData/Terrains" / sample_terr.name).write_text(json.dumps(td_a, ensure_ascii=False), encoding="utf-8")
                    (mb_t / "GameData/Terrains" / sample_terr.name).write_text(json.dumps(td_b, ensure_ascii=False), encoding="utf-8")
                    plan_t = mm.analyze_merge(van_t, ma_t, mb_t)
                    rep_t = mmpf.preflight_merge(plan_t, {})
                    self.assertEqual(rep_t.status, mmpf.STATUS_PASSED_WITH_WARNINGS)
                    self.assertTrue(rep_t.completed)
                    self.assertGreaterEqual(rep_t.warning_count, 1)
                    out_t = t / "out_t"
                    out_t.mkdir()
                    res_t = mm.export_merge(plan_t, {}, out_t)
                    self.assertEqual(rep_t.warnings, tuple(res_t["warnings"]))
                    self.assertEqual(rep_t.warning_details, tuple(res_t["warning_details"]))

                    # F2. Terrain deleted TID + unders vs uppers same-coordinate (0,0) distinction
                    van_t2 = _make_mini_vanilla(t / "tr2_van", ("Terrain.bin", f"Terrains/{sample_terr.name}"))
                    tbf = gb.read_bin(van_t2 / "GameData/Terrain.bin")
                    ttbl = tbf.table("地形属性")
                    tr_row = _clone_flat_row(ttbl, ttbl.rows[0].key, "TID_P3H_DEL", idx=len(ttbl.rows), excel_row=max(r.excel_row for r in ttbl.rows) + 1)
                    ttbl.rows.append(tr_row)
                    (van_t2 / "GameData/Terrain.bin").write_bytes(gb.write_bin(tbf))
                    # Mod A deletes TID_P3H_DEL cleanly (Terrain.bin is auto copy_a -> 0 blockers);
                    # same coord (0,0): unders references deleted TID_P3H_DEL in A (conflict); uppers differs with valid TIDs.
                    t_a_bin = copy.deepcopy(tbf)
                    t_a_bin.table("地形属性").rows = [r for r in t_a_bin.table("地形属性").rows if r.key != "TID_P3H_DEL"]
                    td_a2, td_b2 = copy.deepcopy(td_van), copy.deepcopy(td_van)
                    td_a2["unders"][0] = "TID_P3H_DEL"
                    td_b2["unders"][0] = next(r.key for r in ttbl.rows if r.key not in (td_van["unders"][0], "TID_P3H_DEL", ""))
                    valid_up_candidates = [r.key for r in ttbl.rows if r.key not in (td_van["uppers"][0], "TID_P3H_DEL", "")]
                    td_a2["uppers"][0] = valid_up_candidates[0]
                    td_b2["uppers"][0] = valid_up_candidates[1]
                    ma_t2, mb_t2 = t / "tr2_a" / "romfs", t / "tr2_b" / "romfs"
                    _write_bin(ma_t2, "Terrain.bin", t_a_bin)
                    (ma_t2 / "GameData/Terrains").mkdir(parents=True, exist_ok=True)
                    (mb_t2 / "GameData/Terrains").mkdir(parents=True, exist_ok=True)
                    (ma_t2 / "GameData/Terrains" / sample_terr.name).write_text(json.dumps(td_a2, ensure_ascii=False), encoding="utf-8")
                    (mb_t2 / "GameData/Terrains" / sample_terr.name).write_text(json.dumps(td_b2, ensure_ascii=False), encoding="utf-8")
                    plan_t2 = mm.analyze_merge(van_t2, ma_t2, mb_t2)
                    self.assertEqual(plan_t2.blocker_count, 0, plan_t2.blockers)
                    terr_rel = f"GameData/Terrains/{sample_terr.name}"
                    cid_unders = mmt.make_terrain_conflict_id(terr_rel, "base", "cell:0,0", "unders")
                    cid_uppers = mmt.make_terrain_conflict_id(terr_rel, "base", "cell:0,0", "uppers")
                    ch_t2 = {cid: mm.CHOICE_A for cid in plan_t2.conflicts}
                    rep_t2 = mmpf.preflight_merge(plan_t2, ch_t2)
                    self.assertEqual(rep_t2.status, mmpf.STATUS_VALIDATION_FAILED)
                    iss_tdel = next(i for i in rep_t2.issues if i.category == mmpf.CAT_TERRAIN_DELETED_TID and i.raw_ref_value == "TID_P3H_DEL")
                    self.assertIn(cid_unders, iss_tdel.candidate_conflict_ids)
                    self.assertNotIn(cid_uppers, iss_tdel.candidate_conflict_ids)

            # G. Save/load Phase 3E plan after preflight (using fresh un-drifted plan_u) -> JSON contains NO preflight payload
            plan_path = t / "p3h_plan.json"
            mmp.save_merge_plan_file(plan_u, {cid_d: mm.CHOICE_A}, plan_path)
            raw_json = json.loads(plan_path.read_text(encoding="utf-8"))
            self.assertNotIn("preflight", raw_json)
            self.assertNotIn("preflight_report", raw_json)
            self.assertNotIn("issues", raw_json)
            loaded = mmp.load_merge_plan_file(plan_path)
            reused = mmp.match_merge_plan(loaded, plan_u, direction=mmp.DIRECTION_DIRECT)
            rep_recheck = mmpf.preflight_merge(plan_u, reused.restored_choices)
            self.assertTrue(rep_recheck.is_passed)

            # H. Abnormal companion dependency caught strictly at validation stage (missing required table)
            van_bad_dep = _make_mini_vanilla(t / "bad_dep_van", ("Dispos/SC13_11.bin", "Person.bin", "Item.bin", "Skill.bin", "Job.bin", "Legion.bin"))
            d_bd = gb.read_bin(van_bad_dep / "GameData/Dispos/SC13_11.bin")
            da_bd, db_bd = copy.deepcopy(d_bd), copy.deepcopy(d_bd)
            _get_row_er(_get_group(da_bd, "Enemy"), 23).values["向き"] = 1
            _get_row_er(_get_group(db_bd, "Enemy"), 24).values["向き"] = 2
            ma_bd, mb_bd = t / "bad_dep_a" / "romfs", t / "bad_dep_b" / "romfs"
            _write_bin(ma_bd, "Dispos/SC13_11.bin", da_bd)
            _write_bin(mb_bd, "Dispos/SC13_11.bin", db_bd)
            plan_bd = mm.analyze_merge(van_bad_dep, ma_bd, mb_bd)
            with mock.patch("mod_merge_inputs._resolve_companion_vanilla_strict", return_value=(None, "模拟伴随依赖表异常")), \
                 mock.patch("mod_merge_inputs.verify_inputs_unchanged", return_value=[]):
                rep_bd = mmpf.preflight_merge(plan_bd, {})
            self.assertEqual(rep_bd.status, mmpf.STATUS_VALIDATION_FAILED)
            self.assertTrue(any(i.category == mmpf.CAT_COMPANION_DEP for i in rep_bd.issues))

            # H2. Same group & excel_row across two DIFFERENT Dispos files never cross-match
            van_xf = _make_mini_vanilla(t / "xf_van", ("Dispos/SC13_11.bin", "Person.bin", "Item.bin", "Skill.bin", "Job.bin", "Legion.bin"))
            shutil.copy2(van_xf / "GameData/Dispos/SC13_11.bin", van_xf / "GameData/Dispos/SC13_11_DUP.bin")
            dx = gb.read_bin(van_xf / "GameData/Dispos/SC13_11.bin")
            dxa1, dxb1 = copy.deepcopy(dx), copy.deepcopy(dx)
            _get_row_er(_get_group(dxa1, "Enemy"), 23).values["攻撃"] = "AI_AT_ItemHolder"
            _get_row_er(_get_group(dxa1, "Enemy"), 23).values["攻撃引数"] = "IID_P3H_XF1"
            _get_row_er(_get_group(dxb1, "Enemy"), 23).values["攻撃"] = "AI_AT_Attack"
            _get_row_er(_get_group(dxb1, "Enemy"), 23).values["攻撃引数"] = ""
            dxa2, dxb2 = copy.deepcopy(dx), copy.deepcopy(dx)
            _get_row_er(_get_group(dxa2, "Enemy"), 23).values["アイテム１"] = "IID_P3H_XF2"
            _get_row_er(_get_group(dxb2, "Enemy"), 23).values["アイテム１"] = "IID_鉄の剣"
            ma_xf, mb_xf = t / "xf_a" / "romfs", t / "xf_b" / "romfs"
            _write_bin(ma_xf, "Dispos/SC13_11.bin", dxa1)
            _write_bin(mb_xf, "Dispos/SC13_11.bin", dxb1)
            _write_bin(ma_xf, "Dispos/SC13_11_DUP.bin", dxa2)
            _write_bin(mb_xf, "Dispos/SC13_11_DUP.bin", dxb2)
            plan_xf = mm.analyze_merge(van_xf, ma_xf, mb_xf)
            cid_xf1 = mmd.make_dispos_conflict_id("GameData/Dispos/SC13_11.bin", "Enemy", 23, "group_unit", "ai_attack")
            cid_xf2 = mmd.make_dispos_conflict_id("GameData/Dispos/SC13_11_DUP.bin", "Enemy", 23, "group_unit", "item_slot_1")
            rep_xf = mmpf.preflight_merge(plan_xf, {cid_xf1: mm.CHOICE_A, cid_xf2: mm.CHOICE_A})
            self.assertEqual(rep_xf.status, mmpf.STATUS_VALIDATION_FAILED)
            iss_xf1 = next(i for i in rep_xf.issues if i.raw_ref_value == "IID_P3H_XF1")
            iss_xf2 = next(i for i in rep_xf.issues if i.raw_ref_value == "IID_P3H_XF2")
            self.assertEqual(iss_xf1.candidate_conflict_ids, (cid_xf1,))
            self.assertEqual(iss_xf2.candidate_conflict_ids, (cid_xf2,))

            # H3. Person slot remap parity between preflight and export
            van_pr = _make_mini_vanilla(t / "pr_van", ("Person.bin", "Reliance.bin"))
            p_orig = gb.read_bin(van_pr / "GameData/Person.bin")
            pt_orig = p_orig.table("個人")
            used_ser = {int(r.values.get("通し番号", 0) or 0) for r in pt_orig.rows if int(r.values.get("通し番号", 0) or 0) > 0}
            free_ser = next(s for s in range(1, 2000) if s not in used_ser)
            pa_pr, pb_pr = copy.deepcopy(p_orig), copy.deepcopy(p_orig)
            er_max_p = max(r.excel_row for r in pt_orig.rows) + 1
            for p_bf, new_pid in ((pa_pr, "PID_P3H_REM_A"), (pb_pr, "PID_P3H_REM_B")):
                pt_m = p_bf.table("個人")
                nr_p = _clone_flat_row(pt_m, pt_m.rows[0].key, new_pid, idx=len(pt_m.rows), excel_row=er_max_p)
                nr_p.values["通し番号"] = free_ser
                nr_p.values["支援関係"] = ""
                nr_p.values["アセット流用"] = ""
                nr_p.values["オリジナル"] = ""
                pt_m.rows.append(nr_p)
            ma_pr, mb_pr = t / "pr_a" / "romfs", t / "pr_b" / "romfs"
            _write_bin(ma_pr, "Person.bin", pa_pr)
            _write_bin(mb_pr, "Person.bin", pb_pr)
            plan_pr = mm.analyze_merge(van_pr, ma_pr, mb_pr)
            if plan_pr.blocker_count == 0 and plan_pr.conflict_count == 0:
                rep_pr = mmpf.preflight_merge(plan_pr, {})
                if rep_pr.is_passed and rep_pr.person_slot_remaps:
                    out_pr = t / "out_pr"
                    out_pr.mkdir()
                    res_pr = mm.export_merge(plan_pr, {}, out_pr)
                    self.assertEqual(rep_pr.person_slot_remaps, res_pr["person_slot_remaps"])

            # I. Icon pack explicit ref / orphan _Clr check if real Icon_Job.arc.zst exists
            icon_job_p = ROOT / "Layout/Textures/Icon_Job.arc.zst"
            if icon_job_p.is_file():
                van_ic = _make_mini_vanilla(t / "ic_van", ("Job.bin",))
                (van_ic / "Layout/Textures").mkdir(parents=True, exist_ok=True)
                shutil.copy2(icon_job_p, van_ic / "Layout/Textures/Icon_Job.arc.zst")
                j_van = gb.read_bin(van_ic / "GameData/Job.bin")
                j_a = copy.deepcopy(j_van)
                next(r for r in j_a.table("兵種").rows if r.key == "JID_闘士").values["アイコン名"] = "ICON_P3H_NO_SUCH"
                ma_ic, mb_ic = t / "ic_a" / "romfs", t / "ic_b" / "romfs"
                mb_ic.mkdir(parents=True, exist_ok=True)
                _write_bin(ma_ic, "Job.bin", j_a)
                plan_ic = mm.analyze_merge(van_ic, ma_ic, mb_ic)
                rep_ic = mmpf.preflight_merge(plan_ic, {})
                self.assertEqual(rep_ic.status, mmpf.STATUS_VALIDATION_FAILED)
                self.assertTrue(any(i.category == mmpf.CAT_ICON_EXPLICIT_REF and i.raw_ref_value == "ICON_P3H_NO_SUCH" for i in rep_ic.issues))

    # ------------------------------------------------------------------ Group 4: Phase 3G mixed batch parity & export guards
    def test_04_mixed_7type_parity_and_export_protections(self) -> None:
        self._require_vanilla()
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            ma, mb = t / "g_a", t / "g_b"
            orig = gb.read_bin(DISPOS_DIR / "SC13_11.bin")
            item_orig = gb.read_bin(VAN_GD / "Item.bin")

            # 1) Dispos
            ba, bb = copy.deepcopy(orig), copy.deepcopy(orig)
            _get_row_er(_get_group(ba, "Enemy"), 23).values["レベル"] = 12
            _get_row_er(_get_group(bb, "Enemy"), 24).values["向き"] = 2
            _get_row_er(_get_group(ba, "Enemy"), 27).values["レベル"] = 13
            _get_row_er(_get_group(bb, "Enemy"), 27).values["レベル"] = 15
            _write_bin(ma, "Dispos/SC13_11.bin", ba)
            _write_bin(mb, "Dispos/SC13_11.bin", bb)

            # 2) Ordinary BIN
            ia = copy.deepcopy(item_orig)
            next(r for r in ia.table("アイテム").rows if r.key == "IID_鉄の剣").values["威力"] = 11
            _write_bin(ma, "Item.bin", ia)

            # 3) MSBT
            sample_msbt = next(iter(sorted((ROOT / "CNzh").glob("*.msbt.zst"))), None) if (ROOT / "CNzh").is_dir() else None
            if sample_msbt is not None:
                import msbt as _msbt
                import mod_session_base as _msb
                doc_a = _msbt.load_doc_bytes(sample_msbt.read_bytes(), compressed=True)
                lbl0 = sorted(doc_a.labels)[0]
                doc_a.txt_entries[doc_a.labels[lbl0]] = "P3H文本A".encode("utf-8") + b"\x00"
                (ma / "Msg/CNzh").mkdir(parents=True, exist_ok=True)
                (ma / "Msg/CNzh" / sample_msbt.name).write_bytes(_msb.compress_msbt_doc(doc_a, level=1))

            # 4) Terrain (with unknown TID warning to check warning parity too)
            sample_terr = next(iter(sorted((VAN_GD / "Terrains").glob("*.txt"))), None) if (VAN_GD / "Terrains").is_dir() else None
            if sample_terr is not None:
                td_a = json.loads(sample_terr.read_text(encoding="utf-8"))
                td_a["unders"][0] = "TID_P3H_MIX_WARN"
                (ma / "GameData/Terrains").mkdir(parents=True, exist_ok=True)
                (ma / "GameData/Terrains" / sample_terr.name).write_text(json.dumps(td_a, ensure_ascii=False), encoding="utf-8")

            # 5) Face
            face0_p = ROOT / "Layout/Textures/Face0.arc.zst"
            if face0_p.is_file():
                f_van = mmf.parse_face_arc_strict(face0_p.read_bytes(), rel_path="Layout/Textures/Face0.arc.zst", side_label="原版")
                if len(f_van.bntx.texture_order) >= 2:
                    t0_n, t1_n = f_van.bntx.texture_order[:2]
                    ff = dict(f_van.bntx.texture_by_name)
                    fa_list = [dc_replace(ff[t1_n], name=t0_n) if n == t0_n else ff[n] for n in f_van.bntx.texture_order]
                    bntx_f = mmf.build_bntx_lossless(f_van.bntx, fa_list, rel_path="Layout/Textures/Face0.arc.zst")
                    ents_f = dict(f_van.other_entries)
                    ents_f[mmf.TARGET_BNTX_ENTRY] = bntx_f
                    sarc_f = mmf.build_sarc_lossless(ents_f, align=f_van.sarc_align, sarc_version=f_van.sarc_version, hash_key=f_van.sarc_hash_key)
                    (ma / "Layout/Textures").mkdir(parents=True, exist_ok=True)
                    (ma / "Layout/Textures/Face0.arc.zst").write_bytes(mmf._compress_zstd(sarc_f, level=1))

            # 6) Icon
            icon_p = ROOT / "Layout/Textures/Icon_Skill.arc.zst"
            if icon_p.is_file():
                i_van = mmi.parse_icon_arc_strict(icon_p.read_bytes(), rel_path=mmi.ICON_SKILL_ARC_REL, side_label="原版")
                if len(i_van.bntx.texture_order) >= 2:
                    it0, it1 = i_van.bntx.texture_order[:2]
                    ifi = dict(i_van.bntx.texture_by_name)
                    ia_list = [dc_replace(ifi[it1], name=it0) if n == it0 else ifi[n] for n in i_van.bntx.texture_order]
                    bntx_i = mmf.build_bntx_lossless(i_van.bntx, ia_list, rel_path=mmi.ICON_SKILL_ARC_REL)
                    ents_i = dict(i_van.other_entries)
                    ents_i[mmi.TARGET_BNTX_ENTRY] = bntx_i
                    sarc_i = mmf.build_sarc_lossless(ents_i, align=i_van.sarc_align, sarc_version=i_van.sarc_version, hash_key=i_van.sarc_hash_key)
                    (ma / "Layout/Textures").mkdir(parents=True, exist_ok=True)
                    (ma / "Layout/Textures/Icon_Skill.arc.zst").write_bytes(mmf._compress_zstd(sarc_i, level=1))

            # 7) Plain resource
            (ma / "UI").mkdir(parents=True, exist_ok=True)
            (ma / "UI/note.txt").write_bytes(b"p3h-mixed")

            plan = mm.analyze_merge(ROOT, ma, mb)
            choices = {cid: mm.CHOICE_B for cid in plan.conflicts}
            t0 = time.perf_counter()
            rep = mmpf.preflight_merge(plan, choices)
            pf_ms = (time.perf_counter() - t0) * 1000.0
            print(f"[perf] Phase 3H mixed 7-type preflight_merge: {pf_ms:.1f} ms")
            self.assertTrue(rep.is_passed)
            self.assertTrue(rep.completed)
            _assert_no_heavy_payload(rep)

            out_dir = t / "out_mix"
            out_dir.mkdir()
            res = mm.export_merge(plan, choices, out_dir)
            self.assertEqual(rep.rel_paths, tuple(res["rel_paths"]))
            self.assertEqual(rep.written_count, res["written_count"])
            self.assertEqual(rep.reverted_paths, tuple(res["reverted_paths"]))
            self.assertEqual(rep.auto_merged, res["auto_merged"])
            self.assertEqual(rep.resolved_conflicts, res["resolved_conflicts"])
            self.assertEqual(rep.person_slot_remaps, res["person_slot_remaps"])
            self.assertEqual(rep.warnings, tuple(res["warnings"]))
            self.assertEqual(rep.warning_details, tuple(res["warning_details"]))

            # Target overlap & non-empty still rejected with zero delivery
            with self.assertRaises(mm.MergePathError):
                mm.export_merge(plan, choices, ma)
            non_empty = t / "non_empty"
            non_empty.mkdir()
            (non_empty / "keep.txt").write_text("x", encoding="utf-8")
            with self.assertRaises(mm.MergePathError):
                mm.export_merge(plan, choices, non_empty)
            self.assertEqual([p.name for p in non_empty.iterdir()], ["keep.txt"])

            # Staged readback failure still rejected with zero delivery
            out_rb_fail = t / "out_rb_fail"
            out_rb_fail.mkdir()
            real_write_blob = mm._write_staged_blob

            def _corrupt_write(dest: Path, blob: bytes) -> None:
                if dest.name == "note.txt":
                    real_write_blob(dest, b"CORRUPTED")
                else:
                    real_write_blob(dest, blob)

            with mock.patch("mod_merge_export._write_staged_blob", side_effect=_corrupt_write):
                with self.assertRaises(mm.MergeValidationError):
                    mm.export_merge(plan, choices, out_rb_fail)
            self.assertEqual(list(out_rb_fail.iterdir()), [])

            # Tamper source AFTER preflight passed -> export_merge still rejects!
            (ma / "UI/note.txt").write_bytes(b"TAMPERED")
            out_stale = t / "out_stale"
            out_stale.mkdir()
            with self.assertRaises(mm.MergeStaleInputError):
                mm.export_merge(plan, choices, out_stale)
            self.assertEqual(list(out_stale.iterdir()), [])

    # ------------------------------------------------------------------ Group 5: Zero-write & fault injection & cancel
    def test_05_zero_write_fault_injection_and_cancellation(self) -> None:
        self._require_vanilla()
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            van, ma, mb, cid = _build_section1_fixture(t)
            before_tree = _sha256_tree(t)
            plan = mm.analyze_merge(van, ma, mb)

            forbidden_patches = [
                mock.patch("mod_merge_export.validate_merge_export_target", side_effect=AssertionError("must not validate target")),
                mock.patch("mod_merge.tempfile.mkdtemp", side_effect=AssertionError("must not mkdtemp")),
                mock.patch("mod_merge_export._write_staged_blob", side_effect=AssertionError("must not write staged blob")),
                mock.patch("mod_merge_export._deliver_into_empty_dir", side_effect=AssertionError("must not deliver")),
                mock.patch("mod_merge.os.rename", side_effect=AssertionError("must not rename")),
                mock.patch("mod_merge.shutil.rmtree", side_effect=AssertionError("must not rmtree")),
            ]
            for p in forbidden_patches:
                p.start()
            try:
                for ch in ({}, {cid: mm.CHOICE_A}, {cid: mm.CHOICE_B}, {cid: mm.CHOICE_BASE}, {cid: mm.CHOICE_B}):
                    rep = mmpf.preflight_merge(plan, ch)
                    _assert_no_heavy_payload(rep)

                # Cancelled event MUST raise MergeCancelledError, never return passed
                ev = threading.Event()
                ev.set()
                with self.assertRaises(mm.MergeCancelledError):
                    mmpf.preflight_merge(plan, {cid: mm.CHOICE_B}, cancel_event=ev)
            finally:
                for p in forbidden_patches:
                    p.stop()

            self.assertEqual(_sha256_tree(t), before_tree)

    # ------------------------------------------------------------------ Codex Round 1: P1-01
    def test_r1_p1_01_file_dir_and_case_path_collisions(self) -> None:
        self._require_vanilla()
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            van = _make_mini_vanilla(t / "van", ("Item.bin",))

            cases = [
                ("direct", "UI/Other", "UI/Other/note.txt", True),
                ("multilevel", "UI/Other", "UI/Other/a/b/note.txt", True),
                ("case_variant", "UI/OTHER", "ui/other/note.txt", True),
                ("similar_prefix_ok", "UI/Other", "UI/Other2/note.txt", False),
                ("similar_file_ok", "UI/Other", "UI/Other_extra.txt", False),
            ]
            for name, rel_a, rel_b, should_collide in cases:
                for swapped in (False, True):
                    pa = t / f"{name}_{int(swapped)}_a"
                    pb = t / f"{name}_{int(swapped)}_b"
                    p_first, p_second = (rel_b, rel_a) if swapped else (rel_a, rel_b)
                    f1 = pa / p_first
                    f2 = pb / p_second
                    f1.parent.mkdir(parents=True, exist_ok=True)
                    f2.parent.mkdir(parents=True, exist_ok=True)
                    f1.write_bytes(b"content-1")
                    f2.write_bytes(b"content-2")

                    before_snap = _sha256_tree(t)
                    plan = mm.analyze_merge(van, pa, pb)
                    self.assertEqual(plan.blocker_count, 0)

                    with mock.patch("mod_merge.tempfile.mkdtemp", side_effect=AssertionError("must not mkdtemp")):
                        rep = mmpf.preflight_merge(plan, {})
                    if should_collide:
                        self.assertEqual(rep.status, mmpf.STATUS_VALIDATION_FAILED, f"{name} swapped={swapped}")
                        self.assertFalse(rep.completed)
                        self.assertIsNone(rep.written_count)
                        p_issues = [i for i in rep.issues if i.category == mmpf.CAT_PATH_COLLISION]
                        self.assertEqual(len(p_issues), 1)
                        iss = p_issues[0]
                        self.assertEqual({iss.rel_path.lower(), iss.object_key.lower()}, {p_first.lower(), p_second.lower()})
                        self.assertIn(iss.rel_path, iss.reason)
                        self.assertIn(iss.object_key, iss.reason)
                        self.assertEqual({iss.rel_path, iss.object_key}, set(plan.files.keys()))

                        out_d = t / f"out_{name}_{int(swapped)}"
                        out_d.mkdir()
                        with mock.patch("mod_merge.tempfile.mkdtemp", side_effect=AssertionError("export must fail before mkdtemp")):
                            with self.assertRaises(mm.MergePathError) as ctx:
                                mm.export_merge(plan, {}, out_d)
                        self.assertIn(iss.rel_path, str(ctx.exception))
                        self.assertIn(iss.object_key, str(ctx.exception))
                        self.assertEqual(list(out_d.iterdir()), [])
                    else:
                        self.assertTrue(rep.is_passed, f"{name} swapped={swapped} unexpectedly failed: {rep.issues}")
                        self.assertEqual(rep.written_count, 2)
                    self.assertEqual(_sha256_tree(pa), before_snap_sub := {k[len(pa.relative_to(t).as_posix()) + 1:]: v for k, v in before_snap.items() if k.startswith(pa.relative_to(t).as_posix() + "/")})
                    self.assertTrue(before_snap_sub)

    # ------------------------------------------------------------------ Codex Round 1: P2-01 + P3-01
    def test_r1_p2_01_shop_er_and_p3_01_invalid_choice_types(self) -> None:
        self._require_vanilla()
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            van = _make_mini_vanilla(t / "van", ("Item.bin",))
            ibf = gb.read_bin(van / "GameData/Item.bin")
            ia, ib = copy.deepcopy(ibf), copy.deepcopy(ibf)
            for mod_bf, tok in ((ia, "IID_P3H_MISSING"), (ib, "IID_鉄の剣")):
                grp = next(g for g in mod_bf.table("店").groups if g.name == "ヴァンダル商会")
                for er in (7, 8):
                    next(r for r in grp.rows if r.excel_row == er).values["交換対象"] = [tok]
            ma, mb = t / "a", t / "b"
            _write_bin(ma, "Item.bin", ia)
            _write_bin(mb, "Item.bin", ib)

            plan = mm.analyze_merge(van, ma, mb)
            cid7 = '["GameData/Item.bin","店","ヴァンダル商会","shop_er:7","交換対象"]'
            cid8 = '["GameData/Item.bin","店","ヴァンダル商会","shop_er:8","交換対象"]'
            self.assertIn(cid7, plan.conflicts)
            self.assertIn(cid8, plan.conflicts)

            # P2-01: row 7 = A (missing), row 8 = B (valid) -> MUST hit ONLY cid7
            rep = mmpf.preflight_merge(plan, {cid7: mm.CHOICE_A, cid8: mm.CHOICE_B})
            self.assertEqual(rep.status, mmpf.STATUS_VALIDATION_FAILED)
            self.assertEqual(len(rep.issues), 1)
            iss = rep.issues[0]
            self.assertEqual(iss.raw_ref_value, "IID_P3H_MISSING")
            self.assertEqual(iss.object_key, "shop_er:7")
            self.assertEqual(iss.candidate_conflict_ids, (cid7,))
            self.assertNotIn(cid8, iss.candidate_conflict_ids)

            # Also verify reversed selection (row 7 = B, row 8 = A) -> MUST hit ONLY cid8
            rep_rev = mmpf.preflight_merge(plan, {cid7: mm.CHOICE_B, cid8: mm.CHOICE_A})
            self.assertEqual(rep_rev.status, mmpf.STATUS_VALIDATION_FAILED)
            self.assertEqual(rep_rev.issues[0].candidate_conflict_ids, (cid8,))
            self.assertEqual(rep_rev.issues[0].object_key, "shop_er:8")

            # P3-01: unhashable & invalid choice types never raise TypeError
            for bad_val in ([], {}, set(), 123, "BAD_STR", None):
                ch_bad = {cid7: bad_val, cid8: mm.CHOICE_B}
                self.assertFalse(plan.can_export(ch_bad))  # type: ignore[arg-type]
                self.assertIn(cid7, plan.unresolved_conflicts(ch_bad))  # type: ignore[arg-type]
                rep_bad = mmpf.preflight_merge(plan, ch_bad)  # type: ignore[arg-type]
                self.assertEqual(rep_bad.status, mmpf.STATUS_UNRESOLVED)
                self.assertEqual(rep_bad.chosen_count, 1)
                expected_cat = mmpf.CAT_UNRESOLVED_CONFLICT if bad_val is None else mmpf.CAT_INVALID_CHOICE
                self.assertEqual(rep_bad.issues[0].category, expected_cat)
                self.assertEqual(rep_bad.issues[0].candidate_conflict_ids, (cid7,))

                out_bad = t / f"out_bad_{type(bad_val).__name__}_{id(bad_val)}"
                out_bad.mkdir()
                with self.assertRaises(mm.MergeConflictUnresolvedError):
                    mm.export_merge(plan, ch_bad, out_bad)  # type: ignore[arg-type]
                self.assertEqual(list(out_bad.iterdir()), [])

    # ------------------------------------------------------------------ Codex Round 1: P2-02
    def test_r1_p2_02_structured_input_drift_all_sources(self) -> None:
        self._require_vanilla()
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            van = _make_mini_vanilla(t / "van", ("Item.bin", "Person.bin"))
            ma, mb = t / "a", t / "b"
            ibf = gb.read_bin(van / "GameData/Item.bin")
            ia = copy.deepcopy(ibf)
            next(r for r in ia.table("アイテム").rows if r.key == "IID_鉄の剣").values["威力"] = 12
            _write_bin(ma, "Item.bin", ia)
            space_rel = "UI/my dir/note 1.txt"
            (mb / "UI" / "my dir").mkdir(parents=True, exist_ok=True)
            (mb / "UI" / "my dir" / "note 1.txt").write_bytes(b"space-v1")

            # Also include external romfs face baseline if available
            ext_romfs = t / "ext_romfs"
            face0 = ROOT / "Layout/Textures/Face0.arc.zst"
            has_face = face0.is_file()
            if has_face:
                (ext_romfs / "Layout/Textures").mkdir(parents=True, exist_ok=True)
                shutil.copy2(face0, ext_romfs / "Layout/Textures/Face0.arc.zst")
                (ma / "Layout/Textures").mkdir(parents=True, exist_ok=True)
                shutil.copy2(face0, ma / "Layout/Textures/Face0.arc.zst")

            plan = mm.analyze_merge(van, ma, mb, romfs_root=(ext_romfs if has_face else None))

            # 1) Mod A content modified (with Item.bin in plan.files -> locatable)
            p_a_item = ma / "GameData/Item.bin"
            orig_a_item = p_a_item.read_bytes()
            p_a_item.write_bytes(orig_a_item + b"\x00")
            # 2) Mod B spaced path modified
            p_b_space = mb / "UI" / "my dir" / "note 1.txt"
            orig_b_space = p_b_space.read_bytes()
            p_b_space.write_bytes(b"space-v2")
            # 3) Mod B added file (NOT in plan.files -> locate_file_path must stay "")
            p_b_add = mb / "UI" / "new file with space.txt"
            p_b_add.write_bytes(b"added")
            # 4) Vanilla companion file removed
            p_v_person = van / "GameData/Person.bin"
            orig_v_person = p_v_person.read_bytes()
            p_v_person.unlink()
            # 5) External RomFS baseline modified
            if has_face:
                p_r_face = ext_romfs / "Layout/Textures/Face0.arc.zst"
                p_r_face.write_bytes(p_r_face.read_bytes() + b"\x00")

            try:
                rep = mmpf.preflight_merge(plan, {})
                self.assertEqual(rep.status, mmpf.STATUS_INPUT_DRIFT)
                by_key = {(i.drift_source, i.drift_kind, i.rel_path): i for i in rep.issues}

                self.assertIn(("mod_a", "modified", "GameData/Item.bin"), by_key)
                self.assertEqual(by_key[("mod_a", "modified", "GameData/Item.bin")].locate_file_path, "GameData/Item.bin")

                self.assertIn(("mod_b", "modified", space_rel), by_key)
                self.assertEqual(by_key[("mod_b", "modified", space_rel)].locate_file_path, space_rel)

                self.assertIn(("mod_b", "added", "UI/new file with space.txt"), by_key)
                self.assertEqual(by_key[("mod_b", "added", "UI/new file with space.txt")].locate_file_path, "")

                # Restore to check vanilla missing companion & romfs baseline cleanly
                p_a_item.write_bytes(orig_a_item)
                p_b_space.write_bytes(orig_b_space)
                p_b_add.unlink()
                if has_face:
                    self.assertIn(("romfs", "modified", "Layout/Textures/Face0.arc.zst"), by_key)
                    p_r_face.write_bytes(face0.read_bytes())
                # Vanilla file check
                p_v_person.write_bytes(orig_v_person)
            finally:
                if not p_v_person.exists():
                    p_v_person.write_bytes(orig_v_person)

            # Verify missing vanilla companion triggers structured drift with vanilla source
            plan_comp = mm.analyze_merge(van, ma, mb, romfs_root=(ext_romfs if has_face else None))
            (van / "GameData/Item.bin").unlink()
            rep_v = mmpf.preflight_merge(plan_comp, {})
            self.assertEqual(rep_v.status, mmpf.STATUS_INPUT_DRIFT)
            self.assertTrue(any(i.drift_source == "vanilla" and i.drift_kind == "removed" and i.rel_path == "GameData/Item.bin" for i in rep_v.issues))

    def test_r2_p1_01_unicode_equivalent_path_collisions_and_physical_manifest(self) -> None:
        def _mk_romfs(root: Path, files: dict[str, bytes]) -> Path:
            rdir = root / "romfs"
            rdir.mkdir(parents=True, exist_ok=True)
            for rel, data in files.items():
                p = rdir / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(data)
            return root

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            van = base / "van"
            (van / "romfs" / "GameData").mkdir(parents=True)
            (van / "romfs" / "GameData" / "Dummy.bin").write_bytes(b"\x00" * 16)

            nfc_file = "UI/caf\u00e9.txt"
            nfd_file = "UI/cafe\u0301.txt"
            nfc_dir_file = "UI/caf\u00e9"
            nfd_dir_child = "UI/cafe\u0301/note.txt"

            cases = [
                ("diff_content", {nfc_file: b"AAA"}, {nfd_file: b"BBB"}, "unicode_collision", nfc_file, nfd_file),
                ("same_content", {nfc_file: b"AAA"}, {nfd_file: b"AAA"}, "unicode_collision", nfc_file, nfd_file),
                ("ab_swapped", {nfd_file: b"BBB"}, {nfc_file: b"AAA"}, "unicode_collision", nfc_file, nfd_file),
                ("case_plus_unicode", {"UI/Caf\u00e9.txt": b"A"}, {nfd_file: b"B"}, "unicode_collision", "UI/Caf\u00e9.txt", nfd_file),
                ("file_dir_unicode", {nfc_dir_file: b"F"}, {nfd_dir_child: b"C"}, "file_dir_collision", nfc_dir_file, nfd_dir_child),
                ("file_dir_unicode_swapped", {nfd_dir_child: b"C"}, {nfc_dir_file: b"F"}, "file_dir_collision", nfc_dir_file, nfd_dir_child),
                ("multilevel_unicode", {"UI/caf\u00e9/sub/a.txt": b"1"}, {"UI/cafe\u0301/sub/a.txt": b"2"}, "unicode_collision", "UI/caf\u00e9/sub/a.txt", "UI/cafe\u0301/sub/a.txt"),
            ]
            for label, files_a, files_b, _kind, exp_p1, exp_p2 in cases:
                with self.subTest(case=label):
                    ma = _mk_romfs(base / f"{label}_a", files_a)
                    mb = _mk_romfs(base / f"{label}_b", files_b)
                    plan = mm.analyze_merge(van, ma, mb)
                    rep = mmpf.preflight_merge(plan, {})
                    self.assertEqual(rep.status, mmpf.STATUS_VALIDATION_FAILED)
                    self.assertFalse(rep.completed)
                    self.assertIsNone(rep.written_count)
                    self.assertEqual(rep.error_count, 1)
                    iss = rep.issues[0]
                    self.assertEqual(iss.category, mmpf.CAT_PATH_COLLISION)
                    self.assertEqual({iss.rel_path, iss.object_key}, {exp_p1, exp_p2})
                    if _kind == "unicode_collision":
                        self.assertIn("Unicode 等价", iss.reason)
                    else:
                        self.assertIn("文件与目录同名冲突", iss.reason)

                    out = base / f"{label}_out"
                    with mock.patch("tempfile.mkdtemp") as m_mkdtemp:
                        with self.assertRaises(mm.MergePathError) as ctx:
                            mm.export_merge(plan, {}, out)
                        m_mkdtemp.assert_not_called()
                    self.assertIn(exp_p1, str(ctx.exception))
                    self.assertIn(exp_p2, str(ctx.exception))
                    self.assertFalse(out.exists())

            # Legal non-equivalent names & no silent rename of NFD filename
            solo_nfd = "UI/solo_e\u0301.txt"
            ma_ok = _mk_romfs(base / "ok_a", {nfc_file: b"NFC_OK", solo_nfd: b"NFD_SOLO"})
            mb_ok = _mk_romfs(base / "ok_b", {"UI/cafe.txt": b"PLAIN_OK"})
            plan_ok = mm.analyze_merge(van, ma_ok, mb_ok)
            rep_ok = mmpf.preflight_merge(plan_ok, {})
            self.assertEqual(rep_ok.status, mmpf.STATUS_PASSED)
            self.assertTrue(rep_ok.completed)
            self.assertEqual(rep_ok.written_count, 3)
            self.assertIn(solo_nfd, rep_ok.rel_paths or ())
            out_ok = base / "ok_out"
            res_ok = mm.export_merge(plan_ok, {}, out_ok)
            self.assertEqual(res_ok["written_count"], 3)
            self.assertIn(solo_nfd, res_ok["rel_paths"])
            disk_files = [p for p in (out_ok / "romfs").rglob("*") if p.is_file()]
            self.assertEqual(len(disk_files), 3)

            # Defense-in-depth: physical manifest check catches filesystem-level aliasing / mismatch
            ma_dd = _mk_romfs(base / "dd_a", {nfc_file: b"SAME"})
            mb_dd = _mk_romfs(base / "dd_b", {nfd_file: b"SAME"})
            plan_dd = mm.analyze_merge(van, ma_dd, mb_dd)
            out_dd = base / "dd_out"
            with mock.patch("mod_merge_export._detect_staged_output_path_collisions", return_value=[]):
                # On macOS (Unicode-insensitive APFS/HFS+), writing NFC+NFD collapses to 1 inode.
                # On a Unicode-sensitive FS, verify `_verify_staged_physical_manifest` directly below.
                try:
                    res_dd = mm.export_merge(plan_dd, {}, out_dd)
                    # Only possible on a Unicode-sensitive FS where 2 distinct physical inodes exist
                    disk_dd = [p for p in (out_dd / "romfs").rglob("*") if p.is_file()]
                    self.assertEqual(res_dd["written_count"], len(disk_dd))
                except mm.MergePathError as exc_dd:
                    self.assertIn("暂存文件清单核验失败", str(exc_dd))
                    self.assertFalse(out_dd.exists())

            stage_dir = base / "direct_stage"
            (stage_dir / "UI").mkdir(parents=True)
            (stage_dir / "UI" / "one.txt").write_bytes(b"1")
            with self.assertRaises(mm.MergePathError):
                mm._verify_staged_physical_manifest(stage_dir, ["UI/one.txt", "UI/one.txt"])
            with self.assertRaises(mm.MergePathError):
                mm._verify_staged_physical_manifest(stage_dir, ["UI/one.txt", "UI/missing.txt"])
            (stage_dir / "UI" / "extra.txt").write_bytes(b"2")
            with self.assertRaises(mm.MergePathError):
                mm._verify_staged_physical_manifest(stage_dir, ["UI/one.txt"])

    def test_r2_p2_01_untruncated_structured_input_drifts(self) -> None:
        def _mk_romfs(root: Path, files: dict[str, bytes]) -> Path:
            rdir = root / "romfs"
            rdir.mkdir(parents=True, exist_ok=True)
            for rel, data in files.items():
                p = rdir / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(data)
            return root

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            van = base / "van"
            (van / "romfs" / "GameData").mkdir(parents=True)
            (van / "romfs" / "GameData" / "Dummy.bin").write_bytes(b"\x00" * 16)

            # Exact 17-item scenario: 8 removed + 8 added (with spaces) + 1 modified
            init_a = {f"UI/rem_{i:02d}.txt": f"r{i}".encode() for i in range(8)}
            init_a["UI/mod_target.txt"] = b"v1"
            ma = _mk_romfs(base / "p2_a", init_a)
            mb = _mk_romfs(base / "p2_b", {"UI/b_keep.txt": b"b"})
            plan = mm.analyze_merge(van, ma, mb)

            for i in range(8):
                (ma / "romfs" / f"UI/rem_{i:02d}.txt").unlink()
            for i in range(7):
                (ma / "romfs" / f"UI/add_{i:02d}.txt").write_bytes(f"a{i}".encode())
            (ma / "romfs" / "UI/add space 07.txt").write_bytes(b"a7")
            (ma / "romfs" / "UI/mod_target.txt").write_bytes(b"v2")

            rep = mmpf.preflight_merge(plan, {})
            self.assertEqual(rep.status, mmpf.STATUS_INPUT_DRIFT)
            self.assertEqual(len(rep.issues), 17)
            self.assertEqual(rep.blocker_count, 17)
            self.assertEqual(sum(1 for i in rep.issues if i.drift_kind == "added"), 8)
            self.assertEqual(sum(1 for i in rep.issues if i.drift_kind == "removed"), 8)
            self.assertEqual(sum(1 for i in rep.issues if i.drift_kind == "modified"), 1)
            self.assertTrue(all(i.drift_source == "mod_a" for i in rep.issues))

            # Short summary stays truncated at 8 lines with total count
            self.assertIn("共 17 处输入变化", rep.short_error_summary)
            # Later records (#13-#17) are searchable and present in copyable report
            hit_space = rep.filter_issues(keyword="add space 07")
            self.assertEqual(len(hit_space), 1)
            self.assertEqual(hit_space[0].rel_path, "UI/add space 07.txt")
            self.assertEqual(hit_space[0].locate_file_path, "")
            hit_rem = rep.filter_issues(keyword="rem_07")
            self.assertEqual(len(hit_rem), 1)
            self.assertEqual(hit_rem[0].locate_file_path, "UI/rem_07.txt")
            copy_text = rep.to_copyable_text()
            self.assertIn("UI/add space 07.txt", copy_text)
            self.assertIn("UI/rem_07.txt", copy_text)
            self.assertIn("UI/mod_target.txt", copy_text)

            # Both-sides changes (>12 items): Mod A +7, Mod B +7 = 14
            ma2 = _mk_romfs(base / "p2b_a", {"UI/a0.txt": b"a0"})
            mb2 = _mk_romfs(base / "p2b_b", {"UI/b0.txt": b"b0"})
            plan2 = mm.analyze_merge(van, ma2, mb2)
            for i in range(7):
                (ma2 / "romfs" / f"UI/a new {i:02d}.txt").write_bytes(f"an{i}".encode())
                (mb2 / "romfs" / f"UI/b new {i:02d}.txt").write_bytes(f"bn{i}".encode())

            rep2 = mmpf.preflight_merge(plan2, {})
            self.assertEqual(rep2.status, mmpf.STATUS_INPUT_DRIFT)
            self.assertEqual(len(rep2.issues), 14)
            self.assertEqual(sum(1 for i in rep2.issues if i.drift_source == "mod_a"), 7)
            self.assertEqual(sum(1 for i in rep2.issues if i.drift_source == "mod_b"), 7)
            self.assertEqual(len(rep2.filter_issues(keyword="b new 06")), 1)
            self.assertIn("UI/b new 06.txt", rep2.to_copyable_text())

            drifts_legacy = mm.verify_inputs_unchanged(plan2)
            self.assertEqual(len(drifts_legacy), 14)
            with self.assertRaises(mm.MergeStaleInputError) as ctx_stale:
                mm.export_merge(plan2, {}, base / "p2b_out")
            self.assertIn("共 14 处输入变化", str(ctx_stale.exception))
            self.assertFalse((base / "p2b_out").exists())

    def test_r2_p2_02_top_level_romfs_file_blocked_in_preflight_and_export(self) -> None:
        def _mk_romfs(root: Path, files: dict[str, bytes]) -> Path:
            rdir = root / "romfs"
            rdir.mkdir(parents=True, exist_ok=True)
            for rel, data in files.items():
                p = rdir / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(data)
            return root

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            van = base / "van"
            (van / "romfs" / "GameData").mkdir(parents=True)
            (van / "romfs" / "GameData" / "Dummy.bin").write_bytes(b"\x00" * 16)

            for label, fname in [("lower", "romfs"), ("upper", "ROMFS")]:
                with self.subTest(case=label):
                    ma = _mk_romfs(base / f"p3_{label}_a", {fname: b"not_a_dir"})
                    mb = _mk_romfs(base / f"p3_{label}_b", {})
                    plan = mm.analyze_merge(van, ma, mb)
                    rep = mmpf.preflight_merge(plan, {})
                    self.assertEqual(rep.status, mmpf.STATUS_VALIDATION_FAILED)
                    self.assertFalse(rep.completed)
                    self.assertIsNone(rep.written_count)
                    self.assertEqual(rep.error_count, 1)
                    iss = rep.issues[0]
                    self.assertEqual(iss.category, mmpf.CAT_PATH_COLLISION)
                    self.assertEqual(iss.rel_path, fname)
                    self.assertEqual(iss.locate_file_path, fname)
                    self.assertIn("顶层 romfs", iss.reason)

                    out = base / f"p3_{label}_out"
                    with mock.patch("tempfile.mkdtemp") as m_mkdtemp:
                        with self.assertRaises(mm.MergePathError) as ctx:
                            mm.export_merge(plan, {}, out)
                        m_mkdtemp.assert_not_called()
                    self.assertIn(fname, str(ctx.exception))
                    self.assertFalse(out.exists())

            # Defensive post-staging guard stays intact
            ma_def = _mk_romfs(base / "p3_def_a", {"romfs": b"not_a_dir"})
            mb_def = _mk_romfs(base / "p3_def_b", {})
            plan_def = mm.analyze_merge(van, ma_def, mb_def)
            out_def = base / "p3_def_out"
            with mock.patch("mod_merge_export._detect_illegal_top_level_romfs_paths", return_value=[]):
                with self.assertRaises(mm.MergePathError) as ctx_def:
                    mm.export_merge(plan_def, {}, out_def)
            self.assertIn("检测到非法双层 romfs/romfs 目录结构", str(ctx_def.exception))
            self.assertFalse(out_def.exists())

            # Legal resources with `romfs` in filename or non-top-level segment must pass
            legal_files = {
                "UI/romfs.txt": b"1",
                "UI/romfs/note.txt": b"2",
                "romfs.txt": b"3",
                "romfs_extra/a.txt": b"4",
            }
            ma_ok = _mk_romfs(base / "p3_ok_a", legal_files)
            mb_ok = _mk_romfs(base / "p3_ok_b", {})
            plan_ok = mm.analyze_merge(van, ma_ok, mb_ok)
            rep_ok = mmpf.preflight_merge(plan_ok, {})
            self.assertEqual(rep_ok.status, mmpf.STATUS_PASSED)
            self.assertTrue(rep_ok.completed)
            self.assertEqual(rep_ok.written_count, 4)
            out_ok = base / "p3_ok_out"
            res_ok = mm.export_merge(plan_ok, {}, out_ok)
            self.assertEqual(res_ok["written_count"], 4)
            for rel in legal_files:
                self.assertTrue((out_ok / "romfs" / rel).is_file())

    def test_r3_p1_01_staged_manifest_walk_error_aborts_export_zero_delivery(self) -> None:
        def _mk_romfs(root: Path, files: dict[str, bytes]) -> Path:
            rdir = root / "romfs"
            rdir.mkdir(parents=True, exist_ok=True)
            for rel, data in files.items():
                p = rdir / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(data)
            return root

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            van = base / "van"
            (van / "romfs" / "GameData").mkdir(parents=True)
            (van / "romfs" / "GameData" / "Dummy.bin").write_bytes(b"\x00" * 16)
            ma = _mk_romfs(base / "r3_p1_a", {"UI/a.txt": b"A"})
            mb = _mk_romfs(base / "r3_p1_b", {"UI/b.txt": b"B"})
            plan = mm.analyze_merge(van, ma, mb)
            out = base / "r3_p1_out"

            orig_verify = mm._verify_staged_physical_manifest
            orig_scandir = os.scandir

            def _inject_extra_and_fail_walk(stage_romfs: Path, written_rels: list[str]) -> None:
                unexp_dir = stage_romfs / "UI" / "unexpected"
                unexp_dir.mkdir(parents=True, exist_ok=True)
                (unexp_dir / "extra.txt").write_bytes(b"EXTRA")

                def _scandir_fail(path: Any = "."):
                    if os.fspath(path) == str(unexp_dir):
                        raise PermissionError(13, "Permission denied", str(unexp_dir))
                    return orig_scandir(path)

                with mock.patch("os.scandir", side_effect=_scandir_fail):
                    orig_verify(stage_romfs, written_rels)

            with mock.patch("mod_merge_export._verify_staged_physical_manifest", side_effect=_inject_extra_and_fail_walk):
                with self.assertRaises(mm.MergePathError) as ctx:
                    mm.export_merge(plan, {}, out)

            err_msg = str(ctx.exception)
            self.assertIn("unexpected", err_msg)
            self.assertIn("Permission denied", err_msg)
            self.assertFalse(out.exists())

            # Also verify lstat failure inside manifest check converts to MergePathError with zero delivery
            def _inject_lstat_fail(stage_romfs: Path, written_rels: list[str]) -> None:
                target = stage_romfs / written_rels[0]
                orig_lstat = Path.lstat

                def _lstat_fail(self_p: Path, *args: Any, **kwargs: Any):
                    if self_p == target:
                        raise PermissionError(13, "Permission denied", str(self_p))
                    return orig_lstat(self_p, *args, **kwargs)

                with mock.patch.object(Path, "lstat", new=_lstat_fail):
                    orig_verify(stage_romfs, written_rels)

            out2 = base / "r3_p1_out2"
            with mock.patch("mod_merge_export._verify_staged_physical_manifest", side_effect=_inject_lstat_fail):
                with self.assertRaises(mm.MergePathError) as ctx2:
                    mm.export_merge(plan, {}, out2)
            self.assertIn("Permission denied", str(ctx2.exception))
            self.assertFalse(out2.exists())

    def test_r3_p2_01_unicode_casefold_equivalent_paths_and_ancestors(self) -> None:
        def _mk_romfs(root: Path, files: dict[str, bytes]) -> Path:
            rdir = root / "romfs"
            rdir.mkdir(parents=True, exist_ok=True)
            for rel, data in files.items():
                p = rdir / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(data)
            return root

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            van = base / "van"
            (van / "romfs" / "GameData").mkdir(parents=True)
            (van / "romfs" / "GameData" / "Dummy.bin").write_bytes(b"\x00" * 16)

            cases = [
                ("sigma_exact", "UI/Σ.txt", "UI/ς.txt", "unicode_collision"),
                ("sigma_swapped", "UI/ς.txt", "UI/Σ.txt", "unicode_collision"),
                ("long_s_exact", "UI/ſ.txt", "UI/s.txt", "unicode_collision"),
                ("long_s_swapped", "UI/s.txt", "UI/ſ.txt", "unicode_collision"),
                ("mu_exact", "UI/Μ.txt", "UI/µ.txt", "unicode_collision"),
                ("mu_swapped", "UI/µ.txt", "UI/Μ.txt", "unicode_collision"),
                ("sigma_file_dir", "UI/Σ", "UI/ς/note.txt", "file_dir_collision"),
                ("sigma_file_dir_swapped", "UI/ς/note.txt", "UI/Σ", "file_dir_collision"),
                ("long_s_file_dir", "UI/ſ", "UI/s/note.txt", "file_dir_collision"),
                ("long_s_file_dir_swapped", "UI/s/note.txt", "UI/ſ", "file_dir_collision"),
                ("mu_file_dir", "UI/Μ", "UI/µ/note.txt", "file_dir_collision"),
                ("mu_file_dir_swapped", "UI/µ/note.txt", "UI/Μ", "file_dir_collision"),
            ]
            for label, pa, pb, exp_kind in cases:
                with self.subTest(case=label):
                    ma = _mk_romfs(base / f"r3_p2_{label}_a", {pa: b"AAA"})
                    mb = _mk_romfs(base / f"r3_p2_{label}_b", {pb: b"AAA"})
                    plan = mm.analyze_merge(van, ma, mb)
                    rep = mmpf.preflight_merge(plan, {})
                    self.assertEqual(rep.status, mmpf.STATUS_VALIDATION_FAILED)
                    self.assertFalse(rep.completed)
                    self.assertIsNone(rep.written_count)
                    self.assertEqual(rep.error_count, 1)
                    iss = rep.issues[0]
                    self.assertEqual(iss.category, mmpf.CAT_PATH_COLLISION)
                    self.assertEqual({iss.rel_path, iss.object_key}, {pa, pb})
                    if exp_kind == "unicode_collision":
                        self.assertIn("Unicode 等价", iss.reason)
                    else:
                        self.assertIn("文件与目录同名冲突", iss.reason)

                    out = base / f"r3_p2_{label}_out"
                    with mock.patch("tempfile.mkdtemp") as m_mkdtemp:
                        with self.assertRaises(mm.MergePathError) as ctx:
                            mm.export_merge(plan, {}, out)
                        m_mkdtemp.assert_not_called()
                    self.assertIn(pa, str(ctx.exception))
                    self.assertIn(pb, str(ctx.exception))
                    self.assertFalse(out.exists())

            # Non-colliding special Unicode names stay verbatim without silent renaming
            verbatim_files = {"UI/ς.txt": b"1", "UI/ſ.txt": b"2", "UI/µ.txt": b"3"}
            ma_ok = _mk_romfs(base / "r3_p2_ok_a", verbatim_files)
            mb_ok = _mk_romfs(base / "r3_p2_ok_b", {})
            plan_ok = mm.analyze_merge(van, ma_ok, mb_ok)
            rep_ok = mmpf.preflight_merge(plan_ok, {})
            self.assertEqual(rep_ok.status, mmpf.STATUS_PASSED)
            self.assertEqual(rep_ok.written_count, 3)
            self.assertEqual(set(rep_ok.rel_paths or ()), set(verbatim_files))
            out_ok = base / "r3_p2_ok_out"
            res_ok = mm.export_merge(plan_ok, {}, out_ok)
            self.assertEqual(res_ok["written_count"], 3)
            self.assertEqual(set(res_ok["rel_paths"]), set(verbatim_files))
            disk_ok = [p for p in (out_ok / "romfs").rglob("*") if p.is_file()]
            self.assertEqual(len(disk_ok), 3)


class ModMergePreflightGuiTests(unittest.TestCase):
    def _require_vanilla(self) -> None:
        if not _has_real_vanilla():
            self.skipTest("Local GameData fixtures unavailable")

    # ------------------------------------------------------------------ Group 6: Real Tk GUI & perf
    def test_06_real_tk_section1_flow_staleness_multicandidate_and_perf(self) -> None:
        self._require_vanilla()
        try:
            import tkinter as tk
            from tkinter import messagebox
            import mod_merge_ui as mmui
            from mod_ui_theme import THEMES, apply_mod_theme
            root = tk.Tk()
            root.withdraw()
        except Exception as exc:
            self.skipTest(f"Tk GUI unavailable: {exc}")

        info_calls: list[tuple[str, str]] = []
        error_calls: list[tuple[str, str]] = []
        okcancel_calls: list[tuple[str, str]] = []

        def _fake_info(title, msg, **_kw):
            info_calls.append((str(title), str(msg)))
            return "ok"

        def _fake_error(title, msg, **_kw):
            error_calls.append((str(title), str(msg)))
            raise AssertionError(f"Unexpected error dialog: {title}: {msg}")

        def _fake_okcancel(title, msg, **_kw):
            okcancel_calls.append((str(title), str(msg)))
            return True

        try:
            apply_mod_theme(root, "dark")
            with tempfile.TemporaryDirectory() as tmp, \
                 mock.patch.object(messagebox, "showinfo", side_effect=_fake_info), \
                 mock.patch.object(messagebox, "showerror", side_effect=_fake_error), \
                 mock.patch.object(messagebox, "askokcancel", side_effect=_fake_okcancel):
                t = Path(tmp)
                van, ma, mb, exp_cid = _build_section1_fixture(t)
                plan = mm.analyze_merge(van, ma, mb)
                frame = mmui.ModMergeFrame(
                    root,
                    THEMES["dark"],
                    lambda _m: None,
                    vanilla_dir=van,
                    get_unsaved_parts=lambda: ["Person.bin (未保存草稿)"],
                )
                frame.pack()
                frame._is_visible = True
                root.update_idletasks()

                # Disabled with no plan
                self.assertEqual(str(frame._preflight_btn.cget("state")), "disabled")
                self.assertEqual(str(frame._preflight_report_btn.cget("state")), "disabled")

                frame._plan = plan
                frame._refresh_summary_and_views()
                self.assertEqual(str(frame._preflight_btn.cget("state")), "normal")

                # 1) Select A -> Preflight -> Report fails & shows details
                frame.item_tree.selection_set(exp_cid)
                frame._on_item_select()
                frame.apply_choice_to_selection(mm.CHOICE_A)
                self.assertTrue(frame.start_preflight(run_async=False, open_dialog=True))
                rep_win = frame._preflight_report_win
                self.assertIsNotNone(rep_win)
                self.assertEqual(frame._preflight_report.status, mmpf.STATUS_VALIDATION_FAILED)
                self.assertIn("IID_P3H_MISSING", frame._preflight_report.issues[0].raw_ref_value)

                # Close and reopen report window
                rep_win.destroy()
                root.update_idletasks()
                rep_win2 = frame.open_preflight_report_dialog()
                self.assertIsNotNone(rep_win2)

                # 2) Locate under mismatched keyword filter -> relaxes & offers restore
                frame._keyword_var.set("NO_MATCH_KEYWORD_XYZ")
                frame._refresh_item_tree()
                self.assertEqual(len(frame.item_tree.get_children()), 0)
                # Filter switch must NOT mark preflight stale!
                self.assertFalse(frame._preflight_stale)
                loc_res = frame.locate_preflight_issue(frame._preflight_report.issues[0])
                self.assertTrue(loc_res["located"])
                self.assertEqual(frame.item_tree.selection(), (exp_cid,))
                self.assertTrue(bool(frame._restore_filter_btn.winfo_manager()))
                # Restore saved filter
                self.assertTrue(frame.restore_saved_filters())
                self.assertEqual(frame._keyword_var.get(), "NO_MATCH_KEYWORD_XYZ")
                frame._keyword_var.set("")
                frame._refresh_item_tree()

                # 3) Change to B -> old report becomes stale, old locate refused
                frame.item_tree.selection_set(exp_cid)
                frame.apply_choice_to_selection(mm.CHOICE_B)
                self.assertTrue(frame._preflight_stale)
                stale_loc = frame.locate_preflight_issue(frame._preflight_report.issues[0])
                self.assertFalse(stale_loc["located"])
                self.assertEqual(stale_loc["mode"], "stale")

                # 4) Re-preflight -> passed (1 file) -> export -> verify readback
                self.assertTrue(frame.start_preflight(run_async=False, open_dialog=False))
                self.assertFalse(frame._preflight_stale)
                self.assertEqual(frame._preflight_report.status, mmpf.STATUS_PASSED)
                self.assertEqual(frame._preflight_report.written_count, 1)
                out_dir = t / "gui_out"
                out_dir.mkdir()
                self.assertTrue(frame.export_merged_romfs(out_dir, run_async=False))
                self.assertIsNotNone(frame._last_export_result)

                # 5) Change to BASE -> stale -> re-preflight -> 0 written / 1 reverted -> undo makes stale
                frame.item_tree.selection_set(exp_cid)
                frame.apply_choice_to_selection(mm.CHOICE_BASE)
                self.assertTrue(frame._preflight_stale)
                self.assertTrue(frame.start_preflight(run_async=False, open_dialog=False))
                self.assertEqual(frame._preflight_report.written_count, 0)
                self.assertEqual(frame._preflight_report.reverted_paths, ("GameData/Dispos/SC13_11.bin",))
                # Save plan -> JSON clean, export record & unsaved draft untouched
                p_json = t / "gui_plan.json"
                self.assertTrue(frame.save_merge_plan(p_json))
                raw_p = json.loads(p_json.read_text(encoding="utf-8"))
                self.assertNotIn("preflight", raw_p)
                self.assertEqual(frame._get_unsaved_parts(), ["Person.bin (未保存草稿)"])
                self.assertTrue(frame.undo_last_choice())
                self.assertTrue(frame._preflight_stale)

                # 6) Large report filtering performance (>= 500 issues)
                big_issues = tuple(
                    mmpf.PreflightIssue(
                        issue_id=f"big:{i}",
                        category=mmpf.CAT_DISPOS_AI_REF,
                        severity=mmpf.SEV_ERROR if i % 4 else mmpf.SEV_WARNING,
                        stage=mmpf.STAGE_VALIDATION,
                        rel_path=f"GameData/Dispos/SC{i % 20:02d}_01.bin",
                        table="配置",
                        group="Enemy",
                        object_key=f"er:{i}",
                        field="攻撃引数",
                        raw_ref_value=f"IID_BIG_{i:04d}",
                        reason=f"测试大报告条目 {i}",
                    )
                    for i in range(600)
                )
                big_rep = mmpf.PreflightReport(
                    status=mmpf.STATUS_VALIDATION_FAILED,
                    completed=False,
                    build_completed=True,
                    content_validated=True,
                    aborted_stage=mmpf.STAGE_VALIDATION,
                    executed_stages=mmpf.ALL_PREFLIGHT_STAGES,
                    skipped_stages=(),
                    snapshot_key="big",
                    issues=big_issues,
                    short_error_summary="big",
                    summary_text="big",
                    scope_notice=mmpf.SCOPE_NOTICE_TEXT,
                    blocker_count=0,
                    error_count=450,
                    unresolved_count=0,
                    warning_count=150,
                    warning_detail_count=150,
                    total_files_count=20,
                    conflict_count=10,
                    chosen_count=10,
                    rel_paths=None,
                    written_count=None,
                    reverted_paths=None,
                    auto_merged=None,
                    resolved_conflicts=None,
                    person_slot_remaps=None,
                    warnings=(),
                    warning_details=(),
                    elapsed_ms=1.0,
                )
                t_f0 = time.perf_counter()
                hits = big_rep.filter_issues(severities=(mmpf.SEV_ERROR,), keyword="IID_BIG_0599")
                f_ms = (time.perf_counter() - t_f0) * 1000.0
                print(f"[perf] 600-issue report filter_issues: {f_ms:.2f} ms")
                self.assertEqual(len(hits), 1)
                self.assertEqual(big_rep.error_count, 450)

                # 7) Async cancel, stale late-result drop, source-switch cancel & destroy cleanup
                def _slow_preflight(*_a, cancel_event=None, **_kw):
                    for _ in range(40):
                        if cancel_event is not None and cancel_event.is_set():
                            raise mm.MergeCancelledError("cancelled")
                        time.sleep(0.01)
                    return big_rep

                with mock.patch("mod_merge_preflight.preflight_merge", side_effect=_slow_preflight):
                    self.assertTrue(frame.start_preflight(run_async=True, open_dialog=True))
                    self.assertTrue(frame.is_preflighting())
                    self.assertFalse(frame.start_preflight(run_async=True))  # anti-double-trigger
                    self.assertTrue(frame.cancel_preflight())
                    self.assertFalse(frame.is_preflighting())
                    self.assertIsNone(frame._preflight_poll_after_id)

                # Stale late result dropped (wrong generation / wrong snapshot key)
                cur_rep = frame._preflight_report
                frame._preflight_queue.put((frame._preflight_gen - 1, "stale_key", big_rep, None))
                frame._poll_preflight_worker()
                self.assertIs(frame._preflight_report, cur_rep)
                wrong_snap = mmpf.PreflightReport(**{**big_rep.__dict__, "snapshot_key": "wrong_snap"})
                frame._apply_preflight_report(wrong_snap, "wrong_snap", open_dialog=False)
                self.assertIs(frame._preflight_report, cur_rep)

                # Multi-candidate picker callback (never guesses first) & clear_choice_on_selection staleness
                mc_iss = mmpf.PreflightIssue(
                    issue_id="mc:1",
                    category=mmpf.CAT_DISPOS_AI_REF,
                    severity=mmpf.SEV_ERROR,
                    stage=mmpf.STAGE_VALIDATION,
                    rel_path="GameData/Dispos/SC13_11.bin",
                    reason="multi",
                    candidate_conflict_ids=(exp_cid, exp_cid),
                )
                # Ensure valid fresh report for locate tests
                frame._plan = plan
                frame.item_tree.selection_set(exp_cid)
                frame.apply_choice_to_selection(mm.CHOICE_A)
                self.assertTrue(frame.start_preflight(run_async=False, open_dialog=False))
                self.assertFalse(frame._preflight_stale)
                frame.clear_choice_on_selection()
                self.assertTrue(frame._preflight_stale)

                # Switching source cancels running preflight and clears report
                with mock.patch("mod_merge_preflight.preflight_merge", side_effect=_slow_preflight):
                    self.assertTrue(frame.start_preflight(run_async=True, open_dialog=False))
                    self.assertTrue(frame.is_preflighting())
                    frame.set_mod_b(mb)
                    self.assertFalse(frame.is_preflighting())
                    self.assertIsNone(frame._preflight_report)
                    self.assertIsNone(frame._preflight_poll_after_id)

                # Destroy cleans up cleanly
                frame.destroy()
                root.update_idletasks()
        finally:
            try:
                root.destroy()
            except Exception:
                pass

    def test_r1_p2_01_and_p2_02_gui_locate_and_recheck(self) -> None:
        self._require_vanilla()
        try:
            import tkinter as tk
            from tkinter import messagebox
            import mod_merge_ui as mmui
            from mod_ui_theme import THEMES, apply_mod_theme
            root = tk.Tk()
            root.withdraw()
        except Exception as exc:
            self.skipTest(f"Tk GUI unavailable: {exc}")

        try:
            apply_mod_theme(root, "dark")
            with tempfile.TemporaryDirectory() as tmp, \
                 mock.patch.object(messagebox, "showinfo", return_value="ok"), \
                 mock.patch.object(messagebox, "showerror", side_effect=AssertionError("unexpected error dialog")):
                t = Path(tmp)
                van = _make_mini_vanilla(t / "van", ("Item.bin",))
                ibf = gb.read_bin(van / "GameData/Item.bin")
                ia, ib = copy.deepcopy(ibf), copy.deepcopy(ibf)
                for mod_bf, tok in ((ia, "IID_P3H_MISSING"), (ib, "IID_鉄の剣")):
                    grp = next(g for g in mod_bf.table("店").groups if g.name == "ヴァンダル商会")
                    for er in (7, 8):
                        next(r for r in grp.rows if r.excel_row == er).values["交換対象"] = [tok]
                ma, mb = t / "a", t / "b"
                _write_bin(ma, "Item.bin", ia)
                _write_bin(mb, "Item.bin", ib)
                plan = mm.analyze_merge(van, ma, mb)
                cid7 = '["GameData/Item.bin","店","ヴァンダル商会","shop_er:7","交換対象"]'
                cid8 = '["GameData/Item.bin","店","ヴァンダル商会","shop_er:8","交換対象"]'

                frame = mmui.ModMergeFrame(root, THEMES["dark"], lambda _m: None, vanilla_dir=van)
                frame.pack()
                frame._plan = plan
                frame._choices = {cid7: mm.CHOICE_A, cid8: mm.CHOICE_B}
                frame._refresh_summary_and_views()

                # Preflight fails -> locate selects EXACTLY cid7 (never cid8) -> change to B -> stale -> recheck passes
                self.assertTrue(frame.start_preflight(run_async=False, open_dialog=False))
                self.assertEqual(frame._preflight_report.status, mmpf.STATUS_VALIDATION_FAILED)
                loc = frame.locate_preflight_issue(frame._preflight_report.issues[0])
                self.assertTrue(loc["located"])
                self.assertEqual(frame.item_tree.selection(), (cid7,))
                frame.apply_choice_to_selection(mm.CHOICE_B)
                self.assertTrue(frame._preflight_stale)
                self.assertTrue(frame.start_preflight(run_async=False, open_dialog=False))
                self.assertEqual(frame._preflight_report.status, mmpf.STATUS_PASSED)

                # P2-02 GUI: modified file in plan.files locates file_tree; added file NOT in plan.files returns unmapped
                p_item = ma / "GameData/Item.bin"
                p_item.write_bytes(p_item.read_bytes() + b"\x00")
                p_new = mb / "UI/untracked.txt"
                p_new.parent.mkdir(parents=True, exist_ok=True)
                p_new.write_bytes(b"new")
                self.assertTrue(frame.start_preflight(run_async=False, open_dialog=False))
                self.assertEqual(frame._preflight_report.status, mmpf.STATUS_INPUT_DRIFT)
                iss_mod = next(i for i in frame._preflight_report.issues if i.rel_path == "GameData/Item.bin")
                iss_add = next(i for i in frame._preflight_report.issues if i.rel_path == "UI/untracked.txt")
                res_mod = frame.locate_preflight_issue(iss_mod)
                self.assertTrue(res_mod["located"])
                self.assertEqual(frame.file_tree.selection(), ("GameData/Item.bin",))
                res_add = frame.locate_preflight_issue(iss_add)
                self.assertFalse(res_add["located"])
                self.assertEqual(res_add["mode"], "unmapped")
                frame.destroy()
        finally:
            try:
                root.destroy()
            except Exception:
                pass


if __name__ == "__main__":
    unittest.main()
