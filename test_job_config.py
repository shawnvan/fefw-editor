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

        # Missing job icon archive degrades gracefully (isolated empty dir + empty bundled job icons dir)
        with tempfile.TemporaryDirectory() as empty_td:
            empty_p = Path(empty_td)
            with mock.patch.object(ga, "BUNDLED_JOB_ICONS_DIR", empty_p / "no_job_icons"):
                resolver = ga.GameAssetResolver(vanilla_root=empty_p)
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
            from test_mod_ref_guard import expect_edit_previews
            expect_edit_previews(self, 'JID_軽騎兵')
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

                # Switch to 全部字段与引用 tab -> loads on demand!
                ed.tabs.select(ed._tab_raw)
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

    # ------------------------------------------------------------------
    # Phase 2: Support Effect Editor (支援効果) tests
    # ------------------------------------------------------------------
    def test_p2_support_effect_backend_edit_clone_undo_restore_delete(self) -> None:
        js = jc.JobConfigSession(HERE)
        names = js.support_group_names()
        self.assertEqual(len(names), 8)
        self.assertEqual(names[0], "無し")
        self.assertFalse(js.support_group_is_editable("無し"))
        self.assertTrue(js.support_group_is_editable("援護"))

        # Empty 0-row group cannot be edited or cloned
        with self.assertRaises(ValueError):
            js.update_support_group_rows("無し", [])
        with self.assertRaises(ValueError):
            js.clone_support_group("無し", "新支援")

        # s16 overflow rejected atomically (no partial mutation)
        orig_rows = js.support_group_summary("援護")
        bad_rows = [dict(r) for r in orig_rows]
        bad_rows[1]["命中"] = 12
        bad_rows[4]["物攻"] = 40000
        with self.assertRaisesRegex(ValueError, "s16"):
            js.update_support_group_rows("援護", bad_rows)
        self.assertEqual(js.support_group_summary("援護"), orig_rows)
        self.assertFalse(js.has_unsaved_changes())

        # Valid edit including negative value
        good_rows = [dict(r) for r in orig_rows]
        good_rows[1]["命中"] = 12
        good_rows[4]["攻速"] = -2
        changed = js.update_support_group_rows("援護", good_rows)
        self.assertEqual(set(changed), {(1, "命中"), (4, "攻速")})
        self.assertEqual(js.support_group_origin("援護"), "session_edited")
        self.assertTrue(js.dirty_bin)
        self.assertTrue(any("支援组" in s for s in js.unsaved_summary()))

        # Delta helper & copy helper
        js.apply_support_group_delta("援護", 1, include_lv0=False)
        self.assertEqual(js.support_group_summary("援護")[0]["命中"], 0)
        self.assertEqual(js.support_group_summary("援護")[1]["命中"], 13)
        js.copy_support_group_values("援護", "攻勢")
        self.assertEqual(js.support_group_summary("援護"), js.support_group_summary("攻勢"))

        # Undo restores to base (= vanilla here)
        self.assertTrue(js.undo_support_group("援護"))
        self.assertEqual(js.support_group_summary("援護"), orig_rows)
        self.assertFalse(js.has_unsaved_changes())

        # Clone independent support group and bind to JID_闘士
        created = js.clone_support_group("攻勢", "斗士専用支援", assign_to_jid="JID_闘士")
        self.assertEqual(created, "斗士専用支援")
        self.assertEqual(js.support_group_origin(created), "session_added")
        self.assertFalse(js.support_group_is_vanilla(created))
        self.assertEqual(js.find_job_row("JID_闘士").values["支援効果"], created)
        self.assertEqual(js.jobs_using_support(created), ["JID_闘士"])

        # Duplicate name rejected
        with self.assertRaisesRegex(ValueError, "已存在"):
            js.clone_support_group("攻勢", "斗士専用支援")

        # Cannot delete vanilla group or referenced cloned group; undo also blocked while referenced
        with self.assertRaisesRegex(ValueError, "不允许删除"):
            js.delete_added_support_group("攻勢")
        with self.assertRaisesRegex(ValueError, "JID_闘士"):
            js.delete_added_support_group(created)
        with self.assertRaisesRegex(ValueError, "JID_闘士"):
            js.undo_support_group(created)

        # Reassign JID_闘士 away -> delete succeeds cleanly
        js.update_job_fields("JID_闘士", {"支援効果": "攻勢"})
        js.delete_added_support_group(created)
        self.assertNotIn(created, js.support_group_names())

    def test_p2_support_effect_exports_g0_project_romfs_and_ownership(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)

            # 1. Project export + rebuild with both edited vanilla group and cloned independent group
            proj = tmp / "sup_proj"
            js = jc.JobConfigSession(HERE)
            rows = js.support_group_summary("魔道")
            rows[4]["魔攻"] = 7
            js.update_support_group_rows("魔道", rows)
            js.clone_support_group("攻勢", "斗士独立支援", assign_to_jid="JID_闘士")
            c_rows = js.support_group_summary("斗士独立支援")
            c_rows[4]["攻速"] = 5
            js.update_support_group_rows("斗士独立支援", c_rows)
            js.export_project(proj)

            rebuilt = tmp / "rebuilt_sup"
            mp.build_mod(HERE, proj, rebuilt)
            re_js = jc.JobConfigSession(HERE, rebuilt)
            self.assertEqual(re_js.support_group_summary("魔道")[4]["魔攻"], 7)
            self.assertIn("斗士独立支援", re_js.support_group_names())
            self.assertEqual(re_js.support_group_summary("斗士独立支援")[4]["攻速"], 5)
            self.assertEqual(re_js.find_job_row("JID_闘士").values["支援効果"], "斗士独立支援")
            self.assertEqual(mt.verify_bin_bytes((rebuilt / "GameData" / "Job.bin").read_bytes()), [])

            # 2. Repeat RomFS export ownership: pre-existing same support edit in target is preserved on undo,
            # while our session-added cloned group is cleanly removed on undo!
            romfs_out = tmp / "romfs_sup"
            other = jc.JobConfigSession(HERE)
            o_rows = other.support_group_summary("魔道")
            o_rows[4]["魔攻"] = 7  # Pre-existing in target Mod
            other.update_support_group_rows("魔道", o_rows)
            o_rows2 = other.support_group_summary("飛兵")
            o_rows2[4]["回避"] = 18  # Unrelated edit in target Mod
            other.update_support_group_rows("飛兵", o_rows2)
            other.export_romfs(romfs_out)

            # Export our session (same 魔道 edit + new 斗士独立支援) to romfs_out
            js.export_romfs(romfs_out)
            mid = jc.JobConfigSession(HERE, romfs_out)
            self.assertEqual(mid.support_group_summary("魔道")[4]["魔攻"], 7)
            self.assertEqual(mid.support_group_summary("飛兵")[4]["回避"], 18)
            self.assertIn("斗士独立支援", mid.support_group_names())

            # Undo BOTH our 魔道 edit and our cloned group, then re-export ->
            # target's pre-existing 魔道=7 and 飛兵=18 MUST remain, while our 斗士独立支援 is removed!
            js.restore_support_group_vanilla("魔道")
            van_fighter_sup = str(
                next(r for r in js.van_job.table("兵種").rows if r.key == "JID_闘士").values.get("支援効果", "") or ""
            )
            js.update_job_fields("JID_闘士", {"支援効果": van_fighter_sup})
            js.delete_added_support_group("斗士独立支援")
            js.export_romfs(romfs_out)
            after_undo = jc.JobConfigSession(HERE, romfs_out)
            self.assertEqual(after_undo.support_group_summary("魔道")[4]["魔攻"], 7)
            self.assertEqual(after_undo.support_group_summary("飛兵")[4]["回避"], 18)
            self.assertNotIn("斗士独立支援", after_undo.support_group_names())
            self.assertEqual(mt.verify_bin_bytes((romfs_out / "romfs" / "GameData" / "Job.bin").read_bytes()), [])

            # 3. G0 save_to_mod_dir on copied myMod (if present) verifies G0 native compatibility + .plan sync
            if MYMOD_ROOT.is_dir():
                g0_copy = tmp / "g0_mod_sup"
                shutil.copytree(MYMOD_ROOT, g0_copy)
                g0_js = jc.JobConfigSession(HERE, g0_copy)
                g0_js.clone_support_group("攻勢", "G0独立支援", assign_to_jid="JID_闘士")
                rep = g0_js.save_to_mod_dir()
                self.assertTrue(rep["g0_synced"])
                self.assertEqual(mt.verify_bin_bytes((g0_copy / "g0-data" / "GameData" / "Job.bin").read_bytes()), [])
                g0_re = jc.JobConfigSession(HERE, g0_copy)
                self.assertIn("G0独立支援", g0_re.support_group_names())
                self.assertEqual(g0_re.find_job_row("JID_闘士").values["支援効果"], "G0独立支援")

    def test_p2_support_effect_gui_shared_warning_clone_edit_and_delete(self) -> None:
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

                # Select a job bound to shared group 魔道 (e.g., JID_修道士 or any job using 魔道)
                mage_jobs = ed.session.jobs_using_support("魔道")
                self.assertGreaterEqual(len(mage_jobs), 2)
                self.assertTrue(ed.select_job_by_id(mage_jobs[0]))
                ed._open_support_tab_for_current_job()
                root.update_idletasks()
                self.assertEqual(ed._cur_support_group, "魔道")
                self.assertIn("共享", ed._sup_share_lbl.cget("text"))
                self.assertEqual(len(ed.sup_users_tree.get_children()), len(mage_jobs))

                # Clicking jump without selection shows hint; selecting another job jumps & opens Basic tab
                with mock.patch.object(messagebox, "showinfo") as m_info:
                    ed._jump_support_user_job()
                    m_info.assert_called_once()
                ed.sup_users_tree.selection_set(mage_jobs[1])
                ed._jump_support_user_job()
                self.assertEqual(ed._cur_jid, mage_jobs[1])
                self.assertEqual(ed.tabs.index("current"), ed.tabs.index(ed._tab_basic_panel))
                # Return to mage_jobs[0] on Support tab to continue edit/clone assertions
                self.assertTrue(ed.select_job_by_id(mage_jobs[0]))
                ed._open_support_tab_for_current_job()
                root.update_idletasks()

                # Editing shared group 魔道 triggers confirmation; declining preserves original value
                orig_mag = ed.session.support_group_summary("魔道")[4]["魔攻"]
                ed._sup_cell_vars[4]["魔攻"].set("9")
                self.assertTrue(ed.has_unapplied_draft())
                with mock.patch.object(messagebox, "askyesno", return_value=False) as m_no:
                    self.assertFalse(ed._apply_support_group_edits())
                    m_no.assert_called_once()
                self.assertEqual(ed.session.support_group_summary("魔道")[4]["魔攻"], orig_mag)

                # Confirming applies edit to shared group
                with mock.patch.object(messagebox, "askyesno", return_value=True) as m_yes:
                    self.assertTrue(ed._apply_support_group_edits())
                    m_yes.assert_called_once()
                self.assertEqual(ed.session.support_group_summary("魔道")[4]["魔攻"], 9)
                self.assertFalse(ed.has_unapplied_draft())

                # Clone independent support group for current job -> bound automatically, Tab 1 combo updated
                with mock.patch.object(simpledialog, "askstring", return_value="独立魔道测试"):
                    ed._clone_support_group_dialog(assign_current_job=True)
                self.assertEqual(ed._cur_support_group, "独立魔道测试")
                self.assertEqual(ed._basic_vars["支援効果"].get(), "独立魔道测试")
                self.assertIn("独立魔道测试", ed._support_cb.cget("values"))
                self.assertIn("独占", ed._sup_share_lbl.cget("text"))

                # Editing exclusive group (1 user) applies WITHOUT triggering shared-group warning!
                ed._sup_cell_vars[4]["攻速"].set("4")
                self.assertTrue(ed._apply_support_group_edits())
                self.assertEqual(ed.session.support_group_summary("独立魔道测试")[4]["攻速"], 4)

                # Deleting while still bound shows error; rebinding to 魔道 then deleting succeeds
                with (
                    mock.patch.object(messagebox, "askyesno", return_value=True),
                    mock.patch.object(messagebox, "showerror") as m_err,
                ):
                    ed._delete_current_support_group()
                    m_err.assert_called_once()
                self.assertIn("独立魔道测试", ed.session.support_group_names())

                ed._sup_bind_var.set("魔道")
                ed._apply_job_support_binding()
                with mock.patch.object(messagebox, "askyesno", return_value=True):
                    ed._delete_current_support_group()
                self.assertNotIn("独立魔道测试", ed.session.support_group_names())
            finally:
                root.destroy()

    # ------------------------------------------------------------------
    # Phase 2: Batch Edit Modal & Engine tests
    # ------------------------------------------------------------------
    def test_p2_batch_edit_scopes_all_ops_clamp_dry_run_and_exports(self) -> None:
        js = jc.JobConfigSession(HERE)

        # 1. Scope resolution & placeholder exclusion
        playable_only = js.resolve_batch_target_jids("playable", include_dismount=False, include_enemy=False)
        playable_dm = js.resolve_batch_target_jids("playable", include_dismount=True, include_enemy=False)
        all_jobs = js.resolve_batch_target_jids("all", include_dismount=True, include_enemy=True)
        self.assertGreater(len(playable_only), 30)
        self.assertGreater(len(playable_dm), len(playable_only))
        self.assertGreater(len(all_jobs), len(playable_dm))
        self.assertNotIn("JID_無し", all_jobs)

        cur_with_dm = js.resolve_batch_target_jids("current", current_jid="JID_軽騎兵", include_dismount=True)
        self.assertIn("JID_軽騎兵", cur_with_dm)
        self.assertIn("JID_軽騎兵下馬", cur_with_dm)

        # 2. Dry-run does not mutate cur_job
        orig_hp_cap = js.find_job_row("JID_闘士").values["HP#3"]
        dry = js.batch_edit_jobs(
            ["JID_闘士", "JID_兵士"],
            "stat_group",
            {"group_suffix": "#3", "mode": "delta", "value": 20, "include_extra": False},
            dry_run=True,
        )
        self.assertEqual(dry["changed_jobs"], 2)
        self.assertEqual(js.find_job_row("JID_闘士").values["HP#3"], orig_hp_cap)
        self.assertFalse(js.has_unsaved_changes())

        # 3. Overflow with clamp=False fails atomically; clamp=True clamps without wrap-around
        with self.assertRaisesRegex(ValueError, "超出合法范围"):
            js.batch_edit_jobs(["JID_闘士", "JID_兵士"], "move", {"mode": "delta", "value": 500}, clamp=False)
        self.assertFalse(js.has_unsaved_changes())

        clamped = js.batch_edit_jobs(["JID_闘士", "JID_兵士"], "move", {"mode": "delta", "value": 500}, clamp=True)
        self.assertGreater(clamped["clamped_count"], 0)
        self.assertLessEqual(js.find_job_row("JID_闘士").values["移動"], 127)
        self.assertGreater(js.find_job_row("JID_闘士").values["移動"], 0)

        # 4. Exercise all remaining op types on clean session
        js2 = jc.JobConfigSession(HERE)
        # move total (adjusts 移動#2): min=6 raises 斗士(4->6) without reducing ヴァルキュリウム(7)
        js2.batch_edit_jobs(["JID_闘士", "JID_ヴァルキュリウム"], "move", {"field": "total", "mode": "min", "value": 6})
        r_f = js2.find_job_row("JID_闘士")
        r_v = js2.find_job_row("JID_ヴァルキュリウム")
        self.assertEqual(r_f.values["移動"] + r_f.values["移動#2"], 6)
        self.assertEqual(r_v.values["移動"] + r_v.values["移動#2"], 7)
        # move total set=8 sets exact total via 移動#2
        js2.batch_edit_jobs(["JID_闘士"], "move", {"field": "total", "mode": "set", "value": 8})
        self.assertEqual(r_f.values["移動"] + r_f.values["移動#2"], 8)
        # move 移動#2 delta +1
        js2.batch_edit_jobs(["JID_闘士"], "move", {"field": "移動#2", "mode": "delta", "value": 1})
        self.assertEqual(r_f.values["移動"] + r_f.values["移動#2"], 9)

        # sex unlock
        r_sex = js2.batch_edit_jobs(playable_only, "sex", {"value": 0})
        self.assertGreater(r_sex["changed_jobs"], 0)
        self.assertTrue(all(js2.find_job_row(j).values["性別"] == 0 for j in playable_only))

        # weapon unlock & clear_cc
        js2.batch_edit_jobs(["JID_闘士"], "weapon", {"target": "magic", "mode": "unlock"})
        self.assertGreaterEqual(js2.find_job_row("JID_闘士").values["黒魔"], 0)
        self.assertGreaterEqual(js2.find_job_row("JID_闘士").values["白魔"], 0)
        js2.batch_edit_jobs(["JID_軽騎兵"], "weapon", {"mode": "clear_cc"})
        self.assertEqual(js2.find_job_row("JID_軽騎兵").values["槍#2"], 0)
        self.assertEqual(js2.find_job_row("JID_軽騎兵").values["共有１"], jc.SHARED_CHOICE_NONE)

        # skill add -> replace -> remove
        js2.batch_edit_jobs(["JID_闘士", "JID_兵士"], "skill", {"field": "所持スキル", "mode": "add", "sid": "SID_剣術ＬＶ１"})
        self.assertIn("SID_剣術ＬＶ１", js2.find_job_row("JID_闘士").values["所持スキル"])
        js2.batch_edit_jobs(
            ["JID_闘士", "JID_兵士"],
            "skill",
            {"field": "所持スキル", "mode": "replace", "old_sid": "SID_剣術ＬＶ１", "sid": "SID_剣術ＬＶ２"},
        )
        self.assertIn("SID_剣術ＬＶ２", js2.find_job_row("JID_闘士").values["所持スキル"])
        self.assertNotIn("SID_剣術ＬＶ１", js2.find_job_row("JID_闘士").values["所持スキル"])
        js2.batch_edit_jobs(["JID_闘士", "JID_兵士"], "skill", {"field": "所持スキル", "mode": "remove", "sid": "SID_剣術ＬＶ２"})
        self.assertNotIn("SID_剣術ＬＶ２", js2.find_job_row("JID_闘士").values["所持スキル"])

        # cc_cond remove_token & clear_both
        dancer = "JID_踊り子"
        if js2.find_job_row(dancer) is not None:
            js2.batch_edit_jobs([dancer], "cc_cond", {"mode": "remove_token", "token": "1部"})
            for grp in (js2.find_job_row(dancer).values.get("CC秘匿条件") or []):
                self.assertNotIn("1部", grp)
            js2.batch_edit_jobs([dancer], "cc_cond", {"mode": "clear_both"})
            self.assertEqual(js2.find_job_row(dancer).values["CC必要条件"], [])
            self.assertEqual(js2.find_job_row(dancer).values["CC秘匿条件"], [])

        # cc_item clear & set
        js2.batch_edit_jobs(["JID_軽騎兵"], "cc_item", {"mode": "clear"})
        self.assertEqual(js2.find_job_row("JID_軽騎兵").values["CC必要アイテム"], "")
        js2.batch_edit_jobs(["JID_闘士"], "cc_item", {"mode": "set", "iid": "IID_鉄の剣"})
        self.assertEqual(js2.find_job_row("JID_闘士").values["CC必要アイテム"], "IID_鉄の剣")

        # cc_banned remove_pid & clear
        js2.update_job_fields("JID_闘士", {"CC禁止キャラ": ["PID_カイ", "PID_レダ"]})
        js2.batch_edit_jobs(["JID_闘士"], "cc_banned", {"mode": "remove_pid", "pid": "PID_カイ"})
        self.assertEqual(js2.find_job_row("JID_闘士").values["CC禁止キャラ"], ["PID_レダ"])
        js2.batch_edit_jobs(["JID_闘士"], "cc_banned", {"mode": "clear"})
        self.assertEqual(js2.find_job_row("JID_闘士").values["CC禁止キャラ"], [])

        # 5. Export roundtrip: Project rebuild + G0 myMod save (no ref touched -> G0 compat PASS!)
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            proj = tmp / "batch_proj"
            js2.export_project(proj)
            rebuilt = tmp / "batch_rebuilt"
            mp.build_mod(HERE, proj, rebuilt)
            self.assertEqual(mt.verify_bin_bytes((rebuilt / "GameData" / "Job.bin").read_bytes()), [])
            re_js = jc.JobConfigSession(HERE, rebuilt)
            self.assertEqual(re_js.find_job_row("JID_闘士").values["CC必要アイテム"], "IID_鉄の剣")

            if MYMOD_ROOT.is_dir():
                g0_copy = tmp / "g0_batch"
                shutil.copytree(MYMOD_ROOT, g0_copy)
                g0_js = jc.JobConfigSession(HERE, g0_copy)
                g0_js.batch_edit_jobs(playable_only, "sex", {"value": 0})
                g0_js.batch_edit_jobs(playable_only, "move", {"mode": "delta", "value": 1})
                rep = g0_js.save_to_mod_dir()
                self.assertTrue(rep["g0_synced"])
                self.assertEqual(mt.verify_bin_bytes((g0_copy / "g0-data" / "GameData" / "Job.bin").read_bytes()), [])

    def test_p2_batch_edit_gui_modal_presets_preview_and_custom_picker(self) -> None:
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
                self.assertTrue(ed.select_job_by_id("JID_闘士"))
                orig_move_bonus = ed.session.find_job_row("JID_闘士").values["移動#2"]

                # Unapplied form draft triggers guard before opening batch dialog
                ed._stat_vars["HP"].set("99")
                with mock.patch.object(messagebox, "askyesnocancel", return_value=None) as m_cancel:
                    ed._open_batch_edit_dialog()
                    m_cancel.assert_called_once()
                ed._discard_current_draft()
                self.assertFalse(ed.has_unapplied_draft())

                # Open Batch Edit dialog pre-selected on move, exercise all 8 op panels, preset fill, dry-run preview, custom multi-picker, and execute
                def _drive_batch_dialog(dlg: tk.Toplevel) -> None:
                    self.assertEqual(type(dlg).__name__, "_BatchEditJobsDialog")
                    self.assertEqual(dlg._current_op_key(), "move")
                    # Cycle through every op panel to ensure zero Tk errors
                    for _k, lbl in dlg._OP_OPTIONS:
                        dlg._op_var.set(lbl)
                        dlg._rebuild_param_panel()
                        root.update_idletasks()

                    # Test custom multi-select picker
                    dlg._scope_var.set(dlg._scope_key_to_label["custom"])
                    dlg._on_scope_changed()

                    def _pick_two(sub: tk.Toplevel) -> None:
                        self.assertEqual(type(sub).__name__, "_MultiJobPickerDialog")
                        sub._clear_all()
                        for jid in ("JID_闘士", "JID_兵士"):
                            sub.tree.selection_set(jid)
                            sub._toggle_selected()
                        sub._confirm()

                    with mock.patch.object(dlg, "wait_window", side_effect=_pick_two):
                        dlg._pick_custom_jobs()
                    self.assertEqual(dlg._custom_jids, ["JID_闘士", "JID_兵士"])

                    # Apply preset "全兵种移动力 +1（移动补正 移動#2 +1）" -> preview -> execute
                    dlg._preset_var.set("全兵种移动力 +1（移动补正 移動#2 +1）")
                    dlg._apply_selected_preset()
                    prev_txt = dlg.preview_text.get("1.0", "end-1c")
                    self.assertIn("JID_闘士", prev_txt)
                    self.assertIn("JID_兵士", prev_txt)
                    dlg._execute()

                with mock.patch.object(ed, "wait_window", side_effect=_drive_batch_dialog):
                    ed._open_batch_edit_dialog(initial_op="move")

                self.assertEqual(ed.session.find_job_row("JID_闘士").values["移動#2"], orig_move_bonus + 1)
                self.assertEqual(ed._stat_vars["移動#2"].get(), str(orig_move_bonus + 1))
                self.assertFalse(ed.has_unapplied_draft())
            finally:
                root.destroy()

    # ------------------------------------------------------------------
    # Phase 2 Code Review Regression Tests (2 P1 + 5 P2)
    # ------------------------------------------------------------------
    def test_p2_review_p1_01_support_positional_three_way_merge_and_row_count_guard(self) -> None:
        import copy
        import merge_adapters as ma

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            romfs_dir = tmp / "romfs_p1_01"
            proj_dir = tmp / "proj_p1_01"

            # Step 1: Edit 魔道[Lv4].魔攻 3 -> 7 and export to RomFS + Project
            js1 = jc.JobConfigSession(HERE)
            r1 = js1.support_group_summary("魔道")
            r1[4]["魔攻"] = 7
            js1.update_support_group_rows("魔道", r1)
            js1.export_romfs(romfs_dir)
            js1.export_project(proj_dir)

            # Step 2: Reopen exported Mod, edit 魔道[Lv4].魔攻 7 -> 9, re-export to SAME RomFS + Project
            js2 = jc.JobConfigSession(HERE, romfs_dir)
            r2 = js2.support_group_summary("魔道")
            self.assertEqual(len(r2), 5)
            self.assertEqual(r2[4]["魔攻"], 7)
            r2[4]["魔攻"] = 9
            js2.update_support_group_rows("魔道", r2)
            js2.export_romfs(romfs_dir)
            js2.export_project(proj_dir)

            # Verify RomFS still has EXACTLY 5 stage rows [0, 1, 1, 2, 9] (NOT 6 rows!)
            re_romfs = jc.JobConfigSession(HERE, romfs_dir)
            rows_romfs = re_romfs.support_group_summary("魔道")
            self.assertEqual(len(rows_romfs), 5)
            self.assertEqual([r["魔攻"] for r in rows_romfs], [0, 1, 1, 2, 9])
            self.assertEqual(mt.verify_bin_bytes((romfs_dir / "romfs" / "GameData" / "Job.bin").read_bytes()), [])

            # Verify Project rebuild ALSO has EXACTLY 5 stage rows [0, 1, 1, 2, 9]
            rebuilt = tmp / "rebuilt_p1_01"
            mp.build_mod(HERE, proj_dir, rebuilt)
            re_proj = jc.JobConfigSession(HERE, rebuilt)
            rows_proj = re_proj.support_group_summary("魔道")
            self.assertEqual(len(rows_proj), 5)
            self.assertEqual([r["魔攻"] for r in rows_proj], [0, 1, 1, 2, 9])

            # Direct 3-way merge checks: same stage different fields merge cleanly; same stage same field conflicts!
            van_bf = gb.read_bin(VAN_JOB)
            inc_bf = copy.deepcopy(van_bf)
            inc_bf.table("支援効果").groups[5].rows[4].values["魔防"] = 8
            ours_bf = copy.deepcopy(van_bf)
            ours_bf.table("支援効果").groups[5].rows[4].values["魔攻"] = 9
            m_ok_raw, rep_ok = ma.merge_bin_three_way(van_bf, inc_bf, ours_bf)
            self.assertEqual(rep_ok["conflicts"], [])
            m_ok = gb.read_bin(m_ok_raw)
            self.assertEqual(len(m_ok.table("支援効果").groups[5].rows), 5)
            self.assertEqual(m_ok.table("支援効果").groups[5].rows[4].values["魔攻"], 9)
            self.assertEqual(m_ok.table("支援効果").groups[5].rows[4].values["魔防"], 8)

            inc_conf = copy.deepcopy(van_bf)
            inc_conf.table("支援効果").groups[5].rows[4].values["魔攻"] = 12
            _m_conf_raw, rep_conf = ma.merge_bin_three_way(van_bf, inc_conf, ours_bf)
            self.assertEqual(len(rep_conf["conflicts"]), 1)
            self.assertEqual(rep_conf["conflicts"][0]["field"], "魔攻")

            # Corrupted 6-row group is blocked by export validation, rejected by edit API, and safe in GUI
            bad_mod = tmp / "bad_6row_mod"
            bad_job = bad_mod / "romfs" / "GameData" / "Job.bin"
            bad_job.parent.mkdir(parents=True, exist_ok=True)
            bad_bf = copy.deepcopy(van_bf)
            g_mag = next(g for g in bad_bf.table("支援効果").groups if g.name == "魔道")
            g_mag.rows.append(copy.deepcopy(g_mag.rows[-1]))
            bad_job.write_bytes(gb.write_bin(bad_bf))

            bad_js = jc.JobConfigSession(HERE, bad_mod)
            self.assertFalse(bad_js.support_group_is_editable("魔道"))
            val = bad_js.validate_for_export()
            self.assertTrue(any("阶段行" in e for e in val["errors"]))
            with self.assertRaisesRegex(ValueError, "异常阶段行数"):
                bad_js.update_support_group_rows("魔道", bad_js.support_group_summary("魔道"))

            root = tk.Tk()
            root.withdraw()
            try:
                ed = JobConfigEditorFrame(root, dict(THEMES["light"]), lambda _s: None)
                ed.pack(fill="both", expand=True)
                ed.set_session(bad_js)
                ed._populate_support_group("魔道")
                root.update_idletasks()
                self.assertIn("异常阶段行数", ed._sup_share_lbl.cget("text"))
                self.assertEqual(str(ed._sup_apply_btn.cget("state")), "disabled")
                self.assertFalse(ed._apply_support_group_edits())
            finally:
                root.destroy()

    def test_p2_review_p1_02_delete_custom_support_then_undo_job_no_dangling_ref(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mod_dir = Path(td) / "mod_p1_02"
            # 1. Create custom support group A, bind to JID_闘士, save Mod
            js1 = jc.JobConfigSession(HERE)
            js1.clone_support_group("攻勢", "自定义支援A", assign_to_jid="JID_闘士")
            js1.export_romfs(mod_dir)

            # 2. Reload Mod, rebind JID_闘士 -> 攻勢, delete A, then undo_job("JID_闘士")
            js2 = jc.JobConfigSession(HERE, mod_dir)
            self.assertEqual(js2.find_job_row("JID_闘士").values["支援効果"], "自定义支援A")
            js2.update_job_fields("JID_闘士", {"支援効果": "攻勢"})
            js2.delete_added_support_group("自定义支援A")
            self.assertNotIn("自定义支援A", js2.support_group_names())

            # Undo restores BOTH JID_闘士 binding AND its deleted baseline support group A!
            self.assertTrue(js2.undo_job("JID_闘士"))
            self.assertEqual(js2.find_job_row("JID_闘士").values["支援効果"], "自定义支援A")
            self.assertIn("自定义支援A", js2.support_group_names())
            js2.update_job_fields("JID_闘士", {"HP": 31})
            js2.save_to_mod_dir()
            re_js = jc.JobConfigSession(HERE, mod_dir)
            self.assertIn("自定义支援A", re_js.support_group_names())
            self.assertEqual(re_js.find_job_row("JID_闘士").values["支援効果"], "自定义支援A")

            # 3. Validation must block (NOT downgrade to historical_warnings) if a baseline-valid group disappears
            js3 = jc.JobConfigSession(HERE, mod_dir)
            st = js3.support_table()
            assert st is not None
            st.groups = [g for g in st.groups if g.name != "自定义支援A"]
            js3._reindex_support_groups(st)
            val = js3.validate_for_export()
            self.assertTrue(any("自定义支援A" in e for e in val["errors"]))
            self.assertFalse(any("自定义支援A" in w for w in val["historical_warnings"]))
            with self.assertRaisesRegex(ValueError, "自定义支援A"):
                js3.save_to_mod_dir()

    def test_p2_review_p2_03_apply_support_binding_preserves_matrix_draft(self) -> None:
        root = tk.Tk()
        root.withdraw()
        try:
            ed = JobConfigEditorFrame(root, dict(THEMES["light"]), lambda _s: None)
            ed.pack(fill="both", expand=True)
            ed.load_session(HERE)
            root.update_idletasks()
            assert ed.session is not None

            self.assertTrue(ed.select_job_by_id("JID_闘士"))
            ed._populate_support_group("魔道")
            root.update_idletasks()
            ed._sup_cell_vars[4]["魔攻"].set("123")
            self.assertTrue(ed._support_dirty)

            ed._sup_bind_var.set("魔道")
            ed._apply_job_support_binding()
            # Unapplied matrix draft MUST be preserved while users tree updates to include JID_闘士
            self.assertEqual(ed._sup_cell_vars[4]["魔攻"].get(), "123")
            self.assertTrue(ed._support_dirty)
            self.assertIn("JID_闘士", ed.sup_users_tree.get_children())
        finally:
            root.destroy()

    def test_p2_review_p2_04_support_group_reindex_after_middle_delete_and_clone(self) -> None:
        js = jc.JobConfigSession(HERE)
        js.clone_support_group("攻勢", "支援A")
        js.clone_support_group("攻勢", "支援B")
        js.delete_added_support_group("支援A")
        js.clone_support_group("攻勢", "支援C")

        st = js.support_table()
        assert st is not None
        self.assertEqual([g.idx for g in st.groups], list(range(len(st.groups))))

        # Roundtrip binary preserves contiguous indices with no duplicates
        raw = gb.write_bin(js.cur_job)
        rt = gb.read_bin(raw).table("支援効果")
        assert rt is not None
        self.assertEqual([g.idx for g in rt.groups], list(range(len(rt.groups))))
        self.assertEqual(js.validate_for_export()["errors"], [])

        # Duplicate idx is explicitly caught by validate_for_export
        st.groups[-1].idx = st.groups[-2].idx
        self.assertTrue(any("索引异常" in e for e in js.validate_for_export()["errors"]))

    def test_p2_review_p2_05_batch_preview_invalidation_and_confirm_on_scope_change(self) -> None:
        root = tk.Tk()
        root.withdraw()
        try:
            ed = JobConfigEditorFrame(root, dict(THEMES["light"]), lambda _s: None)
            ed.pack(fill="both", expand=True)
            ed.load_session(HERE)
            root.update_idletasks()
            assert ed.session is not None
            self.assertTrue(ed.select_job_by_id("JID_闘士"))
            orig_fighter_m2 = ed.session.find_job_row("JID_闘士").values["移動#2"]
            orig_soldier_m2 = ed.session.find_job_row("JID_兵士").values["移動#2"]

            def _drive_stale_preview(dlg: tk.Toplevel) -> None:
                # 1. Preview on current job (1 job)
                dlg._scope_var.set(dlg._scope_key_to_label["current"])
                dlg._on_scope_changed()
                dlg._preset_var.set("全兵种移动力 +1（移动补正 移動#2 +1）")
                dlg._apply_selected_preset()
                self.assertIsNotNone(dlg._last_preview_sig)

                # 2. Switch scope to playable (60+ jobs) -> preview MUST become stale!
                dlg._scope_var.set(dlg._scope_key_to_label["playable"])
                dlg._on_scope_changed()
                self.assertIsNone(dlg._last_preview_sig)
                self.assertIn("已变化", dlg._prev_summary_lbl.cget("text"))

                # 3. Clicking execute with stale preview MUST prompt confirm; declining mutates 0 jobs!
                with mock.patch.object(messagebox, "askyesno", return_value=False) as m_no:
                    dlg._execute()
                    m_no.assert_called_once()
                self.assertEqual(ed.session.find_job_row("JID_闘士").values["移動#2"], orig_fighter_m2)
                self.assertEqual(ed.session.find_job_row("JID_兵士").values["移動#2"], orig_soldier_m2)
                # After stale confirm updated preview, _last_preview_sig now matches; executing again proceeds!
                self.assertIsNotNone(dlg._last_preview_sig)
                dlg._execute()

            with mock.patch.object(ed, "wait_window", side_effect=_drive_stale_preview):
                ed._open_batch_edit_dialog()

            self.assertEqual(ed.session.find_job_row("JID_闘士").values["移動#2"], orig_fighter_m2 + 1)
            self.assertEqual(ed.session.find_job_row("JID_兵士").values["移動#2"], orig_soldier_m2 + 1)
        finally:
            root.destroy()

    def test_p2_review_p2_06_batch_weapon_set_enforces_minus1_to_5_bounds(self) -> None:
        js = jc.JobConfigSession(HERE)
        orig_sword = js.find_job_row("JID_闘士").values["剣"]
        # Pre-seed an untouched special value on another weapon field to ensure untouched fields stay preserved
        js.find_job_row("JID_闘士").values["槍"] = 12

        with self.assertRaisesRegex(ValueError, r"\[-1, 5\]"):
            js.batch_edit_jobs(["JID_闘士"], "weapon", {"target": "剣", "mode": "set", "value": 100}, clamp=False)
        self.assertEqual(js.find_job_row("JID_闘士").values["剣"], orig_sword)

        rep_hi = js.batch_edit_jobs(["JID_闘士"], "weapon", {"target": "剣", "mode": "set", "value": 100}, clamp=True)
        self.assertEqual(rep_hi["clamped_count"], 1)
        self.assertEqual(js.find_job_row("JID_闘士").values["剣"], 5)
        self.assertEqual(js.find_job_row("JID_闘士").values["槍"], 12)

        rep_lo = js.batch_edit_jobs(["JID_闘士"], "weapon", {"target": "剣", "mode": "set", "value": -9}, clamp=True)
        self.assertEqual(rep_lo["clamped_count"], 1)
        self.assertEqual(js.find_job_row("JID_闘士").values["剣"], -1)

    def test_p2_review_p2_07_batch_skill_replace_preserves_unrelated_duplicates(self) -> None:
        js = jc.JobConfigSession(HERE)
        js.update_job_fields("JID_闘士", {"所持スキル": ["SID_剣術ＬＶ１", "SID_剣術ＬＶ１", "SID_斧術ＬＶ１"]})

        # 1. Replacing an absent skill must be a no-op (must NOT deduplicate unrelated SID_剣術ＬＶ１!)
        r_noop = js.batch_edit_jobs(
            ["JID_闘士"],
            "skill",
            {"field": "所持スキル", "mode": "replace", "old_sid": "SID_槍術ＬＶ１", "sid": "SID_弓術ＬＶ１"},
        )
        self.assertEqual(r_noop["changed_jobs"], 0)
        self.assertEqual(
            js.find_job_row("JID_闘士").values["所持スキル"],
            ["SID_剣術ＬＶ１", "SID_剣術ＬＶ１", "SID_斧術ＬＶ１"],
        )

        # 2. Replacing SID_斧術ＬＶ１ -> SID_弓術ＬＶ１ preserves unrelated duplicate SID_剣術ＬＶ１
        r_ok = js.batch_edit_jobs(
            ["JID_闘士"],
            "skill",
            {"field": "所持スキル", "mode": "replace", "old_sid": "SID_斧術ＬＶ１", "sid": "SID_弓術ＬＶ１"},
        )
        self.assertEqual(r_ok["changed_jobs"], 1)
        self.assertEqual(
            js.find_job_row("JID_闘士").values["所持スキル"],
            ["SID_剣術ＬＶ１", "SID_剣術ＬＶ１", "SID_弓術ＬＶ１"],
        )

        # 3. Replacing SID_弓術ＬＶ１ -> already-present SID_剣術ＬＶ１ drops old without adding a 3rd copy
        r_dup = js.batch_edit_jobs(
            ["JID_闘士"],
            "skill",
            {"field": "所持スキル", "mode": "replace", "old_sid": "SID_弓術ＬＶ１", "sid": "SID_剣術ＬＶ１"},
        )
        self.assertEqual(r_dup["changed_jobs"], 1)
        self.assertEqual(
            js.find_job_row("JID_闘士").values["所持スキル"],
            ["SID_剣術ＬＶ１", "SID_剣術ＬＶ１"],
        )

    # ------------------------------------------------------------------
    # Phase 2 Round 2 Review Regression Tests (1 P1 + 3 P2 + 1 P3)
    # ------------------------------------------------------------------
    def test_p2_r2_p1_01_delete_baseline_support_export_then_undo_and_reclone_reexport(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            romfs_dir = tmp / "romfs_r2_p1"
            proj_dir = tmp / "proj_r2_p1"

            # Seed a Mod containing BOTH a bound group customA and an unbound group customU
            seed = jc.JobConfigSession(HERE)
            seed.clone_support_group("攻勢", "customA", assign_to_jid="JID_闘士")
            seed.clone_support_group("援護", "customU")
            seed.export_romfs(romfs_dir)
            seed.export_project(proj_dir)

            # Reopen Mod -> rebind JID_闘士 -> delete customA & customU -> export to RomFS + Project
            js = jc.JobConfigSession(HERE, romfs_dir)
            js.update_job_fields("JID_闘士", {"支援効果": "攻勢"})
            js.delete_added_support_group("customA")
            js.delete_added_support_group("customU")
            js.export_romfs(romfs_dir)
            js.export_project(proj_dir)
            self.assertNotIn("customA", jc.JobConfigSession(HERE, romfs_dir).support_group_names())
            self.assertNotIn("customU", jc.JobConfigSession(HERE, romfs_dir).support_group_names())

            # Restore customA via undo_job("JID_闘士"), and re-clone identical unbound customU -> re-export BOTH!
            self.assertTrue(js.undo_job("JID_闘士"))
            self.assertIn("customA", js.support_group_names())
            js.clone_support_group("援護", "customU")
            js.export_romfs(romfs_dir)
            js.export_project(proj_dir)

            re_romfs = jc.JobConfigSession(HERE, romfs_dir)
            self.assertIn("customA", re_romfs.support_group_names())
            self.assertIn("customU", re_romfs.support_group_names())
            self.assertEqual(re_romfs.find_job_row("JID_闘士").values["支援効果"], "customA")

            rebuilt = tmp / "rebuilt_r2_p1"
            mp.build_mod(HERE, proj_dir, rebuilt)
            re_proj = jc.JobConfigSession(HERE, rebuilt)
            self.assertIn("customA", re_proj.support_group_names())
            self.assertIn("customU", re_proj.support_group_names())
            self.assertEqual(re_proj.find_job_row("JID_闘士").values["支援効果"], "customA")

            # Follow-up cell edit on restored customA also exports cleanly without conflict
            a_rows = js.support_group_summary("customA")
            a_rows[4]["物攻"] = 19
            js.update_support_group_rows("customA", a_rows)
            js.export_romfs(romfs_dir)
            js.export_project(proj_dir)
            self.assertEqual(jc.JobConfigSession(HERE, romfs_dir).support_group_summary("customA")[4]["物攻"], 19)

    def test_p2_r2_p2_02_parenthesized_vanilla_ids_roundtrip_and_batch_pick(self) -> None:
        js = jc.JobConfigSession(HERE)
        parse = JobConfigEditorFrame._parse_ref_id

        # Exhaustive format -> parse roundtrip across ALL vanilla JID / RID / IID / SID / PID entries
        for jid in js.all_job_ids():
            self.assertEqual(parse(f"{js.job_name(jid)} ({jid})"), jid)
            self.assertEqual(parse(jid), jid)
        for rid in js.all_ride_ids():
            self.assertEqual(parse(f"{js.ride_name(rid)} ({rid})"), rid)
            self.assertEqual(parse(rid), rid)
        for iid, nm, _fg, _kl in js.item_picker_entries():
            self.assertEqual(parse(f"{nm} ({iid})"), iid)
            self.assertEqual(parse(iid), iid)
        for sid, nm, _sm in js.skill_picker_entries():
            self.assertEqual(parse(f"{nm} ({sid})"), sid)
            self.assertEqual(parse(sid), sid)
        for pid, nm in js.person_picker_entries():
            self.assertEqual(parse(f"{nm} ({pid})"), pid)
            self.assertEqual(parse(pid), pid)

        # Explicit check on known parenthesized vanilla IDs, custom nested-prefix IDs, & legacy prefix format
        self.assertEqual(parse("红花的魔力 (SID_SC11_09_イニオニ強化(コウカ))"), "SID_SC11_09_イニオニ強化(コウカ)")
        self.assertEqual(parse("SID_SC11_09_イニオニ強化(コウカ)"), "SID_SC11_09_イニオニ強化(コウカ)")
        self.assertEqual(parse("宿屋受付 (PID_拠点_宿屋(商業区)受付)"), "PID_拠点_宿屋(商業区)受付")
        self.assertEqual(parse("铁剑{0} (IID_試作(IID_鉄の剣))"), "IID_試作(IID_鉄の剣)")
        self.assertEqual(parse("IID_試作(IID_鉄の剣)"), "IID_試作(IID_鉄の剣)")
        self.assertEqual(parse("IID_試作(IID_鉄の剣) (IID_試作(IID_鉄の剣))"), "IID_試作(IID_鉄の剣)")
        self.assertEqual(parse("RID_デフォルト騎馬 (马)"), "RID_デフォルト騎馬")

        # GUI batch skill pick with parenthesized SID writes exact SID into job row
        root = tk.Tk()
        root.withdraw()
        try:
            ed = JobConfigEditorFrame(root, dict(THEMES["light"]), lambda _s: None)
            ed.pack(fill="both", expand=True)
            ed.set_session(js)
            self.assertTrue(ed.select_job_by_id("JID_闘士"))
            target_sid = "SID_SC11_09_イニオニ強化(コウカ)"

            def _pick_paren_skill(dlg: tk.Toplevel) -> None:
                dlg._scope_var.set(dlg._scope_key_to_label["current"])
                dlg._on_scope_changed()
                dlg._op_var.set(dlg._op_key_to_label["skill"])
                dlg._rebuild_param_panel()

                def _choose_sid(sub: tk.Toplevel) -> None:
                    sub.result = target_sid
                    sub.destroy()

                with mock.patch.object(dlg, "wait_window", side_effect=_choose_sid):
                    dlg._pick_skill_into(dlg._sk_sid_var)
                self.assertEqual(dlg._sk_sid_raw, target_sid)
                dlg._refresh_preview()
                dlg._execute()

            with mock.patch.object(ed, "wait_window", side_effect=_pick_paren_skill):
                ed._open_batch_edit_dialog()
            self.assertIn(target_sid, js.find_job_row("JID_闘士").values["所持スキル"])
            self.assertEqual(js.validate_for_export()["errors"], [])
        finally:
            root.destroy()

    def test_p2_r2_p2_03_empty_support_or_ride_table_blocks_dangling_refs(self) -> None:
        import copy

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            van_bf = gb.read_bin(VAN_JOB)

            # 1. Empty 支援効果 table + invalid 支援効果 ref -> blocked!
            sup_mod = tmp / "empty_sup_mod"
            sup_bin = sup_mod / "romfs" / "GameData" / "Job.bin"
            sup_bin.parent.mkdir(parents=True, exist_ok=True)
            bf_s = copy.deepcopy(van_bf)
            bf_s.table("支援効果").groups.clear()
            bf_s.table("支援効果").rows.clear()
            sup_bin.write_bytes(gb.write_bin(bf_s))

            js_s = jc.JobConfigSession(HERE, sup_mod)
            js_s.update_job_fields("JID_闘士", {"支援効果": "不存在支援組"})
            val_s = js_s.validate_for_export()
            self.assertTrue(any("不存在支援組" in e for e in val_s["errors"]))
            with self.assertRaisesRegex(ValueError, "不存在支援組"):
                js_s.save_to_mod_dir()

            # 2. Empty 乗り物 table + invalid 乗り物 ref -> blocked!
            ride_mod = tmp / "empty_ride_mod"
            ride_bin = ride_mod / "romfs" / "GameData" / "Job.bin"
            ride_bin.parent.mkdir(parents=True, exist_ok=True)
            bf_r = copy.deepcopy(van_bf)
            bf_r.table("乗り物").rows.clear()
            ride_bin.write_bytes(gb.write_bin(bf_r))

            js_r = jc.JobConfigSession(HERE, ride_mod)
            js_r.update_job_fields("JID_闘士", {"乗り物": "RID_不存在坐骑"})
            val_r = js_r.validate_for_export()
            self.assertTrue(any("RID_不存在坐骑" in e for e in val_r["errors"]))
            with self.assertRaisesRegex(ValueError, "RID_不存在坐骑"):
                js_r.save_to_mod_dir()

    def test_p2_r2_p2_04_batch_preview_detects_session_mutation_and_restores_grab(self) -> None:
        root = tk.Tk()
        root.withdraw()
        try:
            ed = JobConfigEditorFrame(root, dict(THEMES["light"]), lambda _s: None)
            ed.pack(fill="both", expand=True)
            ed.load_session(HERE)
            root.update_idletasks()
            assert ed.session is not None
            self.assertTrue(ed.select_job_by_id("JID_闘士"))

            def _drive_mutation_check(dlg: tk.Toplevel) -> None:
                dlg._scope_var.set(dlg._scope_key_to_label["current"])
                dlg._on_scope_changed()
                dlg._preset_var.set("全兵种移动力 +1（移动补正 移動#2 +1）")
                dlg._apply_selected_preset()
                self.assertIn("0→1", dlg.preview_text.get("1.0", "end-1c"))

                # Verify sub-dialog restores modal grab_set() on close
                with mock.patch.object(dlg, "grab_set") as m_grab:
                    def _close_sub(sub: tk.Toplevel) -> None:
                        sub.destroy()
                    with mock.patch.object(dlg, "wait_window", side_effect=_close_sub):
                        dlg._pick_custom_jobs()
                    m_grab.assert_called_once()

                # Underlying session changes between preview and execute -> MUST re-confirm!
                ed.session.update_job_fields("JID_闘士", {"移動#2": 6})
                with mock.patch.object(messagebox, "askyesno", return_value=False) as m_no:
                    dlg._execute()
                    m_no.assert_called_once()
                    self.assertIn("6→7", m_no.call_args.args[1])
                self.assertEqual(ed.session.find_job_row("JID_闘士").values["移動#2"], 6)
                dlg.destroy()

            with mock.patch.object(ed, "wait_window", side_effect=_drive_mutation_check):
                ed._open_batch_edit_dialog()
        finally:
            root.destroy()

    def test_p2_r2_p3_05_hash_in_support_group_name_no_ownership_collision(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            romfs_dir = tmp / "romfs_hash"
            proj_dir = tmp / "proj_hash"

            js = jc.JobConfigSession(HERE)
            js.clone_support_group("攻勢", "A")
            js.clone_support_group("攻勢", "A#2")
            r1 = js.support_group_summary("A#2")
            r1[4]["物攻"] = 70
            js.update_support_group_rows("A#2", r1)
            js.export_romfs(romfs_dir)
            js.export_project(proj_dir)

            # Delete A and re-export -> MUST NOT clear ownership of A#2!
            js.delete_added_support_group("A")
            js.export_romfs(romfs_dir)
            js.export_project(proj_dir)

            # Further edit A#2 (70 -> 71) and re-export -> ZERO conflicts!
            r2 = js.support_group_summary("A#2")
            r2[4]["物攻"] = 71
            js.update_support_group_rows("A#2", r2)
            js.export_romfs(romfs_dir)
            js.export_project(proj_dir)

            self.assertEqual(jc.JobConfigSession(HERE, romfs_dir).support_group_summary("A#2")[4]["物攻"], 71)
            rebuilt = tmp / "rebuilt_hash"
            mp.build_mod(HERE, proj_dir, rebuilt)
            self.assertEqual(jc.JobConfigSession(HERE, rebuilt).support_group_summary("A#2")[4]["物攻"], 71)

    # ------------------------------------------------------------------
    # Phase 2 wrap-up: Appearance & Resources + Growth.bin 技能習得 linkage
    # ------------------------------------------------------------------
    def test_p2_appearance_summary_and_copy_appearance(self) -> None:
        js = jc.JobConfigSession(HERE)

        valk = js.job_appearance_summary("JID_ヴァルキュリウム")
        self.assertEqual(valk["icon_name"], "ヴァルキュリウム")
        self.assertEqual(valk["asset_flag"], "AID_ヴァルキュリウム")
        self.assertGreater(len(valk["asset_rules"]), 0)
        self.assertIn("BD_266a", valk["horse_models"])
        self.assertGreater(len(valk["anim_sets"]), 0)
        self.assertTrue(any(r["match_via"].startswith("关联技能") for r in valk["costume_rules"]))

        ele = js.job_appearance_summary("JID_戦象兵")
        self.assertIn("CD_284", ele["horse_models"])
        self.assertTrue(any(r["match_via"] == "禁止兵種" for r in ele["costume_rules"]))

        char = js.job_appearance_summary("JID_戦車兵")
        self.assertTrue(any(r["match_via"] == "禁止兵種" and "3部" in r["conds"] for r in char["costume_rules"]))

        fighter = js.job_appearance_summary("JID_闘士")
        self.assertGreater(len(fighter["asset_rules"]), 0)
        self.assertEqual(len(fighter["anim_sets"]), 0)
        self.assertTrue(any("AnimSet.bin" in w for w in fighter["warnings"]))

        # Live override preview does not mutate session
        preview = js.job_appearance_summary(
            "JID_闘士",
            icon_name_override="ヴァルキュリウム",
            asset_flag_override="AID_ヴァルキュリウム",
        )
        self.assertEqual(preview["icon_name"], "ヴァルキュリウム")
        self.assertEqual(preview["asset_flag"], "AID_ヴァルキュリウム")
        self.assertEqual(js.find_job_row("JID_闘士").values["アイコン名"], "闘士")

        # copy_from_job(sections=("appearance",)) copies only アイコン名 and アセットフラグ
        orig_hp = js.find_job_row("JID_闘士").values["HP"]
        applied = js.copy_from_job("JID_闘士", "JID_ヴァルキュリウム", sections=("appearance",))
        self.assertEqual(set(applied), {"アイコン名", "アセットフラグ"})
        self.assertEqual(js.find_job_row("JID_闘士").values["アイコン名"], "ヴァルキュリウム")
        self.assertEqual(js.find_job_row("JID_闘士").values["アセットフラグ"], "AID_ヴァルキュリウム")
        self.assertEqual(js.find_job_row("JID_闘士").values["HP"], orig_hp)

        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "romfs_app"
            js.export_romfs(out)
            re = jc.JobConfigSession(HERE, out)
            self.assertEqual(re.find_job_row("JID_闘士").values["アイコン名"], "ヴァルキュリウム")
            self.assertEqual(re.find_job_row("JID_闘士").values["アセットフラグ"], "AID_ヴァルキュリウム")
            self.assertEqual(mt.verify_bin_bytes((out / "romfs" / "GameData" / "Job.bin").read_bytes()), [])

        # Job icon resolver: real Icon_Job.arc.zst (if present) + isolated empty-dir & PNG fallback checks
        import game_assets as ga
        with tempfile.TemporaryDirectory() as empty_td:
            empty_p = Path(empty_td)
            with mock.patch.object(ga, "BUNDLED_JOB_ICONS_DIR", empty_p / "no_job_icons"):
                resolver_empty = ga.GameAssetResolver(vanilla_root=empty_p)
                tex, mode, miss = resolver_empty.resolve_job_icon_detail("JID_ヴァルキュリウム", icon_name="ヴァルキュリウム")
                self.assertIsNone(tex)
                self.assertEqual(mode, "unconfigured")
                self.assertEqual(miss, "ヴァルキュリウム")
                self.assertIsNone(resolver_empty.load_job_icon("JID_ヴァルキュリウム", icon_name="ヴァルキュリウム"))

            # Round-3 P3-4: Local PNG fallback distinguishes explicit vs explicit_fallback vs auto
            if ga.HAS_PILLOW and ga._PILImage is not None:
                png_dir = empty_p / "job_pngs"
                png_dir.mkdir()
                ga._PILImage.new("RGBA", (32, 32), (80, 120, 200, 255)).save(png_dir / "闘士.png")
                with mock.patch.object(ga, "BUNDLED_JOB_ICONS_DIR", png_dir):
                    r_png = ga.GameAssetResolver(vanilla_root=empty_p)
                    im_ok = r_png.load_job_icon("JID_闘士", icon_name="闘士")
                    self.assertIsNotNone(im_ok)
                    assert im_ok is not None
                    self.assertEqual(im_ok.match_mode, "explicit")
                    self.assertEqual(im_ok.missing_explicit, "")

                    im_fb = r_png.load_job_icon("JID_闘士", icon_name="不存在图标")
                    self.assertIsNotNone(im_fb)
                    assert im_fb is not None
                    self.assertEqual(im_fb.match_mode, "explicit_fallback")
                    self.assertEqual(im_fb.missing_explicit, "不存在图标")

                    im_auto = r_png.load_job_icon("JID_闘士", icon_name="")
                    self.assertIsNotNone(im_auto)
                    assert im_auto is not None
                    self.assertEqual(im_auto.match_mode, "auto")

        if (HERE / ga.ICON_JOB_ARC_REL).is_file():
            resolver_real = ga.GameAssetResolver(vanilla_root=HERE)
            self.assertEqual(resolver_real.detect_job_icon_arc(), ga.ICON_JOB_ARC_REL)
            # Playable male/unrestricted + female-only + dismount fallback
            img_curse = resolver_real.load_job_icon("JID_呪い師", icon_name="呪い師", sex=0)
            self.assertIsNotNone(img_curse)
            assert img_curse is not None and img_curse.pil_image is not None
            self.assertEqual((img_curse.width, img_curse.height), (32, 32))
            self.assertEqual(img_curse.match_mode, "explicit")
            self.assertIn("JID_呪い師男", img_curse.note)

            tex_peg, mode_peg, _ = resolver_real.resolve_job_icon_detail("JID_天翼兵", icon_name="天翼兵", sex=2)
            self.assertEqual(tex_peg, "JID_天翼兵女")
            self.assertEqual(mode_peg, "explicit")

            tex_dm, mode_dm, _ = resolver_real.resolve_job_icon_detail("JID_軽騎兵下馬", icon_name="軽騎兵下馬", sex=0)
            self.assertEqual(tex_dm, "JID_軽騎兵男")
            self.assertEqual(mode_dm, "auto")

            # Round-3 P3-4: Non-下馬 invalid suffix like JID_剣士XX must report explicit_fallback, not auto!
            tex_bad, mode_bad, miss_bad = resolver_real.resolve_job_icon_detail("JID_剣士", icon_name="JID_剣士XX", sex=0)
            self.assertEqual(tex_bad, "JID_剣士男")
            self.assertEqual(mode_bad, "explicit_fallback")
            self.assertEqual(miss_bad, "JID_剣士XX")

            # Round-4 P2: Copying dismount class appearance (e.g. JID_軽騎兵下馬 -> JID_剣士) resolves to
            # JID_軽騎兵男 (stripped explicit 下馬) BEFORE falling back to target JID_剣士男!
            js_dm = jc.JobConfigSession(HERE)
            js_dm.copy_from_job("JID_剣士", "JID_軽騎兵下馬", sections=("appearance",))
            copied_icon = str(js_dm.find_job_row("JID_剣士").values["アイコン名"])
            self.assertEqual(copied_icon, "軽騎兵下馬")
            tex_cp, mode_cp, miss_cp = resolver_real.resolve_job_icon_detail("JID_剣士", icon_name=copied_icon, sex=0)
            self.assertEqual(tex_cp, "JID_軽騎兵男")
            self.assertEqual(mode_cp, "auto")
            self.assertEqual(miss_cp, "")

    def test_p2_growth_skill_learning_links(self) -> None:
        js = jc.JobConfigSession(HERE)

        sword = js.job_skill_learning_links("JID_剣士")
        self.assertTrue(sword["has_growth_bin"])
        self.assertIn("剑术", sword["active_type_names"])
        self.assertIn("步兵", sword["active_type_names"])
        self.assertEqual(len(sword["generic_all"]), 57)
        matched_sids = {e["sid"] for e in sword["generic_matched"]}
        self.assertIn("SID_剣術ＬＶ１", matched_sids)
        self.assertIn("SID_歩行移動術", matched_sids)
        self.assertNotIn("SID_黒魔術ＬＶ１", matched_sids)
        self.assertGreater(len(sword["char_groups"]), 0)
        self.assertGreater(len(sword["char_entries"]), 0)

        valk = js.job_skill_learning_links("JID_ヴァルキュリウム")
        self.assertIn("黑魔法", valk["active_type_names"])
        self.assertIn("白魔法", valk["active_type_names"])
        self.assertIn("骑兵", valk["active_type_names"])
        valk_sids = {e["sid"] for e in valk["generic_matched"]}
        self.assertIn("SID_黒魔術ＬＶ１", valk_sids)
        self.assertIn("SID_白魔術ＬＶ１", valk_sids)
        self.assertIn("SID_騎士の感覚", valk_sids)

        # Updating a job's weapon aptitude immediately reflects in matched generic skills
        f_before = js.job_skill_learning_links("JID_闘士")
        self.assertNotIn("白魔法", f_before["active_type_names"])
        js.update_job_fields("JID_闘士", {"白魔": 2})
        f_after = js.job_skill_learning_links("JID_闘士")
        self.assertIn("白魔法", f_after["active_type_names"])
        self.assertIn("SID_白魔術ＬＶ１", {e["sid"] for e in f_after["generic_matched"]})

    def test_p2_appearance_tab_and_growth_learn_gui(self) -> None:
        def _fail_modal(kind: str):
            def _inner(*args, **kwargs):
                raise AssertionError(f"Unexpected modal dialog ({kind}): args={args!r}")
            return _inner

        opened_skills: list[str] = []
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
            root.geometry("1280x800")
            try:
                ed = JobConfigEditorFrame(
                    root,
                    dict(THEMES["light"]),
                    lambda _s: None,
                    on_open_skill=lambda sid: opened_skills.append(sid),
                )
                ed.pack(fill="both", expand=True)
                ed.load_session(HERE)
                root.update_idletasks()
                assert ed.session is not None

                # Verify 9 tabs with 全部字段与引用 rightmost and 外观与资源 right before it
                self.assertEqual(len(ed.tabs._tabs), 9)
                self.assertEqual(ed.tabs._buttons[-1].cget("text"), "全部字段与引用")
                self.assertEqual(ed.tabs._buttons[-2].cget("text"), "外观与资源")

                # Select JID_ヴァルキュリウム and switch to 外观与资源 tab (lazy load)
                self.assertTrue(ed.select_job_by_id("JID_ヴァルキュリウム"))
                self.assertIsNone(ed._appearance_tab_loaded_key)
                ed.tabs.select(ed._tab_appearance_panel)
                root.update_idletasks()
                self.assertIsNotNone(ed._appearance_tab_loaded_key)
                self.assertGreater(len(ed.app_asset_tree.get_children()), 0)
                self.assertGreater(len(ed.app_anim_tree.get_children()), 0)
                self.assertGreater(len(ed.app_costume_tree.get_children()), 0)
                self.assertIn("BD_266a", ed._app_summary_lbl.cget("text"))

                # Edit アイコン名 via shared StringVar -> marks dirty & draft preview shows [草稿预览]
                ed._basic_vars["アイコン名"].set("闘士")
                self.assertTrue(ed.has_unapplied_draft())
                ed._refresh_appearance_tab_if_active(force=True, use_live_draft=True)
                self.assertIn("草稿预览", ed._app_summary_lbl.cget("text"))

                # Discard draft via copy guard ("否") -> restores applied value before picker
                def _pick_fighter(dlg: tk.Toplevel) -> None:
                    dlg.result = "JID_闘士"
                    dlg.destroy()

                with (
                    mock.patch.object(messagebox, "askyesnocancel", return_value=False) as m_guard,
                    mock.patch.object(ed, "wait_window", side_effect=_pick_fighter),
                ):
                    ed._copy_from_other_job(("appearance",))
                    m_guard.assert_called_once()
                self.assertEqual(ed.session.find_job_row("JID_ヴァルキュリウム").values["アイコン名"], "闘士")
                self.assertEqual(ed.session.find_job_row("JID_ヴァルキュリウム").values["アセットフラグ"], "AID_闘士")
                self.assertEqual(ed._basic_vars["アイコン名"].get(), "闘士")
                self.assertIn("闘士", ed.icon_slot_lbl.cget("text"))

                # Switch to JID_剣士 and test Tab 4 Growth.bin 技能習得 linkage + jump to skill editor
                self.assertTrue(ed.select_job_by_id("JID_剣士"))
                ed.tabs.select(ed._tab_skills)
                root.update_idletasks()
                self.assertGreater(len(ed.growth_learn_tree.get_children()), 0)

                # Jumping without selection shows friendly hint
                with mock.patch.object(messagebox, "showinfo") as m_info:
                    ed._jump_selected_growth_skill()
                    m_info.assert_called_once()

                # Selecting first row and jumping invokes on_open_skill with its SID
                first_gl = ed.growth_learn_tree.get_children()[0]
                expected_sid = ed.growth_learn_tree.item(first_gl, "values")[0]
                ed.growth_learn_tree.selection_set(first_gl)
                ed._jump_selected_growth_skill()
                self.assertEqual(opened_skills, [expected_sid])

                # Toggle all 5 filter modes cleanly via lazy loader
                for mode_lbl in (
                    "仅擅长加成/转职资质 (LID_汎用)",
                    "关联角色专属 (LID_*)",
                    "全部相关 (可用通用+角色)",
                    "全部通用资质 (LID_汎用)",
                    "当前兵种可用资质 (LID_汎用)",
                ):
                    ed._growth_learn_mode.set(mode_lbl)
                    ed._refresh_growth_learn_if_active(force=False)
                    self.assertGreater(len(ed.growth_learn_tree.get_children()), 0, msg=mode_lbl)
            finally:
                root.destroy()

    # ------------------------------------------------------------------
    # Phase 2 wrap-up Review regressions (P2-1..P2-5, P3-6, P3-7)
    # ------------------------------------------------------------------
    def test_p2_review_companion_invalidation_animset_diagnostics_and_growth_rules(self) -> None:
        import time
        import person_config as pc

        iss = ic.ItemConfigSession(HERE)
        ps = pc.PersonConfigSession(HERE, item_skill_session=iss)
        js = jc.JobConfigSession(HERE, item_skill_session=iss, person_session=ps)

        # P2-1: PersonConfigSession learnset & costume mutations invalidate JobConfigSession caches immediately
        gl0 = js.job_skill_learning_links("JID_剣士")
        ap0 = js.job_appearance_summary("JID_剣士")
        base_char_cnt = len(gl0["char_entries"])
        base_cos_cnt = len(ap0["costume_rules"])
        self.assertGreater(len(gl0["char_groups"]), 0)
        target_lid = gl0["char_groups"][0]

        ps.add_learnset_entry(target_lid, level=5, prof_type=0, prof_level=0, skill_id="SID_剣術ＬＶ１")
        ps.add_costume_restriction("PID_カイ", job_id="JID_剣士")
        gl1 = js.job_skill_learning_links("JID_剣士")
        ap1 = js.job_appearance_summary("JID_剣士")
        self.assertEqual(len(gl1["char_entries"]), base_char_cnt + 1)
        self.assertEqual(len(ap1["costume_rules"]), base_cos_cnt + 1)

        # Removing them also invalidates caches immediately
        grp = next(g for g in ps.growth_learn_table().groups if g.name == target_lid)
        ps.remove_learnset_entry(target_lid, len(grp.rows) - 1)
        ps.remove_costume_restriction(len(ps.costume_table().rows) - 1)
        self.assertEqual(len(js.job_skill_learning_links("JID_剣士")["char_entries"]), base_char_cnt)
        self.assertEqual(len(js.job_appearance_summary("JID_剣士")["costume_rules"]), base_cos_cnt)

        # P2-3: アイコン名 must NOT affect AnimSet matching; 天翼兵 must NOT match 聖天翼兵
        peg = js.job_appearance_summary("JID_天翼兵")
        self.assertFalse(any("聖天翼兵" in r["name"] for r in peg["anim_sets"]))
        for r in js.job_appearance_summary("JID_聖天翼兵")["anim_sets"]:
            self.assertIn("推断", r["match_via"])

        fighter_icon_dancer = js.job_appearance_summary(
            "JID_闘士", icon_name_override="踊り子", asset_flag_override="AID_NOT_FOUND"
        )
        self.assertEqual(len(fighter_icon_dancer["anim_sets"]), 0)

        # P2-4: Modified AID with 0 hits must report warning & separate JID/AID counts
        self.assertEqual(fighter_icon_dancer["aid_rule_count"], 0)
        self.assertGreater(fighter_icon_dancer["jid_rule_count"], 0)
        self.assertTrue(fighter_icon_dancer["aid_modified"])
        self.assertTrue(any("AID_NOT_FOUND" in w and "待验证" in w for w in fighter_icon_dancer["warnings"]))

        # P2-5: Usable (=0) weapon/aptitude proficiencies included in generic_matched, separated from specialty (>0)
        sword_gl = js.job_skill_learning_links("JID_剣士")
        self.assertIn("枪术", sword_gl["usable_type_names"])
        self.assertNotIn("枪术", sword_gl["specialty_type_names"])
        self.assertIn("SID_槍術ＬＶ１", {e["sid"] for e in sword_gl["generic_matched"]})
        self.assertNotIn("SID_槍術ＬＶ１", {e["sid"] for e in sword_gl["generic_specialty"]})

        fighter_gl0 = js.job_skill_learning_links("JID_闘士")
        self.assertIn("SID_歩行移動術", {e["sid"] for e in fighter_gl0["generic_matched"]})
        self.assertNotIn("SID_黒魔術ＬＶ１", {e["sid"] for e in fighter_gl0["generic_matched"]})
        js.update_job_fields("JID_闘士", {"黒魔": 0, "白魔": 0})
        fighter_gl1 = js.job_skill_learning_links("JID_闘士")
        self.assertIn("SID_黒魔術ＬＶ１", {e["sid"] for e in fighter_gl1["generic_matched"]})
        self.assertIn("SID_白魔術ＬＶ１", {e["sid"] for e in fighter_gl1["generic_matched"]})

        # P3-6: level=0 & skill_level=0 entries must NOT say "初始 / 固有"; secret books classified separately
        unemp_gl = js.job_skill_learning_links("JID_無職")
        lv0_entries = [e for e in unemp_gl["char_entries"] if e["level"] == 0 and e["skill_level"] == 0]
        self.assertGreater(len(lv0_entries), 0)
        self.assertFalse(any("初始 / 固有" in e["req_text"] for e in lv0_entries))
        self.assertTrue(any("特殊习得 / 条件未确认" in e["req_text"] for e in lv0_entries))
        secret_entries = [e for e in lv0_entries if e["sid"].startswith("SID_秘伝")]
        if secret_entries:
            self.assertTrue(all(e["entry_kind"] == "secret_book" and "秘传技能" in e["req_text"] for e in secret_entries))

        # P3-7: Cached O(1) lookup + lightweight generic-only mode is fast even on JID_無職 (3815 char rows)
        t0 = time.perf_counter()
        fast_gl = js.job_skill_learning_links("JID_無職", include_char_entries=False, include_generic_all=False)
        dt_ms = (time.perf_counter() - t0) * 1000.0
        self.assertEqual(fast_gl["char_entries"], [])
        self.assertGreater(fast_gl["char_entries_count"], 1000)
        self.assertLess(dt_ms, 50.0)

        # Round-2 P2-2 & Round-3 P3-5: bonus_v == -1 with cc_v > 0 must NOT enter usable/generic_matched,
        # yet MUST still appear in generic_specialty even in lightweight mode, and summary keeps sets independent!
        if js.find_job_row("JID_サンドバアル") is not None:
            sb_gl = js.job_skill_learning_links("JID_サンドバアル", include_char_entries=False, include_generic_all=False)
            self.assertNotIn("重装", sb_gl["usable_type_names"])
            self.assertNotIn("SID_体格", {e["sid"] for e in sb_gl["generic_matched"]})
            self.assertIn("重装", sb_gl["specialty_type_names"])
            self.assertIn("SID_体格", {e["sid"] for e in sb_gl["generic_specialty"]})
            self.assertNotIn("其中", sb_gl["summary"])
            self.assertIn("擅长或转职要求:", sb_gl["summary"])

        # Round-2 P2-4 & Round-3 P2-1: Putting a JID_* string in アセットフラグ must NOT pollute
        # EITHER Appearance summary OR find_job_references()!
        peg_bad_aid = js.job_appearance_summary("JID_天翼兵", asset_flag_override="JID_剣士")
        self.assertEqual(peg_bad_aid["aid_rule_count"], 0)
        self.assertNotIn("CD_320#", peg_bad_aid["body_models"])
        self.assertTrue(any("AID_" in w for w in peg_bad_aid["warnings"]))

        orig_peg_aid = str(js.find_job_row("JID_天翼兵").values.get("アセットフラグ", "") or "")
        js.update_job_fields("JID_天翼兵", {"アセットフラグ": ""})
        refs_empty_aid = js.find_job_references("JID_天翼兵")
        js.update_job_fields("JID_天翼兵", {"アセットフラグ": "JID_剣士"})
        refs_bad_aid = js.find_job_references("JID_天翼兵")
        self.assertEqual(len(refs_bad_aid), len(refs_empty_aid))
        js.update_job_fields("JID_天翼兵", {"アセットフラグ": orig_peg_aid})

        # Round-2 P2-3: Clearing skill help in live ItemConfigSession returns "" (no stale vanilla fallback)
        srow = iss.find_editable_skill_row("SID_剣術ＬＶ１")
        self.assertIsNotNone(srow)
        assert srow is not None
        help_key = str(srow.values.get("ヘルプ", "") or "")
        self.assertTrue(bool(js.skill_help("SID_剣術ＬＶ１")))
        iss.set_skill_msg_text(help_key, "")
        self.assertEqual(js.skill_help("SID_剣術ＬＶ１"), "")
        gl_cleared = js.job_skill_learning_links("JID_剣士", include_char_entries=False, include_generic_all=False)
        sw1 = next(e for e in gl_cleared["generic_matched"] if e["sid"] == "SID_剣術ＬＶ１")
        self.assertEqual(sw1["skill_help"], "")

    def test_p2_review_gui_skill_edit_and_cross_editor_refresh_preserves_draft(self) -> None:
        def _fail_modal(kind: str):
            def _inner(*args, **kwargs):
                raise AssertionError(f"Unexpected modal dialog ({kind}): args={args!r}")
            return _inner

        iss = ic.ItemConfigSession(HERE)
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
            root.geometry("1280x800")
            try:
                ed = JobConfigEditorFrame(root, dict(THEMES["light"]), lambda _s: None)
                ed.pack(fill="both", expand=True)
                ed.load_session(HERE, item_skill_session=iss)
                root.update_idletasks()
                assert ed.session is not None

                # P3-7: Growth tree stays lazy (not loaded while on Basic tab)
                self.assertTrue(ed.select_job_by_id("JID_ヴァルキュリウム"))
                self.assertIsNone(ed._growth_tab_loaded_key)

                # P2-2 Scene A: Open Appearance tab (47 costume rules via SID_乗り降り), clear 所持スキル on Skills tab,
                # return to Appearance tab -> Costume list MUST refresh to 0!
                ed.tabs.select(ed._tab_appearance_panel)
                root.update_idletasks()
                self.assertGreater(len(ed.app_costume_tree.get_children()), 0)
                self.assertNotIn("资源关联完整", ed._app_warn_lbl.cget("text"))

                ed.tabs.select(ed._tab_skills)
                root.update_idletasks()
                self.assertIsNotNone(ed._growth_tab_loaded_key)
                ed._select_skill_cat("所持スキル")
                ed._clear_skill_cat()

                ed.tabs.select(ed._tab_appearance_panel)
                root.update_idletasks()
                self.assertEqual(len(ed.app_costume_tree.get_children()), 0)

                # P2-4 UI check: modified invalid AID shows warning and never "资源关联完整"
                ed._basic_vars["アセットフラグ"].set("AID_NOT_FOUND")
                ed._refresh_appearance_tab_if_active(force=True, use_live_draft=True)
                self.assertIn("AID_NOT_FOUND", ed._app_warn_lbl.cget("text"))
                self.assertNotIn("资源关联完整", ed._app_warn_lbl.cget("text"))
                ed._discard_current_draft()

                # P2-2 Scene B: Rename a skill in shared ItemConfigSession while Job editor has an unapplied HP draft,
                # then call refresh_all_views() -> Growth list shows new skill name AND HP draft is preserved!
                self.assertTrue(ed.select_job_by_id("JID_剣士"))
                ed.tabs.select(ed._tab_skills)
                root.update_idletasks()
                ed._stat_vars["HP"].set("91")
                self.assertTrue(ed.has_unapplied_draft())

                srow = iss.find_editable_skill_row("SID_剣術ＬＶ１")
                self.assertIsNotNone(srow)
                assert srow is not None
                name_key = str(srow.values.get("名前", "") or "")
                iss.set_skill_msg_text(name_key, "剑术改名测试")

                ed.refresh_all_views()
                root.update_idletasks()
                names_shown = [ed.growth_learn_tree.item(iid, "text") for iid in ed.growth_learn_tree.get_children()]
                self.assertIn("剑术改名测试", names_shown)
                self.assertEqual(ed._stat_vars["HP"].get(), "91")
                self.assertTrue(ed.has_unapplied_draft())
                ed._discard_current_draft()

                # Round-2 P3-6: Theme change while Appearance tab is inactive invalidates cache so return repaints
                ed.tabs.select(ed._tab_appearance_panel)
                root.update_idletasks()
                self.assertIsNotNone(ed._appearance_tab_loaded_key)
                ed.tabs.select(ed._tab_basic_panel)
                root.update_idletasks()
                ed.apply_theme(dict(THEMES["dark"]))
                self.assertIsNone(ed._appearance_tab_loaded_key)
                ed.tabs.select(ed._tab_appearance_panel)
                root.update_idletasks()
                self.assertIsNotNone(ed._appearance_tab_loaded_key)

                # Round-2 P3-5: Quick sex unlock refreshes header icon & Appearance tab
                ed.session.update_job_fields("JID_剣士", {"性別": 2})
                ed._sync_fields_to_widgets(["性別"])
                if (HERE / ga.ICON_JOB_ARC_REL).is_file():
                    self.assertIn("JID_剣士女", ed._app_icon_meta_lbl.cget("text"))
                with mock.patch.object(ed, "_refresh_header_icon", wraps=ed._refresh_header_icon) as m_hdr:
                    ed._quick_cc_clear("sex")
                    m_hdr.assert_called()
                if (HERE / ga.ICON_JOB_ARC_REL).is_file():
                    self.assertIn("JID_剣士男", ed._app_icon_meta_lbl.cget("text"))

                # Round-2 P2-1 & Round-3 P2-2: Saving to Mod dir syncs _rendered_rev AND refreshes
                # header origin + raw Mod baseline column; subsequent draft survives cross-editor refresh!
                with tempfile.TemporaryDirectory() as td:
                    mod_dir = Path(td) / "romfs"
                    (mod_dir / "GameData").mkdir(parents=True)
                    ed.load_session(HERE, mod_dir, item_skill_session=iss)
                    root.update_idletasks()
                    self.assertTrue(ed.select_job_by_id("JID_剣士"))
                    ed.tabs.select(ed._tab_raw)
                    root.update_idletasks()
                    ed._stat_vars["HP"].set("34")
                    with (
                        mock.patch.object(messagebox, "askyesno", return_value=True),
                        mock.patch.object(messagebox, "showinfo"),
                    ):
                        ed._save_to_mod()
                    self.assertEqual(ed._rendered_rev, ed.session._session_rev)
                    self.assertIn("来源: mod_modified", ed.job_sub_lbl.cget("text"))
                    hp_raw_vals = ed.raw_tree.item("HP", "values")
                    self.assertEqual(hp_raw_vals[3], "34")  # Mod底稿值 refreshed to 34!

                    # Round-3 P3-3: Cross-editor skill rename refreshes left skill filter without clobbering draft
                    ed._stat_vars["HP"].set("48")
                    self.assertTrue(ed.has_unapplied_draft())
                    ed._filter_skill.set("专属检索词XYZ")
                    ed._refresh_job_list(keep_jid=ed._cur_jid)
                    self.assertEqual(len(ed.job_tree.get_children()), 0)

                    ride_row = iss.find_editable_skill_row("SID_乗り降り")
                    self.assertIsNotNone(ride_row)
                    assert ride_row is not None
                    ride_nk = str(ride_row.values.get("名前", "") or "")
                    iss.set_skill_msg_text(ride_nk, "专属检索词XYZ")
                    ed.refresh_all_views()
                    root.update_idletasks()
                    self.assertGreater(len(ed.job_tree.get_children()), 0)
                    self.assertEqual(ed._stat_vars["HP"].get(), "48")
                    self.assertTrue(ed.has_unapplied_draft())
            finally:
                root.destroy()

    # ------------------------------------------------------------------
    # Phase 3 (offline-safe): Job list thumbnails, 乗り物 editor, map_config job sync
    # ------------------------------------------------------------------
    def test_p3_ride_table_edit_validation_merge_g0_and_undo(self) -> None:
        js = jc.JobConfigSession(HERE)

        # 1. RID_無し is read-only; bounds & skill validation enforced
        self.assertFalse(js.ride_is_editable("RID_無し"))
        self.assertTrue(js.ride_is_editable("RID_馬"))
        with self.assertRaises(ValueError):
            js.update_ride_fields("RID_無し", {"価値": 1})
        with self.assertRaisesRegex(ValueError, "超出 s8 范围"):
            js.update_ride_fields("RID_馬", {"速さ#10": 200})
        with self.assertRaisesRegex(ValueError, "超出 u8 范围"):
            js.update_ride_fields("RID_馬", {"価値": 300})

        # Invalid riding skill SID rejected at export validation
        js_bad = jc.JobConfigSession(HERE)
        js_bad.update_ride_fields("RID_馬", {"騎乗スキル1段階": ["SID_NO_SUCH_RIDE_SKILL"]})
        vrep = js_bad.validate_for_export()
        self.assertTrue(any("SID_NO_SUCH_RIDE_SKILL" in e for e in vrep["errors"]))

        # 2. Valid edits (scalars, Lv10 stats, riding skills, all-tiers delta) + unsaved summary
        orig_lv10_spd = js.ride_tier_stats("RID_馬", 10)["速さ"]
        js.update_ride_fields("RID_馬", {"価値": 4, "速さ#10": orig_lv10_spd + 3, "騎乗スキル1段階": ["SID_共なる疾走", "SID_再移動"]})
        self.assertEqual(js.ride_status("RID_馬"), "session_modified")
        self.assertTrue(any("坐骑修改" in p for p in js.unsaved_summary()))

        js.apply_ride_all_tiers_delta("RID_ロシナン", 2)
        self.assertEqual(
            js.ride_tier_stats("RID_ロシナン", 1)["力"],
            int(js.find_ride_row("RID_ロシナン", js.van_job).values["力"]) + 2,
        )

        # 3. 3-way merge & ownership tracking across RomFS & patch project, plus undo & re-export
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            romfs_out = tmp / "romfs_ride"
            proj_out = tmp / "proj_ride"

            # Pre-seed target RomFS with an unrelated ride edit (RID_黒馬 価値=5)
            other = jc.JobConfigSession(HERE)
            other.update_ride_fields("RID_黒馬", {"価値": 5})
            other.export_romfs(romfs_out)
            other.export_project(proj_out)

            # Export our RID_馬 & RID_ロシナン edits -> merges cleanly preserving RID_黒馬
            js.export_romfs(romfs_out)
            js.export_project(proj_out)
            mid = jc.JobConfigSession(HERE, romfs_out)
            self.assertEqual(mid.find_ride_row("RID_馬").values["価値"], 4)
            self.assertEqual(mid.ride_tier_stats("RID_馬", 10)["速さ"], orig_lv10_spd + 3)
            self.assertIn("SID_再移動", mid.find_ride_row("RID_馬").values["騎乗スキル1段階"])
            self.assertEqual(mid.find_ride_row("RID_黒馬").values["価値"], 5)
            self.assertEqual(mt.verify_bin_bytes((romfs_out / "romfs" / "GameData" / "Job.bin").read_bytes()), [])

            # Undo RID_馬 & re-export -> RID_馬 returns to vanilla, RID_黒馬 & RID_ロシナン preserved!
            self.assertTrue(js.undo_ride("RID_馬"))
            js.export_romfs(romfs_out)
            js.export_project(proj_out)
            after_undo = jc.JobConfigSession(HERE, romfs_out)
            self.assertEqual(after_undo.find_ride_row("RID_馬").values["価値"], js.find_ride_row("RID_馬", js.van_job).values["価値"])
            self.assertEqual(after_undo.find_ride_row("RID_黒馬").values["価値"], 5)
            rebuilt = tmp / "rebuilt_ride"
            mp.build_mod(HERE, proj_out, rebuilt)
            re_proj = jc.JobConfigSession(HERE, rebuilt)
            self.assertEqual(re_proj.find_ride_row("RID_黒馬").values["価値"], 5)
            self.assertEqual(re_proj.ride_tier_stats("RID_ロシナン", 1)["力"], js.ride_tier_stats("RID_ロシナン", 1)["力"])

            # 4. G0 save_to_mod_dir compatibility on copied myMod (if present)
            if MYMOD_ROOT.is_dir():
                g0_copy = tmp / "g0_ride"
                shutil.copytree(MYMOD_ROOT, g0_copy)
                g0_js = jc.JobConfigSession(HERE, g0_copy)
                g0_js.update_ride_fields("RID_馬", {"価値": 4})
                rep = g0_js.save_to_mod_dir()
                self.assertTrue(rep["g0_synced"])
                self.assertEqual(mt.verify_bin_bytes((g0_copy / "g0-data" / "GameData" / "Job.bin").read_bytes()), [])
                self.assertEqual(jc.JobConfigSession(HERE, g0_copy).find_ride_row("RID_馬").values["価値"], 4)

    def test_p3_map_config_mod_priority_and_live_job_session_sync(self) -> None:
        import map_config as mc
        from map_config_ui import MapConfigEditorFrame

        with tempfile.TemporaryDirectory() as td:
            mod_dir = Path(td) / "romfs_map_job"
            js = jc.JobConfigSession(HERE)
            js.set_job_text("JID_闘士", "名前", "测试超级斗士")
            js.export_romfs(mod_dir)

            # 1. Disk Mod-priority Job.msbt.zst picked up by MapConfigSession without live JobConfigSession
            ms_disk = mc.MapConfigSession(HERE, mod_dir / "romfs")
            self.assertEqual(ms_disk.catalog.job_name("JID_闘士"), "测试超级斗士")
            self.assertTrue(any(j == "JID_闘士" and nm == "测试超级斗士" for j, nm in ms_disk.catalog.all_jobs))

            # 2. Live JobConfigSession attachment reflects unsaved job renames immediately in MapConfigEditorFrame
            ms_live = mc.MapConfigSession(HERE, job_session=js)
            self.assertEqual(ms_live.catalog.job_name("JID_闘士"), "测试超级斗士")
            js.set_job_text("JID_闘士", "名前", "实时战神斗士")
            self.assertEqual(ms_live.catalog.job_name("JID_闘士"), "实时战神斗士")

            root = tk.Tk()
            root.withdraw()
            try:
                map_ed = MapConfigEditorFrame(root, dict(THEMES["light"]), lambda _s: None)
                map_ed.pack(fill="both", expand=True)
                map_ed.load_session(HERE, job_session=js)
                root.update_idletasks()
                map_ed.p_job_var.set("JID_闘士")
                map_ed.u_vars["ride"].set("RID_デフォルト騎馬")
                self.assertEqual(map_ed._p_job_name_lbl.cget("text"), "实时战神斗士")
                self.assertEqual(map_ed._u_ride_name_lbl.cget("text"), js.ride_name("RID_デフォルト騎馬"))

                js.set_job_text("JID_闘士", "名前", "二次改名斗士")
                map_ed.refresh_job_references()
                self.assertEqual(map_ed._p_job_name_lbl.cget("text"), "二次改名斗士")
            finally:
                root.destroy()

    def test_p3_job_list_thumbnails_and_ride_editor_gui(self) -> None:
        def _fail_modal(kind: str):
            def _inner(*args, **kwargs):
                raise AssertionError(f"Unexpected modal dialog ({kind}): args={args!r}")
            return _inner

        opened_skills: list[str] = []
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
            root.geometry("1280x800")
            try:
                ed = JobConfigEditorFrame(
                    root,
                    dict(THEMES["light"]),
                    lambda _s: None,
                    on_open_skill=lambda sid: opened_skills.append(sid),
                )
                ed.pack(fill="both", expand=True)
                ed.load_session(HERE)
                root.update_idletasks()
                assert ed.session is not None

                # 1. Step async job-list thumbnail hydrator and verify real icons attach when Icon_Job.arc.zst exists
                if (HERE / ga.ICON_JOB_ARC_REL).is_file() and ga.can_decode_bntx():
                    ed._job_thumb_hydrator._step()
                    self.assertGreater(len(ed._job_thumb_hydrator.refs), 0)
                    img_fighter = ed.job_tree.item("JID_闘士", "image")
                    self.assertTrue(bool(img_fighter))

                # 2. Ride editor in Tab 6: select RID_馬, switch to Lv10, edit speed & value, apply, undo
                self.assertTrue(ed.select_job_by_id("JID_軽騎兵"))
                ed._populate_ride_editor("RID_馬", tier=10)
                self.assertEqual(ed._cur_ride_id, "RID_馬")
                self.assertEqual(ed._ride_cur_tier, 10)
                orig_spd = int(ed._ride_stat_vars["速さ"].get())
                ed._ride_stat_vars["速さ"].set(str(orig_spd + 2))
                ed._ride_scalar_vars["価値"].set("4")
                self.assertTrue(ed.has_unapplied_draft())
                self.assertTrue(ed._apply_ride_edits())
                self.assertFalse(ed.has_unapplied_draft())
                self.assertEqual(ed.session.ride_tier_stats("RID_馬", 10)["速さ"], orig_spd + 2)
                self.assertEqual(ed.session.find_ride_row("RID_馬").values["価値"], 4)

                # Shared ride RID_デフォルト騎馬 triggers confirmation when editing
                ed._populate_ride_editor("RID_デフォルト騎馬", tier=1)
                ed._ride_scalar_vars["価値"].set("3")
                with mock.patch.object(messagebox, "askyesno", return_value=False) as m_no:
                    self.assertFalse(ed._apply_ride_edits())
                    m_no.assert_called_once()
                self.assertEqual(ed.session.find_ride_row("RID_デフォルト騎馬").values["価値"], 0)
                ed._discard_current_draft()
                self.assertFalse(ed.has_unapplied_draft())

                # Riding skill jump invokes on_open_skill
                ed._populate_ride_editor("RID_馬")
                tr1 = ed._ride_skill_trees["騎乗スキル1段階"]
                first_sk = tr1.get_children()[0]
                expected_sid = tr1.item(first_sk, "values")[0]
                tr1.selection_set(first_sk)
                ed._jump_ride_skill("騎乗スキル1段階")
                self.assertEqual(opened_skills, [expected_sid])

                # RID_無し disables editor widgets cleanly
                ed._populate_ride_editor("RID_無し")
                self.assertEqual(str(ed._ride_apply_btn.cget("state")), "disabled")
            finally:
                root.destroy()

    def test_p3_review_ride_declared_bounds_kind_and_empty_skill_set(self) -> None:
        js = jc.JobConfigSession(HERE)

        # P2 #3: single-field edits enforce table's declared extra bounds
        for field, bad_val in (
            ("固有", 16),
            ("価値", 11),
            ("名声経験", 101),
            ("HP", 100),
            ("速さ#10", -100),
        ):
            with self.assertRaisesRegex(ValueError, "超出表内声明范围"):
                js.update_ride_fields("RID_馬", {field: bad_val})

        # P2 #3: batch all-tiers delta clamps to [-99, 99], not [-128, 127]
        js.apply_ride_all_tiers_delta("RID_馬", 200)
        for tier in range(1, jc.RIDE_STAT_TIERS + 1):
            st = js.ride_tier_stats("RID_馬", tier)
            for jp, _ in jc.STAT_FIELDS[:9]:
                self.assertEqual(st[jp], 99)
        js.apply_ride_all_tiers_delta("RID_馬", -300)
        for tier in range(1, jc.RIDE_STAT_TIERS + 1):
            st = js.ride_tier_stats("RID_馬", tier)
            for jp, _ in jc.STAT_FIELDS[:9]:
                self.assertEqual(st[jp], -99)
        self.assertEqual(js.validate_for_export()["errors"], [])

        # P2 #3: newly mutated out-of-declared-bounds value is blocked at export validation
        js_new_oob = jc.JobConfigSession(HERE)
        js_new_oob.find_ride_row("RID_馬").values["価値"] = 20
        js_new_oob.find_ride_row("RID_馬").values["HP#2"] = 120
        v_new = js_new_oob.validate_for_export()
        self.assertTrue(any("価値" in e or "稀有价值" in e for e in v_new["errors"]))
        self.assertTrue(any("HP#2" in e for e in v_new["errors"]))

        # P2 #3: pre-existing out-of-declared-bounds value in base Mod emits warning and allows
        # in-place save AND cross-directory export_romfs / export_project without blocking unrelated edits
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            base_mod = tmp / "legacy_oob_mod"
            gd_dir = base_mod / "romfs" / "GameData"
            gd_dir.mkdir(parents=True)
            bf = gb.read_bin(HERE / "GameData" / "Job.bin")
            r_horse = next(r for r in bf.table("乗り物").rows if r.key == "RID_馬")
            r_horse.values["価値"] = 20  # valid u8, outside declared [0, 10]
            r_horse.values["HP#2"] = 120  # valid s8, outside declared [-99, 99]
            (gd_dir / "Job.bin").write_bytes(gb.write_bin(bf))

            js_legacy = jc.JobConfigSession(HERE, base_mod)
            # Editing an unrelated field while passing unchanged legacy 価値=20 succeeds
            js_legacy.update_ride_fields("RID_馬", {"価値": 20, "名声経験": 50})
            v_leg = js_legacy.validate_for_export()
            self.assertEqual(v_leg["errors"], [])
            self.assertTrue(any("底稿原有" in w and "稀有价值" in w for w in v_leg["warnings"]))
            self.assertTrue(any("底稿原有" in w and "HP#2" in w for w in v_leg["warnings"]))

            # Cross-directory export_romfs & export_project preserve legacy OOB + apply new edit
            new_romfs = tmp / "new_romfs_out"
            new_proj = tmp / "new_proj_out"
            js_legacy.export_romfs(new_romfs)
            js_legacy.export_project(new_proj)

            re_romfs = jc.JobConfigSession(HERE, new_romfs)
            self.assertEqual(re_romfs.find_ride_row("RID_馬").values["価値"], 20)
            self.assertEqual(re_romfs.find_ride_row("RID_馬").values["HP#2"], 120)
            self.assertEqual(re_romfs.find_ride_row("RID_馬").values["名声経験"], 50)
            self.assertEqual(mt.verify_bin_bytes((new_romfs / "romfs" / "GameData" / "Job.bin").read_bytes()), [])

            rebuilt = tmp / "rebuilt_legacy_oob"
            mp.build_mod(HERE, new_proj, rebuilt)
            re_proj = jc.JobConfigSession(HERE, rebuilt)
            self.assertEqual(re_proj.find_ride_row("RID_馬").values["価値"], 20)
            self.assertEqual(re_proj.find_ride_row("RID_馬").values["HP#2"], 120)
            self.assertEqual(re_proj.find_ride_row("RID_馬").values["名声経験"], 50)

            # Target directory already has pre-existing OOB (RID_馬 価値=20); unrelated vanilla edit exports cleanly
            js_van_other = jc.JobConfigSession(HERE)
            js_van_other.update_ride_fields("RID_黒馬", {"名声経験": 40})
            js_van_other.export_romfs(new_romfs)
            js_van_other.export_project(new_proj)
            re_merged = jc.JobConfigSession(HERE, new_romfs)
            self.assertEqual(re_merged.find_ride_row("RID_馬").values["価値"], 20)
            self.assertEqual(re_merged.find_ride_row("RID_黒馬").values["名声経験"], 40)

            # Changing legacy field to another out-of-bounds value is still rejected (edit + export)
            with self.assertRaisesRegex(ValueError, "超出表内声明范围"):
                js_legacy.update_ride_fields("RID_馬", {"価値": 15})
            js_legacy.find_ride_row("RID_馬").values["価値"] = 15
            with self.assertRaisesRegex(ValueError, "超出表内声明范围"):
                js_legacy.export_romfs(tmp / "should_fail_romfs")
            with self.assertRaisesRegex(ValueError, "超出表内声明范围"):
                js_legacy.export_project(tmp / "should_fail_proj")

            # Fixing legacy OOB value back into valid range exports cleanly with zero warnings for that field
            js_legacy.find_ride_row("RID_馬").values["価値"] = 5
            js_legacy.find_ride_row("RID_馬").values["HP#2"] = 10
            fixed_romfs = tmp / "fixed_romfs_out"
            js_legacy.export_romfs(fixed_romfs)
            self.assertEqual(jc.JobConfigSession(HERE, fixed_romfs).find_ride_row("RID_馬").values["価値"], 5)
            self.assertEqual(jc.JobConfigSession(HERE, fixed_romfs).find_ride_row("RID_馬").values["HP#2"], 10)

        # P3 #5: ride_info() reflects live 種類 edits & uses official CNzh labels
        js_kind = jc.JobConfigSession(HERE)
        self.assertEqual(js_kind.ride_info("RID_馬")["type"], "马")
        self.assertEqual(js_kind.ride_info("RID_デフォルト駝鳥")["type"], "欧鲁尼乌斯")
        self.assertEqual(js_kind.ride_info("RID_デフォルト天馬")["type"], "飞马")
        js_kind.update_ride_fields("RID_馬", {"種類": 4})
        self.assertEqual(js_kind.ride_info("RID_馬")["type"], "飞龙")

        # P3 #6: explicit empty target_skill_ids=set() MUST NOT skip riding-skill validation
        js_empty = jc.JobConfigSession(HERE)
        js_empty.update_ride_fields("RID_馬", {"騎乗スキル1段階": ["SID_NO_SUCH_RIDE_SKILL"]})
        v_empty = js_empty.validate_for_export(target_skill_ids=set())
        self.assertTrue(any("SID_NO_SUCH_RIDE_SKILL" in e for e in v_empty["errors"]))

    def test_p3_review_map_standalone_ride_msbt_staging_and_fast_refresh(self) -> None:
        import map_config as mc
        import mod_session_base as msb
        import mod_viewer as mv

        # P2 #2: standalone MapConfigSession resolves Ride.msbt.zst names identically to JobConfigSession
        ms_van = mc.MapConfigSession(HERE)
        self.assertEqual(ms_van.catalog.ride_name("RID_馬"), "野生马")
        self.assertEqual(ms_van.catalog.ride_name("RID_ロシナン"), "罗西南")
        self.assertEqual(ms_van.catalog.ride_name("RID_ブーケパラス"), "布克发拉斯")
        self.assertEqual(ms_van.catalog.ride_name("RID_デフォルト騎馬"), "马")

        # P2 #2: Mod-priority Ride.msbt.zst works consistently in BOTH standalone MapConfigSession & JobConfigSession
        with tempfile.TemporaryDirectory() as td:
            mod_root = Path(td) / "ride_msg_mod" / "romfs"
            msg_dir = mod_root / "Msg" / "CNzh"
            msg_dir.mkdir(parents=True)
            doc = msbt.load_doc(str(HERE / "CNzh" / "Ride.msbt.zst"))
            doc.set_text("MRID_Horse", "赤兔神驹")
            (msg_dir / "Ride.msbt.zst").write_bytes(msb.compress_msbt_doc(doc))

            ms_mod = mc.MapConfigSession(HERE, mod_root)
            js_mod = jc.JobConfigSession(HERE, mod_root)
            self.assertEqual(ms_mod.catalog.ride_name("RID_馬"), "赤兔神驹")
            self.assertEqual(js_mod.ride_name("RID_馬"), "赤兔神驹")

        # P2 #1: ModViewer._stage_editor_sessions() re-attaches map <-> job session on Mod/baseline switch
        class _DummyViewer:
            _item_editor = None
            _skill_editor = None
            _person_editor = None
            _map_editor = object()
            _job_editor = object()

            def _live_companion_bins(self) -> dict[str, gb.BinFile]:
                return {}

        staged = mv.ModViewerApp._stage_editor_sessions(_DummyViewer(), HERE / "GameData", None)
        self.assertIn("map", staged)
        self.assertIn("job", staged)
        self.assertIs(staged["map"].catalog._job_session, staged["job"])

        # P2 #4: refresh_job_catalog() snapshots _cur_msg_texts() once instead of per-job (137x speedup)
        js_staged = staged["job"]
        ms_staged = staged["map"]
        js_staged.set_job_text("JID_闘士", "名前", "切换基线后实时斗士")
        calls = 0
        orig_cur_msgs = js_staged._cur_msg_texts

        def _counted_cur_msgs() -> dict[str, str]:
            nonlocal calls
            calls += 1
            return orig_cur_msgs()

        with mock.patch.object(js_staged, "_cur_msg_texts", side_effect=_counted_cur_msgs):
            ms_staged.refresh_job_catalog()
        self.assertEqual(calls, 1)
        self.assertEqual(ms_staged.catalog.job_name("JID_闘士"), "切换基线后实时斗士")
        self.assertTrue(
            any(j == "JID_闘士" and nm == "切换基线后实时斗士" for j, nm in ms_staged.catalog.all_jobs)
        )


if __name__ == "__main__":
    unittest.main()
