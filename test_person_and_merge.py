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


if __name__ == "__main__":
    unittest.main()
