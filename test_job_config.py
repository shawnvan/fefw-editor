"""Phase 1 regression tests for the Job (兵种与转职) editor:
- job_config.py (load, classify, edit, inferred metadata, MSBT shared-key fork, undo/restore, 3 export modes, G0 gate)
- person_config.py & game_assets.py linkage (unified Mod-first + live session sync, reserved icon hook)
- job_config_ui.py & mod_viewer.py GUI smoke test (with strict unexpected-modal failure guards)
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import tempfile
import time
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog
import unittest
from unittest import mock

import g0_plan
import game_assets as ga
import gamedata_bin as gb
import item_config as ic
import job_config as jc
from job_config_ui import JobConfigEditorFrame
import mod_project as mp
import mod_tool as mt
from mod_ui_theme import THEMES
import msbt
import person_config as pc

HERE = Path(__file__).resolve().parent
GAMEDATA = HERE / "GameData"
VAN_JOB = GAMEDATA / "Job.bin"
MYMOD_ROOT = HERE / "myMod" / "mods" / "我画猪猪-主Mod"


@unittest.skipUnless(VAN_JOB.is_file(), "GameData/Job.bin not present")
class TestJobConfigPhase1(unittest.TestCase):
    def test_load_vanilla_and_mymod_classification_and_inferred_markers(self) -> None:
        sess = jc.JobConfigSession(HERE, MYMOD_ROOT if MYMOD_ROOT.is_dir() else None)
        statuses = sess.all_job_statuses()
        self.assertEqual(len(statuses), 137)
        self.assertEqual(len(sess.field_defs()), 134)

        by_cat = {}
        for st in statuses:
            by_cat[st.category] = by_cat.get(st.category, 0) + 1
        self.assertEqual(by_cat["playable"], 63)
        self.assertEqual(by_cat["dismount"], 22)
        self.assertEqual(by_cat["enemy"], 51)
        self.assertEqual(by_cat["placeholder"], 1)

        # Official Chinese name & description loaded from CNzh/Job.msbt.zst
        self.assertTrue(sess.job_name("JID_闘士"))
        self.assertNotEqual(sess.job_name("JID_闘士"), "闘士")
        self.assertTrue(sess.job_help("JID_闘士"))

        # myMod's 7 不合格係数 modifications recognized
        if MYMOD_ROOT.is_dir():
            mod_rows = [st for st in statuses if st.origin_status == "mod_modified"]
            self.assertEqual(len(mod_rows), 7)
            self.assertIn("JID_鎧兵", {st.jid for st in mod_rows})

        # Unverified semantics explicitly marked as inferred
        for k in ("HP#4", "HP#6", "返還試験", "不合格係数"):
            self.assertIn(k, jc.INFERRED_FIELDS)
            self.assertIn("推断", jc.FIELD_LABELS_ZH[k])

        # Mount & support catalogs intact
        self.assertEqual(len(sess.support_group_names()), 8)
        self.assertEqual(len(sess.all_ride_ids()), 28)
        rinfo = sess.ride_info("RID_デフォルト騎馬")
        self.assertIsNotNone(rinfo)
        assert rinfo is not None
        self.assertEqual(rinfo["name"], "马")
        self.assertIn("JID_軽騎兵", rinfo["users"])

        # Reserved job icon placeholder degrades gracefully
        resolver = ga.GameAssetResolver(vanilla_root=HERE)
        self.assertIsNone(resolver.load_job_icon("JID_闘士", icon_name="闘士"))

    def test_edits_stats_weapons_skills_cc_refs_msbt_fork_undo_and_restore(self) -> None:
        iss = ic.ItemConfigSession(HERE)
        sess = jc.JobConfigSession(HERE, item_skill_session=iss)

        # 1. Bounds check & unknown enum preservation
        with self.assertRaisesRegex(ValueError, "超出范围"):
            sess.update_job_fields("JID_闘士", {"HP#6": 200})  # s8 max is 127
        with self.assertRaisesRegex(ValueError, "指向不存在的兵种"):
            sess.update_job_fields("JID_闘士", {"下級職": "JID_DOES_NOT_EXIST"})
        with self.assertRaisesRegex(ValueError, "需要字符串"):
            sess.update_job_fields("JID_闘士", {"下級職": None})

        # Unknown enum preserved
        sess.update_job_fields("JID_闘士", {"移動タイプ": 250, "系統": 77})
        self.assertEqual(sess.find_job_row("JID_闘士").values["移動タイプ"], 250)

        # 2. Batch stat op & asymmetric ref edit (must NOT touch partner's 上級職!)
        soldier_orig_hi = sess.find_job_row("JID_兵士").values["上級職"]
        sess.apply_stat_group_op("JID_闘士", "", delta=3)
        sess.update_job_fields(
            "JID_闘士",
            {
                "下級職": "JID_兵士",
                "剣": 3,
                "剣#2": 5,
                "共有１": 0,
                "所持スキル": ["SID_剣術ＬＶ１"],
                "味方スキル": ["SID_剣術ＬＶ２"],
                "敵軍スキル": ["SID_剣術ＬＶ１"],
                "味方猛撃スキル": [],
                "敵軍猛撃スキル": [],
                "戦技スキル": ["SID_踊る"],
                "属性スキル": ["SID_歩兵"],
                "マスタースキル": ["SID_攻撃の基本"],
                "CC必要条件": [["ディートリヒ篇", "1部"]],
                "CC秘匿条件": [["カイ篇", "1部"]],
                "CC禁止キャラ": ["PID_カイ"],
            },
        )
        self.assertEqual(sess.find_job_row("JID_兵士").values["上級職"], soldier_orig_hi)
        self.assertEqual(sess.job_status("JID_闘士").origin_status, "session_modified")

        # 3. Shared MSBT key detection & independent key forking
        shared_key = sess.find_job_row("JID_軽騎兵").values["名前"]
        users = sess.find_shared_text_users(shared_key, "名前")
        self.assertIn("JID_軽騎兵", users)
        self.assertIn("JID_軽騎兵下馬", users)
        orig_dm_name = sess.job_name("JID_軽騎兵下馬")

        new_key = sess.fork_job_text_label("JID_軽騎兵", "名前")
        self.assertNotEqual(new_key, shared_key)
        sess.set_job_text("JID_軽騎兵", "名前", "测试轻骑兵")
        self.assertEqual(sess.job_name("JID_軽騎兵"), "测试轻骑兵")
        self.assertEqual(sess.job_name("JID_軽騎兵下馬"), orig_dm_name)

        # 4. Sync with dismount partner
        partner, applied = sess.sync_with_dismount_partner("JID_軽騎兵", sections=("skills",))
        self.assertEqual(partner, "JID_軽騎兵下馬")
        self.assertIsInstance(applied, list)

        # 5. Undo & single-field restore
        self.assertTrue(sess.restore_field_vanilla("JID_闘士", "移動タイプ"))
        self.assertEqual(sess.find_job_row("JID_闘士").values["移動タイプ"], 1)
        self.assertTrue(sess.undo_job("JID_軽騎兵"))
        self.assertEqual(sess.find_job_row("JID_軽騎兵").values["名前"], shared_key)
        self.assertEqual(sess.job_name("JID_軽騎兵"), orig_dm_name)

    def test_three_export_modes_romfs_project_and_g0_gate(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)

            # A. RomFS export + Patch project export with ref + scalar + MSBT edits
            sess = jc.JobConfigSession(HERE)
            sess.update_job_fields("JID_闘士", {"HP": 31, "下級職": "JID_兵士", "不合格係数": -1})
            sess.fork_job_text_label("JID_軽騎兵", "名前")
            sess.set_job_text("JID_軽騎兵", "名前", "自定义轻骑")

            # Vanilla dir protection
            with self.assertRaisesRegex(ValueError, "禁止直接覆盖原版"):
                sess.export_romfs(HERE)

            romfs_out = tmp / "out_romfs"
            counts = sess.export_romfs(romfs_out)
            self.assertEqual(counts, {"gamedata": 1, "msg": 1, "removed": 0})
            exported_job = romfs_out / "romfs" / "GameData" / "Job.bin"
            self.assertTrue(exported_job.is_file())
            self.assertEqual(mt.verify_bin_bytes(exported_job.read_bytes()), [])

            # Reload exported RomFS mod and verify exact roundtrip + untouched 支援効果/乗り物
            reloaded = jc.JobConfigSession(HERE, romfs_out)
            self.assertEqual(reloaded.find_job_row("JID_闘士").values["HP"], 31)
            self.assertEqual(reloaded.find_job_row("JID_闘士").values["下級職"], "JID_兵士")
            self.assertEqual(reloaded.job_name("JID_軽騎兵"), "自定义轻骑")
            self.assertEqual(len(reloaded.support_group_names()), 8)
            self.assertEqual(len(reloaded.all_ride_ids()), 28)

            # Save back to RomFS Mod dir preserves unrelated companion files
            sentinel = romfs_out / "romfs" / "GameData" / "UNRELATED.txt"
            sentinel.write_text("keep-me", encoding="utf-8")
            reloaded.update_job_fields("JID_兵士", {"力": 12})
            rep = reloaded.save_to_mod_dir()
            self.assertFalse(rep["g0_synced"])
            self.assertFalse(reloaded.has_unsaved_changes())
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "keep-me")
            self.assertEqual(jc.JobConfigSession(HERE, romfs_out).find_job_row("JID_兵士").values["力"], 12)

            # Patch project export & rebuild
            proj_dir = tmp / "job_proj"
            rebuilt_dir = tmp / "rebuilt_romfs"
            man = sess.export_project(proj_dir, name="phase1-job-test")
            self.assertIn("Job.bin", man["gamedata_patches"])
            mp.build_mod(HERE, proj_dir, rebuilt_dir)
            rebuilt_raw = (rebuilt_dir / "GameData" / "Job.bin").read_bytes()
            self.assertEqual(mt.compare_raw_bin_structure(exported_job.read_bytes(), rebuilt_raw), [])

            # B. G0 Mod save: scalar edit succeeds & syncs plan/resources; ref edit MUST be blocked!
            if MYMOD_ROOT.is_dir():
                g0_copy = tmp / "g0_mod_copy"
                (g0_copy / "g0-data" / "GameData").mkdir(parents=True)
                shutil.copy2(MYMOD_ROOT / "resource-manifest.json", g0_copy / "resource-manifest.json")
                shutil.copy2(MYMOD_ROOT / "g0-data" / "resources.bin", g0_copy / "g0-data" / "resources.bin")
                shutil.copy2(MYMOD_ROOT / "g0-data" / "GameData" / "Job.bin", g0_copy / "g0-data" / "GameData" / "Job.bin")
                shutil.copy2(MYMOD_ROOT / "g0-data" / "GameData" / "Job.bin.plan", g0_copy / "g0-data" / "GameData" / "Job.bin.plan")

                g0_sess = jc.JobConfigSession(HERE, g0_copy)
                self.assertTrue(g0_sess.is_g0_mod())
                g0_sess.update_job_fields("JID_闘士", {"HP": 29})
                g0_rep = g0_sess.save_to_mod_dir()
                self.assertTrue(g0_rep["g0_synced"])
                self.assertEqual(mt.verify_bin_bytes((g0_copy / "g0-data" / "GameData" / "Job.bin").read_bytes()), [])

                # Now edit a ref field -> MUST raise G0NativeCompatibilityError advising RomFS export!
                before_bytes = (g0_copy / "g0-data" / "GameData" / "Job.bin").read_bytes()
                g0_sess.update_job_fields("JID_闘士", {"下級職": "JID_兵士"})
                with self.assertRaises(g0_plan.G0NativeCompatibilityError) as ctx:
                    g0_sess.save_to_mod_dir()
                self.assertIn("RomFS", str(ctx.exception))
                # Disk file must remain untouched on blocked G0 export
                self.assertEqual((g0_copy / "g0-data" / "GameData" / "Job.bin").read_bytes(), before_bytes)

    def test_person_editor_live_and_disk_job_linkage(self) -> None:
        # 1. Live in-memory linkage
        js = jc.JobConfigSession(HERE)
        ps = pc.PersonConfigSession(HERE, job_session=js)
        js.attach_companions(person_session=ps)

        js.fork_job_text_label("JID_軽騎兵", "名前")
        js.set_job_text("JID_軽騎兵", "名前", "联动轻骑兵")
        js.update_job_fields("JID_軽騎兵", {"ランク": 3, "性別": 2})
        ps.refresh_job_references()

        self.assertEqual(ps.job_name("JID_軽騎兵"), "联动轻骑兵")
        meta = ps.job_meta("JID_軽騎兵")
        self.assertEqual(meta["rank"], 3)
        self.assertEqual(meta["sex"], 2)
        self.assertEqual(meta["dismount_jid"], "JID_軽騎兵下馬")

        # Reverse references & character links
        links = js.find_job_character_links("JID_無職")
        self.assertTrue(links["default_job"] or links["pre_default"])
        refs = js.find_job_references("JID_闘士")
        ref_files = {h["file"] for h in refs}
        self.assertIn("Job.bin", ref_files)
        self.assertIn("AssetTable.bin", ref_files)

        # 2. Standalone disk-based Mod loading in PersonConfigSession
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td) / "romfs_mod"
            js.export_romfs(out_dir)
            ps_disk = pc.PersonConfigSession(HERE, out_dir)
            self.assertEqual(ps_disk.job_name("JID_軽騎兵"), "联动轻骑兵")
            self.assertEqual(ps_disk.job_meta("JID_軽騎兵")["rank"], 3)
            self.assertEqual(ps_disk.job_meta("JID_軽騎兵")["dismount_jid"], "JID_軽騎兵下馬")

    def test_job_config_gui_smoke_no_unexpected_modals(self) -> None:
        def _fail_modal(kind: str):
            def _inner(*args, **kwargs):
                raise AssertionError(f"Unexpected modal dialog ({kind}): args={args!r}")
            return _inner

        with (
            mock.patch.object(messagebox, "showerror", side_effect=_fail_modal("showerror")),
            mock.patch.object(messagebox, "showwarning", side_effect=_fail_modal("showwarning")),
            mock.patch.object(messagebox, "showinfo", side_effect=_fail_modal("showinfo")),
            mock.patch.object(messagebox, "askyesno", side_effect=_fail_modal("askyesno")),
            mock.patch.object(filedialog, "askdirectory", side_effect=_fail_modal("askdirectory")),
        ):
            root = tk.Tk()
            root.withdraw()
            try:
                status_msgs: list[str] = []
                changed_calls: list[int] = []
                ed = JobConfigEditorFrame(
                    root,
                    dict(THEMES["light"]),
                    status_msgs.append,
                    on_job_changed=lambda: changed_calls.append(1),
                )
                ed.pack(fill="both", expand=True)
                ed.load_session(HERE, MYMOD_ROOT if MYMOD_ROOT.is_dir() else None)
                root.update_idletasks()

                # Default filters hide dismount & enemy -> 63 playable rows shown
                self.assertEqual(len(ed.job_tree.get_children()), 63)

                # Show all -> 137 rows
                ed._show_dismount.set(True)
                ed._show_enemy.set(True)
                ed._refresh_job_list()
                self.assertEqual(len(ed.job_tree.get_children()), 137)

                # Select JID_軽騎兵, edit HP & Chinese name, apply, verify callback & undo
                self.assertTrue(ed.select_job_by_id("JID_軽騎兵"))
                root.update_idletasks()
                ed._stat_vars["HP"].set("35")
                ed._basic_vars["名前_text"].set("界面测试轻骑")
                self.assertTrue(ed._apply_current_form())
                self.assertTrue(ed.has_unsaved_changes())
                self.assertGreaterEqual(len(changed_calls), 1)
                self.assertEqual(ed.session.find_job_row("JID_軽騎兵").values["HP"], 35)
                self.assertEqual(ed.session.job_name("JID_軽騎兵"), "界面测试轻骑")

                # Switch to dismount partner
                ed._switch_to_dismount_partner()
                self.assertEqual(ed._cur_jid, "JID_軽騎兵下馬")

                # Undo back on JID_軽騎兵
                self.assertTrue(ed.select_job_by_id("JID_軽騎兵"))
                ed._undo_current_job()
                self.assertFalse(ed.has_unsaved_changes())
            finally:
                root.destroy()

    def test_mod_viewer_job_editor_integration_and_cross_jumps(self) -> None:
        import mod_viewer as mv

        def _fail_modal(kind: str):
            def _inner(*args, **kwargs):
                raise AssertionError(f"Unexpected modal dialog ({kind}): args={args!r}")
            return _inner

        with (
            mock.patch.object(messagebox, "showerror", side_effect=_fail_modal("showerror")),
            mock.patch.object(messagebox, "showwarning", side_effect=_fail_modal("showwarning")),
            mock.patch.object(messagebox, "showinfo", side_effect=_fail_modal("showinfo")),
            mock.patch.object(messagebox, "askyesno", side_effect=_fail_modal("askyesno")),
            mock.patch.object(filedialog, "askdirectory", side_effect=_fail_modal("askdirectory")),
        ):
            app = mv.ModViewerApp(
                vanilla_dir=HERE,
                mod_dir=MYMOD_ROOT if MYMOD_ROOT.is_dir() else None,
                initial_mode="job_edit",
            )
            app.withdraw()
            try:
                app.update_idletasks()
                self.assertIsNotNone(app._job_editor)
                assert app._job_editor is not None and app._job_editor.session is not None
                self.assertEqual(len(app._job_editor.session.jobs_table().rows), 137)

                # Open person editor so live linkage is active
                app._open_person_in_editor("PID_カイ")
                app.update_idletasks()
                self.assertIsNotNone(app._person_editor)
                assert app._person_editor is not None and app._person_editor.session is not None
                self.assertEqual(app._person_editor._cur_pid, "PID_カイ")

                # Jump back to job editor, fork & rename JID_軽騎兵 -> person editor sees it live!
                app._open_job_in_editor("JID_軽騎兵")
                app._job_editor._fork_text("名前")
                app._job_editor._basic_vars["名前_text"].set("工作台联动轻骑")
                self.assertTrue(app._job_editor._apply_current_form())
                self.assertEqual(app._person_editor.session.job_name("JID_軽騎兵"), "工作台联动轻骑")
                self.assertTrue(any("兵种与转职编辑器" in p for p in app._unsaved_editor_parts()))

                # Cross-jumps to skill & item editors
                app._open_skill_in_editor("SID_剣術ＬＶ１")
                app.update_idletasks()
                self.assertIsNotNone(app._skill_editor)

                app._open_item_in_editor("IID_鉄の剣")
                app.update_idletasks()
                self.assertIsNotNone(app._item_editor)
                assert app._item_editor is not None and app._item_editor._cur_item_idx is not None
                self.assertEqual(
                    app._item_editor.session.items_table().rows[app._item_editor._cur_item_idx].key,
                    "IID_鉄の剣",
                )

                # Undo job edit so unsaved list clears
                app._open_job_in_editor("JID_軽騎兵")
                app._job_editor._undo_current_job()
                self.assertEqual(app._unsaved_editor_parts(), [])
            finally:
                app.destroy()

    # ------------------------------------------------------------------
    # Round 1 Review Regression Tests (P1, P2, P3)
    # ------------------------------------------------------------------
    def test_p1_export_project_preserves_existing_modules_and_files(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td) / "multi_mod_proj"

            # Pre-populate project with an Item patch + custom asset + unrelated note
            iss = ic.ItemConfigSession(HERE)
            sword_idx = next(i for i, r in enumerate(iss.items_table().rows) if r.key == "IID_鉄の剣")
            iss.update_item_row(sword_idx, {"威力": 18})
            iss.export_project(proj, name="existing-multi-mod")

            asset_file = proj / "assets" / "romfs" / "custom_asset.txt"
            asset_file.parent.mkdir(parents=True, exist_ok=True)
            asset_file.write_text("keep-asset", encoding="utf-8")
            note_file = proj / "notes.txt"
            note_file.write_text("keep-note", encoding="utf-8")

            item_patch = proj / "patches" / "gamedata" / "Item.bin.patch.json"
            self.assertTrue(item_patch.is_file())
            item_patch_before = item_patch.read_bytes()

            # Export Job changes into the SAME project directory
            js = jc.JobConfigSession(HERE)
            js.update_job_fields("JID_闘士", {"HP": 36})
            js.fork_job_text_label("JID_軽騎兵", "名前", initial_text="工程轻骑")
            man = js.export_project(proj)

            # All existing files & patches must be preserved
            self.assertTrue(item_patch.is_file())
            self.assertEqual(item_patch.read_bytes(), item_patch_before)
            self.assertEqual(asset_file.read_text(encoding="utf-8"), "keep-asset")
            self.assertEqual(note_file.read_text(encoding="utf-8"), "keep-note")
            self.assertTrue((proj / "patches" / "gamedata" / "Job.bin.patch.json").is_file())
            self.assertTrue((proj / "patches" / "msg" / "CNzh" / "Job.msbt.zst.json").is_file())
            self.assertIn("Item.bin", man["gamedata_patches"])
            self.assertIn("Job.bin", man["gamedata_patches"])
            self.assertIn("CNzh/Job.msbt.zst", man["msg_patches"])
            self.assertIn("custom_asset.txt", man["asset_files"])

            # Rebuild full project and verify both Item & Job edits survived
            rebuilt = Path(td) / "rebuilt_multi"
            mp.build_mod(HERE, proj, rebuilt)
            re_job = jc.JobConfigSession(HERE, rebuilt)
            self.assertEqual(re_job.find_job_row("JID_闘士").values["HP"], 36)
            self.assertEqual(re_job.job_name("JID_軽騎兵"), "工程轻骑")
            re_item = gb.read_bin(rebuilt / "GameData" / "Item.bin").table("アイテム")
            assert re_item is not None
            sword_r = next(r for r in re_item.rows if r.key == "IID_鉄の剣")
            self.assertEqual(sword_r.values["威力"], 18)

    def test_p1_export_project_rejects_nonempty_unrecognized_dir(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            non_proj = Path(td) / "random_folder"
            non_proj.mkdir()
            note = non_proj / "notes.txt"
            note.write_text("important", encoding="utf-8")

            js = jc.JobConfigSession(HERE)
            js.update_job_fields("JID_闘士", {"HP": 36})
            with self.assertRaisesRegex(ValueError, "缺少 mod.json"):
                js.export_project(non_proj)
            self.assertEqual(note.read_text(encoding="utf-8"), "important")
            self.assertFalse((non_proj / "mod.json").exists())

    def test_p1_path_protection_blocks_vanilla_parent_symlink_and_romfs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            # Build a temp vanilla layout: game/romfs/GameData/Job.bin + CNzh/Job.msbt.zst
            van_game = tmp / "game"
            van_romfs = van_game / "romfs"
            (van_romfs / "GameData").mkdir(parents=True)
            shutil.copy2(VAN_JOB, van_romfs / "GameData" / "Job.bin")
            van_msg = HERE / "CNzh" / "Job.msbt.zst"
            if van_msg.is_file():
                (van_romfs / "CNzh").mkdir(parents=True)
                shutil.copy2(van_msg, van_romfs / "CNzh" / "Job.msbt.zst")
            orig_bytes = (van_romfs / "GameData" / "Job.bin").read_bytes()

            js = jc.JobConfigSession(van_game)
            js.update_job_fields("JID_闘士", {"HP": 43})

            # 1. Parent dir of vanilla romfs -> MUST be blocked (Scenario A from review!)
            with self.assertRaisesRegex(ValueError, "禁止"):
                js.export_romfs(van_game)
            self.assertEqual((van_romfs / "GameData" / "Job.bin").read_bytes(), orig_bytes)

            # 2. Vanilla romfs itself and GameData subdir -> MUST be blocked
            with self.assertRaisesRegex(ValueError, "禁止"):
                js.export_romfs(van_romfs)
            with self.assertRaisesRegex(ValueError, "禁止"):
                js.export_romfs(van_romfs / "GameData")
            self.assertEqual((van_romfs / "GameData" / "Job.bin").read_bytes(), orig_bytes)

            # 3. Hardlink / symlink to vanilla Job.bin inside an unrelated export folder -> MUST be blocked
            link_out = tmp / "sneaky_out" / "romfs" / "GameData"
            link_out.mkdir(parents=True)
            os.link(van_romfs / "GameData" / "Job.bin", link_out / "Job.bin")
            with self.assertRaisesRegex(ValueError, "禁止"):
                js.export_romfs(tmp / "sneaky_out")
            self.assertEqual((van_romfs / "GameData" / "Job.bin").read_bytes(), orig_bytes)

            # 4. Read-only RomFS configured via set_romfs_root -> MUST be blocked
            ro_parent = tmp / "ro_dump"
            ro_romfs = ro_parent / "romfs"
            (ro_romfs / "GameData").mkdir(parents=True)
            js.set_romfs_root(ro_romfs)
            with self.assertRaisesRegex(ValueError, "禁止"):
                js.export_romfs(ro_parent)
            with self.assertRaisesRegex(ValueError, "禁止"):
                js.export_romfs(ro_romfs)

    def test_p1_export_romfs_rejects_g0_mod_directory(self) -> None:
        if not MYMOD_ROOT.is_dir():
            self.skipTest("myMod G0 pack not present")
        with tempfile.TemporaryDirectory() as td:
            g0_copy = Path(td) / "g0_mod_copy"
            (g0_copy / "g0-data" / "GameData").mkdir(parents=True)
            shutil.copy2(MYMOD_ROOT / "resource-manifest.json", g0_copy / "resource-manifest.json")
            shutil.copy2(MYMOD_ROOT / "g0-data" / "resources.bin", g0_copy / "g0-data" / "resources.bin")
            shutil.copy2(MYMOD_ROOT / "g0-data" / "GameData" / "Job.bin", g0_copy / "g0-data" / "GameData" / "Job.bin")
            shutil.copy2(MYMOD_ROOT / "g0-data" / "GameData" / "Job.bin.plan", g0_copy / "g0-data" / "GameData" / "Job.bin.plan")

            before_job = (g0_copy / "g0-data" / "GameData" / "Job.bin").read_bytes()
            before_plan = (g0_copy / "g0-data" / "GameData" / "Job.bin.plan").read_bytes()
            before_res = (g0_copy / "g0-data" / "resources.bin").read_bytes()

            js = jc.JobConfigSession(HERE, g0_copy)
            js.update_job_fields("JID_闘士", {"下級職": "JID_兵士"})

            with self.assertRaisesRegex(ValueError, "G0 Mod"):
                js.export_romfs(g0_copy / "g0-data")
            with self.assertRaisesRegex(ValueError, "G0 Mod"):
                js.export_romfs(g0_copy)

            self.assertEqual((g0_copy / "g0-data" / "GameData" / "Job.bin").read_bytes(), before_job)
            self.assertEqual((g0_copy / "g0-data" / "GameData" / "Job.bin.plan").read_bytes(), before_plan)
            self.assertEqual((g0_copy / "g0-data" / "resources.bin").read_bytes(), before_res)

    def test_p1_unsaved_companion_refs_blocked_on_export_until_saved(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            iss = ic.ItemConfigSession(HERE)
            ps = pc.PersonConfigSession(HERE)
            js = jc.JobConfigSession(HERE, item_skill_session=iss, person_session=ps)

            # Clone a new Item, Skill, and Person ONLY in live memory (unsaved!)
            src_item_idx = next(i for i, r in enumerate(iss.items_table().rows) if r.key == "IID_鉄の剣")
            iss.clone_item_row(
                src_item_idx, "IID_TestUnsavedItem",
                new_name_label="MIID_TestUnsavedItem", new_name_zh="未保存道具",
            )
            src_skill_idx = next(i for i, r in enumerate(iss.skill_table().rows) if r.key == "SID_剣術ＬＶ１")
            iss.clone_skill_row(
                src_skill_idx, "SID_TestUnsavedSkill",
                new_name_label="MSID_TestUnsavedSkill", new_name_zh="未保存特技",
            )
            ps.clone_or_create_person(
                "PID_カイ", "PID_TestUnsavedPerson",
                name_zh="未保存角色", short_ident="TestUnsavedPerson",
            )

            # Editing against live companion sessions succeeds
            js.update_job_fields(
                "JID_闘士",
                {
                    "CC必要アイテム": "IID_TestUnsavedItem",
                    "所持スキル": ["SID_TestUnsavedSkill"],
                    "CC禁止キャラ": ["PID_TestUnsavedPerson"],
                },
            )

            # Export to RomFS & Project MUST fail because companion modules are unsaved on target
            romfs_out = tmp / "out_romfs"
            with self.assertRaisesRegex(ValueError, "IID_TestUnsavedItem"):
                js.export_romfs(romfs_out)
            self.assertFalse((romfs_out / "romfs" / "GameData" / "Job.bin").exists())

            proj_out = tmp / "out_proj"
            with self.assertRaisesRegex(ValueError, "未保存的新增条目"):
                js.export_project(proj_out)
            self.assertFalse((proj_out / "patches" / "gamedata" / "Job.bin.patch.json").exists())

            # Once companion modules ARE exported to the target RomFS & Project, Job export succeeds!
            iss.export_romfs(romfs_out / "romfs")
            ps.export_romfs(romfs_out / "romfs")
            counts = js.export_romfs(romfs_out)
            self.assertEqual(counts["gamedata"], 1)
            self.assertTrue((romfs_out / "romfs" / "GameData" / "Job.bin").is_file())

            iss.export_project(proj_out, name="linked-proj")
            ps.export_project(proj_out, name="linked-proj")
            man = js.export_project(proj_out, name="linked-proj")
            self.assertIn("Job.bin", man["gamedata_patches"])

    def test_p1_target_project_missing_companion_and_deleted_dep_not_historical(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            mod_dir = tmp / "source_mod"
            iss = ic.ItemConfigSession(HERE)
            src_item_idx = next(i for i, r in enumerate(iss.items_table().rows) if r.key == "IID_鉄の剣")
            iss.clone_item_row(
                src_item_idx, "IID_ModOnlyItem",
                new_name_label="MIID_ModOnlyItem", new_name_zh="模组专属道具",
            )
            iss.export_romfs(mod_dir / "romfs")

            js = jc.JobConfigSession(HERE, mod_dir)
            js.update_job_fields("JID_闘士", {"CC必要アイテム": "IID_ModOnlyItem"})
            js.save_to_mod_dir()

            # Reload from mod_dir where IID_ModOnlyItem exists on disk
            js2 = jc.JobConfigSession(HERE, mod_dir)

            # (a) Exporting to a separate project lacking Item.bin.patch.json MUST fail
            other_proj = tmp / "other_proj"
            with self.assertRaisesRegex(ValueError, "IID_ModOnlyItem"):
                js2.export_project(other_proj)

            # (b) Deleting Item.bin from mod_dir breaks a previously valid dependency ->
            # MUST raise ValueError (NOT silently downgraded to historical warning!)
            (mod_dir / "romfs" / "GameData" / "Item.bin").unlink()
            js2.update_job_fields("JID_闘士", {"HP": 39})
            with self.assertRaisesRegex(ValueError, "IID_ModOnlyItem"):
                js2.save_to_mod_dir()

    def test_p2_shared_text_fork_and_undo_preserves_other_job_edit(self) -> None:
        js = jc.JobConfigSession(HERE)
        shared_lbl = js.find_job_row("JID_軽騎兵").values["名前"]
        self.assertEqual(js.find_job_row("JID_軽騎兵下馬").values["名前"], shared_lbl)

        # Fork mounted job -> edit dismount job on original shared label -> undo mounted job
        js.fork_job_text_label("JID_軽騎兵", "名前")
        js.set_job_text("JID_軽騎兵下馬", "名前", "NEW")
        self.assertEqual(js.job_name("JID_軽騎兵下馬"), "NEW")

        self.assertTrue(js.undo_job("JID_軽騎兵"))
        # Dismount job's independent edit MUST survive!
        self.assertEqual(js.job_name("JID_軽騎兵下馬"), "NEW")
        self.assertEqual(js.find_job_row("JID_軽騎兵").values["名前"], shared_lbl)

    def test_p2_multiple_forks_and_restore_vanilla_prunes_orphans(self) -> None:
        js = jc.JobConfigSession(HERE)
        assert js.cur_msg_doc is not None
        orig_labels = set(js.cur_msg_doc.labels)

        k1 = js.fork_job_text_label("JID_軽騎兵", "名前", initial_text="分叉1")
        k2 = js.fork_job_text_label("JID_軽騎兵", "名前", initial_text="分叉2")
        self.assertNotEqual(k1, k2)
        self.assertNotIn(k1, js.cur_msg_doc.labels)
        k3 = js.fork_job_text_label("JID_軽騎兵", "名前", initial_text="分叉3")
        self.assertNotEqual(k2, k3)
        self.assertNotIn(k2, js.cur_msg_doc.labels)
        self.assertIn(k3, js.cur_msg_doc.labels)
        # Only 1 active custom label exists (earlier orphans pruned immediately)
        self.assertEqual(len(js.cur_msg_doc.labels), len(orig_labels) + 1)

        # Restore vanilla -> k3 must also be pruned and session must be completely clean!
        self.assertTrue(js.restore_job_vanilla("JID_軽騎兵"))
        self.assertNotIn(k3, js.cur_msg_doc.labels)
        self.assertEqual(set(js.cur_msg_doc.labels), orig_labels)
        self.assertFalse(js.dirty_msg)
        self.assertFalse(js.has_unsaved_changes())

    def test_p2_repeat_romfs_export_cleans_reverted_files_and_three_way_merges(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            # 1. Edit -> Export -> Undo -> Re-export removes stale Job.msbt.zst & Job.bin
            out1 = tmp / "repeat_romfs"
            js = jc.JobConfigSession(HERE)
            orig_name = js.job_name("JID_闘士")
            orig_hp = js.find_job_row("JID_闘士").values["HP"]

            js.set_job_text("JID_闘士", "名前", "TEMP")
            js.update_job_fields("JID_闘士", {"HP": 45})
            c1 = js.export_romfs(out1)
            self.assertEqual(c1, {"gamedata": 1, "msg": 1, "removed": 0})
            self.assertEqual(jc.JobConfigSession(HERE, out1).job_name("JID_闘士"), "TEMP")

            js.undo_job("JID_闘士")
            c2 = js.export_romfs(out1)
            self.assertEqual(c2, {"gamedata": 0, "msg": 0, "removed": 2})
            self.assertFalse((out1 / "romfs" / "GameData" / "Job.bin").exists())
            self.assertFalse((out1 / "romfs" / "Msg" / "CNzh" / "Job.msbt.zst").exists())
            re1 = jc.JobConfigSession(HERE, out1)
            self.assertEqual(re1.job_name("JID_闘士"), orig_name)
            self.assertEqual(re1.find_job_row("JID_闘士").values["HP"], orig_hp)

            # 2. Target dir already has another mod's non-conflicting Job.bin edit -> 3-way merge preserves it!
            out2 = tmp / "merge_romfs"
            other = jc.JobConfigSession(HERE)
            other.update_job_fields("JID_兵士", {"力": 22})
            other.export_romfs(out2)

            mine = jc.JobConfigSession(HERE)
            mine.update_job_fields("JID_闘士", {"HP": 47})
            mine.export_romfs(out2)
            merged = jc.JobConfigSession(HERE, out2)
            self.assertEqual(merged.find_job_row("JID_兵士").values["力"], 22)
            self.assertEqual(merged.find_job_row("JID_闘士").values["HP"], 47)

            # Undo mine & re-export -> JID_闘士 reverts to vanilla while other mod's JID_兵士.力=22 survives!
            mine.undo_job("JID_闘士")
            mine.export_romfs(out2)
            merged2 = jc.JobConfigSession(HERE, out2)
            self.assertEqual(merged2.find_job_row("JID_兵士").values["力"], 22)
            self.assertEqual(merged2.find_job_row("JID_闘士").values["HP"], orig_hp)

    def test_p2_gui_unapplied_draft_protection_and_atomic_apply(self) -> None:
        # Part A: backend atomic transaction rollback on apply_job_form_edits
        js = jc.JobConfigSession(HERE)
        orig_hp = js.find_job_row("JID_闘士").values["HP"]
        orig_name = js.job_name("JID_闘士")
        with self.assertRaisesRegex(ValueError, "指向不存在的兵种"):
            js.apply_job_form_edits(
                "JID_闘士",
                {"HP": 66, "下級職": "JID_DOES_NOT_EXIST"},
                name_text="不应生效的名字",
            )
        self.assertEqual(js.find_job_row("JID_闘士").values["HP"], orig_hp)
        self.assertEqual(js.job_name("JID_闘士"), orig_name)
        self.assertFalse(js.has_unsaved_changes())

        # Part B: GUI draft tracking, switch guard, _fork_text & non-overlapping quick op
        def _fail_modal(kind: str):
            def _inner(*args, **kwargs):
                raise AssertionError(f"Unexpected modal dialog ({kind}): args={args!r}")
            return _inner

        with (
            mock.patch.object(messagebox, "showerror", side_effect=_fail_modal("showerror")),
            mock.patch.object(messagebox, "showwarning", side_effect=_fail_modal("showwarning")),
            mock.patch.object(messagebox, "showinfo", side_effect=_fail_modal("showinfo")),
            mock.patch.object(messagebox, "askyesno", side_effect=_fail_modal("askyesno")),
            mock.patch.object(filedialog, "askdirectory", side_effect=_fail_modal("askdirectory")),
        ):
            root = tk.Tk()
            root.withdraw()
            try:
                ed = JobConfigEditorFrame(root, dict(THEMES["light"]), lambda _s: None)
                ed.pack(fill="both", expand=True)
                ed.load_session(HERE)
                root.update_idletasks()
                assert ed.session is not None

                self.assertTrue(ed.select_job_by_id("JID_闘士"))
                self.assertFalse(ed.has_unapplied_draft())

                # Edit HP without clicking Apply -> draft is tracked
                ed._stat_vars["HP"].set("77")
                self.assertTrue(ed.has_unapplied_draft())
                self.assertTrue(ed.has_unsaved_changes())

                # 1. Cancel on switch -> stay on JID_闘士 with HP draft intact
                with mock.patch.object(messagebox, "askyesnocancel", return_value=None) as m_cancel:
                    self.assertFalse(ed.select_job_by_id("JID_兵士"))
                    m_cancel.assert_called_once()
                self.assertEqual(ed._cur_jid, "JID_闘士")
                self.assertEqual(ed._stat_vars["HP"].get(), "77")
                self.assertTrue(ed.has_unapplied_draft())

                # 2. Type new Chinese name + click _fork_text -> preserves BOTH typed name & HP draft!
                ed._basic_vars["名前_text"].set("草稿斗士")
                ed._fork_text("名前")
                self.assertEqual(ed._basic_vars["名前_text"].get(), "草稿斗士")
                self.assertEqual(ed.session.job_name("JID_闘士"), "草稿斗士")
                self.assertEqual(ed._stat_vars["HP"].get(), "77")
                self.assertTrue(ed.has_unapplied_draft())

                # 3. Non-overlapping quick op (_apply_weapon_preset("magic")) preserves HP draft!
                ed._apply_weapon_preset("magic")
                self.assertEqual(ed._stat_vars["HP"].get(), "77")
                self.assertEqual(ed.session.find_job_row("JID_闘士").values["黒魔"], 0)
                self.assertTrue(ed.has_unapplied_draft())

                # 4. Yes on switch -> applies HP=77 and switches to JID_兵士 cleanly
                with mock.patch.object(messagebox, "askyesnocancel", return_value=True) as m_yes:
                    self.assertTrue(ed.select_job_by_id("JID_兵士"))
                    m_yes.assert_called_once()
                self.assertEqual(ed._cur_jid, "JID_兵士")
                self.assertEqual(ed.session.find_job_row("JID_闘士").values["HP"], 77)
                self.assertFalse(ed.has_unapplied_draft())

                # 5. No on switch -> discards draft on JID_兵士 and switches cleanly
                soldier_orig_hp = ed.session.find_job_row("JID_兵士").values["HP"]
                ed._stat_vars["HP"].set("88")
                self.assertTrue(ed.has_unapplied_draft())
                with mock.patch.object(messagebox, "askyesnocancel", return_value=False) as m_no:
                    self.assertTrue(ed.select_job_by_id("JID_闘士"))
                    m_no.assert_called_once()
                self.assertEqual(ed._cur_jid, "JID_闘士")
                self.assertEqual(ed.session.find_job_row("JID_兵士").values["HP"], soldier_orig_hp)
                self.assertFalse(ed.has_unapplied_draft())
            finally:
                root.destroy()

    def test_p3_consecutive_job_switch_performance_and_lazy_tab7(self) -> None:
        js = jc.JobConfigSession(HERE)
        # Warm up cached indices once
        w_links = js.find_job_character_links("JID_闘士")
        _ = js.find_job_references("JID_闘士", char_links=w_links)

        sample_jids = [
            "JID_闘士", "JID_軽騎兵", "JID_兵士", "JID_剣士", "JID_弓兵",
            "JID_修道士", "JID_盗賊", "JID_鎧兵", "JID_天馬騎士", "JID_竜騎士",
        ]
        per_job_ms: list[float] = []
        for jid in sample_jids:
            t0 = time.perf_counter()
            links = js.find_job_character_links(jid)
            refs = js.find_job_references(jid, char_links=links)
            dt_ms = (time.perf_counter() - t0) * 1000.0
            per_job_ms.append(dt_ms)
            self.assertIsInstance(refs, list)

        self.assertLess(max(per_job_ms), 100.0, f"Job switch data prep exceeded 100ms: {per_job_ms}")

        # Verify GUI Tab 7 lazy loading: switching jobs on Tab 0 does not populate Tab 7 until Tab 7 is selected
        def _fail_modal(kind: str):
            def _inner(*args, **kwargs):
                raise AssertionError(f"Unexpected modal dialog ({kind}): args={args!r}")
            return _inner

        with (
            mock.patch.object(messagebox, "showerror", side_effect=_fail_modal("showerror")),
            mock.patch.object(messagebox, "showwarning", side_effect=_fail_modal("showwarning")),
            mock.patch.object(messagebox, "showinfo", side_effect=_fail_modal("showinfo")),
            mock.patch.object(messagebox, "askyesno", side_effect=_fail_modal("askyesno")),
            mock.patch.object(messagebox, "askyesnocancel", side_effect=_fail_modal("askyesnocancel")),
            mock.patch.object(filedialog, "askdirectory", side_effect=_fail_modal("askdirectory")),
        ):
            root = tk.Tk()
            root.withdraw()
            try:
                ed = JobConfigEditorFrame(root, dict(THEMES["light"]), lambda _s: None)
                ed.pack(fill="both", expand=True)
                ed.load_session(HERE)
                root.update_idletasks()
                self.assertTrue(ed.select_job_by_id("JID_闘士"))
                # Tab 0 is active -> Tab 7 raw/refs trees are deferred (not yet loaded)
                self.assertEqual(len(ed.raw_tree.get_children()), 0)
                self.assertEqual(len(ed.refs_tree.get_children()), 0)

                # Switch to Tab 6 (全部字段与引用) -> loads on demand!
                ed.tabs.select(6)
                root.update_idletasks()
                self.assertEqual(len(ed.raw_tree.get_children()), 134)
                self.assertGreater(len(ed.refs_tree.get_children()), 0)
            finally:
                root.destroy()

    # ------------------------------------------------------------------
    # Round 2 Review Regression Tests (3 P1, 2 P2 -> 9 cases)
    # ------------------------------------------------------------------
    def test_r2_p1_project_with_full_job_bin_asset_preserves_and_rebuilds(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            proj = tmp / "asset_bin_proj"
            (proj / "assets" / "romfs" / "GameData").mkdir(parents=True)
            (proj / "mod.json").write_text(
                '{"schema": 1, "name": "asset-bin", "gamedata_patches": [], "terrain_patches": [], "msg_patches": [], "asset_files": ["GameData/Job.bin"], "asset_files_count": 1}\n',
                encoding="utf-8",
            )
            # Pre-seed full asset Job.bin where JID_兵士.力 = 22
            other = jc.JobConfigSession(HERE)
            orig_fighter_hp = other.find_job_row("JID_闘士").values["HP"]
            other.update_job_fields("JID_兵士", {"力": 22})
            (proj / "assets" / "romfs" / "GameData" / "Job.bin").write_bytes(gb.write_bin(other.cur_job))

            # Export our Job edit (JID_闘士.HP = 45) into the project and build
            mine = jc.JobConfigSession(HERE)
            mine.update_job_fields("JID_闘士", {"HP": 45})
            man = mine.export_project(proj)
            self.assertIn("Job.bin", man["gamedata_patches"])

            rebuilt1 = tmp / "rebuilt1"
            mp.build_mod(HERE, proj, rebuilt1)
            re1 = jc.JobConfigSession(HERE, rebuilt1)
            self.assertEqual(re1.find_job_row("JID_闘士").values["HP"], 45)
            self.assertEqual(re1.find_job_row("JID_兵士").values["力"], 22)

            # Undo our edit and re-export -> patch is cleanly removed and full asset remains active on rebuild!
            mine.undo_job("JID_闘士")
            man2 = mine.export_project(proj)
            self.assertNotIn("Job.bin", man2["gamedata_patches"])
            self.assertFalse((proj / "patches" / "gamedata" / "Job.bin.patch.json").exists())

            rebuilt2 = tmp / "rebuilt2"
            mp.build_mod(HERE, proj, rebuilt2)
            re2 = jc.JobConfigSession(HERE, rebuilt2)
            self.assertEqual(re2.find_job_row("JID_闘士").values["HP"], orig_fighter_hp)
            self.assertEqual(re2.find_job_row("JID_兵士").values["力"], 22)

    def test_r2_p1_project_with_full_job_msbt_asset_preserves_and_rebuilds(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            proj = tmp / "asset_msg_proj"
            (proj / "assets" / "romfs" / "Msg" / "CNzh").mkdir(parents=True)
            (proj / "mod.json").write_text(
                '{"schema": 1, "name": "asset-msg", "gamedata_patches": [], "terrain_patches": [], "msg_patches": [], "asset_files": ["Msg/CNzh/Job.msbt.zst"], "asset_files_count": 1}\n',
                encoding="utf-8",
            )
            # Pre-seed full asset Job.msbt.zst where JID_兵士 name = "OTHER"
            other = jc.JobConfigSession(HERE)
            orig_fighter_name = other.job_name("JID_闘士")
            other.set_job_text("JID_兵士", "名前", "OTHER")
            other_romfs = tmp / "other_romfs"
            other.export_romfs(other_romfs)
            shutil.copy2(
                other_romfs / "romfs" / "Msg" / "CNzh" / "Job.msbt.zst",
                proj / "assets" / "romfs" / "Msg" / "CNzh" / "Job.msbt.zst",
            )

            # Export our MSBT edit (JID_闘士 name = "MINE") into the project and build
            mine = jc.JobConfigSession(HERE)
            mine.set_job_text("JID_闘士", "名前", "MINE")
            man = mine.export_project(proj)
            self.assertIn("CNzh/Job.msbt.zst", man["msg_patches"])

            rebuilt1 = tmp / "rebuilt1"
            mp.build_mod(HERE, proj, rebuilt1)
            re1 = jc.JobConfigSession(HERE, rebuilt1)
            self.assertEqual(re1.job_name("JID_闘士"), "MINE")
            self.assertEqual(re1.job_name("JID_兵士"), "OTHER")

            # Undo our MSBT edit and re-export -> msg patch unlinked, full asset re-activates with "OTHER"!
            mine.undo_job("JID_闘士")
            man2 = mine.export_project(proj)
            self.assertNotIn("CNzh/Job.msbt.zst", man2["msg_patches"])
            self.assertFalse((proj / "patches" / "msg" / "CNzh" / "Job.msbt.zst.json").exists())

            rebuilt2 = tmp / "rebuilt2"
            mp.build_mod(HERE, proj, rebuilt2)
            re2 = jc.JobConfigSession(HERE, rebuilt2)
            self.assertEqual(re2.job_name("JID_闘士"), orig_fighter_name)
            self.assertEqual(re2.job_name("JID_兵士"), "OTHER")

    def test_r2_p1_repeat_romfs_export_undo_preserves_preexisting_identical_edits(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            # Case A: Pure identical edits (Mod A has HP=45 & "MINE"; Mod B makes same edits, exports, undoes, re-exports)
            out_a = tmp / "romfs_same_only"
            mod_a = jc.JobConfigSession(HERE)
            mod_a.update_job_fields("JID_闘士", {"HP": 45})
            mod_a.set_job_text("JID_闘士", "名前", "MINE")
            mod_a.export_romfs(out_a)

            mod_b = jc.JobConfigSession(HERE)
            mod_b.update_job_fields("JID_闘士", {"HP": 45})
            mod_b.set_job_text("JID_闘士", "名前", "MINE")
            mod_b.export_romfs(out_a)

            mod_b.undo_job("JID_闘士")
            c2 = mod_b.export_romfs(out_a)
            self.assertEqual(c2["removed"], 0)
            self.assertTrue((out_a / "romfs" / "GameData" / "Job.bin").is_file())
            self.assertTrue((out_a / "romfs" / "Msg" / "CNzh" / "Job.msbt.zst").is_file())
            re_a = jc.JobConfigSession(HERE, out_a)
            self.assertEqual(re_a.find_job_row("JID_闘士").values["HP"], 45)
            self.assertEqual(re_a.job_name("JID_闘士"), "MINE")

            # Case B: Mixed identical + own edit (Mod B also edits 力=15; undo reverts ONLY 力, preserving Mod A's HP=45 & "MINE")
            out_b = tmp / "romfs_mixed"
            mod_a.export_romfs(out_b)
            orig_str = jc.JobConfigSession(HERE).find_job_row("JID_闘士").values["力"]

            mod_b2 = jc.JobConfigSession(HERE)
            mod_b2.update_job_fields("JID_闘士", {"HP": 45, "力": 15})
            mod_b2.set_job_text("JID_闘士", "名前", "MINE")
            mod_b2.export_romfs(out_b)
            self.assertEqual(jc.JobConfigSession(HERE, out_b).find_job_row("JID_闘士").values["力"], 15)

            mod_b2.undo_job("JID_闘士")
            mod_b2.export_romfs(out_b)
            re_b = jc.JobConfigSession(HERE, out_b)
            self.assertEqual(re_b.find_job_row("JID_闘士").values["HP"], 45)
            self.assertEqual(re_b.job_name("JID_闘士"), "MINE")
            self.assertEqual(re_b.find_job_row("JID_闘士").values["力"], orig_str)

    def test_r2_p1_repeat_project_export_undo_preserves_preexisting_identical_edits(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            proj = tmp / "proj_same"
            mod_a = jc.JobConfigSession(HERE)
            mod_a.update_job_fields("JID_闘士", {"HP": 45})
            mod_a.set_job_text("JID_闘士", "名前", "MINE")
            mod_a.export_project(proj, name="mod-a")

            mod_b = jc.JobConfigSession(HERE)
            mod_b.update_job_fields("JID_闘士", {"HP": 45})
            mod_b.set_job_text("JID_闘士", "名前", "MINE")
            mod_b.export_project(proj)

            mod_b.undo_job("JID_闘士")
            man2 = mod_b.export_project(proj)
            self.assertIn("Job.bin", man2["gamedata_patches"])
            self.assertIn("CNzh/Job.msbt.zst", man2["msg_patches"])
            self.assertTrue((proj / "patches" / "gamedata" / "Job.bin.patch.json").is_file())
            self.assertTrue((proj / "patches" / "msg" / "CNzh" / "Job.msbt.zst.json").is_file())

            rebuilt = tmp / "rebuilt_same"
            mp.build_mod(HERE, proj, rebuilt)
            re = jc.JobConfigSession(HERE, rebuilt)
            self.assertEqual(re.find_job_row("JID_闘士").values["HP"], 45)
            self.assertEqual(re.job_name("JID_闘士"), "MINE")

    def test_r2_p1_g0_incomplete_without_manifest_blocks_save(self) -> None:
        if not MYMOD_ROOT.is_dir():
            self.skipTest("myMod G0 pack not present")
        with tempfile.TemporaryDirectory() as td:
            g0_partial = Path(td) / "g0_no_manifest" / "g0-data"
            (g0_partial / "GameData").mkdir(parents=True)
            shutil.copy2(MYMOD_ROOT / "g0-data" / "resources.bin", g0_partial / "resources.bin")
            shutil.copy2(MYMOD_ROOT / "g0-data" / "GameData" / "Job.bin", g0_partial / "GameData" / "Job.bin")
            shutil.copy2(MYMOD_ROOT / "g0-data" / "GameData" / "Job.bin.plan", g0_partial / "GameData" / "Job.bin.plan")
            before_job = (g0_partial / "GameData" / "Job.bin").read_bytes()

            js = jc.JobConfigSession(HERE, g0_partial)
            js.update_job_fields("JID_闘士", {"下級職": "JID_兵士"})
            with self.assertRaisesRegex(ValueError, "resource-manifest.json"):
                js.save_to_mod_dir()
            self.assertEqual((g0_partial / "GameData" / "Job.bin").read_bytes(), before_job)

    def test_r2_p1_symlinked_gamedata_to_g0_blocks_exports(self) -> None:
        if not MYMOD_ROOT.is_dir():
            self.skipTest("myMod G0 pack not present")
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            g0_copy = tmp / "g0_pack"
            (g0_copy / "g0-data" / "GameData").mkdir(parents=True)
            shutil.copy2(MYMOD_ROOT / "resource-manifest.json", g0_copy / "resource-manifest.json")
            shutil.copy2(MYMOD_ROOT / "g0-data" / "resources.bin", g0_copy / "g0-data" / "resources.bin")
            shutil.copy2(MYMOD_ROOT / "g0-data" / "GameData" / "Job.bin", g0_copy / "g0-data" / "GameData" / "Job.bin")
            shutil.copy2(MYMOD_ROOT / "g0-data" / "GameData" / "Job.bin.plan", g0_copy / "g0-data" / "GameData" / "Job.bin.plan")
            before_job = (g0_copy / "g0-data" / "GameData" / "Job.bin").read_bytes()

            # Ordinary-looking RomFS folder whose GameData subdir symlinks into g0-data/GameData
            sneaky_romfs = tmp / "normal_romfs"
            (sneaky_romfs / "romfs").mkdir(parents=True)
            os.symlink(g0_copy / "g0-data" / "GameData", sneaky_romfs / "romfs" / "GameData")

            js = jc.JobConfigSession(HERE)
            js.update_job_fields("JID_闘士", {"下級職": "JID_兵士"})

            with self.assertRaisesRegex(ValueError, "G0"):
                js.export_romfs(sneaky_romfs)
            with self.assertRaisesRegex(ValueError, "G0"):
                js.export_romfs(sneaky_romfs / "romfs")
            with self.assertRaisesRegex(ValueError, "G0"):
                js.save_to_mod_dir(sneaky_romfs / "romfs")
            self.assertEqual((g0_copy / "g0-data" / "GameData" / "Job.bin").read_bytes(), before_job)

    def test_r2_p2_quick_op_discard_draft_restores_widgets_before_cancel_or_save(self) -> None:
        def _fail_modal(kind: str):
            def _inner(*args, **kwargs):
                raise AssertionError(f"Unexpected modal dialog ({kind}): args={args!r}")
            return _inner

        with (
            mock.patch.object(messagebox, "showerror", side_effect=_fail_modal("showerror")),
            mock.patch.object(messagebox, "showwarning", side_effect=_fail_modal("showwarning")),
            mock.patch.object(messagebox, "showinfo", side_effect=_fail_modal("showinfo")),
            mock.patch.object(messagebox, "askyesno", side_effect=_fail_modal("askyesno")),
            mock.patch.object(filedialog, "askdirectory", side_effect=_fail_modal("askdirectory")),
        ):
            root = tk.Tk()
            root.withdraw()
            try:
                ed = JobConfigEditorFrame(root, dict(THEMES["light"]), lambda _s: None)
                ed.pack(fill="both", expand=True)
                ed.load_session(HERE)
                root.update_idletasks()
                assert ed.session is not None

                self.assertTrue(ed.select_job_by_id("JID_闘士"))
                orig_hp = ed.session.find_job_row("JID_闘士").values["HP"]

                # Type unapplied HP=77, trigger quick stat op -> choose No (discard) -> Cancel integer dialog
                ed._stat_vars["HP"].set("77")
                self.assertTrue(ed.has_unapplied_draft())
                with (
                    mock.patch.object(messagebox, "askyesnocancel", return_value=False) as m_disc,
                    mock.patch.object(simpledialog, "askinteger", return_value=None) as m_int,
                ):
                    ed._quick_stat_op("add")
                    m_disc.assert_called_once()
                    m_int.assert_called_once()

                # Widget MUST be restored to original HP, not left holding stale "77"!
                self.assertEqual(ed._stat_vars["HP"].get(), str(orig_hp))
                self.assertEqual(ed.session.find_job_row("JID_闘士").values["HP"], orig_hp)
                self.assertFalse(ed.has_unapplied_draft())
                self.assertFalse(ed.has_unsaved_changes())

                # Subsequent Apply & Export must NOT resurrect the discarded 77
                self.assertTrue(ed._apply_current_form())
                self.assertEqual(ed.session.find_job_row("JID_闘士").values["HP"], orig_hp)
                with tempfile.TemporaryDirectory() as td:
                    out_dir = Path(td) / "clean_export"
                    counts = ed.session.export_romfs(out_dir)
                    self.assertEqual(counts, {"gamedata": 0, "msg": 0, "removed": 0})
            finally:
                root.destroy()

    def test_r2_p2_manual_treeview_select_apply_draft_stays_on_target_job(self) -> None:
        def _fail_modal(kind: str):
            def _inner(*args, **kwargs):
                raise AssertionError(f"Unexpected modal dialog ({kind}): args={args!r}")
            return _inner

        def _drain_tk_events(r: tk.Tk) -> None:
            import _tkinter
            r.update_idletasks()
            for _ in range(100):
                if not r.tk.dooneevent(_tkinter.ALL_EVENTS | _tkinter.DONT_WAIT):
                    break
            r.update_idletasks()

        with (
            mock.patch.object(messagebox, "showerror", side_effect=_fail_modal("showerror")),
            mock.patch.object(messagebox, "showwarning", side_effect=_fail_modal("showwarning")),
            mock.patch.object(messagebox, "showinfo", side_effect=_fail_modal("showinfo")),
            mock.patch.object(messagebox, "askyesno", side_effect=_fail_modal("askyesno")),
            mock.patch.object(filedialog, "askdirectory", side_effect=_fail_modal("askdirectory")),
        ):
            root = tk.Tk()
            root.withdraw()
            try:
                ed = JobConfigEditorFrame(root, dict(THEMES["light"]), lambda _s: None)
                ed.pack(fill="both", expand=True)
                ed.load_session(HERE)
                _drain_tk_events(root)
                assert ed.session is not None

                self.assertTrue(ed.select_job_by_id("JID_闘士"))
                _drain_tk_events(root)

                # Enter unapplied draft HP=77 on JID_闘士
                ed._stat_vars["HP"].set("77")
                self.assertTrue(ed.has_unapplied_draft())

                # Simulate real Treeview manual selection of JID_兵士 and choose Yes (apply first)
                with mock.patch.object(messagebox, "askyesnocancel", return_value=True) as m_apply:
                    ed.job_tree.selection_set("JID_兵士")
                    ed.job_tree.focus("JID_兵士")
                    ed.job_tree.event_generate("<<TreeviewSelect>>")
                    _drain_tk_events(root)
                    m_apply.assert_called_once()

                # After full non-blocking Tk event queue drain, JID_闘士 is applied AND editor stays on JID_兵士!
                self.assertEqual(ed.session.find_job_row("JID_闘士").values["HP"], 77)
                self.assertEqual(ed._cur_jid, "JID_兵士")
                self.assertEqual(ed.job_tree.selection(), ("JID_兵士",))
                self.assertFalse(ed.has_unapplied_draft())
            finally:
                root.destroy()

    # ------------------------------------------------------------------
    # Round 3 Review Regression Tests (1 P1 MSBT args, 1 P2 baseline -> 7 cases)
    # ------------------------------------------------------------------
    def _make_arg_tagged_job_msbt(self) -> msbt.MsbtDocument:
        van_msg = HERE / "CNzh" / "Job.msbt.zst"
        self.assertTrue(van_msg.is_file(), "CNzh/Job.msbt.zst not present")
        doc = msbt.load_doc(str(van_msg))
        doc.set_segments("MJID_H_Soldier", ["属性+", 0, "点"])
        doc.set_segments("MJID_H_Archer", ["字面{0}与参数", 0, "点"])
        doc.set_text("MJID_H_SwordFighter", "纯字面{0}不转义", encode_args=False)
        return doc

    def _assert_arg_tagged_entries_intact(self, doc: msbt.MsbtDocument) -> None:
        t, arg_l, arg_s = msbt.read_doc_arg_data(doc, replace_tilde=False)
        self.assertIn("MJID_H_Soldier", arg_l)
        self.assertEqual(arg_s.get("MJID_H_Soldier"), ["属性+", 0, "点"])
        self.assertEqual(t.get("MJID_H_Soldier"), "属性+{0}点")

        self.assertIn("MJID_H_Archer", arg_l)
        self.assertEqual(arg_s.get("MJID_H_Archer"), ["字面{0}与参数", 0, "点"])
        self.assertEqual(t.get("MJID_H_Archer"), "字面{0}与参数{0}点")

        self.assertNotIn("MJID_H_SwordFighter", arg_l)
        self.assertEqual(t.get("MJID_H_SwordFighter"), "纯字面{0}不转义")

    def test_r3_p1_romfs_preserves_arg_tagged_help_and_mixed_braces_on_other_job_edit(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td) / "romfs_args"
            msg_path = out_dir / "romfs" / "Msg" / "CNzh" / "Job.msbt.zst"
            msg_path.parent.mkdir(parents=True, exist_ok=True)
            msbt.save_doc(self._make_arg_tagged_job_msbt(), str(msg_path))

            # Only edit JID_闘士 name, then export to the same RomFS directory
            js = jc.JobConfigSession(HERE)
            js.set_job_text("JID_闘士", "名前", "新斗士R3")
            js.export_romfs(out_dir)

            out_doc = msbt.load_doc(str(msg_path))
            self._assert_arg_tagged_entries_intact(out_doc)
            re_sess = jc.JobConfigSession(HERE, out_dir)
            self.assertEqual(re_sess.job_name("JID_闘士"), "新斗士R3")
            self.assertEqual(re_sess.job_help("JID_兵士"), "属性+{0}点")

    def test_r3_p1_project_full_msbt_asset_with_arg_tags_rebuilds_losslessly(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            proj = tmp / "proj_asset_args"
            asset_msg = proj / "assets" / "romfs" / "Msg" / "CNzh" / "Job.msbt.zst"
            asset_msg.parent.mkdir(parents=True, exist_ok=True)
            msbt.save_doc(self._make_arg_tagged_job_msbt(), str(asset_msg))
            (proj / "mod.json").write_text(
                '{"schema": 1, "name": "asset-args", "gamedata_patches": [], "terrain_patches": [], "msg_patches": [], "asset_files": ["Msg/CNzh/Job.msbt.zst"], "asset_files_count": 1}\n',
                encoding="utf-8",
            )

            js = jc.JobConfigSession(HERE)
            js.set_job_text("JID_闘士", "名前", "工程斗士R3")
            js.export_project(proj)

            rebuilt = tmp / "rebuilt_asset_args"
            mp.build_mod(HERE, proj, rebuilt)
            out_doc = msbt.load_doc(str(rebuilt / "Msg" / "CNzh" / "Job.msbt.zst"))
            self._assert_arg_tagged_entries_intact(out_doc)
            self.assertEqual(jc.JobConfigSession(HERE, rebuilt).job_name("JID_闘士"), "工程斗士R3")

    def test_r3_p1_project_existing_arg_patch_merges_preserving_arg_and_literal_braces(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            proj = tmp / "proj_patch_args"
            patch_p = proj / "patches" / "msg" / "CNzh" / "Job.msbt.zst.json"
            patch_p.parent.mkdir(parents=True, exist_ok=True)

            van_doc = msbt.load_doc(str(HERE / "CNzh" / "Job.msbt.zst"))
            vt, va, vs = msbt.read_doc_arg_data(van_doc, replace_tilde=False)
            mt_d, ma_d, ms_d = msbt.read_doc_arg_data(self._make_arg_tagged_job_msbt(), replace_tilde=False)
            existing_patch = msbt.build_arg_diff_patch(vt, va, vs, mt_d, ma_d, ms_d)
            assert existing_patch is not None
            patch_p.write_text(json.dumps(existing_patch, ensure_ascii=False, indent=2), encoding="utf-8")
            (proj / "mod.json").write_text(
                '{"schema": 1, "name": "patch-args", "gamedata_patches": [], "terrain_patches": [], "msg_patches": ["CNzh/Job.msbt.zst"], "asset_files": [], "asset_files_count": 0}\n',
                encoding="utf-8",
            )

            js = jc.JobConfigSession(HERE)
            js.set_job_text("JID_闘士", "名前", "合并斗士R3")
            js.export_project(proj)

            rebuilt = tmp / "rebuilt_patch_args"
            mp.build_mod(HERE, proj, rebuilt)
            out_doc = msbt.load_doc(str(rebuilt / "Msg" / "CNzh" / "Job.msbt.zst"))
            self._assert_arg_tagged_entries_intact(out_doc)
            self.assertEqual(jc.JobConfigSession(HERE, rebuilt).job_name("JID_闘士"), "合并斗士R3")

    def test_r3_p1_fork_and_undo_arg_tagged_job_text_preserves_arg_tags(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mod_dir = Path(td) / "arg_mod"
            msg_p = mod_dir / "romfs" / "Msg" / "CNzh" / "Job.msbt.zst"
            msg_p.parent.mkdir(parents=True, exist_ok=True)
            doc = msbt.load_doc(str(HERE / "CNzh" / "Job.msbt.zst"))
            doc.set_segments("MJID_H_LightKnight", ["骑乘字面{0}：", 0, "点"])
            msbt.save_doc(doc, str(msg_p))

            js = jc.JobConfigSession(HERE, mod_dir)
            assert js.cur_msg_doc is not None
            self.assertEqual(js.job_help("JID_軽騎兵"), "骑乘字面{0}：{0}点")

            # Fork without changing text -> preserves exact arg segments & literal braces!
            new_lbl = js.fork_job_text_label("JID_軽騎兵", "ヘルプ")
            self.assertTrue(js.cur_msg_doc.label_has_arg_tag(new_lbl))
            _t, _al, segs = msbt.read_doc_arg_data(js.cur_msg_doc, replace_tilde=False)
            self.assertEqual(segs.get(new_lbl), ["骑乘字面{0}：", 0, "点"])

            # Edit forked label then undo -> orphan pruned, shared baseline arg tags intact, clean session
            js.set_job_text("JID_軽騎兵", "ヘルプ", "临时说明")
            self.assertTrue(js.undo_job("JID_軽騎兵"))
            self.assertNotIn(new_lbl, js.cur_msg_doc.labels)
            self.assertFalse(js.dirty_msg)
            self.assertTrue(js.cur_msg_doc.label_has_arg_tag("MJID_H_LightKnight"))
            _t2, _al2, segs2 = msbt.read_doc_arg_data(js.cur_msg_doc, replace_tilde=False)
            self.assertEqual(segs2.get("MJID_H_LightKnight"), ["骑乘字面{0}：", 0, "点"])

            # Edit shared label directly then undo -> restores exact original arg segments!
            js.set_job_text("JID_軽騎兵", "ヘルプ", "覆盖无参数")
            self.assertTrue(js.undo_job("JID_軽騎兵"))
            self.assertFalse(js.dirty_msg)
            _t3, _al3, segs3 = msbt.read_doc_arg_data(js.cur_msg_doc, replace_tilde=False)
            self.assertEqual(segs3.get("MJID_H_LightKnight"), ["骑乘字面{0}：", 0, "点"])

    def test_r3_p2_unwarmed_cache_deleted_mod_item_blocks_save(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mod_dir = Path(td) / "mod_del_item"
            iss = ic.ItemConfigSession(HERE)
            src_idx = next(i for i, r in enumerate(iss.items_table().rows) if r.key == "IID_鉄の剣")
            iss.clone_item_row(
                src_idx, "IID_ModOnlyR3",
                new_name_label="MIID_ModOnlyR3", new_name_zh="三轮专属道具",
            )
            iss.export_romfs(mod_dir / "romfs")

            js_setup = jc.JobConfigSession(HERE, mod_dir)
            js_setup.update_job_fields("JID_闘士", {"CC必要アイテム": "IID_ModOnlyR3"})
            js_setup.save_to_mod_dir()

            # Fresh session with UNWARMED UI caches -> delete Item.bin -> edit HP -> save MUST fail!
            js = jc.JobConfigSession(HERE, mod_dir)
            self.assertIsNone(js._fallback_items)
            (mod_dir / "romfs" / "GameData" / "Item.bin").unlink()
            js.update_job_fields("JID_闘士", {"HP": 39})
            with self.assertRaisesRegex(ValueError, "IID_ModOnlyR3"):
                js.save_to_mod_dir()

    def test_r3_p2_unwarmed_cache_deleted_mod_skill_and_person_block_save(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            # 1. Deleted Mod-only Skill without warming cache
            mod_sk = tmp / "mod_del_skill"
            iss = ic.ItemConfigSession(HERE)
            sk_idx = next(i for i, r in enumerate(iss.skill_table().rows) if r.key == "SID_剣術ＬＶ１")
            iss.clone_skill_row(
                sk_idx, "SID_ModOnlyR3",
                new_name_label="MSID_ModOnlyR3", new_name_zh="三轮专属特技",
            )
            iss.export_romfs(mod_sk / "romfs")
            js_sk_setup = jc.JobConfigSession(HERE, mod_sk)
            js_sk_setup.update_job_fields("JID_闘士", {"所持スキル": ["SID_ModOnlyR3"]})
            js_sk_setup.save_to_mod_dir()

            js_sk = jc.JobConfigSession(HERE, mod_sk)
            self.assertIsNone(js_sk._fallback_skills)
            (mod_sk / "romfs" / "GameData" / "Skill.bin").unlink()
            js_sk.update_job_fields("JID_闘士", {"HP": 40})
            with self.assertRaisesRegex(ValueError, "SID_ModOnlyR3"):
                js_sk.save_to_mod_dir()

            # 2. Deleted Mod-only Person without warming cache
            mod_ps = tmp / "mod_del_person"
            ps = pc.PersonConfigSession(HERE)
            ps.clone_or_create_person(
                "PID_カイ", "PID_ModOnlyR3",
                name_zh="三轮专属角色", short_ident="ModOnlyR3",
            )
            ps.export_romfs(mod_ps / "romfs")
            js_ps_setup = jc.JobConfigSession(HERE, mod_ps)
            js_ps_setup.update_job_fields("JID_闘士", {"CC禁止キャラ": ["PID_ModOnlyR3"]})
            js_ps_setup.save_to_mod_dir()

            js_ps = jc.JobConfigSession(HERE, mod_ps)
            self.assertIsNone(js_ps._fallback_persons)
            (mod_ps / "romfs" / "GameData" / "Person.bin").unlink()
            js_ps.update_job_fields("JID_闘士", {"HP": 41})
            with self.assertRaisesRegex(ValueError, "PID_ModOnlyR3"):
                js_ps.save_to_mod_dir()

    def test_r3_p2_preexisting_broken_baseline_ref_still_allowed_as_historical_warning(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mod_dir = Path(td) / "mod_hist_broken"
            gd_dir = mod_dir / "romfs" / "GameData"
            gd_dir.mkdir(parents=True)
            bf = gb.read_bin(VAN_JOB)
            jt = bf.table("兵種")
            assert jt is not None
            fighter = next(r for r in jt.rows if r.key == "JID_闘士")
            fighter.values["CC必要アイテム"] = "IID_PreExistingBrokenR3"
            (gd_dir / "Job.bin").write_bytes(gb.write_bin(bf))

            js = jc.JobConfigSession(HERE, mod_dir)
            js.update_job_fields("JID_兵士", {"HP": 41})
            rep = js.save_to_mod_dir()
            self.assertTrue(any("IID_PreExistingBrokenR3" in w for w in rep["historical_warnings"]))
            self.assertEqual(jc.JobConfigSession(HERE, mod_dir).find_job_row("JID_兵士").values["HP"], 41)

    # ------------------------------------------------------------------
    # Round 4 Review Regression Tests (R4-01 .. R4-06)
    # ------------------------------------------------------------------
    def _sample_non_arg_control_blob(self) -> bytes:
        battle_msg = HERE / "CNzh" / "0_ISM_Battle.msbt.zst"
        if battle_msg.is_file():
            bdoc = msbt.load_doc(str(battle_msg))
            for lbl, idx in bdoc.labels.items():
                if 0 <= idx < len(bdoc.txt_entries):
                    blob = bytes(bdoc.txt_entries[idx])
                    if b"\x0e" in blob:
                        try:
                            msbt.split_utf8_arg_segments(blob)
                        except ValueError:
                            return blob
        # Fallback synthetic UTF-8 non-arg control tag entry
        return "先试着".encode("utf-8") + b"\x0e\x00\x03\x02\x00\x01\x00" + "移动到敌人附近吧。".encode("utf-8") + b"\x00"

    def test_r4_01_project_full_msbt_asset_non_arg_control_tag_byte_exact(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            ctrl_blob = self._sample_non_arg_control_blob()
            proj = tmp / "proj_ctrl_asset"
            asset_msg = proj / "assets" / "romfs" / "Msg" / "CNzh" / "Job.msbt.zst"
            asset_msg.parent.mkdir(parents=True, exist_ok=True)
            doc = msbt.load_doc(str(HERE / "CNzh" / "Job.msbt.zst"))
            doc._set_blob("MJID_H_Soldier", ctrl_blob)
            msbt.save_doc(doc, str(asset_msg))
            (proj / "mod.json").write_text(
                '{"schema": 1, "name": "ctrl-asset", "gamedata_patches": [], "terrain_patches": [], "msg_patches": [], "asset_files": ["Msg/CNzh/Job.msbt.zst"], "asset_files_count": 1}\n',
                encoding="utf-8",
            )

            js = jc.JobConfigSession(HERE)
            orig_fighter_name = js.job_name("JID_闘士")
            js.set_job_text("JID_闘士", "名前", "控制标签测试斗士")
            js.export_project(proj)

            rebuilt1 = tmp / "rebuilt_ctrl1"
            mp.build_mod(HERE, proj, rebuilt1)
            out_doc1 = msbt.load_doc(str(rebuilt1 / "Msg" / "CNzh" / "Job.msbt.zst"))
            self.assertEqual(bytes(out_doc1.txt_entries[out_doc1.labels["MJID_H_Soldier"]]), ctrl_blob)
            self.assertEqual(jc.JobConfigSession(HERE, rebuilt1).job_name("JID_闘士"), "控制标签测试斗士")

            # Undo and re-export -> template patch cleaned up and original asset bytes still win on build!
            js.undo_job("JID_闘士")
            js.export_project(proj)
            self.assertFalse((proj / "patches" / "msg" / "CNzh" / "Job.msbt.zst.json").exists())
            self.assertFalse((proj / "templates" / "Msg" / "CNzh" / "Job.msbt.zst").exists())
            rebuilt2 = tmp / "rebuilt_ctrl2"
            mp.build_mod(HERE, proj, rebuilt2)
            out_doc2 = msbt.load_doc(str(rebuilt2 / "Msg" / "CNzh" / "Job.msbt.zst"))
            self.assertEqual(bytes(out_doc2.txt_entries[out_doc2.labels["MJID_H_Soldier"]]), ctrl_blob)
            self.assertEqual(jc.JobConfigSession(HERE, rebuilt2).job_name("JID_闘士"), orig_fighter_name)

    def test_r4_02_project_existing_template_patch_with_control_tag_merges_byte_exact(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            ctrl_blob = self._sample_non_arg_control_blob()
            proj = tmp / "proj_existing_tpl"
            tpl_p = proj / "templates" / "Msg" / "CNzh" / "Job.msbt.zst"
            patch_p = proj / "patches" / "msg" / "CNzh" / "Job.msbt.zst.json"
            tpl_p.parent.mkdir(parents=True, exist_ok=True)
            patch_p.parent.mkdir(parents=True, exist_ok=True)

            doc = msbt.load_doc(str(HERE / "CNzh" / "Job.msbt.zst"))
            doc._set_blob("MJID_H_Soldier", ctrl_blob)
            doc.set_text("MJID_Archer", "原模板弓兵", encode_args=False)
            msbt.save_doc(doc, str(tpl_p))
            t, al, aseg = msbt.read_doc_arg_data(doc, replace_tilde=False)
            tpl_payload = {
                "template": "templates/Msg/CNzh/Job.msbt.zst",
                "arg_labels": sorted(al),
                "arg_segments": {k: aseg[k] for k in sorted(al) if k in aseg},
                "texts": t,
            }
            patch_p.write_text(json.dumps(tpl_payload, ensure_ascii=False, indent=2), encoding="utf-8")
            (proj / "mod.json").write_text(
                '{"schema": 1, "name": "existing-tpl", "gamedata_patches": [], "terrain_patches": [], "msg_patches": ["CNzh/Job.msbt.zst"], "asset_files": [], "asset_files_count": 0}\n',
                encoding="utf-8",
            )

            js = jc.JobConfigSession(HERE)
            js.set_job_text("JID_闘士", "名前", "增量模板斗士")
            js.export_project(proj)

            rebuilt = tmp / "rebuilt_existing_tpl"
            mp.build_mod(HERE, proj, rebuilt)
            out_doc = msbt.load_doc(str(rebuilt / "Msg" / "CNzh" / "Job.msbt.zst"))
            self.assertEqual(bytes(out_doc.txt_entries[out_doc.labels["MJID_H_Soldier"]]), ctrl_blob)
            re_sess = jc.JobConfigSession(HERE, rebuilt)
            self.assertEqual(re_sess.job_name("JID_アーチャー"), "原模板弓兵")
            self.assertEqual(re_sess.job_name("JID_闘士"), "增量模板斗士")

    def test_r4_03_direct_edit_mixed_literal_and_arg_tag_preserves_segments(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mod_dir = Path(td) / "mixed_edit_mod"
            msg_p = mod_dir / "romfs" / "Msg" / "CNzh" / "Job.msbt.zst"
            msg_p.parent.mkdir(parents=True, exist_ok=True)
            msbt.save_doc(self._make_arg_tagged_job_msbt(), str(msg_p))

            js = jc.JobConfigSession(HERE, mod_dir)
            assert js.cur_msg_doc is not None
            js.set_job_text("JID_アーチャー", "ヘルプ", "字面{0}与参数{0}点！")
            _t, arg_l, arg_s = msbt.read_doc_arg_data(js.cur_msg_doc, replace_tilde=False)
            self.assertIn("MJID_H_Archer", arg_l)
            self.assertEqual(arg_s.get("MJID_H_Archer"), ["字面{0}与参数", 0, "点！"])

            # Also verify via apply_job_form_edits
            js.apply_job_form_edits("JID_アーチャー", {}, help_text="字面{0}与参数{0}点！！")
            _t2, _al2, arg_s2 = msbt.read_doc_arg_data(js.cur_msg_doc, replace_tilde=False)
            self.assertEqual(arg_s2.get("MJID_H_Archer"), ["字面{0}与参数", 0, "点！！"])

    def test_r4_04_fork_with_edited_mixed_literal_and_arg_tag_preserves_segments(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mod_dir = Path(td) / "mixed_fork_mod"
            msg_p = mod_dir / "romfs" / "Msg" / "CNzh" / "Job.msbt.zst"
            msg_p.parent.mkdir(parents=True, exist_ok=True)
            msbt.save_doc(self._make_arg_tagged_job_msbt(), str(msg_p))

            js = jc.JobConfigSession(HERE, mod_dir)
            assert js.cur_msg_doc is not None
            new_lbl = js.fork_job_text_label("JID_アーチャー", "ヘルプ", initial_text="字面{0}与参数{0}点！")
            _t, arg_l, arg_s = msbt.read_doc_arg_data(js.cur_msg_doc, replace_tilde=False)
            self.assertIn(new_lbl, arg_l)
            self.assertEqual(arg_s.get(new_lbl), ["字面{0}与参数", 0, "点！"])

    def test_r4_05_save_blocks_when_disk_msbt_deleted_with_custom_key_and_only_bin_dirty(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mod_dir = Path(td) / "mod_del_msbt"
            js1 = jc.JobConfigSession(HERE)
            custom_lbl = js1.fork_job_text_label("JID_闘士", "名前", initial_text="独立斗士R4")
            js1.export_romfs(mod_dir)

            # Reload Mod, delete Job.msbt.zst from disk, edit ONLY HP (dirty_msg=False), save MUST fail!
            js2 = jc.JobConfigSession(HERE, mod_dir)
            (mod_dir / "romfs" / "Msg" / "CNzh" / "Job.msbt.zst").unlink()
            js2.update_job_fields("JID_闘士", {"HP": 42})
            self.assertFalse(js2.dirty_msg)
            with self.assertRaisesRegex(ValueError, custom_lbl):
                js2.save_to_mod_dir()

    def test_r4_06_save_succeeds_when_disk_msbt_deleted_but_dirty_msg_rewrites_it(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mod_dir = Path(td) / "mod_rewrite_msbt"
            js1 = jc.JobConfigSession(HERE)
            custom_lbl = js1.fork_job_text_label("JID_闘士", "名前", initial_text="独立斗士R4")
            js1.export_romfs(mod_dir)

            # Reload Mod, delete Job.msbt.zst, edit BOTH HP and text (dirty_msg=True) -> save rewrites MSBT!
            js2 = jc.JobConfigSession(HERE, mod_dir)
            msg_file = mod_dir / "romfs" / "Msg" / "CNzh" / "Job.msbt.zst"
            msg_file.unlink()
            js2.update_job_fields("JID_闘士", {"HP": 44})
            js2.set_job_text("JID_闘士", "名前", "重建斗士R4")
            self.assertTrue(js2.dirty_msg)
            js2.save_to_mod_dir()

            self.assertTrue(msg_file.is_file())
            re_sess = jc.JobConfigSession(HERE, mod_dir)
            self.assertEqual(re_sess.find_job_row("JID_闘士").values["HP"], 44)
            self.assertEqual(re_sess.find_job_row("JID_闘士").values["名前"], custom_lbl)
            self.assertEqual(re_sess.job_name("JID_闘士"), "重建斗士R4")

    # ------------------------------------------------------------------
    # Round 5 Review Regression Tests (R5-01 .. R5-04)
    # ------------------------------------------------------------------
    def test_r5_01_dot_slash_template_path_preserved_and_rebuildable(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            ctrl_blob = self._sample_non_arg_control_blob()
            proj = tmp / "proj_dotslash_tpl"
            tpl_p = proj / "templates" / "Msg" / "CNzh" / "Job.msbt.zst"
            patch_p = proj / "patches" / "msg" / "CNzh" / "Job.msbt.zst.json"
            tpl_p.parent.mkdir(parents=True, exist_ok=True)
            patch_p.parent.mkdir(parents=True, exist_ok=True)

            doc = msbt.load_doc(str(HERE / "CNzh" / "Job.msbt.zst"))
            doc._set_blob("MJID_H_Soldier", ctrl_blob)
            msbt.save_doc(doc, str(tpl_p))
            t, al, aseg = msbt.read_doc_arg_data(doc, replace_tilde=False)
            patch_p.write_text(
                json.dumps(
                    {
                        "template": "./templates/Msg/CNzh/Job.msbt.zst",
                        "arg_labels": sorted(al),
                        "arg_segments": {k: aseg[k] for k in sorted(al) if k in aseg},
                        "texts": t,
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            (proj / "mod.json").write_text(
                '{"schema": 1, "name": "dotslash-tpl", "gamedata_patches": [], "terrain_patches": [], "msg_patches": ["CNzh/Job.msbt.zst"], "asset_files": [], "asset_files_count": 0}\n',
                encoding="utf-8",
            )

            js = jc.JobConfigSession(HERE)
            js.set_job_text("JID_闘士", "名前", "路径规范化斗士")
            js.export_project(proj)

            # Template file MUST still exist and project MUST rebuild cleanly!
            self.assertTrue(tpl_p.is_file())
            rebuilt = tmp / "rebuilt_dotslash"
            mp.build_mod(HERE, proj, rebuilt)
            out_doc = msbt.load_doc(str(rebuilt / "Msg" / "CNzh" / "Job.msbt.zst"))
            self.assertEqual(bytes(out_doc.txt_entries[out_doc.labels["MJID_H_Soldier"]]), ctrl_blob)
            self.assertEqual(jc.JobConfigSession(HERE, rebuilt).job_name("JID_闘士"), "路径规范化斗士")

    def test_r5_02_asset_referenced_as_template_never_deleted_on_export_or_undo(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            ctrl_blob = self._sample_non_arg_control_blob()
            proj = tmp / "proj_asset_as_tpl"
            asset_p = proj / "assets" / "romfs" / "Msg" / "CNzh" / "Job.msbt.zst"
            patch_p = proj / "patches" / "msg" / "CNzh" / "Job.msbt.zst.json"
            asset_p.parent.mkdir(parents=True, exist_ok=True)
            patch_p.parent.mkdir(parents=True, exist_ok=True)

            doc = msbt.load_doc(str(HERE / "CNzh" / "Job.msbt.zst"))
            doc._set_blob("MJID_H_Soldier", ctrl_blob)
            msbt.save_doc(doc, str(asset_p))
            asset_orig_bytes = asset_p.read_bytes()
            t, al, aseg = msbt.read_doc_arg_data(doc, replace_tilde=False)
            patch_p.write_text(
                json.dumps(
                    {
                        "template": "assets/romfs/Msg/CNzh/Job.msbt.zst",
                        "arg_labels": sorted(al),
                        "arg_segments": {k: aseg[k] for k in sorted(al) if k in aseg},
                        "texts": t,
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            (proj / "mod.json").write_text(
                '{"schema": 1, "name": "asset-tpl", "gamedata_patches": [], "terrain_patches": [], "msg_patches": ["CNzh/Job.msbt.zst"], "asset_files": ["Msg/CNzh/Job.msbt.zst"], "asset_files_count": 1}\n',
                encoding="utf-8",
            )

            js = jc.JobConfigSession(HERE)
            js.set_job_text("JID_闘士", "名前", "资产模板斗士")
            js.export_project(proj)
            # Full asset MUST NOT be deleted or modified!
            self.assertTrue(asset_p.is_file())
            self.assertEqual(asset_p.read_bytes(), asset_orig_bytes)

            rebuilt1 = tmp / "rebuilt_asset_tpl1"
            mp.build_mod(HERE, proj, rebuilt1)
            out1 = msbt.load_doc(str(rebuilt1 / "Msg" / "CNzh" / "Job.msbt.zst"))
            self.assertEqual(bytes(out1.txt_entries[out1.labels["MJID_H_Soldier"]]), ctrl_blob)

            # Undo and re-export -> full asset MUST STILL remain intact!
            js.undo_job("JID_闘士")
            js.export_project(proj)
            self.assertTrue(asset_p.is_file())
            self.assertEqual(asset_p.read_bytes(), asset_orig_bytes)

            rebuilt2 = tmp / "rebuilt_asset_tpl2"
            mp.build_mod(HERE, proj, rebuilt2)
            out2 = msbt.load_doc(str(rebuilt2 / "Msg" / "CNzh" / "Job.msbt.zst"))
            self.assertEqual(bytes(out2.txt_entries[out2.labels["MJID_H_Soldier"]]), ctrl_blob)

    def test_r5_03_delete_literal_placeholder_preserves_same_id_real_arg_tag(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            mod_dir = tmp / "mod_del_lit"
            msg_p = mod_dir / "romfs" / "Msg" / "CNzh" / "Job.msbt.zst"
            msg_p.parent.mkdir(parents=True, exist_ok=True)
            msbt.save_doc(self._make_arg_tagged_job_msbt(), str(msg_p))

            # Direct edit: delete literal prefix "字面{0}与", keep "参数{0}点" -> real arg tag 0 preserved!
            js = jc.JobConfigSession(HERE, mod_dir)
            assert js.cur_msg_doc is not None
            js.set_job_text("JID_アーチャー", "ヘルプ", "参数{0}点")
            _t, arg_l, arg_s = msbt.read_doc_arg_data(js.cur_msg_doc, replace_tilde=False)
            self.assertIn("MJID_H_Archer", arg_l)
            self.assertEqual(arg_s.get("MJID_H_Archer"), ["参数", 0, "点"])

            # RomFS export roundtrip preserves real arg tag
            out_romfs = tmp / "out_romfs_r503"
            js.export_romfs(out_romfs)
            out_doc = msbt.load_doc(str(out_romfs / "romfs" / "Msg" / "CNzh" / "Job.msbt.zst"))
            self.assertTrue(out_doc.label_has_arg_tag("MJID_H_Archer"))
            _t2, _al2, arg_s2 = msbt.read_doc_arg_data(out_doc, replace_tilde=False)
            self.assertEqual(arg_s2.get("MJID_H_Archer"), ["参数", 0, "点"])

            # Fork with same edit also preserves real arg tag
            js_fork = jc.JobConfigSession(HERE, mod_dir)
            assert js_fork.cur_msg_doc is not None
            new_lbl = js_fork.fork_job_text_label("JID_アーチャー", "ヘルプ", initial_text="参数{0}点")
            _t3, arg_l3, arg_s3 = msbt.read_doc_arg_data(js_fork.cur_msg_doc, replace_tilde=False)
            self.assertIn(new_lbl, arg_l3)
            self.assertEqual(arg_s3.get(new_lbl), ["参数", 0, "点"])

    def test_r5_04_delete_real_arg_preserves_literal_placeholder_and_rejects_ambiguous(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mod_dir = Path(td) / "mod_del_arg"
            msg_p = mod_dir / "romfs" / "Msg" / "CNzh" / "Job.msbt.zst"
            msg_p.parent.mkdir(parents=True, exist_ok=True)
            msbt.save_doc(self._make_arg_tagged_job_msbt(), str(msg_p))

            # Direct edit: delete real arg "{0}点", keep "字面{0}与参数" -> pure literal, NO arg tag!
            js = jc.JobConfigSession(HERE, mod_dir)
            assert js.cur_msg_doc is not None
            js.set_job_text("JID_アーチャー", "ヘルプ", "字面{0}与参数")
            t, arg_l, _arg_s = msbt.read_doc_arg_data(js.cur_msg_doc, replace_tilde=False)
            self.assertNotIn("MJID_H_Archer", arg_l)
            self.assertEqual(t.get("MJID_H_Archer"), "字面{0}与参数")

            # Fork with same edit also produces pure literal
            js_fork = jc.JobConfigSession(HERE, mod_dir)
            assert js_fork.cur_msg_doc is not None
            new_lbl = js_fork.fork_job_text_label("JID_アーチャー", "ヘルプ", initial_text="字面{0}与参数")
            t2, arg_l2, _arg_s2 = msbt.read_doc_arg_data(js_fork.cur_msg_doc, replace_tilde=False)
            self.assertNotIn(new_lbl, arg_l2)
            self.assertEqual(t2.get(new_lbl), "字面{0}与参数")

            # Genuinely ambiguous rewrite (2 -> 1 same-ID placeholders, zero matching context) raises ValueError!
            js_amb = jc.JobConfigSession(HERE, mod_dir)
            assert js_amb.cur_msg_doc is not None
            orig_blob = bytes(js_amb.cur_msg_doc.txt_entries[js_amb.cur_msg_doc.labels["MJID_H_Archer"]])
            with self.assertRaisesRegex(ValueError, "混合文本"):
                js_amb.set_job_text("JID_アーチャー", "ヘルプ", "全新{0}文本")
            self.assertEqual(bytes(js_amb.cur_msg_doc.txt_entries[js_amb.cur_msg_doc.labels["MJID_H_Archer"]]), orig_blob)

    # ------------------------------------------------------------------
    # Round 6 Review Regression Tests (R6-01 .. R6-03)
    # ------------------------------------------------------------------
    def test_r6_01_symlinked_templates_dir_to_assets_blocks_write_and_unlink(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            ctrl_blob = self._sample_non_arg_control_blob()

            # Scenario A: Symlinked templates -> assets/romfs WITH control tag (would attempt write)
            proj_w = tmp / "proj_sym_write"
            asset_w = proj_w / "assets" / "romfs" / "Msg" / "CNzh" / "Job.msbt.zst"
            asset_w.parent.mkdir(parents=True, exist_ok=True)
            doc_w = msbt.load_doc(str(HERE / "CNzh" / "Job.msbt.zst"))
            doc_w._set_blob("MJID_H_Soldier", ctrl_blob)
            msbt.save_doc(doc_w, str(asset_w))
            orig_w_bytes = asset_w.read_bytes()
            os.symlink(proj_w / "assets" / "romfs", proj_w / "templates")
            (proj_w / "mod.json").write_text(
                '{"schema": 1, "name": "sym-write", "gamedata_patches": [], "terrain_patches": [], "msg_patches": [], "asset_files": ["Msg/CNzh/Job.msbt.zst"], "asset_files_count": 1}\n',
                encoding="utf-8",
            )

            js_w = jc.JobConfigSession(HERE)
            js_w.set_job_text("JID_闘士", "名前", "符号链接写入拦截")
            with self.assertRaisesRegex(ValueError, "符号链接"):
                js_w.export_project(proj_w)
            self.assertTrue(asset_w.is_file())
            self.assertEqual(asset_w.read_bytes(), orig_w_bytes)

            # Scenario B: Symlinked templates -> assets/romfs WITHOUT control tag (would attempt old template cleanup)
            proj_u = tmp / "proj_sym_unlink"
            asset_u = proj_u / "assets" / "romfs" / "Msg" / "CNzh" / "Job.msbt.zst"
            patch_u = proj_u / "patches" / "msg" / "CNzh" / "Job.msbt.zst.json"
            asset_u.parent.mkdir(parents=True, exist_ok=True)
            patch_u.parent.mkdir(parents=True, exist_ok=True)
            doc_u = msbt.load_doc(str(HERE / "CNzh" / "Job.msbt.zst"))
            doc_u.set_text("MJID_Archer", "资产弓兵", encode_args=False)
            msbt.save_doc(doc_u, str(asset_u))
            orig_u_bytes = asset_u.read_bytes()
            os.symlink(proj_u / "assets" / "romfs", proj_u / "templates")
            tu, alu, asu = msbt.read_doc_arg_data(doc_u, replace_tilde=False)
            patch_u.write_text(
                json.dumps(
                    {
                        "template": "templates/Msg/CNzh/Job.msbt.zst",
                        "arg_labels": sorted(alu),
                        "arg_segments": {k: asu[k] for k in sorted(alu) if k in asu},
                        "texts": tu,
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            (proj_u / "mod.json").write_text(
                '{"schema": 1, "name": "sym-unlink", "gamedata_patches": [], "terrain_patches": [], "msg_patches": ["CNzh/Job.msbt.zst"], "asset_files": ["Msg/CNzh/Job.msbt.zst"], "asset_files_count": 1}\n',
                encoding="utf-8",
            )

            js_u = jc.JobConfigSession(HERE)
            js_u.set_job_text("JID_闘士", "名前", "符号链接删除拦截")
            with self.assertRaisesRegex(ValueError, "符号链接"):
                js_u.export_project(proj_u)
            self.assertTrue(asset_u.is_file())
            self.assertEqual(asset_u.read_bytes(), orig_u_bytes)

    def test_r6_02_swap_same_id_mixed_placeholders_preserves_single_arg_tag(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            mod_dir = tmp / "mod_swap"
            msg_p = mod_dir / "romfs" / "Msg" / "CNzh" / "Job.msbt.zst"
            msg_p.parent.mkdir(parents=True, exist_ok=True)
            msbt.save_doc(self._make_arg_tagged_job_msbt(), str(msg_p))

            js = jc.JobConfigSession(HERE, mod_dir)
            assert js.cur_msg_doc is not None
            # Swap order: ["字面{0}与参数", 0, "点"] -> "参数{0}点，字面{0}"
            js.apply_job_form_edits("JID_アーチャー", {}, help_text="参数{0}点，字面{0}")
            _t, arg_l, arg_s = msbt.read_doc_arg_data(js.cur_msg_doc, replace_tilde=False)
            self.assertIn("MJID_H_Archer", arg_l)
            self.assertEqual(arg_s.get("MJID_H_Archer"), ["参数", 0, "点，字面{0}"])

            # Verify RomFS export roundtrip preserves exact single arg tag + single literal {0}
            out_romfs = tmp / "out_swap"
            js.export_romfs(out_romfs)
            out_doc = msbt.load_doc(str(out_romfs / "romfs" / "Msg" / "CNzh" / "Job.msbt.zst"))
            _t2, _al2, arg_s2 = msbt.read_doc_arg_data(out_doc, replace_tilde=False)
            self.assertEqual(arg_s2.get("MJID_H_Archer"), ["参数", 0, "点，字面{0}"])

    def test_r6_03_item_editor_propagates_mixed_placeholder_ambiguity_without_mutating(self) -> None:
        iss = ic.ItemConfigSession(HERE)
        assert iss.item_msg_doc is not None
        lbl = next(iter(iss.item_msg_doc.labels))
        iss.item_msg_doc.set_segments(lbl, ["字面{0}与参数", 0, "点"])
        orig_blob = bytes(iss.item_msg_doc.txt_entries[iss.item_msg_doc.labels[lbl]])
        orig_dirty = iss._msg_dirty

        with self.assertRaisesRegex(ValueError, "混合文本"):
            iss.set_msg_text(lbl, "全新{0}文本")
        self.assertEqual(bytes(iss.item_msg_doc.txt_entries[iss.item_msg_doc.labels[lbl]]), orig_blob)
        self.assertEqual(iss._msg_dirty, orig_dirty)

    def test_gui_pickers_chinese_refs_and_clear(self) -> None:
        def _fail_modal(kind: str):
            def _inner(*args, **kwargs):
                raise AssertionError(f"Unexpected modal dialog ({kind}): args={args!r}")
            return _inner

        with (
            mock.patch.object(messagebox, "showerror", side_effect=_fail_modal("showerror")),
            mock.patch.object(messagebox, "showwarning", side_effect=_fail_modal("showwarning")),
            mock.patch.object(messagebox, "showinfo", side_effect=_fail_modal("showinfo")),
            mock.patch.object(messagebox, "askyesno", side_effect=_fail_modal("askyesno")),
            mock.patch.object(messagebox, "askyesnocancel", side_effect=_fail_modal("askyesnocancel")),
            mock.patch.object(filedialog, "askdirectory", side_effect=_fail_modal("askdirectory")),
        ):
            root = tk.Tk()
            root.withdraw()
            try:
                ed = JobConfigEditorFrame(root, dict(THEMES["light"]), lambda _s: None)
                ed.pack(fill="both", expand=True)
                ed.load_session(HERE)
                root.update_idletasks()
                assert ed.session is not None

                # Find a vanilla job that has 下級職, 上級職, CC必要アイテム, CC表示武器, and a mounted job with 乗り物 & 下馬先
                self.assertTrue(ed.select_job_by_id("JID_軽騎兵"))
                root.update_idletasks()
                row_lk = ed.session.find_job_row("JID_軽騎兵")
                assert row_lk is not None
                low_jid = str(row_lk.values.get("下級職", "") or "")
                high_jid = str(row_lk.values.get("上級職", "") or "")
                cc_item = str(row_lk.values.get("CC必要アイテム", "") or "")
                cc_wep = str(row_lk.values.get("CC表示武器", "") or "")
                ride_id = str(row_lk.values.get("乗り物", "") or "")
                dm_jid = str(row_lk.values.get("下馬先", "") or "")

                # Verify Chinese-first formatting ("中文名 (内部ID)") and zero false dirty state
                if low_jid:
                    self.assertEqual(ed._cc_vars["下級職"].get(), f"{ed.session.job_name(low_jid)} ({low_jid})")
                if high_jid:
                    self.assertEqual(ed._cc_vars["上級職"].get(), f"{ed.session.job_name(high_jid)} ({high_jid})")
                if cc_item:
                    self.assertEqual(ed._cc_vars["CC必要アイテム"].get(), f"{ed.session.item_name(cc_item)} ({cc_item})")
                if cc_wep:
                    self.assertEqual(ed._cc_vars["CC表示武器"].get(), f"{ed.session.item_name(cc_wep)} ({cc_wep})")
                if ride_id:
                    self.assertEqual(ed._mount_vars["乗り物"].get(), f"{ed.session.ride_name(ride_id)} ({ride_id})")
                if dm_jid:
                    self.assertEqual(ed._mount_vars["下馬先"].get(), f"{ed.session.job_name(dm_jid)} ({dm_jid})")
                self.assertFalse(ed.has_unapplied_draft())

                # 1. JobPickerDialog via _pick_job_into (select a job, then clear via dialog's 清空 button)
                opened_dialogs: list[str] = []

                def _select_fighter(dlg: tk.Toplevel) -> None:
                    opened_dialogs.append(type(dlg).__name__)
                    self.assertGreater(len(dlg.tree.get_children()), 20)
                    self.assertEqual(dlg.tree.item("JID_闘士", "text"), ed.session.job_name("JID_闘士"))
                    dlg.tree.selection_set("JID_闘士")
                    dlg._accept()

                with mock.patch.object(ed, "wait_window", side_effect=_select_fighter):
                    ed._pick_job_into(ed._cc_vars, "下級職")
                self.assertEqual(ed._cc_vars["下級職"].get(), f"{ed.session.job_name('JID_闘士')} (JID_闘士)")
                self.assertTrue(ed.has_unapplied_draft())
                self.assertTrue(ed._apply_current_form())
                self.assertEqual(ed.session.find_job_row("JID_軽騎兵").values["下級職"], "JID_闘士")
                self.assertFalse(ed.has_unapplied_draft())

                def _click_clear(dlg: tk.Toplevel) -> None:
                    opened_dialogs.append(f"{type(dlg).__name__}:clear")
                    dlg._clear()

                with mock.patch.object(ed, "wait_window", side_effect=_click_clear):
                    ed._pick_job_into(ed._cc_vars, "下級職")
                self.assertEqual(ed._cc_vars["下級職"].get(), "")
                self.assertTrue(ed._apply_current_form())
                self.assertEqual(ed.session.find_job_row("JID_軽騎兵").values["下級職"], "")

                # 2. Standalone ItemPickerDialog via _pick_item_into (must populate default category + show Chinese)
                def _select_iron_sword(dlg: tk.Toplevel) -> None:
                    opened_dialogs.append(type(dlg).__name__)
                    self.assertGreater(len(dlg.tree.get_children()), 30)
                    self.assertIn("IID_鉄の剣", dlg.tree.get_children())
                    self.assertEqual(dlg.tree.item("IID_鉄の剣", "text"), ed.session.item_name("IID_鉄の剣"))
                    dlg.tree.selection_set("IID_鉄の剣")
                    dlg._accept()

                with mock.patch.object(ed, "wait_window", side_effect=_select_iron_sword):
                    ed._pick_item_into(ed._cc_vars, "CC表示武器")
                self.assertEqual(ed._cc_vars["CC表示武器"].get(), f"{ed.session.item_name('IID_鉄の剣')} (IID_鉄の剣)")
                self.assertTrue(ed._apply_current_form())
                self.assertEqual(ed.session.find_job_row("JID_軽騎兵").values["CC表示武器"], "IID_鉄の剣")

                with mock.patch.object(ed, "wait_window", side_effect=_click_clear):
                    ed._pick_item_into(ed._cc_vars, "CC表示武器")
                self.assertEqual(ed._cc_vars["CC表示武器"].get(), "")
                self.assertTrue(ed._apply_current_form())
                self.assertEqual(ed.session.find_job_row("JID_軽騎兵").values["CC表示武器"], "")

                # 3. SkillPickerDialog via _add_skill and _SimpleListPickerDialog via _add_banned_person
                def _select_first_skill(dlg: tk.Toplevel) -> None:
                    opened_dialogs.append(type(dlg).__name__)
                    children = dlg.tree.get_children()
                    self.assertGreater(len(children), 20)
                    dlg.tree.selection_set(children[0])
                    dlg._accept()

                with mock.patch.object(ed, "wait_window", side_effect=_select_first_skill):
                    ed._add_skill()

                def _select_first_person(dlg: tk.Toplevel) -> None:
                    opened_dialogs.append(type(dlg).__name__)
                    children = dlg.tree.get_children()
                    self.assertGreater(len(children), 20)
                    dlg.tree.selection_set(children[0])
                    dlg._confirm()

                with mock.patch.object(ed, "wait_window", side_effect=_select_first_person):
                    ed._add_banned_person()

                # Also verify JID_戦象兵 (from manual smoke test) shows Chinese names for 下級職 / 上級職
                if ed.session.find_job_row("JID_戦象兵") is not None:
                    self.assertTrue(ed.select_job_by_id("JID_戦象兵"))
                    root.update_idletasks()
                    row_el = ed.session.find_job_row("JID_戦象兵")
                    assert row_el is not None
                    for rf in ("下級職", "上級職"):
                        raw_v = str(row_el.values.get(rf, "") or "")
                        if raw_v:
                            self.assertEqual(ed._cc_vars[rf].get(), f"{ed.session.job_name(raw_v)} ({raw_v})")
                    for ifld in ("CC必要アイテム", "CC表示武器"):
                        raw_v = str(row_el.values.get(ifld, "") or "")
                        if raw_v:
                            self.assertEqual(ed._cc_vars[ifld].get(), f"{ed.session.item_name(raw_v)} ({raw_v})")
                    self.assertFalse(ed.has_unapplied_draft())

                # 4. _ConditionGroupDialog uses readonly dropdowns (no open free-text input) & Chinese labels
                self.assertTrue(ed.select_job_by_id("JID_闘士"))
                root.update_idletasks()
                orig_hid = [list(g) for g in (ed.session.find_job_row("JID_闘士").values.get("CC秘匿条件") or [])]

                def _add_route_and_part(dlg: tk.Toplevel) -> None:
                    self.assertEqual(type(dlg).__name__, "_ConditionGroupDialog")
                    self.assertEqual(str(dlg.cat_cb.cget("state")), "readonly")
                    self.assertEqual(str(dlg.choice_cb.cget("state")), "readonly")
                    dlg._choice_var.set("蕾达篇 (レダ篇)")
                    dlg._add_selected()
                    dlg._choice_var.set("第1部 (1部)")
                    dlg._add_selected()
                    dlg._confirm()

                with mock.patch.object(ed, "wait_window", side_effect=_add_route_and_part):
                    ed._add_cond_group("CC秘匿条件")
                cur_hid = ed.session.find_job_row("JID_闘士").values.get("CC秘匿条件")
                self.assertEqual(cur_hid[-1], ["レダ篇", "1部"])
                last_iid = ed._cond_trees["CC秘匿条件"].get_children()[-1]
                self.assertIn("蕾达篇 (レダ篇)", ed._cond_trees["CC秘匿条件"].item(last_iid, "values")[0])
                self.assertIn("第1部 (1部)", ed._cond_trees["CC秘匿条件"].item(last_iid, "values")[0])

                # Edit group -> remove both items -> group deleted cleanly
                ed._cond_trees["CC秘匿条件"].selection_set(last_iid)

                def _clear_group(dlg: tk.Toplevel) -> None:
                    while dlg.tree.get_children():
                        dlg.tree.selection_set(dlg.tree.get_children()[0])
                        dlg._remove_selected()
                    dlg._confirm()

                with mock.patch.object(ed, "wait_window", side_effect=_clear_group):
                    ed._edit_cond_group("CC秘匿条件")
                self.assertEqual(ed.session.find_job_row("JID_闘士").values.get("CC秘匿条件"), orig_hid)

                self.assertEqual(
                    opened_dialogs,
                    [
                        "JobPickerDialog",
                        "JobPickerDialog:clear",
                        "ItemPickerDialog",
                        "ItemPickerDialog:clear",
                        "SkillPickerDialog",
                        "_SimpleListPickerDialog",
                    ],
                )
            finally:
                root.destroy()


if __name__ == "__main__":
    unittest.main()
