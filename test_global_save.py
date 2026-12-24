"""Automated regression suite for mod_global_save.py and ModViewerApp global save/export UI."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import tempfile
import tkinter as tk
import unittest
from unittest import mock

import gamedata_bin as gb
import item_config as ic
import job_config as jc
import map_config as mc
import mod_global_save as mgs
import mod_session_base as msb
import mod_viewer as mv
import person_config as pc

ROOT = Path(__file__).resolve().parent
GAMEDATA = ROOT / "GameData"
CNZH = ROOT / "CNzh"
MYMOD = ROOT / "myMod" / "mods" / "我画猪猪-主Mod"


def _has_core_fixtures() -> bool:
    return all(
        (GAMEDATA / fn).is_file()
        for fn in ("Item.bin", "Skill.bin", "Job.bin", "Person.bin", "BattleField.bin")
    ) and (CNZH / "Skill.msbt.zst").is_file()


def _create_plain_mod(base_dir: Path, *, seed_files: tuple[str, ...] = ()) -> Path:
    """Create a plain RomFS Mod layout under `base_dir/romfs`."""
    romfs = base_dir / "romfs"
    gd = romfs / "GameData"
    gd.mkdir(parents=True, exist_ok=True)
    for rel in seed_files:
        src = GAMEDATA / rel
        if src.is_file():
            dest = gd / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest)
    return romfs


def _pick_valid_job_id(js: jc.JobConfigSession) -> str:
    for r in js.jobs_table().rows:
        if r.key and r.key != "JID_無し":
            return r.key
    raise AssertionError("No valid JID found")


def _pick_stage_and_person(ms: mc.MapConfigSession) -> tuple[mc.StageInfo, str]:
    st = ms.stage_by_id("SC11_07") or ms.stages()[0]
    for grp in ms.dispos_groups(st):
        for r in grp.rows:
            pid = str(r.values.get("個人", "") or "")
            if pid and ms.person_row(pid) is not None:
                return st, pid
    raise AssertionError("No stage with Person.bin reference found")


class GlobalSaveHeadlessTests(unittest.TestCase):
    def setUp(self) -> None:
        if not _has_core_fixtures():
            self.skipTest("Local vanilla GameData / CNzh fixtures missing")

    def test_cross_module_export_then_save_all_and_repeat_noop(self) -> None:
        """Create skill -> attach to job -> edit person & map -> unified export -> save all -> reopen -> repeat."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            mod_romfs = _create_plain_mod(t / "active_mod", seed_files=("Item.bin", "Job.bin", "Person.bin"))
            orig_item_bytes = (mod_romfs / "GameData" / "Item.bin").read_bytes()
            orig_job_bytes = (mod_romfs / "GameData" / "Job.bin").read_bytes()

            iss = ic.ItemConfigSession(ROOT, mod_romfs)
            js = jc.JobConfigSession(ROOT, mod_romfs, item_skill_session=iss)
            ps = pc.PersonConfigSession(ROOT, mod_romfs, item_skill_session=iss, job_session=js)
            js.attach_companions(person_session=ps)
            ms = mc.MapConfigSession(ROOT, mod_romfs, job_session=js)

            # 1. Shared Item/Skill session: edit item + create brand new skill
            w_idx = next(i for i, r in enumerate(iss.items_table().rows) if r.key == "IID_木製の剣")
            orig_pow = int(iss.items_table().rows[w_idx].values["威力"])
            iss.update_item_row(w_idx, {"威力": orig_pow + 7})

            new_sid = "SID_GLOBAL_TEST_SKILL_01"
            iss.clone_skill_row(
                0,
                new_sid,
                new_name_label="MSID_GLOBAL_TEST_SKILL_01",
                new_name_zh="全局测试特技",
                new_help_label="MSID_H_GLOBAL_TEST_SKILL_01",
                new_help_zh="用于验证统一导出与保存全部",
            )

            # 2. Job session: attach the newly created skill
            jid = _pick_valid_job_id(js)
            cur_job_skills = list(js.find_job_row(jid).values.get("所持スキル", []) or [])
            js.update_job_fields(jid, {"所持スキル": cur_job_skills + [new_sid]})

            # 3. Person session: edit a character stat
            st, pid = _pick_stage_and_person(ms)
            orig_str = int(ps.find_person_row(pid).values["力"])
            ps.update_person_row(pid, {"力": orig_str + 5})

            # 4. Map session: edit deployment level & add a submap chest
            grps = ms.dispos_groups(st)
            target_unit = grps[0].rows[0]
            orig_lv = int(target_unit.values.get("レベル", 1))
            target_unit.values["レベル"] = orig_lv + 3
            ms.mark_bin_dirty(f"Dispos/{st.dispos_name}.bin")
            sub_before, _ = ms.stage_chests(st)
            ms.add_chest(st, 5, 5, "TID_宝箱_上")

            bundle = mgs.GlobalSessionBundle(
                vanilla_root=ROOT,
                mod_data_root=mod_romfs,
                item_skill_session=iss,
                job_session=js,
                person_session=ps,
                map_session=ms,
            )

            # Preview must process shared Item/Skill session exactly once
            summary = mgs.preview_global_changes(bundle)
            self.assertTrue(summary.has_changes)
            mod_names = [m[0] for m in summary.modules]
            self.assertEqual(mod_names.count(mgs.SOURCE_ITEM_SKILL), 1)
            self.assertEqual(
                set(mod_names),
                {mgs.SOURCE_ITEM_SKILL, mgs.SOURCE_JOB, mgs.SOURCE_PERSON, mgs.SOURCE_MAP},
            )

            # Unified Export RomFS into an empty directory
            export_dir = t / "export_out"
            export_dir.mkdir()
            exp_res = mgs.export_unified_romfs(bundle, export_dir)
            out_romfs = exp_res["target"]
            self.assertEqual(out_romfs, export_dir / "romfs")
            self.assertFalse((out_romfs / "romfs").exists())

            # Source Mod must be unchanged and dirty flags preserved after export
            self.assertEqual((mod_romfs / "GameData" / "Item.bin").read_bytes(), orig_item_bytes)
            self.assertEqual((mod_romfs / "GameData" / "Job.bin").read_bytes(), orig_job_bytes)
            self.assertFalse((mod_romfs / "GameData" / "Skill.bin").exists())
            self.assertTrue(iss.has_unsaved_changes())
            self.assertTrue(js.has_unsaved_changes())
            self.assertTrue(ps.has_unsaved_changes())
            self.assertTrue(ms.has_unsaved_changes())

            # Re-read exported romfs and verify every change + cross-reference
            exp_iss = ic.ItemConfigSession(ROOT, out_romfs)
            exp_js = jc.JobConfigSession(ROOT, out_romfs)
            exp_ps = pc.PersonConfigSession(ROOT, out_romfs)
            exp_ms = mc.MapConfigSession(ROOT, out_romfs)
            self.assertEqual(exp_iss.items_table().rows[w_idx].values["威力"], orig_pow + 7)
            self.assertIn(new_sid, {r.key for r in exp_iss.skill_table().rows if r.key})
            self.assertIn(new_sid, exp_js.find_job_row(jid).values.get("所持スキル", []))
            self.assertEqual(exp_ps.find_person_row(pid).values["力"], orig_str + 5)
            self.assertEqual(exp_ms.dispos_groups(st)[0].rows[0].values["レベル"], orig_lv + 3)
            exp_sub, _ = exp_ms.stage_chests(st)
            self.assertEqual(len(exp_sub), len(sub_before) + 1)

            # Now Save All back to active Mod
            save_res = mgs.save_all_to_mod_dir(bundle)
            self.assertFalse(save_res["no_changes"])
            self.assertTrue((mod_romfs / "GameData" / "Item.bin.bak").is_file())
            self.assertTrue((mod_romfs / "GameData" / "Job.bin.bak").is_file())

            # Sessions must be clean & synced after Save All
            self.assertFalse(iss.has_unsaved_changes())
            self.assertFalse(js.has_unsaved_changes())
            self.assertFalse(ps.has_unsaved_changes())
            self.assertEqual(ms.dirty_summary(), (0, 0))
            # Map session's cached Person.bin must immediately see Person session's saved edit!
            self.assertEqual(ms.person_row(pid).values["力"], orig_str + 5)

            # Re-open completely fresh sessions from saved Mod and verify all edits
            re_iss = ic.ItemConfigSession(ROOT, mod_romfs)
            re_js = jc.JobConfigSession(ROOT, mod_romfs)
            re_ps = pc.PersonConfigSession(ROOT, mod_romfs)
            re_ms = mc.MapConfigSession(ROOT, mod_romfs)
            self.assertEqual(re_iss.items_table().rows[w_idx].values["威力"], orig_pow + 7)
            self.assertIn(new_sid, {r.key for r in re_iss.skill_table().rows if r.key})
            self.assertIn(new_sid, re_js.find_job_row(jid).values.get("所持スキル", []))
            self.assertEqual(re_ps.find_person_row(pid).values["力"], orig_str + 5)
            self.assertEqual(re_ms.dispos_groups(st)[0].rows[0].values["レベル"], orig_lv + 3)
            self.assertEqual(re_ms.dirty_summary(), (0, 0))

            # Repeat Save All -> must report no changes!
            self.assertFalse(mgs.preview_global_changes(bundle).has_changes)
            repeat_res = mgs.save_all_to_mod_dir(bundle)
            self.assertTrue(repeat_res["no_changes"])
            self.assertEqual(repeat_res["files"], [])

    def test_person_and_map_three_way_merge_and_conflict(self) -> None:
        """Disjoint fields merge on Person.bin; same field different values abort cleanly with details."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            mod_romfs = _create_plain_mod(t / "merge_mod", seed_files=("Person.bin",))
            ps = pc.PersonConfigSession(ROOT, mod_romfs)
            ms = mc.MapConfigSession(ROOT, mod_romfs)
            _st, pid = _pick_stage_and_person(ms)

            # Disjoint fields on SAME character: Person edits 力, Map edits 技
            orig_str = int(ps.find_person_row(pid).values["力"])
            orig_dex = int(ms.person_row(pid).values["技"])
            ps.update_person_row(pid, {"力": orig_str + 4})
            ms.person_row(pid).values["技"] = orig_dex + 6
            ms.mark_bin_dirty("Person.bin")

            bundle = mgs.GlobalSessionBundle(
                vanilla_root=ROOT,
                mod_data_root=mod_romfs,
                person_session=ps,
                map_session=ms,
            )
            save_res = mgs.save_all_to_mod_dir(bundle)
            self.assertTrue(save_res["merged_person"])

            # Verify both edits preserved on disk AND synced in BOTH live sessions
            disk_row = next(r for r in gb.read_bin(mod_romfs / "GameData" / "Person.bin").table("個人").rows if r.key == pid)
            self.assertEqual(disk_row.values["力"], orig_str + 4)
            self.assertEqual(disk_row.values["技"], orig_dex + 6)
            self.assertEqual(ps.find_person_row(pid).values["技"], orig_dex + 6)
            self.assertEqual(ms.person_row(pid).values["力"], orig_str + 4)

            # Now modify the SAME field (力) differently on both sides -> must abort with PID, field, sources
            before_conflict_bytes = (mod_romfs / "GameData" / "Person.bin").read_bytes()
            ps.update_person_row(pid, {"力": orig_str + 10})
            ms.person_row(pid).values["力"] = orig_str + 20
            ms.mark_bin_dirty("Person.bin")

            with self.assertRaises(mgs.GlobalMergeConflictError) as ctx:
                mgs.save_all_to_mod_dir(bundle)
            err = str(ctx.exception)
            self.assertIn(pid, err)
            self.assertIn("力", err)
            self.assertIn(mgs.SOURCE_PERSON, err)
            self.assertIn(mgs.SOURCE_MAP, err)

            # Target file unchanged; both sessions still retain their unsaved edits
            self.assertEqual((mod_romfs / "GameData" / "Person.bin").read_bytes(), before_conflict_bytes)
            self.assertTrue(ps.has_unsaved_changes())
            self.assertEqual(ms.dirty_summary(), (1, 0))

            # Unified export must also reject the same conflict without touching the empty export dir
            exp_dir = t / "conflict_exp"
            exp_dir.mkdir()
            with self.assertRaises(mgs.GlobalMergeConflictError):
                mgs.export_unified_romfs(bundle, exp_dir)
            self.assertEqual(list(exp_dir.iterdir()), [])

    def test_single_side_person_edit_syncs_other_session_cache(self) -> None:
        """If only Map edits Person.bin, Person session sees it after save; and vice versa."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            mod_romfs = _create_plain_mod(t / "sync_mod", seed_files=("Person.bin",))
            ps = pc.PersonConfigSession(ROOT, mod_romfs)
            ms = mc.MapConfigSession(ROOT, mod_romfs)
            _st, pid = _pick_stage_and_person(ms)
            bundle = mgs.GlobalSessionBundle(
                vanilla_root=ROOT,
                mod_data_root=mod_romfs,
                person_session=ps,
                map_session=ms,
            )

            # Only Map edits Person.bin -> Person session must see it after save
            orig_hp = int(ms.person_row(pid).values["HP"])
            ms.person_row(pid).values["HP"] = orig_hp + 9
            ms.mark_bin_dirty("Person.bin")
            mgs.save_all_to_mod_dir(bundle)
            self.assertEqual(ps.find_person_row(pid).values["HP"], orig_hp + 9)
            self.assertFalse(ps.has_unsaved_changes())
            self.assertEqual(ms.dirty_summary(), (0, 0))

            # Only Person edits Person.bin -> Map session's cached record must see it after save
            ps.update_person_row(pid, {"HP": orig_hp + 15})
            mgs.save_all_to_mod_dir(bundle)
            self.assertEqual(ms.person_row(pid).values["HP"], orig_hp + 15)
            self.assertFalse(ps.has_unsaved_changes())
            self.assertEqual(ms.dirty_summary(), (0, 0))

    def test_export_preserves_base_assets_excludes_temp_bak_handles_revert_and_no_double_romfs(self) -> None:
        """Unified export keeps unique base assets, drops backups/temps, omits reverted-to-vanilla files, and avoids romfs/romfs."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            mod_romfs = _create_plain_mod(t / "base_mod")

            # Seed base Mod with: (1) modified Job.bin, (2) unique asset, (3) stray backup/temp files
            van_job_bf = gb.read_bin(GAMEDATA / "Job.bin")
            jid = next(r.key for r in van_job_bf.table("兵種").rows if r.key and r.key != "JID_無し")
            orig_hp = int(next(r for r in van_job_bf.table("兵種").rows if r.key == jid).values["HP"])
            mod_job_bf = gb.read_bin(GAMEDATA / "Job.bin")
            next(r for r in mod_job_bf.table("兵種").rows if r.key == jid).values["HP"] = orig_hp + 11
            (mod_romfs / "GameData" / "Job.bin").write_bytes(gb.write_bin(mod_job_bf))

            unique_asset = mod_romfs / "UI" / "Custom" / "banner.bin"
            unique_asset.parent.mkdir(parents=True, exist_ok=True)
            unique_asset.write_bytes(b"UNIQUE_MOD_ASSET")

            # Stray backup & temp files that MUST be excluded
            (mod_romfs / "GameData" / "Job.bin.bak").write_bytes(b"OLD_BAK")
            (mod_romfs / "GameData" / "Job.bin.bak1").write_bytes(b"OLD_BAK1")
            (mod_romfs / "GameData" / ".Item.bin.tmp-1234-0").write_bytes(b"OLD_TMP")
            (mod_romfs / ".DS_Store").write_bytes(b"MAC_META")
            (mod_romfs / ".project.lock").write_bytes(b"LOCK")

            iss = ic.ItemConfigSession(ROOT, mod_romfs)
            js = jc.JobConfigSession(ROOT, mod_romfs, item_skill_session=iss)

            # Revert Job.bin back to vanilla HP value AND edit Item.bin
            js.update_job_fields(jid, {"HP": orig_hp})
            self.assertTrue(js.dirty_bin)
            w_idx = next(i for i, r in enumerate(iss.items_table().rows) if r.key == "IID_木製の剣")
            orig_pow = int(iss.items_table().rows[w_idx].values["威力"])
            iss.update_item_row(w_idx, {"威力": orig_pow + 3})

            bundle = mgs.GlobalSessionBundle(
                vanilla_root=ROOT,
                mod_data_root=mod_romfs,
                item_skill_session=iss,
                job_session=js,
            )

            # Export 1: normal empty directory -> creates `<dir>/romfs/`
            out_dir = t / "export_clean"
            out_dir.mkdir()
            res = mgs.export_unified_romfs(bundle, out_dir)
            out_romfs = res["target"]
            self.assertEqual(out_romfs, out_dir / "romfs")
            self.assertFalse((out_romfs / "romfs").exists())
            self.assertEqual((out_romfs / "UI" / "Custom" / "banner.bin").read_bytes(), b"UNIQUE_MOD_ASSET")
            self.assertFalse((out_romfs / "GameData" / "Job.bin").exists())
            self.assertIn("GameData/Job.bin", res["reverted_paths"])
            # Reading back Job from exported romfs yields vanilla HP, NOT base Mod's orig_hp + 11
            re_js = jc.JobConfigSession(ROOT, out_romfs)
            self.assertEqual(re_js.find_job_row(jid).values["HP"], orig_hp)
            # Backup & temp files must NOT be copied
            all_exported_names = {p.name for p in out_romfs.rglob("*")}
            for excluded in ("Job.bin.bak", "Job.bin.bak1", ".Item.bin.tmp-1234-0", ".DS_Store", ".project.lock"):
                self.assertNotIn(excluded, all_exported_names)

            # Export 2: selecting an empty folder literally named `romfs` must NOT create `romfs/romfs/`
            named_romfs = t / "already_named" / "romfs"
            named_romfs.mkdir(parents=True)
            res2 = mgs.export_unified_romfs(bundle, named_romfs)
            self.assertEqual(res2["target"], named_romfs)
            self.assertFalse((named_romfs / "romfs").exists())
            self.assertTrue((named_romfs / "GameData" / "Item.bin").is_file())
            self.assertEqual((named_romfs / "UI" / "Custom" / "banner.bin").read_bytes(), b"UNIQUE_MOD_ASSET")

            # Export 3: vanilla baseline only (no Mod loaded) -> outputs diff only
            iss_van = ic.ItemConfigSession(ROOT, None)
            iss_van.update_item_row(w_idx, {"威力": orig_pow + 2})
            van_out = t / "van_diff_export"
            van_out.mkdir()
            van_res = mgs.export_unified_romfs(
                mgs.GlobalSessionBundle(vanilla_root=ROOT, mod_data_root=None, item_skill_session=iss_van),
                van_out,
            )
            self.assertEqual(van_res["rel_paths"], ["GameData/Item.bin"])
            self.assertEqual(van_res["copied_base_files"], 0)
            self.assertTrue(iss_van.has_unsaved_changes())

    def test_validation_path_overlap_g0_and_second_file_write_failure_rollback(self) -> None:
        """Missing ref, path overlap, G0 restriction, and simulated 2nd-file failure leave no partial state."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            mod_romfs = _create_plain_mod(t / "safe_mod", seed_files=("Item.bin",))
            orig_item_bytes = (mod_romfs / "GameData" / "Item.bin").read_bytes()

            iss = ic.ItemConfigSession(ROOT, mod_romfs)
            js = jc.JobConfigSession(ROOT, mod_romfs, item_skill_session=iss)
            w_idx = next(i for i, r in enumerate(iss.items_table().rows) if r.key == "IID_木製の剣")
            orig_pow = int(iss.items_table().rows[w_idx].values["威力"])
            iss.update_item_row(w_idx, {"威力": orig_pow + 4})

            jid = _pick_valid_job_id(js)
            orig_skills = list(js.find_job_row(jid).values.get("所持スキル", []) or [])
            # 1. Missing skill reference in Job -> GlobalValidationError, disk untouched
            js.update_job_fields(jid, {"所持スキル": orig_skills + ["SID_NONEXISTENT_GLOBAL_999"]})
            bundle = mgs.GlobalSessionBundle(
                vanilla_root=ROOT,
                mod_data_root=mod_romfs,
                item_skill_session=iss,
                job_session=js,
            )
            with self.assertRaises(mgs.GlobalValidationError):
                mgs.save_all_to_mod_dir(bundle)
            self.assertEqual((mod_romfs / "GameData" / "Item.bin").read_bytes(), orig_item_bytes)
            self.assertFalse((mod_romfs / "GameData" / "Job.bin").exists())
            self.assertTrue(iss.has_unsaved_changes())
            self.assertTrue(js.has_unsaved_changes())

            # Fix Job edit to a valid field edit (基礎HP)
            orig_hp = int(js.find_job_row(jid).values["HP"])
            js.update_job_fields(jid, {"所持スキル": orig_skills, "HP": orig_hp + 2})

            # 2. Path overlap & non-empty & vanilla & G0 rejections
            with self.assertRaises(mgs.GlobalPathError):
                mgs.export_unified_romfs(bundle, mod_romfs)
            with self.assertRaises(mgs.GlobalPathError):
                mgs.export_unified_romfs(bundle, mod_romfs.parent)
            inside_sub = mod_romfs / "empty_sub"
            inside_sub.mkdir()
            with self.assertRaises(mgs.GlobalPathError):
                mgs.export_unified_romfs(bundle, inside_sub)
            inside_sub.rmdir()

            non_empty = t / "non_empty_out"
            non_empty.mkdir()
            (non_empty / "keep.txt").write_text("hi", encoding="utf-8")
            with self.assertRaises(mgs.GlobalPathError):
                mgs.export_unified_romfs(bundle, non_empty)
            with self.assertRaises(mgs.GlobalPathError):
                mgs.export_unified_romfs(bundle, ROOT)
            with self.assertRaises(mgs.GlobalPathError):
                mgs.save_all_to_mod_dir(bundle, target_data_root=ROOT)

            if MYMOD.is_dir():
                g0_bundle = mgs.GlobalSessionBundle(vanilla_root=ROOT, mod_data_root=MYMOD / "g0-data")
                is_g0, reason = mgs.detect_g0_unsupported(g0_bundle)
                self.assertTrue(is_g0)
                self.assertIn("G0", reason)
                with self.assertRaises(mgs.GlobalPathError):
                    mgs.save_all_to_mod_dir(g0_bundle)

            # 3. Simulate 2nd-file failure during in-place save_all_to_mod_dir -> rollback original & new file!
            real_replace = os.replace
            replace_calls = {"n": 0}

            def fail_second_replace(src, dst):
                # Only count commits onto target GameData files (not backup_file's .bak replace)
                if not str(dst).endswith(".bak") and ".bak" not in Path(dst).name:
                    replace_calls["n"] += 1
                    if replace_calls["n"] == 2:
                        raise OSError("Simulated 2nd file commit failure")
                return real_replace(src, dst)

            with mock.patch("mod_session_base.os.replace", side_effect=fail_second_replace):
                with self.assertRaises(OSError):
                    mgs.save_all_to_mod_dir(bundle)

            # Check original Item.bin restored verbatim, newly added Job.bin deleted, no .bak or .tmp left!
            self.assertEqual((mod_romfs / "GameData" / "Item.bin").read_bytes(), orig_item_bytes)
            self.assertFalse((mod_romfs / "GameData" / "Job.bin").exists())
            leftovers = [p.name for p in (mod_romfs / "GameData").iterdir()]
            self.assertEqual(leftovers, ["Item.bin"])
            self.assertTrue(iss.has_unsaved_changes())
            self.assertTrue(js.has_unsaved_changes())

            # 4. Simulate 2nd-file failure during export_unified_romfs -> empty target & no temp dir left!
            exp_fail_parent = t / "exp_fail_parent"
            exp_fail_dir = exp_fail_parent / "out"
            exp_fail_dir.mkdir(parents=True)
            real_write_blob = mgs._write_staged_blob
            write_calls = {"n": 0}

            def fail_second_blob(dest: Path, blob: bytes) -> None:
                write_calls["n"] += 1
                if write_calls["n"] == 2:
                    raise OSError("Simulated 2nd staged write failure")
                return real_write_blob(dest, blob)

            with mock.patch.object(mgs, "_write_staged_blob", side_effect=fail_second_blob):
                with self.assertRaises(OSError):
                    mgs.export_unified_romfs(bundle, exp_fail_dir)

            self.assertEqual(list(exp_fail_dir.iterdir()), [])
            self.assertEqual([p.name for p in exp_fail_parent.iterdir()], ["out"])
            self.assertTrue(iss.has_unsaved_changes())
            self.assertTrue(js.has_unsaved_changes())

    def test_edge_cases_merge_dedup_diverged_base_terrain_revert_and_deleted_skill(self) -> None:
        """Cover identical dedup, unmergeable conflict, diverged Person baselines, terrain revert, and skill deletion."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            mod_romfs = _create_plain_mod(t / "edge_mod", seed_files=("Person.bin", "Job.bin"))
            empty_bundle = mgs.GlobalSessionBundle(vanilla_root=ROOT, mod_data_root=mod_romfs)

            # 1. Identical content deduplication vs unmergeable duplicate non-Person path
            e1 = mgs.StagedEntry(rel_path="UI/Custom/a.bin", source=mgs.SOURCE_PERSON, kind="asset", data=b"SAME", equals_vanilla=False)
            e2 = mgs.StagedEntry(rel_path="UI/Custom/a.bin", source=mgs.SOURCE_MAP, kind="asset", data=b"SAME", equals_vanilla=False)
            merged_dedup, _mp = mgs._merge_staged_entries([e1, e2], empty_bundle, mode="export", target_data_root=None)
            self.assertEqual(len(merged_dedup), 1)
            self.assertEqual(merged_dedup["UI/Custom/a.bin"].sources, (mgs.SOURCE_PERSON, mgs.SOURCE_MAP))

            e3 = mgs.StagedEntry(rel_path="UI/Custom/a.bin", source=mgs.SOURCE_MAP, kind="asset", data=b"DIFF", equals_vanilla=False)
            with self.assertRaises(mgs.GlobalMergeConflictError):
                mgs._merge_staged_entries([e1, e3], empty_bundle, mode="export", target_data_root=None)

            # 2. Diverged Person.bin baselines between Person & Map -> refuse safely
            ps = pc.PersonConfigSession(ROOT, mod_romfs)
            ms = mc.MapConfigSession(ROOT, mod_romfs)
            st, pid = _pick_stage_and_person(ms)
            orig_str = int(ps.find_person_row(pid).values["力"])
            ps.update_person_row(pid, {"力": orig_str + 2})
            # Mutate ms's loaded baseline to simulate stale/diverged base
            ms.person_row(pid).values["技"] = int(ms.person_row(pid).values["技"]) + 2
            next(r for r in ms._base_bins["Person.bin"].table("個人").rows if r.key == pid).values["HP"] = 999
            ms.mark_bin_dirty("Person.bin")
            with self.assertRaises(mgs.GlobalMergeConflictError) as div_ctx:
                mgs.save_all_to_mod_dir(
                    mgs.GlobalSessionBundle(vanilla_root=ROOT, mod_data_root=mod_romfs, person_session=ps, map_session=ms)
                )
            self.assertIn("底稿不一致", str(div_ctx.exception))

            # 3. Map-only invalid skill reference on Person.bin -> GlobalValidationError
            ms_bad = mc.MapConfigSession(ROOT, mod_romfs)
            prow_bad = ms_bad.person_row(pid)
            assert prow_bad is not None
            prow_bad.values["強制スキル"] = list(prow_bad.values.get("強制スキル", []) or []) + ["SID_MAP_INVALID_999"]
            ms_bad.mark_bin_dirty("Person.bin")
            with self.assertRaises(mgs.GlobalValidationError):
                mgs.save_all_to_mod_dir(
                    mgs.GlobalSessionBundle(vanilla_root=ROOT, mod_data_root=mod_romfs, map_session=ms_bad)
                )

            # 4. Terrain chest added in base Mod then reverted back to vanilla -> export omits old Terrain file
            ms_seed = mc.MapConfigSession(ROOT, mod_romfs)
            sub_van, _ = ms_seed.stage_chests(st)
            ms_seed.add_chest(st, 6, 6, "TID_宝箱_上")
            mgs.save_all_to_mod_dir(
                mgs.GlobalSessionBundle(vanilla_root=ROOT, mod_data_root=mod_romfs, map_session=ms_seed)
            )
            terr_rel = f"GameData/Terrains/{st.terrain_name}.txt"
            self.assertTrue((mod_romfs / terr_rel).is_file())

            ms_rev = mc.MapConfigSession(ROOT, mod_romfs)
            sub_mod, _ = ms_rev.stage_chests(st)
            self.assertEqual(len(sub_mod), len(sub_van) + 1)
            ms_rev.remove_chest(st, sub_mod[-1]["under_index"])
            terr_exp = t / "terr_rev_exp"
            terr_exp.mkdir()
            rev_res = mgs.export_unified_romfs(
                mgs.GlobalSessionBundle(vanilla_root=ROOT, mod_data_root=mod_romfs, map_session=ms_rev),
                terr_exp,
            )
            self.assertIn(terr_rel, rev_res["reverted_paths"])
            self.assertFalse((terr_exp / "romfs" / terr_rel).exists())

            # 5. Deleted custom skill still referenced in Job -> blocked; unlink + delete together -> allowed!
            iss = ic.ItemConfigSession(ROOT, mod_romfs)
            js = jc.JobConfigSession(ROOT, mod_romfs, item_skill_session=iss)
            jid = _pick_valid_job_id(js)
            orig_job_sks = list(js.find_job_row(jid).values.get("所持スキル", []) or [])
            tmp_sid = "SID_DEL_COORD_TEST"
            iss.clone_skill_row(0, tmp_sid, new_name_label="MSID_DEL_COORD_TEST", new_name_zh="协同删除测试")
            js.update_job_fields(jid, {"所持スキル": orig_job_sks + [tmp_sid]})
            coord_bundle = mgs.GlobalSessionBundle(
                vanilla_root=ROOT, mod_data_root=mod_romfs, item_skill_session=iss, job_session=js
            )
            mgs.save_all_to_mod_dir(coord_bundle)

            # Remove skill from Skill.bin directly (simulating deleted skill while Job still references it)
            sk_tbl = iss.skill_table()
            assert sk_tbl is not None
            del_idx = next(i for i, r in enumerate(sk_tbl.rows) if r.key == tmp_sid)
            sk_tbl.rows.pop(del_idx)
            iss._skill_rows.pop(tmp_sid, None)
            iss._deleted_skill_ids.add(tmp_sid)
            iss._skill_dirty = True
            with self.assertRaises(mgs.GlobalValidationError):
                mgs.save_all_to_mod_dir(coord_bundle)

            # Now also remove reference from Job in the same batch -> global save succeeds!
            js.update_job_fields(jid, {"所持スキル": orig_job_sks})
            res_del = mgs.save_all_to_mod_dir(coord_bundle)
            self.assertIn("GameData/Skill.bin", res_del["rel_paths"])
            self.assertIn("GameData/Job.bin", res_del["rel_paths"])

            # 6. Original single-page save & export remain fully functional
            orig_hp = int(js.find_job_row(jid).values["HP"])
            js.update_job_fields(jid, {"HP": orig_hp + 1})
            sp_res = js.save_to_mod_dir()
            self.assertTrue(sp_res["files"])
            self.assertFalse(js.has_unsaved_changes())

    def test_review_p1_single_page_person_save_then_map_edit_unified_export(self) -> None:
        """P1 #1: Single-page Person save followed by Map edit on Person.bin must 3-way merge on Unified Export."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            mod_romfs = _create_plain_mod(t / "mixed_mod", seed_files=("Person.bin",))
            ps = pc.PersonConfigSession(ROOT, mod_romfs)
            ms = mc.MapConfigSession(ROOT, mod_romfs)

            pid = "PID_カイ"
            if ps.find_person_row(pid) is None or ms.person_row(pid) is None:
                _st, pid = _pick_stage_and_person(ms)

            # Both sessions load the same initial Person.bin
            orig_str = int(ps.find_person_row(pid).values["力"])
            orig_dex = int(ms.person_row(pid).values["技"])

            # 1. Person tab edits 力 and uses ORIGINAL single-page save_to_mod_dir()
            ps.update_person_row(pid, {"力": orig_str + 4})
            ps.save_to_mod_dir()
            self.assertFalse(ps.has_unsaved_changes())

            # 2. Map tab (still holding older Person.bin baseline) edits 技
            ms.person_row(pid).values["技"] = orig_dex + 2
            ms.mark_bin_dirty("Person.bin")

            bundle = mgs.GlobalSessionBundle(
                vanilla_root=ROOT,
                mod_data_root=mod_romfs,
                person_session=ps,
                map_session=ms,
            )

            # 3. Unified Export MUST preserve BOTH Person's saved 力 (+4) AND Map's 技 (+2)!
            exp_ok = t / "exp_merged"
            exp_ok.mkdir()
            res = mgs.export_unified_romfs(bundle, exp_ok)
            exp_row = next(
                r for r in gb.read_bin(res["target"] / "GameData" / "Person.bin").table("個人").rows if r.key == pid
            )
            self.assertEqual(exp_row.values["力"], orig_str + 4)
            self.assertEqual(exp_row.values["技"], orig_dex + 2)

            # 4. Same field conflict against disk-saved Person.bin must block Unified Export!
            ms.person_row(pid).values["力"] = orig_str + 9
            ms.mark_bin_dirty("Person.bin")
            exp_conflict = t / "exp_conflict"
            exp_conflict.mkdir()
            with self.assertRaises(mgs.GlobalMergeConflictError) as ctx:
                mgs.export_unified_romfs(bundle, exp_conflict)
            err = str(ctx.exception)
            self.assertIn(pid, err)
            self.assertIn("力", err)
            self.assertEqual(list(exp_conflict.iterdir()), [])

    def test_review_p1_rollback_failure_preserves_backup_and_handles_interrupt(self) -> None:
        """P1 #2: Rollback failure keeps .bak intact & reports details; temp error / KeyboardInterrupt still roll back."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            f1 = t / "file1.bin"
            f2 = t / "file2.bin"
            f1.write_bytes(b"ORIGINAL_FILE_1")

            # Case A: File 1 replaced, File 2 replace fails, AND restoring File 1 from .bak ALSO fails
            real_replace = os.replace
            real_copy2 = shutil.copy2
            commit_n = {"n": 0}

            def fail_second_commit(src, dst):
                if ".bak" not in Path(dst).name:
                    commit_n["n"] += 1
                    if commit_n["n"] == 2:
                        raise OSError("Simulated 2nd file replace failure")
                return real_replace(src, dst)

            def fail_restore_copy(src, dst, *args, **kwargs):
                if Path(dst) == f1 and ".bak" in Path(src).name:
                    raise OSError("Simulated rollback copy2 failure")
                return real_copy2(src, dst, *args, **kwargs)

            with (
                mock.patch("mod_session_base.os.replace", side_effect=fail_second_commit),
                mock.patch("mod_session_base.shutil.copy2", side_effect=fail_restore_copy),
            ):
                with self.assertRaises(RuntimeError) as ctx:
                    msb.commit_staged_files_with_backup([(f1, b"NEW_1"), (f2, b"NEW_2")])

            bak1 = t / "file1.bin.bak"
            self.assertTrue(bak1.is_file(), "Surviving .bak backup MUST NOT be deleted when rollback fails!")
            self.assertEqual(bak1.read_bytes(), b"ORIGINAL_FILE_1")
            self.assertFalse(f2.exists())
            err = str(ctx.exception)
            self.assertIn("Simulated 2nd file replace failure", err)
            self.assertIn("Simulated rollback copy2 failure", err)
            self.assertIn(str(bak1), err)
            self.assertIsInstance(ctx.exception.__cause__, OSError)

            # Cleanup & reset for Case B: KeyboardInterrupt after File 1 replaced rolls back cleanly
            bak1.unlink()
            f1.write_bytes(b"ORIGINAL_FILE_1")
            commit_n["n"] = 0

            def interrupt_second_commit(src, dst):
                if ".bak" not in Path(dst).name:
                    commit_n["n"] += 1
                    if commit_n["n"] == 2:
                        raise KeyboardInterrupt("Simulated user interrupt")
                return real_replace(src, dst)

            with mock.patch("mod_session_base.os.replace", side_effect=interrupt_second_commit):
                with self.assertRaises(KeyboardInterrupt):
                    msb.commit_staged_files_with_backup([(f1, b"NEW_1"), (f2, b"NEW_2")])
            self.assertEqual(f1.read_bytes(), b"ORIGINAL_FILE_1")
            self.assertFalse(f2.exists())
            self.assertFalse(bak1.exists())

            # Case C: Temp file unlink error does NOT prevent restoring File 1
            f1.write_bytes(b"ORIGINAL_FILE_1")
            commit_n["n"] = 0
            real_unlink = Path.unlink

            def fail_tmp_unlink(self_path: Path, *args, **kwargs):
                if ".tmp-" in self_path.name:
                    raise OSError("Simulated temp unlink failure")
                return real_unlink(self_path, *args, **kwargs)

            with (
                mock.patch("mod_session_base.os.replace", side_effect=fail_second_commit),
                mock.patch.object(Path, "unlink", fail_tmp_unlink),
            ):
                with self.assertRaises(RuntimeError) as tmp_ctx:
                    msb.commit_staged_files_with_backup([(f1, b"NEW_1"), (f2, b"NEW_2")])
            self.assertEqual(f1.read_bytes(), b"ORIGINAL_FILE_1")
            self.assertIn("清理临时文件", str(tmp_ctx.exception))

            # Case D1: KeyboardInterrupt fires RIGHT AFTER os.replace(tp, f1) actually completed
            f1.write_bytes(b"ORIGINAL_FILE_1")

            def interrupt_after_replace_f1(src, dst):
                real_replace(src, dst)
                if Path(dst) == f1:
                    raise KeyboardInterrupt("Interrupt right after f1 os.replace completed")

            with mock.patch("mod_session_base.os.replace", side_effect=interrupt_after_replace_f1):
                with self.assertRaises(KeyboardInterrupt):
                    msb.commit_staged_files_with_backup([(f1, b"NEW_1"), (f2, b"NEW_2")])
            self.assertEqual(f1.read_bytes(), b"ORIGINAL_FILE_1")
            self.assertFalse(bak1.exists())
            self.assertFalse(f2.exists())

            # Case D2: Same post-replace interrupt AND restore fails -> MUST preserve .bak1!
            f1.write_bytes(b"ORIGINAL_FILE_1")
            with (
                mock.patch("mod_session_base.os.replace", side_effect=interrupt_after_replace_f1),
                mock.patch("mod_session_base.shutil.copy2", side_effect=fail_restore_copy),
            ):
                with self.assertRaises(RuntimeError) as d2_ctx:
                    msb.commit_staged_files_with_backup([(f1, b"NEW_1"), (f2, b"NEW_2")])
            self.assertTrue(bak1.is_file(), "Post-replace interrupt + restore failure MUST keep .bak!")
            self.assertEqual(bak1.read_bytes(), b"ORIGINAL_FILE_1")
            self.assertIsInstance(d2_ctx.exception.__cause__, KeyboardInterrupt)
            self.assertIn(str(bak1), str(d2_ctx.exception))
            bak1.unlink()

            # Case E: Brand-new file (bak is None) interrupted right after os.replace completes -> cleaned up
            f_new = t / "brand_new.bin"
            self.assertFalse(f_new.exists())

            def interrupt_after_replace_new(src, dst):
                real_replace(src, dst)
                if Path(dst) == f_new:
                    raise KeyboardInterrupt("Interrupt right after brand_new os.replace completed")

            with mock.patch("mod_session_base.os.replace", side_effect=interrupt_after_replace_new):
                with self.assertRaises(KeyboardInterrupt):
                    msb.commit_staged_files_with_backup([(f_new, b"NEW_BYTES")])
            self.assertFalse(f_new.exists())

    def test_review_p2_dispos_mount_legion_refs_and_p2_p3_map_bounds_and_noop_dirty(self) -> None:
        """P2 #3 (乗り物/軍団兵 refs), P2 #4 (bounds & serialization errors), and P3 #5 (no-op vs revert dirty)."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            mod_romfs = _create_plain_mod(t / "map_val_mod")
            ms = mc.MapConfigSession(ROOT, mod_romfs)
            st = ms.stage_by_id("SC11_07") or ms.stages()[0]
            bundle = mgs.GlobalSessionBundle(vanilla_root=ROOT, mod_data_root=mod_romfs, map_session=ms)

            # P3 #5: Setting stage levels to their current unchanged value produces NO dirty change
            orig_rel, orig_abs = st.rel_level, st.abs_level
            ms.set_stage_levels(st, orig_rel, orig_abs)
            self.assertEqual(ms.dirty_summary(), (0, 0))
            self.assertFalse(mgs.preview_global_changes(bundle).has_changes)
            self.assertTrue(mgs.save_all_to_mod_dir(bundle)["no_changes"])

            # P3 #5: Terrain add + remove back to baseline clears dirty flag
            sub_before, _ = ms.stage_chests(st)
            ms.add_chest(st, 4, 4, "TID_宝箱_上")
            self.assertEqual(ms.dirty_summary(), (0, 1))
            sub_after, _ = ms.stage_chests(st)
            ms.remove_chest(st, sub_after[-1]["under_index"])
            self.assertEqual(len(ms.stage_chests(st)[0]), len(sub_before))
            self.assertEqual(ms.dirty_summary(), (0, 0))

            # P3 #5: Revert a Mod-modified BattleField.bin back to VANILLA is STILL a real change (cur != base)
            ms.set_stage_levels(st, orig_rel + 1 if orig_rel < 120 else orig_rel - 1, orig_abs)
            mgs.save_all_to_mod_dir(bundle)
            ms2 = mc.MapConfigSession(ROOT, mod_romfs)
            st2 = ms2.stage_by_id(st.stage_id)
            assert st2 is not None
            ms2.set_stage_levels(st2, orig_rel, orig_abs)
            bundle2 = mgs.GlobalSessionBundle(vanilla_root=ROOT, mod_data_root=mod_romfs, map_session=ms2)
            prev2 = mgs.preview_global_changes(bundle2)
            self.assertTrue(prev2.has_changes)
            self.assertIn("GameData/BattleField.bin", prev2.reverted_paths)

            # P2 #4: set_stage_levels rejects out-of-range s8 / u8 values at apply time
            with self.assertRaises(ValueError):
                ms.set_stage_levels(st, 999, orig_abs)
            with self.assertRaises(ValueError):
                ms.set_stage_levels(st, orig_rel, 300)

            # P2 #4: Direct out-of-range mutation surfaces rich GlobalValidationError during preview (not raw struct.error)
            bf_row = ms.battlefield_row(st.stage_id)
            assert bf_row is not None
            bf_row.values["相対#2"] = 999
            ms.mark_bin_dirty("BattleField.bin")
            with self.assertRaises(mgs.GlobalValidationError) as ser_ctx:
                mgs.preview_global_changes(bundle)
            ser_msg = str(ser_ctx.exception)
            self.assertIn("GameData/BattleField.bin", ser_msg)
            self.assertIn(st.stage_id, ser_msg)
            self.assertIn("相対#2", ser_msg)
            bf_row.values["相対#2"] = orig_rel
            ms._sync_bin_dirty("BattleField.bin")

            # P2 #3: Dispos invalid 乗り物 (mount RID) and 軍団兵 (legion LID) are blocked
            dispos_rel = f"Dispos/{st.dispos_name}.bin"
            unit_row = ms.dispos_groups(st)[0].rows[0]
            orig_rid = unit_row.values.get("乗り物", "")
            orig_lid = unit_row.values.get("軍団兵", "")

            unit_row.values["乗り物"] = "RID_MISSING_TEST"
            ms.mark_bin_dirty(dispos_rel)
            with self.assertRaises(mgs.GlobalValidationError) as rid_ctx:
                mgs.save_all_to_mod_dir(bundle)
            self.assertIn("RID_MISSING_TEST", str(rid_ctx.exception))
            self.assertFalse((mod_romfs / "GameData" / dispos_rel).exists())

            unit_row.values["乗り物"] = orig_rid
            unit_row.values["軍団兵"] = "LID_MISSING_TEST"
            ms.mark_bin_dirty(dispos_rel)
            with self.assertRaises(mgs.GlobalValidationError) as lid_ctx:
                mgs.save_all_to_mod_dir(bundle)
            self.assertIn("LID_MISSING_TEST", str(lid_ctx.exception))
            self.assertFalse((mod_romfs / "GameData" / dispos_rel).exists())

            # Cross-type sentinel IDs MUST NOT bypass reference checks!
            orig_item1 = unit_row.values.get("アイテム１", "")
            unit_row.values["乗り物"] = "SID_無し"
            unit_row.values["軍団兵"] = orig_lid
            ms.mark_bin_dirty(dispos_rel)
            with self.assertRaises(mgs.GlobalValidationError) as cross_rid_ctx:
                mgs.save_all_to_mod_dir(bundle)
            self.assertIn("SID_無し", str(cross_rid_ctx.exception))

            unit_row.values["乗り物"] = orig_rid
            unit_row.values["軍団兵"] = "RID_無し"
            ms.mark_bin_dirty(dispos_rel)
            with self.assertRaises(mgs.GlobalValidationError) as cross_lid_ctx:
                mgs.save_all_to_mod_dir(bundle)
            self.assertIn("RID_無し", str(cross_lid_ctx.exception))

            unit_row.values["軍団兵"] = orig_lid
            unit_row.values["アイテム１"] = "JID_無し"
            ms.mark_bin_dirty(dispos_rel)
            with self.assertRaises(mgs.GlobalValidationError) as cross_item_ctx:
                mgs.save_all_to_mod_dir(bundle)
            self.assertIn("JID_無し", str(cross_item_ctx.exception))
            unit_row.values["アイテム１"] = orig_item1

            # Cross-type sentinel IDs on Person.bin (兵種 / 落下アイテム / 強制スキル)
            _st_p, pid_c = _pick_stage_and_person(ms)
            prow_c = ms.person_row(pid_c)
            assert prow_c is not None
            orig_p_job = prow_c.values.get("兵種", "")
            orig_p_drops = list(prow_c.values.get("落下アイテム", []) or [])
            orig_p_skills = list(prow_c.values.get("強制スキル", []) or [])

            prow_c.values["兵種"] = "SID_無し"
            ms.mark_bin_dirty("Person.bin")
            with self.assertRaises(mgs.GlobalValidationError):
                mgs.save_all_to_mod_dir(bundle)
            prow_c.values["兵種"] = orig_p_job

            prow_c.values["落下アイテム"] = orig_p_drops + ["RID_無し"]
            ms.mark_bin_dirty("Person.bin")
            with self.assertRaises(mgs.GlobalValidationError):
                mgs.save_all_to_mod_dir(bundle)
            prow_c.values["落下アイテム"] = orig_p_drops

            prow_c.values["強制スキル"] = orig_p_skills + ["JID_無し"]
            ms.mark_bin_dirty("Person.bin")
            with self.assertRaises(mgs.GlobalValidationError):
                mgs.save_all_to_mod_dir(bundle)
            prow_c.values["強制スキル"] = orig_p_skills
            ms._sync_bin_dirty("Person.bin")

            # Valid matching sentinel / existing values succeed
            unit_row.values["乗り物"] = "RID_無し"
            unit_row.values["軍団兵"] = "LID_無し"
            ms.mark_bin_dirty(dispos_rel)
            save_ok = mgs.save_all_to_mod_dir(bundle)
            self.assertIn(f"GameData/{dispos_rel}", save_ok["rel_paths"])


class GlobalSaveGuiTests(unittest.TestCase):
    def setUp(self) -> None:
        if not _has_core_fixtures():
            self.skipTest("Local vanilla GameData / CNzh fixtures missing")

    def _fail_unexpected_modal(self, name: str):
        def _boom(*args, **kwargs):
            raise AssertionError(f"Unexpected modal dialog {name}: args={args} kwargs={kwargs}")
        return _boom

    def test_gui_buttons_g0_draft_confirm_cancel_export_and_save_all(self) -> None:
        """Verify ModViewerApp buttons, G0/no-mod state, draft block, confirm/cancel, save reload & selection."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            plain_mod = _create_plain_mod(t / "gui_mod", seed_files=("Item.bin", "Job.bin", "Person.bin"))

            try:
                app = mv.ModViewerApp(vanilla_dir=ROOT, mod_dir=plain_mod, initial_mode="skill_edit")
            except tk.TclError as exc:
                self.skipTest(f"Tk display unavailable: {exc}")
            try:
                app.withdraw()
                app.update_idletasks()

                # Plain Mod: both global buttons enabled, G0 banner hidden
                self.assertEqual(str(app._save_all_btn.cget("state")), "normal")
                self.assertEqual(str(app._export_all_romfs_btn.cget("state")), "normal")
                self.assertFalse(bool(app._global_g0_banner.winfo_manager()))

                # Open Item, Skill, Job, Person, Map tabs to instantiate all sessions (Item & Skill share one session)
                for mode in ("item_edit", "job_edit", "person_edit", "map_edit", "skill_edit"):
                    app._select_mode(mode)
                    app.update_idletasks()
                self.assertIs(app._item_editor.session, app._skill_editor.session)

                # 1. No changes -> clicking Save All prompts info & exits
                info_msgs: list[tuple[str, str]] = []
                with (
                    mock.patch("mod_viewer.messagebox.showinfo", side_effect=lambda title, msg, **_kw: info_msgs.append((title, msg))),
                    mock.patch("mod_viewer.messagebox.askokcancel", side_effect=self._fail_unexpected_modal("askokcancel")),
                    mock.patch("mod_viewer.messagebox.showerror", side_effect=self._fail_unexpected_modal("showerror")),
                ):
                    self.assertFalse(app._on_save_all())
                self.assertTrue(any("无改动" in title for title, _ in info_msgs))

                # 2. Create skill, attach to Job, edit Person, edit Map, and leave an unapplied draft in Job
                sk_sess = app._skill_editor.session
                job_ed = app._job_editor
                job_sess = job_ed.session
                per_ed = app._person_editor
                per_sess = per_ed.session
                map_ed = app._map_editor
                map_sess = map_ed.session
                assert sk_sess and job_sess and per_sess and map_sess

                new_sid = "SID_GUI_GLOBAL_TEST"
                sk_sess.clone_skill_row(0, new_sid, new_name_label="MSID_GUI_GLOBAL_TEST", new_name_zh="界面测试特技")
                app._skill_editor.refresh_all_views(force=True)
                app._skill_editor.select_skill_by_id(new_sid)

                jid = _pick_valid_job_id(job_sess)
                job_ed.select_job_by_id(jid)
                cur_sks = list(job_sess.find_job_row(jid).values.get("所持スキル", []) or [])
                job_sess.update_job_fields(jid, {"所持スキル": cur_sks + [new_sid]})

                st, pid = _pick_stage_and_person(map_sess)
                per_ed.select_person_by_id(pid)
                orig_str = int(per_sess.find_person_row(pid).values["力"])
                per_sess.update_person_row(pid, {"力": orig_str + 3})

                map_ed.restore_selection({"stage_id": st.stage_id, "unit_key": None, "chest_key": None, "list_subview": "units"})
                first_uid = next(iter(map_ed._unit_rows))
                gname, r_idx, _urow = map_ed._unit_rows[first_uid]
                map_ed.restore_selection({"stage_id": st.stage_id, "unit_key": (gname, r_idx), "chest_key": None, "list_subview": "units"})
                orig_dex = int(map_sess.person_row(pid).values["技"])
                map_sess.person_row(pid).values["技"] = orig_dex + 4
                map_sess.mark_bin_dirty("Person.bin")

                # Trigger unapplied draft in Job form -> BOTH Save All and Unified Export must stop & preserve draft
                job_ed._form_dirty = True
                warn_msgs: list[tuple[str, str]] = []
                with (
                    mock.patch("mod_viewer.messagebox.showwarning", side_effect=lambda title, msg, **_kw: warn_msgs.append((title, msg))),
                    mock.patch("mod_viewer.messagebox.askokcancel", side_effect=self._fail_unexpected_modal("askokcancel")),
                    mock.patch("mod_viewer.messagebox.showerror", side_effect=self._fail_unexpected_modal("showerror")),
                    mock.patch("mod_viewer.filedialog.askdirectory", side_effect=self._fail_unexpected_modal("askdirectory")),
                ):
                    self.assertFalse(app._on_save_all())
                    self.assertFalse(app._on_export_unified_romfs())
                self.assertEqual(len(warn_msgs), 2)
                self.assertIn("兵种与转职", warn_msgs[0][1])
                self.assertIn("兵种与转职", warn_msgs[1][1])
                self.assertTrue(job_ed._form_dirty)  # draft preserved!
                job_ed._form_dirty = False

                # 3. Confirmation box: verify modules, file count, target path, draft-free reminder; Cancel leaves state untouched
                confirm_prompts: list[tuple[str, str]] = []
                with (
                    mock.patch("mod_viewer.messagebox.askokcancel", side_effect=lambda title, msg, **_kw: (confirm_prompts.append((title, msg)), False)[1]),
                    mock.patch("mod_viewer.messagebox.showerror", side_effect=self._fail_unexpected_modal("showerror")),
                ):
                    self.assertFalse(app._on_save_all())
                self.assertEqual(len(confirm_prompts), 1)
                c_body = confirm_prompts[0][1]
                self.assertIn(mgs.SOURCE_ITEM_SKILL, c_body)
                self.assertIn(mgs.SOURCE_JOB, c_body)
                self.assertIn(mgs.SOURCE_PERSON, c_body)
                self.assertIn(mgs.SOURCE_MAP, c_body)
                self.assertIn(str(plain_mod), c_body)
                self.assertNotIn("暂无草稿检测", c_body)
                self.assertFalse((plain_mod / "GameData" / "Skill.bin").exists())

                # 4. Unified Export RomFS (confirm = True) -> writes romfs/, preserves sessions & dirty flags
                gui_exp = t / "gui_exp"
                gui_exp.mkdir()
                exp_infos: list[tuple[str, str]] = []
                with (
                    mock.patch("mod_viewer.filedialog.askdirectory", return_value=str(gui_exp)),
                    mock.patch("mod_viewer.messagebox.askokcancel", return_value=True),
                    mock.patch("mod_viewer.messagebox.showinfo", side_effect=lambda title, msg, **_kw: exp_infos.append((title, msg))),
                    mock.patch("mod_viewer.messagebox.showerror", side_effect=self._fail_unexpected_modal("showerror")),
                ):
                    self.assertTrue(app._on_export_unified_romfs())
                self.assertTrue((gui_exp / "romfs" / "GameData" / "Skill.bin").is_file())
                self.assertTrue(app._skill_editor.session.has_unsaved_changes())
                self.assertTrue(app._job_editor.session.has_unsaved_changes())

                # 5. Save All (confirm = True) -> writes Mod, reloads sessions, clears dirty flags, PRESERVES selection!
                save_infos: list[tuple[str, str]] = []
                with (
                    mock.patch("mod_viewer.messagebox.askokcancel", return_value=True),
                    mock.patch("mod_viewer.messagebox.showinfo", side_effect=lambda title, msg, **_kw: save_infos.append((title, msg))),
                    mock.patch("mod_viewer.messagebox.showerror", side_effect=self._fail_unexpected_modal("showerror")),
                ):
                    self.assertTrue(app._on_save_all())

                self.assertEqual(app._unsaved_editor_parts(), [])
                self.assertEqual(app._job_editor._cur_jid, jid)
                self.assertEqual(app._person_editor._cur_pid, pid)
                self.assertIsNotNone(app._map_editor._cur_stage)
                self.assertEqual(app._map_editor._cur_stage.stage_id, st.stage_id)
                self.assertEqual(app._map_editor._cur_unit[:2], (gname, r_idx))
                self.assertEqual(app._map_editor.session.person_row(pid).values["力"], orig_str + 3)
                self.assertEqual(app._person_editor.session.find_person_row(pid).values["技"], orig_dex + 4)

                # Second Save All -> reports no changes
                info_msgs.clear()
                with (
                    mock.patch("mod_viewer.messagebox.showinfo", side_effect=lambda title, msg, **_kw: info_msgs.append((title, msg))),
                    mock.patch("mod_viewer.messagebox.askokcancel", side_effect=self._fail_unexpected_modal("askokcancel")),
                ):
                    self.assertFalse(app._on_save_all())
                self.assertTrue(any("无改动" in title for title, _ in info_msgs))

                # 5b. P2 #4: Preview serialization error in GUI is caught cleanly via messagebox.showerror (not unhandled Tk crash)
                bf_row = app._map_editor.session.battlefield_row(st.stage_id)
                assert bf_row is not None
                orig_bf_rel = bf_row.values["相対#2"]
                bf_row.values["相対#2"] = 999
                app._map_editor.session.mark_bin_dirty("BattleField.bin")
                err_msgs: list[tuple[str, str]] = []
                with (
                    mock.patch("mod_viewer.messagebox.showerror", side_effect=lambda title, msg, **_kw: err_msgs.append((title, msg))),
                    mock.patch("mod_viewer.messagebox.askokcancel", side_effect=self._fail_unexpected_modal("askokcancel")),
                ):
                    self.assertFalse(app._on_save_all())
                    self.assertFalse(app._on_export_unified_romfs())
                self.assertEqual(len(err_msgs), 2)
                self.assertIn("BattleField.bin", err_msgs[0][1])
                self.assertIn("BattleField.bin", err_msgs[1][1])
                # Edit preserved until user fixes it
                self.assertEqual(bf_row.values["相対#2"], 999)
                bf_row.values["相対#2"] = orig_bf_rel
                app._map_editor.session._sync_bin_dirty("BattleField.bin")

                # 6. G0 Mod loaded -> disables BOTH global buttons & displays G0 explanation banner
                if MYMOD.is_dir():
                    self.assertTrue(app.set_mod_dir(MYMOD))
                    self.assertEqual(str(app._save_all_btn.cget("state")), "disabled")
                    self.assertEqual(str(app._export_all_romfs_btn.cget("state")), "disabled")
                    self.assertTrue(bool(app._global_g0_banner.winfo_manager()))
                    self.assertIn("G0", app._global_g0_blocked_reason)
            finally:
                app.destroy()

            # 7. No Mod loaded -> disables Save All, keeps Unified Export enabled
            with mock.patch("item_config.default_mod_dir", return_value=None):
                app_nomod = mv.ModViewerApp(vanilla_dir=ROOT, mod_dir=None, initial_mode="browse")
                try:
                    app_nomod.withdraw()
                    app_nomod.update_idletasks()
                    self.assertIsNone(app_nomod.mod_dir)
                    self.assertEqual(str(app_nomod._save_all_btn.cget("state")), "disabled")
                    self.assertEqual(str(app_nomod._export_all_romfs_btn.cget("state")), "normal")
                finally:
                    app_nomod.destroy()

    def test_gui_unapplied_draft_protection_for_all_four_editors(self) -> None:
        """Verify has_unapplied_draft() + _check_unapplied_drafts() + Save/Export block for Item/Skill/Person/Map."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            plain_mod = _create_plain_mod(t / "draft_mod", seed_files=("Item.bin", "Job.bin", "Person.bin"))

            try:
                app = mv.ModViewerApp(vanilla_dir=ROOT, mod_dir=plain_mod, initial_mode="item_edit")
            except tk.TclError as exc:
                self.skipTest(f"Tk display unavailable: {exc}")
            try:
                app.withdraw()
                app.update_idletasks()
                for mode in ("item_edit", "skill_edit", "job_edit", "person_edit", "map_edit"):
                    app._select_mode(mode)
                    app.update_idletasks()

                item_ed = app._item_editor
                skill_ed = app._skill_editor
                person_ed = app._person_editor
                map_ed = app._map_editor
                assert item_ed and skill_ed and person_ed and map_ed

                # Select active rows in each editor
                first_iid = item_ed.session.items_table().rows[0].key
                item_ed.select_item_by_id(first_iid)
                first_sid = skill_ed.session.skill_table().rows[0].key
                skill_ed.select_skill_by_id(first_sid)
                st, pid = _pick_stage_and_person(map_ed.session)
                person_ed.select_person_by_id(pid)
                map_ed.restore_selection({"stage_id": st.stage_id, "unit_key": None, "chest_key": None, "list_subview": "units"})
                first_uid = next(iter(map_ed._unit_rows))
                gname, r_idx, _urow = map_ed._unit_rows[first_uid]
                map_ed.restore_selection({"stage_id": st.stage_id, "unit_key": (gname, r_idx), "chest_key": None, "list_subview": "units"})
                app.update_idletasks()

                # Initially ZERO drafts and ZERO undetectable pages
                draft_pages, undet = app._check_unapplied_drafts()
                self.assertEqual(draft_pages, [])
                self.assertEqual(undet, [])
                self.assertFalse(item_ed.has_unapplied_draft())
                self.assertFalse(skill_ed.has_unapplied_draft())
                self.assertFalse(person_ed.has_unapplied_draft())
                self.assertFalse(map_ed.has_unapplied_draft())

                def _assert_blocked(expected_label: str, expected_part_kw: str) -> None:
                    dp, un = app._check_unapplied_drafts()
                    self.assertIn(expected_label, dp)
                    self.assertEqual(un, [])
                    parts = app._unsaved_editor_parts()
                    self.assertTrue(any(expected_part_kw in p and "未应用草稿" in p for p in parts), parts)
                    warns: list[tuple[str, str]] = []
                    with (
                        mock.patch("mod_viewer.messagebox.showwarning", side_effect=lambda title, msg, **_kw: warns.append((title, msg))),
                        mock.patch("mod_viewer.messagebox.askokcancel", side_effect=self._fail_unexpected_modal("askokcancel")),
                        mock.patch("mod_viewer.messagebox.showerror", side_effect=self._fail_unexpected_modal("showerror")),
                        mock.patch("mod_viewer.filedialog.askdirectory", side_effect=self._fail_unexpected_modal("askdirectory")),
                    ):
                        self.assertFalse(app._on_save_all())
                        self.assertFalse(app._on_export_unified_romfs())
                    self.assertEqual(len(warns), 2)
                    self.assertIn(expected_label, warns[0][1])
                    self.assertIn(expected_label, warns[1][1])

                # 1. Item editor draft (change & revert)
                orig_price = item_ed._var("値段").get()
                item_ed._var("値段").set("9999")
                self.assertTrue(item_ed.has_unapplied_draft())
                item_ed.refresh_all_views(force=False)
                self.assertEqual(item_ed._var("値段").get(), "9999")  # draft preserved across refresh
                _assert_blocked("道具与商店", "Item / Skill")
                item_ed._var("値段").set(orig_price)
                self.assertFalse(item_ed.has_unapplied_draft())

                # 2. Skill editor draft (Text widget edit & revert)
                orig_help = skill_ed._s_help_zh_text.get("1.0", "end-1c")
                skill_ed._s_help_zh_text.insert("end", "草稿")
                self.assertTrue(skill_ed.has_unapplied_draft())
                _assert_blocked("特技与加护", "Item / Skill")
                skill_ed._s_help_zh_text.delete("1.0", "end")
                skill_ed._s_help_zh_text.insert("1.0", orig_help)
                self.assertFalse(skill_ed.has_unapplied_draft())

                # 3. Person editor draft (change & revert)
                orig_pname = person_ed._name_zh_var.get()
                person_ed._name_zh_var.set(orig_pname + "草稿")
                self.assertTrue(person_ed.has_unapplied_draft())
                _assert_blocked("角色与立绘", "角色与立绘")
                person_ed._name_zh_var.set(orig_pname)
                self.assertFalse(person_ed.has_unapplied_draft())

                # 4. Map editor draft (stage level change & revert; unit draft preserved on apply-free check)
                orig_rel = map_ed.st_rel_lv.get()
                map_ed.st_rel_lv.set("77")
                self.assertTrue(map_ed.has_unapplied_draft())
                _assert_blocked("地图与关卡", "地图配置")
                map_ed.st_rel_lv.set(orig_rel)
                self.assertFalse(map_ed.has_unapplied_draft())

                orig_ulv = map_ed.u_vars["lv"].get()
                map_ed.u_vars["lv"].set("42")
                self.assertTrue(map_ed.has_unapplied_draft())
                # Simulating move_unit updates x/z snapshot without clearing lv draft!
                map_ed._on_map_tile_action("move_unit", 1, 2)
                self.assertTrue(map_ed.has_unapplied_draft())
                map_ed.u_vars["lv"].set(orig_ulv)
                self.assertFalse(map_ed.has_unapplied_draft())
            finally:
                app.destroy()

    def test_r1_p2_01_cross_editor_jump_and_partial_apply_preserve_drafts(self) -> None:
        """Round 1 P2-01: same-target jump keeps draft silently; diff-target prompts; partial apply keeps sibling draft."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            plain_mod = _create_plain_mod(t / "jump_mod", seed_files=("Item.bin", "Job.bin", "Person.bin"))
            try:
                app = mv.ModViewerApp(vanilla_dir=ROOT, mod_dir=plain_mod, initial_mode="item_edit")
            except tk.TclError as exc:
                self.skipTest(f"Tk display unavailable: {exc}")
            try:
                from test_mod_ref_guard import expect_edit_previews
                expect_edit_previews(self, 'IID_')
                app.withdraw()
                app.update_idletasks()
                for mode in ("item_edit", "skill_edit", "job_edit", "person_edit"):
                    app._select_mode(mode)
                    app.update_idletasks()

                item_ed = app._item_editor
                skill_ed = app._skill_editor
                person_ed = app._person_editor
                assert item_ed and skill_ed and person_ed

                item_rows = item_ed.session.items_table().rows
                iid1, iid2 = item_rows[0].key, item_rows[1].key
                item_ed.select_item_by_id(iid1)
                orig_price = item_ed._var("値段").get()
                item_ed._var("値段").set("9999")
                self.assertTrue(item_ed.has_unapplied_draft())

                # 1. Same-target cross-editor jump (exact review repro) MUST preserve draft without modals
                with mock.patch("item_config_ui.messagebox.askyesnocancel", side_effect=self._fail_unexpected_modal("askyesnocancel")):
                    app._select_mode("job_edit")
                    app._open_item_in_editor(iid1)
                self.assertEqual(item_ed._var("値段").get(), "9999")
                self.assertTrue(item_ed.has_unapplied_draft())

                # 2. Different-target jump: Cancel (None) stays on iid1 & keeps draft
                with mock.patch("item_config_ui.messagebox.askyesnocancel", return_value=None):
                    self.assertFalse(item_ed.select_item_by_id(iid2))
                self.assertEqual(item_ed._var("値段").get(), "9999")
                self.assertTrue(item_ed.has_unapplied_draft())

                # 3. Different-target jump: No (False) discards & switches to iid2
                with mock.patch("item_config_ui.messagebox.askyesnocancel", return_value=False):
                    self.assertTrue(item_ed.select_item_by_id(iid2))
                self.assertFalse(item_ed.has_unapplied_draft())
                self.assertEqual(item_ed.session.items_table().rows[item_ed._cur_item_idx].key, iid2)

                # 4. Different-target jump: Yes (True) applies & switches back to iid1
                item_ed._var("値段").set("1234")
                with mock.patch("item_config_ui.messagebox.askyesnocancel", return_value=True):
                    self.assertTrue(item_ed.select_item_by_id(iid1))
                self.assertEqual(int(item_rows[1].values["値段"]), 1234)
                self.assertEqual(item_ed._var("値段").get(), orig_price)

                # 5. Same-target jump for Skill & Person preserves drafts silently
                sid1 = skill_ed.session.skill_table().rows[0].key
                sid2 = skill_ed.session.skill_table().rows[1].key
                skill_ed.select_skill_by_id(sid1)
                skill_ed._svar("物攻").set("88")
                with mock.patch("skill_config_ui.messagebox.askyesnocancel", side_effect=self._fail_unexpected_modal("askyesnocancel")):
                    app._open_skill_in_editor(sid1)
                self.assertEqual(skill_ed._svar("物攻").get(), "88")
                self.assertTrue(skill_ed.has_unapplied_draft())
                with mock.patch("skill_config_ui.messagebox.askyesnocancel", return_value=None):
                    self.assertFalse(skill_ed.select_skill_by_id(sid2))
                self.assertEqual(skill_ed._svar("物攻").get(), "88")

                pid1 = person_ed.session.person_table().rows[0].key
                pid2 = person_ed.session.person_table().rows[1].key
                person_ed.select_person_by_id(pid1)
                orig_pn = person_ed._name_zh_var.get()
                person_ed._name_zh_var.set(orig_pn + "草稿")
                with mock.patch("person_config_ui.messagebox.askyesnocancel", side_effect=self._fail_unexpected_modal("askyesnocancel")):
                    app._open_person_in_editor(pid1)
                self.assertEqual(person_ed._name_zh_var.get(), orig_pn + "草稿")
                self.assertTrue(person_ed.has_unapplied_draft())
                with mock.patch("person_config_ui.messagebox.askyesnocancel", return_value=None):
                    self.assertFalse(person_ed.select_person_by_id(pid2))
                self.assertEqual(person_ed._name_zh_var.get(), orig_pn + "草稿")

                # 6. Partial local apply between Item main form and linked crest art preserves sibling draft
                crest_idx = next(
                    (
                        i
                        for i, r in enumerate(item_rows)
                        if item_ed.session.crest_weapon_analysis(r).get("art_row") is not None
                    ),
                    None,
                )
                if crest_idx is not None:
                    with mock.patch("item_config_ui.messagebox.askyesnocancel", return_value=False):
                        item_ed.select_item_by_id(item_rows[crest_idx].key)
                    self.assertIsNotNone(item_ed._cur_art_sid)
                    item_ed._var("値段").set("5555")
                    self.assertTrue(item_ed._apply_art_edit())
                    self.assertEqual(item_ed._var("値段").get(), "5555")
                    self.assertTrue(item_ed._has_item_main_draft())

                    item_ed._art_vars["物攻"].set("42")
                    self.assertTrue(item_ed._apply_item_edit())
                    self.assertEqual(item_ed._art_vars["物攻"].get(), "42")
                    self.assertTrue(item_ed._has_art_draft())
            finally:
                app.destroy()

    def test_r2_p2_shortcut_actions_and_list_selection_draft_guards(self) -> None:
        """Round 2 P2-01 & P2-02: item shortcut actions keep sibling drafts; list clicks guard drafts."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            plain_mod = _create_plain_mod(t / "r2_mod", seed_files=("Item.bin", "Job.bin", "Person.bin"))
            try:
                app = mv.ModViewerApp(vanilla_dir=ROOT, mod_dir=plain_mod, initial_mode="item_edit")
            except tk.TclError as exc:
                self.skipTest(f"Tk display unavailable: {exc}")
            try:
                from test_mod_ref_guard import expect_edit_previews
                expect_edit_previews(self, 'IID_', 'SID_', 'PID_')
                app.withdraw()
                app.update_idletasks()
                for mode in ("item_edit", "skill_edit", "person_edit"):
                    app._select_mode(mode)
                    app.update_idletasks()

                item_ed = app._item_editor
                skill_ed = app._skill_editor
                person_ed = app._person_editor
                assert item_ed and skill_ed and person_ed

                # P2-01: real crest weapon shortcut actions MUST preserve main & linked art drafts
                item_rows = item_ed.session.items_table().rows
                crest_idx = next(
                    (
                        i
                        for i, r in enumerate(item_rows)
                        if item_ed.session.crest_weapon_analysis(r).get("art_row") is not None
                    ),
                    None,
                )
                self.assertIsNotNone(crest_idx, "Expected at least one crest weapon with linked art")
                with mock.patch("item_config_ui.messagebox.askyesnocancel", return_value=False):
                    self.assertTrue(item_ed.select_item_by_id(item_rows[crest_idx].key))
                self.assertIsNotNone(item_ed._cur_art_sid)

                item_ed._art_vars["物攻"].set("42")
                item_ed._var("値段").set("9999")
                self.assertTrue(item_ed._has_art_draft())
                self.assertTrue(item_ed._has_item_main_draft())

                item_ed._unlock_art_crest()
                self.assertEqual(item_ed._art_vars["物攻"].get(), "42")
                self.assertEqual(item_ed._var("値段").get(), "9999")
                self.assertEqual(item_ed._art_vars["引数１"].get(), "0 - 无纹章限制")
                self.assertTrue(item_ed.has_unapplied_draft())

                item_ed._toggle_recoil()
                cur_row = item_ed.session.items_table().rows[item_ed._cur_item_idx]
                expected_eq = ", ".join(str(x) for x in (cur_row.values.get("装備スキル", []) or []))
                self.assertEqual(item_ed._var("装備スキル").get(), expected_eq)
                self.assertEqual(item_ed._art_vars["物攻"].get(), "42")
                self.assertEqual(item_ed._var("値段").get(), "9999")
                self.assertTrue(item_ed.has_unapplied_draft())

                creator_idx = next(
                    (
                        i
                        for i, r in enumerate(item_rows)
                        if item_ed.session.crest_weapon_analysis(r).get("creator_range_row") is not None
                    ),
                    None,
                )
                if creator_idx is not None:
                    with mock.patch("item_config_ui.messagebox.askyesnocancel", return_value=False):
                        item_ed.select_item_by_id(item_rows[creator_idx].key)
                    item_ed._art_vars["物攻"].set("55")
                    item_ed._var("値段").set("8888")
                    item_ed._toggle_creator_range()
                    self.assertEqual(item_ed._art_vars["物攻"].get(), "55")
                    self.assertEqual(item_ed._var("値段").get(), "8888")
                    self.assertTrue(item_ed.has_unapplied_draft())

                # P2-02: direct list selection callbacks guard drafts across Item, Skill, Person
                def _select_raw(ed, tree, iid: str) -> None:
                    ed._suppress_select_guard = True
                    try:
                        tree.selection_set(iid)
                    finally:
                        ed._suppress_select_guard = False

                # Item list select
                with mock.patch("item_config_ui.messagebox.askyesnocancel", return_value=False):
                    item_ed.select_item_by_id(item_rows[0].key)
                i_children = item_ed.item_tree.get_children()
                self.assertGreaterEqual(len(i_children), 2)
                i0, i1 = i_children[0], i_children[1]
                _select_raw(item_ed, item_ed.item_tree, i0)
                item_ed._on_item_select(None)
                item_ed._var("値段").set("7777")
                _select_raw(item_ed, item_ed.item_tree, i1)
                with mock.patch("item_config_ui.messagebox.askyesnocancel", return_value=None) as m_item_c:
                    item_ed._on_item_select(None)
                    self.assertEqual(m_item_c.call_count, 1)
                self.assertEqual(item_ed.item_tree.selection(), (i0,))
                self.assertEqual(item_ed._cur_item_idx, int(i0[2:]))
                self.assertEqual(item_ed._var("値段").get(), "7777")
                _select_raw(item_ed, item_ed.item_tree, i1)
                with mock.patch("item_config_ui.messagebox.askyesnocancel", return_value=False) as m_item_n:
                    item_ed._on_item_select(None)
                    self.assertEqual(m_item_n.call_count, 1)
                self.assertEqual(item_ed._cur_item_idx, int(i1[2:]))
                self.assertFalse(item_ed.has_unapplied_draft())
                item_ed._var("値段").set("4321")
                _select_raw(item_ed, item_ed.item_tree, i0)
                with mock.patch("item_config_ui.messagebox.askyesnocancel", return_value=True) as m_item_y:
                    item_ed._on_item_select(None)
                    self.assertEqual(m_item_y.call_count, 1)
                self.assertEqual(int(item_rows[int(i1[2:])].values["値段"]), 4321)
                self.assertEqual(item_ed._cur_item_idx, int(i0[2:]))
                self.assertEqual(item_ed.item_tree.selection(), (i0,))

                # Skill list select
                s_children = skill_ed.skill_tree.get_children()
                self.assertGreaterEqual(len(s_children), 2)
                s0, s1 = s_children[0], s_children[1]
                _select_raw(skill_ed, skill_ed.skill_tree, s0)
                skill_ed._on_skill_select(None)
                skill_ed._svar("物攻").set("66")
                _select_raw(skill_ed, skill_ed.skill_tree, s1)
                with mock.patch("skill_config_ui.messagebox.askyesnocancel", return_value=None) as m_sk_c:
                    skill_ed._on_skill_select(None)
                    self.assertEqual(m_sk_c.call_count, 1)
                self.assertEqual(skill_ed.skill_tree.selection(), (s0,))
                self.assertEqual(skill_ed._cur_skill_idx, int(s0[2:]))
                self.assertEqual(skill_ed._svar("物攻").get(), "66")
                _select_raw(skill_ed, skill_ed.skill_tree, s1)
                with mock.patch("skill_config_ui.messagebox.askyesnocancel", return_value=False) as m_sk_n:
                    skill_ed._on_skill_select(None)
                    self.assertEqual(m_sk_n.call_count, 1)
                self.assertEqual(skill_ed._cur_skill_idx, int(s1[2:]))
                self.assertFalse(skill_ed.has_unapplied_draft())
                skill_ed._svar("物攻").set("33")
                _select_raw(skill_ed, skill_ed.skill_tree, s0)
                with mock.patch("skill_config_ui.messagebox.askyesnocancel", return_value=True) as m_sk_y:
                    skill_ed._on_skill_select(None)
                    self.assertEqual(m_sk_y.call_count, 1)
                self.assertEqual(int(skill_ed.session.skill_table().rows[int(s1[2:])].values["物攻"]), 33)
                self.assertEqual(skill_ed._cur_skill_idx, int(s0[2:]))
                self.assertEqual(skill_ed.skill_tree.selection(), (s0,))

                # Person list select
                p_children = person_ed.person_tree.get_children()
                self.assertGreaterEqual(len(p_children), 2)
                p0, p1 = p_children[0], p_children[1]
                _select_raw(person_ed, person_ed.person_tree, p0)
                person_ed._on_person_select(None)
                p0_name = person_ed._name_zh_var.get()
                person_ed._name_zh_var.set(p0_name + "草稿")
                _select_raw(person_ed, person_ed.person_tree, p1)
                with mock.patch("person_config_ui.messagebox.askyesnocancel", return_value=None) as m_p_c:
                    person_ed._on_person_select(None)
                    self.assertEqual(m_p_c.call_count, 1)
                self.assertEqual(person_ed.person_tree.selection(), (p0,))
                self.assertEqual(person_ed._cur_pid, p0)
                self.assertEqual(person_ed._name_zh_var.get(), p0_name + "草稿")
                _select_raw(person_ed, person_ed.person_tree, p1)
                with mock.patch("person_config_ui.messagebox.askyesnocancel", return_value=False) as m_p_n:
                    person_ed._on_person_select(None)
                    self.assertEqual(m_p_n.call_count, 1)
                self.assertEqual(person_ed._cur_pid, p1)
                self.assertFalse(person_ed.has_unapplied_draft())
                p1_name = person_ed._name_zh_var.get() + "已应用"
                person_ed._name_zh_var.set(p1_name)
                _select_raw(person_ed, person_ed.person_tree, p0)
                with mock.patch("person_config_ui.messagebox.askyesnocancel", return_value=True) as m_p_y:
                    person_ed._on_person_select(None)
                    self.assertEqual(m_p_y.call_count, 1)
                self.assertEqual(person_ed.session.person_name(p1), p1_name)
                self.assertEqual(person_ed._cur_pid, p0)
                self.assertEqual(person_ed.person_tree.selection(), (p0,))
            finally:
                app.destroy()

    def test_r3_p2_recoil_eq_skill_draft_and_linked_art_change_guard(self) -> None:
        """Round 3 P2-01 & P2-02: recoil toggle preserves eq-skill drafts; changing linked art guards old art draft."""
        recoil_sid = "SID_G0_TH_WeaponEffect_RelicRecoil"
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            plain_mod = _create_plain_mod(t / "r3_mod", seed_files=("Item.bin", "Job.bin", "Person.bin"))
            try:
                app = mv.ModViewerApp(vanilla_dir=ROOT, mod_dir=plain_mod, initial_mode="item_edit")
            except tk.TclError as exc:
                self.skipTest(f"Tk display unavailable: {exc}")
            try:
                from test_mod_ref_guard import expect_edit_previews
                expect_edit_previews(self, 'IID_', 'SID_')
                app.withdraw()
                app.update_idletasks()
                item_ed = app._item_editor
                assert item_ed is not None and item_ed.session is not None
                sess = item_ed.session
                item_rows = sess.items_table().rows

                target_iid = "IID_キルソード"
                if not any(r.key == target_iid for r in item_rows):
                    target_iid = next(
                        r.key
                        for r in item_rows
                        if sess.crest_weapon_analysis(r).get("art_row") is not None
                    )
                with mock.patch("item_config_ui.messagebox.askyesnocancel", return_value=False):
                    self.assertTrue(item_ed.select_item_by_id(target_iid))

                orig_art_sid = item_ed._cur_art_sid
                self.assertIsNotNone(orig_art_sid)
                alt_art_sid = "SID_雷撃"
                if sess.find_editable_skill_row(alt_art_sid) is None or alt_art_sid == orig_art_sid:
                    alt_art_sid = next(
                        r.key
                        for r in sess.skill_table().rows
                        if r.key and r.key != orig_art_sid
                    )

                def _tokens(raw: str) -> list[str]:
                    return [s.strip() for s in raw.replace("，", ",").split(",") if s.strip()]

                # P2-01: unapplied 装備スキル addition survives enabling and disabling recoil
                orig_eq_tokens = list(sess.items_table().rows[item_ed._cur_item_idx].values.get("装備スキル", []) or [])
                draft_skill = orig_art_sid if orig_art_sid not in orig_eq_tokens else alt_art_sid
                item_ed._var("装備スキル").set(", ".join([*orig_eq_tokens, draft_skill]))
                self.assertTrue(item_ed.has_unapplied_draft())

                item_ed._toggle_recoil()
                cur_row = sess.items_table().rows[item_ed._cur_item_idx]
                sess_eq_1 = list(cur_row.values.get("装備スキル", []) or [])
                form_eq_1 = _tokens(item_ed._var("装備スキル").get())
                self.assertIn(draft_skill, form_eq_1)
                if recoil_sid in orig_eq_tokens:
                    self.assertNotIn(recoil_sid, sess_eq_1)
                    self.assertNotIn(recoil_sid, form_eq_1)
                else:
                    self.assertIn(recoil_sid, sess_eq_1)
                    self.assertIn(recoil_sid, form_eq_1)
                self.assertTrue(item_ed.has_unapplied_draft())

                item_ed._toggle_recoil()
                cur_row = sess.items_table().rows[item_ed._cur_item_idx]
                sess_eq_2 = list(cur_row.values.get("装備スキル", []) or [])
                form_eq_2 = _tokens(item_ed._var("装備スキル").get())
                self.assertIn(draft_skill, form_eq_2)
                if recoil_sid in orig_eq_tokens:
                    self.assertIn(recoil_sid, sess_eq_2)
                    self.assertIn(recoil_sid, form_eq_2)
                else:
                    self.assertNotIn(recoil_sid, sess_eq_2)
                    self.assertNotIn(recoil_sid, form_eq_2)
                self.assertTrue(item_ed.has_unapplied_draft())

                # Without an eq-skill draft, toggling recoil both ways leaves has_unapplied_draft() False
                item_ed._var("装備スキル").set(", ".join(orig_eq_tokens))
                self.assertFalse(item_ed.has_unapplied_draft())
                item_ed._toggle_recoil()
                self.assertFalse(item_ed.has_unapplied_draft())
                item_ed._toggle_recoil()
                self.assertFalse(item_ed.has_unapplied_draft())

                # P2-02: changing 使用スキル while original art has unapplied draft
                orig_art_row = sess.find_editable_skill_row(orig_art_sid)
                assert orig_art_row is not None
                orig_atk = int(orig_art_row.values.get("物攻", 0))
                item_ed._art_vars["物攻"].set("42")
                item_ed._var("使用スキル").set(alt_art_sid)
                self.assertTrue(item_ed._has_art_draft())

                # Cancel (None): keeps all drafts & does not apply item main form
                with mock.patch("item_config_ui.messagebox.askyesnocancel", return_value=None) as m_cancel:
                    self.assertFalse(item_ed._apply_item_edit())
                    self.assertEqual(m_cancel.call_count, 1)
                self.assertEqual(sess.items_table().rows[item_ed._cur_item_idx].values.get("使用スキル"), orig_art_sid)
                self.assertEqual(item_ed._var("使用スキル").get(), alt_art_sid)
                self.assertEqual(item_ed._art_vars["物攻"].get(), "42")
                self.assertEqual(int(orig_art_row.values.get("物攻", 0)), orig_atk)
                self.assertTrue(item_ed.has_unapplied_draft())

                # No (False): discards original art draft & switches to alt_art_sid
                with mock.patch("item_config_ui.messagebox.askyesnocancel", return_value=False) as m_no:
                    self.assertTrue(item_ed._apply_item_edit())
                    self.assertEqual(m_no.call_count, 1)
                self.assertEqual(sess.items_table().rows[item_ed._cur_item_idx].values.get("使用スキル"), alt_art_sid)
                self.assertEqual(item_ed._cur_art_sid, alt_art_sid)
                self.assertEqual(int(orig_art_row.values.get("物攻", 0)), orig_atk)
                self.assertFalse(item_ed.has_unapplied_draft())

                # Yes (True) + clearing 使用スキル: saves alt art draft first, then clears linked art
                alt_art_row = sess.find_editable_skill_row(alt_art_sid)
                assert alt_art_row is not None
                item_ed._art_vars["物攻"].set("77")
                item_ed._var("使用スキル").set("")
                with mock.patch("item_config_ui.messagebox.askyesnocancel", return_value=True) as m_yes:
                    self.assertTrue(item_ed._apply_item_edit())
                    self.assertEqual(m_yes.call_count, 1)
                self.assertEqual(int(alt_art_row.values.get("物攻", 0)), 77)
                self.assertEqual(sess.items_table().rows[item_ed._cur_item_idx].values.get("使用スキル"), "")
                self.assertIsNone(item_ed._cur_art_sid)
                self.assertFalse(item_ed.has_unapplied_draft())

                # Invalid main item field fails BEFORE prompting or applying linked art draft
                item_ed._var("使用スキル").set(orig_art_sid)
                self.assertTrue(item_ed._apply_item_edit())
                self.assertEqual(item_ed._cur_art_sid, orig_art_sid)
                item_ed._art_vars["物攻"].set("55")
                item_ed._var("使用スキル").set(alt_art_sid)
                item_ed._var("値段").set("not_an_int")
                with (
                    mock.patch("item_config_ui.messagebox.showerror") as m_err,
                    mock.patch("item_config_ui.messagebox.askyesnocancel", side_effect=self._fail_unexpected_modal("askyesnocancel")),
                ):
                    self.assertFalse(item_ed._apply_item_edit())
                    self.assertEqual(m_err.call_count, 1)
                self.assertEqual(int(orig_art_row.values.get("物攻", 0)), orig_atk)
            finally:
                app.destroy()

    def test_r4_p2_01_select_item_by_id_resets_hidden_filters(self) -> None:
        """Round 4 P2-01: select_item_by_id resets _item_q, _item_cat, and _hide_derived when target is hidden."""
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            plain_mod = _create_plain_mod(t / "r4_mod", seed_files=("Item.bin", "Job.bin", "Person.bin"))
            try:
                app = mv.ModViewerApp(vanilla_dir=ROOT, mod_dir=plain_mod, initial_mode="item_edit")
            except tk.TclError as exc:
                self.skipTest(f"Tk display unavailable: {exc}")
            try:
                app.withdraw()
                app.update_idletasks()
                item_ed = app._item_editor
                assert item_ed is not None and item_ed.session is not None
                item_rows = item_ed.session.items_table().rows

                target_iid = "IID_キルソード" if any(r.key == "IID_キルソード" for r in item_rows) else item_rows[0].key
                target_idx = next(i for i, r in enumerate(item_rows) if r.key == target_iid)
                target_tree_iid = f"I:{target_idx}"
                with mock.patch("item_config_ui.messagebox.askyesnocancel", return_value=False):
                    self.assertTrue(item_ed.select_item_by_id(target_iid))

                item_ed._var("値段").set("5555")
                self.assertTrue(item_ed.has_unapplied_draft())

                # 1. Search-hidden same-target jump resets _item_q & preserves draft without modal
                item_ed._item_q.set("__NO_SUCH_ITEM_XYZ__")
                self.assertFalse(item_ed.item_tree.exists(target_tree_iid))
                with mock.patch(
                    "item_config_ui.messagebox.askyesnocancel",
                    side_effect=self._fail_unexpected_modal("askyesnocancel"),
                ):
                    self.assertTrue(item_ed.select_item_by_id(target_iid))
                self.assertEqual(item_ed._item_q.get(), "")
                self.assertTrue(item_ed.item_tree.exists(target_tree_iid))
                self.assertEqual(item_ed.item_tree.selection(), (target_tree_iid,))
                self.assertEqual(item_ed._var("値段").get(), "5555")
                self.assertTrue(item_ed.has_unapplied_draft())

                # 2. Category-filtered same-target jump resets _item_cat & preserves draft without modal
                hiding_cat = next(
                    (
                        cat
                        for cat in ic.ITEM_FILTER_CATEGORIES
                        if cat != "全部"
                        and (
                            item_ed._item_cat.set(cat)
                            or item_ed._refresh_item_list()
                            or not item_ed.item_tree.exists(target_tree_iid)
                        )
                    ),
                    None,
                )
                self.assertIsNotNone(hiding_cat, "Expected at least one category that hides target item")
                self.assertFalse(item_ed.item_tree.exists(target_tree_iid))
                with mock.patch(
                    "item_config_ui.messagebox.askyesnocancel",
                    side_effect=self._fail_unexpected_modal("askyesnocancel"),
                ):
                    self.assertTrue(item_ed.select_item_by_id(target_iid))
                self.assertEqual(item_ed._item_cat.get(), "全部")
                self.assertTrue(item_ed.item_tree.exists(target_tree_iid))
                self.assertEqual(item_ed.item_tree.selection(), (target_tree_iid,))
                self.assertEqual(item_ed._var("値段").get(), "5555")
                self.assertTrue(item_ed.has_unapplied_draft())

                # 3. Derived-hidden diff-target jump resets _hide_derived and selects derived item
                item_ed._hide_derived.set(True)
                item_ed._refresh_item_list()
                derived_idx = next(
                    (i for i in range(len(item_rows)) if not item_ed.item_tree.exists(f"I:{i}")),
                    None,
                )
                self.assertIsNotNone(derived_idx, "Expected at least one derived item hidden by _hide_derived")
                derived_iid = item_rows[derived_idx].key
                derived_tree_iid = f"I:{derived_idx}"
                with mock.patch("item_config_ui.messagebox.askyesnocancel", return_value=False) as m_ask:
                    self.assertTrue(item_ed.select_item_by_id(derived_iid))
                    self.assertEqual(m_ask.call_count, 1)
                self.assertFalse(item_ed._hide_derived.get())
                self.assertTrue(item_ed.item_tree.exists(derived_tree_iid))
                self.assertEqual(item_ed.item_tree.selection(), (derived_tree_iid,))
            finally:
                app.destroy()


if __name__ == "__main__":
    unittest.main()
