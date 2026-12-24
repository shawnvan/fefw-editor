"""Unit & integration tests for merge_adapters.py, person_config.py, and person_config_ui.py."""
from __future__ import annotations

import copy
import hashlib
from pathlib import Path
import shutil
import struct
import tempfile
import unittest

import zstandard as zstd

import g0_plan
import gamedata_bin as gb
import merge_adapters as ma
import mod_project as mp
import msbt
import person_config as pc

ROOT = Path(__file__).resolve().parent
GAMEDATA = ROOT / "GameData"
VEYLE = ROOT / "FEFW-Veyle"
MYMOD = ROOT / "myMod" / "mods" / "我画猪猪-主Mod"


class PersonAndMergeTests(unittest.TestCase):
    def test_pid_fnv1_hash_and_serial_slots(self):
        p_path = GAMEDATA / "Person.bin"
        if not p_path.is_file():
            self.skipTest("GameData/Person.bin not present")
        pbf = gb.read_bin(p_path)
        self.assertEqual(ma.check_pid_hash_collisions(pbf, "PID_Unique_Hero_999"), [])
        self.assertTrue(ma.check_pid_hash_collisions(pbf, "PID_カイ"))
        self.assertTrue(ma.check_pid_hash_collisions(pbf, "BadName"))
        slots = ma.available_serial_slots(pbf)
        self.assertEqual(slots[:8], [42, 43, 44, 45, 46, 47, 48, 49])

    def test_merge_person_and_reliance_slot_remap_and_matrix_75(self):
        p_path = GAMEDATA / "Person.bin"
        r_path = GAMEDATA / "Reliance.bin"
        if not (p_path.is_file() and r_path.is_file() and (ROOT / "CNzh" / "Person.msbt.zst").is_file()):
            self.skipTest("Vanilla fixtures missing")

        # Create Mod A and Mod B that both allocate serial slot 43 and expand Reliance 73 -> 74
        sa = pc.PersonConfigSession(ROOT)
        ra = sa.clone_or_create_person(
            "PID_カイ", "PID_ModA_Hero", name_zh="角色甲", short_ident="ModA", allocate_serial=True
        )
        sb = pc.PersonConfigSession(ROOT)
        rb = sb.clone_or_create_person(
            "PID_セオドラ", "PID_ModB_Hero", name_zh="角色乙", short_ident="ModB", allocate_serial=True
        )
        # Verify both picked slot 42 initially (first free slot)
        self.assertEqual(ra["serial"], 42)
        self.assertEqual(rb["serial"], 42)

        # Set a custom compatibility between ModB and Kai (index 1)
        col = "相性(縦軸と横軸の並び、数を揃える)"
        sb.reliance_matrix_table().rows[-1].values[col][1] = 3

        merged_p, merged_r, info = ma.merge_person_and_reliance(
            p_path.read_bytes(),
            gb.write_bin(sa.cur_bins["person"]),
            gb.write_bin(sb.cur_bins["person"]),
            r_path.read_bytes(),
            gb.write_bin(sa.cur_bins["reliance"]),
            gb.write_bin(sb.cur_bins["reliance"]),
        )
        g0_plan.parse_container(merged_p)
        g0_plan.parse_container(merged_r)

        # Mod B's slot 42 must be remapped to 43
        self.assertEqual(info["slot_remaps"], {"PID_ModB_Hero": {"from": 42, "to": 43}})
        self.assertEqual(info["reliance"]["matrix_dim"], 75)
        self.assertEqual(info["reliance"]["conflicts"], [])

        mp_bf = gb.read_bin(merged_p)
        rows = {r.key: r for r in mp_bf.table("個人").rows}
        self.assertEqual(rows["PID_ModA_Hero"].values["通し番号"], 42)
        self.assertEqual(rows["PID_ModB_Hero"].values["通し番号"], 43)

        mr_bf = gb.read_bin(merged_r)
        sup = mr_bf.table("支援一覧")
        self.assertEqual(len(sup.rows), 75)
        self.assertTrue(all(len(r.values[col]) == 75 for r in sup.rows))
        self.assertEqual(sup.rows[-1].key, "RID_ModB_Hero")
        self.assertEqual(sup.rows[-1].values[col][1], 3)

    def test_merge_mymod_and_veyle_gamedata_dirs(self):
        if not (GAMEDATA.is_dir() and (VEYLE / "romfs" / "GameData").is_dir() and (MYMOD / "g0-data" / "GameData").is_dir()):
            self.skipTest("GameData / FEFW-Veyle / myMod fixtures missing")

        with tempfile.TemporaryDirectory() as tmp:
            out_gd = Path(tmp) / "merged_gd"
            rep = ma.merge_gamedata_dirs(
                GAMEDATA,
                MYMOD / "g0-data" / "GameData",
                VEYLE / "romfs" / "GameData",
                out_gd,
            )
            self.assertEqual(rep["conflicts"], [])
            for p in sorted(out_gd.rglob("*.bin")):
                g0_plan.parse_container(p.read_bytes())
                gb.read_bin(p)
            p_rows = {r.key for r in gb.read_bin(out_gd / "Person.bin").table("個人").rows}
            self.assertIn("PID_Veyle", p_rows)
            self.assertTrue(any(k.startswith("PID_G0_") for k in p_rows))

    def test_sarc_bntx_roundtrip_and_three_way_merge(self):
        face_arc = VEYLE / "romfs" / "Layout" / "Textures" / "Face.arc.zst"
        icon_arc = VEYLE / "romfs" / "Layout" / "Textures" / "Icon_Skill.arc.zst"
        if not (face_arc.is_file() and icon_arc.is_file()):
            self.skipTest("FEFW-Veyle SARC/BNTX fixtures missing")

        dctx = zstd.ZstdDecompressor()
        icon_entries = ma.parse_sarc(dctx.decompress(icon_arc.read_bytes()))
        icon_bntx = icon_entries["timg/__Combined.bntx"]
        parsed_icon = ma.parse_bntx(icon_bntx)
        rebuilt_icon = ma.build_bntx(parsed_icon)

        # Verify ResDic lookup on every texture in rebuilt BNTX
        dict_off = struct.unpack_from("<Q", rebuilt_icon, 0x38)[0]
        _, cnt = struct.unpack_from("<4sI", rebuilt_icon, dict_off)
        self.assertEqual(cnt, len(parsed_icon["textures"]))
        nodes = []
        for i in range(cnt + 1):
            ref, l, r, nptr = struct.unpack_from("<iHHQ", rebuilt_icon, dict_off + 8 + i * 16)
            nlen = struct.unpack_from("<H", rebuilt_icon, nptr)[0]
            nodes.append((ref, l, r, rebuilt_icon[nptr + 2 : nptr + 2 + nlen]))
        for idx in range(1, cnt + 1):
            tgt = nodes[idx][3]
            cur, prev = nodes[0][1], 0
            while nodes[cur][0] > nodes[prev][0]:
                prev = cur
                cur = nodes[cur][2] if ma._resdic_bit(tgt, nodes[cur][0]) else nodes[cur][1]
            self.assertEqual(cur, idx)

        # Simulate two mods adding two distinct textures to Face.arc.zst (base = without last texture)
        face_sarc = dctx.decompress(face_arc.read_bytes())
        face_bntx = ma.parse_sarc(face_sarc)["timg/__Combined.bntx"]
        p_full = ma.parse_bntx(face_bntx)
        p_base = copy.deepcopy(p_full)
        last_tex = p_base["textures"].pop()  # FID_Veyle
        base_arc = zstd.ZstdCompressor(level=3).compress(
            ma.build_sarc({"timg/__Combined.bntx": ma.build_bntx(p_base)})
        )

        # Ours adds a second portrait texture FID_CustomHero
        p_ours = copy.deepcopy(p_base)
        custom_tex = copy.deepcopy(last_tex)
        custom_tex["name"] = "FID_CustomHero"
        p_ours["textures"].append(custom_tex)
        ours_arc = zstd.ZstdCompressor(level=3).compress(
            ma.build_sarc({"timg/__Combined.bntx": ma.build_bntx(p_ours)})
        )

        merged_arc, m_info = ma.merge_sarc_bntx(base_arc, face_arc.read_bytes(), ours_arc, compressed=True)
        self.assertEqual(m_info["conflicts"], [])
        self.assertEqual(m_info["bntx"]["timg/__Combined.bntx"]["added"], ["FID_CustomHero"])
        merged_bntx = ma.parse_bntx(ma.parse_sarc(dctx.decompress(merged_arc))["timg/__Combined.bntx"])
        names = [t["name"] for t in merged_bntx["textures"]]
        self.assertIn("FID_Veyle", names)
        self.assertIn("FID_CustomHero", names)
        self.assertEqual(len(names), len(p_full["textures"]) + 1)

    def test_spine_portrait_validation_and_person_session_g0_sync(self):
        veyle_spine = VEYLE / "romfs" / "UI" / "Face" / "VeylePort"
        if not (veyle_spine.is_dir() and (MYMOD / "g0-data" / "resources.bin").is_file()):
            self.skipTest("VeylePort or myMod fixtures missing")

        info = ma.validate_spine_portrait_dir(veyle_spine, "VeylePort")
        self.assertEqual(info["spine_version"], "4.1.24")
        self.assertTrue(info["spdb_matched"])

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            bad_dir = t / "BadPort"
            bad_dir.mkdir()
            with self.assertRaises(ValueError):
                ma.validate_spine_portrait_dir(bad_dir, "BadPort")

            # Copy G0 mod subset and test save_to_mod_dir + G0 plan sync
            copy_mod = t / "g0_copy"
            for sub in (
                "g0-data/GameData/Person.bin",
                "g0-data/GameData/Person.bin.plan",
                "g0-data/GameData/Growth.bin",
                "g0-data/GameData/Growth.bin.plan",
                "g0-data/GameData/AssetTable.bin",
                "g0-data/GameData/AssetTable.bin.plan",
                "g0-data/GameData/Profile.bin",
                "g0-data/GameData/Profile.bin.plan",
                "g0-data/Msg/CNzh/Person.msbt.zst",
                "g0-data/Msg/CNzh/Person.msbt.zst.plan",
                "g0-data/resources.bin",
                "resource-manifest.json",
            ):
                dst = copy_mod / sub
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(MYMOD / sub, dst)

            # 1) Valid G0 sync: clone with registered files (Person/Growth/AssetTable/Person.msbt)
            sess = pc.PersonConfigSession(ROOT, copy_mod)
            sess.clone_or_create_person(
                "PID_カイ",
                "PID_Test_RouteB_Girl",
                name_zh="测试女主",
                short_ident="TestGirl",
                allocate_serial=False,
                clone_profile=False,
                face_id="VeylePort",
                spine_dir=veyle_spine,
            )
            res = sess.save_to_mod_dir()
            self.assertTrue(res["g0_synced"])
            self.assertFalse(sess.has_unsaved_changes())
            self.assertTrue((copy_mod / "g0-data" / "UI" / "Face" / "VeylePort" / "VeylePort.spdb").is_file())

            # Verify Person.bin.plan AND AssetTable.bin.plan AND Growth.bin.plan AND manifest SHA-256 all synced
            for rel_bin in ("Person.bin", "Growth.bin", "AssetTable.bin"):
                van_b = (GAMEDATA / rel_bin).read_bytes()
                saved_b = (copy_mod / "g0-data" / "GameData" / rel_bin).read_bytes()
                expected_plan = g0_plan.encode_table_plan(g0_plan.plan_table(van_b, saved_b))
                self.assertEqual(
                    (copy_mod / "g0-data" / "GameData" / f"{rel_bin}.plan").read_bytes(),
                    expected_plan,
                )
            import json as _json
            man = _json.loads((copy_mod / "resource-manifest.json").read_text(encoding="utf-8"))
            asset_ent = next(e for e in man["files"] if e["path"] == "GameData/AssetTable.bin")
            self.assertEqual(
                asset_ent["source_sha256"],
                hashlib.sha256((copy_mod / "g0-data" / "GameData" / "AssetTable.bin").read_bytes()).hexdigest(),
            )

            # 2) Strict G0 validation: unregistered file (Costume/Roster/Reliance) must fail BEFORE writing anything
            import hashlib as _hl
            pre_person_sha = _hl.sha256((copy_mod / "g0-data" / "GameData" / "Person.bin").read_bytes()).hexdigest()
            pre_res_sha = _hl.sha256((copy_mod / "g0-data" / "resources.bin").read_bytes()).hexdigest()
            sess.update_person_row("PID_Test_RouteB_Girl", {"HP": 55})
            sess.add_costume_restriction("PID_Test_RouteB_Girl", job_id="JID_戦車兵")
            with self.assertRaises(ValueError):
                sess.save_to_mod_dir()
            self.assertTrue(sess.has_unsaved_changes())
            self.assertEqual(
                _hl.sha256((copy_mod / "g0-data" / "GameData" / "Person.bin").read_bytes()).hexdigest(),
                pre_person_sha,
            )
            self.assertEqual(
                _hl.sha256((copy_mod / "g0-data" / "resources.bin").read_bytes()).hexdigest(),
                pre_res_sha,
            )

            # 3) Missing resources.bin in a G0 pack (has g0-data/ and resource-manifest.json) must fail BEFORE writing
            (copy_mod / "g0-data" / "resources.bin").unlink()
            with self.assertRaises(FileNotFoundError):
                sess.save_to_mod_dir()
            self.assertTrue(sess.has_unsaved_changes())
            self.assertEqual(
                _hl.sha256((copy_mod / "g0-data" / "GameData" / "Person.bin").read_bytes()).hexdigest(),
                pre_person_sha,
            )

    def test_person_config_gui_smoke(self):
        import tkinter as tk
        from mod_viewer import ModViewerApp

        if not (GAMEDATA / "Person.bin").is_file():
            self.skipTest("GameData/Person.bin not present")
        try:
            app = ModViewerApp(vanilla_dir=ROOT, mod_dir=MYMOD if MYMOD.is_dir() else None, initial_mode="person_edit")
        except tk.TclError as exc:
            self.skipTest(f"Tk display unavailable: {exc}")
        from test_mod_ref_guard import expect_edit_previews
        expect_edit_previews(self, 'PID_')
        app.withdraw()
        try:
            app.update_idletasks()
            ed = app._person_editor
            self.assertIsNotNone(ed)
            assert ed is not None
            self.assertIsNotNone(ed.session)
            assert ed.session is not None
            self.assertGreater(len(ed.person_tree.get_children()), 100)

            # Initialize map_edit too, then verify corrupted BattleField.bin in target Mod rolls back ALL editors
            app._mode.set("map_edit")
            app._on_mode_change()
            self.assertIsNotNone(app._map_editor)
            app._mode.set("person_edit")
            app._on_mode_change()
            from unittest.mock import patch as _mock_patch
            with tempfile.TemporaryDirectory() as bad_tmp:
                bad_mod = Path(bad_tmp) / "bad_mod"
                (bad_mod / "GameData").mkdir(parents=True)
                (bad_mod / "GameData" / "BattleField.bin").write_bytes(b"CORRUPTED_BF")
                prev_mod_dir = app.mod_dir
                prev_mod_lbl = app.mod_lbl.cget("text")
                prev_sess_mod_gd = ed.session.mod_gd
                prev_map_romfs = app._map_editor.session.mod_romfs
                with _mock_patch("mod_viewer.messagebox.askyesno", return_value=True):
                    with self.assertRaises(Exception):
                        app.set_mod_dir(bad_mod)
                self.assertEqual(app.mod_dir, prev_mod_dir)
                self.assertEqual(app.mod_lbl.cget("text"), prev_mod_lbl)
                self.assertEqual(app._person_editor.session.mod_gd, prev_sess_mod_gd)
                self.assertEqual(app._map_editor.session.mod_romfs, prev_map_romfs)

            ed.person_tree.selection_set("PID_カイ")
            ed._on_person_select(tk.Event())
            self.assertEqual(ed._cur_pid, "PID_カイ")

            # Verify Chinese names & effect hints across identity, asset, reliance, raw, and pickers
            self.assertTrue(any(" — " in v for v in ed._job_combo["values"]))
            self.assertIn("兵种:", ed._identity_hint_lbl.cget("text"))
            self.assertIn("参考原型角色", ed._asset_hint_lbl.cget("text"))
            self.assertIn("hint", ed.raw_tree["columns"])
            self.assertIn("effect", ed.costume_tree["columns"])
            # Check raw_tree hint resolves Chinese name for 兵種 / 成長リスト
            job_raw_vals = ed.raw_tree.item("兵種", "values")
            self.assertTrue(job_raw_vals[2])
            # Check reliance partner includes Chinese name alongside PID
            rel_txt = ed.reliance_summary_lbl.cget("text")
            if "PID_" in rel_txt:
                self.assertIn("(", rel_txt)

            # Verify inline item Chinese names and skill effect previews update dynamically
            ed._pvar("初期アイテム").set("IID_イデアの弓")
            ed._pvar("強制スキル").set("SID_大地の天冠")
            item_prev = ed._item_skill_previews["初期アイテム"][1].cget("text")
            skill_prev = ed._item_skill_previews["強制スキル"][1].cget("text")
            self.assertIn("伊地亚之弓", item_prev)
            self.assertIn("威力18", item_prev)
            self.assertIn("大地之天冠", skill_prev)
            self.assertIn("攻击力+7", skill_prev)
            self.assertIn("effect", ed.learn_tree["columns"])

            # Verify SkillPickerDialog fed by session.skill_picker_entries() has rich effect summaries
            from item_config_ui import SkillPickerDialog
            skills = ed.session.skill_picker_entries()
            dlg = SkillPickerDialog(app, "测试技能选择器", skills, app.palette)
            try:
                children = dlg.tree.get_children()
                self.assertGreater(len(children), 100)
                first_vals = dlg.tree.item(children[0], "values")
                self.assertTrue(first_vals[0])  # non-empty effect summary
                self.assertNotIn("SID_[e]", first_vals[1])
                dlg.tree.selection_set(children[0])
                dlg._on_select(tk.Event())
                self.assertIn(first_vals[1], dlg._detail_lbl.cget("text"))
            finally:
                dlg.destroy()

            ed._pvar("HP").set("45")
            ed.prf_vars["身長(cm)"].set("177")
            ed._apply_edits()
            self.assertEqual(ed.session.find_person_row("PID_カイ").values["HP"], 45)
            self.assertEqual(ed.session.find_profile_row("PID_カイ").values["身長(cm)"], 177)
            # Verify GUI edits serialize cleanly back to binary
            re_p = gb.read_bin(gb.write_bin(ed.session.cur_bins["person"]))
            self.assertEqual(next(r for r in re_p.table("個人").rows if r.key == "PID_カイ").values["HP"], 45)
            self.assertTrue(ed.has_unsaved_changes())
            self.assertTrue(any("角色与立绘" in s for s in app._unsaved_editor_parts()))

            # Verify Class & Auto-Growth tab UI + JobPickerDialog + GrowthListStepDialog
            ed._jump_to_growth_tab()
            self.assertEqual(app.update_idletasks() or ed.nb.select(), str(ed._class_growth_tab))
            pre_jids = [ed.pre_jobs_tree.item(iid, "values")[2] for iid in ed.pre_jobs_tree.get_children()]
            post_jids = [ed.post_jobs_tree.item(iid, "values")[2] for iid in ed.post_jobs_tree.get_children()]
            self.assertIn("JID_飛駝兵下馬", pre_jids)
            self.assertIn("JID_バーディンガー", post_jids)
            self.assertTrue(ed._auto_skill_vars[1].get())
            self.assertTrue(ed._auto_skill_vars[6].get())
            self.assertTrue(ed._auto_skill_vars[9].get())
            self.assertIn("578", ed._auto_skill_mask_lbl.cget("text"))
            self.assertGreaterEqual(len(ed.growth_tree.get_children()), 5)

            # Toggle bit 0 (剣) -> 578 + 1 = 579
            ed._auto_skill_vars[0].set(True)
            ed._on_auto_skill_check_toggle()
            self.assertEqual(ed._pvar("自動成長適用技能").get(), "579")
            ed._apply_edits()
            self.assertEqual(ed.session.find_person_row("PID_カイ").values["自動成長適用技能"], 579)

            # Verify JobPickerDialog & GrowthListStepDialog instantiate cleanly
            from person_config_ui import GrowthListStepDialog, JobPickerDialog
            jdlg = JobPickerDialog(
                app, "测试兵种选择器", ed.session.job_picker_entries(), app.palette,
                initial_value="JID_軽騎兵", show_dismount_option=True,
            )
            try:
                self.assertGreater(len(jdlg.tree.get_children()), 30)
                self.assertTrue(jdlg.tree.exists("JID_軽騎兵"))
            finally:
                jdlg.destroy()

            gdlg = GrowthListStepDialog(
                app, ed.session, "GLID_カイ", app.palette,
                category=0, level_col="20", initial_token="軽騎兵",
            )
            try:
                self.assertIn("JID_軽騎兵", gdlg._preview_lbl.cget("text"))
            finally:
                gdlg.destroy()

            # Verify no spurious AssetTable rule created when only editing stats on rule-less character
            ruleless_pid = next(
                r.key for r in ed.session.person_table().rows
                if r.key and ed.session.find_primary_asset_rule(r.key) is None
            )
            ed.person_tree.selection_set(ruleless_pid)
            ed._on_person_select(tk.Event())
            was_asset_dirty = ed.session.dirty_bins["asset"]
            ed._pvar("HP").set("42")
            ed._apply_edits()
            self.assertEqual(ed.session.dirty_bins["asset"], was_asset_dirty)
            self.assertIsNone(ed.session.find_primary_asset_rule(ruleless_pid))

            # Verify saving Item/Skill refreshes previews without wiping unsaved Person form drafts
            ed.person_tree.selection_set("PID_カイ")
            ed._on_person_select(tk.Event())
            ed._name_zh_var.set("草稿未保存名称")
            ed._pvar("初期アイテム").set("IID_鉄の剣")
            app._sync_item_skill_views()
            self.assertEqual(ed._name_zh_var.get(), "草稿未保存名称")
            self.assertEqual(ed._pvar("初期アイテム").get(), "IID_鉄の剣")
            self.assertIn("铁剑", ed._item_skill_previews["初期アイテム"][1].cget("text"))

            # Verify atomic _apply_edits across Person + AssetTable (invalid float must not leave partial 力 edit)
            orig_str = ed.session.find_person_row("PID_カイ").values["力"]
            ed._pvar("力").set(str(orig_str + 5))
            ed._avar("全身").set("not_a_float")
            with _mock_patch("person_config_ui.messagebox.showerror") as m_err:
                ed._apply_edits()
                self.assertTrue(m_err.called)
            self.assertEqual(ed.session.find_person_row("PID_カイ").values["力"], orig_str)
            ed._pvar("力").set(str(orig_str))
            ed._avar("全身").set(ed._loaded_asset_fields.get("全身", "1"))

            # Verify live Person reference blocks deleting newly added skill in Skill editor
            app._mode.set("skill_edit")
            app._on_mode_change()
            sk_sess = app._skill_editor.session
            assert sk_sess is not None
            new_sk_idx = sk_sess.clone_skill_row(0, "SID_TEST_LIVE_PERSON_REF", new_name_zh="活引用测试特技")
            app._mode.set("person_edit")
            app._on_mode_change()
            orig_forced = list(ed.session.find_person_row("PID_カイ").values.get("強制スキル") or [])
            ed._pvar("強制スキル").set(", ".join(orig_forced + ["SID_TEST_LIVE_PERSON_REF"]))
            ed._apply_edits()
            app._mode.set("skill_edit")
            app._on_mode_change()
            with self.assertRaises(ValueError) as live_ctx:
                sk_sess.delete_added_skill_row(new_sk_idx)
            self.assertIn("PID_カイ", str(live_ctx.exception))
            app._mode.set("person_edit")
            app._on_mode_change()
            ed._pvar("強制スキル").set(", ".join(orig_forced))
            ed._apply_edits()
            self.assertTrue(sk_sess.delete_added_skill_row(new_sk_idx))

            app._theme_key.set("dark")
            app._apply_appearance()
        finally:
            app.destroy()

        # Verify saving Person then typing a new draft survives switching to Item tab and back
        from unittest.mock import patch as _mock_patch
        with tempfile.TemporaryDirectory() as save_tmp:
            romfs_mod = Path(save_tmp) / "romfs_mod"
            (romfs_mod / "GameData").mkdir(parents=True)
            app2 = ModViewerApp(vanilla_dir=ROOT, mod_dir=romfs_mod, initial_mode="person_edit")
            app2.withdraw()
            try:
                app2.update_idletasks()
                ed2 = app2._person_editor
                assert ed2 is not None
                ed2.person_tree.selection_set("PID_カイ")
                ed2._on_person_select(tk.Event())
                ed2._pvar("HP").set("38")
                ed2._apply_edits()
                with _mock_patch("person_config_ui.messagebox.showinfo"):
                    ed2._save_to_mod()
                ed2._name_zh_var.set("保存后新草稿名称")
                app2._mode.set("item_edit")
                app2._on_mode_change()
                app2._mode.set("person_edit")
                app2._on_mode_change()
                self.assertEqual(ed2._name_zh_var.get(), "保存后新草稿名称")

                # Clearing プロフィール while bumping 力 in the UI succeeds cleanly without error
                orig_prf = ed2._pvar("プロフィール").get()
                orig_str2 = ed2.session.find_person_row("PID_カイ").values["力"]
                ed2._pvar("プロフィール").set("")
                ed2._pvar("力").set(str(orig_str2 + 1))
                ed2._apply_edits()
                self.assertEqual(ed2.session.find_person_row("PID_カイ").values["プロフィール"], "")
                self.assertEqual(ed2.session.find_person_row("PID_カイ").values["力"], orig_str2 + 1)
                ed2._pvar("プロフィール").set(orig_prf)
                ed2._pvar("力").set(str(orig_str2))
                ed2._apply_edits()

                # Switching to a mod with duplicate BattleField stage IDs fails in stage_tree and rolls back ALL sessions & header
                dup_mod = Path(save_tmp) / "dup_stage_mod"
                (dup_mod / "GameData").mkdir(parents=True)
                bf_dup = gb.read_bin(GAMEDATA / "BattleField.bin")
                btbl = bf_dup.table("戦場")
                assert btbl is not None and len(btbl.rows) >= 2
                btbl.rows[1].key = btbl.rows[0].key
                (dup_mod / "GameData" / "BattleField.bin").write_bytes(gb.write_bin(bf_dup))
                app2._mode.set("map_edit")
                app2._on_mode_change()
                old_mod_dir = app2.mod_dir
                old_mod_lbl = app2.mod_lbl.cget("text")
                old_map_sess = app2._map_editor.session
                old_person_sess = app2._person_editor.session
                with _mock_patch("mod_viewer.messagebox.askyesno", return_value=True):
                    with self.assertRaises(tk.TclError):
                        app2.set_mod_dir(dup_mod)
                self.assertEqual(app2.mod_dir, old_mod_dir)
                self.assertEqual(app2.mod_lbl.cget("text"), old_mod_lbl)
                self.assertIs(app2._map_editor.session, old_map_sess)
                self.assertIs(app2._person_editor.session, old_person_sess)
                self.assertGreater(len(app2._map_editor.stage_tree.get_children()), 10)

                # Selecting a stage & enemy unit in Mod A, then switching to valid Mod B must clear unit/chest/details
                med = app2._map_editor
                first_st = med.stage_tree.get_children()[0]
                med.stage_tree.selection_set(first_st)
                med._on_stage_select(tk.Event())
                enemy_uid_a = next(
                    uid for uid, (_gn, _ri, r) in med._unit_rows.items()
                    if r.values.get("個人") and med.session.person_row(r.values["個人"]) is not None
                )
                med.unit_tree.selection_set(enemy_uid_a)
                med._on_unit_select(tk.Event())
                self.assertIsNotNone(med._cur_unit)
                old_pid_mod_a = med._cur_unit[2].values.get("個人", "")
                self.assertIsNotNone(med._cur_person)

                mod_b = Path(save_tmp) / "mod_b"
                (mod_b / "GameData").mkdir(parents=True)
                with _mock_patch("mod_viewer.messagebox.askyesno", return_value=True):
                    self.assertTrue(app2.set_mod_dir(mod_b))
                self.assertEqual(med.unit_tree.get_children(), ())
                self.assertEqual(med._unit_rows, {})
                self.assertIsNone(med._cur_stage)
                self.assertIsNone(med._cur_unit)
                self.assertIsNone(med._cur_person)
                self.assertNotIn("Person.bin", med.session._dirty_bins)
                med._on_unit_select(tk.Event())
                med.p_drops_var.set("IID_鉄の剣")
                med._apply_person_edit()
                self.assertNotIn("Person.bin", med.session._dirty_bins)
                if old_pid_mod_a:
                    self.assertIsNone(med.session._cur_bins.get("Person.bin"))

                # Applying a newly cloned skill to an enemy template on the Map tab blocks deleting it in Skill tab
                app2._mode.set("skill_edit")
                app2._on_mode_change()
                sk_sess2 = app2._skill_editor.session
                assert sk_sess2 is not None
                map_ref_idx = sk_sess2.clone_skill_row(0, "SID_TEST_MAP_PERSON_REF", new_name_zh="地图引用测试特技")
                app2._mode.set("map_edit")
                app2._on_mode_change()
                st_map = med.stage_tree.get_children()[0]
                med.stage_tree.selection_set(st_map)
                med._on_stage_select(tk.Event())
                enemy_uid = next(
                    uid for uid, (_gn, _ri, r) in med._unit_rows.items()
                    if r.values.get("個人") and med.session.person_row(r.values["個人"]) is not None
                )
                med.unit_tree.selection_set(enemy_uid)
                med._on_unit_select(tk.Event())
                assert med._cur_person is not None
                enemy_pid_map = med._cur_person.key
                orig_map_sk = med.p_skills_var.get().strip()
                med.p_skills_var.set(f"{orig_map_sk}, SID_TEST_MAP_PERSON_REF" if orig_map_sk else "SID_TEST_MAP_PERSON_REF")
                med._apply_person_edit()

                app2._mode.set("skill_edit")
                app2._on_mode_change()
                with self.assertRaises(ValueError) as map_del_ctx:
                    sk_sess2.delete_added_skill_row(map_ref_idx)
                self.assertIn(enemy_pid_map, str(map_del_ctx.exception))

                app2._mode.set("map_edit")
                app2._on_mode_change()
                med.p_skills_var.set(orig_map_sk)
                med._apply_person_edit()
                self.assertTrue(sk_sess2.delete_added_skill_row(map_ref_idx))
            finally:
                app2.destroy()

    def test_growth_list_and_default_jobs_roundtrip_and_g0_plan(self):
        if not (GAMEDATA / "Person.bin").is_file() or not (GAMEDATA / "Growth.bin").is_file():
            self.skipTest("GameData fixtures missing")

        sess = pc.PersonConfigSession(ROOT)
        res = sess.clone_or_create_person(
            "PID_カイ",
            "PID_Test_ClassGrowth",
            name_zh="转职测试",
            short_ident="ClsTest",
            allocate_serial=False,
        )
        pid = res["pid"]
        glid = "GLID_Test_ClassGrowth"
        grp = sess.find_growth_list_group(glid)
        self.assertIsNotNone(grp)
        assert grp is not None
        self.assertTrue(all(r.key == glid for r in grp.rows))

        # Customize Category 0 jobs & Category 4 weapon & Category 8 item
        sess.set_growth_list_step(glid, 0, "1", "JID_無職")
        sess.set_growth_list_step(glid, 0, "5", "JID_闘士")
        sess.set_growth_list_step(glid, 0, "20", "JID_軽騎兵")
        sess.set_growth_list_step(glid, 0, "35", "JID_バーディンガー")
        sess.set_growth_list_step(glid, 4, "1", "IID_鉄の剣")
        sess.set_growth_list_step(glid, 8, "5", "IID_傷薬")

        steps0 = sess.growth_list_steps(glid, category=0)
        self.assertEqual([(s["level"], s["token"]) for s in steps0[:4]], [
            ("1", "無職"), ("5", "闘士"), ("20", "軽騎兵"), ("35", "バーディンガー"),
        ])
        steps4 = sess.growth_list_steps(glid, category=4)
        self.assertTrue(any(s["level"] == "1" and s["token"] == "鉄の剣" for s in steps4))

        # Sync pre/post default jobs from Growth list (auto-including dismount pairs!)
        sess.update_person_row(pid, {"兵種": "JID_闘士"})
        synced = sess.sync_default_jobs_from_growth(
            pid, pre_max_level=10, post_max_level=35, include_dismount=True, include_start_job=True
        )
        self.assertEqual(synced["pre"], ["JID_無職", "JID_闘士"])
        self.assertEqual(
            synced["post"],
            ["JID_無職", "JID_闘士", "JID_軽騎兵", "JID_軽騎兵下馬", "JID_バーディンガー", "JID_バーディンガー下馬"],
        )

        # Verify Growth.bin & Person.bin serialize, re-parse, and generate valid G0TP plans
        van_g = (GAMEDATA / "Growth.bin").read_bytes()
        mod_g = gb.write_bin(sess.cur_bins["growth"])
        g0_plan.parse_container(mod_g)
        re_g = gb.read_bin(mod_g)
        re_grp = next(g for g in re_g.table("成長リスト").groups if g.name == glid)
        cat4_row = next(r for r in re_grp.rows if r.values["カテゴリ"] == 4)
        self.assertEqual(cat4_row.values["1"], "鉄の剣")

        g_plan = g0_plan.plan_table(van_g, mod_g)
        merged_g, g_info = g0_plan.merge_table(van_g, mod_g, g_plan)
        self.assertEqual(g_info["conflicts"], [])
        re_mg = gb.read_bin(merged_g)
        self.assertIsNotNone(next((g for g in re_mg.table("成長リスト").groups if g.name == glid), None))

        mod_p = gb.write_bin(sess.cur_bins["person"])
        re_p = gb.read_bin(mod_p)
        prow = next(r for r in re_p.table("個人").rows if r.key == pid)
        self.assertEqual(prow.values["成長リスト"], glid)
        self.assertEqual(prow.values["後期デフォルト兵種"], synced["post"])

        # Revert GLID test
        sess.revert_growth_list_group(glid)
        self.assertIsNone(sess.find_growth_list_group(glid))

    def test_person_atomic_validation_incremental_export_and_safe_merge(self):
        if not (GAMEDATA / "Person.bin").is_file():
            self.skipTest("GameData/Person.bin not present")

        # 1. Atomic validation in update_person_row (no partial mutation on error)
        sess = pc.PersonConfigSession(ROOT)
        orig_str = sess.find_person_row("PID_カイ").values["力"]
        with self.assertRaises(ValueError):
            sess.update_person_row("PID_カイ", {"力": orig_str + 5, "魔力": "bad_int"})
        self.assertEqual(sess.find_person_row("PID_カイ").values["力"], orig_str)
        self.assertFalse(sess.has_unsaved_changes())

        # 2. Incremental project export preserves map Person edits & cleans up reverted edits
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            proj = t / "shared_proj"
            import map_config as mc
            ms = mc.MapConfigSession(ROOT)
            ms_pbf = ms._load_bin("Person.bin")
            enemy_row = next(r for r in ms_pbf.table("個人").rows if r.key.startswith("PID_SC"))
            enemy_pid = enemy_row.key
            orig_enemy_hp = enemy_row.values["HP"]
            # Simulate map editor modifying an enemy template HP in Person.bin and exporting to shared_proj
            enemy_row.values["HP"] = orig_enemy_hp + 15
            ms.mark_bin_dirty("Person.bin")
            ms.export_project(proj, name="shared-mod")

            # Person editor modifies PID_カイ and exports to the SAME project
            orig_kai_hp = sess.find_person_row("PID_カイ").values["HP"]
            sess.update_person_row("PID_カイ", {"HP": orig_kai_hp + 7})
            sess.export_project(proj)

            built1 = t / "built1"
            mp.build_mod(ROOT, proj, built1)
            b1_rows = {r.key: r for r in gb.read_bin(built1 / "GameData" / "Person.bin").table("個人").rows}
            self.assertEqual(b1_rows[enemy_pid].values["HP"], orig_enemy_hp + 15)
            self.assertEqual(b1_rows["PID_カイ"].values["HP"], orig_kai_hp + 7)

            # Revert PID_カイ in Person editor and re-export -> PID_カイ reverts, enemy template remains!
            sess.revert_person("PID_カイ")
            sess.export_project(proj)
            built2 = t / "built2"
            mp.build_mod(ROOT, proj, built2)
            b2_rows = {r.key: r for r in gb.read_bin(built2 / "GameData" / "Person.bin").table("個人").rows}
            self.assertEqual(b2_rows[enemy_pid].values["HP"], orig_enemy_hp + 15)
            self.assertEqual(b2_rows["PID_カイ"].values["HP"], orig_kai_hp)

            # Standalone export -> revert -> re-export removes patch file cleanly
            proj_solo = t / "solo_proj"
            sess.update_person_row("PID_カイ", {"HP": orig_kai_hp + 3})
            sess.export_project(proj_solo)
            self.assertTrue((proj_solo / "patches" / "gamedata" / "Person.bin.patch.json").is_file())
            sess.revert_person("PID_カイ")
            man_after = sess.export_project(proj_solo)
            self.assertFalse((proj_solo / "patches" / "gamedata" / "Person.bin.patch.json").is_file())
            self.assertNotIn("Person.bin", man_after["gamedata_patches"])

            # 3. merge_external_mod rejects input/output overlap and stages before committing
            other_mod = t / "other_mod"
            (other_mod / "GameData").mkdir(parents=True)
            (other_mod / "Msg" / "CNzh").mkdir(parents=True)
            shutil.copy2(GAMEDATA / "Person.bin", other_mod / "GameData" / "Person.bin")
            (other_mod / "Msg" / "CNzh" / "Person.msbt.zst").write_bytes(b"CORRUPT_ZST")
            orig_other_sha = hashlib.sha256((other_mod / "GameData" / "Person.bin").read_bytes()).hexdigest()

            with self.assertRaises(ValueError):
                sess.merge_external_mod(other_mod, other_mod)
            self.assertEqual(
                hashlib.sha256((other_mod / "GameData" / "Person.bin").read_bytes()).hexdigest(),
                orig_other_sha,
            )

            out_bad = t / "out_bad"
            sess.update_person_row("PID_カイ", {"HP": orig_kai_hp + 4})
            with self.assertRaises(Exception):
                sess.merge_external_mod(other_mod, out_bad)
            self.assertFalse((out_bad / "GameData" / "Person.bin").exists())

            # 4. Save to Mod first, then export to empty project -> must export diff vs vanilla (both same session & reopened)
            romfs_saved = t / "romfs_saved"
            (romfs_saved / "GameData").mkdir(parents=True)
            s_save = pc.PersonConfigSession(ROOT, romfs_saved)
            s_save.update_person_row("PID_カイ", {"HP": orig_kai_hp + 7})
            s_save.save_to_mod_dir()

            empty_proj_1 = t / "empty_proj_1"
            man_save_1 = s_save.export_project(empty_proj_1)
            self.assertIn("Person.bin", man_save_1["gamedata_patches"])
            built_s1 = t / "built_s1"
            mp.build_mod(ROOT, empty_proj_1, built_s1)
            self.assertEqual(
                next(r for r in gb.read_bin(built_s1 / "GameData" / "Person.bin").table("個人").rows if r.key == "PID_カイ").values["HP"],
                orig_kai_hp + 7,
            )

            s_reopen = pc.PersonConfigSession(ROOT, romfs_saved)
            empty_proj_2 = t / "empty_proj_2"
            man_save_2 = s_reopen.export_project(empty_proj_2)
            self.assertIn("Person.bin", man_save_2["gamedata_patches"])
            built_s2 = t / "built_s2"
            mp.build_mod(ROOT, empty_proj_2, built_s2)
            self.assertEqual(
                next(r for r in gb.read_bin(built_s2 / "GameData" / "Person.bin").table("個人").rows if r.key == "PID_カイ").values["HP"],
                orig_kai_hp + 7,
            )

            # 5. Deleted Growth group in project + modified same group in session -> must raise conflict (not silently drop)
            proj_del_grp = t / "proj_del_grp"
            s_del = pc.PersonConfigSession(ROOT)
            gtbl = s_del.growth_list_table()
            gtbl.groups = [g for g in gtbl.groups if g.name != "GLID_カイ"]
            s_del.dirty_bins["growth"] = True
            s_del.export_project(proj_del_grp)

            s_mod_grp = pc.PersonConfigSession(ROOT)
            s_mod_grp.set_growth_list_step("GLID_カイ", 0, "10", "JID_剣士")
            with self.assertRaises(ValueError):
                s_mod_grp.export_project(proj_del_grp)

    def test_reopened_export_map_export_disk_skill_refs_and_msbt_args(self):
        if not (GAMEDATA / "Person.bin").is_file() or not (GAMEDATA / "Skill.bin").is_file():
            self.skipTest("Core fixtures missing")

        import item_config as ic
        import map_config as mc

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            orig_kai = pc.PersonConfigSession(ROOT).find_person_row("PID_カイ").values
            orig_hp = int(orig_kai["HP"])
            orig_str = int(orig_kai["力"])
            orig_prf = str(orig_kai["プロフィール"])

            # 1. Atomic apply_person_bundle_edits when clearing Profile link + passing profile_updates
            s_atom = pc.PersonConfigSession(ROOT)
            with self.assertRaises(KeyError):
                s_atom.apply_person_bundle_edits(
                    "PID_カイ",
                    person_updates={"プロフィール": "", "力": orig_str + 3},
                    profile_updates={"身長(cm)": 180},
                )
            self.assertEqual(s_atom.find_person_row("PID_カイ").values["プロフィール"], orig_prf)
            self.assertEqual(s_atom.find_person_row("PID_カイ").values["力"], orig_str)

            # 2. Reopened session per-field baseline: project has HP=orig+7, saved mod has HP=orig+7 + Force unexported 力=orig+2
            proj_re = t / "proj_reopen"
            s_init = pc.PersonConfigSession(ROOT)
            s_init.update_person_row("PID_カイ", {"HP": orig_hp + 7})
            s_init.export_project(proj_re)

            saved_mod = t / "saved_mod"
            (saved_mod / "GameData").mkdir(parents=True)
            s_mod_wr = pc.PersonConfigSession(ROOT, saved_mod)
            s_mod_wr.update_person_row("PID_カイ", {"HP": orig_hp + 7, "力": orig_str + 2})
            s_mod_wr.save_to_mod_dir()

            # Case A: Reopen and change HP to orig+13 -> no false conflict, builds HP=orig+13 and 力=orig+2
            proj_a = t / "proj_reopen_a"
            shutil.copytree(proj_re, proj_a)
            s_re_a = pc.PersonConfigSession(ROOT, saved_mod)
            s_re_a.update_person_row("PID_カイ", {"HP": orig_hp + 13})
            s_re_a.export_project(proj_a)
            built_a = t / "built_a"
            mp.build_mod(ROOT, proj_a, built_a)
            kai_a = next(r for r in gb.read_bin(built_a / "GameData" / "Person.bin").table("個人").rows if r.key == "PID_カイ")
            self.assertEqual(kai_a.values["HP"], orig_hp + 13)
            self.assertEqual(kai_a.values["力"], orig_str + 2)

            # Case B: Reopen and revert HP back to vanilla -> properly reverts HP in project while preserving 力
            proj_b = t / "proj_reopen_b"
            shutil.copytree(proj_re, proj_b)
            s_re_b = pc.PersonConfigSession(ROOT, saved_mod)
            s_re_b.update_person_row("PID_カイ", {"HP": orig_hp})
            s_re_b.export_project(proj_b)
            built_b = t / "built_b"
            mp.build_mod(ROOT, proj_b, built_b)
            kai_b = next(r for r in gb.read_bin(built_b / "GameData" / "Person.bin").table("個人").rows if r.key == "PID_カイ")
            self.assertEqual(kai_b.values["HP"], orig_hp)
            self.assertEqual(kai_b.values["力"], orig_str + 2)

            # 3. Export Person first, then export Map Person edit to the SAME project -> both preserved!
            proj_pm = t / "proj_person_then_map"
            sp = pc.PersonConfigSession(ROOT)
            sp.update_person_row("PID_カイ", {"HP": orig_hp + 7})
            sp.export_project(proj_pm)

            sm = mc.MapConfigSession(ROOT)
            sm_pbf = sm._load_bin("Person.bin")
            enemy_row = next(r for r in sm_pbf.table("個人").rows if r.key.startswith("PID_SC"))
            enemy_pid = enemy_row.key
            orig_enemy_hp = int(enemy_row.values["HP"])
            enemy_row.values["HP"] = orig_enemy_hp + 11
            sm.mark_bin_dirty("Person.bin")
            sm.export_project(proj_pm)

            built_pm = t / "built_pm"
            mp.build_mod(ROOT, proj_pm, built_pm)
            pm_rows = {r.key: r for r in gb.read_bin(built_pm / "GameData" / "Person.bin").table("個人").rows}
            self.assertEqual(pm_rows["PID_カイ"].values["HP"], orig_hp + 7)
            self.assertEqual(pm_rows[enemy_pid].values["HP"], orig_enemy_hp + 11)

            # 4. Open Person session must NOT mask new disk skill references written by another session
            disk_mod = t / "disk_ref_mod"
            (disk_mod / "GameData").mkdir(parents=True)
            live_ps = pc.PersonConfigSession(ROOT, disk_mod)
            iss = ic.ItemConfigSession(ROOT, disk_mod)
            iss._live_companion_bins_provider = lambda: (
                {
                    "Person.bin": live_ps.cur_bins.get("person"),
                    "Growth.bin": live_ps.cur_bins.get("growth"),
                    "Costume.bin": live_ps.cur_bins.get("costume"),
                },
                (live_ps._session_rev, live_ps._edit_seq),
            )
            sk_idx = iss.clone_skill_row(0, "SID_TEST_DISK_MASK", new_name_zh="磁盘遮蔽测试特技")
            iss.save_to_mod_dir()

            # Other session writes SID_TEST_DISK_MASK to Kai on disk
            other_ps = pc.PersonConfigSession(ROOT, disk_mod)
            forced = list(other_ps.find_person_row("PID_カイ").values.get("強制スキル") or [])
            other_ps.update_person_row("PID_カイ", {"強制スキル": forced + ["SID_TEST_DISK_MASK"]})
            other_ps.save_to_mod_dir()

            with self.assertRaises(ValueError) as ctx_disk:
                iss.delete_added_skill_row(sk_idx)
            self.assertIn("PID_カイ", str(ctx_disk.exception))

            # 5. Person MSBT export preserves unrelated arg_labels & arg_segments control codes
            proj_msbt = t / "proj_msbt_args"
            s_m = pc.PersonConfigSession(ROOT)
            s_m.update_person_row("PID_カイ", {}, name_zh="凯伊初版")
            s_m.export_project(proj_msbt)
            import json
            p_json_path = proj_msbt / "patches" / "msg" / "CNzh" / "Person.msbt.zst.json"
            p_obj = json.loads(p_json_path.read_text(encoding="utf-8"))
            p_obj.setdefault("arg_labels", []).append("MPID_ARG_KEEP")
            p_obj.setdefault("arg_segments", {})["MPID_ARG_KEEP"] = ["获得 ", 0, " 点"]
            p_obj.setdefault("added", {})["MPID_ARG_KEEP"] = "获得 {0} 点"
            p_json_path.write_text(json.dumps(p_obj, ensure_ascii=False, indent=2), encoding="utf-8")

            s_m2 = pc.PersonConfigSession(ROOT)
            other_row = next(r for r in s_m2.person_table().rows if r.key and r.key != "PID_カイ" and r.values.get("名前"))
            other_mpid = str(other_row.values["名前"])
            s_m2.update_person_row(other_row.key, {}, name_zh="另一角色改名")
            s_m2.export_project(proj_msbt)

            built_msbt = t / "built_msbt"
            mp.build_mod(ROOT, proj_msbt, built_msbt)
            built_doc = msbt.load_doc(str(built_msbt / "Msg" / "CNzh" / "Person.msbt.zst"))
            self.assertIn("MPID_ARG_KEEP", built_doc.arg_labels())
            self.assertEqual(
                msbt.split_utf8_arg_segments(built_doc.txt_entries[built_doc.labels["MPID_ARG_KEEP"]]),
                ["获得 ", 0, " 点"],
            )
            self.assertEqual(built_doc.get_texts(preserve_args=False).get(other_mpid), "另一角色改名")

    def test_growth_cat_dedup_and_legacy_arg_labels_encode_args_msbt_reopen(self):
        if not (GAMEDATA / "Person.bin").is_file() or not (GAMEDATA / "Growth.bin").is_file():
            self.skipTest("Core fixtures missing")

        import json
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)

            # 1. Reopen after exporting Growth cat=0 lvl=10 -> change 剣士 to 戦士 -> single cat=0 row in built Growth.bin
            proj_g = t / "proj_growth_dedup"
            saved_g_mod = t / "saved_g_mod"
            (saved_g_mod / "GameData").mkdir(parents=True)
            s_g1 = pc.PersonConfigSession(ROOT, saved_g_mod)
            s_g1.set_growth_list_step("GLID_カイ", 0, "10", "JID_剣士")
            s_g1.save_to_mod_dir()
            s_g1.export_project(proj_g)

            s_g2 = pc.PersonConfigSession(ROOT, saved_g_mod)
            s_g2.set_growth_list_step("GLID_カイ", 0, "10", "JID_戦士")
            s_g2.export_project(proj_g)

            built_g = t / "built_g"
            mp.build_mod(ROOT, proj_g, built_g)
            re_g = gb.read_bin(built_g / "GameData" / "Growth.bin")
            grp = next(g for g in re_g.table("成長リスト").groups if g.name == "GLID_カイ")
            cat0_rows = [r for r in grp.rows if int(r.values.get("カテゴリ", -1)) == 0]
            self.assertEqual(len(cat0_rows), 1)
            self.assertEqual(cat0_rows[0].values["10"], "戦士")

            # Duplicate カテゴリ inside a 成長リスト group reports conflict
            van_g = gb.read_bin(GAMEDATA / "Growth.bin")
            dup_g = copy.deepcopy(van_g)
            dup_grp = next(g for g in dup_g.table("成長リスト").groups if g.name == "GLID_カイ")
            dup_grp.rows.append(copy.deepcopy(dup_grp.rows[0]))
            _, dup_info = ma.merge_bin_three_way(van_g, dup_g, van_g)
            self.assertTrue(any("duplicate カテゴリ" in c.get("reason", "") for c in dup_info["conflicts"]))

            # 2. Legacy arg_labels-only AND encode_args-only MSBT patches reopen + edit same {0} entry cleanly
            kai_mpid = str(pc.PersonConfigSession(ROOT).find_person_row("PID_カイ").values["名前"])
            for mode_name, extra_patch in (
                ("arg_labels", {"arg_labels": [kai_mpid]}),
                ("encode_args", {"encode_args": True}),
            ):
                proj_m = t / f"proj_{mode_name}"
                (proj_m / "patches" / "msg" / "CNzh").mkdir(parents=True)
                patch_obj = {
                    "added": {},
                    "modified": {kai_mpid: "初始 {0} 号"},
                    "removed": [],
                    **extra_patch,
                }
                (proj_m / "patches" / "msg" / "CNzh" / "Person.msbt.zst.json").write_text(
                    json.dumps(patch_obj, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
                (proj_m / "mod.json").write_text(
                    json.dumps({
                        "schema": 1,
                        "name": f"test-{mode_name}",
                        "gamedata_patches": [],
                        "terrain_patches": [],
                        "msg_patches": ["CNzh/Person.msbt.zst"],
                        "asset_files_count": 0,
                    }, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )

                mod_built_1 = t / f"mod_built_1_{mode_name}"
                mp.build_mod(ROOT, proj_m, mod_built_1)

                s_reopen = pc.PersonConfigSession(ROOT, mod_built_1)
                self.assertEqual(s_reopen.msg_text("person", kai_mpid), "初始 {0} 号")
                s_reopen.update_person_row("PID_カイ", {}, name_zh="更新 {0} 号")
                s_reopen.export_project(proj_m)

                mod_built_2 = t / f"mod_built_2_{mode_name}"
                mp.build_mod(ROOT, proj_m, mod_built_2)
                doc2 = msbt.load_doc(str(mod_built_2 / "Msg" / "CNzh" / "Person.msbt.zst"))
                self.assertIn(kai_mpid, doc2.arg_labels())
                self.assertEqual(
                    msbt.split_utf8_arg_segments(doc2.txt_entries[doc2.labels[kai_mpid]]),
                    ["更新 ", 0, " 号"],
                )

    def test_template_msbt_growth_dup_and_legion_disk_skill_refs(self):
        if not (GAMEDATA / "Person.bin").is_file() or not (GAMEDATA / "Growth.bin").is_file() or not (GAMEDATA / "Legion.bin").is_file():
            self.skipTest("Core fixtures missing")

        import item_config as ic
        import json

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)

            # 1. Template-based Person.msbt.zst patch keeps template entry & {0} control code on unrelated edit
            proj_tpl = t / "proj_tpl_msbt"
            (proj_tpl / "templates" / "Msg" / "CNzh").mkdir(parents=True)
            (proj_tpl / "patches" / "msg" / "CNzh").mkdir(parents=True)
            tpl_doc = msbt.load_doc(str(ROOT / "CNzh" / "Person.msbt.zst"))
            tpl_doc.set_segments("MPID_TPL_KEEP", ["模板 ", 0, " 号"])
            msbt.save_doc(tpl_doc, str(proj_tpl / "templates" / "Msg" / "CNzh" / "Person.msbt.zst"))
            tpl_texts, tpl_arg_labels, tpl_arg_segs = msbt.read_doc_arg_data(tpl_doc, replace_tilde=True)
            (proj_tpl / "patches" / "msg" / "CNzh" / "Person.msbt.zst.json").write_text(
                json.dumps({
                    "template": "templates/Msg/CNzh/Person.msbt.zst",
                    "arg_labels": sorted(tpl_arg_labels),
                    "arg_segments": {k: tpl_arg_segs[k] for k in sorted(tpl_arg_labels) if k in tpl_arg_segs},
                    "texts": tpl_texts,
                }, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            (proj_tpl / "mod.json").write_text(
                json.dumps({
                    "schema": 1,
                    "name": "tpl-msbt",
                    "gamedata_patches": [],
                    "terrain_patches": [],
                    "msg_patches": ["CNzh/Person.msbt.zst"],
                    "asset_files_count": 0,
                }, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

            s_tpl = pc.PersonConfigSession(ROOT)
            kai_mpid = str(s_tpl.find_person_row("PID_カイ").values["名前"])
            s_tpl.update_person_row("PID_カイ", {}, name_zh="凯伊模板共存名")
            s_tpl.export_project(proj_tpl)

            built_tpl = t / "built_tpl"
            mp.build_mod(ROOT, proj_tpl, built_tpl)
            re_tpl_doc = msbt.load_doc(str(built_tpl / "Msg" / "CNzh" / "Person.msbt.zst"))
            self.assertIn("MPID_TPL_KEEP", re_tpl_doc.arg_labels())
            self.assertEqual(
                msbt.split_utf8_arg_segments(re_tpl_doc.txt_entries[re_tpl_doc.labels["MPID_TPL_KEEP"]]),
                ["模板 ", 0, " 号"],
            )
            self.assertEqual(re_tpl_doc.get_texts(preserve_args=False).get(kai_mpid), "凯伊模板共存名")

            # 2a. First export of old Mod with duplicate カテゴリ=0 into empty project must fail before writing
            dup_mod = t / "dup_growth_mod"
            (dup_mod / "GameData").mkdir(parents=True)
            van_g = gb.read_bin(GAMEDATA / "Growth.bin")
            dup_g = copy.deepcopy(van_g)
            dup_grp = next(g for g in dup_g.table("成長リスト").groups if g.name == "GLID_カイ")
            dup_grp.rows.append(copy.deepcopy(dup_grp.rows[0]))
            (dup_mod / "GameData" / "Growth.bin").write_bytes(gb.write_bin(dup_g))
            s_dup_first = pc.PersonConfigSession(ROOT, dup_mod)
            empty_dup_proj = t / "empty_dup_proj"
            with self.assertRaises(ValueError) as dup_first_ctx:
                s_dup_first.export_project(empty_dup_proj)
            self.assertIn("GLID_カイ", str(dup_first_ctx.exception))
            self.assertIn("カテゴリ=0", str(dup_first_ctx.exception))
            self.assertFalse((empty_dup_proj / "mod.json").exists())

            # 2b. Adding a brand-new group containing duplicate カテゴリ into existing project fails cleanly
            exist_proj = t / "exist_proj"
            s_clean = pc.PersonConfigSession(ROOT)
            s_clean.update_person_row("PID_カイ", {"HP": 35})
            s_clean.export_project(exist_proj)
            orig_manifest = (exist_proj / "mod.json").read_bytes()

            s_add_dup = pc.PersonConfigSession(ROOT)
            new_grp = s_add_dup.clone_growth_list_group("GLID_カイ", "GLID_DupAdded")
            new_grp.rows.append(copy.deepcopy(new_grp.rows[0]))
            s_add_dup.dirty_bins["growth"] = True
            with self.assertRaises(ValueError) as dup_add_ctx:
                s_add_dup.export_project(exist_proj)
            self.assertIn("GLID_DupAdded", str(dup_add_ctx.exception))
            self.assertEqual((exist_proj / "mod.json").read_bytes(), orig_manifest)
            self.assertFalse((exist_proj / "patches" / "gamedata" / "Growth.bin.patch.json").exists())

            # 3. Legion skill ref saved in Session B blocks both delete and save-after-delete in Session A
            legion_mod = t / "legion_ref_mod"
            (legion_mod / "GameData").mkdir(parents=True)
            sess_a = ic.ItemConfigSession(ROOT, legion_mod)
            sk_idx_1 = sess_a.clone_skill_row(0, "SID_TEST_LEGION_DISK_REF", new_name_zh="军团磁盘引用特技")
            sk_idx_2 = sess_a.clone_skill_row(0, "SID_TEST_LEGION_SAVE_GUARD", new_name_zh="军团保存校验特技")
            sess_a.save_to_mod_dir()

            sess_b = ic.ItemConfigSession(ROOT, legion_mod)
            ltbl_b = sess_b.legion_table()
            assert ltbl_b is not None
            target_lgid = next((r.key for r in ltbl_b.rows if "Dagda" in r.key or r.key), ltbl_b.rows[0].key)
            cur_add_sk = list(next(r for r in ltbl_b.rows if r.key == target_lgid).values.get("追加スキル") or [])
            sess_b.update_legion_row(target_lgid, {"追加スキル": cur_add_sk + ["SID_TEST_LEGION_DISK_REF"]})
            sess_b.save_to_mod_dir()

            # Case A: delete after Session B saved -> blocked before deleting in memory
            with self.assertRaises(ValueError) as leg_del_ctx:
                sess_a.delete_added_skill_row(sk_idx_1)
            self.assertIn("军团兵", str(leg_del_ctx.exception))
            self.assertIn(target_lgid, str(leg_del_ctx.exception))
            self.assertIn("追加特技", str(leg_del_ctx.exception))

            # Case B: delete sk_idx_2 in Session A first, then Session B saves ref -> blocked on Session A save_to_mod_dir()
            self.assertTrue(sess_a.delete_added_skill_row(sk_idx_2))
            sess_b.update_legion_row(target_lgid, {"計略": "SID_TEST_LEGION_SAVE_GUARD"})
            sess_b.save_to_mod_dir()
            with self.assertRaises(ValueError) as leg_save_ctx:
                sess_a.save_to_mod_dir()
            self.assertIn(target_lgid, str(leg_save_ctx.exception))
            disk_sk_keys = {r.key for r in gb.read_bin(legion_mod / "GameData" / "Skill.bin").table("スキル").rows}
            self.assertIn("SID_TEST_LEGION_SAVE_GUARD", disk_sk_keys)

    def test_skill_export_targets_same_session_clear_and_reclone_same_sid(self):
        if not (GAMEDATA / "Person.bin").is_file() or not (GAMEDATA / "Skill.bin").is_file() or not (GAMEDATA / "Legion.bin").is_file():
            self.skipTest("Core fixtures missing")

        import item_config as ic

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)

            # 1. export_project & export_romfs block when target already has Person ref to deleted SID
            proj_tgt = t / "proj_tgt"
            romfs_tgt = t / "romfs_tgt"
            s_sk = ic.ItemConfigSession(ROOT)
            tgt_idx = s_sk.clone_skill_row(0, "SID_TEST_TARGET_GUARD", new_name_zh="目标拦截特技")
            s_sk.export_project(proj_tgt)
            s_sk.export_romfs(romfs_tgt)

            # Another Person session adds SID_TEST_TARGET_GUARD to Kai and exports to both targets
            s_per = pc.PersonConfigSession(ROOT)
            forced = list(s_per.find_person_row("PID_カイ").values.get("強制スキル") or [])
            s_per.update_person_row("PID_カイ", {"強制スキル": forced + ["SID_TEST_TARGET_GUARD"]})
            s_per.export_project(proj_tgt)
            s_per.export_romfs(romfs_tgt)

            orig_proj_man = (proj_tgt / "mod.json").read_bytes()
            orig_proj_sk = (proj_tgt / "patches" / "gamedata" / "Skill.bin.patch.json").read_bytes()
            orig_romfs_sk = (romfs_tgt / "GameData" / "Skill.bin").read_bytes()

            # Delete SID_TEST_TARGET_GUARD in s_sk (vanilla in memory has no ref, only targets do)
            self.assertTrue(s_sk.delete_added_skill_row(tgt_idx))

            with self.assertRaises(ValueError) as proj_ctx:
                s_sk.export_project(proj_tgt)
            self.assertIn("PID_カイ", str(proj_ctx.exception))
            self.assertEqual((proj_tgt / "mod.json").read_bytes(), orig_proj_man)
            self.assertEqual((proj_tgt / "patches" / "gamedata" / "Skill.bin.patch.json").read_bytes(), orig_proj_sk)

            with self.assertRaises(ValueError) as romfs_ctx:
                s_sk.export_romfs(romfs_tgt)
            self.assertIn("PID_カイ", str(romfs_ctx.exception))
            self.assertEqual((romfs_tgt / "GameData" / "Skill.bin").read_bytes(), orig_romfs_sk)

            # 2. Same-session clear ref in Legion -> delete skill -> single save succeeds; external ref still blocks
            mod_clr = t / "mod_same_session_clear"
            (mod_clr / "GameData").mkdir(parents=True)
            s_setup = ic.ItemConfigSession(ROOT, mod_clr)
            clr_idx = s_setup.clone_skill_row(0, "SID_TEST_SAME_SESS_CLR", new_name_zh="同会话清除特技")
            ltbl = s_setup.legion_table()
            assert ltbl is not None
            lgid = ltbl.rows[0].key
            orig_lg_skills = list(ltbl.rows[0].values.get("追加スキル") or [])
            s_setup.update_legion_row(lgid, {"追加スキル": orig_lg_skills + ["SID_TEST_SAME_SESS_CLR"]})
            s_setup.save_to_mod_dir()

            s_work = ic.ItemConfigSession(ROOT, mod_clr)
            s_work.update_legion_row(lgid, {"追加スキル": orig_lg_skills})
            clr_work_idx = next(
                i for i, r in enumerate(s_work.skill_table().rows) if r.key == "SID_TEST_SAME_SESS_CLR"
            )
            self.assertTrue(s_work.delete_added_skill_row(clr_work_idx))
            s_work.save_to_mod_dir()
            disk_sk_clr = {r.key for r in gb.read_bin(mod_clr / "GameData" / "Skill.bin").table("スキル").rows}
            disk_lg_clr = next(r for r in gb.read_bin(mod_clr / "GameData" / "Legion.bin").table("軍団兵").rows if r.key == lgid)
            self.assertNotIn("SID_TEST_SAME_SESS_CLR", disk_sk_clr)
            self.assertNotIn("SID_TEST_SAME_SESS_CLR", disk_lg_clr.values.get("追加スキル") or [])

            # 3. Delete skill -> re-clone with SAME SID -> reference in Legion -> save & export & build succeed consistently
            mod_rec = t / "mod_reclone_same_sid"
            (mod_rec / "GameData").mkdir(parents=True)
            s_rec0 = ic.ItemConfigSession(ROOT, mod_rec)
            s_rec0.clone_skill_row(0, "SID_TEST_RECLONE_SID", new_name_zh="初版同ID特技")
            s_rec0.save_to_mod_dir()

            s_rec1 = ic.ItemConfigSession(ROOT, mod_rec)
            rec_idx = next(
                i for i, r in enumerate(s_rec1.skill_table().rows) if r.key == "SID_TEST_RECLONE_SID"
            )
            self.assertTrue(s_rec1.delete_added_skill_row(rec_idx))
            s_rec1.clone_skill_row(0, "SID_TEST_RECLONE_SID", new_name_zh="重建同ID特技")
            s_rec1.update_legion_row(lgid, {"追加スキル": orig_lg_skills + ["SID_TEST_RECLONE_SID"]})
            s_rec1.save_to_mod_dir()

            proj_rec = t / "proj_reclone"
            s_rec1.export_project(proj_rec)
            built_rec = t / "built_rec"
            mp.build_mod(ROOT, proj_rec, built_rec)
            b_sk_keys = {r.key for r in gb.read_bin(built_rec / "GameData" / "Skill.bin").table("スキル").rows}
            b_lg_row = next(r for r in gb.read_bin(built_rec / "GameData" / "Legion.bin").table("軍団兵").rows if r.key == lgid)
            self.assertIn("SID_TEST_RECLONE_SID", b_sk_keys)
            self.assertIn("SID_TEST_RECLONE_SID", b_lg_row.values.get("追加スキル") or [])

    def test_partial_save_baseline_romfs_plan_and_save_interleaving(self):
        if not (GAMEDATA / "Person.bin").is_file() or not (GAMEDATA / "Skill.bin").is_file() or not (GAMEDATA / "Legion.bin").is_file():
            self.skipTest("Core fixtures missing")

        import threading
        import item_config as ic

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)

            # 1. Partial save (Item only) must NOT poison Legion.bin baseline hash or overwrite B's Legion edits
            mod_p1 = t / "mod_partial_save"
            (mod_p1 / "GameData").mkdir(parents=True)
            s_init = ic.ItemConfigSession(ROOT, mod_p1)
            s_init.clone_skill_row(0, "SID_PARTIAL_P1", new_name_zh="部分保存基线测试")
            s_init.update_item_row(0, {"威力": int(s_init.items_table().rows[0].values["威力"]) + 1})
            s_init.save_to_mod_dir()

            ltbl_init = s_init.legion_table()
            assert ltbl_init is not None and len(ltbl_init.rows) >= 2
            lgid_a = ltbl_init.rows[0].key
            lgid_b = ltbl_init.rows[1].key
            orig_b_skills = list(ltbl_init.rows[1].values.get("追加スキル") or [])
            orig_a_hp = int(ltbl_init.rows[0].values.get("HP", 0))

            sess_a = ic.ItemConfigSession(ROOT, mod_p1)
            sess_b = ic.ItemConfigSession(ROOT, mod_p1)
            orig_legion_sha_a = sess_a._base_disk_sha["Legion.bin"]

            # B adds SID_PARTIAL_P1 to lgid_b and saves Legion.bin
            sess_b.update_legion_row(lgid_b, {"追加スキル": orig_b_skills + ["SID_PARTIAL_P1"]})
            sess_b.save_to_mod_dir()

            # A ONLY modifies and saves Item.bin -> must preserve sess_a._base_disk_sha["Legion.bin"]
            sess_a.update_item_row(0, {"威力": int(sess_a.items_table().rows[0].values["威力"]) + 2})
            sess_a.save_to_mod_dir()
            self.assertEqual(sess_a._base_disk_sha["Legion.bin"], orig_legion_sha_a)

            # A trying to delete SID_PARTIAL_P1 is STILL blocked by B's disk Legion.bin
            sk_a_idx = next(i for i, r in enumerate(sess_a.skill_table().rows) if r.key == "SID_PARTIAL_P1")
            with self.assertRaises(ValueError) as p1_del_ctx:
                sess_a.delete_added_skill_row(sk_a_idx)
            self.assertIn(lgid_b, str(p1_del_ctx.exception))

            # A edits another legion lgid_a and saves -> merges cleanly keeping B's lgid_b ref
            sess_a.update_legion_row(lgid_a, {"HP": orig_a_hp + 5})
            sess_a.save_to_mod_dir()
            re_lg_rows = {
                r.key: r for r in gb.read_bin(mod_p1 / "GameData" / "Legion.bin").table("軍団兵").rows
            }
            self.assertIn("SID_PARTIAL_P1", re_lg_rows[lgid_b].values.get("追加スキル") or [])
            self.assertEqual(re_lg_rows[lgid_a].values.get("HP"), orig_a_hp + 5)

            # 2a. ROMFS export keeping target Skill.bin must allow exporting Item.bin edits
            romfs_keep = t / "romfs_keep"
            s_ext_sk = ic.ItemConfigSession(ROOT)
            s_ext_sk.clone_skill_row(0, "SID_TARGET_PRESERVE", new_name_zh="目标保留特技")
            s_ext_sk.export_romfs(romfs_keep)
            s_ext_per = pc.PersonConfigSession(ROOT)
            orig_kai_forced = list(s_ext_per.find_person_row("PID_カイ").values.get("強制スキル") or [])
            s_ext_per.update_person_row("PID_カイ", {"強制スキル": orig_kai_forced + ["SID_TARGET_PRESERVE"]})
            s_ext_per.export_romfs(romfs_keep)

            s_item_only = ic.ItemConfigSession(ROOT)
            s_item_only.update_item_row(0, {"威力": int(s_item_only.items_table().rows[0].values["威力"]) + 3})
            s_item_only.export_romfs(romfs_keep)
            kept_sk_keys = {r.key for r in gb.read_bin(romfs_keep / "GameData" / "Skill.bin").table("スキル").rows}
            self.assertIn("SID_TARGET_PRESERVE", kept_sk_keys)

            # 2b. Delete saved back to source mod FIRST -> re-export unlinking target Skill.bin must block when Person refs SID
            src_mod_u = t / "src_mod_u"
            (src_mod_u / "GameData").mkdir(parents=True)
            s_u0 = ic.ItemConfigSession(ROOT, src_mod_u)
            s_u0.clone_skill_row(0, "SID_TARGET_UNLINK", new_name_zh="目标取消链接特技")
            s_u0.save_to_mod_dir()

            romfs_u = t / "romfs_u"
            s_u = ic.ItemConfigSession(ROOT, src_mod_u)
            s_u.export_romfs(romfs_u)  # s_u owns romfs_u/GameData/Skill.bin
            s_u_per = pc.PersonConfigSession(ROOT)
            s_u_per.update_person_row("PID_カイ", {"強制スキル": orig_kai_forced + ["SID_TARGET_UNLINK"]})
            s_u_per.export_romfs(romfs_u)

            u_del_idx = next(i for i, r in enumerate(s_u.skill_table().rows) if r.key == "SID_TARGET_UNLINK")
            self.assertTrue(s_u.delete_added_skill_row(u_del_idx))
            s_u.save_to_mod_dir()  # writes deletion back to src_mod_u and clears _deleted_skill_ids

            orig_romfs_u_sk = (romfs_u / "GameData" / "Skill.bin").read_bytes()
            with self.assertRaises(ValueError) as rom_u_ctx:
                s_u.export_romfs(romfs_u)
            self.assertIn("PID_カイ", str(rom_u_ctx.exception))
            self.assertEqual((romfs_u / "GameData" / "Skill.bin").read_bytes(), orig_romfs_u_sk)

            # 3. Concurrent interleaved save_to_mod_dir() under directory lock (both orders never leave dangling SID)
            # Order A: ref wins lock before delete's save commits
            mod_race_a = t / "mod_race_a"
            (mod_race_a / "GameData").mkdir(parents=True)
            ra_init = ic.ItemConfigSession(ROOT, mod_race_a)
            ra_init.clone_skill_row(0, "SID_RACE_1", new_name_zh="交错竞态1")
            ra_init.save_to_mod_dir()

            ra_del = ic.ItemConfigSession(ROOT, mod_race_a)
            ra_ref = ic.ItemConfigSession(ROOT, mod_race_a)
            ra_del_idx = next(i for i, r in enumerate(ra_del.skill_table().rows) if r.key == "SID_RACE_1")
            self.assertTrue(ra_del.delete_added_skill_row(ra_del_idx))  # passes before ra_ref saves!
            ra_ref.update_legion_row(lgid_a, {"追加スキル": list(ra_ref.legion_table().rows[0].values.get("追加スキル") or []) + ["SID_RACE_1"]})

            ref_in_lock = threading.Event()
            results_a: dict[str, Any] = {}

            def _wait_then_del_save():
                try:
                    self.assertTrue(ref_in_lock.wait(timeout=10))
                    ra_del.save_to_mod_dir()
                    results_a["del"] = "ok"
                except Exception as exc:
                    results_a["del"] = exc

            orig_val_ref = ra_ref._validate_saved_refs_against_target_skills

            def _ref_hook(*args, **kwargs):
                ref_in_lock.set()
                # Yield briefly while holding directory lock so th_a contends on project_export_lock
                threading.Event().wait(0.05)
                return orig_val_ref(*args, **kwargs)

            ra_ref._validate_saved_refs_against_target_skills = _ref_hook
            th_a = threading.Thread(target=_wait_then_del_save)
            th_a.start()
            ra_ref.save_to_mod_dir()
            results_a["ref"] = "ok"
            th_a.join(timeout=10)
            self.assertEqual(results_a.get("ref"), "ok")
            self.assertIsInstance(results_a.get("del"), ValueError)
            ra_sk = {r.key for r in gb.read_bin(mod_race_a / "GameData" / "Skill.bin").table("スキル").rows}
            ra_lg = next(r for r in gb.read_bin(mod_race_a / "GameData" / "Legion.bin").table("軍団兵").rows if r.key == lgid_a)
            self.assertIn("SID_RACE_1", ra_sk)
            self.assertIn("SID_RACE_1", ra_lg.values.get("追加スキル") or [])

            # Order B: delete commits FIRST, then add-ref save enters lock -> add-ref save MUST abort!
            mod_race_b = t / "mod_race_b"
            (mod_race_b / "GameData").mkdir(parents=True)
            rb_init = ic.ItemConfigSession(ROOT, mod_race_b)
            rb_init.clone_skill_row(0, "SID_RACE_2", new_name_zh="交错竞态2")
            rb_init.save_to_mod_dir()

            rb_del = ic.ItemConfigSession(ROOT, mod_race_b)
            rb_ref = ic.ItemConfigSession(ROOT, mod_race_b)
            rb_del_idx = next(i for i, r in enumerate(rb_del.skill_table().rows) if r.key == "SID_RACE_2")
            self.assertTrue(rb_del.delete_added_skill_row(rb_del_idx))
            rb_ref.update_legion_row(lgid_a, {"追加スキル": list(rb_ref.legion_table().rows[0].values.get("追加スキル") or []) + ["SID_RACE_2"]})

            rb_del.save_to_mod_dir()
            with self.assertRaises(ValueError) as rb_ctx:
                rb_ref.save_to_mod_dir()
            self.assertIn("SID_RACE_2", str(rb_ctx.exception))
            rb_sk = {r.key for r in gb.read_bin(mod_race_b / "GameData" / "Skill.bin").table("スキル").rows}
            self.assertNotIn("SID_RACE_2", rb_sk)
            self.assertFalse((mod_race_b / "GameData" / "Legion.bin").exists())

    def test_picker_close_cancels_pending_locate_callback(self):
        import _tkinter
        import time
        import tkinter as tk
        import item_config as ic
        import item_config_ui as ic_ui
        import map_config_ui as mc_ui
        import person_config as pc
        import person_config_ui as pc_ui
        from mod_ui_theme import THEMES

        if (
            not (GAMEDATA / "Person.bin").is_file()
            or not (GAMEDATA / "Job.bin").is_file()
            or not (GAMEDATA / "Item.bin").is_file()
            or not (GAMEDATA / "Skill.bin").is_file()
        ):
            self.skipTest("Vanilla fixtures missing")

        try:
            root = tk.Tk()
            root.withdraw()
        except tk.TclError as exc:
            self.skipTest(f"Tk display unavailable: {exc}")

        palette = THEMES["dark"]
        cb_errors: list[tuple[Any, Any, Any]] = []
        bg_errors: list[str] = []
        root.report_callback_exception = lambda exc, val, tb: cb_errors.append((exc, val, tb))
        orig_bgerror = None
        try:
            orig_bgerror = root.tk.call("info", "body", "bgerror")
        except tk.TclError:
            orig_bgerror = None
        root.tk.createcommand("bgerror", lambda msg: bg_errors.append(str(msg)))

        def _active_after_ids() -> tuple[str, ...]:
            return root.tk.splitlist(root.tk.call("after", "info"))

        try:
            ps = pc.PersonConfigSession(ROOT)
            iss = ic.ItemConfigSession(ROOT)
            job_entries = ps.job_picker_entries()
            item_entries = iss.item_picker_entries()
            self.assertTrue(job_entries)
            self.assertTrue(item_entries)
            self.assertTrue(iss.all_skills)

            job_dlg = pc_ui.JobPickerDialog(
                root,
                "兵种测试",
                job_entries,
                palette,
                initial_value=job_entries[0]["jid"],
            )
            job_after_id = job_dlg._locate_after_id
            self.assertIsNotNone(job_after_id)
            self.assertIn(job_after_id, _active_after_ids())
            job_dlg.destroy()
            self.assertIsNone(job_dlg._locate_after_id)
            self.assertNotIn(job_after_id, _active_after_ids())

            item_dlg = mc_ui.ItemPickerDialog(
                root,
                "道具测试",
                item_entries,
                palette,
                initial_value=item_entries[0][0],
            )
            item_after_id = item_dlg._locate_after_id
            self.assertIsNotNone(item_after_id)
            self.assertIn(item_after_id, _active_after_ids())
            item_dlg.destroy()
            self.assertIsNone(item_dlg._locate_after_id)
            self.assertNotIn(item_after_id, _active_after_ids())

            skill_dlg = ic_ui.SkillPickerDialog(
                root,
                "特技测试",
                iss.all_skills,
                palette,
                initial_value=iss.all_skills[0][0],
            )
            skill_after_id = skill_dlg._locate_after_id
            self.assertIsNotNone(skill_after_id)
            self.assertIn(skill_after_id, _active_after_ids())
            skill_dlg.destroy()
            self.assertIsNone(skill_dlg._locate_after_id)
            self.assertNotIn(skill_after_id, _active_after_ids())

            time.sleep(0.06)
            deadline = time.monotonic() + 0.15
            for _ in range(200):
                did_event = root.dooneevent(_tkinter.DONT_WAIT)
                if not did_event and time.monotonic() >= deadline:
                    break
                if not did_event:
                    time.sleep(0.005)
            self.assertEqual(cb_errors, [], f"Unexpected Tk callback exceptions: {cb_errors}")
            self.assertEqual(bg_errors, [], f"Unexpected Tcl bgerror messages: {bg_errors}")
        finally:
            if orig_bgerror is not None:
                try:
                    root.tk.call("proc", "bgerror", "msg", orig_bgerror)
                except Exception:
                    pass
            try:
                root.destroy()
            except Exception:
                pass

    def test_shop_merge_first_save_lock_person_del_and_cross_mod_target(self):
        import copy
        import shutil
        import threading
        import gamedata_bin as gb
        import item_config as ic
        import merge_adapters as ma
        import mod_project as mp
        import person_config as pc

        if (
            not (GAMEDATA / "Item.bin").is_file()
            or not (GAMEDATA / "Legion.bin").is_file()
            or not (GAMEDATA / "Skill.bin").is_file()
            or not (GAMEDATA / "Person.bin").is_file()
        ):
            self.skipTest("Vanilla fixtures missing")

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)

            # 1a. Two sessions edit price vs discount of same shop entry -> 1 row preserving both
            mod_shop = t / "mod_shop"
            mod_shop.mkdir()
            sh_a = ic.ItemConfigSession(ROOT, mod_shop)
            sh_b = ic.ItemConfigSession(ROOT, mod_shop)
            shop_grp_name = "帝都ダグシオン_武器屋"
            grp_a = next(g for g in sh_a.shops_table().groups if g.name == shop_grp_name)
            row_idx = next(i for i, r in enumerate(grp_a.rows) if r.values.get("アイテム") == "IID_木製の剣")
            base_er = grp_a.rows[row_idx].excel_row

            sh_a.update_shop_row(shop_grp_name, row_idx, {"値段": 777})
            sh_b.update_shop_row(shop_grp_name, row_idx, {"割引率": 15})
            sh_a.save_to_mod_dir()
            sh_b.save_to_mod_dir()

            merged_shop_bf = gb.read_bin(mod_shop / "GameData" / "Item.bin")
            merged_grp = next(g for g in merged_shop_bf.table("店").groups if g.name == shop_grp_name)
            matching_er = [r for r in merged_grp.rows if r.excel_row == base_er]
            self.assertEqual(len(matching_er), 1)
            self.assertEqual(matching_er[0].values.get("値段"), 777)
            self.assertEqual(matching_er[0].values.get("割引率"), 15)
            self.assertEqual(matching_er[0].values.get("アイテム"), "IID_木製の剣")

            # 1b. Ambiguous shop row identity (duplicate excel_row or item swap/reuse) -> conflict reported
            dup_inc = copy.deepcopy(sh_a.van_bf)
            d_grp = next(g for g in dup_inc.table("店").groups if g.name == shop_grp_name)
            dup_row = copy.deepcopy(d_grp.rows[row_idx])
            dup_row.values["値段"] = 888
            d_grp.rows.insert(row_idx + 1, dup_row)
            _, dup_info = ma.merge_bin_three_way(sh_a.van_bf, dup_inc, sh_b.cur_bf)
            self.assertTrue(any(c.get("table") == "店" for c in dup_info["conflicts"]))

            reused_inc = copy.deepcopy(sh_a.van_bf)
            r_grp = next(g for g in reused_inc.table("店").groups if g.name == shop_grp_name)
            r_grp.rows[row_idx].values["アイテム"] = "IID_鉄の剣"
            _, reused_info = ma.merge_bin_three_way(sh_a.van_bf, reused_inc, sh_b.cur_bf)
            self.assertTrue(any(c.get("table") == "店" for c in reused_info["conflicts"]))

            # 2. First save creating GameData/: lock key invariant & second save waits then merges cleanly
            mod_first = t / "mod_first"
            mod_first.mkdir()
            key_before = mp._canonical_project_lock_key(mod_first / "GameData")
            s1 = ic.ItemConfigSession(ROOT, mod_first)
            s2 = ic.ItemConfigSession(ROOT, mod_first)
            idx_wooden = next(i for i, r in enumerate(s1.items_table().rows) if r.key == "IID_木製の剣")
            idx_iron = next(i for i, r in enumerate(s1.items_table().rows) if r.key == "IID_鉄の剣")
            s1.update_item_row(idx_wooden, {"威力": 19})
            s2.update_item_row(idx_iron, {"威力": 23})

            s1_created_gd = threading.Event()
            s1_release = threading.Event()
            s2_done = threading.Event()
            lock_errs: list[BaseException] = []
            orig_van_inodes = s1._vanilla_file_inodes

            def _s1_pause_after_mkdir():
                (mod_first / "GameData").mkdir(parents=True, exist_ok=True)
                self.assertEqual(mp._canonical_project_lock_key(mod_first / "GameData"), key_before)
                s1_created_gd.set()
                self.assertTrue(s1_release.wait(timeout=10))
                return orig_van_inodes()

            s1._vanilla_file_inodes = _s1_pause_after_mkdir

            def _run_s2():
                try:
                    s2.save_to_mod_dir()
                except BaseException as exc:
                    lock_errs.append(exc)
                finally:
                    s2_done.set()

            th1 = threading.Thread(target=lambda: s1.save_to_mod_dir())
            th1.start()
            self.assertTrue(s1_created_gd.wait(timeout=10))
            th2 = threading.Thread(target=_run_s2)
            th2.start()
            # Session 2 must remain blocked behind Session 1's Mod data-root lock even after GameData/ exists
            self.assertFalse(s2_done.wait(timeout=0.08))
            s1_release.set()
            th1.join(timeout=10)
            th2.join(timeout=10)
            self.assertEqual(lock_errs, [])

            first_gd_item = gb.read_bin(mod_first / "GameData" / "Item.bin").table("アイテム")
            self.assertEqual(first_gd_item.rows[idx_wooden].values["威力"], 19)
            self.assertEqual(first_gd_item.rows[idx_iron].values["威力"], 23)

            # 3. Custom skill deleted first -> Person save referencing that SID MUST fail & preserve dirty edits
            mod_pdel = t / "mod_pdel"
            (mod_pdel / "GameData").mkdir(parents=True)
            s_pinit = ic.ItemConfigSession(ROOT, mod_pdel)
            s_pinit.clone_skill_row(0, "SID_PERSON_DEL_FIRST", new_name_zh="先删特技")
            s_pinit.save_to_mod_dir()

            p_sess = pc.PersonConfigSession(ROOT, mod_pdel)
            orig_forced = list(p_sess.find_person_row("PID_カイ").values.get("強制スキル") or [])
            p_sess.update_person_row("PID_カイ", {"強制スキル": orig_forced + ["SID_PERSON_DEL_FIRST"]})

            s_pdel = ic.ItemConfigSession(ROOT, mod_pdel)
            del_idx = next(i for i, r in enumerate(s_pdel.skill_table().rows) if r.key == "SID_PERSON_DEL_FIRST")
            self.assertTrue(s_pdel.delete_added_skill_row(del_idx))
            s_pdel.save_to_mod_dir()

            with self.assertRaises(ValueError) as pdel_ctx:
                p_sess.save_to_mod_dir()
            self.assertIn("SID_PERSON_DEL_FIRST", str(pdel_ctx.exception))
            self.assertTrue(p_sess.dirty_bins["person"])
            self.assertIn("SID_PERSON_DEL_FIRST", p_sess.find_person_row("PID_カイ").values.get("強制スキル") or [])
            self.assertFalse((mod_pdel / "GameData" / "Person.bin").exists())

            # 4. Saving Legion ref to another Mod lacking Skill.bin must not treat source Skill.bin as target
            src_m = t / "src_custom_sk_mod"
            (src_m / "GameData").mkdir(parents=True)
            s_m_init = ic.ItemConfigSession(ROOT, src_m)
            s_m_init.clone_skill_row(0, "SID_SRC_MOD_ONLY", new_name_zh="仅源Mod特技")
            s_m_init.save_to_mod_dir()

            s_m_ref = ic.ItemConfigSession(ROOT, src_m)
            lgid = s_m_ref.legion_table().rows[0].key
            orig_leg_sk = list(s_m_ref.legion_table().rows[0].values.get("追加スキル") or [])
            s_m_ref.update_legion_row(lgid, {"追加スキル": orig_leg_sk + ["SID_SRC_MOD_ONLY"]})

            tgt_m = t / "tgt_no_skill_mod"
            tgt_m.mkdir()
            with self.assertRaises(ValueError) as xmod_ctx:
                s_m_ref.save_to_mod_dir(tgt_m)
            self.assertIn("SID_SRC_MOD_ONLY", str(xmod_ctx.exception))
            self.assertTrue(s_m_ref._legion_dirty)
            self.assertFalse((tgt_m / "GameData").exists())

    def test_same_window_unsaved_skill_blocked_across_person_growth_costume_and_exports(self):
        import item_config as ic

        if (
            not (GAMEDATA / "Person.bin").is_file()
            or not (GAMEDATA / "Growth.bin").is_file()
            or not (GAMEDATA / "Costume.bin").is_file()
            or not (GAMEDATA / "Skill.bin").is_file()
        ):
            self.skipTest("Vanilla fixtures missing")

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            work_mod = t / "same_win_mod"
            work_mod.mkdir()

            iss = ic.ItemConfigSession(ROOT, work_mod)
            ps = pc.PersonConfigSession(ROOT, work_mod, item_skill_session=iss)

            # Clone a new skill in memory ONLY (do NOT save or export iss yet)
            new_sid = "SID_SAME_WIN_UNSAVED"
            iss.clone_skill_row(0, new_sid, new_name_zh="同窗未保存特技")

            # 1. Reference in Growth.bin (技能習得) & Costume.bin (衣装制限) & Person.bin (強制スキル)
            lid_grp = ps.growth_learn_table().groups[0].name
            ps.add_learnset_entry(lid_grp, level=1, prof_type=0, prof_level=0, skill_id=new_sid)
            ps.add_costume_restriction("PID_カイ", skill_id=new_sid)
            orig_forced = list(ps.find_person_row("PID_カイ").values.get("強制スキル") or [])
            ps.update_person_row("PID_カイ", {"強制スキル": orig_forced + [new_sid]})

            rom_fail = t / "rom_fail"
            proj_fail = t / "proj_fail"
            for fn in (
                lambda: ps.save_to_mod_dir(),
                lambda: ps.export_romfs(rom_fail),
                lambda: ps.export_project(proj_fail),
            ):
                with self.assertRaises(ValueError) as ctx:
                    fn()
                self.assertIn(new_sid, str(ctx.exception))

            self.assertTrue(ps.dirty_bins["person"])
            self.assertTrue(ps.dirty_bins["growth"])
            self.assertTrue(ps.dirty_bins["costume"])
            self.assertFalse((work_mod / "GameData").exists())
            self.assertFalse(rom_fail.exists())
            self.assertFalse((proj_fail / "patches" / "gamedata").exists())

            # Test each file independently too (Growth alone and Costume alone) so none slip through
            ps_g = pc.PersonConfigSession(ROOT, work_mod, item_skill_session=iss)
            ps_g.add_learnset_entry(lid_grp, level=2, prof_type=0, prof_level=0, skill_id=new_sid)
            for fn in (
                lambda: ps_g.save_to_mod_dir(),
                lambda: ps_g.export_romfs(t / "rom_g_fail"),
                lambda: ps_g.export_project(t / "proj_g_fail"),
            ):
                with self.assertRaises(ValueError) as g_ctx:
                    fn()
                self.assertIn(new_sid, str(g_ctx.exception))
                self.assertIn("Growth.bin", str(g_ctx.exception))

            ps_c = pc.PersonConfigSession(ROOT, work_mod, item_skill_session=iss)
            ps_c.add_costume_restriction("PID_カイ", skill_id=new_sid)
            for fn in (
                lambda: ps_c.save_to_mod_dir(),
                lambda: ps_c.export_romfs(t / "rom_c_fail"),
                lambda: ps_c.export_project(t / "proj_c_fail"),
            ):
                with self.assertRaises(ValueError) as c_ctx:
                    fn()
                self.assertIn(new_sid, str(c_ctx.exception))
                self.assertIn("Costume.bin", str(c_ctx.exception))

            # 2. Once target Skill.bin is saved/exported first, retrying ps succeeds across all 3 outputs
            iss.save_to_mod_dir()
            ps.save_to_mod_dir()
            saved_p = gb.read_bin(work_mod / "GameData" / "Person.bin")
            saved_g = gb.read_bin(work_mod / "GameData" / "Growth.bin")
            saved_c = gb.read_bin(work_mod / "GameData" / "Costume.bin")
            self.assertIn(
                new_sid,
                next(r for r in saved_p.table("個人").rows if r.key == "PID_カイ").values.get("強制スキル") or [],
            )
            self.assertTrue(
                any(r.values.get("スキル") == new_sid for grp in saved_g.table("技能習得").groups for r in grp.rows)
            )
            self.assertTrue(
                any(r.values.get("禁止スキル") == new_sid for r in saved_c.table("衣装制限").rows)
            )

            rom_ok = t / "rom_ok"
            iss.export_romfs(rom_ok)
            ps.export_romfs(rom_ok)
            self.assertTrue((rom_ok / "GameData" / "Skill.bin").is_file())
            self.assertTrue((rom_ok / "GameData" / "Person.bin").is_file())
            self.assertTrue((rom_ok / "GameData" / "Growth.bin").is_file())
            self.assertTrue((rom_ok / "GameData" / "Costume.bin").is_file())

            proj_ok = t / "proj_ok"
            iss.export_project(proj_ok)
            ps.export_project(proj_ok)
            built_ok = t / "built_ok"
            mp.build_mod(ROOT, proj_ok, built_ok)
            self.assertIn(new_sid, {r.key for r in gb.read_bin(built_ok / "GameData" / "Skill.bin").table("スキル").rows})
            self.assertIn(
                new_sid,
                next(
                    r for r in gb.read_bin(built_ok / "GameData" / "Person.bin").table("個人").rows if r.key == "PID_カイ"
                ).values.get("強制スキル") or [],
            )
            self.assertTrue(
                any(
                    r.values.get("スキル") == new_sid
                    for grp in gb.read_bin(built_ok / "GameData" / "Growth.bin").table("技能習得").groups
                    for r in grp.rows
                )
            )
            self.assertTrue(
                any(
                    r.values.get("禁止スキル") == new_sid
                    for r in gb.read_bin(built_ok / "GameData" / "Costume.bin").table("衣装制限").rows
                )
            )

            # 3. Full assets/romfs/GameData/Skill.bin satisfies export_project; patch overriding asset without SID rejects
            proj_asset = t / "proj_asset_skill"
            (proj_asset / "assets" / "romfs" / "GameData").mkdir(parents=True)
            (proj_asset / "assets" / "romfs" / "GameData" / "Skill.bin").write_bytes(gb.write_bin(iss.cur_skill_bf))
            ps_asset = pc.PersonConfigSession(ROOT, work_mod, item_skill_session=iss)
            ps_asset.export_project(proj_asset)
            built_asset = t / "built_asset"
            mp.build_mod(ROOT, proj_asset, built_asset)
            self.assertIn(new_sid, {r.key for r in gb.read_bin(built_asset / "GameData" / "Skill.bin").table("スキル").rows})
            self.assertIn(
                new_sid,
                next(
                    r for r in gb.read_bin(built_asset / "GameData" / "Person.bin").table("個人").rows if r.key == "PID_カイ"
                ).values.get("強制スキル") or [],
            )

            # Patch overriding full asset Skill.bin (lacking new_sid) must still block Person export before writing
            proj_override = t / "proj_override_skill"
            (proj_override / "assets" / "romfs" / "GameData").mkdir(parents=True)
            (proj_override / "assets" / "romfs" / "GameData" / "Skill.bin").write_bytes(gb.write_bin(iss.cur_skill_bf))
            van_sk_patcher = ic.ItemConfigSession(ROOT)
            van_sk_patcher.update_skill_row("SID_剛撃", {"物攻": 11})
            van_sk_patcher.export_project(proj_override)
            self.assertTrue((proj_override / "patches" / "gamedata" / "Skill.bin.patch.json").is_file())
            with self.assertRaises(ValueError) as ov_ctx:
                ps_asset.export_project(proj_override)
            self.assertIn(new_sid, str(ov_ctx.exception))
            self.assertFalse((proj_override / "patches" / "gamedata" / "Person.bin.patch.json").exists())

            # Exporting a vanilla-skill-only patch into proj_asset (would override asset Skill.bin and drop new_sid) MUST abort
            with self.assertRaises(ValueError) as sk_ov_ctx:
                van_sk_patcher.export_project(proj_asset)
            self.assertIn(new_sid, str(sk_ov_ctx.exception))
            self.assertFalse((proj_asset / "patches" / "gamedata" / "Skill.bin.patch.json").exists())

            # Removing Skill.bin.patch.json when assets/romfs/GameData/Skill.bin still provides new_sid MUST succeed
            proj_unlink_asset = t / "proj_unlink_asset"
            (proj_unlink_asset / "assets" / "romfs" / "GameData").mkdir(parents=True)
            (proj_unlink_asset / "assets" / "romfs" / "GameData" / "Skill.bin").write_bytes(gb.write_bin(iss.cur_skill_bf))
            iss_unlink = ic.ItemConfigSession(ROOT)
            iss_unlink.clone_skill_row(0, new_sid, new_name_zh="资产保底特技")
            iss_unlink.export_project(proj_unlink_asset)
            ps_asset.export_project(proj_unlink_asset)
            del_u_idx = next(i for i, r in enumerate(iss_unlink.skill_table().rows) if r.key == new_sid)
            # Clear target project Skill.bin.patch.json (falls back to asset Skill.bin containing new_sid)
            orig_provider = iss_unlink._live_companion_bins_provider
            iss_unlink.delete_added_skill_row(del_u_idx)
            iss_unlink._live_companion_bins_provider = orig_provider
            man_u = iss_unlink.export_project(proj_unlink_asset)
            self.assertNotIn("Skill.bin", man_u["gamedata_patches"])
            self.assertFalse((proj_unlink_asset / "patches" / "gamedata" / "Skill.bin.patch.json").exists())
            built_unlink = t / "built_unlink_asset"
            mp.build_mod(ROOT, proj_unlink_asset, built_unlink)
            self.assertIn(new_sid, {r.key for r in gb.read_bin(built_unlink / "GameData" / "Skill.bin").table("スキル").rows})

    def test_asset_rule_lookup_priority_and_abgr_colors(self):
        if not (GAMEDATA / "AssetTable.bin").is_file():
            self.skipTest("GameData/AssetTable.bin not present")
        # 1. ABGR little-endian RGBA pack/unpack
        kai_skin = 4286616752  # 0xFF8094B0 -> RGB(176, 148, 128), A=255
        self.assertEqual(pc.abgr_u32_to_rgba(kai_skin), (176, 148, 128, 255))
        self.assertEqual(pc.abgr_u32_to_rgb_hex(kai_skin), "#B09480")
        self.assertEqual(pc.rgba_to_abgr_u32(176, 148, 128, 255), kai_skin)
        self.assertEqual(pc.format_rgba_hex(kai_skin), "0xFF8094B0")

        # 2. Primary rule & default body rule resolution for playable characters
        sess = pc.PersonConfigSession(ROOT, VEYLE / "romfs" if (VEYLE / "romfs").is_dir() else None)
        kai = sess.linked_asset_summary("PID_カイ")
        self.assertEqual(kai["body_model"], "CD_017")
        self.assertEqual(kai["head_model"], "HD_017")
        self.assertEqual(kai["hair_model"], "HR_017")
        self.assertEqual(kai["fid_key"], "FID_カイ")
        self.assertEqual(kai["face_id"], "017")
        self.assertEqual(kai["skin_color"], kai_skin)

        dietrich = sess.linked_asset_summary("PID_ディートリヒ")
        self.assertEqual(dietrich["body_model"], "CD_019")
        self.assertEqual(dietrich["head_model"], "HD_019")
        self.assertEqual(dietrich["hair_model"], "HR_019")
        self.assertEqual(dietrich["fid_key"], "FID_ディートリヒ")

        # All 74 playable units should resolve a non-empty Spine face_id
        playable = [r for r in sess.person_table().rows if int(r.values.get("通し番号", 0) or 0) > 0]
        self.assertGreaterEqual(len(playable), 70)
        resolved_faces = [
            r.key for r in playable
            if sess.linked_asset_summary(r.key)["face_id"] not in ("", "NoFace")
        ]
        self.assertEqual(len(resolved_faces), len(playable))

        # 3. Model owner PIDs map CD_017 / HD_017 / HR_017 cleanly to Kai first
        owners = sess.model_owner_pids()
        self.assertEqual(owners["body"]["CD_017"][0][0], "PID_カイ")
        self.assertEqual(owners["head"]["HD_017"][0][0], "PID_カイ")
        self.assertEqual(owners["hair"]["HR_017"][0][0], "PID_カイ")

        # 4. Fast PID -> real FID mapping resolves mismatched PID/FID characters AND matches detail lookup 100%
        fid_map = sess.person_fid_map()
        self.assertEqual(fid_map.get("PID_グラディウス"), "FID_グルジン仮面無し")
        self.assertEqual(fid_map.get("PID_イシュマール"), "FID_イシュマール男A")
        self.assertEqual(fid_map.get("PID_カイ"), "FID_カイ")
        # Verify the 5 historically divergent characters + full-table parity with find_primary_asset_rule()
        for check_pid in (
            "PID_WD_ベルトラン",
            "PID_冥将_イニオニ",
            "PID_SC11_09_イニオニ",
            "PID_WD_シンラ",
            "PID_SC13_07_バーン・バーン",
        ):
            if sess.find_person_row(check_pid) is not None:
                detail_fid = sess.linked_asset_summary(check_pid)["fid_key"]
                self.assertEqual(fid_map.get(check_pid), detail_fid, f"FID mismatch for {check_pid}")
        # Full-table spot parity across all rules having 容姿
        app_key_norm = {}
        for ar in sess.asset_appearance_table().rows:
            if ar.key:
                app_key_norm[ar.key] = ar.key
                if ar.key.startswith("FID_"):
                    app_key_norm[ar.key.removeprefix("FID_")] = ar.key
        mismatches = []
        for prow in sess.person_table().rows:
            if not prow.key:
                continue
            pr = sess.find_primary_asset_rule(prow.key)
            app_ref = str(pr.values.get("容姿", "")).strip() if pr is not None else ""
            expected_fid = (
                app_key_norm.get(app_ref) or (app_ref if app_ref.startswith("FID_") else f"FID_{app_ref}")
                if app_ref
                else None
            )
            if fid_map.get(prow.key) != expected_fid:
                mismatches.append((prow.key, fid_map.get(prow.key), expected_fid))
        self.assertEqual(mismatches, [], f"person_fid_map diverged from find_primary_asset_rule: {mismatches[:5]}")

    def test_body_model_edit_clear_reload_and_shared_rule_isolation(self):
        if not (GAMEDATA / "AssetTable.bin").is_file() or not (GAMEDATA / "Person.bin").is_file():
            self.skipTest("GameData/AssetTable.bin or Person.bin not present")

        # 1. Exclusive default-outfit body_rule (PID_カイ): edit -> export -> reload, then clear -> export -> reload
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            s_edit = pc.PersonConfigSession(ROOT)
            self.assertEqual(s_edit.linked_asset_summary("PID_カイ")["body_model"], "CD_017")
            self.assertEqual(s_edit.find_primary_asset_rule("PID_カイ").values.get("体モデル"), "")

            s_edit.update_asset_appearance("PID_カイ", {"体モデル": "CD_019"}, {})
            self.assertTrue(s_edit.dirty_bins["asset"])
            self.assertEqual(s_edit.linked_asset_summary("PID_カイ")["body_model"], "CD_019")
            # Primary rule must remain empty (edit went to Kai's default body_rule, not broad base rule)
            self.assertEqual(s_edit.find_primary_asset_rule("PID_カイ").values.get("体モデル"), "")

            out_edit = t / "romfs_edit"
            s_edit.export_romfs(out_edit)
            s_reloaded = pc.PersonConfigSession(ROOT, out_edit)
            self.assertEqual(s_reloaded.linked_asset_summary("PID_カイ")["body_model"], "CD_019")

            # Now clear 体モデル -> must actually clear body_rule and mark dirty
            self.assertFalse(s_reloaded.dirty_bins["asset"])
            s_reloaded.update_asset_appearance("PID_カイ", {"体モデル": ""}, {})
            self.assertTrue(s_reloaded.dirty_bins["asset"])
            self.assertEqual(s_reloaded.linked_asset_summary("PID_カイ")["body_model"], "")

            out_clear = t / "romfs_clear"
            s_reloaded.export_romfs(out_clear)
            s_cleared = pc.PersonConfigSession(ROOT, out_clear)
            self.assertEqual(s_cleared.linked_asset_summary("PID_カイ")["body_model"], "")
            self.assertEqual(s_cleared.find_primary_asset_rule("PID_カイ").values.get("体モデル"), "")

            # Re-fill after clear+reload -> must write back to default body_rule, NOT primary_rule!
            s_cleared.update_asset_appearance("PID_カイ", {"体モデル": "CD_018"}, {})
            self.assertEqual(s_cleared.linked_asset_summary("PID_カイ")["body_model"], "CD_018")
            self.assertEqual(s_cleared.find_primary_asset_rule("PID_カイ").values.get("体モデル"), "")
            out_refill = t / "romfs_refill"
            s_cleared.export_romfs(out_refill)
            s_refilled = pc.PersonConfigSession(ROOT, out_refill)
            self.assertEqual(s_refilled.linked_asset_summary("PID_カイ")["body_model"], "CD_018")
            self.assertEqual(s_refilled.find_primary_asset_rule("PID_カイ").values.get("体モデル"), "")

            # 1b. Multi-variant body rules (PID_イシュマール 男/女 身体A..E): clear -> reload stays empty -> refill
            s_ism = pc.PersonConfigSession(ROOT)
            self.assertEqual(s_ism.linked_asset_summary("PID_イシュマール")["body_model"], "CD_IsmM02")
            s_ism.update_asset_appearance("PID_イシュマール", {"体モデル": ""}, {})
            s_ism.export_romfs(t / "romfs_ism_clr")
            s_ism2 = pc.PersonConfigSession(ROOT, t / "romfs_ism_clr")
            self.assertEqual(s_ism2.linked_asset_summary("PID_イシュマール")["body_model"], "")
            s_ism2.update_asset_appearance("PID_イシュマール", {"体モデル": "CD_018"}, {})
            s_ism2.export_romfs(t / "romfs_ism_refill")
            s_ism3 = pc.PersonConfigSession(ROOT, t / "romfs_ism_refill")
            self.assertEqual(s_ism3.linked_asset_summary("PID_イシュマール")["body_model"], "CD_018")
            self.assertEqual(s_ism3.find_primary_asset_rule("PID_イシュマール").values.get("体モデル"), "")

            # 1c. Inheritance isolation (PID_SC00_05_カイ inherits PID_カイ via アセット流用)
            s_inh = pc.PersonConfigSession(ROOT)
            self.assertEqual(s_inh.linked_asset_summary("PID_SC00_05_カイ")["body_model"], "CD_017")
            s_inh.update_asset_appearance("PID_SC00_05_カイ", {"体モデル": "CD_019"}, {})
            s_inh.export_romfs(t / "romfs_inh_edit")
            s_inh2 = pc.PersonConfigSession(ROOT, t / "romfs_inh_edit")
            self.assertEqual(s_inh2.linked_asset_summary("PID_SC00_05_カイ")["body_model"], "CD_019")
            self.assertEqual(s_inh2.linked_asset_summary("PID_カイ")["body_model"], "CD_017")
            s_inh2.update_asset_appearance("PID_SC00_05_カイ", {"体モデル": ""}, {})
            s_inh2.export_romfs(t / "romfs_inh_clr")
            s_inh3 = pc.PersonConfigSession(ROOT, t / "romfs_inh_clr")
            self.assertEqual(s_inh3.linked_asset_summary("PID_SC00_05_カイ")["body_model"], "")
            self.assertEqual(s_inh3.linked_asset_summary("PID_カイ")["body_model"], "CD_017")
            s_inh3.update_asset_appearance("PID_SC00_05_カイ", {"体モデル": "CD_018"}, {})
            s_inh3.export_romfs(t / "romfs_inh_refill")
            s_inh4 = pc.PersonConfigSession(ROOT, t / "romfs_inh_refill")
            self.assertEqual(s_inh4.linked_asset_summary("PID_SC00_05_カイ")["body_model"], "CD_018")
            self.assertEqual(s_inh4.linked_asset_summary("PID_カイ")["body_model"], "CD_017")

            # 1d. Direct shared AID isolation (PID_冥将_カイ shares AID_カイ with PID_カイ)
            s_aid = pc.PersonConfigSession(ROOT)
            s_aid.update_asset_appearance("PID_冥将_カイ", {"体モデル": "CD_019"}, {})
            self.assertEqual(s_aid.linked_asset_summary("PID_冥将_カイ")["body_model"], "CD_019")
            self.assertEqual(s_aid.linked_asset_summary("PID_カイ")["body_model"], "CD_017")
            s_aid.update_asset_appearance("PID_冥将_カイ", {"体モデル": ""}, {})
            self.assertEqual(s_aid.linked_asset_summary("PID_冥将_カイ")["body_model"], "")
            self.assertEqual(s_aid.linked_asset_summary("PID_カイ")["body_model"], "CD_017")

            # 1e. Shared FID isolation: editing ONLY face, ONLY voice, or model+face on PID_SC00_05_カイ
            # must fork FID_SC00_05_カイ and leave PID_カイ's FID_カイ (017 / Kai0) completely untouched!
            s_face_only = pc.PersonConfigSession(ROOT)
            orig_kai_voice = s_face_only.linked_asset_summary("PID_カイ")["voice"]
            s_face_only.update_asset_appearance("PID_SC00_05_カイ", {}, {"フェイス": "019"})
            s_face_only.export_romfs(t / "romfs_fid_face")
            s_fo2 = pc.PersonConfigSession(ROOT, t / "romfs_fid_face")
            self.assertEqual(s_fo2.linked_asset_summary("PID_SC00_05_カイ")["face_id"], "019")
            self.assertEqual(s_fo2.linked_asset_summary("PID_SC00_05_カイ")["voice"], orig_kai_voice)
            self.assertEqual(s_fo2.linked_asset_summary("PID_カイ")["face_id"], "017")
            self.assertEqual(s_fo2.linked_asset_summary("PID_カイ")["voice"], orig_kai_voice)

            s_voice_only = pc.PersonConfigSession(ROOT)
            s_voice_only.update_asset_appearance("PID_SC00_05_カイ", {}, {"ボイス": "Dit0"})
            s_voice_only.export_romfs(t / "romfs_fid_voice")
            s_vo2 = pc.PersonConfigSession(ROOT, t / "romfs_fid_voice")
            self.assertEqual(s_vo2.linked_asset_summary("PID_SC00_05_カイ")["voice"], "Dit0")
            self.assertEqual(s_vo2.linked_asset_summary("PID_SC00_05_カイ")["face_id"], "017")
            self.assertEqual(s_vo2.linked_asset_summary("PID_カイ")["voice"], orig_kai_voice)
            self.assertEqual(s_vo2.linked_asset_summary("PID_カイ")["face_id"], "017")

            s_both = pc.PersonConfigSession(ROOT)
            s_both.update_asset_appearance("PID_SC00_05_カイ", {"頭モデル": "HD_019"}, {"フェイス": "019"})
            s_both.export_romfs(t / "romfs_fid_both")
            s_b2 = pc.PersonConfigSession(ROOT, t / "romfs_fid_both")
            self.assertEqual(s_b2.linked_asset_summary("PID_SC00_05_カイ")["head_model"], "HD_019")
            self.assertEqual(s_b2.linked_asset_summary("PID_SC00_05_カイ")["face_id"], "019")
            self.assertEqual(s_b2.linked_asset_summary("PID_カイ")["head_model"], "HD_017")
            self.assertEqual(s_b2.linked_asset_summary("PID_カイ")["face_id"], "017")

            # 1f. Mixed multi_clause + shared_aid (PID_SC12_01_海獣_boss & PID_赤耳 sharing ["JID_海獣", "AID_赤耳"])
            s_mix = pc.PersonConfigSession(ROOT)
            boss_pid, aka_pid = "PID_SC12_01_海獣_boss", "PID_赤耳"
            if s_mix.find_person_row(boss_pid) is not None and s_mix.find_person_row(aka_pid) is not None:
                orig_aka_body = s_mix.linked_asset_summary(aka_pid)["body_model"]
                s_mix.update_asset_appearance(boss_pid, {"体モデル": "CD_019"}, {})
                boss_rule = s_mix.find_primary_asset_rule(boss_pid)
                self.assertIsNotNone(boss_rule)
                assert boss_rule is not None
                # The newly isolated rule's actual condition clauses MUST match ONLY boss_pid, never aka_pid!
                self.assertEqual(s_mix._rule_matching_person_pids(boss_rule), {boss_pid})
                s_mix.export_romfs(t / "romfs_mix")
                s_mix2 = pc.PersonConfigSession(ROOT, t / "romfs_mix")
                self.assertEqual(s_mix2.linked_asset_summary(boss_pid)["body_model"], "CD_019")
                self.assertEqual(s_mix2.linked_asset_summary(aka_pid)["body_model"], orig_aka_body)
                boss_rule2 = s_mix2.find_primary_asset_rule(boss_pid)
                self.assertIsNotNone(boss_rule2)
                assert boss_rule2 is not None
                self.assertEqual(s_mix2._rule_matching_person_pids(boss_rule2), {boss_pid})

        # 2. Shared body_rule (PID_SCXX_07_コンロンの民_男性 & PID_SC18_17_コンロンの民): editing/clearing one must NOT alter the other
        s_sh = pc.PersonConfigSession(ROOT)
        p_a, p_b = "PID_SCXX_07_コンロンの民_男性", "PID_SC18_17_コンロンの民"
        if s_sh.find_person_row(p_a) is not None and s_sh.find_person_row(p_b) is not None:
            orig_b = s_sh.linked_asset_summary(p_b)["body_model"]
            self.assertEqual(orig_b, "BD_223")
            s_sh.update_asset_appearance(p_a, {"体モデル": "CD_019"}, {})
            self.assertEqual(s_sh.linked_asset_summary(p_a)["body_model"], "CD_019")
            self.assertEqual(s_sh.linked_asset_summary(p_b)["body_model"], orig_b)
            s_sh.update_asset_appearance(p_a, {"体モデル": ""}, {})
            self.assertEqual(s_sh.linked_asset_summary(p_a)["body_model"], "")
            self.assertEqual(s_sh.linked_asset_summary(p_b)["body_model"], orig_b)

    def test_game_assets_bntx_decode_and_visual_preview_gui(self):
        import tkinter as tk
        from unittest.mock import patch as _mock_patch
        import game_assets as ga
        from mod_viewer import ModViewerApp

        if not (GAMEDATA / "Person.bin").is_file() or not (VEYLE / "romfs").is_dir():
            self.skipTest("GameData or FEFW-Veyle fixtures missing")

        # 1. Headless resolver & BNTX BC7 decode checks
        resv = ga.GameAssetResolver(vanilla_root=ROOT, mod_root=VEYLE / "romfs")
        if ga.can_decode_bntx():
            kai_face = resv.load_face_portrait("FID_カイ", expr="Face1", pid="PID_カイ", name_zh="凯伊")
            self.assertIsNotNone(kai_face)
            assert kai_face is not None
            self.assertEqual((kai_face.width, kai_face.height), (350, 350))
            self.assertEqual(kai_face.format_str, "BC7_SRGB")
            # Pixel-level regression check against bundled cai.png (catches Switch 1 vs Switch 2 GOB order bugs)
            wiki_cai_path = ROOT / "icons" / "units" / "cai.png"
            if wiki_cai_path.is_file() and kai_face.pil_image is not None:
                from PIL import Image as _PILImg
                w_im = _PILImg.open(wiki_cai_path).convert("RGBA").resize((120, 120))
                g_im = kai_face.pil_image.resize((120, 120))
                p1 = list(w_im.get_flattened_data() if hasattr(w_im, "get_flattened_data") else w_im.getdata())
                p2 = list(g_im.get_flattened_data() if hasattr(g_im, "get_flattened_data") else g_im.getdata())
                mse = sum((a[i] - b[i]) ** 2 for a, b in zip(p1, p2) for i in range(4)) / (len(p1) * 4)
                self.assertLess(mse, 80.0, f"Switch 2 GOB deswizzle pixel MSE too high: {mse:.1f}")
            exprs = [s for s, _lbl in resv.available_face_expressions("FID_カイ")]
            self.assertEqual(exprs, ["Face1", "Face0", "Face2", "Face3"])

            veyle_sp = resv.load_spine_portrait("VeylePort")
            self.assertIsNotNone(veyle_sp)
            assert veyle_sp is not None
            self.assertEqual((veyle_sp.width, veyle_sp.height), (800, 896))
            self.assertEqual(veyle_sp.format_str, "BC7_UNORM")
            self.assertFalse(veyle_sp.is_atlas_sheet)
            self.assertIn("4.1.24", veyle_sp.note)

        # Fallback to bundled icons/units/*.png when no Face.arc is available
        with tempfile.TemporaryDirectory(prefix="fefw-no-arc-") as td_no_arc:
            resv_fb = ga.GameAssetResolver(vanilla_root=Path(td_no_arc))
            fb_kai = resv_fb.load_face_portrait("FID_カイ", pid="PID_カイ", name_zh="凯伊")
            self.assertIsNotNone(fb_kai)
            assert fb_kai is not None
            self.assertEqual(fb_kai.source_kind, "bundled_icon")

        # 2. GUI visual preview & ABGR color swatch integration (all dialogs mocked to prevent blocking)
        def _fail_unexpected(*args, **kwargs):
            raise AssertionError(f"Unexpected modal dialog during GUI test: {args} {kwargs}")

        try:
            app = ModViewerApp(vanilla_dir=ROOT, mod_dir=VEYLE / "romfs", initial_mode="person_edit")
        except tk.TclError as exc:
            self.skipTest(f"Tk display unavailable: {exc}")
        app.withdraw()
        try:
            with (
                _mock_patch("person_config_ui.messagebox.showerror", side_effect=_fail_unexpected),
                _mock_patch("person_config_ui.messagebox.showwarning", side_effect=_fail_unexpected),
                _mock_patch("person_config_ui.messagebox.askyesno", side_effect=_fail_unexpected),
                _mock_patch("person_config_ui.messagebox.askyesnocancel", side_effect=_fail_unexpected),
            ):
                app.update_idletasks()
                ed = app._person_editor
                assert ed is not None

                # Select PID_Veyle -> verify Face.arc + Spine + anchors + prototype thumbs
                ed.person_tree.selection_set("PID_Veyle")
                ed._on_person_select(tk.Event())
                if ga.can_decode_bntx():
                    self.assertIsNotNone(ed._face_preview_photo)
                    self.assertIsNotNone(ed._spine_preview_photo)
                    self.assertIsNotNone(ed._header_avatar_photo)
                    self.assertIn("800×896", ed._spine_meta_lbl.cget("text"))
                    # Anchor crosshairs + checkerboard + image should be drawn on spine canvas
                    self.assertGreater(len(ed._spine_canvas.find_all()), 20)
                    self.assertIn("视线(0.44,0.45)", ed._anchor_info_lbl.cget("text"))

                # Select PID_カイ -> verify expression switching, prototype thumbnails, and ABGR swatch
                ed.person_tree.selection_set("PID_カイ")
                ed._on_person_select(tk.Event())
                self.assertEqual(ed._color_swatches["肌カラー"].cget("bg").upper(), "#B09480")
                self.assertIn("CD_017", ed._proto_widgets["体モデル"][1].cget("text"))
                self.assertIn("凯伊", ed._proto_widgets["体モデル"][2].cget("text"))

                # Switch body model to CD_019 -> prototype card updates dynamically to Dietrich
                ed._avar("体モデル").set("CD_019")
                self.assertIn("CD_019", ed._proto_widgets["体モデル"][1].cget("text"))
                self.assertIn("迪托利希", ed._proto_widgets["体モデル"][2].cget("text"))

                # Mock colorchooser -> picking RGB(16, 32, 48) preserves alpha 0xFF -> 0xFF302010
                with _mock_patch("person_config_ui.colorchooser.askcolor", return_value=((16.0, 32.0, 48.0), "#102030")):
                    ed._pick_color_swatch("肌カラー")
                self.assertEqual(ed._avar("肌カラー").get(), "0xFF302010")
                self.assertEqual(ed._color_swatches["肌カラー"].cget("bg").upper(), "#102030")

                if ga.can_decode_bntx():
                    ed._select_face_expr("Face0")
                    self.assertIn("Face0.arc", ed._face_meta_lbl.cget("text"))
                    self.assertIsNotNone(ed._face_preview_photo)

                # Verify PID_グラディウス uses real FID_グルジン仮面無し in person_tree thumbnail
                if ga.can_decode_bntx():
                    ed._search_var.set("PID_グラディウス")
                    ed._refresh_person_list()
                    self.assertTrue(ed.person_tree.exists("PID_グラディウス"))
                    self.assertTrue(bool(ed.person_tree.item("PID_グラディウス", "image")))
                    ed._search_var.set("")
                    ed._refresh_person_list(keep_pid="PID_カイ")

                    # Changing アセットフラグ updates person_tree thumbnail cache key (pid, fid)
                    ed._search_var.set("PID_カイ")
                    ed._refresh_person_list()
                    old_img = ed.person_tree.item("PID_カイ", "image")
                    self.assertTrue(bool(old_img))
                    ed.session.update_person_row("PID_カイ", {"アセットフラグ": "AID_ディートリヒ"})
                    self.assertEqual(ed.session.person_fid_map().get("PID_カイ"), "FID_ディートリヒ")
                    ed._refresh_person_list()
                    new_img = ed.person_tree.item("PID_カイ", "image")
                    self.assertTrue(bool(new_img))
                    self.assertNotEqual(new_img, old_img)
                    self.assertIn(("PID_カイ", "FID_ディートリヒ"), ed._tree_thumb_refs)
                    # Revert back so downstream checks stay clean
                    ed.session.update_person_row("PID_カイ", {"アセットフラグ": "AID_カイ"})
                    ed._search_var.set("")
                    ed._refresh_person_list(keep_pid="PID_カイ")

                # Verify RomFS setter & clear without writing user settings file
                with _mock_patch("mod_viewer.save_ui_settings"):
                    app.set_romfs_dir(VEYLE / "romfs")
                    self.assertEqual(ed.asset_resolver.romfs_root, (VEYLE / "romfs"))
                    self.assertEqual(ed.session.romfs_root, (VEYLE / "romfs"))
                    ed._clear_romfs_dir()
                    self.assertIsNone(ed.asset_resolver.romfs_root)
                    self.assertIsNone(ed.session.romfs_root)

                # Verify GUI _import_spine_dir shared-prefix warning (cancel) vs dedicated-prefix isolation
                src_veyle = VEYLE / "romfs" / "UI" / "Face" / "VeylePort"
                if src_veyle.is_dir():
                    with tempfile.TemporaryDirectory(prefix="fefw-gui-spine-") as sp_tmp:
                        sp_root = Path(sp_tmp)
                        for pref in ("017", "SC00_05_KaiPort"):
                            d = sp_root / pref
                            d.mkdir()
                            for ext in ("skel.zst", "atlas.zst", "bntx.zst"):
                                shutil.copy2(src_veyle / f"VeylePort.{ext}", d / f"{pref}.{ext}")
                            spdb_raw = (src_veyle / "VeylePort.spdb").read_bytes()
                            (d / f"{pref}.spdb").write_bytes(spdb_raw.replace(b"VeylePort", pref.encode("utf-8")))

                        ed._search_var.set("PID_SC00_05_カイ")
                        ed._refresh_person_list()
                        with _mock_patch(
                            "person_config_ui.messagebox.askyesnocancel",
                            return_value=False,
                        ) as mock_switch_draft:
                            ed.person_tree.selection_set("PID_SC00_05_カイ")
                            ed._on_person_select(tk.Event())
                        self.assertEqual(mock_switch_draft.call_count, 1)
                        # Shared prefix '017' -> askyesno returns False -> cancelled, nothing staged
                        with (
                            _mock_patch("person_config_ui.filedialog.askdirectory", return_value=str(sp_root / "017")),
                            _mock_patch("person_config_ui.messagebox.askyesno", return_value=False) as mock_ask,
                        ):
                            ed._import_spine_dir()
                        self.assertEqual(mock_ask.call_count, 1)
                        self.assertNotIn("017", ed.session.staged_portraits)
                        # Dedicated prefix 'SC00_05_KaiPort' -> no shared warning, isolated cleanly
                        with _mock_patch(
                            "person_config_ui.filedialog.askdirectory",
                            return_value=str(sp_root / "SC00_05_KaiPort"),
                        ):
                            ed._import_spine_dir()
                        self.assertIn("SC00_05_KaiPort", ed.session.staged_portraits)
                        self.assertEqual(ed._avar("フェイス").get(), "SC00_05_KaiPort")
                        self.assertEqual(ed.session.linked_asset_summary("PID_カイ")["face_id"], "017")
                        self.assertFalse(ed.session.linked_asset_summary("PID_カイ")["spine_staged"])
        finally:
            app.destroy()

    def test_forked_fid_face_arc_cloning_and_fallback(self):
        import json
        import game_assets as ga
        import zstandard

        if not (GAMEDATA / "Person.bin").is_file() or not (VEYLE / "romfs" / "Layout" / "Textures" / "Face1.arc.zst").is_file():
            self.skipTest("GameData or FEFW-Veyle Face*.arc.zst fixtures missing")
        if not ga.can_decode_bntx():
            self.skipTest("BNTX decode dependencies missing")

        # 1. With RomFS Face*.arc available: edit ONLY voice on PID_SC00_05_カイ -> fork FID_SC00_05_カイ
        sess = pc.PersonConfigSession(ROOT, romfs_root=VEYLE / "romfs")
        orig_sc = sess.linked_asset_summary("PID_SC00_05_カイ")
        self.assertEqual(orig_sc["fid_key"], "FID_カイ")
        self.assertEqual(orig_sc["voice"], "Kai0")

        sess.update_asset_appearance("PID_SC00_05_カイ", appearance_updates={"ボイス": "Kai1"})
        after_sc = sess.linked_asset_summary("PID_SC00_05_カイ")
        self.assertEqual(after_sc["fid_key"], "FID_SC00_05_カイ")
        self.assertEqual(after_sc["fallback_fid"], "FID_カイ")

        # Before export: preview falls back to FID_カイ and retains all 4 expressions
        resv_pre = ga.GameAssetResolver(vanilla_root=ROOT, romfs_root=VEYLE / "romfs")
        pre_exprs = [s for s, _l in resv_pre.available_face_expressions("FID_SC00_05_カイ", fallback_fid=after_sc["fallback_fid"])]
        self.assertEqual(pre_exprs, ["Face1", "Face0", "Face2", "Face3"])
        pre_img = resv_pre.load_face_portrait(
            "FID_SC00_05_カイ", expr="Face1", pid="PID_SC00_05_カイ", fallback_fid=after_sc["fallback_fid"],
        )
        self.assertIsNotNone(pre_img)
        assert pre_img is not None
        self.assertEqual((pre_img.width, pre_img.height), (350, 350))
        self.assertNotEqual(pre_img.source_kind, "bundled_icon")
        self.assertIn("FID_カイ", pre_img.note)

        # Export romfs -> clones FID_カイ -> FID_SC00_05_カイ across all 5 Face*.arc.zst packs
        with tempfile.TemporaryDirectory(prefix="fefw-fork-fid-") as td:
            out_dir = Path(td) / "romfs_out"
            cnt = sess.export_romfs(out_dir)
            self.assertEqual(cnt["face_arcs"], 5)
            self.assertEqual(cnt["warnings"], [])
            dctx = zstandard.ZstdDecompressor()
            for arc_name in ("Face.arc.zst", "Face0.arc.zst", "Face1.arc.zst", "Face2.arc.zst", "Face3.arc.zst"):
                arc_p = out_dir / "Layout" / "Textures" / arc_name
                self.assertTrue(arc_p.is_file(), f"Missing exported {arc_name}")
                sarc = ma.parse_sarc(dctx.decompress(arc_p.read_bytes()))
                bntx_key = next(k for k in sarc if k.lower().endswith(".bntx"))
                parsed = ma.parse_bntx(sarc[bntx_key])
                tex_names = {t["name"] for t in parsed["textures"]}
                self.assertIn("FID_SC00_05_カイ", tex_names, f"FID_SC00_05_カイ missing in {arc_name}")
                self.assertIn("FID_カイ", tex_names, f"FID_カイ lost in {arc_name}")

            # Reload fresh session + resolver WITHOUT external romfs_root or fallback_fid
            reloaded = pc.PersonConfigSession(ROOT, out_dir)
            rel_sc = reloaded.linked_asset_summary("PID_SC00_05_カイ")
            rel_kai = reloaded.linked_asset_summary("PID_カイ")
            self.assertEqual(rel_sc["fid_key"], "FID_SC00_05_カイ")
            self.assertEqual(rel_sc["voice"], "Kai1")
            self.assertEqual(rel_kai["fid_key"], "FID_カイ")
            self.assertEqual(rel_kai["voice"], "Kai0")

            resv_post = ga.GameAssetResolver(vanilla_root=ROOT, mod_root=out_dir)
            post_exprs = [s for s, _l in resv_post.available_face_expressions("FID_SC00_05_カイ")]
            self.assertEqual(post_exprs, ["Face1", "Face0", "Face2", "Face3"])
            post_img = resv_post.load_face_portrait("FID_SC00_05_カイ", expr="Face1", pid="PID_SC00_05_カイ")
            self.assertIsNotNone(post_img)
            assert post_img is not None
            self.assertEqual(post_img.source_kind, "mod_face_arc")
            self.assertEqual((post_img.width, post_img.height), (350, 350))
            self.assertEqual(post_img.format_str, "BC7_SRGB")
            self.assertEqual(
                [s for s, _l in resv_post.available_face_expressions("FID_カイ")],
                ["Face1", "Face0", "Face2", "Face3"],
            )

            # Re-exporting from reopened Dir A -> brand-new Dir C MUST preserve all 5 Face*.arc.zst packs!
            dir_c = Path(td) / "romfs_out_c"
            cnt_c = reloaded.export_romfs(dir_c)
            self.assertEqual(cnt_c["face_arcs"], 5)
            self.assertEqual(cnt_c["warnings"], [])
            reloaded_c = pc.PersonConfigSession(ROOT, dir_c)
            self.assertEqual(reloaded_c.linked_asset_summary("PID_SC00_05_カイ")["fid_key"], "FID_SC00_05_カイ")
            resv_c = ga.GameAssetResolver(vanilla_root=ROOT, mod_root=dir_c)
            self.assertEqual(
                [s for s, _l in resv_c.available_face_expressions("FID_SC00_05_カイ")],
                ["Face1", "Face0", "Face2", "Face3"],
            )
            img_c = resv_c.load_face_portrait("FID_SC00_05_カイ", expr="Face1", pid="PID_SC00_05_カイ")
            self.assertIsNotNone(img_c)
            assert img_c is not None
            self.assertEqual(img_c.source_kind, "mod_face_arc")
            self.assertEqual((img_c.width, img_c.height), (350, 350))

            # export_project with RomFS available -> packs 5 Face*.arc.zst and keeps mod.json free of runtime keys
            proj_ok = Path(td) / "proj_ok"
            man_ok = sess.export_project(proj_ok, name="fork-ok")
            self.assertEqual(man_ok["face_arcs"], 5)
            self.assertEqual(man_ok["warnings"], [])
            self.assertIn("Layout/Textures/Face1.arc.zst", man_ok["asset_files"])
            disk_man_ok = json.loads((proj_ok / "mod.json").read_text(encoding="utf-8"))
            self.assertNotIn("warnings", disk_man_ok)
            self.assertNotIn("face_arcs", disk_man_ok)

        # 2. Without any Face*.arc.zst available -> export_romfs & export_project emit explicit warnings
        with tempfile.TemporaryDirectory(prefix="fefw-fork-warn-") as td2:
            van_no_layout = Path(td2) / "van_no_layout"
            van_no_layout.mkdir()
            (van_no_layout / "GameData").symlink_to(GAMEDATA)
            if (ROOT / "CNzh").is_dir():
                (van_no_layout / "CNzh").symlink_to(ROOT / "CNzh")
            sess_no_arc = pc.PersonConfigSession(van_no_layout)
            sess_no_arc.update_asset_appearance("PID_SC00_05_カイ", appearance_updates={"ボイス": "Kai1"})

            out_dir2 = Path(td2) / "romfs_warn"
            cnt2 = sess_no_arc.export_romfs(out_dir2)
            self.assertEqual(cnt2["face_arcs"], 0)
            self.assertTrue(cnt2["warnings"], "Expected explicit warning when Face*.arc.zst is absent")
            joined = "\n".join(cnt2["warnings"])
            self.assertIn("FID_SC00_05_カイ", joined)
            self.assertIn("FID_カイ", joined)

            proj_warn = Path(td2) / "proj_warn"
            man_warn = sess_no_arc.export_project(proj_warn, name="fork-warn")
            self.assertEqual(man_warn["face_arcs"], 0)
            self.assertTrue(man_warn["warnings"], "export_project must propagate missing Face*.arc warnings")
            self.assertIn("FID_SC00_05_カイ", "\n".join(man_warn["warnings"]))
            self.assertEqual(sess_no_arc.last_project_export_report["warnings"], man_warn["warnings"])
            disk_man_warn = json.loads((proj_warn / "mod.json").read_text(encoding="utf-8"))
            self.assertNotIn("warnings", disk_man_warn)
            self.assertNotIn("face_arcs", disk_man_warn)

    def test_romfs_root_write_protection(self):
        import hashlib
        import os

        src_face1 = VEYLE / "romfs" / "Layout" / "Textures" / "Face1.arc.zst"
        if not (GAMEDATA / "Person.bin").is_file() or not src_face1.is_file():
            self.skipTest("GameData or FEFW-Veyle Face1.arc.zst fixtures missing")

        with tempfile.TemporaryDirectory(prefix="fefw-romfs-prot-") as td:
            tmp_p = Path(td)
            fake_romfs = tmp_p / "readonly_romfs"
            (fake_romfs / "Layout" / "Textures").mkdir(parents=True)
            dst_face1 = fake_romfs / "Layout" / "Textures" / "Face1.arc.zst"
            shutil.copy2(src_face1, dst_face1)
            orig_sha = hashlib.sha256(dst_face1.read_bytes()).hexdigest()

            sess = pc.PersonConfigSession(ROOT, romfs_root=fake_romfs)
            sess.update_asset_appearance("PID_SC00_05_カイ", appearance_updates={"ボイス": "Kai1"})

            # 1. Direct export into configured romfs_root MUST be rejected
            with self.assertRaises(ValueError):
                sess.export_romfs(fake_romfs)
            self.assertEqual(hashlib.sha256(dst_face1.read_bytes()).hexdigest(), orig_sha)

            # 2. Export into subdirectory of romfs_root MUST be rejected
            with self.assertRaises(ValueError):
                sess.export_romfs(fake_romfs / "nested_out")

            # 3. Export via symlink alias pointing to romfs_root MUST be rejected
            sym_romfs = tmp_p / "romfs_symlink"
            os.symlink(fake_romfs, sym_romfs)
            with self.assertRaises(ValueError):
                sess.export_romfs(sym_romfs)

            # 4. export_project inside romfs_root MUST be rejected before creating target dir
            proj_inside = fake_romfs / "proj_inside"
            with self.assertRaises(ValueError):
                sess.export_project(proj_inside)
            self.assertFalse(proj_inside.exists())

            # 5. Export into directory with hardlink to romfs_root Face1.arc.zst MUST be rejected
            hl_dir = tmp_p / "hardlink_out"
            (hl_dir / "Layout" / "Textures").mkdir(parents=True)
            os.link(dst_face1, hl_dir / "Layout" / "Textures" / "Face1.arc.zst")
            with self.assertRaises(ValueError):
                sess.export_romfs(hl_dir)
            self.assertEqual(hashlib.sha256(dst_face1.read_bytes()).hexdigest(), orig_sha)

            # 6. Saving to a distinct writable Mod dir while romfs_root is set MUST still succeed
            writable_mod = tmp_p / "writable_mod"
            (writable_mod / "GameData").mkdir(parents=True)
            shutil.copy2(GAMEDATA / "AssetTable.bin", writable_mod / "GameData" / "AssetTable.bin")
            sess_w = pc.PersonConfigSession(ROOT, writable_mod, romfs_root=fake_romfs)
            sess_w.update_asset_appearance("PID_SC00_05_カイ", appearance_updates={"ボイス": "Kai1"})
            res_w = sess_w.save_to_mod_dir()
            self.assertGreaterEqual(res_w["face_arcs"], 1)
            self.assertTrue((writable_mod / "Layout" / "Textures" / "Face1.arc.zst").is_file())
            self.assertEqual(hashlib.sha256(dst_face1.read_bytes()).hexdigest(), orig_sha)

            # 7. Same directory (and symlink) configured as BOTH Mod and RomFS MUST refuse save_to_mod_dir
            # until user explicitly clears romfs_root
            dual_dir = tmp_p / "dual_mod_romfs"
            (dual_dir / "GameData").mkdir(parents=True)
            (dual_dir / "Layout" / "Textures").mkdir(parents=True)
            shutil.copy2(GAMEDATA / "AssetTable.bin", dual_dir / "GameData" / "AssetTable.bin")
            dual_face1 = dual_dir / "Layout" / "Textures" / "Face1.arc.zst"
            shutil.copy2(src_face1, dual_face1)
            dual_sha = hashlib.sha256(dual_face1.read_bytes()).hexdigest()

            sess_dual = pc.PersonConfigSession(ROOT, dual_dir, romfs_root=dual_dir)
            sess_dual.update_asset_appearance("PID_SC00_05_カイ", appearance_updates={"ボイス": "Kai1"})
            with self.assertRaises(ValueError):
                sess_dual.save_to_mod_dir()
            self.assertEqual(hashlib.sha256(dual_face1.read_bytes()).hexdigest(), dual_sha)

            # Symlink alias pointing to same dir also blocked
            dual_sym = tmp_p / "dual_sym"
            os.symlink(dual_dir, dual_sym)
            sess_dual_sym = pc.PersonConfigSession(ROOT, dual_sym, romfs_root=dual_dir)
            sess_dual_sym.update_asset_appearance("PID_SC00_05_カイ", appearance_updates={"ボイス": "Kai1"})
            with self.assertRaises(ValueError):
                sess_dual_sym.save_to_mod_dir()
            self.assertEqual(hashlib.sha256(dual_face1.read_bytes()).hexdigest(), dual_sha)

            # Clearing romfs_root allows normal save_to_mod_dir back into dual_dir
            sess_dual.set_romfs_root(None)
            res_after_clear = sess_dual.save_to_mod_dir()
            self.assertGreaterEqual(len(res_after_clear["files"]), 1)

    def test_repeated_export_idempotency_and_cloned_person_face_inheritance(self):
        import hashlib
        import game_assets as ga
        import zstandard

        src_face1 = VEYLE / "romfs" / "Layout" / "Textures" / "Face1.arc.zst"
        if not (GAMEDATA / "Person.bin").is_file() or not src_face1.is_file():
            self.skipTest("GameData or FEFW-Veyle Face1.arc.zst fixtures missing")
        if not ga.can_decode_bntx():
            self.skipTest("BNTX decode dependencies missing")

        dctx = zstandard.ZstdDecompressor()

        def _arc_tex_names(arc_path: Path) -> set[str]:
            sarc = ma.parse_sarc(dctx.decompress(arc_path.read_bytes()))
            bntx_key = next(k for k in sarc if k.lower().endswith(".bntx"))
            return {t["name"] for t in ma.parse_bntx(sarc[bntx_key])["textures"]}

        with tempfile.TemporaryDirectory(prefix="fefw-r6-idem-") as td:
            tmp_p = Path(td)
            # Build minimal 1-pack RomFS (Face1.arc.zst) for fast, deterministic repeated-export verification
            mini_romfs = tmp_p / "mini_romfs"
            (mini_romfs / "Layout" / "Textures").mkdir(parents=True)
            shutil.copy2(src_face1, mini_romfs / "Layout" / "Textures" / "Face1.arc.zst")

            # Seed Mod Dir A containing an existing forked FID (FID_SC00_05_カイ)
            dir_a = tmp_p / "mod_a"
            s1 = pc.PersonConfigSession(ROOT, romfs_root=mini_romfs)
            s1.update_asset_appearance("PID_SC00_05_カイ", appearance_updates={"ボイス": "Kai1"})
            s1.export_romfs(dir_a)
            self.assertIn("FID_SC00_05_カイ", _arc_tex_names(dir_a / "Layout" / "Textures" / "Face1.arc.zst"))

            # Reopen Mod Dir A, fork a SECOND character (PID_冥将_カイ -> FID_冥将_カイ), export 3x to Dir B & Proj B
            s2 = pc.PersonConfigSession(ROOT, dir_a)
            s2.update_asset_appearance("PID_冥将_カイ", appearance_updates={"ボイス": "Kai2"})

            dir_b = tmp_p / "romfs_b"
            b_face1 = dir_b / "Layout" / "Textures" / "Face1.arc.zst"
            b_hashes: list[str] = []
            for _run in range(3):
                s2.export_romfs(dir_b)
                self.assertTrue(b_face1.is_file())
                names = _arc_tex_names(b_face1)
                self.assertIn("FID_カイ", names)
                self.assertIn("FID_SC00_05_カイ", names)
                self.assertIn("FID_冥将_カイ", names)
                b_hashes.append(hashlib.sha256(b_face1.read_bytes()).hexdigest())
            self.assertEqual(b_hashes[0], b_hashes[1])
            self.assertEqual(b_hashes[1], b_hashes[2])

            proj_b = tmp_p / "proj_b"
            pb_face1 = proj_b / "assets" / "romfs" / "Layout" / "Textures" / "Face1.arc.zst"
            pb_hashes: list[str] = []
            for _run in range(3):
                man = s2.export_project(proj_b, name="idem-proj")
                self.assertIn("Layout/Textures/Face1.arc.zst", man["asset_files"])
                self.assertTrue(pb_face1.is_file())
                names = _arc_tex_names(pb_face1)
                self.assertIn("FID_SC00_05_カイ", names)
                self.assertIn("FID_冥将_カイ", names)
                pb_hashes.append(hashlib.sha256(pb_face1.read_bytes()).hexdigest())
            self.assertEqual(pb_hashes[0], pb_hashes[1])
            self.assertEqual(pb_hashes[1], pb_hashes[2])

            # 2. Cloned character inherits template FID fallback, exports Face*.arc, reloads cleanly, and chains 2nd clone
            s_clone = pc.PersonConfigSession(ROOT, romfs_root=VEYLE / "romfs")
            s_clone.clone_or_create_person(
                "PID_カイ",
                "PID_RevTemp",
                name_zh="克隆测试一",
                short_ident="RevTemp",
                allocate_serial=False,
                clone_profile=False,
            )
            sum1 = s_clone.linked_asset_summary("PID_RevTemp")
            self.assertEqual(sum1["fid_key"], "FID_RevTemp")
            self.assertEqual(sum1["fallback_fid"], "FID_カイ")

            # Preview before export resolves all 4 expressions via fallback
            resv_pre = ga.GameAssetResolver(vanilla_root=ROOT, romfs_root=VEYLE / "romfs")
            self.assertEqual(
                [s for s, _l in resv_pre.available_face_expressions("FID_RevTemp", fallback_fid=sum1["fallback_fid"])],
                ["Face1", "Face0", "Face2", "Face3"],
            )

            # Second-level clone from PID_RevTemp BEFORE export -> transitively resolves to FID_カイ
            s_clone.clone_or_create_person(
                "PID_RevTemp",
                "PID_RevTemp2",
                name_zh="克隆测试二",
                short_ident="RevTemp2",
                allocate_serial=False,
                clone_profile=False,
            )
            sum2 = s_clone.linked_asset_summary("PID_RevTemp2")
            self.assertEqual(sum2["fid_key"], "FID_RevTemp2")
            self.assertEqual(sum2["fallback_fid"], "FID_カイ")

            out_clone = tmp_p / "clone_romfs"
            cnt_cl = s_clone.export_romfs(out_clone)
            self.assertEqual(cnt_cl["face_arcs"], 5)
            self.assertEqual(cnt_cl["warnings"], [])

            # Reload independently without external romfs_root -> both cloned chars have native 4 expressions
            resv_post = ga.GameAssetResolver(vanilla_root=ROOT, mod_root=out_clone)
            for fid_chk in ("FID_RevTemp", "FID_RevTemp2", "FID_カイ"):
                self.assertEqual(
                    [s for s, _l in resv_post.available_face_expressions(fid_chk)],
                    ["Face1", "Face0", "Face2", "Face3"],
                )
            img_cl = resv_post.load_face_portrait("FID_RevTemp", expr="Face1", pid="PID_RevTemp")
            self.assertIsNotNone(img_cl)
            assert img_cl is not None
            self.assertEqual(img_cl.source_kind, "mod_face_arc")
            self.assertEqual((img_cl.width, img_cl.height), (350, 350))

            # 3. Cross-Mod Face*.arc merge (Mod A + Mod B + new fork, no-fork cross-merge, and pixel conflict warning)
            dir_mod_a = tmp_p / "cross_mod_a"
            sa = pc.PersonConfigSession(ROOT, romfs_root=mini_romfs)
            sa.update_asset_appearance("PID_SC00_05_カイ", appearance_updates={"ボイス": "Kai1"})
            sa.export_romfs(dir_mod_a)

            dir_mod_b = tmp_p / "cross_mod_b"
            sb = pc.PersonConfigSession(ROOT, romfs_root=mini_romfs)
            sb.update_asset_appearance("PID_SC11_05_カイ", appearance_updates={"ボイス": "Kai2"})
            sb.export_romfs(dir_mod_b)

            # 3a. Reopen Mod A, fork a 3rd character (PID_冥将_カイ), export 2x into existing Mod B -> keeps ALL 3!
            sa_re = pc.PersonConfigSession(ROOT, dir_mod_a)
            sa_re.update_asset_appearance("PID_冥将_カイ", appearance_updates={"ボイス": "Kai3"})
            b_arc = dir_mod_b / "Layout" / "Textures" / "Face1.arc.zst"
            cnt_x1 = sa_re.export_romfs(dir_mod_b)
            self.assertFalse(any("冲突" in w for w in cnt_x1["warnings"]))
            names_x1 = _arc_tex_names(b_arc)
            self.assertIn("FID_SC00_05_カイ", names_x1)
            self.assertIn("FID_SC11_05_カイ", names_x1)
            self.assertIn("FID_冥将_カイ", names_x1)
            sha_x1 = hashlib.sha256(b_arc.read_bytes()).hexdigest()

            cnt_x2 = sa_re.export_romfs(dir_mod_b)
            self.assertFalse(any("冲突" in w for w in cnt_x2["warnings"]))
            self.assertEqual(hashlib.sha256(b_arc.read_bytes()).hexdigest(), sha_x1)

            # 3b. Cross-export with NO new forks -> preserves target's unique FID_SC11_05_カイ AND adds FID_SC00_05_カイ
            dir_mod_c = tmp_p / "cross_mod_c"
            shutil.copytree(dir_mod_b, dir_mod_c)
            # Reset dir_mod_c back to only Mod B's original archive
            sb.export_romfs(dir_mod_c)
            shutil.rmtree(dir_mod_c)
            sb.export_romfs(dir_mod_c)
            sa_nofork = pc.PersonConfigSession(ROOT, dir_mod_a)
            cnt_nf = sa_nofork.export_romfs(dir_mod_c)
            self.assertEqual(cnt_nf["warnings"], [])
            names_nf = _arc_tex_names(dir_mod_c / "Layout" / "Textures" / "Face1.arc.zst")
            self.assertIn("FID_SC00_05_カイ", names_nf)
            self.assertIn("FID_SC11_05_カイ", names_nf)

            # 3c. Same FID name with different pixel data -> preserves target version & emits explicit conflict warning
            dir_mod_d = tmp_p / "cross_mod_d"
            shutil.copytree(dir_mod_a, dir_mod_d)
            d_arc = dir_mod_d / "Layout" / "Textures" / "Face1.arc.zst"
            d_sarc = ma.parse_sarc(dctx.decompress(d_arc.read_bytes()))
            d_bk = next(k for k in d_sarc if k.lower().endswith(".bntx"))
            d_parsed = ma.parse_bntx(d_sarc[d_bk])
            diet_tex = next(t for t in d_parsed["textures"] if t["name"] == "FID_ディートリヒ")
            for t in d_parsed["textures"]:
                if t["name"] == "FID_SC00_05_カイ":
                    t["data"] = diet_tex["data"]
                    t["brti_raw"] = diet_tex["brti_raw"]
                    t["rel_mips"] = list(diet_tex["rel_mips"])
                    break
            d_sarc[d_bk] = ma.build_bntx(d_parsed)
            d_arc.write_bytes(zstandard.ZstdCompressor(level=3).compress(ma.build_sarc(d_sarc)))
            diet_hash = hashlib.sha256(diet_tex["data"]).digest()

            cnt_conf = sa_nofork.export_romfs(dir_mod_d)
            self.assertTrue(cnt_conf["warnings"], "Expected explicit conflict warning on differing same-name FID texture")
            self.assertIn("FID_SC00_05_カイ", "\n".join(cnt_conf["warnings"]))
            d_sarc_after = ma.parse_sarc(dctx.decompress(d_arc.read_bytes()))
            d_tex_after = next(
                t for t in ma.parse_bntx(d_sarc_after[d_bk])["textures"] if t["name"] == "FID_SC00_05_カイ"
            )
            self.assertEqual(hashlib.sha256(d_tex_after["data"]).digest(), diet_hash)

            # 4. Target Face2.arc.zst missing FID_カイ: fallback to base RomFS when set; warn per-arc when absent
            veyle_tex = VEYLE / "romfs" / "Layout" / "Textures"
            if (veyle_tex / "Face2.arc.zst").is_file():
                partial_out = tmp_p / "partial_expr_out"
                (partial_out / "Layout" / "Textures").mkdir(parents=True)
                for fn in ("Face.arc.zst", "Face0.arc.zst", "Face1.arc.zst", "Face3.arc.zst"):
                    shutil.copy2(veyle_tex / fn, partial_out / "Layout" / "Textures" / fn)
                # Strip FID_カイ from target Face2.arc.zst
                f2_sarc = ma.parse_sarc(dctx.decompress((veyle_tex / "Face2.arc.zst").read_bytes()))
                f2_bk = next(k for k in f2_sarc if k.lower().endswith(".bntx"))
                f2_p = ma.parse_bntx(f2_sarc[f2_bk])
                f2_p["textures"] = [t for t in f2_p["textures"] if t["name"] != "FID_カイ"]
                f2_sarc[f2_bk] = ma.build_bntx(f2_p)
                stripped_f2 = zstandard.ZstdCompressor(level=3).compress(ma.build_sarc(f2_sarc))
                (partial_out / "Layout" / "Textures" / "Face2.arc.zst").write_bytes(stripped_f2)

                # 4a. Without romfs_root: cannot recover Face2 -> warns specifically about FID_SC00_05_カイ & Face2.arc.zst
                van_no_layout = tmp_p / "van_no_layout"
                van_no_layout.mkdir()
                (van_no_layout / "GameData").symlink_to(GAMEDATA)
                if (ROOT / "CNzh").is_dir():
                    (van_no_layout / "CNzh").symlink_to(ROOT / "CNzh")
                partial_no_base = tmp_p / "partial_no_base"
                shutil.copytree(partial_out, partial_no_base)
                s_nb = pc.PersonConfigSession(van_no_layout)
                s_nb.update_asset_appearance("PID_SC00_05_カイ", appearance_updates={"ボイス": "Kai1"})
                cnt_nb = s_nb.export_romfs(partial_no_base)
                joined_nb = "\n".join(cnt_nb["warnings"])
                self.assertIn("FID_SC00_05_カイ", joined_nb)
                self.assertIn("Face2.arc.zst", joined_nb)

                # 4b. With romfs_root set: automatically falls back to base Face2.arc.zst -> all 4 expressions recovered!
                s_wb = pc.PersonConfigSession(ROOT, romfs_root=VEYLE / "romfs")
                s_wb.update_asset_appearance("PID_SC00_05_カイ", appearance_updates={"ボイス": "Kai1"})
                cnt_wb = s_wb.export_romfs(partial_out)
                self.assertEqual(cnt_wb["warnings"], [])
                self.assertIn("FID_SC00_05_カイ", _arc_tex_names(partial_out / "Layout" / "Textures" / "Face2.arc.zst"))
                resv_wb = ga.GameAssetResolver(vanilla_root=ROOT, mod_root=partial_out)
                self.assertEqual(
                    [s for s, _l in resv_wb.available_face_expressions("FID_SC00_05_カイ")],
                    ["Face1", "Face0", "Face2", "Face3"],
                )

    def test_new_character_ascii_and_linked_id_collision_guards(self):
        if not (GAMEDATA / "Person.bin").is_file() or not (ROOT / "CNzh" / "Person.msbt.zst").is_file():
            self.skipTest("Vanilla Person.bin or CNzh MSBT fixtures missing")

        sess = pc.PersonConfigSession(ROOT)

        # 1. Non-ASCII PID rejected before any mutation (MSBT labels require ASCII)
        with self.assertRaises(ValueError):
            sess.clone_or_create_person(
                "PID_カイ", "PID_测试英雄", name_zh="测试英雄", short_ident="TestHero",
            )
        self.assertFalse(any(sess.dirty_bins.values()))
        self.assertFalse(any(sess.dirty_msgs.values()))

        # 2. Non-ASCII short_ident rejected before any mutation (Roster.msbt labels require ASCII)
        with self.assertRaises(ValueError):
            sess.clone_or_create_person(
                "PID_カイ", "PID_ReviewHero", name_zh="测试英雄", short_ident="测试",
            )
        self.assertFalse(any(sess.dirty_bins.values()))
        self.assertFalse(any(sess.dirty_msgs.values()))

        # 3. Existing FID collision rejected cleanly (even if PID itself does not exist)
        import copy as _copy
        atbl = sess.asset_appearance_table()
        dummy_fid = _copy.deepcopy(atbl.rows[0])
        dummy_fid.key = "FID_ClashAscii"
        dummy_fid.idx = len(atbl.rows)
        atbl.rows.append(dummy_fid)
        with self.assertRaises(ValueError) as ctx_fid:
            sess.clone_or_create_person(
                "PID_カイ", "PID_ClashAscii", name_zh="重名测试", short_ident="ClashAscii",
            )
        self.assertIn("FID_ClashAscii", str(ctx_fid.exception))
        self.assertIsNone(sess.find_person_row("PID_ClashAscii"))
        atbl.rows.pop()

        # 4. Valid ASCII PID + ASCII short_ident + Chinese display name -> creates & exports cleanly
        res = sess.clone_or_create_person(
            "PID_カイ", "PID_AsciiHero", name_zh="中文测试英雄", short_ident="AsciiHero",
        )
        self.assertEqual(res["pid"], "PID_AsciiHero")
        with tempfile.TemporaryDirectory(prefix="fefw-ascii-hero-") as td:
            out_dir = Path(td) / "romfs_out"
            cnt = sess.export_romfs(out_dir)
            self.assertEqual(cnt["msg"], 2)
            reloaded = pc.PersonConfigSession(ROOT, out_dir)
            self.assertEqual(reloaded.person_name("PID_AsciiHero"), "中文测试英雄")

    def test_spine_portrait_shared_prefix_guard_and_isolation(self):
        import game_assets as ga

        src_veyle = VEYLE / "romfs" / "UI" / "Face" / "VeylePort"
        if not (GAMEDATA / "Person.bin").is_file() or not src_veyle.is_dir():
            self.skipTest("GameData or VeylePort Spine fixtures missing")

        def _make_spine_bundle(parent: Path, prefix: str) -> Path:
            d = parent / prefix
            d.mkdir(parents=True, exist_ok=True)
            for ext in ("skel.zst", "atlas.zst", "bntx.zst"):
                shutil.copy2(src_veyle / f"VeylePort.{ext}", d / f"{prefix}.{ext}")
            spdb_raw = (src_veyle / "VeylePort.spdb").read_bytes()
            (d / f"{prefix}.spdb").write_bytes(spdb_raw.replace(b"VeylePort", prefix.encode("utf-8")))
            return d

        with tempfile.TemporaryDirectory(prefix="fefw-spine-iso-") as td:
            tmp_p = Path(td)
            dir_shared = _make_spine_bundle(tmp_p, "017")
            dir_ded = _make_spine_bundle(tmp_p, "SC00_05_KaiPort")

            sess = pc.PersonConfigSession(ROOT, romfs_root=VEYLE / "romfs")
            self.assertEqual(sess.detect_spine_dir_face_id(dir_shared), "017")
            self.assertEqual(sess.detect_spine_dir_face_id(dir_ded), "SC00_05_KaiPort")
            sharers_017 = sess.find_persons_using_face_prefix("017")
            self.assertIn("PID_カイ", sharers_017)
            self.assertIn("PID_SC00_05_カイ", sharers_017)

            # 1. Shared prefix '017' MUST raise SharedSpinePortraitError by default and NOT stage anything
            with self.assertRaises(pc.SharedSpinePortraitError) as ctx:
                sess.import_spine_portrait_for_person("PID_SC00_05_カイ", dir_shared)
            self.assertIn("PID_カイ", ctx.exception.shared_pids)
            self.assertNotIn("017", sess.staged_portraits)

            # 2. Dedicated prefix 'SC00_05_KaiPort' isolates PID_SC00_05_カイ without affecting PID_カイ
            info = sess.import_spine_portrait_for_person("PID_SC00_05_カイ", dir_ded)
            self.assertEqual(info["face_id"], "SC00_05_KaiPort")
            self.assertIn("SC00_05_KaiPort", sess.staged_portraits)
            self.assertNotIn("017", sess.staged_portraits)

            sc_sum = sess.linked_asset_summary("PID_SC00_05_カイ")
            kai_sum = sess.linked_asset_summary("PID_カイ")
            self.assertEqual(sc_sum["fid_key"], "FID_SC00_05_カイ")
            self.assertEqual(sc_sum["face_id"], "SC00_05_KaiPort")
            self.assertTrue(sc_sum["spine_staged"])
            self.assertEqual(kai_sum["fid_key"], "FID_カイ")
            self.assertEqual(kai_sum["face_id"], "017")
            self.assertFalse(kai_sum["spine_staged"])
            self.assertEqual(kai_sum["spine_dir"], "")

            # Export + reload verifies both Spine isolation AND cloned Face*.arc portrait preservation
            out_dir = tmp_p / "romfs_out"
            cnt = sess.export_romfs(out_dir)
            self.assertEqual(cnt["warnings"], [])
            self.assertTrue((out_dir / "UI" / "Face" / "SC00_05_KaiPort" / "SC00_05_KaiPort.spdb").is_file())
            self.assertFalse((out_dir / "UI" / "Face" / "017").exists())

            reloaded = pc.PersonConfigSession(ROOT, out_dir)
            r_sc = reloaded.linked_asset_summary("PID_SC00_05_カイ")
            r_kai = reloaded.linked_asset_summary("PID_カイ")
            self.assertEqual(r_sc["face_id"], "SC00_05_KaiPort")
            self.assertTrue(r_sc["spine_dir"].endswith("SC00_05_KaiPort"))
            self.assertEqual(r_kai["face_id"], "017")
            self.assertEqual(r_kai["spine_dir"], "")
            if ga.can_decode_bntx():
                resv = ga.GameAssetResolver(vanilla_root=ROOT, mod_root=out_dir)
                self.assertEqual(
                    [s for s, _l in resv.available_face_expressions("FID_SC00_05_カイ")],
                    ["Face1", "Face0", "Face2", "Face3"],
                )

            # 3. Explicit allow_shared_overwrite=True succeeds intentionally
            sess2 = pc.PersonConfigSession(ROOT)
            info2 = sess2.import_spine_portrait_for_person(
                "PID_SC00_05_カイ", dir_shared, allow_shared_overwrite=True,
            )
            self.assertEqual(info2["face_id"], "017")
            self.assertIn("017", sess2.staged_portraits)

            # 4. clone_or_create_person enforces shared-prefix guard, full underscore prefix, and atomic rollback
            from unittest.mock import patch as _mock_patch
            sess_new = pc.PersonConfigSession(ROOT)
            orig_asset_cnt = len(sess_new.asset_rules_table().rows)
            orig_app_cnt = len(sess_new.asset_appearance_table().rows)

            # 4a. Shared prefix '017' blocked before any mutation
            with self.assertRaises(pc.SharedSpinePortraitError):
                sess_new.clone_or_create_person(
                    "PID_カイ",
                    "PID_TestSharedBlocked",
                    name_zh="共享测试",
                    short_ident="SharedBlk",
                    face_id="017",
                    spine_dir=dir_shared,
                )
            self.assertFalse(any(sess_new.dirty_bins.values()))
            self.assertFalse(any(sess_new.dirty_msgs.values()))
            self.assertIsNone(sess_new.find_person_row("PID_TestSharedBlocked"))
            self.assertEqual(len(sess_new.asset_rules_table().rows), orig_asset_cnt)
            self.assertEqual(len(sess_new.asset_appearance_table().rows), orig_app_cnt)
            self.assertNotIn("017", sess_new.staged_portraits)

            # 4b. Mismatched face_id fails validation cleanly with zero residual dirty state
            with self.assertRaises(ValueError):
                sess_new.clone_or_create_person(
                    "PID_カイ",
                    "PID_TestMismatch",
                    name_zh="失配测试",
                    short_ident="Mismatch",
                    face_id="WrongFaceId",
                    spine_dir=dir_ded,
                )
            self.assertFalse(any(sess_new.dirty_bins.values()))
            self.assertEqual(len(sess_new.asset_rules_table().rows), orig_asset_cnt)
            self.assertEqual(len(sess_new.asset_appearance_table().rows), orig_app_cnt)

            # 4c. Mid-operation exception rolls back AssetTable, Reliance, staged_portraits, dirty flags
            with _mock_patch.object(sess_new, "_clone_growth_group", side_effect=RuntimeError("forced failure")):
                with self.assertRaises(RuntimeError):
                    sess_new.clone_or_create_person(
                        "PID_カイ",
                        "PID_TestMidFail",
                        name_zh="回滚测试",
                        short_ident="MidFail",
                        allocate_serial=True,
                        face_id="SC00_05_KaiPort",
                        spine_dir=dir_ded,
                    )
            self.assertFalse(any(sess_new.dirty_bins.values()))
            self.assertFalse(any(sess_new.dirty_msgs.values()))
            self.assertIsNone(sess_new.find_person_row("PID_TestMidFail"))
            self.assertEqual(len(sess_new.asset_rules_table().rows), orig_asset_cnt)
            self.assertEqual(len(sess_new.asset_appearance_table().rows), orig_app_cnt)
            self.assertNotIn("SC00_05_KaiPort", sess_new.staged_portraits)

            # 4d. Underscore dedicated prefix 'SC00_05_KaiPort' succeeds cleanly without truncation
            res_new = sess_new.clone_or_create_person(
                "PID_カイ",
                "PID_TestDedNew",
                name_zh="独立新建",
                short_ident="DedNew",
                face_id=None,
                spine_dir=dir_ded,
            )
            self.assertEqual(res_new["pid"], "PID_TestDedNew")
            self.assertIn("SC00_05_KaiPort", sess_new.staged_portraits)
            self.assertEqual(sess_new.linked_asset_summary("PID_TestDedNew")["face_id"], "SC00_05_KaiPort")

    def test_skill_and_item_icon_previews_gui(self):
        import tkinter as tk
        from unittest.mock import patch as _mock_patch
        import game_assets as ga
        from mod_viewer import ModViewerApp

        if not (GAMEDATA / "Item.bin").is_file() or not (MYMOD / "g0-data" / "Layout" / "Textures" / "Icon_Item.arc.zst").is_file():
            self.skipTest("GameData or myMod Icon_Item/Icon_Skill fixtures missing")

        # 1. Headless resolver checks on myMod (787 skill icons, 315 item icons)
        resv = ga.GameAssetResolver(vanilla_root=ROOT, mod_root=MYMOD / "g0-data")
        if ga.can_decode_bntx():
            sk_res = resv.load_skill_icon("SID_大地の天冠")
            self.assertIsNotNone(sk_res)
            assert sk_res is not None
            self.assertEqual((sk_res.width, sk_res.height), (32, 32))
            self.assertEqual(sk_res.note, "IconBlood_SID_大地の天冠")

            it_sword = resv.load_item_icon("IID_鉄の剣", kind=0, use=1)
            self.assertIsNotNone(it_sword)
            assert it_sword is not None
            self.assertEqual((it_sword.width, it_sword.height), (40, 40))
            self.assertEqual(it_sword.note, "IconItem_剣")

            it_book = resv.load_item_icon("IID_G0_TestBook", icon_name="IconItem_G0_THBook_0", kind=14)
            self.assertIsNotNone(it_book)
            assert it_book is not None
            self.assertEqual(it_book.note, "IconItem_G0_THBook_0")
            self.assertEqual(it_book.match_mode, "explicit")

            # Invalid explicit icons must report explicit_fallback + missing_explicit
            it_bad = resv.load_item_icon("IID_鉄の剣", icon_name="IconItem_invalid", kind=0, use=1)
            self.assertIsNotNone(it_bad)
            assert it_bad is not None
            self.assertEqual(it_bad.note, "IconItem_剣")
            self.assertEqual(it_bad.match_mode, "explicit_fallback")
            self.assertEqual(it_bad.missing_explicit, "IconItem_invalid")

            sk_bad = resv.load_skill_icon("SID_大地の天冠", disp_icon="IconSkill_invalid")
            self.assertIsNotNone(sk_bad)
            assert sk_bad is not None
            self.assertEqual(sk_bad.note, "IconBlood_SID_大地の天冠")
            self.assertEqual(sk_bad.match_mode, "explicit_fallback")
            self.assertEqual(sk_bad.missing_explicit, "IconSkill_invalid")

        # 2. GUI integration in ItemConfigEditorFrame + SkillConfigEditorFrame + shared RomFS
        def _fail_unexpected(*args, **kwargs):
            raise AssertionError(f"Unexpected modal dialog during GUI test: {args} {kwargs}")

        try:
            app = ModViewerApp(vanilla_dir=ROOT, mod_dir=MYMOD, initial_mode="item_edit")
        except tk.TclError as exc:
            self.skipTest(f"Tk display unavailable: {exc}")
        app.withdraw()
        try:
            with (
                _mock_patch("item_config_ui.messagebox.showerror", side_effect=_fail_unexpected),
                _mock_patch("skill_config_ui.messagebox.showerror", side_effect=_fail_unexpected),
            ):
                app.update_idletasks()
                ied = app._item_editor
                assert ied is not None
                if ga.can_decode_bntx():
                    # Sword (種類=0) must get a thumbnail icon in item_tree too!
                    iron_idx = next(i for i, r in enumerate(ied.session.items_table().rows) if r.key == "IID_鉄の剣")
                    ied._item_q.set("IID_鉄の剣")
                    ied._refresh_item_list()
                    iron_iid = f"I:{iron_idx}"
                    self.assertTrue(ied.item_tree.exists(iron_iid))
                    self.assertTrue(bool(ied.item_tree.item(iron_iid, "image")))
                    ied._item_q.set("")
                    ied._refresh_item_list()

                    # Select IID_鉄の剣 -> verify 40x40 IconItem_剣 preview + live update on アイコン名 edit
                    ied.item_tree.selection_set(iron_iid)
                    ied._on_item_select()
                    self.assertIsNotNone(ied._item_icon_photo)
                    self.assertIn("IconItem_剣", ied._item_icon_meta_lbl.cget("text"))
                    self.assertGreater(len(ied._item_icon_combo["values"]), 200)

                    # Live edit アイコン名 -> valid explicit vs invalid fallback warning
                    ied._var("アイコン名").set("IconItem_G0_THBook_0")
                    self.assertIn("IconItem_G0_THBook_0", ied._item_icon_meta_lbl.cget("text"))
                    self.assertIn("显式指定", ied._item_icon_meta_lbl.cget("text"))
                    ied._var("アイコン名").set("IconItem_invalid")
                    bad_it_lbl = ied._item_icon_meta_lbl.cget("text")
                    self.assertIn("IconItem_invalid", bad_it_lbl)
                    self.assertIn("不存在", bad_it_lbl)
                    self.assertNotIn("显式指定", bad_it_lbl)
                    ied._var("アイコン名").set("")

                # Set un-applied Item draft before switching to Skill editor
                ied._var("値段").set("98765")

                # Switch to Skill editor -> verify Icon_Skill.arc preview + live edit
                app._mode.set("skill_edit")
                app._on_mode_change()
                app.update_idletasks()
                sed = app._skill_editor
                assert sed is not None
                if ga.can_decode_bntx():
                    ok = sed.select_skill_by_id("SID_大地の天冠")
                    self.assertTrue(ok)
                    self.assertIsNotNone(sed._skill_icon_photo)
                    self.assertIn("IconBlood_SID_大地の天冠", sed._skill_icon_meta_lbl.cget("text"))
                    self.assertGreater(len(sed._disp_icon_combo["values"]), 500)

                    # Live edit 表示アイコン -> valid explicit vs invalid fallback warning
                    sed._svar("表示アイコン").set("IconSkill_SID_気分屋")
                    self.assertIn("IconSkill_SID_気分屋", sed._skill_icon_meta_lbl.cget("text"))
                    self.assertIn("显式指定", sed._skill_icon_meta_lbl.cget("text"))
                    sed._svar("表示アイコン").set("IconSkill_invalid")
                    bad_sk_lbl = sed._skill_icon_meta_lbl.cget("text")
                    self.assertIn("IconSkill_invalid", bad_sk_lbl)
                    self.assertIn("不存在", bad_sk_lbl)
                    sed._svar("表示アイコン").set("")

                # Set un-applied Skill draft, then broadcast RomFS change + app.update() -> drafts MUST survive!
                sed._svar("物攻").set("77")

                # Shared RomFS update broadcasts to both Item & Skill editors without wiping drafts
                if (VEYLE / "romfs").is_dir():
                    with _mock_patch("mod_viewer.save_ui_settings"):
                        app.set_romfs_dir(VEYLE / "romfs")
                        app.update_idletasks()
                        ied.item_tree.event_generate("<<TreeviewSelect>>")
                        sed.skill_tree.event_generate("<<TreeviewSelect>>")
                        app.update_idletasks()
                        self.assertEqual(ied.asset_resolver.romfs_root, VEYLE / "romfs")
                        self.assertEqual(sed.asset_resolver.romfs_root, VEYLE / "romfs")
                        self.assertEqual(ied._var("値段").get(), "98765")
                        self.assertEqual(sed._svar("物攻").get(), "77")
                        app.set_romfs_dir(None)
                        app.update_idletasks()
                        ied.item_tree.event_generate("<<TreeviewSelect>>")
                        sed.skill_tree.event_generate("<<TreeviewSelect>>")
                        app.update_idletasks()
                        self.assertIsNone(ied.asset_resolver.romfs_root)
                        self.assertIsNone(sed.asset_resolver.romfs_root)
                        self.assertEqual(ied._var("値段").get(), "98765")
                        self.assertEqual(sed._svar("物攻").get(), "77")
        finally:
            app.destroy()


if __name__ == "__main__":
    unittest.main()
