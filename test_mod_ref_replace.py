"""Comprehensive acceptance suite for Phase 3 global reference batch replace & unlink/clear.

Covers all 6 acceptance groups in GOAL_GLOBAL_REF_PHASE3.md §5 including:
R3-01..R3-14, R3-02a/b/c, R3-10a, R3-11a, end-to-end delete-after-unlink loop,
and real-Tk smoke with strict unexpected-modal fail-fast interception.
"""
from __future__ import annotations

from contextlib import ExitStack
import copy
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import gamedata_bin as gb
import item_config as ic
import job_config as jc
import map_config as mc
import mod_global_save as mgs
import mod_ref_guard as mrg
import mod_ref_index as mri
import mod_ref_replace as mrr
import person_config as pc

ROOT = Path(__file__).resolve().parent
VAN_GD = ROOT / "GameData"


def _has_local_gamedata() -> bool:
    return (
        (VAN_GD / "Item.bin").is_file()
        and (VAN_GD / "Skill.bin").is_file()
        and (VAN_GD / "Job.bin").is_file()
        and (VAN_GD / "Person.bin").is_file()
        and (VAN_GD / "Growth.bin").is_file()
        and (VAN_GD / "Legion.bin").is_file()
        and (VAN_GD / "BattleField.bin").is_file()
    )


def _make_sessions(
    van_root: Path = ROOT,
    mod_root: Path | None = None,
    *,
    with_iss: bool = True,
    with_job: bool = True,
    with_person: bool = True,
    with_map: bool = True,
) -> dict[str, object]:
    out: dict[str, object] = {
        "item_skill": None,
        "job": None,
        "person": None,
        "map": None,
    }
    if with_iss:
        out["item_skill"] = ic.ItemConfigSession(van_root, mod_root)
    if with_job:
        out["job"] = jc.JobConfigSession(van_root, mod_root, item_skill_session=out["item_skill"])
    if with_person:
        out["person"] = pc.PersonConfigSession(
            van_root,
            mod_root,
            item_skill_session=out["item_skill"],
            job_session=out["job"],
        )
    if with_map:
        out["map"] = mc.MapConfigSession(van_root, mod_root, job_session=out["job"])
    return out


def _make_manager(
    sessions: dict[str, object],
    van_root: Path = ROOT,
    mod_root: Path | None = None,
) -> mri.GlobalRefIndexManager:
    def _prov() -> mri.LoadedSessionsSnapshot:
        return mri.LoadedSessionsSnapshot(
            item_skill_session=sessions.get("item_skill"),
            job_session=sessions.get("job"),
            person_session=sessions.get("person"),
            map_session=sessions.get("map"),
        )

    return mri.GlobalRefIndexManager(van_root, mod_root, session_provider=_prov)


def _find_first_item_by_kind_use(item_bf: gb.BinFile, kind: int, use: int, *, exclude: set[str] | None = None) -> str:
    ex = exclude or set()
    for r in item_bf.table("アイテム").rows:
        if r.key and r.key not in ex and r.values.get("種類") == kind and r.values.get("用途") == use:
            return r.key
    raise AssertionError(f"No item found with 種類={kind}, 用途={use}")


def _write_clean_mod_copy(van_gd: Path, mod_gd: Path, rel: str, bf: gb.BinFile) -> Path:
    dest = mod_gd / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(gb.write_bin(bf))
    return dest


def _same_size_overwrite(path: Path, data: bytes) -> None:
    st = path.stat()
    path.write_bytes(data)
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))


@unittest.skipUnless(_has_local_gamedata(), "requires local GameData/")
class TestGroup1AnchorsAndSchema(unittest.TestCase):
    """Group 1: Zero Tk imports, 3 real anchors with fixed targets, R3-13, R3-14."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.mgr = mri.GlobalRefIndexManager(ROOT, None)
        cls.snap = mrg.ensure_fresh_guard_snapshot(cls.mgr)

    def test_zero_tk_imports_in_mod_ref_replace(self) -> None:
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys, mod_ref_replace; assert not any(m == 'tkinter' or m.startswith('tkinter.') for m in sys.modules), [m for m in sys.modules if 'tkinter' in m]",
            ],
            capture_output=True,
            text=True,
            cwd=str(ROOT),
            timeout=20,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)

    def test_r3_14_whitelist_schema_matches_real_gamedata(self) -> None:
        errors = mrr.verify_whitelist_schema(VAN_GD)
        self.assertEqual(errors, [], f"Schema mismatches: {errors}")
        # Confirm excluded fields are NOT registered
        scopes_fields = {(s.file_scope, s.table, s.field) for s in mrr.REPLACEABLE_FIELDS.values()}
        self.assertNotIn(("Person.bin", "個人", "技能習得"), scopes_fields)
        self.assertNotIn(("AssetTable.bin", "アセットテーブル", "条件"), scopes_fields)
        self.assertNotIn(("AssetTable.bin", "アセットテーブル", "キーワード"), scopes_fields)
        self.assertNotIn(("Dispos/*.bin", "配置", "攻撃引数"), scopes_fields)
        self.assertNotIn(("Dispos/*.bin", "配置", "移動引数"), scopes_fields)

    def test_real_anchor_wooden_sword(self) -> None:
        self.assertEqual(len(self.snap.playable_dispos), 133)
        plan = mrr.build_batch_replace_plan(
            self.mgr, "IID_木製の剣", "IID_鉄の剣", "replace", snapshot=self.snap
        )
        self.assertEqual(len(plan.items), 45)
        self.assertEqual(len(plan.blocked_or_manual), 27)
        self.assertEqual(plan.total_candidate_count, 72)

    def test_r3_13_real_anchor_cavalier_replace_selfref_and_clear(self) -> None:
        p_ok = mrr.build_batch_replace_plan(
            self.mgr, "JID_軽騎兵", "JID_兵士", "replace", snapshot=self.snap
        )
        self.assertEqual(len(p_ok.items), 83)
        self.assertEqual(len(p_ok.blocked_or_manual), 10)

        p_self = mrr.build_batch_replace_plan(
            self.mgr, "JID_軽騎兵", "JID_カタフラクト", "replace", snapshot=self.snap
        )
        self.assertEqual(len(p_self.items), 82)
        self.assertEqual(len(p_self.blocked_or_manual), 11)
        self.assertTrue(any("自引用" in b.reason and b.row_key == "JID_カタフラクト" for b in p_self.blocked_or_manual))

        p_clear = mrr.build_batch_replace_plan(
            self.mgr, "JID_軽騎兵", "", "clear", snapshot=self.snap
        )
        self.assertEqual(len(p_clear.items), 58)
        self.assertEqual(len(p_clear.blocked_or_manual), 35)
        req_blocks = [b for b in p_clear.blocked_or_manual if "必填字段不可清空" in b.reason and b.field == "兵種"]
        self.assertEqual(len(req_blocks), 25)

    def test_real_anchor_legion_and_reject_skill_learnset_lid(self) -> None:
        plan = mrr.build_batch_replace_plan(
            self.mgr, "LID_ダグザ戦士隊", "LID_ダグザ槍兵隊", "replace", snapshot=self.snap
        )
        self.assertEqual(len(plan.items), 20)
        self.assertEqual(len(plan.blocked_or_manual), 42)
        with self.assertRaises(mrr.BatchReplaceError):
            mrr.build_batch_replace_plan(
                self.mgr, "LID_汎用", "LID_ダグザ槍兵隊", "replace", snapshot=self.snap
            )


@unittest.skipUnless(_has_local_gamedata(), "requires local GameData/")
class TestGroup2DataRulesAndPairings(unittest.TestCase):
    """Group 2: R3-04, R3-07, R3-08, R3-09, R3-10, R3-10a, 2D pruning, Dispos drops, self-ref."""

    def test_r3_04_four_material_count_pairings(self) -> None:
        sessions = _make_sessions(with_job=False, with_person=False, with_map=False)
        iss: ic.ItemConfigSession = sessions["item_skill"]  # type: ignore[assignment]
        mat = _find_first_item_by_kind_use(iss.cur_bf, 14, 13)
        mat2 = _find_first_item_by_kind_use(iss.cur_bf, 14, 13, exclude={mat})

        it_rows = iss.cur_bf.table("アイテム").rows
        r_repair = it_rows[0]
        r_forge = it_rows[1]
        r_unselected = it_rows[2]
        r_repair.values["修理素材"] = mat
        r_repair.values["素材数"] = 7
        r_forge.values["錬成素材"] = mat
        r_forge.values["素材数#2"] = 9
        r_unselected.values["修理素材"] = mat
        r_unselected.values["素材数"] = 11
        iss._item_dirty = True

        sk_rows = iss.cur_skill_bf.table("スキル").rows
        s_enh = sk_rows[0]
        s_tea = sk_rows[1]
        s_enh.values["強化素材"] = mat
        s_enh.values["素材数"] = 5
        s_tea.values["伝授素材"] = mat
        s_tea.values["素材数#2"] = 13
        iss._skill_dirty = True

        mgr = _make_manager(sessions)
        snap = mrg.ensure_fresh_guard_snapshot(mgr)

        # Replace preserves counts
        p_rep = mrr.build_batch_replace_plan(mgr, mat, mat2, "replace", snapshot=snap)
        chosen = [
            it.item_id for it in p_rep.items
            if (it.row_key == r_repair.key and it.field == "修理素材")
            or (it.row_key == r_forge.key and it.field == "錬成素材")
            or (it.row_key == s_enh.key and it.field == "強化素材")
            or (it.row_key == s_tea.key and it.field == "伝授素材")
        ]
        self.assertEqual(len(chosen), 4)
        mrr.execute_batch_replace(mgr, p_rep, chosen)
        # Re-read live rows after atomic session publish
        r_repair = next(r for r in iss.cur_bf.table("アイテム").rows if r.key == r_repair.key)
        r_forge = next(r for r in iss.cur_bf.table("アイテム").rows if r.key == r_forge.key)
        r_unselected = next(r for r in iss.cur_bf.table("アイテム").rows if r.key == r_unselected.key)
        s_enh = next(r for r in iss.cur_skill_bf.table("スキル").rows if r.key == s_enh.key)
        s_tea = next(r for r in iss.cur_skill_bf.table("スキル").rows if r.key == s_tea.key)
        self.assertEqual(r_repair.values["修理素材"], mat2)
        self.assertEqual(r_repair.values["素材数"], 7)
        self.assertEqual(r_forge.values["錬成素材"], mat2)
        self.assertEqual(r_forge.values["素材数#2"], 9)
        self.assertEqual(s_enh.values["強化素材"], mat2)
        self.assertEqual(s_enh.values["素材数"], 5)
        self.assertEqual(s_tea.values["伝授素材"], mat2)
        self.assertEqual(s_tea.values["素材数#2"], 13)
        # Unselected row completely untouched
        self.assertEqual(r_unselected.values["修理素材"], mat)
        self.assertEqual(r_unselected.values["素材数"], 11)

        # Clear zeroes all 4 paired counts while leaving unselected row untouched
        snap2 = mrg.ensure_fresh_guard_snapshot(mgr)
        p_clr = mrr.build_batch_replace_plan(mgr, mat2, "", "clear", snapshot=snap2)
        chosen_clr = [
            it.item_id for it in p_clr.items
            if (it.row_key == r_repair.key and it.field == "修理素材")
            or (it.row_key == r_forge.key and it.field == "錬成素材")
            or (it.row_key == s_enh.key and it.field == "強化素材")
            or (it.row_key == s_tea.key and it.field == "伝授素材")
        ]
        self.assertEqual(len(chosen_clr), 4)
        mrr.execute_batch_replace(mgr, p_clr, chosen_clr)
        # Re-read live rows after atomic session publish
        r_repair = next(r for r in iss.cur_bf.table("アイテム").rows if r.key == r_repair.key)
        r_forge = next(r for r in iss.cur_bf.table("アイテム").rows if r.key == r_forge.key)
        r_unselected = next(r for r in iss.cur_bf.table("アイテム").rows if r.key == r_unselected.key)
        s_enh = next(r for r in iss.cur_skill_bf.table("スキル").rows if r.key == s_enh.key)
        s_tea = next(r for r in iss.cur_skill_bf.table("スキル").rows if r.key == s_tea.key)
        self.assertEqual(r_repair.values["修理素材"], "")
        self.assertEqual(r_repair.values["素材数"], 0)
        self.assertEqual(r_forge.values["錬成素材"], "")
        self.assertEqual(r_forge.values["素材数#2"], 0)
        self.assertEqual(s_enh.values["強化素材"], "")
        self.assertEqual(s_enh.values["素材数"], 0)
        self.assertEqual(s_tea.values["伝授素材"], "")
        self.assertEqual(s_tea.values["素材数#2"], 0)
        self.assertEqual(r_unselected.values["修理素材"], mat)
        self.assertEqual(r_unselected.values["素材数"], 11)

    def test_r3_07_r3_08_shop_remove_row_precedence_and_exchange_pairing(self) -> None:
        sessions = _make_sessions(with_job=False, with_person=False, with_map=False)
        iss: ic.ItemConfigSession = sessions["item_skill"]  # type: ignore[assignment]
        iid_a, iid_b, iid_c = "IID_木製の剣", "IID_鉄の剣", "IID_青銅の剣"
        shop_tbl = iss.cur_bf.table("店")
        grp = shop_tbl.groups[0]
        base_len = len(grp.rows)
        # Row with BOTH アイテム == iid_a and 交換対象 containing iid_a
        r_both = copy.deepcopy(grp.rows[0])
        r_both.values["アイテム"] = iid_a
        r_both.values["交換対象"] = [iid_a, iid_b]
        r_both.values["交換個数"] = [3, 5]
        # Row with 交換対象 producing duplicate iid_b on replace
        r_dup = copy.deepcopy(grp.rows[0])
        r_dup.values["アイテム"] = iid_c
        r_dup.values["交換対象"] = [iid_b, iid_a, iid_b]
        r_dup.values["交換個数"] = [2, 4, 6]
        # Row with unequal length -> blocked
        r_bad = copy.deepcopy(grp.rows[0])
        r_bad.values["アイテム"] = iid_c
        r_bad.values["交換対象"] = [iid_a]
        r_bad.values["交換個数"] = [1, 2]
        grp.rows.extend([r_both, r_dup, r_bad])
        iss._item_dirty = True

        mgr = _make_manager(sessions)
        snap = mrg.ensure_fresh_guard_snapshot(mgr)

        # R3-08: replace preserves order & duplicates in 交換対象/交換個数; unequal row blocked
        p_rep = mrr.build_batch_replace_plan(mgr, iid_a, iid_b, "replace", snapshot=snap)
        dup_it = next(
            it for it in p_rep.items
            if it.file_rel == "Item.bin" and it.table == "店" and it.group == grp.name
            and it.row_idx == base_len + 1 and it.field == "交換対象"
        )
        self.assertEqual(dup_it.after_value, (iid_b, iid_b, iid_b))
        self.assertEqual(dup_it.paired_after, (2, 4, 6))
        self.assertTrue(
            any(b.row_idx == base_len + 2 and "长度不一致" in b.reason for b in p_rep.blocked_or_manual)
        )
        mrr.execute_batch_replace(mgr, p_rep, [dup_it.item_id])
        grp = iss.cur_bf.table("店").groups[0]
        self.assertEqual(grp.rows[base_len + 1].values["交換対象"], [iid_b, iid_b, iid_b])
        self.assertEqual(grp.rows[base_len + 1].values["交換個数"], [2, 4, 6])

        # R3-07: clear mode same-row remove_row vs field-only selection & separate counts
        snap2 = mrg.ensure_fresh_guard_snapshot(mgr)
        p_clr = mrr.build_batch_replace_plan(mgr, iid_a, "", "clear", snapshot=snap2)
        it_rm = next(
            it for it in p_clr.items
            if it.file_rel == "Item.bin" and it.table == "店" and it.group == grp.name
            and it.row_idx == base_len and it.field == "アイテム"
        )
        it_ex = next(
            it for it in p_clr.items
            if it.file_rel == "Item.bin" and it.table == "店" and it.group == grp.name
            and it.row_idx == base_len and it.field == "交換対象"
        )
        self.assertEqual(it_rm.action_kind, "remove_row")
        self.assertEqual(it_ex.subsumed_by_item_id, it_rm.item_id)

        # Selecting BOTH: op count = 1, affected ref count = 2
        sum_both = mrr.resolve_selection_summary(p_clr, [it_rm.item_id, it_ex.item_id])
        self.assertEqual(sum_both.operation_count, 1)
        self.assertEqual(sum_both.affected_ref_count, 2)
        self.assertEqual(sum_both.subsumed_count, 1)

        # Selecting ONLY 交換対象 MUST NOT remove the row, and removes matching 交換個数 index
        mrr.execute_batch_replace(mgr, p_clr, [it_ex.item_id])
        grp = iss.cur_bf.table("店").groups[0]
        self.assertEqual(len(grp.rows), base_len + 3)
        self.assertEqual(grp.rows[base_len].values["交換対象"], [iid_b])
        self.assertEqual(grp.rows[base_len].values["交換個数"], [5])
        self.assertEqual(grp.rows[base_len].values["アイテム"], iid_a)

        # Now selecting remove_row deletes the row cleanly
        snap3 = mrg.ensure_fresh_guard_snapshot(mgr)
        p_clr2 = mrr.build_batch_replace_plan(mgr, iid_a, "", "clear", snapshot=snap3)
        it_rm2 = next(
            it for it in p_clr2.items
            if it.file_rel == "Item.bin" and it.table == "店" and it.group == grp.name
            and it.row_idx == base_len and it.field == "アイテム"
        )
        mrr.execute_batch_replace(mgr, p_clr2, [it_rm2.item_id])
        grp = iss.cur_bf.table("店").groups[0]
        self.assertEqual(len(grp.rows), base_len + 2)

    def test_r3_09_long_array_duplicates_and_keyless_rows(self) -> None:
        sessions = _make_sessions(with_job=False, with_person=True, with_map=False)
        ps: pc.PersonConfigSession = sessions["person"]  # type: ignore[assignment]
        prow = ps.cur_bins["person"].table("個人").rows[0]
        # Construct >120-char array with duplicate target IID beyond truncation boundary
        filler = ["IID_青銅の剣", "IID_鉄の剣", "IID_鋼の剣", "IID_銀の剣", "IID_青銅の槍", "IID_鉄の槍", "IID_鋼の槍"]
        long_arr = filler + ["IID_木製の剣"] + filler + ["IID_木製の剣"]
        self.assertGreater(len(str(long_arr)), 160)
        prow.values["初期アイテム"] = list(long_arr)
        ps.dirty_bins["person"] = True
        ps._edit_seq += 1

        # Add duplicate keyless lottery rows
        iss: ic.ItemConfigSession = sessions["item_skill"]  # type: ignore[assignment]
        ltbl = iss.cur_bf.table("抽選")
        lgrp = ltbl.groups[0]
        l_base = len(lgrp.rows)
        lr1 = copy.deepcopy(lgrp.rows[0])
        lr1.values["アイテム"] = "IID_木製の剣"
        lr2 = copy.deepcopy(lgrp.rows[0])
        lr2.values["アイテム"] = "IID_木製の剣"
        lgrp.rows.extend([lr1, lr2])
        iss._item_dirty = True

        mgr = _make_manager(sessions)
        snap = mrg.ensure_fresh_guard_snapshot(mgr)
        plan = mrr.build_batch_replace_plan(mgr, "IID_木製の剣", "IID_鉄の剣", "replace", snapshot=snap)

        p_it = next(it for it in plan.items if it.file_rel == "Person.bin" and it.row_key == prow.key and it.field == "初期アイテム")
        self.assertEqual(p_it.matched_positions, (7, 15))
        self.assertEqual(len(p_it.before_value), len(long_arr))
        self.assertEqual(p_it.after_value[7], "IID_鉄の剣")
        self.assertEqual(p_it.after_value[15], "IID_鉄の剣")

        lot_its = [
            it for it in plan.items
            if it.file_rel == "Item.bin" and it.table == "抽選" and it.group == lgrp.name and it.row_idx in (l_base, l_base + 1)
        ]
        self.assertEqual(len(lot_its), 2)
        self.assertNotEqual(lot_its[0].item_id, lot_its[1].item_id)

        mrr.execute_batch_replace(mgr, plan, [p_it.item_id, lot_its[1].item_id])
        prow = next(r for r in ps.cur_bins["person"].table("個人").rows if r.key == prow.key)
        lgrp = iss.cur_bf.table("抽選").groups[0]
        self.assertEqual(prow.values["初期アイテム"], list(p_it.after_value))
        self.assertEqual(lgrp.rows[l_base].values["アイテム"], "IID_木製の剣")
        self.assertEqual(lgrp.rows[l_base + 1].values["アイテム"], "IID_鉄の剣")

    def test_r3_10_r3_10a_growth_categories_white_magic_and_blocks(self) -> None:
        sessions = _make_sessions(with_job=False, with_person=True, with_map=False)
        ps: pc.PersonConfigSession = sessions["person"]  # type: ignore[assignment]
        gtbl = ps.cur_bins["growth"].table("成長リスト")
        grp = gtbl.groups[0]

        def _add_growth_row(cat: int, tok: str, col: str = "1") -> int:
            r = copy.deepcopy(grp.rows[0])
            for c in pc.GROWTH_LIST_LEVELS:
                r.values[c] = ""
            r.values["カテゴリ"] = cat
            r.values[col] = tok
            grp.rows.append(r)
            return len(grp.rows) - 1

        idx_wm5 = _add_growth_row(5, "ライブ", "1")
        idx_wm6 = _add_growth_row(6, "リカバー", "1")
        idx_c8 = _add_growth_row(8, "傷薬", "1")
        idx_c2 = _add_growth_row(2, "ライブ", "1")
        idx_c1 = _add_growth_row(1, "ライブ", "1")
        ps.dirty_bins["growth"] = True
        ps._edit_seq += 1

        mgr = _make_manager(sessions)
        snap = mrg.ensure_fresh_guard_snapshot(mgr)

        # R3-10a: white magic ライブ -> リカバー (種類=6, 用途=2) ALLOWED in cat 5, BLOCKED in cat 2 & 1
        p_wm = mrr.build_batch_replace_plan(mgr, "IID_ライブ", "IID_リカバー", "replace", snapshot=snap)
        auto_wm = [it for it in p_wm.items if it.file_rel == "Growth.bin" and it.group == grp.name and it.row_idx == idx_wm5]
        self.assertEqual(len(auto_wm), 1)
        self.assertEqual(auto_wm[0].after_value, "リカバー")
        blk_c2 = [b for b in p_wm.blocked_or_manual if b.file_rel == "Growth.bin" and b.row_idx == idx_c2]
        blk_c1 = [b for b in p_wm.blocked_or_manual if b.file_rel == "Growth.bin" and b.row_idx == idx_c1]
        self.assertEqual(len(blk_c2), 1)
        self.assertIn("カテゴリ=2", blk_c2[0].reason)
        self.assertEqual(len(blk_c1), 1)
        self.assertIn("カテゴリ=1", blk_c1[0].reason)

        # Cross-purpose: white magic リカバー (6,2) -> consumable 傷薬 (14,2) BLOCKED in cat 6
        p_cross = mrr.build_batch_replace_plan(mgr, "IID_リカバー", "IID_傷薬", "replace", snapshot=snap)
        blk_wm6 = [b for b in p_cross.blocked_or_manual if b.file_rel == "Growth.bin" and b.row_idx == idx_wm6]
        self.assertEqual(len(blk_wm6), 1)
        self.assertIn("跨用途阻断", blk_wm6[0].reason)

        # Category 8: 傷薬 (14,2) -> 調合薬 (14,2) ALLOWED; 傷薬 -> 鉄の剣 (0,1) BLOCKED
        p_c8_ok = mrr.build_batch_replace_plan(mgr, "IID_傷薬", "IID_調合薬", "replace", snapshot=snap)
        self.assertTrue(any(it.row_idx == idx_c8 and it.after_value == "調合薬" for it in p_c8_ok.items))
        p_c8_bad = mrr.build_batch_replace_plan(mgr, "IID_傷薬", "IID_鉄の剣", "replace", snapshot=snap)
        self.assertTrue(any(b.row_idx == idx_c8 and "跨用途阻断" in b.reason for b in p_c8_bad.blocked_or_manual))

        # Sentinel なし rejected
        with self.assertRaises(mrr.BatchReplaceError):
            mrr.build_batch_replace_plan(mgr, "IID_傷薬", "なし", "replace", snapshot=snap)

        mrr.execute_batch_replace(mgr, p_wm, [auto_wm[0].item_id])
        grp = ps.cur_bins["growth"].table("成長リスト").groups[0]
        self.assertEqual(grp.rows[idx_wm5].values["1"], "リカバー")
        self.assertEqual(grp.rows[idx_c2].values["1"], "ライブ")

    def test_2d_prune_dispos_drop_zero_and_reliance_self_support(self) -> None:
        sessions = _make_sessions(with_job=False, with_person=True, with_map=True)
        iss: ic.ItemConfigSession = sessions["item_skill"]  # type: ignore[assignment]
        ps: pc.PersonConfigSession = sessions["person"]  # type: ignore[assignment]
        ms: mc.MapConfigSession = sessions["map"]  # type: ignore[assignment]

        # 2D data[,] pruning on Skill.bin (pick non-sentinel SID_ keys)
        real_srows = [r for r in iss.cur_skill_bf.table("スキル").rows if r.key and not mri._is_sentinel(r.key)]
        srow = real_srows[0]
        target_sid = real_srows[1].key
        other_sid = real_srows[2].key
        srow.values["必要スキル"] = [[target_sid], [target_sid, other_sid]]
        iss._skill_dirty = True

        # Dispos アイテム１ / 落下１ clear pairing
        st = ms.stages()[0]
        disp_rel = f"Dispos/{st.dispos_name}.bin"
        dbf = ms._load_bin(disp_rel)
        drow = dbf.table("配置").groups[0].rows[0]
        drow.values["アイテム１"] = "IID_木製の剣"
        drow.values["落下１"] = 1
        ms.mark_bin_dirty(disp_rel)

        # Reliance 対象１ == 対象２ block
        rel_tbl = ps.cur_bins["reliance"].table("支援会話")
        rrow = rel_tbl.rows[0]
        p1, p2 = rrow.values["対象１"], rrow.values["対象２"]

        mgr = _make_manager(sessions)
        snap = mrg.ensure_fresh_guard_snapshot(mgr)

        p_sk = mrr.build_batch_replace_plan(mgr, target_sid, "", "clear", snapshot=snap)
        sk_it = next(it for it in p_sk.items if it.row_key == srow.key and it.field == "必要スキル")
        mrr.execute_batch_replace(mgr, p_sk, [sk_it.item_id])
        srow = next(r for r in iss.cur_skill_bf.table("スキル").rows if r.key == srow.key)
        self.assertEqual(srow.values["必要スキル"], [[other_sid]])

        snap2 = mrg.ensure_fresh_guard_snapshot(mgr)
        p_disp = mrr.build_batch_replace_plan(mgr, "IID_木製の剣", "", "clear", snapshot=snap2)
        disp_it = next(
            it for it in p_disp.items
            if it.file_rel == disp_rel and it.row_idx == 0 and it.field == "アイテム１"
        )
        self.assertEqual(disp_it.paired_field, "落下１")
        self.assertEqual(disp_it.paired_after, 0)
        mrr.execute_batch_replace(mgr, p_disp, [disp_it.item_id])
        drow = ms._cur_bins[disp_rel].table("配置").groups[0].rows[0]
        self.assertEqual(drow.values["アイテム１"], "")
        self.assertEqual(drow.values["落下１"], 0)

        snap3 = mrg.ensure_fresh_guard_snapshot(mgr)
        p_rel = mrr.build_batch_replace_plan(mgr, p1, p2, "replace", snapshot=snap3)
        self.assertTrue(any(b.file_rel == "Reliance.bin" and "自支援" in b.reason for b in p_rel.blocked_or_manual))


@unittest.skipUnless(_has_local_gamedata(), "requires local GameData/")
class TestGroup3TransactionsAndPerson3Way(unittest.TestCase):
    """Group 3: zero-disk-write + save_all, R3-03, R3-05, R3-06, R3-11, R3-11a, R3-12."""

    def test_multi_session_memory_only_then_save_all_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mod_root = Path(tmp) / "romfs"
            (mod_root / "GameData").mkdir(parents=True)
            sessions = _make_sessions(ROOT, mod_root)
            # R1-P2-04: include Skill.bin (スキル.強化素材) so ALL managed sessions participate
            iss: ic.ItemConfigSession = sessions["item_skill"]  # type: ignore[assignment]
            sk_row = next(r for r in iss.cur_skill_bf.table("スキル").rows if r.key and not mri._is_sentinel(r.key))
            sk_row.values["強化素材"] = "IID_木製の剣"
            sk_row.values["素材数"] = 4
            iss._skill_dirty = True
            # Save baseline Skill.bin? No, keep as dirty memory edit so Save All writes it cleanly
            mgr = _make_manager(sessions, ROOT, mod_root)
            snap = mrg.ensure_fresh_guard_snapshot(mgr)
            plan = mrr.build_batch_replace_plan(mgr, "IID_木製の剣", "IID_鉄の剣", "replace", snapshot=snap)
            self.assertEqual(len(plan.items), 46)
            self.assertTrue(any(it.file_rel == "Skill.bin" and it.row_key == sk_row.key for it in plan.items))
            res = mrr.execute_batch_replace(mgr, plan, [it.item_id for it in plan.items])
            self.assertEqual(res.operation_count, 46)
            self.assertEqual(set(res.touched_sessions), {"item_skill", "job", "person", "map"})
            # Zero disk writes before Save All
            self.assertEqual(list((mod_root / "GameData").rglob("*.bin")), [])

            bundle = mgs.GlobalSessionBundle(
                vanilla_root=ROOT,
                mod_data_root=mod_root,
                item_skill_session=sessions["item_skill"],  # type: ignore[arg-type]
                job_session=sessions["job"],  # type: ignore[arg-type]
                person_session=sessions["person"],  # type: ignore[arg-type]
                map_session=sessions["map"],  # type: ignore[arg-type]
            )
            mgs.save_all_to_mod_dir(bundle, target_data_root=mod_root)

            # Independently read back EVERY touched file and verify EVERY executed hit location on disk
            saved_cache: dict[str, gb.BinFile] = {}
            for it in res.executed_items:
                if it.file_rel not in saved_cache:
                    saved_cache[it.file_rel] = gb.read_bin(mod_root / "GameData" / it.file_rel)
                bf = saved_cache[it.file_rel]
                g_excel = it.group_identity[3] if len(it.group_identity) >= 4 else None
                r_excel = it.row_identity[-1] if it.row_identity else None
                _t, _g, _ri, r = mrr._find_table_row(
                    bf, it.table, it.group, it.row_key, it.row_idx,
                    group_idx=it.group_idx, group_excel_row=g_excel, row_excel_row=r_excel,
                )
                self.assertIsNotNone(r, f"Missing row on disk for {it.item_id}")
                self.assertEqual(
                    mrr._freeze_val(r.values.get(it.field)),
                    it.after_value,
                    f"Disk mismatch for {it.item_id}",
                )
                if it.paired_field:
                    self.assertEqual(
                        mrr._freeze_val(r.values.get(it.paired_field)),
                        it.paired_after,
                        f"Paired disk mismatch for {it.item_id}",
                    )
            # Confirm Skill.bin count preserved
            saved_sk_row = next(r for r in saved_cache["Skill.bin"].table("スキル").rows if r.key == sk_row.key)
            self.assertEqual(saved_sk_row.values["強化素材"], "IID_鉄の剣")
            self.assertEqual(saved_sk_row.values["素材数"], 4)

    def test_r3_03_map_copy_phase_failure_full_isolation(self) -> None:
        sessions = _make_sessions()
        ms: mc.MapConfigSession = sessions["map"]  # type: ignore[assignment]
        ms._load_bin("Person.bin")
        mgr = _make_manager(sessions)
        snap = mrg.ensure_fresh_guard_snapshot(mgr)
        gv_before = snap.guard_version
        cur_keys = set(ms._cur_bins.keys())
        van_keys = set(ms._van_bins.keys())
        base_keys = set(ms._base_bins.keys())
        dirty_before = set(ms._dirty_bins)
        revs_before = dict(ms._bin_revs)
        seq_before = ms._edit_seq

        plan = mrr.build_batch_replace_plan(mgr, "IID_木製の剣", "IID_鉄の剣", "replace", snapshot=snap)

        def boom(idx: int, _it: object, _trials: object) -> None:
            if idx == 2:
                raise RuntimeError("injected copy failure")

        with self.assertRaisesRegex(RuntimeError, "injected copy failure"):
            mrr.execute_batch_replace(mgr, plan, [it.item_id for it in plan.items], _copy_hook=boom)

        self.assertEqual(set(ms._cur_bins.keys()), cur_keys)
        self.assertEqual(set(ms._van_bins.keys()), van_keys)
        self.assertEqual(set(ms._base_bins.keys()), base_keys)
        self.assertEqual(ms._dirty_bins, dirty_before)
        self.assertEqual(ms._bin_revs, revs_before)
        self.assertEqual(ms._edit_seq, seq_before)
        self.assertEqual(mrg.guard_version(mgr), gv_before)

    def test_r3_11_and_r3_11a_publish_rollback_before_and_mid_session(self) -> None:
        for inject_mode in ("before_session", "after_attr"):
            with self.subTest(inject_mode=inject_mode):
                sessions = _make_sessions()
                mgr = _make_manager(sessions)
                snap = mrg.ensure_fresh_guard_snapshot(mgr)
                gv_before = snap.guard_version
                snaps_before = {
                    k: (set(vars(s).keys()), {ak: av for ak, av in vars(s).items()})
                    for k, s in sessions.items()
                }
                plan = mrr.build_batch_replace_plan(mgr, "IID_木製の剣", "IID_鉄の剣", "replace", snapshot=snap)

                fired = {"done": False}

                def hook(stage: str, skey: str, real_s: object, payload: object) -> None:
                    if not fired["done"] and stage == inject_mode and skey == "person":
                        fired["done"] = True
                        if inject_mode == "after_attr":
                            # Also inject an extra attribute to prove rollback removes added attrs
                            vars(real_s)["_phase3_injected_attr"] = 12345
                        raise RuntimeError(f"injected {inject_mode}")

                with self.assertRaisesRegex(RuntimeError, f"injected {inject_mode}"):
                    mrr.execute_batch_replace(mgr, plan, [it.item_id for it in plan.items], _publish_hook=hook)

                self.assertTrue(fired["done"])
                for k, s in sessions.items():
                    orig_keys, orig_refs = snaps_before[k]
                    self.assertEqual(set(vars(s).keys()), orig_keys)
                    for ak, orig_ref in orig_refs.items():
                        self.assertIs(vars(s)[ak], orig_ref, f"{k}.{ak} ref changed after rollback")
                self.assertEqual(mrg.guard_version(mgr), gv_before)

    def test_r3_12_post_commit_ui_and_index_refresh_failure_isolation(self) -> None:
        sessions = _make_sessions()
        mgr = _make_manager(sessions)
        snap = mrg.ensure_fresh_guard_snapshot(mgr)
        plan = mrr.build_batch_replace_plan(mgr, "IID_木製の剣", "IID_鉄の剣", "replace", snapshot=snap)
        job_it = next(it for it in plan.items if it.file_rel == "Job.bin")

        def fail_ui(_res: object) -> None:
            raise RuntimeError("ui boom")

        def fail_idx(_res: object) -> None:
            raise RuntimeError("index boom")

        res = mrr.execute_batch_replace(
            mgr, plan, [job_it.item_id], on_refresh_ui=fail_ui, on_refresh_index=fail_idx
        )
        # Committed memory data MUST remain intact
        js: jc.JobConfigSession = sessions["job"]  # type: ignore[assignment]
        self.assertEqual(js.find_job_row(job_it.row_key).values["CC表示武器"], "IID_鉄の剣")
        self.assertIn("ui boom", res.ui_refresh_error)
        self.assertIn("index boom", res.index_refresh_error)
        # Index invalidated so next access rebuilds
        self.assertIsNone(mgr.snapshot)

    def test_r3_05_r3_06_person_dual_session_7_case_matrix(self) -> None:
        # Independent edits on both sides preserved while selected field synced to both
        sessions = _make_sessions(with_iss=False, with_job=False, with_map=True)
        ps: pc.PersonConfigSession = sessions["person"]  # type: ignore[assignment]
        ms: mc.MapConfigSession = sessions["map"]  # type: ignore[assignment]
        ms._load_bin("Person.bin")

        p_rows = ps.cur_bins["person"].table("個人").rows
        m_rows = ms._cur_bins["Person.bin"].table("個人").rows
        target_row_idx = next(
            i for i, r in enumerate(p_rows) if "IID_木製の剣" in (r.values.get("初期アイテム") or [])
        )
        p_row = p_rows[target_row_idx]
        m_row = m_rows[target_row_idx]
        pid = p_row.key
        p_row.values["HP"] = int(p_row.values["HP"]) + 7
        m_row.values["力"] = int(m_row.values["力"]) + 5
        ps.dirty_bins["person"] = True
        ps._edit_seq += 1
        ms.mark_bin_dirty("Person.bin")

        mgr = _make_manager(sessions)
        snap = mrg.ensure_fresh_guard_snapshot(mgr)
        plan = mrr.build_batch_replace_plan(mgr, "IID_木製の剣", "IID_鉄の剣", "replace", snapshot=snap)
        it_p = next(it for it in plan.items if it.file_rel == "Person.bin" and it.row_key == pid and it.field == "初期アイテム")
        mrr.execute_batch_replace(mgr, plan, [it_p.item_id])
        # Re-read live rows after atomic session publish
        p_rows = ps.cur_bins["person"].table("個人").rows
        m_rows = ms._cur_bins["Person.bin"].table("個人").rows
        p_row = p_rows[target_row_idx]
        m_row = m_rows[target_row_idx]
        # Both sides received the replacement AND kept their independent unsaved edits
        self.assertIn("IID_鉄の剣", p_row.values["初期アイテム"])
        self.assertIn("IID_鉄の剣", m_row.values["初期アイテム"])
        self.assertEqual(p_row.values["HP"], m_row.values["HP"] + 7)
        self.assertEqual(m_row.values["力"], p_row.values["力"] + 5)

        # Case 2: BASE=A, Person=B, Map=A -> syncs replaced B' to BOTH while preserving Map's independent edit
        c2_idx = next(
            i for i, r in enumerate(p_rows)
            if i != target_row_idx and "IID_木製の剣" in (r.values.get("初期アイテム") or [])
        )
        c2_pid = p_rows[c2_idx].key
        p_rows[c2_idx].values["初期アイテム"] = list(p_rows[c2_idx].values["初期アイテム"]) + ["IID_傷薬"]
        m_rows[c2_idx].values["力"] = int(m_rows[c2_idx].values["力"]) + 11
        expected_c2_force = m_rows[c2_idx].values["力"]
        ps._edit_seq += 1
        ms.mark_bin_dirty("Person.bin")
        snap_c2 = mrg.ensure_fresh_guard_snapshot(mgr)
        p_c2 = mrr.build_batch_replace_plan(mgr, "IID_木製の剣", "IID_鉄の剣", "replace", snapshot=snap_c2)
        it_c2 = next(it for it in p_c2.items if it.file_rel == "Person.bin" and it.row_key == c2_pid and it.field == "初期アイテム")
        mrr.execute_batch_replace(mgr, p_c2, [it_c2.item_id])
        p_rows = ps.cur_bins["person"].table("個人").rows
        m_rows = ms._cur_bins["Person.bin"].table("個人").rows
        self.assertIn("IID_鉄の剣", p_rows[c2_idx].values["初期アイテム"])
        self.assertIn("IID_傷薬", p_rows[c2_idx].values["初期アイテム"])
        self.assertEqual(p_rows[c2_idx].values["初期アイテム"], m_rows[c2_idx].values["初期アイテム"])
        self.assertEqual(m_rows[c2_idx].values["力"], expected_c2_force)

        # Case 3: BASE=A, Person=A, Map=B -> syncs replaced B' to BOTH while preserving Person's independent edit
        c3_idx = next(
            i for i, r in enumerate(p_rows)
            if i not in (target_row_idx, c2_idx) and "IID_木製の剣" in (r.values.get("初期アイテム") or [])
        )
        c3_pid = p_rows[c3_idx].key
        m_rows[c3_idx].values["初期アイテム"] = list(m_rows[c3_idx].values["初期アイテム"]) + ["IID_青銅の剣"]
        p_rows[c3_idx].values["HP"] = int(p_rows[c3_idx].values["HP"]) + 13
        expected_c3_hp = p_rows[c3_idx].values["HP"]
        ps._edit_seq += 1
        ms.mark_bin_dirty("Person.bin")
        snap_c3 = mrg.ensure_fresh_guard_snapshot(mgr)
        p_c3 = mrr.build_batch_replace_plan(mgr, "IID_木製の剣", "IID_鉄の剣", "replace", snapshot=snap_c3)
        it_c3 = next(it for it in p_c3.items if it.file_rel == "Person.bin" and it.row_key == c3_pid and it.field == "初期アイテム")
        mrr.execute_batch_replace(mgr, p_c3, [it_c3.item_id])
        p_rows = ps.cur_bins["person"].table("個人").rows
        m_rows = ms._cur_bins["Person.bin"].table("個人").rows
        self.assertIn("IID_鉄の剣", p_rows[c3_idx].values["初期アイテム"])
        self.assertIn("IID_青銅の剣", p_rows[c3_idx].values["初期アイテム"])
        self.assertEqual(p_rows[c3_idx].values["初期アイテム"], m_rows[c3_idx].values["初期アイテム"])
        self.assertEqual(p_rows[c3_idx].values["HP"], expected_c3_hp)

        # Case 4: BASE=A, Person=B, Map=B -> syncs replaced B' to BOTH
        c4_idx = next(
            i for i, r in enumerate(p_rows)
            if i not in (target_row_idx, c2_idx, c3_idx) and "IID_木製の剣" in (r.values.get("初期アイテム") or [])
        )
        c4_pid = p_rows[c4_idx].key
        both_val = list(p_rows[c4_idx].values["初期アイテム"]) + ["IID_鋼の剣"]
        p_rows[c4_idx].values["初期アイテム"] = list(both_val)
        m_rows[c4_idx].values["初期アイテム"] = list(both_val)
        ps._edit_seq += 1
        ms.mark_bin_dirty("Person.bin")
        snap_c4 = mrg.ensure_fresh_guard_snapshot(mgr)
        p_c4 = mrr.build_batch_replace_plan(mgr, "IID_木製の剣", "IID_鉄の剣", "replace", snapshot=snap_c4)
        it_c4 = next(it for it in p_c4.items if it.file_rel == "Person.bin" and it.row_key == c4_pid and it.field == "初期アイテム")
        mrr.execute_batch_replace(mgr, p_c4, [it_c4.item_id])
        p_rows = ps.cur_bins["person"].table("個人").rows
        m_rows = ms._cur_bins["Person.bin"].table("個人").rows
        self.assertIn("IID_鉄の剣", p_rows[c4_idx].values["初期アイテム"])
        self.assertIn("IID_鋼の剣", p_rows[c4_idx].values["初期アイテム"])
        self.assertEqual(p_rows[c4_idx].values["初期アイテム"], m_rows[c4_idx].values["初期アイテム"])

        # Case 7: Single-side added row on Person side only -> updates ONLY Person, never copies to Map
        added_row = copy.deepcopy(p_rows[0])
        added_row.key = "PID_Phase3Added"
        added_row.values["初期アイテム"] = ["IID_木製の剣"]
        p_rows.append(added_row)
        ps._edit_seq += 1
        snap_c7 = mrg.ensure_fresh_guard_snapshot(mgr)
        p_c7 = mrr.build_batch_replace_plan(mgr, "IID_木製の剣", "IID_鉄の剣", "replace", snapshot=snap_c7)
        it_c7 = next(it for it in p_c7.items if it.file_rel == "Person.bin" and it.row_key == "PID_Phase3Added" and it.field == "初期アイテム")
        mrr.execute_batch_replace(mgr, p_c7, [it_c7.item_id])
        p_rows = ps.cur_bins["person"].table("個人").rows
        m_rows = ms._cur_bins["Person.bin"].table("個人").rows
        self.assertEqual(next(r for r in p_rows if r.key == "PID_Phase3Added").values["初期アイテム"], ["IID_鉄の剣"])
        self.assertFalse(any(r.key == "PID_Phase3Added" for r in m_rows))

        # Case 5: Same-field different-value conflict -> blocked
        p_row = p_rows[target_row_idx]
        m_row = m_rows[target_row_idx]
        p_row.values["前期デフォルト兵種"] = ["JID_軽騎兵"]
        m_row.values["前期デフォルト兵種"] = ["JID_兵士"]
        ps._edit_seq += 1
        ms.mark_bin_dirty("Person.bin")
        snap2 = mrg.ensure_fresh_guard_snapshot(mgr)
        p_conf = mrr.build_batch_replace_plan(mgr, "JID_軽騎兵", "JID_兵士", "replace", snapshot=snap2)
        self.assertTrue(
            any(b.row_key == pid and b.field == "前期デフォルト兵種" and "双侧冲突" in b.reason for b in p_conf.blocked_or_manual)
        )

        # Case 6: Delete on Map side + modify on Person side -> blocked
        del_idx = next(i for i, r in enumerate(p_rows) if i != target_row_idx and "IID_木製の剣" in (r.values.get("初期アイテム") or []))
        del_pid = p_rows[del_idx].key
        p_rows[del_idx].values["HP"] = int(p_rows[del_idx].values["HP"]) + 3
        m_rows.pop(del_idx)
        ps._edit_seq += 1
        ms.mark_bin_dirty("Person.bin")
        snap3 = mrg.ensure_fresh_guard_snapshot(mgr)
        p_dm = mrr.build_batch_replace_plan(mgr, "IID_木製の剣", "IID_鉄の剣", "replace", snapshot=snap3)
        self.assertTrue(
            any(b.row_key == del_pid and "删除/修改冲突" in b.reason for b in p_dm.blocked_or_manual)
        )

        # Base mismatch -> raises BatchReplaceConflictError
        ms._base_bins["Person.bin"] = copy.deepcopy(ms._base_bins["Person.bin"])
        ms._base_bins["Person.bin"].table("個人").rows[0].values["HP"] += 99
        snap4 = mrg.ensure_fresh_guard_snapshot(mgr)
        with self.assertRaises(mrr.BatchReplaceConflictError):
            mrr.build_batch_replace_plan(mgr, "IID_木製の剣", "IID_鉄の剣", "replace", snapshot=snap4)


@unittest.skipUnless(_has_local_gamedata(), "requires local GameData/")
class TestGroup4LazyLoadDriftAndDeleteLoop(unittest.TestCase):
    """Group 4: R3-01, R3-02a, R3-02b, R3-02c, delete-after-unlink loop, partial selection (Group 5)."""

    def test_r3_01_first_time_lazy_load_rebind_and_partial_selection(self) -> None:
        sessions = _make_sessions(with_iss=True, with_job=False, with_person=False, with_map=False)
        mgr = _make_manager(sessions)
        snap = mrg.ensure_fresh_guard_snapshot(mgr)
        plan_v1 = mrr.build_batch_replace_plan(mgr, "IID_木製の剣", "IID_鉄の剣", "replace", snapshot=snap)
        chosen = [
            it.item_id for it in plan_v1.items
            if it.file_rel in ("Job.bin", "Person.bin")
        ][:3]

        def loader(keys: set[str]) -> None:
            if "job" in keys and sessions["job"] is None:
                sessions["job"] = jc.JobConfigSession(ROOT, None, item_skill_session=sessions["item_skill"])
            if "person" in keys and sessions["person"] is None:
                sessions["person"] = pc.PersonConfigSession(
                    ROOT, None, item_skill_session=sessions["item_skill"], job_session=sessions["job"]
                )

        res = mrr.execute_batch_replace(mgr, plan_v1, chosen, session_loader=loader)
        self.assertEqual(res.operation_count, 3)
        self.assertEqual(set(res.lazy_loaded_sessions), {"job", "person"})
        # Group 5: remaining unselected references remain unchanged
        post = res.post_snapshot or mrg.ensure_fresh_guard_snapshot(mgr)
        p_rem = mrr.build_batch_replace_plan(mgr, "IID_木製の剣", "IID_鉄の剣", "replace", snapshot=post)
        self.assertEqual(len(p_rem.items), 45 - 3)

    def test_r3_02a_unselected_disk_row_drift_during_lazy_load_blocks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mod_root = Path(tmp) / "romfs"
            mod_gd = mod_root / "GameData"
            job_bf = gb.read_bin(VAN_GD / "Job.bin")
            job_p = _write_clean_mod_copy(VAN_GD, mod_gd, "Job.bin", job_bf)

            sessions = _make_sessions(ROOT, mod_root, with_iss=True, with_job=False, with_person=False, with_map=False)
            mgr = _make_manager(sessions, ROOT, mod_root)
            snap = mrg.ensure_fresh_guard_snapshot(mgr)
            plan = mrr.build_batch_replace_plan(mgr, "IID_木製の剣", "IID_鉄の剣", "replace", snapshot=snap)
            job_it = next(it for it in plan.items if it.file_rel == "Job.bin")

            def loader_with_disk_drift(keys: set[str]) -> None:
                # Modify an UNSELECTED row on disk during lazy-load
                dirty_bf = gb.read_bin(job_p)
                other_row = next(r for r in dirty_bf.table("兵種").rows if r.key != job_it.row_key)
                other_row.values["ランク"] = int(other_row.values.get("ランク", 0)) + 1
                _same_size_overwrite(job_p, gb.write_bin(dirty_bf))
                if "job" in keys:
                    sessions["job"] = jc.JobConfigSession(ROOT, mod_root, item_skill_session=sessions["item_skill"])

            with self.assertRaises(mrr.BatchReplaceDriftError):
                mrr.execute_batch_replace(mgr, plan, [job_it.item_id], session_loader=loader_with_disk_drift)

    def test_r3_02b_other_loaded_session_change_during_lazy_load_blocks(self) -> None:
        sessions = _make_sessions(with_iss=True, with_job=False, with_person=False, with_map=False)
        mgr = _make_manager(sessions)
        snap = mrg.ensure_fresh_guard_snapshot(mgr)
        plan = mrr.build_batch_replace_plan(mgr, "IID_木製の剣", "IID_鉄の剣", "replace", snapshot=snap)
        job_it = next(it for it in plan.items if it.file_rel == "Job.bin")

        def loader_with_iss_drift(keys: set[str]) -> None:
            iss: ic.ItemConfigSession = sessions["item_skill"]  # type: ignore[assignment]
            iss.cur_bf.table("アイテム").rows[0].values["値段"] = 999
            iss._item_dirty = True
            if "job" in keys:
                sessions["job"] = jc.JobConfigSession(ROOT, None, item_skill_session=iss)

        with self.assertRaises(mrr.BatchReplaceDriftError):
            mrr.execute_batch_replace(mgr, plan, [job_it.item_id], session_loader=loader_with_iss_drift)

    def test_r3_02c_stale_clean_session_against_disk_blocks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mod_root = Path(tmp) / "romfs"
            mod_gd = mod_root / "GameData"
            job_p = _write_clean_mod_copy(VAN_GD, mod_gd, "Job.bin", gb.read_bin(VAN_GD / "Job.bin"))

            sessions = _make_sessions(ROOT, mod_root, with_iss=True, with_job=True, with_person=False, with_map=False)
            # Externally mutate Job.bin on disk while job_session stays clean
            ext_bf = gb.read_bin(job_p)
            ext_bf.table("兵種").rows[0].values["ランク"] = int(ext_bf.table("兵種").rows[0].values.get("ランク", 0)) + 1
            _same_size_overwrite(job_p, gb.write_bin(ext_bf))

            mgr = _make_manager(sessions, ROOT, mod_root)
            snap = mrg.ensure_fresh_guard_snapshot(mgr)
            with self.assertRaisesRegex(mrr.BatchReplaceDriftError, "请先重新解析"):
                mrr.build_batch_replace_plan(mgr, "IID_木製の剣", "IID_鉄の剣", "replace", snapshot=snap)

    def test_delete_after_unlink_end_to_end_loop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mod_root = Path(tmp) / "romfs"
            (mod_root / "GameData").mkdir(parents=True)
            sessions = _make_sessions(ROOT, mod_root)
            iss: ic.ItemConfigSession = sessions["item_skill"]  # type: ignore[assignment]
            ps: pc.PersonConfigSession = sessions["person"]  # type: ignore[assignment]
            ms: mc.MapConfigSession = sessions["map"]  # type: ignore[assignment]

            src_idx = next(i for i, r in enumerate(iss.cur_bf.table("アイテム").rows) if r.key == "IID_木製の剣")
            new_iid = "IID_Phase3TestBlade"
            new_idx = iss.clone_item_row(src_idx, new_iid)
            # Reference from Shop, Person, and Dispos
            shop_grp = iss.cur_bf.table("店").groups[0]
            srow = copy.deepcopy(shop_grp.rows[0])
            srow.values["アイテム"] = new_iid
            shop_grp.rows.append(srow)
            iss._item_dirty = True

            prow = ps.cur_bins["person"].table("個人").rows[0]
            prow.values["初期アイテム"] = list(prow.values.get("初期アイテム") or []) + [new_iid]
            ps.dirty_bins["person"] = True
            ps._edit_seq += 1

            st = ms.stages()[0]
            drel = f"Dispos/{st.dispos_name}.bin"
            dbf = ms._load_bin(drel)
            drow = dbf.table("配置").groups[0].rows[0]
            drow.values["アイテム１"] = new_iid
            drow.values["落下１"] = 1
            ms.mark_bin_dirty(drel)

            mgr = _make_manager(sessions, ROOT, mod_root)
            snap = mrg.ensure_fresh_guard_snapshot(mgr)
            rep_before = mrg.check_delete_dependencies(snap, new_iid)
            self.assertEqual(len(rep_before.managed_blockers), 3)

            plan = mrr.build_batch_replace_plan(mgr, new_iid, "", "clear", snapshot=snap)
            res = mrr.execute_batch_replace(mgr, plan, [it.item_id for it in plan.items])
            self.assertEqual(res.operation_count, 3)

            snap_after = mrg.ensure_fresh_guard_snapshot(mgr)
            rep_after = mrg.check_delete_dependencies(snap_after, new_iid)
            self.assertEqual(len(rep_after.managed_blockers), 0)

            mrg.delete_with_guard(iss, snap_after, new_iid, "delete_added_item_row", new_idx)
            bundle = mgs.GlobalSessionBundle(
                vanilla_root=ROOT,
                mod_data_root=mod_root,
                item_skill_session=iss,
                job_session=sessions["job"],  # type: ignore[arg-type]
                person_session=ps,
                map_session=ms,
            )
            mgs.save_all_to_mod_dir(bundle, target_data_root=mod_root)
            saved_item = gb.read_bin(mod_root / "GameData" / "Item.bin")
            self.assertFalse(any(r.key == new_iid for r in saved_item.table("アイテム").rows))

    def test_r1_p1_01_remove_row_reindexes_row_idx_across_shop_lottery_learnset_and_save_all(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mod_root = Path(tmp) / "romfs"
            (mod_root / "GameData").mkdir(parents=True)
            sessions = _make_sessions(ROOT, mod_root, with_job=False, with_map=False)
            iss: ic.ItemConfigSession = sessions["item_skill"]  # type: ignore[assignment]
            ps: pc.PersonConfigSession = sessions["person"]  # type: ignore[assignment]

            # Shop: delete indices 0 & 2 out of [0,1,2,3]
            shop_grp = iss.cur_bf.table("店").groups[0]
            s_tpl = shop_grp.rows[0]
            shop_rows = []
            for i, iid in enumerate(("IID_木製の剣", "IID_鉄の剣", "IID_木製の剣", "IID_青銅の剣")):
                r = copy.deepcopy(s_tpl)
                r.idx = i
                r.excel_row = 900 + i
                r.values["アイテム"] = iid
                shop_rows.append(r)
            shop_grp.rows = shop_rows

            # Lottery: delete indices 0 & 2 out of [0,1,2,3]
            lot_grp = iss.cur_bf.table("抽選").groups[0]
            l_tpl = lot_grp.rows[0]
            lot_rows = []
            for i, iid in enumerate(("IID_木製の剣", "IID_鉄の剣", "IID_木製の剣", "IID_青銅の剣")):
                r = copy.deepcopy(l_tpl)
                r.idx = i
                r.excel_row = 910 + i
                r.values["アイテム"] = iid
                lot_rows.append(r)
            lot_grp.rows = lot_rows
            iss._item_dirty = True

            # Growth.bin / 技能習得: delete indices 0 & 2 out of [0,1,2,3]
            learn_tbl = ps.cur_bins["growth"].table("技能習得")
            learn_grp = next(g for g in learn_tbl.groups if g.rows)
            real_sids = [r.key for r in iss.cur_skill_bf.table("スキル").rows if r.key and not mri._is_sentinel(r.key)]
            src_sid, keep1, keep2 = real_sids[0], real_sids[1], real_sids[2]
            g_tpl = learn_grp.rows[0]
            g_rows = []
            for i, sid in enumerate((src_sid, keep1, src_sid, keep2)):
                r = copy.deepcopy(g_tpl)
                r.idx = i
                r.excel_row = 920 + i
                r.values["スキル"] = sid
                g_rows.append(r)
            learn_grp.rows = g_rows
            ps.dirty_bins["growth"] = True
            ps._edit_seq += 1

            mgr = _make_manager(sessions, ROOT, mod_root)
            snap = mrg.ensure_fresh_guard_snapshot(mgr)

            # Execute clear remove_row on Shop & Lottery
            p_item = mrr.build_batch_replace_plan(mgr, "IID_木製の剣", "", "clear", snapshot=snap)
            rm_item_ids = [
                it.item_id for it in p_item.items
                if it.file_rel == "Item.bin" and it.action_kind == "remove_row"
                and ((it.table == "店" and it.group == shop_grp.name) or (it.table == "抽選" and it.group == lot_grp.name))
            ]
            self.assertEqual(len(rm_item_ids), 4)
            mrr.execute_batch_replace(mgr, p_item, rm_item_ids)

            # Execute clear remove_row on Growth.bin / 技能習得
            snap2 = mrg.ensure_fresh_guard_snapshot(mgr)
            p_sid = mrr.build_batch_replace_plan(mgr, src_sid, "", "clear", snapshot=snap2)
            rm_learn_ids = [
                it.item_id for it in p_sid.items
                if it.file_rel == "Growth.bin" and it.table == "技能習得" and it.group == learn_grp.name and it.action_kind == "remove_row"
            ]
            self.assertEqual(len(rm_learn_ids), 2)
            mrr.execute_batch_replace(mgr, p_sid, rm_learn_ids)

            # Verify memory indices
            mem_shop = iss.cur_bf.table("店").groups[0].rows
            mem_lot = iss.cur_bf.table("抽選").groups[0].rows
            mem_learn = next(g for g in ps.cur_bins["growth"].table("技能習得").groups if g.name == learn_grp.name).rows
            self.assertEqual([r.idx for r in mem_shop], [0, 1])
            self.assertEqual([r.values["アイテム"] for r in mem_shop], ["IID_鉄の剣", "IID_青銅の剣"])
            self.assertEqual([r.idx for r in mem_lot], [0, 1])
            self.assertEqual([r.values["アイテム"] for r in mem_lot], ["IID_鉄の剣", "IID_青銅の剣"])
            self.assertEqual([r.idx for r in mem_learn], [0, 1])
            self.assertEqual([r.values["スキル"] for r in mem_learn], [keep1, keep2])

            # Verify binary serialize/deserialize roundtrip
            rt_item = gb.read_bin(gb.write_bin(iss.cur_bf))
            rt_growth = gb.read_bin(gb.write_bin(ps.cur_bins["growth"]))
            self.assertEqual([r.idx for r in rt_item.table("店").groups[0].rows], [0, 1])
            self.assertEqual([r.idx for r in rt_item.table("抽選").groups[0].rows], [0, 1])
            self.assertEqual([r.idx for r in next(g for g in rt_growth.table("技能習得").groups if g.name == learn_grp.name).rows], [0, 1])

            # Verify Save All disk roundtrip
            bundle = mgs.GlobalSessionBundle(
                vanilla_root=ROOT,
                mod_data_root=mod_root,
                item_skill_session=iss,
                person_session=ps,
            )
            mgs.save_all_to_mod_dir(bundle, target_data_root=mod_root)
            disk_item = gb.read_bin(mod_root / "GameData" / "Item.bin")
            disk_growth = gb.read_bin(mod_root / "GameData" / "Growth.bin")
            self.assertEqual([r.idx for r in disk_item.table("店").groups[0].rows], [0, 1])
            self.assertEqual([r.idx for r in disk_item.table("抽選").groups[0].rows], [0, 1])
            self.assertEqual([r.idx for r in next(g for g in disk_growth.table("技能習得").groups if g.name == learn_grp.name).rows], [0, 1])

    def test_r1_p1_02_target_must_exist_in_effective_snapshot_blocks_single_side_deleted_pid(self) -> None:
        sessions = _make_sessions(with_iss=True, with_job=False, with_person=True, with_map=True)
        ps: pc.PersonConfigSession = sessions["person"]  # type: ignore[assignment]
        ms: mc.MapConfigSession = sessions["map"]  # type: ignore[assignment]
        ms._load_bin("Person.bin")
        rel_row = ps.cur_bins["reliance"].table("支援会話").rows[0]
        src_pid = rel_row.values["対象１"]
        tgt_pid = rel_row.values["対象２"]

        # Cleanly delete tgt_pid on Map side only (so tgt_pid disappears from effective snapshot)
        m_rows = ms._cur_bins["Person.bin"].table("個人").rows
        m_idx = next(i for i, r in enumerate(m_rows) if r.key == tgt_pid)
        m_rows.pop(m_idx)
        for i, r in enumerate(m_rows):
            r.idx = i
        ms.mark_bin_dirty("Person.bin")

        mgr = _make_manager(sessions)
        snap = mrg.ensure_fresh_guard_snapshot(mgr)
        self.assertIsNone(snap.get_entity(tgt_pid))
        with self.assertRaises(mrr.BatchReplaceError):
            mrr.build_batch_replace_plan(mgr, src_pid, tgt_pid, "replace", snapshot=snap)

        # Also verify mismatched entity type in snapshot is rejected
        fake_snap = copy.copy(snap)
        fake_snap.entities = dict(snap.entities)
        fake_rec = mri.EntityRecord(tgt_pid, "IID", "fake", "vanilla", "Item.bin", "アイテム", 0)
        fake_snap.entities[tgt_pid] = fake_rec
        with self.assertRaises(mrr.BatchReplaceError):
            mrr.build_batch_replace_plan(mgr, src_pid, tgt_pid, "replace", snapshot=fake_snap)

    def test_r1_p2_01_duplicate_named_groups_same_row_idx_diff_excel_row_and_ambiguous_fail_closed(self) -> None:
        sessions = _make_sessions(with_job=False, with_person=False, with_map=False)
        iss: ic.ItemConfigSession = sessions["item_skill"]  # type: ignore[assignment]
        stbl = iss.cur_bf.table("店")
        base_gcount = len(stbl.groups)

        # Case A: Two duplicate-named groups with same row_idx=0 and DIFFERENT excel_row
        g_a = copy.deepcopy(stbl.groups[0])
        g_a.name = "DUP_SHOP"
        g_a.idx = base_gcount
        g_a.excel_row = 100
        r_a = copy.deepcopy(g_a.rows[0])
        r_a.idx = 0
        r_a.excel_row = 101
        r_a.values["アイテム"] = "IID_木製の剣"
        g_a.rows = [r_a]

        g_b = copy.deepcopy(stbl.groups[0])
        g_b.name = "DUP_SHOP"
        g_b.idx = base_gcount + 1
        g_b.excel_row = 200
        r_b = copy.deepcopy(g_b.rows[0])
        r_b.idx = 0
        r_b.excel_row = 202
        r_b.values["アイテム"] = "IID_木製の剣"
        g_b.rows = [r_b]

        stbl.groups.extend([g_a, g_b])
        iss._item_dirty = True

        mgr = _make_manager(sessions)
        snap = mrg.ensure_fresh_guard_snapshot(mgr)
        plan = mrr.build_batch_replace_plan(mgr, "IID_木製の剣", "IID_鉄の剣", "replace", snapshot=snap)
        dup_items = [it for it in plan.items if it.group == "DUP_SHOP"]
        self.assertEqual(len(dup_items), 2)
        self.assertNotEqual(dup_items[0].item_id, dup_items[1].item_id)
        self.assertEqual({it.group_idx for it in dup_items}, {base_gcount, base_gcount + 1})

        # Fail-closed direct lookup without group_idx / excel_row
        with self.assertRaises(mrr.BatchReplaceError):
            mrr._find_table_row(iss.cur_bf, "店", "DUP_SHOP", "", 0)

        # Executing ONLY the 2nd duplicate-named group leaves the 1st untouched
        second_it = next(it for it in dup_items if it.group_idx == base_gcount + 1)
        mrr.execute_batch_replace(mgr, plan, [second_it.item_id])
        stbl_after = iss.cur_bf.table("店")
        self.assertEqual(stbl_after.groups[base_gcount].rows[0].values["アイテム"], "IID_木製の剣")
        self.assertEqual(stbl_after.groups[base_gcount + 1].rows[0].values["アイテム"], "IID_鉄の剣")

        # Case B: Indistinguishable duplicate metadata fails closed into blocked_or_manual
        g_c = copy.deepcopy(stbl_after.groups[base_gcount])
        g_c.name = "TIE_SHOP"
        g_c.idx = 999
        g_c.excel_row = 777
        g_c.rows[0].idx = 0
        g_c.rows[0].excel_row = 778
        g_c.rows[0].values["アイテム"] = "IID_木製の剣"
        g_d = copy.deepcopy(g_c)
        stbl_after.groups.extend([g_c, g_d])
        iss._item_dirty = True
        snap_tie = mrg.ensure_fresh_guard_snapshot(mgr)
        plan_tie = mrr.build_batch_replace_plan(mgr, "IID_木製の剣", "IID_鉄の剣", "replace", snapshot=snap_tie)
        self.assertFalse(any(it.group == "TIE_SHOP" for it in plan_tie.items))
        tie_blocked = [b for b in plan_tie.blocked_or_manual if b.group == "TIE_SHOP"]
        self.assertEqual(len(tie_blocked), 2)
        self.assertTrue(all("保守阻断" in b.reason for b in tie_blocked))

    def test_r1_p2_03_managed_parse_failure_fail_closed_and_readonly_scan_warning_surfaced(self) -> None:
        # 1. Managed parse failure -> strict fail-closed
        with tempfile.TemporaryDirectory() as tmp:
            mod_root = Path(tmp) / "romfs"
            mod_gd = mod_root / "GameData"
            mod_gd.mkdir(parents=True)
            (mod_gd / "Job.bin").write_bytes(b"CORRUPT_MANAGED_BIN")
            sessions = _make_sessions(ROOT, None, with_iss=True, with_job=False, with_person=False, with_map=False)
            mgr = _make_manager(sessions, ROOT, mod_root)
            with self.assertRaisesRegex(ValueError, "Job.bin"):
                mrg.ensure_fresh_guard_snapshot(mgr)

        # 2. Read-only scan failure -> explicit warning surfaced in plan & result
        with tempfile.TemporaryDirectory() as tmp:
            mod_root = Path(tmp) / "romfs"
            mod_gd = mod_root / "GameData"
            mod_gd.mkdir(parents=True)
            (mod_gd / "Subquest.bin").write_bytes(b"CORRUPT_READONLY_BIN")
            sessions = _make_sessions(ROOT, mod_root, with_iss=True, with_job=True, with_person=False, with_map=False)
            mgr = _make_manager(sessions, ROOT, mod_root)
            snap = mrg.ensure_fresh_guard_snapshot(mgr)
            plan = mrr.build_batch_replace_plan(mgr, "IID_木製の剣", "IID_鉄の剣", "replace", snapshot=snap)
            self.assertTrue(any("Subquest.bin" in w and "未知风险" in w for w in plan.warnings))
            job_it = next(it for it in plan.items if it.file_rel == "Job.bin")
            res = mrr.execute_batch_replace(mgr, plan, [job_it.item_id])
            self.assertTrue(any("Subquest.bin" in w for w in res.readonly_scan_warnings))
            self.assertEqual(res.manual_count, len(plan.blocked_or_manual))

    def test_r1_p2_02_live_companion_bins_includes_lazy_loaded_sessions(self) -> None:
        import mod_viewer as mv

        sessions = _make_sessions(ROOT, None, with_iss=True, with_job=True, with_person=True, with_map=True)
        dummy = object.__new__(mv.ModViewerApp)
        dummy._person_editor = None
        dummy._job_editor = None
        dummy._map_editor = None
        dummy._lazy_person_session = sessions["person"]
        dummy._lazy_job_session = sessions["job"]
        dummy._lazy_map_session = sessions["map"]

        bins_map, rev1 = mv.ModViewerApp._live_companion_bins(dummy)
        self.assertTrue({"Job.bin", "Person.bin", "Growth.bin", "Costume.bin"}.issubset(bins_map.keys()))
        self.assertEqual(len(rev1), 3)

        # Mutate lazy-loaded job session and verify revision tuple changes
        js: jc.JobConfigSession = sessions["job"]  # type: ignore[assignment]
        js._edit_seq += 1
        _bins2, rev2 = mv.ModViewerApp._live_companion_bins(dummy)
        self.assertNotEqual(rev1, rev2)

        # Verify ItemConfigSession skill dependency query sees lazy-loaded Person.bin edit
        iss: ic.ItemConfigSession = sessions["item_skill"]  # type: ignore[assignment]
        iss._live_companion_bins_provider = lambda: mv.ModViewerApp._live_companion_bins(dummy)
        target_sid = next(r.key for r in iss.cur_skill_bf.table("スキル").rows if r.key and not mri._is_sentinel(r.key))
        ps: pc.PersonConfigSession = sessions["person"]  # type: ignore[assignment]
        prow = next(r for r in ps.cur_bins["person"].table("個人").rows if r.key and target_sid not in (r.values.get("強制スキル") or []))
        prow.values["強制スキル"] = list(prow.values.get("強制スキル") or []) + [target_sid]
        ps._edit_seq += 1
        ps.dirty_bins["person"] = True
        refs = iss.find_skill_references(target_sid)
        self.assertTrue(any(prow.key in str(h) for h in refs.get("persons", [])), refs)

    def test_r2_p1_01_duplicate_groups_disk_baseline_dirty_save_all_reload_and_revert(self) -> None:
        with tempfile.TemporaryDirectory(prefix="fefw_r2_p1_01_") as td:
            mod_root = Path(td) / "mod"
            mod_gd = mod_root / "GameData"
            (mod_gd / "Dispos").mkdir(parents=True, exist_ok=True)

            # ---- Part 1: Item.bin/店 pre-existing duplicate groups on disk ----
            def _write_dup_shop_mod() -> tuple[int, int]:
                bf = gb.read_bin(ROOT / "GameData" / "Item.bin")
                stbl = bf.table("店")
                base_n = len(stbl.groups)
                tmpl = copy.deepcopy(stbl.groups[0].rows[0])
                for g_idx_val, ex_base in ((base_n, 9000), (base_n + 1, 9100)):
                    r0 = copy.deepcopy(tmpl)
                    r0.idx = 0
                    r0.excel_row = ex_base
                    r0.values["アイテム"] = "IID_木製の剣"
                    r1 = copy.deepcopy(tmpl)
                    r1.idx = 1
                    r1.excel_row = ex_base + 1
                    r1.values["アイテム"] = "IID_鉄の剣"
                    stbl.groups.append(gb.Group("DUP_SHOP", g_idx_val, 0, ex_base, 0, [r0, r1]))
                (mod_gd / "Item.bin").write_bytes(gb.write_bin(bf))
                return base_n, base_n + 1

            g0_idx, g1_idx = _write_dup_shop_mod()
            iss = ic.ItemConfigSession(ROOT, mod_root)
            mgr = _make_manager({"item_skill": iss}, ROOT, mod_root)
            bundle = mgs.GlobalSessionBundle(vanilla_root=ROOT, mod_data_root=mod_root, item_skill_session=iss)

            # 1a. Replace ONLY first duplicate group (group 0)
            snap = mrg.ensure_fresh_guard_snapshot(mgr)
            plan = mrr.build_batch_replace_plan(mgr, "IID_木製の剣", "IID_鉄の剣", "replace", snapshot=snap)
            dup_items = [it for it in plan.items if it.group == "DUP_SHOP"]
            self.assertEqual(len(dup_items), 2)
            sel0 = next(it.item_id for it in dup_items if it.group_idx == g0_idx)
            mrr.execute_batch_replace(mgr, plan, [sel0])
            self.assertTrue(iss._item_dirty)
            self.assertTrue(iss.has_unsaved_changes())
            saved = mgs.save_all_to_mod_dir(bundle)
            self.assertFalse(saved["no_changes"])
            self.assertEqual(saved["rel_paths"], ["GameData/Item.bin"])
            disk_bf = gb.read_bin(mod_gd / "Item.bin")
            disk_dups = [g for g in disk_bf.table("店").groups if g.name == "DUP_SHOP"]
            self.assertEqual(disk_dups[0].rows[0].values["アイテム"], "IID_鉄の剣")
            self.assertEqual(disk_dups[1].rows[0].values["アイテム"], "IID_木製の剣")
            iss_reloaded = ic.ItemConfigSession(ROOT, mod_root)
            self.assertFalse(iss_reloaded._item_dirty)
            r_dups = [g for g in iss_reloaded.cur_bf.table("店").groups if g.name == "DUP_SHOP"]
            self.assertEqual(r_dups[0].rows[0].values["アイテム"], "IID_鉄の剣")
            self.assertEqual(r_dups[1].rows[0].values["アイテム"], "IID_木製の剣")

            # 1b. Replace ONLY last duplicate group (group 1)
            mgr_r = _make_manager({"item_skill": iss_reloaded}, ROOT, mod_root)
            bundle_r = mgs.GlobalSessionBundle(vanilla_root=ROOT, mod_data_root=mod_root, item_skill_session=iss_reloaded)
            snap_r = mrg.ensure_fresh_guard_snapshot(mgr_r)
            plan_r = mrr.build_batch_replace_plan(mgr_r, "IID_木製の剣", "IID_鉄の剣", "replace", snapshot=snap_r)
            dup_r = [it for it in plan_r.items if it.group == "DUP_SHOP"]
            self.assertEqual(len(dup_r), 1)
            self.assertEqual(dup_r[0].group_idx, g1_idx)
            mrr.execute_batch_replace(mgr_r, plan_r, [dup_r[0].item_id])
            self.assertTrue(iss_reloaded._item_dirty)
            saved_r = mgs.save_all_to_mod_dir(bundle_r)
            self.assertEqual(saved_r["rel_paths"], ["GameData/Item.bin"])
            disk_bf2 = gb.read_bin(mod_gd / "Item.bin")
            disk_dups2 = [g for g in disk_bf2.table("店").groups if g.name == "DUP_SHOP"]
            self.assertEqual(disk_dups2[0].rows[0].values["アイテム"], "IID_鉄の剣")
            self.assertEqual(disk_dups2[1].rows[0].values["アイテム"], "IID_鉄の剣")

            # 1c. Modify group 0 then revert back to baseline -> dirty clears properly
            snap_rev = mrg.ensure_fresh_guard_snapshot(mgr_r)
            plan_rev1 = mrr.build_batch_replace_plan(mgr_r, "IID_鉄の剣", "IID_木製の剣", "replace", snapshot=snap_rev)
            it_rev1 = next(it for it in plan_rev1.items if it.group == "DUP_SHOP" and it.group_idx == g0_idx and it.row_idx == 0)
            mrr.execute_batch_replace(mgr_r, plan_rev1, [it_rev1.item_id])
            self.assertTrue(iss_reloaded._item_dirty)
            snap_rev2 = mrg.ensure_fresh_guard_snapshot(mgr_r)
            plan_rev2 = mrr.build_batch_replace_plan(mgr_r, "IID_木製の剣", "IID_鉄の剣", "replace", snapshot=snap_rev2)
            it_rev2 = next(it for it in plan_rev2.items if it.group == "DUP_SHOP" and it.group_idx == g0_idx and it.row_idx == 0)
            mrr.execute_batch_replace(mgr_r, plan_rev2, [it_rev2.item_id])
            self.assertFalse(iss_reloaded._item_dirty)
            self.assertFalse(iss_reloaded.has_unsaved_changes())

            # 1d. Clear (remove_row) ONLY group 0 row 0, then ONLY group 1 row 0
            g0_idx, g1_idx = _write_dup_shop_mod()
            iss_c = ic.ItemConfigSession(ROOT, mod_root)
            mgr_c = _make_manager({"item_skill": iss_c}, ROOT, mod_root)
            bundle_c = mgs.GlobalSessionBundle(vanilla_root=ROOT, mod_data_root=mod_root, item_skill_session=iss_c)
            snap_c0 = mrg.ensure_fresh_guard_snapshot(mgr_c)
            plan_c0 = mrr.build_batch_replace_plan(mgr_c, "IID_木製の剣", "", "clear", snapshot=snap_c0)
            c0_it = next(it for it in plan_c0.items if it.group == "DUP_SHOP" and it.group_idx == g0_idx and it.action_kind == "remove_row")
            mrr.execute_batch_replace(mgr_c, plan_c0, [c0_it.item_id])
            self.assertTrue(iss_c._item_dirty)
            self.assertTrue(iss_c.has_unsaved_changes())
            self.assertEqual(mgs.save_all_to_mod_dir(bundle_c)["rel_paths"], ["GameData/Item.bin"])
            d_c0 = [g for g in gb.read_bin(mod_gd / "Item.bin").table("店").groups if g.name == "DUP_SHOP"]
            self.assertEqual([(r.idx, r.values["アイテム"]) for r in d_c0[0].rows], [(0, "IID_鉄の剣")])
            self.assertEqual([(r.idx, r.values["アイテム"]) for r in d_c0[1].rows], [(0, "IID_木製の剣"), (1, "IID_鉄の剣")])
            iss_c_reload = ic.ItemConfigSession(ROOT, mod_root)
            mgr_c1 = _make_manager({"item_skill": iss_c_reload}, ROOT, mod_root)
            bundle_c1 = mgs.GlobalSessionBundle(vanilla_root=ROOT, mod_data_root=mod_root, item_skill_session=iss_c_reload)
            snap_c1 = mrg.ensure_fresh_guard_snapshot(mgr_c1)
            plan_c1 = mrr.build_batch_replace_plan(mgr_c1, "IID_木製の剣", "", "clear", snapshot=snap_c1)
            c1_it = next(it for it in plan_c1.items if it.group == "DUP_SHOP" and it.group_idx == g1_idx and it.action_kind == "remove_row")
            mrr.execute_batch_replace(mgr_c1, plan_c1, [c1_it.item_id])
            self.assertTrue(iss_c_reload._item_dirty)
            self.assertEqual(mgs.save_all_to_mod_dir(bundle_c1)["rel_paths"], ["GameData/Item.bin"])
            d_c1 = [g for g in gb.read_bin(mod_gd / "Item.bin").table("店").groups if g.name == "DUP_SHOP"]
            self.assertEqual([(r.idx, r.values["アイテム"]) for r in d_c1[0].rows], [(0, "IID_鉄の剣")])
            self.assertEqual([(r.idx, r.values["アイテム"]) for r in d_c1[1].rows], [(0, "IID_鉄の剣")])

            # ---- Part 2: Growth.bin/技能習得 (PersonConfigSession) ----
            skill_bf = gb.read_bin(ROOT / "GameData" / "Skill.bin")
            valid_sids = [r.key for r in skill_bf.table("スキル").rows if r.key and not mri._is_sentinel(r.key)]
            src_sid, tgt_sid = valid_sids[0], valid_sids[1]
            growth_bf = gb.read_bin(ROOT / "GameData" / "Growth.bin")
            ltbl = growth_bf.table("技能習得")
            l_base = len(ltbl.groups)
            l_tmpl = copy.deepcopy(next(g for g in ltbl.groups if g.rows).rows[0])
            l_tmpl.idx = 0
            l_tmpl.values["スキル"] = src_sid
            lr0 = copy.deepcopy(l_tmpl)
            lr0.excel_row = 9200
            lr1 = copy.deepcopy(l_tmpl)
            lr1.excel_row = 9201
            ltbl.groups.append(gb.Group("DUP_LEARN", l_base, 0, 9200, 0, [lr0]))
            ltbl.groups.append(gb.Group("DUP_LEARN", l_base + 1, 0, 9201, 0, [lr1]))
            (mod_gd / "Growth.bin").write_bytes(gb.write_bin(growth_bf))

            ps = pc.PersonConfigSession(ROOT, mod_root)
            mgr_p = _make_manager({"person": ps}, ROOT, mod_root)
            bundle_p = mgs.GlobalSessionBundle(vanilla_root=ROOT, mod_data_root=mod_root, person_session=ps)
            snap_p = mrg.ensure_fresh_guard_snapshot(mgr_p)
            plan_p = mrr.build_batch_replace_plan(mgr_p, src_sid, tgt_sid, "replace", snapshot=snap_p)
            p_dups = [it for it in plan_p.items if it.group == "DUP_LEARN"]
            self.assertEqual(len(p_dups), 2)
            p_sel0 = next(it.item_id for it in p_dups if it.group_idx == l_base)
            mrr.execute_batch_replace(mgr_p, plan_p, [p_sel0])
            self.assertTrue(ps.dirty_bins["growth"])
            self.assertTrue(ps.has_unsaved_changes())
            self.assertEqual(mgs.save_all_to_mod_dir(bundle_p)["rel_paths"], ["GameData/Growth.bin"])
            g_disk = [g for g in gb.read_bin(mod_gd / "Growth.bin").table("技能習得").groups if g.name == "DUP_LEARN"]
            self.assertEqual(g_disk[0].rows[0].values["スキル"], tgt_sid)
            self.assertEqual(g_disk[1].rows[0].values["スキル"], src_sid)
            ps_rel = pc.PersonConfigSession(ROOT, mod_root)
            self.assertFalse(ps_rel.dirty_bins["growth"])
            mgr_pr = _make_manager({"person": ps_rel}, ROOT, mod_root)
            snap_pr1 = mrg.ensure_fresh_guard_snapshot(mgr_pr)
            plan_pr1 = mrr.build_batch_replace_plan(mgr_pr, tgt_sid, src_sid, "replace", snapshot=snap_pr1)
            it_pr1 = next(it for it in plan_pr1.items if it.group == "DUP_LEARN" and it.group_idx == l_base)
            mrr.execute_batch_replace(mgr_pr, plan_pr1, [it_pr1.item_id])
            self.assertTrue(ps_rel.dirty_bins["growth"])
            snap_pr2 = mrg.ensure_fresh_guard_snapshot(mgr_pr)
            plan_pr2 = mrr.build_batch_replace_plan(mgr_pr, src_sid, tgt_sid, "replace", snapshot=snap_pr2)
            it_pr2 = next(it for it in plan_pr2.items if it.group == "DUP_LEARN" and it.group_idx == l_base)
            mrr.execute_batch_replace(mgr_pr, plan_pr2, [it_pr2.item_id])
            self.assertFalse(ps_rel.dirty_bins["growth"])

            # ---- Part 3: Dispos/SC00_00.bin/配置 (MapConfigSession) ----
            disp_rel = "Dispos/SC00_00.bin"
            disp_bf = gb.read_bin(ROOT / "GameData" / disp_rel)
            dtbl = disp_bf.table("配置")
            d_base = len(dtbl.groups)
            d_tmpl = copy.deepcopy(next(g for g in dtbl.groups if g.rows).rows[0])
            d_tmpl.idx = 0
            d_tmpl.values["アイテム１"] = "IID_木製の剣"
            dr0 = copy.deepcopy(d_tmpl)
            dr0.excel_row = 9300
            dr1 = copy.deepcopy(d_tmpl)
            dr1.excel_row = 9301
            dtbl.groups.append(gb.Group("DUP_DISPOS", d_base, 0, 9300, 0, [dr0]))
            dtbl.groups.append(gb.Group("DUP_DISPOS", d_base + 1, 0, 9301, 0, [dr1]))
            (mod_gd / disp_rel).write_bytes(gb.write_bin(disp_bf))

            ms = mc.MapConfigSession(ROOT, mod_root)
            ms._load_bin(disp_rel)
            mgr_m = _make_manager({"map": ms}, ROOT, mod_root)
            bundle_m = mgs.GlobalSessionBundle(vanilla_root=ROOT, mod_data_root=mod_root, map_session=ms)
            snap_m = mrg.ensure_fresh_guard_snapshot(mgr_m)
            plan_m = mrr.build_batch_replace_plan(mgr_m, "IID_木製の剣", "IID_鉄の剣", "replace", snapshot=snap_m)
            m_dups = [it for it in plan_m.items if it.file_rel == disp_rel and it.group == "DUP_DISPOS"]
            self.assertEqual(len(m_dups), 2)
            m_sel0 = next(it.item_id for it in m_dups if it.group_idx == d_base)
            mrr.execute_batch_replace(mgr_m, plan_m, [m_sel0])
            self.assertIn(disp_rel, ms._dirty_bins)
            self.assertTrue(ms.has_unsaved_changes())
            ms.reconcile_dirty_flags()
            self.assertIn(disp_rel, ms._dirty_bins)
            self.assertEqual(mgs.save_all_to_mod_dir(bundle_m)["rel_paths"], [f"GameData/{disp_rel}"])
            md_disk = [g for g in gb.read_bin(mod_gd / disp_rel).table("配置").groups if g.name == "DUP_DISPOS"]
            self.assertEqual(md_disk[0].rows[0].values["アイテム１"], "IID_鉄の剣")
            self.assertEqual(md_disk[1].rows[0].values["アイテム１"], "IID_木製の剣")
            ms_rel = mc.MapConfigSession(ROOT, mod_root)
            ms_rel._load_bin(disp_rel)
            self.assertNotIn(disp_rel, ms_rel._dirty_bins)
            mgr_mr = _make_manager({"map": ms_rel}, ROOT, mod_root)
            snap_mr1 = mrg.ensure_fresh_guard_snapshot(mgr_mr)
            plan_mr1 = mrr.build_batch_replace_plan(mgr_mr, "IID_鉄の剣", "IID_木製の剣", "replace", snapshot=snap_mr1)
            it_mr1 = next(it for it in plan_mr1.items if it.file_rel == disp_rel and it.group == "DUP_DISPOS" and it.group_idx == d_base)
            mrr.execute_batch_replace(mgr_mr, plan_mr1, [it_mr1.item_id])
            self.assertIn(disp_rel, ms_rel._dirty_bins)
            snap_mr2 = mrg.ensure_fresh_guard_snapshot(mgr_mr)
            plan_mr2 = mrr.build_batch_replace_plan(mgr_mr, "IID_木製の剣", "IID_鉄の剣", "replace", snapshot=snap_mr2)
            it_mr2 = next(it for it in plan_mr2.items if it.file_rel == disp_rel and it.group == "DUP_DISPOS" and it.group_idx == d_base)
            mrr.execute_batch_replace(mgr_mr, plan_mr2, [it_mr2.item_id])
            self.assertNotIn(disp_rel, ms_rel._dirty_bins)
            self.assertFalse(ms_rel.has_unsaved_changes())

    def test_r3_p1_01_vanilla_named_duplicate_group_export_masking_blocked_and_safe_cases(self) -> None:
        import mod_viewer as mv

        with tempfile.TemporaryDirectory(prefix="fefw_r3_p1_01_") as td:
            mod_root = Path(td) / "mod"
            mod_gd = mod_root / "GameData"
            mod_gd.mkdir(parents=True, exist_ok=True)
            out_dir = Path(td) / "export_out"

            # Case A: Duplicate ヴァンダル商会 BEFORE vanilla ヴァンダル商会 -> batch replace MUST block atomically
            item_bf = gb.read_bin(ROOT / "GameData" / "Item.bin")
            stbl = item_bf.table("店")
            v_idx, v_grp = next((i, g) for i, g in enumerate(stbl.groups) if g.name == "ヴァンダル商会")
            src_iid = str(v_grp.rows[0].values["アイテム"])
            tgt_iid = next(
                r.key for r in item_bf.table("アイテム").rows
                if r.key and r.key != src_iid and r.key.startswith("IID_") and not mri._is_sentinel(r.key)
            )
            dup_grp = copy.deepcopy(v_grp)
            dup_grp.excel_row = 9500
            for ri, r in enumerate(dup_grp.rows):
                r.idx = ri
                r.excel_row = 9500 + ri
            stbl.groups.insert(v_idx, dup_grp)
            (mod_gd / "Item.bin").write_bytes(gb.write_bin(item_bf))

            iss = ic.ItemConfigSession(ROOT, mod_root)
            mgr = _make_manager({"item_skill": iss}, ROOT, mod_root)
            snap = mrg.ensure_fresh_guard_snapshot(mgr)
            plan = mrr.build_batch_replace_plan(mgr, src_iid, tgt_iid, "replace", snapshot=snap)
            first_it = next(
                it for it in plan.items
                if it.table == "店" and it.group == "ヴァンダル商会" and it.group_idx == v_idx and it.row_idx == 0
            )
            before_val = iss.cur_bf.table("店").groups[v_idx].rows[0].values["アイテム"]
            with self.assertRaises(mrr.BatchReplaceError) as ctx:
                mrr.execute_batch_replace(mgr, plan, [first_it.item_id])
            msg = str(ctx.exception)
            self.assertIn("原版", msg)
            self.assertIn("统一导出", msg)
            self.assertIn("重复分组", msg)
            # Atomic: real session untouched
            self.assertEqual(iss.cur_bf.table("店").groups[v_idx].rows[0].values["アイテム"], before_val)
            self.assertFalse(iss._item_dirty)

            # Case B: Direct masked state -> find_export_masked_duplicate_bins + _on_export_unified_romfs block; Save All works
            iss.cur_bf.table("店").groups[v_idx].rows[0].values["アイテム"] = tgt_iid
            iss._item_dirty = True
            bundle = mgs.GlobalSessionBundle(vanilla_root=ROOT, mod_data_root=mod_root, item_skill_session=iss)
            self.assertEqual(mrr.find_export_masked_duplicate_bins(bundle), ["GameData/Item.bin"])
            dummy_app = object.__new__(mv.ModViewerApp)
            dummy_app._build_global_session_bundle = lambda: bundle
            dummy_app._check_unapplied_drafts = lambda: ([], [])
            with (
                patch.object(mgs, "detect_g0_unsupported", return_value=(False, "")),
                patch.object(mgs, "export_unified_romfs") as exp_mock,
                patch.object(mv.messagebox, "showerror", return_value="ok") as err_mock,
            ):
                self.assertFalse(mv.ModViewerApp._on_export_unified_romfs(dummy_app, target_dir=out_dir))
            err_mock.assert_called_once()
            self.assertIn("GameData/Item.bin", err_mock.call_args[0][1])
            exp_mock.assert_not_called()
            saved = mgs.save_all_to_mod_dir(bundle)
            self.assertEqual(saved["rel_paths"], ["GameData/Item.bin"])
            disk_v = [g for g in gb.read_bin(mod_gd / "Item.bin").table("店").groups if g.name == "ヴァンダル商会"]
            self.assertEqual(disk_v[0].rows[0].values["アイテム"], tgt_iid)
            self.assertEqual(disk_v[1].rows[0].values["アイテム"], src_iid)

            # Case C: Safe non-masked duplicate cases (LAST vanilla-named group edited, and non-vanilla DUP_SHOP)
            iss2 = ic.ItemConfigSession(ROOT, mod_root)
            mgr2 = _make_manager({"item_skill": iss2}, ROOT, mod_root)
            bundle2 = mgs.GlobalSessionBundle(vanilla_root=ROOT, mod_data_root=mod_root, item_skill_session=iss2)
            snap2 = mrg.ensure_fresh_guard_snapshot(mgr2)
            plan2 = mrr.build_batch_replace_plan(mgr2, src_iid, tgt_iid, "replace", snapshot=snap2)
            last_it = next(
                it for it in plan2.items
                if it.table == "店" and it.group == "ヴァンダル商会" and it.group_idx == v_idx + 1 and it.row_idx == 0
            )
            mrr.execute_batch_replace(mgr2, plan2, [last_it.item_id])
            self.assertEqual(mrr.find_export_masked_duplicate_bins(bundle2), [])
            exp2 = mgs.export_unified_romfs(bundle2, out_dir / "safe_last")
            self.assertIn("GameData/Item.bin", exp2["rel_paths"])
            self.assertNotIn("GameData/Item.bin", exp2["reverted_paths"])
            exp_v = [g for g in gb.read_bin(Path(exp2["target"]) / "GameData" / "Item.bin").table("店").groups if g.name == "ヴァンダル商会"]
            self.assertEqual(exp_v[0].rows[0].values["アイテム"], tgt_iid)
            self.assertEqual(exp_v[1].rows[0].values["アイテム"], tgt_iid)

            # Also verify non-vanilla DUP_SHOP group 0 edit succeeds in both Save All & Unified Export
            bf_dup = gb.read_bin(ROOT / "GameData" / "Item.bin")
            st_d = bf_dup.table("店")
            dbase = len(st_d.groups)
            tmpl = copy.deepcopy(st_d.groups[0].rows[0])
            dr0 = copy.deepcopy(tmpl); dr0.idx = 0; dr0.excel_row = 9600; dr0.values["アイテム"] = "IID_木製の剣"
            dr1 = copy.deepcopy(tmpl); dr1.idx = 0; dr1.excel_row = 9601; dr1.values["アイテム"] = "IID_木製の剣"
            st_d.groups.extend([gb.Group("DUP_SHOP", dbase, 0, 9600, 0, [dr0]), gb.Group("DUP_SHOP", dbase + 1, 0, 9601, 0, [dr1])])
            (mod_gd / "Item.bin").write_bytes(gb.write_bin(bf_dup))
            iss3 = ic.ItemConfigSession(ROOT, mod_root)
            mgr3 = _make_manager({"item_skill": iss3}, ROOT, mod_root)
            bundle3 = mgs.GlobalSessionBundle(vanilla_root=ROOT, mod_data_root=mod_root, item_skill_session=iss3)
            snap3 = mrg.ensure_fresh_guard_snapshot(mgr3)
            plan3 = mrr.build_batch_replace_plan(mgr3, "IID_木製の剣", "IID_鉄の剣", "replace", snapshot=snap3)
            d0_it = next(it for it in plan3.items if it.group == "DUP_SHOP" and it.group_idx == dbase)
            mrr.execute_batch_replace(mgr3, plan3, [d0_it.item_id])
            self.assertEqual(mrr.find_export_masked_duplicate_bins(bundle3), [])
            exp3 = mgs.export_unified_romfs(bundle3, out_dir / "safe_dup")
            self.assertIn("GameData/Item.bin", exp3["rel_paths"])
            self.assertNotIn("GameData/Item.bin", exp3["reverted_paths"])
            self.assertEqual(mgs.save_all_to_mod_dir(bundle3)["rel_paths"], ["GameData/Item.bin"])
            e_dups = [g for g in gb.read_bin(Path(exp3["target"]) / "GameData" / "Item.bin").table("店").groups if g.name == "DUP_SHOP"]
            self.assertEqual(e_dups[0].rows[0].values["アイテム"], "IID_鉄の剣")
            self.assertEqual(e_dups[1].rows[0].values["アイテム"], "IID_木製の剣")

    def test_r3_p1_02_map_editor_duplicate_group_readonly_blocks_wrong_unit_edit(self) -> None:
        import map_config_ui as mcu

        class _Var:
            def __init__(self, v: str = "") -> None:
                self.v = v
            def get(self) -> str:
                return self.v
            def set(self, v: str) -> None:
                self.v = v

        class _Lbl:
            def __init__(self) -> None:
                self.text = ""
            def configure(self, **kw: Any) -> None:
                if "text" in kw:
                    self.text = str(kw["text"])

        class _Tree:
            def __init__(self) -> None:
                self.sel: tuple[str, ...] = ()
            def selection(self) -> tuple[str, ...]:
                return self.sel

        with tempfile.TemporaryDirectory(prefix="fefw_r3_p1_02_") as td:
            mod_root = Path(td) / "mod"
            mod_gd = mod_root / "GameData" / "Dispos"
            mod_gd.mkdir(parents=True, exist_ok=True)
            disp_bf = gb.read_bin(ROOT / "GameData" / "Dispos" / "SC00_00.bin")
            dtbl = disp_bf.table("配置")
            norm_gi, norm_grp = next((i, g) for i, g in enumerate(dtbl.groups) if g.rows)
            norm_orig_lv = norm_grp.rows[0].values["レベル"]
            tmpl = copy.deepcopy(norm_grp.rows[0])
            r0 = copy.deepcopy(tmpl); r0.idx = 0; r0.excel_row = 9700; r0.values["レベル"] = 3
            r1 = copy.deepcopy(tmpl); r1.idx = 0; r1.excel_row = 9710; r1.values["レベル"] = 6
            g_base = len(dtbl.groups)
            dtbl.groups.extend([
                gb.Group("DUP_DISPOS", g_base, 0, 9700, 0, [r0]),
                gb.Group("DUP_DISPOS", g_base + 1, 0, 9710, 0, [r1]),
            ])
            (mod_gd / "SC00_00.bin").write_bytes(gb.write_bin(disp_bf))

            ms = mc.MapConfigSession(ROOT, mod_root)
            st = next(s for s in ms.stages() if s.dispos_name == "SC00_00")
            cur_bf = ms._load_bin("Dispos/SC00_00.bin")
            ed = object.__new__(mcu.MapConfigEditorFrame)
            ed.session = ms
            ed._cur_stage = st
            ed._cur_unit = None
            ed._cur_person = None
            ed._readonly_dup_unit_info = None
            ed._unit_form_snapshot = None
            ed._person_form_snapshot = None
            ed.unit_tree = _Tree()
            n_uid = f"U:{norm_grp.name}:0"
            u0_uid = f"U:DUP_DISPOS#{g_base}:0"
            u1_uid = f"U:DUP_DISPOS#{g_base + 1}:0"
            ed._dup_unit_iids = {u0_uid, u1_uid}
            ed._unit_rows = {
                n_uid: (norm_grp.name, 0, cur_bf.table("配置").groups[norm_gi].rows[0]),
                u0_uid: ("DUP_DISPOS", 0, cur_bf.table("配置").groups[g_base].rows[0]),
                u1_uid: ("DUP_DISPOS", 0, cur_bf.table("配置").groups[g_base + 1].rows[0]),
            }
            ed.u_title = _Lbl()
            ed.p_title = _Lbl()
            ed.u_vars = {k: _Var() for k in ("lv", "army", "diff", "x", "z", "ax", "az", "legion", "ride")}
            ed.item_vars = [(_Var(), _Lbl(), _Var()) for _ in mc.ITEM_SLOTS]
            ed.p_job_var = _Var()
            ed.p_rel_g = _Var()
            ed.p_fix_g = _Var()
            ed.p_stat_vars = {(sk, suf): _Var() for sk, _ in mc.STAT_FIELDS for suf, _ in mc.DIFF_GROUPS}
            ed.p_drops_var = _Var()
            ed.p_skills_var = _Var()
            ed._refresh_job_ride_labels = lambda: None
            ed._refresh_map_canvas = lambda: None
            ed._snapshot_unit_form = lambda: ("snap",)
            ed._snapshot_person_form = lambda: ("psnap",)
            ed._refresh_stage_units = lambda **_kw: None
            ed._update_dirty_lbl = lambda: None
            ed._set_status = lambda _s: None
            ed._notify_data_changed = lambda: None

            # Select normal unit first -> editable
            ed.unit_tree.sel = (n_uid,)
            mcu.MapConfigEditorFrame._on_unit_select(ed)
            self.assertIsNotNone(ed._cur_unit)
            self.assertIsNone(ed._readonly_dup_unit_info)

            # Select duplicate group 0 -> clears _cur_unit & snapshots, enters read-only
            ed.unit_tree.sel = (u0_uid,)
            mcu.MapConfigEditorFrame._on_unit_select(ed)
            self.assertIsNone(ed._cur_unit)
            self.assertIsNone(ed._cur_person)
            self.assertIsNone(ed._unit_form_snapshot)
            self.assertEqual(ed.u_vars["lv"].get(), "3")
            self.assertEqual(ed._readonly_dup_unit_info[2], u0_uid)

            # Select duplicate group 1 -> updates read-only preview to group 1
            ed.unit_tree.sel = (u1_uid,)
            mcu.MapConfigEditorFrame._on_unit_select(ed)
            self.assertIsNone(ed._cur_unit)
            self.assertEqual(ed.u_vars["lv"].get(), "6")
            self.assertEqual(ed._readonly_dup_unit_info[2], u1_uid)

            # Attempt _apply_unit_edit and _apply_person_edit -> both blocked with warning
            ed.u_vars["lv"].set("9")
            with patch.object(mcu.messagebox, "showwarning", return_value="ok") as wm:
                self.assertFalse(mcu.MapConfigEditorFrame._apply_unit_edit(ed))
            wm.assert_called_once()
            self.assertIn("只读", wm.call_args[0][1])
            with patch.object(mcu.messagebox, "showwarning", return_value="ok") as pwm:
                self.assertFalse(mcu.MapConfigEditorFrame._apply_person_edit(ed))
            pwm.assert_called_once()

            self.assertEqual(cur_bf.table("配置").groups[g_base].rows[0].values["レベル"], 3)
            self.assertEqual(cur_bf.table("配置").groups[g_base + 1].rows[0].values["レベル"], 6)
            self.assertEqual(cur_bf.table("配置").groups[norm_gi].rows[0].values["レベル"], norm_orig_lv)

    def test_r3_p2_01_shop_and_lottery_duplicate_group_readonly_blocks_add_edit_remove(self) -> None:
        import item_config_ui as icu

        class _Var:
            def __init__(self, v: str = "") -> None:
                self.v = v
            def get(self) -> str:
                return self.v
            def set(self, v: str) -> None:
                self.v = v

        class _Lbl:
            def __init__(self) -> None:
                self.text = ""
            def configure(self, **kw: Any) -> None:
                if "text" in kw:
                    self.text = str(kw["text"])

        class _Tree:
            def __init__(self, sel: tuple[str, ...] = ()) -> None:
                self.sel = sel
            def selection(self) -> tuple[str, ...]:
                return self.sel
            def get_children(self) -> tuple[str, ...]:
                return ()
            def delete(self, *_a: Any) -> None:
                pass
            def insert(self, *_a: Any, **_kw: Any) -> None:
                pass

        with tempfile.TemporaryDirectory(prefix="fefw_r3_p2_01_") as td:
            mod_root = Path(td) / "mod"
            mod_gd = mod_root / "GameData"
            mod_gd.mkdir(parents=True, exist_ok=True)
            bf = gb.read_bin(ROOT / "GameData" / "Item.bin")
            stbl = bf.table("店")
            s_base = len(stbl.groups)
            s_tmpl = copy.deepcopy(next(g for g in stbl.groups if g.rows).rows[0])
            sr0 = copy.deepcopy(s_tmpl); sr0.idx = 0; sr0.excel_row = 9800; sr0.values["アイテム"] = "IID_木製の剣"
            sr1 = copy.deepcopy(s_tmpl); sr1.idx = 0; sr1.excel_row = 9801; sr1.values["アイテム"] = "IID_鉄の剣"
            stbl.groups.extend([gb.Group("DUP_SHOP", s_base, 0, 9800, 0, [sr0]), gb.Group("DUP_SHOP", s_base + 1, 0, 9801, 0, [sr1])])
            ltbl = bf.table("抽選")
            l_base = len(ltbl.groups)
            l_tmpl = copy.deepcopy(next(g for g in ltbl.groups if g.rows).rows[0])
            lr0 = copy.deepcopy(l_tmpl); lr0.idx = 0; lr0.excel_row = 9810; lr0.values["アイテム"] = "IID_木製の剣"
            lr1 = copy.deepcopy(l_tmpl); lr1.idx = 0; lr1.excel_row = 9811; lr1.values["アイテム"] = "IID_鉄の剣"
            ltbl.groups.extend([gb.Group("DUP_LOT", l_base, 0, 9810, 0, [lr0]), gb.Group("DUP_LOT", l_base + 1, 0, 9811, 0, [lr1])])
            (mod_gd / "Item.bin").write_bytes(gb.write_bin(bf))

            iss = ic.ItemConfigSession(ROOT, mod_root)
            ed = object.__new__(icu.ItemConfigEditorFrame)
            ed.session = iss
            s_iid = f"DUP_SHOP#{s_base + 1}"
            l_iid = f"DUP_LOT#{l_base + 1}"
            ed._shop_grp_iid_to_idx = {f"DUP_SHOP#{s_base}": s_base, s_iid: s_base + 1}
            ed._lot_grp_iid_to_idx = {f"DUP_LOT#{l_base}": l_base, l_iid: l_base + 1}
            ed._dup_shop_group_iids = {f"DUP_SHOP#{s_base}", s_iid}
            ed._dup_lot_group_iids = {f"DUP_LOT#{l_base}", l_iid}
            ed._cur_shop_group = s_iid
            ed._cur_shop_idx = None
            ed._cur_lot_group = l_iid
            ed._cur_lot_idx = None
            ed._shop_form_snapshot = ("stale",)
            ed._lottery_form_snapshot = ("stale",)
            ed.shop_item_tree = _Tree(("S:0",))
            ed.lot_item_tree = _Tree(("L:0",))
            ed.shop_grp_lbl = _Lbl()
            ed.lot_grp_lbl = _Lbl()
            ed.s_title = _Lbl(); ed.s_item_lbl = _Lbl()
            ed.l_title = _Lbl(); ed.l_item_lbl = _Lbl()
            ed.s_vars = {"アイテム": _Var(), "値段": _Var(), "在庫数": _Var()}
            ed.l_vars = {"アイテム": _Var(), "比重": _Var(), "条件": _Var()}
            ed._snapshot_shop_form = lambda: ("snap",)
            ed._snapshot_lottery_form = lambda: ("lsnap",)

            # Read-only select resolves exact group 1 and clears snapshots
            icu.ItemConfigEditorFrame._on_shop_item_select(ed, force=True)
            self.assertEqual(ed.s_vars["アイテム"].get(), "IID_鉄の剣")
            self.assertIn("同名只读", ed.s_title.text)
            self.assertIsNone(ed._shop_form_snapshot)
            icu.ItemConfigEditorFrame._on_lottery_item_select(ed, force=True)
            self.assertEqual(ed.l_vars["アイテム"].get(), "IID_鉄の剣")
            self.assertIn("同名只读", ed.l_title.text)
            self.assertIsNone(ed._lottery_form_snapshot)

            # All 6 mutating handlers are blocked with warning & never call session mutators
            with (
                patch.object(iss, "update_shop_row") as u_s,
                patch.object(iss, "add_shop_row") as a_s,
                patch.object(iss, "remove_shop_row") as r_s,
                patch.object(iss, "update_lottery_row") as u_l,
                patch.object(iss, "add_lottery_row") as a_l,
                patch.object(iss, "remove_lottery_row") as r_l,
                patch.object(icu.messagebox, "showwarning", return_value="ok") as wm,
            ):
                self.assertFalse(icu.ItemConfigEditorFrame._apply_shop_edit(ed))
                self.assertIsNone(icu.ItemConfigEditorFrame._add_shop_item(ed))
                self.assertIsNone(icu.ItemConfigEditorFrame._remove_shop_item(ed))
                self.assertFalse(icu.ItemConfigEditorFrame._apply_lottery_edit(ed))
                self.assertIsNone(icu.ItemConfigEditorFrame._add_lottery_item(ed))
                self.assertIsNone(icu.ItemConfigEditorFrame._remove_lottery_item(ed))
            self.assertEqual(wm.call_count, 6)
            for m in (u_s, a_s, r_s, u_l, a_l, r_l):
                m.assert_not_called()

            # Unique normal group still reports non-duplicate
            ed._cur_shop_group = iss.shops_table().groups[0].name
            self.assertFalse(icu.ItemConfigEditorFrame._is_cur_shop_group_dup(ed))
            ed._cur_lot_group = iss.lottery_table().groups[0].name
            self.assertFalse(icu.ItemConfigEditorFrame._is_cur_lot_group_dup(ed))

    def test_r4_p2_01_shop_and_lottery_search_filter_preserves_duplicate_readonly_guard(self) -> None:
        import item_config_ui as icu

        class _Var:
            def __init__(self, v: str = "") -> None:
                self.v = v
            def get(self) -> str:
                return self.v
            def set(self, v: str) -> None:
                self.v = v

        class _Tree:
            def __init__(self) -> None:
                self.rows: list[str] = []
            def get_children(self) -> tuple[str, ...]:
                return tuple(self.rows)
            def delete(self, *_a: Any) -> None:
                self.rows.clear()
            def insert(self, _p: Any, _idx: Any, iid: str = "", **_kw: Any) -> None:
                self.rows.append(iid)

        with tempfile.TemporaryDirectory(prefix="fefw_r4_p2_01_") as td:
            mod_root = Path(td) / "mod"
            mod_gd = mod_root / "GameData"
            mod_gd.mkdir(parents=True, exist_ok=True)
            bf = gb.read_bin(ROOT / "GameData" / "Item.bin")
            stbl = bf.table("店")
            s_base = len(stbl.groups)
            s_tmpl = copy.deepcopy(next(g for g in stbl.groups if g.rows).rows[0])
            sr0 = copy.deepcopy(s_tmpl); sr0.idx = 0; sr0.excel_row = 9900
            sr1 = copy.deepcopy(s_tmpl); sr1.idx = 0; sr1.excel_row = 9901
            stbl.groups.extend([gb.Group("DUP_SHOP", s_base, 0, 9900, 0, [sr0]), gb.Group("DUP_SHOP", s_base + 1, 0, 9901, 0, [sr1])])
            ltbl = bf.table("抽選")
            l_base = len(ltbl.groups)
            l_tmpl = copy.deepcopy(next(g for g in ltbl.groups if g.rows).rows[0])
            lr0 = copy.deepcopy(l_tmpl); lr0.idx = 0; lr0.excel_row = 9910
            lr1 = copy.deepcopy(l_tmpl); lr1.idx = 0; lr1.excel_row = 9911
            ltbl.groups.extend([gb.Group("DUP_LOT", l_base, 0, 9910, 0, [lr0]), gb.Group("DUP_LOT", l_base + 1, 0, 9911, 0, [lr1])])
            (mod_gd / "Item.bin").write_bytes(gb.write_bin(bf))

            iss = ic.ItemConfigSession(ROOT, mod_root)
            ed = object.__new__(icu.ItemConfigEditorFrame)
            ed.session = iss
            ed._shop_q = _Var("")
            ed._lot_q = _Var("")
            ed.shop_grp_tree = _Tree()
            ed.lot_grp_tree = _Tree()
            ed._shop_grp_iid_to_idx = {}
            ed._lot_grp_iid_to_idx = {}
            ed._dup_shop_group_iids = set()
            ed._dup_lot_group_iids = set()

            s_dup_iid = f"DUP_SHOP#{s_base + 1}"
            l_dup_iid = f"DUP_LOT#{l_base + 1}"
            normal_shop = iss.shops_table().groups[0].name
            normal_lot = iss.lottery_table().groups[0].name

            # 1. Empty filter: duplicate groups visible and flagged readonly
            icu.ItemConfigEditorFrame._refresh_shop_groups(ed)
            icu.ItemConfigEditorFrame._refresh_lottery_groups(ed)
            self.assertIn(s_dup_iid, ed.shop_grp_tree.rows)
            self.assertIn(l_dup_iid, ed.lot_grp_tree.rows)
            ed._cur_shop_group = s_dup_iid
            ed._cur_shop_idx = 0
            ed._cur_lot_group = l_dup_iid
            ed._cur_lot_idx = 0
            self.assertTrue(icu.ItemConfigEditorFrame._is_cur_shop_group_dup(ed))
            self.assertTrue(icu.ItemConfigEditorFrame._is_cur_lot_group_dup(ed))

            # 2. Non-matching search hides groups from tree, MUST preserve readonly flags & block all 6 writes before Picker/session
            ed._shop_q.set("__NO_MATCH_R4__")
            ed._lot_q.set("__NO_MATCH_R4__")
            icu.ItemConfigEditorFrame._refresh_shop_groups(ed)
            icu.ItemConfigEditorFrame._refresh_lottery_groups(ed)
            self.assertEqual(ed.shop_grp_tree.rows, [])
            self.assertEqual(ed.lot_grp_tree.rows, [])
            self.assertTrue(icu.ItemConfigEditorFrame._is_cur_shop_group_dup(ed))
            self.assertTrue(icu.ItemConfigEditorFrame._is_cur_lot_group_dup(ed))
            with (
                patch.object(icu, "ItemPickerDialog") as picker_mock,
                patch.object(iss, "update_shop_row") as u_s,
                patch.object(iss, "add_shop_row") as a_s,
                patch.object(iss, "remove_shop_row") as r_s,
                patch.object(iss, "update_lottery_row") as u_l,
                patch.object(iss, "add_lottery_row") as a_l,
                patch.object(iss, "remove_lottery_row") as r_l,
                patch.object(icu.messagebox, "showwarning", return_value="ok") as wm,
            ):
                self.assertFalse(icu.ItemConfigEditorFrame._apply_shop_edit(ed))
                self.assertIsNone(icu.ItemConfigEditorFrame._add_shop_item(ed))
                self.assertIsNone(icu.ItemConfigEditorFrame._remove_shop_item(ed))
                self.assertFalse(icu.ItemConfigEditorFrame._apply_lottery_edit(ed))
                self.assertIsNone(icu.ItemConfigEditorFrame._add_lottery_item(ed))
                self.assertIsNone(icu.ItemConfigEditorFrame._remove_lottery_item(ed))
            self.assertEqual(wm.call_count, 6)
            picker_mock.assert_not_called()
            for m in (u_s, a_s, r_s, u_l, a_l, r_l):
                m.assert_not_called()

            # 3. Clearing search restores visibility and preserves readonly flags
            ed._shop_q.set("")
            ed._lot_q.set("")
            icu.ItemConfigEditorFrame._refresh_shop_groups(ed)
            icu.ItemConfigEditorFrame._refresh_lottery_groups(ed)
            self.assertIn(s_dup_iid, ed.shop_grp_tree.rows)
            self.assertIn(l_dup_iid, ed.lot_grp_tree.rows)
            self.assertTrue(icu.ItemConfigEditorFrame._is_cur_shop_group_dup(ed))
            self.assertTrue(icu.ItemConfigEditorFrame._is_cur_lot_group_dup(ed))

            # 4. Unresolvable selection fails closed and blocks all 6 writes
            ed._cur_shop_group = "MISSING_SHOP#999"
            ed._cur_lot_group = "MISSING_LOT#999"
            self.assertTrue(icu.ItemConfigEditorFrame._is_cur_shop_group_dup(ed))
            self.assertTrue(icu.ItemConfigEditorFrame._is_cur_lot_group_dup(ed))
            with (
                patch.object(icu, "ItemPickerDialog") as picker_mock2,
                patch.object(icu.messagebox, "showwarning", return_value="ok") as wm2,
            ):
                self.assertFalse(icu.ItemConfigEditorFrame._apply_shop_edit(ed))
                self.assertIsNone(icu.ItemConfigEditorFrame._add_shop_item(ed))
                self.assertIsNone(icu.ItemConfigEditorFrame._remove_shop_item(ed))
                self.assertFalse(icu.ItemConfigEditorFrame._apply_lottery_edit(ed))
                self.assertIsNone(icu.ItemConfigEditorFrame._add_lottery_item(ed))
                self.assertIsNone(icu.ItemConfigEditorFrame._remove_lottery_item(ed))
            self.assertEqual(wm2.call_count, 6)
            picker_mock2.assert_not_called()

            # 5. Unique normal groups remain editable before, during (hidden), and after search filtering
            ed._cur_shop_group = normal_shop
            ed._cur_lot_group = normal_lot
            self.assertFalse(icu.ItemConfigEditorFrame._is_cur_shop_group_dup(ed))
            self.assertFalse(icu.ItemConfigEditorFrame._is_cur_lot_group_dup(ed))
            ed._shop_q.set("__NO_MATCH_R4__")
            ed._lot_q.set("__NO_MATCH_R4__")
            icu.ItemConfigEditorFrame._refresh_shop_groups(ed)
            icu.ItemConfigEditorFrame._refresh_lottery_groups(ed)
            self.assertFalse(icu.ItemConfigEditorFrame._is_cur_shop_group_dup(ed))
            self.assertFalse(icu.ItemConfigEditorFrame._is_cur_lot_group_dup(ed))
            ed._shop_q.set("")
            ed._lot_q.set("")
            icu.ItemConfigEditorFrame._refresh_shop_groups(ed)
            icu.ItemConfigEditorFrame._refresh_lottery_groups(ed)
            self.assertFalse(icu.ItemConfigEditorFrame._is_cur_shop_group_dup(ed))
            self.assertFalse(icu.ItemConfigEditorFrame._is_cur_lot_group_dup(ed))


@unittest.skipUnless(_has_local_gamedata(), "requires local GameData/")
class TestGroup6RealTkSmoke(unittest.TestCase):
    """Group 6: Real Tk smoke covering dual entries, BatchReplaceDialog, and G0/draft gates."""

    def test_real_tk_batch_replace_smoke(self) -> None:
        probe = subprocess.run(
            [sys.executable, "-c", "import tkinter as t; t.Tk().destroy()"],
            capture_output=True,
            timeout=15,
        )
        if probe.returncode:
            self.skipTest(f"Tk display unavailable (probe exit {probe.returncode})")

        import mod_ref_ui as ui
        import mod_viewer as mv

        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            for mod in (ui.messagebox, mv.messagebox):
                for fn in ("showinfo", "showerror", "showwarning", "askyesno", "askyesnocancel", "askokcancel"):
                    stack.enter_context(patch.object(mod, fn, side_effect=AssertionError(f"unexpected {fn}")))

            mod_root = Path(tmp) / "romfs"
            mod_gd = mod_root / "GameData"
            mod_gd.mkdir(parents=True)
            # Inject a corrupt read-only file to verify warning banner & completion warning in real Tk
            (mod_gd / "Subquest.bin").write_bytes(b"CORRUPT_RO_TK")

            app = mv.ModViewerApp(vanilla_dir=ROOT, mod_dir=mod_root, initial_mode="ref_query")
            stack.callback(app.destroy)
            app.update_idletasks()

            snap = app.ensure_fresh_guard_snapshot()
            app._ref_query_frame.apply_snapshot(snap)
            app._ref_query_frame.focus_entity("IID_木製の剣")
            app.update_idletasks()
            self.assertFalse(app._ref_query_frame._batch_replace_btn.instate(["disabled"]))

            # Test BatchReplaceDialog: warning label, replace->clear toggle, group toggle, remove_row subsumption, manual jump
            dlg = ui.BatchReplaceDialog(
                app, app.get_ref_index_manager(), "IID_木製の剣", snapshot=snap, initial_mode="replace"
            )
            stack.callback(lambda: dlg.destroy() if dlg.winfo_exists() else None)
            self.assertIn("Subquest.bin", dlg._warn_lbl.cget("text"))
            self.assertIn("可能不完整", dlg._warn_lbl.cget("text"))
            dlg._target_search_var.set("鉄の剣")
            dlg.update_idletasks()
            self.assertTrue(dlg.select_target_id("IID_鉄の剣"))
            self.assertEqual(len(dlg.plan.items), 45)
            self.assertEqual(len(dlg.plan.blocked_or_manual), 26)
            # Group checkbox toggle off/on
            first_group_iid = next(k for k in dlg._node_to_item_ids if k.startswith("G:"))
            dlg.toggle_node(first_group_iid)
            self.assertLess(len(dlg._selected_ids), 45)
            dlg.toggle_node(first_group_iid)
            self.assertEqual(len(dlg._selected_ids), 45)
            # Manual item double-click / Return jump
            first_manual_iid = dlg.manual_tree.get_children()[0]
            dlg.manual_tree.focus(first_manual_iid)
            dlg._on_manual_jump(type("E", (), {"keysym": "Return", "y": 0})())
            self.assertEqual(dlg.result.action, "jump")
            self.assertIsNotNone(dlg.result.jump_target)

            # Same-row remove_row subsumption linkage in clear mode
            app._ensure_shared_item_skill_session()
            s_grp = app._shared_item_skill_session.cur_bf.table("店").groups[0]
            r_sub = copy.deepcopy(s_grp.rows[0])
            r_sub.idx = len(s_grp.rows)
            r_sub.values["アイテム"] = "IID_木製の剣"
            r_sub.values["交換対象"] = ["IID_木製の剣"]
            r_sub.values["交換個数"] = [2]
            s_grp.rows.append(r_sub)
            app._shared_item_skill_session._item_dirty = True
            snap_sub = app.ensure_fresh_guard_snapshot()
            dlg_sub = ui.BatchReplaceDialog(
                app, app.get_ref_index_manager(), "IID_木製の剣", snapshot=snap_sub, initial_mode="clear"
            )
            stack.callback(lambda: dlg_sub.destroy() if dlg_sub.winfo_exists() else None)
            rm_it = next(
                it for it in dlg_sub.plan.items
                if it.table == "店" and it.action_kind == "remove_row" and it.row_idx == len(s_grp.rows) - 1
            )
            ex_it = next(
                it for it in dlg_sub.plan.items
                if it.subsumed_by_item_id == rm_it.item_id
            )
            ex_tree_iid = dlg_sub._item_id_to_iid[ex_it.item_id]
            self.assertIn("⊘", dlg_sub.auto_tree.item(ex_tree_iid, "text"))
            # Unchecking remove_row re-enables independent field item
            dlg_sub.toggle_node(dlg_sub._item_id_to_iid[rm_it.item_id])
            self.assertNotIn("⊘", dlg_sub.auto_tree.item(ex_tree_iid, "text"))
            dlg_sub.destroy()

            # Remove temporary shop row before continuing entry tests
            s_grp.rows.pop()
            for ri, rr in enumerate(s_grp.rows):
                rr.idx = ri
            app._shared_item_skill_session._item_dirty = False
            snap = app.ensure_fresh_guard_snapshot()

            # Entry 2: DeleteDependencyDialog -> _decision -> open_batch_replace_dialog(from_delete=True)
            app._select_mode("item_edit")
            rep = mrg.check_delete_dependencies(snap, "IID_木製の剣")
            def drive_delete_dlg(d: ui.DeleteDependencyDialog) -> ui.GuardDecision:
                self.assertIsNotNone(d.batch_replace_btn)
                d.batch_replace_btn.invoke()
                return d.result
            with (
                patch.object(ui.DeleteDependencyDialog, "show", drive_delete_dlg),
                patch.object(app, "open_batch_replace_dialog", return_value=None) as obr_mock,
            ):
                act = ui._decision(app._item_editor, snap, rep, deleting=True)
                self.assertEqual(act, "cancel")
                obr_mock.assert_called_once_with("IID_木製の剣", initial_mode="clear", from_delete=True)

            # Open job_edit on the affected job BEFORE Entry 1 execution to test open-editor + ref-page refresh
            base_plan = mrr.build_batch_replace_plan(app.get_ref_index_manager(), "IID_木製の剣", "IID_鉄の剣", "replace", snapshot=snap)
            job_hit_key = next(it.row_key for it in base_plan.items if it.file_rel == "Job.bin")
            app._select_mode("job_edit")
            app._job_editor.select_job_by_id(job_hit_key)
            app._select_mode("ref_query")
            app._ref_query_frame.focus_entity("IID_木製の剣")
            app.update_idletasks()

            # Entry 1: actual button invoke on GlobalRefBrowserFrame; expect warning dialog due to corrupt Subquest.bin
            def drive_dialog(d: ui.BatchReplaceDialog) -> ui.BatchReplaceDialogDecision:
                self.assertTrue(d.select_target_id("IID_鉄の剣"))
                d._select_none()
                job_iid = next(k for k, v in d._item_by_id.items() if v.file_rel == "Job.bin")
                d.toggle_node(d._item_id_to_iid[job_iid])
                d.execute_btn.invoke()
                return d.result

            with (
                patch.object(ui.BatchReplaceDialog, "show", drive_dialog),
                patch.object(mv.messagebox, "showwarning", return_value="ok") as warn_res_mock,
            ):
                app._ref_query_frame._batch_replace_btn.invoke()
            warn_res_mock.assert_called_once()
            warn_body = warn_res_mock.call_args[0][1]
            self.assertIn("Subquest.bin", warn_body)
            self.assertIn("剩余手动处理", warn_body)
            # Open job editor & ref browser both refreshed
            self.assertEqual(app._active_job_session().find_job_row(job_hit_key).values["CC表示武器"], "IID_鉄の剣")
            self.assertTrue(app._active_job_session().dirty_bin)
            self.assertEqual(app._job_editor._cur_jid, job_hit_key)
            self.assertEqual(len(app._ref_query_frame._cur_result.reverse), len(snap.query_entity("IID_木製の剣").reverse) - 1)
            unsaved_parts = app._unsaved_editor_parts()
            self.assertTrue(any("Job.bin" in p for p in unsaved_parts), unsaved_parts)

            # Test draft gate blocks opening BatchReplaceDialog
            app._select_mode("item_edit")
            app._item_editor.select_item_by_id("IID_木製の剣")
            app._item_editor._var("値段").set("777")
            self.assertTrue(app._item_editor.has_unapplied_draft())
            with patch.object(mv.messagebox, "showwarning", return_value="ok") as warn_mock:
                self.assertIsNone(app.open_batch_replace_dialog("IID_木製の剣"))
            warn_mock.assert_called_once()
            self.assertIn("未应用", warn_mock.call_args[0][1])

            # Test G0 gate blocks opening BatchReplaceDialog
            with (
                patch.object(mgs, "detect_g0_unsupported", return_value=(True, "G0 test block")),
                patch.object(mv.messagebox, "showinfo", return_value="ok") as g0_mock,
            ):
                self.assertIsNone(app.open_batch_replace_dialog("IID_木製の剣"))
            g0_mock.assert_called_once()

    def test_r2_p2_01_ambiguous_duplicate_group_jump_blocked_and_no_treeview_iid_crash(self) -> None:
        probe = subprocess.run(
            [sys.executable, "-c", "import tkinter as t; t.Tk().destroy()"],
            capture_output=True,
            timeout=15,
        )
        if probe.returncode:
            self.skipTest(f"Tk display unavailable (probe exit {probe.returncode})")

        # Run in isolated subprocess to avoid macOS Cocoa multi-root Tk deadlock
        script = r"""
import copy, tempfile, tkinter as tk
from pathlib import Path
from unittest.mock import patch
import gamedata_bin as gb
import item_config as ic
import item_config_ui as icu
import mod_ref_guard as mrg
import mod_ref_index as mri
import mod_ref_replace as mrr
import mod_ref_ui as ui
import mod_ui_theme as theme

root_dir = Path(".").resolve()
with tempfile.TemporaryDirectory(prefix="fefw_r2_p2_01_") as td:
    mod_root = Path(td) / "mod"
    mod_gd = mod_root / "GameData"
    mod_gd.mkdir(parents=True, exist_ok=True)
    bf = gb.read_bin(root_dir / "GameData" / "Item.bin")
    stbl = bf.table("店")
    base_n = len(stbl.groups)
    tmpl = copy.deepcopy(stbl.groups[0].rows[0])
    # Group 0: valid auto row + manual row (mismatched 交換対象/交換個数 lengths)
    r0 = copy.deepcopy(tmpl); r0.idx = 0; r0.excel_row = 9400; r0.values["アイテム"] = "IID_木製の剣"
    r0m = copy.deepcopy(tmpl); r0m.idx = 1; r0m.excel_row = 9401; r0m.values["交換対象"] = ["IID_木製の剣"]; r0m.values["交換個数"] = []
    # Group 1: valid auto row
    r1 = copy.deepcopy(tmpl); r1.idx = 0; r1.excel_row = 9410; r1.values["アイテム"] = "IID_木製の剣"
    stbl.groups.append(gb.Group("DUP_SHOP", base_n, 0, 9400, 0, [r0, r0m]))
    stbl.groups.append(gb.Group("DUP_SHOP", base_n + 1, 0, 9410, 0, [r1]))
    (mod_gd / "Item.bin").write_bytes(gb.write_bin(bf))

    iss = ic.ItemConfigSession(root_dir, mod_root)
    mgr = mri.GlobalRefIndexManager(
        root_dir, mod_root,
        session_provider=lambda: mri.LoadedSessionsSnapshot(item_skill_session=iss),
    )
    snap = mrg.ensure_fresh_guard_snapshot(mgr)
    plan = mrr.build_batch_replace_plan(mgr, "IID_木製の剣", "IID_鉄の剣", "replace", snapshot=snap)
    dup_auto = [it for it in plan.items if it.group == "DUP_SHOP"]
    assert len(dup_auto) == 2 and all(it.jump_ambiguous_group for it in dup_auto), dup_auto
    dup_manual = [b for b in plan.blocked_or_manual if b.group == "DUP_SHOP"]
    assert len(dup_manual) == 1 and dup_manual[0].jump_ambiguous_group and dup_manual[0].group_idx == base_n, dup_manual
    normal_auto = next(it for it in plan.items if it.file_rel == "Item.bin" and it.group != "DUP_SHOP" and not it.jump_ambiguous_group)

    root = tk.Tk()
    root.withdraw()
    pal = theme.THEMES["light"]
    try:
        # Fail fast on unexpected modal dialogs
        with (
            patch.object(ui.messagebox, "showerror", side_effect=AssertionError("unexpected showerror")),
            patch.object(ui.messagebox, "showinfo", side_effect=AssertionError("unexpected showinfo")),
            patch.object(ui.messagebox, "showwarning", side_effect=AssertionError("unexpected showwarning")),
            patch.object(ui.messagebox, "askyesno", side_effect=AssertionError("unexpected askyesno")),
        ):
            dlg = ui.BatchReplaceDialog(root, mgr, "IID_木製の剣", snapshot=snap, initial_mode="replace", palette=pal)
            assert dlg.select_target_id("IID_鉄の剣")

            # Block auto jump on BOTH duplicate groups (especially 2nd group)
            for target_gidx in (base_n + 1, base_n):
                it = next(x for x in dup_auto if x.group_idx == target_gidx)
                node_iid = dlg._item_id_to_iid[it.item_id]
                with patch.object(ui.messagebox, "showwarning", return_value="ok") as wm:
                    assert dlg.jump_auto_item(node_iid) is False
                assert wm.call_count == 1
                msg = wm.call_args[0][1]
                for needle in ("Item.bin", "DUP_SHOP", f"#{target_gidx}", f"#{it.row_idx}"):
                    assert needle in msg, f"missing {needle!r} in {msg!r}"
                assert dlg.result.action == "cancel"
                assert dlg.winfo_exists()

            # Block manual jump on duplicate group item
            m_iid = next(k for k, v in dlg._manual_by_iid.items() if v.group == "DUP_SHOP")
            with patch.object(ui.messagebox, "showwarning", return_value="ok") as wm:
                assert dlg.jump_manual_item(m_iid) is False
            assert wm.call_count == 1
            m_msg = wm.call_args[0][1]
            for needle in ("Item.bin", "DUP_SHOP", f"#{base_n}", "#1"):
                assert needle in m_msg, f"missing {needle!r} in {m_msg!r}"
            assert dlg.result.action == "cancel"
            assert dlg.winfo_exists()

            # Normal non-duplicate group item still jumps cleanly
            norm_iid = dlg._item_id_to_iid[normal_auto.item_id]
            with patch.object(ui.messagebox, "askyesno", return_value=True) as ym:
                assert dlg.jump_auto_item(norm_iid) is True
            assert ym.call_count == 1
            assert dlg.result.action == "jump"
            assert dlg.result.jump_target == normal_auto.jump_target

            # ItemConfigFrame handles duplicate shop group Treeview iids without TclError
            ed = icu.ItemConfigEditorFrame(root, pal, lambda _s: None)
            ed.set_session(iss)
            ed._refresh_shop_groups()
            children = set(ed.shop_grp_tree.get_children())
            assert f"DUP_SHOP#{base_n}" in children and f"DUP_SHOP#{base_n + 1}" in children, children
            assert ed.select_shop_row("DUP_SHOP", 0) is False
    finally:
        root.destroy()
print("R2_P2_01_TK_OK")
"""
        res = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=60)
        self.assertEqual(res.returncode, 0, msg=f"STDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}")
        self.assertIn("R2_P2_01_TK_OK", res.stdout)


if __name__ == "__main__":
    unittest.main()
